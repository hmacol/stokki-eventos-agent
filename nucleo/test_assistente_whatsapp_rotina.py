# -*- coding: utf-8 -*-
"""
test_assistente_whatsapp_rotina.py

Rotina de 1 minuto do assistente do WhatsApp (Hugo, 25/12/2026). Mesma base temporaria de
test_assistente_whatsapp_motorista; os grupos vem de duplos de ouvidos.grupos_de_*, e listar,
interpretes e avisar sao duplos. Nenhuma rede.
    py -3.11 -m unittest nucleo.test_assistente_whatsapp_rotina -v
"""
import contextlib
import io
import sys
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

import notificar_whatsapp  # noqa: E402
from nucleo import assistente_whatsapp as aw, banco, ouvidos_whatsapp as ov  # noqa: E402
from nucleo import test_assistente_whatsapp_motorista as base  # noqa: E402

AGORA, GRUPO, GRUPO_EMB = base.AGORA, base.GRUPO, base.GRUPO_EMB
TELEFONE, EQUIPE = base.TELEFONE, base.EQUIPE


class Base(base.Base):
    def setUp(self):
        super().setUp()
        self.config = dict(base.CONFIG, whatsapp_notificacoes={
            "ativo": True, "base_url": "http://gateway.invalid", "api_key": "x", "sessao": "s"})
        self.ficha = {"ajuda": False, "parada_id": None, "motivo": "", "pergunta": ""}
        self.motoristas = [self.grupo]
        self.embarcadores = [{"grupo_id": GRUPO_EMB, "grupo_nome": "Embarcador X", "esperas": []}]
        self.gateway = {GRUPO: [], GRUPO_EMB: []}
        self.lidos = []
        for nome, lista in (("grupos_de_motoristas", "motoristas"), ("grupos_de_embarcadores", "embarcadores")):
            p = mock.patch.object(ov, nome, lambda conn, config, agora, _l=lista: getattr(self, _l))
            p.start()
            self.addCleanup(p.stop)

    def _listar(self, cfg, grupo_id, desde, **opcoes):
        self.lidos.append(grupo_id)
        brutas = self.gateway[grupo_id]
        return None if brutas is None else [m for m in brutas if m["timestamp"] >= desde.timestamp()]

    def bruta(self, grupo_id, texto="bom dia", de=TELEFONE, minutos=-1):
        self._n += 1
        m = {"waMessageId": f"BRUTA{self._n}", "author": f"{de}@c.us" if de else "", "body": texto, "type": "text",
             "chatName": "Fulano Secreto", "timestamp": (AGORA + timedelta(minutes=minutos)).timestamp()}
        self.gateway[grupo_id].append(m)
        return m

    def rodar(self, **kw):
        return aw.rodar(self.config, **{
            "agora": AGORA, "conn": self.conn, "listar": self._listar, "interprete_motorista": self._interprete,
            "interprete_embarcador": self._interprete, "avisar": self._avisar, **kw})

    def cursores(self):
        ov.garantir_tabelas(self.conn)
        return {r["grupo_id"]: r["ate"] for r in self.conn.execute("SELECT * FROM ouvidos_cursor")}


class TestDesligado(Base):
    def test_desligado_com_qualquer_das_duas_chaves_desligada(self):
        for secao, motivo in (("espera_cliente", "chave espera_cliente.ativo desligada"),
                              ("assistente_whatsapp", "chave assistente_whatsapp.ativo desligada"),
                              ("whatsapp_notificacoes", "WhatsApp desligado ou gateway sem configuração")):
            config = dict(self.config, **{secao: dict(self.config[secao], ativo=False)})
            with mock.patch.object(banco, "conectar", side_effect=AssertionError("abriu o banco")):
                self.assertEqual(aw.rodar(config, listar=self._listar), {"desligado": True, "motivo": motivo})
        self.assertEqual(self.lidos, [])

    def test_sem_numeros_da_equipe_nao_le_nada_e_diz_o_motivo(self):
        for numeros in ({}, {"numeros_equipe": []}, {"numeros_equipe": [""]}):
            config = dict(self.config, assistente_whatsapp=dict({"ativo": True}, **numeros))
            saida = io.StringIO()
            with mock.patch.object(banco, "conectar", side_effect=AssertionError("abriu o banco")), \
                    mock.patch.object(aw.ch, "carregar_config", lambda: config), \
                    mock.patch.object(aw.logging, "basicConfig"), \
                    self.assertLogs("nucleo.assistente_whatsapp", "WARNING") as logs, \
                    contextlib.redirect_stdout(saida):
                self.assertEqual(aw.main([]), 0)
            self.assertIn("numeros_equipe", saida.getvalue())
            self.assertIn("numeros_equipe", logs.output[0])


class TestRodada(Base):
    def test_le_so_os_grupos_devolvidos_pelos_ouvidos(self):
        self.bruta(GRUPO)
        self.bruta(GRUPO_EMB, de="5511555550000")
        self.gateway["outro@g.us"] = []
        n = self.rodar()
        self.assertEqual(set(self.lidos), {GRUPO, GRUPO_EMB})
        self.assertEqual(n, {"grupos_lidos": 2, "mensagens": 2, "erros": 0, "NAO_E_AJUDA": 1, "SEM_ESPERA": 1})

    def test_mensagem_da_propria_conta_e_ignorada(self):
        for grupo in (GRUPO, GRUPO_EMB):
            self.bruta(grupo)["direction"] = "outgoing"
        n = self.rodar()
        self.assertEqual(n, {"grupos_lidos": 2, "mensagens": 0, "erros": 0})
        self.assertEqual(self.cursores(), {})

    def test_cursor_vai_ate_a_ultima_mensagem_lida_e_nao_ate_agora(self):
        self.bruta(GRUPO, minutos=-3)
        self.bruta(GRUPO, minutos=-2)
        self.rodar()
        self.assertEqual(self.cursores(), {GRUPO: "2026-12-25 09:58:00"})   # sem mensagem nova, nao anda

    def test_falha_de_leitura_num_grupo_nao_para_os_outros(self):
        self.gateway[GRUPO] = None
        self.bruta(GRUPO_EMB)
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            n = self.rodar()
        self.assertEqual((n["erros"], n["grupos_lidos"], n["SEM_ESPERA"]), (1, 1, 1))
        self.assertEqual(list(self.cursores()), [GRUPO_EMB])

    def test_excecao_num_grupo_nao_para_os_outros(self):
        self.ficha = RuntimeError("texto secreto 5511999990000")
        self.bruta(GRUPO)
        self.bruta(GRUPO_EMB)
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING") as logs:
            n = self.rodar()
        self.assertEqual((n["erros"], n["SEM_ESPERA"]), (1, 1))
        self.assertEqual(list(self.cursores()), [GRUPO_EMB])
        saida = "\n".join(logs.output)
        self.assertRegex(saida, r"RuntimeError em test_assistente_whatsapp_motorista\.py:\d+")
        self.assertNotIn("secreto", saida)
        self.assertNotIn(TELEFONE, saida)

    def test_pergunta_pendente_vence_sem_mensagem_nova(self):
        ov.guardar_pergunta(self.conn, GRUPO, base.AGENT, self.grupo["rota_id"], [self.p1, self.p2], "fechado", "",
                            AGORA - timedelta(minutes=aw.MIN_RESPOSTA_PARADA + 1))
        n = self.rodar()
        self.assertEqual((n["erros"], n["PARA_LOGISTICA"], n["mensagens"]), (0, 1, 0))
        self.assertIsNone(ov.pergunta_pendente(self.conn, GRUPO))
        self.assertEqual(self.cursores(), {})

    def test_grupo_nas_duas_listas_e_tratado_so_como_motorista(self):
        self.embarcadores[0]["grupo_id"] = GRUPO
        self.bruta(GRUPO)
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            n = self.rodar()
        self.assertEqual((n["erros"], n["grupos_lidos"], n["NAO_E_AJUDA"]), (1, 1, 1))
        self.assertEqual(self.lidos.count(GRUPO), 2)   # a leitura das novas e a janela de contexto da IA


class TestModoTeste(Base):
    def test_modo_teste_nao_chama_ia_nem_envia_nem_grava(self):
        self.bruta(GRUPO, "cliente fechado")
        self.bruta(GRUPO, "oi", de=EQUIPE)
        self.bruta(GRUPO, "oi", de="5511555550000")
        self.bruta(GRUPO, "oi", de="")
        self.bruta(GRUPO_EMB, "pode aguardar")
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            n = self.rodar(modo_teste=True)
        self.assertEqual(n, {"grupos_lidos": 2, "mensagens": 5, "erros": 0})
        self.assertEqual((self.interpretados, self.avisos, self.registros(), self.cursores()), ([], [], [], {}))
        self.assertEqual(saida.getvalue().splitlines(), [
            "[modo teste] grupo de motorista: 4 novas (motorista=1, equipe=1, outro=1, não identificado=1)",
            "[modo teste] grupo de embarcador: 1 novas (motorista=0, equipe=0, outro=1, não identificado=0)"])


class TestMain(unittest.TestCase):
    def test_main_espera_os_envios_em_segundo_plano(self):
        terminou = []

        def rodada(config, **kw):
            threading.Thread(target=lambda: (time.sleep(0.2), terminou.append(True)), daemon=True).start()
            return {"erros": 0}

        with mock.patch.object(aw, "rodar", rodada), mock.patch.object(aw.ch, "carregar_config", dict), \
                mock.patch.object(aw.logging, "basicConfig"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(aw.main([]), 0)
        self.assertEqual(terminou, [True])


class TestUnit(unittest.TestCase):
    def test_unit_nova_tem_nome_simples(self):
        self.assertTrue((_RAIZ / "infra" / "stokki-assistente-whatsapp.service").exists())
        self.assertEqual(notificar_whatsapp.NOMES_DAS_TAREFAS.get("assistente-whatsapp"),
                         "Leitura dos grupos de WhatsApp pelo assistente")


if __name__ == "__main__":
    unittest.main()

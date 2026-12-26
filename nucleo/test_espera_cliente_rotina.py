# -*- coding: utf-8 -*-
"""
test_espera_cliente_rotina.py

Rotina de 1 minuto da espera no cliente (Hugo, 18/12/2026): cobranca 7/14, escalada 21, prazo,
encerramento, reenvio do aviso que nao saiu e pergunta dos 30 minutos. Nada sai: os envios
passam pelo duplo de Envios; SQLite temporario.
    py -3.11 -m unittest nucleo.test_espera_cliente_rotina -v
"""
import contextlib
import io
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

from nucleo import banco, espera_cliente as ec, espera_cliente_avisos as av  # noqa: E402
from nucleo import espera_cliente_rotina as rot  # noqa: E402
from nucleo import ouvidos_whatsapp as ov  # noqa: E402
from nucleo.test_espera_cliente_avisos import AGENT, Base, GATEWAY, _parada  # noqa: E402

T = datetime(2026, 12, 18, 10, 0, 0)   # data fixa: a rota do teste e posta nesta data (nada depende do relogio)


def _min(n):
    return T + timedelta(minutes=n)


class RotinaBase(Base):
    PARADAS = Base.PARADAS + [_parada(4, "PS-300", 33, "EMB C", dest="LOJA X", ende="Rua C, 3")]

    def setUp(self):
        super().setUp()
        self.config["espera_cliente"] = {"ativo": True, "forcar_destino_email": "", "forcar_destino_whatsapp": ""}
        self.conn.execute("UPDATE nucleo_rotas SET data_rota = ? WHERE id = ?", (T.date().isoformat(), self.rota_id))
        self.conn.commit()

    def abrir_em(self, codigo="PS-100", canal="GRUPO", inicio=T):
        e = ec.abrir(self.conn, self.chamado, self.parada(codigo), "nota", "MOTORISTA", inicio)[0]
        if canal:
            ec.marcar_canal(self.conn, e["id"], canal)
        return ec.detalhe(self.conn, e["id"])

    def rodar(self, minutos, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return rot.rodar(self.config, agora=_min(minutos), envios=self.duplo.envios(), conn=self.conn, **kw)

    def etapas(self):
        return [c["etapa"] for c in self.duplo.de("whatsapp")]

    def estado(self, espera_id):
        return ec.detalhe(self.conn, espera_id)


class TestRotina(RotinaBase):
    def test_chave_desligada_nao_faz_nada(self):
        self.config["espera_cliente"]["ativo"] = False
        with mock.patch.object(banco, "conectar", side_effect=AssertionError("abriu o banco")):
            self.assertEqual(rot.rodar(self.config, agora=_min(30), envios=self.duplo.envios()),
                             {"desligado": True})
        self.assertEqual(self.duplo.chamadas, [])

    def test_minuto_7_cobra_uma_vez_e_segunda_rodada_no_mesmo_minuto_nao_repete(self):
        e = self.abrir_em()
        self.assertEqual(self.rodar(6)["cobranca_1"], 0)
        self.assertEqual(self.rodar(7)["cobranca_1"], 1)
        self.assertEqual(self.rodar(7)["cobranca_1"], 0)
        self.assertEqual(len(self.etapas()), 1)
        self.assertEqual(self.estado(e["id"])["cobrancas"], 1)

    def test_rotina_atrasada_manda_so_a_cobranca_1_nesta_rodada(self):
        e = self.abrir_em()
        r = self.rodar(15)
        self.assertEqual((r["cobranca_1"], r["cobranca_2"]), (1, 0))
        self.assertEqual(self.estado(e["id"])["cobrancas"], 1)
        self.assertEqual(len(self.etapas()), 1)
        self.assertEqual(self.rodar(15)["cobranca_2"], 1)    # a 2a so na rodada seguinte
        self.assertEqual(self.estado(e["id"])["cobrancas"], 2)

    def test_minuto_21_escala_e_depois_nao_cobra_mais(self):
        e = self.abrir_em()
        ec.marcar_cobranca(self.conn, e["id"], 1)
        ec.marcar_cobranca(self.conn, e["id"], 2)
        self.assertEqual(self.rodar(21)["escaladas"], 1)
        self.assertEqual(len(self.duplo.de("logistica")), 1)
        self.assertTrue(self.estado(e["id"])["escalada_em"])
        antes = len(self.duplo.chamadas)
        r = self.rodar(30)
        self.assertEqual((r["escaladas"], r["cobranca_1"], r["cobranca_2"]), (0, 0, 0))
        self.assertEqual(len(self.duplo.chamadas), antes)

    def test_prazo_vencido_reabre_e_avisa_o_grupo(self):
        e = self.abrir_em()
        ec.decidir(self.conn, e["id"], "AGUARDAR_15", "Fulano", "LINK", agora=T)
        self.assertEqual(self.rodar(14)["reabertas"], 0)
        self.assertEqual(self.rodar(15)["reabertas"], 1)
        novo = self.estado(e["id"])
        self.assertEqual((novo["estado"], novo["ciclo_em"], novo["cobrancas"]), ("ABERTA", "%s" % _min(15), 0))
        self.assertEqual(len(self.duplo.de("whatsapp")), 1)
        self.assertIn("REABERTURA", self.etapas()[0])

    def test_baixa_encerra_e_para_a_cobranca(self):
        e = self.abrir_em()
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = ? WHERE id IN "
                          "(SELECT parada_id FROM esperas_cliente_paradas WHERE espera_id = ?)",
                          (str(_min(3)), e["id"]))
        self.conn.commit()
        self.assertEqual(self.rodar(7)["encerradas"], 1)
        fim = self.estado(e["id"])
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ENCERRADA", "BAIXA"))
        self.assertEqual(len(self.duplo.de("whatsapp")), 1)
        self.assertIn("ENCERRAMENTO", self.etapas()[0])
        r = self.rodar(8)
        self.assertEqual((r["encerradas"], r["cobranca_1"]), (0, 0))
        self.assertEqual(len(self.duplo.de("whatsapp")), 1)

    # rereview N2/N7 -------------------------------------------------------------
    def test_espera_de_13_horas_encerra_calada(self):
        e = self.abrir_em()
        r = self.rodar(13 * 60)
        self.assertEqual((r["encerradas"], r["escaladas"], r["cobranca_1"], r["erros"]), (1, 0, 0, 0))
        fim = self.estado(e["id"])
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ENCERRADA", "EXPIRADA"))
        self.assertEqual(self.duplo.chamadas, [])
        self.assertEqual(self.msgs_assistente(), [])

    def test_espera_de_11_horas_nao_expira(self):
        e = self.abrir_em()
        r = self.rodar(11 * 60)
        self.assertEqual(r["encerradas"], 0)
        self.assertEqual(self.estado(e["id"])["estado"], "ABERTA")

    def test_rota_concluida_com_parada_pendente_encerra_calada(self):
        e = self.abrir_em()
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CONCLUIDA' WHERE id = ?", (self.rota_id,))
        self.conn.commit()
        self.assertEqual(self.rodar(3)["encerradas"], 1)
        self.assertEqual(self.estado(e["id"])["encerrada_motivo"], "EXPIRADA")
        self.assertEqual(self.duplo.chamadas, [])

    def test_baixa_em_espera_recente_continua_com_a_linha_de_encerramento(self):
        e = self.abrir_em()
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = ? WHERE id IN "
                          "(SELECT parada_id FROM esperas_cliente_paradas WHERE espera_id = ?)", (str(_min(3)), e["id"]))
        self.conn.commit()
        self.assertEqual(self.rodar(5)["encerradas"], 1)
        self.assertEqual(self.estado(e["id"])["encerrada_motivo"], "BAIXA")
        [zap] = self.duplo.de("whatsapp")
        self.assertTrue(zap["texto"].startswith("Entrega concluída às 10:03"), zap["texto"])

    def test_encerrada_por_outro_no_meio_da_rodada_nao_repete_a_linha(self):
        e = self.abrir_em()
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = ? WHERE id IN "
                          "(SELECT parada_id FROM esperas_cliente_paradas WHERE espera_id = ?)", (str(_min(3)), e["id"]))
        self.conn.commit()
        original = ec.pendencias

        def link_encerra_antes(conn, agora):
            saida = original(conn, agora)
            ec.encerrar(conn, e["id"], "BAIXA", agora)    # o link encerrou (e mandou a linha) entre a lista e a acao
            return saida

        with mock.patch.object(ec, "pendencias", side_effect=link_encerra_antes):
            self.rodar(5)
        self.assertEqual(self.duplo.de("whatsapp"), [])

    def test_espera_sem_canal_ha_mais_de_5_minutos_e_enviada_pela_rotina(self):
        e = self.abrir_em(canal=None)
        self.assertEqual(self.rodar(6)["reenviadas"], 1)
        self.assertEqual(self.estado(e["id"])["canal"], "GRUPO")
        self.assertEqual(self.etapas()[0], "AVISO")
        self.assertEqual(self.rodar(6)["reenviadas"], 0)

    def test_espera_sem_canal_ha_2_minutos_nao_e_reenviada_pela_rotina(self):
        e = self.abrir_em(canal=None)
        self.assertEqual(self.rodar(2)["reenviadas"], 0)
        self.assertFalse(self.estado(e["id"])["canal"])
        self.assertEqual(self.duplo.chamadas, [])

    def _chegou(self, codigo, minutos_atras=30):
        self.conn.execute("UPDATE nucleo_paradas SET arrived_at = ?, situacao = 'EM_ROTA' WHERE id = ?",
                          (str(_min(-minutos_atras)), self.ids[codigo]))
        self.conn.execute("INSERT INTO motoristas (cpf, nome, pin_hash, pin_salt, agent_id) "
                          "VALUES ('12345678901', 'João', 'x', 'y', ?)", (AGENT,))
        self.conn.commit()

    def test_30_minutos_pergunta_uma_vez_e_so_para_quem_esta_no_fluxo(self):
        self._chegou("PS-200")
        self.config["espera_cliente"].update({"forcar_destino_whatsapp": "5511999999999", "agentes_piloto": []})
        self.assertEqual(self.rodar(0)["perguntas"], 0)            # fora do piloto
        self.config["espera_cliente"]["agentes_piloto"] = [AGENT]
        self.assertEqual(self.rodar(0)["perguntas"], 1)
        self.assertTrue(ec.pergunta_feita(self.conn, self.ids["PS-200"]))
        self.assertEqual([e for e in self.etapas() if e.startswith("PERGUNTA_30")],
                         [f"PERGUNTA_30_{self.ids['PS-200']}"])
        self.assertEqual(self.rodar(1)["perguntas"], 0)
        self.assertEqual(len(self.etapas()), 1)

    def test_30_minutos_nao_pergunta_antes_dos_30(self):
        self._chegou("PS-200", minutos_atras=29)
        self.assertEqual(self.rodar(0)["perguntas"], 0)

    def test_30_minutos_nao_pergunta_se_ja_existe_espera_ou_parada_baixada(self):
        self._chegou("PS-200")
        self.conn.execute("UPDATE nucleo_paradas SET arrived_at = ?, situacao = 'EM_ROTA' WHERE id = ?",
                          (str(_min(-31)), self.ids["PS-100"]))
        self.conn.commit()
        self.abrir_em("PS-100", inicio=_min(-1))                   # PS-100 ja tem espera
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = ? WHERE id = ?",
                          (str(_min(-2)), self.ids["PS-200"]))      # PS-200 ja baixada
        self.conn.commit()
        self.assertEqual(self.rodar(0)["perguntas"], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM esperas_cliente_perguntas").fetchone()[0], 0)

    def test_erro_em_uma_espera_nao_impede_as_outras(self):
        a = self.abrir_em("PS-100")
        b = self.abrir_em("PS-200")
        original = rot.av.cobrar

        def falha_na_primeira(conn, espera, *args, **kw):
            if espera["id"] == a["id"]:
                raise RuntimeError("falha de teste")
            return original(conn, espera, *args, **kw)

        with mock.patch.object(rot.av, "cobrar", side_effect=falha_na_primeira), \
                self.assertLogs(rot.logger, level="ERROR") as logs:
            r = self.rodar(7)
        self.assertEqual((r["erros"], r["cobranca_1"]), (1, 1))
        self.assertEqual(self.estado(b["id"])["cobrancas"], 1)
        self.assertEqual(self.estado(a["id"])["cobrancas"], 0)
        self.assertIn(str(a["id"]), logs.output[0])

    def test_modo_teste_nao_envia_nem_grava(self):
        self.abrir_em("PS-100")                                     # vence a cobranca 1
        r2 = self.abrir_em("PS-200", canal=None, inicio=_min(-10))  # sem canal ha mais de 5 min
        self._chegou("PS-300", minutos_atras=40)
        antes = list(self.conn.iterdump())
        saida = io.StringIO()
        with mock.patch.object(rot.av, "envios_padrao", side_effect=AssertionError("envio real")), \
                contextlib.redirect_stdout(saida):
            r = rot.rodar(self.config, agora=_min(7), modo_teste=True, conn=self.conn)
        self.assertEqual((r["cobranca_1"], r["reenviadas"], r["perguntas"], r["erros"]), (1, 1, 1, 0))
        self.assertEqual(list(self.conn.iterdump()), antes)
        self.assertFalse(self.estado(r2["id"])["canal"])
        self.assertEqual(self.duplo.chamadas, [])
        self.assertIn("modo teste", saida.getvalue())

    def test_aviso_atrasado_no_minuto_8_manda_so_o_aviso_e_a_contagem_recomeca(self):
        e = self.abrir_em(canal=None)
        r = self.rodar(8)
        self.assertEqual((r["reenviadas"], r["cobranca_1"], r["escaladas"]), (1, 0, 0))
        self.assertEqual(self.etapas()[0], "AVISO")
        self.assertFalse([x for x in self.etapas() if x.startswith("COBRANCA")])
        self.assertEqual(self.estado(e["id"])["ciclo_em"], str(_min(8)))
        antes = len(self.duplo.chamadas)
        self.rodar(9)
        self.assertEqual(len(self.duplo.chamadas), antes)
        self.assertEqual(self.rodar(15)["cobranca_1"], 1)           # 7 min depois do aviso atrasado
        self.assertIn("COBRANCA_1", self.etapas()[-1])

    def test_aviso_atrasado_no_minuto_22_manda_so_o_aviso_sem_escalada(self):
        self.abrir_em(canal=None)
        r = self.rodar(22)
        self.assertEqual((r["reenviadas"], r["escaladas"], r["cobranca_1"]), (1, 0, 0))
        self.assertEqual(self.duplo.de("logistica"), [])
        self.assertEqual(self.etapas()[0], "AVISO")

    def test_depois_da_escalada_atrasada_nao_cobra_nas_rodadas_seguintes(self):
        self.abrir_em()
        self.assertEqual(self.rodar(22)["escaladas"], 1)
        antes = len(self.duplo.chamadas)
        for m in (23, 24):
            r = self.rodar(m)
            self.assertEqual((r["cobranca_1"], r["cobranca_2"], r["escaladas"]), (0, 0, 0))
        self.assertEqual(len(self.duplo.chamadas), antes)

    def test_espera_decidida_durante_a_rodada_nao_recebe_a_cobranca(self):
        self.abrir_em("PS-100")
        b = self.abrir_em("PS-200")
        feito = []

        def whatsapp(*args):
            situacao = self.duplo._whatsapp(*args)
            if not feito:
                feito.append(1)
                ec.decidir(self.conn, b["id"], "RETORNAR", "F", "LINK", agora=_min(7))
            return situacao

        envios = rot.av.Envios(whatsapp=whatsapp, email=self.duplo._email, logistica=self.duplo._logistica)
        with contextlib.redirect_stdout(io.StringIO()):
            r = rot.rodar(self.config, agora=_min(7), envios=envios, conn=self.conn)
        self.assertEqual(r["cobranca_1"], 1)
        self.assertEqual(len([x for x in self.etapas() if x.startswith("COBRANCA")]), 1)
        self.assertEqual(self.estado(b["id"])["cobrancas"], 0)

    def test_main_modo_teste_com_chave_desligada_sai_0_e_diz_desligado(self):
        saida = io.StringIO()
        with mock.patch.object(rot.ch, "carregar_config", return_value={}), contextlib.redirect_stdout(saida):
            self.assertEqual(rot.main(["--modo-teste"]), 0)
        self.assertIn("desligada", saida.getvalue())

    # final F5 ------------------------------------------------------------------
    def test_main_espera_o_envio_em_segundo_plano_terminar(self):
        feito = []

        def rodar_com_thread(*a, **k):   # como o ch.em_segundo_plano: thread daemon
            def alvo():
                time.sleep(0.3)
                feito.append(1)
            threading.Thread(target=alvo, daemon=True, name="chamados-teste").start()
            return {"perguntas": 0}

        with mock.patch.object(rot, "rodar", side_effect=rodar_com_thread), \
                mock.patch.object(rot.ch, "carregar_config", return_value={}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rot.main([]), 0)
        self.assertEqual(feito, [1])


class TestPergunta30PorLocal(RotinaBase):
    """Final F1/F2/F6b: uma pergunta por local (mesma rota, destinatario e endereco), so entre 30 e 60 min
    no local, e o chamado da pergunta sem resposta se resolve quando o local sai de aberto."""

    PARADAS = RotinaBase.PARADAS + [_parada(5, "PS-400", 44, "EMB D")]   # 3a parada no MERCADO BOM PRECO

    def setUp(self):
        super().setUp()
        self.conn.execute("INSERT INTO motoristas (cpf, nome, pin_hash, pin_salt, agent_id) "
                          "VALUES ('12345678901', 'João', 'x', 'y', ?)", (AGENT,))
        self.conn.commit()
        ec.garantir_tabelas(self.conn)

    def chegou(self, codigo, minutos_atras):
        self.conn.execute("UPDATE nucleo_paradas SET arrived_at = ?, situacao = 'EM_ROTA' WHERE id = ?",
                          (str(_min(-minutos_atras)), self.ids[codigo]))
        self.conn.commit()

    def perguntas(self):
        return {r["parada_id"]: r["chamado_id"] for r in self.conn.execute(
            "SELECT parada_id, chamado_id FROM esperas_cliente_perguntas")}

    def chamados_da_pergunta(self):
        return [r[0] for r in self.conn.execute(
            "SELECT DISTINCT chamado_id FROM esperas_cliente_perguntas ORDER BY chamado_id")]

    def zaps_pergunta(self):
        return [e for e in self.etapas() if e.startswith("PERGUNTA_30")]

    def test_tres_paradas_no_mesmo_local_uma_pergunta_um_chamado_um_whatsapp(self):
        self.chegou("PS-101", 31)
        self.chegou("PS-100", 33)             # a de chegada mais antiga e a perguntada
        self.chegou("PS-400", 32)
        self.assertEqual(self.rodar(0)["perguntas"], 1)
        self.assertEqual(self.zaps_pergunta(), [f"PERGUNTA_30_{self.ids['PS-100']}"])
        [chamado_id] = self.chamados_da_pergunta()
        self.assertEqual(self.perguntas(), {self.ids[c]: chamado_id for c in ("PS-100", "PS-101", "PS-400")})
        n = self.conn.execute("SELECT COUNT(*) FROM portal_chamados WHERE id != ?", (self.chamado["id"],)).fetchone()[0]
        self.assertEqual(n, 1)
        self.assertIn("há 33 min", self.duplo.de("whatsapp")[0]["texto"])
        self.assertEqual(self.rodar(1)["perguntas"], 0)       # segunda rodada nao pergunta nada
        self.assertEqual(len(self.zaps_pergunta()), 1)

    def test_duas_paradas_no_mesmo_local_uma_pergunta(self):
        self.chegou("PS-100", 31)
        self.chegou("PS-101", 31)
        self.assertEqual(self.rodar(0)["perguntas"], 1)
        self.assertEqual(len(self.zaps_pergunta()), 1)
        self.assertEqual(len(self.chamados_da_pergunta()), 1)
        self.assertEqual(set(self.perguntas()), {self.ids[c] for c in ("PS-100", "PS-101", "PS-400")})

    def test_irma_com_espera_aberta_nao_pergunta_nada(self):
        self.chegou("PS-100", 31)
        cur = self.conn.execute(
            "INSERT INTO esperas_cliente (rota_id, motivo, origem, canal, inicio_em, ciclo_em, criado_em, atualizado_em) "
            "VALUES (?, 'fechado', 'MOTORISTA', 'GRUPO', ?, ?, ?, ?)", (self.rota_id, *[str(_min(-2))] * 4))
        self.conn.execute("INSERT INTO esperas_cliente_paradas (espera_id, parada_id) VALUES (?, ?)",
                          (cur.lastrowid, self.ids["PS-400"]))   # so a irma tem espera
        self.conn.commit()
        self.assertEqual(self.rodar(0)["perguntas"], 0)
        self.assertEqual(self.perguntas(), {})
        self.assertEqual(self.duplo.chamadas, [])

    def test_local_com_espera_ja_encerrada_nao_pergunta(self):
        # rereview N6: espera encerrada por CHAMADO_RESOLVIDO e a parada ainda em aberto aos 35 min
        self.chegou("PS-200", 35)
        cur = self.conn.execute(
            "INSERT INTO esperas_cliente (rota_id, motivo, origem, estado, canal, inicio_em, ciclo_em, criado_em, "
            "atualizado_em, encerrada_em, encerrada_motivo) VALUES (?, 'nota', 'MOTORISTA', 'ENCERRADA', 'GRUPO', "
            "?, ?, ?, ?, ?, 'CHAMADO_RESOLVIDO')", (self.rota_id, *[str(_min(-20))] * 4, str(_min(-5))))
        self.conn.execute("INSERT INTO esperas_cliente_paradas (espera_id, parada_id) VALUES (?, ?)",
                          (cur.lastrowid, self.ids["PS-200"]))
        self.conn.commit()
        self.assertEqual(self.rodar(0)["perguntas"], 0)
        self.assertEqual(self.perguntas(), {})
        self.assertEqual(self.duplo.chamadas, [])

    def test_dois_locais_na_mesma_rota_duas_perguntas(self):
        self.chegou("PS-100", 31)
        self.chegou("PS-200", 35)
        self.assertEqual(self.rodar(0)["perguntas"], 2)
        self.assertEqual(sorted(self.zaps_pergunta()),
                         sorted([f"PERGUNTA_30_{self.ids['PS-100']}", f"PERGUNTA_30_{self.ids['PS-200']}"]))
        self.assertEqual(len(self.chamados_da_pergunta()), 2)

    def test_pergunta_so_entre_30_e_60_min_no_local(self):
        self.chegou("PS-200", 60)
        self.chegou("PS-300", 300)
        self.chegou("PS-100", 59)
        self.assertEqual(self.rodar(0)["perguntas"], 1)
        self.assertEqual(self.zaps_pergunta(), [f"PERGUNTA_30_{self.ids['PS-100']}"])
        self.assertNotIn(self.ids["PS-200"], self.perguntas())
        self.assertNotIn(self.ids["PS-300"], self.perguntas())
        self.assertEqual(ec.MAX_PERGUNTA, 60)

    # F6b: chamado da pergunta sem resposta ------------------------------------
    def _perguntado(self):
        self.chegou("PS-200", 31)
        self.assertEqual(self.rodar(0)["perguntas"], 1)
        return self.chamados_da_pergunta()[0]

    def _status(self, chamado_id):
        return rot.ch.buscar_chamado(self.conn, chamado_id)["status"]

    def test_pergunta_sem_resposta_com_a_parada_baixada_resolve_o_chamado_em_silencio(self):
        chamado_id = self._perguntado()
        self.assertEqual(self.rodar(1)["perguntas_encerradas"], 0)        # parada ainda em aberto
        self.assertEqual(self._status(chamado_id), rot.ch.STATUS_COM_ASSISTENTE)
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = ? WHERE id = ?",
                          (str(_min(2)), self.ids["PS-200"]))
        self.conn.commit()
        antes = len(self.duplo.chamadas)
        self.assertEqual(self.rodar(3)["perguntas_encerradas"], 1)
        self.assertEqual(self._status(chamado_id), rot.ch.STATUS_RESOLVIDO)
        self.assertEqual(len(self.duplo.chamadas), antes)                  # nada sai a ninguem
        self.assertEqual(self.rodar(4)["perguntas_encerradas"], 0)

    def test_pergunta_sem_resposta_de_rota_de_outro_dia_resolve(self):
        chamado_id = self._perguntado()
        self.conn.execute("UPDATE nucleo_rotas SET data_rota = ? WHERE id = ?",
                          ((T - timedelta(days=1)).date().isoformat(), self.rota_id))
        self.conn.commit()
        self.assertEqual(self.rodar(1)["perguntas_encerradas"], 1)
        self.assertEqual(self._status(chamado_id), rot.ch.STATUS_RESOLVIDO)

    def test_pergunta_com_fala_do_motorista_nao_e_resolvida(self):
        chamado_id = self._perguntado()
        c = rot.ch.buscar_chamado(self.conn, chamado_id)
        rot.ch.adicionar_mensagem(self.conn, c, rot.ch.ORIGEM_CLIENTE, "João", "o cliente ja vai receber")
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = ? WHERE id = ?",
                          (str(_min(2)), self.ids["PS-200"]))
        self.conn.commit()
        self.assertEqual(self.rodar(3)["perguntas_encerradas"], 0)
        self.assertEqual(self._status(chamado_id), rot.ch.STATUS_COM_ASSISTENTE)

    def test_pergunta_sem_resposta_em_modo_teste_so_lista(self):
        chamado_id = self._perguntado()
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = ? WHERE id = ?",
                          (str(_min(2)), self.ids["PS-200"]))
        self.conn.commit()
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            r = rot.rodar(self.config, agora=_min(3), modo_teste=True, conn=self.conn)
        self.assertEqual(r["perguntas_encerradas"], 1)
        self.assertEqual(self._status(chamado_id), rot.ch.STATUS_COM_ASSISTENTE)
        self.assertIn(str(chamado_id), saida.getvalue())


class TestRegra21NaRotina(RotinaBase):
    def setUp(self):
        super().setUp()
        self.config["assistente_whatsapp"] = {"ativo": True}
        self.config["whatsapp_notificacoes"] = dict(GATEWAY)
        p = mock.patch.object(ov, "ler_janela", return_value=[])   # grupo do embarcador sem mensagem
        self.ler = p.start()
        self.addCleanup(p.stop)

    def avisada(self):
        e = self.abrir_em(canal=None)
        av.avisar_inicio(self.conn, e, self.config, agora=T, envios=self.duplo.envios())
        return e

    def textos_embarcador(self):
        return [c["texto"] for c in self.duplo.de("whatsapp") if c["etapa"].startswith("COBRANCA")]

    def test_cobranca_2_leva_o_aviso_de_saida_quando_vai_seguir(self):
        self.avisada()
        self.rodar(7)
        self.rodar(14)
        um, dois = self.textos_embarcador()
        self.assertNotIn("segue a rota", um)
        self.assertIn("\nSem resposta até 10:21, o motorista segue a rota.", dois)

    def test_cobranca_2_sem_aviso_com_a_chave_nova_desligada(self):
        del self.config["assistente_whatsapp"]
        self.avisada()
        self.rodar(7)
        self.rodar(14)
        self.assertEqual(len(self.textos_embarcador()), 2)
        self.assertNotIn("segue a rota", " ".join(self.textos_embarcador()))

    def test_rotina_aos_21_le_o_grupo_e_nao_segue_se_nao_conseguiu(self):
        e = self.avisada()
        self.rodar(7)
        self.rodar(14)
        self.ler.assert_not_called()
        self.ler.return_value = None
        self.assertEqual(self.rodar(21)["escaladas"], 1)
        self.ler.assert_called_once()
        self.assertEqual(self.estado(e["id"])["estado"], "ABERTA")

    def test_rotina_aos_21_aplica_a_regra(self):
        e = self.avisada()
        self.rodar(7)
        self.rodar(14)
        r = self.rodar(21)
        self.assertEqual((r["escaladas"], r["erros"]), (1, 0))
        self.assertEqual(self.estado(e["id"])["encerrada_motivo"], "SEGUIU_SEM_RESPOSTA")
        antes = len(self.duplo.chamadas)
        r = self.rodar(22)
        self.assertEqual((r["escaladas"], r["encerradas"]), (0, 0))
        self.assertEqual(len(self.duplo.chamadas), antes)


if __name__ == "__main__":
    unittest.main()

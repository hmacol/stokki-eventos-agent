# -*- coding: utf-8 -*-
"""
test_ouvidos_whatsapp.py

Ouvidos do assistente de WhatsApp: quais grupos sao lidos, cursor por grupo, mensagem
normalizada, remetente resolvido e registro do que foi tratado. Gateway sempre injetado
(nenhuma chamada de rede). SQLite temporario.
    py -3.11 -m unittest nucleo.test_ouvidos_whatsapp -v
"""
import contextlib
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

import notificar_whatsapp  # noqa: E402
from nucleo import banco, casos_whatsapp as cw, espera_cliente as ec, grupos_embarcadores as ge  # noqa: E402
from nucleo import grupos_motoristas as gm, ouvidos_whatsapp as ov  # noqa: E402

AGORA = datetime(2026, 12, 25, 10, 0, 0)
CFG = {"base_url": "http://x/api", "api_key": "k", "sessao": "s"}
CONFIG = {"espera_cliente": {"ativo": True, "forcar_destino_whatsapp": ""}, "whatsapp_notificacoes": dict(CFG, ativo=True)}


def _config(trava, *piloto):
    """Assistente ligado com a trava de destino e os grupos de piloto dados (trava None = ausente)."""
    espera = {"ativo": True} if trava is None else {"ativo": True, "forcar_destino_whatsapp": trava}
    return dict(CONFIG, espera_cliente=espera, assistente_whatsapp={"ativo": True, "grupos_piloto": list(piloto)})
LID = "114662960058427@lid"


def _bruta(wa_id="W1", author="5511999990000@c.us", quando=AGORA, **extra):
    m = {"id": f"int-{wa_id}", "waMessageId": wa_id, "chatId": "g1@g.us", "chatName": "Fulano",
         "author": author, "from": "g1@g.us", "body": "preciso de ajuda", "type": "text",
         "direction": "incoming", "timestamp": int(quando.timestamp())}
    m.update(extra)
    return m


def _listar(*mensagens):
    chamadas = []

    def f(cfg, chat_id, desde, **opcoes):
        chamadas.append(desde)
        f.opcoes.append(opcoes)
        return list(mensagens)

    f.chamadas, f.opcoes = chamadas, []
    return f


def _resolver(telefone="5511999990000"):
    chamadas = []

    def f(cfg, lid):
        chamadas.append(lid)
        return telefone

    f.chamadas = chamadas
    return f


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        p.start()
        self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        ov.garantir_tabelas(self.conn)

    def cursor(self, grupo_id="g1@g.us"):
        r = self.conn.execute("SELECT ate FROM ouvidos_cursor WHERE grupo_id = ?", (grupo_id,)).fetchone()
        return r["ate"] if r else None


class TestNormalizar(unittest.TestCase):
    def test_normalizar_campos(self):
        m = ov.normalizar(_bruta(metadata={"quotedMessage": {"id": "x", "body": "o motorista esta ai"}}), "g1@g.us")
        self.assertEqual(m, {"wa_id": "W1", "grupo_id": "g1@g.us", "autor": "5511999990000@c.us",
                             "de": "5511999990000", "nome": "Fulano", "texto": "preciso de ajuda",
                             "tipo": "texto", "quando": AGORA, "citada": "o motorista esta ai",
                             "citada_id": "x", "propria": False})
        lid = ov.normalizar(_bruta(author=LID), "g1@g.us")
        self.assertEqual((lid["de"], lid["autor"], lid["citada"]), ("", LID, ""))
        self.assertEqual(ov.normalizar(_bruta(type="voice", body=""), "g")["tipo"], "audio")
        self.assertEqual(ov.normalizar(_bruta(type="unknown", body="", mediaMimetype="audio/ogg"), "g")["tipo"],
                         "audio")
        self.assertEqual(ov.normalizar(_bruta(type="unknown", body=""), "g")["tipo"], "outro")
        self.assertEqual(ov.normalizar(_bruta(waMessageId=None), "g")["wa_id"], "int-W1")
        self.assertIsNone(ov.normalizar(_bruta(waMessageId=None, id=None), "g"))
        self.assertIsNone(ov.normalizar(_bruta(timestamp=None), "g"))

    def test_citada_id_propria_e_foto(self):
        m = ov.normalizar(_bruta(metadata={"quotedMessage": {"id": "Q1", "body": "x"}}), "g")
        self.assertEqual((m["citada_id"], m["tipo"], m["propria"]), ("Q1", "texto", False))
        for metadata in (None, {}, {"quotedMessage": None}):
            self.assertEqual(ov.normalizar(_bruta(metadata=metadata), "g")["citada_id"], "")
        self.assertIs(ov.normalizar(_bruta(direction="outgoing"), "g")["propria"], True)
        self.assertEqual(ov.normalizar(_bruta(type="image", body="legenda"), "g")["tipo"], "foto")
        self.assertEqual(ov.normalizar(_bruta(type="unknown", body="", mediaMimetype="image/jpeg"), "g")["tipo"],
                         "foto")


class TestLeitura(Base):
    def ler(self, listar, resolver=None, agora=AGORA):
        return ov.ler_novas(self.conn, CFG, "g1@g.us", agora, listar=listar, resolver=resolver or _resolver())

    def test_lid_resolvido_uma_vez_e_guardado(self):
        r = _resolver()
        a = self.ler(_listar(_bruta("W1", author=LID)), r)
        b = self.ler(_listar(_bruta("W2", author=LID)), r)
        self.assertEqual([a[0]["de"], b[0]["de"]], ["5511999990000"] * 2)
        self.assertEqual(r.chamadas, [LID])

    def test_lid_sem_telefone_nao_sai_e_tenta_de_novo(self):
        r = _resolver(None)
        listar = _listar(_bruta("W1", author=LID))
        with self.assertLogs("nucleo.ouvidos_whatsapp", "WARNING"):
            self.assertEqual(self.ler(listar, r), [])
            self.assertEqual(self.ler(listar, r), [])
        self.assertEqual(r.chamadas, [LID, LID])

    def test_para_na_mensagem_de_lid_nao_resolvido(self):
        listar = _listar(_bruta("W1", quando=AGORA - timedelta(minutes=3)),
                         _bruta("W2", author=LID, quando=AGORA - timedelta(seconds=90)),
                         _bruta("W3", quando=AGORA - timedelta(minutes=1)))
        with self.assertLogs("nucleo.ouvidos_whatsapp", "WARNING") as log:
            primeira = self.ler(listar, _resolver(None))
        self.assertEqual([m["wa_id"] for m in primeira], ["W1"])
        self.assertEqual(len(log.output), 1)
        for segredo in (LID, "Fulano", "preciso de ajuda", "5511999990000"):
            self.assertNotIn(segredo, log.output[0])
        ov.registrar(self.conn, primeira[0], "MOTORISTA", "NAO_E_AJUDA")
        ov.avancar_cursor(self.conn, "g1@g.us", primeira[0]["quando"])
        self.assertEqual([m["wa_id"] for m in self.ler(listar)], ["W2", "W3"])

    def test_retidas_diz_o_que_segurou_a_leitura(self):
        listar = _listar(_bruta("W1"), _bruta("W2", author=LID))
        for telefone, esperado in ((None, [AGORA]), ("5511900000001", [])):
            retidas = []
            with self.assertLogs("nucleo.ouvidos_whatsapp", "WARNING") if esperado else contextlib.nullcontext():
                ov.ler_novas(self.conn, CFG, "g1@g.us", AGORA, listar=listar, resolver=_resolver(telefone),
                             retidas=retidas)
            self.assertEqual(retidas, esperado)

    def test_sem_comitar_a_transacao_de_quem_chamou_desfaz_tudo(self):
        self.conn.execute("BEGIN IMMEDIATE")
        ov.registrar(self.conn, ov.normalizar(_bruta("W1"), "g1@g.us"), "MOTORISTA", "CASO", comitar=False)
        ov.avancar_cursor(self.conn, "g1@g.us", AGORA, comitar=False)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual((ov.ja_tratada(self.conn, "W1"), self.cursor()), (False, None))

    def test_lido_ate(self):
        self.assertIsNone(ov.lido_ate(self.conn, "g1@g.us"))
        for quando in (AGORA, AGORA + timedelta(minutes=1)):
            ov.marcar_lido(self.conn, "g1@g.us", quando)
            self.assertEqual(ov.lido_ate(self.conn, "g1@g.us"), quando)
        self.assertIsNone(ov.lido_ate(self.conn, "g2@g.us"))

    def _lid_no_meio(self, idade):
        listar = _listar(_bruta("W1", quando=AGORA - timedelta(minutes=4)),
                         _bruta("W2", author=LID, quando=AGORA - idade),
                         _bruta("W3", quando=AGORA - timedelta(minutes=1)))
        with self.assertLogs("nucleo.ouvidos_whatsapp", "WARNING") as log:
            novas = self.ler(listar, _resolver(None))
        self.assertEqual(len(log.output), 1)
        for segredo in (LID, "Fulano", "preciso de ajuda", "5511999990000"):
            self.assertNotIn(segredo, log.output[0])
        return [(m["wa_id"], m["de"]) for m in novas]

    def test_lid_nao_resolvido_ha_mais_de_2_min_sai_como_desconhecido(self):
        self.assertEqual(self._lid_no_meio(timedelta(minutes=3)),
                         [("W1", "5511999990000"), ("W2", ""), ("W3", "5511999990000")])

    def test_lid_nao_resolvido_no_limite(self):
        self.assertEqual([w for w, _ in self._lid_no_meio(timedelta(minutes=2))], ["W1", "W2", "W3"])

    def test_ler_novas_pede_tambem_as_enviadas(self):
        listar = _listar(_bruta("W1", direction="outgoing"))
        self.assertEqual([m["propria"] for m in self.ler(listar)], [True])
        self.assertEqual(listar.opcoes, [{"incluir_enviadas": True}])

    def test_propria_com_lid_nao_segura_a_leitura(self):
        r = _resolver(None)
        listar = _listar(_bruta("W1", author=LID, direction="outgoing"), _bruta("W2"))
        self.assertEqual([m["wa_id"] for m in self.ler(listar, r)], ["W1", "W2"])
        self.assertEqual(r.chamadas, [])

    def test_mesma_mensagem_nao_volta(self):
        listar = _listar(_bruta("W1"))
        primeira = self.ler(listar)
        ov.registrar(self.conn, primeira[0], "MOTORISTA", "NAO_E_AJUDA")
        self.assertTrue(ov.ja_tratada(self.conn, "W1"))
        self.assertEqual(self.ler(listar), [])

    def test_item_repetido_entre_paginas_sai_uma_vez(self):
        listar = _listar(_bruta("W1"), _bruta("W1"))
        self.assertEqual([m["wa_id"] for m in self.ler(listar)], ["W1"])
        janela = ov.ler_janela(self.conn, CFG, "g1@g.us", AGORA, listar=listar, resolver=_resolver())
        self.assertEqual([m["wa_id"] for m in janela], ["W1"])

    def test_le_sempre_os_ultimos_15_min_esteja_o_cursor_onde_estiver(self):
        listar = _listar()
        self.ler(listar)
        for cursor in (AGORA - timedelta(days=3), AGORA - timedelta(minutes=2)):
            self.conn.execute("INSERT OR REPLACE INTO ouvidos_cursor VALUES ('g1@g.us', ?)", (ec._txt(cursor),))
            self.conn.commit()
            self.ler(listar)
        self.assertEqual(listar.chamadas, [AGORA - timedelta(minutes=15)] * 3)

    def test_mensagem_com_hora_anterior_ao_cursor_e_lida_e_a_ja_tratada_nao_volta(self):
        """A das 9h55 so chegou ao gateway depois de a das 9h57 ter sido tratada."""
        das_57 = _bruta("W57", quando=AGORA - timedelta(minutes=3))
        tratada, = self.ler(_listar(das_57))
        ov.registrar(self.conn, tratada, "EMBARCADOR", "CASO")
        ov.avancar_cursor(self.conn, "g1@g.us", tratada["quando"])
        das_55 = _bruta("W55", quando=AGORA - timedelta(minutes=5))
        self.assertEqual([m["wa_id"] for m in self.ler(_listar(das_55, das_57))], ["W55"])

    def test_ler_novas_nao_avanca_o_cursor(self):
        novas = self.ler(_listar(_bruta("W1", quando=AGORA - timedelta(minutes=2))))
        self.assertEqual(len(novas), 1)
        self.assertIsNone(self.cursor())
        ov.avancar_cursor(self.conn, "g1@g.us", AGORA - timedelta(minutes=2))
        self.assertEqual(self.cursor(), "2026-12-25 09:58:00")

    def test_avancar_cursor_nao_volta(self):
        ov.avancar_cursor(self.conn, "g1@g.us", AGORA)
        ov.avancar_cursor(self.conn, "g1@g.us", AGORA - timedelta(minutes=5))
        self.assertEqual(self.cursor(), "2026-12-25 10:00:00")

    def test_cursor_nao_anda_quando_o_gateway_falha(self):
        ov.avancar_cursor(self.conn, "g1@g.us", AGORA)
        self.assertIsNone(self.ler(lambda cfg, chat_id, desde, **opcoes: None, agora=AGORA + timedelta(minutes=5)))
        self.assertEqual(self.cursor(), "2026-12-25 10:00:00")

    def test_ler_janela_none_na_falha_do_gateway(self):
        self.assertIsNone(ov.ler_janela(self.conn, CFG, "g1@g.us", AGORA, listar=lambda *a: None))
        self.assertEqual(ov.ler_janela(self.conn, CFG, "g1@g.us", AGORA, listar=_listar()), [])

    def test_ler_janela_nao_grava_cursor_nem_mensagem(self):
        desde = AGORA - timedelta(hours=1)
        listar = _listar(_bruta("W1", author=LID))
        r = ov.ler_janela(self.conn, CFG, "g1@g.us", desde, listar=listar, resolver=_resolver())
        self.assertEqual((listar.chamadas, r[0]["de"]), ([desde], "5511999990000"))
        self.assertIsNone(self.cursor())
        self.assertFalse(ov.ja_tratada(self.conn, "W1"))

    def test_registrar_sem_texto_por_padrao(self):
        msg = ov.normalizar(_bruta("W1"), "g1@g.us")
        ov.registrar(self.conn, msg, "MOTORISTA", "NAO_E_AJUDA")
        ov.registrar(self.conn, dict(msg, wa_id="W2"), "EMBARCADOR", "RESPOSTA", "ok", 7, guardar_texto=True)
        ov.registrar(self.conn, msg, "MOTORISTA", "OUTRO")   # repetida: ignorada
        linhas = [tuple(r) for r in self.conn.execute(
            "SELECT wa_id, tratamento, texto, espera_id, quando FROM ouvidos_mensagens ORDER BY id")]
        self.assertEqual(linhas, [("W1", "NAO_E_AJUDA", None, None, "2026-12-25 10:00:00"),
                                  ("W2", "RESPOSTA", "preciso de ajuda", 7, "2026-12-25 10:00:00")])

    def test_garantir_tabelas_nao_comita_transacao_alheia(self):
        self.conn.execute("BEGIN IMMEDIATE")
        ov.garantir_tabelas(self.conn)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()


class TestLeituraDaSessao(unittest.TestCase):
    """Uma leitura da conta inteira por rodada: o gateway limita as requisicoes por origem."""
    DESDE = AGORA - timedelta(minutes=15)

    def leitura(self, da_sessao):
        self.sessao, self.por_grupo = [], []

        def listar_sessao(cfg, desde, **opcoes):
            self.sessao.append((desde, opcoes))
            return da_sessao

        def listar_grupo(cfg, chat_id, desde, **opcoes):
            self.por_grupo.append(chat_id)
            return [_bruta("RELIDA", chatId=chat_id)]

        return ov.LeituraDaSessao(listar_sessao=listar_sessao, listar_grupo=listar_grupo)

    def ids(self, mensagens):
        return [m["waMessageId"] for m in mensagens]

    def test_uma_leitura_serve_todos_os_grupos(self):
        listar = self.leitura([_bruta("A1", chatId="a@g.us"), _bruta("B1", chatId="b@g.us"),
                               _bruta("A2", chatId="a@g.us"), _bruta("P1", chatId="5511@c.us")])
        self.assertEqual(self.ids(listar(CFG, "a@g.us", self.DESDE, incluir_enviadas=True)), ["A1", "A2"])
        self.assertEqual(self.ids(listar(CFG, "b@g.us", self.DESDE, incluir_enviadas=True)), ["B1"])
        self.assertEqual(listar(CFG, "c@g.us", self.DESDE, incluir_enviadas=True), [])
        self.assertEqual((self.sessao, self.por_grupo), ([(self.DESDE, {"incluir_enviadas": True})], []))

    def test_filtra_as_enviadas_e_o_corte_de_cada_chamada(self):
        antiga = _bruta("A0", chatId="a@g.us", quando=AGORA - timedelta(minutes=10))
        listar = self.leitura([antiga, _bruta("A1", chatId="a@g.us", direction="outgoing"),
                               _bruta("B1", chatId="b@g.us", quando=AGORA - timedelta(minutes=10))])
        self.assertEqual(self.ids(listar(CFG, "a@g.us", self.DESDE)), ["A0"])
        self.assertEqual(listar(CFG, "b@g.us", AGORA - timedelta(minutes=5), incluir_enviadas=True), [])
        self.assertEqual(self.por_grupo, [])

    def test_a_releitura_do_mesmo_grupo_vai_ao_gateway_so_por_ele(self):
        listar = self.leitura([_bruta("A1", chatId="a@g.us")])
        listar(CFG, "a@g.us", self.DESDE, incluir_enviadas=True)
        self.assertEqual(self.ids(listar(CFG, "a@g.us", self.DESDE, incluir_enviadas=True)), ["RELIDA"])
        self.assertEqual((len(self.sessao), self.por_grupo), (1, ["a@g.us"]))

    def test_corte_anterior_ao_da_leitura_da_sessao_vai_por_grupo(self):
        listar = self.leitura([_bruta("A1", chatId="a@g.us")])
        listar(CFG, "a@g.us", self.DESDE)
        self.assertEqual(self.ids(listar(CFG, "b@g.us", self.DESDE - timedelta(hours=1))), ["RELIDA"])
        self.assertEqual((len(self.sessao), self.por_grupo), (1, ["b@g.us"]))

    def test_atraso_e_o_tempo_entre_a_leitura_da_conta_e_o_pedido_do_grupo(self):
        listar = self.leitura([_bruta("A1", chatId="a@g.us")])
        listar(CFG, "a@g.us", self.DESDE)
        listar(CFG, "b@g.us", self.DESDE + timedelta(seconds=40))
        self.assertEqual((ov.atraso_da_leitura(listar, "a@g.us"), ov.atraso_da_leitura(listar, "b@g.us")),
                         (timedelta(0), timedelta(seconds=40)))
        listar(CFG, "b@g.us", self.DESDE + timedelta(seconds=50))   # releitura: fresca, direto do gateway
        self.assertEqual(ov.atraso_da_leitura(listar, "b@g.us"), timedelta(0))
        self.assertEqual(ov.atraso_da_leitura(_listar(), "a@g.us"), timedelta(0))

    def test_gateway_fora_falha_todos_sem_uma_requisicao_por_grupo(self):
        listar = self.leitura(None)
        self.assertIsNone(listar(CFG, "a@g.us", self.DESDE))
        self.assertIsNone(listar(CFG, "b@g.us", self.DESDE))
        self.assertEqual((len(self.sessao), self.por_grupo), (1, []))


class TestEquipe(unittest.TestCase):
    def test_eh_da_equipe_ignora_nono_digito_e_ddi(self):
        config = {"assistente_whatsapp": {"numeros_equipe": ["+55 (11) 99999-0000"]}}
        self.assertEqual(ov.equipe(config), {"5511999990000"})
        for numero in ("5511999990000", "11999990000", "1199990000", "551199990000"):
            self.assertTrue(ov.eh_da_equipe(numero, config), numero)
        for numero in ("5521999990000", "5511999990001", ""):
            self.assertFalse(ov.eh_da_equipe(numero, config), numero)
        self.assertFalse(ov.eh_da_equipe("5511999990000", {}))


class _BaseMotoristas(Base):
    def _motorista(self, nome, agent_id, grupo_id, telefone="(11) 99999-0000", cpf="11111111111"):
        agora = banco.agora()
        cur = self.conn.execute(
            "INSERT INTO bd_motoristas (NOME_MOTORISTA, TELEFONE_MOTORISTA, CPF_MOTORISTA, AGENT_ID_VUUPT, ATIVO, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,'SIM',?,?)", (nome, telefone, cpf, agent_id, agora, agora))
        self.conn.execute("INSERT OR IGNORE INTO motoristas (cpf, nome, pin_hash, pin_salt) VALUES (?,?,'h','s')",
                          (cpf, nome))
        self.conn.execute("UPDATE motoristas SET agent_id = ? WHERE cpf = ?", (agent_id, cpf))
        self.conn.commit()
        if grupo_id:
            gm.confirmar(self.conn, cur.lastrowid, grupo_id, f"FRESHLOG + {nome}", "nome", "hugo")


class TestGruposLidos(_BaseMotoristas):
    def lidos(self, *sombra, envio_real=False, config=CONFIG, **assistente):
        config = dict(config, assistente_whatsapp=dict(assistente, grupos_sombra=list(sombra)))
        return ov.grupos_lidos(self.conn, config, AGORA, envio_real)

    def test_motorista_sem_rota_entra(self):
        self._motorista("ANA", 1, "g1@g.us")
        self.assertEqual(self.lidos("g1@g.us"), [{
            "grupo_id": "g1@g.us", "grupo_nome": "FRESHLOG + ANA", "papel": "MOTORISTA", "agent_ids": [1],
            "telefones": {"1199990000"}, "motorista": {"cpf": "11111111111", "nome": "ANA", "agent_id": 1},
            "sender_ids": []}])

    def test_eh_do_motorista_casa_com_ddi_e_sem_nono_digito(self):
        self._motorista("ANA", 1, "g1@g.us", telefone="(31) 98888-7777")
        grupo = self.lidos("g1@g.us")[0]
        for de in ("5531988887777", "553188887777"):
            self.assertTrue(ov.eh_do_motorista(de, grupo), de)
        for de in ("5531988887778", "5511988887777", ""):
            self.assertFalse(ov.eh_do_motorista(de, grupo), de)

    def test_motorista_sem_cadastro_ativo_fica_de_fora(self):
        self._motorista("ANA", 1, "g1@g.us")
        self.conn.execute("UPDATE motoristas SET ativo = 0")
        self.conn.commit()
        self.assertEqual(self.lidos("g1@g.us"), [])

    def test_dupla_no_agente_grupo_de_pessoa_inativa_nao_e_lido(self):
        self._motorista("ANA", 1, "g1@g.us")
        self._motorista("BIA", 1, None, telefone="11888880000", cpf="22222222222")
        self.conn.execute("UPDATE motoristas SET ativo = 0 WHERE cpf = '11111111111'")
        self.conn.commit()
        self.assertEqual(self.lidos("g1@g.us"), [])

    def test_dupla_no_agente_cada_grupo_sai_com_o_seu_motorista(self):
        self._motorista("ANA", 1, None)
        self._motorista("CAIO", 1, "g2@g.us", telefone="11888880000", cpf="22222222222")
        r = self.lidos("g2@g.us")
        self.assertEqual([(g["motorista"]["nome"], g["telefones"]) for g in r], [("CAIO", {"1188880000"})])

    def test_grupo_de_dois_motoristas_fica_com_o_primeiro(self):
        self._motorista("ANA", 1, "g1@g.us")
        self._motorista("BIA", 2, "g1@g.us", telefone="11888880000", cpf="22222222222")
        with self.assertLogs("nucleo.ouvidos_whatsapp", "WARNING"):
            r = self.lidos("g1@g.us")
        self.assertEqual([g["motorista"]["nome"] for g in r], ["ANA"])

    def test_embarcador_entra_sem_acionamento(self):
        ge.confirmar(self.conn, 22, "e1@g.us", "Grupo", "hugo")
        ge.confirmar(self.conn, 11, "e1@g.us", "Grupo", "hugo")
        self.assertEqual(self.lidos("e1@g.us"), [{
            "grupo_id": "e1@g.us", "grupo_nome": "Grupo", "papel": "EMBARCADOR", "agent_ids": [],
            "telefones": set(), "motorista": None, "sender_ids": [11, 22]}])

    def test_tratativas_entra(self):
        r = self.lidos("t@g.us", tratativas={"grupo_id": "t@g.us"})
        self.assertEqual([(g["grupo_id"], g["papel"]) for g in r], [("t@g.us", "TRATATIVAS")])
        self.assertEqual(self.lidos("t@g.us"), [])
        self.assertEqual(self.lidos(tratativas={"grupo_id": "t@g.us"}), [])   # configurado, fora da sombra

    def test_envio_real_le_o_tratativas_fora_do_piloto(self):
        ge.confirmar(self.conn, 11, "e1@g.us", "A", "hugo")
        for config, piloto in ((CONFIG, ["e1@g.us"]), (_config("5511900000000"), [])):
            r = self.lidos(envio_real=True, config=config, grupos_piloto=piloto, tratativas={"grupo_id": "t@g.us"})
            self.assertEqual([g["papel"] for g in r if g["grupo_id"] == "t@g.us"], ["TRATATIVAS"], config)

    def test_sombra_so_le_a_lista_dela(self):
        self._motorista("ANA", 1, "g1@g.us")
        ge.confirmar(self.conn, 11, "e1@g.us", "A", "hugo")
        self.assertEqual([g["grupo_id"] for g in self.lidos("g1@g.us")], ["g1@g.us"])
        self.assertEqual(self.lidos(), [])
        # sem vinculo nao entra, mesmo citado na lista
        self.assertEqual(self.lidos("outro@g.us"), [])
        # o filtro do envio real nao vale na sombra
        self.assertEqual(len(self.lidos("g1@g.us", "e1@g.us", grupos_piloto=["e1@g.us"])), 2)

    def test_envio_real_usa_o_filtro_do_piloto(self):
        self._motorista("ANA", 1, "g1@g.us")
        ge.confirmar(self.conn, 11, "e1@g.us", "A", "hugo")
        ids = lambda **kw: [g["grupo_id"] for g in self.lidos(envio_real=True, **kw)]
        self.assertEqual(ids(), ["g1@g.us", "e1@g.us"])
        self.assertEqual(ids(grupos_piloto=["e1@g.us"]), ["e1@g.us"])
        self.assertEqual(ids(config=_config("5511900000000")), [])

    def test_envio_real_so_le_grupo_em_que_o_envio_e_real(self):
        ge.confirmar(self.conn, 11, "e1@g.us", "A", "hugo")
        ge.confirmar(self.conn, 22, "e2@g.us", "B", "hugo")
        numero = "5511900000000"
        for trava, piloto, esperado in ((numero, [], []), (numero, [""], []), (numero, ["e2@g.us"], ["e2@g.us"]),
                                        ("", [], ["e1@g.us", "e2@g.us"]), ("", [""], ["e1@g.us", "e2@g.us"]),
                                        ("", ["e2@g.us"], ["e2@g.us"]), (None, ["e2@g.us"], [])):
            r = self.lidos(envio_real=True, config=_config(trava), ativo=True, grupos_piloto=piloto)
            self.assertEqual([g["grupo_id"] for g in r], esperado, (trava, piloto))

    def test_motorista_vence_embarcador(self):
        self._motorista("ANA", 1, "g1@g.us")
        ge.confirmar(self.conn, 11, "g1@g.us", "A", "hugo")
        with self.assertLogs("nucleo.ouvidos_whatsapp", "WARNING") as logs:
            r = self.lidos("g1@g.us")
        self.assertEqual([g["papel"] for g in r], ["MOTORISTA"])
        self.assertNotIn("g1@g.us", "\n".join(logs.output))   # o id do grupo pode trazer telefone
        self.assertIn("MOTORISTA", logs.output[0])


class TestPapelDaMensagem(Base):
    CONFIG = {"assistente_whatsapp": {"numeros_equipe": ["5511977776666"]}}
    MOTORISTA = {"papel": "MOTORISTA", "telefones": {"1199990000"}}
    EMBARCADOR = {"papel": "EMBARCADOR", "telefones": set()}
    TRATATIVAS = {"papel": "TRATATIVAS", "telefones": set()}

    def papel(self, grupo, de="5511999990000", propria=False, wa_id="W1", texto=""):
        msg = {"wa_id": wa_id, "de": de, "propria": propria, "texto": texto}
        return ov.papel_da_mensagem(self.conn, msg, grupo, self.CONFIG)

    def test_propria_registrada_no_envio_e_do_assistente(self):
        self.conn.execute(notificar_whatsapp._SCHEMA)
        self.conn.execute("INSERT INTO notificacoes_whatsapp (criado_em, origem, tipo, situacao, id_mensagem) "
                          "VALUES ('x', 'o', 't', 'enviado', 'W1')")
        self.assertEqual(self.papel(self.MOTORISTA, propria=True), "ASSISTENTE")

    def test_propria_registrada_no_caso_e_do_assistente(self):
        cw.garantir_tabelas(self.conn)
        self.conn.execute("INSERT INTO assistente_eventos (caso_id, quando, tipo, papel, wa_id) "
                          "VALUES (1,'x','ACAO','ASSISTENTE','W1')")
        self.assertEqual(self.papel(self.MOTORISTA, propria=True), "ASSISTENTE")

    def test_propria_gravada_no_caso_como_equipe_continua_equipe(self):
        cw.garantir_tabelas(self.conn)
        self.conn.execute("INSERT INTO assistente_eventos (caso_id, quando, tipo, papel, wa_id) "
                          "VALUES (1,'x','MENSAGEM','EQUIPE','W1')")
        self.assertEqual(self.papel(self.MOTORISTA, propria=True), "EQUIPE")

    def test_propria_sem_registro_e_da_equipe(self):
        self.assertEqual(self.papel(self.MOTORISTA, propria=True), "EQUIPE")   # tabelas nem existem
        self.conn.execute(notificar_whatsapp._SCHEMA)
        self.conn.execute("INSERT INTO notificacoes_whatsapp (criado_em, origem, tipo, situacao, id_mensagem) "
                          "VALUES ('x', 'o', 't', 'enviado', '')")
        self.assertEqual(self.papel(self.EMBARCADOR, propria=True, wa_id=""), "EQUIPE")

    def test_propria_sem_registro_com_a_assinatura_e_do_assistente(self):
        texto = "Pode seguir.\n\n_Assistente Fresh Log_"
        for t in (texto, texto + " \n"):
            self.assertEqual(self.papel(self.MOTORISTA, propria=True, texto=t), "ASSISTENTE", repr(t))

    def test_assinatura_so_vale_para_mensagem_propria(self):
        self.assertEqual(self.papel(self.MOTORISTA, texto="Pode seguir.\n\n_Assistente Fresh Log_"), "MOTORISTA")

    def test_numero_da_equipe(self):
        for grupo in (self.MOTORISTA, self.EMBARCADOR):
            self.assertEqual(self.papel(grupo, de="5511977776666"), "EQUIPE")

    def test_grupo_de_motorista(self):
        self.assertEqual(self.papel(self.MOTORISTA), "MOTORISTA")
        self.assertEqual(self.papel(self.MOTORISTA, de="5511888880000"), "OUTRO")

    def test_grupo_de_embarcador(self):
        self.assertEqual(self.papel(self.EMBARCADOR), "EMBARCADOR")

    def test_tratativas_e_sempre_equipe(self):
        for de in ("5511999990000", ""):
            self.assertEqual(self.papel(self.TRATATIVAS, de=de), "EQUIPE")

    def test_sem_telefone_e_outro(self):
        for grupo in (self.MOTORISTA, self.EMBARCADOR):
            self.assertEqual(self.papel(grupo, de=""), "OUTRO")


if __name__ == "__main__":
    unittest.main()

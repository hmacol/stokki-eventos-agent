# -*- coding: utf-8 -*-
"""py -3.11 -m unittest test_notificar_whatsapp_espera"""
import os
import sqlite3
import unittest
from datetime import datetime
from unittest import mock

import notificar_whatsapp as nw

AGORA = datetime(2026, 12, 18, 10, 0)
ASSINATURA = "\n\n_Assistente Fresh Log_"
WA = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s", "grupo_id": "g@g.us",
      "intervalo_min_seg": 0}


def _config(forcar="ausente", **extra):
    """Com a trava, a chave espera_cliente.ativo vem ligada (sem ela nada sai)."""
    config = {"whatsapp_notificacoes": dict(WA)}
    if forcar != "ausente":
        config["espera_cliente"] = {"ativo": True, "forcar_destino_whatsapp": forcar, **extra}
    elif extra:
        config["espera_cliente"] = dict(extra)
    return config


def _sem_tela(caso):
    """A chave le so o config do teste (nunca a tela do banco de verdade)."""
    p = mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"})
    p.start()
    caso.addCleanup(p.stop)


def _avisar(config, espera_id=5, etapa="AVISO", conn=None, **kw):
    return nw.avisar_espera(espera_id, etapa, "grp@g.us", "Marchef Operacao", "oi", config,
                            conn=conn, agora=AGORA, dormir=mock.MagicMock(), **kw)


class Envio(unittest.TestCase):
    def setUp(self):
        _sem_tela(self)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_sem_a_chave_de_destino_nao_envia(self):
        for config in (_config(), _config(ativo=True), _config(None), _config("abc")):
            with mock.patch.object(nw, "despachar") as d:
                self.assertEqual(_avisar(config), "desligado")
            d.assert_not_called()

    def test_chave_desligada_nao_envia_nem_com_a_trava_de_envio_real(self):
        # rereview N3: chave desligada com espera ainda aberta (decisao pelo link ou pelo painel)
        for config in (_config("", ativo=False), {"whatsapp_notificacoes": dict(WA),
                                                   "espera_cliente": {"forcar_destino_whatsapp": ""}}):
            with mock.patch.object(nw, "despachar") as d, \
                    mock.patch.object(nw.integracao_openwa, "enviar_texto") as env:
                self.assertEqual(_avisar(config), "desligado")
            d.assert_not_called()
            env.assert_not_called()

    def test_piloto_manda_pro_numero_com_o_grupo_na_primeira_linha(self):
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(_avisar(_config("+55 (11) 90000-0000")), "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511900000000@c.us")
        self.assertEqual(d.call_args.args[3], "[teste → grupo Marchef Operacao]\noi")
        self.assertEqual(d.call_args.args[1], nw.ORIGEM_ESPERA_PILOTO)
        self.assertEqual(d.call_args.args[4], "espera:5:AVISO")

    def test_real_manda_pro_grupo(self):
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(_avisar(_config("")), "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "grp@g.us")
        self.assertEqual(d.call_args.args[3], "oi")
        self.assertEqual(d.call_args.args[1], nw.ORIGEM_ESPERA)

    def test_etapas_diferentes_nao_caem_na_janela_de_repeticao(self):
        config = _config("")
        with mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m")) as env:
            self.assertEqual(_avisar(config, etapa="AVISO", conn=self.conn), "enviado")
            self.assertEqual(_avisar(config, etapa="COBRANCA_1", conn=self.conn), "enviado")
            self.assertEqual(_avisar(config, etapa="AVISO", conn=self.conn), "nao_enviado")
            self.assertEqual(env.call_count, 2)

    def test_teto_proprio_de_150_nao_soma_com_o_interno(self):
        config = _config("", teto_diario=2)
        with mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m")):
            self.assertEqual(_avisar(config, espera_id=1, conn=self.conn), "enviado")
            self.assertEqual(_avisar(config, espera_id=2, conn=self.conn), "enviado")
            self.assertEqual(_avisar(config, espera_id=3, conn=self.conn), "nao_enviado")
        self.assertEqual(nw.TETO_ESPERA_PADRAO, 150)
        self.assertEqual(nw._teto(WA, nw.ORIGEM_ESPERA, _config("")), 150)
        self.assertEqual(nw._teto(WA, nw.ORIGEM_ESPERA_PILOTO, _config("", teto_diario=7)), 7)
        # as esperas nao gastam o balde interno (alertas)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, "alerta_qualquer"), 0)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, nw.ORIGEM_ESPERA), 2)


def _config_assistente(forcar="", assistente=True, **extra):
    config = _config(forcar)
    config["assistente_whatsapp"] = {"ativo": assistente, **extra}
    return config


def _assistente(config, assinatura="parada:9", conn=None, **kw):
    return nw.avisar_assistente(assinatura, "grp@g.us", "Marchef Operacao", "oi", config,
                                conn=conn, agora=AGORA, dormir=mock.MagicMock(), **kw)


class Assistente(unittest.TestCase):
    def setUp(self):
        _sem_tela(self)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_grupo_piloto_envia_no_proprio_grupo_sem_prefixo(self):
        config = _config_assistente("5511900000000", grupos_piloto=[" grp@g.us "])
        self.assertEqual(nw.grupos_piloto(config), {"grp@g.us"})
        for enviar, origem, texto in ((_avisar, nw.ORIGEM_ESPERA, "oi"),
                                      (_assistente, nw.ORIGEM_ASSISTENTE, "oi" + ASSINATURA)):
            with mock.patch.object(nw, "despachar", return_value="enviado") as d:
                self.assertEqual(enviar(config), "enviado")
            self.assertEqual(d.call_args.kwargs["grupo_id"], "grp@g.us")
            self.assertEqual(d.call_args.args[3], texto)
            self.assertEqual(d.call_args.args[1], origem)

    def test_grupo_piloto_com_assistente_desligado_segue_a_trava(self):
        config = _config_assistente("5511900000000", assistente=False, grupos_piloto=["grp@g.us"])
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(_avisar(config), "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511900000000@c.us")
        self.assertEqual(d.call_args.args[3], "[teste → grupo Marchef Operacao]\noi")
        self.assertEqual(d.call_args.args[1], nw.ORIGEM_ESPERA_PILOTO)

    def test_grupo_fora_do_piloto_segue_a_trava(self):
        self.assertEqual(nw.grupos_piloto({}), set())
        config = _config_assistente("5511900000000", grupos_piloto=["outro@g.us"])
        for enviar, origem, fim in ((_avisar, nw.ORIGEM_ESPERA_PILOTO, ""),
                                    (_assistente, nw.ORIGEM_ASSISTENTE, ASSINATURA)):
            with mock.patch.object(nw, "despachar", return_value="enviado") as d:
                self.assertEqual(enviar(config), "enviado")
            self.assertEqual(d.call_args.kwargs["grupo_id"], "5511900000000@c.us")
            self.assertEqual(d.call_args.args[3], "[teste → grupo Marchef Operacao]\noi" + fim)
            self.assertEqual(d.call_args.args[1], origem)
        # sem a trava de destino, nem o grupo do piloto recebe
        config = _config_assistente("ausente", grupos_piloto=["grp@g.us"])
        config["espera_cliente"] = {"ativo": True}
        with mock.patch.object(nw, "despachar") as d:
            self.assertEqual(_avisar(config), "desligado")
            self.assertEqual(_assistente(config), "desligado")
        d.assert_not_called()

    def test_avisar_assistente_desligado_sem_a_chave_nova(self):
        for config in (_config(""), _config_assistente(assistente=False, grupos_piloto=["grp@g.us"])):
            with mock.patch.object(nw, "despachar") as d, \
                    mock.patch.object(nw.integracao_openwa, "enviar_texto") as env:
                self.assertEqual(_assistente(config), "desligado")
            d.assert_not_called()
            env.assert_not_called()

    def test_avisar_assistente_nao_depende_da_espera_no_cliente_e_leva_as_mencoes(self):
        config = _config_assistente()
        config["espera_cliente"]["ativo"] = False
        with mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m")) as env:
            self.assertEqual(_assistente(config, conn=self.conn, mencoes=["5511900000001"]), "enviado")
            self.assertEqual(_assistente(config, assinatura="x", conn=self.conn), "enviado")
        self.assertEqual([c.kwargs for c in env.call_args_list], [{"mencoes": ["5511900000001"]}, {}])

    def test_avisar_assistente_assinatura(self):
        config = _config_assistente()
        with mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m")) as env:
            self.assertEqual(_assistente(config, conn=self.conn), "enviado")
            self.assertEqual(_assistente(config, conn=self.conn), "nao_enviado")
            self.assertEqual(_assistente(config, assinatura="audio:3", conn=self.conn), "enviado")
        self.assertEqual(env.call_count, 2)
        self.assertEqual(
            self.conn.execute("SELECT DISTINCT origem, tipo, assinatura FROM notificacoes_whatsapp "
                              "WHERE situacao = 'enviado' ORDER BY id").fetchall(),
            [("assistente_whatsapp", "assistente_whatsapp", "assistente:parada:9"),
             ("assistente_whatsapp", "assistente_whatsapp", "assistente:audio:3")])

    def test_texto_ja_assinado_nao_ganha_outra_assinatura(self):
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            nw.avisar_assistente("x", "grp@g.us", "Marchef", "oi" + ASSINATURA, _config_assistente())
        self.assertEqual(d.call_args.args[3], "oi" + ASSINATURA)

    def test_envio_real_no_grupo(self):
        numero = "5511900000000"
        for config, esperado in (
                (_config_assistente(""), True),
                (_config_assistente("ausente"), False),
                (_config_assistente(numero), False),
                (_config_assistente(numero, grupos_piloto=[""]), False),
                (_config_assistente(numero, grupos_piloto=["outro@g.us"]), False),
                (_config_assistente(numero, grupos_piloto=["grp@g.us"]), True),
                (_config_assistente(numero, assistente=False, grupos_piloto=["grp@g.us"]), False),
                (dict(_config_assistente(""), whatsapp_notificacoes={}), False)):
            self.assertIs(nw.envio_real_no_grupo(config, "grp@g.us"), esperado, config)
        self.assertIs(nw.envio_real_no_grupo(_config_assistente(""), ""), False)

    def test_teto_proprio_da_origem_assistente(self):
        config = _config_assistente(teto_diario=2)
        with mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m")):
            for n, esperado in ((1, "enviado"), (2, "enviado"), (3, "nao_enviado")):
                self.assertEqual(_assistente(config, assinatura=str(n), conn=self.conn), esperado)
        self.assertEqual(nw._teto(WA, nw.ORIGEM_ASSISTENTE, _config_assistente()), 150)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, nw.ORIGEM_ASSISTENTE), 2)
        # nao gasta o balde interno (alertas) nem o das esperas
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, "alerta_qualquer"), 0)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, nw.ORIGEM_ESPERA), 0)


class Logistica(unittest.TestCase):
    """Final F4: o aviso a logistica (escalada, orientacao OUTRA) passa pelo avisar_espera: mesma trava,
    copia de piloto com o nome do grupo e o mesmo balde de 150/dia (nao o interno de 20)."""

    def setUp(self):
        _sem_tela(self)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        from nucleo import espera_cliente_avisos   # import tardio: so esta classe precisa do nucleo
        self.logistica = espera_cliente_avisos.envios_padrao().logistica

    def _config(self, forcar, **wa):
        config = _config(forcar)
        config["whatsapp_notificacoes"].update(wa)
        return config

    def test_grupo_da_logistica_ou_o_interno(self):
        self.assertEqual(nw.grupo_logistica(self._config("", grupo_logistica_id="log@g.us")), "log@g.us")
        self.assertEqual(nw.grupo_logistica(self._config("")), "g@g.us")      # o mesmo do despachar sem destino
        self.assertIsNone(nw.grupo_logistica({}))

    def test_trava_ausente_nao_manda(self):
        with mock.patch.object(nw, "despachar") as d:
            self.assertEqual(self.logistica(7, "LOGISTICA_ESCALADA", "ligar", self._config("ausente")), "desligado")
        d.assert_not_called()

    def test_piloto_vai_pro_numero_com_o_nome_do_grupo(self):
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(self.logistica(7, "LOGISTICA_ESCALADA", "ligar",
                                            self._config("5511900000000", grupo_logistica_id="log@g.us")), "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511900000000@c.us")
        self.assertEqual(d.call_args.args[1], nw.ORIGEM_ESPERA_PILOTO)
        self.assertEqual(d.call_args.args[3], "[teste → grupo Logística]\nligar")
        self.assertEqual(d.call_args.args[4], "espera:7:LOGISTICA_ESCALADA")

    def test_real_vai_pro_grupo_da_logistica_e_conta_no_balde_da_espera(self):
        real = nw.despachar

        def no_banco_de_teste(*a, **k):
            return real(*a, conn=self.conn, agora=AGORA, dormir=mock.MagicMock(), **k)

        with mock.patch.object(nw, "despachar", side_effect=no_banco_de_teste), \
                mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m")) as env:
            self.assertEqual(self.logistica(7, "LOGISTICA_ESCALADA", "ligar",
                                            self._config("", grupo_logistica_id="log@g.us")), "enviado")
        self.assertEqual(env.call_args.args[1], "log@g.us")
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, nw.ORIGEM_ESPERA), 1)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, "alerta_qualquer"), 0)


if __name__ == "__main__":
    unittest.main()

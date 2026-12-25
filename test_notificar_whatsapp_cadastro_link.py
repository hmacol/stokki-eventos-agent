# -*- coding: utf-8 -*-
"""py -3.11 -m unittest test_notificar_whatsapp_cadastro_link"""
import sqlite3
import unittest
from datetime import datetime
from unittest import mock

import notificar_whatsapp as nw

AGORA = datetime(2026, 11, 2, 10, 0)
CAD = {"id": 7, "nome": "Joao " + "Silva " * 10, "tipo_veiculo": "Fiorino", "refrigerado": 1,
       "posicao": "FIXO", "celular": "11998765432", "agent_id": 321}
LINK = "https://app.freshhub.com.br/painel/motoristas?cadastro=7"


class TextosGrupo(unittest.TestCase):
    def test_cabe_em_200_com_nome_e_pendencia_longos(self):
        cad = dict(CAD, nome="N" * 60)
        t = nw.texto_cadastro_link(cad, LINK, "P" * 300, AGORA)
        self.assertLessEqual(len(t), nw.MAX_MENSAGEM)
        self.assertIn(LINK, t)

    def test_conteudo(self):
        t = nw.texto_cadastro_link(dict(CAD, nome="Joao"), LINK, None, AGORA)
        for parte in ("Motorista novo pelo link", "02/11 10:00", "Joao", "Fiorino", "refrigerado", "FIXO"):
            self.assertIn(parte, t)
        self.assertNotIn("⚠️", t)
        self.assertIn("seco", nw.texto_cadastro_link(dict(CAD, refrigerado=0), LINK, None, AGORA))
        self.assertIn("iPhone", nw.texto_cadastro_link(dict(CAD, iphone=True), LINK, None, AGORA))
        self.assertIn("⚠️ sem CRLV", nw.texto_cadastro_link(CAD, LINK, "sem CRLV", AGORA))

    def test_concluido(self):
        t = nw.texto_cadastro_link_concluido(dict(CAD, nome="N" * 80), AGORA)
        self.assertLessEqual(len(t), nw.MAX_MENSAGEM)
        self.assertIn("agente 321", t)
        self.assertIn("concluído", t)


class BoasVindas(unittest.TestCase):
    def test_android_tem_acesso(self):
        t = nw.texto_boas_vindas_motorista("Joao", "123.456.789-09", "482913", "https://x/app.apk", "https://x/pwa", False)
        for parte in ("Joao", "CPF: 12345678909", "482913", "https://x/app.apk"):
            self.assertIn(parte, t)
        self.assertNotIn("https://x/pwa", t)

    def test_iphone_abre_o_pwa_no_safari(self):
        t = nw.texto_boas_vindas_motorista("Joao", "12345678909", "482913", "https://x/app.apk", "https://x/pwa", True)
        self.assertIn("https://x/pwa", t)
        self.assertIn("482913", t)
        self.assertIn("Safari", t)
        self.assertNotIn("https://x/app.apk", t)

    def test_login_ja_em_uso_nao_mostra_pin(self):
        t = nw.texto_boas_vindas_motorista("Joao", "12345678909", None, "https://x/app.apk", "https://x/pwa", False)
        self.assertNotIn("provisório", t)
        self.assertIn("o mesmo que você já usa", t)

    def test_forcar_destino_vai_pro_hugo_com_marca(self):
        config = {"whatsapp_notificacoes": {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s",
                                            "grupo_id": "g@g.us"},
                  "cadastro_motorista_link": {"forcar_destino_whatsapp": "5511900000000"}}
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True), \
                mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(nw.avisar_motorista_boas_vindas(7, "(11) 99876-5432", "oi", config), "enviado")
        kw = d.call_args.kwargs
        self.assertEqual(kw["grupo_id"], "5511900000000@c.us")
        self.assertTrue(d.call_args.args[3].startswith("[teste → +5511998765432]"))
        self.assertEqual(d.call_args.args[1], nw.ORIGEM_MOTORISTA)
        self.assertEqual(d.call_args.args[4], "cadastro_link:7:boas_vindas")

    def test_forcar_presente_vazio_manda_pro_motorista_com_55(self):
        config = {"whatsapp_notificacoes": {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s",
                                            "grupo_id": "g@g.us", "clientes": {"forcar_destino": "5511900000000"}},
                  "cadastro_motorista_link": {"forcar_destino_whatsapp": ""}}
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True), \
                mock.patch.object(nw, "despachar", return_value="enviado") as d:
            nw.avisar_motorista_boas_vindas(7, "11998765432", "oi", config)
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511998765432@c.us")
        self.assertEqual(d.call_args.args[3], "oi")

    def test_forcar_ausente_vale_o_dos_clientes(self):
        config = {"whatsapp_notificacoes": {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s",
                                            "grupo_id": "g@g.us", "clientes": {"forcar_destino": "5511900000000"}},
                  "cadastro_motorista_link": {"ativo": True}}
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True), \
                mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(nw.avisar_motorista_boas_vindas(7, "11998765432", "oi", config), "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511900000000@c.us")
        self.assertTrue(d.call_args.args[3].startswith("[teste → +5511998765432]"))

    def test_forcar_ausente_sem_o_dos_clientes_nao_manda(self):
        base = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s", "grupo_id": "g@g.us"}
        for config in ({"whatsapp_notificacoes": dict(base)},
                       {"whatsapp_notificacoes": dict(base, clientes={"forcar_destino": ""})}):
            with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True) as existe, \
                    mock.patch.object(nw, "despachar", return_value="enviado") as d:
                self.assertEqual(nw.avisar_motorista_boas_vindas(7, "11998765432", "oi", config), "desligado")
            d.assert_not_called()
            existe.assert_not_called()

    def test_sem_telefone_numero_sem_whatsapp_e_indeterminado(self):
        config = {"whatsapp_notificacoes": {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s",
                                            "grupo_id": "g@g.us"},
                  "cadastro_motorista_link": {"forcar_destino_whatsapp": ""}}
        self.assertEqual(nw.avisar_motorista_boas_vindas(7, "", "oi", config), "desligado")
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=False):
            self.assertEqual(nw.avisar_motorista_boas_vindas(7, "11998765432", "oi", config), "numero_sem_whatsapp")
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=None):
            self.assertEqual(nw.avisar_motorista_boas_vindas(7, "11998765432", "oi", config), "indeterminado")


class OfertaRotaMotorista(unittest.TestCase):
    """Mensagem particular da rota ofertada (Hugo, 21/11): piloto, envio real e teto proprio."""
    BASE = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s", "grupo_id": "g@g.us"}

    def _cfg(self, **rota_sem_aceite):
        return {"whatsapp_notificacoes": dict(self.BASE), "api_motorista": {"rota_sem_aceite": rota_sem_aceite}}

    def test_piloto_vai_pro_numero_do_config_com_marca(self):
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True),                 mock.patch.object(nw, "despachar", return_value="enviado") as d:
            r = nw.avisar_motorista_oferta(3, 4343, "(11) 99876-5432", "oi", self._cfg(forcar_destino_whatsapp="5511999990000"))
        self.assertEqual(r, "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511999990000@c.us")
        self.assertTrue(d.call_args.args[3].startswith("[teste → +5511998765432]"))
        self.assertEqual(d.call_args.args[1], nw.ORIGEM_OFERTA_MOTORISTA)
        self.assertEqual(d.call_args.args[4], "oferta_rota:3:4343")

    def test_vazio_manda_pro_motorista(self):
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True),                 mock.patch.object(nw, "despachar", return_value="enviado") as d:
            nw.avisar_motorista_oferta(3, 4343, "11998765432", "oi", self._cfg(forcar_destino_whatsapp=""))
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511998765432@c.us")
        self.assertEqual(d.call_args.args[3], "oi")

    def test_chave_ausente_vale_o_dos_clientes_e_sem_nenhum_nao_manda(self):
        config = self._cfg()
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True),                 mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(nw.avisar_motorista_oferta(3, 4343, "11998765432", "oi", config), "desligado")
            d.assert_not_called()
            config["whatsapp_notificacoes"]["clientes"] = {"forcar_destino": "5511900000000"}
            self.assertEqual(nw.avisar_motorista_oferta(3, 4343, "11998765432", "oi", config), "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511900000000@c.us")

    def test_rota_confirmada_vai_pro_motorista_com_origem_e_teto_proprios(self):
        # comunicado de rota confirmada (Hugo, 24/12): vai pro motorista mesmo com o piloto no config
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=True):
            with mock.patch.object(nw, "despachar", return_value="enviado") as d:
                r = nw.avisar_motorista_oferta(3, 4343, "(11) 99876-5432", "oi", self._cfg(forcar_destino_whatsapp="5511999990000"),
                                               assinatura="rota_confirmada:3:4343:x", confirmada=True)
        self.assertEqual(r, "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511998765432@c.us")
        self.assertEqual(d.call_args.args[1:5], (nw.ORIGEM_ROTA_CONFIRMADA, "rota_confirmada", "oi", "rota_confirmada:3:4343:x"))
        self.assertEqual(nw.avisar_motorista_oferta(3, 4343, "11998765432", "oi", {"whatsapp_notificacoes": {"ativo": False}},
                                                    confirmada=True), "desligado")       # canal desligado continua valendo
        self.assertEqual(nw._teto(self.BASE, nw.ORIGEM_ROTA_CONFIRMADA, self._cfg()), 60)
        self.assertEqual(nw._teto(self.BASE, nw.ORIGEM_ROTA_CONFIRMADA, {"api_motorista": {"rota_confirmada": {"teto_diario": 5}}}), 5)

    def test_envio_real_de_oferta_so_com_a_chave_vazia(self):
        self.assertTrue(nw.oferta_motorista_envio_real(self._cfg(forcar_destino_whatsapp="")))
        self.assertFalse(nw.oferta_motorista_envio_real(self._cfg(forcar_destino_whatsapp="5511999990000")))
        self.assertFalse(nw.oferta_motorista_envio_real(self._cfg()))
        self.assertFalse(nw.oferta_motorista_envio_real(None))

    def test_sem_telefone_e_numero_sem_whatsapp(self):
        config = self._cfg(forcar_destino_whatsapp="")
        self.assertEqual(nw.avisar_motorista_oferta(3, 4343, "", "oi", config), "desligado")
        with mock.patch.object(nw.integracao_openwa, "numero_existe", return_value=False):
            self.assertEqual(nw.avisar_motorista_oferta(3, 4343, "11998765432", "oi", config), "numero_sem_whatsapp")

    def test_teto_proprio_de_60_que_nao_gasta_o_dos_outros(self):
        self.assertEqual(nw._teto(self.BASE, nw.ORIGEM_OFERTA_MOTORISTA, self._cfg()), 60)
        self.assertEqual(nw._teto(self.BASE, nw.ORIGEM_OFERTA_MOTORISTA, self._cfg(teto_mensagens=5)), 5)
        conn = sqlite3.connect(":memory:")
        conn.execute(nw._SCHEMA)
        agora = datetime(2026, 11, 21, 10, 0)
        for origem in [nw.ORIGEM_OFERTA_MOTORISTA] * 3 + [nw.ORIGEM_MOTORISTA, "pipeline"]:
            nw._registrar(conn, agora, origem, "t", None, "enviado", None)
        self.assertEqual(nw._enviados_hoje(conn, agora, nw.ORIGEM_OFERTA_MOTORISTA), 3)
        self.assertEqual(nw._enviados_hoje(conn, agora, nw.ORIGEM_MOTORISTA), 1)
        self.assertEqual(nw._enviados_hoje(conn, agora, "pipeline"), 1)


class PedidoGrupo(unittest.TestCase):
    BASE = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s", "grupo_id": "g@g.us"}

    def test_nome_do_grupo(self):
        self.assertEqual(nw.nome_grupo_motorista("  joão  pedro dos   santos ", "Fiorino", 1),
                         "FRESH + joão santos - Fiorino (Refrigerado)")
        self.assertEqual(nw.nome_grupo_motorista("Madonna", "VAN/HR", 0), "FRESH + Madonna - VAN/HR (Seco)")
        self.assertEqual(nw.nome_grupo_motorista("", "", None), "FRESH + Motorista - Carro (Seco)")

    def test_texto(self):
        t = nw.texto_pedido_grupo_motorista("João Pedro Santos", "(11) 99876-5432", "Fiorino", True)
        self.assertEqual(t.split("\n"), [
            "👥 Criar grupo do motorista novo",
            "Nome do grupo: FRESH + João Santos - Fiorino (Refrigerado)",
            "Motorista: João Pedro Santos · (11) 99876-5432",
            "Adicionar: https://wa.me/5511998765432"])

    def test_envio_real_vai_pro_atendimento(self):
        config = {"whatsapp_notificacoes": dict(self.BASE),
                  "cadastro_motorista_link": {"forcar_destino_whatsapp": "",
                                              "atendimento_whatsapp": "+55 11 99388-6669"}}
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(nw.avisar_atendimento_pedido_grupo(7, "oi", config), "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511993886669@c.us")
        self.assertEqual(d.call_args.args[1:5], (nw.ORIGEM_MOTORISTA, "pedido_grupo", "oi",
                                                 "cadastro_link:7:pedido_grupo"))

    def test_piloto_vai_pro_hugo_com_marca(self):
        config = {"whatsapp_notificacoes": dict(self.BASE),
                  "cadastro_motorista_link": {"forcar_destino_whatsapp": "5511900000000",
                                              "atendimento_whatsapp": "11993886669"}}
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            nw.avisar_atendimento_pedido_grupo(7, "oi", config)
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511900000000@c.us")
        self.assertEqual(d.call_args.args[3], "[teste → +5511993886669]\noi")

    def test_sem_numero_do_atendimento_ou_sem_trava_nao_manda(self):
        for cad in ({"forcar_destino_whatsapp": ""},                       # sem atendimento_whatsapp
                    {"atendimento_whatsapp": "11993886669"}):              # sem a trava de piloto
            config = {"whatsapp_notificacoes": dict(self.BASE), "cadastro_motorista_link": cad}
            with mock.patch.object(nw, "despachar", return_value="enviado") as d:
                self.assertEqual(nw.avisar_atendimento_pedido_grupo(7, "oi", config), "desligado")
            d.assert_not_called()


class Teto(unittest.TestCase):
    def test_teto_proprio_nao_trava_o_grupo(self):
        config = {"whatsapp_notificacoes": {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s",
                                            "grupo_id": "g@g.us", "teto_diario": 3, "intervalo_min_seg": 0,
                                            "motoristas": {"teto_diario": 20}}}
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        dormir = mock.MagicMock()
        with mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m")):
            for i in range(20):
                r = nw.despachar(config, nw.ORIGEM_MOTORISTA, "boas_vindas", "t", f"a{i}", conn=conn,
                                 agora=AGORA, dormir=dormir)
                self.assertEqual(r, "enviado", i)
            self.assertEqual(nw.despachar(config, nw.ORIGEM_MOTORISTA, "boas_vindas", "t", "a21", conn=conn,
                                          agora=AGORA, dormir=dormir), "nao_enviado")
            self.assertEqual(nw.despachar(config, "cadastro_motorista", "cadastro_link", "t", "g1", conn=conn,
                                          agora=AGORA, dormir=dormir), "enviado")


if __name__ == "__main__":
    unittest.main()

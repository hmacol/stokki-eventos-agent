# -*- coding: utf-8 -*-
"""
Retirada decidida pelo nucleo, etapas 2 e 3 (Hugo, 04/12):
  2. pedido em rota ENVIADA que vira retirada: o sistema tira sozinho da rota e avisa a logistica;
  3. retirada que volta a ser entrega: o nucleo reabre sozinho e avisa a logistica.
Banco temporario, Vuupt e WhatsApp falsos. Rodar (da raiz):
py -3.11 -m unittest test_pipeline_retirada_nucleo -v
"""
import unittest
from unittest import mock

import pipeline
from nucleo import banco, pedidos, sincronizar_servicos_vuupt as sinc
from test_pipeline_sem_servico import CONFIG_STOKKI, _Base, _res_end

CONFIG = {**CONFIG_STOKKI, "vuupt_api": {"token": "tok"}}
SID = 9


def _servico(status="not_assigned", **extra):
    base = {"id": SID, "code": "#PS-1", "title": "PS-1 - X", "status": status, "sender_id": 11, "route_id": None,
            "address": "RUA A 1", "customer": {"name": "DEST"}}
    base.update(extra)
    return base


class _ComAviso(_Base):
    def setUp(self):
        super().setUp()
        self.aviso = mock.patch("notificar_whatsapp.avisar_retirada", return_value="enviado").start()
        self.addCleanup(mock.patch.stopall)

    def _tipos_avisados(self):
        return [c.args[0]["tipo"] for c in self.aviso.call_args_list]

    def _com_servico_no_nucleo(self, status_vuupt="not_assigned"):
        conn = banco.conectar()
        try:
            pedidos.registrar_importacao({"code": "#PS-1", "title": "PS-1 - X", "customer": {"address": "RUA A 1"}},
                                         {"id": SID}, "criado", conn=conn)
            sinc.sincronizar_servicos([_servico(status_vuupt)], conn)
        finally:
            conn.close()


class RetiradaEmRotaEnviadaTest(_ComAviso):
    def setUp(self):
        super().setUp()
        self.res_end = _res_end("RETIRADA")
        self.retirar = mock.patch(
            "roteirizacao.fechar_pedido.retirar_de_rota_enviada",
            return_value={"ok": True, "erro": "", "rota": "Planejamento - #4", "motorista": "Clayson",
                          "rota_cancelada": False, "aviso": ""}).start()
        mock.patch.object(pipeline, "_em_rota_enviada", return_value=True).start()
        self._com_servico_no_nucleo()

    def test_sistema_tira_da_rota_e_avisa_a_logistica(self):
        v = self._vuupt(_servico(route_id=900))
        res = self._processar(v, config=CONFIG)
        self.assertEqual(res["acao"], "ignorado_retirada")
        args = self.retirar.call_args.args
        self.assertEqual((args[0], args[1], args[2]["id"]), ("tok", "PS-1", SID))
        self.assertIn("CLIENTE RETIRA", args[3])
        self.assertIn("saiu da rota Planejamento - #4", res["observacao"])
        self.assertFalse(res["requer_revisao"])
        evento = self.aviso.call_args.args[0]
        self.assertEqual((evento["tipo"], evento["codigo"], evento["rota"], evento["motorista"]),
                         ("TIRADO_DA_ROTA", "PS-1", "Planejamento - #4", "Clayson"))

    def test_nao_saiu_pede_revisao_e_avisa_com_o_motivo(self):
        self.retirar.return_value = {"ok": False, "erro": "a rota já foi iniciada", "rota": "Rota 7",
                                     "motorista": "Bruno", "rota_cancelada": False, "aviso": ""}
        res = self._processar(self._vuupt(_servico(route_id=900)), config=CONFIG)
        self.assertTrue(res["requer_revisao"])
        self.assertIn("a rota já foi iniciada", res["observacao"])
        evento = self.aviso.call_args.args[0]
        self.assertEqual((evento["tipo"], evento["erro"]), ("NAO_SAIU_DA_ROTA", "a rota já foi iniciada"))

    def test_erro_inesperado_vira_aviso_e_nao_derruba_a_rodada(self):
        self.retirar.side_effect = RuntimeError("database is locked")
        res = self._processar(self._vuupt(_servico(route_id=900)), config=CONFIG)
        self.assertTrue(res["requer_revisao"])
        self.assertEqual(self._tipos_avisados(), ["NAO_SAIU_DA_ROTA"])

    def test_modo_teste_nao_tira_nem_avisa(self):
        self._processar(self._vuupt(_servico(route_id=900)), config=CONFIG, modo_teste=True)
        self.retirar.assert_not_called()
        self.aviso.assert_not_called()


class ReabrirRetiradaTest(_ComAviso):
    """A transportadora voltou a ser de entrega (res_end sem tipo RETIRADA)."""

    def test_sem_servico_reabre_e_segue_o_fluxo_normal(self):
        self.res_end = _res_end("RETIRADA")
        self._ja_no_nucleo_sem_servico()
        self._processar(self._vuupt())
        self.assertEqual(self._linha()["status"], banco.PEDIDO_RETIRADA)

        self.res_end = _res_end()                                   # voltou a ser entrega
        vuupt = self._vuupt()
        res = self._processar(vuupt)
        self.assertEqual(res["acao"], "gravado_nucleo")
        self.assertEqual(self._linha()["status"], banco.PEDIDO_ABERTO)
        self.assertEqual(vuupt.mock_calls, [])                      # sem servico: a Vuupt nao e tocada
        self.assertEqual(self._tipos_avisados(), ["REABERTO"])   # o aviso e o registro (a observacao e do fluxo normal)

    def test_com_servico_cancelado_volta_sem_servico_e_avisa(self):
        self._com_servico_no_nucleo()
        pedidos.fechar_com_servico("PS-1", SID, banco.PEDIDO_RETIRADA, "virou retirada", banco.ORIGEM_PIPELINE)
        vuupt = self._vuupt(_servico("canceled"))
        res = self._processar(vuupt)
        self.assertEqual(res["acao"], "reaberto_retirada")
        self.assertFalse(res["requer_revisao"])
        linha = self._linha()
        self.assertEqual((linha["status"], linha["vuupt_service_id"]), (banco.PEDIDO_ABERTO, None))
        vuupt.criar_ou_atualizar_servico.assert_not_called()        # o servico novo nasce so no envio
        self.assertEqual(self._tipos_avisados(), ["REABERTO"])

    def test_com_servico_ainda_vivo_reabre_e_atualiza_o_mesmo_servico(self):
        self._com_servico_no_nucleo()
        pedidos.fechar_com_servico("PS-1", SID, banco.PEDIDO_RETIRADA, "virou retirada", banco.ORIGEM_PIPELINE)
        res = self._processar(self._vuupt(_servico("not_assigned")))
        linha = self._linha()
        self.assertEqual(linha["status"], banco.PEDIDO_ABERTO)
        self.assertIsNotNone(linha["vuupt_service_id"])
        self.assertNotIn(res["acao"], ("pulado_cancelado_vuupt", "ignorado_retirada"))
        self.assertEqual(self._tipos_avisados(), ["REABERTO"])

    def test_fonte_vuupt_nao_reabre_sozinho_o_servico_cancelado(self):
        """Sem o pool do nucleo nao ha onde o pedido sem servico aparecer: fica a revisao de sempre."""
        self._com_servico_no_nucleo()
        pedidos.fechar_com_servico("PS-1", SID, banco.PEDIDO_RETIRADA, "virou retirada", banco.ORIGEM_PIPELINE)
        res = self._processar(self._vuupt(_servico("canceled")), config={})
        self.assertEqual(res["acao"], "pulado_cancelado_vuupt")
        self.assertEqual(self._linha()["status"], banco.PEDIDO_RETIRADA)
        self.aviso.assert_not_called()

    def test_modo_teste_nao_reabre(self):
        self._com_servico_no_nucleo()
        pedidos.fechar_com_servico("PS-1", SID, banco.PEDIDO_RETIRADA, "virou retirada", banco.ORIGEM_PIPELINE)
        self._processar(self._vuupt(_servico("canceled")), modo_teste=True)
        self.assertEqual(self._linha()["status"], banco.PEDIDO_RETIRADA)
        self.aviso.assert_not_called()

    def test_cancelado_que_nao_e_retirada_nao_reabre(self):
        self._ja_no_nucleo_sem_servico()
        pedidos.cancelar_sem_servico("PS-1", "cancelado pelo painel", banco.ORIGEM_PAINEL)
        res = self._processar(self._vuupt())
        self.assertEqual(res["acao"], "pulado_cancelado_vuupt")
        self.assertEqual(self._linha()["status"], banco.PEDIDO_CANCELADO)
        self.aviso.assert_not_called()


if __name__ == "__main__":
    unittest.main()

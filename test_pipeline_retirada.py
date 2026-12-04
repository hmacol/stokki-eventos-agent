# -*- coding: utf-8 -*-
"""
Retirada no galpao nunca sobe pra Vuupt (Hugo, 06/11). Rodar (da raiz):
py -3.11 -m unittest test_pipeline_retirada -v
"""
import unittest
from unittest import mock

import pipeline


def _res_end():
    return mock.Mock(endereco={}, horario_entrega=None, fonte="destino", requer_revisao=False,
                     observacao="", transportadora={"tipo": "RETIRADA", "nome": "CLIENTE RETIRA"})


class RetiradaNaoSobeTest(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(pipeline, "ja_confirmado_atribuido", return_value=False),
            mock.patch.object(pipeline.stokki_pedidos, "obter_detalhe", return_value={"transportadora": {}}),
            mock.patch.object(pipeline, "resolver_endereco_entrega", return_value=_res_end()),
            mock.patch.object(pipeline, "config_consulta", return_value={"ativo": False}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        # o nucleo fecha antes da Vuupt (04/12); aqui so a ordem e o que e passado (regra em test_fechar_pedido)
        self.chamadas = mock.Mock()
        self.nucleo = mock.patch("roteirizacao.fechar_pedido.fechar_pelo_nucleo", return_value={"fechou": True, "ja_estava": False, "status_nucleo": "RETIRADA", "rascunhos": [3225]}).start()
        self.addCleanup(mock.patch.stopall)
        self.chamadas.attach_mock(self.nucleo, "nucleo")

    def _vuupt(self, existente=None):
        v = mock.Mock()
        v.STATUS_ATUALIZAVEL = "not_assigned"
        v.buscar_servico_por_code.return_value = existente
        self.chamadas.attach_mock(v.cancelar_servico_oficial, "vuupt_cancelar")
        return v

    def _processar(self, vuupt, modo_teste=False):
        res = pipeline.processar_pedido(
            41679, "PS-1", sess_stokki=mock.Mock(), catalogo=mock.Mock(), vuupt=vuupt,
            anthropic_api_key="", modo_teste=modo_teste)
        self.assertIsNone(res["erro"])
        self.assertEqual(res["acao"], "ignorado_retirada")
        return res

    def _nada_criado(self, v):
        v.criar_servico.assert_not_called()
        v.criar_ou_atualizar_servico.assert_not_called()
        v.atualizar_servico.assert_not_called()
        v.atribuir_agente.assert_not_called()

    def test_sem_servico_nao_cria_nada(self):
        v = self._vuupt()
        self._processar(v)
        self._nada_criado(v)
        v.cancelar_servico_oficial.assert_not_called()

    def test_entrega_not_assigned_que_virou_retirada_e_cancelada(self):
        v = self._vuupt({"id": 9, "status": "not_assigned"})
        self._processar(v)
        self._nada_criado(v)
        v.cancelar_servico_oficial.assert_called_once_with(9)

    def test_nucleo_fecha_como_retirada_antes_de_a_vuupt_ser_cancelada(self):
        """Hugo, 04/12 (PS-45879): o nucleo manda. Primeiro o status RETIRADA e a parada fora do rascunho,
        so depois o servico cancelado na Vuupt."""
        v = self._vuupt({"id": 9, "status": "not_assigned"})
        res = self._processar(v)
        self.assertEqual([c[0] for c in self.chamadas.mock_calls], ["nucleo", "vuupt_cancelar"])
        args = self.nucleo.call_args.args
        self.assertEqual((args[0], args[1], args[2]), ("PS-1", 9, "RETIRADA"))
        self.assertIn("CLIENTE RETIRA", args[3])
        self.assertIn("RETIRADA no nucleo", res["observacao"])
        self.assertIn("3225", res["observacao"])               # diz de qual rascunho a parada saiu

    def test_nucleo_fora_do_ar_nao_cancela_na_vuupt(self):
        """Sem o nucleo decidir, a Vuupt nao e tocada: a proxima rodada tenta de novo."""
        self.nucleo.side_effect = RuntimeError("database is locked")
        v = self._vuupt({"id": 9, "status": "not_assigned"})
        res = self._processar(v)
        v.cancelar_servico_oficial.assert_not_called()
        self.assertTrue(res["requer_revisao"])
        self.assertIn("database is locked", res["observacao"])

    def test_em_rota_enviada_o_nucleo_tambem_nao_e_mexido(self):
        v = self._vuupt({"id": 9, "status": "not_assigned", "route_id": 900})
        with mock.patch.object(pipeline, "_em_rota_enviada", return_value=True):
            self._processar(v)
        self.nucleo.assert_not_called()

    def test_modo_teste_nao_mexe_no_nucleo(self):
        v = self._vuupt({"id": 9, "status": "not_assigned"})
        self._processar(v, modo_teste=True)
        self.nucleo.assert_not_called()

    def test_virou_retirada_mas_esta_em_rota_enviada_nao_cancela(self):
        """01/12: em rota enviada sem aceite o servico segue not_assigned; o reconciliar avisa a equipe."""
        v = self._vuupt({"id": 9, "status": "not_assigned", "route_id": 900})
        with mock.patch.object(pipeline, "_em_rota_enviada", return_value=True):
            res = self._processar(v)
        v.cancelar_servico_oficial.assert_not_called()
        self.assertIn("em rota enviada", res["observacao"])

    def test_modo_teste_nao_cancela(self):
        v = self._vuupt({"id": 9, "status": "not_assigned"})
        self._processar(v, modo_teste=True)
        v.cancelar_servico_oficial.assert_not_called()

    def test_servico_cancelado_nao_vira_pendencia(self):
        v = self._vuupt({"id": 9, "status": "canceled"})
        res = self._processar(v)
        self.assertFalse(res["requer_revisao"])
        self._nada_criado(v)
        v.cancelar_servico_oficial.assert_not_called()

    def test_falha_no_cancelamento_nao_derruba_e_pede_revisao(self):
        v = self._vuupt({"id": 9, "status": "not_assigned"})
        v.cancelar_servico_oficial.side_effect = RuntimeError("500")
        res = self._processar(v)
        self.assertTrue(res["requer_revisao"])


if __name__ == "__main__":
    unittest.main()

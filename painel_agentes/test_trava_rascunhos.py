# -*- coding: utf-8 -*-
"""
Trava de classificacao (26/12) nos caminhos do planejamento: pedido de CNPJ sem
classificacao nao e arrastado pra rota, nao vira rota nova, nao entra em rota
enviada e sai do rascunho no envio.

    py -3.11 -m unittest test_trava_rascunhos -v   (de dentro de painel_agentes/)
"""
import unittest
from datetime import date
from unittest import mock

import test_enviar_rascunho_prontidao as base
import planejamento_rotas
import rascunhos_rota
from regras import complexidade_entrega as ce
from regras import trava_classificacao as trava

CNPJ = "11222333000181"
PARADA_2 = {"service_id": 102, "codigo": "#PS-2"}


class TravaNoPlanejamentoTestCase(base.EnviarRascunhoProntidaoTestCase):
    # os testes herdados de prontidao ja rodam no modulo deles
    pass


for _nome in [n for n in dir(base.EnviarRascunhoProntidaoTestCase) if n.startswith("test_")]:
    setattr(TravaNoPlanejamentoTestCase, _nome, None)


class TravaTestCase(TravaNoPlanejamentoTestCase):
    def setUp(self):
        super().setUp()
        self.retrato = ({}, None)
        self.ajustes = {}
        for p in (mock.patch.object(trava, "DB_PATH", rascunhos_rota.DB_PATH),
                  mock.patch.object(ce, "carregar_niveis", return_value={"99999999000199": 1}),
                  mock.patch.object(ce, "carregar_ajustes_manuais", side_effect=lambda: self.ajustes)):
            p.start()
            self.addCleanup(p.stop)
        trava.separar([{"id": 102, "code": "#PS-2", "customer": {"code": CNPJ, "name": "Mercado Novo"}}],
                      {"99999999000199": 1}, {})

    def test_arrastar_pra_rota_e_recusado_com_o_motivo(self):
        rid = base._inserir_rascunho()
        with self.assertRaisesRegex(ValueError, "Mercado Novo"):
            rascunhos_rota.adicionar_parada(rid, dict(PARADA_2))

    def test_criar_rota_com_o_retido_e_recusado(self):
        with self.assertRaisesRegex(ValueError, "sem classificação"):
            rascunhos_rota.criar_rascunho_com_paradas(
                date(2026, 10, 27), "l", "SECO", "GRANDE_SP", 1, 1, "2026-10-27T09:00:00Z", [dict(PARADA_2)])

    def test_rota_ja_enviada_tambem_recusa(self):
        with mock.patch.object(rascunhos_rota, "_rascunho_enviado", return_value={"vuupt_route_id": 9}):
            with self.assertRaisesRegex(ValueError, "sem classificação"):
                rascunhos_rota.adicionar_em_rota_enviada(1, dict(PARADA_2), "tok", "hugo")

    def test_envio_tira_o_retido_e_diz_quem_saiu(self):
        rid = base._inserir_rascunho()
        resultado = rascunhos_rota.enviar_rascunho(rid, "tok")
        self.assertTrue(resultado["ok"], resultado)
        self.assertEqual(list(resultado["codigos_sem_classificacao"]), ["#PS-2"])
        self.assertEqual([s["id"] for s in self.criar_rota.call_args[0][3]], [101, 103])
        self.assertEqual(base._paradas(rid), ["#PS-1", "#PS-3"])

    def test_classificado_entra_normalmente(self):
        self.ajustes[CNPJ] = {"nivel_dificuldade": 2}
        resultado = rascunhos_rota.enviar_rascunho(base._inserir_rascunho(), "tok")
        self.assertEqual(resultado["codigos_sem_classificacao"], {})
        self.assertEqual(len(self.criar_rota.call_args[0][3]), 3)

    def test_card_do_pool_sai_marcado(self):
        servico = {"id": 102, "code": "#PS-2", "customer": {"code": CNPJ, "name": "Mercado Novo"}}
        mapa = {"99999999000199": 1}
        item = planejamento_rotas._servico_para_pool(servico, {}, mapa_niveis=mapa, ajustes_manuais={})
        self.assertTrue(item["sem_classificacao"])
        item = planejamento_rotas._servico_para_pool(servico, {}, mapa_niveis=mapa,
                                                     ajustes_manuais={CNPJ: {"nivel_dificuldade": 1,
                                                                             "horario_atendimento_inicio": "00:00",
                                                                             "horario_atendimento_fim": "23:59"}})
        self.assertFalse(item["sem_classificacao"])

    def test_incrementar_selecionados_deixa_o_retido_no_pool_e_diz_quem(self):
        base._inserir_rascunho()
        with mock.patch.object(planejamento_rotas, "_carregar_config", return_value={}):
            resultado = planejamento_rotas.incrementar_rascunhos_com_selecionados(
                date(2026, 10, 27), [{"service_id": 555, "codigo": "#PS-2"}])
        self.assertEqual(resultado["alocados"], [])
        self.assertEqual(resultado["sem_classificacao"], ["PS-2 (Mercado Novo)"])

    def test_roteirizar_selecionados_so_de_retido_e_recusado(self):
        servico = {"id": 102, "code": "#PS-2", "customer": {"code": CNPJ, "name": "Mercado Novo"}}
        with mock.patch.object(planejamento_rotas, "_carregar_config", return_value={}), \
                mock.patch.object(planejamento_rotas, "VuuptClient"), \
                mock.patch.object(planejamento_rotas.rascunhos_rota, "listar_rascunhos_do_dia", return_value=[]), \
                mock.patch.object(planejamento_rotas, "carregar_niveis", return_value={"99999999000199": 1}), \
                mock.patch.object(planejamento_rotas, "carregar_ajustes_manuais", return_value={}), \
                mock.patch.object(planejamento_rotas, "listar_pool_not_assigned", return_value=[servico]):
            with self.assertRaisesRegex(ValueError, "Mercado Novo"):
                planejamento_rotas.roteirizar_selecionados(date(2026, 10, 27), [102])


del TravaNoPlanejamentoTestCase

if __name__ == "__main__":
    unittest.main()

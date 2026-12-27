# -*- coding: utf-8 -*-
"""py -3.11 -m unittest regras.test_data_entrega"""
import unittest
from datetime import date, datetime, time

from regras import data_entrega
from regras.data_entrega import proximo_dia_de_rota

SP = "Rua Augusta, 1000 - Consolação, São Paulo - SP, 01304-001"
CAMPINAS = "Av. Francisco Glicério, 100 - Centro, Campinas - SP, 13012-100"
BARUERI = "Alameda Rio Negro, 500 - Alphaville, Barueri - SP, 06454-000"
TODOS = list(range(7))
CORTE = time(13, 0)


class ProximoDiaDeRotaTest(unittest.TestCase):
    def test_antes_do_corte_e_o_proximo_dia_util(self):
        self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), SP, TODOS, CORTE), date(2026, 11, 10))

    def test_depois_do_corte_pula_um_dia(self):
        self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 14, 0), SP, TODOS, CORTE), date(2026, 11, 11))

    def test_regiao_com_dia_fixo_vai_para_o_dia_de_visita(self):   # Campinas = quarta
        self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), CAMPINAS, TODOS, CORTE),
                         date(2026, 11, 11))

    def test_barueri_terca_ja_e_dia_de_visita(self):
        self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), BARUERI, TODOS, CORTE),
                         date(2026, 11, 10))

    def test_cliente_que_so_recebe_sexta(self):
        self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), SP, [4], CORTE), date(2026, 11, 13))


class PipelineTest(unittest.TestCase):
    def test_pipeline_continua_expondo_a_funcao(self):
        import pipeline
        self.assertIs(pipeline.ajustar_dia_fixo_e_dias_do_cliente, data_entrega.ajustar_dia_fixo_e_dias_do_cliente)


if __name__ == "__main__":
    unittest.main()

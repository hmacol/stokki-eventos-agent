# -*- coding: utf-8 -*-
"""
Carro da rota x etiquetas (Hugo, 27/12): PS-47218 tinha 3 etiquetas para 338 volumes (507 caixas)
e a rota de VUC foi ofertada a Fiorino.

    cd painel_agentes && py -3.11 -m unittest test_oferta_veiculo -v
"""
import sqlite3
import unittest

import planejamento_rotas as pr
import rascunhos_rota


class TestCaixasDoCarro(unittest.TestCase):
    def _paradas(self, gravado, etiquetas):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE expedicao_volumes (codigo TEXT, total INTEGER, anulado_em TEXT)")
        conn.execute("INSERT INTO expedicao_volumes VALUES ('PS-47218', ?, NULL)", (etiquetas,))
        paradas = [{"id": 1, "codigo": "#PS-47218-R2", "volume_caixas": gravado, "endereco": "Al Lorena 1471", "sender_id": 1}]
        rascunhos_rota._aplicar_volumes_etiquetados(conn, paradas)
        conn.close()
        return paradas

    def test_menos_etiquetas_que_caixas_nao_encolhe_o_carro(self):
        paradas = self._paradas(507, 3)
        self.assertEqual(paradas[0]["volume_caixas"], 3)                                  # card: regra de 15/12
        self.assertEqual(pr._sublote_para_elegibilidade(paradas, {})[0]["dimension_3"], 507)

    def test_mais_etiquetas_que_caixas_vale_a_etiqueta(self):
        self.assertEqual(pr._sublote_para_elegibilidade(self._paradas(2, 10), {})[0]["dimension_3"], 10)


if __name__ == "__main__":
    unittest.main()

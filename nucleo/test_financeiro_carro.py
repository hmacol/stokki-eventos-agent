# -*- coding: utf-8 -*-
"""Extrato paga pelo carro da rota (Hugo, 30/12).

    py -3.11 -m unittest nucleo.test_financeiro_carro -v
"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from nucleo import financeiro  # noqa: E402


class TestCarroPago(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, vuupt_route_id INTEGER, tipo_veiculo TEXT);
            CREATE TABLE ofertas_rota (rascunho_id INTEGER, escolhido_por INTEGER);
            CREATE TABLE nucleo_ofertas_rota (rota_id INTEGER, escolhido_por INTEGER);
            INSERT INTO rascunhos_rota VALUES (10, 500, NULL);
        """)
        self.addCleanup(self.conn.close)
        p = mock.patch("nucleo.divulgacao_rota.carro_escolhido", lambda *a: self.escolhido)
        p.start()
        self.addCleanup(p.stop)
        self.escolhido = None

    def pago(self, tipo_rota=None, motorista="VAN_HR"):
        return financeiro.carro_pago(self.conn, {"id": 1, "agent_id": 7, "vuupt_route_id": 500, "tipo_veiculo": tipo_rota},
                                     motorista)

    def test_rota_sem_carro_paga_o_do_motorista(self):
        self.assertEqual(self.pago(), "VAN_HR")

    def test_carro_da_rota_vence_o_do_motorista(self):
        self.assertEqual(self.pago("VUC"), "VUC")

    def test_escolha_da_divulgacao_vence(self):
        self.escolhido = "FIORINO"
        self.assertEqual(self.pago("VUC"), "FIORINO")

    def test_pegou_por_oferta_sem_carro_paga_fiorino(self):
        self.conn.execute("INSERT INTO ofertas_rota VALUES (10, 7)")
        self.assertEqual(self.pago(), "FIORINO")

    def test_pegou_rota_enviada_sem_carro_paga_fiorino(self):
        self.conn.execute("INSERT INTO nucleo_ofertas_rota VALUES (1, 7)")
        self.assertEqual(self.pago(), "FIORINO")


if __name__ == "__main__":
    unittest.main()

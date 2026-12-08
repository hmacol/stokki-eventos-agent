# -*- coding: utf-8 -*-
"""Rodar de dentro de painel_agentes/: py -3.11 -m unittest test_trajeto_painel"""
import sqlite3
import unittest
from unittest import mock

import trajeto_painel

BASE = (-23.5, -46.6)
PONTOS = [BASE, (-23.55, -46.65), (-23.6, -46.7)]


class TrajetoPainelTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")

    def _google(self):
        return mock.patch.object(trajeto_painel.km_rodoviario, "tracar_google_com_km",
                                 return_value=([(-23.5, -46.6), (-23.6, -46.7)], 12.5))

    def test_segunda_chamada_sai_do_cache_sem_chamar_o_google(self):
        with self._google() as g:
            r1 = trajeto_painel.trajeto(PONTOS, "chave", self.conn)
            r2 = trajeto_painel.trajeto(PONTOS, "chave", self.conn)
        self.assertEqual(g.call_count, 1)
        self.assertFalse(r1["cache"])
        self.assertTrue(r2["cache"])
        self.assertEqual(r2["km"], 12.5)

    def test_ordem_diferente_recalcula(self):
        with self._google() as g:
            trajeto_painel.trajeto(PONTOS, "chave", self.conn)
            trajeto_painel.trajeto([PONTOS[0], PONTOS[2], PONTOS[1]], "chave", self.conn)
        self.assertEqual(g.call_count, 2)

    def test_falha_do_google_devolve_none_e_nao_grava(self):
        with mock.patch.object(trajeto_painel.km_rodoviario, "tracar_google_com_km", side_effect=RuntimeError("403")):
            self.assertIsNone(trajeto_painel.trajeto(PONTOS, "chave", self.conn))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM trajeto_cache").fetchone()[0], 0)

    def test_sem_chave_ou_poucos_pontos_nao_chama_o_google(self):
        with self._google() as g:
            self.assertIsNone(trajeto_painel.trajeto(PONTOS, "", self.conn))
            self.assertIsNone(trajeto_painel.trajeto([BASE], "chave", self.conn))
        g.assert_not_called()


if __name__ == "__main__":
    unittest.main()

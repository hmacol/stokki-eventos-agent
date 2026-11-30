# -*- coding: utf-8 -*-
"""
Cliente com envio desativado (portal_clientes_envio.envio_ativo = 0) não lança
pedido: o portal avisa do bloqueio e manda procurar o Atendimento.

    py -3.11 -m unittest portal_cliente.test_envio_bloqueado
"""
import sqlite3
import sys
import unittest
from pathlib import Path

_AQUI = Path(__file__).parent
for _p in (_AQUI.parent, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import envio_pedidos as ep  # noqa: E402

CNPJ = "22830809000183"


class EnvioBloqueadoTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE portal_clientes_envio (cnpj TEXT PRIMARY KEY, envio_ativo INTEGER NOT NULL DEFAULT 1)")

    def test_sem_linha_esta_liberado(self):
        self.assertFalse(ep.envio_bloqueado(self.conn, CNPJ))

    def test_ativo_liberado_e_desativado_bloqueado(self):
        self.conn.execute("INSERT INTO portal_clientes_envio VALUES (?, 1)", (CNPJ,))
        self.assertFalse(ep.envio_bloqueado(self.conn, CNPJ))
        self.conn.execute("UPDATE portal_clientes_envio SET envio_ativo = 0")
        self.assertTrue(ep.envio_bloqueado(self.conn, "22.830.809/0001-83"))

    def test_mensagem_manda_procurar_o_atendimento(self):
        self.assertIn("Atendimento", ep.MSG_CLIENTE_BLOQUEADO)
        self.assertIn("bloqueio", ep.MSG_CLIENTE_BLOQUEADO)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Peso por pedido e por SKU no portal (so caixa pesada na entrada, so depois da conferencia de saida).

    py -3.11 -m unittest portal_cliente.test_pesos_pedido -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

import sqlite3  # noqa: E402

from portal_cliente import pesos_pedido  # noqa: E402

# So as colunas que a consulta le. Sem importar o WMS (os modulos dele se importam pelo nome simples e o
# painel_agentes.py esconderia o pacote): o portal tambem so le essas tabelas por SQL.
ESQUEMA = """
CREATE TABLE wms_produtos (id INTEGER PRIMARY KEY, sku TEXT, descricao TEXT);
CREATE TABLE wms_pedidos (id INTEGER PRIMARY KEY, codigo_ps TEXT);
CREATE TABLE wms_caixas (serial TEXT PRIMARY KEY, peso_kg REAL, situacao TEXT);
CREATE TABLE wms_separacao_itens (id INTEGER PRIMARY KEY AUTOINCREMENT, pedido_id INTEGER, serial TEXT,
    produto_id INTEGER, caixa_inteira INTEGER, etapa TEXT);
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript(ESQUEMA)
        self.conn.executemany("INSERT INTO wms_produtos VALUES (?, ?, ?)",
                              [(1, "QJ001", "QUEIJO PECA"), (2, "PR001", "PRESUNTO")])
        self.conn.executemany("INSERT INTO wms_pedidos VALUES (?, ?)", [(1, "PS-100"), (2, "PS-200")])
        self._seq = 0

    def caixa(self, produto, peso, pedido, etapa="CONFERIDA", inteira=1, situacao="CONFERIDA"):
        self._seq += 1
        serial = f"C{self._seq:07d}"
        self.conn.execute("INSERT INTO wms_caixas VALUES (?, ?, ?)", (serial, peso, situacao))
        self.conn.execute("INSERT INTO wms_separacao_itens (pedido_id, serial, produto_id, caixa_inteira, etapa) "
                          "VALUES (?, ?, ?, ?, ?)", (pedido, serial, produto, inteira, etapa))
        return serial


class PesosPorPedido(Base):
    def test_soma_por_sku_e_total_do_pedido(self):
        self.caixa(1, 1.25, 1)
        self.caixa(1, 2.0, 1, etapa="EXPEDIDA")
        self.caixa(2, 0.5, 1)
        r = pesos_pedido.pesos_por_pedido(self.conn, ["PS-100"])
        p = r["PS-100"]
        self.assertEqual(p["total_kg"], 3.75)
        self.assertEqual(p["itens"], [{"sku": "PR001", "descricao": "PRESUNTO", "caixas": 1, "peso_kg": 0.5},
                                      {"sku": "QJ001", "descricao": "QUEIJO PECA", "caixas": 2, "peso_kg": 3.25}])

    def test_so_depois_de_bipada_na_conferencia_de_saida(self):
        self.caixa(1, 1.0, 1, etapa="SEPARADA", situacao="SEPARADA")
        self.caixa(1, 1.0, 1, etapa="DISTRIBUIDA", situacao="DISTRIBUIDA")
        self.assertNotIn("PS-100", pesos_pedido.pesos_por_pedido(self.conn, ["PS-100"]))

    def test_ignora_caixa_sem_peso_cancelada_ou_parte_de_caixa(self):
        self.caixa(1, None, 1)
        self.caixa(1, 1.0, 1, situacao="CANCELADA")
        self.caixa(1, 1.0, 1, inteira=0)
        self.assertEqual(pesos_pedido.pesos_por_pedido(self.conn, ["PS-100"]), {})

    def test_so_os_codigos_pedidos_e_codigo_normalizado(self):
        self.caixa(1, 1.0, 1)
        self.caixa(1, 4.0, 2)
        r = pesos_pedido.pesos_por_pedido(self.conn, ["#ps-100", "PS-999", ""])
        self.assertEqual(list(r), ["PS-100"])

    def test_lista_vazia_ou_banco_sem_tabelas_nao_quebra(self):
        self.assertEqual(pesos_pedido.pesos_por_pedido(self.conn, []), {})
        vazio = sqlite3.connect(":memory:")
        vazio.row_factory = sqlite3.Row
        self.assertEqual(pesos_pedido.pesos_por_pedido(vazio, ["PS-100"]), {})

    def test_arredonda_em_gramas(self):
        for _ in range(3):
            self.caixa(1, 0.1, 1)
        self.assertEqual(pesos_pedido.pesos_por_pedido(self.conn, ["PS-100"])["PS-100"]["total_kg"], 0.3)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Testes das tabelas do agente de logistica num banco temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_banco -v
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import banco


class TestBanco(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "t.db"

    def test_esquema_e_idempotente(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)
        banco.garantir_esquema(conn)
        nomes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertLessEqual({"agente_datas_devidas", "agente_datas_historico", "agente_situacoes",
                              "agente_situacoes_historico", "agente_desfechos", "clientes_sensiveis",
                              "clientes_sensiveis_sugestoes"}, nomes)

    def test_conexao_devolve_linhas_por_nome(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)
        self.assertIs(conn.row_factory, sqlite3.Row)


if __name__ == "__main__":
    unittest.main()

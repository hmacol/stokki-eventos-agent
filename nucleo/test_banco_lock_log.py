# -*- coding: utf-8 -*-
"""A fabrica abrir() denuncia no log a vitima e o DONO de um lock longo."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nucleo import banco


class TestBancoLockLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "t.db"
        c = banco.abrir(self.db)
        c.execute("CREATE TABLE t (v INTEGER)")
        c.commit()
        c.close()

    def test_dono_escrita_aberta_acima_do_limiar_e_logada_no_commit(self):
        c = banco.abrir(self.db)
        with mock.patch.object(banco, "LIMIAR_LOCK_S", -1.0), self.assertLogs("nucleo.banco.lock", "WARNING") as lg:
            c.execute("INSERT INTO t VALUES (1)")
            c.commit()
        c.close()
        dono = [l for l in lg.output if "LOCK DONO" in l]
        self.assertEqual(len(dono), 1)
        self.assertIn("INSERT INTO t VALUES (1)", dono[0])

    def test_escrita_curta_nao_loga(self):
        c = banco.abrir(self.db)
        with self.assertNoLogs("nucleo.banco.lock", "WARNING"):
            c.execute("INSERT INTO t VALUES (1)")
            c.commit()
            c.execute("SELECT * FROM t").fetchall()
        c.close()

    def test_dono_sem_commit_e_logado_no_close(self):
        c = banco.abrir(self.db)
        with mock.patch.object(banco, "LIMIAR_LOCK_S", -1.0), self.assertLogs("nucleo.banco.lock", "WARNING") as lg:
            c.execute("UPDATE t SET v = 2")
            c.close()
        self.assertTrue(any("LOCK DONO" in l and "close sem commit" in l for l in lg.output))

    def test_espera_pelo_lock_pelo_lock_e_logada_e_comportamento_nao_muda(self):
        dono = sqlite3.connect(self.db, timeout=0, isolation_level=None)
        dono.execute("BEGIN IMMEDIATE")
        c = banco.abrir(self.db)
        c.execute("PRAGMA busy_timeout = 300")
        with mock.patch.object(banco, "LIMIAR_LOCK_S", 0.1), self.assertLogs("nucleo.banco.lock", "WARNING") as lg:
            with self.assertRaises(sqlite3.OperationalError):
                c.execute("INSERT INTO t VALUES (9)")
        dono.execute("COMMIT")
        dono.close()
        c.close()
        self.assertTrue(any("LOCK ESPERA" in l for l in lg.output))

    def test_conectar_do_nucleo_usa_a_conexao_vigiada(self):
        c = banco.conectar(self.db)
        self.assertIsInstance(c, banco._ConexaoVigiada)
        c.close()


if __name__ == "__main__":
    unittest.main()

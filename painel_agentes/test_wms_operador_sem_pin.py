"""Entrada do operador no galpao sem PIN (Hugo, 02/12)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import wms  # noqa: E402


class TestEntrarOperador(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = wms.conectar(Path(self.tmp.name) / "t.db")
        self.op = wms.criar_operador(self.conn, "Maria Teste", "1234")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_entra_so_com_o_id(self):
        r = wms.entrar_operador(self.conn, self.op["id"])
        self.assertEqual(r, {"id": self.op["id"], "nome": "Maria Teste"})

    def test_inativo_ou_inexistente_nao_entra(self):
        wms.desativar_operador(self.conn, self.op["id"])
        with self.assertRaises(wms.ErroWMS):
            wms.entrar_operador(self.conn, self.op["id"])
        with self.assertRaises(wms.ErroWMS):
            wms.entrar_operador(self.conn, 9999)


if __name__ == "__main__":
    unittest.main()

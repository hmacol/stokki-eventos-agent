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

    def test_cadastrar_sem_pin_e_reativar(self):
        novo = wms.cadastrar_operador(self.conn, "  Bia   Lima ")
        self.assertEqual((novo["nome"], novo["reativado"]), ("Bia Lima", False))
        self.assertEqual(wms.entrar_operador(self.conn, novo["id"])["nome"], "Bia Lima")
        wms.desativar_operador(self.conn, novo["id"])
        de_novo = wms.cadastrar_operador(self.conn, "bia lima")
        self.assertEqual((de_novo["id"], de_novo["reativado"]), (novo["id"], True))
        self.assertIn("Bia Lima", [o["nome"] for o in wms.listar_operadores(self.conn)])

    def test_nome_vazio_recusado(self):
        with self.assertRaises(wms.ErroWMS):
            wms.cadastrar_operador(self.conn, "   ")


if __name__ == "__main__":
    unittest.main()

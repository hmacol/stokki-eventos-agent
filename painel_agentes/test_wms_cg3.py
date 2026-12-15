import tempfile
import unittest
from pathlib import Path

import wms


class SemearCG3(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.conn = wms.conectar(Path(self.dir.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.dir.cleanup()

    def test_102_posicoes_e_idempotente(self):
        r = wms.semear_cg3(self.conn)
        self.assertEqual(r["criadas"], 102)
        self.assertEqual(wms.obter_area(self.conn, "CG3")["temperatura"], "CONGELADO")
        pos = wms.listar_posicoes(self.conn, "CG3")
        self.assertEqual(len(pos), 102)
        paletes = [p for p in pos if p["nivel"] >= 4]
        picking = [p for p in pos if p["nivel"] <= 3]
        self.assertEqual((len(paletes), len(picking)), (51, 51))
        self.assertEqual(wms.semear_cg3(self.conn)["criadas"], 0)

    def test_enderecos_extremos(self):
        wms.semear_cg3(self.conn)
        codigos = {p["codigo"] for p in wms.listar_posicoes(self.conn, "CG3")}
        for c in ("CG3-E1-N1", "CG3-E9-N6", "CG3-E10-N1", "CG3-E17-N6"):
            self.assertIn(c, codigos)
        self.assertNotIn("CG3-E18-N1", codigos)


if __name__ == "__main__":
    unittest.main()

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

    def test_56_posicoes_e_idempotente(self):
        r = wms.semear_cg3(self.conn)
        self.assertEqual((r["criadas"], r["removidas"]), (56, 0))
        self.assertEqual(wms.obter_area(self.conn, "CG3")["temperatura"], "CONGELADO")
        pos = wms.listar_posicoes(self.conn, "CG3")
        self.assertEqual(len(pos), 56)
        self.assertEqual(len([p for p in pos if p["tipo"] == "PALLET"]), 14)
        self.assertEqual(wms.semear_cg3(self.conn)["criadas"], 0)

    def test_enderecos_extremos(self):
        wms.semear_cg3(self.conn)
        codigos = {p["codigo"] for p in wms.listar_posicoes(self.conn, "CG3")}
        for c in ("CG3-E1-N1", "CG3-E14-N3", "CG3-P1", "CG3-P14"):
            self.assertIn(c, codigos)
        for c in ("CG3-E15-N1", "CG3-E1-N4", "CG3-P15"):
            self.assertNotIn(c, codigos)

    def test_apaga_as_posicoes_vazias_do_desenho_anterior(self):
        wms.criar_area(self.conn, "CG3", "CAM_CONGELADA")
        wms.gerar_posicoes(self.conn, "CG3", 17, 6, 0)   # o que já foi semeado em produção em 15/12
        r = wms.semear_cg3(self.conn)
        self.assertEqual((r["criadas"], r["removidas"], r["com_saldo"]), (14, 60, []))
        self.assertEqual(len(wms.listar_posicoes(self.conn, "CG3")), 56)


if __name__ == "__main__":
    unittest.main()

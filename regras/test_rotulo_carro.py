# -*- coding: utf-8 -*-
import sqlite3
import unittest

from regras.tipo_carga_embarcador import rotulo_carro


class RotuloCarro(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE interno (sender_id INTEGER, habilidade TEXT)")
        self.conn.executemany("INSERT INTO interno VALUES (?, ?)",
                              [(1, "Seco"), (2, "refrigerado"), (3, "Congelado")])

    def tearDown(self):
        self.conn.close()

    def test_um_pedido_frio_faz_a_rota_fria(self):
        for frio in (2, 3):
            self.assertEqual(rotulo_carro(self.conn, "FIORINO", [1, frio]), "Fiorino · Refrigerado/Congelado")

    def test_so_seco_ou_sem_cadastro_e_seco(self):
        self.assertEqual(rotulo_carro(self.conn, "FIORINO", [1, 99, None]), "Fiorino · Seco")

    def test_rota_sem_tipo_de_veiculo_e_fiorino(self):
        self.assertEqual(rotulo_carro(self.conn, None, []), "Fiorino · Seco")


if __name__ == "__main__":
    unittest.main()

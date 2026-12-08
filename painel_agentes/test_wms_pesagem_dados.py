# -*- coding: utf-8 -*-
"""
Dados da pesagem na entrada: peso da caixa, marca "pesar na entrada" e faixa de peso do produto.
Rodar (da raiz): py -3.11 -m unittest painel_agentes.test_wms_pesagem_dados -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import wms  # noqa: E402
import wms_caixas  # noqa: E402
from wms import ErroWMS  # noqa: E402


def _colunas(conn, tabela):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({tabela})")}


class TestDadosDaPesagem(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.caminho = Path(self._tmp.name) / "dados.db"
        self.conn = wms_caixas.conectar(self.caminho)
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, unidade, "
            "atualizado_em) VALUES (1, 900, 'QJ1', 'QUEIJO PECA', 'ACME', 48, 'KG', '2026-12-08 10:00:00')")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def test_colunas_novas_existem_e_migracao_e_idempotente(self):
        self.conn.close()
        self.conn = wms_caixas.conectar(self.caminho)   # segunda conexao: ALTER nao pode falhar
        self.assertTrue({"peso_kg", "uuid_pesada"} <= _colunas(self.conn, "wms_caixas"))
        self.assertTrue({"pesar_entrada", "peso_min_kg", "peso_max_kg"} <= _colunas(self.conn, "wms_produtos"))

    def test_produto_novo_nao_pesa_por_padrao(self):
        p = wms.obter_produto(self.conn, 1)
        self.assertFalse(p["pesar_entrada"])
        self.assertIsNone(p["peso_min_kg"])
        self.assertIsNone(p["peso_max_kg"])

    def test_definir_pesagem_grava_flag_e_faixa(self):
        p = wms.definir_pesagem(self.conn, 1, True, "0,5", 3)
        self.assertTrue(p["pesar_entrada"])
        self.assertEqual((p["peso_min_kg"], p["peso_max_kg"]), (0.5, 3.0))

    def test_marca_sem_faixa_e_valida(self):
        p = wms.definir_pesagem(self.conn, 1, True)
        self.assertTrue(p["pesar_entrada"])
        self.assertIsNone(p["peso_min_kg"])

    def test_faixa_so_com_min_e_max_juntos(self):
        with self.assertRaises(ErroWMS):
            wms.definir_pesagem(self.conn, 1, True, 0.5, None)
        with self.assertRaises(ErroWMS):
            wms.definir_pesagem(self.conn, 1, True, None, 3)

    def test_faixa_recusa_zero_negativo_nan_texto_e_min_maior_que_max(self):
        for minimo, maximo in ((0, 3), (-1, 3), (0.5, 0), ("abc", 3), (float("nan"), 3),
                               (0.5, float("inf")), (4, 3)):
            with self.subTest(minimo=minimo, maximo=maximo):
                with self.assertRaises(ErroWMS):
                    wms.definir_pesagem(self.conn, 1, True, minimo, maximo)
        self.assertFalse(wms.obter_produto(self.conn, 1)["pesar_entrada"])   # nada foi gravado

    def test_desligar_zera_a_faixa(self):
        wms.definir_pesagem(self.conn, 1, True, 0.5, 3)
        p = wms.definir_pesagem(self.conn, 1, False, 0.5, 3)
        self.assertFalse(p["pesar_entrada"])
        self.assertEqual((p["peso_min_kg"], p["peso_max_kg"]), (None, None))

    def test_produto_inexistente_da_erro(self):
        with self.assertRaises(ErroWMS):
            wms.definir_pesagem(self.conn, 999, True)

    def test_sincronizacao_com_a_stokki_nao_apaga_a_marca(self):
        wms.definir_pesagem(self.conn, 1, True, 0.5, 3)
        wms.upsert_produto_stokki(self.conn, {"stokki_id": 900, "sku": "QJ1", "descricao": "QUEIJO PECA 2",
                                              "unidade": "KG"})
        wms.atualizar_perfil_produto(self.conn, 900, {"unidade": "KG", "peso_liquido_kg": 2})
        self.conn.commit()
        p = wms.obter_produto(self.conn, 1)
        self.assertTrue(p["pesar_entrada"])
        self.assertEqual((p["peso_min_kg"], p["peso_max_kg"]), (0.5, 3.0))
        self.assertEqual(p["descricao"], "QUEIJO PECA 2")


if __name__ == "__main__":
    unittest.main()

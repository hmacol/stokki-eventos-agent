# -*- coding: utf-8 -*-
"""
Tolerancia de 2% no peso do produto pesado na entrada (Hugo, 08/12/2026): a soma dos pesos reais
quase nunca bate com os kg da NF, entao diferenca ate 2% da quantidade da NF nao e falta nem sobra.
Produto sem pesar_entrada segue exato.

    py -3.11 -m unittest test_wms_tolerancia_peso   (de dentro de painel_agentes/)
"""
import sys
import tempfile
import unittest
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import wms  # noqa: E402
import wms_pedidos  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.conn = wms_pedidos.conectar(Path(self._tmp.name) / "dados.db")
        for pid, pesar in ((1, True), (2, False)):
            self.conn.execute(
                "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, unidade, qtd_por_caixa, "
                "atualizado_em) VALUES (?, ?, ?, 'P', 'EMB', 'KG', 1, 'x')", (pid, 900 + pid, f"S{pid}"))
        self.conn.execute("INSERT INTO wms_recebimentos (id, id_stokki, codigo, estado, lido_em, atualizado_em) "
                          "VALUES (1, 5001, '#PE-5001', 'ESPERADO', 'x', 'x')")
        for item, prod in ((10, 1), (11, 2)):
            self.conn.execute("INSERT INTO wms_recebimento_itens (id, recebimento_id, linha, descricao, "
                              "qtd_embalagem, qtd_un, produto_id) VALUES (?, 1, ?, 'I', 1, 100, ?)",
                              (item, item, prod))
        self.conn.commit()
        wms.definir_pesagem(self.conn, 1, True)

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def recebido(self, item, qtd):
        self.conn.execute("UPDATE wms_recebimento_itens SET qtd_enderecada = ? WHERE id = ?", (qtd, item))
        self.conn.commit()

    def situacao(self, item):
        linhas = wms_pedidos.resumo_encerramento(self.conn, 1)["linhas"]
        return next(l["situacao"] for l in linhas if l["item_id"] == item)

    def faltas(self):
        return [f["id"] for f in wms_pedidos.faltas_do_recebimento(self.conn, 1)]


class Tolerancia(Base):
    def test_ate_2_por_cento_a_menos_nao_e_falta_no_produto_pesado(self):
        self.recebido(10, 98)
        self.assertNotIn(10, self.faltas())
        self.assertEqual(self.situacao(10), "OK")

    def test_mais_de_2_por_cento_a_menos_e_falta(self):
        self.recebido(10, 97.9)
        self.assertIn(10, self.faltas())
        self.assertEqual(self.situacao(10), "FALTA")

    def test_ate_2_por_cento_a_mais_e_ok_e_acima_e_sobra(self):
        self.recebido(10, 102)
        self.assertEqual(self.situacao(10), "OK")
        self.recebido(10, 102.1)
        self.assertEqual(self.situacao(10), "SOBRA")

    def test_produto_nao_pesado_segue_exato(self):
        self.recebido(11, 99.9)
        self.assertIn(11, self.faltas())
        self.assertEqual(self.situacao(11), "FALTA")
        self.recebido(11, 100.1)
        self.assertEqual(self.situacao(11), "SOBRA")

    def test_recebimento_dentro_da_tolerancia_nao_tem_falta_pra_encerrar(self):
        self.recebido(10, 99)
        self.recebido(11, 100)
        self.assertEqual(self.faltas(), [])
        self.assertFalse(wms_pedidos.resumo_encerramento(self.conn, 1)["divergente"])

    def test_rascunho_da_conferencia_conta_na_tolerancia(self):
        r = wms_pedidos.resumo_encerramento(self.conn, 1, rascunho={10: {"quantidade": 98.5}})
        self.assertEqual(next(l["situacao"] for l in r["linhas"] if l["item_id"] == 10), "OK")


if __name__ == "__main__":
    unittest.main()

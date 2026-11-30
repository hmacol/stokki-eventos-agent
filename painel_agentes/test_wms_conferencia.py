# -*- coding: utf-8 -*-
"""
Conferencia cega: o rascunho nao mexe em estoque; so aplicar lanca na DOCA.
Rodar (de dentro de painel_agentes/): py -3.11 -m unittest test_wms_conferencia -v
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
import wms_conferencia as conf  # noqa: E402
import wms_doca  # noqa: E402
import wms_pedidos  # noqa: E402
from wms import ErroWMS  # noqa: E402


class TestConferenciaCega(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.conn = wms_doca.conectar(Path(self._tmp.name) / "dados.db")
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, ean, dun, "
            "qtd_por_caixa, unidade, controla_validade, atualizado_em) VALUES (1, 900, '72400017', "
            "'COXINHA FESTA', 'MARIA DOLORES', 48, '724000170000', NULL, 6, 'UN', 1, '2026-09-21 10:00:00')")
        self.conn.execute("INSERT INTO wms_recebimentos (id, id_stokki, codigo, estado, lido_em, atualizado_em) "
                          "VALUES (1, 5001, '#PE-5001', 'ESPERADO', '2026-11-01 10:00:00', '2026-11-01 10:00:00')")
        self.conn.execute("INSERT INTO wms_recebimento_itens (id, recebimento_id, linha, descricao, qtd_embalagem, "
                          "qtd_un, produto_id) VALUES (10, 1, 1, 'COXINHA FESTA', 1, 12, 1)")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _saldo_doca(self):
        wms_doca.garantir_doca(self.conn)
        return wms._saldo_atual(self.conn, "DOC1-P1", 1, "L1", "2027-01-01")

    def _enderecada(self):
        return self.conn.execute("SELECT qtd_enderecada FROM wms_recebimento_itens WHERE id = 10").fetchone()[0]

    def test_registrar_nao_mexe_em_estoque_nem_na_barra(self):
        conf.registrar_quantidade(self.conn, 1, 10, 10, "l1", "2027-01-01", "u1")
        self.assertEqual(self._saldo_doca(), 0)
        self.assertEqual(self._enderecada(), 0)
        self.assertEqual(conf.totais(self.conn, 1)[10]["quantidade"], 10)

    def test_uuid_repetido_nao_soma_duas_vezes(self):
        conf.registrar_quantidade(self.conn, 1, 10, 10, "L1", None, "u1")
        r = conf.registrar_quantidade(self.conn, 1, 10, 10, "L1", None, "u1")
        self.assertTrue(r["duplicado"])
        self.assertEqual(conf.totais(self.conn, 1)[10]["quantidade"], 10)

    def test_resumo_usa_o_rascunho_e_aplicar_lanca_na_doca(self):
        conf.registrar_quantidade(self.conn, 1, 10, 10, "L1", "2027-01-01", "u1")
        res = wms_pedidos.resumo_encerramento(self.conn, 1, conf.totais(self.conn, 1))
        self.assertEqual((res["linhas"][0]["recebido"], res["linhas"][0]["situacao"]), (10.0, "FALTA"))
        self.assertEqual(conf.aplicar(self.conn, 1), 1)
        self.assertEqual(self._saldo_doca(), 10)
        self.assertEqual(self._enderecada(), 10)
        self.assertEqual(conf.totais(self.conn, 1), {})
        self.assertEqual(conf.aplicar(self.conn, 1), 0)   # nada a lancar de novo

    def test_recontagem_limpa_so_a_linha(self):
        conf.registrar_quantidade(self.conn, 1, 10, 9, "L1", None, "u1")
        conf.limpar_item(self.conn, 1, 10)
        self.assertEqual(conf.totais(self.conn, 1), {})
        conf.registrar_quantidade(self.conn, 1, 10, 12, "L1", None, "u2")
        self.assertEqual(conf.totais(self.conn, 1)[10]["quantidade"], 12)

    def test_quantidade_invalida_e_recebimento_encerrado(self):
        with self.assertRaises(ErroWMS):
            conf.registrar_quantidade(self.conn, 1, 10, 0, "", None, "u1")
        self.conn.execute("UPDATE wms_recebimentos SET estado = 'ENDERECADO' WHERE id = 1")
        self.conn.commit()
        with self.assertRaises(ErroWMS):
            conf.registrar_quantidade(self.conn, 1, 10, 5, "", None, "u1")

    def test_caixa_registrada_so_vira_estoque_ao_aplicar(self):
        cria = wms_caixas.criar_caixas(self.conn, produto_id=1, lote="L1", validade="2027-01-01",
                                       qtd_un=6, quantidade=2)
        s1, s2 = cria["seriais"][0], cria["seriais"][1]
        r = conf.registrar_caixa(self.conn, 1, 10, s1)
        self.assertFalse(r["duplicado"])
        self.assertTrue(conf.registrar_caixa(self.conn, 1, 10, s1)["duplicado"])   # bipe repetido nao soma
        conf.registrar_caixa(self.conn, 1, 10, s2)
        self.assertEqual(conf.totais(self.conn, 1)[10], {"quantidade": 12.0, "caixas": 2})
        self.assertEqual(wms_caixas.obter_caixa(self.conn, s1)["situacao"], "IMPRESSA")
        self.assertEqual(self._saldo_doca(), 0)
        conf.aplicar(self.conn, 1)
        self.assertEqual(wms_caixas.obter_caixa(self.conn, s1)["situacao"], "EM_ESTOQUE")
        self.assertEqual(self._saldo_doca(), 12)
        self.assertEqual(self._enderecada(), 12)

    def test_caixa_de_outro_produto_e_recusada(self):
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, ean, dun, "
            "qtd_por_caixa, unidade, controla_validade, atualizado_em) VALUES (2, 901, 'X', 'OUTRO', 'MD', 48, "
            "'1', NULL, 6, 'UN', 1, '2026-09-21 10:00:00')")
        self.conn.commit()
        s = wms_caixas.criar_caixas(self.conn, produto_id=2, lote="L1", validade="2027-01-01", qtd_un=6, quantidade=1)["seriais"][0]
        with self.assertRaises(ErroWMS):
            conf.registrar_caixa(self.conn, 1, 10, s)


if __name__ == "__main__":
    unittest.main()

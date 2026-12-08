# -*- coding: utf-8 -*-
"""
Pesada no recebimento: cada unidade pesada vira uma caixa com peso, uma etiqueta na fila e uma
linha no rascunho da conferencia cega. A NF vem em kg: qtd_un da caixa pesada = peso em kg.
Rodar (da raiz): py -3.11 -m unittest painel_agentes.test_wms_pesada -v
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
import wms_fila_impressao  # noqa: E402
from wms import ErroWMS  # noqa: E402

OP = {"id": "7", "nome": "JOAO"}


class TestPesada(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.conn = wms_doca.conectar(Path(self._tmp.name) / "dados.db")
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, unidade, "
            "controla_validade, atualizado_em) VALUES (1, 900, 'QJ1', 'QUEIJO PECA', 'ACME', 48, 'KG', 0, "
            "'2026-12-08 10:00:00')")
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, unidade, "
            "controla_validade, atualizado_em) VALUES (2, 901, 'PR1', 'PRESUNTO', 'ACME', 48, 'KG', 1, "
            "'2026-12-08 10:00:00')")
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, unidade, "
            "controla_validade, atualizado_em) VALUES (3, 902, 'CX1', 'CAIXA COMUM', 'ACME', 48, 'UN', 0, "
            "'2026-12-08 10:00:00')")
        self.conn.execute("INSERT INTO wms_recebimentos (id, id_stokki, codigo, estado, lido_em, atualizado_em) "
                          "VALUES (1, 5001, '#PE-5001', 'ESPERADO', '2026-12-08 10:00:00', '2026-12-08 10:00:00')")
        for item_id, prod in ((10, 1), (11, 2), (12, 3)):
            self.conn.execute("INSERT INTO wms_recebimento_itens (id, recebimento_id, linha, descricao, "
                              "qtd_embalagem, qtd_un, produto_id) VALUES (?, 1, ?, 'ITEM', 1, 25, ?)",
                              (item_id, item_id, prod))
        self.conn.commit()
        wms.definir_pesagem(self.conn, 1, True, 0.5, 5)
        wms.definir_pesagem(self.conn, 2, True)

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _pesar(self, peso, uuid, item=10, lote="L1", validade=None):
        return conf.registrar_pesada(self.conn, 1, item, peso, uuid, lote, validade, operador=OP)

    def _n_caixas(self):
        return self.conn.execute("SELECT COUNT(*) FROM wms_caixas").fetchone()[0]

    def test_pesada_cria_caixa_com_peso_e_conta_na_conferencia(self):
        r = self._pesar("1,25", "u1")
        caixa = wms_caixas.obter_caixa(self.conn, r["serial"])
        self.assertEqual(caixa["situacao"], "IMPRESSA")
        self.assertEqual(caixa["peso_kg"], 1.25)
        self.assertEqual(caixa["qtd_un"], 1.25)          # NF em kg: a quantidade da caixa e o peso
        self.assertEqual(caixa["lote"], "L1")
        self.assertFalse(r["duplicado"])
        self.assertEqual(r["peso_kg"], 1.25)
        self.assertEqual(r["item"], {"quantidade": 1.25, "caixas": 1})
        trabalhos = wms_fila_impressao.listar(self.conn)
        self.assertEqual(len(trabalhos), 1)
        self.assertEqual((trabalhos[0]["tipo"], trabalhos[0]["tamanho"], trabalhos[0]["itens"]),
                         ("CAIXA", "10x5", [r["serial"]]))
        self.assertEqual(trabalhos[0]["id"], r["impressao_id"])
        self.assertEqual(trabalhos[0]["titulo"], "QUEIJO PECA · pesada 1,250 kg")

    def test_soma_das_pesadas_vai_pra_doca_em_kg(self):
        for i, peso in enumerate((1.25, 2.5, 0.75)):
            self._pesar(peso, f"u{i}")
        self.assertEqual(conf.totais(self.conn, 1)[10], {"quantidade": 4.5, "caixas": 3})
        self.assertEqual(conf.aplicar(self.conn, 1, operador=OP), 3)
        wms_doca.garantir_doca(self.conn)
        self.assertEqual(wms._saldo_atual(self.conn, "DOC1-P1", 1, "L1", ""), 4.5)

    def test_mesmo_uuid_nao_duplica_caixa_nem_etiqueta(self):
        a = self._pesar(1.5, "u1")
        b = self._pesar(1.5, "u1")
        self.assertTrue(b["duplicado"])
        self.assertEqual(a["serial"], b["serial"])
        self.assertEqual(a["impressao_id"], b["impressao_id"])
        self.assertEqual(self._n_caixas(), 1)
        self.assertEqual(len(wms_fila_impressao.listar(self.conn)), 1)
        self.assertEqual(conf.totais(self.conn, 1)[10]["caixas"], 1)

    def test_uuid_duplicado_completa_rascunho_se_faltava(self):
        a = self._pesar(1.5, "u1")
        self.conn.execute("DELETE FROM wms_conferencia_rascunho WHERE serial = ?", (a["serial"],))
        self.conn.commit()                                  # queda entre criar a caixa e registrar
        b = self._pesar(1.5, "u1")
        self.assertTrue(b["duplicado"])
        self.assertEqual(self._n_caixas(), 1)
        self.assertEqual(conf.totais(self.conn, 1)[10], {"quantidade": 1.5, "caixas": 1})

    def test_aceita_virgula_decimal(self):
        self.assertEqual(self._pesar("2,5", "u1")["peso_kg"], 2.5)

    def test_recusa_zero_negativo_nan_inf_e_texto(self):
        for i, peso in enumerate((0, -1, "-2,5", "abc", "", None, float("nan"), float("inf"), "1,2,3")):
            with self.subTest(peso=peso):
                with self.assertRaises(ErroWMS):
                    self._pesar(peso, f"x{i}")
        self.assertEqual(self._n_caixas(), 0)
        self.assertEqual(wms_fila_impressao.listar(self.conn), [])

    def test_recusa_fora_da_faixa_com_mensagem(self):
        with self.assertRaises(ErroWMS) as c:
            self._pesar(5.5, "u1")
        self.assertIn("0,5", str(c.exception))
        self.assertIn("5", str(c.exception))
        with self.assertRaises(ErroWMS):
            self._pesar(0.3, "u2")
        self.assertEqual(self._pesar(0.5, "u3")["peso_kg"], 0.5)     # limites incluidos
        self.assertEqual(self._pesar(5, "u4")["peso_kg"], 5.0)
        self.assertEqual(self._n_caixas(), 2)

    def test_recusa_produto_sem_pesar_entrada(self):
        with self.assertRaises(ErroWMS):
            self._pesar(1, "u1", item=12)

    def test_recusa_recebimento_encerrado(self):
        self.conn.execute("UPDATE wms_recebimentos SET estado = 'RECEBIDO' WHERE id = 1")
        self.conn.commit()
        with self.assertRaises(ErroWMS):
            self._pesar(1, "u1")
        self.assertEqual(self._n_caixas(), 0)

    def test_recusa_uuid_vazio(self):
        with self.assertRaises(ErroWMS):
            self._pesar(1, "")

    def test_validade_obrigatoria_quando_produto_controla(self):
        with self.assertRaises(ErroWMS):
            self._pesar(1.2, "u1", item=11, validade=None)
        self.assertEqual(self._n_caixas(), 0)                # nada ficou pela metade
        r = self._pesar(1.2, "u2", item=11, validade="2027-01-31")
        self.assertEqual(wms_caixas.obter_caixa(self.conn, r["serial"])["validade"], "2027-01-31")

    def test_criar_caixas_so_aceita_peso_com_uma_caixa(self):
        with self.assertRaises(ErroWMS):
            wms_caixas.criar_caixas(self.conn, produto_id=1, lote="L1", validade=None, qtd_un=1, quantidade=2,
                                    peso_kg=1.0, uuid_pesada="x")

    def test_cancelar_pesada_tira_so_aquela_caixa(self):
        a, b, c = (self._pesar(p, f"u{p}") for p in (1, 2, 3))
        conf.cancelar_pesada(self.conn, 1, 10, b["serial"], operador=OP)
        self.assertEqual(conf.totais(self.conn, 1)[10], {"quantidade": 4.0, "caixas": 2})
        situacao = lambda r: wms_caixas.obter_caixa(self.conn, r["serial"])["situacao"]  # noqa: E731
        self.assertEqual((situacao(a), situacao(b), situacao(c)), ("IMPRESSA", "CANCELADA", "IMPRESSA"))

    def test_caixa_cancelada_nao_vai_pra_doca_no_aplicar(self):
        a = self._pesar(1.5, "u1")
        b = self._pesar(2.5, "u2")
        conf.cancelar_pesada(self.conn, 1, 10, b["serial"], operador=OP)
        self.assertEqual(conf.aplicar(self.conn, 1, operador=OP), 1)
        wms_doca.garantir_doca(self.conn)
        self.assertEqual(wms._saldo_atual(self.conn, "DOC1-P1", 1, "L1", ""), 1.5)
        self.assertEqual(wms_caixas.obter_caixa(self.conn, a["serial"])["situacao"], "EM_ESTOQUE")

    def test_cancelar_marca_trabalho_pendente_como_cancelado(self):
        a = self._pesar(1.5, "u1")
        conf.cancelar_pesada(self.conn, 1, 10, a["serial"], operador=OP)
        self.assertEqual(wms_fila_impressao.obter(self.conn, a["impressao_id"])["situacao"], "CANCELADO")
        self.assertEqual(wms_fila_impressao.listar(self.conn), [])

    def test_cancelar_trabalho_ja_impresso_mantem_impresso(self):
        a = self._pesar(1.5, "u1")
        wms_fila_impressao.marcar_impresso(self.conn, a["impressao_id"], "JOAO")
        conf.cancelar_pesada(self.conn, 1, 10, a["serial"], operador=OP)
        self.assertEqual(wms_fila_impressao.obter(self.conn, a["impressao_id"])["situacao"], "IMPRESSO")
        self.assertEqual(wms_caixas.obter_caixa(self.conn, a["serial"])["situacao"], "CANCELADA")

    def test_cancelar_duas_vezes_e_idempotente(self):
        a = self._pesar(1.5, "u1")
        conf.cancelar_pesada(self.conn, 1, 10, a["serial"], operador=OP)
        r = conf.cancelar_pesada(self.conn, 1, 10, a["serial"], operador=OP)
        self.assertTrue(r["duplicado"])

    def test_recusa_caixa_de_outro_item_ou_que_nao_e_pesada(self):
        a = self._pesar(1.5, "u1")
        with self.assertRaises(ErroWMS):
            conf.cancelar_pesada(self.conn, 1, 11, a["serial"], operador=OP)       # item errado
        comum = wms_caixas.criar_caixas(self.conn, produto_id=1, lote="L1", validade=None, qtd_un=1,
                                        quantidade=1)["seriais"][0]
        with self.assertRaises(ErroWMS):
            conf.cancelar_pesada(self.conn, 1, 10, comum, operador=OP)             # caixa comum, nao pesada
        with self.assertRaises(ErroWMS):
            conf.cancelar_pesada(self.conn, 1, 10, "C9999999", operador=OP)        # nao existe
        self.assertEqual(conf.totais(self.conn, 1)[10]["caixas"], 1)

    def test_cancelar_trabalho_da_fila(self):
        i = wms_fila_impressao.enfileirar(self.conn, tipo="CAIXA", tamanho="10x5", itens=["C1"], titulo="x")
        self.conn.commit()
        self.assertEqual(wms_fila_impressao.cancelar_trabalho(self.conn, i)["situacao"], "CANCELADO")
        self.assertEqual(wms_fila_impressao.cancelar_trabalho(self.conn, i)["situacao"], "CANCELADO")
        with self.assertRaises(ErroWMS):
            wms_fila_impressao.cancelar_trabalho(self.conn, 999)

    def test_pesadas_do_recebimento_lista_peso_e_se_ja_imprimiu(self):
        a = self._pesar(1.5, "u1")
        b = self._pesar(2.25, "u2")
        wms_fila_impressao.marcar_impresso(self.conn, a["impressao_id"], "JOAO")
        c = self._pesar(1.0, "u3")
        conf.cancelar_pesada(self.conn, 1, 10, c["serial"], operador=OP)
        lista = conf.pesadas_do_recebimento(self.conn, 1)
        self.assertEqual(list(lista), [10])
        self.assertEqual([(p["serial"], p["peso_kg"], p["impresso"]) for p in lista[10]],
                         [(a["serial"], 1.5, True), (b["serial"], 2.25, False)])
        self.assertEqual(lista[10][1]["impressao_id"], b["impressao_id"])

    def test_pesadas_do_recebimento_ignora_caixa_comum_bipada(self):
        comum = wms_caixas.criar_caixas(self.conn, produto_id=3, lote="L1", validade=None, qtd_un=1,
                                        quantidade=1)["seriais"][0]
        conf.registrar_caixa(self.conn, 1, 12, comum)
        self.assertEqual(conf.pesadas_do_recebimento(self.conn, 1), {})

    def test_mesmo_uuid_com_outro_peso_e_recusado(self):
        """Revisao final 08/12 (1): resposta perdida + peso novo nao pode reimprimir a etiqueta do peso antigo."""
        self._pesar("1,25", "u1")
        with self.assertRaises(ErroWMS) as e:
            self._pesar("2,10", "u1")
        self.assertIn("1,250", str(e.exception))
        self.assertEqual(self._n_caixas(), 1)
        self.assertTrue(self._pesar("1,250", "u1")["duplicado"])    # mesmo peso segue idempotente

    def test_recontar_cancela_as_pesadas_do_item(self):
        """Revisao final 08/12 (3): recontar nao pode deixar caixa etiquetada IMPRESSA sem dono."""
        a = self._pesar("1", "u1")["serial"]
        b = self._pesar("2", "u2", item=11, validade="2027-01-01")["serial"]
        comum = wms_caixas.criar_caixas(self.conn, produto_id=1, lote="L", validade=None, qtd_un=1,
                                        quantidade=1)["seriais"][0]
        conf.registrar_caixa(self.conn, 1, 10, comum)
        conf.limpar_item(self.conn, 1, 10)
        self.assertEqual(wms_caixas.obter_caixa(self.conn, a)["situacao"], "CANCELADA")
        self.assertEqual(wms_caixas.obter_caixa(self.conn, b)["situacao"], "IMPRESSA")   # outro item intacto
        self.assertEqual(wms_caixas.obter_caixa(self.conn, comum)["situacao"], "IMPRESSA")  # caixa comum: como antes
        self.assertEqual(conf.pesadas_do_recebimento(self.conn, 1).get(10, []), [])

    def test_pesadas_do_recebimento_migra_banco_antigo(self):
        """Revisao final 08/12 (5): GET do recebimento logo apos o deploy nao pode dar 'no such column'."""
        self.conn.execute("DROP INDEX IF EXISTS idx_wms_caixas_uuid_pesada")
        self.conn.execute("ALTER TABLE wms_caixas DROP COLUMN uuid_pesada")
        self.conn.execute("ALTER TABLE wms_caixas DROP COLUMN peso_kg")
        self.conn.commit()
        self.assertEqual(conf.pesadas_do_recebimento(self.conn, 1), {})

    def test_formatar_peso(self):
        self.assertEqual(wms.formatar_peso(1.25), "1,250 kg")
        self.assertEqual(wms.formatar_peso(12), "12,000 kg")
        self.assertEqual(wms.formatar_peso(0.05), "0,050 kg")


if __name__ == "__main__":
    unittest.main()

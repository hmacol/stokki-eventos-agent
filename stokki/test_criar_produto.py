# -*- coding: utf-8 -*-
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "painel_agentes"))

import cadastrar_produtos_stokki as job
from nucleo import cadastro_produto as cp
from stokki.criar_produto import ErroStokki, criar_produto


class Resp:
    def __init__(self, j):
        self._j = j

    def raise_for_status(self):
        pass

    def json(self):
        return self._j


class SessaoFalsa:
    """Catalogo em memoria; so responde a tabela de produtos. Sem rede."""
    def __init__(self, existentes=(), pagina=500):
        self.catalogo = list(existentes)   # (stokki_id, sku, ean, embarcador_id[, ativo[, com_embarcador]])
        self.pagina = pagina
        self.gets = 0

    def get(self, url, params=None, **kw):
        self.gets += 1
        termo = str(params["input_search"]).upper()
        linhas = []
        for t in self.catalogo:
            sid, sku, ean, emb = t[:4]
            ativo = t[4] if len(t) > 4 else True
            if termo in (sku.upper().strip(), ean):
                det = [{"label": "SKU", "value": sku}, {"label": "GTIN/EAN", "value": ean}]
                if emb is not None:
                    det.insert(0, {"label": "Depositante", "value": "X", "sub": f"#stkkc-{emb}"})
                linhas.append({"selection": {"id": sid}, "product": {"text": sku, "details": det},
                               "state": {"key": "Active" if ativo else "Inactive"}})
        ini = int(params["start"])
        return Resp({"aaData": linhas[ini:ini + self.pagina], "iTotalRecords": len(linhas)})


def produto(**kw):
    p = {"sku": "M1", "ean": "7890000000001", "embarcador_id": 99, "descricao": "Prod", "unidade": "UN"}
    p.update(kw)
    return p


class TestCriarProduto(unittest.TestCase):
    def test_modo_teste_nao_chama_a_stokki(self):
        chamadas = []
        r = criar_produto(SessaoFalsa(), produto(), modo_teste=True, criar=lambda s, p, i: chamadas.append(1))
        self.assertEqual(r, {"stokki_id": None, "acao": "simulado"})
        self.assertEqual(chamadas, [])

    def test_produto_ja_existente_nao_cria_de_novo(self):
        chamadas = []
        sess = SessaoFalsa([(2597, "M1", "7890000000001", 99)])
        r = criar_produto(sess, produto(), modo_teste=False, criar=lambda s, p, i: chamadas.append(1))
        self.assertEqual(r, {"stokki_id": 2597, "acao": "ja_existia"})
        self.assertEqual(chamadas, [])

    def test_ja_existente_em_outro_embarcador_nao_conta(self):
        sess = SessaoFalsa([(5, "M1", "7890000000001", 12)])
        r = criar_produto(sess, produto(), modo_teste=True)
        self.assertEqual(r["acao"], "simulado")

    def test_cria_e_devolve_stokki_id(self):
        sess = SessaoFalsa()
        r = criar_produto(sess, produto(), modo_teste=False,
                          criar=lambda s, p, i: s.catalogo.append((77, p["sku"], p["ean"], p["embarcador_id"])))
        self.assertEqual(r, {"stokki_id": 77, "acao": "criado"})

    def test_criou_mas_nao_aparece_levanta(self):
        with self.assertRaises(ErroStokki):
            criar_produto(SessaoFalsa(), produto(), modo_teste=False, criar=lambda s, p, i: None)

    def test_sku_com_caixa_e_espaco_diferentes_casa(self):
        sess = SessaoFalsa([(9, " m1 ", "7890000000001", 99)])
        self.assertEqual(criar_produto(sess, produto(), modo_teste=True)["acao"], "ja_existia")

    def test_ean_igual_com_sku_diferente_e_conflito(self):
        sess = SessaoFalsa([(9, "OUTRO", "7890000000001", 99)])
        with self.assertRaises(ErroStokki):
            criar_produto(sess, produto(), modo_teste=False, criar=lambda s, p, i: self.fail("nao cria"))

    def test_varias_paginas(self):
        sess = SessaoFalsa([(1, "M1", "7890000000001", 12), (2, "M1", "7890000000001", 13),
                            (3, "M1", "7890000000001", 99)], pagina=1)
        self.assertEqual(criar_produto(sess, produto(), modo_teste=True)["stokki_id"], 3)

    def test_sem_embarcador_id_nao_conta(self):
        sess = SessaoFalsa([(9, "M1", "7890000000001", None)])
        self.assertEqual(criar_produto(sess, produto(), modo_teste=True)["acao"], "simulado")

    def test_inativo_completa_pelo_id_sem_criar_de_novo(self):
        sess = SessaoFalsa([(9, "M1", "7890000000001", 99, False)])
        ids = []

        def criar(s, p, i):
            ids.append(i)
            s.catalogo[0] = (9, "M1", "7890000000001", 99, True)
        r = criar_produto(sess, produto(), modo_teste=False, criar=criar)
        self.assertEqual((r, ids), ({"stokki_id": 9, "acao": "criado"}, [9]))
        self.assertEqual(len(sess.catalogo), 1)

    def test_inativo_que_continua_inativo_falha(self):
        sess = SessaoFalsa([(9, "M1", "7890000000001", 99, False)])
        with self.assertRaises(ErroStokki):
            criar_produto(sess, produto(), modo_teste=False, criar=lambda s, p, i: None)

    def test_inativo_em_modo_teste_nao_devolve_id(self):
        sess = SessaoFalsa([(9, "M1", "7890000000001", 99, False)])
        self.assertEqual(criar_produto(sess, produto(), modo_teste=True), {"stokki_id": None, "acao": "simulado"})


class TestJob(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE wms_produtos (id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT, "
                          "descricao TEXT, embarcador TEXT, embarcador_id INTEGER, ean TEXT, dun TEXT, "
                          "unidade TEXT, stokki_id INTEGER, ativo INTEGER DEFAULT 0, atualizado_em TEXT)")
        cp.garantir_colunas(self.conn)
        for sku, ean in (("A1", "7890000000011"), ("B2", "7890000000022")):
            self.conn.execute("INSERT INTO wms_produtos (sku, descricao, embarcador_id, ean, unidade, "
                              "cadastro_estado) VALUES (?,?,99,?,'UN','APROVADO')", (sku, sku, ean))
        self.conn.commit()

    def estado(self, sku):
        return self.conn.execute("SELECT cadastro_estado FROM wms_produtos WHERE sku=?", (sku,)).fetchone()[0]

    @staticmethod
    def criador(s, p, i=None):
        s.catalogo.append((100 + len(s.catalogo), p["sku"], p["ean"], p["embarcador_id"]))

    def test_job_sem_chave_nao_faz_nada(self):
        self.assertFalse(job.ativo({}))
        self.assertFalse(job.ativo({"cadastro_produtos": {}}))
        self.assertFalse(job.ativo({"cadastro_produtos": {"stokki_ativo": False}}))
        self.assertTrue(job.ativo({"cadastro_produtos": {"stokki_ativo": True}}))

    def test_job_marca_na_stokki_so_se_criou(self):
        def criar(s, p, i):
            if p["sku"] == "A1":
                self.criador(s, p)
        r = job.processar(self.conn, SessaoFalsa(), criar=criar)
        self.assertEqual((r["criado"], r["falha"]), (1, 1))
        self.assertEqual(self.estado("A1"), "NA_STOKKI")
        self.assertEqual(self.estado("B2"), "APROVADO")

    def test_modo_teste_nao_marca(self):
        r = job.processar(self.conn, SessaoFalsa(), modo_teste=True)
        self.assertEqual(r["simulado"], 2)
        self.assertEqual(self.estado("A1"), "APROVADO")

    def test_falha_na_stokki_mantem_aprovado_e_registra_motivo(self):
        def criar(s, p, i):
            raise RuntimeError("Stokki 500")
        r = job.processar(self.conn, SessaoFalsa(), criar=criar)
        self.assertEqual(r["falha"], 2)   # continuou pro segundo
        self.assertEqual(self.estado("A1"), "APROVADO")
        ev = self.conn.execute("SELECT motivo FROM wms_produto_cadastro_eventos").fetchall()
        self.assertEqual(len(ev), 2)
        self.assertIn("Stokki 500", ev[0][0])

    def test_job_duas_vezes_nao_duplica(self):
        sess = SessaoFalsa()
        job.processar(self.conn, sess, criar=self.criador)
        n = len(sess.catalogo)
        r = job.processar(self.conn, sess, criar=self.criador)
        self.assertEqual(len(sess.catalogo), n)
        self.assertEqual(sum(r.values()), 0)

    def test_ja_existia_marca_com_o_id_existente(self):
        sess = SessaoFalsa([(555, "A1", "7890000000011", 99)])
        job.processar(self.conn, sess, criar=self.criador)
        self.assertEqual(self.conn.execute("SELECT stokki_id FROM wms_produtos WHERE sku='A1'").fetchone()[0], 555)

    def test_produto_adotado_pela_sync_no_meio_nao_e_falha(self):
        def criar(s, p, i):
            self.criador(s, p)
            self.conn.execute("UPDATE wms_produtos SET cadastro_estado='NA_STOKKI' WHERE id=?", (p["id"],))
            self.conn.commit()
        r = job.processar(self.conn, SessaoFalsa(), criar=criar)
        self.assertEqual(r["falha"], 0)

    def test_stokki_id_de_outra_linha_e_conflito_e_nao_falha_em_loop(self):
        self.conn.execute("CREATE UNIQUE INDEX ux_stokki ON wms_produtos(stokki_id)")
        self.conn.execute("INSERT INTO wms_produtos (sku, descricao, embarcador_id, stokki_id, ativo) VALUES ('A1','dup',99,555,1)")
        self.conn.commit()
        sess = SessaoFalsa([(555, "A1", "7890000000011", 99)])
        for _ in range(2):
            r = job.processar(self.conn, sess, criar=self.criador)
            self.assertEqual((r["falha"], r["conflito"]), (0, 1))
        self.assertEqual(self.estado("A1"), "APROVADO")
        ev = self.conn.execute("SELECT motivo FROM wms_produto_cadastro_eventos WHERE motivo LIKE '%conflito%'").fetchall()
        self.assertEqual(len(ev), 1)   # nao repete o mesmo evento a cada rodada

    def test_falha_identica_nao_repete_evento(self):
        def criar(s, p, i):
            raise RuntimeError("Stokki 500")
        for _ in range(3):
            job.processar(self.conn, SessaoFalsa(), criar=criar)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM wms_produto_cadastro_eventos").fetchone()[0], 2)

    def test_modo_teste_com_produto_existente_nao_marca(self):
        r = job.processar(self.conn, SessaoFalsa([(555, "A1", "7890000000011", 99)]), modo_teste=True)
        self.assertEqual(r["ja_existia"], 1)
        self.assertEqual(self.estado("A1"), "APROVADO")

    def test_inativo_na_stokki_nao_marca_na_stokki(self):
        sess = SessaoFalsa([(555, "A1", "7890000000011", 99, False), (556, "B2", "7890000000022", 99, False)])
        r = job.processar(self.conn, sess, criar=lambda s, p, i: None)
        self.assertEqual(r["falha"], 2)
        self.assertEqual(self.estado("A1"), "APROVADO")

    def test_main_sem_chave_nao_cria_sessao_stokki(self):
        from unittest import mock
        with mock.patch.object(job, "_carregar_config", return_value={"cadastro_produtos": {}}),                 mock.patch.object(sys, "argv", ["x"]),                 mock.patch("stokki.auth.StokkiSession") as ss:
            self.assertEqual(job.main(), 0)
            ss.assert_not_called()


if __name__ == "__main__":
    unittest.main()

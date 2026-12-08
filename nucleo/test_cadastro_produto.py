"""Testes da biblioteca do cadastro de produto (nucleo/cadastro_produto.py)."""
import sqlite3
import unittest

from nucleo import cadastro_produto as cp

_DDL_WMS_PRODUTOS = """
CREATE TABLE wms_produtos (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    stokki_id             INTEGER UNIQUE,
    sku                   TEXT,
    descricao             TEXT NOT NULL,
    embarcador            TEXT,
    embarcador_id         INTEGER,
    ean                   TEXT,
    dun                   TEXT,
    categoria             TEXT,
    unidade               TEXT NOT NULL DEFAULT 'UN',
    qtd_por_caixa         REAL,
    peso_liquido_kg       REAL,
    controla_lote         INTEGER NOT NULL DEFAULT 1,
    controla_validade     INTEGER NOT NULL DEFAULT 1,
    ativo                 INTEGER NOT NULL DEFAULT 1,
    origem                TEXT NOT NULL DEFAULT 'STOKKI',
    stokki_atualizado_em  TEXT,
    perfil_lido_em        TEXT,
    atualizado_em         TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    codigo_interno        TEXT,
    temperatura           TEXT NOT NULL DEFAULT '',
    temp_min              REAL,
    temp_max              REAL
)
"""

ITEM = {"sku": "abc-1", "ean": "7890000000017", "descricao": "Molho 1L",
        "unidade": "UN", "ncm": "21039091", "dun": ""}

PREENCHIMENTO = {"unidade": "UN", "usa_caixas": 0, "peso_liquido_kg": "1,0",
                 "peso_bruto_kg": "1,1", "comprimento_cm": "10",
                 "largura_cm": "10", "altura_cm": "10"}


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(_DDL_WMS_PRODUTOS)
    cp.garantir_colunas(conn)
    return conn


def _eventos(conn, pid):
    return [(r["de"], r["para"], r["por"]) for r in conn.execute(
        "SELECT de, para, por FROM wms_produto_cadastro_eventos "
        "WHERE produto_id=? ORDER BY id", (pid,))]


class TestCadastroProduto(unittest.TestCase):
    def setUp(self):
        self.conn = _conn()

    def test_garantir_colunas_idempotente(self):
        cp.garantir_colunas(self.conn)
        cp.garantir_colunas(self.conn)

    def test_pendente_do_xml_e_idempotente(self):
        a = cp.criar_pendente_do_xml(self.conn, 7, "Emb", ITEM, "123")
        b = cp.criar_pendente_do_xml(self.conn, 7, "Emb", dict(ITEM, sku="ABC-1", descricao="outra"), "999")
        self.assertEqual(a, b)
        r = self.conn.execute("SELECT * FROM wms_produtos WHERE id=?", (a,)).fetchone()
        self.assertEqual(r["sku"], "ABC-1")
        self.assertEqual(r["origem"], "XML")
        self.assertEqual(r["cadastro_estado"], "PENDENTE")
        self.assertIsNone(r["stokki_id"])
        self.assertEqual(r["ativo"], 0)   # pendente nasce invisivel aos leitores que filtram ativo=1
        self.assertEqual(r["descricao"], "Molho 1L")
        self.assertEqual(r["cadastro_xml_nf"], "123")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM wms_produtos").fetchone()[0], 1)

    def test_mesmo_sku_embarcadores_diferentes_sao_produtos_distintos(self):
        a = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        b = cp.criar_pendente_do_xml(self.conn, 2, "B", ITEM, "2")
        self.assertNotEqual(a, b)

    def test_normalizar_numero_aceita_virgula(self):
        self.assertEqual(cp.normalizar_numero("0,340"), 0.34)
        self.assertEqual(cp.normalizar_numero("0.34"), 0.34)
        self.assertEqual(cp.normalizar_numero(2), 2.0)

    def test_normalizar_numero_rejeita_invalidos(self):
        for v in ("", "abc", "-1", "0", "inf", "nan", None):
            with self.subTest(v=v):
                with self.assertRaises(cp.ErroCadastro) as c:
                    cp.normalizar_numero(v)
                self.assertEqual(c.exception.codigo, "campo")

    def test_enviar_sem_obrigatorios_levanta_e_lista_faltas(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        with self.assertRaises(cp.ErroCadastro) as c:
            cp.enviar_para_aprovacao(self.conn, pid, "cliente")
        self.assertEqual(c.exception.codigo, "campo")
        for campo in ("usa_caixas", "peso_liquido_kg", "altura_cm"):
            self.assertIn(campo, str(c.exception))
        self.assertEqual(_eventos(self.conn, pid), [])

    def test_faltando_qtd_por_caixa_so_com_caixas(self):
        base = dict(PREENCHIMENTO, peso_liquido_kg=1.0, peso_bruto_kg=1.1,
                    comprimento_cm=1.0, largura_cm=1.0, altura_cm=1.0)
        self.assertEqual(cp.faltando(dict(base, usa_caixas=0)), [])
        self.assertEqual(cp.faltando(dict(base, usa_caixas=1)), ["qtd_por_caixa"])
        self.assertIn("usa_caixas", cp.faltando(dict(base, usa_caixas=None)))

    def test_fluxo_cliente_envia_equipe_aprova_stokki(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.salvar_rascunho(self.conn, pid, dict(PREENCHIMENTO, lixo="x"), "cliente")
        p = cp.enviar_para_aprovacao(self.conn, pid, "cliente")
        self.assertEqual(p["cadastro_estado"], "PREENCHIDO")
        self.assertEqual(p["peso_liquido_kg"], 1.0)
        p = cp.aprovar(self.conn, pid, "equipe")
        self.assertEqual(p["cadastro_estado"], "APROVADO")
        p = cp.marcar_na_stokki(self.conn, pid, 555, "sistema")
        self.assertEqual(p["cadastro_estado"], "NA_STOKKI")
        self.assertEqual(p["stokki_id"], 555)
        self.assertEqual(p["ativo"], 1)
        self.assertEqual(_eventos(self.conn, pid), [
            ("PENDENTE", "PREENCHIDO", "cliente"),
            ("PREENCHIDO", "APROVADO", "equipe"),
            ("APROVADO", "NA_STOKKI", "sistema")])

    def test_rascunho_so_em_pendente(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.salvar_rascunho(self.conn, pid, PREENCHIMENTO, "c")
        cp.enviar_para_aprovacao(self.conn, pid, "c")
        with self.assertRaises(cp.ErroCadastro) as c:
            cp.salvar_rascunho(self.conn, pid, {"dun": "1"}, "c")
        self.assertEqual(c.exception.codigo, "estado")
        with self.assertRaises(cp.ErroCadastro) as c:
            cp.salvar_rascunho(self.conn, 9999, {}, "c")
        self.assertEqual(c.exception.codigo, "nao_encontrado")

    def test_gravar_campos_nao_altera_produto_fora_de_pendente(self):
        # rascunho em corrida com a aprovacao: o UPDATE tem que respeitar o estado
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.aprovar(self.conn, pid, "e", PREENCHIMENTO)
        antes = self.conn.execute("SELECT peso_liquido_kg FROM wms_produtos WHERE id=?", (pid,)).fetchone()[0]
        with self.assertRaises(cp.ErroCadastro) as c:
            cp._gravar_campos(self.conn, pid, {"peso_liquido_kg": 99.0})
        self.assertEqual(c.exception.codigo, "estado")
        self.assertEqual(self.conn.execute("SELECT peso_liquido_kg FROM wms_produtos WHERE id=?", (pid,)).fetchone()[0], antes)

    def test_enviar_duas_vezes_nao_duplica_evento(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.salvar_rascunho(self.conn, pid, PREENCHIMENTO, "c")
        cp.enviar_para_aprovacao(self.conn, pid, "c")
        cp.enviar_para_aprovacao(self.conn, pid, "c")
        self.assertEqual(len(_eventos(self.conn, pid)), 1)

    def test_equipe_aprova_pendente_direto(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        with self.assertRaises(cp.ErroCadastro) as c:
            cp.aprovar(self.conn, pid, "equipe")
        self.assertEqual(c.exception.codigo, "campo")
        p = cp.aprovar(self.conn, pid, "equipe", dados=PREENCHIMENTO)
        self.assertEqual(p["cadastro_estado"], "APROVADO")
        self.assertEqual(_eventos(self.conn, pid), [("PENDENTE", "APROVADO", "equipe")])
        cp.aprovar(self.conn, pid, "equipe")  # no-op
        self.assertEqual(len(_eventos(self.conn, pid)), 1)

    def test_devolver_exige_motivo(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.salvar_rascunho(self.conn, pid, PREENCHIMENTO, "c")
        cp.enviar_para_aprovacao(self.conn, pid, "c")
        with self.assertRaises(cp.ErroCadastro) as c:
            cp.devolver(self.conn, pid, "equipe", "  ")
        self.assertEqual(c.exception.codigo, "campo")
        p = cp.devolver(self.conn, pid, "equipe", "peso errado")
        self.assertEqual(p["cadastro_estado"], "PENDENTE")
        self.assertEqual(p["cadastro_motivo"], "peso errado")
        cp.salvar_rascunho(self.conn, pid, {"peso_bruto_kg": "1,2"}, "c")  # devolvido edita

    def test_aprovar_grava_campos_protegidos(self):
        import json
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.salvar_rascunho(self.conn, pid, PREENCHIMENTO, "c")
        cp.enviar_para_aprovacao(self.conn, pid, "c")
        p = cp.aprovar(self.conn, pid, "equipe", dados={"dun": "17890000000014"})
        prot = json.loads(p["campos_protegidos"])
        for campo in ("unidade", "peso_liquido_kg", "altura_cm", "dun"):
            self.assertIn(campo, prot)
        self.assertEqual(p["dun"], "17890000000014")
        self.assertNotIn("temperatura", prot)

    def test_aprovar_campo_em_branco_nao_estoura_integrity(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.salvar_rascunho(self.conn, pid, PREENCHIMENTO, "c")
        cp.enviar_para_aprovacao(self.conn, pid, "c")
        p = cp.aprovar(self.conn, pid, "e", {"temperatura": "", "controla_lote": "",
                                             "controla_validade": None})
        self.assertEqual(p["cadastro_estado"], "APROVADO")
        self.assertEqual(p["temperatura"], "")
        self.assertEqual(p["controla_lote"], 1)

    def test_aprovar_numero_invalido_nao_muda_estado(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        cp.salvar_rascunho(self.conn, pid, PREENCHIMENTO, "c")
        cp.enviar_para_aprovacao(self.conn, pid, "c")
        with self.assertRaises(cp.ErroCadastro) as c:
            cp.aprovar(self.conn, pid, "e", {"peso_bruto_kg": "abc"})
        self.assertEqual(c.exception.codigo, "campo")
        self.assertEqual(self.conn.execute("SELECT cadastro_estado FROM wms_produtos WHERE id=?",
                                           (pid,)).fetchone()[0], "PREENCHIDO")
        self.assertEqual(len(_eventos(self.conn, pid)), 1)

    def test_marcar_na_stokki_id_duplicado_mantem_aprovado(self):
        a = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        b = cp.criar_pendente_do_xml(self.conn, 2, "B", ITEM, "2")
        for pid in (a, b):
            cp.aprovar(self.conn, pid, "e", PREENCHIMENTO)
        cp.marcar_na_stokki(self.conn, a, 77, "s")
        with self.assertRaises(cp.ErroCadastro):
            cp.marcar_na_stokki(self.conn, b, 77, "s")
        self.conn.commit()
        r = self.conn.execute("SELECT cadastro_estado, stokki_id FROM wms_produtos WHERE id=?", (b,)).fetchone()
        self.assertEqual((r[0], r[1]), ("APROVADO", None))
        self.assertEqual(_eventos(self.conn, b), [("PENDENTE", "APROVADO", "e")])

    def test_aprovar_estado_invalido(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        with self.assertRaises(cp.ErroCadastro) as c:
            cp.marcar_na_stokki(self.conn, pid, 1, "s")
        self.assertEqual(c.exception.codigo, "estado")

    def test_alertas_regras(self):
        ok = {"peso_liquido_kg": 1.0, "peso_bruto_kg": 1.1, "comprimento_cm": 10,
              "largura_cm": 10, "altura_cm": 10}  # 1 L, 1,1 kg/L
        self.assertEqual(cp.alertas(ok), [])
        self.assertEqual(len(cp.alertas(dict(ok, peso_bruto_kg=0.9))), 1)
        self.assertTrue(cp.alertas(dict(ok, altura_cm=0)))
        self.assertTrue(cp.alertas(dict(ok, peso_bruto_kg=10)))     # 10 kg/L
        self.assertTrue(cp.alertas(dict(ok, peso_bruto_kg=0.01, peso_liquido_kg=0.005)))  # 0,01 kg/L
        self.assertEqual(cp.alertas({}), [])

    def test_numero_fora_da_faixa_recusado(self):
        for campo, v in (("peso_bruto_kg", "1e-200"), ("peso_bruto_kg", "1e308"),
                         ("altura_cm", "1e-200"), ("altura_cm", 10001),
                         ("qtd_por_caixa", 0.5), ("qtd_por_caixa", 2.5), ("qtd_por_caixa", 100001)):
            with self.subTest(campo=campo, v=v):
                with self.assertRaises(cp.ErroCadastro) as c:
                    cp.normalizar_numero(v, campo)
                self.assertEqual(c.exception.codigo, "campo")
                self.assertIn(campo, str(c.exception))
        self.assertEqual(cp.normalizar_numero("12", "qtd_por_caixa"), 12.0)

    def test_rascunho_e_aprovar_recusam_1e_200_e_1e308(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        for campo, v in (("comprimento_cm", "1e-200"), ("peso_bruto_kg", "1e308")):
            with self.subTest(campo=campo):
                with self.assertRaises(cp.ErroCadastro):
                    cp.salvar_rascunho(self.conn, pid, {campo: v}, "cliente")
                with self.assertRaises(cp.ErroCadastro):
                    cp.aprovar(self.conn, pid, "equipe", dict(PREENCHIMENTO, **{campo: v}))
        self.assertEqual(cp._carregar(self.conn, pid)["cadastro_estado"], "PENDENTE")

    def test_alertas_volume_zero_nao_divide(self):
        r = cp.alertas({"peso_bruto_kg": 1.0, "comprimento_cm": 1e-200,
                        "largura_cm": 1e-200, "altura_cm": 1e-200})
        self.assertEqual(r, [])

    def test_texto_longo_recusado(self):
        pid = cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1")
        for campo in ("dun", "temperatura", "unidade"):
            with self.subTest(campo=campo):
                with self.assertRaises(cp.ErroCadastro) as c:
                    cp.salvar_rascunho(self.conn, pid, {campo: "x" * 61}, "cliente")
                self.assertEqual(c.exception.codigo, "campo")
        cp.salvar_rascunho(self.conn, pid, {"dun": "1" * 14}, "cliente")

    def test_pendente_sem_commit_pode_ser_desfeito(self):
        cp.criar_pendente_do_xml(self.conn, 1, "A", ITEM, "1", commit=False)
        self.conn.rollback()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM wms_produtos").fetchone()[0], 0)

    def test_pronto_para_pe_legado_none(self):
        self.assertTrue(cp.pronto_para_pe({"cadastro_estado": None}))
        self.assertTrue(cp.pronto_para_pe({}))
        self.assertTrue(cp.pronto_para_pe({"cadastro_estado": "NA_STOKKI"}))
        for e in ("PENDENTE", "PREENCHIDO", "APROVADO"):
            self.assertFalse(cp.pronto_para_pe({"cadastro_estado": e}))


if __name__ == "__main__":
    unittest.main()

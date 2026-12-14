# -*- coding: utf-8 -*-
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from notificacao_entregas import fingerprint_notificacao_entrega as fp
from notificacao_entregas import situacao_canhoto as sc
from nucleo import canhotos_manuais


class TestSituacaoCanhoto(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.caminho = Path(self._dir.name) / "t.db"
        self.conn = sqlite3.connect(self.caminho)
        self.conn.executescript("""
            CREATE TABLE nucleo_paradas (id INTEGER PRIMARY KEY, service_id INTEGER, codigo TEXT);
            CREATE TABLE nucleo_comprovantes (id INTEGER PRIMARY KEY, parada_id INTEGER, tipo TEXT,
                resultado_validacao TEXT, validado_por TEXT, dados_json TEXT);
            INSERT INTO nucleo_paradas (id, service_id, codigo) VALUES (1, 100, 'PS-1');
        """)
        canhotos_manuais.garantir_tabela(self.conn)

    def tearDown(self):
        self.conn.close()
        self._dir.cleanup()

    def _comp(self, parada, res, por="IA", grupo=False, tipo="CANHOTO"):
        dados = '{"grupo": "g1"}' if grupo else None
        cur = self.conn.execute(
            "INSERT INTO nucleo_comprovantes (parada_id, tipo, resultado_validacao, validado_por, dados_json)"
            " VALUES (?,?,?,?,?)", (parada, tipo, res, por, dados))
        self.conn.commit()
        return cur.lastrowid

    def _sit(self, foto=False):
        return sc.situacao(self.conn, 100, "PS-1", foto)

    def _manual(self, codigo):
        self.conn.execute("INSERT INTO canhotos_manuais (codigo, service_id, caminho, enviado_em)"
                          " VALUES (?, 100, 'x.pdf', '2026-12-14 10:00:00')", (codigo,))
        self.conn.commit()

    def _pendencia(self, service_id):
        c = fp.conectar(self.caminho)
        try:
            colunas = [r[1] for r in c.execute("PRAGMA table_info(notificacoes_entrega)")]
            if "canhoto_pendente" not in colunas:
                c.execute("ALTER TABLE notificacoes_entrega ADD COLUMN canhoto_pendente INTEGER NOT NULL DEFAULT 0")
            c.execute("INSERT INTO notificacoes_entrega (service_id, codigo, estado, primeira_vista_em,"
                      " atualizado_em, canhoto_pendente) VALUES (?, 'PS-1', 'ENVIADO', 'a', 'a', 1)", (service_id,))
            c.commit()
        finally:
            c.close()

    def test_aprovado_e_ok(self):                 self._comp(1, "APROVADO");                       self.assertEqual(self._sit(), sc.OK)
    def test_reprovado_pela_ia(self):             self._comp(1, "REPROVADO");                      self.assertEqual(self._sit(), sc.EM_VALIDACAO)
    def test_reprovado_por_humano(self):          self._comp(1, "REPROVADO", por="HUMANO");        self.assertEqual(self._sit(), sc.EM_VALIDACAO)
    def test_dois_canhotos_um_reprovado(self):    self._comp(1, "APROVADO"); self._comp(1, "REPROVADO"); self.assertEqual(self._sit(), sc.EM_VALIDACAO)
    def test_baixa_em_grupo_sem_resultado(self):  self._comp(1, None, grupo=True);                 self.assertEqual(self._sit(), sc.EM_VALIDACAO)
    def test_grupo_aprovado_libera(self):         self._comp(1, "APROVADO", por="HUMANO", grupo=True); self.assertEqual(self._sit(), sc.OK)

    def test_sem_conferencia_fora_de_grupo_nao_segura(self):
        self._comp(1, None); self._comp(1, "NAO_VERIFICADO");                                      self.assertEqual(self._sit(), sc.OK)

    def test_manual_vence_reprovado(self):        self._comp(1, "REPROVADO"); self._manual("PS-1"); self.assertEqual(self._sit(), sc.MANUAL)
    def test_fora_do_app_com_foto_no_checklist(self): self.assertEqual(self._sit(foto=True), sc.OK)
    def test_sem_foto_nenhuma(self):              self.assertEqual(self._sit(foto=False), sc.SEM_FOTO)
    def test_outro_tipo_de_foto_nao_conta(self):  self._comp(1, "REPROVADO", tipo="FACHADA");      self.assertEqual(self._sit(foto=False), sc.SEM_FOTO)

    def test_sem_tabelas_do_nucleo_nao_quebra(self):
        caminho = Path(self._dir.name) / "vazio.db"
        sqlite3.connect(caminho).close()
        ro = sqlite3.connect(f"file:{caminho.as_posix()}?mode=ro", uri=True)
        try:
            self.assertEqual((sc.situacao(ro, 99, "PS-1", True), sc.situacao(ro, 99, "PS-1", False)), (sc.OK, sc.SEM_FOTO))
            self.assertEqual(sc.aviso_revisao(ro, 1, "APROVADO"), "")
        finally:
            ro.close()
        chk = sqlite3.connect(caminho)
        try:
            self.assertEqual(chk.execute("SELECT count(*) FROM sqlite_master WHERE name = 'canhotos_manuais'").fetchone()[0], 0)
        finally:
            chk.close()

    def test_codigo_fora_do_padrao_nao_levanta(self):
        self._comp(1, "APROVADO")
        self.assertEqual(sc.situacao(self.conn, 100, "REG-7", False), sc.OK)

    def test_aviso_so_fala_com_pendencia_aberta(self):
        cid = self._comp(1, "APROVADO", por="HUMANO")
        self.assertEqual(sc.aviso_revisao(self.conn, cid, "APROVADO"), "")
        self._pendencia(service_id=100)
        self.assertEqual(sc.aviso_revisao(self.conn, cid, "APROVADO"), "O canhoto vai para o cliente por e-mail em até 5 minutos.")
        self.assertIn("Canhotos pendentes", sc.aviso_revisao(self.conn, cid, "REPROVADO"))

    def test_aviso_aprovado_com_outra_foto_ainda_em_validacao(self):
        cid = self._comp(1, "APROVADO", por="HUMANO")
        self._comp(1, "REPROVADO")
        self._pendencia(service_id=100)
        self.assertIn("outra foto", sc.aviso_revisao(self.conn, cid, "APROVADO"))

    def test_coluna_ausente_e_tolerada(self):
        self.conn.execute("DROP TABLE nucleo_comprovantes")
        self.conn.execute("CREATE TABLE nucleo_comprovantes (id INTEGER PRIMARY KEY, parada_id INTEGER, tipo TEXT)")
        self.assertEqual(self._sit(foto=False), sc.SEM_FOTO)


class TestFotoNoEspelho(unittest.TestCase):
    """Checklist da Vuupt pelo espelho do nucleo (nucleo_pedidos.qtd_checklists), so do banco."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def _pedido(self, qtd):
        self.conn.execute("CREATE TABLE IF NOT EXISTS nucleo_pedidos (id INTEGER PRIMARY KEY, "
                          "vuupt_service_id INTEGER, qtd_checklists INTEGER)")
        self.conn.execute("INSERT INTO nucleo_pedidos (vuupt_service_id, qtd_checklists) VALUES (100, ?)", (qtd,))

    def test_com_checklist(self):    self._pedido(1);    self.assertTrue(sc.foto_no_espelho(self.conn, 100))
    def test_com_zero(self):         self._pedido(0);    self.assertFalse(sc.foto_no_espelho(self.conn, 100))
    def test_com_null(self):         self._pedido(None); self.assertFalse(sc.foto_no_espelho(self.conn, 100))
    def test_sem_linha(self):        self._pedido(1);    self.assertFalse(sc.foto_no_espelho(self.conn, 999))
    def test_sem_tabela(self):       self.assertFalse(sc.foto_no_espelho(self.conn, 100))

    def test_sem_coluna(self):
        self.conn.execute("CREATE TABLE nucleo_pedidos (id INTEGER PRIMARY KEY, vuupt_service_id INTEGER)")
        self.assertFalse(sc.foto_no_espelho(self.conn, 100))


if __name__ == "__main__":
    unittest.main()

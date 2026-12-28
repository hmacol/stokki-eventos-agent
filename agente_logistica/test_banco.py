# -*- coding: utf-8 -*-
"""
Testes das tabelas do agente de logistica num banco temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_banco -v
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import banco


class _Conexao:
    """Conexao que pode esconder as colunas (outro processo criou no meio) ou falhar no ALTER."""

    def __init__(self, conn, erro=None):
        self._conn, self._erro = conn, erro

    def execute(self, sql, *args):
        if sql.startswith("PRAGMA table_info"):
            return iter([])
        if self._erro and sql.startswith("ALTER TABLE"):
            raise sqlite3.OperationalError(self._erro)
        return self._conn.execute(sql, *args)

    def __getattr__(self, nome):
        return getattr(self._conn, nome)


class TestBanco(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "t.db"

    def test_esquema_e_idempotente(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)
        banco.garantir_esquema(conn)
        nomes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertLessEqual({"agente_datas_devidas", "agente_datas_historico", "agente_situacoes",
                              "agente_situacoes_historico", "agente_desfechos", "clientes_sensiveis",
                              "clientes_sensiveis_sugestoes"}, nomes)

    def test_conexao_devolve_linhas_por_nome(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)
        self.assertIs(conn.row_factory, sqlite3.Row)

    def test_tabelas_da_etapa2_existem(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)
        nomes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertLessEqual({"agente_estado", "agente_casos", "agente_casos_diario", "agente_cobrancas",
                              "agente_mensagens"}, nomes)

    def test_banco_antigo_ganha_as_colunas_de_insucesso(self):
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        conn.execute("""CREATE TABLE agente_situacoes (
            codigo_base TEXT PRIMARY KEY, codigo_ativo TEXT, situacao TEXT NOT NULL,
            marco INTEGER, motivo TEXT, falta TEXT, falta_ate TEXT,
            data_vigente TEXT, planejado_para TEXT, sensivel INTEGER NOT NULL DEFAULT 0,
            embarcador_nome TEXT, embarcador_doc TEXT, destinatario_nome TEXT, destinatario_doc TEXT,
            regiao TEXT, status_stokki TEXT, vigia_estado TEXT,
            desde TEXT NOT NULL, atualizado_em TEXT NOT NULL)""")
        banco.garantir_esquema(conn)
        banco.garantir_esquema(conn)
        colunas = {r[1] for r in conn.execute("PRAGMA table_info(agente_situacoes)")}
        self.assertLessEqual({"insucesso_em", "insucesso_motivo"}, colunas)

    def test_coluna_criada_por_outro_processo_no_meio_nao_levanta(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)
        banco.garantir_esquema(_Conexao(conn))   # o PRAGMA diz que falta: ALTER duplicado

    def test_outro_erro_no_alter_sobe(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)
        with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
            banco.garantir_esquema(_Conexao(conn, erro="database is locked"))

    def test_dois_casos_abertos_do_mesmo_pedido_sao_recusados(self):
        conn = banco.conectar(self.db)
        self.addCleanup(conn.close)

        def abrir():
            conn.execute("INSERT INTO agente_casos (codigo_base, trilho, situacao_abertura, ultima_situacao, "
                         "aberto_em) VALUES ('PS-1', 'INTERNO', 'EM_RISCO', 'EM_RISCO', '2026-12-28 09:00:00')")

        abrir()
        with self.assertRaises(sqlite3.IntegrityError):
            abrir()
        conn.execute("UPDATE agente_casos SET fechado_em = '2026-12-28 10:00:00'")
        abrir()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM agente_casos").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()

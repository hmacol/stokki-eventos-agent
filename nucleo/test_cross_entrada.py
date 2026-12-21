# -*- coding: utf-8 -*-
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from nucleo import cross_entrada as ce


def _banco(com_fluxo=True):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE portal_entradas (id INTEGER PRIMARY KEY, status TEXT)")
    conn.execute("CREATE TABLE portal_envios (id INTEGER PRIMARY KEY, codigo_pedido TEXT, id_stokki INTEGER)")
    if com_fluxo:
        ce.garantir_colunas(conn)
    return conn


def _povoar(conn):
    conn.executemany("INSERT INTO portal_envios (id, codigo_pedido, id_stokki) VALUES (?,?,?)",
                     [(1, "#PS-1", 1), (2, "#PS-2", 2), (3, "#PS-43354", None), (4, "#PS-4", 4), (5, "#PS-5", 5)])
    conn.executemany(
        "INSERT INTO portal_entradas (id, status, fluxo, envio_id, conferido_em) VALUES (?,?,?,?,?)",
        [(1, "ABERTO", "cross", 1, "2026-12-18 10:00"),
         (2, "CANCELADO", "cross", 2, None),
         (3, "ABERTO", "cross", 3, None),
         (4, "ABERTO", "cross", 4, "2026-12-18 11:00"),
         (5, "ABERTO", None, 5, None)])
    conn.commit()


class CrossEntradaTest(unittest.TestCase):
    def test_aguardando_so_cross_nao_conferido_nao_cancelado(self):
        conn = _banco()
        _povoar(conn)
        self.assertEqual(ce.codigos_aguardando_chegada(conn), {"PS-43354"})

    def test_codigo_combinado_e_reentrega_travam(self):
        aguardando = {"PS-43354"}
        self.assertTrue(ce.esta_aguardando("#PS-43354, #PS-1", aguardando))
        self.assertTrue(ce.esta_aguardando("#PS-43354-R1", aguardando))
        self.assertFalse(ce.esta_aguardando("#PS-1", aguardando))
        self.assertFalse(ce.esta_aguardando(None, aguardando))

    def test_separar_aguardando_poe_motivo(self):
        itens = [{"code": "#PS-43354"}, {"code": "#PS-9"}]
        livres, barrados = ce.separar_aguardando(itens, {"PS-43354"}, chave="code")
        self.assertEqual(livres, [{"code": "#PS-9"}])
        self.assertEqual(len(barrados), 1)
        self.assertEqual(barrados[0]["motivo"], ce.MOTIVO_AGUARDANDO)

    def test_ids_stokki_inclui_conferidos(self):
        conn = _banco()
        _povoar(conn)
        ids = ce.ids_stokki_via_entrada(conn)
        self.assertIn(1, ids)   # conferida
        self.assertIn(4, ids)
        self.assertNotIn(5, ids)  # sem fluxo

    def test_sem_tabela_devolve_vazio(self):
        conn = sqlite3.connect(":memory:")
        self.assertEqual(ce.codigos_aguardando_chegada(conn), set())
        self.assertEqual(ce.ids_stokki_via_entrada(conn), set())

    def test_sem_coluna_devolve_vazio_sem_alterar(self):
        conn = _banco(com_fluxo=False)
        self.assertEqual(ce.codigos_aguardando_chegada(conn), set())
        self.assertEqual(ce.ids_stokki_via_entrada(conn), set())
        cols = [r[1] for r in conn.execute("PRAGMA table_info(portal_entradas)")]
        self.assertNotIn("fluxo", cols)

    def test_garantir_colunas_idempotente(self):
        conn = _banco()
        ce.garantir_colunas(conn)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(portal_entradas)")]
        for c in ("fluxo", "envio_id", "conferido_em", "volumes_contados"):
            self.assertEqual(cols.count(c), 1)


class RecebimentoCrossTest(unittest.TestCase):
    def test_recebimento_e_cross(self):
        conn = _banco(com_fluxo=False)
        conn.execute("ALTER TABLE portal_entradas ADD COLUMN wms_recebimento_id INTEGER")
        ce.garantir_colunas(conn)
        conn.executemany("INSERT INTO portal_entradas (id, status, fluxo, wms_recebimento_id) VALUES (?,?,?,?)",
                         [(1, "CHEGOU", "cross", 10), (2, "CHEGOU", None, 11), (3, "CANCELADO", "cross", 12)])
        conn.commit()
        self.assertTrue(ce.recebimento_e_cross(conn, 10))
        self.assertFalse(ce.recebimento_e_cross(conn, 11))   # armazenagem
        self.assertFalse(ce.recebimento_e_cross(conn, 12))   # entrada cancelada
        self.assertFalse(ce.recebimento_e_cross(conn, 99))   # sem entrada amarrada
        self.assertFalse(ce.recebimento_e_cross(conn, "x"))

    def test_recebimento_e_cross_sem_tabela_ou_coluna(self):
        self.assertFalse(ce.recebimento_e_cross(sqlite3.connect(":memory:"), 1))
        self.assertFalse(ce.recebimento_e_cross(_banco(com_fluxo=False), 1))


class DuasColunasTest(unittest.TestCase):
    def _cross(self, codigo, id_stokki, conferido=None):
        conn = _banco()
        conn.execute("INSERT INTO portal_envios (id, codigo_pedido, id_stokki) VALUES (1,?,?)", (codigo, id_stokki))
        conn.execute("INSERT INTO portal_entradas (id, status, fluxo, envio_id, conferido_em) "
                     "VALUES (1,'ABERTO','cross',1,?)", (conferido,))
        return conn

    def test_so_id_stokki_preenchido_aguarda_pelo_codigo_ps(self):
        conn = self._cross(None, 777)
        self.assertEqual(ce.codigos_aguardando_chegada(conn), {"PS-777"})

    def test_so_codigo_preenchido_entra_no_conjunto_de_ids(self):
        conn = self._cross("#PS-888", None, conferido="2026-12-18 10:00")
        self.assertEqual(ce.ids_stokki_via_entrada(conn), {888})
        self.assertEqual(ce.codigos_aguardando_chegada(conn), set())

    def test_linha_ruim_so_pula_a_propria_linha(self):
        conn = self._cross("lixo", None)
        conn.execute("INSERT INTO portal_envios (id, codigo_pedido, id_stokki) VALUES (2,'#PS-5','abc')")
        conn.execute("INSERT INTO portal_envios (id, codigo_pedido, id_stokki) VALUES (3,'#PS-6',6)")
        conn.executemany("INSERT INTO portal_entradas (id, status, fluxo, envio_id) VALUES (?,?,?,?)",
                         [(2, "ABERTO", "cross", 2), (3, "ABERTO", "cross", 3)])
        self.assertEqual(ce.ids_stokki_via_entrada(conn), {5, 6})
        self.assertIn("PS-6", ce.codigos_aguardando_chegada(conn))


class AvisoEsquemaTest(unittest.TestCase):
    def test_consulta_falha_com_coluna_presente_avisa(self):
        conn = _banco()
        conn.execute("DROP TABLE portal_envios")  # fluxo existe, mas o JOIN quebra
        with self.assertLogs("nucleo.cross_entrada", level="WARNING"):
            self.assertEqual(ce.codigos_aguardando_chegada(conn), set())

    def test_coluna_ausente_fica_em_silencio(self):
        conn = _banco(com_fluxo=False)
        with self.assertNoLogs("nucleo.cross_entrada", level="WARNING"):
            self.assertEqual(ce.codigos_aguardando_chegada(conn), set())


class CarregadoresTest(unittest.TestCase):
    def test_carregar_de_arquivo_e_inexistente(self):
        with tempfile.TemporaryDirectory() as d:
            caminho = Path(d) / "x.db"
            conn = sqlite3.connect(caminho)
            conn.execute("CREATE TABLE portal_entradas (id INTEGER PRIMARY KEY, status TEXT)")
            conn.execute("CREATE TABLE portal_envios (id INTEGER PRIMARY KEY, codigo_pedido TEXT, id_stokki INTEGER)")
            ce.garantir_colunas(conn)
            _povoar(conn)
            conn.close()
            self.assertEqual(ce.carregar_aguardando_chegada(caminho), {"PS-43354"})
            self.assertEqual(ce.carregar_ids_stokki_via_entrada(caminho), {1, 2, 4, 43354})
            inexistente = Path(d) / "nao_existe.db"
            with self.assertLogs("nucleo.cross_entrada", level="WARNING"):
                self.assertEqual(ce.carregar_aguardando_chegada(inexistente), set())
                self.assertEqual(ce.carregar_ids_stokki_via_entrada(inexistente), set())
            self.assertFalse(inexistente.exists())


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Espelho da Stokki respeita campos protegidos do cadastro proprio.
Rodar (de dentro de painel_agentes/): py -3.11 -m unittest test_wms_produto_protegido -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import wms  # noqa: E402


class TestProtegido(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.conn = wms.conectar(Path(self._tmp.name) / "dados.db")

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _local(self, sku="ABC", emb_id=7, estado="APROVADO", stokki_id=None, protegidos=None, **extra):
        cols = {"sku": sku, "descricao": "Produto local", "embarcador": "X", "embarcador_id": emb_id,
                "unidade": "CX", "qtd_por_caixa": 12, "peso_liquido_kg": 2.5, "origem": "XML",
                "cadastro_estado": estado, "stokki_id": stokki_id, "atualizado_em": wms.agora(),
                "campos_protegidos": json.dumps(protegidos) if protegidos is not None else None}
        cols.update(extra)
        cur = self.conn.execute(
            f"INSERT INTO wms_produtos ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            tuple(cols.values()))
        self.conn.commit()
        return cur.lastrowid

    def _linha(self, pid):
        return self.conn.execute("SELECT * FROM wms_produtos WHERE id=?", (pid,)).fetchone()

    def test_sync_nao_sobrescreve_campo_protegido(self):
        pid = self._local(stokki_id=500, estado="NA_STOKKI", protegidos=["unidade", "qtd_por_caixa"])
        wms.upsert_produto_stokki(self.conn, {"stokki_id": 500, "unidade": "UN", "qtd_por_caixa": 1})
        r = self._linha(pid)
        self.assertEqual(r["unidade"], "CX")
        self.assertEqual(r["qtd_por_caixa"], 12)

    def test_sync_preenche_campo_nao_protegido(self):
        pid = self._local(stokki_id=500, estado="NA_STOKKI", protegidos=["unidade"])
        wms.upsert_produto_stokki(self.conn, {"stokki_id": 500, "unidade": "UN", "descricao": "Nova desc"})
        r = self._linha(pid)
        self.assertEqual(r["unidade"], "CX")
        self.assertEqual(r["descricao"], "Nova desc")

    def test_perfil_nao_sobrescreve_peso_protegido(self):
        pid = self._local(stokki_id=500, estado="NA_STOKKI", protegidos=["peso_liquido_kg"])
        wms.atualizar_perfil_produto(self.conn, 500, {"peso_liquido_kg": 9.9, "unidade": "UN"})
        r = self._linha(pid)
        self.assertEqual(r["peso_liquido_kg"], 2.5)
        self.assertEqual(r["unidade"], "UN")
        self.assertIsNotNone(r["perfil_lido_em"])

    def test_sync_adota_produto_local_aprovado_sem_duplicar(self):
        pid = self._local(sku="abc", protegidos=["unidade"])
        rid = wms.upsert_produto_stokki(self.conn, {"stokki_id": 600, "sku": "ABC", "embarcador_id": 7,
                                                    "unidade": "UN"})
        self.assertEqual(rid, pid)
        n = self.conn.execute("SELECT COUNT(*) FROM wms_produtos").fetchone()[0]
        self.assertEqual(n, 1)
        r = self._linha(pid)
        self.assertEqual(r["stokki_id"], 600)
        self.assertEqual(r["unidade"], "CX")

    def _eventos(self, pid):
        return [tuple(r) for r in self.conn.execute(
            "SELECT de, para, por FROM wms_produto_cadastro_eventos WHERE produto_id=?", (pid,))]

    def test_adocao_move_aprovado_para_na_stokki_com_evento(self):
        pid = self._local(sku="ABC", estado="APROVADO")
        wms.upsert_produto_stokki(self.conn, {"stokki_id": 700, "sku": "ABC", "embarcador_id": 7})
        self.assertEqual(self._linha(pid)["cadastro_estado"], "NA_STOKKI")
        self.assertEqual(self._eventos(pid), [("APROVADO", "NA_STOKKI", "sync-stokki")])

    def test_adocao_move_pendente_e_preenchido_para_na_stokki_sem_orfao(self):
        # equipe criou o produto na Stokki a mao antes de aprovar: nao pode sobrar pendente orfao
        for estado in ("PENDENTE", "PREENCHIDO"):
            sku = "P-" + estado
            pid = self._local(sku=sku, estado=estado)
            rid = wms.upsert_produto_stokki(self.conn, {"stokki_id": 800 + len(estado), "sku": sku, "embarcador_id": 7})
            self.assertEqual(rid, pid)
            self.assertEqual(self._linha(pid)["cadastro_estado"], "NA_STOKKI")
            self.assertEqual(self._eventos(pid), [(estado, "NA_STOKKI", "sync-stokki")])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM wms_produtos").fetchone()[0], 2)

    def test_adocao_de_na_stokki_nao_duplica_evento(self):
        pid = self._local(sku="ABC", estado="NA_STOKKI")
        wms.upsert_produto_stokki(self.conn, {"stokki_id": 701, "sku": "ABC", "embarcador_id": 7})
        self.assertEqual(self._linha(pid)["cadastro_estado"], "NA_STOKKI")
        self.assertEqual(self._eventos(pid), [])

    def test_sync_nao_adota_produto_de_outro_embarcador(self):
        pid = self._local(sku="ABC", emb_id=7)
        rid = wms.upsert_produto_stokki(self.conn, {"stokki_id": 601, "sku": "ABC", "embarcador_id": 8})
        self.assertNotEqual(rid, pid)
        self.assertIsNone(self._linha(pid)["stokki_id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM wms_produtos").fetchone()[0], 2)

    def test_sync_nao_desativa_pendente_sem_stokki_id(self):
        import sincronizar_produtos_stokki as sync
        pid = self._local(sku="PEND", estado="PENDENTE")
        sumido = self._local(sku="SUMIDO", estado="NA_STOKKI", stokki_id=700)
        lista = [{"stokki_id": 602, "sku": "OUTRO", "embarcador_id": 7, "ativo": 1}]
        with mock.patch.object(sync.stokki_produtos, "listar_produtos", return_value=lista):
            sync.sincronizar_tabela(self.conn, None)
        self.assertEqual(self._linha(pid)["ativo"], 1)
        self.assertEqual(self._linha(sumido)["ativo"], 0)

    def test_conectar_sem_nucleo_avisa_e_upsert_funciona(self):
        import builtins
        real = builtins.__import__

        def falso(nome, *a, **k):
            if nome == "nucleo" or nome.startswith("nucleo."):
                raise ModuleNotFoundError("No module named 'nucleo'", name="nucleo")
            return real(nome, *a, **k)

        with mock.patch("builtins.__import__", side_effect=falso):
            with self.assertLogs("wms", level="WARNING") as cap:
                conn = wms.conectar(Path(self._tmp.name) / "outro.db")
        self.assertTrue(any("nucleo" in m for m in cap.output))
        rid = wms.upsert_produto_stokki(conn, {"stokki_id": 5, "sku": "Z", "embarcador_id": 1})
        wms.upsert_produto_stokki(conn, {"stokki_id": 5, "descricao": "nova"})
        self.assertEqual(conn.execute("SELECT descricao FROM wms_produtos WHERE id=?", (rid,)).fetchone()[0], "nova")
        conn.close()

    def test_conectar_outro_import_error_sobe(self):
        import builtins
        real = builtins.__import__

        def falso(nome, *a, **k):
            if nome == "nucleo":
                raise ModuleNotFoundError("No module named 'xyz'", name="xyz")
            return real(nome, *a, **k)

        with mock.patch("builtins.__import__", side_effect=falso):
            with self.assertRaises(ModuleNotFoundError):
                wms.conectar(Path(self._tmp.name) / "outro2.db")


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
test_grupos_embarcadores.py

Grupo do WhatsApp de cada embarcador (para o aviso de espera no cliente). Gateway sempre
injetado (nenhuma chamada de rede). SQLite temporario.
    py -3.11 -m unittest nucleo.test_grupos_embarcadores -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, grupos_embarcadores as ge  # noqa: E402

CFG = {"base_url": "http://x/api", "api_key": "k", "sessao": "s"}


def _listar(grupos):
    return lambda cfg: [{"id": i, "name": n} for i, n in grupos.items()]


class TestGruposEmbarcadores(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patch = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        self._patch.start()
        self.conn = banco.conectar()
        self.conn.execute("CREATE TABLE IF NOT EXISTS interno (sender_id INTEGER, cnpj_embarcador TEXT, "
                          "apelido TEXT, nome_remetente TEXT, email TEXT)")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._patch.stop()
        self._tmp.cleanup()

    def _emb(self, sender_id, cnpj, apelido, nome, email=""):
        self.conn.execute("INSERT INTO interno (sender_id, cnpj_embarcador, apelido, nome_remetente, email) "
                          "VALUES (?, ?, ?, ?, ?)", (sender_id, cnpj, apelido, nome, email))
        self.conn.commit()

    def test_confirmar_grava_troca_e_desfaz(self):
        ge.confirmar(self.conn, 10, "g1@g.us", "Marchef Operacao", "hugo")
        self.assertEqual(ge.grupo_do_embarcador(self.conn, 10), {"grupo_id": "g1@g.us", "grupo_nome": "Marchef Operacao"})
        ge.confirmar(self.conn, 10, "g2@g.us", "Marchef Novo", "ana")
        self.assertEqual(ge.grupo_do_embarcador(self.conn, 10)["grupo_id"], "g2@g.us")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM embarcadores_grupos_whatsapp").fetchone()[0], 1)
        row = self.conn.execute("SELECT confirmado_por, confirmado_em FROM embarcadores_grupos_whatsapp").fetchone()
        self.assertEqual(row["confirmado_por"], "ana")
        self.assertTrue(row["confirmado_em"])
        ge.confirmar(self.conn, 10, "", "", "ana")
        self.assertIsNone(ge.grupo_do_embarcador(self.conn, 10))

    def test_grupo_do_embarcador_none_para_sender_none_ou_sem_vinculo(self):
        self.assertIsNone(ge.grupo_do_embarcador(self.conn, None))
        self.assertIsNone(ge.grupo_do_embarcador(self.conn, 55))

    def test_contato_usa_apelido_e_separa_emails(self):
        self._emb(10, "11111111000100", "Marchef", "MARCHEF ALIMENTOS LTDA", "a@x.com; b@x.com")
        self._emb(11, "22222222000100", "", "FRUTA FINA LTDA", "")
        self.assertEqual(ge.contato_do_embarcador(self.conn, 10),
                         {"nome": "Marchef", "emails": ["a@x.com", "b@x.com"]})
        self.assertEqual(ge.contato_do_embarcador(self.conn, 11), {"nome": "FRUTA FINA LTDA", "emails": []})
        self.assertEqual(ge.contato_do_embarcador(self.conn, 99), {"nome": "", "emails": []})
        self.assertEqual(ge.contato_do_embarcador(self.conn, None), {"nome": "", "emails": []})

    def test_listar_sugere_pelo_nome_e_esconde_grupos_de_motorista(self):
        self._emb(10, "11111111000100", "Marchef", "MARCHEF ALIMENTOS LTDA")
        self._emb(11, "22222222000100", "", "Fruta Fina Ltda")
        grupos = {"g-m": "Marchef + Fresh Log", "g-f": "Operação Fruta Fina", "g-mot": "FRESHLOG + ANA - FIO",
                  "g-x": "Outro grupo"}
        ge.confirmar(self.conn, 11, "g-x", "Outro grupo", "hugo")
        res = ge.listar(self.conn, CFG, listar_grupos=_listar(grupos))
        self.assertIsNone(res["erro"])
        self.assertEqual({g["grupo_id"] for g in res["grupos"]}, {"g-m", "g-f", "g-x"})
        por_id = {e["sender_id"]: e for e in res["embarcadores"]}
        self.assertEqual([s["grupo_id"] for s in por_id[10]["sugestoes"]], ["g-m"])
        self.assertIsNone(por_id[10]["grupo"])
        self.assertEqual(por_id[10]["nome"], "Marchef")
        self.assertEqual(por_id[10]["cnpj"], "11111111000100")
        self.assertEqual([s["grupo_id"] for s in por_id[11]["sugestoes"]], ["g-f"])
        self.assertEqual(por_id[11]["grupo"], {"grupo_id": "g-x", "grupo_nome": "Outro grupo"})

    def test_primeira_palavra_em_comum_nao_sugere_o_grupo_do_outro(self):
        # rereview W2: "DISTRIBUIDORA ALFA" nao ganha o grupo da "Distribuidora Beta"
        self._emb(10, "1", "", "DISTRIBUIDORA ALFA")
        self._emb(11, "2", "", "Distribuidora Beta")
        self._emb(12, "3", "", "MARCHEF ALIMENTOS LTDA")                       # o nome completo nao bate
        grupos = {"g-b": "Distribuidora Beta Entregas", "g-m": "Marchef Operação", "g-a": "Grupo Distribuidora Alfa"}
        por_id = {e["sender_id"]: e for e in ge.listar(self.conn, CFG, listar_grupos=_listar(grupos))["embarcadores"]}
        self.assertEqual([s["grupo_id"] for s in por_id[10]["sugestoes"]], ["g-a"])     # so pelo nome completo
        self.assertEqual([s["grupo_id"] for s in por_id[11]["sugestoes"]], ["g-b"])     # so pelo nome completo
        self.assertEqual([s["grupo_id"] for s in por_id[12]["sugestoes"]], ["g-m"])     # primeira palavra unica

    def test_listar_com_gateway_fora_devolve_erro(self):
        self._emb(10, "11111111000100", "Marchef", "MARCHEF LTDA")
        res = ge.listar(self.conn, CFG, listar_grupos=lambda cfg: None)
        self.assertEqual(res["erro"], "Gateway do WhatsApp indisponível: não foi possível ler os grupos.")
        self.assertEqual(res["grupos"], [])
        self.assertEqual(res["embarcadores"], [])


if __name__ == "__main__":
    unittest.main()

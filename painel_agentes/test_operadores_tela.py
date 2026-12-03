# -*- coding: utf-8 -*-
"""
Tela /operadores (cadastrar, desativar e reativar operadores do galpao) e a entrada sem PIN.

    py -3.11 -m unittest test_operadores_tela   (de dentro de painel_agentes/)
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import acesso_telas  # noqa: E402
import wms  # noqa: E402
from test_fila_etiquetas_tela import CFG, ORIGEM, painel_agentes  # noqa: E402


class Operadores(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        for alvo, nome, valor in ((wms, "DB_PATH", Path(self._tmp.name) / "dados.db"),
                                  (acesso_telas, "DB_PATH", Path(self._tmp.name) / "a.db")):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(painel_agentes, "_carregar_config", return_value=CFG)
        p.start()
        self.addCleanup(p.stop)
        painel_agentes.app.config["TESTING"] = True
        self.c = painel_agentes.app.test_client()

    def logar(self, nivel):
        with self.c.session_transaction() as s:
            s["nivel_acesso"] = nivel
            s["usuario"] = "teste"

    def test_galpao_nao_ve_a_tela_nem_cadastra(self):
        self.logar("galpao")
        self.assertIn(self.c.get("/operadores").status_code, (302, 403))
        self.assertEqual(self.c.get("/api/operadores").status_code, 403)
        self.assertEqual(self.c.post("/api/operadores", json={"nome": "X"}, headers=ORIGEM).status_code, 403)

    def test_operador_abre_a_tela(self):
        self.logar("operador")
        r = self.c.get("/operadores")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Operadores do galpão", r.get_data(as_text=True))

    def test_cadastra_desativa_reativa_e_galpao_entra_sem_pin(self):
        self.logar("operador")
        r = self.c.post("/api/operadores", json={"nome": "Ana Souza"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        op_id = r.get_json()["operador"]["id"]
        self.assertEqual([o["nome"] for o in self.c.get("/api/operadores").get_json()["operadores"]], ["Ana Souza"])

        self.logar("galpao")   # tela do galpao: toca no nome, sem PIN
        r = self.c.post("/api/wms/operador/entrar", json={"operador_id": op_id}, headers=ORIGEM)
        self.assertEqual((r.status_code, r.get_json()["operador"]["nome"]), (200, "Ana Souza"))

        self.logar("operador")
        self.c.post(f"/api/operadores/{op_id}/ativo", json={"ativo": False}, headers=ORIGEM)
        lista = self.c.get("/api/operadores").get_json()["operadores"]
        self.assertEqual([o["ativo"] for o in lista], [0])
        self.logar("galpao")
        r = self.c.post("/api/wms/operador/entrar", json={"operador_id": op_id}, headers=ORIGEM)
        self.assertEqual(r.status_code, 401)   # desativado nao entra

        self.logar("operador")
        r = self.c.post("/api/operadores", json={"nome": "ana souza"}, headers=ORIGEM)
        self.assertTrue(r.get_json()["reativado"])
        self.assertEqual(self.c.get("/api/operadores").get_json()["operadores"][0]["ativo"], 1)

    def test_nome_vazio_da_erro_claro(self):
        self.logar("operador")
        r = self.c.post("/api/operadores", json={"nome": "  "}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.assertIn("obrigatório", r.get_json()["erro"])

    def test_edita_o_nome_sem_mudar_o_id(self):
        self.logar("operador")
        ana = self.c.post("/api/operadores", json={"nome": "Ana"}, headers=ORIGEM).get_json()["operador"]["id"]
        bia = self.c.post("/api/operadores", json={"nome": "Bia"}, headers=ORIGEM).get_json()["operador"]["id"]
        r = self.c.post(f"/api/operadores/{ana}/nome", json={"nome": "  Ana   Souza "}, headers=ORIGEM)
        self.assertEqual((r.status_code, r.get_json()["operador"]), (200, {"id": ana, "nome": "Ana Souza"}))
        nomes = {o["id"]: o["nome"] for o in self.c.get("/api/operadores").get_json()["operadores"]}
        self.assertEqual(nomes, {ana: "Ana Souza", bia: "Bia"})
        # igual ao de outro operador (sem diferenciar maiuscula) e vazio sao recusados
        r = self.c.post(f"/api/operadores/{ana}/nome", json={"nome": "bia"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Já existe", r.get_json()["erro"])
        self.assertEqual(self.c.post(f"/api/operadores/{ana}/nome", json={"nome": " "}, headers=ORIGEM).status_code, 400)
        self.assertEqual(self.c.post("/api/operadores/9999/nome", json={"nome": "X"}, headers=ORIGEM).status_code, 400)
        # so mudar a caixa do proprio nome e permitido
        self.assertEqual(self.c.post(f"/api/operadores/{bia}/nome", json={"nome": "BIA"}, headers=ORIGEM).status_code, 200)

    def test_tela_codifica_aspas_nos_atributos(self):
        """Nome vem do banco e entra em value=/data-nome=: o esc() da tela precisa codificar aspas."""
        self.logar("operador")
        html = self.c.get("/operadores").get_data(as_text=True)
        self.assertIn('.replace(/"/g, "&quot;")', html)
        self.assertIn(".replace(/'/g, \"&#39;\")", html)

    def test_galpao_nao_edita_nome(self):
        self.logar("galpao")
        self.assertEqual(self.c.post("/api/operadores/1/nome", json={"nome": "X"}, headers=ORIGEM).status_code, 403)


if __name__ == "__main__":
    unittest.main()

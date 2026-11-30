# -*- coding: utf-8 -*-
"""
Tela /liberacoes do painel (liga e desliga as chaves do catalogo de chaves_sistema, so nivel total).

    py -3.11 -m unittest test_liberacoes_tela   (de dentro de painel_agentes/)
"""
import builtins
import importlib.util
import io
import os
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

_CONFIG_FALSO = "painel_agentes:\n  usuario: u\n  senha: s\n  secret_key: chave-de-teste\n"
_open_real = builtins.open


def _open_sem_config(arq, *a, **kw):
    # O worktree nao tem config.yaml (segredo): o painel so precisa dele pra subir.
    if Path(str(arq)).name == "config.yaml" and not Path(str(arq)).exists():
        return io.StringIO(_CONFIG_FALSO)
    return _open_real(arq, *a, **kw)


_spec = importlib.util.spec_from_file_location("painel_agentes_app", _AQUI / "painel_agentes.py")
painel_agentes = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = painel_agentes
with mock.patch.object(builtins, "open", _open_sem_config):
    _spec.loader.exec_module(painel_agentes)

import chaves_sistema as cs  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
C = "api_motorista.checklist_carregamento.ativo"      # confirma_ligar
P = "api_motorista.ponte_vuupt.ativo"                 # confirma_desligar
D = "documentacao_rota.ativo"                         # sem confirmacao

# O config de teste liga a ponte (pra desligar ser uma mudanca) e traz destino e piloto que a tela nao pode mostrar.
CONFIG = {"painel_agentes": {"usuario": "u", "senha": "s"},
          "api_motorista": {"ponte_vuupt": {"ativo": True, "forcar_destino": "segredo@x.com",
                                            "piloto_cnpjs": ["11222333000144"]}}}


class TestLiberacoes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        for p in (mock.patch.object(cs, "DB_PATH", self.db),
                  mock.patch.object(painel_agentes, "_carregar_config", return_value=CONFIG),
                  mock.patch.dict(os.environ)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("CHAVES_SISTEMA_IGNORAR_TELA", None)
        cs.limpar_cache()
        self.addCleanup(cs.limpar_cache)
        self.conn = cs.conectar(self.db)
        self.addCleanup(self.conn.close)
        painel_agentes.app.config["TESTING"] = True
        self.client = painel_agentes.app.test_client()
        self.como("total")

    def como(self, nivel):
        with self.client.session_transaction() as sess:
            sess["nivel_acesso"] = nivel
            sess["usuario"] = "hugo"
        return self.client

    def post(self, url, corpo):
        return self.client.post(url, json=corpo, headers=ORIGEM)

    def test_tela_so_para_nivel_total(self):
        for nivel in ("operador", "leitura", "logistica", "atendimento"):
            self.assertIn(self.como(nivel).get("/liberacoes").status_code, (302, 403), nivel)
            r = self.client.post("/api/liberacoes/definir", json={"caminho": D, "ligado": False}, headers=ORIGEM)
            self.assertIn(r.status_code, (302, 403), nivel)
            r = self.client.post("/api/liberacoes/seguir-config", json={"caminho": D}, headers=ORIGEM)
            self.assertIn(r.status_code, (302, 403), nivel)
        self.assertEqual(cs.historico(self.conn), [])
        self.assertEqual(self.como("total").get("/liberacoes").status_code, 200)

    def test_tela_lista_todos_os_grupos_e_as_32_chaves(self):
        html = self.client.get("/liberacoes").get_data(as_text=True)
        self.assertEqual(len(cs.CATALOGO), 32)
        for g in cs.GRUPOS:
            self.assertIn(g.replace("&", "&amp;"), html)
        for item in cs.CATALOGO.values():
            self.assertIn(item["rotulo"].replace("&", "&amp;"), html)
        self.assertIn("De onde o sistema lê", html)

    def test_ligar_com_efeito_externo_pede_confirmacao(self):
        r = self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()["confirmar"])
        self.assertEqual(r.get_json()["caminho"], C)
        self.assertEqual(r.get_json()["efeito"], cs.CATALOGO[C]["efeito_externo"])
        self.assertFalse(cs.ligado({}, C))
        r = self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True, "confirmado": True})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(cs.ligado({}, C))

    def test_desligar_ponte_pede_confirmacao_e_desligar_comum_nao(self):
        self.assertEqual(self.post("/api/liberacoes/definir", {"caminho": P, "ligado": False}).status_code, 409)
        self.assertTrue(cs.ligado(CONFIG, P))
        self.assertEqual(self.post("/api/liberacoes/definir", {"caminho": D, "ligado": False}).status_code, 200)
        self.assertFalse(cs.ligado({}, D))

    def test_repetir_o_estado_atual_nao_pede_confirmacao_nem_duplica_historico(self):
        self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True, "confirmado": True})
        r = self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(cs.historico(self.conn)), 1)

    def test_entrada_invalida_da_400(self):
        for corpo in ({"caminho": "nao.existe", "ligado": True}, {"caminho": C, "ligado": "sim"}, {"caminho": C}, []):
            self.assertEqual(self.post("/api/liberacoes/definir", corpo).status_code, 400, corpo)
        self.assertEqual(self.post("/api/liberacoes/seguir-config", {"caminho": "nao.existe"}).status_code, 400)
        self.assertEqual(self.post("/api/liberacoes/seguir-config", []).status_code, 400)
        self.assertEqual(cs.historico(self.conn), [])

    def test_seguir_config_volta_ao_valor_do_config(self):
        self.post("/api/liberacoes/definir", {"caminho": D, "ligado": False})
        self.assertFalse(cs.ligado({}, D))
        self.assertEqual(self.post("/api/liberacoes/seguir-config", {"caminho": D}).status_code, 200)
        self.assertTrue(cs.ligado({}, D))

    def test_historico_guarda_o_usuario_logado(self):
        self.post("/api/liberacoes/definir", {"caminho": D, "ligado": False})
        self.assertEqual(cs.historico(self.conn)[0]["por"], "hugo")

    def test_post_de_outra_origem_e_recusado(self):
        r = self.client.post("/api/liberacoes/definir", json={"caminho": D, "ligado": False},
                             headers={"Origin": "https://outro.site"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/liberacoes/seguir-config", json={"caminho": D})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(cs.ligado({}, D))

    def test_tela_nao_mostra_valor_de_destino_nem_lista_de_piloto(self):
        html = self.client.get("/liberacoes").get_data(as_text=True)
        self.assertNotIn("segredo@x.com", html)
        self.assertNotIn("11222333000144", html)
        self.assertIn("Tem lista de piloto", html)
        self.assertIn("Destino preso em teste", html)

    def test_tela_mostra_origem_historico_e_atalho(self):
        self.post("/api/liberacoes/definir", {"caminho": D, "ligado": False})
        html = self.client.get("/liberacoes").get_data(as_text=True)
        self.assertIn("Definido na tela por hugo", html)
        self.assertNotIn("O config diz o contrário", html)
        self.post("/api/liberacoes/definir", {"caminho": P, "ligado": False, "confirmado": True})
        html = self.client.get("/liberacoes").get_data(as_text=True)
        self.assertIn("O config diz o contrário", html)
        self.assertIn("Voltar a seguir o config", html)
        self.assertIn('href="/notificacoes"', html)
        self.assertIn(cs.CATALOGO[D]["rotulo"], html)


if __name__ == "__main__":
    unittest.main()

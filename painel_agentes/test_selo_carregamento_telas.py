# -*- coding: utf-8 -*-
"""
Selo do carregamento bipado nos cards da Torre e do Planejamento (tarefa 8 da bipagem).
A regra do selo e testada em test_expedicao_carregamento.py (TestSelos); aqui so a anotacao
dos cards (chave, conexao propria, falha nunca derruba a tela) e a marcacao nos templates.

    py -3.11 -m unittest test_selo_carregamento_telas -v     (de dentro de painel_agentes/)
"""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import wms  # noqa: E402
import expedicao_carregamento as ec  # noqa: E402
import planejamento_rotas  # noqa: E402
import torre_controle  # noqa: E402
from test_expedicao_carregamento import Base  # noqa: E402

LIGADA = {"expedicao": {"carregamento_bipado": {"ativo": True}}}
DESLIGADA = {"expedicao": {"carregamento_bipado": {"ativo": False}}}
SELO_ESPERADO = {"estado": "SEM_CONFERENCIA", "texto": "Sem conferência", "cor": "cinza", "detalhes": []}


class _Telas(Base):
    def setUp(self):
        super().setUp()
        self.conn.execute("UPDATE nucleo_rotas SET vuupt_route_id = 501 WHERE id = ?", (self.rota,))
        self.parada(1, "PS-1")
        p = mock.patch.object(wms, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)

    def torre(self, config=None):
        rotas = [{"id": 501}, {"id": 777}]
        torre_controle._anotar_carregamento_torre(rotas, config)
        return rotas

    def plan(self, config=None):
        rascunhos = [{"id": 1, "status": "ENVIADO", "vuupt_route_id": 501},
                     {"id": 2, "status": "ENVIADO", "vuupt_route_id": 777},
                     {"id": 3, "status": "RASCUNHO", "vuupt_route_id": 501}]
        planejamento_rotas._carregamento_das_rotas_enviadas(rascunhos, config)
        return rascunhos


class TestAnotarTorre(_Telas):
    def test_ligada_rota_com_linha_recebe_selo_e_a_outra_none(self):
        rotas = self.torre(LIGADA)
        self.assertEqual(rotas[0]["carregamento"], SELO_ESPERADO)
        self.assertIsNone(rotas[1]["carregamento"])

    def test_desligada_nao_abre_conexao(self):
        with mock.patch.object(ec, "conectar", side_effect=AssertionError("abriu conexao")) as c:
            rotas = self.torre(DESLIGADA)
        self.assertEqual((c.call_count, [r["carregamento"] for r in rotas]), (0, [None, None]))

    def test_le_a_config_da_tela_quando_nao_recebe(self):
        with mock.patch.object(torre_controle, "_carregar_config", return_value=LIGADA):
            self.assertEqual(self.torre()[0]["carregamento"], SELO_ESPERADO)

    def test_excecao_vira_none_e_log(self):
        with mock.patch.object(ec, "selos_por_vuupt_route_id", side_effect=RuntimeError("banco ocupado")):
            with self.assertLogs(torre_controle.logger, "WARNING"):
                rotas = self.torre(LIGADA)
        self.assertEqual([r["carregamento"] for r in rotas], [None, None])

    def test_conexao_propria_fechada(self):
        abertas = []
        original = ec.conectar
        def espia(*a, **k):
            c = original(*a, **k); abertas.append(c); return c
        with mock.patch.object(ec, "conectar", side_effect=espia):
            self.torre(LIGADA)
        self.assertEqual(len(abertas), 1)
        with self.assertRaises(Exception):
            abertas[0].execute("SELECT 1")          # fechada
        self.conn.execute("SELECT 1")               # a do chamador segue de pe


class TestAnotarPlanejamento(_Telas):
    def test_ligada_so_enviado_com_linha_recebe_selo(self):
        r = self.plan(LIGADA)
        self.assertEqual(r[0]["carregamento"], SELO_ESPERADO)
        self.assertIsNone(r[1]["carregamento"])
        self.assertIsNone(r[2]["carregamento"])      # rascunho nao enviado

    def test_desligada_nao_abre_conexao(self):
        with mock.patch.object(ec, "conectar", side_effect=AssertionError("abriu conexao")) as c:
            r = self.plan(DESLIGADA)
        self.assertEqual((c.call_count, [x["carregamento"] for x in r]), (0, [None, None, None]))

    def test_excecao_vira_none_e_log(self):
        with mock.patch.object(ec, "conectar", side_effect=RuntimeError("tabela ausente")):
            with self.assertLogs(planejamento_rotas.logger, "WARNING"):
                r = self.plan(LIGADA)
        self.assertEqual([x["carregamento"] for x in r], [None, None, None])


class TestTemplates(unittest.TestCase):
    def _fonte(self, nome):
        return (_AQUI / "templates" / nome).read_text(encoding="utf-8")

    def test_marcacao_do_selo(self):
        for nome, var in (("planejamento_rotas.html", "rascunho.carregamento"), ("torre_controle.html", "c")):
            fonte = self._fonte(nome)
            self.assertIn(f"{var}.texto", fonte, nome)
            self.assertIn("selo-carregamento", fonte, nome)
            self.assertIn(f"{var}.detalhes", fonte, nome)

    def test_valores_passam_pelo_escape(self):
        self.assertIn("escaparHtml(rascunho.carregamento.texto)", self._fonte("planejamento_rotas.html"))
        self.assertIn("esc(c.texto)", self._fonte("torre_controle.html"))


if __name__ == "__main__":
    unittest.main()

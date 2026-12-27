# -*- coding: utf-8 -*-
"""
Menu lateral em trilho + blocos (15/12) e telas fixadas por login (menu_fixadas.py).

    py -3.11 -m unittest test_menu_fixadas   (de dentro de painel_agentes/)
"""
import builtins
import importlib.util
import io
import re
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

import acesso_telas  # noqa: E402
import menu_fixadas  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
CONFIG = {"painel_agentes": {"usuario": "u", "senha": "s"}}

# A organizacao que o Hugo escolheu (modelo 1, 15/12): operacao por area e o apoio separado.
ORGANIZACAO = {
    "Entregas": ["torre", "vigia_pedidos", "entregas_na_data", "pedidos_parados", "canhotos", "canhotos_pendentes",
                 "ciencias_dedicado"],
    "Rotas": ["planejamento", "aprovacoes_oferta", "mapa_rotas", "acompanhamento", "laboratorio_rotas"],
    "Galpão": ["wms", "wms_estoque", "ondas", "expedicao", "expedicao_coletas", "fila_etiquetas", "retornos_tela"],
    "Clientes": ["atendimento", "solicitacoes_portal", "assistente_casos"],
    "Financeiro": ["pedagios", "pagamentos", "relatorio_esporadicos", "compras_tela"],
    "Consultas": ["pedidos_tabela", "consulta", "expedicao_consulta", "fluxo_tela", "historico_tratativas",
                  "adesao_portal", "galpao_3d"],
    "Cadastros": ["motoristas", "veiculos", "transportadoras", "embarcadores_portal", "cadastro_clientes", "clientes_agenda",
                  "cadastro_produtos_tela", "operadores", "acessos"],
    "Sistema": ["liberacoes", "notificacoes", "index", "historico"],
}
SOLTOS = ["inicio", "demandas", "aula_equipe"]


class _ComBanco(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        for p in (mock.patch.object(menu_fixadas, "DB_PATH", self.db),
                  mock.patch.object(acesso_telas, "DB_PATH", self.db),
                  mock.patch.object(painel_agentes, "_carregar_config", return_value=CONFIG)):
            p.start()
            self.addCleanup(p.stop)
        painel_agentes.app.config["TESTING"] = True


class Banco(_ComBanco):
    def setUp(self):
        super().setUp()
        self.conn = menu_fixadas.conectar()
        self.addCleanup(self.conn.close)

    def test_sem_nada_fixado_a_lista_vem_vazia(self):
        self.assertEqual(menu_fixadas.listar(self.conn, "hugo"), [])

    def test_fixadas_saem_na_ordem_em_que_foram_fixadas(self):
        for rota in ("torre", "motoristas", "wms"):
            menu_fixadas.definir(self.conn, "hugo", rota, True)
        self.assertEqual(menu_fixadas.listar(self.conn, "hugo"), ["torre", "motoristas", "wms"])

    def test_fixar_de_novo_nao_duplica_nem_muda_a_ordem(self):
        menu_fixadas.definir(self.conn, "hugo", "torre", True)
        menu_fixadas.definir(self.conn, "hugo", "wms", True)
        menu_fixadas.definir(self.conn, "hugo", "torre", True)
        self.assertEqual(menu_fixadas.listar(self.conn, "hugo"), ["torre", "wms"])

    def test_desafixar_tira_so_aquela_tela(self):
        menu_fixadas.definir(self.conn, "hugo", "torre", True)
        menu_fixadas.definir(self.conn, "hugo", "wms", True)
        menu_fixadas.definir(self.conn, "hugo", "torre", False)
        menu_fixadas.definir(self.conn, "hugo", "consulta", False)   # nao estava fixada: nao e erro
        self.assertEqual(menu_fixadas.listar(self.conn, "hugo"), ["wms"])

    def test_cada_login_tem_as_suas(self):
        menu_fixadas.definir(self.conn, "hugo", "torre", True)
        menu_fixadas.definir(self.conn, "quecia", "wms", True)
        self.assertEqual(menu_fixadas.listar(self.conn, "hugo"), ["torre"])
        self.assertEqual(menu_fixadas.listar(self.conn, "quecia"), ["wms"])


class Rota(_ComBanco):
    def setUp(self):
        super().setUp()
        self.client = painel_agentes.app.test_client()

    def como(self, nivel, usuario="hugo"):
        with self.client.session_transaction() as sess:
            sess["nivel_acesso"] = nivel
            sess["usuario"] = usuario
        return self.client

    def test_fixa_e_desafixa_para_quem_esta_logado(self):
        r = self.como("leitura").post("/api/menu/fixar", json={"rota": "torre", "fixar": True}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "fixadas": ["torre"]})
        r = self.client.post("/api/menu/fixar", json={"rota": "consulta", "fixar": True}, headers=ORIGEM)
        self.assertEqual(r.get_json()["fixadas"], ["torre", "consulta"])
        r = self.client.post("/api/menu/fixar", json={"rota": "torre", "fixar": False}, headers=ORIGEM)
        self.assertEqual(r.get_json()["fixadas"], ["consulta"])
        # outro login nao enxerga as fixadas deste
        r = self.como("leitura", "ana").post("/api/menu/fixar", json={"rota": "wms_estoque", "fixar": True}, headers=ORIGEM)
        self.assertEqual(r.get_json()["fixadas"], ["wms_estoque"])

    def test_recusa_com_o_motivo(self):
        self.como("total")
        r = self.client.post("/api/menu/fixar", json={"rota": "tela_que_nao_existe", "fixar": True}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Tela desconhecida", r.get_json()["erro"])
        r = self.client.post("/api/menu/fixar", json={"rota": "torre", "fixar": "sim"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.assertIn("fixar", r.get_json()["erro"])

    def test_pedido_de_outro_site_nao_passa(self):
        r = self.como("total").post("/api/menu/fixar", json={"rota": "torre", "fixar": True},
                                    headers={"Origin": "http://outro-site.example"})
        self.assertEqual(r.status_code, 403)

    def test_sem_login_nao_grava(self):
        r = self.client.post("/api/menu/fixar", json={"rota": "torre", "fixar": True}, headers=ORIGEM)
        self.assertEqual(r.status_code, 401)
        conn = menu_fixadas.conectar()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM painel_menu_fixadas").fetchone()[0], 0)
        finally:
            conn.close()

    def test_acesso_personalizado_tambem_fixa(self):
        self.assertTrue(acesso_telas.caminho_liberado("/api/menu/fixar", ["torre"]))


class Menu(_ComBanco):
    """Desenha so o menu (_menu_lateral_nav.html) e le a marcacao."""

    def html(self, nivel="total", caminho="/torre", telas=None, usuario="hugo"):
        with painel_agentes.app.test_request_context(caminho):
            painel_agentes.session["nivel_acesso"] = nivel
            painel_agentes.session["usuario"] = usuario
            painel_agentes.g.telas_liberadas = telas
            return painel_agentes.render_template("_menu_lateral_nav.html")

    @staticmethod
    def areas(html):
        """{area: [rotas dos blocos, na ordem]} do painel de blocos."""
        return {nome: re.findall(r'<div class="mn-bloco" data-rota="([^"]+)"', corpo)
                for nome, corpo in re.findall(r'<section class="mn-secao" data-area="([^"]+)"(.*?)</section>', html, re.S)}

    @staticmethod
    def trilho(html):
        """Entradas do trilho, na ordem: ('tela', rota) ou ('area', nome)."""
        corpo = html[html.index('class="mn-lista"'):html.index('class="mn-pe"')]
        return [("tela", a) if a else ("area", b)
                for a, b in re.findall(r'<a class="mn-item[^"]*"[^>]*data-rota="([^"]+)"|<button type="button" class="mn-item mn-area"[^>]*data-area="([^"]+)"', corpo)]

    def fixar(self, usuario, *rotas):
        conn = menu_fixadas.conectar()
        try:
            for rota in rotas:
                menu_fixadas.definir(conn, usuario, rota, True)
        finally:
            conn.close()

    def test_total_ve_a_organizacao_escolhida(self):
        html = self.html("total")
        areas = self.areas(html)
        self.assertEqual(areas.pop("fixadas"), [])
        self.assertEqual(areas, ORGANIZACAO)
        self.assertEqual(self.trilho(html), [
            ("tela", "inicio"), ("tela", "demandas"), ("area", "fixadas"),
            ("area", "Entregas"), ("area", "Rotas"), ("area", "Galpão"), ("area", "Clientes"), ("area", "Financeiro"),
            ("area", "Consultas"), ("area", "Cadastros"), ("area", "Sistema"),
            ("tela", "aula_equipe")])

    def test_cada_tela_do_menu_e_uma_pagina_e_aparece_uma_vez(self):
        rotas = SOLTOS + [r for ls in ORGANIZACAO.values() for r in ls]
        self.assertEqual(len(rotas), len(set(rotas)))
        self.assertEqual(len(rotas), 49)
        with painel_agentes.app.test_request_context():
            for rota in rotas:
                painel_agentes.url_for(rota)

    def test_grupo_do_acesso_personalizado_acompanha_a_area_do_menu(self):
        area_da_rota = {r: nome for nome, ls in ORGANIZACAO.items() for r in ls}
        fora = {chave: (grupo, area_da_rota[chave]) for chave, _, grupo, _ in acesso_telas.TELAS
                if chave in area_da_rota and grupo != area_da_rota[chave]}
        self.assertEqual(fora, {})

    def test_area_da_tela_aberta_nasce_escolhida(self):
        html = self.html("total", "/motoristas")
        self.assertIn('data-area-atual="Cadastros"', html)
        self.assertRegex(html, r'<section class="mn-secao" data-area="Cadastros" data-secao="Apoio">')
        self.assertRegex(html, r'<section class="mn-secao" data-area="Entregas" data-secao="Operação" hidden>')
        self.assertRegex(html, r'<a href="/motoristas" class="mn-tela mn-ativa"[^>]*aria-current="page"')

    def test_tela_solta_aberta_fica_marcada_no_trilho(self):
        html = self.html("total", "/demandas")
        self.assertRegex(html, r'<a class="mn-item mn-atual"[^>]*data-rota="demandas"[^>]*aria-current="page"')
        self.assertIn('data-area-atual=""', html)

    def test_fixada_aparece_na_area_fixadas_com_a_estrela_marcada(self):
        self.fixar("hugo", "motoristas", "torre")
        self.fixar("ana", "wms")
        html = self.html("total")
        self.assertEqual(self.areas(html)["fixadas"], ["motoristas", "torre"])
        marcadas = set(re.findall(r'class="mn-fixar" data-rota="([^"]+)" aria-pressed="true"', html))
        self.assertEqual(marcadas, {"motoristas", "torre"})
        self.assertNotIn('data-rota="wms" aria-pressed="true"', html)

    def test_fixada_que_o_login_nao_enxerga_nao_aparece(self):
        self.fixar("hugo", "liberacoes", "torre")     # liberacoes e so do total
        html = self.html("leitura")
        self.assertEqual(self.areas(html)["fixadas"], ["torre"])
        self.assertNotIn('href="/liberacoes"', html)

    def test_tela_aberta_que_esta_fixada_avisa_o_menu(self):
        self.fixar("hugo", "torre")
        self.assertIn('data-tela-fixada="1"', self.html("total", "/torre"))
        self.assertIn('data-tela-fixada=""', self.html("total", "/vigia"))

    def test_area_com_uma_tela_so_sai_solta_no_trilho(self):
        # o nivel expedicao so enxerga Pedidos Parados em Entregas
        html = self.html("expedicao", "/expedicao")
        areas = self.areas(html)
        areas.pop("fixadas")
        self.assertEqual(areas, {"Galpão": ["expedicao", "expedicao_coletas", "fila_etiquetas", "retornos_tela"],
                                 "Consultas": ["expedicao_consulta", "fluxo_tela"]})
        self.assertEqual(self.trilho(html), [("tela", "demandas"), ("area", "fixadas"), ("tela", "pedidos_parados"),
                                             ("area", "Galpão"), ("area", "Consultas"), ("tela", "aula_equipe")])

    def test_acesso_personalizado_vale_no_lugar_do_nivel(self):
        html = self.html("leitura", "/torre", telas=["torre", "vigia_pedidos", "liberacoes"])
        areas = self.areas(html)
        self.assertEqual(areas["Entregas"], ["torre", "vigia_pedidos"])
        self.assertNotIn("Rotas", areas)
        # liberacoes ficou sozinha em Sistema: sai solta; Aula todo login ve
        self.assertEqual(self.trilho(html), [("area", "fixadas"), ("area", "Entregas"),
                                             ("tela", "liberacoes"), ("tela", "aula_equipe")])

    def test_login_sem_area_fica_so_com_o_trilho(self):
        html = self.html("leitura", "/torre", telas=["torre"])
        self.assertNotIn('class="mn-painel"', html)
        self.assertEqual(self.trilho(html), [("tela", "torre"), ("tela", "aula_equipe")])
        self.assertNotIn('class="mn-fixar"', html)

    def test_badge_fica_no_bloco_e_a_area_do_trilho_guarda_a_soma(self):
        html = self.html("total")
        self.assertRegex(html, r'(?s)<a href="/torre"[^>]*>(?:(?!</a>).)*<span class="mn-badge" data-contador="torre" hidden>')
        self.assertRegex(html, r'(?s)data-area="Entregas"[^>]*>(?:(?!</button>).)*<span class="mn-badge mn-soma" hidden>')
        # o aviso sonoro das demandas procura este seletor
        self.assertRegex(html, r'(?s)data-rota="demandas"[^>]*>(?:(?!</a>).)*<span class="mn-badge" data-contador="demandas" hidden>')


if __name__ == "__main__":
    unittest.main()

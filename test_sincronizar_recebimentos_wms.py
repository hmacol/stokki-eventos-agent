# -*- coding: utf-8 -*-
"""
test_sincronizar_recebimentos_wms.py

Testes da rotina que le os recebimentos do embarcador piloto na Stokki e
cria a entrada esperada no WMS (sincronizar_recebimentos_wms.py). Sessao
Stokki e sempre uma duble (SessaoFalsa) -- nenhum teste aqui toca a rede
nem a Stokki de verdade (login concorrente derruba a sessao da VPS e do
outro projeto, agente-importacao-stokki).

Rodar (da raiz):
    py -3.11 -m unittest test_sincronizar_recebimentos_wms -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "painel_agentes"))

import wms  # noqa: E402
import wms_pedidos  # noqa: E402
import sincronizar_recebimentos_wms as mod  # noqa: E402

PILOTO_ID = "48"
PILOTO_NOME = "MARIA DOLORES"

# HTML minimo com as duas tabelas do detalhe: a de lote (Produto | Lote |
# Entrada | Fabricacao | Validade | Quantidade), que o parser IGNORA de
# proposito (decisao do Hugo, 23/09/2026: sem pre-preenchimento vindo da
# Stokki), e a de itens (NR | ID | SKU | Nome | ... | Quantidade total
# recebida | Obs), a unica que extrair_itens_do_recebimento le. As duas
# tabelas de cabecalho (ID do Pedido/Ref. do Pedido/... e Situacao/NF-e/...)
# vem da fixture da Tarefa 1 (stokki/fixtures/recebimento_detalhe_cabecalho.html),
# chave 35260912345678000195550010000412211000000017 e Ref. do Pedido 41221.
_HTML_ITENS = """
<table>
  <tr><th>ID do Pedido:</th><td>#PE-2497</td></tr>
  <tr><th>Ref. do Pedido:</th><td>41221</td></tr>
  <tr><th>Tipo:</th><td><span>Entrada</span></td></tr>
  <tr><th>Movimento:</th><td><span>Remessa</span></td></tr>
  <tr><th>Cliente:</th><td>EMBARCADOR TESTE LTDA (#stkkc-48)</td></tr>
  <tr><th>unidade:</th><td>Freshlog - São Paulo, SP</td></tr>
</table>
<table>
  <tr><th>Situação:</th><td><span><i></i>Recebido</span></td></tr>
  <tr><th>Chegada Prevista:</th><td>24/09/2026</td></tr>
  <tr><th>Tipo de Acondicionamento:</th><td> Carga Solta (Caixas)</td></tr>
  <tr><th> Número de paletes: <i title="Número estimado de paletes."></i> </th><td> Não informado </td></tr>
  <tr><th> Número de caixas: <i title="Número estimado de caixas."></i> </th><td> Não informado </td></tr>
  <tr><th>Tipo de Transporte:</th><td>Fracionado (LTL)</td></tr>
  <tr><th>NF-e:</th><td> <a href="http://www.nfe.fazenda.gov.br/portal/consultaRecaptcha.aspx?tipoConsulta=completa&amp;nfe=35260912345678000195550010000412211000000017" target="_blank"> 35260912345678000195550010000412211000000017 </a> </td></tr>
  <tr><th>CT-e:</th><td> Não informado </td></tr>
</table>
<table class="table">
  <thead>
    <tr><th>Produto</th><th>Lote</th><th>Entrada</th><th>Fabricação</th><th>Validade</th><th>Quantidade</th></tr>
  </thead>
  <tbody>
    <tr>
      <td>SKU1 - PRODUTO 1</td>
      <td>L-A</td>
      <td>18/09/2026</td>
      <td></td>
      <td>2026-10-15</td>
      <td>4</td>
    </tr>
  </tbody>
</table>
<table class="table">
  <thead>
    <tr>
      <th>NR.</th><th>ID</th><th>SKU</th><th>Nome</th><th>Localização</th>
      <th>Quantidade</th><th>unidade</th><th>Valor Unitário</th>
      <th>Quantidade total recebida</th><th>Obs</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>1</td><td>#ITM-948</td><td>SKU1</td><td>PRODUTO 1</td>
      <td>Recebimento</td><td>4</td><td>UN</td><td>R$ 10,00</td>
      <td>4</td><td></td>
    </tr>
  </tbody>
</table>
"""

# HTML minimo do caso PE-2440 (achado da revisao, 22/09/2026): sem a
# tabela de lote na pagina, so a tabela de itens -- mesmo assim registrado
# normalmente, porque e a unica tabela que o parser sempre le.
_HTML_ITENS_SEM_LOTE = """
<table class="table">
  <thead>
    <tr>
      <th>NR.</th><th>ID</th><th>SKU</th><th>Nome</th><th>Localização</th>
      <th>Quantidade</th><th>unidade</th><th>Valor Unitário</th>
      <th>Quantidade total recebida</th><th>Obs</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>1</td><td>#ITM-948</td><td>SKU1</td><td>PRODUTO 1</td>
      <td>Recebimento</td><td>4</td><td>UN</td><td>R$ 10,00</td>
      <td>4</td><td></td>
    </tr>
  </tbody>
</table>
"""


class _RespostaFalsa:
    """Imita o suficiente de requests.Response pro codigo da rotina."""

    def __init__(self, json_data=None, text=""):
        self._json = json_data
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return self._json


class SessaoFalsa:
    """
    Duble de StokkiSession -- nunca toca a rede. .get() devolve o que o
    teste montar, conforme a URL: a listagem (.../table) e o detalhe
    (.../show/{id}).

    Responde como a Stokki de PRODUCAO responde ao filtro de status,
    medido em 23/09/2026 com o piloto (cliente='48'):

        state="all" -> linhas=0  iTotalDisplayRecords=0
        state=""    -> linhas=9  iTotalDisplayRecords=9

    O duble antigo devolvia as linhas pra QUALQUER state, inclusive
    "all" -- que era justamente o default de listar_recebimentos. Com
    isso a suite inteira passava com a rotina quebrada: em producao ela
    terminava {'lidos': 0, 'gravados': 0} e nao importava recebimento
    nenhum, em silencio. Mesma fidelidade que o duble de
    test_sincronizar_pedidos_wms.py ja tem (achado da rodada 2 no
    outbound).
    """

    def __init__(self, linhas, html_por_id):
        self.linhas = linhas
        self.html_por_id = html_por_id
        self.chamadas = []  # [(url, params)], pra conferir o que foi pedido

    def get(self, url, params=None, headers=None):
        self.chamadas.append((url, params))
        if url.endswith("/table"):
            status = (params or {}).get("state", "")
            # producao: "all" nao e um filtro valido -- devolve vazio
            linhas = [] if status == "all" else self.linhas
            return _RespostaFalsa(json_data={"aaData": linhas, "iTotalRecords": len(self.linhas),
                                             "iTotalDisplayRecords": len(linhas)})
        if "/show/" in url:
            id_recebimento = url.rstrip("/").split("/")[-1]
            return _RespostaFalsa(text=self.html_por_id.get(id_recebimento, ""))
        raise AssertionError(f"URL inesperada na sessao falsa: {url}")


def _linha(id_recebimento, stkkc_id, nome_truncado="MARIA DOLORES IND ...", situacao="Recebido"):
    """Uma linha do aaData de incoming/table no formato real (dict) -- o
    campo 'id' reproduz a armadilha real: href com o id certo + um numero
    solto que NAO serve (41099 no exemplo do Hugo)."""
    return {
        "checkbox": f'<input type="checkbox" value="{id_recebimento}">',
        "id": (f'<a href="https://freshlog.stokki.com.br/pt-br/administrator/inventory/incoming/'
               f'show/{id_recebimento}">#PE-{id_recebimento}</a><br>'
               f'<span class="text-muted">{id_recebimento}99</span>'),
        "arrival_date": "22/09/2026",
        "type": "Entrada",
        "motion": "Normal",
        "client": f'{nome_truncado} <span class="text-muted">#stkkc-{stkkc_id}</span>',
        "origin": "Fornecedor",
        "destination": "Freshlog",
        "receipt_date": "",
        "marker": "",
        "state": situacao,
        "action": "",
    }


class BaseRotina(unittest.TestCase):
    """Banco temporario com area, posicoes e um produto (SKU1) -- o mesmo
    catalogo que o _HTML_ITENS espera resolver."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "dados.db"
        self.conn = wms_pedidos.conectar(self.db)
        wms.criar_area(self.conn, "C9", "CONTAINER", "Container 9")
        wms.gerar_posicoes(self.conn, "C9", estantes=2, niveis=2)
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, qtd_por_caixa, "
            "unidade, atualizado_em) VALUES (1, 900, 'SKU1', 'PRODUTO 1', 'MARIA DOLORES', 1, "
            "'UN', '2026-09-21 10:00:00')")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()


class TestFiltroDeStatusDaListagem(BaseRotina):
    """
    O filtro de status da listagem de recebimentos (parametro `state` do
    incoming/table).

    Por que estes testes existem: a rotina nasceu chamando
    listar_recebimentos sem passar status, e o default do modulo era
    "all". "all" NAO e um filtro valido nesse endpoint -- devolve HTTP
    200 com aaData=[]. Medido na Stokki de producao em 23/09/2026 com o
    piloto (cliente='48'):

        state="all" -> linhas=0  iTotalDisplayRecords=0
        state=""    -> linhas=9  iTotalDisplayRecords=9

    Na pratica a rotina NUNCA importaria recebimento nenhum, e sem erro:
    a rodada em modo teste na VPS terminou {'lidos': 0, 'do_piloto': 0,
    'gravados': 0, ...}. E o mesmo bug que ja tinha acontecido no
    outbound (sincronizar_pedidos_wms.py, rodada 2), onde tambem passou
    batido porque o duble respondia linhas pra "all".
    """

    def test_listagem_nao_pede_state_all_que_em_producao_devolve_lista_vazia(self):
        linhas = [_linha(2478, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2478": _HTML_ITENS})

        mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        _, params = next(c for c in sess.chamadas if c[0].endswith("/table"))
        self.assertEqual(params["state"], "",
                         "'todos os status' no incoming/table e state='' -- "
                         "'all' devolve lista vazia (medido em producao, 23/09/2026)")

    def test_com_o_filtro_certo_a_rodada_enxerga_e_importa_o_recebimento(self):
        # Este e o teste que faltava: com o duble respondendo como
        # producao (state="all" -> vazio), o codigo antigo (default
        # "all") termina com lidos=0/gravados=0 e este assert falha.
        linhas = [_linha(2478, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2478": _HTML_ITENS})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["lidos"], 1, "listagem voltou vazia -- filtro de status errado?")
        self.assertEqual(res["gravados"], 1)
        recebimento = self.conn.execute(
            "SELECT * FROM wms_recebimentos WHERE id_stokki = 2478").fetchone()
        self.assertIsNotNone(recebimento)


class TestRodar(BaseRotina):
    def test_recebimento_do_piloto_e_registrado_com_a_quantidade_da_stokki(self):
        linhas = [_linha(2478, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2478": _HTML_ITENS})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["lidos"], 1)
        self.assertEqual(res["do_piloto"], 1)
        self.assertEqual(res["gravados"], 1)
        self.assertEqual(res["erros"], 0)

        recebimento = self.conn.execute("SELECT * FROM wms_recebimentos WHERE id_stokki = 2478").fetchone()
        self.assertIsNotNone(recebimento)
        self.assertEqual(recebimento["codigo"], "#PE-2478")
        self.assertEqual(recebimento["estado"], "ESPERADO")
        item = self.conn.execute("SELECT * FROM wms_recebimento_itens").fetchone()
        self.assertEqual(item["produto_id"], 1)
        self.assertEqual(item["qtd_un"], 4)  # so a quantidade vem da Stokki -- sem lote/validade

        # o filtro do lado do servidor tem que ter sido usado (correcao 1)
        url_tabela, params_tabela = next(c for c in sess.chamadas if c[0].endswith("/table"))
        self.assertEqual(params_tabela["client"], PILOTO_ID)
        # o id usado no /show/ tem que ser o do href (2478), nunca o numero
        # solto (247899) -- a armadilha descrita pelo Hugo
        chamada_show = next(c for c in sess.chamadas if "/show/" in c[0])
        self.assertTrue(chamada_show[0].endswith("/show/2478"))

    def test_linha_de_outro_embarcador_e_ignorada_mesmo_se_vier_na_listagem(self):
        linhas = [_linha(2479, "99", "OUTRO EMBARCADOR ...")]
        sess = SessaoFalsa(linhas, {"2479": _HTML_ITENS})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["do_piloto"], 0)
        self.assertEqual(res["ignorados_outro_embarcador"], 1)
        recebimento = self.conn.execute("SELECT * FROM wms_recebimentos WHERE id_stokki = 2479").fetchone()
        self.assertIsNone(recebimento)
        self.assertFalse(any("/show/" in url for url, _ in sess.chamadas))

    def test_recebimento_sem_stkkc_na_linha_tambem_e_barrado(self):
        linha_sem_stkkc = _linha(2480, PILOTO_ID)
        linha_sem_stkkc["client"] = "SEM MARCACAO NENHUMA"
        sess = SessaoFalsa([linha_sem_stkkc], {"2480": _HTML_ITENS})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["do_piloto"], 0)
        self.assertEqual(res["ignorados_outro_embarcador"], 1)

    def test_modo_teste_nao_grava_nada(self):
        linhas = [_linha(2481, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2481": _HTML_ITENS})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=True)

        self.assertEqual(res["do_piloto"], 1)
        n = self.conn.execute("SELECT COUNT(*) n FROM wms_recebimentos").fetchone()["n"]
        self.assertEqual(n, 0)
        self.assertFalse(any("/show/" in url for url, _ in sess.chamadas))

    def test_modo_teste_nao_sincroniza_status_do_portal(self):
        # --modo-teste e pra nao gravar nada -- inclusive nao mexer no
        # portal_entradas.status via sincronizar_status (que nao e
        # wms_movimentos/wms_saldos, mas tambem nao pode escrever em modo
        # teste do timer).
        linhas = [_linha(2490, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2490": _HTML_ITENS})

        with mock.patch.object(mod.portal_entradas, "sincronizar_status") as sinc:
            res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=True)

        sinc.assert_not_called()
        self.assertEqual(res["status_portal"], 0)

    def test_rodada_repetida_sobre_recebimento_inalterado_nao_duplica_item(self):
        linhas = [_linha(2482, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2482": _HTML_ITENS})

        mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)
        mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        n_receb = self.conn.execute("SELECT COUNT(*) n FROM wms_recebimentos").fetchone()["n"]
        n_itens = self.conn.execute("SELECT COUNT(*) n FROM wms_recebimento_itens").fetchone()["n"]
        self.assertEqual(n_receb, 1)
        self.assertEqual(n_itens, 1)

    def test_recebimento_em_transito_sem_itens_nao_e_erro(self):
        linhas = [_linha(2483, PILOTO_ID, situacao="Em transito")]
        sess = SessaoFalsa(linhas, {"2483": "<html>ainda sem a tabela de itens</html>"})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["em_transito"], 1)
        self.assertEqual(res["erros"], 0)
        self.assertEqual(res["gravados"], 0)
        recebimento = self.conn.execute("SELECT * FROM wms_recebimentos WHERE id_stokki = 2483").fetchone()
        self.assertIsNone(recebimento)

    def test_aguardando_recebimento_entra_com_a_quantidade_esperada(self):
        # 22/11 (PE-2659 da OIE): a mercadoria chegou e quem recebe e o NOSSO app. A Stokki
        # ainda nao tem "Quantidade total recebida"; a entrada esperada nasce da "Quantidade".
        sem_recebida = _HTML_ITENS.replace("<td>4</td><td></td>\n    </tr>\n  </tbody>\n</table>\n\"\"\"", "") \
            .replace("<td>4</td><td></td>", "<td></td><td></td>")
        self.assertNotEqual(sem_recebida, _HTML_ITENS)
        # 02/12 (Hugo: "quero que aparecam todos os PEs"): em transito e recebimento iniciado tambem
        # entram com a esperada; so o "Recebido" sem quantidade recebida continua de fora (nao veio).
        for situacao, gravados in (("Aguardando recebimento", 1), ("Em transito", 1), ("Em trânsito", 1),
                                   ("Recebimento iniciado", 1), ("Recebido", 0)):
            with self.subTest(situacao=situacao):
                self.conn.execute("DELETE FROM wms_recebimento_itens")
                self.conn.execute("DELETE FROM wms_recebimentos")
                self.conn.commit()
                sess = SessaoFalsa([_linha(2659, PILOTO_ID, situacao=situacao)], {"2659": sem_recebida})
                res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)
                self.assertEqual(res["gravados"], gravados)
                qtds = [r[0] for r in self.conn.execute("SELECT qtd_embalagem FROM wms_recebimento_itens").fetchall()]
                self.assertEqual(qtds, [4.0] if gravados else [])

    def test_item_em_un_de_produto_em_un_ja_vem_em_unidades(self):
        # 22/11: recebimento nao traz EAN; a coluna "unidade" da Stokki resolve o caso UN x UN
        for pid, sku, unidade in ((50, "TST-UN", "UN"), (51, "TST-CX", "CX")):
            self.conn.execute(
                "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, qtd_por_caixa, "
                "unidade, atualizado_em) VALUES (?, ?, ?, 'P', 'E', ?, 12, ?, '2026-09-21 10:00:00')",
                (pid, 9000 + pid, sku, PILOTO_ID, unidade))
        self.conn.commit()
        itens = [{"linha": 1, "sku": "TST-UN", "ean_linha": "", "descricao": "", "qtd_embalagem": 120.0, "unidade": "UN"},
                 {"linha": 2, "sku": "TST-CX", "ean_linha": "", "descricao": "", "qtd_embalagem": 5.0, "unidade": "UN"},
                 {"linha": 3, "sku": "TST-UN", "ean_linha": "", "descricao": "", "qtd_embalagem": 7.0, "unidade": "CX"},
                 {"linha": 4, "sku": "TST-UN", "ean_linha": "", "descricao": "", "qtd_embalagem": 9.0}]
        rid = wms_pedidos.registrar_recebimento(self.conn, {"id_stokki": 7001, "codigo": "#PE-7001", "stkkc_id": PILOTO_ID}, itens)
        self.conn.commit()
        linhas = self.conn.execute("SELECT linha, produto_id, qtd_un, motivo_pendencia <> '' FROM wms_recebimento_itens "
                                   "WHERE recebimento_id = ? ORDER BY linha", (rid,)).fetchall()
        self.assertEqual([tuple(l) for l in linhas], [(1, 50, 120.0, 0), (2, 51, None, 1), (3, 50, None, 1), (4, 50, None, 1)])
        # sem o embarcador no recebimento, nada muda
        rid2 = wms_pedidos.registrar_recebimento(self.conn, {"id_stokki": 7002, "codigo": "#PE-7002"}, itens[:1])
        self.assertIsNone(self.conn.execute("SELECT qtd_un FROM wms_recebimento_itens WHERE recebimento_id = ?", (rid2,)).fetchone()[0])

    def test_sku_repetido_em_outro_embarcador_resolve_pelo_embarcador_do_pe(self):
        # 14/12 (#PE-2714): SKU 686 existe na Fruta Fina e em outro embarcador; o item ficava sem produto
        for pid, emb in ((60, PILOTO_ID), (61, 999)):
            self.conn.execute(
                "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, qtd_por_caixa, "
                "unidade, atualizado_em) VALUES (?, ?, 'REPETIDO', 'P', 'E', ?, 1, 'UN', '2026-09-21 10:00:00')",
                (pid, 9000 + pid, emb))
        self.conn.commit()
        itens = [{"linha": 1, "sku": "REPETIDO", "ean_linha": "", "descricao": "", "qtd_embalagem": 3.0, "unidade": "CX"}]
        rid = wms_pedidos.registrar_recebimento(self.conn, {"id_stokki": 7003, "codigo": "#PE-7003", "stkkc_id": PILOTO_ID}, itens)
        self.conn.commit()
        r = self.conn.execute("SELECT produto_id, qtd_un, motivo_pendencia FROM wms_recebimento_itens WHERE recebimento_id = ?",
                              (rid,)).fetchone()
        self.assertEqual((r["produto_id"], r["qtd_un"], r["motivo_pendencia"]), (60, 3.0, ""))

    def test_recebido_sem_tabela_de_itens_conta_como_erro_mas_nao_derruba_a_rodada(self):
        # sem a tabela de itens na pagina (formato mudou/pagina quebrada
        # de verdade) -- vira erro, e mesmo assim tem que aguentar sem
        # quebrar a rodada.
        linhas = [_linha(2484, PILOTO_ID, situacao="Recebido"), _linha(2485, PILOTO_ID, situacao="Recebido")]
        sess = SessaoFalsa(linhas, {"2484": "<html>sem tabela nenhuma</html>", "2485": _HTML_ITENS})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["erros"], 1)
        self.assertEqual(res["gravados"], 1)
        ok = self.conn.execute("SELECT * FROM wms_recebimentos WHERE id_stokki = 2485").fetchone()
        self.assertIsNotNone(ok)
        ruim = self.conn.execute("SELECT * FROM wms_recebimentos WHERE id_stokki = 2484").fetchone()
        self.assertIsNone(ruim)

    def test_recebido_sem_tabela_de_lote_na_pagina_e_registrado_normalmente(self):
        # achado da revisao (Hugo, 22/09/2026, caso real PE-2440): sem a
        # tabela de lote na pagina, so a de itens -- a mercadoria existe e
        # e enderecavel. Tem que gravar do mesmo jeito: a tabela de lote
        # nunca foi lida mesmo quando presente (decisao do Hugo, 23/09/2026).
        linhas = [_linha(2487, PILOTO_ID, situacao="Recebido")]
        sess = SessaoFalsa(linhas, {"2487": _HTML_ITENS_SEM_LOTE})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["gravados"], 1)
        self.assertEqual(res["erros"], 0)
        recebimento = self.conn.execute("SELECT * FROM wms_recebimentos WHERE id_stokki = 2487").fetchone()
        self.assertIsNotNone(recebimento)
        item = self.conn.execute(
            "SELECT * FROM wms_recebimento_itens WHERE recebimento_id = ?", (recebimento["id"],)).fetchone()
        self.assertEqual(item["sku"], "SKU1")
        self.assertEqual(item["produto_id"], 1)
        self.assertEqual(item["qtd_un"], 4)

    def test_recebimento_reenderecado_nao_volta_a_esperado(self):
        # o operador (tela do celular, tarefa seguinte) marca ENDERECADO;
        # uma rodada seguinte que so atualiza cabecalho nao pode reverter.
        linhas = [_linha(2486, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2486": _HTML_ITENS})
        mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)
        rid = self.conn.execute("SELECT id FROM wms_recebimentos WHERE id_stokki = 2486").fetchone()["id"]
        self.conn.execute("UPDATE wms_recebimentos SET estado = 'ENDERECADO' WHERE id = ?", (rid,))
        self.conn.commit()

        mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        estado = self.conn.execute("SELECT estado FROM wms_recebimentos WHERE id = ?", (rid,)).fetchone()["estado"]
        self.assertEqual(estado, "ENDERECADO")

    def test_recebimento_ja_enderecado_nao_e_rebuscado_na_stokki(self):
        # I10 da revisao final: a rotina relia o detalhe dos ~50 mais
        # recentes a cada 30 min, pra sempre, inclusive os ja fechados --
        # ~50 GETs por rodada contra um sistema de sessao unica e fragil.
        linhas = [_linha(2488, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2488": _HTML_ITENS})
        mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)
        self.conn.execute("UPDATE wms_recebimentos SET estado = 'ENDERECADO' WHERE id_stokki = 2488")
        self.conn.commit()

        sess2 = SessaoFalsa(linhas, {"2488": _HTML_ITENS})
        res = mod.rodar(self.conn, sess2, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["ja_fechados"], 1)
        self.assertEqual(res["gravados"], 0)
        self.assertFalse(any("/show/" in url for url, _ in sess2.chamadas))

    def test_amarra_entrada_do_portal_e_propaga_status(self):
        import entradas
        entradas.garantir_tabelas(self.conn)
        self.conn.execute("CREATE TABLE IF NOT EXISTS interno (cnpj_embarcador TEXT, stkkc_id INTEGER)")
        self.conn.execute("INSERT INTO interno VALUES ('12345678000195', 48)")
        self.conn.execute("INSERT INTO portal_entradas (cnpj_embarcador, origem, chave_nfe, numero_nf, data_prevista, arquivo_path, status, "
                          "stokki_status, criado_em, atualizado_em) VALUES ('12345678000195', 'xml', "
                          "'35260912345678000195550010000412211000000017', '41221', '2026-09-26', 'x', 'ANUNCIADO', 'CRIADO', "
                          "'2026-09-25 10:00:00', '2026-09-25 10:00:00')")
        self.conn.commit()
        sess = SessaoFalsa([_linha(2497, PILOTO_ID, situacao="Recebido")], {"2497": _HTML_ITENS})

        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)

        self.assertEqual(res["gravados"], 1)
        self.assertEqual(res["amarrados"], 1)
        rec = self.conn.execute("SELECT * FROM wms_recebimentos WHERE id_stokki = 2497").fetchone()
        self.assertEqual(rec["portal_entrada_id"], 1)
        self.assertEqual(rec["data_prevista"], "2026-09-26")
        e = self.conn.execute("SELECT * FROM portal_entradas WHERE id = 1").fetchone()
        self.assertEqual((e["wms_recebimento_id"], e["stokki_id"], e["stokki_codigo"], e["status"]), (rec["id"], 2497, "#PE-2497", "CHEGOU"))
        # so UM GET no detalhe: itens, chave e ref vem do mesmo HTML
        self.assertEqual(sum(1 for url, _ in sess.chamadas if "/show/" in url), 1)

    def test_recebimento_cancelado_nao_e_relido(self):
        linhas = [_linha(2489, PILOTO_ID)]
        sess = SessaoFalsa(linhas, {"2489": _HTML_ITENS})
        mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)
        self.conn.execute("UPDATE wms_recebimentos SET estado = 'CANCELADO' WHERE id_stokki = 2489")
        self.conn.commit()
        sess2 = SessaoFalsa(linhas, {"2489": _HTML_ITENS})
        res = mod.rodar(self.conn, sess2, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)
        self.assertEqual(res["ja_fechados"], 1)
        self.assertFalse(any("/show/" in url for url, _ in sess2.chamadas))


def _aberta(id_recebimento, stkkc_id, nome_truncado="MARIA DOLORES IND ...", situacao="Aguardando recebimento"):
    """#PE ainda aberto na Stokki (Recebido la ja nao e pendencia aqui: fecha sozinho)."""
    return _linha(id_recebimento, stkkc_id, nome_truncado, situacao)


class TestTodosOsEmbarcadores(BaseRotina):
    """02/12 (Hugo): com o Receber liberado pra todos, a rodada traz os #PE de todos os embarcadores
    (os da Fabenne, stkkc 100, nao apareciam: a rotina so rodava os pilotos). piloto_id None = todos."""

    PILOTOS = {"48", "22", "24"}

    def _rodar(self, linhas, html=None, **kw):
        sess = SessaoFalsa(linhas, html if html is not None else {str(i): _HTML_ITENS for i in range(2000, 3000)})
        return mod.rodar(self.conn, sess, "TODOS OS EMBARCADORES", None, limite=50, modo_teste=kw.pop("modo_teste", False),
                         ids_pilotos=self.PILOTOS), sess

    def _estado(self, id_stokki):
        r = self.conn.execute("SELECT estado, encerrado_por FROM wms_recebimentos WHERE id_stokki = ?", (id_stokki,)).fetchone()
        return tuple(r) if r else None

    def test_grava_o_recebimento_de_qualquer_embarcador_com_o_stkkc_dele(self):
        res, sess = self._rodar([_aberta(2675, "100", "NONNA DISTRIBUICAO ..."), _aberta(2629, "48")])
        self.assertEqual((res["lidos"], res["do_piloto"], res["gravados"], res["ignorados_outro_embarcador"]), (2, 2, 2, 0))
        linhas = {r["id_stokki"]: r["stkkc_id"] for r in self.conn.execute("SELECT id_stokki, stkkc_id FROM wms_recebimentos")}
        self.assertEqual(linhas, {2675: "100", 2629: "48"})
        _, params = next(c for c in sess.chamadas if c[0].endswith("/table"))
        self.assertEqual((params["client"], params["state"]), ("", ""))
        self.assertLessEqual(params["length"], 100, "a Stokki recusa mais de 100 por pagina (422)")

    def test_linha_sem_stkkc_continua_barrada(self):
        sem = _aberta(2676, "100")
        sem["client"] = "SEM MARCACAO NENHUMA"
        res, _ = self._rodar([sem])
        self.assertEqual((res["gravados"], res["ignorados_outro_embarcador"]), (0, 1))

    def test_listagem_com_mais_de_100_linhas_e_paginada(self):
        paginas = {0: [_aberta(2000 + i, "100") for i in range(100)], 1: [_aberta(2100, "79")]}

        class SessaoPaginada(SessaoFalsa):
            def get(self, url, params=None, headers=None):
                if url.endswith("/table"):
                    self.linhas = paginas.get((params or {}).get("start", 0) // 100, [])
                return super().get(url, params, headers)

        sess = SessaoPaginada([], {})
        res = mod.rodar(self.conn, sess, "TODOS", None, limite=50, modo_teste=True, ids_pilotos=self.PILOTOS)
        self.assertEqual(res["lidos"], 101)
        self.assertEqual([p["start"] for u, p in sess.chamadas if u.endswith("/table")], [0, 100])

    def test_em_transito_que_continua_em_transito_nao_e_relido(self):
        linhas = [_aberta(2667, "100", situacao="Em trânsito")]
        res, _ = self._rodar(linhas)
        self.assertEqual(res["gravados"], 1)
        res, sess = self._rodar(linhas)
        self.assertEqual((res["sem_mudanca"], res["gravados"]), (1, 0))
        self.assertFalse(any("/show/" in url for url, _ in sess.chamadas))
        res, sess = self._rodar([_aberta(2667, "100", situacao="Aguardando recebimento")])   # mudou: rele
        self.assertEqual(res["gravados"], 1)
        self.assertEqual(self.conn.execute("SELECT situacao FROM wms_recebimentos").fetchone()[0], "Aguardando recebimento")

    def test_pe_de_nao_piloto_que_saiu_dos_abertos_da_stokki_fecha_sozinho(self):
        self._rodar([_aberta(2675, "100"), _aberta(2629, "48"), _aberta(2700, "79")])
        res, _ = self._rodar([_aberta(2700, "79")])   # 2675 (Fabenne) e 2629 (piloto) sairam da listagem
        self.assertEqual(res["fechados_na_stokki"], 1)
        self.assertEqual(self._estado(2675), ("ENDERECADO", "Stokki"))
        self.assertEqual(self._estado(2629), ("ESPERADO", ""), "piloto fecha pelo nosso app, nunca sozinho")
        self.assertEqual(self._estado(2700), ("ESPERADO", ""))
        res, sess = self._rodar([_aberta(2700, "79"), _aberta(2675, "100")])   # fechado nao e relido nem reabre
        self.assertEqual((res["ja_fechados"], self._estado(2675)), (1, ("ENDERECADO", "Stokki")))

    def test_recebido_na_stokki_nao_e_pendencia_para_quem_nao_e_piloto(self):
        res, _ = self._rodar([_linha(2675, "100", situacao="Recebido"), _linha(2629, "48", situacao="Recebido"),
                              _aberta(2700, "79")])
        self.assertEqual(res["fechados_recebidos"], 1)
        self.assertEqual(self._estado(2675), ("ENDERECADO", "Stokki"))
        self.assertEqual(self._estado(2629), ("ESPERADO", ""), "piloto recebe pelo nosso app")
        self.assertEqual(self._estado(2700), ("ESPERADO", ""))

    def test_listagem_vazia_nao_fecha_nada(self):
        self._rodar([_aberta(2675, "100")])
        res, _ = self._rodar([])
        self.assertEqual((res["fechados_na_stokki"], self._estado(2675)), (0, ("ESPERADO", "")))

    def test_nao_fecha_quem_tem_conferencia_ou_checklist_em_andamento(self):
        self._rodar([_aberta(2675, "100"), _aberta(2676, "100"), _aberta(2700, "79")])
        ids = {r["id_stokki"]: r["id"] for r in self.conn.execute("SELECT id, id_stokki FROM wms_recebimentos")}
        self.conn.execute("UPDATE wms_recebimento_itens SET qtd_enderecada = 1 WHERE recebimento_id = ?", (ids[2675],))
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS wms_chegadas (id INTEGER PRIMARY KEY, estado TEXT);
            CREATE TABLE IF NOT EXISTS wms_chegada_recebimentos (chegada_id INTEGER, recebimento_id INTEGER);
            DELETE FROM wms_chegada_recebimentos; DELETE FROM wms_chegadas;
            INSERT INTO wms_chegadas (id, estado) VALUES (901, 'AGUARDANDO_ESCRITORIO');""")
        self.conn.execute("INSERT INTO wms_chegada_recebimentos VALUES (901, ?)", (ids[2676],))
        self.conn.commit()
        res, _ = self._rodar([_aberta(2700, "79")])
        self.assertEqual(res["fechados_na_stokki"], 0)
        self.assertEqual((self._estado(2675), self._estado(2676)), (("ESPERADO", ""), ("ESPERADO", "")))
        self.conn.execute("UPDATE wms_chegadas SET estado = 'LIBERADA' WHERE id = 901")   # checklist concluido: fecha
        self.conn.commit()
        res, _ = self._rodar([_aberta(2700, "79")])
        self.assertEqual((res["fechados_na_stokki"], self._estado(2676)), (1, ("ENDERECADO", "Stokki")))

    def test_modo_teste_nao_grava_nem_fecha(self):
        self._rodar([_aberta(2675, "100"), _aberta(2700, "79")])
        res, _ = self._rodar([_aberta(2700, "79"), _aberta(2701, "79")], modo_teste=True)
        self.assertNotIn("fechados_na_stokki", res)
        self.assertEqual(self._estado(2675), ("ESPERADO", ""))
        self.assertIsNone(self._estado(2701))

    def test_rodada_de_um_piloto_so_nao_fecha_ninguem(self):
        self._rodar([_aberta(2675, "100")])
        sess = SessaoFalsa([_aberta(2629, "48")], {"2629": _HTML_ITENS})
        res = mod.rodar(self.conn, sess, PILOTO_NOME, PILOTO_ID, limite=50, modo_teste=False)
        self.assertNotIn("fechados_na_stokki", res)
        self.assertEqual(self._estado(2675), ("ESPERADO", ""))


class TestAlvosDaRodada(unittest.TestCase):
    """main(): com wms.receber_todos a rodada e uma so, de todos; sem a chave, um piloto por vez."""

    PILOTOS = [{"id": 48, "nome": "Maria Dolores"}, {"id": 22, "nome": "Mombak"}]

    def _alvos(self, wms_cfg, argv=()):
        with mock.patch("stokki.sessao_uso.adquirir", return_value=True), mock.patch("stokki.sessao_uso.liberar"), \
             mock.patch("sincronizar_recebimentos_wms._carregar_config", return_value={"wms": wms_cfg}), \
             mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar", return_value=mock.Mock()), \
             mock.patch("sincronizar_recebimentos_wms.StokkiSession"), \
             mock.patch("sincronizar_recebimentos_wms.rodar", return_value={}) as rodar_mock, \
             mock.patch("sincronizar_recebimentos_wms._emails_da_chegada"):
            self.assertEqual(mod.main(list(argv)), 0)
        return [(c.args[3], c.kwargs.get("ids_pilotos")) for c in rodar_mock.call_args_list]

    def test_receber_todos_ligado_roda_uma_passada_de_todos_levando_os_pilotos(self):
        self.assertEqual(self._alvos({"pilotos": self.PILOTOS, "receber_todos": True}), [(None, {"48", "22"})])

    def test_receber_todos_desligado_continua_um_piloto_por_vez(self):
        self.assertEqual([a for a, _ in self._alvos({"pilotos": self.PILOTOS})], ["48", "22"])

    def test_embarcador_id_na_linha_de_comando_vence_a_chave(self):
        alvos = self._alvos({"pilotos": self.PILOTOS, "receber_todos": True}, ["--embarcador-id", "100"])
        self.assertEqual([a for a, _ in alvos], ["100"])


class TestTravaStokki(unittest.TestCase):
    """Mesma trava cooperativa de sincronizar_pedidos_wms.py -- a sessao
    Stokki e unica. Duble/monkeypatch do modulo sessao_uso -- nenhum
    teste aqui toca a Stokki nem o banco de producao (wms_pedidos.conectar
    e StokkiSession tambem duplados, pra provar que nem chegam a ser
    chamados)."""

    def test_trava_ocupada_desiste_sem_gravar_e_sem_chamar_a_stokki(self):
        # Sai com 0 (I9 da revisao final): trava ocupada e operacao normal,
        # nao falha -- o .service tem OnFailure=stokki-alerta-falha@%n e
        # alertava a cada rodada.
        with mock.patch("stokki.sessao_uso.adquirir", return_value=False) as adquirir, \
             mock.patch("stokki.sessao_uso.em_uso", return_value="outro-processo"), \
             mock.patch("stokki.sessao_uso.liberar") as liberar, \
             mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar") as conectar, \
             mock.patch("sincronizar_recebimentos_wms.StokkiSession") as sessao_cls, \
             mock.patch("sincronizar_recebimentos_wms._emails_da_chegada") as emails:
            codigo = mod.main(["--limite", "5"])

        self.assertEqual(codigo, 0)
        emails.assert_called_once()  # a varredura de e-mails nao depende da Stokki (conexao propria)
        adquirir.assert_called_once_with(mod.DONO_TRAVA, ttl_segundos=mod.TRAVA_TTL_SEGUNDOS,
                                          esperar_segundos=mod.TRAVA_ESPERA_SEGUNDOS,
                                          alternativa=True)
        conectar.assert_not_called()
        sessao_cls.assert_not_called()
        liberar.assert_not_called()  # nunca adquiriu -- nao ha o que liberar

    def test_trava_ocupada_tambem_desiste_em_modo_teste(self):
        with mock.patch("stokki.sessao_uso.adquirir", return_value=False), \
             mock.patch("stokki.sessao_uso.em_uso", return_value="outro-processo"), \
             mock.patch("stokki.sessao_uso.liberar"), \
             mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar") as conectar, \
             mock.patch("sincronizar_recebimentos_wms.StokkiSession") as sessao_cls, \
             mock.patch("sincronizar_recebimentos_wms._emails_da_chegada") as emails:
            codigo = mod.main(["--modo-teste"])

        self.assertEqual(codigo, 0)  # desistir por trava ocupada nao e falha
        emails.assert_not_called()
        conectar.assert_not_called()
        sessao_cls.assert_not_called()

    def test_trava_livre_adquire_roda_e_libera_no_final(self):
        with mock.patch("stokki.sessao_uso.adquirir", return_value=True) as adquirir, \
             mock.patch("stokki.sessao_uso.liberar") as liberar, \
             mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar") as conectar, \
             mock.patch("sincronizar_recebimentos_wms.StokkiSession"), \
             mock.patch("sincronizar_recebimentos_wms.rodar", return_value={"lidos": 0}) as rodar_mock, \
             mock.patch("sincronizar_recebimentos_wms._emails_da_chegada"):
            conn_falso = mock.Mock()
            conectar.return_value = conn_falso
            codigo = mod.main(["--limite", "5"])

        self.assertEqual(codigo, 0)
        adquirir.assert_called_once()
        rodar_mock.assert_called_once()
        conn_falso.close.assert_called_once()
        liberar.assert_called_once_with(mod.DONO_TRAVA)

    def test_liberar_roda_mesmo_se_a_rodada_estourar(self):
        with mock.patch("stokki.sessao_uso.adquirir", return_value=True), \
             mock.patch("stokki.sessao_uso.liberar") as liberar, \
             mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar") as conectar, \
             mock.patch("sincronizar_recebimentos_wms.StokkiSession"), \
             mock.patch("sincronizar_recebimentos_wms.rodar", side_effect=RuntimeError("bug")), \
             mock.patch("sincronizar_recebimentos_wms._emails_da_chegada"):
            conectar.return_value = mock.Mock()
            with self.assertRaises(RuntimeError):
                mod.main(["--limite", "5"])

        liberar.assert_called_once_with(mod.DONO_TRAVA)


class TestVariosPilotos(unittest.TestCase):
    """17/11: wms.pilotos no config -- a rodada passa por todos, um por vez, na mesma trava."""

    CFG = {"wms": {"pilotos": [{"id": 48, "nome": "Maria Dolores"}, {"id": 22, "nome": "Mombak", "caixas": True}]}}

    def _main(self, argv, **rodar_kw):
        with mock.patch("stokki.sessao_uso.adquirir", return_value=True),              mock.patch("stokki.sessao_uso.liberar") as liberar,              mock.patch("sincronizar_recebimentos_wms._carregar_config", return_value=self.CFG),              mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar", return_value=mock.Mock()),              mock.patch("sincronizar_recebimentos_wms.StokkiSession"),              mock.patch("sincronizar_recebimentos_wms.rodar", **rodar_kw) as rodar_mock, \
             mock.patch("sincronizar_recebimentos_wms._emails_da_chegada"):
            try:
                codigo = mod.main(argv)
            except RuntimeError as e:
                codigo = e
        liberar.assert_called_once_with(mod.DONO_TRAVA)
        return codigo, [(c.args[3], c.args[2]) for c in rodar_mock.call_args_list]

    def test_roda_um_por_piloto_na_ordem_do_config(self):
        codigo, chamadas = self._main(["--limite", "5"], return_value={"lidos": 0})
        self.assertEqual(codigo, 0)
        self.assertEqual(chamadas, [("48", "MARIA DOLORES"), ("22", "MOMBAK")])

    def test_embarcador_id_na_linha_de_comando_roda_so_aquele(self):
        codigo, chamadas = self._main(["--embarcador-id", "22", "--embarcador", "mombak"], return_value={})
        self.assertEqual((codigo, chamadas), (0, [("22", "MOMBAK")]))

    def test_piloto_que_falha_nao_impede_o_seguinte_e_a_rodada_falha_no_fim(self):
        codigo, chamadas = self._main([], side_effect=[RuntimeError("bug"), {"lidos": 0}])
        self.assertIsInstance(codigo, RuntimeError)
        self.assertEqual(len(chamadas), 2)


class TestEmailsDaChegada(unittest.TestCase):
    """O fim da rodada manda os e-mails pendentes da chegada; falha de e-mail nunca derruba a sincronizacao."""

    def _main(self, argv, **pendentes_kw):
        with mock.patch("stokki.sessao_uso.adquirir", return_value=True), \
             mock.patch("stokki.sessao_uso.liberar"), \
             mock.patch("sincronizar_recebimentos_wms._carregar_config", return_value={"wms": {"pilotos": [
                 {"id": 48, "nome": "Maria Dolores"}]}}), \
             mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar", return_value=mock.Mock()), \
             mock.patch("sincronizar_recebimentos_wms.StokkiSession"), \
             mock.patch("sincronizar_recebimentos_wms.rodar", return_value={"lidos": 0}), \
             mock.patch("wms_chegada_avisos.enviar_pendentes", **pendentes_kw) as env:
            codigo = mod.main(argv)
        return codigo, env

    def test_rodada_normal_manda_os_pendentes(self):
        codigo, env = self._main([], return_value={"chegou": 0, "escritorio": 0})
        self.assertEqual(codigo, 0)
        env.assert_called_once()

    def test_excecao_nos_emails_nao_derruba_a_rodada(self):
        codigo, env = self._main([], side_effect=RuntimeError("smtp caiu"))
        self.assertEqual(codigo, 0)
        env.assert_called_once()

    def test_falha_de_import_dos_emails_nao_derruba_a_rodada(self):
        with mock.patch("stokki.sessao_uso.adquirir", return_value=True),              mock.patch("stokki.sessao_uso.liberar"),              mock.patch("sincronizar_recebimentos_wms._carregar_config", return_value={"wms": {"pilotos": [
                 {"id": 48, "nome": "Maria Dolores"}]}}),              mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar", return_value=mock.Mock()),              mock.patch("sincronizar_recebimentos_wms.StokkiSession"),              mock.patch("sincronizar_recebimentos_wms.rodar", return_value={"lidos": 0}),              mock.patch.dict(sys.modules, {"wms_chegada_avisos": None}):  # import levanta ImportError
            codigo = mod.main([])
        self.assertEqual(codigo, 0)

    def test_modo_teste_nao_manda_email(self):
        codigo, env = self._main(["--modo-teste"])
        self.assertEqual(codigo, 0)
        env.assert_not_called()

    def _main_com(self, argv, adquirir=True, sessao_kw=None):
        """Como _main, mas com a trava e a sessao controladas; devolve (resultado, env, ordem dos eventos)."""
        ordem = []
        with mock.patch("stokki.sessao_uso.adquirir", return_value=adquirir), \
             mock.patch("stokki.sessao_uso.em_uso", return_value="outro-processo"), \
             mock.patch("stokki.sessao_uso.liberar", side_effect=lambda *a: ordem.append("liberar")), \
             mock.patch("sincronizar_recebimentos_wms._carregar_config", return_value={"wms": {"pilotos": [
                 {"id": 48, "nome": "Maria Dolores"}]}}), \
             mock.patch("sincronizar_recebimentos_wms.wms_pedidos.conectar", return_value=mock.Mock()), \
             mock.patch("sincronizar_recebimentos_wms.StokkiSession", **(sessao_kw or {})), \
             mock.patch("sincronizar_recebimentos_wms.rodar", return_value={"lidos": 0}), \
             mock.patch("wms_chegada_avisos.enviar_pendentes", return_value={},
                        side_effect=lambda *a: ordem.append("emails") or {}) as env:
            try:
                resultado = mod.main(argv)
            except RuntimeError as e:
                resultado = e
        return resultado, env, ordem

    def test_emails_saem_depois_de_liberar_a_trava(self):
        codigo, env, ordem = self._main_com([])
        self.assertEqual((codigo, ordem), (0, ["liberar", "emails"]))
        self.assertIsNot(env.call_args.args[0], None)   # conexao propria, aberta para a varredura

    def test_trava_ocupada_ainda_manda_os_pendentes(self):
        codigo, env, ordem = self._main_com([], adquirir=False)
        self.assertEqual((codigo, ordem), (0, ["emails"]))

    def test_falha_de_sessao_ainda_manda_os_pendentes(self):
        erro, env, ordem = self._main_com([], sessao_kw={"side_effect": RuntimeError("login falhou")})
        self.assertIsInstance(erro, RuntimeError)   # a rodada continua falhando (OnFailure avisa)
        self.assertEqual(ordem, ["liberar", "emails"])

    def test_modo_teste_nunca_manda_nem_com_trava_ocupada_ou_sessao_falhando(self):
        for kw in ({"adquirir": False}, {"sessao_kw": {"side_effect": RuntimeError("login falhou")}}, {}):
            _, env, _ = self._main_com(["--modo-teste"], **kw)
            env.assert_not_called()

if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
stokki/criar_produto.py -- cria na Stokki um produto APROVADO no cadastro proprio.

Passo a passo (memoria project_muai_a2_fatores_e_cadastro_produto_stokki):
  1. lista de produtos > "Adicionar produto" > "Adicionar manualmente": modal com
     product_client_id, product_name, product_sku; cria como "Incompleto"/inativo;
  2. client/product/edit/<id>: seta por JS ncm, gtin[0], unit, return_preference,
     state=Active (campos escondidos; fill da timeout) e envia o form.

Idempotente: antes de criar, procura SKU/EAN no embarcador (client = id Stokki).
Achou -> {"acao": "ja_existia"} com o id, sem criar de novo.

Nao mapeado (a memoria nao define os campos do formulario): caixa (usa_caixas /
qtd_por_caixa / DUN), pesos e medidas. Ficam so no cadastro proprio.
"""
import logging
import re

from stokki import produtos as stokki_produtos

logger = logging.getLogger(__name__)

URL_EDITAR = f"{stokki_produtos.BASE_URL}/pt-br/administrator/client/product/edit/{{id}}"


class ErroStokki(Exception):
    pass


def _so_digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def _norm(v) -> str:
    return str(v or "").strip().upper()


def buscar_existente(sess, produto: dict) -> dict | None:
    """{"stokki_id", "ativo"} do produto do embarcador com o MESMO SKU (exato, sem caixa/espaco),
    ou None. Percorre todas as paginas. Linha sem embarcador_id nao conta como do embarcador.
    EAN igual com SKU diferente = ErroStokki (conflito; nao adota)."""
    emb = produto.get("embarcador_id")
    sku = _norm(produto.get("sku"))
    ean = _so_digitos(produto.get("ean"))
    conflito = None
    for termo in [t for t in (sku, ean) if t]:
        inicio = 0
        while True:
            params = {"draw": 1, "start": inicio, "length": 500, "search[value]": "",
                      "order[0][column]": 2, "order[0][dir]": "asc",
                      "client": emb, "state": "", "input_search": termo}
            resp = sess.get(stokki_produtos.URL_TABELA, params=params, headers=stokki_produtos._HEADERS_AJAX)
            resp.raise_for_status()
            j = resp.json()
            linhas = j.get("aaData") or j.get("data") or []
            total = int(j.get("iTotalDisplayRecords") or j.get("recordsFiltered") or j.get("iTotalRecords") or 0)
            for row in linhas:
                p = stokki_produtos._parsear_linha(row)
                if not p or p["embarcador_id"] is None or p["embarcador_id"] != emb:
                    continue
                if _norm(p["sku"]) == sku:
                    return {"stokki_id": p["stokki_id"], "ativo": bool(p["ativo"])}
                if ean and _so_digitos(p["ean"]) == ean:
                    conflito = f"EAN {ean} ja usado pelo SKU {p['sku']} (id {p['stokki_id']}) na Stokki"
            inicio += len(linhas)
            if not linhas or inicio >= total:
                break
    if conflito:
        raise ErroStokki(conflito)
    return None


def _cookies_da_sessao(sess) -> list[dict]:
    return [{"name": c.name, "value": c.value, "domain": c.domain or stokki_produtos.BASE_URL.split("//")[-1],
             "path": c.path or "/"} for c in sess._session.cookies]


def _criar_no_navegador(sess, produto: dict, stokki_id: int | None) -> None:
    """Roteiro Playwright da memoria. NAO homologado (nunca exercitado contra a Stokki).
    Usa os cookies da propria StokkiSession (conta admin); nunca faz login novo (nem provider,
    que nao entra em /administrator, nem relogar em paralelo com a sessao HTTP)."""
    from playwright.sync_api import sync_playwright
    from documentos_pedido import stokki_documentos as sd

    cookies = _cookies_da_sessao(sess)
    if not cookies:
        raise ErroStokki("sessao HTTP da Stokki sem cookies: nao da pra abrir o navegador sem logar de novo")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = sd.nova_pagina(browser)
            page.context.add_cookies(cookies)
            page.goto(stokki_produtos.URL_PAGINA, wait_until="networkidle", timeout=30_000)
            if "login" in page.url:
                raise ErroStokki("cookies da sessao HTTP nao valeram no navegador (caiu no login)")
            if stokki_id is None:
                page.click("text=Adicionar produto")
                page.click("text=Adicionar manualmente")
                page.evaluate(
                    """(d) => { for (const [k, v] of Object.entries(d)) {
                        const el = document.querySelector('[name=' + k + ']'); if (el) el.value = v; } }""",
                    {"product_client_id": str(produto["embarcador_id"]),
                     "product_name": produto.get("descricao") or produto["sku"],
                     "product_sku": produto["sku"]})
                page.click("div.modal.show button[type=submit]")
                page.wait_for_timeout(2000)
                achado = buscar_existente(sess, produto)
                if not achado:
                    raise ErroStokki("Stokki nao mostrou o produto depois do modal")
                stokki_id = achado["stokki_id"]
            page.goto(URL_EDITAR.format(id=stokki_id), wait_until="networkidle", timeout=30_000)
            if "login" in page.url:
                raise ErroStokki("Stokki mandou a edicao pro login")
            page.evaluate(
                """(d) => {
                    const set = (n, v) => { const el = document.querySelector('[name="' + n + '"]');
                        if (el) { el.value = v; el.dispatchEvent(new Event('change', {bubbles: true})); } };
                    set('ncm', d.ncm); set('gtin[0]', d.ean); set('unit', d.unit); set('state', 'Active');
                    const rp = document.querySelector('[name=return_preference]');
                    if (rp && !rp.value) { const o = [...rp.options].find(x => x.value); if (o) rp.value = o.value; }
                    document.querySelector('form[action*="product"] button[type=submit]').click(); }""",
                {"ncm": _so_digitos(produto.get("ncm")), "ean": _so_digitos(produto.get("ean")),
                 "unit": str(produto.get("unidade") or "UN").upper()})
            page.wait_for_timeout(2000)
        finally:
            browser.close()


def criar_produto(sess, produto: dict, modo_teste: bool = True, criar=None) -> dict:
    """{"stokki_id": int|None, "acao": "criado"|"ja_existia"|"simulado"}.

    Id so e devolvido (e so entao o job marca NA_STOKKI) com o produto ATIVO na Stokki.
    Achou inativo/incompleto: completa a edicao pelo id (nunca cria de novo) e confere Active.
    `criar(sess, produto, stokki_id_ou_None)` e o passo que escreve na Stokki (padrao: navegador).
    modo_teste: nao escreve.
    """
    achado = buscar_existente(sess, produto)
    if achado and achado["ativo"]:
        return {"stokki_id": achado["stokki_id"], "acao": "ja_existia"}
    if modo_teste:
        return {"stokki_id": None, "acao": "simulado"}
    (criar or _criar_no_navegador)(sess, produto, achado["stokki_id"] if achado else None)
    depois = buscar_existente(sess, produto)
    if not depois or not depois["ativo"]:
        raise ErroStokki("produto nao ficou Ativo na Stokki depois da edicao")
    return {"stokki_id": depois["stokki_id"], "acao": "criado"}

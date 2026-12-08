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


def buscar_existente(sess, produto: dict) -> int | None:
    """Id Stokki do produto do embarcador por SKU ou EAN, ou None."""
    emb = produto.get("embarcador_id")
    termos = [str(t).strip() for t in (produto.get("sku"), produto.get("ean")) if str(t or "").strip()]
    for termo in termos:
        params = {"draw": 1, "start": 0, "length": 50, "search[value]": "",
                  "order[0][column]": 2, "order[0][dir]": "asc",
                  "client": emb, "state": "", "input_search": termo}
        resp = sess.get(stokki_produtos.URL_TABELA, params=params, headers=stokki_produtos._HEADERS_AJAX)
        resp.raise_for_status()
        j = resp.json()
        for row in j.get("aaData") or j.get("data") or []:
            p = stokki_produtos._parsear_linha(row)
            if not p or (p["embarcador_id"] is not None and p["embarcador_id"] != emb):
                continue
            if (p["sku"] or "").upper() == str(produto.get("sku") or "").upper() or \
                    (_so_digitos(produto.get("ean")) and _so_digitos(p["ean"]) == _so_digitos(produto.get("ean"))):
                return p["stokki_id"]
    return None


def _criar_no_navegador(sess, produto: dict) -> None:
    """Roteiro Playwright da memoria. NAO homologado (nunca exercitado contra a Stokki)."""
    from playwright.sync_api import sync_playwright
    from documentos_pedido import stokki_documentos as sd

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = sd.nova_pagina(browser)
            sd._login(page, sess._config)
            page.goto(stokki_produtos.URL_PAGINA, wait_until="networkidle", timeout=30_000)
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
            novo = buscar_existente(sess, produto)
            if not novo:
                raise ErroStokki("Stokki nao mostrou o produto depois do modal")
            page.goto(URL_EDITAR.format(id=novo), wait_until="networkidle", timeout=30_000)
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

    `criar(sess, produto)` e o passo que escreve na Stokki (padrao: navegador).
    modo_teste: nao escreve; devolve o id existente ou "simulado".
    """
    existente = buscar_existente(sess, produto)
    if existente:
        return {"stokki_id": existente, "acao": "ja_existia"}
    if modo_teste:
        return {"stokki_id": None, "acao": "simulado"}
    (criar or _criar_no_navegador)(sess, produto)
    novo = buscar_existente(sess, produto)
    if not novo:
        raise ErroStokki("produto criado mas nao encontrado na Stokki")
    return {"stokki_id": novo, "acao": "criado"}

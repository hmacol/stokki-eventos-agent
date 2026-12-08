# -*- coding: utf-8 -*-
"""Camada fina do portal sobre nucleo/cadastro_produto: autorizacao (o produto
e do embarcador logado?), validacao por campo e serializacao pras telas.

Rotas em app.py: GET /api/produtos-cadastro/<id>, POST .../rascunho e .../enviar.
Cada funcao devolve (status_http, corpo_json); a rota so repassa.
"""
import sqlite3
import sys
from pathlib import Path

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from nucleo import cadastro_produto as cadprod  # noqa: E402

_NUMERICOS = ("qtd_por_caixa", "peso_liquido_kg", "peso_bruto_kg",
              "comprimento_cm", "largura_cm", "altura_cm")

MOTIVOS = {
    "usa_caixas": "Diga se o produto vem em caixa fechada.",
    "qtd_por_caixa": "Informe quantas unidades vêm em cada caixa.",
    "peso_liquido_kg": "Informe o peso líquido.",
    "peso_bruto_kg": "Informe o peso bruto.",
    "comprimento_cm": "Informe o comprimento.",
    "largura_cm": "Informe a largura.",
    "altura_cm": "Informe a altura.",
    "unidade": "Informe a unidade.",
}
MOTIVO_NUMERO = "Informe um número maior que zero (ex.: 0,340)."

_MSG_ESTADO = {
    "PREENCHIDO": "Esse produto já foi enviado pra aprovação e não pode mais ser editado.",
    "APROVADO": "Esse produto já foi aprovado pela equipe e não pode mais ser editado.",
    "NA_STOKKI": "Esse produto já está cadastrado na Stokki e não pode mais ser editado.",
}


def produto_do_cliente(conn: sqlite3.Connection, produto_id: int, cliente: dict) -> dict | None:
    """O produto so se for do embarcador do cliente (cliente["client_id"], o
    stkkc_id de config_stokki_cliente) e do fluxo novo (cadastro_estado preenchido).
    Qualquer outro caso devolve None (a rota responde 404, nunca revela que existe)."""
    try:
        emb_id = int(cliente.get("client_id") or 0)
    except (TypeError, ValueError):
        return None
    if emb_id <= 0:
        return None
    cadprod.garantir_colunas(conn)
    r = conn.execute("SELECT * FROM wms_produtos WHERE id = ? AND embarcador_id = ?", (produto_id, emb_id)).fetchone()
    if r is None or not r["cadastro_estado"]:
        return None
    return dict(r)


def serializar(produto: dict) -> dict:
    campos = {c: produto.get(c) for c in cadprod.CAMPOS_EDITAVEIS}
    return {
        "id": produto["id"], "sku": produto.get("sku"), "descricao": produto.get("descricao"),
        "ean": produto.get("ean"), "ncm": produto.get("ncm"), "nf": produto.get("cadastro_xml_nf"),
        "estado": produto["cadastro_estado"], "editavel": produto["cadastro_estado"] == "PENDENTE",
        "motivo_devolucao": produto.get("cadastro_motivo") or "",
        "campos": campos, "faltando": cadprod.faltando(produto), "alertas": cadprod.alertas(produto),
    }


def _erros_de_campo(dados: dict) -> dict:
    erros = {}
    for c in _NUMERICOS:
        v = dados.get(c)
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        try:
            cadprod.normalizar_numero(v)
        except cadprod.ErroCadastro:
            erros[c] = MOTIVO_NUMERO
    return erros


def _resp_estado(produto: dict, conn=None) -> tuple[int, dict]:
    if conn is not None:   # corrida: o estado lido no inicio ficou velho, devolve o atual
        r = conn.execute("SELECT * FROM wms_produtos WHERE id = ?", (produto["id"],)).fetchone()
        produto = dict(r) if r else produto
    return 409, {"erro": _MSG_ESTADO.get(produto["cadastro_estado"], "Esse produto não pode mais ser editado."),
                 "estado": produto["cadastro_estado"]}


def _resp_422(produto: dict, erros: dict | None = None) -> tuple[int, dict]:
    falta = cadprod.faltando(produto)
    todos = {c: MOTIVOS.get(c, "Campo obrigatório.") for c in falta}
    todos.update(erros or {})
    return 422, {"erro": "Confira os campos destacados.", "faltando": falta, "erros": todos}


def ler(produto: dict) -> tuple[int, dict]:
    return 200, serializar(produto)


def salvar_rascunho(conn, produto: dict, dados: dict | None, por: str) -> tuple[int, dict]:
    if produto["cadastro_estado"] != "PENDENTE":
        return _resp_estado(produto)
    dados = dados if isinstance(dados, dict) else {}
    erros = _erros_de_campo(dados)
    if erros:
        return 422, {"erro": "Confira os campos destacados.", "faltando": [], "erros": erros}
    try:
        novo = cadprod.salvar_rascunho(conn, produto["id"], dados, por)
    except cadprod.ErroCadastro as e:
        if e.codigo == "estado":
            return _resp_estado(produto, conn)
        return 422, {"erro": str(e), "faltando": [], "erros": {}}
    return 200, {"ok": True, "produto": serializar(novo)}


def enviar(conn, produto: dict, dados: dict | None, por: str) -> tuple[int, dict]:
    """Salva `dados` (se vierem) e envia pra aprovacao. Enviar de novo um produto
    que ja saiu de PENDENTE (duplo clique) responde 409, sem erro 500."""
    if produto["cadastro_estado"] != "PENDENTE":
        return _resp_estado(produto)
    if dados:
        status, corpo = salvar_rascunho(conn, produto, dados, por)
        if status != 200:
            return status, corpo
        produto = dict(conn.execute("SELECT * FROM wms_produtos WHERE id = ?", (produto["id"],)).fetchone())
    try:
        novo = cadprod.enviar_para_aprovacao(conn, produto["id"], por)
    except cadprod.ErroCadastro as e:
        if e.codigo == "estado":
            return _resp_estado(produto, conn)
        return _resp_422(produto)
    return 200, {"ok": True, "produto": serializar(novo),
                 "mensagem": "Enviado pra aprovação. A equipe revisa e cadastra na Stokki."}

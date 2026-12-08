# -*- coding: utf-8 -*-
"""Tela 3 do cadastro de produto proprio: fila de aprovacao da equipe.

Camada fina sobre nucleo/cadastro_produto (estados, validacao, alertas).
Rotas por `registrar(app, ...)`, chamado no fim de painel_agentes.py:
  GET  /cadastro-produtos                       (filtros estado, q)
  GET  /api/cadastro-produtos/<id>              (detalhe: campos com origem + alertas)
  POST /api/cadastro-produtos/<id>/aprovar      (body opcional {"dados": {...}} = edicao da equipe)
  POST /api/cadastro-produtos/<id>/devolver     ({"motivo": "..."} obrigatorio)

Origem de cada campo (derivada, sem coluna nova): sku/descricao/EAN/NCM vem
do XML; campo editavel preenchido e do Cliente; o que a equipe editou ao
aprovar fica no motivo do evento APROVADO e aparece como Equipe.
"""
import json
import sys
from pathlib import Path

from flask import Response, abort, g, jsonify, render_template, request, session

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import wms  # noqa: E402
from nucleo import cadastro_produto as cadprod  # noqa: E402

DB_PATH = wms.DB_PATH
NIVEIS_TELA = ("total", "operador")  # padrao; o painel passa _NIVEIS_WMS_ADMIN em registrar

ESTADOS = (("PREENCHIDO", "Aguardando aprovação"), ("PENDENTE", "Pendentes do cliente"),
           ("APROVADO", "Aprovados"), ("NA_STOKKI", "Na Stokki"))
_ROTULO_ESTADO = dict(ESTADOS)
_LIMITE_LISTA = 200

# (chave, rotulo) na ordem da tela; os 4 primeiros nao sao editaveis (vem do XML)
_CAMPOS = (("sku", "SKU"), ("descricao", "Descrição"), ("ean", "EAN"), ("ncm", "NCM"),
           ("unidade", "Unidade"), ("usa_caixas", "Usa caixa"), ("qtd_por_caixa", "Un. por caixa"),
           ("dun", "DUN"), ("peso_liquido_kg", "Peso líquido (kg)"), ("peso_bruto_kg", "Peso bruto (kg)"),
           ("comprimento_cm", "Comprimento (cm)"), ("largura_cm", "Largura (cm)"), ("altura_cm", "Altura (cm)"),
           ("controla_lote", "Controla lote"), ("controla_validade", "Controla validade"),
           ("temperatura", "Temperatura"))
_BOOLEANOS = ("usa_caixas", "controla_lote", "controla_validade")
_NASCEM_NO_XML = ("unidade", "dun")


def conectar():
    conn = wms.conectar(DB_PATH)
    cadprod.garantir_colunas(conn)
    return conn


def _editados_pela_equipe(conn, produto_id) -> set:
    campos = set()
    for r in conn.execute("SELECT motivo FROM wms_produto_cadastro_eventos WHERE produto_id=? AND para='APROVADO'",
                          (produto_id,)):
        m = r["motivo"] or ""
        if m.startswith(cadprod.PREFIXO_EDITADOS):
            campos.update(c.strip() for c in m[len(cadprod.PREFIXO_EDITADOS):].split(","))
    return campos


def _vazio(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def detalhe(conn, produto: dict) -> dict:
    equipe = _editados_pela_equipe(conn, produto["id"])
    enviado = conn.execute("SELECT 1 FROM wms_produto_cadastro_eventos WHERE produto_id=? AND para='PREENCHIDO'",
                           (produto["id"],)).fetchone() is not None
    editaveis = set(cadprod.CAMPOS_EDITAVEIS)
    campos = []
    for chave, rotulo in _CAMPOS:
        valor = produto.get(chave)
        if chave not in editaveis:
            origem = "XML" if not _vazio(valor) else ""
        elif chave in equipe:
            origem = "Equipe"
        elif _vazio(valor):
            origem = ""
        elif chave in _NASCEM_NO_XML:   # nasce do XML; depois do envio nao da pra separar confirmado de digitado
            origem = "XML/Cliente" if enviado else "XML"
        else:
            origem = "Cliente"
        campos.append({"chave": chave, "rotulo": rotulo, "valor": valor, "origem": origem,
                       "editavel": chave in editaveis, "booleano": chave in _BOOLEANOS})
    return {
        "id": produto["id"], "sku": produto.get("sku"), "descricao": produto.get("descricao"),
        "embarcador": produto.get("embarcador"), "nf": produto.get("cadastro_xml_nf"),
        "estado": produto["cadastro_estado"], "estado_rotulo": _ROTULO_ESTADO.get(produto["cadastro_estado"], ""),
        "motivo_devolucao": produto.get("cadastro_motivo") or "", "atualizado_em": produto.get("atualizado_em"),
        "campos": campos, "faltando": cadprod.faltando(produto), "alertas": cadprod.alertas(produto),
        "pode_decidir": produto["cadastro_estado"] in ("PENDENTE", "PREENCHIDO"),
    }


def _carregar(conn, produto_id):
    r = conn.execute("SELECT * FROM wms_produtos WHERE id=?", (produto_id,)).fetchone()
    if r is None or not r["cadastro_estado"]:
        return None
    return dict(r)


def _corpo_objeto(opcional=False):
    """Corpo JSON como dict. Ausente vale {} so se `opcional`; nao-objeto e 400."""
    if opcional and not request.get_data(cache=True).strip():
        return {}
    corpo = request.get_json(force=True, silent=True)
    if not isinstance(corpo, dict):
        abort(Response(json.dumps({"erro": "Corpo da requisição inválido."}), 400, mimetype="application/json"))
    return corpo


def _erro(msg, status, **extra):
    return jsonify({"erro": msg, **extra}), status


def listar(conn, estado: str, q: str) -> tuple[list, dict]:
    contagem = {e: 0 for e, _ in ESTADOS}
    for r in conn.execute("SELECT cadastro_estado e, COUNT(*) n FROM wms_produtos "
                          "WHERE cadastro_estado IS NOT NULL GROUP BY cadastro_estado"):
        if r["e"] in contagem:
            contagem[r["e"]] = r["n"]
    sql = ("SELECT id, sku, descricao, embarcador, cadastro_xml_nf, cadastro_estado FROM wms_produtos "
           "WHERE cadastro_estado = ?")
    args = [estado]
    if q:
        sql += " AND (sku LIKE ? OR ean LIKE ? OR descricao LIKE ?)"
        args += [f"%{q}%"] * 3
    sql += f" ORDER BY atualizado_em DESC, id DESC LIMIT {_LIMITE_LISTA}"
    return [dict(r) for r in conn.execute(sql, args)], contagem


def registrar(app, *, requer_auth, exige_mesma_origem, niveis=NIVEIS_TELA):

    def _por() -> str:
        return getattr(g, "nome_usuario", "") or session.get("usuario") or g.nivel_acesso

    @app.route("/cadastro-produtos")
    @requer_auth(niveis=niveis)
    def cadastro_produtos_tela():
        estado = (request.args.get("estado") or "PREENCHIDO").upper()
        if estado not in _ROTULO_ESTADO:
            estado = "PREENCHIDO"
        q = (request.args.get("q") or "").strip()
        conn = conectar()
        try:
            itens, contagem = listar(conn, estado, q)
        finally:
            conn.close()
        return render_template("cadastro_produtos.html", itens=itens, contagem=contagem, estado=estado,
                               estados=ESTADOS, q=q)

    @app.route("/api/cadastro-produtos/<int:produto_id>")
    @requer_auth(niveis=niveis)
    def api_cadastro_produto_detalhe(produto_id):
        conn = conectar()
        try:
            p = _carregar(conn, produto_id)
            if p is None:
                return _erro("Produto não encontrado.", 404)
            return jsonify(detalhe(conn, p))
        finally:
            conn.close()

    @app.route("/api/cadastro-produtos/<int:produto_id>/aprovar", methods=["POST"])
    @requer_auth(niveis=niveis)
    @exige_mesma_origem
    def api_cadastro_produto_aprovar(produto_id):
        corpo = _corpo_objeto(opcional=True)
        dados = corpo.get("dados")
        if dados is not None and not isinstance(dados, dict):
            return _erro("Campo 'dados' inválido.", 400)
        conn = conectar()
        try:
            p = _carregar(conn, produto_id)
            if p is None:
                return _erro("Produto não encontrado.", 404)
            if p["cadastro_estado"] not in ("PENDENTE", "PREENCHIDO"):
                return _erro(f"Esse produto já está em {_ROTULO_ESTADO.get(p['cadastro_estado'], p['cadastro_estado'])}.",
                             409, estado=p["cadastro_estado"])
            try:
                novo = cadprod.aprovar(conn, produto_id, _por(), dados)
            except cadprod.ErroCadastro as e:
                if e.codigo == "estado":
                    atual = _carregar(conn, produto_id) or p
                    return _erro("Esse produto já foi decidido por outra pessoa.", 409, estado=atual["cadastro_estado"])
                if e.codigo == "nao_encontrado":
                    return _erro("Produto não encontrado.", 404)
                try:
                    limpos = cadprod._limpar(dados)
                except cadprod.ErroCadastro:
                    limpos = {}
                return _erro(str(e), 422, faltando=cadprod.faltando({**p, **limpos}))
            return jsonify({"ok": True, "produto": detalhe(conn, novo)})
        finally:
            conn.close()

    @app.route("/api/cadastro-produtos/<int:produto_id>/devolver", methods=["POST"])
    @requer_auth(niveis=niveis)
    @exige_mesma_origem
    def api_cadastro_produto_devolver(produto_id):
        corpo = _corpo_objeto()
        motivo = corpo.get("motivo")
        conn = conectar()
        try:
            p = _carregar(conn, produto_id)
            if p is None:
                return _erro("Produto não encontrado.", 404)
            if not isinstance(motivo, str) or not motivo.strip():
                return _erro("Diga o motivo da devolução ao cliente.", 422)
            if p["cadastro_estado"] != "PREENCHIDO":
                return _erro(f"Esse produto está em {_ROTULO_ESTADO.get(p['cadastro_estado'], p['cadastro_estado'])}: "
                             "só dá pra devolver o que aguarda aprovação.", 409, estado=p["cadastro_estado"])
            try:
                novo = cadprod.devolver(conn, produto_id, _por(), motivo)
            except cadprod.ErroCadastro as e:
                if e.codigo == "estado":
                    atual = _carregar(conn, produto_id) or p
                    return _erro("Esse produto já foi decidido por outra pessoa.", 409, estado=atual["cadastro_estado"])
                return _erro(str(e), 422)
            return jsonify({"ok": True, "produto": detalhe(conn, novo)})
        finally:
            conn.close()

# -*- coding: utf-8 -*-
"""
portal_cliente/entradas.py

Aba "Pedidos de Entrada" do portal do cliente (pedido do Hugo, 24/09/2026):
o embarcador anuncia a mercadoria que vai chegar no galpão (XML da NF-e de
remessa emitida por ele, ou planilha no modelo Fresh Log), o worker
enviar_entradas_stokki.py cria o recebimento (#PE) na Stokki pelo wizard
de XML múltiplo, o timer stokki-wms-recebimentos amarra o #PE a esta
entrada pela chave da NF-e, e o cliente acompanha até o galpão endereçar.

Spec: docs/superpowers/specs/2026-09-24-pedidos-de-entrada-portal-design.md

Tabelas (dados/dados.db):
  portal_entradas        -- uma por NF-e/remessa (chave_nfe única): dados da
                            nota, data prevista, status do ciclo, fila da
                            Stokki, ligação com wms_recebimentos.
  portal_entrada_itens   -- as linhas da nota/planilha como vieram.
  portal_clientes_envio  -- ganha entradas_ativo (só o piloto, D3).

Ciclo (portal_entradas.status), só anda pra frente:
  ANUNCIADO -> CHEGOU -> ENDERECADO | DIVERGENCIA ; CANCELADO (só a partir de ANUNCIADO)
Fila da Stokki (portal_entradas.stokki_status):
  NA_FILA -> ENVIANDO -> CRIADO | ERRO

O que este módulo NUNCA faz: escrever em wms_movimentos/wms_saldos. O
estoque entra quando o operador endereça no celular, como hoje.
"""
import hashlib
import json
import logging
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import envio_pedidos as ep  # noqa: E402
from nucleo import cadastro_produto as cadprod  # noqa: E402
from nucleo import cross_entrada  # noqa: E402
from nucleo import fluxo_embarcador as fe  # noqa: E402
import chaves_sistema  # noqa: E402

logger = logging.getLogger(__name__)

DIAS_LISTAGEM = 30
MAX_ARQUIVOS_UPLOAD = 200                  # arquivos (já abertos os ZIPs) por análise; o confirmar também aceita 200
MAX_BYTES_UPLOAD = 100 * 1024 * 1024       # soma dos arquivos de uma análise
ORIGEM_XML = ep.ORIGEM_XML
ORIGEM_PLANILHA = ep.ORIGEM_PLANILHA

STATUS_ANUNCIADO = "ANUNCIADO"
STATUS_CHEGOU = "CHEGOU"
STATUS_ENDERECADO = "ENDERECADO"
STATUS_DIVERGENCIA = "DIVERGENCIA"
STATUS_CANCELADO = "CANCELADO"
STATUS_ABERTOS = (STATUS_ANUNCIADO, STATUS_CHEGOU)
ROTULOS_STATUS = {
    STATUS_ANUNCIADO: "Anunciado",
    STATUS_CHEGOU: "Chegou no galpão",
    STATUS_ENDERECADO: "Endereçado",
    STATUS_DIVERGENCIA: "Com divergência",
    STATUS_CANCELADO: "Cancelado",
}
STOKKI_NA_FILA = "NA_FILA"
STOKKI_ENVIANDO = "ENVIANDO"
STOKKI_CRIADO = "CRIADO"
STOKKI_ERRO = "ERRO"
ROTULOS_STOKKI = {
    STOKKI_NA_FILA: "Na fila pra Stokki",
    STOKKI_ENVIANDO: "Criando na Stokki",
    STOKKI_CRIADO: "Recebimento criado na Stokki",
    STOKKI_ERRO: "Erro na Stokki",
}

ErroEnvio = ep.ErroEnvio
_so_digitos = ep._so_digitos
_agora = ep._agora
formatar_documento = ep.formatar_documento


# ── Banco ──────────────────────────────────────────────────────────────────────

_DDL = """
CREATE TABLE IF NOT EXISTS portal_entradas (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    cnpj_embarcador    TEXT NOT NULL,
    origem             TEXT NOT NULL,
    chave_nfe          TEXT NOT NULL UNIQUE,
    numero_nf          TEXT,
    serie              TEXT,
    emitida_em         TEXT,
    referencia         TEXT,
    data_prevista      TEXT NOT NULL,
    volumes            INTEGER,
    peso_kg            REAL,
    valor_nf           REAL,
    arquivo_path       TEXT NOT NULL,
    status             TEXT NOT NULL,
    stokki_status      TEXT NOT NULL DEFAULT 'NA_FILA',
    stokki_id          INTEGER,
    stokki_codigo      TEXT,
    stokki_erro        TEXT,
    stokki_tentativas  INTEGER NOT NULL DEFAULT 0,
    wms_recebimento_id INTEGER,
    observacoes        TEXT,
    enviado_por        TEXT,
    criado_em          TEXT NOT NULL,
    atualizado_em      TEXT NOT NULL,
    cancelado_em       TEXT,
    cancelado_por      TEXT,
    chamado_id         INTEGER
);
CREATE INDEX IF NOT EXISTS idx_portal_entradas_emb ON portal_entradas (cnpj_embarcador, criado_em);
CREATE INDEX IF NOT EXISTS idx_portal_entradas_status ON portal_entradas (status);
CREATE TABLE IF NOT EXISTS portal_entrada_itens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    entrada_id  INTEGER NOT NULL REFERENCES portal_entradas(id),
    linha       INTEGER NOT NULL,
    sku         TEXT NOT NULL,
    ean         TEXT NOT NULL DEFAULT '',
    descricao   TEXT NOT NULL DEFAULT '',
    quantidade  REAL NOT NULL,
    unidade     TEXT NOT NULL DEFAULT '',
    UNIQUE (entrada_id, linha)
);
"""


def garantir_tabelas(conn: sqlite3.Connection) -> None:
    """Idempotente. Chamada por conectar() e também pelo timer do WMS
    (que abre a conexão dele em wms_pedidos.conectar) antes de amarrar."""
    conn.executescript(_DDL)
    cross_entrada.garantir_colunas(conn)
    if conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'portal_clientes_envio'").fetchone():
        ep._garantir_colunas(conn, "portal_clientes_envio", {"entradas_ativo": "INTEGER NOT NULL DEFAULT 0"})
    conn.commit()


def conectar() -> sqlite3.Connection:
    """A conexão de envio_pedidos (cria portal_envios/portal_clientes_envio)
    mais as tabelas desta aba."""
    conn = ep.conectar()
    garantir_tabelas(conn)
    return conn


def _pasta_entradas() -> Path:
    # função (não constante) porque os testes trocam ep._RAIZ
    return ep._RAIZ / "dados" / "portal_entradas"


def cnpj_freshlog(config: dict | None) -> str:
    return _so_digitos(((config or {}).get("portal_entradas") or {}).get("cnpj_freshlog") or "")


# ── Leitura ────────────────────────────────────────────────────────────────────

def cross_disponivel(conn: sqlite3.Connection, cnpj: str, config: dict | None) -> bool:
    """Cross pelo Pedido de Entrada vale pra esse embarcador? Chave ligada e (CNPJ no piloto ou chave
    'todos'), e o embarcador nao e Full Cross (fica de fora; interno.fluxos nao e alterado)."""
    if not chaves_sistema.ligado(config, "portal_cliente.cross_entrada.ativo"):
        return False
    doc = _so_digitos(cnpj)
    piloto = (((config or {}).get("portal_cliente") or {}).get("cross_entrada") or {}).get("piloto_cnpjs") or []
    if doc not in {_so_digitos(c) for c in piloto} and not chaves_sistema.ligado(config, "portal_cliente.cross_entrada.todos"):
        return False
    try:
        return "full_cross" not in fe.fluxos_do_embarcador(conn, cnpj=doc)["fluxos"]
    except ValueError:
        return False


def fluxo_pela_nota(nfe: dict, config: dict | None) -> str:
    """O cliente nao escolhe: nota XML com destinatario diferente da Fresh Log e Cross."""
    fl = cnpj_freshlog(config)
    if fl and nfe.get("origem") == ORIGEM_XML and _so_digitos(nfe.get("destinatario_doc")) != fl:
        return "cross"
    return "armazenagem"


def linhas_cross(nfe: dict, codigo_xd: str) -> dict:
    """A entrada Cross anuncia so volumes, numa linha do produto XD do embarcador."""
    volumes = nfe.get("volumes") or 1
    return {**nfe, "volumes": volumes, "itens_lista": [
        {"linha": 1, "sku": codigo_xd, "ean": "", "descricao": "Volumes Cross", "quantidade": volumes, "unidade": "VOL"}]}


def ler_nfe_entrada(conteudo: bytes, nome_arquivo: str = "") -> dict:
    """NF-e de remessa pra armazenagem (D1): aceita tpNF 0 ou 1; a
    validação de quem emitiu fica em validar_entrada."""
    nfe = ep.ler_nfe(conteudo, nome_arquivo, permitir_entrada=True)
    # Dígitos 7-20 da chave de acesso são o CNPJ de quem emitiu. Sem essa conferência, um XML
    # com <emit> do cliente e a chave de NF de OUTRA empresa passaria (a chave é única global).
    chave, emit = _so_digitos(nfe.get("chave_nfe")), _so_digitos(nfe.get("emitente_cnpj"))
    if len(chave) == 44 and emit and chave[6:20] != emit:
        raise ErroEnvio(f"{nome_arquivo or 'XML'}: a chave de acesso não corresponde ao CNPJ emitente da nota.")
    nfe["origem"] = ORIGEM_XML
    nfe["referencia"] = ""
    nfe["data_prevista"] = ""
    return nfe


def rotulo_entrada(e: dict) -> str:
    if e.get("numero_nf"):
        return f"NF {e['numero_nf']}"
    return f"Remessa {e.get('referencia') or '?'}"


def _quando_br(valor: str | None) -> str:
    if not valor:
        return ""
    try:
        return datetime.strptime(valor[:19], "%Y-%m-%d %H:%M:%S").strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return valor


def _e_caixa(unidade) -> bool:
    u = str(unidade or "").strip().upper()
    return u.startswith("CX") or u == "CAIXA"


def _criar_pendentes(conn: sqlite3.Connection, item: dict, cfg: dict, conhecidos: dict) -> None:
    """Todo SKU da nota que nao casa com o cadastro do embarcador nasce PENDENTE
    (idempotente) e entra em `conhecidos` (o pendente e ativo=0, entao a consulta
    do catalogo nao o devolve). Sem client_id valido nao cria: embarcador_id NULL
    duplicaria o produto a cada analise."""
    try:
        emb_id = int(cfg.get("client_id") or 0)
    except (TypeError, ValueError):
        emb_id = 0
    if emb_id <= 0:
        return
    # uma transacao so por nota: tudo ou nada (sem commit por SKU)
    novos = {}
    sku = ""
    try:
        for it in item.get("itens_lista") or []:
            sku = str(it.get("sku") or "").strip()
            if not sku or sku.upper() in conhecidos or sku.upper() in novos:
                continue
            # EAN/DUN que ja e de produto conhecido (outro SKU): nao cria duplicata, segue o erro "SKU nao cadastrado"
            if any(str(c or "").strip().upper() in conhecidos for c in (it.get("ean"), it.get("ean_trib"))):
                continue
            # cEANTrib de 14 digitos e DUN; ate 13 digitos e EAN (so quando o cEAN veio vazio)
            trib = it.get("ean_trib") or ""
            ean = it.get("ean") or (trib if len(trib) <= 13 else "")
            dun = trib if len(trib) == 14 and trib != ean else ""
            pid = cadprod.criar_pendente_do_xml(
                conn, emb_id, cfg.get("nome") or "",
                {"sku": sku, "ean": ean, "dun": dun, "descricao": it.get("descricao"),
                 "unidade": it.get("unidade"), "ncm": it.get("ncm")},
                str(item.get("numero_nf") or ""), commit=False)
            r = conn.execute("SELECT id, sku, ean, dun, descricao, unidade, qtd_por_caixa, cadastro_estado "
                             "FROM wms_produtos WHERE id = ?", (pid,)).fetchone()
            # so o pendente do fluxo novo entra: legado (NULL) ou NA_STOKKI inativo segue bloqueando
            if r is not None and r["cadastro_estado"] in ("PENDENTE", "PREENCHIDO", "APROVADO"):
                novos[sku.upper()] = r
        conn.commit()
    except (cadprod.ErroCadastro, sqlite3.Error) as e:
        conn.rollback()
        logger.warning("entradas: pendentes da nota nao criados (desfeito; falha em %s): %s", sku, e)
        return
    conhecidos.update(novos)


def _tabela_produtos(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wms_produtos'").fetchone())


def conferir_itens(conn: sqlite3.Connection, item: dict, cfg: dict, criar_pendentes: bool = False) -> list[dict] | None:
    """Conferência produto por produto da nota contra o cadastro (wms_produtos)
    do embarcador, uma linha por item de `itens_lista`. None = sem tabela ou
    sem como identificar o embarcador. SKU que o embarcador ainda nao tem vira
    cadastro PENDENTE (do XML) aqui mesmo quando `criar_pendentes`; `cadastrado` so e True com o produto
    pronto pro PE (legado sem estado, ou NA_STOKKI).
    Casa por SKU, EAN ou DUN (maiúsculas), como o Envio. A quantidade da nota
    na unidade CX é de caixas; em qualquer outra, de unidades -- a outra ponta
    sai de `qtd_por_caixa` (None quando o cadastro não tem)."""
    if not _tabela_produtos(conn):
        return None
    cadprod.garantir_colunas(conn)

    def _conhecidos():
        rows = ep.produtos_do_embarcador(conn, cfg)
        if rows is None:
            return None
        mapa = {}
        for r in rows:
            for k in (r["sku"], r["ean"], r["dun"]):
                if k:
                    mapa[str(k).strip().upper()] = r
        return mapa

    conhecidos = _conhecidos()
    if conhecidos is None:
        return None
    if criar_pendentes:
        _criar_pendentes(conn, item, cfg, conhecidos)
    if not conhecidos:
        return None
    saida = []
    for it in item.get("itens_lista") or []:
        prod = conhecidos.get(str(it["sku"]).strip().upper())
        qtd = float(it["quantidade"])
        qpc = float(prod["qtd_por_caixa"]) if prod is not None and prod["qtd_por_caixa"] else None
        if _e_caixa(it.get("unidade")):
            caixas, unidades = qtd, (round(qtd * qpc, 3) if qpc else None)
        else:
            caixas, unidades = (round(qtd / qpc, 2) if qpc else None), qtd
        estado = prod["cadastro_estado"] if prod is not None else None
        saida.append({"linha": it.get("linha"), "sku": it["sku"],
                      "descricao": (prod["descricao"] if prod is not None and prod["descricao"] else it.get("descricao")) or "",
                      "quantidade": qtd, "unidade": it.get("unidade") or "",
                      "cadastrado": prod is not None and cadprod.pronto_para_pe({"cadastro_estado": estado}),
                      "produto_id": prod["id"] if prod is not None else None, "cadastro_estado": estado,
                      "qtd_por_caixa": qpc, "caixas": caixas, "unidades": unidades})
    return saida


def _produtos_pendentes(conn: sqlite3.Connection, conferencia: list[dict]) -> list[dict]:
    vistos, saida = set(), []
    for c in conferencia:
        pid = c.get("produto_id")
        if c["cadastrado"] or pid is None or pid in vistos:
            continue
        vistos.add(pid)
        r = conn.execute("SELECT * FROM wms_produtos WHERE id = ?", (pid,)).fetchone()
        saida.append({"produto_id": pid, "sku": c["sku"], "descricao": c["descricao"],
                      "estado": c["cadastro_estado"], "faltando": cadprod.faltando(dict(r)) if r else []})
    return saida


def validar_entrada(conn: sqlite3.Connection, item: dict, cnpj_cliente: str, config: dict | None,
                    outras_empresas: dict[str, str] | None = None, fluxo: str = "armazenagem") -> dict:
    """{ok, erros[], avisos[], existente, conferencia, produtos_pendentes} -- as 5
    regras da spec (7.1), menos a data prevista, que só existe na confirmação.
    Produto sem cadastro pronto (PENDENTE/PREENCHIDO/APROVADO) trava; SKU novo
    gera o pendente a partir do XML (spec v2, V4 + cadastro proprio)."""
    erros, avisos = [], []
    cross = fluxo == "cross"
    emb = _so_digitos(cnpj_cliente)
    if item.get("emitente_cnpj") != emb:
        do_grupo = (outras_empresas or {}).get(item.get("emitente_cnpj"))
        if do_grupo:
            erros.append(f"Essa nota é da {do_grupo} ({formatar_documento(item['emitente_cnpj'])}). "
                         f"Troque a empresa no seletor acima e envie de novo.")
        else:
            erros.append(f"O CNPJ emitente da nota ({formatar_documento(item.get('emitente_cnpj') or '')} · "
                         f"{item.get('emitente_nome') or ''}) não é o da sua empresa.")
    existente = conn.execute("SELECT id, status, criado_em, stokki_codigo, cnpj_embarcador FROM portal_entradas WHERE chave_nfe = ?",
                             (item["chave_nfe"],)).fetchone()
    if existente and _so_digitos(existente["cnpj_embarcador"]) != emb:
        # chave já registrada por OUTRA empresa: erro genérico, sem dado da entrada alheia
        erros.append("Esta nota não pode ser anunciada por aqui. Fale com a Fresh Log.")
        existente = None
    elif existente and existente["status"] != STATUS_CANCELADO:
        erros.append(f"{rotulo_entrada(item)} já anunciada em {_quando_br(existente['criado_em'])} "
                     f"({ROTULOS_STATUS.get(existente['status'], existente['status'])}"
                     + (f", {existente['stokki_codigo']}" if existente["stokki_codigo"] else "") + ").")
    elif existente:
        avisos.append("Já esteve anunciada e foi cancelada -- será reaberta.")
    fl = cnpj_freshlog(config)
    if not cross and fl and item.get("origem") == ORIGEM_XML and _so_digitos(item.get("destinatario_doc")) != fl:
        avisos.append(f"O destinatário da nota não é a Fresh Log ({item.get('destinatario_nome') or formatar_documento(item.get('destinatario_doc') or '')}). "
                      f"Confira se é mesmo uma remessa pro galpão.")
    codigo_xd = avisar_xd = None
    if cross:
        if item.get("origem") != ORIGEM_XML:
            erros.append("Entrada Cross só aceita a nota em XML.")
        try:
            f = fe.fluxos_do_embarcador(conn, cnpj=emb)
        except ValueError as e:
            f = {"codigo_xd": None, "erro_xd": str(e)}
        codigo_xd = f["codigo_xd"]
        if not codigo_xd:
            erro_xd = f["erro_xd"] or "sem produto XD no catálogo"
            erros.append(f"{ep.MSG_XD_AUSENTE} ({erro_xd})")
            if ep.primeiro_aviso_xd_do_dia(conn, emb):
                avisar_xd = {"cnpj": emb, "erro": erro_xd}   # quem tem o e-mail (app) manda
    cfg = None
    if not cross:
        try:
            cfg = ep.config_stokki_cliente(conn, emb, config)
        except ErroEnvio as e:
            erros.append(str(e))
    conferencia = None
    produtos_pendentes = []
    if cfg is not None:
        # so a nota XML sem erro anterior escreve no cadastro (planilha tem SKU digitado; erro de
        # emitente/chave alheia nao pode deixar produto no embarcador errado)
        conferencia = conferir_itens(conn, item, cfg,
                                     criar_pendentes=not erros and item.get("origem") == ORIGEM_XML)
        if conferencia is None:
            erros.append("Nenhum produto seu está no cadastro da Fresh Log ainda. Peça o cadastro à Fresh Log antes de anunciar.")
        else:
            sem_cadastro = sorted({c["sku"] for c in conferencia if c["produto_id"] is None})
            fora = sorted({c["sku"] for c in conferencia if not c["cadastrado"] and c["produto_id"] is not None})
            produtos_pendentes = _produtos_pendentes(conn, conferencia)
            if sem_cadastro:
                erros.append(f"{len(sem_cadastro)} SKU(s) não cadastrado(s): " + ", ".join(sem_cadastro[:8])
                             + ("…" if len(sem_cadastro) > 8 else "")
                             + ". Envie o XML da nota ou peça o cadastro à Fresh Log.")
            if fora:
                erros.append(f"{len(fora)} produto(s) ainda sem cadastro pronto: " + ", ".join(fora[:8]) + ("…" if len(fora) > 8 else "")
                             + ". Complete o cadastro antes de anunciar.")
            else:
                for it, c in zip(item["itens_lista"], conferencia):
                    it["descricao"] = c["descricao"]   # a descrição do cadastro vai pro portal_entrada_itens
    if not item.get("itens_lista") and not cross:
        erros.append("A nota não tem itens (<det>) -- não dá pra anunciar o que vai chegar.")
    return {"ok": not erros, "erros": erros, "avisos": avisos, "existente": dict(existente) if existente else None,
            "conferencia": conferencia, "produtos_pendentes": produtos_pendentes,
            "fluxo": fluxo, "codigo_xd": codigo_xd, "avisar_xd": avisar_xd}


# ── Planilha de entrada ────────────────────────────────────────────────────────
# Modelo próprio: UMA LINHA POR ITEM; linhas com a mesma "Referência" formam
# uma remessa. Sem endereço/destinatário/valor: o destino é sempre o galpão.

COLUNAS_PLANILHA_ENTRADA: list[tuple[str, str, bool, tuple[str, ...], int, str]] = [
    ("referencia", "Referência (nº do pedido de compra/remessa)", True,
     ("referencia", "pedido", "remessa", "n pedido", "numero do pedido", "po", "ordem", "order"), 30, "REM-1001"),
    ("data_prevista", "Data prevista de chegada (DD/MM/AAAA)", True,
     ("data prevista", "data prevista de chegada", "chegada", "data de chegada", "previsao", "data"), 22, ""),
    ("sku", "SKU do produto", True, ("sku", "codigo", "codigo do produto", "cod produto", "produto", "ean", "gtin", "item", "cod"), 18, "NUU001FD"),
    ("quantidade", "Quantidade", True, ("quantidade", "qtd", "qtde", "qte", "quant"), 12, "10"),
    ("unidade", "Unidade (CX, UN...)", False, ("unidade", "un", "und", "embalagem"), 12, "CX"),
    ("numero_nf", "Nº da NF (opcional)", False, ("nf", "n nf", "numero nf", "numero da nf", "nota", "nota fiscal", "nfe"), 16, ""),
    ("volumes", "Volumes", False, ("volumes", "vol", "qtd volumes", "caixas"), 10, "3"),
    ("peso_kg", "Peso (kg)", False, ("peso", "peso kg", "peso (kg)", "peso bruto"), 10, "12,5"),
    ("observacoes", "Observações", False, ("observacoes", "observacao", "obs"), 30, ""),
]
_APELIDOS_ENTRADA: dict[str, str] = {}
for _c in COLUNAS_PLANILHA_ENTRADA:
    _APELIDOS_ENTRADA[ep._normalizar_texto(_c[1])] = _c[0]
    for _a in _c[3]:
        _APELIDOS_ENTRADA.setdefault(ep._normalizar_texto(_a), _c[0])
MAX_LINHAS_PLANILHA = 2000


def chave_planilha_entrada(cnpj_embarcador: str, referencia: str) -> str:
    """Chave sintética única por embarcador+referência (vai em chave_nfe só
    pra dedupe). Prefixo próprio pra nunca colidir com a de Envios."""
    ref = re.sub(r"[^A-Z0-9]+", "-", str(referencia or "").upper()).strip("-")[:40]
    digest = hashlib.sha1(f"entrada|{_so_digitos(cnpj_embarcador)}|{str(referencia or '').strip().upper()}".encode()).hexdigest()[:10]
    return f"PLANILHA-ENTRADA-{_so_digitos(cnpj_embarcador)}-{ref}-{digest}"


_MENSAGEM_CABECALHO_ENTRADA = ("Não achei o cabeçalho da planilha -- use o modelo Fresh Log de entrada (botão \"Baixar modelo\") "
                               "e mantenha a primeira linha com os nomes das colunas.")


def _achar_cabecalho_entrada(linhas: list[list]) -> tuple[int, dict[int, str]]:
    """Cabecalho da planilha de entrada: nas 15 primeiras linhas, a que mais
    parece (>= 3 colunas conhecidas). Devolve (indice da linha, {coluna: chave}).
    Propria daqui desde o merge de 22/11: a de Envio (ep._achar_cabecalho) passou
    a devolver {chave: coluna} e a aceitar o mapa guardado do cliente."""
    melhor = (0, -1, {})
    for i, linha in enumerate(linhas[:15]):
        mapa = {}
        for j, v in enumerate(linha):
            chave = _APELIDOS_ENTRADA.get(ep._normalizar_texto(v))
            if chave and chave not in mapa.values():
                mapa[j] = chave
        if len(mapa) > melhor[0]:
            melhor = (len(mapa), i, mapa)
    if melhor[0] < 3:
        raise ErroEnvio(_MENSAGEM_CABECALHO_ENTRADA)
    return melhor[1], melhor[2]


def ler_planilha_entrada(conteudo: bytes, nome: str, cnpj_embarcador: str) -> tuple[list[dict], list[dict]]:
    """(remessas, rejeitados). Cada remessa tem o MESMO formato do dict de
    ler_nfe_entrada (origem, referencia, data_prevista, itens_lista, ...)."""
    linhas = ep._abrir_planilha(conteudo, nome)
    if not linhas:
        raise ErroEnvio(f"{nome}: a planilha está vazia.")
    i_cab, mapa = _achar_cabecalho_entrada(linhas)
    faltando = [c[1] for c in COLUNAS_PLANILHA_ENTRADA if c[2] and c[0] not in mapa.values()]
    if faltando:
        raise ErroEnvio(f"{nome}: faltam colunas obrigatórias no cabeçalho: {', '.join(faltando)}. "
                        f"Baixe o modelo Fresh Log de entrada pra conferir os nomes.")
    emb = _so_digitos(cnpj_embarcador)
    hoje = date.today()
    grupos: dict[str, dict] = {}
    erros_grupo: dict[str, list[str]] = {}
    rejeitados: list[dict] = []
    total = 0
    for n, linha in enumerate(linhas[i_cab + 1:], start=i_cab + 2):
        campos = {chave: (linha[j] if j < len(linha) else None) for j, chave in mapa.items()}
        if not any(ep._celula_texto(v) for v in campos.values()):
            continue
        total += 1
        if total > MAX_LINHAS_PLANILHA:
            raise ErroEnvio(f"{nome}: a planilha tem mais de {MAX_LINHAS_PLANILHA} linhas -- divida em arquivos menores.")
        ref = ep._celula_texto(campos.get("referencia"))
        if not ref:
            rejeitados.append({"arquivo": nome, "rotulo": f"linha {n}", "linha": n, "erro": "Sem a referência da remessa."})
            continue
        chave_grupo = ref.strip().upper()
        erros = erros_grupo.setdefault(chave_grupo, [])
        sku = ep._celula_texto(campos.get("sku"))
        try:
            qtd = ep._numero_br(campos.get("quantidade"))
        except ValueError:
            qtd = None
            erros.append(f"linha {n}: quantidade inválida ({ep._celula_texto(campos.get('quantidade'))}).")
        if not sku:
            erros.append(f"linha {n}: sem SKU.")
        elif qtd is None or qtd <= 0:
            erros.append(f"linha {n}: quantidade precisa ser maior que zero.")
        data_txt = ep._celula_texto(campos.get("data_prevista"))
        try:
            data_prev = ep._data_planilha(campos.get("data_prevista"))
        except ValueError:
            data_prev = None
            erros.append(f"linha {n}: data prevista inválida ({data_txt}) -- use DD/MM/AAAA.")
        g = grupos.get(chave_grupo)
        if g is None:
            if not data_prev and not data_txt:
                erros.append("Sem a data prevista de chegada (obrigatória).")
            elif data_prev and data_prev < hoje:
                erros.append(f"Data prevista {data_prev.strftime('%d/%m/%Y')} já passou.")
            volumes = peso = None
            try:
                volumes = ep._numero_br(campos.get("volumes"))
                peso = ep._numero_br(campos.get("peso_kg"))
            except ValueError:
                erros.append("Volumes ou peso com número inválido.")
            g = grupos[chave_grupo] = {
                "chave_nfe": chave_planilha_entrada(emb, ref), "origem": ORIGEM_PLANILHA, "referencia": ref[:60],
                "numero_nf": _so_digitos(campos.get("numero_nf"))[:20], "serie": "", "emitida_em": "",
                "emitente_cnpj": emb, "emitente_nome": "", "destinatario_doc": "", "destinatario_nome": "",
                "data_prevista": data_prev.isoformat() if data_prev else "",
                "volumes": int(volumes) if volumes else 0, "peso_kg": round(peso or 0.0, 3), "valor_nf": 0.0,
                "observacoes": ep._celula_texto(campos.get("observacoes"))[:500],
                "itens_lista": [], "linhas": [], "nome_arquivo": nome,
            }
        elif data_prev and g["data_prevista"] and data_prev.isoformat() != g["data_prevista"]:
            erros.append(f"linha {n}: data prevista diferente da primeira linha da remessa {ref}.")
        g["itens_lista"].append({"linha": len(g["itens_lista"]) + 1, "sku": sku, "ean": "",
                                 "descricao": "", "quantidade": qtd or 0,
                                 "unidade": ep._celula_texto(campos.get("unidade")).upper()[:10], "valor_unitario": 0.0})
        g["linhas"].append(n)

    pedidos = []
    for chave_grupo, g in grupos.items():
        erros = erros_grupo.get(chave_grupo) or []
        if not any(i["sku"] and i["quantidade"] > 0 for i in g["itens_lista"]):
            erros.append("Nenhum item válido (SKU + quantidade).")
        if erros:
            rejeitados.append({"arquivo": nome, "rotulo": f"Remessa {g['referencia']}", "linha": g["linhas"][0] if g["linhas"] else None,
                               "erro": " ".join(dict.fromkeys(erros))})
            continue
        g["itens"] = len(g["itens_lista"])
        if not g["volumes"]:
            g["volumes"] = 1
        pedidos.append(g)
    return pedidos, rejeitados


def gerar_modelo_planilha_entrada(nome_cliente: str = "") -> bytes:
    import io
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Entradas"
    cab = Font(bold=True, color="FFFFFF")
    fundo_ob, fundo_op = PatternFill("solid", fgColor="0EA575"), PatternFill("solid", fgColor="6B7280")
    for j, (chave, rotulo, obrig, _ap, larg, _ex) in enumerate(COLUNAS_PLANILHA_ENTRADA, start=1):
        c = ws.cell(row=1, column=j, value=rotulo)
        c.font, c.fill = cab, (fundo_ob if obrig else fundo_op)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(j)].width = larg
    ws.row_dimensions[1].height = 34
    ws.freeze_panes = "A2"
    amanha = (date.today() + timedelta(days=1)).strftime("%d/%m/%Y")
    exemplos = [
        {c[0]: c[5] for c in COLUNAS_PLANILHA_ENTRADA} | {"data_prevista": amanha},
        {"referencia": "REM-1001", "sku": "SKU-B", "quantidade": "4", "unidade": "UN"},
        {"referencia": "REM-1002", "data_prevista": amanha, "sku": "NUU001FD", "quantidade": "2", "unidade": "CX", "volumes": "1"},
    ]
    for i, ex in enumerate(exemplos, start=2):
        for j, col in enumerate(COLUNAS_PLANILHA_ENTRADA, start=1):
            v = ex.get(col[0], "")
            if v != "":
                ws.cell(row=i, column=j, value=v).font = Font(italic=True, color="9CA3AF")
    wi = wb.create_sheet("Instruções")
    wi.column_dimensions["A"].width = 110
    texto = [
        f"Modelo Fresh Log de anúncio de mercadoria (Pedidos de Entrada){(' · ' + nome_cliente) if nome_cliente else ''}",
        "",
        "1. Cada LINHA é um ITEM (SKU + quantidade). Linhas com a mesma \"Referência\" formam uma remessa só.",
        "2. Colunas em verde são obrigatórias; em cinza, opcionais. Mantenha os nomes do cabeçalho (a ordem pode mudar).",
        "3. Data prevista de chegada em DD/MM/AAAA, hoje ou futura -- é ela que organiza a fila do galpão.",
        "4. SKU é o código do produto cadastrado na Fresh Log/Stokki. Quantidade maior que zero.",
        "5. Não precisa de endereço nem destinatário: a mercadoria vem sempre pro galpão da Fresh Log.",
        "6. Apague as linhas de exemplo (em cinza) antes de enviar. Limite: 2.000 linhas por arquivo.",
        "",
        "Ao subir a planilha no portal, você vê uma prévia por remessa, confirma, e o recebimento é criado na Stokki automaticamente.",
    ]
    for i, t in enumerate(texto, start=1):
        c = wi.cell(row=i, column=1, value=t)
        if i == 1:
            c.font = Font(bold=True, size=13)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── Confirmação ────────────────────────────────────────────────────────────────

def _data_prevista_valida(valor) -> str:
    try:
        d = date.fromisoformat(str(valor or ""))
    except ValueError:
        raise ErroEnvio("Informe a data prevista de chegada (AAAA-MM-DD).")
    if d < date.today():
        raise ErroEnvio(f"A data prevista {d.strftime('%d/%m/%Y')} já passou -- precisa ser hoje ou depois.")
    return d.isoformat()


def _caminho_definitivo_xml(cnpj: str, chave: str) -> Path:
    pasta = _pasta_entradas() / _so_digitos(cnpj)
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta / f"{chave}.xml"


def _caminho_definitivo_planilha(cnpj: str, nome_original: str) -> Path:
    import secrets
    pasta = _pasta_entradas() / _so_digitos(cnpj) / "planilhas"
    pasta.mkdir(parents=True, exist_ok=True)
    seguro = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(nome_original or "planilha.xlsx").name)[:80] or "planilha.xlsx"
    return pasta / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}_{seguro}"


def confirmar_entradas(conn: sqlite3.Connection, cnpj_embarcador: str, itens: list[dict], enviado_por: str,
                       config: dict | None, ao_avisar_xd=None) -> list[dict]:
    """Grava as entradas ANUNCIADO / NA_FILA a partir dos temporários da
    prévia. Revalida tudo (o catálogo pode ter mudado entre analisar e
    confirmar). Uma entrada que já existia CANCELADO é regravada na mesma
    linha (UPDATE), com os itens antigos apagados. Commit por entrada."""
    emb = _so_digitos(cnpj_embarcador)
    criados = []
    planilhas_movidas: dict[str, Path] = {}
    for item in itens:
        caminho = ep._caminho_temporario(item.get("token", ""))
        conteudo = caminho.read_bytes()
        if caminho.suffix == ".json":
            nfe = json.loads(conteudo.decode("utf-8"))
            if nfe.get("origem") != ORIGEM_PLANILHA or _so_digitos(nfe.get("emitente_cnpj")) != emb:
                raise ErroEnvio("Remessa temporária inválida -- envie a planilha de novo.")
        else:
            nfe = ler_nfe_entrada(conteudo)
        # o fluxo vem da nota, nunca do navegador (item["fluxo"] e ignorado)
        fluxo = fluxo_pela_nota(nfe, config) if cross_disponivel(conn, emb, config) else "armazenagem"
        v = validar_entrada(conn, nfe, emb, config, fluxo=fluxo)
        if v["avisar_xd"] and ao_avisar_xd:   # o marcador do dia ja foi gasto na validacao: manda o e-mail agora
            ao_avisar_xd(v["avisar_xd"])
        if not v["ok"]:
            raise ErroEnvio(f"{rotulo_entrada(nfe)}: " + " ".join(v["erros"]))
        if fluxo == "cross":
            nfe = linhas_cross(nfe, v["codigo_xd"])
            nfe["referencia"] = nfe.get("numero_nf") or nfe.get("referencia") or ""   # amarra o #PE pela NF (po da Stokki)
        data_prevista = _data_prevista_valida(item.get("data_prevista") or nfe.get("data_prevista"))

        planilha = nfe.get("origem") == ORIGEM_PLANILHA
        if planilha:
            tk = nfe.get("arquivo_token", "")
            destino = planilhas_movidas.get(tk)
            if destino is None:
                origem_plan = ep._caminho_temporario(tk)
                destino = _caminho_definitivo_planilha(emb, nfe.get("nome_arquivo") or origem_plan.name)
                destino.write_bytes(origem_plan.read_bytes())
                planilhas_movidas[tk] = destino
                try:
                    origem_plan.unlink()
                except OSError:
                    pass
        else:
            destino = _caminho_definitivo_xml(emb, nfe["chave_nfe"])
            destino.write_bytes(conteudo)
        try:
            caminho.unlink()
        except OSError:
            pass

        agora = _agora()
        campos = {
            "cnpj_embarcador": emb, "origem": nfe["origem"], "chave_nfe": nfe["chave_nfe"],
            "numero_nf": nfe.get("numero_nf") or None, "serie": nfe.get("serie") or None,
            "emitida_em": nfe.get("emitida_em") or None, "referencia": nfe.get("referencia") or None,
            "data_prevista": data_prevista, "volumes": nfe.get("volumes") or 1, "peso_kg": nfe.get("peso_kg") or 0,
            "valor_nf": nfe.get("valor_nf") or 0, "arquivo_path": str(destino.relative_to(ep._RAIZ)),
            "status": STATUS_ANUNCIADO, "stokki_status": STOKKI_NA_FILA, "stokki_id": None, "stokki_codigo": None,
            "stokki_erro": None, "stokki_tentativas": 0, "wms_recebimento_id": None,
            "observacoes": (item.get("observacoes") or nfe.get("observacoes") or "")[:500],
            "enviado_por": enviado_por, "criado_em": agora, "atualizado_em": agora,
            "cancelado_em": None, "cancelado_por": None, "chamado_id": None,
            "fluxo": "cross" if fluxo == "cross" else None,
        }
        existente = v["existente"]
        if existente:
            sets = ", ".join(f"{k} = ?" for k in campos if k != "chave_nfe")
            conn.execute(f"UPDATE portal_entradas SET {sets} WHERE id = ? AND cnpj_embarcador = ?",   # nunca troca o dono da linha
                         (*[x for k, x in campos.items() if k != "chave_nfe"], existente["id"], emb))
            entrada_id = existente["id"]
            conn.execute("DELETE FROM portal_entrada_itens WHERE entrada_id = ?", (entrada_id,))
        else:
            cols = ", ".join(campos)
            conn.execute(f"INSERT INTO portal_entradas ({cols}) VALUES ({','.join('?' * len(campos))})", tuple(campos.values()))
            entrada_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        for it in nfe.get("itens_lista") or []:
            conn.execute("INSERT INTO portal_entrada_itens (entrada_id, linha, sku, ean, descricao, quantidade, unidade) VALUES (?,?,?,?,?,?,?)",
                         (entrada_id, int(it["linha"]), str(it["sku"])[:60], str(it.get("ean") or "")[:20],
                          str(it.get("descricao") or "")[:200], float(it["quantidade"]), str(it.get("unidade") or "")[:10]))
        conn.commit()
        criados.append({"id": entrada_id, "numero_nf": nfe.get("numero_nf"), "referencia": nfe.get("referencia"),
                        "origem": nfe["origem"], "data_prevista": data_prevista, "status": STATUS_ANUNCIADO})
    return criados


# ── Listagem ───────────────────────────────────────────────────────────────────

def _tem_tabela(conn, nome: str) -> bool:
    return conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (nome,)).fetchone() is not None


def _conferencia_do_galpao(conn, recebimento_id: int | None, estado: str = "") -> list[dict]:
    """Anunciado × recebido × falta POR SKU, em UN, do wms_recebimento_itens
    ligado. Vazio sem ligação ou sem as tabelas do WMS (banco só do portal).
    `sobra` e `situacao` (OK/FALTA/SOBRA) por SKU: o portal não importa
    wms_pedidos (que faz `import wms` fora de pacote), então repete aqui os
    critérios do resumo_encerramento -- por SKU, porque o wizard soma as
    linhas do mesmo SKU. Em recebimento ainda aberto, recebido < anunciado
    não é falta (ainda está chegando)."""
    if not recebimento_id or not _tem_tabela(conn, "wms_recebimento_itens"):
        return []
    if _tem_tabela(conn, "wms_produtos"):
        sql = ("SELECT i.sku, COALESCE(p.descricao, '') AS descricao, COALESCE(p.unidade, 'UN') AS unidade, "
               "SUM(COALESCE(i.qtd_un, 0)) AS anunciado, SUM(COALESCE(i.qtd_enderecada, 0)) AS recebido, "
               "SUM(COALESCE(i.falta_un, 0)) AS falta FROM wms_recebimento_itens i LEFT JOIN wms_produtos p ON p.id = i.produto_id "
               "WHERE i.recebimento_id = ? GROUP BY i.sku ORDER BY MIN(i.linha)")
    else:
        sql = ("SELECT i.sku, '' AS descricao, 'UN' AS unidade, SUM(COALESCE(i.qtd_un, 0)) AS anunciado, "
               "SUM(COALESCE(i.qtd_enderecada, 0)) AS recebido, SUM(COALESCE(i.falta_un, 0)) AS falta "
               "FROM wms_recebimento_itens i WHERE i.recebimento_id = ? GROUP BY i.sku ORDER BY MIN(i.linha)")
    encerrado = estado in ("ENDERECADO", "DIVERGENCIA")
    saida = []
    for r in conn.execute(sql, (int(recebimento_id),)):
        anunciado, recebido, falta = round(float(r["anunciado"]), 3), round(float(r["recebido"]), 3), round(float(r["falta"]), 3)
        if falta > 0 or (encerrado and recebido < anunciado):
            situacao = "FALTA"
        elif recebido > anunciado:
            situacao = "SOBRA"
        else:
            situacao = "OK"
        saida.append({"sku": r["sku"], "descricao": r["descricao"], "unidade": r["unidade"],
                      "anunciado": anunciado, "recebido": recebido, "falta": falta,
                      "sobra": round(max(recebido - anunciado, 0), 3), "situacao": situacao})
    return saida


def _situacao_rotulo(d: dict, conferencia: list[dict]) -> str:
    """Situação da lista em linguagem de operação (spec v2, seção 3)."""
    if d["status"] == STATUS_CANCELADO:
        return "Cancelado"
    if d["stokki_status"] == STOKKI_ERRO:
        return "Stokki recusou"
    if d.get("fluxo") == "cross":
        if not d.get("conferido_em"):
            return "Aguardando chegada"
        n, m = int(d.get("volumes_contados") or 0), int(d.get("volumes") or 0)
        un = lambda x: f"{x} volume" if x == 1 else f"{x} volumes"
        return f"Recebido com divergência ({n} de {un(m)})" if n != m else f"Recebido ({un(n)})"
    if d["status"] == STATUS_DIVERGENCIA:
        falta = round(sum(c["falta"] for c in conferencia), 3)
        return f"Com divergência · falta {f'{falta:g}'.replace('.', ',')} un"
    if d["status"] == STATUS_ENDERECADO:
        return "Encerrado"
    if d["status"] == STATUS_CHEGOU:
        recebidos = sum(1 for c in conferencia if c["recebido"] > 0)
        return f"Recebendo · {recebidos} de {len(conferencia)} itens"
    if d["stokki_status"] == STOKKI_CRIADO:
        return f"Criado na Stokki · {d.get('stokki_codigo') or ''}".rstrip(" ·")
    return "Enviando pra Stokki"


def _linha(conn, r: sqlite3.Row, itens: dict[int, list[dict]]) -> dict:
    d = dict(r)
    hoje = date.today().isoformat()
    rec = None
    if d.get("wms_recebimento_id") and _tem_tabela(conn, "wms_recebimentos"):
        rec = conn.execute("SELECT * FROM wms_recebimentos WHERE id = ?", (d["wms_recebimento_id"],)).fetchone()
    conferencia = _conferencia_do_galpao(conn, d.get("wms_recebimento_id"), (rec["estado"] if rec is not None and "estado" in rec.keys() else "") or "")
    d.update({
        "rotulo": rotulo_entrada(d),
        "status_rotulo": ROTULOS_STATUS.get(d["status"], d["status"]),
        "stokki_rotulo": ROTULOS_STOKKI.get(d["stokki_status"], d["stokki_status"]),
        "criado_em_br": _quando_br(d["criado_em"]),
        "data_prevista_br": "/".join(reversed(d["data_prevista"].split("-"))) if d.get("data_prevista") else "",
        "atrasada": d["status"] == STATUS_ANUNCIADO and bool(d.get("data_prevista")) and d["data_prevista"] < hoje,
        "itens_lista": itens.get(d["id"], []),
        "conferencia": conferencia,
        "situacao_rotulo": _situacao_rotulo(d, conferencia),
        "itens_recebidos": sum(1 for c in conferencia if c["recebido"] > 0),
        "itens_total": len(conferencia),
        "lancado_pela_equipe": str(d.get("enviado_por") or "").startswith("equipe:"),
        "observacao_divergencia": (rec["observacao_divergencia"] if rec is not None and "observacao_divergencia" in rec.keys() else "") or "",
        "encerrado_em_br": _quando_br(rec["encerrado_em"]) if rec is not None and "encerrado_em" in rec.keys() else "",
        "pode_cancelar": d["status"] == STATUS_ANUNCIADO and d["stokki_status"] != STOKKI_ENVIANDO,
        "arquivo_ext": Path(d.get("arquivo_path") or "").suffix.lstrip(".").lower() or "xml",
    })
    d.pop("arquivo_path", None)
    return d


def listar_entradas(conn: sqlite3.Connection, cnpj_embarcador: str, dias: int = DIAS_LISTAGEM) -> list[dict]:
    desde = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d 00:00:00")
    emb = _so_digitos(cnpj_embarcador)
    rows = conn.execute("SELECT * FROM portal_entradas WHERE cnpj_embarcador = ? AND (criado_em >= ? OR status IN ('ANUNCIADO','CHEGOU')) "
                        "ORDER BY data_prevista, criado_em DESC, id DESC", (emb, desde)).fetchall()
    itens: dict[int, list[dict]] = {}
    if rows:
        ids = [r["id"] for r in rows]
        for it in conn.execute(f"SELECT * FROM portal_entrada_itens WHERE entrada_id IN ({','.join('?' * len(ids))}) ORDER BY entrada_id, linha", ids):
            itens.setdefault(it["entrada_id"], []).append({k: it[k] for k in ("linha", "sku", "ean", "descricao", "quantidade", "unidade")})
    return [_linha(conn, r, itens) for r in rows]


def resumo_entradas(lista: list[dict]) -> dict:
    hoje = date.today().strftime("%d/%m/%Y")
    return {
        "total": len(lista),
        "anunciados": sum(1 for e in lista if e["status"] == STATUS_ANUNCIADO),
        "atrasados": sum(1 for e in lista if e["atrasada"]),
        # "Chegaram": tudo que já está no galpão (conferindo, endereçado ou com
        # divergência) -- o nome da chave é histórico do desenho, o tile diz "no galpão"
        "chegaram_hoje": sum(1 for e in lista if e["status"] in (STATUS_CHEGOU, STATUS_ENDERECADO, STATUS_DIVERGENCIA)),
        "divergencias": sum(1 for e in lista if e["status"] == STATUS_DIVERGENCIA),
        "erros_stokki": sum(1 for e in lista if e["stokki_status"] == STOKKI_ERRO and e["status"] == STATUS_ANUNCIADO),
    }


def buscar_entrada(conn: sqlite3.Connection, entrada_id: int, cnpj_embarcador: str) -> dict | None:
    r = conn.execute("SELECT * FROM portal_entradas WHERE id = ? AND cnpj_embarcador = ?",
                     (entrada_id, _so_digitos(cnpj_embarcador))).fetchone()
    return dict(r) if r else None


def caminho_arquivo(entrada: dict) -> Path:
    return ep._RAIZ / entrada["arquivo_path"]


# ── Cancelar ───────────────────────────────────────────────────────────────────

def _chamados():
    import chamados as ch
    return ch


def _abrir_chamado_cancelamento(entrada: dict, cliente: dict, por: str, motivo: str = "") -> int | None:
    """Com o #PE já criado (ou em criação) na Stokki, ela não é cancelada
    sozinha (spec D5): abre chamado pra equipe, o mesmo desenho de
    bloqueio_area.abrir_bloqueio. O worker pode ter marcado stokki_status
    CRIADO sem ainda ter achado o #PE (o timer do WMS amarra depois) --
    nesse caso o assunto/mensagem avisam que o #PE ainda não foi
    identificado, em vez de fingir que não existe nada a cancelar. Falha
    do chat não desfaz o cancelamento no portal."""
    if entrada.get("stokki_codigo"):
        assunto = f"Cancelar recebimento {entrada['stokki_codigo']} na Stokki"
        texto_pe = f"O recebimento {entrada['stokki_codigo']} já existe na Stokki"
    else:
        assunto = f"Cancelar recebimento da {rotulo_entrada(entrada)} na Stokki (sem #PE identificado)"
        texto_pe = "O recebimento já existe na Stokki, mas o #PE ainda não foi identificado"
    try:
        ch = _chamados()
        conn_ch = ch.conectar()
        try:
            chamado = ch.criar_chamado(conn_ch, cliente, ch.ORIGEM_SISTEMA, ch.STATUS_AGUARDANDO_FL,
                                       assunto=assunto, area="entradas", pedido_ref=rotulo_entrada(entrada))
            quem = "pela equipe Fresh Log" if str(por).startswith("equipe") else "pelo cliente"
            texto_motivo = f" Motivo informado: {motivo}." if motivo else ""
            ch.mensagem_sistema(conn_ch, chamado,
                                f"{rotulo_entrada(entrada)} foi cancelada {quem} na aba Pedidos de Entrada.{texto_motivo} "
                                f"{texto_pe} e precisa ser cancelado lá à mão.")
            return chamado["id"]
        finally:
            conn_ch.close()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"entradas: não abriu chamado do cancelamento da entrada {entrada.get('id')}: {e}")
        return None


def _cancelar_envio_ligado(conn: sqlite3.Connection, entrada: dict, por: str, motivo: str) -> None:
    """Entrada Cross: o PS ligado vai pelo cancelamento que o portal ja tem (ep.aplicar_acao: na fila
    cancela na hora; ja criado vira CANCELANDO e o worker cancela na Vuupt e na Stokki)."""
    envio = ep.buscar_envio(conn, entrada["envio_id"], entrada["cnpj_embarcador"])
    if not envio or envio["status"] in (ep.STATUS_CANCELADO, ep.STATUS_CANCELANDO):
        return
    ep.aplicar_acao(conn, envio, "cancelar", {"motivo": motivo or "Entrada Cross cancelada"}, por)


def cancelar_entrada(conn: sqlite3.Connection, entrada: dict, por: str, cliente: dict, config: dict | None,
                     motivo: str = "") -> dict:
    """{aplicado, mensagem, chamado_id}. Só a partir de ANUNCIADO e nunca
    enquanto o worker está criando o #PE. O UPDATE é condicional (mesmo
    guard do `if` acima, refeito no WHERE): entre a rota ler `entrada` e
    chegar aqui, o worker pode ter marcado ENVIANDO ou sincronizar_status
    pode ter levado a CHEGOU -- sem a condição, o cancelamento aplicaria
    em cima de um estado que já mudou."""
    if entrada["status"] != STATUS_ANUNCIADO:
        raise ErroEnvio("Só uma entrada ainda anunciada (que não chegou) pode ser cancelada.")
    if entrada["stokki_status"] == STOKKI_ENVIANDO:
        raise ErroEnvio("Essa entrada está sendo criada na Stokki agora -- tente de novo em alguns instantes.")
    if entrada.get("fluxo") == "cross" and entrada.get("envio_id"):
        _cancelar_envio_ligado(conn, entrada, por, motivo)   # antes da entrada: se o PS nao puder sair, nada muda
    agora = _agora()
    obs_nova = entrada.get("observacoes") or ""
    if motivo:
        texto_motivo = f"Cancelada: {motivo}"
        obs_nova = f"{obs_nova} | {texto_motivo}" if obs_nova else texto_motivo
    cur = conn.execute("UPDATE portal_entradas SET status = ?, cancelado_em = ?, cancelado_por = ?, atualizado_em = ?, "
                       "observacoes = ? WHERE id = ? AND status = ? AND stokki_status <> ?",
                       (STATUS_CANCELADO, agora, por, agora, obs_nova, entrada["id"], STATUS_ANUNCIADO, STOKKI_ENVIANDO))
    if cur.rowcount == 0:
        conn.rollback()
        raise ErroEnvio("Essa entrada mudou de situação agora há pouco -- atualize a tela e tente de novo.")
    if entrada.get("wms_recebimento_id") and _tem_tabela(conn, "wms_recebimentos"):
        conn.execute("UPDATE wms_recebimentos SET estado = 'CANCELADO', atualizado_em = ? WHERE id = ? AND estado = 'ESPERADO' "
                     "AND NOT EXISTS (SELECT 1 FROM wms_recebimento_itens i WHERE i.recebimento_id = wms_recebimentos.id AND i.qtd_enderecada > 0)",
                     (agora, entrada["wms_recebimento_id"]))
    conn.commit()
    chamado_id = None
    # O #PE pode existir na Stokki mesmo sem status CRIADO: resultado indeterminado volta pra NA_FILA/ERRO
    # com tentativas > 0, e um crash depois do store também (revisão de segurança 23/11, B2).
    pe_pode_existir = (entrada.get("stokki_status") == STOKKI_CRIADO or int(entrada.get("stokki_tentativas") or 0) > 0
                       or bool(entrada.get("stokki_id") or entrada.get("stokki_codigo")))
    if pe_pode_existir:
        chamado_id = _abrir_chamado_cancelamento(entrada, cliente, por, motivo)
        if chamado_id:
            conn.execute("UPDATE portal_entradas SET chamado_id = ? WHERE id = ?", (chamado_id, entrada["id"]))
            conn.commit()
        if entrada.get("stokki_codigo"):
            mensagem = ("Entrada cancelada. O recebimento já existia na Stokki: a Fresh Log vai cancelá-lo lá e você acompanha pelo chat."
                        if chamado_id else "Entrada cancelada. O recebimento já existia na Stokki -- avise a Fresh Log pelo chat pra cancelar lá.")
        else:
            mensagem = ("Entrada cancelada. O recebimento estava sendo criado na Stokki (o #PE ainda não foi identificado): "
                        "a Fresh Log vai cancelá-lo lá assim que aparecer e você acompanha pelo chat."
                        if chamado_id else "Entrada cancelada. O recebimento estava sendo criado na Stokki -- avise a Fresh Log "
                        "pelo chat pra cancelar lá assim que o #PE aparecer.")
    else:
        mensagem = "Entrada cancelada -- não será criada na Stokki."
    return {"aplicado": True, "mensagem": mensagem, "chamado_id": chamado_id}


# ── Flag por cliente (D3: só o piloto) ─────────────────────────────────────────

def config_entradas_cliente(conn: sqlite3.Connection, cnpj_embarcador: str) -> dict:
    r = conn.execute("SELECT entradas_ativo FROM portal_clientes_envio WHERE cnpj = ?", (_so_digitos(cnpj_embarcador),)).fetchone()
    return {"entradas_ativo": bool(r["entradas_ativo"]) if r else False}


def definir_entradas_ativo(conn: sqlite3.Connection, cnpj_embarcador: str, ativo: bool) -> None:
    emb = _so_digitos(cnpj_embarcador)
    if not conn.execute("SELECT 1 FROM portal_clientes_envio WHERE cnpj = ?", (emb,)).fetchone():
        ep.definir_parametros_cliente(conn, emb)   # cria a linha com os padrões de Envios
    conn.execute("UPDATE portal_clientes_envio SET entradas_ativo = ?, atualizado_em = ? WHERE cnpj = ?", (int(bool(ativo)), _agora(), emb))
    conn.commit()


def entradas_ativas_para(conn: sqlite3.Connection, cnpjs: list[str]) -> bool:
    return any(config_entradas_cliente(conn, c)["entradas_ativo"] for c in cnpjs or [])


# ── Ligação com o WMS ──────────────────────────────────────────────────────────
# Quem chama: sincronizar_recebimentos_wms.rodar() (a cada 30 min, logo
# depois de registrar_recebimento) e a rota de encerrar-divergência do
# painel. As duas abrem a conexão delas (wms_pedidos.conectar) no mesmo
# dados.db; garantir_tabelas() cobre banco onde a aba nunca rodou.

def _cnpj_do_stkkc(conn, stkkc_id: str) -> str:
    if not stkkc_id or not _tem_tabela(conn, "interno"):
        return ""
    r = conn.execute("SELECT cnpj_embarcador FROM interno WHERE stkkc_id = ?", (int(stkkc_id),)).fetchone()
    return _so_digitos(r["cnpj_embarcador"]) if r else ""


def amarrar_recebimento(conn: sqlite3.Connection, recebimento_id: int, id_stokki: int, codigo: str, stkkc_id: str,
                        chave_nfe: str = "", ref_pedido: str = "") -> int | None:
    """Liga um wms_recebimentos recém-registrado à entrada do portal:
    1) por stokki_id (o worker já sabia o #PE); 2) pela chave NF-e do
    detalhe (XML, exata); 3) pela referência = Ref. do Pedido, do mesmo
    embarcador (planilha). Sem par: devolve None e não inventa nada."""
    garantir_tabelas(conn)
    e = conn.execute("SELECT id, data_prevista FROM portal_entradas WHERE stokki_id = ? AND status IN ('ANUNCIADO','CHEGOU')",
                     (int(id_stokki),)).fetchone()
    if e is None and chave_nfe:
        # AND (stokki_id IS NULL OR stokki_id = ?): a entrada pode já estar
        # ligada a OUTRO #PE (stokki_id diferente) -- a chave da NF-e sozinha
        # não pode roubar essa entrada pro #PE que está chegando agora.
        # E o #PE tem que ser do MESMO embarcador da entrada (revisão 23/11, B1); #PE de stkkc
        # desconhecido não amarra por chave.
        cnpj_pe = _cnpj_do_stkkc(conn, stkkc_id)
        e = conn.execute("SELECT id, data_prevista FROM portal_entradas WHERE chave_nfe = ? AND cnpj_embarcador = ? "
                         "AND status IN ('ANUNCIADO','CHEGOU') AND wms_recebimento_id IS NULL AND (stokki_id IS NULL OR stokki_id = ?)",
                         (chave_nfe, cnpj_pe, int(id_stokki))).fetchone() if cnpj_pe else None
    if e is None and ref_pedido:
        cnpj = _cnpj_do_stkkc(conn, stkkc_id)
        if cnpj:
            rows = conn.execute("SELECT id, data_prevista FROM portal_entradas WHERE cnpj_embarcador = ? AND (origem = 'planilha' OR fluxo = 'cross') "
                                "AND referencia = ? AND status IN ('ANUNCIADO','CHEGOU') AND wms_recebimento_id IS NULL",
                                (cnpj, str(ref_pedido).strip())).fetchall()
            if len(rows) == 1:
                e = rows[0]
            elif len(rows) > 1:
                logger.warning(f"entradas: {len(rows)} remessas com referência {ref_pedido!r} do embarcador {cnpj} -- não amarrei o #PE {id_stokki}")
    if e is None:
        return None
    agora = _agora()
    conn.execute("UPDATE wms_recebimentos SET portal_entrada_id = ?, data_prevista = ?, atualizado_em = ? WHERE id = ?",
                 (e["id"], e["data_prevista"] or "", agora, int(recebimento_id)))
    # O #PE existe na Stokki (o timer acabou de ler), entao a fila esta
    # resolvida mesmo se o worker ainda nao tinha gravado (resposta perdida).
    conn.execute("UPDATE portal_entradas SET wms_recebimento_id = ?, stokki_id = ?, stokki_codigo = ?, "
                 "stokki_status = 'CRIADO', stokki_erro = NULL, atualizado_em = ? WHERE id = ?",
                 (int(recebimento_id), int(id_stokki), codigo or f"#PE-{id_stokki}", agora, e["id"]))
    conn.commit()
    return e["id"]


def sincronizar_status(conn: sqlite3.Connection) -> int:
    """ANUNCIADO -> CHEGOU -> ENDERECADO | DIVERGENCIA, lendo o
    wms_recebimentos ligado. Só anda pra frente; CANCELADO nunca reabre.
    Um UPDATE por entrada (dados.db compartilhado)."""
    if not _tem_tabela(conn, "portal_entradas") or not _tem_tabela(conn, "wms_recebimentos"):
        return 0
    rows = conn.execute("""
        SELECT e.id, e.status, r.estado, r.situacao,
               (SELECT COALESCE(SUM(i.qtd_enderecada), 0) FROM wms_recebimento_itens i WHERE i.recebimento_id = r.id) AS enderecado
          FROM portal_entradas e JOIN wms_recebimentos r ON r.id = e.wms_recebimento_id
         WHERE e.status IN ('ANUNCIADO', 'CHEGOU')""").fetchall()
    mudou = 0
    for r in rows:
        novo = None
        if r["estado"] == "ENDERECADO":
            novo = STATUS_ENDERECADO
        elif r["estado"] == "DIVERGENCIA":
            novo = STATUS_DIVERGENCIA
        elif r["status"] == STATUS_ANUNCIADO and ("RECEB" in (r["situacao"] or "").upper() or float(r["enderecado"] or 0) > 0):
            novo = STATUS_CHEGOU
        if novo and novo != r["status"]:
            conn.execute("UPDATE portal_entradas SET status = ?, atualizado_em = ? WHERE id = ? AND status IN ('ANUNCIADO','CHEGOU')",
                         (novo, _agora(), r["id"]))
            conn.commit()
            mudou += 1
    return mudou

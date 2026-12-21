# -*- coding: utf-8 -*-
"""
nucleo/cross_entrada.py

Regra central do Cross via Pedido de Entrada (spec 2026-12-18-cross-via-pedido-entrada): o cliente
anuncia a NF do Cross como entrada (portal_entradas.fluxo='cross') ligada ao pedido de saida
(portal_envios, PS). O PS fica fora de rota enquanto a mercadoria nao foi contada no galpao
(conferido_em IS NULL). Leituras nunca levantam erro nem alteram o banco; so garantir_colunas escreve
(uso dos gravadores).
"""
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from nucleo.prontidao_stokki import codigos_base

logger = logging.getLogger("nucleo.cross_entrada")

MOTIVO_AGUARDANDO = "Cross aguardando chegada da mercadoria"

_DB_PADRAO = Path(__file__).resolve().parent.parent / "dados" / "dados.db"

_COLUNAS = {
    "fluxo": "TEXT",              # NULL = armazenagem
    "envio_id": "INTEGER",        # portal_envios.id do PS ligado
    "conferido_em": "TEXT",
    "volumes_contados": "INTEGER",
}


def garantir_colunas(conn) -> None:
    """ALTER TABLE guardado em portal_entradas (so para gravadores; leituras nao chamam)."""
    existentes = {r[1] for r in conn.execute("PRAGMA table_info(portal_entradas)")}
    for nome, tipo in _COLUNAS.items():
        if nome not in existentes:
            conn.execute(f"ALTER TABLE portal_entradas ADD COLUMN {nome} {tipo}")
    conn.commit()


def _consultar(conn, sql: str) -> list:
    """Linhas da consulta; tabela ou coluna ausente = []. Coluna `fluxo` presente e consulta falhando
    e erro de esquema/banco de verdade: avisa no log (segue [])."""
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.OperationalError as e:
        try:
            tem_fluxo = any(r[1] == "fluxo" for r in conn.execute("PRAGMA table_info(portal_entradas)"))
        except sqlite3.Error:
            tem_fluxo = False
        if tem_fluxo:
            logger.warning(f"Consulta do Cross via entrada falhou com a coluna fluxo presente (segue sem a regra): {e}")
        return []


def _numero_ps(codigo) -> int | None:
    """'#PS-123' / 'PS-123-R1' -> 123 (numero do pedido na Stokki = id_stokki); outro formato -> None."""
    for c in codigos_base(codigo):
        m = re.fullmatch(r"PS-(\d+)", c)
        if m:
            return int(m.group(1))
    return None


def _id_valido(valor) -> int | None:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def codigos_aguardando_chegada(conn) -> set[str]:
    """Codigos base dos PS de entradas Cross ainda nao conferidas e nao canceladas. O PS e achado pelas
    duas colunas (codigo_pedido e id_stokki -> 'PS-{id}'): uma delas pode estar NULL."""
    linhas = _consultar(conn, """
        SELECT v.codigo_pedido, v.id_stokki
          FROM portal_entradas e JOIN portal_envios v ON v.id = e.envio_id
         WHERE e.fluxo = 'cross' AND e.conferido_em IS NULL
           AND COALESCE(e.status, '') != 'CANCELADO'""")
    saida: set[str] = set()
    for codigo, id_stokki in linhas:
        saida.update(codigos_base(codigo))
        ident = _id_valido(id_stokki)
        if ident is not None:
            saida.add(f"PS-{ident}")
    return saida


def ids_stokki_via_entrada(conn) -> set[int]:
    """Numero Stokki do PS de toda entrada Cross (conferida ou nao), por id_stokki ou pelo numero do
    codigo_pedido. Valor ruim pula so a propria linha."""
    linhas = _consultar(conn, """
        SELECT v.id_stokki, v.codigo_pedido
          FROM portal_entradas e JOIN portal_envios v ON v.id = e.envio_id
         WHERE e.fluxo = 'cross'""")
    saida: set[int] = set()
    for id_stokki, codigo in linhas:
        for ident in (_id_valido(id_stokki), _numero_ps(codigo)):
            if ident is not None:
                saida.add(ident)
    return saida


def recebimento_e_cross(conn, recebimento_id) -> bool:
    """O recebimento (wms_recebimentos.id) esta amarrado a uma entrada Cross nao cancelada
    (portal_entradas.wms_recebimento_id, gravado por entradas.amarrar_recebimento). Sem tabela/coluna: False."""
    rid = _id_valido(recebimento_id)
    if rid is None:
        return False
    return bool(_consultar(conn, f"""
        SELECT 1 FROM portal_entradas
         WHERE wms_recebimento_id = {rid} AND fluxo = 'cross' AND COALESCE(status, '') != 'CANCELADO'
         LIMIT 1"""))


def situacao_conferencia(conn, recebimento_id) -> dict | None:
    """Entrada Cross do recebimento: {entrada_id, codigo_pedido, volumes_nf, volumes_contados, conferido_em}.
    Nao e Cross / sem tabela: None."""
    rid = _id_valido(recebimento_id)
    if rid is None:
        return None
    linhas = _consultar(conn, f"""
        SELECT e.id, v.codigo_pedido, e.volumes, e.volumes_contados, e.conferido_em
          FROM portal_entradas e LEFT JOIN portal_envios v ON v.id = e.envio_id
         WHERE e.wms_recebimento_id = {rid} AND e.fluxo = 'cross' AND COALESCE(e.status, '') != 'CANCELADO'
         ORDER BY e.id LIMIT 1""")
    if not linhas:
        return None
    return dict(zip(("entrada_id", "codigo_pedido", "volumes_nf", "volumes_contados", "conferido_em"), tuple(linhas[0])))


def gravar_volumes_contados(conn, recebimento_id, volumes) -> None:
    """Guarda a contagem ANTES de etiquetar (sem conferido_em): se a etiqueta falhar, o proximo encerrar recupera."""
    s = situacao_conferencia(conn, recebimento_id)
    if s and s["conferido_em"] is None:
        conn.execute("UPDATE portal_entradas SET volumes_contados = ? WHERE id = ? AND conferido_em IS NULL",
                     (int(volumes), s["entrada_id"]))
        conn.commit()


def marcar_conferido(conn, recebimento_id, volumes) -> dict | None:
    """Grava conferido_em e volumes_contados na entrada Cross do recebimento (libera o PS para a rota).
    Idempotente: se ja estava conferida devolve o gravado sem regravar, com `primeira_vez` False.
    Nao e Cross (ou sem tabela/coluna): None."""
    rid = _id_valido(recebimento_id)
    vol = _id_valido(volumes)
    if rid is None or vol is None:
        return None
    s = situacao_conferencia(conn, rid)
    if not s:
        return None
    primeira = False
    if s["conferido_em"] is None:
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute("UPDATE portal_entradas SET conferido_em = ?, volumes_contados = ? "
                           "WHERE id = ? AND conferido_em IS NULL", (agora, vol, s["entrada_id"]))
        conn.commit()
        primeira = cur.rowcount == 1   # encerrar concorrente: so quem gravou e a "primeira vez"
    if not primeira:   # ja conferida (ou perdeu a corrida): devolve o que ficou gravado
        s = situacao_conferencia(conn, rid)
    return {"entrada_id": s["entrada_id"], "codigo_pedido": s["codigo_pedido"], "volumes_nf": s["volumes_nf"],
            "volumes_contados": vol if primeira else s["volumes_contados"], "primeira_vez": primeira}


def esta_aguardando(codigo: str | None, aguardando: set[str]) -> bool:
    """Codigo combinado ('#PS-1, #PS-2') ou reentrega: basta um base na lista."""
    return bool(aguardando) and any(c in aguardando for c in codigos_base(codigo))


def separar_aguardando(itens: list[dict], aguardando: set[str],
                       chave: str = "codigo") -> tuple[list[dict], list[dict]]:
    """(livres, barrados); barrado ganha 'motivo'."""
    livres: list[dict] = []
    barrados: list[dict] = []
    for item in itens:
        if esta_aguardando(item.get(chave), aguardando):
            barrados.append({**item, "motivo": MOTIVO_AGUARDANDO})
        else:
            livres.append(item)
    return livres, barrados


def _carregar(funcao, db_path: Path | None) -> set:
    caminho = Path(db_path) if db_path else _DB_PADRAO
    try:
        conn = sqlite3.connect(f"file:{caminho.as_posix()}?mode=ro", uri=True)
        try:
            return funcao(conn)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 - leitura de apoio, nunca derruba quem chama
        logger.warning(f"Falha ao ler o Cross via entrada (segue sem a regra): {e}")
        return set()


def carregar_aguardando_chegada(db_path: Path | None = None) -> set[str]:
    return _carregar(codigos_aguardando_chegada, db_path)


def carregar_ids_stokki_via_entrada(db_path: Path | None = None) -> set[int]:
    return _carregar(ids_stokki_via_entrada, db_path)

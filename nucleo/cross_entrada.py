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
import sqlite3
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
    """Linhas da consulta; tabela ou coluna ausente = []."""
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.OperationalError:
        return []


def codigos_aguardando_chegada(conn) -> set[str]:
    """Codigos base dos PS de entradas Cross ainda nao conferidas e nao canceladas."""
    linhas = _consultar(conn, """
        SELECT v.codigo_pedido
          FROM portal_entradas e JOIN portal_envios v ON v.id = e.envio_id
         WHERE e.fluxo = 'cross' AND e.conferido_em IS NULL
           AND COALESCE(e.status, '') != 'CANCELADO'""")
    return {c for (codigo,) in linhas for c in codigos_base(codigo)}


def ids_stokki_via_entrada(conn) -> set[int]:
    """id_stokki do PS de toda entrada Cross (conferida ou nao)."""
    linhas = _consultar(conn, """
        SELECT v.id_stokki
          FROM portal_entradas e JOIN portal_envios v ON v.id = e.envio_id
         WHERE e.fluxo = 'cross' AND v.id_stokki IS NOT NULL""")
    return {int(i) for (i,) in linhas}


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

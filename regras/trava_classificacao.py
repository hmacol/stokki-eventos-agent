# -*- coding: utf-8 -*-
"""
regras/trava_classificacao.py

Trava de classificacao (26/12, Hugo): pedido de entrega cujo destinatario e CNPJ sem
classificacao (nem planilha BD_CLIENTES, nem ajuste manual) nao entra em rota, automatica
ou manual, ate alguem definir o nivel. CPF e nivel 1 direto e nunca e retido.

A parada de um rascunho nao guarda o documento do cliente: quem ve o servico inteiro
(pool da tela e rodadas) usa separar(), que anota os retidos em pedidos_sem_classificacao;
os caminhos manuais conferem a parada ali (retidos/recusar). O documento e reconferido
na hora, entao classificar libera sem esperar nova leitura do pool.

Sem planilha carregada ninguem e retido: senao um caminho errado no config travaria todo CNPJ.
"""
import logging
import sqlite3
from pathlib import Path

from nucleo.normalizacao import normalizar_codigo
from regras import complexidade_entrega as ce

logger = logging.getLogger("regras.trava_classificacao")

DB_PATH = Path(__file__).parent.parent / "dados" / "dados.db"

COMO_LIBERAR = ("Classifique em Cadastros > Clientes ou no botão direito do pedido no Planejamento "
                "(Nível / horário de atendimento).")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pedidos_sem_classificacao (
    service_id INTEGER PRIMARY KEY,
    codigo     TEXT NOT NULL,
    documento  TEXT NOT NULL,
    nome       TEXT NOT NULL
)
"""


def pendente(documento: str, mapa: dict, ajustes: dict) -> bool:
    if not mapa:
        return False
    doc = ce._so_digitos(documento)
    return ce.classificar_nivel(doc, mapa)[2] and doc not in ajustes


def _conectar(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    return conn


def separar(servicos: list[dict], mapa: dict, ajustes: dict, db_path=None) -> tuple[list[dict], list[dict]]:
    """(livres, retidos) entre servicos da Vuupt/pool (com customer), atualizando o registro
    de quem esta retido."""
    livres, presos, linhas = [], [], []
    for s in servicos:
        cliente = s.get("customer") or {}
        if pendente(cliente.get("code", ""), mapa, ajustes):
            presos.append(s)
            linhas.append((s["id"], normalizar_codigo(s.get("code")) or "",
                           ce._so_digitos(cliente.get("code")), cliente.get("name") or ""))
        else:
            livres.append(s)
    try:
        conn = _conectar(db_path)
        try:
            with conn:
                conn.executemany("DELETE FROM pedidos_sem_classificacao WHERE service_id = ?",
                                 [(s["id"],) for s in livres])
                conn.executemany("INSERT OR REPLACE INTO pedidos_sem_classificacao VALUES (?, ?, ?, ?)", linhas)
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"Falha ao registrar pedidos sem classificacao: {e}")
    return livres, presos


def retidos(paradas: list[dict], config, db_path=None) -> list[dict]:
    """Paradas (service_id/codigo) ainda retidas, com `documento` e `nome` do cliente.
    `config` e o dict ou a funcao que o carrega (so chamada se houver retido no registro).
    Falha de leitura nao retem ninguem (so loga)."""
    try:
        conn = _conectar(db_path)
        try:
            registro = [dict(r) for r in conn.execute("SELECT * FROM pedidos_sem_classificacao")]
        finally:
            conn.close()
        por_id = {r["service_id"]: r for r in registro}
        por_codigo = {r["codigo"]: r for r in registro if r["codigo"]}
        achados = []
        for p in paradas:
            linha = por_id.get(p.get("service_id")) or por_codigo.get(normalizar_codigo(p.get("codigo")))
            if linha:
                achados.append({**p, "documento": linha["documento"], "nome": linha["nome"]})
        if not achados:
            return []
        if callable(config):
            config = config()
        mapa = ce.carregar_niveis((config or {}).get("complexidade_entrega", {}).get("planilha", ""))
        ajustes = ce.carregar_ajustes_manuais()
        return [p for p in achados if pendente(p["documento"], mapa, ajustes)]
    except Exception as e:  # noqa: BLE001 - planilha/banco fora do ar nao pode parar a operacao
        logger.error(f"Falha ao conferir a classificacao dos clientes (nada foi retido): {e}")
        return []


def descrever(itens: list[dict]) -> str:
    """'PS-1 (Mercado Novo), PS-2 (...)' dos retidos (parada ou servico)."""
    partes = []
    for p in itens:
        codigo = str(p.get("codigo") or p.get("code") or "").lstrip("#")
        nome = p.get("nome") or (p.get("customer") or {}).get("name") or "cliente sem nome"
        partes.append(f"{codigo} ({nome})")
    texto = ", ".join(partes[:5])
    return texto + (f" e mais {len(partes) - 5}" if len(partes) > 5 else "")


def recusar(paradas: list[dict], config, db_path=None) -> None:
    presos = retidos(paradas, config, db_path)
    if presos:
        raise ValueError(f"Cliente (CNPJ) sem classificação: {descrever(presos)}. {COMO_LIBERAR}")

# -*- coding: utf-8 -*-
"""
agente_logistica/consulta.py

Leituras da tela "Entregas na data": lista de pedidos, contagem por situacao, percentual
entregue na data e hora da ultima apuracao. So faz SELECT nas tabelas do agente.
"""
import sqlite3
from datetime import date, timedelta

ORDEM_SITUACAO = ("ATRASADO", "EM_RISCO", "NO_PRAZO", "SEM_DATA")
# Atrasado antigo: a data devida passou ha mais que isso. Na tela fica numa aba propria, pra nao esconder os recentes
# (26/12/2026: 173 dos 296 atrasados eram pedidos que a Stokki listava como abertos havia mais de um mes).
DIAS_ATRASADO_ANTIGO = 30
_ANTIGO = "s.situacao = 'ATRASADO' AND s.data_vigente < ?"


def _corte_antigo(hoje: date) -> str:
    return (hoje - timedelta(days=DIAS_ATRASADO_ANTIGO)).isoformat()


def listar(conn: sqlite3.Connection, filtros: dict | None = None, hoje: date | None = None) -> list[dict]:
    """Pedidos abertos; sem o filtro `situacao`, so os ATRASADO e EM_RISCO. Filtro vazio e ignorado.
    `antigos` (com `hoje`): True traz so os atrasados antigos, False tira eles; sem a chave vem tudo."""
    filtros = filtros or {}
    situacoes = [filtros["situacao"]] if filtros.get("situacao") else list(ORDEM_SITUACAO[:2])
    onde = [f"s.situacao IN ({', '.join('?' * len(situacoes))})"]
    valores = list(situacoes)
    for filtro, coluna in (("regiao", "s.regiao"), ("data", "s.data_vigente")):
        if filtros.get(filtro):
            onde.append(f"{coluna} = ?")
            valores.append(filtros[filtro])
    if filtros.get("so_sensiveis"):
        onde.append("s.sensivel = 1")
    if filtros.get("antigos") is not None:
        onde.append(_ANTIGO if filtros["antigos"] else f"NOT ({_ANTIGO})")
        valores.append(_corte_antigo(hoje))
    ordem = " ".join(f"WHEN '{nivel}' THEN {i}" for i, nivel in enumerate(ORDEM_SITUACAO))
    cursor = conn.execute(
        "SELECT s.*, d.data_original, d.retroativa, d.entrada_em FROM agente_situacoes s "
        "LEFT JOIN agente_datas_devidas d ON d.codigo_base = s.codigo_base "
        f"WHERE {' AND '.join(onde)} "
        f"ORDER BY CASE s.situacao {ordem} END, s.sensivel DESC, s.data_vigente, s.codigo_base", valores)
    itens = [dict(r) for r in cursor]
    # busca de texto no Python: o LIKE do SQLite so ignora maiuscula sem acento e trata % e _ como curinga
    for filtro, colunas in (("embarcador", ("embarcador_nome",)),
                            ("q", ("codigo_base", "codigo_ativo", "destinatario_nome"))):
        texto = (filtros.get(filtro) or "").casefold()
        if texto:
            itens = [i for i in itens if any(texto in (i[c] or "").casefold() for c in colunas)]
    return itens


def contar(conn: sqlite3.Connection, hoje: date | None = None) -> dict:
    """Com `hoje`, os atrasados antigos saem de ATRASADO e sao contados em ATRASADO_ANTIGO."""
    contagem = dict.fromkeys(ORDEM_SITUACAO, 0)
    contagem["sensiveis_em_risco"] = contagem["ATRASADO_ANTIGO"] = 0
    for nivel, total, sensiveis, antigos in conn.execute(
            f"SELECT s.situacao, COUNT(*), SUM(s.sensivel), SUM({_ANTIGO}) FROM agente_situacoes s GROUP BY s.situacao",
            (_corte_antigo(hoje) if hoje else "",)):   # sem `hoje` nenhuma data e menor que o corte vazio
        contagem[nivel] = total - antigos
        contagem["ATRASADO_ANTIGO"] += antigos
        if nivel == "EM_RISCO":
            contagem["sensiveis_em_risco"] = sensiveis
    return contagem


def indicador(conn: sqlite3.Connection, hoje: date) -> dict:
    """% entregue na data nos 7 dias ate ontem. Cada percentual tem a sua base: os pedidos com aquela data
    (original ou vigente) na janela. Ainda aberto conta como falha."""
    def contas(data: str) -> tuple[int, int]:
        return conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(f.na_{data}), 0) "
            "FROM agente_datas_devidas d LEFT JOIN agente_desfechos f ON f.codigo_base = d.codigo_base "
            f"WHERE d.{data} BETWEEN ? AND ? AND d.retroativa = 0 "
            "AND (f.desfecho IS NULL OR f.desfecho NOT IN ('CANCELADO', 'RETIRADO', 'SEM_REGISTRO'))",
            ((hoje - timedelta(days=7)).isoformat(), (hoje - timedelta(days=1)).isoformat())).fetchone()

    def pct(n: int, base: int) -> int | None:
        return (200 * n + base) // (2 * base) if base else None   # meio arredonda para cima

    base, na_original = contas("data_original")
    base_vigente, na_vigente = contas("data_vigente")
    return {"base": base, "base_vigente": base_vigente, "na_original": na_original, "na_vigente": na_vigente,
            "pct_original": pct(na_original, base), "pct_vigente": pct(na_vigente, base_vigente)}


def ultima_apuracao(conn: sqlite3.Connection) -> str | None:
    return conn.execute("SELECT MAX(atualizado_em) FROM agente_situacoes").fetchone()[0]

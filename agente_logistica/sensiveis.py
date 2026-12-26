# -*- coding: utf-8 -*-
"""
agente_logistica/sensiveis.py

Marca de cliente sensivel (embarcador ou destinatario) e sugestoes de marca.
So escreve em clientes_sensiveis e clientes_sensiveis_sugestoes; cada escrita faz commit.
"""
import re
import sqlite3

from agente_logistica.banco import agora_txt

EMBARCADOR, DESTINATARIO = "EMBARCADOR", "DESTINATARIO"
SINAIS = ("SEGUNDA_TENTATIVA", "CHAMADO", "JANELA")
# Vira o motivo da marca quando a sugestao e aceita sem motivo (texto lido pela equipe).
ROTULOS = {
    "SEGUNDA_TENTATIVA": "segunda tentativa de entrega",
    "CHAMADO": "abriu chamado",
    "JANELA": "janela de recebimento restrita",
}


class ErroSensivel(ValueError):
    pass


def chave_documento(doc) -> str:
    """So digitos, sem zeros a esquerda ("" se vazio): o mesmo CNPJ casa em qualquer formato."""
    return re.sub(r"\D", "", str(doc or "")).lstrip("0")


def marcar(conn: sqlite3.Connection, tipo: str, documento, nome: str, motivo: str, por: str) -> int:
    chave = chave_documento(documento)
    motivo = (motivo or "").strip()
    if not motivo:
        raise ErroSensivel("Informe o motivo da marca.")
    if not chave:
        raise ErroSensivel("Documento do cliente sem numeros.")
    conn.execute(
        "INSERT INTO clientes_sensiveis (tipo, documento, nome, motivo, marcado_por, marcado_em) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(tipo, documento) DO UPDATE SET nome = excluded.nome, motivo = excluded.motivo, "
        "ativo = 1, marcado_por = excluded.marcado_por, marcado_em = excluded.marcado_em, "
        "desmarcado_por = NULL, desmarcado_em = NULL",
        (tipo, chave, nome, motivo, por, agora_txt()))
    id_ = conn.execute("SELECT id FROM clientes_sensiveis WHERE tipo = ? AND documento = ?",
                       (tipo, chave)).fetchone()[0]
    conn.commit()
    return id_


def desmarcar(conn: sqlite3.Connection, id_: int, por: str) -> None:
    conn.execute("UPDATE clientes_sensiveis SET ativo = 0, desmarcado_por = ?, desmarcado_em = ? "
                 "WHERE id = ? AND ativo = 1", (por, agora_txt(), id_))
    conn.commit()


def listar(conn: sqlite3.Connection, so_ativos: bool = True) -> list[dict]:
    filtro = "WHERE ativo = 1 " if so_ativos else ""
    return [dict(r) for r in conn.execute(f"SELECT * FROM clientes_sensiveis {filtro}ORDER BY nome, id")]


def ativos(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    return {(r["tipo"], r["documento"]) for r in listar(conn)}


def eh_sensivel(ativos_: set, destinatario_doc, embarcador_doc) -> bool:
    return ((DESTINATARIO, chave_documento(destinatario_doc)) in ativos_
            or (EMBARCADOR, chave_documento(embarcador_doc)) in ativos_)


def sugerir(conn: sqlite3.Connection, tipo: str, documento, nome: str, sinal: str, codigo: str) -> bool:
    """True se criou. Uma por (cliente, sinal): a dispensada nao volta."""
    chave = chave_documento(documento)
    if not chave or (tipo, chave) in ativos(conn):
        return False
    criou = conn.execute(
        "INSERT INTO clientes_sensiveis_sugestoes (tipo, documento, nome, sinal, codigo, criado_em) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(tipo, documento, sinal) DO NOTHING",
        (tipo, chave, nome, sinal, codigo, agora_txt())).rowcount == 1
    conn.commit()
    return criou


def listar_sugestoes(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM clientes_sensiveis_sugestoes WHERE status = 'PENDENTE' ORDER BY criado_em, id")]


def decidir_sugestao(conn: sqlite3.Connection, id_: int, aceitar: bool, por: str,
                     motivo: str = "") -> None:
    s = conn.execute("SELECT * FROM clientes_sensiveis_sugestoes WHERE id = ? AND status = 'PENDENTE'",
                     (id_,)).fetchone()
    if s is None:
        raise ErroSensivel("Sugestao nao encontrada ou ja decidida.")
    if aceitar:
        marcar(conn, s["tipo"], s["documento"], s["nome"], (motivo or "").strip() or ROTULOS[s["sinal"]], por)
    conn.execute("UPDATE clientes_sensiveis_sugestoes SET status = ?, decidido_por = ?, decidido_em = ? "
                 "WHERE id = ?", ("ACEITA" if aceitar else "DISPENSADA", por, agora_txt(), id_))
    conn.commit()

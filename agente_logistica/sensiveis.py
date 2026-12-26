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


def _validar_tipo(tipo: str) -> None:
    if tipo not in (EMBARCADOR, DESTINATARIO):
        raise ErroSensivel(f"Tipo de cliente inválido: {tipo}")


def _ja_marcado(conn: sqlite3.Connection, tipo: str, chave: str) -> bool:
    return conn.execute("SELECT 1 FROM clientes_sensiveis WHERE tipo = ? AND documento = ? AND ativo = 1",
                        (tipo, chave)).fetchone() is not None


def marcar(conn: sqlite3.Connection, tipo: str, documento, nome: str, motivo: str, por: str) -> int:
    with conn:
        return _gravar_marca(conn, tipo, documento, nome, motivo, por)


def _gravar_marca(conn: sqlite3.Connection, tipo: str, documento, nome: str, motivo: str, por: str) -> int:
    """A escrita de `marcar`, sem commit (quem chama controla a transacao)."""
    _validar_tipo(tipo)
    chave = chave_documento(documento)
    motivo = (motivo or "").strip()
    if not motivo:
        raise ErroSensivel("Informe o motivo da marca.")
    if not chave:
        raise ErroSensivel("Documento do cliente sem números.")
    conn.execute(
        "INSERT INTO clientes_sensiveis (tipo, documento, nome, motivo, marcado_por, marcado_em) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(tipo, documento) DO UPDATE SET nome = excluded.nome, motivo = excluded.motivo, "
        "ativo = 1, marcado_por = excluded.marcado_por, marcado_em = excluded.marcado_em, "
        "desmarcado_por = NULL, desmarcado_em = NULL",
        (tipo, chave, nome, motivo, por, agora_txt()))
    return conn.execute("SELECT id FROM clientes_sensiveis WHERE tipo = ? AND documento = ?",
                        (tipo, chave)).fetchone()[0]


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
    _validar_tipo(tipo)
    if sinal not in SINAIS:
        raise ErroSensivel(f"Sinal inválido: {sinal}")
    chave = chave_documento(documento)
    # So leitura quando nada muda: roda por pedido a cada 15 min e nao pode travar o banco.
    if not chave or _ja_marcado(conn, tipo, chave) or conn.execute(
            "SELECT 1 FROM clientes_sensiveis_sugestoes WHERE tipo = ? AND documento = ? AND sinal = ?",
            (tipo, chave, sinal)).fetchone():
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
    with conn:  # um commit para as duas escritas; erro desfaz tudo
        # Reivindica a linha antes de marcar: duas pessoas nao decidem a mesma sugestao.
        if conn.execute(
                "UPDATE clientes_sensiveis_sugestoes SET status = ?, decidido_por = ?, decidido_em = ? "
                "WHERE id = ? AND status = 'PENDENTE'",
                ("ACEITA" if aceitar else "DISPENSADA", por, agora_txt(), id_)).rowcount != 1:
            raise ErroSensivel("Sugestão não encontrada ou já decidida.")
        if not aceitar:
            return
        s = conn.execute("SELECT * FROM clientes_sensiveis_sugestoes WHERE id = ?", (id_,)).fetchone()
        motivo = (motivo or "").strip()
        # Sem motivo novo, nao troca o que uma pessoa escreveu na marca ja ativa.
        if motivo or not _ja_marcado(conn, s["tipo"], s["documento"]):
            _gravar_marca(conn, s["tipo"], s["documento"], s["nome"], motivo or ROTULOS[s["sinal"]], por)

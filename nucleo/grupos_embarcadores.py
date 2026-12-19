# -*- coding: utf-8 -*-
"""
grupos_embarcadores.py

Grupo do WhatsApp de cada embarcador (aviso de espera do motorista no cliente): sugere
um grupo pelo nome do embarcador e guarda o vinculo CONFIRMADO pela equipe em
embarcadores_grupos_whatsapp. Nada grava sem confirmacao. Grupos de motorista
("FRESHLOG +"/"FRESH +") ficam fora das opcoes. Gateway sempre injetavel.
"""
import re
import sqlite3
import unicodedata

import integracao_openwa
from nucleo import banco

_PREFIXOS_MOTORISTA = ("FRESHLOG +", "FRESH +")

_DDL = """
CREATE TABLE IF NOT EXISTS embarcadores_grupos_whatsapp (
    sender_id      INTEGER PRIMARY KEY,
    grupo_id       TEXT NOT NULL,
    grupo_nome     TEXT,
    confirmado_por TEXT,
    confirmado_em  TEXT
)
"""


def garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.execute(_DDL)
    conn.commit()


def _sem_acento(texto) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto or "")) if not unicodedata.combining(c)).upper()


def _de_motorista(nome) -> bool:
    maiusculo = str(nome or "").strip().upper()
    return any(maiusculo.startswith(p) for p in _PREFIXOS_MOTORISTA)


def grupo_do_embarcador(conn: sqlite3.Connection, sender_id: int | None) -> dict | None:
    if sender_id is None:
        return None
    garantir_tabela(conn)
    r = conn.execute("SELECT grupo_id, grupo_nome FROM embarcadores_grupos_whatsapp WHERE sender_id = ?",
                     (int(sender_id),)).fetchone()
    return {"grupo_id": r[0], "grupo_nome": r[1]} if r else None


def contato_do_embarcador(conn: sqlite3.Connection, sender_id: int | None) -> dict:
    """Nome (apelido, senao nome do remetente) e e-mails (campo multivalorado de `interno`)."""
    if sender_id is None:
        return {"nome": "", "emails": []}
    r = conn.execute("SELECT apelido, nome_remetente, email FROM interno WHERE sender_id = ? LIMIT 1",
                     (int(sender_id),)).fetchone()
    if not r:
        return {"nome": "", "emails": []}
    emails = [e.strip() for e in re.split(r"[,;\t]+", str(r[2] or "")) if e.strip() and "@" in e]
    return {"nome": r[0] or r[1] or "", "emails": emails}


def _sugestoes(nome: str, grupos: list[dict]) -> list[dict]:
    completo = _sem_acento(nome).strip()
    primeira = next((p for p in re.split(r"[^A-Z0-9]+", completo) if len(p) >= 4), "")
    achados = []
    for g in grupos:
        alvo = _sem_acento(g["grupo_nome"])
        if (completo and completo in alvo) or (primeira and primeira in alvo):
            achados.append(g)
    return achados


def listar(conn: sqlite3.Connection, cfg_openwa: dict, *, listar_grupos=integracao_openwa.listar_grupos) -> dict:
    """Embarcadores (linhas de `interno` com sender_id) com o grupo confirmado e sugestoes. Nao grava nada."""
    lista = listar_grupos(cfg_openwa)
    if lista is None:
        return {"erro": "Gateway do WhatsApp indisponivel: nao foi possivel ler os grupos.",
                "grupos": [], "embarcadores": []}
    grupos = [{"grupo_id": g["id"], "grupo_nome": g.get("name") or ""} for g in lista
              if isinstance(g, dict) and g.get("id") and not _de_motorista(g.get("name"))]
    grupos.sort(key=lambda g: _sem_acento(g["grupo_nome"]))
    embarcadores, vistos = [], set()
    for r in conn.execute("SELECT sender_id, cnpj_embarcador, apelido, nome_remetente FROM interno "
                          "WHERE sender_id IS NOT NULL ORDER BY sender_id"):
        sid = int(r[0])
        if sid in vistos:
            continue
        vistos.add(sid)
        nome = r[2] or r[3] or f"Remetente {sid}"
        embarcadores.append({"sender_id": sid, "cnpj": r[1], "nome": nome,
                             "grupo": grupo_do_embarcador(conn, sid), "sugestoes": _sugestoes(nome, grupos)})
    return {"erro": None, "grupos": grupos, "embarcadores": embarcadores}


def confirmar(conn: sqlite3.Connection, sender_id: int, grupo_id: str, grupo_nome: str, usuario: str) -> None:
    """Grava (ou troca) o grupo confirmado do embarcador. grupo_id vazio remove o vinculo."""
    garantir_tabela(conn)
    if not grupo_id:
        conn.execute("DELETE FROM embarcadores_grupos_whatsapp WHERE sender_id = ?", (int(sender_id),))
    else:
        conn.execute(
            "INSERT INTO embarcadores_grupos_whatsapp (sender_id, grupo_id, grupo_nome, confirmado_por, confirmado_em) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(sender_id) DO UPDATE SET grupo_id = excluded.grupo_id, "
            "grupo_nome = excluded.grupo_nome, confirmado_por = excluded.confirmado_por, "
            "confirmado_em = excluded.confirmado_em",
            (int(sender_id), grupo_id, grupo_nome, usuario, banco.agora()))
    conn.commit()

# -*- coding: utf-8 -*-
"""
casos_whatsapp.py

Base de estado do agente do assistente de WhatsApp (26/12/2026): o caso (parada com problema,
pergunta interna de motorista ou demanda de embarcador), o que aconteceu nele, os lembretes e o
gasto do dia com a IA. NAO usa IA e NAO envia nada. Tabelas assistente_*; datas no formato de
espera_cliente._txt. Quem grava comita: nao chamar com transacao aberta.
"""
import json
from datetime import date, datetime, timedelta

from nucleo import espera_cliente as ec, tempos_assistente as tempos

TIPOS = ("PARADA", "INTERNO", "EMBARCADOR")
SITUACOES = ("ABERTO", "AGUARDANDO_EMBARCADOR", "AGUARDANDO_EQUIPE", "ENCERRADO")
PAPEIS = ("MOTORISTA", "EMBARCADOR", "EQUIPE", "OUTRO", "ASSISTENTE")
EVENTOS = ("MENSAGEM", "GATILHO", "CONSULTA", "ACAO", "RECUSA", "NOTA", "ERRO", "POSSIVEL_RESPOSTA")

# Colunas que `atualizar` aceita (estado do caso).
_ESTADO = frozenset((
    "grupo_embarcador_id", "agent_id", "rota_id", "parada_id", "codigo", "sender_id", "assunto", "situacao",
    "relogio", "primeiro_aviso_em", "cobrancas", "ultima_cobranca_em", "aguardar_ate", "equipe_assumiu",
    "pendente_informar_embarcador", "simulado", "desfecho", "atualizado_em", "encerrado_em"))

_DDL = """
CREATE TABLE IF NOT EXISTS assistente_casos (
    id                           INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo                         TEXT NOT NULL,
    grupo_id                     TEXT NOT NULL,
    grupo_embarcador_id          TEXT,
    agent_id                     INTEGER,
    rota_id                      INTEGER,
    parada_id                    INTEGER,
    codigo                       TEXT,
    sender_id                    INTEGER,
    assunto                      TEXT NOT NULL,
    situacao                     TEXT NOT NULL DEFAULT 'ABERTO',
    relogio                      TEXT,
    primeiro_aviso_em            TEXT,
    cobrancas                    INTEGER NOT NULL DEFAULT 0,
    ultima_cobranca_em           TEXT,
    aguardar_ate                 TEXT,
    equipe_assumiu               INTEGER NOT NULL DEFAULT 0,
    pendente_informar_embarcador INTEGER NOT NULL DEFAULT 0,
    simulado                     INTEGER NOT NULL DEFAULT 0,
    desfecho                     TEXT,
    aberto_em                    TEXT NOT NULL,
    atualizado_em                TEXT NOT NULL,
    encerrado_em                 TEXT
);
CREATE TABLE IF NOT EXISTS assistente_eventos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    caso_id    INTEGER NOT NULL,
    quando     TEXT NOT NULL,
    tipo       TEXT NOT NULL,
    papel      TEXT,
    autor      TEXT,
    texto      TEXT,
    dados_json TEXT,
    wa_id      TEXT
);
CREATE TABLE IF NOT EXISTS assistente_lembretes (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    caso_id INTEGER NOT NULL,
    quando  TEXT NOT NULL,
    motivo  TEXT NOT NULL,
    feito_em TEXT
);
CREATE TABLE IF NOT EXISTS assistente_gasto (
    dia      TEXT PRIMARY KEY,
    usd      REAL NOT NULL,
    chamadas INTEGER NOT NULL
)
"""


def garantir_tabelas(conn) -> None:
    """So comita quando nao ha transacao aberta por quem chamou."""
    em_transacao = conn.in_transaction
    for comando in _DDL.split(";"):
        conn.execute(comando)
    if not em_transacao:
        conn.commit()


def _linhas(conn, sql: str, params: tuple = ()) -> list[dict]:
    """Dict tanto com sqlite3.Row quanto com tupla."""
    cur = conn.execute(sql, params)
    colunas = [c[0] for c in cur.description]
    return [dict(zip(colunas, r)) for r in cur.fetchall()]


# ── Casos ──────────────────────────────────────────────────────────────────────

def abrir(conn, *, tipo: str, grupo_id: str, assunto: str, agora: datetime, agent_id: int | None = None,
          rota_id: int | None = None, parada_id: int | None = None, codigo: str | None = None,
          sender_id: int | None = None, grupo_embarcador_id: str | None = None, simulado: bool = False) -> int:
    """Id do caso. Parada com caso PARADA ainda aberto devolve o mesmo, sem alterar nada nele."""
    garantir_tabelas(conn)
    if tipo == "PARADA" and parada_id is not None:
        aberto = conn.execute("SELECT id FROM assistente_casos WHERE tipo = 'PARADA' AND parada_id = ? "
                              "AND situacao != 'ENCERRADO'", (parada_id,)).fetchone()
        if aberto:
            return aberto[0]
    cur = conn.execute(
        "INSERT INTO assistente_casos (tipo, grupo_id, grupo_embarcador_id, agent_id, rota_id, parada_id, codigo, "
        "sender_id, assunto, simulado, aberto_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (tipo, grupo_id, grupo_embarcador_id, agent_id, rota_id, parada_id, codigo, sender_id, assunto,
         int(simulado), ec._txt(agora), ec._txt(agora)))
    conn.commit()
    return cur.lastrowid


def obter(conn, caso_id: int) -> dict | None:
    garantir_tabelas(conn)
    linhas = _linhas(conn, "SELECT * FROM assistente_casos WHERE id = ?", (caso_id,))
    return linhas[0] if linhas else None


def abertos_do_grupo(conn, grupo_id: str) -> list[dict]:
    """Casos nao encerrados em que o grupo e o de origem ou o do embarcador."""
    garantir_tabelas(conn)
    return _linhas(conn, "SELECT * FROM assistente_casos WHERE (grupo_id = ? OR grupo_embarcador_id = ?) "
                         "AND situacao != 'ENCERRADO' ORDER BY id", (grupo_id, grupo_id))


def atualizar(conn, caso_id: int, *, comitar: bool = True, **campos) -> None:
    """Grava colunas de estado; datetime vai no formato do banco. Nao marca atividade
    (isso e de registrar_evento). `comitar` False: quem chamou esta numa transacao e comita."""
    fora = set(campos) - _ESTADO
    if fora:
        raise ValueError(f"coluna nao atualizavel: {', '.join(sorted(fora))}")
    if not campos:
        return
    garantir_tabelas(conn)
    valores = [ec._txt(v) if isinstance(v, datetime) else v for v in campos.values()]
    conn.execute(f"UPDATE assistente_casos SET {', '.join(f'{c} = ?' for c in campos)} WHERE id = ?",
                 (*valores, caso_id))
    if comitar:
        conn.commit()


def encerrar(conn, caso_id: int, desfecho: str, agora: datetime) -> None:
    """Encerra o caso e cancela os lembretes dele."""
    garantir_tabelas(conn)
    conn.execute("UPDATE assistente_casos SET situacao = 'ENCERRADO', desfecho = ?, encerrado_em = ?, "
                 "atualizado_em = ? WHERE id = ?", (desfecho, ec._txt(agora), ec._txt(agora), caso_id))
    cancelar_lembretes(conn, caso_id, agora)


def encerrar_parados(conn, agora: datetime) -> list[int]:
    """Encerra o caso sem mensagem de ninguem ha tempos.MIN_SEM_MENSAGEM (caso sem mensagem conta de aberto_em).
    Fica de fora o que ainda tem algo agendado (lembrete por vencer: cobranca do embarcador, prazo de aguardar,
    pergunta ao Tratativas), o que falta informar ao embarcador e a parada com rota, que encerra quando a rota
    termina (a resposta atrasada do embarcador ainda acha o caso). O lembrete vencido ha mais que esse mesmo tempo
    sem ninguem tratar (gasto do dia esgotado, falha que se repete) deixa de segurar. Devolve os ids encerrados."""
    garantir_tabelas(conn)
    limite = ec._txt(agora - timedelta(minutes=tempos.MIN_SEM_MENSAGEM))
    ids = [r[0] for r in conn.execute(
        "SELECT c.id FROM assistente_casos c WHERE (c.tipo IN ('INTERNO', 'EMBARCADOR') OR c.rota_id IS NULL) "
        "AND c.situacao != 'ENCERRADO' AND c.pendente_informar_embarcador = 0 "
        "AND NOT EXISTS (SELECT 1 FROM assistente_lembretes l WHERE l.caso_id = c.id AND l.feito_em IS NULL "
        "AND l.quando > ?) AND COALESCE((SELECT MAX(e.quando) FROM assistente_eventos e WHERE e.caso_id = c.id "
        "AND e.tipo = 'MENSAGEM'), c.aberto_em) <= ? ORDER BY c.id", (limite, limite)).fetchall()]
    for caso_id in ids:
        encerrar(conn, caso_id, "SEM_NOVIDADE", agora)
    return ids


# ── Eventos ────────────────────────────────────────────────────────────────────

def registrar_evento(conn, caso_id: int, tipo: str, agora: datetime, *, papel: str = "", autor: str = "",
                     texto: str = "", dados: dict | None = None, wa_id: str | None = None, comitar: bool = True) -> int:
    """Grava o evento e marca a atividade do caso (atualizado_em). `comitar` como em atualizar."""
    garantir_tabelas(conn)
    cur = conn.execute(
        "INSERT INTO assistente_eventos (caso_id, quando, tipo, papel, autor, texto, dados_json, wa_id) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (caso_id, ec._txt(agora), tipo, papel, autor, texto,
         json.dumps(dados, ensure_ascii=False) if dados else None, wa_id))
    conn.execute("UPDATE assistente_casos SET atualizado_em = ? WHERE id = ?", (ec._txt(agora), caso_id))
    if comitar:
        conn.commit()
    return cur.lastrowid


def eventos(conn, caso_id: int) -> list[dict]:
    garantir_tabelas(conn)
    linhas = _linhas(conn, "SELECT * FROM assistente_eventos WHERE caso_id = ? ORDER BY quando, id", (caso_id,))
    for linha in linhas:
        linha["dados"] = json.loads(linha.pop("dados_json") or "{}")
    return linhas


def casos_do_envio(conn, wa_id: str) -> set[int]:
    """Casos de que trata uma mensagem do assistente (um pedido de ajuda pode listar varios)."""
    garantir_tabelas(conn)
    return {r[0] for r in conn.execute("SELECT caso_id FROM assistente_eventos WHERE wa_id = ? "
                                       "AND papel = 'ASSISTENTE'", (wa_id,))}


# ── Lembretes ──────────────────────────────────────────────────────────────────

def agendar_lembrete(conn, caso_id: int, quando: datetime, motivo: str, *, comitar: bool = True) -> int:
    garantir_tabelas(conn)
    cur = conn.execute("INSERT INTO assistente_lembretes (caso_id, quando, motivo) VALUES (?,?,?)",
                       (caso_id, ec._txt(quando), motivo))
    if comitar:
        conn.commit()
    return cur.lastrowid


def cancelar_lembretes(conn, caso_id: int, agora: datetime, motivo: str | None = None, *,
                       comitar: bool = True) -> int:
    """Conclui os lembretes pendentes do caso (so os do motivo, quando dado)."""
    garantir_tabelas(conn)
    cur = conn.execute("UPDATE assistente_lembretes SET feito_em = ? WHERE caso_id = ? AND feito_em IS NULL "
                       "AND motivo = COALESCE(?, motivo)", (ec._txt(agora), caso_id, motivo))
    if comitar:
        conn.commit()
    return cur.rowcount


def tem_lembrete_pendente(conn, caso_id: int, motivos: tuple) -> bool:
    """Se o caso tem lembrete por fazer (vencido ou futuro) de algum destes motivos."""
    garantir_tabelas(conn)
    return conn.execute(f"SELECT 1 FROM assistente_lembretes WHERE caso_id = ? AND feito_em IS NULL "
                        f"AND motivo IN ({','.join('?' * len(motivos))})", (caso_id, *motivos)).fetchone() is not None


def lembretes_vencidos(conn, agora: datetime) -> list[dict]:
    garantir_tabelas(conn)
    return _linhas(conn, "SELECT l.* FROM assistente_lembretes l JOIN assistente_casos c ON c.id = l.caso_id "
                         "WHERE l.feito_em IS NULL AND l.quando <= ? AND c.situacao != 'ENCERRADO' "
                         "ORDER BY l.quando, l.id", (ec._txt(agora),))


def concluir_lembrete(conn, lembrete_id: int, agora: datetime, *, comitar: bool = True) -> None:
    garantir_tabelas(conn)
    conn.execute("UPDATE assistente_lembretes SET feito_em = ? WHERE id = ?", (ec._txt(agora), lembrete_id))
    if comitar:
        conn.commit()


# ── Gasto com a IA ─────────────────────────────────────────────────────────────

def gasto_do_dia(conn, dia: date) -> float:
    garantir_tabelas(conn)
    r = conn.execute("SELECT usd FROM assistente_gasto WHERE dia = ?", (dia.isoformat(),)).fetchone()
    return r[0] if r else 0.0


def somar_gasto(conn, dia: date, usd: float) -> None:
    """Uma chamada a IA: soma o custo e conta a chamada no dia."""
    garantir_tabelas(conn)
    conn.execute("INSERT INTO assistente_gasto (dia, usd, chamadas) VALUES (?,?,1) "
                 "ON CONFLICT(dia) DO UPDATE SET usd = usd + excluded.usd, chamadas = chamadas + 1",
                 (dia.isoformat(), usd))
    conn.commit()

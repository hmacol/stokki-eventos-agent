# -*- coding: utf-8 -*-
"""
espera_cliente.py

Dados e estado do "motorista esperando no cliente" (Hugo, 18/12/2026): tabelas, motivos
da lista de ajuda, chave liga/desliga e piloto, abrir/decidir/encerrar e o que esta
devido agora (cobranca 7/14, escalada 21). NAO envia nada: WhatsApp, e-mail e chat
ficam nos modulos que usam este. Transacoes curtas; nada de rede aqui.

Config lida so com .get e padrao seguro (secao espera_cliente):
  forcar_destino_whatsapp  ausente = nao envia, numero = piloto, "" = real
  forcar_destino_email     ausente = nao envia, endereco = piloto, "" = real
  agentes_piloto           agent_id dos motoristas que entram no fluxo enquanto nao for envio real
"""
import re
import sqlite3
from datetime import datetime, timedelta

import chaves_sistema
from nucleo import nf_pedido
from nucleo.operacao import _so_alnum, chave_grupo_baixa

CHAVE = "espera_cliente.ativo"
CHAVE_ASSISTENTE = "assistente_whatsapp.ativo"
ASSINATURA = "\n\n_Assistente Fresh Log_"   # so nos grupos e com assistente_whatsapp.ativo

MOTIVOS = {
    "vazio_nota": {"rotulo": "Demora com o cliente vazio (possível problema na nota)", "aciona": True, "escopo": "LOCAL"},
    "nota": {"rotulo": "Problema de nota fiscal confirmado com o cliente", "aciona": True, "escopo": "PEDIDO"},
    "espera30": {"rotulo": "Espera já passa de 30 minutos", "aciona": True, "escopo": "LOCAL"},
    "nao_reconhece": {"rotulo": "Cliente não reconhece o pedido", "aciona": True, "escopo": "PEDIDO"},
    "sem_agendamento": {"rotulo": "Pedido sem agendamento", "aciona": True, "escopo": "PEDIDO"},
    "fechado": {"rotulo": "Local fechado / ninguém atende", "aciona": True, "escopo": "LOCAL"},
    "endereco": {"rotulo": "Não achei o endereço", "aciona": False, "escopo": None},
    "produto": {"rotulo": "Produto faltando ou avariado", "aciona": False, "escopo": None},
    "outro": {"rotulo": "Outro", "aciona": False, "escopo": None},
    # pergunta livre do motorista, aberta pelo assistente do WhatsApp; "app": False = fora dos chips do app
    "duvida": {"rotulo": "Dúvida sobre o pedido", "aciona": True, "escopo": "PEDIDO", "app": False},
}
DECISOES = ("RESOLVIDO", "AGUARDAR_15", "AGUARDAR_30", "RETORNAR", "OUTRA", "RESPOSTA")
ESTADOS = ("ABERTA", "AGUARDANDO_PRAZO", "DECIDIDA", "ENCERRADA")
MIN_COBRANCA_1, MIN_COBRANCA_2, MIN_ESCALADA, MIN_PERGUNTA = 7, 14, 21, 30
MAX_PERGUNTA = 60   # a pergunta dos 30 min so sai com 30 <= minutos no local < 60 (chegada antiga nao pergunta)
HORAS_EXPIRA = 12   # espera aberta ha mais que isso (ou rota concluida) encerra calada: EXPIRADA

_PRAZO_MIN = {"RESOLVIDO": 15, "AGUARDAR_15": 15, "AGUARDAR_30": 30}
_EM_ABERTO = ("PENDENTE", "EM_DESLOCAMENTO", "EM_ROTA")
_BAIXADAS = ("ENTREGUE", "PARCIAL", "INSUCESSO")
_FMT = "%Y-%m-%d %H:%M:%S"


class ErroEspera(Exception):
    pass


_DDL = """
CREATE TABLE IF NOT EXISTS esperas_cliente (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chamado_id        INTEGER,
    rota_id           INTEGER,
    parada_id         INTEGER,
    codigos           TEXT,
    sender_id         INTEGER,
    embarcador_nome   TEXT,
    destinatario_nome TEXT,
    agent_id          INTEGER,
    motorista_cpf     TEXT,
    motivo            TEXT NOT NULL,
    origem            TEXT NOT NULL,
    estado            TEXT NOT NULL DEFAULT 'ABERTA',
    canal             TEXT,
    inicio_em         TEXT NOT NULL,
    tem_chegada       INTEGER NOT NULL DEFAULT 0,
    ciclo_em          TEXT NOT NULL,
    cobrancas         INTEGER NOT NULL DEFAULT 0,
    escalada_em       TEXT,
    decisao           TEXT,
    decisao_texto     TEXT,
    decisao_por       TEXT,
    decisao_via       TEXT,
    decisao_em        TEXT,
    prazo_ate         TEXT,
    encerrada_em      TEXT,
    encerrada_motivo  TEXT,
    criado_em         TEXT NOT NULL,
    atualizado_em     TEXT NOT NULL,
    pergunta          TEXT
);
CREATE INDEX IF NOT EXISTS idx_esperas_cliente_estado ON esperas_cliente(estado);
CREATE TABLE IF NOT EXISTS esperas_cliente_paradas (
    espera_id             INTEGER NOT NULL,
    parada_id             INTEGER NOT NULL,
    tentativas_no_inicio  INTEGER NOT NULL DEFAULT 0,
    UNIQUE(espera_id, parada_id)
);
CREATE INDEX IF NOT EXISTS idx_esperas_cliente_paradas_parada ON esperas_cliente_paradas(parada_id);
CREATE TABLE IF NOT EXISTS esperas_cliente_decisoes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    espera_id  INTEGER NOT NULL,
    decisao    TEXT NOT NULL,
    texto      TEXT,
    por        TEXT,
    via        TEXT,
    em         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS esperas_cliente_envios (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    espera_id  INTEGER NOT NULL,
    destino    TEXT NOT NULL,
    etapa      TEXT NOT NULL,
    situacao   TEXT NOT NULL,
    motivo     TEXT,
    quando     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS esperas_cliente_perguntas (
    parada_id     INTEGER PRIMARY KEY,
    chamado_id    INTEGER,
    perguntado_em TEXT NOT NULL,
    resposta      TEXT
);
"""


def garantir_tabelas(conn) -> None:
    for comando in _DDL.split(";"):
        if comando.strip():
            conn.execute(comando)
    if "pergunta" not in [c[1] for c in conn.execute("PRAGMA table_info(esperas_cliente)")]:
        conn.execute("ALTER TABLE esperas_cliente ADD COLUMN pergunta TEXT")
    conn.commit()


def _txt(momento: datetime) -> str:
    return momento.strftime(_FMT)


def _ler(txt) -> datetime | None:
    if not txt:
        return None
    try:
        return datetime.strptime(str(txt).replace("T", " ")[:19], _FMT)
    except ValueError:
        return None


# ── Config, chave e piloto ─────────────────────────────────────────────────────

def _cfg(config) -> dict:
    return (config or {}).get("espera_cliente") or {}


def destino_whatsapp(config: dict) -> str | None:
    """None = desligado (chave ausente ou sem digitos), numero = piloto, "" = envio real."""
    cfg = _cfg(config)
    if cfg.get("forcar_destino_whatsapp") is None:
        return None
    bruto = str(cfg["forcar_destino_whatsapp"]).strip()
    digitos = re.sub(r"\D", "", bruto)
    if bruto and not digitos:
        return None
    return digitos


def destino_email(config: dict) -> str | None:
    """None = desligado (ausente), endereco = piloto, "" = envio real."""
    cfg = _cfg(config)
    if cfg.get("forcar_destino_email") is None:
        return None
    return str(cfg["forcar_destino_email"]).strip()


def fluxo_ligado(config: dict, agent_id: int | None) -> bool:
    if not chaves_sistema.ligado(config, CHAVE):
        return False
    if destino_whatsapp(config) == "":
        return True
    piloto = {str(a).strip() for a in (_cfg(config).get("agentes_piloto") or [])}
    return agent_id is not None and str(agent_id) in piloto


def assistente_ligado(config: dict) -> bool:
    return chaves_sistema.ligado(config, CHAVE_ASSISTENTE)


def parada_em_aberto(parada) -> bool:
    return (parada["situacao"] or "") in _EM_ABERTO


# ── Leitura ────────────────────────────────────────────────────────────────────

def detalhe(conn, espera_id: int) -> dict | None:
    garantir_tabelas(conn)
    return _detalhe(conn, espera_id)


def _detalhe(conn, espera_id: int) -> dict | None:
    """Sem garantir_tabelas (que da commit): serve dentro de transacao aberta."""
    row = conn.execute("SELECT * FROM esperas_cliente WHERE id = ?", (espera_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["paradas"] = [dict(r) for r in conn.execute(
        "SELECT parada_id, tentativas_no_inicio FROM esperas_cliente_paradas WHERE espera_id = ? ORDER BY parada_id",
        (espera_id,))]
    return d


def espera_da_parada(conn, parada_id: int) -> dict | None:
    garantir_tabelas(conn)
    return _espera_da_parada(conn, parada_id)


def _espera_da_parada(conn, parada_id: int) -> dict | None:
    row = conn.execute(
        "SELECT e.id FROM esperas_cliente e JOIN esperas_cliente_paradas ep ON ep.espera_id = e.id "
        "WHERE ep.parada_id = ? AND e.estado != 'ENCERRADA' ORDER BY e.id DESC LIMIT 1", (parada_id,)).fetchone()
    return _detalhe(conn, row["id"]) if row else None


def do_chamado(conn, chamado_id: int) -> list[dict]:
    garantir_tabelas(conn)
    ids = [r["id"] for r in conn.execute("SELECT id FROM esperas_cliente WHERE chamado_id = ? ORDER BY id",
                                         (chamado_id,))]
    return [detalhe(conn, i) for i in ids]


# ── Abrir ──────────────────────────────────────────────────────────────────────

def _embarcador(p) -> str:
    return str(p["sender_id"]) if p["sender_id"] else "n:" + _so_alnum(p["remetente_nome"])


def _destinatario(conn, p) -> str:
    dest = _so_alnum(p["destinatario_nome"])
    if not dest and p["codigo"]:
        ped = conn.execute("SELECT destinatario_nome FROM nucleo_pedidos WHERE codigo = ?", (p["codigo"],)).fetchone()
        dest = _so_alnum(ped["destinatario_nome"]) if ped else ""
    return dest


def chave_local(conn, p) -> tuple | None:
    """Local da parada (motivos de escopo LOCAL e pergunta dos 30 min): mesma rota, mesmo
    destinatario e mesmo endereco. None sem destinatario ou endereco (a parada fica sozinha)."""
    dest, ende = _destinatario(conn, p), _so_alnum(p["endereco"])
    return (p["rota_id"], dest, ende) if dest and ende else None


def _inserir(conn, chamado, tocada, rota, grupo, motivo, origem, agora, pergunta=None) -> int:
    codigos = []
    for p in grupo:
        base = nf_pedido.codigo_base(p["codigo"])
        if base and base not in codigos:
            codigos.append(base)
    chegadas = [_ler(p["arrived_at"]) for p in grupo if _ler(p["arrived_at"])]
    inicio = min(chegadas) if chegadas else agora
    primeira = grupo[0]
    cur = conn.execute(
        "INSERT INTO esperas_cliente (chamado_id, rota_id, parada_id, codigos, sender_id, embarcador_nome, "
        "destinatario_nome, agent_id, motorista_cpf, motivo, origem, estado, inicio_em, tem_chegada, ciclo_em, "
        "criado_em, atualizado_em, pergunta) VALUES (?,?,?,?,?,?,?,?,?,?,?,'ABERTA',?,?,?,?,?,?)",
        (chamado.get("id"), rota["id"], tocada["id"], ", ".join(codigos), primeira["sender_id"],
         primeira["remetente_nome"], primeira["destinatario_nome"], rota["agent_id"], rota["motorista_cpf"],
         motivo, origem, _txt(inicio), 1 if chegadas else 0, _txt(agora), _txt(agora), _txt(agora), pergunta))
    for p in grupo:
        conn.execute("INSERT INTO esperas_cliente_paradas (espera_id, parada_id, tentativas_no_inicio) "
                     "VALUES (?,?,?)", (cur.lastrowid, p["id"], p["tentativas"] or 0))
    return cur.lastrowid


def abrir(conn, chamado: dict, parada: dict, motivo: str, origem: str, agora: datetime,
          pergunta: str = "") -> list[dict]:
    """Abre a(s) espera(s) do motivo. Parada que ja tem espera nao encerrada nao entra em
    espera nova: se for a tocada, devolve a existente. BEGIN IMMEDIATE evita duplicar.
    Cada dict leva "nova": True se criada por esta chamada, False se e a existente."""
    cfg_motivo = MOTIVOS.get(motivo)
    if not cfg_motivo or not cfg_motivo["aciona"]:
        raise ErroEspera(f"motivo {motivo!r} nao aciona o embarcador")
    pergunta = (pergunta or "").strip() if motivo == "duvida" else None
    if pergunta is not None and not 3 <= len(pergunta) <= 200:
        raise ErroEspera("a pergunta precisa ter de 3 a 200 caracteres")
    garantir_tabelas(conn)   # antes do lock: dentro dele nada pode dar commit
    conn.execute("BEGIN IMMEDIATE")
    try:
        tocada = conn.execute("SELECT * FROM nucleo_paradas WHERE id = ?", (parada["id"],)).fetchone()
        if not tocada:
            raise ErroEspera("parada inexistente")
        if not parada_em_aberto(tocada):
            raise ErroEspera("parada ja baixada ou cancelada")
        existente = _espera_da_parada(conn, tocada["id"])
        if existente:
            conn.commit()
            return [dict(existente, nova=False)]
        rota = conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (tocada["rota_id"],)).fetchone()
        livres = [p for p in conn.execute(
            "SELECT * FROM nucleo_paradas WHERE rota_id = ? ORDER BY ordem, id", (tocada["rota_id"],))
            if parada_em_aberto(p) and not _espera_da_parada(conn, p["id"])]
        if cfg_motivo["escopo"] == "PEDIDO":
            chave = chave_grupo_baixa(conn, tocada)
            grupos = [[p for p in livres if p["id"] == tocada["id"]
                       or (chave and chave_grupo_baixa(conn, p) == chave)]]
        else:
            chave = chave_local(conn, tocada)
            local = [p for p in livres if p["id"] == tocada["id"] or (chave and chave_local(conn, p) == chave)]
            por_embarcador: dict[str, list] = {}
            for p in local:
                por_embarcador.setdefault(_embarcador(p), []).append(p)
            grupos = list(por_embarcador.values())
        ids = [_inserir(conn, chamado, tocada, rota, g, motivo, origem, agora, pergunta) for g in grupos]
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return [dict(_detalhe(conn, i), nova=True) for i in ids]


# ── Decisao, encerramento, reabertura ──────────────────────────────────────────

def decidir(conn, espera_id: int, decisao: str, por: str, via: str, texto: str = "",
            agora: datetime | None = None) -> dict:
    agora = agora or datetime.now()
    if decisao not in DECISOES:
        raise ErroEspera(f"decisao invalida: {decisao!r}")
    if via not in ("LINK", "PAINEL", "WHATSAPP"):
        raise ErroEspera(f"via invalida: {via!r}")
    texto = (texto or "").strip()
    if decisao == "OUTRA" and not 3 <= len(texto) <= 500:
        raise ErroEspera("a outra orientacao precisa ter de 3 a 500 caracteres")
    if decisao == "RESPOSTA" and not 1 <= len(texto) <= 500:
        raise ErroEspera("a resposta precisa ter de 1 a 500 caracteres")
    garantir_tabelas(conn)
    if decisao == "RESPOSTA" and (_detalhe(conn, espera_id) or {}).get("motivo", "duvida") != "duvida":
        raise ErroEspera("resposta so vale para duvida")
    minutos = _PRAZO_MIN.get(decisao)
    estado = "AGUARDANDO_PRAZO" if minutos else "DECIDIDA"
    prazo = _txt(agora + timedelta(minutes=minutos)) if minutos else None
    cur = conn.execute(
        "UPDATE esperas_cliente SET estado = ?, decisao = ?, decisao_texto = ?, decisao_por = ?, decisao_via = ?, "
        "decisao_em = ?, prazo_ate = ?, atualizado_em = ? WHERE id = ? AND estado = 'ABERTA'",
        (estado, decisao, texto or None, por, via, _txt(agora), prazo, _txt(agora), espera_id))
    if cur.rowcount == 0:
        conn.rollback()
        raise ErroEspera("ja decidida" if detalhe(conn, espera_id) else "espera inexistente")
    conn.execute("INSERT INTO esperas_cliente_decisoes (espera_id, decisao, texto, por, via, em) VALUES (?,?,?,?,?,?)",
                 (espera_id, decisao, texto or None, por, via, _txt(agora)))
    conn.commit()
    return detalhe(conn, espera_id)


def encerrar(conn, espera_id: int, motivo: str, agora: datetime | None = None) -> dict:
    """Devolve a espera fresca com "encerrou": True so se ESTA chamada a encerrou (quem chama
    so manda a linha de encerramento nesse caso: nunca duas vezes). Do assistente do WhatsApp
    vem tambem os motivos RESPONDIDA e SEGUIU_SEM_RESPOSTA."""
    agora = agora or datetime.now()
    garantir_tabelas(conn)
    cur = conn.execute("UPDATE esperas_cliente SET estado = 'ENCERRADA', encerrada_em = ?, encerrada_motivo = ?, "
                       "atualizado_em = ? WHERE id = ? AND estado != 'ENCERRADA'",
                       (_txt(agora), motivo, _txt(agora), espera_id))
    conn.commit()
    fresca = detalhe(conn, espera_id)
    return dict(fresca, encerrou=cur.rowcount > 0) if fresca else fresca


def encerrar_se_aberta(conn, espera_id: int, motivo: str, agora: datetime) -> bool:
    """Toma a espera ABERTA num UPDATE so (encerrada e escalada), antes de qualquer envio: quem
    decidir depois e recusado. False se ja nao estava ABERTA."""
    garantir_tabelas(conn)
    cur = conn.execute("UPDATE esperas_cliente SET estado = 'ENCERRADA', encerrada_em = ?, encerrada_motivo = ?, "
                       "escalada_em = ?, atualizado_em = ? WHERE id = ? AND estado = 'ABERTA'",
                       (_txt(agora), motivo, _txt(agora), _txt(agora), espera_id))
    conn.commit()
    return cur.rowcount > 0


def reabrir(conn, espera_id: int, agora: datetime) -> dict:
    garantir_tabelas(conn)
    cur = conn.execute(
        "UPDATE esperas_cliente SET estado = 'ABERTA', ciclo_em = ?, cobrancas = 0, escalada_em = NULL, "
        "decisao = NULL, decisao_texto = NULL, decisao_por = NULL, decisao_via = NULL, decisao_em = NULL, "
        "prazo_ate = NULL, atualizado_em = ? WHERE id = ? AND estado = 'AGUARDANDO_PRAZO'",
        (_txt(agora), _txt(agora), espera_id))
    conn.commit()
    if cur.rowcount == 0:
        raise ErroEspera("so reabre espera aguardando prazo")
    return detalhe(conn, espera_id)


# ── Marcas do que ja saiu ──────────────────────────────────────────────────────

def marcar_canal(conn, espera_id: int, canal: str) -> None:
    if canal not in ("GRUPO", "EMAIL", "NENHUM"):
        raise ErroEspera(f"canal invalido: {canal!r}")
    garantir_tabelas(conn)
    conn.execute("UPDATE esperas_cliente SET canal = ?, atualizado_em = ? WHERE id = ?",
                 (canal, _txt(datetime.now()), espera_id))
    conn.commit()


def marcar_cobranca(conn, espera_id: int, numero: int) -> None:
    garantir_tabelas(conn)
    conn.execute("UPDATE esperas_cliente SET cobrancas = ?, atualizado_em = ? WHERE id = ?",
                 (numero, _txt(datetime.now()), espera_id))
    conn.commit()


def marcar_escalada(conn, espera_id: int, agora: datetime) -> None:
    garantir_tabelas(conn)
    conn.execute("UPDATE esperas_cliente SET escalada_em = ?, atualizado_em = ? WHERE id = ?",
                 (_txt(agora), _txt(agora), espera_id))
    conn.commit()


def reiniciar_ciclo(conn, espera_id: int, agora: datetime) -> None:
    """Recomeca a contagem de 7/14/21 min (aviso que saiu atrasado). So espera ABERTA."""
    garantir_tabelas(conn)
    conn.execute("UPDATE esperas_cliente SET ciclo_em = ?, atualizado_em = ? WHERE id = ? AND estado = 'ABERTA'",
                 (_txt(agora), _txt(agora), espera_id))
    conn.commit()


def registrar_envio(conn, espera_id: int, destino: str, etapa: str, situacao: str, motivo: str | None = None) -> None:
    garantir_tabelas(conn)
    conn.execute("INSERT INTO esperas_cliente_envios (espera_id, destino, etapa, situacao, motivo, quando) "
                 "VALUES (?,?,?,?,?,?)", (espera_id, destino, etapa, situacao, motivo, _txt(datetime.now())))
    conn.commit()


# ── Pergunta dos 30 minutos ────────────────────────────────────────────────────

def pergunta_feita(conn, parada_id: int) -> bool:
    garantir_tabelas(conn)
    return conn.execute("SELECT 1 FROM esperas_cliente_perguntas WHERE parada_id = ?", (parada_id,)).fetchone() is not None


def registrar_pergunta(conn, parada_id: int, chamado_id: int, agora: datetime) -> None:
    registrar_perguntas(conn, [parada_id], chamado_id, agora)


def registrar_perguntas(conn, parada_ids: list[int], chamado_id: int, agora: datetime) -> None:
    """Grava de uma vez a pergunta de todas as paradas do local (antes de enviar: no maximo uma vez)."""
    garantir_tabelas(conn)
    conn.executemany("INSERT OR IGNORE INTO esperas_cliente_perguntas (parada_id, chamado_id, perguntado_em) "
                     "VALUES (?,?,?)", [(p, chamado_id, _txt(agora)) for p in parada_ids])
    conn.commit()


def responder_pergunta(conn, parada_id: int, resposta: str) -> None:
    if resposta not in ("SIM", "NAO"):
        raise ErroEspera(f"resposta invalida: {resposta!r}")
    garantir_tabelas(conn)
    conn.execute("UPDATE esperas_cliente_perguntas SET resposta = ? WHERE parada_id = ?", (resposta, parada_id))
    conn.commit()


# ── O que esta devido agora ────────────────────────────────────────────────────

def motivo_encerramento(conn, espera: dict, agora: datetime | None = None) -> str | None:
    """Por que a espera ja deveria estar encerrada (EXPIRADA, BAIXA, CANCELADA, REAGENDADA,
    CHAMADO_RESOLVIDO), ou None. `espera` como devolvida por detalhe(). EXPIRADA encerra
    calada: aberta ha mais de HORAS_EXPIRA horas, ou rota concluida com parada sem baixa."""
    return _motivo_encerramento(conn, espera, agora)


def _motivo_encerramento(conn, e: dict, agora: datetime | None = None) -> str | None:
    agora = agora or datetime.now()
    criada = _ler(e.get("criado_em"))
    if criada and agora - criada > timedelta(hours=HORAS_EXPIRA):
        return "EXPIRADA"
    ids = [p["parada_id"] for p in e["paradas"]]
    if not ids:
        return None
    marcas = ",".join("?" * len(ids))
    paradas = conn.execute(f"SELECT * FROM nucleo_paradas WHERE id IN ({marcas})", ids).fetchall()
    if len(paradas) == len(ids):
        baixa = [p for p in paradas if p["completed_at"] or p["situacao"] in _BAIXADAS]
        cancel = [p for p in paradas if p["situacao"] == "CANCELADA"]
        if baixa and len(baixa) + len(cancel) == len(paradas):
            return "BAIXA"
    rota = conn.execute("SELECT status FROM nucleo_rotas WHERE id = ?", (e["rota_id"],)).fetchone()
    if (rota and rota["status"] == "CANCELADA") or (
            paradas and all(p["situacao"] == "CANCELADA" for p in paradas)):
        return "CANCELADA"
    inicio = {p["parada_id"]: p["tentativas_no_inicio"] for p in e["paradas"]}
    if any((p["tentativas"] or 0) > inicio.get(p["id"], 0) for p in paradas):
        return "REAGENDADA"
    if rota and rota["status"] == "CONCLUIDA":   # banco.ROTA_CONCLUIDA (operacao._concluir); parada ficou sem baixa
        return "EXPIRADA"
    if e["chamado_id"]:
        try:
            ch = conn.execute("SELECT status FROM portal_chamados WHERE id = ?", (e["chamado_id"],)).fetchone()
        except sqlite3.OperationalError:
            ch = None
        if ch and ch["status"] == "RESOLVIDO":
            return "CHAMADO_RESOLVIDO"
    return None


def pendencias(conn, agora: datetime) -> list[tuple[str, dict]]:
    """No maximo uma acao por espera nao encerrada, por prioridade: ENCERRAR, REABRIR,
    ESCALAR, COBRAR_2, COBRAR_1. ENCERRAR leva "motivo_encerramento" no dict."""
    garantir_tabelas(conn)
    saida = []
    for r in conn.execute("SELECT id FROM esperas_cliente WHERE estado != 'ENCERRADA' ORDER BY id").fetchall():
        e = detalhe(conn, r["id"])
        fim = _motivo_encerramento(conn, e, agora)
        if fim:
            saida.append(("ENCERRAR", dict(e, motivo_encerramento=fim)))
            continue
        if e["estado"] == "AGUARDANDO_PRAZO":
            prazo = _ler(e["prazo_ate"])
            if prazo and agora >= prazo:
                saida.append(("REABRIR", e))
            continue
        if e["estado"] != "ABERTA":
            continue
        ciclo = _ler(e["ciclo_em"])
        if not ciclo:
            continue
        m = (agora - ciclo).total_seconds() / 60
        if m >= MIN_ESCALADA and not e["escalada_em"]:
            saida.append(("ESCALAR", e))
        elif m >= MIN_COBRANCA_2 and e["canal"] == "GRUPO" and e["cobrancas"] == 1 and not e["escalada_em"]:
            saida.append(("COBRAR_2", e))
        elif m >= MIN_COBRANCA_1 and e["canal"] == "GRUPO" and e["cobrancas"] == 0 and not e["escalada_em"]:
            saida.append(("COBRAR_1", e))
    return saida


# ── Regra dos 21 minutos sem resposta ──────────────────────────────────────────

def regra_21(conn, espera: dict) -> str:
    """LOGISTICA (duvida), SEGUIR (grupo avisado e cobrado 2x, e ha outra parada em outro
    local) ou AGUARDAR. `espera` como devolvida por detalhe(). So le."""
    if espera["motivo"] == "duvida":
        return "LOGISTICA"
    return "SEGUIR" if _pode_seguir(conn, espera, ("COBRANCA_1", "COBRANCA_2")) else "AGUARDAR"


def vai_seguir(conn, espera: dict) -> bool:
    """A condicao de SEGUIR sem exigir a COBRANCA_2 (texto dos 14 min). So le."""
    return espera["motivo"] != "duvida" and _pode_seguir(conn, espera, ("COBRANCA_1",))


def _pode_seguir(conn, espera: dict, cobrancas: tuple) -> bool:
    if espera["canal"] != "GRUPO":
        return False
    enviadas = {r["etapa"] for r in conn.execute(
        "SELECT etapa FROM esperas_cliente_envios WHERE espera_id = ? AND destino = 'GRUPO_EMBARCADOR' "
        "AND situacao = 'enviado' AND quando >= ?", (espera["id"], espera["ciclo_em"]))}
    if not enviadas & {"AVISO", "REABERTURA"} or not enviadas >= set(cobrancas):
        return False
    da_espera = {p["parada_id"] for p in espera["paradas"]}
    da_rota = conn.execute("SELECT * FROM nucleo_paradas WHERE rota_id = ?", (espera["rota_id"],)).fetchall()
    locais = {chave_local(conn, p) for p in da_rota if p["id"] in da_espera}
    if None in locais:   # sem destinatario ou endereco nao da pra dizer que a outra parada e em outro local
        return False
    return any(p["id"] not in da_espera and parada_em_aberto(p) and chave_local(conn, p) not in locais | {None}
               for p in da_rota)

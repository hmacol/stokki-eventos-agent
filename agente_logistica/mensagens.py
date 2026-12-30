# -*- coding: utf-8 -*-
"""
agente_logistica/mensagens.py

Mensagens do agente para o grupo Tratativas: nascem em sombra (so registro) ou
pendentes, e as pendentes saem por notificar_whatsapp.despachar. O numero marcado
so entra no texto na hora do envio: nao fica na tabela nem no log.
"""
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta

from agente_logistica import banco  # poe a raiz do repo no sys.path

import notificar_whatsapp

logger = logging.getLogger("agente_logistica.mensagens")

LOGISTICA, ATENDIMENTO = "LOGISTICA", "ATENDIMENTO"
MARCA = {LOGISTICA: "@Logística", ATENDIMENTO: "@Atendimento"}
PENDENTE, SOMBRA, ENVIADA, NAO_ENVIADA, FALHOU = "PENDENTE", "SOMBRA", "ENVIADA", "NAO_ENVIADA", "FALHOU"
VALIDADE = timedelta(hours=2)
_FALHA_CANAL = "gateway fora do ar ou envio recusado"
_SEM_MOTIVO = "o canal não informou o motivo (teto do dia ou canal em pausa)"


def criar(conn: sqlite3.Connection, chave: str, tipo: str, destino: str, texto: str, qtd_pedidos: int,
          agora: datetime, real: bool) -> int | None:
    """Sem commit: quem chama abre a transacao. None se a chave ja existia."""
    cursor = conn.execute(
        "INSERT OR IGNORE INTO agente_mensagens (chave, criada_em, tipo, destino, texto, qtd_pedidos, situacao) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (chave, banco.agora_txt(agora), tipo, destino, texto, qtd_pedidos, PENDENTE if real else SOMBRA))
    return cursor.lastrowid if cursor.rowcount else None


def tratativas(config: dict | None) -> tuple[str | None, dict[str, str]]:
    """(grupo, {destino: numero}). O grupo proprio do agente (de prova) vence o do assistente."""
    config = config or {}
    secao = (config.get("assistente_whatsapp") or {}).get("tratativas") or {}
    grupo = (config.get("agente_logistica") or {}).get("tratativas_grupo_id") or secao.get("grupo_id")
    # so digitos: com mascara o numero sai como texto no grupo e nao marca ninguem
    numeros = {destino: re.sub(r"\D", "", str(secao.get(destino.lower()) or "")) for destino in MARCA}
    return str(grupo or "").strip() or None, {d: n for d, n in numeros.items() if n}


def _motivo_do_canal(conn: sqlite3.Connection, chave: str) -> str | None:
    try:
        linha = conn.execute(
            "SELECT motivo FROM notificacoes_whatsapp WHERE origem = ? AND assinatura = ? "
            "AND situacao = 'nao_enviado' ORDER BY id DESC LIMIT 1",
            (notificar_whatsapp.ORIGEM_AGENTE_LOGISTICA, chave)).fetchone()
    except sqlite3.OperationalError as exc:   # sem a tabela ou banco ocupado: nao derruba o lote
        logger.warning(f"motivo do canal nao lido ({chave}): {exc}")
        return None
    return linha[0] if linha else None


def _ja_enviada(conn: sqlite3.Connection, chave: str) -> bool:
    """O canal ja registrou o envio desta chave (a rodada caiu antes de gravar, ou outra a enviou)."""
    try:
        return conn.execute(
            "SELECT 1 FROM notificacoes_whatsapp WHERE origem = ? AND assinatura = ? AND situacao = 'enviado' "
            "LIMIT 1", (notificar_whatsapp.ORIGEM_AGENTE_LOGISTICA, chave)).fetchone() is not None
    except sqlite3.OperationalError as exc:   # sem a tabela ou banco ocupado: segue o caminho normal
        logger.warning(f"envio anterior nao conferido ({chave}): {exc}")
        return False


def _enviar(conn: sqlite3.Connection, config: dict | None, msg: sqlite3.Row,
            agora: datetime) -> tuple[str, str | None]:
    """(situacao final, motivo) de uma mensagem pendente."""
    if _ja_enviada(conn, msg["chave"]):   # antes da validade: o que saiu, saiu
        return ENVIADA, None
    if agora - datetime.strptime(msg["criada_em"], banco.FMT) > VALIDADE:
        return NAO_ENVIADA, "passou da hora"
    grupo, numeros = tratativas(config)
    if not grupo:   # sem grupo o despachar cairia no grupo padrao das notificacoes
        return NAO_ENVIADA, "grupo Tratativas não configurado"
    numero = numeros.get(msg["destino"])
    texto = msg["texto"].replace(MARCA[msg["destino"]], f"@{numero}") if numero else msg["texto"]
    try:
        resultado = notificar_whatsapp.despachar(
            config, notificar_whatsapp.ORIGEM_AGENTE_LOGISTICA, msg["tipo"], texto, assinatura=msg["chave"],
            conn=conn, agora=agora, grupo_id=grupo, mencoes=[numero] if numero else None)
    except Exception:   # sem o erro no log: ele pode trazer o texto ou o numero
        return FALHOU, _FALHA_CANAL
    if resultado == "enviado":
        return ENVIADA, None
    if resultado == "nao_enviado":
        return NAO_ENVIADA, _motivo_do_canal(conn, msg["chave"]) or _SEM_MOTIVO
    if resultado == "desligado":
        return NAO_ENVIADA, "WhatsApp desligado ou sem configuração"
    if resultado == "modo_teste":
        return NAO_ENVIADA, "modo teste"
    return FALHOU, _FALHA_CANAL


def cancelar_pendentes(conn: sqlite3.Connection, motivo: str, agora: datetime) -> int:
    """Marca toda PENDENTE como NAO_ENVIADA, em transacao propria. Devolve quantas."""
    with conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM agente_mensagens WHERE situacao = ? ORDER BY id",
                                          (PENDENTE,))]
        conn.execute("UPDATE agente_mensagens SET situacao = ?, motivo = ?, resolvida_em = ? WHERE situacao = ?",
                     (NAO_ENVIADA, motivo, banco.agora_txt(agora), PENDENTE))
    if ids:
        logger.info(f"{len(ids)} mensagem(ns) pendente(s) cancelada(s): {ids}")
    return len(ids)


def entregar(conn: sqlite3.Connection, config: dict | None, agora: datetime) -> dict:
    """Processa as PENDENTE, uma vez cada. Chamar fora de transacao."""
    resumo = {"enviadas": 0, "nao_enviadas": 0, "falharam": 0}
    contador = {ENVIADA: "enviadas", NAO_ENVIADA: "nao_enviadas", FALHOU: "falharam"}
    pendentes = conn.execute("SELECT * FROM agente_mensagens WHERE situacao = ? ORDER BY id",
                             (PENDENTE,)).fetchall()
    agora = agora.replace(microsecond=0)   # o despachar grava o envio sem fracao de segundo
    inicio = time.monotonic()
    for msg in pendentes:
        # o relogio anda no lote: com o mesmo agora o intervalo minimo entre envios nao valeria da 3a em diante
        agora_msg = agora + timedelta(seconds=int(time.monotonic() - inicio))
        situacao, motivo = _enviar(conn, config, msg, agora_msg)
        with conn:
            conn.execute("UPDATE agente_mensagens SET situacao = ?, motivo = ?, resolvida_em = ? WHERE id = ?",
                         (situacao, motivo, banco.agora_txt(agora_msg), msg["id"]))
        resumo[contador[situacao]] += 1
        logger.info(f"mensagem {msg['id']} ({msg['chave']}): {situacao}")
    return resumo


def listar(conn: sqlite3.Connection, dias: int = 14) -> list[dict]:
    """Mensagens dos ultimos `dias` dias, a mais nova primeiro."""
    desde = banco.agora_txt(datetime.now() - timedelta(days=dias))
    return [dict(r) for r in conn.execute(
        "SELECT * FROM agente_mensagens WHERE criada_em >= ? ORDER BY criada_em DESC, id DESC", (desde,))]

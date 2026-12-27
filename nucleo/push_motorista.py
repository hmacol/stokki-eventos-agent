# -*- coding: utf-8 -*-
"""Push "sua rota mudou" (19/12/2026): o painel mexeu numa rota ja enviada -> o motorista
dela recebe uma notificacao (Expo push) com som, mesmo com o app fechado.

Agrupado por rota: cada `avisar` reinicia uma espera de ESPERA_S; passada a espera sem
mudanca nova, sai UM aviso com o resumo. A espera fica em memoria (reinicio do painel nessa
janela perde o aviso; o app mostra a mudanca ao abrir). Nada aqui levanta nem atrasa o clique.
Atras da chave `api_motorista.push_rota_mudou.ativo` (desligada: so registra DESLIGADO)."""
import logging
import threading
from pathlib import Path

import requests

from nucleo import banco

logger = logging.getLogger("nucleo.push_motorista")

ESPERA_S = 30
URL_EXPO = "https://exp.host/--/api/v2/push/send"
CHAVE = "api_motorista.push_rota_mudou.ativo"
TITULO = "Sua rota mudou"
TIPOS = ("pedido_saiu", "pedido_entrou", "ordem", "rota_cancelada", "motorista_saiu", "motorista_entrou")
_PREFIXOS_TOKEN = ("ExponentPushToken[", "ExpoPushToken[")

_trava = threading.Lock()
_pendentes: dict = {}


# ── pontos de injecao (testes) ────────────────────────────────────────────────

def _config() -> dict:
    from nucleo import ponte_vuupt
    return ponte_vuupt._config_projeto()


def _db_path() -> Path:
    return banco.DB_PATH


def _enviar_http(mensagens: list) -> list:
    resp = requests.post(URL_EXPO, json=mensagens, timeout=10,
                         headers={"Accept": "application/json", "Content-Type": "application/json"})
    resp.raise_for_status()
    return (resp.json() or {}).get("data") or []


def _ligada() -> bool:
    import chaves_sistema
    return chaves_sistema.ligado(_config(), CHAVE)


# ── fila por rota ─────────────────────────────────────────────────────────────

def _limpar_pendentes() -> None:
    with _trava:
        for item in _pendentes.values():
            item["timer"].cancel()
        _pendentes.clear()


def avisar(vuupt_route_id: int, tipo: str, agent_id: int | None = None, quantidade: int = 1) -> None:
    """Registra a mudanca e (re)inicia a espera da rota. Nunca levanta."""
    try:
        if tipo not in TIPOS:
            raise ValueError(f"tipo invalido: {tipo!r}")
        if tipo.startswith("motorista_") and agent_id is None:
            raise ValueError(f"{tipo} exige agent_id")
        rota = int(vuupt_route_id)
        with _trava:
            item = _pendentes.get(rota)
            if item is None:
                item = _pendentes[rota] = {"contagem": {}, "saiu": set(), "entrou": set(), "timer": None}
            if item["timer"] is not None:
                item["timer"].cancel()
            if tipo == "motorista_saiu":
                item["saiu"].add(int(agent_id))
            elif tipo == "motorista_entrou":
                item["entrou"].add(int(agent_id))
            else:
                item["contagem"][tipo] = item["contagem"].get(tipo, 0) + max(1, int(quantidade))
            item["timer"] = threading.Timer(ESPERA_S, _disparar_timer, args=(rota,))
            item["timer"].daemon = True
            item["timer"].start()
    except Exception as e:  # noqa: BLE001
        logger.warning("push rota %s (%s) nao agendado: %s", vuupt_route_id, tipo, e)


def _disparar_timer(rota: int) -> None:
    disparar_agora(rota)


def disparar_agora(vuupt_route_id: int) -> None:
    """Cancela a espera da rota e envia o resumo ja. Nunca levanta."""
    try:
        with _trava:
            item = _pendentes.pop(int(vuupt_route_id), None)
        if item is None:
            return
        item["timer"].cancel()
        _processar(int(vuupt_route_id), item)
    except Exception:  # noqa: BLE001
        logger.exception("push rota %s: falha ao processar", vuupt_route_id)


# ── texto e envio ─────────────────────────────────────────────────────────────

def _plural(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _corpo_generico(nome: str, contagem: dict) -> str | None:
    if contagem.get("rota_cancelada"):
        return f"A rota {nome} foi cancelada."
    partes = []
    if contagem.get("pedido_saiu"):
        n = contagem["pedido_saiu"]
        partes.append(_plural(n, "pedido saiu", "pedidos saíram"))
    if contagem.get("pedido_entrou"):
        n = contagem["pedido_entrou"]
        partes.append(_plural(n, "pedido entrou", "pedidos entraram"))
    if contagem.get("ordem"):
        partes.append("a ordem das paradas mudou")
    if not partes:
        return None
    return f"Rota {nome}: {', '.join(partes)}. Abra o app para ver."


def _garantir_tabela(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS nucleo_push_enviados (
        id INTEGER PRIMARY KEY AUTOINCREMENT, criado_em TEXT, vuupt_route_id INTEGER, agent_id INTEGER,
        resumo TEXT, titulo TEXT, corpo TEXT, status TEXT, detalhe TEXT)""")


def _registrar(registros: list) -> None:
    """registros: (rota, agent_id, resumo, corpo, status, detalhe). Transacao curta, depois do POST."""
    if not registros:
        return
    conn = banco.abrir(_db_path())
    try:
        _garantir_tabela(conn)
        agora = banco.agora()
        conn.executemany(
            "INSERT INTO nucleo_push_enviados (criado_em, vuupt_route_id, agent_id, resumo, titulo, corpo, status, detalhe) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(agora, r[0], r[1], r[2], TITULO, r[3], r[4], r[5]) for r in registros])
        conn.commit()
    finally:
        conn.close()


def _processar(rota: int, item: dict) -> None:
    conn = banco.abrir(_db_path())
    try:
        linha = conn.execute("SELECT nome, agent_id FROM nucleo_rotas WHERE vuupt_route_id = ? ORDER BY id DESC LIMIT 1",
                             (rota,)).fetchone()
        if linha is None:
            return
        nome = linha[0] or f"#{rota}"
        agent_atual = linha[1]
        resumo = ",".join(f"{t}={n}" for t, n in sorted(item["contagem"].items()))
        resumo += ("," if resumo else "") + ",".join(
            [f"saiu={a}" for a in sorted(item["saiu"])] + [f"entrou={a}" for a in sorted(item["entrou"])])

        destinos = [(a, f"A rota {nome} não é mais sua.") for a in sorted(item["saiu"])]
        destinos += [(a, f"Você recebeu a rota {nome}.") for a in sorted(item["entrou"])]
        generico = _corpo_generico(nome, item["contagem"])
        if generico and agent_atual is not None and agent_atual not in item["saiu"] | item["entrou"]:
            destinos.append((agent_atual, generico))
        if not destinos:
            return

        ligada = _ligada()
        registros, mensagens = [], []   # mensagens: (agent_id, corpo, token)
        for agent, corpo in destinos:
            if not ligada:
                registros.append((rota, agent, resumo, corpo, "DESLIGADO", None))
                continue
            achado = conn.execute("SELECT push_token FROM motoristas WHERE agent_id = ? AND ativo = 1", (agent,)).fetchone()
            token = (achado[0] or "").strip() if achado else ""
            if not token.startswith(_PREFIXOS_TOKEN):
                registros.append((rota, agent, resumo, corpo, "SEM_TOKEN", None))
                continue
            mensagens.append((agent, corpo, token))
    finally:
        conn.close()   # nada de transacao aberta durante o POST

    apagar = []
    if mensagens:
        corpos = [{"to": t, "title": TITULO, "body": c, "sound": "default", "priority": "high",
                   "data": {"vuupt_route_id": rota}} for _, c, t in mensagens]
        try:
            tickets = _enviar_http(corpos)
        except Exception as e:  # noqa: BLE001
            logger.warning("push rota %s: envio falhou: %s", rota, e)
            tickets = None
            for agent, corpo, _ in mensagens:
                registros.append((rota, agent, resumo, corpo, "ERRO", str(e)[:300]))
        if tickets is not None:
            for i, (agent, corpo, _) in enumerate(mensagens):
                ticket = tickets[i] if i < len(tickets) else {}
                if ticket.get("status") == "ok":
                    registros.append((rota, agent, resumo, corpo, "ENVIADO", ticket.get("id")))
                    continue
                erro = (ticket.get("details") or {}).get("error")
                registros.append((rota, agent, resumo, corpo, "ERRO",
                                  f"{erro or 'sem ticket'}: {ticket.get('message') or ''}"[:300]))
                if erro == "DeviceNotRegistered":
                    apagar.append(agent)

    conn = banco.abrir(_db_path())
    try:
        _garantir_tabela(conn)
        for agent in apagar:
            conn.execute("UPDATE motoristas SET push_token = NULL WHERE agent_id = ?", (agent,))
        conn.commit()
    finally:
        conn.close()
    _registrar(registros)

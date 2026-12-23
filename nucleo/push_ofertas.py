# -*- coding: utf-8 -*-
"""
nucleo/push_ofertas.py

Push (Expo) pro motorista quando uma oferta de rota passa a aparecer pra ele no app
(Hugo, 23/12): a mesma lista da aba Ofertas (operacao.listar_ofertas), entao vale pras duas
origens (rascunho publicado no planejamento, com as ondas de prioridade, e rota enviada que
ficou sem aceite). Cada oferta avisa cada motorista UMA vez por publicacao: republicar a rota
(oferta nova gravada) avisa de novo. Quem tem varias novas recebe um push so.

Atras da chave api_motorista.push_ofertas.ativo (/liberacoes). Desligada, nao registra nada:
ao ligar, quem tem oferta aberta e ainda nao viu push recebe.

Uso (timer stokki-push-ofertas, a cada 2 min):
    venv/bin/python nucleo/push_ofertas.py [--modo-teste]
"""
import argparse
import logging
import sqlite3
import sys
from datetime import date
from pathlib import Path

import requests

_RAIZ = Path(__file__).parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

import chaves_sistema
from nucleo import banco, operacao, ponte_vuupt
from nucleo.ofertas_rota_enviada import ID_BASE

logger = logging.getLogger(__name__)

CHAVE = "api_motorista.push_ofertas.ativo"
URL_EXPO = "https://exp.host/--/api/v2/push/send"
TITULO = "Rota aberta para você"
_PREFIXOS_TOKEN = ("ExponentPushToken[", "ExpoPushToken[")


def _enviar_http(mensagens: list) -> list:
    resp = requests.post(URL_EXPO, json=mensagens, timeout=10,
                         headers={"Accept": "application/json", "Content-Type": "application/json"})
    resp.raise_for_status()
    return (resp.json() or {}).get("data") or []


def _garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS nucleo_push_ofertas (
        agent_id INTEGER NOT NULL, oferta_id INTEGER NOT NULL, versao TEXT NOT NULL,
        criado_em TEXT, status TEXT, detalhe TEXT,
        PRIMARY KEY (agent_id, oferta_id, versao))""")


def _versao(conn: sqlite3.Connection, oferta_id: int) -> str:
    """Muda quando a oferta e publicada de novo (a linha e regravada com criado_em novo)."""
    if oferta_id >= ID_BASE:
        linha = conn.execute("SELECT criado_em FROM nucleo_ofertas_rota WHERE rota_id = ?", (oferta_id - ID_BASE,)).fetchone()
    else:
        linha = conn.execute("SELECT criado_em FROM ofertas_rota WHERE rascunho_id = ?", (oferta_id,)).fetchone()
    return str(linha[0]) if linha and linha[0] else ""


def _data_curta(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m")
    except (TypeError, ValueError):
        return ""


def _corpo(novas: list[dict]) -> str:
    if len(novas) == 1:
        dia = _data_curta(novas[0].get("data_alvo"))
        return f"Rota de {dia} aberta para você. Toque para ver e escolher." if dia else \
            "Tem uma rota aberta para você. Toque para ver e escolher."
    return f"{len(novas)} rotas abertas para você. Toque para ver e escolher."


def novas_por_motorista(conn: sqlite3.Connection) -> dict[int, tuple[str, list[dict], list[tuple[int, str]]]]:
    """{agent_id: (token, ofertas novas, [(oferta_id, versao)])} so de motorista ativo com token do app."""
    saida = {}
    for m in conn.execute("SELECT agent_id, push_token FROM motoristas WHERE ativo = 1 AND agent_id IS NOT NULL "
                          "AND push_token IS NOT NULL ORDER BY agent_id").fetchall():
        token = (m["push_token"] or "").strip()
        if not token.startswith(_PREFIXOS_TOKEN):
            continue
        abertas = operacao.listar_ofertas(conn, m["agent_id"])["abertas"]
        novas, chaves = [], []
        for o in abertas:
            versao = _versao(conn, o["rascunho_id"])
            if conn.execute("SELECT 1 FROM nucleo_push_ofertas WHERE agent_id = ? AND oferta_id = ? AND versao = ?",
                            (m["agent_id"], o["rascunho_id"], versao)).fetchone():
                continue
            novas.append(o)
            chaves.append((o["rascunho_id"], versao))
        if novas:
            saida[m["agent_id"]] = (token, novas, chaves)
    return saida


LINK_OFERTA = "https://app.freshhub.com.br/motorista/abrir/oferta"
_WA_FINAL = ("enviado", "sem_telefone", "numero_sem_whatsapp")   # o resto tenta de novo na rodada seguinte


def _texto_whatsapp(d: dict) -> str:
    resumo = d.get("resumo") or {}
    dia = _data_curta(d["data_alvo"])
    n = int(resumo.get("total_paradas") or len(d["paradas"]) or 0)
    linhas = [f"Nova rota disponível {dia}".strip(),
              f"{n} entrega{'s' if n != 1 else ''}" + (f", saída {d['saida']}" if d.get("saida") else "")]
    if resumo.get("regiao"):
        linhas.append(str(resumo["regiao"]))
    if d.get("valor_aproximado") is not None:
        linhas.append("Valor aprox. R$ " + f"{d['valor_aproximado']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                      + (f" ({d['km']:.0f} km" + (", com o retorno até a base)" if d.get("volta_conta") else ")") if d.get("km") else ""))
    linhas.append(d["beneficios"])
    if d.get("pagamento"):
        linhas.append(f"Pagamento: {d['pagamento']}")
    linhas.append(f"Ver a rota completa e pegar: {LINK_OFERTA}/{d['rascunho_id']}")
    return "\n".join(linhas)


def whatsapp_piloto(conn: sqlite3.Connection, config: dict, modo_teste: bool = False, enviar=None) -> int:
    """WhatsApp de rota nova com link direto, só pro piloto (usuário de teste), uma vez por oferta publicada."""
    from nucleo import oferta_detalhe
    _garantir_tabela(conn)
    mandados = 0
    for agent_id in sorted(oferta_detalhe.PILOTO):
        m = conn.execute("SELECT telefone FROM motoristas WHERE agent_id = ? AND ativo = 1", (agent_id,)).fetchone()
        if m is None:
            continue
        for o in operacao.listar_ofertas(conn, agent_id)["abertas"]:
            versao = "wa:" + _versao(conn, o["rascunho_id"])
            if conn.execute("SELECT 1 FROM nucleo_push_ofertas WHERE agent_id = ? AND oferta_id = ? AND versao = ?",
                            (agent_id, o["rascunho_id"], versao)).fetchone():
                continue
            d = oferta_detalhe.detalhe(conn, agent_id, o["rascunho_id"], ((config or {}).get("google_maps") or {}).get("api_key"))
            if d is None:
                continue
            texto = _texto_whatsapp(d)
            if modo_teste:
                print(f"[modo teste] WhatsApp pro agente {agent_id}:\n{texto}")
                continue
            if enviar is None:
                from notificar_whatsapp import avisar_motorista_oferta as enviar
            situacao = enviar(o["rascunho_id"], agent_id, m["telefone"], texto, config)
            logger.info("WhatsApp de rota nova (oferta %s, agente %s): %s", o["rascunho_id"], agent_id, situacao)
            if situacao in _WA_FINAL:
                conn.execute("INSERT OR IGNORE INTO nucleo_push_ofertas (agent_id, oferta_id, versao, criado_em, status, detalhe) "
                             "VALUES (?, ?, ?, ?, ?, ?)", (agent_id, o["rascunho_id"], versao, banco.agora(), situacao.upper(), None))
                conn.commit()
            if situacao == "enviado":
                mandados += 1
    return mandados


def rodar(conn: sqlite3.Connection, config: dict, modo_teste: bool = False, enviar=None, enviar_whatsapp=None) -> dict:
    stats = {"motoristas": 0, "ofertas": 0, "enviados": 0, "erros": 0, "whatsapp": 0}
    if not chaves_sistema.ligado(config, CHAVE) and not modo_teste:
        return stats
    _garantir_tabela(conn)
    stats["whatsapp"] = whatsapp_piloto(conn, config, modo_teste, enviar_whatsapp)
    fila = novas_por_motorista(conn)
    if not fila:
        return stats
    stats["motoristas"] = len(fila)
    stats["ofertas"] = sum(len(v[1]) for v in fila.values())
    if modo_teste:
        for agent_id, (_, novas, _) in fila.items():
            print(f"[modo teste] push pro agente {agent_id}: {_corpo(novas)}")
        return stats

    agentes = list(fila)
    mensagens = [{"to": fila[a][0], "title": TITULO, "body": _corpo(fila[a][1]), "sound": "default",
                  "priority": "high", "channelId": "default", "data": {"tela": "ofertas"}} for a in agentes]
    try:
        tickets = (enviar or _enviar_http)(mensagens)
    except Exception as e:  # noqa: BLE001
        logger.warning("push de ofertas: envio falhou: %s", e)
        stats["erros"] = len(agentes)      # nada gravado: a proxima rodada tenta de novo
        return stats
    agora = banco.agora()
    for i, agent_id in enumerate(agentes):
        ticket = tickets[i] if i < len(tickets) else {}
        if ticket.get("status") == "ok":
            status, detalhe = "ENVIADO", ticket.get("id")
            stats["enviados"] += 1
        else:
            erro = (ticket.get("details") or {}).get("error")
            status, detalhe = "ERRO", f"{erro or 'sem ticket'}: {ticket.get('message') or ''}"[:300]
            stats["erros"] += 1
            if erro == "DeviceNotRegistered":
                conn.execute("UPDATE motoristas SET push_token = NULL WHERE agent_id = ?", (agent_id,))
        # grava mesmo no ERRO: erro de ticket costuma ser permanente e repetir a cada 2 min seria spam
        conn.executemany(
            "INSERT OR IGNORE INTO nucleo_push_ofertas (agent_id, oferta_id, versao, criado_em, status, detalhe) VALUES (?, ?, ?, ?, ?, ?)",
            [(agent_id, oid, versao, agora, status, detalhe) for oid, versao in fila[agent_id][2]])
    conn.commit()
    return stats


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Push pro motorista quando uma oferta de rota passa a aparecer pra ele.")
    parser.add_argument("--modo-teste", action="store_true", help="mostra quem seria avisado; nao envia nem grava")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    config = ponte_vuupt._config_projeto()
    conn = banco.conectar()
    try:
        stats = rodar(conn, config, modo_teste=args.modo_teste)
        if any(stats.values()):
            logger.info("Push de ofertas: %s", stats)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

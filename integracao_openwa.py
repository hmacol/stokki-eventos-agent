# -*- coding: utf-8 -*-
"""
integracao_openwa.py

Envio de WhatsApp pelo gateway OpenWA (github.com/rmyndharis/OpenWA,
auto-hospedado, nao-oficial) -- usado SO pelas notificacoes internas
(notificar_whatsapp.py). Nao tem relacao com a central de atendimento,
que usa a Evolution API (integracao_evolution.py).

O numero pareado e o do proprio Hugo (decisao dele, 28/09/2026, risco de
banimento aceito). Por isso o volume e controlado em notificar_whatsapp.py
e aqui nao existe reenvio.

config.yaml (nao versionado):
    whatsapp_notificacoes:
        base_url: "http://127.0.0.1:2785/api"   # gateway nunca e exposto pelo Caddy
        api_key: "..."                          # chave de papel operator
        sessao: "..."                           # id (UUID) da sessao no gateway
"""
import logging
from datetime import datetime

import requests

logger = logging.getLogger(__name__)

_TIMEOUT = 15


def configurado(cfg: dict | None) -> bool:
    if not cfg:
        return False
    return all(cfg.get(chave) for chave in ("base_url", "api_key", "sessao"))


def enviar_texto(cfg: dict, chat_id: str, texto: str,
                 mencoes: list[str] | None = None) -> tuple[bool, str | None]:
    """POST /sessions/{sessao}/messages/send-text. `chat_id` no formato do
    WhatsApp ('<numero>@g.us' pra grupo, '<telefone>@c.us' pra pessoa).
    Nunca levanta excecao -- qualquer falha vira (False, None). Retorna
    (sucesso, id da mensagem no gateway). `mencoes`: numeros so com digitos a
    marcar; o texto precisa trazer '@<numero>' de cada um."""
    if not configurado(cfg) or not chat_id or not texto:
        return False, None
    url = f"{cfg['base_url'].rstrip('/')}/sessions/{cfg['sessao']}/messages/send-text"
    corpo = {"chatId": chat_id, "text": texto}
    if mencoes:
        corpo["mentions"] = [f"{numero}@c.us" for numero in mencoes]
    try:
        resp = requests.post(url, json=corpo,
                             headers={"X-API-Key": cfg["api_key"]}, timeout=_TIMEOUT)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning(f"Falha ao enviar WhatsApp pelo OpenWA: {exc}")
        return False, None
    try:
        dados = resp.json()
    except ValueError:
        dados = None
    return True, dados.get("messageId") if isinstance(dados, dict) else None


def numero_existe(cfg: dict, numero: str) -> bool | None:
    """GET /sessions/{sessao}/contacts/check/{numero}: o numero tem conta no
    WhatsApp? O send-text devolve 201 mesmo pra numero que nao existe, por
    isso a consulta antes de falar com um cliente (nono digito etc.).
    True/False pela resposta; None quando o gateway nao soube responder
    (503, sessao fora, erro de rede) -- quem chama decide se tenta depois."""
    if not configurado(cfg) or not numero:
        return None
    url = f"{cfg['base_url'].rstrip('/')}/sessions/{cfg['sessao']}/contacts/check/{numero}"
    try:
        resp = requests.get(url, headers={"X-API-Key": cfg["api_key"]}, timeout=_TIMEOUT)
        resp.raise_for_status()
        dados = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning(f"Falha ao consultar numero no OpenWA: {exc}")
        return None
    if not isinstance(dados, dict) or "exists" not in dados:
        return None
    return bool(dados["exists"])


def listar_grupos(cfg: dict) -> list[dict] | None:
    """GET /sessions/{sessao}/groups: lista de {id, name, ...}. Aceita lista
    pura ou envelope {"data": [...]}. None quando o gateway nao respondeu
    (diferente de lista vazia)."""
    if not configurado(cfg):
        return None
    url = f"{cfg['base_url'].rstrip('/')}/sessions/{cfg['sessao']}/groups"
    try:
        resp = requests.get(url, headers={"X-API-Key": cfg["api_key"]}, timeout=_TIMEOUT)
        resp.raise_for_status()
        dados = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning(f"Falha ao listar grupos no OpenWA: {exc}")
        return None
    if isinstance(dados, dict):
        dados = dados.get("data")
    return dados if isinstance(dados, list) else None


def listar_mensagens(cfg: dict, chat_id: str, desde: datetime,
                     max_paginas: int = 3,
                     incluir_enviadas: bool = False) -> list[dict] | None:
    """GET /sessions/{sessao}/messages: mensagens recebidas do chat (e, com
    `incluir_enviadas`, as que sairam da propria conta) a partir
    de `desde` (hora local), da mais antiga pra mais nova, como o gateway
    manda. A v0.23.8 ignora since/direction/orderBy e devolve da mais nova
    pra mais antiga: pagina por offset e filtra aqui. None quando qualquer
    pagina falha ou quando as `max_paginas` vieram cheias sem chegar a
    `desde` (nunca devolve lista pela metade)."""
    if not chat_id:
        return None
    return _listar_mensagens(cfg, {"chatId": chat_id}, desde, max_paginas, incluir_enviadas)


def listar_mensagens_da_sessao(cfg: dict, desde: datetime, max_paginas: int = 5,
                               incluir_enviadas: bool = False) -> list[dict] | None:
    """Como listar_mensagens, mas de todos os chats da conta numa leitura so (a
    rota sem chatId; cada item traz o seu `chatId`). Existe porque o gateway
    limita as requisicoes por origem (padrao 10/s, 100/min, 1000/h, somando
    leituras e envios): ler grupo a grupo, todo minuto, estoura o limite."""
    return _listar_mensagens(cfg, {}, desde, max_paginas, incluir_enviadas)


def _listar_mensagens(cfg: dict, filtro: dict, desde: datetime, max_paginas: int,
                      incluir_enviadas: bool) -> list[dict] | None:
    if not configurado(cfg):
        return None
    url = f"{cfg['base_url'].rstrip('/')}/sessions/{cfg['sessao']}/messages"
    corte = desde.timestamp()
    recebidas = []
    for pagina in range(max_paginas):
        try:
            resp = requests.get(url, params={**filtro, "limit": 100, "offset": pagina * 100},
                                headers={"X-API-Key": cfg["api_key"]}, timeout=_TIMEOUT)
            resp.raise_for_status()
            dados = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning(f"Falha ao listar mensagens no OpenWA: {exc}")
            return None
        if isinstance(dados, dict):
            dados = dados.get("messages")
        if not isinstance(dados, list):
            return None
        com_hora = [m for m in dados if isinstance(m.get("timestamp"), (int, float))]
        recebidas += [m for m in com_hora
                      if m["timestamp"] >= corte
                      and (incluir_enviadas or m.get("direction") != "outgoing")]
        if len(dados) < 100 or any(m["timestamp"] < corte for m in com_hora):
            break
    else:   # acabaram as paginas sem chegar ao corte: pode haver mensagem mais antiga que nao veio
        logger.warning(f"Leitura no OpenWA passou de {max_paginas} paginas cheias sem chegar ao corte: tratada como falha")
        return None
    return sorted(recebidas, key=lambda m: m["timestamp"])


def telefone_do_lid(cfg: dict, lid: str) -> str | None:
    """GET /sessions/{sessao}/contacts/{lid}/phone: telefone (so digitos) de
    um remetente de grupo, que vem como '<numero>@lid'. None em qualquer
    falha."""
    if not configurado(cfg) or not lid:
        return None
    url = f"{cfg['base_url'].rstrip('/')}/sessions/{cfg['sessao']}/contacts/{lid}/phone"
    try:
        resp = requests.get(url, headers={"X-API-Key": cfg["api_key"]}, timeout=_TIMEOUT)
        resp.raise_for_status()
        dados = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning(f"Falha ao converter @lid no OpenWA: {exc}")
        return None
    if not isinstance(dados, dict):
        return None
    return "".join(c for c in str(dados.get("phone") or "") if c.isdigit()) or None


def grupo(cfg: dict, grupo_id: str) -> dict | None:
    """GET /sessions/{sessao}/groups/{id}: name, locked, participants
    [{id, number, isAdmin}]. None quando o gateway nao soube responder."""
    if not configurado(cfg) or not grupo_id:
        return None
    url = f"{cfg['base_url'].rstrip('/')}/sessions/{cfg['sessao']}/groups/{grupo_id}"
    try:
        resp = requests.get(url, headers={"X-API-Key": cfg["api_key"]}, timeout=_TIMEOUT)
        resp.raise_for_status()
        dados = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning(f"Falha ao ler grupo no OpenWA: {exc}")
        return None
    return dados if isinstance(dados, dict) else None


def renomear_grupo(cfg: dict, grupo_id: str, nome: str) -> tuple[bool, str | None]:
    """PUT /sessions/{sessao}/groups/{id}/subject com {"subject": nome}.
    Nunca levanta excecao. Retorna (sucesso, motivo da falha): motivo
    "sem_permissao" (403, exige admin), "incerto" (503, o WhatsApp nao
    confirmou: a troca pode ou nao ter sido feita) ou o texto curto do erro."""
    if not configurado(cfg) or not grupo_id or not nome:
        return False, "sem config, grupo ou nome"
    url = f"{cfg['base_url'].rstrip('/')}/sessions/{cfg['sessao']}/groups/{grupo_id}/subject"
    try:
        resp = requests.put(url, json={"subject": nome},
                            headers={"X-API-Key": cfg["api_key"]}, timeout=_TIMEOUT)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning(f"Falha ao renomear grupo no OpenWA: {exc}")
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status == 403:
            return False, "sem_permissao"
        if status == 503:
            return False, "incerto"
        return False, str(exc)
    return True, None

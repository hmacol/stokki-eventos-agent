# -*- coding: utf-8 -*-
"""
Regra unica de edicao de rota ja enviada a Vuupt: quem pode sair da rota,
se a rota ja comecou, trocar motorista/carro, adicionar pedidos e mudar a ordem.

Sempre le a rota AO VIVO (GET /routes/{id}?include=services): o card da tela
pode estar velho. A Vuupt aceita tirar ate pedido entregue (e ele perde o
route_id, estragando romaneio/km/financeiro), entao quem trava e este modulo.
"""
import logging
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import requests

import rotas_client

logger = logging.getLogger(__name__)

STATUS_PODE_SAIR = frozenset({"not_assigned", "assigned", "accepted"})
STATUS_COMECADO = frozenset({"on_route", "arrived", "done"})
_STATUS_ROTA_COMECADA = frozenset({"started", "finished"})
STATUS_ROTA_ENCERRADA = frozenset({"finished", "canceled"})
_STATUS_ROTA_ENCERRADA = STATUS_ROTA_ENCERRADA


# Checklist de carregamento do app (revisao de seguranca 22/11, M1/M2): caminho
# interativo devolve mensagem curta em 429/timeout; a rota tem que ser do motorista.
MSG_VUUPT_OCUPADA = "Vuupt ocupada, tente de novo em instantes."
MSG_VUUPT_SEM_RESPOSTA = "Vuupt não respondeu a tempo, tente de novo em instantes."
MSG_ROTA_DE_OUTRO = "Esta rota não é mais sua. Fale com a logística."
MSG_TEMPO_ESGOTADO = "Tempo esgotado, tente de novo."


class ErroEdicao(Exception):
    pass


def _erro_curto(e: Exception) -> str | None:
    """429 ou timeout da Vuupt -> mensagem curta pro motorista; outro erro -> None."""
    resposta = getattr(e, "response", None)
    if resposta is not None and getattr(resposta, "status_code", None) == 429:
        return MSG_VUUPT_OCUPADA
    if isinstance(e, requests.exceptions.Timeout):
        return MSG_VUUPT_SEM_RESPOSTA
    return None


def _rota_do_corpo(corpo) -> dict:
    if not isinstance(corpo, dict):
        return {}
    for chave in ("route", "data"):
        valor = corpo.get(chave)
        if isinstance(valor, dict):
            return valor
    return corpo


def _servicos_do_corpo(rota: dict) -> list[dict]:
    sv = rota.get("services")
    if isinstance(sv, dict):
        return sv.get("data", []) or []
    if isinstance(sv, list):
        return sv
    return []


def _espelhar_no_nucleo(token: str, route_id: int) -> threading.Thread:
    """A Vuupt aceitou a alteracao: refaz o espelho dessa rota no nucleo ja (10/12), porque e de
    la que o app do motorista le e a rodada so passa a cada 15/30 min. Em outra linha de execucao
    (nao atrasa o clique nem o checklist do app) e sem nunca levantar: falhou, a rodada cobre.
    Nao e daemon: script de lote espera o espelho terminar antes de sair."""
    def _rodar():
        try:
            from nucleo.sincronizar_vuupt import espelhar_rota_agora
            espelhar_rota_agora(token, route_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Rota {route_id}: espelho imediato no nucleo falhou ({e}); fica pra rodada.")
    linha = threading.Thread(target=_rodar, name=f"espelhar-rota-{route_id}")
    linha.start()
    return linha


def ler_rota(token: str, route_id: int, interativo: bool = False) -> dict:
    """Le a rota ao vivo. Levanta ErroEdicao se sumiu (404) ou a consulta falhar.
    `interativo`: 1 tentativa, timeout curto (rotas_client._chamar) e mensagem curta em 429/timeout."""
    extra = {"interativo": True} if interativo else {}
    try:
        corpo = rotas_client.buscar_rota(token, route_id, include=["services"], **extra)
    except Exception as e:
        resposta = getattr(e, "response", None)
        if resposta is not None and getattr(resposta, "status_code", None) == 404:
            raise ErroEdicao(f"Rota #{route_id} não existe mais na Vuupt.")
        if interativo and _erro_curto(e):
            raise ErroEdicao(_erro_curto(e))
        raise ErroEdicao(f"Falha ao consultar a rota #{route_id} na Vuupt: {e}")
    rota = _rota_do_corpo(corpo)
    return {
        "id": rota.get("id", route_id),
        "name": rota.get("name"),
        "status": rota.get("status"),
        "agent_id": rota.get("agent_id"),
        "vehicle_id": rota.get("vehicle_id"),
        "servicos": [
            {"id": s.get("id"), "code": s.get("code"), "status": s.get("status"),
             "dimension_3": s.get("dimension_3")}
            for s in _servicos_do_corpo(rota)
        ],
    }


def rota_iniciada(rota: dict) -> bool:
    """Algum servico on_route/arrived/done, ou rota started/finished."""
    if rota.get("status") in _STATUS_ROTA_COMECADA:
        return True
    return any(s.get("status") in STATUS_COMECADO for s in rota.get("servicos", []))


def _recusa_rota_encerrada(rota: dict) -> str | None:
    if rota.get("status") in _STATUS_ROTA_ENCERRADA:
        return (f"Rota #{rota['id']} já foi encerrada (status na Vuupt: '{rota['status']}') "
                f"-- não dá pra alterar.")
    return None


def _erro_status_servico(servico: dict) -> str:
    st = servico.get("status")
    sid = servico.get("id")
    if st in ("on_route", "arrived"):
        return f"Pedido {sid} já começou (status na Vuupt: '{st}') e não pode sair da rota."
    if st == "done":
        return f"Pedido {sid} já foi concluído e não pode sair da rota."
    if st == "canceled":
        return f"Pedido {sid} está cancelado e não pode sair da rota."
    return f"Pedido {sid} com status '{st}' não pode sair da rota."


def tirar_pedido(token: str, route_id: int, service_id: int, agent_id_esperado=None,
                 interativo: bool = False, tempo_esgotado=None) -> dict:
    """Tira um pedido pendente da rota (status ao vivo). Se a rota ficaria sem
    nenhum servico e nada comecou, cancela a rota (unassign); senao DELETE.
    `agent_id_esperado` (checklist do app): a rota ao vivo tem que ser desse motorista,
    senao recusa antes de qualquer DELETE/cancel. `interativo`: ver ler_rota; 429/timeout
    voltam com "vuupt_indisponivel". `tempo_esgotado()` (opcional) e conferido entre a leitura
    e a escrita: True -> nao escreve. Sem nenhum dos tres (painel, rascunhos): comportamento de sempre."""
    extra = {"interativo": True} if interativo else {}
    try:
        rota = ler_rota(token, route_id, **extra)
    except ErroEdicao as e:
        falha = {"ok": False, "erro": str(e)}
        if interativo and str(e) in (MSG_VUUPT_OCUPADA, MSG_VUUPT_SEM_RESPOSTA):
            falha["vuupt_indisponivel"] = True
        return falha
    if agent_id_esperado is not None and str(rota.get("agent_id")) != str(agent_id_esperado):
        return {"ok": False, "erro": MSG_ROTA_DE_OUTRO, "rota_de_outro_motorista": True}
    erro = _recusa_rota_encerrada(rota)
    if erro:
        return {"ok": False, "erro": erro}

    alvo = next((s for s in rota["servicos"] if s["id"] == service_id), None)
    if alvo is None:
        # fora_da_rota: o card esta velho (outra tela ja tirou); quem chama atualiza o local
        return {"ok": False, "fora_da_rota": True, "erro": f"Pedido {service_id} não está mais nessa rota."}
    if alvo["status"] not in STATUS_PODE_SAIR:
        return {"ok": False, "erro": _erro_status_servico(alvo)}

    iniciada = rota_iniciada(rota)
    sobram = [s for s in rota["servicos"] if s["id"] != service_id]
    cancelar = not sobram and not iniciada
    if tempo_esgotado is not None and tempo_esgotado():
        return {"ok": False, "erro": MSG_TEMPO_ESGOTADO, "tempo_esgotado": True}
    try:
        if cancelar:
            rotas_client.cancelar_rota(token, route_id, services_action="unassign", **extra)
        else:
            rotas_client.remover_servico_da_rota(token, route_id, service_id, **extra)
    except Exception as e:
        curto = interativo and _erro_curto(e)
        if curto:
            return {"ok": False, "erro": curto, "vuupt_indisponivel": True}
        return {"ok": False, "erro": str(e)}
    _espelhar_no_nucleo(token, route_id)
    return {"ok": True, "rota_cancelada": cancelar, "rota_iniciada": iniciada, "servico": alvo}


def trocar_motorista_veiculo(token: str, route_id: int, agent_id, vehicle_id) -> dict:
    """Troca motorista e/ou carro. Rota iniciada: so o carro (agent_id igual ao atual)."""
    try:
        rota = ler_rota(token, route_id)
    except ErroEdicao as e:
        return {"ok": False, "erro": str(e)}
    erro = _recusa_rota_encerrada(rota)
    if erro:
        return {"ok": False, "erro": erro}
    if rota_iniciada(rota) and agent_id != rota["agent_id"]:
        return {"ok": False, "erro": "Rota já começou: só o carro pode mudar."}
    try:
        nova = rotas_client.atualizar_motorista_veiculo(token, route_id, agent_id, vehicle_id)
    except Exception as e:
        return {"ok": False, "erro": str(e)}
    _espelhar_no_nucleo(token, route_id)
    return {"ok": True, "rota": nova}


def conferir_reordenacao(token: str, route_id: int, nova_ordem: list[int], ordem_anterior: list[int],
                         travados_extra=()) -> dict:
    """Confere AO VIVO se a ordem nova das paradas pode valer (rota enviada, inclusive
    iniciada). Nao escreve nada. Pedido que o motorista ja iniciou ou finalizou (status fora
    de STATUS_PODE_SAIR, ou em `travados_extra`: comecado no app e ainda nao copiado pra
    Vuupt) tem que ficar na mesma posicao de `ordem_anterior` (a ordem que a tela mostrava).
    `mandar_vuupt`: so rota que ninguem comecou e que ainda nao esta nessa ordem -- o PUT com
    a lista em rota iniciada nunca foi provado e a ordem que vale e a do nucleo (Hugo, 09/12)."""
    try:
        rota = ler_rota(token, route_id)
    except ErroEdicao as e:
        return {"ok": False, "erro": str(e)}
    erro = _recusa_rota_encerrada(rota)
    if erro:
        return {"ok": False, "erro": erro}

    vivos = {s["id"]: s for s in rota["servicos"]}
    if (len(set(nova_ordem)) != len(nova_ordem) or set(nova_ordem) != set(vivos)
            or sorted(ordem_anterior) != sorted(nova_ordem)):
        # rota_mudou: o card esta velho (pedido entrou ou saiu por outra tela)
        return {"ok": False, "rota_mudou": True,
                "erro": f"Os pedidos da rota #{route_id} mudaram. Recarregue a tela e tente de novo."}

    travados = {sid for sid, s in vivos.items() if s["status"] not in STATUS_PODE_SAIR} | set(travados_extra)
    for posicao, sid in enumerate(ordem_anterior):
        if sid in travados and nova_ordem[posicao] != sid:
            return {"ok": False, "erro": f"Pedido {vivos[sid].get('code') or sid} já foi iniciado ou "
                                         f"finalizado pelo motorista e não pode mudar de posição."}

    comecou = rota_iniciada(rota) or bool(travados)
    return {"ok": True, "mandar_vuupt": not comecou and nova_ordem != [s["id"] for s in rota["servicos"]]}


def mandar_ordem(token: str, route_id: int, nova_ordem: list[int]) -> dict:
    """PUT /routes/{id} com a lista inteira na ordem nova. Nunca levanta: a ordem que vale
    ja esta no nucleo, a Vuupt so acompanha (dela sai o romaneio)."""
    try:
        rotas_client.atualizar_rota(token, route_id, nova_ordem)
    except Exception as e:
        return {"ok": False, "erro": str(e)}
    return {"ok": True}


def adicionar_pedidos(token: str, route_id: int, service_ids: list[int], position="end") -> dict:
    """Adiciona pedidos na rota; `falharam` traz os ids que a Vuupt recusou."""
    try:
        corpo = rotas_client.adicionar_atividades(token, route_id, service_ids, position=position)
    except Exception as e:
        return {"ok": False, "erro": str(e)}
    _espelhar_no_nucleo(token, route_id)
    falhas = ((corpo or {}).get("data") or {}).get("info", {}).get("failed") or []
    return {"ok": True, "falharam": [f.get("id") if isinstance(f, dict) else f for f in falhas]}

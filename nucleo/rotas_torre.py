# -*- coding: utf-8 -*-
"""
nucleo/rotas_torre.py

O que a Torre de Controle lê, tirado do NOSSO banco em vez da API da Vuupt (Hugo, 05/12: "passar
toda a consulta da Vuupt para o núcleo e nosso aplicativo"; a Torre levava ~8 s com cache e mais de
1 min sem). Etapa 6 de docs/referencias/2026-12-01-mapa-leituras-vuupt.md, só a parte da Torre.

Tudo sai no MESMO formato da listagem da Vuupt (GET /routes?include=services) que
painel_agentes/torre_controle.py já entende -- horários convertidos pra UTC sem fuso, como a API
devolve --, então a Torre não muda de lógica, só de fonte. Chave `torre.fonte_dados` no config.yaml
('vuupt' | 'nucleo'; ausente = vuupt). Voltar atrás é trocar a chave.

De onde vem o dado: rota operada pelo nosso app grava a execução na hora (api_motorista); rota de
quem ainda usa o app da Vuupt (e Lalamove) chega pelo espelho (nucleo/sincronizar_vuupt, xx:15 e
xx:45) -- até 30 min de atraso. Essas levam `_fora_do_app` e `_atualizado_em` pra Torre mostrar o selo.

Rota sem id na Vuupt (só no app) fica fora: as ações da Torre (encerrar, excluir pedido, marcar
entregue) usam o id da Vuupt. Hoje não existe nenhuma (05/12: provedor APP = 0).

Este módulo NÃO chama a Vuupt (nucleo/test_acoplamento_vuupt). A comparação com a Vuupt fica em
painel_agentes/torre_comparar_fontes.py.
"""
import logging
import sqlite3
from datetime import date, datetime, time, timedelta

from nucleo import banco
from nucleo.normalizacao import local_para_vuupt

logger = logging.getLogger("nucleo.rotas_torre")

FONTE_VUUPT = "vuupt"
FONTE_NUCLEO = "nucleo"

# Motorista que operou alguma rota pelo nosso app nesse intervalo conta como "usa o app": a rota dele
# que ainda não começou não leva o selo "fora do app" (operada_app só vira 1 na 1ª ação no app).
DIAS_USO_APP = 7

_STATUS_DA_SITUACAO = {
    banco.PARADA_EM_DESLOCAMENTO: "on_route",
    banco.PARADA_EM_ROTA: "arrived",
    banco.PARADA_ENTREGUE: "done",
    banco.PARADA_PARCIAL: "done",
    banco.PARADA_INSUCESSO: "done",
}
_STATUS_DA_ROTA = {
    banco.ROTA_PLANEJADA: "scheduled",
    banco.ROTA_ACEITA: "accepted",
    banco.ROTA_EM_ROTA: "started",
    banco.ROTA_CONCLUIDA: "finished",
    banco.ROTA_CANCELADA: "canceled",
}
_CONCLUIDAS = (banco.PARADA_ENTREGUE, banco.PARADA_PARCIAL, banco.PARADA_INSUCESSO)


def fonte_torre(config: dict | None) -> str:
    valor = str(((config or {}).get("torre") or {}).get("fonte_dados") or FONTE_VUUPT).strip().lower()
    if valor not in (FONTE_VUUPT, FONTE_NUCLEO):
        logger.warning("rotas_torre.fonte_desconhecida: torre.fonte_dados=%r nao existe (validas: vuupt, nucleo); "
                       "seguindo pela Vuupt", valor)
        return FONTE_VUUPT
    return valor


def _servico(parada: sqlite3.Row, rota_tem_motorista: bool) -> dict | None:
    """Parada -> serviço da listagem da Vuupt. None = a Vuupt não listaria (parada que saiu da rota)."""
    situacao = parada["situacao"]
    if situacao == banco.PARADA_CANCELADA:
        # Pedido cancelado com a rota viva continua listado na Vuupt como 'canceled'; parada que só
        # saiu da rota (fora_da_rota, done de rota cancelada...) não aparece lá.
        if parada["status_provedor"] != "canceled":
            return None
        status = "canceled"
    else:
        status = _STATUS_DA_SITUACAO.get(situacao) or ("assigned" if rota_tem_motorista else "not_assigned")
    insucesso = situacao == banco.PARADA_INSUCESSO
    codigo = parada["codigo"] or ""
    return {
        "id": parada["service_id"],
        "code": f"#{codigo}" if codigo and not codigo.startswith("#") else codigo,
        "title": parada["titulo"],
        "latitude": parada["latitude"],
        "longitude": parada["longitude"],
        "sender_id": parada["sender_id"],
        "status": status,
        "status_done": ("failed" if insucesso else "success") if status == "done" else None,
        "failed_reason_id": parada["failed_reason_id"] if insucesso else None,
        "completed_at": local_para_vuupt(parada["completed_at"]) if status == "done" else None,
        "_motivo_texto": parada["motivo_texto"] if insucesso else None,
    }


def _agentes_com_app(conn: sqlite3.Connection, ate: date) -> set:
    desde = (ate - timedelta(days=DIAS_USO_APP)).isoformat()
    return {r[0] for r in conn.execute(
        "SELECT DISTINCT agent_id FROM nucleo_rotas WHERE operada_app = 1 AND agent_id IS NOT NULL "
        "AND data_rota BETWEEN ? AND ?", (desde, ate.isoformat()))}


def rotas_periodo(data_ini: date, data_fim: date, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Rotas com data_rota de data_ini a data_fim (inclusive), no formato da listagem da Vuupt com
    include=services: `id` é o id da rota na Vuupt e `services` vem em {"data": [...]} na ordem de
    visita. Rota cancelada vem com status 'canceled' (a Torre e as estatísticas já pulam), igual à
    Vuupt quando filtra por start_at. Duas consultas, sem uma por rota: o trimestre tem milhares."""
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        ini, fim = data_ini.isoformat(), data_fim.isoformat()
        rotas = conn.execute(
            "SELECT id, vuupt_route_id, nome, agent_id, status, start_at, data_rota, operada_app, atualizado_em "
            "FROM nucleo_rotas WHERE data_rota BETWEEN ? AND ? AND vuupt_route_id IS NOT NULL "
            "ORDER BY data_rota, start_at, nome", (ini, fim)).fetchall()
        paradas_por_rota: dict[int, list] = {}
        for p in conn.execute(
                "SELECT p.rota_id, p.ordem, p.id, p.service_id, p.codigo, p.titulo, p.latitude, p.longitude, "
                "p.sender_id, p.situacao, p.status_provedor, p.failed_reason_id, p.motivo_texto, p.completed_at, "
                "p.atualizado_em FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id "
                "WHERE r.data_rota BETWEEN ? AND ? AND r.vuupt_route_id IS NOT NULL "
                "ORDER BY p.rota_id, p.ordem, p.id", (ini, fim)):
            paradas_por_rota.setdefault(p["rota_id"], []).append(p)
        com_app = _agentes_com_app(conn, data_fim)
    finally:
        if fechar:
            conn.close()

    saida = []
    for r in rotas:
        paradas = paradas_por_rota.get(r["id"], [])
        servicos = [s for s in (_servico(p, bool(r["agent_id"])) for p in paradas) if s is not None]
        atualizado = max([r["atualizado_em"] or ""] + [p["atualizado_em"] or "" for p in paradas]) or None
        saida.append({
            "id": r["vuupt_route_id"],
            "name": r["nome"],
            "agent_id": r["agent_id"],
            "status": _STATUS_DA_ROTA.get(r["status"], "scheduled"),
            "start_at": local_para_vuupt(r["start_at"] or f"{r['data_rota']} 00:00:00"),
            "services": {"data": servicos},
            # rota de quem não opera pelo nosso app: o status chega pelo espelho da Vuupt
            "_fora_do_app": not r["operada_app"] and r["agent_id"] not in com_app,
            "_atualizado_em": atualizado,
            "_rota_id_nucleo": r["id"],
        })
    return saida


def rota_por_vuupt_id(vuupt_route_id: int, conn: sqlite3.Connection | None = None) -> dict | None:
    """Nome e motorista de uma rota pelo id da Vuupt, mesmo cancelada (card da rota que perdeu a última
    parada por "Excluir da Rota")."""
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        r = conn.execute("SELECT nome, agent_id FROM nucleo_rotas WHERE vuupt_route_id = ? ORDER BY id DESC LIMIT 1",
                         (vuupt_route_id,)).fetchone()
        return {"name": r["nome"], "agent_id": r["agent_id"]} if r else None
    finally:
        if fechar:
            conn.close()


def contar_rotas_dia(dia: date, conn: sqlite3.Connection | None = None) -> int:
    """Rotas não canceladas do dia (resumo "amanhã" da Torre)."""
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        return conn.execute("SELECT count(*) FROM nucleo_rotas WHERE data_rota = ? AND status <> ?",
                            (dia.isoformat(), banco.ROTA_CANCELADA)).fetchone()[0]
    finally:
        if fechar:
            conn.close()


def concluidos(dias: list[date], conn: sqlite3.Connection | None = None,
               deslocamento_horas: int = 0) -> dict:
    """{chave do serviço: (data_iso, falha, código)} de quem foi concluído nos `dias` -- base de
    concluidos_por_dia e da sombra (que compara pedido a pedido com a Vuupt).
    Igual à contagem da Vuupt por completed_at: todo serviço concluído conta uma vez, MESMO em rota
    cancelada depois da entrega (03/12: rotas #8 e #10 canceladas às 13h22 com 8 baixas feitas), e a
    baixa sem parada concluída (feita fora de rota) vem do espelho de serviços. O espelho só entra
    sem parada concluída: o horário dele chega até 30 min depois do app e poderia cair noutro dia.

    deslocamento_horas desloca o dia pra trás (3 = o dia em UTC, como a Vuupt conta); só a sombra usa."""
    if not dias:
        return {}
    inicio = datetime.combine(min(dias), time()) - timedelta(hours=deslocamento_horas)
    fim = datetime.combine(max(dias) + timedelta(days=1), time()) - timedelta(hours=deslocamento_horas)
    faixa = (inicio.strftime("%Y-%m-%d %H:%M:%S"), fim.strftime("%Y-%m-%d %H:%M:%S"))
    marcas = ",".join("?" * len(_CONCLUIDAS))
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        paradas = conn.execute(
            f"SELECT coalesce(service_id, -id) AS chave, codigo, completed_at AS quando, situacao = ? AS falha "
            f"  FROM nucleo_paradas WHERE situacao IN ({marcas}) AND completed_at >= ? AND completed_at < ? "
            f" ORDER BY completed_at", (banco.PARADA_INSUCESSO, *_CONCLUIDAS, *faixa)).fetchall()
        fora_de_rota = conn.execute(
            f"SELECT s.vuupt_service_id AS chave, s.codigo, s.concluido_em AS quando, s.status = ? AS falha "
            f"  FROM nucleo_servicos s WHERE s.status IN (?, ?) AND s.excluido_em IS NULL "
            f"   AND s.concluido_em >= ? AND s.concluido_em < ? "
            f"   AND NOT EXISTS (SELECT 1 FROM nucleo_paradas p WHERE p.service_id = s.vuupt_service_id "
            f"                    AND p.situacao IN ({marcas}))",
            (banco.PEDIDO_INSUCESSO, banco.PEDIDO_ENTREGUE, banco.PEDIDO_INSUCESSO, *faixa, *_CONCLUIDAS)).fetchall()
    finally:
        if fechar:
            conn.close()
    saida: dict = {}
    for linha in list(paradas) + list(fora_de_rota):
        if linha["chave"] in saida:
            continue
        dia = (datetime.fromisoformat(str(linha["quando"])[:19]) + timedelta(hours=deslocamento_horas)).date()
        saida[linha["chave"]] = (dia.isoformat(), bool(linha["falha"]), linha["codigo"])
    return saida


def concluidos_por_dia(dias: list[date], conn: sqlite3.Connection | None = None,
                       deslocamento_horas: int = 0) -> dict[str, tuple[int, int]]:
    """{data_iso: (finalizados, insucessos)} pelo dia LOCAL da conclusão -- a tendência da Torre
    (regras em `concluidos`)."""
    por_dia = {d.isoformat(): [0, 0] for d in dias}
    for dia, falha, _ in concluidos(dias, conn, deslocamento_horas).values():
        if dia in por_dia:
            por_dia[dia][0] += 1
            por_dia[dia][1] += int(falha)
    return {d: (v[0], v[1]) for d, v in por_dia.items()}

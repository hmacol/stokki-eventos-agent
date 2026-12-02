# -*- coding: utf-8 -*-
"""
nucleo/resultados.py

Resultado da entrega (entregue / insucesso) lido do NUCLEO, no MESMO formato
do servico da Vuupt (GET /services), pra expedicao parar de perguntar a
Vuupt o que foi entregue (saida da Vuupt, 28/11: "manter o fluxo alimentando
a Vuupt mas nao dependendo dela").

A fonte e nucleo_paradas: e ali que o app proprio grava o resultado na hora
(rota operada_app) e onde o sync espelha a rota de quem ainda usa o app da
Vuupt. Parada de rota cancelada nao conta.

Este modulo NAO importa vuupt_client de proposito (nucleo/test_acoplamento_vuupt).
"""
import logging
import re
import sqlite3
from datetime import datetime, timedelta

from nucleo import banco, pool
from nucleo.normalizacao import FUSO_LOCAL, local_para_vuupt, normalizar_codigo

logger = logging.getLogger("nucleo.resultados")

SUCESSO = "success"
FALHA = "failed"
_SITUACOES = {SUCESSO: (banco.PARADA_ENTREGUE, banco.PARADA_PARCIAL), FALHA: (banco.PARADA_INSUCESSO,)}
_PADRAO_PS = re.compile(r"#?PS-\d+", re.IGNORECASE)
_SUFIXO_REENTREGA = re.compile(r"(\s*\(reentrega R\d+\))+\s*$", re.IGNORECASE)
# diferenca de horario que nao e divergencia: a ponte repete na Vuupt segundos depois do app
TOLERANCIA_HORARIO_S = 15 * 60

_SQL = """
SELECT p.id AS parada_id, p.service_id, p.codigo, p.titulo, p.destinatario_nome, p.endereco, p.sender_id,
       p.volume_caixas, p.situacao, p.failed_reason_id, p.motivo_texto,
       COALESCE(p.completed_at, p.atualizado_em) AS concluido_em,
       r.vuupt_route_id, r.operada_app,
       (SELECT count(*) FROM nucleo_comprovantes c WHERE c.parada_id = p.id AND c.tipo = 'CANHOTO') AS canhotos,
       (SELECT max(c.validado_em) FROM nucleo_comprovantes c
         WHERE c.parada_id = p.id AND c.tipo = 'CANHOTO') AS canhoto_validado_em
  FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id
 WHERE p.situacao IN ({marcas}) AND r.status <> ? AND p.service_id IS NOT NULL
   AND COALESCE(p.completed_at, p.atualizado_em) >= ?
 ORDER BY concluido_em DESC, p.id DESC
"""


# Concluido FORA de rota (reentrega baixada pelo painel, por exemplo): nao tem
# parada, so a linha do espelho de servicos.
_SQL_SEM_ROTA = """
SELECT NULL AS parada_id, s.vuupt_service_id AS service_id, s.codigo, NULL AS titulo, NULL AS destinatario_nome,
       NULL AS endereco, NULL AS sender_id, NULL AS volume_caixas, s.failed_reason_id, s.concluido_em,
       NULL AS vuupt_route_id, 0 AS operada_app, 0 AS canhotos, NULL AS canhoto_validado_em
  FROM nucleo_servicos s
 WHERE s.status = ? AND s.excluido_em IS NULL AND s.concluido_em >= ?
   AND NOT EXISTS (SELECT 1 FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id
                    WHERE p.service_id = s.vuupt_service_id AND r.status <> ? AND p.situacao <> ?)
"""
_STATUS_SEM_ROTA = {SUCESSO: banco.PEDIDO_ENTREGUE, FALHA: banco.PEDIDO_INSUCESSO}


def _servico(parada, pedido, status_done: str) -> dict:
    codigo = normalizar_codigo(parada["codigo"])
    # nucleo_pedidos tem 1 linha por CODIGO: reentrega com o mesmo codigo e outro
    # servico (outro endereco, outra nota) -- ai a linha nao e deste servico
    if pedido is not None and pedido["vuupt_service_id"] in (None, parada["service_id"]):
        servico = pool.pedido_para_servico(pedido)
    else:
        servico = {"customer": {}, "note": None}
    # o retrato da parada (o que o motorista atendeu) vale sobre o pedido de hoje,
    # que o pipeline continua atualizando depois da entrega
    for chave, coluna in (("title", "titulo"), ("address", "endereco"), ("sender_id", "sender_id"),
                          ("dimension_3", "volume_caixas")):
        if parada[coluna] is not None or chave not in servico:
            servico[chave] = parada[coluna]
    if parada["destinatario_nome"] or "name" not in servico["customer"]:
        # a parada espelhada herda do titulo o "(reentrega R1)": nao e parte do nome
        nome = _SUFIXO_REENTREGA.sub("", parada["destinatario_nome"] or "") or None
        servico["customer"] = {**servico["customer"], "name": nome}
    canhotos = int(parada["canhotos"] or 0)
    servico.update({
        "id": parada["service_id"],
        "code": f"#{codigo}",
        "status": "done",
        "status_done": status_done,
        "completed_at": local_para_vuupt(parada["concluido_em"]),
        "failed_reason_id": parada["failed_reason_id"] if status_done == FALHA else None,
        "route_id": parada["vuupt_route_id"],
        # id NEGATIVO (-parada): canhoto do NOSSO servidor, nunca um checklist da Vuupt
        "checklistAnswers": {"data": [{"id": -parada["parada_id"], "images_quantity": canhotos,
                                       "validated_at": parada["canhoto_validado_em"]}] if canhotos else []},
        "_fonte": pool.FONTE_NUCLEO,
        "_parada_id": parada["parada_id"],
        "_operada_app": bool(parada["operada_app"]),
    })
    return servico


def listar_concluidos(status_done: str, horas: int, conn: sqlite3.Connection | None = None,
                      agora: datetime | None = None) -> list[dict]:
    """Concluidos nas ultimas `horas`, um por servico (o mais recente), so
    codigos PS, do mais novo pro mais antigo: paradas de rota e, sem parada
    viva, o que foi baixado fora de rota. status_done: 'success' (entregue e
    parcial) ou 'failed' (insucesso)."""
    situacoes = _SITUACOES[status_done]
    limite = ((agora or datetime.now(FUSO_LOCAL)) - timedelta(hours=horas)).strftime("%Y-%m-%d %H:%M:%S")
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        paradas = conn.execute(_SQL.format(marcas=",".join("?" * len(situacoes))),
                               (*situacoes, banco.ROTA_CANCELADA, limite)).fetchall()
        paradas += conn.execute(_SQL_SEM_ROTA, (_STATUS_SEM_ROTA[status_done], limite, banco.ROTA_CANCELADA,
                                                banco.PARADA_CANCELADA)).fetchall()
        paradas.sort(key=lambda p: p["concluido_em"] or "", reverse=True)
        servicos, vistos = [], set()
        for parada in paradas:
            if parada["service_id"] in vistos or not _PADRAO_PS.match(parada["codigo"] or ""):
                continue
            vistos.add(parada["service_id"])
            pedido = conn.execute("SELECT * FROM nucleo_pedidos WHERE codigo = ?",
                                  (normalizar_codigo(parada["codigo"]),)).fetchone()
            servicos.append(_servico(parada, pedido, status_done))
    finally:
        if fechar:
            conn.close()
    return servicos


# ── Sombra: nucleo x Vuupt ────────────────────────────────────────────────────

def _segundos(ts) -> float | None:
    try:
        return datetime.strptime(str(ts)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return None


def _motivo_ausente(conn: sqlite3.Connection, servico: dict) -> str:
    """Por que um servico concluido na Vuupt nao esta na lista do nucleo."""
    parada = conn.execute(
        """SELECT p.situacao, r.status FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id
            WHERE p.service_id = ? ORDER BY (r.status <> ?) DESC, p.id DESC LIMIT 1""",
        (servico.get("id"), banco.ROTA_CANCELADA)).fetchone()
    if parada:
        if parada["status"] == banco.ROTA_CANCELADA:
            return "so em rota cancelada"
        return f"parada {parada['situacao']}"
    pedido = conn.execute("SELECT fluxo, status FROM nucleo_pedidos WHERE codigo = ?",
                          (normalizar_codigo(servico.get("code")),)).fetchone()
    if pedido and pedido["fluxo"] == banco.FLUXO_RETIRADA:
        return "retirada (sem rota)"
    return f"sem parada no nucleo (pedido {pedido['status']})" if pedido else "sem parada nem pedido no nucleo"


def comparar(do_nucleo: list[dict], da_vuupt: list[dict], conn: sqlite3.Connection | None = None) -> dict:
    """Compara as duas listas pelo id do servico. `so_no_nucleo` e o lado
    perigoso (expediria o que a Vuupt nao diz concluido); `so_na_vuupt` vem
    com o motivo."""
    nucleo = {s["id"]: s for s in do_nucleo}
    vuupt = {s["id"]: s for s in da_vuupt if s.get("id") is not None}
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        so_na_vuupt = [{"code": s.get("code"), "id": i, "motivo": _motivo_ausente(conn, s)}
                       for i, s in vuupt.items() if i not in nucleo]
    finally:
        if fechar:
            conn.close()
    so_no_nucleo = [{"code": s["code"], "id": i, "operada_app": s["_operada_app"], "completed_at": s["completed_at"]}
                    for i, s in nucleo.items() if i not in vuupt]
    diferentes = []
    for i in nucleo.keys() & vuupt.keys():
        n, v, campos = nucleo[i], vuupt[i], {}
        tn, tv = _segundos(n.get("completed_at")), _segundos(v.get("completed_at"))
        if tn is None or tv is None or abs(tn - tv) > TOLERANCIA_HORARIO_S:
            campos["completed_at"] = [n.get("completed_at"), v.get("completed_at")]
        if n.get("status_done") == FALHA and n.get("failed_reason_id") != v.get("failed_reason_id"):
            campos["failed_reason_id"] = [n.get("failed_reason_id"), v.get("failed_reason_id")]
        tem_n = bool(n["checklistAnswers"]["data"])
        tem_v = any(int(c.get("images_quantity") or 0) > 0 for c in (v.get("checklistAnswers") or {}).get("data") or [])
        if n.get("status_done") == SUCESSO and tem_n != tem_v:  # insucesso nao tem canhoto: nada a comparar
            campos["canhoto"] = [tem_n, tem_v]
        if campos:
            diferentes.append({"code": n["code"], "id": i, "campos": campos})
    return {"total_nucleo": len(nucleo), "total_vuupt": len(vuupt), "so_no_nucleo": so_no_nucleo,
            "so_na_vuupt": so_na_vuupt, "diferentes": diferentes}

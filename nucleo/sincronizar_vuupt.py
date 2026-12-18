# -*- coding: utf-8 -*-
"""
nucleo/sincronizar_vuupt.py

Puxa da VUUPT o estado das rotas do dia (status, motorista, paradas com
completed_at / motivo de insucesso) e espelha em nucleo_rotas /
nucleo_paradas / nucleo_eventos / nucleo_pedidos -- Fase A do
DOC_EXECUCAO_CLAUDE_APP_MOTORISTAS.md.

Enquanto a VUUPT existir, é ESTE job que faz o histórico acumular (a
Torre continua lendo a VUUPT ao vivo; aqui só se grava). Cada mudança de
situação de parada/rota vira um evento com origem=VUUPT_SYNC -- com a
ressalva conhecida de que o `completed_at` da VUUPT chega em lote
(revisar_complexidade_entrega.py:19-26), então `ocorrido_em` desses
eventos é o que a VUUPT diz, e `recebido_em` é quando vimos.

COMO USAR (timer systemd na VPS a cada 30 min, infra/stokki-nucleo-sincronizar-vuupt.*):
    python nucleo/sincronizar_vuupt.py                # hoje e ontem
    python nucleo/sincronizar_vuupt.py --dias 30      # backfill: últimos 30 dias
    python nucleo/sincronizar_vuupt.py --data 2026-08-20
    python nucleo/sincronizar_vuupt.py --modo-teste   # lê a VUUPT, não grava nada

Rota que já existe aqui com provedor=APP (Fase C) nunca é tocada por este
job -- a VUUPT não é fonte de verdade dela.
"""
import argparse
import json
import logging
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "roteirizacao"))
sys.path.insert(0, str(_RAIZ / "painel_agentes"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

logger = logging.getLogger("nucleo.sincronizar_vuupt")

from nucleo import banco, pedidos as nucleo_pedidos, tempos
from nucleo.normalizacao import janela_utc_do_dia, normalizar_codigo, vuupt_para_local
from nucleo.rotas import registrar_evento

# Status brutos da VUUPT -> status do núcleo (rota). O que não bate cai
# na derivação pelas paradas (_derivar_status_rota).
_STATUS_ROTA_VUUPT = {
    "canceled": banco.ROTA_CANCELADA, "cancelled": banco.ROTA_CANCELADA,
    "done": banco.ROTA_CONCLUIDA, "finished": banco.ROTA_CONCLUIDA, "completed": banco.ROTA_CONCLUIDA,
    "closed": banco.ROTA_CONCLUIDA,
    "on_route": banco.ROTA_EM_ROTA, "in_progress": banco.ROTA_EM_ROTA, "started": banco.ROTA_EM_ROTA,
    "accepted": banco.ROTA_ACEITA,
}

_SITUACOES_FINAIS = (banco.PARADA_ENTREGUE, banco.PARADA_PARCIAL, banco.PARADA_INSUCESSO)
_SITUACOES_FECHADAS = (banco.PARADA_ENTREGUE, banco.PARADA_INSUCESSO, banco.PARADA_CANCELADA)
_ORDEM_STATUS_ROTA = {banco.ROTA_PLANEJADA: 0, banco.ROTA_ACEITA: 1, banco.ROTA_EM_ROTA: 2, banco.ROTA_CONCLUIDA: 3}

_SITUACAO_PARA_PEDIDO = {
    banco.PARADA_ENTREGUE: banco.PEDIDO_ENTREGUE,
    banco.PARADA_INSUCESSO: banco.PEDIDO_INSUCESSO,
    banco.PARADA_EM_ROTA: banco.PEDIDO_EM_ROTA,
    banco.PARADA_CANCELADA: banco.PEDIDO_CANCELADO,
    banco.PARADA_PENDENTE: banco.PEDIDO_EM_ROTA,   # está numa rota, mesmo que ainda não iniciada
}


def _json(valor) -> str | None:
    return json.dumps(valor, ensure_ascii=False, default=str) if valor is not None else None


def extrair_servicos(rota: dict) -> list[dict]:
    """'services' vem como {"data": [...]} ou lista (mesma lógica de
    painel_agentes/mapa_util.extrair_servicos_da_rota, replicada pra não
    importar o painel só por isso)."""
    wrapper = rota.get("services")
    if isinstance(wrapper, dict):
        return wrapper.get("data", []) or []
    if isinstance(wrapper, list):
        return wrapper
    return []


def situacao_do_servico(s: dict) -> str:
    """Mesma leitura da Torre (torre_controle._coletar_rotas_dia)."""
    status = s.get("status")
    if status == "canceled":
        return banco.PARADA_CANCELADA
    if status == "done":
        return banco.PARADA_INSUCESSO if s.get("status_done") == "failed" else banco.PARADA_ENTREGUE
    if status == "on_route":
        return banco.PARADA_EM_ROTA
    return banco.PARADA_PENDENTE


def _derivar_status_rota(status_bruto: str | None, situacoes: list[str]) -> str:
    mapeado = _STATUS_ROTA_VUUPT.get((status_bruto or "").lower())
    if mapeado:
        return mapeado
    ativas = [x for x in situacoes if x != banco.PARADA_CANCELADA]
    if not ativas:
        return banco.ROTA_CANCELADA if situacoes else banco.ROTA_PLANEJADA
    if all(x in (banco.PARADA_ENTREGUE, banco.PARADA_INSUCESSO) for x in ativas):
        return banco.ROTA_CONCLUIDA
    if any(x in (banco.PARADA_ENTREGUE, banco.PARADA_INSUCESSO, banco.PARADA_EM_ROTA) for x in ativas):
        return banco.ROTA_EM_ROTA
    if (status_bruto or "").lower() == "accepted":
        return banco.ROTA_ACEITA
    return banco.ROTA_PLANEJADA


def _tem_tabela(conn: sqlite3.Connection, nome: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nome,)).fetchone() is not None


class _Contexto:
    """Caches por execução: motivos de insucesso e rascunhos por vuupt_route_id."""

    def __init__(self, conn: sqlite3.Connection, nomes_motoristas: dict[int, str] | None):
        self.conn = conn
        self.nomes = nomes_motoristas or {}
        self.motivos: dict[int, tuple[int, str]] = {}
        if _tem_tabela(conn, "motivos_ocorrencia"):
            for r in conn.execute("SELECT id, vuupt_failed_reason_id, motivo_texto FROM motivos_ocorrencia"):
                if r[1] is not None:
                    self.motivos[int(r[1])] = (r[0], r[2])
        self.tem_rascunhos = _tem_tabela(conn, "rascunhos_rota")
        # horas_estimadas (22/09) nasce na migração de rascunhos_rota._conectar;
        # este timer pode rodar antes dela no primeiro deploy.
        self.col_horas = "horas_estimadas" if self.tem_rascunhos and "horas_estimadas" in {
            r[1] for r in conn.execute("PRAGMA table_info(rascunhos_rota)")} else "NULL AS horas_estimadas"

    def rascunho_de(self, vuupt_route_id: int) -> sqlite3.Row | None:
        if not self.tem_rascunhos:
            return None
        return self.conn.execute(
            "SELECT id, km_estimado, km_volta_estimado, km_fonte_estimativa, tipo_veiculo, motorista_nome, "
            f"{self.col_horas} FROM rascunhos_rota WHERE vuupt_route_id = ? ORDER BY id DESC LIMIT 1",
            (vuupt_route_id,),
        ).fetchone()

    def paradas_do_rascunho(self, rascunho_id: int | None) -> dict[int, sqlite3.Row]:
        """{service_id: linha de rascunhos_parada} -- nível de dificuldade,
        destinatário e caixas que só o planejamento conhece (a VUUPT não
        devolve nada disso)."""
        if rascunho_id is None or not self.tem_rascunhos:
            return {}
        return {
            r["service_id"]: r for r in self.conn.execute(
                "SELECT service_id, nivel_dificuldade, destinatario_nome, remetente_nome, volume_caixas "
                "FROM rascunhos_parada WHERE rascunho_id = ?", (rascunho_id,)
            ).fetchall()
        }


def partes_do_titulo(titulo: str | None) -> tuple[str | None, str | None]:
    """Título do serviço na VUUPT: "#PS-37649 - 036076 / DE TOMMASO / HORTIFRUTI DCE PRECO"
    -> (remetente, destinatário) = penúltimo e último segmento. Sem " / "
    devolve (None, título)."""
    if not titulo:
        return None, None
    partes = [p.strip() for p in str(titulo).split(" / ") if p.strip()]
    if len(partes) >= 3:
        return partes[-2], partes[-1]
    if len(partes) == 2:
        return None, partes[-1]
    return None, partes[0] if partes else None


def _sincronizar_rota(ctx: _Contexto, rota: dict, stats: dict):
    conn = ctx.conn
    vuupt_route_id = rota.get("id")
    if vuupt_route_id is None:
        return
    servicos = extrair_servicos(rota)
    agent_id = rota.get("agent_id")
    # Tudo que vem da VUUPT é UTC sem fuso -- no núcleo, hora local (15/09).
    start_at = vuupt_para_local(rota.get("start_at")) or ""
    data_rota = start_at[:10]
    agora = banco.agora()

    existente = conn.execute("SELECT * FROM nucleo_rotas WHERE vuupt_route_id = ?", (vuupt_route_id,)).fetchone()
    if existente and existente["provedor"] != banco.PROVEDOR_VUUPT:
        return  # rota do app: a VUUPT não manda nela

    rascunho_id = None
    if existente is None:
        rascunho = ctx.rascunho_de(int(vuupt_route_id))
        rascunho_id = rascunho["id"] if rascunho else None
        cur = conn.execute("""
            INSERT INTO nucleo_rotas (data_rota, nome, provedor, vuupt_route_id, rascunho_id, agent_id, vehicle_id,
                                      motorista_nome, tipo_veiculo, start_at, km_estimado, km_volta_estimado,
                                      km_fonte_estimativa, km_fonte, horas_estimadas, status, status_provedor,
                                      dados_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data_rota, rota.get("name"), banco.PROVEDOR_VUUPT, vuupt_route_id,
            rascunho["id"] if rascunho else None, agent_id, rota.get("vehicle_id"),
            ctx.nomes.get(agent_id) or (rascunho["motorista_nome"] if rascunho else None),
            rascunho["tipo_veiculo"] if rascunho else None, start_at,
            rascunho["km_estimado"] if rascunho else None,
            rascunho["km_volta_estimado"] if rascunho else None,
            rascunho["km_fonte_estimativa"] if rascunho else None,
            "ESTIMADO" if rascunho and rascunho["km_estimado"] is not None else None,
            rascunho["horas_estimadas"] if rascunho else None,
            banco.ROTA_PLANEJADA, rota.get("status"),
            _json({k: v for k, v in rota.items() if k != "services"}),
        ))
        rota_id = cur.lastrowid
        status_anterior = None
        registrar_evento(conn, "ROTA_IMPORTADA_VUUPT", banco.ORIGEM_VUUPT_SYNC, rota_id=rota_id, agent_id=agent_id,
                         dados={"vuupt_route_id": vuupt_route_id})
        stats["rotas_novas"] += 1
    else:
        rota_id = existente["id"]
        status_anterior = existente["status"]
        rascunho_id = existente["rascunho_id"]
    extras_rascunho = ctx.paradas_do_rascunho(rascunho_id)

    # Paradas ---------------------------------------------------------------
    # Achado com dados reais (26/08): numa rota CANCELADA a VUUPT continua
    # listando os serviços com o status GLOBAL deles -- que normalmente já
    # foram entregues em OUTRA rota (re-roteirização). Contar isso aqui
    # duplicaria entregas e eventos. Rota cancelada: toda parada dela vira
    # CANCELADA (nesta rota), sem contadores nem evento de entrega.
    rota_cancelada = _STATUS_ROTA_VUUPT.get((rota.get("status") or "").lower()) == banco.ROTA_CANCELADA
    situacoes = []
    entregues = insucessos = 0
    completed_max = None
    started_min = None
    paradas_existentes = {
        r["service_id"]: r for r in conn.execute(
            "SELECT id, service_id, situacao, status_provedor, completed_at, ordem FROM nucleo_paradas WHERE rota_id = ?",
            (rota_id,)
        ).fetchall()
    }
    # Ordem manual (painel, 09/12): a logistica reordenou a rota enviada. A ordem que vale e
    # a do nucleo (app do motorista) -- a da Vuupt nao sobrescreve; parada nova entra no fim.
    if existente and existente["ordem_manual"]:
        conhecidos = sorted((s for s in servicos if s.get("id") in paradas_existentes),
                            key=lambda s: paradas_existentes[s.get("id")]["ordem"])
        servicos = conhecidos + [s for s in servicos if s.get("id") not in paradas_existentes]
    # Rota da Vuupt operada pelo NOSSO app (nucleo/ponte_vuupt.py, 12/11): o
    # resultado e os horarios reais sao os do aparelho. A Vuupt so recebe a
    # copia depois (fila da ponte), com o horario da copia -- sobrescrever
    # aqui apagaria o dado bom e voltaria pra PENDENTE o que a ponte ainda
    # nao repetiu.
    operada_app = bool(existente and existente["operada_app"])
    for ordem, s in enumerate(servicos, start=1):
        service_id = s.get("id")
        situacao = banco.PARADA_CANCELADA if rota_cancelada else situacao_do_servico(s)
        anterior = paradas_existentes.get(service_id)
        # So cede pra Vuupt quando ela fechou/cancelou algo que o app ainda nao
        # tinha resultado (baixa pela Torre, cancelamento pelo painel).
        preserva_app = bool(operada_app and anterior and anterior["situacao"] != banco.PARADA_CANCELADA
                            and (anterior["situacao"] in _SITUACOES_FINAIS or situacao not in _SITUACOES_FECHADAS))
        if preserva_app:
            situacao = anterior["situacao"]
            conn.execute("""
                UPDATE nucleo_paradas SET ordem = ?, status_provedor = ?, status_done_provedor = ?,
                       failed_reason_id = COALESCE(?, failed_reason_id), dados_json = ?, atualizado_em = ?
                WHERE id = ?
            """, (ordem, s.get("status"), s.get("status_done"), s.get("failed_reason_id"), _json(s), agora,
                  anterior["id"]))
        situacoes.append(situacao)
        if situacao in (banco.PARADA_ENTREGUE, banco.PARADA_PARCIAL):
            entregues += 1
        elif situacao == banco.PARADA_INSUCESSO:
            insucessos += 1
        if preserva_app:
            # nucleo_servicos (20/11): o serviço da rota do app também conta, com o resultado do app.
            if s.get("code"):
                nucleo_pedidos.registrar_servico(
                    conn, service_id, s["code"],
                    {"vuupt_route_id": vuupt_route_id,
                     "reentrega_de_service_id": s.get("recreated_order_origin_id"),
                     "criado_em_provedor": vuupt_para_local(s.get("created_at")),
                     "concluido_em": anterior["completed_at"]},
                    status=_SITUACAO_PARA_PEDIDO.get(situacao))
            continue
        completed_at = vuupt_para_local(s.get("completed_at"))
        if completed_at and (completed_max is None or completed_at > completed_max):
            completed_max = completed_at
        started_at = vuupt_para_local(s.get("started_at"))
        if started_at and (started_min is None or started_at < started_min):
            started_min = started_at

        failed_reason_id = s.get("failed_reason_id")
        motivo = ctx.motivos.get(int(failed_reason_id)) if failed_reason_id is not None else None
        # Destinatário/remetente/nível: do rascunho (planejamento) quando a
        # rota nasceu lá; senão parseados do título do serviço da VUUPT.
        extra = extras_rascunho.get(service_id)
        remetente_titulo, destinatario_titulo = partes_do_titulo(s.get("title"))
        destinatario_nome = (extra["destinatario_nome"] if extra else None) or destinatario_titulo
        remetente_nome = (extra["remetente_nome"] if extra else None) or remetente_titulo
        nivel = extra["nivel_dificuldade"] if extra else None
        caixas = (extra["volume_caixas"] if extra else None) or s.get("dimension_3")
        campos = (
            normalizar_codigo(s.get("code")), s.get("title"), s.get("address"), s.get("latitude"), s.get("longitude"),
            s.get("sender_id"), situacao, s.get("status"), s.get("status_done"),
            motivo[0] if motivo else None, motivo[1] if motivo else None, failed_reason_id,
            started_at, vuupt_para_local(s.get("arrived_at")), completed_at, _json(s), agora,
            destinatario_nome, remetente_nome, nivel, caixas, s.get("customer_id"),
        )
        if anterior is None:
            cur = conn.execute("""
                INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, titulo, endereco, latitude, longitude,
                                            sender_id, situacao, status_provedor, status_done_provedor, motivo_id,
                                            motivo_texto, failed_reason_id, started_at, arrived_at, completed_at,
                                            dados_json, atualizado_em,
                                            destinatario_nome, remetente_nome, nivel_dificuldade, volume_caixas, customer_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (rota_id, ordem, service_id, *campos))
            parada_id = cur.lastrowid
            situacao_anterior = None
            stats["paradas_novas"] += 1
        else:
            parada_id = anterior["id"]
            situacao_anterior = anterior["situacao"]
            conn.execute("""
                UPDATE nucleo_paradas SET
                    ordem = ?, codigo = COALESCE(?, codigo), titulo = COALESCE(?, titulo),
                    endereco = COALESCE(?, endereco), latitude = COALESCE(?, latitude), longitude = COALESCE(?, longitude),
                    sender_id = COALESCE(?, sender_id), situacao = ?, status_provedor = ?, status_done_provedor = ?,
                    motivo_id = ?, motivo_texto = ?, failed_reason_id = ?, started_at = ?, arrived_at = ?,
                    completed_at = ?, dados_json = ?, atualizado_em = ?,
                    destinatario_nome = COALESCE(destinatario_nome, ?), remetente_nome = COALESCE(remetente_nome, ?),
                    nivel_dificuldade = COALESCE(nivel_dificuldade, ?), volume_caixas = COALESCE(volume_caixas, ?),
                    customer_id = COALESCE(?, customer_id)
                WHERE id = ?
            """, (ordem, *campos, parada_id))

        # Durações a partir dos carimbos da VUUPT (started/arrived/completed)
        # -- com a ressalva da confirmação em lote (tempo ~0 é ruído).
        tempos.atualizar_tempos_parada(conn, parada_id)

        if not rota_cancelada and situacao != situacao_anterior and situacao != banco.PARADA_PENDENTE:
            registrar_evento(
                conn, situacao, banco.ORIGEM_VUUPT_SYNC, ocorrido_em=completed_at or agora,
                rota_id=rota_id, parada_id=parada_id, agent_id=agent_id,
                latitude=s.get("latitude"), longitude=s.get("longitude"),
                dados={"service_id": service_id, "code": s.get("code"), "status": s.get("status"),
                       "status_done": s.get("status_done"), "failed_reason_id": failed_reason_id,
                       "motivo": motivo[1] if motivo else None},
            )
            stats["eventos"] += 1

        # Espelho do pedido (parcial: só o que a rota traz).
        if s.get("code"):
            status_pedido = None if rota_cancelada else _SITUACAO_PARA_PEDIDO.get(situacao)
            # O nucleo manda (04/12): pedido que o nucleo fechou como RETIRADA e ainda aparece na rota (a saida
            # falhou e a proxima rodada tenta de novo) nao volta a EM_ROTA nem vira CANCELADO por aqui.
            # Resultado da rua (entregue, insucesso) continua valendo.
            if status_pedido in (banco.PEDIDO_EM_ROTA, banco.PEDIDO_CANCELADO):
                atual = conn.execute("SELECT status FROM nucleo_pedidos WHERE codigo = ?",
                                     (normalizar_codigo(s["code"]),)).fetchone()
                if atual is not None and atual[0] == banco.PEDIDO_RETIRADA:
                    status_pedido = None
            # Rota cancelada com um servico que NAO e o atual do pedido (a Vuupt recriou o servico com o
            # mesmo codigo): nao espelha. Reapontava a linha pro servico velho mantendo ABERTO, e o pool
            # oferecia um servico ja entregue, que caia numa segunda rota (07/12, PS-45485-R1).
            outro_servico = False
            if rota_cancelada:
                dono = conn.execute("SELECT vuupt_service_id FROM nucleo_pedidos WHERE codigo = ?",
                                    (normalizar_codigo(s["code"]),)).fetchone()
                outro_servico = dono is not None and dono[0] is not None and dono[0] != service_id
            if not outro_servico:
                nucleo_pedidos.upsert_pedido(
                    conn, s["code"],
                    {"titulo": s.get("title"), "endereco": s.get("address"), "latitude": s.get("latitude"),
                     "longitude": s.get("longitude"), "sender_id": s.get("sender_id"), "caixas": s.get("dimension_3"),
                     "tipo": s.get("type"),
                     "agendamento_inicio": vuupt_para_local(s.get("scheduled_start")),
                     "agendamento_fim": vuupt_para_local(s.get("scheduled_end"))},
                    origem=banco.ORIGEM_VUUPT_SYNC, dados_json={"service": s},
                    # Rota cancelada não diz nada sobre o pedido (ele segue em
                    # outra rota): status None = COALESCE mantém o que já havia.
                    status=status_pedido,
                    vuupt_service_id=service_id,
                )
            # Serviço por serviço (18/11): sobrevive à recriação com o mesmo código.
            # Rota cancelada não diz em que rota o serviço ficou.
            nucleo_pedidos.registrar_servico(
                conn, service_id, s["code"],
                {"vuupt_route_id": None if rota_cancelada else vuupt_route_id,
                 "status_provedor": s.get("status"), "status_done_provedor": s.get("status_done"),
                 "reentrega_de_service_id": s.get("recreated_order_origin_id"),
                 "criado_em_provedor": vuupt_para_local(s.get("created_at")),
                 "concluido_em": vuupt_para_local(s.get("completed_at"))},
                status=None if rota_cancelada else _SITUACAO_PARA_PEDIDO.get(situacao),
            )

    # Parada que SAIU da rota na VUUPT (movida pra outra rota, desatribuída
    # ou cancelada) continuava ativa aqui pra sempre: o laço só fazia upsert
    # do que veio, nunca olhava o que sumiu. Achado em 12/09 -- 27 serviços
    # "vivos" em duas rotas ao mesmo tempo. O include=services traz a lista
    # completa (conferido em 576 rotas), então o que não veio saiu mesmo.
    ids_atuais = {s.get("id") for s in servicos}
    for service_id, anterior in paradas_existentes.items():
        if service_id is None or service_id in ids_atuais or anterior["situacao"] == banco.PARADA_CANCELADA:
            continue
        # Baixa ja dada (entregue, parcial, insucesso) e fato do nucleo: servico
        # APAGADO na Vuupt depois de feito nao desfaz a tentativa. A parada
        # guarda o resultado, continua contando na rota e so ganha a marca
        # 'fora_da_rota' (o comparador sabe que e de proposito). PS-44985-R2,
        # 30/11: o insucesso virava CANCELADA e a carga no carro sumia das telas.
        baixa_mantida = anterior["situacao"] in _SITUACOES_FINAIS
        if baixa_mantida:
            situacoes.append(anterior["situacao"])
            if anterior["situacao"] == banco.PARADA_INSUCESSO:
                insucessos += 1
            else:
                entregues += 1
            if anterior["status_provedor"] == "fora_da_rota":
                continue
            conn.execute("UPDATE nucleo_paradas SET status_provedor = 'fora_da_rota', atualizado_em = ? WHERE id = ?",
                         (agora, anterior["id"]))
        else:
            conn.execute("""UPDATE nucleo_paradas SET situacao = ?, status_provedor = 'fora_da_rota',
                            motivo_texto = COALESCE(motivo_texto, 'Retirada desta rota na VUUPT'), atualizado_em = ?
                            WHERE id = ?""", (banco.PARADA_CANCELADA, agora, anterior["id"]))
        registrar_evento(conn, "PARADA_REMOVIDA", banco.ORIGEM_VUUPT_SYNC, rota_id=rota_id,
                         parada_id=anterior["id"], agent_id=agent_id,
                         dados={"service_id": service_id, "situacao_anterior": anterior["situacao"],
                                **({"baixa_mantida": True} if baixa_mantida else {})})
        stats["eventos"] += 1
        stats["paradas_removidas"] += 1

    # Cabeçalho da rota -------------------------------------------------------
    # A rota da VUUPT traz os carimbos próprios (done_started_at /
    # done_finished_at / canceled_at, confirmados no payload real) --
    # preferidos ao min/max das paradas, que sofrem da confirmação em lote.
    status_novo = _derivar_status_rota(rota.get("status"), situacoes)
    # Operada pelo app: a rota so anda pra frente (a Vuupt nao sabe que ela
    # foi iniciada/concluida no nosso app); cancelamento la continua valendo.
    if operada_app and status_novo != banco.ROTA_CANCELADA and \
            _ORDEM_STATUS_ROTA.get(status_anterior, 0) > _ORDEM_STATUS_ROTA.get(status_novo, 0):
        status_novo = status_anterior
    # Rota reaberta no painel (painel_agentes/reabrir_rota.py): a Vuupt ainda diz que fechou, mas a parada
    # refeita so existe no nucleo (sem service_id). Segura EM_ROTA ate o motorista baixar ela.
    if status_novo == banco.ROTA_CONCLUIDA and status_anterior == banco.ROTA_EM_ROTA and conn.execute(
            "SELECT 1 FROM nucleo_paradas WHERE rota_id = ? AND service_id IS NULL "
            "AND situacao IN ('PENDENTE', 'EM_DESLOCAMENTO', 'EM_ROTA')", (rota_id,)).fetchone():
        status_novo = banco.ROTA_EM_ROTA
    # ACEITA que a Vuupt nao confirma veio do nosso app (aqui ACEITA so nasce
    # do 'accepted' dela): o aceite do motorista vale enquanto a rota for dele.
    # Recusa pelo app ja grava PLANEJADA; troca de motorista derruba o aceite.
    aceite_do_app = status_anterior == banco.ROTA_ACEITA and status_novo == banco.ROTA_PLANEJADA
    if aceite_do_app and existente["agent_id"] == agent_id:
        status_novo = banco.ROTA_ACEITA
    total_ativas = len(situacoes) if rota_cancelada else sum(1 for x in situacoes if x != banco.PARADA_CANCELADA)
    iniciada = vuupt_para_local(rota.get("started_at") or rota.get("done_started_at")) or started_min
    concluida = vuupt_para_local(rota.get("finished_at") or rota.get("done_finished_at")) or completed_max
    cancelada = vuupt_para_local(rota.get("canceled_at"))
    # agent_id/vehicle_id vão CRUS (sem COALESCE): motorista tirado da rota
    # na VUUPT tem que sumir aqui também, senão a rota fica com dono errado.
    motorista_nome = ctx.nomes.get(agent_id) if agent_id else None
    # Quem sincroniza sem a lista de nomes (espelho de servicos) nao apaga o
    # nome do MESMO motorista; trocou de motorista, o nome antigo nao fica.
    if motorista_nome is None and agent_id:
        atual = existente or conn.execute("SELECT agent_id, motorista_nome FROM nucleo_rotas WHERE id = ?",
                                          (rota_id,)).fetchone()
        if atual["agent_id"] == agent_id:
            motorista_nome = atual["motorista_nome"]
    conn.execute("""
        UPDATE nucleo_rotas SET
            nome = COALESCE(?, nome), agent_id = ?, vehicle_id = ?,
            motorista_nome = ?, start_at = COALESCE(NULLIF(?, ''), start_at),
            data_rota = COALESCE(NULLIF(?, ''), data_rota),
            status = ?, status_provedor = ?, total_paradas = ?, entregues = ?, insucessos = ?,
            iniciada_em = COALESCE(iniciada_em, ?),
            concluida_em = CASE WHEN ? = ? THEN COALESCE(concluida_em, ?, ?) ELSE concluida_em END,
            cancelada_em = CASE WHEN ? = ? THEN COALESCE(cancelada_em, ?) ELSE cancelada_em END,
            dados_json = ?, atualizado_em = ?
        WHERE id = ?
    """, (
        rota.get("name"), agent_id, rota.get("vehicle_id"), motorista_nome, start_at, data_rota,
        status_novo, rota.get("status"), total_ativas, entregues, insucessos,
        iniciada,
        status_novo, banco.ROTA_CONCLUIDA, concluida, agora,
        status_novo, banco.ROTA_CANCELADA, cancelada or agora,
        _json({k: v for k, v in rota.items() if k != "services"}), agora, rota_id,
    ))
    if status_novo != status_anterior:
        ocorrido = {banco.ROTA_CONCLUIDA: concluida, banco.ROTA_CANCELADA: cancelada,
                    banco.ROTA_EM_ROTA: iniciada}.get(status_novo)
        registrar_evento(conn, f"ROTA_{status_novo}", banco.ORIGEM_VUUPT_SYNC, rota_id=rota_id, agent_id=agent_id,
                         ocorrido_em=ocorrido or agora,
                         dados={"status_vuupt": rota.get("status"), "anterior": status_anterior})
        stats["eventos"] += 1
    stats["rotas"] += 1


def sincronizar_rotas(rotas_brutas: list[dict], conn: sqlite3.Connection,
                      nomes_motoristas: dict[int, str] | None = None) -> dict:
    """Aplica uma lista de rotas (formato GET /routes?include=services) no
    núcleo. Puro em relação à rede -- é o que os testes exercitam."""
    stats = {"rotas": 0, "rotas_novas": 0, "paradas_novas": 0, "paradas_removidas": 0, "eventos": 0}
    ctx = _Contexto(conn, nomes_motoristas)
    for rota in rotas_brutas:
        _sincronizar_rota(ctx, rota, stats)
    conn.commit()
    return stats


# ── CLI ────────────────────────────────────────────────────────────────────────

def _carregar_config() -> dict:
    import yaml
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _nomes_motoristas(config: dict) -> dict[int, str]:
    try:
        from regras.preferencias_motoristas import CatalogoMotoristas
        cfg = config.get("motoristas", {})
        catalogo = CatalogoMotoristas.carregar(cfg.get("planilha", ""), cfg.get("json_fallback", ""))
        return {m.agent_id: m.nome for m in catalogo.motoristas}
    except Exception as e:
        logger.warning(f"Catálogo de motoristas indisponível ({e}) -- rotas ficam sem nome de motorista.")
        return {}


def _listar_rotas_do_dia(token: str, dia: date) -> list[dict]:
    """Rotas cujo start_at cai no dia LOCAL. O filtro da VUUPT trabalha em
    UTC, então os limites são convertidos (00:00 de SP = 03:00 UTC) -- com
    limites em UTC puro, rota que sai à noite caía no dia seguinte."""
    from rotas_client import listar_rotas
    inicio, fim = janela_utc_do_dia(dia)
    filtro = [
        {"field": "start_at", "operator": "gte", "value": inicio},
        {"field": "start_at", "operator": "lt", "value": fim},
    ]
    return listar_rotas(token, include=["services"], filtro=filtro)


def _rota_do_corpo(dados) -> dict:
    """GET /routes/{id} às vezes embrulha em 'route'/'data' (mesmo
    tratamento de painel_agentes/rascunhos_rota.py)."""
    if not isinstance(dados, dict):
        return {}
    for chave in ("route", "data"):
        if isinstance(dados.get(chave), dict):
            return dados[chave]
    return dados


def reconciliar_rotas_sumidas(conn: sqlite3.Connection, token: str, dias: list[date],
                              vistas: set[int], nomes: dict[int, str] | None = None,
                              ids: list[int] | None = None) -> dict:
    """Rota VUUPT que o núcleo tem em aberto num dos dias sincronizados mas
    que a listagem daquele dia não trouxe: ou foi EXCLUÍDA na VUUPT (404),
    ou foi REMARCADA pra outro dia. Sem isso a rota ficava PLANEJADA pra
    sempre aqui -- e ainda aparecia pro motorista no app.

    `ids` força a conferência dessas rotas, ignorando a janela de dias --
    é como o espelho de SERVIÇOS pede a rota de um pedido que mudou fora da
    janela (rota antiga finalizada dias depois)."""
    from requests.exceptions import HTTPError
    from rotas_client import buscar_rota

    stats = {"excluidas": 0, "remarcadas": 0, "erros": 0}
    if ids:
        marcadores = ",".join("?" * len(ids))
        alvo = conn.execute(f"""SELECT id, vuupt_route_id, data_rota FROM nucleo_rotas
                                WHERE vuupt_route_id IN ({marcadores}) AND provedor = ?""",
                            (*ids, banco.PROVEDOR_VUUPT)).fetchall()
        faltando = set(ids) - {linha["vuupt_route_id"] for linha in alvo}
        alvo = list(alvo) + [{"id": None, "vuupt_route_id": rid, "data_rota": None} for rid in sorted(faltando)]
    elif not dias:
        return stats
    else:
        alvo = conn.execute("""
            SELECT id, vuupt_route_id, data_rota FROM nucleo_rotas
            WHERE provedor = ? AND vuupt_route_id IS NOT NULL
              AND data_rota BETWEEN ? AND ? AND status NOT IN (?, ?)
        """, (banco.PROVEDOR_VUUPT, min(dias).isoformat(), max(dias).isoformat(),
              banco.ROTA_CANCELADA, banco.ROTA_CONCLUIDA)).fetchall()
    for row in alvo:
        if row["vuupt_route_id"] in vistas:
            continue
        conn.commit()  # solta a escrita antes da chamada de rede (nao segura o banco durante o GET)
        try:
            rota = _rota_do_corpo(buscar_rota(token, int(row["vuupt_route_id"]), include=["services"]))
        except HTTPError as e:
            resposta = getattr(e, "response", None)
            if resposta is not None and resposta.status_code == 404:
                if row["id"] is None:          # nem existe aqui: nada a fechar
                    continue
                agora = banco.agora()
                conn.execute("UPDATE nucleo_rotas SET status = ?, cancelada_em = COALESCE(cancelada_em, ?), "
                             "status_provedor = 'excluida', atualizado_em = ? WHERE id = ?",
                             (banco.ROTA_CANCELADA, agora, agora, row["id"]))
                registrar_evento(conn, "ROTA_EXCLUIDA_VUUPT", banco.ORIGEM_VUUPT_SYNC, rota_id=row["id"],
                                 dados={"vuupt_route_id": row["vuupt_route_id"]})
                stats["excluidas"] += 1
                continue
            logger.warning(f"rota {row['vuupt_route_id']}: falha ao consultar na VUUPT ({e}).")
            stats["erros"] += 1
            continue
        except Exception as e:  # noqa: BLE001 -- rede/JSON: loga e segue, nunca derruba o sync
            logger.warning(f"rota {row['vuupt_route_id']}: erro inesperado ({e}).")
            stats["erros"] += 1
            continue
        if rota:
            sincronizar_rotas([rota], conn, nomes)
            stats["remarcadas"] += 1
    conn.commit()
    return stats


def espelhar_rota_agora(token: str, vuupt_route_id: int) -> bool:
    """Rota que acabou de ser alterada na VUUPT por nós (tirar/incluir pedido,
    trocar motorista ou carro -- roteirizacao/edicao_rota.py): refaz o espelho
    só dela, na hora. É do núcleo que o app do motorista lê; esperando a
    rodada, a mudança levava de 0 a 23 min pra aparecer lá (medido em 10/12).
    Só rota que o núcleo já conhece (a enviada nasce aqui no envio); o resto
    fica pra rodada. Nunca levanta: devolve se espelhou."""
    try:
        conn = banco.conectar()
    except sqlite3.Error as e:
        logger.warning(f"rota {vuupt_route_id}: espelho imediato sem banco ({e}).")
        return False
    try:
        conhecida = conn.execute("SELECT 1 FROM nucleo_rotas WHERE vuupt_route_id = ? AND provedor = ?",
                                 (vuupt_route_id, banco.PROVEDOR_VUUPT)).fetchone()
        if not conhecida:
            return False
        stats = reconciliar_rotas_sumidas(conn, token, [], set(), nomes=None, ids=[int(vuupt_route_id)])
        # Sem a lista de nomes, motorista TROCADO fica sem nome até a rodada: pega o do cadastro.
        conn.execute("""UPDATE nucleo_rotas SET motorista_nome =
                            (SELECT m.nome FROM motoristas m WHERE m.agent_id = nucleo_rotas.agent_id LIMIT 1)
                        WHERE vuupt_route_id = ? AND motorista_nome IS NULL AND agent_id IS NOT NULL""",
                     (vuupt_route_id,))
        conn.commit()
        logger.info(f"rota {vuupt_route_id}: espelho imediato {stats}")
        return not stats["erros"]
    except sqlite3.Error as e:
        logger.warning(f"rota {vuupt_route_id}: espelho imediato falhou ({e}); fica pra rodada.")
        return False
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Espelha rotas da VUUPT no núcleo próprio.")
    # 15/09: era 2 (hoje e ontem) e mudança feita DEPOIS disso nunca chegava
    # -- 9 rotas de 08 e 09/09 foram fechadas na VUUPT dias depois e o núcleo
    # não viu. Com 8 dias, a janela cobre a semana; o que for mais velho que
    # isso aparece no comparar_vuupt.py.
    parser.add_argument("--dias", type=int, default=8, help="quantos dias pra trás, contando hoje (padrão 8)")
    parser.add_argument("--futuro", type=int, default=1, help="quantos dias à frente (padrão 1: a rota de amanhã)")
    parser.add_argument("--data", type=str, help="um dia só (YYYY-MM-DD)")
    parser.add_argument("--sem-reconciliar", action="store_true",
                        help="não checa rota que sumiu da listagem (excluída/remarcada na VUUPT)")
    parser.add_argument("--modo-teste", action="store_true", help="lê a VUUPT e mostra o resumo, sem gravar")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
        handlers=[logging.StreamHandler(),
                  logging.FileHandler(_RAIZ / "dados" / "nucleo_sincronizar_vuupt.log", encoding="utf-8")],
    )

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    if not token:
        logger.error("vuupt_api.token ausente no config.yaml.")
        return 1

    if args.data:
        dias = [date.fromisoformat(args.data)]
    else:
        hoje = date.today()
        dias = [hoje - timedelta(days=i) for i in range(args.dias)]
        dias += [hoje + timedelta(days=i) for i in range(1, max(args.futuro, 0) + 1)]

    nomes = _nomes_motoristas(config)
    total = {"rotas": 0, "rotas_novas": 0, "paradas_novas": 0, "paradas_removidas": 0, "eventos": 0}
    vistas: set[int] = set()
    conn = None if args.modo_teste else banco.conectar()
    try:
        for dia in sorted(dias):
            rotas = _listar_rotas_do_dia(token, dia)
            vistas.update(r["id"] for r in rotas if r.get("id") is not None)
            if args.modo_teste:
                logger.info(f"[TESTE] {dia}: {len(rotas)} rota(s) na VUUPT -- "
                            + ", ".join(f"{r.get('name')}({r.get('status')}, {len(extrair_servicos(r))} paradas)" for r in rotas))
                continue
            stats = sincronizar_rotas(rotas, conn, nomes)
            logger.info(f"{dia}: {stats}")
            for k in total:
                total[k] += stats[k]
        if conn is not None and not args.sem_reconciliar:
            sumidas = reconciliar_rotas_sumidas(conn, token, sorted(dias), vistas, nomes)
            if any(sumidas.values()):
                logger.info(f"Rotas que sumiram da listagem: {sumidas}")
    finally:
        if conn is not None:
            conn.close()
    logger.info(f"Concluído: {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
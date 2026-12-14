# -*- coding: utf-8 -*-
"""
portal_cliente/dados_cliente.py

Dados que o embarcador vê no portal de acompanhamento (pedido do Hugo,
08/09): os pedidos DELE no dia (rotas da VUUPT filtradas por sender_id),
o que ainda não saiu do galpão, insucessos aguardando resposta, próximos
dias agendados e um resumo dos últimos 30 dias.

Fontes -- as mesmas da Torre de Controle (painel_agentes/torre_controle.py),
sem reaproveitar buscar_dados_torre() porque aquela função traz a conta
inteira (KPIs, funil Stokki, tendência, geocodificação) a cada chamada;
aqui só o recorte de um remetente:
  - VUUPT /routes por start_at do dia, include=services (+customer, agent):
    situação parada a parada. A ordem da parada é a posição na lista
    services.data da rota, sem os cancelados -- a mesma numeração que a
    Torre e o planejamento chamam de "Ordem de Entrega".
  - VUUPT /services status=not_assigned (+sender_id): o que ainda não tem
    rota -- sem agendamento = "aguardando saída"; agendado pra frente =
    "agendado" (alimenta "próximos dias"). Mesmos critérios de
    torre_controle._coletar_backlog.
  - insucessos_aguardando_resposta (dados.db): insucessos cujo motivo pede
    decisão do embarcador (o bloco "precisa da sua atenção"); a resposta
    passa por insucesso_entrega/aplicar_resposta_insucesso.aplicar_decisao,
    o MESMO caminho da página /insucesso.
  - documentos_processados (dados.db): número da NF por código base do
    pedido (mesma query de painel_agentes/rascunhos_rota.py).
  - VUUPT /services status=done + sender_id + completed_at >= 30 dias:
    resumo do período, cacheado por 1 h por remetente.

Tudo cacheado por (sender_id, data) por 5 min -- o portal diz na tela
"sincroniza a cada 5 min".
"""
import logging
import re
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_RAIZ = Path(__file__).parent.parent
for _p in (_RAIZ, _RAIZ / "roteirizacao", _RAIZ / "insucesso_entrega"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import requests
import yaml

from http_retry import chamar_com_retry
from vuupt_client import VuuptClient
from rotas_client import listar_rotas
from regras.preferencias_motoristas import CatalogoMotoristas
from motivos_falha import texto_do_motivo, pergunta_do_motivo
from nucleo import pool as nucleo_pool
from portal_cliente import fonte_nucleo
from nucleo.normalizacao import janela_utc_do_dia, local_para_vuupt, vuupt_para_local
import chaves_sistema

logger = logging.getLogger(__name__)

DB_PATH = _RAIZ / "dados" / "dados.db"
CANHOTOS_DIR = _RAIZ / "dados" / "canhotos"
API_BASE = "https://api.vuupt.com/api/v1"
FUSO = ZoneInfo("America/Sao_Paulo")

CACHE_DIA_SEGUNDOS = 5 * 60
CACHE_HISTORICO_SEGUNDOS = 60 * 60
# Dia que já passou não muda mais: as rotas dele ficam 1 h em memória.
CACHE_ROTAS_PASSADO_SEGUNDOS = 60 * 60
HISTORICO_DIAS = 30
PROXIMOS_DIAS_MAX = 4

# Janela da lista corrida (Hugo, 21/09: "similar ao que temos na torre").
# 14 dias é a mesma janela de painel_agentes/torre_controle.DIAS_JANELA_TORRE.
DIAS_JANELA = 14
DIAS_JANELA_OPCOES = (7, 14, 30, 60)

_PADRAO_CODIGO_BASE = re.compile(r"PS-\d+", re.IGNORECASE)

# Rótulos que o cliente vê. "programado" = já está numa rota do dia que
# ainda não saiu (assigned/accepted na VUUPT); "aguardando_saida" = ainda
# sem rota (not_assigned sem agendamento futuro).
ROTULOS = {
    "entregue": "Entregue",
    "em_rota": "Em rota",
    "proxima_entrega": "Próxima entrega",
    "programado": "Programado",
    "aguardando_saida": "Aguardando saída",
    "agendado": "Agendado",
    "insucesso": "Insucesso",
    "cancelado": "Cancelado",
}


# Status pelo núcleo (Hugo, 14/12): "Programado" confundia o cliente (em rota ou parado no
# galpão?). Com a chave portal_cliente.status_nucleo.ativo ligada, o status sai do que o NÚCLEO
# registrou: Em rota = o carro saiu (rota iniciada), Próxima entrega = o motorista está indo
# pra aquele cliente (ou já chegou), e o pedido em rota que ainda não saiu vira "Aguardando
# saída" (a chave interna continua "programado": é ela que libera alterar/cancelar).
ROTULO_PROGRAMADO_NUCLEO = "Aguardando saída"
# fase da parada no núcleo -> status do serviço no vocabulário da Vuupt (mesmo mapa de nucleo/rotas_torre)
_FASE_NUCLEO = {"PENDENTE": (0, "assigned"), "EM_DESLOCAMENTO": (1, "on_route"), "EM_ROTA": (2, "arrived"),
                "ENTREGUE": (3, "done"), "PARCIAL": (3, "done"), "INSUCESSO": (3, "done")}
_FASE_VUUPT = {"on_route": 1, "arrived": 2, "done": 3}


def status_pelo_nucleo(config: dict | None) -> bool:
    return chaves_sistema.ligado(config or {}, "portal_cliente.status_nucleo.ativo")


def _execucao_no_nucleo(ids_rotas) -> dict:
    """{id da rota na Vuupt: {"saiu", "iniciada_em", "paradas": {service_id: linha}}} lido de
    nucleo_rotas/nucleo_paradas. Rota que o núcleo não conhece fica de fora; qualquer erro
    devolve {} com aviso (a tela segue pelo status da Vuupt)."""
    saida: dict = {}
    try:
        ids = sorted({int(i) for i in ids_rotas if i})
        if not ids:
            return saida
        conn = _conectar()
        try:
            for i in range(0, len(ids), 400):
                lote = ids[i:i + 400]
                marcas = ",".join("?" * len(lote))
                for r in conn.execute(
                        "SELECT r.vuupt_route_id, r.status AS status_rota, r.iniciada_em, "
                        "p.service_id, p.situacao, p.failed_reason_id, p.completed_at "
                        "FROM nucleo_rotas r LEFT JOIN nucleo_paradas p ON p.rota_id = r.id "
                        f"WHERE r.vuupt_route_id IN ({marcas}) AND r.status != 'CANCELADA'", lote):
                    rota = saida.setdefault(r["vuupt_route_id"], {
                        "saiu": bool(r["iniciada_em"]) or r["status_rota"] in ("EM_ROTA", "CONCLUIDA"),
                        "iniciada_em": r["iniciada_em"],
                        "paradas": {}})
                    if r["service_id"] is not None:
                        rota["paradas"][r["service_id"]] = r
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"[portal] status pelo núcleo indisponível, seguindo pela Vuupt: {e}")
        return {}
    return saida


def _hora_do_nucleo(texto) -> str:
    """HH:MM de nucleo_rotas.iniciada_em (hora local, AAAA-MM-DD HH:MM:SS); fora do formato, vazio."""
    try:
        return datetime.strptime(str(texto), "%Y-%m-%d %H:%M:%S").strftime("%H:%M")
    except ValueError:
        return ""


def _servico_pelo_nucleo(servico: dict, parada) -> dict:
    """O serviço da listagem com a execução do NÚCLEO por cima (status, resultado e hora).
    Se a Vuupt estiver MAIS adiantada, vale ela: o núcleo só fica atrás quando depende do
    espelho (rota fora do nosso app, ou baixa feita pela Torre direto na Vuupt -- até 30 min),
    e entrega já baixada não pode voltar a "Em rota". Parada que o núcleo não tem (ou tirou
    da rota) fica como veio."""
    fase = _FASE_NUCLEO.get(parada["situacao"]) if parada is not None else None
    if fase is None:
        return servico
    if _FASE_VUUPT.get(servico.get("status"), 0) > fase[0]:
        return servico
    novo = {**servico, "status": fase[1]}
    if fase[1] == "done":
        insucesso = parada["situacao"] == "INSUCESSO"
        novo["status_done"] = "failed" if insucesso else "success"
        novo["failed_reason_id"] = (parada["failed_reason_id"] or servico.get("failed_reason_id")) if insucesso else None
        novo["completed_at"] = local_para_vuupt(parada["completed_at"]) or servico.get("completed_at")
    return novo


def carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ── Helpers ────────────────────────────────────────────────────────────────────

def codigo_base(codigo: str) -> str:
    """'#PS-36327-R1' -> 'PS-36327' (mesma regra de planejamento_rotas)."""
    m = _PADRAO_CODIGO_BASE.search((codigo or "").lstrip("#").strip())
    return m.group(0).upper() if m else (codigo or "").lstrip("#")


def codigos_base_lista(codigo: str) -> list[str]:
    return [codigo_base(c.strip()) for c in (codigo or "").split(",") if c.strip()]


def _parse_dt(valor) -> datetime | None:
    """Datas da VUUPT vêm como ISO com offset ('2026-09-08T10:42:00-03:00')
    ou 'YYYY-MM-DD HH:MM:SS' -- esta em UTC sem fuso (scheduled_start,
    completed_at, created_at; mesma regra de nucleo.normalizacao.
    vuupt_para_local). Devolve datetime no fuso de São Paulo (naive) ou None."""
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(str(valor).replace(" ", "T").replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(FUSO).replace(tzinfo=None)


def _hora(valor) -> str:
    dt = _parse_dt(valor)
    return dt.strftime("%H:%M") if dt else ""


def _data_agendada(servico: dict) -> date | None:
    dt = _parse_dt(servico.get("scheduled_start"))
    return dt.date() if dt else None


def _volumes(servico: dict) -> int:
    try:
        return max(int(float(servico.get("dimension_3") or 0)), 1)
    except (TypeError, ValueError):
        return 1


def _servicos_da_rota(rota: dict) -> list[dict]:
    w = rota.get("services")
    if isinstance(w, dict):
        return w.get("data", []) or []
    return w if isinstance(w, list) else []


def _desembrulhar(obj, chave: str):
    """include=customer/agent vem como {"data": {...}} ou direto."""
    v = (obj or {}).get(chave)
    if isinstance(v, dict) and isinstance(v.get("data"), dict):
        return v["data"]
    return v if isinstance(v, dict) else {}


def _janela(cliente: dict) -> str:
    ini, fim = str(cliente.get("operating_hour_start") or "")[:5], str(cliente.get("operating_hour_end") or "")[:5]
    if not ini or not fim or (ini == "00:00" and fim in ("24:00", "23:59")):
        return ""  # dia inteiro = sem janela
    return f"{ini}–{fim}"


_PADRAO_CEP = re.compile(r"^\d{5}-?\d{3}$")


def _endereco_curto(endereco: str) -> str:
    """'Rua X 120 - Apto 44 Vila P, Vila P, Santo Andre - SP, 09190-250, Brasil'
    -> 'Rua X 120 - Apto 44 Vila P, Santo Andre - SP' (sem CEP/país e sem
    parte repetida). O completo fica em endereco_completo."""
    partes = []
    for p in (endereco or "").split(","):
        p = p.strip()
        if not p or p.lower() in ("brasil", "brazil") or _PADRAO_CEP.match(p):
            continue
        if partes and (p.lower() == partes[-1].lower() or partes[-1].lower().endswith(p.lower())):
            continue
        partes.append(p)
    return ", ".join(partes)


_PADRAO_ROTA_PLANEJAMENTO = re.compile(r"^Planejamento\s*-\s*\d{2}/\d{2}/\d{4}\s*-\s*#?(\d+)", re.IGNORECASE)


def _rota_curta(nome: str, rota_id) -> str:
    """'Planejamento - 08/09/2026 - #12' -> 'Rota 12'; outros nomes ficam."""
    m = _PADRAO_ROTA_PLANEJAMENTO.match(nome or "")
    if m:
        return f"Rota {m.group(1)}"
    return nome or f"Rota {rota_id}"


def dia_local_da_rota(rota: dict) -> date | None:
    """Dia LOCAL em que a rota começa. start_at da VUUPT vem em UTC SEM
    fuso (armadilha do projeto: rota das 22h de SP começa 01h UTC do dia
    seguinte) -- mesma conversão da Torre."""
    try:
        return date.fromisoformat(str(vuupt_para_local(rota.get("start_at")))[:10])
    except (TypeError, ValueError):
        return None


def _ddmm(d: date) -> str:
    return d.strftime("%d/%m")


def _dia_semana(d: date) -> str:
    return ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"][d.weekday()]


def _conectar() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def nf_por_codigo(codigos_base: set[str]) -> dict[str, str]:
    """{codigo base: "111, 222"}. Delega a nucleo.nf_pedido (fonte unica de NF
    por PS, usada em todas as telas)."""
    if not codigos_base:
        return {}
    try:
        from nucleo.nf_pedido import nf_por_codigo as _nf
        return _nf(list(codigos_base))
    except Exception as e:
        logger.warning(f"[portal] NF por código falhou: {e}")
        return {}


def ps_e_nf(codigo, conn=None) -> str:
    """'PS-1 · NF 123' (sem NF: 'PS-1 · NF —'; varias: 'NF 1, 2') para textos de
    e-mail/mensagem. Falha de banco nunca quebra: cai no traco."""
    try:
        from nucleo.nf_pedido import SEM_NF, nf_do_codigo, nf_por_codigo as _nf
        nf = nf_do_codigo(codigo, _nf([codigo], conn)) or SEM_NF
    except Exception:  # noqa: BLE001
        nf = "—"
    return f"{codigo} · NF {nf}"


def cancelados_na_stokki(codigos_base: set[str]) -> set[str]:
    """Códigos base cancelados na Stokki, pelo coletor do galpão (galpao_pedidos,
    1 min) -- a mesma fonte do status CANCELADO da tela /pedidos. Falha = vazio
    (o portal segue como antes)."""
    if not codigos_base:
        return set()
    try:
        conn = _conectar()
        try:
            achados: set[str] = set()
            lista = sorted(codigos_base)
            for i in range(0, len(lista), 900):
                lote = lista[i:i + 900]
                achados.update(r["codigo"] for r in conn.execute(
                    f"SELECT codigo FROM galpao_pedidos WHERE situacao = 'Cancelado' "
                    f"AND codigo IN ({','.join('?' * len(lote))})", lote))
            return achados
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"[portal] cancelados na Stokki indisponível: {e}")
        return set()


def _catalogo_motoristas(config: dict) -> dict:
    cfg = config.get("motoristas", {})
    try:
        catalogo = CatalogoMotoristas.carregar(cfg.get("planilha", ""), cfg.get("json_fallback", ""))
        return {m.agent_id: m for m in catalogo.motoristas if m.agent_id}
    except Exception as e:
        logger.warning(f"[portal] catálogo de motoristas indisponível: {e}")
        return {}


# ── Pedido (linha da tabela) ───────────────────────────────────────────────────

def _linha(servico: dict, situacao: str, nfs: dict[str, str], **extra) -> dict:
    cliente = _desembrulhar(servico, "customer")
    codigo = servico.get("code", "") or ""
    complemento = servico.get("address_complement") or ""
    endereco = servico.get("address") or ""
    return {
        "service_id": servico.get("id"),
        "sender_id": servico.get("sender_id"),
        "codigo": "#" + codigo.lstrip("#"),
        "nf": ", ".join(filter(None, (nfs.get(c, "") for c in codigos_base_lista(codigo)))),
        "destinatario": cliente.get("name") or (servico.get("title") or "")[:80],
        "endereco": _endereco_curto(endereco),
        "endereco_completo": (endereco + (" · " + complemento if complemento else "")).strip(),
        "telefone_destinatario": cliente.get("phone_number") or servico.get("phone_number") or "",
        "janela_atendimento": _janela(cliente),
        "volumes": _volumes(servico),
        "situacao": situacao,
        "situacao_rotulo": ROTULOS[situacao],
        "criado_em": (_parse_dt(servico.get("created_at")) or datetime.min).strftime("%d/%m/%Y %H:%M")
        if servico.get("created_at") else "",
        "observacoes": servico.get("note") or "",
        "agendado_para": None,
        # Dia a que a linha pertence na lista corrida (21/09): o dia da rota,
        # ou o dia de hoje pra quem ainda não tem rota.
        "data": "", "data_rotulo": "",
        "motorista": "", "rota": "", "placa": "", "ordem": None, "total_paradas": None,
        "detalhe": "", "concluido_em": "", "motivo": "", "failed_reason_id": None, "comprovante": False,
        "reentrega": bool(re.search(r"-R\d+", codigo, re.IGNORECASE)),
        **extra,
    }


# ── Coleta ─────────────────────────────────────────────────────────────────────

def _remetentes(sender) -> tuple[int, ...]:
    """Um sender_id (login avulso) ou vários (login de grupo, 17/09), sempre
    como tupla ordenada -- serve de chave de cache e de filtro."""
    if isinstance(sender, (int, str)):
        return (int(sender),)
    return tuple(sorted({int(s) for s in sender}))


def buscar_rotas_do_dia(token: str, data_alvo: date) -> list[dict]:
    """Rotas da VUUPT com start_at no dia, com services/customer/agent. Separado
    de linhas_das_rotas pra quem percorre VARIOS embarcadores (e-mail diario
    notificar_nfs_em_rota.py) buscar na VUUPT uma vez so."""
    inicio = data_alvo.strftime("%Y-%m-%d") + " 00:00:00"
    fim = (data_alvo + timedelta(days=1)).strftime("%Y-%m-%d") + " 00:00:00"
    filtro = [{"field": "start_at", "operator": "gte", "value": inicio},
              {"field": "start_at", "operator": "lt", "value": fim}]
    return listar_rotas(token, include=["services", "services.customer", "agent"], filtro=filtro)


def buscar_rotas_do_periodo(token: str, de: date, ate: date) -> list[dict]:
    """Rotas dos dias LOCAIS [de, ate] numa chamada só (a lista corrida,
    21/09). Os limites saem de janela_utc_do_dia porque o start_at da
    VUUPT é UTC -- filtrar com a data local crua pegava o dia errado nas
    pontas (rota da noite)."""
    inicio, _ = janela_utc_do_dia(de)
    _, fim = janela_utc_do_dia(ate)
    filtro = [{"field": "start_at", "operator": "gte", "value": inicio},
              {"field": "start_at", "operator": "lt", "value": fim}]
    return listar_rotas(token, include=["services", "services.customer", "agent"], filtro=filtro)


def _coletar_rotas(token: str, sender_id, data_alvo: date, motoristas: dict, nfs_cache: dict,
                   status_nucleo: bool = False, do_nucleo: bool = False) -> list[dict]:
    rotas = fonte_nucleo.rotas_periodo(data_alvo, data_alvo) if do_nucleo else buscar_rotas_do_dia(token, data_alvo)
    return linhas_das_rotas(rotas, sender_id, motoristas, nfs_cache, status_nucleo=status_nucleo)


def rotas_do_dia(config: dict, dia: date) -> tuple[list[dict], bool]:
    """(rotas do dia, vieram_do_nucleo): a mesma escolha de fonte que a tela do portal faz."""
    if fonte_nucleo.ligada(config):
        return fonte_nucleo.rotas_periodo(dia, dia), True
    return buscar_rotas_do_dia(config.get("vuupt_api", {}).get("token", ""), dia), False


def pedidos_finais_das_rotas(rotas: list[dict], sender_id, motoristas: dict, dia: date,
                             do_nucleo: bool) -> list[dict]:
    """Lista final de pedidos das rotas, igual à da tela do portal (status pelo núcleo, dia
    carimbado, cancelado na Stokki e tentativas unidas), para as rotinas de aviso usarem a
    mesma lista que o cliente vê."""
    nfs: dict[str, str] = {}
    linhas = _carimbar_dia(linhas_das_rotas(rotas, sender_id, motoristas, nfs, status_nucleo=True), dia)
    cancelados = cancelados_na_stokki({b for p in linhas for b in codigos_base_lista(p["codigo"])})
    return unir_tentativas(linhas, dia, cancelados, esconder_nao_coletado=not do_nucleo)


def linhas_das_rotas(rotas: list[dict], sender_id, motoristas: dict, nfs_cache: dict,
                     status_nucleo: bool = False) -> list[dict]:
    """Pedidos do embarcador (ou das empresas do grupo) nas rotas dadas, com a
    situação parada a parada. status_nucleo (só o portal liga, pela chave
    portal_cliente.status_nucleo.ativo): status pelo que o núcleo registrou --
    ver ROTULO_PROGRAMADO_NUCLEO, e a hora da saída do carro vem do núcleo quando a Vuupt não
    tem. O e-mail das 07h e o aviso "Em rota" também chamam com ele (mesmos nomes do portal);
    o resumo das 20h chama sem e não muda."""
    remetentes = _remetentes(sender_id)
    execucao = _execucao_no_nucleo(r.get("id") for r in rotas) if status_nucleo else {}
    # NF de todos os pedidos do cliente nas rotas, numa query só.
    codigos = set()
    for rota in rotas:
        for s in _servicos_da_rota(rota):
            if s.get("sender_id") in remetentes:
                codigos.update(codigos_base_lista(s.get("code", "")))
    nfs_cache.update(nf_por_codigo(codigos))

    linhas = []
    for rota in rotas:
        if rota.get("status") == "canceled":
            continue
        validos = [s for s in _servicos_da_rota(rota) if s.get("status") != "canceled"]
        no_nucleo = execucao.get(rota.get("id"))
        if no_nucleo:
            validos = [_servico_pelo_nucleo(s, no_nucleo["paradas"].get(s.get("id"))) for s in validos]
        # o carro saiu: o núcleo registrou o início (ou a Vuupt, quando o espelho ainda não chegou)
        saiu = bool(no_nucleo and no_nucleo["saiu"]) or bool(rota.get("started_at"))
        total = len(validos)
        agent_id = rota.get("agent_id")
        m = motoristas.get(agent_id)
        agente = _desembrulhar(rota, "agent")
        motorista = (m.nome if m else None) or agente.get("name") or ""
        placa = (m.placa if m else None) or ""
        # start_at vem em UTC sem fuso: sem converter, a rota das 06:00
        # aparecia pro cliente como "saída 09:00" (achado 21/09).
        saida = (vuupt_para_local(rota.get("start_at")) or "")[11:16]
        dia_rota = dia_local_da_rota(rota)
        iniciada = _hora(rota.get("started_at"))
        if not iniciada and status_nucleo and no_nucleo:
            iniciada = _hora_do_nucleo(no_nucleo.get("iniciada_em"))
        # Próxima parada da rota = 1ª não finalizada (pra "parada N de M").
        entregues_rota = sum(1 for s in validos if s.get("status") == "done")

        for ordem, s in enumerate(validos, start=1):
            if s.get("sender_id") not in remetentes:
                continue
            status = s.get("status")
            if status == "done":
                if s.get("status_done") == "failed":
                    situacao, detalhe = "insucesso", texto_do_motivo(s.get("failed_reason_id"))
                else:
                    situacao, detalhe = "entregue", f"Entregue {_hora(s.get('completed_at'))}".strip()
            elif status_nucleo and status in ("on_route", "arrived"):
                situacao = "proxima_entrega"
                detalhe = f"Parada {ordem} de {total} · " + ("motorista no local" if status == "arrived"
                                                              else "motorista a caminho")
            elif status in ("on_route", "arrived") or (status_nucleo and saiu):
                situacao = "em_rota"
                detalhe = f"Parada {ordem} de {total}" + (f" · {entregues_rota} já feitas" if entregues_rota else "")
            else:
                situacao = "programado"
                detalhe = f"Parada {ordem} de {total} · saída {saida}" if saida else f"Parada {ordem} de {total}"
            linhas.append(_linha(
                s, situacao, nfs_cache,
                motorista=motorista, rota=_rota_curta(rota.get("name"), rota.get("id")), placa=placa,
                ordem=ordem, total_paradas=total, detalhe=detalhe,
                concluido_em=_hora(s.get("completed_at")) if status == "done" else "",
                motivo=texto_do_motivo(s.get("failed_reason_id")) if situacao == "insucesso" else "",
                failed_reason_id=s.get("failed_reason_id") if situacao == "insucesso" else None,
                comprovante=(situacao == "entregue"),
                rota_iniciada_em=iniciada,
                data=dia_rota.isoformat() if dia_rota else "",
                data_rotulo=f"{_dia_semana(dia_rota)} {_ddmm(dia_rota)}" if dia_rota else "",
            ))
            if status_nucleo and situacao == "programado":
                linhas[-1]["situacao_rotulo"] = ROTULO_PROGRAMADO_NUCLEO
    return linhas


def _sem_servico_do_nucleo(remetentes: tuple[int, ...], config: dict | None) -> list[dict]:
    """Pool direto da Stokki (planejamento.fonte_pool = stokki): o pedido que ainda nao tem
    servico na Vuupt so existe no nucleo, com id sintetico negativo, no MESMO formato do
    servico. Sem a chave devolve [] sem ler nada (igual a antes)."""
    if nucleo_pool.fonte_pool(config) != nucleo_pool.FONTE_STOKKI:
        return []
    return [s for s in nucleo_pool.listar_pool(incluir_sem_servico=True)
            if s.get("_sem_servico_vuupt") and s.get("sender_id") in remetentes]


def servico_sem_servico(service_id) -> dict | None:
    """Pedido sem servico na Vuupt pelo id sintetico (-id_pool), no formato do servico; None se o
    id nao e sintetico, o pedido nao existe, nao esta ABERTO ou ja ganhou servico (a tela
    recarregada traz o id real)."""
    if not nucleo_pool.eh_sem_servico(service_id):
        return None
    from nucleo import banco as nucleo_banco, pedidos as nucleo_pedidos
    conn = nucleo_banco.conectar()
    try:
        codigo = nucleo_pedidos.codigo_por_id_sintetico(conn, service_id)
        linha = conn.execute("SELECT * FROM nucleo_pedidos WHERE codigo = ?", (codigo,)).fetchone() if codigo else None
        # linha orfa (servico agrupado/renomeado na Vuupt) nao e pedido sem servico: o portal nao a serve
        legitimo = linha is not None and nucleo_pedidos.eh_sem_servico_legitimo(conn, linha)
    finally:
        conn.close()
    if not legitimo or linha["status"] != nucleo_banco.PEDIDO_ABERTO:
        return None
    return nucleo_pool.pedido_para_servico(linha)


def _coletar_sem_rota(vuupt: VuuptClient, sender_id, data_alvo: date, nfs_cache: dict,
                      config: dict | None = None) -> tuple[list[dict], list[dict]]:
    """(linhas do dia sem rota, agendados futuros). Filtra por sender_id na
    API (uma consulta por empresa do grupo) e reconfere localmente (a API às
    vezes ignora filtro). Com a fonte stokki entram tambem os pedidos do
    embarcador que ainda nao tem servico na Vuupt (so no nucleo)."""
    servicos = []
    if fonte_nucleo.ligada(config):
        # fonte núcleo: só o que NÓS temos aberto e fora de rota; a Vuupt não é consultada
        servicos = fonte_nucleo.sem_rota(_remetentes(sender_id))
    else:
        for remetente in _remetentes(sender_id):
            filtro = [{"field": "status", "operator": "eq", "value": "not_assigned"},
                      {"field": "sender_id", "operator": "eq", "value": remetente}]
            servicos += [s for s in vuupt.listar_servicos(filtro, per_page=100, include=["customer"])
                         if s.get("sender_id") == remetente]
        servicos += _sem_servico_do_nucleo(_remetentes(sender_id), config)
    nfs_cache.update(nf_por_codigo({c for s in servicos for c in codigos_base_lista(s.get("code", ""))}))

    do_dia, futuros = [], []
    for s in servicos:
        agendada = _data_agendada(s)
        if agendada is None:
            do_dia.append(_linha(s, "aguardando_saida", nfs_cache, detalhe="Aguardando roteirização"))
        elif agendada <= data_alvo:
            do_dia.append(_linha(s, "aguardando_saida", nfs_cache,
                                 detalhe=f"Agendado {_ddmm(agendada)} · aguardando roteirização",
                                 agendado_para=agendada.isoformat()))
        else:
            hora = _hora(s.get("scheduled_start"))
            futuros.append(_linha(s, "agendado", nfs_cache,
                                  detalhe=f"Agendado {_dia_semana(agendada)} {_ddmm(agendada)}" + (f" · {hora}" if hora and hora != "00:00" else ""),
                                  agendado_para=agendada.isoformat(),
                                  data=agendada.isoformat(),
                                  data_rotulo=f"{_dia_semana(agendada)} {_ddmm(agendada)}"))
    return do_dia, futuros


def _coletar_atencao(sender_id) -> list[dict]:
    """Insucessos aguardando decisão do embarcador, agrupados por empresa +
    motivo (é assim que aplicar_decisao aplica a resposta: por grupo
    sender_id + failed_reason_id)."""
    remetentes = _remetentes(sender_id)
    try:
        conn = _conectar()
        try:
            rows = conn.execute(
                "SELECT service_id, code, sender_id, failed_reason_id, primeira_notificacao_em "
                f"FROM insucessos_aguardando_resposta WHERE sender_id IN ({','.join('?' * len(remetentes))}) "
                "AND status = 'PENDENTE' ORDER BY primeira_notificacao_em", remetentes).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"[portal] insucessos_aguardando_resposta indisponível: {e}")
        return []
    grupos: dict[tuple, dict] = {}
    for r in rows:
        g = grupos.setdefault((r["sender_id"], r["failed_reason_id"]), {
            "sender_id": r["sender_id"],
            "failed_reason_id": r["failed_reason_id"],
            "motivo": texto_do_motivo(r["failed_reason_id"]),
            "pergunta": pergunta_do_motivo(r["failed_reason_id"]),
            "codigos": [], "service_ids": [], "desde": r["primeira_notificacao_em"],
        })
        codigo = "#" + (r["code"] or "").lstrip("#")
        if codigo not in g["codigos"]:  # reentrega repete o code do original
            g["codigos"].append(codigo)
        g["service_ids"].append(r["service_id"])
    # NF de cada PS do grupo (a tela mostra "PS · NF")
    from nucleo.nf_pedido import nf_do_codigo
    mapa = nf_por_codigo({c for g in grupos.values() for c in g["codigos"]})
    for g in grupos.values():
        g["nfs"] = {c: nf_do_codigo(c, mapa) for c in g["codigos"]}
    return list(grupos.values())


def _historico(vuupt: VuuptClient, sender_id: int, hoje: date) -> dict | None:
    desde = (hoje - timedelta(days=HISTORICO_DIAS)).isoformat()
    filtro = [{"field": "status", "operator": "eq", "value": "done"},
              {"field": "sender_id", "operator": "eq", "value": sender_id},
              {"field": "completed_at", "operator": "gte", "value": desde}]
    try:
        servicos = [s for s in vuupt.listar_servicos(filtro, per_page=100, limite_paginas=20)
                    if s.get("sender_id") == sender_id and (s.get("completed_at") or "")[:10] >= desde]
    except Exception as e:
        logger.warning(f"[portal] histórico 30d indisponível: {e}")
        return None
    entregues = [s for s in servicos if s.get("status_done") != "failed"]
    insucessos = [s for s in servicos if s.get("status_done") == "failed"]
    primeira = sum(1 for s in entregues if not re.search(r"-R\d+", s.get("code") or "", re.IGNORECASE))
    return {"entregues": len(entregues), "insucessos": len(insucessos), "primeira": primeira}


def somar_historico(partes: list[dict | None]) -> dict | None:
    """Junta as contagens de cada empresa do grupo; o percentual de 1ª
    tentativa sai do total, não da média. Tudo indisponível -> None (o card
    some da tela)."""
    validas = [p for p in partes if p]
    if not validas:
        return None
    entregues = sum(p["entregues"] for p in validas)
    return {
        "dias": HISTORICO_DIAS,
        "entregues": entregues,
        "insucessos": sum(p["insucessos"] for p in validas),
        "primeira_tentativa_pct": round(100 * sum(p["primeira"] for p in validas) / entregues) if entregues else None,
    }


# ── Cache ──────────────────────────────────────────────────────────────────────

_cache_dia: dict[tuple, tuple[float, dict]] = {}
_cache_hist: dict[int, tuple[float, dict | None]] = {}
# Rotas por dia (ISO). Fora dos outros caches porque NÃO dependem do
# remetente: 14 dias x cada cliente a cada 5 min seria 14x o tráfego com a
# VUUPT -- assim a janela é buscada uma vez e serve todo mundo, e a carga
# seguinte rebusca só o dia de hoje.
_cache_rotas: dict[str, tuple[float, list[dict]]] = {}
_lock = threading.Lock()


def limpar_caches() -> None:
    """Zera tudo -- usado pelos testes."""
    with _lock:
        _cache_dia.clear()
        _cache_hist.clear()
        _cache_rotas.clear()


def _envelhecer_caches(segundos: float) -> None:
    """Finge que tudo em cache foi buscado `segundos` atrás (testes)."""
    with _lock:
        for cache in (_cache_dia, _cache_rotas):
            for k, (quando, valor) in list(cache.items()):
                cache[k] = (quando - segundos, valor)


def _rotas_por_dia(token: str, de: date, ate: date, hoje: date, forcar: bool,
                   do_nucleo: bool = False) -> dict[str, list[dict]]:
    """Rotas de cada dia da janela, do cache quando dá. Dia passado vale 1 h
    (não muda mais), o dia corrente vale os mesmos 5 min do resto da tela.
    Do núcleo é consulta local, sem cache próprio (e sem misturar com o da Vuupt)."""
    dias = [de + timedelta(days=i) for i in range((ate - de).days + 1)]
    if do_nucleo:
        por_dia: dict[str, list[dict]] = {d.isoformat(): [] for d in dias}
        for rota in fonte_nucleo.rotas_periodo(de, ate):
            dia = dia_local_da_rota(rota)
            if dia and dia.isoformat() in por_dia:
                por_dia[dia.isoformat()].append(rota)
        return por_dia
    agora = time.time()
    with _lock:
        faltando = [d for d in dias
                    if forcar or not _cache_rotas.get(d.isoformat())
                    or agora - _cache_rotas[d.isoformat()][0] >= (CACHE_DIA_SEGUNDOS if d >= hoje
                                                                  else CACHE_ROTAS_PASSADO_SEGUNDOS)]
    if faltando:
        # Uma chamada só, do mais antigo que falta até o mais novo -- na
        # prática, depois da primeira carga isso é (hoje, hoje).
        ini, fim = min(faltando), max(faltando)
        novas: dict[str, list[dict]] = defaultdict(list)
        for rota in buscar_rotas_do_periodo(token, ini, fim):
            dia = dia_local_da_rota(rota)
            if dia:
                novas[dia.isoformat()].append(rota)
        quando = time.time()
        with _lock:
            for i in range((fim - ini).days + 1):
                chave = (ini + timedelta(days=i)).isoformat()
                _cache_rotas[chave] = (quando, novas.get(chave, []))
            limite = (hoje - timedelta(days=max(DIAS_JANELA_OPCOES) + 7)).isoformat()
            for k in [k for k in _cache_rotas if k < limite]:
                _cache_rotas.pop(k, None)
    with _lock:
        return {d.isoformat(): _cache_rotas.get(d.isoformat(), (0, []))[1] for d in dias}


def montar_dia(sender_id, data_alvo: date, config: dict | None = None, forcar: bool = False) -> dict:
    """sender_id: um remetente (login avulso) ou a lista do grupo."""
    remetentes = _remetentes(sender_id)
    chave = (remetentes, data_alvo.isoformat())
    agora = time.time()
    with _lock:
        hit = _cache_dia.get(chave)
        if hit and not forcar and agora - hit[0] < CACHE_DIA_SEGUNDOS:
            return hit[1]
    dados = _montar_dia(remetentes, data_alvo, config or carregar_config())
    with _lock:
        _cache_dia[chave] = (time.time(), dados)
        # não deixa o cache crescer sem limite (datas antigas navegadas)
        if len(_cache_dia) > 200:
            for k in sorted(_cache_dia, key=lambda k: _cache_dia[k][0])[:100]:
                _cache_dia.pop(k, None)
    return dados


def invalidar_cache(sender_id: int) -> None:
    """Depois de uma ação do cliente (resposta a insucesso) o próximo
    carregamento busca de novo."""
    with _lock:
        for k in [k for k in _cache_dia if int(sender_id) in k[0]]:
            _cache_dia.pop(k, None)


ORDEM_SITUACAO = {"insucesso": 0, "proxima_entrega": 1, "em_rota": 2, "programado": 3, "aguardando_saida": 4,
                  "entregue": 5, "cancelado": 6}


def _carimbar_dia(linhas: list[dict], dia: date) -> list[dict]:
    """Pedido ainda sem rota não tem dia de rota: na lista ele é de hoje."""
    for linha in linhas:
        if not linha.get("data"):
            linha["data"] = dia.isoformat()
            linha["data_rotulo"] = f"{_dia_semana(dia)} {_ddmm(dia)}"
    return linhas


# ── Uma linha por pedido (Hugo, 05/11) ─────────────────────────────────────────
# Original e reentregas (#PS-1, #PS-1-R1, ...) viram uma linha só, com a
# situação da última tentativa e o histórico. "Não coletado" é falha nossa
# (o motorista nem pegou a carga no galpão): o cliente não vê.
NAO_COLETADO = 5744
# Empate no mesmo dia: a de peso maior é a mais recente. Entregue vence
# sempre (tentativa depois da entrega é serviço duplicado na Vuupt).
_PESO_TENTATIVA = {"programado": 0, "insucesso": 1, "aguardando_saida": 2, "em_rota": 3, "proxima_entrega": 3,
                   "agendado": 4, "entregue": 5}


def _tentativa(p: dict) -> dict:
    return {k: p[k] for k in ("data", "data_rotulo", "situacao", "situacao_rotulo", "motivo", "concluido_em", "rota")}


def _so_nao_coletado(p: dict, dia: date) -> dict:
    """Todas as tentativas foram "não coletado": pro cliente o pedido ainda
    não saiu."""
    return {**p, "situacao": "aguardando_saida", "situacao_rotulo": ROTULOS["aguardando_saida"],
            "detalhe": "Aguardando roteirização", "motorista": "", "rota": "", "placa": "", "ordem": None,
            "total_paradas": None, "concluido_em": "", "motivo": "", "failed_reason_id": None,
            "comprovante": False, "rota_iniciada_em": "",
            "data": dia.isoformat(), "data_rotulo": f"{_dia_semana(dia)} {_ddmm(dia)}"}


def _como_cancelado(p: dict) -> dict:
    """Pedido cancelado na Stokki (Hugo, 18/11, PS-44507): fica no dia da última
    tentativa, sem motorista nem motivo."""
    return {**p, "situacao": "cancelado", "situacao_rotulo": ROTULOS["cancelado"],
            "detalhe": "Pedido cancelado", "motorista": "", "rota": "", "placa": "", "ordem": None,
            "total_paradas": None, "concluido_em": "", "motivo": "", "failed_reason_id": None,
            "comprovante": False, "rota_iniciada_em": ""}


def unir_tentativas(linhas: list[dict], dia: date, cancelados: set[str] | frozenset[str] = frozenset(),
                    esconder_nao_coletado: bool = True) -> list[dict]:
    """Uma linha por pedido (empresa + códigos base). `codigo` passa a ser o
    código base; o do serviço da última tentativa fica em `codigo_servico`
    (é o que casa com os insucessos aguardando resposta). Só entram no
    histórico as tentativas que terminaram e a atual: programado de rota
    antiga e rota duplicada não são tentativa. `cancelados` = códigos base
    cancelados na Stokki: o pedido (todos os códigos dele) que não foi
    entregue vira "Cancelado". `esconder_nao_coletado` falso (fonte núcleo, Hugo 14/12) mostra a
    tentativa "Não coletado" como o insucesso que ela é."""
    grupos: dict[tuple, list[dict]] = {}
    for p in linhas:
        grupos.setdefault((p.get("sender_id"), tuple(codigos_base_lista(p["codigo"]))), []).append(p)

    def recencia(p):
        return p["data"], _PESO_TENTATIVA.get(p["situacao"], 0)

    saida = []
    for (_, bases), grupo in grupos.items():
        validas = [p for p in grupo
                   if not (esconder_nao_coletado and p["situacao"] == "insucesso"
                           and p.get("failed_reason_id") == NAO_COLETADO)]
        cancelado = bool(bases) and all(b in cancelados for b in bases)
        if validas:
            entregues = [p for p in validas if p["situacao"] == "entregue"]
            final = dict(max(entregues or validas, key=recencia))
        elif cancelado:
            final = dict(max(grupo, key=recencia))
        else:
            final = _so_nao_coletado(max(grupo, key=recencia), dia)
        if cancelado and final["situacao"] != "entregue":
            final = _como_cancelado(final)
        tentativas = {}
        for p in sorted(validas, key=recencia):
            if p["situacao"] in ("entregue", "insucesso"):
                tentativas.setdefault((p["data"], p["situacao"], p["motivo"]), _tentativa(p))
        if final["situacao"] not in ("entregue", "insucesso"):
            tentativas[None] = _tentativa(final)
        final["tentativas"] = list(tentativas.values())
        final["tentativas_texto"] = "; ".join(
            " ".join(filter(None, (t["data"][8:10] + "/" + t["data"][5:7] if t["data"] else "", t["situacao_rotulo"])))
            + (f" ({t['motivo']})" if t["motivo"] else "")
            for t in final["tentativas"])
        final["codigo_servico"] = final["codigo"]
        final["codigo"] = "#" + ", ".join(bases) if bases else final["codigo"]
        saida.append(final)
    return saida


def _unir_com_futuros(pedidos: list[dict], futuros: list[dict], dia: date,
                      esconder_nao_coletado: bool = True) -> tuple[list[dict], list[dict]]:
    """Os agendados pra frente entram na união (a reentrega agendada é a
    última tentativa do pedido) e voltam pra lista deles."""
    todos = pedidos + futuros
    cancelados = cancelados_na_stokki({b for p in todos for b in codigos_base_lista(p["codigo"])})
    unidos = unir_tentativas(todos, dia, cancelados, esconder_nao_coletado)
    return ([p for p in unidos if p["situacao"] != "agendado"],
            [p for p in unidos if p["situacao"] == "agendado"])


def _kpis(pedidos: list[dict], atencao: list[dict]) -> dict:
    contagem = defaultdict(int)
    for p in pedidos:
        contagem[p["situacao"]] += 1
    return {
        "total": len(pedidos),
        "volumes": sum(p["volumes"] for p in pedidos),
        "entregues": contagem["entregue"],
        # "Em rota" do topo = tudo que está na rua; proxima_entrega é a parte que o motorista
        # está atendendo agora (só existe com o status pelo núcleo)
        "em_rota": contagem["em_rota"] + contagem["proxima_entrega"],
        "proxima_entrega": contagem["proxima_entrega"],
        "rotas_em_andamento": len({p["rota"] for p in pedidos if p["situacao"] in ("em_rota", "proxima_entrega")}),
        "programados": contagem["programado"],
        "aguardando_saida": contagem["aguardando_saida"],
        "insucessos": contagem["insucesso"],
        "aguardando_resposta": sum(len(g["codigos"]) for g in atencao),
    }


def _proximos_dias(futuros: list[dict]) -> list[dict]:
    por_dia: dict[str, list] = defaultdict(list)
    for f in futuros:
        por_dia[f["agendado_para"]].append(f)
    return [{"data": d, "rotulo": f"{_dia_semana(date.fromisoformat(d))} {_ddmm(date.fromisoformat(d))}",
             "pedidos": len(v)} for d, v in sorted(por_dia.items())][:PROXIMOS_DIAS_MAX]


def _historico_do_grupo(vuupt: VuuptClient, remetentes: tuple[int, ...], hoje: date,
                        do_nucleo: bool = False) -> dict | None:
    """30 dias, cache 1 h por remetente; no grupo soma as empresas."""
    if do_nucleo:
        return somar_historico([fonte_nucleo.historico(r, hoje, HISTORICO_DIAS) for r in remetentes])
    partes = []
    for remetente in remetentes:
        with _lock:
            hit = _cache_hist.get(remetente)
        if hit and time.time() - hit[0] < CACHE_HISTORICO_SEGUNDOS:
            partes.append(hit[1])
            continue
        parte = _historico(vuupt, remetente, hoje)
        with _lock:
            _cache_hist[remetente] = (time.time(), parte)
        partes.append(parte)
    return somar_historico(partes)


def _montar_dia(sender_id: tuple[int, ...], data_alvo: date, config: dict) -> dict:
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)
    hoje = date.today()
    motoristas = _catalogo_motoristas(config)
    nfs: dict[str, str] = {}

    pelo_nucleo = status_pelo_nucleo(config)
    do_nucleo = fonte_nucleo.ligada(config)
    linhas = _coletar_rotas(token, sender_id, data_alvo, motoristas, nfs, status_nucleo=pelo_nucleo,
                            do_nucleo=do_nucleo)
    sem_rota, futuros = ([], [])
    if data_alvo >= hoje:
        # pedido sem rota é "do dia" só olhando pra frente -- num dia passado
        # a lista é o que de fato rodou.
        sem_rota, futuros = _coletar_sem_rota(vuupt, sender_id, data_alvo, nfs, config)
    pedidos, futuros = _unir_com_futuros(_carimbar_dia(linhas + sem_rota, data_alvo), futuros, data_alvo,
                                         esconder_nao_coletado=not do_nucleo)

    pedidos.sort(key=lambda p: (ORDEM_SITUACAO.get(p["situacao"], 9), p.get("rota") or "", p.get("ordem") or 0, p["codigo"]))

    atencao = _coletar_atencao(sender_id) if data_alvo >= hoje else []
    proximos = _proximos_dias(futuros)
    historico = _historico_do_grupo(vuupt, sender_id, hoje, do_nucleo)

    return {
        "data": data_alvo.isoformat(),
        "data_rotulo": f"{_dia_semana(data_alvo)} {data_alvo.strftime('%d/%m/%Y')}",
        "hoje": data_alvo == hoje,
        "status_nucleo": pelo_nucleo,
        "atualizado_em": datetime.now().strftime("%H:%M"),
        "kpis": _kpis(pedidos, atencao),
        "pedidos": pedidos,
        "atencao": atencao,
        "aguardando_saida": [p for p in pedidos if p["situacao"] in ("aguardando_saida", "programado")],
        "proximos_dias": proximos,
        "agendados_futuros": futuros,
        "historico": historico,
    }


# ── Janela corrida (lista de vários dias) ──────────────────────────────────────

def montar_janela(sender_id, dias: int = DIAS_JANELA, config: dict | None = None,
                  forcar: bool = False, hoje: date | None = None) -> dict:
    """Mesma forma de montar_dia, mas a lista de pedidos é corrida: os
    últimos `dias` dias até hoje, do mais recente pro mais antigo. Os KPIs
    e os cards da lateral continuam sendo DE HOJE (decisão do Hugo, 21/09)
    -- quem quiser o total do período lê o bloco `periodo`."""
    remetentes = _remetentes(sender_id)
    dias = dias if dias in DIAS_JANELA_OPCOES else DIAS_JANELA
    hoje = hoje or date.today()
    chave = (remetentes, f"janela-{dias}", hoje.isoformat())
    agora = time.time()
    with _lock:
        hit = _cache_dia.get(chave)
        if hit and not forcar and agora - hit[0] < CACHE_DIA_SEGUNDOS:
            return hit[1]
    dados = _montar_janela(remetentes, dias, config or carregar_config(), hoje, forcar)
    with _lock:
        _cache_dia[chave] = (time.time(), dados)
        if len(_cache_dia) > 200:
            for k in sorted(_cache_dia, key=lambda k: _cache_dia[k][0])[:100]:
                _cache_dia.pop(k, None)
    return dados


def _montar_janela(sender_id: tuple[int, ...], dias: int, config: dict, hoje: date, forcar: bool) -> dict:
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)
    motoristas = _catalogo_motoristas(config)
    nfs: dict[str, str] = {}
    de = hoje - timedelta(days=dias - 1)   # a janela INCLUI hoje

    do_nucleo = fonte_nucleo.ligada(config)
    rotas = [r for lista in _rotas_por_dia(token, de, hoje, hoje, forcar, do_nucleo).values() for r in lista]
    pelo_nucleo = status_pelo_nucleo(config)
    linhas = linhas_das_rotas(rotas, sender_id, motoristas, nfs, status_nucleo=pelo_nucleo)
    # O que ainda não tem rota e o que está agendado pra frente são do
    # AGORA, não da janela -- mesma coleta da tela de um dia só.
    sem_rota, futuros = _coletar_sem_rota(vuupt, sender_id, hoje, nfs, config)
    pedidos, futuros = _unir_com_futuros(_carimbar_dia(linhas + sem_rota, hoje), futuros, hoje,
                                         esconder_nao_coletado=not do_nucleo)

    # Mais recente primeiro; dentro do dia, a mesma ordem da tela do dia.
    # Dois sorts porque o de dentro é crescente e o de fora decrescente
    # (sort do Python é estável, o segundo preserva o primeiro).
    pedidos.sort(key=lambda p: (ORDEM_SITUACAO.get(p["situacao"], 9), p.get("rota") or "",
                                p.get("ordem") or 0, p["codigo"]))
    pedidos.sort(key=lambda p: p["data"], reverse=True)

    atencao = _coletar_atencao(sender_id)
    do_dia = [p for p in pedidos if p["data"] == hoje.isoformat()]
    entregues = sum(1 for p in pedidos if p["situacao"] == "entregue")

    return {
        "data": hoje.isoformat(),
        "data_rotulo": f"{_dia_semana(hoje)} {hoje.strftime('%d/%m/%Y')}",
        "hoje": True,
        "status_nucleo": pelo_nucleo,
        "atualizado_em": datetime.now().strftime("%H:%M"),
        "kpis": _kpis(do_dia, atencao),
        "periodo": {
            "dias": dias,
            "de": de.isoformat(), "ate": hoje.isoformat(),
            "rotulo": f"Últimos {dias} dias",
            "intervalo": f"{_ddmm(de)} a {_ddmm(hoje)}",
            "total": len(pedidos),
            "entregues": entregues,
            "insucessos": sum(1 for p in pedidos if p["situacao"] == "insucesso"),
        },
        "pedidos": pedidos,
        "atencao": atencao,
        "aguardando_saida": [p for p in do_dia if p["situacao"] in ("aguardando_saida", "programado")],
        "proximos_dias": _proximos_dias(futuros),
        "agendados_futuros": futuros,
        "historico": _historico_do_grupo(vuupt, sender_id, hoje, do_nucleo),
    }


# ── Canhoto ────────────────────────────────────────────────────────────────────

def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def buscar_servico(token: str, service_id: int, incluir: str = "checklistAnswers") -> dict | None:
    """GET /services/{id} com checklist (comprovante) -- envelope
    {"service": ...}, {"data": ...} ou sem envelope. `incluir` troca o include
    (ex.: "customer" pra alteracao de entrega)."""
    try:
        resp = chamar_com_retry(requests.get, f"{API_BASE}/services/{service_id}",
                                headers=_headers(token), params={"include": incluir}, timeout=20)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        corpo = resp.json()
        for chave in ("service", "data"):
            if isinstance(corpo.get(chave), dict):
                return corpo[chave]
        return corpo
    except Exception as e:
        logger.warning(f"[portal] serviço {service_id} indisponível: {e}")
        return None


def buscar_servico_ou_nucleo(token: str, service_id: int, incluir: str = "checklistAnswers",
                             config: dict | None = None) -> dict | None:
    """buscar_servico, mas id negativo (pedido ainda sem servico na Vuupt, pool direto da Stokki)
    vem do nucleo: a Vuupt nunca e consultada com id sintetico. Sem a chave
    (planejamento.fonte_pool = stokki em `config`) id negativo nao existe: None."""
    if nucleo_pool.eh_sem_servico(service_id):
        if nucleo_pool.fonte_pool(config) != nucleo_pool.FONTE_STOKKI:
            return None
        return servico_sem_servico(service_id)
    return buscar_servico(token, service_id, incluir)


def checklist_id_do_servico(servico: dict) -> int | None:
    w = (servico or {}).get("checklistAnswers")
    lista = w.get("data") if isinstance(w, dict) else w
    if not lista:
        return None
    cl = lista[0] or {}
    if int(cl.get("images_quantity") or 0) <= 0:
        return None
    return cl.get("id")


def comprovante_proprio(servico: dict, config: dict) -> Path | None:
    """Comprovante no modelo da Freshlog (comprovante_entrega/, 17/11), com a
    foto original do canhoto. None = a foto nao baixou ou a geracao falhou:
    quem chama cai no PDF da Vuupt (baixar_canhoto_pdf)."""
    try:
        from comprovante_entrega import gerar_comprovante
        return gerar_comprovante.salvar_com_foto(servico, config, CANHOTOS_DIR, validade_s=3600)
    except Exception:
        logger.exception(f"[portal] comprovante proprio de {servico.get('code')} falhou")
        return None


def baixar_canhoto_pdf(token: str, checklist_id: int, codigo: str) -> Path | None:
    """Mesmo endpoint/nome de arquivo de expedir_pedidos.baixar_canhoto_pdf
    (dados/canhotos/canhoto_<codigo>.pdf) -- se a expedição já baixou,
    reaproveita."""
    CANHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    seguro = re.sub(r"[^A-Za-z0-9_-]", "_", (codigo or "").lstrip("#")) or str(checklist_id)
    destino = CANHOTOS_DIR / f"canhoto_{seguro}.pdf"
    if destino.exists() and destino.stat().st_size > 0:
        return destino
    try:
        resp = chamar_com_retry(requests.get, f"{API_BASE}/checklists/{checklist_id}/print",
                                headers={"Authorization": f"Bearer {token}", "Accept": "application/pdf"}, timeout=60)
        resp.raise_for_status()
        if not resp.content:
            return None
        destino.write_bytes(resp.content)
        return destino
    except Exception as e:
        logger.warning(f"[portal] canhoto checklist {checklist_id} falhou: {e}")
        return None

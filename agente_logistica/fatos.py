# -*- coding: utf-8 -*-
"""
agente_logistica/fatos.py

Le o banco e devolve um dict por pedido-base (PS-N; a reentrega -R1 cai na linha do original).
E a unica parte do agente que conhece as tabelas dos outros modulos (nucleo, vigia, retrato da
Stokki, portal). So le, sem rede. Horarios em hora local ingenua: todas as colunas lidas aqui ja
sao gravadas em hora local (o nucleo converte o UTC da Vuupt ao gravar), entao nada e convertido.
"""
import logging
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from agente_logistica.data_devida import (
    AGUARDANDO_DATA_CLIENTE, AGUARDANDO_TRANSPORTADORA, AREA_NAO_ATENDIDA, DEDICADO_SEM_DATA, RETIRADA,
    SEM_CADASTRO_NUCLEO,
)
from agente_logistica.sensiveis import chave_documento
from nucleo.prontidao_stokki import EMBARCADORES_ESPERA_NAO_BARRA, STATUS_STOKKI_BARRA_ROTA, codigos_base
from regras.complexidade_entrega import carregar_ajustes_manuais, dias_efetivos
from regras.transportadoras import CatalogoTransportadoras
from roteirizacao.registro_dia_fixo import data_nao_e_do_cliente
from vigia import banco as vigia_banco
from vigia import regras as vigia_regras
from vigia.vigiar import HORAS_RETRATO_VALIDO, _colunas, _consultar, _d, _dt, coletar_fatos

logger = logging.getLogger(__name__)

_TENTATIVA = re.compile(r"-R(\d+)$")


def retrato_ok(conn: sqlite3.Connection, agora: datetime) -> bool:
    """A ultima listagem completa da Stokki tem menos de HORAS_RETRATO_VALIDO?"""
    if not _colunas(conn, "vigia_listagens"):
        return False
    ultima = _dt(vigia_banco.ultima_listagem_completa(conn))
    return bool(ultima and agora - ultima < timedelta(hours=HORAS_RETRATO_VALIDO))


def coletar(conn: sqlite3.Connection, agora: datetime, *, ajustes_cliente: dict | None = None,
            catalogo=None) -> list[dict]:
    """Um dict por pedido-base aberto. `ajustes_cliente` e `catalogo` sao injetaveis para teste."""
    if ajustes_cliente is None:
        ajustes_cliente = carregar_ajustes_manuais()
    if catalogo is None:
        catalogo = _carregar_catalogo(conn)

    por_base: dict[str, list[dict]] = {}
    for f in coletar_fatos(conn, agora.date()):
        for base in codigos_base(f["codigo"]):
            if not _nao_e_pedido(base):
                por_base.setdefault(base, []).append(f)

    dados = _carregar(conn, agora.date())
    montados = (_montar(conn, base, fatos, dados, ajustes_cliente, catalogo) for base, fatos in por_base.items())
    return [m for m in montados if m]


def _nao_e_pedido(base: str) -> bool:
    """Servico da rota sem pedido na Stokki nem data devida ao cliente: a coleta que a Fresh faz no cliente
    ("COLETA QUATRO ESTRELAS 23-12-2026") e o lancamento manual ("LANC-CRISTIANO-031126-PS42982"). Ficam fora
    do acompanhamento (Hugo, 26/12/2026)."""
    return base.upper().startswith(("COLETA", "LANC-"))


def _carregar_catalogo(conn: sqlite3.Connection) -> CatalogoTransportadoras | None:
    try:
        return CatalogoTransportadoras.carregar_do_banco(Path(conn.execute("PRAGMA database_list").fetchone()[2]))
    except Exception as e:  # noqa: BLE001 - sem catalogo a rodada segue, so sem marcar redespacho
        logger.warning(f"catalogo de transportadoras nao carregou, seguindo sem redespacho ({e})")
        return None


def _agrupar_por_base(linhas, coluna: str) -> dict[str, list]:
    grupos: dict[str, list] = {}
    for r in linhas:
        for base in codigos_base(r[coluna]):
            grupos.setdefault(base, []).append(r)
    return grupos


def _insucessos(conn: sqlite3.Connection) -> list[dict]:
    """Insucessos do mais antigo pro mais novo: paradas e, para a baixa fora de rota (que nao tem parada),
    a linha de nucleo_servicos. Servico que tem parada INSUCESSO fica de fora: a hora boa e a da parada
    (em rota operada pelo app, o servico guarda a hora da copia mandada pra Vuupt)."""
    paradas = _consultar(conn, """
        SELECT codigo, service_id, completed_at, motivo_texto FROM nucleo_paradas
        WHERE situacao = 'INSUCESSO' AND completed_at IS NOT NULL ORDER BY id
    """)
    com_parada = {p["service_id"] for p in paradas}
    motivos = {r["vuupt_failed_reason_id"]: r["motivo_texto"] for r in _consultar(
        conn, "SELECT vuupt_failed_reason_id, motivo_texto FROM motivos_ocorrencia")}
    lista = [{"codigo": s["codigo"], "em": s["concluido_em"], "motivo": motivos.get(s["failed_reason_id"])}
             for s in _consultar(conn, """
                 SELECT vuupt_service_id, codigo, concluido_em, failed_reason_id FROM nucleo_servicos
                 WHERE status = 'INSUCESSO' AND concluido_em IS NOT NULL AND excluido_em IS NULL
             """) if s["vuupt_service_id"] not in com_parada]
    lista += [{"codigo": p["codigo"], "em": p["completed_at"], "motivo": p["motivo_texto"]} for p in paradas]
    return sorted(lista, key=lambda i: i["em"])   # estavel: no empate fica a parada, que entrou depois


def _carregar(conn: sqlite3.Connection, hoje: date) -> dict:
    """Uma consulta por tabela, tudo em dict antes do laco."""
    pedidos = _consultar(conn, """
        SELECT codigo, remetente_nome, remetente_codigo, destinatario_nome, destinatario_codigo, endereco,
               agendamento_inicio, criado_em_provedor, criado_em
        FROM nucleo_pedidos
    """)
    # Parada INSUCESSO ou CANCELADA (tirada da rota) nao conta: a tentativa acabou, o pedido precisa de
    # rota nova. Rota de dia passado tambem nao, e data_rota NULL vale como hoje: mesmo criterio de
    # nucleo/em_rota.rota_segura_o_pedido (o pedido voltou ao pool).
    # A ultima linha de cada codigo (maior data_rota) e a que vale.
    rotas = {vigia_banco.normalizar(r["codigo"]): r for r in _consultar(conn, """
        SELECT p.codigo, r.id, COALESCE(r.data_rota, :hoje) AS data_rota, r.agent_id, r.motorista_nome, r.iniciada_em
        FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id
        WHERE r.status != 'CANCELADA' AND p.situacao NOT IN ('INSUCESSO', 'CANCELADA') AND p.codigo IS NOT NULL
          AND COALESCE(r.data_rota, :hoje) >= :hoje
        ORDER BY 3, r.id
    """, {"hoje": hoje.isoformat()})}
    agendamentos = _consultar(conn, """
        SELECT pedido, status, data_agendada, horario_inicio_agendado FROM agendamentos_pedido
        WHERE status IN ('PENDENTE', 'RESPONDIDO') ORDER BY respondido_em, id
    """)
    primeiras: dict[str, str] = {}
    for r in _consultar(conn, """
        SELECT codigo, data FROM agendamentos_origem
        WHERE origem IN ('AUTOMATICO', 'DIA_FIXO') AND codigo != '' ORDER BY gravado_em, data
    """):
        primeiras.setdefault(r["codigo"], r["data"])
    dedicados = _consultar(conn, "SELECT codigo_pedido, service_id FROM pedidos_dedicados WHERE removido_em IS NULL")
    # SELECT *: banco anterior a 26/11 nao tem a coluna codigo
    area = [dict(r) for r in _consultar(conn, "SELECT * FROM pedidos_area_notificada")]
    # tipo veio por ALTER TABLE (chamado de motorista); sem a coluna, todo chamado e de cliente
    so_cliente = "AND tipo = 'CLIENTE'" if "tipo" in _colunas(conn, "portal_chamados") else ""
    return {
        "abertos": {r["codigo"]: r for r in _consultar(conn, "SELECT * FROM vigia_stokki_abertos")},
        "vigia": {r["codigo"]: r for r in _consultar(conn, "SELECT * FROM vigia_pedidos")},
        "pedidos": {vigia_banco.normalizar(r["codigo"]): r for r in pedidos},
        "pedidos_da_base": _agrupar_por_base(pedidos, "codigo"),
        "rotas": rotas,
        "insucessos": _agrupar_por_base(_insucessos(conn), "codigo"),
        "respondidos": _agrupar_por_base(
            [r for r in agendamentos if r["status"] == "RESPONDIDO" and _d(r["data_agendada"])], "pedido"),
        "pendentes": {vigia_banco.normalizar(r["pedido"]) for r in agendamentos if r["status"] == "PENDENTE"},
        "tem_origens": bool(_colunas(conn, "agendamentos_origem")),
        "primeiras": primeiras,
        "dedicados": {vigia_banco.normalizar(r["codigo_pedido"]) for r in dedicados if r["codigo_pedido"]},
        "dedicados_id": {r["service_id"] for r in dedicados if r["service_id"]},
        "area": {vigia_banco.normalizar(r["codigo"]) for r in area if r.get("codigo")},
        "area_id": {r["service_id"] for r in area},
        "pausas": _agrupar_por_base(_consultar(
            conn, "SELECT codigo, retomado_em FROM pedidos_pausados_cliente ORDER BY retomado_em"), "codigo"),
        "alteracoes": {r["codigo_base"]: r for r in _consultar(
            conn, "SELECT id, codigo_base, criado_em FROM alteracoes_entrega_portal "
                  "WHERE status = 'APLICADA' AND endereco_json IS NOT NULL ORDER BY id")},
        "chamados": _agrupar_por_base(_consultar(
            conn, f"SELECT pedido_ref, cnpj_embarcador FROM portal_chamados "
                  f"WHERE status != 'RESOLVIDO' {so_cliente} ORDER BY id"), "pedido_ref"),
    }


def _parte_da_base(codigo: str, base: str) -> str:
    """Codigo combinado ('PS-2-R1, PS-3') -> a parte que e deste pedido-base ('PS-2-R1')."""
    return next(p.strip() for p in codigo.split(",") if codigos_base(p) == [base])


def _tentativa(codigo: str, base: str) -> int:
    m = _TENTATIVA.search(_parte_da_base(codigo, base))
    return int(m.group(1)) if m else 0


def _montar(conn, base: str, fatos: list[dict], dados: dict, ajustes_cliente: dict, catalogo) -> dict | None:
    ativo = max(fatos, key=lambda f: (f.get("_criado") or datetime.min, _tentativa(f["codigo"], base)))
    codigo, sid = ativo["codigo"], ativo["service_id"]
    codigos = list(dict.fromkeys(f["codigo"] for f in fatos))
    linha = dados["pedidos"].get(codigo)
    aberto = dados["abertos"].get(base)
    vigia = dados["vigia"].get(codigo)

    def campo(nome):
        return (linha[nome] if linha else None) or ""

    endereco, destinatario_doc = campo("endereco"), campo("destinatario_codigo")

    # Empate de horario fica com o nucleo (primeiro da lista).
    entradas = [(_dt(r["criado_em_provedor"]) or _dt(r["criado_em"]), "NUCLEO")
                for r in dados["pedidos_da_base"].get(base, [])]
    if aberto:
        entradas.append((_dt(aberto["primeira_vez_em"]), "RETRATO_STOKKI"))
    entradas = [e for e in entradas if e[0]]
    if not entradas:   # saiu do retrato da Stokki entre as leituras desta rodada
        logger.warning(f"{base}: sem registro de entrada, fora desta rodada")
        return None
    entrada_em, entrada_fonte = min(entradas, key=lambda e: e[0])

    agendado = _d(campo("agendamento_inicio"))
    dedicado = base in dados["dedicados"] or sid in dados["dedicados_id"]
    data_cliente, hora_marcada = None, False
    if base in dados["respondidos"]:
        resposta = dados["respondidos"][base][-1]
        data_cliente = _d(resposta["data_agendada"])
        hora_marcada = bool((resposta["horario_inicio_agendado"] or "").strip())
    elif agendado and (dedicado or not dados["tem_origens"]
                       or not data_nao_e_do_cliente(conn, {"id": sid, "code": codigo}, agendado)):
        data_cliente = agendado

    vigia_estado = vigia["estado"] if vigia else None
    acao = ativo.get("acao_pipeline") or ""
    sem_data_motivo = None
    if vigia_estado == vigia_regras.AGUARDANDO_RETIRADA:
        sem_data_motivo = RETIRADA
    elif linha is None:
        sem_data_motivo = (AGUARDANDO_TRANSPORTADORA if "redespacho" in acao or "transportadora" in acao
                           else SEM_CADASTRO_NUCLEO)
    elif sid in dados["area_id"] or codigo in dados["area"]:
        sem_data_motivo = AREA_NAO_ATENDIDA
    elif dedicado and not agendado:
        sem_data_motivo = DEDICADO_SEM_DATA
    elif codigo in dados["pendentes"] or _parte_da_base(codigo, base) in dados["pendentes"]:
        sem_data_motivo = AGUARDANDO_DATA_CLIENTE   # so pelo codigo ativo: a -R1 nao herda o pedido do original

    rota = max((dados["rotas"][c] for c in codigos if c in dados["rotas"]),
               key=lambda r: (r["data_rota"], r["id"]), default=None)
    planejadas = [d for d in (ativo.get("rascunho_data"), _d(rota["data_rota"]) if rota else None) if d]
    insucesso = dados["insucessos"].get(base, [None])[-1]

    pausas = dados["pausas"].get(base, [])
    pausado = any(p["retomado_em"] is None for p in pausas)
    alteracao = dados["alteracoes"].get(base)
    # pedido_ref e texto livre: so vale chamado aberto pelo proprio embarcador do pedido
    embarcador = chave_documento(campo("remetente_codigo"))
    chamados = [c["cnpj_embarcador"] for c in dados["chamados"].get(base, [])
                if embarcador and chave_documento(c["cnpj_embarcador"]) == embarcador]
    status_stokki = aberto["status_stokki"] if aberto else None

    return {
        "codigo_base": base, "codigo_ativo": codigo, "codigos": codigos, "tentativa": _tentativa(codigo, base),
        "service_id": sid, "status_nucleo": ativo["status_nucleo"],
        "embarcador_nome": campo("remetente_nome") if linha else (aberto["embarcador"] or "" if aberto else ""),
        "embarcador_doc": campo("remetente_codigo"),
        "destinatario_nome": campo("destinatario_nome"), "destinatario_doc": destinatario_doc,
        "endereco": endereco,
        "entrada_em": entrada_em, "entrada_fonte": entrada_fonte,
        "data_cliente": data_cliente, "hora_marcada_cliente": hora_marcada,
        "primeira_gravada": _d(dados["primeiras"].get(base)),
        "sem_data_motivo": sem_data_motivo,
        "redespacho": bool(catalogo and catalogo.resolver_por_endereco(endereco) is not None),
        "dias_cliente": dias_efetivos(destinatario_doc, ajustes_cliente),
        "status_stokki": status_stokki,
        "em_espera": (status_stokki in STATUS_STOKKI_BARRA_ROTA
                      and (aberto["embarcador"] or "").strip().upper() not in EMBARCADORES_ESPERA_NAO_BARRA),
        "stokki_desconhecida": aberto is None,
        "planejado_para": min(planejadas, default=None),
        "rota_enviada": rota is not None,
        "rota_tem_motorista": bool(rota and (rota["agent_id"] or rota["motorista_nome"])),
        "rota_iniciada": bool(rota and rota["iniciada_em"]),
        "insucesso_em": _dt(insucesso["em"]) if insucesso else None,
        "insucesso_motivo": insucesso["motivo"] if insucesso else None,
        "vigia_estado": vigia_estado, "vigia_vencido": bool(vigia and vigia["vencido"]),
        "vigia_motivo": vigia["motivo"] if vigia else None,
        "pausado": pausado,
        "retomado_em": _dt(pausas[-1]["retomado_em"]) if pausas and not pausado else None,
        "alteracao_endereco_id": alteracao["id"] if alteracao else None,
        "alteracao_endereco_em": _dt(alteracao["criado_em"]) if alteracao else None,
        "chamado_cnpj": chamados[-1] if chamados else None,
    }

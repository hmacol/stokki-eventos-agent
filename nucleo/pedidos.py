# -*- coding: utf-8 -*-
"""
nucleo/pedidos.py

Espelho local dos pedidos (nucleo_pedidos) -- Fase A. Duas fontes:

  1. pipeline.py (dual-write): logo depois de criar_ou_atualizar_servico
     na VUUPT, registrar_importacao(payload, resposta, acao) grava o mesmo
     pedido aqui. Best-effort -- o pipeline chama dentro de try/except.
  2. nucleo/sincronizar_vuupt.py: serviços que aparecem dentro das rotas
     sincronizadas (status/completed_at) atualizam o espelho também.

Chave: `codigo` (PS-XXXXX), o mesmo elo Stokki <-> VUUPT usado em todo o
projeto. Sempre upsert; nunca apaga.
"""
import copy
import json
import logging
import re
import sqlite3

from nucleo import banco, normalizacao

logger = logging.getLogger(__name__)


def _servico_da_resposta(resposta) -> dict:
    """POST/PUT /services devolve {"service": {...}} ou o objeto direto
    (mesmo tratamento de vuupt_client.criar_ou_atualizar_servico)."""
    if not isinstance(resposta, dict):
        return {}
    servico = resposta.get("service", resposta)
    return servico if isinstance(servico, dict) else {}


servico_da_resposta = _servico_da_resposta  # publico: pipeline.processar_pedido usa (fila do freshhub, 1.2)


def _campos_do_payload(payload: dict) -> dict:
    customer = payload.get("customer") or {}
    sender = payload.get("sender") or {}
    return {
        "titulo": payload.get("title"),
        "tipo": payload.get("type") or "delivery",
        "destinatario_nome": customer.get("name"),
        "destinatario_codigo": customer.get("code"),
        "destinatario_telefone": customer.get("phone_number") or payload.get("phone_number"),
        "endereco": payload.get("address") or customer.get("address"),
        "latitude": payload.get("latitude", customer.get("latitude")),
        "longitude": payload.get("longitude", customer.get("longitude")),
        "horario_inicio": customer.get("operating_hour_start"),
        "horario_fim": customer.get("operating_hour_end"),
        "remetente_nome": sender.get("name"),
        "remetente_codigo": sender.get("code"),
        "sender_id": payload.get("sender_id"),
        "caixas": payload.get("dimension_3"),
        # O pipeline monta o agendamento em hora de Brasília (com offset
        # -03:00, ver vuupt_client._converter_data_para_iso); no núcleo
        # tudo é hora local sem fuso.
        "agendamento_inicio": normalizacao.para_local(payload.get("scheduled_start")),
        "agendamento_fim": normalizacao.para_local(payload.get("scheduled_end")),
    }


def upsert_pedido(conn: sqlite3.Connection, codigo: str, campos: dict, origem: str,
                  dados_json: dict | None = None, status: str | None = None,
                  vuupt_service_id: int | None = None):
    """Upsert pelo código NORMALIZADO (sem '#', maiúsculo). Campos None não
    sobrescrevem valor já gravado -- uma fonte parcial (ex.: serviço dentro
    da rota, sem telefone) nunca apaga o que o pipeline gravou.

    Corrigido em 15/09 (Etapa 2 do DOC_EXECUCAO_CLAUDE_SAIDA_VUUPT.md),
    depois de achar 15 pedidos entregues marcados ABERTO em produção:

    - `status=None` significa "não sei, mantenha o que está lá", e é o que
      o sync manda em rota cancelada e o pipeline manda em pedido que ele
      só reimportou. O `excluded.status` recebia 'ABERTO' e o COALESCE
      nunca via NULL, então TODA rodada do pipeline (18h e 22h) devolvia
      pra ABERTO pedido que já estava entregue ou em rota. Agora o valor
      cru vai separado no UPDATE e o DEFAULT só vale no INSERT.
    - `origem` é quem CRIOU a linha; o último a tocar não reescreve mais.
    - `dados_json` é mesclado (json_patch), não substituído: o payload do
      pipeline convivia com o serviço da VUUPT e um apagava o outro.
    """
    codigo = normalizacao.normalizar_codigo(codigo)
    if not codigo:
        return
    # `tipo` e `status` andam juntos: têm DEFAULT no INSERT e, no UPDATE,
    # None quer dizer "mantenha" (por isso vão como parâmetro cru, fora do
    # excluded.*, que já viria com o DEFAULT aplicado).
    colunas = [
        "titulo", "destinatario_nome", "destinatario_codigo", "destinatario_telefone",
        "endereco", "latitude", "longitude", "horario_inicio", "horario_fim",
        "remetente_nome", "remetente_codigo", "sender_id", "caixas",
        "agendamento_inicio", "agendamento_fim",
        # 16/09: o que o espelho de SERVIÇOS (fora de rota) traz --
        # quem não souber o valor manda None e o que está gravado fica.
        "status_provedor", "status_done_provedor", "customer_id", "vuupt_route_id", "driver_id",
        "nota", "complemento", "fluxo", "criado_em_provedor", "atualizado_em_provedor",
        "excluido_em", "reentrega_de_service_id", "reentrega_de_codigo", "zona", "zona_id",
        "qtd_checklists", "qtd_anexos",
    ]
    valores = [campos.get(c) for c in colunas]
    tipo = campos.get("tipo")
    json_txt = json.dumps(dados_json, ensure_ascii=False, default=str) if dados_json is not None else None

    set_coalesce = ", ".join(f"{c} = COALESCE(excluded.{c}, nucleo_pedidos.{c})" for c in colunas)
    if origem == banco.ORIGEM_VUUPT_SYNC:
        # caixas e nossa (volumes da Stokki x fator; Hugo, 14/12): o espelho da Vuupt so preenche linha vazia
        set_coalesce = set_coalesce.replace("caixas = COALESCE(excluded.caixas, nucleo_pedidos.caixas)",
                                            "caixas = COALESCE(nucleo_pedidos.caixas, excluded.caixas)")
    # id_pool so no INSERT (pedido novo); contador nunca reutiliza id
    # (pedido existente com id_pool NULL, ex. linha anterior ao backfill, tambem ganha um)
    id_pool = None
    existente = conn.execute("SELECT id_pool, vuupt_service_id FROM nucleo_pedidos WHERE codigo = ?", (codigo,)).fetchone()
    # pedido que GANHA servico (id NULL -> real): rascunhos trocam o id sintetico pelo real
    ganha_servico = existente is not None and existente[1] is None and vuupt_service_id is not None
    if existente is None or existente[0] is None:
        id_pool = _proximo_id_pool(conn)
        if existente is not None and id_pool is not None:
            conn.execute("UPDATE nucleo_pedidos SET id_pool = ? WHERE codigo = ?", (id_pool, codigo))
        if existente is not None:
            id_pool = None
    conn.execute(f"""
        INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, {", ".join(colunas)}, tipo, status,
                                    origem, dados_json, atualizado_em, id_pool)
        VALUES (?, ?, {", ".join("?" for _ in colunas)}, COALESCE(?, 'delivery'), COALESCE(?, ?), ?, ?, ?, ?)
        ON CONFLICT(codigo) DO UPDATE SET
            vuupt_service_id = COALESCE(excluded.vuupt_service_id, nucleo_pedidos.vuupt_service_id),
            nasceu_sem_servico = CASE WHEN excluded.vuupt_service_id IS NOT NULL THEN NULL
                                      ELSE nucleo_pedidos.nasceu_sem_servico END,
            {set_coalesce},
            tipo = COALESCE(?, nucleo_pedidos.tipo),
            status = COALESCE(?, nucleo_pedidos.status),
            origem = COALESCE(nucleo_pedidos.origem, excluded.origem),
            dados_json = CASE
                WHEN excluded.dados_json IS NULL THEN nucleo_pedidos.dados_json
                WHEN json_valid(nucleo_pedidos.dados_json) AND json_valid(excluded.dados_json)
                    THEN json_patch(nucleo_pedidos.dados_json, excluded.dados_json)
                ELSE excluded.dados_json END,
            atualizado_em = excluded.atualizado_em
    """, (codigo, vuupt_service_id, *valores, tipo, status, banco.PEDIDO_ABERTO, origem, json_txt,
          banco.agora(), id_pool, tipo, status))
    if ganha_servico:
        from nucleo.adocao_servico import adotar_servico
        adotar_servico(conn, codigo, vuupt_service_id)


ACAO_SEM_SERVICO = "nucleo_sem_servico"   # = pipeline.ACAO_NUCLEO_SEM_SERVICO (fonte stokki)


def nasceu_sem_servico(pedido) -> bool:
    """Linha que nasceu pelo caminho sem servico do pipeline e nunca teve servico (coluna
    nasceu_sem_servico). Linha ABERTA sem id por outro motivo (servico renomeado/apagado na Vuupt,
    pulado do pipeline antigo, agrupado) nao e pedido sem servico."""
    try:
        return bool(pedido["nasceu_sem_servico"])
    except (IndexError, KeyError):
        return False


def _proximo_id_pool(conn: sqlite3.Connection) -> int | None:
    """Proximo id do contador; None se o contador ainda nao existe (1a migracao adiada pelo banco
    travado, banco._garantir_id_pool): a linha fica sem id_pool e a proxima conexao completa."""
    try:
        conn.execute("UPDATE nucleo_contadores SET valor = valor + 1 WHERE nome = 'id_pool'")
        row = conn.execute("SELECT valor FROM nucleo_contadores WHERE nome = 'id_pool'").fetchone()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        return None
    return row[0] if row else None


def id_sintetico(pedido) -> int:
    """Id negativo do pedido no pool (-id_pool); nunca colide com id da Vuupt."""
    return -int(pedido["id_pool"])


def codigo_por_id_sintetico(conn: sqlite3.Connection, id_negativo) -> str | None:
    try:
        n = int(id_negativo)
    except (TypeError, ValueError):
        return None
    if n >= 0 or -n > ID_POOL_MAXIMO:   # id gigante nao existe (e estouraria o INTEGER do SQLite)
        return None
    row = conn.execute("SELECT codigo FROM nucleo_pedidos WHERE id_pool = ?", (-n,)).fetchone()
    return row[0] if row else None


ID_POOL_MAXIMO = 2 ** 63 - 1   # maior INTEGER do SQLite

MOTIVO_SEM_SERVICO_ILEGITIMO = ("nao e pedido sem servico legitimo (sem servico na Vuupt mas nao nasceu sem servico, "
                                "ou esta agrupado num servico da Vuupt): tratar pela operacao")


def eh_sem_servico_legitimo(conn: sqlite3.Connection, codigo_ou_linha, agrupados: dict | None = None) -> bool:
    """Guarda UNICA (revisao de seguranca M1/L1) de tudo que age LOCALMENTE num pedido pelo id sintetico
    (cancelar, reagendar, editar, fechar, id na tela/portal): so vale pra linha SEM vuupt_service_id, que
    NASCEU sem servico (nasceu_sem_servico = 1, pipeline com fonte stokki) e que nao esta dentro de um
    servico agrupado vivo da Vuupt (servicos_que_agrupam). Linha orfa (servico renomeado/agrupado/apagado
    na Vuupt, pulado antigo) devolve False: segue o fluxo de sempre (operacao/Vuupt). Aceita o codigo
    (qualquer forma) ou a linha ja lida. Coluna ausente = False (falha fechado). `agrupados` deixa quem
    confere muitas linhas ler os compostos uma vez so."""
    try:
        if isinstance(codigo_ou_linha, str):
            cur = conn.cursor()
            cur.row_factory = sqlite3.Row   # nao depende do row_factory de quem chama (ha conexao crua)
            linha = cur.execute("SELECT * FROM nucleo_pedidos WHERE codigo = ?",
                                (normalizacao.normalizar_codigo(codigo_ou_linha),)).fetchone()
        else:
            linha = codigo_ou_linha
        if linha is None or linha["vuupt_service_id"] is not None or not nasceu_sem_servico(linha):
            return False
        agrupados = servicos_que_agrupam(conn) if agrupados is None else agrupados
        return linha["codigo"] not in agrupados
    except (sqlite3.Error, IndexError, KeyError, TypeError):
        return False


_COLUNAS_SERVICO = ["status_provedor", "status_done_provedor", "vuupt_route_id", "driver_id",
                    "reentrega_de_service_id", "criado_em_provedor", "concluido_em", "excluido_em",
                    "failed_reason_id"]
# Só o espelho de SERVIÇOS (GET /services, serviço inteiro) sabe que a VUUPT
# esvaziou estes campos (tirou da rota, desatribuiu, reativou).
_ESVAZIAVEIS_SERVICO = {"vuupt_route_id", "driver_id", "status_done_provedor", "excluido_em"}


def registrar_servico(conn: sqlite3.Connection, service_id, codigo: str, campos: dict,
                      status: str | None = None, completo: bool = False):
    """Upsert em nucleo_servicos (uma linha por serviço da VUUPT). Ao
    contrário de nucleo_pedidos, serviço recriado com o mesmo código NÃO
    sobrescreve o anterior: cada um tem a sua linha. None mantém o que está
    gravado (fonte parcial, ex. serviço dentro da rota); `completo=True`
    (serviço inteiro) grava também o vazio dos campos que a VUUPT esvazia."""
    codigo = normalizacao.normalizar_codigo(codigo)
    if not service_id or not codigo:
        return
    valores = [campos.get(c) for c in _COLUNAS_SERVICO]
    sets = ", ".join(
        f"{c} = excluded.{c}" if completo and c in _ESVAZIAVEIS_SERVICO
        else f"{c} = COALESCE(excluded.{c}, nucleo_servicos.{c})"
        for c in _COLUNAS_SERVICO)
    conn.execute(f"""
        INSERT INTO nucleo_servicos (vuupt_service_id, codigo, status, {", ".join(_COLUNAS_SERVICO)}, atualizado_em)
        VALUES (?, ?, COALESCE(?, ?), {", ".join("?" for _ in _COLUNAS_SERVICO)}, ?)
        ON CONFLICT(vuupt_service_id) DO UPDATE SET
            codigo = excluded.codigo,
            status = COALESCE(?, nucleo_servicos.status),
            {sets},
            atualizado_em = excluded.atualizado_em
    """, (int(service_id), codigo, status, banco.PEDIDO_ABERTO, *valores, banco.agora(), status))


def marcar_em_rota_por_service_ids(service_ids, vuupt_route_id: int, conn: sqlite3.Connection | None = None) -> int:
    """Gancho do envio do rascunho (rascunhos_rota.enviar_rascunho, Hugo
    24/09): a rota acabou de ser criada na Vuupt e o route_id já é conhecido,
    então o pedido vira EM_ROTA aqui na hora, sem ir buscar o serviço. Só
    mexe em quem estava ABERTO (entregue/cancelado não volta). Devolve
    quantos mudaram."""
    ids = [int(i) for i in (service_ids or []) if i]
    if not ids:
        return 0
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        marcadores = ",".join("?" * len(ids))
        cur = conn.execute(f"""UPDATE nucleo_pedidos SET status = ?, status_provedor = 'assigned', vuupt_route_id = ?,
                                      atualizado_em = ?
                               WHERE vuupt_service_id IN ({marcadores}) AND status = ?""",
                           (banco.PEDIDO_EM_ROTA, vuupt_route_id, banco.agora(), *ids, banco.PEDIDO_ABERTO))
        conn.commit()
        return cur.rowcount
    finally:
        if fechar:
            conn.close()


def marcar_aberto_por_service_ids(service_ids, conn: sqlite3.Connection | None = None) -> int:
    """Inverso de marcar_em_rota_por_service_ids (editar rota enviada, 10/11):
    pedido tirado de rota nao iniciada (ou da rota cancelada) volta ABERTO
    na hora, sem esperar a sincronizacao de 15 min, senao o pool lido do
    nucleo nao o mostraria. So mexe em quem estava EM_ROTA. Devolve quantos
    mudaram."""
    ids = [int(i) for i in (service_ids or []) if i]
    if not ids:
        return 0
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        marcadores = ",".join("?" * len(ids))
        cur = conn.execute(f"""UPDATE nucleo_pedidos SET status = ?, status_provedor = 'not_assigned',
                                      vuupt_route_id = NULL, atualizado_em = ?
                               WHERE vuupt_service_id IN ({marcadores}) AND status = ?""",
                           (banco.PEDIDO_ABERTO, banco.agora(), *ids, banco.PEDIDO_EM_ROTA))
        conn.commit()
        return cur.rowcount
    finally:
        if fechar:
            conn.close()


def registrar_importacao(payload: dict, resposta, acao: str, conn: sqlite3.Connection | None = None):
    """
    Gancho do pipeline.py (dual-write). `acao` é o retorno de
    criar_ou_atualizar_servico ('criado' | 'atualizado' |
    'pulado_atribuido' | 'pulado_sem_alteracao'). Nos casos "pulado" a
    VUUPT não foi tocada, mas o espelho ganha o pedido mesmo assim (pode
    ser a primeira vez que ele passa por aqui) -- sem service_id.
    """
    codigo = (payload or {}).get("code") or ""
    if not codigo:
        return
    servico = _servico_da_resposta(resposta)
    service_id = servico.get("id")

    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        # "pulado": a VUUPT NÃO foi tocada, então o payload não é o estado do
        # serviço -- pode estar atrás de uma edição manual (endereço trocado
        # pelo galpão do redespacho no planejamento, PS-40473 em 01/10). Linha
        # que já existe fica como o sync da VUUPT deixou; só a primeira
        # passagem grava o payload, pra linha nascer com dados.
        existente = conn.execute("SELECT vuupt_service_id, edicao_local_json FROM nucleo_pedidos WHERE codigo = ?",
                                 (normalizacao.normalizar_codigo(codigo),)).fetchone()
        ja_existe = existente is not None
        campos = {} if (acao or "").startswith("pulado") and ja_existe else _campos_do_payload(payload)
        if ja_existe and existente[0] is None:
            # pedido sem servico editado no Planejamento: a rodada seguinte nao desfaz (None = mantem)
            for campo in campos_editados(existente[1]):
                campos.pop(campo, None)
        upsert_pedido(
            conn, codigo, campos, origem=banco.ORIGEM_PIPELINE,
            dados_json={"payload": payload, "acao": acao, "service": servico or None},
            vuupt_service_id=int(service_id) if service_id is not None else None,
        )
        if not ja_existe and acao == ACAO_SEM_SERVICO and service_id is None:
            # so a linha que NASCE aqui e marcada; a que ja existia sem id (renomeada, pulada) nunca e
            conn.execute("UPDATE nucleo_pedidos SET nasceu_sem_servico = 1 WHERE codigo = ?",
                         (normalizacao.normalizar_codigo(codigo),))
        conn.commit()
    finally:
        if fechar:
            conn.close()


def _evento_do_fechamento(status: str) -> str:
    if status not in banco.PEDIDOS_FECHADOS_PELO_NUCLEO:
        raise ValueError(f"status {status!r} nao e fechamento decidido pelo nucleo "
                         f"({', '.join(banco.PEDIDOS_FECHADOS_PELO_NUCLEO)})")
    return "PEDIDO_RETIRADA" if status == banco.PEDIDO_RETIRADA else "PEDIDO_CANCELADO"


def fechar_com_servico(codigo: str, service_id, status: str, motivo: str, origem: str,
                       conn: sqlite3.Connection | None = None, de: tuple = (banco.PEDIDO_ABERTO,)) -> bool:
    """O NUCLEO fecha (RETIRADA ou CANCELADO) pedido ABERTO que ja tem servico na Vuupt: virou retirada
    ou foi cancelado na Stokki (Hugo, 04/12, PS-45879: antes so a Vuupt era cancelada e o nucleo descobria
    depois pelo espelho, com a parada ainda no rascunho). Quem chama tira dos rascunhos e so entao cancela o
    servico na Vuupt. So fecha a linha ABERTA que aponta pra ESTE servico (em rota, entregue ou servico
    recriado ficam como estao); `de` troca os status de onde pode sair (tirar de rota enviada passa
    ABERTO e EM_ROTA). Registra o evento com o motivo. Devolve True se mudou."""
    evento = _evento_do_fechamento(status)
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        codigo = normalizacao.normalizar_codigo(codigo)
        cur = conn.execute(f"""UPDATE nucleo_pedidos SET status = ?, atualizado_em = ?
                               WHERE codigo = ? AND vuupt_service_id = ?
                                 AND status IN ({",".join("?" * len(de))})""",
                           (status, banco.agora(), codigo, int(service_id), *de))
        mudou = cur.rowcount > 0
        if mudou:
            from nucleo.rotas import registrar_evento
            registrar_evento(conn, evento, origem,
                             dados={"codigo": codigo, "motivo": motivo, "service_id": int(service_id)})
        conn.commit()
        return mudou
    finally:
        if fechar:
            conn.close()


def reabrir_retirada(codigo: str, motivo: str, origem: str, conn: sqlite3.Connection | None = None,
                     desvincular_servico: bool = False) -> bool:
    """O NUCLEO reabre (RETIRADA -> ABERTO) o pedido que voltou a ser entrega na Stokki (Hugo, 04/12).
    `desvincular_servico`: o servico antigo foi cancelado na Vuupt, entao a linha volta SEM servico (id
    sintetico no pool, como pedido que nasceu sem servico) e sem os restos do servico antigo; o servico novo
    nasce no envio (materializar aceita por causa de reaberto_de_retirada_em). Sem ele, o servico que a
    linha tem (ou a falta dele) fica como esta. Registra PEDIDO_REABERTO. Devolve True se mudou."""
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        codigo = normalizacao.normalizar_codigo(codigo)
        agora = banco.agora()
        if desvincular_servico:
            anterior = conn.execute("SELECT vuupt_service_id, id_pool FROM nucleo_pedidos WHERE codigo = ? "
                                    "AND status = ?", (codigo, banco.PEDIDO_RETIRADA)).fetchone()
            if anterior is None:
                return False
            id_pool = anterior[1] if anterior[1] is not None else _proximo_id_pool(conn)
            cur = conn.execute("""UPDATE nucleo_pedidos
                                  SET status = ?, vuupt_service_id = NULL, nasceu_sem_servico = 1, id_pool = ?,
                                      status_provedor = NULL, status_done_provedor = NULL, vuupt_route_id = NULL,
                                      driver_id = NULL, excluido_em = NULL, reaberto_de_retirada_em = ?,
                                      atualizado_em = ?
                                  WHERE codigo = ? AND status = ?""",
                               (banco.PEDIDO_ABERTO, id_pool, agora, agora, codigo, banco.PEDIDO_RETIRADA))
            servico_antigo = anterior[0]
        else:
            cur = conn.execute("""UPDATE nucleo_pedidos SET status = ?, reaberto_de_retirada_em = ?, atualizado_em = ?
                                  WHERE codigo = ? AND status = ?""",
                               (banco.PEDIDO_ABERTO, agora, agora, codigo, banco.PEDIDO_RETIRADA))
            servico_antigo = None
        mudou = cur.rowcount > 0
        if mudou:
            from nucleo.rotas import registrar_evento
            registrar_evento(conn, "PEDIDO_REABERTO", origem,
                             dados={"codigo": codigo, "motivo": motivo, "servico_cancelado": servico_antigo})
        conn.commit()
        return mudou
    finally:
        if fechar:
            conn.close()


def reaberto_de_retirada(pedido) -> bool:
    """Linha que o nucleo reabriu de RETIRADA (reabrir_retirada). Coluna ausente = False."""
    try:
        return bool(pedido["reaberto_de_retirada_em"])
    except (IndexError, KeyError):
        return False


def cancelar_sem_servico(codigo: str, motivo: str, origem: str, conn: sqlite3.Connection | None = None,
                         status: str = banco.PEDIDO_CANCELADO) -> bool:
    """Fecha LOCAL (CANCELADO; `status` RETIRADA quando virou retirada) pedido ABERTO que ainda nao tem
    servico na Vuupt (fonte stokki): cancelado na Stokki, virou retirada, ja entregue. Pedido com servico
    fecha por fechar_com_servico. Registra o evento PEDIDO_CANCELADO / PEDIDO_RETIRADA com o motivo.
    Devolve True se mudou."""
    evento = _evento_do_fechamento(status)
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        codigo = normalizacao.normalizar_codigo(codigo)
        if not eh_sem_servico_legitimo(conn, codigo):
            return False   # linha orfa (agrupada/renomeada/pulada): fecha pela operacao/Vuupt, nunca local
        cur = conn.execute("""UPDATE nucleo_pedidos SET status = ?, atualizado_em = ?
                              WHERE codigo = ? AND vuupt_service_id IS NULL AND status = ?""",
                           (status, banco.agora(), codigo, banco.PEDIDO_ABERTO))
        mudou = cur.rowcount > 0
        if mudou:
            from nucleo.rotas import registrar_evento
            registrar_evento(conn, evento, origem,
                             dados={"codigo": codigo, "motivo": motivo, "sem_servico_vuupt": True})
        conn.commit()
        return mudou
    finally:
        if fechar:
            conn.close()


def gravar_agendamento_sem_servico(id_negativo, inicio: str, fim: str | None,
                                   conn: sqlite3.Connection | None = None) -> bool:
    """Data de pedido sem servico na Vuupt (id sintetico do pool): dia fixo e data automatica que
    andou gravam aqui em vez de PUT na Vuupt. `inicio`/`fim` como o PUT mandaria (com -03:00).
    False = id nao achado; ValueError = linha que nao e pedido sem servico legitimo."""
    if int(id_negativo) >= 0:
        raise ValueError(f"id {id_negativo} nao e sintetico (pedido com servico grava na Vuupt)")
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        codigo = codigo_por_id_sintetico(conn, id_negativo)
        if codigo is None:
            return False
        if not eh_sem_servico_legitimo(conn, codigo):
            raise ValueError(f"pedido {codigo} {MOTIVO_SEM_SERVICO_ILEGITIMO}")
        cur = conn.execute("""UPDATE nucleo_pedidos SET agendamento_inicio = ?, agendamento_fim = ?, atualizado_em = ?
                              WHERE id_pool = ? AND vuupt_service_id IS NULL""",
                           (normalizacao.para_local(inicio), normalizacao.para_local(fim), banco.agora(),
                            -int(id_negativo)))
        conn.commit()
        return cur.rowcount > 0
    finally:
        if fechar:
            conn.close()


# Colunas que o Planejamento edita no pedido sem servico (a materializacao manda pra Vuupt)
CAMPOS_EDICAO_LOCAL = ("endereco", "latitude", "longitude", "agendamento_inicio", "agendamento_fim")


def _marcas_edicao(edicao_local_json) -> dict:
    try:
        marcas = json.loads(edicao_local_json or "{}")
    except (TypeError, ValueError):
        return {}
    return marcas if isinstance(marcas, dict) else {}


def campos_editados(edicao_local_json) -> set[str]:
    """Campos marcados como editados no Planejamento (pedido sem servico)."""
    return set(_marcas_edicao(edicao_local_json))


def editar_sem_servico(id_negativo, campos: dict, conn: sqlite3.Connection | None = None) -> str:
    """Edicao do Planejamento em pedido sem servico na Vuupt (id sintetico): grava as colunas do
    nucleo (hora local, sem fuso) e marca cada campo em `edicao_local_json` ({campo: quando}), pro
    pipeline nao regravar na rodada seguinte (registrar_importacao). Devolve o codigo. ValueError com
    o motivo se o id nao e sintetico, o pedido nao existe, ja ganhou servico ou nao esta ABERTO."""
    if int(id_negativo) >= 0:
        raise ValueError(f"id {id_negativo} nao e sintetico (pedido com servico grava na Vuupt)")
    desconhecidos = set(campos) - set(CAMPOS_EDICAO_LOCAL)
    if desconhecidos:
        raise ValueError(f"campo(s) nao editavel(is) no pedido sem servico: {', '.join(sorted(desconhecidos))}")
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        row = conn.execute("SELECT codigo, status, vuupt_service_id, edicao_local_json FROM nucleo_pedidos "
                           "WHERE id_pool = ?", (-int(id_negativo),)).fetchone()
        if row is None:
            raise ValueError(f"pedido {id_negativo} nao encontrado no nucleo: recarregue a tela")
        codigo, status, service_id, marcas_json = row[0], row[1], row[2], row[3]
        if service_id is not None:
            raise ValueError(f"pedido {codigo} ja tem o servico {service_id} na Vuupt: recarregue a tela e tente de novo")
        if status != banco.PEDIDO_ABERTO:
            raise ValueError(f"pedido {codigo} esta {status} no nucleo: nao da pra alterar")
        if not eh_sem_servico_legitimo(conn, codigo):
            raise ValueError(f"pedido {codigo} {MOTIVO_SEM_SERVICO_ILEGITIMO}")
        marcas = _marcas_edicao(marcas_json)
        agora = banco.agora()
        marcas.update({c: agora for c in campos})
        sets = ", ".join(f"{c} = ?" for c in campos)
        conn.execute(f"UPDATE nucleo_pedidos SET {sets}, edicao_local_json = ?, atualizado_em = ? WHERE codigo = ?",
                     (*campos.values(), json.dumps(marcas), agora, codigo))
        conn.commit()
        return codigo
    finally:
        if fechar:
            conn.close()


def servicos_que_agrupam(conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """{codigo: (service_id, codigo composto)} dos pedidos que estao dentro de um servico da Vuupt que
    agrupa varios ("PS-10, PS-20", como normalizar_codigo grava). Quando o servico passa a agrupar outro
    pedido, o sync tira o vuupt_service_id da linha antiga (PS-10), que fica ABERTA sem servico: no pool
    direto da Stokki ela pareceria pedido sem servico e o envio criaria um SEGUNDO servico. Servico
    composto cancelado/excluido nao segura ninguem."""
    mapa: dict[str, tuple[int, str]] = {}
    for codigo, sid in conn.execute("""SELECT codigo, vuupt_service_id FROM nucleo_pedidos
                                       WHERE vuupt_service_id IS NOT NULL AND instr(codigo, ',') > 0
                                         AND status != ? AND excluido_em IS NULL""", (banco.PEDIDO_CANCELADO,)):
        for parte in codigo.split(","):
            if parte.strip():
                mapa.setdefault(parte.strip(), (int(sid), codigo))
    return mapa


def buscar_pedido(codigo: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Aceita o código em qualquer forma ('#PS-1', 'ps-1'): a chave é a
    normalizada."""
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        row = conn.execute("SELECT * FROM nucleo_pedidos WHERE codigo = ?",
                           (normalizacao.normalizar_codigo(codigo),)).fetchone()
        return dict(row) if row else None
    finally:
        if fechar:
            conn.close()


_RE_SUFIXO_REENTREGA = re.compile(r"-R\d.*$")
# colunas do pedido original que a reentrega herda (o que o Planejamento/portal editou vale mais que o payload)
_COLUNAS_HERDADAS = ("endereco", "latitude", "longitude", "destinatario_nome", "destinatario_codigo",
                     "destinatario_telefone", "horario_inicio", "horario_fim", "remetente_nome", "remetente_codigo",
                     "sender_id", "caixas", "customer_id", "nota", "complemento", "zona", "zona_id", "fluxo")


def criar_reentrega_sem_servico(conn: sqlite3.Connection, service_id: int, existe_fora=lambda code: False) -> str | None:
    """Reenvio da tela Pedidos no pool direto da Stokki: grava o PS-N-R<k> como pedido ABERTO SEM servico (entra
    no pool; o servico na Vuupt nasce na materializacao, ao enviar a rota). Copia o payload do pipeline do pedido
    original (o customer com codigo, que a Vuupt resolve) e as colunas dele; sem a data antiga. `existe_fora(code)`
    diz se a Vuupt ja tem aquele codigo (o sufixo nunca colide com ela nem com linha do nucleo, excluida ou nao).
    Devolve o codigo novo, ou None quando o original nao da pra copiar (nao esta no nucleo, sem payload do pipeline,
    servico com varios pedidos): quem chama segue o caminho antigo, pela Vuupt. ValueError com o motivo se ja ha
    tentativa aberta sem servico no pool. Commita."""
    orig = conn.execute("SELECT * FROM nucleo_pedidos WHERE vuupt_service_id = ?", (service_id,)).fetchone()
    if orig is None or "," in orig["codigo"]:
        return None
    try:
        base_payload = (json.loads(orig["dados_json"] or "{}") or {}).get("payload")
    except (TypeError, ValueError):
        base_payload = None
    if not isinstance(base_payload, dict) or not base_payload.get("code"):
        return None
    base = _RE_SUFIXO_REENTREGA.sub("", orig["codigo"])
    grupo = conn.execute("SELECT codigo, status, vuupt_service_id, excluido_em FROM nucleo_pedidos "
                         "WHERE codigo = ? OR codigo LIKE ?", (base, f"{base}-R%")).fetchall()
    for g in grupo:
        if g["vuupt_service_id"] is None and g["status"] == banco.PEDIDO_ABERTO and g["excluido_em"] is None:
            raise ValueError(f"{g['codigo']} ja esta no pool (aberto, ainda sem servico na Vuupt)")
    usados = {c for (c,) in conn.execute("SELECT codigo FROM nucleo_pedidos WHERE codigo LIKE ? "
                                         "UNION SELECT codigo FROM nucleo_servicos WHERE codigo LIKE ?",
                                         (f"{base}-R%", f"{base}-R%"))}
    k = 1
    while f"{base}-R{k}" in usados or existe_fora(f"#{base}-R{k}"):
        k += 1
    novo = f"{base}-R{k}"

    payload = copy.deepcopy(base_payload)
    payload["code"] = f"#{novo}"
    payload["title"] = f"{orig['titulo'] or payload.get('title') or ''} (reentrega R{k})"
    payload["recreated_order_origin_id"] = service_id
    payload.pop("scheduled_start", None)
    payload.pop("scheduled_end", None)
    campos = _campos_do_payload(payload)
    for coluna in _COLUNAS_HERDADAS:
        if orig[coluna] is not None:
            campos[coluna] = orig[coluna]
    campos["reentrega_de_service_id"] = service_id
    campos["reentrega_de_codigo"] = orig["codigo"]
    upsert_pedido(conn, novo, campos, origem=banco.ORIGEM_PAINEL,
                  dados_json={"payload": payload, "acao": ACAO_SEM_SERVICO, "service": None})
    conn.execute("UPDATE nucleo_pedidos SET nasceu_sem_servico = 1 WHERE codigo = ?", (novo,))
    conn.commit()
    return novo
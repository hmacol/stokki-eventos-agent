# -*- coding: utf-8 -*-
"""
nucleo/pool.py

O pool do planejamento lido do NÚCLEO (Entrega 1 do spec
docs/superpowers/specs/2026-09-24-pool-pelo-nucleo-pedidos-portal-rascunho-14h-design.md,
Etapa 4 do DOC_EXECUCAO_CLAUDE_SAIDA_VUUPT.md).

Até aqui a Vuupt era dona do pool: planejamento_rotas.buscar_pool_e_agendados,
roteirizar_selecionados, criar_rotas_diarias.py e incrementar_rotas.py liam
`not_assigned` ao vivo. Aqui cada pedido ABERTO de nucleo_pedidos volta no
MESMO formato do serviço da Vuupt (GET /services com include=customer), então
_servico_para_pool, resolver_janela, regra_dia_fixo_do_servico,
extrair_volume_caixas e chegou_dentro_do_corte continuam lendo o que sempre
leram. Horários voltam como a Vuupt devolve (UTC sem fuso, ver
normalizacao.local_para_vuupt): esta entrega NÃO muda o que as telas mostram.

A fonte é escolhida por `planejamento.fonte_pool` no config.yaml
('vuupt' | 'nucleo' | 'freshhub' | 'stokki'; ausente = vuupt; valor desconhecido = vuupt + WARNING).
Voltar atrás é trocar a chave. 'stokki' = pool do núcleo incluindo pedido ainda sem serviço na Vuupt
(id negativo, ver pedidos.id_sintetico) e nunca consulta a Vuupt.
'freshhub' (plano 1.2 do sistema novo) lê GET /api/pool pelo nucleo/freshhub_client, no
MESMO formato; se a API cair, a rodada não para: cai pra Vuupt, loga
`pool.freshhub_indisponivel` e avisa por e-mail (1 por hora).

Este módulo NÃO importa vuupt_client de propósito (nucleo/test_acoplamento_vuupt):
quem precisa da Vuupt passa a instância pronta.
"""
import html
import logging
import sqlite3
import time

from nucleo import banco, em_rota, freshhub_client, pedidos
from nucleo.normalizacao import local_para_vuupt

logger = logging.getLogger("nucleo.pool")

FONTE_VUUPT = "vuupt"
FONTE_NUCLEO = "nucleo"
FONTE_FRESHHUB = "freshhub"
FONTE_STOKKI = "stokki"   # pool do nucleo + pedido ainda sem servico na Vuupt (id negativo); nunca chama a Vuupt
# e-mail da queda pra Vuupt no maximo 1x/hora por processo (a tela recarrega o pool a toda hora)
INTERVALO_ALERTA_S = 3600
# o freshhub copia o legado a :10/:40 e carrega a :25/:55 a tarde: alteracao do portal pode levar
# ~45 min pra aparecer la. Dentro dessa janela a rodada le a Vuupt (so com fonte freshhub).
JANELA_ALTERACAO_PORTAL_MIN = 60
_ULTIMO_ALERTA: dict[str, float] = {}

_SQL_BASE = """SELECT * FROM nucleo_pedidos
               WHERE status = ? AND COALESCE(fluxo, ?) = ? AND excluido_em IS NULL"""


_FONTES_VALIDAS = (FONTE_VUUPT, FONTE_NUCLEO, FONTE_FRESHHUB, FONTE_STOKKI)
_FONTES_AVISADAS: set[str] = set()


def fonte_pool(config: dict | None) -> str:
    valor = ((config or {}).get("planejamento") or {}).get("fonte_pool") or FONTE_VUUPT
    valor = str(valor).strip().lower()
    if valor not in _FONTES_VALIDAS and valor not in _FONTES_AVISADAS:
        _FONTES_AVISADAS.add(valor)   # 1 aviso por valor e por processo
        logger.warning("pool.fonte_desconhecida: planejamento.fonte_pool=%r nao existe (validas: %s); "
                       "usando vuupt", valor, ", ".join(_FONTES_VALIDAS))
    return valor


def eh_sem_servico(service_id) -> bool:
    """Id negativo = pedido do pool que ainda nao tem servico na Vuupt (id sintetico)."""
    try:
        return int(service_id) < 0
    except (TypeError, ValueError):
        return False


def pedido_para_servico(p) -> dict:
    """Linha de nucleo_pedidos -> dict no formato do serviço da Vuupt. As
    chaves com '_' na frente são nossas (a tela usa '_fonte' só pra depurar).
    Sem vuupt_service_id o id é o sintético (-id_pool) e `_sem_servico_vuupt` vem True."""
    sem_servico = p["vuupt_service_id"] is None
    item = _pedido_para_servico(p, pedidos.id_sintetico(p) if sem_servico else p["vuupt_service_id"])
    if sem_servico:
        item["_sem_servico_vuupt"] = True
    return item


def _pedido_para_servico(p, service_id) -> dict:
    return {
        "id": service_id,
        "code": f"#{p['codigo']}",
        "title": p["titulo"],
        "type": p["tipo"],
        "status": p["status_provedor"] or "not_assigned",
        "status_done": p["status_done_provedor"],
        "address": p["endereco"],
        "address_complement": p["complemento"],
        "latitude": p["latitude"],
        "longitude": p["longitude"],
        "sender_id": p["sender_id"],
        "dimension_3": p["caixas"],
        "note": p["nota"],
        "customer_id": p["customer_id"],
        "route_id": p["vuupt_route_id"],
        "driver_id": p["driver_id"],
        "scheduled_start": local_para_vuupt(p["agendamento_inicio"]),
        "scheduled_end": local_para_vuupt(p["agendamento_fim"]),
        "created_at": local_para_vuupt(p["criado_em_provedor"] or p["criado_em"]),
        "updated_at": local_para_vuupt(p["atualizado_em_provedor"] or p["atualizado_em"]),
        "deleted_at": None,
        "recreated_order_origin_id": p["reentrega_de_service_id"],
        "customer": {
            "name": p["destinatario_nome"],
            "code": p["destinatario_codigo"],
            "phone_number": p["destinatario_telefone"],
            "operating_hour_start": p["horario_inicio"],
            "operating_hour_end": p["horario_fim"],
        },
        "_fonte": FONTE_NUCLEO,
        "_origem": p["origem"],
    }


def listar_pool(conn: sqlite3.Connection | None = None, incluir_sem_servico: bool = False) -> list[dict]:
    """O que hoje é `not_assigned` na Vuupt: pedido ABERTO, de entrega, não
    excluído, e COM serviço na Vuupt (pedido "pulado" pelo pipeline fica
    fora: sem id não vira parada de rascunho -- rascunhos_parada.service_id
    é NOT NULL até a Entrega 2). Um serviço = um item: se duas linhas
    apontam pro mesmo id (serviço que absorveu outro código), fica a
    atualizada por último.
    Com `incluir_sem_servico` (fonte stokki) o pedido sem serviço entra com
    id sintético negativo (-id_pool), um item por pedido; nunca colide com id real.
    Só entra a linha que NASCEU sem serviço (pedidos.nasceu_sem_servico): linha ABERTA
    sem id por serviço renomeado/apagado na Vuupt ou "pulado" antigo fica fora (o envio
    criaria um segundo serviço), com 1 INFO por chamada.
    Pedido que NÓS sabemos estar em rota de hoje em diante (nucleo/em_rota.py) fica fora mesmo se
    o status disser ABERTO: o espelho da Vuupt pode ter gravado ABERTO num pedido de rota sem aceite."""
    sql = _SQL_BASE + ("" if incluir_sem_servico else " AND vuupt_service_id IS NOT NULL")
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        # pedido agrupado noutro servico da Vuupt perdeu o id no sync: nao e pedido sem servico
        agrupados = pedidos.servicos_que_agrupam(conn) if incluir_sem_servico else {}
        por_id: dict[int, sqlite3.Row] = {}
        sem_id_pool: list[str] = []
        legados: list[str] = []
        ids_em_rota = em_rota.service_ids_em_rota(conn)
        em_rota_fora: list[str] = []
        for p in conn.execute(sql, (banco.PEDIDO_ABERTO, banco.FLUXO_ENTREGA, banco.FLUXO_ENTREGA)):
            if p["vuupt_service_id"] is None and p["codigo"] in agrupados:
                sid, composto = agrupados[p["codigo"]]
                logger.info("pool.pedido_agrupado: %s esta no servico %s ('%s') da Vuupt; fora do pool sem servico",
                            p["codigo"], sid, composto)
                continue
            if p["vuupt_service_id"] is None and p["id_pool"] is None:
                # linha gravada por codigo antigo (antes do restart): sem id nao entra, mas nao derruba o pool
                sem_id_pool.append(p["codigo"])
                continue
            if p["vuupt_service_id"] is None and not pedidos.nasceu_sem_servico(p):
                legados.append(p["codigo"])   # ja teve servico / pulado antigo: nao e pedido novo sem servico
                continue
            chave = p["vuupt_service_id"] if p["vuupt_service_id"] is not None else pedidos.id_sintetico(p)
            if chave in ids_em_rota:
                em_rota_fora.append(p["codigo"])
                continue
            atual = por_id.get(chave)
            if atual is None or (p["atualizado_em"] or "") > (atual["atualizado_em"] or ""):
                por_id[chave] = p
        if sem_id_pool:
            logger.warning("pool.sem_id_pool: %d pedido(s) sem servico e sem id_pool fora do pool: %s "
                           "(reabrir uma conexao do nucleo faz o backfill)", len(sem_id_pool), ", ".join(sem_id_pool))
        if em_rota_fora:
            logger.info("pool.ja_em_rota: %d pedido(s) ABERTO(s) fora do pool porque ja estao em rota enviada "
                        "de hoje em diante: %s%s", len(em_rota_fora), ", ".join(em_rota_fora[:20]),
                        " ..." if len(em_rota_fora) > 20 else "")
        if legados:
            logger.info("pool.sem_servico_legado: %d pedido(s) ABERTO(s) sem servico que nao nasceram sem servico "
                        "(servico renomeado/apagado na Vuupt ou pulado antigo) fora do pool: %s%s", len(legados),
                        ", ".join(legados[:20]), " ..." if len(legados) > 20 else "")
    finally:
        if fechar:
            conn.close()
    return sorted((pedido_para_servico(p) for p in por_id.values()), key=lambda s: s["code"])


def listar_pool_not_assigned(config: dict | None, vuupt) -> list[dict]:
    """A troca de fonte, num lugar só. `vuupt` é um VuuptClient já criado
    por quem chama (só é usado com fonte 'vuupt'). A chamada à Vuupt é
    EXATAMENTE a que os consumidores faziam antes desta função existir."""
    fonte = fonte_pool(config)
    if fonte == FONTE_NUCLEO:
        return listar_pool()
    if fonte == FONTE_STOKKI:
        return listar_pool(incluir_sem_servico=True)   # sem fallback: nunca toca na Vuupt
    if fonte == FONTE_FRESHHUB:
        # Cliente alterou entrega no portal ha pouco: o freshhub pode ainda nao ter o dado
        # (copia o legado a :10/:40), entao esta rodada le a Vuupt, que ja tem a alteracao.
        if _houve_alteracao_portal_recente():
            logger.info("pool.freshhub_alteracao_portal: alteracao do cliente no portal nos ultimos "
                        "%d min; rodada le a Vuupt em vez do freshhub", JANELA_ALTERACAO_PORTAL_MIN)
        else:
            itens = _listar_pool_freshhub(config)
            if itens is not None:
                return itens
            # API nova fora: a rodada nao para (plano 1.2, Focus 5) -- segue pela Vuupt
    filtro = [{"field": "status", "operator": "eq", "value": "not_assigned"}]
    return vuupt.listar_servicos(filtro, per_page=100, include=["customer"])


def _listar_pool_freshhub(config: dict | None) -> list[dict] | None:
    """Pool pela API nova; None quando ela nao responde (ja logado e avisado)."""
    cliente = freshhub_client.de_config(config)
    try:
        if cliente is None:
            raise freshhub_client.ErroFreshhub("freshhub_api.url/token ausentes no config.yaml")
        return cliente.listar_pool()
    except Exception as e:  # noqa: BLE001 - qualquer falha da API nova cai pra Vuupt
        logger.error("pool.freshhub_indisponivel: caindo pra Vuupt nesta rodada (%s)", e)
        _alertar_freshhub_indisponivel(config, str(e))
        return None


def _houve_alteracao_portal_recente() -> bool:
    """Cliente alterou entrega/horario pelo portal na janela (APLICADA, ou FALHOU depois de tirar da rota).
    Erro ao ler -> False."""
    try:
        from regras import alteracoes_entrega  # import tardio: este modulo fica leve
        conn = alteracoes_entrega.conectar()
        try:
            return alteracoes_entrega.houve_alteracao_desde(conn, JANELA_ALTERACAO_PORTAL_MIN)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - falha ao ler a tabela nao pode parar a rodada
        logger.warning("pool.alteracao_portal_indisponivel: nao consegui ler alteracoes do portal; "
                       "segue pelo freshhub", exc_info=True)
        return False


def _alertar_freshhub_indisponivel(config: dict | None, erro: str) -> bool:
    """E-mail pro destino dos alertas de execucao (notificacao_execucao.destinatario), 1x/hora."""
    agora = time.monotonic()
    if agora - _ULTIMO_ALERTA.get("freshhub", -INTERVALO_ALERTA_S) < INTERVALO_ALERTA_S:
        return False
    _ULTIMO_ALERTA["freshhub"] = agora
    try:
        from email_utils import COR_ERRO, envelope_html, enviar_email
        cfg = config or {}
        destino = (cfg.get("notificacao_execucao") or {}).get("destinatario") or "hugo@freshlogbr.com"
        corpo = ("<h2 style='margin:0 0 12px'>Pool: API do freshhub indisponível</h2>"
                 "<p>O planejamento caiu pra Vuupt nesta rodada (planejamento.fonte_pool = freshhub). "
                 f"Erro: <code>{html.escape(erro)}</code></p>"
                 "<p>Se persistir, confira freshhub-api@prod na VPS ou volte a chave pra vuupt.</p>")
        return bool(enviar_email([destino], "Pool: API do freshhub indisponível (caiu pra Vuupt)",
                                 envelope_html(corpo, cor_acento=COR_ERRO), cfg.get("email", {})))
    except Exception:  # noqa: BLE001 - o alerta nunca derruba a rodada
        logger.exception("pool.freshhub_indisponivel: nao consegui mandar o alerta")
        return False

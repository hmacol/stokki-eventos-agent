# -*- coding: utf-8 -*-
"""
portal_cliente/cancelamento.py

Executa, no worker (enviar_stokki.ciclo), os cancelamentos que o cliente
pediu no portal (portal_envios.status = CANCELANDO) -- ver
DOC_EXECUCAO_CLAUDE_CANCELAMENTO_PORTAL.md.

Regra "pode cancelar sozinho" (decidir): lida do núcleo, sem chamar a
Vuupt. Precisa da operação se algum serviço vivo já foi ENTREGUE /
INSUCESSO ou se a rota dele já começou (nucleo_rotas EM_ROTA / started /
iniciada_em) ou é da Lalamove. Atenção: nucleo_pedidos.status = EM_ROTA
significa só "atribuído a uma rota" (status_provedor = assigned).

Três fins: CANCELADO (as duas pontas), CRIADO (ou EM_ESPERA_CLIENTE, se o pedido veio de uma espera) + solicitação PENDENTE +
aviso (precisa da operação ou falha técnica). Nunca fica tentando sozinho.
"""
import html as html_mod
import logging
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import envio_pedidos as ep  # noqa: E402
import pedidos_pausados_cliente as ppc  # noqa: E402
from email_utils import enviar_email, envelope_html  # noqa: E402

logger = logging.getLogger("portal_cancelamento")

SOZINHO = "SOZINHO"
OPERACAO = "OPERACAO"
_RE_PS = re.compile(r"PS-(\d+)")
_ROTA_COMECOU = ("EM_ROTA", "CONCLUIDA")
_PROVEDOR_ROTA_COMECOU = ("started", "finished")


def id_stokki_do_codigo(codigo) -> int | None:
    m = _RE_PS.search(str(codigo or "").upper())
    return int(m.group(1)) if m else None


def _vivos(servicos: list[dict]) -> list[dict]:
    # RETIRADA (04/12): o nucleo fecha antes de cancelar na Vuupt. So deixa de contar quando nao ha servico la
    # (pedido sem servico) -- se o cancelamento la falhou, o servico segue vivo e o portal tem de cancela-lo.
    return [s for s in servicos if not s.get("excluido_em")
            and s.get("status") != "CANCELADO" and s.get("status_provedor") != "canceled"
            and not (s.get("status") == "RETIRADA" and not s.get("vuupt_service_id"))]


def decidir(servicos: list[dict], rotas: dict[int, dict], agent_lalamove: int = 0) -> tuple[str, str]:
    """(SOZINHO | OPERACAO, motivo em texto curto)."""
    vivos = _vivos(servicos)
    if not vivos:
        return SOZINHO, "sem serviço vivo na Vuupt"
    for s in vivos:
        if s.get("status") == "ENTREGUE":
            return OPERACAO, f"pedido já entregue ({s['codigo']})"
        if s.get("status") == "INSUCESSO":
            return OPERACAO, f"insucesso em tratamento ({s['codigo']})"
        rota = rotas.get(s.get("vuupt_route_id")) if s.get("vuupt_route_id") else None
        if rota:
            if agent_lalamove and rota.get("agent_id") == agent_lalamove:
                return OPERACAO, f"rota Lalamove ({s['codigo']}): cancelar na Lalamove à mão"
            if rota.get("status") in _ROTA_COMECOU or rota.get("status_provedor") in _PROVEDOR_ROTA_COMECOU or rota.get("iniciada_em"):
                return OPERACAO, f"motorista em rota ({s['codigo']}, rota {s['vuupt_route_id']})"
    return SOZINHO, "pool, rascunho ou rota não iniciada"


def servicos_do_pedido(conn: sqlite3.Connection, codigo_base: str) -> tuple[list[dict], dict[int, dict]]:
    """Linhas de nucleo_pedidos do pedido-base e reentregas (-R1, -C1...) e
    as rotas delas. Tabelas podem não existir no banco local de teste."""
    try:
        rows = conn.execute("""
            SELECT codigo, vuupt_service_id, status, status_provedor, vuupt_route_id, excluido_em
            FROM nucleo_pedidos WHERE codigo = ? OR codigo LIKE ? OR codigo LIKE ?
        """, (codigo_base, f"{codigo_base}-R%", f"{codigo_base}-C%")).fetchall()
    except sqlite3.OperationalError:
        return [], {}
    servicos = [dict(r) for r in rows]
    ids = [s["vuupt_route_id"] for s in servicos if s.get("vuupt_route_id")]
    rotas = {}
    if ids:
        # nucleo_pedidos.vuupt_route_id e o id da rota NA VUUPT; nucleo_rotas.id
        # e a chave local (revisao 07/10: buscar por id deixava rotas vazio)
        marcas = ",".join("?" * len(ids))
        for r in conn.execute(f"SELECT vuupt_route_id, status, status_provedor, iniciada_em, agent_id "
                              f"FROM nucleo_rotas WHERE vuupt_route_id IN ({marcas})", ids):
            rotas[r["vuupt_route_id"]] = dict(r)
    return servicos, rotas


def sem_servico_local(config: dict | None) -> bool:
    """Pool direto da Stokki (planejamento.fonte_pool = stokki): pedido do pool sem servico na
    Vuupt e tratado no nucleo pelo id sintetico. Desligado = como sempre (pede a operacao)."""
    from nucleo import pool
    return pool.fonte_pool(config) == pool.FONTE_STOKKI


def com_id_sintetico(conn: sqlite3.Connection, vivos: list[dict]) -> list[dict]:
    """So com sem_servico_local: linha do nucleo sem servico na Vuupt ganha o id sintetico
    (-id_pool) em vuupt_service_id. As acoes de producao que recebem esse id
    (cancelar_servico_completo, solicitacoes_execucao.reagendar_servico_vuupt e
    _tirar_da_rota_real) gravam no nucleo e nunca chamam a Vuupt com ele. So linha que e pedido
    sem servico LEGITIMO (pedidos.eh_sem_servico_legitimo: nasceu sem servico, fora de servico
    agrupado); linha orfa (servico agrupado/renomeado/apagado na Vuupt) ou sem id_pool fica como
    esta e cai na recusa "sem id da Vuupt" de sempre (operacao)."""
    from nucleo import pedidos as nucleo_pedidos
    agrupados = None
    for s in vivos:
        if s.get("vuupt_service_id") or not s.get("codigo"):
            continue
        row = conn.execute("SELECT codigo, id_pool FROM nucleo_pedidos WHERE codigo = ? AND vuupt_service_id IS NULL",
                           (s["codigo"],)).fetchone()
        if not row or not row[1]:
            continue
        if agrupados is None:
            agrupados = nucleo_pedidos.servicos_que_agrupam(conn)
        if nucleo_pedidos.eh_sem_servico_legitimo(conn, row[0], agrupados):
            s["vuupt_service_id"] = -int(row[1])
    return vivos


def status_ao_devolver(conn, envio_id) -> str:
    """Pedido que veio de um Em espera (pausa aberta) volta pra EM_ESPERA_CLIENTE;
    senao ele ficaria fora da rota pra sempre e sem o Retomar no portal."""
    return ep.STATUS_EM_ESPERA_CLIENTE if ppc.tem_pausa_aberta(conn, envio_id) else ep.STATUS_CRIADO


def _voltar_pra_operacao(conn, envio: dict, agora: str) -> None:
    conn.execute("UPDATE portal_envios SET status = ?, atualizado_em = ? WHERE id = ?",
                 (status_ao_devolver(conn, envio["id"]), agora, envio["id"]))
    conn.commit()


def _concluir(conn, envio: dict, agora: str, quando: datetime) -> None:
    sol = ep.buscar_solicitacao_cancelamento(conn, envio["id"])
    conn.execute("UPDATE portal_envios SET status = ?, atualizado_em = ? WHERE id = ?", (ep.STATUS_CANCELADO, agora, envio["id"]))
    if sol:
        conn.execute("UPDATE portal_solicitacoes SET status = 'CONCLUIDA', resposta = ?, concluido_em = ? WHERE id = ?",
                     (f"cancelado automaticamente em {quando.strftime('%d/%m %H:%M')}", agora, sol["id"]))
    ep._remover_dedicado(conn, envio["id"], "cancelamento-automatico")
    try:
        ppc.fechar_por_envio(conn, envio["id"], "cancelado", agora, commit=False)
    except Exception as e:  # noqa: BLE001 -- pedido já cancelado na Vuupt/Stokki não pode voltar por causa da pausa
        logger.warning(f"nao fechou a pausa do envio {envio['id']} ao cancelar: {e}")
    conn.commit()


_SERVICO_EM_ANDAMENTO = ("on_route", "arrived", "done")
FALHA_TECNICA = "falha técnica no cancelamento automático"


def _processar_um(conn, envio: dict, agent_lalamove: int, cancelar_vuupt, cancelar_stokki, avisar, buscar_vuupt,
                  agora_txt: str, quando: datetime, config: dict | None = None) -> str:
    """Um envio CANCELANDO -> "cancelados" | "operacao" | "falhas"."""
    sol = ep.buscar_solicitacao_cancelamento(conn, envio["id"]) or {}
    motivo_cliente = sol.get("detalhes") or ""
    rotulo = ep.rotulo_envio(envio)
    id_stokki = id_stokki_do_codigo(envio.get("codigo_pedido"))
    if not id_stokki:
        _voltar_pra_operacao(conn, envio, agora_txt)
        avisar(envio, "código do pedido ainda não identificado", "")
        return "operacao"
    codigo = f"PS-{id_stokki}"

    servicos, rotas = servicos_do_pedido(conn, codigo)
    if not servicos and buscar_vuupt:
        # Núcleo pode estar até 15 min atrás da Vuupt (timer :05/:20/:35/:50):
        # sem linha, pergunta à Vuupt antes de concluir que não há serviço.
        s = buscar_vuupt(codigo)
        if s and s.get("status") != "canceled":
            if s.get("status") in _SERVICO_EM_ANDAMENTO:
                _voltar_pra_operacao(conn, envio, agora_txt)
                avisar(envio, f"serviço {s.get('id')} está '{s.get('status')}' na Vuupt (núcleo ainda sem a linha)", "")
                return "operacao"
            servicos = [{"codigo": codigo, "vuupt_service_id": s.get("id"), "status": "ABERTO",
                         "status_provedor": s.get("status"), "vuupt_route_id": None, "excluido_em": None}]

    vivos = _vivos(servicos)
    if sem_servico_local(config):
        com_id_sintetico(conn, vivos)   # cancelar_vuupt de producao cancela o id sintetico no nucleo
    if any(not s.get("vuupt_service_id") for s in vivos):
        _voltar_pra_operacao(conn, envio, agora_txt)
        avisar(envio, f"serviço do {codigo} sem id da Vuupt no núcleo", "")
        return "operacao"

    decisao, motivo = decidir(servicos, rotas, agent_lalamove)
    if decisao == OPERACAO:
        logger.info(f"{rotulo} {codigo}: precisa da operação ({motivo}).")
        _voltar_pra_operacao(conn, envio, agora_txt)
        avisar(envio, motivo, "")
        return "operacao"

    erro = ""
    for s in vivos:
        res = cancelar_vuupt(s["vuupt_service_id"])
        if not res.get("ok"):
            erro = f"Vuupt ({s['codigo']}): {res.get('erro')}"
            break
    if not erro:
        res = cancelar_stokki(id_stokki, motivo_cliente)
        if not res.get("ok"):
            erro = f"Stokki: {res.get('erro')}"
        else:
            try:
                from stokki import devolucao_estoque
                devolucao_estoque.registrar(id_stokki, "portal", config or {}, ja_estava=bool(res.get("ja_estava")))
            except Exception as e:  # noqa: BLE001 -- a fila de devolucao nunca trava o cancelamento
                logger.warning(f"{rotulo} {codigo}: nao registrou na fila de devolucao de estoque: {e}")
    if erro:
        logger.warning(f"{rotulo} {codigo}: cancelamento falhou -- {erro}")
        _voltar_pra_operacao(conn, envio, agora_txt)
        avisar(envio, FALHA_TECNICA, erro)
        return "falhas"

    _concluir(conn, envio, agora_txt, quando)
    logger.info(f"{rotulo} {codigo}: cancelado na Vuupt e na Stokki.")
    return "cancelados"


def processar_cancelamentos(conn: sqlite3.Connection, config: dict, cancelar_vuupt, cancelar_stokki, avisar,
                            agora: datetime | None = None, buscar_vuupt=None) -> dict:
    """`cancelar_vuupt(service_id)` e `cancelar_stokki(id_stokki, motivo)`
    devolvem {"ok", "erro"}; `avisar(envio, motivo, erro)` manda e-mail +
    WhatsApp; `buscar_vuupt(codigo)` devolve o serviço da Vuupt ou None.
    Injetados pra teste; o worker passa os reais. Exceção num envio vira
    falha técnica dele (aviso) e a fila segue -- nunca trava em silêncio."""
    quando = agora or datetime.now()
    agora_txt = quando.strftime("%Y-%m-%d %H:%M:%S")
    agent_lalamove = int((config.get("lalamove") or {}).get("agent_id_vuupt") or 0)
    total = {"cancelados": 0, "operacao": 0, "falhas": 0}
    rows = conn.execute("SELECT * FROM portal_envios WHERE status = ? ORDER BY id", (ep.STATUS_CANCELANDO,)).fetchall()
    for r in rows:
        envio = dict(r)
        try:
            fim = _processar_um(conn, envio, agent_lalamove, cancelar_vuupt, cancelar_stokki, avisar, buscar_vuupt,
                                agora_txt, quando, config)
        except Exception as e:  # noqa: BLE001 -- rede, Stokki, SQLite: o envio volta pra operação, a fila continua
            logger.error(f"{ep.rotulo_envio(envio)}: exceção no cancelamento: {e}", exc_info=True)
            _voltar_pra_operacao(conn, envio, agora_txt)
            try:
                avisar(envio, FALHA_TECNICA, f"{type(e).__name__}: {e}")
            except Exception as e2:  # noqa: BLE001
                logger.warning(f"aviso do cancelamento {envio['id']} falhou: {e2}")
            fim = "falhas"
        total[fim] += 1
    return total


def avisar_operacao(config: dict, envio: dict, motivo: str, erro: str, acao: str = "cancelamento") -> None:
    """E-mail ao atendimento + WhatsApp no grupo do atendimento. Best-effort:
    o envio já voltou pra operação (CRIADO, ou EM_ESPERA_CLIENTE se veio de uma
    espera) com a solicitação PENDENTE; o aviso não pode derrubar o ciclo."""
    rotulo = ep.rotulo_envio(envio)
    ps = envio.get("codigo_pedido") or "(código ainda não identificado)"
    if acao == "retomada":
        return _avisar_retomada(config, envio, motivo, erro, rotulo, ps)
    # nome do destinatário vem do XML do cliente e o erro vem da Stokki:
    # tudo escapado antes de entrar no HTML do e-mail
    esc = lambda v: html_mod.escape(str(v or ""))  # noqa: E731
    try:
        email_cfg = config.get("email", {}) or {}
        destino = email_cfg.get("email_atendimento") or email_cfg.get("email_responsavel")
        if destino:
            html = envelope_html(
                f"<p>O cliente <b>{esc(envio.get('nome_embarcador') or envio.get('cnpj_embarcador'))}</b> pediu pelo portal o "
                f"<b>cancelamento</b> do pedido {esc(ps)} · {esc(rotulo)} · {esc(envio.get('destinatario_nome'))}.</p>"
                f"<p>O sistema não cancelou sozinho: <b>{esc(motivo)}</b>.</p>"
                + (f"<p style='color:#B91C1C'>Erro: {esc(erro[:400])}</p>" if erro else "")
                + "<p>Cancele na Vuupt e na Stokki e feche a solicitação: "
                  "<code>portal_cliente/gerenciar_clientes.py solicitacoes</code> / <code>concluir &lt;id&gt; \"motivo\"</code>.</p>",
                rodape="Fresh Log · Portal do cliente · cancelamento", cor_acento="#F5A623")
            enviar_email([destino], f"[Portal] Cancelamento precisa da operação · {rotulo} · {ps}", html, email_cfg)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"e-mail do cancelamento {envio.get('id')} falhou: {e}")
    try:
        import notificar_whatsapp
        notificar_whatsapp.avisar_cancelamento_pendente(envio, motivo, erro, config)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"WhatsApp do cancelamento {envio.get('id')} falhou: {e}")


def _avisar_retomada(config: dict, envio: dict, motivo: str, erro: str, rotulo: str, ps: str) -> None:
    """Retomada de pedido em espera que o worker não conseguiu fazer: só e-mail
    ao atendimento (o pedido voltou pra EM_ESPERA_CLIENTE e o cliente pode tentar de novo)."""
    esc = lambda v: html_mod.escape(str(v or ""))  # noqa: E731
    try:
        email_cfg = config.get("email", {}) or {}
        destino = email_cfg.get("email_atendimento") or email_cfg.get("email_responsavel")
        if destino:
            html = envelope_html(
                f"<p>O cliente <b>{esc(envio.get('nome_embarcador') or envio.get('cnpj_embarcador'))}</b> pediu pelo portal para "
                f"<b>retomar</b> o pedido {esc(ps)} · {esc(rotulo)} · {esc(envio.get('destinatario_nome'))}, que estava em espera.</p>"
                f"<p>O sistema não conseguiu: <b>{esc(motivo)}</b>. O pedido segue em espera e o cliente pode tentar de novo.</p>"
                + (f"<p style='color:#B91C1C'>Erro: {esc(erro[:400])}</p>" if erro else ""),
                rodape="Fresh Log · Portal do cliente · retomada", cor_acento="#F5A623")
            enviar_email([destino], f"[Portal] Retomada precisa da operação · {rotulo} · {ps}", html, email_cfg)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"e-mail da retomada {envio.get('id')} falhou: {e}")

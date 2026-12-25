# -*- coding: utf-8 -*-
"""
nucleo/desistencia_oferta.py

Desistir de uma rota escolhida DEPOIS de a escolha chegar ao Planejamento (Hugo, 24/12). Até aqui o app
só deixava desistir nos primeiros minutos (operacao.cancelar_escolha_oferta, antes do aplicado_em).
Vale pra todo motorista desde 24/12 (oferta_detalhe.ABERTO_A_TODOS; antes só o piloto). Decisões dele: pode desistir até iniciar a
rota, a rota volta a ser oferta e a equipe recebe um e-mail.

  Rascunho ainda não enviado: fica sem motorista e volta pra OFERTADA; a oferta reabre pros mesmos
    elegíveis com criado_em novo (push e avisos de rota nova saem de novo, menos pra quem desistiu).
    A página pública é a dona da escolha: cancela lá primeiro.
  Rota já enviada: vira recusa e abre na hora como oferta de rota enviada, em qualquer data
    (ofertas_rota_enviada.ofertar_por_desistencia). Nada escreve na Vuupt: a rota segue no nome dele
    até outro pegar e a equipe confirmar a troca. Com a chave rota_sem_aceite desligada, ou em rota
    que já teve oferta (uma linha por rota), ela não abre e o e-mail diz.
"""
import html
import logging
import sqlite3

from nucleo import banco, ofertas_rota_enviada, operacao
from nucleo.operacao import OperacaoInvalida

logger = logging.getLogger(__name__)

MOTIVO = "Desistiu da rota escolhida"
REABERTA, ENVIADA_OFERTADA, ENVIADA_SEM_OFERTA = "REABERTA", "ENVIADA_OFERTADA", "ENVIADA_SEM_OFERTA"
O_QUE_ACONTECEU = {
    REABERTA: "A rota ainda não tinha sido enviada. Ela ficou sem motorista no Planejamento e voltou a "
              "aparecer como oferta para os outros motoristas.",
    ENVIADA_OFERTADA: "A rota já estava enviada e continua no nome dele na Vuupt. Ela foi aberta como oferta "
                      "para os outros motoristas: quando alguém pegar, confirme a troca no card da rota, no Planejamento.",
    ENVIADA_SEM_OFERTA: "A rota já estava enviada e continua no nome dele na Vuupt. Ela <b>não</b> voltou a ser "
                        "oferta sozinha (a oferta de rota enviada está desligada, ou essa rota já foi ofertada "
                        "uma vez): troque o motorista pelo Planejamento.",
}


def pode_desistir(conn: sqlite3.Connection, rota_id) -> bool:
    """Escolhida sem rota enviada sempre pode; com rota, só antes de iniciar."""
    if rota_id is None:
        return True
    rota = conn.execute("SELECT status FROM nucleo_rotas WHERE id = ?", (rota_id,)).fetchone()
    return bool(rota) and rota["status"] in (banco.ROTA_PLANEJADA, banco.ROTA_ACEITA)


def desistir(conn: sqlite3.Connection, agent_id: int, oferta_id: int, marketplace=None, config: dict | None = None) -> dict | None:
    """None = a escolha ainda não foi aplicada (ou não é dele): o cancelar de sempre responde.
    Senão desfaz, commita e devolve o que o e-mail da equipe conta. Recusa vira OperacaoInvalida com o motivo."""
    if oferta_id >= ofertas_rota_enviada.ID_BASE:
        rota_id = oferta_id - ofertas_rota_enviada.ID_BASE
        o = ofertas_rota_enviada.oferta_da_rota(conn, rota_id)
        if not o or o["status"] != ofertas_rota_enviada.APLICADA or o["escolhido_por"] != agent_id:
            return None
        rota = conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (rota_id,)).fetchone()
        return _rota_enviada(conn, agent_id, rota, config) if rota else None
    if not operacao._tem_tabela(conn, "ofertas_rota"):
        return None
    o = conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (oferta_id,)).fetchone()
    if not o or o["status"] != "ESCOLHIDA" or o["escolhido_por"] != agent_id or o["aplicado_em"] is None:
        return None
    rota = ofertas_rota_enviada.rota_do_rascunho(conn, oferta_id)
    if rota is not None and rota["status"] != banco.ROTA_CANCELADA:     # cancelada: o rascunho voltou pra edição
        return _rota_enviada(conn, agent_id, rota, config)
    return _rascunho(conn, agent_id, o, marketplace)


def _rascunho(conn: sqlite3.Connection, agent_id: int, o, marketplace) -> dict:
    rid = o["rascunho_id"]
    r = (conn.execute("SELECT nome, status, agent_id FROM rascunhos_rota WHERE id = ?", (rid,)).fetchone()
         if operacao._tem_tabela(conn, "rascunhos_rota") else None)
    if r is None or r["status"] not in ("RASCUNHO", "OFERTADA") or r["agent_id"] != agent_id:
        # Sendo enviada agora, descartada ou já com outro motorista: reabrir aqui atropelaria a equipe.
        raise OperacaoInvalida("Essa rota está sendo enviada ou foi alterada pela operação -- tente de novo em "
                               "alguns minutos ou fale com a operação.", 409)
    na_pagina = marketplace is None
    if marketplace is not None:
        from nucleo.marketplace_remoto import SemConexaoMarketplace
        try:
            status_http, corpo = marketplace.cancelar(rid, agent_id)
        except SemConexaoMarketplace:
            raise OperacaoInvalida("Não consegui falar com o marketplace agora -- tente de novo em instantes.", 503)
        if status_http != 200 and corpo.get("status") == "ESCOLHIDA" and corpo.get("escolhido_por") not in (None, agent_id):
            raise OperacaoInvalida(corpo.get("erro") or "Essa escolha não é mais sua.", 409)
        na_pagina = status_http == 200      # lá já não estava escolhida: o próximo push leva o ABERTA
    agora = banco.agora()
    conn.execute("UPDATE rascunhos_rota SET agent_id = NULL, vehicle_id = NULL, motorista_nome = NULL, status = 'OFERTADA', "
                 "atualizado_em = datetime('now','localtime') WHERE id = ?", (rid,))
    conn.execute("UPDATE ofertas_rota SET status = 'ABERTA', escolhido_por = NULL, escolhido_em = NULL, aplicado_em = NULL, "
                 "criado_em = ?, sincronizado_em = ? WHERE rascunho_id = ?",
                 (agora, agora if marketplace is not None and na_pagina else None, rid))
    # Aviso de rota nova de novo pra todos, menos pra quem acabou de desistir.
    if operacao._tem_tabela(conn, "ofertas_avisos"):
        conn.execute("DELETE FROM ofertas_avisos WHERE rascunho_id = ?", (rid,))
        conn.execute("INSERT INTO ofertas_avisos (rascunho_id, agent_id, onda, avisado_em) VALUES (?, ?, 0, ?)", (rid, agent_id, agora))
    if operacao._tem_tabela(conn, "nucleo_push_ofertas"):
        conn.executemany("INSERT OR IGNORE INTO nucleo_push_ofertas (agent_id, oferta_id, versao, criado_em, status, detalhe) "
                         "VALUES (?, ?, ?, ?, 'DESISTIU', NULL)", [(agent_id, rid, v, agora) for v in (agora, "wa:" + agora)])
    operacao.registrar_evento(conn, "OFERTA_CANCELADA", banco.ORIGEM_APP, agent_id=agent_id,
                              dados={"rascunho_id": rid, "apos_aplicada": True})
    conn.commit()
    logger.info("Motorista %s desistiu do rascunho %s (%s) depois de aplicado: reaberto como oferta", agent_id, rid, r["nome"])
    return _info(conn, agent_id, REABERTA, r["nome"], o["data_alvo"])


def _rota_enviada(conn: sqlite3.Connection, agent_id: int, rota, config: dict | None) -> dict:
    if rota["agent_id"] != agent_id:
        raise OperacaoInvalida("Essa rota não está mais com você: a operação já trocou o motorista.", 409)
    if rota["status"] not in (banco.ROTA_PLANEJADA, banco.ROTA_ACEITA):
        raise OperacaoInvalida(f"Rota já está {rota['status'].lower()} -- não dá mais pra desistir.", 409)
    operacao.recusar_rota(conn, rota["id"], agent_id, MOTIVO, exigir_liberada=False)
    rota = conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (rota["id"],)).fetchone()
    aberta = ofertas_rota_enviada.ofertar_por_desistencia(conn, rota, config)
    conn.commit()
    logger.info("Motorista %s desistiu da rota enviada %s (%s): %s", agent_id, rota["id"], rota["nome"],
                "aberta como oferta" if aberta else "sem oferta")
    return _info(conn, agent_id, ENVIADA_OFERTADA if aberta else ENVIADA_SEM_OFERTA, rota["nome"], rota["data_rota"])


def _info(conn: sqlite3.Connection, agent_id: int, resultado: str, rota: str, data: str) -> dict:
    return {"resultado": resultado, "motorista": ofertas_rota_enviada._nome(conn, agent_id), "rota": rota, "data": str(data)}


def avisar_equipe(config: dict | None, info: dict) -> None:
    """E-mail interno (roda em thread da API). Nunca levanta."""
    try:
        from email_utils import enviar_email, envelope_html
        email_cfg = (config or {}).get("email") or {}
        destino = email_cfg.get("email_atendimento") or email_cfg.get("email_responsavel")
        if not destino:
            logger.warning("Desistência de %s (%s): sem e-mail de equipe no config, aviso não saiu", info["motorista"], info["rota"])
            return
        data = "/".join(reversed(info["data"][:10].split("-")))
        corpo = (f"<p><b>{html.escape(info['motorista'])}</b> desistiu, pelo app, da rota que tinha escolhido.</p>"
                 f"<p><b>Rota:</b> {html.escape(str(info['rota']))}<br><b>Data:</b> {data}</p>"
                 f"<p>{O_QUE_ACONTECEU[info['resultado']]}</p>")
        enviar_email([destino], f"[Motoristas] Desistência de rota escolhida · {info['motorista']} · {data}",
                     envelope_html(corpo), email_cfg)
    except Exception as e:  # noqa: BLE001
        logger.warning("E-mail de desistência (%s) falhou: %s", info.get("rota"), e)

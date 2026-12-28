# -*- coding: utf-8 -*-
"""
espera_cliente_avisos.py

Textos e envios da espera do motorista no cliente (Hugo, 18/12/2026): aviso no grupo do
embarcador com o link de decisao (e-mail quando nao ha grupo ou o WhatsApp nao saiu),
cobranca, escalada para a logistica (ou, com o assistente, o motorista segue a rota), decisao,
reabertura, encerramento e a pergunta dos
30 minutos. O estado fica em nucleo/espera_cliente.py; aqui so se fala.

Regras:
- Falha de envio nunca levanta: grava em esperas_cliente_envios (situacao e motivo) e segue.
- Nada sai com transacao de escrita aberta (o despachar dorme ate 20 s): grava, commita,
  envia, registra.
- Fala ao motorista no chat e sempre do assistente com "Falar com a logistica" (fala de
  sistema nao acende a aba Ajuda; cada fala nova apaga os botoes da anterior).
- WhatsApp, e-mail e grupo da logistica passam por `Envios` (trocado por duplo nos testes).
"""
import html
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

import chamados as ch  # noqa: E402  (portal_cliente/chamados.py)
import link_espera  # noqa: E402  (portal_cliente/link_espera.py)
from nucleo import espera_cliente as ec, grupos_embarcadores as ge, grupos_motoristas as gm, nf_pedido  # noqa: E402

logger = logging.getLogger("nucleo.espera_cliente_avisos")

OPCAO_ATENDENTE = {"rotulo": "Falar com a logística", "acao": "atendente", "estilo": "principal"}
FIM_PERGUNTA_30 = "Quer que a gente acione o cliente?"
OPCOES_PERGUNTA_30 = [{"rotulo": "Sim, acionar", "valor": "espera:sim", "acao": "chip"},
                      {"rotulo": "Não, já estou sendo atendido", "valor": "espera:nao", "acao": "chip"}]

TEXTO_RECEBIDO = "Recebido. Estamos acionando o embarcador agora. Aguarde mais um instante no local."
TEXTO_JA_AVISAMOS = ("Já avisamos o embarcador às {hora}. Aguarde mais um instante no local: estamos em contato "
                     "com o cliente. A orientação chega aqui e no seu grupo.")
TEXTO_LOGISTICA_AVISADA = "A logística já foi avisada e vai falar com o cliente. Aguarde mais um instante no local."
TEXTO_LOGISTICA_TAMBEM = "A logística também já foi avisada e vai falar com o cliente."
TEXTO_FOTO_NOTA ="Se puder, mande a foto da nota pelo botão da câmera."
TEXTO_COBRANCA_CHAT = "Cobramos o embarcador de novo às {hora}. Aguarde mais um instante."
TEXTO_ESCALADA = "O embarcador ainda não respondeu. A logística vai ligar para o cliente. Aguarde mais um instante."
TEXTO_ESCALADA_DUVIDA = "O embarcador ainda não respondeu. A logística vai te orientar."
TEXTO_SEGUIR_MOTORISTA = ("Sem resposta do embarcador em 21 min sobre {pedidos}. "
                          "Registre a não entrega no app e siga a rota.")
ASSINATURA = ec.ASSINATURA
# aos 21 min, quando a regra mandaria seguir mas o grupo do embarcador nao confirma o silencio
SITUACAO_GRUPO_NAO_LIDO = "Não consegui ler o grupo do embarcador para confirmar que não houve resposta."
SITUACAO_MENSAGEM_NO_GRUPO = ("Há mensagem no grupo do embarcador que o assistente não aplicou. Leia o grupo antes "
                              "de ligar.")
URL_BASE_PADRAO = "https://app.freshhub.com.br/cliente"

_MOTIVOS_FOTO = ("vazio_nota", "nota")


@dataclass
class Envios:
    whatsapp: Callable   # (espera_id, etapa, grupo_id, grupo_nome, texto, config) -> situacao
    email: Callable      # (destinos, assunto, html, config) -> bool
    logistica: Callable  # (espera_id, etapa, texto, config) -> situacao


def envios_padrao() -> Envios:
    import email_utils
    import notificar_whatsapp

    def email(destinos, assunto, corpo, config):
        return email_utils.enviar_email(destinos, assunto, corpo, (config or {}).get("email", {}))

    def logistica(espera_id, etapa, texto, config):
        # mesma trava, mesma copia de piloto e mesmo teto das outras mensagens da espera
        return notificar_whatsapp.avisar_espera(espera_id, etapa, notificar_whatsapp.grupo_logistica(config),
                                                "Logística", texto, config)

    return Envios(whatsapp=notificar_whatsapp.avisar_espera, email=email, logistica=logistica)


def _env(envios):
    return envios or envios_padrao()


# ── Pedacos de texto ───────────────────────────────────────────────────────────

def link_da_espera(espera_id: int, config: dict) -> str:
    pc = config["portal_cliente"]
    return link_espera.url(espera_id, pc["secret_key"], pc.get("url_base") or URL_BASE_PADRAO)


def _hora(txt) -> str:
    d = ec._ler(txt)
    return d.strftime("%H:%M") if d else ""


def _minutos(espera: dict, agora: datetime) -> int:
    inicio = ec._ler(espera.get("inicio_em"))
    return max(0, int((agora - inicio).total_seconds() // 60)) if inicio else 0


def _codigos(espera: dict) -> list[str]:
    return [c.strip() for c in str(espera.get("codigos") or "").split(",") if c.strip()]


def _linha_pedidos(espera: dict) -> str:
    """'Pedido PS-1 · NF 11' ou 'Pedidos PS-1 · NF 11, PS-2' (NF quando houver)."""
    codigos = _codigos(espera)
    nfs = nf_pedido.nf_por_codigo(codigos)
    itens = [f"{c} · NF {nfs[c]}" if nfs.get(c) else c for c in codigos]
    return ("Pedidos " if len(codigos) > 1 else "Pedido ") + ", ".join(itens)


def _o_pedido(espera: dict) -> str:
    """'o pedido PS-1' ou 'os pedidos PS-1, PS-2'."""
    codigos = _codigos(espera)
    return ("os pedidos " if len(codigos) > 1 else "o pedido ") + ", ".join(codigos)


def _rotulo_motivo(espera: dict) -> str:
    return (ec.MOTIVOS.get(espera.get("motivo")) or {}).get("rotulo") or str(espera.get("motivo") or "")


def _primeiro_nome(espera: dict) -> str:
    return str(espera.get("motorista_nome") or "").strip().split(" ")[0].title()


def _quem(espera: dict) -> str:
    return f"({espera.get('decisao_por') or 'embarcador'}, {_hora(espera.get('decisao_em'))})"


def _etapa(espera: dict, base: str) -> str:
    """A mesma etapa num ciclo novo (depois de reabrir) precisa de assinatura nova: o
    despachar nao repete assinatura em 120 min."""
    ciclo = str(espera.get("ciclo_em") or "")
    if ciclo and ciclo != str(espera.get("criado_em") or ""):
        return f"{base}_{ciclo[11:16].replace(':', '')}"
    return base


# ── Textos ─────────────────────────────────────────────────────────────────────

def texto_aviso_embarcador(espera: dict, link: str, agora: datetime) -> str:
    """Sem chegada registrada nao diz "No local desde". `agora` fica na assinatura do plano
    (o aviso mostra a hora da chegada, nao o tempo decorrido). Duvida do motorista nao leva link."""
    if espera.get("motivo") == "duvida":
        return (f"❓ *Dúvida do motorista sobre o pedido*\n{_linha_pedidos(espera)}\n"
                f"Destinatário: {espera.get('destinatario_nome') or ''}\n\n\"{espera.get('pergunta') or ''}\"\n\n"
                "Responda aqui no grupo.")
    linhas =["🚚 *Motorista aguardando no destinatário*", _linha_pedidos(espera),
              f"Destinatário: {espera.get('destinatario_nome') or ''}", f"Motivo: {_rotulo_motivo(espera)}"]
    if espera.get("tem_chegada"):
        linhas.append(f"No local desde {_hora(espera.get('inicio_em'))}")
    return "\n".join(linhas) + f"\n\nDiga o que o motorista deve fazer: {link}"


def texto_cobranca_embarcador(espera: dict, link: str, agora: datetime, avisa_saida_as: str = "") -> str:
    """Sem chegada registrada nao diz "no local" (conta do toque do motorista). `avisa_saida_as`
    ("HH:MM") avisa a hora em que o motorista segue a rota."""
    saida = f"\nSem resposta até {avisa_saida_as}, o motorista segue a rota." if avisa_saida_as else ""
    if espera.get("motivo") == "duvida":
        return (f"⏰ *Ainda sem resposta à dúvida do motorista*\n{_linha_pedidos(espera)}\n\n"
                f"\"{espera.get('pergunta') or ''}\"\n\nResponda aqui no grupo.{saida}")
    tempo = (f"há {_minutos(espera, agora)} min no local" if espera.get("tem_chegada")
             else f"aguardando há {_minutos(espera, agora)} min")
    return (f"⏰ *Ainda sem resposta · motorista {tempo}*\n"
            f"{_linha_pedidos(espera)}\nDestinatário: {espera.get('destinatario_nome') or ''}\n\n"
            f"Diga o que o motorista deve fazer: {link}{saida}")


def texto_reabertura_embarcador(espera: dict, link: str) -> str:
    return (f"⏰ *O prazo venceu e o motorista continua aguardando*\n"
            f"{_linha_pedidos(espera)}\nDestinatário: {espera.get('destinatario_nome') or ''}\n\n"
            f"Diga o que o motorista deve fazer: {link}")


def texto_encerramento_embarcador(espera: dict) -> str:
    """Uma linha. Na BAIXA, `baixa_situacao`/`baixa_em` (e `baixa_por_codigo` quando as paradas
    tiveram resultados diferentes) vem de comunicar_encerramento."""
    motivo = espera.get("encerrada_motivo")
    hora = _hora(espera.get("encerrada_em"))
    if motivo == "BAIXA":
        hora = _hora(espera.get("baixa_em")) or hora
        if espera.get("baixa_por_codigo"):   # um entregue e outro nao: o resultado de cada pedido
            return f"Atendimento encerrado às {hora} · " + " · ".join(
                f"{codigo} {rotulo}" for codigo, rotulo in espera["baixa_por_codigo"])
        entregue = espera.get("baixa_situacao") in ("ENTREGUE", "PARCIAL")
        inicio = f"Entrega concluída às {hora}" if entregue else f"Não entregue às {hora}"
    elif motivo == "REAGENDADA":
        inicio = f"Entrega reagendada às {hora}: o motorista seguiu a rota"
    elif motivo == "CANCELADA":
        inicio = f"Entrega cancelada às {hora}"
    else:   # CHAMADO_RESOLVIDO: quem resolveu pode ser a logistica ou o proprio motorista
        inicio = f"Atendimento encerrado às {hora}: a situação foi resolvida"
    return f"{inicio} · {_linha_pedidos(espera)} ({espera.get('destinatario_nome') or ''})"


def texto_seguiu_embarcador(espera: dict, agora: datetime) -> str:
    return (f"O motorista seguiu a rota às {agora.strftime('%H:%M')}, sem resposta. "
            f"A logística combina a nova entrega. {_linha_pedidos(espera)} "
            f"({espera.get('destinatario_nome') or ''})")


def texto_confirmacao_embarcador(espera: dict) -> str:
    """Retorno no grupo do embarcador quando a decisao veio por WhatsApp."""
    decisao, pedidos = espera.get("decisao"), _o_pedido(espera)
    if decisao == "RESOLVIDO":
        return f"Entendi: resolvido com o destinatário, vão receber {pedidos}. Avisei o motorista."
    if decisao in ("AGUARDAR_15", "AGUARDAR_30"):
        return f"Entendi: aguardar mais {decisao.rsplit('_', 1)[1]} min ({pedidos}). Avisei o motorista."
    if decisao == "RETORNAR":
        return f"Entendi: retorno da mercadoria ({pedidos}). Avisei o motorista."
    if decisao == "RESPOSTA":
        return f"Repassei ao motorista a resposta sobre {pedidos}."
    return f"Passei a orientação sobre {pedidos} para a logística."


def _texto_escalada(espera: dict) -> str:
    return TEXTO_ESCALADA_DUVIDA if espera.get("motivo") == "duvida" else TEXTO_ESCALADA


def texto_motorista_grupo(espera: dict, etapa: str) -> str:
    """etapa AVISO | ESCALADA | DECISAO | SEGUIR."""
    if etapa == "SEGUIR":
        return TEXTO_SEGUIR_MOTORISTA.format(pedidos=_o_pedido(espera))
    if etapa == "DECISAO":
        return texto_decisao_motorista(espera)
    if etapa == "ESCALADA":
        return f"{_linha_pedidos(espera)} ({espera.get('destinatario_nome') or ''}). {_texto_escalada(espera)}"
    nome = _primeiro_nome(espera)
    acionamos = f"{nome}, já acionamos" if nome else "Já acionamos"
    return (f"{acionamos} o embarcador sobre {_o_pedido(espera)} ({espera.get('destinatario_nome') or ''}). "
            "Aguarde mais um instante no local: estamos em contato com o cliente. A orientação chega aqui e no app.")


def texto_decisao_motorista(espera: dict) -> str:
    """Sempre cita os pedidos. OUTRA nunca leva o texto do embarcador."""
    decisao, quem, pedidos = espera.get("decisao"), _quem(espera), _o_pedido(espera)
    if decisao == "RESPOSTA":
        return (f"Resposta do embarcador ({espera.get('decisao_por') or 'embarcador'}) sobre {pedidos}: "
                f"\"{espera.get('decisao_texto') or ''}\"")
    if espera.get("decisao_via") == "PAINEL":   # quem decidiu foi a logistica, nao o embarcador
        orientacao = f"Orientação da logística {quem}:"
        if decisao == "RETORNAR":   # "d" + "o pedido" / "os pedidos"
            return f"{orientacao} retorno d{pedidos}. Registre a não entrega no app e siga a rota."
        if decisao == "RESOLVIDO":
            return f"{orientacao} vão receber agora {pedidos}. Aguarde mais um instante no local."
        if decisao in ("AGUARDAR_15", "AGUARDAR_30"):
            return f"{orientacao} aguarde mais {decisao.rsplit('_', 1)[1]} min no local ({pedidos})."
    if decisao == "RETORNAR":
        return (f"Retorno autorizado pelo embarcador {quem} para {pedidos}. "
                "Registre a não entrega no app e siga a rota.")
    if decisao == "RESOLVIDO":
        return (f"O embarcador resolveu com o destinatário {quem}: vão receber agora {pedidos}. "
                "Aguarde mais um instante no local.")
    if decisao in ("AGUARDAR_15", "AGUARDAR_30"):
        minutos = decisao.rsplit("_", 1)[1]
        return (f"O embarcador pediu mais {minutos} min para resolver {pedidos} com o cliente {quem}. "
                "Aguarde no local.")
    return f"O embarcador mandou uma orientação sobre {pedidos}; a logística já te passa."


def _texto_logistica(espera: dict, config: dict, agora: datetime, titulo: str, situacao: str) -> str:
    inicio = "No local desde" if espera.get("tem_chegada") else "Aguardando desde"
    linhas = [titulo, situacao,
              f"Motorista: {espera.get('motorista_nome') or espera.get('motorista_cpf') or '-'} · "
              f"Rota #{espera.get('rota_id')}",
              f"Embarcador: {espera.get('embarcador_curto') or espera.get('embarcador_nome') or '-'}",
              _linha_pedidos(espera), f"Destinatário: {espera.get('destinatario_nome') or ''}",
              f"Motivo: {_rotulo_motivo(espera)}",
              f"{inicio} {_hora(espera.get('inicio_em'))} (há {_minutos(espera, agora)} min)"]
    if espera.get("chamado_id"):
        linhas.append(f"Chamado: {ch.url_painel(config)}/atendimento?chamado={espera['chamado_id']}")
    return "\n".join(linhas)


def _html_email(espera: dict, link: str, intro: str, destino_real: list[str] | None) -> str:
    inicio = (f"<tr><td style='padding:4px 12px 4px 0;color:#6B7280'>No local desde</td>"
              f"<td>{_hora(espera.get('inicio_em'))}</td></tr>") if espera.get("tem_chegada") else ""
    teste = (f"<p style='color:#B45309'>[teste: destino real {html.escape(', '.join(destino_real))}]</p>"
             if destino_real else "")
    return (f"{teste}<p>{html.escape(intro)}</p>"
            "<table style='border-collapse:collapse;font-size:14px'>"
            f"<tr><td style='padding:4px 12px 4px 0;color:#6B7280'>Pedido</td>"
            f"<td>{html.escape(_linha_pedidos(espera).split(' ', 1)[1])}</td></tr>"
            f"<tr><td style='padding:4px 12px 4px 0;color:#6B7280'>Destinatário</td>"
            f"<td>{html.escape(espera.get('destinatario_nome') or '')}</td></tr>"
            f"<tr><td style='padding:4px 12px 4px 0;color:#6B7280'>Motivo</td>"
            f"<td>{html.escape(_rotulo_motivo(espera))}</td></tr>{inicio}</table>"
            f"<p style='margin:18px 0'><a href='{html.escape(link)}' style='display:inline-block;background:#0EA575;"
            "color:#fff;padding:12px 22px;border-radius:7px;text-decoration:none;font-weight:700'>"
            "Dizer o que o motorista deve fazer</a></p>"
            "<p style='font-size:12px;color:#6B7280'>O link vale por 48 horas. A primeira resposta vale.</p>")


# ── Envio com registro ─────────────────────────────────────────────────────────

def _registrar(conn, espera_id: int, destino: str, etapa: str, situacao: str, motivo: str | None = None) -> None:
    try:
        ec.registrar_envio(conn, espera_id, destino, etapa, situacao, motivo)
    except Exception:  # noqa: BLE001
        logger.exception("espera %s: nao gravou o envio %s/%s (%s)", espera_id, destino, etapa, situacao)


def _motivo_whatsapp(situacao: str) -> str | None:
    if situacao == "enviado":
        return None
    if situacao == "desligado":
        return ("WhatsApp desligado (chave espera_cliente.ativo desligada, trava "
                "espera_cliente.forcar_destino_whatsapp ausente ou gateway fora).")
    return f"WhatsApp não saiu ({situacao})."


def _whatsapp(conn, envios: Envios, espera: dict, destino: str, etapa_registro: str, etapa_envio: str,
              grupo: dict | None, texto: str, config: dict) -> str:
    """Manda no grupo (se houver) e registra. Nunca levanta."""
    if not grupo:
        _registrar(conn, espera["id"], destino, etapa_registro, "sem_grupo", "Sem grupo de WhatsApp vinculado.")
        return "sem_grupo"
    if destino in ("GRUPO_EMBARCADOR", "GRUPO_MOTORISTA") and ec.assistente_ligado(config):
        texto += ASSINATURA
    try:
        situacao = envios.whatsapp(espera["id"], etapa_envio, grupo["grupo_id"], grupo.get("grupo_nome") or "",
                                   texto, config)
    except Exception as exc:  # noqa: BLE001
        logger.warning("espera %s: WhatsApp %s falhou: %s", espera["id"], etapa_envio, exc)
        situacao = "falhou"
    _registrar(conn, espera["id"], destino, etapa_registro, situacao, _motivo_whatsapp(situacao))
    return situacao


def _grupo_embarcador(conn, espera: dict) -> dict | None:
    return ge.grupo_do_embarcador(conn, espera.get("sender_id"))


def _envio_real_ao_embarcador(conn, espera: dict, config: dict) -> bool:
    """False sem grupo, quando o aviso vai pro numero de teste (o cliente nao foi avisado de verdade)
    ou quando ha grupos_piloto e o grupo esta fora da lista (o assistente nao le esse grupo)."""
    import notificar_whatsapp   # import tardio, como em envios_padrao
    grupo = _grupo_embarcador(conn, espera)
    if not grupo:
        return False
    piloto = notificar_whatsapp.grupos_piloto(config)
    return ((not piloto or grupo["grupo_id"] in piloto)
            and notificar_whatsapp.envio_real_no_grupo(config, grupo["grupo_id"]))


def _email_embarcador(conn, envios: Envios, espera: dict, etapa: str, assunto: str, intro: str, link: str,
                      config: dict) -> bool:
    """E-mail ao embarcador pela trava espera_cliente.forcar_destino_email (ausente = nao envia,
    endereco = so para ele com [teste], "" = real). Registra sempre. Nunca levanta."""
    destinos = ge.contato_do_embarcador(conn, espera.get("sender_id"))["emails"]
    trava = ec.destino_email(config)
    if trava is None:
        _registrar(conn, espera["id"], "EMAIL_EMBARCADOR", etapa, "desligado",
                   "E-mail ao embarcador desligado (espera_cliente.forcar_destino_email ausente).")
        return False
    if not destinos:
        motivo = ("Pedido sem embarcador identificado." if espera.get("sender_id") is None
                  else "Embarcador sem e-mail cadastrado.")
        _registrar(conn, espera["id"], "EMAIL_EMBARCADOR", etapa, "sem_email", motivo)
        return False
    real = None
    if trava:
        real, destinos, assunto = destinos, [trava], f"[teste] {assunto}"
    try:
        ok = bool(envios.email(destinos, assunto, _html_email(espera, link, intro, real), config))
    except Exception as exc:  # noqa: BLE001
        logger.warning("espera %s: e-mail %s falhou: %s", espera["id"], etapa, exc)
        ok = False
    _registrar(conn, espera["id"], "EMAIL_EMBARCADOR", etapa, "enviado" if ok else "falhou",
               None if ok else "O e-mail não saiu.")
    return ok


def _logistica(conn, envios: Envios, espera: dict, etapa: str, texto: str, config: dict) -> str:
    try:
        situacao = envios.logistica(espera["id"], _etapa(espera, f"LOGISTICA_{etapa}"), texto, config)
    except Exception as exc:  # noqa: BLE001
        logger.warning("espera %s: aviso a logistica %s falhou: %s", espera["id"], etapa, exc)
        situacao = "falhou"
    _registrar(conn, espera["id"], "GRUPO_LOGISTICA", etapa, situacao, _motivo_whatsapp(situacao))
    return situacao


def _chamado(conn, espera: dict) -> dict | None:
    return ch.buscar_chamado(conn, espera["chamado_id"]) if espera.get("chamado_id") else None


def _completa(conn, espera: dict) -> dict:
    """Espera com o nome do motorista (do chamado) e o nome curto do embarcador."""
    c = _chamado(conn, espera)
    curto = ge.contato_do_embarcador(conn, espera.get("sender_id"))["nome"] if espera.get("sender_id") else ""
    return dict(espera, motorista_nome=(c or {}).get("nome_cliente") or "", embarcador_curto=curto)


def _chat(conn, espera: dict, texto: str) -> dict | None:
    c = _chamado(conn, espera)
    if not c:
        return None
    return ch.adicionar_mensagem(conn, c, ch.ORIGEM_ASSISTENTE, "Assistente", texto, opcoes=[OPCAO_ATENDENTE])


def _fila(conn, espera: dict, config: dict) -> None:
    """Chamado com o assistente entra na fila da logistica; fora do horario (ou sem ninguem)
    o e-mail para a caixa da logistica garante a leitura (como chamados_motorista.atd_acao)."""
    c = _chamado(conn, espera)
    if not c or c["status"] != ch.STATUS_COM_ASSISTENTE:
        return
    r = ch.entrar_na_fila(conn, c, config)
    if r["online"]:
        return
    c = ch.buscar_chamado(conn, c["id"])
    msgs = ch.mensagens(conn, c["id"])
    do_motorista = [m for m in msgs if m["origem"] == ch.ORIGEM_CLIENTE]
    msg = (do_motorista or msgs or [None])[-1]
    if msg:
        ch.em_segundo_plano(ch.email_para_atendimento, c, msg, config, novo=True)


def _entrar_na_fila(conn, espera: dict, etapa: str, config: dict) -> None:
    """_fila que nunca levanta: falha na fila nao pode calar a logistica nem o motorista."""
    try:
        _fila(conn, espera, config)
    except Exception as exc:  # noqa: BLE001
        logger.exception("espera %s: chamado nao entrou na fila da logistica", espera["id"])
        _registrar(conn, espera["id"], "FILA_LOGISTICA", etapa, "falhou", f"O chamado não entrou na fila: {exc}")


def _ainda_aberta(conn, espera_id: int) -> bool:
    """Relida depois de um envio que pode dormir ate 20 s: o embarcador pode ter decidido no meio
    e o "aguarde" ao motorista nao pode chegar depois da orientacao."""
    fresca = ec.detalhe(conn, espera_id)
    return bool(fresca) and fresca["estado"] == "ABERTA"


def _motorista_grupo(conn, envios: Envios, espera: dict, etapa: str, config: dict) -> str:
    """Grupo de WhatsApp do motorista. Sem grupo vinculado ele so le pelo chat."""
    grupo = gm.grupo_do_motorista(conn, espera.get("agent_id"))
    return _whatsapp(conn, envios, espera, "GRUPO_MOTORISTA", etapa, _etapa(espera, f"MOTORISTA_{etapa}"),
                     grupo, texto_motorista_grupo(espera, etapa), config)


# ── Fluxo ──────────────────────────────────────────────────────────────────────

def avisar_inicio(conn, espera: dict, config: dict, *, agora=None, envios: "Envios | None" = None) -> str:
    """Primeiro aviso ao embarcador. Devolve o canal: GRUPO | EMAIL | NENHUM. Canal diferente
    de GRUPO escala na hora (sem esperar os 21 minutos)."""
    agora = agora or datetime.now()
    if conn.execute("SELECT 1 FROM esperas_cliente_envios WHERE espera_id = ? AND destino = 'GRUPO_EMBARCADOR' "
                    "AND etapa = 'AVISO' AND situacao = 'enviado' AND quando >= ? LIMIT 1",
                    (espera["id"], espera.get("ciclo_em") or "")).fetchone():
        # o aviso deste ciclo ja saiu no grupo e so a marca do canal se perdeu: nada sai de novo
        ec.marcar_canal(conn, espera["id"], "GRUPO")
        return "GRUPO"
    envios = _env(envios)
    e = _completa(conn, espera)
    link = link_da_espera(e["id"], config)
    grupo = _grupo_embarcador(conn, e)
    if not grupo:
        motivo = ("Pedido sem embarcador identificado." if e.get("sender_id") is None
                  else "Embarcador sem grupo de WhatsApp vinculado.")
        _registrar(conn, e["id"], "GRUPO_EMBARCADOR", "AVISO", "sem_grupo", motivo)
        situacao = "sem_grupo"
    else:
        situacao = _whatsapp(conn, envios, e, "GRUPO_EMBARCADOR", "AVISO", "AVISO", grupo,
                             texto_aviso_embarcador(e, link, agora), config)
    if situacao == "enviado":
        canal = "GRUPO"
    elif e.get("motivo") == "duvida":   # o e-mail leva botoes de decisao, que nao respondem a pergunta
        canal = "NENHUM"
    else:
        assunto = f"Motorista aguardando no destinatário: {', '.join(_codigos(e))}"
        intro = "O motorista da Fresh Log está aguardando no destinatário e precisa da sua orientação."
        canal = "EMAIL" if _email_embarcador(conn, envios, e, "AVISO", assunto, intro, link, config) else "NENHUM"
    ec.marcar_canal(conn, e["id"], canal)
    e["canal"] = canal
    if canal in ("GRUPO", "EMAIL") and _ainda_aberta(conn, e["id"]):
        _motorista_grupo(conn, envios, e, "AVISO", config)
    if canal != "GRUPO":
        _escalar(conn, e, config, agora, envios, avisar_motorista=False)
    return canal


def mensagem_inicial_chat(conn, chamado: dict, esperas: list[dict], canais: list[str]) -> dict:
    if any(c in ("GRUPO", "EMAIL") for c in canais):
        texto = TEXTO_JA_AVISAMOS.format(hora=datetime.now().strftime("%H:%M"))
        if any(c != "GRUPO" for c in canais):   # quem nao foi por grupo ja escalou na hora
            texto += " " + TEXTO_LOGISTICA_TAMBEM
    else:
        texto = TEXTO_LOGISTICA_AVISADA
    if any(e.get("motivo") in _MOTIVOS_FOTO for e in esperas):
        texto += " " + TEXTO_FOTO_NOTA
    return ch.adicionar_mensagem(conn, chamado, ch.ORIGEM_ASSISTENTE, "Assistente", texto, opcoes=[OPCAO_ATENDENTE])


def iniciar_envios(conn, espera_ids: list[int], config: dict, *, envios=None) -> list[str]:
    """avisar_inicio de cada espera ainda sem canal + mensagem_inicial_chat no chamado.
    Primeiro parametro e a conexao: roda por ch.em_segundo_plano."""
    envios = _env(envios)
    esperas, canais, novos = [], [], False
    for espera_id in espera_ids:
        e = ec.detalhe(conn, espera_id)
        if not e:
            continue
        if not e["canal"] and e["estado"] != "ENCERRADA":
            e["canal"] = avisar_inicio(conn, e, config, envios=envios)
            novos = True
        esperas.append(e)
        canais.append(e["canal"])
    # decidida (ou encerrada) durante o envio: o "Ja avisamos... Aguarde" nao vem depois da orientacao
    if novos and esperas and any(_ainda_aberta(conn, e["id"]) for e in esperas):
        c = _chamado(conn, esperas[0])
        if c:
            mensagem_inicial_chat(conn, c, esperas, canais)
    return canais


def cobrar(conn, espera: dict, numero: int, config: dict, *, agora=None, envios=None) -> None:
    """Cobranca no grupo do embarcador e aviso no chat do motorista (nada no grupo dele)."""
    agora = agora or datetime.now()
    envios = _env(envios)
    e = _completa(conn, espera)
    etapa = f"COBRANCA_{numero}"
    saida = ""
    if (numero == 2 and ec.assistente_ligado(config) and ec.vai_seguir(conn, e)
            and _envio_real_ao_embarcador(conn, e, config)):
        saida = (ec._ler(e["ciclo_em"]) + timedelta(minutes=ec.MIN_ESCALADA)).strftime("%H:%M")
    situacao = _whatsapp(conn, envios, e, "GRUPO_EMBARCADOR", etapa, _etapa(e, etapa), _grupo_embarcador(conn, e),
                         texto_cobranca_embarcador(e, link_da_espera(e["id"], config), agora, saida), config)
    ec.marcar_cobranca(conn, e["id"], numero)
    # o motorista nunca le "cobramos" sem que algo tenha saido, nem depois da decisao
    if situacao == "enviado" and _ainda_aberta(conn, e["id"]):
        _chat(conn, e, TEXTO_COBRANCA_CHAT.format(hora=agora.strftime("%H:%M")))


def _anotar_no_chamado(conn, espera: dict, situacao: str) -> None:
    """No resumo do chamado, que so a logistica le (tela e e-mail); o chat o motorista ve. Nunca levanta."""
    try:
        c = _chamado(conn, espera)
        if c:
            resumo = "\n".join(t for t in (situacao, c.get("resumo_assistente")) if t)
            ch.atualizar_chamado(conn, c["id"], resumo_assistente=resumo[:1000])
    except Exception:  # noqa: BLE001
        conn.rollback()
        logger.exception("espera %s: situacao do grupo nao foi pro chamado", espera["id"])


def _escalar(conn, e: dict, config: dict, agora: datetime, envios: Envios, avisar_motorista: bool,
             situacao_grupo: str = "") -> None:
    """`situacao_grupo`: o que a leitura do grupo do embarcador mostrou, no lugar de "nao respondeu"."""
    ec.marcar_escalada(conn, e["id"], agora)
    if situacao_grupo:
        _anotar_no_chamado(conn, e, situacao_grupo)
    _entrar_na_fila(conn, e, "ESCALADA", config)   # a escalada ja esta marcada
    canal = e.get("canal")
    if canal == "GRUPO":
        situacao = situacao_grupo or "O embarcador não respondeu no grupo."
    elif e.get("motivo") == "duvida":
        situacao = "A pergunta não chegou ao grupo do embarcador."
    elif canal == "EMAIL":
        situacao = "Embarcador sem grupo de WhatsApp: avisado só por e-mail."
    else:
        situacao = "O aviso ao embarcador não saiu (sem grupo e sem e-mail)."
    titulo = "🚨 *Ligar para o cliente: motorista aguardando*"
    if e.get("motivo") == "duvida":
        titulo = "❓ *Dúvida do motorista sem resposta do embarcador*"
        situacao += f"\nPergunta: \"{e.get('pergunta') or ''}\""
    _logistica(conn, envios, e, "ESCALADA", _texto_logistica(e, config, agora, titulo, situacao), config)
    if canal == "GRUPO" and e.get("motivo") != "duvida":   # o aviso foi so pelo grupo: agora tambem por e-mail
        assunto = f"Motorista aguardando no destinatário, sem resposta: {', '.join(_codigos(e))}"
        intro = "O motorista da Fresh Log continua aguardando no destinatário e ainda não recebemos a sua orientação."
        _email_embarcador(conn, envios, e, "ESCALADA", assunto, intro, link_da_espera(e["id"], config), config)
    if avisar_motorista and _ainda_aberta(conn, e["id"]):   # decidida durante os envios: nada de "aguarde"
        _chat(conn, e, _texto_escalada(e))
        _motorista_grupo(conn, envios, e, "ESCALADA", config)


def _conferir_silencio(conn, espera: dict, config: dict, ler) -> str:
    """Le o grupo do embarcador agora. "" so quando ninguem de fora da equipe escreveu nada (nem audio,
    nem foto) desde o comeco do ciclo; senao, a situacao para a logistica. Nunca levanta."""
    from nucleo import ouvidos_whatsapp as ouvidos   # import tardio: so o assistente precisa do gateway

    try:
        lidas = (ler or ouvidos.ler_janela)(conn, config.get("whatsapp_notificacoes") or {},
                                            _grupo_embarcador(conn, espera)["grupo_id"], ec._ler(espera["ciclo_em"]))
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        # so o tipo: a mensagem da excecao pode trazer texto ou telefone
        logger.warning("espera %s: leitura do grupo do embarcador falhou (%s)", espera["id"], type(exc).__name__)
        lidas = None
    if lidas is None:
        return SITUACAO_GRUPO_NAO_LIDO
    if any(not ouvidos.eh_da_equipe(m["de"], config) for m in lidas):   # sem telefone conta como de fora
        return SITUACAO_MENSAGEM_NO_GRUPO
    return ""


def escalar(conn, espera: dict, config: dict, *, agora=None, envios=None, ler=None) -> None:
    """Embarcador sem resposta: fila da logistica, grupo da logistica, e-mail ao embarcador
    (se o aviso foi so pelo grupo) e aviso ao motorista no chat e no grupo dele. Com o
    assistente ligado e a regra dos 21 min em SEGUIR, o motorista segue a rota, mas so se o aviso saiu
    de verdade no grupo do embarcador e a leitura dele agora (`ler` = ouvidos.ler_janela) nao traz
    mensagem nenhuma do cliente."""
    situacao_grupo = ""
    if (ec.assistente_ligado(config) and ec.regra_21(conn, espera) == "SEGUIR"
            and _envio_real_ao_embarcador(conn, espera, config)):
        situacao_grupo = _conferir_silencio(conn, espera, config, ler)
        if not situacao_grupo:
            seguir_sem_resposta(conn, espera, config, agora=agora, envios=envios)
            return
        if not _ainda_aberta(conn, espera["id"]):   # o assistente aplicou a resposta durante a leitura
            return
    _escalar(conn, _completa(conn, espera), config, agora or datetime.now(), _env(envios), avisar_motorista=True,
             situacao_grupo=situacao_grupo)


def passar_para_logistica(conn, espera: dict, titulo: str, situacao: str, config: dict, *, etapa: str,
                          envios=None) -> None:
    """Chamado na fila e aviso no grupo da logistica."""
    e = _completa(conn, espera)
    _entrar_na_fila(conn, e, etapa, config)
    _logistica(conn, _env(envios), e, etapa,
               _texto_logistica(e, config, datetime.now(), titulo, situacao), config)


def seguir_sem_resposta(conn, espera: dict, config: dict, *, agora=None, envios=None) -> None:
    """Sem resposta e com outras entregas: PRIMEIRO encerra a espera (SEGUIU_SEM_RESPOSTA), se ainda
    ABERTA, e so entao avisa motorista, embarcador e logistica; decisao que chegue depois e
    recusada. Envio que levanta ou nao sai nao desfaz nem para os outros: a logistica recebe o titulo
    de falha. Destino sem grupo vinculado nao e falha."""
    agora = agora or datetime.now()
    envios = _env(envios)
    e = _completa(conn, espera)
    if not ec.encerrar_se_aberta(conn, e["id"], "SEGUIU_SEM_RESPOSTA", agora):
        return   # decidida antes: quem fala com o motorista e a decisao
    falhas = []

    def tentar(nome, enviar):
        try:
            situacao = enviar()   # so os envios por WhatsApp devolvem a situacao em texto
            if isinstance(situacao, str) and situacao not in ("enviado", "modo_teste", "sem_grupo"):
                falhas.append(nome)
                logger.error("espera %s: aviso de saida nao saiu (%s): %s", e["id"], nome, situacao)
        except Exception as exc:  # noqa: BLE001
            conn.rollback()   # nada de rede no proximo envio com transacao aberta
            falhas.append(nome)
            # so o tipo: a mensagem da excecao pode trazer texto ou telefone
            logger.error("espera %s: aviso de saida falhou (%s): %s", e["id"], nome, type(exc).__name__)

    def logistica(titulo, situacao, etapa):
        passar_para_logistica(conn, e, titulo, situacao, config, etapa=etapa, envios=envios)

    tentar("chat do motorista", lambda: _chat(conn, e, texto_motorista_grupo(e, "SEGUIR")))
    tentar("grupo do motorista", lambda: _motorista_grupo(conn, envios, e, "SEGUIR", config))
    tentar("grupo do embarcador", lambda: _whatsapp(
        conn, envios, e, "GRUPO_EMBARCADOR", "SEGUIU", _etapa(e, "SEGUIU"), _grupo_embarcador(conn, e),
        texto_seguiu_embarcador(e, agora), config))
    if not falhas:
        tentar("logistica", lambda: logistica(
            "🚨 *Motorista seguiu a rota sem resposta do embarcador*",
            "O motorista foi orientado a registrar a não entrega e seguir a rota.", "SEGUIU"))
    if falhas:
        tentar("logistica", lambda: logistica(
            "🚨 *Motorista seguiu a rota sem resposta, mas um aviso falhou*",
            f"Falhou: {', '.join(falhas)}. Confirme com quem não recebeu.", "SEGUIU_FALHA"))


def comunicar_decisao(conn, espera: dict, config: dict, *, envios=None) -> None:
    """Orientacao ao motorista no chat e no grupo. OUTRA: o texto do embarcador vai so para a
    logistica (grupo dela) e o chamado entra na fila. Decisao por WhatsApp e confirmada no grupo
    do embarcador; RESPOSTA encerra a espera (RESPONDIDA)."""
    envios = _env(envios)
    fresca = ec.detalhe(conn, espera["id"])
    if fresca and fresca["estado"] != "ENCERRADA":
        # a validade (HORAS_EXPIRA) conta ate a hora da decisao: quem decidiu ja passou pela checagem do link/painel
        fim = ec.motivo_encerramento(conn, fresca, ec._ler(fresca.get("decisao_em")))
        if fim:   # a parada foi baixada (ou cancelada...) antes da rotina encerrar: nada ao motorista
            fechada = ec.encerrar(conn, fresca["id"], fim)
            if fechada and fechada.get("encerrou"):   # a rotina pode ter encerrado no meio: uma linha so
                comunicar_encerramento(conn, fechada, config, envios=envios)
            return
    e = _completa(conn, fresca or espera)
    if e.get("estado") == "ENCERRADA" or not e.get("decisao"):
        return
    _chat(conn, e, texto_decisao_motorista(e))
    _motorista_grupo(conn, envios, e, "DECISAO", config)
    if e["decisao"] == "OUTRA":
        _fila(conn, e, config)
        agora = ec._ler(e.get("decisao_em")) or datetime.now()
        situacao = f"Orientação {_quem(e)}: \"{e.get('decisao_texto') or ''}\"\nPasse ao motorista pelo chamado."
        _logistica(conn, envios, e, "DECISAO_OUTRA",
                   _texto_logistica(e, config, agora, "📝 *Orientação do embarcador para o motorista*", situacao),
                   config)
    if e.get("decisao_via") == "WHATSAPP":
        _whatsapp(conn, envios, e, "GRUPO_EMBARCADOR", "CONFIRMACAO", _etapa(e, "CONFIRMACAO"),
                  _grupo_embarcador(conn, e), texto_confirmacao_embarcador(e), config)
    if e["decisao"] == "RESPOSTA":
        ec.encerrar(conn, e["id"], "RESPONDIDA")


def comunicar_reabertura(conn, espera: dict, config: dict, *, envios=None) -> None:
    """Prazo vencido sem baixa: nova mensagem ao embarcador pelo canal que ele ja usa."""
    envios = _env(envios)
    e = _completa(conn, espera)
    link = link_da_espera(e["id"], config)
    if e.get("canal") == "GRUPO":
        _whatsapp(conn, envios, e, "GRUPO_EMBARCADOR", "REABERTURA", _etapa(e, "REABERTURA"),
                  _grupo_embarcador(conn, e), texto_reabertura_embarcador(e, link), config)
    elif e.get("canal") == "EMAIL":
        assunto = f"Prazo vencido, motorista continua aguardando: {', '.join(_codigos(e))}"
        intro = "O prazo combinado venceu e o motorista da Fresh Log continua aguardando no destinatário."
        _email_embarcador(conn, envios, e, "REABERTURA", assunto, intro, link, config)


def comunicar_encerramento(conn, espera: dict, config: dict, *, envios=None) -> None:
    """Uma linha no grupo do embarcador. Nada se o canal nunca foi GRUPO. EXPIRADA (12 h ou rota
    concluida) encerra calada: nada a ninguem. RESPONDIDA e SEGUIU_SEM_RESPOSTA tambem: as
    mensagens proprias ja sairam."""
    if espera.get("canal") != "GRUPO" or espera.get("encerrada_motivo") in (
            "EXPIRADA", "RESPONDIDA", "SEGUIU_SEM_RESPOSTA"):
        return
    envios = _env(envios)
    e = dict(espera)
    if e.get("encerrada_motivo") == "BAIXA":
        ids = [p["parada_id"] for p in e.get("paradas") or []]
        if ids:
            paradas = conn.execute(f"SELECT codigo, situacao, completed_at FROM nucleo_paradas WHERE id IN "
                                   f"({','.join('?' * len(ids))}) ORDER BY id", ids).fetchall()
            situacoes = [p["situacao"] for p in paradas]
            e["baixa_situacao"] = next((s for s in ("ENTREGUE", "PARCIAL") if s in situacoes), "INSUCESSO")
            e["baixa_em"] = max((p["completed_at"] for p in paradas if p["completed_at"]), default=None)
            if not set(situacoes) <= {"ENTREGUE", "PARCIAL"} and len(set(situacoes)) > 1:
                from nucleo import assistente_motorista   # import tardio: assistente importa este modulo
                por_codigo = []
                for p in paradas:
                    item = (nf_pedido.codigo_base(p["codigo"]) or str(p["codigo"] or ""),
                            assistente_motorista.SITUACAO_ROTULO.get(p["situacao"], str(p["situacao"] or "")).lower())
                    if item not in por_codigo:
                        por_codigo.append(item)
                e["baixa_por_codigo"] = por_codigo
    _whatsapp(conn, envios, e, "GRUPO_EMBARCADOR", "ENCERRAMENTO", "ENCERRAMENTO", _grupo_embarcador(conn, e),
              texto_encerramento_embarcador(e), config)


def chamado_da_pergunta(conn, chamado: dict) -> bool:
    """Chamado aberto pela propria pergunta dos 30 min: a pergunta esta gravada para ele em
    esperas_cliente_perguntas e e a primeira mensagem dele (um chamado reaproveitado comeca
    pela saudacao do assistente)."""
    ec.garantir_tabelas(conn)
    if not conn.execute("SELECT 1 FROM esperas_cliente_perguntas WHERE chamado_id = ? LIMIT 1",
                        (chamado["id"],)).fetchone():
        return False
    msgs = ch.mensagens(conn, chamado["id"])
    return bool(msgs) and msgs[0]["origem"] == ch.ORIGEM_ASSISTENTE and msgs[0]["texto"].endswith(FIM_PERGUNTA_30)


def perguntar_30(conn, parada: dict, rota: dict, motorista: dict, config: dict, *, agora=None,
                 envios=None, irmas: list[int] | None = None) -> dict | None:
    """Pergunta, uma vez por local, se o motorista quer acionar o cliente: no chamado aberto
    da parada (ou num novo) e no grupo dele. `irmas` = ids de todas as paradas em aberto do
    local (a pergunta fica gravada para todas ANTES de qualquer envio). Devolve o chamado, ou
    None se alguma parada do local ja foi perguntada."""
    from nucleo import assistente_motorista as assistente   # import tardio: assistente importa este modulo

    agora = agora or datetime.now()
    ids = [parada["id"]] + [i for i in (irmas or []) if i != parada["id"]]
    if any(ec.pergunta_feita(conn, i) for i in ids):
        return None
    aberto = conn.execute(
        "SELECT id FROM portal_chamados WHERE tipo = ? AND motorista_cpf = ? AND parada_id = ? AND status != ? "
        "ORDER BY id DESC LIMIT 1",
        (ch.TIPO_MOTORISTA, motorista["cpf"], parada["id"], ch.STATUS_RESOLVIDO)).fetchone()
    if aberto:
        chamado = ch.buscar_chamado(conn, aberto[0])
    else:
        chamado = ch.criar_chamado(conn, {"tipo": ch.TIPO_MOTORISTA, "cpf": motorista["cpf"],
                                          "nome": motorista.get("nome"), "agent_id": motorista.get("agent_id"),
                                          "rota_id": rota["id"]},
                                   origem="chat", status=ch.STATUS_COM_ASSISTENTE,
                                   etapa_assistente=assistente.ETAPA_PROBLEMA)
        ch.atualizar_chamado(conn, chamado["id"], area="entrega_problema", rota_id=rota["id"],
                             pedido_ref=assistente.codigo_base(parada.get("codigo"))[:40], parada_id=parada["id"],
                             pedido_dados=assistente._resumo_parada(parada),
                             etapa_assistente=assistente.ETAPA_PROBLEMA)
        chamado = ch.buscar_chamado(conn, chamado["id"])
    ec.registrar_perguntas(conn, ids, chamado["id"], agora)   # marca antes de enviar: no maximo uma vez
    chegada = ec._ler(parada.get("arrived_at"))
    minutos = int((agora - chegada).total_seconds() // 60) if chegada else ec.MIN_PERGUNTA
    texto = f"Você está há {minutos} min no {parada.get('destinatario_nome') or 'cliente'}. {FIM_PERGUNTA_30}"
    ch.adicionar_mensagem(conn, chamado, ch.ORIGEM_ASSISTENTE, "Assistente", texto, opcoes=OPCOES_PERGUNTA_30)
    grupo = gm.grupo_do_motorista(conn, motorista.get("agent_id") or rota.get("agent_id"))
    if grupo:
        fim = ASSINATURA if ec.assistente_ligado(config) else ""
        try:   # sem espera ainda: a assinatura usa o id 0 e a parada na etapa
            envios = _env(envios)
            situacao = envios.whatsapp(0, f"PERGUNTA_30_{parada['id']}", grupo["grupo_id"],
                                       grupo.get("grupo_nome") or "", texto + " Responda pela aba Ajuda do app." + fim,
                                       config)
            if situacao != "enviado":
                logger.info("pergunta 30 min parada %s: WhatsApp %s", parada["id"], situacao)
        except Exception as exc:  # noqa: BLE001
            logger.warning("pergunta 30 min parada %s: WhatsApp falhou: %s", parada["id"], exc)
    return ch.buscar_chamado(conn, chamado["id"])

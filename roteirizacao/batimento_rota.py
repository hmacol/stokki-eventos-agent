# -*- coding: utf-8 -*-
"""
roteirizacao/batimento_rota.py

Dois batimentos das rotas do dia, antes do romaneio das 04h (pedido do Hugo, 01/12). Cada um tira da
rota (Vuupt) o pedido que nao deveria sair, devolve ao pool e avisa por e-mail + WhatsApp (grupo da logistica):

  --batimento nf          pedido sem Nota Fiscal disponivel pro romaneio (mesma regua da capa:
                          gerar_pdf_romaneios.avaliar_documentos_pedido; embarcadores sem NF, Pedido de
                          Venda da De Tommaso e retirada ficam isentos)
  --batimento prontidao   pedido que continua Em aberto / Em separacao / Em conferencia / Em espera na Stokki
                          (retrato do pipeline, nucleo/prontidao_stokki). So aqui os 4 status tiram da rota;
                          rascunho e incremento continuam barrando so "Em espera" (decisao de 09/11)

So mexe em rota que ainda nao comecou e em pedido que a Vuupt aceita tirar (edicao_rota.tirar_pedido).
Trava de seguranca: se o batimento tiraria mais da metade dos pedidos do dia (>= 5), nao tira ninguem e
avisa (documento ou retrato quebrado, nao pedido ruim). Retrato da Stokki mais velho que 12h: nao age.

  py -3.11 roteirizacao/batimento_rota.py --batimento nf --modo-teste   (so lista; nada sai, nada e removido)
  py -3.11 roteirizacao/batimento_rota.py --batimento prontidao
"""
import argparse
import html
import logging
import sys
import time
from datetime import date, datetime
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from avisar_motoristas_rotas import _extrair_servicos_da_rota, _parse_data, buscar_rotas_do_dia  # noqa: E402
from edicao_rota import STATUS_COMECADO, STATUS_PODE_SAIR, STATUS_ROTA_ENCERRADA, tirar_pedido  # noqa: E402
from email_utils import enviar_email  # noqa: E402
from gerar_pdf_romaneios import (  # noqa: E402
    _carregar_config, _codigos_base_lista, avaliar_documentos_pedido, carregar_documentos_por_pedido)
from nucleo import eventos_freshhub, prontidao_stokki  # noqa: E402
import notificar_whatsapp  # noqa: E402

logger = logging.getLogger("batimento_rota")

IDADE_MAX_RETRATO_H = 12
TRAVA_MIN_PEDIDOS = 5      # a trava de "mais da metade" so vale a partir daqui
USUARIO = "batimento-rota"

TITULOS = {
    "nf": "Pedidos sem Nota Fiscal tirados da rota",
    "prontidao": "Pedidos nao liberados na Stokki tirados da rota",
}


# ── decisao (sem rede) ────────────────────────────────────────────────────────

def rota_comecou(rota: dict, servicos: list[dict]) -> bool:
    return (rota.get("status") in STATUS_ROTA_ENCERRADA | {"started"}
            or any(s.get("status") in STATUS_COMECADO for s in servicos))


def candidatos(rotas: list[dict]) -> list[tuple[dict, dict]]:
    """[(rota, servico)] de rota nao comecada, so servico que a Vuupt deixa sair."""
    saida = []
    for rota in rotas:
        servicos = _extrair_servicos_da_rota(rota)
        if rota_comecou(rota, servicos):
            logger.info(f"Rota {rota.get('name')} (id {rota.get('id')}) ja comecou/encerrou -- fora do batimento.")
            continue
        saida.extend((rota, s) for s in servicos if s.get("status") in STATUS_PODE_SAIR)
    return saida


def motivo_sem_nf(servico: dict, docs_por_pedido: dict) -> str | None:
    """'Sem nota fiscal' quando o romaneio nao teria NF pra esse pedido (isencoes dentro da regua)."""
    av = avaliar_documentos_pedido(servico.get("code") or "", servico.get("sender_id"), docs_por_pedido)
    return None if av["nfs"] or av["nf_dispensada"] else "Sem nota fiscal no romaneio"


def motivo_nao_pronto(servico: dict, retrato: dict[str, str]) -> str | None:
    situacao = prontidao_stokki.situacao_nao_pronta(servico.get("code"), retrato)
    return f"{situacao} na Stokki" if situacao else None


def decidir(batimento: str, itens: list[tuple[dict, dict]], retrato: dict[str, str] | None = None
            ) -> list[tuple[dict, dict, str]]:
    """[(rota, servico, motivo)] dos que saem. nf: le documentos_processados; prontidao: usa o retrato."""
    if batimento == "nf":
        codigos = {c for _r, s in itens for c in _codigos_base_lista(s.get("code") or "")}
        docs, _revisao = carregar_documentos_por_pedido(codigos)
        regra = lambda s: motivo_sem_nf(s, docs)  # noqa: E731
    else:
        regra = lambda s: motivo_nao_pronto(s, retrato or {})  # noqa: E731
    return [(r, s, m) for r, s in itens if (m := regra(s))]


def passa_da_trava(total: int, tirar: int) -> bool:
    return total >= TRAVA_MIN_PEDIDOS and tirar * 2 > total


# ── efeitos ───────────────────────────────────────────────────────────────────

def retirar(token: str, data_alvo: date, rota: dict, servico: dict, motivo: str) -> dict:
    """Tira da Vuupt e aplica os efeitos locais (card, auditoria, pool, romaneio). {"ok"|"erro"}."""
    if str(_RAIZ / "painel_agentes") not in sys.path:
        sys.path.insert(0, str(_RAIZ / "painel_agentes"))
    import rascunhos_rota

    route_id, service_id, codigo = rota["id"], servico["id"], servico.get("code") or ""
    resultado = tirar_pedido(token, route_id, service_id)
    if not resultado["ok"] and resultado.get("fora_da_rota"):
        return {"ok": True, "ja_fora": True}
    if not resultado["ok"]:
        return {"ok": False, "erro": resultado.get("erro") or "falha ao tirar da Vuupt"}
    try:
        rascunhos_rota.aplicar_efeitos_pos_remocao(
            rascunho=rascunhos_rota.rascunho_por_vuupt_route_id(route_id), resultado=resultado,
            vuupt_route_id=route_id, service_id=service_id, codigo=codigo, agent_id=rota.get("agent_id"),
            motorista_nome=None, motivo="Outros", observacao=motivo, usuario=USUARIO,
            data_auditoria=data_alvo, rota_nome=rota.get("name") or "")
    except Exception as e:  # noqa: BLE001 - a Vuupt ja mudou; o pool se acerta na sincronizacao
        logger.warning(f"{codigo}: saiu da rota, mas efeitos locais falharam: {e}")
    return {"ok": True}


def _idade_retrato_h(agora: datetime) -> float | None:
    from vigia import banco as vigia_banco
    conn = vigia_banco.conectar()
    try:
        quando = vigia_banco.ultima_listagem_completa(conn)
    finally:
        conn.close()
    return (agora - datetime.strptime(quando, vigia_banco.FMT)).total_seconds() / 3600 if quando else None


# ── avisos ────────────────────────────────────────────────────────────────────

def _linhas(itens: list[dict]) -> list[str]:
    return [f"{i['codigo']} · {i['rota']} · {i['motivo']}" for i in itens]


def texto_whatsapp(batimento: str, data_alvo: date, retirados: list[dict], falhas: list[dict],
                   aviso: str | None) -> str:
    linhas = [f"⚠️ *{TITULOS[batimento]}* ({data_alvo:%d/%m})"]
    if aviso:
        linhas.append(aviso)
    if retirados:
        linhas.append(f"Voltaram ao pool ({len(retirados)}):")
        linhas += ["• " + l for l in _linhas(retirados)[:15]]
        if len(retirados) > 15:
            linhas.append(f"… e mais {len(retirados) - 15}. Lista no e-mail.")
    if falhas:
        linhas.append(f"Nao consegui tirar ({len(falhas)}): " + ", ".join(f["codigo"] for f in falhas[:10]))
    return "\n".join(linhas)


def corpo_email(batimento: str, data_alvo: date, retirados: list[dict], falhas: list[dict],
                aviso: str | None) -> str:
    def tabela(itens, extra=False):
        cab = "<tr><th>Pedido</th><th>Rota</th><th>Motivo</th></tr>"
        linhas = "".join(f"<tr><td>{html.escape(i['codigo'])}</td><td>{html.escape(i['rota'])}</td>"
                         f"<td>{html.escape(i['motivo'] if not extra else i.get('erro') or i['motivo'])}</td></tr>"
                         for i in itens)
        return f"<table border='1' cellpadding='6' cellspacing='0'>{cab}{linhas}</table>"
    partes = [f"<h3>{TITULOS[batimento]} — {data_alvo:%d/%m/%Y}</h3>"]
    if aviso:
        partes.append(f"<p><b>{html.escape(aviso)}</b></p>")
    if retirados:
        partes.append(f"<p>Voltaram ao pool ({len(retirados)}):</p>{tabela(retirados)}")
    if falhas:
        partes.append(f"<p>Nao consegui tirar da rota ({len(falhas)}):</p>{tabela(falhas, extra=True)}")
    return "".join(partes)


def avisar(config: dict, batimento: str, data_alvo: date, retirados: list[dict], falhas: list[dict],
           aviso: str | None, modo_teste: bool) -> None:
    if not (retirados or falhas or aviso):
        return
    if modo_teste:
        logger.info("[MODO TESTE] aviso nao enviado:\n" + texto_whatsapp(batimento, data_alvo, retirados, falhas, aviso))
        return
    cfg_email = config.get("email", {})
    destino = (config.get("notificacao_execucao", {}).get("destinatario")
               or cfg_email.get("remetente", "hugo@freshlogbr.com"))
    try:
        enviar_email([destino], f"[Freshlog] {TITULOS[batimento]} — {data_alvo:%d/%m}",
                     corpo_email(batimento, data_alvo, retirados, falhas, aviso), cfg_email)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"E-mail do batimento nao enviado: {e}")
    notificar_whatsapp.despachar(
        config, f"batimento_rota_{batimento}", "batimento_rota",
        texto_whatsapp(batimento, data_alvo, retirados, falhas, aviso),
        grupo_id=(config.get("whatsapp_notificacoes") or {}).get("grupo_logistica_id"))


# ── principal ─────────────────────────────────────────────────────────────────

def main(batimento: str, data_str: str, modo_teste: bool) -> int:
    inicio = time.time()
    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    data_alvo = _parse_data(data_str)
    rotulo = "[MODO TESTE] " if modo_teste else ""
    logger.info(f"{rotulo}Batimento '{batimento}' das rotas de {data_alvo:%d/%m/%Y}.")

    itens = candidatos(buscar_rotas_do_dia(token, data_alvo))
    logger.info(f"{len(itens)} pedido(s) em rotas que ainda podem ser editadas.")

    retrato = None
    if batimento == "prontidao":
        retrato, _quando = prontidao_stokki.carregar_retrato_stokki()
        idade = _idade_retrato_h(datetime.now())
        if idade is None or idade > IDADE_MAX_RETRATO_H:
            aviso = (f"Retrato da Stokki velho ({idade:.0f}h) ou ausente: batimento nao agiu."
                     if idade is not None else "Sem retrato da Stokki: batimento nao agiu.")
            logger.error(aviso)
            avisar(config, batimento, data_alvo, [], [], aviso, modo_teste)
            return 1

    tirar = decidir(batimento, itens, retrato)
    logger.info(f"{len(tirar)} pedido(s) a tirar da rota.")

    if passa_da_trava(len(itens), len(tirar)):
        aviso = (f"Trava: o batimento tiraria {len(tirar)} de {len(itens)} pedidos; "
                 f"nada foi removido. Conferir documentos/retrato.")
        logger.error(aviso)
        avisar(config, batimento, data_alvo, [], [], aviso, modo_teste)
        return 1

    retirados, falhas = [], []
    for rota, servico, motivo in tirar:
        info = {"codigo": (servico.get("code") or "").lstrip("#"), "rota": rota.get("name") or str(rota.get("id")),
                "motivo": motivo, "service_id": servico["id"],
                "situacao_stokki": motivo.removesuffix(" na Stokki")}
        if modo_teste:
            logger.info(f"[TESTE] tiraria {info['codigo']} da rota {info['rota']}: {motivo}")
            retirados.append(info)
            continue
        r = retirar(token, data_alvo, rota, servico, motivo)
        if r["ok"]:
            if not r.get("ja_fora"):
                logger.info(f"{info['codigo']} saiu da rota {info['rota']}: {motivo}")
                retirados.append(info)
        else:
            logger.warning(f"{info['codigo']}: nao saiu da rota {info['rota']}: {r['erro']}")
            falhas.append({**info, "erro": r["erro"]})

    if batimento == "prontidao" and retirados and not modo_teste:
        try:
            eventos_freshhub.nao_aprontaram(config, retirados, contexto={"origem": "batimento"})
        except Exception as e:  # noqa: BLE001 - sombra: nunca derruba o batimento
            logger.warning(f"eventos nao_aprontou nao enviados ao freshhub: {e}")

    avisar(config, batimento, data_alvo, retirados, falhas, None, modo_teste)
    logger.info(f"Concluido em {time.time() - inicio:.1f}s: {len(retirados)} tirado(s), {len(falhas)} falha(s).")
    return 1 if falhas else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Tira da rota pedido sem NF ou nao liberado na Stokki")
    parser.add_argument("--batimento", choices=sorted(TITULOS), required=True)
    parser.add_argument("--data", default="hoje", help="'hoje' (padrao), 'amanha' ou DD/MM/AAAA")
    parser.add_argument("--modo-teste", action="store_true", help="So lista: nao remove nem avisa")
    args = parser.parse_args()
    sys.exit(main(args.batimento, args.data, args.modo_teste))

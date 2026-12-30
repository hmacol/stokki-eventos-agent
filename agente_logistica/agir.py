# -*- coding: utf-8 -*-
"""
agente_logistica/agir.py

Rotina de 15 minutos (2 min depois da apuracao): abre e fecha os casos, monta a cobranca de
cada marco e entrega as mensagens. So envia com a chave da cobranca ligada; sem ela a mensagem
fica em sombra. So escreve nas tabelas do agente.

COMO USAR:
    py -3.11 -m agente_logistica.agir
"""
import argparse
import logging
import sqlite3
import sys
from datetime import date, datetime, time, timedelta

from agente_logistica import banco, casos, cobranca, consulta, mensagens  # banco poe a raiz no sys.path
from agente_logistica.apurar import _carregar_config

import chaves_sistema

logger = logging.getLogger("agente_logistica.agir")

CHAVE_CASOS = "agente_logistica.casos"
CHAVE_COBRANCA = "agente_logistica.cobranca_tratativas"
APURACAO_MAX = timedelta(minutes=30)
_URL_PAINEL = "https://app.freshhub.com.br/painel"


def rodar(conn: sqlite3.Connection, config: dict | None, agora: datetime | None = None) -> dict:
    if not chaves_sistema.ligado(config, CHAVE_CASOS):
        return {"desligada": True}
    agora = agora or datetime.now()
    resultado = {"desligada": False, "apuracao_velha": False, "casos_abertos": 0, "casos_fechados": 0,
                 "casos_falharam": False, "cobrancas": [], "adiadas": [], "mensagens": {}, "erros": 0}

    # sem apuracao recente a situacao gravada nao vale: nao abre nem cobra
    try:
        ultima = consulta.ultima_apuracao(conn)
        apurado_em = datetime.strptime(ultima, banco.FMT) if ultima else None
        if not apurado_em or agora - apurado_em > APURACAO_MAX:
            logger.warning(f"Apuracao velha ou ausente (ultima: {ultima}): nada a fazer nesta rodada.")
            resultado["apuracao_velha"] = True
            return resultado
    except Exception:  # noqa: BLE001
        logger.exception("erro ao ler a hora da ultima apuracao")
        resultado["erros"] += 1
        return resultado

    try:
        sincronia = casos.sincronizar(conn, agora, casos.ligado_em(conn, agora))
        resultado["casos_abertos"] = len(sincronia["abertos"])
        resultado["casos_fechados"] = len(sincronia["fechados"])
        resultado["erros"] += sincronia["erros"]
    except Exception:  # noqa: BLE001
        logger.exception("erro ao sincronizar os casos")
        resultado["casos_falharam"] = True
        resultado["erros"] += 1

    if not resultado["casos_falharam"]:   # com os casos velhos o marco fica para a proxima rodada
        try:
            _cobrar(conn, config, agora, apurado_em, resultado)
        except Exception:  # noqa: BLE001
            logger.exception("erro ao montar as cobrancas")
            resultado["erros"] += 1

    try:
        # chave desligada corta o envio na hora, inclusive do que sobrou de outra rodada
        if not chaves_sistema.ligado(config, CHAVE_COBRANCA):
            mensagens.cancelar_pendentes(conn, "cobrança no Tratativas desligada na tela Liberações", agora)
        resultado["mensagens"] = mensagens.entregar(conn, config, agora)
    except Exception:  # noqa: BLE001
        logger.exception("erro ao entregar as mensagens")
        resultado["erros"] += 1
    return resultado


def _cobrar(conn: sqlite3.Connection, config: dict | None, agora: datetime, apurado_em: datetime,
            resultado: dict) -> None:
    feitas = {r[0] for r in conn.execute("SELECT chave FROM agente_cobrancas")}
    devidas = cobranca.devidas(agora, feitas)
    if not devidas:
        return
    abertos = casos.abertos(conn)
    real = chaves_sistema.ligado(config, CHAVE_COBRANCA)
    chamados = ((config or {}).get("portal_cliente") or {}).get("chamados") or {}
    url = str(chamados.get("url_painel") or _URL_PAINEL).rstrip("/")
    for chave, marco, dia in devidas:
        # o pedido so entra em risco numa apuracao feita depois da hora do marco: sem gravar a chave,
        # a janela da cobranca da novas tentativas
        if apurado_em < datetime.combine(dia, _hora(marco)):
            logger.info(f"{chave}: apuracao de {apurado_em} e anterior a hora do marco, fica para a proxima rodada")
            resultado["adiadas"].append(chave)
            continue
        try:
            _cobrar_marco(conn, chave, marco, dia, abertos, agora, url, real)
            resultado["cobrancas"].append(chave)
        except Exception:  # noqa: BLE001 - nada ficou gravado: a rodada seguinte tenta de novo
            logger.exception(f"{chave}: erro na cobranca")
            resultado["erros"] += 1


def _cobrar_marco(conn: sqlite3.Connection, chave: str, marco: int | None, dia: date, abertos: list[dict],
                  agora: datetime, url: str, real: bool) -> None:
    """Cobranca, mensagem e diario de um marco na mesma transacao."""
    pedidos, n_aguardando = cobranca.selecionar(abertos, marco, dia, agora.date())
    with conn:
        mensagem_id = None
        if pedidos:
            mensagem_id = mensagens.criar(
                conn, chave, "DIARIA" if marco is None else "MARCO", mensagens.LOGISTICA,
                cobranca.texto(marco, dia, pedidos, n_aguardando, agora, url), len(pedidos), agora, real)
        conn.execute("INSERT INTO agente_cobrancas (chave, rodada_em, qtd_pedidos, mensagem_id) VALUES (?, ?, ?, ?)",
                     (chave, banco.agora_txt(agora), len(pedidos), mensagem_id))
        texto = _texto_diario(marco, real)
        for pedido in pedidos:   # todos, inclusive os do "e mais N"
            casos.registrar(conn, pedido["id"], "COBRANCA", texto, agora,
                            {"chave": chave, "marco": marco, "sombra": not real})


def _hora(marco: int | None) -> time:
    return cobranca.HORA_DIARIA if marco is None else cobranca.HORAS_MARCO[marco]


def _texto_diario(marco: int | None, real: bool) -> str:
    hora = _hora(marco)
    quando = f"{hora.hour:02d}h" + (f"{hora.minute:02d}" if hora.minute else "")
    qual = "cobrança diária" if marco is None else "cobrança"
    sombra = "" if real else " (composta em sombra, sem envio)"
    # nao afirma envio: o que houve com a mensagem e a situacao dela em agente_mensagens
    return f"Entrou na {qual} das {quando} para a Logística{sombra}"


def main(argv=None) -> None:
    argparse.ArgumentParser(description="Casos e cobranca das entregas na data.").parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    config = _carregar_config()
    if not chaves_sistema.ligado(config, CHAVE_CASOS):   # antes de conectar: desligada nao toca no banco
        logger.info(f"Rotina desligada pela chave {CHAVE_CASOS}.")
        return
    conn = banco.conectar()
    try:
        resumo = rodar(conn, config)
    finally:
        conn.close()
    if resumo.get("desligada"):   # a chave foi desligada entre a checagem acima e a do rodar
        logger.info(f"Rotina desligada pela chave {CHAVE_CASOS}.")
        return
    if resumo.get("apuracao_velha"):
        logger.info("Agir: apuracao velha, nada feito.")
        return
    logger.info(f"Agir: {resumo['casos_abertos']} caso(s) aberto(s), {resumo['casos_fechados']} fechado(s), "
                f"cobrancas: {', '.join(resumo['cobrancas']) or 'nenhuma'}, mensagens: {resumo['mensagens']}, "
                f"adiadas: {', '.join(resumo['adiadas']) or 'nenhuma'}, {resumo['erros']} erro(s).")
    if resumo["casos_falharam"]:
        sys.exit(1)   # a unit falha e o alerta dispara


if __name__ == "__main__":
    main()

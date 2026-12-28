# -*- coding: utf-8 -*-
"""
nucleo/oferta_detalhe.py

Oferta de rota "completa" (Hugo, 23/12): valor, benefícios e a rota inteira (endereço de cada parada e
mapa) pro motorista ver ANTES de escolher. Hoje o resumo da oferta nunca mostra endereço; por isso
isto vale só pro piloto (usuário de teste) até o Hugo aprovar. Os outros seguem como sempre.

Fontes: oferta de rascunho (id = rascunho_id; paradas em rascunhos_parada) ou rota enviada sem aceite
(id = ID_BASE + rota_id; nucleo_rotas/nucleo_paradas).

Km do rascunho: o km_estimado que o roteirizador grava é linha reta e SEM a volta (o rodoviário só entra
quando alguém edita o rascunho), então aqui o km é sempre refeito pelas ruas, base -> paradas -> base
(Google Routes; sem chave ou com a API fora, linha reta). regras/km_cobrado decide se a volta entra:
rota com parada fora da Grande SP paga o retorno até a base. O km e o desenho do caminho ficam em
nucleo_ofertas_trajeto, pela assinatura dos pontos (mudou parada ou ordem, refaz).
"""
import json
import logging
import sqlite3
import sys
from datetime import date
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
if str(_RAIZ / "roteirizacao") not in sys.path:
    sys.path.insert(0, str(_RAIZ / "roteirizacao"))

import km_rodoviario                                    # noqa: E402  (roteirizacao/)
from nucleo import banco, operacao, trajeto_rota        # noqa: E402
from nucleo.normalizacao import saida_para_motorista    # noqa: E402
from nucleo.ofertas_rota_enviada import BAIRRO_COLETA, ID_BASE, motorista_fixo   # noqa: E402
from regras.km_cobrado import COORD_CD                  # noqa: E402
from regras.resumo_oferta import juntar_enderecos       # noqa: E402
from regras.tipo_carga_embarcador import rotulo_carro   # noqa: E402

logger = logging.getLogger(__name__)

PILOTO = {28438}   # "Hugo Maçol Sousa (TESTE)"
# Hugo, 24/12: rota completa, valor, alarme e desistência valem pra todo motorista com login. False volta
# tudo pro PILOTO.
ABERTO_A_TODOS = True
BENEFICIOS = "Pedágio e descarga reembolsados mediante comprovante, quando houver."
TIPO_VEICULO_SEM_CADASTRO = "FIORINO"   # sem veículo no cadastro nem na rota: Fiorino, como no extrato (tarifa_motorista.tipo_tarifa_de)


DIAS_PAGAMENTO = (11, 26)
_SEMANA = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


def proximo_pagamento(referencia: date, fixo: bool = False) -> date:
    """Esporádico: próximo dia 11 ou 26 depois de `referencia` (a data da rota) (Hugo, 23/12).
    Fixo fecha por período (Hugo, 25/12): rota de 10 a 24 paga no dia 11 seguinte ao fim do período
    (o do mês seguinte); rota de 25 a 9 paga no dia 26 seguinte (25 em diante, o do mês seguinte).
    Nos dois, se não for dia útil, o próximo dia útil."""
    from regras import feriados
    if fixo:
        ano, mes, dia = referencia.year, referencia.month, 26
        if referencia.day >= 10:
            dia = 11 if referencia.day <= 24 else 26
            ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
        return feriados.rolar_para_dia_util(date(ano, mes, dia))
    candidatos = []
    ano, mes = referencia.year, referencia.month
    for _ in range(3):
        for dia in DIAS_PAGAMENTO:
            candidatos.append(feriados.rolar_para_dia_util(date(ano, mes, dia)))
        ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
    return min(c for c in candidatos if c > referencia)


def texto_pagamento(data_alvo: str, fixo: bool = False) -> str | None:
    try:
        d = proximo_pagamento(date.fromisoformat(str(data_alvo)[:10]), fixo)
    except (TypeError, ValueError):
        return None
    return f"{_SEMANA[d.weekday()]}, {d:%d/%m}"


def piloto(agent_id) -> bool:
    return agent_id is not None and (ABERTO_A_TODOS or agent_id in PILOTO)


def _tipo_veiculo(conn: sqlite3.Connection, agent_id: int, da_rota: str | None) -> str:
    m = conn.execute("SELECT tipo_veiculo FROM motoristas WHERE agent_id = ?", (agent_id,)).fetchone()
    return (m["tipo_veiculo"] if m and m["tipo_veiculo"] else None) or da_rota or TIPO_VEICULO_SEM_CADASTRO


def _valor(conn: sqlite3.Connection, rota: dict, paradas: list[dict], tipo_veiculo: str):
    """(valor, KmCobrado): a mesma conta do extrato do motorista."""
    from regras import km_cobrado, tarifa_motorista
    k = km_cobrado.calcular_km_cobrado(rota, paradas)
    r = tarifa_motorista.calcular_valor_rota(tipo_veiculo, k.km, tarifa_motorista.carregar_tarifas(conn))
    return (r.valor_total if r else None), k


def _km_e_caminho_rascunho(conn: sqlite3.Connection, oferta_id: int, paradas: list[dict], api_key: str | None):
    """({km_estimado, km_volta_estimado}, pontos do caminho) do rascunho, pelas ruas e com a volta à base."""
    coords = [(p["latitude"], p["longitude"]) for p in paradas
              if p.get("latitude") is not None and p.get("longitude") is not None and (p["latitude"], p["longitude"]) != (0, 0)]
    if not coords:
        return {}, []
    pontos = [tuple(COORD_CD)] + coords + [tuple(COORD_CD)]
    ass = trajeto_rota.assinatura(pontos)
    conn.execute("""CREATE TABLE IF NOT EXISTS nucleo_ofertas_trajeto (
        oferta_id INTEGER PRIMARY KEY, assinatura TEXT NOT NULL, km_total REAL, km_volta REAL,
        pontos_json TEXT NOT NULL, criado_em TEXT NOT NULL)""")
    g = conn.execute("SELECT km_total, km_volta, pontos_json FROM nucleo_ofertas_trajeto WHERE oferta_id = ? AND assinatura = ?",
                     (oferta_id, ass)).fetchone()
    if g:
        return {"km_estimado": g["km_total"], "km_volta_estimado": g["km_volta"]}, json.loads(g["pontos_json"])
    km = km_rodoviario.calcular_km(tuple(COORD_CD), coords, api_key)     # Google, ou linha reta se não der
    desenho, do_google = [list(p) for p in pontos], False
    if api_key:
        try:
            desenho, do_google = [[lat, lng] for lat, lng in km_rodoviario.tracar_google(pontos, api_key)], True
        except Exception as e:  # noqa: BLE001
            logger.warning("caminho da oferta %s: Google falhou (%s), linha reta", oferta_id, e)
    rota_km = {"km_estimado": km.total_km, "km_volta_estimado": km.volta_km} if km else {}
    if km and km.fonte == km_rodoviario.FONTE_GOOGLE and do_google:      # só guarda o que veio das ruas
        conn.execute(
            "INSERT INTO nucleo_ofertas_trajeto (oferta_id, assinatura, km_total, km_volta, pontos_json, criado_em) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(oferta_id) DO UPDATE SET assinatura = excluded.assinatura, "
            "km_total = excluded.km_total, km_volta = excluded.km_volta, pontos_json = excluded.pontos_json, "
            "criado_em = excluded.criado_em", (oferta_id, ass, km.total_km, km.volta_km, json.dumps(desenho), banco.agora()))
        conn.commit()
    return rota_km, desenho


def _paradas_rascunho(conn: sqlite3.Connection, rascunho_id: int) -> list[dict]:
    return [dict(p) for p in conn.execute(
        "SELECT * FROM rascunhos_parada "
        "WHERE rascunho_id = ? ORDER BY ordem", (rascunho_id,))]


def _paradas_rota(conn: sqlite3.Connection, rota_id: int) -> list[dict]:
    return [dict(p) for p in conn.execute(
        "SELECT ordem, codigo, endereco, latitude, longitude FROM nucleo_paradas WHERE rota_id = ? AND situacao != ? ORDER BY ordem",
        (rota_id, banco.PARADA_CANCELADA))]


def detalhe_publico(conn: sqlite3.Connection, oferta_id: int, api_key: str | None = None,
                    tipo: str | None = None) -> dict | None:
    """Rota completa pra página do link divulgado em grupos (nucleo/divulgacao_rota.py): sem motorista,
    então o valor é o do carro escolhido na divulgação (`tipo`; sem ele, o da rota); só oferta de rascunho.
    Endereço de cada parada, nunca o pedido nem o cliente (Hugo, 24/12: endereço antes do login). None = não existe.
    Sem data de pagamento (Hugo, 25/12): ela depende de o motorista ser fixo ou esporádico, então só aparece
    depois que ele envia o cadastro ou confirma a rota (api_motorista._divulgacao_resposta)."""
    if oferta_id >= ID_BASE or not operacao._tem_tabela(conn, "ofertas_rota"):
        return None
    oferta = conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (oferta_id,)).fetchone()
    linha = conn.execute("SELECT * FROM rascunhos_rota WHERE id = ?", (oferta_id,)).fetchone() if oferta else None
    if linha is None:
        return None
    rota, paradas = dict(linha), _paradas_rascunho(conn, oferta_id)
    km_ruas, caminho = _km_e_caminho_rascunho(conn, oferta_id, paradas, api_key)
    rota.update(km_ruas)
    tipo = tipo or rota.get("tipo_veiculo") or TIPO_VEICULO_SEM_CADASTRO
    valor, k = _valor(conn, rota, paradas, tipo)
    return {
        "rascunho_id": oferta_id, "data_alvo": oferta["data_alvo"], "saida": saida_para_motorista(rota.get("start_at")),
        "resumo": json.loads(oferta["resumo_json"] or "{}"), "valor_aproximado": valor, "beneficios": BENEFICIOS,
        "veiculo": rotulo_carro(conn, tipo, [p.get("sender_id") for p in paradas]),
        "coleta_bairro": BAIRRO_COLETA, "km": k.km, "volta_conta": k.volta_conta, "caminho": caminho,
        # uma linha por endereço, numerada de 1 (Hugo, 24/12): pedidos do mesmo endereço são uma entrega só
        "paradas": [{"ordem": i, "endereco": p.get("endereco"), "latitude": p.get("latitude"),
                     "longitude": p.get("longitude")} for i, p in enumerate(juntar_enderecos(paradas), 1)],
    }


def detalhe(conn: sqlite3.Connection, agent_id: int | None, oferta_id: int, api_key: str | None = None) -> dict | None:
    """None = sem agente (ou fora do piloto, com ABERTO_A_TODOS desligado), a oferta não é dele ou sumiu
    (a API responde 404 sem dizer qual)."""
    if not piloto(agent_id):
        return None
    lista = operacao.listar_ofertas(conn, agent_id)
    visiveis = {o["rascunho_id"]: o for o in lista["abertas"] + lista["minhas"]}
    oferta = visiveis.get(oferta_id)
    if oferta is None:
        return None
    if oferta_id >= ID_BASE:
        rota = conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (oferta_id - ID_BASE,)).fetchone()
        if rota is None:
            return None
        rota, paradas = dict(rota), _paradas_rota(conn, rota["id"])
        saida = saida_para_motorista(rota.get("start_at"))
        caminho = trajeto_rota.trajeto(conn, rota["id"], api_key)["pontos"]
    else:
        linha = conn.execute("SELECT * FROM rascunhos_rota WHERE id = ?", (oferta_id,)).fetchone()
        if linha is None:
            return None
        rota, paradas = dict(linha), _paradas_rascunho(conn, oferta_id)
        saida = saida_para_motorista(rota.get("start_at"))
        km_ruas, caminho = _km_e_caminho_rascunho(conn, oferta_id, paradas, api_key)
        rota.update(km_ruas)
    valor, k = _valor(conn, rota, paradas, _tipo_veiculo(conn, agent_id, rota.get("tipo_veiculo")))
    return {
        "rascunho_id": oferta_id, "data_alvo": oferta["data_alvo"], "saida": saida,
        "minha": any(o["rascunho_id"] == oferta_id for o in lista["minhas"]),   # ja escolhida: a tela tira o "Quero esta rota"
        "resumo": oferta.get("resumo") or {}, "valor_aproximado": valor, "beneficios": BENEFICIOS,
        "pagamento": texto_pagamento(oferta["data_alvo"], motorista_fixo(conn, agent_id)),
        "km": k.km, "volta_conta": k.volta_conta, "caminho": caminho,
        "paradas": [{"ordem": i, "codigo": p.get("codigo"), "endereco": p.get("endereco"),
                     "latitude": p.get("latitude"), "longitude": p.get("longitude")}
                    for i, p in enumerate(juntar_enderecos(paradas), 1)],   # uma linha por endereço, como no link
    }

# -*- coding: utf-8 -*-
"""
nucleo/oferta_detalhe.py

Oferta de rota "completa" (Hugo, 23/12): valor, benefícios e a rota inteira (endereço de cada parada e
mapa) pro motorista ver ANTES de escolher. Hoje o resumo da oferta nunca mostra endereço; por isso
isto vale só pro piloto (usuário de teste) até o Hugo aprovar. Os outros seguem como sempre.

Fontes: oferta de rascunho (id = rascunho_id; paradas e km em rascunhos_rota) ou rota enviada sem aceite
(id = ID_BASE + rota_id; nucleo_rotas/nucleo_paradas).
"""
import sqlite3
from datetime import date

from nucleo import operacao
from nucleo.ofertas_rota_enviada import ID_BASE

PILOTO = {28438}   # "Hugo Maçol Sousa (TESTE)"
BENEFICIOS = "Pedágio e descarga reembolsados mediante comprovante, quando houver."
TIPO_VEICULO_SEM_CADASTRO = "FIORINO"   # o usuário de teste não tem veículo cadastrado


DIAS_PAGAMENTO = (11, 26)
_SEMANA = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


def proximo_pagamento(referencia: date) -> date:
    """Próximo dia 11 ou 26 depois de `referencia` (a data da rota); se não for dia útil, o próximo dia útil (Hugo, 23/12)."""
    from regras import feriados
    candidatos = []
    ano, mes = referencia.year, referencia.month
    for _ in range(3):
        for dia in DIAS_PAGAMENTO:
            candidatos.append(feriados.rolar_para_dia_util(date(ano, mes, dia)))
        ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
    return min(c for c in candidatos if c > referencia)


def texto_pagamento(data_alvo: str) -> str | None:
    try:
        d = proximo_pagamento(date.fromisoformat(data_alvo))
    except (TypeError, ValueError):
        return None
    return f"{_SEMANA[d.weekday()]}, {d:%d/%m}"


def piloto(agent_id) -> bool:
    return agent_id in PILOTO


def _tipo_veiculo(conn: sqlite3.Connection, agent_id: int, da_rota: str | None) -> str:
    m = conn.execute("SELECT tipo_veiculo FROM motoristas WHERE agent_id = ?", (agent_id,)).fetchone()
    return (m["tipo_veiculo"] if m and m["tipo_veiculo"] else None) or da_rota or TIPO_VEICULO_SEM_CADASTRO


def _valor(conn: sqlite3.Connection, rota: dict, paradas: list[dict], tipo_veiculo: str) -> float | None:
    from regras import km_cobrado, tarifa_motorista
    km = km_cobrado.calcular_km_cobrado(rota, paradas).km
    r = tarifa_motorista.calcular_valor_rota(tipo_veiculo, km, tarifa_motorista.carregar_tarifas(conn))
    return r.valor_total if r else None


def _paradas_rascunho(conn: sqlite3.Connection, rascunho_id: int) -> list[dict]:
    return [dict(p) for p in conn.execute(
        "SELECT ordem, codigo, endereco, latitude, longitude, volume_caixas FROM rascunhos_parada "
        "WHERE rascunho_id = ? ORDER BY ordem", (rascunho_id,))]


def _paradas_rota(conn: sqlite3.Connection, rota_id: int) -> list[dict]:
    from nucleo import banco
    return [dict(p) for p in conn.execute(
        "SELECT ordem, codigo, endereco, latitude, longitude FROM nucleo_paradas WHERE rota_id = ? AND situacao != ? ORDER BY ordem",
        (rota_id, banco.PARADA_CANCELADA))]


def detalhe(conn: sqlite3.Connection, agent_id: int | None, oferta_id: int) -> dict | None:
    """None = não é piloto, a oferta não é dele ou sumiu (a API responde 404 sem dizer qual)."""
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
        saida = (rota.get("start_at") or "")[11:16] or None
    else:
        linha = conn.execute("SELECT * FROM rascunhos_rota WHERE id = ?", (oferta_id,)).fetchone()
        if linha is None:
            return None
        rota, paradas = dict(linha), _paradas_rascunho(conn, oferta_id)
        saida = (rota.get("start_at") or "")[11:16] or None
    valor = _valor(conn, rota, paradas, _tipo_veiculo(conn, agent_id, rota.get("tipo_veiculo")))
    return {
        "rascunho_id": oferta_id, "data_alvo": oferta["data_alvo"], "saida": saida,
        "resumo": oferta.get("resumo") or {}, "valor_aproximado": valor, "beneficios": BENEFICIOS, "pagamento": texto_pagamento(oferta["data_alvo"]),
        "paradas": [{"ordem": p["ordem"], "codigo": p.get("codigo"), "endereco": p.get("endereco"),
                     "latitude": p.get("latitude"), "longitude": p.get("longitude")} for p in paradas],
    }

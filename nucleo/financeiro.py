# -*- coding: utf-8 -*-
"""
nucleo/financeiro.py

Extrato do motorista sobre nucleo_rotas + regras/tarifa_motorista.py --
Fase A (o app consome isso na Fase B via GET /financeiro).

Km cobrado por rota: regras/km_cobrado.py (decisão do Hugo, 11/09):
`km_real` do GPS quando existir, senão `km_estimado` do rascunho; a volta
ao CD só conta com insucesso/parcial ou parada fora da Grande SP. A fonte
e o motivo vão em cada linha (`km_fonte`, `km_detalhe`) -- o motorista e
o Hugo sempre sabem se o valor é provisório.

Pedágio (Hugo, 11/09): reembolsado À PARTE. Só o que foi APROVADO no
painel entra no total (`pedagio_aprovado`); o informado e ainda pendente
aparece separado (`pedagio_pendente`) pra o motorista acompanhar.

Tarifa é do carro DA ROTA (Hugo, 30/12, vale também pro histórico; ver
`carro_pago`): o escolhido em "Divulgar em grupos", senão o tipo da rota.
Rota sem carro definido paga o veículo do motorista
(`tipo_veiculo_motorista`, coluna TIPO_VEICULO da planilha /
motoristas.tipo_veiculo, quem chama resolve e passa), exceto se ele a pegou
por uma oferta: aí é Fiorino, como a oferta mostrou. Rota cancelada não
entra. Tipo sem tarifa (3/4, Truck): linha entra com valor None e
`sem_tarifa=True`, o total ignora e o extrato avisa "a definir".
Insucesso NÃO desconta (rota paga integral); reentrega (-R) é parada
normal da rota em que foi roteirizada.

Valor combinado (Hugo, 11/11): `nucleo_rotas.valor_combinado` preenchido
vale no lugar do cálculo por tarifa/km (inclusive pra tipo sem tarifa);
a linha sai com `valor_combinado=True` e o motivo. Pedágio aprovado
continua somando à parte. Grava por `gravar_valor_combinado` / CLI (da
raiz do repo):
    venv/bin/python -m nucleo.financeiro --rota 1336 --valor 630 --motivo "..."
    venv/bin/python -m nucleo.financeiro --rota 1336 --limpar
"""
import sqlite3
from collections import defaultdict
from datetime import date

from nucleo import banco, rotas as nucleo_rotas
from regras import km_cobrado, tarifa_motorista


def _paradas_para_km(conn: sqlite3.Connection, rota_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT situacao, latitude, longitude FROM nucleo_paradas WHERE rota_id = ? AND situacao != ? ORDER BY ordem",
        (rota_id, banco.PARADA_CANCELADA),
    ).fetchall()]


def _pedagios_da_rota(conn: sqlite3.Connection, rota_id: int) -> dict:
    aprovado = pendente = rejeitado = 0.0
    n = 0
    for r in conn.execute("SELECT status, valor_informado, valor_aprovado FROM nucleo_pedagios WHERE rota_id = ?", (rota_id,)):
        if r["status"] in (banco.PEDAGIO_CANCELADO, banco.PEDAGIO_RECEBENDO):
            continue    # desistiu, ou ainda faltam fotos chegarem (despesa somada): não conta nem como pendente
        n += 1
        if r["status"] == banco.PEDAGIO_APROVADO:
            aprovado += float(r["valor_aprovado"] if r["valor_aprovado"] is not None else r["valor_informado"])
        elif r["status"] == banco.PEDAGIO_REJEITADO:
            rejeitado += float(r["valor_informado"])
        else:
            pendente += float(r["valor_informado"])
    return {"pedagio_aprovado": round(aprovado, 2), "pedagio_pendente": round(pendente, 2),
            "pedagio_rejeitado": round(rejeitado, 2), "pedagios": n}


def _tem_tabela(conn: sqlite3.Connection, nome: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (nome,)).fetchone() is not None


def carro_pago(conn: sqlite3.Connection, rota: dict, tipo_veiculo_motorista: str | None) -> str | None:
    """Tipo de veículo que entra na tarifa da rota (regra no topo do módulo)."""
    from nucleo import divulgacao_rota
    tipo, pela_oferta, agent = rota.get("tipo_veiculo"), False, rota.get("agent_id")
    rascunho = None
    if rota.get("vuupt_route_id") and _tem_tabela(conn, "rascunhos_rota"):
        rascunho = conn.execute("SELECT id, tipo_veiculo FROM rascunhos_rota WHERE vuupt_route_id = ? ORDER BY id DESC LIMIT 1",
                                (rota["vuupt_route_id"],)).fetchone()
    if rascunho:
        tipo = divulgacao_rota.carro_escolhido(conn, rascunho["id"]) or tipo or rascunho["tipo_veiculo"]
        if _tem_tabela(conn, "ofertas_rota"):
            pela_oferta = conn.execute("SELECT 1 FROM ofertas_rota WHERE rascunho_id = ? AND escolhido_por = ?",
                                       (rascunho["id"], agent)).fetchone() is not None
    if not pela_oferta and _tem_tabela(conn, "nucleo_ofertas_rota"):      # rota já enviada, ofertada a outro
        pela_oferta = conn.execute("SELECT 1 FROM nucleo_ofertas_rota WHERE rota_id = ? AND escolhido_por = ?",
                                   (rota.get("id"), agent)).fetchone() is not None
    return tipo or ("FIORINO" if pela_oferta else tipo_veiculo_motorista)


def linha_extrato(rota: dict, tipo_veiculo_motorista: str | None,
                  tarifas: dict[str, tarifa_motorista.Tarifa] | None = None,
                  paradas: list[dict] | None = None, pedagios: dict | None = None,
                  tipo_pago: str | None = None) -> dict:
    kmc = km_cobrado.calcular_km_cobrado(rota, paradas or [])
    tipo_pago = tipo_pago or rota.get("tipo_veiculo") or tipo_veiculo_motorista
    resultado = tarifa_motorista.calcular_valor_rota(tipo_pago, kmc.km, tarifas)
    ped = pedagios or {"pedagio_aprovado": 0.0, "pedagio_pendente": 0.0, "pedagio_rejeitado": 0.0, "pedagios": 0}
    linha = {
        "rota_id": rota.get("id"), "data_rota": rota.get("data_rota"), "nome": rota.get("nome"),
        "provedor": rota.get("provedor"), "status": rota.get("status"),
        "total_paradas": rota.get("total_paradas"), "entregues": rota.get("entregues"),
        "insucessos": rota.get("insucessos"),
        "km": kmc.km, "km_fonte": kmc.fonte, "km_provisorio": kmc.provisorio,
        "km_detalhe": kmc.como_dict(),
        "tipo_veiculo_motorista": tipo_veiculo_motorista,
        "tipo_veiculo_pago": tipo_pago,
        "sem_tarifa": resultado is None,
        "valor": None, "detalhe_tarifa": None,
        "valor_combinado": False, "valor_combinado_motivo": None,
        **ped,
        "valor_com_pedagio": None,
    }
    combinado = rota.get("valor_combinado")
    if combinado is not None:
        linha["sem_tarifa"] = False
        linha["valor"] = round(float(combinado), 2)
        linha["valor_combinado"] = True
        linha["valor_combinado_motivo"] = rota.get("valor_combinado_motivo")
        linha["valor_com_pedagio"] = round(linha["valor"] + ped["pedagio_aprovado"], 2)
    elif resultado is not None:
        linha["valor"] = resultado.valor_total
        linha["detalhe_tarifa"] = resultado.como_dict()
        linha["valor_com_pedagio"] = round(resultado.valor_total + ped["pedagio_aprovado"], 2)
    return linha


def gravar_valor_combinado(rota_id: int, valor: float | None, motivo: str | None,
                           conn: sqlite3.Connection | None = None) -> None:
    """Grava (ou limpa, com valor None) o valor combinado da rota. Valor
    exige motivo: é o registro de quem acertou e por quê."""
    if valor is not None and not (motivo or "").strip():
        raise ValueError("valor combinado exige motivo")
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        cur = conn.execute(
            "UPDATE nucleo_rotas SET valor_combinado = ?, valor_combinado_motivo = ? WHERE id = ?",
            (None if valor is None else round(float(valor), 2),
             None if valor is None else motivo.strip(), rota_id))
        if cur.rowcount != 1:
            raise ValueError(f"rota {rota_id} nao existe no nucleo")
        conn.commit()
    finally:
        if fechar:
            conn.close()


def extrato_motorista(agent_id: int, data_ini: date | str, data_fim: date | str,
                      tipo_veiculo_motorista: str | None,
                      conn: sqlite3.Connection | None = None) -> dict:
    """Linhas por rota + totais por dia + total do período (rotas +
    pedágio aprovado)."""
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        tarifas = tarifa_motorista.carregar_tarifas(conn)
        rotas = [r for r in nucleo_rotas.listar_rotas_motorista(agent_id, data_ini, data_fim, conn=conn)
                 if r.get("status") != banco.ROTA_CANCELADA]
        linhas = [
            linha_extrato(r, tipo_veiculo_motorista, tarifas, _paradas_para_km(conn, r["id"]), _pedagios_da_rota(conn, r["id"]),
                          carro_pago(conn, r, tipo_veiculo_motorista))
            for r in rotas
        ]
    finally:
        if fechar:
            conn.close()

    por_dia: dict[str, dict] = defaultdict(lambda: {
        "rotas": 0, "valor": 0.0, "km": 0.0, "sem_tarifa": 0, "provisorio": False,
        "pedagio_aprovado": 0.0, "pedagio_pendente": 0.0,
    })
    total_rotas = 0.0
    total_pedagio = 0.0
    pedagio_pendente = 0.0
    sem_tarifa = 0
    provisorio = False
    for l in linhas:
        d = por_dia[l["data_rota"]]
        d["rotas"] += 1
        d["km"] += l["km"] or 0.0
        d["pedagio_aprovado"] = round(d["pedagio_aprovado"] + l["pedagio_aprovado"], 2)
        d["pedagio_pendente"] = round(d["pedagio_pendente"] + l["pedagio_pendente"], 2)
        total_pedagio = round(total_pedagio + l["pedagio_aprovado"], 2)
        pedagio_pendente = round(pedagio_pendente + l["pedagio_pendente"], 2)
        if l["valor"] is None:
            d["sem_tarifa"] += 1
            sem_tarifa += 1
        else:
            d["valor"] = round(d["valor"] + l["valor"], 2)
            total_rotas = round(total_rotas + l["valor"], 2)
        if l["km_provisorio"]:
            d["provisorio"] = True
            provisorio = True
    for d in por_dia.values():
        # valor do dia = rotas + pedágio aprovado (o que o motorista recebe)
        d["valor"] = round(d["valor"] + d["pedagio_aprovado"], 2)

    return {
        "agent_id": agent_id,
        "periodo": {"inicio": str(data_ini), "fim": str(data_fim)},
        "tipo_veiculo_motorista": tipo_veiculo_motorista,
        "linhas": linhas,
        "por_dia": [{"data": k, **v} for k, v in sorted(por_dia.items())],
        "total": round(total_rotas + total_pedagio, 2),
        "total_rotas": total_rotas,
        "total_pedagio": total_pedagio,
        "pedagio_pendente": pedagio_pendente,
        "rotas_sem_tarifa": sem_tarifa,
        "valores_provisorios": provisorio,
    }


def fechamento_periodo(data_ini: date | str, data_fim: date | str,
                       tipo_por_agent: dict[int, str | None],
                       conn: sqlite3.Connection | None = None) -> list[dict]:
    """Um extrato por motorista que teve rota no período (visão do
    Hugo/painel). `tipo_por_agent` vem do CatalogoMotoristas."""
    ini = data_ini.isoformat() if isinstance(data_ini, date) else str(data_ini)
    fim = data_fim.isoformat() if isinstance(data_fim, date) else str(data_fim)
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        agentes = [r[0] for r in conn.execute("""
            SELECT DISTINCT agent_id FROM nucleo_rotas
            WHERE agent_id IS NOT NULL AND data_rota BETWEEN ? AND ? AND status != ?
            ORDER BY agent_id
        """, (ini, fim, banco.ROTA_CANCELADA)).fetchall()]
        return [extrato_motorista(a, ini, fim, tipo_por_agent.get(a), conn=conn) for a in agentes]
    finally:
        if fechar:
            conn.close()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Valor combinado da rota no extrato do motorista")
    ap.add_argument("--rota", type=int, required=True, help="id da rota no nucleo (nucleo_rotas.id)")
    grupo = ap.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--valor", type=float)
    grupo.add_argument("--limpar", action="store_true")
    ap.add_argument("--motivo")
    a = ap.parse_args()
    gravar_valor_combinado(a.rota, None if a.limpar else a.valor, a.motivo)
    print("rota", a.rota, "valor combinado:", "limpo" if a.limpar else a.valor)

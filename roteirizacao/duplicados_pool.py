# -*- coding: utf-8 -*-
"""
duplicados_pool.py

Mesmo pedido mais de uma vez (original e reentregas -R1, -R2) com alguma copia
no pool. So classifica: nao cancela nada.

Reentrega depois de insucesso e o fluxo normal. SUSPEITO e quando outra copia
do mesmo pedido ainda vale: entregue, em rota, para retirada ou tambem no pool.
"""
from nucleo import em_rota
from nucleo.normalizacao import normalizar_codigo
from roteirizacao.conferir_pool import codigo_base

_VALE = {"ABERTO", "EM_ROTA", "ENTREGUE", "RETIRADA"}


def verificar(conn, pool: list[dict]) -> list[dict]:
    """Grupos (ver agrupar) dos pedidos da coluna do pool. As outras copias vem
    do nucleo: nucleo_pedidos (estado atual por codigo) e nucleo_servicos
    (mesmo codigo em outro servico). `pool`: itens da tela do Planejamento."""
    ids_no_pool = {p["service_id"] for p in pool}
    bases = {b for p in pool if (b := codigo_base(p.get("codigo")))}
    em_rota_ids = em_rota.service_ids_em_rota(conn)
    por_servico: dict[int, dict] = {}

    def juntar(codigo, service_id, situacao, **dados):
        if service_id is None or service_id in por_servico or codigo_base(codigo) not in bases:
            return
        if situacao == "ABERTO" and service_id in em_rota_ids:
            situacao = "EM_ROTA"
        por_servico[service_id] = {"codigo": normalizar_codigo(codigo), "service_id": service_id,
                                   "situacao": situacao, **dados}

    linhas = conn.execute(
        "SELECT codigo, vuupt_service_id, id_pool, status, remetente_nome, destinatario_nome, "
        "agendamento_inicio FROM nucleo_pedidos WHERE excluido_em IS NULL AND tipo = 'delivery'")
    for r in linhas:
        sid = r["vuupt_service_id"]
        if sid is None and r["id_pool"] is not None:
            sid = -r["id_pool"]   # pedido sem servico na Vuupt (nucleo.pedidos.id_sintetico)
        juntar(r["codigo"], sid, r["status"], remetente=r["remetente_nome"],
               destinatario=r["destinatario_nome"], agendado_para=(r["agendamento_inicio"] or "")[:10] or None)
    for r in conn.execute("SELECT codigo, vuupt_service_id, status FROM nucleo_servicos WHERE excluido_em IS NULL"):
        juntar(r["codigo"], r["vuupt_service_id"], r["status"])
    for p in pool:   # o que o nucleo ainda nao espelhou
        juntar(p.get("codigo"), p["service_id"], "ABERTO", remetente=p.get("remetente_nome"),
               destinatario=p.get("destinatario_nome"), agendado_para=p.get("agendado_para"))
    return agrupar(list(por_servico.values()), ids_no_pool)


def agrupar(copias: list[dict], ids_no_pool: set[int]) -> list[dict]:
    """`copias`: {codigo, service_id, situacao (status do nucleo)}, uma por
    servico. Devolve os grupos com 2+ copias nao canceladas e ao menos uma no
    pool, suspeitos primeiro."""
    por_base: dict[str, list[dict]] = {}
    for c in copias:
        base = codigo_base(c.get("codigo"))
        if base and c.get("situacao") != "CANCELADO":
            por_base.setdefault(base, []).append({**c, "no_pool": c["service_id"] in ids_no_pool})

    grupos = []
    for base, lista in por_base.items():
        no_pool = [c for c in lista if c["no_pool"]]
        if len(lista) < 2 or not no_pool:
            continue
        suspeito = len(no_pool) > 1 or any(not c["no_pool"] and c["situacao"] in _VALE for c in lista)
        grupos.append({"base": base, "suspeito": suspeito,
                       "copias": sorted(lista, key=lambda c: (c["codigo"].lstrip("#"), c["service_id"]))})
    return sorted(grupos, key=lambda g: (not g["suspeito"], g["base"]))

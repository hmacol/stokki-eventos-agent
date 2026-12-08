# -*- coding: utf-8 -*-
"""
Peso por pedido e por SKU, pro embarcador ver no portal (08/12/2026).

O peso vem das caixas pesadas na entrada (wms_caixas.peso_kg) e so aparece DEPOIS que a caixa foi
bipada na conferencia de saida (etapa CONFERIDA ou EXPEDIDA do item de separacao): antes disso o
pedido ainda pode trocar de caixa. Caixa cancelada, caixa sem peso e parte de caixa (caixa_inteira=0)
nao entram. Leitura somente (SQL), no mesmo padrao de lotes_cliente: o portal nao chama o WMS.
"""
from nucleo.normalizacao import normalizar_codigo

_TABELAS = ("wms_pedidos", "wms_separacao_itens", "wms_caixas", "wms_produtos")


def _tem_tabelas(conn) -> bool:
    achadas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return all(t in achadas for t in _TABELAS)


def pesos_por_pedido(conn, codigos) -> dict:
    """{codigo_normalizado: {"total_kg": x, "itens": [{"sku", "descricao", "caixas", "peso_kg"}]}}
    so dos codigos pedidos que tem caixa pesada ja conferida; os demais ficam de fora."""
    pedidos = {c for c in (normalizar_codigo(x) for x in (codigos or [])) if c}
    if not pedidos or not _tem_tabelas(conn):
        return {}
    marcas = ",".join("?" * len(pedidos))
    linhas = conn.execute(
        f"SELECT p.codigo_ps AS codigo, pr.sku AS sku, pr.descricao AS descricao, "
        f"COUNT(*) AS caixas, SUM(c.peso_kg) AS peso "
        f"FROM wms_separacao_itens si "
        f"JOIN wms_pedidos p ON p.id = si.pedido_id "
        f"JOIN wms_caixas c ON c.serial = si.serial "
        f"JOIN wms_produtos pr ON pr.id = si.produto_id "
        f"WHERE UPPER(LTRIM(p.codigo_ps, '#')) IN ({marcas}) AND si.caixa_inteira = 1 "
        f"AND si.etapa IN ('CONFERIDA', 'EXPEDIDA') AND c.peso_kg IS NOT NULL AND c.situacao != 'CANCELADA' "
        f"GROUP BY p.codigo_ps, pr.sku, pr.descricao ORDER BY p.codigo_ps, pr.sku",
        sorted(pedidos)).fetchall()
    saida: dict = {}
    for r in linhas:
        cod = normalizar_codigo(r["codigo"])
        item = {"sku": r["sku"], "descricao": r["descricao"], "caixas": int(r["caixas"]),
                "peso_kg": round(float(r["peso"]), 3)}
        d = saida.setdefault(cod, {"total_kg": 0.0, "itens": []})
        d["itens"].append(item)
        d["total_kg"] = round(d["total_kg"] + item["peso_kg"], 3)
    return saida

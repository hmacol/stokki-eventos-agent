# -*- coding: utf-8 -*-
"""
torre_comparar_fontes.py

Sombra da Torre de Controle: o que a Torre mostraria lendo a Vuupt x lendo o núcleo
(torre.fonte_dados, nucleo/rotas_torre.py). Só leitura dos dois lados; a Vuupt é lida pelas mesmas funções da Torre. Rodar alguns dias
antes de ligar a chave; sai 2 se achar divergência.

    cd painel_agentes
    py -3.11 torre_comparar_fontes.py            (janela da Torre: 14 dias até hoje)
    py -3.11 torre_comparar_fontes.py --dias 3

Compara: rotas (não canceladas) de cada lado, situação de cada pedido como a Torre vê
(entregue / insucesso / em rota / pendente / cancelado), tendência de 7 dias úteis e KPIs da semana.
"""
import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import torre_controle as tc  # noqa: E402
from mapa_util import extrair_servicos_da_rota  # noqa: E402
from nucleo import rotas_torre  # noqa: E402
from nucleo.normalizacao import janela_utc_do_dia, normalizar_codigo  # noqa: E402

KPIS = ("entregues", "insucessos", "total_paradas", "rotas_total", "rotas_concluidas", "motoristas_distintos")


def _situacao(s: dict) -> str:
    """Mesma leitura de torre_controle._montar_card_rota."""
    status = s.get("status")
    if status == "canceled":
        return "cancelado"
    if status == "done":
        return "insucesso" if s.get("status_done") == "failed" else "entregue"
    return "em_rota" if status == "on_route" else "pendente"


def _pedidos(rotas: list[dict]) -> dict[int, tuple]:
    """service_id -> (rota, código, situação), só de rota não cancelada."""
    saida = {}
    for r in rotas:
        if r.get("status") == "canceled":
            continue
        for s in extrair_servicos_da_rota(r):
            saida[s.get("id")] = (r.get("id"), normalizar_codigo(s.get("code")), _situacao(s))
    return saida


def comparar(hoje: date, dias: int) -> list[str]:
    config = tc._carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    inicio, _ = janela_utc_do_dia(hoje - timedelta(days=dias))
    _, fim = janela_utc_do_dia(hoje)
    vuupt = tc.listar_rotas(token, include=["services"], filtro=[
        {"field": "start_at", "operator": "gte", "value": inicio},
        {"field": "start_at", "operator": "lt", "value": fim}])
    nucleo = rotas_torre.rotas_periodo(hoje - timedelta(days=dias), hoje)
    achados = []

    ids_v = {r["id"] for r in vuupt if r.get("status") != "canceled"}
    ids_n = {r["id"] for r in nucleo if r.get("status") != "canceled"}
    for rid in sorted(ids_v - ids_n):
        achados.append(f"rota {rid} so na Vuupt")
    for rid in sorted(ids_n - ids_v):
        achados.append(f"rota {rid} so no nucleo")

    pv, pn = _pedidos(vuupt), _pedidos(nucleo)
    for sid in sorted(set(pv) | set(pn), key=lambda x: (x is None, x)):
        a, b = pv.get(sid), pn.get(sid)
        if a is None or b is None:
            lado, (rid, cod, sit) = ("nucleo", b) if a is None else ("Vuupt", a)
            achados.append(f"{cod} (servico {sid}, rota {rid}, {sit}) so na {lado}")
        elif a != b:
            achados.append(f"{a[1]} (servico {sid}): Vuupt {a[2]} na rota {a[0]} x nucleo {b[2]} na rota {b[0]}")

    # A Vuupt conta o dia em UTC (21h-21h aqui); a Torre pelo núcleo conta o dia local. Pra comparar
    # o dado e não o fuso, o lado do núcleo é recontado na mesma janela da Vuupt.
    cliente = tc.VuuptClient(token)
    tend_v = tc._coletar_tendencia(cliente, hoje)
    dias_tend = [date.fromisoformat(v["data"]) for v in tend_v]
    tend_n = rotas_torre.concluidos_por_dia(dias_tend, deslocamento_horas=3)
    detalhe_n = rotas_torre.concluidos(dias_tend, deslocamento_horas=3)
    for v in tend_v:
        total, falha = tend_n[v["data"]]
        if (v["total"], v["falha"]) == (total, falha):
            continue
        achados.append(f"tendencia {v['rotulo']} (dia UTC): Vuupt {v['total']} ({v['falha']} falha) x "
                       f"nucleo {total} ({falha} falha)")
        # pedido a pedido: quem conta de um lado e não do outro (mesmo filtro da contagem da Vuupt)
        d = date.fromisoformat(v["data"])
        servicos = cliente.listar_servicos([
            {"field": "completed_at", "operator": "gte", "value": d.strftime("%Y-%m-%d")},
            {"field": "completed_at", "operator": "lt", "value": (d + timedelta(days=1)).strftime("%Y-%m-%d")}],
            per_page=20)   # pagina de 100 com esse filtro passa dos 30 s na Vuupt (05/12)
        lado_v = {s.get("id"): (s.get("status_done") == "failed", s.get("code")) for s in servicos}
        lado_n = {k: (f, c) for k, (dia, f, c) in detalhe_n.items() if dia == v["data"]}
        for sid in sorted(set(lado_v) - set(lado_n), key=str):
            achados.append(f"    {lado_v[sid][1]} (servico {sid}) conta so na Vuupt"
                           f"{' (falha)' if lado_v[sid][0] else ''}")
        for sid in sorted(set(lado_n) - set(lado_v), key=str):
            achados.append(f"    {lado_n[sid][1]} (servico {sid}) conta so no nucleo"
                           f"{' (falha)' if lado_n[sid][0] else ''}")
        for sid in sorted(set(lado_v) & set(lado_n), key=str):
            if lado_v[sid][0] != lado_n[sid][0]:
                achados.append(f"    {lado_v[sid][1]} (servico {sid}): Vuupt {'falha' if lado_v[sid][0] else 'sucesso'}"
                               f" x nucleo {'falha' if lado_n[sid][0] else 'sucesso'}")

    semana_ini = tc._inicio_semana(hoje)
    kv = tc._estatisticas_periodo([r for r in vuupt if tc._data_local_da_rota(r, hoje) >= semana_ini])
    kn = tc._estatisticas_periodo(rotas_torre.rotas_periodo(semana_ini, hoje))
    for chave in KPIS:
        if kv[chave] != kn[chave]:
            achados.append(f"KPI semana {chave}: Vuupt {kv[chave]} x nucleo {kn[chave]}")
    print(f"Janela {hoje - timedelta(days=dias):%d/%m} a {hoje:%d/%m}: rotas Vuupt {len(ids_v)} x nucleo {len(ids_n)}, "
          f"pedidos Vuupt {len(pv)} x nucleo {len(pn)}")
    return achados


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dias", type=int, default=tc.DIAS_JANELA_TORRE, help="dias pra tras (padrao: janela da Torre)")
    ap.add_argument("--exemplos", type=int, default=30, help="quantas divergencias listar")
    a = ap.parse_args(argv)
    achados = comparar(date.today(), a.dias)
    if not achados:
        print("0 divergencias")
        return 0
    print(f"{len(achados)} divergencia(s):")
    for linha in achados[:a.exemplos]:
        print("  " + linha)
    if len(achados) > a.exemplos:
        print(f"  ... e mais {len(achados) - a.exemplos}")
    return 2


if __name__ == "__main__":
    sys.exit(main())

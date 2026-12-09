# -*- coding: utf-8 -*-
"""
encerrar_retornos_antigos.py

Baixa administrativa dos retornos que sairam da janela da tela /retornos (7 dias)
sem nunca serem recebidos, mas cujo pedido foi ENTREGUE depois em reentrega
(a mercadoria nao ficou perdida). Nao cria descarga, foto nem assinatura:
grava em retornos_encerrados e o retorno sai da lista e da cobranca das 07h.
Os que NAO foram entregues depois ficam como estao (conferir com o galpao).

    venv/bin/python encerrar_retornos_antigos.py            # so lista (padrao)
    venv/bin/python encerrar_retornos_antigos.py --aplicar  # grava
"""
import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

_RAIZ = Path(__file__).parent
for _p in (_RAIZ, _RAIZ / "painel_agentes"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import retornos  # noqa: E402

MOTIVO = "Entregue depois em reentrega (encerrado sem recebimento)"
USUARIO = "encerrar_retornos_antigos"

_SQL_ENTREGUE_DEPOIS = """
    SELECT 1 FROM nucleo_paradas q
    WHERE q.id > ? AND q.situacao = 'ENTREGUE' AND (q.codigo = ? OR q.codigo LIKE ? || '-R%')
"""


def _raiz(codigo: str) -> str:
    return codigo.split("-R")[0] if codigo else ""


def candidatos(conn, hoje: date) -> list[dict]:
    """Retornos antigos (fora da janela), nao recebidos, nao encerrados, que viraram entrega."""
    corte = (hoje - timedelta(days=retornos.JANELA_DIAS)).isoformat()
    ids_nc = retornos._ids_nao_coletado(conn)
    nomes = retornos._nomes_agentes(conn)
    rows = conn.execute(retornos._SQL_RETORNOS + " AND rr.id IS NULL AND pr.id IS NULL"
                        " AND p.id NOT IN (SELECT parada_id FROM retornos_encerrados)").fetchall()
    saida = []
    for r in rows:
        if not r["dia_insucesso"] or not (retornos.inicio(conn) <= r["dia_insucesso"] < corte):
            continue
        if retornos.eh_nao_coletado(r["failed_reason_id"], r["motivo_id"], r["motivo_texto"], ids_nc):
            continue
        raiz = _raiz(r["codigo"])
        if conn.execute(_SQL_ENTREGUE_DEPOIS, (r["parada_id"], raiz, raiz)).fetchone():
            saida.append(retornos._pedido(r, nomes))
    return saida


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--aplicar", action="store_true", help="grava; sem isso so lista")
    args = ap.parse_args(argv)
    conn = retornos.conectar()
    try:
        lista = candidatos(conn, date.today())
        for p in sorted(lista, key=lambda p: (p["dia_insucesso"], p["codigo"] or "")):
            print(f"{p['dia_insucesso']}  {p['codigo']:<14} {p['motorista_nome'][:28]:<28} {p['motivo']}")
        if not args.aplicar:
            print(f"[SO LISTA] {len(lista)} retorno(s) seriam encerrados. Use --aplicar para gravar.")
            return 0
        n = retornos.encerrar_sem_recebimento(conn, [(p["parada_id"], p["codigo"]) for p in lista], MOTIVO, USUARIO)
        print(f"{n} retorno(s) encerrado(s).")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

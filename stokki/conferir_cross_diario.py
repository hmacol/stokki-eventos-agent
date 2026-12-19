# -*- coding: utf-8 -*-
"""
stokki/conferir_cross_diario.py -- rotina diaria (18:06, timer stokki-conferir-cross-diario):
leva de "Aberto" a "Aguardando Transportador" os pedidos Cross de TODOS os embarcadores com
fluxo cross no cadastro (interno.fluxos), menos os de EXCLUIDOS (Jersey Vale, 79; Hugo 24/11).

Usa stokki/conferir_cross.py pedido a pedido (entra na fila da conta provider). A guarda
principal e o SKU: so avanca pedido cujo unico item e o XD do embarcador; pedido de
armazenagem (itens reais) de embarcador que tambem tem cross fica como esta. Falha num
pedido nao trava os demais; no fim sai com codigo 1 se algum falhou (OnFailure avisa).

Desde 30/11 a rodada das 19h40 (roteirizacao/rodada_cross_incremento.py) chama rodar() de novo,
pra alcancar o que a importacao criou depois das 18:06, e incrementa as rotas com a selecao.

Pedido que veio por Pedido de Entrada (nucleo/cross_entrada) NUNCA e avancado aqui: quem avanca e
o fluxo da contagem no galpao. Os Cross antigos seguem como sempre.

    venv/bin/python stokki/conferir_cross_diario.py              # so mostra o plano
    venv/bin/python stokki/conferir_cross_diario.py --confirmar
"""
import argparse
import sqlite3
import sys
from pathlib import Path

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import yaml  # noqa: E402

from nucleo import cross_entrada  # noqa: E402
from nucleo.fluxo_embarcador import fluxos_do_embarcador  # noqa: E402
from stokki import conferir_cross as cc  # noqa: E402
from stokki import pedidos as stokki_pedidos  # noqa: E402
from stokki.auth import StokkiSession  # noqa: E402

EXCLUIDOS = {79}          # Jersey Vale Agroindustrial
STATUS_ABERTO = "Open"


def embarcadores_cross() -> list[dict]:
    conn = sqlite3.connect(f"file:{_RAIZ / 'dados' / 'dados.db'}?mode=ro", uri=True)
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT DISTINCT stkkc_id FROM interno WHERE stkkc_id IS NOT NULL AND fluxos LIKE '%cross%' "
            "AND fluxos NOT LIKE '%full_cross%' ORDER BY stkkc_id")]
        return [fluxos_do_embarcador(conn, stkkc=i) for i in ids if i not in EXCLUIDOS]
    finally:
        conn.close()


def rodar(confirmar: bool, sessao=None) -> dict:
    """Avanca os Cross em aberto e devolve {"abertos", "avancados", "falhas", "armazenagem", "via_entrada"} (sem
    `confirmar` nada avanca). "armazenagem" = pedidos de itens reais que a trava de SKU deixou como
    estavam; nao contam como falha. A rodada das 19h40 (roteirizacao/rodada_cross_incremento.py) usa
    a contagem. "via_entrada" = pedidos pulados por terem vindo de Pedido de Entrada (contam em abertos)."""
    if sessao is None:
        config = yaml.safe_load((_RAIZ / "config.yaml").read_text(encoding="utf-8")) or {}
        sessao = StokkiSession(config)
    abertos = avancados = falhas = armazenagem = via_entrada = 0
    ids_via_entrada = cross_entrada.carregar_ids_stokki_via_entrada()
    for emb in embarcadores_cross():
        if not emb["codigo_xd"]:
            print(f"-- {emb['apelido']} (stkkc {emb['stkkc']}): sem XD ({emb['erro_xd']}) -- pulado")
            continue
        linhas = list(stokki_pedidos.iterar_todos_pedidos(sessao, status=STATUS_ABERTO, cliente=str(emb["stkkc"])))
        pids = sorted(i for i in (stokki_pedidos.extrair_id_da_linha(l) for l in linhas) if i)
        print(f"-- {emb['apelido']} (stkkc {emb['stkkc']}, XD {emb['codigo_xd']}): {len(pids)} aberto(s)")
        # sem texto de cliente na guarda: o SKU XD do embarcador e a trava
        cc.PERFIL.update(sku=emb["codigo_xd"], linha="", conferencia="")
        abertos += len(pids)
        for pid in pids:
            if pid in ids_via_entrada:
                print(f"   pulado: Cross via Pedido de Entrada ({pid})")
                via_entrada += 1
                continue
            codigo = cc.executar([pid], confirmar)
            if codigo == cc.SEM_XD:
                armazenagem += 1   # pedido de armazenagem: fica como esta, nao e falha (01/12)
            elif codigo != 0:
                falhas += 1
            elif confirmar:
                avancados += 1
    extra = f", {via_entrada} via Pedido de Entrada (nao avancado(s))" if via_entrada else ""
    print(f"fim: {falhas} pedido(s) com falha, {armazenagem} de armazenagem deixado(s) como esta(o){extra}")
    return {"abertos": abertos, "avancados": avancados, "falhas": falhas, "armazenagem": armazenagem,
            "via_entrada": via_entrada}


def main() -> int:
    ap = argparse.ArgumentParser(description="Cross diario: Aberto -> Aguardando Transportador.")
    ap.add_argument("--confirmar", action="store_true", help="executa (sem isso so lista)")
    a = ap.parse_args()
    return 1 if rodar(a.confirmar)["falhas"] else 0


if __name__ == "__main__":
    sys.exit(main())

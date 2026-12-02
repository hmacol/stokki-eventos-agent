# -*- coding: utf-8 -*-
"""
nucleo/em_rota.py

"Este pedido já está numa rota?" respondido pelo que NÓS gravamos, e não pelo status do serviço na
Vuupt (etapa 1 de docs/referencias/2026-12-01-mapa-leituras-vuupt.md).

Por que existe: rota enviada sem motorista aceito deixa o serviço `not_assigned` na Vuupt. Quem lia
"not_assigned = pedido livre" tratava como pool um pedido que já estava em rota -- em 01/12/2026 a
geração das 16h replanejou 103 pedidos de 11 rotas enviadas.

Evidência nossa, sempre de rota de HOJE em diante (rota de dia passado que não rodou não segura o
pedido: ele volta ao pool como sempre voltou):
  - parada de rascunho ENVIADO (rascunhos_parada / rascunhos_rota), gravada no envio;
  - parada viva de rota do núcleo (nucleo_paradas / nucleo_rotas), gravada no envio e mantida pelo app.

O id pode ser o sintético negativo do pedido sem serviço (fonte stokki): é o mesmo que vai na parada.
"""
import sqlite3
from datetime import date

from nucleo import banco

_RASCUNHO_ENVIADO = "ENVIADO"   # rascunhos_rota.STATUS_ENVIADO (painel_agentes; não importado de propósito)


def _dia(hoje: date | str | None) -> str:
    if hoje is None:
        return date.today().isoformat()
    return hoje if isinstance(hoje, str) else hoje.isoformat()


def service_ids_em_rota(conn: sqlite3.Connection, hoje: date | str | None = None) -> set[int]:
    """Ids de serviço (ou sintéticos) que estão em rota de hoje em diante, segundo o nosso banco."""
    dia = _dia(hoje)
    ids: set[int] = set()
    try:
        ids.update(r[0] for r in conn.execute(
            "SELECT p.service_id FROM rascunhos_parada p JOIN rascunhos_rota r ON r.id = p.rascunho_id "
            "WHERE r.status = ? AND r.data_alvo >= ? AND p.service_id IS NOT NULL", (_RASCUNHO_ENVIADO, dia)))
    except sqlite3.OperationalError:
        pass   # banco sem as tabelas de rascunho (testes do núcleo, banco novo)
    ids.update(r[0] for r in conn.execute(
        "SELECT p.service_id FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id "
        "WHERE r.data_rota >= ? AND r.status != ? AND p.situacao != ? AND p.service_id IS NOT NULL",
        (dia, banco.ROTA_CANCELADA, banco.PARADA_CANCELADA)))
    return ids


def rota_segura_o_pedido(conn: sqlite3.Connection, vuupt_route_id, hoje: date | str | None = None) -> bool:
    """A rota em que o serviço está ainda segura o pedido fora do pool? Não, se nós sabemos que ela
    foi cancelada ou é de dia passado. Rota que ainda não conhecemos conta como sim: o espelho de
    rotas a traz em até 30 min, e errar pro lado de "em rota" não replaneja pedido de ninguém."""
    if not vuupt_route_id:
        return False
    dia = _dia(hoje)
    rota = conn.execute("SELECT data_rota, status FROM nucleo_rotas WHERE vuupt_route_id = ?",
                        (vuupt_route_id,)).fetchone()
    if rota is not None:
        return rota[1] != banco.ROTA_CANCELADA and (rota[0] or dia) >= dia
    try:
        rascunho = conn.execute("SELECT data_alvo, status FROM rascunhos_rota WHERE vuupt_route_id = ? "
                                "ORDER BY id DESC LIMIT 1", (vuupt_route_id,)).fetchone()
    except sqlite3.OperationalError:
        rascunho = None
    if rascunho is not None:
        return rascunho[1] == _RASCUNHO_ENVIADO and (rascunho[0] or dia) >= dia
    return True

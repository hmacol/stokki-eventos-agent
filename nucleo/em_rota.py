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
import logging
import sqlite3
from datetime import date

from nucleo import banco

logger = logging.getLogger("nucleo.em_rota")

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
    try:
        ids.update(r[0] for r in conn.execute(
            "SELECT p.service_id FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id "
            "WHERE r.data_rota >= ? AND r.status != ? AND p.situacao != ? AND p.service_id IS NOT NULL",
            (dia, banco.ROTA_CANCELADA, banco.PARADA_CANCELADA)))
    except sqlite3.OperationalError:
        pass   # conexão de um banco sem as tabelas do núcleo: sem evidência, não inventa
    return ids


def servico_em_rota(conn: sqlite3.Connection, servico: dict | None, hoje: date | str | None = None) -> bool:
    """Pra quem tem o serviço da Vuupt na mão e ia tratá-lo como "livre no pool" só por estar
    `not_assigned` (etapa 2 do mapa): está em rota se nós temos a parada, ou se o próprio serviço
    traz `route_id` de rota que ainda vale."""
    if not servico:
        return False
    return (servico.get("id") in service_ids_em_rota(conn, hoje)
            or rota_segura_o_pedido(conn, servico.get("route_id"), hoje))


def _somente_leitura() -> sqlite3.Connection:
    """O banco do núcleo aberto só pra leitura e sem migração: a guarda nunca cria nem altera o
    banco de quem a chama (levanta se o arquivo não existe)."""
    return sqlite3.connect(f"file:{banco.DB_PATH.as_posix()}?mode=ro", uri=True, timeout=10)


def livres_agora(servicos: list[dict]) -> list[dict]:
    """De uma lista `not_assigned` lida da Vuupt, só quem NÃO está em rota (uma conexão pra lista
    toda). Sem conseguir ler o nosso banco devolve a lista como veio, com aviso no log."""
    try:
        conn = _somente_leitura()
        try:
            ids = service_ids_em_rota(conn)
            return [s for s in servicos
                    if s.get("id") not in ids and not rota_segura_o_pedido(conn, s.get("route_id"))]
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("em_rota: nao consegui conferir %d servico(s) no nucleo (%s); segue sem a guarda",
                       len(servicos), str(e)[:120])
        return servicos


def servico_em_rota_agora(servico: dict | None) -> bool:
    """servico_em_rota com conexão própria, pra job que não tem o banco do núcleo aberto (pipeline,
    agendamentos, retirada). Nunca levanta: sem conseguir ler o nosso banco, devolve False e o job
    segue como sempre seguiu (com aviso no log). Abre o banco só pra leitura."""
    if not servico:
        return False
    try:
        conn = _somente_leitura()
        try:
            return servico_em_rota(conn, servico)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("em_rota: nao consegui conferir o servico %s no nucleo (%s); segue sem a guarda",
                       servico.get("id"), str(e)[:120])
        return False


_PARADA_NAO_COMECOU = (banco.PARADA_PENDENTE, banco.PARADA_CANCELADA)


def execucao_da_rota(vuupt_route_id) -> dict | None:
    """O que NÓS sabemos da execução da rota (etapa 4 do mapa): {"iniciada": bool,
    "situacoes": {service_id: situacao}}. Rota operada pelo nosso app não aparece como iniciada
    na Vuupt, então quem só perguntava a ela liberava tirar pedido, trocar motorista ou cancelar
    uma rota que já estava andando. None quando não conhecemos a rota ou não deu pra ler o nosso
    banco (a trava da Vuupt continua valendo; esta só ACRESCENTA)."""
    if not vuupt_route_id:
        return None
    try:
        conn = _somente_leitura()
        try:
            rota = conn.execute("SELECT id, status, iniciada_em FROM nucleo_rotas WHERE vuupt_route_id = ?",
                                (vuupt_route_id,)).fetchone()
            if rota is None:
                return None
            situacoes = {linha[0]: linha[1] for linha in conn.execute(
                "SELECT service_id, situacao FROM nucleo_paradas WHERE rota_id = ? AND service_id IS NOT NULL",
                (rota[0],))}
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("em_rota: nao consegui ler a execucao da rota %s no nucleo (%s); vale so a Vuupt",
                       vuupt_route_id, str(e)[:120])
        return None
    iniciada = (rota[1] in (banco.ROTA_EM_ROTA, banco.ROTA_CONCLUIDA) or bool(rota[2])
                or any(s not in _PARADA_NAO_COMECOU for s in situacoes.values()))
    return {"iniciada": iniciada, "situacoes": situacoes}


def rota_segura_o_pedido(conn: sqlite3.Connection, vuupt_route_id, hoje: date | str | None = None) -> bool:
    """A rota em que o serviço está ainda segura o pedido fora do pool? Não, se nós sabemos que ela
    foi cancelada ou é de dia passado. Rota que ainda não conhecemos conta como sim: o espelho de
    rotas a traz em até 30 min, e errar pro lado de "em rota" não replaneja pedido de ninguém."""
    if not vuupt_route_id:
        return False
    dia = _dia(hoje)
    try:
        rota = conn.execute("SELECT data_rota, status FROM nucleo_rotas WHERE vuupt_route_id = ?",
                            (vuupt_route_id,)).fetchone()
    except sqlite3.OperationalError:
        rota = None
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

# -*- coding: utf-8 -*-
"""
portal_cliente/fonte_nucleo.py

O que o acompanhamento do portal lê, tirado do NOSSO banco (núcleo) em vez da API da Vuupt
(Hugo, 14/12/2026: PS-42486 e PS-42961 apareciam como "Aguardando saída" sem existir nada vivo no
núcleo -- o portal listava `not_assigned` ao vivo da Vuupt. "Precisamos ajustar isso para começar a
ser o núcleo").

Tudo sai no MESMO formato que dados_cliente.py já entende (rota da listagem da Vuupt com
services.data; serviço com customer/address/dimension_3...), então a tela e as regras de união de
tentativas não mudam, só a fonte. Chave `portal_cliente.fonte_nucleo.ativo` (catálogo de Liberações;
desligada = Vuupt como sempre).

  - rotas: nucleo/rotas_torre.rotas_periodo (rota + paradas) com o cadastro do pedido por cima
    (destinatário, endereço, volumes, observação), que a parada não guarda;
  - sem rota: nucleo/pool.listar_pool (pedido ABERTO que NÓS não sabemos em rota);
  - histórico de 30 dias: nucleo_servicos concluídos.

O e-mail das 07h e o resumo das 20h continuam pela Vuupt e não chamam nada daqui; o aviso "Em rota" segue a fonte do portal (rotas_do_dia em dados_cliente).
"""
import logging
import sqlite3
from datetime import date, timedelta

import chaves_sistema
from nucleo import banco, pool as nucleo_pool, rotas_torre
from nucleo.normalizacao import local_para_vuupt

logger = logging.getLogger("portal_cliente.fonte_nucleo")

CHAVE = "portal_cliente.fonte_nucleo.ativo"


def ligada(config: dict | None) -> bool:
    return chaves_sistema.ligado(config or {}, CHAVE)


def _pedidos_por_codigo(conn: sqlite3.Connection, codigos: set[str]) -> dict[str, sqlite3.Row]:
    saida: dict[str, sqlite3.Row] = {}
    lista = sorted(codigos)
    for i in range(0, len(lista), 400):
        lote = lista[i:i + 400]
        marcas = ",".join("?" * len(lote))
        for p in conn.execute(f"SELECT * FROM nucleo_pedidos WHERE codigo IN ({marcas})", lote):
            saida[p["codigo"]] = p
    return saida


def rotas_periodo(de: date, ate: date) -> list[dict]:
    """Rotas dos dias locais [de, ate] no formato da Vuupt, com o cadastro do pedido em cada
    serviço. O que a parada diz (status, resultado, hora) vale sobre o que o pedido diz."""
    conn = banco.conectar()
    try:
        rotas = rotas_torre.rotas_periodo(de, ate, conn)
        codigos = {(s.get("code") or "").lstrip("#") for r in rotas for s in r["services"]["data"]}
        pedidos = _pedidos_por_codigo(conn, {c for c in codigos if c})
        iniciadas = {r["id"]: r["iniciada_em"] for r in conn.execute(
            "SELECT id, iniciada_em FROM nucleo_rotas WHERE data_rota BETWEEN ? AND ?",
            (de.isoformat(), ate.isoformat()))}
    finally:
        conn.close()
    for rota in rotas:
        iniciada = iniciadas.get(rota.get("_rota_id_nucleo"))
        rota["started_at"] = local_para_vuupt(iniciada) if iniciada else None
        completos = []
        for s in rota["services"]["data"]:
            p = pedidos.get((s.get("code") or "").lstrip("#"))
            base = nucleo_pool._pedido_para_servico(p, s.get("id")) if p is not None else {}
            completos.append({**base, **s})
        rota["services"] = {"data": completos}
    return rotas


def sem_rota(remetentes: tuple[int, ...]) -> list[dict]:
    """Pedidos do embarcador que o núcleo tem ABERTOS e fora de rota (inclui o que ainda não tem
    serviço na Vuupt, id sintético negativo)."""
    return [s for s in nucleo_pool.listar_pool(incluir_sem_servico=True) if s.get("sender_id") in remetentes]


def historico(remetente: int, hoje: date, dias: int) -> dict | None:
    """Mesma conta de dados_cliente._historico (entregues, insucessos, entregues de 1ª tentativa
    nos últimos `dias`), pelos serviços concluídos do núcleo. None se o banco não responde."""
    desde = (hoje - timedelta(days=dias)).isoformat()
    try:
        conn = banco.conectar()
        try:
            linhas = conn.execute(
                "SELECT s.codigo, s.status FROM nucleo_servicos s "
                "WHERE s.status IN (?, ?) AND s.excluido_em IS NULL AND s.concluido_em >= ? "
                "  AND EXISTS (SELECT 1 FROM nucleo_pedidos p WHERE p.codigo = s.codigo AND p.sender_id = ?)",
                (banco.PEDIDO_ENTREGUE, banco.PEDIDO_INSUCESSO, desde, remetente)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"[portal] histórico 30d do núcleo indisponível: {e}")
        return None
    entregues = [r for r in linhas if r["status"] == banco.PEDIDO_ENTREGUE]
    primeira = sum(1 for r in entregues if "-R" not in (r["codigo"] or "").upper())
    return {"entregues": len(entregues), "insucessos": len(linhas) - len(entregues), "primeira": primeira}

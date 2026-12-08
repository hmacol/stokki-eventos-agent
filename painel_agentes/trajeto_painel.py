# -*- coding: utf-8 -*-
"""
painel_agentes/trajeto_painel.py

Desenho + km de condução de uma sequência de pontos pros mapas do painel
(/planejamento e /mapa-rotas). Antes cada navegador chamava o DirectionsService
(API legada, cobrada por chamada) a cada redesenho; agora o servidor chama a
Routes API (km_rodoviario.tracar_google_com_km) UMA vez por sequência de pontos
e guarda em dados.db (tabela trajeto_cache, chave = assinatura dos pontos).
Reordenar/mover/remover parada muda a assinatura e recalcula; abrir a tela de
novo ou redesenhar sem mudar a rota não chama o Google.
Falha ou sem chave: devolve None (a tela cai pra linha reta) e não grava.
"""
import hashlib
import json
import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ / "roteirizacao"))

import km_rodoviario  # noqa: E402

logger = logging.getLogger(__name__)

DB_PATH = _RAIZ / "dados" / "dados.db"
MAX_PONTOS = 80


def assinatura(pontos) -> str:
    arred = [[round(float(lat), 6), round(float(lng), 6)] for lat, lng in pontos]
    return hashlib.sha1(json.dumps(arred).encode("utf-8")).hexdigest()


def _garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS trajeto_cache ("
        "assinatura TEXT PRIMARY KEY, pontos_json TEXT NOT NULL, km REAL, criado_em TEXT NOT NULL)"
    )


def trajeto(pontos, api_key: str | None, conn: sqlite3.Connection | None = None) -> dict | None:
    """{"pontos": [[lat, lng], ...], "km": float, "cache": bool} ou None se não deu pra traçar."""
    pontos = [(float(p[0]), float(p[1])) for p in pontos]
    if len(pontos) < 2 or len(pontos) > MAX_PONTOS:
        return None
    ass = assinatura(pontos)
    proprio = conn is None
    if proprio:
        conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        _garantir_tabela(conn)
        linha = conn.execute("SELECT pontos_json, km FROM trajeto_cache WHERE assinatura = ?", (ass,)).fetchone()
        if linha:
            return {"pontos": json.loads(linha[0]), "km": linha[1], "cache": True}
        if not api_key:
            return None
        try:
            desenho, km = km_rodoviario.tracar_google_com_km(pontos, api_key)
        except Exception as e:  # noqa: BLE001 - a tela cai pra linha reta
            logger.warning("trajeto: Google falhou (%s)", e)
            return None
        lista = [[lat, lng] for lat, lng in desenho]
        conn.execute(
            "INSERT OR REPLACE INTO trajeto_cache (assinatura, pontos_json, km, criado_em) VALUES (?, ?, ?, ?)",
            (ass, json.dumps(lista), km, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        return {"pontos": lista, "km": km, "cache": False}
    finally:
        if proprio:
            conn.close()

# -*- coding: utf-8 -*-
"""
geocodificacao.py

Geocodificação de endereços de entrega via Google Geocoding API,
com cache local em SQLite (dados/dados.db, tabela geocache).

Equivalente ao steps/geocodificacao.py do agente_relatorio, adaptado
para este projeto. As coordenadas alimentam payload["customer"]
["latitude"/"longitude"] — que o vuupt_client e o fingerprint_importacao
já esperam (lat/long fazem parte do hash e do trigger de atualização).

Cache:
  - Chave: endereço normalizado (maiúsculas, sem acento, espaços colapsados).
  - Endereço que o Google não resolveu também é cacheado (lat/long NULL)
    para não repetir chamadas fadadas a falhar a cada execução.

Uso:
    from geocodificacao import geocodificar

    coords = geocodificar("Rua X, 100, Centro, São Paulo - SP, 01000-000, Brasil",
                          api_key)
    if coords:
        lat, lng = coords
"""
import logging
import math
import re
import sqlite3
import unicodedata
from datetime import datetime
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent / "dados" / "dados.db"
URL_GEOCODE = "https://maps.googleapis.com/maps/api/geocode/json"

# Se o ponto achado pela rua ficar mais longe que isto do centro do CEP, o Google
# provavelmente pegou uma rua homonima de outro bairro (ex.: PS-47397, Santo Amaro
# caiu na zona leste, 17 km). Nesse caso vale o ponto do CEP.
LIMITE_KM_CEP = 5.0
_RE_CEP = re.compile(r"(?<!\d)(\d{5})-?(\d{3})(?!\d)")

# Evita repetir o mesmo warning de chave ausente a cada pedido
_avisou_sem_chave = False


def _normalizar_endereco(endereco: str) -> str:
    """Normaliza o endereço para servir de chave de cache."""
    s = unicodedata.normalize("NFKD", endereco or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.upper().split())


def _garantir_tabela(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS geocache (
            endereco       TEXT PRIMARY KEY,
            latitude       REAL,
            longitude      REAL,
            atualizado_em  TEXT
        )
    """)


def _buscar_cache(chave: str):
    """
    Retorna:
      (lat, lng)  — cache hit com coordenadas
      (None, None) — cache hit de falha (Google não resolveu antes)
      None         — cache miss
    """
    if not DB_PATH.exists():
        return None
    try:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        _garantir_tabela(conn)
        row = conn.execute(
            "SELECT latitude, longitude FROM geocache WHERE endereco = ?",
            (chave,)
        ).fetchone()
        conn.close()
        if row is not None:
            return (row[0], row[1])
    except Exception as e:
        logger.debug(f"Erro ao ler geocache: {e}")
    return None


def _salvar_cache(chave: str, lat, lng):
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30)
        _garantir_tabela(conn)
        conn.execute(
            "INSERT INTO geocache (endereco, latitude, longitude, atualizado_em) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(endereco) DO UPDATE SET "
            "latitude=excluded.latitude, longitude=excluded.longitude, "
            "atualizado_em=excluded.atualizado_em",
            (chave, lat, lng, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.debug(f"Erro ao salvar geocache: {e}")


def _sem_chave(e) -> str:
    """Texto da excecao sem a chave da API (o requests poe a URL com key= na mensagem)."""
    return re.sub(r"key=[^&\s'\")]+", "key=***", str(e))


def _extrair_cep(endereco: str):
    """CEP de rua (8 digitos); ignora CEP generico de cidade, terminado em 000."""
    achados = _RE_CEP.findall(endereco or "")
    if not achados:
        return None
    a, b = achados[-1]
    if b == "000":
        return None
    return f"{a}-{b}"


def _distancia_km(lat1, lng1, lat2, lng2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def _coords_do_cep(cep: str, api_key: str):
    """Centro do CEP pelo Google (cacheado como 'CEP <cep>'). None se nao resolver."""
    chave = f"CEP {cep}"
    cache = _buscar_cache(chave)
    if cache is not None:
        return None if cache[0] is None else cache
    try:
        resp = requests.get(
            URL_GEOCODE,
            params={
                "address": cep,
                "key": api_key,
                "region": "br",
                "components": f"country:BR|postal_code:{cep}",
                "language": "pt-BR",
            },
            timeout=15,
        )
        resp.raise_for_status()
        body = resp.json()
    except Exception as e:
        logger.warning(f"Falha ao geocodificar o CEP {cep}: {_sem_chave(e)}")
        return None
    results = body.get("results") or []
    if body.get("status") == "OK" and results:
        loc = results[0].get("geometry", {}).get("location", {})
        if loc.get("lat") is not None and loc.get("lng") is not None:
            _salvar_cache(chave, float(loc["lat"]), float(loc["lng"]))
            return (float(loc["lat"]), float(loc["lng"]))
    if body.get("status") == "ZERO_RESULTS":
        _salvar_cache(chave, None, None)
    return None


def _conferir_com_cep(endereco: str, lat: float, lng: float, api_key: str):
    """(lat, lng) confiavel: o da rua, ou o do CEP se a rua cair longe dele."""
    cep = _extrair_cep(endereco)
    if not cep:
        return (lat, lng)
    ref = _coords_do_cep(cep, api_key)
    if not ref:
        return (lat, lng)
    km = _distancia_km(lat, lng, ref[0], ref[1])
    if km > LIMITE_KM_CEP:
        logger.warning(
            f"Geocodificacao a {km:.1f} km do CEP {cep}; usando o ponto do CEP: {endereco[:80]}"
        )
        return ref
    return (lat, lng)


def geocodificar(endereco: str, api_key: str) -> tuple[float, float] | None:
    """
    Geocodifica um endereço. Retorna (latitude, longitude) ou None.

    - Sem api_key ou endereço vazio: retorna None (o VUUPT geocodifica
      por conta própria nesse caso).
    - Consulta o cache antes de chamar o Google; falhas do Google também
      são cacheadas para não repetir a chamada em toda execução.
    """
    global _avisou_sem_chave

    if not endereco or not endereco.strip():
        return None
    if not api_key:
        if not _avisou_sem_chave:
            logger.warning(
                "google_maps.api_key não configurada — coordenadas omitidas "
                "do payload (o VUUPT geocodificará por conta própria)."
            )
            _avisou_sem_chave = True
        return None

    chave = _normalizar_endereco(endereco)

    cache = _buscar_cache(chave)
    if cache is not None:
        lat, lng = cache
        if lat is None or lng is None:
            return None  # falha cacheada
        return (lat, lng)

    try:
        resp = requests.get(
            URL_GEOCODE,
            params={
                "address": endereco,
                "key": api_key,
                "region": "br",
                "components": "country:BR",
                "language": "pt-BR",
            },
            timeout=15,
        )
        resp.raise_for_status()
        body = resp.json()
    except Exception as e:
        logger.warning(f"Falha na chamada de geocodificação: {_sem_chave(e)}")
        return None  # erro transitório: NÃO cacheia, tenta de novo na próxima

    status = body.get("status", "")
    results = body.get("results") or []

    if status == "OK" and results:
        loc = results[0].get("geometry", {}).get("location", {})
        lat, lng = loc.get("lat"), loc.get("lng")
        if lat is not None and lng is not None:
            lat, lng = _conferir_com_cep(endereco, float(lat), float(lng), api_key)
            _salvar_cache(chave, lat, lng)
            return (lat, lng)

    if status == "ZERO_RESULTS":
        # Endereço que o Google não resolve: cacheia a falha para não
        # repetir a chamada a cada execução.
        logger.warning(f"Geocodificação sem resultado para: {endereco[:80]}")
        _salvar_cache(chave, None, None)
        return None

    # OVER_QUERY_LIMIT, REQUEST_DENIED, INVALID_REQUEST, UNKNOWN_ERROR:
    # não cacheia (pode ser transitório ou problema de configuração).
    logger.warning(f"Geocodificação retornou status={status!r} para: {endereco[:80]}")
    return None

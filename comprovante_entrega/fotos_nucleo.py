# -*- coding: utf-8 -*-
"""
comprovante_entrega/fotos_nucleo.py

Fotos que o app proprio dos motoristas gravou no NOSSO servidor
(nucleo_comprovantes, arquivo em dados/comprovantes/), pra entrar no
comprovante proprio sem perguntar nada a Vuupt. Mesmo retorno de
fotos_vuupt.buscar_fotos, que fica de reserva pra parada baixada pelo app
da Vuupt (a foto dessas so existe la).

So entram as fotos que o checklist da Vuupt tambem mostrava ao cliente:
canhoto, nota de retorno e, no insucesso, a foto da ocorrencia. Documento
de quem recebeu e fachada ficam de fora.
"""
import logging
import sqlite3
from pathlib import Path

from nucleo import banco

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).parent.parent
ROTULOS = {"CANHOTO": "Canhoto assinado", "NF_DEVOLUCAO": "Nota de retorno", "OCORRENCIA": "Foto da ocorrência"}
PASTA = Path("dados") / "comprovantes"
MAX_FOTOS = 4
MAX_BYTES_FOTO = 20 * 1024 * 1024


def buscar_fotos(servico: dict, conn: sqlite3.Connection | None = None, raiz: Path = _RAIZ) -> list[tuple[str, bytes]]:
    """[(rotulo, conteudo)] das fotos do servico no nosso servidor, canhoto
    primeiro. Banco ou arquivo indisponivel nunca levanta: devolve o que achou."""
    service_id = servico.get("id")
    if not service_id:
        return []
    tipos = ["CANHOTO", "NF_DEVOLUCAO"] + (["OCORRENCIA"] if servico.get("status_done") == "failed" else [])
    fechar = conn is None
    try:
        conn = conn or banco.conectar()
        linhas = conn.execute(
            f"""SELECT c.tipo, c.caminho_local FROM nucleo_comprovantes c
                  JOIN nucleo_paradas p ON p.id = c.parada_id
                 WHERE p.service_id = ? AND c.tipo IN ({",".join("?" * len(tipos))}) AND c.caminho_local IS NOT NULL
                 ORDER BY (c.tipo <> 'CANHOTO'), c.id LIMIT ?""", (service_id, *tipos, MAX_FOTOS)).fetchall()
    except sqlite3.Error as e:
        logger.warning(f"Fotos proprias do servico {service_id} indisponiveis: {e}")
        return []
    finally:
        if fechar and conn is not None:
            conn.close()

    fotos: list[tuple[str, bytes]] = []
    for tipo, caminho in linhas:
        arquivo = (Path(caminho) if Path(caminho).is_absolute() else raiz / caminho).resolve()
        try:
            # vai pro comprovante do cliente: so arquivo da pasta de comprovantes
            if not arquivo.is_relative_to((raiz / PASTA).resolve()):
                raise ValueError("fora da pasta de comprovantes")
            if arquivo.stat().st_size > MAX_BYTES_FOTO:
                raise ValueError(f"{arquivo.stat().st_size} bytes")
            fotos.append((ROTULOS[tipo], arquivo.read_bytes()))
        except (OSError, ValueError) as e:
            logger.warning(f"Foto propria do servico {service_id} nao lida ({arquivo.name}): {e}")
    return fotos

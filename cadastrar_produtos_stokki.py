# -*- coding: utf-8 -*-
"""
cadastrar_produtos_stokki.py

Cria na Stokki os produtos do cadastro proprio em estado APROVADO e os marca
NA_STOKKI. So roda com a chave `cadastro_produtos.stokki_ativo` ligada (tela /liberacoes,
senao o config; ausente = desligado). Falha num produto: continua APROVADO, motivo no evento,
segue pro proximo.

    venv/bin/python cadastrar_produtos_stokki.py
    venv/bin/python cadastrar_produtos_stokki.py --modo-teste   # nao escreve na Stokki nem marca
"""
import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

_RAIZ = Path(__file__).parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "painel_agentes"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import yaml

import chaves_sistema
from nucleo import cadastro_produto as cp
from stokki.criar_produto import criar_produto

logger = logging.getLogger("cadastrar_produtos_stokki")
POR = "job cadastrar_produtos_stokki"


def _carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def ativo(config: dict) -> bool:
    return chaves_sistema.ligado(config or {}, "cadastro_produtos.stokki_ativo")


def _registrar_falha(conn, produto_id: int, motivo: str) -> None:
    motivo = f"falha na Stokki: {motivo}"[:500]
    ultimo = conn.execute("SELECT por, motivo FROM wms_produto_cadastro_eventos WHERE produto_id=? "
                          "ORDER BY id DESC LIMIT 1", (produto_id,)).fetchone()
    if ultimo and ultimo[0] == POR and ultimo[1] == motivo:
        return   # mesma falha da rodada anterior: nao acumula evento a cada 10 min
    conn.execute(
        "INSERT INTO wms_produto_cadastro_eventos (produto_id, de, para, por, motivo, criado_em) "
        "VALUES (?,?,?,?,?,?)",
        (produto_id, "APROVADO", "APROVADO", POR, motivo,
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()


def processar(conn, sess, modo_teste: bool = False, criar=None) -> dict:
    cp.garantir_colunas(conn)
    resumo = {"criado": 0, "ja_existia": 0, "simulado": 0, "falha": 0, "conflito": 0}
    produtos = [dict(r) for r in conn.execute(
        "SELECT * FROM wms_produtos WHERE cadastro_estado='APROVADO' ORDER BY id")]
    for p in produtos:
        try:
            r = criar_produto(sess, p, modo_teste=modo_teste, criar=criar)
            if r["stokki_id"] and not modo_teste:
                try:
                    cp.marcar_na_stokki(conn, p["id"], r["stokki_id"], POR)
                except cp.ErroCadastro as e:
                    if e.codigo == "estado":
                        logger.info("produto %s ja resolvido por outro caminho", p["id"])
                    elif e.codigo == "campo" and "stokki_id" in str(e):
                        # o stokki_id ja pertence a outra linha local (duplicata): conflito registrado, nao falha em loop
                        logger.warning("produto %s: stokki_id %s ja pertence a outra linha: %s",
                                       p["id"], r["stokki_id"], e)
                        conn.rollback()
                        _registrar_falha(conn, p["id"], f"stokki_id {r['stokki_id']} ja pertence a outra linha (conflito, revisar)")
                        resumo["conflito"] += 1
                        continue
                    else:
                        raise
            resumo[r["acao"]] += 1
            logger.info("produto %s (%s): %s", p["id"], p.get("sku"), r["acao"])
        except Exception as e:  # noqa: BLE001 -- um produto ruim nao para o lote
            resumo["falha"] += 1
            logger.error("produto %s (%s): falha %s: %s", p["id"], p.get("sku"), type(e).__name__, e)
            conn.rollback()
            if not modo_teste:
                _registrar_falha(conn, p["id"], f"{type(e).__name__}: {e}")
    return resumo


def main() -> int:
    ap = argparse.ArgumentParser(description="Cria na Stokki os produtos APROVADOS do cadastro proprio.")
    ap.add_argument("--modo-teste", action="store_true", help="nao escreve na Stokki nem marca NA_STOKKI")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = _carregar_config()
    if not ativo(config):
        logger.info("cadastro_produtos.stokki_ativo desligado: nada a fazer")
        return 0
    import wms
    from stokki.auth import StokkiSession
    conn = wms.conectar()
    try:
        resumo = processar(conn, StokkiSession(config), modo_teste=a.modo_teste)
    finally:
        conn.close()
    logger.info("resumo: %s", resumo)
    return 1 if resumo["falha"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

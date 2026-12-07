"""Recibo repetido nas despesas da rota (revisao de seguranca, 24/11).

Com a foto da galeria no app, o motorista pode anexar recibo antigo, de outra
rota ou de outra pessoa. Dois sinais, ambos so MARCAM no painel (quem aprova
decide; nada e barrado, pra nao perder despesa legitima):

- IDENTICO: mesmo sha256 (mesmo arquivo) em outro lancamento.
- PARECIDO: hash visual (dHash 64 bits) a ate LIMITE_HAMMING bits de outro
  lancamento COM O MESMO VALOR informado. Recibos de pedagio tem layout quase
  igual, entao so a imagem parecida nao basta -- o valor igual corta o ruido.

Lancamentos CANCELADOS (o motorista desistiu) nao contam: mandar de novo o
recibo certo depois de cancelar o errado e legitimo.
"""
from __future__ import annotations

import io
import sqlite3

LIMITE_HAMMING = 6
MAX_PIXELS = 50_000_000
_heif_ok: bool | None = None


def _registrar_heif() -> None:
    global _heif_ok
    if _heif_ok is None:
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
            _heif_ok = True
        except Exception:  # noqa: BLE001
            _heif_ok = False


def hash_visual(conteudo: bytes) -> str | None:
    """dHash de 64 bits em hex (16 caracteres); None se a imagem nao abrir.
    Nunca levanta: a falta do hash so tira o sinal PARECIDO."""
    try:
        from PIL import Image, ImageOps
        _registrar_heif()
        img = Image.open(io.BytesIO(conteudo), formats=["JPEG", "PNG", "WEBP", "HEIF"])
        if img.size[0] * img.size[1] > MAX_PIXELS:
            return None
        img = ImageOps.exif_transpose(img).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
        px = img.tobytes()   # modo "L": 1 byte por pixel
        bits = 0
        for linha in range(8):
            for col in range(8):
                bits = (bits << 1) | (1 if px[linha * 9 + col] > px[linha * 9 + col + 1] else 0)
        return f"{bits:016x}"
    except Exception:  # noqa: BLE001
        return None


def distancia(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def _impressoes(conn: sqlite3.Connection) -> dict[int, list[tuple]]:
    """Por lancamento nao cancelado: lista de (sha256, hash_visual, valor) de cada recibo.
    Lancamento com varias fotos (despesas somadas, 07/12) usa as linhas de
    nucleo_pedagio_fotos; sem elas (antigo), a foto do proprio lancamento.
    O valor serve ao PARECIDO: o do recibo, ou o do lancamento quando ele so tem 1 foto.
    Pedagio com varias fotos tem 1 total pra N recibos: nao ha valor por foto, entao
    so o IDENTICO vale (um valor igual nao diria nada)."""
    lanc = conn.execute("""
        SELECT p.id, p.rota_id, p.sha256, p.hash_visual, p.valor_informado, r.motorista_nome
        FROM nucleo_pedagios p JOIN nucleo_rotas r ON r.id = p.rota_id
        WHERE p.status != 'CANCELADO'
    """).fetchall()
    fotos: dict[int, list] = {}
    for f in conn.execute("""
        SELECT f.pedagio_id, f.sha256, f.hash_visual, f.valor FROM nucleo_pedagio_fotos f
        JOIN nucleo_pedagios p ON p.id = f.pedagio_id WHERE p.status != 'CANCELADO' ORDER BY f.pedagio_id, f.ordem
    """):
        fotos.setdefault(f["pedagio_id"], []).append(f)
    saida = {}
    for p in lanc:
        fs = fotos.get(p["id"])
        if fs:
            saida[p["id"]] = [(f["sha256"], f["hash_visual"],
                               f["valor"] if f["valor"] is not None else (p["valor_informado"] if len(fs) == 1 else None))
                              for f in fs]
        else:
            saida[p["id"]] = [(p["sha256"], p["hash_visual"], p["valor_informado"])]
    return {"lanc": {p["id"]: p for p in lanc}, "fotos": saida}


def marcar_duplicados(conn: sqlite3.Connection, itens: list[dict]) -> None:
    """Poe em cada item (linha de nucleo_pedagios) a chave `duplicados`: lista de
    {id, rota_id, motorista, motivo: 'IDENTICO'|'PARECIDO'} dos OUTROS lancamentos
    nao cancelados que se repetem com ele (qualquer recibo de um contra qualquer
    recibo do outro). Uma consulta so, comparada em memoria."""
    if not itens:
        return
    base = _impressoes(conn)
    lanc, fotos = base["lanc"], base["fotos"]
    for item in itens:
        achados = []
        if item.get("status") != "CANCELADO":
            minhas = fotos.get(item["id"]) or [(item.get("sha256"), item.get("hash_visual"), item.get("valor_informado"))]
            for oid, o in lanc.items():
                if oid == item["id"]:
                    continue
                motivos = set()
                for sha_o, hv_o, val_o in fotos[oid]:
                    for sha, hv, val in minhas:
                        if sha and sha_o == sha:
                            motivos.add("IDENTICO")
                        elif (hv and hv_o and val is not None and val_o is not None and val_o == val
                              and distancia(hv, hv_o) <= LIMITE_HAMMING):
                            motivos.add("PARECIDO")
                # IDENTICO vale mais: um motivo por lancamento, como antes
                if motivos:
                    achados.append({"id": oid, "rota_id": o["rota_id"], "motorista": o["motorista_nome"],
                                    "motivo": "IDENTICO" if "IDENTICO" in motivos else "PARECIDO"})
        item["duplicados"] = achados

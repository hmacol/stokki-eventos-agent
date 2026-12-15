# -*- coding: utf-8 -*-
"""
nucleo/canhotos_manuais.py

Canhoto enviado pela tela de baixa de motorista sem app (Hugo, 09/10):
foto/PDF vira PDF em dados/canhotos_manuais/{PS}.pdf (+ copia no GCS) e a
expedicao (expedir_pedidos.py da raiz) anexa na Stokki quando a Vuupt
nao tem canhoto. Tem que existir ANTES da conclusao na Vuupt: a Stokki
nao aceita anexo em pedido ja expedido.
"""
import io
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from nucleo import banco

logger = logging.getLogger(__name__)
LIMITE_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000       # foto maior que isso e recusada antes de decodificar (memoria do painel)
LADO_MAXIMO = 3000            # foto e reduzida a no maximo isso no maior lado antes do PDF
_HEIC = (b"ftypheic", b"ftypheix", b"ftyphevc", b"ftypmif1", b"ftypmsf1")
_RE_CODIGO = re.compile(r"^PS-\d+(-[RC]\d+)*$")


class CanhotoInvalido(ValueError):
    pass


_HEIF_OK = None


def heif_disponivel() -> bool:
    """True se pillow-heif esta instalado (registra o leitor de HEIC no Pillow, 1x)."""
    global _HEIF_OK
    if _HEIF_OK is None:
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
            _HEIF_OK = True
        except Exception:  # noqa: BLE001
            _HEIF_OK = False
    return _HEIF_OK


def normalizar(codigo) -> str:
    return str(codigo or "").strip().lstrip("#").upper()


def _pasta(db_path: Path | None = None) -> Path:
    return Path(db_path or banco.DB_PATH).parent / "canhotos_manuais"


def para_pdf(conteudo: bytes) -> bytes:
    if len(conteudo) > LIMITE_BYTES:
        raise CanhotoInvalido("Arquivo maior que 15 MB.")
    if conteudo[:5] == b"%PDF-":
        return conteudo
    if conteudo[4:12] in _HEIC and not heif_disponivel():
        raise CanhotoInvalido("Foto em HEIC não é aceita: tire a foto pela própria tela ou envie JPG/PDF.")
    heif_disponivel()   # registra o leitor de HEIC quando instalado
    try:
        from PIL import Image, ImageOps
        # so formatos de foto: EPS/PS disfarcado nunca chega ao Ghostscript
        img = Image.open(io.BytesIO(conteudo), formats=["JPEG", "PNG", "WEBP", "HEIF"])
    except Exception as e:  # noqa: BLE001
        raise CanhotoInvalido("Formato não aceito: envie foto (JPG/PNG) ou PDF.") from e
    if img.size[0] * img.size[1] > MAX_PIXELS:
        raise CanhotoInvalido("Foto grande demais: tire de novo com resolução menor.")
    try:
        img.thumbnail((LADO_MAXIMO, LADO_MAXIMO))
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as e:  # noqa: BLE001
        raise CanhotoInvalido("Formato não aceito: envie foto (JPG/PNG) ou PDF.") from e
    buf = io.BytesIO()
    img.save(buf, "PDF", resolution=150)
    return buf.getvalue()


def garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS canhotos_manuais (
            codigo      TEXT PRIMARY KEY,
            service_id  INTEGER,
            caminho     TEXT NOT NULL,
            caminho_gcs TEXT,
            enviado_por TEXT,
            enviado_em  TEXT NOT NULL,
            origem      TEXT NOT NULL DEFAULT 'BAIXA_SEM_APP'
        )""")
    conn.commit()


def codigos_validos(codigo: str) -> list[str]:
    """'PS-1, PS-2' -> ['PS-1', 'PS-2'] (servico com mais de um pedido; a
    expedicao separa e procura cada um). Codigo fora do padrao PS-n
    levanta: o nome vira caminho de arquivo."""
    cods = [normalizar(c) for c in str(codigo or "").split(",") if c.strip()]
    if not cods or any(not _RE_CODIGO.match(c) for c in cods):
        raise CanhotoInvalido(f"Código de pedido inválido: {codigo!r}.")
    return cods


def existe(conn: sqlite3.Connection, codigo: str) -> bool:
    """Ja ha canhoto manual gravado para algum dos codigos? (salvar SOBRESCREVE: quem nao
    pode trocar comprovante existente confere aqui antes.)"""
    garantir_tabela(conn)
    cods = codigos_validos(codigo)
    marcas = ",".join("?" * len(cods))
    return conn.execute(f"SELECT 1 FROM canhotos_manuais WHERE codigo IN ({marcas}) LIMIT 1", cods).fetchone() is not None


def salvar(conn: sqlite3.Connection, codigo: str, service_id: int | None, pdf: bytes, por: str,
           config: dict | None = None) -> dict:
    cods = codigos_validos(codigo)
    for cod in cods[1:]:
        _salvar_um(conn, cod, service_id, pdf, por, config)
    return _salvar_um(conn, cods[0], service_id, pdf, por, config)


def _salvar_um(conn: sqlite3.Connection, cod: str, service_id: int | None, pdf: bytes, por: str,
               config: dict | None) -> dict:
    pasta = _pasta()
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"{cod}.pdf"
    caminho.write_bytes(pdf)
    caminho_gcs = None
    if config and config.get("gcs"):
        try:
            from documentos_pedido.storage_gcs import enviar_documento
            caminho_gcs = enviar_documento(config, caminho, cod, "Canhoto")
        except Exception as e:  # noqa: BLE001 -- disco basta pra expedicao
            logger.warning(f"Canhoto de {cod} salvo em disco, mas nao subiu pro GCS: {e}")
    garantir_tabela(conn)
    conn.execute("""
        INSERT INTO canhotos_manuais (codigo, service_id, caminho, caminho_gcs, enviado_por, enviado_em)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(codigo) DO UPDATE SET service_id = excluded.service_id, caminho = excluded.caminho,
            caminho_gcs = excluded.caminho_gcs, enviado_por = excluded.enviado_por, enviado_em = excluded.enviado_em
    """, (cod, service_id, str(caminho), caminho_gcs, por, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    return {"codigo": cod, "caminho": str(caminho), "caminho_gcs": caminho_gcs}


def caminho_canhoto_manual(codigo: str, db_path: Path | None = None) -> Path | None:
    caminho = _pasta(db_path) / f"{normalizar(codigo)}.pdf"
    return caminho if caminho.exists() else None


# ── Lista de canhotos pendentes (Hugo, 09/10) ─────────────────────────────────

def pendentes(conn: sqlite3.Connection, desde: str, embarcador: str = "", motorista: str = "", busca: str = "",
              pagina: int = 1, por_pagina: int = 50, com_reprovados: bool = False) -> dict:
    """Pedidos ENTREGUES (rota com data >= `desde`) sem nenhum comprovante:
    checklist da Vuupt com 0 fotos (NULL = sem informacao, fica fora pra nao
    listar quem talvez tenha foto), sem canhoto/assinatura do app e sem
    canhoto ja enviado pelo painel. Mais recentes primeiro.
    Pedido entregue SEM nenhuma parada no nucleo (rota fora do espelho)
    entra tambem: data = atualizado_em do pedido (`data_aproximada`) e sem
    motorista (Hugo, 09/10).
    Com `com_reprovados` (chave notificacao_entregas.validacao_canhoto.ativo)
    entra tambem o pedido cujo canhoto a equipe REPROVOU (validado_por HUMANO),
    mesmo com checklist: `motivo` diz isso na tela. Sem ele, `motivo` = ""."""
    garantir_tabela(conn)
    filtros, params = [], [desde]
    if embarcador.strip():
        filtros.append("UPPER(ped.remetente_nome) LIKE ?")
        params.append(f"%{embarcador.strip().upper()}%")
    if motorista.strip():
        filtros.append("UPPER(r.motorista_nome) LIKE ?")
        params.append(f"%{motorista.strip().upper()}%")
    if busca.strip():
        # PS ou NF (a NF vem de nucleo/nf_pedido: documentos_pedido e, na falta, documentos_processados)
        ou, p_ou = ["ped.codigo LIKE ?"], [f"%{normalizar(busca)}%"]
        tabelas = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
            "('documentos_pedido', 'documentos_processados')")}
        if "documentos_pedido" in tabelas:
            ou.append("EXISTS (SELECT 1 FROM documentos_pedido dn WHERE dn.tipo_doc = 'nf' AND dn.status IN ('casado', 'baixado')"
                      " AND dn.id_pedido IN (ped.codigo, '#' || ped.codigo) AND dn.numero_nf LIKE ?)")
            p_ou.append(f"%{busca.strip()}%")
        if "documentos_processados" in tabelas:
            ou.append("EXISTS (SELECT 1 FROM documentos_processados dp WHERE dp.status = 'ENVIADO' AND dp.tipo = 'Nota Fiscal'"
                      " AND dp.codigo_pedido IN (ped.codigo, '#' || ped.codigo) AND dp.numero_nf LIKE ?)")
            p_ou.append(f"%{busca.strip()}%")
        filtros.append("(" + " OR ".join(ou) + ")")
        params.extend(p_ou)
    extra = "".join(f" AND {f}" for f in filtros)
    data = "COALESCE(r.data_rota, SUBSTR(ped.atualizado_em, 1, 10))"
    if com_reprovados:
        # o filtro so do pedido (implicado pela condicao seguinte) deixa o SQLite
        # descartar cedo quem tem checklist sem canhoto reprovado
        base = f"""
        FROM nucleo_pedidos ped
        LEFT JOIN nucleo_paradas p ON p.codigo IN (ped.codigo, '#' || ped.codigo) AND p.situacao IN ('ENTREGUE', 'PARCIAL')
        LEFT JOIN nucleo_rotas r ON r.id = p.rota_id
        WHERE ped.status = 'ENTREGUE' AND {data} >= ?
          AND ped.codigo GLOB 'PS-*'   -- servico de registro (REG-...) nao e pedido
          AND (p.id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM nucleo_paradas p2
                                               WHERE p2.codigo IN (ped.codigo, '#' || ped.codigo)))
          AND ped.codigo NOT IN (SELECT codigo FROM canhotos_manuais)
          AND (ped.qtd_checklists = 0 OR ped.codigo IN (SELECT REPLACE(p3.codigo,'#','') FROM nucleo_comprovantes c3 JOIN nucleo_paradas p3 ON p3.id = c3.parada_id WHERE c3.tipo='CANHOTO' AND c3.resultado_validacao='REPROVADO' AND c3.validado_por='HUMANO'))
          AND ((ped.qtd_checklists = 0 AND NOT EXISTS (SELECT 1 FROM nucleo_comprovantes c
                          WHERE c.parada_id = p.id AND c.tipo IN ('CANHOTO', 'ASSINATURA')))
               OR EXISTS (SELECT 1 FROM nucleo_comprovantes c
                          WHERE c.parada_id = p.id AND c.tipo = 'CANHOTO'
                            AND c.resultado_validacao = 'REPROVADO' AND c.validado_por = 'HUMANO'))
          {extra}"""
        col_motivo = """,
               MAX((SELECT MAX(c.validado_em) FROM nucleo_comprovantes c
                    WHERE c.parada_id = p.id AND c.tipo = 'CANHOTO'
                      AND c.resultado_validacao = 'REPROVADO' AND c.validado_por = 'HUMANO'))"""
    else:
        base = f"""
        FROM nucleo_pedidos ped
        LEFT JOIN nucleo_paradas p ON p.codigo IN (ped.codigo, '#' || ped.codigo) AND p.situacao IN ('ENTREGUE', 'PARCIAL')
        LEFT JOIN nucleo_rotas r ON r.id = p.rota_id
        WHERE ped.status = 'ENTREGUE' AND ped.qtd_checklists = 0 AND {data} >= ?
          AND ped.codigo GLOB 'PS-*'   -- servico de registro (REG-...) nao e pedido
          AND (p.id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM nucleo_paradas p2
                                               WHERE p2.codigo IN (ped.codigo, '#' || ped.codigo)))
          AND ped.codigo NOT IN (SELECT codigo FROM canhotos_manuais)
          AND NOT EXISTS (SELECT 1 FROM nucleo_comprovantes c
                          WHERE c.parada_id = p.id AND c.tipo IN ('CANHOTO', 'ASSINATURA'))
          {extra}"""
        col_motivo = ""
    total = conn.execute(f"SELECT COUNT(DISTINCT ped.codigo) {base}", params).fetchone()[0]
    pagina = max(1, int(pagina or 1))
    linhas = []
    for row in conn.execute(f"""
        SELECT ped.codigo, ped.vuupt_service_id, MAX({data}), MAX(r.motorista_nome),
               MAX(ped.remetente_nome), MAX(ped.destinatario_nome), MAX(r.id) IS NULL{col_motivo}
        {base}
        GROUP BY ped.codigo ORDER BY MAX({data}) DESC, ped.codigo DESC LIMIT ? OFFSET ?""",
                            (*params, por_pagina, (pagina - 1) * por_pagina)):
        l = dict(zip(("codigo", "service_id", "data_rota", "motorista", "embarcador", "destinatario"), row[:6]))
        l["data_aproximada"] = bool(row[6])
        v = (row[7] if com_reprovados else "") or ""
        l["motivo"] = f"Foto reprovada pela equipe em {v[8:10]}/{v[5:7]}" if v else ""
        linhas.append(l)
    from nucleo import nf_pedido
    nf_pedido.anotar_nf(linhas, "codigo", "nf", conn)
    return {"linhas": linhas, "total": total, "pagina": pagina, "por_pagina": por_pagina}

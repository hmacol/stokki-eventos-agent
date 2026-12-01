# -*- coding: utf-8 -*-
"""
stokki/anexar_etiqueta_portal.py

Pedido do Hugo (30/11/2026): toda etiqueta (PDF) que a Fabenne anexa nos pedidos
pelo portal tem que aparecer na aba "Documentos" do pedido de saida na Stokki.
Hoje o PDF anexado no portal (portal_envios_anexos) so vale pro romaneio; pra
Stokki ia apenas o XML (stokki/informar_nf_portal.py).

Esta etapa roda na Estacao de Impressao (imprimir_pedidos_pendentes chama, antes
da impressao):
  1. acha no banco os PDFs anexados a pedidos da Fabenne ja criados na Stokki
     (tipo diferente de Boleto / Nota Fiscal / XML, que tem fluxo proprio) que
     ainda nao foram anexados; sem nenhum, nao abre a Stokki;
  2. entra na conta provider, abre /provider/inventory/outbound/show/<id>;
  3. se a aba Documentos ja tem o rotulo ("Etiqueta", "Etiqueta 2"...), so marca
     como feito (nao duplica); senao sobe o PDF com esse rotulo;
  4. recarrega a pagina: so vale como feito se o rotulo apareceu na aba.

Chave: estacao_impressao.anexar_etiqueta_portal.ativo (padrao desligado), pro
piloto .so_codigos: [PS-n] e, se precisar, .cnpjs: [cnpj] (padrao: Fabenne).
Com dry_run so lista, mesmo com a chave desligada.
Estado em portal_etiqueta_stokki (uma linha por anexo): ANEXADA | PENDENTE | ERRO.
Falha tenta em 3 rodadas; ao virar ERRO, e-mail pra equipe (nunca pro cliente).
"""
import html
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).resolve().parent.parent
DB_PATH = _RAIZ / "dados" / "dados.db"
PASTA_ANEXOS = _RAIZ / "dados" / "portal_envios" / "_anexos"

CNPJS_PADRAO = ("49874051000131",)            # Fabenne (NONNA DISTRIBUICAO, stokki 100)
TIPOS_FORA = ("Boleto", "Nota Fiscal", "XML da NF-e")   # tem fluxo proprio
ROTULO = "Etiqueta"
STATUS_ANEXADA, STATUS_PENDENTE, STATUS_ERRO = "ANEXADA", "PENDENTE", "ERRO"
MAX_TENTATIVAS = 3
DIAS_JANELA = 30
MAX_POR_RODADA = 30


def _digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def _id_do_codigo(codigo) -> int | None:
    m = re.fullmatch(r"#?PS-?(\d+)", str(codigo or "").strip(), re.IGNORECASE)
    return int(m.group(1)) if m else None


def garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS portal_etiqueta_stokki (
            anexo_id      INTEGER PRIMARY KEY,
            envio_id      INTEGER NOT NULL,
            codigo_pedido TEXT NOT NULL,
            rotulo        TEXT NOT NULL,
            status        TEXT NOT NULL,
            tentativas    INTEGER NOT NULL DEFAULT 0,
            erro          TEXT,
            atualizado_em TEXT NOT NULL
        )""")


def _stokki_documentos():
    """documentos_pedido/ usa imports soltos (fingerprint_documentos): so resolve com a
    pasta no sys.path, e os pontos de entrada da Estacao poem so a raiz."""
    import sys
    pasta = str(_RAIZ / "documentos_pedido")
    if pasta not in sys.path:
        sys.path.append(pasta)
    import stokki_documentos
    return stokki_documentos


def _rotulo(posicao: int) -> str:
    return ROTULO if posicao == 1 else f"{ROTULO} {posicao}"


def candidatos(conn: sqlite3.Connection, agora: datetime, cnpjs) -> list[dict]:
    """PDFs anexados no portal (pedido ja criado na Stokki) que faltam na aba
    Documentos. Anexo que ja tem linha em portal_etiqueta_stokki mantem o rotulo
    gravado; anexo novo recebe o proximo numero livre do pedido (conta as linhas
    ja gravadas, mesmo de anexo removido depois: nunca reusa "Etiqueta"). So leitura."""
    tabelas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"portal_envios", "portal_envios_anexos"} <= tabelas:
        return []
    tem_estado = "portal_etiqueta_stokki" in tabelas
    estado = ("LEFT JOIN portal_etiqueta_stokki s ON s.anexo_id = a.id" if tem_estado
              else "LEFT JOIN (SELECT NULL anexo_id, NULL status, NULL rotulo, 0 tentativas) s ON s.anexo_id = a.id")
    usados = {}
    if tem_estado:
        usados = dict(conn.execute("SELECT codigo_pedido, COUNT(*) FROM portal_etiqueta_stokki GROUP BY codigo_pedido"))
    fora = ",".join("?" * len(TIPOS_FORA))
    rows = conn.execute(f"""
        SELECT a.id, a.envio_id, a.arquivo, e.codigo_pedido, e.cnpj_embarcador,
               a.criado_em, s.status, COALESCE(s.tentativas, 0), s.rotulo
        FROM portal_envios_anexos a JOIN portal_envios e ON e.id = a.envio_id {estado}
        WHERE COALESCE(a.tipo, '') NOT IN ({fora}) AND e.status = 'CRIADO' AND e.codigo_pedido IS NOT NULL
          AND a.criado_em >= datetime(?, ?)
          AND (s.status IS NULL OR s.status = ?)
        ORDER BY a.envio_id, a.id""", (*TIPOS_FORA, agora.strftime("%Y-%m-%d %H:%M:%S"),
                                       f"-{DIAS_JANELA} days", STATUS_PENDENTE)).fetchall()
    alvo = {_digitos(c) for c in cnpjs}
    cols = ("anexo_id", "envio_id", "arquivo", "codigo_pedido", "cnpj_embarcador", "criado_em", "status",
            "tentativas", "rotulo")
    saida = []
    for r in rows:
        c = dict(zip(cols, r))
        if _digitos(c["cnpj_embarcador"]) not in alvo or not _id_do_codigo(c["codigo_pedido"]):
            continue
        if not c["rotulo"]:
            usados[c["codigo_pedido"]] = usados.get(c["codigo_pedido"], 0) + 1
            c["rotulo"] = _rotulo(usados[c["codigo_pedido"]])
        saida.append(c)
    return saida


def _gravar(conn, cand: dict, status: str, erro: str, agora: datetime) -> None:
    garantir_tabela(conn)
    conn.execute("INSERT OR REPLACE INTO portal_etiqueta_stokki (anexo_id, envio_id, codigo_pedido, rotulo, status, "
                 "tentativas, erro, atualizado_em) VALUES (?,?,?,?,?,?,?,?)",
                 (cand["anexo_id"], cand["envio_id"], cand["codigo_pedido"], cand["rotulo"], status,
                  cand["tentativas"], (erro or None) and erro[:900], agora.strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()


def avisar_equipe(config: dict, desistidos: list[dict]) -> None:
    email_cfg = (config or {}).get("email", {}) or {}
    destino = email_cfg.get("email_atendimento") or email_cfg.get("email_responsavel")
    if not destino or not desistidos:
        return
    from email_utils import enviar_email, envelope_html
    linhas = "".join(f"<li><b>{html.escape(str(d['codigo_pedido']))}</b> · {html.escape(d['rotulo'])}: "
                     f"{html.escape(d['erro'])}</li>" for d in desistidos)
    corpo = ("<p>A etiqueta anexada pelo cliente no portal não foi enviada para a aba Documentos do pedido na Stokki.</p>"
             f"<ul>{linhas}</ul>"
             "<p>Baixe o PDF no portal e anexe à mão na Stokki (pedido, aba Documentos). "
             "O sistema não tenta de novo com este mesmo arquivo.</p>")
    enviar_email([destino], f"[Estação de Impressão] {len(desistidos)} etiqueta(s) do portal não anexada(s) na Stokki",
                 envelope_html(corpo), email_cfg)


def _rotulos_da_aba(page) -> set[str]:
    if not page.query_selector("#document"):
        return set()
    saida = set()
    for callout in page.query_selector_all("#document .callout"):
        el = callout.query_selector("p.mb-auto")
        if el:
            saida.add(el.inner_text().strip().lower())
    return saida


def _anexar_na_pagina(page, id_stokki: int, pdf: Path, cand: dict) -> str:
    """Sobe o PDF pelo mesmo caminho do canhoto (expedir_pedidos.anexar_canhoto,
    com outro rotulo). Devolve "" se o rotulo apareceu na aba depois, ou o erro."""
    url = f"{_stokki_documentos().URL_PROVIDER_SHW}/{id_stokki}"
    page.goto(url, wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(400)
    rotulos = _rotulos_da_aba(page)
    if cand["tentativas"] and cand["rotulo"].lower() in rotulos:
        return ""                                   # tentativa anterior subiu e nao foi conferida: nao duplica
    while cand["rotulo"].lower() in rotulos:        # anexo novo nunca assume documento que ja esta na aba
        n = int(re.search(r"(\d+)$", cand["rotulo"]).group(1)) + 1 if re.search(r"\d+$", cand["rotulo"]) else 2
        cand["rotulo"] = f"{ROTULO} {n}"
    rotulo = cand["rotulo"]
    page.click("#document-tab", timeout=8_000)
    page.wait_for_timeout(250)
    for sel in ("a.btn_document.button-stokki", "a.dropdown-item.link-document-tab"):
        try:
            page.click(sel, timeout=5_000)
            break
        except Exception:  # noqa: BLE001
            continue
    else:
        return "botão de anexar documento não encontrado"
    page.wait_for_timeout(200)
    page.fill("#type_document", rotulo)
    with page.expect_file_chooser() as fc:
        page.click("#btn_file", timeout=10_000)
    fc.value.set_files(str(pdf))
    page.wait_for_timeout(500)
    page.click("#btn_document_submit", timeout=15_000)
    page.wait_for_timeout(1500)
    page.goto(url, wait_until="networkidle", timeout=30_000)      # confere: so vale se apareceu
    page.wait_for_timeout(400)
    return "" if rotulo.lower() in _rotulos_da_aba(page) else "a Stokki não mostrou o documento na aba depois do envio"


def _executar_playwright(config: dict, prontos: list[tuple[dict, Path]]) -> dict[int, str]:
    """{anexo_id: erro ("" = anexado)}. Uma sessao da provider pra todos."""
    from playwright.sync_api import sync_playwright
    from stokki import sessao_uso
    sd = _stokki_documentos()

    @sessao_uso.na_vez_da_provider
    def _rodar() -> dict[int, str]:
        resultado = {}
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = sd.nova_pagina(browser)
                sd._login(page, config)
                for cand, pdf in prontos:
                    try:
                        resultado[cand["anexo_id"]] = _anexar_na_pagina(
                            page, _id_do_codigo(cand["codigo_pedido"]), pdf, cand)
                    except Exception as e:  # noqa: BLE001 -- um pedido ruim nao para os outros
                        resultado[cand["anexo_id"]] = f"{type(e).__name__}: {e}"
            finally:
                browser.close()
        return resultado
    return _rodar()


def anexar_etiquetas_do_portal(config: dict, dry_run: bool = False, agora: datetime | None = None,
                               db_path: Path | None = None, pasta_anexos: Path | None = None,
                               executar=None) -> dict:
    """Uma passada. Devolve {"candidatos", "anexadas": [codigo], "falhas": [texto],
    "desistidos": [dict], "simulados": [codigo], "motivo"}. `executar(config,
    prontos)` devolve {anexo_id: erro}; padrao = Playwright na conta provider."""
    resultado = {"candidatos": 0, "anexadas": [], "falhas": [], "desistidos": [], "simulados": [], "motivo": ""}
    cfg = ((config or {}).get("estacao_impressao", {}) or {}).get("anexar_etiqueta_portal", {}) or {}
    if not dry_run and not cfg.get("ativo"):
        resultado["motivo"] = "desligada (estacao_impressao.anexar_etiqueta_portal.ativo)"
        return resultado
    agora = agora or datetime.now()
    so_codigos = {_id_do_codigo(c) for c in (cfg.get("so_codigos") or [])} - {None}
    if cfg.get("so_codigos") and not so_codigos:
        resultado["motivo"] = f"so_codigos sem nenhum código PS-n válido ({cfg['so_codigos']}): nada processado"
        logger.warning(f"Etiqueta do portal: {resultado['motivo']}.")
        return resultado
    pasta_anexos = pasta_anexos or PASTA_ANEXOS

    conn = sqlite3.connect(db_path or DB_PATH, timeout=30)
    try:
        cands = candidatos(conn, agora, cfg.get("cnpjs") or CNPJS_PADRAO)
        if so_codigos:
            cands = [c for c in cands if _id_do_codigo(c["codigo_pedido"]) in so_codigos]
        cands = cands[:MAX_POR_RODADA]
        resultado["candidatos"] = len(cands)
        if not cands:
            return resultado

        prontos = []
        for c in cands:
            pdf = pasta_anexos / c["arquivo"]
            if not pdf.is_file():
                erro = f"arquivo não encontrado ({c['arquivo']})"
                if dry_run:
                    resultado["falhas"].append(f"{c['codigo_pedido']}: {erro}")
                else:
                    _falhou(conn, c, erro, agora, True, resultado)
            elif dry_run:
                logger.info(f"  [TESTE] {c['codigo_pedido']}: anexaria {c['arquivo']} como '{c['rotulo']}'")
                resultado["simulados"].append(c["codigo_pedido"])
            else:
                prontos.append((c, pdf))
        if not prontos:
            return resultado

        try:
            erros = (executar or _executar_playwright)(config, prontos)
        except Exception as e:  # noqa: BLE001 -- Stokki fora: ninguem gasta tentativa
            resultado["motivo"] = f"Stokki indisponível ({e}): {len(prontos)} etiqueta(s) ficam pra próxima rodada"
            logger.warning(f"Etiqueta do portal: {resultado['motivo']}.")
            return resultado
        for c, _pdf in prontos:
            erro = erros.get(c["anexo_id"], "sem resposta da execução")
            if erro:
                _falhou(conn, c, erro, agora, False, resultado)
            else:
                _gravar(conn, c, STATUS_ANEXADA, "", agora)
                resultado["anexadas"].append(c["codigo_pedido"])
                logger.info(f"  {c['codigo_pedido']}: '{c['rotulo']}' na aba Documentos da Stokki.")
        if resultado["desistidos"]:
            try:
                avisar_equipe(config, resultado["desistidos"])
            except Exception as e:  # noqa: BLE001 -- o aviso nao pode derrubar a impressao
                logger.error(f"Etiqueta do portal: aviso da equipe falhou: {e}")
        return resultado
    finally:
        conn.close()


def _falhou(conn, cand: dict, erro: str, agora: datetime, definitivo: bool, resultado: dict) -> None:
    cand["tentativas"] += 1
    desistiu = definitivo or cand["tentativas"] >= MAX_TENTATIVAS
    _gravar(conn, cand, STATUS_ERRO if desistiu else STATUS_PENDENTE, erro, agora)
    logger.warning(f"  {cand['codigo_pedido']} ({cand['rotulo']}): {erro}"
                   + ("" if desistiu else f" -- tenta de novo (tentativa {cand['tentativas']})"))
    resultado["falhas"].append(f"{cand['codigo_pedido']}: {erro}")
    if desistiu:
        resultado["desistidos"].append({**cand, "erro": erro})

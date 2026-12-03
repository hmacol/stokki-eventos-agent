# -*- coding: utf-8 -*-
"""
painel_agentes/etiqueta_cliente_pdf.py

Etiqueta que o cliente (Fabenne) anexa no portal -> paginas 10x15 prontas pra impressora termica.
A Fabenne manda de tudo: etiqueta J&T numa pagina grande com margem, e folha A4 com 4 etiquetas
(2 dos Correios + 2 DACE). Pagina que ja e 10x15 passa como esta. Qualquer outra: acha os blocos
separados por faixa em branco (corte XY na imagem da pagina), recorta cada bloco e ajusta ao
10x15 (gira se estiver deitado, sem deformar). Uma etiqueta por pagina de saida.

Modulo puro (sem Flask, sem banco). Pagina sem tinta nenhuma nao gera etiqueta.
"""
import io

import numpy as np
import pypdfium2 as pdfium
from PIL import Image
from pypdf import PdfReader, PdfWriter

DPI = 300
LARG_PX, ALT_PX = round(10 / 2.54 * DPI), round(15 / 2.54 * DPI)
LARG_PT, ALT_PT = 10 / 2.54 * 72, 15 / 2.54 * 72
ESCALA_DETECCAO = 1.5      # pixels por ponto na imagem usada so pra achar os blocos
LIMIAR_TINTA = 235         # cinza abaixo disso conta como tinta
FAIXA_MIN = 0.008          # faixa em branco que separa blocos: fracao do lado da pagina (~1,7 mm no A4)
BLOCO_MIN = 0.20           # bloco menor que isso (fracao do lado) gruda no vizinho: titulo solto nao vira etiqueta
MARGEM_PT = 4              # folga em volta do bloco recortado
MAX_NIVEL = 4
MAX_BYTES = 15 * 1024 * 1024   # o PDF vem de upload do cliente no portal: nao confiar no tamanho
MAX_PAGINAS = 20
MAX_LADO_PT = 1200             # ~42 cm: acima do A3, nao e etiqueta (e rasterizar isso estoura a memoria)


def _cortes(tinta_1d, faixa_min: int, bloco_min: int):
    """(inicio, fim, [posicoes de corte]) ao longo de um eixo; None se nao ha tinta."""
    idx = np.flatnonzero(tinta_1d)
    if idx.size == 0:
        return None
    ini, fim = int(idx[0]), int(idx[-1]) + 1
    cortes = []                                         # (posicao, largura da faixa em branco)
    for k in np.flatnonzero(np.diff(idx) > 1):
        larg = int(idx[k + 1] - idx[k] - 1)
        if larg >= faixa_min:
            cortes.append((int(idx[k]) + 1 + larg // 2, larg))
    while cortes:                                       # funde blocos pequenos demais com o vizinho
        pos = [ini] + [c[0] for c in cortes] + [fim]
        tam = [pos[i + 1] - pos[i] for i in range(len(pos) - 1)]
        m = min(range(len(tam)), key=tam.__getitem__)
        if tam[m] >= bloco_min:
            break
        vizinhos = [i for i in (m - 1, m) if 0 <= i < len(cortes)]
        cortes.pop(min(vizinhos, key=lambda i: cortes[i][1]))
    return ini, fim, [c[0] for c in cortes]


def _blocos(tinta, y0, y1, x0, x1, nivel=0):
    """Retangulos (y0, y1, x0, x1) de cada bloco de tinta, em ordem de leitura (de cima pra baixo, esquerda pra direita)."""
    alt, larg = tinta.shape
    sub = tinta[y0:y1, x0:x1]
    if not sub.any():
        return []
    if nivel < MAX_NIVEL:
        for eixo in (0, 1):                             # 0: separa por linhas, 1: por colunas
            total = alt if eixo == 0 else larg
            r = _cortes(sub.any(axis=1 - eixo), max(3, int(total * FAIXA_MIN)), int(total * BLOCO_MIN))
            if r and r[2]:
                lim = [r[0]] + r[2] + [r[1]]
                saida = []
                for a, b in zip(lim, lim[1:]):
                    saida += (_blocos(tinta, y0 + a, y0 + b, x0, x1, nivel + 1) if eixo == 0
                              else _blocos(tinta, y0, y1, x0 + a, x0 + b, nivel + 1))
                return saida
    ys, xs = np.flatnonzero(sub.any(axis=1)), np.flatnonzero(sub.any(axis=0))
    return [(y0 + int(ys[0]), y0 + int(ys[-1]) + 1, x0 + int(xs[0]), x0 + int(xs[-1]) + 1)]


def _imagem_do_bloco(pagina, caixa_pt):
    """Renderiza so o bloco (l, t, r, b em pontos, origem no canto de cima) e encaixa numa folha 10x15 em preto e branco."""
    l, t, r, b = caixa_pt
    larg_pt, alt_pt = pagina.get_size()
    l, t = max(0.0, l - MARGEM_PT), max(0.0, t - MARGEM_PT)
    r, b = min(larg_pt, r + MARGEM_PT), min(alt_pt, b + MARGEM_PT)
    escala = min(LARG_PX / (r - l), ALT_PX / (b - t)) if (r - l) <= (b - t) else min(ALT_PX / (r - l), LARG_PX / (b - t))
    img = pagina.render(scale=escala, crop=(l, alt_pt - b, larg_pt - r, t)).to_pil().convert("L")
    if img.width > img.height:                           # deitado: gira pra aproveitar a altura da 10x15
        img = img.rotate(90, expand=True)
    img.thumbnail((LARG_PX, ALT_PX))
    img = img.point(lambda v: 255 if v > 170 else 0)    # preto e branco puro: barra de codigo sem cinza
    folha = Image.new("L", (LARG_PX, ALT_PX), 255)
    folha.paste(img, ((LARG_PX - img.width) // 2, (ALT_PX - img.height) // 2))
    # 1 bit: o PDF grava sem perda (em tons de cinza o PIL usa JPEG e borra a barra do codigo)
    return folha.convert("1", dither=Image.Dither.NONE)


def etiquetas_10x15(conteudo: bytes) -> bytes:
    """PDF 10x15 com uma pagina por etiqueta achada no PDF do cliente. Levanta ValueError se nao for PDF legivel."""
    if len(conteudo) > MAX_BYTES:
        raise ValueError(f"PDF grande demais ({len(conteudo) // 1024 // 1024} MB, limite {MAX_BYTES // 1024 // 1024} MB)")
    try:
        leitor = PdfReader(io.BytesIO(conteudo))
        doc = pdfium.PdfDocument(conteudo)
        n = len(doc)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"PDF ilegivel: {e}")
    if n > MAX_PAGINAS:
        raise ValueError(f"PDF com {n} paginas (limite {MAX_PAGINAS})")
    saida = PdfWriter()
    for i in range(n):
        pagina = doc[i]
        larg_pt, alt_pt = pagina.get_size()
        if max(larg_pt, alt_pt) > MAX_LADO_PT:
            raise ValueError(f"pagina {i + 1} grande demais ({larg_pt:.0f} x {alt_pt:.0f} pt, limite {MAX_LADO_PT})")
        if abs(larg_pt - LARG_PT) < 3 and abs(alt_pt - ALT_PT) < 3:
            saida.add_page(leitor.pages[i])             # ja e 10x15: fica como veio (vetorial)
            continue
        img = pagina.render(scale=ESCALA_DETECCAO).to_pil().convert("L")
        tinta = np.asarray(img) < LIMIAR_TINTA
        for y0, y1, x0, x1 in _blocos(tinta, 0, tinta.shape[0], 0, tinta.shape[1]):
            caixa = (x0 / ESCALA_DETECCAO, y0 / ESCALA_DETECCAO, x1 / ESCALA_DETECCAO, y1 / ESCALA_DETECCAO)
            buf = io.BytesIO()
            _imagem_do_bloco(pagina, caixa).save(buf, format="PDF", resolution=DPI)
            saida.add_page(PdfReader(io.BytesIO(buf.getvalue())).pages[0])
    buf = io.BytesIO()
    saida.write(buf)
    return buf.getvalue()

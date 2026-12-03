# -*- coding: utf-8 -*-
"""
Etiqueta do cliente -> paginas 10x15 (folha com varias etiquetas vira uma pagina por etiqueta).
Rodar (de dentro de painel_agentes): py -3.11 -m unittest test_etiqueta_cliente_pdf -v
"""
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from PIL import Image, ImageDraw  # noqa: E402
from pypdf import PdfReader  # noqa: E402

import etiqueta_cliente_pdf as ecp  # noqa: E402

DPI = 100


def pdf_de_quadros(larg_mm: float, alt_mm: float, quadros: list[tuple], textos: list[tuple] = ()) -> bytes:
    """PDF de uma pagina larg x alt (mm) com quadros (x0, y0, x1, y1 em mm, com moldura e riscos dentro)
    e textos soltos (x, y, str) -- o que sobra da pagina fica em branco."""
    px = lambda mm: round(mm / 25.4 * DPI)  # noqa: E731
    img = Image.new("L", (px(larg_mm), px(alt_mm)), 255)
    d = ImageDraw.Draw(img)
    for x0, y0, x1, y1 in quadros:
        d.rectangle([px(x0), px(y0), px(x1), px(y1)], outline=0, width=3)
        for k in range(1, 6):                                   # "codigo de barras" dentro do quadro
            y = px(y0) + (px(y1) - px(y0)) * k // 7
            d.line([px(x0) + 12, y, px(x1) - 12, y], fill=0, width=5)
    for x, y, txt in textos:
        d.text((px(x), px(y)), txt, fill=0)
    buf = io.BytesIO()
    img.save(buf, format="PDF", resolution=DPI)
    return buf.getvalue()


def tamanhos_mm(pdf: bytes) -> list[tuple]:
    return [(round(float(p.mediabox.width) / 72 * 25.4), round(float(p.mediabox.height) / 72 * 25.4))
            for p in PdfReader(io.BytesIO(pdf)).pages]


class TestEtiquetas10x15(unittest.TestCase):
    def test_folha_a4_com_4_etiquetas_vira_4_paginas(self):
        q = [(10, 10, 100, 140), (110, 10, 200, 140), (10, 155, 100, 285), (110, 155, 200, 285)]
        saida = ecp.etiquetas_10x15(pdf_de_quadros(210, 297, q))
        self.assertEqual(tamanhos_mm(saida), [(100, 150)] * 4)

    def test_etiquetas_empilhadas_em_ordem_de_leitura(self):
        q = [(10, 10, 200, 90), (10, 105, 200, 185), (10, 200, 200, 280)]
        self.assertEqual(len(PdfReader(io.BytesIO(ecp.etiquetas_10x15(pdf_de_quadros(210, 297, q)))).pages), 3)

    def test_pagina_grande_com_uma_etiqueta_e_titulo_solto_continua_uma(self):
        saida = ecp.etiquetas_10x15(pdf_de_quadros(204, 287, [(10, 22, 194, 277)], [(70, 8, "FABENNE - LOJA 235")]))
        self.assertEqual(tamanhos_mm(saida), [(100, 150)])

    def test_pagina_deitada_gira_e_cabe(self):
        saida = ecp.etiquetas_10x15(pdf_de_quadros(297, 210, [(10, 10, 280, 200)]))
        self.assertEqual(tamanhos_mm(saida), [(100, 150)])

    def test_ja_10x15_passa_como_esta(self):
        original = pdf_de_quadros(100, 150, [(3, 3, 97, 147)])
        saida = ecp.etiquetas_10x15(original)
        self.assertEqual(tamanhos_mm(saida), [(100, 150)])
        self.assertEqual(PdfReader(io.BytesIO(saida)).pages[0].extract_text(), PdfReader(io.BytesIO(original)).pages[0].extract_text())

    def test_pagina_em_branco_nao_gera_etiqueta(self):
        saida = ecp.etiquetas_10x15(pdf_de_quadros(210, 297, []))
        self.assertEqual(len(PdfReader(io.BytesIO(saida)).pages), 0)

    def test_nao_pdf_levanta_valueerror(self):
        with self.assertRaises(ValueError):
            ecp.etiquetas_10x15(b"isto nao e pdf")

    def test_limites_contra_pdf_abusivo(self):
        gigante = pdf_de_quadros(2000, 2000, [(10, 10, 1900, 1900)])          # ~5670 pt de lado
        with self.assertRaisesRegex(ValueError, "grande demais"):
            ecp.etiquetas_10x15(gigante)
        with self.assertRaisesRegex(ValueError, "grande demais"):
            ecp.etiquetas_10x15(b"%PDF-1.4" + b"0" * ecp.MAX_BYTES)
        from pypdf import PdfWriter
        w = PdfWriter()
        for _ in range(ecp.MAX_PAGINAS + 1):
            w.add_blank_page(width=288, height=432)
        buf = io.BytesIO()
        w.write(buf)
        with self.assertRaisesRegex(ValueError, "paginas"):
            ecp.etiquetas_10x15(buf.getvalue())

    def test_saida_e_preto_e_branco_puro(self):
        saida = ecp.etiquetas_10x15(pdf_de_quadros(210, 297, [(10, 10, 200, 285)]))
        img = PdfReader(io.BytesIO(saida)).pages[0].images[0].image.convert("L")    # a imagem embutida, sem re-renderizar
        self.assertEqual({c for _, c in img.getcolors(maxcolors=256)}, {0, 255})
        self.assertEqual(img.size, (ecp.LARG_PX, ecp.ALT_PX))


if __name__ == "__main__":
    unittest.main()

import unittest
from stokki.pedidos import _parsear_pagina_detalhe


def _tiles(nfe, conf):
    return ('<div class="vc-tiles"><div class="vc-tile"><div class="vc-tile-label">Volumes na NF-e</div>'
            f'<div class="vc-tile-value">{nfe}</div></div><div class="vc-tile ">'
            '<div class="vc-tile-label">Volumes na conferência</div>'
            f'<div class="vc-tile-value">{conf}</div></div></div>')


class VolumesDetalheTest(unittest.TestCase):
    def test_layout_novo_prefere_conferencia(self):
        d = _parsear_pagina_detalhe(_tiles("8", "10"), 1)
        self.assertEqual((d["quantidade_volumes"], d["fonte_volumes"]), (10, "conferencia"))

    def test_layout_novo_cai_pra_nfe(self):
        d = _parsear_pagina_detalhe(_tiles("8", "Não informado"), 1)
        self.assertEqual((d["quantidade_volumes"], d["fonte_volumes"]), (8, "nfe"))

    def test_layout_antigo_continua(self):
        html = "<strong>Quantidade de volumes informado na conferência:</strong> 5 <br>"
        d = _parsear_pagina_detalhe(html, 1)
        self.assertEqual((d["quantidade_volumes"], d["fonte_volumes"]), (5, "conferencia"))

    def test_sem_numero(self):
        d = _parsear_pagina_detalhe("<html></html>", 1)
        self.assertEqual((d["quantidade_volumes"], d["fonte_volumes"]), (None, None))


if __name__ == "__main__":
    unittest.main()

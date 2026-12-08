# -*- coding: utf-8 -*-
"""
DANFE da nota convertida do Cross nao e gerada pela Stokki (07/12).

Rodar:  py -3.11 -m unittest documentos_pedido.test_danfe_nota_convertida
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_RAIZ = Path(__file__).parent.parent
for _p in (_RAIZ, _RAIZ / "documentos_pedido"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import stokki_documentos as sd  # noqa: E402

XML_CONVERTIDO = (b'<nfeProc><NFe><infNFe Id="NFe' + b"3" * 44 + b'"><det nItem="1"><prod>'
                  b"<cProd>XDDOURADO</cProd><xProd>Mercadoria DOURADO</xProd></prod></det></infNFe></NFe></nfeProc>")
XML_ORIGINAL = (b'<nfeProc><NFe><infNFe Id="NFe' + b"3" * 44 + b'"><det nItem="1"><prod>'
                b"<cProd>1001</cProd><xProd>QUEIJO MINAS</xProd></prod></det><det nItem=\"2\"><prod>"
                b"<cProd>XD77</cProd><xProd>REQUEIJAO</xProd></prod></det></infNFe></NFe></nfeProc>")


class PaginaComBotaoDanfe:
    def query_selector(self, seletor):
        return object() if seletor == ".btn_danfe" else None

    def eval_on_selector(self, seletor, js):
        return "users/1/nota.xml" if seletor == ".btn_danfe" else "token"


class TestDanfeNotaConvertida(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        self.pasta = Path(self.tmp.name)
        self.link = patch.object(sd, "localizar_link_xml_nfe", return_value="https://x/xml/nfe/abc").start()
        self.baixar = patch.object(sd, "baixar_documento").start()
        self.gerar = patch.object(sd, "_gerar_danfe_por_file_url", return_value=self.pasta / "PS-1_DANFE.pdf").start()

    def _xml(self, conteudo: bytes) -> Path:
        caminho = self.pasta / "PS-1_NFe.xml"
        caminho.write_bytes(conteudo)
        return caminho

    def test_nota_convertida_nao_gera_danfe(self):
        self.baixar.return_value = self._xml(XML_CONVERTIDO)
        with self.assertLogs(sd.logger, level="WARNING") as log:
            self.assertEqual(sd.gerar_danfes(PaginaComBotaoDanfe(), "PS-1"), [])
        self.gerar.assert_not_called()
        self.assertIn("XDDOURADO", "\n".join(log.output))

    def test_nota_original_gera_danfe(self):
        self.baixar.return_value = self._xml(XML_ORIGINAL)
        self.assertEqual(sd.gerar_danfes(PaginaComBotaoDanfe(), "PS-1"), [self.pasta / "PS-1_DANFE.pdf"])

    def test_xml_que_nao_deu_pra_ler_segue_gerando(self):
        for caso, link, baixado in (("sem link", None, None), ("download falhou", "https://x/xml/nfe/abc", None),
                                    ("nao e nfe", "https://x/xml/nfe/abc", self._xml(b"<html>login</html>"))):
            with self.subTest(caso=caso):
                self.link.return_value, self.baixar.return_value = link, baixado
                self.assertEqual(len(sd.gerar_danfes(PaginaComBotaoDanfe(), "PS-1")), 1)

    def test_xml_baixado_pra_conferir_nao_fica_na_pasta(self):
        caminho = self._xml(XML_CONVERTIDO)
        self.baixar.return_value = caminho
        sd.gerar_danfes(PaginaComBotaoDanfe(), "PS-1")
        self.assertFalse(caminho.exists())


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
DANFE em PDF gerada do XML original (documentos_pedido/danfe_original.py).

    py -3.11 -m unittest documentos_pedido.test_danfe_original   (da raiz)

O XML e FICTICIO (empresa, CNPJ e chave inventados). Os testes que desenham o PDF
de verdade so rodam onde a biblioteca brazilfiscalreport esta instalada.
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from documentos_pedido import danfe_original as do  # noqa: E402

CHAVE = "35261111222333000181550010000001231000001236"
XML = f"""<?xml version="1.0" encoding="utf-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><NFe xmlns="http://www.portalfiscal.inf.br/nfe">
<infNFe versao="4.00" Id="NFe{CHAVE}">
<ide><cUF>35</cUF><cNF>00000123</cNF><natOp>Venda de teste</natOp><mod>55</mod><serie>1</serie><nNF>123</nNF>
<dhEmi>2026-11-27T15:54:38-03:00</dhEmi><dhSaiEnt>2026-11-27T15:54:00-03:00</dhSaiEnt><tpNF>1</tpNF><idDest>1</idDest>
<cMunFG>3550308</cMunFG><tpImp>1</tpImp><tpEmis>1</tpEmis><cDV>6</cDV><tpAmb>1</tpAmb><finNFe>1</finNFe>
<indFinal>0</indFinal><indPres>9</indPres><procEmi>0</procEmi><verProc>teste</verProc></ide>
<emit><CNPJ>11222333000181</CNPJ><xNome>EMBARCADOR FICTICIO LTDA</xNome><enderEmit><xLgr>Rua de Teste</xLgr><nro>10</nro>
<xBairro>Centro</xBairro><cMun>3550308</cMun><xMun>Sao Paulo</xMun><UF>SP</UF><CEP>01001000</CEP><cPais>1058</cPais>
<xPais>BRASIL</xPais><fone>1130000000</fone></enderEmit><IE>111111111111</IE><CRT>3</CRT></emit>
<dest><CNPJ>44555666000199</CNPJ><xNome>DESTINATARIO FICTICIO LTDA</xNome><enderDest><xLgr>Avenida de Teste</xLgr><nro>200</nro>
<xBairro>Bairro</xBairro><cMun>3550308</cMun><xMun>Sao Paulo</xMun><UF>SP</UF><CEP>02002000</CEP><cPais>1058</cPais>
<xPais>BRASIL</xPais></enderDest><indIEDest>1</indIEDest><IE>222222222222</IE></dest>
<det nItem="1"><prod><cProd>P001</cProd><cEAN>SEM GTIN</cEAN><xProd>PRODUTO DE TESTE UM</xProd><NCM>04032000</NCM>
<CFOP>5102</CFOP><uCom>CX</uCom><qCom>2.0000</qCom><vUnCom>10.0000</vUnCom><vProd>20.00</vProd><cEANTrib>SEM GTIN</cEANTrib>
<uTrib>CX</uTrib><qTrib>2.0000</qTrib><vUnTrib>10.0000</vUnTrib><indTot>1</indTot></prod>
<imposto><ICMS><ICMS00><orig>0</orig><CST>00</CST><modBC>3</modBC><vBC>20.00</vBC><pICMS>12.00</pICMS><vICMS>2.40</vICMS>
</ICMS00></ICMS><PIS><PISNT><CST>06</CST></PISNT></PIS><COFINS><COFINSNT><CST>06</CST></COFINSNT></COFINS></imposto></det>
<det nItem="2"><prod><cProd>P002</cProd><cEAN>SEM GTIN</cEAN><xProd>PRODUTO DE TESTE DOIS</xProd><NCM>04069020</NCM>
<CFOP>5102</CFOP><uCom>KG</uCom><qCom>1.5000</qCom><vUnCom>20.0000</vUnCom><vProd>30.00</vProd><cEANTrib>SEM GTIN</cEANTrib>
<uTrib>KG</uTrib><qTrib>1.5000</qTrib><vUnTrib>20.0000</vUnTrib><indTot>1</indTot></prod>
<imposto><ICMS><ICMS00><orig>0</orig><CST>00</CST><modBC>3</modBC><vBC>30.00</vBC><pICMS>12.00</pICMS><vICMS>3.60</vICMS>
</ICMS00></ICMS><PIS><PISNT><CST>06</CST></PISNT></PIS><COFINS><COFINSNT><CST>06</CST></COFINSNT></COFINS></imposto></det>
<total><ICMSTot><vBC>50.00</vBC><vICMS>6.00</vICMS><vICMSDeson>0.00</vICMSDeson><vFCP>0.00</vFCP><vBCST>0.00</vBCST>
<vST>0.00</vST><vFCPST>0.00</vFCPST><vFCPSTRet>0.00</vFCPSTRet><vProd>50.00</vProd><vFrete>0.00</vFrete><vSeg>0.00</vSeg>
<vDesc>0.00</vDesc><vII>0.00</vII><vIPI>0.00</vIPI><vIPIDevol>0.00</vIPIDevol><vPIS>0.00</vPIS><vCOFINS>0.00</vCOFINS>
<vOutro>0.00</vOutro><vNF>50.00</vNF></ICMSTot></total>
<transp><modFrete>0</modFrete><vol><qVol>3</qVol><esp>CX</esp><pesoL>5.000</pesoL><pesoB>5.500</pesoB></vol></transp>
<pag><detPag><tPag>15</tPag><vPag>50.00</vPag></detPag></pag>
<infAdic><infCpl>Nota ficticia de teste.</infCpl></infAdic>
</infNFe></NFe>
<protNFe versao="4.00"><infProt><tpAmb>1</tpAmb><verAplic>teste</verAplic><chNFe>{CHAVE}</chNFe>
<dhRecbto>2026-11-27T15:54:38-03:00</dhRecbto><nProt>135260000000001</nProt><digVal>AAAA</digVal><cStat>100</cStat>
<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe></nfeProc>
"""
TEM_BIBLIOTECA = importlib.util.find_spec("brazilfiscalreport") is not None


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.pasta = Path(self._tmp.name)
        self.saida = self.pasta / "danfes"
        self.xml = self.pasta / "nota.xml"
        self.xml.write_text(XML, encoding="utf-8")


class TestGerarComGeradorSimulado(_Base):
    def setUp(self):
        super().setUp()
        self.desenhos = []

        def desenhar(xml, destino):
            self.desenhos.append(xml)
            Path(destino).write_bytes(b"%PDF-1.4 simulado")

        patcher = mock.patch.object(do, "_desenhar", desenhar)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pdf_fica_guardado_pelo_numero_da_chave(self):
        pdf = do.gerar(self.xml, self.saida)
        self.assertEqual((pdf, pdf.read_bytes()), (self.saida / f"{CHAVE}.pdf", b"%PDF-1.4 simulado"))
        self.assertEqual(sorted(p.name for p in self.saida.iterdir()), [f"{CHAVE}.pdf"], "nao sobra arquivo temporario")

    def test_segunda_chamada_reaproveita_e_xml_alterado_gera_de_novo(self):
        do.gerar(self.xml, self.saida)
        do.gerar(self.xml, self.saida)
        self.assertEqual(len(self.desenhos), 1)
        futuro = (self.saida / f"{CHAVE}.pdf").stat().st_mtime + 60
        os.utime(self.xml, (futuro, futuro))
        do.gerar(self.xml, self.saida)
        self.assertEqual(len(self.desenhos), 2)

    def test_arquivo_que_nao_e_nfe_ou_nao_existe_devolve_none(self):
        self.xml.write_text("<qualquer>coisa</qualquer>", encoding="utf-8")
        self.assertIsNone(do.gerar(self.xml, self.saida))
        self.assertIsNone(do.gerar(self.pasta / "nao_existe.xml", self.saida))
        self.assertEqual(self.desenhos, [])

    def test_arquivo_grande_demais_nao_e_desenhado(self):
        with mock.patch.object(do, "MAX_BYTES_XML", 100):
            self.assertIsNone(do.gerar(self.xml, self.saida))
        self.assertEqual(self.desenhos, [])

    def test_falha_do_gerador_devolve_none_sem_deixar_lixo(self):
        with mock.patch.object(do, "_desenhar", side_effect=RuntimeError("xml que a biblioteca nao le")):
            self.assertIsNone(do.gerar(self.xml, self.saida))
        self.assertEqual(list(self.saida.iterdir()), [])

    def test_sem_a_biblioteca_instalada_devolve_none(self):
        with mock.patch.object(do, "_desenhar", side_effect=ImportError("No module named 'brazilfiscalreport'")):
            self.assertIsNone(do.gerar(self.xml, self.saida))


@unittest.skipUnless(TEM_BIBLIOTECA, "brazilfiscalreport nao instalada nesta maquina")
class TestGerarDeVerdade(_Base):
    def test_desenha_a_danfe_com_os_itens_da_nota(self):
        from pypdf import PdfReader
        pdf = do.gerar(self.xml, self.saida)
        self.assertIsNotNone(pdf)
        texto = " ".join(p.extract_text() or "" for p in PdfReader(str(pdf)).pages).upper()
        for trecho in ("DANFE", "EMBARCADOR FICTICIO LTDA", "DESTINATARIO FICTICIO LTDA", "PRODUTO DE TESTE UM",
                       "PRODUTO DE TESTE DOIS", "3526 1111 2223 3300 0181 5500 1000 0001 2310 0000 1236"):
            self.assertIn(trecho, texto)


if __name__ == "__main__":
    unittest.main()

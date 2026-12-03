# -*- coding: utf-8 -*-
"""
Documentos fiscais do pedido pela tela /pedidos: conferir, baixar e mandar por
e-mail o XML, a DANFE e o boleto (Hugo, 13/11).

    py -3.11 -m unittest test_documentos_email   (de dentro de painel_agentes/)
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from nucleo import banco  # noqa: E402
import documentos_email as de  # noqa: E402

import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("painel_agentes_app", _AQUI / "painel_agentes.py")
painel_agentes = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = painel_agentes
_spec.loader.exec_module(painel_agentes)

ORIGEM = {"Origin": "http://localhost"}
_XML = '<?xml version="1.0"?><nfeProc><NFe><infNFe><ide><cUF>35</cUF><nNF>{}</nNF></ide></infNFe></NFe></nfeProc>'


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.pasta = Path(self._tmp.name)
        self.pdfs = self.pasta / "pdfs"
        self.xmls = self.pasta / "xml"
        self.pdfs.mkdir()
        self.xmls.mkdir()
        self.db = self.pasta / "dados.db"
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE documentos_processados (hash_conteudo TEXT PRIMARY KEY, origem TEXT, nome_arquivo TEXT,"
                          " tipo TEXT, codigo_pedido TEXT, status TEXT, numero_nf TEXT, numero_parcela INTEGER, processado_em TEXT)")
        self.enviados = []
        # DANFE gerada do XML original (02/12): nos testes o gerador e simulado; so gera onde o teste liga
        self.gera_danfe = False
        self.xmls_desenhados = []
        patcher = mock.patch.object(de.danfe_original, "gerar", self._gerar_danfe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _gerar_danfe(self, caminho_xml):
        if not self.gera_danfe:
            return None
        self.xmls_desenhados.append(Path(caminho_xml))
        pdf = self.pasta / f"gerada_{Path(caminho_xml).stem}.pdf"
        pdf.write_bytes(b"%PDF-1.4 gerada do original")
        return pdf

    def resolver(self, nome):
        caminho = self.pdfs / nome
        return caminho if caminho.is_file() else None

    def doc(self, hash_, tipo, codigo, nf=None, parcela=None, status="ENVIADO", arquivo=True, quando="2026-11-10 08:00:00",
            tamanho=100):
        nome = f"{hash_}.pdf"
        if arquivo:
            (self.pdfs / nome).write_bytes(b"%PDF-" + b"x" * (tamanho - 5))
        self.conn.execute("INSERT INTO documentos_processados VALUES (?, 'stokki', ?, ?, ?, ?, ?, ?, ?)",
                          (hash_, nome, tipo, codigo, status, nf, parcela, quando))
        self.conn.commit()

    def xml(self, ps, nf):
        (self.xmls / f"{ps}.xml").write_text(_XML.format(nf), encoding="utf-8")

    def levantar(self, *codigos):
        return de.levantar(self.conn, list(codigos), self.xmls, self.resolver)

    def falso_email(self, ok=True):
        def enviar(destinatarios, assunto, corpo, config, anexos=None, **k):
            self.enviados.append({"para": destinatarios, "assunto": assunto, "corpo": corpo,
                                  "anexos": [(Path(c).name, n) for c, n in anexos or []]})
            return ok if not callable(ok) else ok(len(self.enviados))
        return enviar

    def enviar(self, itens, emails="financeiro@cliente.com.br", ok=True, **k):
        return de.enviar(self.conn, itens, emails, "ana", {}, enviar_email=self.falso_email(ok), pasta_xml=self.xmls,
                         resolver=self.resolver, agora=datetime(2026, 11, 13, 9, 0), **k)


class TestLevantar(_Base):
    def test_nomes_no_padrao_pedido_pelo_hugo(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="000042372")
        self.doc("h2", "Boleto", "PS-10", nf="42372")
        self.xml("PS-10", "42372")
        (p,) = self.levantar("#PS-10")
        self.assertEqual([a["nome"] for a in p["arquivos"]], ["XML_NF42372.xml", "DANFE_NF42372.pdf", "BOLETO_NF42372.pdf"])
        self.assertEqual(p["faltando"], [])

    def test_boleto_parcelado_ganha_sufixo_na_ordem_da_parcela(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="500")
        self.doc("hb", "Boleto", "PS-10", nf="500", parcela=2)
        self.doc("ha", "Boleto", "PS-10", nf="500", parcela=1)
        (p,) = self.levantar("PS-10")
        nomes = {a["ref"]: a["nome"] for a in p["arquivos"]}
        self.assertEqual((nomes["ha"], nomes["hb"]), ("BOLETO_NF500_1.pdf", "BOLETO_NF500_2.pdf"))
        self.assertEqual(p["faltando"], ["XML"])

    def test_boleto_sem_numero_usa_a_nota_do_pedido_e_sem_nota_nenhuma_usa_o_ps(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="500")
        self.doc("h2", "Boleto", "PS-10")
        self.doc("h3", "Boleto", "PS-11")
        p10, p11 = self.levantar("PS-10", "PS-11")
        self.assertEqual(p10["arquivos"][-1]["nome"], "BOLETO_NF500.pdf")
        self.assertEqual(p11["arquivos"][0]["nome"], "BOLETO_PS-11.pdf")
        self.assertEqual(p11["faltando"], ["XML", "DANFE"])

    def test_numero_da_nota_do_xml_vale_quando_nao_ha_danfe(self):
        self.xml("PS-10", "000777")
        self.doc("h2", "Boleto", "PS-10")
        (p,) = self.levantar("PS-10")
        self.assertEqual([a["nome"] for a in p["arquivos"]], ["XML_NF777.xml", "BOLETO_NF777.pdf"])

    def test_so_entra_documento_enviado_com_arquivo_em_disco_e_do_proprio_pedido(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="1", status="REVISAO_MANUAL")
        self.doc("h2", "Boleto", "PS-10", nf="1", arquivo=False)
        self.doc("h3", "Outro", "PS-10")
        self.doc("h4", "Nota Fiscal", "PS-100", nf="9")
        (p,) = self.levantar("PS-10")
        self.assertEqual(p["arquivos"], [])
        self.assertEqual(p["faltando"], ["XML", "DANFE", "BOLETO"])

    def test_mesma_nota_duas_vezes_fica_so_a_mais_nova_e_notas_diferentes_ficam_as_duas(self):
        self.doc("velho", "Nota Fiscal", "PS-10", nf="1", quando="2026-11-01 08:00:00")
        self.doc("novo", "Nota Fiscal", "PS-10", nf="1", quando="2026-11-02 08:00:00")
        self.doc("outra", "Nota Fiscal", "PS-10", nf="2")
        (p,) = self.levantar("PS-10")
        self.assertEqual(sorted(a["ref"] for a in p["arquivos"]), ["novo", "outra"])

    def test_reentrega_usa_os_documentos_do_original_e_nao_repete(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="1")
        pedidos = self.levantar("PS-10", "PS-10-R2")
        self.assertEqual(len(pedidos), 1)
        self.assertEqual(self.levantar("PS-10-R2")[0]["arquivos"][0]["ref"], "h1")

    def test_codigo_guardado_sem_o_prefixo_ps_tambem_acha(self):
        self.doc("h1", "Nota Fiscal", "10", nf="1")
        self.assertEqual(len(self.levantar("PS-10")[0]["arquivos"]), 1)

    def test_mesmo_nome_em_dois_pedidos_ganha_sufixo(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="1")
        self.doc("h2", "Nota Fiscal", "PS-11", nf="1")
        p10, p11 = self.levantar("PS-10", "PS-11")
        self.assertEqual({p10["arquivos"][0]["nome"], p11["arquivos"][0]["nome"]}, {"DANFE_NF1_1.pdf", "DANFE_NF1_2.pdf"})

    def test_arquivo_so_devolve_referencia_do_proprio_pedido(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="1")
        self.doc("h2", "Nota Fiscal", "PS-11", nf="2")
        self.xml("PS-10", "1")
        caminho, nome = de.arquivo(self.conn, "PS-10", "h1", self.xmls, self.resolver)
        self.assertEqual((caminho.name, nome), ("h1.pdf", "DANFE_NF1.pdf"))
        self.assertEqual(de.arquivo(self.conn, "PS-10", "xml:PS-10", self.xmls, self.resolver)[1], "XML_NF1.xml")
        self.assertIsNone(de.arquivo(self.conn, "PS-10", "h2", self.xmls, self.resolver))
        self.assertIsNone(de.arquivo(self.conn, "PS-10", "xml:PS-11", self.xmls, self.resolver))

    def test_banco_sem_a_tabela_de_documentos_nao_quebra(self):
        self.conn.execute("DROP TABLE documentos_processados")
        self.assertEqual(self.levantar("PS-10")[0]["arquivos"], [])


class TestXmlDoPortal(_Base):
    """02/12 (PS-45502): pedido que entrou pelo portal nao passa pela coleta noturna; o XML
    original esta em dados/portal_envios e a tela nao olhava la."""

    def setUp(self):
        super().setUp()
        self.conn.execute("CREATE TABLE portal_envios (id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_pedido TEXT,"
                          " status TEXT, chave_nfe TEXT, xml_path TEXT)")
        patcher = mock.patch.object(de, "_RAIZ", self.pasta)
        patcher.start()
        self.addCleanup(patcher.stop)

    def envio(self, ps, nf, status="CRIADO", chave="3126" + "1" * 40, arquivo="nota.xml", pasta="dados/portal_envios/111"):
        destino = self.pasta / pasta / arquivo
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(_XML.format(nf), encoding="utf-8")
        self.conn.execute("INSERT INTO portal_envios (codigo_pedido, status, chave_nfe, xml_path) VALUES (?, ?, ?, ?)",
                          (ps, status, chave, f"{pasta}/{arquivo}"))
        self.conn.commit()
        return destino

    def test_pedido_do_portal_sem_coleta_mostra_o_xml_do_portal(self):
        destino = self.envio("PS-10", "68453")
        self.doc("h1", "Nota Fiscal", "PS-10", nf="68453")
        (p,) = self.levantar("#PS-10")
        self.assertEqual([a["nome"] for a in p["arquivos"]], ["XML_NF68453.xml", "DANFE_NF68453.pdf"])
        self.assertEqual(p["faltando"], ["BOLETO"])
        caminho, nome = de.arquivo(self.conn, "PS-10", "xml:PS-10", self.xmls, self.resolver)
        self.assertEqual((caminho, nome), (destino.resolve(), "XML_NF68453.xml"))

    def test_original_do_portal_vale_na_frente_da_coleta(self):
        """A Stokki recebe o XML ja mexido pela regra do embarcador; o original e o do portal."""
        destino = self.envio("PS-10", "1")
        self.xml("PS-10", "1")
        (p,) = self.levantar("PS-10")
        self.assertEqual(p["arquivos"][0]["caminho"], destino.resolve())

    def test_envio_cancelado_duplicado_placeholder_ou_de_outro_pedido_nao_entra(self):
        self.envio("PS-10", "1", status="CANCELADO", arquivo="a.xml")
        self.envio("PS-10", "1", status="DUPLICADO", arquivo="b.xml")
        self.envio("PS-10", "1", chave="99" + "0" * 42, arquivo="c.xml")
        self.envio("PS-10", "1", chave="", arquivo="d.xml")
        self.envio("PS-100", "1", arquivo="e.xml")
        self.assertEqual(self.levantar("PS-10")[0]["faltando"], ["XML", "DANFE", "BOLETO"])

    def test_pedido_de_planilha_nao_vira_xml(self):
        self.envio("PS-10", "1", arquivo="pedidos.xlsx")
        self.assertIn("XML", self.levantar("PS-10")[0]["faltando"])

    def test_caminho_fora_da_pasta_do_portal_nao_e_servido(self):
        self.envio("PS-10", "1", pasta="dados/outra_pasta")
        self.envio("PS-11", "1", pasta="dados/portal_envios/../segredos")
        p10, p11 = self.levantar("PS-10", "PS-11")
        self.assertIn("XML", p10["faltando"])
        self.assertIn("XML", p11["faltando"])

    def test_arquivo_que_sumiu_do_disco_nao_quebra(self):
        self.envio("PS-10", "1").unlink()
        self.assertIn("XML", self.levantar("PS-10")[0]["faltando"])

    def test_nota_diferente_da_danfe_guardada_fica_de_fora(self):
        """NF trocada depois do envio: o XML do portal e o da nota antiga."""
        self.envio("PS-10", "100")
        self.doc("h1", "Nota Fiscal", "PS-10", nf="200")
        (p,) = self.levantar("PS-10")
        self.assertEqual([a["tipo"] for a in p["arquivos"]], ["DANFE"])

    def test_sem_danfe_guardada_o_xml_do_portal_entra_e_da_o_numero_da_nota(self):
        self.envio("PS-10", "000777")
        self.doc("h2", "Boleto", "PS-10")
        (p,) = self.levantar("PS-10")
        self.assertEqual([a["nome"] for a in p["arquivos"]], ["XML_NF777.xml", "BOLETO_NF777.pdf"])

    def test_xml_do_portal_vai_no_email(self):
        self.envio("PS-10", "68453")
        r = self.enviar([{"codigo": "PS-10"}])
        self.assertTrue(r["ok"], r)
        self.assertEqual([n for _, n in self.enviados[0]["anexos"]], ["XML_NF68453.xml"])


class TestNotaOriginalDoCross(_Base):
    """02/12 (Hugo): "e importante que a NF original seja a que apareca nos documentos". Pedido Cross
    nasce na Stokki com a nota convertida (um item, o XD); a coleta noturna guardou essa em 1.712
    pedidos e a DANFE da Stokki de antes da troca tambem e a convertida."""

    CHAVE = "3526" + "7" * 40

    def setUp(self):
        super().setUp()
        self.conn.execute("CREATE TABLE portal_envios (id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_pedido TEXT,"
                          " status TEXT, chave_nfe TEXT, xml_path TEXT)")
        self.conn.execute("CREATE TABLE trocas_nf_pendentes (id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_pedido TEXT,"
                          " chave_nfe TEXT, caminho_xml_original TEXT, status TEXT)")
        self.importador = self.pasta / "importador" / "clientes"
        self.convertidas = set()
        for patcher in (mock.patch.object(de, "_RAIZ", self.pasta),
                        mock.patch.object(de, "PASTA_IMPORTADOR", self.importador),
                        mock.patch.object(de, "_danfe_convertida", lambda c: Path(c).name in self.convertidas)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def nota(self, caminho, nf, itens):
        dets = "".join(f'<det nItem="{i}"><prod><cProd>{c}</cProd><xProd>item</xProd></prod></det>'
                       for i, c in enumerate(itens, 1))
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(f'<?xml version="1.0"?><nfeProc><NFe><infNFe Id="NFe{self.CHAVE}"><ide><nNF>{nf}</nNF></ide>'
                           f"{dets}</infNFe></NFe></nfeProc>", encoding="utf-8")
        return caminho

    def coleta_convertida(self, ps="PS-10", nf="500"):
        return self.nota(self.xmls / f"{ps}.xml", nf, ["XDQUATROESTRELAS"])

    def troca(self, ps, caminho, status="FEITA"):
        self.conn.execute("INSERT INTO trocas_nf_pendentes (codigo_pedido, chave_nfe, caminho_xml_original, status) "
                          "VALUES (?, ?, ?, ?)", (ps, self.CHAVE, str(caminho), status))
        self.conn.commit()

    def xml_mostrado(self, ps="PS-10"):
        (p,) = self.levantar(ps)
        return next((a["caminho"] for a in p["arquivos"] if a["tipo"] == "XML"), None)

    def test_original_da_troca_vale_no_lugar_da_coleta_convertida(self):
        self.coleta_convertida()
        original = self.nota(self.pasta / "dados" / "portal_envios" / "111" / "orig.xml", "500", ["10837-9", "21546-6"])
        for caminho in (original, "dados/portal_envios/111/orig.xml"):   # a fila guarda absoluto e relativo
            self.conn.execute("DELETE FROM trocas_nf_pendentes")
            self.troca("PS-10", caminho)
            self.assertEqual(self.xml_mostrado(), original.resolve())

    def test_troca_que_falhou_tambem_mostra_o_original(self):
        self.coleta_convertida()
        original = self.nota(self.pasta / "dados" / "portal_envios" / "111" / "orig.xml", "500", ["A1"])
        self.troca("PS-10", original, status="ERRO")
        self.assertEqual(self.xml_mostrado(), original.resolve())

    def test_nota_convertida_nunca_aparece_melhor_faltar(self):
        self.coleta_convertida()
        (p,) = self.levantar("PS-10")
        self.assertEqual((p["arquivos"], p["faltando"]), ([], ["XML", "DANFE", "BOLETO"]))

    def test_original_do_importador_por_email_e_achado_pela_chave(self):
        self.coleta_convertida()
        for nome in (f"{self.CHAVE}.xml", f"NFe{self.CHAVE}.xml"):
            original = self.nota(self.importador / "qe" / "dados" / "xmls_extraidos" / nome, "500", ["A1", "B2"])
            self.assertEqual(self.xml_mostrado(), original)
            original.unlink()
        self.nota(self.importador / "qe" / "dados" / "xmls_extraidos" / f"{'8' * 44}.xml", "500", ["A1"])   # outra chave
        self.assertIsNone(self.xml_mostrado())

    def test_convertido_guardado_como_original_tambem_fica_de_fora(self):
        """Dourado 23 e 30/10: o arquivo enviado pelo portal ja era a nota convertida."""
        convertido = self.nota(self.pasta / "dados" / "portal_envios" / "222" / "x.xml", "500", ["XDDOURADO"])
        self.conn.execute("INSERT INTO portal_envios (codigo_pedido, status, chave_nfe, xml_path) VALUES "
                          "('PS-10', 'CRIADO', ?, 'dados/portal_envios/222/x.xml')", (self.CHAVE,))
        self.troca("PS-10", convertido)
        self.assertIsNone(self.xml_mostrado())

    def test_caminho_da_troca_fora_das_pastas_conhecidas_nao_e_servido(self):
        self.troca("PS-10", self.nota(self.pasta / "outra" / "orig.xml", "500", ["A1"]))
        self.assertIsNone(self.xml_mostrado())

    def test_coleta_com_a_nota_de_verdade_continua_aparecendo(self):
        coleta = self.nota(self.xmls / "PS-10.xml", "500", ["A1", "XD9"])   # item XD no meio dos de verdade nao e conversao
        self.assertEqual(self.xml_mostrado(), coleta)

    def test_danfe_da_nota_convertida_some_e_a_original_fica(self):
        self.coleta_convertida()
        self.doc("velha", "Nota Fiscal", "PS-10", nf="500", quando="2026-11-10 17:25:00")   # original, por e-mail
        self.doc("nova", "Nota Fiscal", "PS-10", nf="500", quando="2026-11-10 17:40:00")    # Stokki, item XD
        self.convertidas = {"nova.pdf"}
        (p,) = self.levantar("PS-10")
        self.assertEqual([a["ref"] for a in p["arquivos"]], ["velha"])
        self.convertidas = {"nova.pdf", "velha.pdf"}
        self.assertEqual(self.levantar("PS-10")[0]["faltando"], ["XML", "DANFE", "BOLETO"])

    def test_pedido_que_nao_e_cross_nem_abre_o_pdf_da_danfe(self):
        self.xml("PS-10", "500")
        self.doc("h1", "Nota Fiscal", "PS-10", nf="500")
        with mock.patch.object(de, "_danfe_convertida", side_effect=AssertionError("nao era pra abrir")):
            self.assertEqual(self.levantar("PS-10")[0]["faltando"], ["BOLETO"])


class TestDanfeDoXmlOriginal(_Base):
    """02/12 (Hugo): "a partir do momento em que o cliente lanca o XML eu quero criar um PDF dessa NF e
    incluir em documentos; sempre a nota original, nao as conversoes que fizermos"."""

    def setUp(self):
        super().setUp()
        self.conn.execute("CREATE TABLE portal_envios (id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_pedido TEXT,"
                          " status TEXT, chave_nfe TEXT, xml_path TEXT)")
        patcher = mock.patch.object(de, "_RAIZ", self.pasta)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gera_danfe = True

    def envio(self, ps, nf):
        destino = self.pasta / "dados" / "portal_envios" / "111" / f"{ps}.xml"
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(_XML.format(nf), encoding="utf-8")
        self.conn.execute("INSERT INTO portal_envios (codigo_pedido, status, chave_nfe, xml_path) VALUES (?, 'CRIADO', ?, ?)",
                          (ps, "3126" + "1" * 40, f"dados/portal_envios/111/{ps}.xml"))
        self.conn.commit()
        return destino.resolve()

    def test_xml_do_cliente_sem_danfe_guardada_ja_tem_o_pdf(self):
        original = self.envio("PS-10", "68453")
        (p,) = self.levantar("PS-10")
        self.assertEqual([(a["tipo"], a["nome"], a["ref"]) for a in p["arquivos"]],
                         [("XML", "XML_NF68453.xml", "xml:PS-10"), ("DANFE", "DANFE_NF68453.pdf", "danfe:PS-10")])
        self.assertEqual(p["faltando"], ["BOLETO"])
        self.assertEqual(self.xmls_desenhados, [original])
        caminho, nome = de.arquivo(self.conn, "PS-10", "danfe:PS-10", self.xmls, self.resolver)
        self.assertEqual((caminho.read_bytes(), nome), (b"%PDF-1.4 gerada do original", "DANFE_NF68453.pdf"))

    def test_pdf_do_original_vale_no_lugar_da_danfe_guardada_da_mesma_nota(self):
        self.envio("PS-10", "68453")
        self.doc("stokki", "Nota Fiscal", "PS-10", nf="68453")
        self.doc("outra", "Nota Fiscal", "PS-10", nf="999")       # outra nota do mesmo pedido continua
        self.doc("b1", "Boleto", "PS-10", nf="68453")
        (p,) = self.levantar("PS-10")
        self.assertEqual(sorted(a["ref"] for a in p["arquivos"]), ["b1", "danfe:PS-10", "outra", "xml:PS-10"])

    def test_gerador_que_falha_deixa_a_danfe_guardada_como_estava(self):
        self.envio("PS-10", "68453")
        self.doc("stokki", "Nota Fiscal", "PS-10", nf="68453")
        self.gera_danfe = False
        (p,) = self.levantar("PS-10")
        self.assertEqual([a["ref"] for a in p["arquivos"]], ["xml:PS-10", "stokki"])

    def test_xml_da_coleta_so_gera_quando_nao_ha_danfe_guardada(self):
        self.xml("PS-10", "500")
        self.doc("stokki", "Nota Fiscal", "PS-10", nf="500")
        self.xml("PS-11", "600")
        p10, p11 = self.levantar("PS-10", "PS-11")
        self.assertEqual([a["ref"] for a in p10["arquivos"]], ["xml:PS-10", "stokki"])
        self.assertEqual([a["ref"] for a in p11["arquivos"]], ["xml:PS-11", "danfe:PS-11"])
        self.assertEqual(self.xmls_desenhados, [self.xmls / "PS-11.xml"])

    def test_sem_xml_original_nada_e_gerado(self):
        self.doc("stokki", "Nota Fiscal", "PS-10", nf="500")
        (p,) = self.levantar("PS-10")
        self.assertEqual(([a["ref"] for a in p["arquivos"]], self.xmls_desenhados), (["stokki"], []))

    def test_pdf_do_original_vai_no_email(self):
        self.envio("PS-10", "68453")
        r = self.enviar([{"codigo": "PS-10"}])
        self.assertTrue(r["ok"], r)
        self.assertEqual([n for _, n in self.enviados[0]["anexos"]], ["XML_NF68453.xml", "DANFE_NF68453.pdf"])


class TestDanfeConvertida(unittest.TestCase):
    def test_pdf_que_nao_abre_segue_aparecendo(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruim = Path(tmp) / "ruim.pdf"
            ruim.write_bytes(b"%PDF-xxxx")
            self.assertFalse(de._danfe_convertida(str(ruim)))

    def test_item_xd_no_texto_e_nota_convertida(self):
        self.assertTrue(de._RE_XD_NA_DANFE.search("ALIQ. IPI XDQUATROESTRELAS MERCADORIA QUATRO ESTRELAS 21069030"))
        self.assertFalse(de._RE_XD_NA_DANFE.search("QUEIJO MINAS PADRAO FRACIONADO 0,480 CAIXA XD 12"))


class TestEmails(unittest.TestCase):
    def test_aceita_varios_separadores_e_tira_repetido(self):
        self.assertEqual(de.validar_emails(" A@x.com; b@y.com.br , a@x.com "), ["a@x.com", "b@y.com.br"])

    def test_recusa_vazio_invalido_e_demais(self):
        for texto in ("", "   ", "sem-arroba", "a@b", "a@b.com\nBcc: x@y.com <z>", "a@@b.com", "<a@b.com>"):
            with self.assertRaises(de.ErroDocumentos, msg=texto):
                de.validar_emails(texto)
        with self.assertRaises(de.ErroDocumentos):
            de.validar_emails(",".join(f"p{i}@x.com" for i in range(de.MAX_EMAILS + 1)))


class TestEnviar(_Base):
    ITENS = [{"codigo": "PS-10", "destinatario": "Mercado  Bom ltda"}]

    def test_um_email_com_todos_os_anexos_renomeados_e_registro(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        self.doc("h2", "Boleto", "PS-10", nf="42")
        self.doc("h3", "Nota Fiscal", "PS-11", nf="43")
        self.xml("PS-10", "42")
        r = self.enviar(self.ITENS + [{"codigo": "PS-11", "destinatario": "Mercado Bom LTDA"}])
        self.assertEqual((r["arquivos"], r["partes"], r["emails"]), (4, 1, ["financeiro@cliente.com.br"]))
        self.assertEqual(r["faltando"], {"PS-11": ["XML", "BOLETO"]})
        (e,) = self.enviados
        self.assertEqual(e["para"], ["financeiro@cliente.com.br"])
        self.assertEqual(e["assunto"], "Documentos fiscais - NF 42, 43")
        self.assertEqual(e["anexos"], [("PS-10.xml", "XML_NF42.xml"), ("h1.pdf", "DANFE_NF42.pdf"),
                                       ("h2.pdf", "BOLETO_NF42.pdf"), ("h3.pdf", "DANFE_NF43.pdf")])
        self.assertIn("BOLETO_NF42.pdf", e["corpo"])
        reg = dict(self.conn.execute("SELECT * FROM pedidos_documentos_envios").fetchone())
        self.assertEqual((reg["usuario"], reg["emails"], reg["ok"], reg["partes"], reg["quando"]),
                         ("ana", "financeiro@cliente.com.br", 1, 1, "2026-11-13 09:00:00"))
        self.assertIn("BOLETO_NF42.pdf", reg["arquivos"])

    def test_segundo_envio_lembra_o_email_pelo_destinatario_e_pelo_pedido(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        self.doc("h2", "Nota Fiscal", "PS-20", nf="50")
        de.garantir_tabelas(self.conn)
        self.assertEqual(de.lembrados(self.conn, self.ITENS), [])
        self.enviar(self.ITENS)
        self.assertEqual(de.lembrados(self.conn, [{"codigo": "PS-20", "destinatario": "MERCADO BOM LTDA"}]),
                         ["financeiro@cliente.com.br"])
        self.assertEqual(de.lembrados(self.conn, [{"codigo": "PS-10-R2", "destinatario": ""}]), ["financeiro@cliente.com.br"])
        self.assertEqual(de.lembrados(self.conn, [{"codigo": "PS-20", "destinatario": "Outro Cliente"}]), [])
        self.enviar(self.ITENS, emails="novo@cliente.com.br")
        self.assertEqual(de.lembrados(self.conn, self.ITENS), ["novo@cliente.com.br"])

    def test_lote_so_sugere_o_email_quando_todos_os_pedidos_tem_o_mesmo(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        self.doc("h2", "Nota Fiscal", "PS-20", nf="50")
        outro = {"codigo": "PS-20", "destinatario": "Outro Cliente"}
        self.enviar(self.ITENS)
        self.assertEqual(de.lembrados(self.conn, self.ITENS + [outro]), [])       # o outro cliente nunca recebeu
        self.enviar([outro], emails="b@outro.com.br")
        self.assertEqual(de.lembrados(self.conn, self.ITENS + [outro]), [])       # cada um tem o seu
        mesmo = {"codigo": "PS-30", "destinatario": "MERCADO BOM LTDA"}
        self.assertEqual(de.lembrados(self.conn, self.ITENS + [mesmo]), ["financeiro@cliente.com.br"])

    def test_envia_so_os_documentos_marcados_com_os_nomes_da_conferencia(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        self.doc("h2", "Boleto", "PS-10", nf="42", parcela=1)
        self.doc("h3", "Boleto", "PS-10", nf="42", parcela=2)
        r = self.enviar(self.ITENS, refs=["h3"])
        self.assertEqual(r["arquivos"], 1)
        self.assertEqual(self.enviados[0]["anexos"], [("h3.pdf", "BOLETO_NF42_2.pdf")])
        self.assertEqual(json.loads(self.conn.execute("SELECT arquivos FROM pedidos_documentos_envios").fetchone()[0]),
                         ["BOLETO_NF42_2.pdf"])
        for refs in ([], ["inexistente"]):
            with self.assertRaises(de.ErroDocumentos):
                self.enviar(self.ITENS, refs=refs)
        self.assertEqual(len(self.enviados), 1)

    def _pedido_com_cnpj(self, codigo, cnpj):
        self.conn.execute("CREATE TABLE IF NOT EXISTS nucleo_pedidos (codigo TEXT PRIMARY KEY, destinatario_codigo TEXT)")
        self.conn.execute("INSERT INTO nucleo_pedidos VALUES (?, ?)", (codigo, cnpj))
        self.conn.commit()

    def test_email_fica_lembrado_pelo_cnpj_mesmo_com_nome_e_pedido_diferentes(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        self._pedido_com_cnpj("PS-10", "12.345.678/0001-90")
        self._pedido_com_cnpj("PS-20", "12345678000190")
        self._pedido_com_cnpj("PS-30", "98.765.432/0001-10")
        de.garantir_tabelas(self.conn)
        self.enviar(self.ITENS)
        self.assertEqual(self.conn.execute("SELECT 1 FROM pedidos_documentos_destinos WHERE chave = 'C:12345678000190'").fetchone()[0], 1)
        # outro pedido, nome escrito diferente, mesmo CNPJ
        self.assertEqual(de.lembrados(self.conn, [{"codigo": "PS-20", "destinatario": "Razao Social Nova"}]),
                         ["financeiro@cliente.com.br"])
        # reentrega acha o CNPJ pelo PS original
        self._pedido_com_cnpj("PS-10-R2", None)
        self.assertEqual(de.lembrados(self.conn, [{"codigo": "PS-10-R2", "destinatario": ""}]), ["financeiro@cliente.com.br"])
        # CNPJ diferente nao herda
        self.assertEqual(de.lembrados(self.conn, [{"codigo": "PS-30", "destinatario": "Outro"}]), [])

    def test_divide_em_mais_de_um_email_quando_passa_do_tamanho(self):
        for i in range(3):
            self.doc(f"h{i}", "Nota Fiscal", f"PS-{10 + i}", nf=str(i + 1), tamanho=600)
        r = self.enviar([{"codigo": f"PS-{10 + i}", "destinatario": ""} for i in range(3)], limite_bytes=1300)
        self.assertEqual((r["partes"], [len(e["anexos"]) for e in self.enviados]), (2, [2, 1]))
        self.assertEqual([e["assunto"] for e in self.enviados],
                         ["Documentos fiscais - NF 1, 2 (1/2)", "Documentos fiscais - NF 3 (2/2)"])

    def test_falha_no_envio_avisa_registra_e_nao_lembra_o_email(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        with self.assertRaises(de.ErroDocumentos) as ctx:
            self.enviar(self.ITENS, ok=False)
        self.assertIn("Falha ao enviar", str(ctx.exception))
        self.assertEqual(self.conn.execute("SELECT ok FROM pedidos_documentos_envios").fetchone()[0], 0)
        self.assertEqual(de.lembrados(self.conn, self.ITENS), [])

    def test_recusas_antes_de_enviar(self):
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        for itens, emails in (([], "a@b.com"), (self.ITENS, ""), (self.ITENS, "invalido"),
                              ([{"codigo": "PS-99", "destinatario": ""}], "a@b.com"),
                              ([{"codigo": f"PS-{i}", "destinatario": ""} for i in range(de.MAX_PEDIDOS + 1)], "a@b.com")):
            with self.assertRaises(de.ErroDocumentos):
                self.enviar(itens, emails=emails)
        self.assertEqual(self.enviados, [])


class TestRotas(_Base):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(banco, "DB_PATH", self.db),
                  mock.patch.object(painel_agentes.acesso_telas, "DB_PATH", self.db),
                  mock.patch.object(painel_agentes.contadores_menu, "contadores", return_value={}),
                  mock.patch.object(de, "PASTA_XML", self.xmls),
                  mock.patch.object(de, "resolver_arquivo_local", side_effect=self.resolver),
                  mock.patch.object(de.email_utils, "enviar_email", side_effect=self.falso_email())):
            p.start()
            self.addCleanup(p.stop)
        banco.conectar().close()
        self.doc("h1", "Nota Fiscal", "PS-10", nf="42")
        self.doc("h2", "Boleto", "PS-10", nf="42")
        painel_agentes.app.config["TESTING"] = True
        self.cliente = painel_agentes.app.test_client()
        self.corpo = {"itens": [{"codigo": "#PS-10", "destinatario": "Mercado Bom"}]}

    def _logar(self, nivel):
        with self.cliente.session_transaction() as sess:
            sess["nivel_acesso"] = nivel
            sess["usuario"] = "teste"

    def test_conferir_baixar_e_enviar(self):
        self._logar("atendimento")
        r = self.cliente.post("/api/pedidos/documentos/conferir", json=self.corpo, headers=ORIGEM)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        d = r.get_json()
        (p,) = d["pedidos"]
        self.assertEqual([a["nome"] for a in p["arquivos"]], ["DANFE_NF42.pdf", "BOLETO_NF42.pdf"])
        self.assertEqual((p["faltando"], d["emails_lembrados"], d["partes"]), (["XML"], [], 1))
        self.assertNotIn("caminho", p["arquivos"][0])

        b = self.cliente.get(p["arquivos"][1]["url"])
        self.assertEqual(b.status_code, 200)
        self.assertIn("BOLETO_NF42.pdf", b.headers["Content-Disposition"])
        self.assertTrue(b.data.startswith(b"%PDF-"))
        b.close()

        r = self.cliente.post("/api/pedidos/documentos/enviar", json={**self.corpo, "emails": "fin@cliente.com"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.enviados[0]["para"], ["fin@cliente.com"])
        self.assertEqual(len(self.enviados[0]["anexos"]), 2)
        r = self.cliente.post("/api/pedidos/documentos/enviar", json={**self.corpo, "emails": "fin@cliente.com", "refs": ["h2"]},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.enviados[1]["anexos"], [("h2.pdf", "BOLETO_NF42.pdf")])
        for refs in ("h2", [], [1]):
            r = self.cliente.post("/api/pedidos/documentos/enviar", json={**self.corpo, "emails": "fin@cliente.com", "refs": refs},
                                  headers=ORIGEM)
            self.assertEqual(r.status_code, 400, refs)
        self.assertEqual(len(self.enviados), 2)
        r = self.cliente.post("/api/pedidos/documentos/conferir", json=self.corpo, headers=ORIGEM)
        self.assertEqual(r.get_json()["emails_lembrados"], ["fin@cliente.com"])
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT usuario FROM pedidos_documentos_envios").fetchone()[0], "teste")

    def test_recusas_das_rotas(self):
        self._logar("atendimento")
        ruins = ({}, {"itens": []}, {"itens": "PS-10"}, {"itens": [{"codigo": "../etc"}]}, {"itens": ["PS-10"]},
                 {"itens": [{"codigo": "PS-1"}] * (de.MAX_PEDIDOS + 1)})
        for corpo in ruins:
            for rota in ("conferir", "enviar"):
                r = self.cliente.post(f"/api/pedidos/documentos/{rota}", json=corpo, headers=ORIGEM)
                self.assertEqual(r.status_code, 400, (rota, corpo))
        r = self.cliente.post("/api/pedidos/documentos/enviar", json={**self.corpo, "emails": "ruim"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.assertIn("inválido", r.get_json()["erro"])
        self.assertEqual(self.cliente.get("/api/pedidos/documentos/arquivo?codigo=PS-10&ref=nao-existe").status_code, 404)
        self.assertEqual(self.cliente.get("/api/pedidos/documentos/arquivo?codigo=x&ref=h1").status_code, 404)
        self.assertEqual(self.enviados, [])

    def test_leitura_e_galpao_nao_usam_e_sem_origem_recusa(self):
        for nivel in ("leitura", "galpao", "expedicao"):
            self._logar(nivel)
            for rota in ("conferir", "enviar"):
                r = self.cliente.post(f"/api/pedidos/documentos/{rota}", json={**self.corpo, "emails": "a@b.com"}, headers=ORIGEM)
                self.assertEqual(r.status_code, 403, (nivel, rota))
            self.assertEqual(self.cliente.get("/api/pedidos/documentos/arquivo?codigo=PS-10&ref=h1").status_code, 403)
        self._logar("operador")
        r = self.cliente.post("/api/pedidos/documentos/enviar", json={**self.corpo, "emails": "a@b.com"},
                              headers={"Origin": "http://outro.exemplo"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.enviados, [])


if __name__ == "__main__":
    unittest.main()

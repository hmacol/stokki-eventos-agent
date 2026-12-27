"""Leitura do bloco <address> do destino na pagina do pedido da Stokki.

O cadastro de destinatario feito pelo envio por planilha grava o estado por
extenso, e a Stokki mostra "Sao Paulo - Sao Paulo, 01420-001" (PS-47556, 22/12);
os cadastros antigos mostram "Sao Paulo - SP, 05446-050".

    py -3.11 -m unittest stokki.test_endereco_destino   (da raiz)
"""
import unittest

from bs4 import BeautifulSoup

from stokki.pedidos import _parsear_bloco_address


def _bloco(*linhas: str) -> dict:
    html = "<address>" + "<br>".join(linhas) + "</address>"
    return _parsear_bloco_address(BeautifulSoup(html, "html.parser").address)


def _local(d: dict) -> tuple:
    return d["endereco"], d["cidade"], d["uf"], d["cep"]


class TestEnderecoDestino(unittest.TestCase):
    def test_estado_por_extenso_vira_sigla(self):
        d = _bloco("<strong>Fernando</strong>", "028.945.221-00", "Alameda Jaú 740 - apto 93, Jardim Paulista",
                   "São Paulo - São Paulo, 01420-001", "Telefone: 61991647797", "E-mail: f@x.com")
        self.assertEqual(_local(d), ("Alameda Jaú 740 - apto 93, Jardim Paulista", "São Paulo", "SP", "01420-001"))

    def test_sigla_continua_igual(self):
        d = _bloco("<strong>Leonardo</strong>", "225.189.258-30", "Rua Desembargador Ferreira França 40 - Ap94A, Alto de Pinheiros",
                   "São Paulo - SP, 05446-050", "Telefone: (11) 918 497 969")
        self.assertEqual(_local(d), ("Rua Desembargador Ferreira França 40 - Ap94A, Alto de Pinheiros",
                                     "São Paulo", "SP", "05446-050"))

    def test_cidade_com_hifen_e_estado_sem_acento(self):
        d = _bloco("<strong>X</strong>", "Rua A 1, Centro", "Embu-Guaçu - sao paulo, 06900-000")
        self.assertEqual(_local(d)[1:], ("Embu-Guaçu", "SP", "06900-000"))

    def test_estado_de_varias_palavras_sem_cep(self):
        d = _bloco("<strong>X</strong>", "Rua B 2, Centro", "Campo Grande - Mato Grosso do Sul")
        self.assertEqual(_local(d)[1:], ("Campo Grande", "MS", ""))

    def test_endereco_com_travessao_nao_vira_cidade(self):
        # "apto 93, Jardim Paulista" nao e estado: a linha continua sendo o endereco
        d = _bloco("<strong>X</strong>", "Alameda Jaú 740 - apto 93, Jardim Paulista", "Rio de Janeiro - Rio de Janeiro, 20000-000")
        self.assertEqual(_local(d), ("Alameda Jaú 740 - apto 93, Jardim Paulista", "Rio de Janeiro", "RJ", "20000-000"))


if __name__ == "__main__":
    unittest.main()

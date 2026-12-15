# -*- coding: utf-8 -*-
"""Destinatario do pedido de planilha na Stokki: so vale o cadastro do MESMO CNPJ/CPF.
Caso Vila Zaira (14/12/2026): tres lojas com a mesma razao social e CNPJs diferentes; a busca
pelo nome reaproveitava o cadastro da loja 01 e os pedidos das lojas 03 e 10 saiam com o
endereco dela.

    py -3.11 -m unittest portal_cliente.test_resolver_destinatario -v
"""
import json
import sys
import unittest
from pathlib import Path

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import enviar_stokki as es  # noqa: E402

NOME = "VILA ZAIRA HORTIFRUTI LTDA"
ID_LOJA_01, ID_NOVO = 43036, 50001


class _Resp:
    def __init__(self, status, dados):
        self.status, self.ok, self._dados = status, 200 <= status < 300, dados

    def json(self):
        return self._dados

    def text(self):
        return json.dumps(self._dados)


class _PaginaFalsa:
    """page.context.request da Stokki: a busca acha so o que esta em `achados` ({termo: id});
    o cadastro devolve ID_NOVO."""
    def __init__(self, achados):
        self.achados, self.buscas, self.cadastros = achados, [], []
        pagina = self

        class _Request:
            def get(self, url, params=None, **_):
                termo = (params or {}).get("search")
                pagina.buscas.append(termo)
                if termo in pagina.achados:
                    return _Resp(200, {"success": True, "id": pagina.achados[termo], "name": NOME})
                return _Resp(404, {"errors": ["Endereço não encontrado"]})

            def post(self, url, multipart=None, **_):
                pagina.cadastros.append(multipart)
                return _Resp(200, {"success": True, "id": ID_NOVO})

        class _Context:
            request = _Request()

        self.context = _Context()


def _envio(doc):
    return {"destinatario_doc": doc, "destinatario_nome": NOME, "destinatario_cep": "07115000",
            "destinatario_uf": "SP", "destinatario_endereco": "AVENIDA SALGADO FILHO, 1536",
            "destinatario_bairro": "CENTRO", "destinatario_municipio": "GUARULHOS", "itens_json": "{}"}


class TestResolverDestinatario(unittest.TestCase):
    def test_cnpj_sem_cadastro_nao_reaproveita_outra_filial_de_mesmo_nome(self):
        pagina = _PaginaFalsa({"13.759.045/0001-96": ID_LOJA_01, NOME: ID_LOJA_01})
        dest_id, erro = es._resolver_destinatario(pagina, "61", _envio("13759045000358"), "tok")
        self.assertEqual((dest_id, erro), (str(ID_NOVO), ""))
        self.assertNotIn(NOME, pagina.buscas)                       # nunca procura pelo nome
        self.assertEqual(len(pagina.cadastros), 1)
        self.assertEqual(pagina.cadastros[0]["cnpj_address"], "13.759.045/0003-58")

    def test_cnpj_ja_cadastrado_usa_o_cadastro_e_nao_cria_outro(self):
        pagina = _PaginaFalsa({"13.759.045/0001-96": ID_LOJA_01})
        dest_id, erro = es._resolver_destinatario(pagina, "61", _envio("13759045000196"), "tok")
        self.assertEqual((dest_id, erro), (str(ID_LOJA_01), ""))
        self.assertEqual(pagina.cadastros, [])

    def test_cnpj_cadastrado_sem_pontuacao_tambem_e_achado(self):
        pagina = _PaginaFalsa({"13759045000196": ID_LOJA_01})
        dest_id, erro = es._resolver_destinatario(pagina, "61", _envio("13759045000196"), "tok")
        self.assertEqual((dest_id, erro), (str(ID_LOJA_01), ""))
        self.assertEqual(pagina.cadastros, [])


if __name__ == "__main__":
    unittest.main()

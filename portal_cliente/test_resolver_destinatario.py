# -*- coding: utf-8 -*-
"""Destinatario do pedido de planilha na Stokki: so vale o cadastro do MESMO CNPJ/CPF.
Caso Vila Zaira (14/12/2026): tres lojas com a mesma razao social e CNPJs diferentes; a busca
pelo nome reaproveitava o cadastro da loja 01 e os pedidos das lojas 03 e 10 saiam com o
endereco dela.
Caso PS-47368 (21/12/2026): o mesmo CPF tinha 4 cadastros na Stokki (2 em Sao Paulo, 2 no
Guaruja); a busca por CPF devolve um so (o mais antigo, Sao Paulo) e o pedido saiu pra la com a
planilha dizendo Guaruja. Agora vale o cadastro do mesmo CEP + numero da planilha; sem nenhum,
cadastra um novo.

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


def _linha_tabela(c):
    """Linha da tabela client/transport/address/table como a Stokki devolve (22/12/2026): o
    cadastro inteiro vai nos data-* do botao Editar da coluna action."""
    attrs = {"toggle": "modal", "action": "edit", "id": c["id"], "type": "Destination",
             "cnpj": c.get("cnpj", ""), "cpf": c.get("cpf", ""), "name": c.get("nome", NOME),
             "email": c.get("email", ""), "zip": c["cep"], "street": c.get("rua", "Rua X"), "number": c["numero"],
             "city": c.get("cidade", "São Paulo"), "state": "SP"}
    botao = "<a class=\"btn btn_modal_address\" href=\"#\" " + " ".join(f'data-{k}="{v}"' for k, v in attrs.items()) + ">"
    return {"name": c.get("nome", NOME), "client": "CLIENTE", "city": c.get("cidade", ""), "action": botao}


class _PaginaFalsa:
    """page.context.request da Stokki. address/search acha so o que esta em `achados`
    ({termo: id}); a tabela de enderecos devolve `tabela` (lista de cadastros); o cadastro
    devolve ID_NOVO (ou nenhum id com cadastro_sem_id) e entra na tabela."""
    def __init__(self, achados, tabela=None, tabela_status=200, cadastro_sem_id=False):
        self.achados, self.tabela, self.tabela_status = achados, list(tabela or []), tabela_status
        self.cadastro_sem_id = cadastro_sem_id
        self.buscas, self.buscas_tabela, self.cadastros = [], [], []
        pagina = self

        class _Request:
            def get(self, url, params=None, **_):
                params = params or {}
                if "address/table" in url:
                    pagina.buscas_tabela.append(params.get("input_search"))
                    if pagina.tabela_status != 200:
                        return _Resp(pagina.tabela_status, {"message": "Server Error"})
                    termo = (params.get("input_search") or "").lower()   # a Stokki busca por nome/e-mail
                    linhas = [c for c in pagina.tabela if termo in f'{c.get("nome", NOME)} {c.get("email", "")}'.lower()]
                    return _Resp(200, {"draw": 1, "aaData": [_linha_tabela(c) for c in linhas]})
                termo = params.get("search")
                pagina.buscas.append(termo)
                if termo in pagina.achados:
                    return _Resp(200, {"success": True, "id": pagina.achados[termo], "name": NOME})
                return _Resp(404, {"errors": ["Endereço não encontrado"]})

            def post(self, url, multipart=None, **_):
                pagina.cadastros.append(multipart)
                novo = {"id": str(ID_NOVO), "cnpj": multipart.get("cnpj_address", ""),
                        "cpf": multipart.get("cpf_address", ""), "cep": multipart.get("zip_address", ""),
                        "numero": multipart.get("number_address", ""), "email": multipart.get("email_address", ""),
                        "nome": multipart.get("name_address") or multipart.get("brand_name_address", "")}
                pagina.tabela.append(novo)
                return _Resp(200, {"success": True} if pagina.cadastro_sem_id else {"success": True, "id": ID_NOVO})

        class _Context:
            request = _Request()

        self.context = _Context()


def _envio(doc, cep="07115000", numero="1536", nome=NOME, email=""):
    return {"destinatario_doc": doc, "destinatario_nome": nome, "destinatario_cep": cep,
            "destinatario_uf": "SP", "destinatario_endereco": f"AVENIDA SALGADO FILHO, {numero}",
            "destinatario_bairro": "CENTRO", "destinatario_municipio": "GUARULHOS",
            "itens_json": json.dumps({"destinatario": {"destinatario_logradouro": "AVENIDA SALGADO FILHO",
                                                       "destinatario_numero": numero,
                                                       "destinatario_email": email}})}


LOJA_01 = {"id": str(ID_LOJA_01), "cnpj": "13.759.045/0001-96", "cep": "07115-000", "numero": "1536"}


class TestResolverDestinatario(unittest.TestCase):
    def test_cnpj_sem_cadastro_nao_reaproveita_outra_filial_de_mesmo_nome(self):
        pagina = _PaginaFalsa({"13.759.045/0001-96": ID_LOJA_01, NOME: ID_LOJA_01}, tabela=[LOJA_01])
        dest_id, erro = es._resolver_destinatario(pagina, "61", _envio("13759045000358"), "tok")
        self.assertEqual((dest_id, erro), (str(ID_NOVO), ""))
        self.assertNotIn(NOME, pagina.buscas)                       # nunca procura pelo nome
        self.assertEqual(len(pagina.cadastros), 1)
        self.assertEqual(pagina.cadastros[0]["cnpj_address"], "13.759.045/0003-58")

    def test_cnpj_ja_cadastrado_no_mesmo_endereco_usa_o_cadastro_e_nao_cria_outro(self):
        pagina = _PaginaFalsa({"13.759.045/0001-96": ID_LOJA_01}, tabela=[LOJA_01])
        dest_id, erro = es._resolver_destinatario(pagina, "61", _envio("13759045000196"), "tok")
        self.assertEqual((dest_id, erro), (str(ID_LOJA_01), ""))
        self.assertEqual(pagina.cadastros, [])

    def test_cnpj_cadastrado_sem_pontuacao_tambem_e_achado(self):
        pagina = _PaginaFalsa({"13759045000196": ID_LOJA_01}, tabela=[LOJA_01])
        dest_id, erro = es._resolver_destinatario(pagina, "61", _envio("13759045000196"), "tok")
        self.assertEqual((dest_id, erro), (str(ID_LOJA_01), ""))
        self.assertEqual(pagina.cadastros, [])


CPF, CPF_FMT = "31096266830", "310.962.668-30"
FLAVIA = "Flavia nagliati de donato"
SP_1 = {"id": "41996", "cpf": CPF_FMT, "nome": FLAVIA, "cep": "03319-000", "rua": "Rua Cantagalo", "numero": "958"}
SP_2 = {"id": "42362", "cpf": CPF_FMT, "nome": FLAVIA, "cep": "03319-000", "rua": "Rua Cantagalo", "numero": "958"}
GUARUJA_1 = {"id": "42366", "cpf": CPF_FMT, "nome": FLAVIA, "cep": "11441-000", "rua": "Rua Paraguai", "numero": "276"}
GUARUJA_2 = {"id": "43516", "cpf": CPF_FMT, "nome": FLAVIA, "cep": "11441-000", "rua": "Rua Paraguai", "numero": "276"}


def _envio_flavia():
    return _envio(CPF, cep="11441000", numero="276", nome=FLAVIA)


class TestMesmoCpfOutroEndereco(unittest.TestCase):
    def test_ps_47368_usa_o_cadastro_do_endereco_da_planilha_e_nao_o_da_busca_por_cpf(self):
        pagina = _PaginaFalsa({CPF_FMT: 41996}, tabela=[SP_1, SP_2, GUARUJA_1, GUARUJA_2])
        dest_id, erro = es._resolver_destinatario(pagina, "23", _envio_flavia(), "tok")
        self.assertEqual((dest_id, erro), ("43516", ""))             # o mais novo do Guaruja
        self.assertEqual(pagina.cadastros, [])
        self.assertIn(FLAVIA, pagina.buscas_tabela)

    def test_cpf_so_com_cadastro_em_outro_endereco_cadastra_o_da_planilha(self):
        pagina = _PaginaFalsa({CPF_FMT: 41996}, tabela=[SP_1, SP_2])
        dest_id, erro = es._resolver_destinatario(pagina, "23", _envio_flavia(), "tok")
        self.assertEqual((dest_id, erro), (str(ID_NOVO), ""))
        self.assertEqual(len(pagina.cadastros), 1)
        self.assertEqual(pagina.cadastros[0]["zip_address"], "11441-000")
        self.assertEqual(pagina.cadastros[0]["number_address"], "276")
        self.assertEqual(pagina.cadastros[0]["cpf_address"], CPF_FMT)

    def test_homonimo_de_outro_cpf_no_mesmo_endereco_nao_vale(self):
        outro = {**GUARUJA_1, "id": "40000", "cpf": "111.222.333-44"}
        pagina = _PaginaFalsa({CPF_FMT: 41996}, tabela=[SP_1, outro])
        dest_id, _ = es._resolver_destinatario(pagina, "23", _envio_flavia(), "tok")
        self.assertEqual(dest_id, str(ID_NOVO))

    def test_numero_com_espaco_ou_caixa_diferente_e_o_mesmo(self):
        guaruja = {**GUARUJA_1, "numero": " 276 "}
        pagina = _PaginaFalsa({CPF_FMT: 41996}, tabela=[SP_1, guaruja])
        dest_id, _ = es._resolver_destinatario(pagina, "23", _envio_flavia(), "tok")
        self.assertEqual(dest_id, "42366")

    def test_tabela_fora_do_ar_cadastra_o_endereco_da_planilha(self):
        pagina = _PaginaFalsa({CPF_FMT: 41996}, tabela=[SP_1], tabela_status=500)
        dest_id, erro = es._resolver_destinatario(pagina, "23", _envio_flavia(), "tok")
        self.assertEqual((dest_id, erro), (str(ID_NOVO), ""))
        self.assertEqual(len(pagina.cadastros), 1)

    def test_planilha_sem_numero_segue_com_o_cadastro_achado_pelo_cpf(self):
        envio = _envio(CPF, cep="11441000", numero="", nome=FLAVIA)
        pagina = _PaginaFalsa({CPF_FMT: 41996}, tabela=[SP_1, GUARUJA_1])
        dest_id, _ = es._resolver_destinatario(pagina, "23", envio, "tok")
        self.assertEqual(dest_id, "41996")
        self.assertEqual(pagina.cadastros, [])

    def test_pessoa_fisica_que_nos_cadastramos_e_achada_pelo_email_ou_primeiro_nome(self):
        # o nosso cadastro de pessoa fisica parte o nome (name=Kaiza, last_name=Pinheiro) e a
        # tabela nao casa "Kaiza Pinheiro" inteiro (PS-47369, sondagem de 22/12/2026)
        kaiza = {"id": "43419", "cpf": "174.433.627-06", "nome": "Kaíza", "email": "kaiza@x.com",
                 "cep": "06030-070", "numero": "221"}
        for email in ("kaiza@x.com", ""):
            pagina = _PaginaFalsa({"174.433.627-06": 43419}, tabela=[kaiza])
            envio = _envio("17443362706", cep="06030070", numero="221", nome="Kaíza Pinheiro", email=email)
            dest_id, _ = es._resolver_destinatario(pagina, "23", envio, "tok")
            self.assertEqual(dest_id, "43419", email)
            self.assertEqual(pagina.cadastros, [])

    def test_cadastro_sem_id_na_resposta_pega_o_novo_pela_tabela_e_nao_o_da_busca_por_cpf(self):
        pagina = _PaginaFalsa({CPF_FMT: 41996}, tabela=[SP_1], cadastro_sem_id=True)
        dest_id, erro = es._resolver_destinatario(pagina, "23", _envio_flavia(), "tok")
        self.assertEqual((dest_id, erro), (str(ID_NOVO), ""))


if __name__ == "__main__":
    unittest.main()

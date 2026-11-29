"""Pagina publica do link da consulta de transportadora (embarcador responde sem login).

Rodar (da raiz): py -3.11 -m unittest portal_cliente.test_consulta_transportadora_web -v
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

_AQUI = Path(__file__).parent
sys.path.insert(0, str(_AQUI.parent))
sys.path.insert(0, str(_AQUI))

import bloqueio_area
import consulta_transportadora as ctr
import consulta_transportadora_web as web

SEGREDO = "segredo"
CNPJ_A = "11222333000181"
CNPJ_B = "44555666000172"


def criar_app(db_path):
    app = Flask(__name__, template_folder=str(_AQUI / "templates"), static_folder=str(_AQUI / "static"))
    app.config["TESTING"] = True
    app.add_url_rule("/regioes-logo", "regioes_logo", lambda: ("", 204))  # o base_acesso.html usa
    web.registrar(app, config={}, secret=SEGREDO, db_path=db_path)
    return app


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "t.db"
        conn = ctr.conectar_consultas(self.db)
        conn.execute("CREATE TABLE interno (cnpj_embarcador TEXT, stkkc_id INTEGER, apelido TEXT, nome_remetente TEXT)")
        conn.execute("INSERT INTO interno VALUES (?, 1, 'LOJA A', 'Razao A')", (CNPJ_A,))
        conn.execute("INSERT INTO interno VALUES (?, 2, NULL, 'Razao B')", (CNPJ_B,))
        conn.commit()
        r1 = ctr.registrar_desconhecida(conn, "TRANSP NOVA", "99888777000166", "PS-1", CNPJ_A, 1,
                                        {"destinatario": "Fulano", "cidade": "Campinas", "uf": "SP"})
        r2 = ctr.registrar_desconhecida(conn, "TRANSP NOVA", "99888777000166", "PS-2", CNPJ_B, 2)
        self.tid = r1["transportadora"]["id"]
        self.cid_a, self.cid_b = r1["consulta"]["id"], r2["consulta"]["id"]
        conn.close()
        self.client = criar_app(self.db).test_client()
        # a liberacao das NFs bloqueadas le o dados.db real: aqui so conferimos a chamada
        p = mock.patch.object(bloqueio_area, "liberar_por_transportadora", return_value=[])
        self.liberar = p.start()
        self.addCleanup(p.stop)
        # CEP: sem rede nos testes (None = nao resolve, nao segura)
        p2 = mock.patch.object(web.ct, "consultar_cep", return_value=None)
        self.cep = p2.start()
        self.addCleanup(p2.stop)

    def url(self, cid):
        return f"/transportadora/{ctr.gerar_token(SEGREDO, cid)}"

    def transp(self):
        conn = ctr.conectar_consultas(self.db)
        try:
            return dict(conn.execute("SELECT * FROM transportadoras WHERE id=?", (self.tid,)).fetchone())
        finally:
            conn.close()

    def consulta(self, cid):
        conn = ctr.conectar_consultas(self.db)
        try:
            return dict(conn.execute("SELECT * FROM transportadora_consultas WHERE id=?", (cid,)).fetchone())
        finally:
            conn.close()


class TestPagina(Base):
    def test_get_token_valido_mostra_tres_opcoes(self):
        r = self.client.get(self.url(self.cid_a))
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("A transportadora vem retirar no galpão", html)
        self.assertIn("Levar até a transportadora (redespacho)", html)
        self.assertIn("Entregar no endereço do pedido", html)
        self.assertIn("TRANSP NOVA", html)
        self.assertIn("PS-1", html)
        self.assertNotIn("PS-2", html)  # so os pedidos deste embarcador

    def test_post_retirada_ativa_e_confirma(self):
        r = self.client.post(self.url(self.cid_a), data={"opcao": "retirada", "nome": "Maria"})
        self.assertIn("Resposta registrada", r.get_data(as_text=True))
        t = self.transp()
        self.assertEqual((t["tipo"], t["situacao"]), ("RETIRADA", "ATIVA"))
        c = self.consulta(self.cid_a)
        self.assertEqual(c["respondido_por"], "Maria (LOJA A) pelo link")
        self.assertEqual(c["canal_resposta"], "link")
        # Hugo 29/10: a resposta solta as NFs do portal presas no bloqueio de area
        transp, por, emb = self.liberar.call_args.args
        self.assertEqual((transp["id"], transp["tipo"], por, emb), (self.tid, "RETIRADA", "Maria (LOJA A) pelo link", CNPJ_A))

    def test_apelido_cai_para_nome_remetente(self):
        self.client.post(self.url(self.cid_b), data={"opcao": "entrega", "nome": "Joao"})
        self.assertEqual(self.consulta(self.cid_b)["respondido_por"], "Joao (Razao B) pelo link")

    def test_post_redespacho_sem_numero_volta_com_erro(self):
        r = self.client.post(self.url(self.cid_a), data={
            "opcao": "redespacho", "nome": "Maria", "cep": "13000-000", "logradouro": "Rua X",
            "municipio": "Campinas", "uf": "SP"})
        html = r.get_data(as_text=True)
        self.assertIn("número", html)
        self.assertIn('value="Rua X"', html)  # valores digitados voltam
        self.assertEqual(self.transp()["situacao"], "PENDENTE")

    def test_post_redespacho_completo_grava_terceiros(self):
        r = self.client.post(self.url(self.cid_a), data={
            "opcao": "redespacho", "nome": "Maria", "cep": "13000000", "logradouro": "Rua X", "numero": "10",
            "municipio": "Campinas", "uf": "sp", "bairro": "Centro", "email_transportadora": "t@t.com"})
        self.assertIn("Resposta registrada", r.get_data(as_text=True))
        t = self.transp()
        self.assertEqual((t["tipo"], t["situacao"], t["uf"], t["logradouro"], t["numero"]),
                         ("TERCEIROS", "ATIVA", "SP", "Rua X", "10"))
        # revisao 24/10 (M1): e-mail vindo do link publico nunca entra no cadastro
        self.assertFalse(t["email"])

    def test_email_do_link_e_ignorado_mesmo_com_marcador(self):
        self.client.post(self.url(self.cid_a), data={
            "opcao": "redespacho", "nome": "Maria", "cep": "13000000", "logradouro": "Rua X", "numero": "10",
            "municipio": "Campinas", "uf": "SP", "email_transportadora": "NAO ENVIAR"})
        self.assertFalse(self.transp()["email"])

    def test_formulario_nao_pede_email_da_transportadora(self):
        self.assertNotIn("email_transportadora", self.client.get(self.url(self.cid_a)).get_data(as_text=True))

    def _redespacho_fora_da_area(self, uf="RJ"):
        with mock.patch("envio_pedidos._identificar_area", return_value=[({"id": 0}, "fora_sp")]) as m:
            r = self.client.post(self.url(self.cid_a), data={
                "opcao": "redespacho", "nome": "Maria", "cep": "20000000", "logradouro": "Rua Y", "numero": "5",
                "municipio": "Rio de Janeiro", "uf": uf})
        return r, m

    def test_redespacho_fora_da_area_fica_pendente_para_a_equipe(self):
        # revisao 24/10 (M2): endereco livre nao fura o bloqueio de area
        r, m = self._redespacho_fora_da_area()
        self.assertTrue(m.called)
        self.assertEqual(self.transp()["situacao"], "PENDENTE")
        self.assertIsNone(self.consulta(self.cid_a)["respondido_em"])
        self.assertFalse(self.liberar.called)
        self.assertIn("equipe Fresh Log", r.get_data(as_text=True))
        conn = ctr.conectar_consultas(self.db)
        hist = [dict(x) for x in conn.execute("SELECT * FROM transportadoras_historico WHERE campo='sugestao_link'")]
        conn.close()
        self.assertEqual(len(hist), 1)
        self.assertIn("Rua Y", hist[0]["depois"])

    def test_cep_de_outra_cidade_que_a_digitada_fica_pendente(self):
        # cidade com dia fixo declarada pra passar pela checagem de area
        self.cep.return_value = {"cidade": "Rio de Janeiro", "uf": "RJ"}
        with mock.patch("envio_pedidos._identificar_area", return_value=[]):
            r = self.client.post(self.url(self.cid_a), data={
                "opcao": "redespacho", "nome": "Maria", "cep": "22010000", "logradouro": "Av Atlantica", "numero": "1000",
                "municipio": "Campinas", "uf": "SP"})
        self.assertEqual(self.transp()["situacao"], "PENDENTE")
        self.assertIn("equipe Fresh Log", r.get_data(as_text=True))

    def test_cep_coerente_com_cidade_sem_acento_passa(self):
        self.cep.return_value = {"cidade": "São Paulo", "uf": "SP"}
        with mock.patch("envio_pedidos._identificar_area", return_value=[]):
            self.client.post(self.url(self.cid_a), data={
                "opcao": "redespacho", "nome": "Maria", "cep": "01000000", "logradouro": "Rua X", "numero": "1",
                "municipio": "sao paulo", "uf": "sp"})
        self.assertEqual(self.transp()["situacao"], "ATIVA")

    def test_reenvio_nao_duplica_sugestao_e_reabre_alerta_da_equipe(self):
        self._sql("UPDATE transportadora_consultas SET alerta_equipe_em='2026-10-25T08:00:00' WHERE id=?", (self.cid_a,))
        self._redespacho_fora_da_area()
        self._redespacho_fora_da_area()
        conn = ctr.conectar_consultas(self.db)
        n = conn.execute("SELECT COUNT(*) FROM transportadoras_historico WHERE campo='sugestao_link'").fetchone()[0]
        conn.close()
        self.assertEqual(n, 1)
        self.assertIsNone(self.consulta(self.cid_a)["alerta_equipe_em"])

    def test_redespacho_dentro_da_area_ativa(self):
        with mock.patch("envio_pedidos._identificar_area", return_value=[]):
            self.client.post(self.url(self.cid_a), data={
                "opcao": "redespacho", "nome": "Maria", "cep": "13000000", "logradouro": "Rua X", "numero": "10",
                "municipio": "Campinas", "uf": "SP"})
        self.assertEqual(self.transp()["situacao"], "ATIVA")

    def test_checagem_de_area_que_falha_nao_segura_a_resposta(self):
        with mock.patch("envio_pedidos._identificar_area", side_effect=RuntimeError("sem maps")):
            self.client.post(self.url(self.cid_a), data={
                "opcao": "redespacho", "nome": "Maria", "cep": "13000000", "logradouro": "Rua X", "numero": "10",
                "municipio": "Campinas", "uf": "SP"})
        self.assertEqual(self.transp()["situacao"], "ATIVA")

    def test_post_sem_nome_volta_com_erro(self):
        r = self.client.post(self.url(self.cid_a), data={"opcao": "retirada", "nome": " "})
        self.assertIn("Informe seu nome", r.get_data(as_text=True))
        self.assertEqual(self.transp()["situacao"], "PENDENTE")

    def test_link_de_consulta_ja_respondida_mostra_definido(self):
        self.client.post(self.url(self.cid_b), data={"opcao": "retirada", "nome": "Joao"})
        r = self.client.get(self.url(self.cid_a))
        html = r.get_data(as_text=True)
        self.assertIn("Retirada", html)
        self.assertNotIn("<form", html)

    def test_post_em_ja_respondida_nao_regrava(self):
        self.client.post(self.url(self.cid_b), data={"opcao": "retirada", "nome": "Joao"})
        r = self.client.post(self.url(self.cid_a), data={"opcao": "entrega", "nome": "Maria"})
        self.assertNotIn("<form", r.get_data(as_text=True))
        self.assertEqual(self.transp()["tipo"], "RETIRADA")

    def _sql(self, sql, args=()):
        conn = ctr.conectar_consultas(self.db)
        conn.execute(sql, args)
        conn.commit()
        conn.close()

    def test_inativa_nao_aceita_resposta(self):
        self._sql("UPDATE transportadoras SET situacao='INATIVA' WHERE id=?", (self.tid,))
        html = self.client.get(self.url(self.cid_a)).get_data(as_text=True)
        self.assertNotIn("<form", html)
        self.assertIn("equipe Fresh Log", html)
        r = self.client.post(self.url(self.cid_a), data={"opcao": "retirada", "nome": "Maria"})
        self.assertNotIn("<form", r.get_data(as_text=True))
        t = self.transp()
        self.assertEqual((t["situacao"], t["tipo"]), ("INATIVA", None))

    def test_consulta_ja_respondida_nao_regrava(self):
        self._sql("UPDATE transportadora_consultas SET respondido_em='2026-10-01T10:00:00', respondido_por='X' WHERE id=?",
                  (self.cid_a,))
        r = self.client.post(self.url(self.cid_a), data={"opcao": "retirada", "nome": "Maria"})
        self.assertNotIn("<form", r.get_data(as_text=True))
        self.assertEqual(self.transp()["situacao"], "PENDENTE")
        self.assertEqual(self.consulta(self.cid_a)["respondido_por"], "X")

    def test_conflito_nao_vaza_texto_do_erro(self):
        conn = ctr.conectar_consultas(self.db)
        import transportadoras_cadastro as tc
        tc.criar(conn, {"nome": "OUTRA TRANSP SECRETA", "tipo": "ENTREGA", "situacao": "ATIVA", "cnpj": "99888777000166"},
                 "TELA", "t")
        conn.close()
        r = self.client.post(self.url(self.cid_a), data={"opcao": "retirada", "nome": "Maria"})
        html = r.get_data(as_text=True)
        self.assertNotIn("SECRETA", html)
        self.assertIn("Fale com a equipe Fresh Log", html)

    def test_campos_longos_sao_truncados(self):
        self.client.post(self.url(self.cid_a), data={"opcao": "retirada", "nome": "N" * 500})
        self.assertLessEqual(len(self.consulta(self.cid_a)["respondido_por"]), 120 + len(" (LOJA A) pelo link"))

    def test_html_no_nome_e_escapado(self):
        r = self.client.post(self.url(self.cid_a), data={
            "opcao": "redespacho", "nome": "<script>alert(1)</script>", "logradouro": "<script>x</script>"})
        html = r.get_data(as_text=True)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<script>x</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_token_invalido(self):
        r = self.client.get("/transportadora/lixo")
        self.assertIn("Link inválido", r.get_data(as_text=True))
        self.assertNotIn("<form", r.get_data(as_text=True))

    def test_token_de_consulta_inexistente_e_invalido(self):
        r = self.client.get(self.url(9999))
        self.assertIn("Link inválido", r.get_data(as_text=True))

    def test_token_expirado(self):
        app = Flask(__name__, template_folder=str(_AQUI / "templates"), static_folder=str(_AQUI / "static"))
        app.add_url_rule("/regioes-logo", "regioes_logo", lambda: ("", 204))
        web.registrar(app, config={"consulta_transportadora": {"validade_dias": -1}}, secret=SEGREDO, db_path=self.db)
        r = app.test_client().get(self.url(self.cid_a))
        self.assertIn("Link expirado", r.get_data(as_text=True))

    def test_cep_exige_token_valido(self):
        r = self.client.get("/transportadora/lixo/cep/13000000")
        self.assertEqual(r.status_code, 404)


if __name__ == "__main__":
    unittest.main()

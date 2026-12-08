# -*- coding: utf-8 -*-
"""
Tela 3 do cadastro de produto: fila de aprovacao da equipe.

    py -3.11 -m unittest test_cadastro_produtos   (de dentro de painel_agentes/)
"""
import builtins
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_CONFIG_FALSO = "painel_agentes:\n  usuario: u\n  senha: s\n  secret_key: chave-de-teste\n"
_open_real = builtins.open


def _open_sem_config(arq, *a, **kw):
    # O worktree nao tem config.yaml (segredo): o painel so precisa dele pra subir.
    if Path(str(arq)).name == "config.yaml" and not Path(str(arq)).exists():
        return io.StringIO(_CONFIG_FALSO)
    return _open_real(arq, *a, **kw)


_spec = importlib.util.spec_from_file_location("painel_agentes_app", _AQUI / "painel_agentes.py")
painel_agentes = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = painel_agentes
with mock.patch.object(builtins, "open", _open_sem_config):
    _spec.loader.exec_module(painel_agentes)

import acesso_telas  # noqa: E402
import cadastro_produtos  # noqa: E402
import wms  # noqa: E402
from nucleo import cadastro_produto as cadprod  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
COMPLETO = {"unidade": "UN", "usa_caixas": 1, "qtd_por_caixa": 12, "peso_liquido_kg": 0.3,
            "peso_bruto_kg": 0.35, "comprimento_cm": 10, "largura_cm": 10, "altura_cm": 10}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.banco = Path(self._tmp.name) / "dados.db"
        for alvo in (cadastro_produtos, acesso_telas):
            p = mock.patch.object(alvo, "DB_PATH", self.banco)
            p.start()
            self.addCleanup(p.stop)
        c = acesso_telas.conectar()
        for login, nivel in (("ana", "operador"), ("lia", "leitura"), ("ata", "atendimento")):
            acesso_telas.criar(c, login, login.title(), nivel, "senha123", "teste", (), equipe="Estoque")
        c.execute("UPDATE painel_usuarios SET trocar_senha = 0")
        c.commit()
        c.close()
        self.conn = wms.conectar(self.banco)
        cadprod.garantir_colunas(self.conn)
        self.addCleanup(self.conn.close)
        painel_agentes.app.config["TESTING"] = True
        p = mock.patch.object(builtins, "open", _open_sem_config)   # sem config.yaml no worktree
        p.start()
        self.addCleanup(p.stop)

    def cliente(self, login="ana"):
        cl = painel_agentes.app.test_client()
        r = cl.post("/login", data={"usuario": login, "senha": "senha123"})
        self.assertEqual(r.status_code, 302)
        return cl

    def produto(self, sku="SKU1", estado="PREENCHIDO", **extra):
        cols = {"sku": sku, "descricao": f"Produto <b>{sku}</b>", "embarcador": "OIE", "embarcador_id": 24,
                "ean": "7891234567895", "ncm": "19059090", "unidade": "UN", "origem": "XML",
                "cadastro_estado": estado, "cadastro_xml_nf": "9001", "ativo": 0, "atualizado_em": wms.agora()}
        if estado != "PENDENTE":
            cols.update(COMPLETO)
        cols.update(extra)
        cur = self.conn.execute(f"INSERT INTO wms_produtos ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                                tuple(cols.values()))
        self.conn.commit()
        return cur.lastrowid

    def linha(self, pid):
        return self.conn.execute("SELECT * FROM wms_produtos WHERE id=?", (pid,)).fetchone()

    def eventos(self, pid):
        return [tuple(r) for r in self.conn.execute(
            "SELECT de, para FROM wms_produto_cadastro_eventos WHERE produto_id=? ORDER BY id", (pid,))]


class TestFila(Base):
    def test_lista_filtra_por_estado(self):
        self.produto("AGUARDA", "PREENCHIDO")
        self.produto("PEND", "PENDENTE")
        cl = self.cliente()
        html = cl.get("/cadastro-produtos").get_data(as_text=True)   # padrao: aguardando
        self.assertIn("AGUARDA", html)
        self.assertNotIn("PEND</div>", html)
        html = cl.get("/cadastro-produtos?estado=PENDENTE").get_data(as_text=True)
        self.assertIn("PEND</div>", html)
        self.assertNotIn("AGUARDA</div>", html)
        self.assertIn("Aguardando aprovação · 1", html)
        # busca por texto + descricao do XML renderizada escapada
        html = cl.get("/cadastro-produtos?q=AGUARDA").get_data(as_text=True)
        self.assertIn("&lt;b&gt;AGUARDA", html)
        self.assertNotIn("<b>AGUARDA</b>", html)

    def test_detalhe_mostra_origem_e_alertas(self):
        pid = self.produto("D1", peso_liquido_kg=2.0, peso_bruto_kg=1.0)
        d = self.cliente().get(f"/api/cadastro-produtos/{pid}").get_json()
        origem = {c["chave"]: c["origem"] for c in d["campos"]}
        self.assertEqual(origem["ean"], "XML")
        self.assertEqual(origem["ncm"], "XML")
        self.assertEqual(origem["peso_bruto_kg"], "Cliente")
        self.assertEqual(origem["dun"], "")
        self.assertIn("Peso bruto menor que o peso líquido.", d["alertas"])
        self.assertEqual(self.cliente().get("/api/cadastro-produtos/9999").status_code, 404)

    def test_aprovar_preenchido_vira_aprovado(self):
        pid = self.produto("A1")
        r = self.cliente().post(f"/api/cadastro-produtos/{pid}/aprovar", json={}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.linha(pid)["cadastro_estado"], "APROVADO")
        self.assertEqual(self.eventos(pid), [("PREENCHIDO", "APROVADO")])

    def test_equipe_edita_e_aprova_pendente(self):
        pid = self.produto("E1", "PENDENTE")
        cl = self.cliente()
        r = cl.post(f"/api/cadastro-produtos/{pid}/aprovar", json={"dados": {"unidade": "CX"}}, headers=ORIGEM)
        self.assertEqual(r.status_code, 422)             # ainda falta peso/medidas
        self.assertIn("peso_liquido_kg", r.get_json()["faltando"])
        self.assertEqual(self.linha(pid)["cadastro_estado"], "PENDENTE")
        r = cl.post(f"/api/cadastro-produtos/{pid}/aprovar", json={"dados": {**COMPLETO, "unidade": "CX"}},
                    headers=ORIGEM)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.linha(pid)["cadastro_estado"], "APROVADO")
        self.assertEqual(self.linha(pid)["unidade"], "CX")
        d = cl.get(f"/api/cadastro-produtos/{pid}").get_json()
        origem = {c["chave"]: c["origem"] for c in d["campos"]}
        self.assertEqual(origem["unidade"], "Equipe")
        self.assertEqual(origem["ean"], "XML")

    def test_origem_xml_ate_o_cliente_enviar(self):
        pid = self.produto("O1", "PENDENTE", dun="17891234567892")
        d = self.cliente().get(f"/api/cadastro-produtos/{pid}").get_json()
        origem = {c["chave"]: c["origem"] for c in d["campos"]}
        self.assertEqual(origem["unidade"], "XML")
        self.assertEqual(origem["dun"], "XML")
        pid2 = self.produto("O2")   # PREENCHIDO ja enviado pelo cliente
        self.conn.execute("INSERT INTO wms_produto_cadastro_eventos (produto_id, de, para, por, motivo, criado_em) "
                          "VALUES (?, 'PENDENTE', 'PREENCHIDO', 'cli', '', ?)", (pid2, wms.agora()))
        self.conn.commit()
        d = self.cliente().get(f"/api/cadastro-produtos/{pid2}").get_json()
        origem = {c["chave"]: c["origem"] for c in d["campos"]}
        self.assertEqual(origem["unidade"], "XML/Cliente")
        self.assertEqual(origem["peso_bruto_kg"], "Cliente")

    def test_equipe_so_conta_campo_que_mudou(self):
        pid = self.produto("M1")
        cl = self.cliente()
        r = cl.post(f"/api/cadastro-produtos/{pid}/aprovar",
                    json={"dados": {"unidade": "UN", "peso_bruto_kg": "0,35", "altura_cm": 12}}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        origem = {c["chave"]: c["origem"] for c in r.get_json()["produto"]["campos"]}
        self.assertEqual(origem["altura_cm"], "Equipe")
        self.assertNotEqual(origem["unidade"], "Equipe")
        self.assertNotEqual(origem["peso_bruto_kg"], "Equipe")

    def test_422_faltando_sobre_valores_limpos(self):
        pid = self.produto("F1", "PENDENTE")
        r = self.cliente().post(f"/api/cadastro-produtos/{pid}/aprovar",
                                json={"dados": {"peso_liquido_kg": "  ", "usa_caixas": 0}}, headers=ORIGEM)
        self.assertEqual(r.status_code, 422)
        falta = r.get_json()["faltando"]
        self.assertIn("peso_liquido_kg", falta)
        self.assertNotIn("usa_caixas", falta)
        self.assertNotIn("qtd_por_caixa", falta)

    def test_post_sem_origem_403(self):
        pid = self.produto("S1")
        cl = self.cliente()
        self.assertEqual(cl.post(f"/api/cadastro-produtos/{pid}/aprovar", json={}).status_code, 403)
        self.assertEqual(cl.post(f"/api/cadastro-produtos/{pid}/devolver", json={"motivo": "x"}).status_code, 403)
        self.assertEqual(self.linha(pid)["cadastro_estado"], "PREENCHIDO")

    def test_devolver_sem_motivo_422(self):
        pid = self.produto("V1")
        cl = self.cliente()
        for corpo in ({}, {"motivo": "  "}):
            r = cl.post(f"/api/cadastro-produtos/{pid}/devolver", json=corpo, headers=ORIGEM)
            self.assertEqual(r.status_code, 422)
        self.assertEqual(self.linha(pid)["cadastro_estado"], "PREENCHIDO")
        r = cl.post(f"/api/cadastro-produtos/{pid}/devolver", json={"motivo": "confirme as medidas"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.linha(pid)["cadastro_estado"], "PENDENTE")
        self.assertEqual(self.linha(pid)["cadastro_motivo"], "confirme as medidas")

    def test_corpo_invalido_e_inexistente(self):
        pid = self.produto("C1")
        cl = self.cliente()
        r = cl.post(f"/api/cadastro-produtos/{pid}/devolver", data="[1]", content_type="application/json",
                    headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        r = cl.post(f"/api/cadastro-produtos/{pid}/aprovar", data="[1]", content_type="application/json",
                    headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        r = cl.post("/api/cadastro-produtos/9999/aprovar", json={}, headers=ORIGEM)
        self.assertEqual(r.status_code, 404)
        r = cl.post("/api/cadastro-produtos/9999/devolver", json={"motivo": "x"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 404)

    def test_nivel_sem_acesso_403(self):
        pid = self.produto("N1")
        for login in ("lia", "ata"):
            cl = self.cliente(login)
            self.assertEqual(cl.get("/cadastro-produtos").status_code, 403, login)
            self.assertEqual(cl.get(f"/api/cadastro-produtos/{pid}").status_code, 403, login)
            self.assertEqual(cl.post(f"/api/cadastro-produtos/{pid}/aprovar", json={}, headers=ORIGEM).status_code,
                             403, login)
        self.assertEqual(self.linha(pid)["cadastro_estado"], "PREENCHIDO")

    def test_aprovar_duas_vezes_nao_duplica(self):
        pid = self.produto("DUP")
        cl = self.cliente()
        self.assertEqual(cl.post(f"/api/cadastro-produtos/{pid}/aprovar", json={}, headers=ORIGEM).status_code, 200)
        r = cl.post(f"/api/cadastro-produtos/{pid}/aprovar", json={}, headers=ORIGEM)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.eventos(pid), [("PREENCHIDO", "APROVADO")])
        # corrida: o estado muda entre a leitura da rota e o aprovar do dominio
        pid2 = self.produto("COR")
        real = cadprod.aprovar

        def concorrente(conn, produto_id, por, dados=None):
            real(conn, produto_id, "outra pessoa", dados)
            raise cadprod.ErroCadastro("nao esta em PREENCHIDO", "estado")
        with mock.patch.object(cadprod, "aprovar", concorrente):
            r = cl.post(f"/api/cadastro-produtos/{pid2}/aprovar", json={}, headers=ORIGEM)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.eventos(pid2), [("PREENCHIDO", "APROVADO")])

    def test_tela_aparece_no_menu_so_para_quem_tem_acesso(self):
        self.assertIn("Cadastro de produtos", self.cliente("ana").get("/inicio").get_data(as_text=True))
        self.assertNotIn("Cadastro de produtos", self.cliente("ata").get("/inicio").get_data(as_text=True))
        self.assertIn("cadastro_produtos_tela", acesso_telas.PAGINAS)
        self.assertTrue(acesso_telas.caminho_liberado("/api/cadastro-produtos/3/aprovar", ["cadastro_produtos_tela"]))


if __name__ == "__main__":
    unittest.main()

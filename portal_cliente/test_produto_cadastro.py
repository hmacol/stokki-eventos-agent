# -*- coding: utf-8 -*-
"""
API e telas do cadastro de produto proprio no portal (rotas /api/produtos-cadastro/*
e /produto-cadastro/<id>). Flask test client, banco temporario, sem rede.

    py -3.11 -m unittest portal_cliente.test_produto_cadastro -v
"""
import builtins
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

import auth_cliente as auth  # noqa: E402
import entradas  # noqa: E402
import envio_pedidos as ep  # noqa: E402
from nucleo import cadastro_produto as cp  # noqa: E402

CNPJ, OUTRO = "54993021000184", "22310186000118"
HTTPS = "https://localhost"

_DDL = """CREATE TABLE wms_produtos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, stokki_id INTEGER UNIQUE, sku TEXT, descricao TEXT NOT NULL,
    embarcador TEXT, embarcador_id INTEGER, ean TEXT, dun TEXT, categoria TEXT, unidade TEXT NOT NULL DEFAULT 'UN',
    qtd_por_caixa REAL, peso_liquido_kg REAL, controla_lote INTEGER NOT NULL DEFAULT 1,
    controla_validade INTEGER NOT NULL DEFAULT 1, ativo INTEGER NOT NULL DEFAULT 1, origem TEXT NOT NULL DEFAULT 'STOKKI',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')), temperatura TEXT NOT NULL DEFAULT '')"""


class ProdutoCadastroApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        real_open = builtins.open

        def abrir(arq, *a, **k):  # worktree sem config.yaml (segredo): so o import do app ve um de teste
            if str(arq).endswith("config.yaml") and not Path(arq).exists():
                return io.StringIO("portal_cliente: {secret_key: teste-teste-teste-teste-teste-teste-1234}")
            return real_open(arq, *a, **k)

        try:
            with mock.patch.object(builtins, "open", abrir):
                import app as portal
        except Exception as e:  # noqa: BLE001
            raise unittest.SkipTest(f"app do portal nao importa neste ambiente ({e})")
        cls.portal = portal

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        db = Path(self._tmp.name) / "dados.db"
        self._patches = [mock.patch.object(auth, "DB_PATH", db), mock.patch.object(ep, "DB_PATH", db),
                         mock.patch.object(ep, "_RAIZ", Path(self._tmp.name)),
                         mock.patch.dict(self.portal._CONFIG, {"portal_cliente": {"secret_key": "x"}})]
        for p in self._patches:
            p.start()
        auth.conectar().close()   # cria clientes_portal
        self.conn = entradas.conectar()
        self.conn.execute("CREATE TABLE IF NOT EXISTS interno (cnpj_embarcador TEXT, apelido TEXT, nome_remetente TEXT, "
                          "stkkc_id INTEGER, sender_id INTEGER, email TEXT, notificar_email INTEGER)")
        self.conn.execute("INSERT INTO interno VALUES (?, 'CLIENTE', 'CLIENTE', 48, 1, 'c@t.com', 1)", (CNPJ,))
        self.conn.execute("INSERT INTO interno VALUES (?, 'OUTRO', 'OUTRO', 77, 2, 'o@t.com', 1)", (OUTRO,))
        self.conn.execute(_DDL)
        cp.garantir_colunas(self.conn)
        entradas.definir_entradas_ativo(self.conn, CNPJ, True)
        self.pid = self._produto(48, "SKU-A")
        self.alheio = self._produto(77, "SKU-X")
        self.cli = self._logar(CNPJ)

    def tearDown(self):
        self.conn.close()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _produto(self, emb_id, sku, estado="PENDENTE"):
        pid = cp.criar_pendente_do_xml(self.conn, emb_id, "X", {"sku": sku, "descricao": f"Produto {sku}", "ean": "7890000000017",
                                                                   "unidade": "UN", "ncm": "21039091"}, "9001")
        if estado != "PENDENTE":
            self.conn.execute("UPDATE wms_produtos SET cadastro_estado=? WHERE id=?", (estado, pid))
            self.conn.commit()
        return pid

    def _logar(self, cnpj):
        conta = auth.definir_pin(self.conn, cnpj, "123456")
        cli = self.portal.app.test_client()
        with cli.session_transaction(base_url=HTTPS) as s:
            s["cnpj"], s["v"] = cnpj, auth.versao_conta(conta)
        return cli

    def _get(self, pid=None):
        return self.cli.get(f"/api/produtos-cadastro/{pid or self.pid}", base_url=HTTPS)

    def _post(self, rota, corpo=None, pid=None, **kw):
        return self.cli.post(f"/api/produtos-cadastro/{pid or self.pid}/{rota}", json=corpo or {}, base_url=HTTPS, **kw)

    def _estado(self, pid=None):
        return self.conn.execute("SELECT cadastro_estado FROM wms_produtos WHERE id=?", (pid or self.pid,)).fetchone()[0]

    COMPLETO = {"unidade": "UN", "usa_caixas": 0, "peso_liquido_kg": "0,340", "peso_bruto_kg": "0,4",
                "comprimento_cm": "10", "largura_cm": "8", "altura_cm": "6"}

    def test_cliente_le_o_proprio_produto(self):
        r = self._get()
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertEqual((j["sku"], j["estado"], j["editavel"]), ("SKU-A", "PENDENTE", True))
        self.assertIn("peso_bruto_kg", j["faltando"])

    def test_cliente_nao_le_produto_de_outro_embarcador_404(self):
        self.assertEqual(self._get(self.alheio).status_code, 404)
        self.assertEqual(self._post("rascunho", self.COMPLETO, pid=self.alheio).status_code, 404)
        self.assertEqual(self._post("enviar", pid=self.alheio).status_code, 404)
        self.assertEqual(self.cli.get(f"/produto-cadastro/{self.alheio}", base_url=HTTPS).status_code, 404)
        self.assertEqual(self._estado(self.alheio), "PENDENTE")

    def test_rascunho_salva_e_normaliza_virgula(self):
        r = self._post("rascunho", {"peso_liquido_kg": "0,340", "comprimento_cm": "12,5"})
        self.assertEqual(r.status_code, 200, r.get_json())
        row = self.conn.execute("SELECT peso_liquido_kg, comprimento_cm FROM wms_produtos WHERE id=?", (self.pid,)).fetchone()
        self.assertEqual((row[0], row[1]), (0.34, 12.5))
        self.assertEqual(self._estado(), "PENDENTE")

    def test_rascunho_numero_invalido_422_por_campo(self):
        r = self._post("rascunho", {"peso_liquido_kg": "abc", "largura_cm": "-3"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(set(r.get_json()["erros"]), {"peso_liquido_kg", "largura_cm"})

    def test_enviar_sem_peso_bruto_422_com_lista(self):
        dados = dict(self.COMPLETO)
        del dados["peso_bruto_kg"]
        r = self._post("enviar", {"dados": dados})
        self.assertEqual(r.status_code, 422)
        j = r.get_json()
        self.assertEqual(j["faltando"], ["peso_bruto_kg"])
        self.assertEqual(j["erros"]["peso_bruto_kg"], "Informe o peso bruto.")
        self.assertEqual(self._estado(), "PENDENTE")

    def test_enviar_ok_vira_preenchido(self):
        r = self._post("enviar", {"dados": self.COMPLETO})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["produto"]["estado"], "PREENCHIDO")
        self.assertEqual(self._estado(), "PREENCHIDO")

    def test_editar_depois_de_enviar_409(self):
        self._post("enviar", {"dados": self.COMPLETO})
        self.assertEqual(self._post("rascunho", {"peso_bruto_kg": "9"}).status_code, 409)
        # duplo clique no Enviar: idempotente, sem 500
        self.assertEqual(self._post("enviar").status_code, 409)
        self.assertEqual(self._get().status_code, 200)   # "Ver dados" continua abrindo

    def test_aprovado_nao_edita_409(self):
        for estado in ("APROVADO", "NA_STOKKI"):
            pid = self._produto(48, f"SKU-{estado}", estado)
            self.assertEqual(self._post("rascunho", {"peso_bruto_kg": "9"}, pid=pid).status_code, 409, estado)
            self.assertEqual(self._post("enviar", pid=pid).status_code, 409, estado)
            self.assertEqual(self._estado(pid), estado)

    def test_sem_csrf_recusa(self):
        for rota in ("rascunho", "enviar"):
            r = self._post(rota, self.COMPLETO, headers={"Origin": "https://evil.example"})
            self.assertEqual(r.status_code, 403, rota)
        self.assertEqual(self._estado(), "PENDENTE")

    def test_aba_desligada_recusa(self):
        entradas.definir_entradas_ativo(self.conn, CNPJ, False)
        self.assertEqual(self._get().status_code, 403)
        self.assertEqual(self._post("rascunho", self.COMPLETO).status_code, 403)
        self.assertEqual(self.cli.get(f"/produto-cadastro/{self.pid}", base_url=HTTPS).status_code, 403)

    def test_sem_login_401(self):
        r = self.portal.app.test_client().get(f"/api/produtos-cadastro/{self.pid}", base_url=HTTPS)
        self.assertEqual(r.status_code, 401)

    def test_tela_2_renderiza_com_os_textos_da_previa(self):
        r = self.cli.get(f"/produto-cadastro/{self.pid}", base_url=HTTPS)
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        for texto in ("Finalizar cadastro", "Veio da nota fiscal",
                      "Esse produto vem em caixa fechada?", "Unidades por caixa", "Peso líquido (kg)", "Peso bruto (kg)",
                      "Salvar rascunho", "Enviar pra aprovação", "Produto SKU-A", "/api/produtos-cadastro/"):
            self.assertIn(texto, html)
        self.assertNotIn('action="/', html)

    def test_tela_2_aprovacao_so_leitura(self):
        self._post("enviar", {"dados": self.COMPLETO})
        html = self.cli.get(f"/produto-cadastro/{self.pid}", base_url=HTTPS).get_data(as_text=True)
        self.assertIn('data-editavel="0"', html)
        self.assertIn("Enviado pra aprovação", html)

    def test_tela_1_traz_coluna_cadastro_e_botao_travado(self):
        html = self.cli.get("/?aba=entradas", base_url=HTTPS).get_data(as_text=True)
        for texto in ("EM APROVAÇÃO", "PENDENTE", "NA STOKKI", "Criar pedido de entrada", "Preencher", "produto-cadastro"):
            self.assertIn(texto, html)
        # o botao nasce travado, usa produtos_pendentes e os links abrem em nova aba (a analise da nota so vive na pagina)
        self.assertIn('<button type="button" class="botao" disabled>Criar pedido de entrada</button>', html)
        self.assertIn("r.produtos_pendentes", html)
        self.assertIn("target=\"_blank\" rel=\"noopener\"", html)
        self.assertIn("Falta: ", html)
        self.assertIn("usa caixa?", html)

    def test_produto_legado_sem_estado_404(self):
        self.conn.execute("UPDATE wms_produtos SET cadastro_estado = NULL WHERE id = ?", (self.pid,))
        self.conn.commit()
        self.assertEqual(self._get().status_code, 404)
        self.assertEqual(self._post("rascunho", self.COMPLETO).status_code, 404)
        self.assertEqual(self.cli.get(f"/produto-cadastro/{self.pid}", base_url=HTTPS).status_code, 404)

    def test_corpo_que_nao_e_objeto_400(self):
        for rota in ("rascunho", "enviar"):
            self.assertEqual(self._post(rota, [1, 2]).status_code, 400, rota)
        self.assertEqual(self._post("enviar", {"dados": [1]}).status_code, 400)
        self.assertEqual(self._estado(), "PENDENTE")

    def test_embarcador_fora_da_tabela_interno_404_sem_500(self):
        with mock.patch.object(self.portal.envios, "config_stokki_cliente", side_effect=ep.ErroEnvio("sem interno")):
            self.assertEqual(self._get().status_code, 404)
            self.assertEqual(self._post("enviar", {"dados": self.COMPLETO}).status_code, 404)

    def test_409_de_corrida_devolve_o_estado_atual(self):
        def corrida(conn, pid, por):
            conn.execute("UPDATE wms_produtos SET cadastro_estado='APROVADO' WHERE id=?", (pid,))
            conn.commit()
            raise cp.ErroCadastro("nao esta em PENDENTE", "estado")
        with mock.patch.object(self.portal.prod_cad.cadprod, "enviar_para_aprovacao", side_effect=corrida):
            r = self._post("enviar", {"dados": self.COMPLETO})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["estado"], "APROVADO")


if __name__ == "__main__":
    unittest.main()

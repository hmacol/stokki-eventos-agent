"""Modal Notificacoes do portal num navegador de verdade (Playwright/Chromium).

Os testes de API nao executam o JS do modal; este abre o modal, tira um e-mail
de um aviso, salva e reabre. Pula se o Playwright/Chromium nao estiver instalado.

Rodar (da raiz, sozinho): py -3.11 -m unittest portal_cliente.test_notificacoes_modal_navegador
"""

import builtins
import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
sys.path.insert(0, str(_AQUI.parent))
sys.path.insert(0, str(_AQUI))

CNPJ_A = "11111111000111"


def _importar_portal():
    real_open = builtins.open

    def abrir(arq, *a, **k):  # worktree sem config.yaml (segredo): so o import do app ve um de teste
        if str(arq).endswith("config.yaml") and not Path(arq).exists():
            return io.StringIO("portal_cliente: {secret_key: teste-teste-teste-teste-teste-teste-1234}")
        return real_open(arq, *a, **k)

    with mock.patch.object(builtins, "open", abrir):
        import app as portal
    return portal


class TestModalNotificacoesNoNavegador(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
            from werkzeug.serving import make_server
            cls.portal = _importar_portal()
        except Exception as e:  # noqa: BLE001
            raise unittest.SkipTest(f"sem Playwright ou portal nao importa ({e})")
        import preferencias_notificacao as pn
        cls.pn = pn
        portal = cls.portal
        cls._tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls._tmp.name) / "dados.db"
        cls._patch = mock.patch.object(portal.auth, "DB_PATH", cls.db)
        cls._patch.start()
        conn = portal.auth.conectar()
        conn.execute("CREATE TABLE interno (cnpj_embarcador TEXT PRIMARY KEY, nome_remetente TEXT, apelido TEXT, "
                     "email TEXT, notificar_email INTEGER NOT NULL DEFAULT 1, sender_id INTEGER, stkkc_id INTEGER)")
        conn.execute("INSERT INTO interno VALUES (?,?,?,?,?,?,?)",
                     (CNPJ_A, "Alfa LTDA", "Alfa", "a@alfa.com; b@alfa.com", 1, 101, 9001))
        conn.commit()
        portal.auth.definir_pin(conn, CNPJ_A, "123456")
        versao = portal.auth.versao_conta(portal.auth.buscar_conta(conn, CNPJ_A))
        conn.close()

        app = portal.app
        app.config["SESSION_COOKIE_SECURE"] = False
        try:
            app.add_url_rule("/_teste_modal_notificacoes", "_teste_modal_notificacoes", lambda: __import__("flask").render_template_string(
                '<!doctype html><html><head><meta charset="utf-8"></head><body>'
                '<button id="btn-notificacoes" type="button">Notificações</button>'
                '{% include "_notificacoes.html" %}</body></html>'))
        except AssertionError as e:
            raise unittest.SkipTest(f"app ja atendeu requisicoes neste processo; rode este teste sozinho ({e})")
        cls.cookie = app.session_interface.get_signing_serializer(app).dumps({"cnpj": CNPJ_A, "v": versao})
        cls.server = make_server("127.0.0.1", 0, app)
        cls.porta = cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        try:
            cls._pw = sync_playwright().start()
            cls.navegador = cls._pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            cls.server.shutdown()
            raise unittest.SkipTest(f"Chromium do Playwright indisponivel ({e})")

    @classmethod
    def tearDownClass(cls):
        cls.navegador.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls._patch.stop()
        cls._tmp.cleanup()

    def _pagina(self):
        ctx = self.navegador.new_context()
        self.addCleanup(ctx.close)
        ctx.add_cookies([{"name": self.portal.app.config.get("SESSION_COOKIE_NAME", "session"),
                          "value": self.cookie, "domain": "127.0.0.1", "path": "/"}])
        erros = []
        pagina = ctx.new_page()
        pagina.on("pageerror", lambda e: erros.append(str(e)))
        pagina.goto(f"http://127.0.0.1:{self.porta}/_teste_modal_notificacoes")
        return pagina, erros

    def _abrir_modal(self, pagina):
        pagina.click("#btn-notificacoes")
        pagina.wait_for_selector("#ntf-lista .ntf-chave, #ntf-status.erro", timeout=5000)
        self.assertNotIn("erro", pagina.get_attribute("#ntf-status", "class") or "",
                         "modal abriu com erro: " + pagina.inner_text("#ntf-status"))

    def test_abre_tira_um_email_salva_e_reabre(self):
        pagina, erros = self._pagina()
        self._abrir_modal(pagina)
        self.assertEqual(erros, [])
        self.assertNotIn("erro", pagina.get_attribute("#ntf-status", "class") or "")
        caixa = '.ntf-etiquetas[data-tipo="nfs_em_rota"]'
        pagina.click(caixa + ' [data-acao="abrir"]')
        pagina.click(caixa + ' .ntf-etq[data-email="b@alfa.com"]')
        self.assertEqual(pagina.get_attribute(caixa + ' .ntf-etq[data-email="b@alfa.com"]', "aria-pressed"), "false")
        pagina.click("#ntf-salvar")
        pagina.wait_for_function("document.getElementById('ntf-status').textContent.includes('salvas')", timeout=5000)
        conn = self.portal.auth.conectar()
        try:
            self.assertEqual(self.pn.ler(conn, CNPJ_A)["exclusoes"], {"nfs_em_rota": ["b@alfa.com"]})
        finally:
            conn.close()
        pagina.reload()
        self._abrir_modal(pagina)
        self.assertEqual(pagina.get_attribute(caixa + ' .ntf-etq[data-email="b@alfa.com"]', "aria-pressed"), "false")
        self.assertEqual(erros, [])


if __name__ == "__main__":
    unittest.main()

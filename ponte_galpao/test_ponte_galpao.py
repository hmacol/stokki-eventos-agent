# -*- coding: utf-8 -*-
"""
Ponte do galpao: servidor local que imprime o PDF da etiqueta na Elgin (e, na etapa 2, le a balanca).
Rodar (da raiz): py -3.11 -m unittest ponte_galpao.test_ponte_galpao -v
"""
import http.client
import json
import os
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from ponte_galpao import servidor  # noqa: E402

TOKEN = "token-de-teste-123"
ORIGEM = "https://app.freshhub.com.br"
PDF = b"%PDF-1.4\n%fake\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.impressoes = []
        self.falha = None
        self.arquivos = []

        def impressora_falsa(caminho, impressora):
            self.arquivos.append(caminho)
            if self.falha:
                raise self.falha
            self.impressoes.append((impressora, Path(caminho).read_bytes()))

        cfg = {"porta": 0, "token": TOKEN, "impressora": "Elgin L42PRO", "origens": [ORIGEM]}
        self.srv = servidor.criar_servidor(cfg, imprimir=impressora_falsa)
        self.porta = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, metodo, caminho, corpo=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=5)
        try:
            c.request(metodo, caminho, body=corpo, headers=headers or {})
            r = c.getresponse()
            dados = r.read()
            return r.status, dict(r.getheaders()), (json.loads(dados) if dados else None)
        finally:
            c.close()

    def imprimir(self, corpo=PDF, token=TOKEN, origem=ORIGEM):
        h = {"Content-Type": "application/pdf"}
        if token is not None:
            h["X-Token"] = token
        if origem is not None:
            h["Origin"] = origem
        return self.req("POST", "/imprimir", corpo, h)


class Saude(Base):
    def test_saude_ok(self):
        status, _, j = self.req("GET", "/saude", headers={"Origin": ORIGEM})
        self.assertEqual(status, 200)
        self.assertTrue(j["ok"])
        self.assertEqual(j["impressora"], "Elgin L42PRO")

    def test_saude_origem_nao_permitida_403(self):
        self.assertEqual(self.req("GET", "/saude", headers={"Origin": "https://evil.example"})[0], 403)

    def test_caminho_desconhecido_404(self):
        self.assertEqual(self.req("GET", "/nada", headers={"Origin": ORIGEM})[0], 404)

    def test_so_escuta_em_loopback(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")


class Imprimir(Base):
    def test_sem_token_401(self):
        self.assertEqual(self.imprimir(token=None)[0], 401)
        self.assertEqual(self.impressoes, [])

    def test_token_errado_401(self):
        self.assertEqual(self.imprimir(token="outro")[0], 401)
        self.assertEqual(self.impressoes, [])

    def test_origem_nao_permitida_403(self):
        self.assertEqual(self.imprimir(origem="https://evil.example")[0], 403)
        self.assertEqual(self.impressoes, [])

    def test_sem_origem_com_token_certo_passa(self):      # curl do proprio PC pra testar
        self.assertEqual(self.imprimir(origem=None)[0], 200)

    def test_corpo_que_nao_e_pdf_400(self):
        self.assertEqual(self.imprimir(corpo=b"nao sou pdf")[0], 400)
        self.assertEqual(self.impressoes, [])

    def test_corpo_vazio_400(self):
        self.assertEqual(self.imprimir(corpo=b"")[0], 400)

    def test_corpo_gigante_413(self):
        self.assertEqual(self.imprimir(corpo=b"%PDF" + b"0" * (servidor.MAX_PDF_BYTES + 1))[0], 413)
        self.assertEqual(self.impressoes, [])

    def test_pdf_chama_a_impressora_configurada(self):
        status, _, j = self.imprimir()
        self.assertEqual((status, j), (200, {"ok": True}))
        self.assertEqual(self.impressoes, [("Elgin L42PRO", PDF)])

    def test_falha_da_impressao_vira_500_com_mensagem(self):
        self.falha = RuntimeError("impressora sem papel")
        status, _, j = self.imprimir()
        self.assertEqual(status, 500)
        self.assertFalse(j["ok"])
        self.assertIn("sem papel", j["erro"])

    def test_arquivo_temporario_apagado_depois(self):
        self.imprimir()
        self.assertEqual(len(self.arquivos), 1)
        self.assertFalse(os.path.exists(self.arquivos[0]))
        self.falha = RuntimeError("x")
        self.imprimir()
        self.assertFalse(os.path.exists(self.arquivos[1]))     # tambem apaga quando a impressao falha

    def test_resposta_traz_cors_da_origem_permitida(self):
        _, h, _ = self.imprimir()
        self.assertEqual(h.get("Access-Control-Allow-Origin"), ORIGEM)


class PreVoo(Base):
    def test_preflight_responde_private_network_e_origem_certa(self):
        status, h, _ = self.req("OPTIONS", "/imprimir", headers={
            "Origin": ORIGEM, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-token,content-type",
            "Access-Control-Request-Private-Network": "true"})
        self.assertEqual(status, 204)
        self.assertEqual(h["Access-Control-Allow-Origin"], ORIGEM)
        self.assertEqual(h["Access-Control-Allow-Private-Network"], "true")
        self.assertIn("X-Token", h["Access-Control-Allow-Headers"])
        self.assertIn("POST", h["Access-Control-Allow-Methods"])

    def test_preflight_de_origem_estranha_403_sem_cors(self):
        status, h, _ = self.req("OPTIONS", "/imprimir", headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", h)


class Config(unittest.TestCase):
    def test_config_sem_token_ou_com_token_de_exemplo_nao_sobe(self):
        for token in (None, "", "COLE_AQUI_UM_TOKEN_LONGO", "curto"):
            with self.subTest(token=token):
                with self.assertRaises(SystemExit):
                    servidor.validar_config({"token": token, "impressora": "X", "origens": [ORIGEM]})

    def test_config_sem_impressora_nao_sobe(self):
        with self.assertRaises(SystemExit):
            servidor.validar_config({"token": TOKEN, "impressora": "", "origens": [ORIGEM]})

    def test_config_valida_ganha_padroes(self):
        cfg = servidor.validar_config({"token": TOKEN, "impressora": "X", "origens": [ORIGEM]})
        self.assertEqual(cfg["porta"], 8765)

    def test_imprimir_pdf_monta_o_comando_do_sumatra(self):
        comandos = []
        servidor.imprimir_pdf("C:/t/a.pdf", "Elgin L42PRO", sumatra="C:/S/Sumatra.exe", print_settings="noscale",
                              executar=lambda cmd, **kw: comandos.append(cmd))
        self.assertEqual(comandos, [["C:/S/Sumatra.exe", "-print-to", "Elgin L42PRO", "-print-settings", "noscale",
                                     "-silent", "C:/t/a.pdf"]])


if __name__ == "__main__":
    unittest.main()

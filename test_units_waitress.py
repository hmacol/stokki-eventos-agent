# -*- coding: utf-8 -*-
"""
Units systemd que sobem waitress: threads explicitas e Caddy como proxy confiavel.

Por que existe (diagnostico de 21/12/2026, docs/revisoes/diagnostico_2026-12.md):
- sem --threads o waitress roda com 4; o painel teve 8.696 avisos de fila em 7 dias;
- sem --trusted-proxy o waitress DESCARTA X-Forwarded-For/Proto/Host antes de o
  ProxyFix ler, e todo request chega como 127.0.0.1 (limite "por IP" vira global).

Rodar da raiz: py -3.11 -m unittest test_units_waitress
"""
import shlex
import unittest
from pathlib import Path

from flask import Flask, jsonify, request
from waitress.adjustments import Adjustments
from waitress.proxy_headers import proxy_headers_middleware
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.test import Client

RAIZ = Path(__file__).resolve().parent
# Instalacao separada (/opt/confirmacao-motoristas, copia manual), sem ProxyFix nem uso de IP.
UNITS_FORA = {"confirmacao_motoristas/infra/confirmacao-motoristas.service"}
PASTAS_FORA = {".git", ".claude", "venv", "node_modules"}
CABECALHOS = {"x-forwarded-for", "x-forwarded-proto", "x-forwarded-host"}
MINIMO_THREADS = 8


def _units_waitress() -> dict[str, list[str]]:
    """{caminho relativo: argumentos do waitress-serve} de cada unit do repo."""
    achadas = {}
    for unit in sorted(RAIZ.rglob("*.service")):
        rel = unit.relative_to(RAIZ)
        if PASTAS_FORA.intersection(rel.parts) or rel.as_posix() in UNITS_FORA:
            continue
        for linha in unit.read_text(encoding="utf-8").splitlines():
            if linha.startswith("ExecStart=") and "waitress-serve" in linha:
                args = shlex.split(linha[len("ExecStart="):])
                achadas[rel.as_posix()] = args[1:]
    return achadas


def _ajustes(args: list[str]) -> Adjustments:
    kw, _resto = Adjustments.parse_args(args)
    for chave in ("call", "help", "app"):
        kw.pop(chave, None)
    return Adjustments(**kw)


class UnitsWaitressTest(unittest.TestCase):
    def test_acha_as_units_dos_servicos_web(self):
        units = _units_waitress()
        for esperada in ("painel_agentes/infra/painel-agentes.service", "infra/motorista-api.service",
                         "portal_cliente/infra/portal-cliente.service", "infra/atendimento-central.service",
                         "resposta_insucesso/infra/resposta-insucesso.service",
                         "infra/homolog/homolog-painel.service", "infra/homolog/homolog-portal.service"):
            self.assertIn(esperada, units)

    def test_toda_unit_declara_threads(self):
        for unit, args in _units_waitress().items():
            with self.subTest(unit=unit):
                self.assertTrue(any(a.startswith("--threads=") for a in args),
                                "sem --threads o waitress roda com 4")
                self.assertGreaterEqual(_ajustes(args).threads, MINIMO_THREADS)

    def test_toda_unit_confia_so_no_caddy_local(self):
        for unit, args in _units_waitress().items():
            with self.subTest(unit=unit):
                adj = _ajustes(args)
                self.assertEqual(adj.trusted_proxy, "127.0.0.1")
                self.assertEqual(adj.trusted_proxy_count, 1)
                self.assertEqual(set(adj.trusted_proxy_headers), CABECALHOS)
                self.assertTrue(adj.clear_untrusted_proxy_headers)

    def test_toda_unit_escuta_so_no_loopback(self):
        for unit, args in _units_waitress().items():
            with self.subTest(unit=unit):
                self.assertIn("--host=127.0.0.1", args)


def _app_como_em_producao(args_unit: list[str]):
    """Mini app com o MESMO ProxyFix dos servicos, atras do middleware de proxy
    do waitress configurado pela unit."""
    app = Flask(__name__)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_prefix=1, x_proto=1, x_for=1, x_host=1)

    @app.route("/eco")
    def eco():
        return jsonify(ip=request.remote_addr, seguro=request.is_secure, host=request.host,
                       prefixo=request.script_root, url=request.url)

    adj = _ajustes(args_unit)
    return proxy_headers_middleware(
        app, trusted_proxy=adj.trusted_proxy, trusted_proxy_count=adj.trusted_proxy_count,
        trusted_proxy_headers=adj.trusted_proxy_headers, clear_untrusted=adj.clear_untrusted_proxy_headers)


class IpRealAtrasDoCaddyTest(unittest.TestCase):
    def setUp(self):
        self.args = _units_waitress()["painel_agentes/infra/painel-agentes.service"]
        self.cliente = Client(_app_como_em_producao(self.args))

    def _eco(self, peer: str, cabecalhos: dict) -> dict:
        r = self.cliente.get("/eco", headers=cabecalhos, environ_overrides={"REMOTE_ADDR": peer})
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def test_request_vindo_do_caddy_mostra_o_ip_do_cliente(self):
        d = self._eco("127.0.0.1", {"X-Forwarded-For": "200.10.20.30", "X-Forwarded-Proto": "https",
                                    "X-Forwarded-Host": "app.freshhub.com.br", "X-Forwarded-Prefix": "/painel"})
        self.assertEqual(d["ip"], "200.10.20.30")
        self.assertTrue(d["seguro"])
        self.assertEqual(d["host"], "app.freshhub.com.br")
        self.assertEqual(d["prefixo"], "/painel")
        self.assertEqual(d["url"], "https://app.freshhub.com.br/painel/eco")

    def test_ipv6_do_cliente_chega_sem_colchetes(self):
        d = self._eco("127.0.0.1", {"X-Forwarded-For": "2804:14c:1:2::3", "X-Forwarded-Proto": "https",
                                    "X-Forwarded-Host": "app.freshhub.com.br"})
        self.assertEqual(d["ip"], "2804:14c:1:2::3")

    def test_cabecalho_forjado_por_quem_nao_e_o_caddy_e_descartado(self):
        d = self._eco("203.0.113.9", {"X-Forwarded-For": "1.2.3.4", "X-Forwarded-Proto": "https"})
        self.assertEqual(d["ip"], "203.0.113.9")
        self.assertFalse(d["seguro"])

    def test_os_servicos_mantem_o_mesmo_proxyfix_do_teste(self):
        esperado = "ProxyFix(app.wsgi_app, x_prefix=1, x_proto=1, x_for=1, x_host=1)"
        for arquivo in ("painel_agentes/painel_agentes.py", "portal_cliente/app.py", "nucleo/api_motorista.py",
                        "atendimento/app.py", "resposta_insucesso/app.py"):
            with self.subTest(arquivo=arquivo):
                self.assertIn(esperado, (RAIZ / arquivo).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

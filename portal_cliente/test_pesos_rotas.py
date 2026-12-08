# -*- coding: utf-8 -*-
"""Rotas do peso por pedido no portal: /api/pesos e /exportar-pesos.xlsx.

    py -3.11 -m unittest portal_cliente.test_pesos_rotas -v
"""
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import openpyxl  # noqa: E402

from test_endereco_entrega_api import CLIENTE, CNPJ, _importar_app  # noqa: E402
from test_pesos_pedido import Base  # noqa: E402

DIA = {"periodo": {"de": "2026-12-08", "ate": "2026-12-08"}, "agendados_futuros": [],
       "pedidos": [{"codigo": "#PS-100", "nf": "111", "destinatario": "Mercado Bom", "sender_id": 22812827},
                   {"codigo": "#PS-300", "nf": "333", "destinatario": "Sem peso", "sender_id": 22812827}]}


class Rotas(Base):
    def setUp(self):
        super().setUp()
        self.app = app = _importar_app()
        self.caixa(1, 1.25, 1)
        self.caixa(1, 2.0, 1)
        self.caixa(2, 0.5, 1)
        self.caixa(1, 9.0, 2)   # PS-200 tem peso, mas nao e deste cliente
        for p in (mock.patch.object(app.auth, "sessao_valida", lambda c, cnpj, v: dict(CLIENTE)),
                  mock.patch.object(app.dados, "montar_dia", return_value=DIA),
                  mock.patch.object(app.dados, "_conectar", return_value=self.conn_leitura())):
            p.start()
            self.addCleanup(p.stop)
        app.app.config["TESTING"] = True
        self.tc = app.app.test_client()
        with self.tc.session_transaction() as s:
            s["cnpj"] = CNPJ
            s["v"] = "x"

    def conn_leitura(self):
        # a rota fecha a conexao que abre; devolve uma que ignora o close pra o teste seguir usando o banco
        conn = mock.MagicMock(wraps=self.conn)
        conn.close = lambda: None
        return conn

    def test_api_pesos_so_dos_pedidos_do_cliente(self):
        r = self.tc.get("/api/pesos")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        pesos = r.get_json()["pesos"]
        self.assertEqual(list(pesos), ["PS-100"])
        self.assertEqual(pesos["PS-100"]["total_kg"], 3.75)

    def test_api_pesos_sem_sessao_401(self):
        with self.tc.session_transaction() as s:
            s.clear()
        with mock.patch.object(self.app.auth, "sessao_valida", lambda c, cnpj, v: None):
            self.assertEqual(self.tc.get("/api/pesos").status_code, 401)

    def test_planilha_uma_linha_por_pedido_e_sku(self):
        r = self.tc.get("/exportar-pesos.xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r.mimetype)
        ws = openpyxl.load_workbook(io.BytesIO(r.data)).active
        linhas = list(ws.iter_rows(values_only=True))
        self.assertEqual(linhas[0], ("Pedido", "NF", "Destinatário", "SKU", "Produto", "Caixas", "Peso (kg)"))
        self.assertEqual(linhas[1:], [("PS-100", "111", "Mercado Bom", "PR001", "PRESUNTO", 1, 0.5),
                                      ("PS-100", "111", "Mercado Bom", "QJ001", "QUEIJO PECA", 2, 3.25)])

    def test_tela_traz_coluna_peso_e_botao_baixar(self):
        html = (_AQUI / "templates" / "acompanhamento.html").read_text(encoding="utf-8")
        for trecho in ("id: 'peso'", "exportar-pesos", "/exportar-pesos.xlsx", "/api/pesos", "carregarPesos()"):
            self.assertIn(trecho, html, trecho)


if __name__ == "__main__":
    unittest.main()

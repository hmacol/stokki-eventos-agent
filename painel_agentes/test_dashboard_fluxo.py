# -*- coding: utf-8 -*-
"""Testes do dashboard do fluxo (rodar de dentro de painel_agentes/: py -3.11 -m unittest test_dashboard_fluxo)."""
import sqlite3
import unittest

import dashboard_fluxo as df


def _banco():
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE wms_recebimentos (id INTEGER PRIMARY KEY, situacao TEXT, estado TEXT);
    CREATE TABLE wms_conferencia_rascunho (id INTEGER PRIMARY KEY, recebimento_id INTEGER);
    CREATE TABLE vigia_stokki_abertos (codigo TEXT, status_stokki TEXT, ultima_vez_em TEXT, ausencias INTEGER DEFAULT 0);
    CREATE TABLE nucleo_servicos (vuupt_service_id INTEGER, codigo TEXT, status TEXT, concluido_em TEXT, excluido_em TEXT);
    CREATE TABLE nucleo_pedidos (codigo TEXT, criado_em TEXT);
    CREATE TABLE agendamentos_origem (codigo TEXT, origem TEXT);
    CREATE TABLE agendamentos_pedido (pedido TEXT, status TEXT);
    CREATE TABLE wms_pedidos (codigo_ps TEXT, regiao_dia_fixo TEXT DEFAULT '');
    """)
    return c


def _pedido(c, codigo, dias, status="ENTREGUE", origem="AUTOMATICO"):
    c.execute("INSERT INTO nucleo_pedidos VALUES (?, datetime('now','localtime','-' || ? || ' days'))", (codigo, dias + 1))
    c.execute("INSERT INTO nucleo_servicos VALUES (1, ?, ?, datetime('now','localtime','-1 days'), NULL)", (codigo, status))
    if origem:
        c.execute("INSERT INTO agendamentos_origem VALUES (?, ?)", (codigo, origem))


class TestEntrada(unittest.TestCase):
    def test_classifica_e_ignora_enderecados(self):
        c = _banco()
        c.executemany("INSERT INTO wms_recebimentos VALUES (?,?,?)", [
            (1, "Em trânsito", "ESPERADO"), (2, "Aguardando recebimento", "ESPERADO"),
            (3, "Recebimento iniciado", "ESPERADO"), (4, "Recebimento iniciado", "ESPERADO"),
            (5, "Recebimento iniciado", "ENDERECADO")])
        c.executemany("INSERT INTO wms_conferencia_rascunho VALUES (?,?)", [(1, 4), (2, 4)])
        e = df.calcular(c)["entrada"]
        self.assertEqual(e, {"aguardados": 2, "em_recebimento": 1, "em_conferencia": 1})


class TestSaida(unittest.TestCase):
    def test_mapeia_status_e_ignora_ausentes(self):
        c = _banco()
        c.executemany("INSERT INTO vigia_stokki_abertos VALUES (?,?,?,?)", [
            ("PS-1", "Open", "2026-12-13 22:00:00", 0), ("PS-2", "Separating", "2026-12-13 22:00:00", 0),
            ("PS-3", "Ready to Pack", "2026-12-13 22:00:00", 0), ("PS-4", "On hold", "2026-12-13 22:00:00", 0),
            ("PS-5", "Em espera", "2026-12-13 22:00:00", 0), ("PS-6", "Waiting for Carrier", "2026-12-13 22:00:00", 0),
            ("PS-7", "Open", "2026-12-13 22:00:00", 2)])
        d = df.calcular(c)
        self.assertEqual(d["saida"], {"aberto": 1, "separacao": 1, "conferencia": 1, "espera": 2})
        self.assertEqual(d["retrato_em"], "2026-12-13 22:00:00")


class TestPrazo(unittest.TestCase):
    def test_exclusoes_e_percentual(self):
        c = _banco()
        _pedido(c, "PS-1", 2)                           # em 2 dias: conta e está no prazo
        _pedido(c, "PS-2", 5)                           # em 5 dias: conta, fora do prazo
        _pedido(c, "PS-3", 4, status="INSUCESSO")       # insucesso: conta no total, nunca no prazo
        _pedido(c, "PS-4", 1, origem=None)              # data do cliente (agendado): fora
        _pedido(c, "PS-5", 1, origem="DIA_FIXO")        # dia fixo: fora
        _pedido(c, "PS-6", 1, origem="EQUIPE")          # reagendado pela equipe: fora
        _pedido(c, "PS-7-R1", 1)                        # reentrega: fora
        _pedido(c, "PS-8", 1)
        c.execute("INSERT INTO agendamentos_pedido VALUES ('PS-8', 'RESPONDIDO')")  # agendamento respondido: fora
        _pedido(c, "PS-9", 1)
        c.execute("INSERT INTO wms_pedidos VALUES ('PS-9', 'Sul')")                 # região de dia fixo: fora
        p = df.calcular(c)["prazo"]
        self.assertEqual((p["no_prazo"], p["total"], p["pct"]), (1, 3, 33.3))

    def test_sem_pedidos_nao_divide_por_zero(self):
        self.assertIsNone(df.calcular(_banco())["prazo"]["pct"])

    def test_periodo_invalido_vira_30(self):
        self.assertEqual(df.periodo_valido("abc"), 30)
        self.assertEqual(df.periodo_valido("7"), 7)
        self.assertEqual(df.periodo_valido("15"), 30)


class TestTela(unittest.TestCase):
    """A tela /fluxo renderiza com os números e respeita o nível de acesso."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        import sys
        from pathlib import Path
        aqui = Path(__file__).parent
        for p in (aqui.parent, aqui):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        spec = importlib.util.spec_from_file_location("painel_agentes_app", aqui / "painel_agentes.py")
        cls.painel = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.painel
        spec.loader.exec_module(cls.painel)

    def _get(self, nivel):
        from unittest import mock
        fake = {"entrada": {"aguardados": 14, "em_recebimento": 6, "em_conferencia": 4},
                "saida": {"aberto": 128, "separacao": 42, "conferencia": 17, "espera": 9},
                "retrato_em": "2026-12-13 22:15:12", "dias": 30,
                "prazo": {"no_prazo": 1286, "total": 1407, "pct": 91.4}}
        cli = self.painel.app.test_client()
        with cli.session_transaction() as s:
            s["nivel_acesso"] = nivel
        with mock.patch.object(df, "calcular", return_value=fake):
            return cli.get("/fluxo")

    def test_renderiza_numeros(self):
        r = self._get("total")
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        for esperado in ("128", "1.286", "1.407", "91,4%", "13/12 às 22:15"):
            self.assertIn(esperado, html)

    def test_nivel_sem_acesso_nao_ve(self):
        self.assertNotEqual(self._get("motorista").status_code, 200)


if __name__ == "__main__":
    unittest.main()

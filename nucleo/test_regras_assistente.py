# -*- coding: utf-8 -*-
"""
test_regras_assistente.py

Texto de regras do agente do assistente de WhatsApp, com historico. SQLite temporario.
    py -3.11 -m unittest nucleo.test_regras_assistente -v
"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, regras_assistente as regras  # noqa: E402

T0 = datetime(2026, 12, 27, 10, 0, 0)


class TestRegras(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.conn = banco.conectar(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.conn.close)
        regras.garantir_tabela(self.conn)

    def test_tabela_vazia_devolve_as_regras_iniciais(self):
        self.assertEqual(regras.texto_atual(self.conn), regras.REGRAS_INICIAIS)
        self.assertEqual(regras.historico(self.conn), [])

    def test_salvar_vale_o_texto_novo_e_guarda_quem_e_quando(self):
        a = regras.salvar(self.conn, "regra um\n", "hugo", T0)
        b = regras.salvar(self.conn, "regra dois", "maria", T0 + timedelta(minutes=5))
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(regras.texto_atual(self.conn), "regra dois")
        self.assertEqual(regras.historico(self.conn), [
            {"id": b, "texto": "regra dois", "usuario": "maria", "criado_em": "2026-12-27 10:05:00"},
            {"id": a, "texto": "regra um\n", "usuario": "hugo", "criado_em": "2026-12-27 10:00:00"}])
        self.assertEqual([h["id"] for h in regras.historico(self.conn, limite=1)], [b])

    def test_texto_vazio_e_recusado(self):
        for texto in ("", "  \n\t "):
            with self.assertRaises(ValueError):
                regras.salvar(self.conn, texto, "hugo", T0)
        self.assertEqual(regras.historico(self.conn), [])

    def test_regras_iniciais_trazem_as_15_e_as_palavras_do_hugo(self):
        numeros = [int(l.split(".")[0]) for l in regras.REGRAS_INICIAIS.splitlines() if l[:1].isdigit()]
        self.assertEqual(numeros, list(range(1, 16)))
        for frase in ("NUNCA DEIXAR COM VIZINHO", "SEMPRE CONSULTA CLIENTE",
                      "a cada 30 minutos no nível 3", "o galpão fecha as 18h", "entregas@freshlogbr.com"):
            self.assertIn(frase, regras.REGRAS_INICIAIS)


if __name__ == "__main__":
    unittest.main()

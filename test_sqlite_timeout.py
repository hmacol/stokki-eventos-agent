# -*- coding: utf-8 -*-
"""
Toda abertura de SQLite em codigo de producao espera por lock.

O dados.db e um arquivo so, gravado por painel, portal, API do motorista,
workers e timers. sqlite3.connect() sem timeout espera 5 s e estoura
"database is locked"; o padrao do projeto e 30 s (nucleo.banco.abrir).
Este teste falha se aparecer um sqlite3.connect sem timeout.

Ficam de fora: testes, banco em memoria, abertura somente leitura (mode=ro)
e os ambientes de aula (banco proprio, descartavel).

Rodar da raiz: py -3.11 -m unittest test_sqlite_timeout
"""
import re
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
PASTAS_FORA = {".git", ".claude", "venv", "node_modules", "__pycache__", "tests",
               "aula_equipe", "aula_portal", "aula_fluxo", "app_motorista", "docs"}
_CONNECT = re.compile(r"sqlite3\.connect\(")


def _chamada(texto: str, inicio: int) -> str:
    """Texto da chamada sqlite3.connect(...) a partir do parentese de abertura."""
    nivel, i = 0, inicio
    while i < len(texto):
        if texto[i] == "(":
            nivel += 1
        elif texto[i] == ")":
            nivel -= 1
            if nivel == 0:
                return texto[inicio:i + 1]
        i += 1
    return texto[inicio:]


def aberturas_sem_timeout() -> list[str]:
    faltando = []
    for arquivo in sorted(RAIZ.rglob("*.py")):
        rel = arquivo.relative_to(RAIZ)
        if PASTAS_FORA.intersection(rel.parts) or rel.name.startswith("test_"):
            continue
        texto = arquivo.read_text(encoding="utf-8", errors="replace")
        for m in _CONNECT.finditer(texto):
            linha_ini = texto.rfind("\n", 0, m.start()) + 1
            antes = texto[linha_ini:m.start()]
            if antes.lstrip().startswith("#") or "import sqlite3;" in antes:
                continue                      # comentario ou exemplo de linha de comando
            chamada = _chamada(texto, m.end() - 1)
            if "timeout" in chamada or "mode=ro" in chamada or ":memory:" in chamada:
                continue
            faltando.append(f"{rel.as_posix()}:{texto.count(chr(10), 0, m.start()) + 1}")
    return faltando


class SqliteTimeoutTest(unittest.TestCase):
    def test_nenhuma_abertura_sem_timeout(self):
        faltando = aberturas_sem_timeout()
        self.assertEqual(faltando, [], "sqlite3.connect sem timeout (use timeout=30 ou nucleo.banco.abrir):\n"
                         + "\n".join(faltando))


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Telas fixadas no menu lateral, por login (15/12, Hugo): a estrela de cada
bloco do menu guarda a tela na area "Fixadas" de quem esta logado.

- Tabela painel_menu_fixadas (dados/dados.db), uma linha por (login, tela);
  a ordem do menu e a ordem em que a pessoa fixou.
- Login de nivel (os pares fixos do config, compartilhados) divide as
  fixadas entre quem usa aquele login.
- O menu so desenha a fixada que o login ainda enxerga
  (_menu_lateral_nav.html): tela que saiu do acesso some sozinha, sem
  limpeza aqui.
"""
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "dados" / "dados.db"


def conectar(caminho=None) -> sqlite3.Connection:
    conn = sqlite3.connect(caminho or DB_PATH, timeout=30)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS painel_menu_fixadas (
            usuario   TEXT NOT NULL,
            rota      TEXT NOT NULL,
            criado_em TEXT NOT NULL,
            PRIMARY KEY (usuario, rota)
        )""")
    conn.commit()
    return conn


def listar(conn, usuario: str) -> list[str]:
    """Rotas (endpoints) fixadas pelo login, na ordem em que foram fixadas."""
    return [r[0] for r in conn.execute(
        "SELECT rota FROM painel_menu_fixadas WHERE usuario = ? ORDER BY rowid", (usuario,))]


def definir(conn, usuario: str, rota: str, fixar: bool) -> None:
    """Fixa (ou desafixa) a tela pro login. Repetir nao duplica nem muda a ordem."""
    if fixar:
        conn.execute("INSERT OR IGNORE INTO painel_menu_fixadas (usuario, rota, criado_em) VALUES (?, ?, ?)",
                     (usuario, rota, datetime.now().isoformat(timespec="seconds")))
    else:
        conn.execute("DELETE FROM painel_menu_fixadas WHERE usuario = ? AND rota = ?", (usuario, rota))
    conn.commit()

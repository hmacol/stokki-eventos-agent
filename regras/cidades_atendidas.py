# -*- coding: utf-8 -*-
"""
Cidades atendidas pela Fresh Log (Hugo, 30/12): lista editada em Cadastros >
Cidades atendidas. Com a lista criada, ela decide a area: cidade ativa e
atendida, o resto nao (notificar_area_nao_atendida.classificar_pedido).

A tabela nasce, ja preenchida, na primeira vez que alguem abre a tela. Antes
disso (ou com a lista vazia) vale a regra antiga: dia fixo + raio de 35 km.
"""
import re
import sqlite3
import unicodedata
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "dados" / "dados.db"

UFS = ("AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA",
       "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO")

# Mesma tolerancia do dia fixo a cidade cortada no endereco ("SAO JOSE DOS CA").
_MIN_LETRAS_TRUNCADA = 10

# Carga inicial: o que o sistema ja aceitava em 30/12. Grande SP ate 35 km do
# centro + cidades de dia fixo. As duas grafias de Parnaiba e de Embu aparecem
# porque os enderecos chegam das duas formas.
_CARGA_INICIAL = (
    "São Paulo", "Arujá", "Barueri", "Caieiras", "Cajamar", "Carapicuíba", "Cotia", "Diadema",
    "Embu", "Embu das Artes", "Ferraz de Vasconcelos", "Francisco Morato", "Franco da Rocha",
    "Guarulhos", "Itapecerica da Serra", "Itapevi", "Itaquaquecetuba", "Jandira", "Mairiporã",
    "Mauá", "Osasco", "Poá", "Ribeirão Pires", "Rio Grande da Serra", "Santana de Parnaíba",
    "Santana do Parnaíba", "Santo André", "São Bernardo do Campo", "São Caetano do Sul",
    "Taboão da Serra",
    "Suzano", "Mogi das Cruzes", "Biritiba Mirim", "Jacareí", "São José dos Campos",
    "Cubatão", "São Vicente", "Santos", "Guarujá", "Praia Grande",
    "Sorocaba", "Votorantim", "São Roque", "Itu", "Salto",
    "Campinas", "Jundiaí", "Valinhos", "Vinhedo", "Cabreúva", "Louveira",
    "Piracicaba", "Americana", "Hortolândia", "Sumaré",
)


def _normalizar(nome) -> str:
    s = unicodedata.normalize("NFKD", str(nome or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).upper()
    return " ".join(re.sub(r"[-']", " ", s).split())


def garantir() -> None:
    """Cria e preenche a tabela uma unica vez: o que a equipe apagar nao volta."""
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cidades_atendidas'").fetchone():
            conn.execute("""
                CREATE TABLE cidades_atendidas (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    cidade        TEXT NOT NULL COLLATE NOCASE,
                    uf            TEXT NOT NULL DEFAULT 'SP',
                    ativa         INTEGER NOT NULL DEFAULT 1,
                    observacoes   TEXT,
                    UNIQUE (cidade, uf))""")
            conn.executemany("INSERT INTO cidades_atendidas (cidade, uf) VALUES (?, 'SP')",
                             [(c,) for c in _CARGA_INICIAL])
        conn.commit()
    finally:
        conn.close()


def _linhas() -> list:
    if not DB_PATH.exists():
        return []
    conn = sqlite3.connect(f"{DB_PATH.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        return conn.execute("SELECT cidade, uf, ativa FROM cidades_atendidas").fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        return []
    finally:
        conn.close()


def situacao(cidade, uf) -> bool | None:
    """True/False conforme a lista; None quando nao ha lista ou o texto nao e nome de cidade
    (numero da rua lido no lugar dela) -- ai vale a regra antiga."""
    linhas = _linhas()
    if not linhas or not any(c.isalpha() for c in str(cidade)):
        return None
    nome, uf = _normalizar(cidade), str(uf or "SP").upper()
    ativas = {_normalizar(c) for c, u, ativa in linhas if ativa and u.upper() == uf}
    if nome in ativas:
        return True
    if sum(c.isalpha() for c in nome) < _MIN_LETRAS_TRUNCADA:
        return False
    return sum(c.startswith(nome) for c in ativas) == 1

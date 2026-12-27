# -*- coding: utf-8 -*-
"""
agente_logistica/banco.py

Tabelas do agente de logistica em dados/dados.db (todas agente_* ou clientes_sensiveis*):

  agente_datas_devidas          Data devida de cada pedido (codigo base), com a fonte e o estado
                                para detectar eventos sem repetir.
  agente_datas_historico        Cada troca de data devida, com motivo e causa.
  agente_situacoes              Situacao atual do pedido (NO_PRAZO, EM_RISCO, ATRASADO, SEM_DATA).
  agente_situacoes_historico    Cada situacao que o pedido ja teve (desde/ate).
  agente_desfechos              Como o pedido terminou (ENTREGUE, CANCELADO, RETIRADO, SEM_REGISTRO).
  clientes_sensiveis            Embarcadores e destinatarios marcados como sensiveis.
  clientes_sensiveis_sugestoes  Sinais que sugerem marcar um cliente como sensivel.
"""
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(RAIZ))

from nucleo import banco as nucleo_banco  # noqa: E402

DB_PATH = RAIZ / "dados" / "dados.db"
FMT = "%Y-%m-%d %H:%M:%S"

ESQUEMA = """
CREATE TABLE IF NOT EXISTS agente_datas_devidas (
    codigo_base           TEXT PRIMARY KEY,
    data_original         TEXT,            -- nunca muda depois de preenchida; NULL = ainda sem data
    data_vigente          TEXT,
    fonte                 TEXT NOT NULL,   -- CLIENTE | PRIMEIRA_GRAVADA | PRAZO_3DU | RECALCULADA | SEM_DATA
    sem_data_motivo       TEXT,
    tipo_atendimento      TEXT,            -- GRANDE_SP | DIA_FIXO | REDESPACHO | RETIRADA | SEM_ENDERECO
    explicacao            TEXT,
    teto_estourado        INTEGER NOT NULL DEFAULT 0,
    entrada_em            TEXT,
    entrada_fonte         TEXT,            -- NUCLEO | RETRATO_STOKKI
    retroativa            INTEGER NOT NULL DEFAULT 0,
    -- estado para detectar eventos sem repetir (Tarefa 7)
    data_cliente_vista    TEXT,
    insucesso_visto_em    TEXT,
    em_espera_desde       TEXT,
    pausado               INTEGER NOT NULL DEFAULT 0,
    alteracao_endereco_id INTEGER,
    criado_em             TEXT NOT NULL,
    atualizado_em         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agente_datas_historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_base TEXT NOT NULL,
    de TEXT, para TEXT,
    motivo TEXT NOT NULL,   -- CLIENTE_INFORMOU | CORRECAO_MANUAL | REENTREGA | LIBERADO_ESPERA | RETOMADA_PAUSA | ENDERECO_ALTERADO
    causa TEXT,             -- CLIENTE | OPERACAO | DESTINATARIO | NULL (nao classificada)
    por TEXT, observacao TEXT, em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agente_datas_hist ON agente_datas_historico(codigo_base);
CREATE TABLE IF NOT EXISTS agente_situacoes (
    codigo_base TEXT PRIMARY KEY, codigo_ativo TEXT,
    situacao TEXT NOT NULL,           -- NO_PRAZO | EM_RISCO | ATRASADO | SEM_DATA
    marco INTEGER, motivo TEXT, falta TEXT, falta_ate TEXT,
    data_vigente TEXT, planejado_para TEXT, sensivel INTEGER NOT NULL DEFAULT 0,
    embarcador_nome TEXT, embarcador_doc TEXT, destinatario_nome TEXT, destinatario_doc TEXT,
    regiao TEXT, status_stokki TEXT, vigia_estado TEXT,
    desde TEXT NOT NULL, atualizado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agente_situacoes ON agente_situacoes(situacao, data_vigente);
CREATE TABLE IF NOT EXISTS agente_situacoes_historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_base TEXT NOT NULL,
    situacao TEXT NOT NULL, marco INTEGER, motivo TEXT, desde TEXT NOT NULL, ate TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agente_sit_hist ON agente_situacoes_historico(codigo_base);
CREATE TABLE IF NOT EXISTS agente_desfechos (
    codigo_base TEXT PRIMARY KEY, desfecho TEXT NOT NULL,   -- ENTREGUE | CANCELADO | RETIRADO | SEM_REGISTRO
    data_original TEXT, data_vigente TEXT, entregue_em TEXT,
    na_data_original INTEGER, na_data_vigente INTEGER,
    retroativa INTEGER NOT NULL DEFAULT 0, fechado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clientes_sensiveis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL CHECK(tipo IN ('EMBARCADOR','DESTINATARIO')),
    documento TEXT NOT NULL,          -- so digitos, sem zeros a esquerda
    nome TEXT, motivo TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1,
    marcado_por TEXT NOT NULL, marcado_em TEXT NOT NULL, desmarcado_por TEXT, desmarcado_em TEXT,
    UNIQUE(tipo, documento)
);
CREATE TABLE IF NOT EXISTS clientes_sensiveis_sugestoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, tipo TEXT NOT NULL, documento TEXT NOT NULL, nome TEXT,
    sinal TEXT NOT NULL,              -- SEGUNDA_TENTATIVA | CHAMADO | JANELA
    codigo TEXT, status TEXT NOT NULL DEFAULT 'PENDENTE',   -- PENDENTE | ACEITA | DISPENSADA
    criado_em TEXT NOT NULL, decidido_por TEXT, decidido_em TEXT,
    UNIQUE(tipo, documento, sinal)
);
"""


def conectar(db_path: Path | None = None) -> sqlite3.Connection:
    """Conexao do agente: `nucleo.banco.abrir` + row_factory=Row + esquema garantido."""
    conn = nucleo_banco.abrir(db_path or DB_PATH)
    conn.row_factory = sqlite3.Row
    garantir_esquema(conn)
    return conn


def garantir_esquema(conn: sqlite3.Connection) -> None:
    conn.executescript(ESQUEMA)


def agora_txt(agora: datetime | None = None) -> str:
    return (agora or datetime.now()).strftime(FMT)

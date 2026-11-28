# -*- coding: utf-8 -*-
"""
painel_agentes/expedicao_carregamento.py

Bipagem das caixas no carregamento (28/11/2026): o carregador escolhe a rota no app do galpao
e bipa a etiqueta de cada caixa (expedicao_volumes). Este modulo guarda o que foi conferido
e le a rota: paradas, pedidos de cada parada, caixas esperadas x bipadas e o estado do
carregamento. Bipe, marcacoes e fechamento entram aqui nas proximas etapas.

Modulo de dados puro (sem Flask). Nunca chama a Stokki nem a Vuupt: le so o nosso banco.
Tabelas: expedicao_carregamentos (um por rota), _bipes (caixa conferida), _marcas (pedido
carregado sem etiqueta / parada nao carregada) e _avisos (saida sem conferencia ja avisada).
"""
import re
from datetime import date, timedelta

import wms
import expedicao_volumes as ev
from nucleo import banco
from nucleo.carregamento import _veiculo
from nucleo.normalizacao import normalizar_codigo

_linhas = ev._linhas
_ler = ev._ler

_DDL = (
    """
CREATE TABLE IF NOT EXISTS expedicao_carregamentos (
    rota_id        INTEGER PRIMARY KEY,           -- nucleo_rotas.id
    estado         TEXT NOT NULL DEFAULT 'ABERTO', -- ABERTO | FECHADO
    aberto_em      TEXT NOT NULL,
    aberto_por     TEXT NOT NULL DEFAULT '',
    fechado_em     TEXT,
    fechado_por    TEXT,
    caixas_bipadas INTEGER NOT NULL DEFAULT 0,
    caixas_digitadas INTEGER NOT NULL DEFAULT 0,
    pedidos_sem_etiqueta INTEGER NOT NULL DEFAULT 0,
    paradas_nao_carregadas INTEGER NOT NULL DEFAULT 0
)
""",
    """
CREATE TABLE IF NOT EXISTS expedicao_carregamento_bipes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    rota_id      INTEGER NOT NULL,
    id_caixa     TEXT NOT NULL,                   -- expedicao_volumes.id_caixa
    codigo       TEXT NOT NULL,                   -- pedido base
    numero       INTEGER NOT NULL,
    service_id   INTEGER,
    origem       TEXT NOT NULL DEFAULT 'BIPE',    -- BIPE | DIGITADO
    operador     TEXT NOT NULL DEFAULT '',
    bipado_em    TEXT NOT NULL,
    desfeito_em  TEXT,
    desfeito_por TEXT
)
""",
    """
CREATE UNIQUE INDEX IF NOT EXISTS idx_exp_carreg_bipes_ativo
    ON expedicao_carregamento_bipes (rota_id, id_caixa) WHERE desfeito_em IS NULL
""",
    """
CREATE TABLE IF NOT EXISTS expedicao_carregamento_marcas (
    rota_id     INTEGER NOT NULL,
    service_id  INTEGER NOT NULL,
    codigo      TEXT NOT NULL DEFAULT '',         -- pedido base (SEM_ETIQUETA) ou '' (NAO_CARREGADO, da parada)
    situacao    TEXT NOT NULL,                    -- SEM_ETIQUETA | NAO_CARREGADO
    caixas      INTEGER,
    motivo      TEXT,
    observacao  TEXT,
    operador    TEXT NOT NULL DEFAULT '',
    marcado_em  TEXT NOT NULL,
    removido_em TEXT,                             -- NAO_CARREGADO: quando saiu da rota
    PRIMARY KEY (rota_id, service_id, codigo)
)
""",
    """
CREATE TABLE IF NOT EXISTS expedicao_carregamento_avisos (
    rota_id    INTEGER PRIMARY KEY,
    avisado_em TEXT NOT NULL
)
""",
)

_RE_PEDIDO = re.compile(r"^PS-?(\d+)((?:-[RC]\d+)*)$")
_RE_CANHOTO = re.compile(r"-C\d+$")

SEM_CONFERENCIA, CARREGANDO, CONFERIDO, PENDENTE = "SEM_CONFERENCIA", "CARREGANDO", "CONFERIDO", "PENDENTE"


def config_bipagem(config) -> dict:
    """Chaves expedicao.carregamento_bipado.{ativo, avisar_saida_sem_conferencia}; tudo desligado
    por padrao e o aviso so vale com a tela ligada."""
    bloco = ((config or {}).get("expedicao") or {}).get("carregamento_bipado") or {}
    ativo = bool(bloco.get("ativo"))
    return {"ativo": ativo, "avisar": ativo and bool(bloco.get("avisar_saida_sem_conferencia"))}


def garantir_tabelas(conn) -> None:
    """Cria as tabelas se nao existirem (idempotente)."""
    for stmt in _DDL:
        conn.execute(stmt)


def conectar(caminho=None):
    """Conexao do nucleo (row_factory=Row) com as tabelas da bipagem e das etiquetas garantidas."""
    conn = banco.conectar(caminho or wms.DB_PATH)
    ev.garantir_tabela(conn)
    garantir_tabelas(conn)
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# Codigos da parada
# ---------------------------------------------------------------------------

def _pedacos(codigo) -> list[str]:
    texto = normalizar_codigo(codigo)
    return [p.strip() for p in texto.split(",") if p.strip()] if texto else []


def pedidos_da_parada(codigo) -> list[str] | None:
    """Codigo do servico da Vuupt -> pedidos base ('PS-<n>') que a parada leva. Pedaco cujo ultimo
    sufixo e -C<n> e recoleta de canhoto: nao tem caixa. None = parada fora da conferencia."""
    pedidos = []
    for pedaco in _pedacos(codigo):
        m = _RE_PEDIDO.match(pedaco)
        if not m:
            continue
        sufixos = re.findall(r"-[RC]\d+", m.group(2))
        if sufixos and sufixos[-1].startswith("-C"):
            continue
        base = f"PS-{int(m.group(1))}"
        if base not in pedidos:
            pedidos.append(base)
    return pedidos or None


def motivo_fora(codigo) -> str | None:
    """Por que a parada nao entra na conferencia: 'canhoto' (so recoleta de canhoto), 'coleta' (nao e
    pedido) ou None (tem pedido)."""
    if pedidos_da_parada(codigo):
        return None
    return "canhoto" if any(_RE_CANHOTO.search(p) for p in _pedacos(codigo)) else "coleta"


# ---------------------------------------------------------------------------
# Leitura da rota
# ---------------------------------------------------------------------------

def _motivo_leitura(rota: dict, hoje: date) -> str:
    if rota["status"] in (banco.ROTA_EM_ROTA, banco.ROTA_CONCLUIDA):
        return "Essa rota ja saiu: so consulta."
    if rota["status"] == banco.ROTA_CANCELADA:
        return "Rota cancelada."
    if rota["data_rota"] not in (hoje.isoformat(), (hoje + timedelta(days=1)).isoformat()):
        return "Rota de outro dia: so consulta."
    return ""


def _montar(conn, rota_id, hoje=None) -> dict:
    """Le tudo da rota de uma vez (paradas, pedidos, caixas, marcas) e devolve o painel completo."""
    hoje = hoje or date.today()
    rota = _ler(conn, "SELECT * FROM nucleo_rotas WHERE id = ?", (rota_id,))
    if not rota:
        raise wms.ErroWMS("Rota nao encontrada.")
    motivo = _motivo_leitura(rota, hoje)
    placa = _veiculo(conn, rota["agent_id"])[0] if rota["agent_id"] is not None else None

    carreg = _ler(conn, "SELECT * FROM expedicao_carregamentos WHERE rota_id = ?", (rota_id,))
    bipes = {b["id_caixa"]: b for b in _linhas(
        conn, "SELECT * FROM expedicao_carregamento_bipes WHERE rota_id = ? AND desfeito_em IS NULL", (rota_id,))}
    marcas = _linhas(conn, "SELECT * FROM expedicao_carregamento_marcas WHERE rota_id = ?", (rota_id,))
    sem_etiqueta = {(m["service_id"], m["codigo"]): m for m in marcas if m["situacao"] == "SEM_ETIQUETA"}
    nao_carregado = {m["service_id"]: m for m in marcas if m["situacao"] == "NAO_CARREGADO"}

    paradas, caixas_esperadas, caixas_bipadas, caixas_digitadas = [], 0, 0, 0
    for p in _linhas(conn, "SELECT * FROM nucleo_paradas WHERE rota_id = ? AND situacao <> ? ORDER BY ordem, id",
                     (rota_id, banco.PARADA_CANCELADA)):
        pedidos_base = pedidos_da_parada(p["codigo"])
        fora = None if pedidos_base else motivo_fora(p["codigo"])
        marca_parada = nao_carregado.get(p["service_id"])
        pedidos = []
        for codigo in pedidos_base or []:
            ativas = _linhas(conn, "SELECT id_caixa, numero FROM expedicao_volumes WHERE codigo = ? AND anulado_em IS NULL "
                                   "ORDER BY numero", (codigo,))
            caixas = []
            for c in ativas:
                b = bipes.get(c["id_caixa"])
                caixas.append({"numero": c["numero"], "bipada": b is not None, "origem": b["origem"] if b else None,
                               "operador": b["operador"] if b else None, "bipado_em": b["bipado_em"] if b else None})
            bipadas = sum(1 for c in caixas if c["bipada"])
            marca = sem_etiqueta.get((p["service_id"], codigo))
            if marca:
                situacao = "CONFIRMADO_SEM_ETIQUETA"
            elif not ativas:
                situacao = "SEM_ETIQUETA"
            elif bipadas == len(ativas):
                situacao = "COMPLETO"
            else:
                situacao = "FALTAM"
            pedidos.append({"codigo": codigo, "situacao": situacao, "total": len(ativas) if ativas else None,
                            "bipadas": bipadas, "caixas": caixas,
                            "sem_etiqueta": ({"caixas": marca["caixas"], "operador": marca["operador"],
                                              "marcado_em": marca["marcado_em"]} if marca else None)})
        if fora:
            situacao_parada = "FORA"
        elif marca_parada:
            situacao_parada = "NAO_CARREGADA"
        elif all(q["situacao"] in ("COMPLETO", "CONFIRMADO_SEM_ETIQUETA") for q in pedidos):
            situacao_parada = "CARREGADA"
        else:
            situacao_parada = "PENDENTE"
        if situacao_parada not in ("FORA", "NAO_CARREGADA"):
            caixas_esperadas += sum(q["total"] or 0 for q in pedidos)
            caixas_bipadas += sum(q["bipadas"] for q in pedidos)
            caixas_digitadas += sum(1 for q in pedidos for c in q["caixas"] if c["origem"] == "DIGITADO")
        paradas.append({"service_id": p["service_id"], "ordem": p["ordem"], "codigo": p["codigo"],
                        "destinatario": p["destinatario_nome"], "embarcador": p["remetente_nome"],
                        "situacao": situacao_parada, "fora": fora,
                        "nao_carregado": ({"motivo": marca_parada["motivo"], "observacao": marca_parada["observacao"],
                                           "operador": marca_parada["operador"]} if marca_parada else None),
                        "pedidos": pedidos})

    de_pedido = [p for p in paradas if p["situacao"] != "FORA"]
    nao_carregadas = [p for p in de_pedido if p["situacao"] == "NAO_CARREGADA"]
    pendentes = sum(1 for p in de_pedido if p["situacao"] == "PENDENTE")
    if not carreg:
        estado = SEM_CONFERENCIA
    elif carreg["estado"] != "FECHADO":
        estado = CARREGANDO
    else:
        estado = PENDENTE if pendentes else CONFERIDO
    totais = {
        "paradas": len(de_pedido),
        "paradas_resolvidas": sum(1 for p in de_pedido if p["situacao"] in ("CARREGADA", "NAO_CARREGADA")),
        "caixas_esperadas": caixas_esperadas, "caixas_bipadas": caixas_bipadas, "caixas_digitadas": caixas_digitadas,
        "pedidos_sem_etiqueta": sum(1 for p in de_pedido for q in p["pedidos"] if q["situacao"] == "CONFIRMADO_SEM_ETIQUETA"),
        "paradas_nao_carregadas": len(nao_carregado),
        "todas_nao_carregadas": bool(de_pedido) and len(nao_carregadas) == len(paradas),
    }
    return {
        "rota": {"rota_id": rota["id"], "nome": rota["nome"], "data_rota": rota["data_rota"],
                 "motorista": rota["motorista_nome"], "placa": placa, "status": rota["status"],
                 "somente_leitura": bool(motivo), "motivo_leitura": motivo},
        "estado": estado, "fechado_em": carreg["fechado_em"] if carreg else None,
        "fechado_por": carreg["fechado_por"] if carreg else None,
        "paradas": paradas, "totais": totais, "pendentes": pendentes,
    }


def painel_da_rota(conn, rota_id, hoje=None) -> dict:
    """Tudo que a tela da rota mostra. Rota que nao existe -> ErroWMS."""
    painel = _montar(conn, rota_id, hoje)
    painel.pop("pendentes")
    return painel


def estado_da_rota(conn, rota_id) -> dict:
    p = _montar(conn, rota_id)
    t = p["totais"]
    return {"estado": p["estado"], "caixas_esperadas": t["caixas_esperadas"], "caixas_bipadas": t["caixas_bipadas"],
            "caixas_digitadas": t["caixas_digitadas"], "pedidos_sem_etiqueta": t["pedidos_sem_etiqueta"],
            "paradas_nao_carregadas": t["paradas_nao_carregadas"], "faltam": p["pendentes"]}


def carregamento_conferido(conn, rota_id) -> bool:
    return estado_da_rota(conn, rota_id)["estado"] == CONFERIDO


def rotas_para_carregar(conn, hoje=None) -> list[dict]:
    """Rotas de hoje e amanha ainda nao iniciadas, pra o carregador escolher."""
    hoje = hoje or date.today()
    dias = (hoje.isoformat(), (hoje + timedelta(days=1)).isoformat())
    ids = [r["id"] for r in _linhas(
        conn, "SELECT id FROM nucleo_rotas WHERE data_rota IN (?, ?) AND status IN (?, ?) "
              "ORDER BY data_rota, motorista_nome, id", (*dias, banco.ROTA_PLANEJADA, banco.ROTA_ACEITA))]
    rotas = []
    for rota_id in ids:
        p = _montar(conn, rota_id, hoje)
        t = p["totais"]
        rotas.append({"rota_id": rota_id, "nome": p["rota"]["nome"], "data_rota": p["rota"]["data_rota"],
                      "motorista": p["rota"]["motorista"], "placa": p["rota"]["placa"], "paradas": t["paradas"],
                      "caixas_esperadas": t["caixas_esperadas"], "caixas_bipadas": t["caixas_bipadas"],
                      "estado": p["estado"]})
    return rotas

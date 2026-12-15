# -*- coding: utf-8 -*-
"""
painel_agentes/expedicao_carregamento.py

Bipagem das caixas no carregamento (28/11/2026): o carregador escolhe a rota no app do galpao
e bipa a etiqueta de cada caixa (expedicao_volumes). Este modulo guarda o que foi conferido
e le a rota: paradas, pedidos de cada parada, caixas esperadas x bipadas e o estado do
carregamento. Tambem grava bipe, marcacoes (sem etiqueta / nao carregado) e o fechamento.

Modulo de dados puro (sem Flask). Nunca chama a Stokki. Le e grava o nosso banco; so o fechar() fala com a
Vuupt: tira da rota (e pode cancelar a rota) cada pedido marcado nao carregado, por nucleo.carregamento
(tirar_parada_nao_carregada), o mesmo caminho do checklist.
Tabelas: expedicao_carregamentos (um por rota), _bipes (caixa conferida), _marcas (pedido
carregado sem etiqueta / parada nao carregada) e _avisos (saida sem conferencia ja avisada).
"""
import re
import sqlite3
from datetime import date, datetime, timedelta

import chaves_sistema
import wms
import wms_separacao as sep
import expedicao_volumes as ev
from nucleo import banco, tempos
from nucleo.carregamento import _veiculo, MOTIVOS_DESMARCAR, MOTIVO_OUTROS, tirar_parada_nao_carregada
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
    por padrao e o aviso so vale com a tela ligada. O ativo se liga na tela Liberacoes
    (chaves_sistema: tela > config > padrao); o aviso continua so no config."""
    bloco = ((config or {}).get("expedicao") or {}).get("carregamento_bipado") or {}
    ativo = chaves_sistema.ligado(config or {}, "expedicao.carregamento_bipado.ativo")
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


def _herdar_carregamento(conn, rota) -> None:
    """Rota reenviada (mesmo rascunho de uma rota CANCELADA que tinha carregamento) herda o carregamento,
    os bipes e as marcas dela. So vale pra rota que ainda nao tem linha propria."""
    if not rota["rascunho_id"] or rota["status"] == banco.ROTA_CANCELADA:    # cancelada nao puxa de volta (pingue-pongue)
        return
    if _ler(conn, "SELECT 1 FROM expedicao_carregamentos WHERE rota_id = ?", (rota["id"],)):
        return
    antiga = _ler(conn, "SELECT r.id FROM nucleo_rotas r JOIN expedicao_carregamentos c ON c.rota_id = r.id "
                        "WHERE r.rascunho_id = ? AND r.status = ? AND r.data_rota = ? AND r.id <> ? ORDER BY r.id DESC LIMIT 1",
                  (rota["rascunho_id"], banco.ROTA_CANCELADA, rota["data_rota"], rota["id"]))
    if not antiga:
        return
    def _passar():
        for tabela in ("expedicao_carregamentos", "expedicao_carregamento_bipes", "expedicao_carregamento_marcas"):
            conn.execute(f"UPDATE {tabela} SET rota_id = ? WHERE rota_id = ?", (rota["id"], antiga["id"]))
    if conn.in_transaction:        # chamada de dentro de uma gravacao (_exigir_aberta): a transacao dela cobre
        _passar()
    else:
        with sep._tx(conn):
            _passar()


def _montar(conn, rota_id, hoje=None) -> dict:
    """Le tudo da rota de uma vez (paradas, pedidos, caixas, marcas) e devolve o painel completo."""
    hoje = hoje or date.today()
    rota = _ler(conn, "SELECT * FROM nucleo_rotas WHERE id = ?", (rota_id,))
    if not rota:
        raise wms.ErroWMS("Rota nao encontrada.")
    motivo = _motivo_leitura(rota, hoje)
    placa = _veiculo(conn, rota["agent_id"])[0] if rota["agent_id"] is not None else None
    _herdar_carregamento(conn, rota)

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
        if marca_parada and marca_parada["removido_em"]:
            marca_parada = None        # ja saiu da rota e a parada voltou a ficar ativa: nao resolve nada, volta a pendente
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
        # fechado com parada marcada nao carregada que ainda nao saiu da rota (marca feita depois) nao esta conferido
        estado = PENDENTE if pendentes or nao_carregadas else CONFERIDO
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



# ---------------------------------------------------------------------------
# Gravacao: bipar, digitar e desfazer
# ---------------------------------------------------------------------------

def _exigir_aberta(conn, rota_id, operador, hoje=None) -> dict:
    """Pre-condicao de toda gravacao (chamar dentro de _tx): rota carregavel e carregamento nao
    FECHADO. Cria a linha de expedicao_carregamentos na primeira gravacao. Devolve a rota."""
    hoje = hoje or date.today()
    rota = _ler(conn, "SELECT * FROM nucleo_rotas WHERE id = ?", (rota_id,))
    if not rota:
        raise wms.ErroWMS("Rota nao encontrada.")
    motivo = _motivo_leitura(rota, hoje)
    if motivo:
        raise wms.ErroWMS(motivo)
    _herdar_carregamento(conn, rota)       # rota reenviada: antes de criar a linha propria
    carreg = _ler(conn, "SELECT estado FROM expedicao_carregamentos WHERE rota_id = ?", (rota_id,))
    if carreg and carreg["estado"] == "FECHADO":
        raise wms.ErroWMS("Carregamento fechado. Toque em Reabrir pra continuar.")
    if not carreg:
        conn.execute("INSERT INTO expedicao_carregamentos (rota_id, estado, aberto_em, aberto_por) VALUES (?, 'ABERTO', ?, ?)",
                     (rota_id, wms.agora(), sep._op(operador)[1]))
    return rota


def _paradas_do_pedido(conn, rota_id, codigo) -> list[dict]:
    return [p for p in _linhas(conn, "SELECT * FROM nucleo_paradas WHERE rota_id = ? AND situacao <> ? ORDER BY ordem, id",
                               (rota_id, banco.PARADA_CANCELADA)) if codigo in (pedidos_da_parada(p["codigo"]) or [])]


def _parada_do_pedido(conn, rota_id, codigo, hoje) -> dict:
    """Parada desta rota que leva o pedido; recusa se ele e de outra rota carregavel ou de nenhuma."""
    paradas = _paradas_do_pedido(conn, rota_id, codigo)
    if paradas:
        return paradas[0]
    dias = ((hoje or date.today()).isoformat(), ((hoje or date.today()) + timedelta(days=1)).isoformat())
    for r in _linhas(conn, "SELECT id, motorista_nome FROM nucleo_rotas WHERE id <> ? AND data_rota IN (?, ?) AND status IN (?, ?)",
                     (rota_id, *dias, banco.ROTA_PLANEJADA, banco.ROTA_ACEITA)):
        if _paradas_do_pedido(conn, r["id"], codigo):
            raise wms.ErroWMS(f"Essa caixa e da rota de {r['motorista_nome']}, nao desta.")
    raise wms.ErroWMS(f"{codigo} nao esta nesta rota.")


def _recusar_por_marca(conn, rota_id, codigo) -> None:
    for p in _paradas_do_pedido(conn, rota_id, codigo):
        if _ler(conn, "SELECT 1 FROM expedicao_carregamento_marcas WHERE rota_id = ? AND service_id = ? AND situacao = 'NAO_CARREGADO' "
                      "AND removido_em IS NULL", (rota_id, p["service_id"])):
            raise wms.ErroWMS(f"{codigo} esta como nao carregado. Desfaca a marcacao antes de bipar.")
        if _ler(conn, "SELECT 1 FROM expedicao_carregamento_marcas WHERE rota_id = ? AND service_id = ? AND codigo = ? "
                      "AND situacao = 'SEM_ETIQUETA'", (rota_id, p["service_id"], codigo)):
            raise wms.ErroWMS(f"{codigo} foi confirmado sem etiqueta. Desfaca a confirmacao antes de bipar.")


def _gravar_bipe(conn, rota_id, vol, operador, origem, hoje) -> dict:
    """vol = linha de expedicao_volumes (ativa). Chamar dentro de _tx, depois de _exigir_aberta."""
    codigo, numero = vol["codigo"], vol["numero"]
    parada = _parada_do_pedido(conn, rota_id, codigo, hoje)
    _recusar_por_marca(conn, rota_id, codigo)
    op_id, op_nome = sep._op(operador)
    try:
        conn.execute("INSERT INTO expedicao_carregamento_bipes (rota_id, id_caixa, codigo, numero, service_id, origem, operador, bipado_em) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (rota_id, vol["id_caixa"], codigo, numero, parada["service_id"], origem, op_nome, wms.agora()))
    except sqlite3.IntegrityError:
        antes = _ler(conn, "SELECT operador, bipado_em FROM expedicao_carregamento_bipes WHERE rota_id = ? AND id_caixa = ? "
                           "AND desfeito_em IS NULL", (rota_id, vol["id_caixa"]))
        quem = f"{antes['operador']} {antes['bipado_em'][11:16]}" if antes else "outro operador"
        raise wms.ErroWMS(f"Caixa {numero} do {codigo} ja foi bipada ({quem}).")
    bipadas = _ler(conn, "SELECT COUNT(*) AS n FROM expedicao_carregamento_bipes b JOIN expedicao_volumes v ON v.id_caixa = b.id_caixa "
                         "WHERE b.rota_id = ? AND b.desfeito_em IS NULL AND v.anulado_em IS NULL AND v.codigo = ?",
                   (rota_id, codigo))["n"]
    return {"codigo": codigo, "numero": numero, "total": vol["total"], "bipadas": bipadas,
            "service_id": parada["service_id"], "pedido_completo": bipadas >= vol["total"]}


def bipar(conn, rota_id, texto, operador, hoje=None) -> dict:
    """Confere uma caixa pela etiqueta (QR 'FV|PS|n|total|id'). Recusa com ErroWMS e o motivo."""
    bruto = str(texto or "").strip()
    partes = bruto.split("|")
    if partes[0].strip().upper() != "FV" or len(partes) < 4:
        raise wms.ErroWMS("Isso nao e etiqueta de caixa.")
    if len(partes) == 4:
        raise wms.ErroWMS("Etiqueta sem identificacao da caixa (antiga): confirme o pedido a mao.")
    nao_reconhecida = wms.ErroWMS("Etiqueta nao reconhecida. Reimprima a etiqueta do pedido.")
    try:
        codigo = ev.codigo_base(partes[1])
    except wms.ErroWMS:
        raise nao_reconhecida
    with sep._tx(conn):
        _exigir_aberta(conn, rota_id, operador, hoje)
        vol = _ler(conn, "SELECT * FROM expedicao_volumes WHERE id_caixa = ?", (partes[4].strip().upper(),))
        if not vol or vol["codigo"] != codigo:
            raise nao_reconhecida
        if vol["anulado_em"]:
            raise wms.ErroWMS(f"Etiqueta antiga do {codigo}: o total de caixas mudou. Use a etiqueta nova.")
        return _gravar_bipe(conn, rota_id, vol, operador, "BIPE", hoje)


def digitar_caixa(conn, rota_id, codigo, numero, operador, hoje=None) -> dict:
    """Mesma conferencia, pelo numero digitado (etiqueta que nao le). Grava origem DIGITADO."""
    codigo = ev.codigo_base(codigo)
    with sep._tx(conn):
        _exigir_aberta(conn, rota_id, operador, hoje)
        _parada_do_pedido(conn, rota_id, codigo, hoje)
        _recusar_por_marca(conn, rota_id, codigo)
        caixas = _linhas(conn, "SELECT * FROM expedicao_volumes WHERE codigo = ? AND anulado_em IS NULL ORDER BY numero", (codigo,))
        if not caixas:
            raise wms.ErroWMS(f"{codigo} nao tem etiqueta: use Carregado sem etiqueta.")
        vol = next((c for c in caixas if str(c["numero"]) == str(numero).strip()), None)
        if not vol:
            raise wms.ErroWMS(f"{codigo} tem {caixas[0]['total']} caixas: a caixa {numero} nao existe.")
        return _gravar_bipe(conn, rota_id, vol, operador, "DIGITADO", hoje)


def desfazer_bipe(conn, rota_id, codigo, operador, numero=None, hoje=None) -> dict:
    """Desfaz o bipe de uma caixa (numero) ou de todas as do pedido na rota."""
    codigo = ev.codigo_base(codigo)
    with sep._tx(conn):
        _exigir_aberta(conn, rota_id, operador, hoje)
        sql = ("UPDATE expedicao_carregamento_bipes SET desfeito_em = ?, desfeito_por = ? "
               "WHERE rota_id = ? AND codigo = ? AND desfeito_em IS NULL")
        params = [wms.agora(), sep._op(operador)[1], rota_id, codigo]
        if numero is not None:
            try:
                numero = int(numero)
            except (TypeError, ValueError):
                raise wms.ErroWMS("Numero da caixa invalido.")
            sql += " AND numero = ?"
            params.append(numero)
        n = conn.execute(sql, params).rowcount
        if not n:
            raise wms.ErroWMS(f"Nenhuma caixa bipada do {codigo} nesta rota.")
        return {"desfeitos": n}


# ---------------------------------------------------------------------------
# Gravacao: sem etiqueta e nao carregado (o que o carregador resolve sem bipe)
# ---------------------------------------------------------------------------

def _quantidade_caixas(caixas) -> int:
    """int (nao bool) ou texto so de digitos, de 1 a 300."""
    if isinstance(caixas, str) and caixas.strip().isdigit():
        caixas = int(caixas.strip())
    if isinstance(caixas, bool) or not isinstance(caixas, int) or not 1 <= caixas <= 300:
        raise wms.ErroWMS("Informe quantas caixas subiram (1 a 300).")
    return caixas


def _parada_da_rota(conn, rota_id, service_id) -> dict:
    for p in _linhas(conn, "SELECT * FROM nucleo_paradas WHERE rota_id = ? AND situacao <> ? ORDER BY ordem, id",
                     (rota_id, banco.PARADA_CANCELADA)):
        if str(p["service_id"]) == str(service_id):
            return p
    raise wms.ErroWMS("Parada nao encontrada nesta rota.")


def confirmar_sem_etiqueta(conn, rota_id, service_id, codigo, caixas, operador, hoje=None) -> dict:
    """Pedido da parada que subiu sem etiqueta: o carregador informa quantas caixas. Repetir troca a quantidade."""
    codigo = ev.codigo_base(codigo)
    caixas = _quantidade_caixas(caixas)
    with sep._tx(conn):
        _exigir_aberta(conn, rota_id, operador, hoje)
        parada = _parada_da_rota(conn, rota_id, service_id)
        if codigo not in (pedidos_da_parada(parada["codigo"]) or []):
            raise wms.ErroWMS(f"{codigo} nao e desta parada.")
        if _ler(conn, "SELECT 1 FROM expedicao_carregamento_marcas WHERE rota_id = ? AND service_id = ? AND situacao = 'NAO_CARREGADO' "
                      "AND removido_em IS NULL", (rota_id, parada["service_id"])):
            raise wms.ErroWMS(f"{codigo} esta como nao carregado. Desfaca a marcacao antes.")
        if _ler(conn, "SELECT 1 FROM expedicao_volumes WHERE codigo = ? AND anulado_em IS NULL", (codigo,)):
            raise wms.ErroWMS(f"{codigo} tem etiqueta: bipe as caixas.")
        conn.execute("INSERT OR REPLACE INTO expedicao_carregamento_marcas (rota_id, service_id, codigo, situacao, caixas, operador, marcado_em) "
                     "VALUES (?, ?, ?, 'SEM_ETIQUETA', ?, ?, ?)",
                     (rota_id, parada["service_id"], codigo, caixas, sep._op(operador)[1], wms.agora()))
        return {"codigo": codigo, "caixas": caixas}


def marcar_nao_carregado(conn, rota_id, service_id, motivo, observacao, operador, hoje=None) -> dict:
    """Parada que nao foi pro caminhao. Desfaz os bipes dos pedidos dela e apaga os 'sem etiqueta'."""
    if motivo not in MOTIVOS_DESMARCAR:
        raise wms.ErroWMS(f"Motivo invalido. Escolha: {', '.join(MOTIVOS_DESMARCAR)}.")
    observacao = (str(observacao).strip()[:500] if observacao is not None else "") or None
    if motivo == MOTIVO_OUTROS and not observacao:
        raise wms.ErroWMS("Descreva o motivo em Outros.")
    with sep._tx(conn):
        _exigir_aberta(conn, rota_id, operador, hoje)
        parada = _parada_da_rota(conn, rota_id, service_id)
        pedidos = pedidos_da_parada(parada["codigo"])
        if not pedidos:
            raise wms.ErroWMS("Essa parada nao tem caixa pra carregar.")
        op_nome = sep._op(operador)[1]
        agora = wms.agora()
        n = conn.execute(
            "UPDATE expedicao_carregamento_bipes SET desfeito_em = ?, desfeito_por = ? WHERE rota_id = ? AND desfeito_em IS NULL "
            f"AND codigo IN ({','.join('?' * len(pedidos))})", (agora, op_nome, rota_id, *pedidos)).rowcount
        conn.execute("DELETE FROM expedicao_carregamento_marcas WHERE rota_id = ? AND service_id = ? AND situacao = 'SEM_ETIQUETA'",
                     (rota_id, parada["service_id"]))
        conn.execute("INSERT OR REPLACE INTO expedicao_carregamento_marcas (rota_id, service_id, codigo, situacao, motivo, observacao, "
                     "operador, marcado_em, removido_em) VALUES (?, ?, '', 'NAO_CARREGADO', ?, ?, ?, ?, NULL)",
                     (rota_id, parada["service_id"], motivo, observacao, op_nome, agora))
        return {"pedidos": pedidos, "bipes_desfeitos": n}


def desfazer_marca(conn, rota_id, service_id, operador, codigo="", hoje=None) -> dict:
    """codigo vazio desfaz o 'nao carregado' da parada; com codigo desfaz o 'sem etiqueta' do pedido.
    Apaga a linha (nao marca removido_em): senao a marca continuaria barrando o bipe."""
    with sep._tx(conn):
        _exigir_aberta(conn, rota_id, operador, hoje)
        if not str(codigo or "").strip():
            saiu = _ler(conn, "SELECT p.codigo FROM expedicao_carregamento_marcas m JOIN nucleo_paradas p ON p.rota_id = m.rota_id "
                              "AND p.service_id = m.service_id WHERE m.rota_id = ? AND m.service_id = ? AND m.situacao = 'NAO_CARREGADO' "
                              "AND m.removido_em IS NOT NULL", (rota_id, service_id))
            if saiu:       # a parada ja saiu da rota (CANCELADA): _parada_da_rota nao a acha mais
                raise wms.ErroWMS(f"{saiu['codigo']} ja saiu da rota. Pra voltar, fale com o escritorio.")
        parada = _parada_da_rota(conn, rota_id, service_id)
        if not str(codigo or "").strip():
            marca = _ler(conn, "SELECT * FROM expedicao_carregamento_marcas WHERE rota_id = ? AND service_id = ? AND situacao = 'NAO_CARREGADO'",
                         (rota_id, parada["service_id"]))
            if not marca:
                raise wms.ErroWMS("Essa parada nao esta marcada como nao carregada.")
            if marca["removido_em"]:
                raise wms.ErroWMS(f"{parada['codigo']} ja saiu da rota. Pra voltar, fale com o escritorio.")
            conn.execute("DELETE FROM expedicao_carregamento_marcas WHERE rota_id = ? AND service_id = ? AND codigo = '' "
                         "AND situacao = 'NAO_CARREGADO'", (rota_id, parada["service_id"]))
            return {"desfeita": "NAO_CARREGADO"}
        codigo = ev.codigo_base(codigo)
        n = conn.execute("DELETE FROM expedicao_carregamento_marcas WHERE rota_id = ? AND service_id = ? AND codigo = ? "
                         "AND situacao = 'SEM_ETIQUETA'", (rota_id, parada["service_id"], codigo)).rowcount
        if not n:
            raise wms.ErroWMS(f"{codigo} nao esta confirmado sem etiqueta.")
        return {"desfeita": "SEM_ETIQUETA"}


# ---------------------------------------------------------------------------
# Fechar e reabrir (e aqui, e so aqui, que o nao carregado sai de verdade da rota)
# ---------------------------------------------------------------------------

def _pendentes(painel) -> list[dict]:
    lista = []
    for p in painel["paradas"]:
        if p["situacao"] != "PENDENTE":
            continue
        for q in p["pedidos"]:
            if q["situacao"] == "SEM_ETIQUETA":
                falta = f"{q['codigo']} sem etiqueta: confirme ou marque nao carregado"
            elif q["situacao"] == "FALTAM":
                falta = f"{q['codigo']}: faltam {q['total'] - q['bipadas']} de {q['total']} caixas"
            else:
                continue
            lista.append({"service_id": p["service_id"], "codigo": q["codigo"], "falta": falta})
    return lista


def _sucesso_fechado(conn, rota_id, carreg, rota_cancelada=None) -> dict:
    if rota_cancelada is None:
        rota_cancelada = _ler(conn, "SELECT status FROM nucleo_rotas WHERE id = ?", (rota_id,))["status"] == banco.ROTA_CANCELADA
    return {"ok": True, "estado": CONFERIDO, "rota_cancelada": rota_cancelada,
            "totais": {k: carreg[k] for k in ("caixas_bipadas", "caixas_digitadas", "pedidos_sem_etiqueta", "paradas_nao_carregadas")}}


def fechar(conn, rota_id, operador, *, tirar=None, hoje=None) -> dict:
    """Fecha o carregamento. Pendencia -> {ok False, pendentes} sem mudar nada. Depois tira da rota cada
    parada marcada nao carregada (commit por parada; repetir so tenta as que ainda nao sairam). Qualquer
    falha deixa o carregamento ABERTO ({ok False, falhas, removidos}); vuupt_indisponivel interrompe as demais."""
    carreg = _ler(conn, "SELECT * FROM expedicao_carregamentos WHERE rota_id = ?", (rota_id,))
    if carreg and carreg["estado"] == "FECHADO":
        if _montar(conn, rota_id, hoje)["estado"] == CONFERIDO:
            return _sucesso_fechado(conn, rota_id, carreg)
        raise wms.ErroWMS("Carregamento fechado. Toque em Reabrir pra continuar.")
    with sep._tx(conn):
        _exigir_aberta(conn, rota_id, operador, hoje)
    painel = _montar(conn, rota_id, hoje)
    pendentes = _pendentes(painel)
    if pendentes:
        return {"ok": False, "pendentes": pendentes}

    op_nome = sep._op(operador)[1]
    usuario = f"galpao:{op_nome}"
    removidos, falhas, rota_cancelada, interrompido = [], [], False, None
    marcas = _linhas(conn, "SELECT * FROM expedicao_carregamento_marcas WHERE rota_id = ? AND situacao = 'NAO_CARREGADO' "
                           "AND removido_em IS NULL ORDER BY marcado_em, service_id", (rota_id,))
    for marca in marcas:
        parada = _ler(conn, "SELECT * FROM nucleo_paradas WHERE rota_id = ? AND service_id = ?", (rota_id, marca["service_id"]))
        if not parada or parada["situacao"] == banco.PARADA_CANCELADA:
            # parada que nao existe nesta rota (marca herdada) ou ja cancelada (escritorio moveu o pedido, ou a retirada
            # anterior deu certo e caiu antes de gravar removido_em): ja esta fora, nao passa pelo tirar
            conn.execute("UPDATE expedicao_carregamento_marcas SET removido_em = ? WHERE rota_id = ? AND service_id = ? AND situacao = 'NAO_CARREGADO'",
                         (wms.agora(), rota_id, marca["service_id"]))
            conn.commit()
            continue
        if interrompido:
            falhas.append({"service_id": marca["service_id"], "codigo": parada["codigo"] if parada else "", "erro": interrompido})
            continue
        rota = _ler(conn, "SELECT * FROM nucleo_rotas WHERE id = ?", (rota_id,))
        r = tirar_parada_nao_carregada(conn, rota, parada, marca["motivo"], marca["observacao"], usuario=usuario, tirar=tirar)
        if not r.get("ok"):
            falhas.append({"service_id": marca["service_id"], "codigo": parada["codigo"], "erro": r.get("erro") or "Nao foi possivel tirar da rota."})
            if r.get("vuupt_indisponivel"):
                interrompido = falhas[-1]["erro"]
            continue
        conn.execute("UPDATE expedicao_carregamento_marcas SET removido_em = ? WHERE rota_id = ? AND service_id = ? AND situacao = 'NAO_CARREGADO'",
                     (wms.agora(), rota_id, marca["service_id"]))
        conn.commit()
        removidos.append(marca["service_id"])
        rota_cancelada = rota_cancelada or bool(r.get("rota_cancelada"))
    if falhas:
        return {"ok": False, "falhas": falhas, "removidos": removidos}

    with sep._tx(conn):
        # reconfere na mesma transacao da gravacao: outro celular pode ter mexido durante as retiradas
        painel = _montar(conn, rota_id, hoje)
        atual = _ler(conn, "SELECT estado FROM expedicao_carregamentos WHERE rota_id = ?", (rota_id,))
        if atual["estado"] == "FECHADO":
            fechado = _ler(conn, "SELECT * FROM expedicao_carregamentos WHERE rota_id = ?", (rota_id,))
            if painel["estado"] == CONFERIDO:
                return _sucesso_fechado(conn, rota_id, fechado, rota_cancelada)
            raise wms.ErroWMS("Carregamento fechado. Toque em Reabrir pra continuar.")
        pendentes = _pendentes(painel)
        if pendentes:
            return {"ok": False, "pendentes": pendentes, "removidos": removidos}
        novas = [p for p in painel["paradas"] if p["situacao"] == "NAO_CARREGADA"]
        if novas:
            return {"ok": False, "removidos": removidos, "falhas": [
                {"service_id": p["service_id"], "codigo": p["codigo"],
                 "erro": "Marcada como nao carregada durante o fechamento: toque em Fechar de novo."} for p in novas]}
        t = painel["totais"]
        conn.execute("UPDATE expedicao_carregamentos SET estado = 'FECHADO', fechado_em = ?, fechado_por = ?, caixas_bipadas = ?, "
                     "caixas_digitadas = ?, pedidos_sem_etiqueta = ?, paradas_nao_carregadas = ? WHERE rota_id = ?",
                     (wms.agora(), op_nome, t["caixas_bipadas"], t["caixas_digitadas"], t["pedidos_sem_etiqueta"],
                      t["paradas_nao_carregadas"], rota_id))
    return _sucesso_fechado(conn, rota_id, _ler(conn, "SELECT * FROM expedicao_carregamentos WHERE rota_id = ?", (rota_id,)),
                            rota_cancelada)


def reabrir(conn, rota_id, operador, hoje=None) -> dict:  # operador: so por simetria com as demais acoes
    """Volta um carregamento FECHADO pra CARREGANDO. Quem ja saiu da rota (nao carregado) nao volta."""
    with sep._tx(conn):
        rota = _ler(conn, "SELECT * FROM nucleo_rotas WHERE id = ?", (rota_id,))
        if not rota:
            raise wms.ErroWMS("Rota nao encontrada.")
        motivo = _motivo_leitura(rota, hoje or date.today())
        if motivo:
            raise wms.ErroWMS(motivo)
        carreg = _ler(conn, "SELECT estado FROM expedicao_carregamentos WHERE rota_id = ?", (rota_id,))
        if not carreg or carreg["estado"] != "FECHADO":
            raise wms.ErroWMS("Carregamento ja esta aberto.")
        conn.execute("UPDATE expedicao_carregamentos SET estado = 'ABERTO', fechado_em = NULL, fechado_por = NULL WHERE rota_id = ?", (rota_id,))
    return {"estado": CARREGANDO}


def subiram_sem_etiqueta(conn, dias: int = 7) -> list[dict]:
    """Pedidos confirmados sem etiqueta nos ultimos `dias` dias, do mais novo pro mais antigo."""
    corte = f"{(date.today() - timedelta(days=dias)).isoformat()} 00:00:00"
    return _linhas(
        conn, "SELECT m.codigo, m.caixas, m.operador, m.marcado_em, m.rota_id, r.motorista_nome AS motorista, r.data_rota "
              "FROM expedicao_carregamento_marcas m JOIN nucleo_rotas r ON r.id = m.rota_id "
              "WHERE m.situacao = 'SEM_ETIQUETA' AND m.marcado_em >= ? ORDER BY m.marcado_em DESC, m.rota_id DESC", (corte,))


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


def rotas_que_sairam_sem_conferencia(conn, agora=None, janela_min: int = 90) -> list[dict]:
    """Rotas de hoje que entraram em EM_ROTA nos ultimos janela_min minutos sem o carregamento conferido,
    (90 = sync das rotas a cada 30 min + rotina a cada 10 min + folga pra um sync perdido: a rota so chega
    ao banco depois de sair), com ao menos uma parada de pedido e ainda nao avisadas. Por iniciada_em. NAO chamar com transacao
    aberta: a leitura de cada rota pode gravar (heranca de rota reenviada) e comita. iniciada_em e hora
    local (banco.agora(), vuupt_para_local) ou o ocorrido_em do app, que pode vir com 'T'; tempos.parse_ts
    aceita os dois (e ignora fuso, como o resto do nucleo)."""
    agora = agora or datetime.now()
    inicio = agora - timedelta(minutes=janela_min)
    achadas = []
    for r in _linhas(conn, "SELECT id, iniciada_em FROM nucleo_rotas WHERE data_rota = ? AND status = ? "
                           "AND iniciada_em IS NOT NULL AND id NOT IN (SELECT rota_id FROM expedicao_carregamento_avisos)",
                     (agora.date().isoformat(), banco.ROTA_EM_ROTA)):
        saiu = tempos.parse_ts(r["iniciada_em"])
        if not saiu or not inicio <= saiu <= agora:
            continue
        p = _montar(conn, r["id"], agora.date())
        t = p["totais"]
        if p["estado"] == CONFERIDO or not t["paradas"]:
            continue
        achadas.append((saiu, r["id"], {
            "rota_id": r["id"], "nome": p["rota"]["nome"], "motorista": p["rota"]["motorista"], "placa": p["rota"]["placa"],
            "estado": p["estado"], "caixas_bipadas": t["caixas_bipadas"], "caixas_esperadas": t["caixas_esperadas"]}))
    return [x[2] for x in sorted(achadas, key=lambda x: (x[0], x[1]))]


def marcar_avisadas(conn, rota_ids, agora=None) -> None:
    quando = (agora or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    for rota_id in rota_ids:
        conn.execute("INSERT OR IGNORE INTO expedicao_carregamento_avisos (rota_id, avisado_em) VALUES (?, ?)", (rota_id, quando))
    conn.commit()


def _plural(n, singular, plural) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _selo(painel) -> dict | None:
    """Selo curto de uma rota pra Torre e o planejamento; None se a rota nao tem parada de pedido."""
    t, estado = painel["totais"], painel["estado"]
    if not t["paradas"]:
        return None
    detalhes = []
    if t["pedidos_sem_etiqueta"]:
        detalhes.append(_plural(t["pedidos_sem_etiqueta"], "pedido sem etiqueta", "pedidos sem etiqueta"))
    if t["paradas_nao_carregadas"]:
        detalhes.append(_plural(t["paradas_nao_carregadas"], "não carregado", "não carregados"))
    if t["caixas_digitadas"]:
        detalhes.append(_plural(t["caixas_digitadas"], "caixa digitada", "caixas digitadas"))
    visiveis = "".join(f" · {d}" for d in detalhes if "digitada" not in d)    # digitadas ficam so no title
    if estado == CONFERIDO:
        texto, cor = f"Carregamento conferido · {_plural(t['caixas_esperadas'], 'caixa', 'caixas')}{visiveis}", "verde"
    elif estado == CARREGANDO:
        texto, cor = f"Carregando · {t['caixas_bipadas']} de {_plural(t['caixas_esperadas'], 'caixa', 'caixas')}{visiveis}", "amarelo"
    elif estado == PENDENTE:
        faltam = painel["pendentes"]
        texto = (f"Falta {faltam} pedido" if faltam == 1 else f"Faltam {faltam} pedidos") if faltam else "Conferência pendente"
        cor = "amarelo"
    else:
        saiu = painel["rota"]["status"] in (banco.ROTA_EM_ROTA, banco.ROTA_CONCLUIDA)
        return {"estado": estado, "texto": "Saiu sem conferência" if saiu else "Sem conferência",
                "cor": "vermelho" if saiu else "cinza", "detalhes": []}
    return {"estado": estado, "texto": texto, "cor": cor, "detalhes": detalhes}


def selos_por_vuupt_route_id(conn, vuupt_route_ids) -> dict:
    """{vuupt_route_id: selo} so das rotas que existem em nucleo_rotas e tem parada de pedido.
    Uma consulta acha as rotas; o resto sai de _montar (que pode gravar a heranca e commita)."""
    ids = sorted({int(i) for i in vuupt_route_ids if i is not None})
    if not ids:
        return {}
    marcas = ",".join("?" * len(ids))
    selos = {}
    for r in _linhas(conn, f"SELECT id, vuupt_route_id FROM nucleo_rotas WHERE vuupt_route_id IN ({marcas})", tuple(ids)):
        selo = _selo(_montar(conn, r["id"]))
        if selo:
            selos[r["vuupt_route_id"]] = selo
    return selos

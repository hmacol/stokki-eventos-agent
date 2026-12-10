# -*- coding: utf-8 -*-
"""
stokki/fila_reenvio.py

Fila do Reenvio da tela /pedidos do painel quando a Stokki esta ocupada (Hugo, 10/12: "quando a stokki
esteja ocupada inclua na fila"). Stokki livre: o reenvio roda na hora, como sempre. Ocupada: o clique grava
uma linha em reenvios_fila (NA_FILA) e volta; o worker do portal (portal_cliente/enviar_stokki.py, ciclo de
20 s) pega a trava da Stokki e roda o reenvio inteiro (acoes_pedidos.reenviar, com todas as conferencias de
novo). A tela acompanha por andamento().

Status: NA_FILA -> RODANDO -> OK | ERRO. Recusa de regra (pedido ainda aberto, cancelado na Stokki...) vira
ERRO na hora; excecao (rede/sessao) volta pra NA_FILA ate MAX_TENTATIVAS. RODANDO esquecida (worker morreu)
volta pra fila depois de ORFAO_SEGUNDOS: o reenvio confere o que ja existe antes de criar, entao repetir e
seguro. Cada fim com erro registra a tratativa REENVIO_FALHOU.
"""
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

MAX_TENTATIVAS = 3
ORFAO_SEGUNDOS = 15 * 60
MAX_POR_CICLO = 10
_FMT = "%Y-%m-%d %H:%M:%S"
ABERTOS = ("NA_FILA", "RODANDO")


def _agora() -> str:
    return datetime.now().strftime(_FMT)


def garantir_tabela(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS reenvios_fila ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, service_id INTEGER NOT NULL, codigo TEXT, motivo TEXT, "
        "usuario TEXT, status TEXT NOT NULL, novo_code TEXT, erro TEXT, tentativas INTEGER DEFAULT 0, "
        "criado_em TEXT, atualizado_em TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reenvios_fila_status ON reenvios_fila (status)")


def enfileirar(conn, service_id: int, codigo: str, motivo: str, usuario: str) -> dict:
    """Uma linha NA_FILA. Pedido que ja esta na fila (NA_FILA/RODANDO) nao duplica: devolve a que existe.
    {fila_id, novo}."""
    garantir_tabela(conn)
    aberta = conn.execute(
        f"SELECT id FROM reenvios_fila WHERE service_id = ? AND status IN ({','.join('?' * len(ABERTOS))}) "
        "ORDER BY id LIMIT 1", (int(service_id), *ABERTOS)).fetchone()
    if aberta:
        return {"fila_id": aberta[0], "novo": False}
    agora = _agora()
    cur = conn.execute(
        "INSERT INTO reenvios_fila (service_id, codigo, motivo, usuario, status, tentativas, criado_em, atualizado_em) "
        "VALUES (?, ?, ?, ?, 'NA_FILA', 0, ?, ?)", (int(service_id), (codigo or "").strip(), motivo, usuario, agora, agora))
    conn.commit()
    return {"fila_id": cur.lastrowid, "novo": True}


def andamento(conn, fila_ids) -> list[dict]:
    """Linhas pedidas, na ordem dos ids: [{fila_id, status, novo_code, erro}]."""
    garantir_tabela(conn)
    ids = [int(i) for i in fila_ids]
    if not ids:
        return []
    linhas = conn.execute(
        f"SELECT id, status, novo_code, erro FROM reenvios_fila WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    por_id = {l[0]: l for l in linhas}
    return [{"fila_id": l[0], "status": l[1], "novo_code": l[2] or "", "erro": l[3] or ""}
            for l in (por_id.get(i) for i in ids) if l]


def pendentes(conn) -> int:
    """Quantas linhas esperam o worker (NA_FILA + RODANDO orfa). Sem nenhuma, o worker nem pega a trava."""
    garantir_tabela(conn)
    _soltar_orfaos(conn)
    return conn.execute("SELECT COUNT(*) FROM reenvios_fila WHERE status = 'NA_FILA'").fetchone()[0]


def _soltar_orfaos(conn) -> None:
    limite = (datetime.now() - timedelta(seconds=ORFAO_SEGUNDOS)).strftime(_FMT)
    n = conn.execute("UPDATE reenvios_fila SET status = 'NA_FILA', atualizado_em = ? "
                     "WHERE status = 'RODANDO' AND atualizado_em < ?", (_agora(), limite)).rowcount
    conn.commit()
    if n:
        logger.warning(f"fila_reenvio: {n} reenvio(s) RODANDO esquecido(s) voltaram pra fila")


def _gravar(conn, fila_id: int, **campos) -> None:
    campos["atualizado_em"] = _agora()
    sets = ", ".join(f"{k} = ?" for k in campos)
    conn.execute(f"UPDATE reenvios_fila SET {sets} WHERE id = ?", (*campos.values(), fila_id))
    conn.commit()


def processar(conn, *, reenviar, registrar_evento, limite: int = MAX_POR_CICLO) -> dict:
    """Executa ate `limite` linhas NA_FILA (mais antigas primeiro). Quem chama ja esta com a trava da Stokki.
    reenviar(service_id, motivo, usuario) -> {ok, novo_code, erro} = acoes_pedidos.reenviar com a sessao do worker;
    registrar_evento = tratativas.registrar_evento."""
    garantir_tabela(conn)
    total = {"ok": 0, "erro": 0, "de_novo": 0}
    linhas = conn.execute(
        "SELECT id, service_id, codigo, motivo, usuario, tentativas FROM reenvios_fila "
        "WHERE status = 'NA_FILA' ORDER BY id LIMIT ?", (int(limite),)).fetchall()
    for linha in linhas:
        l = dict(zip(("id", "service_id", "codigo", "motivo", "usuario", "tentativas"), tuple(linha)))
        _gravar(conn, l["id"], status="RODANDO")
        tentativas = int(l["tentativas"] or 0) + 1
        try:
            r = reenviar(l["service_id"], l["motivo"], l["usuario"])
        except Exception as e:  # noqa: BLE001 -- rede/sessao: tenta de novo no proximo ciclo
            erro = f"falha ao falar com a Stokki/Vuupt: {e}"
            logger.warning(f"fila_reenvio: {l['codigo']} tentativa {tentativas}: {e}")
            if tentativas < MAX_TENTATIVAS:
                _gravar(conn, l["id"], status="NA_FILA", tentativas=tentativas, erro=erro)
                total["de_novo"] += 1
                continue
            r = {"ok": False, "erro": erro}
        if r.get("ok"):
            _gravar(conn, l["id"], status="OK", novo_code=r.get("novo_code") or "", erro="", tentativas=tentativas)
            total["ok"] += 1
        else:
            erro = r.get("erro") or "o reenvio não foi criado"
            _gravar(conn, l["id"], status="ERRO", erro=erro, tentativas=tentativas)
            total["erro"] += 1
            registrar_evento(l["codigo"], "PEDIDOS", "REENVIO_FALHOU",
                             texto=f"{l['usuario']}: reenvio na fila não foi criado ({erro}): {l['motivo']}")
    return total

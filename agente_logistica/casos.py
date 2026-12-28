# -*- coding: utf-8 -*-
"""
agente_logistica/casos.py

Caso de acompanhamento de um pedido em risco: abre, acompanha, fecha sozinho e guarda o
"ciente" da equipe. Parte da situacao e do desfecho que a apuracao gravou; so escreve em
agente_estado, agente_casos e agente_casos_diario. Sem rede.
"""
import json
import logging
import sqlite3
from datetime import date, datetime, timedelta

from agente_logistica import banco, consulta

logger = logging.getLogger("agente_logistica.casos")

INTERNO, INSUCESSO = "INTERNO", "INSUCESSO"
MAX_DIAS_CIENTE = 30
MAX_PARADA = timedelta(hours=24)   # sem rodar por mais que isso, o que atrasou no intervalo e passivo
_CHAVE_LIGADO = "casos_ligado_em"
_CHAVE_RODADA = "casos_ultima_rodada"
# o que a equipe le no lugar do codigo (diario e tela)
ROTULO_SITUACAO = {"EM_RISCO": "em risco", "ATRASADO": "atrasado", "NO_PRAZO": "no prazo", "SEM_DATA": "sem data"}
ROTULO_FECHO = {
    "ENTREGUE_NA_DATA": "entregue na data",
    "ENTREGUE_FORA_DA_DATA": "entregue fora da data",
    "ENTREGUE": "entregue",   # sem data vigente: nao da pra dizer se foi na data
    "VOLTOU_AO_PRAZO": "voltou ao prazo",
    "SEM_DATA": "ficou sem data devida",
    "CANCELADO": "pedido cancelado",
    "RETIRADO": "pedido retirado",
    "SEM_REGISTRO": "saiu do acompanhamento sem registro de entrega",
    "ATRASADO_ANTIGO": f"atrasado há mais de {consulta.DIAS_ATRASADO_ANTIGO} dias (segue na aba dos antigos)",
}


class ErroCaso(ValueError):
    """Recusa com mensagem para a equipe."""


def ligado_em(conn: sqlite3.Connection, agora: datetime) -> datetime:
    """A ancora do passivo: quando os casos foram ligados, renovada se a rotina ficou mais de
    MAX_PARADA sem rodar. Cada chamada registra a hora da rodada."""
    with conn:
        estado = dict(conn.execute("SELECT chave, valor FROM agente_estado WHERE chave IN (?, ?)",
                                   (_CHAVE_LIGADO, _CHAVE_RODADA)).fetchall())
        ligado, ultima = estado.get(_CHAVE_LIGADO), estado.get(_CHAVE_RODADA)
        # ancora sem registro de rodada e de antes deste controle: conta como sem parada
        parada = agora - datetime.strptime(ultima, banco.FMT) if ligado and ultima else timedelta(0)
        if parada > MAX_PARADA:
            logger.warning(f"ancora renovada depois de parada de {int(parada.total_seconds() // 3600)} horas")
            ligado = None
        ligado = ligado or banco.agora_txt(agora)
        conn.executemany("INSERT OR REPLACE INTO agente_estado (chave, valor) VALUES (?, ?)",
                         ((_CHAVE_LIGADO, ligado), (_CHAVE_RODADA, banco.agora_txt(agora))))
    return datetime.strptime(ligado, banco.FMT)


def sincronizar(conn: sqlite3.Connection, agora: datetime, ligado: datetime,
                com_pendencia: frozenset[int] = frozenset()) -> dict:
    """Abre, atualiza e fecha os casos conforme a situacao de cada pedido. Os casos em
    `com_pendencia` so fecham com o desfecho do pedido."""
    situacoes = {r["codigo_base"]: r for r in conn.execute("SELECT * FROM agente_situacoes")}
    casos = {r["codigo_base"]: r for r in conn.execute("SELECT * FROM agente_casos WHERE fechado_em IS NULL")}
    corte = consulta._corte_antigo(agora.date())
    resultado = {"abertos": [], "fechados": [], "erros": 0}
    for base in sorted(situacoes.keys() | casos.keys()):
        linha, caso = situacoes.get(base), casos.get(base)
        try:
            aberto = fechado = None
            with conn:
                if caso is None:
                    if _deve_abrir(linha, ligado, corte):
                        aberto = _abrir(conn, linha, agora)
                elif linha is None:
                    if _fechar_pelo_desfecho(conn, caso, agora):
                        fechado = caso["id"]
                else:
                    _acompanhar(conn, caso, linha, agora)
                    fecho = _fecho_pela_situacao(linha, corte)
                    if fecho and caso["id"] not in com_pendencia:
                        _fechar(conn, caso["id"], fecho, agora)
                        fechado = caso["id"]
            # so conta depois do commit: se ele falhar, o pedido entra em `erros`
            if aberto:
                resultado["abertos"].append(aberto)
            if fechado:
                resultado["fechados"].append(fechado)
        except Exception:  # noqa: BLE001 - um pedido com problema nao derruba a rodada
            logger.exception(f"{base}: erro ao atualizar o caso, fica como estava")
            resultado["erros"] += 1
    return resultado


def _antigo(linha: sqlite3.Row, corte: str) -> bool:
    return linha["situacao"] == "ATRASADO" and linha["data_vigente"] < corte


def _deve_abrir(linha: sqlite3.Row, ligado: datetime, corte: str) -> bool:
    if linha["situacao"] not in ("EM_RISCO", "ATRASADO") or _antigo(linha, corte):
        return False
    # passivo (ja estava assim quando os casos foram ligados) so abre para cliente sensivel
    return bool(linha["sensivel"]) or datetime.strptime(linha["desde"], banco.FMT) > ligado


def _dados_situacao(linha: sqlite3.Row) -> dict:
    return {"situacao": linha["situacao"], "marco": linha["marco"]}


def _abrir(conn: sqlite3.Connection, linha: sqlite3.Row, agora: datetime) -> int:
    caso_id = conn.execute(
        "INSERT INTO agente_casos (codigo_base, trilho, situacao_abertura, marco_abertura, motivo_abertura, "
        "ultima_situacao, ultimo_marco, aberto_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (linha["codigo_base"], INSUCESSO if linha["insucesso_em"] else INTERNO, linha["situacao"], linha["marco"],
         linha["motivo"], linha["situacao"], linha["marco"], banco.agora_txt(agora))).lastrowid
    motivo = f" {linha['motivo']}" if linha["motivo"] else ""
    registrar(conn, caso_id, "ABERTURA", f"Caso aberto: {ROTULO_SITUACAO[linha['situacao']]}.{motivo}", agora,
              _dados_situacao(linha))
    return caso_id


def _acompanhar(conn: sqlite3.Connection, caso: sqlite3.Row, linha: sqlite3.Row, agora: datetime) -> None:
    if (linha["situacao"], linha["marco"]) != (caso["ultima_situacao"], caso["ultimo_marco"]):
        conn.execute("UPDATE agente_casos SET ultima_situacao = ?, ultimo_marco = ? WHERE id = ?",
                     (linha["situacao"], linha["marco"], caso["id"]))
        motivo = f": {linha['motivo']}" if linha["motivo"] else ""
        registrar(conn, caso["id"], "SITUACAO", f"Mudou para {ROTULO_SITUACAO[linha['situacao']]}{motivo}", agora,
                  _dados_situacao(linha))
    if linha["insucesso_em"] and caso["trilho"] == INTERNO:
        conn.execute("UPDATE agente_casos SET trilho = ? WHERE id = ?", (INSUCESSO, caso["id"]))
        motivo = f": {linha['insucesso_motivo']}" if linha["insucesso_motivo"] else "."
        registrar(conn, caso["id"], "TRILHO", f"Teve insucesso na entrega{motivo}", agora, {"trilho": INSUCESSO})


def _fecho_pela_situacao(linha: sqlite3.Row, corte: str) -> str | None:
    if linha["situacao"] == "NO_PRAZO":
        return "VOLTOU_AO_PRAZO"
    if linha["situacao"] == "SEM_DATA":
        return "SEM_DATA"
    return "ATRASADO_ANTIGO" if _antigo(linha, corte) else None


def _fechar_pelo_desfecho(conn: sqlite3.Connection, caso: sqlite3.Row, agora: datetime) -> bool:
    """Pedido sem linha de situacao. Sem desfecho o caso fica como esta."""
    achado = conn.execute("SELECT desfecho, na_data_vigente FROM agente_desfechos WHERE codigo_base = ?",
                          (caso["codigo_base"],)).fetchone()
    if not achado:
        return False
    fecho = achado["desfecho"]
    if fecho == "ENTREGUE":
        fecho = {1: "ENTREGUE_NA_DATA", 0: "ENTREGUE_FORA_DA_DATA"}.get(achado["na_data_vigente"], "ENTREGUE")
    _fechar(conn, caso["id"], fecho, agora)
    return True


def _fechar(conn: sqlite3.Connection, caso_id: int, fecho: str, agora: datetime) -> None:
    conn.execute("UPDATE agente_casos SET fechado_em = ?, fecho = ? WHERE id = ?",
                 (banco.agora_txt(agora), fecho, caso_id))
    registrar(conn, caso_id, "ENCERRAMENTO", f"Caso encerrado: {ROTULO_FECHO[fecho]}.", agora, {"fecho": fecho})


def abertos(conn: sqlite3.Connection) -> list[dict]:
    """Um dict por caso aberto, com a situacao atual do pedido (None quando nao ha mais linha)."""
    # c.* antes de s.*: no nome repetido (codigo_base) vale o primeiro, o do caso
    return [dict(r) for r in conn.execute(
        "SELECT c.*, s.* FROM agente_casos c LEFT JOIN agente_situacoes s ON s.codigo_base = c.codigo_base "
        "WHERE c.fechado_em IS NULL ORDER BY c.id")]


def registrar(conn: sqlite3.Connection, caso_id: int, tipo: str, texto: str, agora: datetime,
              dados: dict | None = None) -> None:
    """Linha no diario do caso, sem commit: quem chama abre a transacao."""
    conn.execute(
        "INSERT INTO agente_casos_diario (caso_id, em, tipo, texto, dados) VALUES (?, ?, ?, ?, ?)",
        (caso_id, banco.agora_txt(agora), tipo, texto,
         json.dumps(dados, ensure_ascii=False) if dados is not None else None))


def do_pedido(conn: sqlite3.Connection, codigo_base: str) -> list[dict]:
    """Todos os casos do pedido, do mais novo pro mais antigo, cada um com o seu diario."""
    casos = [dict(r) for r in conn.execute(
        "SELECT * FROM agente_casos WHERE codigo_base = ? ORDER BY id DESC", (codigo_base,))]
    for caso in casos:
        caso["diario"] = [dict(r) for r in conn.execute(
            "SELECT * FROM agente_casos_diario WHERE caso_id = ? ORDER BY id", (caso["id"],))]
    return casos


def marcar_ciente(conn: sqlite3.Connection, caso_id: int, motivo: str, ate: date, por: str,
                  agora: datetime | None = None) -> None:
    """A equipe ja sabe do caso ate `ate`. Nao mexe na data devida nem na situacao."""
    agora = agora or datetime.now()
    motivo = (motivo or "").strip()
    if not motivo:
        raise ErroCaso("Informe o motivo.")
    hoje = agora.date()
    limite = hoje + timedelta(days=MAX_DIAS_CIENTE)
    if not hoje <= ate <= limite:
        raise ErroCaso(f"Informe uma data entre {hoje:%d/%m/%Y} e {limite:%d/%m/%Y}.")
    with conn:
        alterados = conn.execute(
            "UPDATE agente_casos SET ciente_ate = ?, ciente_motivo = ?, ciente_por = ?, ciente_em = ? "
            "WHERE id = ? AND fechado_em IS NULL",
            (ate.isoformat(), motivo, por, banco.agora_txt(agora), caso_id)).rowcount
        if not alterados:
            raise ErroCaso("Este caso não existe ou já foi encerrado.")
        registrar(conn, caso_id, "CIENTE", f"Ciente até {ate:%d/%m}: {motivo} (por {por})", agora)

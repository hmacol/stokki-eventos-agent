# -*- coding: utf-8 -*-
"""
notificacao_entregas/situacao_canhoto.py

Em que situacao esta o canhoto de um pedido entregue: MANUAL (escritorio enviou), EM_VALIDACAO
(reprovado ou baixa em grupo sem conferencia), OK ou SEM_FOTO. So leitura. Tabela ou coluna
ausente conta como "sem linha"; qualquer outro erro do SQLite sobe.
"""
import json
import sqlite3

from nucleo import canhotos_manuais

MANUAL = "MANUAL"
EM_VALIDACAO = "EM_VALIDACAO"
OK = "OK"
SEM_FOTO = "SEM_FOTO"

_AUSENTE = ("no such table", "no such column")


def _linhas(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list:
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as e:
        if any(m in str(e) for m in _AUSENTE):
            return []
        raise


def _tem_grupo(dados_json) -> bool:
    try:
        dados = json.loads(dados_json) if dados_json else None
    except (TypeError, ValueError):
        return False
    return isinstance(dados, dict) and "grupo" in dados


def _tem_manual(conn: sqlite3.Connection, codigo: str) -> bool:
    """Leitura direta de canhotos_manuais (sem garantir_tabela: nada de escrita). Codigo fora
    do padrao PS-n ou tabela ausente = sem canhoto manual."""
    try:
        cods = canhotos_manuais.codigos_validos(codigo)
    except canhotos_manuais.CanhotoInvalido:
        return False
    marcas = ",".join("?" * len(cods))
    return bool(_linhas(conn, f"SELECT 1 FROM canhotos_manuais WHERE codigo IN ({marcas}) LIMIT 1", tuple(cods)))


def situacao(conn: sqlite3.Connection, service_id: int, codigo: str, foto_no_checklist: bool) -> str:
    if _tem_manual(conn, codigo):
        return MANUAL
    comps = _linhas(
        conn,
        "SELECT c.resultado_validacao, c.dados_json FROM nucleo_comprovantes c "
        "JOIN nucleo_paradas p ON p.id = c.parada_id "
        "WHERE p.service_id = ? AND c.tipo = 'CANHOTO'", (service_id,))
    for res, dados in comps:
        if res == "REPROVADO" or (res is None and _tem_grupo(dados)):
            return EM_VALIDACAO
    if comps or foto_no_checklist:
        return OK
    return SEM_FOTO


def foto_no_espelho(conn: sqlite3.Connection, service_id: int) -> bool:
    """Ha resposta de checklist da Vuupt no servico, pelo espelho do nucleo
    (nucleo_pedidos.qtd_checklists, gravado por nucleo/sincronizar_servicos_vuupt.py). So leitura;
    tabela/coluna ausente ou NULL = False. Usado na releitura do canhoto pendente, sem chamar a Vuupt."""
    return bool(_linhas(conn, "SELECT 1 FROM nucleo_pedidos WHERE vuupt_service_id = ? AND qtd_checklists > 0 "
                              "LIMIT 1", (service_id,)))


def aviso_revisao(conn: sqlite3.Connection, comprovante_id: int, resultado: str) -> str:
    """Texto para a pagina Canhotos depois de revisar um comprovante; "" se nao ha o que avisar."""
    linhas = _linhas(
        conn,
        "SELECT p.service_id, p.codigo FROM nucleo_comprovantes c "
        "JOIN nucleo_paradas p ON p.id = c.parada_id WHERE c.id = ?", (comprovante_id,))
    if not linhas:
        return ""
    service_id, codigo = linhas[0]
    if not _linhas(conn, "SELECT 1 FROM notificacoes_entrega WHERE service_id = ? AND canhoto_pendente = 1",
                   (service_id,)):
        return ""
    if resultado == "REPROVADO":
        return "O cliente não recebe o canhoto até alguém subir a foto certa em Canhotos pendentes."
    if resultado == "APROVADO":
        if situacao(conn, service_id, codigo, False) in (OK, MANUAL):
            return "O canhoto vai para o cliente por e-mail em até 5 minutos."
        return ("Ainda há outra foto deste pedido para revisar; o cliente recebe o canhoto "
                "quando todas estiverem aprovadas.")
    return ""

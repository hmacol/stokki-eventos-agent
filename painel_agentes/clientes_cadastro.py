# -*- coding: utf-8 -*-
"""
Cadastros > Clientes (25/12, Hugo): revisar nivel de dificuldade, horario de
atendimento e dias de recebimento de varios destinatarios de uma vez.

Grava em ajustes_complexidade_cliente, a mesma tabela do botao direito do
Planejamento. Desenho em docs/superpowers/specs/2026-12-25-tela-clientes-nivel-horario-design.md.

O mesmo documento aparece com 14 digitos (tabela clientes, CPF completado com
zeros), 11 (CPF) ou sem o zero a esquerda: a linha da tela e unica pela chave
sem zeros, e o que se grava vale para todas as formas.

O valor mostrado e o que o Planejamento usa para o documento dos pedidos
(_documento): o ajuste so vale para a forma exata; a planilha tolera os zeros
(complexidade_entrega.PorDocumento).
"""
import logging
import re
import sqlite3
from collections import Counter
from pathlib import Path

import cadastros_tabelas
from regras import complexidade_entrega as ce

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "dados" / "dados.db"
TABELA = "ajustes_complexidade_cliente"
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def chave(doc) -> str:
    return re.sub(r"\D", "", str(doc or "")).lstrip("0")


def _cpf_valido(d: str) -> bool:
    if len(d) != 11 or len(set(d)) == 1:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        if (soma * 10) % 11 % 10 != int(d[n]):
            return False
    return True


def _canonica(k: str) -> str:
    if len(k) <= 11 and _cpf_valido(k.zfill(11)):
        return k.zfill(11)
    return k.zfill(14)


def formas(k: str, vistas: set) -> set:
    return set(vistas) | {_canonica(k)}


def _consultar(sql: str) -> list:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        return []
    finally:
        conn.close()


def _carregar(caminho_planilha: str) -> tuple:
    """(clientes por chave, mapas da planilha com o documento exato)."""
    clientes: dict[str, dict] = {}

    def linha(doc):
        k = chave(doc)
        if not k:
            return None
        return clientes.setdefault(k, {"nome": "", "nome_pedido": "", "pedidos": 0, "abertos": 0,
                                       "do_pedido": Counter(), "do_ajuste": [], "da_planilha": []})

    for doc, nome in _consultar("SELECT cnpj, nome FROM clientes"):
        c = linha(doc)
        if c is not None:
            c["nome"] = c["nome"] or (nome or "").strip()

    for doc, nome, status in _consultar(
            "SELECT destinatario_codigo, destinatario_nome, status FROM nucleo_pedidos "
            "WHERE excluido_em IS NULL AND COALESCE(fluxo, 'ENTREGA') = 'ENTREGA'"):
        c = linha(doc)
        if c is None:
            continue
        c["do_pedido"][re.sub(r"\D", "", doc)] += 1
        c["pedidos"] += 1
        c["abertos"] += status in ("ABERTO", "EM_ROTA")
        c["nome_pedido"] = c["nome_pedido"] or (nome or "").strip()

    ce.carregar_ajustes_manuais()   # cria a tabela
    for (doc,) in _consultar(f"SELECT documento FROM {TABELA} ORDER BY atualizado_em DESC, documento"):
        c = linha(doc)
        if c is not None:
            c["do_ajuste"].append(doc)

    mapas = (ce.carregar_niveis(caminho_planilha), ce.carregar_horarios(caminho_planilha))
    for doc in sorted(mapas[0]):
        k = chave(doc)
        if k in clientes:
            clientes[k]["da_planilha"].append(doc)
    return clientes, mapas


def _documento(k: str, c: dict) -> str:
    """A forma que vale: a dos pedidos; sem pedido, a do ajuste, a da planilha ou a canonica."""
    if c["do_pedido"]:
        return c["do_pedido"].most_common(1)[0][0]
    return (c["do_ajuste"] or c["da_planilha"] or [_canonica(k)])[0]


def _efetivo(documento: str, mapas: tuple, ajustes: dict) -> dict:
    """O que o Planejamento usa hoje para este documento exato."""
    inicio, fim = ce.horario_efetivo(documento, mapas[1], ajustes)
    return {"nivel": ce.nivel_efetivo(documento, mapas[0], ajustes), "horario_inicio": inicio,
            "horario_fim": fim, "dias": ce.dias_efetivos(documento, ajustes)}


def listar(caminho_planilha: str) -> list:
    clientes, mapas = _carregar(caminho_planilha)
    ajustes = ce.carregar_ajustes_manuais()
    itens = []
    for k, c in clientes.items():
        doc = _documento(k, c)
        itens.append({"chave": k, "documento": doc, "nome": c["nome"] or c["nome_pedido"],
                      "pedidos": c["pedidos"], "abertos": c["abertos"],
                      "sem_classificacao": ce._e_cnpj(doc) and doc not in ajustes and doc not in mapas[0],
                      **_efetivo(doc, mapas, ajustes)})
    return sorted(itens, key=lambda i: (-i["pedidos"], i["nome"].upper(), i["chave"]))


_CAMPOS = ("nivel", "horario_inicio", "horario_fim", "dias")


def _mesclar(atual: dict, alteracao: dict) -> dict:
    """Valores atuais + so o que veio na alteracao, validados. Levanta ValueError."""
    novo = {c: atual[c] for c in _CAMPOS}
    if "nivel" in alteracao:
        if alteracao["nivel"] not in [str(n) for n in ce.NIVEIS_VALIDOS] + list(ce.NIVEIS_VALIDOS):
            raise ValueError(f"Nível inválido: {alteracao['nivel']!r} (use de 1 a 4).")
        novo["nivel"] = int(alteracao["nivel"])
    if "horario_inicio" in alteracao or "horario_fim" in alteracao:
        novo["horario_inicio"] = str(alteracao.get("horario_inicio", novo["horario_inicio"]))
        novo["horario_fim"] = str(alteracao.get("horario_fim", novo["horario_fim"]))
        if not (_HHMM.match(novo["horario_inicio"]) and _HHMM.match(novo["horario_fim"])):
            raise ValueError("Horário inválido (use HH:MM).")
        if novo["horario_inicio"] >= novo["horario_fim"]:
            raise ValueError("O início do atendimento tem que ser antes do fim.")
    if "dias" in alteracao:
        dias = alteracao["dias"]
        if not isinstance(dias, list) or not dias or any(d not in range(7) for d in dias):
            raise ValueError("Marque ao menos um dia da semana.")
        novo["dias"] = sorted(set(dias))
    return novo


def _registrar_historico(documento: str, antes: dict, depois: dict, incluiu: bool, usuario: str) -> None:
    cad = type("Cad", (), {"tabela": TABELA})
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        cadastros_tabelas.garantir_historico(conn)
        cadastros_tabelas._historico(conn, cad, documento, "INCLUIU" if incluiu else "EDITOU", antes, depois, usuario)
        conn.commit()
    finally:
        conn.close()


def _refletir(documentos: list, novo: dict, fechou: bool, usuario: str) -> tuple:
    """Rascunhos abertos e realocacao, para cada forma que os pedidos usam. O
    cadastro ja esta gravado: falha aqui vira aviso."""
    avisos, realocados = [], 0
    try:
        import planejamento_rotas
        import rascunhos_rota
        ids = []
        for documento in documentos:
            ids += planejamento_rotas._service_ids_pendentes_do_cliente(documento)
            ids += [s["id"] for s in planejamento_rotas._sem_servico_do_cliente(documento)]
        for service_id, rascunho in planejamento_rotas._rascunhos_ativos_com(ids).items():
            rascunhos_rota.atualizar_nivel_horario_parada(
                rascunho["id"], service_id, novo["nivel"], novo["horario_inicio"], novo["horario_fim"])
    except Exception as e:  # noqa: BLE001
        logger.exception(f"Cadastro de {documentos} salvo, mas os rascunhos nao atualizaram")
        avisos.append(f"Salvo, mas as rotas abertas ainda mostram o valor antigo ({e}).")
    for documento in documentos if fechou else []:
        try:
            resumo = planejamento_rotas.realocar_pedidos_do_cliente(documento, usuario)
        except Exception as e:  # noqa: BLE001
            logger.exception(f"Realocação dos pedidos do cliente {documento} falhou")
            avisos.append(f"Dias salvos, mas a realocação falhou ({e}). Clique em Salvar para tentar de novo.")
            continue
        realocados += len(resumo.get("realocados") or [])
        if resumo.get("falhas"):
            avisos.append("Salvo, mas não deu para tirar da rota: " + "; ".join(
                f"{f['codigo']} ({f['erro']})" for f in resumo["falhas"]))
        if resumo.get("sem_data"):
            avisos.append("Sem data em que o cliente receba, ficou onde está: " + ", ".join(resumo["sem_data"]))
        if resumo.get("rota_iniciada"):
            avisos.append("Rota já iniciada, o pedido continua nela: " + ", ".join(resumo["rota_iniciada"]))
    return avisos, realocados


def salvar(alteracoes: list, usuario: str, caminho_planilha: str) -> dict:
    """alteracoes: [{"chave", e so os campos alterados}]. Dias enviados com dia
    fechado sempre realocam (como o botao direito), entao repetir funciona."""
    clientes, mapas = _carregar(caminho_planilha)
    saida = {"salvos": [], "valores": {}, "erros": [], "avisos": [], "realocados": 0}
    for alteracao in alteracoes:
        alteracao = alteracao if isinstance(alteracao, dict) else {}
        k = str(alteracao.get("chave") or "")
        c = clientes.get(k)
        nome = (c["nome"] or c["nome_pedido"]) if c else ""
        try:
            if c is None:
                raise ValueError("Cliente não encontrado: recarregue a tela.")
            documento = _documento(k, c)
            ajustes = ce.carregar_ajustes_manuais()   # relido: o lote demora
            antes = _efetivo(documento, mapas, ajustes)
            novo = _mesclar(antes, alteracao)
            usados = sorted(c["do_pedido"]) or [documento]
            documentos = sorted(formas(k, {documento, *c["do_pedido"], *c["do_ajuste"]}))
            fechou = "dias" in alteracao and len(novo["dias"]) < 7
            if any(_efetivo(d, mapas, ajustes) != novo for d in documentos):
                # historico primeiro: se ele falhar, nada muda e da para repetir
                _registrar_historico(documento, antes, novo, not any(d in ajustes for d in documentos), usuario)
                for d in documentos:
                    ce.definir_ajuste_manual(d, novo["nivel"], novo["horario_inicio"], novo["horario_fim"],
                                             novo["dias"])
            elif not fechou:
                saida["salvos"].append(k)
                saida["valores"][k] = novo
                continue
        except (ValueError, sqlite3.Error) as e:
            saida["erros"].append({"chave": k, "nome": nome, "erro": str(e)})
            continue
        saida["salvos"].append(k)
        saida["valores"][k] = novo
        avisos, realocados = _refletir(usados, novo, fechou, usuario)
        saida["realocados"] += realocados
        saida["avisos"] += [{"chave": k, "nome": nome, "aviso": a, "repetir": fechou} for a in avisos]
    return saida


def registrar(app, requer_auth, exige_mesma_origem, usuario_atual, caminho_planilha) -> None:
    """Pagina /cadastros/clientes e as duas APIs. caminho_planilha: () -> str."""
    from flask import jsonify, render_template, request, url_for

    niveis = ("total", "operador", "logistica")   # os mesmos do botao direito do Planejamento

    def pagina():
        return render_template("cadastro_clientes.html", urls={
            "lista": url_for("api_cadastro_clientes"), "salvar": url_for("api_cadastro_clientes_salvar")})

    def api_lista():
        return jsonify({"itens": listar(caminho_planilha())})

    def api_salvar():
        alteracoes = (request.get_json(force=True, silent=True) or {}).get("alteracoes")
        if not isinstance(alteracoes, list):
            return jsonify({"erro": "Envie a lista de alterações."}), 400
        return jsonify(salvar(alteracoes, usuario_atual(), caminho_planilha()))

    app.add_url_rule("/cadastros/clientes", "cadastro_clientes", requer_auth(niveis=niveis)(pagina))
    app.add_url_rule("/api/cadastros/clientes", "api_cadastro_clientes", requer_auth(niveis=niveis)(api_lista))
    app.add_url_rule("/api/cadastros/clientes/salvar", "api_cadastro_clientes_salvar",
                     requer_auth(niveis=niveis)(exige_mesma_origem(api_salvar)), methods=["POST"])

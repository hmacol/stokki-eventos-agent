# -*- coding: utf-8 -*-
"""
agente_logistica/apurar.py

Apuracao de 15 minutos: para cada pedido aberto garante a data devida, aplica os eventos,
classifica a situacao e grava; o pedido que saiu da lista fecha com um desfecho, se houver
evidencia do que aconteceu. So le o banco e grava nas tabelas do agente; nao envia nada.

COMO USAR:
    py -3.11 -m agente_logistica.apurar            # execucao normal
    py -3.11 -m agente_logistica.apurar --resumo   # so calcula e mostra, nao grava
"""
import argparse
import logging
import sqlite3
import sys
from datetime import date, datetime, time
from pathlib import Path

RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(RAIZ))

import chaves_sistema  # noqa: E402
from agente_logistica import banco, datas, fatos, sensiveis  # noqa: E402
from agente_logistica.banco import agora_txt  # noqa: E402
from agente_logistica.data_devida import ROTULOS_SEM_DATA, Pedido, calcular  # noqa: E402
from agente_logistica.fatos import _tentativa  # noqa: E402
from agente_logistica.situacao import ATRASADO, EM_RISCO, NO_PRAZO, SEM_DATA, Fatos, Situacao, classificar  # noqa: E402
from nucleo.prontidao_stokki import codigos_base  # noqa: E402
from regras.corte_roteirizacao import obter_corte  # noqa: E402
from roteirizacao.regioes_dia_fixo import regra_dia_fixo_do_servico  # noqa: E402
from vigia.vigiar import _consultar, _d, _dt  # noqa: E402

logger = logging.getLogger("agente_logistica.apurar")

CHAVE = "agente_logistica.apurar"
ENTREGUE, CANCELADO, RETIRADO, SEM_REGISTRO = "ENTREGUE", "CANCELADO", "RETIRADO", "SEM_REGISTRO"


def rodar(conn: sqlite3.Connection, agora: datetime | None = None, gravar: bool = True) -> dict:
    agora = agora or datetime.now()
    corte = obter_corte(conn.execute("PRAGMA database_list").fetchone()[2])
    guardadas = {r["codigo_base"]: r for r in conn.execute("SELECT * FROM agente_datas_devidas")}
    anteriores = {r["codigo_base"]: r for r in conn.execute("SELECT * FROM agente_situacoes")}
    # Retroativo = ja estava aberto quando o acompanhamento comecou, mesmo que so apareca numa rodada depois.
    inicio = _dt(min((r["criado_em"] for r in guardadas.values()), default=None))
    sensiveis_ativos = sensiveis.ativos(conn)
    lista = fatos.coletar(conn, agora)
    evidencias = _evidencias(conn, {f["codigo_base"] for f in lista} | set(anteriores))
    # Reentrega entregue com a Stokki ainda listando o original: nao e pedido aberto, segue pro fechamento.
    lista = [f for f in lista if not _terminada(f["codigo_base"], evidencias[f["codigo_base"]])]
    resumo = {"total": len(lista), "por_situacao": {}, "fechados": 0, "retrato_ok": fatos.retrato_ok(conn, agora),
              "novos": 0, "sem_evidencia": 0, "erros": 0}

    for fato in lista:
        base = fato["codigo_base"]
        try:
            if gravar:   # cada chamada faz o proprio commit: nenhuma transacao pode estar aberta aqui
                entrada = fato["entrada_em"]
                retroativa = inicio is None or bool(entrada and entrada < inicio)
                linha = datas.garantir(conn, fato, corte, agora, retroativa=retroativa)
                vigente = _d(datas.aplicar_eventos(conn, linha, fato, corte, agora)["data_vigente"])
            else:
                vigente = _data_sem_gravar(guardadas.get(base), fato, corte)
            situacao = _classificar(fato, vigente, agora)
            if gravar:
                sensivel = sensiveis.eh_sensivel(sensiveis_ativos, fato["destinatario_doc"], fato["embarcador_doc"])
                _gravar_situacao(conn, fato, situacao, vigente, sensivel, anteriores.get(base), agora)
        except Exception:  # noqa: BLE001 - um pedido com problema nao derruba a rodada
            conn.rollback()
            logger.exception(f"{base}: erro ao apurar, fica como estava")
            resumo["erros"] += 1
            continue
        resumo["novos"] += base not in guardadas
        resumo["por_situacao"][situacao.nivel] = resumo["por_situacao"].get(situacao.nivel, 0) + 1
        if gravar:
            try:
                _sugerir_sensiveis(conn, fato)
            except Exception:  # noqa: BLE001 - a situacao ja foi gravada e vale
                conn.rollback()
                logger.exception(f"{base}: situacao gravada, mas a sugestao de cliente sensivel falhou")
                resumo["erros"] += 1

    _fechar_ausentes(conn, anteriores, {f["codigo_base"] for f in lista}, evidencias, agora, gravar, resumo)
    return resumo


def _data_sem_gravar(linha: sqlite3.Row | None, fato: dict, corte: time) -> date | None:
    """--resumo: a data guardada, ou a que `datas.garantir` gravaria no pedido ainda sem linha."""
    if linha:
        return _d(linha["data_vigente"])
    return calcular(Pedido(
        entrada_em=fato["entrada_em"], endereco=fato["endereco"], dias_cliente=fato["dias_cliente"], corte=corte,
        data_cliente=fato["data_cliente"], primeira_gravada=fato["primeira_gravada"],
        sem_data_motivo=fato["sem_data_motivo"], redespacho=fato["redespacho"])).data


def _classificar(fato: dict, vigente: date | None, agora: datetime) -> Situacao:
    if fato["pausado"]:   # a data guardada continua na linha; so nao e cobrada durante a pausa
        return classificar(Fatos(data_vigente=None, sem_data_rotulo="pausado pelo cliente"), agora)
    return classificar(Fatos(
        data_vigente=vigente, sem_data_rotulo=ROTULOS_SEM_DATA.get(fato["sem_data_motivo"]),
        em_espera=fato["em_espera"], planejado_para=fato["planejado_para"], rota_enviada=fato["rota_enviada"],
        rota_tem_motorista=fato["rota_tem_motorista"], rota_iniciada=fato["rota_iniciada"],
        insucesso_em=fato["insucesso_em"], insucesso_motivo=fato["insucesso_motivo"],
        vigia_vencido=fato["vigia_vencido"], vigia_motivo=fato["vigia_motivo"]), agora)


def _regiao(endereco: str) -> str:
    if not endereco.strip():
        return ""
    regra = regra_dia_fixo_do_servico({"address": endereco})
    return regra["nome"] if regra else "Grande SP"


def _gravar_situacao(conn: sqlite3.Connection, fato: dict, situacao: Situacao, vigente: date | None,
                     sensivel: bool, anterior: sqlite3.Row | None, agora: datetime) -> None:
    base = fato["codigo_base"]
    mudou = anterior is None or (anterior["situacao"], anterior["marco"]) != (situacao.nivel, situacao.marco)
    campos = {
        "codigo_base": base, "codigo_ativo": fato["codigo_ativo"],
        "situacao": situacao.nivel, "marco": situacao.marco, "motivo": situacao.motivo, "falta": situacao.falta,
        "falta_ate": agora_txt(situacao.falta_ate) if situacao.falta_ate else None,
        "data_vigente": vigente.isoformat() if vigente else None,
        "planejado_para": fato["planejado_para"].isoformat() if fato["planejado_para"] else None,
        "sensivel": int(sensivel),
        "embarcador_nome": fato["embarcador_nome"], "embarcador_doc": fato["embarcador_doc"],
        "destinatario_nome": fato["destinatario_nome"], "destinatario_doc": fato["destinatario_doc"],
        "regiao": _regiao(fato["endereco"]), "status_stokki": fato["status_stokki"],
        "vigia_estado": fato["vigia_estado"],
        "insucesso_em": agora_txt(fato["insucesso_em"]) if fato["insucesso_em"] else None,
        "insucesso_motivo": fato["insucesso_motivo"],
        "desde": agora_txt(agora) if mudou else anterior["desde"], "atualizado_em": agora_txt(agora),
    }
    with conn:
        if anterior is None:   # pedido que voltou a abrir (ex.: reentrega): o desfecho antigo nao vale mais
            conn.execute("DELETE FROM agente_desfechos WHERE codigo_base = ?", (base,))
        elif mudou:
            _fechar_historico(conn, anterior, agora)
        conn.execute(f"INSERT OR REPLACE INTO agente_situacoes ({', '.join(campos)}) "
                     f"VALUES ({', '.join(':' + c for c in campos)})", campos)


def _fechar_historico(conn: sqlite3.Connection, linha: sqlite3.Row, agora: datetime) -> None:
    conn.execute(
        "INSERT INTO agente_situacoes_historico (codigo_base, situacao, marco, motivo, desde, ate) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (linha["codigo_base"], linha["situacao"], linha["marco"], linha["motivo"], linha["desde"], agora_txt(agora)))


def _sugerir_sensiveis(conn: sqlite3.Connection, fato: dict) -> None:
    destinatario = (sensiveis.DESTINATARIO, fato["destinatario_doc"], fato["destinatario_nome"])
    embarcador = (sensiveis.EMBARCADOR, fato["embarcador_doc"], fato["embarcador_nome"])
    for vale, (tipo, documento, nome), sinal in (
            (fato["tentativa"] >= 1, destinatario, "SEGUNDA_TENTATIVA"),
            (fato["chamado_cnpj"], embarcador, "CHAMADO"),
            (fato["hora_marcada_cliente"], destinatario, "JANELA")):
        if vale and documento:
            sensiveis.sugerir(conn, tipo, documento, nome, sinal, fato["codigo_base"])


# ── fechamento ───────────────────────────────────────────────────────────

def _fechar_ausentes(conn: sqlite3.Connection, anteriores: dict, abertas: set[str], evidencias: dict,
                     agora: datetime, gravar: bool, resumo: dict) -> None:
    ausentes = {b: linha for b, linha in anteriores.items() if b not in abertas}
    if not ausentes:
        return
    na_stokki = {r["codigo"] for r in _consultar(conn, "SELECT codigo FROM vigia_stokki_abertos")}
    for base, linha in ausentes.items():
        try:
            desfecho, entregue_em = _desfecho(base, evidencias[base], agora)
            # o que deixou de ser acompanhado por nao ser pedido (coleta, lancamento) sai sem depender do retrato
            if not desfecho and (fatos._nao_e_pedido(base) or (resumo["retrato_ok"] and base not in na_stokki)):
                desfecho = SEM_REGISTRO
            if not desfecho:
                resumo["sem_evidencia"] += 1
                continue
            if gravar:
                _gravar_desfecho(conn, linha, desfecho, entregue_em, agora)
            resumo["fechados"] += 1
        except Exception:  # noqa: BLE001
            conn.rollback()
            logger.exception(f"{base}: erro ao fechar, fica como estava")
            resumo["erros"] += 1


def _evidencias(conn: sqlite3.Connection, bases: set[str]) -> dict[str, dict[str, list]]:
    """O que o nucleo sabe de cada base: pedidos, paradas entregues e servicos entregues."""
    achados = {b: {"pedidos": [], "paradas": [], "servicos": []} for b in bases}
    for tipo, sql in (
            ("pedidos", "SELECT codigo, status, criado_em, atualizado_em_provedor FROM nucleo_pedidos"),
            ("paradas", "SELECT codigo, situacao, completed_at FROM nucleo_paradas "
                        "WHERE situacao IN ('ENTREGUE', 'PARCIAL')"),
            # so o servico entregue: o que falhou antes, com o mesmo codigo, tem a hora do insucesso
            ("servicos", "SELECT codigo, concluido_em FROM nucleo_servicos WHERE status = 'ENTREGUE'")):
        for r in _consultar(conn, sql):
            for base in codigos_base(r["codigo"]):
                if base in achados:
                    achados[base][tipo].append(r)
    return achados


def _mais_recente(base: str, evidencia: dict[str, list]) -> sqlite3.Row | None:
    """A linha de nucleo_pedidos da ultima tentativa (maior -R; no empate, a criada por ultimo)."""
    return max(evidencia["pedidos"], key=lambda p: (_tentativa(p["codigo"], base), p["criado_em"]), default=None)


def _terminada(base: str, evidencia: dict[str, list]) -> bool:
    """A ultima tentativa foi entregue e nenhum codigo da base segue vivo no nucleo?"""
    ultima = _mais_recente(base, evidencia)
    if not ultima or any(p["status"] in ("ABERTO", "EM_ROTA") for p in evidencia["pedidos"]):
        return False
    numero = _tentativa(ultima["codigo"], base)
    return ultima["status"] == "ENTREGUE" or any(
        p["situacao"] == "ENTREGUE" and _tentativa(p["codigo"], base) == numero for p in evidencia["paradas"])


def _desfecho(base: str, evidencia: dict[str, list], agora: datetime) -> tuple[str | None, datetime | None]:
    """(desfecho, entregue_em) pelo nucleo; (None, None) sem evidencia. A entrega vale de qualquer
    tentativa; cancelamento e retirada, so da mais recente."""
    if evidencia["paradas"] or any(p["status"] == "ENTREGUE" for p in evidencia["pedidos"]):
        # a hora da parada e a do aparelho; as outras so valem na falta dela
        for horas in ([p["completed_at"] for p in evidencia["paradas"]],
                      [s["concluido_em"] for s in evidencia["servicos"]],
                      [p["atualizado_em_provedor"] for p in evidencia["pedidos"] if p["status"] == "ENTREGUE"]):
            validas = [h for h in map(_dt, horas) if h]
            if validas:
                return ENTREGUE, max(validas)
        return ENTREGUE, agora
    ultima = _mais_recente(base, evidencia)
    return {"CANCELADO": CANCELADO, "RETIRADA": RETIRADO}.get(ultima["status"] if ultima else None), None


def _gravar_desfecho(conn: sqlite3.Connection, linha: sqlite3.Row, desfecho: str, entregue_em: datetime | None,
                     agora: datetime) -> None:
    base = linha["codigo_base"]
    devida = conn.execute("SELECT data_original, data_vigente, retroativa FROM agente_datas_devidas "
                          "WHERE codigo_base = ?", (base,)).fetchone()

    def na_data(data: str | None) -> int | None:
        return int(entregue_em.date() <= _d(data)) if entregue_em and data else None

    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO agente_desfechos (codigo_base, desfecho, data_original, data_vigente, "
            "entregue_em, na_data_original, na_data_vigente, retroativa, fechado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (base, desfecho, devida["data_original"], devida["data_vigente"],
             agora_txt(entregue_em) if entregue_em else None, na_data(devida["data_original"]),
             na_data(devida["data_vigente"]), devida["retroativa"], agora_txt(agora)))
        _fechar_historico(conn, linha, agora)
        conn.execute("DELETE FROM agente_situacoes WHERE codigo_base = ?", (base,))


# ── linha de comando ─────────────────────────────────────────────────────

def _carregar_config() -> dict | None:
    import yaml
    caminho = RAIZ / "config.yaml"
    if not caminho.exists():
        return None
    with open(caminho, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Apura a data devida e a situacao de cada pedido aberto.")
    parser.add_argument("--resumo", action="store_true", help="So calcula e mostra, nao grava.")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    if not chaves_sistema.ligado(_carregar_config(), CHAVE):
        logger.info(f"Apuracao desligada pela chave {CHAVE}.")
        return
    conn = banco.conectar()
    try:
        resumo = rodar(conn, gravar=not args.resumo)
    finally:
        conn.close()
    logger.info(f"Apuracao: {resumo['total']} pedido(s) aberto(s), {resumo['novos']} novo(s), "
                f"{resumo['fechados']} fechado(s), {resumo['sem_evidencia']} sem evidencia para fechar, "
                f"{resumo['erros']} erro(s). Retrato da Stokki {'em dia' if resumo['retrato_ok'] else 'velho'}.")
    for nivel in (ATRASADO, EM_RISCO, NO_PRAZO, SEM_DATA):
        logger.info(f"  {nivel}: {resumo['por_situacao'].get(nivel, 0)}")
    if resumo["erros"]:
        logger.error(f"{resumo['erros']} pedido(s) com erro nesta rodada (detalhes acima).")
        # >= e nao ==: erro de fechamento conta em `erros`, mas o pedido fechado nao esta no total
        if resumo["total"] and resumo["erros"] >= resumo["total"]:
            sys.exit(1)   # a unit falha e o alerta dispara


if __name__ == "__main__":
    main()

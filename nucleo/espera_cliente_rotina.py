# -*- coding: utf-8 -*-
"""
nucleo/espera_cliente_rotina.py

Rotina de 1 minuto da espera no cliente (Hugo, 18/12/2026). So orquestra: os dados estao em
espera_cliente.py e os envios em espera_cliente_avisos.py. A cada rodada:
  1. reenvia o primeiro aviso das esperas ABERTAS sem canal ha mais de 5 min (rede de
     seguranca do envio em segundo plano; 5 e nao 1 porque a segunda tentativa, com a primeira
     ainda enviando, cairia em e-mail e escalada falsos);
  2. uma acao por espera, na ordem de espera_cliente.pendencias: encerrar, reabrir, escalar
     (21 min; com o assistente ligado o motorista pode ser mandado seguir a rota), cobrar 2 (14)
     e cobrar 1 (7);
  3. pergunta aos 30 min de chegada (ate 60), uma vez por local, ao motorista que esta no fluxo;
  4. resolve, sem avisar ninguem, o chamado da pergunta sem resposta cujo local saiu de aberto.
Cada espera tem o seu try/except: erro numa nao para as outras. O main espera (ate 2 min) os
envios em segundo plano antes de sair.

Timer a cada minuto (infra/stokki-espera-cliente.*):
    venv/bin/python nucleo/espera_cliente_rotina.py
    venv/bin/python nucleo/espera_cliente_rotina.py --modo-teste   # so lista o que venceu
"""
import argparse
import logging
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
for _p in (_RAIZ, _RAIZ / "portal_cliente"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chamados as ch  # noqa: E402  (portal_cliente/chamados.py)
import chaves_sistema  # noqa: E402
from nucleo import banco, espera_cliente as ec, espera_cliente_avisos as av  # noqa: E402

logger = logging.getLogger("espera_cliente_rotina")

MIN_REENVIO = 5   # minutos sem canal ate a rotina reenviar o primeiro aviso
ESPERA_FUNDO_SEG = 120   # tempo total que o main espera os envios em segundo plano (threads daemon) terminarem
TEXTO_PERGUNTA_VENCIDA = "Pergunta dos 30 minutos sem resposta: a parada já não estava em aberto."


def _sem_canal(conn, agora: datetime) -> dict[int | None, list[int]]:
    """Esperas ABERTAS sem canal ha mais de MIN_REENVIO min, agrupadas por chamado."""
    limite = (agora - timedelta(minutes=MIN_REENVIO)).strftime("%Y-%m-%d %H:%M:%S")
    grupos: dict[int | None, list[int]] = {}
    for r in conn.execute("SELECT id, chamado_id FROM esperas_cliente WHERE estado = 'ABERTA' "
                          "AND (canal IS NULL OR canal = '') AND criado_em <= ? ORDER BY id", (limite,)).fetchall():
        grupos.setdefault(r["chamado_id"], []).append(r["id"])
    return grupos


def _local_teve_espera(conn, do_local: list[dict]) -> bool:
    """Alguma parada do local (baixada ou nao) tem ou ja teve espera, em qualquer estado, mesmo encerrada."""
    ids = [p["id"] for p in do_local]
    return bool(ids) and conn.execute(
        f"SELECT 1 FROM esperas_cliente_paradas WHERE parada_id IN ({','.join('?' * len(ids))}) LIMIT 1",
        ids).fetchone() is not None


def _candidatas_30(conn, config: dict, agora: datetime) -> list[tuple[dict, dict, dict, list[int]]]:
    """(parada, rota, motorista, irmas) por local (espera_cliente.chave_local: mesma rota,
    destinatario e endereco). Pergunta na parada de chegada mais antiga do local, com
    30 <= minutos no local < 60, e so se nenhuma parada do local tem pergunta ou espera
    (em qualquer estado, mesmo encerrada). irmas = ids de todas as paradas em aberto do local."""
    saida, vistas = [], set()
    for r in conn.execute(
            "SELECT p.id FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id "
            "WHERE r.data_rota = ? AND r.status != 'CANCELADA' AND r.agent_id IS NOT NULL "
            "AND p.arrived_at IS NOT NULL AND p.arrived_at != '' "
            "AND (p.completed_at IS NULL OR p.completed_at = '') "
            "ORDER BY p.id", (agora.date().isoformat(),)).fetchall():
        if r["id"] in vistas:
            continue
        try:
            parada = dict(conn.execute("SELECT * FROM nucleo_paradas WHERE id = ?", (r["id"],)).fetchone())
            if not ec.parada_em_aberto(parada):
                continue
            chave = ec.chave_local(conn, parada)
            do_local = [dict(p) for p in conn.execute("SELECT * FROM nucleo_paradas WHERE rota_id = ? ORDER BY id",
                                                      (parada["rota_id"],))
                        if p["id"] == parada["id"] or (chave and ec.chave_local(conn, p) == chave)]
            local = [p for p in do_local if ec.parada_em_aberto(p)]
            vistas.update(p["id"] for p in local)
            chegadas = [(ec._ler(p["arrived_at"]), p["id"], p) for p in local if ec._ler(p["arrived_at"])]
            if not chegadas:
                continue
            chegada, _, alvo = min(chegadas, key=lambda c: (c[0], c[1]))
            if not ec.MIN_PERGUNTA * 60 <= (agora - chegada).total_seconds() < ec.MAX_PERGUNTA * 60:
                continue
            if any(ec.pergunta_feita(conn, p["id"]) for p in local) or _local_teve_espera(conn, do_local):
                continue
            rota = dict(conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (alvo["rota_id"],)).fetchone())
            if not ec.fluxo_ligado(config, rota["agent_id"]):
                continue
            mot = conn.execute("SELECT cpf, nome, agent_id FROM motoristas WHERE agent_id = ? AND ativo = 1 "
                               "ORDER BY cpf LIMIT 1", (rota["agent_id"],)).fetchone()
            if mot:
                saida.append((alvo, rota, dict(mot), [p["id"] for p in local]))
        except Exception:  # noqa: BLE001
            logger.exception("pergunta 30 min: falha ao avaliar a parada %s", r["id"])
    return saida


def _perguntas_vencidas(conn, agora: datetime) -> list[int]:
    """Chamados abertos pela pergunta dos 30 min que ninguem respondeu (ainda com o assistente,
    sem fala do motorista) e cujo local nao tem mais parada em aberto ou cuja rota nao e de hoje."""
    hoje = agora.date().isoformat()
    saida = []
    for r in conn.execute(
            "SELECT DISTINCT q.chamado_id FROM esperas_cliente_perguntas q JOIN portal_chamados c ON c.id = q.chamado_id "
            "WHERE q.resposta IS NULL AND c.status = ? AND NOT EXISTS (SELECT 1 FROM portal_chamados_mensagens m "
            "WHERE m.chamado_id = c.id AND m.origem = ?) ORDER BY q.chamado_id",
            (ch.STATUS_COM_ASSISTENTE, ch.ORIGEM_CLIENTE)).fetchall():
        paradas = conn.execute(
            "SELECT p.situacao, r.data_rota FROM esperas_cliente_perguntas q JOIN nucleo_paradas p ON p.id = q.parada_id "
            "JOIN nucleo_rotas r ON r.id = p.rota_id WHERE q.chamado_id = ?", (r["chamado_id"],)).fetchall()
        vencida = (not paradas or any(p["data_rota"] != hoje for p in paradas)
                   or not any(ec.parada_em_aberto(p) for p in paradas))
        if vencida and av.chamado_da_pergunta(conn, {"id": r["chamado_id"]}):
            saida.append(r["chamado_id"])
    return saida


def _ainda_devida(conn, e: dict, acao: str) -> dict | None:
    """Relê a espera antes de cobrar/escalar: devolve a versão fresca ou None se nao vale mais."""
    f = ec.detalhe(conn, e["id"])
    if not f or f["estado"] != "ABERTA" or f["escalada_em"]:
        return None
    if acao != "ESCALAR" and (f["cobrancas"] != e["cobrancas"] or f["canal"] != "GRUPO"):
        return None
    return f


def rodar(config: dict, *, agora: datetime | None = None, modo_teste: bool = False, envios=None, conn=None) -> dict:
    """Devolve as contagens por acao ({"desligado": True} com a chave desligada, sem abrir o banco).
    modo_teste nao chama nada de espera_cliente_avisos nem grava: so lista o que venceu."""
    if not chaves_sistema.ligado(config, ec.CHAVE):
        return {"desligado": True}
    agora = agora or datetime.now()
    proprio = conn is None
    if proprio:
        conn = banco.conectar()
    try:
        return _rodar(conn, config, agora, modo_teste, envios)
    finally:
        if proprio:
            conn.close()


def _rodar(conn, config: dict, agora: datetime, modo_teste: bool, envios) -> dict:
    n = {"reenviadas": 0, "cobranca_1": 0, "cobranca_2": 0, "escaladas": 0, "reabertas": 0,
         "encerradas": 0, "perguntas": 0, "perguntas_encerradas": 0, "erros": 0}
    ec.garantir_tabelas(conn)
    prefixo = "[modo teste] " if modo_teste else ""
    tratadas = set()   # ids do aviso atrasado: nesta rodada nao recebem cobranca nem escalada

    for chamado_id, ids in _sem_canal(conn, agora).items():
        try:
            print(f"{prefixo}primeiro aviso das esperas {ids} (sem canal ha mais de {MIN_REENVIO} min)")
            if not modo_teste:
                av.iniciar_envios(conn, ids, config, envios=envios)
                for i in ids:   # a contagem de 7/14/21 min recomeca no aviso que saiu atrasado
                    ec.reiniciar_ciclo(conn, i, agora)
            tratadas.update(ids)
            n["reenviadas"] += len(ids)
        except Exception:  # noqa: BLE001
            n["erros"] += 1
            logger.exception("espera(s) %s: falha ao reenviar o primeiro aviso", ids)

    campos = {"COBRAR_1": "cobranca_1", "COBRAR_2": "cobranca_2", "ESCALAR": "escaladas",
              "REABRIR": "reabertas", "ENCERRAR": "encerradas"}
    for acao, e in ec.pendencias(conn, agora):
        if e["id"] in tratadas:
            continue
        try:
            if acao in ("COBRAR_1", "COBRAR_2", "ESCALAR") and not modo_teste:
                e = _ainda_devida(conn, e, acao)   # a lista foi tirada antes; pode ter sido decidida no meio
                if not e:
                    continue
            print(f"{prefixo}espera {e['id']}: {acao}")
            if not modo_teste:
                if acao == "ENCERRAR":
                    fresca = ec.encerrar(conn, e["id"], e["motivo_encerramento"], agora)
                    if fresca and fresca.get("encerrou"):   # o link ou o painel pode ter encerrado no meio
                        av.comunicar_encerramento(conn, fresca, config, envios=envios)
                elif acao == "REABRIR":
                    fresca = ec.reabrir(conn, e["id"], agora)
                    av.comunicar_reabertura(conn, fresca, config, envios=envios)
                elif acao == "ESCALAR":
                    av.escalar(conn, e, config, agora=agora, envios=envios)
                else:
                    av.cobrar(conn, e, int(acao[-1]), config, agora=agora, envios=envios)
            n[campos[acao]] += 1
        except Exception:  # noqa: BLE001
            n["erros"] += 1
            logger.exception("espera %s: falha em %s", e["id"], acao)

    for parada, rota, motorista, irmas in _candidatas_30(conn, config, agora):
        try:
            print(f"{prefixo}parada {parada['id']}: pergunta dos {ec.MIN_PERGUNTA} min ao motorista {motorista['cpf']}"
                  f" (paradas do local: {irmas})")
            if not modo_teste:
                av.perguntar_30(conn, parada, rota, motorista, config, agora=agora, envios=envios, irmas=irmas)
            n["perguntas"] += 1
        except Exception:  # noqa: BLE001
            n["erros"] += 1
            logger.exception("parada %s: falha na pergunta dos 30 min", parada["id"])

    try:
        vencidas = _perguntas_vencidas(conn, agora)
    except Exception:  # noqa: BLE001
        vencidas = []
        n["erros"] += 1
        logger.exception("pergunta 30 min: falha ao listar os chamados sem resposta")
    for chamado_id in vencidas:   # sem resposta e o local saiu de aberto: resolve calado, sem avisar ninguem
        try:
            print(f"{prefixo}chamado {chamado_id}: pergunta dos {ec.MIN_PERGUNTA} min sem resposta, resolve")
            if not modo_teste:
                ch.resolver(conn, ch.buscar_chamado(conn, chamado_id), "assistente", TEXTO_PERGUNTA_VENCIDA)
            n["perguntas_encerradas"] += 1
        except Exception:  # noqa: BLE001
            n["erros"] += 1
            logger.exception("chamado %s: falha ao resolver a pergunta dos 30 min sem resposta", chamado_id)
    return n


def _esperar_segundo_plano(antes: set, limite: float = ESPERA_FUNDO_SEG) -> None:
    """Junta as threads que nasceram durante a rodada (ch.em_segundo_plano: e-mail da logistica,
    WhatsApp do atendimento). Sao daemon: sem isto o processo sai e o envio morre no meio."""
    fim = time.monotonic() + limite
    novas = [t for t in threading.enumerate() if t not in antes and t is not threading.current_thread()]
    for t in novas:
        t.join(max(0.0, fim - time.monotonic()))
    vivas = [t.name for t in novas if t.is_alive()]
    if vivas:
        logger.warning("envios em segundo plano ainda rodando depois de %s s: %s", limite, vivas)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Rotina de 1 minuto da espera no cliente.")
    parser.add_argument("--modo-teste", action="store_true", help="so lista o que venceu: nao envia nem grava")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    antes = set(threading.enumerate())
    resultado = rodar(ch.carregar_config(), modo_teste=args.modo_teste)
    _esperar_segundo_plano(antes)
    if resultado.get("desligado"):
        print("Espera no cliente desligada (espera_cliente.ativo): nada a fazer.")
    else:
        print("Contagens: " + ", ".join(f"{k}={v}" for k, v in resultado.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

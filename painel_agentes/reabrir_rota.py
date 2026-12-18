# -*- coding: utf-8 -*-
"""
reabrir_rota.py

"Reabrir rota" da tela /acompanhamento (pedido do Hugo, 18/12): o motorista deu a
baixa errada e a rota ja fechou (CONCLUIDA). Tudo NO NUCLEO, a Vuupt nao e tocada:

  1. a rota volta pra EM_ROTA (evento ROTA_REABERTA, com quem e por que);
  2. nasce uma parada nova, limpa (PENDENTE), com o MESMO codigo e SEM service_id,
     no fim da rota: o motorista ve no app e refaz a baixa. Sem service_id a ponte
     da Vuupt nao repete a baixa la e o sync nao mexe na parada;
  3. a parada antiga fica intacta (historico) e ganha o evento FINALIZACAO_CANCELADA
     (o mesmo do cancelar_finalizacao: e ele que esconde o botao nela).

Quando a parada nova for baixada, operacao.registrar_evento_parada fecha a rota de
novo sozinho (zero pendentes). O sync da Vuupt segura a rota em EM_ROTA enquanto
houver parada sem servico pendente (nucleo/sincronizar_vuupt.py).

So vale pra rota que o motorista opera pelo nosso app (provedor APP ou ponte da
Vuupt) e concluida ha menos de PRAZO_HORAS. Rota feita no app da Vuupt: lancar um
pedido novo la e finalizar. O que ja saiu pela baixa errada (e-mail ao cliente,
expedicao na Stokki) nao e desfeito. Rota em andamento continua no
cancelar_finalizacao.py.
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from nucleo import banco, operacao  # noqa: E402
from nucleo.rotas import registrar_evento  # noqa: E402

from cancelar_finalizacao import EVENTO, MOTIVO_MINIMO, Recusado, _COPIA, _FINALIZADAS, _contar, canceladas  # noqa: E402

EVENTO_ROTA = "ROTA_REABERTA"
PRAZO_HORAS = 24


def dentro_do_prazo(rota, agora: datetime | None = None) -> bool:
    """Sem concluida_em (rota antiga) nao ha como medir: nao reabre."""
    try:
        concluida = datetime.fromisoformat(str(rota["concluida_em"]).replace("T", " ")[:19])
    except (TypeError, ValueError):
        return False
    return (agora or datetime.now()) - concluida <= timedelta(hours=PRAZO_HORAS)


def pode_reabrir(rota, agora: datetime | None = None) -> bool:
    """Botao da tela: rota concluida, do nosso app, dentro do prazo."""
    return rota["status"] == banco.ROTA_CONCLUIDA and operacao.rota_editavel(rota) and dentro_do_prazo(rota, agora)


def reabrir_para_refazer(conn, parada_id: int, usuario: str, motivo: str, agora: datetime | None = None) -> dict:
    """Levanta Recusado com a mensagem pra tela."""
    motivo = (motivo or "").strip()
    if len(motivo) < MOTIVO_MINIMO:
        raise Recusado("Escreva o motivo da reabertura da rota.")
    p = conn.execute("SELECT * FROM nucleo_paradas WHERE id = ?", (parada_id,)).fetchone()
    if p is None:
        raise Recusado("Parada não encontrada.")
    rota = conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (p["rota_id"],)).fetchone()
    if rota["status"] != banco.ROTA_CONCLUIDA:
        raise Recusado("Só dá pra reabrir uma rota concluída.")
    if not operacao.rota_editavel(rota):
        raise Recusado("Essa rota foi feita no app da Vuupt: lance um pedido novo por lá e finalize.")
    if not dentro_do_prazo(rota, agora):
        raise Recusado(f"A rota foi concluída há mais de {PRAZO_HORAS}h: lance um pedido novo e finalize.")
    if p["situacao"] not in _FINALIZADAS:
        raise Recusado("Essa parada não tem baixa para refazer.")
    if parada_id in canceladas(conn, rota["id"]):
        raise Recusado("A finalização dessa parada já foi cancelada: a nova baixa é na parada nova.")

    ordem = conn.execute("SELECT COALESCE(MAX(ordem), 0) + 1 AS prox FROM nucleo_paradas WHERE rota_id = ?",
                         (rota["id"],)).fetchone()["prox"]
    colunas = list(_COPIA) + ["ordem", "codigo", "situacao", "dados_json"]
    valores = [p[c] for c in _COPIA] + [ordem, p["codigo"], banco.PARADA_PENDENTE,
                                        json.dumps({"refaz_parada_id": p["id"]})]
    nova_id = conn.execute(
        f"INSERT INTO nucleo_paradas ({', '.join(colunas)}) VALUES ({', '.join('?' * len(colunas))})", valores).lastrowid
    conn.execute("UPDATE nucleo_rotas SET status = ?, atualizado_em = ? WHERE id = ?",
                 (banco.ROTA_EM_ROTA, banco.agora(), rota["id"]))
    dados = {"usuario": usuario, "motivo": motivo, "codigo": p["codigo"], "resultado_anterior": p["situacao"],
             "concluida_em": p["completed_at"], "motivo_anterior": p["motivo_texto"], "nova_parada_id": nova_id}
    registrar_evento(conn, EVENTO_ROTA, banco.ORIGEM_PAINEL, rota_id=rota["id"], parada_id=p["id"],
                     agent_id=rota["agent_id"], dados={**dados, "rota_concluida_em": rota["concluida_em"]})
    registrar_evento(conn, EVENTO, banco.ORIGEM_PAINEL, rota_id=rota["id"], parada_id=p["id"],
                     agent_id=rota["agent_id"], dados={**dados, "novo_codigo": p["codigo"], "sem_vuupt": True})
    _contar(conn, rota["id"])
    conn.commit()
    return {"ok": True, "novo_codigo": p["codigo"], "nova_parada_id": nova_id, "reaberta": True}

# -*- coding: utf-8 -*-
"""
roteirizacao/fechar_pedido.py

O NUCLEO fecha o pedido; a Vuupt e consequencia (Hugo, 04/12/2026).

Caso PS-45879 (03/12): o pedido virou "CLIENTE RETIRA" na Stokki depois de ja ter servico na Vuupt.
O pipeline cancelou so o servico la: o nucleo nao soube (so descobriu pelo espelho) e a parada ficou
no rascunho da rota 4, que a Vuupt recusou inteira no envio ("Servico nao pode ser atribuido no
status atual").

Ordem que vale pra quem fecha pedido COM servico na Vuupt (pipeline, reconciliar_pedidos_retirada):
  1. fechar_pelo_nucleo(): status no nucleo (RETIRADA ou CANCELADO, com evento e motivo) e parada
     fora de todo rascunho ainda nao enviado;
  2. so entao quem chamou cancela o servico na Vuupt.
Pedido SEM servico na Vuupt fecha por nucleo.pedidos.cancelar_sem_servico (pipeline._fechar_sem_servico).
"""
import logging

from nucleo import pedidos

logger = logging.getLogger(__name__)


def fechar_pelo_nucleo(codigo: str, service_id: int, status: str, motivo: str, origem: str) -> dict:
    """Fecha no nucleo o pedido ABERTO que aponta pra `service_id` e tira a parada dos rascunhos nao
    enviados. Devolve {"fechou", "ja_estava", "status_nucleo", "rascunhos"}:
      - fechou: a linha saiu de ABERTO agora;
      - ja_estava: a linha ja estava em `status` (rodada repetida: so falta a Vuupt);
      - status_nucleo: como a linha ficou (None = pedido fora do nucleo);
      - rascunhos: ids dos rascunhos de onde a parada saiu.
    A parada sai do rascunho mesmo quando o nucleo nao mudou (linha fora do nucleo, apontando pra outro
    servico): o servico vai ser cancelado e nao pode ficar num rascunho. Erro de banco sobe: quem chama
    NAO cancela na Vuupt sem o nucleo ter decidido."""
    fechou = pedidos.fechar_com_servico(codigo, service_id, status, motivo, origem)
    linha = pedidos.buscar_pedido(codigo)
    status_nucleo = linha["status"] if linha else None
    from roteirizacao.conferir_pool import tirar_dos_rascunhos
    rascunhos = tirar_dos_rascunhos(int(service_id))
    if not fechou and status_nucleo != status:
        logger.warning(f"{codigo}: {motivo}, mas o nucleo nao fechou o pedido (linha "
                       f"{status_nucleo or 'inexistente'}, servico {service_id}); rascunhos mexidos: {rascunhos}")
    return {"fechou": fechou, "ja_estava": (not fechou and status_nucleo == status),
            "status_nucleo": status_nucleo, "rascunhos": rascunhos}


# ── Pedido em rota ENVIADA que virou retirada: o sistema tira sozinho (Hugo, 04/12, decisao 2) ──────

def _modulos():
    """(rascunhos_rota, edicao_rota). O painel_agentes entra no FIM do sys.path, como no conferir_pool
    (nao sombreia nada); o rascunhos_rota poe a roteirizacao/ no caminho ao ser importado."""
    import sys
    from pathlib import Path
    painel = str(Path(__file__).resolve().parent.parent / "painel_agentes")
    if painel not in sys.path:
        sys.path.append(painel)
    import rascunhos_rota
    import edicao_rota
    return rascunhos_rota, edicao_rota


def _rota_do_servico(rascunhos_rota, service_id: int, route_id_do_servico) -> dict:
    """Onde o pedido esta: o rascunho ENVIADO que tem a parada (rota feita pelo Planejamento) ou, sem
    rascunho (incremento, rota feita a mao), a rota viva do espelho do nucleo / o route_id do servico."""
    import sqlite3
    from datetime import date
    from nucleo import banco
    achado = {"rascunho_id": None, "route_id": route_id_do_servico, "nome": None, "motorista": None}
    conn = sqlite3.connect(rascunhos_rota.DB_PATH, timeout=30)
    try:
        r = conn.execute(
            "SELECT r.id, r.vuupt_route_id, r.nome, r.motorista_nome FROM rascunhos_parada p "
            "JOIN rascunhos_rota r ON r.id = p.rascunho_id WHERE p.service_id = ? AND r.status = ? "
            "ORDER BY r.id DESC LIMIT 1", (service_id, rascunhos_rota.STATUS_ENVIADO)).fetchone()
        if r:
            return {"rascunho_id": r[0], "route_id": r[1], "nome": r[2], "motorista": r[3]}
        try:
            n = conn.execute(
                "SELECT r.vuupt_route_id, r.nome, r.motorista_nome FROM nucleo_paradas p "
                "JOIN nucleo_rotas r ON r.id = p.rota_id WHERE p.service_id = ? AND r.status != ? "
                "AND p.situacao != ? AND r.data_rota >= ? AND r.vuupt_route_id IS NOT NULL "
                "ORDER BY r.id DESC LIMIT 1",
                (service_id, banco.ROTA_CANCELADA, banco.PARADA_CANCELADA, date.today().isoformat())).fetchone()
        except sqlite3.OperationalError:
            n = None   # banco sem o espelho de rotas: fica o route_id do servico
        if n:
            achado.update(route_id=n[0], nome=n[1], motorista=n[2])
    finally:
        conn.close()
    return achado


def retirar_de_rota_enviada(token: str, codigo: str, servico: dict, motivo: str, origem: str, vuupt) -> dict:
    """Pedido que virou retirada mas esta em rota ja enviada e ainda NAO iniciada: o nucleo fecha como
    RETIRADA, o pedido sai da rota (se era o unico, a rota e cancelada), a parada sai dos rascunhos e o
    servico e cancelado na Vuupt. Rota iniciada nao e mexida (a carga pode estar no carro): devolve o
    motivo e a equipe tira a mao.
    Devolve {"ok", "erro", "rota", "motorista", "rota_cancelada", "aviso"}; quem chama avisa a logistica."""
    from nucleo import banco
    rascunhos_rota, edicao_rota = _modulos()
    sid = int(servico["id"])
    alvo = _rota_do_servico(rascunhos_rota, sid, servico.get("route_id"))
    saida = {"ok": False, "erro": "", "rota": alvo["nome"], "motorista": alvo["motorista"],
             "rota_cancelada": False, "aviso": ""}
    if not alvo["route_id"]:
        saida["erro"] = "não achei a rota do pedido no nosso banco"
        return saida
    try:
        rota = edicao_rota.ler_rota(token, alvo["route_id"])
    except edicao_rota.ErroEdicao as e:
        saida["erro"] = str(e)
        return saida
    saida["rota"] = saida["rota"] or rota.get("name") or f"#{alvo['route_id']}"
    if edicao_rota.rota_iniciada(rota):
        saida["erro"] = "a rota já foi iniciada (a carga pode estar no carro)"
        return saida

    # 1. o nucleo decide (em rota enviada o pedido esta EM_ROTA; o espelho pode ter deixado ABERTO)
    pedidos.fechar_com_servico(codigo, sid, banco.PEDIDO_RETIRADA, motivo, origem,
                               de=(banco.PEDIDO_ABERTO, banco.PEDIDO_EM_ROTA))
    # 2. sai da rota (mesmos caminhos do botao Cancelar pedido do Planejamento)
    if alvo["rascunho_id"]:
        r = rascunhos_rota.preparar_cancelamento_de_parada(alvo["rascunho_id"], sid, token)
    else:
        r = edicao_rota.tirar_pedido(token, alvo["route_id"], sid)
        if not r.get("ok") and r.get("fora_da_rota"):
            r = {"ok": True}   # ja tinha saido por outra tela
    if not r.get("ok"):
        saida["erro"] = r.get("erro") or "a Vuupt não liberou a parada"
        return saida
    saida["rota_cancelada"] = bool(r.get("rota_cancelada")) or not [s for s in rota["servicos"] if s["id"] != sid]
    # 3. e de qualquer rascunho ainda nao enviado
    from roteirizacao.conferir_pool import tirar_dos_rascunhos
    tirar_dos_rascunhos(sid)
    # 4. por ultimo a Vuupt (se falhar, a proxima rodada cancela: o pedido ja esta fora da rota)
    try:
        vuupt.cancelar_servico_oficial(sid)
    except Exception as e:  # noqa: BLE001
        saida["aviso"] = f"serviço {sid} saiu da rota mas não foi cancelado na Vuupt ({e}); a próxima rodada tenta"
        logger.warning(f"{codigo}: {saida['aviso']}")
    saida["ok"] = True
    logger.info(f"{codigo}: retirada tirada da rota {saida['rota']} ({saida['motorista'] or 'sem motorista'}); "
                f"rota_cancelada={saida['rota_cancelada']}")
    return saida


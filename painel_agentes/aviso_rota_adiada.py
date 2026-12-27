# -*- coding: utf-8 -*-
"""
Aviso de rota adiada ("Mudar data" do Planejamento): depois que a rota enviada
foi adiada, avisa

  - a equipe, no mesmo grupo "Rotas canceladas" do /atendimento: rota, motorista,
    datas, motivo, desfecho do reenvio, pedidos que sairam e embarcadores;
  - so se a pessoa marcou a caixa, cada embarcador, numa conversa nova do chat do
    portal (status RESPONDIDO: nao pede retorno da equipe).

O aviso ao embarcador passa pela tela Notificacoes (tipo "rota_adiada", que nasce
em PILOTO: sem linha na tela e sem forcar_destino, ainda assim e piloto, a previa
vai no grupo). Reaproveita os blocos de aviso_rota_cancelada. Nunca levanta excecao.

    py -3.11 -m unittest test_aviso_rota_adiada   (de dentro de painel_agentes/)
"""
import logging

import aviso_rota_cancelada as arc
import chamados as ch
import controle_notificacoes as cn

logger = logging.getLogger("painel.aviso_rota_adiada")

TIPO_NOTIFICACAO = "rota_adiada"
NOME_GRUPO = arc.NOME_GRUPO
_data_br = arc._data_br


def texto_embarcador(de: str, para: str, motivo: str, codigos: list[str], nfs: dict | None = None) -> str:
    return (f"A rota de entrega de {_data_br(de)} foi adiada para {_data_br(para)}: {motivo}.\n"
            f"{'Pedidos afetados' if len(codigos) > 1 else 'Pedido afetado'}: {', '.join(arc._com_nf(codigos, nfs))}.")


def texto_grupo(rascunho: dict, de: str, para: str, motivo: str, por: str, desfecho: str,
                sairam: dict | None, embarcadores: list[dict]) -> str:
    n = sum(len(e["codigos"]) for e in embarcadores)
    linhas = [f"Rota adiada · {rascunho.get('nome')} · {rascunho.get('motorista_nome') or 'sem motorista'} · "
              f"de {_data_br(de)} para {_data_br(para)}",
              f"Motivo: {motivo}",
              f"Adiada por {por}",
              f"Reenvio: {desfecho}"]
    if sairam:
        linhas.append("Saíram da rota e voltaram ao pool: " + "; ".join(f"{c} ({m})" for c, m in sairam.items()))
    linhas.append(f"{n} pedido(s) · {len(embarcadores)} embarcador(es):")
    for e in embarcadores:
        linhas.append(f"{e['nome']} ({len(e['codigos'])}): {', '.join(arc._com_nf(e['codigos'], e.get('nfs')))} · {e['aviso']}")
    for e in embarcadores:
        if e.get("previa"):
            linhas.append(f"\nPrévia para {e['nome']}:\n{e['previa']}")
    return "\n".join(linhas)


def _avisar_embarcador(conn_ch, de: str, para: str, motivo: str, emb: dict, config: dict, db_path) -> str:
    """Abre a conversa no chat do portal; devolve o texto de situacao pro grupo.
    No piloto guarda o texto em emb["previa"] em vez de abrir conversa."""
    cliente = arc._embarcador_do_sender(conn_ch, emb["sender_id"])
    if not cliente:
        return "NÃO avisado (sem cadastro em interno)"
    forcar = ch.cfg_chamados(config).get("forcar_destino") or ""
    decisao = cn.decidir(TIPO_NOTIFICACAO, cliente["cnpj"], fallback_acao="PILOTO",
                         fallback_piloto=forcar or "piloto", db_path=db_path)
    texto = texto_embarcador(de, para, motivo, emb["codigos"], emb.get("nfs"))
    if decisao.acao == "NAO":
        return f"NÃO avisado ({decisao.motivo})"
    if decisao.acao == "PILOTO":
        emb["previa"] = texto
        return "piloto: não enviado, prévia abaixo"
    chamado = ch.criar_chamado(conn_ch, cliente, ch.ORIGEM_SISTEMA, ch.STATUS_RESPONDIDO,
                               assunto="Rota adiada", area="entrega", pedido_ref=emb["codigos"][0])
    ch.mensagem_sistema(conn_ch, chamado, texto)
    return f"avisado no chat #{chamado['id']}"


def avisar(rascunho: dict, de: str, para: str, motivo: str, por: str, config: dict, *,
           avisar_embarcadores: bool, desfecho: str, sairam: dict | None = None, db_path=None) -> dict:
    """Chamar so depois da mudanca de data ter dado certo. `rascunho` e o retrato de
    ANTES da mudanca. Devolve {"grupo": bool, "embarcadores": [{nome, codigos, aviso}]}."""
    paradas = [dict(p) for p in rascunho.get("paradas") or []]
    try:   # parada sem NF guardada: vale a de nucleo/nf_pedido (uma busca em lote)
        from nucleo import nf_pedido
        mapa = nf_pedido.nf_por_codigo([p.get("codigo") for p in paradas])
        for p in paradas:
            p["numero_nf"] = p.get("numero_nf") or nf_pedido.nf_do_codigo(p.get("codigo"), mapa)
    except Exception as erro:  # noqa: BLE001
        logger.warning("rota %s: NF dos pedidos indisponivel: %s", rascunho.get("id"), erro)
    embarcadores = [e for e in arc.agrupar_por_embarcador(paradas) if e["codigos"]]
    if not avisar_embarcadores:
        for e in embarcadores:
            e["aviso"] = "não avisado (caixa desmarcada)"
    else:
        try:
            conn_ch = ch.conectar()
            try:
                for e in embarcadores:
                    try:
                        e["aviso"] = _avisar_embarcador(conn_ch, de, para, motivo, e, config, db_path)
                    except Exception as erro:  # noqa: BLE001
                        logger.warning("rota %s: aviso a %s falhou: %s", rascunho.get("id"), e["nome"], erro)
                        e["aviso"] = f"NÃO avisado (erro: {erro})"
            finally:
                conn_ch.close()
        except Exception as erro:  # noqa: BLE001
            logger.warning("rota %s: chat do portal indisponivel: %s", rascunho.get("id"), erro)
            for e in embarcadores:
                e.setdefault("aviso", f"NÃO avisado (erro: {erro})")

    grupo_ok = True
    try:
        arc._postar_grupo(texto_grupo(rascunho, de, para, motivo, por, desfecho, sairam, embarcadores), db_path)
    except Exception as erro:  # noqa: BLE001
        logger.warning("rota %s: aviso no grupo %s falhou: %s", rascunho.get("id"), NOME_GRUPO, erro)
        grupo_ok = False
    return {"grupo": grupo_ok, "embarcadores": [{k: e[k] for k in ("nome", "codigos", "aviso")} for e in embarcadores]}

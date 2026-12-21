# -*- coding: utf-8 -*-
"""
Lancar a entrada Cross (spec 2026-12-18-cross-via-pedido-entrada, Task 6): a nota do Cross anunciada
como Pedido de Entrada cria, na mesma acao, o pedido de saida (portal_envios, fluxo 'cross') ligado a
entrada (portal_entradas.envio_id). O PS fica travado em "Cross: aguardando chegada" ate o galpao contar
os volumes (nucleo/cross_entrada.py). Cancelar a entrada cancela o PS (entradas.cancelar_entrada).
"""
import sys
from pathlib import Path

_AQUI = Path(__file__).parent
for _p in (_AQUI, _AQUI.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import entradas  # noqa: E402
import envio_pedidos as ep  # noqa: E402

ErroEnvio = ep.ErroEnvio
_so_digitos = ep._so_digitos


def _ler_xml_temporario(item: dict) -> tuple[Path, bytes]:
    caminho = ep._caminho_temporario(item.get("token", ""))
    return caminho, caminho.read_bytes()


def fluxo_do_item(conn, cnpj: str, item: dict, config: dict | None) -> str:
    """Fluxo da remessa do temporario: 'cross' so para nota XML com destinatario fora da Fresh Log e
    embarcador liberado (nunca o que o navegador mandou). Planilha e armazenagem."""
    caminho, conteudo = _ler_xml_temporario(item)
    if caminho.suffix == ".json" or not entradas.cross_disponivel(conn, _so_digitos(cnpj), config):
        return "armazenagem"
    return entradas.fluxo_pela_nota(entradas.ler_nfe_entrada(conteudo), config)


def confirmar(conn, cnpj: str, item: dict, enviado_por: str, config: dict | None, ctx_envio: dict,
              ao_avisar_xd=None) -> dict:
    """item: campos da previa de envio (horario_inicio/fim, agendamento_*, transportadora_id,
    entrega_escolha/entrega_endereco...) + token e data_prevista. ctx_envio: {regra_xml, sender_id}.
    ao_avisar_xd(dict): chamado quando validar_entrada pede o e-mail de XD ausente (1x por dia).
    Devolve {entrada_id, envio_id, envio} ou levanta ErroEnvio sem deixar nada gravado."""
    emb = _so_digitos(cnpj)
    caminho, conteudo = _ler_xml_temporario(item)
    if caminho.suffix != ".xml":
        raise ErroEnvio("Entrada Cross só aceita a nota em XML.")
    nfe = entradas.ler_nfe_entrada(conteudo)
    v = entradas.validar_entrada(conn, nfe, emb, config, fluxo="cross")
    if v["avisar_xd"] and ao_avisar_xd:
        ao_avisar_xd(v["avisar_xd"])
    if not v["ok"]:
        raise ErroEnvio(f"{entradas.rotulo_entrada(nfe)}: " + " ".join(v["erros"]))
    entradas._data_prevista_valida(item.get("data_prevista"))   # antes do PS, pra nao criar e desfazer

    anterior = conn.execute("SELECT id, status FROM portal_envios WHERE chave_nfe = ?", (nfe["chave_nfe"],)).fetchone()
    # os dois confirmar_* apagam o temporario: o envio le uma copia
    token_envio = ep.guardar_temporario(conteudo)
    try:
        envios = ep.confirmar_envios(conn, emb, [{**item, "token": token_envio}], enviado_por, config,
                                     ctx_envio.get("regra_xml") or "nenhuma", fluxos_disponiveis=["cross"],
                                     sender_id=ctx_envio.get("sender_id"))
    except Exception:
        conn.rollback()
        try:
            ep._caminho_temporario(token_envio).unlink()
        except (OSError, ErroEnvio):
            pass
        raise
    envio = envios[0]
    try:
        criados = entradas.confirmar_entradas(conn, emb, [item], enviado_por, config, ao_avisar_xd=ao_avisar_xd)
    except Exception:
        conn.rollback()
        if anterior:   # PS reaberto (estava em erro/cancelado): volta ao estado de antes
            conn.execute("UPDATE portal_envios SET status = ? WHERE id = ?", (anterior["status"], envio["id"]))
        else:
            conn.execute("DELETE FROM portal_envios WHERE id = ?", (envio["id"],))
        conn.commit()
        raise
    entrada_id = criados[0]["id"]
    conn.execute("UPDATE portal_entradas SET envio_id = ? WHERE id = ?", (envio["id"], entrada_id))
    conn.commit()
    return {"entrada_id": entrada_id, "envio_id": envio["id"], "envio": envio}

# -*- coding: utf-8 -*-
"""
notificacao_entregas/comparar_fontes.py

Sombra do e-mail de entrega concluida (saida da Vuupt, 29/11): compara o
e-mail que sairia lendo os concluidos da VUUPT (hoje) com o que sairia lendo
do NUCLEO (notificacao_entregas.fonte_resultado: nucleo), pedido a pedido.

SO LEITURA: nao envia e-mail, nao grava estado, nao baixa canhoto.

    venv/bin/python notificacao_entregas/comparar_fontes.py [--horas 12]

Saida 2 quando alguma diferenca muda o que o cliente recebe (e-mail que so
uma fonte mandaria, entregue x nao entregue, destinatario, endereco, motivo
ou canhoto); horario de conclusao diferente e so informativo.
"""
import argparse
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from notificacao_entregas import regras_entrega as regras  # noqa: E402
from notificacao_entregas.montar_email_entrega import dados_do_servico  # noqa: E402

_ATIVAS = (regras.ENVIAR, regras.ESPERAR)
INFORMATIVOS = {"concluido_em"}


def _retrato(servico: dict, embarcadores: dict, cfg, agora: datetime) -> dict:
    """O que o cliente receberia por este servico: a decisao e os dados do e-mail."""
    embarcador = embarcadores.get(servico.get("sender_id"))
    d = regras.decidir(servico, embarcador, cfg, agora)
    retrato = {"acao": d.acao, "motivo_decisao": d.motivo, "codigo": regras.codigo_limpo(servico.get("code"))}
    if d.acao in _ATIVAS:
        tem_canhoto = regras.checklist_id_com_foto(servico) is not None
        retrato.update(dados_do_servico(servico, embarcador or {}, "", tem_canhoto))
        retrato["acao"] = regras.ENVIAR   # esperar canhoto e enviar depois: o e-mail sai nos dois
    return retrato


def comparar(da_vuupt: list[dict], do_nucleo: list[dict], *, embarcadores: dict, cfg, agora: datetime) -> dict:
    """Compara pelo id do servico so quem geraria e-mail em pelo menos uma fonte."""
    cfg = replace(cfg, ativo=True, embarcadores_piloto=[])
    v = {s["id"]: _retrato(s, embarcadores, cfg, agora) for s in da_vuupt if s.get("id")}
    n = {s["id"]: _retrato(s, embarcadores, cfg, agora) for s in do_nucleo if s.get("id")}
    ativo = lambda r: bool(r) and r["acao"] in _ATIVAS  # noqa: E731

    def _so(aqui: dict, la: dict) -> list[dict]:
        return [{"id": i, "codigo": r["codigo"], "sucesso": r.get("sucesso"),
                 "na_outra": (la[i]["motivo_decisao"] or la[i]["acao"]) if i in la else "ausente"}
                for i, r in aqui.items() if ativo(r) and not ativo(la.get(i))]

    diferentes = []
    for i in n.keys() & v.keys():
        if not (ativo(n[i]) and ativo(v[i])):
            continue
        campos = {k: [n[i].get(k), v[i].get(k)] for k in sorted(set(n[i]) | set(v[i]))
                  if k not in ("motivo_decisao",) and n[i].get(k) != v[i].get(k)}
        if campos:
            diferentes.append({"id": i, "codigo": n[i]["codigo"], "campos": campos})
    return {"emails_vuupt": sum(1 for r in v.values() if ativo(r)), "emails_nucleo": sum(1 for r in n.values() if ativo(r)),
            "so_no_nucleo": _so(n, v), "so_na_vuupt": _so(v, n), "diferentes": diferentes}


def muda_o_email(resultado: dict) -> bool:
    return bool(resultado["so_no_nucleo"] or resultado["so_na_vuupt"]
                or any(set(d["campos"]) - INFORMATIVOS for d in resultado["diferentes"]))


def imprimir(r: dict, horas: int) -> None:
    print(f"E-mails de entrega na janela de {horas}h: nucleo {r['emails_nucleo']} x Vuupt {r['emails_vuupt']}")
    for chave in ("so_no_nucleo", "so_na_vuupt"):
        print(f"  {chave}: {len(r[chave])}")
        for item in r[chave]:
            print(f"    {item}")
    por_campo: dict[str, list] = {}
    for d in r["diferentes"]:
        for campo, valores in d["campos"].items():
            por_campo.setdefault(campo, []).append((d["codigo"], valores))
    print(f"  diferentes: {len(r['diferentes'])} pedido(s)")
    for campo, casos in sorted(por_campo.items()):
        print(f"    {campo}: {len(casos)}" + (" (informativo)" if campo in INFORMATIVOS else ""))
        for codigo, (do_nucleo, da_vuupt) in casos[:8]:
            print(f"      {codigo}: nucleo={do_nucleo!r} | vuupt={da_vuupt!r}")


def main(horas: int | None) -> int:
    from notificacao_entregas import fingerprint_notificacao_entrega as fp
    from notificacao_entregas import notificar_entrega_concluida as rotina
    from notificacao_entregas import vuupt_entregas

    config = rotina._carregar_config()
    cfg = regras.carregar_cfg(config)
    if horas:
        cfg = replace(cfg, max_atraso_horas=horas)
    agora = datetime.now(timezone.utc)
    da_vuupt = vuupt_entregas.buscar_concluidos((config.get("vuupt_api") or {}).get("token", ""), agora,
                                                horas=cfg.max_atraso_horas)
    do_nucleo = rotina.concluidos_do_nucleo(cfg.max_atraso_horas)
    rotina.completar_canhoto_da_vuupt(do_nucleo, {}, lambda: da_vuupt)
    conn = fp.conectar()
    try:
        embarcadores = rotina.aplicar_preferencias(rotina.carregar_embarcadores(conn), fp.DB_PATH)
    finally:
        conn.close()
    r = comparar(da_vuupt, do_nucleo, embarcadores=embarcadores, cfg=cfg, agora=agora)
    imprimir(r, cfg.max_atraso_horas)
    return 2 if muda_o_email(r) else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sombra do e-mail de entrega: fonte nucleo x fonte Vuupt (so leitura)")
    parser.add_argument("--horas", type=int, help="janela em horas (padrao: notificacao_entregas.max_atraso_horas)")
    sys.exit(main(parser.parse_args().horas))

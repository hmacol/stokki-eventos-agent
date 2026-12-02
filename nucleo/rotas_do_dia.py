# -*- coding: utf-8 -*-
"""
nucleo/rotas_do_dia.py

"Quais são as rotas do dia e o que tem nelas", lido do NOSSO banco no formato que a listagem da Vuupt
devolve (etapa 3 de docs/referencias/2026-12-01-mapa-leituras-vuupt.md). Quem consome é
roteirizacao/avisar_motoristas_rotas.buscar_rotas_do_dia, usada por romaneio (04h), volumes (03h50),
batimentos (03h30), transportadoras (04h10), documentação da rota e tela da Expedição.

A fonte é escolhida por `planejamento.fonte_rotas_do_dia` no config.yaml ('vuupt' | 'nucleo';
ausente = vuupt). Voltar atrás é trocar a chave. Antes de ligar, rodar a sombra até zerar:

    py -3.11 -m nucleo.rotas_do_dia --data hoje          (só leitura dos dois lados; sai 2 se divergir)
    py -3.11 -m nucleo.rotas_do_dia --data amanha --modo-teste

O que o núcleo sabe da rota: `nucleo/rotas.registrar_rota_enviada` grava rota e paradas no envio do
rascunho; o app do motorista grava a execução; o espelho da Vuupt (xx:15/xx:45) ainda completa o que
nasce fora (incremento, rota feita à mão). Parada CANCELADA e rota CANCELADA não entram, igual à
listagem da Vuupt (que não traz serviço tirado da rota nem rota cancelada).
"""
import argparse
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from nucleo import banco, rotas as nucleo_rotas  # noqa: E402
from nucleo.normalizacao import normalizar_codigo  # noqa: E402

logger = logging.getLogger("nucleo.rotas_do_dia")

FONTE_VUUPT = "vuupt"
FONTE_NUCLEO = "nucleo"

# situacao da parada (nossa) -> status do serviço no vocabulário que os consumidores já entendem
_STATUS_DA_SITUACAO = {
    banco.PARADA_EM_DESLOCAMENTO: "on_route",
    banco.PARADA_EM_ROTA: "arrived",
    banco.PARADA_ENTREGUE: "done",
    banco.PARADA_PARCIAL: "done",
    banco.PARADA_INSUCESSO: "done",
}
_STATUS_DA_ROTA = {
    banco.ROTA_PLANEJADA: "scheduled",
    banco.ROTA_ACEITA: "accepted",
    banco.ROTA_EM_ROTA: "started",
    banco.ROTA_CONCLUIDA: "finished",
}
# campos comparados na sombra: é o que romaneio, volumes, batimento e transportadoras leem do serviço
CAMPOS_SOMBRA = ("code", "address", "sender_id", "dimension_3")


def fonte_rotas(config: dict | None) -> str:
    valor = str(((config or {}).get("planejamento") or {}).get("fonte_rotas_do_dia") or FONTE_VUUPT).strip().lower()
    if valor not in (FONTE_VUUPT, FONTE_NUCLEO):
        logger.warning("rotas_do_dia.fonte_desconhecida: planejamento.fonte_rotas_do_dia=%r nao existe "
                       "(validas: vuupt, nucleo); seguindo pela Vuupt", valor)
        return FONTE_VUUPT
    return valor


def _servico_da_parada(parada: dict, rota_tem_motorista: bool) -> dict:
    status = _STATUS_DA_SITUACAO.get(parada.get("situacao"))
    if status is None:   # PENDENTE: ainda não começou
        status = "assigned" if rota_tem_motorista else "not_assigned"
    insucesso = parada.get("situacao") == banco.PARADA_INSUCESSO
    codigo = parada.get("codigo") or ""
    return {
        "id": parada.get("service_id"),
        "code": f"#{codigo}" if codigo and not codigo.startswith("#") else codigo,
        "title": parada.get("titulo"),
        "address": parada.get("endereco"),
        "latitude": parada.get("latitude"),
        "longitude": parada.get("longitude"),
        "sender_id": parada.get("sender_id"),
        "dimension_3": parada.get("volume_caixas"),
        "status": status,
        "status_done": ("failed" if insucesso else "success") if status == "done" else None,
        "_fonte": FONTE_NUCLEO,
        "_parada_id": parada.get("id"),
    }


def do_nucleo(data_alvo: date, conn=None, so_com_id_vuupt: bool = True) -> list[dict]:
    """Rotas do dia pelo núcleo, no formato da listagem da Vuupt com include=services: `id` é o
    id da rota na Vuupt, `services` vem em {"data": [...]} na ordem de visita. Rota cancelada e
    parada cancelada ficam fora.
    Rota que só existe no app (sem id na Vuupt) fica fora por padrão: os consumidores de hoje
    usam `id` pra nomear o PDF e pra editar a rota na Vuupt, e ainda não aceitam rota sem ele
    (sai um aviso no log com a contagem). A sombra passa so_com_id_vuupt=False pra contá-las."""
    saida = []
    sem_id = 0
    fechar = conn is None
    conn = conn or banco.conectar()
    try:
        for rota in nucleo_rotas.listar_rotas_dia(data_alvo, com_paradas=True, conn=conn):
            if rota.get("status") == banco.ROTA_CANCELADA:
                continue
            if so_com_id_vuupt and not rota.get("vuupt_route_id"):
                sem_id += 1
                continue
            paradas = sorted((p for p in rota.get("paradas") or [] if p.get("situacao") != banco.PARADA_CANCELADA),
                             key=lambda p: (p.get("ordem") is None, p.get("ordem") or 0, p.get("id") or 0))
            caixas = _caixas_atuais(conn, [p.get("service_id") for p in paradas])
            servicos = []
            for p in paradas:
                s = _servico_da_parada(p, bool(rota.get("agent_id")))
                if caixas.get(p.get("service_id")) is not None:
                    s["dimension_3"] = caixas[p.get("service_id")]
                servicos.append(s)
            saida.append({
                "id": rota.get("vuupt_route_id"),
                "name": rota.get("nome"),
                "agent_id": rota.get("agent_id"),
                "vehicle_id": rota.get("vehicle_id"),
                "status": _STATUS_DA_ROTA.get(rota.get("status"), "scheduled"),
                "start_at": rota.get("start_at"),
                "services": {"data": servicos},
                "_fonte": FONTE_NUCLEO,
                "_rota_id_nucleo": rota.get("id"),
                "_provedor": rota.get("provedor"),
            })
    finally:
        if fechar:
            conn.close()
    if sem_id:
        logger.warning("rotas_do_dia: %d rota(s) de %s sem id na Vuupt ficaram fora da lista", sem_id, data_alvo)
    return saida


def _caixas_atuais(conn, service_ids: list) -> dict:
    """service_id -> volume ATUAL do pedido (nucleo_pedidos.caixas, que o pipeline mantém). A parada
    guarda o volume do momento do envio e não é atualizada: na sombra de 01/12 em produção as 7
    únicas diferenças em 129 paradas eram esse volume velho (ex.: PS-45562, 30 na parada e 14 no
    pedido e na Vuupt). Só vale a linha do MESMO serviço: código recriado tem outra tentativa."""
    ids = [i for i in service_ids if i is not None]
    if not ids:
        return {}
    marcas = ",".join("?" * len(ids))
    return {linha[0]: linha[1] for linha in conn.execute(
        f"SELECT vuupt_service_id, caixas FROM nucleo_pedidos WHERE vuupt_service_id IN ({marcas})", ids)}


# ── Sombra: Vuupt x núcleo ────────────────────────────────────────────────────

def _servicos(rota: dict) -> list[dict]:
    sv = rota.get("services")
    if isinstance(sv, dict):
        return sv.get("data") or []
    return sv or []


def _igual(campo: str, a, b) -> bool:
    if campo == "code":
        return normalizar_codigo(a) == normalizar_codigo(b)
    if campo == "address":
        return " ".join(str(a or "").split()).lower() == " ".join(str(b or "").split()).lower()
    if campo == "dimension_3":
        try:
            return float(a or 0) == float(b or 0)
        except (TypeError, ValueError):
            return a == b
    return a == b


def comparar(rotas_vuupt: list[dict], rotas_nucleo: list[dict]) -> dict:
    """Diferenças entre as duas listas. Rota só existente no app (sem id na Vuupt) é contada à
    parte: não é divergência, é rota que a Vuupt nunca teve."""
    v = {r.get("id"): r for r in rotas_vuupt if r.get("id")}
    n = {r.get("id"): r for r in rotas_nucleo if r.get("id")}
    r = {"rotas_vuupt": len(v), "rotas_nucleo": len(n),
         "so_no_app": [x.get("name") for x in rotas_nucleo if not x.get("id")],
         "rotas_so_na_vuupt": [f"{v[i].get('name')} (id {i})" for i in v.keys() - n.keys()],
         "rotas_so_no_nucleo": [f"{n[i].get('name')} (id {i})" for i in n.keys() - v.keys()],
         "cabecalho": [], "servicos_so_na_vuupt": [], "servicos_so_no_nucleo": [], "ordem": [], "campos": []}
    for rid in sorted(v.keys() & n.keys()):
        rv, rn = v[rid], n[rid]
        nome = rv.get("name") or rid
        for campo in ("name", "agent_id"):
            if rv.get(campo) != rn.get(campo):
                r["cabecalho"].append(f"{nome}: {campo} vuupt={rv.get(campo)!r} nucleo={rn.get(campo)!r}")
        sv = {s.get("id"): s for s in _servicos(rv)}
        sn = {s.get("id"): s for s in _servicos(rn)}
        r["servicos_so_na_vuupt"] += [f"{nome}: {sv[i].get('code')}" for i in sv.keys() - sn.keys()]
        r["servicos_so_no_nucleo"] += [f"{nome}: {sn[i].get('code')}" for i in sn.keys() - sv.keys()]
        comuns = sv.keys() & sn.keys()
        if [s.get("id") for s in _servicos(rv) if s.get("id") in comuns] != \
                [s.get("id") for s in _servicos(rn) if s.get("id") in comuns]:
            r["ordem"].append(str(nome))
        for sid in comuns:
            for campo in CAMPOS_SOMBRA:
                if not _igual(campo, sv[sid].get(campo), sn[sid].get(campo)):
                    r["campos"].append(f"{nome} {sv[sid].get('code')}: {campo} vuupt={sv[sid].get(campo)!r} "
                                       f"nucleo={sn[sid].get(campo)!r}")
    chaves = ("rotas_so_na_vuupt", "rotas_so_no_nucleo", "cabecalho", "servicos_so_na_vuupt",
              "servicos_so_no_nucleo", "ordem", "campos")
    r["divergencias"] = sum(len(r[c]) for c in chaves)
    return r


def resumir(r: dict, exemplos: int = 15) -> str:
    linhas = [f"Rotas: Vuupt {r['rotas_vuupt']} x nucleo {r['rotas_nucleo']} | divergencias: {r['divergencias']}"]
    if r["so_no_app"]:
        linhas.append(f"So no app (a Vuupt nunca teve, nao e divergencia): {len(r['so_no_app'])}")
    for titulo, chave in (("Rotas so na Vuupt", "rotas_so_na_vuupt"), ("Rotas so no nucleo", "rotas_so_no_nucleo"),
                          ("Nome ou motorista diferente", "cabecalho"),
                          ("Pedido na rota so na Vuupt", "servicos_so_na_vuupt"),
                          ("Pedido na rota so no nucleo", "servicos_so_no_nucleo"),
                          ("Ordem de visita diferente", "ordem"), ("Campo diferente", "campos")):
        itens = r[chave]
        if itens:
            linhas.append(f"{titulo} ({len(itens)}):")
            linhas += [f"  - {i}" for i in itens[:exemplos]]
            if len(itens) > exemplos:
                linhas.append(f"  ... e mais {len(itens) - exemplos}")
    return "\n".join(linhas)


def _data(texto: str) -> date:
    texto = (texto or "hoje").strip().lower()
    if texto == "hoje":
        return date.today()
    if texto in ("amanha", "amanhã"):
        return date.today() + timedelta(days=1)
    for formato in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            pass
    raise ValueError(f"data invalida: {texto!r} (use hoje, amanha, DD/MM/AAAA ou AAAA-MM-DD)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sombra das rotas do dia: Vuupt x nucleo (so leitura dos dois lados)")
    ap.add_argument("--data", default="hoje", help="hoje (padrao), amanha, DD/MM/AAAA ou AAAA-MM-DD")
    ap.add_argument("--exemplos", type=int, default=15)
    ap.add_argument("--modo-teste", action="store_true", help="aceito por compatibilidade: a sombra nunca grava")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    import yaml
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    dia = _data(args.data)
    sys.path.insert(0, str(_RAIZ / "roteirizacao"))
    import avisar_motoristas_rotas
    rotas_vuupt = avisar_motoristas_rotas.buscar_rotas_do_dia_na_vuupt(config.get("vuupt_api", {}).get("token", ""), dia)
    r = comparar(rotas_vuupt, do_nucleo(dia, so_com_id_vuupt=False))
    print(f"Sombra das rotas de {dia:%d/%m/%Y} (fonte em uso: {fonte_rotas(config)})")
    print(resumir(r, args.exemplos))
    return 2 if r["divergencias"] else 0


if __name__ == "__main__":
    sys.exit(main())

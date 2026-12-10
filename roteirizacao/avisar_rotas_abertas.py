# -*- coding: utf-8 -*-
"""
avisar_rotas_abertas.py

09/12 (Hugo): as 04h, avisa no WhatsApp PRIVADO o motorista que tem rota de dia
anterior com pedido sem baixa. Sem a baixa a rota nao encerra e nao entra na
contabilizacao do financeiro dele: o texto sempre diz isso.

So entra rota:
  - dos ultimos DIAS_DE_LEMBRETE dias (ontem pra tras), pela data LOCAL do start_at.
    E a janela que da os "tres dias de lembrete": a rota de 08/12 e lembrada em
    09, 10 e 11/12 e depois para sozinha (sem tabela de controle). Passado isso
    ela segue no aviso interno das 15h45 (cancelar_rotas_sem_motorista.py);
  - nao encerrada (nem finished nem canceled);
  - com servico aberto (nem done nem cancelado);
  - de motorista de verdade com telefone (Lalamove, agente do token, rota sem
    motorista e motorista sem telefone so saem no log).

Uma mensagem por motorista por dia, juntando as rotas dele. A rota com tudo
finalizado e do finalizar_rotas_entregues.py (01h).

Trava propria, mesma regra do canal dos avisos do app:
  avisos_rotas_abertas:
    forcar_destino_whatsapp: ausente = DESLIGADO | "NUMERO" = piloto (tudo vai pra la) | "" = real no privado
Canal, teto e registro sao os de notificar_whatsapp.avisar_motorista_app_privado
(avisos_app_motoristas.teto_diario).

Uso: python avisar_rotas_abertas.py [--modo-teste]
"""
import argparse
import logging
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

_RAIZ_LOCAL = Path(__file__).parent
_RAIZ_PROJETO = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ_PROJETO))
sys.path.insert(0, str(_RAIZ_LOCAL))
(_RAIZ_LOCAL / "dados").mkdir(parents=True, exist_ok=True)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import yaml

import notificar_whatsapp
from finalizar_rotas_entregues import AGENTE_DO_TOKEN, AGENTE_LALAMOVE, data_local_da_rota
from rotas_client import listar_rotas

logger = logging.getLogger("avisar_rotas_abertas")

DIAS_DE_LEMBRETE = 3
MAX_CODIGOS = 8
PAUSA_ENTRE_ENVIOS = (5, 15)   # segundos, sorteado
STATUS_ROTA_ENCERRADA = {"finished", "canceled"}
STATUS_SERVICO_FECHADO = {"done", "canceled", "cancelled"}
SITUACOES_QUE_PARAM = ("teto", "canal_em_pausa")


def _carregar_config() -> dict:
    with open(_RAIZ_PROJETO / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _servicos(rota: dict) -> list[dict]:
    servicos = rota.get("services")
    if isinstance(servicos, dict):
        servicos = servicos.get("data")
    return servicos or []


def rotas_abertas_por_agente(rotas: list[dict], hoje: date) -> dict[int, list[dict]]:
    """agent_id -> [{"rota_id", "data", "codigos"}] das rotas dos ultimos DIAS_DE_LEMBRETE dias,
    nao encerradas, com pedido aberto. Ordenado por data."""
    resultado: dict[int, list[dict]] = {}
    for rota in rotas:
        agente = rota.get("agent_id")
        data_rota = data_local_da_rota(rota)
        if (agente in (None, 0, AGENTE_LALAMOVE, AGENTE_DO_TOKEN) or data_rota is None
                or not hoje - timedelta(days=DIAS_DE_LEMBRETE) <= data_rota < hoje
                or rota.get("status") in STATUS_ROTA_ENCERRADA):
            continue
        codigos = [str(s.get("code") or "sem código").lstrip("#").strip() for s in _servicos(rota)
                   if (s.get("status") or "") not in STATUS_SERVICO_FECHADO]
        if codigos:
            resultado.setdefault(agente, []).append({"rota_id": rota.get("id"), "data": data_rota, "codigos": codigos})
    for lista in resultado.values():
        lista.sort(key=lambda r: (r["data"], r["rota_id"] or 0))
    return resultado


def _pedidos(n: int) -> str:
    return f"{n} pedido" if n == 1 else f"{n} pedidos"


def texto_rota_aberta(nome: str, rotas: list[dict]) -> str:
    primeiro = (nome or "").split()[0] if (nome or "").split() else "motorista"
    if len(rotas) == 1:
        codigos = rotas[0]["codigos"]
        if len(codigos) > MAX_CODIGOS:
            lista = ", ".join(codigos[:MAX_CODIGOS]) + f" e mais {len(codigos) - MAX_CODIGOS}"
        else:
            lista = " e ".join(filter(None, [", ".join(codigos[:-1]), codigos[-1]]))
        return (f"Olá, {primeiro}. A rota de {rotas[0]['data']:%d/%m} ainda tem {_pedidos(len(codigos))} "
                f"sem baixa: {lista}.\n"
                "Sem a baixa a rota não é encerrada e não entra na contabilização do seu financeiro.\n"
                "Dê a baixa no app o quanto antes.")
    linhas = [f"Olá, {primeiro}. Você tem rotas com pedidos sem baixa:"]
    for r in rotas:
        codigos = r["codigos"]
        lista = ", ".join(codigos[:MAX_CODIGOS])
        if len(codigos) > MAX_CODIGOS:
            lista += f" e mais {len(codigos) - MAX_CODIGOS}"
        linhas.append(f"• {r['data']:%d/%m}: {_pedidos(len(codigos))} ({lista})")
    linhas += ["Sem a baixa as rotas não são encerradas e não entram na contabilização do seu financeiro.",
               "Dê a baixa no app o quanto antes."]
    return "\n".join(linhas)


def config_do_canal(config: dict) -> dict | None:
    """Config com a trava DESTE aviso no lugar da trava do canal do app. None = desligado
    (chave ausente ou nula): esquecer a chave nunca libera o envio."""
    proprio = (config or {}).get("avisos_rotas_abertas") or {}
    if proprio.get("forcar_destino_whatsapp") is None:
        return None
    canal = {**((config or {}).get("avisos_app_motoristas") or {}),
             "forcar_destino_whatsapp": proprio["forcar_destino_whatsapp"]}
    return {**config, "avisos_app_motoristas": canal}


def _motoristas_por_agente() -> dict[int, dict]:
    from nucleo import banco
    conn = banco.conectar()
    try:
        return {int(l[0]): {"nome": l[1], "telefone": l[2]} for l in conn.execute(
            "SELECT agent_id, nome, telefone FROM motoristas WHERE ativo = 1 AND agent_id IS NOT NULL")}
    finally:
        conn.close()


def main(modo_teste: bool = False, hoje: date | None = None,
         avisar=notificar_whatsapp.avisar_motorista_app_privado, dormir=time.sleep) -> int:
    prefixo = "[MODO TESTE] " if modo_teste else ""
    hoje = hoje or date.today()
    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    if not token:
        raise RuntimeError("config.yaml sem vuupt_api.token.")
    canal = config_do_canal(config)
    if canal is None and not modo_teste:
        logger.info("DESLIGADO: sem avisos_rotas_abertas.forcar_destino_whatsapp no config. Nada foi feito.")
        return 0

    # start_at vem em UTC: um dia de folga de cada lado; a janela de verdade e a data local.
    filtro = [
        {"field": "start_at", "operator": "gte", "value": f"{hoje - timedelta(days=DIAS_DE_LEMBRETE + 1):%Y-%m-%d} 00:00:00"},
        {"field": "start_at", "operator": "lt", "value": f"{hoje + timedelta(days=1):%Y-%m-%d} 00:00:00"},
    ]
    abertas = rotas_abertas_por_agente(listar_rotas(token, include=["services"], filtro=filtro), hoje)
    motoristas = _motoristas_por_agente()

    contagem: dict[str, int] = {}
    parado = tentou = False
    for agente, rotas in sorted(abertas.items()):
        motorista = motoristas.get(agente) or {}
        nome, telefone = motorista.get("nome"), (motorista.get("telefone") or "").strip()
        resumo = ", ".join(f"{r['rota_id']} ({r['data']:%d/%m}, {_pedidos(len(r['codigos']))})" for r in rotas)
        if not nome or not telefone:
            situacao = "sem_cadastro" if not nome else "sem_telefone"
        elif parado:
            situacao = "nao_tentado"
        elif canal is None:
            situacao = "desligado"
            logger.info(f"{prefixo}texto pra {nome}:\n{texto_rota_aberta(nome, rotas)}")
        else:
            if tentou and not modo_teste:
                dormir(random.uniform(*PAUSA_ENTRE_ENVIOS))
            tentou = True
            situacao, _ = avisar(nome, telefone, texto_rota_aberta(nome, rotas), canal, "rota_aberta",
                                 f"rota_aberta:{agente}:{hoje.isoformat()}", modo_teste=modo_teste)
            parado = situacao in SITUACOES_QUE_PARAM
        contagem[situacao] = contagem.get(situacao, 0) + 1
        logger.info(f"{prefixo}{situacao}: {nome or f'agente {agente}'} | {resumo}")
    if canal is None:
        logger.info(f"{prefixo}trava avisos_rotas_abertas.forcar_destino_whatsapp AUSENTE: em producao nada sairia")
    logger.info(f"{prefixo}{len(abertas)} motorista(s) com rota aberta dos ultimos {DIAS_DE_LEMBRETE} dias: "
                + (", ".join(f"{n} {s}" for s, n in sorted(contagem.items())) or "nenhum") + ".")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Avisa o motorista das rotas de dias anteriores com pedido sem baixa.")
    parser.add_argument("--modo-teste", action="store_true", help="So lista; nao manda WhatsApp.")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(_RAIZ_LOCAL / "dados" / "avisar_rotas_abertas.log", encoding="utf-8"),
        ],
    )
    sys.exit(main(modo_teste=args.modo_teste))

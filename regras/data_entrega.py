# -*- coding: utf-8 -*-
"""
Regra pura da data de entrega: dia fixo da regiao + dias da semana em que o
cliente recebe. Saiu do pipeline.py pra ser usada sem importar o pipeline (que
carrega Stokki, Vuupt e Playwright).
"""
import logging
from datetime import date, datetime, time, timedelta

from regras import feriados
from regras.agendamento_automatico import data_automatica
from regras.complexidade_entrega import proximo_dia_atendido

logger = logging.getLogger("pipeline")   # mesmo logger de antes: o aviso continua no log do pipeline

PRAZO_MAX_DESVIO_CLIENTE_DIAS = 14   # quanto a data pode passar do dia da regiao pra caber nos dias do cliente


def ajustar_dia_fixo_e_dias_do_cliente(data: date, endereco: str, dias_cliente: list[int]):
    """Dia fixo da regiao E dias da semana em que o cliente recebe, juntos. O dia fixo pode empurrar a
    data pra um dia que o cliente nao recebe (e o ajuste dos dias do cliente, que vem antes, nao
    reconfere): repete os dois ate a data servir aos dois. Sem data em comum em 10 voltas, vale o dia
    da regiao (e o dia fisico da rota; o cliente fica pra equipe resolver) e vai pro log. A data comum so
    vale ate PRAZO_MAX_DESVIO_CLIENTE_DIAS depois do dia da regiao.
    Devolve (data_final, regra_do_dia_fixo ou None se a regiao nao mexeu)."""
    from roteirizacao.regioes_dia_fixo import ajustar_data_por_dia_fixo
    regra_usada = None
    atual = data
    so_regiao, regra_so_regiao = ajustar_data_por_dia_fixo({"address": endereco}, data)
    for _ in range(10):
        d1, regra = ajustar_data_por_dia_fixo({"address": endereco}, atual)
        regra_usada = regra or regra_usada
        if d1 > so_regiao + timedelta(days=PRAZO_MAX_DESVIO_CLIENTE_DIAS):
            break   # a busca andou demais (ex.: Carnaval empurra a visita e a data cai meses depois)
        d2 = proximo_dia_atendido(d1, dias_cliente, feriados.eh_dia_util)
        if d2 == d1:
            return d1, regra_usada
        atual = d2
    logger.warning(f"  dia fixo da regiao e dias do cliente sem data em comum (ate "
                   f"{PRAZO_MAX_DESVIO_CLIENTE_DIAS} dias depois do dia da regiao) a partir de {data.isoformat()}: "
                   f"vale o dia da regiao ({so_regiao.isoformat()}).")
    return so_regiao, regra_so_regiao


def proximo_dia_de_rota(momento: datetime, endereco: str, dias_cliente: list[int], corte: time) -> date:
    """Proximo dia em que o pedido pode sair: regra do corte, dia fixo da regiao e dias do cliente."""
    data = data_automatica(momento, corte=corte)
    return ajustar_dia_fixo_e_dias_do_cliente(data, endereco, dias_cliente)[0]

# -*- coding: utf-8 -*-
"""
Regra pura da data devida de um pedido (spec do agente de logistica, 6.1):
data marcada pelo cliente, dia fixo da regiao, 3o dia util (Grande SP) ou sem
data com motivo. Sem banco, sem rede.
"""
from dataclasses import dataclass
from datetime import date, datetime, time

from regras.data_entrega import proximo_dia_de_rota
from regras.feriados import somar_dias_uteis
from roteirizacao.regioes_dia_fixo import regra_dia_fixo_do_servico

RETIRADA, AGUARDANDO_DATA_CLIENTE, AREA_NAO_ATENDIDA = "RETIRADA", "AGUARDANDO_DATA_CLIENTE", "AREA_NAO_ATENDIDA"
AGUARDANDO_TRANSPORTADORA, DEDICADO_SEM_DATA, SEM_CADASTRO_NUCLEO = "AGUARDANDO_TRANSPORTADORA", "DEDICADO_SEM_DATA", "SEM_CADASTRO_NUCLEO"

ROTULOS_SEM_DATA = {   # motivo -> frase para a tela
    RETIRADA: "Retirada: o cliente busca, não há data de entrega",
    AGUARDANDO_DATA_CLIENTE: "Aguardando o cliente informar a data",
    AREA_NAO_ATENDIDA: "Área não atendida",
    AGUARDANDO_TRANSPORTADORA: "Aguardando a transportadora",
    DEDICADO_SEM_DATA: "Dedicado sem data marcada",
    SEM_CADASTRO_NUCLEO: "Sem cadastro no núcleo (pedido sem endereço)",
}


@dataclass(frozen=True)
class Pedido:
    entrada_em: datetime
    endereco: str
    dias_cliente: list[int]
    corte: time
    data_cliente: date | None = None
    primeira_gravada: date | None = None
    sem_data_motivo: str | None = None
    redespacho: bool = False


@dataclass(frozen=True)
class DataDevida:
    data: date | None
    fonte: str                 # CLIENTE | PRIMEIRA_GRAVADA | PRAZO_3DU | RECALCULADA | SEM_DATA
    tipo_atendimento: str      # GRANDE_SP | DIA_FIXO | REDESPACHO | RETIRADA | SEM_ENDERECO
    explicacao: str            # frase em portugues para a ficha
    teto_estourado: bool = False
    sem_data_motivo: str | None = None


def calcular(p: Pedido) -> DataDevida:
    dia_fixo = regra_dia_fixo_do_servico({"address": p.endereco}) is not None
    if p.sem_data_motivo == RETIRADA:
        tipo = "RETIRADA"
    elif not p.endereco.strip():
        tipo = "SEM_ENDERECO"
    elif dia_fixo:
        tipo = "REDESPACHO" if p.redespacho else "DIA_FIXO"
    else:
        tipo = "GRANDE_SP"
    entrada = f"{p.entrada_em:%d/%m}"

    def sem_data(motivo):
        return DataDevida(None, "SEM_DATA", tipo, f"{ROTULOS_SEM_DATA[motivo]} (entrada em {entrada})",
                          sem_data_motivo=motivo)

    if p.sem_data_motivo == RETIRADA:   # vence ate data marcada
        return sem_data(RETIRADA)
    if p.data_cliente:
        return DataDevida(p.data_cliente, "CLIENTE", tipo,
                          f"Data marcada pelo cliente (entrada em {entrada})")
    if p.sem_data_motivo:
        return sem_data(p.sem_data_motivo)
    if tipo == "SEM_ENDERECO":
        return sem_data(SEM_CADASTRO_NUCLEO)

    candidata = p.primeira_gravada or proximo_dia_de_rota(p.entrada_em, p.endereco, p.dias_cliente, p.corte)
    fonte = "PRIMEIRA_GRAVADA" if p.primeira_gravada else "RECALCULADA"
    origem = ("primeira data gravada" if p.primeira_gravada
              else "próximo dia de rota (corte, região e dias do cliente)")
    if dia_fixo:
        return DataDevida(candidata, fonte, tipo, f"Região com dia fixo: {origem}, entrada em {entrada}")

    prazo = somar_dias_uteis(p.entrada_em.date(), 3)
    if candidata > prazo:
        return DataDevida(candidata, fonte, tipo,
                          f"Passa do 3º dia útil depois da entrada ({entrada}): vale a {origem}",
                          teto_estourado=True)
    return DataDevida(prazo, "PRAZO_3DU", tipo, f"3º dia útil depois da entrada ({entrada})")

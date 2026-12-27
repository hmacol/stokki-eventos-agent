# -*- coding: utf-8 -*-
"""
Regra pura da situacao de um pedido (spec do agente de logistica, 6): no prazo,
em risco (perdeu um marco de horario), atrasado ou sem data. Sem banco, sem rede.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from regras.feriados import dia_util_anterior

NO_PRAZO, EM_RISCO, ATRASADO, SEM_DATA = "NO_PRAZO", "EM_RISCO", "ATRASADO", "SEM_DATA"
HORA_MARCO_STOKKI = time(16, 0)      # marco 1: dia util anterior a D
HORA_MARCO_PLANEJADO = time(22, 30)  # marco 2: vespera (dia corrido) de D
HORA_MARCO_ROTA = time(5, 30)        # marco 3: D (igual a vigia.regras.HORA_LIMITE_ROTA)
HORA_MARCO_INICIO = time(10, 0)      # marco 4: D


@dataclass(frozen=True)
class Fatos:
    data_vigente: date | None
    sem_data_rotulo: str | None = None
    em_espera: bool = False
    planejado_para: date | None = None       # menor data entre rascunho ativo e rota viva
    rota_enviada: bool = False
    rota_tem_motorista: bool = False
    rota_iniciada: bool = False
    insucesso_em: datetime | None = None
    insucesso_motivo: str | None = None
    vigia_vencido: bool = False
    vigia_motivo: str | None = None


@dataclass(frozen=True)
class Situacao:
    nivel: str
    marco: int | None
    motivo: str
    falta: str | None
    falta_ate: datetime | None


def classificar(f: Fatos, agora: datetime) -> Situacao:
    d = f.data_vigente
    if d is None:
        return Situacao(SEM_DATA, None, f.sem_data_rotulo or "sem data definida", None, None)

    prazos = {
        1: datetime.combine(dia_util_anterior(d), HORA_MARCO_STOKKI),
        2: datetime.combine(d - timedelta(days=1), HORA_MARCO_PLANEJADO),
        3: datetime.combine(d, HORA_MARCO_ROTA),
        4: datetime.combine(d, HORA_MARCO_INICIO),
        5: datetime.combine(d, time(23, 59)),   # entrega: fim do dia (so informa o prazo)
    }
    pendentes = []   # (marco, o que falta, motivo se o prazo passar), na ordem dos marcos
    if f.em_espera:
        pendentes.append((1, "liberar o pedido da espera",
                          f"ainda em espera depois das 16:00 de {prazos[1]:%d/%m}"))
    if f.planejado_para is None:
        pendentes.append((2, "entrar em rascunho ou rota", f"sem rota para {d:%d/%m}"))
    if not (f.rota_enviada and f.rota_tem_motorista):
        pendentes.append((3, "enviar a rota com motorista",
                          "rota enviada sem motorista" if f.rota_enviada else "rota ainda não enviada"))
    if not f.rota_iniciada:
        pendentes.append((4, "o motorista iniciar a rota", "rota ainda não iniciada"))

    marco_atual, falta_atual = pendentes[0][:2] if pendentes else (5, "entregar o pedido")

    def proximo_prazo(a_partir_de: int) -> datetime:
        return next((p for n, p in prazos.items() if n >= a_partir_de and p > agora), prazos[5])

    insucesso = ""
    if f.insucesso_em:
        insucesso = f"insucesso em {f.insucesso_em:%d/%m}"
        if f.insucesso_motivo:
            insucesso += f": {f.insucesso_motivo}"

    atraso = None
    if agora.date() > d:
        atraso = f"data devida {d:%d/%m} passou sem entrega"
    elif f.planejado_para and f.planejado_para > d:
        atraso = f"planejado para {f.planejado_para:%d/%m}, depois da data devida"
    if atraso:
        return Situacao(ATRASADO, None, f"{atraso}; {insucesso}" if insucesso else atraso, falta_atual, None)

    # O insucesso ja empurrou a data vigente: sem este bloco o pedido voltaria a "no prazo" sem ninguem
    # ter planejado a nova tentativa.
    if insucesso and f.planejado_para is None:
        return Situacao(EM_RISCO, 5, f"{insucesso}, sem reentrega planejada", f"entrar em rota de {d:%d/%m}",
                        proximo_prazo(2))

    for marco, falta, motivo in pendentes:
        if agora >= prazos[marco]:
            return Situacao(EM_RISCO, marco, motivo, falta, proximo_prazo(marco + 1))

    if f.vigia_vencido:
        return Situacao(EM_RISCO, None, f.vigia_motivo or "pendência apontada pelo vigia", falta_atual,
                        prazos[marco_atual])
    return Situacao(NO_PRAZO, None, "dentro do prazo", falta_atual, prazos[marco_atual])

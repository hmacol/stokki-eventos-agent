# -*- coding: utf-8 -*-
"""
Regra pura da cobranca interna (desenho da etapa 2, 5.3): quais cobrancas estao
devidas agora, quem entra em cada uma e o texto pro grupo da equipe. Sem banco,
sem rede. marco None = a cobranca diaria (atrasados e risco sem marco).
"""
import re
from datetime import date, datetime, time, timedelta

from agente_logistica import situacao
from regras.feriados import dia_util_anterior, eh_dia_util

JANELA = timedelta(hours=2)
MAX_PEDIDOS = 8
MAX_NOME = 30
HORA_DIARIA = time(8, 0)
# 10+ digitos separados so por espaco . - / ( ): CPF, CNPJ ou telefone, com ou sem pontuacao
_DOCUMENTO_OU_TELEFONE = re.compile(r"\(?\d(?:[\s().\-/]*\d){9,}\)?")
_HORAS_MARCO = {1: situacao.HORA_MARCO_STOKKI, 2: situacao.HORA_MARCO_PLANEJADO,
                3: situacao.HORA_MARCO_ROTA, 4: situacao.HORA_MARCO_INICIO}


def devidas(agora: datetime, feitas: set[str]) -> list[tuple[str, int | None, date]]:
    """[(chave, marco, dia)] das cobrancas dentro da janela e fora de `feitas`."""
    hoje = agora.date()
    saida = []
    for marco, hora in _HORAS_MARCO.items():
        for dia in (hoje, hoje - timedelta(days=1)):   # 22h30 + janela passa da meia-noite
            inicio = datetime.combine(dia, hora)
            if inicio <= agora < inicio + JANELA:
                saida.append((f"MARCO{marco}:{dia}", marco, dia))
    inicio = datetime.combine(hoje, HORA_DIARIA)
    if eh_dia_util(hoje) and inicio <= agora < inicio + JANELA:
        saida.append((f"DIARIA:{hoje}", None, hoje))
    return [item for item in saida if item[0] not in feitas]


def _entra(caso: dict, marco: int | None, dia: date) -> bool:
    nivel, perdido = caso["situacao"], caso["marco"]
    if marco is None:
        return nivel == situacao.ATRASADO or (nivel == situacao.EM_RISCO and perdido is None)
    if nivel != situacao.EM_RISCO:
        return False
    devida = date.fromisoformat(caso["data_vigente"])
    if marco == 1:
        return perdido == 1 and dia_util_anterior(devida) == dia
    if marco == 2:
        return devida == dia + timedelta(days=1) and not caso["planejado_para"]
    if marco == 3:
        return devida == dia and perdido in (1, 2, 3, 5)
    return devida == dia and perdido == 4


def selecionar(casos: list[dict], marco: int | None, dia: date, hoje: date,
               aguardando: frozenset[str] = frozenset()) -> tuple[list[dict], int]:
    """(pedidos na ordem da mensagem, quantos ficaram de fora por estar em `aguardando`)."""
    entram = [c for c in casos
              if not (c["ciente_ate"] and date.fromisoformat(c["ciente_ate"]) >= hoje)
              and _entra(c, marco, dia)]
    pedidos = [c for c in entram if c["codigo_base"] not in aguardando]
    pedidos.sort(key=lambda c: (not c["sensivel"], c["data_vigente"], c["codigo_base"]))
    return pedidos, len(entram) - len(pedidos)


def _nome(bruto: str | None) -> str:
    """Nome sem CPF/CNPJ/telefone embutido no cadastro, cortado; "" se nao sobrar nada."""
    nome, removidos = _DOCUMENTO_OU_TELEFONE.subn(" ", bruto or "")
    nome = " ".join(nome.split())
    if removidos:   # so entao: "Ltda." e "(Centro)" sem documento ficam como estao
        nome = nome.strip(" -/.,")
        if nome.count("(") != nome.count(")"):
            nome = nome.strip(" -/.,()")
    return nome[:MAX_NOME].rstrip()


def texto(marco: int | None, dia: date, pedidos: list[dict], n_aguardando: int,
          agora: datetime, url_painel: str) -> str:
    n = len(pedidos)
    nome = "pedido" if n == 1 else "pedidos"
    # data devida cobrada: no marco 2 e a do dia seguinte ao marco
    alvo = dia + timedelta(days=1) if marco == 2 else dia
    quando = "hoje" if alvo == agora.date() else "amanhã"   # o marco 2 pode rodar depois da meia-noite
    frase = {
        1: f"{nome} ainda em espera na Stokki",
        2: f"{nome} de {quando} ({alvo:%d/%m}) ainda fora de rota",
        3: f"{nome} de hoje ({alvo:%d/%m}) sem rota enviada com motorista",
        4: f"{nome} de hoje ({alvo:%d/%m}) com rota ainda não iniciada",
        None: ("pedido atrasado" if n == 1 else "pedidos atrasados") + " ou com pendência",
    }[marco]
    linhas = [f"@Logística {agora:%Hh%M} · {n} {frase}"]

    for p in pedidos[:MAX_PEDIDOS]:
        linha = "★ " if p["sensivel"] else ""
        linha += f"{p['codigo_ativo'] or p['codigo_base']} "
        linha += _nome(p["destinatario_nome"]) or "Destinatário não informado"
        embarcador = _nome(p["embarcador_nome"])
        if embarcador:
            linha += f" ({embarcador})"
        if marco in (1, None):
            linha += f" · devida {date.fromisoformat(p['data_vigente']):%d/%m}"
        linhas.append(linha)

    if n > MAX_PEDIDOS:
        # a diaria mistura atrasados e em risco: a lista padrao da tela ja mostra os dois
        consulta = "" if marco is None else "?situacao=EM_RISCO"
        if marco not in (1, None):
            consulta += f"&data={alvo.isoformat()}"
        linhas.append(f"e mais {n - MAX_PEDIDOS} · {url_painel}/entregas-na-data{consulta}")
    if n_aguardando > 0:
        linhas.append(f"{n_aguardando} aguardando resposta do embarcador")
    return "\n".join(linhas)

# -*- coding: utf-8 -*-
"""
tempos_assistente.py

O relogio do assistente de WhatsApp (spec secao 7): quando o embarcador e cobrado e quando o
motorista pode ser liberado sem resposta. Quem decide e o codigo, nao a IA. Funcoes puras: sem
banco, rede nem config. Os minutos contam do primeiro aviso que saiu de verdade.
"""
from datetime import datetime, timedelta

SITUACOES = ("FILA_DESCARGA", "NOTA_SEM_PEDIDO", "OUTRA")
RELOGIOS = ("PADRAO", "FILA_N3", "FILA_N4", "FILA_PROVISORIO", "NOTA_SEM_PEDIDO", "ULTIMA_PARADA")
MIN_COBRANCAS = (7, 14)
MIN_SEM_RESPOSTA = 21
MIN_FILA = {"FILA_N3": 30, "FILA_N4": 60}
# Tempos da conversa (Hugo, 28/12/2026), fora do relogio do embarcador:
MIN_COBRANCAS_TRATATIVAS = (15, 30)   # pergunta sem resposta no Tratativas: quando perguntar de novo
MIN_SILENCIO_EQUIPE = 5               # a equipe escreveu no grupo: mensagem nova so acorda o agente depois desse silencio
MIN_SEM_MENSAGEM = 60                 # caso sem mensagem de ninguem e sem nada agendado: encerra
# So nestes o silencio do embarcador libera o motorista; nos outros decide a equipe (ou so a fila anda).
_LIBERAM = ("PADRAO", "NOTA_SEM_PEDIDO")


def relogio_do_caso(situacao: str, nivel: int | None, provisorio: bool, ultima_parada: bool) -> str:
    if situacao not in SITUACOES:
        raise ValueError(f"situacao desconhecida: {situacao!r}")
    if situacao == "FILA_DESCARGA":
        if nivel in (3, 4):
            return f"FILA_N{int(nivel)}"      # o banco pode devolver 3.0
        if provisorio or nivel not in (1, 2):  # sem nivel confirmado nao libera sozinho
            return "FILA_PROVISORIO"
    if situacao == "NOTA_SEM_PEDIDO":   # regra 8 do Hugo: vale mesmo na ultima parada
        return "NOTA_SEM_PEDIDO"
    return "ULTIMA_PARADA" if ultima_parada else "PADRAO"


def proximo_passo(relogio: str, primeiro_aviso: datetime, cobrancas: int, ultima_cobranca: datetime | None,
                  aguardar_ate: datetime | None, agora: datetime) -> dict:
    """{"acao": NADA | COBRAR | LIBERAR | PEDIR_EQUIPE, "quando": datetime}. `quando` e o instante em
    que a acao devolvida e devida; em NADA, o do proximo passo (para agendar o lembrete).
    `aguardar_ate` vencido sempre cobra: quem cobrou tem de limpa-lo e recomecar o relogio."""
    if relogio not in RELOGIOS:
        raise ValueError(f"relogio desconhecido: {relogio!r}")
    if aguardar_ate and relogio != "NOTA_SEM_PEDIDO":
        return {"acao": "NADA" if agora < aguardar_ate else "COBRAR", "quando": aguardar_ate}
    if relogio in MIN_FILA:
        acao = "COBRAR"
        quando = (ultima_cobranca or primeiro_aviso) + timedelta(minutes=MIN_FILA[relogio])
    else:
        if cobrancas < len(MIN_COBRANCAS):
            acao, minutos = "COBRAR", MIN_COBRANCAS[cobrancas]
        else:
            acao, minutos = "LIBERAR" if relogio in _LIBERAM else "PEDIR_EQUIPE", MIN_SEM_RESPOSTA
        quando = primeiro_aviso + timedelta(minutes=minutos)
        if ultima_cobranca:     # rodada atrasada nao encavala: 7 min depois da cobranca anterior
            quando = max(quando, ultima_cobranca + timedelta(minutes=MIN_COBRANCAS[0]))
    return {"acao": "NADA" if agora < quando else acao, "quando": quando}


def pode_liberar_sem_resposta(relogio: str, primeiro_aviso: datetime | None, cobrancas: int,
                              agora: datetime, *, ultima_cobranca: datetime | None,
                              aguardar_ate: datetime | None) -> tuple[bool, str]:
    """(pode, motivo quando nao pode). So pode quando `proximo_passo`, com os mesmos dados, manda LIBERAR."""
    if relogio in MIN_FILA:
        return False, f"fila de nivel {relogio[-1]} nao libera pelo tempo"
    if relogio == "FILA_PROVISORIO":
        return False, "fila com nivel provisorio do destinatario: a decisao e da equipe"
    if relogio == "ULTIMA_PARADA":
        return False, "ultima parada da rota: a decisao e da equipe"
    if relogio not in _LIBERAM:
        return False, f"relogio desconhecido: {relogio}"
    if primeiro_aviso is None:
        return False, "o aviso ao embarcador ainda nao saiu"
    if cobrancas < len(MIN_COBRANCAS):
        return False, f"falta cobranca: sairam {cobrancas} de {len(MIN_COBRANCAS)}"
    passo = proximo_passo(relogio, primeiro_aviso, cobrancas, ultima_cobranca, aguardar_ate, agora)
    if passo["acao"] == "LIBERAR":
        return True, ""
    if aguardar_ate and relogio != "NOTA_SEM_PEDIDO":
        if agora < aguardar_ate:
            return False, "o embarcador pediu para aguardar e o prazo ainda nao venceu"
        return False, "o prazo que o embarcador pediu para aguardar venceu: falta cobrar de novo"
    if agora < primeiro_aviso + timedelta(minutes=MIN_SEM_RESPOSTA):
        return False, f"ainda nao passaram {MIN_SEM_RESPOSTA} minutos do primeiro aviso"
    return False, f"a ultima cobranca saiu ha menos de {MIN_COBRANCAS[0]} minutos"

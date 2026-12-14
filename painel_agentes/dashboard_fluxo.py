# -*- coding: utf-8 -*-
"""
painel_agentes/dashboard_fluxo.py

Dashboard do fluxo (tela /fluxo, 14/12): quantos pedidos estão em cada etapa agora e quantos foram
entregues em até 3 dias. SÓ LEITURA do dados.db -- nunca chama a Stokki (a sessão é compartilhada e
login concorrente derruba a outra).

Fontes:
  entrada   wms_recebimentos (estado ESPERADO = ainda não endereçado) + wms_conferencia_rascunho
            (conferência de recebimento em andamento no nosso WMS; a Stokki não tem essa etapa).
  saída     vigia_stokki_abertos, o retrato que o pipeline grava (nucleo/prontidao_stokki.py usa o mesmo).
  prazo     nucleo_servicos (concluido_em) + nucleo_pedidos (criado_em), pedidos finalizados no período.

Regras do prazo (Hugo, 14/12): conta de criado_em até concluido_em, dias corridos, limite 3 dias.
Ficam FORA os pedidos agendados e os de dia fixo. Pela regra de roteirizacao/registro_dia_fixo.py, data sem
linha AUTOMATICO em agendamentos_origem é data do cliente (agendado); linha EQUIPE ou DIA_FIXO também sai.
Também saem quem tem resposta de agendamento (agendamentos_pedido RESPONDIDO) e região de dia fixo na Stokki
(wms_pedidos.regiao_dia_fixo). Reentrega (-R) e coleta (-C) não entram: não são o 1º ciclo do pedido.
Total = elegíveis finalizados (ENTREGUE ou INSUCESSO) no período; % = entregues em até 3 dias / total.
"""
import sqlite3

LIMITE_DIAS = 3
PERIODOS = (7, 30, 90)

# status_stokki do retrato -> chave da tela
_SAIDA = {
    "Open": "aberto",
    "Separating": "separacao",
    "Ready to Pack": "conferencia",
    "On hold": "espera",
    "Em espera": "espera",
}

_SQL_ENTRADA = """
SELECT
  SUM(r.situacao IN ('Em trânsito', 'Aguardando recebimento')) AS aguardados,
  SUM(r.situacao = 'Recebimento iniciado' AND c.recebimento_id IS NULL) AS em_recebimento,
  SUM(c.recebimento_id IS NOT NULL) AS em_conferencia
FROM wms_recebimentos r
LEFT JOIN (SELECT DISTINCT recebimento_id FROM wms_conferencia_rascunho) c ON c.recebimento_id = r.id
WHERE r.estado = 'ESPERADO'
"""

# Elegível = tem linha AUTOMATICO e nenhuma EQUIPE/DIA_FIXO, sem resposta de agendamento, sem dia fixo da região.
_SQL_PRAZO = """
SELECT
  COUNT(*) AS total,
  SUM(s.status = 'ENTREGUE' AND julianday(s.concluido_em) - julianday(p.criado_em) <= :limite) AS no_prazo
FROM nucleo_servicos s
JOIN nucleo_pedidos p ON p.codigo = s.codigo
WHERE s.status IN ('ENTREGUE', 'INSUCESSO')
  AND s.excluido_em IS NULL
  AND s.concluido_em >= date('now', 'localtime', :janela)
  AND s.codigo NOT LIKE '%-R%' AND s.codigo NOT LIKE '%-C%'
  AND EXISTS (SELECT 1 FROM agendamentos_origem o WHERE o.codigo = s.codigo AND o.origem = 'AUTOMATICO')
  AND NOT EXISTS (SELECT 1 FROM agendamentos_origem o WHERE o.codigo = s.codigo AND o.origem IN ('EQUIPE', 'DIA_FIXO'))
  AND NOT EXISTS (SELECT 1 FROM agendamentos_pedido a WHERE a.pedido = s.codigo AND a.status = 'RESPONDIDO')
  AND NOT EXISTS (SELECT 1 FROM wms_pedidos w WHERE w.codigo_ps = s.codigo AND w.regiao_dia_fixo <> '')
"""


def periodo_valido(dias) -> int:
    try:
        dias = int(dias)
    except (TypeError, ValueError):
        return 30
    return dias if dias in PERIODOS else 30


def calcular(conn: sqlite3.Connection, dias: int = 30) -> dict:
    dias = periodo_valido(dias)

    e = conn.execute(_SQL_ENTRADA).fetchone()
    entrada = {"aguardados": e[0] or 0, "em_recebimento": e[1] or 0, "em_conferencia": e[2] or 0}

    saida = {"aberto": 0, "separacao": 0, "conferencia": 0, "espera": 0}
    for status, qtd in conn.execute(
            "SELECT status_stokki, COUNT(*) FROM vigia_stokki_abertos WHERE ausencias = 0 GROUP BY 1"):
        chave = _SAIDA.get(status)
        if chave:
            saida[chave] += qtd
    retrato_em = conn.execute("SELECT MAX(ultima_vez_em) FROM vigia_stokki_abertos").fetchone()[0]

    total, no_prazo = conn.execute(_SQL_PRAZO, {"limite": LIMITE_DIAS, "janela": f"-{dias} days"}).fetchone()
    total, no_prazo = total or 0, no_prazo or 0
    pct = round(no_prazo * 100 / total, 1) if total else None

    return {"entrada": entrada, "saida": saida, "retrato_em": retrato_em, "dias": dias,
            "prazo": {"no_prazo": no_prazo, "total": total, "pct": pct}}

# -*- coding: utf-8 -*-
"""
regras_assistente.py

Texto de regras do agente do assistente de WhatsApp (27/12/2026): o conteudo inicial e o anexo A do
desenho; cada edicao vira uma linha nova em assistente_regras (historico) e vale a ultima. NAO usa IA
e NAO envia nada. Quem grava comita: nao chamar com transacao aberta.
"""
from datetime import datetime

from nucleo import espera_cliente as ec

# Anexo A de docs/superpowers/specs/2026-12-26-assistente-whatsapp-agente-autonomo-design.md, sem resumir; so a regra 13 e o
# paragrafo de aplicacao da regra 7 foram reescritos para o agente (27/12).
# Uma linha por regra (a "\" no fim junta a linha seguinte). Entre aspas, as palavras do Hugo.
REGRAS_INICIAIS = """\
1. Cobrança: nenhuma mensagem ao embarcador fala em cobrança de reentrega.
2. "Pode voltar com a mercadoria" dito pelo embarcador vale da primeira vez, como decisão final.
3. Portaria ou recepção: "Portaria ou recepção que receber pode entregar, porém comunicar \
embarcador na mesma hora com nome de quem recebeu e horário."
4. Vizinho: "NUNCA DEIXAR COM VIZINHO."
5. Parcial por falta de peso: "SEMPRE CONSULTA CLIENTE." Vale também para avaria pequena e \
validade curta ("Sim").
6. Fila de descarga: "Clientes nivel 3 e 4 sempre vão demorar mais. Podemos por regra, cobrar o \
embarcador a cada 30 minutos no nível 3 e a cada 1 hora no caso do nivel 4. Mesmo não tendo \
resposta nesses casos precisamos aguardar."
7. Local fechado que abre mais tarde: "Conversar com motorista e entender a viabilidade de \
retornar um pouco mais tarde, caso seja viável podemos seguir assim e avisar embarcador, caso não \
seja viavel podemos retornar com pedido para a base. Informar embarcador de qualquer forma."
8. Nota sem número de pedido, recusada: "Consulta embarcador e verifica se resolução será rápida, \
caso comece a demorar demais (Mais de 21 minutos), informar que não conseguimos mais aguardar e que \
vamos colocar o pedido como reentrega para o cliente poder providenciar com tranquilidade o novo \
documento."
9. Baixa: pedido que não foi carregado baixa como "Não coletado". Recusa por falta de agendamento \
baixa como "Sem agendamento", motivo que já existe.
10. Volta ao galpão: "Sempre informar ao motorista que o galpão fecha as 18h para devoluções, \
então para ficarem atentos para não passarem esse horário. Caso aconteça, me avisar diretamente." \
O aviso vai pelo Tratativas.
11. Mudar a ordem das entregas: pode quando o motorista avisa antes e a rota não tem prioridade \
nem agendamento.
12. Boleto: "podemos verificar no sistema se temos disponível o boleto para enviar ao cliente, \
caso precise de alguma alteração o proprio agente pode informar o embarcador da situação. \
Geralmente clientes pedem o envio dos boletos para um e-mail do cliente. podemos seguir com o \
envio do boleto diretamente para o cliente. sempre mantem em cópia entregas@freshlogbr.com."
13. Descarga: lançada pelo agente no financeiro quando essa ferramenta existir (etapa 2 do projeto; \
enquanto não existe, avisar o Tratativas); o resto de dinheiro, consultar a Quécia.
14. Demanda do embarcador: responder pelo sistema; "Caso não saiba a resposta, perguntar ao \
tratativas. Demandas para a equipe operacional, incluir como DEMANDAS."
15. Rota de amanhã: as rotas ficam visíveis à meia-noite; antes disso a resposta é essa, nunca \
"você não tem rota". (fato do sistema)

Como aplicar a regra 7 (leitura de quem montou o assistente, a confirmar com o Hugo): "retornar com \
pedido para a base" é o agente orientar o motorista a registrar a não entrega e seguir a rota, com o \
pedido voltando à base no fim dela. Ele faz isso sozinho, sem esperar a resposta do embarcador, que \
é só informado. Se o local for a última parada da rota, quem decide o retorno é a equipe: o agente \
avisa o Tratativas e orienta o motorista a aguardar.
"""


def garantir_tabela(conn) -> None:
    """So comita quando nao ha transacao aberta por quem chamou."""
    em_transacao = conn.in_transaction
    conn.execute("CREATE TABLE IF NOT EXISTS assistente_regras (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "texto TEXT NOT NULL, usuario TEXT NOT NULL, criado_em TEXT NOT NULL)")
    if not em_transacao:
        conn.commit()


def texto_atual(conn) -> str:
    """Ultimo texto salvo; REGRAS_INICIAIS enquanto ninguem salvou."""
    garantir_tabela(conn)
    r = conn.execute("SELECT texto FROM assistente_regras ORDER BY id DESC LIMIT 1").fetchone()
    return r[0] if r else REGRAS_INICIAIS


def salvar(conn, texto: str, usuario: str, agora: datetime) -> int:
    if not (texto or "").strip():
        raise ValueError("texto de regras vazio")
    garantir_tabela(conn)
    cur = conn.execute("INSERT INTO assistente_regras (texto, usuario, criado_em) VALUES (?,?,?)",
                       (texto, usuario, ec._txt(agora)))
    conn.commit()
    return cur.lastrowid


def historico(conn, limite: int = 20) -> list[dict]:
    """Do mais novo para o mais antigo."""
    garantir_tabela(conn)
    colunas = ("id", "texto", "usuario", "criado_em")
    return [dict(zip(colunas, r)) for r in conn.execute(
        f"SELECT {', '.join(colunas)} FROM assistente_regras ORDER BY id DESC LIMIT ?", (limite,)).fetchall()]

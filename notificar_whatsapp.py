# -*- coding: utf-8 -*-
"""
notificar_whatsapp.py

Aviso curto no grupo interno de WhatsApp para notificacoes que ja saem
por e-mail (pedido do Hugo, 28/09/2026). O e-mail continua sendo o
registro completo; aqui vai so o essencial: contagens e nome da rotina,
NUNCA nome de cliente, endereco, NF ou log.

Excecao (pedido do Hugo, 29/09/2026): o aviso de insucesso de entrega
leva codigo do pedido, destinatario, remetente e motivo. Endereco e NF
continuam de fora.

Quatro origens chamam este modulo, sempre DEPOIS do e-mail:
    notificar_execucao_agente.notificar_execucao  -> avisar_execucao
    alertar_falha_job.main                        -> avisar_falha_job
    verificar_entregues_nao_expedidos.main        -> avisar_nao_expedidos
    expedir_pedidos.main                          -> avisar_insucessos

Quinta origem (pedido do Hugo, 29/09/2026), em grupo SEPARADO: chamado do
atendimento que passou a depender de gente, com o link da tela. Leva so o
nome do embarcador.
    portal_cliente/chamados.whatsapp_para_atendimento -> avisar_chamado

Sexta origem (pedido do Hugo, 28/10/2026), em grupo SEPARADO so com ele:
o resumo diario do Gmail que a rotina na nuvem escreve as 07h. Excecao ao
limite de 200 caracteres (decisao dele): vai o resumo inteiro.
    resumo_email_whatsapp.py -> avisar_resumo_email

Setima origem (pedido do Hugo, 28/10/2026), no grupo ALERTA LOGISTICA:
rotas de dias anteriores com pedido sem baixa (o job das 15h45 so avisa,
nao devolve mais ao pool). Leva numero da rota, data, motorista e contagem.
    roteirizacao/cancelar_rotas_sem_motorista.main -> avisar_rotas_sem_baixa

Origem PARA FORA da empresa (pedido do Hugo, 29/09/2026): o embarcador que
ficou 10 min sem responder a equipe recebe o aviso no numero que ele mesmo
cadastrou no portal. Destino individual (<numero>@c.us), teto proprio
(clientes.teto_diario), sem janela de repeticao (a rotina garante uma
tentativa por mensagem da equipe) e consulta de numero antes de enviar.
    avisar_cliente_sem_resposta.py -> avisar_cliente_sem_resposta

Mesma origem de cliente (Hugo, 03/10/2026, dias fixos v2): pedido com data
fora do dia de visita da regiao virou envio dedicado. Um aviso por pedido
(quem garante e roteirizacao/registro_dia_fixo.py), mesmo teto e mesmo
forcar_destino dos clientes.
    roteirizacao/notificar_fora_dia_fixo.py -> avisar_cliente_fora_dia_fixo

Origem PARA FORA, motorista (cadastro pelo link publico): aviso no grupo
(origem "cadastro_motorista", chamada via despachar com texto_cadastro_link
e texto_cadastro_link_concluido) e boas-vindas individuais ao motorista novo,
com teto proprio (motoristas.teto_diario) e piloto em
cadastro_motorista_link.forcar_destino_whatsapp (vazio = envio real; ausente =
vale clientes.forcar_destino, e sem ele nao manda).
    avisar_motorista_boas_vindas

Assistente do WhatsApp (Hugo, 25/12/2026): mensagens a motorista e embarcador que
nao sao de uma espera, origem "assistente_whatsapp" com teto proprio
(assistente_whatsapp.teto_diario). Mesma trava da espera no cliente; os grupos de
assistente_whatsapp.grupos_piloto recebem no proprio grupo (so com a chave do assistente ligada).
    avisar_assistente

Pedido de pagamento pontual (Hugo, 18/11/2026), grupo FINANCEIRO + LOGÍSTICA:
origem "pagamento_pontual" com teto proprio (pagamentos_pontuais.teto_diario).
Trava e destino ficam em painel_agentes/pagamentos_pontuais.py.

Agente de Logistica (etapa 2A), grupo Tratativas: cobranca dos pedidos em risco,
origem "agente_logistica" com teto proprio (agente_logistica.teto_whatsapp_dia).
Excecao ao limite de 200 caracteres (decisao do Hugo de 25/12 sobre o apoio da
Quecia): a lista vai inteira.
    agente_logistica/mensagens.entregar -> despachar

O numero que envia e o do proprio Hugo, por um gateway nao-oficial
(integracao_openwa.py). Por isso: desligado por padrao, teto diario,
intervalo minimo, sem repeticao e SEM reenvio automatico (licao do erro
463 em 27/08: insistir piora).

Falha aqui NUNCA derruba a rotina que chamou.

config.yaml:
    whatsapp_notificacoes:
      ativo: false
      base_url: "http://127.0.0.1:2785/api"
      api_key: "..."
      sessao: "..."
      grupo_id: "...@g.us"
      grupo_atendimento_id: "...@g.us"   # grupo dos avisos de chamado
      grupo_logistica_id: "...@g.us"     # ALERTA LOGISTICA: rotas sem baixa (cancelar_rotas_sem_motorista.py)
      grupo_cancelados_id: "...@g.us"    # "PEDIDOS CANCELADOS": onde guardar a caixa devolvida ao estoque
                                         # (avisar_devolucao_galpao; sem ele o aviso nao sai, so o log)
      grupo_resumo_email_id: "...@g.us"  # resumo diario do Gmail (resumo_email_whatsapp.py)
      avisar_chamados: true              # desliga so o aviso de chamado
      sempre_avisar: [cancelar_rotas_sem_motorista, executar_tudo, criar_rotas_diarias]
      teto_diario: 20
      intervalo_min_seg: 20
      janela_repeticao_min: 120
      falhas_para_alerta: 3
      pausa_canal_min: 60        # descanso depois de N falhas seguidas
      clientes:                  # aviso ao embarcador (avisar_cliente_sem_resposta.py)
        ativo: false
        minutos: 10
        dias_max: 3
        teto_diario: 30
        forcar_destino: ""       # numero do Hugo enquanto for piloto; vazio = envio real
      motoristas:                # boas-vindas ao motorista novo (avisar_motorista_boas_vindas)
        teto_diario: 20
    cadastro_motorista_link:
      forcar_destino_whatsapp: ""  # numero do Hugo enquanto for piloto; vazio = envio real;
                                   # ausente = vale clientes.forcar_destino (sem ele: nao manda)
      atendimento_whatsapp: ""     # numero do Atendimento: recebe o pedido de criar o grupo do
                                   # motorista novo (avisar_atendimento_pedido_grupo); vazio = nao manda
"""
import hashlib
import logging
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import chaves_sistema
import integracao_openwa

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).resolve().parent / "dados" / "dados.db"
MAX_DETALHE = 200
MAX_MENSAGEM = 200
MAX_ETAPAS_ERRO = 3
MAX_INSUCESSOS = 10
MAX_RESUMO_EMAIL = 1500
ORIGEM_CLIENTE = "cliente_sem_resposta"
# copias de piloto da tela de Notificacoes: nao contam como recebido pelo cliente, nem no teto dos
# clientes, nem no teto interno (alertas de falha); tem teto proprio (clientes.teto_piloto)
ORIGEM_CLIENTE_PILOTO = "cliente_sem_resposta_piloto"
ORIGEM_CADASTRO_PILOTO = "cliente_cadastro_piloto"
ORIGEM_TRANSPORTADORA_PILOTO = "cliente_transportadora_piloto"
ORIGEM_FORA_DIA_FIXO_PILOTO = "cliente_fora_dia_fixo_piloto"
# boas-vindas ao motorista novo (cadastro pelo link): mensagem individual, teto proprio
# (motoristas.teto_diario); nao consome o teto interno nem o dos clientes
ORIGEM_MOTORISTA = "motorista_boas_vindas"
# link de atualizacao cadastral no grupo do motorista: teto proprio
# (atualizacao_motoristas.teto_diario, padrao 15); a copia de piloto (so pro numero do
# Hugo) conta num balde a parte pra nao gastar o teto do envio real
ORIGEM_MOTORISTA_ATUALIZACAO = "motorista_atualizacao"
ORIGEM_MOTORISTA_ATUALIZACAO_PILOTO = "motorista_atualizacao_piloto"
ORIGENS_ATUALIZACAO = (ORIGEM_MOTORISTA_ATUALIZACAO, ORIGEM_MOTORISTA_ATUALIZACAO_PILOTO)
TETO_ATUALIZACAO_PADRAO = 15
# aviso/cobranca de espera do motorista no cliente (grupo do embarcador, do motorista e da logistica):
# teto proprio (espera_cliente.teto_diario, padrao 150); a copia de piloto conta no mesmo balde de 150/dia
ORIGEM_ESPERA = "espera_cliente"
ORIGEM_ESPERA_PILOTO = "espera_cliente_piloto"
ORIGENS_ESPERA = (ORIGEM_ESPERA, ORIGEM_ESPERA_PILOTO)
TETO_ESPERA_PADRAO = 150
# mensagens do assistente do WhatsApp que nao sao de uma espera: teto proprio (assistente_whatsapp.teto_diario)
ORIGEM_ASSISTENTE = "assistente_whatsapp"
TETO_ASSISTENTE_PADRAO = 150
# Avisos de rota/chat ao motorista que usa o app pelo navegador (PWA, iPhone): origem e teto PROPRIOS
# (rota nova nao pode ficar sem aviso porque a campanha de atualizacao gastou a cota). Trava:
# avisos_app_motoristas.forcar_destino_whatsapp (ausente = desligado, numero = piloto, "" = real).
ORIGEM_AVISO_APP = "motorista_aviso_app"
ORIGEM_AVISO_APP_PILOTO = "motorista_aviso_app_piloto"
ORIGENS_AVISO_APP = (ORIGEM_AVISO_APP, ORIGEM_AVISO_APP_PILOTO)
TETO_AVISO_APP_PADRAO = 40
ORIGENS_PILOTO = (ORIGEM_CLIENTE_PILOTO, ORIGEM_CADASTRO_PILOTO, ORIGEM_TRANSPORTADORA_PILOTO,
                  ORIGEM_FORA_DIA_FIXO_PILOTO)
TETO_PILOTO_PADRAO = 20
TETO_CLIENTES_PADRAO = 30
TETO_MOTORISTAS_PADRAO = 20
# pedido de pagamento pontual ao grupo FINANCEIRO + LOGÍSTICA (painel_agentes/pagamentos_pontuais.py):
# teto proprio (pagamentos_pontuais.teto_diario, chave de topo), nao gasta o dos alertas
ORIGEM_PAGAMENTO = "pagamento_pontual"
TETO_PAGAMENTO_PADRAO = 30
# rota ofertada, mensagem particular ao motorista (nucleo/ofertas_rota_enviada.py, Hugo 21/11):
# teto proprio (api_motorista.rota_sem_aceite.teto_mensagens), nao gasta o dos outros avisos
ORIGEM_OFERTA_MOTORISTA = "oferta_rota_motorista"
TETO_OFERTA_MOTORISTA_PADRAO = 60
# comunicado de rota confirmada ao motorista que pegou a oferta (nucleo/escolha_oferta.py; Hugo, 24/12):
# teto proprio (api_motorista.rota_confirmada.teto_diario), pra rota nova avisada a todos nao gastar a cota dele
ORIGEM_ROTA_CONFIRMADA = "rota_confirmada_motorista"
TETO_ROTA_CONFIRMADA_PADRAO = 60
# informativo da escala do dia seguinte, enviado pelo botao do /planejamento: teto proprio
# (escala_motoristas.teto_diario), nao gasta o dos outros avisos
ORIGEM_ESCALA_MOTORISTA = "escala_motorista"
TETO_ESCALA_MOTORISTA_PADRAO = 60
# Rota ofertada divulgada em grupos de motoristas de fora (Hugo, 24/12; nucleo/divulgacao_rota.py):
# teto proprio (api_motorista.divulgacao_rotas.teto_grupos), pra nao gastar a cota dos alertas internos.
ORIGEM_DIVULGACAO_ROTA = "divulgacao_rota"
TETO_DIVULGACAO_ROTA_PADRAO = 30
# cobranca do Agente de Logistica no grupo Tratativas (agente_logistica/mensagens.py):
# teto proprio (agente_logistica.teto_whatsapp_dia), nao gasta o dos alertas
ORIGEM_AGENTE_LOGISTICA = "agente_logistica"
TETO_AGENTE_LOGISTICA_PADRAO = 12

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notificacoes_whatsapp (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    criado_em    TEXT NOT NULL,
    origem       TEXT NOT NULL,
    tipo         TEXT NOT NULL,
    assinatura   TEXT,
    situacao     TEXT NOT NULL,
    motivo       TEXT,
    id_mensagem  TEXT
)"""


# --- Texto --------------------------------------------------------------------

def _uma_linha(texto, limite: int = MAX_DETALHE) -> str:
    """Uma linha so, sem os caracteres de formatacao do WhatsApp, cortada."""
    limpo = re.sub(r"[*_~`]", "", str(texto or ""))
    limpo = re.sub(r"\s+", " ", limpo).strip()
    return limpo if len(limpo) <= limite else limpo[:limite - 1].rstrip() + "…"


def _plural(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


# Linguagem do grupo (pedido do Hugo, 29/09/2026): quem le nao e tecnico.
# Nada de nome de unit, codigo de saida ou excecao crua; isso fica no e-mail.
# A mensagem INTEIRA cabe em MAX_MENSAGEM caracteres, sem cortar no meio.
# Excecao decidida pelo Hugo: o aviso de insucesso, que lista os pedidos.
RODAPE_EMAIL = "Detalhes no e-mail."

NOMES_SIMPLES = {
    "Pipeline": "Importação de pedidos",
    "Execução completa": "Rotina de pedidos",
    "Agente Stokki Eventos": "Rotina automática",
}

MOTIVOS_SIMPLES = [
    (r"timeout|timed out|tempo esgotado", "o sistema demorou a responder"),
    (r"(?:http|status|erro|error|code|c[oó]digo)\W*40[13]\b|^\W*40[13]\W*$|unauthorized|forbidden"
     r"|n[aã]o autorizado", "o login no sistema caiu"),
    (r"(?:http|status|erro|error|code|c[oó]digo)\W*50[0234]\b|^\W*50[0234]\W*$|bad gateway|service unavailable",
     "o outro sistema estava fora do ar"),
    (r"connection|conex[aã]o|\bssl\b|\bdns\b|network|unreachable", "falha de conexão"),
    (r"database is locked", "banco de dados ocupado"),
]
CARA_DE_ERRO_TECNICO = r"Error|Exception|Traceback|[<>{}\[\]]|0x|\w\.\w+\("

# Chave = nome da unit sem "stokki-" e sem ".service" (infra/*.service).
NOMES_DAS_TAREFAS = {
    "acompanhar-retiradas": "Acompanhamento das retiradas no galpão",
    "aviso-carregamento": "Aviso das rotas que saíram sem carregamento conferido",
    "assistente-whatsapp": "Leitura dos grupos de WhatsApp pelo assistente",
    "avisar-cliente-sem-resposta": "WhatsApp ao cliente que não respondeu o chamado",
    "backup-gcs": "Cópia de segurança diária dos dados",
    "agente-apurar": "Apuração das entregas na data",
    "agente-agir": "Casos e cobrança das entregas na data",
    "batimento-pedidos": "Batimento diário dos pedidos",
    "backup-horario": "Cópia de segurança de hora em hora",
    "divulgacao-rotas": "Divulgação de rotas nos grupos de WhatsApp de motoristas",
    "cadastro-motorista-link": "Cadastro do motorista novo na Vuupt",
    "cancelar-rotas-sem-motorista": "Aviso das rotas sem baixa",
    "coleta-emporio-quatro-estrelas": "Coleta diária do Empório Quatro Estrelas",
    "coletar-xml-nfe": "Coleta noturna do XML das notas na Stokki",
    "comparar-pool": "Conferência dos pedidos que aguardam rota",
    "comparar-vuupt": "Conferência entre a Vuupt e o nosso sistema",
    "consulta-transportadora": "Lembrete de transportadora sem resposta",
    "dedicados-financeiro": "E-mail dos pedidos dedicados para o financeiro",
    "documentos-incremental": "Busca das notas fiscais dos pedidos",
    "embarcadores-novos": "Pré-cadastro de embarcador novo da Stokki",
    "ensaio-restauracao": "Teste semanal da cópia de segurança",
    "espera-cliente": "Aviso e cobrança do embarcador quando o motorista espera no cliente",
    "expedicao-frequente": "Baixa das entregas na Stokki",
    "finalizar-rotas-entregues": "Fechamento das rotas com tudo entregue",
    "informativo-mensal": "Informativo mensal de dias de entrega",
    "exportar-vuupt": "Cópia do histórico da Vuupt",
    "lancar-lalamove": "Pedido de corridas na Lalamove",
    "notificar-entregas": "E-mail de entrega concluída para os clientes",
    "notificar-em-rota": "Aviso de saída para entrega (Em rota)",
    "notificar-nfs-em-rota": "E-mail da manhã com as notas em rota",
    "notificar-pedidos-em-espera": "Aviso de pedidos em espera",
    "notificar-transportadoras": "Aviso às transportadoras",
    "nucleo-sincronizar-servicos": "Atualização dos pedidos fora de rota",
    "nucleo-sincronizar-vuupt": "Atualização das rotas no app dos motoristas",
    "volumes-prontos": "Volumes conferidos dos pedidos prontos",
    "avisos-app-whatsapp": "Avisos de rota e chat por WhatsApp ao motorista do iPhone",
    "ofertar-rotas-sem-aceite": "Oferta aos motoristas da rota que ficou sem aceite",
    "pipeline-horario": "Importação de pedidos de hora em hora",
    "ponte-vuupt": "Envio pra Vuupt do que o motorista fez no app",
    "reconciliar-retirada": "Conferência dos pedidos que o cliente retira",
    "resumo-diario-embarcador": "E-mail da noite com o resumo do dia",
    "resumo-email-whatsapp": "Resumo do e-mail no WhatsApp",
    "romaneios-manha": "Geração dos romaneios da manhã",
    "retornos-atrasados": "Retornos não recebidos",
    "sequencia-incremento": "Incremento das rotas das 18h",
    "cross-incremento": "Rodada Cross das 19h40 (avanço na Stokki e incremento)",
    "sequencia-noite": "Rotina da noite",
    "sequencia-tarde": "Rotina da tarde",
    "sincronizar-confirmacoes": "Leitura das confirmações de rota dos motoristas",
    "sincronizar-lalamove": "Atualização das corridas da Lalamove",
    "verificar-entregues-nao-expedidos": "Conferência diária das entregas",
    "vigia-documentos": "Vigia dos documentos dos pedidos",
    "vigia-fila-impressao": "Vigia da fila de impressão",
    "vigia-pedidos": "Vigia dos pedidos em aberto",
    "wms-checar-caixas": "Conferência diária das caixas do galpão",
    "wms-recebimentos": "Atualização dos recebimentos do estoque",
    "wms-reservar-pedidos": "Reserva de estoque para os pedidos",
    "wms-sincronizar-produtos": "Atualização do cadastro de produtos do galpão",
}

RESULTADOS_SIMPLES = {
    "exit-code": "parou com erro",
    "timeout": "demorou demais e foi interrompida",
    "oom-kill": "foi interrompida por falta de memória",
    "signal": "foi interrompida no meio",
    "core-dump": "foi interrompida no meio",
}


def _nome_simples(nome, limite: int) -> str:
    limpo = _uma_linha(nome, limite)
    return NOMES_SIMPLES.get(limpo, limpo)


def _motivo_simples(detalhe, limite: int = MAX_DETALHE) -> str:
    """Erro conhecido vira frase; excecao crua vira 'erro técnico'; texto
    escrito por gente (ex.: '2 pedidos nao devolvidos') passa, cortado."""
    texto = _uma_linha(detalhe, 10_000)
    for padrao, frase in MOTIVOS_SIMPLES:
        if re.search(padrao, texto, re.IGNORECASE):
            return frase
    return "erro técnico" if re.search(CARA_DE_ERRO_TECNICO, texto) else _uma_linha(texto, limite)


def _nome_da_tarefa(unidade: str, info: dict) -> str:
    chave = re.sub(r"^stokki-|\.service$", "", str(unidade or ""))
    if chave in NOMES_DAS_TAREFAS:
        return NOMES_DAS_TAREFAS[chave]
    descricao = re.sub(r"^Stokki Eventos - |\s*\([^)]*\)", "", str(info.get("Description") or ""))
    return _uma_linha(descricao or unidade, 70)


def _tamanho(linhas: list) -> int:
    return len("\n".join(linhas))


def texto_execucao(resumo_etapas: dict, duracao_seg: float, titulo: str | None = None,
                   agora: datetime | None = None) -> str:
    from notificar_execucao_agente import etapas_com_erro, formatar_duracao, titulo_da_rotina
    resumo_etapas = resumo_etapas or {}
    erros = etapas_com_erro(resumo_etapas)
    nome = _nome_simples(titulo_da_rotina(resumo_etapas, titulo), 60)
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    total = len(resumo_etapas)
    if not erros:
        resumo = ("Rodou, mas não informou o que fez" if not total
                  else "Terminou sem problemas" if total == 1
                  else f"As {total} etapas terminaram sem problemas")
        return f"✅ *{nome}* · {quando}\n{resumo} ({formatar_duracao(duracao_seg)})"
    linhas = [f"❌ *{nome}* · {quando}"]
    if total == 1:
        livre = MAX_MENSAGEM - _tamanho(linhas + ["Não funcionou: ", RODAPE_EMAIL])
        motivo = _motivo_simples((resumo_etapas[erros[0]] or {}).get("detalhe"), livre)
        linhas.append(f"Não funcionou: {motivo}" if motivo else "Não funcionou")
    else:
        linhas.append(f"{len(erros)} das {total} etapas falharam:")
        # Entra o que couber em MAX_MENSAGEM: etapa com motivo, senao so o
        # nome, senao vai pra conta do "e mais N".
        mostradas = 0
        for etapa in erros[:MAX_ETAPAS_ERRO]:
            nome_etapa = _nome_simples(etapa, 45)
            motivo = _motivo_simples((resumo_etapas.get(etapa) or {}).get("detalhe"), 40)
            resto = [f"• e mais {len(erros) - mostradas - 1}"] if len(erros) - mostradas > 1 else []
            opcoes = ([f"• {nome_etapa}: {motivo}"] if motivo else []) + [f"• {nome_etapa}"]
            linha = next((o for o in opcoes
                          if _tamanho(linhas + [o] + resto + [RODAPE_EMAIL]) <= MAX_MENSAGEM), None)
            if not linha:
                break
            linhas.append(linha)
            mostradas += 1
        if len(erros) > mostradas:
            linhas.append(f"• e mais {len(erros) - mostradas}")
    linhas.append(RODAPE_EMAIL)
    return "\n".join(linhas)


def texto_falha_job(unidade: str, info: dict, agora: datetime | None = None) -> str:
    info = info or {}
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    resultado = RESULTADOS_SIMPLES.get(info.get("Result"), "não terminou como deveria")
    return "\n".join([
        f"🚨 *Tarefa automática falhou* · {quando}",
        f"{_nome_da_tarefa(unidade, info)}: {resultado}.",
        RODAPE_EMAIL,
    ])


def texto_nao_expedidos(n_alertas: int, n_rotas: int, n_retiradas: int) -> str:
    linhas = ["⚠️ *Conferência das entregas*"]
    if n_alertas:
        linhas.append("• " + _plural(n_alertas, "pedido entregue sem baixa na Stokki",
                                     "pedidos entregues sem baixa na Stokki"))
    if n_rotas:
        linhas.append("• " + _plural(n_rotas, "rota antiga não encerrada", "rotas antigas não encerradas"))
    if n_retiradas:
        linhas.append("• " + _plural(n_retiradas, "retirada no galpão há mais de 7 dias",
                                     "retiradas no galpão há mais de 7 dias"))
    linhas.append("Lista no e-mail.")
    return "\n".join(linhas)


def texto_rotas_fracas(data_alvo, resumo: dict) -> str:
    """Resumo das rotas fracas da rodada (roteirizacao/rotas_fracas.py).
    `resumo` e o dict de criar_rotas_diarias._aplicar_segurar."""
    linhas = [f"⚠️ *Rotas fracas* · rotas de {data_alvo:%d/%m}"]
    if resumo.get("juntadas"):
        linhas.append("• " + _plural(resumo["juntadas"], "juntada em rota vizinha", "juntadas em rotas vizinhas"))
    if resumo.get("seguradas"):
        linhas.append("• " + _plural(resumo["seguradas"], "segurada", "seguradas")
                      + f" para {resumo['data_nova']:%d/%m} ("
                      + _plural(resumo["pedidos_segurados"], "pedido", "pedidos") + ")")
    if resumo.get("sobraram"):
        linhas.append("• " + _plural(resumo["sobraram"], "saiu fraca", "saíram fracas") + " ("
                      + _plural(resumo["pedidos_sobraram"], "pedido", "pedidos") + ", "
                      + _plural(resumo["caixas_sobraram"], "caixa", "caixas") + ")")
    linhas.append("Veja no Planejamento.")
    return "\n".join(linhas)


def _com_nf(codigo, nf) -> str:
    """'PS-1 · NF 123'. nf None = quem chamou nao informou (texto antigo, sem NF);
    "" = pedido sem NF ainda ('NF —'); varias ja vem 'a, b'."""
    if nf is None:
        return codigo
    return f"{codigo} · NF {nf or '—'}"


def texto_insucessos(insucessos: list, agora: datetime | None = None) -> str:
    """Cada item: {"codigo", "destinatario", "remetente", "motivo"}."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    linhas = [f"⚠️ *Insucesso na entrega* · {quando}",
              _plural(len(insucessos), "pedido novo", "pedidos novos")]
    for item in insucessos[:MAX_INSUCESSOS]:
        linha = _com_nf(_uma_linha(item.get("codigo"), 30).lstrip("#"), item.get("nf"))
        destinatario = _uma_linha(item.get("destinatario"), 60)
        remetente = _uma_linha(item.get("remetente"), 40)
        if destinatario:
            linha += f" · {destinatario}"
        if remetente:
            linha += f" ({remetente})"
        linhas.append(_uma_linha(f"{linha}: {_uma_linha(item.get('motivo')) or 'motivo não informado'}"))
    resto = len(insucessos) - MAX_INSUCESSOS
    if resto > 0:
        linhas.append(f"e mais {resto}")
    linhas.append("Detalhes no e-mail e na Torre.")
    return "\n".join(linhas)


def texto_rotas_sem_baixa(rotas: list, agora: datetime | None = None) -> str:
    """Cada item: {"numero", "data", "motorista", "pendentes", "iniciados"}
    (cancelar_rotas_sem_motorista.rotas_sem_baixa). Excecao ao limite de
    200 caracteres, como o insucesso: a lista e o que torna o aviso util."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    linhas = [f"⚠️ *Rotas sem baixa* · {quando}",
              _plural(len(rotas), "rota", "rotas") + " de dias anteriores com pedido em aberto"]
    for item in rotas[:MAX_INSUCESSOS]:
        linha = (f"• {_uma_linha(item.get('numero'), 40)} {item['data']:%d/%m} · "
                 f"{_uma_linha(item.get('motorista'), 40) or 'sem motorista'}: "
                 + _plural(item.get("pendentes") or 0, "pedido", "pedidos"))
        if item.get("iniciados"):
            linha += f" ({item['iniciados']} em andamento)"
        linhas.append(linha)
    resto = len(rotas) - MAX_INSUCESSOS
    if resto > 0:
        linhas.append(f"e mais {resto}")
    linhas.append("Nenhum volta pro pool sozinho: dê baixa ou cancele na Torre.")
    return "\n".join(linhas)


MAX_SAIDA_SEM_CARREGAMENTO = 15


def texto_saida_sem_carregamento(rotas: list, agora: datetime | None = None) -> str:
    """Cada item: {"motorista", "placa", "nome", "estado", "caixas_bipadas", "caixas_esperadas"}
    (expedicao_carregamento.rotas_que_sairam_sem_conferencia). Excecao ao limite de 200
    caracteres, como as rotas sem baixa: a lista e o que torna o aviso util."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    linhas = [f"🚚 *Saíram sem carregamento conferido* · {quando}"]
    for item in rotas[:MAX_SAIDA_SEM_CARREGAMENTO]:
        if item.get("estado") == "PENDENTE":
            situacao = "carregamento fechado, mas falta pedido"
        elif item.get("estado") == "CARREGANDO":
            situacao = f"{item.get('caixas_bipadas') or 0} de {item.get('caixas_esperadas') or 0} caixas bipadas"
        else:
            situacao = "sem conferência nenhuma"
        linhas.append(f"• {_uma_linha(item.get('motorista'), 40) or 'sem motorista'} "
                      f"({_uma_linha(item.get('placa'), 10) or 'sem placa'}) · {_uma_linha(item.get('nome'), 40)}: {situacao}")
    resto = len(rotas) - MAX_SAIDA_SEM_CARREGAMENTO
    if resto > 0:
        linhas.append(f"… e mais {resto}")
    return "\n".join(linhas)


def texto_chamado(chamado: dict, link: str, agora: datetime | None = None) -> str:
    """So o nome do embarcador (motorista sai sem nome); assunto e conversa
    ficam de fora, quem abre o link le na tela."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    if chamado.get("tipo") == "MOTORISTA":
        quem = "Motorista (app)"
    else:
        quem = _uma_linha(chamado.get("nome_cliente"), 35) or "Cliente"
    linhas = [f"🙋 *Atendimento precisa de gente* · {quando}", f"Chamado #{chamado['id']} · {quem}"]
    partes = []
    if chamado.get("area_rotulo"):
        partes.append(f"Área: {_uma_linha(chamado['area_rotulo'], 30)}")
    if chamado.get("pedido_ref"):
        partes.append(f"Pedido: {_uma_linha(chamado['pedido_ref'], 30)}")
    # O link nunca e cortado: a linha de area/pedido e que encolhe.
    while partes and _tamanho(linhas + [" · ".join(partes), link]) > MAX_MENSAGEM:
        partes.pop()
    if partes:
        linhas.append(" · ".join(partes))
    linhas.append(link)
    return "\n".join(linhas)


def texto_alteracao_entrega(info: dict, agora: datetime | None = None) -> str:
    """Cliente alterou a entrega sozinho pelo portal (Hugo, 12/11): o que mudou,
    se saiu da rota e se parou no meio. info = o dict do alterar_entrega._avisar.
    Cabe em MAX_MENSAGEM: o antes/depois completo fica em alteracoes_entrega_portal."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    titulo = "⚠️ *Alteração de entrega parou no meio*" if info.get("falha") else "✏️ *Cliente alterou a entrega*"
    linhas = [f"{titulo} · {quando}",
              f"Pedido {_com_nf(_uma_linha(info.get('codigo'), 20), info.get('nf'))} · {_uma_linha(info.get('empresa'), 30)}"]
    mudou = ", ".join(_uma_linha(m, 30) for m in info.get("mudancas") or [])
    if mudou:
        linhas.append(f"Mudou: {mudou}")
    if info.get("rota_id"):
        linhas.append(f"Saiu da rota #{info['rota_id']}")
    if info.get("falha"):
        linhas.append("Conferir na Vuupt")
    while len(linhas) > 2 and _tamanho(linhas) > MAX_MENSAGEM:
        linhas.pop(2)
    return "\n".join(linhas)


def texto_clientes_agenda(novos: int, total: int, link: str, agora: datetime | None = None) -> str:
    """Destinatarios com data de agendamento informada esperando o Hugo
    autorizar a marcacao AGENDA (marcar_clientes_agenda.py). So contagens;
    os nomes ficam na tela."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    frase = (f"{novos} novo aguarda" if novos == 1 else f"{novos} novos aguardam")
    return "\n".join([
        f"📅 *Clientes para marcar como AGENDA* · {quando}",
        f"{frase} sua autorização ({total} no total).",
        link,
    ])


def texto_cliente_sem_resposta(chamado_id: int, link: str) -> str:
    """Pro cliente: sem nome, sem assunto, sem conteudo da conversa. Pede
    pra responder no portal (a resposta no WhatsApp cai no celular do Hugo
    e nao entra no chamado)."""
    return (f"Fresh Log: respondemos o seu chamado #{chamado_id} e aguardamos o seu retorno.\n"
            f"Responda pelo portal: {link}")


def texto_consulta_transportadora(transportadora: str, n_pedidos: int, link: str, lembrete: bool = False) -> str:
    """Pro embarcador: pedidos parados ate informar como a transportadora
    atende (consulta_transportadora.py). Cabe em MAX_MENSAGEM sem cortar o
    link: o nome da transportadora encolhe primeiro."""
    pedidos = "1 pedido seu segue parado" if n_pedidos == 1 else f"{n_pedidos} pedidos seus seguem parados"
    inicio = "Lembrete Fresh Log: " if lembrete else "Fresh Log: "
    fim = f"Responda aqui: {link}"
    for limite in (40, 30, 20, 10, 0):
        nome = _nome_simples(transportadora, limite) if limite else ""
        texto = f"{inicio}{pedidos} aguardando a transportadora{' ' + nome if nome else ''}.\n{fim}"
        if len(texto) <= MAX_MENSAGEM:
            break
    return texto


def texto_alerta_transportadora(transportadora: str, embarcador: str, n_pedidos: int, dias: int,
                                link_tela: str) -> str:
    """Pra equipe: consulta de transportadora sem resposta do embarcador.
    Cabe em MAX_MENSAGEM sem cortar o link: os nomes encolhem primeiro."""
    pedidos = "1 pedido parado" if n_pedidos == 1 else f"{n_pedidos} pedidos parados"
    fim = f"Resolver: {link_tela}"
    for limite in (40, 30, 20, 10):
        texto = (f"Fresh Log: transportadora {_nome_simples(transportadora, limite)} sem resposta de "
                 f"{_nome_simples(embarcador, limite)} ha {dias} dias ({pedidos}).\n{fim}")
        if len(texto) <= MAX_MENSAGEM:
            break
    return texto


def texto_fora_dia_fixo(codigo: str, data, regiao: str, dias: str, valor: float | None,
                        nf: str | None = None) -> str:
    """Pro embarcador, ate MAX_MENSAGEM. Encurta tirando primeiro a regiao e
    os dias, depois o valor -- codigo, data e "envio dedicado" ficam sempre."""
    codigo = _com_nf(str(codigo or "").lstrip("#"), nf)
    quando = data.strftime("%d/%m")
    if valor is None:
        preco = "valor a confirmar"
    else:
        preco = "R$ " + f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    fim = "Para outra data, responda pelo portal."
    opcoes = [
        f"Fresh Log: o pedido {codigo} está para {quando}, fora dos dias de visita da região {regiao} ({dias}). "
        f"Vai como envio dedicado, {preco}. {fim}",
        f"Fresh Log: o pedido {codigo} está para {quando}, fora dos dias de visita da região. "
        f"Vai como envio dedicado, {preco}. {fim}",
        f"Fresh Log: o pedido {codigo} está para {quando}, fora dos dias de visita da região. "
        f"Vai como envio dedicado. {fim}",
    ]
    return next((t for t in opcoes if len(t) <= MAX_MENSAGEM), opcoes[-1][:MAX_MENSAGEM])


def texto_ciencia_dedicado(nome: str, pedidos: list[dict], link: str, lembrete: bool) -> str:
    """Pro embarcador (notificar_ciencia_dedicado.py): pedidos fora do dia de
    visita que vao como entrega dedicada, com o link da pagina de ciencia. Cabe
    em MAX_MENSAGEM sem cortar o link: sai primeiro o nome, depois os codigos."""
    codigos = [str(p.get("codigo") or "").lstrip("#") for p in pedidos]
    com_nf = [_com_nf(c, p.get("nf")) for c, p in zip(codigos, pedidos)]
    n = len(codigos)
    inicio = "Lembrete Fresh Log: " if lembrete else "Fresh Log: "
    fim = f"Confirme a ciência ou reagende: {link}"
    def _lista(cods):
        if n == 1:
            return (f"o pedido {cods[0]} vai como entrega dedicada",
                    "1 pedido seu vai como entrega dedicada.")
        return (f"os pedidos {', '.join(cods)} vão como entrega dedicada",
                f"{n} pedidos seus vão como entrega dedicada.")
    lista, resumo = _lista(codigos)
    lista_nf, _ = _lista(com_nf)
    frase = lista[0].upper() + lista[1:]
    frase_nf = lista_nf[0].upper() + lista_nf[1:]
    # com NF primeiro; se estourar, volta ao texto de sempre (o PS nunca sai do texto)
    opcoes = [
        f"{inicio}{_nome_simples(nome, 30)}, {lista_nf} (fora do dia de visita da região). {fim}",
        f"{inicio}{frase_nf} (fora do dia de visita da região). {fim}",
        f"{inicio}{frase_nf}. {fim}",
        f"{inicio}{_nome_simples(nome, 30)}, {lista} (fora do dia de visita da região). {fim}",
        f"{inicio}{frase} (fora do dia de visita da região). {fim}",
        f"{inicio}{frase}. {fim}",
        f"{inicio}{resumo} {fim}",
        f"{inicio}{resumo} {link}",
    ]
    return next((t for t in opcoes if len(t) <= MAX_MENSAGEM), opcoes[-1])


def texto_cadastro_motorista(cadastro: dict, link: str, agora: datetime | None = None) -> str:
    """Motorista novo pediu cadastro pelo app e ja mandou CNH e CRLV
    (nucleo/cadastro_motorista.py). O Hugo aprova no painel."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    nome = _uma_linha(cadastro.get("nome"), 40) or "Motorista"
    veiculo = _uma_linha(cadastro.get("tipo_veiculo"), 12)
    linhas = [f"🧑‍✈️ *Motorista novo pediu cadastro* · {quando}",
              f"{nome}" + (f" · {veiculo}" if veiculo else "") + f" · placa {cadastro.get('placa') or '-'}",
              "Aprove no painel (precisa do agente na Vuupt antes):",
              link]
    return "\n".join(linhas)


def texto_cadastro_link(cadastro: dict, link: str, pendencia: str | None, agora: datetime | None = None) -> str:
    """Motorista novo se cadastrou pelo link publico. Leva o essencial e a
    ficha no painel; `pendencia` (ex.: Vuupt recusou) vai com aviso. O link
    nunca e cortado: nome e pendencia e que encurtam."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    nome = _uma_linha(cadastro.get("nome"), 40) or "Motorista"
    veiculo = _uma_linha(cadastro.get("tipo_veiculo"), 12)
    frio = "refrigerado" if cadastro.get("refrigerado") else "seco"
    partes = [p for p in (veiculo, frio, _uma_linha(cadastro.get("posicao"), 12),
                          "iPhone" if cadastro.get("iphone") else "") if p]
    cabeca = f"🧑‍✈️ *Motorista novo pelo link* · {quando}"
    meio = f"{nome} · " + " · ".join(partes)

    def montar(pend):
        return "\n".join([cabeca, meio] + ([f"⚠️ {pend}"] if pend else []) + [link])

    pend = _uma_linha(pendencia, MAX_MENSAGEM) if pendencia else ""
    texto = montar(pend)
    if len(texto) > MAX_MENSAGEM and pend:
        texto = montar(_uma_linha(pend, max(1, MAX_MENSAGEM - len(montar("x")) + 1)))
    return texto


def texto_cadastro_link_concluido(cadastro: dict, agora: datetime | None = None) -> str:
    """Cadastro do link terminou na Vuupt (agente criado e ligado ao veiculo)."""
    nome = _uma_linha(cadastro.get("nome"), 60) or "Motorista"
    return f"✅ Cadastro de {nome} concluído na Vuupt (agente {cadastro.get('agent_id')})"


def texto_boas_vindas_motorista(primeiro_nome: str, cpf: str, pin: str | None, link_app: str, link_pwa: str,
                                iphone: bool) -> str:
    """Mensagem individual ao motorista novo (sem limite de 200), pro app proprio
    da Fresh Log (login = CPF + PIN provisorio). Android baixa o APK; iPhone abre
    o PWA no Safari. `pin` None = ja tem login em uso, nao se mexe no PIN dele."""
    nome = _uma_linha(primeiro_nome, 30) or "motorista"
    if iphone:
        acesso = (f"Abra no Safari: {link_pwa}\n"
                  "Depois toque em Compartilhar > Adicionar à Tela de Início, pra usar como app.")
    else:
        acesso = f"Baixe o app: {link_app}"
    pin_linha = (f"PIN provisório: {pin} (o app pede pra você trocar no primeiro acesso)" if pin
                 else "PIN: o mesmo que você já usa no app")
    cpf_digitos = re.sub(r"\D", "", str(cpf or ""))
    return (f"Olá, {nome}! Seu cadastro na Fresh Log foi aprovado.\n"
            f"{acesso}\n"
            f"CPF: {cpf_digitos}\n"
            f"{pin_linha}\n"
            "Qualquer dúvida, é só responder aqui.")


def nome_grupo_motorista(nome: str, carro: str, refrigerado) -> str:
    """Nome do grupo de WhatsApp do motorista novo (padrao do Hugo, 16/11):
    FRESH + <Primeiro e Ultimo Nome> - <Carro> (<temperatura>)."""
    partes = str(nome or "").split()
    quem = " ".join(partes[:1] + partes[-1:] if len(partes) > 1 else partes) or "Motorista"
    return f"FRESH + {quem} - {_uma_linha(carro, 20) or 'Carro'} ({'Refrigerado' if refrigerado else 'Seco'})"


def texto_pedido_grupo_motorista(nome: str, telefone: str, carro: str, refrigerado) -> str:
    """Pedido ao Atendimento: criar a mao o grupo do motorista novo (o sistema
    nao cria grupo: risco de banimento do numero). Sem limite de 200."""
    digitos = re.sub(r"\D", "", str(telefone or ""))
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    return "\n".join(["👥 Criar grupo do motorista novo",
                      f"Nome do grupo: {nome_grupo_motorista(nome, carro, refrigerado)}",
                      f"Motorista: {_uma_linha(' '.join(str(nome or '').split()), 60) or 'Motorista'} · "
                      f"{_uma_linha(telefone, 20)}",
                      f"Adicionar: https://wa.me/{digitos}"])


def texto_alteracao_cadastro(nome: str, mudancas: list[dict], agora: datetime | None = None) -> str:
    """Motorista mudou telefone/e-mail/PIX/placa pelo app. Vale na hora
    (decisao do Hugo, 08/10); o aviso e so pra ele saber."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    linhas = [f"✏️ *Motorista alterou o cadastro* · {quando}", _uma_linha(nome, 40) or "Motorista"]
    for m in mudancas[:4]:
        linhas.append(f"{m.get('rotulo') or m.get('campo')}: {_uma_linha(m.get('de') or '-', 30)} → {_uma_linha(m.get('para') or '-', 30)}")
    return "\n".join(linhas)


# --- Envio --------------------------------------------------------------------

def texto_informativo_mensal(titulo_mes: str, feriados: list, link: str, agora: datetime | None = None) -> str:
    """Virada de mês (Hugo, 07/10/2026): link da página pública + feriados em
    dia útil. O link nunca é cortado; o título do mês é o que encurta."""
    if feriados:
        datas = " e ".join(f.strftime("%d/%m") for f in feriados[:3]) + (" e outros" if len(feriados) > 3 else "")
        feriado = f"Feriados no mês: {datas} (sem visita)."
    else:
        feriado = "Sem feriado em dia útil no mês."
    fixo = len(f"Dias de entrega de  já estão no site:\n{link}\n{feriado}\n{RODAPE_EMAIL}")
    titulo = _uma_linha(titulo_mes, max(1, MAX_MENSAGEM - fixo))
    return f"Dias de entrega de {titulo} já estão no site:\n{link}\n{feriado}\n{RODAPE_EMAIL}"


def _cfg(config: dict | None) -> dict:
    """Secao whatsapp_notificacoes com `ativo` ja decidido (tela > config > padrao).
    Copia: nunca mexe no dicionario do chamador."""
    # avisar_chamados NAO vem decidido nesta copia: quem precisar dele usa
    # chaves_sistema.ligado(config, "whatsapp_notificacoes.avisar_chamados").
    cfg = dict((config or {}).get("whatsapp_notificacoes") or {})
    cfg["ativo"] = chaves_sistema.ligado(config, "whatsapp_notificacoes.ativo")
    return cfg


def _cfg_clientes(config: dict | None) -> dict:
    return _cfg(config).get("clientes") or {}


def _inteiro(cfg: dict, chave: str, padrao: int) -> int:
    try:
        return int(cfg.get(chave, padrao))
    except (TypeError, ValueError):
        return padrao


def _iso(quando: datetime) -> str:
    return quando.isoformat(timespec="seconds")


def _registrar(conn, agora, origem, tipo, assinatura, situacao, motivo=None, id_mensagem=None):
    conn.execute(
        "INSERT INTO notificacoes_whatsapp (criado_em, origem, tipo, assinatura, situacao, motivo, id_mensagem) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (_iso(agora), origem, tipo, assinatura, situacao, motivo, id_mensagem))
    conn.commit()


def _enviados_hoje(conn, agora: datetime, origem: str) -> int:
    """Teto interno, teto dos clientes, teto dos motoristas e teto das copias
    de piloto nao se misturam: aviso de cliente nao consome a cota dos alertas
    de falha, nem o contrario, e a copia de piloto da tela de Notificacoes nao
    consome nenhuma das outras."""
    inicio_do_dia = _iso(agora.replace(hour=0, minute=0, second=0, microsecond=0))
    marcas = ",".join("?" * len(ORIGENS_PILOTO))
    if origem == ORIGEM_CLIENTE:
        filtro, args = "origem = ?", (ORIGEM_CLIENTE,)
    elif origem == ORIGEM_MOTORISTA:
        filtro, args = "origem = ?", (ORIGEM_MOTORISTA,)
    elif origem in ORIGENS_ATUALIZACAO or origem in (ORIGEM_PAGAMENTO, ORIGEM_OFERTA_MOTORISTA, ORIGEM_ROTA_CONFIRMADA, ORIGEM_ESCALA_MOTORISTA, ORIGEM_DIVULGACAO_ROTA,
                                                   ORIGEM_ASSISTENTE, ORIGEM_AGENTE_LOGISTICA) or origem in ORIGENS_AVISO_APP:
        filtro, args = "origem = ?", (origem,)
    elif origem in ORIGENS_ESPERA:
        filtro, args = f"origem IN ({','.join('?' * len(ORIGENS_ESPERA))})", ORIGENS_ESPERA
    elif origem in ORIGENS_PILOTO:
        filtro, args = f"origem IN ({marcas})", ORIGENS_PILOTO
    else:
        proprias = (ORIGEM_CLIENTE, ORIGEM_MOTORISTA, *ORIGENS_ATUALIZACAO, ORIGEM_PAGAMENTO, ORIGEM_OFERTA_MOTORISTA, ORIGEM_ROTA_CONFIRMADA,
                    ORIGEM_ESCALA_MOTORISTA, ORIGEM_DIVULGACAO_ROTA, *ORIGENS_AVISO_APP, *ORIGENS_ESPERA, ORIGEM_ASSISTENTE,
                    ORIGEM_AGENTE_LOGISTICA)
        filtro, args = (f"origem NOT IN ({','.join('?' * len(proprias))}) AND origem NOT IN ({marcas})",
                        (*proprias, *ORIGENS_PILOTO))
    return conn.execute(
        f"SELECT COUNT(*) FROM notificacoes_whatsapp WHERE situacao = 'enviado' AND criado_em >= ? "
        f"AND {filtro}", (inicio_do_dia, *args)).fetchone()[0]


def _teto(cfg: dict, origem: str, config: dict | None = None) -> int:
    """cfg = whatsapp_notificacoes. `config` (o config inteiro) so e preciso pra origem
    da atualizacao, cujo teto mora em atualizacao_motoristas (chave de topo)."""
    if origem == ORIGEM_CLIENTE:
        return _inteiro(cfg.get("clientes") or {}, "teto_diario", TETO_CLIENTES_PADRAO)
    if origem == ORIGEM_MOTORISTA:
        return _inteiro(cfg.get("motoristas") or {}, "teto_diario", TETO_MOTORISTAS_PADRAO)
    if origem in ORIGENS_ATUALIZACAO:
        return _inteiro((config or {}).get("atualizacao_motoristas") or {}, "teto_diario", TETO_ATUALIZACAO_PADRAO)
    if origem in ORIGENS_ESPERA:
        return _inteiro((config or {}).get("espera_cliente") or {}, "teto_diario", TETO_ESPERA_PADRAO)
    if origem == ORIGEM_ASSISTENTE:
        return _inteiro((config or {}).get("assistente_whatsapp") or {}, "teto_diario", TETO_ASSISTENTE_PADRAO)
    if origem == ORIGEM_AGENTE_LOGISTICA:
        return _inteiro((config or {}).get("agente_logistica") or {}, "teto_whatsapp_dia",
                        TETO_AGENTE_LOGISTICA_PADRAO)
    if origem == ORIGEM_PAGAMENTO:
        return _inteiro((config or {}).get("pagamentos_pontuais") or {}, "teto_diario", TETO_PAGAMENTO_PADRAO)
    if origem == ORIGEM_ESCALA_MOTORISTA:
        return _inteiro((config or {}).get("escala_motoristas") or {}, "teto_diario", TETO_ESCALA_MOTORISTA_PADRAO)
    if origem == ORIGEM_OFERTA_MOTORISTA:
        return _inteiro(((config or {}).get("api_motorista") or {}).get("rota_sem_aceite") or {}, "teto_mensagens",
                        TETO_OFERTA_MOTORISTA_PADRAO)
    if origem == ORIGEM_ROTA_CONFIRMADA:
        return _inteiro(((config or {}).get("api_motorista") or {}).get("rota_confirmada") or {}, "teto_diario",
                        TETO_ROTA_CONFIRMADA_PADRAO)
    if origem == ORIGEM_DIVULGACAO_ROTA:
        return _inteiro(((config or {}).get("api_motorista") or {}).get("divulgacao_rotas") or {}, "teto_grupos",
                        TETO_DIVULGACAO_ROTA_PADRAO)
    if origem in ORIGENS_AVISO_APP:
        return _inteiro((config or {}).get("avisos_app_motoristas") or {}, "teto_diario", TETO_AVISO_APP_PADRAO)
    if origem in ORIGENS_PILOTO:
        return _inteiro(cfg.get("clientes") or {}, "teto_piloto", TETO_PILOTO_PADRAO)
    return _inteiro(cfg, "teto_diario", 20)


MOTIVO_TETO = "teto diario atingido"
MOTIVO_CANAL_EM_PAUSA = "canal em pausa"


def _motivo_para_nao_enviar(conn, cfg: dict, origem: str, assinatura: str | None, agora: datetime,
                            config: dict | None = None) -> str | None:
    # A origem dos clientes nao usa a janela: a rotina so chama uma vez por
    # mensagem da equipe, e a janela deixaria repetir depois de 2 h.
    if assinatura and origem != ORIGEM_CLIENTE:
        desde = _iso(agora - timedelta(minutes=_inteiro(cfg, "janela_repeticao_min", 120)))
        if conn.execute(
                "SELECT 1 FROM notificacoes_whatsapp WHERE origem = ? AND assinatura = ? "
                "AND situacao = 'enviado' AND criado_em >= ? LIMIT 1",
                (origem, assinatura, desde)).fetchone():
            return "repetida dentro da janela"
    # Disjuntor: depois de N falhas seguidas o canal descansa. Sem isso, rotina
    # que erra a cada rodada bateria no gateway o dia inteiro (insistir piora).
    limite = max(1, _inteiro(cfg, "falhas_para_alerta", 3))
    ultimas = conn.execute(
        "SELECT situacao, criado_em FROM notificacoes_whatsapp WHERE situacao IN ('enviado', 'falhou') "
        "ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
    if len(ultimas) == limite and all(s == "falhou" for s, _ in ultimas):
        pausa = timedelta(minutes=_inteiro(cfg, "pausa_canal_min", 60))
        if agora - datetime.fromisoformat(ultimas[0][1]) < pausa:
            return MOTIVO_CANAL_EM_PAUSA
    if _enviados_hoje(conn, agora, origem) >= _teto(cfg, origem, config):
        return MOTIVO_TETO
    return None


def saldo_clientes(conn, config: dict, agora: datetime | None = None) -> int:
    """Quantos avisos a clientes ainda cabem hoje. A rotina consulta antes
    de comecar e para quando acaba, em vez de gravar 'nao_enviado' (que
    contaria como a unica tentativa daquela mensagem)."""
    agora = agora or datetime.now()
    conn.execute(_SCHEMA)
    return max(0, _teto(_cfg(config), ORIGEM_CLIENTE) - _enviados_hoje(conn, agora, ORIGEM_CLIENTE))


def saldo_assistente(conn, config: dict, agora: datetime | None = None) -> int:
    """Quantos envios do assistente do WhatsApp ainda cabem hoje. A rotina dele
    guarda os ultimos para o Tratativas: o pedido de ajuda tem de sair."""
    agora = agora or datetime.now()
    conn.execute(_SCHEMA)
    return max(0, _teto(_cfg(config), ORIGEM_ASSISTENTE, config) - _enviados_hoje(conn, agora, ORIGEM_ASSISTENTE))


def saldo_piloto(conn, config: dict, agora: datetime | None = None) -> int:
    """Quantas copias de piloto (tela de Notificacoes) ainda cabem hoje."""
    agora = agora or datetime.now()
    conn.execute(_SCHEMA)
    return max(0, _teto(_cfg(config), ORIGEM_CLIENTE_PILOTO) - _enviados_hoje(conn, agora, ORIGEM_CLIENTE_PILOTO))


def _esperar_intervalo(conn, cfg: dict, agora: datetime, dormir) -> datetime:
    """Devolve o horario em que o envio de fato acontece (agora + espera) --
    e ESSE que vai pro registro, senao o proximo calcula o intervalo errado."""
    ultima = conn.execute(
        "SELECT MAX(criado_em) FROM notificacoes_whatsapp WHERE situacao = 'enviado'").fetchone()[0]
    if not ultima:
        return agora
    intervalo = _inteiro(cfg, "intervalo_min_seg", 20)
    falta = intervalo - (agora - datetime.fromisoformat(ultima)).total_seconds()
    if 0 < falta <= intervalo:
        dormir(falta)
        return agora + timedelta(seconds=falta)
    return agora


def _alertar_se_canal_parou(conn, cfg: dict, config: dict) -> None:
    """Um e-mail so, exatamente na N-esima falha seguida. A N+1 nao repete;
    um envio com sucesso zera a contagem."""
    limite = _inteiro(cfg, "falhas_para_alerta", 3)
    seguidas = 0
    for (situacao,) in conn.execute(
            "SELECT situacao FROM notificacoes_whatsapp WHERE situacao IN ('enviado', 'falhou') "
            "ORDER BY id DESC LIMIT ?", (limite + 1,)):
        if situacao != "falhou":
            break
        seguidas += 1
    if seguidas != limite:
        return
    destino = (config.get("notificacao_execucao") or {}).get("destinatario") \
        or (config.get("email") or {}).get("remetente")
    if not destino:
        return
    from email_utils import envelope_html, enviar_email
    corpo = (f"<h2 style='margin:0 0 12px;color:#EF4444'>WhatsApp das notificações parou</h2>"
             f"<p>{limite} envios seguidos falharam. O gateway pode estar fora do ar ou o número "
             f"desconectado. Os e-mails continuam saindo normalmente.</p>"
             f"<p>Conferir na VPS: <code>docker ps</code> e a tabela <code>notificacoes_whatsapp</code>.</p>")
    enviar_email([destino], "[ALERTA] WhatsApp das notificações parou", envelope_html(corpo),
                 config.get("email", {}))


def _despachar(config, origem, tipo, texto, assinatura, modo_teste, conn, agora, dormir, grupo_id,
               mencoes=None) -> str:
    cfg = _cfg(config)
    grupo_id = grupo_id or cfg.get("grupo_id")
    if not cfg.get("ativo") or not integracao_openwa.configurado(cfg) or not grupo_id:
        return "desligado"
    if modo_teste:
        logger.info(f"[MODO TESTE] WhatsApp nao enviado ({origem} -> {grupo_id}). Texto:\n{texto}")
        return "modo_teste"
    agora = agora or datetime.now()
    fechar = conn is None
    if fechar:
        conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.execute(_SCHEMA)
        motivo = _motivo_para_nao_enviar(conn, cfg, origem, assinatura, agora, config)
        if motivo:
            _registrar(conn, agora, origem, tipo, assinatura, "nao_enviado", motivo)
            logger.info(f"WhatsApp nao enviado ({origem}): {motivo}.")
            return "nao_enviado"
        agora = _esperar_intervalo(conn, cfg, agora, dormir)
        ok, id_mensagem = integracao_openwa.enviar_texto(cfg, grupo_id, texto,
                                                         **({"mencoes": mencoes} if mencoes else {}))
        if ok:
            _registrar(conn, agora, origem, tipo, assinatura, "enviado", None, id_mensagem)
            logger.info(f"WhatsApp enviado ({origem} -> {grupo_id}).")
            return "enviado"
        _registrar(conn, agora, origem, tipo, assinatura, "falhou", "gateway fora do ar ou envio recusado")
        _alertar_se_canal_parou(conn, cfg, config)
        return "falhou"
    finally:
        if fechar:
            conn.close()


def despachar(config: dict, origem: str, tipo: str, texto: str, assinatura: str | None = None,
              modo_teste: bool = False, conn=None, agora: datetime | None = None,
              dormir=time.sleep, grupo_id: str | None = None, mencoes: list[str] | None = None) -> str:
    """Aplica as regras e envia. Devolve a situacao: desligado | modo_teste |
    nao_enviado | enviado | falhou. Nunca levanta excecao. `grupo_id` troca
    o destino (padrao: whatsapp_notificacoes.grupo_id). `mencoes`: numeros a marcar (integracao_openwa.enviar_texto)."""
    try:
        return _despachar(config, origem, tipo, texto, assinatura, modo_teste, conn, agora, dormir, grupo_id, mencoes)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


# --- Pontos de chamada -----------------------------------------------------------

def avisar_execucao(resumo_etapas: dict, duracao_seg: float, modo_teste: bool, config: dict,
                    titulo: str | None = None, **kw) -> str:
    """Resumo de rotina. So vai pro grupo se houve erro ou se o script
    esta em whatsapp_notificacoes.sempre_avisar."""
    try:
        if not _cfg(config).get("ativo"):
            return "desligado"
        from notificar_execucao_agente import etapas_com_erro
        origem = Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else ""
        erros = etapas_com_erro(resumo_etapas or {})
        if not erros and origem not in (_cfg(config).get("sempre_avisar") or []):
            return "nao_relevante"
        assinatura = "erro:" + ",".join(erros) if erros else None
        texto = texto_execucao(resumo_etapas, duracao_seg, titulo, kw.get("agora"))
        return despachar(config, origem or "desconhecido", "execucao", texto, assinatura, modo_teste, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_falha_job(unidade: str, info: dict, config: dict, **kw) -> str:
    """Sem regra de repeticao aqui: alertar_falha_job.py ja tem a janela
    anti-enxurrada e so chama quando o e-mail tambem saiu."""
    try:
        return despachar(config, unidade, "falha_job", texto_falha_job(unidade, info, kw.get("agora")), **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_nao_expedidos(n_alertas: int, n_rotas: int, n_retiradas: int, config: dict, **kw) -> str:
    try:
        return despachar(config, "verificar_entregues_nao_expedidos", "nao_expedidos",
                         texto_nao_expedidos(n_alertas, n_rotas, n_retiradas), **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def texto_cancelamento_pendente(envio: dict, motivo: str, erro: str) -> str:
    """Cancelamento pedido pelo cliente no portal que o worker nao conseguiu
    fazer sozinho (06/10). Cabe em MAX_MENSAGEM."""
    nf = envio.get("numero_nf") or envio.get("referencia") or "?"
    ps = envio.get("codigo_pedido") or "sem PS"
    emb = (envio.get("nome_embarcador") or envio.get("cnpj_embarcador") or "")[:30]
    detalhe = f"falhou: {erro}" if erro else motivo
    texto = f"Cancelamento pedido pelo cliente: NF {nf} · {ps} · {emb} · {detalhe} -- precisa cancelar à mão"
    return texto[:MAX_MENSAGEM - 1] + "…" if len(texto) > MAX_MENSAGEM else texto


def avisar_cancelamento_pendente(envio: dict, motivo: str, erro: str, config: dict, **kw) -> str:
    """Grupo do ATENDIMENTO (grupo_atendimento_id), nao o dos alertas.
    Assinatura por envio: o mesmo pedido nao repete no dia."""
    try:
        grupo = _cfg(config).get("grupo_atendimento_id")
        if not grupo:
            return "desligado"
        return despachar(config, "portal_cancelamento", "cancelamento",
                         texto_cancelamento_pendente(envio, motivo, erro), f"cancelamento:{envio['id']}",
                         grupo_id=grupo, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def _qtd_devolucao(v) -> str:
    """Quantidade sem zeros decimais desnecessarios: 4.0 -> 4, 2.5 -> 2,5."""
    try:
        return f"{float(v):g}".replace(".", ",")
    except (TypeError, ValueError):
        return str(v or "?")


def _cortar(txt: str, limite: int) -> str:
    return txt if len(txt) <= limite else txt[:max(0, limite - 1)] + "…"


def textos_devolucao_galpao(id_stokki: int, embarcador: str, itens: list) -> list:
    """Pedido cancelado cujo saldo o robo devolveu ao estoque: o galpao guarda a caixa no endereco
    novo (o robo so mexe no sistema). TODO item aparece com o endereco: se nao couber em MAX_MENSAGEM,
    sai em partes numeradas '(k/N)', cada uma com cabecalho e linhas inteiras, na ordem recebida.
    Aperto: encurta o nome do embarcador e, por fim, o nome do produto; SKU, quantidade e endereco ficam."""
    emb = _cortar(str(embarcador or ""), 30)

    def cab(k, n):
        ind = f" ({k}/{n})" if n > 1 else ""
        return f"Pedido cancelado PS-{id_stokki} · {emb}{ind} — guardar de volta:"

    def linhas(n):
        # nome do produto limitado ao que sobra depois do cabecalho mais largo (indice n/n)
        sobra = MAX_MENSAGEM - len(cab(n, n)) - 1
        out = []
        for i in itens or []:
            sku, qtd, dest = str(i.get("sku") or "?"), _qtd_devolucao(i.get("movido")), str(i.get("destino") or "?")
            nome = str(i.get("nome") or "")
            fixo = f"• {sku} " + "{}" + f"— {qtd} → {dest}"
            nome = _cortar(nome, max(0, sobra - len(fixo.replace("{}", "")) - 1))
            out.append(fixo.replace("{}", nome + " " if nome else ""))
        return out

    todas = len(itens or [])
    for n in range(1, max(todas, 1) + 1):
        ls = linhas(n)
        partes, atual = [], []
        for l in ls:
            if atual and len("\n".join([cab(len(partes) + 1, n)] + atual + [l])) > MAX_MENSAGEM:
                partes.append(atual)
                atual = []
            atual.append(l)
        if atual or not partes:
            partes.append(atual)
        if len(partes) <= n:
            total = len(partes)
            return [_cortar("\n".join([cab(k, total)] + p), MAX_MENSAGEM) for k, p in enumerate(partes, 1)]
    return [_cortar("\n".join([cab(1, 1)] + linhas(1)), MAX_MENSAGEM)]


def avisar_devolucao_galpao(id_stokki: int, embarcador: str, itens: list, config: dict, **kw) -> str:
    """Grupo PEDIDOS CANCELADOS (grupo_cancelados_id); sem ele devolve 'desligado' (o chamador loga os
    enderecos). Uma mensagem por parte, cada uma com assinatura propria (hash dos itens + numero da parte):
    devolucao parcial retomada no mesmo dia avisa os itens novos e o mesmo aviso repetido nao reenvia.
    Devolve UMA situacao: 'enviado' so se todas as partes sairam; senao a da primeira que nao saiu
    (as seguintes nao sao tentadas)."""
    try:
        grupo = _cfg(config).get("grupo_cancelados_id")
        if not grupo:
            return "desligado"
        chave = "|".join(sorted(f"{i.get('sku')}@{i.get('destino')}={i.get('movido')}" for i in itens))
        hash_itens = hashlib.sha1(chave.encode("utf-8")).hexdigest()[:8]
        situacao = "enviado"
        for n, texto in enumerate(textos_devolucao_galpao(id_stokki, embarcador, itens), 1):
            assinatura = f"devolucao:{id_stokki}:{hash_itens}:{n}"
            try:  # parte que ja saiu (tentativa anterior do mesmo aviso) nao reenvia nem trava as seguintes
                if _cfg(config).get("ativo") and not kw.get("modo_teste")                         and _ja_enviada_alguma_vez(kw.get("conn"), "devolucao_estoque", assinatura):
                    continue
            except Exception:  # noqa: BLE001 -- sem historico, despacha normalmente
                pass
            ret = despachar(config, "devolucao_estoque", "devolucao", texto, assinatura, grupo_id=grupo, **kw)
            if ret not in ("enviado", "modo_teste"):
                return ret
            situacao = ret
        return situacao
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def texto_devolucao_pendente(id_stokki: int, embarcador: str, motivo: str) -> str:
    """Devolucao de estoque que falhou, ficou parcial ou caiu em duvida. Cabe em MAX_MENSAGEM."""
    texto = f"Devolução de estoque do PS-{id_stokki} · {(embarcador or '')[:30]} precisa de conferência: {motivo}"
    return texto[:MAX_MENSAGEM - 1] + "…" if len(texto) > MAX_MENSAGEM else texto


def avisar_devolucao_pendente(id_stokki: int, embarcador: str, motivo: str, config: dict, **kw) -> str:
    """Grupo do ATENDIMENTO (grupo_atendimento_id). Assinatura por pedido + hash do motivo: motivo
    diferente do mesmo pedido avisa de novo, o mesmo motivo nao repete dentro da janela."""
    try:
        grupo = _cfg(config).get("grupo_atendimento_id")
        if not grupo:
            return "desligado"
        return despachar(config, "devolucao_estoque", "devolucao_pendente",
                         texto_devolucao_pendente(id_stokki, embarcador, motivo),
                         f"devolucao_pendente:{id_stokki}:{hashlib.sha1(str(motivo).encode('utf-8')).hexdigest()[:8]}",
                         grupo_id=grupo, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def _ja_enviada_alguma_vez(conn, origem: str, assinatura: str) -> bool:
    """Ja saiu (situacao 'enviado') alguma vez, sem limite de tempo? Falha
    ao ler (banco travado, tabela que ainda nao existe) conta como nao."""
    fechar = conn is None
    try:
        if fechar:
            conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            return conn.execute(
                "SELECT 1 FROM notificacoes_whatsapp WHERE origem = ? AND assinatura = ? "
                "AND situacao = 'enviado' LIMIT 1", (origem, assinatura)).fetchone() is not None
        finally:
            if fechar:
                conn.close()
    except Exception as exc:
        logger.info(f"Historico do WhatsApp ilegivel ({origem}), seguindo sem deduplicar: {exc}")
        return False


def avisar_rotas_fracas(data_alvo, resumo: dict, config: dict, modo_teste: bool = False, **kw) -> str:
    """Uma mensagem por data alvo, sem limite de tempo (spec 6.8): a janela
    de repeticao do despachar so cobre 2h, e o job pode rodar de novo no
    dia seguinte pra mesma data."""
    try:
        if not (resumo.get("juntadas") or resumo.get("seguradas") or resumo.get("sobraram")):
            return "nao_relevante"
        origem, assinatura = "criar_rotas_diarias", f"rotas_fracas:{data_alvo.isoformat()}"
        if _cfg(config).get("ativo") and not modo_teste and _ja_enviada_alguma_vez(kw.get("conn"), origem, assinatura):
            logger.info(f"WhatsApp nao enviado ({origem}): rotas fracas de {data_alvo:%d/%m} ja avisadas.")
            return "nao_enviado"
        return despachar(config, origem, "rotas_fracas", texto_rotas_fracas(data_alvo, resumo),
                         assinatura, modo_teste=modo_teste, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_insucessos(insucessos: list, config: dict, modo_teste: bool = False, **kw) -> str:
    """Insucessos NOVOS da rodada de expedicao, uma mensagem por rodada.
    Sem regra de repeticao aqui: quem chama so passa o que ainda nao foi
    avisado (fingerprint_notificacao_interna)."""
    try:
        if not insucessos:
            return "nao_relevante"
        return despachar(config, "expedir_pedidos", "insucesso",
                         texto_insucessos(insucessos, kw.get("agora")), modo_teste=modo_teste, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_rotas_sem_baixa(rotas: list, config: dict, modo_teste: bool = False, **kw) -> str:
    """Rotas de dias anteriores com pedido sem baixa (Hugo, 28/10: o job das
    15h45 so avisa, nao devolve mais ao pool). Vai pro grupo
    whatsapp_notificacoes.grupo_logistica_id (ALERTA LOGISTICA); sem ele,
    cai no grupo dos alertas pra nao sumir."""
    try:
        if not rotas:
            return "nao_relevante"
        agora = kw.get("agora") or datetime.now()
        return despachar(config, "cancelar_rotas_sem_motorista", "rotas_sem_baixa",
                         texto_rotas_sem_baixa(rotas, agora), f"rotas_sem_baixa:{agora.date().isoformat()}",
                         modo_teste=modo_teste, grupo_id=_cfg(config).get("grupo_logistica_id"), **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_saida_sem_carregamento(rotas: list, config: dict, modo_teste: bool = False, **kw) -> str:
    """Rota que saiu sem o carregamento conferido (aviso_saida_sem_carregamento.py, a cada 10 min).
    Vai pro grupo whatsapp_notificacoes.grupo_logistica_id; sem ele, cai no grupo dos alertas."""
    try:
        if not rotas:
            return "nao_relevante"
        texto = texto_saida_sem_carregamento(rotas, kw.get("agora"))
        assinatura = "saida_sem_carregamento:" + "-".join(str(r["rota_id"]) for r in rotas[:MAX_SAIDA_SEM_CARREGAMENTO])
        return despachar(config, "aviso_carregamento", "saida_sem_carregamento", texto, assinatura,
                         modo_teste=modo_teste, grupo_id=_cfg(config).get("grupo_logistica_id"), **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def texto_sem_classificacao(servicos: list, como_liberar: str) -> str:
    linhas = [f"🔒 {len(servicos)} pedido(s) fora da rota: cliente (CNPJ) sem classificação"]
    for s in servicos[:MAX_SEM_CLASSIFICACAO]:
        nome = _uma_linha((s.get("customer") or {}).get("name"), 45) or "cliente sem nome"
        linhas.append(f"• {str(s.get('code') or '').replace('#', '')} · {nome}")
    if len(servicos) > MAX_SEM_CLASSIFICACAO:
        linhas.append(f"• e mais {len(servicos) - MAX_SEM_CLASSIFICACAO}")
    linhas.append(como_liberar)
    return "\n".join(linhas)


def avisar_sem_classificacao(servicos: list, config: dict, como_liberar: str, modo_teste: bool = False, **kw) -> str:
    """Pedidos que a trava de classificacao (regras/trava_classificacao.py) tirou da rodada.
    Vai pro grupo_logistica_id; sem ele, cai no grupo dos alertas."""
    try:
        if not servicos:
            return "nao_relevante"
        assinatura = "sem_classificacao:" + "-".join(sorted(str(s.get("id")) for s in servicos))
        return despachar(config, "trava_classificacao", "sem_classificacao",
                         texto_sem_classificacao(servicos, como_liberar), assinatura,
                         modo_teste=modo_teste, grupo_id=_cfg(config).get("grupo_logistica_id"), **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


MAX_SEM_CLASSIFICACAO = 15


def texto_retirada(evento: dict, agora: datetime | None = None) -> str:
    """Retirada decidida pelo nucleo (Hugo, 04/12, PS-45879). `evento["tipo"]`:
    TIRADO_DA_ROTA (o sistema tirou o pedido de rota enviada), NAO_SAIU_DA_ROTA (nao conseguiu: `erro`
    diz por que, alguem tira a mao) e REABERTO (voltou a ser entrega e esta de novo no planejamento)."""
    quando = (agora or datetime.now()).strftime("%d/%m %H:%M")
    codigo = str(evento.get("codigo") or "").replace("#", "")
    transp = _uma_linha(evento.get("transportadora"), 40) or "retirada"
    rota = _uma_linha(evento.get("rota"), 50) or "rota enviada"
    motorista = _uma_linha(evento.get("motorista"), 40) or "sem motorista"
    tipo = evento.get("tipo")
    if tipo == "REABERTO":
        return (f"↩️ *Voltou a ser entrega* · {quando}\n{codigo}: deixou de ser retirada na Stokki "
                f"(transportadora agora: {transp}) e voltou ao planejamento.")
    if tipo == "NAO_SAIU_DA_ROTA":
        return (f"⚠️ *Retirada em rota* · {quando}\n{codigo} virou retirada no galpão ({transp}), mas NÃO saiu "
                f"da rota {rota} ({motorista}): {_uma_linha(evento.get('erro'), 120) or 'motivo não informado'}. "
                f"Tirar à mão.")
    fim = " A rota foi cancelada: era o único pedido." if evento.get("rota_cancelada") else ""
    return (f"📦 *Retirada no galpão* · {quando}\n{codigo} virou retirada ({transp}) e saiu da rota {rota} "
            f"({motorista}).{fim}")


def avisar_retirada(evento: dict, config: dict, modo_teste: bool = False, **kw) -> str:
    """Aviso da retirada decidida pelo nucleo (pipeline e reconciliar_pedidos_retirada). Vai pro grupo
    whatsapp_notificacoes.grupo_logistica_id; sem ele, cai no grupo dos alertas. Um aviso por tipo e pedido
    dentro da janela de repeticao."""
    try:
        codigo = str(evento.get("codigo") or "").replace("#", "")
        return despachar(config, "retirada_nucleo", "retirada", texto_retirada(evento, kw.get("agora")),
                         f"retirada:{evento.get('tipo')}:{codigo}", modo_teste=modo_teste,
                         grupo_id=_cfg(config).get("grupo_logistica_id"), **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


MAX_CODIGOS_CROSS = 15


def texto_cross_incremento(cross: dict, incremento: dict | None, agora: datetime | None = None,
                           modo_teste: bool = False) -> str:
    """Rodada Cross das 19h40 (Hugo, 30/11/2026). `cross` = conferir_cross_diario.rodar (pode trazer
    "erro" quando a Stokki nao respondeu); `incremento` = incrementar_rotas.main, ou None se nao rodou.
    Devolve "" quando nao ha nada a dizer (nada avancou, nada falhou, nada entrou, nada pendente).
    Excecao ao limite de 200 caracteres, como o insucesso: os codigos pendentes sao o que o Hugo usa."""
    inc = incremento or {}
    em_rota, em_rascunho = len(inc.get("em_rota") or []), len(inc.get("em_rascunho") or [])
    pendentes = inc.get("pendentes") or []
    if not (cross.get("erro") or cross.get("avancados") or cross.get("falhas") or inc.get("erro")
            or em_rota or em_rascunho or pendentes):
        return ""
    agora = agora or datetime.now()
    linhas = [f"{'[Teste] ' if modo_teste else ''}🚚 *Cross {agora:%H:%M}* · {agora:%d/%m}"]
    if cross.get("erro"):
        linhas.append(f"⚠️ Stokki: {_uma_linha(cross['erro'])}")
    else:
        linhas.append("Stokki: " + _plural(cross.get("avancados") or 0, "avançado", "avançados") + ", "
                      + _plural(cross.get("falhas") or 0, "falha", "falhas"))
    if incremento is None:
        linhas.append("Incremento não rodou.")
        return "\n".join(linhas)
    if inc.get("erro"):
        linhas.append(f"⚠️ Incremento falhou: {_uma_linha(inc['erro'])}")
    else:
        linhas.append("Rotas: " + _plural(em_rota + em_rascunho, "entrou", "entraram")
                      + f" ({em_rota} em rota enviada, {em_rascunho} em rascunho)")
    ja = len(inc.get("ja_em_rota") or [])
    if ja:
        linhas.append(_plural(ja, "já estava em rota", "já estavam em rota"))
    if pendentes:
        por_motivo: dict[str, int] = {}
        for p in pendentes:
            por_motivo[p["motivo"]] = por_motivo.get(p["motivo"], 0) + 1
        linhas.append(_plural(len(pendentes), "pendente", "pendentes") + ": " + ", ".join(
            f"{n} {motivo}" for motivo, n in sorted(por_motivo.items(), key=lambda kv: -kv[1])))
        codigos = ", ".join(str(p["codigo"]).replace("#", "") for p in pendentes[:MAX_CODIGOS_CROSS])
        resto = len(pendentes) - MAX_CODIGOS_CROSS
        linhas.append(codigos + (f" e mais {resto}" if resto > 0 else ""))
    return "\n".join(linhas)


def avisar_cross_incremento(cross: dict, incremento: dict | None, config: dict, modo_teste: bool = False,
                            **kw) -> str:
    """Uma mensagem por rodada no grupo so do Hugo (whatsapp_notificacoes.grupo_resumo_email_id, o
    mesmo do resumo do Gmail); sem o grupo, desligado. Sem assinatura: cada rodada e um aviso novo."""
    try:
        grupo = _cfg(config).get("grupo_resumo_email_id")
        if not grupo:
            return "desligado"
        texto = texto_cross_incremento(cross, incremento, kw.get("agora"), modo_teste)
        if not texto:
            return "nao_relevante"
        return despachar(config, "cross_incremento", "cross_incremento", texto, None, modo_teste=modo_teste,
                         grupo_id=grupo, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def chamados_ligado(config: dict) -> bool:
    cfg = _cfg(config)
    return bool(cfg.get("ativo") and chaves_sistema.ligado(config, "whatsapp_notificacoes.avisar_chamados")
                and cfg.get("grupo_atendimento_id"))


def clientes_ligado(config: dict) -> bool:
    cfg = _cfg(config)
    return bool(cfg.get("ativo") and chaves_sistema.ligado(config or {}, "whatsapp_notificacoes.clientes.ativo")
                and integracao_openwa.configurado(cfg))


def gateway_clientes_ok(config: dict) -> bool:
    """Canal de WhatsApp ligado e gateway configurado, sem olhar a chave
    clientes.ativo (quem decide por tipo, com a tela de Notificacoes, nao
    depende dela)."""
    cfg = _cfg(config)
    return bool(cfg.get("ativo") and integracao_openwa.configurado(cfg))


def _canal_clientes_ok(config: dict, destino_forcado: str | None) -> bool:
    """Sem `destino_forcado` vale o config (clientes.ativo). Com ele a decisao
    veio da tela de Notificacoes, que vale por cima de clientes.ativo."""
    return clientes_ligado(config) if destino_forcado is None else gateway_clientes_ok(config)


def _registrar_sem_whatsapp(conn, agora, assinatura: str, origem: str = ORIGEM_CLIENTE) -> None:
    fechar = conn is None
    if fechar:
        conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.execute(_SCHEMA)
        _registrar(conn, agora or datetime.now(), origem, "chamado", assinatura,
                   "nao_enviado", "numero sem whatsapp")
    finally:
        if fechar:
            conn.close()


def registrar_bloqueado_sem_resposta(conn, agora, msg_id: int, motivo: str) -> None:
    """Aviso de chamado sem resposta barrado pela tela de Notificacoes: grava
    msg:<id> como consumido (a rotina nunca mais seleciona essa mensagem)."""
    fechar = conn is None
    if fechar:
        conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.execute(_SCHEMA)
        _registrar(conn, agora or datetime.now(), ORIGEM_CLIENTE, "chamado", f"msg:{msg_id}",
                   "bloqueado", motivo)
    finally:
        if fechar:
            conn.close()


def copia_piloto_sem_resposta_enviada(conn, msg_id: int) -> bool:
    """Ja saiu a copia de piloto desta mensagem da equipe? (uma por mensagem)"""
    conn.execute(_SCHEMA)
    return conn.execute("SELECT 1 FROM notificacoes_whatsapp WHERE origem = ? AND assinatura = ? LIMIT 1",
                        (ORIGEM_CLIENTE_PILOTO, f"msg:{msg_id}")).fetchone() is not None


def avisar_cliente_sem_resposta(chamado_id: int, msg_id: int, telefone: str, link: str, config: dict,
                                modo_teste: bool = False, destino_forcado: str | None = None, **kw) -> str:
    """Aviso direto ao embarcador (avisar_cliente_sem_resposta.py). `msg_id`
    e a mensagem da equipe sem resposta: vira a assinatura `msg:<id>`, que
    a rotina usa pra nunca repetir. Situacoes: desligado | modo_teste |
    numero_sem_whatsapp | indeterminado | nao_enviado | enviado | falhou.
    `indeterminado` = o gateway nao soube dizer se o numero existe: nada e
    gravado, a rotina tenta na proxima rodada. Com clientes.forcar_destino
    a mensagem vai pra esse numero com o destino real na primeira linha.
    `destino_forcado` (tela de Notificacoes) troca o clientes.forcar_destino
    so nesta chamada: numero = copia de piloto (gravada com origem propria,
    nao conta como recebido), "" = envio real; None = vale o config."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not _canal_clientes_ok(config, destino_forcado) or not telefone:
            return "desligado"
        texto = texto_cliente_sem_resposta(chamado_id, link)
        assinatura = f"msg:{msg_id}"
        forcar = _cfg_clientes(config).get("forcar_destino") if destino_forcado is None else destino_forcado
        destino = re.sub(r"\D", "", str(forcar or ""))
        origem = ORIGEM_CLIENTE
        if destino:
            texto = f"[teste → +{telefone}]\n{texto}"
            if destino_forcado:
                origem = ORIGEM_CLIENTE_PILOTO
        else:
            destino = telefone
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                logger.warning(f"WhatsApp nao enviado (chamado #{chamado_id}): gateway nao confirmou o numero.")
                return "indeterminado"
            if not existe:
                _registrar_sem_whatsapp(kw.get("conn"), kw.get("agora"), assinatura, origem)
                logger.info(f"WhatsApp nao enviado (chamado #{chamado_id}): numero sem WhatsApp.")
                return "numero_sem_whatsapp"
        return despachar(config, origem, "chamado", texto, assinatura, modo_teste=modo_teste,
                         grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_cliente_fora_dia_fixo(codigo: str, telefone: str, texto: str, config: dict,
                                 modo_teste: bool = False, destino_forcado: str | None = None, **kw) -> str:
    """Aviso direto ao embarcador (roteirizacao/notificar_fora_dia_fixo.py):
    data escolhida fora do dia de visita virou envio dedicado. Sem janela de
    repeticao (origem de cliente): quem chama garante um aviso por pedido.
    Com clientes.forcar_destino a mensagem vai pra esse numero com o destino
    real na primeira linha. `destino_forcado` (tela de Notificacoes) troca o
    clientes.forcar_destino so nesta chamada: numero = copia de piloto
    (origem propria, teto do piloto), "" = envio real; None = vale o config."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not _canal_clientes_ok(config, destino_forcado) or not telefone:
            return "desligado"
        forcar = _cfg_clientes(config).get("forcar_destino") if destino_forcado is None else destino_forcado
        destino = re.sub(r"\D", "", str(forcar or ""))
        origem = ORIGEM_CLIENTE
        if destino:
            texto = f"[teste → +{telefone}]\n{texto}"
            if destino_forcado:
                origem = ORIGEM_FORA_DIA_FIXO_PILOTO
        else:
            destino = telefone
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                logger.warning(f"WhatsApp nao enviado (fora do dia fixo {codigo}): gateway nao confirmou o numero.")
                return "indeterminado"
            if not existe:
                logger.info(f"WhatsApp nao enviado (fora do dia fixo {codigo}): numero sem WhatsApp.")
                return "numero_sem_whatsapp"
        return despachar(config, origem, "fora_dia_fixo", texto, f"fora_dia_fixo:{codigo}",
                         modo_teste=modo_teste, grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_cliente_ciencia_dedicado(assinatura: str, telefone: str, texto: str, config: dict,
                                    modo_teste: bool = False, destino_forcado: str | None = None, **kw) -> str:
    """Aviso e lembretes da ciencia do dedicado (notificar_ciencia_dedicado.py).
    Mesmo comportamento de avisar_cliente_fora_dia_fixo (teto dos clientes, copia
    de piloto na origem do fora do dia fixo), com a `assinatura` de quem chama:
    os lembretes se repetem por desenho, entao ela distingue cada rodada.
    Situacoes: desligado | modo_teste | numero_sem_whatsapp | indeterminado |
    teto | canal_em_pausa | nao_enviado | enviado | falhou (teto e pausa com nome
    proprio, como em avisar_motorista_link_atualizacao)."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not _canal_clientes_ok(config, destino_forcado) or not telefone:
            return "desligado"
        forcar = _cfg_clientes(config).get("forcar_destino") if destino_forcado is None else destino_forcado
        destino = re.sub(r"\D", "", str(forcar or ""))
        origem = ORIGEM_CLIENTE
        if destino:
            texto = f"[teste → +{telefone}]\n{texto}"
            if destino_forcado:
                origem = ORIGEM_FORA_DIA_FIXO_PILOTO
        else:
            destino = telefone
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                logger.warning(f"WhatsApp nao enviado ({assinatura}): gateway nao confirmou o numero.")
                return "indeterminado"
            if not existe:
                logger.info(f"WhatsApp nao enviado ({assinatura}): numero sem WhatsApp.")
                return "numero_sem_whatsapp"
        situacao = despachar(config, origem, "ciencia_dedicado", texto, assinatura,
                             modo_teste=modo_teste, grupo_id=f"{destino}@c.us", **kw)
        if situacao == "nao_enviado":
            motivo = _motivo_da_ultima_recusa(kw.get("conn"), origem, assinatura)
            situacao = {MOTIVO_TETO: "teto", MOTIVO_CANAL_EM_PAUSA: "canal_em_pausa"}.get(motivo, situacao)
        return situacao
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_cliente_cadastro(cnpj: str, telefone: str, texto: str, assinatura: str, config: dict,
                            modo_teste: bool = False, destino_forcado: str | None = None, **kw) -> str:
    """Convite do pre-cadastro automatico (embarcadores_stokki.py): link pra
    completar o cadastro no portal. Quem chama garante uma tentativa por
    convite (assinatura cadastro:<cnpj>:convite|reenvio). Com
    forcar_destino a mensagem vai pra esse numero com o destino real na
    primeira linha. Trava propria em cadastro_embarcador.forcar_destino_whatsapp
    (Hugo, 17/10: liberar so o convite); ausente, vale clientes.forcar_destino.
    `destino_forcado` (tela de Notificacoes) troca isso so nesta chamada:
    numero = copia de piloto, "" = envio real; None = vale o config."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not _canal_clientes_ok(config, destino_forcado) or not telefone:
            return "desligado"
        cfg_cad = (config or {}).get("cadastro_embarcador") or {}
        if destino_forcado is not None:
            forcar = destino_forcado
        else:
            forcar = (cfg_cad["forcar_destino_whatsapp"] if "forcar_destino_whatsapp" in cfg_cad
                      else _cfg_clientes(config).get("forcar_destino"))
        destino = re.sub(r"\D", "", str(forcar or ""))
        origem = ORIGEM_CLIENTE
        if destino:
            texto = f"[teste → +{telefone}]\n{texto}"
            if destino_forcado:
                origem = ORIGEM_CADASTRO_PILOTO
        else:
            destino = telefone
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                logger.warning(f"WhatsApp nao enviado (cadastro {cnpj}): gateway nao confirmou o numero.")
                return "indeterminado"
            if not existe:
                logger.info(f"WhatsApp nao enviado (cadastro {cnpj}): numero sem WhatsApp.")
                return "numero_sem_whatsapp"
        return despachar(config, origem, "cadastro", texto, assinatura, modo_teste=modo_teste,
                         grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_motorista_boas_vindas(cadastro_id: int, telefone: str, texto: str, config: dict,
                                 modo_teste: bool = False, **kw) -> str:
    """Boas-vindas ao motorista novo (cadastro pelo link). Mensagem individual,
    uma tentativa por cadastro (assinatura cadastro_link:<id>:boas_vindas).
    Piloto: cadastro_motorista_link.forcar_destino_whatsapp com numero manda
    pra la com o destino real na primeira linha; presente e vazio ("") = envio
    real. Chave ausente: vale clientes.forcar_destino; se esse tambem faltar
    ou estiver vazio, devolve "desligado" (esquecer a chave nao libera o envio).
    Nao depende de whatsapp_notificacoes.clientes.ativo (canal dos clientes)."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not telefone or not gateway_clientes_ok(config):
            return "desligado"
        if len(telefone) in (10, 11):
            telefone = "55" + telefone
        cfg_cad = (config or {}).get("cadastro_motorista_link") or {}
        if "forcar_destino_whatsapp" in cfg_cad:
            destino = re.sub(r"\D", "", str(cfg_cad["forcar_destino_whatsapp"] or ""))
        else:
            destino = re.sub(r"\D", "", str(_cfg_clientes(config).get("forcar_destino") or ""))
            if not destino:
                logger.info(f"WhatsApp nao enviado (motorista {cadastro_id}): forcar_destino_whatsapp ausente.")
                return "desligado"
        if destino:
            texto = f"[teste → +{telefone}]\n{texto}"
        else:
            destino = telefone
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                logger.warning(f"WhatsApp nao enviado (motorista {cadastro_id}): gateway nao confirmou o numero.")
                return "indeterminado"
            if not existe:
                logger.info(f"WhatsApp nao enviado (motorista {cadastro_id}): numero sem WhatsApp.")
                return "numero_sem_whatsapp"
        return despachar(config, ORIGEM_MOTORISTA, "boas_vindas", texto, f"cadastro_link:{cadastro_id}:boas_vindas",
                         modo_teste=modo_teste, grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def oferta_motorista_envio_real(config: dict | None) -> bool:
    """True quando o WhatsApp de oferta vai pro numero do proprio motorista: a chave
    api_motorista.rota_sem_aceite.forcar_destino_whatsapp existe e esta vazia. Com numero (piloto) ou
    ausente, quem avisa todo mundo (nucleo/push_ofertas.py) fica so no piloto, senao o numero de teste
    receberia uma copia por motorista."""
    cfg_oferta = ((config or {}).get("api_motorista") or {}).get("rota_sem_aceite") or {}
    return "forcar_destino_whatsapp" in cfg_oferta and not re.sub(r"\D", "", str(cfg_oferta["forcar_destino_whatsapp"] or ""))


def avisar_motorista_oferta(oferta_id: int, agent_id: int, telefone: str, texto: str, config: dict,
                            modo_teste: bool = False, assinatura: str | None = None,
                            confirmada: bool = False, **kw) -> str:
    """Rota ofertada, mensagem particular ao motorista (uma por oferta e motorista:
    assinatura oferta_rota:<oferta>:<agente>; `assinatura` troca, pra quem ainda nao e
    motorista -- fila do link divulgado em grupos). Mesma trava do boas-vindas, com a chave
    api_motorista.rota_sem_aceite.forcar_destino_whatsapp: numero = piloto (so pra la,
    destino real na 1a linha); "" = envio real; ausente = clientes.forcar_destino, e
    sem ele devolve "desligado" (esquecer a chave nao libera o envio).

    `confirmada` (comunicado de rota confirmada, nucleo/escolha_oferta.py; Hugo, 24/12: vale
    pra todo motorista): vai pro numero do motorista sem olhar a chave de piloto, com origem e
    teto proprios (ORIGEM_ROTA_CONFIRMADA). So sai depois do clique "Confirmar motorista" da equipe."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not telefone or not gateway_clientes_ok(config):
            return "desligado"
        if len(telefone) in (10, 11):
            telefone = "55" + telefone
        cfg_oferta = ((config or {}).get("api_motorista") or {}).get("rota_sem_aceite") or {}
        if confirmada:
            destino = ""
        elif "forcar_destino_whatsapp" in cfg_oferta:
            destino = re.sub(r"\D", "", str(cfg_oferta["forcar_destino_whatsapp"] or ""))
        else:
            destino = re.sub(r"\D", "", str(_cfg_clientes(config).get("forcar_destino") or ""))
            if not destino:
                return "desligado"
        if destino:
            texto = f"[teste → +{telefone}]\n{texto}"
        else:
            destino = telefone
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                return "indeterminado"
            if not existe:
                return "numero_sem_whatsapp"
        return despachar(config, ORIGEM_ROTA_CONFIRMADA if confirmada else ORIGEM_OFERTA_MOTORISTA,
                         "rota_confirmada" if confirmada else "rota_disponivel", texto, assinatura or f"oferta_rota:{oferta_id}:{agent_id}",
                         modo_teste=modo_teste, grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def texto_escala_motorista(nome: str, data_alvo, rotas: list[dict], hoje=None) -> str:
    """Informativo ao motorista escalado no dia (botao do /planejamento). `rotas`: [{rotulo, paradas,
    saida}] (saida "HH:MM" ou None); a regiao (zona) nao entra no texto (Hugo, 14/12). `hoje` so existe
    pra teste."""
    from datetime import date as _date
    hoje = hoje or _date.today()
    dias = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
    dia = f"{dias[data_alvo.weekday()]}, {data_alvo:%d/%m}"
    quando = {1: f"amanhã ({dia})", 0: f"hoje ({dia})"}.get((data_alvo - hoje).days, dia)
    linhas = [f"Olá, *{_uma_linha(nome, 30) or 'motorista'}*! 👋",
              f"Você está escalado *{quando}* na Fresh Log.", ""]
    for r in rotas:
        linhas.append(f"🚚 *{r['rotulo']}*")
        linhas.append(f"• Paradas: {r['paradas']}")
        if r.get("saida"):
            linhas.append(f"• Saída: {r['saida']}")
        linhas.append("")
    linhas.append("📲 O roteiro completo está no app.")
    linhas.append("Responda ✅ para confirmar que viu.")
    return "\n".join(linhas)


def texto_sem_rota_motorista(nome: str, data_alvo, hoje=None) -> str:
    """Aviso a quem confirmou presenca na data e ficou sem rota (botao do /planejamento, Hugo 14/12).
    `hoje` so existe pra teste."""
    from datetime import date as _date
    hoje = hoje or _date.today()
    dias = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
    dia = f"{dias[data_alvo.weekday()]}, {data_alvo:%d/%m}"
    quando = {1: f"*Amanhã ({dia})*", 0: f"*Hoje ({dia})*"}.get(
        (data_alvo - hoje).days, f"*{'No' if data_alvo.weekday() >= 5 else 'Na'} {dia}*")
    return (f"Olá, *{_uma_linha(nome, 30) or 'motorista'}*! 👋\n"
            f"{quando} você não tem rota na Fresh Log.\n\n"
            "Obrigado por confirmar a disponibilidade. Se surgir alguma rota, avisamos por aqui.")


def avisar_motorista_escala(data_alvo, agent_id: int, telefone: str, texto: str, config: dict,
                            modo_teste: bool = False, **kw) -> str:
    """Informativo de escala, mensagem particular ao motorista (assinatura escala:<data>:<agente>:<hash do
    texto>, entao o mesmo texto nao sai duas vezes na janela e uma rota alterada pode ser reavisada).
    Quem decide piloto ou real e a chave escala_motoristas.envio_real da tela /liberacoes: ligada = vai
    pro telefone do motorista; desligada (padrao) = piloto, so pro numero de teste
    (escala_motoristas.forcar_destino_whatsapp, senao clientes.forcar_destino), com o destino real na
    1a linha. Piloto sem numero de teste devolve "desligado" (nunca vira envio real por engano).
    Devolve: desligado | modo_teste | enviado | falhou | nao_enviado | numero_sem_whatsapp | indeterminado."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not telefone or not gateway_clientes_ok(config):
            return "desligado"
        if len(telefone) in (10, 11):
            telefone = "55" + telefone
        if chaves_sistema.ligado(config, "escala_motoristas.envio_real"):
            destino = telefone
        else:
            cfg_escala = (config or {}).get("escala_motoristas") or {}
            destino = (re.sub(r"\D", "", str(cfg_escala.get("forcar_destino_whatsapp") or ""))
                       or re.sub(r"\D", "", str(_cfg_clientes(config).get("forcar_destino") or "")))
            if not destino:
                return "desligado"
            texto = f"[teste → +{telefone}]\n{texto}"
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                return "indeterminado"
            if not existe:
                return "numero_sem_whatsapp"
        assinatura = f"escala:{data_alvo.isoformat()}:{agent_id}:{hashlib.md5(texto.encode('utf-8')).hexdigest()[:8]}"
        return despachar(config, ORIGEM_ESCALA_MOTORISTA, "escala", texto, assinatura,
                         modo_teste=modo_teste, grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def texto_link_atualizacao(primeiro_nome: str, link: str, expira) -> str:
    """Mensagem do link de atualizacao cadastral (texto fixo do desenho, secao 4).
    `expira`: date ou datetime."""
    return (f"Olá, {primeiro_nome}! Estamos atualizando o cadastro dos motoristas da Fresh Log. "
            f"Preencha pelo link (leva 5 minutos, tenha CNH e documento do veículo em mãos): {link}. "
            f"Vale até {expira:%d/%m}.")


def destino_link_atualizacao(config: dict) -> str | None:
    """Trava do envio do link de atualizacao (atualizacao_motoristas.forcar_destino_whatsapp):
    None = desligado (chave ausente, nula ou sem digitos), numero = piloto (so pra la),
    "" = envio real no grupo do motorista. Esquecer ou errar a chave nunca libera o envio."""
    cfg_atu = (config or {}).get("atualizacao_motoristas") or {}
    if "forcar_destino_whatsapp" not in cfg_atu or cfg_atu["forcar_destino_whatsapp"] is None:
        return None
    bruto = str(cfg_atu["forcar_destino_whatsapp"]).strip()
    digitos = re.sub(r"\D", "", bruto)
    if bruto and not digitos:
        return None
    return digitos


def _motivo_da_ultima_recusa(conn, origem: str, assinatura: str) -> str | None:
    fechar = conn is None
    if fechar:
        conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        row = conn.execute("SELECT motivo FROM notificacoes_whatsapp WHERE origem = ? AND assinatura = ? "
                           "AND situacao = 'nao_enviado' ORDER BY id DESC LIMIT 1", (origem, assinatura)).fetchone()
        return row[0] if row else None
    finally:
        if fechar:
            conn.close()


def avisar_motorista_link_atualizacao(link_id: int, grupo_id: str, grupo_nome: str, texto: str, config: dict,
                                      modo_teste: bool = False, **kw) -> tuple[str, bool]:
    """Manda o link de atualizacao no grupo do motorista. Devolve (situacao, piloto).
    Situacoes: desligado | modo_teste | enviado | falhou | teto | canal_em_pausa |
    nao_enviado (despachar so devolve 'nao_enviado' pra teto, pausa e repeticao; aqui
    teto e pausa saem com nome proprio pro lote saber que deve parar). Uma mensagem por
    link (assinatura link_atualizacao:<id>). Piloto = forcar_destino_whatsapp com numero:
    vai pra la com '[teste -> grupo X]' na frente; presente e vazio = grupo real; ausente
    = 'desligado'. Nao depende de whatsapp_notificacoes.clientes.ativo."""
    try:
        destino = destino_link_atualizacao(config)
        if destino is None or not grupo_id or not gateway_clientes_ok(config):
            return "desligado", False
        piloto = bool(destino)
        if piloto:
            texto = f"[teste → grupo {grupo_nome}]\n{texto}"
        origem = ORIGEM_MOTORISTA_ATUALIZACAO_PILOTO if piloto else ORIGEM_MOTORISTA_ATUALIZACAO
        assinatura = f"link_atualizacao:{link_id}"
        situacao = despachar(config, origem, "link_atualizacao", texto, assinatura, modo_teste=modo_teste,
                             grupo_id=f"{destino}@c.us" if piloto else grupo_id, **kw)
        if situacao == "nao_enviado":
            motivo = _motivo_da_ultima_recusa(kw.get("conn"), origem, assinatura)
            situacao = {MOTIVO_TETO: "teto", MOTIVO_CANAL_EM_PAUSA: "canal_em_pausa"}.get(motivo, situacao)
        return situacao, piloto
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou", False


def grupo_logistica(config: dict) -> str | None:
    """Grupo ALERTA LOGISTICA (whatsapp_notificacoes.grupo_logistica_id); sem ele, o grupo interno
    (grupo_id) que o despachar usa quando nao recebe destino."""
    cfg = (config or {}).get("whatsapp_notificacoes") or {}
    return cfg.get("grupo_logistica_id") or cfg.get("grupo_id") or None


def grupos_piloto(config: dict) -> set[str]:
    """Grupos de assistente_whatsapp.grupos_piloto (vazio ou ausente = nenhum listado)."""
    lista = ((config or {}).get("assistente_whatsapp") or {}).get("grupos_piloto") or []
    return {g for g in (str(item).strip() for item in lista) if g}


def envio_real_no_grupo(config: dict, grupo_id: str) -> bool:
    """O aviso da espera/assistente sai no proprio grupo? Trava espera_cliente.forcar_destino_whatsapp
    vazia, ou grupo listado em grupos_piloto com assistente_whatsapp.ativo ligada (mesmo com a trava em
    numero). False com a trava ausente ou sem gateway."""
    from nucleo import espera_cliente  # import tardio: evita ciclo
    destino = espera_cliente.destino_whatsapp(config)
    if destino is None or not grupo_id or not gateway_clientes_ok(config):
        return False
    return not destino or (espera_cliente.assistente_ligado(config) and grupo_id in grupos_piloto(config))


def _aplicar_trava_espera(config: dict, grupo_id: str, grupo_nome: str, texto: str) -> tuple[str, str, bool] | None:
    """Trava espera_cliente.forcar_destino_whatsapp -> (destino, texto, piloto); None = nao manda.
    Quem recebe no proprio grupo e envio_real_no_grupo que diz."""
    from nucleo import espera_cliente  # import tardio: evita ciclo
    if envio_real_no_grupo(config, grupo_id):
        return grupo_id, texto, False
    destino = espera_cliente.destino_whatsapp(config)
    if not destino or not grupo_id or not gateway_clientes_ok(config):
        return None
    return f"{destino}@c.us", f"[teste → grupo {grupo_nome}]\n{texto}", True


def avisar_espera(espera_id: int, etapa: str, grupo_id: str, grupo_nome: str, texto: str, config: dict,
                  modo_teste: bool = False, **kw) -> str:
    """Manda o aviso/cobranca de espera no grupo (do embarcador ou do motorista). Situacoes:
    desligado | modo_teste | enviado | falhou | nao_enviado. Uma mensagem por espera e etapa
    (assinatura espera:<id>:<etapa>). Chave espera_cliente.ativo desligada = desligado, mesmo para
    espera ja aberta. Trava: espera_cliente.forcar_destino_whatsapp (ausente = desligado, numero =
    piloto com '[teste -> grupo X]' na frente, "" = grupo real; grupo de grupos_piloto, com o
    assistente ligado, = o proprio grupo). Nunca levanta."""
    try:
        from nucleo import espera_cliente  # import tardio: evita ciclo
        if not chaves_sistema.ligado(config, espera_cliente.CHAVE):
            return "desligado"
        envio = _aplicar_trava_espera(config, grupo_id, grupo_nome, texto)
        if envio is None:
            return "desligado"
        destino, texto, piloto = envio
        origem = ORIGEM_ESPERA_PILOTO if piloto else ORIGEM_ESPERA
        return despachar(config, origem, "espera_cliente", texto, f"espera:{espera_id}:{etapa}",
                         modo_teste=modo_teste, grupo_id=destino, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_assistente(assinatura: str, grupo_id: str, grupo_nome: str, texto: str, config: dict,
                      modo_teste: bool = False, **kw) -> str:
    """Mensagem do agente do assistente. Mesmas situacoes e trava de avisar_espera
    (espera_cliente.forcar_destino_whatsapp), mas so exige a chave assistente_whatsapp.ativo; quem chama ja
    conferiu assistente_whatsapp.envio_real. Assinatura assistente:<assinatura>. O texto sai sempre com o
    "Assistente Fresh Log" no fim. Nunca levanta."""
    try:
        from nucleo import espera_cliente  # import tardio: evita ciclo
        if not espera_cliente.assistente_ligado(config):
            return "desligado"
        if not texto.endswith(espera_cliente.ASSINATURA):
            texto += espera_cliente.ASSINATURA
        envio = _aplicar_trava_espera(config, grupo_id, grupo_nome, texto)
        if envio is None:
            return "desligado"
        destino, texto, _ = envio
        return despachar(config, ORIGEM_ASSISTENTE, "assistente_whatsapp", texto, f"assistente:{assinatura}",
                         modo_teste=modo_teste, grupo_id=destino, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


_ROTULO_DOCUMENTO_PENDENTE = {"cnh": "CNH", "crlv": "documento do veículo (CRLV)", "selfie": "selfie",
                              "antt": "ANTT", "residencia": "comprovante de residência"}
_ROTULO_CAMPO_PENDENTE = {"PIX": "chave PIX", "nascimento": "data de nascimento"}


def texto_pendencias_motorista(primeiro_nome: str, documentos: list, campos: list, link: str, expira) -> str:
    """Mensagem pessoal com o que falta no cadastro do motorista e o link pessoal de atualizacao.
    `documentos`/`campos` vem de atualizacao_motorista.pendencias. `expira`: date ou datetime."""
    linhas = [f"Olá, {primeiro_nome}! Aqui é a Fresh Log. Seu cadastro de motorista está com pendências:"]
    if documentos:
        linhas.append("• Documentos: " + ", ".join(_ROTULO_DOCUMENTO_PENDENTE.get(d, d) for d in documentos))
    if campos:
        linhas.append("• Dados: " + ", ".join(_ROTULO_CAMPO_PENDENTE.get(c, c) for c in campos))
    linhas.append(f"Preencha pelo link (uns 5 minutos, com os documentos em mãos): {link}")
    linhas.append(f"O link vale até {expira:%d/%m}.")
    return "\n".join(linhas)


def avisar_motorista_pendencias_privado(link_id: int, telefone: str, nome: str, texto: str, config: dict,
                                        modo_teste: bool = False, assinatura: str | None = None, **kw) -> tuple[str, bool]:
    """Manda a mensagem de pendencias NO PRIVADO do motorista (nao no grupo). Devolve (situacao, piloto).
    Mesma trava do envio em grupo (atualizacao_motoristas.forcar_destino_whatsapp): ausente = 'desligado',
    numero = piloto (vai pra la com '[teste -> nome]' na frente), '' = envio real. Real confere antes
    se o numero tem WhatsApp. Mesma origem e teto diario do envio em grupo; uma mensagem por link."""
    try:
        destino = destino_link_atualizacao(config)
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if destino is None or not telefone or not gateway_clientes_ok(config):
            return "desligado", False
        if len(telefone) in (10, 11):
            telefone = "55" + telefone
        piloto = bool(destino)
        if piloto:
            texto = f"[teste → {nome} +{telefone}]\n{texto}"
        elif not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), telefone)
            if existe is None:
                return "indeterminado", False
            if not existe:
                return "numero_sem_whatsapp", False
        origem = ORIGEM_MOTORISTA_ATUALIZACAO_PILOTO if piloto else ORIGEM_MOTORISTA_ATUALIZACAO
        assinatura = assinatura or f"link_atualizacao:{link_id}"
        situacao = despachar(config, origem, "link_atualizacao", texto, assinatura, modo_teste=modo_teste,
                             grupo_id=f"{destino or telefone}@c.us", **kw)
        if situacao == "nao_enviado":
            motivo = _motivo_da_ultima_recusa(kw.get("conn"), origem, assinatura)
            situacao = {MOTIVO_TETO: "teto", MOTIVO_CANAL_EM_PAUSA: "canal_em_pausa"}.get(motivo, situacao)
        return situacao, piloto
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou", False


def destino_aviso_app(config: dict) -> str | None:
    """Trava dos avisos ao motorista do PWA (avisos_app_motoristas.forcar_destino_whatsapp):
    None = desligado (chave ausente, nula ou sem digitos), numero = piloto (so pra la),
    "" = envio real no privado do motorista. Esquecer ou errar a chave nunca libera o envio."""
    cfg_app = (config or {}).get("avisos_app_motoristas") or {}
    if "forcar_destino_whatsapp" not in cfg_app or cfg_app["forcar_destino_whatsapp"] is None:
        return None
    bruto = str(cfg_app["forcar_destino_whatsapp"]).strip()
    digitos = re.sub(r"\D", "", bruto)
    if bruto and not digitos:
        return None
    return digitos


def avisar_motorista_app_privado(nome: str, telefone: str | None, texto: str, config: dict, tipo: str,
                                 assinatura: str, modo_teste: bool = False, **kw) -> tuple[str, bool]:
    """Aviso NO PRIVADO do motorista que usa o app pelo navegador (PWA/iPhone), que nao recebe push.
    Devolve (situacao, piloto). Situacoes: desligado | modo_teste | enviado | falhou | teto |
    canal_em_pausa | numero_sem_whatsapp | indeterminado | nao_enviado.
    Piloto (trava com numero): vai so pra la, com '[teste -> nome +tel]' na frente, e NAO exige
    telefone do motorista (usuario de teste). Real ("") confere se o numero tem WhatsApp.
    Origem e teto proprios (avisos_app_motoristas.teto_diario, padrao 40)."""
    try:
        destino = destino_aviso_app(config)
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if len(telefone) in (10, 11):
            telefone = "55" + telefone
        if destino is None or not gateway_clientes_ok(config) or (not destino and not telefone):
            return "desligado", False
        piloto = bool(destino)
        if piloto:
            texto = f"[teste → {nome} {'+' + telefone if telefone else '(sem telefone)'}]\n{texto}"
        elif not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), telefone)
            if existe is None:
                return "indeterminado", False
            if not existe:
                return "numero_sem_whatsapp", False
        origem = ORIGEM_AVISO_APP_PILOTO if piloto else ORIGEM_AVISO_APP
        situacao = despachar(config, origem, tipo, texto, assinatura, modo_teste=modo_teste,
                             grupo_id=f"{destino or telefone}@c.us", **kw)
        if situacao == "nao_enviado":
            motivo = _motivo_da_ultima_recusa(kw.get("conn"), origem, assinatura)
            situacao = {MOTIVO_TETO: "teto", MOTIVO_CANAL_EM_PAUSA: "canal_em_pausa"}.get(motivo, situacao)
        return situacao, piloto
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou", False


def avisar_atendimento_pedido_grupo(cadastro_id: int, texto: str, config: dict,
                                    modo_teste: bool = False, **kw) -> str:
    """Pedido de criacao do grupo do motorista novo, no privado do Atendimento
    (cadastro_motorista_link.atendimento_whatsapp; ausente = "desligado").
    Uma tentativa por cadastro (assinatura cadastro_link:<id>:pedido_grupo).
    Mesma trava de piloto das boas-vindas: forcar_destino_whatsapp com numero
    manda pra la com o destino real na primeira linha; "" = envio real;
    ausente vale clientes.forcar_destino e, sem ele, nao manda."""
    try:
        cfg_cad = (config or {}).get("cadastro_motorista_link") or {}
        atendimento = re.sub(r"\D", "", str(cfg_cad.get("atendimento_whatsapp") or ""))
        if not atendimento or not gateway_clientes_ok(config):
            return "desligado"
        if len(atendimento) in (10, 11):
            atendimento = "55" + atendimento
        if "forcar_destino_whatsapp" in cfg_cad:
            destino = re.sub(r"\D", "", str(cfg_cad["forcar_destino_whatsapp"] or ""))
        else:
            destino = re.sub(r"\D", "", str(_cfg_clientes(config).get("forcar_destino") or ""))
            if not destino:
                logger.info(f"WhatsApp nao enviado (pedido de grupo {cadastro_id}): forcar_destino_whatsapp ausente.")
                return "desligado"
        if destino:
            texto = f"[teste → +{atendimento}]\n{texto}"
        else:
            destino = atendimento
        return despachar(config, ORIGEM_MOTORISTA, "pedido_grupo", texto, f"cadastro_link:{cadastro_id}:pedido_grupo",
                         modo_teste=modo_teste, grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_cliente_transportadora(cnpj: str, telefone: str, texto: str, assinatura: str, config: dict,
                                  modo_teste: bool = False, destino_forcado: str | None = None, **kw) -> str:
    """Aviso ao embarcador de transportadora desconhecida
    (consulta_transportadora.py): link pra informar como ela atende. Quem
    chama garante uma tentativa por consulta/dia. Trava propria em
    consulta_transportadora.forcar_destino_whatsapp (Hugo, 23/10: envio real
    desde o inicio); chave presente vale mesmo vazia, ausente vale
    clientes.forcar_destino. `destino_forcado` (tela de Notificacoes) troca
    isso so nesta chamada: numero = copia de piloto, "" = envio real; None =
    vale o config."""
    try:
        telefone = re.sub(r"\D", "", str(telefone or ""))
        if not _canal_clientes_ok(config, destino_forcado) or not telefone:
            return "desligado"
        cfg_ct = (config or {}).get("consulta_transportadora") or {}
        if destino_forcado is not None:
            forcar = destino_forcado
        else:
            forcar = (cfg_ct["forcar_destino_whatsapp"] if "forcar_destino_whatsapp" in cfg_ct
                      else _cfg_clientes(config).get("forcar_destino"))
        destino = re.sub(r"\D", "", str(forcar or ""))
        origem = ORIGEM_CLIENTE
        if destino:
            texto = f"[teste → +{telefone}]\n{texto}"
            if destino_forcado:
                origem = ORIGEM_TRANSPORTADORA_PILOTO
        else:
            destino = telefone
        if not modo_teste:
            existe = integracao_openwa.numero_existe(_cfg(config), destino)
            if existe is None:
                logger.warning(f"WhatsApp nao enviado (transportadora {cnpj}): gateway nao confirmou o numero.")
                return "indeterminado"
            if not existe:
                logger.info(f"WhatsApp nao enviado (transportadora {cnpj}): numero sem WhatsApp.")
                return "numero_sem_whatsapp"
        return despachar(config, origem, "consulta_transportadora", texto, assinatura,
                         modo_teste=modo_teste, grupo_id=f"{destino}@c.us", **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_alerta_transportadora(transportadora: str, embarcador: str, n_pedidos: int, dias: int,
                                 link_tela: str, config: dict, consulta_id: int | None = None,
                                 modo_teste: bool = False, **kw) -> str:
    """Pro grupo de alertas: consulta de transportadora sem resposta
    (lembrar_consultas_transportadora.py). Quem chama garante 1 vez por consulta."""
    try:
        return despachar(config, "consulta_transportadora", "alerta_transportadora",
                         texto_alerta_transportadora(transportadora, embarcador, n_pedidos, dias, link_tela),
                         f"alerta_transportadora:{consulta_id}", modo_teste=modo_teste, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_chamado(chamado: dict, link: str, config: dict, **kw) -> str:
    """Chamado que passou a depender de gente (portal_cliente/chamados.py).
    Vai pro grupo do atendimento, NUNCA pro de alertas; um aviso por chamado
    dentro da janela de repeticao."""
    try:
        if not chamados_ligado(config):
            return "desligado"
        return despachar(config, "atendimento", "chamado", texto_chamado(chamado, link, kw.get("agora")),
                         f"chamado:{chamado['id']}", grupo_id=_cfg(config)["grupo_atendimento_id"], **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_alteracao_entrega(info: dict, config: dict, **kw) -> str:
    """Alteração de entrega feita pelo cliente no portal: grupo do atendimento,
    uma mensagem por alteração (sem janela de repetição)."""
    try:
        if not chamados_ligado(config):
            return "desligado"
        return despachar(config, "atendimento", "alteracao_entrega", texto_alteracao_entrega(info, kw.get("agora")),
                         grupo_id=_cfg(config)["grupo_atendimento_id"], **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_informativo_mensal(titulo_mes: str, feriados: list, link: str, config: dict,
                              modo_teste: bool = False, **kw) -> str:
    """Dia 1 (gerar_informativo_mensal.py): uma mensagem por mês no grupo."""
    try:
        return despachar(config, "informativo_mensal", "informativo_mensal",
                         texto_informativo_mensal(titulo_mes, feriados, link, kw.get("agora")),
                         assinatura=f"informativo:{titulo_mes}", modo_teste=modo_teste, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def texto_resumo_email(corpo: str) -> str:
    """Corpo do e-mail 'Resumo do e-mail' (ja escrito no formato do WhatsApp
    pela rotina na nuvem): so arruma espacos e corta em MAX_RESUMO_EMAIL."""
    linhas = [linha.rstrip() for linha in str(corpo or "").replace("\r\n", "\n").split("\n")]
    texto = re.sub(r"\n{3,}", "\n\n", "\n".join(linhas)).strip()
    if len(texto) <= MAX_RESUMO_EMAIL:
        return texto
    fim = "…\nO resto está no e-mail."
    return texto[:MAX_RESUMO_EMAIL - len(fim)].rstrip() + fim


def avisar_resumo_email(corpo: str, data, config: dict, modo_teste: bool = False, **kw) -> str:
    """Um resumo por dia no grupo whatsapp_notificacoes.grupo_resumo_email_id
    (sem o grupo, desligado). Sem limite de tempo na repeticao: o timer roda
    varias vezes de manha ate achar o e-mail."""
    try:
        grupo = _cfg(config).get("grupo_resumo_email_id")
        texto = texto_resumo_email(corpo)
        if not grupo or not texto:
            return "desligado" if not grupo else "nao_relevante"
        origem, assinatura = "resumo_email", f"resumo_email:{data.isoformat()}"
        if _cfg(config).get("ativo") and not modo_teste and _ja_enviada_alguma_vez(kw.get("conn"), origem, assinatura):
            return "ja_enviado"
        return despachar(config, origem, "resumo_email", texto, assinatura, modo_teste=modo_teste,
                         grupo_id=grupo, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"


def avisar_clientes_agenda(novos: int, total: int, link: str, config: dict, modo_teste: bool = False, **kw) -> str:
    """Pendentes novos da rodada de marcar_clientes_agenda.py, uma mensagem
    por rodada, so quando entrou alguem."""
    try:
        if not novos:
            return "nao_relevante"
        return despachar(config, "marcar_clientes_agenda", "clientes_agenda",
                         texto_clientes_agenda(novos, total, link, kw.get("agora")), modo_teste=modo_teste, **kw)
    except Exception as exc:
        logger.warning(f"Falha na notificacao por WhatsApp (nao afeta a rotina): {exc}")
        return "falhou"

# -*- coding: utf-8 -*-
"""
agentes.py

Registro de todos os agentes/scripts do agente_stokki_eventos que
podem ser disparados e acompanhados pelo painel web -- pedido do
Hugo, 03/08: "rodar e acompanhar o processamento numa tela web mais
amigável que o cmd".

Cada entrada:
  id            -- identificador único (usado na URL)
  nome          -- nome amigável, mostrado no painel
  descricao     -- 1 frase do que o agente faz
  script        -- caminho do .py relativo à raiz do projeto
  cwd           -- diretório de trabalho relativo à raiz (onde o
                   script espera ser executado, mesma pasta do script
                   na maioria dos casos)
  suporta_teste -- se aceita rodar em modo de teste
  flag_teste    -- a flag exata de modo teste (varia entre agentes:
                   a maioria usa --modo-teste, um usa --teste)
  args_fixos    -- argumentos sempre incluídos (ex: relatório precisa
                   de --diario ou --semanal, não tem um modo "geral")
  parametros    -- (opcional) campos que o operador preenche na hora de
                   rodar e viram argumentos do script. Cada item:
                     campo  -- name do input no formulário / chave no JSON
                     rotulo -- texto mostrado ao lado do campo
                     tipo   -- hoje só "date" (input type=date, AAAA-MM-DD)
                     flag   -- flag do script que recebe o valor (ex: --data)
                     ajuda  -- tooltip
                   Vazio = o script usa o próprio padrão (a flag não é
                   passada). Pedido do Hugo, 16/09: escolher a data dos
                   romaneios em vez de sair sempre "hoje".
  categoria     -- agrupamento visual no painel
"""
import sys
from datetime import datetime

# agente_importacao_stokki é outro projeto/repositório inteiro (ver
# entrada abaixo) -- em produção roda na VPS em /opt/agente-importacao-stokki
# (migração 17/08), mas localmente (teste do painel no Windows) mora em
# C:\agente_importacao_stokki. Escolhe pelo SO onde o painel está rodando.
_RAIZ_IMPORTACAO_STOKKI = (
    r"C:\agente_importacao_stokki" if sys.platform == "win32" else "/opt/agente-importacao-stokki"
)

AGENTES = [
    {
        "id": "executar_tudo",
        "nome": "Executar Tudo",
        "descricao": "Pipeline completo: respostas de agendamento/insucesso, impressão, expedição e importação.",
        "script": "executar_tudo.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Pipeline principal",
    },
    {
        "id": "somente_importacao",
        "nome": "Somente Importação",
        "descricao": "Só a etapa de importação: resolve endereço/telefone/skill/agendamento e cria/atualiza no VUUPT.",
        "script": "pipeline.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Pipeline principal",
    },
    {
        "id": "atualizar_status_stokki",
        "nome": "Atualizar Status Stokki",
        "descricao": "Relê na Stokki a situação dos pedidos abertos (em aberto, separação, conferência, espera) "
                     "e atualiza o retrato que o planejamento usa. Não importa nada pra VUUPT.",
        "script": "pipeline.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": ["--so-status"],
        "categoria": "Pipeline principal",
    },
    {
        "id": "importar_novos",
        "nome": "Buscar Pedidos Novos",
        "descricao": "Lista os pedidos abertos na Stokki, importa só os que ainda não entraram no planejamento "
                     "e atualiza a situação dos demais. É o botão Atualizar do pool; roda sozinho a cada 5 min.",
        "script": "pipeline.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": ["--so-novos"],
        "timeout_minutos": 15,
        "categoria": "Pipeline principal",
    },
    {
        "id": "somente_expedicao",
        "nome": "Somente Expedição",
        "descricao": "Só a etapa de expedição: entregues com canhoto validado expedem na Stokki, insucessos são tratados à parte.",
        "script": "expedir_pedidos.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Pipeline principal",
    },
    {
        "id": "somente_impressao",
        "nome": "Somente Impressão",
        "descricao": "Só a Estação de Impressão: move pedidos faturados de 'Em espera' para 'Aguardando Transportador'.",
        "script": "somente_impressao.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Pipeline principal",
    },
    {
        "id": "verificar_duplicados_vuupt",
        "nome": "Verificar Pedidos Duplicados no VUUPT",
        "descricao": "Audita e cancela cópias sobressalentes não atribuídas de serviços duplicados no VUUPT.",
        "script": "verificar_pedidos_duplicados_vuupt.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Pipeline principal",
    },
    {
        "id": "atualizar_agendamentos",
        "nome": "Atualizar Agendamentos Confirmados",
        "descricao": "Aplica no VUUPT os agendamentos já confirmados por e-mail.",
        "script": "atualizar_agendamentos_confirmados.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Agendamento",
    },
    {
        "id": "ler_planilha_entregas_nuu",
        "nome": "Ler Planilha de Entregas (NUU)",
        "descricao": "Lê o ENTREGAS.xlsx que a NUU/Maria Dolores manda por e-mail: agendamento confirmado e endereço divergente por NF.",
        "script": "ler_planilha_entregas_nuu.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Agendamento",
    },
    # 28/11 (Hugo): o agente "Criar Rotas Diárias" (sem --gerar-rascunho, criava a rota direto na
    # VUUPT) saiu da tela. Rota so vai pra Vuupt pelo "Confirmar e enviar" do planejamento.
    {
        "id": "criar_rotas_diarias_rascunho",
        "nome": "Criar Rotas Diárias (Rascunho)",
        "descricao": "Mesmo cálculo de rotas de sempre, mas grava como RASCUNHO local (dados/dados.db) "
                    "em vez de criar direto na VUUPT -- pra testar/gerar rascunhos pra revisão no painel "
                    "de planejamento, sem mexer no fluxo automático de produção.",
        "script": "roteirizacao/criar_rotas_diarias.py",
        "cwd": "roteirizacao",
        "suporta_teste": False,
        "flag_teste": None,
        "args_fixos": ["--gerar-rascunho"],
        "categoria": "Roteirização",
    },
    {
        "id": "incrementar_rotas",
        "nome": "Incrementar Rotas",
        "descricao": "Complementa as rotas já confirmadas e os rascunhos abertos da data alvo com os pedidos "
                    "novos que chegaram até as 22h do dia útil anterior, até 15 pedidos por rota comum e o teto de caixas. "
                    "Roda sozinho às 18h e às 22h.",
        "script": "roteirizacao/incrementar_rotas.py",
        "cwd": "roteirizacao",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Roteirização",
    },
    {
        "id": "gerar_romaneios",
        "nome": "Gerar PDFs de Romaneio",
        "descricao": "Gera 1 PDF por rota da data escolhida com NFs e boletos na ordem de visita "
                     "(o job das 04h gera as de hoje; o das 22h, as de amanhã).",
        "script": "roteirizacao/gerar_pdf_romaneios.py",
        "cwd": "roteirizacao",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "parametros": [
            {"campo": "data", "rotulo": "Data das rotas", "tipo": "date", "flag": "--data",
             "ajuda": "Dia das rotas cujos PDFs serão gerados. Em branco = hoje."},
        ],
        "categoria": "Roteirização",
    },
    {
        "id": "notificar_espera",
        "nome": "Notificar Pedidos em Espera",
        "descricao": "Notifica embarcadores sobre pedidos parados aguardando faturamento/liberação.",
        "script": "notificar_pedidos_em_espera.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Notificações",
    },
    {
        "id": "relatorio_diario",
        "nome": "Relatório Operacional Diário",
        "descricao": "Envia o relatório operacional do dia (hoje) por e-mail.",
        "script": "relatorio_operacional.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--teste",
        "args_fixos": ["--diario"],
        "categoria": "Relatórios",
    },
    {
        "id": "relatorio_semanal",
        "nome": "Relatório Operacional Semanal",
        "descricao": "Envia o relatório operacional dos últimos 7 dias por e-mail.",
        "script": "relatorio_operacional.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--teste",
        "args_fixos": ["--semanal"],
        "categoria": "Relatórios",
    },
    {
        "id": "atualizar_dashboard_embarcadores",
        "nome": "Atualizar Dashboard de Embarcadores",
        "descricao": "Atualiza o cache de dados do dashboard de comparativo de embarcadores.",
        "script": "dashboard_embarcadores/atualizar_dashboard.py",
        "cwd": "dashboard_embarcadores",
        "suporta_teste": False,
        "flag_teste": None,
        "args_fixos": [],
        "categoria": "Dashboard",
    },
    {
        "id": "importacao_stokki_emporio_quatro_estrelas",
        "nome": "Importação Stokki — Empório Quatro Estrelas",
        "descricao": "Baixa XMLs de pedido por e-mail, processa e importa na Stokki (Playwright).",
        "script": "main.py",
        "cwd": ".",
        "raiz_absoluta": _RAIZ_IMPORTACAO_STOKKI,
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": ["Empório Quatro Estrelas"],
        "categoria": "Importação Stokki",
    },
    {
        "id": "sincronizar_lalamove",
        "nome": "Sincronizar Lalamove",
        "descricao": "Atualiza status dos pedidos Lalamove (motorista virtual LALAMOVE) e conclui na VUUPT os serviços já entregues.",
        "script": "nucleo/sincronizar_lalamove.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Roteirização",
    },
    {
        "id": "lancar_lalamove_programados",
        "nome": "Lançar corridas Lalamove programadas",
        "descricao": "Cria a corrida (imediata) na Lalamove das rotas LALAMOVE enviadas à VUUPT cujo horário de lançamento escolhido no card já chegou.",
        "script": "nucleo/lancar_lalamove_programados.py",
        "cwd": ".",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Roteirização",
    },
    {
        "id": "processar_documentos",
        "nome": "Processar Documentos (NF, Boleto, CC, Agendamento)",
        "descricao": "Busca documentos por e-mail e na Stokki, classifica, casa com o pedido e envia pro GCS.",
        "script": "documentos_pedido/processar_documentos.py",
        "cwd": "documentos_pedido",
        "suporta_teste": True,
        "flag_teste": "--modo-teste",
        "args_fixos": [],
        "categoria": "Documentos",
    },
]


def buscar_agente(agente_id: str) -> dict | None:
    return next((a for a in AGENTES if a["id"] == agente_id), None)


def montar_args_parametros(agente: dict, valores: dict) -> list[str]:
    """Traduz o que o operador preencheu (form do painel ou JSON da barra
    do planejamento) nos argumentos extras do script, seguindo a lista
    'parametros' do agente. Campo em branco é ignorado (o script usa o
    próprio padrão). Valor inválido levanta ValueError com mensagem
    pronta pra mostrar na tela -- melhor barrar aqui do que deixar o
    argparse do script estourar no log."""
    args: list[str] = []
    for parametro in agente.get("parametros") or []:
        valor = (valores.get(parametro["campo"]) or "").strip()
        if not valor:
            continue
        if parametro["tipo"] == "date":
            try:
                valor = datetime.strptime(valor, "%Y-%m-%d").date().isoformat()
            except ValueError:
                raise ValueError(f"{parametro['rotulo']}: data inválida ({valor!r}), use AAAA-MM-DD.")
        args += [parametro["flag"], valor]
    return args


def categorias_ordenadas() -> list[str]:
    """Ordem de exibição das categorias no painel (não alfabética --
    segue a ordem natural do fluxo operacional do dia)."""
    ordem = ["Pipeline principal", "Agendamento", "Roteirização", "Notificações", "Relatórios",
            "Importação Stokki", "Documentos", "Dashboard"]
    presentes = {a["categoria"] for a in AGENTES}
    return [c for c in ordem if c in presentes]

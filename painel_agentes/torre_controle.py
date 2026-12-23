# -*- coding: utf-8 -*-
"""
torre_controle.py

Dados da Torre de Controle (cockpit logístico) -- pedido do Hugo,
12/08: "evoluir o planejamento para uma torre de controle completa com
botões de execução, gráficos de andamento de pedidos e de rotas".

Estrutura da tela segue as práticas de torres de comando levantadas na
pesquisa de 12/08 (Bringg, Onfleet, Samsara, OCC de companhias aéreas,
Stephen Few): 5 faixas -- (1) barra do dia + pipeline como stepper com
botão de executar por etapa ("runbook embutido"), (2) KPIs do dia,
(3) andamento por rota + pedidos por status + funil Stokki, (4) fila
de exceções ordenada por severidade ("management by exception": vazia
= tudo bem), (5) tendência de volume. Nenhum alerta sem ação ao lado.

Fontes de dados (todas já usadas em outros pontos do projeto):
  - VUUPT /routes filtrado por start_at (mesmo filtro do mapa_rotas.py)
    com include=services -- progresso parada a parada de cada rota E a
    visão de pedidos do dia (achado 12/08 no primeiro teste: filtrar
    /services por scheduled_start, como o relatorio_operacional faz,
    só enxerga pedidos COM agendamento -- ~15 num dia de ~100 paradas;
    a operação real do dia é o que está nas rotas);
  - VUUPT not_assigned, separado em ATRASADOS (agendamento <= data e
    ainda sem rota -- o número acionável do dia) e pool normal (sem
    agendamento, aguardando a roteirização de amanhã) -- pedido sem
    agendamento é elegível pra qualquer data (roteirizacao_dados.
    elegivel_para_data), então contar tudo como "sem rota do dia"
    superestimaria o problema;
  - VUUPT contagem por completed_at -- tendência de entregas
    finalizadas por dia útil (contagem leve, sem trazer registros);
  - contagem outbound da Stokki (stokki/pedidos.py::contar_pedidos) --
    funil do que ainda NEM chegou na VUUPT (chaves count_open/
    count_separating/count_pack/count_hold/count_waiting_carrier,
    confirmadas ao vivo em 12/08; count_review/processing/
    waiting_approval são da fila de integração e ficam de fora, ver
    pipeline.py);
  - painel_execucoes (executor.py) -- última execução de cada etapa;
  - rascunhos_rota -- planejamento do dia seguinte;
  - VUUPT /routes por start_at de novo, mas numa faixa maior (semana
    corrente / mês corrente) -- média de pedidos por rota (pedido do
    Hugo, 21/08), com cache de 30 min por não ter persistência local de
    rotas passadas (tudo ao vivo na VUUPT).

O funil Stokki tem cache próprio (TTL) e NUNCA busca ao vivo enquanto
algum agente está rodando -- login concorrente na Stokki derruba a
sessão do processo que estiver no meio de uma execução (401 em massa,
aprendido em produção).
"""
import importlib.util
import logging
import re
import sqlite3
import sys
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "roteirizacao"))
sys.path.insert(0, str(_RAIZ / "insucesso_entrega"))

import yaml

from vuupt_client import VuuptClient
from rotas_client import listar_rotas
from regras.preferencias_motoristas import CatalogoMotoristas
from regras import feriados
from mapa_util import extrair_servicos_da_rota
from executor import buscar_ultima_execucao
from motivos_falha import texto_do_motivo
from expedicao import _exclusoes_por_rota, _exclusoes_da_rota, _rota_ids_com_exclusao_no_dia, _rota_do_corpo
from nucleo.normalizacao import janela_utc_do_dia, vuupt_para_local
from nucleo import rotas_torre
import rascunhos_rota
import tratativas

logger = logging.getLogger(__name__)

# Etapas do fluxo diário, na ordem operacional -- cada uma aponta pro
# agente correspondente de agentes.py (o stepper da Faixa 1 mostra a
# última execução e o botão de rodar de cada uma). Roteirização usa o
# modo RASCUNHO de propósito: o disparo manual pela torre alimenta a
# tela de planejamento pra revisão, sem criar direto na VUUPT (o job
# automático das 13h continua sendo o criar_rotas_diarias normal).
ETAPAS_PIPELINE = [
    {"agente_id": "somente_importacao",          "titulo": "Importação",   "detalhe": "Stokki → VUUPT"},
    {"agente_id": "criar_rotas_diarias_rascunho", "titulo": "Roteirização", "detalhe": "gera rascunhos p/ revisão"},
    {"agente_id": "gerar_romaneios",             "titulo": "Romaneios",    "detalhe": "PDFs por rota"},
    {"agente_id": "processar_documentos",        "titulo": "Documentos",   "detalhe": "NF/boleto por pedido"},
    {"agente_id": "somente_expedicao",           "titulo": "Expedição",    "detalhe": "entregues → Stokki"},
    {"agente_id": "relatorio_diario",            "titulo": "Relatório",    "detalhe": "resumo por e-mail"},
]

# Respostas prontas do botão "Tratar" da Fila de ação (Hugo, 16/09:
# "criar dropdown de respostas ao apertar o botão tratar"). Lista
# montada com o que a operação mais escreveu no campo livre em
# produção (165 tratativas de 12/08 a 16/09: "Reagendado" 57x, "Já
# havia sido enviado" 14x, "Não coletado" 13x, "Duplicado por engano"
# 10x...). "Outro" fica por último e abre o campo livre -- a lista
# orienta, não engessa. As duas telas da torre (desktop e celular)
# leem daqui via buscar_dados_torre, uma fonte só.
RESPOSTAS_TRATATIVA = [
    "Reagendado",
    "Já havia sido enviado",
    "Já entregue",
    "Não coletado",
    "Coletado pelo cliente",
    "Cliente ausente",
    "Fora do horário de recebimento",
    "Local fechado",
    "Duplicado por engano",
    "Pedido cancelado",
    "Devolvido ao embarcador",
    "Outro",
]


# Versão da tela da torre (17/09). A torre fica aberta o dia inteiro e
# só refaz o fetch dos dados -- o HTML/JS nunca era recarregado, então
# uma aba aberta antes de um deploy ficava com o JS antigo pra sempre
# (caso real: deploy do dropdown do "Tratar" às 22:30 de 16/09 e, às
# 22:47, tratativas ainda chegando com texto livre do prompt() antigo).
# A versão vai no payload de buscar_dados_torre; a tela guarda a
# primeira que viu e se recarrega quando muda. Calculada UMA vez, na
# subida do processo: é o que este processo de fato serve (o Flask
# também cacheia o template até o restart).
_ARQUIVOS_DA_TELA = [
    Path(__file__),
    Path(__file__).parent / "templates" / "torre_controle.html",
    Path(__file__).parent / "templates" / "torre_mobile.html",
    Path(__file__).parent / "templates" / "_torre_filtro_embarcador.js.html",
    Path(__file__).parent / "templates" / "base.html",
]


def _calcular_versao_tela(arquivos) -> str:
    """mtime mais recente entre os arquivos da tela (arquivo ausente é
    ignorado). Muda a cada deploy que toca em algum deles."""
    mtimes = []
    for arquivo in arquivos:
        try:
            mtimes.append(int(Path(arquivo).stat().st_mtime))
        except OSError:
            continue
    return str(max(mtimes, default=0))


VERSAO_TELA = _calcular_versao_tela(_ARQUIVOS_DA_TELA)

# Rótulos do funil outbound da Stokki, na ordem do fluxo (o que ainda
# não chegou na VUUPT). Chaves confirmadas ao vivo em 12/08.
FUNIL_STOKKI = [
    ("count_open",            "Aberto"),
    ("count_separating",      "Separando"),
    ("count_pack",            "Pronto p/ embalar"),
    ("count_hold",            "Em espera"),
    ("count_waiting_carrier", "Aguardando transportador"),
]

TTL_FUNIL_STOKKI_SEG = 300     # 5 min -- funil upstream muda devagar
TTL_TENDENCIA_SEG    = 600     # 10 min -- 7 chamadas de contagem na VUUPT
TTL_KPIS_DIA_SEG     = 1800    # 30 min -- dia/semana busca rotas com include=services (payload pesado)
TTL_KPIS_SEMANA_SEG  = 1800
TTL_KPIS_MES_SEG     = 7200    # 2h -- faixa maior (até 1 mês de rotas), muda mais devagar
TTL_KPIS_TRIMESTRE_SEG = 43200 # 12h -- até 3 meses de rotas por busca, não vale martelar

FUSO_LOCAL = ZoneInfo("America/Sao_Paulo")

_cache_stokki: dict = {"quando": 0.0, "dados": None}
_cache_tendencia: dict = {}  # data_iso -> {"quando": monotonic, "dados": [...]}
_cache_kpis_periodo: dict = {}  # "dia_atual:..."/"semana_anterior:..." -> {"quando": monotonic, "dados": [rotas_brutas]}
_lock_caches = threading.Lock()

# Último tamanho conhecido da Fila de ação, publicado por buscar_dados_torre
# (11/09): é o que alimenta o badge da Torre no menu lateral
# (contadores_menu.py). buscar_dados_torre NÃO tem cache de topo -- cada
# chamada é uma coleta ao vivo na VUUPT de vários segundos --, então o
# badge NUNCA a chama por dentro de um request: lê este snapshot, que sai
# de graça de toda carga da própria tela da Torre (que já se atualiza
# sozinha) e, quando ninguém está com ela aberta, de uma renovação em
# segundo plano disparada por contadores_menu.
_snapshot_fila_acao: dict = {"quando": 0.0, "data_iso": None, "qtd": None, "criticas": 0}
# Irmão do de cima (30/09): resumo de rotas e pedidos do dia pra página
# inicial do painel (pagina_inicial.py). Mesma regra: publicado de graça
# por buscar_dados_torre, lido sem coletar nada.
_snapshot_resumo_dia: dict = {"data_iso": None, "gerado_em": None, "rotas_resumo": None, "pedidos": None}
_modulo_expedir_pedidos = None  # cache do import explícito, ver _expedir_pedidos_raiz()


def _carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _quando_fila(bruto: str | None, utc: bool = False) -> tuple[str | None, float]:
    """Converte um timestamp bruto num rótulo 'dd/mm HH:MM' pra fila de
    ação e um epoch pra ordenar (pedido do Hugo, 17/08: mostrar dia e
    horário da ocorrência e trazer a mais nova pra cima da fila).

    `utc=True` pro timestamp da VUUPT (completed_at, ISO em UTC);
    `utc=False` pro timestamp já local e "naive" do próprio painel
    (execuções do pipeline, formato '%Y-%m-%d %H:%M:%S').

    Sem timestamp = epoch 0.0: o item vai pro fim da própria faixa de
    severidade -- são condições agregadas (sem rota, sem motorista,
    travas), não uma ocorrência pontual com hora própria.
    """
    if not bruto:
        return None, 0.0
    try:
        if utc:
            texto = bruto.strip()
            if texto.endswith("Z"):
                texto = texto[:-1] + "+00:00"
            dt = datetime.fromisoformat(texto)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_local = dt.astimezone(FUSO_LOCAL)
        else:
            dt_local = datetime.strptime(bruto, "%Y-%m-%d %H:%M:%S").replace(tzinfo=FUSO_LOCAL)
        return dt_local.strftime("%d/%m %H:%M"), dt_local.timestamp()
    except (ValueError, TypeError):
        return None, 0.0


def _expedir_pedidos_raiz():
    """Import explícito do expedir_pedidos.py da RAIZ (o que roda de
    verdade em produção). `import expedir_pedidos` simples resolveria
    pra cópia dentro de insucesso_entrega/ por causa da ordem do
    sys.path (essa pasta é inserida por último, ver topo do arquivo --
    armadilha já vivida em produção com esse mesmo par de arquivos)."""
    global _modulo_expedir_pedidos
    if _modulo_expedir_pedidos is None:
        caminho = _RAIZ / "expedir_pedidos.py"
        spec = importlib.util.spec_from_file_location("expedir_pedidos_raiz", caminho)
        modulo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modulo)
        _modulo_expedir_pedidos = modulo
    return _modulo_expedir_pedidos


def duplicar_pedido_manual(service_id: int, codigo: str,
                           motorista: str | None = None, rota: str | None = None, *,
                           origem: str = "TORRE", texto: str | None = None,
                           servico_original: dict | None = None, marcar_tratado: bool = True,
                           no_nucleo: bool = False) -> dict:
    """
    Duplica manualmente um pedido com insucesso -- botão 'Duplicar
    pedido' da fila de ação (pedido do Hugo, 17/08: poder disparar a
    reentrega na hora, sem esperar a resposta do remetente por e-mail).

    Usa a MESMA duplicar_servico_por_insucesso do fluxo automático e
    grava no MESMO fingerprint (insucessos_duplicados) -- o badge da
    fila passa a mostrar 'Duplicado' também pra essa duplicação manual,
    e o fluxo automático por e-mail não duplica de novo em cima dela.

    Tela /pedidos (10/11) reaproveita: origem="PEDIDOS", servico_original (já lido
    na Vuupt, não busca por code), texto com o marcador {novo} (vira o novo code)
    e marcar_tratado=False (só insucesso sai da fila de ação). no_nucleo=True (pool direto da
    Stokki, 01/12): a reentrega nasce só no núcleo, entra no pool sem serviço e a Vuupt recebe o
    serviço ao enviar a rota (nucleo/materializar); original sem payload no núcleo cai no
    caminho antigo, pela Vuupt.
    """
    import fingerprint_duplicacao_insucesso  # já no sys.path (insucesso_entrega/)

    if fingerprint_duplicacao_insucesso.ja_duplicado(service_id):
        novo_code = fingerprint_duplicacao_insucesso.buscar_novo_code(service_id)
        return {"ok": False, "erro": f"Esse pedido já foi duplicado antes (→ {novo_code})."}

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)

    if servico_original is None:
        servico_original = vuupt.buscar_servico_por_code(codigo)
    if not servico_original:
        return {"ok": False, "erro": f"Pedido {codigo} não encontrado no VUUPT."}

    modulo = _expedir_pedidos_raiz()
    novo = None
    if no_nucleo:
        from nucleo import banco as nucleo_banco, pedidos as nucleo_pedidos
        conn = nucleo_banco.conectar()
        try:
            codigo_novo = nucleo_pedidos.criar_reentrega_sem_servico(
                conn, service_id, existe_fora=lambda c: bool(vuupt.buscar_servico_por_code(c)))
        except ValueError as e:
            return {"ok": False, "no_pool": True, "erro": f"Não duplicado: {e}."}
        finally:
            conn.close()
        if codigo_novo:
            novo = {"code": f"#{codigo_novo}"}
        else:
            logger.warning(f"[torre] Reenvio de {codigo}: sem payload do pipeline no núcleo, criando pela Vuupt.")
    if novo is None:
        novo = modulo.duplicar_servico_por_insucesso(vuupt, servico_original)
    if not novo:
        no_pool = getattr(modulo, "servico_ja_no_pool", lambda *_: None)(vuupt, servico_original)
        if no_pool:
            return {"ok": False, "no_pool": True,
                    "erro": f"Não duplicado: {no_pool.get('code')} já está no pool."}
        return {"ok": False, "erro": "Falha ao criar a reentrega no VUUPT (ver log de expedição)."}

    novo_code = novo.get("code", "")
    fingerprint_duplicacao_insucesso.marcar_duplicado(service_id, novo_code)
    tratativas.registrar_evento(
        codigo, origem, "REENVIO_MANUAL",
        service_id=service_id, motorista_nome=motorista, rota_nome=rota,
        texto=(texto.replace("{novo}", novo_code) if texto
               else f"Duplicado manualmente pela Torre → {novo_code}"),
    )
    if not marcar_tratado:
        return {"ok": True, "novo_code": novo_code}
    # Duplicar É a tratativa (Hugo, 16/09): o insucesso sai da Fila de
    # ação na hora e vai pro histórico de tratadas, sem precisar clicar
    # "Tratar" depois -- e a rota deixa de ficar presa na torre por
    # causa dele (classificar_rota_torre). O log de tratativas já tem
    # o REENVIO_MANUAL acima, então não registra EXCECAO_TRATADA em
    # cima com o mesmo texto. "Desfazer" na lista de tratadas continua
    # valendo: devolve o item pra fila (com o badge 'Duplicado').
    try:
        titulo = (servico_original.get("title") or "")[:90]
        marcar_excecao_tratada(
            f"insucesso:{codigo}", date.today().isoformat(), "Insucesso",
            f"{codigo} — {titulo}", f"Duplicado → {novo_code}",
            motorista_nome=motorista, rota_nome=rota, registrar_tratativa=False,
        )
    except Exception as e:
        # A reentrega já existe na VUUPT; falhar aqui só deixa o item na
        # fila (com o badge 'Duplicado') pra alguém tratar na mão.
        logger.warning(f"[torre] Reentrega {novo_code} criada, mas falhou ao marcar {codigo} como tratado: {e}")
    return {"ok": True, "novo_code": novo_code}


def notificar_ocorrencia_manual(service_id: int, codigo: str) -> dict:
    """
    Dispara manualmente a pergunta de reenvio ao remetente pra UM
    insucesso específico -- botão 'Notificar' da fila de ação (pedido
    do Hugo, 25/08: as notificações automáticas de ocorrência foram
    desligadas em expedir_pedidos.py -- notificacoes_automaticas.ativo
    no config.yaml --, esse botão passa a decidir item a item quando
    notificar).

    Usa a MESMA notificar_remetentes do fluxo automático -- reaplica o
    rate-limit real (fingerprint_aguardando_resposta.pode_notificar: 1
    e-mail/dia/pedido até responder) antes de mandar, e a própria
    função já grava a auditoria (tratativas.AVISO_ENVIADO), não precisa
    duplicar isso aqui.
    """
    from notificar_insucesso_aguardando_resposta import identificar_aguardando_resposta, notificar_remetentes

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)

    servico = vuupt.buscar_servico_por_code(codigo)
    if not servico:
        return {"ok": False, "erro": f"Pedido {codigo} não encontrado no VUUPT."}

    pendentes = identificar_aguardando_resposta([servico])
    if not pendentes:
        return {"ok": False, "erro": "Já foi perguntado hoje sobre esse pedido (ou aguardando resposta) "
                                     "-- só é possível notificar de novo amanhã."}

    # ignorar_preferencia: o remetente pode ter desligado este aviso no
    # portal (17/09), mas o clique aqui é decisão de quem opera.
    resultado = notificar_remetentes(
        pendentes, config.get("email", {}), config.get("resposta_insucesso", {}), modo_teste=False,
        ignorar_preferencia=True)

    if resultado.get("enviados"):
        return {"ok": True, "mensagem": "E-mail de ocorrência enviado."}
    if resultado.get("sem_email"):
        return {"ok": False, "erro": "Remetente sem e-mail cadastrado."}
    return {"ok": False, "erro": "Falha ao enviar o e-mail (ver log de expedição)."}


# Status da Vuupt em que o servico tem motorista e ainda esta aberto --
# os unicos que concluir_como_agente consegue levar ate 'done'.
_STATUS_SERVICO_ABERTO_COM_MOTORISTA = ("assigned", "accepted", "on_route", "arrived")

# Foto em massa (Hugo, 30/10): a mesma foto so vale para pedidos do mesmo
# embarcador (sender_id) E do mesmo destinatario (customer_id) ou do mesmo
# local de entrega (lote deixado numa transportadora): endereco igual depois
# de normalizado ou coordenadas a ate 50 m. Sem foto (so justificativa) o
# lote segue livre.
MSG_FOTO_EM_MASSA = ("Foto em massa só para pedidos do mesmo embarcador e do mesmo "
                     "destinatário ou local de entrega.")
AVISO_NOTA_SEM_CANHOTO = "A foto da nota de retorno só vai junto da foto do canhoto."
DISTANCIA_MESMO_LOCAL_M = 50
LIMITE_ERRO_TELA = 200      # texto de erro da Vuupt mostrado ao usuario (o completo vai pro log)
LIMITE_OBSERVACAO_SEM_SUCESSO = 200   # observacao opcional do "Sem sucesso" (06/11)


def _endereco_normalizado(servico: dict) -> str:
    import unicodedata
    texto = unicodedata.normalize("NFKD", str(servico.get("address") or ""))
    texto = texto.encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", texto))


def _coordenada(servico: dict) -> tuple[float, float] | None:
    try:
        lat, lng = float(servico.get("latitude")), float(servico.get("longitude"))
    except (TypeError, ValueError):
        return None
    return (lat, lng) if (lat, lng) != (0.0, 0.0) else None


def _distancia_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    import math
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def mesmo_destino_para_foto(servico_a: dict, servico_b: dict) -> bool:
    """A mesma foto pode valer para os dois servicos da Vuupt? Mesmo embarcador
    E (mesmo destinatario OU mesmo endereco normalizado OU ate 50 m)."""
    sender = servico_a.get("sender_id")
    if not sender or str(sender) != str(servico_b.get("sender_id") or ""):
        return False
    cliente = servico_a.get("customer_id")
    if cliente and str(cliente) == str(servico_b.get("customer_id") or ""):
        return True
    endereco = _endereco_normalizado(servico_a)
    if endereco and endereco == _endereco_normalizado(servico_b):
        return True
    ca, cb = _coordenada(servico_a), _coordenada(servico_b)
    return bool(ca and cb and _distancia_m(ca, cb) <= DISTANCIA_MESMO_LOCAL_M)


def validar_lote_foto(service_ids: list[int]) -> dict:
    """Le cada servico na Vuupt e compara com o 1o (o mesmo que a API de
    marcar-entregue confere por lote_referencia). {"ok": True} ou
    {"ok": False, "erro": MSG_FOTO_EM_MASSA, "fora": [codigos]}."""
    config = _carregar_config()
    vuupt = VuuptClient(config.get("vuupt_api", {}).get("token", ""))
    servicos = [(int(sid), vuupt.buscar_servico_por_id(int(sid))) for sid in service_ids]
    referencia = servicos[0][1] if servicos else None
    fora = [(s or {}).get("code") or f"#{sid}" for sid, s in servicos
            if not s or not referencia or not mesmo_destino_para_foto(referencia, s)]
    if fora:
        return {"ok": False, "erro": MSG_FOTO_EM_MASSA, "fora": fora}
    return {"ok": True}


def marcar_entregue_manual(service_id: int, usuario: str, foto_canhoto: bytes | None = None,
                           foto_nota_retorno: bytes | None = None, justificativa: str | None = None,
                           texto_outro: str | None = None, lote_referencia: int | None = None) -> dict:
    """
    Fecha um pedido como ENTREGUE direto na Vuupt, sem passar pelo app
    do motorista -- "Marcar como entregue" do menu de contexto da Torre
    e do Planejamento (Hugo, 08/10): motorista sem bateria, app travado,
    entrega confirmada por telefone/WhatsApp etc.

    Checklist pelas telas (29/10): com foto do canhoto (e/ou da nota de
    retorno) o checklist de entrega da Vuupt e preenchido entre o
    check-in e o check-out (concluir_como_agente); sem foto do canhoto
    a justificativa da lista fixa e obrigatoria. Falha do checklist =
    pedido NAO concluido. O canhoto tambem vira copia local (PDF) antes
    de fechar, pra expedicao anexar na Stokki. Canhoto em PDF so vira
    copia local: o checklist da Vuupt aceita apenas foto.

    Regras do Hugo (30/10): a nota de retorno so vai junto da FOTO do
    canhoto (sem canhoto, ou canhoto em PDF, ela e descartada com aviso);
    em massa, lote_referencia (o 1o pedido do lote) so aceita foto se os
    dois forem do mesmo embarcador e destino (mesmo_destino_para_foto).

    Travas: so servico com motorista e ainda aberto. 'done' devolve ok
    sem mexer na Vuupt (ja_estava=True); not_assigned, canceled e failed
    recusam -- insucesso tem o caminho dele (Duplicar), nao e pra virar
    done por cima.
    """
    from nucleo import banco as nucleo_banco, canhotos_manuais, justificativas_sem_canhoto
    from vuupt_checklist import CAMPO_CANHOTO, CAMPO_NOTA_RETORNO, ChecklistNaoGravado, para_jpeg

    avisos = []
    if foto_nota_retorno and (not foto_canhoto or foto_canhoto[:5] == b"%PDF-"):
        foto_nota_retorno = None      # descartada antes de abrir: nunca vai pro checklist
        avisos.append(AVISO_NOTA_SEM_CANHOTO)

    just_codigo, just_texto = "", ""
    if not foto_canhoto:
        try:
            just_codigo, just_texto = justificativas_sem_canhoto.validar(justificativa, texto_outro)
        except ValueError as e:
            return {"ok": False, "erro": str(e)}

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)

    servico = vuupt.buscar_servico_por_id(service_id)
    if not servico:
        return {"ok": False, "erro": f"Pedido {service_id} não encontrado na VUUPT."}
    codigo = servico.get("code") or f"#{service_id}"
    status = servico.get("status") or ""

    if status == "canceled":
        return {"ok": False, "erro": f"Pedido {codigo} está cancelado na VUUPT."}
    if status == "failed":
        return {"ok": False, "erro": f"Pedido {codigo} já está com insucesso na VUUPT -- "
                                     "use Duplicar pra reentrega."}
    if status != "done" and status not in _STATUS_SERVICO_ABERTO_COM_MOTORISTA:
        return {"ok": False, "erro": f"Pedido {codigo} está sem motorista na VUUPT "
                                     f"(status '{status}') -- não dá pra fechar sem alguém atribuído."}
    tem_foto = bool(foto_canhoto or foto_nota_retorno)
    if tem_foto and servico.get("type") != "delivery":
        return {"ok": False, "erro": f"Pedido {codigo} não é uma entrega: foto de canhoto/nota só em entrega."}
    if tem_foto and lote_referencia and int(lote_referencia) != int(service_id):
        # rede de seguranca do lote do Planejamento: a tela ja validou o lote todo antes
        referencia = vuupt.buscar_servico_por_id(int(lote_referencia))
        if not referencia or not mesmo_destino_para_foto(referencia, servico):
            return {"ok": False, "erro": MSG_FOTO_EM_MASSA}

    # Converte tudo ANTES de gravar ou tocar na Vuupt: arquivo ruim recusa o pedido inteiro.
    canhoto_pdf = canhoto_jpeg = nota_jpeg = None
    try:
        if foto_canhoto:
            canhoto_pdf = canhotos_manuais.para_pdf(foto_canhoto)
            if foto_canhoto[:5] != b"%PDF-":
                canhoto_jpeg = para_jpeg(foto_canhoto)
    except (canhotos_manuais.CanhotoInvalido, ValueError) as e:
        return {"ok": False, "erro": f"Canhoto: {e}"}
    try:
        if foto_nota_retorno:
            nota_jpeg = para_jpeg(foto_nota_retorno)
    except ValueError as e:
        return {"ok": False, "erro": f"Foto da nota de retorno: {str(e)[:1].lower()}{str(e)[1:]}"}

    if status == "done":
        # Pedido ja concluido: o canhoto manual existente e o comprovante e NUNCA e
        # sobrescrito; so entra se ainda nao ha nenhum.
        resultado = {"ok": True, "ja_estava": True, "codigo": codigo}
        if not tem_foto:
            if avisos:
                resultado["aviso"] = " ".join(avisos)
            return resultado
        aviso = "Já estava concluído; a foto não foi para o checklist."
        if canhoto_pdf:
            conn = nucleo_banco.conectar()
            try:
                if canhotos_manuais.existe(conn, codigo):
                    aviso += " Já havia canhoto arquivado; o enviado não foi gravado."
                else:
                    canhotos_manuais.salvar(conn, codigo, service_id, canhoto_pdf, usuario or "painel", config)
                    tratativas.registrar_evento(
                        codigo, "TORRE", "CANHOTO_ANEXADO", service_id=service_id,
                        texto=f"Canhoto anexado pelo painel em pedido já concluído por {usuario or '?'}")
            except canhotos_manuais.CanhotoInvalido as e:
                return {"ok": False, "erro": f"Canhoto: {e}"}
            finally:
                conn.close()
        resultado["aviso"] = " ".join([aviso, *avisos])
        return resultado

    # Copia local do canhoto antes de qualquer fechamento (a expedicao anexa na Stokki).
    # Nova tentativa substitui a copia do proprio pedido (spec 4.3).
    if canhoto_pdf:
        conn = nucleo_banco.conectar()
        try:
            canhotos_manuais.salvar(conn, codigo, service_id, canhoto_pdf, usuario or "painel", config)
        except canhotos_manuais.CanhotoInvalido as e:
            return {"ok": False, "erro": f"Canhoto: {e}"}
        finally:
            conn.close()

    fotos = {}
    if canhoto_jpeg:
        fotos[CAMPO_CANHOTO] = canhoto_jpeg
    if nota_jpeg:
        fotos[CAMPO_NOTA_RETORNO] = nota_jpeg
    try:
        checklist_id = vuupt.concluir_como_agente(
            service_id, sucesso=True, status_atual=status,
            fotos_checklist=fotos or None, servico=servico)
    except ChecklistNaoGravado as e:
        logger.warning(f"Marcar entregue {codigo}: checklist nao gravado: {e}")
        return {"ok": False, "erro": f"Checklist não gravado na VUUPT: {str(e)[:LIMITE_ERRO_TELA]}"}
    except Exception as e:
        logger.warning(f"Marcar entregue {codigo}: falha ao fechar na VUUPT: {e}")
        return {"ok": False, "erro": f"Falha ao fechar na VUUPT: {str(e)[:LIMITE_ERRO_TELA]}"}

    if foto_canhoto:
        observacao = "com foto do canhoto" if canhoto_jpeg else "com canhoto em PDF (só cópia local)"
    else:
        observacao = justificativas_sem_canhoto.rotulo(just_codigo)
        if just_texto:
            observacao += f": {just_texto}"
    _registrar_entrega_manual(service_id, codigo, status, usuario, observacao,
                              justificativa=just_codigo or None, texto_outro=just_texto or None,
                              checklist_id=checklist_id, fotos=len(fotos))
    detalhe = observacao + (" (foto no checklist da VUUPT)" if fotos else "")
    tratativas.registrar_evento(
        codigo, "TORRE", "ENTREGUE_MANUAL", service_id=service_id,
        texto=f"Marcado como entregue pelo painel por {usuario or '?'}: {detalhe}",
    )
    resultado = {"ok": True, "codigo": codigo}
    if checklist_id:
        resultado["checklist_id"] = checklist_id
    if foto_canhoto and not canhoto_jpeg:
        avisos.insert(0, "O canhoto em PDF ficou só como cópia local; no checklist da VUUPT vão apenas fotos.")
    if avisos:
        resultado["aviso"] = " ".join(avisos)
    return resultado


def motivos_sem_sucesso() -> list[tuple[int, str]]:
    """Motivos do "Sem sucesso" (mesma lista da baixa sem app), por texto."""
    from insucesso_entrega.motivos_falha import MOTIVOS_FALHA
    return sorted(((k, v["texto"]) for k, v in MOTIVOS_FALHA.items()), key=lambda kv: kv[1])


def marcar_sem_sucesso_manual(service_id: int, usuario: str, failed_reason_id,
                              observacao: str | None = None) -> dict:
    """
    Fecha um pedido como INSUCESSO direto na Vuupt -- opcao "Sem sucesso"
    do mesmo modal do "Marcar como entregue" (Hugo, 06/11). Motivo da lista
    da Vuupt (motivos_sem_sucesso) obrigatorio, observacao opcional (so
    auditoria: torre_entregas_manuais + tratativas INSUCESSO_MANUAL). Dai
    em diante e o fluxo normal de insucesso (expedir_pedidos detecta e
    pergunta ao embarcador), igual a baixa sem app.

    Travas: so servico com motorista e ainda aberto. 'failed' devolve ok
    sem mexer (ja_estava=True); done, canceled e not_assigned recusam.
    """
    from insucesso_entrega.motivos_falha import MOTIVOS_FALHA
    try:
        motivo_id = int(failed_reason_id)
    except (TypeError, ValueError):
        motivo_id = None
    if motivo_id not in MOTIVOS_FALHA:
        return {"ok": False, "erro": "Escolha o motivo da não entrega."}
    observacao = (observacao or "").strip()
    if len(observacao) > LIMITE_OBSERVACAO_SEM_SUCESSO:
        return {"ok": False, "erro": f"Observação com mais de {LIMITE_OBSERVACAO_SEM_SUCESSO} caracteres."}
    motivo = MOTIVOS_FALHA[motivo_id]["texto"]

    config = _carregar_config()
    vuupt = VuuptClient(config.get("vuupt_api", {}).get("token", ""))
    servico = vuupt.buscar_servico_por_id(service_id)
    if not servico:
        return {"ok": False, "erro": f"Pedido {service_id} não encontrado na VUUPT."}
    codigo = servico.get("code") or f"#{service_id}"
    status = servico.get("status") or ""

    if status == "failed":
        return {"ok": True, "ja_estava": True, "codigo": codigo}
    if status == "canceled":
        return {"ok": False, "erro": f"Pedido {codigo} está cancelado na VUUPT."}
    if status == "done":
        return {"ok": False, "erro": f"Pedido {codigo} já está entregue na VUUPT."}
    if status not in _STATUS_SERVICO_ABERTO_COM_MOTORISTA:
        return {"ok": False, "erro": f"Pedido {codigo} está sem motorista na VUUPT "
                                     f"(status '{status}') -- não dá pra fechar sem alguém atribuído."}
    try:
        vuupt.concluir_como_agente(service_id, sucesso=False, failed_reason_id=motivo_id,
                                   status_atual=status, servico=servico)
    except Exception as e:
        logger.warning(f"Sem sucesso {codigo}: falha ao fechar na VUUPT: {e}")
        return {"ok": False, "erro": f"Falha ao fechar na VUUPT: {str(e)[:LIMITE_ERRO_TELA]}"}

    detalhe = f"Sem sucesso: {motivo}" + (f" ({observacao})" if observacao else "")
    _registrar_entrega_manual(service_id, codigo, status, usuario, detalhe,
                              texto_outro=observacao or None, resultado="insucesso",
                              failed_reason_id=motivo_id)
    tratativas.registrar_evento(
        codigo, "TORRE", "INSUCESSO_MANUAL", service_id=service_id,
        motivo_id=motivo_id, motivo_texto=motivo,
        texto=f"Marcado sem sucesso pelo painel por {usuario or '?'}: {motivo}"
              + (f" ({observacao})." if observacao else "."),
    )
    return {"ok": True, "codigo": codigo}


def _registrar_entrega_manual(service_id: int, codigo: str, status_anterior: str,
                              usuario: str, observacao: str, justificativa: str | None = None,
                              texto_outro: str | None = None, checklist_id: int | None = None,
                              fotos: int = 0, resultado: str = "entregue",
                              failed_reason_id: int | None = None) -> None:
    conn = _conectar_tratadas()
    conn.execute("""
        INSERT INTO torre_entregas_manuais
            (service_id, codigo, status_anterior, usuario, observacao, marcado_em,
             justificativa, texto_outro, checklist_id, fotos, resultado, failed_reason_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (int(service_id), (codigo or "")[:60], (status_anterior or "")[:30], (usuario or "")[:100],
          observacao[:500], datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
          justificativa, (texto_outro or "")[:200] or None, checklist_id, int(fotos),
          resultado, failed_reason_id))
    conn.commit()
    conn.close()


def _buscar_entregas_manuais(service_ids: list[int]) -> dict[int, dict]:
    """Ultimo registro por service_id (usado nos testes e disponivel pra
    quem quiser mostrar 'entregue pelo painel' na tela)."""
    if not service_ids:
        return {}
    conn = _conectar_tratadas()
    marcas = ",".join("?" * len(service_ids))
    rows = conn.execute(f"""
        SELECT service_id, codigo, status_anterior, usuario, observacao, marcado_em,
               justificativa, texto_outro, checklist_id, fotos,
               resultado, failed_reason_id
          FROM torre_entregas_manuais
         WHERE service_id IN ({marcas})
         ORDER BY marcado_em
    """, [int(s) for s in service_ids]).fetchall()
    conn.close()
    return {int(r["service_id"]): dict(r) for r in rows}


# ── Faixa 1: etapas do pipeline ────────────────────────────────────────────────

def montar_etapas_pipeline() -> list[dict]:
    """Última execução de cada etapa do stepper (leitura barata, só o
    SQLite do painel) -- o front chama isso com frequência maior que o
    resto pra dar feedback rápido depois de um clique em 'rodar'."""
    etapas = []
    for etapa in ETAPAS_PIPELINE:
        ultima = buscar_ultima_execucao(etapa["agente_id"])
        etapas.append({
            **etapa,
            "status": ultima["status"] if ultima else None,
            "quando": (ultima.get("finalizado_em") or ultima.get("iniciado_em")) if ultima else None,
            "modo_teste": bool(ultima["modo_teste"]) if ultima else False,
            "execucao_id": ultima["id"] if ultima else None,
            "rodando": bool(ultima and ultima["status"] == "RODANDO"),
        })
    return etapas


def _rodando_fora_das_etapas() -> bool:
    """Qualquer execução RODANDO no painel (inclusive agentes fora do
    stepper, ex: Executar Tudo) usa a sessão Stokki -- e adia a
    renovação do funil (ver buscar_funil_stokki)."""
    db = _RAIZ / "dados" / "dados.db"
    if not db.exists():
        return False
    try:
        conn = sqlite3.connect(db)
        row = conn.execute(
            "SELECT 1 FROM painel_execucoes WHERE status='RODANDO' LIMIT 1"
        ).fetchone()
        conn.close()
        return bool(row)
    except Exception:
        return False


# ── Pedidos do dia (agregado das rotas + pool sem rota) ───────────────────────

def _resumir_servico(s: dict) -> dict:
    return {
        "service_id": s.get("id"),
        "codigo": s.get("code", ""),
        "titulo": (s.get("title") or "")[:90],
        "completed_at": s.get("completed_at"),
        "sender_id": s.get("sender_id"),
    }


def _badges_insucessos(insucessos: list[dict]) -> None:
    """
    Enriquece cada insucesso (in place) com 'badges' vindos do fluxo
    automático de reentrega (insucesso_entrega/): duplicado (reentrega
    já criada), reentrega agendada pra data futura (ex: loja em
    manutenção, 3 dias úteis), cancelado (remetente respondeu por
    e-mail pedindo pra não reenviar) ou aguardando resposta.

    Tudo vem das 3 tabelas de fingerprint em dados/dados.db (chave =
    service_id do serviço ORIGINAL que falhou -- exatamente o serviço
    que aparece na rota da torre). Falha de leitura não derruba a
    torre: badge é enriquecimento, não dado vital.
    """
    ids = [i["service_id"] for i in insucessos if i.get("service_id")]
    db = _RAIZ / "dados" / "dados.db"
    if not ids or not db.exists():
        for i in insucessos:
            i["badges"] = []
        return

    marcas = ",".join("?" * len(ids))
    duplicados, agendadas, aguardando = {}, {}, {}
    try:
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        try:
            for r in conn.execute(
                f"SELECT service_id_original, novo_code, cancelado_em FROM insucessos_duplicados "
                f"WHERE service_id_original IN ({marcas})", ids):
                duplicados[r["service_id_original"]] = dict(r)
        except sqlite3.OperationalError:
            pass  # tabela ainda não existe (fluxo de insucesso nunca rodou)
        try:
            for r in conn.execute(
                f"SELECT service_id, status, data_agendada, novo_code FROM duplicacoes_agendadas "
                f"WHERE service_id IN ({marcas})", ids):
                agendadas[r["service_id"]] = dict(r)
        except sqlite3.OperationalError:
            pass
        try:
            for r in conn.execute(
                f"SELECT service_id, status, duplicado_apos_resposta FROM insucessos_aguardando_resposta "
                f"WHERE service_id IN ({marcas})", ids):
                aguardando[r["service_id"]] = dict(r)
        except sqlite3.OperationalError:
            pass
        conn.close()
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler fingerprints de insucesso: {e}")

    def _data_br(iso: str) -> str:
        try:
            return date.fromisoformat(iso).strftime("%d/%m")
        except (ValueError, TypeError):
            return iso or ""

    # Retorno já conferido no galpão (tela /retornos, 23/10).
    no_galpao = {}
    try:
        import retornos
        conn_r = retornos.conectar()
        try:
            no_galpao = retornos.status_por_service_ids(conn_r, ids)
        finally:
            conn_r.close()
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler retornos recebidos: {e}")

    for i in insucessos:
        sid = i.get("service_id")
        dup, ag, ar = duplicados.get(sid), agendadas.get(sid), aguardando.get(sid)
        badges = []

        if dup and dup.get("cancelado_em"):
            badges.append({"tipo": "cancelado", "texto": "Reentrega cancelada (resposta e-mail)"})
        elif ag and ag["status"] == "CANCELADO":
            badges.append({"tipo": "cancelado", "texto": "Reentrega cancelada (resposta e-mail)"})
        elif dup:
            # novo_code vazio: registros antigos (a resposta de criação
            # do VUUPT não ecoava o code -- corrigido 12/08 em
            # expedir_pedidos.py::duplicar_servico_por_insucesso) e
            # também o caso legítimo de "só bloquear reduplicação" de
            # ler_respostas_insucesso -- o texto genérico cobre os dois.
            texto = f"Duplicado → {dup['novo_code']}" if dup.get("novo_code") else "Reentrega criada"
            badges.append({"tipo": "duplicado", "texto": texto})
        elif ag and ag["status"] == "EXECUTADO":
            texto = f"Duplicado → {ag['novo_code']}" if ag.get("novo_code") else "Reentrega criada"
            badges.append({"tipo": "duplicado", "texto": texto})
        elif ag and ag["status"] == "PENDENTE":
            badges.append({"tipo": "agendado", "texto": f"Reentrega agendada p/ {_data_br(ag['data_agendada'])}"})
        elif ag and ag["status"] == "FALHOU":
            badges.append({"tipo": "falha", "texto": "Falha ao duplicar reentrega"})

        if ar and ar["status"] == "PENDENTE":
            badges.append({"tipo": "aguardando", "texto": "Aguardando resposta do remetente"})
        elif ar and ar["status"] == "RESPONDIDO" and not badges:
            badges.append({"tipo": "respondido", "texto": "Respondido por e-mail"})

        rec = no_galpao.get(sid)
        if rec:
            try:
                quando = " " + datetime.strptime(rec["recebido_em"], "%Y-%m-%d %H:%M:%S").strftime("%d/%m %H:%M")
            except (TypeError, ValueError):
                quando = ""
            texto = f"No galpão{quando}" + (" · divergência" if rec["divergente"] else "")
            badges.append({"tipo": "falha" if rec["divergente"] else "respondido", "texto": texto})

        i["badges"] = badges


def _service_ids_duplicados(ids: list) -> set:
    """service_ids (do serviço ORIGINAL) que já tiveram a reentrega criada
    por qualquer caminho (Torre, /pedidos, triagem, fluxo automático).
    Hugo, 05/12: duplicado em qualquer lugar conta como tratado."""
    ids = [i for i in ids if i]
    db = _RAIZ / "dados" / "dados.db"
    if not ids or not db.exists():
        return set()
    marcas = ",".join("?" * len(ids))
    achados = set()
    try:
        conn = sqlite3.connect(db)
        try:
            for sql in (
                f"SELECT service_id_original FROM insucessos_duplicados "
                f"WHERE cancelado_em IS NULL AND service_id_original IN ({marcas})",
                f"SELECT service_id FROM duplicacoes_agendadas "
                f"WHERE status = 'EXECUTADO' AND service_id IN ({marcas})",
            ):
                try:
                    achados.update(r[0] for r in conn.execute(sql, ids))
                except sqlite3.OperationalError:
                    pass  # tabela ainda não existe
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler duplicados: {e}")
    return achados


def _coletar_backlog(vuupt: VuuptClient, data_alvo: date, config: dict | None = None) -> dict:
    """Classifica os not_assigned da conta: 'atrasados' (agendamento
    <= data_alvo e ainda sem rota -- deviam estar na rua, é o número
    acionável) vs pool normal (sem agendamento, aguardando a próxima
    roteirização) vs futuros (agendados pra frente, é só esperar).

    Desconta quem já está num rascunho de data_alvo (mesmo cuidado que
    planejamento_rotas.py::buscar_dados_planejamento já toma pro pool --
    achado do Hugo, 23/08: pedido colocado num rascunho pelo
    criar_rotas_diarias das 18h continua 'not_assigned' na VUUPT até o
    rascunho ser enviado, então sem esse desconto ele aparecia como
    "sem rota" na Fila de ação mesmo já tendo rota, deixando o alerta
    quase sempre superestimado entre a criação do rascunho e o envio).
    Desde 22/12 (regra 25 do Mudar data) desconta também quem está em
    rascunho vivo de outro dia, de hoje em diante
    (rascunhos_rota.service_ids_em_rascunho_vivo, o critério do Pool).

    Fonte stokki (planejamento.fonte_pool): o pool vem do núcleo, com o
    pedido ainda sem serviço na Vuupt (id sintético, o mesmo das paradas
    do rascunho) -- a Vuupt não é lida."""
    try:
        rascunhos_ativos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
        ids_em_rascunho = {p["service_id"] for r in rascunhos_ativos for p in r["paradas"]}
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler rascunhos de {data_alvo} pro desconto do backlog: {e}")
        ids_em_rascunho = set()
    try:
        ids_em_rascunho |= rascunhos_rota.service_ids_em_rascunho_vivo(date.today())
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler pedidos em rota de outro dia pro desconto do backlog: {e}")

    from nucleo import pool as nucleo_pool
    if nucleo_pool.fonte_pool(config) == nucleo_pool.FONTE_STOKKI:
        servicos = nucleo_pool.listar_pool(incluir_sem_servico=True)
    else:
        filtro = [{"field": "status", "operator": "eq", "value": "not_assigned"}]
        servicos = vuupt.listar_servicos(filtro, per_page=100)

    atrasados = []
    pool = futuros = 0
    for s in servicos:
        if s.get("id") in ids_em_rascunho:
            continue
        bruto = s.get("scheduled_start")
        data_agendada = None
        if bruto:
            try:
                data_agendada = datetime.fromisoformat(str(bruto)).date()
            except (ValueError, TypeError):
                pass
        if data_agendada is None:
            pool += 1
        elif data_agendada <= data_alvo:
            atrasados.append(_resumir_servico(s))
        else:
            futuros += 1

    return {"atrasados": atrasados, "pool": pool, "futuros": futuros}


def contar_sem_rota(data_alvo: date | None = None) -> dict:
    """Só o número "Sem rota" da torre (atrasados do backlog), pro chip
    do planejamento -- 1 fetch de serviços, sem pagar a visão completa
    de buscar_dados_torre."""
    data_alvo = data_alvo or date.today()
    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)
    backlog = _coletar_backlog(vuupt, data_alvo, config)
    return {
        "qtd": len(backlog["atrasados"]),
        "exemplos": [p["codigo"] for p in backlog["atrasados"][:5]],
    }


def _montar_pedidos_dia(agregado: dict, backlog: dict) -> dict:
    """
    Visão de pedidos do dia = paradas das rotas do dia (agregado de
    _coletar_rotas_abertas) + atrasados sem rota. NÃO usa /services por
    scheduled_start: só pedido com agendamento tem esse campo com a
    data certa (achado 12/08 -- o filtro enxergava 15 pedidos num dia
    de ~100 paradas).
    """
    qtd_atrasados = len(backlog["atrasados"])
    return {
        "total": agregado["total"] + qtd_atrasados,
        "contagem": {
            "on_route": agregado["em_rota"],
            "accepted": agregado["aceitos"],
            "not_assigned": qtd_atrasados,
            "canceled": agregado["cancelados"],
        },
        "sucesso": agregado["entregues"],
        "falha": agregado["insucessos"],
        "nao_atribuidos": backlog["atrasados"][:30],
        "qtd_nao_atribuidos": qtd_atrasados,
        # Filtro por embarcador da tela (05/10): "sem rota" por remetente,
        # já que a lista acima é cortada em 30.
        "atrasados_por_sender": dict(Counter(str(p["sender_id"]) for p in backlog["atrasados"]
                                             if p.get("sender_id"))),
        "backlog_pool": backlog["pool"],
        "backlog_futuros": backlog["futuros"],
        # Sem corte: o [:30] antigo (na ordem da API, não por idade)
        # fazia insucesso não tratado sumir da Fila de ação (28/09).
        "insucessos": agregado["insucessos_lista"],
    }


_PADRAO_NUMERO = re.compile(r"(\d+)")


def _chave_ordem_natural(texto: str) -> list:
    """Quebra o nome em pedaços texto/número pra comparar dígitos pelo
    valor numérico, não caractere a caractere (achado do Hugo, 23/08:
    'Planejamento - ... - #11' ordenava antes de '#2' porque '1' < '2'
    como string). Cada pedaço vira (0, int) ou (1, str) pra tupla nunca
    comparar int com str quando dois nomes têm estrutura diferente."""
    pedacos = _PADRAO_NUMERO.split(texto)
    return [(0, int(p)) if p.isdigit() else (1, p.lower()) for p in pedacos if p != ""]


# ── Rotas do dia (VUUPT /routes) ──────────────────────────────────────────────

# Uma rota que acabou de ter um pedido excluído fica destacada no topo
# de "Andamento das rotas" por um tempo (pedido do Hugo, 25/08: excluir
# o ÚLTIMO pendente de uma rota vira "Concluída" na hora e pula pro fim
# da lista -- de longe parece que a rota sumiu, achado em produção no
# mesmo dia). Por TEMPO DE PAREDE desde o registro da exclusão
# (criado_em), não por sessão de navegador -- mais de 1 pessoa pode
# estar olhando a Torre ao mesmo tempo, e assim vale igual pra
# qualquer uma que abrir a tela dentro da janela.
MINUTOS_DESTAQUE_EXCLUSAO = 30


def _teve_exclusao_recente(exclusoes: list[dict], agora: datetime) -> bool:
    for ex in exclusoes:
        try:
            quando = datetime.fromisoformat(ex["criado_em"])
        except (TypeError, ValueError):
            continue
        if agora - quando <= timedelta(minutes=MINUTOS_DESTAQUE_EXCLUSAO):
            return True
    return False


def _montar_card_rota_cancelada(token: str, data_alvo: date, rota_id: int,
                                nomes_motoristas: dict[int, str], fonte: str = rotas_torre.FONTE_VUUPT) -> dict:
    """Reconstrói o card (formato Torre) de uma rota que sumiu de
    listar_rotas porque foi cancelada de vez (perdeu a última parada
    ATIVA por um "Excluir da Rota", ver expedicao.excluir_pedido_da_
    rota) -- sem paradas ativas, só o(s) chip(s) excluído(s). Mesmo
    padrão e mesmo motivo da Expedição (ver expedicao._montar_card_
    rota_cancelada): o pedido não pode sumir da tela só porque a rota
    em si deixou de existir na VUUPT. Busca a rota direto por ID pra
    pegar nome/motorista atualizados -- GET /routes/{id} devolve a
    rota mesmo cancelada (só a LISTAGEM filtra); se nem isso responder
    (rota apagada de vez, não só cancelada), cai pro nome gravado na
    própria exclusão. Fonte núcleo: a rota cancelada continua no
    nosso banco, sem chamar a Vuupt."""
    from rotas_client import buscar_rota

    nome, motorista = None, None
    try:
        if fonte == rotas_torre.FONTE_NUCLEO:
            rota = rotas_torre.rota_por_vuupt_id(rota_id) or {}
        else:
            rota = _rota_do_corpo(buscar_rota(token, rota_id, include=["agent"]))
        nome = rota.get("name")
        agent_id = rota.get("agent_id")
        motorista = nomes_motoristas.get(agent_id) if agent_id else None
    except Exception:
        pass

    exclusoes = _exclusoes_por_rota(data_alvo, rota_id)
    if not nome:
        nome = (exclusoes[0]["rota_nome"] if exclusoes and exclusoes[0].get("rota_nome") else f"Rota {rota_id}")

    vistos = set()
    pedidos_chip = []
    for ex in exclusoes:
        sid = ex["service_id"]
        if sid in vistos:
            continue
        vistos.add(sid)
        pedidos_chip.append({
            "ordem": None, "codigo": ex["codigo_pedido"] or "", "titulo": "",
            "situacao": "excluido", "service_id": sid,
            "motivo": ex["motivo"], "observacao": ex["observacao"],
        })

    return {
        "id": rota_id, "nome": nome, "motorista": motorista,
        "data_rota": data_alvo.isoformat(), "data_rota_br": data_alvo.strftime("%d/%m/%Y"),
        "total": 0, "entregues": 0, "insucessos": 0, "restantes": 0, "percentual": 0,
        "estado": "vazia", "paradas": [], "pedidos": pedidos_chip, "cancelada": True,
        "excluido_recente": _teve_exclusao_recente(exclusoes, datetime.now()),
    }


# ── Torre acumulada: o que fica e o que vai pro Histórico ────────────────────

# Quantos dias pra trás a torre procura rota ainda aberta (Hugo, 15/09:
# "a torre não é filtrada por data, é um acúmulo das datas"). Rota mais
# velha que isso e ainda sem encerrar é caso pra olhar no Histórico
# (/consulta), não pra ficar na tela pra sempre.
DIAS_JANELA_TORRE = 14


def classificar_rota_torre(rota: dict, hoje: date, ids_tratadas: set[str],
                           ids_encerradas: set[int]) -> dict:
    """Regra pura (Hugo, 15/09, opção A): a rota FICA na torre enquanto
    tiver parada por resolver OU insucesso ainda não tratado na Fila de
    ação. Sai (já está no Histórico pelo espelho do núcleo) quando tudo
    resolvido e sem pendência, ou quando alguém clicou "Encerrar".

    `ids_tratadas` são os ids de torre_excecoes_tratadas ('insucesso:
    <codigo>'); `ids_encerradas` são os rota_id de torre_rotas_encerradas.
    Devolve {"fica", "atrasada", "pendencias"} -- atrasada = rota de dia
    anterior que ainda não fechou (destaque + botão Encerrar na tela).
    """
    data_rota = date.fromisoformat(rota["data_rota"]) if rota.get("data_rota") else hoje
    pendencias = sum(
        1 for p in rota.get("pedidos", [])
        if p.get("situacao") == "insucesso" and f"insucesso:{p.get('codigo')}" not in ids_tratadas
    )
    if rota.get("id") in ids_encerradas:
        return {"fica": False, "atrasada": False, "pendencias": pendencias}

    if rota.get("cancelada"):
        # Card reconstruído só pra manter o chip excluído visível: vale
        # no próprio dia, depois é história.
        return {"fica": data_rota == hoje, "atrasada": False, "pendencias": 0}

    aberta = rota.get("estado") in ("em_andamento", "nao_iniciada")
    fica = aberta or pendencias > 0
    return {"fica": fica, "atrasada": fica and data_rota < hoje, "pendencias": pendencias}


def _data_local_da_rota(rota: dict, padrao: date) -> date:
    """Dia LOCAL em que a rota começa. start_at da VUUPT vem em UTC sem
    fuso (armadilha conhecida: rota das 22h de SP cai no dia seguinte
    em UTC) -- mesma conversão que o espelho do núcleo usa."""
    local = vuupt_para_local(rota.get("start_at"))
    try:
        return date.fromisoformat(str(local)[:10])
    except (TypeError, ValueError):
        return padrao


def _texto_motivo(servico: dict) -> str:
    """Motivo do insucesso; sem failed_reason_id, o texto que o nosso app gravou (fonte núcleo)."""
    if servico.get("failed_reason_id") is None and servico.get("_motivo_texto"):
        return servico["_motivo_texto"]
    return texto_do_motivo(servico.get("failed_reason_id"))


def _contrib_vazia() -> dict:
    return {"total": 0, "entregues": 0, "insucessos": 0, "em_rota": 0,
            "aceitos": 0, "cancelados": 0, "insucessos_lista": []}


def _montar_card_rota(rota: dict, data_rota: date, nomes_motoristas: dict[int, str],
                      agora: datetime) -> tuple[dict, dict]:
    """Card de UMA rota (formato Torre) + a contribuição dela pro agregado
    de pedidos. Separado da coleta (15/09) porque a torre acumulada só
    soma no agregado as rotas que FICAM na tela (ver classificar_rota_
    torre) -- a decisão vem depois de montar o card."""
    contrib = _contrib_vazia()
    # Motorista resolvido antes do loop de paradas: é ele quem
    # registra a atualização de status no app -- cada insucesso da
    # fila de ação carrega o responsável (pedido do Hugo, 13/08).
    agent_id = rota.get("agent_id")
    motorista = nomes_motoristas.get(agent_id) if agent_id else None
    servicos = extrair_servicos_da_rota(rota)
    contrib["cancelados"] += sum(1 for s in servicos if s.get("status") == "canceled")
    validos = [s for s in servicos if s.get("status") != "canceled"]
    total = len(validos)
    entregues = insucessos = em_rota = 0
    paradas_mapa = []
    pedidos_chip = []
    for ordem, s in enumerate(validos, start=1):
        status = s.get("status")
        if status == "done":
            if s.get("status_done") == "failed":
                insucessos += 1
                contrib["insucessos_lista"].append({
                    **_resumir_servico(s),
                    "motorista": motorista,
                    "rota": rota.get("name", ""),
                    "motivo_insucesso": _texto_motivo(s),
                })
                # Preenche motorista das tratativas já registradas pra
                # este pedido, se ainda não tinha (pedido do Hugo,
                # 14/08: "capturar motorista daqui pra frente") --
                # aproveita o que a Torre já resolveu (agent_id->nome)
                # sem nenhuma chamada nova à VUUPT.
                if s.get("code") and motorista:
                    tratativas.enriquecer_motorista(s["code"], motorista, rota.get("name", ""))
                situacao = "insucesso"
            else:
                entregues += 1
                situacao = "entregue"
        elif status == "on_route":
            em_rota += 1
            situacao = "em_rota"
        else:
            if status == "accepted":
                contrib["aceitos"] += 1
            situacao = "pendente"

        # Chip por pedido (visão alternativa da torre, pedido do
        # Hugo, 23/08) -- ao contrário de paradas_mapa, entra TODO
        # pedido válido, com ou sem coordenada. `ordem` é a posição
        # da parada dentro da rota (1, 2, 3...), a MESMA numeração
        # exibida no planejamento -- é o que o Hugo chama de
        # "Número da Ordem de Entrega" (não confundir com `codigo`,
        # o PS-XXXXX interno da VUUPT).
        pedidos_chip.append({
            "ordem": ordem,
            "codigo": s.get("code", ""),
            "titulo": (s.get("title") or "")[:70],
            "situacao": situacao,
            "service_id": s.get("id"),
            "sender_id": s.get("sender_id"),
        })

        # Parada georreferenciada pro mini mapa -- serviço sem
        # coordenada fica fora do mapa, mas conta em tudo acima.
        lat, lng = s.get("latitude"), s.get("longitude")
        try:
            if lat not in (None, "") and lng not in (None, ""):
                paradas_mapa.append({
                    "lat": float(lat), "lng": float(lng),
                    "codigo": s.get("code", ""),
                    "titulo": (s.get("title") or "")[:70],
                    "situacao": situacao,
                    "sender_id": s.get("sender_id"),
                })
        except (TypeError, ValueError):
            pass

    # Pedido excluído da rota por aqui ("Excluir da Rota" do menu de
    # contexto do chip, pedido do Hugo, 25/08 -- mesmo botão da
    # Expedição, ver expedicao.excluir_pedido_da_rota chamado com
    # permitir_rota_em_andamento=True) nunca some do chip: mesma
    # regra da Expedição, fica marcado "excluido" (motivo no hover)
    # em vez de sumir. Se era a ÚLTIMA parada ATIVA da rota, ela é
    # cancelada de vez na VUUPT e some desta listagem -- reconstruída
    # à parte (ver _montar_card_rota_cancelada). Exclusões de QUALQUER
    # dia: rota de ontem ainda aberta pode ter exclusão feita hoje.
    exclusoes_rota = _exclusoes_da_rota(rota.get("id"))
    ids_ativos = {p["service_id"] for p in pedidos_chip}
    vistos_excluidos = set()
    for ex in exclusoes_rota:
        sid = ex["service_id"]
        if sid in ids_ativos or sid in vistos_excluidos:
            continue
        vistos_excluidos.add(sid)
        pedidos_chip.append({
            "ordem": None, "codigo": ex["codigo_pedido"] or "", "titulo": "",
            "situacao": "excluido", "service_id": sid,
            "motivo": ex["motivo"], "observacao": ex["observacao"],
        })

    finalizados = entregues + insucessos
    contrib["total"] += total
    contrib["entregues"] += entregues
    contrib["insucessos"] += insucessos
    contrib["em_rota"] += em_rota

    if total == 0:
        estado = "vazia"
    elif finalizados >= total:
        estado = "concluida"
    elif finalizados > 0 or em_rota > 0:
        estado = "em_andamento"
    else:
        estado = "nao_iniciada"

    card = {
        "id": rota.get("id"),
        "nome": rota.get("name", ""),
        "motorista": motorista,
        "data_rota": data_rota.isoformat(),
        "data_rota_br": data_rota.strftime("%d/%m/%Y"),
        "total": total,
        "entregues": entregues,
        "insucessos": insucessos,
        "restantes": max(0, total - finalizados),
        "percentual": round(finalizados / total * 100) if total else 0,
        "estado": estado,
        "paradas": paradas_mapa,
        "pedidos": pedidos_chip,
        "cancelada": False,
        "excluido_recente": _teve_exclusao_recente(exclusoes_rota, agora),
        # Fonte núcleo: rota de quem não opera pelo nosso app chega pelo
        # espelho da Vuupt (até 30 min) -- a tela mostra o selo com a hora.
        "fora_do_app": bool(rota.get("_fora_do_app")),
        "atualizado_em": _hora_atualizacao(rota.get("_atualizado_em"), agora),
    }
    return card, contrib


def _hora_atualizacao(local: str | None, agora: datetime) -> str | None:
    """'HH:MM' (hoje) ou 'DD/MM HH:MM' a partir da hora local do núcleo."""
    try:
        quando = datetime.fromisoformat(str(local)[:19])
    except (TypeError, ValueError):
        return None
    return quando.strftime("%H:%M" if quando.date() == agora.date() else "%d/%m %H:%M")


def _coletar_rotas_abertas(token: str, hoje: date, nomes_motoristas: dict[int, str],
                           ids_encerradas: set[int],
                           fonte: str = rotas_torre.FONTE_VUUPT) -> tuple[list[dict], dict, list[dict]]:
    """Rotas ainda ABERTAS de qualquer dia da janela (Hugo, 15/09: a
    torre deixa de ser filtrada por data e acumula; rota concluída sem
    pendência já está no Histórico pelo espelho do núcleo). Todas as
    rotas da VUUPT na janela, não só as com prefixo 'Planejamento' do
    mapa -- a torre precisa enxergar também rota criada na mão.

    Retorna (rotas, agregado, rotas_brutas_hoje): o agregado soma as
    paradas só das rotas que FICARAM (é a base da visão de pedidos,
    _montar_pedidos_dia); rotas_brutas_hoje são as rotas cruas de HOJE
    (canceladas inclusas, _estatisticas_periodo filtra) pra alimentar o
    KPI "dia" sem 2ª chamada à API.

    Fonte núcleo (torre.fonte_dados): as mesmas rotas lidas do nosso
    banco (nucleo/rotas_torre), no formato da Vuupt.
    """
    if fonte == rotas_torre.FONTE_NUCLEO:
        rotas_brutas = rotas_torre.rotas_periodo(hoje - timedelta(days=DIAS_JANELA_TORRE), hoje)
    else:
        inicio, _ = janela_utc_do_dia(hoje - timedelta(days=DIAS_JANELA_TORRE))
        _, fim = janela_utc_do_dia(hoje)
        filtro = [
            {"field": "start_at", "operator": "gte", "value": inicio},
            {"field": "start_at", "operator": "lt", "value": fim},
        ]
        rotas_brutas = listar_rotas(token, include=["services"], filtro=filtro)

    agora = datetime.now()
    candidatas: list[tuple[dict, dict]] = []
    rotas_brutas_hoje = []
    for rota in rotas_brutas:
        data_rota = _data_local_da_rota(rota, hoje)
        if data_rota == hoje:
            rotas_brutas_hoje.append(rota)
        if rota.get("status") == "canceled":
            continue
        candidatas.append(_montar_card_rota(rota, data_rota, nomes_motoristas, agora))

    # Rota que perdeu a ÚLTIMA parada ATIVA por uma exclusão feita por
    # aqui (chip -> "Excluir da Rota") vira "canceled" na VUUPT e por
    # isso foi pulada no loop acima -- reconstrói um card mínimo só pra
    # manter visível o(s) chip(s) excluído(s), mesmo padrão da Expedição
    # (ver expedicao._montar_card_rota_cancelada). Só de HOJE: depois
    # disso é história (classificar_rota_torre também descarta).
    ids_com_dados = {card["id"] for card, _ in candidatas}
    for rota_id in _rota_ids_com_exclusao_no_dia(hoje) - ids_com_dados:
        candidatas.append((_montar_card_rota_cancelada(token, hoje, rota_id, nomes_motoristas, fonte),
                           _contrib_vazia()))

    # Insucesso já tratado na Fila de ação não segura a rota na torre
    # (opção A do Hugo, 15/09) -- 1 leitura no SQLite pra todos os ids.
    ids_insucesso = sorted({
        f"insucesso:{p.get('codigo')}" for card, _ in candidatas
        for p in card["pedidos"] if p.get("situacao") == "insucesso"
    })
    ids_tratadas = set(_buscar_tratadas(ids_insucesso))
    # Insucesso já duplicado (reentrega criada) conta como tratado.
    dup_sids = _service_ids_duplicados([
        p.get("service_id") for card, _ in candidatas
        for p in card["pedidos"] if p.get("situacao") == "insucesso"])
    ids_tratadas |= {
        f"insucesso:{p.get('codigo')}" for card, _ in candidatas
        for p in card["pedidos"]
        if p.get("situacao") == "insucesso" and p.get("service_id") in dup_sids
    }

    rotas = []
    agregado = _contrib_vazia()
    for card, contrib in candidatas:
        veredito = classificar_rota_torre(card, hoje, ids_tratadas, ids_encerradas)
        if not veredito["fica"]:
            # "Encerrar" tira a ROTA da tela, não o insucesso ainda não
            # tratado dela: antes ele sumia da Fila de ação junto (28/09)
            # e o pedido ficava sem reentrega nem alerta.
            agregado["insucessos_lista"].extend(
                i for i in contrib["insucessos_lista"]
                if f"insucesso:{i.get('codigo')}" not in ids_tratadas
            )
            continue
        card["atrasada"] = veredito["atrasada"]
        card["pendencias"] = veredito["pendencias"]
        rotas.append(card)
        for chave in ("total", "entregues", "insucessos", "em_rota", "aceitos", "cancelados"):
            agregado[chave] += contrib[chave]
        agregado["insucessos_lista"].extend(contrib["insucessos_lista"])

    # Rota com exclusão recente primeiro de tudo (ver MINUTOS_DESTAQUE_
    # EXCLUSAO acima) -- excluir o último pendente fecha a rota em
    # "Concluída" na hora, que sem isso pularia direto pro fim da
    # lista, dando a impressão de ter sumido (achado do Hugo, 25/08).
    # Depois por dia, hoje primeiro (a tela agrupa por data); dentro de
    # cada dia: em andamento primeiro (é onde a atenção deve estar),
    # depois as que ainda nem saíram, concluídas com pendência por
    # último; empate por nome em ordem NUMÉRICA (_chave_ordem_natural),
    # não alfabética -- 'Planejamento - DD/MM/AAAA - #N' ordenava '#11'
    # antes de '#2' (achado do Hugo, 23/08).
    ordem_estado = {"em_andamento": 0, "nao_iniciada": 1, "concluida": 2, "vazia": 3}
    rotas.sort(key=lambda r: (
        0 if r.get("excluido_recente") else 1,
        r["data_rota"] != hoje.isoformat(),
        -date.fromisoformat(r["data_rota"]).toordinal(),
        ordem_estado.get(r["estado"], 9),
        _chave_ordem_natural(r["nome"]),
    ))
    return rotas, agregado, rotas_brutas_hoje


# ── Tendência (7 dias úteis, com cache) ───────────────────────────────────────

def _eh_fim_de_semana(dia: date) -> bool:
    return not feriados.eh_dia_util(dia)   # sabado, domingo ou feriado


def _coletar_tendencia(vuupt: VuuptClient, ultimo_dia: date, dias: int = 7) -> list[dict]:
    """Entregas FINALIZADAS (done, sucesso+falha) por dia útil, via
    contagem por completed_at (leve, não traz registros) -- mesmo campo
    já usado em expedir_pedidos.py. Não usa scheduled_start como o
    relatorio_operacional: só pedido com agendamento tem esse campo
    (ver _montar_pedidos_dia).

    Cada dia sai com total, sucesso e falha (Hugo, 16/09: a coluna do
    gráfico é dividida em verde/vermelho). A falha vem de uma 2ª
    contagem com filtro status_done=failed (provado 16/09 que a API
    aceita o filtro: 197 = 186 sucesso + 11 falha em 15/09); sucesso =
    total - falha, pra ficar igual ao critério de _estatisticas_periodo
    (done que não é failed conta como entregue)."""
    resultado = []
    dia = ultimo_dia
    while len(resultado) < dias:
        if not _eh_fim_de_semana(dia):
            filtro = [
                {"field": "completed_at", "operator": "gte", "value": dia.strftime("%Y-%m-%d")},
                {"field": "completed_at", "operator": "lt", "value": (dia + timedelta(days=1)).strftime("%Y-%m-%d")},
            ]
            try:
                total = vuupt.contar_servicos(filtro)
                falha = vuupt.contar_servicos(filtro + [{"field": "status_done", "operator": "eq", "value": "failed"}])
            except Exception as e:
                logger.error(f"[torre] Falha ao contar tendência do dia {dia}: {e}")
                total = falha = 0
            falha = min(falha, total)
            resultado.append({
                "rotulo": dia.strftime("%d/%m"), "data": dia.isoformat(),
                "total": total, "sucesso": total - falha, "falha": falha,
            })
        dia -= timedelta(days=1)
    resultado.reverse()
    return resultado


def _tendencia_nucleo(ultimo_dia: date, dias: int = 7) -> list[dict]:
    """Mesma tendência de _coletar_tendencia, contada no núcleo pelo dia
    LOCAL da conclusão (uma consulta, sem cache)."""
    uteis = []
    dia = ultimo_dia
    while len(uteis) < dias:
        if not _eh_fim_de_semana(dia):
            uteis.append(dia)
        dia -= timedelta(days=1)
    uteis.reverse()
    contagem = rotas_torre.concluidos_por_dia(uteis)
    resultado = []
    for d in uteis:
        total, falha = contagem[d.isoformat()]
        resultado.append({"rotulo": d.strftime("%d/%m"), "data": d.isoformat(),
                          "total": total, "sucesso": total - falha, "falha": falha})
    return resultado


def _tendencia_com_cache(vuupt: VuuptClient, data_alvo: date, fonte: str = rotas_torre.FONTE_VUUPT) -> list[dict]:
    if fonte == rotas_torre.FONTE_NUCLEO:
        return _tendencia_nucleo(data_alvo)
    chave = data_alvo.isoformat()
    with _lock_caches:
        item = _cache_tendencia.get(chave)
        if item and time.monotonic() - item["quando"] < TTL_TENDENCIA_SEG:
            return item["dados"]
    dados = _coletar_tendencia(vuupt, data_alvo)
    with _lock_caches:
        _cache_tendencia.clear()  # só interessa a data em uso; não acumula
        _cache_tendencia[chave] = {"quando": time.monotonic(), "dados": dados}
    return dados


# ── KPIs por período (dia/semana/mês/trimestre, atual x anterior, com cache) ──
#
# Generaliza o que só existia pra "pedidos por rota" (21/08) pra todos os
# KPIs -- e acrescenta o período ANTERIOR equivalente de cada aba, pra dar
# a variação (Δ) que a Torre nunca teve. "Equivalente" importa: mês/
# trimestre correntes são sempre parciais (hoje pode ser dia 23), então o
# anterior usa o MESMO número de dias decorridos, nunca o período anterior
# inteiro -- senão a comparação é enganosa (23 dias de agosto vs os 31 de
# julho puxaria a taxa/volume pra baixo por motivo nenhum).

def _inicio_semana(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _inicio_mes(d: date) -> date:
    return d.replace(day=1)


def _inicio_trimestre(d: date) -> date:
    mes_inicio = ((d.month - 1) // 3) * 3 + 1
    return d.replace(month=mes_inicio, day=1)


def _subtrai_meses(d: date, n: int) -> date:
    """d precisa já ser dia 1 de algum mês (início de mês ou de
    trimestre) -- volta n meses, sempre devolvendo outro dia 1."""
    indice = d.year * 12 + (d.month - 1) - n
    return date(indice // 12, indice % 12 + 1, 1)


def _janela_anterior_equivalente(inicio_atual: date, data_alvo: date, subtrair) -> tuple[date, date]:
    """(início, fim exclusivo) do período anterior com o MESMO número de
    dias decorridos que [inicio_atual, data_alvo] tem hoje."""
    dias_decorridos = (data_alvo - inicio_atual).days + 1
    inicio_anterior = subtrair(inicio_atual)
    fim_anterior_exclusivo = inicio_anterior + timedelta(days=dias_decorridos)
    return inicio_anterior, fim_anterior_exclusivo


def _duracao_rota_min(start_at_bruto, completed_ats: list[str]) -> float | None:
    """Minutos entre o início real da rota (campo start_at, confirmado
    como real em incrementar_rotas.py::_data_inicio_rota) e a última
    parada finalizada. None se alguma data faltar ou não parsear -- não
    quebra o agregado do período por causa de 1 rota com dado ruim."""
    if not start_at_bruto or not completed_ats:
        return None
    try:
        inicio = datetime.fromisoformat(str(start_at_bruto))
        fim = max(datetime.fromisoformat(str(c)) for c in completed_ats)
    except (ValueError, TypeError):
        return None
    minutos = (fim - inicio).total_seconds() / 60
    return minutos if minutos > 0 else None


def _estatisticas_periodo(rotas_brutas: list[dict]) -> dict:
    """Agregado leve sobre rotas cruas da API -- sem chips, mini mapa,
    badges nem gravação de tratativas (isso é só da visão rica de
    "hoje", _coletar_rotas_abertas). Usado pra semana/mês/trimestre (atual
    e anterior) e também pro "hoje", reaproveitando as MESMAS
    rotas_brutas que _coletar_rotas_abertas já buscou (0 chamadas extras)."""
    total = entregues = insucessos = 0
    rotas_total = rotas_concluidas = rotas_com_carga = 0
    motivos = Counter()
    duracoes_min = []
    motoristas_distintos = set()

    for rota in rotas_brutas:
        if rota.get("status") == "canceled":
            continue
        rotas_total += 1
        validos = [s for s in extrair_servicos_da_rota(rota) if s.get("status") != "canceled"]
        if not validos:
            continue

        finalizados_em = []
        rota_entregues = rota_insucessos = 0
        for s in validos:
            if s.get("status") == "done":
                if s.get("status_done") == "failed":
                    rota_insucessos += 1
                    motivos[_texto_motivo(s)] += 1
                else:
                    rota_entregues += 1
                if s.get("completed_at"):
                    finalizados_em.append(s["completed_at"])

        total += len(validos)
        entregues += rota_entregues
        insucessos += rota_insucessos
        rotas_com_carga += 1
        agent_id = rota.get("agent_id")
        if agent_id:
            motoristas_distintos.add(agent_id)

        finalizados = rota_entregues + rota_insucessos
        if finalizados >= len(validos):
            rotas_concluidas += 1
            duracao = _duracao_rota_min(rota.get("start_at"), finalizados_em)
            if duracao is not None:
                duracoes_min.append(duracao)

    top_motivos = [{"motivo": m, "qtd": q} for m, q in motivos.most_common(5)]
    if len(motivos) > 5:
        resto = sum(q for _, q in motivos.most_common()[5:])
        top_motivos.append({"motivo": "Outros", "qtd": resto})

    return {
        "entregues": entregues,
        "total_paradas": total,
        "sucesso_pct": round(100 * entregues / (entregues + insucessos), 1) if (entregues + insucessos) else None,
        "insucessos": insucessos,
        "rotas_total": rotas_total,
        "rotas_concluidas": rotas_concluidas,
        "ped_rota": round(total / rotas_com_carga, 1) if rotas_com_carga else 0,
        "duracao_media_min": round(sum(duracoes_min) / len(duracoes_min)) if duracoes_min else None,
        "motivos_insucesso": top_motivos,
        "motoristas_distintos": len(motoristas_distintos),
    }


def _rotas_periodo_com_cache(token: str, chave: str, data_inicio: date, data_fim_exclusiva: date, ttl: int,
                             fonte: str = rotas_torre.FONTE_VUUPT) -> list[dict]:
    if fonte == rotas_torre.FONTE_NUCLEO:   # leitura local: sem cache, sempre o dado de agora
        return rotas_torre.rotas_periodo(data_inicio, data_fim_exclusiva - timedelta(days=1))
    with _lock_caches:
        item = _cache_kpis_periodo.get(chave)
        if item and time.monotonic() - item["quando"] < ttl:
            return item["dados"]
    filtro = [
        {"field": "start_at", "operator": "gte", "value": data_inicio.strftime("%Y-%m-%d") + " 00:00:00"},
        {"field": "start_at", "operator": "lt", "value": data_fim_exclusiva.strftime("%Y-%m-%d") + " 00:00:00"},
    ]
    rotas_brutas = listar_rotas(token, include=["services"], filtro=filtro)
    with _lock_caches:
        _cache_kpis_periodo[chave] = {"quando": time.monotonic(), "dados": rotas_brutas}
    return rotas_brutas


def _bloco_periodo(token: str, inicio_atual: date, data_alvo: date,
                   subtrair, ttl: int, prefixo: str, rotas_brutas_atual: list[dict] | None = None,
                   fonte: str = rotas_torre.FONTE_VUUPT) -> dict:
    """{"atual": ..., "anterior": ...} -- estatísticas do período atual
    (segunda até hoje, dia 1 até hoje, etc.) e do período anterior
    equivalente (_janela_anterior_equivalente). rotas_brutas_atual
    reaproveita o que _coletar_rotas_abertas já buscou pro "hoje"; None faz
    a busca própria (cacheada por `ttl` segundos)."""
    fim_atual_exclusivo = data_alvo + timedelta(days=1)
    if rotas_brutas_atual is None:
        rotas_brutas_atual = _rotas_periodo_com_cache(
            token, f"{prefixo}_atual:{inicio_atual.isoformat()}:{data_alvo.isoformat()}",
            inicio_atual, fim_atual_exclusivo, ttl, fonte)

    inicio_anterior, fim_anterior_exclusivo = _janela_anterior_equivalente(inicio_atual, data_alvo, subtrair)
    rotas_brutas_anterior = _rotas_periodo_com_cache(
        token, f"{prefixo}_anterior:{inicio_anterior.isoformat()}:{fim_anterior_exclusivo.isoformat()}",
        inicio_anterior, fim_anterior_exclusivo, ttl, fonte)

    return {
        "atual": _estatisticas_periodo(rotas_brutas_atual),
        "anterior": _estatisticas_periodo(rotas_brutas_anterior),
    }


def _montar_kpis_periodo(token: str, data_alvo: date, rotas_brutas_hoje: list[dict],
                         motoristas_ativos: int, fonte: str = rotas_torre.FONTE_VUUPT) -> dict:
    """As 4 abas da régua de KPIs. `motoristas_ativos` (denominador fixo
    do catálogo) transforma motoristas_distintos em % de utilização --
    calculado aqui fora, não dentro de _estatisticas_periodo, porque não
    depende do período nenhum, só do cadastro atual."""
    blocos = {
        "dia": _bloco_periodo(token, data_alvo, data_alvo,
                              lambda d: d - timedelta(days=1), TTL_KPIS_DIA_SEG, "dia",
                              rotas_brutas_atual=rotas_brutas_hoje, fonte=fonte),
        "semana": _bloco_periodo(token, _inicio_semana(data_alvo), data_alvo,
                                 lambda d: d - timedelta(days=7), TTL_KPIS_SEMANA_SEG, "semana",
                                 fonte=fonte),
        "mes": _bloco_periodo(token, _inicio_mes(data_alvo), data_alvo,
                              lambda d: _subtrai_meses(d, 1), TTL_KPIS_MES_SEG, "mes", fonte=fonte),
        "trimestre": _bloco_periodo(token, _inicio_trimestre(data_alvo), data_alvo,
                                    lambda d: _subtrai_meses(d, 3), TTL_KPIS_TRIMESTRE_SEG, "trimestre",
                                    fonte=fonte),
    }
    for bloco in blocos.values():
        for chave in ("atual", "anterior"):
            distintos = bloco[chave]["motoristas_distintos"]
            bloco[chave]["utilizacao_motoristas_pct"] = (
                round(100 * distintos / motoristas_ativos, 1) if motoristas_ativos else None)
    return blocos


# ── Exceções tratadas (persistência) ──────────────────────────────────────────

def _conectar_tratadas():
    """Tabela própria da torre em dados/dados.db: exceções marcadas
    como tratadas pelo operador (pedido do Hugo, 12/08 -- padrão OCC da
    pesquisa: 'o item só sai da fila quando alguém clicar tratado, com
    motivo, gerando histórico')."""
    db = _RAIZ / "dados" / "dados.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS torre_excecoes_tratadas (
            id          TEXT PRIMARY KEY,
            data_alvo   TEXT,
            tipo        TEXT,
            descricao   TEXT,
            motivo      TEXT,
            tratado_em  TEXT NOT NULL
        )
    """)
    # Rota encerrada na mão pela torre acumulada (Hugo, 15/09): rota de
    # dia anterior que nunca saiu (ou nunca vai fechar) sumiria só
    # quando a janela DIAS_JANELA_TORRE passasse -- o botão "Encerrar"
    # tira ela da tela na hora. Não mexe na VUUPT nem no núcleo: é só
    # a torre deixando de mostrar.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS torre_rotas_encerradas (
            rota_id      INTEGER PRIMARY KEY,
            rota_nome    TEXT,
            data_rota    TEXT,
            usuario      TEXT,
            encerrada_em TEXT NOT NULL
        )
    """)
    # Pedido fechado como entregue pelo painel (Hugo, 08/10) -- ver
    # marcar_entregue_manual. Auditoria de quem marcou e como confirmou.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS torre_entregas_manuais (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            service_id      INTEGER NOT NULL,
            codigo          TEXT,
            status_anterior TEXT,
            usuario         TEXT,
            observacao      TEXT,
            marcado_em      TEXT NOT NULL
        )
    """)
    # Checklist pelas telas (29/10): justificativa da lista, id do checklist
    # da Vuupt e quantas fotos foram. "Sem sucesso" (06/11): resultado
    # ('entregue'/'insucesso'; NULL = entregue, registro antigo) e o motivo.
    # ALTER idempotente (banco ja existente).
    colunas = {r[1] for r in conn.execute("PRAGMA table_info(torre_entregas_manuais)")}
    for nome, tipo in (("justificativa", "TEXT"), ("texto_outro", "TEXT"),
                       ("checklist_id", "INTEGER"), ("fotos", "INTEGER"),
                       ("resultado", "TEXT"), ("failed_reason_id", "INTEGER")):
        if nome not in colunas:
            try:
                conn.execute(f"ALTER TABLE torre_entregas_manuais ADD COLUMN {nome} {tipo}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():   # outro processo criou antes
                    raise
    conn.commit()
    return conn


def encerrar_rota_torre(rota_id: int, rota_nome: str, data_rota: str, usuario: str) -> None:
    conn = _conectar_tratadas()
    conn.execute("""
        INSERT INTO torre_rotas_encerradas (rota_id, rota_nome, data_rota, usuario, encerrada_em)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(rota_id) DO UPDATE SET usuario = excluded.usuario, encerrada_em = excluded.encerrada_em
    """, (int(rota_id), (rota_nome or "")[:200], (data_rota or "")[:10], (usuario or "")[:100],
          datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    conn.close()


def _buscar_encerradas() -> set[int]:
    try:
        conn = _conectar_tratadas()
        rows = conn.execute("SELECT rota_id FROM torre_rotas_encerradas").fetchall()
        conn.close()
        return {int(r["rota_id"]) for r in rows}
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler rotas encerradas: {e}")
        return set()


def _pedido_code_da_excecao(excecao_id: str) -> str | None:
    """Só exceções do tipo 'Insucesso' (id = 'insucesso:<code>') se
    referem a um pedido -- as outras ('semrota:', 'semmotorista:',
    'travas:', 'pipeline:') não têm um pedido único por trás e ficam de
    fora do histórico de tratativas por pedido."""
    if excecao_id and excecao_id.startswith("insucesso:"):
        return excecao_id.split(":", 1)[1]
    return None


def marcar_excecao_tratada(excecao_id: str, data_alvo: str, tipo: str,
                           descricao: str, motivo: str,
                           motorista_nome: str | None = None, rota_nome: str | None = None,
                           registrar_tratativa: bool = True, por: str | None = None):
    """`registrar_tratativa=False` só grava a tabela da torre, sem o
    evento EXCECAO_TRATADA no log de tratativas -- pra quem já registrou
    a ação de outro jeito (duplicar_pedido_manual → REENVIO_MANUAL).
    Item do batimento também grava a tratativa em batimento_pedidos
    (`por` = quem tratou)."""
    conn = _conectar_tratadas()
    conn.execute("""
        INSERT INTO torre_excecoes_tratadas (id, data_alvo, tipo, descricao, motivo, tratado_em)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET motivo = excluded.motivo, tratado_em = excluded.tratado_em
    """, (excecao_id, data_alvo, tipo, (descricao or "")[:300], (motivo or "")[:500],
          datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    conn.close()

    pedido_code = _pedido_code_da_excecao(excecao_id)
    if pedido_code and registrar_tratativa:
        tratativas.registrar_evento(
            pedido_code, "TORRE", "EXCECAO_TRATADA",
            motorista_nome=motorista_nome, rota_nome=rota_nome, texto=motivo,
        )

    codigo = _pedido_do_batimento(excecao_id)
    if codigo:
        motivo = (motivo or "").strip()
        try:
            from batimento import consulta as batimento_consulta
            batimento_consulta.tratar(codigo, por or "torre", f"[Torre] {motivo}" if motivo else "Tratado na Torre")
        except Exception as e:
            logger.warning(f"[torre] Tratativa do batimento não gravada para {codigo}: {e}")


def _pedido_do_batimento(excecao_id: str) -> str | None:
    """'batimento:PS-1:MOTIVO' -> 'PS-1'. Os itens 'batimento:nao-fecha:...'
    e 'batimento:sem-rodada:...' não têm pedido."""
    partes = (excecao_id or "").split(":")
    if len(partes) >= 3 and partes[0] == "batimento" and partes[1].startswith("PS-"):
        return partes[1]
    return None


def marcar_excecoes_tratadas(itens: list[dict], data_alvo: str, motivo: str, por: str | None = None) -> int:
    """Tratar por lote (Hugo, 30/09): a Fila de acao deixa selecionar
    varios itens e marcar todos com o mesmo motivo. Cada item e um dict
    no formato que a tela ja manda pro tratar unitario (id, tipo,
    descricao, motorista, rota). Devolve quantos foram marcados; item
    sem id e ignorado."""
    marcados = 0
    for item in itens:
        excecao_id = (item.get("id") or "").strip()
        if not excecao_id:
            continue
        marcar_excecao_tratada(
            excecao_id, data_alvo, item.get("tipo", ""), item.get("descricao", ""), motivo,
            motorista_nome=item.get("motorista"), rota_nome=item.get("rota"), por=por,
        )
        marcados += 1
    return marcados


def desfazer_excecao_tratada(excecao_id: str) -> bool:
    """Desfaz um 'tratado' (clique errado) -- a linha some do histórico
    de propósito: tratado desfeito nunca aconteceu. O log de tratativas
    (append-only, auditoria) recebe um evento novo em vez de apagar."""
    conn = _conectar_tratadas()
    cur = conn.execute("DELETE FROM torre_excecoes_tratadas WHERE id = ?", (excecao_id,))
    conn.commit()
    conn.close()

    pedido_code = _pedido_code_da_excecao(excecao_id)
    if pedido_code:
        tratativas.registrar_evento(pedido_code, "TORRE", "EXCECAO_DESTRATADA", texto="(desfeito)")

    codigo = _pedido_do_batimento(excecao_id)
    if codigo:
        try:
            from batimento import banco as batimento_banco
            conn_b = batimento_banco.conectar()
            try:
                batimento_banco.desmarcar_tratado(conn_b, codigo)
            finally:
                conn_b.close()
        except Exception as e:
            logger.warning(f"[torre] Tratativa do batimento não desfeita para {codigo}: {e}")

    return cur.rowcount > 0


def _buscar_tratadas(ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    try:
        conn = _conectar_tratadas()
        marcas = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT * FROM torre_excecoes_tratadas WHERE id IN ({marcas})", ids
        ).fetchall()
        conn.close()
        return {r["id"]: dict(r) for r in rows}
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler exceções tratadas: {e}")
        return {}


# ── Fila de exceções ──────────────────────────────────────────────────────────

def _montar_excecoes(pedidos: dict, rotas: list[dict], etapas: list[dict],
                     amanha: dict, data_alvo: date) -> tuple[list[dict], list[dict]]:
    """Shortlist ordenada por severidade (padrão OCC: vazia = tudo bem).
    Cada item carrega a própria ação -- 'nenhum alerta sem botão do
    lado' (pesquisa 12/08) -- e um id ESTÁVEL pro 'marcar como tratado'
    (o mesmo problema não volta pra fila depois de tratado; um problema
    NOVO gera id novo e reaparece: exceções agrupadas levam a contagem
    no id de propósito, pra ressurgirem se o número mudar).

    Retorna (ativas, tratadas) -- tratadas vêm com motivo/tratado_em.

    Os caminhos de `acao.url` e `link_log` são relativos à RAIZ DO PAINEL
    (sem o /painel que o Caddy põe na frente): quem renderiza prefixa com
    BASE_PATH (request.script_root). Não dá pra usar url_for aqui --
    buscar_dados_torre também roda fora de request, na thread do badge do
    menu lateral (contadores_menu._contar_torre).
    """
    excecoes = []
    data_iso = data_alvo.isoformat()

    for e in etapas:
        if e["status"] in ("ERRO", "TIMEOUT"):
            quando, epoch = _quando_fila(e["quando"], utc=False)
            excecoes.append({
                "id": f"pipeline:{e['agente_id']}:{e['execucao_id']}",
                "severidade": "critico",
                "tipo": "Pipeline",
                "descricao": f"Etapa '{e['titulo']}' terminou em {e['status']}.",
                "quando": quando,
                "acao": {"tipo": "rodar", "agente_id": e["agente_id"], "rotulo": "Reexecutar",
                         "agente_titulo": e["titulo"]},
                "link_log": f"/execucao/{e['execucao_id']}" if e["execucao_id"] else None,
                "_epoch": epoch,
            })

    try:
        from fingerprint_aguardando_resposta import pode_notificar as _pode_notificar_ocorrencia
    except Exception:
        _pode_notificar_ocorrencia = None

    for i in pedidos["insucessos"]:
        quando, epoch = _quando_fila(i.get("completed_at"), utc=True)
        badges = i.get("badges", [])
        sid = i.get("service_id")
        # Botão 'Notificar' (pedido do Hugo, 25/08: notificações
        # automáticas de ocorrência desligadas, esse botão passa a
        # decidir). Reaplica o MESMO rate-limit do fluxo automático
        # (1 e-mail/dia/pedido até responder) só pra decidir se o
        # botão aparece -- a checagem de verdade roda de novo na hora
        # do clique (notificar_ocorrencia_manual).
        if _pode_notificar_ocorrencia and sid:
            try:
                pode_notificar_ocorrencia = _pode_notificar_ocorrencia(sid)
            except Exception as e:
                logger.warning(f"[torre] Falha ao checar rate-limit de notificação p/ {sid}: {e}")
                pode_notificar_ocorrencia = True
        else:
            pode_notificar_ocorrencia = bool(sid)
        excecoes.append({
            "id": f"insucesso:{i['codigo']}",
            "severidade": "critico",
            "tipo": "Insucesso",
            "descricao": f"{i['codigo']} — {i['titulo']}",
            "motivo_insucesso": i.get("motivo_insucesso") or "Motivo não informado",
            "quando": quando,
            # Quem registrou a atualização: o motorista da rota (é ele
            # que marca o insucesso no app). 'rota' é o fallback pra
            # rota sem motorista atribuído.
            "motorista": i.get("motorista"),
            "rota": i.get("rota"),
            "badges": badges,
            "service_id": i.get("service_id"),
            "sender_id": i.get("sender_id"),
            "codigo": i.get("codigo"),
            "pode_notificar_ocorrencia": pode_notificar_ocorrencia,
            # Botão 'Duplicar pedido' (pedido do Hugo, 17/08): some
            # quando já existe uma reentrega executada (badge
            # 'duplicado') -- duplicar de novo criaria uma segunda.
            # Reentrega só AGENDADA/aguardando resposta ainda pode ser
            # antecipada na hora por aqui.
            "pode_duplicar": not any(b.get("tipo") == "duplicado" for b in badges),
            "acao": None,
            "_epoch": epoch,
        })

    if pedidos["qtd_nao_atribuidos"]:
        excecoes.append({
            "id": f"semrota:{data_iso}:{pedidos['qtd_nao_atribuidos']}",
            "severidade": "atencao",
            "tipo": "Sem rota",
            "descricao": f"{pedidos['qtd_nao_atribuidos']} pedido(s) com agendamento até hoje e ainda sem rota "
                         f"(ex: {', '.join(p['codigo'] for p in pedidos['nao_atribuidos'][:5])}).",
            "quando": None,
            "acao": {"tipo": "link", "url": f"/planejamento?data={data_iso}", "rotulo": "Planejar"},
            "_epoch": 0.0,
        })

    sem_motorista = [r for r in rotas if not r["motorista"] and r["estado"] not in ("concluida", "vazia")]
    for r in sem_motorista:
        excecoes.append({
            "id": f"semmotorista:{r['id']}",
            "rota_id": r["id"],
            "severidade": "atencao",
            "tipo": "Sem motorista",
            "descricao": f"Rota '{r['nome']}' ({r['total']} parada(s)) sem motorista atribuído.",
            "quando": None,
            "acao": {"tipo": "link", "url": f"/mapa-rotas?data={r.get('data_rota') or data_iso}", "rotulo": "Ver rota"},
            "_epoch": 0.0,
        })

    if amanha.get("qtd_travas"):
        excecoes.append({
            "id": f"travas:{amanha['data_iso']}:{amanha['qtd_travas']}",
            "severidade": "atencao",
            "tipo": "Planejamento",
            "descricao": f"{amanha['qtd_travas']} rascunho(s) de amanhã com trava estourada (paradas/caixas/distância).",
            "quando": None,
            "acao": {"tipo": "link", "url": f"/planejamento?data={amanha['data_iso']}", "rotulo": "Revisar"},
            "_epoch": 0.0,
        })

    # Vigia de pedidos abertos (28/09): um item por estado com prazo
    # vencido (pool parado, rota de ontem, insucesso sem reentrega...).
    # Só lê vigia_pedidos -- quem calcula é o timer do vigia.
    try:
        from vigia.consulta import excecoes_torre
        for x in excecoes_torre(data_iso):
            excecoes.append({**x, "_epoch": 0.0})
    except Exception as e:
        logger.warning(f"[torre] Vigia indisponível: {e}")

    # Batimento (05/10): divergencia REAL parada ha mais de 1 dia util, um
    # item por pedido, e um critico se a ultima rodada nao fechou. Só lê
    # batimento_* -- quem calcula é o timer das 07h25.
    try:
        from batimento.consulta import excecoes_torre as batimento_excecoes
        for x in batimento_excecoes(data_iso):
            excecoes.append({**x, "_epoch": 0.0})
    except Exception as e:
        logger.warning(f"[torre] Batimento indisponível: {e}")

    # Motorista sem app (iPhone, 08/10): rota de dia anterior com pedido
    # pendente aguardando baixa. Só lê o núcleo.
    try:
        from nucleo.baixa_sem_app import excecoes_torre as sem_app_excecoes
        for x in sem_app_excecoes(data_iso):
            excecoes.append({**x, "_epoch": 0.0})
    except Exception as e:
        logger.warning(f"[torre] Baixa sem app indisponível: {e}")

    tratadas_por_id = _buscar_tratadas([x["id"] for x in excecoes])
    ativas, tratadas = [], []
    for x in excecoes:
        epoch = x.pop("_epoch")
        registro = tratadas_por_id.get(x["id"])
        dup = next((b for b in x.get("badges", []) if b.get("tipo") == "duplicado"), None)
        if registro:
            tratadas.append({**x, "motivo": registro["motivo"], "tratado_em": registro["tratado_em"]})
        elif dup and x.get("tipo") == "Insucesso":
            # Duplicado em qualquer lugar = tratado (Hugo, 05/12).
            tratadas.append({**x, "motivo": dup["texto"], "tratado_em": ""})
        else:
            ativas.append((x, epoch))

    # Severidade primeiro (crítico antes de atenção -- é onde a decisão
    # é mais urgente), ocorrência mais nova primeiro dentro da mesma
    # faixa (pedido do Hugo, 17/08: "incluir novas ocorrências sempre
    # em primeiro lugar" -- sem isso, um insucesso novo podia nascer no
    # meio da lista, atrás de insucessos antigos do mesmo dia).
    ordem = {"critico": 0, "atencao": 1}
    ativas.sort(key=lambda par: (ordem.get(par[0]["severidade"], 9), -par[1]))
    tratadas.sort(key=lambda x: x["tratado_em"], reverse=True)
    return [x for x, _ in ativas], tratadas


# ── Planejamento de amanhã (rascunhos) ────────────────────────────────────────

def _resumo_amanha(data_alvo: date, token: str, fonte: str = rotas_torre.FONTE_VUUPT) -> dict:
    """Resumo do planejamento do dia seguinte à data da torre -- o
    fluxo real planeja amanhã hoje (job das 13h / botão Roteirização).
    Olha os rascunhos locais E as rotas já criadas direto na VUUPT
    (o job automático ainda cria lá, sem passar por rascunho)."""
    from planejamento_rotas import _badges_trava

    dia_seguinte = data_alvo + timedelta(days=1)
    try:
        rascunhos = rascunhos_rota.listar_rascunhos_do_dia(dia_seguinte)
    except Exception as e:
        logger.warning(f"[torre] Falha ao ler rascunhos de {dia_seguinte}: {e}")
        rascunhos = []

    qtd_travas = 0
    for r in rascunhos:
        try:
            if _badges_trava(r):
                qtd_travas += 1
        except Exception:
            pass

    # Sem include=services de propósito: só a contagem interessa aqui,
    # e o payload de rotas com serviços é pesado.
    rotas_vuupt = 0
    try:
        if fonte == rotas_torre.FONTE_NUCLEO:
            rotas_vuupt = rotas_torre.contar_rotas_dia(dia_seguinte)
        else:
            filtro = [
                {"field": "start_at", "operator": "gte", "value": dia_seguinte.strftime("%Y-%m-%d") + " 00:00:00"},
                {"field": "start_at", "operator": "lt", "value": (dia_seguinte + timedelta(days=1)).strftime("%Y-%m-%d") + " 00:00:00"},
            ]
            rotas_vuupt = sum(1 for r in listar_rotas(token, filtro=filtro) if r.get("status") != "canceled")
    except Exception as e:
        logger.warning(f"[torre] Falha ao contar rotas de {dia_seguinte} na VUUPT: {e}")

    return {
        "data_iso": dia_seguinte.isoformat(),
        "data_rotulo": dia_seguinte.strftime("%d/%m"),
        "qtd_rotas": len(rascunhos),
        "qtd_paradas": sum(len(r["paradas"]) for r in rascunhos),
        # rota da tarde nasce sem motorista de propósito (spec 23/10): não conta
        "sem_motorista": sum(1 for r in rascunhos if not r.get("agent_id") and r.get("turno") != "TARDE"),
        "qtd_travas": qtd_travas,
        "rotas_vuupt": rotas_vuupt,
    }


# ── Funil Stokki (cache + trava de sessão) ────────────────────────────────────

def buscar_funil_stokki(forcar: bool = False) -> dict:
    """
    Contagem outbound da Stokki com cache de TTL_FUNIL_STOKKI_SEG.

    NUNCA renova ao vivo enquanto algum agente do painel está RODANDO:
    a StokkiSession renova login sozinha quando a sessão expira, e um
    login concorrente derruba a sessão do agente em execução (401 em
    massa -- visto em produção). Nesses momentos serve o cache antigo
    marcado como 'adiado'.
    """
    with _lock_caches:
        idade = time.monotonic() - _cache_stokki["quando"]
        cache_valido = _cache_stokki["dados"] is not None and idade < TTL_FUNIL_STOKKI_SEG
    if cache_valido and not forcar:
        return _cache_stokki["dados"]

    if _rodando_fora_das_etapas():
        if _cache_stokki["dados"]:
            return {**_cache_stokki["dados"], "adiado": True}
        return {"ok": False, "adiado": True, "estagios": [],
                "erro": "Agente em execução -- consulta à Stokki adiada pra não derrubar a sessão."}

    try:
        # Imports locais: só paga o custo (bs4/playwright na cadeia da
        # sessão) quando o funil é de fato consultado.
        from stokki.auth import StokkiSession
        from stokki.pedidos import contar_pedidos

        sessao = StokkiSession(_carregar_config())
        bruto = contar_pedidos(sessao, "all")
        estagios = [
            {"chave": chave, "rotulo": rotulo, "total": int(bruto.get(chave) or 0)}
            for chave, rotulo in FUNIL_STOKKI
        ]
        dados = {
            "ok": True,
            "adiado": False,
            "estagios": estagios,
            "total": sum(e["total"] for e in estagios),
            "atualizado_em": datetime.now().strftime("%H:%M:%S"),
        }
    except Exception as e:
        logger.warning(f"[torre] Falha ao consultar contagem da Stokki: {e}")
        if _cache_stokki["dados"]:
            return {**_cache_stokki["dados"], "adiado": True}
        return {"ok": False, "adiado": False, "estagios": [], "erro": str(e)}

    with _lock_caches:
        _cache_stokki["quando"] = time.monotonic()
        _cache_stokki["dados"] = dados
    return dados


# ── Visão completa ────────────────────────────────────────────────────────────

def montar_opcoes_embarcador(linhas: list[tuple]) -> list[dict]:
    """Opções do filtro por embarcador da tela (Hugo, 05/10: "ver somente
    os pedidos da MARCHEF"). `linhas` = (sender_id, nome_remetente) do
    `interno`. Remetentes "GRUPO - FILIAL" (MARCHEF - JEE, MARCHEF -
    ALMAZ...) ganham também uma opção do grupo inteiro, com todos os
    sender_id dele; cada remetente continua escolhível sozinho."""
    por_grupo: dict[str, list[tuple[int, str]]] = {}
    for sender_id, nome in linhas:
        if not sender_id or not nome:
            continue
        nome = nome.strip()
        por_grupo.setdefault(nome.split(" - ")[0].strip().upper(), []).append((int(sender_id), nome))

    opcoes = []
    for grupo in sorted(por_grupo):
        membros = sorted(por_grupo[grupo], key=lambda m: m[1].upper())
        if len(membros) > 1:
            opcoes.append({"chave": f"g:{grupo}", "rotulo": f"{grupo} (grupo, {len(membros)})",
                           "sender_ids": [m[0] for m in membros], "grupo": True})
        for sender_id, nome in membros:
            opcoes.append({"chave": f"s:{sender_id}", "rotulo": nome,
                           "sender_ids": [sender_id], "grupo": False})
    return opcoes


def _opcoes_embarcador() -> list[dict]:
    db = _RAIZ / "dados" / "dados.db"
    try:
        conn = sqlite3.connect(db)
        try:
            linhas = conn.execute(
                "SELECT sender_id, nome_remetente FROM interno WHERE sender_id IS NOT NULL").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"[torre] Falha ao ler embarcadores pro filtro: {e}")
        return []
    return montar_opcoes_embarcador(linhas)


_RE_PS_NA_DESCRICAO = re.compile(r"#?PS-\d+(?:-[RC]\d+)?", re.I)


def _anotar_nf_torre(rotas: list, excecoes: list) -> None:
    """NF ao lado do PS (nucleo/nf_pedido): chips e paradas do mapa ganham `nf`; nas
    descricoes das excecoes cada PS vira "PS-1 · NF 123". UMA busca em lote."""
    from nucleo import nf_pedido
    itens = [p for r in rotas for p in (r.get("pedidos") or []) + (r.get("paradas") or []) if isinstance(p, dict)]
    mapa = nf_pedido.nf_por_codigo(
        [p.get("codigo") for p in itens] + [m for x in excecoes for m in _RE_PS_NA_DESCRICAO.findall(x.get("descricao") or "")])
    for p in itens:
        p["nf"] = nf_pedido.nf_do_codigo(p.get("codigo"), mapa) or nf_pedido.SEM_NF
    for x in excecoes:
        if x.get("codigo"):
            x["nf"] = nf_pedido.nf_do_codigo(x["codigo"], mapa) or nf_pedido.SEM_NF
        x["descricao"] = _RE_PS_NA_DESCRICAO.sub(
            lambda m: f"{m.group(0)} · NF {nf_pedido.nf_do_codigo(m.group(0), mapa) or nf_pedido.SEM_NF}",
            x.get("descricao") or "")


def _anotar_carregamento_torre(rotas: list, config: dict | None = None) -> None:
    """Selo do carregamento bipado em cada card (`carregamento` = selo ou None). Chave desligada: nem abre
    conexao. Conexao PROPRIA (a leitura pode gravar a heranca e commita). Nunca derruba a Torre."""
    for r in rotas:
        r["carregamento"] = None
    try:
        import expedicao_carregamento as ec
        if not ec.config_bipagem(config if config is not None else _carregar_config())["ativo"]:
            return
        conn = ec.conectar()
        try:
            selos = ec.selos_por_vuupt_route_id(conn, [r.get("id") for r in rotas])
        finally:
            conn.close()
        for r in rotas:
            r["carregamento"] = selos.get(r.get("id"))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[torre] Selo do carregamento nao carregado: {e}")


def buscar_dados_torre(data_alvo: date | None = None) -> dict:
    """Tudo que a torre mostra, menos o funil Stokki (endpoint próprio,
    com cache e trava de sessão) -- 1 fetch de serviços + 1 de rotas +
    tendência cacheada + leituras locais.

    Desde 15/09 (Hugo) a torre não é filtrada por data: as rotas são as
    ainda abertas de qualquer dia da janela (_coletar_rotas_abertas);
    `data_alvo` é só a âncora de HOJE pros KPIs de período, tendência,
    "sem rota" e "amanhã" (default: date.today())."""
    data_alvo = data_alvo or date.today()
    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)

    cfg_motoristas = config.get("motoristas", {})
    catalogo = None
    try:
        catalogo = CatalogoMotoristas.carregar(
            cfg_motoristas.get("planilha", ""), cfg_motoristas.get("json_fallback", ""))
        nomes_motoristas = {m.agent_id: m.nome for m in catalogo.motoristas if m.agent_id}
    except Exception as e:
        logger.warning(f"[torre] Falha ao carregar catálogo de motoristas: {e}")
        nomes_motoristas = {}
    motoristas_ativos = sum(1 for m in catalogo.motoristas if m.ativo) if catalogo else 0

    # torre.fonte_dados (05/12): 'nucleo' lê rotas, tendência, KPIs e
    # "amanhã" do nosso banco; o pool já sai do núcleo por planejamento.fonte_pool.
    fonte = rotas_torre.fonte_torre(config)
    rotas, agregado, rotas_brutas_hoje = _coletar_rotas_abertas(
        token, data_alvo, nomes_motoristas, _buscar_encerradas(), fonte)
    backlog = _coletar_backlog(vuupt, data_alvo, config)
    pedidos = _montar_pedidos_dia(agregado, backlog)
    _badges_insucessos(pedidos["insucessos"])
    etapas = montar_etapas_pipeline()
    amanha = _resumo_amanha(data_alvo, token, fonte)
    tendencia = _tendencia_com_cache(vuupt, data_alvo, fonte)
    kpis_periodo = _montar_kpis_periodo(token, data_alvo, rotas_brutas_hoje, motoristas_ativos, fonte)
    excecoes, tratadas = _montar_excecoes(pedidos, rotas, etapas, amanha, data_alvo)
    try:
        _anotar_nf_torre(rotas, excecoes)
    except Exception:  # noqa: BLE001  (a NF e informativa: nunca derruba a Torre)
        logger.exception("[torre] Falha ao anotar a NF")
    _anotar_carregamento_torre(rotas, config)

    # Base do mini mapa (mesmo endereço/geocache do mapa_rotas.py).
    base = None
    try:
        from geocodificacao import geocodificar
        from mapa_rotas import ENDERECO_BASE
        coords_base = geocodificar(ENDERECO_BASE, config.get("google_maps", {}).get("api_key", ""))
        if coords_base:
            base = {"lat": coords_base[0], "lng": coords_base[1]}
    except Exception as e:
        logger.warning(f"[torre] Falha ao geocodificar a base: {e}")

    rotas_por_estado = Counter(r["estado"] for r in rotas)
    qtd_criticos = sum(1 for x in excecoes if x["severidade"] == "critico")
    qtd_atencao = len(excecoes) - qtd_criticos
    semaforo = "critico" if qtd_criticos else ("atencao" if qtd_atencao else "ok")

    # Badge da Torre no menu lateral aproveita esta coleta (ver
    # _snapshot_fila_acao) -- de graça, sem nenhuma chamada a mais.
    with _lock_caches:
        _snapshot_fila_acao.update({
            "quando": time.monotonic(), "data_iso": data_alvo.isoformat(),
            "qtd": len(excecoes), "criticas": qtd_criticos,
        })

    gerado_em = datetime.now().strftime("%H:%M:%S")
    rotas_resumo = {
        "concluidas": rotas_por_estado.get("concluida", 0),
        "em_andamento": rotas_por_estado.get("em_andamento", 0),
        "nao_iniciadas": rotas_por_estado.get("nao_iniciada", 0),
        "atrasadas": sum(1 for r in rotas if r.get("atrasada")),
    }
    _publicar_resumo_dia(data_alvo, gerado_em, rotas_resumo, pedidos)

    return {
        "data_alvo": data_alvo.strftime("%d/%m/%Y"),
        "data_alvo_iso": data_alvo.isoformat(),
        "gerado_em": gerado_em,
        "semaforo": semaforo,
        "pedidos": pedidos,
        "rotas": rotas,
        "rotas_resumo": rotas_resumo,
        "janela_dias": DIAS_JANELA_TORRE,
        "etapas": etapas,
        "amanha": amanha,
        "tendencia": tendencia,
        "kpis_periodo": kpis_periodo,
        "excecoes": excecoes,
        "tratadas": tratadas,
        "respostas_tratativa": RESPOSTAS_TRATATIVA,
        "versao_tela": VERSAO_TELA,
        "base": base,
        "embarcadores": _opcoes_embarcador(),
    }


def snapshot_fila_acao(data_alvo: date) -> dict | None:
    """Último tamanho conhecido da Fila de ação pra `data_alvo`, sem
    disparar coleta nenhuma (ver _snapshot_fila_acao). Devolve None se
    ainda não há leitura, ou se a última é de outro dia.

    {"qtd": int, "criticas": int, "idade_seg": float}
    """
    with _lock_caches:
        snap = dict(_snapshot_fila_acao)
    if snap["qtd"] is None or snap["data_iso"] != data_alvo.isoformat():
        return None
    return {"qtd": snap["qtd"], "criticas": snap["criticas"],
            "idade_seg": time.monotonic() - snap["quando"]}


def _publicar_resumo_dia(data_alvo: date, gerado_em: str, rotas_resumo: dict, pedidos: dict) -> None:
    """Grava o resumo do dia pra página inicial. `pedidos` é o dicionário
    de _montar_pedidos_dia; só os quatro números que a tela usa ficam."""
    with _lock_caches:
        _snapshot_resumo_dia.update({
            "data_iso": data_alvo.isoformat(),
            "gerado_em": gerado_em,
            "rotas_resumo": dict(rotas_resumo),
            "pedidos": {
                "total": pedidos["total"],
                "entregues": pedidos["sucesso"],
                "insucessos": pedidos["falha"],
                "sem_rota": pedidos["qtd_nao_atribuidos"],
            },
        })


def snapshot_resumo_dia(data_alvo: date) -> dict | None:
    """Último resumo do dia conhecido, sem disparar coleta. None se ainda
    não há leitura ou se a última é de outro dia.

    {"gerado_em": "HH:MM:SS", "rotas_resumo": {...}, "pedidos": {...}}
    """
    with _lock_caches:
        snap = dict(_snapshot_resumo_dia)
    if snap.get("data_iso") is None or snap["data_iso"] != data_alvo.isoformat():
        return None
    return {"gerado_em": snap["gerado_em"], "rotas_resumo": dict(snap["rotas_resumo"]),
            "pedidos": dict(snap["pedidos"])}

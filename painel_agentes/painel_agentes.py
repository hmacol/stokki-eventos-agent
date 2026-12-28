# -*- coding: utf-8 -*-
"""
painel_agentes.py

Painel web pra rodar e acompanhar os agentes do agente_stokki_eventos
-- pedido do Hugo, 03/08: "rodar e acompanhar o processamento numa
tela web mais amigável que o cmd".

Mesmo padrão do dashboard_embarcadores/: Flask + HTTP Basic Auth
(config.yaml -> painel_agentes.usuario/.senha), waitress em produção.

COMO USAR (desenvolvimento):
    py -3.11 painel_agentes.py
COMO USAR (produção):
    py -3.11 -m waitress --host=0.0.0.0 --port=8070 painel_agentes:app
"""
import hmac
import io
import json
import logging
import math
import re
import sqlite3
import sys
import threading
import uuid
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

from homologacao import ambiente as _ambiente
_ambiente.exigir_coerencia(_RAIZ)
from homologacao.guarda import EnvioBloqueadoHomolog as _EnvioBloqueadoHomolog
from homologacao.ambiente import DesligadoNaHomologacao as _DesligadoNaHomologacao, homolog_ativo as _homolog_ativo

(Path(__file__).parent / "dados").mkdir(parents=True, exist_ok=True)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(Path(__file__).parent / "dados" / "painel_agentes.log", encoding="utf-8"),
    ],
)

from urllib.parse import urlencode, urlparse

import yaml
from flask import (
    Flask, Response, abort, g, redirect, render_template, request, url_for,
    jsonify, send_file, send_from_directory, session,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.routing import BuildError

from agentes import AGENTES, buscar_agente, categorias_ordenadas, montar_args_parametros
from executor import LOGS_DIR as _LOGS_EXECUCOES
from executor import (
    iniciar_execucao, iniciar_execucao_com_fila, iniciar_sequencia, buscar_execucao, buscar_ultima_execucao,
    listar_execucoes_recentes, ha_execucao_rodando, ha_execucao_pendente, ler_log, limpar_execucoes_travadas,
    encerrar_todas_execucoes, progresso_execucao,
)
from mapa_rotas import buscar_rotas_para_mapa
import acompanhamento_rotas
import chaves_sistema
import cancelar_finalizacao
import reabrir_rota
from laboratorio_rotas import buscar_dados_laboratorio
from planejamento_rotas import (
    buscar_dados_planejamento, buscar_pool_e_agendados, sincronizar_pool_agora, gerar_romaneio_pdf,
    carregar_documentos_do_rascunho, roteirizar_selecionados, incrementar_rascunhos_com_selecionados,
    alocar_motoristas_rascunhos, desalocar_motoristas_rascunhos, avisar_escala_motoristas, avisar_escala_motoristas, cancelar_pedido, verificar_duplicados, reagendar_pedido,
    reagendar_pedidos, checar_reagendamento_dia_fixo, editar_endereco_pedido, editar_endereco_pedidos,
    editar_nivel_horario_pedido, dias_atendimento_pedido, editar_transportadora_pedidos, listar_transportadoras_terceiros,
    marcar_dedicados, remover_dedicados,
    salvar_disponibilidade_dia, marcar_disponibilidade_periodo, limpar_disponibilidade_dia,
    publicar_oferta_rascunho, publicar_ofertas_em_lote, despublicar_oferta_rascunho, despublicar_ofertas_em_lote,
    ETAPAS_AGENTES_PLANEJAMENTO, montar_etapas_agentes_planejamento, SITUACAO_STOKKI_NAO_PRONTA,
    placas_veiculos_vuupt, seletor_veiculos, confirmar_envio_rascunhos,
)
from regras import veiculos as veiculos_regras
from regras import corte_roteirizacao
from avisar_motoristas_rotas import notificar_oferta_motoristas, push_ofertas_vps
from motoristas import dados_pagina_motoristas, url_app_motorista, listar_agentes_vuupt_nao_cadastrados, cadastrar_motorista, editar_motorista, MotoristaNaoEncontrado
from expedicao import listar_rotas_do_dia, gerar_romaneio_rota, gerar_folha_separacao, excluir_pedido_da_rota, MOTIVOS_EXCLUSAO
# Página pública do portal com regiões, dias de visita e calendário (Hugo, 14/10:
# botão na Torre pra consulta interna). Mesma constante que a página usa.
from portal_cliente.regioes_atendimento import URL_PUBLICA as URL_PAGINA_REGIOES
from portal_cliente import aula as aula_videos
# Calculadora de frete dedicado do portal (Hugo, 14/10: botão na Torre). Oculta
# dos clientes; a Torre entra como equipe pelo passe assinado (/torre/cotacao, 16/11).
from portal_cliente import entrada_equipe
import rascunhos_rota
import nf_tela
from nucleo import nf_pedido
import torre_controle
from nucleo import justificativas_sem_canhoto
import tratativas
import pedidos_parados_triagem
import consulta_expedicao
from coletas import banco as coletas_banco, folha_pdf as coletas_folha_pdf, ler_stokki as coletas_ler_stokki, \
    regras as coletas_regras, exemplo_homolog as coletas_exemplo_homolog
import acoes_pedidos
import documentos_email
import contadores_menu
import menu_fixadas
import pagina_inicial
import wms
import wms_pedidos
import wms_etiqueta_produto
import wms_caixas
import wms_conferencia
import wms_doca
import wms_leitura_etiqueta
import wms_pilotos
import wms_separacao
import wms_lotes_planilha
import wms_etiqueta_volume
import wms_fila_impressao
import expedicao_volumes
import expedicao_carregamento
import wms_faltas_recebimento
import wms_chegada
import wms_chegada_avisos
import wms_danfe
import wms_chegada_pdf
import acesso_telas
import assistente_casos as assistente_casos_tela
import avisos_pendencias
from galpao3d import banco as galpao3d_banco, estado as galpao3d_estado
import retornos
import pagamentos_pontuais
import relatorio_esporadicos as relatorio_esporadicos_mod
import remessa_itau as remessa_itau_mod
import remessa_itau_db as remessa_itau_db_mod
import compras

def _carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _adicionar_e_avisar(token, route_id, ids):
    """Inclui pedidos na rota enviada (Vuupt) e avisa o motorista por push (agrupado, atras da chave)."""
    import edicao_rota
    resultado = edicao_rota.adicionar_pedidos(token, route_id, ids, position="end")
    if resultado.get("ok"):
        try:
            from nucleo import push_motorista
            push_motorista.avisar(route_id, "pedido_entrou", quantidade=len(ids) - len(resultado.get("falharam") or []))
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning("push pedido_entrou da rota %s nao agendado", route_id)
    return resultado


app = Flask(__name__)
# Permite o painel morar sob um prefixo (ex: app.freshhub.com.br/painel,
# atrás do Caddy com `handle_path` + `header_up X-Forwarded-Prefix`) --
# sem isso, url_for()/redirect() gerariam link pra raiz do domínio, não
# pro prefixo. x_for/x_proto/x_host: 1 hop de proxy confiável (Caddy).
# Sem proxy na frente (uso local direto, LAN), os cabeçalhos X-Forwarded-*
# não existem e isso vira um no-op -- não muda o comportamento atual.
app.wsgi_app = ProxyFix(app.wsgi_app, x_prefix=1, x_proto=1, x_for=1, x_host=1)

# Sessão de login (substitui o Basic Auth do navegador, 17/08 -- pedido do
# Hugo por uma tela de login de verdade + botão de sair). secret_key
# assina o cookie de sessão -- sem ele, a sessão não é criptograficamente
# segura contra forjar/adulterar. 14 dias: painel de uso operacional
# diário, não precisa logar de novo toda hora.
_cfg_inicial = _carregar_config()
_secret_key = _cfg_inicial.get("painel_agentes", {}).get("secret_key", "")
if not _secret_key:
    raise RuntimeError(
        "painel_agentes.secret_key ausente no config.yaml -- gere uma string "
        "aleatória forte (ex: python -c \"import secrets; print(secrets.token_hex(32))\") "
        "antes de subir o painel."
    )
app.secret_key = _secret_key
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=14)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


@app.context_processor
def _telas_liberadas_no_template():
    """Lista de telas do acesso personalizado (None = segue o nivel), pro
    menu lateral e os links entre telas."""
    return {"telas_liberadas": g.get("telas_liberadas"), "menu_fixadas": _menu_fixadas_do_login}


def _menu_fixadas_do_login() -> list:
    """Telas que o login fixou no menu (menu_fixadas.py). So o menu chama, e
    falha de banco deixa o menu sem a area Fixadas em vez de derrubar a tela."""
    usuario = session.get("usuario")
    if not usuario:
        return []
    try:
        conn = menu_fixadas.conectar()
        try:
            return menu_fixadas.listar(conn, usuario)
        finally:
            conn.close()
    except sqlite3.Error:
        logging.getLogger(__name__).exception("menu: nao deu pra ler as telas fixadas de %s", usuario)
        return []

# Roda uma vez, assim que o painel sobe -- destrava qualquer execução
# que ficou presa em RODANDO por causa de um encerramento à força do
# processo anterior (ex: Ctrl+C no meio de uma execução, pedido do
# Hugo 04/08). Nada pode estar genuinamente rodando nesse momento.
limpar_execucoes_travadas()


def _nivel_das_credenciais(usuario: str, senha: str, cfg_painel: dict):
    """Confere usuário/senha contra os cinco pares possíveis e devolve o
    nível de acesso correspondente ("total", "operador", "leitura",
    "expedicao" ou "galpao"), ou None se não bateram com nenhum deles."""
    if not usuario or not senha:
        return None
    usuario_total = cfg_painel.get("usuario")
    senha_total = cfg_painel.get("senha")
    if usuario_total and senha_total and hmac.compare_digest(usuario, usuario_total) \
            and hmac.compare_digest(senha, senha_total):
        return "total"
    usuario_operador = cfg_painel.get("usuario_operador")
    senha_operador = cfg_painel.get("senha_operador")
    if usuario_operador and senha_operador and hmac.compare_digest(usuario, usuario_operador) \
            and hmac.compare_digest(senha, senha_operador):
        return "operador"
    usuario_leitura = cfg_painel.get("usuario_leitura")
    senha_leitura = cfg_painel.get("senha_leitura")
    if usuario_leitura and senha_leitura and hmac.compare_digest(usuario, usuario_leitura) \
            and hmac.compare_digest(senha, senha_leitura):
        return "leitura"
    usuario_expedicao = cfg_painel.get("usuario_expedicao")
    senha_expedicao = cfg_painel.get("senha_expedicao")
    if usuario_expedicao and senha_expedicao and hmac.compare_digest(usuario, usuario_expedicao) \
            and hmac.compare_digest(senha, senha_expedicao):
        return "expedicao"
    usuario_galpao = cfg_painel.get("usuario_galpao")
    senha_galpao = cfg_painel.get("senha_galpao")
    if usuario_galpao and senha_galpao and hmac.compare_digest(usuario, usuario_galpao) \
            and hmac.compare_digest(senha, senha_galpao):
        return "galpao"
    # Nível "atendimento" (09/09, Hugo): só a tela /atendimento (chat e
    # chamados do portal do cliente). Total e operador também a acessam.
    # Ampliado 28/09 (Hugo): também Torre, Pedidos Parados, Tratativas,
    # Consulta e Expedição -- vê tudo e trata ocorrência, mas não roda
    # agente, não encerra rota nem exclui pedido de rota.
    usuario_atendimento = cfg_painel.get("usuario_atendimento")
    senha_atendimento = cfg_painel.get("senha_atendimento")
    if usuario_atendimento and senha_atendimento and hmac.compare_digest(usuario, usuario_atendimento) \
            and hmac.compare_digest(senha, senha_atendimento):
        return "atendimento"
    # Logins nominais (02/10, Hugo): pra pessoa ter login proprio em vez de
    # dividir o par do nivel -- a acao fica registrada no nome dela. Desde
    # 23/10 moram no banco (acesso_telas.painel_usuarios), editados na /acessos.
    conta = acesso_telas.conferir_senha(usuario, senha)
    if conta and conta["nivel"] in acesso_telas.NIVEIS:
        return conta["nivel"]
    return None


def _logins_fixos(cfg_painel: dict) -> set:
    chaves = ("usuario", "usuario_operador", "usuario_leitura", "usuario_expedicao", "usuario_galpao",
              "usuario_atendimento")
    return {cfg_painel.get(c) for c in chaves if cfg_painel.get(c)}


# Limite de tentativas no /login (23/10: 5 senhas erradas travavam 15 min)
# SAIU em 29/10 a pedido do Hugo: senha errada nao trava mais o login do painel.


# Deslogar por inatividade (24/10, Hugo; 27/10 subiu de 30 min pra 6 h): 6 h
# sem a pessoa mexer na tela derruba a sessao. Conta como uso: abrir/navegar pra uma pagina e o aviso
# que o _sessao_inativa_script.html manda ao clicar, digitar, tocar ou rolar.
# As consultas automaticas das telas (Torre, contadores do menu, status da
# execucao a cada 2 s) NAO contam, senao ninguem cairia nunca. Galpao e
# expedicao (logins fixos de aparelho compartilhado) ficam de fora.
_INATIVIDADE_MAX = timedelta(hours=6)
_NIVEIS_SEM_EXPIRAR = ("galpao", "expedicao")


def _uso_de_verdade() -> bool:
    if request.endpoint == "api_sessao_atividade":
        return True
    # Sec-Fetch-Mode=navigate so vem quando a pessoa abre a pagina; fetch()
    # manda "cors"/"same-origin". Navegador antigo sem o cabecalho: GET de
    # pagina conta como uso.
    return request.method == "GET" and not request.path.startswith(f"{request.script_root}/api/") \
        and request.headers.get("Sec-Fetch-Mode", "navigate") == "navigate"


def _sessao_na_versao(conta: dict) -> bool:
    """Senha redefinida ou trocada sobe a versao_senha da conta: sessao
    aberta com a senha anterior deixa de valer (sem isso, uma sessao velha
    escolheria a senha nova em /trocar-senha). Sessao de antes da coluna
    existir conta como versao 0."""
    return session.get("versao_senha", 0) == conta["versao_senha"]


def _pagina_inicial(nivel: str, telas) -> str:
    # Página inicial (/inicio, 29/09) pra quem usa o painel inteiro.
    # Expedição e galpão têm uma tela só e nem acesso ao /inicio --
    # cair nele levaria direto a um 403 pós-login.
    paginas = [t for t in telas or [] if t in acesso_telas.PAGINAS]
    if paginas:
        return url_for(paginas[0])
    return {"expedicao": url_for("expedicao"), "galpao": url_for("wms")}.get(nivel) or url_for("inicio")


def requer_auth(f=None, *, niveis=("total",)):
    """Login por sessão (cookie assinado) com quatro níveis: "total"
    (usuario/senha, acesso irrestrito), "operador" (usuario_operador/
    senha_operador, opera Torre de Controle, Planejamento de Rotas e
    cadastro de Motoristas, mas não roda agentes avulsos nem vê o
    Histórico), "leitura" (usuario_leitura/senha_leitura, só as telas e
    APIs marcadas com niveis=(..., "leitura"), sem nenhum botão de ação) e
    "expedicao" (usuario_expedicao/senha_expedicao, só a tela /expedicao e
    o PDF de romaneio -- nada mais do painel, nem em modo leitura) e
    "galpao" (usuario_galpao/senha_galpao, só a tela /wms de endereçamento
    do galpão e suas APIs, 04/09 -- login fixo do aparelho compartilhado;
    quem opera se identifica por nome + PIN dentro da tela).
    Rota sem `niveis` exige nível total. Pedido do Hugo, 13/08: time
    acompanha Torre e Planejamento sem poder disparar ações; nível
    "operador" adicionado 17/08 pra quem toca a operação do dia a dia sem
    precisar de acesso total; nível "expedicao" adicionado 18/08 pra
    restringir o time de expedição só à tela de impressão de documentos.
    Trocado de Basic Auth pra tela de login de verdade + botão de sair,
    17/08 -- Basic Auth não tem um jeito confiável de "deslogar" (o
    navegador guarda a senha até fechar/limpar cache)."""
    if f is not None:
        return requer_auth(niveis=niveis)(f)

    def decorator(func):
        @wraps(func)
        def decorado(*args, **kwargs):
            config = _carregar_config()
            cfg_painel = config.get("painel_agentes", {})
            if not cfg_painel.get("usuario") or not cfg_painel.get("senha"):
                return (
                    "Painel de agentes desabilitado: configure painel_agentes.usuario "
                    "e painel_agentes.senha no config.yaml antes de subir.", 500,
                )
            nivel = session.get("nivel_acesso")
            if nivel is None:
                if request.path.startswith(f"{request.script_root}/api/"):
                    return jsonify({"erro": "Sessão expirada -- faça login de novo."}), 401
                # QR code da folha de coleta (16/11, Hugo): o celular da doca entra e volta pra coleta
                if request.endpoint == "expedicao_coleta_tela":
                    return redirect(url_for("login", proximo=f"coleta{request.view_args['coleta_id']}"))
                return redirect(url_for("login"))
            # "Derrubar todas as sessoes" (24/10, /acessos): sessao de rodada
            # anterior cai, de qualquer login.
            if session.get("rodada_sessoes", 0) != acesso_telas.rodada_sessoes()["rodada"]:
                session.clear()
                if request.path.startswith(f"{request.script_root}/api/"):
                    return jsonify({"erro": "Sessão encerrada -- faça login de novo."}), 401
                return redirect(url_for("login"))
            # Login nominal (23/10): nivel e nome vem do banco a cada request,
            # entao mudanca feita na /acessos vale sem novo login. Senha
            # provisoria trava tudo ate a pessoa trocar.
            conta = acesso_telas.conta(session.get("usuario"))
            if conta:
                if not conta["ativo"] or not _sessao_na_versao(conta):
                    session.clear()
                    if request.path.startswith(f"{request.script_root}/api/"):
                        return jsonify({"erro": "Seu acesso mudou -- faça login de novo."}), 401
                    return redirect(url_for("login"))
                if conta["trocar_senha"]:
                    if request.path.startswith(f"{request.script_root}/api/"):
                        return jsonify({"erro": "Troque a senha provisória antes de continuar."}), 403
                    return redirect(url_for("trocar_senha"))
                if conta["nivel"] != nivel:
                    session["nivel_acesso"] = nivel = conta["nivel"]
            g.nome_usuario = (conta or {}).get("nome") or ""
            # Sessao parada (24/10, Hugo): 30 min sem uso de verdade -> login.
            if nivel not in _NIVEIS_SEM_EXPIRAR:
                agora = datetime.now().timestamp()
                ultimo = session.get("ultimo_uso")
                if ultimo and agora - ultimo > _INATIVIDADE_MAX.total_seconds():
                    session.clear()
                    if request.path.startswith(f"{request.script_root}/api/"):
                        return jsonify({"erro": "Sessão encerrada por 30 min sem uso -- faça login de novo."}), 401
                    return redirect(url_for("login"))
                if ultimo is None or _uso_de_verdade():
                    session["ultimo_uso"] = agora
            # Acesso personalizado (21/10, acesso_telas.py): vale a lista de
            # telas, com poder de total dentro delas, no lugar do nivel.
            telas = conta["telas"] if conta else None
            if telas is not None:
                if not acesso_telas.caminho_liberado(request.path, telas):
                    abort(403, "Essa tela não está liberada pro seu usuário.")
                nivel = "total"
            elif nivel not in niveis:
                abort(403, "Seu usuário não tem permissão pra essa ação.")
            g.nivel_acesso = nivel
            g.telas_liberadas = telas
            return func(*args, **kwargs)
        return decorado
    return decorator


# Homologacao (FRESH_AMBIENTE=homolog): faixa, erros amigaveis, saude e tela de envios.
# Sem a variavel nada disso age.
if _ambiente.homolog_ativo():
    from homologacao import flask_homolog
    flask_homolog.instalar(app, servico="painel", requer_auth=requer_auth)


def exige_mesma_origem(f):
    """
    Bloqueia POSTs cuja Origin/Referer não seja deste próprio host --
    proteção contra CSRF (achado da auditoria de 09/08: as rotas que
    disparam/derrubam agentes só tinham Basic Auth, que o navegador
    reanexa automaticamente a qualquer POST same-origin, inclusive um
    form auto-submit hospedado em outro site). Aplicado só nas rotas
    POST de ação -- não muda em nada o uso normal via navegador, que
    sempre manda Origin/Referer em um submit de formulário.
    """
    @wraps(f)
    def decorado(*args, **kwargs):
        origem = request.headers.get("Origin") or request.headers.get("Referer")
        if not origem or urlparse(origem).netloc != request.host:
            abort(403, "Origem da requisição não confere (proteção CSRF).")
        return f(*args, **kwargs)
    return decorado


def _resolver_data_alvo_planejamento(body: dict) -> date | None:
    """Descobre a data-alvo do plano que uma chamada de mutação do
    /api/planejamento/* afeta, pra bloquear ação sobre plano de dia já
    passado (pedido do Hugo, 23/08: uma data anterior a hoje é só
    consulta -- sem edição/cancelamento nem Pool). Tenta, nessa ordem:
    'data_alvo' direto no corpo (rotas que operam a data inteira, ex.
    alocar-motoristas/roteirizar-selecionados/nova-rota); senão, o
    primeiro rascunho_id referenciado (direto, em 'rascunho_ids', em
    'rascunho_origem_id'/'rascunho_destino_id', ou dentro de 'itens')
    -- todo rascunho tocado numa mesma chamada pertence ao mesmo
    lote/dia, então o primeiro que existir já basta. None quando o
    corpo não referencia nem data nem rascunho (ex. cancelar-pedido/
    reagendar-pedido/editar-endereco só com service_id, sem
    rascunho_id -- é sempre um pedido do Pool, que já não existe pra
    data passada) ou quando nenhum id referenciado resolve pra um
    rascunho existente -- nesses casos não há o que bloquear aqui, e o
    handler segue tratando erro de dado inexistente do jeito de sempre."""
    valor = body.get("data_alvo")
    if valor:
        try:
            return datetime.strptime(valor, "%Y-%m-%d").date()
        except ValueError:
            return None

    candidatos_id = [body.get("rascunho_id"), body.get("rascunho_origem_id"), body.get("rascunho_destino_id")]
    candidatos_id.extend(body.get("rascunho_ids") or [])
    for item in (body.get("itens") or []):
        if isinstance(item, dict):
            candidatos_id.append(item.get("rascunho_id") or item.get("rascunho_origem_id"))

    for rascunho_id in candidatos_id:
        if rascunho_id is None:
            continue
        try:
            rascunho = rascunhos_rota.buscar_rascunho(int(rascunho_id))
        except (TypeError, ValueError):
            continue
        if rascunho:
            return date.fromisoformat(rascunho["data_alvo"])
    return None


def bloqueia_planejamento_passado(f):
    """Recusa (403) qualquer mutação do planejamento (edição, exclusão,
    envio, cancelamento, oferta) que caia sobre o plano de um dia
    anterior a hoje -- dia passado é só consulta (pedido do Hugo,
    23/08). Aplicado só nas rotas de mutação que fazem sentido escopar
    por dia (não em disparo de agente nem disponibilidade de
    motoristas, que não são sobre editar o plano de um dia específico
    já fechado)."""
    @wraps(f)
    def decorado(*args, **kwargs):
        body = request.get_json(force=True, silent=True) or {}
        data_alvo = _resolver_data_alvo_planejamento(body)
        if data_alvo and data_alvo < date.today():
            return jsonify({
                "erro": f"Plano de {data_alvo.strftime('%d/%m/%Y')} já passou -- essa tela só permite consulta pra dia anterior a hoje.",
            }), 403
        return f(*args, **kwargs)
    return decorado


def requer_token_impressao(f):
    """Autenticação por token fixo pro print-agent local (Fase 7, 17/08)
    -- é máquina-a-máquina (um script rodando via Agendador do Windows,
    sem navegador/usuário), então não faz sentido usar a sessão de login.
    Token comparado com hmac.compare_digest (mesmo cuidado contra timing
    attack já usado em _nivel_das_credenciais)."""
    @wraps(f)
    def decorado(*args, **kwargs):
        config = _carregar_config()
        token_esperado = config.get("painel_agentes", {}).get("token_impressao", "")
        token_recebido = request.headers.get("X-Token-Impressao", "")
        if not token_esperado or not hmac.compare_digest(token_recebido, token_esperado):
            abort(401, "Token de impressão inválido ou ausente.")
        return f(*args, **kwargs)
    return decorado


# roteirizacao/gerar_pdf_romaneios.py grava em roteirizacao/dados/romaneios/<AAAA-MM-DD>/*.pdf
# (PASTA_ROMANEIOS lá) -- essas rotas só SERVEM o que já foi gerado, nunca geram nada.
PASTA_ROMANEIOS_DIA = _RAIZ / "roteirizacao" / "dados" / "romaneios"
_PADRAO_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PADRAO_NOME_PDF = re.compile(r"^[\w\-.]+\.pdf$")


@app.route("/api/romaneios/pendentes")
@requer_token_impressao
def api_romaneios_pendentes():
    """Lista os romaneios já gerados HOJE -- o print-agent local pergunta
    isso periodicamente e decide, do lado dele, o que ainda não imprimiu
    (o controle do que já foi impresso fica só local, de propósito: essa
    VPS não sabe nem precisa saber o que já saiu fisicamente na impressora)."""
    hoje = date.today().isoformat()
    pasta = PASTA_ROMANEIOS_DIA / hoje
    romaneios = []
    if pasta.is_dir():
        for caminho in sorted(pasta.glob("*.pdf")):
            romaneios.append({
                "nome": caminho.name,
                "url": url_for("api_romaneio_pdf", data=hoje, nome_arquivo=caminho.name),
            })
    return jsonify({"data": hoje, "romaneios": romaneios})


@app.route("/api/romaneios/<data>/<nome_arquivo>")
@requer_token_impressao
def api_romaneio_pdf(data, nome_arquivo):
    """Serve o PDF de um romaneio já gerado. Valida `data`/`nome_arquivo`
    contra um padrão fixo antes de tocar no filesystem -- sem isso, um
    ".." no nome do arquivo vazaria pra fora de PASTA_ROMANEIOS_DIA
    (path traversal)."""
    if not _PADRAO_DATA.match(data) or not _PADRAO_NOME_PDF.match(nome_arquivo):
        abort(400, "Data ou nome de arquivo inválido.")
    caminho = PASTA_ROMANEIOS_DIA / data / nome_arquivo
    if not caminho.is_file():
        abort(404, "Romaneio não encontrado.")
    return send_file(caminho, mimetype="application/pdf", download_name=nome_arquivo)


@app.route("/login", methods=["GET", "POST"])
def login():
    erro = None
    if request.method == "POST":
        config = _carregar_config()
        cfg_painel = config.get("painel_agentes", {})
        usuario = request.form.get("usuario", "")
        senha = request.form.get("senha", "")
        nivel = _nivel_das_credenciais(usuario, senha, cfg_painel)
        conta = acesso_telas.conta(usuario) if nivel else None
        telas = conta["telas"] if conta else None
        paginas = [t for t in telas or [] if t in acesso_telas.PAGINAS]
        if nivel is None:
            erro = "Usuário ou senha incorretos."
        elif telas is not None and not paginas:
            erro = "Seu usuário não tem nenhuma tela liberada. Fale com o Hugo."
        else:
            session.clear()
            session.permanent = True
            session["nivel_acesso"] = nivel
            session["usuario"] = usuario
            session["ultimo_uso"] = datetime.now().timestamp()
            session["rodada_sessoes"] = acesso_telas.rodada_sessoes()["rodada"]
            if conta:
                session["versao_senha"] = conta["versao_senha"]
            if conta and conta["trocar_senha"]:
                return redirect(url_for("trocar_senha"))
            # Exceção: o link da aula (WhatsApp da equipe) volta pros vídeos.
            if request.args.get("proximo") == "aula":
                return redirect(url_for("aula_equipe"))
            # E o QR code da folha de coleta volta pra coleta (so o numero vem do link).
            volta = re.fullmatch(r"coleta(\d{1,9})", request.args.get("proximo") or "")
            if volta:
                return redirect(url_for("expedicao_coleta_tela", coleta_id=int(volta[1])))
            # Todo acesso cai no Inicio (24/10, Hugo), nao na tela que a pessoa
            # tentava abrir. Galpao, expedicao e personalizado sem o Inicio
            # vao pra tela deles (_pagina_inicial).
            return redirect(_pagina_inicial(nivel, telas))
    return render_template("login.html", erro=erro)


@app.route("/trocar-senha", methods=["GET", "POST"])
def trocar_senha():
    """Troca obrigatoria da senha provisoria do login nominal (23/10): a
    /acessos cadastra ou redefine com senha provisoria e requer_auth manda
    pra ca ate a pessoa escolher a dela."""
    conta = acesso_telas.conta(session.get("usuario")) if session.get("nivel_acesso") else None
    if not conta or not conta["ativo"] or not _sessao_na_versao(conta) \
            or session.get("rodada_sessoes", 0) != acesso_telas.rodada_sessoes()["rodada"]:
        session.clear()
        return redirect(url_for("login"))
    if not conta["trocar_senha"]:
        return redirect(_pagina_inicial(conta["nivel"], conta["telas"]))
    erro = None
    if request.method == "POST":
        origem = request.headers.get("Origin") or request.headers.get("Referer")
        if not origem or urlparse(origem).netloc != request.host:
            abort(403, "Origem da requisição não confere (proteção CSRF).")
        nova = request.form.get("nova", "")
        if nova != request.form.get("repetir", ""):
            erro = "As duas senhas não conferem."
        else:
            conn = acesso_telas.conectar()
            try:
                versao = acesso_telas.trocar_senha(conn, conta["usuario"], nova, session.get("versao_senha", 0))
                if versao is None:
                    session.clear()
                    return redirect(url_for("login"))
                session["versao_senha"] = versao
                return redirect(_pagina_inicial(conta["nivel"], conta["telas"]))
            except ValueError as e:
                erro = str(e)
            finally:
                conn.close()
    return render_template("login.html", erro=erro, trocar=True, usuario=conta["usuario"])


def _segundos_restantes():
    """Quanto falta pra sessao cair por inatividade; None pra quem nao expira."""
    if g.nivel_acesso in _NIVEIS_SEM_EXPIRAR or session.get("nivel_acesso") in _NIVEIS_SEM_EXPIRAR:
        return None
    restante = _INATIVIDADE_MAX.total_seconds() - (datetime.now().timestamp() - session.get("ultimo_uso", 0))
    return max(0, int(restante))


@app.route("/api/sessao/atividade", methods=["POST"])
@requer_auth(niveis=acesso_telas.NIVEIS)
@exige_mesma_origem
def api_sessao_atividade():
    """A pessoa mexeu na tela (_sessao_inativa_script.html): requer_auth ja renovou o ultimo_uso."""
    return jsonify({"restante": _segundos_restantes()})


@app.route("/api/sessao/estado")
@requer_auth(niveis=acesso_telas.NIVEIS)
def api_sessao_estado():
    """Consulta sem renovar: 401 se a sessao ja caiu, senao quanto falta."""
    return jsonify({"restante": _segundos_restantes()})


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@requer_auth
def index():
    agentes_por_categoria = {}
    ha_algo_rodando = False
    for agente in AGENTES:
        ultima = buscar_ultima_execucao(agente["id"])
        rodando = bool(ultima and ultima["status"] == "RODANDO")
        ha_algo_rodando = ha_algo_rodando or rodando
        item = {**agente, "ultima_execucao": ultima, "rodando": rodando}
        agentes_por_categoria.setdefault(agente["categoria"], []).append(item)

    categorias = [(c, agentes_por_categoria[c]) for c in categorias_ordenadas()]
    encerrado_param = request.args.get("encerrado")
    return render_template(
        "index.html", categorias=categorias, ha_algo_rodando=ha_algo_rodando,
        quantidade_encerrada=encerrado_param,
        # valor inicial dos campos de data (agentes com 'parametros' tipo date)
        hoje_iso=date.today().isoformat(),
    )


@app.route("/rodar/<agente_id>", methods=["POST"])
@requer_auth
@exige_mesma_origem
def rodar(agente_id):
    agente = buscar_agente(agente_id)
    if not agente:
        return "Agente não encontrado.", 404
    if ha_execucao_rodando(agente_id):
        return "Esse agente já está rodando -- espera terminar antes de rodar de novo.", 409

    modo_teste = request.form.get("modo_teste") == "on"
    # Campos extras do cartão (ex: data dos romaneios) -> argv do script.
    try:
        args_extra = montar_args_parametros(agente, request.form) or None
    except ValueError as e:
        return str(e), 400
    execucao_id = iniciar_execucao(agente, modo_teste, args_extra=args_extra)
    return redirect(url_for("execucao", execucao_id=execucao_id))


@app.route("/execucao/<int:execucao_id>")
@requer_auth
def execucao(execucao_id):
    exec_info = buscar_execucao(execucao_id)
    if not exec_info:
        return "Execução não encontrada.", 404
    agente = buscar_agente(exec_info["agente_id"])
    return render_template("execucao.html", execucao=exec_info, agente=agente)


@app.route("/execucao/<int:execucao_id>/status")
@requer_auth
def execucao_status(execucao_id):
    exec_info = buscar_execucao(execucao_id)
    if not exec_info:
        return jsonify({"erro": "não encontrada"}), 404
    progresso = progresso_execucao(execucao_id) if exec_info["status"] == "RODANDO" else None
    return jsonify({
        "status": exec_info["status"],
        "codigo_saida": exec_info["codigo_saida"],
        "finalizado_em": exec_info["finalizado_em"],
        "log": ler_log(execucao_id),
        "percentual": (progresso or {}).get("percentual"),
        "eta_segundos": (progresso or {}).get("eta_segundos"),
    })


@app.route("/api/agentes/progresso")
@requer_auth
def agentes_progresso():
    """Progresso (%/ETA) de todo agente RODANDO agora -- usado pelo
    polling da grade de Agentes (index.html), que não tinha nenhuma
    atualização ao vivo antes disso (pedido do Hugo, 24/08)."""
    resultado = {}
    for agente in AGENTES:
        ultima = buscar_ultima_execucao(agente["id"])
        if ultima and ultima["status"] == "RODANDO":
            progresso = progresso_execucao(ultima["id"]) or {}
            resultado[agente["id"]] = {
                "execucao_id": ultima["id"],
                "percentual": progresso.get("percentual"),
                "eta_segundos": progresso.get("eta_segundos"),
            }
    return jsonify(resultado)


@app.route("/encerrar-tudo", methods=["POST"])
@requer_auth
@exige_mesma_origem
def encerrar_tudo():
    quantidade = encerrar_todas_execucoes()
    return redirect(url_for("index", encerrado=quantidade))


@app.route("/historico")
@requer_auth
def historico():
    execucoes = listar_execucoes_recentes(100)
    return render_template("historico.html", execucoes=execucoes)


@app.route("/api/sidebar/contadores")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "expedicao", "galpao", "atendimento"))
def api_sidebar_contadores():
    """Números dos badges do menu lateral (base.html). Chamado pelo JS
    depois do load de qualquer página e a cada poucos minutos -- nunca
    na renderização. Toda a lógica (o que é barato, o que é caro, o que
    cada nível pode ver) está em contadores_menu.py."""
    contadores = contadores_menu.contadores(g.nivel_acesso, _niveis_por_contador(), _identidade_demandas())
    resp = jsonify({"contadores": contadores, "avisos": _avisos_da_pessoa(contadores)})
    return _com_cookie_aparelho(resp)


def _identidade_demandas():
    """Quem esta logado, pro badge das Demandas (por usuario). Falha aqui
    so tira o badge, nunca derruba os outros contadores."""
    try:
        conn = demandas.conectar()
        try:
            return demandas.identidade(conn, session.get("usuario") or g.nivel_acesso, session.get("nivel_acesso"),
                                       g.get("telas_liberadas"),
                                       session.get("demandas_nome") or session.get("atendente_nome"))
        finally:
            conn.close()
    except Exception as e:
        logging.getLogger(__name__).warning(f"[contadores] Identidade das demandas falhou: {e}")
        return None


# Aviso de pendencias (spec 2026-10-24-aviso-pendencias-painel): a faixa no
# topo das telas vem junto do poll do menu; "ignorar" e por pessoa.
_NIVEIS_AVISO = ("total", "operador", "logistica", "leitura", "expedicao", "galpao", "atendimento")
_COOKIE_APARELHO = "aviso_aparelho"


def _pessoa_do_aviso() -> str:
    """Login nominal -> 'login:<usuario>'. Login de nivel (compartilhado) ->
    'aparelho:<uuid>' do cookie aviso_aparelho; sem cookie valido, gera um
    (o cookie vai na resposta, ver _com_cookie_aparelho)."""
    if acesso_telas.conta(session.get("usuario")):
        return f"login:{session.get('usuario')}"
    try:
        uid = str(uuid.UUID(request.cookies.get(_COOKIE_APARELHO, "")))
    except ValueError:
        uid = str(uuid.uuid4())
        g.aviso_aparelho_novo = uid
    return f"aparelho:{uid}"


def _com_cookie_aparelho(resp):
    uid = g.get("aviso_aparelho_novo")
    if uid:
        resp.set_cookie(_COOKIE_APARELHO, uid, max_age=365 * 24 * 3600, httponly=True, samesite="Lax",
                        secure=app.config["SESSION_COOKIE_SECURE"])
    return resp


def _avisos_da_pessoa(contadores: dict) -> list:
    """Avisos do perfil, sem os ignorados, com `destino` ja resolvido pelo
    url_for (prefixo do Caddy). Nunca derruba o poll do menu."""
    if not avisos_pendencias.ATIVO:
        return []
    try:
        pessoa = _pessoa_do_aviso()
        telas = g.get("telas_liberadas")
        brutos = avisos_pendencias.montar(
            g.nivel_acesso, contadores, None if telas is None else set(telas),
            telas is not None and "aprovar_embarcadores" in telas)
        conn = avisos_pendencias.conectar()
        try:
            brutos = avisos_pendencias.filtrar_ignorados(conn, pessoa, brutos, datetime.now())
        finally:
            conn.close()
        itens = {i["chave"]: i for i in avisos_pendencias.CATALOGO}
        avisos = []
        for a in brutos:
            item = itens[a["chave"]]
            try:
                destino = url_for(item["endpoint_destino"])
            except BuildError:
                logging.getLogger(__name__).debug(f"[avisos] Tela '{item['endpoint_destino']}' ainda nao existe; aviso '{a['chave']}' omitido")
                continue
            if "?" in item["destino"]:
                destino += "?" + item["destino"].split("?", 1)[1]
            avisos.append({"chave": a["chave"], "texto": a["texto"], "qtd": a["qtd"],
                           "destino": destino, "vermelho": a["vermelho"]})
        return avisos
    except Exception as e:
        logging.getLogger(__name__).warning(f"[avisos] Falha ao montar os avisos: {e}")
        return []


@app.route("/api/avisos/ignorar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_AVISO)
@exige_mesma_origem
def api_avisos_ignorar():
    """Esconde um aviso pra essa pessoa por IGNORAR_MINUTOS."""
    corpo = request.get_json(silent=True) or {}
    chave, qtd = corpo.get("chave"), corpo.get("qtd")
    if chave not in {i["chave"] for i in avisos_pendencias.CATALOGO}:
        return jsonify({"erro": "Aviso desconhecido."}), 400
    if not isinstance(qtd, int) or isinstance(qtd, bool) or qtd < 0:
        return jsonify({"erro": "qtd precisa ser um inteiro >= 0."}), 400
    agora = datetime.now()
    conn = avisos_pendencias.conectar()
    try:
        avisos_pendencias.ignorar(conn, _pessoa_do_aviso(), chave, qtd, agora)
    finally:
        conn.close()
    ate = agora + timedelta(minutes=avisos_pendencias.IGNORAR_MINUTOS)
    return _com_cookie_aparelho(jsonify({"ok": True, "ate": ate.isoformat(timespec="seconds")}))


@app.route("/api/menu/fixar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_AVISO)
@exige_mesma_origem
def api_menu_fixar():
    """Fixa ou desafixa uma tela no menu de quem esta logado (menu_fixadas.py).
    Aceita qualquer pagina do painel: o menu so desenha a que o login enxerga."""
    corpo = request.get_json(silent=True) or {}
    rota, fixar = corpo.get("rota"), corpo.get("fixar")
    if not isinstance(rota, str) or rota not in app.view_functions:
        return jsonify({"erro": "Tela desconhecida."}), 400
    if not isinstance(fixar, bool):
        return jsonify({"erro": "Faltou dizer se é pra fixar (true) ou desafixar (false)."}), 400
    conn = menu_fixadas.conectar()
    try:
        menu_fixadas.definir(conn, session["usuario"], rota, fixar)
        fixadas = menu_fixadas.listar(conn, session["usuario"])
    finally:
        conn.close()
    return jsonify({"ok": True, "fixadas": fixadas})


# ── Pedidos do portal: executar ou recusar a solicitação do cliente ──────────

_NIVEIS_SOLICITACAO = ("total", "operador", "logistica")


def _criado_em_curto(valor) -> str:
    """'2026-10-24T09:05:00' -> '24/10 09:05' (devolve o texto cru se não casar)."""
    v = str(valor or "").replace("T", " ")
    if len(v) >= 16 and v[4] == "-" and v[7] == "-":
        return f"{v[8:10]}/{v[5:7]} {v[11:16]}"
    return v


@app.route("/solicitacoes-portal")
@requer_auth(niveis=_NIVEIS_SOLICITACAO)
def solicitacoes_portal():
    return render_template("solicitacoes_portal.html")


@app.route("/api/solicitacoes-portal")
@requer_auth(niveis=_NIVEIS_SOLICITACAO)
def api_solicitacoes_portal():
    from portal_cliente import envio_pedidos
    conn = envio_pedidos.conectar()
    try:
        linhas = envio_pedidos.listar_solicitacoes_pendentes(conn)
    finally:
        conn.close()
    # envio em CANCELANDO ainda esta na fila do worker (nao e acionavel aqui)
    linhas = [s for s in linhas if s.get("status_envio") != "CANCELANDO"]
    itens = [{
        "id": s["id"],
        "tipo": s["tipo"],
        "rotulo": envio_pedidos.ROTULOS_SOLICITACAO.get(s["tipo"], s["tipo"]),
        "embarcador": s.get("cnpj_embarcador") or "",
        "codigo_pedido": s.get("codigo_pedido") or "",
        "numero_nf": s.get("numero_nf") or "",
        "destinatario": s.get("destinatario_nome") or "",
        "criado_em": _criado_em_curto(s.get("criado_em")),
        "detalhe": s.get("detalhes") or "",
    } for s in linhas]
    nf_pedido.anotar_nf(itens, "codigo_pedido", "nf")   # NF que o envio nao guardou vem do pedido
    for it in itens:
        it["numero_nf"] = it["numero_nf"] or it.pop("nf")
        it.pop("nf", None)
    return jsonify({"solicitacoes": itens})


@app.route("/api/solicitacoes-portal/<int:solicitacao_id>/executar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_SOLICITACAO)
@exige_mesma_origem
def api_solicitacoes_portal_executar(solicitacao_id):
    """Síncrono (ação pontual de um operador; a trava da Stokki espera até 60 s)."""
    from portal_cliente import envio_pedidos, solicitacoes_execucao
    try:
        deps = solicitacoes_execucao.dependencias_reais(_carregar_config(), usuario=session.get("usuario") or "")
        conn = envio_pedidos.conectar()
        try:
            resultado = solicitacoes_execucao.executar(conn, solicitacao_id, deps)
        finally:
            conn.close()
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 503 amigavel
    except Exception:
        logging.getLogger(__name__).exception(f"[solicitacoes-portal] Falha ao executar {solicitacao_id}")
        return jsonify({"ok": False, "mensagem": "Erro inesperado ao executar. Veja o log do painel."}), 500
    return jsonify(resultado)


@app.route("/api/solicitacoes-portal/<int:solicitacao_id>/recusar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_SOLICITACAO)
@exige_mesma_origem
def api_solicitacoes_portal_recusar(solicitacao_id):
    from portal_cliente import envio_pedidos, solicitacoes_execucao
    corpo = request.get_json(silent=True) or {}
    resposta = corpo.get("resposta")
    resposta = resposta.strip() if isinstance(resposta, str) else ""
    if not resposta or len(resposta) > 500:
        return jsonify({"ok": False, "mensagem": "Informe a resposta ao cliente (até 500 caracteres)."}), 400
    conn = envio_pedidos.conectar()
    try:
        solicitacoes_execucao.recusar(conn, solicitacao_id, resposta)
    except ValueError as e:
        return jsonify({"ok": False, "mensagem": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True, "mensagem": "Solicitação recusada."})


def _niveis_por_contador() -> dict:
    """Acesso personalizado: so os contadores das telas liberadas."""
    telas = g.get("telas_liberadas")
    if telas is None:
        return contadores_menu.NIVEIS_POR_CONTADOR
    return {c: (g.nivel_acesso,) if c in telas else () for c in contadores_menu.NIVEIS_POR_CONTADOR}


@app.route("/inicio")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def inicio():
    """Página inicial do painel (29/09): o que espera ação de quem logou,
    números do dia e, só pro total, as rotinas. O HTML sobe sem número
    nenhum; o JS busca /api/inicio/dados depois do load (mesma regra dos
    badges do menu: nunca esperar fonte cara na renderização)."""
    return render_template("inicio.html", mostra_rotinas=g.nivel_acesso == "total")


@app.route("/api/inicio/dados")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_inicio_dados():
    niveis = _niveis_por_contador()
    dados = pagina_inicial.montar_dados(
        g.nivel_acesso, url_for, niveis_por_contador=niveis,
        contadores=lambda nivel: contadores_menu.contadores(nivel, niveis))
    telas = g.get("telas_liberadas")
    if telas is not None and "aprovar_embarcadores" not in telas:
        dados.pop("cadastros_embarcador", None)
    return jsonify(dados)


@app.route("/mapa-rotas")
@requer_auth(niveis=("total", "operador", "leitura"))
def mapa_rotas():
    data_param = request.args.get("data")
    if data_param:
        try:
            data_alvo = datetime.strptime(data_param, "%Y-%m-%d").date()
        except ValueError:
            data_alvo = date.today() + timedelta(days=1)
    else:
        data_alvo = date.today() + timedelta(days=1)

    try:
        dados = buscar_rotas_para_mapa(data_alvo)
        erro = None
    except Exception as e:
        dados = None
        erro = str(e)

    return render_template(
        "mapa_rotas.html", dados=dados, erro=erro,
        data_alvo_input=data_alvo.strftime("%Y-%m-%d"),
    )


@app.route("/expedicao")
@requer_auth(niveis=("total", "operador", "leitura", "expedicao", "atendimento"))
def expedicao():
    """Tela de impressão pro time de expedição (Hugo, 18/08): nome da
    rota, motorista e um botão por rota pra imprimir a papelada (NFs +
    boletos + canhoteira)."""
    data_alvo = _parse_data_param()
    try:
        rotas = listar_rotas_do_dia(data_alvo)
        erro = None
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar dados de expedição")
        rotas = []
        erro = str(e)
    return render_template(
        "expedicao.html", rotas=rotas, erro=erro, data_alvo_input=data_alvo.isoformat(),
        motivos_exclusao=MOTIVOS_EXCLUSAO,
        # "Excluir da Rota" só faz sentido de hoje em diante -- dia
        # passado é só consulta aqui (mesma regra de planejamento_rotas.
        # py, ver expedicao.excluir_pedido_da_rota) -- e nível "leitura"
        # não tem botão de ação nenhum, por definição (ver docstring de
        # requer_auth). Esconde a opção em vez de deixar o usuário
        # tentar e levar 401/erro do servidor.
        # Nível "atendimento" (28/09) também só consulta e imprime aqui.
        pode_excluir=data_alvo >= date.today() and g.nivel_acesso not in ("leitura", "atendimento"),
    )


@app.route("/api/expedicao/romaneio/<int:rota_id>")
@requer_auth(niveis=("total", "operador", "leitura", "expedicao", "atendimento"))
def api_expedicao_romaneio(rota_id):
    """Gera (sempre fresco) e serve o PDF de romaneio de uma rota já
    criada na VUUPT -- mesmo padrão do botão 'Imprimir rota' do
    planejamento, ver expedicao.py::gerar_romaneio_rota."""
    data_alvo = _parse_data_param()
    try:
        caminho = gerar_romaneio_rota(data_alvo, rota_id)
    except ValueError as e:
        return str(e), 404
    except Exception as e:
        logging.getLogger(__name__).exception(f"Falha ao gerar romaneio da rota {rota_id}")
        return f"Falha ao gerar romaneio: {e}", 500
    return send_file(caminho, mimetype="application/pdf", download_name=caminho.name)


@app.route("/api/expedicao/separacao/<int:rota_id>")
@app.route("/api/expedicao/separacao", defaults={"rota_id": None})
@requer_auth(niveis=("total", "operador", "leitura", "expedicao", "atendimento"))
def api_expedicao_separacao(rota_id):
    """Folha de separacao (PDF): de uma rota, ou de todas as rotas do dia num
    PDF so (sem rota_id). Ver expedicao.py::gerar_folha_separacao."""
    data_alvo = _parse_data_param()
    try:
        caminho = gerar_folha_separacao(data_alvo, rota_id)
    except ValueError as e:
        return str(e), 404
    except Exception as e:
        logging.getLogger(__name__).exception(f"Falha ao gerar folha de separacao (rota {rota_id})")
        return f"Falha ao gerar folha de separação: {e}", 500
    return send_file(caminho, mimetype="application/pdf", download_name=caminho.name)


@app.route("/api/expedicao/excluir-pedido", methods=["POST"])
@requer_auth(niveis=("total", "operador", "expedicao"))
@exige_mesma_origem
def api_expedicao_excluir_pedido():
    """Tira 1 pedido de uma rota já criada na VUUPT -- "Excluir da Rota"
    no menu de contexto de um chip de pedido da tela de expedição
    (Hugo, 23/08): motivo (dropdown fixo, ver expedicao.MOTIVOS_EXCLUSAO)
    + observação livre, gravados pra auditoria. Fora do nível "leitura"
    de propósito -- é uma ação que muda a rota na VUUPT. Ver
    expedicao.py::excluir_pedido_da_rota."""
    body = request.get_json(force=True)
    try:
        rota_id = int(body["rota_id"])
        service_id = int(body["service_id"])
        motivo = str(body["motivo"])
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400
    observacao = (body.get("observacao") or "").strip()
    data_alvo = _parse_data_param()

    resultado = excluir_pedido_da_rota(data_alvo, rota_id, service_id, motivo, observacao,
                                       session.get("usuario", ""))
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify(resultado)


# Consulta de pedido (Hugo, 02/10): na separação da rota o operador não
# acha um pedido e quer saber se ele deveria estar no galpão. Só leitura;
# o galpão também consulta. Os mesmos níveis estão no item do menu
# (_menu_lateral_nav.html) -- mexer nos dois lugares.
NIVEIS_CONSULTA_PEDIDO = ("total", "operador", "expedicao", "galpao")


@app.route("/expedicao/consulta")
@requer_auth(niveis=NIVEIS_CONSULTA_PEDIDO)
def expedicao_consulta():
    return render_template("consulta_pedido_expedicao.html")


@app.route("/api/expedicao/consulta")
@requer_auth(niveis=NIVEIS_CONSULTA_PEDIDO)
def api_expedicao_consulta():
    """Veredito de UM pedido cruzando Vuupt e Stokki ao vivo -- ver
    consulta_expedicao.py. 400 código inválido, 503 Vuupt fora."""
    try:
        veredito = consulta_expedicao.consultar(request.args.get("codigo", ""))
        nf_pedido.anotar_nf([veredito], "codigo", "nf")
        return jsonify(veredito)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except consulta_expedicao.ConsultaIndisponivel as e:
        return jsonify({"erro": str(e)}), 503
    except Exception as e:
        logging.getLogger(__name__).exception("Falha na consulta de pedido da expedição")
        return jsonify({"erro": f"Falha na consulta: {e}"}), 500


# ── Coletas da Expedicao (Hugo, 12/11) ───────────────────────────────────────
# Pedido de retirada sai por aqui: folha impressa (COL-n), o motorista preenche,
# e nome, placa e a FOTO da folha sao obrigatorios pra confirmar. A lista vem
# de coletas/ler_stokki.py (timer de 10 min); quem expede e o robo
# (expedir_pedidos.py --coleta N), que confere a foto de novo.
NIVEIS_COLETA_VER = ("total", "operador", "leitura", "atendimento", "logistica", "expedicao", "galpao")
NIVEIS_COLETA_AGIR = ("total", "operador", "expedicao", "galpao")
_COLETA_FOTO_MAX = 12 * 1024 * 1024
_COLETA_LEITURA_ATRASADA_MIN = 30


def _coletas_pasta_fotos() -> Path:
    return coletas_banco.DB_PATH.parent / "coletas"


def _coletas_erro(e):
    return jsonify({"erro": str(e)}), (404 if "não encontrada" in str(e) else 400)


def _coletas_despachar(conn, coleta_id: int, codigos: list) -> dict:
    """Poe o robo na fila de execucoes. Homologacao: nada vai a Stokki, a coleta conclui simulada."""
    agente = buscar_agente(acoes_pedidos.AGENTE_EXPEDICAO)

    def iniciar(args_extra):
        return iniciar_execucao_com_fila(agente, modo_teste=False, ids_do_grupo=AGENTES_PLANEJAMENTO_IDS,
                                         args_extra=args_extra)
    try:
        r = acoes_pedidos.expedir_stokki(codigos, _autor_acao_pedidos(), iniciar=iniciar, pasta=_LOGS_EXECUCOES,
                                         coleta=coleta_id)
    except (_EnvioBloqueadoHomolog, _DesligadoNaHomologacao):   # a fila de agentes e desligada na bancada
        coletas_regras.aplicar_resultados(
            conn, coleta_id, {c: {"ok": True, "mensagem": "homologação: registrado, nada foi à Stokki"} for c in codigos},
            simulada=True)
        return {"ok": True, "simulada": True}
    except Exception:
        logging.getLogger(__name__).exception("coleta %s: falha ao por a expedicao na fila", coleta_id)
        r = {"ok": False, "erro": "não consegui pôr a expedição na fila"}
    if not r.get("ok"):   # a coleta fica confirmada (a foto vale); os pedidos ficam em "falhou" pra tentar de novo
        coletas_regras.aplicar_resultados(conn, coleta_id, {c: {"ok": False, "mensagem": r.get("erro")} for c in codigos})
        return {"ok": True, "aviso": r.get("erro")}
    coletas_regras.registrar_execucao(conn, coleta_id, r["execucao_id"], r["token"])
    return {"ok": True, "execucao_id": r["execucao_id"], "na_fila": r["na_fila"]}


def _coletas_com_nf(*listas_de_pedidos) -> None:
    """Completa `nf` dos pedidos das folhas/grupos de coleta (a folha guarda a NF da hora
    em que foi gerada; sem ela, vale a de nucleo/nf_pedido). UMA busca em lote."""
    nf_tela.completar_nf([p for lista in listas_de_pedidos for p in lista])


@app.route("/expedicao/coletas")
@requer_auth(niveis=NIVEIS_COLETA_VER)
def expedicao_coletas():
    conn = coletas_banco.conectar()
    try:
        exemplo = _homolog_ativo()
        if exemplo:   # a bancada nunca le a Stokki: lista de exemplo com a copia dos dados
            coletas_exemplo_homolog.preencher(conn, forcar=True)   # a rota ja conferiu o ambiente
        lista = coletas_regras.a_coletar(conn)
        folhas = [coletas_regras.coleta(conn, c["id"]) for c in coletas_regras.abertas(conn)]
        historico = coletas_regras.historico(conn)
        ultima = coletas_ler_stokki.ultima_leitura(conn)
        assinatura = coletas_regras.assinatura(conn)
    finally:
        conn.close()
    _coletas_com_nf(*[c["pedidos"] for c in folhas], *[gr["pedidos"] for gr in lista["grupos"]],
                    *[h.get("pedidos") or [] for h in historico])
    atrasada = not exemplo
    if ultima and not exemplo:
        atrasada = (datetime.now() - datetime.strptime(ultima, coletas_banco.FMT)).total_seconds() > 60 * _COLETA_LEITURA_ATRASADA_MIN
    return render_template("coletas_expedicao.html", grupos=lista["grupos"], sem_cadastro=lista["sem_cadastro"],
                           folhas=folhas, historico=historico, ultima_leitura=ultima, leitura_atrasada=atrasada,
                           pode_agir=g.nivel_acesso in NIVEIS_COLETA_AGIR, max_pedidos=coletas_regras.MAX_PEDIDOS,
                           exemplo=exemplo, foco=None, assinatura=assinatura)


@app.route("/expedicao/coletas/<int:coleta_id>")
@requer_auth(niveis=NIVEIS_COLETA_VER)
def expedicao_coleta_tela(coleta_id: int):
    """Uma coleta so: e onde o QR code da folha impressa cai. O celular da doca
    tira a foto, digita nome e placa e confirma daqui (Hugo, 13/11)."""
    conn = coletas_banco.conectar()
    try:
        c = coletas_regras.coleta(conn, coleta_id)
    except coletas_regras.ErroColeta:
        abort(404)
    finally:
        conn.close()
    _coletas_com_nf(c["pedidos"])
    return render_template("coletas_expedicao.html", foco=c, folhas=[c], grupos=[], sem_cadastro=[], historico=[],
                           ultima_leitura=None, leitura_atrasada=False, exemplo=_homolog_ativo(),
                           pode_agir=g.nivel_acesso in NIVEIS_COLETA_AGIR, max_pedidos=coletas_regras.MAX_PEDIDOS)


@app.route("/api/expedicao/coletas/estado")
@requer_auth(niveis=NIVEIS_COLETA_VER)
def api_expedicao_coletas_estado():
    conn = coletas_banco.conectar()
    try:
        return jsonify({"assinatura": coletas_regras.assinatura(conn)})
    finally:
        conn.close()


@app.route("/api/expedicao/coletas/folha", methods=["POST"])
@requer_auth(niveis=NIVEIS_COLETA_AGIR)
@exige_mesma_origem
def api_expedicao_coletas_folha():
    """Gera a folha de coleta: JSON {ids: [id_stokki]} -> {coleta_id, numero}."""
    body, erro = _corpo_json()
    if erro:
        return erro
    conn = coletas_banco.conectar()
    try:
        ids = body.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
            return jsonify({"erro": "ids inválidos."}), 400
        coleta_id = coletas_regras.gerar_folha(conn, ids, _autor_acao_pedidos())
    except coletas_regras.ErroColeta as e:
        return _coletas_erro(e)
    finally:
        conn.close()
    return jsonify({"ok": True, "coleta_id": coleta_id, "numero": coletas_banco.numero(coleta_id)})


@app.route("/expedicao/coletas/<int:coleta_id>/folha.pdf")
@requer_auth(niveis=NIVEIS_COLETA_VER)
def expedicao_coleta_folha(coleta_id: int):
    conn = coletas_banco.conectar()
    try:
        c = coletas_regras.coleta(conn, coleta_id)
    except coletas_regras.ErroColeta:
        abort(404)
    finally:
        conn.close()
    # o QR da folha abre esta coleta no celular da doca (endereco publico, via ProxyFix)
    url = url_for("expedicao_coleta_tela", coleta_id=coleta_id, _external=True)
    return Response(coletas_folha_pdf.gerar(c, url=url), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{c["numero"]}.pdf"'})


@app.route("/expedicao/coletas/<int:coleta_id>/foto")
@requer_auth(niveis=NIVEIS_COLETA_VER)
def expedicao_coleta_foto(coleta_id: int):
    conn = coletas_banco.conectar()
    try:
        c = coletas_regras.coleta(conn, coleta_id)
    except coletas_regras.ErroColeta:
        abort(404)
    finally:
        conn.close()
    nome = c.get("foto_arquivo") or ""
    caminho = _coletas_pasta_fotos() / nome
    if not re.fullmatch(r"COL-\d+-[0-9a-f]{8}\.jpg", nome) or not caminho.is_file():
        abort(404)
    return send_file(caminho, max_age=3600)


def _coletas_salvar_foto(coleta_id: int, arquivo) -> str:
    """Valida (imagem de verdade, ate 12 MB) e regrava como JPEG. Devolve o nome do arquivo."""
    from PIL import Image, ImageOps
    dados = arquivo.read(_COLETA_FOTO_MAX + 1) if arquivo else b""
    if not dados:
        raise coletas_regras.ErroColeta("A foto da folha preenchida é obrigatória.")
    if len(dados) > _COLETA_FOTO_MAX:
        raise coletas_regras.ErroColeta("Foto grande demais (máximo 12 MB).")
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(dados)))
        img.thumbnail((2200, 2200))
        img = img.convert("RGB")
    except Exception:
        raise coletas_regras.ErroColeta("O arquivo enviado não é uma foto.")
    pasta = _coletas_pasta_fotos()
    pasta.mkdir(parents=True, exist_ok=True)
    nome = f"COL-{coleta_id}-{uuid.uuid4().hex[:8]}.jpg"
    img.save(pasta / nome, format="JPEG", quality=85)
    return nome


@app.route("/api/expedicao/coletas/<int:coleta_id>/confirmar", methods=["POST"])
@requer_auth(niveis=NIVEIS_COLETA_AGIR)
@exige_mesma_origem
def api_expedicao_coleta_confirmar(coleta_id: int):
    """multipart: ids (id_stokki dos que sairam, separados por virgula), motorista_nome, placa, foto.
    Nenhum id = cancela a folha. Foto, nome e placa obrigatorios (Hugo, 12/11)."""
    ids = [int(i) for i in re.findall(r"\d+", request.form.get("ids", ""))]
    nome_motorista, placa = request.form.get("motorista_nome", ""), request.form.get("placa", "")
    usuario = _autor_acao_pedidos()
    conn = coletas_banco.conectar()
    foto = ""
    try:
        c = coletas_regras.coleta(conn, coleta_id)
        if not ids or c["status"] != "ABERTA":   # cancelar, ou recusar sem gravar foto
            codigos = coletas_regras.confirmar(conn, coleta_id, ids, nome_motorista, placa, "", usuario)
            return jsonify({"ok": True, "cancelada": True})
        if not nome_motorista.strip() or not placa.strip():
            coletas_regras.confirmar(conn, coleta_id, ids, nome_motorista, placa, "x", usuario)   # levanta o erro certo
        foto = _coletas_salvar_foto(coleta_id, request.files.get("foto"))
        codigos = coletas_regras.confirmar(conn, coleta_id, ids, nome_motorista, placa, foto, usuario)
        foto = ""   # daqui pra frente a foto pertence a coleta
        return jsonify(_coletas_despachar(conn, coleta_id, codigos))
    except coletas_regras.ErroColeta as e:
        return _coletas_erro(e)
    finally:
        if foto:
            (_coletas_pasta_fotos() / foto).unlink(missing_ok=True)
        conn.close()


@app.route("/api/expedicao/coletas/<int:coleta_id>/cancelar", methods=["POST"])
@requer_auth(niveis=NIVEIS_COLETA_AGIR)
@exige_mesma_origem
def api_expedicao_coleta_cancelar(coleta_id: int):
    conn = coletas_banco.conectar()
    try:
        coletas_regras.cancelar_folha(conn, coleta_id, _autor_acao_pedidos())
    except coletas_regras.ErroColeta as e:
        return _coletas_erro(e)
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/expedicao/coletas/<int:coleta_id>/tentar-de-novo", methods=["POST"])
@requer_auth(niveis=NIVEIS_COLETA_AGIR)
@exige_mesma_origem
def api_expedicao_coleta_tentar(coleta_id: int):
    conn = coletas_banco.conectar()
    try:
        return jsonify(_coletas_despachar(conn, coleta_id, coletas_regras.tentar_de_novo(conn, coleta_id)))
    except coletas_regras.ErroColeta as e:
        return _coletas_erro(e)
    finally:
        conn.close()


@app.route("/api/expedicao/coletas/<int:coleta_id>/retirar", methods=["POST"])
@requer_auth(niveis=NIVEIS_COLETA_AGIR)
@exige_mesma_origem
def api_expedicao_coleta_retirar(coleta_id: int):
    body, erro = _corpo_json()
    if erro:
        return erro
    conn = coletas_banco.conectar()
    try:
        coletas_regras.retirar_pedido(conn, coleta_id, int(body.get("id_stokki") or 0), _autor_acao_pedidos())
    except coletas_regras.ErroColeta as e:
        return _coletas_erro(e)
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/expedicao/coletas/<int:coleta_id>/andamento")
@requer_auth(niveis=NIVEIS_COLETA_VER)
def api_expedicao_coleta_andamento(coleta_id: int):
    """Estado da coleta. Quando o robo termina, grava o resultado por pedido (uma vez)."""
    conn = coletas_banco.conectar()
    try:
        c = coletas_regras.coleta(conn, coleta_id)
        rodando = any(p["estado"] == "EXPEDINDO" for p in c["pedidos"])
        if rodando and c["status"] == "CONFIRMADA":
            execucao = buscar_execucao(c["execucao_id"]) if c["execucao_id"] else None
            r = acoes_pedidos.andamento_expedicao(execucao, c["token"] or "", _LOGS_EXECUCOES)
            if not r.get("ok") or r.get("estado") == "fim":
                coletas_regras.aplicar_resultados(conn, coleta_id, r.get("resultados") or {})
                c = coletas_regras.coleta(conn, coleta_id)
                rodando = False
    except coletas_regras.ErroColeta as e:
        return _coletas_erro(e)
    finally:
        conn.close()
    return jsonify({"ok": True, "status": c["status"], "rodando": rodando,
                    "pedidos": [{"codigo": p["codigo"], "estado": p["estado"], "mensagem": p["mensagem"]}
                                for p in c["pedidos"]]})


def _parse_data_param(padrao_amanha: bool = False) -> date:
    data_param = request.args.get("data")
    padrao = date.today() + timedelta(days=1) if padrao_amanha else date.today()
    if not data_param:
        return padrao
    try:
        return datetime.strptime(data_param, "%Y-%m-%d").date()
    except ValueError:
        return padrao


@app.route("/planejamento")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def planejamento():
    data_alvo = _parse_data_param()
    try:
        dados = buscar_dados_planejamento(data_alvo)
        erro = None
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar dados de planejamento")
        dados = None
        erro = str(e)

    return render_template(
        "planejamento_rotas.html", dados=dados, erro=erro,
        data_alvo_input=data_alvo.isoformat(),
        # dia anterior a hoje é só consulta (pedido do Hugo, 23/08) --
        # some com toda a barra de ação/edição, independente do nível
        # de acesso (ver bloqueia_planejamento_passado pro reforço
        # equivalente no backend das rotas de mutação).
        pode_editar=g.nivel_acesso in ("total", "operador", "logistica") and data_alvo >= date.today(),
        justificativas=justificativas_sem_canhoto.JUSTIFICATIVAS,
        motivos_sem_sucesso=torre_controle.motivos_sem_sucesso(),
        # "Tirar da rota" no card da rota enviada (10/11): mesma lista da Torre
        motivos_exclusao=MOTIVOS_EXCLUSAO,
        # selo "sem carro" recalculado no card depois de trocar motorista/carro
        agentes_sem_carro=sorted(veiculos_regras.AGENTES_SEM_CARRO),
        # botao "Divulgar em grupos" no card da rota OFERTADA (24/12)
        divulgacao_grupos=chaves_sistema.ligado(_carregar_config(), "api_motorista.divulgacao_rotas.ativo"),
        # corte da roteirizacao: todos veem, so "total" (administrador) edita
        corte=corte_roteirizacao.detalhe_corte(),
        pode_editar_corte=g.nivel_acesso == "total",
    )


@app.route("/api/planejamento/corte", methods=["POST"])
@requer_auth(niveis=("total",))
def api_planejamento_corte():
    """Salva o horario de corte da roteirizacao (so administrador)."""
    body = request.get_json(force=True, silent=True) or {}
    try:
        # auditoria: nome da conta; sem nome (login legado), o login da sessao
        quem = g.get("nome_usuario") or session.get("usuario") or "admin"
        hhmm = corte_roteirizacao.definir_corte(body.get("corte"), quem)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, **corte_roteirizacao.detalhe_corte(), "hhmm": hhmm})


@app.route("/planejamento/mobile")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def planejamento_mobile():
    """Antiga versão mobile "lite" de /planejamento (17/08, só leitura +
    ações básicas, sem mapa). Desde 04/09 a própria tela /planejamento
    tem o modo celular completo (abas Pool / Rotas / Mapa / Mais, mesmo
    JS e endpoints do desktop) -- esta rota só redireciona pra lá, pra
    não quebrar a barra inferior da torre mobile e links salvos."""
    data_alvo = _parse_data_param()
    return redirect(url_for("planejamento", data=data_alvo.isoformat(), modo="mobile"))


# IDs dos agentes acionáveis pela barra de botões do planejamento --
# usada pra validar o agente_id recebido em /rodar (não deixa essa
# tela disparar qualquer agente do sistema, só os dela).
AGENTES_PLANEJAMENTO_IDS = tuple(e["agente_id"] for e in ETAPAS_AGENTES_PLANEJAMENTO)

# Subconjunto que entra na ordem de execução do "Executar tudo" --
# Expedição fica de fora (etapa "incluir_executar_tudo": False em
# planejamento_rotas.py: atua sobre pedidos já entregues, roda pela
# tarefa agendada própria, não faz parte do fluxo de criar rota pro
# dia seguinte).
AGENTES_PLANEJAMENTO_EXECUTAR_TUDO_IDS = tuple(
    e["agente_id"] for e in ETAPAS_AGENTES_PLANEJAMENTO if e.get("incluir_executar_tudo", True)
)


@app.route("/api/planejamento/agentes/etapas")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_planejamento_agentes_etapas():
    """Estado da barra de agentes do planejamento (leitura barata no
    SQLite) -- mesmo padrão de /api/torre/etapas, só que restrito aos
    agentes relevantes pra essa tela."""
    return jsonify({"etapas": montar_etapas_agentes_planejamento()})


@app.route("/api/planejamento/agentes/rodar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_planejamento_agentes_rodar():
    """Dispara um agente da barra do planejamento. Importação aceita
    filtro (pedido/embarcador -> --pedido/--embarcador do pipeline.py)
    e Expedição aceita seleção de pedidos (30/08: "pedidos" com códigos
    separados por vírgula/espaço -> --pedido do expedir_pedidos.py, que
    roda o fluxo normal restrito só a eles; vazio = rodada completa) --
    tudo via argv extra, sem precisar de uma entrada nova em agentes.py
    pra cada combinação possível."""
    body = request.get_json(force=True)
    agente_id = body.get("agente_id", "")
    if agente_id not in AGENTES_PLANEJAMENTO_IDS:
        return jsonify({"erro": "Esse agente não faz parte da barra do planejamento."}), 400
    agente = buscar_agente(agente_id)
    if not agente:
        return jsonify({"erro": "Agente não encontrado."}), 404
    if ha_execucao_pendente(agente_id):
        return jsonify({"erro": "Essa etapa já está rodando ou na fila -- espera terminar antes de rodar de novo."}), 409

    args_extra = None
    if agente_id == "somente_importacao":
        pedido = (body.get("pedido") or "").strip()
        embarcador = (body.get("embarcador") or "").strip()
        args_extra = []
        if pedido:
            args_extra += ["--pedido", pedido]
        if embarcador:
            args_extra += ["--embarcador", embarcador]
        args_extra = args_extra or None
    elif agente_id == "somente_expedicao":
        # Aceita "PS-1, PS-2 PS-3" (vírgula, espaço ou ponto-e-vírgula) e
        # valida o formato aqui mesmo -- um token errado viraria só um
        # warning perdido no log do agente, melhor barrar antes de rodar.
        codigos = [c for c in re.split(r"[\s,;]+", (body.get("pedidos") or "").strip()) if c]
        invalidos = [c for c in codigos if not re.fullmatch(r"#?PS-?\d{4,6}(-[A-Za-z]\d+)*", c, re.IGNORECASE)]
        if invalidos:
            return jsonify({"erro": f"Código(s) de pedido inválido(s): {', '.join(invalidos)} "
                                    f"-- use o formato PS-XXXXX."}), 400
        if codigos:
            args_extra = ["--pedido"] + codigos
    elif agente.get("parametros"):
        # Agentes com campos declarados em agentes.py (hoje: Gerar
        # Romaneios com "data" -> --data). O front pode mandar a data
        # da tela (DATA_ALVO_ISO) pra gerar os PDFs do dia planejado.
        try:
            args_extra = montar_args_parametros(agente, body) or None
        except ValueError as e:
            return jsonify({"erro": str(e)}), 400

    # Se outra etapa da barra já está rodando (ou na fila), entra na
    # fila em vez de disparar em paralelo -- pedido do Hugo, 26/08:
    # clicar em duas etapas diferentes seguidas rodava as duas ao
    # mesmo tempo, arriscando concorrência no SQLite/sessão Stokki.
    execucao_id, na_fila = iniciar_execucao_com_fila(
        agente, modo_teste=False, ids_do_grupo=AGENTES_PLANEJAMENTO_IDS, args_extra=args_extra,
    )
    return jsonify({"ok": True, "execucao_id": execucao_id, "na_fila": na_fila})


@app.route("/api/planejamento/agentes/rodar-tudo", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_planejamento_agentes_rodar_tudo():
    """Botão "Executar tudo" da barra do planejamento: os agentes em
    sequência (Estação de Impressão → Importação sem filtro → Criar
    Rotas Diárias Rascunho → Incrementar Rotas → Processar Documentos
    → Gerar Romaneios), cada um esperando o anterior terminar
    (iniciar_sequencia). Expedição fica fora dessa sequência -- ver
    AGENTES_PLANEJAMENTO_EXECUTAR_TUDO_IDS."""
    if any(ha_execucao_pendente(agente_id) for agente_id in AGENTES_PLANEJAMENTO_IDS):
        return jsonify({"erro": "Já tem uma etapa rodando ou na fila -- espera terminar antes de rodar tudo."}), 409
    passos = [{"agente": buscar_agente(agente_id)} for agente_id in AGENTES_PLANEJAMENTO_EXECUTAR_TUDO_IDS]
    iniciar_sequencia(passos, ids_do_grupo=AGENTES_PLANEJAMENTO_IDS)
    return jsonify({"ok": True})


@app.route("/laboratorio-rotas")
@requer_auth(niveis=("total", "operador", "leitura"))
def laboratorio_rotas():
    """Laboratório de comparação visual de esquemas de roteirização --
    pedido do Hugo, 14/08. 100% leitura (ver laboratorio_rotas.py)."""
    data_alvo = _parse_data_param()
    particao = request.args.get("particao", "Todos")
    usar_teste = request.args.get("teste") == "1"
    try:
        dados = buscar_dados_laboratorio(data_alvo, particao, usar_teste=usar_teste)
        erro = None
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar dados do laboratório de roteirização")
        dados = None
        erro = str(e)

    return render_template(
        "laboratorio_rotas.html", dados=dados, erro=erro,
        data_alvo_input=data_alvo.isoformat(), particao_input=particao, teste_input=usar_teste,
    )


@app.route("/historico-tratativas")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def historico_tratativas():
    """Histórico de tratativas pesquisável por NF, PS, embarcador, cliente,
    motorista ou motivo -- pedido do Hugo, 14/08. 100% leitura (ver
    tratativas.py -- log de eventos alimentado pelo fluxo de insucesso e
    pela Torre de Controle)."""
    try:
        pagina = max(1, int(request.args.get("pagina", "1")))
    except ValueError:
        pagina = 1
    filtros = {
        "busca": request.args.get("busca", ""),
        "motorista": request.args.get("motorista", ""),
        "motivo": request.args.get("motivo", ""),
        "origem": request.args.get("origem", ""),
        "evento": request.args.get("evento", ""),
        "data_de": request.args.get("data_de", ""),
        "data_ate": request.args.get("data_ate", ""),
    }
    try:
        resultado = tratativas.buscar(filtros, pagina=pagina)
        nf_pedido.anotar_nf(resultado["linhas"], "pedido_code", "nf")   # quando o historico nao guardou a NF
        erro = None
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao buscar histórico de tratativas")
        resultado = {"linhas": [], "total": 0, "pagina": 1, "total_paginas": 1}
        erro = str(e)

    return render_template(
        "historico_tratativas.html", resultado=resultado, erro=erro, filtros=filtros,
        motoristas=tratativas.valores_distintos("motorista_nome"),
        motivos=tratativas.valores_distintos("motivo_texto"),
        eventos=tratativas.EVENTOS_POR_PEDIDO,
    )


NIVEIS_DECIDIR_VIGIA = ("total", "operador", "logistica", "atendimento")


@app.route("/vigia")
@requer_auth(niveis=("total", "operador", "leitura", "logistica", "atendimento"))
def vigia_pedidos():
    """Vigia de pedidos abertos (Hugo, 28/09): cada pedido aberto com o
    estado, há quanto tempo e se o prazo venceu. Quem calcula é
    vigia/vigiar.py (timer de 15 min). Aba "acao" (21/11, a padrão): o que
    deixamos de entregar, agrupado pelo que fazer, com dono e "Tratar".
    Aba "abertos": a lista completa de antes. Aba "fechamento" (05/10):
    resultado do batimento (batimento/bater.py, 07h25)."""
    pedida = (request.args.get("aba") or "").lower()
    if pedida == "fechamento":
        aba = "fechamento"
    elif pedida == "abertos" or request.args.get("estado") or request.args.get("vencidos"):
        aba = "abertos"
    else:
        aba = "acao"
    if aba == "fechamento":
        from batimento import consulta as batimento_consulta
        from batimento.regras import ROTULOS_DIVERGENCIA
        filtros = {
            "motivo": request.args.get("motivo", ""),
            "reais": request.args.get("reais", "") == "1",
            "tratadas": request.args.get("tratadas", "") == "1",
            "busca": request.args.get("busca", ""),
        }
        try:
            dados = batimento_consulta.fechamento(filtros["motivo"], filtros["reais"], filtros["tratadas"],
                                                  filtros["busca"])
            erro = None
        except Exception as e:
            logging.getLogger(__name__).exception("Falha ao ler o batimento")
            dados = {"linhas": [], "por_motivo": [], "total_abertas": 0, "ultima": None, "rodadas": [],
                     "atrasada": False}
            erro = str(e)
        return render_template("vigia_pedidos.html", aba=aba, dados=dados, filtros=filtros, erro=erro,
                               motivos=list(ROTULOS_DIVERGENCIA.items()),
                               pode_tratar=g.nivel_acesso in ("total", "operador"))

    from vigia import consulta as vigia_consulta
    if aba == "acao":
        from vigia import banco as vigia_banco
        equipe = request.args.get("equipe")
        if equipe is None:  # sem escolha: abre na equipe de quem entrou (logística / atendimento)
            equipe = vigia_consulta.equipe_do_nivel(g.nivel_acesso)
        if equipe not in vigia_consulta.EQUIPES:
            equipe = ""
        filtros = {"equipe": equipe, "busca": request.args.get("busca", "")}
        try:
            dados = vigia_consulta.lista_acao(equipe, filtros["busca"])
            erro = None
        except Exception as e:
            logging.getLogger(__name__).exception("Falha ao ler a lista de ação do vigia")
            dados = {"grupos": [], "com_decisao": [], "equipes": [], "total_acao": 0, "decisoes_vencidas": 0,
                     "placar": None, "ultima_rodada": None, "ultima_listagem_stokki": None}
            erro = str(e)
        return render_template("vigia_pedidos.html", aba=aba, dados=dados, filtros=filtros, erro=erro,
                               equipes=vigia_consulta.EQUIPES,
                               pode_tratar=g.nivel_acesso in NIVEIS_DECIDIR_VIGIA,
                               opcoes_decisao=list(vigia_banco.OPCOES_DECISAO.items()),
                               data_padrao=vigia_consulta.data_padrao_retorno().isoformat(),
                               hoje=datetime.now().date().isoformat())

    filtros = {
        "estado": request.args.get("estado", ""),
        "vencidos": request.args.get("vencidos", "") == "1",
        "busca": request.args.get("busca", ""),
    }
    try:
        dados = vigia_consulta.listar(filtros["estado"], filtros["vencidos"], filtros["busca"])
        # busca por NF (so digitos): soma os pedidos dessa NF ao que a busca por texto achou
        por_nf = set(nf_tela.codigos_por_nf(filtros["busca"]))
        if por_nf:
            ja = {l["codigo"] for l in dados["linhas"]}
            todas = vigia_consulta.listar(filtros["estado"], filtros["vencidos"], "")["linhas"]
            dados["linhas"] += [l for l in todas if l["codigo"] not in ja and nf_pedido.codigo_base(l["codigo"]) in por_nf]
        nf_pedido.anotar_nf(dados["linhas"], "codigo", "nf")
        erro = None
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao ler o vigia")
        dados = {"linhas": [], "resumo": [], "total": 0, "vencidos": 0,
                 "ultima_rodada": None, "ultima_listagem_stokki": None}
        erro = str(e)
    from vigia.regras import ORDEM, ROTULOS
    return render_template("vigia_pedidos.html", aba=aba, dados=dados, filtros=filtros, erro=erro,
                           estados=[(e, ROTULOS[e]) for e in ORDEM])


def _usuario_da_sessao() -> str:
    return session.get("usuario") or g.nivel_acesso


@app.route("/api/vigia/decisao", methods=["POST"])
@requer_auth(niveis=NIVEIS_DECIDIR_VIGIA)
@exige_mesma_origem
def api_vigia_decisao():
    """"Tratar" da aba Não entregues (Hugo, 21/11): o que a equipe decidiu pro
    pedido e até quando. Some da fila até a data e volta como decisão vencida."""
    import tratativas
    from vigia import banco as vigia_banco, consulta as vigia_consulta
    body = request.get_json(force=True) or {}
    codigo, decisao = str(body.get("codigo") or ""), str(body.get("decisao") or "")
    ate, obs = str(body.get("ate") or ""), str(body.get("obs") or "")
    try:
        vigia_consulta.decidir(codigo, str(body.get("estado") or ""), decisao, ate, obs, _usuario_da_sessao())
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    tratativas.registrar_evento(codigo, "painel", "VIGIA_DECISAO",
                                decisao=vigia_banco.OPCOES_DECISAO.get(decisao, decisao),
                                texto=f"até {ate}" + (f" · {obs.strip()}" if obs.strip() else "")
                                      + f" · por {_usuario_da_sessao()}")
    return jsonify({"ok": True})


@app.route("/api/vigia/decisao/desfazer", methods=["POST"])
@requer_auth(niveis=NIVEIS_DECIDIR_VIGIA)
@exige_mesma_origem
def api_vigia_decisao_desfazer():
    import tratativas
    from vigia import consulta as vigia_consulta
    codigo = str((request.get_json(force=True) or {}).get("codigo") or "")
    if not vigia_consulta.desfazer(codigo):
        return jsonify({"erro": "Esse pedido não tem decisão."}), 400
    tratativas.registrar_evento(codigo, "painel", "VIGIA_DECISAO_DESFEITA",
                                texto=f"desfeita por {_usuario_da_sessao()}")
    return jsonify({"ok": True})


@app.route("/api/batimento/tratar", methods=["POST"])
@requer_auth(niveis=("total", "operador"))
@exige_mesma_origem
def api_batimento_tratar():
    """Marca uma divergência do batimento como tratada (aba Fechamento)."""
    from batimento import consulta as batimento_consulta
    body = request.get_json(force=True) or {}
    try:
        batimento_consulta.tratar(str(body.get("codigo") or ""), session.get("usuario") or g.nivel_acesso,
                                  str(body.get("obs") or ""))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True})


LIMITE_REQUISICAO_BAIXA = 60 * 1024 * 1024  # baixa sem app com canhotos (09/10)


def _rota_sem_app(route_id: int) -> tuple[dict | None, str | None]:
    """Rota da Vuupt + checagem de motorista SEM_APP. (rota, erro)."""
    import rotas_client
    from nucleo.sincronizar_vuupt import _rota_do_corpo
    from regras import preferencias_motoristas
    token = (_carregar_config().get("vuupt_api") or {}).get("token", "")
    # GET /routes/{id} vem embrulhado em {"route": {...}} (visto na prova de 09/10)
    rota = _rota_do_corpo(rotas_client.buscar_rota(token, route_id, include=["services"]))
    if not rota:
        return None, "Rota não encontrada na Vuupt."
    if rota.get("agent_id") not in preferencias_motoristas.agent_ids_sem_app():
        return rota, "Essa rota não é de motorista marcado SEM_APP: a baixa é pelo app do motorista."
    return rota, None


@app.route("/baixa-sem-app")
@requer_auth(niveis=("total", "operador"))
def baixa_sem_app():
    """Baixa de rota de motorista sem app (iPhone, Hugo 08/10): marca o que
    voltou e conclui na Vuupt (nucleo/baixa_sem_app.py)."""
    from mapa_util import extrair_servicos_da_rota
    from insucesso_entrega.motivos_falha import MOTIVOS_FALHA
    route_id = request.args.get("rota", type=int)
    rota, erro = _rota_sem_app(route_id) if route_id else (None, "Rota não informada.")
    servicos = []
    for s in (extrair_servicos_da_rota(rota) if rota else []):
        servicos.append({"id": s.get("id"), "codigo": (s.get("code") or "").lstrip("#"),
                         "titulo": s.get("title") or "", "endereco": s.get("address") or "",
                         "status": s.get("status") or "",
                         "fechado": (s.get("status") or "") in ("done", "canceled", "cancelled")})
    motivos = sorted(((k, v["texto"]) for k, v in MOTIVOS_FALHA.items()), key=lambda kv: kv[1])
    from nucleo.justificativas_sem_canhoto import JUSTIFICATIVAS
    return render_template("baixa_sem_app.html", rota=rota, erro=erro, servicos=servicos, motivos=motivos,
                           justificativas=JUSTIFICATIVAS, limite_bytes=LIMITE_REQUISICAO_BAIXA)


@app.route("/api/baixa-sem-app", methods=["POST"])
@requer_auth(niveis=("total", "operador"))
@exige_mesma_origem
def api_baixa_sem_app():
    import threading
    from mapa_util import extrair_servicos_da_rota
    from nucleo import baixa_sem_app as bsa, banco as nucleo_banco
    from vuupt_client import VuuptClient
    from insucesso_entrega.motivos_falha import MOTIVOS_FALHA
    # Recusa antes de ler: canhotos de 15 MB cada, nunca uma rota inteira de fotos gigantes.
    if (request.content_length or 0) > LIMITE_REQUISICAO_BAIXA:
        return jsonify({"erro": "Envio grande demais (mais de 60 MB no total): tire as fotos em resolução menor ou dê a baixa em duas etapas."}), 413
    # multipart quando vem canhoto (09/10): o JSON de antes vai no campo "dados"
    if (request.content_type or "").startswith("multipart/form-data"):
        try:
            body = json.loads(request.form.get("dados") or "{}")
        except ValueError:
            return jsonify({"erro": "dados inválidos"}), 400
    else:
        body = request.get_json(force=True) or {}
    try:
        route_id = int(body.get("rota"))
    except (TypeError, ValueError):
        return jsonify({"erro": "rota inválida"}), 400
    itens = body.get("itens")
    if not isinstance(itens, list) or not itens:
        return jsonify({"erro": "nenhum pedido"}), 400
    for i in itens:
        if not i.get("entregue") and int(i.get("failed_reason_id") or 0) not in MOTIVOS_FALHA:
            return jsonify({"erro": f"{i.get('codigo')}: escolha o motivo de quem voltou"}), 400
    rota, erro = _rota_sem_app(route_id)
    if erro:
        return jsonify({"erro": erro}), 400
    # O código do pedido vem da ROTA, nunca do navegador: vira nome de
    # arquivo do canhoto e entra na tratativa.
    codigo_por_id = {s.get("id"): (s.get("code") or "").lstrip("#") for s in extrair_servicos_da_rota(rota)}
    if any(int(i.get("service_id") or 0) not in codigo_por_id for i in itens):
        return jsonify({"erro": "pedido que não é dessa rota"}), 400
    for i in itens:
        i["codigo"] = codigo_por_id[int(i["service_id"])]
        i.pop("aviso", None)                     # o aviso e do servidor, nunca do navegador
        if not i.get("entregue"):
            i.pop("justificativa", None), i.pop("texto_outro", None)
    conn = nucleo_banco.conectar()
    try:
        if bsa.lote_em_andamento(conn, route_id):
            return jsonify({"erro": "Já tem uma baixa dessa rota em andamento. Aguarde terminar e recarregue."}), 409
        # Canhoto ANTES do lote: a expedicao roda a cada 30 min e a Stokki
        # nao aceita anexo em pedido ja expedido. Valida e converte tudo (em
        # memoria) antes de gravar qualquer coisa.
        from nucleo import canhotos_manuais, justificativas_sem_canhoto
        from vuupt_checklist import CAMPO_CANHOTO, CAMPO_NOTA_RETORNO, para_jpeg
        canhotos, fotos_por_servico = [], {}
        for i in itens:
            if not i.get("entregue"):
                continue
            sid = int(i.get("service_id") or 0)
            conteudos = {}
            for chave in ("canhoto", "nota"):
                arq = request.files.get(f"{chave}_{sid}")
                conteudo = arq.read(canhotos_manuais.LIMITE_BYTES + 1) if arq else b""
                if len(conteudo) > canhotos_manuais.LIMITE_BYTES:
                    return jsonify({"erro": f"{i.get('codigo')}: arquivo maior que 15 MB."}), 413
                conteudos[chave] = conteudo or None
            fotos, avisos = {}, []
            try:
                if conteudos["canhoto"]:
                    canhotos.append((i, canhotos_manuais.para_pdf(conteudos["canhoto"])))
                    if conteudos["canhoto"][:5] == b"%PDF-":
                        avisos.append("Canhoto em PDF: ficou só como cópia local; no checklist da VUUPT vão apenas fotos.")
                    else:
                        fotos[CAMPO_CANHOTO] = para_jpeg(conteudos["canhoto"])
            except (canhotos_manuais.CanhotoInvalido, ValueError) as e:
                return jsonify({"erro": f"{i.get('codigo')}: Canhoto: {e}"}), 400
            # Hugo, 30/10: a nota de retorno so vai junto da FOTO do canhoto (nunca sozinha nem com PDF)
            if conteudos["nota"] and CAMPO_CANHOTO not in fotos:
                conteudos["nota"] = None
                avisos.append(torre_controle.AVISO_NOTA_SEM_CANHOTO)
            if avisos:
                i["aviso"] = " ".join(avisos)
            try:
                if conteudos["nota"]:
                    fotos[CAMPO_NOTA_RETORNO] = para_jpeg(conteudos["nota"])
            except ValueError as e:
                msg = str(e)
                return jsonify({"erro": f"{i.get('codigo')}: Foto da nota de retorno: {msg[:1].lower()}{msg[1:]}"}), 400
            if conteudos["canhoto"]:
                i.pop("justificativa", None), i.pop("texto_outro", None)   # com canhoto a justificativa e ignorada
            else:
                try:
                    i["justificativa"], i["texto_outro"] = justificativas_sem_canhoto.validar(
                        i.get("justificativa"), i.get("texto_outro"))
                except ValueError as e:
                    return jsonify({"erro": f"{i.get('codigo')}: {e}"}), 400
            if fotos:
                fotos_por_servico[sid] = fotos
        por = session.get("usuario") or g.nivel_acesso
        for i, pdf in canhotos:
            canhotos_manuais.salvar(conn, i.get("codigo") or "", int(i["service_id"]), pdf, por, _carregar_config())
        lote = bsa.criar_lote(conn, route_id, rota.get("agent_id"), por, itens)
        try:
            bsa.gravar_fotos(conn, lote, fotos_por_servico)
        except Exception:  # noqa: BLE001 -- gravar_fotos ja marcou o lote como erro e logou o motivo
            return jsonify({"erro": "Não consegui guardar as fotos do checklist no servidor. Tente de novo."}), 500
    finally:
        conn.close()
    token = (_carregar_config().get("vuupt_api") or {}).get("token", "")
    threading.Thread(target=bsa.executar_lote, args=(lote, VuuptClient(token)), daemon=True).start()
    return jsonify({"lote": lote})


@app.route("/api/baixa-sem-app/<int:lote>")
@requer_auth(niveis=("total", "operador"))
def api_baixa_sem_app_status(lote: int):
    from nucleo import baixa_sem_app as bsa, banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        d = bsa.ler_lote(conn, lote)
    finally:
        conn.close()
    return (jsonify(d), 200) if d else (jsonify({"erro": "lote não encontrado"}), 404)


# Recebimento de retornos (Hugo, 23/10): insucessos e parciais que voltam
# ao galpão, conferidos pelo celular (retornos.py). Confirmar é de quem está
# no galpão ou opera; Atendimento e leitura só acompanham.
NIVEIS_RETORNOS_CONFIRMAR = ("total", "operador", "logistica", "galpao", "expedicao")
NIVEIS_RETORNOS_VER = NIVEIS_RETORNOS_CONFIRMAR + ("atendimento", "leitura")


@app.route("/retornos")
@requer_auth(niveis=NIVEIS_RETORNOS_VER)
def retornos_tela():
    # Tela única (mobile first, serve no desktop também): o "versão completa"
    # do base_mobile aponta pra ela mesma.
    return render_template("retornos.html", pode_confirmar=g.nivel_acesso in NIVEIS_RETORNOS_CONFIRMAR,
                           endpoint_desktop="retornos_tela")


@app.route("/api/retornos")
@requer_auth(niveis=NIVEIS_RETORNOS_VER)
def api_retornos():
    conn = retornos.conectar()
    try:
        motoristas = retornos.listar_pendentes(
            conn, date.today(), agent_ids_excluir=retornos.agent_ids_lalamove(_carregar_config()))
        # A caixa de alguns embarcadores so traz a NF: vai ao lado do PS (21/12).
        nf_pedido.anotar_nf([p for m in motoristas for p in m["pedidos"]], conn=conn)
    finally:
        conn.close()
    return jsonify({"motoristas": motoristas, "motivos": retornos.motivos_validos()})


@app.route("/api/retornos/descarga", methods=["POST"])
@requer_auth(niveis=NIVEIS_RETORNOS_CONFIRMAR)
@exige_mesma_origem
def api_retornos_descarga():
    """Confirma uma descarga: fotos e assinatura vão pra
    dados/retornos/<id>/ antes de gravar; erro desfaz tudo (linha e pasta)."""
    try:
        dados = json.loads(request.form.get("dados") or "{}")
        itens = list(dados.get("itens") or [])
    except (ValueError, TypeError, AttributeError):
        return jsonify({"erro": "Dados da descarga inválidos."}), 400
    conn = retornos.conectar()
    descarga_id = retornos.reservar_descarga(conn)
    try:
        fotos_carga = [retornos.salvar_arquivo(descarga_id, "carga", f.read())
                       for f in request.files.getlist("foto_carga")]
        assinatura = request.files.get("assinatura")
        nome_assinatura = retornos.salvar_arquivo(descarga_id, "assinatura", assinatura.read()) if assinatura else ""
        for item in itens:
            # chave da tela: parada_id, ou "r<retornando_id>" pro Retornando sem parada no núcleo
            pid = item.get("parada_id")
            chave = str(int(pid)) if pid not in (None, "") else f"r{int(item.get('retornando_id'))}"
            item["fotos_avaria"] = [retornos.salvar_arquivo(descarga_id, f"avaria_{chave}", f.read())
                                    for f in request.files.getlist(f"foto_avaria_{chave}")]
        resultado = retornos.registrar_descarga(
            conn, descarga_id=descarga_id, itens=itens, recebedor=dados.get("recebedor") or "",
            usuario=session.get("usuario") or g.nivel_acesso, fotos_carga=fotos_carga, assinatura=nome_assinatura)
    except (retornos.ErroRetorno, ValueError, TypeError) as e:
        retornos.descartar_descarga(conn, descarga_id)
        conn.close()
        msg = str(e) if isinstance(e, retornos.ErroRetorno) else "Dados da descarga inválidos."
        return jsonify({"erro": msg}), 400
    conn.close()

    # Cópia no GCS fora do request: no 4G do galpão, sete uploads em série
    # (ou o GCS fora do ar) deixavam o celular em "Enviando…" e geravam toque
    # repetido. O disco da VPS já tem tudo; o GCS é só cópia.
    threading.Thread(target=retornos.enviar_gcs, args=(_carregar_config(), descarga_id), daemon=True).start()
    texto = retornos.texto_alerta_descarga(resultado, " ".join((dados.get("recebedor") or "").split()))
    if texto:
        try:
            import grupos_equipe
            cg = grupos_equipe.conectar()
            try:
                retornos.postar_alerta(cg, texto)
            finally:
                cg.close()
        except Exception:
            logging.getLogger(__name__).exception("Retornos: descarga %s gravada, mas o alerta falhou", descarga_id)
    return jsonify({"ok": True, "descarga_id": descarga_id, "divergencias": len(resultado["divergentes"])})


@app.route("/api/retornos/descargas")
@requer_auth(niveis=NIVEIS_RETORNOS_VER)
def api_retornos_descargas():
    conn = retornos.conectar()
    try:
        return jsonify({"descargas": retornos.listar_descargas(conn)})
    finally:
        conn.close()


@app.route("/retornos/descarga/<int:descarga_id>")
@requer_auth(niveis=NIVEIS_RETORNOS_VER)
def retornos_descarga(descarga_id: int):
    conn = retornos.conectar()
    try:
        d = retornos.detalhar_descarga(conn, descarga_id)
        if d:
            nf_pedido.anotar_nf(d["itens"], conn=conn)
    finally:
        conn.close()
    return jsonify(d) if d else (jsonify({"erro": "descarga não encontrada"}), 404)


@app.route("/retornos/arquivo/<int:descarga_id>/<nome>")
@requer_auth(niveis=NIVEIS_RETORNOS_VER)
def retornos_arquivo(descarga_id: int, nome: str):
    caminho = retornos.caminho_arquivo(descarga_id, nome)
    if not caminho:
        abort(404)
    return send_file(caminho, max_age=3600)


# ── Aula da equipe: vídeos curtos das telas (Hugo, 13/11) ──────────────────────
# Gerados por aula_equipe/gravar.py e copiados pra dados/aula_equipe/ no deploy.
# Só com login (Hugo, 13/11), qualquer nível: o link vai no WhatsApp da equipe.
PASTA_AULA_EQUIPE = _RAIZ / "dados" / "aula_equipe"


@app.route("/aula")
def aula_equipe():
    # Quem abre o link sem estar logado entra e volta direto pros vídeos.
    if session.get("nivel_acesso") is None:
        return redirect(url_for("login", proximo="aula"))
    return _aula_equipe_tela()


@requer_auth(niveis=acesso_telas.NIVEIS)
def _aula_equipe_tela():
    return render_template("aula_equipe.html", videos=aula_videos.carregar_manifesto(PASTA_AULA_EQUIPE),
                           voltar=_pagina_inicial(session.get("nivel_acesso"), g.telas_liberadas))


@app.route("/aula/arquivo/<nome>")
@requer_auth(niveis=acesso_telas.NIVEIS)
def aula_equipe_arquivo(nome: str):
    # Só o que está no manifesto; conditional=True responde Range com 206 (o Safari do iPhone exige).
    if not aula_videos.arquivo_permitido(nome, aula_videos.carregar_manifesto(PASTA_AULA_EQUIPE)):
        abort(404)
    resp = send_from_directory(PASTA_AULA_EQUIPE, nome, conditional=True, max_age=3600)
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@app.route("/canhotos-pendentes")
@requer_auth(niveis=("total", "operador", "logistica"))
def canhotos_pendentes():
    """Pedidos entregues sem nenhum comprovante (Hugo, 09/10): sobe o
    canhoto e fica guardado conosco (servidor + bucket) e no batimento.
    Não vai pra Stokki: pedido já expedido não aceita anexo."""
    from datetime import date, timedelta
    from nucleo import banco as nucleo_banco, canhotos_manuais
    filtros = {
        "desde": request.args.get("desde") or (date.today() - timedelta(days=60)).isoformat(),
        "embarcador": request.args.get("embarcador", ""),
        "motorista": request.args.get("motorista", ""),
        "busca": request.args.get("busca", ""),
    }
    pagina = request.args.get("pagina", 1, type=int)
    com_reprovados = chaves_sistema.ligado(_carregar_config(), "notificacao_entregas.validacao_canhoto.ativo")
    conn = nucleo_banco.conectar()
    try:
        dados = canhotos_manuais.pendentes(conn, filtros["desde"], filtros["embarcador"], filtros["motorista"],
                                           filtros["busca"], pagina=pagina, com_reprovados=com_reprovados)
    finally:
        conn.close()
    return render_template("canhotos_pendentes.html", dados=dados, filtros=filtros)


@app.route("/fluxo")
@requer_auth(niveis=("total", "operador", "leitura", "atendimento", "logistica", "galpao", "expedicao"))
def fluxo_tela():
    """Dashboard do fluxo (Hugo, 14/12): pedidos por etapa agora + entregues em até 3 dias.
    Só lê o dados.db; regras em dashboard_fluxo.py."""
    import dashboard_fluxo
    from nucleo import banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        dados = dashboard_fluxo.calcular(conn, request.args.get("dias"))
    finally:
        conn.close()
    return render_template("dashboard_fluxo.html", d=dados, periodos=dashboard_fluxo.PERIODOS)


@app.route("/assistente/casos")
@requer_auth(niveis=("total", "logistica", "atendimento"))
def assistente_casos():
    """Casos do assistente do WhatsApp (27/12), so leitura: e por aqui que se avalia o que ele faria em sombra."""
    from nucleo import banco as nucleo_banco
    ver = request.args.get("ver") if request.args.get("ver") in ("hoje", "todos") else "abertos"
    conn = nucleo_banco.conectar()
    try:
        linhas = assistente_casos_tela.listar(conn, situacao="abertos" if ver == "abertos" else "",
                                              dia=date.today().isoformat() if ver == "hoje" else "", limite=200)
    finally:
        conn.close()
    return render_template("assistente_casos.html", casos=linhas, ver=ver, limite=200)


@app.route("/assistente/casos/<int:caso_id>")
@requer_auth(niveis=("total", "logistica", "atendimento"))
def assistente_caso(caso_id):
    from nucleo import banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        dados = assistente_casos_tela.detalhe(conn, caso_id)
    finally:
        conn.close()
    if dados is None:
        abort(404, "Caso não encontrado.")
    return render_template("assistente_caso.html", rota_menu="assistente_casos", **dados)


@app.route("/ciencias-dedicado")
@requer_auth(niveis=("total", "operador", "logistica"))
def ciencias_dedicado():
    """Ciencia do dedicado fora do dia fixo (spec 17/11, secao 6): quem esta
    aguardando, quem respondeu, avisos por canal e link da pagina do embarcador."""
    import ciencia_dedicado as cd
    import ciencias_dedicado as tela
    from portal_cliente import chamados, link_ciencia
    filtros = {"situacao": request.args.get("situacao", ""), "embarcador": request.args.get("embarcador", "")}
    config = _carregar_config()
    segredo = (config.get("portal_cliente") or {}).get("secret_key")
    base = chamados.url_base(config)
    conn = cd.conectar(cd.DB_PATH)
    try:
        linhas = tela.montar(conn, tela.nomes_embarcadores(cd.DB_PATH), filtros["situacao"], filtros["embarcador"])
    finally:
        conn.close()
    # link so daquele pedido e marcado com quem copiou: a resposta por ele nao se passa por do cliente
    origem = f"painel:{session.get('usuario') or 'equipe'}"
    nf_pedido.anotar_nf(linhas, "codigo", "nf")
    for l in linhas:
        l["link"] = (link_ciencia.url(l["sender_id"], segredo, base, [l["id"]], origem)
                     if segredo and l["sender_id"] else "")
    return render_template("ciencias_dedicado.html", linhas=linhas, filtros=filtros, rotulos=tela.ROTULOS)


@app.route("/api/ciencias-dedicado/<int:ciencia_id>")
@requer_auth(niveis=("total", "operador", "logistica"))
def api_ciencia_dedicado(ciencia_id):
    import ciencia_dedicado as cd
    import ciencias_dedicado as tela
    conn = cd.conectar(cd.DB_PATH)
    try:
        linha = cd.buscar(conn, ciencia_id)
        if not linha:
            return jsonify({"erro": "Ciência não encontrada."}), 404
        envios = [{k: e[k] for k in ("canal", "enviado_em", "destino", "resultado", "motivo", "rodada")}
                  for e in cd.envios(conn, ciencia_id)]
    finally:
        conn.close()
    # Prova da resposta (quem, quando, IP) so existe pra CIENTE/REAGENDADO; ENCERRADO e o sistema fechando.
    resposta = encerramento = None
    if linha["situacao"] in (cd.CIENTE, cd.REAGENDADO):
        resposta = {"por": linha["respondido_por"], "em": linha["respondido_em"],
                    "ip": linha["respondido_ip"], "data_nova": linha["data_nova"],
                    "origem": tela.rotulo_origem(linha["respondido_origem"]),
                    "navegador": linha["respondido_navegador"] or ""}
    elif linha["situacao"] == cd.ENCERRADO:
        encerramento = {"motivo": linha["motivo_encerramento"], "em": linha["respondido_em"]}
    return jsonify({"ciencia": {"codigo": linha["codigo"], "nf": nf_pedido.anotar_nf([{"codigo": linha["codigo"]}])[0]["nf"],
                                "situacao": linha["situacao"]},
                    "resposta": resposta, "encerramento": encerramento, "envios": envios})


@app.route("/api/canhotos-pendentes", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_canhotos_pendentes():
    from nucleo import banco as nucleo_banco, canhotos_manuais
    if (request.content_length or 0) > LIMITE_REQUISICAO_BAIXA:
        return jsonify({"erro": "Arquivo grande demais."}), 413
    arq = request.files.get("arquivo")
    if not arq:
        return jsonify({"erro": "Escolha o arquivo do canhoto."}), 400
    try:
        codigo = canhotos_manuais.codigos_validos(request.form.get("codigo") or "")[0]
        pdf = canhotos_manuais.para_pdf(arq.read())
    except canhotos_manuais.CanhotoInvalido as e:
        return jsonify({"erro": str(e)}), 400
    com_reprovados = chaves_sistema.ligado(_carregar_config(), "notificacao_entregas.validacao_canhoto.ativo")
    conn = nucleo_banco.conectar()
    try:
        # só pedido que está mesmo pendente (entregue, sem nenhum comprovante)
        achados = canhotos_manuais.pendentes(conn, "2000-01-01", busca=codigo, por_pagina=20,
                                             com_reprovados=com_reprovados)["linhas"]
        linha = next((l for l in achados if l["codigo"] == codigo), None)
        if not linha:
            return jsonify({"erro": f"{codigo} não está entre os entregues sem comprovante."}), 400
        canhotos_manuais.salvar(conn, codigo, linha["service_id"], pdf,
                                session.get("usuario") or g.nivel_acesso, _carregar_config())
    finally:
        conn.close()
    return jsonify({"ok": True, "codigo": codigo})


@app.route("/clientes-agenda")
@requer_auth(niveis=("total", "logistica", "atendimento"))
def clientes_agenda():
    """Fila de destinatários com data de agendamento informada esperando
    o Hugo autorizar a marcação AGENDA na BD_CLIENTES (30/09). Quem
    alimenta é marcar_clientes_agenda.py (sequências 18h/22h); o link
    chega pelo WhatsApp. Só nível total: a decisão grava na planilha
    (sem cópia por clique: o backup é o diário das 03h pro GCS)."""
    import marcar_clientes_agenda
    try:
        linhas = marcar_clientes_agenda.listar()
        erro = None
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao listar clientes com agendamento")
        linhas, erro = [], str(e)
    nf_pedido.anotar_nf([p for l in linhas for p in (l.get("pedidos") or []) if isinstance(p, dict)])
    pendentes = [l for l in linhas if l["situacao"] == marcar_clientes_agenda.PENDENTE]
    decididos = [l for l in linhas if l["situacao"] != marcar_clientes_agenda.PENDENTE][:50]
    # Atendimento (21/10, Hugo) so ve a fila: decidir continua total/logistica.
    return render_template("clientes_agenda.html", pendentes=pendentes, decididos=decididos, erro=erro,
                           pode_decidir=g.nivel_acesso in ("total", "logistica"))


@app.route("/adesao-portal")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def adesao_portal():
    """Quem já entrou no portal do cliente e quem importa pedidos por lá
    (21/10). Lê o banco a cada abertura; a página se recarrega a cada 2h."""
    import adesao_portal as _adesao
    linhas = _adesao.listar()
    return render_template("adesao_portal.html", linhas=linhas, resumo=_adesao.resumo(linhas),
                           dias_ativo=_adesao.DIAS_ATIVO, gerado_em=datetime.now().strftime("%d/%m %H:%M"))


@app.route("/adesao-motoristas")
@requer_auth(niveis=("total", "operador", "logistica", "leitura"))
def adesao_motoristas():
    """Antiga tela de adesao: virou a aba "Adesao ao app" de /motoristas."""
    return redirect(url_for("motoristas", aba="adesao"))


_NIVEIS_EDITA_TRANSPORTADORAS = ("total", "operador", "logistica")


@app.route("/transportadoras")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def transportadoras():
    """Cadastro de transportadoras (23/10): aba Pendentes (desconhecidas que
    seguraram pedidos, a equipe responde pelo cliente) e aba Todas. Quem
    grava e valida e transportadoras_cadastro; aqui so se mostra."""
    import transportadoras_tela as tt
    aba = "todas" if request.args.get("aba") == "todas" else "pendentes"
    conn = tt.conectar()
    try:
        linhas = tt.montar_lista(conn, aba, request.args.get("busca", ""), request.args.get("tipo", ""),
                                 request.args.get("situacao", ""))
    finally:
        conn.close()
    n_pendentes = tt.contar_pendentes()
    return render_template("transportadoras.html", linhas=linhas, aba=aba, n_pendentes=n_pendentes,
                           busca=request.args.get("busca", ""), tipo=request.args.get("tipo", ""),
                           situacao=request.args.get("situacao", ""), respostas=tt.RESPOSTAS,
                           pode_editar=g.nivel_acesso in _NIVEIS_EDITA_TRANSPORTADORAS)


def _corpo_dict() -> dict:
    corpo = request.get_json(force=True, silent=True)
    if not isinstance(corpo, dict):
        abort(Response(json.dumps({"erro": "Corpo da requisição inválido."}), 400, mimetype="application/json"))
    return corpo


def _autor_transportadoras() -> str:
    return session.get("usuario") or g.nivel_acesso


def _liberar_bloqueados_transportadora(transp: dict) -> dict:
    """Hugo 29/10: classificar como retirada/redespacho solta as NFs do portal
    presas no bloqueio de area por essa transportadora (bloqueio_area)."""
    from portal_cliente import bloqueio_area
    bloqueio_area.liberar_por_transportadora(transp, _autor_transportadoras())
    return transp


@app.route("/api/transportadoras/<int:tid>")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_transportadora_ficha(tid):
    import transportadoras_tela as tt
    conn = tt.conectar()
    try:
        f = tt.ficha(conn, tid)
    finally:
        conn.close()
    if f is None:
        return jsonify({"erro": "Transportadora não encontrada."}), 404
    return jsonify(f)


@app.route("/api/transportadoras/cep/<cep>")
@requer_auth(niveis=_NIVEIS_EDITA_TRANSPORTADORAS)
def api_transportadoras_cep(cep):
    from portal_cliente import cotacao
    achado = cotacao.consultar_cep(cep)
    if not achado:
        return jsonify({"erro": "CEP não encontrado."}), 404
    return jsonify(achado)


@app.route("/api/transportadoras", methods=["POST"])
@requer_auth(niveis=_NIVEIS_EDITA_TRANSPORTADORAS)
@exige_mesma_origem
def api_transportadora_criar():
    import transportadoras_cadastro as tc
    import transportadoras_tela as tt
    conn = tt.conectar()
    try:
        return jsonify(_liberar_bloqueados_transportadora(tc.criar(conn, tt.so_campos(_corpo_dict()), "TELA",
                                                                   _autor_transportadoras())))
    except tc.ErroCadastro as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/transportadoras/<int:tid>", methods=["POST"])
@requer_auth(niveis=_NIVEIS_EDITA_TRANSPORTADORAS)
@exige_mesma_origem
def api_transportadora_atualizar(tid):
    """Edicao pela ficha. Tirar de PENDENTE (ATIVA/INATIVA) por aqui tambem
    fecha a consulta e libera os parados (canal 'tela')."""
    import consulta_transportadora as ct
    import transportadoras_cadastro as tc
    import transportadoras_tela as tt
    conn = tt.conectar()
    try:
        return jsonify(_liberar_bloqueados_transportadora(ct.atualizar_cadastro(conn, tid, tt.so_campos(_corpo_dict()),
                                                                                _autor_transportadoras(), "tela")))
    except tc.ErroCadastro as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/transportadoras/<int:tid>/responder", methods=["POST"])
@requer_auth(niveis=_NIVEIS_EDITA_TRANSPORTADORAS)
@exige_mesma_origem
def api_transportadora_responder(tid):
    """A equipe responde pelo embarcador (canal 'tela'): vira ATIVA e libera
    os pedidos parados dela."""
    import consulta_transportadora as ct
    import transportadoras_cadastro as tc
    import transportadoras_tela as tt
    body = _corpo_dict()
    endereco = body.get("endereco")
    conn = tt.conectar()
    try:
        return jsonify(_liberar_bloqueados_transportadora(
            ct.responder(conn, tid, str(body.get("tipo") or ""), endereco if isinstance(endereco, dict) else {},
                         str(body.get("email") or "").strip(), _autor_transportadoras(), "tela")))
    except tc.ErroCadastro as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/clientes-agenda/decidir", methods=["POST"])
@requer_auth(niveis=("total", "logistica"))
@exige_mesma_origem
def api_clientes_agenda_decidir():
    import marcar_clientes_agenda
    body = request.get_json(force=True) or {}
    acao = body.get("acao")
    if acao not in ("autorizar", "nao_marcar"):
        return jsonify({"erro": "ação inválida"}), 400
    caminho = _carregar_config().get("clientes_agendamento", {}).get("planilha", "")
    try:
        resultado = marcar_clientes_agenda.decidir(body.get("documento", ""), acao == "autorizar", caminho)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao decidir cliente com agendamento")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, "situacao": resultado["situacao"]})


@app.route("/galpao-3d")
@requer_auth
def galpao_3d():
    """Galpao 3D (so nivel total, fora do catalogo de acesso_telas): casca
    da pagina; o JS estatico desenha o galpao com o JSON da API abaixo."""
    return render_template("galpao_3d.html")


@app.route("/api/galpao-3d/estado")
@requer_auth
def api_galpao_3d_estado():
    conn = galpao3d_banco.conectar()
    try:
        return jsonify(galpao3d_estado.montar_estado(conn, _carregar_config()))
    finally:
        conn.close()


@app.route("/acessos")
@requer_auth
def acessos():
    """Acesso personalizado por usuario (21/10, acesso_telas.py): o total
    escolhe as telas de cada login nominal. So nivel total de verdade --
    a tela nao esta no catalogo, entao nenhum personalizado chega aqui."""
    conn = acesso_telas.conectar()
    try:
        usuarios = acesso_telas.listar(conn)
        rodada = acesso_telas.rodada_sessoes(conn)
    finally:
        conn.close()
    grupos = {}
    for chave, rotulo, grupo, _ in acesso_telas.TELAS + acesso_telas.PERMISSOES:
        grupos.setdefault(grupo or "Início", []).append({"chave": chave, "rotulo": rotulo})
    return render_template("acessos.html", usuarios=usuarios, grupos=list(grupos.items()),
                           niveis=acesso_telas.NIVEIS, equipes=acesso_telas.EQUIPES,
                           senha_minima=acesso_telas.SENHA_MINIMA,
                           eu=session.get("usuario", ""), rodada=rodada)


@app.route("/api/acessos", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_acessos():
    """Salva um login nominal: telas e, quando vierem, nome e nivel (23/10)."""
    body = request.get_json(force=True, silent=True) or {}
    telas = body.get("telas")
    if telas is not None and not isinstance(telas, list):
        return jsonify({"erro": "telas inválidas"}), 400
    if "nivel" in body and body.get("nivel") not in acesso_telas.NIVEIS:
        return jsonify({"erro": "nível inválido"}), 400
    usuario = str(body.get("usuario") or "")
    por = session.get("usuario", "")
    conn = acesso_telas.conectar()
    try:
        acesso_telas.salvar(conn, usuario, telas, por)
        if "nivel" in body:
            acesso_telas.editar(conn, usuario, str(body.get("nome") or ""), body["nivel"], por,
                                str(body.get("equipe") or ""))
        if "portal_equipe" in body:
            acesso_telas.mudar_portal(conn, usuario, bool(body["portal_equipe"]), por)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/acessos/novo", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_acessos_novo():
    """Cadastra login nominal com senha provisoria (troca no 1o acesso)."""
    body = request.get_json(force=True, silent=True) or {}
    cfg_painel = _carregar_config().get("painel_agentes", {})
    conn = acesso_telas.conectar()
    try:
        usuario = acesso_telas.criar(conn, str(body.get("usuario") or ""), str(body.get("nome") or ""),
                                     str(body.get("nivel") or ""), str(body.get("senha") or ""),
                                     session.get("usuario", ""), _logins_fixos(cfg_painel),
                                     str(body.get("equipe") or ""))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True, "usuario": usuario})


@app.route("/api/acessos/derrubar-sessoes", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_acessos_derrubar_sessoes():
    """Derruba todas as sessoes abertas do painel, inclusive a de quem clicou."""
    conn = acesso_telas.conectar()
    try:
        acesso_telas.derrubar_sessoes(conn, session.get("usuario", ""))
    finally:
        conn.close()
    session.clear()
    return jsonify({"ok": True, "login": url_for("login")})


@app.route("/api/acessos/ativo", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_acessos_ativo():
    """Desativa (nao entra, sessao aberta cai) ou reativa um login nominal."""
    body = request.get_json(force=True, silent=True) or {}
    conn = acesso_telas.conectar()
    try:
        acesso_telas.mudar_ativo(conn, str(body.get("usuario") or ""), bool(body.get("ativo")),
                                 session.get("usuario", ""))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/acessos/senha", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_acessos_senha():
    """Redefine a senha de outro login nominal (provisoria, troca no proximo acesso)."""
    body = request.get_json(force=True, silent=True) or {}
    conn = acesso_telas.conectar()
    try:
        acesso_telas.redefinir_senha(conn, str(body.get("usuario") or ""), str(body.get("senha") or ""),
                                     session.get("usuario", ""))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True})


# --- Embarcadores (16/11): contas do portal do cliente pela tela, no lugar do
# gerenciar_clientes.py na VPS. So nivel total (sem niveis=) e fora do catalogo
# de acesso_telas. Mexe so em clientes_portal: `interno` nao e tocada. Criar e
# resetar mostram o PIN provisorio na tela E mandam o link de definir PIN pros
# e-mails do cadastro (envio real ao cliente).

@app.route("/embarcadores")
@requer_auth
def embarcadores_portal():
    from portal_cliente import auth_cliente as contas
    from nucleo import grupos_embarcadores
    conn = contas.conectar()
    try:
        linhas = contas.listar_embarcadores(conn)
        for e in linhas:   # vinculo ja gravado: aparece mesmo com o gateway do WhatsApp fora
            e["grupo"] = grupos_embarcadores.grupo_do_embarcador(conn, e["sender_id"])
    finally:
        conn.close()
    for e in linhas:
        e["cnpj_formatado"] = contas.formatar_cnpj(e["cnpj"])
        e["estado"] = "sem_conta" if e["ativo"] is None else ("ativa" if e["ativo"] else "inativa")
    return render_template("embarcadores_portal.html", linhas=linhas,
                           com_conta=sum(1 for e in linhas if e["ativo"] is not None))


@app.route("/api/embarcadores/conta", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_embarcadores_conta():
    """acao = criar | resetar | ativar | desativar | excluir, sobre a conta do
    portal de um CNPJ. criar e resetar devolvem o PIN provisorio (6 digitos,
    sorteado aqui, troca obrigatoria no proximo acesso) e `email_para` (pra
    quem o link de definir PIN foi; vazio = sem e-mail no cadastro ou falhou)."""
    import secrets
    from portal_cliente import auth_cliente as contas
    body = request.get_json(force=True, silent=True) or {}
    acao = str(body.get("acao") or "")
    if acao not in ("criar", "resetar", "ativar", "desativar", "excluir"):
        return jsonify({"erro": "ação inválida"}), 400
    conn = contas.conectar()
    try:
        emb = contas.buscar_embarcador(conn, body.get("cnpj"))
        if not emb:
            return jsonify({"erro": "CNPJ não está cadastrado como embarcador."}), 400
        conta = contas.buscar_conta(conn, emb["cnpj"])
        tem_conta = conta is not None
        if acao == "criar" and tem_conta:
            return jsonify({"erro": "Esse embarcador já tem conta no portal."}), 400
        if acao != "criar" and not tem_conta:
            return jsonify({"erro": "Esse embarcador ainda não tem conta no portal."}), 400
        resposta = {"ok": True, "nome": emb["nome"]}
        if acao in ("criar", "resetar"):
            pin = f"{secrets.randbelow(10 ** 6):06d}"
            contas.definir_pin(conn, emb["cnpj"], pin, trocar_pin=True)
            resposta["pin"] = pin
            # E-mail com o link de definir PIN pros e-mails do cadastro (16/11, Hugo:
            # "enviamos por e-mail e mostramos na tela tambem"). Falha no envio nao
            # desfaz o PIN: a tela mostra e a equipe repassa.
            # Conta inativa nao recebe e-mail: o link diria "acesso liberado" e o
            # login continuaria barrado.
            resposta["email_para"] = []
            if emb["emails"] and (conta is None or conta["ativo"]):
                try:
                    from portal_cliente.gerenciar_clientes import enviar_convite
                    ok, destinos = enviar_convite(conn, _carregar_config(), emb)
                    resposta["email_para"] = destinos if ok else []
                except (Exception, SystemExit):
                    logging.getLogger(__name__).exception("embarcadores.conta: falha no e-mail do PIN (%s)", emb["cnpj"])
        elif acao == "excluir":
            contas.excluir_conta(conn, emb["cnpj"])
        else:
            contas.definir_ativo(conn, emb["cnpj"], acao == "ativar")
    finally:
        conn.close()
    logging.getLogger(__name__).info("embarcadores.conta acao=%s cnpj=%s por=%s",
                                     acao, emb["cnpj"], session.get("usuario", ""))
    return jsonify(resposta)


# Grupo de WhatsApp de cada embarcador (18/12, espera do motorista no cliente): o aviso
# de espera sai nesse grupo. A lista vem dos grupos que o robo enxerga; so grava com
# a escolha da equipe.

@app.route("/api/embarcadores/grupos")
@requer_auth(niveis=("total",))
def api_embarcadores_grupos():
    """Grupos do gateway, embarcadores com o grupo confirmado e a sugestao de cada um."""
    from portal_cliente import auth_cliente as contas
    from nucleo import grupos_embarcadores
    conn = contas.conectar()
    try:
        return jsonify(grupos_embarcadores.listar(conn, _carregar_config().get("whatsapp_notificacoes") or {}))
    finally:
        conn.close()


@app.route("/api/embarcadores/grupos/confirmar", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_embarcadores_grupos_confirmar():
    """{"sender_id": int, "grupo_id": str, "grupo_nome": str}; grupo_id vazio desfaz o vínculo."""
    from portal_cliente import auth_cliente as contas
    from nucleo import grupos_embarcadores
    body = request.get_json(force=True, silent=True)
    usuario = session.get("usuario") or g.nivel_acesso
    if not (isinstance(body, dict) and isinstance(body.get("sender_id"), int) and not isinstance(body["sender_id"], bool)
            and isinstance(body.get("grupo_id"), str) and isinstance(body.get("grupo_nome", ""), str)):
        motivo = "Corpo inválido: esperado {\"sender_id\": número, \"grupo_id\": texto, \"grupo_nome\": texto}."
        logging.getLogger(__name__).warning("embarcadores.grupo recusado sender_id=%s por=%s: %s",
                                            body.get("sender_id") if isinstance(body, dict) else None, usuario, motivo)
        return jsonify({"erro": motivo}), 400
    conn = contas.conectar()
    try:
        if not conn.execute("SELECT 1 FROM interno WHERE sender_id = ?", (body["sender_id"],)).fetchone():
            motivo = f"Embarcador {body['sender_id']} não encontrado no cadastro."
            logging.getLogger(__name__).warning("embarcadores.grupo recusado sender_id=%s por=%s: %s",
                                                body["sender_id"], usuario, motivo)
            return jsonify({"erro": motivo}), 400
        grupos_embarcadores.confirmar(conn, body["sender_id"], body["grupo_id"], body.get("grupo_nome", ""),
                                      usuario)
    finally:
        conn.close()
    return jsonify({"ok": True})


# --- Notificacoes (24/10): geral, tipo, excecao, piloto e e-mails do embarcador.
# So nivel total (sem niveis=) e fora do catalogo de acesso_telas. Quem decide e
# grava e controle_notificacoes; a tela e o que o Hugo usa no lugar do config.

def _autor_notificacoes() -> str:
    return session.get("usuario") or g.nivel_acesso


@app.route("/notificacoes")
@requer_auth
def notificacoes():
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    conn = cn.conectar()
    try:
        return render_template("notificacoes.html", geral=cn.estado_geral(conn), lista=nt.montar_lista(conn),
                               piloto=cn.piloto(conn), historico=nt.historico_legivel(conn),
                               embarcadores=nt.lista_embarcadores(conn),
                               disparaveis={t: list(i["alvos"]) for t, i in nt.DISPARAVEIS.items()},
                               sem_disparo=nt.SEM_DISPARO,
                               so_pelo_timer=nt.SO_PELO_TIMER,
                               nota_teste=nt.NOTA_TESTE,
                               tipos={t: {"rotulo": i["rotulo"], "destino": i["destino"], "canais": list(i["canais"]),
                                          "quando": i["quando"]} for t, i in cn.TIPOS.items()})
    finally:
        conn.close()


@app.route("/api/notificacoes/tipo/<tipo>")
@requer_auth
def api_notificacoes_tipo(tipo):
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    if tipo not in cn.TIPOS:
        return jsonify({"erro": "Tipo de notificação desconhecido."}), 404
    conn = cn.conectar()
    try:
        return jsonify(nt.detalhe_tipo(conn, tipo))
    finally:
        conn.close()


@app.route("/api/notificacoes/historico")
@requer_auth
def api_notificacoes_historico():
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    conn = cn.conectar()
    try:
        return jsonify(nt.historico_legivel(conn))
    finally:
        conn.close()


@app.route("/api/notificacoes/geral", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_notificacoes_geral():
    """Desligar vale na hora; ligar o geral pede confirmacao (409 sem `confirmado`)."""
    import controle_notificacoes as cn
    corpo = _corpo_dict()
    ligado = corpo.get("ligado") is True
    conn = cn.conectar()
    try:
        if ligado and corpo.get("confirmado") is not True and cn.estado_geral(conn) != "LIGADO":
            ligados = sum(1 for t in cn.TIPOS if cn.estado_tipo(conn, t) == "LIGADO")
            return jsonify({"erro": "Confirme para ligar o geral.", "confirmar": True, "geral": True,
                            "tipos_ligados": ligados}), 409
        cn.definir_geral(conn, ligado, _autor_notificacoes())
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/notificacoes/estado", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_notificacoes_estado():
    """Troca o estado de um tipo. LIGADO (cliente recebe de verdade) responde
    409 com a contagem de destinatarios ate vir `confirmado: true`."""
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    corpo = _corpo_dict()
    tipo, estado = str(corpo.get("tipo") or ""), str(corpo.get("estado") or "")
    if tipo not in cn.TIPOS or estado not in cn.ESTADOS:
        return jsonify({"erro": "Tipo ou estado inválido."}), 400
    conn = cn.conectar()
    try:
        if estado == "LIGADO" and corpo.get("confirmado") is not True and cn.estado_tipo(conn, tipo) != "LIGADO":
            return jsonify({"erro": "Confirme para ligar.", "confirmar": True, "tipo": tipo,
                            "destinatarios": nt.contar_destinatarios(conn, tipo)}), 409
        cn.definir_estado(conn, tipo, estado, _autor_notificacoes())
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/notificacoes/excecao", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_notificacoes_excecao():
    import controle_notificacoes as cn
    corpo = _corpo_dict()
    conn = cn.conectar()
    try:
        cn.definir_excecao(conn, str(corpo.get("tipo") or ""), str(corpo.get("destino") or ""),
                           corpo.get("regra"), _autor_notificacoes())
    except (ValueError, KeyError) as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/notificacoes/piloto", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_notificacoes_piloto():
    import controle_notificacoes as cn
    corpo = _corpo_dict()
    conn = cn.conectar()
    try:
        cn.definir_piloto(conn, str(corpo.get("email") or ""), str(corpo.get("whatsapp") or ""),
                          _autor_notificacoes())
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/notificacoes/desfazer", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_notificacoes_desfazer():
    """Volta ao valor anterior. Se isso religa um tipo (ou o geral), pede a mesma
    confirmacao de ligar (409 com a contagem ate vir `confirmado: true`)."""
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    corpo = _corpo_dict()
    conn = cn.conectar()
    try:
        hid = int(corpo.get("id"))
        pendente = nt.confirmacao_do_desfazer(conn, hid)   # tambem recusa item sem desfazer
        if pendente and corpo.get("confirmado") is not True:
            return jsonify(dict(pendente, erro="Confirme para ligar.", confirmar=True)), 409
        cn.desfazer(conn, hid, _autor_notificacoes())
    except (ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/notificacoes/embarcador/<cnpj>")
@requer_auth
def api_notificacoes_embarcador(cnpj):
    """E-mails e WhatsApp do embarcador: a mesma lista que ele edita no portal
    (preferencias_notificacao)."""
    import notificacoes_tela as nt
    import preferencias_notificacao as pn
    conn = nt.conectar_preferencias()
    try:
        dados = pn.ler(conn, cnpj)
        # etiquetas por aviso: quais tipos tem etiqueta e o rotulo de cada um (o mesmo do portal)
        dados["etiquetas"] = list(pn.TIPOS_EMAIL)
        dados["rotulos"] = {t: i["rotulo"] for t, i in pn.TIPOS.items()}
        return jsonify(dados)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/notificacoes/embarcador/<cnpj>", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_notificacoes_embarcador_salvar(cnpj):
    """Grava e-mails e/ou WhatsApp (chave ausente = nao mexe) como `painel:<usuario>`
    e registra no historico do controle (so registro, sem desfazer)."""
    import notificacoes_tela as nt
    corpo = _corpo_dict()
    try:
        return jsonify(nt.salvar_contato(cnpj, corpo, "painel:" + _autor_notificacoes()))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400


@app.route("/api/notificacoes/embarcador/<cnpj>/situacao")
@requer_auth
def api_notificacoes_embarcador_situacao(cnpj):
    """Detalhe do embarcador: estado de cada tipo, a excecao dele e a preferencia no portal (so leitura)."""
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    conn = cn.conectar()
    try:
        return jsonify(nt.situacao_embarcador(conn, cnpj))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 404
    finally:
        conn.close()


@app.route("/api/notificacoes/disparo/<tipo>")
@requer_auth
def api_notificacoes_disparo_dados(tipo):
    """Dados da janela Disparar agora: alvos do tipo, quem ja recebeu hoje
    (so notas em rota e resumo), lista pro alvo "um" e os ultimos disparos."""
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    if tipo not in nt.DISPARAVEIS:
        return jsonify({"erro": "Este tipo não tem disparo manual."}), 404
    alvos = nt.DISPARAVEIS[tipo]["alvos"]
    conn = cn.conectar()
    try:
        return jsonify({"alvos": list(alvos), "ja_recebeu_hoje": nt.ja_recebeu_hoje(conn, tipo),
                        "embarcadores": nt.embarcadores_disparo(conn) if "um" in alvos else [],
                        "ultimos": nt.ultimos_disparos(conn, tipo)})
    finally:
        conn.close()


@app.route("/api/notificacoes/disparo", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_notificacoes_disparo():
    """Roda a rotina do tipo em segundo plano (teste, todos ou um embarcador).
    409 se ja ha disparo do mesmo tipo rodando."""
    import controle_notificacoes as cn
    import notificacoes_tela as nt
    corpo = _corpo_dict()
    sender = corpo.get("sender_id")
    try:
        sender = int(sender) if sender not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"erro": "Embarcador inválido."}), 400
    conn = cn.conectar()
    try:
        disparo_id = nt.iniciar_disparo(conn, str(corpo.get("tipo") or ""), str(corpo.get("alvo") or ""), sender,
                                        corpo.get("reenviar") is True, _autor_notificacoes())
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except RuntimeError as e:
        return jsonify({"erro": str(e)}), 409
    finally:
        conn.close()
    return jsonify({"id": disparo_id})


# --- Liberacoes (30/11): liga/desliga as chaves do catalogo de chaves_sistema.
# So nivel total (sem niveis=) e fora do catalogo de acesso_telas, como /notificacoes.
# As regras (tela > config > padrao) moram em chaves_sistema; aqui so autenticacao,
# validacao do corpo, confirmacao e resposta.

@app.route("/liberacoes")
@requer_auth
def liberacoes():
    config = _carregar_config()
    conn = chaves_sistema.conectar()
    try:
        itens = chaves_sistema.estado(conn, config)
        historico = chaves_sistema.historico(conn)
    finally:
        conn.close()
    grupos = [{"nome": nome, "itens": [i for i in itens if i["grupo"] == nome]} for nome in chaves_sistema.GRUPOS]
    return render_template("liberacoes.html", grupos=grupos, consulta=chaves_sistema.consulta(config),
                           historico=historico, total_ligadas=sum(1 for i in itens if i["ligado"]),
                           total_desligadas=sum(1 for i in itens if not i["ligado"]))


@app.route("/api/liberacoes/definir", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_liberacoes_definir():
    """Liga ou desliga uma chave. Mudar o que a chave marca como sensivel responde
    409 com o efeito ate vir `confirmado: true`; repetir o estado atual nao pede nada."""
    corpo = _corpo_dict()
    caminho, ligado = corpo.get("caminho"), corpo.get("ligado")
    if not isinstance(caminho, str) or caminho not in chaves_sistema.CATALOGO or not isinstance(ligado, bool):
        return jsonify({"erro": "Chave ou valor inválido."}), 400
    config = _carregar_config()
    conn = chaves_sistema.conectar()
    try:
        item = next(i for i in chaves_sistema.estado(conn, config) if i["caminho"] == caminho)
        pede = item["confirma_ligar"] if ligado else item["confirma_desligar"]
        if item["ligado"] != ligado and pede and corpo.get("confirmado") is not True:
            return jsonify({"erro": "Confirme para mudar.", "confirmar": True, "caminho": caminho,
                            "efeito": item["efeito_externo"] if ligado else item["efeito_desligar"],
                            "vai_ligar": ligado}), 409
        chaves_sistema.definir(conn, caminho, ligado, _autor_notificacoes())
    finally:
        conn.close()
    logging.getLogger(__name__).info("liberacoes.definir caminho=%s ligado=%s por=%s",
                                     caminho, ligado, _autor_notificacoes())
    return jsonify({"ok": True})


@app.route("/api/liberacoes/seguir-config", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_liberacoes_seguir_config():
    """Apaga o registro da tela: a chave volta a valer o que o config diz. Se isso MUDA o
    estado e a chave pede confirmacao nesse sentido, responde 409 com o efeito ate vir
    `confirmado: true` (mesma regra do definir)."""
    corpo = _corpo_dict()
    caminho = corpo.get("caminho")
    if not isinstance(caminho, str) or caminho not in chaves_sistema.CATALOGO:
        return jsonify({"erro": "Chave inválida."}), 400
    config = _carregar_config()
    conn = chaves_sistema.conectar()
    try:
        item = next(i for i in chaves_sistema.estado(conn, config) if i["caminho"] == caminho)
        resultante = item["valor_config"]
        if resultante is None:
            resultante = chaves_sistema.CATALOGO[caminho]["padrao"]
        pede = item["confirma_ligar"] if resultante else item["confirma_desligar"]
        if item["origem"] == "tela" and item["ligado"] != resultante and pede and corpo.get("confirmado") is not True:
            return jsonify({"erro": "Confirme para mudar.", "confirmar": True, "caminho": caminho,
                            "efeito": item["efeito_externo"] if resultante else item["efeito_desligar"],
                            "vai_ligar": resultante}), 409
        chaves_sistema.seguir_config(conn, caminho, _autor_notificacoes())
    finally:
        conn.close()
    logging.getLogger(__name__).info("liberacoes.seguir_config caminho=%s por=%s", caminho, _autor_notificacoes())
    return jsonify({"ok": True})


# Pedidos parados (24/10): galpao e expedicao entram pra REGISTRAR (aba
# Registrar, no lugar do Fresh Hub do Lovable) e veem a triagem so leitura.
NIVEIS_PP_VER = ("total", "operador", "logistica", "leitura", "atendimento", "galpao", "expedicao")
NIVEIS_PP_REGISTRAR = ("total", "operador", "logistica", "galpao", "expedicao")


@app.route("/pedidos-parados")
@requer_auth(niveis=NIVEIS_PP_VER)
def pedidos_parados():
    """Pedidos parados -- pedido do Hugo, 24/08. Aba Registrar (24/10:
    o galpao registra aqui, tabela pedidos_parados_registros) e aba
    Triagem. Página sobe só com a casca; os dados chegam por
    /api/pedidos-parados/* via JS (a Vuupt pode levar alguns segundos,
    não deve travar o load -- mesmo padrão da Torre)."""
    cadastradas = pedidos_parados_triagem.classificacoes_cadastradas()
    return render_template(
        "pedidos_parados_triagem.html",
        classificacoes=[c["nome"] for c in cadastradas],
        criam_demanda=[c["nome"] for c in cadastradas if c["cria_demanda"]],
        # sem demanda e sem botao proprio: so o rotulo, que ja encerra o caso
        encerram_caso=[c["nome"] for c in cadastradas if not c["cria_demanda"] and not c["demanda_travada"]],
        pode_editar=g.nivel_acesso in ("total", "operador", "logistica", "atendimento"),
        pode_registrar=g.nivel_acesso in NIVEIS_PP_REGISTRAR,
        aba_inicial="registrar" if g.nivel_acesso in ("galpao", "expedicao") else "triagem",
        encaminhamento_ativo=pedidos_parados_triagem.ENCAMINHAMENTO_DEMANDAS_ATIVO,
    )


@app.route("/api/pedidos-parados/registros-hoje")
@requer_auth(niveis=NIVEIS_PP_VER)
def api_pedidos_parados_registros_hoje():
    return jsonify(pedidos_parados_triagem.registros_hoje(session.get("usuario") or g.nivel_acesso))


@app.route("/api/pedidos-parados/registrar", methods=["POST"])
@requer_auth(niveis=NIVEIS_PP_REGISTRAR)
@exige_mesma_origem
def api_pedidos_parados_registrar():
    """Registra um pedido parado (multipart: order_number, volumes, foto
    opcional). Registrar de novo o mesmo pedido no dia e permitido (e o
    fluxo normal enquanto continua parado); a tela so avisa."""
    foto = request.files.get("foto")
    try:
        resultado = pedidos_parados_triagem.registrar(
            request.form.get("order_number", ""), request.form.get("volumes", ""),
            session.get("usuario") or g.nivel_acesso, foto.read() if foto else None,
        )
    except pedidos_parados_triagem.ErroRegistro as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify(resultado)


@app.route("/api/pedidos-parados/registro/apagar", methods=["POST"])
@requer_auth(niveis=NIVEIS_PP_REGISTRAR)
@exige_mesma_origem
def api_pedidos_parados_registro_apagar():
    """So quem registrou, ate 15 min depois (erro de digitacao)."""
    body = request.get_json(force=True, silent=True) or {}
    try:
        pedidos_parados_triagem.apagar_registro(int(body.get("id") or 0), session.get("usuario") or g.nivel_acesso)
    except pedidos_parados_triagem.ErroRegistro as e:
        return jsonify({"erro": str(e)}), (404 if "não encontrado" in str(e) else 403)
    return jsonify({"ok": True})


@app.route("/pedidos-parados/foto/<int:registro_id>")
@requer_auth(niveis=NIVEIS_PP_VER)
def pedidos_parados_foto(registro_id: int):
    caminho = pedidos_parados_triagem.caminho_foto(registro_id)
    if not caminho:
        abort(404)
    return send_file(caminho, max_age=3600)


@app.route("/api/pedidos-parados/dados")
@requer_auth(niveis=NIVEIS_PP_VER)
def api_pedidos_parados_dados():
    try:
        return jsonify({"pedidos": pedidos_parados_triagem.listar_com_classificacao()})
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar dados de pedidos parados")
        return jsonify({"erro": str(e)}), 500


@app.route("/api/pedidos-parados/historico")
@requer_auth(niveis=NIVEIS_PP_VER)
def api_pedidos_parados_historico():
    try:
        return jsonify({"pedidos": pedidos_parados_triagem.listar_historico(
            request.args.get("q", ""), request.args.get("de", ""), request.args.get("ate", ""))})
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar historico de pedidos parados")
        return jsonify({"erro": str(e)}), 500


@app.route("/api/pedidos-parados/classificar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_pedidos_parados_classificar():
    body = request.get_json(force=True)
    try:
        pedidos_parados_triagem.classificar(
            body["order_number"], body.get("freshhub_id", ""),
            body["classificacao"], session.get("usuario", "desconhecido"),
        )
    except KeyError as e:
        return jsonify({"erro": f"campo obrigatório ausente: {e}"}), 400
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao classificar pedido parado")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True})


@app.route("/api/pedidos-parados/buscar-vuupt")
@requer_auth(niveis=NIVEIS_PP_VER)
def api_pedidos_parados_buscar_vuupt():
    order_number = request.args.get("order_number", "")
    if not order_number:
        return jsonify({"erro": "parâmetro order_number ausente"}), 400
    try:
        resultado = pedidos_parados_triagem.buscar_sucesso_vuupt(order_number)
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao buscar pedido parado na Vuupt")
        return jsonify({"erro": str(e)}), 500
    return jsonify(resultado)


@app.route("/api/pedidos-parados/duplicar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_pedidos_parados_duplicar():
    body = request.get_json(force=True)
    try:
        resultado = pedidos_parados_triagem.duplicar(
            body["order_number"], session.get("usuario", "desconhecido"),
        )
    except KeyError as e:
        return jsonify({"erro": f"campo obrigatório ausente: {e}"}), 400
    except (ValueError, RuntimeError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao duplicar pedido parado")
        return jsonify({"erro": str(e)}), 500
    return jsonify(resultado)


@app.route("/api/pedidos-parados/equipes-demanda")
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
def api_pedidos_parados_equipes_demanda():
    """Equipes ativas das Demandas pro botao Encaminhar escolher (26/10), com
    a equipe ja sugerida por classificacao (Verificar com Cliente -> Atendimento)."""
    conn = demandas.conectar()
    try:
        equipes = demandas.equipes_ativas(conn)
    finally:
        conn.close()
    padrao = {c["nome"]: c["equipe_padrao"] for c in pedidos_parados_triagem.classificacoes_cadastradas()
              if c["equipe_padrao"]}
    return jsonify({"equipes": equipes, "padrao": padrao})


# Cadastro das classificacoes (17/12, Hugo): editar/excluir/criar opcoes e dizer
# se cada uma cria demanda. Tela fora do nivel total so por /acessos.
@app.route("/classificacoes-pedidos-parados")
@requer_auth
def classificacoes_pp():
    return render_template("classificacoes_pedidos_parados.html")


@app.route("/api/classificacoes-pedidos-parados")
@requer_auth
def api_classificacoes_pp():
    conn = pedidos_parados_triagem._conectar()
    dem = demandas.conectar()
    try:
        itens = pedidos_parados_triagem.cadastro_classificacoes.listar(conn)
        for c in itens:
            c["em_uso"] = pedidos_parados_triagem.cadastro_classificacoes.em_uso(conn, c["nome"])
        equipes = demandas.equipes_ativas(dem)
    finally:
        conn.close()
        dem.close()
    return jsonify({"classificacoes": itens, "equipes": [e["nome"] for e in equipes]})


@app.route("/api/classificacoes-pedidos-parados/salvar", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_classificacoes_pp_salvar():
    """Cria (sem id) ou edita (com id)."""
    b = request.get_json(force=True, silent=True) or {}
    cad = pedidos_parados_triagem.cadastro_classificacoes
    usuario = session.get("usuario") or g.nivel_acesso
    conn = pedidos_parados_triagem._conectar()
    try:
        args = (b.get("nome"), bool(b.get("cria_demanda")), b.get("titulo_demanda"), b.get("equipe_padrao"), usuario)
        item = cad.editar(conn, int(b["id"]), *args) if b.get("id") else cad.criar(conn, *args)
    except cad.ErroClassificacao as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True, "classificacao": item})


@app.route("/api/classificacoes-pedidos-parados/excluir", methods=["POST"])
@requer_auth
@exige_mesma_origem
def api_classificacoes_pp_excluir():
    b = request.get_json(force=True, silent=True) or {}
    cad = pedidos_parados_triagem.cadastro_classificacoes
    conn = pedidos_parados_triagem._conectar()
    try:
        nome = cad.excluir(conn, int(b.get("id") or 0))
    except cad.ErroClassificacao as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"ok": True, "nome": nome})


@app.route("/api/pedidos-parados/encaminhar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_pedidos_parados_encaminhar():
    if not pedidos_parados_triagem.ENCAMINHAMENTO_DEMANDAS_ATIVO:
        return jsonify({"erro": "Encaminhamento às Demandas pausado (Hugo, 24/10)."}), 409
    body = request.get_json(force=True)
    try:
        resultado = pedidos_parados_triagem.encaminhar_operacao(
            body["order_number"], body["classificacao"], session.get("usuario", "desconhecido"),
            equipe_id=body.get("equipe_id"), autor=g.get("nome_usuario") or session.get("atendente_nome"),
        )
    except KeyError as e:
        return jsonify({"erro": f"campo obrigatório ausente: {e}"}), 400
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao encaminhar pedido parado pra operação")
        return jsonify({"erro": str(e)}), 500
    return jsonify(resultado)


@app.route("/api/pedidos-parados/notificar-cliente-retira", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_pedidos_parados_notificar_cliente_retira():
    body = request.get_json(force=True)
    try:
        resultado = pedidos_parados_triagem.notificar_cliente_retira(
            body["order_number"], session.get("usuario", "desconhecido"),
        )
    except KeyError as e:
        return jsonify({"erro": f"campo obrigatório ausente: {e}"}), 400
    except (ValueError, RuntimeError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao notificar cliente retira")
        return jsonify({"erro": str(e)}), 500
    return jsonify(resultado)


@app.route("/api/pedidos-parados/verificar-stokki", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_pedidos_parados_verificar_stokki():
    """Consulta status/transportadora de todos os pedidos em tela na
    Stokki e classifica sozinho Cancelados / Cliente Retira -- pedido do
    Hugo, 28/08."""
    body = request.get_json(force=True) or {}
    pedidos = body.get("pedidos") or []
    if not isinstance(pedidos, list) or not pedidos:
        return jsonify({"erro": "lista 'pedidos' vazia"}), 400
    try:
        resultado = pedidos_parados_triagem.verificar_na_stokki(
            pedidos, session.get("usuario", "desconhecido"),
        )
    except RuntimeError as e:
        return jsonify({"erro": str(e)}), 409
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 503 amigavel
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao verificar pedidos parados na Stokki")
        return jsonify({"erro": str(e)}), 500
    return jsonify(resultado)


@app.route("/api/pedidos-parados/verificar-vuupt", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_pedidos_parados_verificar_vuupt():
    """Consulta status/agendamento de todos os pedidos em tela na Vuupt
    e classifica sozinho Em Rota / Agendado -- pedido do Hugo, 28/08."""
    body = request.get_json(force=True) or {}
    pedidos = body.get("pedidos") or []
    if not isinstance(pedidos, list) or not pedidos:
        return jsonify({"erro": "lista 'pedidos' vazia"}), 400
    try:
        resultado = pedidos_parados_triagem.verificar_na_vuupt(
            pedidos, session.get("usuario", "desconhecido"),
        )
    except RuntimeError as e:
        return jsonify({"erro": str(e)}), 409
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao verificar pedidos parados na Vuupt")
        return jsonify({"erro": str(e)}), 500
    return jsonify(resultado)


@app.route("/torre")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def torre():
    """Torre de Controle (cockpit) -- pedido do Hugo, 12/08. A página
    sobe só com a casca; os dados chegam por /api/torre/* via JS (a
    coleta na VUUPT leva alguns segundos e não deve segurar o load).

    Desde 15/09 (Hugo) a torre não recebe data: mostra as rotas ainda
    abertas de qualquer dia (torre_controle._coletar_rotas_abertas);
    consulta de dia passado é o Histórico (/consulta)."""
    gmaps_key = _carregar_config().get("google_maps", {}).get("api_key", "")
    pode_editar = g.nivel_acesso in ("total", "operador", "logistica")
    return render_template(
        "torre_controle.html", hoje_iso=date.today().isoformat(),
        google_maps_key=gmaps_key, pode_editar=pode_editar,
        url_regioes=URL_PAGINA_REGIOES,   # consulta interna dos dias de atendimento (Hugo, 14/10)
        # Nível "atendimento" (Hugo, 28/09): trata ocorrência (tratar,
        # desfazer, duplicar, notificar), mas não roda agente, não
        # encerra rota nem exclui pedido -- isso segue em pode_editar.
        pode_tratar=pode_editar or g.nivel_acesso == "atendimento",
        motivos_exclusao=MOTIVOS_EXCLUSAO,
        # "Excluir da Rota" do chip (25/08, mesmo botão da Expedição):
        # sem data na torre, toda rota mostrada é "de hoje em diante"
        # do ponto de vista da operação (ainda aberta).
        pode_excluir_pedido=pode_editar,
        justificativas=justificativas_sem_canhoto.JUSTIFICATIVAS,
        motivos_sem_sucesso=torre_controle.motivos_sem_sucesso(),
    )


@app.route("/torre/cotacao")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def torre_cotacao():
    """Botão "Cotação" da Torre (Hugo, 16/11): abre a calculadora do portal
    já como equipe, sem cair no login do cliente (CNPJ + PIN). O passe só
    prova quem está logado aqui; quem pode entrar é regra do portal
    (portal_cliente/app.py: equipe_entrar)."""
    cfg_portal = _carregar_config().get("portal_cliente", {}) or {}
    base = (cfg_portal.get("url_base") or "https://app.freshhub.com.br/cliente").rstrip("/")
    passe = entrada_equipe.gerar(cfg_portal.get("secret_key") or "", session.get("usuario") or "",
                                 session.get("nivel_acesso") or "")
    return redirect(f"{base}/equipe/entrar?" + urlencode({"t": passe, "proximo": "/cotacao"}))


@app.route("/torre/mobile")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def torre_mobile():
    """Versão mobile da Torre de Controle (Hugo, 17/08) -- mesmo template
    "casca vazia + JS" do desktop, só que consumindo os mesmos
    /api/torre/* endpoints com uma renderização em cards (em vez de
    tabela/grid) pensada pra tela estreita. Nenhum endpoint novo."""
    gmaps_key = _carregar_config().get("google_maps", {}).get("api_key", "")
    pode_editar = g.nivel_acesso in ("total", "operador", "logistica")
    return render_template(
        "torre_mobile.html", hoje_iso=date.today().isoformat(),
        google_maps_key=gmaps_key, pode_editar=pode_editar,
        pode_tratar=pode_editar or g.nivel_acesso == "atendimento",
        endpoint_desktop="torre", url_regioes=URL_PAGINA_REGIOES,
        motivos_exclusao=MOTIVOS_EXCLUSAO,
        pode_excluir_pedido=pode_editar,
    )


@app.route("/api/torre/dados")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_torre_dados():
    try:
        return jsonify(torre_controle.buscar_dados_torre())
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar dados da torre")
        return jsonify({"erro": str(e)}), 500


@app.route("/api/torre/stokki")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_torre_stokki():
    """Funil outbound da Stokki -- endpoint separado do resto porque tem
    cache próprio (TTL 5 min) e trava de sessão (não consulta ao vivo
    com agente rodando)."""
    return jsonify(torre_controle.buscar_funil_stokki())


@app.route("/api/torre/excluir-pedido", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_torre_excluir_pedido():
    """Tira 1 pedido de uma rota já criada na VUUPT -- "Excluir da Rota"
    no menu de contexto de um chip pendente/em rota da Torre (Hugo,
    25/08): mesmo botão e mesmo motivo (dropdown fixo, ver
    expedicao.MOTIVOS_EXCLUSAO) da tela de Expedição, mas aqui a rota
    pode já estar rodando -- permitir_rota_em_andamento=True troca a
    trava de "rota não iniciada" pra "rota não encerrada" (ver
    expedicao.excluir_pedido_da_rota). Fora do nível "leitura" de
    propósito -- é uma ação que muda a rota na VUUPT."""
    body = request.get_json(force=True)
    try:
        rota_id = int(body["rota_id"])
        service_id = int(body["service_id"])
        motivo = str(body["motivo"])
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400
    observacao = (body.get("observacao") or "").strip()
    # Torre acumulada (15/09): a rota pode ser de ontem e ainda estar
    # aberta. A exclusão é registrada com a data de HOJE (é quando ela
    # aconteceu, e excluir_pedido_da_rota recusa data passada); a torre
    # acha o chip excluído pelo rota_id, de qualquer dia
    # (expedicao._exclusoes_da_rota).
    resultado = excluir_pedido_da_rota(date.today(), rota_id, service_id, motivo, observacao,
                                       session.get("usuario", ""), permitir_rota_em_andamento=True)
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify(resultado)


LIMITE_REQUISICAO_ENTREGUE = 32 * 1024 * 1024  # canhoto + nota de retorno, 15 MB cada (29/10)


@app.route("/api/torre/marcar-entregue", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_torre_marcar_entregue():
    """"Marcar como entregue" do menu de contexto do chip da Torre (detalhes em _marcar_entregue_pelo_form)."""
    return _marcar_entregue_pelo_form()


def _marcar_entregue_pelo_form():
    """"Marcar como entregue" do menu de contexto do chip da Torre e da
    parada do Planejamento (Hugo, 08/10): fecha o servico na VUUPT na
    hora, por API, sem passar pelo app do motorista (ver
    torre_controle.marcar_entregue_manual). Mesmo nivel do "Excluir da
    rota" -- muda o pedido na VUUPT. Multipart: service_id, foto_canhoto
    e foto_nota_retorno (opcionais), justificativa e texto_outro.
    "Sem sucesso" (Hugo, 06/11): resultado=sem_sucesso, failed_reason_id e
    observacao (opcional) -> torre_controle.marcar_sem_sucesso_manual."""
    from nucleo import canhotos_manuais
    # Recusa antes de ler: duas fotos de 15 MB no maximo (mesmo teto da baixa sem app).
    if (request.content_length or 0) > LIMITE_REQUISICAO_ENTREGUE:
        return jsonify({"erro": "Envio grande demais: mande fotos menores (até 15 MB cada)."}), 413
    try:
        service_id = int(request.form["service_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "service_id ausente ou inválido."}), 400
    if request.form.get("resultado") == "sem_sucesso":
        resultado = torre_controle.marcar_sem_sucesso_manual(
            service_id, session.get("usuario", ""), request.form.get("failed_reason_id"),
            request.form.get("observacao") or None)
        if not resultado.get("ok"):
            return jsonify({"erro": resultado.get("erro", "Falha ao marcar sem sucesso.")}), 400
        return jsonify(resultado)
    # lote do Planejamento com foto: os itens 2..N mandam o 1o como referencia (Hugo, 30/10)
    try:
        lote_referencia = int(request.form["lote_referencia"]) if request.form.get("lote_referencia") else None
    except (TypeError, ValueError):
        return jsonify({"erro": "lote_referencia inválido."}), 400
    arquivos = {}
    for campo in ("foto_canhoto", "foto_nota_retorno"):
        arq = request.files.get(campo)
        conteudo = arq.read(canhotos_manuais.LIMITE_BYTES + 1) if arq else b""
        if len(conteudo) > canhotos_manuais.LIMITE_BYTES:
            return jsonify({"erro": "Arquivo maior que 15 MB."}), 413
        arquivos[campo] = conteudo or None
    resultado = torre_controle.marcar_entregue_manual(
        service_id, session.get("usuario", ""), arquivos["foto_canhoto"], arquivos["foto_nota_retorno"],
        request.form.get("justificativa") or None, request.form.get("texto_outro") or None,
        lote_referencia=lote_referencia)
    if not resultado.get("ok"):
        return jsonify({"erro": resultado.get("erro", "Falha ao marcar como entregue.")}), 400
    return jsonify(resultado)


def _validar_lote_foto_do_json():
    """Corpo da rota de foto em massa (Torre e tela /pedidos): JSON {service_ids}."""
    ids = (request.get_json(silent=True) or {}).get("service_ids")
    try:
        if not isinstance(ids, list) or not ids:
            raise ValueError
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        return jsonify({"erro": "service_ids ausente ou inválido."}), 400
    resultado = torre_controle.validar_lote_foto(ids)
    if not resultado.get("ok"):
        return jsonify({"erro": resultado["erro"], "fora": resultado.get("fora", [])}), 400
    return jsonify({"ok": True})


@app.route("/api/torre/validar-lote-foto", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_torre_validar_lote_foto():
    """Foto em massa no Planejamento (Hugo, 30/10): so para pedidos do mesmo
    embarcador e do mesmo destinatario ou local de entrega
    (torre_controle.mesmo_destino_para_foto). A tela chama uma vez antes do
    laco de marcar-entregue; sem foto o lote segue livre. JSON {service_ids}."""
    return _validar_lote_foto_do_json()


@app.route("/api/torre/encerrar-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_torre_encerrar_rota():
    """Botão "Encerrar" de uma rota atrasada na torre acumulada (Hugo,
    15/09): tira a rota da tela sem mexer na VUUPT nem no núcleo -- ela
    continua no Histórico como estiver. Válvula de escape pra rota de
    dia anterior que nunca saiu (caso Rafael/Iago de 14/09) não ficar
    acumulando na torre até a janela passar."""
    body = request.get_json(force=True)
    try:
        rota_id = int(body["rota_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "rota_id ausente ou inválido."}), 400
    torre_controle.encerrar_rota_torre(
        rota_id, body.get("nome") or "", body.get("data_rota") or "", session.get("usuario", ""))
    return jsonify({"ok": True})


@app.route("/api/torre/etapas")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_torre_etapas():
    """Só o estado das etapas do stepper (leitura barata no SQLite) --
    o front consulta com frequência maior pra dar feedback rápido
    depois de um clique em 'rodar'."""
    return jsonify({"etapas": torre_controle.montar_etapas_pipeline()})


@app.route("/api/torre/rodar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_torre_rodar():
    """Versão JSON do /rodar/<agente_id> pros botões da torre -- mesma
    iniciar_execucao, mas sem redirect (o cockpit continua na própria
    tela acompanhando pelo stepper)."""
    body = request.get_json(force=True)
    agente_id = body.get("agente_id", "")
    agente = buscar_agente(agente_id)
    if not agente:
        return jsonify({"erro": "Agente não encontrado."}), 404
    if ha_execucao_rodando(agente_id):
        return jsonify({"erro": "Esse agente já está rodando -- espera terminar antes de rodar de novo."}), 409
    # Campos declarados em agentes.py["parametros"] (hoje: "data" do
    # Gerar Romaneios -> --data) -- pedido do Hugo, 07/10: o Reexecutar
    # da torre gerava sempre os PDFs de hoje, sem perguntar a data.
    try:
        args_extra = montar_args_parametros(agente, body) or None
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    execucao_id = iniciar_execucao(agente, modo_teste=False, args_extra=args_extra)
    return jsonify({"ok": True, "execucao_id": execucao_id})


@app.route("/api/torre/tratar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_torre_tratar():
    """Marca uma exceção da fila como tratada (com motivo) -- ela sai
    da fila ativa e vai pro histórico de tratadas (padrão OCC)."""
    body = request.get_json(force=True)
    try:
        torre_controle.marcar_excecao_tratada(
            body["id"], body.get("data_alvo", ""), body.get("tipo", ""),
            body.get("descricao", ""), body.get("motivo", ""),
            motorista_nome=body.get("motorista"), rota_nome=body.get("rota"),
            por=session.get("usuario") or g.nivel_acesso,
        )
    except KeyError as e:
        return jsonify({"erro": f"campo obrigatório ausente: {e}"}), 400
    return jsonify({"ok": True})


@app.route("/api/torre/tratar-lote", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_torre_tratar_lote():
    """Tratar por lote (30/09): varios itens da fila selecionados na
    tela, um motivo so pra todos. Mesmo efeito do tratar unitario."""
    body = request.get_json(force=True) or {}
    itens = body.get("itens")
    motivo = (body.get("motivo") or "").strip()
    if not isinstance(itens, list) or not itens:
        return jsonify({"erro": "nenhum item selecionado"}), 400
    if not motivo:
        return jsonify({"erro": "motivo obrigatório"}), 400
    qtd = torre_controle.marcar_excecoes_tratadas(itens, body.get("data_alvo", ""), motivo,
                                                  por=session.get("usuario") or g.nivel_acesso)
    return jsonify({"ok": True, "tratadas": qtd})


@app.route("/api/torre/destratar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_torre_destratar():
    body = request.get_json(force=True)
    try:
        desfez = torre_controle.desfazer_excecao_tratada(body["id"])
    except KeyError as e:
        return jsonify({"erro": f"campo obrigatório ausente: {e}"}), 400
    return jsonify({"ok": True, "desfeito": desfez})


@app.route("/api/torre/duplicar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_torre_duplicar():
    """Botão 'Duplicar pedido' da fila de ação -- cria a reentrega no
    VUUPT na hora, mesma lógica do fluxo automático por e-mail."""
    body = request.get_json(force=True)
    try:
        service_id = int(body["service_id"])
        codigo = body["codigo"]
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "service_id/codigo ausente ou inválido."}), 400
    resultado = torre_controle.duplicar_pedido_manual(
        service_id, codigo, motorista=body.get("motorista"), rota=body.get("rota"))
    if not resultado.get("ok"):
        return jsonify({"erro": resultado.get("erro", "Falha ao duplicar.")}), 400
    return jsonify(resultado)


# Rotas /api/pedidos/acao/*: o detalhe da excecao fica so no log (revisao final, 10/11).
_FALHA_ACAO_PEDIDOS = "Falha inesperada; o erro ficou no log do painel."


def _autor_acao_pedidos() -> str:
    """Quem assina a tratativa: login nominal, senao o nivel (nunca vazio, senao o texto comeca com ': ')."""
    return session.get("usuario") or getattr(g, "nivel_acesso", "")


@app.route("/api/pedidos/acao/reenvio", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_reenvio():
    """Ação Reenvio da tela /pedidos: novo serviço #PS-N-R<k> na Vuupt, com motivo."""
    body, erro = _corpo_json()
    if erro:
        return erro
    service_id, erro = _service_id_do_corpo(body)
    if erro:
        return erro
    try:
        r = acoes_pedidos.reenviar(service_id, str(body.get("motivo") or ""), _autor_acao_pedidos())
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("reenvio pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    if not r.get("ok"):
        return jsonify({"erro": r.get("erro") or "Falha ao reenviar."}), 400
    return jsonify(r)


def _corpo_json():
    """(body, erro): corpo JSON das rotas /api/pedidos/acao/*; erro e uma resposta 400 se nao for um objeto."""
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return None, (jsonify({"erro": "Corpo da requisição inválido (esperado um objeto JSON)."}), 400)
    return body, None


def _service_id_do_corpo(body):
    try:
        return int(body["service_id"]), None
    except (KeyError, TypeError, ValueError):
        return None, (jsonify({"erro": "service_id ausente ou inválido."}), 400)


@app.route("/api/pedidos/acao/cancelar-vuupt", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_cancelar_vuupt():
    """Ação Cancelar Vuupt da tela /pedidos (só a Vuupt; a Stokki é outra ação)."""
    body, erro = _corpo_json()
    if erro:
        return erro
    service_id, erro = _service_id_do_corpo(body)
    if erro:
        return erro
    try:
        cfg = _carregar_config()
        r = acoes_pedidos.cancelar_vuupt(
            service_id, _autor_acao_pedidos(),
            token=(cfg.get("vuupt_api") or {}).get("token", ""),
            agent_lalamove=int((cfg.get("lalamove") or {}).get("agent_id_vuupt") or 0))
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("cancelar Vuupt pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    if not r.get("ok"):
        return jsonify({"erro": r.get("erro") or "Falha ao cancelar."}), 400
    return jsonify(r)


@app.route("/api/pedidos/acao/cancelar-stokki", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_cancelar_stokki():
    """Ação Cancelar Stokki da tela /pedidos (só a Stokki; a Vuupt é outra ação). Só põe na fila
    (stokki/fila_cancelamento.py); o worker do portal executa e a tela acompanha pelo andamento."""
    body, erro = _corpo_json()
    if erro:
        return erro
    codigo = str(body.get("codigo") or "").strip()
    if not codigo:
        return jsonify({"erro": "codigo ausente."}), 400
    try:
        r = acoes_pedidos.cancelar_stokki(codigo, str(body.get("motivo") or ""), _autor_acao_pedidos())
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("cancelar Stokki pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    if not r.get("ok"):
        return jsonify({"erro": r.get("erro") or "Falha ao pôr o cancelamento na fila."}), 400
    return jsonify(r)


@app.route("/api/pedidos/acao/cancelar-stokki/andamento", methods=["GET"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
def api_pedidos_acao_cancelar_stokki_andamento():
    """Andamento do Cancelar Stokki: ?ids=1,2 (fila_id devolvidos pelo POST)."""
    try:
        ids = [int(x) for x in request.args.get("ids", "").split(",") if x.strip()][:50]
    except ValueError:
        return jsonify({"erro": "ids inválidos."}), 400
    return jsonify({"ok": True, "itens": acoes_pedidos.andamento_cancelamento(ids)})


@app.route("/api/pedidos/acao/reenvio/andamento")
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
def api_pedidos_acao_reenvio_andamento():
    """Andamento do Reenvio que entrou na fila (Stokki ocupada): ?ids=1,2 (fila_id devolvidos pelo POST)."""
    try:
        ids = [int(x) for x in request.args.get("ids", "").split(",") if x.strip()][:50]
    except ValueError:
        return jsonify({"erro": "ids inválidos."}), 400
    return jsonify({"ok": True, "itens": acoes_pedidos.andamento_reenvio(ids)})


@app.route("/api/pedidos/acao/endereco", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_endereco():
    """Ação Alterar endereço da tela /pedidos (edita direto na Vuupt)."""
    body, erro = _corpo_json()
    if erro:
        return erro
    service_id, erro = _service_id_do_corpo(body)
    if erro:
        return erro
    try:
        r = acoes_pedidos.alterar_endereco(service_id, str(body.get("endereco") or ""), _autor_acao_pedidos())
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("alterar endereço pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    if not r.get("ok"):
        return jsonify({"erro": r.get("erro") or "Falha ao alterar o endereço."}), 400
    return jsonify(r)


@app.route("/api/pedidos/acao/agendar", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_agendar():
    """Ação Agendar da tela /pedidos (nova data e janela na Vuupt)."""
    body, erro = _corpo_json()
    if erro:
        return erro
    service_id, erro = _service_id_do_corpo(body)
    if erro:
        return erro
    try:
        r = acoes_pedidos.agendar(service_id, str(body.get("data") or ""), str(body.get("hora_inicio") or ""),
                                  str(body.get("hora_fim") or ""), _autor_acao_pedidos())
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("agendar pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    if not r.get("ok"):
        return jsonify({"erro": r.get("erro") or "Falha ao agendar."}), 400
    return jsonify(r)


@app.route("/api/pedidos/acao/marcar-entregue", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_marcar_entregue():
    """Dar baixa com canhoto pela tela /pedidos: mesmo corpo (multipart) da Torre, nivel das acoes de pedido.
    Sem sucesso fica so na Torre (o nivel atendimento entra aqui e nao la)."""
    if request.form.get("resultado") == "sem_sucesso":
        return jsonify({"erro": "Sem sucesso não é feito pela tela Pedidos."}), 400
    try:
        return _marcar_entregue_pelo_form()
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("marcar entregue pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500


@app.route("/api/pedidos/acao/expedir-stokki", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_expedir_stokki():
    """Expedir na Stokki pela tela /pedidos (Hugo, 12/11): JSON {codigos}. Entra na fila de execucoes
    da barra do Planejamento (nunca junto com outra rotina da Stokki); a tela acompanha pelo andamento."""
    body, erro = _corpo_json()
    if erro:
        return erro
    agente = buscar_agente(acoes_pedidos.AGENTE_EXPEDICAO)
    # Retirada nova so sai pela aba Coletas da Expedicao, com foto (Hugo, 12/11). O robo recusa de
    # qualquer jeito (expedir_pedidos._decidir_retirada); aqui a resposta vem na hora, sem fila.
    try:
        from nucleo import banco as nucleo_banco
        conn = coletas_banco.conectar(nucleo_banco.DB_PATH)
        try:
            novas = coletas_regras.retiradas_novas(
                conn, [m.upper() for c in (body.get("codigos") or []) for m in re.findall(r"PS-\d+", str(c), re.I)])
        finally:
            conn.close()
    except Exception:
        logging.getLogger(__name__).exception("conferencia de retirada nova indisponivel")
        novas = []
    if novas:
        return jsonify({"erro": f"{', '.join(novas)}: pedido de retirada sai pela tela Coletas (Expedição), "
                                "com a folha e a foto."}), 400

    def iniciar(args_extra):
        return iniciar_execucao_com_fila(agente, modo_teste=False, ids_do_grupo=AGENTES_PLANEJAMENTO_IDS,
                                         args_extra=args_extra)
    try:
        r = acoes_pedidos.expedir_stokki(body.get("codigos"), _autor_acao_pedidos(), iniciar=iniciar,
                                         pasta=_LOGS_EXECUCOES)
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("expedir na Stokki pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    if not r.get("ok"):
        return jsonify({"erro": r.get("erro") or "Falha ao pedir a expedição."}), 400
    return jsonify(r)


@app.route("/api/pedidos/acao/expedir-stokki/andamento", methods=["GET"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
def api_pedidos_acao_expedir_stokki_andamento():
    """Andamento do Expedir na Stokki: ?execucao_id=&token= (os dois vem da resposta do POST)."""
    try:
        execucao = buscar_execucao(int(request.args.get("execucao_id", "")))
    except ValueError:
        execucao = None
    r = acoes_pedidos.andamento_expedicao(execucao, request.args.get("token", ""), _LOGS_EXECUCOES)
    return jsonify(r), (200 if r.get("ok") else 404)


@app.route("/api/pedidos/acao/validar-lote-foto", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_validar_lote_foto():
    """Foto em massa na tela /pedidos: mesma validacao da Torre."""
    try:
        return _validar_lote_foto_do_json()
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 409 amigavel
    except Exception:
        logging.getLogger(__name__).exception("validar lote de foto pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500


_NIVEIS_LEITURA_CANHOTO = acoes_pedidos.NIVEIS_ACAO + ("leitura",)
_RE_CODIGO_CANHOTO = re.compile(r"PS-\d+(-[RC]\d+)?")  # sempre com fullmatch ($ aceita "\n" no fim)


@app.route("/api/pedidos/acao/comprovantes", methods=["GET"])
@requer_auth(niveis=_NIVEIS_LEITURA_CANHOTO)
def api_pedidos_acao_comprovantes():
    """Canhotos de um pedido (Vuupt, manual, app), so leitura."""
    codigo = (request.args.get("codigo") or "").strip().lstrip("#").upper()
    if not _RE_CODIGO_CANHOTO.fullmatch(codigo):
        return jsonify({"erro": "codigo ausente ou inválido."}), 400
    from nucleo import banco as nucleo_banco
    try:
        conn = nucleo_banco.conectar()
        try:
            itens = acoes_pedidos.comprovantes(
                codigo, token=_carregar_config().get("vuupt_api", {}).get("token", ""), conn=conn)
        finally:
            conn.close()
    except Exception:
        logging.getLogger(__name__).exception("comprovantes pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    return jsonify({"ok": True, "comprovantes": itens})


# Documentos fiscais do pedido (XML, DANFE, boleto): conferir, baixar e mandar por e-mail (Hugo, 13/11).
def _itens_documentos(body):
    """(itens, erro): [{"codigo", "destinatario"}] do corpo, so com codigo no formato da tela."""
    bruto = body.get("itens")
    if not isinstance(bruto, list) or not bruto:
        return None, (jsonify({"erro": "Nenhum pedido selecionado."}), 400)
    if len(bruto) > documentos_email.MAX_PEDIDOS:
        return None, (jsonify({"erro": f"No máximo {documentos_email.MAX_PEDIDOS} pedidos por envio."}), 400)
    itens = []
    for it in bruto:
        codigo = str((it or {}).get("codigo") or "").strip().lstrip("#").upper() if isinstance(it, dict) else ""
        if not _RE_CODIGO_CANHOTO.fullmatch(codigo):
            return None, (jsonify({"erro": "codigo ausente ou inválido."}), 400)
        itens.append({"codigo": codigo, "destinatario": str(it.get("destinatario") or "")[:200]})
    return itens, None


@app.route("/api/pedidos/documentos/conferir", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_documentos_conferir():
    """O que ha guardado de cada pedido (com link pra baixar), o que falta e o e-mail usado da ultima vez."""
    body, erro = _corpo_json()
    if erro:
        return erro
    itens, erro = _itens_documentos(body)
    if erro:
        return erro
    from nucleo import banco as nucleo_banco
    try:
        conn = nucleo_banco.conectar()
        try:
            documentos_email.garantir_tabelas(conn)
            r = documentos_email.resumo(documentos_email.levantar(conn, [it["codigo"] for it in itens]))
            r["emails_lembrados"] = documentos_email.lembrados(conn, itens)
        finally:
            conn.close()
    except Exception:
        logging.getLogger(__name__).exception("conferencia de documentos pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    for p in r["pedidos"]:
        for a in p["arquivos"]:
            a["url"] = url_for("api_pedidos_documentos_arquivo", codigo=p["codigo"], ref=a["ref"])
    return jsonify({"ok": True, **r})


@app.route("/api/pedidos/documentos/arquivo", methods=["GET"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
def api_pedidos_documentos_arquivo():
    """Download de um documento do pedido, ja com o nome XML_NF/DANFE_NF/BOLETO_NF."""
    codigo = (request.args.get("codigo") or "").strip().lstrip("#").upper()
    ref = (request.args.get("ref") or "").strip()
    if not _RE_CODIGO_CANHOTO.fullmatch(codigo) or not ref or len(ref) > 100:
        abort(404)
    from nucleo import banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        achado = documentos_email.arquivo(conn, codigo, ref)
    finally:
        conn.close()
    if achado is None:
        abort(404)
    caminho, nome = achado
    return send_file(caminho, as_attachment=True, download_name=nome)


@app.route("/api/pedidos/documentos/enviar", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_documentos_enviar():
    """Manda os documentos guardados dos pedidos pro e-mail informado (envio real)."""
    body, erro = _corpo_json()
    if erro:
        return erro
    itens, erro = _itens_documentos(body)
    if erro:
        return erro
    refs = body.get("refs")
    if refs is not None and (not isinstance(refs, list) or len(refs) > 500
                             or not all(isinstance(r, str) and len(r) <= 100 for r in refs)):
        return jsonify({"erro": "Seleção de documentos inválida."}), 400
    from nucleo import banco as nucleo_banco
    try:
        conn = nucleo_banco.conectar()
        try:
            r = documentos_email.enviar(conn, itens, body.get("emails"), _autor_acao_pedidos(),
                                        _carregar_config().get("email") or {}, refs=refs)
        finally:
            conn.close()
    except documentos_email.ErroDocumentos as e:
        return jsonify({"erro": str(e)}), 400
    except _EnvioBloqueadoHomolog:
        raise
    except Exception:
        logging.getLogger(__name__).exception("envio de documentos pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    return jsonify(r)


@app.route("/pedidos/canhoto/vuupt/<int:checklist_id>.pdf")
@requer_auth(niveis=_NIVEIS_LEITURA_CANHOTO)
def pedidos_canhoto_vuupt(checklist_id):
    """PDF do checklist da Vuupt. O checklist precisa pertencer a um servico done do codigo (senao 404) e o
    cache e por checklist (canhoto_<codigo>_<id>.pdf): nunca grava no canhoto_<codigo>.pdf que o portal,
    o e-mail de entrega e a expedicao leem."""
    codigo = (request.args.get("codigo") or "").strip().lstrip("#").upper()
    if not _RE_CODIGO_CANHOTO.fullmatch(codigo):
        abort(404)
    from notificacao_entregas import vuupt_entregas
    token = _carregar_config().get("vuupt_api", {}).get("token", "")
    try:
        servicos = vuupt_entregas.buscar_por_codigo(token, codigo)
    except Exception:
        logging.getLogger(__name__).exception("canhoto Vuupt: busca de %s falhou", codigo)
        abort(404)
    if checklist_id not in {acoes_pedidos._checklist_id(s) for s in servicos}:
        abort(404)
    caminho = vuupt_entregas.baixar_canhoto_pdf(token, checklist_id, f"{codigo}_{checklist_id}")
    if not caminho:
        abort(404)
    return send_file(caminho, mimetype="application/pdf")


@app.route("/pedidos/canhoto/abrir/<codigo>")
@requer_auth(niveis=_NIVEIS_LEITURA_CANHOTO)
def pedidos_canhoto_abrir(codigo):
    """Link direto pro canhoto do pedido entregue: redireciona pro primeiro que existir (Vuupt, manual,
    app). So procura no clique, pra nao consultar a Vuupt ao montar a lista."""
    codigo = codigo.strip().lstrip("#").upper()
    if not _RE_CODIGO_CANHOTO.fullmatch(codigo):
        abort(404)
    from nucleo import banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        itens = acoes_pedidos.comprovantes(
            codigo, token=_carregar_config().get("vuupt_api", {}).get("token", ""), conn=conn)
    finally:
        conn.close()
    for item in itens:
        if not item["rotulo"].startswith("Foto do insucesso"):
            return redirect(item["url"])
    return f"Nenhum canhoto encontrado para {codigo}.", 404


@app.route("/pedidos/canhoto/manual/<codigo>.pdf")
@requer_auth(niveis=_NIVEIS_LEITURA_CANHOTO)
def pedidos_canhoto_manual(codigo):
    """PDF do canhoto manual. Codigo validado ANTES de montar caminho (vem da URL)."""
    if not _RE_CODIGO_CANHOTO.fullmatch(codigo):
        abort(404)
    from nucleo import canhotos_manuais
    caminho = canhotos_manuais.caminho_canhoto_manual(codigo)
    if not caminho:
        abort(404)
    return send_file(caminho, mimetype="application/pdf")


@app.route("/api/pedidos/acao/checar-dia-fixo", methods=["POST"])
@requer_auth(niveis=acoes_pedidos.NIVEIS_ACAO)
@exige_mesma_origem
def api_pedidos_acao_checar_dia_fixo():
    """Antes de Agendar na tela /pedidos: quais pedidos ficam fora do dia fixo da região. Só lê."""
    body, erro = _corpo_json()
    if erro:
        return erro
    try:
        service_ids = [int(s) for s in body.get("service_ids") or []]
    except (TypeError, ValueError):
        return jsonify({"erro": "service_ids inválidos."}), 400
    try:
        resultado = checar_reagendamento_dia_fixo(service_ids, str(body.get("data") or ""))
    except Exception:
        logging.getLogger(__name__).exception("checar dia fixo pela tela Pedidos falhou")
        return jsonify({"erro": _FALHA_ACAO_PEDIDOS}), 500
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify(resultado)


@app.route("/api/torre/notificar-ocorrencia", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "atendimento"))
@exige_mesma_origem
def api_torre_notificar_ocorrencia():
    """Botão 'Notificar' da fila de ação -- dispara na hora a pergunta
    de reenvio ao remetente pra esse insucesso (as notificações
    automáticas de ocorrência foram desligadas, ver config.yaml:
    notificacoes_automaticas.ativo)."""
    body = request.get_json(force=True)
    try:
        service_id = int(body["service_id"])
        codigo = body["codigo"]
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "service_id/codigo ausente ou inválido."}), 400
    resultado = torre_controle.notificar_ocorrencia_manual(service_id, codigo)
    if not resultado.get("ok"):
        return jsonify({"erro": resultado.get("erro", "Falha ao notificar.")}), 400
    return jsonify(resultado)


@app.route("/api/planejamento/duplicados")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_duplicados_pool():
    """Pedidos do pool com outra copia (original/reentrega), pra janela de aprovacao."""
    try:
        return jsonify({"grupos": verificar_duplicados(_parse_data_param())})
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao verificar duplicados do pool")
        return jsonify({"erro": str(e)}), 500


@app.route("/api/planejamento/pool")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_pool():
    """Busca ao vivo na VUUPT o pool de não alocados + resumo dos
    pedidos agendados (botão 'Atualizar' da tela) -- não mexe nos
    rascunhos/mapa já carregados, pra não perder o estado de edição em
    andamento. O resumo volta já renderizado (mesmo partial
    _resumo_agendados.html do load da página), a tela só troca o
    innerHTML do container. Com ?sincronizar=1 e fonte_pool=nucleo, roda
    antes a sincronização com a Vuupt (Hugo, 24/09); se ela falhar, o pool
    do núcleo é devolvido mesmo assim, com "aviso"."""
    data_alvo = _parse_data_param()
    aviso = None
    if request.args.get("sincronizar") == "1":
        try:
            sincronizar_pool_agora()
        except Exception as e:
            logging.getLogger(__name__).warning(f"Sincronização do pool antes de atualizar falhou: {e}")
            aviso = f"Não consegui sincronizar com a Vuupt agora ({e}); mostrando o pool do núcleo como está."
    try:
        resultado = buscar_pool_e_agendados(data_alvo)
    except Exception as e:
        return jsonify({"erro": str(e)}), 500
    return jsonify({
        "pool": resultado["pool"],
        "em_rota_de_outro_dia": resultado.get("em_rota_de_outro_dia", []),
        "pool_retiradas": resultado.get("pool_retiradas", []),
        "retrato_stokki_em": resultado.get("retrato_stokki_em"),
        # {codigo base: "Em separação"...} pras paradas já em rota (o selo da rota, Hugo 09/11): o
        # pool já volta anotado, as rotas da tela são atualizadas pelo front com isto.
        "situacoes_stokki": {c: SITUACAO_STOKKI_NAO_PRONTA[st]
                             for c, st in (resultado.get("retrato_stokki") or {}).items()
                             if st in SITUACAO_STOKKI_NAO_PRONTA},
        "resumo_html": render_template("_resumo_agendados.html", resumo_agendados=resultado["resumo_agendados"]),
        "aviso": aviso,
    })


@app.route("/api/planejamento/trajeto", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
@exige_mesma_origem
def api_trajeto():
    """Desenho + km de condução de uma sequência de pontos (base, paradas..., ponto final),
    com cache por assinatura em dados.db (trajeto_painel). Substitui o DirectionsService do
    navegador, cobrado por chamada. Sem trajeto -> {"pontos": null} e a tela cai pra linha reta."""
    from trajeto_painel import trajeto as _trajeto
    body = request.get_json(silent=True) or {}
    try:
        pontos = [(float(p[0]), float(p[1])) for p in body.get("pontos", [])]
    except (TypeError, ValueError, IndexError):
        return jsonify({"erro": "pontos inválidos"}), 400
    chave = _carregar_config().get("google_maps", {}).get("api_key", "")
    resultado = _trajeto(pontos, chave)
    if not resultado:
        return jsonify({"pontos": None, "km": None})
    return jsonify(resultado)


@app.route("/api/planejamento/sem-rota-hoje")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_planejamento_sem_rota_hoje():
    """Número "Sem rota" de HOJE (mesmo cálculo da torre) pro chip do
    planejamento -- carregado async pelo template pra não segurar o
    load da página numa consulta ao vivo à VUUPT."""
    try:
        return jsonify(torre_controle.contar_sem_rota(date.today()))
    except _EnvioBloqueadoHomolog:
        raise  # homologacao: o handler do flask_homolog responde 503 amigavel
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao contar sem rota de hoje")
        return jsonify({"erro": str(e)}), 500


@app.route("/api/planejamento/romaneio/<int:rascunho_id>")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_romaneio(rascunho_id):
    """Gera (sempre fresco, reflete o estado atual do rascunho) e serve
    o PDF de romaneio -- botão 'Imprimir rota', mesmo motor de
    roteirizacao/gerar_pdf_romaneios.py (capa + NFs + boletos +
    canhoteira) aplicado direto sobre o rascunho local.

    ?baixar=1 (botão 'Salvar rotas em PDF', 17/08: PDF pra mandar por
    WhatsApp) força o download em vez de abrir inline no navegador."""
    try:
        caminho = gerar_romaneio_pdf(rascunho_id)
    except ValueError as e:
        return str(e), 404
    except Exception as e:
        logging.getLogger(__name__).exception(f"Falha ao gerar romaneio do rascunho {rascunho_id}")
        return f"Falha ao gerar romaneio: {e}", 500
    baixar = request.args.get("baixar") == "1"
    nome_arquivo = caminho.name
    if baixar:
        rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
        if rascunho:
            motorista = rascunho.get("motorista_nome") or "sem motorista"
            nome_arquivo = f"Romaneio - {rascunho['nome']} - {motorista}.pdf"
    return send_file(caminho, mimetype="application/pdf", download_name=nome_arquivo, as_attachment=baixar)


@app.route("/api/planejamento/carregar-documentos", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_carregar_documentos():
    """Busca NF/boleto na hora (e-mail + Stokki) pros pedidos do
    rascunho, escopado só a ele -- chamado antes de abrir o romaneio
    (botão 'Imprimir rota'), porque o job agendado de documentos só
    roda às 18h. Pode levar até ~1 min (abre navegador pra cada pedido
    na Stokki)."""
    body = request.get_json(force=True)
    try:
        rascunho_id = body["rascunho_id"]
        contadores = carregar_documentos_do_rascunho(rascunho_id)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception(f"Falha ao carregar documentos do rascunho {body.get('rascunho_id')}")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, "contadores": contadores})


def _rascunho_ou_404(rascunho_id):
    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
    if not rascunho:
        return None
    return rascunho


@app.route("/api/planejamento/mover-parada", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_mover_parada():
    body = request.get_json(force=True)
    try:
        rascunhos_rota.mover_parada(
            body["service_id"], body["rascunho_origem_id"],
            body["rascunho_destino_id"], body["nova_ordem"],
        )
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({
        "ok": True,
        "rascunho_origem": _rascunho_ou_404(body["rascunho_origem_id"]),
        "rascunho_destino": _rascunho_ou_404(body["rascunho_destino_id"]),
    })


@app.route("/api/planejamento/reordenar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_reordenar():
    """Rota ENVIADA (09/12): a ordem nova vai pra Vuupt antes de gravar; parada que o
    motorista ja iniciou ou finalizou nao muda de posicao (rascunhos_rota.reordenar_rota_enviada)."""
    body = request.get_json(force=True)
    try:
        aviso = None
        rascunho = rascunhos_rota.buscar_rascunho(body["rascunho_id"])
        if rascunho and rascunho["status"] == rascunhos_rota.STATUS_ENVIADO:
            aviso = rascunhos_rota.reordenar_rota_enviada(
                body["rascunho_id"], body["ordem_service_ids"],
                _carregar_config().get("vuupt_api", {}).get("token", ""), session.get("usuario", "")).get("aviso")
        else:
            rascunhos_rota.reordenar_paradas(body["rascunho_id"], body["ordem_service_ids"])
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400
    resposta = {"ok": True, "rascunho": _rascunho_ou_404(body["rascunho_id"])}
    if aviso:
        resposta["aviso"] = aviso
    return jsonify(resposta)


@app.route("/api/planejamento/inverter-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_inverter_rota():
    """Botão "Inverter rota" do card -- gira a ordem de execução das
    paradas de trás pra frente (Hugo, 17/08)."""
    body = request.get_json(force=True)
    try:
        rascunhos_rota.inverter_ordem(body["rascunho_id"])
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(body["rascunho_id"])})


@app.route("/api/planejamento/mover-paradas", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_mover_paradas():
    """Seleção múltipla de paradas (de uma ou mais rotas) pra mover
    tudo de uma vez pro mesmo rascunho destino -- botão "Mover
    selecionados" da tela (Hugo, 17/08). Cada item de `itens` já vem
    com a rota de origem (mesmo formato de mover-parada, só que em
    lote)."""
    body = request.get_json(force=True)
    try:
        itens = body["itens"]
        rascunho_destino_id = body["rascunho_destino_id"]
        if not itens:
            return jsonify({"erro": "Nenhuma parada selecionada."}), 400
        movidas = rascunhos_rota.mover_paradas(itens, rascunho_destino_id)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    origens_afetadas = sorted({int(item["rascunho_origem_id"]) for item in itens} - {int(rascunho_destino_id)})
    return jsonify({
        "ok": True, "movidas": movidas,
        "rascunho_destino": _rascunho_ou_404(rascunho_destino_id),
        "rascunhos_origem": [_rascunho_ou_404(rid) for rid in origens_afetadas],
    })


@app.route("/api/planejamento/fundir-rotas", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_fundir_rotas():
    """Funde um rascunho no outro -- botão "Fundir com" do card (Hugo,
    17/08): todas as paradas da rota ORIGEM passam pra rota DESTINO e
    a ORIGEM vira DESCARTADO."""
    body = request.get_json(force=True)
    try:
        resultado = rascunhos_rota.fundir_rascunhos(body["rascunho_origem_id"], body["rascunho_destino_id"])
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(body["rascunho_destino_id"]), **resultado})


@app.route("/api/planejamento/remover-parada", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_remover_parada():
    """Rota ENVIADA (editar rota enviada, 10/11): exige `motivo` (expedicao.MOTIVOS_EXCLUSAO),
    tira o pedido na Vuupt pela regra de status ao vivo e, com a rota iniciada, marca
    Retornando (ver rascunhos_rota.remover_de_rota_enviada)."""
    body = request.get_json(force=True)
    try:
        rascunho_id = int(body["rascunho_id"])
        service_id = int(body["service_id"])
        rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
        if rascunho and rascunho["status"] == rascunhos_rota.STATUS_ENVIADO:
            resultado = rascunhos_rota.remover_de_rota_enviada(
                rascunho_id, service_id, body.get("motivo"), (body.get("observacao") or "").strip(),
                _carregar_config().get("vuupt_api", {}).get("token", ""), session.get("usuario", ""))
        else:
            resultado = {"parada_removida": rascunhos_rota.remover_parada(rascunho_id, service_id)}
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({**resultado, "ok": True, "rascunho": _rascunho_ou_404(rascunho_id)})


@app.route("/api/planejamento/adicionar-parada", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_adicionar_parada():
    """Rota ENVIADA (10/11): inclui o pedido na Vuupt antes de gravar
    (rascunhos_rota.adicionar_em_rota_enviada)."""
    body = request.get_json(force=True)
    try:
        rascunho_id = int(body["rascunho_id"])
        parada = {**body["parada"], "service_id": int(body["parada"]["service_id"])}
        rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
        if rascunho and rascunho["status"] == rascunhos_rota.STATUS_ENVIADO:
            rascunhos_rota.adicionar_em_rota_enviada(
                rascunho_id, parada, _carregar_config().get("vuupt_api", {}).get("token", ""),
                session.get("usuario", ""))
        else:
            rascunhos_rota.adicionar_parada(rascunho_id, parada, body.get("ordem"))
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(rascunho_id)})


@app.route("/api/planejamento/trocar-motorista", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_trocar_motorista():
    """Rota ENVIADA (10/11): a troca vai pra Vuupt antes de gravar; rota iniciada só troca
    o carro. Ids viram int (edicao_rota compara agent_id com ==)."""
    body = request.get_json(force=True)
    try:
        rascunho_id = int(body["rascunho_id"])
        agent_id = int(body["agent_id"]) if body.get("agent_id") not in (None, "") else None
        vehicle_id = int(body["vehicle_id"]) if body.get("vehicle_id") not in (None, "") else None
        rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
        enviado = bool(rascunho and rascunho["status"] == rascunhos_rota.STATUS_ENVIADO)
        config = _carregar_config() if enviado else {}
        # ENVIADO: motorista de verdade sem carro recusa (planejamento.trava_sem_carro) ou só avisa
        resultado = rascunhos_rota.trocar_motorista(
            rascunho_id, agent_id, vehicle_id, body.get("motorista_nome"),
            token=config.get("vuupt_api", {}).get("token", "") if enviado else None,
            placas=placas_veiculos_vuupt(config) if enviado else None,
            trava_sem_carro=veiculos_regras.trava_sem_carro_ligada(config))
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400
    resposta = {"ok": True, "rascunho": _rascunho_ou_404(rascunho_id)}
    if resultado.get("aviso"):
        resposta["aviso"] = resultado["aviso"]
    return jsonify(resposta)


def _oferta_rota_enviada(acao):
    """Botoes de oferta do card da rota enviada (Hugo, 21/11). `acao(ofertas, conn, rota, rascunho,
    config, usuario)` devolve o dict da resposta; ValueError vira 400 com o texto."""
    from nucleo import banco as nucleo_banco, ofertas_rota_enviada as ofertas
    try:
        rascunho = rascunhos_rota.buscar_rascunho(int(request.get_json(force=True)["rascunho_id"]))
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    if not rascunho or rascunho["status"] != rascunhos_rota.STATUS_ENVIADO:
        return jsonify({"erro": "Rota enviada não encontrada."}), 404
    config = _carregar_config()
    conn = nucleo_banco.conectar()
    try:
        rota = ofertas.rota_do_rascunho(conn, rascunho["id"])
        if rota is None:
            return jsonify({"erro": "A rota ainda não chegou ao sistema dos motoristas. Tente de novo em 1 minuto."}), 404
        try:
            resultado = acao(ofertas, conn, rota, rascunho, config, session.get("usuario") or g.nivel_acesso)
        except ValueError as e:
            return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    if not resultado.get("ok"):
        return jsonify({"erro": resultado.get("erro") or "Não foi possível."}), 400
    return jsonify(resultado)


@app.route("/api/planejamento/ofertar-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_ofertar_rota():
    """ "Ofertar para motoristas": abre a rota enviada pros outros motoristas (aviso no grupo
    Rotas FRESHLOG na rodada seguinte do timer, depois mensagem particular em etapas)."""
    def acao(ofertas, conn, rota, rascunho, config, usuario):
        if not ofertas.config_ofertas(config)["ativo"]:
            raise ValueError("Divulgação de rotas desligada (api_motorista.rota_sem_aceite.ativo). Ligue na tela Liberações.")
        publicar_em = None
        hora = str((request.get_json(force=True) or {}).get("hora") or "").strip()
        if hora:        # "HH:MM", hoje, horario local do servidor (America/Sao_Paulo)
            try:
                h, m = hora.split(":")
                publicar_em = datetime.now().replace(hour=int(h), minute=int(m), second=0, microsecond=0)
            except ValueError:
                raise ValueError("Horário inválido. Use HH:MM, por exemplo 18:30.")
            if publicar_em <= datetime.now():
                raise ValueError(f"{hora} de hoje já passou. Deixe o horário em branco pra ofertar agora.")
        return ofertas.ofertar_pela_equipe(conn, rota["id"], usuario, config.get("google_maps", {}).get("api_key", ""),
                                           publicar_em=publicar_em)
    return _oferta_rota_enviada(acao)


@app.route("/api/planejamento/retirar-oferta", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_retirar_oferta():
    """ "Retirar oferta": so a oferta da equipe que ninguem pegou; nao reabre."""
    return _oferta_rota_enviada(lambda ofertas, conn, rota, rascunho, config, usuario:
                                ofertas.retirar_pela_equipe(conn, rota["id"], usuario))


@app.route("/api/planejamento/confirmar-escolha", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_confirmar_escolha():
    """ "Confirmar motorista": troca motorista e carro na Vuupt (mesma troca do card) e, so depois
    do ok dela, passa a rota pra quem pegou no app e fecha a oferta. Vuupt recusou = nada muda."""
    def acao(ofertas, conn, rota, rascunho, config, usuario):
        def trocar(escolha):
            return rascunhos_rota.trocar_motorista(
                rascunho["id"], escolha["agent_id"], escolha["vehicle_id"], escolha["nome"],
                token=config.get("vuupt_api", {}).get("token", ""), placas=placas_veiculos_vuupt(config),
                trava_sem_carro=veiculos_regras.trava_sem_carro_ligada(config))
        return ofertas.confirmar_escolha(conn, rota["id"], usuario, trocar)
    return _oferta_rota_enviada(acao)


@app.route("/api/planejamento/recusar-escolha", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_recusar_escolha():
    """ "Recusar": a rota volta pra oferta e quem foi recusado deixa de ve-la."""
    return _oferta_rota_enviada(lambda ofertas, conn, rota, rascunho, config, usuario:
                                ofertas.recusar_escolha(conn, rota["id"], usuario))


@app.route("/api/planejamento/lalamove-veiculo", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_lalamove_veiculo():
    """Seletor de veículo Lalamove no card (Hugo, 29/08) -- ver
    lalamove_integracao.py e config.yaml lalamove.veiculos."""
    body = request.get_json(force=True)
    try:
        rascunhos_rota.definir_lalamove_veiculo(body["rascunho_id"], body.get("codigo"),
                                                special_requests=body.get("special_requests"))
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(body["rascunho_id"])})


@app.route("/api/planejamento/lalamove-horario", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_lalamove_horario():
    """Campo "Lançar às" da caixa Lalamove do card (Hugo, 03/09): horário
    HH:MM do dia da rota em que o timer nucleo/lancar_lalamove_programados.py
    cria a corrida IMEDIATA (sem o agendamento da Lalamove). horario
    vazio/null limpa a programação."""
    body = request.get_json(force=True)
    try:
        lancar_em = rascunhos_rota.definir_lalamove_horario(body["rascunho_id"], body.get("horario"))
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "lancar_em": lancar_em, "rascunho": _rascunho_ou_404(body["rascunho_id"])})


@app.route("/api/planejamento/lalamove-lancar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_lalamove_lancar():
    """Botão "Lançar na Lalamove" do card (Hugo, 30/08): cria a corrida
    na Lalamove pra rota do motorista virtual JÁ ENVIADA à VUUPT --
    separado do "Confirmar e enviar" (ver rascunhos_rota.lancar_lalamove)."""
    body = request.get_json(force=True)
    try:
        rascunho_id = int(body["rascunho_id"])
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    token = _carregar_config().get("vuupt_api", {}).get("token", "")
    resultado = rascunhos_rota.lancar_lalamove(rascunho_id, token)
    if not resultado.get("ok"):
        return jsonify({"erro": resultado.get("erro") or "Falha ao lançar na Lalamove."}), 400
    return jsonify({"ok": True, "resultado": resultado})


@app.route("/api/planejamento/renomear-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_renomear_rota():
    body = request.get_json(force=True)
    try:
        rascunhos_rota.renomear_rascunho(body["rascunho_id"], body["nome"])
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(body["rascunho_id"])})


@app.route("/api/planejamento/avisar-escala", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_avisar_escala():
    """Botão "Avisar motoristas" (Hugo, 09/12): informativo por WhatsApp no privado de cada
    motorista com rota na data e, desde 14/12, de quem confirmou presença e ficou sem rota.
    Destino travado por escala_motoristas.forcar_destino_whatsapp."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        resultado = avisar_escala_motoristas(data_alvo)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao avisar a escala dos motoristas")
        return jsonify({"erro": f"{type(e).__name__}: {e}"}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/alocar-motoristas", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_alocar_motoristas():
    """Roda a alocação equitativa de motoristas (mesma do criador de
    rotas) nos rascunhos do lote ativo que ainda estão sem motorista --
    botão "Alocar motoristas" da tela (Hugo, 13/08). Rascunho com
    motorista já escolhido (manual ou sugerido) não é alterado."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        resultado = alocar_motoristas_rascunhos(data_alvo)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao alocar motoristas nos rascunhos")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/alocar-confirmados", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_alocar_confirmados():
    """Botão "Alocar confirmados" (Hugo, 14/12): mesma alocação do
    "Alocar motoristas", mas só com quem confirmou presença na data
    (disponibilidade_motoristas) -- ver alocar_motoristas_rascunhos."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        resultado = alocar_motoristas_rascunhos(data_alvo, so_confirmados=True)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao alocar os motoristas confirmados nos rascunhos")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/desalocar-motoristas", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_desalocar_motoristas():
    """Limpa o motorista de todo rascunho (ainda não enviado) do lote
    ativo -- botão "Desalocar motoristas" da tela, oposto do "Alocar
    motoristas" (Hugo, 15/08)."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        resultado = desalocar_motoristas_rascunhos(data_alvo)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao desalocar motoristas dos rascunhos")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/publicar-oferta", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_publicar_oferta():
    """Botão "Publicar para motoristas" de um card (Hugo, 22/08):
    publica o rascunho no marketplace de escolha aberta e já dispara o
    aviso (Chatwoot/e-mail automático + texto copiar/colar) pros
    motoristas elegíveis."""
    body = request.get_json(force=True)
    try:
        rascunho_id = body["rascunho_id"]
    except KeyError as e:
        return jsonify({"erro": str(e)}), 400

    resultado = publicar_oferta_rascunho(rascunho_id)
    if not resultado["ok"]:
        return jsonify(resultado)

    rascunho = _rascunho_ou_404(rascunho_id)
    config = _carregar_config()
    push_ofertas_vps(config.get("confirmacao_rotas", {}))
    aviso = notificar_oferta_motoristas(
        resultado["elegiveis"], date.fromisoformat(rascunho["data_alvo"]), config,
    )
    return jsonify({
        "ok": True, "rascunho": rascunho, "resumo": resultado["resumo"],
        "elegiveis": [{"agent_id": m.agent_id, "nome": m.nome} for m in resultado["elegiveis"]],
        "aviso": aviso,
    })


@app.route("/api/planejamento/agendar-oferta", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_agendar_oferta():
    """"Publicar para motoristas" com horário (Hugo, 25/11): HH:MM de hoje ou "AAAA-MM-DD HH:MM" / "DD/MM HH:MM"; o timer
    nucleo/publicar_ofertas_agendadas.py publica e avisa quando a hora chega.
    horario vazio cancela o agendamento."""
    body = request.get_json(force=True)
    try:
        quando = rascunhos_rota.agendar_oferta(int(body["rascunho_id"]), body.get("horario"))
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "agendada_em": quando, "rascunho": _rascunho_ou_404(int(body["rascunho_id"]))})


@app.route("/api/planejamento/publicar-ofertas-lote", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_publicar_ofertas_lote():
    """Botão "Publicar pendentes" (Hugo, 22/08): publica de uma vez
    todo rascunho RASCUNHO sem motorista do lote ativo, e avisa (1 vez
    por motorista, não 1 por rota) todo motorista elegível pra pelo
    menos uma das rotas publicadas nesta chamada."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400

    resultado = publicar_ofertas_em_lote(data_alvo)

    config = _carregar_config()
    push_ofertas_vps(config.get("confirmacao_rotas", {}))
    motoristas_por_agent_id = {}
    for item in resultado["publicados"]:
        for m in item["elegiveis"]:
            motoristas_por_agent_id[m.agent_id] = m
    aviso = notificar_oferta_motoristas(list(motoristas_por_agent_id.values()), data_alvo, config)

    return jsonify({
        "ok": True,
        "publicados": [{"rascunho_id": p["rascunho_id"], "nome": p["nome"]} for p in resultado["publicados"]],
        "sem_elegivel": resultado["sem_elegivel"], "ja_tinham": resultado["ja_tinham"],
        "sem_paradas": resultado["sem_paradas"], "aviso": aviso,
    })


@app.route("/api/planejamento/despublicar-oferta", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_despublicar_oferta():
    """Botão "Despublicar" de um card OFERTADA (Hugo, 22/08)."""
    body = request.get_json(force=True)
    try:
        rascunho_id = body["rascunho_id"]
    except KeyError as e:
        return jsonify({"erro": str(e)}), 400

    resultado = despublicar_oferta_rascunho(rascunho_id)
    if not resultado["ok"]:
        return jsonify(resultado)
    push_ofertas_vps(_carregar_config().get("confirmacao_rotas", {}))
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(rascunho_id)})


def _divulgacao_grupos(acao):
    """Janela "Divulgar em grupos" do card da rota OFERTADA (Hugo, 24/12; nucleo/divulgacao_rota.py).
    `acao(divulgacao_rota, conn, config, usuario, body)` devolve o dict da resposta; recusa vira 400 com o motivo."""
    from nucleo import banco as nucleo_banco, divulgacao_rota
    from nucleo.operacao import OperacaoInvalida
    config = _carregar_config()
    if not divulgacao_rota.ligada(config):
        return jsonify({"erro": "Divulgação em grupos desligada (api_motorista.divulgacao_rotas.ativo). Ligue na tela Liberações."}), 400
    body = request.get_json(force=True, silent=True) or {}
    conn = nucleo_banco.conectar()
    try:
        return jsonify({"ok": True, **acao(divulgacao_rota, conn, config, session.get("usuario") or g.nivel_acesso, body)})
    except OperacaoInvalida as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"erro": f"Pedido incompleto: {e}"}), 400
    finally:
        conn.close()


@app.route("/api/planejamento/divulgar-rota/previa", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_divulgar_rota_previa():
    """Mensagem, link, situacao da reserva e os grupos em que o WhatsApp da Fresh Log esta
    (`grupos` None = o gateway nao respondeu; a mensagem ainda pode ser copiada)."""
    def acao(dv, conn, config, usuario, body):
        return {**dv.previa(conn, config, int(body["rascunho_id"])), "grupos": dv.grupos(conn, config)}
    return _divulgacao_grupos(acao)


@app.route("/api/planejamento/divulgar-rota/carro", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_divulgar_rota_carro():
    """Popup "Qual carro divulgar?" (Hugo, 24/12): sem `tipo` so le; com `tipo` grava o carro desta publicacao.
    A mensagem dos grupos e a pagina do link passam a mostrar esse carro e o valor dele."""
    def acao(dv, conn, config, usuario, body):
        rascunho_id = int(body["rascunho_id"])
        if body.get("tipo"):
            dv.definir_carro(conn, rascunho_id, str(body["tipo"]), usuario)
        return dv.carros(conn, rascunho_id)
    return _divulgacao_grupos(acao)


NIVEIS_APROVACOES_DECIDIR = ("total", "operador", "logistica")
NIVEIS_APROVACOES_VER = NIVEIS_APROVACOES_DECIDIR + ("leitura", "atendimento")


@app.route("/aprovacoes")
@requer_auth(niveis=NIVEIS_APROVACOES_VER)
def aprovacoes_oferta():
    """Pagina Aprovacoes (Hugo, 25/12; nucleo/escolha_oferta.py): fila de quem pegou rota ofertada e
    espera a equipe confirmar ou recusar. O aviso do grupo da equipe traz o link com ?rota=<rascunho>.
    Motorista fixo nao entra na fila: e confirmado sozinho pelo timer."""
    return render_template("aprovacoes_oferta.html", pode_decidir=g.nivel_acesso in NIVEIS_APROVACOES_DECIDIR)


@app.route("/api/aprovacoes")
@requer_auth(niveis=NIVEIS_APROVACOES_VER)
def api_aprovacoes():
    from nucleo import banco as nucleo_banco, escolha_oferta
    chave = (_carregar_config().get("google_maps") or {}).get("api_key")
    conn = nucleo_banco.conectar()
    try:
        return jsonify(escolha_oferta.fila_aprovacoes(conn, api_key=chave))
    finally:
        conn.close()


@app.route("/api/aprovacoes/recusar", methods=["POST"])
@requer_auth(niveis=NIVEIS_APROVACOES_DECIDIR)
@exige_mesma_origem
def api_aprovacoes_recusar():
    """Recusar o motorista que pegou a rota: ela volta a ser oferta pros outros, ele sai da lista de
    quem pode pegar e e avisado (push e WhatsApp) pelo timer. Recusa volta com o motivo."""
    from nucleo import banco as nucleo_banco, escolha_oferta
    from nucleo.marketplace_remoto import ClienteMarketplace
    body = request.get_json(force=True, silent=True) or {}
    try:
        rascunho_id = int(body["rascunho_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "Pedido incompleto: rascunho_id"}), 400
    conn = nucleo_banco.conectar()
    try:
        r = escolha_oferta.recusar(conn, rascunho_id, session.get("usuario") or g.nivel_acesso,
                                   marketplace=ClienteMarketplace.do_config(_carregar_config()))
    finally:
        conn.close()
    return jsonify(r) if r["ok"] else (jsonify({"erro": r["erro"]}), 409)


@app.route("/api/planejamento/desfazer-escolha-oferta", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_desfazer_escolha_oferta():
    """ "Desfazer escolha" no card (Hugo, 27/12; nucleo/escolha_oferta.desfazer): tira o motorista que
    pegou a rota pela oferta, pra equipe trocar; o aviso a ele sai pelo timer, em ate 1 minuto."""
    from nucleo import banco as nucleo_banco, escolha_oferta
    from nucleo.marketplace_remoto import ClienteMarketplace
    body = request.get_json(force=True, silent=True) or {}
    try:
        rascunho_id = int(body["rascunho_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "Pedido incompleto: rascunho_id"}), 400
    conn = nucleo_banco.conectar()
    try:
        r = escolha_oferta.desfazer(conn, rascunho_id, session.get("usuario") or g.nivel_acesso,
                                    marketplace=ClienteMarketplace.do_config(_carregar_config()))
    finally:
        conn.close()
    return jsonify(r) if r["ok"] else (jsonify({"erro": r["erro"]}), 409)


@app.route("/api/aprovacoes/confirmar", methods=["POST"])
@app.route("/api/planejamento/confirmar-motorista-oferta", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_confirmar_motorista_oferta():
    """ "Confirmar motorista" no card da rota que um motorista pegou pela oferta (Hugo, 24/12;
    nucleo/escolha_oferta.py): grava a confirmacao. O comunicado de rota confirmada (push e WhatsApp)
    sai pelo timer stokki-divulgacao-rotas, em ate 1 minuto. Recusa volta com o motivo."""
    from nucleo import banco as nucleo_banco, escolha_oferta
    body = request.get_json(force=True, silent=True) or {}
    try:
        rascunho_id = int(body["rascunho_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "Pedido incompleto: rascunho_id"}), 400
    conn = nucleo_banco.conectar()
    try:
        r = escolha_oferta.confirmar(conn, rascunho_id, session.get("usuario") or g.nivel_acesso)
    finally:
        conn.close()
    return jsonify(r) if r["ok"] else (jsonify({"erro": r["erro"]}), 409)


@app.route("/api/aprovacoes/reenviar", methods=["POST"])
@app.route("/api/planejamento/reenviar-comunicado-oferta", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_reenviar_comunicado_oferta():
    """ "Reenviar comunicado" no card (Hugo, 25/12): reabre o canal do comunicado de rota confirmada
    que nao saiu (ex.: telefone errado no cadastro, ja corrigido). O timer manda em ate 1 minuto."""
    from nucleo import banco as nucleo_banco, escolha_oferta
    body = request.get_json(force=True, silent=True) or {}
    try:
        rascunho_id = int(body["rascunho_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "Pedido incompleto: rascunho_id"}), 400
    conn = nucleo_banco.conectar()
    try:
        r = escolha_oferta.reenviar(conn, rascunho_id, session.get("usuario") or g.nivel_acesso)
    finally:
        conn.close()
    return jsonify(r) if r["ok"] else (jsonify({"erro": r["erro"]}), 409)


@app.route("/api/planejamento/divulgar-rota/enviar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_divulgar_rota_enviar():
    """Poe a rota na fila de envio dos grupos marcados; o timer stokki-divulgacao-rotas manda, um por vez."""
    def acao(dv, conn, config, usuario, body):
        grupos = body["grupos"]
        if not isinstance(grupos, list) or not grupos:
            raise ValueError("marque pelo menos um grupo")
        return dv.pedir_envio(conn, config, int(body["rascunho_id"]), grupos, usuario)
    return _divulgacao_grupos(acao)


@app.route("/api/planejamento/divulgar-rota/grupo", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_divulgar_rota_grupo():
    """Marca (ou desmarca) um grupo do WhatsApp como grupo de motoristas."""
    def acao(dv, conn, config, usuario, body):
        dv.marcar_grupo(conn, str(body["grupo_id"]), str(body.get("nome") or ""), bool(body["ativo"]), usuario, tipo=body.get("tipo"))
        return {}
    return _divulgacao_grupos(acao)


@app.route("/api/planejamento/divulgar-rota/liberar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_divulgar_rota_liberar():
    """Solta a reserva que esta valendo (do link ou de cadastro novo); a fila anda na rodada seguinte."""
    def acao(dv, conn, config, usuario, body):
        return {"liberada": dv.liberar_pela_equipe(conn, int(body["rascunho_id"]), usuario)}
    return _divulgacao_grupos(acao)


@app.route("/api/planejamento/despublicar-ofertas-lote", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_despublicar_ofertas_lote():
    """Botão "Cancelar publicações" (Hugo, 23/08): despublica de uma vez
    toda rota OFERTADA do lote ativo."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400

    resultado = despublicar_ofertas_em_lote(data_alvo)
    push_ofertas_vps(_carregar_config().get("confirmacao_rotas", {}))
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/disponibilidade-motoristas", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_salvar_disponibilidade_motoristas():
    """Tela "Disponibilidade de motoristas" (Hugo, 16/08): grava o
    snapshot dos checkboxes marcados/desmarcados pro dia -- fonte que
    "Alocar motoristas" (e os jobs agendados) sempre respeitam."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        resultado = salvar_disponibilidade_dia(data_alvo, body.get("ajustes") or {})
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao salvar disponibilidade de motoristas")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/disponibilidade-motoristas/periodo", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_marcar_disponibilidade_periodo():
    """Mini-formulário "Marcar período" da tela de disponibilidade --
    lança férias/atestado de um motorista em várias datas de uma vez."""
    body = request.get_json(force=True)
    try:
        agent_id = int(body["agent_id"])
        data_inicio = datetime.strptime(body["data_inicio"], "%Y-%m-%d").date()
        data_fim = datetime.strptime(body["data_fim"], "%Y-%m-%d").date()
        disponivel = bool(body.get("disponivel"))
        motivo = (body.get("motivo") or "").strip() or None
        resultado = marcar_disponibilidade_periodo(agent_id, data_inicio, data_fim, disponivel, motivo)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao marcar disponibilidade por período")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/disponibilidade-motoristas/limpar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_limpar_disponibilidade_motoristas():
    """Botão "Redefinir" de uma linha da tela de disponibilidade --
    volta o motorista pro padrão semanal (DIAS_DISPONIVEIS) naquele dia."""
    body = request.get_json(force=True)
    try:
        agent_id = int(body["agent_id"])
        data_alvo = datetime.strptime(body["data"], "%Y-%m-%d").date()
        resultado = limpar_disponibilidade_dia(agent_id, data_alvo)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao limpar ajuste de disponibilidade")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/motoristas")
@requer_auth(niveis=("total", "operador", "logistica", "leitura"))
def motoristas():
    """Tela "Motoristas" (Hugo, 16/08): lista quem está em
    BD_MOTORISTAS.xlsx e, pra quem tem login total, o cadastro de
    motorista novo (regras/cadastro_motoristas.py)."""
    try:
        dados = dados_pagina_motoristas()
        erro = None
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar dados da tela de motoristas")
        dados = None
        erro = str(e)
    aba = "adesao" if request.args.get("aba") == "adesao" else "cadastro"
    adesao = {}
    if aba == "adesao":
        # Adesao dos motoristas ao app novo e leva de cada um (23/11, saida da Vuupt); so leitura
        import adesao_motoristas as _adesao
        linhas = _adesao.listar()
        adesao = dict(linhas=linhas, resumo=_adesao.resumo(linhas), levas=_adesao.resumo_levas(linhas),
                      dias=_adesao.DIAS_RECENTE, versao_alvo=".".join(map(str, _adesao.VERSAO_ALVO)),
                      pode_pin=g.nivel_acesso == "total",   # mesma trava da rota resetar-pin
                      gerado_em=datetime.now().strftime("%d/%m %H:%M"))
    return render_template("motoristas.html", dados=dados, erro=erro, pode_editar=g.nivel_acesso in ("total", "operador", "logistica"),
                           pode_aprovar=g.nivel_acesso == "total", aba=aba, **adesao)


@app.route("/veiculos")
@requer_auth(niveis=("total", "operador", "logistica", "leitura"))
def veiculos():
    """Tela "Veículos" (Hugo, 10/12): carros da Vuupt com o motorista de cada um,
    busca e filtros no navegador. Só leitura; lista da Vuupt com cache de 10 min."""
    from motoristas import dados_pagina_veiculos
    linhas, erro = [], None
    try:
        from planejamento_rotas import listar_veiculos_vuupt
        linhas = dados_pagina_veiculos(listar_veiculos_vuupt(_carregar_config()), dados_pagina_motoristas()["motoristas"])
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao montar a tela de veiculos")
        erro = str(e)
    return render_template("veiculos.html", linhas=linhas, erro=erro, hoje=date.today().strftime("%d/%m"))


# ── Auto-cadastro pelo app (Hugo, 08/10): aprovação só do nível total ────────
def _cadastro_conn():
    from nucleo import banco as nucleo_banco
    return nucleo_banco.conectar()


@app.route("/api/motoristas/cadastros/<int:cadastro_id>/documento/<tipo>")
@requer_auth(niveis=("total",))
def api_cadastro_documento(cadastro_id, tipo):
    from nucleo import cadastro_motorista as cad
    conn = _cadastro_conn()
    try:
        p = cad.caminho_documento(conn, cadastro_id, tipo)
    finally:
        conn.close()
    if not p:
        abort(404)
    return send_file(p, max_age=0)


@app.route("/api/motoristas/cadastros/<int:cadastro_id>/aprovar", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_cadastro_aprovar(cadastro_id):
    """Linha na BD_MOTORISTAS (precisa do agente Vuupt criado à mão) +
    login no app com PIN provisório. Devolve o PIN pra mandar ao motorista."""
    from nucleo import cadastro_motorista as cad
    body = request.get_json(force=True) or {}
    conn = _cadastro_conn()
    try:
        r = cad.aprovar(conn, cadastro_id, _carregar_config(), agent_id=body.get("agent_id"),
                        zonas=body.get("zonas"), dias=body.get("dias"), tipo_veiculo=body.get("tipo_veiculo"),
                        aceita_viagens=bool(body.get("aceita_viagens")), revisado_por=session.get("usuario") or g.nivel_acesso,
                        dono_veiculo=body.get("dono_veiculo"))
    except cad.CadastroInvalido as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except PermissionError as e:
        return jsonify({"erro": str(e)}), 409
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao aprovar cadastro de motorista")
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
    return jsonify({"ok": True, **r})


def _executar_cadastro_link(cadastro_id, acao, exige_ativo=False):
    """Roda `acao(conn, config)` (resolver/tentar/desfazer do cadastro pelo link) e devolve o JSON.
    `exige_ativo`: o que pode criar agente na Vuupt para com cadastro_motorista_link.ativo desligado."""
    from nucleo import cadastro_motorista as cad, cadastro_motorista_link as link
    conn = _cadastro_conn()
    try:
        c = cad.buscar_cadastro(conn, cadastro_id)
        if not c or c.get("origem") != cad.ORIGEM_LINK:
            return jsonify({"erro": "Cadastro não encontrado."}), 404
        config = _carregar_config()
        if exige_ativo and not link.link_ativo(config):
            return jsonify({"erro": "Cadastro pelo link desligado. Ligue na tela Liberações."}), 409
        return jsonify({"ok": True, "resultado": acao(conn, config)})
    except cad.CadastroInvalido as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    except Exception:
        logging.getLogger(__name__).exception("Falha no cadastro de motorista pelo link #%s", cadastro_id)
        return jsonify({"erro": "Erro interno."}), 500
    finally:
        conn.close()


@app.route("/api/motoristas/cadastros-link/<int:cadastro_id>/resolver", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_cadastro_link_resolver(cadastro_id):
    """Telefone/placa/e-mail que já é de um agente da Vuupt: usar esse agente
    ({"usar_agent_id": N}) ou criar um novo ({"usar_agent_id": null})."""
    from nucleo import cadastro_motorista_link as link
    body = request.get_json(force=True, silent=True) or {}
    usar = body.get("usar_agent_id")
    if usar is not None:
        try:
            usar = int(usar)
        except (TypeError, ValueError):
            return jsonify({"erro": "usar_agent_id inválido."}), 400
    usuario = session.get("usuario") or g.nivel_acesso
    return _executar_cadastro_link(
        cadastro_id, lambda conn, config: link.resolver_conflito(conn, config, cadastro_id, usar, usuario),
        exige_ativo=True)


@app.route("/api/motoristas/cadastros-link/<int:cadastro_id>/tentar", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_cadastro_link_tentar(cadastro_id):
    from nucleo import cadastro_motorista_link as link
    # forcar: o botão destrava cadastro com as tentativas esgotadas
    return _executar_cadastro_link(cadastro_id, lambda conn, config: link.processar(conn, config, cadastro_id, forcar=True),
                                   exige_ativo=True)


@app.route("/api/motoristas/cadastros-link/<int:cadastro_id>/agente/<int:agent_id>")
@requer_auth(niveis=("total",))
def api_cadastro_link_agente(cadastro_id, agent_id):
    """Nome e telefone do agente da Vuupt pra confirmar o "usar este agente"."""
    from nucleo import cadastro_motorista as cad, cadastro_motorista_link as link
    conn = _cadastro_conn()
    try:
        c = cad.buscar_cadastro(conn, cadastro_id)
    finally:
        conn.close()
    if not c or c.get("origem") != cad.ORIGEM_LINK:
        return jsonify({"erro": "Cadastro não encontrado."}), 404
    try:
        a = link.agente_da_vuupt(_carregar_config(), agent_id)
    except Exception:
        logging.getLogger(__name__).exception("Falha ao consultar o agente %s na Vuupt", agent_id)
        return jsonify({"erro": "Erro interno."}), 500
    if not a:
        return jsonify({"erro": f"Agente {agent_id} não existe na Vuupt (ou foi apagado)."}), 404
    return jsonify({"nome": a["nome"], "telefone": a["telefone"]})


@app.route("/api/motoristas/cadastros-link/<int:cadastro_id>/desfazer", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_cadastro_link_desfazer(cadastro_id):
    """Cadastro falso ou de teste: inativa a linha na tabela, libera o CPF e, com
    {"apagar_na_vuupt": true}, apaga o agente e o veículo que este cadastro criou."""
    from nucleo import cadastro_motorista_link as link
    body = request.get_json(force=True, silent=True) or {}
    apagar = bool(body.get("apagar_na_vuupt"))
    usuario = session.get("usuario") or g.nivel_acesso
    return _executar_cadastro_link(cadastro_id, lambda conn, config: link.desfazer_cadastro_link(
        conn, config, cadastro_id, usuario, apagar_na_vuupt=apagar))


@app.route("/api/motoristas/<cpf>/ve-financeiro", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motorista_ve_financeiro(cpf):
    """Chave "Vê financeiro" da tabela (Hugo, 08/10): quem dirige carro de
    outro não vê o extrato no app. Pedágio continua."""
    from nucleo import cadastro_motorista as cad
    body = request.get_json(force=True) or {}
    conn = _cadastro_conn()
    try:
        m = cad.definir_ve_financeiro(conn, cpf, bool(body.get("ve")))
    except cad.CadastroInvalido as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    finally:
        conn.close()
    return jsonify({"ok": True, "cpf": m["cpf"], "ve_financeiro": bool(m["ve_financeiro"])})


@app.route("/api/motoristas/<cpf>/responsavel", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motorista_responsavel(cpf):
    """Dono do carro que decide a disponibilidade deste motorista pelo app (08/12)."""
    from nucleo import cadastro_motorista as cad
    body = request.get_json(force=True) or {}
    try:
        resp = int(body["responsavel_agent_id"]) if body.get("responsavel_agent_id") not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"erro": "responsavel_agent_id inválido."}), 400
    conn = _cadastro_conn()
    try:
        m = cad.definir_responsavel(conn, cpf, resp)
    except cad.CadastroInvalido as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    finally:
        conn.close()
    return jsonify({"ok": True, "cpf": m["cpf"], "responsavel_agent_id": m.get("responsavel_agent_id")})


@app.route("/api/motoristas/cadastros/<int:cadastro_id>/recusar", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_cadastro_recusar(cadastro_id):
    from nucleo import cadastro_motorista as cad
    body = request.get_json(force=True) or {}
    conn = _cadastro_conn()
    try:
        c = cad.recusar(conn, cadastro_id, body.get("motivo") or "", session.get("usuario") or g.nivel_acesso)
    except cad.CadastroInvalido as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    finally:
        conn.close()
    return jsonify({"ok": True, "cadastro": c})


# ── Pre-cadastro de embarcador da Stokki (10/10): aprovação só do nível total ──
@app.route("/api/cadastro-embarcador/<cnpj>/aprovar", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_cadastro_embarcador_aprovar(cnpj):
    """Grava em interno.habilidade o tipo de carga que o cliente informou no
    portal, ou o do corpo ({"habilidade": ...}) se a equipe corrigir."""
    import cadastro_embarcador as cad_emb
    from nucleo import banco as nucleo_banco
    body = request.get_json(silent=True) or {}
    conn = nucleo_banco.conectar()
    try:
        c = cad_emb.aprovar(conn, cnpj, session.get("usuario") or g.nivel_acesso, habilidade=body.get("habilidade"))
    except cad_emb.CadastroInvalido as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    finally:
        conn.close()
    return jsonify({"ok": True, "cadastro": c})


# ── Pedágios dos motoristas (app de motoristas; Hugo, 11/09) ─────────────────
# O motorista informa valor + foto do recibo no app (nucleo_pedagios,
# PENDENTE). Aqui o Hugo aprova (com o valor que vale) ou rejeita; só o
# APROVADO entra no extrato (nucleo/financeiro.py). Lógica em
# nucleo/operacao.py; aqui só HTTP.

# Acompanhamento detalhado das rotas (21/11): tela so de leitura da logistica.
_NIVEIS_ACOMPANHAMENTO = ("total", "operador", "logistica", "leitura", "atendimento")   # os da Torre


def _acompanhamento_ve_despesas() -> bool:
    """Despesas so pra quem abre /financeiro/pedagios: pelo nivel, ou pela
    lista de telas de quem tem acesso personalizado."""
    telas = getattr(g, "telas_liberadas", None)
    if telas is None:
        return g.nivel_acesso in ("total", "operador", "logistica", "leitura")   # niveis de pedagios()
    return acesso_telas.caminho_liberado("/financeiro/pedagios", telas)


def _acompanhamento_data(bruto) -> str:
    try:
        return datetime.strptime(bruto or "", "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return date.today().strftime("%Y-%m-%d")


@app.route("/acompanhamento")
@requer_auth(niveis=_NIVEIS_ACOMPANHAMENTO)
def acompanhamento():
    try:
        chave_mapa = (_carregar_config().get("google_maps") or {}).get("api_key", "")
    except Exception:
        chave_mapa = ""
    # "Documentos por e-mail" usa as rotas da tela Pedidos: so pra quem pode chama-las.
    telas = getattr(g, "telas_liberadas", None)
    pode_documentos = (g.nivel_acesso in acoes_pedidos.NIVEIS_ACAO if telas is None
                       else acesso_telas.caminho_liberado("/api/pedidos/documentos/enviar", telas))
    return render_template("acompanhamento_rotas.html", google_maps_key=chave_mapa, pode_documentos=pode_documentos,
                           data_inicial=_acompanhamento_data(request.args.get("data")))


@app.route("/api/acompanhamento/rotas")
@requer_auth(niveis=_NIVEIS_ACOMPANHAMENTO)
def api_acompanhamento_rotas():
    from nucleo import banco as nucleo_banco
    data_rota = _acompanhamento_data(request.args.get("data"))
    conn = nucleo_banco.conectar()
    try:
        rotas = acompanhamento_rotas.listar_rotas(conn, data_rota)
    finally:
        conn.close()
    return jsonify({"data": data_rota, "atualizado_em": datetime.now().strftime("%H:%M"), "rotas": rotas})


@app.route("/api/acompanhamento/rota/<int:rota_id>")
@requer_auth(niveis=_NIVEIS_ACOMPANHAMENTO)
def api_acompanhamento_rota(rota_id):
    from nucleo import banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        detalhe = acompanhamento_rotas.detalhe_rota(conn, rota_id, com_despesas=_acompanhamento_ve_despesas())
        rota_row = conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (rota_id,)).fetchone()
        pode_reabrir = rota_row is not None and reabrir_rota.pode_reabrir(rota_row)
    finally:
        conn.close()
    if detalhe is None:
        return jsonify({"erro": "Rota não encontrada."}), 404
    detalhe["rota"]["pode_cancelar_finalizacao"] = _acompanhamento_pode_cancelar(rota_id, detalhe["rota"]["status"])
    # Rota ja concluida do nosso app: o mesmo botao vira "Reabrir rota" (painel_agentes/reabrir_rota.py).
    detalhe["rota"]["pode_reabrir"] = g.nivel_acesso in cancelar_finalizacao.NIVEIS and pode_reabrir
    return jsonify(detalhe)


def _acompanhamento_pode_cancelar(rota_id: int, status: str) -> bool:
    """Botao so pra quem pode e com a rota em andamento (nosso app ou app da Vuupt, 24/11)."""
    from nucleo import banco as nucleo_banco
    return g.nivel_acesso in cancelar_finalizacao.NIVEIS and status == nucleo_banco.ROTA_EM_ROTA


@app.route("/api/acompanhamento/parada/<int:parada_id>/cancelar-finalizacao", methods=["POST"])
@requer_auth(niveis=cancelar_finalizacao.NIVEIS)
@exige_mesma_origem
def api_acompanhamento_cancelar_finalizacao(parada_id):
    """Duplica o servico na Vuupt, poe na mesma rota e cria a parada nova pro motorista refazer a baixa."""
    body = request.get_json(silent=True) or {}
    return _cancelar_finalizacao_da_parada(parada_id, str(body.get("motivo") or ""))


def _cancelar_finalizacao_da_parada(parada_id, motivo, origem="ACOMPANHAMENTO"):
    """Corpo comum do cancelar-finalizacao (Acompanhamento, Torre e /pedidos): resposta Flask."""
    body = {"motivo": motivo}
    from nucleo import banco as nucleo_banco
    import edicao_rota
    import fingerprint_duplicacao_insucesso as fp
    usuario = session.get("usuario") or g.nivel_acesso
    try:
        conn = nucleo_banco.conectar()
        try:
            linha = conn.execute("SELECT r.status FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id "
                                 "WHERE p.id = ?", (parada_id,)).fetchone()
            if linha is not None and linha["status"] == nucleo_banco.ROTA_CONCLUIDA:
                # Rota ja fechada: reabre no nucleo, sem Vuupt (painel_agentes/reabrir_rota.py).
                r = reabrir_rota.reabrir_para_refazer(conn, parada_id, usuario, str(body.get("motivo") or ""))
                codigo = r["novo_codigo"]
                reabriu = True
            else:
                reabriu = False
        finally:
            conn.close()
        if reabriu:
            try:
                tratativas.registrar_evento(
                    codigo, origem, "REENVIO_MANUAL",
                    texto=f"Rota reaberta por {usuario}: {str(body.get('motivo') or '').strip()}")
            except Exception:
                logging.getLogger(__name__).exception("tratativa da reabertura de rota nao gravou")
            return jsonify(r)
        token = (_carregar_config().get("vuupt_api") or {}).get("token", "")
        expedir = torre_controle._expedir_pedidos_raiz()

        def _duplicar(vuupt, original):
            novo = expedir.duplicar_servico_por_insucesso(vuupt, original)
            if not novo:
                no_pool = expedir.servico_ja_no_pool(vuupt, original)
                if no_pool:
                    raise cancelar_finalizacao.Recusado(
                        f"Não duplicado: {no_pool.get('code')} já está no pool. Nada foi alterado.")
            return novo

        conn = nucleo_banco.conectar()
        try:
            r = cancelar_finalizacao.cancelar_finalizacao(
                conn, parada_id, usuario, str(body.get("motivo") or ""),
                vuupt=torre_controle.VuuptClient(token),
                duplicar=_duplicar,
                adicionar=lambda route_id, ids: _adicionar_e_avisar(token, route_id, ids),
                ja_duplicado=lambda sid: (fp.buscar_novo_code(sid) or "outro serviço") if fp.ja_duplicado(sid) else None,
                marcar_duplicado=fp.marcar_duplicado)
            codigo = conn.execute("SELECT codigo FROM nucleo_paradas WHERE id = ?", (parada_id,)).fetchone()["codigo"]
        finally:
            conn.close()
    except cancelar_finalizacao.Recusado as e:
        return jsonify({"erro": str(e)}), 400
    except _EnvioBloqueadoHomolog:
        raise
    except Exception:
        logging.getLogger(__name__).exception("cancelar finalizacao pela tela Acompanhamento falhou")
        return jsonify({"erro": "Falha inesperada; o erro ficou no log do painel."}), 500
    try:   # historico do pedido (best-effort: a parada nova ja existe)
        tratativas.registrar_evento(
            codigo, origem, "REENVIO_MANUAL",
            texto=f"Finalização cancelada por {usuario}: {str(body.get('motivo') or '').strip()} → {r['novo_codigo']}")
    except Exception:
        logging.getLogger(__name__).exception("tratativa do cancelamento de finalizacao nao gravou")
    return jsonify(r)


def _cancelar_finalizacao_pelo_servico(origem):
    """Cancelar finalizacao pelo pedido (Torre e /pedidos, Hugo 24/11): JSON {service_id, motivo}.
    Acha a parada mais recente desse servico no nucleo e segue o mesmo caminho da /acompanhamento
    (a parada pode ainda nao estar finalizada no nucleo: o modulo confere a baixa ao vivo na Vuupt)."""
    body = request.get_json(silent=True) or {}
    try:
        service_id = int(body["service_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"erro": "service_id ausente ou inválido."}), 400
    from nucleo import banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        parada = conn.execute(
            "SELECT id FROM nucleo_paradas WHERE service_id = ? AND situacao != ? ORDER BY id DESC LIMIT 1",
            (service_id, nucleo_banco.PARADA_CANCELADA)).fetchone()
    finally:
        conn.close()
    if parada is None:
        return jsonify({"erro": "Esse pedido ainda não apareceu em nenhuma rota do acompanhamento "
                                "(a rota sincroniza em até 30 min). Tente de novo em instantes."}), 400
    return _cancelar_finalizacao_da_parada(parada["id"], str(body.get("motivo") or ""), origem)


@app.route("/api/torre/cancelar-finalizacao", methods=["POST"])
@requer_auth(niveis=cancelar_finalizacao.NIVEIS)
@exige_mesma_origem
def api_torre_cancelar_finalizacao():
    """"Cancelar finalização" do chip da Torre (baixa por engano do motorista)."""
    return _cancelar_finalizacao_pelo_servico("TORRE")


@app.route("/api/pedidos/acao/cancelar-finalizacao", methods=["POST"])
@requer_auth(niveis=cancelar_finalizacao.NIVEIS)
@exige_mesma_origem
def api_pedidos_acao_cancelar_finalizacao():
    """"Cancelar finalização" da tela /pedidos (mesmo corpo e mesma regra da Torre)."""
    return _cancelar_finalizacao_pelo_servico("PEDIDOS")


@app.route("/financeiro/pedagios")
@requer_auth(niveis=("total", "operador", "logistica", "leitura"))
def pedagios():
    from nucleo import banco as nucleo_banco, operacao as nucleo_operacao
    status = (request.args.get("status") or "PENDENTE").upper()
    if status == "TODOS":
        status_filtro = None
    elif status in (nucleo_banco.PEDAGIO_PENDENTE, nucleo_banco.PEDAGIO_APROVADO, nucleo_banco.PEDAGIO_REJEITADO,
                    nucleo_banco.PEDAGIO_CANCELADO, nucleo_banco.PEDAGIO_RECEBENDO):
        status_filtro = status
    else:
        status, status_filtro = "PENDENTE", nucleo_banco.PEDAGIO_PENDENTE

    # Filtros opcionais: período da ROTA (ISO) e motorista (agent_id).
    # Valor inválido é ignorado em vez de quebrar a tela.
    def _data(chave):
        bruto = (request.args.get(chave) or "").strip()
        try:
            return date.fromisoformat(bruto).isoformat() if bruto else None
        except ValueError:
            return None
    data_inicio, data_fim = _data("de"), _data("ate")
    if data_inicio and data_fim and data_fim < data_inicio:
        data_inicio, data_fim = data_fim, data_inicio
    try:
        agent_id = int(request.args.get("motorista") or "") or None
    except ValueError:
        agent_id = None

    conn = nucleo_banco.conectar()
    try:
        itens = nucleo_operacao.listar_pedagios_painel(conn, status_filtro, data_inicio=data_inicio,
                                                       data_fim=data_fim, agent_id=agent_id)
        contagem = nucleo_operacao.contar_pedagios_painel(conn, data_inicio, data_fim, agent_id)
        contagem[nucleo_banco.PEDAGIO_RECEBENDO] = nucleo_operacao.contar_aguardando_fotos(conn, data_inicio, data_fim, agent_id)
        motoristas = nucleo_operacao.motoristas_com_pedagio(conn)
    finally:
        conn.close()
    filtros = {"de": data_inicio or "", "ate": data_fim or "", "motorista": agent_id or ""}
    resumo = {
        "quantidade": len(itens),
        "informado": sum(float(p["valor_informado"] or 0) for p in itens),
        "aprovado": sum(float(p["valor_aprovado"] or 0) for p in itens if p["status"] == nucleo_banco.PEDAGIO_APROVADO),
    }
    return render_template("pedagios.html", itens=itens, status=status, contagem=contagem, motoristas=motoristas,
                           filtros=filtros, resumo=resumo, pode_editar=g.nivel_acesso in ("total", "operador", "logistica"))


@app.route("/financeiro/pedagios/<int:pedagio_id>/foto")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def pedagio_foto(pedagio_id):
    from nucleo import banco as nucleo_banco
    # Despesas somadas (07/12): ?n=<ordem> pede o recibo N do lançamento; sem ele (ou
    # lançamento antigo, sem recibos próprios) vale a foto do próprio lançamento.
    ordem = request.args.get("n", type=int)
    conn = nucleo_banco.conectar()
    try:
        row = conn.execute("SELECT caminho_local FROM nucleo_pedagios WHERE id = ?", (pedagio_id,)).fetchone()
        if row and ordem:
            foto = conn.execute("SELECT caminho_local FROM nucleo_pedagio_fotos WHERE pedagio_id = ? AND ordem = ?",
                                (pedagio_id, ordem)).fetchone()
            if foto and foto["caminho_local"]:
                row = foto
    finally:
        conn.close()
    if not row or not row["caminho_local"]:
        abort(404)
    caminho = Path(row["caminho_local"])
    if not caminho.is_absolute():
        caminho = _RAIZ / caminho
    if not caminho.exists():
        abort(404)
    return send_file(caminho)


@app.route("/api/financeiro/pedagios/<int:pedagio_id>/revisar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
def revisar_pedagio(pedagio_id):
    from nucleo import banco as nucleo_banco, operacao as nucleo_operacao
    from nucleo.operacao import OperacaoInvalida
    body = request.get_json(silent=True) or {}
    valor = body.get("valor_aprovado")
    try:
        valor_f = None if valor in (None, "") else float(str(valor).replace(",", "."))
    except ValueError:
        return jsonify({"erro": "Valor aprovado inválido."}), 400
    conn = nucleo_banco.conectar()
    try:
        resultado = nucleo_operacao.revisar_pedagio(
            conn, pedagio_id, body.get("status", ""), session.get("usuario") or g.nivel_acesso,
            valor_f, (body.get("observacao") or "").strip() or None,
        )
    except OperacaoInvalida as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao revisar pedágio")
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
    return jsonify({"ok": True, "pedagio": resultado})


# ── Pagamentos pontuais: Adiantamento, Descarga e Frete avulso (Hugo, 18/11) ──
# A logística lança, o pedido vai pro grupo FINANCEIRO + LOGÍSTICA, o
# financeiro paga e manda o comprovante, a logística confirma anexando o
# comprovante; Descarga ainda pede o documento. Lógica e trava do envio em
# pagamentos_pontuais.py; aqui só HTTP.

NIVEIS_PAGAMENTOS = ("total", "atendimento", "logistica")


def _usuario_pagamento() -> str:
    return getattr(g, "nome_usuario", "") or session.get("usuario") or g.nivel_acesso


@app.route("/financeiro/pagamentos")
@requer_auth(niveis=NIVEIS_PAGAMENTOS)
def pagamentos():
    pp = pagamentos_pontuais
    situacao = (request.args.get("situacao") or pp.AGUARDANDO_PAGAMENTO).upper()
    if situacao != "TODOS" and situacao not in pp.SITUACOES:
        situacao = pp.AGUARDANDO_PAGAMENTO
    config = _carregar_config()
    conn = pp.conectar()
    try:
        itens = pp.listar(conn, None if situacao == "TODOS" else situacao)
        contagem = pp.contagem(conn)
        motoristas = pp.listar_motoristas(conn)
    finally:
        conn.close()
    for p in itens:
        p["pode_reenviar"] = pp.pode_reenviar(p)
    return render_template("pagamentos_pontuais.html", itens=itens, situacao=situacao, contagem=contagem,
                           motoristas=motoristas, pp=pp, envio_ligado=pp.config_pagamentos(config)["ativo"])


NIVEIS_ESPORADICOS = ("total", "atendimento")    # CPF e PIX dos motoristas: sem logistica


def _periodo_esporadicos() -> tuple[str, str]:
    """de/ate da query (ISO); invalido ou ausente = o ciclo de pagamento de hoje (10-24 / 25-09)."""
    hoje = date.today()
    ciclo = relatorio_esporadicos_mod.ciclo_atual(hoje)

    def _d(chave, padrao):
        try:
            return date.fromisoformat((request.args.get(chave) or "").strip())
        except ValueError:
            return padrao
    de, ate = _d("de", ciclo[0]), _d("ate", ciclo[1])
    if de > ate:
        de, ate = ate, de
    return de.isoformat(), ate.isoformat()


def _quem_esporadicos() -> str:
    q = (request.args.get("quem") or "todos").lower()
    return q if q in relatorio_esporadicos_mod.QUEM else "todos"


def _filtro_esporadicos() -> str:
    f = (request.args.get("filtro") or "pendentes").lower()
    return f if f in relatorio_esporadicos_mod.FILTROS else "pendentes"


NIVEIS_REMESSA = ("total",)       # remessa Itau move dinheiro: so o administrador
PASTA_REMESSAS_ITAU = _RAIZ / "dados" / "remessas_itau"


def _config_itau() -> dict | None:
    """Secao itau_remessa do config.yaml quando `ativo`; None = recurso desligado (a tela nao mostra nada)."""
    try:
        config = _carregar_config()
    except OSError:
        return None
    cfg = config.get("itau_remessa") or {}
    return cfg if chaves_sistema.ligado(config, "itau_remessa.ativo") else None


def _conta_itau_ou_motivo(cfg: dict):
    """(ContaPagadora, None) ou (None, motivo). cnpj/agencia/conta/dac TEM que ser texto entre aspas no YAML:
    sem aspas o YAML apaga zeros a esquerda (agencia: 0156 vira 110, octal) e o arquivo sairia com conta errada."""
    campos = {}
    for k in ("cnpj", "agencia", "conta", "dac"):
        v = cfg.get(k)
        if v is None or v == "":
            return None, f"campo {k} ausente"
        if not isinstance(v, str):
            return None, f'campo {k} deve ficar entre aspas no config.yaml (ex.: {k}: "0156"), senão o YAML apaga zeros à esquerda'
        campos[k] = v.strip()
    nome = cfg.get("nome_empresa")
    if not isinstance(nome, str) or not nome.strip():
        return None, "campo nome_empresa ausente"
    tipo = str(cfg.get("tipo_pagamento") or "20").strip()
    return remessa_itau_mod.ContaPagadora(**campos, nome_empresa=nome.strip(), tipo_pagamento=tipo), None


def _conta_itau(cfg: dict):
    return _conta_itau_ou_motivo(cfg)[0]


def _exige_total_de_verdade() -> None:
    """Remessa move dinheiro: so quem tem nivel total FIXO. Conta com lista personalizada de telas recebe
    nivel total dentro das telas liberadas (acesso_telas), mas nao entra aqui."""
    if g.telas_liberadas is not None or g.nivel_acesso not in NIVEIS_REMESSA:
        abort(403, "A remessa Itaú é só para o nível total.")


def _contexto_itau(rel) -> dict | None:
    """Dados da remessa para a tela: so nivel total e so com itau_remessa.ativo."""
    if g.telas_liberadas is not None or g.nivel_acesso not in NIVEIS_REMESSA:
        return None
    cfg = _config_itau()
    if cfg is None:
        return None
    from regras import feriados
    conta, motivo_conta = _conta_itau_ou_motivo(cfg)
    return {
        "conta_ok": conta is not None,
        "conta_motivo": motivo_conta,
        "data_padrao": feriados.proximo_dia_util(date.today()).isoformat(),
        "elegibilidade": {m["chave"]: remessa_itau_db_mod.elegibilidade(m)[1] for m in rel["motoristas"] if m["pode_pagar"]},
        "remessas": remessa_itau_db_mod.listar_remessas(),
    }


@app.route("/financeiro/esporadicos")
@requer_auth(niveis=NIVEIS_ESPORADICOS)
def relatorio_esporadicos():
    de, ate = _periodo_esporadicos()
    rel = relatorio_esporadicos_mod.gerar(de, ate, _filtro_esporadicos(), quem=_quem_esporadicos())
    return render_template("relatorio_esporadicos.html", rel=rel, fonte_km=relatorio_esporadicos_mod.fonte_km,
                           ciclos=relatorio_esporadicos_mod.ciclos_recentes(date.today()), itau=_contexto_itau(rel))


@app.route("/financeiro/esporadicos.csv")
@requer_auth(niveis=NIVEIS_ESPORADICOS)
def relatorio_esporadicos_csv():
    de, ate = _periodo_esporadicos()
    rel = relatorio_esporadicos_mod.gerar(de, ate, _filtro_esporadicos(), quem=_quem_esporadicos())
    detalhe = request.args.get("tipo") == "detalhe"
    corpo = (relatorio_esporadicos_mod.csv_detalhe if detalhe else relatorio_esporadicos_mod.csv_resumo)(rel)
    nome = f"esporadicos_{'rotas' if detalhe else 'resumo'}_{rel['quem']}_{rel['filtro']}_{de}_a_{ate}.csv"
    # BOM: o Excel pt-BR abre em UTF-8 sem baguncar os acentos
    return Response(chr(0xFEFF) + corpo, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.route("/api/financeiro/esporadicos/pagar", methods=["POST"])
@requer_auth(niveis=NIVEIS_ESPORADICOS)
@exige_mesma_origem
def api_esporadicos_pagar():
    """Marca como pago o que esta pendente de um motorista no periodo. O valor e recalculado aqui."""
    dados = request.get_json(silent=True) or {}
    try:
        de = date.fromisoformat(str(dados.get("de") or "")).isoformat()
        ate = date.fromisoformat(str(dados.get("ate") or "")).isoformat()
    except ValueError:
        return jsonify({"erro": "Periodo invalido."}), 400
    try:
        res = relatorio_esporadicos_mod.marcar_pago(str(dados.get("chave") or ""), de, ate, _usuario_pagamento(),
                                                    str(dados.get("observacao") or ""))
    except relatorio_esporadicos_mod.ErroPagamento as e:
        return jsonify({"erro": str(e)}), 400
    logging.getLogger(__name__).info("esporadicos.pago id=%s rotas=%s por=%s", res["id"], res["rotas"], _usuario_pagamento())
    return jsonify({"ok": True, **res})


@app.route("/api/financeiro/esporadicos/<int:pagamento_id>/desfazer", methods=["POST"])
@requer_auth(niveis=NIVEIS_ESPORADICOS)
@exige_mesma_origem
def api_esporadicos_desfazer(pagamento_id: int):
    try:
        relatorio_esporadicos_mod.desfazer_pago(pagamento_id, _usuario_pagamento())
    except relatorio_esporadicos_mod.ErroPagamento as e:
        return jsonify({"erro": str(e)}), 400
    logging.getLogger(__name__).info("esporadicos.desfeito id=%s por=%s", pagamento_id, _usuario_pagamento())
    return jsonify({"ok": True})


def _itau_conta_ou_resposta():
    """(conta, None) ou (None, resposta). Recurso desligado = 404; config sem todos os dados = 400."""
    _exige_total_de_verdade()
    cfg = _config_itau()
    if cfg is None:
        abort(404)
    conta, motivo = _conta_itau_ou_motivo(cfg)
    if conta is None:
        return None, (jsonify({"erro": f"Configuração itau_remessa incompleta ou inválida no servidor: {motivo}."}), 400)
    return conta, None


def _itau_ligado_ou_404() -> None:
    _exige_total_de_verdade()
    if _config_itau() is None:
        abort(404)


@app.route("/api/financeiro/esporadicos/remessa", methods=["POST"])
@requer_auth(niveis=NIVEIS_REMESSA)
@exige_mesma_origem
def api_remessa_criar():
    conta, erro = _itau_conta_ou_resposta()
    if erro:
        return erro
    dados = request.get_json(silent=True) or {}
    try:
        de = date.fromisoformat(str(dados.get("de") or "")).isoformat()
        ate = date.fromisoformat(str(dados.get("ate") or "")).isoformat()
        data_pagamento = date.fromisoformat(str(dados.get("data_pagamento") or ""))
    except ValueError:
        return jsonify({"erro": "Datas inválidas."}), 400
    chaves = [str(c) for c in (dados.get("chaves") or [])]
    esperados = dados.get("esperados")
    try:
        esperados = {str(k): int(v) for k, v in esperados.items()} if isinstance(esperados, dict) else None
    except (TypeError, ValueError):
        return jsonify({"erro": "Valores esperados inválidos."}), 400
    try:
        res = remessa_itau_db_mod.criar_remessa(chaves, de, ate, data_pagamento, _usuario_pagamento(), conta,
                                                PASTA_REMESSAS_ITAU, esperados=esperados)
    except remessa_itau_db_mod.ErroRemessa as e:
        return jsonify({"erro": str(e)}), 400
    logging.getLogger(__name__).info("remessa_itau.criada id=%s qtd=%s por=%s", res["remessa_id"], res["qtd"], _usuario_pagamento())
    return jsonify({"ok": True, **res, "url": url_for("api_remessa_arquivo", remessa_id=res["remessa_id"])})


@app.route("/financeiro/esporadicos/remessa/<int:remessa_id>/arquivo")
@requer_auth(niveis=NIVEIS_REMESSA)
def api_remessa_arquivo(remessa_id: int):
    _itau_ligado_ou_404()
    try:
        dados = remessa_itau_db_mod.ler_arquivo(remessa_id, PASTA_REMESSAS_ITAU, _usuario_pagamento())
        nome = remessa_itau_db_mod.nome_arquivo(remessa_id)
    except remessa_itau_db_mod.ErroRemessa as e:
        return jsonify({"erro": str(e)}), 404
    logging.getLogger(__name__).info("remessa_itau.baixada id=%s por=%s", remessa_id, _usuario_pagamento())
    return Response(dados, mimetype="text/plain", headers={"Content-Disposition": f'attachment; filename="{nome}"',
                                                           "Cache-Control": "no-store", "Pragma": "no-cache"})


@app.route("/api/financeiro/esporadicos/remessa/<int:remessa_id>/cancelar", methods=["POST"])
@requer_auth(niveis=NIVEIS_REMESSA)
@exige_mesma_origem
def api_remessa_cancelar(remessa_id: int):
    _itau_ligado_ou_404()
    try:
        remessa_itau_db_mod.cancelar_remessa(remessa_id, _usuario_pagamento())
    except remessa_itau_db_mod.ErroRemessa as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/api/financeiro/esporadicos/remessa/<int:remessa_id>/retorno", methods=["POST"])
@requer_auth(niveis=NIVEIS_REMESSA)
@exige_mesma_origem
def api_remessa_retorno(remessa_id: int):
    conta, erro = _itau_conta_ou_resposta()
    if erro:
        return erro
    arquivo = request.files.get("arquivo")
    if arquivo is None or not arquivo.filename:
        return jsonify({"erro": "Envie o arquivo de retorno do Itaú."}), 400
    conteudo = arquivo.read(2 * 1024 * 1024 + 1)
    if len(conteudo) > 2 * 1024 * 1024:
        return jsonify({"erro": "Arquivo grande demais para um retorno (limite 2 MB)."}), 400
    try:
        res = remessa_itau_db_mod.aplicar_retorno(conteudo.decode("latin-1"), remessa_id, _usuario_pagamento(), conta=conta)
    except remessa_itau_db_mod.ErroRemessa as e:
        return jsonify({"erro": str(e)}), 400
    logging.getLogger(__name__).info("remessa_itau.retorno id=%s pagos=%s rejeitados=%s por=%s", remessa_id,
                                     res["pagos"], res["rejeitados"], _usuario_pagamento())
    return jsonify({"ok": True, **res})


@app.route("/api/financeiro/esporadicos/<int:pagamento_id>/confirmar-pago", methods=["POST"])
@requer_auth(niveis=NIVEIS_REMESSA)
@exige_mesma_origem
def api_esporadicos_confirmar_pago(pagamento_id: int):
    _itau_ligado_ou_404()
    try:
        remessa_itau_db_mod.confirmar_pago_manual(pagamento_id, _usuario_pagamento())
    except remessa_itau_db_mod.ErroRemessa as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/api/financeiro/esporadicos/<int:pagamento_id>/rejeitar", methods=["POST"])
@requer_auth(niveis=NIVEIS_REMESSA)
@exige_mesma_origem
def api_esporadicos_rejeitar(pagamento_id: int):
    _itau_ligado_ou_404()
    dados = request.get_json(silent=True) or {}
    try:
        remessa_itau_db_mod.rejeitar_manual(pagamento_id, str(dados.get("motivo") or ""), _usuario_pagamento())
    except remessa_itau_db_mod.ErroRemessa as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True})


def _resposta_pagamento(conn, pagamento_id: int, evento: str | None):
    aviso = pagamentos_pontuais.disparar_aviso(conn, pagamento_id, evento, _carregar_config()) if evento else None
    return jsonify({"ok": True, "id": pagamento_id, "pagamento": pagamentos_pontuais.obter(conn, pagamento_id),
                    "aviso": aviso})


@app.route("/api/financeiro/pagamentos", methods=["POST"])
@requer_auth(niveis=NIVEIS_PAGAMENTOS)
@exige_mesma_origem
def api_lancar_pagamento():
    # JSON ou formulário (o Frete avulso pode vir com anexo)
    dados = request.form.to_dict() if request.form or request.files else (request.get_json(silent=True) or {})
    arquivo = request.files.get("anexo")
    anexo = arquivo.read(pagamentos_pontuais.MAX_ARQUIVO_BYTES + 1) if arquivo else b""
    conn = pagamentos_pontuais.conectar()
    try:
        novo_id = pagamentos_pontuais.lancar(conn, dados, _usuario_pagamento(), anexo)
        return _resposta_pagamento(conn, novo_id, "lancamento")
    except pagamentos_pontuais.ErroPagamento as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/financeiro/pagamentos/<int:pagamento_id>/confirmar", methods=["POST"])
@requer_auth(niveis=NIVEIS_PAGAMENTOS)
@exige_mesma_origem
def api_confirmar_pagamento(pagamento_id):
    arquivo = request.files.get("comprovante")
    conn = pagamentos_pontuais.conectar()
    try:
        pagamentos_pontuais.confirmar(conn, pagamento_id, arquivo.read(pagamentos_pontuais.MAX_ARQUIVO_BYTES + 1) if arquivo else b"", _usuario_pagamento())
        return _resposta_pagamento(conn, pagamento_id, None)
    except pagamentos_pontuais.ErroPagamento as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/financeiro/pagamentos/<int:pagamento_id>/documento", methods=["POST"])
@requer_auth(niveis=NIVEIS_PAGAMENTOS)
@exige_mesma_origem
def api_documento_pagamento(pagamento_id):
    arquivo = request.files.get("documento")
    conn = pagamentos_pontuais.conectar()
    try:
        pagamentos_pontuais.incluir_documento(conn, pagamento_id, arquivo.read(pagamentos_pontuais.MAX_ARQUIVO_BYTES + 1) if arquivo else b"",
                                              _usuario_pagamento())
        return _resposta_pagamento(conn, pagamento_id, "documento")
    except pagamentos_pontuais.ErroPagamento as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/financeiro/pagamentos/<int:pagamento_id>/cancelar", methods=["POST"])
@requer_auth(niveis=NIVEIS_PAGAMENTOS)
@exige_mesma_origem
def api_cancelar_pagamento(pagamento_id):
    conn = pagamentos_pontuais.conectar()
    try:
        pagamentos_pontuais.cancelar(conn, pagamento_id, (request.get_json(silent=True) or {}).get("motivo"),
                                     _usuario_pagamento())
        return _resposta_pagamento(conn, pagamento_id, "cancelamento")
    except pagamentos_pontuais.ErroPagamento as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/financeiro/pagamentos/<int:pagamento_id>/reenviar-aviso", methods=["POST"])
@requer_auth(niveis=NIVEIS_PAGAMENTOS)
@exige_mesma_origem
def api_reenviar_aviso_pagamento(pagamento_id):
    conn = pagamentos_pontuais.conectar()
    try:
        p = pagamentos_pontuais.obter(conn, pagamento_id)
        if not p:
            return jsonify({"erro": "Lançamento não encontrado."}), 404
        if not pagamentos_pontuais.pode_reenviar(p):
            return jsonify({"erro": "Esse aviso não está pendente de reenvio."}), 400
        return _resposta_pagamento(conn, pagamento_id, p["aviso_evento"])
    finally:
        conn.close()


@app.route("/financeiro/pagamentos/<int:pagamento_id>/arquivo/<nome>")
@requer_auth(niveis=NIVEIS_PAGAMENTOS)
def pagamento_arquivo(pagamento_id, nome):
    caminho = pagamentos_pontuais.caminho_arquivo(pagamento_id, nome)
    if caminho is None:
        abort(404)
    return send_file(caminho)


# ── Demandas de compra (Hugo, 19/11) ──────────────────────────────────────────
# A equipe registra o que precisa comprar, a Vivian marca como comprada. Lógica,
# aprovação (desligada por padrão) e trava do WhatsApp em compras.py; aqui só HTTP.
# Quem vê a tela é definido em /acessos (tela "Compras"); aprovar/recusar é só do nível total.

NIVEIS_COMPRAS = ("total",)


def _usuario_compras() -> str:
    return getattr(g, "nome_usuario", "") or session.get("usuario") or g.nivel_acesso


def _pode_aprovar_compras() -> bool:
    # Login com lista de telas personalizada vira "total" dentro das telas liberadas
    # (requer_auth), entao o nivel sozinho nao basta: aprovar e so de quem e total de
    # verdade, sem lista personalizada.
    return g.nivel_acesso == "total" and g.get("telas_liberadas") is None


@app.route("/compras")
@requer_auth(niveis=NIVEIS_COMPRAS)
def compras_tela():
    situacao = (request.args.get("situacao") or compras.PENDENTE).upper()
    if situacao != "TODAS" and situacao not in compras.SITUACOES:
        situacao = compras.PENDENTE
    config = _carregar_config()
    conn = compras.conectar()
    try:
        itens = compras.listar(conn, None if situacao == "TODAS" else situacao)
        contagem = compras.contagem(conn)
    finally:
        conn.close()
    for d in itens:
        d["pode_reenviar"] = compras.pode_reenviar(d)
    cfg = compras.config_compras(config)
    conn = compras.conectar()
    try:
        cad_itens, cad_areas = compras.listar_cadastro(conn, "itens"), compras.listar_cadastro(conn, "areas")
    finally:
        conn.close()
    return render_template("compras.html", itens=itens, situacao=situacao, contagem=contagem, c=compras,
                           cad_itens=cad_itens, cad_areas=cad_areas,
                           envio_ligado=cfg["ativo"], aprovacao_ligada=cfg["aprovacao_ativa"],
                           pode_aprovar=_pode_aprovar_compras(), hoje=date.today().isoformat())


def _resposta_compra(conn, demanda_id: int, evento: str | None):
    aviso = compras.disparar_aviso(conn, demanda_id, evento, _carregar_config()) if evento else None
    return jsonify({"ok": True, "id": demanda_id, "demanda": compras.obter(conn, demanda_id), "aviso": aviso})


def _acao_compra(demanda_id, evento, func, exige_aprovador=False):
    if exige_aprovador and not _pode_aprovar_compras():
        return jsonify({"erro": "Só o nível total aprova ou recusa compras."}), 403
    conn = compras.conectar()
    try:
        func(conn)
        return _resposta_compra(conn, demanda_id, evento)
    except compras.ErroCompra as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/compras", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_criar():
    dados = request.get_json(silent=True) or {}
    conn = compras.conectar()
    try:
        novo_id = compras.criar(conn, dados, _usuario_compras(), _carregar_config())
        return _resposta_compra(conn, novo_id, "criacao")
    except compras.ErroCompra as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


def _cadastro_compra(func):
    conn = compras.conectar()
    try:
        novo_id = func(conn)
        return jsonify({"ok": True, "id": novo_id})
    except compras.ErroCompra as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()


@app.route("/api/compras/itens", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_item_novo():
    dados = request.get_json(silent=True) or {}
    return _cadastro_compra(lambda conn: compras.cadastrar_item(conn, dados, _usuario_compras()))


@app.route("/api/compras/areas", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_area_nova():
    dados = request.get_json(silent=True) or {}
    return _cadastro_compra(lambda conn: compras.cadastrar_area(conn, dados, _usuario_compras()))


@app.route("/api/compras/<cadastro>/<int:registro_id>/ativo", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_cadastro_ativo(cadastro, registro_id):
    if cadastro not in ("itens", "areas"):
        return jsonify({"erro": "Cadastro inválido."}), 404
    if not _pode_aprovar_compras():            # so o total de verdade inativa/reativa
        return jsonify({"erro": "Só o nível total inativa ou reativa cadastros."}), 403
    ativo = bool((request.get_json(silent=True) or {}).get("ativo"))
    return _cadastro_compra(lambda conn: (compras.definir_ativo(conn, cadastro, registro_id, ativo), registro_id)[1])


@app.route("/api/compras/<int:demanda_id>/aprovar", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_aprovar(demanda_id):
    return _acao_compra(demanda_id, "aprovacao", lambda conn: compras.aprovar(conn, demanda_id, _usuario_compras()),
                        exige_aprovador=True)


@app.route("/api/compras/<int:demanda_id>/recusar", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_recusar(demanda_id):
    motivo = (request.get_json(silent=True) or {}).get("motivo")
    return _acao_compra(demanda_id, "recusa", lambda conn: compras.recusar(conn, demanda_id, motivo, _usuario_compras()),
                        exige_aprovador=True)


@app.route("/api/compras/<int:demanda_id>/comprar", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_comprar(demanda_id):
    dados = request.get_json(silent=True) or {}
    return _acao_compra(demanda_id, "compra", lambda conn: compras.marcar_comprada(conn, demanda_id, dados, _usuario_compras()))


@app.route("/api/compras/<int:demanda_id>/cancelar", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_cancelar(demanda_id):
    motivo = (request.get_json(silent=True) or {}).get("motivo")
    return _acao_compra(demanda_id, "cancelamento", lambda conn: compras.cancelar(conn, demanda_id, motivo, _usuario_compras()))


@app.route("/api/compras/<int:demanda_id>/reenviar-aviso", methods=["POST"])
@requer_auth(niveis=NIVEIS_COMPRAS)
@exige_mesma_origem
def api_compras_reenviar_aviso(demanda_id):
    conn = compras.conectar()
    try:
        d = compras.obter(conn, demanda_id)
        if not d:
            return jsonify({"erro": "Demanda não encontrada."}), 404
        if not compras.pode_reenviar(d):
            return jsonify({"erro": "Esse aviso não está pendente de reenvio."}), 400
        return _resposta_compra(conn, demanda_id, d["aviso_evento"])
    finally:
        conn.close()


# ── Canhotos: conferência das fotos do app (Hugo, 12/09) ─────────────────────
# A validação automática (nucleo/validacao_fotos.py) marca cada foto de
# canhoto APROVADO/REPROVADO. Aqui o Hugo vê as reprovadas (e as que
# chegaram sem conferência) e dá a palavra final. Enquanto a validação
# estiver desligada no config, a aba "Sem conferência" tem tudo.

@app.route("/canhotos")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def canhotos():
    from nucleo import banco as nucleo_banco, operacao as nucleo_operacao
    filtro = (request.args.get("resultado") or "REPROVADO").upper()
    if filtro == "TODOS":
        resultado = None
    elif filtro in ("REPROVADO", "APROVADO", "PENDENTE"):
        resultado = filtro
    else:
        filtro, resultado = "REPROVADO", "REPROVADO"
    conn = nucleo_banco.conectar()
    try:
        itens = nucleo_operacao.listar_comprovantes_painel(conn, resultado)
        nf_pedido.anotar_nf(itens, "codigo", "nf", conn)
        contagem = {(r[0] or "PENDENTE"): r[1] for r in conn.execute(
            "SELECT resultado_validacao, COUNT(*) FROM nucleo_comprovantes GROUP BY resultado_validacao")}
    finally:
        conn.close()
    return render_template("canhotos.html", itens=itens, resultado=filtro, contagem=contagem,
                           pode_editar=g.nivel_acesso in ("total", "operador", "logistica"))


@app.route("/canhotos/<int:comprovante_id>/foto")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def canhoto_foto(comprovante_id):
    from nucleo import banco as nucleo_banco
    conn = nucleo_banco.conectar()
    try:
        row = conn.execute("SELECT caminho_local FROM nucleo_comprovantes WHERE id = ?", (comprovante_id,)).fetchone()
    finally:
        conn.close()
    if not row or not row["caminho_local"]:
        abort(404)
    caminho = Path(row["caminho_local"])
    if not caminho.is_absolute():
        caminho = _RAIZ / caminho
    if not caminho.exists():
        abort(404)
    return send_file(caminho)


@app.route("/api/canhotos/<int:comprovante_id>/revisar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
def revisar_canhoto(comprovante_id):
    from nucleo import banco as nucleo_banco, operacao as nucleo_operacao
    from nucleo.operacao import OperacaoInvalida
    body = request.get_json(silent=True) or {}
    conn = nucleo_banco.conectar()
    try:
        resultado = nucleo_operacao.revisar_comprovante(
            conn, comprovante_id, body.get("resultado", ""), session.get("usuario") or g.nivel_acesso,
            (body.get("observacao") or "").strip() or None,
        )
    except OperacaoInvalida as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao revisar canhoto")
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
    aviso = ""
    try:
        if chaves_sistema.ligado(_carregar_config(), "notificacao_entregas.validacao_canhoto.ativo"):
            conn = nucleo_banco.conectar()
            try:
                from notificacao_entregas import situacao_canhoto
                aviso = situacao_canhoto.aviso_revisao(conn, comprovante_id, body.get("resultado", ""))
            finally:
                conn.close()
    except Exception:
        logging.getLogger(__name__).exception("Falha ao montar o aviso da revisao do canhoto")
        aviso = ""
    return jsonify({"ok": True, "comprovante": resultado, "aviso": aviso})


# ── Consulta de rotas e pedidos (Hugo, 12/09) ────────────────────────────────
# A Torre e o Planejamento são sempre do DIA. Esta tela é o HISTÓRICO:
# "o que aconteceu com o pedido PS-12345 na semana passada?". Lê só o
# núcleo próprio (dados/dados.db), que o timer do sincronizar_vuupt vem
# enchendo a cada 30 min -- não bate na VUUPT, então é instantânea.
# Toda a lógica de busca/recorte está em nucleo/consulta.py; aqui só HTTP.

def _arg_data(chave: str) -> str | None:
    """Data ISO do query string; valor inválido é ignorado em vez de
    quebrar a tela (mesmo critério da tela de pedágios)."""
    bruto = (request.args.get(chave) or "").strip()
    try:
        return date.fromisoformat(bruto).isoformat() if bruto else None
    except ValueError:
        return None


@app.route("/consulta")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def consulta():
    from nucleo import banco as nucleo_banco, consulta as nucleo_consulta
    termo = (request.args.get("q") or "").strip()
    aba = "pedidos" if (request.args.get("aba") or "").lower() == "pedidos" else "rotas"
    de, ate = _arg_data("de"), _arg_data("ate")
    status = (request.args.get("status") or "").strip().upper() or None
    provedor = (request.args.get("provedor") or "").strip().upper() or None
    try:
        agent_id = int(request.args.get("motorista") or "") or None
    except ValueError:
        agent_id = None

    conn = nucleo_banco.conectar()
    try:
        cobertura = nucleo_consulta.cobertura(conn=conn)
        motoristas = nucleo_consulta.motoristas_com_rota(de, ate, conn=conn)
        if termo:
            # Busca manda na tela: ignora aba e filtros de listagem
            resultado = nucleo_consulta.buscar(termo, de=de, ate=ate, conn=conn)
            # NF digitada (so digitos): junta os pedidos dessa NF, alem do que a busca ja achou
            for cod in nf_tela.codigos_por_nf(termo, conn)[:30]:
                extra = nucleo_consulta.buscar(cod, de=de, ate=ate, conn=conn)
                vistos = {p["codigo"] for p in resultado["pedidos"]}
                resultado["pedidos"] += [p for p in extra["pedidos"] if p["codigo"] not in vistos]
                ids = {x["id"] for x in resultado["rotas"]}
                resultado["rotas"] += [x for x in extra["rotas"] if x["id"] not in ids]
        elif aba == "pedidos":
            resultado = nucleo_consulta.listar_pedidos(de, ate, status=status, conn=conn)
            resultado["rotas"] = []
        else:
            resultado = nucleo_consulta.listar_rotas(de, ate, status=status, provedor=provedor,
                                                     agent_id=agent_id, conn=conn)
            resultado["pedidos"] = []
        nf_pedido.anotar_nf(resultado.get("pedidos") or [], "codigo", "nf", conn)
    finally:
        conn.close()

    filtros = {"q": termo, "de": de or "", "ate": ate or "", "status": status or "",
               "provedor": provedor or "", "motorista": agent_id or ""}
    return render_template("consulta.html", r=resultado, filtros=filtros, aba=aba,
                           cobertura=cobertura, motoristas=motoristas)


@app.route("/consulta/rota/<int:rota_id>")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def consulta_rota(rota_id):
    from nucleo import consulta as nucleo_consulta
    rota = nucleo_consulta.detalhar_rota(rota_id)
    if not rota:
        abort(404)
    nf_pedido.anotar_nf(rota.get("paradas") or [], "codigo", "nf")
    return render_template("consulta_rota.html", rota=rota)


@app.route("/consulta/pedido/<codigo>")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def consulta_pedido(codigo):
    from nucleo import consulta as nucleo_consulta
    detalhe = nucleo_consulta.detalhar_pedido(codigo)
    # Ficha do agente de logistica (data devida, situacao...); leitura nunca derruba a consulta.
    try:
        ficha = _entregas_na_data_web.ficha_da_tela(codigo, request.args.get("base") or "",
                                                    nivel=g.nivel_acesso, telas=g.telas_liberadas)
    except Exception:
        logging.getLogger(__name__).exception("Consulta: falha ao montar a ficha de %s", codigo)
        ficha = None
    if not detalhe:
        if not ficha:
            abort(404)
        detalhe = {"codigo": ficha["codigo"], "pedido": None, "paradas": [], "so_ficha": True}   # so a Stokki conhece
    nf_pedido.anotar_nf([detalhe], "codigo", "nf")
    # Retorno conferido no galpão (tela /retornos); leitura nunca derruba a consulta.
    try:
        conn_r = retornos.conectar()
        try:
            no_galpao = retornos.status_por_codigo(conn_r, detalhe["codigo"])
        finally:
            conn_r.close()
    except Exception:
        logging.getLogger(__name__).exception("Consulta: falha ao ler retornos de %s", codigo)
        no_galpao = []
    return render_template("consulta_pedido.html", d=detalhe, no_galpao=no_galpao, ficha=ficha)


# ── Pedidos: tabela de todos, estilo Serviços da Vuupt (Hugo, 09/11) ─────────
# A /consulta procura UM pedido; aqui é a lista inteira com filtro em
# qualquer coluna e CSV. Toda a regra está em nucleo/tabela_pedidos.py.

def _filtros_tabela_pedidos() -> dict:
    from nucleo import tabela_pedidos
    return {
        "de": _arg_data("de"), "ate": _arg_data("ate"),
        "data_tipo": request.args.get("data_tipo") or "referencia",
        "status": (request.args.get("status") or "").strip().upper(),
        "fluxo": (request.args.get("fluxo") or "").strip().upper(),
        "sender_id": request.args.get("embarcador") or "",
        "agent_id": request.args.get("motorista") or "",
        "zona": (request.args.get("zona") or "").strip(),
        "canhoto": (request.args.get("canhoto") or "").strip().lower(),
        "documentos": (request.args.get("documentos") or "").strip().lower(),
        "q": (request.args.get("q") or "").strip(),
        "colunas": {c.chave: request.args.get(f"f_{c.chave}", "").strip()
                    for c in tabela_pedidos.COLUNAS if request.args.get(f"f_{c.chave}", "").strip()},
    }


def _pedido_celular(l: dict, formatar) -> dict:
    """Tela do pedido no celular (Hugo, 11/11): o que ela mostra, já
    formatado. Vai pra página como JSON e a tela monta com textContent."""
    def hora(v):
        return (v or "")[11:16]
    return {
        "chave": f"{l.get('sender_id')}|{l.get('pedido_base')}",
        "codigo": l.get("codigo") or "", "nf": l.get("nf") or "", "servico": l.get("codigo_servico") or "",
        "status": l.get("status") or "", "status_txt": formatar("status", l.get("status")),
        "stokki": l.get("situacao_stokki") or "",   # só no Importado/cancelado antes da Vuupt (12/11)
        "destinatario": l.get("destinatario") or "", "embarcador": l.get("embarcador") or "",
        "endereco": l.get("endereco") or "", "complemento": l.get("complemento") or "",
        "telefone": l.get("telefone") or "", "zona": l.get("zona") or "",
        "caixas": formatar("caixas", l.get("caixas")), "janela": l.get("janela") or "",
        "data": formatar("data", l.get("data")), "agendamento": formatar("agendamento", l.get("agendamento")),
        "rota": l.get("rota") or "", "motorista": l.get("motorista") or "",
        "conclusao": formatar("conclusao", l.get("conclusao")), "motivo": l.get("motivo") or "",
        # painel do pedido (11/11): mesmo criterio da coluna e do filtro de canhoto
        "canhoto": l.get("canhoto") or "",
        "pendentes": (url_for("canhotos_pendentes", busca=l.get("codigo_servico") or l.get("codigo"))
                      if l.get("status") == "ENTREGUE" and l.get("canhoto") == "Não" else ""),
        "consulta": url_for("consulta_pedido", codigo=l.get("codigo")) if l.get("codigo") else "",
        "historico": [{"data": formatar("data", t.get("data"))[:5], "codigo": t.get("codigo") or "",
                       "situacao": t.get("situacao") or "", "situacao_txt": formatar("status", t.get("situacao")),
                       "motivo": t.get("motivo") or "", "rota": t.get("rota") or "",
                       "motorista": t.get("motorista") or "", "hora": hora(t.get("conclusao"))}
                      for t in l.get("historico") or []],
    }


def _pedidos_celular(linhas: list, formatar) -> list:
    """O link pra /canhotos-pendentes só vai pra quem entra lá (total,
    operador, logística; acesso personalizado chega aqui como total)."""
    pode = getattr(g, "nivel_acesso", None) in ("total", "operador", "logistica")
    saida = [_pedido_celular(l, formatar) for l in linhas]
    # quem saiu por coleta da Expedicao (12/11): numero, quem levou e a foto da folha
    try:
        from nucleo import banco as nucleo_banco
        conn = coletas_banco.conectar(nucleo_banco.DB_PATH)   # mesmo dados.db da tela
        try:
            coletas = coletas_regras.coletas_dos_pedidos(conn, [p["codigo"].lstrip("#") for p in saida])
        finally:
            conn.close()
    except Exception:
        logging.getLogger(__name__).exception("coletas dos pedidos indisponivel")
        coletas = {}
    for p in saida:
        c = coletas.get(p["codigo"].lstrip("#"))
        if c:
            quando = c["confirmada_em"] or ""
            p["coleta"] = (f"{c['numero']} · {c['motorista_nome']} · placa {c['placa']} · "
                           f"{quando[8:10]}/{quando[5:7]} {quando[11:16]}")
            p["coleta_foto"] = url_for("expedicao_coleta_foto", coleta_id=c["id"]) if c["foto_arquivo"] else ""
    if not pode:
        for p in saida:
            p["pendentes"] = ""
    return saida


@app.route("/pedidos")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def pedidos_tabela():
    from nucleo import banco as nucleo_banco, tabela_pedidos
    filtros = _filtros_tabela_pedidos()
    ordem, direcao = request.args.get("ordem") or "data", request.args.get("direcao") or "desc"
    try:
        pagina = int(request.args.get("pagina") or 1)
    except ValueError:
        pagina = 1
    from nucleo import pool as nucleo_pool
    # pool direto da Stokki: pedido sem servico na Vuupt vai pras acoes com o id sintetico
    id_sintetico = nucleo_pool.fonte_pool(_carregar_config()) == nucleo_pool.FONTE_STOKKI
    conn = nucleo_banco.conectar()
    try:
        r = tabela_pedidos.listar(filtros, pagina=pagina, ordem=ordem, direcao=direcao, conn=conn,
                                  id_sintetico=id_sintetico)
        opcoes = tabela_pedidos.opcoes(conn=conn)
    finally:
        conn.close()

    def url_com(**mudancas):
        # Mantém tudo que está no query string e troca só o que mudou
        # (ordenar e paginar não podem perder os filtros).
        args = {k: v for k, v in request.args.items() if v != ""}
        args.update({k: v for k, v in mudancas.items()})
        return url_for("pedidos_tabela", **{k: v for k, v in args.items() if v not in ("", None)})

    return render_template("pedidos_tabela.html", r=r, filtros=filtros, opcoes=opcoes,
                           ordem=ordem, direcao=direcao, url_com=url_com,
                           hoje=date.today().isoformat(), ontem=(date.today() - timedelta(days=1)).isoformat(),
                           pedidos_celular=_pedidos_celular(r["linhas"], tabela_pedidos.formatar),
                           colunas=tabela_pedidos.COLUNAS, datas=tabela_pedidos.DATAS,
                           status=tabela_pedidos.STATUS, fluxos=tabela_pedidos.FLUXOS,
                           formatar=tabela_pedidos.formatar,
                           pode_agir=getattr(g, "nivel_acesso", session.get("nivel_acesso")) in acoes_pedidos.NIVEIS_ACAO,
                           justificativas=justificativas_sem_canhoto.JUSTIFICATIVAS)


@app.route("/pedidos/exportar.csv")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def pedidos_tabela_csv():
    from nucleo import tabela_pedidos
    chaves = [c for c in (request.args.get("colunas") or "").split(",") if c]
    texto = tabela_pedidos.exportar_csv(_filtros_tabela_pedidos(), chaves,
                                        ordem=request.args.get("ordem"), direcao=request.args.get("direcao"))
    nome = f"pedidos_{date.today().strftime('%Y%m%d')}.csv"
    return Response(texto, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.route("/api/pedidos/contagem")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_pedidos_contagem():
    """Abas por status da /pedidos no celular (Hugo, 11/11): só o modo
    celular chama, pra tabela do computador não pagar a consulta a mais."""
    from nucleo import tabela_pedidos
    return jsonify(tabela_pedidos.contar_por_status(_filtros_tabela_pedidos()))


@app.route("/api/pedidos/filas")
@requer_auth(niveis=("total", "operador", "logistica", "leitura", "atendimento"))
def api_pedidos_filas():
    """Filas do topo da /pedidos no computador (Hugo, 11/11): contagem por
    status + sem canhoto, sem os filtros de status e canhoto. A tela chama
    depois de abrir, pra lista não esperar por ela."""
    from nucleo import tabela_pedidos
    return jsonify(tabela_pedidos.contar_filas(_filtros_tabela_pedidos()))


@app.route("/api/motoristas/vuupt-disponiveis")
@requer_auth(niveis=("total", "operador", "logistica"))
def api_motoristas_vuupt_disponiveis():
    """Dropdown "Motorista (VUUPT)" do formulário de cadastro -- agentes
    do VUUPT que ainda não têm linha na planilha."""
    try:
        agentes = listar_agentes_vuupt_nao_cadastrados(_carregar_config())
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao listar agentes do VUUPT sem cadastro")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"agentes": agentes})


@app.route("/api/motoristas", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_cadastrar_motorista():
    body = request.get_json(force=True)
    try:
        resultado = cadastrar_motorista(_carregar_config(), body)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except PermissionError as e:
        return jsonify({"erro": str(e)}), 409
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao cadastrar motorista")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/motoristas/<int:motorista_id>", methods=["PUT"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_editar_motorista(motorista_id):
    """Edita uma linha da bd_motoristas (botão Editar da tela /motoristas);
    chave ausente = não mexe, "" = limpa. Histórico e repasse ao login do app em regras/cadastro_motoristas.py."""
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        return jsonify({"erro": "Corpo da requisição inválido: esperado um objeto JSON."}), 400
    try:
        resultado = editar_motorista(_carregar_config(), motorista_id, body, session.get("usuario") or g.nivel_acesso)
    except MotoristaNaoEncontrado as e:
        return jsonify({"erro": str(e)}), 404
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao editar motorista")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, "mudancas": resultado["mudancas"], "motorista": resultado["motorista"]})


def _acao_motorista(funcao, *args):
    """Roda uma ação de nucleo/acoes_motorista.py com a conexão do banco e traduz os erros."""
    from nucleo import acoes_motorista
    conn = _cadastro_conn()
    try:
        return jsonify(getattr(acoes_motorista, funcao)(conn, *args))
    except MotoristaNaoEncontrado as e:
        return jsonify({"erro": str(e)}), 404
    except acoes_motorista.AcaoRecusada as e:
        return jsonify({"erro": e.mensagem}), e.codigo
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha na ação %s do motorista", funcao)
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()


@app.route("/api/motoristas/<int:motorista_id>/ativo", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_motorista_ativo(motorista_id):
    """Inativa/reativa a linha ({"ativo": bool}); ao inativar a última linha ativa da pessoa, cancela o link dela."""
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("ativo"), bool):
        return jsonify({"erro": "Corpo inválido: esperado {\"ativo\": true|false}."}), 400
    usuario = session.get("usuario") or g.nivel_acesso
    return _acao_motorista("definir_ativo", _carregar_config(), motorista_id, body["ativo"], usuario)


@app.route("/api/motoristas/<int:motorista_id>/resetar-pin", methods=["POST"])
@requer_auth(niveis=("total",))   # o PIN provisório aparece na tela: quem vê entra no app como o motorista
@exige_mesma_origem
def api_motorista_resetar_pin(motorista_id):
    """Sorteia um PIN provisório (aparece uma vez só na resposta) e derruba as sessões do app."""
    return _acao_motorista("resetar_pin", motorista_id, session.get("usuario") or g.nivel_acesso)


@app.route("/api/motoristas/<int:motorista_id>", methods=["DELETE"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_excluir_motorista(motorista_id):
    """Exclui a linha (e o login/fichas se era a última da pessoa). Recusa com 409 se há rotas no histórico."""
    return _acao_motorista("excluir", _carregar_config(), motorista_id, session.get("usuario") or g.nivel_acesso)


# ── Padrão único de cadastro (16/11): ficha, link de atualização e grupos do WhatsApp ──
_MSG_PAGINA_ATUALIZACAO_OFF = ("A página de atualização está desligada (atualizacao_motoristas.ativo). "
                               "Ligue antes de enviar links.")


def _cfg_atualizacao(config):
    return (config or {}).get("atualizacao_motoristas") or {}


def _pagina_atualizacao_ligada(config) -> bool:
    return chaves_sistema.ligado(config, "atualizacao_motoristas.ativo")


def _validade_link_dias(config) -> int:
    """atualizacao_motoristas.validade_dias; ausente, zero ou malformado = 15."""
    try:
        dias = int(_cfg_atualizacao(config).get("validade_dias") or 0)
    except (TypeError, ValueError):
        dias = 0
    return dias if dias > 0 else 15


# Campos da ficha que o modal "Ver ficha" mostra (lista fechada: coluna nova não vaza sozinha).
_CAMPOS_FICHA_TELA = ("id", "origem", "nome", "cpf", "telefone", "email", "placa", "tipo_veiculo", "veiculo_modelo",
                      "veiculo_ano", "refrigerado", "emite_nf", "dono_veiculo", "criado_em", "revisado_em",
                      "concluido_em", "tem_cnh", "tem_crlv", "tem_selfie", "tem_antt", "tem_residencia")
_CAMPOS_FICHA_SO_TOTAL = ("chave_pix", "data_nascimento")


def _pessoa_da_linha(conn, motorista_id):
    from nucleo import atualizacao_motorista as atu
    return next((p for p in atu.pessoas(conn) if motorista_id in p["ids"]), None)


def _ids_do_corpo(chave):
    """Lista de inteiros em body[chave] ou None se o corpo não serve."""
    body = request.get_json(force=True, silent=True)
    ids = body.get(chave) if isinstance(body, dict) else None
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        return None
    return ids


@app.route("/api/motoristas/<int:motorista_id>/ficha")
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_motorista_ficha(motorista_id):
    """Botão "Ver ficha": ficha vigente (cadastro APROVADO mais recente) da pessoa + pendências.
    Só os campos que o modal mostra; PIX, nascimento e os documentos (rota só do nível total)
    ficam pro nível total, como nos cartões de cadastro pelo link."""
    from nucleo import atualizacao_motorista as atu
    conn = _cadastro_conn()
    try:
        pessoa = _pessoa_da_linha(conn, motorista_id)
        if not pessoa:
            return jsonify({"erro": "Motorista não encontrado."}), 404
        ficha = atu.ficha_vigente(conn, pessoa["principal_id"])
        pend = atu.pendencias(conn, pessoa)
        pix = atu.pix_vigente(conn, pessoa, ficha)
        pedido_pix = atu.pix_pendente(conn, pessoa)
    finally:
        conn.close()
    total = g.nivel_acesso == "total"
    if ficha:
        campos = _CAMPOS_FICHA_TELA + (_CAMPOS_FICHA_SO_TOTAL if total else ())
        # PIX vigente = o do login do app (trocado em "Meus dados"); o da ficha é o reserva
        ficha = {c: (pix if c == "chave_pix" else ficha.get(c)) for c in campos}
    return jsonify({"nome": pessoa["nome"], "ficha": ficha, "pendencias": pend, "documentos_visiveis": total,
                    "pix_pendente": ({"novo": pedido_pix["novo"], "atual": pix, "pedido_em": pedido_pix["pedido_em"]}
                                     if total and pedido_pix else None)})


@app.route("/api/motoristas/<int:motorista_id>/pix-pendente", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motorista_pix_pendente(motorista_id):
    """Aprova ou recusa ({"aprovar": bool}) a troca de PIX que o motorista pediu pelo link."""
    from nucleo import atualizacao_motorista as atu
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("aprovar"), bool):
        return jsonify({"erro": "Corpo inválido: esperado {\"aprovar\": true|false}."}), 400
    conn = _cadastro_conn()
    try:
        return jsonify(atu.decidir_pix(conn, motorista_id, body["aprovar"], session.get("usuario") or g.nivel_acesso))
    except atu.LinkInvalido as exc:
        return jsonify({"erro": str(exc)}), 404
    finally:
        conn.close()


@app.route("/api/motoristas/<int:motorista_id>/link-atualizacao", methods=["POST"])
@requer_auth(niveis=("total",))   # quem tem o link e sabe o CPF preenche no lugar do motorista
@exige_mesma_origem
def api_motorista_link_atualizacao(motorista_id):
    """Botão "Copiar link": link novo da pessoa (cancela os anteriores). O link só sai nesta
    resposta; com a página desligada ele é gerado mesmo assim e `pagina_ligada` vem false."""
    from nucleo import atualizacao_motorista as atu
    config = _carregar_config()
    conn = _cadastro_conn()
    try:
        pessoa = _pessoa_da_linha(conn, motorista_id)
        if not pessoa:
            return jsonify({"erro": "Motorista não encontrado."}), 404
        if not pessoa["ativo"]:
            return jsonify({"erro": "Motorista inativo: reative antes de gerar o link."}), 409
        link = atu.gerar_link(conn, pessoa["principal_id"], session.get("usuario") or g.nivel_acesso,
                              validade_dias=_validade_link_dias(config))
    finally:
        conn.close()
    return jsonify({"url": f"{url_app_motorista(config)}/atualizar/{link['token']}", "expira_em": link["expira_em"],
                    "pagina_ligada": _pagina_atualizacao_ligada(config)})


@app.route("/api/motoristas/grupos/sugestoes")
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motoristas_grupos_sugestoes():
    """"Identificar grupos": lê os grupos do gateway e sugere um por motorista. Não grava."""
    from nucleo import grupos_motoristas as grupos
    config = _carregar_config()
    conn = _cadastro_conn()
    try:
        return jsonify(grupos.sugerir(conn, config.get("whatsapp_notificacoes") or {}))
    finally:
        conn.close()


@app.route("/api/motoristas/grupos/confirmar", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motoristas_grupos_confirmar():
    """Grava o grupo escolhido por motorista ({"itens": [{principal_id, grupo_id, grupo_nome, como}]});
    grupo_id vazio desfaz o vínculo."""
    from nucleo import grupos_motoristas as grupos
    body = request.get_json(force=True, silent=True)
    itens = body.get("itens") if isinstance(body, dict) else None
    if not isinstance(itens, list) or not all(
            isinstance(i, dict) and isinstance(i.get("principal_id"), int) and isinstance(i.get("grupo_id"), str)
            for i in itens):
        return jsonify({"erro": "Corpo inválido: esperado {\"itens\": [{principal_id, grupo_id, grupo_nome, como}]}."}), 400
    usuario = session.get("usuario") or g.nivel_acesso
    conn = _cadastro_conn()
    try:
        from nucleo import atualizacao_motorista as atu
        principais = {p["principal_id"] for p in atu.pessoas(conn)}
        for i in itens:   # confere tudo antes de gravar qualquer um
            if i["principal_id"] not in principais:
                return jsonify({"erro": f"Item inválido: {i['principal_id']} não é o id principal de um motorista. "
                                        "Nada foi gravado."}), 400
            if i["grupo_id"] and i.get("como") not in ("telefone", "nome", "manual"):
                return jsonify({"erro": f"Item inválido: 'como' de {i['principal_id']} deve ser telefone, nome ou "
                                        "manual. Nada foi gravado."}), 400
        for i in itens:
            grupos.confirmar(conn, i["principal_id"], i["grupo_id"], str(i.get("grupo_nome") or ""),
                             str(i.get("como") or "manual"), usuario)
    finally:
        conn.close()
    return jsonify({"ok": True, "gravados": len(itens)})


@app.route("/api/motoristas/grupos/previa-renomear")
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motoristas_grupos_previa_renomear():
    """Nome atual -> novo de cada grupo confirmado; `ligado` = atualizacao_motoristas.renomear_grupos;
    `modo` = desligado | piloto (só a prévia) | real (o botão de aplicar só habilita em real)."""
    from nucleo import grupos_motoristas as grupos
    config = _carregar_config()
    conn = _cadastro_conn()
    try:
        previa = grupos.previa_renomear(conn, config.get("whatsapp_notificacoes") or {})
    finally:
        conn.close()
    return jsonify({"ligado": chaves_sistema.ligado(config, "atualizacao_motoristas.renomear_grupos"),
                    "modo": grupos.modo_renomear(config), "previa": previa})


@app.route("/api/motoristas/grupos/renomear", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motoristas_grupos_renomear():
    """Renomeia os grupos dos motoristas pedidos ({"principal_ids": [...]}); fora do modo real
    devolve 'desligado' ou 'piloto' pra todos sem chamar o gateway."""
    from nucleo import grupos_motoristas as grupos
    ids = _ids_do_corpo("principal_ids")
    if ids is None:
        return jsonify({"erro": "Corpo inválido: esperado {\"principal_ids\": [...]}."}), 400
    conn = _cadastro_conn()
    try:
        return jsonify({"resultado": grupos.renomear(conn, _carregar_config(), session.get("usuario") or g.nivel_acesso,
                                                     ids)})
    finally:
        conn.close()


@app.route("/api/motoristas/envio-links/candidatos")
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motoristas_envio_links_candidatos():
    """Quem pode receber o link no grupo (mais rotas primeiro) e o modo do envio: desligado (página
    ou WhatsApp desligado, ou forcar_destino_whatsapp ausente), piloto (número de teste) ou real."""
    import notificar_whatsapp
    from nucleo import grupos_motoristas as grupos
    config = _carregar_config()
    destino = notificar_whatsapp.destino_link_atualizacao(config)
    if destino is None or not _pagina_atualizacao_ligada(config) or not notificar_whatsapp.gateway_clientes_ok(config):
        modo = "desligado"
    else:
        modo = "piloto" if destino else "real"
    conn = _cadastro_conn()
    try:
        candidatos = grupos.candidatos_envio(conn)
    finally:
        conn.close()
    return jsonify({"modo": modo, "candidatos": candidatos})


@app.route("/api/motoristas/envio-links", methods=["POST"])
@requer_auth(niveis=("total",))
@exige_mesma_origem
def api_motoristas_envio_links():
    """Gera e manda o link de cada motorista pedido ({"principal_ids": [...]}) no grupo dele.
    Recusa com a página de atualização desligada (o link cairia num 503)."""
    from nucleo import grupos_motoristas as grupos
    config = _carregar_config()
    if not _pagina_atualizacao_ligada(config):
        return jsonify({"erro": _MSG_PAGINA_ATUALIZACAO_OFF}), 409
    ids = _ids_do_corpo("principal_ids")
    if ids is None:
        return jsonify({"erro": "Corpo inválido: esperado {\"principal_ids\": [...]}."}), 400
    conn = _cadastro_conn()
    try:
        # validade já conferida aqui: valor malformado no config vira 15 em vez de quebrar o lote
        config_envio = {**config, "atualizacao_motoristas": {**_cfg_atualizacao(config),
                                                             "validade_dias": _validade_link_dias(config)}}
        resultado = grupos.enviar_lote(conn, config_envio, ids, session.get("usuario") or g.nivel_acesso,
                                       url_app_motorista(config))
    finally:
        conn.close()
    return jsonify({"resultado": resultado})


@app.route("/api/planejamento/nova-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_nova_rota():
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        referencia = rascunhos_rota.referencia_para_rascunho_manual(data_alvo)
        rascunho_id = rascunhos_rota.criar_rascunho_vazio(
            data_alvo, referencia["lote_id"], body.get("particao") or referencia["particao"],
            body.get("tipo_rota") or referencia["tipo_rota"],
            referencia["start_location_base_id"], referencia["end_location_base_id"],
            referencia["start_at"],
        )
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(rascunho_id)})


@app.route("/api/planejamento/criar-rota-com-paradas", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_criar_rota_com_paradas():
    """Rascunho novo já com as paradas selecionadas no pool (seleção
    múltipla da tela, Hugo 12/08) -- herda partição/tipo/bases/start_at
    do lote ativo da data (ou dos padrões do pipeline, quando a data
    ainda não tem lote), sem o vaivém de criar vazia e arrastar parada
    por parada."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        paradas = body["paradas"]
        if not paradas:
            return jsonify({"erro": "Nenhum pedido selecionado."}), 400
        referencia = rascunhos_rota.referencia_para_rascunho_manual(data_alvo)
        rascunho_id = rascunhos_rota.criar_rascunho_com_paradas(
            data_alvo, referencia["lote_id"], referencia["particao"], referencia["tipo_rota"],
            referencia["start_location_base_id"], referencia["end_location_base_id"],
            referencia["start_at"], paradas,
        )
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(rascunho_id)})


@app.route("/api/planejamento/roteirizar-selecionados", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_roteirizar_selecionados():
    """Roda o criador de rotas (mesmo miolo do job diário: partição
    Seco/Frio, seleção de modelo + 2-opt, motorista sugerido) só com os
    pedidos selecionados na tela (Hugo, 12/08) -- os rascunhos gerados
    entram no lote ativo da data. Pode levar alguns segundos
    (geocodificação + comparação dos modelos, ou só 1 se `modelo_forcado`
    vier no corpo -- escolha manual do tipo de roteirização, Hugo, 15/08).

    `max_paradas_por_rota` (Hugo, 15/08): teto de pedidos por rota --
    campo ausente no corpo mantém o padrão do pipeline (18); presente
    com um número usa esse teto; presente com `null`/`0` remove o
    limite."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        service_ids = [int(sid) for sid in body["service_ids"]]
        modelo_forcado = body.get("modelo_forcado") or None
        if not service_ids:
            return jsonify({"erro": "Nenhum pedido selecionado."}), 400
        kwargs_roteirizacao = {}
        if "max_paradas_por_rota" in body:
            valor_limite = body["max_paradas_por_rota"]
            kwargs_roteirizacao["max_paradas_por_rota"] = int(valor_limite) if valor_limite else None
        resultado = roteirizar_selecionados(data_alvo, service_ids, modelo_forcado=modelo_forcado,
                                            **kwargs_roteirizacao)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao roteirizar a seleção")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/incrementar-selecionados", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_incrementar_selecionados():
    """Botão "Incrementar" da seleção do pool (Hugo, 10/09): põe cada
    pedido selecionado no rascunho (status RASCUNHO, nunca rota já
    enviada à VUUPT) mais próximo que o comporte, com as travas do
    incremento automático (até 15 pedidos por rota comum). Recebe os
    itens do pool como a tela já os tem (mesmo contrato de
    /adicionar-parada)."""
    body = request.get_json(force=True)
    try:
        data_alvo = datetime.strptime(body["data_alvo"], "%Y-%m-%d").date()
        paradas = body["paradas"]
        if not paradas:
            return jsonify({"erro": "Nenhum pedido selecionado."}), 400
        resultado = incrementar_rascunhos_com_selecionados(data_alvo, paradas)
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao incrementar rascunhos com a seleção")
        return jsonify({"erro": str(e)}), 500
    return jsonify({"ok": True, **resultado})


@app.route("/api/planejamento/otimizar-sequencia", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_otimizar_sequencia():
    body = request.get_json(force=True)
    try:
        rascunhos_rota.otimizar_sequencia(body["rascunho_id"])
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(body["rascunho_id"])})


@app.route("/api/planejamento/duplicar-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_duplicar_rota():
    """Duplica uma rota do card -- funciona tanto em RASCUNHO quanto em
    ENVIADO (Hugo, 13/08): a cópia nasce sempre em RASCUNHO, editável,
    no mesmo lote da origem."""
    body = request.get_json(force=True)
    try:
        novo_id = rascunhos_rota.duplicar_rascunho(body["rascunho_id"])
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"ok": True, "rascunho": _rascunho_ou_404(novo_id)})


@app.route("/api/planejamento/descartar-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_descartar_rota():
    """Descarta um rascunho (botão do card, rascunho_id) ou vários de
    uma vez (botão "Descartar todos os rascunhos", rascunho_ids) --
    mesmo padrão de api_confirmar_envio/api_cancelar_rota."""
    body = request.get_json(force=True)
    rascunho_ids = body.get("rascunho_ids")
    if rascunho_ids is None:
        try:
            rascunho_ids = [body["rascunho_id"]]
        except KeyError as e:
            return jsonify({"erro": str(e)}), 400

    for rascunho_id in rascunho_ids:
        rascunhos_rota.descartar_rascunho(rascunho_id)
    return jsonify({"ok": True})


@app.route("/api/planejamento/confirmar-envio", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_confirmar_envio():
    """Materializa os rascunhos aprovados na VUUPT de verdade (Fase 3).
    Processa cada rascunho_id independentemente -- falha em um não
    impede os outros de serem enviados (falha parcial é reportada por
    item, não aborta o lote inteiro)."""
    body = request.get_json(force=True)
    try:
        rascunho_ids = body["rascunho_ids"]
    except KeyError as e:
        return jsonify({"erro": str(e)}), 400

    return jsonify({"ok": True, "resultados": confirmar_envio_rascunhos(rascunho_ids, _carregar_config())})


@app.route("/api/planejamento/veiculos")
@requer_auth(niveis=("total", "operador", "logistica"))
def api_planejamento_veiculos():
    """Carros pro seletor do card (sem generico/excluido, dono primeiro, com
    rodizio_no_dia). Lista da Vuupt com cache de 10 min."""
    try:
        data_alvo = date.fromisoformat(request.args.get("data") or date.today().isoformat())
    except ValueError:
        return jsonify({"erro": "data invalida (use AAAA-MM-DD)"}), 400
    try:
        return jsonify({"veiculos": seletor_veiculos(_carregar_config(), data_alvo)})
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao listar veiculos da Vuupt")
        return jsonify({"erro": str(e)}), 502


@app.route("/api/planejamento/cancelar-rota", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_cancelar_rota():
    """Cancela na VUUPT a(s) rota(s) já enviada(s) indicada(s) -- botão
    "Cancelar rota"/"Cancelar todas as rotas" da tela. Só funciona pra
    rota que ainda não iniciou deslocamento (checado ao vivo contra a
    API dentro de cancelar_rota_enviada). O rascunho volta a ser
    RASCUNHO editável (não é descartado) -- mesmo padrão de
    api_confirmar_envio: cada id é processado independentemente, falha
    em um não impede os outros."""
    body = request.get_json(force=True)
    try:
        rascunho_ids = body["rascunho_ids"]
    except KeyError as e:
        return jsonify({"erro": str(e)}), 400

    token = _carregar_config().get("vuupt_api", {}).get("token", "")
    resultados = [rascunhos_rota.cancelar_rota_enviada(rid, token) for rid in rascunho_ids]
    return jsonify({"ok": True, "resultados": resultados})


@app.route("/api/planejamento/cancelar-e-notificar", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_cancelar_e_notificar():
    """Botão "Cancelar e notificar" do card (Hugo, 27/10): cancela igual ao
    "Cancelar rota" e, só se cancelou, avisa o grupo "Rotas canceladas" do
    /atendimento e os embarcadores pelo chat do portal (aviso_rota_cancelada)."""
    import aviso_rota_cancelada
    body = request.get_json(force=True)
    motivo = " ".join(str(body.get("motivo") or "").split())[:300]
    try:
        rascunho = rascunhos_rota.buscar_rascunho(int(body["rascunho_id"]))
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    if not motivo:
        return jsonify({"erro": "Informe o motivo do cancelamento."}), 400
    if not rascunho:
        return jsonify({"erro": "Rota não encontrada."}), 404

    config = _carregar_config()
    resultado = rascunhos_rota.cancelar_rota_enviada(rascunho["id"], config.get("vuupt_api", {}).get("token", ""))
    if not resultado["ok"]:
        return jsonify({"ok": False, "erro": resultado["erro"]})
    aviso = aviso_rota_cancelada.avisar(rascunho, motivo, session.get("usuario") or g.nivel_acesso, config)
    return jsonify({"ok": True, "aviso": aviso})


def _corpo_mudanca_data():
    """(corpo, rascunho_id, nova_data) dos endpoints de Mudar data; ValueError se faltar ou nao converter."""
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        raise ValueError("corpo JSON ausente")
    try:
        return body, int(body["rascunho_id"]), datetime.strptime(str(body["nova_data"]), "%Y-%m-%d").date()
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"Informe rascunho_id e nova_data (AAAA-MM-DD): {e}")


@app.route("/api/planejamento/checar-mudanca-data", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_checar_mudanca_data():
    """Janela "Mudar data" (Hugo, 22/12): ao escolher o dia, avisos de dia fixo, agendamento,
    escolha pelo app, publicacao e rodizio do novo dia (mudar_data_rota.checar). So le."""
    import mudar_data_rota
    try:
        _, rascunho_id, nova_data = _corpo_mudanca_data()
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify(mudar_data_rota.checar(rascunho_id, nova_data.isoformat(), config=_carregar_config()))


@app.route("/api/planejamento/mudar-data", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_mudar_data():
    """Botao "Mudar data" do card (Hugo, 22/12): rascunho muda direto; rota enviada e cancelada
    na Vuupt, muda de dia, recebe o motorista escolhido, e reenviada e avisa (mudar_data_rota.mudar).
    Recusa de negocio volta 200 com {"ok": False, "erro"}, como cancelar-e-notificar."""
    import mudar_data_rota
    try:
        body, rascunho_id, nova_data = _corpo_mudanca_data()
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    try:
        agent_id, vehicle_id = (int(body[c]) if body.get(c) not in (None, "") else None
                                for c in ("agent_id", "vehicle_id"))
    except (TypeError, ValueError) as e:
        return jsonify({"erro": f"agent_id/vehicle_id inválido: {e}"}), 400
    resultado = mudar_data_rota.mudar(
        rascunho_id, nova_data, usuario=session.get("usuario") or g.nivel_acesso, config=_carregar_config(),
        motivo=str(body.get("motivo") or ""), motorista=str(body.get("motorista") or ""),
        agent_id=agent_id, vehicle_id=vehicle_id, motorista_nome=body.get("motorista_nome") or None,
        avisar_embarcadores=body.get("avisar_embarcadores") is True)
    return jsonify(resultado)


@app.route("/api/planejamento/cancelar-pedido", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_cancelar_pedido():
    """Cancela DE VERDADE um pedido na VUUPT (PUT /services/{id}/cancel) --
    botão "Cancelar pedido" da tela, em qualquer lugar onde ele esteja
    (pool, rascunho ainda não enviado, ou rota já enviada -- ver
    planejamento_rotas.cancelar_pedido)."""
    body = request.get_json(force=True)
    try:
        service_id = int(body["service_id"])
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    rascunho_id = body.get("rascunho_id")
    rascunho_id = int(rascunho_id) if rascunho_id is not None else None

    resultado = cancelar_pedido(service_id, rascunho_id, usuario=session.get("usuario") or g.nivel_acesso)
    if not resultado["ok"]:
        return jsonify({k: v for k, v in resultado.items() if k in ("erro", "aviso")}), 400
    return jsonify({"ok": True})


@app.route("/api/planejamento/reagendar-pedido", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_reagendar_pedido():
    """Agenda/reagenda um pedido na VUUPT (scheduled_start/scheduled_end)
    -- opção "Agendar / reagendar" do menu de contexto (ver
    planejamento_rotas.reagendar_pedido)."""
    body = request.get_json(force=True)
    try:
        service_id = int(body["service_id"])
        data = body["data"]
        hora_inicio = body["hora_inicio"]
        hora_fim = body["hora_fim"]
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400

    resultado = reagendar_pedido(service_id, data, hora_inicio, hora_fim,
                                 manter_horarios=bool(body.get("manter_horarios")))
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify({"ok": True})


@app.route("/api/planejamento/reagendar-pedidos", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_reagendar_pedidos():
    """Agenda/reagenda em lote (MESMA janela de data/horário pra todos)
    -- botão "Agendar" da barra de seleção múltipla da tela de
    planejamento, tanto pra seleção do pool quanto pra seleção dentro de
    rotas (ver planejamento_rotas.reagendar_pedidos)."""
    body = request.get_json(force=True)
    try:
        itens = [{"service_id": int(it["service_id"])} for it in body["itens"]]
        data = body["data"]
        hora_inicio = body["hora_inicio"]
        hora_fim = body["hora_fim"]
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400

    try:
        resultado = reagendar_pedidos(itens, data, hora_inicio, hora_fim,
                                      manter_horarios=bool(body.get("manter_horarios")))
    except Exception as e:
        # rede de segurança: o loop em si já isola falha por item (ver
        # planejamento_rotas.reagendar_pedidos), isso é só pra nunca
        # devolver um 500 cru (HTML) pro fetch() do navegador, que
        # quebraria tentando fazer resp.json() -- mesmo padrão de
        # api_roteirizar_selecionados.
        logging.getLogger(__name__).exception("Falha ao reagendar em lote")
        return jsonify({"erro": str(e)}), 500
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify({"ok": True, "falhas": resultado["falhas"]})


@app.route("/api/planejamento/checar-dia-fixo", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_checar_dia_fixo():
    """Antes de reagendar (um ou lote): quais pedidos ficam fora do dia de
    visita da região, com o valor da calculadora de frete dedicado (Hugo,
    03/10 -- spec dias fixos v2, 5.4). Mesma permissão do reagendar. Só lê."""
    body = request.get_json(force=True, silent=True) or {}
    try:
        service_ids = [int(s) for s in body.get("service_ids") or []]
    except (TypeError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    try:
        resultado = checar_reagendamento_dia_fixo(service_ids, str(body.get("data") or ""))
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao checar dia fixo do reagendamento")
        return jsonify({"erro": str(e)}), 500
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify(resultado)


@app.route("/api/planejamento/editar-endereco", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_editar_endereco():
    """Edita o endereço de um pedido direto na VUUPT -- opção "Editar
    endereço" do menu de contexto (ver
    planejamento_rotas.editar_endereco_pedido)."""
    body = request.get_json(force=True)
    try:
        service_id = int(body["service_id"])
        endereco = body["endereco"]
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    rascunho_id = body.get("rascunho_id")
    rascunho_id = int(rascunho_id) if rascunho_id is not None else None

    resultado = editar_endereco_pedido(service_id, endereco, rascunho_id)
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify({"ok": True})


@app.route("/api/planejamento/editar-nivel-horario", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_editar_nivel_horario():
    """Corrige nível de dificuldade e horário de atendimento (padrão de
    recebimento) do destinatário -- opção "Nível / horário de
    atendimento" do menu de contexto (ver
    planejamento_rotas.editar_nivel_horario_pedido)."""
    body = request.get_json(force=True)
    try:
        service_id = int(body["service_id"])
        nivel = int(body["nivel"])
        horario_inicio = body["horario_inicio"]
        horario_fim = body["horario_fim"]
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    rascunho_id = body.get("rascunho_id")
    rascunho_id = int(rascunho_id) if rascunho_id is not None else None
    # dias da semana em que o cliente recebe (0=segunda..6=domingo); ausente = não mexe
    dias_semana = body.get("dias_semana")
    try:
        dias_semana = [int(d) for d in dias_semana] if dias_semana is not None else None
    except (TypeError, ValueError) as e:
        return jsonify({"erro": f"dias_semana inválido: {e}"}), 400

    resultado = editar_nivel_horario_pedido(service_id, nivel, horario_inicio, horario_fim, rascunho_id, dias_semana,
                                            usuario=_usuario_da_sessao())
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify({"ok": True, "realocacao": resultado.get("realocacao")})


@app.route("/api/planejamento/dias-atendimento", methods=["GET"])
@requer_auth(niveis=("total", "operador", "logistica"))
def api_dias_atendimento():
    """Dias da semana em que o cliente do pedido recebe -- pré-preenche o
    modal "Nível / horário de atendimento"."""
    try:
        service_id = int(request.args["service_id"])
    except (KeyError, ValueError) as e:
        return jsonify({"erro": str(e)}), 400
    resultado = dias_atendimento_pedido(service_id)
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify({"dias": resultado["dias"]})


@app.route("/api/planejamento/editar-endereco-lote", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_editar_endereco_lote():
    """Edita o MESMO endereço em lote -- botão "Editar endereço" da
    barra de seleção múltipla da tela de planejamento, tanto pra seleção
    do pool quanto pra seleção dentro de rotas (ver
    planejamento_rotas.editar_endereco_pedidos)."""
    body = request.get_json(force=True)
    try:
        itens = [
            {"service_id": int(it["service_id"]),
             "rascunho_id": int(it["rascunho_id"]) if it.get("rascunho_id") is not None else None}
            for it in body["itens"]
        ]
        endereco = body["endereco"]
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400

    try:
        resultado = editar_endereco_pedidos(itens, endereco)
    except Exception as e:
        # rede de segurança: o loop em si já isola falha por item (ver
        # planejamento_rotas.editar_endereco_pedidos), isso é só pra
        # nunca devolver um 500 cru (HTML) pro fetch() do navegador, que
        # quebraria tentando fazer resp.json() -- mesmo padrão de
        # api_roteirizar_selecionados.
        logging.getLogger(__name__).exception("Falha ao editar endereço em lote")
        return jsonify({"erro": str(e)}), 500
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify({"ok": True, "falhas": resultado["falhas"]})


@app.route("/api/planejamento/transportadoras-terceiros")
@requer_auth(niveis=("total", "operador", "logistica"))
def api_transportadoras_terceiros():
    """Opções do modal "Transportadora (redespacho)" da tela de
    planejamento: TERCEIROS do cadastro de transportadoras com endereço de galpão
    (ver planejamento_rotas.listar_transportadoras_terceiros)."""
    return jsonify({"transportadoras": listar_transportadoras_terceiros()})


@app.route("/api/planejamento/editar-transportadora", methods=["POST"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
@bloqueia_planejamento_passado
def api_editar_transportadora():
    """Troca o endereço dos pedidos pelo galpão da transportadora TERCEIROS
    escolhida -- opção "Transportadora (redespacho)" do menu de contexto
    e das barras de seleção (ver
    planejamento_rotas.editar_transportadora_pedidos). Mesmo contrato do
    editar-endereco-lote: itens + falhas por pedido."""
    body = request.get_json(force=True)
    try:
        itens = [
            {"service_id": int(it["service_id"]),
             "rascunho_id": int(it["rascunho_id"]) if it.get("rascunho_id") is not None else None}
            for it in body["itens"]
        ]
        transportadora = body["transportadora"]
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400

    try:
        resultado = editar_transportadora_pedidos(itens, transportadora)
    except Exception as e:
        logging.getLogger(__name__).exception("Falha ao editar transportadora")
        return jsonify({"erro": str(e)}), 500
    if not resultado["ok"]:
        return jsonify({"erro": resultado["erro"]}), 400
    return jsonify({"ok": True, "falhas": resultado["falhas"], "endereco": resultado["endereco"]})


@app.route("/api/planejamento/dedicado", methods=["POST", "DELETE"])
@requer_auth(niveis=("total", "operador", "logistica"))
@exige_mesma_origem
def api_planejamento_dedicado():
    """Marca (POST {itens, valor}) ou desmarca (DELETE {codigos}) pedidos
    dedicados -- Hugo, 23/09. Nada vai pra Vuupt; a marca é nossa e alimenta
    a roteirização (fica fora da rota compartilhada) e o e-mail quinzenal
    do financeiro (notificar_dedicados_financeiro.py)."""
    body = request.get_json(force=True, silent=True) or {}
    por = session.get("usuario") or g.nivel_acesso
    try:
        if request.method == "DELETE":
            return jsonify(remover_dedicados([str(c) for c in body.get("codigos") or []], por))
        from atendimento_chamados import valor_brl
        return jsonify(marcar_dedicados(body.get("itens") or [], valor_brl(body.get("valor")), por))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("Falha em dedicado")
        return jsonify({"erro": str(e)}), 500


# ── Galpão: endereçamento de produtos (WMS, Hugo 04/09) ─────────────────────
# Tela mobile única (/wms, PWA instalável no aparelho compartilhado do
# galpão) + APIs em /api/wms/*. Lógica e tabelas em wms.py; aqui só HTTP.
# Níveis: total e operador (também veem no menu) e "galpao" (login fixo do
# aparelho). Quem opera se identifica por nome + PIN, guardado na sessão
# por SESSAO_OPERADOR_HORAS (renova a cada movimento).

_NIVEIS_WMS = ("total", "operador", "galpao")
_NIVEIS_WMS_ADMIN = ("total", "operador")
# Rotas de SO LEITURA que tanto o app do galpao quanto a tela da equipe
# (/wms/estoque, niveis "total"/"operador"/"leitura", sem "galpao") usam --
# uniao dos dois publicos. Rotas que MUDAM estado (trocar lote, registrar
# recebimento) continuam em _NIVEIS_WMS: "leitura" nunca opera o estoque.
_NIVEIS_WMS_CONSULTA = ("total", "operador", "leitura", "galpao")


def _wms_operador_atual():
    op = session.get("wms_operador")
    if not op:
        return None
    try:
        em = datetime.fromisoformat(op.get("em", ""))
    except ValueError:
        return None
    if datetime.now() - em > timedelta(hours=wms.SESSAO_OPERADOR_HORAS):
        session.pop("wms_operador", None)
        return None
    return {"id": op["id"], "nome": op["nome"]}


def _wms_gravar_operador(op: dict):
    session["wms_operador"] = {"id": op["id"], "nome": op["nome"], "em": datetime.now().isoformat(timespec="seconds")}


def _wms_exige_operador():
    op = _wms_operador_atual()
    if not op:
        abort(Response(jsonify({"erro": "Identifique o operador (nome + PIN) antes de registrar.", "sem_operador": True}).get_data(),
                       status=409, mimetype="application/json"))
    _wms_gravar_operador(op)
    return op


def _wms_json_erro(e, status=400):
    return jsonify({"erro": str(e)}), status


def _wms_ids_caixas() -> set:
    """Embarcadores que controlam estoque por caixa (config wms.pilotos com caixas: true;
    sem a lista, wms.embarcador_piloto_id + wms.caixas_ativo). Pra eles valem a trava do
    movimento avulso, o usa_caixas do Receber, o criar caixa e a aba Inventário. Ler,
    ativar, mover e cancelar caixa funcionam pra qualquer um (preparar o zerar e o mutirão)."""
    return wms_pilotos.ids_com_caixas(_carregar_config() or {})


def _wms_ids_etapas() -> set:
    """Embarcadores com recebimento por etapas (config wms.pilotos com etapas: true): a
    conferência lança na doca (DOC1-P1) e a fila Guardar leva dali pra posição final."""
    return wms_pilotos.ids_com_etapas(_carregar_config() or {})


def _wms_receber_todos() -> bool:
    """wms.receber_todos: o checklist da chegada (Receber) vale pra todo embarcador. Nao liga
    conferencia na doca nem trava: so quem tem etapas (wms.pilotos) fica preso ao Receber."""
    return wms_pilotos.receber_todos(_carregar_config() or {})


_MSG_TRAVA_CHEGADA = "Faça o Receber (checklist da chegada) antes de conferir."


def _wms_recebimento_usa_etapas(conn, recebimento_id, etapas=None) -> bool:
    """Algum item do recebimento e de produto de embarcador com etapas. Sem etapas nunca ha trava.
    `etapas` ja lido evita reler o config (a lista chama uma vez por linha)."""
    etapas = _wms_ids_etapas() if etapas is None else etapas
    if not etapas:
        return False
    for r in conn.execute(
            "SELECT DISTINCT p.embarcador_id FROM wms_recebimento_itens i "
            "JOIN wms_produtos p ON p.id = i.produto_id WHERE i.recebimento_id = ?", (int(recebimento_id),)):
        if r["embarcador_id"] in etapas:
            return True
    return False


def _wms_ja_em_conferencia(conn, recebimento_id) -> bool:
    """Conferencia comecou no fluxo antigo (linha com qtd_enderecada > 0) e nunca teve chegada:
    segue sem checklist. Recebimento novo nao cai aqui, porque conferir ja exige o Receber."""
    rid = int(recebimento_id)
    if conn.execute("SELECT 1 FROM wms_chegada_recebimentos WHERE recebimento_id = ?", (rid,)).fetchone():
        return False
    return conn.execute("SELECT 1 FROM wms_recebimento_itens WHERE recebimento_id = ? AND qtd_enderecada > 0",
                        (rid,)).fetchone() is not None


def _wms_trava_chegada(conn, recebimento_id):
    """None se pode conferir; senao a resposta 400 (a conferencia exige o Receber liberado)."""
    wms_chegada.garantir_tabelas(conn)
    if (_wms_recebimento_usa_etapas(conn, recebimento_id) and not wms_chegada.pode_conferir(conn, recebimento_id)
            and not _wms_ja_em_conferencia(conn, recebimento_id)):
        return _wms_json_erro(_MSG_TRAVA_CHEGADA)
    return None


def _wms_marcar_chegada(conn, rec: dict, etapas=None, receber_todos=None) -> None:
    """Acrescenta usa_etapas, chegada_estado e chegada_id ao recebimento (dict).
    Sem embarcador com etapas e sem receber_todos nao consulta nada."""
    etapas = _wms_ids_etapas() if etapas is None else etapas
    receber_todos = _wms_receber_todos() if receber_todos is None else receber_todos
    if not etapas and not receber_todos:
        rec.update(usa_etapas=False, chegada_estado="SEM_CHEGADA", chegada_id=None)
        return
    rec["usa_etapas"] = _wms_recebimento_usa_etapas(conn, rec["id"], etapas)
    rec["chegada_estado"] = wms_chegada.estado_do_recebimento(conn, rec["id"])
    if rec["usa_etapas"] and rec["chegada_estado"] == "SEM_CHEGADA" and _wms_ja_em_conferencia(conn, rec["id"]):
        rec["chegada_estado"] = "JA_EM_CONFERENCIA"   # vai para Conferir Recebimento, nao para o Receber
    recusada = conn.execute(   # sem chegada viva, a ultima pode ter sido "nao recebida" (encerrar sem receber)
        "SELECT c.nao_recebida_motivo FROM wms_chegada_recebimentos cr JOIN wms_chegadas c ON c.id = cr.chegada_id "
        "WHERE cr.recebimento_id = ? AND c.estado = 'NAO_RECEBIDA' ORDER BY c.id DESC LIMIT 1",
        (rec["id"],)).fetchone() if rec["chegada_estado"] == "SEM_CHEGADA" else None
    rec["nao_recebida_motivo"] = recusada["nao_recebida_motivo"] if recusada else ""
    viva = conn.execute(
        "SELECT c.id FROM wms_chegada_recebimentos cr JOIN wms_chegadas c ON c.id = cr.chegada_id "
        "WHERE cr.recebimento_id = ? AND c.estado != 'NAO_RECEBIDA' ORDER BY c.id DESC LIMIT 1",
        (rec["id"],)).fetchone()
    rec["chegada_id"] = viva["id"] if viva else None


def _wms_exige_recebimento_liberado(conn, item: dict) -> None:
    """ENTRADA na doca so pela conferencia de um recebimento ESPERADO que tem o produto e,
    com etapas, chegada LIBERADA (a trava vale tambem para o saldo, nao so para a contagem)."""
    rec_id = item.get("recebimento_id")
    if rec_id in (None, ""):
        raise wms.ErroWMS("Entrada na doca só pela conferência de um recebimento.")
    rec_id = int(rec_id)
    rec = conn.execute("SELECT estado FROM wms_recebimentos WHERE id = ?", (rec_id,)).fetchone()
    if not rec:
        raise wms.ErroWMS("Recebimento não encontrado.")
    if rec["estado"] != "ESPERADO":
        raise wms.ErroWMS("Esse recebimento já foi encerrado.")
    if not conn.execute("SELECT 1 FROM wms_recebimento_itens WHERE recebimento_id = ? AND produto_id = ?",
                        (rec_id, int(item.get("produto_id") or 0))).fetchone():
        raise wms.ErroWMS("Esse produto não é deste recebimento.")
    if _wms_trava_chegada(conn, rec_id):
        raise wms.ErroWMS(_MSG_TRAVA_CHEGADA)


def _wms_pasta_chegadas() -> Path:
    """Fotos das chegadas ficam ao lado do banco do WMS (dados/chegadas/)."""
    return Path(wms.DB_PATH).parent / "chegadas"


def _wms_guarda_pendente(conn) -> int:
    """Itens na fila Guardar. Sem a área DOCA, zero (nunca cria a área)."""
    if not wms.obter_area(conn, wms_doca.DOCA_AREA):
        return 0
    conn = wms_doca.conectar()   # garante o esquema das caixas, que a fila consulta
    try:
        return wms_doca.contar_fila(conn)
    finally:
        conn.close()


def _wms_bootstrap(conn) -> dict:
    etapas = _wms_ids_etapas()
    if etapas:
        wms_doca.garantir_doca(conn)
    return {
        "caixas_embarcadores": sorted(_wms_ids_caixas()),
        "caixas_ativo": bool(_wms_ids_caixas()),
        "etapas_embarcadores": sorted(etapas),
        "etapas_ativo": bool(etapas),
        "receber_todos": _wms_receber_todos(),
        "leitura_etiqueta": wms_leitura_etiqueta.config_leitura(_carregar_config())["ativo"],
        "doca": wms_doca.DOCA_POSICAO,
        "guarda_pendente": _wms_guarda_pendente(conn),
        "operador": _wms_operador_atual(),
        "operadores": wms.listar_operadores(conn),
        "areas": wms.listar_areas(conn),
        "resumo": wms.resumo_dia(conn),
        "produtos": wms.contar_produtos(conn),
        "nivel": g.nivel_acesso,
        "pode_administrar": g.nivel_acesso in _NIVEIS_WMS_ADMIN,
        "sessao_operador_horas": wms.SESSAO_OPERADOR_HORAS,
        "carregar_ativo": expedicao_carregamento.config_bipagem(_carregar_config() or {})["ativo"],
        "motivos_nao_carregado": list(expedicao_carregamento.MOTIVOS_DESMARCAR),
    }


@app.route("/wms", endpoint="wms")
@requer_auth(niveis=_NIVEIS_WMS)
def tela_wms():
    conn = wms.conectar()
    try:
        wms.semear_estrutura_inicial(conn)
        boot = _wms_bootstrap(conn)
    finally:
        conn.close()
    return render_template("wms.html", boot=boot)


@app.route("/wms/manifest.webmanifest")
def wms_manifest():
    raiz = request.script_root or ""
    manifesto = {
        "name": "Galpão Freshlog", "short_name": "Galpão", "lang": "pt-BR",
        "start_url": f"{raiz}/wms", "scope": f"{raiz}/wms", "display": "standalone",
        "orientation": "portrait", "background_color": "#141428", "theme_color": "#141428",
        "icons": [{"src": url_for("static", filename="apple-touch-icon.png"), "sizes": "180x180", "type": "image/png", "purpose": "any"}],
    }
    return Response(json.dumps(manifesto, ensure_ascii=False), mimetype="application/manifest+json")


@app.route("/wms/sw.js")
def wms_service_worker():
    """Service worker mínimo (exigido pra "instalar" a PWA): rede primeiro,
    cache da casca só como fallback quando a rede cai. API nunca é cacheada."""
    raiz = request.script_root or ""
    js = """
const CACHE = 'wms-casca-v1';
const CASCA = ['%(raiz)s/wms'];
self.addEventListener('install', (e) => { self.skipWaiting(); });
self.addEventListener('activate', (e) => { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.pathname.includes('/api/')) return;
  if (!CASCA.includes(url.pathname)) return;
  e.respondWith(
    fetch(e.request).then((resp) => {
      if (resp.ok) caches.open(CACHE).then((c) => c.put(e.request, resp.clone()));
      return resp;
    }).catch(() => caches.match(e.request))
  );
});
""" % {"raiz": raiz}
    resp = Response(js, mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = f"{raiz}/wms"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/api/wms/bootstrap")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_bootstrap():
    conn = wms.conectar()
    try:
        return jsonify(_wms_bootstrap(conn))
    finally:
        conn.close()


@app.route("/api/wms/operador/entrar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_operador_entrar():
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    try:
        op = wms.entrar_operador(conn, int(body.get("operador_id") or 0))
    except (wms.ErroWMS, ValueError) as e:
        return _wms_json_erro(e, 401)
    finally:
        conn.close()
    _wms_gravar_operador(op)
    return jsonify({"ok": True, "operador": op})


@app.route("/api/wms/operador/sair", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_operador_sair():
    session.pop("wms_operador", None)
    return jsonify({"ok": True})


@app.route("/api/wms/ler")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_ler():
    conn = wms.conectar()
    try:
        return jsonify(wms.ler_codigo(conn, request.args.get("codigo", "")))
    finally:
        conn.close()


@app.route("/api/wms/produtos")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_produtos():
    conn = wms.conectar()
    try:
        return jsonify({"produtos": wms.buscar_produtos_texto(conn, request.args.get("q", ""))})
    finally:
        conn.close()


@app.route("/api/wms/produtos/<int:produto_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_produto(produto_id):
    conn = wms.conectar()
    try:
        p = wms.obter_produto(conn, produto_id)
        if not p:
            return _wms_json_erro("Produto não encontrado.", 404)
        p["saldos"] = wms.saldos_produto(conn, produto_id)
        p["total"] = round(sum(s["quantidade"] for s in p["saldos"]), 3)
        p["movimentos"] = wms.listar_movimentos(conn, 20, produto_id=produto_id)
        return jsonify(p)
    finally:
        conn.close()


@app.route("/api/wms/produtos/manual", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_produto_manual():
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    try:
        qtd = body.get("qtd_por_caixa")
        p = wms.criar_produto_manual(conn, body.get("ean", ""), body.get("descricao", ""), body.get("embarcador", ""),
                                     body.get("unidade") or "UN", float(qtd) if qtd not in (None, "") else None)
        return jsonify({"ok": True, "produto": p})
    except (wms.ErroWMS, ValueError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/produtos/<int:produto_id>/controla-validade", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_produto_controla_validade(produto_id):
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    try:
        return jsonify({"ok": True, "produto": wms.definir_controla_validade(conn, produto_id, bool(body.get("controla", True)))})
    finally:
        conn.close()


@app.route("/api/wms/produtos/<int:produto_id>/temperatura", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_produto_temperatura(produto_id):
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    try:
        if not wms.obter_produto(conn, produto_id):
            return _wms_json_erro("Produto não encontrado.", 404)

        def _num(v):
            return None if v is None or str(v).strip() == "" else str(v).strip().replace(",", ".")
        if "temp_min" in body or "temp_max" in body:
            faixa = {"temp_min": _num(body.get("temp_min")), "temp_max": _num(body.get("temp_max"))}
        else:  # corpo sem a faixa: mantem a atual (se a temperatura continuar fria, o wms.py zera senao)
            atual = wms.obter_produto(conn, produto_id)
            faixa = {"temp_min": atual.get("temp_min"), "temp_max": atual.get("temp_max")}
        return jsonify({"ok": True, "produto": wms.definir_temperatura_produto(
            conn, produto_id, body.get("temperatura", ""), **faixa)})
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/produtos/<int:produto_id>/pesagem", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_produto_pesagem(produto_id):
    """Marca o produto como "pesar na entrada" e guarda a faixa de peso aceita (kg)."""
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    try:
        if not wms.obter_produto(conn, produto_id):
            return _wms_json_erro("Produto não encontrado.", 404)
        return jsonify({"ok": True, "produto": wms.definir_pesagem(
            conn, produto_id, body.get("pesar_entrada") is True, body.get("peso_min_kg"), body.get("peso_max_kg"))})
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


_UUID_APARELHO = re.compile(r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|x[0-9a-f]{8,40})", re.I)


def _wms_exige_uuid_do_aparelho(uuid):
    """uuid vindo do cliente só no formato que o aparelho gera (randomUUID ou 'x'+hex).
    cx-/zerar-/ps-...-reserva- são do sistema (idempotência) e não podem ser forjados."""
    if uuid in (None, ""):
        return
    if not isinstance(uuid, str) or not _UUID_APARELHO.fullmatch(uuid):
        raise wms.ErroWMS("Identificador reservado pelo sistema.")


def _wms_registrar(conn, item: dict, op: dict) -> dict:
    _wms_exige_uuid_do_aparelho(item.get("uuid"))
    # Trava: produto de embarcador que opera por caixa só muda de saldo por caixa (Inventário, Receber, Mover).
    produto = wms.obter_produto(conn, int(item.get("produto_id") or 0))
    if produto and wms_caixas.produto_usa_caixas(produto, _wms_ids_caixas()):
        raise wms.ErroWMS("Produto controlado por caixa: use Inventario, Receber ou Mover caixa.")
    if str(item.get("tipo", "")).upper() == "ENTRADA" and wms_doca.e_doca(item.get("destino")):
        _wms_exige_recebimento_liberado(conn, item)
    # A doca so esvazia pelo Guardar (que leva a reserva junto), pela separacao ou por Saida.
    if str(item.get("tipo", "")).upper() == "TRANSFERENCIA" and wms_doca.e_doca(item.get("origem")):
        raise wms.ErroWMS("Produto na doca: use Guardar.")
    return wms.registrar_movimento(
        conn, tipo=item.get("tipo", ""), produto_id=int(item.get("produto_id") or 0),
        quantidade=item.get("quantidade"), lote=item.get("lote", ""), validade=item.get("validade"),
        origem=item.get("origem"), destino=item.get("destino"), operador=op, uuid=item.get("uuid"),
        observacao=item.get("observacao", ""), dispositivo=(request.user_agent.string or "")[:80],
        criado_em=item.get("criado_em"))


@app.route("/api/wms/movimentos", methods=["GET"])
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_movimentos():
    conn = wms.conectar()
    try:
        return jsonify({"movimentos": wms.listar_movimentos(
            conn, request.args.get("limite", 50, type=int), produto_id=request.args.get("produto_id", type=int),
            posicao=request.args.get("posicao"), operador_id=request.args.get("operador_id", type=int))})
    finally:
        conn.close()


@app.route("/api/wms/movimentos", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_registrar_movimento():
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    try:
        m = _wms_registrar(conn, body, op)
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()
    return jsonify({"ok": True, "movimento": m})


@app.route("/api/wms/movimentos/lote", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_movimentos_lote():
    """Reenvio da fila offline: cada item leva o uuid gerado no aparelho e o
    operador que estava logado na hora; o servidor ignora uuid repetido."""
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    resultados = []
    try:
        for item in body.get("movimentos") or []:
            op_item = item.get("operador") if isinstance(item.get("operador"), dict) and item["operador"].get("id") else op
            try:
                m = _wms_registrar(conn, item, op_item)
                resultados.append({"uuid": item.get("uuid"), "ok": True, "movimento": m})
            except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
                resultados.append({"uuid": item.get("uuid"), "ok": False, "erro": str(e)})
    finally:
        conn.close()
    return jsonify({"resultados": resultados})


@app.route("/api/wms/posicoes")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_posicoes():
    conn = wms.conectar()
    try:
        return jsonify({"posicoes": wms.listar_posicoes(conn, request.args.get("area"),
                                                        apenas_ativas=request.args.get("todas") != "1")})
    finally:
        conn.close()


@app.route("/api/wms/posicoes/<codigo>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_posicao(codigo):
    conn = wms.conectar()
    try:
        p = wms.obter_posicao(conn, codigo)
        if not p:
            return _wms_json_erro("Posição não existe.", 404)
        p["conteudo"] = wms.conteudo_posicao(conn, p["codigo"])
        p["movimentos"] = wms.listar_movimentos(conn, 20, posicao=p["codigo"])
        return jsonify(p)
    finally:
        conn.close()


@app.route("/api/wms/posicoes", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_criar_posicao():
    body = request.get_json(force=True) or {}
    op = _wms_operador_atual()
    conn = wms.conectar()
    try:
        p = wms.criar_posicao(conn, body.get("codigo", ""), (op or {}).get("nome") or session.get("usuario"))
        return jsonify({"ok": True, "posicao": p})
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/posicoes/<codigo>/ativo", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_posicao_ativo(codigo):
    body = request.get_json(force=True) or {}
    conn = wms.conectar()
    try:
        return jsonify({"ok": True, "posicao": wms.desativar_posicao(conn, codigo, bool(body.get("ativo", False)))})
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/posicoes/<codigo>", methods=["DELETE"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_excluir_posicao(codigo):
    """Exclui de verdade uma posição VAZIA (sem saldo). Mesmo nível de quem
    pode desativar; a regra de "vazia" fica em wms.excluir_posicao."""
    conn = wms.conectar()
    try:
        return jsonify({"ok": True, "posicao": wms.excluir_posicao(conn, codigo)})
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/areas", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_criar_area():
    """Cria (ou atualiza) uma área e, opcionalmente, gera as posições em
    lote: estantes × níveis + pallets."""
    body = request.get_json(force=True) or {}
    op = _wms_operador_atual()
    conn = wms.conectar()
    try:
        area = wms.criar_area(conn, body.get("codigo", ""), body.get("tipo", "CONTAINER"), body.get("nome"), body.get("temperatura"))
        geradas = wms.gerar_posicoes(conn, area["codigo"], body.get("estantes") or 0, body.get("niveis") or 0,
                                     body.get("pallets") or 0, (op or {}).get("nome") or session.get("usuario"))
        return jsonify({"ok": True, "area": area, "geradas": geradas, "areas": wms.listar_areas(conn)})
    except (wms.ErroWMS, ValueError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


# ── WMS fase 2: pedidos com reserva por lote, telas (Hugo 22/09) ──────────
# Modulo de dados em wms_pedidos.py (Tasks 1-9, sem interface). Aqui so HTTP.
# Rotas de leitura (_NIVEIS_WMS_CONSULTA) servem tanto o app do galpao
# (aba Separar) quanto a tela da equipe (/wms/estoque). Trocar lote e
# registrar/enderecar recebimento continuam _NIVEIS_WMS (quem opera).

@app.route("/api/wms/pedidos")
@requer_auth(niveis=_NIVEIS_WMS_CONSULTA)
def api_wms_pedidos():
    conn = wms_pedidos.conectar()
    try:
        return jsonify({"pedidos": wms_pedidos.listar_pedidos_wms(
            conn, estado=request.args.get("estado"), limite=request.args.get("limite", 50, type=int))})
    finally:
        conn.close()


@app.route("/api/wms/pedidos/<int:pedido_id>")
@requer_auth(niveis=_NIVEIS_WMS_CONSULTA)
def api_wms_pedido(pedido_id):
    conn = wms_pedidos.conectar()
    try:
        pedido = conn.execute("SELECT * FROM wms_pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if not pedido:
            return _wms_json_erro("Pedido não encontrado.", 404)
        itens = [dict(r) for r in conn.execute(
            "SELECT * FROM wms_pedido_itens WHERE pedido_id = ? ORDER BY linha", (pedido_id,))]
        return jsonify({"pedido": dict(pedido), "itens": itens,
                        "separacao": wms_pedidos.separacao_do_pedido(conn, pedido_id)})
    finally:
        conn.close()


@app.route("/api/wms/reservas/<int:reserva_id>/trocar-lote", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_trocar_lote(reserva_id):
    _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_pedidos.conectar()
    try:
        nova = wms_pedidos.trocar_lote_reserva(
            conn, reserva_id, body.get("posicao"), body.get("lote"), body.get("validade"))
    except (wms.ErroWMS, ValueError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()
    return jsonify({"ok": True, "reserva": nova})


@app.route("/api/wms/pendencias")
@requer_auth(niveis=_NIVEIS_WMS_CONSULTA)
def api_wms_pendencias():
    conn = wms_pedidos.conectar()
    try:
        return jsonify({"pendencias": wms_pedidos.pendencias(
            conn, request.args.get("limite", 50, type=int))})
    finally:
        conn.close()


@app.route("/api/wms/reservas-antigas")
@requer_auth(niveis=_NIVEIS_WMS_CONSULTA)
def api_wms_reservas_antigas():
    """Reserva ATIVA parada ha muitos dias -- sintoma de baixa que nunca
    veio (ver wms_pedidos.reservas_antigas). O corte em dias vem do
    config.yaml (wms.reserva_antiga_dias); sem a chave vale o padrao do
    modulo, e mudar la nao exige deploy."""
    dias = (_carregar_config().get("wms", {}) or {}).get(
        "reserva_antiga_dias", wms_pedidos.RESERVA_ANTIGA_DIAS)
    try:
        dias = int(dias)
    except (TypeError, ValueError):
        dias = wms_pedidos.RESERVA_ANTIGA_DIAS
    conn = wms_pedidos.conectar()
    try:
        return jsonify({"dias": dias, "pedidos": wms_pedidos.reservas_antigas(
            conn, dias, limite=request.args.get("limite", 50, type=int))})
    finally:
        conn.close()


@app.route("/api/wms/pedidos/<int:pedido_id>/liberar-reservas", methods=["POST"])
@requer_auth(niveis=("total", "operador"))
@exige_mesma_origem
def api_wms_liberar_reservas(pedido_id):
    """
    Saída manual pra reserva que escapou das duas varreduras automáticas
    (a baixa do que já foi expedido e a liberação do que sumiu da Stokki).
    Devolve o que está reservado pro disponível.

    Escrita de equipe interna ("total"/"operador"): nem "leitura" nem o
    aparelho do galpão ("galpao") liberam reserva. O motivo é obrigatório
    e fica gravado no pedido junto com quem pediu -- liberar por engano
    devolve ao disponível mercadoria que já foi embora, e seis meses
    depois "por que este pedido está CANCELADO" precisa ter resposta.
    """
    body = request.get_json(force=True) or {}
    motivo = " ".join(str(body.get("motivo") or "").split())
    if not motivo:
        return _wms_json_erro("Diga o motivo da liberação -- ele fica gravado no pedido.")
    conn = wms_pedidos.conectar()
    try:
        pedido = conn.execute("SELECT * FROM wms_pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if not pedido:
            return _wms_json_erro("Pedido não encontrado.", 404)
        quem = session.get("usuario") or "equipe"
        liberadas = wms_pedidos.cancelar_reservas(
            conn, pedido_id, f"Liberado manualmente por {quem}: {motivo}")
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "liberadas": liberadas, "codigo_ps": pedido["codigo_ps"]})


@app.route("/api/wms/produtos/<int:produto_id>/saldo")
@requer_auth(niveis=_NIVEIS_WMS_CONSULTA)
def api_wms_produto_saldo(produto_id):
    conn = wms_pedidos.conectar()
    try:
        return jsonify({"lotes": wms_pedidos.disponivel_por_lote(conn, produto_id)})
    finally:
        conn.close()


@app.route("/api/wms/recebimentos")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_recebimentos():
    """Recebimentos esperados (Task 8) pra aba Receber do app do galpao.
    Sem ?estado, so mostra ESPERADO -- o que falta enderecar."""
    conn = wms_pedidos.conectar()
    try:
        estado = request.args.get("estado", "ESPERADO")
        sql = ("SELECT r.*, (SELECT COUNT(*) FROM wms_recebimento_itens i "
               "WHERE i.recebimento_id = r.id) AS itens FROM wms_recebimentos r")
        params = []
        if estado and estado != "TODOS":
            sql += " WHERE r.estado = ?"
            params.append(estado)
        sql += " ORDER BY r.id DESC LIMIT ?"
        # 200 (era 50): com os #PE de todos os embarcadores (02/12) os abertos passam de 50 e os mais antigos sumiam da tela
        params.append(request.args.get("limite", 200, type=int))
        rows = conn.execute(sql, params).fetchall()
        wms_chegada.garantir_tabelas(conn)
        etapas = _wms_ids_etapas()   # uma leitura do config por requisicao, nao por linha
        todos = _wms_receber_todos()
        recebimentos = []
        for r in rows:
            d = dict(r)
            _wms_marcar_chegada(conn, d, etapas, todos)
            recebimentos.append(d)
        return jsonify({"recebimentos": recebimentos})
    finally:
        conn.close()


@app.route("/api/wms/recebimentos/<int:recebimento_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_recebimento(recebimento_id):
    conn = wms_pedidos.conectar()
    try:
        rec = conn.execute("SELECT * FROM wms_recebimentos WHERE id = ?", (recebimento_id,)).fetchone()
        if not rec:
            return _wms_json_erro("Recebimento não encontrado.", 404)
        # A unidade vem do produto do catálogo (wms_recebimento_itens não tem
        # essa coluna -- a tela mostrava "undefined" no rótulo da quantidade).
        itens = wms_pedidos.itens_do_recebimento(conn, recebimento_id)
        com_caixas = _wms_ids_caixas()
        com_etapas = _wms_ids_etapas()
        for it in itens:
            produto = wms.obter_produto(conn, int(it.get("produto_id") or 0))
            it["usa_caixas"] = bool(produto and wms_caixas.produto_usa_caixas(produto, com_caixas))
            it["usa_etapas"] = bool(produto and produto.get("embarcador_id") in com_etapas)
            # pesagem na entrada: marca e faixa do produto (a tela troca a contagem por peso + etiqueta)
            it["pesar_entrada"] = bool(produto and produto.get("pesar_entrada"))
            it["peso_min_kg"] = produto.get("peso_min_kg") if produto else None
            it["peso_max_kg"] = produto.get("peso_max_kg") if produto else None
        rascunho = wms_conferencia.totais(conn, recebimento_id)   # conferido ainda nao lancado na DOCA
        pesadas = wms_conferencia.pesadas_do_recebimento(conn, recebimento_id)
        for it in itens:
            it["registrado"] = rascunho.get(it["id"], {"quantidade": 0.0, "caixas": 0})
            it["pesadas"] = pesadas.get(it["id"], [])
        wms_chegada.garantir_tabelas(conn)
        recebimento = dict(rec)
        _wms_marcar_chegada(conn, recebimento, com_etapas, _wms_receber_todos())
        return jsonify({"recebimento": recebimento, "itens": itens})
    finally:
        conn.close()


# ── Receber: checklist da chegada do caminhao ──────────────────────────────
# Regras em wms_chegada.py; avisos em wms_chegada_avisos.py. Aqui so HTTP.

def _wms_chegada_conn():
    conn = wms_caixas.conectar()
    wms_chegada.garantir_tabelas(conn)
    return conn


def _wms_chegada_json(conn, chegada_id) -> dict:
    c = wms_chegada.detalhe(conn, chegada_id)
    ids = [r["id"] for r in c["recebimentos"]]
    config = _carregar_config() or {}
    classes = wms_chegada.classes_da_carga(conn, ids)
    return {"chegada": c, "classes": classes,
            "faixas": {k: list(wms_chegada.faixa_da_carga(conn, ids, k, config)) for k in classes}}


def _wms_usuario() -> str:
    return session.get("usuario") or g.nivel_acesso


def _wms_tentar(log_nome: str, fn, *args):
    """Aviso por e-mail nunca desfaz a decisao ja gravada: falha vira log e None."""
    try:
        return fn(*args)
    except Exception:
        logging.getLogger(__name__).exception("chegada: aviso %s falhou", log_nome)
        return None


# ── Receber: leitor de DANFE (NF tem Pedido de Entrada?) ────────────────────
# Regras e avisos em wms_danfe.py. Aqui so HTTP.

@app.route("/api/wms/danfe/ler", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_danfe_ler():
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = _wms_chegada_conn()
    try:
        return jsonify(wms_danfe.ler(conn, body.get("chave"), op["nome"], _carregar_config() or {}))
    except wms_danfe.ErroDanfe as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/danfe/seguradas")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_danfe_seguradas():
    conn = _wms_chegada_conn()
    try:
        return jsonify({"seguradas": wms_danfe.seguradas(conn)})
    finally:
        conn.close()


@app.route("/api/wms/danfe/<int:leitura_id>/liberar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_danfe_liberar(leitura_id):
    body = request.get_json(force=True) or {}
    conn = _wms_chegada_conn()
    try:
        return jsonify({"leitura": wms_danfe.liberar(conn, leitura_id, body.get("texto"), _wms_usuario())})
    except wms_danfe.ErroDanfe as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/chegadas", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_chegada_abrir():
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = _wms_chegada_conn()
    try:
        c = wms_chegada.abrir(conn, uuid=str(body.get("uuid") or ""),
                              recebimento_ids=body.get("recebimento_ids") or [], operador=op)
        return jsonify(_wms_chegada_json(conn, c["id"]))
    except (wms_chegada.ErroChegada, ValueError, TypeError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/chegadas/<int:chegada_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_chegada(chegada_id):
    conn = _wms_chegada_conn()
    try:
        return jsonify(_wms_chegada_json(conn, chegada_id))
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e, 404)
    finally:
        conn.close()


@app.route("/api/wms/chegadas/<int:chegada_id>", methods=["DELETE"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_chegada_descartar(chegada_id):
    """Descarta o checklist em rascunho (o recebimento volta para o Receber)."""
    op = _wms_exige_operador()
    conn = _wms_chegada_conn()
    try:
        wms_chegada.descartar(conn, chegada_id, op, pasta=_wms_pasta_chegadas())
        return jsonify({"ok": True})
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/chegadas/<int:chegada_id>/fotos", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_chegada_foto_enviar(chegada_id):
    _wms_exige_operador()
    arquivo = request.files.get("foto")
    conteudo = arquivo.read(wms_chegada.MAX_FOTO_BYTES + 1) if arquivo else b""
    conn = _wms_chegada_conn()
    try:
        foto = wms_chegada.salvar_foto(conn, chegada_id, request.form.get("tipo", ""), conteudo,
                                       pasta=_wms_pasta_chegadas())
        return jsonify({"foto": foto})
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/ler-etiqueta", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_ler_etiqueta():
    """Conferir Recebimento: foto da etiqueta -> lote e validade para PREENCHER os campos.
    Nao grava nada; o operador confere e corrige antes de registrar. Falha vira
    {"ok": false, "motivo"} (200), nunca 500: a digitacao manual continua valendo."""
    arquivo = request.files.get("foto")
    conteudo = arquivo.read(wms_leitura_etiqueta.MAX_FOTO_BYTES + 1) if arquivo else b""
    return jsonify(wms_leitura_etiqueta.ler_etiqueta(wms_leitura_etiqueta.config_leitura(_carregar_config()), conteudo))


@app.route("/api/wms/chegadas/<int:chegada_id>/fotos/<int:foto_id>", methods=["DELETE"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_chegada_foto_remover(chegada_id, foto_id):
    _wms_exige_operador()
    conn = _wms_chegada_conn()
    try:
        wms_chegada.remover_foto(conn, chegada_id, foto_id, pasta=_wms_pasta_chegadas())
        return jsonify({"ok": True})
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/wms/chegadas/<int:chegada_id>/foto/<int:foto_id>")
@requer_auth(niveis=_NIVEIS_WMS_CONSULTA)
def wms_chegada_foto(chegada_id, foto_id):
    conn = _wms_chegada_conn()
    try:
        caminho = wms_chegada.caminho_foto(conn, chegada_id, foto_id, pasta=_wms_pasta_chegadas())
    except wms_chegada.ErroChegada:
        abort(404)
    finally:
        conn.close()
    if not caminho.is_file():
        abort(404)
    return send_file(caminho, mimetype="image/jpeg", max_age=3600)


@app.route("/api/wms/chegadas/<int:chegada_id>/concluir", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_chegada_concluir(chegada_id):
    op = _wms_exige_operador()
    dados = request.get_json(force=True) or {}
    config = _carregar_config() or {}
    conn = _wms_chegada_conn()
    try:
        r = wms_chegada.concluir(conn, chegada_id, dados, config, op)
        # a conclusao ja esta gravada: falha de e-mail so vira log
        escritorio = {}
        if r["fora_da_faixa"]:
            escritorio["TEMPERATURA"] = _wms_tentar("TEMPERATURA", wms_chegada_avisos.avisar_escritorio,
                                                    conn, chegada_id, config, "TEMPERATURA")
        if r["avaria"]:
            escritorio["AVARIA"] = _wms_tentar("AVARIA", wms_chegada_avisos.avisar_escritorio,
                                               conn, chegada_id, config, "AVARIA")
        cliente = None
        if r["chegada"]["estado"] == "LIBERADA":
            cliente = _wms_tentar("cliente", wms_chegada_avisos.avisar_cliente_chegada, conn, chegada_id, config)
        return jsonify({**r, "avisos": {"escritorio": escritorio or None, "cliente": cliente}})
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/wms/chegadas/<int:chegada_id>/relatorio.pdf")
@requer_auth(niveis=_NIVEIS_WMS_CONSULTA)
def wms_chegada_relatorio(chegada_id):
    conn = _wms_chegada_conn()
    try:
        pdf = wms_chegada_pdf.do_banco(conn, chegada_id, pasta=_wms_pasta_chegadas())
    except wms_chegada.ErroChegada:
        abort(404)
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="chegada-{chegada_id}.pdf"'})


@app.route("/api/wms/chegadas/<int:chegada_id>/pedir-liberacao", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_chegada_pedir_liberacao(chegada_id):
    from portal_cliente import chamados, link_liberacao
    config = _carregar_config() or {}
    segredo = (config.get("portal_cliente") or {}).get("secret_key")
    conn = _wms_chegada_conn()
    try:
        if wms_chegada.detalhe(conn, chegada_id)["estado"] != "AGUARDANDO_ESCRITORIO":
            raise wms_chegada.ErroChegada(wms_chegada.MSG_NAO_AGUARDA)
        if not segredo:
            return _wms_json_erro("Portal sem secret_key: não dá pra gerar o link de liberação.")
        link = link_liberacao.url(chegada_id, segredo, chamados.url_base(config))
        envio = wms_chegada_avisos.pedir_liberacao(conn, chegada_id, config, link)
        return jsonify({"link": link, "envio": envio})
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/chegadas/<int:chegada_id>/liberar-por-fora", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_chegada_liberar_por_fora(chegada_id):
    body = request.get_json(force=True) or {}
    config = _carregar_config() or {}
    conn = _wms_chegada_conn()
    try:
        c = wms_chegada.liberar_por_fora(conn, chegada_id, body.get("texto"), _wms_usuario())
        _wms_tentar("cliente", wms_chegada_avisos.avisar_cliente_chegada, conn, chegada_id, config)
        return jsonify({"chegada": c})
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/chegadas/<int:chegada_id>/nao-receber", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_wms_chegada_nao_receber(chegada_id):
    body = request.get_json(force=True) or {}
    conn = _wms_chegada_conn()
    try:
        return jsonify({"chegada": wms_chegada.nao_receber(conn, chegada_id, body.get("motivo"), _wms_usuario())})
    except wms_chegada.ErroChegada as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/caixas", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_caixas_criar():
    com_caixas = _wms_ids_caixas()
    if not com_caixas:
        return _wms_json_erro("Caixas desligadas (wms.caixas_ativo).")
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_caixas.conectar()
    try:
        qtd_un = body.get("qtd_un")
        produto_id = int(body.get("produto_id") or 0)
        produto = wms.obter_produto(conn, produto_id)
        if produto and not wms_caixas.produto_usa_caixas(produto, com_caixas):
            return _wms_json_erro("Produto fora do piloto: use Movimentos.")
        r = wms_caixas.criar_caixas(
            conn, produto_id=produto_id, lote=body.get("lote", ""),
            validade=body.get("validade"), qtd_un=float(qtd_un) if qtd_un not in (None, "") else None,
            quantidade=body.get("quantidade"), operador=op)
        return jsonify(r)
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/caixas/<serial>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_caixa(serial):
    conn = wms_caixas.conectar()
    try:
        caixa = wms_caixas.obter_caixa(conn, serial)
        if not caixa:
            return _wms_json_erro("Caixa nao encontrada.", 404)
        return jsonify({"caixa": caixa})
    finally:
        conn.close()


@app.route("/api/wms/caixas/<serial>/ativar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_caixa_ativar(serial):
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_caixas.conectar()
    try:
        rec_id, item_id = body.get("recebimento_id"), body.get("item_id")
        posicao = body.get("posicao", "")
        if rec_id not in (None, ""):
            barrado = _wms_trava_chegada(conn, int(rec_id))
            if barrado:
                return barrado
            caixa = wms_caixas.obter_caixa(conn, serial)
            produto = wms.obter_produto(conn, caixa["produto_id"]) if caixa else None
            if produto and produto.get("embarcador_id") in _wms_ids_etapas():
                posicao = wms_doca.garantir_doca(conn)   # etapas: a conferência lança na doca
        r = wms_caixas.ativar_caixa(
            conn, serial, posicao, operador=op,
            recebimento_id=int(rec_id) if rec_id not in (None, "") else None,
            item_id=int(item_id) if item_id not in (None, "") else None,
            dispositivo=(request.user_agent.string or "")[:80], criado_em=body.get("criado_em"),
            confirmar_sobra=body.get("confirmar_sobra") is True)
        return jsonify({"caixa": r["caixa"], "duplicado": r["duplicado"]})
    except wms_caixas.SobraRecebimento as e:
        return jsonify({"erro": str(e), "sobra": e.dados}), 409
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/guarda/fila")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_guarda_fila():
    conn = wms_doca.conectar()
    try:
        return jsonify({"itens": wms_doca.fila_guarda(conn)})
    finally:
        conn.close()


@app.route("/api/wms/guarda/item")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_guarda_item():
    conn = wms_doca.conectar()
    try:
        try:
            produto_id = int(request.args.get("produto_id") or 0)
        except ValueError:
            produto_id = 0
        lote = " ".join((request.args.get("lote") or "").split()).upper()
        validade = request.args.get("validade") or ""
        item = next((i for i in wms_doca.fila_guarda(conn)
                     if i["produto_id"] == produto_id and i["lote"] == lote and i["validade"] == validade), None)
        if not item:
            return _wms_json_erro("Item não está na fila de guarda.", 404)
        marcas = ",".join("?" * len(wms_caixas.NO_SALDO))
        caixas = [dict(r) for r in conn.execute(
            f"SELECT serial, qtd_un, situacao FROM wms_caixas WHERE posicao = ? AND produto_id = ? "
            f"AND lote = ? AND COALESCE(validade, '') = ? AND situacao IN ({marcas}) ORDER BY serial",
            (wms_doca.DOCA_POSICAO, produto_id, lote, validade, *wms_caixas.NO_SALDO))]
        return jsonify({"item": item, "caixas": caixas,
                        "sugestoes": wms_doca.sugerir_posicoes(conn, produto_id, lote, validade)})
    finally:
        conn.close()


@app.route("/api/wms/guarda/guardar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_guarda_guardar():
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_doca.conectar()
    try:
        _wms_exige_uuid_do_aparelho(body.get("uuid"))
        quantidade = body.get("quantidade")
        r = wms_doca.guardar(
            conn, produto_id=int(body.get("produto_id") or 0), lote=body.get("lote", ""),
            validade=body.get("validade") or None, destino=body.get("destino", ""),
            uuid=body.get("uuid") or "", operador=op,
            quantidade=float(quantidade) if quantidade not in (None, "") else None,
            seriais=body.get("seriais"), confirmar_temperatura=body.get("confirmar_temperatura") is True)
        return jsonify(r)
    except wms_doca.TemperaturaDiferente as e:
        return jsonify({"erro": str(e), "temperatura": e.dados}), 409
    except wms_doca.GuardaJaFeita as e:
        return jsonify({"erro": str(e), "guarda_ja_feita": e.dados}), 409
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/caixas/<serial>/mover", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_caixa_mover(serial):
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_caixas.conectar()
    try:
        _wms_exige_uuid_do_aparelho(body.get("uuid"))
        caixa = wms_caixas.obter_caixa(conn, serial)
        if caixa and wms_doca.e_doca(caixa["posicao"]):   # sair da doca e pelo Guardar (leva a reserva)
            return _wms_json_erro("Caixa na doca: use Guardar.")
        r = wms_caixas.mover_caixa(conn, serial, body.get("destino", ""), uuid=body.get("uuid") or "", operador=op)
        return jsonify({"ok": True, "caixa": r["caixa"], "duplicado": r["duplicado"]})
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/caixas/<serial>/cancelar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_caixa_cancelar(serial):
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_caixas.conectar()
    try:
        r = wms_caixas.cancelar_caixa(conn, serial, body.get("motivo", ""), operador=op)
        return jsonify({"ok": True, "caixa": r["caixa"], "duplicado": r["duplicado"]})
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/recebimentos/<int:recebimento_id>/itens/<int:item_id>/enderecar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_recebimento_enderecar_item(recebimento_id, item_id):
    """
    Chamada depois que a ENTRADA em si ja foi aceita por /api/wms/movimentos
    (esta rota nao move estoque, so contabiliza o quanto desta linha do
    recebimento ja foi endereçado). Soma ao qtd_enderecada da linha; não
    fecha o recebimento (desde 02/11 só o botão Encerrar recebimento fecha).

    Idempotente pelo `uuid` do movimento de ENTRADA que o aparelho já
    mandou: resposta perdida + nova tentativa não conta duas vezes (a
    lógica está em wms_pedidos.contabilizar_enderecamento).

    registrar_recebimento (Task 8) nunca reverte ENDERECADO pra ESPERADO;
    esta rota so anda pra frente, pelo mesmo motivo.
    """
    _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_pedidos.conectar()
    try:
        barrado = _wms_trava_chegada(conn, recebimento_id)
        if barrado:
            return barrado
        r = wms_pedidos.contabilizar_enderecamento(
            conn, recebimento_id, item_id, body.get("qtd") or 0, body.get("uuid") or "")
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()
    return jsonify({"ok": True, "item": r["item"], "recebimento": r["recebimento"],
                    "duplicado": r["duplicado"]})


def _wms_conferencia_chamar(recebimento_id, funcao):
    """Conferencia cega: o rascunho nao mexe em estoque. Roda funcao(conn) e devolve JSON."""
    _wms_exige_operador()
    conn = wms_caixas.conectar()
    try:
        barrado = _wms_trava_chegada(conn, recebimento_id)
        if barrado:
            return barrado
        return jsonify(dict(funcao(conn) or {}, ok=True))
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/recebimentos/<int:recebimento_id>/conferencia/itens/<int:item_id>", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_conferencia_quantidade(recebimento_id, item_id):
    body = request.get_json(force=True) or {}
    _wms_exige_uuid_do_aparelho(body.get("uuid"))
    return _wms_conferencia_chamar(recebimento_id, lambda conn: wms_conferencia.registrar_quantidade(
        conn, recebimento_id, item_id, body.get("quantidade"), body.get("lote", ""),
        body.get("validade"), body.get("uuid")))


@app.route("/api/wms/recebimentos/<int:recebimento_id>/conferencia/itens/<int:item_id>/caixa", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_conferencia_caixa(recebimento_id, item_id):
    body = request.get_json(force=True) or {}
    return _wms_conferencia_chamar(recebimento_id, lambda conn: wms_conferencia.registrar_caixa(
        conn, recebimento_id, item_id, str(body.get("serial") or "")))


def _wms_pesada_chamar(recebimento_id, funcao):
    """Pesagem na conferencia cega: exige operador e a trava do Receber; roda funcao(conn, operador)."""
    op = _wms_exige_operador()
    conn = wms_caixas.conectar()
    try:
        barrado = _wms_trava_chegada(conn, recebimento_id)
        if barrado:
            return barrado
        return jsonify(dict(funcao(conn, op) or {}, ok=True))
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/recebimentos/<int:recebimento_id>/conferencia/itens/<int:item_id>/pesada", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_conferencia_pesada(recebimento_id, item_id):
    """Pesa UMA unidade: cria a caixa com o peso, enfileira a etiqueta e conta na conferencia.
    Idempotente pelo uuid do aparelho (duplicado=true). A tela baixa o PDF em pdf_url e manda pra ponte."""
    body = request.get_json(force=True) or {}

    def _pesar(conn, op):
        _wms_exige_uuid_do_aparelho(body.get("uuid"))
        r = wms_conferencia.registrar_pesada(
            conn, recebimento_id, item_id, body.get("peso_kg"), str(body.get("uuid") or ""),
            str(body.get("lote") or ""), body.get("validade") or None, operador=op)
        r["pdf_url"] = url_for("api_wms_pesada_pdf", impressao_id=r["impressao_id"])
        return r
    return _wms_pesada_chamar(recebimento_id, _pesar)


@app.route("/api/wms/recebimentos/<int:recebimento_id>/conferencia/itens/<int:item_id>/pesada/cancelar",
           methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_conferencia_pesada_cancelar(recebimento_id, item_id):
    """Cancela so a pesada errada (a caixa e a etiqueta pendente); as outras do item ficam."""
    body = request.get_json(force=True) or {}
    return _wms_pesada_chamar(recebimento_id, lambda conn, op: wms_conferencia.cancelar_pesada(
        conn, recebimento_id, item_id, str(body.get("serial") or ""), operador=op))


def _wms_trabalho_de_pesada(conn, impressao_id):
    """Trabalho da fila que e etiqueta de caixa pesada; 404 se nao existe, ErroWMS se for de outra coisa."""
    trabalho = wms_fila_impressao.obter(conn, impressao_id)
    if trabalho is None:
        abort(404, "Pedido de impressão não encontrado.")
    marcas = ",".join("?" for _ in trabalho["itens"])
    pesadas = conn.execute(f"SELECT COUNT(*) FROM wms_caixas WHERE uuid_pesada IS NOT NULL AND serial IN ({marcas})",
                           tuple(trabalho["itens"])).fetchone()[0]
    if trabalho["tipo"] != "CAIXA" or pesadas != len(trabalho["itens"]):
        raise wms.ErroWMS("Esse trabalho de impressão não é de pesagem.")
    return trabalho


@app.route("/api/wms/pesadas/pdf/<int:impressao_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_pesada_pdf(impressao_id):
    """PDF da etiqueta da pesada, com a calibracao da Elgin (config wms.etiqueta_*), pra tela mandar a ponte."""
    orientacao, margem, dx, dy = _params_pdf_etiqueta()
    conn = wms_caixas.conectar()
    try:
        trabalho = _wms_trabalho_de_pesada(conn, impressao_id)
        pdf = wms_etiqueta_produto.gerar_pdf_caixas(conn, trabalho["itens"], orientacao=orientacao,
                                                    margem_mm=margem, desloc_x_mm=dx, desloc_y_mm=dy)
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=pesada-{impressao_id}.pdf"})


@app.route("/api/wms/pesadas/impresso", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_pesada_impresso():
    """A ponte imprimiu: marca o trabalho como IMPRESSO (so trabalho de pesagem)."""
    op = _wms_exige_operador()
    try:
        impressao_id = int((request.get_json(force=True) or {}).get("impressao_id"))
    except (TypeError, ValueError):
        return _wms_json_erro("Informe o trabalho de impressão.")
    conn = wms_caixas.conectar()
    try:
        _wms_trabalho_de_pesada(conn, impressao_id)
        return jsonify({"ok": True, "trabalho": wms_fila_impressao.marcar_impresso(conn, impressao_id, op["nome"])})
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()


@app.route("/api/wms/recebimentos/<int:recebimento_id>/conferencia/itens/<int:item_id>/limpar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_conferencia_limpar(recebimento_id, item_id):
    """Recontagem do item: apaga o registro da linha."""
    return _wms_conferencia_chamar(recebimento_id, lambda conn: wms_conferencia.limpar_item(conn, recebimento_id, item_id))


@app.route("/api/wms/recebimentos/<int:recebimento_id>/encerramento")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_recebimento_encerramento(recebimento_id):
    """Tabela da tela de encerramento: anunciado x recebido por linha (recebido inclui o conferido
    ainda nao lancado na DOCA)."""
    conn = wms_pedidos.conectar()
    try:
        return jsonify(wms_pedidos.resumo_encerramento(conn, recebimento_id, wms_conferencia.totais(conn, recebimento_id)))
    except wms.ErroWMS as e:
        return _wms_json_erro(e, 404)
    finally:
        conn.close()


@app.route("/api/wms/recebimentos/<int:recebimento_id>/encerrar", methods=["POST"])
@app.route("/api/wms/recebimentos/<int:recebimento_id>/encerrar-divergencia", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_recebimento_encerrar_divergencia(recebimento_id):
    """
    Botão "Encerrar recebimento" (desde 02/11 o único jeito de fechar: o
    recebimento não fecha mais sozinho). Sem falta vira ENDERECADO; com
    falta encerra assumindo a falta e manda o relatório pro cliente.

    NÃO mexe em estoque: o que chegou já entrou pelas ENTRADAs do
    endereçamento e o que faltou nunca existiu.

    O e-mail vai DEPOIS do encerramento, que já está commitado: falha de
    SMTP não pode desfazer a conferência do galpão. O resultado do envio
    volta no JSON pra tela poder dizer a verdade ao operador (e o e-mail
    nasce redirecionado pro interno enquanto o Hugo não ligar o envio
    real -- ver wms_faltas_recebimento).

    Se o envio falhar, NÃO há reenvio automático: quem remanda é a equipe,
    por `wms_faltas_recebimento.py --listar/--reenviar`. A falta fica
    congelada em falta_un, então o relatório é remontado idêntico depois.

    Repetir a chamada (resposta perdida no tablet, o operador aperta de
    novo) é SUCESSO, não erro: o trabalho dele já está gravado. Nesse caso
    a rota ainda tenta o e-mail -- se o primeiro deu certo, a idempotência
    segura; se falhou, esta é uma segunda chance de graça.
    """
    op = _wms_exige_operador()
    body = request.get_json(force=True) or {}
    conn = wms_pedidos.conectar()
    try:
        barrado = _wms_trava_chegada(conn, recebimento_id)
        # Carga que nao veio ou foi recusada (sem chegada viva): o escritorio encerra; o galpao nao.
        if barrado and not (g.nivel_acesso in _NIVEIS_WMS_ADMIN
                            and wms_chegada.estado_do_recebimento(conn, recebimento_id) == "SEM_CHEGADA"):
            return barrado
        ja_encerrado = False
        try:
            # conferencia cega: so agora o contado entra na DOCA (idempotente; sem rascunho nao faz nada)
            wms_conferencia.aplicar(conn, recebimento_id, operador=op, dispositivo=(request.user_agent.string or "")[:80])
            r = wms_pedidos.encerrar_recebimento(
                conn, recebimento_id, body.get("observacao") or "", operador=op)
        except (wms.ErroWMS, ValueError) as e:
            rec = conn.execute("SELECT * FROM wms_recebimentos WHERE id = ?", (recebimento_id,)).fetchone()
            if not (rec and rec["estado"] in ("DIVERGENCIA", "ENDERECADO")):
                return _wms_json_erro(e)
            ja_encerrado = True
            r = {"recebimento": dict(rec),
                 "faltas": wms_pedidos.faltas_congeladas(conn, recebimento_id)}
        envio = {"enviado": False, "motivo": "sem_falta"}
        if r["recebimento"]["estado"] == "DIVERGENCIA":
            try:
                envio = wms_faltas_recebimento.notificar_faltas(conn, recebimento_id, _carregar_config())
            except Exception as e:  # noqa: BLE001 -- e-mail nunca derruba o encerramento
                logging.getLogger(__name__).exception("Falha no relatório de faltas do recebimento %s", recebimento_id)
                envio = {"enviado": False, "motivo": "erro_inesperado", "detalhe": str(e)}
        try:
            sys.path.insert(0, str(_RAIZ / "portal_cliente")) if str(_RAIZ / "portal_cliente") not in sys.path else None
            import entradas as portal_entradas
            portal_entradas.sincronizar_status(conn)   # nos dois desfechos (ENDERECADO e DIVERGENCIA)
        except Exception:  # noqa: BLE001 -- o portal nunca derruba o encerramento
            logging.getLogger(__name__).exception("sincronizar_status do portal falhou no recebimento %s", recebimento_id)
    finally:
        conn.close()
    return jsonify({"ok": True, "ja_encerrado": ja_encerrado, "recebimento": r["recebimento"],
                    "faltas": r["faltas"], "envio": envio})


@app.route("/wms/etiqueta-produto.pdf")
@requer_auth(niveis=_NIVEIS_WMS)
def wms_etiqueta_produto_pdf():
    """PDF da etiqueta de mercadoria (produto + lote + validade, QR FL|...),
    imprimida na aba Receber. Mesma calibracao de midia da etiqueta de
    posicao vizinha (config.yaml wms.etiqueta_*) -- ver wms_etiquetas_pdf."""
    conn = wms_pedidos.conectar()
    cfg_wms = _carregar_config().get("wms", {}) or {}
    orientacao = request.args.get("orientacao") or cfg_wms.get("etiqueta_orientacao") or "paisagem"
    padrao = {"margem": cfg_wms.get("etiqueta_margem_mm", 0), "dx": cfg_wms.get("etiqueta_dx_mm", 0),
              "dy": cfg_wms.get("etiqueta_dy_mm", 0)}

    def _mm(nome):
        bruto = request.args.get(nome)
        if bruto in (None, ""):
            bruto = padrao[nome]
        try:
            return float(str(bruto).replace(",", "."))
        except ValueError:
            abort(400, f"Parâmetro {nome} inválido.")
    margem, dx, dy = _mm("margem"), _mm("dx"), _mm("dy")
    try:
        pdf = wms_etiqueta_produto.gerar_etiquetas_produto_pdf(
            conn, request.args.get("produto_id", type=int), request.args.get("lote", ""),
            request.args.get("validade") or None, copias=request.args.get("copias", 1, type=int),
            orientacao=orientacao, margem_mm=margem, desloc_x_mm=dx, desloc_y_mm=dy)
    except wms.ErroWMS as e:
        abort(400, str(e))
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": "inline; filename=etiqueta-produto.pdf"})


# Fila de impressão das etiquetas de caixa (computador da equipe): o celular
# do galpão pede as etiquetas (wms_caixas.criar_caixas enfileira) e quem está
# no computador com a térmica abre o PDF e marca como impresso.
# ── Galpão: separação em onda, conferência cega e volumes (17/11) ─────────────
# Regras em wms_separacao.py (sem Flask). No app do galpão (/wms) o operador é o do
# PIN; as telas do escritório ficam em /ondas, FORA de /wms, pra o login do galpão
# não enxergar (a regex da tela "wms" em acesso_telas pega tudo sob /api/wms/).

def _sep_chamar(funcao):
    """Abre a conexão, chama funcao(conn) e devolve JSON; erro de regra vira 400."""
    import sqlite3
    try:
        conn = wms_separacao.conectar()
    except sqlite3.Error:
        return _wms_json_erro("Sistema ocupado agora. Tente de novo em alguns segundos.", 503)
    try:
        return jsonify(funcao(conn))
    except (wms.ErroWMS, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    except sqlite3.Error as e:
        # banco compartilhado ocupado ("database is locked") ou dois bipes iguais ao mesmo tempo:
        # o operador ve um aviso e repete, em vez de um "Erro 500"
        app.logger.warning("separacao: banco recusou a operacao: %s", e)
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return _wms_json_erro("Sistema ocupado agora. Tente de novo em alguns segundos.", 503)
    finally:
        conn.close()


def _sep_corpo() -> dict:
    corpo = request.get_json(silent=True)
    return corpo if isinstance(corpo, dict) else {}


@app.route("/api/wms/separacao/painel")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_separacao_painel():
    """O que o app do galpão mostra nas abas Separar, Conferir e Volumes."""
    com_caixas = _wms_ids_caixas()

    def _f(conn):
        soltos = []
        for emb in sorted(com_caixas):
            soltos += wms_separacao.pedidos_para_onda(conn, emb)
        ondas = wms_separacao.ondas_vivas(conn, com_caixas)
        embarcadores = []   # onda automatica: um item por embarcador que opera por caixa
        for e in _ondas_embarcadores():
            prontos = len(wms_separacao.pedidos_prontos_para_onda(conn, e["id"]))
            vivas = [{"id": o["id"], "situacao": o["situacao"], "pedidos": len(o["pedidos"])}
                     for o in ondas if o["embarcador_id"] == e["id"]]
            if prontos or vivas:
                embarcadores.append({"id": e["id"], "nome": e["nome"], "prontos": prontos, "ondas": vivas})
        return {"ondas": ondas, "embarcadores": embarcadores, "pedidos_soltos": soltos,
                "conferir": wms_separacao.pedidos_para_conferir(conn, com_caixas),
                "volumes": wms_separacao.pedidos_para_volumes(conn, com_caixas)}
    return _sep_chamar(_f)


@app.route("/api/wms/separacao/ondas/pedido/<int:pedido_id>", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_onda_de_um_pedido(pedido_id):
    op = _wms_exige_operador()
    return _sep_chamar(lambda conn: {"onda_id": wms_separacao.onda_de_um_pedido(conn, pedido_id, op)})


@app.route("/api/wms/separacao/ondas/embarcador/<int:embarcador_id>", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_onda_do_embarcador(embarcador_id):
    """Onda automatica: reune os pedidos lancados do embarcador e comeca (ou abre a onda viva dele)."""
    op = _wms_exige_operador()
    if embarcador_id not in {e["id"] for e in _ondas_embarcadores()}:
        return _wms_json_erro("Esse embarcador nao opera por caixa.")
    return _sep_chamar(lambda conn: wms_separacao.onda_do_embarcador(conn, embarcador_id, op))


@app.route("/api/wms/separacao/ondas/<int:onda_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_separacao_onda(onda_id):
    return _sep_chamar(lambda conn: wms_separacao.detalhe_onda(conn, onda_id))


@app.route("/api/wms/separacao/ondas/<int:onda_id>/iniciar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_onda_iniciar(onda_id):
    op = _wms_exige_operador()

    def _f(conn):
        wms_separacao.iniciar_onda(conn, onda_id, op)
        return wms_separacao.detalhe_onda(conn, onda_id)
    return _sep_chamar(_f)


@app.route("/api/wms/separacao/ondas/<int:onda_id>/separar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_separar(onda_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()

    def _f(conn):
        _wms_exige_uuid_do_aparelho(corpo.get("uuid"))
        return wms_separacao.separar_caixa(conn, onda_id, corpo.get("serial", ""), qtd_un=corpo.get("qtd_un"),
                                           uuid=corpo.get("uuid") or "", operador=op)
    return _sep_chamar(_f)


@app.route("/api/wms/separacao/ondas/<int:onda_id>/distribuir", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_distribuir(onda_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()

    def _f(conn):
        _wms_exige_uuid_do_aparelho(corpo.get("uuid"))
        return wms_separacao.distribuir_caixa(conn, onda_id, corpo.get("codigo", ""), qtd_un=corpo.get("qtd_un"),
                                              uuid=corpo.get("uuid") or "", operador=op)
    return _sep_chamar(_f)


@app.route("/api/wms/separacao/ondas/<int:onda_id>/fechar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_fechar(onda_id):
    op = _wms_exige_operador()
    mesmo_faltando = bool(_sep_corpo().get("mesmo_faltando"))
    return _sep_chamar(lambda conn: wms_separacao.fechar_separacao(conn, onda_id, op, mesmo_faltando=mesmo_faltando))


@app.route("/api/wms/separacao/itens/<int:item_id>/devolver", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_devolver(item_id):
    op = _wms_exige_operador()
    motivo = str(_sep_corpo().get("motivo") or "")
    return _sep_chamar(lambda conn: wms_separacao.devolver_item(conn, item_id, operador=op, motivo=motivo))


@app.route("/api/wms/separacao/conferir/<int:pedido_id>/iniciar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_conferir_iniciar(pedido_id):
    op = _wms_exige_operador()
    return _sep_chamar(lambda conn: wms_separacao.iniciar_conferencia(conn, pedido_id, op))


@app.route("/api/wms/separacao/conferencias/<int:conferencia_id>/bipe", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_conferir_bipe(conferencia_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()

    def _f(conn):
        _wms_exige_uuid_do_aparelho(corpo.get("uuid"))
        return wms_separacao.conferir_bipe(conn, conferencia_id, corpo.get("codigo", ""),
                                           qtd_un=corpo.get("qtd_un"), uuid=corpo.get("uuid") or "", operador=op)
    return _sep_chamar(_f)


@app.route("/api/wms/separacao/conferencias/<int:conferencia_id>/fechar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_conferir_fechar(conferencia_id):
    op = _wms_exige_operador()
    return _sep_chamar(lambda conn: wms_separacao.fechar_conferencia(conn, conferencia_id, op))


@app.route("/api/wms/separacao/conferencias/<int:conferencia_id>/abandonar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_conferir_abandonar(conferencia_id):
    op = _wms_exige_operador()
    return _sep_chamar(lambda conn: wms_separacao.abandonar_conferencia(conn, conferencia_id, op))


@app.route("/api/wms/separacao/pedidos/<int:pedido_id>/volumes", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_volumes(pedido_id):
    op = _wms_exige_operador()
    total = _sep_corpo().get("total")
    return _sep_chamar(lambda conn: wms_separacao.fechar_volumes(conn, pedido_id, total, op))


@app.route("/api/wms/separacao/pedidos/<int:pedido_id>/volumes/<int:numero>/reimprimir", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_separacao_volume_reimprimir(pedido_id, numero):
    op = _wms_exige_operador()
    return _sep_chamar(lambda conn: wms_separacao.reimprimir_volume(conn, pedido_id, numero, op.get("nome", "")))


# ── Galpão: etiqueta de volume de TODO pedido finalizado na Stokki (28/11) ───
# O operador bipa/digita o PS, informa as caixas e as etiquetas 10x15 saem pela fila.
# Regras em expedicao_volumes.py (sem Flask); nunca chama a Stokki.

@app.route("/api/wms/etiquetar/pedido")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_etiquetar_consultar():
    codigo = request.args.get("codigo", "")
    return _sep_chamar(lambda conn: expedicao_volumes.situacao(conn, codigo))


@app.route("/api/wms/etiquetar/pedido", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_etiquetar_pedido():
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _sep_chamar(lambda conn: expedicao_volumes.etiquetar(
        conn, corpo.get("codigo"), corpo.get("total"), op, confirmado=corpo.get("confirmado") is True))


@app.route("/api/wms/etiquetar/reimprimir", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_etiquetar_reimprimir():
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _sep_chamar(lambda conn: expedicao_volumes.reimprimir(conn, corpo.get("codigo"), op, corpo.get("numero")))


@app.route("/api/wms/etiquetar/pdf/<int:impressao_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_etiquetar_pdf(impressao_id):
    """PDF das etiquetas pra tela abrir direto no computador (Hugo, 28/11). So trabalhos da
    propria tela Etiquetar: a fila da estacao (/etiquetas/fila) continua fechada pro galpao."""
    conn = wms_separacao.conectar()
    try:
        pdf = expedicao_volumes.pdf_do_trabalho(conn, impressao_id)
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=etiquetas-{impressao_id}.pdf"})


@app.route("/api/wms/etiquetar/etiqueta-cliente/<int:anexo_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_etiquetar_etiqueta_cliente(anexo_id):
    """PDF da etiqueta que o embarcador anexou no pedido pelo portal (?codigo=PS-n)."""
    conn = wms_separacao.conectar()
    try:
        pdf, nome = expedicao_volumes.pdf_etiqueta_cliente(conn, request.args.get("codigo", ""), anexo_id)
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="etiqueta-cliente-{anexo_id}.pdf"'})


@app.route("/api/wms/etiquetar/pdf-completo")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_etiquetar_pdf_completo():
    """Caixas + etiqueta do cliente num PDF so, tudo em 10x15 (?codigo=PS-n&ids=<trabalhos separados por virgula>)."""
    conn = wms_separacao.conectar()
    try:
        pdf = expedicao_volumes.pdf_completo(conn, request.args.get("codigo", ""), request.args.get("ids", ""))
    except wms.ErroWMS as e:
        return _wms_json_erro(e)
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": 'inline; filename="etiquetas-completo.pdf"'})


@app.route("/api/wms/etiquetar/impresso", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_etiquetar_impresso():
    op = _wms_exige_operador()
    impressao_id = _sep_corpo().get("impressao_id")
    return _sep_chamar(lambda conn: expedicao_volumes.marcar_impresso(conn, impressao_id, op))


@app.route("/api/wms/etiquetar/prontos")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_etiquetar_prontos():
    return _sep_chamar(lambda conn: expedicao_volumes.prontos_sem_etiqueta(conn))


# ── Galpão: bipagem das caixas no carregamento da rota (28/11) ───────────────
# Regras em expedicao_carregamento.py (sem Flask). Desligado por
# expedicao.carregamento_bipado.ativo: com a chave desligada tudo aqui responde 400.

def _carregar_chamar(funcao):
    """Como _sep_chamar, mas com a conexao do carregamento e a chave conferida antes de abrir o banco.
    Uma conexao por requisicao."""
    import sqlite3
    from nucleo.operacao import OperacaoInvalida
    if not expedicao_carregamento.config_bipagem(_carregar_config() or {})["ativo"]:
        return _wms_json_erro("Carregamento por bipagem desligado.")
    try:
        conn = expedicao_carregamento.conectar()
    except sqlite3.Error:
        return _wms_json_erro("Sistema ocupado agora. Tente de novo em alguns segundos.", 503)
    try:
        return jsonify(funcao(conn))
    except (wms.ErroWMS, OperacaoInvalida, ValueError, TypeError, OverflowError) as e:
        return _wms_json_erro(e)
    except sqlite3.Error as e:
        app.logger.warning("carregamento: banco recusou a operacao: %s", e)
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return _wms_json_erro("Sistema ocupado agora. Tente de novo em alguns segundos.", 503)
    finally:
        conn.close()


def _carregar_acao(rota_id, acao):
    """Roda acao(conn) e devolve o resultado mais o painel da rota relido (mesma conexao)."""
    def _f(conn):
        resultado = acao(conn)
        resultado = dict(resultado) if isinstance(resultado, dict) else {"resultado": resultado}
        resultado["painel"] = expedicao_carregamento.painel_da_rota(conn, rota_id)
        return resultado
    return _carregar_chamar(_f)


@app.route("/api/wms/carregar/rotas")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_carregar_rotas():
    return _carregar_chamar(lambda conn: {"rotas": expedicao_carregamento.rotas_para_carregar(conn)})


@app.route("/api/wms/carregar/rotas/<int:rota_id>")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_carregar_rota(rota_id):
    return _carregar_chamar(lambda conn: expedicao_carregamento.painel_da_rota(conn, rota_id))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/bipe", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_bipe(rota_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.bipar(conn, rota_id, corpo.get("texto"), op))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/caixa", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_caixa(rota_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.digitar_caixa(
        conn, rota_id, corpo.get("codigo"), corpo.get("numero"), op))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/desfazer", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_desfazer(rota_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.desfazer_bipe(
        conn, rota_id, corpo.get("codigo"), op, numero=corpo.get("numero")))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/paradas/<int:service_id>/sem-etiqueta", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_sem_etiqueta_parada(rota_id, service_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.confirmar_sem_etiqueta(
        conn, rota_id, service_id, corpo.get("codigo"), corpo.get("caixas"), op))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/paradas/<int:service_id>/nao-carregado", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_nao_carregado(rota_id, service_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.marcar_nao_carregado(
        conn, rota_id, service_id, corpo.get("motivo"), corpo.get("observacao"), op))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/paradas/<int:service_id>/desfazer", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_desfazer_marca(rota_id, service_id):
    op = _wms_exige_operador()
    corpo = _sep_corpo()
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.desfazer_marca(
        conn, rota_id, service_id, op, codigo=corpo.get("codigo") or ""))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/fechar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_fechar(rota_id):
    op = _wms_exige_operador()
    # ok:false (pendentes/falhas) volta 200: a tela precisa do corpo pra mostrar o que falta
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.fechar(conn, rota_id, op))


@app.route("/api/wms/carregar/rotas/<int:rota_id>/reabrir", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS)
@exige_mesma_origem
def api_wms_carregar_reabrir(rota_id):
    op = _wms_exige_operador()
    return _carregar_acao(rota_id, lambda conn: expedicao_carregamento.reabrir(conn, rota_id, op))


@app.route("/api/wms/carregar/sem-etiqueta")
@requer_auth(niveis=_NIVEIS_WMS)
def api_wms_carregar_sem_etiqueta():
    return _carregar_chamar(lambda conn: {"pedidos": expedicao_carregamento.subiram_sem_etiqueta(conn)})


# Escritório: montar onda, decidir falta e acompanhar (níveis total e operador).

def _ondas_embarcadores() -> list:
    """Embarcadores que operam por caixa (wms.pilotos): só eles têm onda."""
    return [{"id": p["id"], "nome": p["nome"]} for p in wms_pilotos.pilotos(_carregar_config() or {}) if p["caixas"]]


@app.route("/operadores")
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
def operadores():
    return render_template("operadores.html")


@app.route("/api/operadores")
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
def api_operadores_lista():
    conn = wms.conectar()
    try:
        return jsonify({"operadores": wms.listar_operadores(conn, apenas_ativos=False)})
    finally:
        conn.close()


@app.route("/api/operadores", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_operadores_cadastrar():
    body = request.get_json(silent=True) or {}
    conn = wms.conectar()
    try:
        r = wms.cadastrar_operador(conn, body.get("nome", ""))
    except wms.ErroWMS as e:
        return _wms_json_erro(e, 400)
    finally:
        conn.close()
    return jsonify({"ok": True, "operador": {"id": r["id"], "nome": r["nome"]}, "reativado": r["reativado"]})


@app.route("/api/operadores/<int:operador_id>/nome", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_operadores_renomear(operador_id):
    body = request.get_json(silent=True) or {}
    conn = wms.conectar()
    try:
        r = wms.renomear_operador(conn, operador_id, body.get("nome", ""))
    except wms.ErroWMS as e:
        return _wms_json_erro(e, 400)
    finally:
        conn.close()
    return jsonify({"ok": True, "operador": r})


@app.route("/api/operadores/<int:operador_id>/ativo", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_operadores_ativo(operador_id):
    body = request.get_json(silent=True) or {}
    conn = wms.conectar()
    try:
        wms.desativar_operador(conn, operador_id, bool(body.get("ativo")))
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.route("/ondas")
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
def ondas():
    pilotos = [{"id": p["id"], "nome": p["nome"]} for p in wms_pilotos.pilotos(_carregar_config() or {})]
    return render_template("ondas.html", embarcadores=_ondas_embarcadores(), pilotos=pilotos)


@app.route("/api/ondas/pedidos")
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
def api_ondas_pedidos():
    embarcador_id = request.args.get("embarcador_id", type=int)
    data = (request.args.get("data_entrega") or "").strip() or None
    if not embarcador_id or embarcador_id not in {e["id"] for e in _ondas_embarcadores()}:
        return _wms_json_erro("Escolha um embarcador que opera por caixa.")

    def _f(conn):
        return {"datas": wms_separacao.datas_para_onda(conn, embarcador_id),
                "pedidos": wms_separacao.pedidos_para_onda(conn, embarcador_id, data),
                "ondas": wms_separacao.ondas_vivas(conn, {embarcador_id})}
    return _sep_chamar(_f)


@app.route("/api/ondas/pedidos/<int:pedido_id>/lotes")
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
def api_ondas_pedido_lotes(pedido_id):
    """Lote indicado pelo cliente e os lotes disponíveis (sem indicação a separação segue FEFO)."""
    return _sep_chamar(lambda conn: wms_separacao.opcoes_de_lote(conn, pedido_id))


@app.route("/api/ondas/pedidos/<int:pedido_id>/lotes", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_ondas_pedido_lotes_indicar(pedido_id):
    corpo = _sep_corpo()
    por = session.get("usuario") or ""
    return _sep_chamar(lambda conn: wms_separacao.indicar_lote(
        conn, pedido_id, int(corpo.get("produto_id") or 0), corpo.get("lote") or "", por))


@app.route("/api/ondas/lotes/planilha", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_ondas_lotes_planilha():
    """Planilha de lotes do cliente (por nota fiscal e produto): o escritório envia o arquivo que
    o cliente mandou. Sem lote indicado, vale o que vence primeiro."""
    # qualquer piloto, mesmo o que ainda nao opera por caixa: a indicacao fica guardada e
    # passa a valer quando ele entrar na separacao
    embarcador_id = request.form.get("embarcador_id", type=int)
    if embarcador_id not in {p["id"] for p in wms_pilotos.pilotos(_carregar_config() or {})}:
        return _wms_json_erro("Escolha o embarcador da planilha.")
    arquivo = request.files.get("arquivo")
    if not arquivo or not arquivo.filename:
        return _wms_json_erro("Escolha o arquivo da planilha de lotes.")
    conteudo = arquivo.read(wms_lotes_planilha.MAX_BYTES + 1)
    nome = Path(arquivo.filename).name[:120]
    por = session.get("usuario") or ""

    def _f(conn):
        lido = wms_lotes_planilha.ler_lotes(conteudo, nome)
        return wms_separacao.importar_lotes_cliente(conn, embarcador_id, lido, nome, por)
    return _sep_chamar(_f)


@app.route("/api/ondas", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_ondas_montar():
    corpo = _sep_corpo()
    embarcador_id = corpo.get("embarcador_id")
    if type(embarcador_id) is not int or embarcador_id not in {e["id"] for e in _ondas_embarcadores()}:
        return _wms_json_erro("Escolha um embarcador que opera por caixa.")
    por = session.get("usuario") or ""
    return _sep_chamar(lambda conn: {"onda_id": wms_separacao.montar_onda(
        conn, embarcador_id, corpo.get("pedido_ids") or [], por)})


@app.route("/api/ondas/<int:onda_id>/cancelar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_ondas_cancelar(onda_id):
    por = session.get("usuario") or ""

    def _f(conn):
        wms_separacao.cancelar_onda(conn, onda_id, por)
        return {"ok": True}
    return _sep_chamar(_f)


@app.route("/api/ondas/andamento")
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
def api_ondas_andamento():
    embarcador_id = request.args.get("embarcador_id", type=int)
    return _sep_chamar(lambda conn: {"pedidos": wms_separacao.andamento(conn, embarcador_id)})


@app.route("/api/ondas/conferencias/<int:pedido_id>/liberar", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_ondas_conferencia_liberar(pedido_id):
    """Conferência esquecida aberta (o conferente foi embora): o escritório libera o pedido."""
    por = session.get("usuario") or ""

    def _f(conn):
        conferencia_id = wms_separacao.conferencia_aberta_do_pedido(conn, pedido_id)
        if not conferencia_id:
            raise wms.ErroWMS("Este pedido não tem conferência aberta.")
        return wms_separacao.abandonar_conferencia(conn, conferencia_id, None, por=por)
    return _sep_chamar(_f)


@app.route("/api/ondas/faltas")
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
def api_ondas_faltas():
    return _sep_chamar(lambda conn: {"faltas": wms_separacao.faltas_pendentes(conn)})


@app.route("/api/ondas/faltas/<int:pedido_id>/decidir", methods=["POST"])
@requer_auth(niveis=_NIVEIS_WMS_ADMIN)
@exige_mesma_origem
def api_ondas_faltas_decidir(pedido_id):
    corpo = _sep_corpo()
    por = session.get("usuario") or ""
    return _sep_chamar(lambda conn: wms_separacao.decidir_falta(
        conn, pedido_id, corpo.get("decisao"), corpo.get("motivo"), por))


_NIVEIS_FILA_ETIQUETAS = ("total", "operador", "expedicao")


@app.route("/etiquetas/fila")
@requer_auth(niveis=_NIVEIS_FILA_ETIQUETAS)
def fila_etiquetas():
    return render_template("fila_etiquetas.html")


@app.route("/api/etiquetas/fila")
@requer_auth(niveis=_NIVEIS_FILA_ETIQUETAS)
def api_fila_etiquetas():
    situacao = request.args.get("situacao") or "PENDENTE"
    if situacao not in wms_fila_impressao.SITUACOES:
        return jsonify({"erro": f"Situação inválida: {situacao}."}), 400
    conn = wms_caixas.conectar()
    try:
        trabalhos = wms_fila_impressao.listar(conn, situacao)
    finally:
        conn.close()
    return jsonify({"trabalhos": trabalhos})


def _params_pdf_etiqueta():
    """(orientacao, margem_mm, dx_mm, dy_mm) da etiqueta de mercadoria: config.yaml wms.etiqueta_*,
    sobrescrevivel por ?orientacao, ?margem, ?dx, ?dy."""
    cfg_wms = _carregar_config().get("wms", {}) or {}
    orientacao = request.args.get("orientacao") or cfg_wms.get("etiqueta_orientacao") or "paisagem"
    padrao = {"margem": cfg_wms.get("etiqueta_margem_mm", 0), "dx": cfg_wms.get("etiqueta_dx_mm", 0),
              "dy": cfg_wms.get("etiqueta_dy_mm", 0)}

    def _mm(nome):
        bruto = request.args.get(nome)
        if bruto in (None, ""):
            bruto = padrao[nome]
        try:
            valor = float(str(bruto).replace(",", "."))
        except ValueError:
            abort(400, f"Parâmetro {nome} inválido.")
        if not math.isfinite(valor):
            abort(400, f"Parâmetro {nome} inválido.")
        return valor
    return orientacao, _mm("margem"), _mm("dx"), _mm("dy")


@app.route("/etiquetas/fila/<int:impressao_id>.pdf")
@requer_auth(niveis=_NIVEIS_FILA_ETIQUETAS)
def fila_etiquetas_pdf(impressao_id):
    """PDF do trabalho da fila, com a mesma calibração da etiqueta de
    mercadoria (config.yaml wms.etiqueta_*, sobrescrevível por ?orientacao,
    ?margem, ?dx, ?dy)."""
    orientacao, margem, dx, dy = _params_pdf_etiqueta()
    conn = wms_caixas.conectar()
    try:
        trabalho = wms_fila_impressao.obter(conn, impressao_id)
        if trabalho is None:
            abort(404, "Pedido de impressão não encontrado.")
        try:
            if trabalho["tipo"] == "VOLUME":
                # etiqueta 10x15 do pedido (17/11): outra impressora, sem a calibracao da 10x5
                pdf = wms_etiqueta_volume.gerar_pdf_volumes(conn, trabalho["itens"])
            else:
                pdf = wms_etiqueta_produto.gerar_pdf_caixas(
                    conn, trabalho["itens"], orientacao=orientacao, margem_mm=margem,
                    desloc_x_mm=dx, desloc_y_mm=dy)
        except wms.ErroWMS as e:
            abort(400, str(e))
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=etiquetas-{impressao_id}.pdf"})


@app.route("/api/etiquetas/fila/<int:impressao_id>/impresso", methods=["POST"])
@requer_auth(niveis=_NIVEIS_FILA_ETIQUETAS)
@exige_mesma_origem
def api_fila_etiquetas_impresso(impressao_id):
    conn = wms_caixas.conectar()
    try:
        trabalho = wms_fila_impressao.marcar_impresso(
            conn, impressao_id, session.get("usuario") or g.nivel_acesso)
    except wms.ErroWMS as e:
        return jsonify({"erro": str(e)}), 400
    finally:
        conn.close()
    return jsonify({"trabalho": trabalho})


@app.route("/wms/estoque")
@requer_auth(niveis=("total", "operador", "leitura"))
def wms_estoque():
    return render_template("wms_estoque.html")


@app.route("/wms/etiquetas.pdf")
@requer_auth(niveis=_NIVEIS_WMS)
def wms_etiquetas_pdf():
    """PDF com uma etiqueta por página no tamanho da mídia (5 × 10 cm em pé
    por padrão, ver wms.gerar_etiquetas_pdf). ?area=C5 imprime a área toda,
    ?codigos=C5-E3-N2,C5-P1 imprime só essas; ?orientacao=retrato|retrato-inv|
    paisagem muda o giro."""
    conn = wms.conectar()
    # Ajuste fino pra térmica (Elgin L42 Pro do galpão): ?orientacao=paisagem|
    # retrato|retrato-inv, ?margem=2 (mm nos 4 lados), ?dx=1&dy=-1 (deslocamento
    # em mm). Aceita vírgula decimal. Sem parâmetro na URL vale o padrão do
    # config.yaml (wms.etiqueta_orientacao, etiqueta_margem_mm, etiqueta_dx_mm,
    # etiqueta_dy_mm), calibrado com o Hugo em 04/09 (mídia deitada 10 × 5 cm)
    # -- assim os botões da tela já saem certos e afinar não exige deploy.
    cfg_wms = _carregar_config().get("wms", {}) or {}
    orientacao = request.args.get("orientacao") or cfg_wms.get("etiqueta_orientacao") or "paisagem"
    padrao = {"margem": cfg_wms.get("etiqueta_margem_mm", 0), "dx": cfg_wms.get("etiqueta_dx_mm", 0),
              "dy": cfg_wms.get("etiqueta_dy_mm", 0)}

    def _mm(nome):
        bruto = request.args.get(nome)
        if bruto in (None, ""):
            bruto = padrao[nome]
        try:
            return float(str(bruto).replace(",", "."))
        except ValueError:
            abort(400, f"Parâmetro {nome} inválido.")
    margem, dx, dy = _mm("margem"), _mm("dx"), _mm("dy")
    try:
        area = request.args.get("area")
        if area:
            codigos = [p["codigo"] for p in wms.listar_posicoes(conn, area)]
            nome = f"etiquetas_{wms.normalizar_codigo(area)}.pdf"
        else:
            codigos = [c for c in (request.args.get("codigos") or "").split(",") if c.strip()]
            nome = "etiquetas_" + (wms.normalizar_codigo(codigos[0]) if codigos else "vazio") + ".pdf"
        try:
            pdf = wms.gerar_etiquetas_pdf(conn, codigos, orientacao, margem, dx, dy)
        except wms.ErroWMS as e:
            abort(400, str(e))
    finally:
        conn.close()
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{nome}"'})


# ── Atendimento (chat + chamados do portal do cliente), 09/09 ─────────────────
# Rotas em atendimento_chamados.py (mesmo padrão do portal: módulo separado
# que recebe os decoradores daqui; "atendimento" a seco colide com o
# pacote atendimento/ da raiz, o WhatsApp+e-mail).
import atendimento_chamados as _atendimento_web
_atendimento_web.registrar(app, requer_auth=requer_auth, exige_mesma_origem=exige_mesma_origem, carregar_config=_carregar_config)

# ── Demandas (tarefas pro time, por equipe e pessoa), 25/10 ───────────────────
import demandas
demandas.registrar(app, requer_auth=requer_auth, exige_mesma_origem=exige_mesma_origem,
                   carregar_config=_carregar_config)

# ── Cadastro de produto proprio: fila de aprovacao da equipe ──────────────────
import cadastro_produtos
cadastro_produtos.registrar(app, requer_auth=requer_auth, exige_mesma_origem=exige_mesma_origem,
                            niveis=_NIVEIS_WMS_ADMIN)

# ── Entregas na data: pedidos em risco de perder a data devida (agente de logistica) ─
import entregas_na_data as _entregas_na_data_web
_entregas_na_data_web.registrar(app, requer_auth=requer_auth, exige_mesma_origem=exige_mesma_origem)

# ── Cadastros por tela (20/12): tabelas que antes eram preenchidas direto no banco ─
import cadastros_tabelas
import cadastros_definicoes
cadastros_tabelas.registrar(app, requer_auth=requer_auth, exige_mesma_origem=exige_mesma_origem,
                            usuario_atual=lambda: session.get("usuario") or session.get("nivel_acesso") or "",
                            cadastros=cadastros_definicoes.CADASTROS)

# Clientes: nivel, horario e dias de varios destinatarios de uma vez (25/12)
import clientes_cadastro
clientes_cadastro.registrar(app, requer_auth=requer_auth, exige_mesma_origem=exige_mesma_origem,
                            usuario_atual=_usuario_da_sessao,
                            caminho_planilha=lambda: _carregar_config().get("complexidade_entrega", {}).get("planilha", ""))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8070, debug=False)

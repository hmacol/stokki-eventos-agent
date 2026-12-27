# -*- coding: utf-8 -*-
"""
nucleo/api_motorista.py

API JSON do app de motoristas (Fase B, seção 3.3 do
DOC_EXECUCAO_CLAUDE_APP_MOTORISTAS.md). Casca HTTP fina sobre
nucleo/operacao.py + nucleo/auth_motorista.py + nucleo/financeiro.py.

Autenticação: `Authorization: Bearer <token de acesso>` (POST /api/login
com CPF + PIN). Toda resposta é JSON; erro = {"erro": "..."} com o status
HTTP certo (400 regra, 401 auth, 403, 404, 409 conflito, 429 bloqueio).

COMO USAR (desenvolvimento, porta livre -- nunca a 8070/8071 do painel):
    py -3.11 nucleo/api_motorista.py --porta 8073
COMO USAR (produção, VPS -- infra/motorista-api.service):
    waitress-serve --host=127.0.0.1 --port=8073 --trusted-proxy=127.0.0.1 --trusted-proxy-headers=x-forwarded-for --call nucleo.api_motorista:criar_app
Atrás do Caddy em app.freshhub.com.br/motorista (infra/Caddyfile-motorista),
mesmo padrão handle_path + X-Forwarded-Prefix + ProxyFix do painel.

config.yaml:
    api_motorista:
      secret_key: "<aleatório longo>"   # assina os tokens; trocar desloga todo mundo
      porta: 8073
      pasta_comprovantes: dados/comprovantes   # opcional
Fotos: gravadas em disco (pasta acima) e, best-effort, no bucket GCS já
usado pelos documentos (documentos_pedido/storage_gcs.py, mesmo caminho
pedidos/{codigo}/{tipo}/...).
"""
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import sys
import threading
import time
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

import chaves_sistema
from flask import Flask, g, jsonify, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

from nucleo import (atualizacao_motorista as atualizacao, auth_motorista as auth, banco, carregamento,
                    cadastro_motorista as cadastro, duplicidade_recibo, financeiro, operacao, ponte_vuupt, trajeto_rota, validacao_fotos)
from nucleo.marketplace_remoto import ClienteMarketplace
from nucleo.auth_motorista import AutenticacaoInvalida
from nucleo.operacao import OperacaoInvalida
from regras import tarifa_motorista

logger = logging.getLogger("nucleo.api_motorista")

EXTENSOES_FOTO = {"jpg", "jpeg", "png", "webp", "heic"}
TAMANHO_MAX_FOTO = 15 * 1024 * 1024

# Aviso de APK novo no app (/api/app-versao). None = sem aviso; liga-se trocando por commit.
APK_VERSAO_ATUAL: str | None = "1.3.1"
APK_LINK = "https://app.freshhub.com.br/motorista/app.apk"


def _carregar_config() -> dict:
    import yaml
    caminho = _RAIZ / "config.yaml"
    if not caminho.exists():
        return {}
    with open(caminho, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _sem_token(caminho: str) -> str:
    """Token do link de atualização não vai pro journal."""
    return re.sub(r"(/(?:atualizar|api/atualizacao)/)[^/?]+", r"\g<1>***", caminho)


def _data(valor: str | None, padrao: date) -> date:
    if not valor:
        return padrao
    try:
        return date.fromisoformat(valor)
    except ValueError:
        raise OperacaoInvalida(f"Data inválida: {valor!r} (use YYYY-MM-DD).")


def criar_app(config: dict | None = None) -> Flask:
    config = config if config is not None else _carregar_config()
    cfg = config.get("api_motorista", {}) or {}

    app = Flask(__name__)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_prefix=1, x_proto=1, x_for=1, x_host=1)
    app.config["MAX_CONTENT_LENGTH"] = TAMANHO_MAX_FOTO
    app.config["JSON_AS_ASCII"] = False
    app.config["CONFIG_PROJETO"] = config

    secret = cfg.get("secret_key")
    if not secret:
        # Sem segredo configurado os tokens morrem a cada restart -- serve
        # pra desenvolvimento, nunca pra produção (aviso alto no log).
        secret = secrets.token_hex(32)
        logger.warning("api_motorista.secret_key ausente no config.yaml -- usando segredo temporário (tokens não sobrevivem a restart).")
    app.config["SECRET_TOKENS"] = secret
    app.config["PASTA_COMPROVANTES"] = Path(cfg.get("pasta_comprovantes") or (_RAIZ / "dados" / "comprovantes"))
    app.config["GCS_ATIVO"] = bool(cfg.get("gcs_ativo", True))
    # Validação automática de nitidez/NF das fotos (Hugo, 12/09):
    # DESLIGADA por padrão -- liga em api_motorista.validacao_fotos.ativo.
    app.config["VALIDACAO_FOTOS"] = validacao_fotos.config_validacao(config)
    # Ponte núcleo -> Vuupt (12/11): rota da Vuupt operável pelo nosso app,
    # DESLIGADA por padrão -- liga em api_motorista.ponte_vuupt (ver o módulo).
    ponte_vuupt.definir_config(config)
    _ponte = ponte_vuupt.config_ponte(config)
    if _ponte["ativo"]:
        logger.info("Ponte Vuupt LIGADA (todos=%s, agentes=%s).", _ponte["todos"], sorted(_ponte["agentes"]))
    if app.config["VALIDACAO_FOTOS"]["ativo"]:
        logger.info("Validação automática de fotos LIGADA (modelo %s, nitidez mínima %s).",
                    app.config["VALIDACAO_FOTOS"]["modelo"], app.config["VALIDACAO_FOTOS"]["nitidez_minima"])

    # ── conexão por request ──────────────────────────────────────────────────
    def conn():
        if "conn" not in g:
            g.conn = banco.conectar()
        return g.conn

    @app.teardown_appcontext
    def _fechar(_exc):
        c = g.pop("conn", None)
        if c is not None:
            c.close()

    # ── log de requisições (11/09: pra enxergar o que o celular manda) ───────
    # waitress não loga requisição; sem isso o piloto fica cego (o teste do
    # Hugo mandou eventos que nunca chegaram e não havia como saber se
    # bateram na API). Uma linha por request, exceto /api/saude.
    logger.setLevel(logging.INFO)

    @app.before_request
    def _marcar_inicio():
        g.inicio = time.monotonic()

    @app.after_request
    def _logar(resp):
        if request.path != "/api/saude":
            ms = int((time.monotonic() - getattr(g, "inicio", time.monotonic())) * 1000)
            agente = (getattr(g, "motorista", None) or {}).get("agent_id")
            # chave_envio do cadastro pelo link não vai pro journal
            caminho = _sem_token(re.sub(r"((?:chave_envio|\bk)=)[^&]*", r"\g<1>***", request.full_path.rstrip("?")))
            logger.info("%s %s -> %s %dms agent=%s ip=%s len=%s",
                        request.method, caminho, resp.status_code, ms, agente,
                        request.remote_addr, request.content_length)
        return resp

    # ── erros ────────────────────────────────────────────────────────────────
    @app.errorhandler(OperacaoInvalida)
    def _erro_operacao(e):
        logger.info("Regra recusou %s %s: %s", request.method, _sem_token(request.path), e.mensagem)
        return jsonify({"erro": e.mensagem}), e.codigo

    @app.errorhandler(AutenticacaoInvalida)
    def _erro_auth(e):
        logger.info("Auth recusou %s %s: %s", request.method, _sem_token(request.path), e.mensagem)
        return jsonify({"erro": e.mensagem}), e.codigo

    @app.errorhandler(cadastro.CadastroInvalido)
    def _erro_cadastro(e):
        logger.info("Cadastro recusou %s %s: %s", request.method, _sem_token(request.path), e.mensagem)
        return jsonify({"erro": e.mensagem}), e.codigo

    @app.errorhandler(atualizacao.LinkInvalido)
    def _erro_link(e):
        logger.info("Link de atualizacao recusou %s %s: %s", request.method, _sem_token(request.path), e.mensagem)
        return jsonify({"erro": e.mensagem}), e.codigo

    @app.errorhandler(404)
    def _404(_e):
        return jsonify({"erro": "Rota não encontrada."}), 404

    @app.errorhandler(413)
    def _413(_e):
        return jsonify({"erro": "Arquivo grande demais (máx. 15 MB)."}), 413

    @app.errorhandler(Exception)
    def _erro_geral(e):
        logger.exception("Erro não tratado na API do motorista")
        return jsonify({"erro": "Erro interno."}), 500

    # ── auth ─────────────────────────────────────────────────────────────────
    def requer_motorista(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            cabecalho = request.headers.get("Authorization", "")
            if not cabecalho.startswith("Bearer "):
                raise AutenticacaoInvalida("Faça login.")
            g.motorista = auth.motorista_do_token_acesso(app.config["SECRET_TOKENS"], cabecalho[7:].strip(), conn())
            auth.registrar_versao_app(conn(), g.motorista["cpf"], request.headers.get("X-App-Versao"))
            auth.registrar_plataforma(conn(), g.motorista["cpf"], request.headers.get("X-App-Plataforma"))
            # PIN provisório (revisão 08/10): até trocar, o motorista só vê o
            # próprio cadastro e troca o PIN -- nada de rota, extrato ou chat.
            if g.motorista.get("trocar_pin") and request.endpoint not in ("eu", "trocar_pin"):
                raise AutenticacaoInvalida("Troque o PIN provisório antes de continuar.", 403)
            return f(*args, **kwargs)
        return wrapper

    def corpo() -> dict:
        dados = request.get_json(silent=True)
        return dados if isinstance(dados, dict) else {}

    def agent_id() -> int | None:
        return g.motorista.get("agent_id")

    # ── endpoints ────────────────────────────────────────────────────────────
    @app.get("/api/saude")
    def saude():
        conn().execute("SELECT 1")
        return jsonify({"ok": True, "hora": banco.agora()})

    @app.post("/api/login")
    def login():
        d = corpo()
        m = auth.autenticar(conn(), d.get("cpf", ""), d.get("pin", ""))
        auth.registrar_versao_app(conn(), m["cpf"], request.headers.get("X-App-Versao"))
        auth.registrar_plataforma(conn(), m["cpf"], request.headers.get("X-App-Plataforma"))
        return jsonify({**auth.emitir_tokens(app.config["SECRET_TOKENS"], m), "motorista": auth.publico(m)})

    @app.post("/api/refresh")
    def refresh():
        d = corpo()
        tokens = auth.renovar(app.config["SECRET_TOKENS"], d.get("refresh", ""), conn())
        return jsonify(tokens)

    @app.get("/api/eu")
    @requer_motorista
    def eu():
        return jsonify(auth.publico(g.motorista))

    @app.post("/api/trocar-pin")
    @requer_motorista
    def trocar_pin():
        # Obrigatória quando o cadastro marcou trocar_pin (PIN inicial igual
        # pra todos, 08/10); o motorista também pode trocar quando quiser.
        d = corpo()
        m = auth.trocar_pin(conn(), g.motorista["cpf"], str(d.get("pin_atual") or ""), str(d.get("pin_novo") or ""))
        return jsonify({**auth.emitir_tokens(app.config["SECRET_TOKENS"], m), "motorista": auth.publico(m)})

    # ── Cadastro pelo app (Hugo, 08/10): meus dados + auto-cadastro ──────────
    def _url_painel() -> str:
        cfg = app.config["CONFIG_PROJETO"].get("portal_cliente", {}).get("chamados", {})
        return (cfg.get("url_painel") or "https://app.freshhub.com.br/painel").rstrip("/")

    def _avisar_whatsapp(tipo: str, texto: str, assinatura: str | None = None) -> None:
        """Grupo ALERTAS FRESH (whatsapp_notificacoes); nunca derruba a rota."""
        try:
            import notificar_whatsapp
            notificar_whatsapp.despachar(app.config["CONFIG_PROJETO"], "cadastro_motorista", tipo, texto, assinatura)
        except Exception as e:
            logger.warning("Aviso de cadastro no WhatsApp falhou: %s", e)

    @app.put("/api/eu")
    @requer_motorista
    def editar_eu():
        """Telefone, e-mail, chave PIX e placa valem na hora (decisão do
        Hugo); telefone/e-mail/placa vão também pra tabela bd_motoristas (a placa só se o CPF tem uma linha)."""
        m, mudancas = cadastro.atualizar_meus_dados(conn(), g.motorista["cpf"], corpo())
        if mudancas:
            na_planilha = {x["campo"]: (x["para"] or "") for x in mudancas if x["campo"] in ("telefone", "email", "placa")}
            if na_planilha:
                try:
                    from regras.cadastro_motoristas import atualizar_contato_planilha
                    atualizar_contato_planilha(app.config["CONFIG_PROJETO"], m["cpf"], **na_planilha)
                except Exception as e:
                    logger.warning("Planilha de motoristas não atualizada pra %s: %s", m["cpf"], e)
            import notificar_whatsapp
            _avisar_whatsapp("alteracao_cadastro", notificar_whatsapp.texto_alteracao_cadastro(m["nome"], mudancas))
        return jsonify({"motorista": auth.publico(m), "mudancas": mudancas})

    # Rota pública do app: freio simples em memória contra enxurrada (5 pedidos por
    # IP a cada hora, 40 por dia no total). O IP real vem do Caddy (X-Forwarded-For): a unit
    # passa --trusted-proxy ao waitress, que sem isso descarta o cabecalho e tudo vira 127.0.0.1.
    # O cadastro pelo link tem o próprio freio, contado no banco.
    _pedidos_cadastro: dict[str, list[float]] = {}
    LIMITE_CADASTRO_IP, LIMITE_CADASTRO_DIA = 5, 40

    def _freio_cadastro(ip: str) -> None:
        agora = time.time()
        for chave in list(_pedidos_cadastro):
            _pedidos_cadastro[chave] = [t for t in _pedidos_cadastro[chave] if agora - t < 86400]
            if not _pedidos_cadastro[chave]:
                del _pedidos_cadastro[chave]
        por_ip = [t for t in _pedidos_cadastro.get(ip, []) if agora - t < 3600]
        total_dia = sum(len(v) for v in _pedidos_cadastro.values())
        if len(por_ip) >= LIMITE_CADASTRO_IP or total_dia >= LIMITE_CADASTRO_DIA:
            raise cadastro.CadastroInvalido("Muitos pedidos de cadastro. Tente de novo mais tarde.", 429)

    @app.post("/api/cadastro")
    def cadastro_novo():
        """Sem login: motorista novo pede cadastro. Fica PENDENTE até o
        Hugo aprovar no painel; os documentos sobem na rota abaixo. Só o
        cadastro CRIADO conta no freio (erro de digitação não gasta cota)."""
        ip = request.remote_addr or "?"
        _freio_cadastro(ip)
        r = cadastro.criar_cadastro(conn(), corpo())
        _pedidos_cadastro.setdefault(ip, []).append(time.time())
        return jsonify(r), 201

    # Freio por IP das rotas públicas que usam a chave_envio (documentos,
    # situação, concluir): 60 por IP por hora em cada grupo, em memória.
    _pedidos_por_grupo: dict[tuple[str, str], list[float]] = {}
    LIMITE_ROTA_IP_HORA = 60

    def _freio(grupo: str) -> None:
        agora, ip = time.time(), request.remote_addr or "?"
        for chave in list(_pedidos_por_grupo):
            _pedidos_por_grupo[chave] = [t for t in _pedidos_por_grupo[chave] if agora - t < 3600]
            if not _pedidos_por_grupo[chave]:
                del _pedidos_por_grupo[chave]
        lista = _pedidos_por_grupo.setdefault((grupo, ip), [])
        if len(lista) >= LIMITE_ROTA_IP_HORA:
            raise cadastro.CadastroInvalido("Muitos pedidos. Tente de novo mais tarde.", 429)
        lista.append(agora)

    @app.post("/api/cadastro/<int:cadastro_id>/documentos")
    def cadastro_documento(cadastro_id):
        _freio("documentos")
        arq = request.files.get("arquivo")
        if arq is None or not arq.filename:
            raise cadastro.CadastroInvalido("Mande a foto no campo 'arquivo'.")
        _exigir_link_vivo_do_rascunho(cadastro_id)
        c = cadastro.guardar_documento(conn(), cadastro_id, request.form.get("chave_envio"), request.form.get("tipo"),
                                       arq.filename, arq.read())
        # Cadastro do link: quem avisa o grupo é o processar, depois do Enviar.
        # Atualização de quem já é motorista nunca avisa o grupo de cadastro novo.
        if (c["completo"] and not c.get("avisado_em")
                and c.get("origem") not in (cadastro.ORIGEM_LINK, atualizacao.ORIGEM_ATUALIZACAO)):
            import notificar_whatsapp
            _avisar_whatsapp("cadastro_novo", notificar_whatsapp.texto_cadastro_motorista(c, f"{_url_painel()}/motoristas"),
                             assinatura=f"cadastro:{cadastro_id}")
            cadastro.marcar_avisado(conn(), cadastro_id)
            c = cadastro.buscar_cadastro(conn(), cadastro_id)
        return jsonify(c)

    # ── Cadastro pelo link (WhatsApp -> navegador, sem app) ──────────────────
    # Atrás de cadastro_motorista_link.ativo; /api/cadastro e o envio de
    # documentos acima seguem valendo com a chave desligada.
    MSG_LINK_OFF = "Cadastro indisponível no momento."

    def _link_ativo() -> bool:
        return chaves_sistema.ligado(app.config["CONFIG_PROJETO"], "cadastro_motorista_link.ativo")

    def _exigir_link() -> None:
        if not _link_ativo():
            raise cadastro.CadastroInvalido(MSG_LINK_OFF, 503)

    @app.get("/cadastro")
    def cadastro_pagina():
        if not _link_ativo():
            return ("<!doctype html><html lang=pt-BR><meta charset=utf-8>"
                    "<meta name=viewport content='width=device-width,initial-scale=1'><title>Fresh Log</title>"
                    "<body style='font-family:sans-serif;padding:32px 16px;text-align:center'>"
                    f"<h1 style='font-size:20px'>{MSG_LINK_OFF}</h1></body></html>"), 503
        from regras.tipo_veiculo import TIPOS_VEICULO
        return render_template("cadastro_motorista.html", zonas=cadastro.ZONAS, dias=cadastro.DIAS, tipos=TIPOS_VEICULO)

    @app.get("/como-funciona")
    def como_funciona():
        """Página informativa pública (operação, pagamento, app, obrigatoriedades)
        pra quem vai se cadastrar. Não depende do link de cadastro estar ligado."""
        from regras.tarifa_motorista import TARIFAS_PADRAO
        return render_template("como_funciona_motorista.html", tarifas=list(TARIFAS_PADRAO.values()))

    @app.get("/privacidade")
    def privacidade_pagina():
        """Política de privacidade pública (exigida pela Google Play). Razão social e CNPJ vêm de
        config.yaml > privacidade_motorista.{razao_social, cnpj} (opcionais; sem eles aparece só
        "Fresh Log"). O e-mail de contato pode ser trocado por privacidade_motorista.contato_email."""
        cfg = (app.config["CONFIG_PROJETO"] or {}).get("privacidade_motorista") or {}
        return render_template("privacidade_motorista.html", atualizada_em="24/12/2026",
                               razao_social=cfg.get("razao_social") or "Fresh Log",
                               cnpj=cfg.get("cnpj") or "",
                               contato_email=cfg.get("contato_email") or "atendimento@freshlogbr.com")

    @app.post("/api/cadastro-link")
    def cadastro_link_novo():
        """Freio contado no banco (5/IP/hora, 40/24 h; restart não zera), à
        parte do /api/cadastro do app."""
        _exigir_link()
        r = cadastro.criar_cadastro_link(conn(), corpo(), ip=request.remote_addr or "?")
        return jsonify(r), 201

    @app.get("/api/cadastro/<int:cadastro_id>/situacao")
    def cadastro_link_situacao(cadastro_id):
        _exigir_link()
        _freio("situacao")
        return jsonify(cadastro.situacao_link(conn(), cadastro_id, request.args.get("chave_envio")))

    @app.post("/api/cadastro/<int:cadastro_id>/concluir")
    def cadastro_link_concluir(cadastro_id):
        _exigir_link()
        _freio("concluir")
        chave = corpo().get("chave_envio")
        _, gravou = cadastro.registrar_envio(conn(), cadastro_id, chave)
        primeiro_nome = cadastro.situacao_link(conn(), cadastro_id, chave)["primeiro_nome"]
        # Só a chamada que registrou o envio processa; repetir só responde (quem retenta é o timer).
        if gravou:
            # Vuupt + intervalo do WhatsApp levam 20-40 s: o motorista não espera.
            # A thread guardada em app.config é o gancho dos testes (join).
            t = threading.Thread(target=_processar_link_em_fundo, args=(cadastro_id,), daemon=True)
            app.config["THREAD_CADASTRO_LINK"] = t
            t.start()
        return jsonify({"ok": True, "primeiro_nome": primeiro_nome})

    def _processar_link_em_fundo(cadastro_id: int) -> None:
        from nucleo import cadastro_motorista_link
        if not cadastro_motorista_link.link_ativo(app.config["CONFIG_PROJETO"]):
            logger.info("cadastro_motorista_link.ativo desligado: cadastro #%s fica pro timer.", cadastro_id)
            return
        c = banco.conectar()
        try:
            cadastro_motorista_link.processar(c, app.config["CONFIG_PROJETO"], cadastro_id)
        except Exception:
            # O cadastro já está salvo e enviado; o timer de retentativa termina o serviço.
            logger.exception("Processar do cadastro #%s falhou (o timer retenta)", cadastro_id)
        finally:
            c.close()

    # ── Atualização cadastral de quem já é motorista (link pessoal) ──────────
    # Atrás de atualizacao_motoristas.ativo, independente do cadastro novo.
    def _atualizacao_ativa() -> bool:
        # mesmo critério do painel (_pagina_atualizacao_ligada): "false" entre aspas não liga
        return chaves_sistema.ligado(app.config["CONFIG_PROJETO"], "atualizacao_motoristas.ativo")

    def _exigir_atualizacao() -> None:
        if not _atualizacao_ativa():
            raise cadastro.CadastroInvalido(MSG_LINK_OFF, 503)

    def _pagina_simples(texto: str, codigo: int):
        return ("<!doctype html><html lang=pt-BR><meta charset=utf-8>"
                "<meta name=viewport content='width=device-width,initial-scale=1'><title>Fresh Log</title>"
                "<body style='font-family:sans-serif;padding:32px 16px;text-align:center'>"
                f"<h1 style='font-size:20px'>{texto}</h1></body></html>"), codigo

    def _exigir_link_vivo_do_rascunho(cadastro_id: int) -> None:
        """Upload de documento de rascunho de atualização: o link dono do rascunho
        tem de estar ligado, não cancelado, não vencido e não concluído. Outras
        origens passam direto (a chave_envio e o status ficam com o guardar_documento)."""
        c = conn()
        row = c.execute("SELECT origem FROM motoristas_cadastros WHERE id = ?", (cadastro_id,)).fetchone()
        if not row or row["origem"] != atualizacao.ORIGEM_ATUALIZACAO:
            return
        _exigir_atualizacao()
        atualizacao.exigir_link_vivo_do_rascunho(c, cadastro_id)

    @app.get("/atualizar/<token>")
    def atualizacao_pagina(token):
        if not _atualizacao_ativa():
            return _pagina_simples(MSG_LINK_OFF, 503)
        try:
            atualizacao._conferir_aberto(atualizacao._link(conn(), token), atualizacao._ts(None))
        except atualizacao.LinkInvalido:
            return _pagina_simples(atualizacao.MSG_LINK_INVALIDO, 404)   # sem dizer o motivo
        from regras.tipo_veiculo import TIPOS_VEICULO
        return render_template("cadastro_motorista.html", modo="atualizar", token=token, tipos=TIPOS_VEICULO,
                               zonas=[], dias=[])

    @app.post("/api/atualizacao/<token>/abrir")
    def atualizacao_abrir(token):
        _exigir_atualizacao()
        _freio("atualizacao")
        return jsonify(atualizacao.abrir(conn(), token, corpo().get("cpf")))

    @app.post("/api/atualizacao/<token>/dados")
    def atualizacao_dados(token):
        _exigir_atualizacao()
        _freio("atualizacao")
        d = corpo()
        return jsonify(atualizacao.gravar(conn(), token, d.get("chave_envio"), d))

    @app.post("/api/atualizacao/<token>/concluir")
    def atualizacao_concluir(token):
        _exigir_atualizacao()
        _freio("atualizacao")
        return jsonify(atualizacao.concluir(conn(), app.config["CONFIG_PROJETO"], token, corpo().get("chave_envio")))

    # ── Link único de troca de PIX (CPF + chave nova; vira pedido pendente) ──
    # Atrás de pix_motoristas.ativo. A equipe aprova na /motoristas.
    def _pix_ativo() -> bool:
        return chaves_sistema.ligado(app.config["CONFIG_PROJETO"], "pix_motoristas.ativo")

    @app.get("/pix")
    def pix_pagina():
        if not _pix_ativo():
            return _pagina_simples(MSG_LINK_OFF, 503)
        return render_template("pix_motorista.html")

    @app.post("/api/pix")
    def pix_novo():
        if not _pix_ativo():
            raise cadastro.CadastroInvalido(MSG_LINK_OFF, 503)
        _freio("pix")   # sem login: sem freio, CPF valido em loop faz pessoas() (le toda a bd_motoristas) a cada POST
        d = corpo()
        return jsonify(atualizacao.pedir_pix(conn(), d.get("cpf"), d.get("chave_pix"), d.get("data_nascimento"),
                                             ip=request.remote_addr or "?")), 201

    @app.post("/api/push-token")
    @requer_motorista
    def push_token():
        token = (corpo().get("token") or "").strip()[:300] or None
        conn().execute("UPDATE motoristas SET push_token = ?, atualizado_em = ? WHERE cpf = ?",
                       (token, banco.agora(), g.motorista["cpf"]))
        conn().commit()
        return jsonify({"ok": True})

    def _cfg_fotos() -> dict:
        # a config e lida na subida; so o liga/desliga vem da tela/config a cada chamada
        return {**app.config["VALIDACAO_FOTOS"],
                "ativo": chaves_sistema.ligado(app.config["CONFIG_PROJETO"], "api_motorista.validacao_fotos.ativo")}

    @app.get("/api/checklist")
    @requer_motorista
    def checklist():
        return jsonify({**operacao.carregar_checklist(conn()),
                        "validacao_fotos": validacao_fotos.publico(_cfg_fotos()),
                        "carregamento": {"ativo": carregamento.config_carregamento(app.config["CONFIG_PROJETO"])["ativo"]}})

    @app.get("/api/rotas")
    @requer_motorista
    def rotas():
        hoje = date.today()
        de = _data(request.args.get("de"), hoje)
        ate = _data(request.args.get("ate"), hoje + timedelta(days=1))
        return jsonify({"rotas": operacao.listar_rotas_motorista(conn(), agent_id(), de, ate)})

    @app.get("/api/rotas/<int:rota_id>")
    @requer_motorista
    def rota(rota_id):
        r = operacao.rota_do_motorista(conn(), rota_id, agent_id())
        return jsonify(operacao.montar_rota(conn(), r))

    @app.get("/api/rotas/<int:rota_id>/trajeto")
    @requer_motorista
    def rota_trajeto(rota_id):
        r = operacao.rota_do_motorista(conn(), rota_id, agent_id())
        if not operacao.rota_liberada(r):
            # rota de dia futuro abre as 00h: nem pontos nem chamada ao Google
            return jsonify({"pontos": [], "fonte": trajeto_rota.FONTE_LINHA_RETA, "assinatura": "",
                            "base": [trajeto_rota.COORD_CD[0], trajeto_rota.COORD_CD[1]]})
        chave =(app.config["CONFIG_PROJETO"].get("google_maps") or {}).get("api_key")
        return jsonify(trajeto_rota.trajeto(conn(), rota_id, chave))

    @app.get("/api/app-versao")
    def app_versao():
        return jsonify({"versao_atual": APK_VERSAO_ATUAL, "link": APK_LINK})

    @app.post("/api/rotas/<int:rota_id>/aceitar")
    @requer_motorista
    def aceitar(rota_id):
        d = corpo()
        return jsonify(operacao.aceitar_rota(conn(), rota_id, agent_id(), d.get("ocorrido_em"),
                                             d.get("latitude"), d.get("longitude"), d.get("uuid")))

    @app.post("/api/rotas/<int:rota_id>/recusar")
    @requer_motorista
    def recusar(rota_id):
        d = corpo()
        return jsonify(operacao.recusar_rota(conn(), rota_id, agent_id(), d.get("motivo"), d.get("ocorrido_em"), d.get("uuid")))

    @app.post("/api/rotas/<int:rota_id>/chegada-carregamento")
    @requer_motorista
    def chegada_carregamento(rota_id):
        d = corpo()
        return jsonify(operacao.informar_chegada_carregamento(conn(), rota_id, agent_id(), d.get("ocorrido_em"),
                                                              d.get("latitude"), d.get("longitude"), d.get("uuid")))

    @app.post("/api/rotas/<int:rota_id>/iniciar")
    @requer_motorista
    def iniciar(rota_id):
        d = corpo()
        return jsonify(operacao.iniciar_rota(conn(), rota_id, agent_id(), d.get("ocorrido_em"),
                                             d.get("latitude"), d.get("longitude"), d.get("uuid")))

    @app.post("/api/rotas/<int:rota_id>/finalizar")
    @requer_motorista
    def finalizar(rota_id):
        d = corpo()
        return jsonify(operacao.finalizar_rota(conn(), rota_id, agent_id(), d.get("km_informado"), d.get("pedagio"),
                                               d.get("observacoes"), d.get("ocorrido_em"), d.get("uuid")))

    @app.post("/api/paradas/<int:parada_id>/eventos")
    @requer_motorista
    def evento_parada(parada_id):
        resultado = operacao.registrar_evento_parada(conn(), parada_id, agent_id(), corpo())
        return jsonify(resultado), (200 if resultado["ja_registrado"] else 201)

    @app.post("/api/paradas/lote/eventos")
    @requer_motorista
    def evento_lote():
        """Baixa em grupo (Hugo, 26/11): mesmo resultado pros pedidos do mesmo
        embarcador, destinatario e endereco. Corpo: {tipo, itens: [{parada_id, uuid}], ...
        o resto igual ao evento de parada}. Cada pedido ganha o proprio evento."""
        resultado = operacao.registrar_evento_lote(conn(), agent_id(), corpo())
        return jsonify(resultado), (200 if resultado["ja_registrado"] else 201)

    def _extensao_foto(arquivo) -> str:
        ext = (arquivo.filename.rsplit(".", 1)[-1] if "." in arquivo.filename else "jpg").lower()
        if ext not in EXTENSOES_FOTO:
            raise OperacaoInvalida(f"Extensão não aceita: .{ext}")
        return ext

    def _guardar_foto(conteudo: bytes, codigo_pasta: str, tipo: str, uuid: str, ext: str) -> tuple[str, str | None]:
        """Grava em disco (pasta_comprovantes/<codigo>/) e, best-effort, no
        GCS. Devolve (caminho relativo em disco, caminho GCS ou None)."""
        sha = hashlib.sha256(conteudo).hexdigest()
        pasta = app.config["PASTA_COMPROVANTES"] / secure_filename(codigo_pasta)
        pasta.mkdir(parents=True, exist_ok=True)
        nome = f"{tipo.lower()}_{secure_filename(uuid or sha[:16])}.{ext}"
        caminho = pasta / nome
        caminho.write_bytes(conteudo)

        caminho_gcs = None
        if app.config["GCS_ATIVO"] and app.config["CONFIG_PROJETO"].get("gcs"):
            try:
                from documentos_pedido.storage_gcs import enviar_documento
                caminho_gcs = enviar_documento(app.config["CONFIG_PROJETO"], caminho, codigo_pasta, tipo.capitalize())
            except Exception as e:
                logger.warning(f"Foto {nome} salva em disco, mas não subiu pro GCS: {e}")
        relativo = str(caminho.relative_to(_RAIZ)) if _RAIZ in caminho.parents else str(caminho)
        return relativo, caminho_gcs

    def _validar_conteudo(tipo: str, conteudo: bytes, sha: str, *, parada=None, rota_id=None,
                          nf=None, valor=None, no_ato=True) -> dict | None:
        """Roda (ou reaproveita) a validação da foto. Devolve o dict do
        resultado ou None quando não há nada a registrar.

        Reaproveita por sha256: a foto conferida no ato (POST /api/fotos/validar,
        com o motorista ainda no cliente) chega depois pela fila offline e
        NÃO é cobrada de novo no modelo."""
        cfg = _cfg_fotos()
        nfs = validacao_fotos.nfs_do_pedido(conn(), parada["codigo"]) if parada is not None else []
        codigos = validacao_fotos.codigos_base(parada["codigo"]) if parada is not None else []
        ja = validacao_fotos.buscar_validacao(conn(), sha)
        if ja and ja["tipo"] == tipo:
            salvo = {"resultado": ja["resultado"], "motivo": ja["motivo"], "nitidez": ja["nitidez"],
                     "modelo": ja["modelo"], **ja.get("dados", {})}
            # A mesma foto pode servir a outra parada (canhoteira com
            # várias entregas): refaz a decisão com a leitura guardada.
            novo = validacao_fotos.redecidir_canhoto(cfg, salvo, nfs_esperadas=nfs, nf_alvo=nf, codigos_pedido=codigos) \
                if tipo == validacao_fotos.TIPO_CANHOTO else None
            return {**(novo or salvo), "no_ato": bool(ja["no_ato"])}
        if not cfg["ativo"]:
            return None
        r = validacao_fotos.validar_foto(cfg, tipo, conteudo, nfs_esperadas=nfs, nf_alvo=nf, valor_informado=valor,
                                         codigos_pedido=codigos)
        validacao_fotos.registrar_validacao(
            conn(), sha, tipo, r, agent_id(),
            f"parada:{parada['id']}" if parada is not None else (f"rota:{rota_id}" if rota_id else None),
            no_ato=no_ato)
        conn().commit()
        return {**r, "no_ato": no_ato}

    @app.post("/api/fotos/validar")
    @requer_motorista
    def validar_foto_endpoint():
        """Confere a foto ANTES do envio definitivo, com o motorista ainda
        no cliente (Hugo, 12/09). Multipart: arquivo, tipo (CANHOTO |
        PEDAGIO), parada_id (canhoto) ou rota_id (pedágio), nf (a NF que
        ESTA foto deve mostrar -- um canhoto por NF), valor (pedágio),
        tentativa (1, 2, ...).

        Nunca grava a foto: só devolve o veredito e guarda o resultado
        por sha256 pra a fila não pagar o modelo de novo. Com a validação
        desligada devolve NAO_VERIFICADO e pode_seguir=true -- o app segue
        exatamente como hoje."""
        cfg = _cfg_fotos()
        arquivo = request.files.get("arquivo")
        if arquivo is None or not arquivo.filename:
            raise OperacaoInvalida("Envie o arquivo no campo 'arquivo' (multipart).")
        tipo = (request.form.get("tipo") or validacao_fotos.TIPO_CANHOTO).upper()
        _extensao_foto(arquivo)
        try:
            tentativa = int(request.form.get("tentativa") or 1)
        except ValueError:
            tentativa = 1

        parada = None
        rota_id = None
        if request.form.get("parada_id"):
            parada = conn().execute("SELECT id, codigo, rota_id FROM nucleo_paradas WHERE id = ?",
                                    (request.form["parada_id"],)).fetchone()
            if not parada:
                raise OperacaoInvalida("Parada não encontrada.", 404)
            operacao.rota_do_motorista(conn(), parada["rota_id"], agent_id())
        elif request.form.get("rota_id"):
            rota_id = operacao.rota_do_motorista(conn(), int(request.form["rota_id"]), agent_id())["id"]

        conteudo = arquivo.read()
        sha = hashlib.sha256(conteudo).hexdigest()
        valor = request.form.get("valor")
        try:
            valor_f = float(str(valor).replace(",", ".")) if valor else None
        except ValueError:
            valor_f = None
        r = _validar_conteudo(tipo, conteudo, sha, parada=parada, rota_id=rota_id,
                              nf=request.form.get("nf"), valor=valor_f, no_ato=True)
        if r is None:
            r = {"resultado": validacao_fotos.NAO_VERIFICADO, "motivo": "Validação automática desligada."}
        elif r.get("guardar_como") == validacao_fotos.TIPO_FACHADA and parada is not None:
            # Fachada/portão: não vale como canhoto, mas fica guardada
            # (Hugo, 20/11). O app recusa a foto e pede o canhoto.
            # Falha ao guardar NÃO pode virar erro HTTP: o app trata erro
            # como "sem sinal" e aceitaria a fachada como canhoto.
            uuid = f"fachada-{sha[:16]}"
            try:
                caminho, caminho_gcs = _guardar_foto(conteudo, parada["codigo"] or f"parada-{parada['id']}",
                                                     validacao_fotos.TIPO_FACHADA, uuid, _extensao_foto(arquivo))
                operacao.registrar_comprovante(conn(), parada["id"], agent_id(), validacao_fotos.TIPO_FACHADA, uuid,
                                               caminho, sha, len(conteudo), banco.agora(), caminho_gcs, validacao=r)
            except Exception as e:  # noqa: BLE001
                conn().rollback()
                logger.warning(f"Fachada da parada {parada['id']} não guardada ({type(e).__name__}: {e}); veredito segue.")
        return jsonify({**validacao_fotos.aplicar_tentativas(cfg, r, tentativa), "sha256": sha})

    @app.post("/api/rotas/<int:rota_id>/carregamento")
    @requer_motorista
    def confirmar_carregamento(rota_id):
        """Checklist de carregamento (multipart): arquivo (foto do bau), carregador, uuid,
        desmarcados (JSON [{parada_id, motivo, observacao}]), tentativa. Foto reprovada
        trava (409 com o veredito, nada gravado) ate esgotar as tentativas.
        Um POST por rota de cada vez (o segundo leva 409 sem modelo nem Vuupt); o orcamento de
        tempo da ida a Vuupt conta desde aqui (foto e modelo inclusos)."""
        inicio = carregamento._relogio()
        rota = operacao.rota_do_motorista(conn(), rota_id, agent_id())
        with carregamento.checklist_em_andamento(rota["id"]):
            return _checklist_carregamento(rota, inicio)

    def _checklist_carregamento(rota, inicio):
        uuid = (request.form.get("uuid") or "").strip()
        ja = carregamento.carregamento_do_motorista_atual(conn(), rota)   # de outro motorista nao vale
        if ja and uuid and ja["uuid"] == uuid:
            # reenvio do mesmo checklist (fila offline): nada de segunda foto em disco
            return jsonify({"ok": True, "carregamento": ja, "rota": operacao.montar_rota(conn(), rota)})
        # barreiras antes de gastar o modelo e de gravar foto em disco (confirmar() repete, mas tarde demais)
        if not uuid:
            raise OperacaoInvalida("Carregamento sem uuid (gerado no aparelho).")
        if ja:
            raise OperacaoInvalida("Checklist de carregamento já confirmado para esta rota.", 409)
        if rota["status"] == banco.ROTA_EM_ROTA:
            raise OperacaoInvalida("Rota já iniciada: o checklist de carregamento é antes de sair.", 409)
        if not carregamento.exigido(rota, carregamento.config_carregamento()):
            raise OperacaoInvalida("Essa rota não pede checklist de carregamento.", 409)
        arquivo = request.files.get("arquivo")
        if arquivo is None or not arquivo.filename:
            raise OperacaoInvalida("Envie a foto do baú no campo 'arquivo' (multipart).")
        ext = _extensao_foto(arquivo)
        try:
            desmarcados = json.loads(request.form.get("desmarcados") or "[]")
            if not isinstance(desmarcados, list) or not all(isinstance(d, dict) for d in desmarcados):
                raise ValueError
        except ValueError:
            raise OperacaoInvalida("Campo 'desmarcados' deve ser uma lista JSON.")
        pedidos = carregamento._validar_desmarcados(conn(), rota["id"], desmarcados)   # 400/409 antes do modelo
        carregamento.conferir_teto(conn(), rota, agent_id(), pedidos)                   # 429 antes do modelo e da foto
        try:
            tentativa = int(request.form.get("tentativa") or 1)
        except ValueError:
            tentativa = 1
        tentativa = max(tentativa, 1)

        conteudo = arquivo.read()
        sha = hashlib.sha256(conteudo).hexdigest()
        r = _validar_conteudo(validacao_fotos.TIPO_CARREGAMENTO, conteudo, sha, rota_id=rota["id"], no_ato=True)
        if r is None:
            r = {"resultado": validacao_fotos.NAO_VERIFICADO, "motivo": "Validação automática desligada."}
        veredito = validacao_fotos.aplicar_tentativas(_cfg_fotos(), r, tentativa)
        if not veredito["pode_seguir"]:
            return jsonify({**veredito, "ok": False, "sha256": sha, "erro": veredito.get("motivo") or "Foto reprovada."}), 409

        caminho, _gcs = _guardar_foto(conteudo, f"rota-{rota['id']}", validacao_fotos.TIPO_CARREGAMENTO, uuid, ext)
        foto = {"caminho": caminho, "sha256": sha, "resultado": veredito.get("resultado"),
                "ocupacao_pct": veredito.get("ocupacao_pct"), "revisao_humana": bool(veredito.get("revisao_humana"))}
        res = carregamento.confirmar(conn(), rota, agent_id(), carregador=request.form.get("carregador"), uuid=uuid,
                                     desmarcados=desmarcados, foto=foto, inicio=inicio)
        if not res["ok"]:
            erros = "; ".join(f"{f['codigo']}: {f['erro']}" for f in res["falhas"])
            return jsonify({**res, "erro": f"Não foi possível tirar da rota: {erros}"}), 409
        rota = conn().execute("SELECT * FROM nucleo_rotas WHERE id = ?", (rota["id"],)).fetchone()
        return jsonify({"ok": True, "carregamento": res["carregamento"], "rota": operacao.montar_rota(conn(), rota)})

    @app.post("/api/paradas/<int:parada_id>/comprovantes")
    @requer_motorista
    def comprovante(parada_id):
        arquivo = request.files.get("arquivo")
        if arquivo is None or not arquivo.filename:
            raise OperacaoInvalida("Envie o arquivo no campo 'arquivo' (multipart).")
        tipo = (request.form.get("tipo") or "CANHOTO").upper()
        # `tipo` vira parte do nome do arquivo: valida antes de gravar em disco
        if tipo not in operacao.TIPOS_COMPROVANTE:
            raise OperacaoInvalida(f"Tipo de comprovante inválido: {tipo!r}.")
        uuid = (request.form.get("uuid") or "").strip()
        capturado_em = request.form.get("capturado_em") or banco.agora()
        ext = _extensao_foto(arquivo)

        # Valida posse/idempotência ANTES de gravar em disco
        ja = conn().execute("SELECT id FROM nucleo_comprovantes WHERE uuid = ?", (uuid,)).fetchone() if uuid else None
        if ja:
            return jsonify({"id": ja["id"], "ja_registrado": True})
        p = conn().execute("SELECT id, codigo, rota_id FROM nucleo_paradas WHERE id = ?", (parada_id,)).fetchone()
        if not p:
            raise OperacaoInvalida("Parada não encontrada.", 404)
        operacao.rota_do_motorista(conn(), p["rota_id"], agent_id())

        conteudo = arquivo.read()
        sha = hashlib.sha256(conteudo).hexdigest()
        codigo = p["codigo"] or f"parada-{parada_id}"
        # Já validada no ato? reaproveita. Senão (motorista sem sinal na
        # hora), valida agora marcando no_ato=false -- o painel vê que a
        # conferência não aconteceu com o motorista no cliente.
        validacao = _validar_conteudo(tipo, conteudo, sha, parada=p, nf=request.form.get("nf"), no_ato=False) \
            if tipo == validacao_fotos.TIPO_CANHOTO else None
        if validacao and validacao.get("guardar_como") == validacao_fotos.TIPO_FACHADA:
            # Chegou pela fila (sem sinal na hora) e não é canhoto: guarda
            # como FACHADA -- a parada continua sem canhoto (Hugo, 20/11).
            tipo = validacao_fotos.TIPO_FACHADA
        # Texto na posição de leitura (Hugo, 20/11); o sha256 segue o do
        # original (idempotência e cache da validação).
        gravar = validacao_fotos.corrigir_orientacao(conteudo, validacao)
        if gravar is not conteudo:
            ext = "jpg"
        caminho, caminho_gcs = _guardar_foto(gravar, codigo, tipo, uuid or sha[:16], ext)
        resultado = operacao.registrar_comprovante(
            conn(), parada_id, agent_id(), tipo, uuid or sha, caminho, sha, len(gravar), capturado_em, caminho_gcs,
            validacao=validacao,
        )
        return jsonify({**resultado, "gcs": caminho_gcs is not None,
                        "validacao": (validacao or {}).get("resultado")}), 201

    @app.post("/api/paradas/lote/comprovantes")
    @requer_motorista
    def comprovante_lote():
        """Foto unica do grupo (multipart): arquivo, tipo, uuid (do lote), itens (JSON
        [{parada_id, uuid}]), capturado_em. Grava a foto UMA vez e uma linha de
        comprovante por pedido; sempre fica pra conferencia manual."""
        arquivo = request.files.get("arquivo")
        if arquivo is None or not arquivo.filename:
            raise OperacaoInvalida("Envie o arquivo no campo 'arquivo' (multipart).")
        tipo = (request.form.get("tipo") or "CANHOTO").upper()
        if tipo not in operacao.TIPOS_COMPROVANTE or tipo == validacao_fotos.TIPO_FACHADA:
            raise OperacaoInvalida(f"Tipo de comprovante inválido: {tipo!r}.")
        uuid = (request.form.get("uuid") or "").strip()
        if not uuid:
            raise OperacaoInvalida("Comprovante do grupo sem uuid.")
        ext = _extensao_foto(arquivo)
        itens = operacao.itens_do_lote(request.form.get("itens"))
        paradas = operacao.validar_grupo_lote(conn(), agent_id(), itens, exigir_abertas=False)

        # Reenvio da fila: se todos ja existem, nao grava a foto de novo
        marcas = ",".join("?" * len(itens))
        existentes = {r["uuid"] for r in conn().execute(
            f"SELECT uuid FROM nucleo_comprovantes WHERE uuid IN ({marcas})", [i["uuid"] for i in itens])}
        if all(i["uuid"] in existentes for i in itens):
            return jsonify({"ja_registrado": True, "itens": [{"parada_id": i["parada_id"], "ja_registrado": True} for i in itens]})

        conteudo = arquivo.read()
        sha = hashlib.sha256(conteudo).hexdigest()
        codigo = f"grupo-{paradas[0]['codigo'] or paradas[0]['id']}"
        caminho, caminho_gcs = _guardar_foto(conteudo, codigo, tipo, uuid, ext)
        resultado = operacao.registrar_comprovante_lote(
            conn(), agent_id(), tipo, uuid, itens, caminho, sha, len(conteudo),
            request.form.get("capturado_em") or banco.agora(), caminho_gcs)
        return jsonify({**resultado, "gcs": caminho_gcs is not None}), (200 if resultado["ja_registrado"] else 201)

    @app.post("/api/rotas/<int:rota_id>/pedagios")
    @requer_motorista
    def pedagio(rota_id):
        """Pedágio/despesa da rota (Hugo, 11/09): recibo + valor. Multipart: arquivo
        (foto, obrigatória), uuid, capturado_em, tipo, descricao (Outros).

        Despesas somadas (07/12): um lançamento tem até MAX_FOTOS_DESPESA recibos e o
        app manda UM por requisição (o uploader nativo só leva 1 arquivo): `uuid` é do
        lançamento, `ordem` (1..N) e `total_fotos` (N) dizem qual recibo é. O lançamento
        fica RECEBENDO e só vira PENDENTE (painel/extrato) quando o último chega.
        - PEDAGIO: `valor` é o TOTAL do lançamento (repetido em cada requisição); as
          fotos não têm valor.
        - Demais tipos: `valor`, `parada_id` e `origem` são do recibo; o lançamento soma.
        App antigo: sem ordem/total_fotos = 1 recibo, pendente na hora."""
        arquivo = request.files.get("arquivo")
        if arquivo is None or not arquivo.filename:
            raise OperacaoInvalida("Envie a foto do recibo no campo 'arquivo' (multipart).")
        uuid = (request.form.get("uuid") or "").strip()
        valor = request.form.get("valor")
        capturado_em = request.form.get("capturado_em") or banco.agora()
        try:
            ordem = int(request.form.get("ordem") or 1)
            total = int(request.form.get("total_fotos") or 1)
        except ValueError:
            raise OperacaoInvalida("Ordem e total de fotos devem ser números.")
        # Antes de ler a foto, conferir com a IA e gravar em disco: ordem/total fora do limite
        # não pode custar uma chamada paga nem deixar arquivo órfão.
        if not 1 <= total <= banco.MAX_FOTOS_DESPESA:
            raise OperacaoInvalida(f"Um lançamento tem de 1 a {banco.MAX_FOTOS_DESPESA} fotos.")
        if not 1 <= ordem <= total:
            raise OperacaoInvalida("Ordem da foto fora do total do lançamento.")
        ext = _extensao_foto(arquivo)

        # Esse recibo já chegou (fila offline reenviando): não grava de novo.
        ja = operacao.foto_despesa_ja_registrada(conn(), uuid, ordem, agent_id()) if uuid else None
        if ja:
            return jsonify({"id": ja, "ja_registrado": True})
        rota = operacao.rota_do_motorista(conn(), rota_id, agent_id())

        conteudo = arquivo.read()
        sha = hashlib.sha256(conteudo).hexdigest()
        try:
            valor_f = float(str(valor).replace(",", ".")) if valor else None
        except ValueError:
            valor_f = None
        # Despesa adicional (Hugo, 14/09): mesmo endpoint, `tipo` + `descricao`. A
        # conferência automática só sabe ler recibo de pedágio -- e, com várias fotos
        # num total só, não compara o valor (cada foto é um pedaço do total).
        tipo = (request.form.get("tipo") or banco.DESPESA_PEDAGIO).strip().upper()
        descricao = request.form.get("descricao")
        if tipo not in banco.TIPOS_DESPESA:
            raise OperacaoInvalida("Tipo de despesa inválido.")
        if tipo == banco.DESPESA_OUTROS and not (descricao or "").strip():
            raise OperacaoInvalida("Descreva a despesa (tipo Outros).")
        parada_id = (request.form.get("parada_id") or "").strip() or None
        if tipo in banco.DESPESAS_COM_PEDIDO and not parada_id:
            raise OperacaoInvalida(f"Informe o pedido de referência ({banco.TIPOS_DESPESA[tipo]}).")
        validacao = _validar_conteudo(validacao_fotos.TIPO_PEDAGIO, conteudo, sha, rota_id=rota["id"],
                                      valor=valor_f if total == 1 else None, no_ato=False) if tipo == banco.DESPESA_PEDAGIO else None
        base = uuid or sha[:16]
        caminho, caminho_gcs = _guardar_foto(conteudo, f"rota-{rota['id']}", tipo, base if total == 1 else f"{base}_{ordem}", ext)
        item = {"caminho_local": caminho, "caminho_gcs": caminho_gcs, "sha256": sha, "tamanho_bytes": len(conteudo),
                "hash_visual": duplicidade_recibo.hash_visual(conteudo), "origem": request.form.get("origem"),
                "valor": valor, "parada_id": parada_id, "validacao": validacao}
        resultado = operacao.registrar_foto_despesa(
            conn(), rota_id, agent_id(), uuid or sha, tipo, item, ordem=ordem, total=total, valor_total=valor,
            descricao=descricao, capturado_em=capturado_em)
        return jsonify({**resultado, "gcs": caminho_gcs is not None, "pedagios": operacao.listar_pedagios(conn(), rota_id)}), 201

    @app.post("/api/rotas/<int:rota_id>/pedagios/<int:pedagio_id>/cancelar")
    @requer_motorista
    def cancelar_pedagio(rota_id, pedagio_id):
        """Motorista desiste de um pedágio que mandou por engano. Só enquanto
        PENDENTE (409 se o painel já revisou). Devolve a lista atualizada."""
        return jsonify({"pedagios": operacao.cancelar_pedagio(conn(), rota_id, pedagio_id, agent_id())})

    @app.post("/api/gps")
    @requer_motorista
    def gps():
        pontos = corpo().get("pontos") or []
        if not isinstance(pontos, list):
            raise OperacaoInvalida("Envie {'pontos': [...]}.")
        return jsonify({"novos": operacao.registrar_gps(conn(), agent_id(), pontos[:2000])})

    @app.get("/abrir/ofertas")
    def abrir_ofertas():
        """Link do aviso de rota disponivel (WhatsApp so torna clicavel https):
        abre o app na aba Ofertas. Pagina fixa, sem dado nenhum."""
        destino = "freshlogmotorista://ofertas"
        return ("<!doctype html><html lang=pt-BR><meta charset=utf-8>"
                "<meta name=viewport content='width=device-width,initial-scale=1'><title>Fresh Log</title>"
                f"<meta http-equiv=refresh content='0;url={destino}'>"
                "<body style='font-family:sans-serif;padding:32px 16px;text-align:center'>"
                "<h1 style='font-size:20px'>Rota disponível</h1>"
                f"<p><a href='{destino}' style='display:inline-block;padding:14px 22px;background:#1b7f4c;color:#fff;"
                "border-radius:10px;text-decoration:none;font-weight:700'>Abrir o app Fresh Log</a></p>"
                "<p style='color:#666'>Se não abrir, entre no app e toque em Ofertas.</p></body></html>")

    @app.get("/abrir/ofertas/<token>")
    def abrir_oferta(token):
        """Pagina publica da oferta de rota sem aceite (Hugo, 19/11): resumo,
        coleta, valor, pagamento, botao pro app e pro cadastro. Token assinado
        (ofertas_rota_enviada.token_oferta); invalido = 404 sem dizer por que."""
        from nucleo import ofertas_rota_enviada
        oferta = ofertas_rota_enviada.oferta_por_token(conn(), app.config["SECRET_TOKENS"], token)
        if oferta is None:
            return render_template("oferta_rota.html", oferta=None), 404
        return render_template("oferta_rota.html", oferta=ofertas_rota_enviada.dados_pagina(conn(), oferta),
                               abrir_app="freshlogmotorista://ofertas")

    def _ofertas_do_piloto(saida: dict) -> dict:
        """Piloto da oferta completa: o app liga alarme e "ver rota completa"; a escolhida leva valor e saída."""
        from nucleo import desistencia_oferta, oferta_detalhe
        if not oferta_detalhe.piloto(agent_id()):
            return saida
        saida["piloto"] = True
        chave = (app.config["CONFIG_PROJETO"].get("google_maps") or {}).get("api_key")
        fixo = oferta_detalhe.motorista_fixo(conn(), agent_id())      # fixo e esporadico recebem em datas diferentes
        for o in saida["abertas"] + saida["minhas"]:
            o["pagamento"] = oferta_detalhe.texto_pagamento(o["data_alvo"], fixo)
        for o in saida["minhas"]:
            try:
                d = oferta_detalhe.detalhe(conn(), agent_id(), o["rascunho_id"], chave)
            except sqlite3.Error:
                # Valor e saida sao enfeite: a lista de ofertas nao cai por causa deles.
                logger.exception("Detalhe da oferta %s falhou na lista do motorista %s", o["rascunho_id"], agent_id())
                d = None
            if d:
                o["valor_aproximado"], o["saida"] = d["valor_aproximado"], d["saida"]
            o["pode_desistir"] = desistencia_oferta.pode_desistir(conn(), o.get("rota_id"))
        return saida

    @app.get("/api/ofertas")
    @requer_motorista
    def ofertas():
        return jsonify(_ofertas_do_piloto(operacao.listar_ofertas(conn(), agent_id())))

    @app.get("/api/ofertas/<int:oferta_id>/detalhe")
    @requer_motorista
    def oferta_detalhe_rota(oferta_id):
        from nucleo import oferta_detalhe
        dados = oferta_detalhe.detalhe(conn(), agent_id(), oferta_id,
                                       (app.config["CONFIG_PROJETO"].get("google_maps") or {}).get("api_key"))
        if dados is None:
            raise OperacaoInvalida("Essa rota não está disponível pra você.", 404)
        return jsonify(dados)

    @app.get("/abrir/oferta/<int:oferta_id>")
    def abrir_oferta_direta(oferta_id):
        """Link do WhatsApp de rota nova: abre o app direto nessa oferta. Pagina fixa, sem dado nenhum."""
        destino = f"freshlogmotorista://oferta/{oferta_id}"
        return ("<!doctype html><html lang=pt-BR><meta charset=utf-8>"
                "<meta name=viewport content='width=device-width,initial-scale=1'><title>Fresh Log</title>"
                f"<meta http-equiv=refresh content='0;url={destino}'>"
                "<body style='font-family:sans-serif;padding:32px 16px;text-align:center'>"
                "<h1 style='font-size:20px'>Rota disponível</h1>"
                f"<p><a href='{destino}' style='display:inline-block;padding:14px 22px;background:#1b7f4c;color:#fff;"
                "border-radius:10px;text-decoration:none;font-weight:700'>Abrir a rota no app Fresh Log</a></p>"
                "<p style='color:#666'>Se não abrir, entre no app e toque em Ofertas.</p></body></html>")

    # ── Rota divulgada em grupos de WhatsApp (Hugo, 24/12; nucleo/divulgacao_rota.py) ──
    # Link publico /r/<id>-<assinatura>: rota completa, "Quero esta rota" (reserva de 15 min), fila e
    # confirmacao por CPF e PIN, pelo app ou por cadastro novo. Quem e quem: a chave `k` do navegador.
    def _divulgacao_oferta(token: str) -> int:
        from nucleo import divulgacao_rota
        if not divulgacao_rota.ligada(app.config["CONFIG_PROJETO"]):
            raise OperacaoInvalida("Página indisponível no momento.", 503)
        oferta_id = divulgacao_rota.oferta_do_token(app.config["SECRET_TOKENS"], token)
        if oferta_id is None:
            raise OperacaoInvalida("Rota não encontrada. Confira o link no grupo.", 404)
        return oferta_id

    def _divulgacao_resposta(oferta_id: int, chave, com_rota: bool = True) -> dict:
        from nucleo import divulgacao_rota, oferta_detalhe, ofertas_rota_enviada
        est = divulgacao_rota.estado(conn(), oferta_id, chave)
        saida = {"estado": est, "k": chave or None}
        if com_rota and est["situacao"] != divulgacao_rota.S_ENCERRADA:
            d = oferta_detalhe.detalhe_publico(conn(), oferta_id, (app.config["CONFIG_PROJETO"].get("google_maps") or {}).get("api_key"),
                                               tipo=divulgacao_rota.carro_escolhido(conn(), oferta_id))
            if d and est["situacao"] == divulgacao_rota.S_ESCOLHIDA:
                d = {**d, "paradas": [], "caminho": []}      # rota que ja e de outro: sem endereco
            if d:
                d["coleta"] = ofertas_rota_enviada.LOCAL_COLETA
            # dia do pagamento so pra quem ja se sabe quem e (Hugo, 25/12): quem confirmou a rota (fixo ou
            # esporadico) e quem ja enviou o cadastro pelo link (entra como esporadico)
            if d and est["situacao"] == divulgacao_rota.S_CONFIRMADA:
                dono = conn().execute("SELECT escolhido_por FROM ofertas_rota WHERE rascunho_id = ?", (oferta_id,)).fetchone()
                d["pagamento"] = oferta_detalhe.texto_pagamento(d["data_alvo"], oferta_detalhe.motorista_fixo(conn(), dono[0]))
            elif d and est["situacao"] == divulgacao_rota.S_CADASTRO and est.get("enviado"):
                d["pagamento"] = oferta_detalhe.texto_pagamento(d["data_alvo"])
            saida["rota"] = d
        return saida

    @app.get("/r/<token>")
    def divulgacao_pagina(token):
        from nucleo import divulgacao_rota
        if not divulgacao_rota.ligada(app.config["CONFIG_PROJETO"]):
            return _pagina_simples("Página indisponível no momento.", 503)
        if divulgacao_rota.oferta_do_token(app.config["SECRET_TOKENS"], token) is None:
            return _pagina_simples("Rota não encontrada. Confira o link no grupo.", 404)
        return render_template("divulgacao_rota.html", token=token, cadastro_ligado=_link_ativo(), link_apk=APK_LINK,
                               minutos_reserva=divulgacao_rota.RESERVA_MIN, minutos_fila=divulgacao_rota.RESERVA_FILA_MIN)

    @app.get("/api/divulgacao/<token>")
    def divulgacao_estado(token):
        from nucleo import divulgacao_rota
        oferta_id = _divulgacao_oferta(token)
        if not request.args.get("leve"):       # a carga da pagina conta uma abertura do link; a consulta de 8 em 8 s nao
            try:
                divulgacao_rota.registrar_visita(conn(), oferta_id, request.args.get("v"))
            except sqlite3.Error as e:
                logger.warning("divulgacao: contador de aberturas nao gravou (%s)", e)
        return jsonify(_divulgacao_resposta(oferta_id, request.args.get("k"), com_rota=not request.args.get("leve")))

    @app.post("/api/divulgacao/<token>/reservar")
    def divulgacao_reservar(token):
        from nucleo import divulgacao_rota
        oferta_id = _divulgacao_oferta(token)
        _freio("divulgacao")
        chave = divulgacao_rota.reservar(conn(), oferta_id, corpo().get("k"), request.remote_addr)
        return jsonify(_divulgacao_resposta(oferta_id, chave, com_rota=False))

    @app.post("/api/divulgacao/<token>/fila")
    def divulgacao_fila(token):
        from nucleo import divulgacao_rota
        oferta_id = _divulgacao_oferta(token)
        _freio("divulgacao")
        d = corpo()
        chave = divulgacao_rota.entrar_fila(conn(), oferta_id, d.get("k"), d.get("nome"), d.get("telefone"), request.remote_addr)
        return jsonify(_divulgacao_resposta(oferta_id, chave, com_rota=False))

    @app.post("/api/divulgacao/<token>/desistir")
    def divulgacao_desistir(token):
        from nucleo import divulgacao_rota
        oferta_id = _divulgacao_oferta(token)
        _freio("divulgacao")
        chave = corpo().get("k")
        divulgacao_rota.desistir(conn(), oferta_id, chave)
        return jsonify(_divulgacao_resposta(oferta_id, chave, com_rota=False))

    @app.post("/api/divulgacao/<token>/confirmar")
    def divulgacao_confirmar(token):
        """Quem tem a reserva entra com CPF e PIN (mesmo login do app, com a mesma trava de tentativas)."""
        from nucleo import divulgacao_rota
        oferta_id = _divulgacao_oferta(token)
        _freio("divulgacao_login")
        d = corpo()
        m = auth.autenticar(conn(), d.get("cpf", ""), d.get("pin", ""))
        # PIN provisorio nao faz nada na API antes da troca (requer_motorista): aqui tambem nao pega rota
        if m.get("trocar_pin"):
            raise OperacaoInvalida("Seu PIN ainda é o provisório. Abra o app Fresh Log, troque o PIN e volte aqui pra confirmar.", 403)
        divulgacao_rota.confirmar(conn(), oferta_id, d.get("k"), m.get("agent_id"),
                                  ClienteMarketplace.do_config(app.config["CONFIG_PROJETO"]))
        return jsonify(_divulgacao_resposta(oferta_id, d.get("k"), com_rota=False))

    @app.post("/api/divulgacao/<token>/confirmar-app")
    @requer_motorista
    def divulgacao_confirmar_app(token):
        """"Abrir no app": quem ja esta logado confirma a reserva sem digitar nada."""
        from nucleo import divulgacao_rota
        oferta_id = _divulgacao_oferta(token)
        divulgacao_rota.confirmar(conn(), oferta_id, corpo().get("k"), agent_id(),
                                  ClienteMarketplace.do_config(app.config["CONFIG_PROJETO"]))
        return jsonify({"ok": True, "rascunho_id": oferta_id})

    @app.post("/api/divulgacao/<token>/cadastro")
    def divulgacao_cadastro(token):
        """Quem tem a reserva comecou o cadastro pelo link: a rota fica guardada pra esse cadastro."""
        from nucleo import divulgacao_rota
        oferta_id = _divulgacao_oferta(token)
        _freio("divulgacao")
        d = corpo()
        try:
            cadastro_id = int(d.get("cadastro_id"))
        except (TypeError, ValueError):
            raise OperacaoInvalida("Cadastro não encontrado.", 404)
        divulgacao_rota.vincular_cadastro(conn(), oferta_id, d.get("k"), cadastro_id, d.get("chave_envio"))
        return jsonify(_divulgacao_resposta(oferta_id, d.get("k"), com_rota=False))

    @app.post("/api/ofertas/<int:rascunho_id>/escolher")
    @requer_motorista
    def escolher(rascunho_id):
        # A disputa é na página pública do marketplace (Hugo, 14/09).
        return jsonify(_ofertas_do_piloto(operacao.escolher_oferta(
            conn(), agent_id(), rascunho_id, marketplace=ClienteMarketplace.do_config(app.config["CONFIG_PROJETO"]))))

    @app.post("/api/ofertas/<int:rascunho_id>/cancelar")
    @requer_motorista
    def cancelar_escolha(rascunho_id):
        from nucleo import desistencia_oferta, oferta_detalhe
        cfg = app.config["CONFIG_PROJETO"]
        mercado = ClienteMarketplace.do_config(cfg)
        # Piloto: desiste tambem depois de a escolha chegar ao planejamento, ate iniciar a rota.
        feito = (desistencia_oferta.desistir(conn(), agent_id(), rascunho_id, mercado, cfg)
                 if oferta_detalhe.piloto(agent_id()) else None)
        if feito:
            threading.Thread(target=desistencia_oferta.avisar_equipe, args=(cfg, feito), daemon=True).start()
            return jsonify(_ofertas_do_piloto(operacao.listar_ofertas(conn(), agent_id())))
        return jsonify(_ofertas_do_piloto(operacao.cancelar_escolha_oferta(conn(), agent_id(), rascunho_id, marketplace=mercado)))

    def _alvo_disp(d, escrita: bool):
        bruto = d.get("agent_id")
        try:
            alvo = int(bruto) if bruto not in (None, "") else None
        except (TypeError, ValueError):
            raise OperacaoInvalida("agent_id inválido.")
        return operacao.alvo_disponibilidade(conn(), agent_id(), alvo, escrita)

    @app.get("/api/disponibilidade")
    @requer_motorista
    def disponibilidade():
        hoje = date.today()
        de = _data(request.args.get("de"), hoje)
        ate = _data(request.args.get("ate"), hoje + timedelta(days=30))
        alvo = _alvo_disp(request.args, False)
        return jsonify({"ajustes": operacao.listar_disponibilidade(conn(), alvo, de, ate),
                        "gerenciados": operacao.motoristas_gerenciados(conn(), agent_id())})

    @app.put("/api/disponibilidade")
    @requer_motorista
    def definir_disponibilidade():
        d = corpo()
        de = _data(d.get("de") or d.get("data"), date.today())
        ate = _data(d.get("ate"), de)
        alvo = _alvo_disp(d, True)
        n = operacao.definir_disponibilidade(conn(), alvo, de, ate, d.get("disponivel"), d.get("motivo"))
        return jsonify({"dias": n, "ajustes": operacao.listar_disponibilidade(conn(), alvo, de, ate)})

    @app.get("/api/financeiro")
    @requer_motorista
    def extrato():
        # Motorista que dirige carro de outro não vê o extrato (Hugo, 08/10);
        # pedágio e despesas continuam nas rotas de /pedagios.
        if not g.motorista.get("ve_financeiro", 1):
            raise OperacaoInvalida("O extrato desta rota vai pro dono do veículo.", 403)
        hoje = date.today()
        de = _data(request.args.get("de"), hoje.replace(day=1))
        ate = _data(request.args.get("ate"), hoje)
        tipo = g.motorista.get("tipo_veiculo")
        if agent_id() is None:
            return jsonify({"linhas": [], "por_dia": [], "total": 0.0, "aviso": "Motorista sem agent_id."})
        ex = financeiro.extrato_motorista(agent_id(), de, ate, tipo, conn=conn())
        ex["tarifa"] = (tarifa_motorista.calcular_valor_rota(tipo, 0, tarifa_motorista.carregar_tarifas(conn())) or None)
        if ex["tarifa"]:
            ex["tarifa"] = ex["tarifa"].como_dict()
        return jsonify(ex)

    # ── atendimento (aba Ajuda do app) ───────────────────────────────────────
    # Chat do motorista com o assistente e com a logística. Cai na mesma fila
    # da tela /atendimento do painel (aba "Motoristas"). Módulo separado:
    # nucleo/chamados_motorista.py. Best-effort no registro -- se o
    # atendimento não estiver disponível (dependência faltando), o resto da
    # API do motorista continua no ar.
    try:
        from nucleo import chamados_motorista
        chamados_motorista.registrar(app, requer_motorista=requer_motorista,
                                     carregar_config=lambda: app.config["CONFIG_PROJETO"])
    except Exception as e:
        logger.exception("atendimento do motorista não registrado: %s", e)

    return app


# `waitress-serve --call nucleo.api_motorista:criar_app` chama a factory;
# `app` abaixo serve pro modo desenvolvimento e pra quem preferir
# `waitress-serve nucleo.api_motorista:app`.
app = None
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--porta", type=int, default=8073)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    app = criar_app()
    app.run(host="127.0.0.1", port=args.porta, debug=False)
else:
    app = None

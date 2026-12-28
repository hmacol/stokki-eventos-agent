# -*- coding: utf-8 -*-
"""
portal_cliente/link_espera.py

Link publico (sem login) da espera do motorista no cliente: o embarcador recebe este link
no grupo de WhatsApp (ou por e-mail) e por ele diz o que o motorista deve fazer. Mesmo
padrao de link_liberacao.py: itsdangerous, segredo do portal com salt proprio. O token
carrega so o id da espera e vale 48 horas.
"""
from itsdangerous import BadData, URLSafeTimedSerializer

_SALT = "espera-cliente"
VALIDADE_HORAS = 48


def gerar(espera_id: int, segredo: str) -> str:
    return URLSafeTimedSerializer(segredo).dumps({"e": int(espera_id)}, salt=_SALT)


def ler(token: str, segredo: str, validade_horas: int = VALIDADE_HORAS) -> int | None:
    """Id da espera, ou None se adulterado, vencido ou de outra finalidade (outro salt)."""
    try:
        dados = URLSafeTimedSerializer(segredo).loads(token, salt=_SALT, max_age=validade_horas * 3600)
        return int(dados["e"])
    except (BadData, KeyError, TypeError, ValueError):
        return None


def url(espera_id: int, segredo: str, url_base: str) -> str:
    return f"{url_base.rstrip('/')}/espera/{gerar(espera_id, segredo)}"


_ERRO_NOME = "Informe o seu nome (de 3 a 80 letras)."
_ERRO_DECISAO = "Escolha o que o motorista deve fazer."
_ERRO_TEXTO = "Escreva a orientação para o motorista (de 3 a 500 letras)."
_DECISAO_FORM = {"resolvido": "RESOLVIDO", "aguardar_15": "AGUARDAR_15", "aguardar_30": "AGUARDAR_30",
                 "retornar": "RETORNAR", "outra": "OUTRA"}
_ROTULO_DECISAO = {"RESOLVIDO": "Já resolvi com o destinatário, vão receber agora",
                   "AGUARDAR_15": "Aguardar mais 15 min", "AGUARDAR_30": "Aguardar mais 30 min",
                   "RETORNAR": "Pode retornar com a mercadoria", "OUTRA": "Outra orientação",
                   "RESPOSTA": "Resposta do embarcador"}
_ENCERRADA = {"BAIXA": "Esta espera foi encerrada: a entrega já foi registrada.",
              "CANCELADA": "Esta espera foi encerrada: o pedido ou a rota foi cancelado.",
              "REAGENDADA": "Esta espera foi encerrada: a entrega foi reagendada.",
              "CHAMADO_RESOLVIDO": "Esta espera foi encerrada: a situação foi resolvida.",
              "EXPIRADA": "Esta espera foi encerrada sem decisão.",
              "RESPONDIDA": "A dúvida do motorista foi respondida.",
              "SEGUIU_SEM_RESPOSTA": "O motorista seguiu a rota. A logística combina a nova entrega."}
_ERRO_TEXTO_OUTRO_BOTAO = ("Você escreveu uma orientação e tocou em outro botão. Para enviar o texto, toque em "
                           "“Enviar outra orientação”. Para usar o outro botão, apague o texto.")
_EXT_IMAGEM = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


def registrar(app, *, config: dict, secret: str, db_path=None, comunicar=None) -> None:
    """Rotas /espera/<token>. `comunicar(espera, config)` roda depois de gravar a decisao; o
    padrao avisa motorista e logistica em segundo plano (o WhatsApp pode esperar ate 20 s e a
    pagina nao fica presa nisso). Sem sessao: o token da URL e a credencial."""
    import logging
    import sqlite3
    from contextlib import closing
    from datetime import datetime
    from pathlib import Path

    from flask import abort, redirect, render_template, request, send_file, url_for

    import chamados as ch
    from nucleo import espera_cliente as ec, nf_pedido

    logger = logging.getLogger("portal_cliente.link_espera")

    if comunicar is None:
        def comunicar(espera, cfg):
            from nucleo import espera_cliente_avisos   # import tardio: o modulo importa este
            ch.em_segundo_plano(espera_cliente_avisos.comunicar_decisao, espera, cfg)

    def _conectar():
        conn = sqlite3.connect(Path(db_path or ch.DB_PATH), timeout=30)   # lido a cada uso: o app real registra no import
        conn.row_factory = sqlite3.Row
        return conn

    def _erro():
        return render_template("espera_erro.html"), 404

    def _quando(texto) -> str:
        d = ec._ler(texto)
        return d.strftime("%d/%m/%Y %H:%M") if d else ""

    def _hora(texto) -> str:
        d = ec._ler(texto)
        return d.strftime("%H:%M") if d else ""

    def _nomes_fotos(conn, e: dict) -> list:
        """Fotos que esta espera pode mostrar (pagina e rota usam so esta funcao): imagem que existe
        em disco, anexada pelo motorista (origem cliente) depois de aberta a espera, e so se todas as
        esperas do chamado (se houver mais de uma) forem do mesmo embarcador conhecido (senao a foto de um vazaria no link do outro)."""
        chamado_id = e["chamado_id"]
        if not chamado_id:
            return []
        todas = ec.do_chamado(conn, chamado_id)
        if len(todas) > 1 and (e["sender_id"] is None or any(o["sender_id"] != e["sender_id"] for o in todas)):
            return []   # varios embarcadores (ou sem como saber): a foto de um nao pode vazar no link do outro
        aberta_em = ec._ler(e["criado_em"])
        vistos = []
        for m in ch.mensagens(conn, chamado_id):
            if m["origem"] != ch.ORIGEM_CLIENTE:
                continue
            enviada = ec._ler(m["criado_em"])
            if not aberta_em or not enviada or enviada < aberta_em:
                continue
            for a in m["anexos"]:
                arquivo = str(a.get("arquivo") or "")
                if (Path(arquivo).suffix.lower() in _EXT_IMAGEM and arquivo not in vistos
                        and ch.caminho_anexo(chamado_id, arquivo)):
                    vistos.append(arquivo)
        return vistos

    def _registro(e: dict) -> list:
        """O que ficou registrado na espera (modo leitura), em frases."""
        frases = []
        if e["decisao"]:
            rotulo = _ROTULO_DECISAO.get(e["decisao"], e["decisao"])
            if e["decisao"] in ("OUTRA", "RESPOSTA") and e["decisao_texto"]:
                rotulo = f"{rotulo} ({e['decisao_texto']})"
            frases.append(f"Decisão de {e['decisao_por']} em {_quando(e['decisao_em'])}: {rotulo}.")
        if e["estado"] == "AGUARDANDO_PRAZO" and e["prazo_ate"]:
            frases.append(f"Aguardando até {_hora(e['prazo_ate'])}.")
        if e["estado"] == "ENCERRADA":
            # EXPIRADA tambem fecha espera ja decidida (12 h): ai "sem decisao" contradiria a linha de cima
            motivo = None if e["decisao"] and e["encerrada_motivo"] == "EXPIRADA" else e["encerrada_motivo"]
            frases.append(_ENCERRADA.get(motivo, "Esta espera foi encerrada."))
        return frases or ["Esta espera não está mais aguardando decisão."]

    def _pagina(conn, token, e, *, erro=None, nome="", texto="", confirmar=False, nao_registrada=False, status=200):
        abertas = e["estado"] == "ABERTA"
        codigos = [c.strip() for c in str(e["codigos"] or "").split(",") if c.strip()]
        nfs = nf_pedido.nf_por_codigo(codigos, conn)
        itens = [f"{c} · NF {nfs[c]}" if nfs.get(c) else c for c in codigos]
        inicio = ec._ler(e["inicio_em"])
        em_andamento = e["estado"] in ("ABERTA", "AGUARDANDO_PRAZO") and e["tem_chegada"] and inicio
        # contador ao vivo so com a espera em andamento e chegada registrada (senao some a linha)
        minutos = max(0, int((datetime.now() - inicio).total_seconds() // 60)) if em_andamento else None
        fotos = [{"url": url_for("espera_foto", token=token, arquivo=a)}
                 for a in _nomes_fotos(conn, e)]
        return render_template(
            "espera.html", token=token, pedidos=", ".join(itens) or f"espera {e['id']}",
            rotulo_pedidos="Pedidos" if len(codigos) > 1 else "Pedido",
            destinatario=e["destinatario_nome"] or "", motivo=ec.MOTIVOS.get(e["motivo"], {}).get("rotulo", e["motivo"]),
            minutos=minutos, fotos=fotos, aberta=abertas, registro=[] if abertas else _registro(e),
            erro=erro, nome=nome, texto=texto, confirmar=confirmar, nao_registrada=nao_registrada), status

    def _nao_registrada(token):
        """Resposta que chegou tarde (a espera ja nao aguardava decisao): o modo leitura diz que nao valeu."""
        return redirect(url_for("espera_pagina", token=token, nao_registrada=1), code=303)

    @app.route("/espera/<token>")
    def espera_pagina(token):
        espera_id = ler(token, secret)
        if espera_id is None:
            return _erro()
        with closing(_conectar()) as conn:
            e = ec.detalhe(conn, espera_id)
            return _erro() if e is None else _pagina(conn, token, e,
                                                     nao_registrada=request.args.get("nao_registrada") == "1")

    @app.route("/espera/<token>/decidir", methods=["POST"])
    def espera_decidir(token):
        espera_id = ler(token, secret)
        if espera_id is None:
            return _erro()
        decisao = _DECISAO_FORM.get(request.form.get("decisao") or "")
        nome = " ".join((request.form.get("nome") or "").split())
        texto = (request.form.get("texto") or "").strip()
        with closing(_conectar()) as conn:
            e = ec.detalhe(conn, espera_id)
            if e is None:
                return _erro()
            # primeiro o estado: espera que ja nao esta aberta mostra o modo leitura, seja qual for o form
            if e["estado"] != "ABERTA":
                logger.info(f"espera {espera_id}: resposta recusada (espera ja {e['estado']})")
                return _nao_registrada(token)
            fim = ec.motivo_encerramento(conn, e)
            if fim:   # a parada ja foi baixada (ou cancelada...) e a rotina ainda nao encerrou: nada ao motorista
                fresca = ec.encerrar(conn, espera_id, fim)
                if fresca and fresca.get("encerrou"):   # a rotina pode ter encerrado no meio: uma linha so
                    from nucleo import espera_cliente_avisos   # import tardio: o modulo importa este
                    ch.em_segundo_plano(espera_cliente_avisos.comunicar_encerramento, fresca, config)
                logger.info(f"espera {espera_id}: resposta recusada, chegou depois do fim ({fim}): encerrada sem decisao")
                return _nao_registrada(token)
            erro = None
            if decisao is None:
                erro = _ERRO_DECISAO
            elif not 3 <= len(nome) <= 80:
                erro = _ERRO_NOME
            elif decisao == "OUTRA" and not 3 <= len(texto) <= 500:
                erro = _ERRO_TEXTO
            elif texto and decisao != "OUTRA":   # antes da confirmacao do retorno: o texto nao some calado
                erro = _ERRO_TEXTO_OUTRO_BOTAO
            if erro:
                logger.info(f"espera {espera_id}: resposta recusada ({erro})")
                return _pagina(conn, token, e, erro=erro, nome=nome[:80], texto=texto[:500], status=400)
            if decisao == "RETORNAR" and request.form.get("confirmo_retorno") != "1":
                return _pagina(conn, token, e, nome=nome, confirmar=True)
            try:
                e = ec.decidir(conn, espera_id, decisao, nome, "LINK", texto if decisao == "OUTRA" else "")
            except ec.ErroEspera as exc:   # outra resposta ou a logistica decidiu no meio
                logger.info(f"espera {espera_id}: resposta recusada ({exc})")
                return _nao_registrada(token)
            logger.info(f"espera {espera_id}: {decisao} por {nome}")
        try:   # a decisao ja esta gravada: falha ao avisar nunca a desfaz nem a esconde
            comunicar(e, config)
        except Exception:  # noqa: BLE001
            logger.exception(f"espera {espera_id}: decisao gravada, mas o aviso falhou")
        return redirect(url_for("espera_pagina", token=token), code=303)

    @app.route("/espera/<token>/foto/<path:arquivo>")
    def espera_foto(token, arquivo):
        espera_id = ler(token, secret)
        if espera_id is None:
            abort(404)
        with closing(_conectar()) as conn:
            e = ec.detalhe(conn, espera_id)
            permitidas = _nomes_fotos(conn, e) if e else []
        if arquivo not in permitidas:   # tambem barra ../ e arquivo de outro chamado
            abort(404)
        caminho = ch.caminho_anexo(e["chamado_id"], arquivo)
        if caminho is None or not caminho.resolve().is_relative_to(ch.PASTA_ANEXOS.resolve()):
            abort(404)
        try:
            resposta = send_file(caminho, max_age=0)
        except OSError:
            abort(404)
        resposta.headers["Cache-Control"] = "private, no-store"
        return resposta

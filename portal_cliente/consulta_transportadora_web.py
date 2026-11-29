# -*- coding: utf-8 -*-
"""
portal_cliente/consulta_transportadora_web.py

Pagina publica do link que o embarcador recebe por e-mail/WhatsApp quando um
pedido dele sai com transportadora desconhecida (consulta_transportadora.py).
Sem login: o token assinado e a prova. O embarcador diz se a transportadora
vem retirar no galpao (RETIRADA), se levamos ate ela (TERCEIROS, com o
endereco) ou se o pedido segue pro endereco dele mesmo (ENTREGA).

    GET|POST /transportadora/<token>           formulario / confirmacao (PUBLICO)
    GET      /transportadora/<token>/cep/<cep> preenche o endereco pelo CEP (PUBLICO)

Registrado em app.py por `registrar(app, ...)`, mesmo padrao de cotacao_web.py.
"""
import logging
import unicodedata

from flask import jsonify, render_template, request

import consulta_transportadora as ctr
import cotacao as ct
import transportadoras_cadastro as tc
from nucleo.nf_pedido import anotar_nf

logger = logging.getLogger("portal_cliente.consulta_transportadora_web")

_OPCOES = {"retirada": "RETIRADA", "redespacho": "TERCEIROS", "entrega": "ENTREGA"}
_ROTULOS = {"RETIRADA": "Retirada no galpão", "TERCEIROS": "Redespacho (levamos até a transportadora)",
            "ENTREGA": "Entrega no endereço do pedido"}
_OBRIGATORIOS = (("cep", "CEP"), ("logradouro", "rua"), ("numero", "número"), ("municipio", "cidade"), ("uf", "UF"))
_MAX_CAMPO = 200
_MAX_NOME = 120
_CAMPOS_ENDERECO = ("cep", "logradouro", "numero", "complemento", "bairro", "municipio", "uf")


def _endereco_texto(t: dict) -> str:
    rua = " ".join(x for x in (t.get("logradouro"), t.get("numero")) if x)
    if t.get("complemento"):
        rua += f" ({t['complemento']})"
    cidade = "/".join(x for x in (t.get("municipio"), t.get("uf")) if x)
    return " - ".join(x for x in (rua, t.get("bairro"), cidade, t.get("cep")) if x)


def _sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s or "") if unicodedata.category(c) != "Mn").upper().strip()


def _cep_diverge(endereco: dict) -> bool:
    """CEP aponta pra outra cidade/UF que a digitada (a regra de area confia na cidade
    declarada; cidade de dia fixo passa sem geocodificar). CEP que nao resolve: nao segura."""
    try:
        achado = ct.consultar_cep(endereco["cep"])
    except Exception:
        return False
    if not achado:
        return False
    return (_sem_acento(achado.get("uf")) != _sem_acento(endereco["uf"])
            or _sem_acento(achado.get("cidade")) != _sem_acento(endereco["municipio"]))


def _fora_da_area(endereco: dict, config: dict) -> bool:
    """Mesma regra de area da roteirizacao/portal (classificar_area_envio). Qualquer
    falha deixa passar, como no resto do sistema: nunca segura por falta de dado."""
    texto = ", ".join(p for p in (" ".join(x for x in (endereco["logradouro"], endereco["numero"]) if x),
                                  f"{endereco['municipio']} - {endereco['uf']}", endereco["cep"]) if p)
    api_key = ((config or {}).get("google_maps", {}) or {}).get("api_key") or ""
    try:
        import envio_pedidos as ep
        return bool(ep._identificar_area([{"id": 0, "address": texto}], api_key))
    except Exception as e:
        logger.warning("checagem de area do redespacho falhou (%s); deixando passar", e)
        return False


def registrar(app, *, config: dict, secret: str, db_path=None):
    validade = ctr.config_consulta(config)["validade_dias"]

    def _conectar():
        return ctr.conectar_consultas(db_path) if db_path else ctr.conectar_consultas()

    def _pagina(estado, **ctx):
        return render_template("consulta_transportadora.html", estado=estado, **ctx)

    def _definida(transp):
        return _pagina("ja_respondida", transp=transp, tipo_rotulo=_ROTULOS.get(transp["tipo"], transp["tipo"]),
                       endereco=_endereco_texto(transp) if transp["tipo"] == "TERCEIROS" else "")

    @app.route("/transportadora/<token>/cep/<cep>")
    def consulta_transportadora_cep(token, cep):
        cid = ctr.ler_token(secret, token, validade)
        if cid is None or cid < 0:
            return jsonify({"erro": "Link inválido."}), 404
        d = ct.normalizar_cep(cep)
        if not d:
            return jsonify({"erro": "CEP inválido: use 8 dígitos."}), 400
        achado = ct.consultar_cep(d)
        if not achado:
            return jsonify({"erro": "CEP não encontrado. Preencha o endereço manualmente."}), 404
        return jsonify(achado)

    @app.route("/transportadora/<token>", methods=["GET", "POST"])
    def consulta_transportadora_token(token):
        cid = ctr.ler_token(secret, token, validade)
        if cid == -1:
            return _pagina("expirado")
        if cid is None:
            return _pagina("invalido")
        conn = _conectar()
        try:
            consulta = conn.execute("SELECT * FROM transportadora_consultas WHERE id=?", (cid,)).fetchone()
            transp = tc.buscar(conn, consulta["transportadora_id"]) if consulta else None
            if not transp:
                return _pagina("invalido")
            if transp["situacao"] == "ATIVA":
                return _definida(transp)
            if transp["situacao"] != "PENDENTE" or consulta["respondido_em"]:
                return _pagina("indisponivel")
            emb = consulta["embarcador_cnpj"]
            ctx = dict(transp=transp, pedidos=anotar_nf(ctr.pedidos_parados(conn, transp["id"], emb), "pedido", conn=conn), form={})
            if request.method != "POST":
                return _pagina("ok", erro=None, **ctx)

            f = {k: (request.form.get(k) or "").strip()[:_MAX_CAMPO]
                 for k in ("opcao", "nome") + _CAMPOS_ENDERECO}
            f["nome"] = f["nome"][:_MAX_NOME]
            ctx["form"] = f
            if f["opcao"] not in _OPCOES:
                return _pagina("ok", erro="Escolha uma das opções.", **ctx)
            if not f["nome"]:
                return _pagina("ok", erro="Informe seu nome pra registrar a resposta.", **ctx)
            tipo = _OPCOES[f["opcao"]]
            endereco = None
            if tipo == "TERCEIROS":
                faltam = [rot for k, rot in _OBRIGATORIOS if not f[k]]
                if faltam:
                    return _pagina("ok", erro="Preencha o endereço da transportadora: falta " + ", ".join(faltam) + ".", **ctx)
                endereco = {k: f[k] for k in _CAMPOS_ENDERECO}
                endereco["uf"] = endereco["uf"].upper()
                endereco["cep"] = ct.formatar_cep(endereco["cep"])
            por = f"{f['nome']} ({ctr.nome_embarcador(conn, emb)}) pelo link"
            if tipo == "TERCEIROS" and (_cep_diverge(endereco) or _fora_da_area(endereco, config)):
                # revisao 24/10 (M2): endereco livre nao fura o bloqueio de area; a equipe decide na ficha
                tc.registrar_sugestao(conn, transp["id"], _endereco_texto(endereco), por)
                # a equipe e alertada na proxima rodada do job 08h, mesmo que o alerta antigo ja tenha saido
                conn.execute("UPDATE transportadora_consultas SET alerta_equipe_em=NULL WHERE id=?", (cid,))
                conn.commit()
                logger.warning("consulta %s: redespacho fora da area (%s) segurado pra equipe", cid, _endereco_texto(endereco))
                return _pagina("ok", erro="Esse endereço fica fora da nossa área de atendimento. Anotamos sua resposta e a "
                                          "equipe Fresh Log vai analisar e falar com você.", **ctx)
            try:
                # revisao 24/10 (M1): e-mail da transportadora nunca vem do link publico (so a equipe preenche na ficha)
                novo = ctr.responder(conn, transp["id"], tipo, endereco, "", por, "link")
            except tc.ErroCadastro as e:
                if "ja respondida" in str(e):  # outra pessoa respondeu entre o GET e o POST
                    return _definida(tc.buscar(conn, transp["id"]))
                # o texto pode citar outra transportadora (conflito): so vai pro log
                logger.warning("consulta %s: resposta recusada: %s", cid, e)
                return _pagina("ok", erro="Não foi possível registrar agora. Fale com a equipe Fresh Log.", **ctx)
            import bloqueio_area  # Hugo 29/10: solta as NFs do portal presas no bloqueio de area por ela
            bloqueio_area.liberar_por_transportadora(novo, por, emb)  # revisao 29/10: so as NFs deste embarcador
            return _pagina("respondida_agora", transp=novo, tipo_rotulo=_ROTULOS[tipo], nome=f["nome"],
                           endereco=_endereco_texto(novo) if tipo == "TERCEIROS" else "")
        finally:
            conn.close()

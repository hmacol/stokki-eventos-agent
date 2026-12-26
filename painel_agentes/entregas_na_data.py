# -*- coding: utf-8 -*-
"""Tela "Entregas na data": pedidos em risco de perder a data devida (agente de logistica, etapa 1).

Camada fina sobre agente_logistica (consulta, datas, sensiveis); quem calcula e a apuracao de 15 min.
Rotas por `registrar(app, ...)`, chamado no fim de painel_agentes.py:
  GET  /entregas-na-data                                 (aba, situacao, embarcador, regiao, data, so_sensiveis, q)
  POST /api/entregas-na-data/data-devida/<codigo_base>   ({"data": "AAAA-MM-DD", "motivo": "..."})
  POST /api/entregas-na-data/sensiveis                   ({"tipo", "documento", "nome", "motivo"})
  POST /api/entregas-na-data/sensiveis/<id>/desmarcar
  POST /api/entregas-na-data/sugestoes/<id>              ({"aceitar": true|false, "motivo": ""})
"""
import logging
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

from flask import g, jsonify, render_template, request, session

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from agente_logistica import banco, consulta, datas, sensiveis  # noqa: E402
from nucleo.banco import abrir  # noqa: E402
from nucleo.prontidao_stokki import SITUACAO_STOKKI_NAO_PRONTA, carregar_retrato_stokki  # noqa: E402

logger = logging.getLogger("painel.entregas_na_data")

NIVEIS_VER = ("total", "operador", "logistica", "atendimento", "leitura")
NIVEIS_SENSIVEL = ("total", "operador", "logistica", "atendimento")
NIVEIS_DATA = ("total", "operador", "logistica")

# (situacao, rotulo na linha, rotulo no contador)
SITUACOES = (("ATRASADO", "Atrasado", "Atrasados"), ("EM_RISCO", "Em risco", "Em risco"),
             ("NO_PRAZO", "No prazo", "No prazo"), ("SEM_DATA", "Sem data", "Sem data"))
_ROTULO = {s: rotulo for s, rotulo, _ in SITUACOES}
TIPOS = ((sensiveis.DESTINATARIO, "Destinatário"), (sensiveis.EMBARCADOR, "Embarcador"))


class _Recusa(ValueError):
    """Corpo do pedido invalido: vira 400 com a mensagem."""


def caminho_banco() -> Path:
    """Unico lugar que diz qual banco a tela usa (o teste troca aqui)."""
    return banco.DB_PATH


def conectar() -> sqlite3.Connection:
    return banco.conectar(caminho_banco())


def contar_menu() -> dict:
    """Numero do menu, que esta em toda pagina: so le, e sem tabela ou com o banco travado conta zero."""
    try:
        conn = abrir(caminho_banco())
        try:
            c = consulta.contar(conn)
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"Contador do menu sem leitura, segue em zero: {e}")
        return {"qtd": 0, "criticas": 0}
    return {"qtd": c["ATRASADO"] + c["EM_RISCO"], "criticas": c["ATRASADO"] + c["sensiveis_em_risco"]}


# ── texto da tela ─────────────────────────────────────────────────────────────

def _momento(texto: str | None) -> datetime | None:
    return datetime.strptime(texto, banco.FMT) if texto else None


def _ddmm(iso: str | None) -> str:
    return f"{iso[8:10]}/{iso[5:7]}" if iso else ""


def _idade(desde: datetime, agora: datetime) -> str:
    minutos = max(0, int((agora - desde).total_seconds() // 60))
    if minutos < 60:
        return f"há {minutos} min"
    return f"há {minutos // 60} h" if minutos < 48 * 60 else f"há {minutos // (24 * 60)} dias"


def _momento_do_retrato(quando: str | None, agora: datetime) -> datetime | None:
    """carregar_retrato_stokki devolve "dd/mm HH:MM", sem ano: vale o ultimo que ja passou."""
    if not quando:
        return None
    momento = datetime.strptime(f"{agora.year}/{quando}", "%Y/%d/%m %H:%M")
    return momento if momento <= agora else datetime.strptime(f"{agora.year - 1}/{quando}", "%Y/%d/%m %H:%M")


def _frase(texto: str | None) -> str:
    return texto[:1].upper() + texto[1:] if texto else ""


def _prazo(falta_ate: str | None) -> str:
    momento = _momento(falta_ate)
    if not momento:
        return ""
    if (momento.hour, momento.minute) == (23, 59):
        return f"até o fim do dia {momento:%d/%m}"
    return f"até {momento:%H:%M} de {momento:%d/%m}"


def _documento(doc: str) -> str:
    """O banco guarda sem zeros a esquerda; 12 a 14 digitos so pode ser CNPJ."""
    if not 12 <= len(doc) <= 14:
        return doc
    d = doc.zfill(14)
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"


def _linha(item: dict, vigente: str | None) -> dict:
    """Um pedido pronto pra tela. `vigente` = data que vale agora; a do item e a da ultima apuracao."""
    corrigida = vigente != item["data_vigente"]
    return {
        "codigo_base": item["codigo_base"], "codigo": item["codigo_ativo"] or item["codigo_base"],
        "situacao": item["situacao"], "rotulo": _ROTULO[item["situacao"]], "sensivel": item["sensivel"],
        "destinatario": item["destinatario_nome"], "embarcador": item["embarcador_nome"],
        "sem_data": item["situacao"] == "SEM_DATA" and not corrigida, "corrigida": corrigida,
        "vigente": vigente, "devida": _ddmm(vigente),
        "planejado": _ddmm(item["planejado_para"]) if item["planejado_para"] != vigente else "",
        "motivo": _frase(item["motivo"]), "falta": _frase(item["falta"]), "prazo": _prazo(item["falta_ate"]),
        "stokki": SITUACAO_STOKKI_NAO_PRONTA.get(item["status_stokki"], "").lower(),
        "stokki_desconhecida": item["status_stokki"] is None,
    }


# ── leitura da pagina ─────────────────────────────────────────────────────────

def _filtros(args) -> dict:
    f = {c: (args.get(c) or "").strip() for c in ("situacao", "embarcador", "regiao", "data", "q")}
    if f["situacao"] not in _ROTULO:
        f["situacao"] = ""
    f["so_sensiveis"] = (args.get("so_sensiveis") or "").lower() in ("1", "true", "on")
    return f


def _dados_pedidos(conn: sqlite3.Connection, filtros: dict) -> dict:
    vigentes = {r[0]: r[1] for r in conn.execute(
        "SELECT s.codigo_base, d.data_vigente FROM agente_situacoes s "
        "JOIN agente_datas_devidas d ON d.codigo_base = s.codigo_base")}

    def distintos(coluna: str) -> list[str]:
        return [r[0] for r in conn.execute(
            f"SELECT DISTINCT {coluna} FROM agente_situacoes WHERE {coluna} != '' ORDER BY {coluna}")]

    return {"itens": [_linha(i, vigentes.get(i["codigo_base"], i["data_vigente"]))
                      for i in consulta.listar(conn, filtros)],
            "regioes": distintos("regiao"), "embarcadores": distintos("embarcador_nome")}


def _dados_sensiveis(conn: sqlite3.Connection) -> dict:
    tipos = dict(TIPOS)

    def cliente(r: dict, quando: str) -> dict:
        return {**r, "tipo": tipos.get(r["tipo"], r["tipo"]), "documento": _documento(r["documento"]),
                "quando": _ddmm(r[quando])}

    return {"marcados": [cliente(r, "marcado_em") for r in sensiveis.listar(conn)],
            "sugestoes": [{**cliente(r, "criado_em"), "sinal": _frase(sensiveis.ROTULOS.get(r["sinal"], r["sinal"]))}
                          for r in sensiveis.listar_sugestoes(conn)]}


# ── corpo dos POSTs ───────────────────────────────────────────────────────────

def _corpo() -> dict:
    corpo = request.get_json(force=True, silent=True)
    if not isinstance(corpo, dict):
        raise _Recusa("Não entendi o pedido enviado. Recarregue a página e tente de novo.")
    return corpo


def _texto(corpo: dict, campo: str, rotulo: str) -> str:
    valor = corpo.get(campo)
    if valor is None:
        return ""
    if not isinstance(valor, str):
        raise _Recusa(f"O campo {rotulo} precisa ser um texto.")
    return valor.strip()


def _data(corpo: dict) -> date:
    texto = _texto(corpo, "data", "data")
    if not texto:
        raise _Recusa("Informe a nova data devida.")
    try:
        return datetime.strptime(texto, "%Y-%m-%d").date()
    except ValueError:
        raise _Recusa("Essa data não existe ou está em formato errado. Escolha a data no calendário.") from None


def registrar(app, *, requer_auth, exige_mesma_origem):

    def _por() -> str:
        return getattr(g, "nome_usuario", "") or session.get("usuario") or g.nivel_acesso

    def _gravar(acao):
        """Roda `acao(conn, corpo)`; recusa com motivo vira 400."""
        conn = None
        try:
            corpo = _corpo()
            conn = conectar()
            return jsonify({"ok": True, **(acao(conn, corpo) or {})})
        except (_Recusa, datas.ErroData, sensiveis.ErroSensivel) as e:
            return jsonify({"erro": str(e)}), 400
        finally:
            if conn:
                conn.close()

    @app.route("/entregas-na-data")
    @requer_auth(niveis=NIVEIS_VER)
    def entregas_na_data():
        aba = "sensiveis" if request.args.get("aba") == "sensiveis" else "pedidos"
        filtros = _filtros(request.args)
        agora = datetime.now()
        conn = conectar()
        try:
            dados = _dados_sensiveis(conn) if aba == "sensiveis" else _dados_pedidos(conn, filtros)
            contagem = consulta.contar(conn)
            indicador = consulta.indicador(conn, agora.date())
            apurado = _momento(consulta.ultima_apuracao(conn))
        finally:
            conn.close()
        retrato = _momento_do_retrato(carregar_retrato_stokki(caminho_banco())[1], agora)
        return render_template(
            "entregas_na_data.html", aba=aba, filtros=filtros, contagem=contagem, indicador=indicador,
            situacoes=SITUACOES, tipos=TIPOS,
            apurado=apurado, apurado_idade=_idade(apurado, agora) if apurado else "",
            retrato=retrato, retrato_idade=_idade(retrato, agora) if retrato else "",
            pode_data=g.nivel_acesso in NIVEIS_DATA, pode_sensivel=g.nivel_acesso in NIVEIS_SENSIVEL, **dados)

    @app.route("/api/entregas-na-data/data-devida/<codigo_base>", methods=["POST"])
    @requer_auth(niveis=NIVEIS_DATA)
    @exige_mesma_origem
    def api_entregas_na_data_corrigir(codigo_base):
        def acao(conn, corpo):
            nova, motivo = _data(corpo), _texto(corpo, "motivo", "motivo")
            atual = conn.execute("SELECT data_vigente FROM agente_datas_devidas WHERE codigo_base = ?",
                                 (codigo_base,)).fetchone()
            if atual and atual["data_vigente"] == nova.isoformat():   # datas.corrigir nao gravaria nem avisaria
                return {"mudou": False, "mensagem": "A data devida ja era essa; nada mudou."}
            datas.corrigir(conn, codigo_base, nova, motivo, _por())
            return {"mudou": True}
        return _gravar(acao)

    @app.route("/api/entregas-na-data/sensiveis", methods=["POST"])
    @requer_auth(niveis=NIVEIS_SENSIVEL)
    @exige_mesma_origem
    def api_entregas_na_data_marcar():
        def acao(conn, corpo):
            return {"id": sensiveis.marcar(
                conn, _texto(corpo, "tipo", "tipo"), _texto(corpo, "documento", "documento"),
                _texto(corpo, "nome", "nome"), _texto(corpo, "motivo", "motivo"), _por())}
        return _gravar(acao)

    @app.route("/api/entregas-na-data/sensiveis/<int:id>/desmarcar", methods=["POST"])
    @requer_auth(niveis=NIVEIS_SENSIVEL)
    @exige_mesma_origem
    def api_entregas_na_data_desmarcar(id):
        conn = conectar()
        try:
            if not any(m["id"] == id for m in sensiveis.listar(conn)):
                return jsonify({"erro": "Esse cliente já não está marcado como sensível."}), 404
            sensiveis.desmarcar(conn, id, _por())
        finally:
            conn.close()
        return jsonify({"ok": True})

    @app.route("/api/entregas-na-data/sugestoes/<int:id>", methods=["POST"])
    @requer_auth(niveis=NIVEIS_SENSIVEL)
    @exige_mesma_origem
    def api_entregas_na_data_sugestao(id):
        def acao(conn, corpo):
            if not isinstance(corpo.get("aceitar"), bool):
                raise _Recusa("Diga se a sugestão é para aceitar ou dispensar.")
            sensiveis.decidir_sugestao(conn, id, corpo["aceitar"], _por(), _texto(corpo, "motivo", "motivo"))
        return _gravar(acao)

# -*- coding: utf-8 -*-
"""Tela "Entregas na data": pedidos em risco de perder a data devida (agente de logistica, etapa 1).

Camada fina sobre agente_logistica (consulta, datas, sensiveis, ficha); quem calcula e a apuracao de 15 min.
A ficha do topo de /consulta/pedido/<codigo> tambem sai daqui (ficha_da_tela, templates/_ficha_agente.html).
Rotas por `registrar(app, ...)`, chamado no fim de painel_agentes.py:
  GET  /entregas-na-data                                 (aba, situacao, embarcador, regiao, data, so_sensiveis, q)
       aba = pedidos (padrao) | antigos (atrasados ha mais de 30 dias) | sensiveis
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

import acesso_telas  # noqa: E402
from agente_logistica import banco, consulta, datas, ficha, sensiveis  # noqa: E402
from atendimento_chamados import NIVEIS as NIVEIS_ATENDIMENTO  # noqa: E402
from atendimento_chamados import ch as chamados  # noqa: E402  (portal_cliente/chamados.py)
from nucleo import tabela_pedidos  # noqa: E402
from nucleo.banco import abrir  # noqa: E402
from nucleo.prontidao_stokki import SITUACAO_STOKKI_NAO_PRONTA, carregar_retrato_stokki, codigos_base  # noqa: E402
from vigia import banco as vigia_banco  # noqa: E402
from vigia import regras as vigia_regras  # noqa: E402
from vigia.vigiar import _d, _dt  # noqa: E402

logger = logging.getLogger("painel.entregas_na_data")

NIVEIS_VER = ("total", "operador", "logistica", "atendimento", "leitura")
NIVEIS_SENSIVEL = ("total", "operador", "logistica", "atendimento")
NIVEIS_DATA = ("total", "operador", "logistica")

# (situacao, rotulo na linha, rotulo no contador)
SITUACOES = (("ATRASADO", "Atrasado", "Atrasados"), ("EM_RISCO", "Em risco", "Em risco"),
             ("NO_PRAZO", "No prazo", "No prazo"), ("SEM_DATA", "Sem data", "Sem data"))
_ROTULO = {s: rotulo for s, rotulo, _ in SITUACOES}
TIPOS = ((sensiveis.DESTINATARIO, "Destinatário"), (sensiveis.EMBARCADOR, "Embarcador"))

# De que tela e cada bloco da ficha em /consulta/pedido: so ve quem abre a tela de origem.
# (tela em acesso_telas.TELAS, caminho, niveis da rota, blocos de agente_logistica.ficha.BLOCOS); os niveis sao
# os do requer_auth da tela, e o teste confere que continuam iguais.
_NIVEIS_CONSULTA = ("total", "operador", "logistica", "leitura", "atendimento")
BLOCOS_POR_TELA = (
    ("consulta", "/consulta", _NIVEIS_CONSULTA,
     ("stokki", "agendamento", "tentativas", "canhoto_manual", "marcas", "transportadora")),
    ("entregas_na_data", "/entregas-na-data", NIVEIS_VER, ("data_devida", "situacao", "desfecho", "sensivel")),
    ("vigia_pedidos", "/vigia", _NIVEIS_CONSULTA, ("vigia",)),
    ("planejamento", "/planejamento", _NIVEIS_CONSULTA, ("rascunho",)),
    ("historico_tratativas", "/historico-tratativas", _NIVEIS_CONSULTA, ("tratativas",)),
    ("atendimento", "/atendimento", NIVEIS_ATENDIMENTO, ("chamados",)),
)

# ── frases da ficha do pedido ─────────────────────────────────────────────────
ATENDIMENTOS = {"GRANDE_SP": "Grande SP", "DIA_FIXO": "região com dia fixo", "REDESPACHO": "redespacho em região com dia fixo",
                "RETIRADA": "retirada no galpão", "SEM_ENDERECO": "sem endereço cadastrado"}
MUDANCAS = {"CLIENTE_INFORMOU": "Cliente informou a data", "CORRECAO_MANUAL": "Corrigida pela equipe",
            "REENTREGA": "Nova tentativa depois de insucesso", "LIBERADO_ESPERA": "Liberado da espera",
            "RETOMADA_PAUSA": "Retomado depois da pausa do cliente", "ENDERECO_ALTERADO": "Endereço alterado"}
CAUSAS = {"CLIENTE": "por causa do cliente", "OPERACAO": "por causa da operação", "DESTINATARIO": "por causa do destinatário"}
DESFECHOS = {"ENTREGUE": "Entregue", "CANCELADO": "Cancelado", "RETIRADO": "Retirado no galpão",
             "SEM_REGISTRO": "Saiu da Stokki sem registro de entrega"}
STOKKI = {**SITUACAO_STOKKI_NAO_PRONTA, "Waiting for Carrier": "Aguardando transportadora"}
RASCUNHOS = {"RASCUNHO": "em rascunho", "OFERTADA": "oferecida aos motoristas", "ERRO_ENVIO": "com erro no envio"}
ORIGENS = {"AUTOMATICO": "pelo sistema", "DIA_FIXO": "pelo dia fixo da região", "EQUIPE": "pela equipe"}
MARCAS = {"dedicado": "Dedicado: transporte à parte", "segurado": "Segurado para juntar com o volume do dia seguinte",
          "area_nao_atendida": "Área não atendida", "pausado": "Pausado a pedido do cliente"}
TRATATIVAS = {
    "INSUCESSO_DETECTADO": "Insucesso na entrega", "REENVIO_AUTOMATICO": "Reenvio automático",
    "REENVIO_AGENDADO": "Reenvio agendado", "REENVIO_MANUAL": "Reenvio manual", "REENVIO_NA_FILA": "Reenvio na fila",
    "AVISO_ENVIADO": "Aviso enviado ao embarcador", "RESPOSTA_RECEBIDA": "Resposta recebida",
    "EXCECAO_TRATADA": "Marcado como tratado na Torre", "EXCECAO_DESTRATADA": "Tratativa desfeita na Torre",
    "PEDIDO_PARADO_ENCAMINHADO_OPERACAO": "Pedido parado encaminhado à operação",
    "DEVOLVIDO_AO_POOL": "Devolvido para nova roteirização", "ENTREGUE_MANUAL": "Entregue (marcado à mão)",
    "INSUCESSO_MANUAL": "Insucesso (marcado à mão)", "VIGIA_DECISAO": "Decisão no Vigia",
    "VIGIA_DECISAO_DESFEITA": "Decisão no Vigia desfeita"}


class _Recusa(ValueError):
    """Corpo do pedido invalido: vira 400 com a mensagem."""


def caminho_banco() -> Path:
    """Unico lugar que diz qual banco a tela usa (o teste troca aqui)."""
    return banco.DB_PATH


def conectar() -> sqlite3.Connection:
    return banco.conectar(caminho_banco())


def _hoje() -> date:
    """Dia do corte dos atrasados antigos (os testes fixam)."""
    return date.today()


def contar_menu() -> dict:
    """Numero do menu, que esta em toda pagina: so le, e sem tabela ou com o banco travado conta zero.
    Atrasado antigo nao conta: tem aba propria."""
    try:
        conn = abrir(caminho_banco())
        try:
            c = consulta.contar(conn, _hoje())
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


def _limites_da_correcao() -> dict:
    """min e max do campo de data da correcao (a recusa de verdade e a de datas.corrigir)."""
    menor, maior = datas.intervalo_aceito()
    return {"data_min": menor.isoformat(), "data_max": maior.isoformat()}


def _linha(item: dict, vigente: str | None, agora: datetime) -> dict:
    """Um pedido pronto pra tela. `vigente` = data que vale agora; a do item e a da ultima apuracao."""
    corrigida = vigente != item["data_vigente"]
    entrada = _momento(item["entrada_em"])
    return {
        "codigo_base": item["codigo_base"], "codigo": item["codigo_ativo"] or item["codigo_base"],
        "situacao": item["situacao"], "rotulo": _ROTULO[item["situacao"]], "sensivel": item["sensivel"],
        "destinatario": item["destinatario_nome"], "embarcador": item["embarcador_nome"],
        "sem_data": item["situacao"] == "SEM_DATA" and not corrigida, "corrigida": corrigida,
        "idade": _idade(entrada, agora) if entrada else "", "retroativa": item["retroativa"],
        "vigente": vigente, "devida": _ddmm(vigente),
        "original": _ddmm(item["data_original"]) if item["data_original"] != vigente else "",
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


def _dados_pedidos(conn: sqlite3.Connection, filtros: dict, agora: datetime, antigos: bool = False) -> dict:
    filtros = {**filtros, "antigos": antigos}
    vigentes = {r[0]: r[1] for r in conn.execute(
        "SELECT s.codigo_base, d.data_vigente FROM agente_situacoes s "
        "JOIN agente_datas_devidas d ON d.codigo_base = s.codigo_base")}

    def distintos(coluna: str) -> list[str]:
        return [r[0] for r in conn.execute(
            f"SELECT DISTINCT {coluna} FROM agente_situacoes WHERE {coluna} != '' ORDER BY {coluna}")]

    return {"itens": [_linha(i, vigentes.get(i["codigo_base"], i["data_vigente"]), agora)
                      for i in consulta.listar(conn, filtros, _hoje())],
            "regioes": distintos("regiao"), "embarcadores": distintos("embarcador_nome")}


def _dados_sensiveis(conn: sqlite3.Connection) -> dict:
    tipos = dict(TIPOS)

    def cliente(r: dict, quando: str) -> dict:
        return {**r, "tipo": tipos.get(r["tipo"], r["tipo"]), "documento": _documento(r["documento"]),
                "quando": _ddmm(r[quando])}

    return {"marcados": [cliente(r, "marcado_em") for r in sensiveis.listar(conn)],
            "sugestoes": [{**cliente(r, "criado_em"), "sinal": _frase(sensiveis.ROTULOS.get(r["sinal"], r["sinal"]))}
                          for r in sensiveis.listar_sugestoes(conn)]}


# ── ficha do pedido (/consulta/pedido) ────────────────────────────────────────

def _tela_liberada(caminho: str, niveis: tuple, nivel: str, telas) -> bool:
    """Quem ve abre essa tela? Pela lista do acesso personalizado, ou pelo nivel de quem nao tem lista
    (o personalizado chega com nivel "total", entao a lista vem antes)."""
    return nivel in niveis if telas is None else acesso_telas.caminho_liberado(caminho, telas)


def ficha_da_tela(codigo: str, base: str = "", *, nivel: str, telas) -> dict | None:
    """agente_logistica.ficha em frases, pronta pro _ficha_agente.html; None se ninguem conhece o pedido.
    `base` escolhe o pedido num codigo combinado. `nivel` e `telas` sao os de quem ve (g.nivel_acesso,
    g.telas_liberadas): bloco de tela que a pessoa nao abre nem e lido."""
    abre = {tela for tela, caminho, niveis, _ in BLOCOS_POR_TELA if _tela_liberada(caminho, niveis, nivel, telas)}
    if base in codigos_base(codigo):
        codigo = base
    conn = abrir(caminho_banco())
    conn.row_factory = sqlite3.Row
    try:
        f = ficha.montar(codigo, conn, {b for tela, _, _, blocos in BLOCOS_POR_TELA if tela in abre for b in blocos})
    finally:
        conn.close()
    if not f:
        return None
    d, s, x = f["data_devida"], f["situacao"], f["desfecho"]
    return {
        "codigo": f["codigo_base"], "ve_data": "entregas_na_data" in abre, "apurado": bool(d or s or x),
        "pode_corrigir": bool(d and not x and "entregas_na_data" in abre and nivel in NIVEIS_DATA),
        "cliente": _juntar(s["destinatario_nome"], s["embarcador_nome"]) if s else "",
        "data": _isolado(None, _ficha_data, d) if d else None,
        "situacao": _isolado(None, _ficha_situacao, s, d) if s else None,
        "desfecho": _isolado(None, _ficha_desfecho, x) if x else None,
        "secoes": _ficha_secoes(f, datetime.now()), **_limites_da_correcao(),
    }


def _isolado(vazio, formatar, *args):
    """Erro ao escrever uma parte da ficha some so com ela."""
    try:
        return formatar(*args)
    except Exception:  # noqa: BLE001
        logger.exception(f"Ficha do pedido: falha em {formatar.__name__}, segue sem essa parte")
        return vazio


def _juntar(*partes) -> str:
    return " · ".join(str(p) for p in partes if p)


def _quando(texto: str | None) -> str:
    momento = _dt(texto)
    if not momento:
        return ""
    return f"{momento:%d/%m %H:%M}" if len(str(texto).strip()) > 10 else f"{momento:%d/%m}"   # so data: sem 00:00


def _ficha_situacao(s: dict, d: dict | None) -> dict:
    return {
        "nivel": s["situacao"], "rotulo": _ROTULO[s["situacao"]], "motivo": _frase(s["motivo"]),
        "falta": _frase(s["falta"]), "prazo": _prazo(s["falta_ate"]), "planejado": _ddmm(s["planejado_para"]),
        "corrigida": bool(d and d["vigente"] != s["data_vigente"]),
    }


def _ficha_data(d: dict) -> dict:
    return {
        "vigente_iso": d["vigente"] or "", "vigente": _ddmm(d["vigente"]),
        "original": _ddmm(d["original"]) if d["original"] != d["vigente"] else "",
        "sem_data": "" if d["vigente"] else _frase(d["sem_data_motivo"]) or "Sem data definida",
        # sem data na primeira visao: a explicacao guardada fala do motivo antigo, nao da data de agora
        "explicacao": d["explicacao"] if d["fonte"] != "SEM_DATA" else "",
        "atendimento": _frase(ATENDIMENTOS.get(d["tipo_atendimento"])), "retroativa": d["retroativa"],
        "historico": [{
            "quando": _quando(h["em"]),
            "troca": f"de {_ddmm(h['de'])} para {_ddmm(h['para'])}" if h["de"] else f"definida para {_ddmm(h['para'])}",
            "motivo": _juntar(MUDANCAS.get(h["motivo"], "Data alterada"), CAUSAS.get(h["causa"])),
            "por": h["por"], "observacao": h["observacao"],
        } for h in reversed(d["historico"])],
    }


def _ficha_desfecho(x: dict) -> dict:
    na_data = ""
    if x["na_data_vigente"] is not None:
        na_data = "na data devida" if x["na_data_vigente"] else "depois da data devida"
        if x["na_data_vigente"] and x["na_data_original"] == 0:
            na_data += ", contando a mudança de data"
    return {"rotulo": DESFECHOS.get(x["desfecho"], "Encerrado"), "na_data": na_data,
            "quando": _quando(x["entregue_em"] or x["fechado_em"])}


def _ficha_secoes(f: dict, agora: datetime) -> list[tuple[str, list[tuple[str, str]]]]:
    """[(titulo, [(texto, detalhe)])]; secao sem linha nao aparece."""
    secoes = [("Stokki", _secao_stokki, f["stokki"], f["desfecho"], agora), ("Vigia", _secao_vigia, f["vigia"]),
              ("Agendamento", _secao_agendamento, f["agendamento"]), ("Planejamento", _secao_planejamento, f["rascunho"]),
              ("Transportadora", _secao_transportadora, f["transportadora"]),
              ("Marcas", _secao_marcas, f["marcas"], f["canhoto_manual"]),
              ("Cliente sensível", _secao_sensivel, f["sensivel"]), ("Tentativas", _secao_tentativas, f["tentativas"]),
              ("Chamados", _secao_chamados, f["chamados"]), ("Tratativas", _secao_tratativas, f["tratativas"])]
    prontas = [(titulo, _isolado([], formatar, *args)) for titulo, formatar, *args in secoes]
    return [(titulo, linhas) for titulo, linhas in prontas if linhas]


def _secao_stokki(st: dict, desfecho: dict | None, agora: datetime) -> list[tuple[str, str]]:
    retrato = _dt(st["retrato_em"])
    if not st["desconhecida"]:
        texto = STOKKI.get(st["status"], st["status"] or "Aberto")
    else:   # fora do retrato e "nao sei"; so o pedido encerrado saiu mesmo da lista
        texto = "Fora da lista de abertos" if desfecho else "Situação na Stokki desconhecida"
    return [(texto, f"retrato de {_idade(retrato, agora)}" if retrato else "sem retrato")]


def _secao_vigia(v: dict | None) -> list[tuple[str, str]]:
    if not v:
        return []
    desde, prazo = _quando(v["desde"]), _quando(v["vence_em"])
    linhas = [(vigia_regras.ROTULOS.get(v["estado"], "Em acompanhamento"), _juntar(
        v["motivo"], desde and f"desde {desde}",
        prazo and (f"prazo vencido em {prazo}" if v["vencido"] else f"prazo até {prazo}")))]
    x = v["decisao"]
    if x:
        linhas.append((f"Decisão: {vigia_banco.OPCOES_DECISAO.get(x['decisao'], 'registrada')}",
                       _juntar(x["observacao"], f"até {_ddmm(x['ate'])}", x["por"])))
    return linhas


def _secao_agendamento(a: dict) -> list[tuple[str, str]]:
    linhas, ped = [], a["pedido_de_data"]
    if ped:
        data = _d(ped["data_agendada"])
        texto = {"PENDENTE": "Esperando o embarcador informar a data", "IGNORADO": "Pedido de data ignorado"}.get(
            ped["status"], f"Embarcador marcou {data:%d/%m}" if data else "Embarcador respondeu")
        horas = " às ".join(h for h in (ped.get("horario_inicio_agendado"), ped.get("horario_fim_agendado")) if h)
        linhas.append((texto, _juntar(horas, _quando(ped["respondido_em"] or ped["solicitado_em"]))))
    return linhas + [(f"{_ddmm(o['data'])} marcado {ORIGENS.get(o['origem'], 'por outra origem')}",
                      _quando(o["gravado_em"])) for o in a["origens"]]


def _secao_planejamento(r: dict | None) -> list[tuple[str, str]]:
    return [(r["nome"], f"{RASCUNHOS[r['status']]}, para {_ddmm(r['data_alvo'])}")] if r else []


def _secao_transportadora(nome: str | None) -> list[tuple[str, str]]:
    return [(nome, "")] if nome else []


def _secao_marcas(marcas: dict, canhoto: bool) -> list[tuple[str, str]]:
    return ([(MARCAS[m], "") for m, ligada in marcas.items() if ligada]
            + ([("Canhoto enviado pelo painel", "")] if canhoto else []))


def _secao_sensivel(sensivel: dict) -> list[tuple[str, str]]:
    return [(f"★ {rotulo}: {c['nome'] or 'sem nome'}", _juntar(c["motivo"], f"marcado por {c['marcado_por']}"))
            for rotulo, c in (("Destinatário", sensivel["destinatario"]), ("Embarcador", sensivel["embarcador"])) if c]


def _secao_tentativas(tentativas: list[dict]) -> list[tuple[str, str]]:
    return [(_juntar(_ddmm(t["data"]), tabela_pedidos.formatar("status", t["situacao"])),
             _juntar(t["codigo"], t["motivo"], t["rota"], t["motorista"])) for t in tentativas]


def _secao_chamados(lista: list[dict]) -> list[tuple[str, str]]:
    return [(c["assunto"] or "Sem assunto",
             _juntar(f"nº {c['id']}", c["tipo"] == chamados.TIPO_MOTORISTA and "aberto por motorista",
                     chamados.ROTULOS_STATUS.get(c["status"], "em andamento"), _quando(c["criado_em"])))
            for c in lista]


def _secao_tratativas(tratativas: list[dict]) -> list[tuple[str, str]]:
    return [(TRATATIVAS.get(t["evento"], t["evento"].replace("_", " ").capitalize()),
             _juntar(_quando(t["criado_em"]), t["motivo_texto"], t["texto"], t["motorista_nome"])) for t in tratativas]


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
        aba = request.args.get("aba") if request.args.get("aba") in ("antigos", "sensiveis") else "pedidos"
        filtros = _filtros(request.args)
        if aba == "antigos":
            filtros["situacao"] = ""   # a aba ja e so de atrasados
        agora = datetime.now()
        conn = conectar()
        try:
            dados = (_dados_sensiveis(conn) if aba == "sensiveis"
                     else _dados_pedidos(conn, filtros, agora, antigos=aba == "antigos"))
            contagem = consulta.contar(conn, _hoje())
            indicador = consulta.indicador(conn, agora.date())
            apurado = _momento(consulta.ultima_apuracao(conn))
        finally:
            conn.close()
        retrato = _momento_do_retrato(carregar_retrato_stokki(caminho_banco())[1], agora)
        return render_template(
            "entregas_na_data.html", aba=aba, filtros=filtros, contagem=contagem, indicador=indicador,
            situacoes=SITUACOES, tipos=TIPOS, dias_antigo=consulta.DIAS_ATRASADO_ANTIGO,
            apurado=apurado, apurado_idade=_idade(apurado, agora) if apurado else "",
            retrato=retrato, retrato_idade=_idade(retrato, agora) if retrato else "",
            pode_data=g.nivel_acesso in NIVEIS_DATA, pode_sensivel=g.nivel_acesso in NIVEIS_SENSIVEL,
            **_limites_da_correcao(), **dados)

    @app.route("/api/entregas-na-data/data-devida/<codigo_base>", methods=["POST"])
    @requer_auth(niveis=NIVEIS_DATA)
    @exige_mesma_origem
    def api_entregas_na_data_corrigir(codigo_base):
        def acao(conn, corpo):
            nova, motivo = _data(corpo), _texto(corpo, "motivo", "motivo")
            atual = conn.execute("SELECT data_vigente FROM agente_datas_devidas WHERE codigo_base = ?",
                                 (codigo_base,)).fetchone()
            datas.corrigir(conn, codigo_base, nova, motivo, _por())
            if atual and atual["data_vigente"] == nova.isoformat():   # datas.corrigir nao grava nem avisa
                return {"mudou": False, "mensagem": "A data devida já era essa; nada mudou."}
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

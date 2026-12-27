# -*- coding: utf-8 -*-
"""
ferramentas_assistente.py

Ferramentas que o agente do assistente de WhatsApp chama (27/12/2026). Por enquanto, as de CONSULTA:
motorista, rota, pedido, ofertas e despesas. Sao a fronteira de privacidade do agente: cada uma so
devolve o que e do dono do grupo onde o caso acontece (Contexto.grupo, item de
ouvidos_whatsapp.grupos_lidos), e consultar_pedido nunca devolve telefone nem dinheiro. Todo resultado
e um dict serializavel montado campo a campo; negada, a consulta devolve {"recusado": "<motivo>"}.

Nada aqui escreve na Stokki nem na Vuupt. Os horarios do nucleo ja estao em hora local. Rede so no valor
da oferta de rascunho (Google Routes, a mesma conta da tela do app, com chave no config).
"""
import logging
import re
import sqlite3
import sys
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Callable

_RAIZ = Path(__file__).parent.parent
for _pasta in (str(_RAIZ), str(_RAIZ / "painel_agentes")):
    if _pasta not in sys.path:
        sys.path.append(_pasta)   # no fim: nao deixa painel_agentes.py ganhar do pacote

import documentos_email  # noqa: E402  (painel_agentes/documentos_email.py)
from notificacao_entregas import situacao_canhoto  # noqa: E402
from nucleo import banco, consulta, espera_cliente as ec, ofertas_rota_enviada, operacao  # noqa: E402
from nucleo.normalizacao import normalizar_codigo  # noqa: E402
from regras import complexidade_entrega as ce, feriados, motoristas_banco  # noqa: E402
from regras.categoria_cliente import _cnpj_valido  # noqa: E402
from regras.resumo_oferta import _bairro_cidade  # noqa: E402
from regras.tipo_veiculo import tipo_por_codigo  # noqa: E402
from roteirizacao.rodizio_sp import HORARIOS_RESTRICAO, placa_restrita_no_dia  # noqa: E402

logger = logging.getLogger("nucleo.ferramentas_assistente")

DIAS_PRESENCA = 7     # de hoje em diante
DIAS_DESPESAS = 30    # de hoje para tras, pela data da rota
AVISO_NAO_LIBERADA = "As rotas ficam visiveis a meia-noite."

_ENTREGUES = (banco.PARADA_ENTREGUE, banco.PARADA_PARCIAL)
# Na parada, EM_ROTA quer dizer "motorista no local"; no pedido, "saiu para entrega".
_SITUACAO_PARADA = {banco.PARADA_EM_ROTA: "NO_LOCAL", banco.PARADA_EM_DESLOCAMENTO: "A_CAMINHO"}


@dataclass
class Contexto:
    conn: sqlite3.Connection
    config: dict
    caso: dict                  # casos_whatsapp.obter
    grupo: dict                 # item de ouvidos_whatsapp.grupos_lidos do grupo de origem
    agora: datetime
    envio_real: bool
    enviar: Callable[[str, str, list[str] | None], tuple[bool, str | None]]   # (grupo_id, texto, mencoes)
    gatilho: str = ""           # por que o agente foi acordado nesta rodada


def _recusa_fora_do_motorista(ctx: Contexto) -> dict | None:
    if ctx.grupo["papel"] != "MOTORISTA":
        return {"recusado": "consulta so disponivel em grupo de motorista"}
    return None


# ── Texto ──────────────────────────────────────────────────────────────────────

def _dia(dia: date) -> str:
    nome = ce.NOMES_DIAS[dia.weekday()].lower()
    return f"{dia:%d/%m/%Y} ({nome}{'-feira' if dia.weekday() < 5 else ''})"


def _quando(texto) -> str | None:
    """'2026-12-28 14:00[:00]' -> '28/12/2026 às 14:00'; meia-noite em ponto e so a data."""
    texto = str(texto or "").replace("T", " ")
    try:
        momento = datetime.fromisoformat(texto[:16])
    except ValueError:
        return None
    return f"{momento:%d/%m/%Y}" + (f" às {momento:%H:%M}" if texto[11:16] not in ("", "00:00") else "")


def _brl(valor) -> str | None:
    return None if valor is None else ofertas_rota_enviada._brl(float(valor))


# Filtro do texto livre: falha fechada (na duvida, omite). Os formatos seguros abaixo sao protegidos; do resto
# sai toda sequencia de 8+ digitos (telefone, CPF) e todo numero com cara de dinheiro. Nao acrescentar excecao.
_DIA_MES = r"(?:0?[1-9]|[12]\d|3[01]){0}(?:0?[1-9]|1[0-2])"
_SEGUROS = re.compile(
    r"(?<!\d)(?:\d{44}|\d{4}(?: \d{4}){10})(?!\d)"                                            # chave de NF-e
    r"|(?<!\d)(?:\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{14})(?!\d)"                               # CNPJ
    r"|(?<!\d)(?<!\d[.,])(?:\d{5}|\d{2}\.\d{3})-\d{3}(?![.-]?\d)"                             # CEP
    rf"|(?<!\d)(?<!\d[.,/]){_DIA_MES.format('/')}(?:/(?:(?:19|20)\d{{2}}|\d{{2}}))?(?!\d|[.,/]\d)"   # data
    rf"|(?<!\d)(?<!\d[.,/]){_DIA_MES.format('[.]')}\.(?:19|20)\d{{2}}(?!\d|[.,/-]\d)"
    r"|(?<!\d)(?:[01]?\d|2[0-4])(?::[0-5]\d(?!\d)|h(?:[0-5]\d(?!\d)|s?\b)|\.[0-5]\d\s?hs?\b)",   # hora
    re.IGNORECASE)
_PROTEGIDO = "\ue000"   # marcador de uso privado, sem digito

MAX_TEXTO_LIVRE = 2000

_SEPARADOR = rf"(?:[^\w{_PROTEGIDO}]|_)"   # nem letra nem digito; o marcador e barreira
_OITO_DIGITOS = re.compile(rf"[+(]{{0,3}}\d(?:{_SEPARADOR}{{0,3}}\d){{7,}}")
_NUMERO = r"\d+(?:[.,]\d+)*"
_COM_CIFRAO = re.compile(rf"R\$\s*({_NUMERO})", re.IGNORECASE)
_EM_REAIS = re.compile(rf"(?<!\d)(?<!\d[.,])({_NUMERO})\s*rea(?:is|l)\b", re.IGNORECASE)
_DUAS_CASAS = re.compile(rf"(?<!\d)(?<!\d[.,])({_NUMERO}(?<=[.,]\d\d))(?!\d)"
                         r"(?!\s*(?:%|(?:kg|g|l|ml|cm|mm|m|km|t|ton)\b))", re.IGNORECASE)
_PEDACO = re.compile(rf"(?P<cifrao>R\$)|(?P<numero>{_NUMERO})|(?P<palavra>(?:(?!R\$)[^\W\d_])+)|(?P<linha>[\r\n])",
                     re.IGNORECASE)
_SEMPRE_DINHEIRO = {"valor", "valores", "cobrar", "pagar", "pagamento", "preço", "preco", "frete", "taxa"}
_AMBIGUAS = {"receber", "total"}   # so depois delas a quantidade, a medida e a hora por extenso ficam
_ALCANCE = 3   # saldo de palavras comuns que o anuncio alcanca; cada numero devolve o saldo
_NAO_GASTAM = {"de", "e", "ou", "a"}
# "PS-46954", "PE-123", "PS-1-R2-C1": so maiusculas, em comeco de palavra e sem letra nem digito colado depois
_CODIGO_PEDIDO = re.compile(r"(?<![^\W_])P[SE]-\d+(?:-[RC]\d{1,2})*(?![^\W_])")
_SEM_NUMERO_DEPOIS = rf"(?!(?:(?![\r\n,/]){_SEPARADOR})*\d)"   # com "," ou "/" no meio o numero nao vem direto
_HORA_OU_MEDIDA = re.compile(r"(?:\s*(?:h|hs|hrs|horas?|min|minutos|kg|g|cm|mm|m|l|cx|vol|un)\b|:\d\d)"
                             + _SEM_NUMERO_DEPOIS, re.IGNORECASE)
_QUANTIDADE = r"\s*(?:caixa|volume|unidade|pallet|palete|nota|nf|via|pedido|pessoa|dia){}\b" + _SEM_NUMERO_DEPOIS
_UMA = re.compile(_QUANTIDADE.replace("{}", "s?"), re.IGNORECASE)
_VARIAS = re.compile(_QUANTIDADE.replace("{}", "s"), re.IGNORECASE)
_FAIXA_DE_HORAS = re.compile(r"\s*(?:às|as|a|até|ate)\s*(?:(?:[01]?\d|2[0-4])(?!\d|[.,]\d)(?!\s*rea(?:is|l)\b)"
                             rf"|{_PROTEGIDO})", re.IGNORECASE)


def _fim_do_que_nao_e_dinheiro(numero: str, texto: str, fim: int, aceita_faixa: bool) -> int | None:
    """Onde termina a hora, medida, quantidade ou faixa ("receber 3 caixas", "receber de 8 às 12"); None = e dinheiro.
    No singular a quantidade so vale para 1: em "receber 150 dia 28/12" o dia e outra coisa."""
    if sum(c.isdigit() for c in numero) > 3:
        return None
    achado = _HORA_OU_MEDIDA.match(texto, fim) or (_UMA if numero in ("1", "01") else _VARIAS).match(texto, fim)
    if not achado and aceita_faixa and numero.isdigit() and int(numero) <= 24:
        achado = _FAIXA_DE_HORAS.match(texto, fim)
    return achado.end() if achado else None


def _anunciados(texto: str) -> list[tuple[int, int]]:
    """Os numeros ao alcance de "valor", "receber", "R$" etc. Uma passada so, da esquerda para a direita: o anuncio
    abre o alcance com saldo de 3 palavras comuns ("de", "e", "ou", "a", formato protegido e codigo de pedido nao
    gastam nem fecham; quebra de linha zera o saldo) e todo numero, omitido ou nao, devolve o saldo. So "receber" e
    "total" deixam ficar hora, medida e quantidade (faixa, so "receber"), e so fora de alcance aberto por "valor",
    "R$" etc.; "total ... receber" tambem e dinheiro."""
    trechos, posicao, quem, saldo, fica_ate = [], 0, None, 0, 0   # quem abriu o alcance; None = fechado
    while pedaco := _PEDACO.search(texto, posicao):
        posicao = pedaco.end()
        palavra = (pedaco["palavra"] or "").lower()
        if pedaco["cifrao"] or palavra in _SEMPRE_DINHEIRO or palavra in _AMBIGUAS:
            # vale o mais restrito: "receber" dentro do alcance de "valor" ou de "total" reabre, mas sem excecao
            sem_excecao = palavra not in _AMBIGUAS or quem == "sempre" or (quem, palavra) == ("total", "receber")
            quem, saldo = "sempre" if sem_excecao else palavra, _ALCANCE
        elif quem is None:
            continue
        elif pedaco["linha"]:
            saldo = 0   # o numero logo depois ainda e alcancado; uma palavra comum fecha
        elif pedaco["numero"]:
            saldo = _ALCANCE
            if pedaco.start() < fica_ate:
                continue   # o fim da faixa ("receber de 8 às 12") fica junto com o comeco
            fim = None
            if quem != "sempre":
                fim = _fim_do_que_nao_e_dinheiro(pedaco.group(), texto, posicao, quem == "receber")
            if fim is None:
                trechos.append(pedaco.span())
            else:
                fica_ate = fim
        elif codigo := _CODIGO_PEDIDO.match(texto, pedaco.start()):
            posicao = codigo.end()   # o codigo fica inteiro
        elif palavra not in _NAO_GASTAM:
            if saldo == 0:
                quem = None
            saldo -= 1
    return trechos


def _protegido(achado: re.Match) -> bool:
    """14 digitos corridos so sao CNPJ com o digito verificador certo; senao podem ser telefone."""
    return not (achado.group().isdigit() and len(achado.group()) == 14) or _cnpj_valido(achado.group())


def _normalizar_livre(original: str) -> tuple[str, bool]:
    """Texto na forma que as regras conferem, com no maximo MAX_TEXTO_LIVRE caracteres, e se houve corte."""
    # largura e keycap viram digito comum, traco vira hifen; saem caracteres invisiveis e o marcador
    normal = "".join("-" if c == "\u2212" or unicodedata.category(c) == "Pd" else c
                     for c in unicodedata.normalize("NFKC", original[:MAX_TEXTO_LIVRE])
                     if unicodedata.category(c) not in ("Cf", "Mn", "Me") and c != _PROTEGIDO)
    if max(len(original), len(normal)) <= MAX_TEXTO_LIVRE:
        return normal, False
    normal = normal[:MAX_TEXTO_LIVRE]
    # numero encostado no corte sai: a outra metade do telefone, ou o "reais", pode ter ficado de fora
    palavra = len(normal)
    while palavra and len(normal) - palavra < 5 and normal[palavra - 1].isalpha():
        palavra -= 1
    inicio = palavra
    while inicio and not normal[inicio - 1].isalpha():
        inicio -= 1
    return normal[:inicio] if any(c.isdigit() for c in normal[inicio:palavra]) else normal, True


def _sem_contato_nem_dinheiro(texto) -> str | None:
    """Texto livre (observacao, nome digitado, endereco) sem telefone nem dinheiro; vazio vira None.
    Passou de MAX_TEXTO_LIVRE, e cortado e termina com " [...]"."""
    original = str(texto or "").strip()
    normal, cortado = _normalizar_livre(original)
    protegidos = [m.group() for m in _SEGUROS.finditer(normal) if _protegido(m)]
    limpo = _SEGUROS.sub(lambda m: _PROTEGIDO if _protegido(m) else m.group(), normal)
    # todas as regras olham o mesmo texto e os trechos se somam: uma nao deixa sobra da outra
    trechos = [m.span() for m in _OITO_DIGITOS.finditer(limpo)] + _anunciados(limpo)
    trechos += [m.span(1) for padrao in (_COM_CIFRAO, _EM_REAIS, _DUAS_CASAS) for m in padrao.finditer(limpo)]
    if not trechos and not cortado:
        return original or None
    partes, fim_anterior = [], 0
    for inicio, fim in sorted(trechos):
        if inicio >= fim_anterior:
            partes += [limpo[fim_anterior:inicio], "[omitido]"]
        fim_anterior = max(fim_anterior, fim)
    limpo = "".join(partes) + limpo[fim_anterior:]
    restantes = iter(protegidos)
    return (re.sub(_PROTEGIDO, lambda _: next(restantes), limpo).strip() + (" [...]" if cortado else "")).strip()


# ── Rotas do motorista ─────────────────────────────────────────────────────────

def _rotas_do_dia(ctx: Contexto, dia: date) -> list[dict]:
    rotas = [r for agent_id in ctx.grupo["agent_ids"]
             for r in operacao.listar_rotas_motorista(ctx.conn, agent_id, dia, dia)]
    return sorted(rotas, key=lambda r: (r["start_at"] or "", r["id"]))


def _resumo_rota(rota: dict) -> dict:
    situacoes = [p["situacao"] for p in rota["paradas"]]
    return {"liberada": True, "nome": rota["nome"], "saida": (rota["start_at"] or "")[11:16] or None,
            "situacao": rota["status"], "paradas": sum(s != banco.PARADA_CANCELADA for s in situacoes),
            "entregues": sum(s in _ENTREGUES for s in situacoes), "insucessos": situacoes.count(banco.PARADA_INSUCESSO)}


def _rota_do_dia(rotas: list[dict]) -> dict | None:
    """Ficha da primeira rota do dia; as demais, quando ha, em outras_rotas."""
    if not rotas:
        return None
    if not rotas[0]["liberada"]:   # todas as rotas de um dia abrem juntas
        return {"liberada": False, "aviso": AVISO_NAO_LIBERADA}
    primeira, *outras = [_resumo_rota(r) for r in rotas]
    return {**primeira, "outras_rotas": outras} if outras else primeira


def _carro(conn, motorista: dict, agent_id) -> dict:
    """Linha da bd_motoristas do carro; numa dupla no mesmo agente, nunca a linha do outro CPF."""
    linhas = [l for l in motoristas_banco.listar(conn) if l["AGENT_ID_VUUPT"] == agent_id]
    cpf = ce._so_digitos(motorista["cpf"])
    dele = [l for l in linhas if ce._so_digitos(l["CPF_MOTORISTA"]) == cpf]
    sem_cpf = [l for l in linhas if not ce._so_digitos(l["CPF_MOTORISTA"])]
    return (dele or sem_cpf or [{}])[0]


def consultar_motorista(ctx: Contexto) -> dict:
    recusa = _recusa_fora_do_motorista(ctx)
    if recusa:
        return recusa
    hoje, motorista = ctx.agora.date(), ctx.grupo["motorista"]
    rotas_hoje = _rotas_do_dia(ctx, hoje)
    carro = _carro(ctx.conn, motorista, rotas_hoje[0]["agent_id"] if rotas_hoje else motorista["agent_id"])
    tipo, placa = tipo_por_codigo(carro.get("TIPO_VEICULO")), carro.get("PLACA") or None
    presenca = [{"dia": _dia(date.fromisoformat(d["data"])), "disponivel": d["disponivel"], "motivo": d["motivo"]}
                for agent_id in ctx.grupo["agent_ids"]
                for d in operacao.listar_disponibilidade(ctx.conn, agent_id, hoje,
                                                         hoje + timedelta(days=DIAS_PRESENCA - 1))]
    return {
        "nome": motorista["nome"], "veiculo": tipo.nome if tipo else None, "placa": placa,
        "rodizio_hoje": not feriados.eh_feriado(hoje) and placa_restrita_no_dia(placa, hoje.weekday()),
        "rodizio_horarios": " e ".join(f"{ini}h-{fim}h" for ini, fim in HORARIOS_RESTRICAO),
        "presenca": presenca,
        "rota_hoje": _rota_do_dia(rotas_hoje),
        "rota_amanha": _rota_do_dia(_rotas_do_dia(ctx, hoje + timedelta(days=1)))}


def _canhoto(conn, parada: dict) -> str | None:
    """Situacao do canhoto (situacao_canhoto) da parada entregue; None nas outras."""
    if parada["situacao"] not in _ENTREGUES:
        return None
    foto_app = any(c["tipo"] == "CANHOTO" and c["validacao"] != "REPROVADO" for c in parada["comprovantes"])
    foto = foto_app or situacao_canhoto.foto_no_espelho(conn, parada["service_id"])
    return situacao_canhoto.situacao(conn, parada["service_id"], parada["codigo"], foto)


def consultar_rota(ctx: Contexto, dia: str) -> dict:
    recusa = _recusa_fora_do_motorista(ctx)
    if recusa:
        return recusa
    data = ctx.agora.date() + timedelta(days={"HOJE": 0, "AMANHA": 1}[dia])
    rotas = _rotas_do_dia(ctx, data)
    if rotas and not rotas[0]["liberada"]:
        return {"dia": _dia(data), "liberada": False, "aviso": AVISO_NAO_LIBERADA}
    saida = {"dia": _dia(data), "rotas": [_resumo_rota(r) for r in rotas], "paradas": [], "pendencias": []}
    if not rotas:
        saida["aviso"] = "Nenhuma rota registrada para esse dia ate agora." + (
            f" {AVISO_NAO_LIBERADA}" if dia == "AMANHA" else "")
    for rota in rotas:
        for p in rota["paradas"]:
            codigo, canhoto = normalizar_codigo(p["codigo"]), _canhoto(ctx.conn, p)
            item = {"ordem": p["ordem"], "codigo": codigo, "destinatario": p["destinatario_nome"],
                    "bairro": _bairro_cidade(p["endereco"])[0],
                    "situacao": _SITUACAO_PARADA.get(p["situacao"], p["situacao"]), "canhoto": canhoto}
            if len(rotas) > 1:
                item["rota"] = rota["nome"]
            saida["paradas"].append(item)
            if canhoto == situacao_canhoto.SEM_FOTO:
                saida["pendencias"].append({"codigo": codigo, "tipo": "ENTREGUE_SEM_CANHOTO"})
            elif ec.parada_em_aberto(p):
                saida["pendencias"].append({"codigo": codigo, "tipo": "SEM_BAIXA"})
    return saida


# ── Nivel, horario e dias do destinatario ──────────────────────────────────────

@lru_cache(maxsize=1)
def _planilha(caminho: str, _alterada_em: float) -> tuple[dict, dict]:
    """(niveis, horarios) da planilha do planejamento: lida uma vez por rodada (e de novo so se mudar)."""
    return ce.carregar_niveis(caminho), ce.carregar_horarios(caminho)


def dados_do_destinatario(config: dict, documento) -> dict:
    """nivel, horario_recebimento e dias_que_recebe pelo CNPJ/CPF: ajuste manual > planilha > padrao, como
    no planejamento. Sem documento nao ha nivel (None). Fonte fora do ar nao derruba: nivel provisorio."""
    doc = ce._so_digitos(documento)
    niveis, horarios, ajustes = {}, {}, None
    try:
        caminho = (config.get("complexidade_entrega") or {}).get("planilha") or ""
        niveis, horarios = _planilha(caminho, Path(caminho).stat().st_mtime if caminho else 0)
    except Exception as e:  # noqa: BLE001 - planilha ausente ou ilegivel
        logger.warning("Planilha de niveis indisponivel (%s): nivel sai provisorio", type(e).__name__)
    try:
        ajustes = ce.carregar_ajustes_manuais()
    except Exception as e:  # noqa: BLE001
        logger.warning("Ajustes de nivel indisponiveis (%s): nivel sai provisorio", type(e).__name__)
    if not doc:
        return {"nivel": None, "horario": None, "dias": None}
    if doc in (ajustes or {}):
        provisorio = False
    else:
        provisorio = ajustes is None or not niveis or ce.classificar_nivel(doc, niveis)[2]
    dias = None if ajustes is None else ce.dias_efetivos(doc, ajustes)
    return {"nivel": {"valor": ce.nivel_efetivo(doc, niveis, ajustes or {}), "provisorio": provisorio},
            "horario": _horario(*ce.horario_efetivo(doc, horarios, ajustes or {})),
            "dias": dias and ("sem restrição cadastrada" if len(dias) == 7
                              else ", ".join(ce.NOMES_DIAS[d] for d in dias))}


def _horario(inicio, fim) -> str | None:
    """None quando nao ha horario de verdade (00:00-23:59 e o padrao de quem nao tem cadastro)."""
    inicio, fim = str(inicio or "")[:5], str(fim or "")[:5]
    return f"{inicio} às {fim}" if inicio and fim and (inicio, fim) != ("00:00", "23:59") else None


# ── Pedido ─────────────────────────────────────────────────────────────────────

def _paradas_do_motorista(ctx: Contexto, codigo: str) -> dict[int, str]:
    """{id da parada: codigo dela} do pedido nas rotas ja liberadas (hoje) dos agentes do grupo. A de
    amanha so conta depois da meia-noite; rota cancelada ou recusada e parada cancelada nao sao mais dele."""
    hoje = ctx.agora.date()
    achadas = {}
    for agent_id in ctx.grupo["agent_ids"]:
        escondidas = ofertas_rota_enviada.rotas_escondidas(ctx.conn, agent_id)
        for p in ctx.conn.execute(
                "SELECT p.id, p.codigo, p.rota_id, r.data_rota FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id "
                "WHERE r.agent_id = ? AND r.data_rota IN (?, ?) AND r.status != ? AND p.situacao != ?",
                (agent_id, hoje.isoformat(), (hoje + timedelta(days=1)).isoformat(), banco.ROTA_CANCELADA,
                 banco.PARADA_CANCELADA)).fetchall():
            # servico agrupado: 'PS-1, PS-2' vale para cada um
            if (operacao.rota_liberada(p) and p["rota_id"] not in escondidas
                    and codigo in (normalizar_codigo(p["codigo"]) or "").split(", ")):
                achadas[p["id"]] = p["codigo"]
    return achadas


def _pedido_do_grupo(ctx: Contexto, codigo: str) -> tuple[dict, dict | None] | None:
    """(pedido do nucleo, parada que conta) se o pedido e do dono do grupo; senao None."""
    if ctx.grupo["papel"] == "MOTORISTA":
        dele = _paradas_do_motorista(ctx, codigo)
        if not dele:
            return None
        detalhe = consulta.detalhar_pedido(next(iter(dele.values())), conn=ctx.conn)
        if detalhe is None:   # parada antiga gravada com o codigo cru
            return None
        proprio = (consulta.detalhar_pedido(codigo, conn=ctx.conn) or {}).get("pedido")
        if proprio and detalhe["codigo"] != codigo:
            # servico agrupado: cadastro do proprio pedido, situacao a do grupo
            detalhe["pedido"] = {**proprio, "status": (detalhe["pedido"] or {}).get("status")}
        # so as paradas DELE (o mesmo codigo pode ter passado por outro motorista)
        paradas = sorted((p for p in detalhe["paradas"] if p["id"] in dele), key=lambda p: p["data_rota"])
    elif ctx.grupo["papel"] == "EMBARCADOR":
        detalhe = next((d for d in (consulta.detalhar_pedido(codigo, sender_id=s, conn=ctx.conn)
                                    for s in ctx.grupo["sender_ids"]) if d), None)
        if detalhe is None:
            return None
        paradas = [p for p in detalhe["paradas"] if p["situacao"] != banco.PARADA_CANCELADA
                   and p["rota_status"] != banco.ROTA_CANCELADA]   # a mais recente vem primeiro
    else:
        return None
    return detalhe["pedido"] or {}, paradas[0] if paradas else None


def _situacao_pedido(pedido: dict, parada: dict | None) -> str | None:
    """A da parada; baixa fora da rota, cancelamento e retirada (so no pedido) vencem a parada nao entregue."""
    status = pedido.get("status")
    if parada is None:
        return status
    if parada["situacao"] not in _ENTREGUES and status in (banco.PEDIDO_ENTREGUE, *banco.PEDIDOS_FECHADOS_PELO_NUCLEO):
        return status
    return _SITUACAO_PARADA.get(parada["situacao"], parada["situacao"])


def _recebedor(parada: dict) -> str | None:
    """Nome de quem recebeu, digitado pelo motorista no checklist da entrega."""
    nomes = [((e["dados"] or {}).get("checklist") or {}).get("nome_recebedor")
             for e in parada["eventos"] if e["tipo"] in _ENTREGUES]
    return next((n for n in reversed(nomes) if n), None)


def consultar_pedido(ctx: Contexto, codigo: str) -> dict:
    codigo = normalizar_codigo(codigo)
    achado = _pedido_do_grupo(ctx, codigo) if codigo else None
    if achado is None:
        return {"recusado": "pedido nao pertence a este grupo"}
    pedido, parada = achado
    entregue = parada if parada and parada["situacao"] in _ENTREGUES else None
    destinatario = dados_do_destinatario(ctx.config, pedido.get("destinatario_codigo"))
    _, agendamento = operacao._agendamento_da_parada(
        ctx.conn, {"codigo": pedido.get("codigo"), "service_id": (parada or {}).get("service_id")})
    endereco = pedido.get("endereco") or (parada or {}).get("endereco")
    arquivos = [a for p in documentos_email.levantar(ctx.conn, [codigo]) for a in p["arquivos"]]
    return {
        "codigo": codigo,
        "endereco": _sem_contato_nem_dinheiro(" - ".join(t for t in (endereco, pedido.get("complemento")) if t)),
        "horario_recebimento": destinatario["horario"] or _horario(pedido.get("horario_inicio"),
                                                                   pedido.get("horario_fim")),
        "observacoes": _sem_contato_nem_dinheiro(pedido.get("nota")),
        "agendamento": _quando(agendamento),
        "dias_que_recebe": destinatario["dias"],
        "nivel": destinatario["nivel"],
        "situacao": _situacao_pedido(pedido, parada),
        "entregue_em": _quando(entregue["completed_at"]) if entregue else None,
        "recebedor": _sem_contato_nem_dinheiro(_recebedor(entregue)) if entregue else None,
        "documentos": [{"tipo": t, "existe": any(a["tipo"] == t for a in arquivos)} for t in documentos_email.TIPOS]}


# ── Ofertas e despesas ─────────────────────────────────────────────────────────

def _oferta(ctx: Contexto, agent_id: int, oferta: dict) -> dict:
    """O valor e o da tela do app. Na oferta de rascunho ele depende do km pelas ruas: sem chave de mapa a
    conta sairia em linha reta (menor), entao fica sem valor."""
    resumo, detalhe = oferta["resumo"], None
    chave = (ctx.config.get("google_maps") or {}).get("api_key")
    if chave and not resumo.get("valor_aproximado"):
        from nucleo import oferta_detalhe   # tardio: puxa roteirizacao/
        try:
            detalhe = oferta_detalhe.detalhe(ctx.conn, agent_id, oferta["rascunho_id"], chave)
        except sqlite3.Error as e:
            logger.warning("Oferta %s sem valor (%s)", oferta["rascunho_id"], type(e).__name__)
    detalhe = detalhe or {}
    return {"dia": _dia(date.fromisoformat(oferta["data_alvo"])), "regiao": resumo.get("regiao"),
            "entregas": resumo.get("total_paradas"), "saida": resumo.get("saida") or detalhe.get("saida"),
            "valor": resumo.get("valor_aproximado") or _brl(detalhe.get("valor_aproximado")),
            "situacao": oferta["status"]}


def consultar_ofertas(ctx: Contexto) -> dict:
    """Pode chamar rede (Google) e comitar em ctx.conn, os dois dentro de oferta_detalhe.detalhe: nao chamar
    com transacao aberta."""
    recusa = _recusa_fora_do_motorista(ctx)
    if recusa:
        return recusa
    saida, vistas = {"abertas": [], "minhas": []}, set()
    listas = [(agent_id, operacao.listar_ofertas(ctx.conn, agent_id)) for agent_id in ctx.grupo["agent_ids"]]
    for chave in ("minhas", "abertas"):   # escolhida por um agente dele nao aparece aberta para o outro
        for agent_id, lista in listas:
            for oferta in lista[chave]:
                if oferta["rascunho_id"] not in vistas:
                    vistas.add(oferta["rascunho_id"])
                    saida[chave].append(_oferta(ctx, agent_id, oferta))
    return saida


def consultar_despesas(ctx: Contexto) -> dict:
    recusa = _recusa_fora_do_motorista(ctx)
    if recusa:
        return recusa
    agentes, desde = ctx.grupo["agent_ids"], ctx.agora.date() - timedelta(days=DIAS_DESPESAS)
    # quem lancou e o dono da despesa: a rota pode ter trocado de motorista depois
    linhas = ctx.conn.execute(
        "SELECT p.id, p.rota_id, r.nome, r.data_rota FROM nucleo_pedagios p JOIN nucleo_rotas r ON r.id = p.rota_id "
        f"WHERE COALESCE(p.agent_id, r.agent_id) IN ({','.join('?' * len(agentes))}) AND r.data_rota >= ? "
        "ORDER BY r.data_rota DESC, p.id", (*agentes, desde.isoformat())).fetchall()
    por_id = {d["id"]: d for rota_id in {l["rota_id"] for l in linhas}
              for d in operacao.listar_pedagios(ctx.conn, rota_id)}
    despesas = []
    for linha in linhas:
        d = por_id[linha["id"]]
        despesas.append({
            "rota": linha["nome"], "dia": _dia(date.fromisoformat(linha["data_rota"])), "tipo": d["tipo_rotulo"],
            "pedido": normalizar_codigo(d["pedido_codigo"]), "descricao": d["descricao"],
            "valor_informado": _brl(d["valor_informado"]), "valor_aprovado": _brl(d["valor_aprovado"]),
            "situacao": d["status"], "observacao": d["observacao_revisao"], "enviada_em": _quando(d["enviado_em"])})
    return {"periodo": f"rotas desde {desde:%d/%m/%Y}", "despesas": despesas}


# ── Esquemas ───────────────────────────────────────────────────────────────────

def _esquema(nome: str, descricao: str, **propriedades) -> dict:
    return {"name": nome, "description": descricao, "strict": True,
            "input_schema": {"type": "object", "properties": propriedades, "required": list(propriedades),
                             "additionalProperties": False}}


CONSULTAS = [
    _esquema("consultar_motorista",
             "Dados do motorista deste grupo: veículo, placa, rodízio de hoje, presença registrada nos próximos dias "
             "(lista vazia = nada registrado) e a rota de hoje e de amanhã. Rota com liberada = false existe, mas só "
             "fica visível à meia-noite; null = nenhuma rota registrada até agora. Só em grupo de motorista."),
    _esquema("consultar_rota",
             "Paradas da rota do motorista deste grupo, com a situação de cada uma (NO_LOCAL = motorista no cliente, "
             "A_CAMINHO = indo para lá), o canhoto das entregues (OK, SEM_FOTO, EM_VALIDACAO ou MANUAL) e as "
             "pendências: SEM_BAIXA e ENTREGUE_SEM_CANHOTO. Só em grupo de motorista.",
             dia={"type": "string", "enum": ["HOJE", "AMANHA"]}),
    _esquema("consultar_pedido",
             "Dados de um pedido do dono deste grupo: endereço, horário e dias de recebimento, observações, "
             "agendamento, nível do destinatário (1 a 4; provisorio = true é nível não confirmado), situação, quando e "
             "quem recebeu, e quais documentos existem. Campo null = não há registro. Em grupo de motorista, só "
             "pedido de rota dele já liberada (a de amanhã abre à meia-noite); em grupo de embarcador, só pedido dele.",
             codigo={"type": "string", "description": "Código como aparece na rota, com o sufixo de reentrega se "
                                                      "houver. Ex.: PS-12345 ou PS-12345-R1"}),
    _esquema("consultar_ofertas",
             "Ofertas de rota abertas para o motorista deste grupo e as que ele já escolheu, com região, entregas, "
             "saída e valor aproximado (null = valor não disponível aqui). Só em grupo de motorista."),
    _esquema("consultar_despesas",
             f"Pedágios e outras despesas que o motorista deste grupo lançou nos últimos {DIAS_DESPESAS} dias e a "
             "situação de cada uma (RECEBENDO = ainda faltam fotos). Só em grupo de motorista."),
]

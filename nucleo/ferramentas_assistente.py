# -*- coding: utf-8 -*-
"""
ferramentas_assistente.py

Ferramentas que o agente do assistente de WhatsApp chama (27/12/2026), sempre por `executar`.

CONSULTA: motorista, rota, pedido, ofertas e despesas. Sao a fronteira de privacidade do agente: cada uma so
devolve o que e do dono do grupo onde o caso acontece (Contexto.grupo, item de
ouvidos_whatsapp.grupos_lidos), e consultar_pedido nunca devolve telefone nem dinheiro. Todo resultado
e um dict serializavel montado campo a campo; negada, a consulta devolve {"recusado": "<motivo>"}.

ACAO: mensagem ao motorista, ao embarcador e ao Tratativas, ordem final, demanda, lembrete e encerramento. Cada
uma passa pelas travas (travas_assistente) antes de virar envio, grava o proprio evento no caso (ACAO ou RECUSA
com o motivo) e, sem Contexto.envio_real (sombra), so registra o que faria.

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
from nucleo import banco, casos_whatsapp as casos, consulta, espera_cliente as ec, ofertas_rota_enviada  # noqa: E402
from nucleo import grupos_embarcadores, operacao, tempos_assistente as tempos, travas_assistente as travas  # noqa: E402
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

GATILHO_COBRANCA = "cobranca devida"         # comeco de Contexto.gatilho quando o relogio manda cobrar o embarcador
# Motivos dos lembretes que o programa agenda; na volta, o motivo e o comeco do gatilho.
MOTIVO_RELOGIO = "relogio do embarcador"
MOTIVO_AGUARDAR = "venceu o prazo de aguardar"
MOTIVO_PORTARIA = "cobrar nome de quem recebeu na portaria"
MOTIVO_TRATATIVAS = "cobrar o Tratativas"
MOTIVO_AJUDA = "pedir ajuda ao Tratativas"   # so da rotina: reenvia o pedido que nao saiu, sem acordar a IA
MOTIVO_ACOMPANHAR = "acompanhar o caso que a equipe assumiu"   # so da rotina: a equipe falou e o caso segue aberto
MOTIVOS_RESERVADOS = (MOTIVO_RELOGIO, MOTIVO_AGUARDAR, MOTIVO_PORTARIA, MOTIVO_TRATATIVAS, MOTIVO_AJUDA,
                      MOTIVO_ACOMPANHAR)
MIN_AGUARDAR = 15          # AGUARDAR sem tempo dito
MAX_AGUARDAR = 120
MIN_NOME_PORTARIA = 10
TETO_MENSAGENS = 6         # padrao de assistente_whatsapp.teto_mensagens_caso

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
    # False: o grupo do embarcador, o do motorista ou o Tratativas nao pode ser lido agora; alguem pode ter respondido
    embarcador_lido: bool = True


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


# ── Acoes: registro, envio e recusa ────────────────────────────────────────────

def _registrar_acao(ctx: Contexto, ferramenta: str, texto: str = "", wa_id: str | None = None, **dados) -> None:
    casos.registrar_evento(ctx.conn, ctx.caso["id"], "ACAO", ctx.agora, papel="ASSISTENTE", texto=texto, wa_id=wa_id,
                           dados={"ferramenta": ferramenta, "simulado": not ctx.envio_real, **dados})


def _recusar(ctx: Contexto, ferramenta: str, motivo: str, **tentativa) -> dict:
    casos.registrar_evento(ctx.conn, ctx.caso["id"], "RECUSA", ctx.agora, texto=motivo,
                           dados={"ferramenta": ferramenta, **tentativa})
    return {"recusado": motivo}


def _enviar(ctx: Contexto, ferramenta: str, grupo_id: str, texto: str, *, mencao: str = "",
            registro: str | None = None, **dados) -> dict | None:
    """Manda (ou simula, em sombra) e registra a ACAO; devolve a recusa se nao saiu, None se saiu. O evento guarda
    o texto sem assinatura nem o numero marcado: ele volta para a IA na ficha do caso. `registro`: o que o evento
    guarda quando a mensagem fala tambem de outros casos (so a parte deste)."""
    wa_id, guardado = None, texto if registro is None else registro
    if ctx.envio_real:
        saiu, wa_id = ctx.enviar(grupo_id, (f"@{mencao} " if mencao else "") + texto + ec.ASSINATURA,
                                 [mencao] if mencao else None)
        if not saiu:
            return _recusar(ctx, ferramenta, "o envio falhou", texto=guardado)
    _registrar_acao(ctx, ferramenta, guardado, wa_id, **dados)
    return None


def _gravar(ctx: Contexto, **campos) -> None:
    casos.atualizar(ctx.conn, ctx.caso["id"], **campos)


def _lembrar(ctx: Contexto, quando: datetime, motivo: str) -> None:
    casos.agendar_lembrete(ctx.conn, ctx.caso["id"], quando, motivo)


# ── Acoes: motorista e embarcador ──────────────────────────────────────────────

def _ultima_decisao(ctx: Contexto) -> str | None:
    """A ordem da ultima ordem final aceita que decidiu a parada (AGUARDAR nao decide); None se nenhuma."""
    ordens = [e["dados"]["ordem"] for e in casos.eventos(ctx.conn, ctx.caso["id"])
              if e["tipo"] == "ACAO" and e["dados"].get("ferramenta") == "dar_ordem_final"
              and e["dados"]["ordem"] != "AGUARDAR"]
    return ordens[-1] if ordens else None


def _libera_sem_ordem(ctx: Contexto, texto: str, ordem: str | None) -> str | None:
    """O motivo da recusa quando o texto diz ao motorista que ele pode sair do local sem ser o de uma ordem que
    libera. Mensagem que nao e ordem passa se a ultima decisao do caso ja o liberou ("sim, pode seguir") e nenhum
    aviso novo ao embarcador recomecou o relogio (a ordem que decide o zera): problema novo pede ordem nova."""
    if ordem in travas.ORDENS_QUE_LIBERAM:
        return None
    na_portaria = ordem == "ENTREGAR_NA_PORTARIA"   # "entregue na portaria e pode seguir" e a propria ordem
    if not travas.diz_que_pode(texto, *(travas.LIBERACOES_DE_VOLTA if na_portaria else travas.LIBERACOES)):
        return None
    feito = f"a ordem e {ordem}" if ordem else "enviar_ao_motorista nao da ordem"
    if ordem is None and _ultima_decisao(ctx) in travas.ORDENS_QUE_LIBERAM:
        if not (ctx.caso["relogio"] and ctx.caso["primeiro_aviso_em"]):
            return None
        feito = "a ordem anterior nao vale mais: ha aviso novo ao embarcador esperando resposta"
    return (f"o texto diz que o motorista pode sair do local, e {feito}: ordem de sair so por dar_ordem_final com "
            "SEGUIR_SEM_ENTREGAR, RETORNAR_COM_MERCADORIA ou VOLTAR_MAIS_TARDE e a base dela. Se nao e ordem de "
            "sair, reescreva sem dizer que ele pode seguir, ir, voltar ou deixar de esperar. Se a equipe ja falou "
            "com ele, nao repita a ordem dela")


def _enviar_ao_motorista(ctx: Contexto, ferramenta: str, texto: str, **dados) -> dict | None:
    """O unico caminho ate o grupo do motorista: frase de liberacao so passa em ordem que libera."""
    if ctx.grupo["papel"] != "MOTORISTA":   # o grupo de origem e do embarcador: nao e lugar de falar com motorista
        return _recusar(ctx, ferramenta, "este caso nao tem grupo de motorista", texto=texto)
    motivo = _libera_sem_ordem(ctx, texto, dados.get("ordem"))
    if motivo:   # sem a marca da pausa: a mensagem citada ainda nao pausou nada
        return _recusar(ctx, ferramenta, motivo, texto=texto, **{c: v for c, v in dados.items() if c != "pausa"})
    return _enviar(ctx, ferramenta, ctx.caso["grupo_id"], texto, **dados)


def enviar_ao_motorista(ctx: Contexto, texto: str) -> dict:
    return _enviar_ao_motorista(ctx, "enviar_ao_motorista", texto) or {"ok": True}


def _nivel_do_caso(ctx: Contexto) -> tuple[int | None, bool]:
    """(nivel do destinatario, provisorio), pela mesma regra de consultar_pedido; (None, False) sem pedido do grupo
    ou sem documento. Servico agrupado ("PS-1, PS-2") usa o primeiro."""
    codigo = (normalizar_codigo(ctx.caso["codigo"]) or "").split(", ")[0]
    achado = _pedido_do_grupo(ctx, codigo) if codigo else None
    nivel = achado and dados_do_destinatario(ctx.config, achado[0].get("destinatario_codigo"))["nivel"]
    return (nivel["valor"], nivel["provisorio"]) if nivel else (None, False)


def _ultima_parada(ctx: Contexto) -> bool:
    """Se, agora, nenhuma outra parada da rota do caso esta em aberto. Caso sem rota: False."""
    if not ctx.caso["rota_id"]:
        return False
    abertas = {p["id"] for p in ctx.conn.execute("SELECT id, situacao FROM nucleo_paradas WHERE rota_id = ?",
                                                 (ctx.caso["rota_id"],)).fetchall() if ec.parada_em_aberto(p)}
    if ctx.caso["parada_id"] is None:
        return len(abertas) == 1
    return not abertas - {ctx.caso["parada_id"]}


def _ja_decidido(ctx: Contexto) -> bool:
    """Se alguma ordem final do caso ja decidiu a parada (AGUARDAR nao decide)."""
    return _ultima_decisao(ctx) is not None


def _relogio_depois_do_envio(ctx: Contexto, situacao: str, cobranca: bool, espera_resposta: bool) -> dict:
    """Colunas do relogio a gravar se esta mensagem ao embarcador sair: o primeiro aviso o inicia, a cobranca o faz
    andar, e o prazo de aguardar vencido o recomeca (menos na nota sem pedido, que conta sempre do primeiro).
    So parada tem relogio: nos outros casos ninguem espera no local, e responder uma pergunta nao vira cobranca.
    O primeiro contato sobre a parada inicia o relogio diga a IA o que disser; so depois de uma decisao a mensagem
    que nao espera resposta e apenas informe."""
    caso, aguardar_ate = ctx.caso, ec._ler(ctx.caso["aguardar_ate"])
    if caso["tipo"] != "PARADA":
        return {}
    venceu = aguardar_ate is not None and ctx.agora >= aguardar_ate
    if not caso["primeiro_aviso_em"]:
        if not espera_resposta and _ja_decidido(ctx):
            return {}
        campos = {"relogio": tempos.relogio_do_caso(situacao, *_nivel_do_caso(ctx), _ultima_parada(ctx)),
                  "primeiro_aviso_em": ctx.agora, "situacao": "AGUARDANDO_EMBARCADOR"}
        return {**campos, "aguardar_ate": None} if venceu else campos
    if not cobranca:
        return {}
    campos = {"cobrancas": caso["cobrancas"] + 1, "ultima_cobranca_em": ctx.agora}
    if venceu and caso["relogio"] != "NOTA_SEM_PEDIDO":
        campos |= {"cobrancas": 0, "primeiro_aviso_em": ctx.agora, "aguardar_ate": None}
    return campos


def _e_cobranca(ctx: Contexto) -> bool:
    """Se o proximo envio ao embarcador e a cobranca que o relogio mandou fazer. Com decisao por informar, a
    mensagem e so o informe dela."""
    return ctx.gatilho.startswith(GATILHO_COBRANCA) and not ctx.caso["pendente_informar_embarcador"]


# Codigo de pedido como as pessoas escrevem: "PS-1", "#ps 1", "PS1", "PS-*1*". PE sem espaco: "Recife - PE, 50030".
_TRACO = "\\-\u2010-\u2015\u2212"
_CODIGO_CITADO = re.compile(rf"(?<![^\W_])(?:(PS)[\s.#*_~`{_TRACO}]{{0,3}}|(PE)[{_TRACO}]?)(\d+)"
                            rf"((?:[{_TRACO}][RC]\d{{1,2}})*)", re.IGNORECASE)


def codigos_citados(texto: str) -> list[str]:
    """Todo codigo de pedido escrito no texto, na forma do nucleo ("PS-100-R2"), com qualquer traco."""
    return [f"{ps or pe}-{numero}{re.sub(f'[{_TRACO}]', '-', sufixo)}".upper()
            for ps, pe, numero, sufixo in _CODIGO_CITADO.findall(travas._sem_acento(texto or ""))]


def _pedido_de_outro(ctx: Contexto, texto: str) -> str | None:
    """O primeiro codigo citado que nao e de um remetente do grupo do embarcador (ou que nao existe). O pedido do
    caso passa; em servico agrupado, so se o cadastro nao disser que e de outro remetente."""
    codigos = codigos_citados(texto)
    if not codigos:
        return None
    grupos_embarcadores.garantir_tabela(ctx.conn)
    remetentes = [r["sender_id"] for r in ctx.conn.execute(
        "SELECT sender_id FROM embarcadores_grupos_whatsapp WHERE grupo_id = ?", (ctx.caso["grupo_embarcador_id"],))]
    do_caso = (normalizar_codigo(ctx.caso["codigo"]) or "").split(", ")
    for codigo in codigos:
        if any(consulta.detalhar_pedido(codigo, sender_id=s, conn=ctx.conn) for s in remetentes):
            continue
        cadastro = (consulta.detalhar_pedido(codigo, conn=ctx.conn) or {}).get("pedido") or {}
        if codigo not in do_caso or (len(do_caso) > 1 and cadastro.get("sender_id")):
            return codigo
    return None


def enviar_ao_embarcador(ctx: Contexto, texto: str, situacao: str, espera_resposta: bool = True) -> dict:
    nome, caso = "enviar_ao_embarcador", ctx.caso
    if not caso["grupo_embarcador_id"]:
        return _recusar(ctx, nome, "embarcador sem grupo: o motorista aguarda e a equipe decide; pergunte no Tratativas",
                        texto=texto)
    palavra = travas.palavra_de_cobranca(texto)
    if palavra:
        return _recusar(ctx, nome, f'mensagem ao embarcador nao pode falar em cobranca: tire "{palavra}"', texto=texto)
    de_outro = _pedido_de_outro(ctx, texto)
    if de_outro:
        return _recusar(ctx, nome, f"o pedido {de_outro} nao e deste embarcador", texto=texto)
    if not travas.pode_iniciar_com_embarcador(caso["tipo"], ctx.agora):
        return _recusar(ctx, nome, "fora do horario de falar com o embarcador neste caso (7h as 19h)", texto=texto)
    cobranca = _e_cobranca(ctx)
    campos = _relogio_depois_do_envio(ctx, situacao, cobranca, espera_resposta)   # antes do envio: se der erro, nada saiu
    recusa = _enviar(ctx, nome, caso["grupo_embarcador_id"], texto, **({"cobranca_agendada": True} if cobranca else {}))
    if recusa:
        return recusa
    if cobranca:
        ctx.gatilho = ""   # so o primeiro envio da rodada e a cobranca
    _gravar(ctx, pendente_informar_embarcador=0, **campos)
    if campos:
        novo = casos.obter(ctx.conn, caso["id"])
        passo = tempos.proximo_passo(novo["relogio"], ec._ler(novo["primeiro_aviso_em"]), novo["cobrancas"],
                                     ec._ler(novo["ultima_cobranca_em"]), ec._ler(novo["aguardar_ate"]), ctx.agora)
        _lembrar(ctx, passo["quando"], MOTIVO_RELOGIO)
    return {"ok": True}


def _embarcador_respondeu(caso: dict, eventos: list[dict]) -> bool:
    """Se ha mensagem do embarcador do primeiro aviso para ca. Na nota sem pedido os 21 minutos contam com ou sem
    resposta: sempre False."""
    return bool(caso["primeiro_aviso_em"]) and caso["relogio"] != "NOTA_SEM_PEDIDO" and any(
        e["tipo"] == "MENSAGEM" and e["papel"] == "EMBARCADOR" and e["quando"] >= caso["primeiro_aviso_em"]
        for e in eventos)


def duvida_e_da_equipe(evento: dict) -> bool:
    """Se a possivel resposta (mensagem ou buraco de leitura) seria fala da equipe, e nao do embarcador. No grupo do
    motorista, quem escreve sem ser ele e provavelmente dela."""
    return evento["papel"] == "EQUIPE" or evento["dados"].get("grupo") in ("TRATATIVAS", "MOTORISTA")


def silencio_em_duvida(caso: dict, eventos: list[dict]) -> str | None:
    """Por que o silencio do embarcador nao basta mais para liberar o motorista, ou None. Vale em qualquer relogio,
    inclusive na nota sem pedido. A fala da equipe, vista ou possivel, vale para a vida do caso; a duvida sobre o
    embarcador, so do primeiro aviso para ca (o prazo que ele pediu, vencido, recomeca o relogio)."""
    if not caso["primeiro_aviso_em"]:
        return None
    if any(e["dados"].get("possivel_resposta") and not duvida_e_da_equipe(e)
           and e["quando"] >= caso["primeiro_aviso_em"] for e in eventos):
        return ("pode haver resposta do embarcador que nao foi lida ou nao se sabe de qual pedido e: pergunte de novo "
                "a ele ou passe ao Tratativas")
    return _equipe_falou(eventos)


def _equipe_falou(eventos: list[dict]) -> str | None:
    """A fala da equipe no caso, vista ou possivel, com ou sem relogio."""
    if any(e["tipo"] == "MENSAGEM" and e["papel"] == "EQUIPE" for e in eventos):
        return "a equipe ja falou neste caso: siga a orientacao dela ou pergunte no Tratativas"
    if any(e["dados"].get("possivel_resposta") and duvida_e_da_equipe(e) for e in eventos):
        return ("a equipe pode ter falado deste caso (mensagem de remetente desconhecido, ou grupo que ficou sem ser "
                "lido): pergunte no Tratativas")
    return None


_REGRA_COM_FALA = ("a regra nao passa por cima de quem ja falou: ha fala do embarcador ou da equipe neste caso, ou um "
                   "grupo que nao pode ser lido agora. Use a palavra de quem falou (PALAVRA_EMBARCADOR ou "
                   "ORIENTACAO_EQUIPE, com a citacao) ou pergunte no Tratativas")


def _regra_contra_fala(ctx: Contexto, eventos: list[dict]) -> bool:
    """Se ha fala real (ou a duvida de haver) que a regra atropelaria ao tirar o motorista do local. A fala da
    equipe vale mesmo sem relogio; o grupo sem leitura, so com ele (sem aviso ninguem tinha o que responder)."""
    caso = ctx.caso
    return bool(_embarcador_respondeu(caso, eventos) or silencio_em_duvida(caso, eventos) or _equipe_falou(eventos)
                or caso["relogio"] and not ctx.embarcador_lido)


def _pode_pausar(caso: dict, eventos: list[dict], base: str, citacao: str) -> bool:
    """Se a citacao prova um pedido novo para aguardar: mensagem de quem tem o papel da base, do primeiro aviso para
    ca e registrada (pelo id, nao pela hora) depois da ultima pausa. A mesma mensagem nao pausa duas vezes."""
    papel = travas.PAPEL_DA_CITACAO.get(base)
    ultima_pausa = max((e["id"] for e in eventos if e["dados"].get("pausa")), default=0)
    novos = [e for e in eventos if e["id"] > ultima_pausa and e["quando"] >= (caso["primeiro_aviso_em"] or "")]
    return papel is not None and travas.citacao_confere(citacao, novos, papel)


def dar_ordem_final(ctx: Contexto, ordem: str, base: str, citacao: str, regra: int, minutos: int, texto: str) -> dict:
    nome, caso = "dar_ordem_final", ctx.caso
    decisao = {"ordem": ordem, "base": base, "citacao": citacao, "regra": regra, "minutos": minutos}
    # caso sem relogio ainda nao avisou o embarcador: com PADRAO a recusa diz isso, e nao "relogio desconhecido"
    liberar = tempos.pode_liberar_sem_resposta(
        caso["relogio"] or "PADRAO", ec._ler(caso["primeiro_aviso_em"]), caso["cobrancas"], ctx.agora,
        ultima_cobranca=ec._ler(caso["ultima_cobranca_em"]), aguardar_ate=ec._ler(caso["aguardar_ate"]))
    eventos = casos.eventos(ctx.conn, caso["id"])
    motivo = travas.validar_ordem(ordem, base, citacao=citacao, regra=regra, eventos=eventos, liberar=liberar,
                                  relogio=caso["relogio"], ultima_parada=_ultima_parada(ctx))
    if base == "SEM_RESPOSTA" and _embarcador_respondeu(caso, eventos):
        motivo = ("o embarcador respondeu depois do aviso: use a palavra dele (AGUARDAR ou a ordem que ele deu) ou "
                  "pergunte no Tratativas")
    if base == "SEM_RESPOSTA":
        motivo = silencio_em_duvida(caso, eventos) or motivo
    if base == "SEM_RESPOSTA" and not ctx.embarcador_lido:
        motivo = ("nao da para afirmar que ninguem respondeu: um dos grupos (do embarcador, do motorista ou o "
                  "Tratativas) nao pode ser lido agora. Diga ao motorista para aguardar ou avise o Tratativas")
    if base == "REGRA" and ordem in travas.ORDENS_QUE_LIBERAM and not motivo and _regra_contra_fala(ctx, eventos):
        motivo = _REGRA_COM_FALA
    if ordem == "AGUARDAR" and minutos > MAX_AGUARDAR and not motivo:
        motivo = f"AGUARDAR vale por no maximo {MAX_AGUARDAR} minutos: de um prazo menor e volte a perguntar depois"
    if motivo:
        return _recusar(ctx, nome, motivo, texto=texto, **decisao)
    pausa = ordem == "AGUARDAR" and _pode_pausar(caso, eventos, base, citacao)
    recusa = _enviar_ao_motorista(ctx, nome, texto, **decisao, **({"pausa": True} if pausa else {}))
    if recusa:
        return recusa
    if ordem == "AGUARDAR":
        ate = ctx.agora + timedelta(minutes=minutos if minutos > 0 else MIN_AGUARDAR)
        if pausa:   # sem pedido provado, o relogio segue como estava
            _gravar(ctx, aguardar_ate=ate)
            _lembrar(ctx, ate, MOTIVO_AGUARDAR)
        elif not (caso["relogio"] and caso["primeiro_aviso_em"]) \
                and not casos.tem_lembrete_pendente(ctx.conn, caso["id"], (MOTIVO_AGUARDAR,)):
            _lembrar(ctx, ate, MOTIVO_AGUARDAR)   # sem relogio ninguem voltaria ao caso: um lembrete so, sem pausa
        return {"ok": True}
    # decidido: nao espera mais o embarcador; se o problema continuar, o proximo aviso comeca um relogio novo
    _gravar(ctx, situacao="ABERTO", relogio=None, primeiro_aviso_em=None, cobrancas=0, ultima_cobranca_em=None,
            aguardar_ate=None)
    if ordem == "ENTREGAR_NA_PORTARIA":
        _lembrar(ctx, ctx.agora + timedelta(minutes=MIN_NOME_PORTARIA), MOTIVO_PORTARIA)
    if base != "REGRA":
        return {"ok": True}
    _gravar(ctx, pendente_informar_embarcador=1)
    if caso["grupo_embarcador_id"]:
        return {"ok": True}
    return {"ok": True, "aviso": "embarcador sem grupo: avise o Tratativas para a equipe informar o embarcador"}


# ── Acoes: equipe, lembrete e encerramento ─────────────────────────────────────

def _assistente(ctx: Contexto) -> dict:
    return ctx.config.get("assistente_whatsapp") or {}


def _avisar_tratativas(ctx: Contexto, tipo: str, responsavel: str, texto: str, **dados) -> dict:
    cfg = _assistente(ctx).get("tratativas") or {}
    grupo_id, numero = (str(cfg.get(chave) or "").strip() for chave in ("grupo_id", responsavel.lower()))
    if ctx.envio_real and not (grupo_id and numero):
        motivo = "Tratativas nao configurado"
        casos.registrar_evento(ctx.conn, ctx.caso["id"], "ERRO", ctx.agora, texto=motivo,
                               dados={"ferramenta": "avisar_tratativas"})
        return {"recusado": motivo}
    recusa = _enviar(ctx, "avisar_tratativas", grupo_id, texto, mencao=numero, tipo=tipo, responsavel=responsavel,
                     **dados)
    if recusa:
        return recusa
    if tipo == "PERGUNTAR":
        _gravar(ctx, situacao="AGUARDANDO_EQUIPE")
        # a propria cobranca nao abre outras duas, nem a pergunta nova com cobranca ainda por sair
        if not ctx.gatilho.startswith(MOTIVO_TRATATIVAS) \
                and not casos.tem_lembrete_pendente(ctx.conn, ctx.caso["id"], (MOTIVO_TRATATIVAS,)):
            for minutos in tempos.MIN_COBRANCAS_TRATATIVAS:
                _lembrar(ctx, ctx.agora + timedelta(minutes=minutos), MOTIVO_TRATATIVAS)
    return {"ok": True}


def avisar_tratativas(ctx: Contexto, tipo: str, responsavel: str, texto: str) -> dict:
    resultado = _avisar_tratativas(ctx, tipo, responsavel, texto)
    if "recusado" not in resultado and not ctx.caso["grupo_embarcador_id"]:
        _gravar(ctx, pendente_informar_embarcador=0)   # sem grupo, quem informa o embarcador e a equipe
    return resultado


def abrir_demanda(ctx: Contexto, titulo: str, descricao: str, equipe_id: int, prioridade: str) -> dict:
    """Uma demanda por caso: a segunda devolve a que ja existe (ja_existia = True)."""
    import demandas   # painel_agentes/demandas.py; tardio: puxa o Flask
    nome, pedido = "abrir_demanda", {"titulo": titulo, "descricao": descricao, "equipe_id": equipe_id,
                                     "prioridade": prioridade}
    if equipe_id not in {e["id"] for e in demandas.equipes_ativas(ctx.conn)}:
        return _recusar(ctx, nome, f"equipe {equipe_id} nao existe ou esta inativa", **pedido)
    criada = {}
    if ctx.envio_real:
        try:
            d = demandas.criar_de_sistema(
                ctx.conn, titulo=titulo, equipe_id=equipe_id, origem="assistente_whatsapp",
                origem_ref=f"caso:{ctx.caso['id']}", usuario="assistente", autor="Assistente Fresh Log",
                descricao=descricao, prioridade=prioridade, pedido_codigo=ctx.caso["codigo"])
        except demandas.ErroDemanda as e:   # titulo ou descricao fora do tamanho
            return _recusar(ctx, nome, str(e), **pedido)
        criada = {"demanda_id": d["id"], "ja_existia": d["ja_existia"]}
    _registrar_acao(ctx, nome, titulo, **pedido, **criada)
    return {"ok": True, **criada}


def lembrar_em(ctx: Contexto, minutos: int, motivo: str) -> dict:
    if minutos <= 0:
        return _recusar(ctx, "lembrar_em", "minutos precisa ser maior que zero", minutos=minutos)
    if motivo.strip().startswith(GATILHO_COBRANCA) or motivo.strip() in MOTIVOS_RESERVADOS:
        return _recusar(ctx, "lembrar_em", "motivo reservado da rotina: escreva com outras palavras o que verificar",
                        tentado=motivo)
    _lembrar(ctx, ctx.agora + timedelta(minutes=minutos), motivo)
    _registrar_acao(ctx, "lembrar_em", motivo, minutos=minutos)
    return {"ok": True}


def encerrar_caso(ctx: Contexto, desfecho: str) -> dict:
    if ctx.caso["situacao"] == "ENCERRADO":
        return _recusar(ctx, "encerrar_caso", "o caso ja esta encerrado", desfecho=desfecho)
    if ctx.caso["pendente_informar_embarcador"]:
        return _recusar(ctx, "encerrar_caso", "falta informar o embarcador", desfecho=desfecho)
    _registrar_acao(ctx, "encerrar_caso", desfecho)
    casos.encerrar(ctx.conn, ctx.caso["id"], desfecho, ctx.agora)
    return {"ok": True}


# ── Executar ───────────────────────────────────────────────────────────────────

_FUNCOES = {f.__name__: f for f in (
    consultar_motorista, consultar_rota, consultar_pedido, consultar_ofertas, consultar_despesas, enviar_ao_motorista,
    enviar_ao_embarcador, dar_ordem_final, avisar_tratativas, abrir_demanda, lembrar_em, encerrar_caso)}


def _teto_ja_avisado(eventos: list[dict]) -> bool:
    """Se o Tratativas ja soube deste estouro (mensagem nova de fora zera o teto e comeca outro)."""
    for e in reversed(eventos):
        if travas.mensagem_de_fora(e):
            return False
        if e["dados"].get("teto"):
            return True
    return False


def _recusa_pelo_teto(ctx: Contexto, nome: str) -> dict | None:
    eventos, teto = casos.eventos(ctx.conn, ctx.caso["id"]), _assistente(ctx).get("teto_mensagens_caso") or TETO_MENSAGENS
    if not travas.estourou_teto(eventos, teto):
        return None
    if not _teto_ja_avisado(eventos):
        assunto = " - ".join(t for t in (ctx.caso["codigo"], ctx.caso["assunto"]) if t)
        _avisar_tratativas(ctx, "PERGUNTAR", "ATENDIMENTO" if ctx.caso["tipo"] == "EMBARCADOR" else "LOGISTICA",
                           f"Mandei {teto} mensagens neste caso sem resposta nova e parei. Podem assumir? {assunto}",
                           teto=True)
    return _recusar(ctx, nome, "teto de mensagens do caso atingido: aguarde mensagem nova; a equipe decide")


def _executar(ctx: Contexto, nome: str, entrada: dict) -> dict:
    if nome not in _FUNCOES:
        return _recusar(ctx, nome, "ferramenta desconhecida")
    if ctx.caso["situacao"] == "ENCERRADO" and nome not in _CONSULTAS:
        return _recusar(ctx, nome, "o caso ja esta encerrado")
    if ctx.gatilho.startswith(MOTIVO_ACOMPANHAR) and nome not in _CONSULTAS and nome != "encerrar_caso":
        return _recusar(ctx, nome, "o acompanhamento e em silencio: a equipe ja falou neste caso. So consulte o "
                                   "sistema e, se ja foi resolvido, use encerrar_caso")
    cobranca = nome == "enviar_ao_embarcador" and _e_cobranca(ctx)   # fora do teto
    recusa = _recusa_pelo_teto(ctx, nome) if nome in travas.FERRAMENTAS_DO_TETO and not cobranca else None
    if recusa:
        return recusa
    resultado = _FUNCOES[nome](ctx, **entrada)
    if nome in _CONSULTAS:   # as acoes registram o proprio evento
        if "recusado" in resultado:
            return _recusar(ctx, nome, resultado["recusado"], entrada=entrada)
        casos.registrar_evento(ctx.conn, ctx.caso["id"], "CONSULTA", ctx.agora,
                               dados={"ferramenta": nome, "entrada": entrada, "resultado": resultado})
    return resultado


def executar(ctx: Contexto, nome: str, entrada: dict) -> dict:
    """Roda a ferramenta que a IA pediu, com o caso relido do banco, e deixa o evento no caso. Nao levanta: erro
    vira evento ERRO so com o tipo da excecao. Comita; nao chamar com transacao aberta."""
    ctx.caso = casos.obter(ctx.conn, ctx.caso["id"])
    try:
        return _executar(ctx, nome, entrada)
    except Exception as e:  # noqa: BLE001 - a rodada do agente continua
        ctx.conn.rollback()
        logger.warning("Caso %s: ferramenta %s falhou (%s)", ctx.caso["id"], nome, type(e).__name__)
        casos.registrar_evento(ctx.conn, ctx.caso["id"], "ERRO", ctx.agora, texto=type(e).__name__,
                               dados={"ferramenta": nome})
        return {"recusado": "erro interno"}


# ── Esquemas ───────────────────────────────────────────────────────────────────

def _esquema(nome: str, descricao: str, /, **propriedades) -> dict:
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

_CONSULTAS = {f["name"] for f in CONSULTAS}

_TEXTO = {"type": "string", "description": "Mensagem pronta para enviar, sem assinatura (o programa assina)"}

ACOES = [
    _esquema("enviar_ao_motorista", "Manda uma mensagem no grupo do motorista deste caso.", texto=_TEXTO),
    _esquema("enviar_ao_embarcador",
             "Manda uma mensagem no grupo do embarcador deste caso. Em caso de parada, a primeira sempre "
             "inicia o relógio de cobrança. Nunca pode falar em cobrança, taxa, multa, custo ou valor de reentrega: é recusada.",
             texto=_TEXTO,
             situacao={"type": "string", "enum": list(tempos.SITUACOES),
                       "description": "FILA_DESCARGA = motorista na fila para descarregar; NOTA_SEM_PEDIDO = nota "
                                      "recusada por falta do número do pedido; OUTRA = todo o resto"},
             espera_resposta={"type": "boolean",
                              "description": "true quando o embarcador precisa responder (o programa cobra aos 7 e 14 "
                                             "minutos); false quando a mensagem só informa uma decisão já tomada ou "
                                             "um fato"}),
    _esquema("dar_ordem_final",
             "Manda ao motorista a decisão sobre a parada, com a base dela. Recusada = nada foi enviado e o motivo "
             "volta aqui. Campo que não se aplica: \"\" ou -1.",
             ordem={"type": "string", "enum": list(travas.ORDENS)},
             base={"type": "string", "enum": list(travas.BASES),
                   "description": "PALAVRA_EMBARCADOR e ORIENTACAO_EQUIPE exigem citacao; SEM_RESPOSTA só vale para "
                                  "SEGUIR_SEM_ENTREGAR depois do prazo; REGRA exige o número em regra"},
             citacao={"type": "string", "description": "Oração inteira, copiada da mensagem que autoriza; \"\" se não "
                                                       "se aplica"},
             regra={"type": "integer", "description": "Número da regra que autoriza; -1 se não se aplica"},
             minutos={"type": "integer", "description": f"Só em AGUARDAR: quantos minutos, no máximo {MAX_AGUARDAR}; "
                                                        f"-1 se não foi dito (usa {MIN_AGUARDAR}). A cobrança só espera com citacao de "
                                                        "mensagem nova de quem pediu; sem ela, a mensagem sai e nada é adiado"},
             texto=_TEXTO),
    _esquema("avisar_tratativas",
             "Manda uma mensagem no Tratativas, o grupo interno da equipe, marcando o responsável. INFORMAR conta o "
             "que foi decidido; PERGUNTAR pede uma decisão ou ajuda e deixa o caso esperando a equipe.",
             tipo={"type": "string", "enum": ["INFORMAR", "PERGUNTAR"]},
             responsavel={"type": "string", "enum": ["LOGISTICA", "ATENDIMENTO"],
                          "description": "LOGISTICA: motorista, rota, escala, segurança e dinheiro; ATENDIMENTO: "
                                         "demanda e dúvida de embarcador"},
             texto=_TEXTO),
    _esquema("abrir_demanda",
             "Registra na tela Demandas um trabalho para a equipe operacional. Uma por caso: ja_existia = true quer "
             "dizer que nada novo foi criado.",
             titulo={"type": "string", "description": "De 3 a 120 letras"},
             descricao={"type": "string", "description": "O pedido, o embarcador e o que ele escreveu"},
             equipe_id={"type": "integer", "description": "Id de uma equipe ativa"},
             prioridade={"type": "string", "enum": ["BAIXA", "NORMAL", "ALTA", "URGENTE"]}),
    _esquema("lembrar_em", "Agenda a volta a este caso daqui a alguns minutos.",
             minutos={"type": "integer", "description": "Maior que zero"},
             motivo={"type": "string", "description": "O que verificar na volta"}),
    _esquema("encerrar_caso",
             "Encerra o caso e cancela os lembretes. Recusada enquanto faltar informar o embarcador de uma decisão "
             "tomada por regra.",
             desfecho={"type": "string", "description": "Como terminou, em poucas palavras. Ex.: ENTREGUE_NA_PORTARIA"}),
]

FERRAMENTAS = CONSULTAS + ACOES

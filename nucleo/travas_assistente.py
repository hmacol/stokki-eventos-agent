# -*- coding: utf-8 -*-
"""
travas_assistente.py

As travas do agente do assistente de WhatsApp (spec secao 7): o que o programa confere antes de
uma ferramenta virar envio, mesmo que a IA erre ou seja enganada por um texto. Na duvida, recusa.
Funcoes puras: sem banco, rede nem config. Os eventos sao os de casos_whatsapp.eventos.
"""
import re
import unicodedata
from datetime import datetime

ORDENS = ("SEGUIR_SEM_ENTREGAR", "RETORNAR_COM_MERCADORIA", "ENTREGAR_PARCIAL", "ENTREGAR_NA_PORTARIA",
          "VOLTAR_MAIS_TARDE", "AGUARDAR")
BASES = ("PALAVRA_EMBARCADOR", "SEM_RESPOSTA", "REGRA", "ORIENTACAO_EQUIPE")
REGRAS_QUE_AUTORIZAM = {3: ("ENTREGAR_NA_PORTARIA",), 7: ("VOLTAR_MAIS_TARDE", "SEGUIR_SEM_ENTREGAR")}
MIN_CITACAO = 4
_PAPEL_DA_CITACAO = {"PALAVRA_EMBARCADOR": "EMBARCADOR", "ORIENTACAO_EQUIPE": "EQUIPE"}
# Limite por letra/numero e nao \b: o "_" do italico do WhatsApp esconderia a palavra.
_COBRANCA = re.compile(r"(?<![a-z0-9])(?:cobrancas?|cobrar|cobrad[oa]s?|taxas?|multas?|custos?|"
                       r"valor d[ae] reentrega)(?![a-z0-9])")
_NEGACOES = ("não", "nao", "nunca", "nem", "jamais")
_FERRAMENTAS_DO_TETO = ("enviar_ao_motorista", "enviar_ao_embarcador", "dar_ordem_final")


def _normalizar(texto: str) -> str:
    return " ".join(unicodedata.normalize("NFC", texto or "").lower().split())


def _sem_pontas(texto: str) -> str:
    return re.sub(r"^[\W_]+|[\W_]+$", "", texto)


def palavra_de_cobranca(texto: str) -> str | None:
    """A palavra de cobranca achada (minuscula e sem acento) ou None."""
    sem_acento = "".join(c for c in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(c))
    achado = _COBRANCA.search(_normalizar(sem_acento))
    return achado.group() if achado else None


def _trecho_valido(trecho: str, mensagem: str) -> bool:
    """Alguma ocorrencia em palavra inteira e sem negacao colada antes."""
    for m in re.finditer(rf"(?<![^\W_])(?={re.escape(trecho)}(?![^\W_]))", mensagem):
        antes = re.findall(r"[^\W_]+", mensagem[:m.start()])
        if not antes or antes[-1] not in _NEGACOES:
            return True
    return False


def citacao_confere(citacao: str, eventos: list[dict], papel: str) -> bool:
    """A citacao esta, inteira, dentro de UMA mensagem de quem tem esse papel.
    A checagem e literal e nao entende sentido."""
    trecho = _normalizar(citacao)
    if not _sem_pontas(trecho):
        return False
    curta = sum(c.isalpha() for c in trecho) < MIN_CITACAO
    for e in eventos:
        if e.get("tipo") != "MENSAGEM" or e.get("papel") != papel:
            continue
        mensagem = _normalizar(e.get("texto"))
        if (_sem_pontas(trecho) == _sem_pontas(mensagem)) if curta else _trecho_valido(trecho, mensagem):
            return True
    return False


def validar_ordem(ordem: str, base: str, *, citacao: str, regra: int, eventos: list[dict],
                  liberar: tuple[bool, str]) -> str | None:
    """None = pode; senao o motivo da recusa, que a IA le. `liberar` vem de
    tempos_assistente.pode_liberar_sem_resposta."""
    if ordem not in ORDENS:
        return f"ordem desconhecida: {ordem!r}"
    if base not in BASES:
        return f"base desconhecida: {base!r}"
    if ordem == "AGUARDAR":
        return None
    if base in _PAPEL_DA_CITACAO:
        papel = _PAPEL_DA_CITACAO[base]
        if citacao_confere(citacao, eventos, papel):
            return None
        return f"a citacao nao esta em nenhuma mensagem com papel {papel.lower()} neste caso"
    if base == "SEM_RESPOSTA":
        if ordem != "SEGUIR_SEM_ENTREGAR":
            return "sem resposta so autoriza SEGUIR_SEM_ENTREGAR"
        return None if liberar[0] else f"ainda nao pode liberar sem resposta: {liberar[1]}"
    if ordem in REGRAS_QUE_AUTORIZAM.get(regra, ()):
        return None
    return f"a regra {regra} nao autoriza {ordem}"


def pode_iniciar_com_embarcador(tipo_caso: str, agora: datetime) -> bool:
    """Se o assistente pode puxar assunto com o embarcador agora (responder pode sempre)."""
    if tipo_caso in ("PARADA", "EMBARCADOR"):
        return True
    return tipo_caso == "INTERNO" and 7 <= agora.hour < 19


def estourou_teto(eventos: list[dict], teto: int) -> bool:
    """Mensagens do agente desde a ultima mensagem de fora. Cobranca agendada e aviso ao
    Tratativas nao contam."""
    enviadas = 0
    for e in eventos:
        dados = e.get("dados") or {}
        if e.get("tipo") == "MENSAGEM" and e.get("papel") != "ASSISTENTE":
            enviadas = 0
        elif (e.get("tipo") == "ACAO" and dados.get("ferramenta") in _FERRAMENTAS_DO_TETO
              and not dados.get("cobranca_agendada")):
            enviadas += 1
    return enviadas >= teto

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
from itertools import product

ORDENS = ("SEGUIR_SEM_ENTREGAR", "RETORNAR_COM_MERCADORIA", "ENTREGAR_PARCIAL", "ENTREGAR_NA_PORTARIA",
          "VOLTAR_MAIS_TARDE", "AGUARDAR")
BASES = ("PALAVRA_EMBARCADOR", "SEM_RESPOSTA", "REGRA", "ORIENTACAO_EQUIPE")
REGRAS_QUE_AUTORIZAM = {3: ("ENTREGAR_NA_PORTARIA",), 7: ("VOLTAR_MAIS_TARDE", "SEGUIR_SEM_ENTREGAR")}
# As ordens que tiram o motorista do local: so no texto delas cabe frase de liberacao.
ORDENS_QUE_LIBERAM = ("SEGUIR_SEM_ENTREGAR", "RETORNAR_COM_MERCADORIA", "VOLTAR_MAIS_TARDE")
# Frases (regex, sem acento) que dizem ao motorista que ele pode sair do local; as de volta barram ate na entrega na
# portaria. O imperativo ("^") so quando abre a oracao: "nao siga ainda" e "ja volto" nao sao ordem de sair.
LIBERACOES_DE_VOLTA = ("pode voltar", "pode retornar", "^retorne", "^volte")
LIBERACOES = (*LIBERACOES_DE_VOLTA, "pode seguir", "pode ir", "liberado", "pode prosseguir", "pode sair",
              "pode dar sequencia", r"nao precisa (?:mais )?(?:esperar|aguardar)", "^siga", "^prossiga")
MIN_CITACAO = 4
# Respostas afirmativas que valem sozinhas, e so quando sao a mensagem inteira.
CITACOES_CURTAS = ("s", "ss", "sim", "ok", "pode", "blz")
PAPEL_DA_CITACAO = {"PALAVRA_EMBARCADOR": "EMBARCADOR", "ORIENTACAO_EQUIPE": "EQUIPE"}
# "cobr" seguido de a.../e.../o/ou pega o verbo cobrar e deixa passar cobrir, cobriu e cobertura ("cobre",
# de cobrir, tambem barra: e igual ao de cobrar). So letra vizinha separa palavra: "taxa50" barra.
_COBRANCA = re.compile(r"(?<![a-z])(?:cobr(?:[ae][a-z]*|o|ou)|taxas?|multas?|custos?|"
                       r"valor d[aeo]s? reentregas?)(?![a-z])")
_MARCAS = "*_~`"   # negrito, italico, riscado e codigo do WhatsApp
# Cada marca apagada ("mul~ta") ou trocada por espaco ("taxa_extra"), em todas as combinacoes.
_VARIANTES = [str.maketrans(dict(zip(_MARCAS, troca))) for troca in product(("", " "), repeat=len(_MARCAS))]
# Relogios do caso (tempos_assistente) em que a regra 7 (local fechado) ainda se aplica.
_RELOGIOS_DA_REGRA_7 = (None, "PADRAO")
_ULTIMA_PARADA = "e a ultima parada: seguir seria voltar com a mercadoria, quem decide e a equipe"
_NEGACOES = ("nao", "n", "nn", "naum", "nunca", "nem", "jamais", "nenhum", "nenhuma", "ninguem")
_PALAVRA = re.compile(r"[^\W_]+")
# Ponto, virgula e dois-pontos dentro de numero ("1.234", "1,5", "14:30") nao fecham a oracao.
_FRONTEIRA = re.compile(r"[;!?\n]|[.,:](?!\d)")
# Ate o fim da frase (virgula e dois-pontos nao fecham), com toda a pontuacao que a fecha: "pode voltar, ne?" e
# "pode seguir: nao?" sao pergunta.
_RESTO_DA_FRASE = re.compile(r"(?:[^.;!?\n]|\.(?=\d))*[\W_]*")
# Interrogacao larga, dupla, com exclamacao, em emoji e arabe: todas viram "?".
_INTERROGACOES = str.maketrans(dict.fromkeys("\uff1f\u2047\u2048\u2049\u2753\u2754\u061f", "?"))
FERRAMENTAS_DO_TETO = ("enviar_ao_motorista", "enviar_ao_embarcador", "dar_ordem_final")
# Fim de oracao para a frase de liberacao; "sem problema" e "nao tem problema" tambem cortam: nao negam o que vem depois.
_CORTE = re.compile(r"[.,;:!?\n\u2013\u2014]|\b(?:nao\s+(?:tem|ha)|sem)\s+(?:nenhum\s+)?problemas?\b")
# O que, colado antes da frase, a deixa em suspenso: "se voce ja pode ir", "se esta liberado", "assim que for liberado".
# "considere-se liberado" nao e esse "se".
_EM_SUSPENSO = re.compile(r"(?<![\w-])(?:se(?: voces?| ele)?(?: ja)?(?: esta| ta| estao)?|"
                          r"(?:assim que|quando)(?: voce)?(?: for| estiver)?) $")
_HIPOTESE = re.compile(r"\b(?:ser|estar|ficar|for|estiver|seja|esteja)(?: voce| ele)? $")   # "ate ser liberado"
# A marca do WhatsApp some ("pode *seguir*") ou separa palavras ("pode_seguir").
_SEM_MARCAS = (str.maketrans("", "", _MARCAS), str.maketrans(_MARCAS, " " * len(_MARCAS)))


def _minusculo(texto: str) -> str:
    """Minusculo, com acento composto e toda interrogacao como "?"; mantem espacos e quebras de linha."""
    return unicodedata.normalize("NFC", texto or "").lower().translate(_INTERROGACOES)


def _normalizar(texto: str) -> str:
    return " ".join(_minusculo(texto).split())


def _sem_pontas(texto: str) -> str:
    return re.sub(r"^[\W_]+|[\W_]+$", "", texto)


def _sem_acento(texto: str) -> str:
    """Sem acento e sem caractere invisivel."""
    return "".join(c for c in unicodedata.normalize("NFKD", texto)
                   if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")


def _simples(texto: str) -> str:
    """Sem acento, minusculo e com um espaco so entre as palavras."""
    return " ".join(_sem_acento(texto or "").lower().split())


def _leituras(texto: str) -> set[str]:
    """O texto como quem recebe pode le-lo, sem acento e minusculo: sem as marcas do WhatsApp (apagadas ou trocadas
    por espaco) e com a quebra de linha fechando a oracao ou so separando palavras."""
    limpo = _sem_acento(texto or "").lower()
    sem_marcas = [limpo.translate(marcas) for marcas in _SEM_MARCAS]
    return {*sem_marcas, *(" ".join(leitura.split()) for leitura in sem_marcas)}


def diz_que_pode(texto: str, *frases: str) -> bool:
    """Se o texto traz uma dessas frases (regex; vale o plural, e "podem" e "pode") sem negacao nas tres palavras
    anteriores da mesma oracao e sem ficar em suspenso: "nao pode ir" e "vejo se voce pode ir" nao dizem; "nao tem
    problema, pode ir" diz. Basta uma das leituras do texto dizer."""
    for leitura in _leituras(texto):
        for oracao in _CORTE.split(leitura):
            oracao = re.sub(r"\bpodem\b", "pode", _sem_pontas(" ".join(oracao.split())))
            for frase in frases:
                for achado in re.finditer(rf"(?<!\w){frase}s?(?!\w)", oracao):
                    antes = oracao[:achado.start()]
                    if not ({"nao", "nem", "sem", "nunca"} & set(re.findall(r"\w+", antes)[-3:])
                            or _EM_SUSPENSO.search(antes) or frase == "liberado" and _HIPOTESE.search(antes)):
                        return True
    return False


def frase_de_liberacao(texto: str) -> bool:
    """Se o texto diz ao motorista que ele pode sair do local. Na duvida, diz: quem chama recusa com o motivo."""
    return diz_que_pode(texto, *LIBERACOES)


def palavra_de_cobranca(texto: str) -> str | None:
    """A palavra de cobranca achada (minuscula e sem acento) ou None."""
    limpo = _sem_acento(texto or "")
    for variante in _VARIANTES:
        achado = _COBRANCA.search(_normalizar(limpo.translate(variante)))
        if achado:
            return achado.group()
    return None


def _palavras(texto: str) -> set[str]:
    return set(_PALAVRA.findall(_sem_acento(texto)))


def _nega_logo_depois(resto_da_frase: str) -> bool:
    """A oracao seguinte ao trecho e so negacao: "pode voltar, nao". Com outra palavra ("nao tem problema") nao."""
    seguintes = [p for p in map(_palavras, resto_da_frase.split(",")) if p]
    return bool(seguintes) and seguintes[0] <= set(_NEGACOES)


def _cobre_oracoes_inteiras(trecho: str, mensagem: str) -> bool:
    """Alguma ocorrencia do trecho sem palavra sobrando entre ele e as fronteiras de oracao em volta, sem "?"
    nele nem no resto da frase em que ele termina, e sem negacao solta logo depois."""
    fronteiras = [m.start() for m in _FRONTEIRA.finditer(mensagem)]
    padrao = r"\s+".join(map(re.escape, trecho.split()))
    for m in re.finditer(rf"(?=({padrao}))", mensagem):
        ini, fim = m.span(1)
        abre = max((f + 1 for f in fronteiras if f < ini), default=0)
        fecha = min((f for f in fronteiras if f >= fim), default=len(mensagem))
        sobra = mensagem[abre:ini] + mensagem[fim:fecha]
        resto = _RESTO_DA_FRASE.match(mensagem, fim).group()
        if not _PALAVRA.search(sobra) and "?" not in m.group(1) + resto and not _nega_logo_depois(resto):
            return True
    return False


def citacao_confere(citacao: str, eventos: list[dict], papel: str) -> bool:
    """A citacao cobre oracoes inteiras (de pontuacao a pontuacao) de UMA mensagem de quem tem esse papel,
    sem negacao em nenhuma e sem nenhuma em frase de pergunta, nem negacao solta logo depois ("pode voltar, nao").
    Curta ("ok") so vale se for a mensagem inteira.
    A checagem e literal e nao entende sentido."""
    trecho = _sem_pontas(_normalizar(citacao))
    if not trecho or _palavras(trecho) & set(_NEGACOES):
        return False
    curta = trecho in CITACOES_CURTAS
    if not curta and sum(c.isalpha() for c in trecho) < MIN_CITACAO:
        return False
    for e in eventos:
        if e.get("tipo") != "MENSAGEM" or e.get("papel") != papel:
            continue
        dados = e.get("dados") or {}
        if dados.get("varios_casos") or dados.get("possivel_resposta"):   # nao se sabe se a fala e deste caso
            continue
        # sem colapsar espacos: a quebra de linha fecha a oracao.
        mensagem = _minusculo(e.get("texto"))
        if curta:
            confere = trecho == _sem_pontas(mensagem) and "?" not in mensagem
        else:
            confere = _cobre_oracoes_inteiras(trecho, mensagem)
        if confere:
            return True
    return False


def validar_ordem(ordem: str, base: str, *, citacao: str, regra: int, eventos: list[dict],
                  liberar: tuple[bool, str], relogio: str | None, ultima_parada: bool) -> str | None:
    """None = pode; senao o motivo da recusa, que a IA le. `liberar` vem de
    tempos_assistente.pode_liberar_sem_resposta; `relogio` e o gravado no caso (None = embarcador ainda
    nao avisado) e `ultima_parada` diz se e a ultima em aberto da rota agora."""
    if ordem not in ORDENS:
        return f"ordem desconhecida: {ordem!r}"
    if base not in BASES:
        return f"base desconhecida: {base!r}"
    if ordem == "AGUARDAR":
        return None
    if base in PAPEL_DA_CITACAO:
        papel = PAPEL_DA_CITACAO[base]
        if citacao_confere(citacao, eventos, papel):
            return None
        return (f"a citacao nao confere com nenhuma mensagem com papel {papel.lower()} neste caso: cite so a oracao "
                "que autoriza, inteira, de pontuacao a pontuacao, sem negacao e sem ser pergunta")
    if base == "SEM_RESPOSTA":
        if ordem != "SEGUIR_SEM_ENTREGAR":
            return "sem resposta so autoriza SEGUIR_SEM_ENTREGAR"
        # nota sem pedido: passado o prazo vira reentrega (regra 8), mesmo na ultima parada.
        if ultima_parada and relogio != "NOTA_SEM_PEDIDO":
            return _ULTIMA_PARADA
        return None if liberar[0] else f"ainda nao pode liberar sem resposta: {liberar[1]}"
    if ordem not in REGRAS_QUE_AUTORIZAM.get(regra, ()):
        return f"a regra {regra} nao autoriza {ordem}"
    if regra == 7:   # as duas ordens dela tiram o motorista do local
        if ultima_parada:
            return _ULTIMA_PARADA
        if relogio not in _RELOGIOS_DA_REGRA_7:
            return f"o caso e de fila, nota ou ultima parada ({relogio}): a regra do local fechado nao se aplica"
    return None


def pode_iniciar_com_embarcador(tipo_caso: str, agora: datetime) -> bool:
    """Se o assistente pode puxar assunto com o embarcador agora (responder pode sempre)."""
    if tipo_caso in ("PARADA", "EMBARCADOR"):
        return True
    return tipo_caso == "INTERNO" and 7 <= agora.hour < 19


def mensagem_de_fora(evento: dict) -> bool:
    """Mensagem de gente que e certamente deste caso: a marcada (pode ser de outro pedido) nao conta."""
    dados = evento.get("dados") or {}
    return (evento.get("tipo") == "MENSAGEM" and evento.get("papel") != "ASSISTENTE"
            and not (dados.get("possivel_resposta") or dados.get("varios_casos")))


def estourou_teto(eventos: list[dict], teto: int) -> bool:
    """Mensagens do agente desde a ultima mensagem de fora. Cobranca agendada e aviso ao
    Tratativas nao contam."""
    enviadas = 0
    for e in eventos:
        dados = e.get("dados") or {}
        if mensagem_de_fora(e):
            enviadas = 0
        elif (e.get("tipo") == "ACAO" and dados.get("ferramenta") in FERRAMENTAS_DO_TETO
              and not dados.get("cobranca_agendada")):
            enviadas += 1
    return enviadas >= teto

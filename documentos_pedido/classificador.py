# -*- coding: utf-8 -*-
"""
classificador.py

Classifica um PDF em um dos tipos: Nota Fiscal, Boleto, Carta de
Correção, Agendamento, ou Outro -- pedido do Hugo, 05/08.

Duas fontes de sinal, combinadas (nome do arquivo é mais confiável
quando bate, texto do PDF é o fallback/reforço):
  1. Palavras-chave no NOME do arquivo (mais rápido, não precisa abrir
     o PDF)
  2. Palavras-chave no TEXTO do PDF (via pdfplumber -- mesma
     biblioteca usada no agente de documentos anterior)

IMPORTANTE (lição do agente anterior): Carta de Correção tem que ser
checada ANTES de Nota Fiscal -- o texto de uma CC menciona "nota
fiscal" o tempo todo (é uma correção DE uma nota fiscal), então
checar NF primeiro classificaria toda CC como NF por engano.
"""
import re
from pathlib import Path

# Ordem importa -- do mais específico pro mais genérico. CC antes de NF
# (ver docstring). Cada tipo: (nome_display, padrões de nome de
# arquivo, padrões de texto do PDF).
TIPOS_DOCUMENTO = [
    ("Carta de Correção", [r"carta.*corre[cç][aã]o", r"\bcc-?e\b", r"correcao"],
     [r"carta de corre[cç][aã]o", r"cc-?e\s*n[uú]mero", r"corre[cç][aã]o de nota fiscal"]),
    # Antes de Boleto de propósito: o "Pedido de Venda" do sistema do
    # De Tommaso (visto em e-mail real de 11/08) menciona vencimento/
    # duplicatas e era classificado como Boleto por engano. Só casa a
    # forma com letras ESPAÇADAS do cabeçalho do relatório deles
    # ("P E D I D O  D E  V E N D A") -- a frase normal "pedido de
    # venda" pode aparecer em dados adicionais de DANFE legítima.
    ("Pedido de Venda", [r"pedido\s*de\s*venda"],
     [r"p\s+e\s+d\s+i\s+d\s+o\s+d\s+e\s+v\s+e\s+n\s+d\s+a"]),
    # "vencimento" sozinho saiu em 05/10: toda DANFE faturada tem
    # "Venc." no quadro FATURA/DUPLICATA, e Boleto vem antes de Nota
    # Fiscal nesta lista -- a DANFE da NUU ("NFS SP.pdf") virava boleto.
    # Ficam só marcas que DANFE não tem.
    ("Boleto", [r"boleto", r"\bbolet[oa]\b"],
     [r"linha digit[aá]vel", r"c[oó]digo de barras", r"boleto banc[aá]rio",
      r"local de pagamento", r"recibo do pagador", r"nosso n[uú]mero"]),
    ("Agendamento", [r"agendamento", r"\bagenda\b"],
     [r"data de agendamento", r"hor[aá]rio de entrega agendad", r"confirma[cç][aã]o de agendamento"]),
    ("Nota Fiscal", [r"\bnf-?e?\b", r"nota.*fiscal", r"\bdanfe\b"],
     [r"danfe", r"nota fiscal eletr[oô]nica", r"chave de acesso"]),
]


def _texto_do_pdf(caminho_pdf: Path, max_paginas: int | None = 2) -> str:
    """Extrai texto das primeiras páginas do PDF (o suficiente pra
    classificar -- não precisa ler o documento inteiro; max_paginas=None
    lê todas). Retorna
    string vazia se falhar (PDF corrompido, escaneado sem OCR, etc)
    -- nesse caso a classificação cai só no nome do arquivo."""
    try:
        import pdfplumber
        with pdfplumber.open(caminho_pdf) as pdf:
            paginas = pdf.pages[:max_paginas]
            return "\n".join(p.extract_text() or "" for p in paginas)
    except Exception:
        return ""


def _so_nota_fiscal(caminho_pdf: Path, sinais: list[tuple]) -> bool:
    """Texto de DANFE nas primeiras páginas e nenhuma marca de boleto no
    PDF inteiro."""
    if not any(bate_texto for tipo_nome, _, bate_texto in sinais if tipo_nome == "Nota Fiscal"):
        return False
    texto = _texto_do_pdf(caminho_pdf, max_paginas=None).lower()
    padroes_boleto = next(p_texto for tipo_nome, _, p_texto in TIPOS_DOCUMENTO if tipo_nome == "Boleto")
    return not any(re.search(p, texto) for p in padroes_boleto)


def classificar_documento(caminho_pdf: Path) -> dict:
    """
    Retorna {"tipo": nome_display ou "Outro", "confianca": "alta"/"media"/"baixa",
    "sinal": "nome_arquivo"/"texto_pdf"/"nenhum"}.

    "alta": bateu tanto no nome do arquivo quanto no texto.
    "media": bateu só num dos dois.
    "baixa"/"Outro": não bateu em nada -- não é NF/Boleto/CC/Agendamento
    reconhecível, mas ainda é salvo (categoria "Outro", pedido do
    Hugo: "qualquer outro documento disponível").
    """
    # "_" -> " ": sem isso, \b não separa "_danfe" de um sufixo (ex:
    # "PS-27776_DANFE.pdf") -- "_" conta como caractere de palavra pro
    # regex, então não existe fronteira de \b ali. Não mexe em "-" porque
    # alguns padrões (ex: r"\bnf-?e?\b") esperam o hífen literal.
    nome_normalizado = caminho_pdf.name.lower().replace("_", " ")
    texto = _texto_do_pdf(caminho_pdf).lower()

    sinais = [
        (tipo_nome,
         any(re.search(p, nome_normalizado) for p in padroes_nome),
         any(re.search(p, texto) for p in padroes_texto) if texto else False)
        for tipo_nome, padroes_nome, padroes_texto in TIPOS_DOCUMENTO
    ]

    # Nome do arquivo é o sinal mais confiável (ver docstring) -- varre
    # TODOS os tipos por nome (respeitando a ordem específico->genérico
    # de TIPOS_DOCUMENTO) antes de cair pro texto. Sem isso, um tipo
    # mais genérico da lista podia vencer só por bater no texto antes
    # de um tipo mais específico, com nome inequívoco, ser considerado.
    for tipo_nome, bate_nome, bate_texto in sinais:
        if bate_nome and bate_texto:
            return {"tipo": tipo_nome, "confianca": "alta", "sinal": "nome_arquivo+texto_pdf"}
    for tipo_nome, bate_nome, _ in sinais:
        if bate_nome:
            # 08/12: o PDF "DANFEs_Boletos_<data>" da Vida Veg vira um pedaço
            # por nota (nota + boleto dela). Cliente sem boleto = pedaço só
            # com a nota, e o "Boletos" do nome fazia dele um boleto sem
            # dado nenhum, preso na revisão manual. Só troca se o PDF
            # INTEIRO não tem marca de boleto (o boleto pode estar na 3ª página).
            if tipo_nome == "Boleto" and _so_nota_fiscal(caminho_pdf, sinais):
                return {"tipo": "Nota Fiscal", "confianca": "media", "sinal": "texto_pdf"}
            return {"tipo": tipo_nome, "confianca": "media", "sinal": "nome_arquivo"}
    for tipo_nome, _, bate_texto in sinais:
        if bate_texto:
            return {"tipo": tipo_nome, "confianca": "media", "sinal": "texto_pdf"}

    return {"tipo": "Outro", "confianca": "baixa", "sinal": "nenhum"}

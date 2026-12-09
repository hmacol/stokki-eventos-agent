# -*- coding: utf-8 -*-
"""
processar_documentos.py

Orquestrador do agente de documentos por pedido -- pedido do Hugo,
05/08 e 10/08: trata Nota Fiscal, Boleto, Carta de Correção,
Agendamento e qualquer outro documento disponível, buscando por
E-MAIL e por STOKKI, classificando, casando com o pedido certo
(PS-XXXXX), e enviando pro Google Cloud Storage.

Fluxo:
  1. Busca PDFs novos por e-mail (busca ampla, últimos N dias)
  2. Busca documentos na Stokki (por enquanto, Fase 1: só o DANFE,
     gerado a partir do XML da NF-e -- ver stokki_documentos.py). Lista
     de pedidos: --pedidos PS-1,PS-2 pra testar manualmente, ou
     auto-descoberta (padrão) seguindo a mesma regra de prioridade da
     subida pro VUUPT -- ver selecionar_pedidos.py.
  3. Pra cada PDF (de qualquer origem): calcula hash, pula se já
     processado, classifica o tipo, casa com um pedido, envia pro GCS
  4. Documento que não casa com nenhum pedido -- fica marcado como
     REVISAO_MANUAL (fingerprint_documentos.py), não trava o resto

MODOS (10/09, pedido do Hugo -- "deixar os documentos estocados
durante o dia em vez de baixar tudo só no fim do dia"):
  - COMPLETO (padrão, sequências das 18h/22h/04h): e-mail + todos os
    pedidos em aberto na Stokki + e-mail de embarcadores + retentativa
    de REVISAO_MANUAL. 14-25 min.
  - INCREMENTAL (--incremental, timer de 2 em 2 h em dia útil): e-mail
    + só os pedidos em aberto que AINDA NÃO TÊM Nota Fiscal no banco
    (embarcador sem NF / DANFE só por e-mail ficam de fora) + e-mail de
    embarcadores. Sem retentativa. Segura a trava cooperativa da Stokki
    (stokki/sessao_uso.py) enquanto navega. Notifica só se der erro.
  - ESCOPADO (pedidos_stokki=[...]: documentação automática da rota e
    botão "Imprimir rota" do planejamento): SÓ a etapa da Stokki pros
    pedidos informados -- e-mail e retentativa são trabalho das rodadas
    completa/incremental, e a retentativa sozinha custava ~3 min por
    rota (94 documentos presos re-tentados a cada chamada).

COMO USAR:
    py -3.11 processar_documentos.py --modo-teste
    py -3.11 processar_documentos.py --incremental
    py -3.11 processar_documentos.py --modo-teste --pedidos PS-35471,PS-35472
"""
import argparse
import logging
import re
import sys
import time
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

(Path(__file__).parent / "dados").mkdir(parents=True, exist_ok=True)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(Path(__file__).parent / "dados" / "processar_documentos.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("processar_documentos")

import yaml

from vuupt_client import VuuptClient
from notificar_execucao_agente import notificar_execucao

from classificador import classificar_documento
from matcher import (casar_documento_com_pedido, extrair_nf_da_danfe,
                     extrair_numero_e_cnpj_pedido_venda, IndexadorNF,
                     extrair_codigo_pedido)
from boleto_parser import extrair_metadados_boleto
from regras_documentos import cobranca_da_danfe
from fingerprint_documentos import (calcular_hash, ja_processado, marcar_processado,
                                    pedidos_nf_pendentes, atualizar_nf_pedido,
                                    listar_pendentes_revisao, pedidos_com_documento_enviado,
                                    ja_em_revisao, marcar_substituido, pedido_de_retirada_da_nf)
import email_documentos
from email_documentos import buscar_pdfs_por_email
from localizar_arquivos import resolver_arquivo_local
import storage_gcs


def _carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _extrair_texto_pdf_completo(caminho_pdf: Path) -> str:
    """Texto completo do PDF (não só as 2 primeiras páginas do
    classificador) -- usado pro matcher tentar achar CNPJ em qualquer
    lugar do documento."""
    try:
        import pdfplumber
        with pdfplumber.open(caminho_pdf) as pdf:
            return "\n".join(p.extract_text() or "" for p in pdf.pages)
    except Exception:
        return ""


# DANFE renderizada do XML PLACEHOLDER da Stokki (ver docstring de
# stokki_documentos.py): chave de acesso começando em 99 (cUF
# inexistente) -- no texto da DANFE vem em grupos de 4 ("CHAVE DE ACESSO
# 9908 2623 ..."). gerar_danfes() já não gera essa DANFE; a trava aqui
# vale pra qualquer outra porta de entrada (DANFE subida à mão na aba
# Documentos, e-mail, cache local antigo em retentar_revisao_manual).
_RE_CHAVE_PLACEHOLDER_DANFE = re.compile(r"CHAVE\s+DE\s+ACESSO\s*99\d{2}\s?\d{4}", re.IGNORECASE)


def _motivo_danfe_placeholder(texto_danfe: str) -> str | None:
    if _RE_CHAVE_PLACEHOLDER_DANFE.search(texto_danfe or ""):
        return ("DANFE gerada do XML placeholder da Stokki (chave de acesso 99..., valor R$ 0,00): "
                "o cliente não subiu a NF-e real no pedido. Não é Nota Fiscal -- conferir se o "
                "XML real está anexado na aba Documentos ou pedir ao embarcador.")
    return None


def _validar_danfe_do_stokki(vuupt, codigo_pedido: str, numero_nf: str | None,
                             cnpj_destinatario: str | None) -> str | None:
    """
    XML errado anexado no pedido da Stokki gera uma DANFE de OUTRA
    entrega -- caso real PS-36413, 12/08: o pedido da NF 35888 (TORRE DI
    PIZZA) estava com o XML da NF 35889 (NOR-IMPORT) anexado. A DANFE
    errada envenenava o índice NF->pedido (o boleto certo não casava
    mais) e ia impressa no romaneio.

    Antes de confiar na DANFE vinda da Stokki, confere contra o serviço
    do VUUPT:
      - referência do título ("#PS-36413 - 035888 / ...") toda numérica
        (3-9 dígitos; era só 6, mas a MARCHEF usa 4 -- ref 7076 escapava
        da checagem, caso real 12/08) batendo com a NF -> ok (nesses
        embarcadores a referência É o nº da NF);
      - referência diferente mas destinatário da DANFE == contato do
        serviço -> ok (referência pode ser outro número, ex. pedido de
        venda: PS-36419 ref 040087 / NF 35147);
      - referência diferente E destinatário diferente -> suspeito
        demais: devolve o motivo pra mandar pra REVISAO_MANUAL.
    Retorna None quando está ok ou quando não dá pra verificar.
    """
    if not numero_nf or not str(numero_nf).strip().isdigit():
        return None
    try:
        servico = vuupt.buscar_servico_por_code(codigo_pedido)
    except Exception as e:
        logger.warning(f"  Falha ao buscar serviço {codigo_pedido} pra validar DANFE: {e}")
        return None
    if not servico:
        return None

    titulo = (servico.get("title") or "").strip()
    referencia = re.sub(rf"^#?{re.escape(codigo_pedido)}\s*-\s*", "", titulo).split("/")[0].strip()
    if not re.fullmatch(r"\d{3,9}", referencia):
        return None
    if int(referencia) == int(numero_nf):
        return None

    digitos_danfe = re.sub(r"\D", "", cnpj_destinatario or "")
    code_cliente = ""
    if servico.get("customer_id"):
        cust = vuupt.buscar_customer_por_id(servico["customer_id"]) or {}
        code_cliente = re.sub(r"\D", "", (cust.get("customer") or cust).get("code") or "")
    if not (digitos_danfe and code_cliente):
        # Sem os DOIS CNPJs não dá pra afirmar que o XML é de outra
        # entrega -- referência divergente sozinha é normal (pedido de
        # venda como referência: PS-36419 ref 040087 / NF 35147, cuja
        # DANFE nem tem o CNPJ do destinatário extraível). Não acusa.
        return None
    if digitos_danfe == code_cliente:
        return None

    return (f"DANFE gerada do XML anexado na Stokki é da NF {numero_nf}, mas a referência do "
            f"pedido é {referencia} e o destinatário da DANFE ({cnpj_destinatario or '?'}) não é "
            f"o contato do serviço no VUUPT ({code_cliente or '?'}) -- provável XML errado "
            f"anexado no pedido. Conferir na Stokki qual NF pertence a esse pedido.")


def _registrar_revisao(hash_conteudo: str, origem: str, nome_arquivo: str, tipo: str | None,
                       codigo_pedido: str | None, motivo: str, modo_teste: bool, **extras) -> None:
    """Grava REVISAO_MANUAL, sem duplicar a mesma revisão do mesmo
    pedido (ver fingerprint_documentos.ja_em_revisao)."""
    if modo_teste:
        return
    if codigo_pedido and ja_em_revisao(codigo_pedido, tipo, extras.get("numero_nf"), motivo, nome_arquivo):
        logger.info(f"  {nome_arquivo}: mesma revisão já registrada pra {codigo_pedido} -- não duplica.")
        return
    marcar_processado(hash_conteudo, origem, nome_arquivo, tipo, codigo_pedido,
                      "REVISAO_MANUAL", motivo=motivo, **extras)


def _processar_um_documento(item: dict, vuupt, config: dict, modo_teste: bool,
                            tipos_permitidos: set[str] | None, indexador_nf: IndexadorNF | None,
                            hash_conteudo: str) -> str:
    caminho = item["caminho_local"]
    nome_arquivo = item["nome_arquivo"]
    assunto_email = item.get("assunto_email")

    classificacao = classificar_documento(caminho)
    if tipos_permitidos is not None and classificacao["tipo"] not in tipos_permitidos:
        logger.info(f"  {nome_arquivo}: classificado como '{classificacao['tipo']}', "
                   f"fora do escopo atual ({tipos_permitidos}) -- ignorado.")
        return "FORA_DE_ESCOPO"

    texto_completo = _extrair_texto_pdf_completo(caminho)

    # Metadados específicos por tipo: NF da DANFE alimenta o índice,
    # metadados do boleto habilitam o casamento por NF (regras 2/3)
    numero_nf = cnpj_contraparte = None
    cobranca = None
    numero_parcela = total_parcelas = None
    metadados_boleto = None
    if classificacao["tipo"] == "Nota Fiscal":
        numero_nf, cnpj_contraparte = extrair_nf_da_danfe(texto_completo)
        cobranca = cobranca_da_danfe(texto_completo)
        motivo_placeholder = _motivo_danfe_placeholder(texto_completo)
        if motivo_placeholder:
            logger.warning(f"  {nome_arquivo}: {motivo_placeholder}")
            _registrar_revisao(hash_conteudo, "email" if assunto_email is not None else "stokki",
                               nome_arquivo, classificacao["tipo"], extrair_codigo_pedido(nome_arquivo),
                               motivo_placeholder, modo_teste, numero_nf=numero_nf)
            return "REVISAO_MANUAL"
    elif classificacao["tipo"] == "Pedido de Venda":
        numero_nf, cnpj_contraparte = extrair_numero_e_cnpj_pedido_venda(texto_completo)
    elif classificacao["tipo"] == "Boleto":
        metadados_boleto = extrair_metadados_boleto(caminho, texto_pdf=texto_completo)
        numero_nf = metadados_boleto["numero_nf"]
        cnpj_contraparte = metadados_boleto["cnpj_pagador"]
        numero_parcela = metadados_boleto["parcela_atual"]
        total_parcelas = metadados_boleto["total_parcelas"]

    correspondencia = casar_documento_com_pedido(nome_arquivo, assunto_email, texto_completo, vuupt,
                                                 tipo_documento=classificacao["tipo"],
                                                 metadados_boleto=metadados_boleto,
                                                 indexador_nf=indexador_nf)

    codigo_pedido = correspondencia["codigo_pedido"]
    origem = "email" if assunto_email is not None else "stokki"

    if not codigo_pedido:
        # 08/12 (Hugo): documento de pedido de retirada não é anexado nem
        # fica na revisão manual (a retirada não tem serviço na Vuupt).
        retirada = pedido_de_retirada_da_nf(numero_nf, texto_completo)
        if retirada:
            motivo = (f"Documento de pedido de retirada: a NF {numero_nf} é a referência do "
                      f"{retirada['codigo']} na Stokki ({retirada['transportadora']}). "
                      f"Retirada não recebe documento.")
            logger.info(f"  {nome_arquivo}: {motivo}")
            if not modo_teste:
                marcar_processado(hash_conteudo, origem, nome_arquivo, classificacao["tipo"], None,
                                  "DESCARTADO", motivo=motivo, numero_nf=numero_nf,
                                  numero_parcela=numero_parcela, total_parcelas=total_parcelas,
                                  cnpj_contraparte=cnpj_contraparte)
            return "DESCARTADO"
        logger.warning(f"  {nome_arquivo}: não casou com nenhum pedido -- {correspondencia['motivo_falha']}")
        _registrar_revisao(hash_conteudo, origem, nome_arquivo, classificacao["tipo"], None,
                           correspondencia["motivo_falha"], modo_teste,
                           numero_nf=numero_nf, numero_parcela=numero_parcela,
                           total_parcelas=total_parcelas, cnpj_contraparte=cnpj_contraparte)
        return "REVISAO_MANUAL"

    # DANFE da Stokki casada pelo nome do arquivo (PS-XXXXX_...): a
    # associação veio do próprio pedido na Stokki, mas o XML anexado lá
    # pode ser de OUTRA entrega -- valida antes de indexar/enviar.
    if (classificacao["tipo"] == "Nota Fiscal" and assunto_email is None
            and correspondencia["metodo"] == "nome_arquivo"):
        motivo_suspeita = _validar_danfe_do_stokki(vuupt, codigo_pedido, numero_nf, cnpj_contraparte)
        if motivo_suspeita:
            logger.warning(f"  {nome_arquivo}: {motivo_suspeita}")
            _registrar_revisao(hash_conteudo, origem, nome_arquivo, classificacao["tipo"], codigo_pedido,
                               motivo_suspeita, modo_teste,
                               numero_nf=numero_nf, cnpj_contraparte=cnpj_contraparte)
            return "REVISAO_MANUAL"

    info_parcela = (f", parcela {numero_parcela}/{total_parcelas or '?'}"
                    if numero_parcela is not None else "")
    info_nf = f", NF {numero_nf}" if numero_nf else ""
    logger.info(f"  {nome_arquivo}: classificado como '{classificacao['tipo']}' "
               f"(confiança {classificacao['confianca']}), casado com {codigo_pedido} "
               f"(método: {correspondencia['metodo']}{info_nf}{info_parcela})")

    # DANFE casada alimenta o índice NF->pedido da execução atual --
    # os boletos da etapa de e-mail (que roda depois) já enxergam
    if indexador_nf is not None and classificacao["tipo"] == "Nota Fiscal":
        indexador_nf.registrar(numero_nf, cnpj_contraparte, codigo_pedido)

    if modo_teste:
        logger.info(f"  [TESTE] Enviaria pro GCS: {codigo_pedido}/{classificacao['tipo']}/{nome_arquivo}")
        return "ENVIADO"

    try:
        gcs_path = storage_gcs.enviar_documento(config, caminho, codigo_pedido, classificacao["tipo"])
        marcar_processado(hash_conteudo, origem, nome_arquivo, classificacao["tipo"], codigo_pedido,
                         "ENVIADO", gcs_path=gcs_path, numero_nf=numero_nf,
                         numero_parcela=numero_parcela, total_parcelas=total_parcelas,
                         cnpj_contraparte=cnpj_contraparte,
                         cobranca=(cobranca if cobranca is not None else -1)
                         if classificacao["tipo"] == "Nota Fiscal" else None)
        return "ENVIADO"
    except Exception as e:
        logger.error(f"  {nome_arquivo}: falha ao enviar pro GCS: {e}")
        # Antes (até 05/10) o documento sumia: e-mail já marcado como lido
        # e nada no banco. Como revisão, a retentativa da rodada completa
        # tenta subir de novo.
        _registrar_revisao(hash_conteudo, origem, nome_arquivo, classificacao["tipo"], codigo_pedido,
                           f"Falha ao enviar pro GCS: {e}", modo_teste,
                           numero_nf=numero_nf, numero_parcela=numero_parcela,
                           total_parcelas=total_parcelas, cnpj_contraparte=cnpj_contraparte)
        return "ERRO"


def processar_um_documento(item: dict, vuupt, config: dict, modo_teste: bool,
                           tipos_permitidos: set[str] | None = None,
                           indexador_nf: IndexadorNF | None = None,
                           ignorar_ja_processado: bool = False) -> str:
    """
    item: {"caminho_local", "nome_arquivo", "assunto_email" (opcional)}
    tipos_permitidos: se informado, documento classificado com um tipo
    fora desse conjunto é ignorado (status "FORA_DE_ESCOPO") -- usado
    pela busca de e-mail de embarcadores conhecidos, que por enquanto
    só trata Boleto (pedido do Hugo, 10/08).
    indexador_nf: índice NF->pedido compartilhado da execução -- as
    DANFEs processadas o alimentam, os boletos consultam (spec de
    boletos parcelados, 11/08).
    ignorar_ja_processado: usado só por retentar_revisao_manual() --
    reprocessa um hash que já está no banco (com status REVISAO_MANUAL)
    de propósito, em vez de pular como "já visto".
    Retorna o status final: "JA_PROCESSADO", "ENVIADO", "REVISAO_MANUAL",
    "DESCARTADO" (documento de pedido de retirada), "FORA_DE_ESCOPO", "ERRO".

    Nunca levanta exceção (05/10): erro inesperado (Vuupt fora, PDF
    estranho) vira REVISAO_MANUAL e devolve "ERRO" -- antes abortava a
    rodada inteira com os e-mails já marcados como lidos.
    """
    hash_conteudo = calcular_hash(item["caminho_local"])
    if not ignorar_ja_processado and ja_processado(hash_conteudo):
        return "JA_PROCESSADO"
    try:
        return _processar_um_documento(item, vuupt, config, modo_teste, tipos_permitidos,
                                       indexador_nf, hash_conteudo)
    except Exception as e:
        logger.exception(f"  {item['nome_arquivo']}: erro inesperado -- vai pra revisão manual: {e}")
        _registrar_revisao(hash_conteudo, "email" if item.get("assunto_email") is not None else "stokki",
                           item["nome_arquivo"], None, extrair_codigo_pedido(item["nome_arquivo"]),
                           f"Erro inesperado no processamento: {e}", modo_teste)
        return "ERRO"


def _backfill_nf_danfes_locais(indexador: IndexadorNF):
    """DANFEs processadas ANTES da migração de 11/08 estão no banco sem
    numero_nf. Os PDFs delas ainda existem em downloads_stokki_temp/ --
    extrai a NF de cada um, atualiza o banco e alimenta o índice. Roda
    rápido (só olha pedidos pendentes que ainda têm o PDF local)."""
    pendentes = pedidos_nf_pendentes()
    if not pendentes:
        return
    from stokki_documentos import PASTA_TEMP_DOWNLOADS
    preenchidos = 0
    for codigo_ps in pendentes:
        caminho = PASTA_TEMP_DOWNLOADS / f"{codigo_ps}_DANFE.pdf"
        if not caminho.exists():
            continue
        numero_nf, cnpj = extrair_nf_da_danfe(_extrair_texto_pdf_completo(caminho))
        if numero_nf:
            atualizar_nf_pedido(codigo_ps, numero_nf, cnpj)
            indexador.registrar(numero_nf, cnpj, codigo_ps)
            preenchidos += 1
    if preenchidos:
        logger.info(f"Backfill de NF: {preenchidos} DANFE(s) antiga(s) indexada(s) a partir dos PDFs locais.")


def _backfill_cobranca_nfs(dias: int = 30) -> None:
    """NFs enviadas antes de 05/10 não têm a coluna cobranca. Lê o PDF
    local uma vez e grava (1/0, ou -1 = sem quadro de fatura)."""
    from fingerprint_documentos import listar_nfs_sem_cobranca, atualizar_cobranca
    preenchidas = 0
    for row in listar_nfs_sem_cobranca(dias):
        caminho = resolver_arquivo_local(row["nome_arquivo"])
        if not caminho:
            continue
        valor = cobranca_da_danfe(_extrair_texto_pdf_completo(caminho))
        atualizar_cobranca(row["hash_conteudo"], -1 if valor is None else valor)
        preenchidas += 1
    if preenchidas:
        logger.info(f"Backfill de cobrança: {preenchidas} NF(s) marcada(s).")


def retentar_revisao_manual(vuupt, config: dict, modo_teste: bool, indexador_nf: IndexadorNF) -> dict:
    """
    Retenta o casamento dos documentos que ficaram em REVISAO_MANUAL.
    Achado 20/08: ja_processado() bloqueia pelo HASH DO CONTEÚDO pra
    qualquer status (inclusive REVISAO_MANUAL) -- um documento que não
    casou porque o pedido ainda não existia no VUUPT no momento do
    processamento (mesma corrida de tempo entre a chegada do documento
    e a importação do pedido pelo Pipeline, ver [[project_planilha_
    entregas_nuu]]) fica preso pra sempre, mesmo o pedido aparecendo
    minutos depois -- sem isso, é a maior causa de Boleto nunca casado.

    Usa o arquivo já em cache em disco (nenhuma das pastas de
    `localizar_arquivos.PASTAS_BUSCA` é limpa depois do processamento) pra
    reclassificar, re-extrair metadados e re-tentar o casamento do
    zero -- se resolver agora, sobe pro GCS de verdade (documento em
    REVISAO_MANUAL nunca foi enviado). Documento cujo arquivo não está
    mais em disco fica de fora -- não há como recuperar o conteúdo
    original.
    """
    pendentes = listar_pendentes_revisao(limite=10_000)

    contadores = {"resolvidos": 0, "sem_arquivo": 0, "ainda_pendente": 0, "descartados_retirada": 0}
    for row in pendentes:
        caminho = resolver_arquivo_local(row["nome_arquivo"])
        if not caminho:
            contadores["sem_arquivo"] += 1
            continue

        item = {"caminho_local": caminho, "nome_arquivo": row["nome_arquivo"],
                "assunto_email": "" if row["origem"] == "email" else None}
        status = processar_um_documento(item, vuupt, config, modo_teste,
                                        indexador_nf=indexador_nf, ignorar_ja_processado=True)
        if status == "ENVIADO":
            contadores["resolvidos"] += 1
            # DANFE regerada: o arquivo em disco foi sobrescrito e a linha
            # ENVIADO nova tem outro hash -- fecha a revisão antiga.
            if not modo_teste and calcular_hash(caminho) != row["hash_conteudo"]:
                marcar_substituido(row["hash_conteudo"])
            logger.info(f"  [retentativa] {row['nome_arquivo']} ({row['tipo']}): revisão manual resolvida.")
        elif status == "DESCARTADO":
            contadores["descartados_retirada"] += 1
        else:
            contadores["ainda_pendente"] += 1

    if pendentes:
        logger.info(f"Retentativa de revisão manual: {contadores} (de {len(pendentes)} pendente(s)).")
    return contadores


# Trava cooperativa da Stokki (stokki/sessao_uso.py) no modo incremental:
# quanto esperar a vez (documentação de rota, portal...) e validade da
# trava (folga sobre os 2-4 min esperados da rodada).
DONO_TRAVA_INCREMENTAL = "documentos-incremental"
ESPERA_TRAVA_INCREMENTAL_SEGUNDOS = None  # 05/10 (Hugo): fila, espera a vez sem limite
TTL_TRAVA_INCREMENTAL_SEGUNDOS = 25 * 60


def _filtrar_pedidos_sem_nf(lista_pedidos: list[str], pedidos_sem_nf: set[str],
                            pedidos_danfe_somente_email: set[str]) -> list[str]:
    """Modo incremental: dos pedidos que a rodada completa visitaria,
    fica só quem ainda pode ganhar NF pela Stokki e ainda não tem
    nenhuma no banco (Nota Fiscal ou Pedido de Venda ENVIADO). Pedido
    que já tem NF só seria revisitado por causa de boleto/outros anexos
    -- isso fica pras rodadas completas."""
    com_nf = pedidos_com_documento_enviado()
    return [c for c in lista_pedidos
            if c not in pedidos_sem_nf and c not in pedidos_danfe_somente_email and c not in com_nf]


def _etapas_email_embarcadores(config: dict, vuupt, modo_teste: bool, indexador_nf: IndexadorNF,
                               contadores: dict, resumo_etapas: dict) -> None:
    """Etapa 3: e-mail de embarcadores conhecidos (Boleto).
    Diferente da Etapa 1 (busca ampla): remetentes específicos (Dourado,
    Maria Dolores/NUU), pasta "Todos os e-mails". Por enquanto só trata
    Boleto -- pedido do Hugo, 10/08 ("só Boleto por enquanto"). Um PDF
    que junte vários boletos e/ou NFs num arquivo só (ex: "BOLETOS.pdf"
    da Dourado, "NFs FRESH DD.MM.pdf" do De Tommaso, ou
    "DANFEs_Boletos_DD-MM.pdf" da Vida Veg -- esse último mistura NF e
    boleto no mesmo arquivo) é separado em 1 arquivo por documento
    antes de classificar/casar -- ver documento_splitter.py. Os tipos
    aproveitados variam por embarcador (item["tipos_permitidos"], ver
    REMETENTES_EMBARCADORES em email_documentos.py)."""
    from email_documentos import buscar_pdfs_por_email_embarcadores
    from documento_splitter import separar_documentos_mistos

    pasta_boletos_separados = Path(__file__).parent / "dados" / "boletos_separados"
    pasta_nfs_separadas = Path(__file__).parent / "dados" / "nfs_separadas"

    itens_embarcadores = buscar_pdfs_por_email_embarcadores(config, modo_teste=modo_teste)
    logger.info(f"{len(itens_embarcadores)} PDF(s) encontrado(s) de embarcadores conhecidos.")

    total_boletos = 0
    for item in itens_embarcadores:
        partes = separar_documentos_mistos(item["caminho_local"], pasta_nfs_separadas, pasta_boletos_separados)
        for caminho_separado, _tipo_detectado in partes:
            sub_item = {**item, "caminho_local": caminho_separado, "nome_arquivo": caminho_separado.name}
            status = processar_um_documento(sub_item, vuupt, config, modo_teste,
                                           tipos_permitidos=item.get("tipos_permitidos") or {"Boleto"},
                                           indexador_nf=indexador_nf)
            if status != "FORA_DE_ESCOPO":
                contadores[status] = contadores.get(status, 0) + 1
                total_boletos += 1

    detalhe = f"{total_boletos} documento(s) de {len(itens_embarcadores)} anexo(s)"
    erro_imap = email_documentos.ULTIMO_ERRO_IMAP.get("embarcadores")
    resumo_etapas["Documentos (e-mail embarcadores)"] = (
        {"status": "erro", "detalhe": f"falha no IMAP: {erro_imap}"} if erro_imap
        else {"status": "ok", "detalhe": detalhe})


def main(modo_teste: bool = False, pedidos_stokki: list[str] | None = None, notificar: bool = True,
         incremental: bool = False):
    inicio = time.time()
    escopado = pedidos_stokki is not None
    modo = "[MODO TESTE] " if modo_teste else ""
    if escopado:
        modo += "[ESCOPADO] "
    elif incremental:
        modo += "[INCREMENTAL] "
    logger.info(f"{modo}Processamento de documentos iniciado.")

    config = _carregar_config()
    resumo_etapas = {}

    contadores = {"JA_PROCESSADO": 0, "ENVIADO": 0, "REVISAO_MANUAL": 0, "ERRO": 0}
    trava_stokki = False

    try:
        vuupt = VuuptClient(config.get("vuupt_api", {}).get("token", ""))

        # Índice NF->pedido: DANFEs do banco + backfill dos PDFs locais.
        # As DANFEs da execução atual entram nele conforme são casadas.
        indexador_nf = IndexadorNF()
        _backfill_nf_danfes_locais(indexador_nf)
        indexador_nf.carregar_do_banco()

        # ── Etapa 1: e-mail ──────────────────────────────────────────────
        # (não no modo escopado: a rota precisa só dos pedidos dela na
        # Stokki; o e-mail é coberto pelas rodadas completa/incremental)
        if not escopado:
            itens_email = buscar_pdfs_por_email(config, modo_teste=modo_teste)
            logger.info(f"{len(itens_email)} PDF(s) encontrado(s) por e-mail.")
            for item in itens_email:
                status = processar_um_documento(item, vuupt, config, modo_teste,
                                               indexador_nf=indexador_nf)
                contadores[status] = contadores.get(status, 0) + 1

            erro_imap = email_documentos.ULTIMO_ERRO_IMAP.get("inbox")
            resumo_etapas["Documentos (e-mail)"] = (
                {"status": "erro", "detalhe": f"falha no IMAP: {erro_imap}"} if erro_imap
                else {"status": "ok", "detalhe": f"{len(itens_email)} encontrado(s)"})

        # ── Etapa 2: Stokki ────────────────────────────────────────────────
        # Lista de pedidos: se --pedidos foi passado explicitamente, usa ela
        # (útil pra teste manual); senão, descobre sozinho seguindo a mesma
        # regra de prioridade da subida pro VUUPT -- pedido do Hugo, 10/08
        # (ver selecionar_pedidos.py).
        # pedidos_sem_nf: pedidos de embarcadores cujas entregas não
        # precisam ir acompanhadas de Nota Fiscal (Padrão Puro, Quatro
        # Estrelas, Pedramoura -- pedido do Hugo, 13/08): a visita ao
        # pedido pula a geração do DANFE (a aba Documentos continua).
        # pedidos_danfe_somente_email: pedidos de embarcadores que
        # PRECISAM de Nota Fiscal, mas cuja DANFE nunca pode vir do XML
        # anexado na Stokki (Laticínios Dourado, Muai -- pedido do Hugo,
        # 17/08: casos reais de XML errado/divergente) -- a visita
        # também pula a geração do DANFE, mas a falta dela continua
        # contando como pendência (ver EMBARCADORES_DANFE_SOMENTE_EMAIL
        # em selecionar_pedidos.py).
        # Na lista manual (--pedidos) não tem como saber o embarcador,
        # então o DANFE é gerado normalmente.
        pedidos_sem_nf: set[str] = set()
        pedidos_danfe_somente_email: set[str] = set()
        if escopado:
            lista_pedidos = pedidos_stokki
        else:
            from selecionar_pedidos import descobrir_pedidos
            lista_pedidos, pedidos_sem_nf, pedidos_danfe_somente_email = descobrir_pedidos(config)
            logger.info(f"{len(lista_pedidos)} pedido(s) selecionado(s) automaticamente pra busca na Stokki"
                        + (f" ({len(pedidos_sem_nf)} de embarcador sem NF -- DANFE não será gerada)."
                           if pedidos_sem_nf else "."))
            if pedidos_danfe_somente_email:
                logger.info(f"{len(pedidos_danfe_somente_email)} pedido(s) de embarcador com DANFE "
                            f"somente por e-mail -- geração pela Stokki bloqueada.")
            if incremental:
                total = len(lista_pedidos)
                lista_pedidos = _filtrar_pedidos_sem_nf(lista_pedidos, pedidos_sem_nf,
                                                        pedidos_danfe_somente_email)
                logger.info(f"Modo incremental: {len(lista_pedidos)} de {total} pedido(s) ainda sem NF "
                            f"no banco -- só esses serão visitados na Stokki.")

        if lista_pedidos and incremental:
            # Rodada de dia, no meio do expediente: espera a vez se a
            # documentação de rota / portal / painel estiverem na Stokki.
            from stokki import sessao_uso
            trava_stokki = sessao_uso.adquirir(DONO_TRAVA_INCREMENTAL,
                                               ttl_segundos=TTL_TRAVA_INCREMENTAL_SEGUNDOS,
                                               esperar_segundos=ESPERA_TRAVA_INCREMENTAL_SEGUNDOS,
                                               conta="provider")
            if not trava_stokki:
                logger.warning(f"Stokki ocupada por '{sessao_uso.em_uso(conta='provider')}' -- etapa da Stokki pulada "
                               f"nesta rodada ({len(lista_pedidos)} pedido(s) ficam pra próxima).")
                resumo_etapas["Documentos (Stokki)"] = {"status": "ok",
                                                        "detalhe": "Stokki ocupada -- pulada nesta rodada"}
                lista_pedidos = []

        if lista_pedidos:
            from playwright.sync_api import sync_playwright
            from stokki_documentos import _login, buscar_documentos_do_pedido, nova_pagina

            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                page = nova_pagina(browser)
                _login(page, config)

                # Cada pedido em aberto precisa ser visitado toda vez -- um
                # boleto ou outro documento pode ter sido anexado a qualquer
                # momento na aba Documentos (não tem como saber sem olhar).
                # A DANFE em si (que muda de hash a cada geração) tem seu
                # próprio controle pra não regerar à toa -- ver
                # buscar_documentos_do_pedido -> gerar_danfe.
                total_stokki = 0
                for codigo_ps in lista_pedidos:
                    itens_stokki = buscar_documentos_do_pedido(
                        page, config, codigo_ps,
                        buscar_nf=codigo_ps not in pedidos_sem_nf
                                  and codigo_ps not in pedidos_danfe_somente_email)
                    total_stokki += len(itens_stokki)
                    if not itens_stokki:
                        # Antes ficava em silêncio (PS-35977 no teste de 05/10)
                        logger.info(f"  {codigo_ps}: nenhum documento novo na Stokki "
                                    f"(sem DANFE a gerar e aba Documentos vazia).")
                    for item in itens_stokki:
                        item["assunto_email"] = None  # marca origem como stokki
                        status = processar_um_documento(item, vuupt, config, modo_teste,
                                                       indexador_nf=indexador_nf)
                        contadores[status] = contadores.get(status, 0) + 1

                browser.close()

            resumo_etapas["Documentos (Stokki)"] = {
                "status": "ok",
                "detalhe": f"{total_stokki} encontrado(s) em {len(lista_pedidos)} pedido(s)",
            }
        elif "Documentos (Stokki)" not in resumo_etapas:
            logger.info("Nenhum pedido pra buscar documentos na Stokki nesta execução.")
            resumo_etapas["Documentos (Stokki)"] = {"status": "ok", "detalhe": "Nenhum pedido elegível"}

        if trava_stokki:
            from stokki import sessao_uso
            sessao_uso.liberar(DONO_TRAVA_INCREMENTAL)
            trava_stokki = False

        # Modo escopado termina aqui: e-mail de embarcadores e retentativa
        # são das rodadas completa/incremental.
        if not escopado:
            _etapas_email_embarcadores(config, vuupt, modo_teste, indexador_nf, contadores, resumo_etapas)

        if not escopado and not incremental and not modo_teste:
            _backfill_cobranca_nfs()

        # ── Etapa 4: retentativa de REVISAO_MANUAL ────────────────────────
        # Cobre a corrida comum entre o documento chegar e o pedido ser
        # importado no VUUPT -- ver retentar_revisao_manual(). Só na
        # rodada completa: são ~130 documentos presos re-tentados contra
        # a Vuupt (3-6 min e rajadas de HTTP 429), não cabe de 2 em 2 h
        # nem a cada rota.
        if not escopado and not incremental:
            retentativa = retentar_revisao_manual(vuupt, config, modo_teste, indexador_nf)
            contadores["ENVIADO"] = contadores.get("ENVIADO", 0) + retentativa["resolvidos"]
            resumo_etapas["Documentos (retentativa revisão manual)"] = {
                "status": "ok",
                "detalhe": f"{retentativa['resolvidos']} resolvido(s), {retentativa['ainda_pendente']} ainda "
                          f"pendente(s), {retentativa['sem_arquivo']} sem arquivo em cache",
            }

    except Exception as e:
        logger.exception(f"Erro no processamento de documentos: {e}")
        resumo_etapas["Erro geral"] = {"status": "erro", "detalhe": str(e)}
    finally:
        if trava_stokki:
            try:
                from stokki import sessao_uso
                sessao_uso.liberar(DONO_TRAVA_INCREMENTAL)
            except Exception as e:  # pragma: no cover
                logger.warning(f"Falha ao liberar a trava da Stokki: {e}")

    resumo_etapas["Resumo geral"] = {
        "status": "erro" if contadores["ERRO"] or any(
            (info or {}).get("status") != "ok" for info in resumo_etapas.values()) else "ok",
        "detalhe": f"{contadores['ENVIADO']} enviado(s), {contadores['REVISAO_MANUAL']} pra revisão manual, "
                  f"{contadores['JA_PROCESSADO']} já processado(s) antes, {contadores['ERRO']} erro(s)",
    }

    duracao = time.time() - inicio
    logger.info(f"{modo}Processamento de documentos finalizado em {duracao:.1f}s. Contadores: {contadores}")

    # Incremental roda 5x por dia: e-mail de execução só quando deu erro.
    if notificar and (not incremental or resumo_etapas["Resumo geral"]["status"] == "erro"):
        try:
            notificar_execucao(resumo_etapas, duracao, modo_teste, config)
        except Exception as e:
            logger.warning(f"Falha ao notificar execução (não afeta o resultado): {e}")

    return contadores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Processa documentos PDF (NF, Boleto, CC, Agendamento) por pedido")
    parser.add_argument("--modo-teste", action="store_true",
                        help="Mostra o que seria feito, sem enviar nada pro GCS de verdade")
    parser.add_argument("--pedidos", type=str, default="",
                        help="Códigos de pedido pra buscar documentos na Stokki, separados por vírgula "
                             "(ex: PS-1,PS-2) -- modo ESCOPADO: só a etapa da Stokki, sem e-mail nem "
                             "retentativa. Se omitido, descobre sozinho (ver selecionar_pedidos.py).")
    parser.add_argument("--incremental", action="store_true",
                        help="Rodada leve de dia: só pedidos em aberto ainda sem NF no banco, sem "
                             "retentativa de revisão manual, segurando a trava da Stokki.")
    args = parser.parse_args()

    lista_pedidos = [p.strip() for p in args.pedidos.split(",") if p.strip()] if args.pedidos else None
    main(modo_teste=args.modo_teste, pedidos_stokki=lista_pedidos, incremental=args.incremental)

# -*- coding: utf-8 -*-
"""
pipeline.py

Orquestrador principal do Agente Stokki Eventos.

Fluxo:
  1. Autentica no Stokki (cookies)
  2. Lista pedidos "Aguardando Transportador" via endpoint interno
  3. Para cada pedido:
     a. Busca o detalhe completo (5 blocos de endereço + mensagens)
     b. Resolve o endereço de entrega (hierarquia: LLM → Local de Entrega
        → Redespacho → Destino)
     c. Monta o payload do VUUPT
     d. Cria ou atualiza o serviço no VUUPT (via resolver_customer_id +
        criar_ou_atualizar_servico)
  4. Reporta resultados

Modo de execução:
    py -3.11 pipeline.py                  # processa todos os pedidos pendentes
    py -3.11 pipeline.py --modo-teste     # simula sem gravar nada no VUUPT
    py -3.11 pipeline.py --pedido PS-34345  # processa um único pedido (por código)
"""
import argparse
import atexit
import logging
import os
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

# Garante que imports relativos funcionem de qualquer diretório de execução
_RAIZ = Path(__file__).parent
sys.path.insert(0, str(_RAIZ))
(_RAIZ / "dados").mkdir(parents=True, exist_ok=True)

from regras.embarcadores import embarcador_prioritario, resolver_stkkc_id_por_nome
from regras.endereco import resolver_endereco_entrega
from regras.transportadoras import CatalogoTransportadoras
from stokki.auth import StokkiSession
from stokki import pedidos as stokki_pedidos
from stokki.estacao_impressao import imprimir_pedidos_pendentes, listar_pedidos_em_espera
from vuupt_client import VuuptClient, VuuptAPIError, _converter_data_para_iso
from geocodificacao import geocodificar
from historico import registrar_execucao
from email_utils import notificacoes_automaticas_ativas
from telefone_origem import indexar_xmls, telefone_correto
from regras.complexidade_entrega import (
    carregar_ajustes_manuais, carregar_horarios, carregar_niveis, classificar_nivel,
    dias_efetivos, proximo_dia_atendido)
from regras.agendamento_automatico import A_PARTIR_DE, data_automatica, janela_automatica
from regras import alteracoes_entrega
from regras.clientes_agendamento import carregar_clientes_agendamento, tem_agendamento
from regras import feriados
from fingerprint_status_vuupt import ja_confirmado_atribuido, marcar_atribuido
from agendamento_confirmacao import buscar_confirmacao, enviar_solicitacao
import redespacho_confirmacao
import consulta_transportadora
import transportadoras_cadastro
from consulta_transportadora import config_consulta

# ── Configuração de logging ────────────────────────────────────────────────────
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(_RAIZ / "dados" / "pipeline.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("pipeline")

# ── Constantes ─────────────────────────────────────────────────────────────────
CONFIG_PATH      = _RAIZ / "config.yaml"
DB_PATH          = _RAIZ / "dados" / "dados.db"
PAUSA_ENTRE_PEDIDOS = 1.0  # segundos — ajustada 06/08: 0.3s (04/08) causou 429 em quase
# TODO pedido em produção real (confirmado pelo Hugo, lote de 241 pedidos). Na época da
# redução, só buscar_customer_por_id tinha retry contra 429 -- as outras chamadas de
# vuupt_client.py (inclusive buscar_servico_por_code, a que estava falhando) não tinham,
# então cada 429 virava erro na hora. Duas correções juntas: (1) TODAS as chamadas de
# vuupt_client.py agora têm chamar_com_retry() como rede de segurança; (2) pausa subiu
# pra 1.0s -- 429 quase constante desperdiça mais tempo esperando retry (3s+ por vez) do
# que economiza pausando menos. Ainda bem mais rápido que os 2.2s originais.

# Status confirmados (case-sensitive -- valores em lowercase ou fora
# desta lista são ignorados pelo servidor e retornam tudo sem filtro).
# Lista COMPLETA dos 5 status do funil de pedidos de saída, confirmada
# em 09/08 direto no HTML do painel outbound (data-situation="..." nos
# cards do dashboard + os mesmos 5 nomes no handler JS que popula os
# contadores) -- outros valores que a API de contagem também retorna
# ("review", "processing", "waiting_approval") NÃO são status de
# pedido de saída: pertencem à fila separada de "Pedidos de
# integração" (Vendas), confirmado pelo próprio HTML (o badge desses
# contadores fica no link pra /integration/sale, não num card deste
# dashboard) -- por isso ficam de fora daqui.
STATUS_AGUARDANDO_TRANSPORTADOR = "Waiting for Carrier"  # 277 pedidos (09/08)
STATUS_ABERTO                   = "Open"                 # 14 pedidos (09/08)
STATUS_SEPARANDO                = "Separating"           # 2 pedidos (09/08)
STATUS_PACK                     = "Ready to Pack"         # 52 pedidos (09/08)
STATUS_HOLD                     = "On hold"               # 25 pedidos (09/08)
STATUSES_EM_ABERTO              = [
    STATUS_AGUARDANDO_TRANSPORTADOR,
    STATUS_ABERTO,
    STATUS_SEPARANDO,
    STATUS_PACK,
    STATUS_HOLD,
]
# Pedidos dos embarcadores NÃO prioritários que também entram antes de
# "Aguardando Transportador" (Hugo, 09/11) -- ver Fonte 4 em main().
STATUSES_OUTROS_ANTES_DO_TRANSPORTADOR = [STATUS_ABERTO, STATUS_SEPARANDO, STATUS_PACK]

# Embarcadores com regra especial: importa QUALQUER pedido em aberto,
# não só "Aguardando Transportador" (os outros entram desde 09/11 também em
# aberto/separação/conferência, mas não em "On hold").
# O filtro 'cliente=' da listagem usa o ID NUMÉRICO do Stokki
# (confirmado via outbound/select — nome como texto é ignorado).
# Formato: {id_stokki: nome_legivel}
# Decisão do Hugo, 05/10/2026: Padrão Puro, Dourado e Quatro Estrelas
# (Jersey Vale saiu; Padrão Puro entrou). Mesma lista de
# documentos_pedido/selecionar_pedidos.py::EMBARCADORES_QUALQUER_STATUS.
EMBARCADORES_IMPORTAR_ABERTOS: dict[str, str] = {
    "98": "COMERCIO DE CEREAIS QUATRO ESTRELAS LTDA",
    "18": "LATICINIOS DOURADO - INDUSTRIA E COMERCIO LTDA",
    "23": "PADRAO PURO LTDA",
}


def _buscar_dados_embarcador_banco(stkkc_id: int) -> dict:
    """
    Busca dados do embarcador na tabela 'interno' pelo stkkc_id: sender_id,
    apelido, habilidade (tipo de carga: Congelado/Seco/Refrigerado —
    definido pelo embarcador), cnpj_embarcador, email e notificar_email
    (usados para a solicitação de confirmação de agendamento).
    """
    padrao = {"sender_id": None, "apelido": "", "habilidade": "",
             "cnpj_embarcador": "", "email": "", "notificar_email": True,
             "fator_ponderado": 1.0}
    if not DB_PATH.exists():
        return padrao
    try:
        from nucleo.banco import abrir as _abrir_db
        conn = _abrir_db(DB_PATH)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT sender_id, apelido, nome_remetente, habilidade, "
            "cnpj_embarcador, email, notificar_email, fator_ponderado "
            "FROM interno WHERE stkkc_id = ?",
            (stkkc_id,)
        ).fetchone()
        conn.close()
        if row:
            return {
                "sender_id":       row["sender_id"],
                "apelido":         row["nome_remetente"] or row["apelido"] or "",
                "habilidade":      (row["habilidade"] or "").strip(),
                "cnpj_embarcador": row["cnpj_embarcador"] or "",
                "email":           row["email"] or "",
                "notificar_email": bool(row["notificar_email"]) if row["notificar_email"] is not None else True,
                "fator_ponderado": float(row["fator_ponderado"]) if row["fator_ponderado"] else 1.0,
            }
    except Exception as e:
        logger.debug(f"Erro ao buscar embarcador stkkc_id={stkkc_id}: {e}")
    return padrao


def _embarcador_prioritario(linha) -> bool:
    """True se a linha pertence a um embarcador prioritario (todos os status).
    Aceita tanto o dict da linha do aaData quanto o nome do cliente ja
    extraido como string. Ver regras/embarcadores.py -- compartilhado
    com inventario.py."""
    return embarcador_prioritario(linha, EMBARCADORES_IMPORTAR_ABERTOS)


def _carregar_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ── Conversão de dados Stokki → payload VUUPT ─────────────────────────────────

# Janela padrão de entrega quando o pedido não tem horário especial
HORA_ENTREGA_PADRAO_INICIO = "08:00"
HORA_ENTREGA_PADRAO_FIM    = "16:00"

# Tipo de carga (skill do VUUPT): definido pelo EMBARCADOR, via a coluna
# 'habilidade' da tabela 'interno' (já preenchida no banco — confirmado
# com o Hugo em 28/07, não precisa de planilha nova pra isso). Aplicado
# quando o embarcador não tem 'habilidade' cadastrada (ex: embarcador
# novo, ainda não migrado pro banco) ou o valor não é um dos 3 válidos.
TIPOS_CARGA_VALIDOS = {"Congelado", "Seco", "Refrigerado"}
TIPO_CARGA_PADRAO   = "Seco"

def _proximo_dia_util(data):
    """Rola a data para frente até cair em dia útil (seg-sex sem feriado,
    regras/feriados.py)."""
    return feriados.rolar_para_dia_util(data)


def calcular_data_entrega(data_saida_str: str):
    """
    Determina a data de agendamento da entrega a partir da data de saída
    (expedition_date da listagem Stokki, formato DD/MM/YYYY).

    Regras:
      - Data de entrega = data de saída.
      - Se a data de saída for menor que amanhã (hoje, passado, vazia ou
        inválida), usa o próximo dia útil a partir de amanhã.
      - Se a data final cair em fim de semana, rola para o próximo dia útil.

    Retorna date.
    """
    from datetime import datetime, timedelta, timezone as _tz

    # "Hoje" no fuso de Brasília (offset fixo -03:00, sem horário de verão)
    tz_brasilia = _tz(timedelta(hours=-3))
    hoje    = datetime.now(tz_brasilia).date()
    amanha  = hoje + timedelta(days=1)

    data_saida = None
    if data_saida_str:
        for formato in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                data_saida = datetime.strptime(data_saida_str.strip(), formato).date()
                break
            except ValueError:
                continue

    if data_saida is None or data_saida < amanha:
        base = amanha
    else:
        base = data_saida

    return _proximo_dia_util(base)


def montar_agendamento(data_saida_str: str, horario_entrega: dict | None):
    """
    Monta (scheduled_start, scheduled_end) em ISO8601 com offset -03:00,
    combinando a data de entrega calculada com a janela de horário:
      - horário especial do pedido (mensagens/LLM), se houver;
      - senão, janela padrão 08:00-16:00.
    """
    data_entrega = calcular_data_entrega(data_saida_str)
    data_fmt     = data_entrega.strftime("%d/%m/%Y")

    hora_inicio = HORA_ENTREGA_PADRAO_INICIO
    hora_fim    = HORA_ENTREGA_PADRAO_FIM
    if horario_entrega:
        hora_inicio = (horario_entrega.get("inicio") or "").strip() or hora_inicio
        hora_fim    = (horario_entrega.get("fim") or "").strip() or hora_fim

    return (
        _converter_data_para_iso(f"{data_fmt} {hora_inicio}"),
        _converter_data_para_iso(f"{data_fmt} {hora_fim}"),
    )


def montar_payload_vuupt(
    id_stokki: int,
    codigo_ps: str,
    referencia: str,
    detalhe: dict,
    endereco_resolvido: dict,
    skill_ids: list[int],
    horario_entrega: dict | None = None,
    sender_id: int | None = None,
    apelido_embarcador: str = "",
    data_saida: str = "",
    indice_xmls: dict | None = None,
    scheduled_start_final: str | None = None,
    scheduled_end_final: str | None = None,
    fator_ponderado: float = 1.0,
) -> dict:
    """
    Constrói o payload para criar/atualizar um servico no VUUPT.

    Titulo: PS-XXXXX - Referencia / Apelido do Embarcador - Nome do Destinatario
    """
    destino    = detalhe.get("destino") or {}
    embarcador = detalhe.get("cliente") or {}

    nome_dest  = destino.get("nome", "")
    cnpj_dest  = destino.get("documento", "")
    telefone   = destino.get("telefone", "")
    email      = destino.get("email", "")

    logradouro  = endereco_resolvido.get("logradouro", "")
    bairro      = endereco_resolvido.get("bairro", "")
    cidade      = endereco_resolvido.get("cidade", "")
    uf          = endereco_resolvido.get("uf", "")
    cep         = endereco_resolvido.get("cep", "")
    complemento = endereco_resolvido.get("complemento", "")

    partes_end = [logradouro]
    if complemento:
        partes_end.append(complemento)
    if bairro:
        partes_end.append(bairro)
    if cidade and uf:
        partes_end.append(f"{cidade} - {uf}")
    elif cidade:
        partes_end.append(cidade)
    if cep:
        partes_end.append(cep)
    partes_end.append("Brasil")
    endereco_str = ", ".join(p for p in partes_end if p)

    from vuupt_client import _normalizar_telefone_e164

    # Telefone: prioriza a fonte da verdade (XML da NF-e original) sobre
    # o campo da tela de detalhe da Stokki — confirmado com XMLs reais em
    # 27/07 que este último vem com o ÚLTIMO DÍGITO CORTADO em celulares.
    # Só usa o XML quando dá pra identificar a nota certa com confiança
    # (documento único, ou desempatado por CEP/endereço — nunca "chuta"
    # entre notas ambíguas do mesmo CNPJ/CPF). Sem confiança, cai no
    # comportamento seguro de sempre: usa o da Stokki, e se esse tiver
    # cara de celular cortado (10 díg, 6-9), vai sem telefone.
    fonte_telefone = "stokki"
    endereco_para_lookup = logradouro
    if bairro:
        endereco_para_lookup += f" {bairro}"
    if cidade:
        endereco_para_lookup += f" {cidade}"
    if uf:
        endereco_para_lookup += f" {uf}"

    if indice_xmls:
        resultado_xml = telefone_correto(cnpj_dest, endereco_para_lookup, cep, indice_xmls)
        if resultado_xml.encontrado:
            telefone = resultado_xml.fone
            fonte_telefone = resultado_xml.status  # unica | confirmada_cep | confirmada_endereco
        elif resultado_xml.status == "ambigua":
            fonte_telefone = "ambigua_xml_usou_stokki"

    telefone_e164 = _normalizar_telefone_e164(telefone) if telefone else ""

    # Titulo: #PS-XXXXX - Referencia / Apelido - Destinatario
    partes_titulo = [f"#{codigo_ps}"]
    if referencia:
        partes_titulo[0] = f"#{codigo_ps} - {referencia}"
    nome_emb = apelido_embarcador or embarcador.get("nome", "")
    if nome_emb:
        partes_titulo.append(nome_emb)
    if nome_dest:
        partes_titulo.append(nome_dest)
    titulo = " / ".join(partes_titulo) if len(partes_titulo) > 1 else partes_titulo[0]

    # Volume normalizado (dimension_3): quantidade de volumes do pedido
    # (aba "Detalhes do transporte" da Stokki — conferência do galpão,
    # com fallback pro valor da NF-e) multiplicada pelo fator_ponderado
    # do embarcador (interno.fator_ponderado, cadastrado no banco).
    # Sem quantidade informada, assume 1 volume.
    qtd_volumes_bruta = detalhe.get("quantidade_volumes") or 1
    volume_final = max(1, round(qtd_volumes_bruta * fator_ponderado))

    payload = {
        "title": titulo,
        "code":  f"#{codigo_ps}",
        "type":  "delivery",
        "dimension_3": volume_final,
        "customer": {
            "name":    nome_dest,
            "code":    cnpj_dest,
            "address": endereco_str,
        },
    }

    # Sender: usa sender_id do banco (forma leve, sem recriar o remetente)
    # Fallback: passa nome/codigo para o VUUPT resolver ou criar
    if sender_id:
        payload["sender_id"] = sender_id
    else:
        payload["sender"] = {
            "name": embarcador.get("nome", ""),
            "code": embarcador.get("documento", ""),
        }

    if telefone_e164:
        payload["phone_number"] = telefone_e164
        payload["customer"]["phone_number"] = telefone_e164

    # Marca interna (nunca vai pro VUUPT — removida em processar_pedido)
    # só pra alimentar a auditoria de onde veio o telefone.
    payload["_fonte_telefone"] = fonte_telefone

    if email:
        payload["customer"]["email"] = email

    if horario_entrega:
        hora_inicio = horario_entrega.get("inicio", "")
        hora_fim    = horario_entrega.get("fim", "")
        if hora_inicio:
            payload["customer"]["operating_hour_start"] = hora_inicio
        if hora_fim:
            payload["customer"]["operating_hour_end"] = hora_fim

    # Agendamento da entrega — SÓ preenchido quando o destinatário está
    # no cadastro de clientes com agendamento real (pedido do Hugo,
    # 29/07: estávamos agendando TODO pedido com um padrão 08:00-16:00,
    # mesmo pra quem não tem exigência de agendamento nenhuma). A
    # DECISÃO (exige agendamento? tem horário das mensagens? já foi
    # confirmado por e-mail? precisa disparar solicitação?) é feita em
    # processar_pedido — aqui só aplicamos o resultado já pronto.
    if scheduled_start_final:
        payload["scheduled_start"] = scheduled_start_final
    if scheduled_end_final:
        payload["scheduled_end"] = scheduled_end_final

    if skill_ids:
        payload["skills"] = [{"id": sid} for sid in skill_ids]

    return payload


# ── Transportadora nova (cadastro automatico) ──────────────────────────────────

def _deve_segurar_por_transportadora(detalhe: dict, res_end, servico_existente, catalogo):
    """
    Pedido cuja transportadora FORMAL (bloco Transportadora do detalhe) nao
    esta no cadastro fica parado ate o embarcador dizer o que ela e
    (retirada/redespacho/entrega). Devolve (nome, cnpj_so_digitos) ou None.

    So segura antes de existir na Vuupt e quando o endereco veio do destino
    (ou caiu em aguardando_redespacho): Local de Entrega e mensagem ja dizem
    pra onde ir. "Desconhecida" e calculada pelo catalogo pro nome formal,
    nao pelo res_end (que pode descrever outra transportadora da mensagem).
    """
    transp = detalhe.get("transportadora") or {}
    nome = (transp.get("nome") or "").strip()
    if not nome:
        return None
    sem_acento = "".join(c for c in unicodedata.normalize("NFD", nome) if unicodedata.category(c) != "Mn")
    if sem_acento.strip().casefold() == "nao informado":
        return None
    if servico_existente is not None or res_end.fonte not in ("destino", "aguardando_redespacho"):
        return None
    try:
        cnpj = transportadoras_cadastro.normalizar_cnpj(transp.get("documento"))
    except transportadoras_cadastro.ErroCadastro:
        cnpj = ""  # documento sujo: resolve so pelo nome
    if not catalogo.resolver(nome, cnpj=cnpj).desconhecida:
        return None
    return nome, cnpj


def _registrar_e_avisar_transportadora(codigo_ps, detalhe, nome, cnpj, stkkc_id, config_app):
    """Grava a pendencia e avisa o embarcador (1x por dia). Nunca levanta:
    falha aqui so e logada, o pedido continua segurado."""
    try:
        dados_banco = _buscar_dados_embarcador_banco(stkkc_id) if stkkc_id else {}
        emb_cnpj = dados_banco.get("cnpj_embarcador") or f"stkkc:{stkkc_id}"
        local = detalhe.get("local_entrega") or detalhe.get("destino") or {}
        resumo = {"destinatario": (detalhe.get("destino") or {}).get("nome", ""),
                  "cidade": local.get("cidade", ""), "uf": local.get("uf", "")}
        conn = consulta_transportadora.conectar_consultas(DB_PATH)
        try:
            reg = consulta_transportadora.registrar_desconhecida(
                conn, nome, cnpj, codigo_ps, emb_cnpj, stkkc_id, resumo)
            # So o 1o aviso sai daqui; lembretes sao do job das 08h (dias uteis)
            if not reg["consulta"].get("enviado_em"):
                r = consulta_transportadora.enviar_aviso(conn, reg["consulta"], config_app,
                                                         lembrete=False, modo_teste=False)
                logger.info(f"  {codigo_ps}: aviso da transportadora {nome}: {r}")
        except Exception as e:
            logger.error(f"  {codigo_ps}: falha ao registrar/avisar transportadora nova {nome} "
                         f"(pedido segue segurado): {e}")
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"  {codigo_ps}: falha ao registrar/avisar transportadora nova {nome} "
                     f"(pedido segue segurado): {e}")


def _liberar_parado_transportadora(res: dict, config_app: dict | None, modo_teste: bool):
    """Pedido processado sem erro e NAO segurado nesta rodada (transportadora
    agora conhecida, ja na Vuupt...): se estava em transportadora_pedidos_parados,
    libera, senao o embarcador seguiria lembrado dele. Desligado ou modo teste:
    nada. Nunca levanta."""
    if modo_teste or res.get("erro") or res.get("acao") == "aguardando_transportadora":
        return
    if not config_consulta(config_app or {})["ativo"]:
        return
    try:
        from nucleo.banco import abrir as _abrir_db
        conn = _abrir_db(str(DB_PATH))
        try:
            if consulta_transportadora.liberar_pedido(conn, res["codigo_ps"]):
                logger.info(f"  {res['codigo_ps']}: saiu da lista de parados por transportadora nova.")
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"  {res.get('codigo_ps')}: falha ao liberar parado de transportadora: {e}")


# ── Agendamento automático (pedido do Hugo, 02/11) ─────────────────────────────

FONTE_PROXIMO_DIA_UTIL = "proximo_dia_util"


def _data_automatica_ja_gravada(servico_existente: dict, db_path=None):
    """Servico que já existe e cuja data foi gravada por nós (origem AUTOMATICO): devolve a MESMA
    janela, senão o fingerprint (que guarda o payload da criação) vê diferença na rodada seguinte e
    manda PUT sem data. Qualquer falha só vai pro log e segue como antes (sem data)."""
    inicio, fim = servico_existente.get("scheduled_start"), servico_existente.get("scheduled_end")
    if not inicio or not fim:
        return None
    try:
        from nucleo.normalizacao import vuupt_para_local
        from roteirizacao import registro_dia_fixo
        ini_local = datetime.fromisoformat(vuupt_para_local(inicio))
        fim_local = datetime.fromisoformat(vuupt_para_local(fim))
        conn = registro_dia_fixo.conectar(db_path or registro_dia_fixo.DB_PATH)
        try:
            if not registro_dia_fixo.data_e_automatica(conn, servico_existente, ini_local.date()):
                return None
        finally:
            conn.close()
        par = (_converter_data_para_iso(ini_local.strftime("%d/%m/%Y %H:%M")),
               _converter_data_para_iso(fim_local.strftime("%d/%m/%Y %H:%M")))
        return par if all(par) else None
    except Exception as e:
        logger.warning(f"  data automática já gravada não conferida ({e}) — segue sem data.")
        return None


def _lancado_em_da_linha(linha) -> datetime | None:
    """Hora em que o pedido foi lancado na Stokki (created_at da listagem, 'DD/MM/YYYY HH:MM',
    horario de Brasilia). None se a linha nao traz (linhas sinteticas) ou sem hora."""
    if not isinstance(linha, dict):
        return None
    texto = re.sub(r"<[^>]+>", "", str(linha.get("created_at") or "")).strip()
    try:
        return datetime.strptime(texto, "%d/%m/%Y %H:%M")
    except ValueError:
        return None


PRAZO_MAX_DESVIO_CLIENTE_DIAS = 14   # quanto a data pode passar do dia da regiao pra caber nos dias do cliente


def ajustar_dia_fixo_e_dias_do_cliente(data: date, endereco: str, dias_cliente: list[int]):
    """Dia fixo da regiao E dias da semana em que o cliente recebe, juntos. O dia fixo pode empurrar a
    data pra um dia que o cliente nao recebe (e o ajuste dos dias do cliente, que vem antes, nao
    reconfere): repete os dois ate a data servir aos dois. Sem data em comum em 10 voltas, vale o dia
    da regiao (e o dia fisico da rota; o cliente fica pra equipe resolver) e vai pro log. A data comum so
    vale ate PRAZO_MAX_DESVIO_CLIENTE_DIAS depois do dia da regiao.
    Devolve (data_final, regra_do_dia_fixo ou None se a regiao nao mexeu)."""
    from roteirizacao.regioes_dia_fixo import ajustar_data_por_dia_fixo
    regra_usada = None
    atual = data
    so_regiao, regra_so_regiao = ajustar_data_por_dia_fixo({"address": endereco}, data)
    for _ in range(10):
        d1, regra = ajustar_data_por_dia_fixo({"address": endereco}, atual)
        regra_usada = regra or regra_usada
        if d1 > so_regiao + timedelta(days=PRAZO_MAX_DESVIO_CLIENTE_DIAS):
            break   # a busca andou demais (ex.: Carnaval empurra a visita e a data cai meses depois)
        d2 = proximo_dia_atendido(d1, dias_cliente, feriados.eh_dia_util)
        if d2 == d1:
            return d1, regra_usada
        atual = d2
    logger.warning(f"  dia fixo da regiao e dias do cliente sem data em comum (ate "
                   f"{PRAZO_MAX_DESVIO_CLIENTE_DIAS} dias depois do dia da regiao) a partir de {data.isoformat()}: "
                   f"vale o dia da regiao ({so_regiao.isoformat()}).")
    return so_regiao, regra_so_regiao


def agendamento_automatico(servico_existente, horario_mensagem, documento, data_saida,
                           inicio_rodada, mapa_horarios, ajustes_manuais, db_path=None,
                           lancado_em=None):
    """(inicio, fim) ISO da data automática. Data NOVA só na CRIAÇÃO do serviço: o pipeline reprocessa
    os not_assigned toda rodada, então serviço que já existe nunca ganha nem muda data (se a data dele
    é automática, repete a mesma pra o payload não sair sem data)."""
    if servico_existente:
        return _data_automatica_ja_gravada(servico_existente, db_path)
    if inicio_rodada is None or inicio_rodada.date() < A_PARTIR_DE:
        return None
    data_d = data_automatica(inicio_rodada, data_saida, lancado_em=lancado_em)
    # cliente que não recebe naquele dia da semana: vai pro próximo dia em que recebe
    data_d = proximo_dia_atendido(data_d, dias_efetivos(documento, ajustes_manuais or {}), feriados.eh_dia_util)
    data = data_d.strftime("%d/%m/%Y")
    ini, fim = janela_automatica(horario_mensagem, documento, mapa_horarios, ajustes_manuais)
    par = (_converter_data_para_iso(f"{data} {ini}"), _converter_data_para_iso(f"{data} {fim}"))
    return par if all(par) else None


def _texto_agendado_automatico(payload: dict) -> str:
    ini, fim = payload["scheduled_start"], payload.get("scheduled_end") or payload["scheduled_start"]
    return (f"agendado automaticamente pra {ini[8:10]}/{ini[5:7]} ({ini[11:16]}-{fim[11:16]})")


def registrar_data_automatica(servico: dict, scheduled_start: str, db_path=None) -> int:
    """Marca a data como AUTOMATICO (não vira dedicado). Tolerante: falha só vai pro log."""
    try:
        from roteirizacao import registro_dia_fixo
        return registro_dia_fixo.registrar_origens(
            [{"servico": servico, "data": date.fromisoformat(scheduled_start[:10])}],
            registro_dia_fixo.ORIGEM_AUTOMATICO, db_path or registro_dia_fixo.DB_PATH)
    except Exception as e:
        logger.warning(f"  data automática não registrada ({e})")
        return 0


# ── Pedido sem servico na Vuupt (planejamento.fonte_pool = stokki) ─────────────
# Plano docs/superpowers/plans/2026-11-26-pool-direto-da-stokki.md (Task 4): com a chave ligada o
# pedido nasce so no nucleo; o servico na Vuupt so e criado ao enviar a rota (materializacao).

ACAO_NUCLEO_SEM_SERVICO = "nucleo_sem_servico"   # acao gravada no nucleo (dados_json)
ACAO_GRAVADO_NUCLEO = "gravado_nucleo"           # acao do resultado da rodada

# status do nucleo -> status no formato da Vuupt (o resto do processar_pedido le o da Vuupt)
_STATUS_NUCLEO_PARA_VUUPT = {"ABERTO": "not_assigned", "CANCELADO": "canceled", "RETIRADA": "canceled",
                             "EM_ROTA": "assigned", "ENTREGUE": "done", "INSUCESSO": "done"}


def _pedido_sem_servico(config_app: dict | None, codigo_ps: str):
    """(sem_servico, servico_existente). sem_servico=True: fonte stokki e o pedido nao tem servico
    na Vuupt segundo o nucleo (linha sem vuupt_service_id, ou pedido novo); servico_existente e a
    linha do nucleo no formato de pool.pedido_para_servico (None = pedido novo). Pedido que ja tem
    servico segue o caminho antigo (atualiza o servico existente). Nunca chama a Vuupt."""
    from nucleo import pool
    if pool.fonte_pool(config_app) != pool.FONTE_STOKKI:
        return False, None
    from nucleo.pedidos import buscar_pedido, nasceu_sem_servico
    try:
        linha = buscar_pedido(codigo_ps)
    except Exception as e:
        raise RuntimeError(f"nucleo indisponivel pra conferir o pedido (fonte stokki, nada enviado): {e}") from e
    if linha is None:
        return True, None
    if linha["vuupt_service_id"] is not None:
        return False, None
    servico = pool.pedido_para_servico(linha)
    servico["status"] = _STATUS_NUCLEO_PARA_VUUPT.get(linha["status"], str(linha["status"]).lower())
    # linha sem id que nao nasceu sem servico (servico renomeado/apagado, pulado antigo): fica fora do pool
    servico["_nasceu_sem_servico"] = nasceu_sem_servico(linha)
    return True, servico


def _em_rota_enviada(servico: dict | None) -> bool:
    """O servico esta not_assigned na Vuupt mas ja esta em rota enviada (sem aceite do motorista)?
    Pelo nosso banco (nucleo/em_rota.py), 01/12: o pipeline cancelava o servico de pedido em rota
    sem tira-lo da rota. Nunca levanta; sem conseguir ler, vale o comportamento de sempre."""
    from nucleo import em_rota
    return em_rota.servico_em_rota_agora(servico)


def _avisar_retirada(config_app: dict | None, evento: dict) -> None:
    """WhatsApp do grupo da logistica (Hugo, 04/12). Nunca levanta: o aviso nao pode derrubar a rodada."""
    try:
        import notificar_whatsapp
        notificar_whatsapp.avisar_retirada(evento, config_app or {})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"  {evento.get('codigo')}: aviso de retirada ({evento.get('tipo')}) nao enviado: {e}")


def _retirar_da_rota_enviada(vuupt, config_app: dict | None, codigo_ps: str, servico: dict, nome_transp: str,
                             resultado: dict) -> None:
    """Virou retirada com o pedido em rota ja enviada (sem aceite do motorista): o sistema tira sozinho e
    avisa a logistica (Hugo, 04/12, decisao 2). O nucleo fecha como RETIRADA, o pedido sai da rota e o
    servico e cancelado (roteirizacao/fechar_pedido.retirar_de_rota_enviada). Nao saiu (rota iniciada,
    Vuupt recusou...) = pede revisao e o aviso leva o motivo."""
    evento = {"codigo": codigo_ps, "transportadora": nome_transp}
    try:
        token = ((config_app or {}).get("vuupt_api") or {}).get("token")
        if not token:
            raise RuntimeError("token da Vuupt ausente no config")
        from nucleo import banco as nucleo_banco
        from roteirizacao import fechar_pedido
        r = fechar_pedido.retirar_de_rota_enviada(token, codigo_ps, servico,
                                                  f"virou retirada no galpao via {nome_transp}",
                                                  nucleo_banco.ORIGEM_PIPELINE, vuupt)
    except Exception as e:
        r = {"ok": False, "erro": str(e), "rota": None, "motorista": None, "rota_cancelada": False, "aviso": ""}
    evento.update(rota=r.get("rota"), motorista=r.get("motorista"))
    if r["ok"]:
        resultado["observacao"] += (f" Pedido fechado: RETIRADA no nucleo; saiu da rota {r.get('rota')}"
                                    + (" (rota cancelada: era o único pedido)" if r.get("rota_cancelada") else "")
                                    + "." + (f" {r['aviso']}." if r.get("aviso") else ""))
        _avisar_retirada(config_app, {**evento, "tipo": "TIRADO_DA_ROTA",
                                      "rota_cancelada": bool(r.get("rota_cancelada"))})
        return
    resultado["requer_revisao"] = True
    resultado["observacao"] += (f" Serviço {servico['id']} está em rota enviada e NÃO saiu sozinho "
                                f"({r['erro']}) -- tirar da rota à mão.")
    _avisar_retirada(config_app, {**evento, "tipo": "NAO_SAIU_DA_ROTA", "erro": r["erro"]})


def _reabrir_se_era_retirada(config_app: dict | None, codigo_ps: str, sem_servico: bool, status_vuupt: str,
                             status_livre: str, nome_transp: str, modo_teste: bool, resultado: dict) -> str | None:
    """Retirada que voltou a ser entrega na Stokki: o nucleo reabre sozinho e avisa a logistica (Hugo,
    04/12, decisao 3). Devolve:
      - None: o pedido nao estava RETIRADA no nucleo (ou nada foi feito);
      - "segue": reaberto; o fluxo normal da rodada continua (pedido sem servico, ou servico ainda vivo);
      - "sem_servico": o servico antigo esta cancelado na Vuupt; a linha voltou SEM servico (id sintetico no
        pool) e o servico novo nasce no envio. So com fonte stokki: com fonte vuupt nao ha onde o pedido
        sem servico aparecer, entao fica a revisao de sempre (pulado_cancelado_vuupt)."""
    try:
        from nucleo import banco as nucleo_banco, pool
        from nucleo.pedidos import buscar_pedido, reabrir_retirada
        linha = buscar_pedido(codigo_ps)
        if linha is None or linha["status"] != nucleo_banco.PEDIDO_RETIRADA:
            return None
        servico_cancelado = not sem_servico and status_vuupt == "canceled"
        if not sem_servico and status_vuupt not in ("canceled", status_livre):
            return None
        if servico_cancelado and pool.fonte_pool(config_app) != pool.FONTE_STOKKI:
            return None
        if modo_teste:
            logger.info(f"  [TESTE] {codigo_ps}: voltou a ser entrega -- reabriria no nucleo o pedido que estava RETIRADA.")
            return None
        if not reabrir_retirada(codigo_ps, f"voltou a ser entrega na Stokki (transportadora: {nome_transp})",
                                nucleo_banco.ORIGEM_PIPELINE, desvincular_servico=servico_cancelado):
            return None
    except Exception as e:
        resultado["requer_revisao"] = True
        resultado["observacao"] += f" Pedido estava RETIRADA e voltou a ser entrega, mas o nucleo nao reabriu ({e})."
        return None
    resultado["observacao"] += (" Estava RETIRADA e voltou a ser entrega: reaberto no nucleo"
                                + (" sem servico (o servico novo nasce no envio da rota)." if servico_cancelado
                                   else "."))
    logger.info(f"  {codigo_ps}: estava RETIRADA e voltou a ser entrega ({nome_transp}): reaberto no nucleo")
    _avisar_retirada(config_app, {"tipo": "REABERTO", "codigo": codigo_ps, "transportadora": nome_transp})
    return "sem_servico" if servico_cancelado else "segue"


def _fechar_com_servico(vuupt, codigo_ps: str, service_id: int, status: str, motivo: str,
                        resultado: dict) -> None:
    """Cancelado na Stokki / virou retirada, pedido COM servico not_assigned na Vuupt e fora de rota
    enviada. O nucleo manda (Hugo, 04/12, PS-45879): primeiro o pedido fecha no nucleo (`status`
    CANCELADO ou RETIRADA) e a parada sai dos rascunhos nao enviados; so depois o servico e cancelado na
    Vuupt. Antes so a Vuupt era cancelada: o rascunho ficava com a parada e a rota inteira era recusada
    no envio. Nucleo indisponivel = Vuupt intocada (a proxima rodada tenta de novo)."""
    try:
        from nucleo import banco as nucleo_banco
        from roteirizacao import fechar_pedido
        r = fechar_pedido.fechar_pelo_nucleo(codigo_ps, service_id, status, motivo, nucleo_banco.ORIGEM_PIPELINE)
    except Exception as e:
        resultado["requer_revisao"] = True
        resultado["observacao"] += (f" Falha ao fechar o pedido no nucleo ({e}): serviço {service_id} NÃO foi "
                                    f"cancelado na VUUPT -- a próxima rodada tenta de novo.")
        return
    if r["fechou"] or r["ja_estava"]:
        resultado["observacao"] += f" Pedido fechado: {status} no nucleo."
    else:
        resultado["observacao"] += (f" Nucleo nao fechou o pedido (linha {r['status_nucleo'] or 'inexistente'} "
                                    f"pra este servico).")
    if r["rascunhos"]:
        resultado["observacao"] += f" Tirado dos rascunhos {r['rascunhos']}."
    try:
        vuupt.cancelar_servico_oficial(service_id)
        resultado["observacao"] += f" Serviço {service_id} cancelado na VUUPT."
    except Exception as e:
        resultado["requer_revisao"] = True
        resultado["observacao"] += (f" Falha ao cancelar o serviço {service_id} "
                                    f"na VUUPT ({e}) -- cancelar à mão.")


def _fechar_sem_servico(codigo_ps: str, id_sintetico: int, motivo: str, modo_teste: bool,
                        resultado: dict, status: str = "CANCELADO") -> None:
    """Cancelado na Stokki / virou retirada, pedido sem servico na Vuupt: CANCELADO (ou RETIRADA) no nucleo
    (o equivalente ao cancelar_servico_oficial do caminho antigo) e fora dos rascunhos nao enviados
    (mesmo helper do conferir_pool), senao o envio criaria servico de pedido fechado."""
    if modo_teste:
        logger.info(f"  [TESTE] {codigo_ps}: {motivo} -- fecharia ({status}) no nucleo o pedido sem servico na Vuupt.")
        return
    try:
        from nucleo.pedidos import cancelar_sem_servico
        from nucleo import banco as nucleo_banco
        if not cancelar_sem_servico(codigo_ps, motivo, nucleo_banco.ORIGEM_PIPELINE, status=status):
            from nucleo.pedidos import buscar_pedido
            agora = buscar_pedido(codigo_ps) or {}
            resultado["requer_revisao"] = True
            if agora.get("vuupt_service_id") is None and agora.get("status") == "ABERTO":
                # linha orfa (servico renomeado/agrupado/apagado na Vuupt, pulado antigo): nunca fecha local
                resultado["observacao"] += (" Linha sem servico na Vuupt que nao nasceu sem servico (servico "
                                            "agrupado/renomeado/apagado na Vuupt ou pulado antigo): nao fechada no "
                                            "nucleo -- conferir na Vuupt e cancelar pela operacao.")
                logger.warning(f"  {codigo_ps}: {motivo}, mas a linha sem servico nao e legitima: nao fechada "
                               f"local, pede revisao (operacao)")
                return
            # mudou entre a leitura e o cancelamento (ganhou servico num envio, ou saiu de ABERTO)
            resultado["observacao"] += (f" Pedido mudou no nucleo antes de fechar (servico "
                                        f"{agora.get('vuupt_service_id') or '-'}, status {agora.get('status') or '-'}): "
                                        f"nao fechado -- conferir e cancelar a mao (na Vuupt, se tem servico).")
            logger.warning(f"  {codigo_ps}: {motivo}, mas o pedido sem servico mudou antes de fechar no nucleo "
                           f"(servico {agora.get('vuupt_service_id') or '-'}, status {agora.get('status') or '-'}): "
                           f"pede revisao")
            return
        resultado["observacao"] += f" Pedido sem servico na Vuupt fechado ({status}) no nucleo."
    except Exception as e:
        resultado["requer_revisao"] = True
        resultado["observacao"] += f" Falha ao fechar no nucleo o pedido sem servico ({e}) -- fechar a mao."
        return
    try:
        from roteirizacao.conferir_pool import tirar_dos_rascunhos
        rascunhos = tirar_dos_rascunhos(id_sintetico)
        if rascunhos:
            resultado["observacao"] += f" Tirado dos rascunhos {rascunhos}."
    except Exception as e:
        resultado["requer_revisao"] = True
        resultado["observacao"] += (f" Falha ao tirar dos rascunhos a parada {id_sintetico} ({e}) "
                                    f"-- remover a mao no Planejamento.")


# ── Processamento de um pedido ─────────────────────────────────────────────────

def aplicar_alteracoes_do_cliente(
    codigo_ps: str,
    sender_id: int | None,
    documento_dest: str,
    endereco_resolvido: dict,
    horario_entrega: dict | None,
    conn=None,
    ajustes=None,
) -> tuple[dict, dict | None, tuple[float, float] | None]:
    """O que o cliente escolheu no portal vence o que a importacao extrai.
    Devolve (endereco, horario, coordenadas fixas ou None):
      - endereco vigente da alteracao APLICADA (so com sender_id) troca o da NF;
      - ajuste manual de horario do documento do destinatario troca o extraido.
    Falha ao ler as tabelas: aviso no log e segue com o da NF (nunca derruba)."""
    endereco, horario, coords = endereco_resolvido, horario_entrega, None
    if sender_id is not None:
        conn_propria = None
        try:
            if conn is None:
                conn = conn_propria = alteracoes_entrega.conectar()
            vigente = alteracoes_entrega.endereco_vigente(conn, codigo_ps, sender_id)
        except Exception as e:
            vigente = None
            logger.warning(f"  {codigo_ps}: falha ao ler alteracao de entrega do cliente "
                           f"(segue com o endereco da NF): {e}")
        finally:
            if conn_propria is not None:
                conn_propria.close()
        if vigente:
            novo = vigente["endereco"]
            endereco = dict(endereco_resolvido)
            endereco.update({
                "logradouro":  f"{novo.get('logradouro', '')}, {novo.get('numero', '')}".strip(", "),
                "complemento": novo.get("complemento", ""),
                "bairro":      novo.get("bairro", ""),
                "cidade":      novo.get("municipio", ""),
                "uf":          novo.get("uf", ""),
                "cep":         novo.get("cep", ""),
            })
            if vigente.get("latitude") is not None and vigente.get("longitude") is not None:
                coords = (vigente["latitude"], vigente["longitude"])
            logger.info(f"  {codigo_ps}: endereco alterado pelo cliente no portal prevalece sobre o da NF.")
    try:
        if ajustes is None:
            ajustes = carregar_ajustes_manuais()
        doc = "".join(c for c in str(documento_dest or "") if c.isdigit())
        aj = ajustes.get(doc)
        if aj and aj.get("horario_atendimento_inicio") and aj.get("horario_atendimento_fim"):
            horario = {"inicio": aj["horario_atendimento_inicio"], "fim": aj["horario_atendimento_fim"]}
            logger.info(f"  {codigo_ps}: horario de recebimento do ajuste manual "
                        f"({horario['inicio']} as {horario['fim']}) prevalece sobre o extraido.")
    except Exception as e:
        logger.warning(f"  {codigo_ps}: falha ao ler ajuste manual de horario "
                       f"(segue com o extraido): {e}")
    return endereco, horario, coords


def processar_pedido(
    id_stokki: int,
    codigo_ps: str,
    sess_stokki: StokkiSession,
    catalogo: CatalogoTransportadoras,
    vuupt: VuuptClient,
    anthropic_api_key: str,
    modo_teste: bool,
    referencia: str = "",
    stkkc_id_emb: int | None = None,
    data_saida: str = "",
    lancado_em: datetime | None = None,
    google_maps_api_key: str = "",
    indice_xmls: dict | None = None,
    mapa_niveis: dict | None = None,
    conjunto_agendamento: set | None = None,
    config_email: dict | None = None,
    config_app: dict | None = None,
    mapa_horarios: dict | None = None,
    ajustes_manuais: dict | None = None,
    inicio_rodada: datetime | None = None,
    conn_alteracoes=None,
) -> dict:
    """
    Processa um único pedido: detalhe → endereço → VUUPT.
    Retorna dict com resultado: acao, fonte_endereco, requer_revisao, erro.
    Com planejamento.fonte_pool = stokki, pedido sem servico na Vuupt vai so pro nucleo
    (acao gravado_nucleo, nenhuma chamada a Vuupt); a fila do freshhub cria o servico depois
    (atender_fila_freshhub, `materializar`).
    """
    resultado = {
        "codigo_ps":      codigo_ps,
        "id_stokki":      id_stokki,
        "acao":           None,
        "fonte_endereco": None,
        "fonte_telefone": None,
        "fonte_tipo_carga": None,
        "fonte_nivel_complexidade": None,
        "tem_agendamento": None,
        "fonte_agendamento": None,
        "skill_aplicada": None,
        "volume_dimension_3": None,
        "requer_revisao": False,
        "observacao":     "",
        "referencia":     referencia,
        "erro":           None,
        # servico na Vuupt como ficou (criado, atualizado ou ja existente): a fila do freshhub
        # (--fila-freshhub, plano 1.2) devolve o id e o espelho ao sistema novo
        "vuupt_service_id": None,
        "servico_vuupt":  None,
    }

    try:
        # 0. Checagem ANTECIPADA de status no VUUPT — pedido do Hugo,
        # 31/07: evita geocodificar/resolver endereço/telefone/skill/
        # agendamento à toa pra pedidos que já saíram de 'not_assigned'
        # (atribuídos, em andamento, concluídos ou cancelados). Essa
        # checagem já existia, mas só rodava no FINAL (criar_ou_
        # atualizar_servico), depois de todo o trabalho caro já feito.
        #
        # 1ª camada: fingerprint local (instantâneo, sem rede). 'done'
        # fica marcado pra sempre; os outros status vencem em 12h e
        # voltam a ser conferidos (unassign devolve pro pool, 28/09).
        if ja_confirmado_atribuido(codigo_ps):
            resultado["acao"] = "pulado_atribuido"
            resultado["observacao"] = "Já confirmado fora de not_assigned em execução anterior (fingerprint)."
            return resultado

        # 2ª camada: se não está no fingerprint local (ou a marcação
        # venceu), confere rápido direto no VUUPT (1 consulta, sem
        # geocodificar nada) — se saiu de not_assigned, marca no
        # fingerprint e pula sem gastar mais nada.
        # Fonte stokki: pedido sem servico na Vuupt le a memoria do NUCLEO (data automatica,
        # dia fixo, status) em vez de consultar a Vuupt.
        sem_servico, servico_existente = _pedido_sem_servico(config_app, codigo_ps)
        if not sem_servico:
            servico_existente = vuupt.buscar_servico_por_code(codigo_ps)
        status_vuupt = (servico_existente or {}).get("status", "")
        # Serviço CANCELADO com o pedido ainda aberto na Stokki (28/09): não
        # entra no cache e segue até o desvio de RETIRADA -- é o caso do
        # reconciliar_pedidos_retirada.py, que cancela o serviço de entrega
        # de quem virou retirada (aí sai como ignorado_retirada, sem pedir
        # revisão). Se for ENTREGA, para logo depois com ação própria.
        cancelado_na_vuupt = status_vuupt == "canceled"
        if servico_existente and status_vuupt != vuupt.STATUS_ATUALIZAVEL and not cancelado_na_vuupt:
            resultado["acao"] = "pulado_atribuido"
            if sem_servico:
                resultado["observacao"] = f"Status no nucleo: {status_vuupt} (pedido sem servico na Vuupt)."
                return resultado
            marcar_atribuido(codigo_ps, status=status_vuupt)
            resultado["observacao"] = f"Status no VUUPT: {status_vuupt} (não é mais not_assigned)."
            resultado["vuupt_service_id"] = servico_existente.get("id")
            resultado["servico_vuupt"] = servico_existente
            return resultado

        # 1. Detalhe completo do pedido
        detalhe = stokki_pedidos.obter_detalhe(sess_stokki, id_stokki)

        # Cancelado na Stokki depois da listagem da rodada (Hugo, 18/11: PS-44507
        # cancelado 12:15, criado na Vuupt 12:17, foi pra rota e virou "não
        # coletado"). Não sobe; o serviço ainda not_assigned é cancelado na Vuupt
        # (o pedido sai da listagem de abertos, nenhuma rodada volta nele).
        if "cancel" in (detalhe.get("situacao") or "").lower():
            resultado["acao"] = "ignorado_cancelado_stokki"
            resultado["observacao"] = f"Cancelado na Stokki ({detalhe['situacao']}) -- não sobe pra VUUPT."
            if status_vuupt == vuupt.STATUS_ATUALIZAVEL:
                if sem_servico:
                    _fechar_sem_servico(codigo_ps, servico_existente["id"],
                                        f"cancelado na Stokki ({detalhe['situacao']})",
                                        modo_teste, resultado)
                elif _em_rota_enviada(servico_existente):
                    # o cancelar_cancelados_stokki (15 min) avisa a equipe do "cancelado, mas em rota"
                    resultado["observacao"] += (f" Serviço {servico_existente['id']} está em rota enviada "
                                                f"(sem aceite): não cancela sozinho.")
                elif modo_teste:
                    logger.info(f"  [TESTE] {codigo_ps}: cancelado na Stokki -- fecharia no nucleo e cancelaria "
                                f"o serviço {servico_existente['id']} (not_assigned) na VUUPT.")
                else:
                    _fechar_com_servico(vuupt, codigo_ps, servico_existente["id"], "CANCELADO",
                                        f"cancelado na Stokki ({detalhe['situacao']})", resultado)
            logger.info(f"  {codigo_ps}: {resultado['observacao']}")
            return resultado

        # 2. Resolução do endereço
        res_end = resolver_endereco_entrega(
            detalhe, catalogo, anthropic_api_key, google_maps_api_key)

        # Transportadora formal fora do cadastro: segura o pedido e pergunta ao
        # embarcador (retirada/redespacho/entrega). Antes da RETIRADA e do
        # aguardando_redespacho. Desligado = comportamento de sempre.
        if config_consulta(config_app or {})["ativo"]:
            segurar = _deve_segurar_por_transportadora(detalhe, res_end, servico_existente, catalogo)
            if segurar:
                nome_transp, cnpj_transp = segurar
                resultado["fonte_endereco"] = res_end.fonte
                resultado["requer_revisao"] = True
                resultado["observacao"] = (f"Transportadora {nome_transp} nova: aguardando resposta "
                                           f"do embarcador (retirada/redespacho/entrega).")
                resultado["acao"] = "aguardando_transportadora"
                if modo_teste:
                    logger.info(f"  [TESTE] {codigo_ps}: seguraria o pedido ate o embarcador responder "
                                f"sobre a transportadora {nome_transp} (nada gravado/enviado).")
                else:
                    _registrar_e_avisar_transportadora(
                        codigo_ps, detalhe, nome_transp, cnpj_transp,
                        stkkc_id_emb or detalhe.get("stkkc_id"), config_app or {})
                return resultado

        # Pedidos com transportadora RETIRADA (cliente retira / terceira
        # coleta no galpão) NUNCA sobem pra VUUPT (Hugo, 06/11 -- de 28/08
        # até aqui viravam serviço avulso "[RETIRADA]"; os que já estão lá
        # o acompanhar_retiradas.py segue fechando). Se a entrega já estava
        # na VUUPT e o pedido virou retirada depois, cancela enquanto ainda
        # está not_assigned -- antes de entrar em rota (o reconciliar_
        # pedidos_retirada.py faz o mesmo de 2 em 2 h, este é o atalho).
        if res_end.transportadora.get("tipo") == "RETIRADA":
            resultado["acao"] = "ignorado_retirada"
            resultado["fonte_endereco"] = "retirada_galpao"
            nome_transp = res_end.transportadora.get("nome") or "cliente"
            resultado["observacao"] = f"Retirada no galpão via {nome_transp} -- não sobe pra VUUPT."
            if status_vuupt == vuupt.STATUS_ATUALIZAVEL:
                if sem_servico:
                    _fechar_sem_servico(codigo_ps, servico_existente["id"],
                                        f"virou retirada no galpao via {nome_transp}",
                                        modo_teste, resultado, status="RETIRADA")
                elif _em_rota_enviada(servico_existente):
                    if modo_teste:
                        logger.info(f"  [TESTE] {codigo_ps}: RETIRADA em rota enviada -- tiraria o serviço "
                                    f"{servico_existente['id']} da rota e avisaria a logistica.")
                        resultado["observacao"] += (f" Serviço {servico_existente['id']} está em rota enviada "
                                                    f"(sem aceite): sairia da rota.")
                    else:
                        _retirar_da_rota_enviada(vuupt, config_app, codigo_ps, servico_existente, nome_transp,
                                                 resultado)
                elif modo_teste:
                    logger.info(f"  [TESTE] {codigo_ps}: RETIRADA -- fecharia no nucleo e cancelaria o serviço "
                                f"{servico_existente['id']} (not_assigned) na VUUPT.")
                else:
                    _fechar_com_servico(vuupt, codigo_ps, servico_existente["id"], "RETIRADA",
                                        f"virou retirada no galpao via {nome_transp}", resultado)
            logger.info(f"  {codigo_ps}: RETIRADA ({nome_transp}) -- ignorado. {resultado['observacao']}")
            return resultado

        # Nao e (mais) retirada. Se o nucleo tinha fechado o pedido como RETIRADA, ele reabre aqui.
        reaberto = _reabrir_se_era_retirada(
            config_app, codigo_ps, sem_servico, status_vuupt, vuupt.STATUS_ATUALIZAVEL,
            res_end.transportadora.get("nome") or "entrega", modo_teste, resultado)
        if reaberto == "sem_servico":
            resultado["acao"] = "reaberto_retirada"
            return resultado
        if reaberto == "segue" and cancelado_na_vuupt:
            # pedido sem servico: o "canceled" era so o RETIRADA do nucleo traduzido; agora esta ABERTO
            cancelado_na_vuupt = False
            status_vuupt = vuupt.STATUS_ATUALIZAVEL
            servico_existente["status"] = status_vuupt

        if cancelado_na_vuupt:
            # ENTREGA com serviço cancelado: não recria sozinho (o
            # cancelamento pode ter sido de propósito), mas não some junto
            # com os atribuídos -- ação própria, reportada em toda rodada.
            resultado["acao"] = "pulado_cancelado_vuupt"
            resultado["requer_revisao"] = True
            resultado["observacao"] = ("Serviço CANCELADO na VUUPT, mas o pedido segue aberto na Stokki "
                                       "-- conferir se deve voltar pra rota ou ser cancelado na Stokki.")
            if sem_servico:
                resultado["observacao"] = ("Pedido CANCELADO no nucleo (sem servico na Vuupt), mas segue aberto "
                                           "na Stokki -- conferir se deve voltar pra rota ou ser cancelado na Stokki.")
            return resultado

        # Local de Entrega fora da área atendida e sem redespacho conhecido
        # pra transportadora (pedido do Hugo, 10/08, caso #PS-36198): segura
        # o pedido (não importa no VUUPT) e notifica o embarcador pedindo
        # nome da transportadora + endereço de redespacho.
        if res_end.fonte == "aguardando_redespacho":
            resultado["fonte_endereco"] = res_end.fonte
            resultado["requer_revisao"] = True
            resultado["observacao"]     = res_end.observacao
            stkkc_id_final = stkkc_id_emb or detalhe.get("stkkc_id")
            dados_banco = _buscar_dados_embarcador_banco(stkkc_id_final) if stkkc_id_final else {}
            local_entrega = detalhe.get("local_entrega") or {}
            if modo_teste:
                logger.info(
                    f"  [TESTE] {codigo_ps}: exigiria solicitação de confirmação de "
                    f"redespacho (e-mail NÃO enviado em modo teste) — {res_end.observacao}"
                )
            elif dados_banco.get("notificar_email", True) and dados_banco.get("email"):
                enviado, motivo_email = redespacho_confirmacao.enviar_solicitacao(
                    pedido=codigo_ps,
                    nome_dest=detalhe.get("destino", {}).get("nome", ""),
                    cidade=local_entrega.get("cidade", ""),
                    uf=local_entrega.get("uf", ""),
                    nome_transportadora=res_end.transportadora.get("nome", ""),
                    email_emb=dados_banco.get("email", ""),
                    config_email=config_email or {},
                    cnpj_emb=dados_banco.get("cnpj_embarcador", ""),
                )
                if enviado:
                    logger.info(f"  {codigo_ps}: solicitação de confirmação de redespacho enviada.")
                elif motivo_email:
                    logger.debug(
                        f"  {codigo_ps}: solicitação de redespacho não enviada ({motivo_email})."
                    )
            resultado["acao"] = "aguardando_redespacho"
            return resultado

        resultado["fonte_endereco"] = res_end.fonte
        resultado["requer_revisao"] = res_end.requer_revisao
        resultado["observacao"]     = res_end.observacao

        if res_end.requer_revisao:
            logger.warning(
                f"  {codigo_ps}: requer revisão manual — {res_end.observacao}"
            )
        if res_end.horario_entrega:
            logger.info(
                f"  {codigo_ps}: horário de entrega detectado via mensagem — "
                f"{res_end.horario_entrega.get('inicio')} às {res_end.horario_entrega.get('fim')}"
                f" ({res_end.horario_entrega.get('observacao', '')})"
            )

        # 3. Monta payload do VUUPT
        # Referencia: vem da linha do aaData (modo lote) ou do detalhe (modo --pedido)
        ref_final = referencia or detalhe.get("referencia", "")
        stkkc_id_final = stkkc_id_emb or detalhe.get("stkkc_id")
        dados_banco = _buscar_dados_embarcador_banco(stkkc_id_final) if stkkc_id_final else {}

        # O que o cliente escolheu no portal (endereco/horario) vence o da NF
        # e o extraido; so neste caminho, que monta o payload da Vuupt.
        endereco_final, horario_final, coords_fixas = aplicar_alteracoes_do_cliente(
            codigo_ps, dados_banco.get("sender_id"),
            detalhe.get("destino", {}).get("documento", ""),
            res_end.endereco, res_end.horario_entrega,
            conn=conn_alteracoes, ajustes=ajustes_manuais)
        resultado["endereco_cliente_portal"] = endereco_final is not res_end.endereco

        # Skill do serviço: "{TipoCarga}-{Nível}". Tipo de carga
        # (Congelado/Seco/Refrigerado) é definido pelo EMBARCADOR — vem
        # direto de interno.habilidade (já confiável no banco, confirmado
        # com o Hugo, sem precisar de planilha). Nível de complexidade
        # (1-4) é do DESTINATÁRIO, via planilha (regras/complexidade_entrega).
        # Substitui o placeholder anterior (todas as skills da conta em
        # todo serviço). Em modo_teste, mantém o comportamento já
        # existente de não consultar a API (skill_ids vazio) — só a
        # classificação em si é resolvida, pra aparecer no log/auditoria.
        habilidade_bruta  = (dados_banco.get("habilidade", "") or "").strip().capitalize()
        tipo_carga        = habilidade_bruta if habilidade_bruta in TIPOS_CARGA_VALIDOS else TIPO_CARGA_PADRAO
        tipo_carga_encontrado = habilidade_bruta in TIPOS_CARGA_VALIDOS

        cnpj_destino = detalhe.get("destino", {}).get("documento", "")
        nivel, nivel_encontrado, nivel_requer_revisao = classificar_nivel(
            cnpj_destino, mapa_niveis or {})

        nome_skill = f"{tipo_carga}-{nivel}"
        # sem servico (fonte stokki): os ids das skills ficam pra materializacao (nao chama a Vuupt)
        skill_ids  = vuupt.skill_ids_por_nome(nome_skill) if not (modo_teste or sem_servico) else []

        resultado["skill_aplicada"]             = nome_skill
        resultado["fonte_tipo_carga"]           = "embarcador" if tipo_carga_encontrado else "padrao"
        resultado["fonte_nivel_complexidade"]   = "planilha" if nivel_encontrado else "padrao"

        if not tipo_carga_encontrado:
            logger.info(
                f"  {codigo_ps}: embarcador (stkkc_id={stkkc_id_final}) sem 'habilidade' "
                f"válida cadastrada em interno — aplicando tipo de carga padrão ({TIPO_CARGA_PADRAO})."
            )
        if nivel_requer_revisao:
            # CNPJ sem classificação na planilha: segue com nível padrão
            # (2) provisório, mas marcado para revisão manual (pedido do
            # Hugo, 10/08) — diferente de CPF, que aplica o padrão (1)
            # direto, sem exigir revisão.
            resultado["requer_revisao"] = True
            obs_nivel = (
                f"CNPJ do destinatário sem classificação de nível na planilha "
                f"de complexidade — aplicando nível padrão ({nivel}) provisoriamente, "
                f"requer classificação manual."
            )
            resultado["observacao"] = (
                f"{resultado['observacao']} {obs_nivel}".strip()
                if resultado["observacao"] else obs_nivel
            )
            logger.info(f"  {codigo_ps}: {obs_nivel}")
        elif not nivel_encontrado:
            logger.info(
                f"  {codigo_ps}: CPF do destinatário não encontrado na planilha "
                f"de complexidade — aplicando nível padrão ({nivel})."
            )

        # Agendamento — sem data informada, só entra no payload quando o
        # destinatário exige (cadastro clientes_agendamento) e, quando
        # exige, só com um horário de VERDADE: das mensagens da Stokki
        # (já veio confiável de res_end); senão, dispara a solicitação de
        # confirmação e o pedido fica SEM agendamento por enquanto
        # (pedido do Hugo, 29/07).
        scheduled_start_final = None
        scheduled_end_final = None
        fonte_agendamento = "nao_exigido"
        cnpj_destino_bruto = detalhe.get("destino", {}).get("documento", "")

        # Data de agendamento INFORMADA (portal, planilha, resposta de
        # e-mail) vale pra qualquer destinatário, exija agendamento no
        # cadastro ou não, e vem antes de tudo (pedido do Hugo, 28/09,
        # caso PS-40316: a data do portal era ignorada porque o
        # destinatário não estava marcado com AGENDA na BD_CLIENTES).
        confirmacao = buscar_confirmacao(codigo_ps)
        if confirmacao:
            scheduled_start_final = _converter_data_para_iso(
                f"{confirmacao['data']} {confirmacao['inicio']}")
            scheduled_end_final = _converter_data_para_iso(
                f"{confirmacao['data']} {confirmacao['fim']}")
            fonte_agendamento = "confirmado_email"
        elif tem_agendamento(cnpj_destino_bruto, conjunto_agendamento or set()):
            if res_end.horario_entrega:
                scheduled_start_final, scheduled_end_final = montar_agendamento(
                    data_saida, res_end.horario_entrega)
                fonte_agendamento = "mensagem_stokki"
            else:
                fonte_agendamento = "aguardando_confirmacao"
                resultado["requer_revisao"] = True
                if modo_teste:
                    logger.info(
                        f"  [TESTE] {codigo_ps}: exigiria solicitação de confirmação "
                        f"de agendamento (e-mail NÃO enviado em modo teste)."
                    )
                elif dados_banco.get("notificar_email", True) and dados_banco.get("email"):
                    enviado, motivo_email = enviar_solicitacao(
                        pedido=codigo_ps,
                        nome_dest=detalhe.get("destino", {}).get("nome", ""),
                        numero_nf=ref_final,
                        cnpj_dest=cnpj_destino_bruto,
                        cnpj_emb=dados_banco.get("cnpj_embarcador", ""),
                        email_emb=dados_banco.get("email", ""),
                        config_email=config_email or {},
                    )
                    if enviado:
                        logger.info(f"  {codigo_ps}: solicitação de confirmação de agendamento enviada.")
                    elif motivo_email:
                        logger.debug(
                            f"  {codigo_ps}: solicitação de agendamento não enviada ({motivo_email})."
                        )
                else:
                    logger.debug(
                        f"  {codigo_ps}: exige agendamento mas embarcador sem e-mail/"
                        f"notificação desativada — aguardando confirmação manual."
                    )
        else:
            # Sem agendamento de verdade: pedido NOVO nasce com a data do próximo
            # dia útil (pedido do Hugo, 02/11). Não é agendamento do cliente.
            try:
                automatico = agendamento_automatico(
                    servico_existente, res_end.horario_entrega, cnpj_destino_bruto, data_saida,
                    inicio_rodada, mapa_horarios or {}, ajustes_manuais or {},
                    lancado_em=lancado_em)
            except Exception as e:
                logger.warning(f"  {codigo_ps}: falha na data automática (segue sem data): {e}")
                automatico = None
            if automatico:
                scheduled_start_final, scheduled_end_final = automatico
                fonte_agendamento = FONTE_PROXIMO_DIA_UTIL

        resultado["tem_agendamento"] = fonte_agendamento not in ("nao_exigido", FONTE_PROXIMO_DIA_UTIL)
        resultado["fonte_agendamento"] = fonte_agendamento

        payload = montar_payload_vuupt(
            id_stokki=id_stokki,
            codigo_ps=codigo_ps,
            referencia=ref_final,
            detalhe=detalhe,
            endereco_resolvido=endereco_final,
            horario_entrega=horario_final,
            skill_ids=skill_ids,
            sender_id=dados_banco.get("sender_id"),
            apelido_embarcador=dados_banco.get("apelido", ""),
            data_saida=data_saida,
            indice_xmls=indice_xmls,
            scheduled_start_final=scheduled_start_final,
            scheduled_end_final=scheduled_end_final,
            fator_ponderado=dados_banco.get("fator_ponderado", 1.0),
        )
        resultado["fonte_telefone"] = payload.pop("_fonte_telefone", "stokki")
        resultado["volume_dimension_3"] = payload.get("dimension_3")

        # Regras de dia fixo de entrega (regioes_dia_fixo.py) valem também
        # pra data que já chega PRONTA na criação -- horário das mensagens
        # da Stokki ou confirmação por e-mail (pedido do Hugo, 13/08:
        # antes essas datas entravam às cegas; um pedido de Sorocaba
        # confirmado pra sexta ficava pra sexta, e Sorocaba só recebe às
        # terças). Se a data cai num dia sem entrega na região/galpão,
        # empurra pra próxima válida; o main() avisa o remetente no mesmo
        # e-mail do agendamento por dia fixo. Só notifica quando o VUUPT
        # ainda não tem essa data (servico_existente) -- o pipeline
        # reprocessa pedidos not_assigned toda rodada, e sem essa checagem
        # o remetente receberia o mesmo aviso em toda execução.
        # 28/09 (pedido do Hugo, caso PS-40316): data INFORMADA
        # (confirmado_email = portal/planilha/resposta) não passa mais por
        # aqui -- vale como veio. Segue valendo pra mensagem da Stokki, que
        # só traz HORÁRIO (a data ali é calculada por nós).
        if payload.get("scheduled_start") and fonte_agendamento != "confirmado_email":
            try:
                from roteirizacao.regioes_dia_fixo import descricao_dias
                data_original = date.fromisoformat(payload["scheduled_start"][:10])
                # data automatica: o dia fixo nao pode cair num dia que o cliente nao recebe
                dias_cliente = (dias_efetivos(cnpj_destino_bruto, ajustes_manuais or {})
                                if fonte_agendamento == FONTE_PROXIMO_DIA_UTIL else list(range(7)))
                data_final, regra = ajustar_dia_fixo_e_dias_do_cliente(
                    data_original, payload.get("customer", {}).get("address", ""), dias_cliente)
                if regra:
                    payload["scheduled_start"] = data_final.isoformat() + payload["scheduled_start"][10:]
                    if payload.get("scheduled_end"):
                        payload["scheduled_end"] = data_final.isoformat() + payload["scheduled_end"][10:]
                    logger.info(
                        f"  {codigo_ps}: agendamento {data_original.strftime('%d/%m')} cai fora dos dias de "
                        f"'{regra['nome']}' ({descricao_dias(regra)}) — ajustado pra "
                        f"{data_final.strftime('%d/%m/%Y')}."
                    )
                    data_ja_no_vuupt = ((servico_existente or {}).get("scheduled_start") or "")[:10]
                    if data_ja_no_vuupt != data_final.isoformat():
                        resultado["ajuste_dia_fixo"] = {
                            "code":  codigo_ps,
                            "title": payload.get("title", ""),
                            "sender_id": payload.get("sender_id"),
                            "regiao": regra["nome"],
                            "dias":  regra["dias"],
                            "data":  data_final.isoformat(),
                            "data_original": data_original.isoformat(),
                        }
            except Exception as e:
                logger.warning(f"  {codigo_ps}: falha ao validar dia fixo do agendamento "
                               f"(segue com a data original): {e}")

        # 3b. Geocodificação do endereço de entrega — lat/long entram em
        # DOIS níveis do payload (confirmado via debug/testar_coords_servico):
        #   - no serviço (topo): o pino do mapa usa a coordenada própria do
        #     serviço (campos latitude/longitude, que ficavam null);
        #   - no customer: alimenta o upsert do contato via
        #     resolver_customer_id, o fingerprint e a forma leve/completa.
        endereco_payload = payload.get("customer", {}).get("address", "")
        coords = coords_fixas or geocodificar(endereco_payload, google_maps_api_key)
        if coords:
            payload["latitude"]  = coords[0]
            payload["longitude"] = coords[1]
            payload["customer"]["latitude"]  = coords[0]
            payload["customer"]["longitude"] = coords[1]
            rotulo = "coordenadas gravadas do endereco do cliente (portal)" if coords_fixas else "geocodificado"
            logger.info(
                f"  {codigo_ps}: {rotulo} ({coords[0]:.6f}, {coords[1]:.6f})"
            )
        else:
            logger.info(
                f"  {codigo_ps}: sem coordenadas — VUUPT geocodificará por conta própria."
            )

        # 4. Cria ou atualiza no VUUPT
        if modo_teste:
            logger.info(f"  {codigo_ps}: [TESTE] payload montado, fonte={res_end.fonte}")
            resultado["acao"] = "simulado"
            if fonte_agendamento == FONTE_PROXIMO_DIA_UTIL and payload.get("scheduled_start"):
                logger.info(f"  {codigo_ps}: [TESTE] {_texto_agendado_automatico(payload)}")
        elif sem_servico:
            # Fonte stokki: grava so no nucleo (o servico na Vuupt nasce ao enviar a rota). Aqui o
            # nucleo e o unico registro do pedido: falha vira erro do pedido (a rodada seguinte tenta).
            payload["_skill_nome"] = nome_skill   # os ids das skills saem na materializacao
            from nucleo.pedidos import registrar_importacao
            try:
                registrar_importacao(payload, None, ACAO_NUCLEO_SEM_SERVICO)
            except Exception as e:
                raise RuntimeError(f"nao gravado no nucleo (fonte stokki, sem servico na Vuupt): {e}") from e
            resultado["acao"] = ACAO_GRAVADO_NUCLEO
            logger.info(f"  {codigo_ps}: gravado no nucleo, sem servico na Vuupt (endereco via "
                        f"{'cliente no portal' if resultado['endereco_cliente_portal'] else res_end.fonte})")
            if servico_existente is not None and not servico_existente.get("_nasceu_sem_servico"):
                # o pool e a materializacao recusam essa linha (criariam um 2o servico): sem revisao ela
                # sumiria calada do planejamento
                resultado["requer_revisao"] = True
                resultado["observacao"] = ((resultado.get("observacao") or "") +
                                           " Pedido ABERTO sem servico na Vuupt que nao nasceu sem servico (servico "
                                           "renomeado/apagado na Vuupt ou pulado pelo pipeline antigo): fica fora do "
                                           "pool -- conferir na Vuupt e criar/vincular o servico a mao.").strip()
                logger.warning(f"  {codigo_ps}: {resultado['observacao']}")
            # data automatica de pedido NOVO marcada AUTOMATICO (pelo codigo), senao vira data do
            # cliente e o pedido vira dedicado; pedido que ja estava no nucleo repete a mesma data
            if (servico_existente is None and fonte_agendamento == FONTE_PROXIMO_DIA_UTIL
                    and payload.get("scheduled_start")):
                registrar_data_automatica({"code": payload["code"]}, payload["scheduled_start"])
                logger.info(f"  {codigo_ps}: {_texto_agendado_automatico(payload)}")
        else:
            resposta_vuupt, acao = vuupt.criar_ou_atualizar_servico(payload)
            resultado["acao"] = acao
            # POST/PUT /services devolve {"service": {...}} ou o objeto direto; "pulado_sem_alteracao" devolve
            # None e o servico e o que ja existia (revisao 25/10: a fila do freshhub precisa do id nos dois casos)
            from nucleo.pedidos import servico_da_resposta
            servico = servico_da_resposta(resposta_vuupt) or servico_existente or {}
            if isinstance(servico, dict) and servico.get("id") is not None:
                resultado["vuupt_service_id"] = servico.get("id")
                resultado["servico_vuupt"] = servico
            logger.info(
                f"  {codigo_ps}: {acao} no VUUPT (endereço via {'cliente no portal' if resultado['endereco_cliente_portal'] else res_end.fonte})"
            )
            if (acao == "criado" and fonte_agendamento == FONTE_PROXIMO_DIA_UTIL
                    and resultado.get("vuupt_service_id")):
                try:
                    registrar_data_automatica(servico, payload["scheduled_start"])
                    logger.info(f"  {codigo_ps}: {_texto_agendado_automatico(payload)}")
                except Exception as e:
                    logger.warning(f"  {codigo_ps}: data automática não registrada ({e})")
            # Dual-write no núcleo próprio (Fase A do app de motoristas,
            # DOC_EXECUCAO_CLAUDE_APP_MOTORISTAS.md) -- best-effort: a VUUPT
            # já foi atualizada, falha aqui só vira aviso.
            try:
                from nucleo.pedidos import registrar_importacao
                registrar_importacao(payload, resposta_vuupt, acao)
            except Exception as e_nucleo:
                logger.warning(f"  {codigo_ps}: não espelhado no núcleo próprio ({e_nucleo}) -- VUUPT já atualizada, segue.")

    except Exception as e:
        resultado["erro"] = str(e)
        logger.error(f"  {codigo_ps}: erro — {e}")

    return resultado


# ── Fila de replica do sistema novo (plano 1.2 do freshhub, Task 6) ───────────

_CHAVES_ESPELHO = ("title", "address", "address_complement", "latitude", "longitude", "dimension_3", "note",
                   "customer_id", "scheduled_start", "scheduled_end", "created_at", "updated_at",
                   "recreated_order_origin_id", "sender_id")


def _espelho_para_freshhub(servico: dict | None) -> dict | None:
    """Servico da Vuupt no formato que o freshhub guarda em tentativa.servico_vuupt (a mesma forma que a
    carga de la monta do nucleo): cliente achatado, datas como a Vuupt devolve."""
    if not servico:
        return None
    customer = servico.get("customer") or {}
    espelho = {chave: servico.get(chave) for chave in _CHAVES_ESPELHO}
    espelho.update({
        "phone_number": customer.get("phone_number") or servico.get("phone_number"),
        "customer_name": customer.get("name"),
        "customer_code": customer.get("code"),
        "operating_hour_start": customer.get("operating_hour_start"),
        "operating_hour_end": customer.get("operating_hour_end"),
    })
    return espelho


class FalhaTransitoriaMaterializacao(Exception):
    """Falha tecnica ao criar o servico pela fila (rede, 429, 5xx): nao e recusa do pedido."""


def _materializar_para_fila(codigo: str, vuupt, config: dict) -> tuple[int | None, str]:
    """Fonte stokki: o pedido so estava no nucleo e a fila exige o id -> o servico nasce agora.
    (service_id, "") ou (None, motivo da recusa de regra); falha tecnica levanta
    FalhaTransitoriaMaterializacao (atender_fila_freshhub nao devolve erro: o item volta em 1 h)."""
    from nucleo import materializar
    res = materializar.materializar_servicos([{"code": codigo}], vuupt, config)
    sid = next(iter(res.ok.values()), None)
    if sid:
        return sid, ""
    if res.transitorios:
        raise FalhaTransitoriaMaterializacao(next(iter(res.transitorios.values())))
    return None, next(iter(res.falhas.values()), "servico nao criado na Vuupt")


def atender_fila_freshhub(cliente, processar, *, modo_teste: bool, limite: int = 50,
                          buscar_servico=None, materializar=None) -> list[dict]:
    """Pendentes de destino vuupt na fila de replica do sistema novo: pra cada um roda o MESMO
    processar_pedido do pipeline (`processar(id_stokki, codigo)`: payload, geocodificacao,
    criar_ou_atualizar_servico idempotente por code, registrar_importacao) e devolve o id do servico e o
    espelho; erro de um item vira resultado com erro e o lote segue. Servico que ja existia sem alteracao
    (pipeline normal chegou antes) volta sem id do processar: `buscar_servico(codigo)` (vuupt.
    buscar_servico_por_code) acha o existente e a fila devolve ok. Em modo teste simula e NAO devolve
    (o item volta a pendente na API em 1 h). `cliente` None = freshhub_api sem configurar, nada a fazer.
    Fonte stokki: o processar so grava no nucleo (gravado_nucleo, sem id) e `materializar(codigo)` ->
    (service_id | None, motivo) cria o servico na Vuupt (nucleo/materializar.py); falha volta com o motivo."""
    if cliente is None:
        return []
    try:
        itens = cliente.pendentes("vuupt", limite=limite)
    except Exception as e:  # noqa: BLE001 - API nova fora nao derruba a rodada do pipeline
        logger.error(f"fila do freshhub indisponivel, nada atendido nesta rodada: {e}")
        return []
    saida: list[dict] = []
    for item in itens:
        dados = item.get("dados") or {}
        codigo = str(dados.get("codigo") or item.get("codigo") or "").lstrip("#").upper()
        id_stokki = dados.get("id_stokki")
        ident = item.get("id")
        def _devolver(*args, **kw) -> bool:
            # a API nova fora no POST do resultado nao derruba o lote: o item fica 'enviado' e volta a
            # pendente em 1 h (reprocesso da fila), quando o servico ja existente e devolvido pela busca
            try:
                cliente.resultado(*args, **kw)
                return True
            except Exception as e:  # noqa: BLE001
                logger.error(f"  fila freshhub {ident} ({codigo}): resultado nao devolvido a API nova ({e})")
                return False

        if not id_stokki:
            logger.warning(f"  fila freshhub {ident} ({codigo}): sem id_stokki nos dados, devolvido com erro")
            if not modo_teste:
                _devolver(ident, False, erro="sem id_stokki nos dados da replica")
            saida.append({"id": ident, "codigo": codigo, "ok": False, "vuupt_service_id": None, "acao": None})
            continue
        try:
            res = processar(int(id_stokki), codigo)
        except Exception as e:  # noqa: BLE001 - o item falha sozinho
            res = {"acao": None, "erro": str(e), "vuupt_service_id": None, "servico_vuupt": None, "observacao": ""}
        sid = res.get("vuupt_service_id")
        servico = res.get("servico_vuupt")
        if (sid is None and not res.get("erro") and materializar is not None
                and res.get("acao") == ACAO_GRAVADO_NUCLEO):
            try:
                sid, motivo = materializar(codigo)
            except FalhaTransitoriaMaterializacao as e:
                # falha tecnica (rede, 429, 5xx) nao e erro do pedido: nada devolvido, o item fica
                # 'enviado' e volta a pendente na API nova em 1 h (proxima rodada tenta de novo)
                logger.warning(f"  fila freshhub {ident} ({codigo}): falha tecnica ao criar o servico na Vuupt "
                               f"({e}); nada devolvido, volta na proxima rodada")
                saida.append({"id": ident, "codigo": codigo, "ok": False, "vuupt_service_id": None,
                              "acao": res.get("acao")})
                continue
            except Exception as e:  # noqa: BLE001 - o item falha sozinho
                sid, motivo = None, str(e)
            if sid is None:
                res["erro"] = f"servico nao criado na Vuupt: {motivo}"
            elif buscar_servico is not None:
                try:
                    servico = buscar_servico(codigo)   # espelho pro sistema novo (best-effort)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"  fila freshhub {ident} ({codigo}): espelho do servico {sid} nao lido ({e})")
        if sid is None and not res.get("erro") and buscar_servico is not None:
            # pulado_sem_alteracao / pulado pelo fingerprint: o servico existe, so nao foi tocado agora
            try:
                existente = buscar_servico(codigo)
            except Exception as e:  # noqa: BLE001
                existente = None
                logger.warning(f"  fila freshhub {ident} ({codigo}): busca do servico existente falhou ({e})")
            if existente and existente.get("id") is not None:
                sid, servico = existente.get("id"), existente
        ok = not res.get("erro") and sid is not None
        devolvido = False
        if modo_teste:
            logger.info(f"  [TESTE] fila freshhub {ident} ({codigo}): {res.get('acao')} (nada devolvido)")
        elif ok:
            devolvido = _devolver(ident, True, resultado={"vuupt_service_id": sid, "acao": res.get("acao"),
                                                         "servico": _espelho_para_freshhub(servico)})
        else:
            erro = res.get("erro") or f"sem servico na Vuupt: {res.get('acao')} {res.get('observacao') or ''}".strip()
            _devolver(ident, False, erro=erro)
        saida.append({"id": ident, "codigo": codigo, "ok": bool(ok) and devolvido,
                      "vuupt_service_id": sid, "acao": res.get("acao")})
    if itens:
        feitos = sum(1 for s in saida if s["ok"])
        logger.info(f"Fila do freshhub: {len(itens)} item(ns), {feitos} com servico devolvido"
                    + (" [MODO TESTE: nada devolvido]" if modo_teste else ""))
    return saida


# ── Orquestrador principal ─────────────────────────────────────────────────────

def coletar_abertos(sess_stokki, config: dict) -> tuple[list, bool]:
    """Pedidos abertos na Stokki das 4 fontes da rodada sem filtro (prioritários em qualquer status
    aberto, Aguardando Transportador, Estação de Impressão, em aberto/separação/conferência dos
    outros). Devolve (linhas, completa): completa=False se alguma fonte falhou. Usada pela importação
    e pelo --so-status (botão "Status Stokki" do planejamento, Hugo 09/11)."""
    completa = True
    linhas_ids_vistos: set[int] = set()
    linhas: list = []

    # Fonte 1: embarcadores prioritários — todos os pedidos abertos
    for id_emb, nome_emb in EMBARCADORES_IMPORTAR_ABERTOS.items():
        for status in STATUSES_EM_ABERTO:
            try:
                for linha in stokki_pedidos.iterar_todos_pedidos(
                    sess_stokki, status=status, cliente=id_emb, pausa_entre_paginas=0.3
                ):
                    id_ = stokki_pedidos.extrair_id_da_linha(linha)
                    if id_ and id_ not in linhas_ids_vistos:
                        linhas_ids_vistos.add(id_)
                        if isinstance(linha, dict):
                            linha["_fonte"] = "prioritario"
                            linha["_status_stokki"] = status
                        linhas.append(linha)
            except Exception as e:
                completa = False
                logger.warning(f"Erro ao buscar {nome_emb!r} status={status!r}: {e}")
    logger.info(f"Embarcadores prioritários: {len(linhas)} pedido(s) coletado(s).")

    # Fonte 2: todos os outros — apenas Aguardando Transportador
    n_antes = len(linhas)
    for linha in stokki_pedidos.iterar_todos_pedidos(
        sess_stokki, status=STATUS_AGUARDANDO_TRANSPORTADOR
    ):
        id_ = stokki_pedidos.extrair_id_da_linha(linha)
        if id_ and id_ not in linhas_ids_vistos:
            # Passa a linha inteira: o filtro decide pelo #stkkc-NN
            # do campo 'client' (achado 28/09, nome parecido caía fora).
            if not _embarcador_prioritario(linha):
                linhas_ids_vistos.add(id_)
                if isinstance(linha, dict):
                    linha["_fonte"] = "aguardando_transportador"
                    linha["_status_stokki"] = STATUS_AGUARDANDO_TRANSPORTADOR
                linhas.append(linha)
    logger.info(f"Aguardando Transportador (outros embarcadores): "
                f"{len(linhas) - n_antes} pedido(s) adicionados.")

    # Fonte 3: Estação de Impressão — pedidos em espera
    n_antes2 = len(linhas)
    try:
        em_espera = listar_pedidos_em_espera(config)
        for p in em_espera:
            id_ = p["id_stokki"]
            if id_ and id_ not in linhas_ids_vistos:
                linhas_ids_vistos.add(id_)
                # Converte para o formato de linha esperado pelo pipeline
                linhas.append({
                    "id": f'<a href="/show/{id_}">{id_}</a>',
                    "client": p["cliente"],
                    "carrier": "",
                    "destination": "",
                    "_codigo_ps": p["codigo_ps"].lstrip("#"),
                    "_fonte": "estacao_impressao",
                    "_status_stokki": "Em espera",
                })
    except Exception as e:
        completa = False
        logger.warning(f"Erro ao buscar pedidos da Estação de Impressão: {e}")
    logger.info(f"Estação de Impressão: {len(linhas) - n_antes2} pedido(s) adicionados.")

    # Fonte 4 (Hugo, 09/11): os outros embarcadores também entram na Vuupt em aberto, em separação e
    # em conferência, pra poderem ser roteirizados antes do galpão terminar (só "Em espera" barra a rota,
    # nucleo/prontidao_stokki.py). "On hold" continua de fora pra esses. Vem DEPOIS da Estação de
    # Impressão: pedido que ela já trouxe fica com "Em espera" (barrado na rota), como antes.
    n_antes = len(linhas)
    for status in STATUSES_OUTROS_ANTES_DO_TRANSPORTADOR:
        try:
            for linha in stokki_pedidos.iterar_todos_pedidos(
                sess_stokki, status=status, pausa_entre_paginas=0.3
            ):
                id_ = stokki_pedidos.extrair_id_da_linha(linha)
                if id_ and id_ not in linhas_ids_vistos and not _embarcador_prioritario(linha):
                    linhas_ids_vistos.add(id_)
                    if isinstance(linha, dict):
                        linha["_fonte"] = "em_separacao"
                        linha["_status_stokki"] = status
                    linhas.append(linha)
        except Exception as e:
            completa = False
            logger.warning(f"Erro ao buscar outros embarcadores status={status!r}: {e}")
    logger.info(f"Em aberto/separação/conferência (outros embarcadores): "
                f"{len(linhas) - n_antes} pedido(s) adicionados.")
    return linhas, completa


def _registrar_retrato_vigia(linhas: list, resultados: list[dict], completa: bool,
                             preservar_acao: bool = False) -> bool:
    """Best-effort: falha aqui nunca derruba a importação (devolve False)."""
    try:
        from vigia.banco import registrar_listagem_stokki
        por_codigo = {(r.get("codigo_ps") or "").lstrip("#").upper(): r for r in resultados}
        itens = []
        for linha in linhas:
            codigo = stokki_pedidos.extrair_codigo_ps_da_linha(linha)
            if not codigo:
                continue
            r = por_codigo.get(codigo.lstrip("#").upper(), {})
            cliente = re.sub(r"#stkkc-\d+", "", re.sub(r"<[^>]+>", "", str(
                linha.get("client", "") if isinstance(linha, dict) else ""))).strip()
            itens.append({
                "codigo": codigo,
                "id_stokki": stokki_pedidos.extrair_id_da_linha(linha),
                "embarcador": cliente,
                "status_stokki": linha.get("_status_stokki") if isinstance(linha, dict) else None,
                "fonte": linha.get("_fonte") if isinstance(linha, dict) else None,
                "acao": "erro" if r.get("erro") else r.get("acao"),
                "observacao": r.get("erro") or r.get("observacao"),
            })
        registrar_listagem_stokki(itens, completa, preservar_acao=preservar_acao)
        logger.info(f"Vigia: retrato de {len(itens)} pedido(s) aberto(s) gravado "
                    f"({'completo' if completa else 'parcial -- ninguém sai do retrato'}).")
        return True
    except Exception as e:
        logger.warning(f"Vigia: retrato dos pedidos abertos não gravado: {e}")
        return False


# Rodada de hora em hora durante o dia (Hugo, 28/09, "com o cuidado da
# concorrência"): a sessão da Stokki é única e um login novo derruba o
# outro. A rodada horária espera quem está usando (mesma regra do login da
# StokkiSession) e, se ainda estiver ocupado, DESISTE -- a próxima é em 1h.
DONO_TRAVA_HORARIO = "pipeline-horario"
DONO_TRAVA_SEQUENCIA = "pipeline"
TTL_TRAVA_HORARIO_S = 20 * 60


def _obter_trava_horario() -> bool:
    from stokki import sessao_uso
    # 05/10 (Hugo): fila -- espera a vez sem limite, por ordem de chegada
    # (principal, ou a reserva se ela vagar antes).
    if not sessao_uso.adquirir(DONO_TRAVA_HORARIO, ttl_segundos=TTL_TRAVA_HORARIO_S,
                               esperar_segundos=None, alternativa=True):
        logger.info(f"Rodada horária adiada: Stokki em uso ({sessao_uso.em_uso()}).")
        return False
    return True


def _renovar_trava(dono: str) -> None:
    try:
        from stokki import sessao_uso
        sessao_uso.renovar(dono, TTL_TRAVA_HORARIO_S)
    except Exception as e:
        logger.warning(f"Renovação da trava da Stokki falhou: {e}")


def _estacao_impressao_horaria(modo_teste: bool) -> None:
    """22/10 (Hugo): a Estação de Impressão também roda de hora em hora,
    antes da importação -- pedido faturado esperava até a próxima sequência
    (16h/18h/22h). O que ela move vira 'Aguardando Transportador' e entra
    nesta mesma rodada. Falha aqui não para a importação: se o pedido ficar
    parado, o vigia_fila_impressao.py avisa."""
    try:
        r = imprimir_pedidos_pendentes(_carregar_config(), dry_run=modo_teste)
        logger.info(f"Estação de Impressão (horária): {r['processados']}/{r['pendentes']} processado(s)"
                    + (f", falhas {r['falhas']}" if r["falhas"] else ""))
    except Exception as e:
        logger.error(f"Estação de Impressão (horária) falhou: {e}")


def main_horario(modo_teste: bool = False, fila_freshhub: bool = False) -> None:
    if not _obter_trava_horario():
        return
    # Início da rodada (corte das 14h da data automática) logo depois da trava e
    # ANTES da Estação de Impressão, que pode levar 10+ min e empurraria a
    # rodada das 14h05 pra D+2 (revisão final, 02/11).
    inicio_rodada = datetime.now(timezone(timedelta(hours=-3)))
    from stokki import sessao_uso
    try:
        _estacao_impressao_horaria(modo_teste)
        _renovar_trava(DONO_TRAVA_HORARIO)
        main(modo_teste=modo_teste, dono_trava=DONO_TRAVA_HORARIO, fila_freshhub=fila_freshhub,
             inicio_rodada=inicio_rodada)
    finally:
        sessao_uso.liberar(DONO_TRAVA_HORARIO)


DONO_TRAVA_STATUS = "pipeline-status"
ESPERA_TRAVA_STATUS_S = 30 * 60


def main_status(modo_teste: bool = False) -> None:
    """--so-status (botão "Status Stokki" do planejamento, Hugo 09/11): relê na Stokki só a situação
    dos pedidos abertos (as mesmas 4 fontes da importação) e regrava o retrato vigia_stokki_abertos,
    que o pool, o selo da rota e o envio do rascunho leem. Não cria nem altera nada na Vuupt nem na
    Stokki. Espera a vez na sessão até 30 min; modo teste só lista."""
    from stokki import sessao_uso
    if not sessao_uso.adquirir(DONO_TRAVA_STATUS, ttl_segundos=TTL_TRAVA_HORARIO_S,
                               esperar_segundos=ESPERA_TRAVA_STATUS_S, alternativa=True):
        raise RuntimeError(f"Stokki ocupada por '{sessao_uso.em_uso()}' há mais de "
                           f"{ESPERA_TRAVA_STATUS_S // 60} min -- status não atualizado.")
    try:
        inicio = time.monotonic()
        config = _carregar_config()
        linhas, completa = coletar_abertos(StokkiSession(config), config)
        contagem: dict[str, int] = {}
        for linha in linhas:
            status = (linha.get("_status_stokki") if isinstance(linha, dict) else None) or "?"
            contagem[status] = contagem.get(status, 0) + 1
        logger.info(f"Status Stokki: {len(linhas)} pedido(s) aberto(s) -- "
                    + ", ".join(f"{k}: {v}" for k, v in sorted(contagem.items()))
                    + ("" if completa else " [alguma fonte falhou: ninguém sai do retrato]"))
        if modo_teste:
            logger.info("[MODO TESTE] retrato não gravado.")
        elif not _registrar_retrato_vigia(linhas, [], completa, preservar_acao=True):
            raise RuntimeError("Retrato da Stokki não gravado (ver aviso acima).")
        logger.info(f"Status Stokki concluído em {time.monotonic() - inicio:.0f}s.")
    finally:
        sessao_uso.liberar(DONO_TRAVA_STATUS)


DONO_TRAVA_NOVOS = "pipeline-novos"
ESPERA_TRAVA_NOVOS_S = 4 * 60   # menos que os 5 min do timer: a rodada seguinte tenta de novo


def filtrar_novos(linhas: list) -> list:
    """Pedidos que a importação ainda não viu: fora do retrato da Stokki (vigia_stokki_abertos) e fora
    do núcleo. Quem já passou por uma rodada (importado, ignorado ou com erro) fica pra rodada completa,
    que é quem atualiza e tenta de novo."""
    from nucleo.pedidos import buscar_pedido
    from vigia import banco as vigia_banco
    conn = vigia_banco.conectar()
    try:
        no_retrato = {r["codigo"] for r in conn.execute("SELECT codigo FROM vigia_stokki_abertos")}
    finally:
        conn.close()
    novos = []
    for linha in linhas:
        codigo = stokki_pedidos.extrair_codigo_ps_da_linha(linha)
        if codigo and vigia_banco.normalizar(codigo) not in no_retrato and buscar_pedido(codigo) is None:
            novos.append(linha)
    return novos


def main_novos(modo_teste: bool = False) -> None:
    """--so-novos (timer de 5 min e botão Atualizar do planejamento, Hugo 30/11: "os pedidos entram no
    planejamento assim que forem lançados na Stokki"): lista os abertos (as 4 fontes da importação),
    importa SÓ os que ainda não foram vistos e regrava a situação de todos no retrato, sem tirar
    ninguém dele. Stokki ocupada por mais de 4 min: desiste, a próxima rodada tenta."""
    from stokki import sessao_uso
    dono = f"{DONO_TRAVA_NOVOS}:{os.getpid()}"   # por processo: timer e botão não dividem a mesma vez
    if not sessao_uso.adquirir(dono, ttl_segundos=TTL_TRAVA_HORARIO_S, esperar_segundos=ESPERA_TRAVA_NOVOS_S):
        logger.info(f"Busca de pedidos novos adiada: Stokki em uso ({sessao_uso.em_uso()}).")
        return
    try:
        config = _carregar_config()
        linhas, _ = coletar_abertos(StokkiSession(config), config)
        novos = filtrar_novos(linhas)
        logger.info(f"Pedidos novos: {len(novos)} de {len(linhas)} aberto(s) na Stokki"
                    + (": " + ", ".join(str(stokki_pedidos.extrair_codigo_ps_da_linha(l)) for l in novos)
                       if novos else "."))
        resultados = main(modo_teste=modo_teste, dono_trava=dono, linhas_prontas=novos) if novos else []
        if modo_teste:
            logger.info("[MODO TESTE] retrato não gravado.")
        else:
            # completa=False de propósito: de 5 em 5 min, duas listagens seguidas com uma fonte vazia
            # fechariam pedido que continua aberto (ver registrar_listagem_stokki)
            _registrar_retrato_vigia(linhas, resultados or [], False, preservar_acao=True)
    finally:
        sessao_uso.liberar(dono)


def main(modo_teste: bool = False, filtro_pedido: str = "", filtro_embarcador: str = "",
         filtro_statuses: list[str] | None = None, dono_trava: str | None = None,
         fila_freshhub: bool = False, inicio_rodada: datetime | None = None,
         linhas_prontas: list | None = None):
    """linhas_prontas (--so-novos): linhas da listagem já coletadas e filtradas por quem chama; a
    coleta e o retrato do vigia ficam com ele. Devolve os resultados por pedido."""
    # Início da rodada (corte das 14h da data automática). A rodada horária
    # passa o horário que o main_horario pegou logo depois da trava (antes da
    # Estação de Impressão); os outros chamadores usam o do 1º main(). A espera
    # da trava da Stokki abaixo (sessao_uso.adquirir) conta como processamento:
    # a chamada recursiva mantém este valor (revisão final, 02/11).
    if inicio_rodada is None:
        inicio_rodada = datetime.now(timezone(timedelta(hours=-3)))
    # Rodada completa fora do --horario (sequências, painel): entra na fila
    # da Stokki e espera a vez até 2h (Hugo, 05/10). Sem a vez, desiste
    # SEM logar por cima de ninguém -- o erro vai pro resumo da sequência
    # (executar_tudo marca a etapa como erro e o aviso sai).
    if dono_trava is None and not (filtro_pedido or filtro_embarcador):
        from stokki import sessao_uso
        if not sessao_uso.adquirir(DONO_TRAVA_SEQUENCIA, ttl_segundos=TTL_TRAVA_HORARIO_S,
                                   esperar_segundos=sessao_uso.ESPERA_MAXIMA_SEGUNDOS, alternativa=True):
            raise RuntimeError(f"Stokki ocupada por '{sessao_uso.em_uso()}' há mais de "
                               f"{sessao_uso.ESPERA_MAXIMA_SEGUNDOS // 3600}h -- importação desistiu pra não "
                               f"derrubar quem está usando.")
        try:
            return main(modo_teste=modo_teste, filtro_statuses=filtro_statuses,
                        dono_trava=DONO_TRAVA_SEQUENCIA, fila_freshhub=fila_freshhub,
                        inicio_rodada=inicio_rodada)
        finally:
            sessao_uso.liberar(DONO_TRAVA_SEQUENCIA)

    inicio_execucao = time.monotonic()
    logger.info(
        f"{'[MODO TESTE] ' if modo_teste else ''}Pipeline iniciado."
    )

    config           = _carregar_config()
    anthropic_key    = config.get("anthropic", {}).get("api_key", "")
    vuupt_token      = config.get("vuupt_api", {}).get("token", "")
    gmaps_key        = config.get("google_maps", {}).get("api_key", "")

    # Índice de XMLs de NF-e (fonte da verdade do telefone do destinatário
    # — a Stokki corta o último dígito de celulares). Caminho configurável
    # em config.yaml: importacao_email.pasta_xmls_processados (aponta pra
    # pasta onde o outro projeto, agente_importacao_stokki, arquiva os XMLs
    # já importados). Se ausente/pasta não existe, índice fica vazio e o
    # pipeline cai no comportamento seguro de sempre (telefone da Stokki,
    # ou vazio se tiver cara de cortado).
    pasta_xmls = config.get("importacao_email", {}).get("pasta_xmls_processados", "")
    indice_xmls = indexar_xmls(pasta_xmls) if pasta_xmls else {}

    # Nível de complexidade de entrega (destinatário) — o tipo de carga
    # (Congelado/Seco/Refrigerado) vem do embarcador, direto do banco
    # (interno.habilidade, já confiável — ver _buscar_dados_embarcador_banco),
    # não de planilha. Caminho configurável em config.yaml:
    # complexidade_entrega.planilha. Ausente/não encontrada: {} — todo
    # destinatário cai no nível padrão (1), sem travar o pipeline.
    caminho_niveis = config.get("complexidade_entrega", {}).get("planilha", "")
    mapa_niveis = carregar_niveis(caminho_niveis)

    # Janela de horário do destinatário + início da rodada, pra data automática
    # de pedido novo sem agendamento (pedido do Hugo, 02/11).
    try:
        mapa_horarios = carregar_horarios(caminho_niveis)
        ajustes_manuais = carregar_ajustes_manuais()
    except Exception as e:
        logger.warning(f"Horários do destinatário indisponíveis para a data automática ({e}) — seguem vazios.")
        mapa_horarios, ajustes_manuais = {}, {}

    # Cadastro de clientes (destinatário, por CNPJ/CPF) que exigem
    # agendamento real de entrega. Caminho configurável em config.yaml:
    # clientes_agendamento.planilha. Ausente/não encontrada: set() —
    # nenhum pedido recebe agendamento (comportamento seguro por
    # padrão — não assume agendamento pra ninguém sem o cadastro).
    caminho_agendamento = config.get("clientes_agendamento", {}).get("planilha", "")
    conjunto_agendamento = carregar_clientes_agendamento(caminho_agendamento)

    if not vuupt_token:
        raise SystemExit("Token do VUUPT não configurado em config.yaml (vuupt_api.token).")

    # Carrega catálogo de transportadoras
    catalogo = CatalogoTransportadoras.carregar_do_banco(DB_PATH)
    conflitos = catalogo.listar_conflitos()
    if conflitos:
        logger.warning(
            f"Cadastro de transportadoras tem {len(conflitos)} conflito(s) a resolver: {conflitos}"
        )

    # Resolve filtro de embarcador (stkkc_id ou parte do nome)
    filtro_stkkc_id: int | None = None
    filtro_cliente_api: str = ""  # ID para o parametro client= da listagem
    if filtro_embarcador:
        if filtro_embarcador.isdigit():
            filtro_stkkc_id = int(filtro_embarcador)
            filtro_cliente_api = filtro_embarcador
            logger.info(f"Filtro de embarcador: stkkc_id={filtro_stkkc_id}")
        else:
            # Busca por nome no banco (regras/embarcadores.py -- compartilhado
            # com inventario.py)
            stkkc_id_encontrado = resolver_stkkc_id_por_nome(filtro_embarcador, DB_PATH)
            if stkkc_id_encontrado is not None:
                filtro_stkkc_id = stkkc_id_encontrado
                filtro_cliente_api = str(stkkc_id_encontrado)
                logger.info(f"Filtro de embarcador: '{filtro_embarcador}' -> stkkc_id={filtro_stkkc_id}")
            else:
                raise SystemExit(f"Embarcador '{filtro_embarcador}' não encontrado no banco.")

    # Retrato dos pedidos abertos pro vigia (vigia/banco.py): só vale como
    # listagem COMPLETA se nenhuma fonte falhou (senão "fecharia" pedido
    # que continua aberto).
    listagem_completa = not (filtro_pedido or filtro_embarcador)

    # Inicia sessoes
    sess_stokki = StokkiSession(config)
    vuupt = VuuptClient(vuupt_token)

    # Alteracoes do cliente no portal: conexao aberta UMA vez por rodada (falha aqui nao para a
    # importacao: processar_pedido segue com a NF). Os ajustes manuais ja foram lidos acima.
    conn_alteracoes = None
    try:
        conn_alteracoes = alteracoes_entrega.conectar()
        atexit.register(conn_alteracoes.close)
    except Exception as e:
        logger.warning(f"Alteracoes do cliente indisponiveis nesta rodada (segue com a NF): {e}")

    # Fila de replica do sistema novo (plano 1.2): mesmo processar_pedido, mesma sessao da Stokki e mesma
    # trava da rodada; roda DEPOIS dos pedidos da Stokki (o pipeline normal pode ja ter criado o servico;
    # criar_ou_atualizar_servico e idempotente por code e a fila so devolve o id)
    def _materializar_pela_fila(codigo: str):
        return _materializar_para_fila(codigo, vuupt, config)

    def _atender_fila():
        if not fila_freshhub:
            return
        from nucleo import freshhub_client
        cliente = freshhub_client.de_config(config)
        if cliente is None:
            logger.info("--fila-freshhub sem freshhub_api.url/token no config.yaml: nada a atender.")
            return
        atender_fila_freshhub(
            cliente,
            lambda id_stokki, codigo: processar_pedido(
                id_stokki=id_stokki, codigo_ps=codigo, sess_stokki=sess_stokki, catalogo=catalogo, vuupt=vuupt,
                anthropic_api_key=anthropic_key, modo_teste=modo_teste, google_maps_api_key=gmaps_key,
                indice_xmls=indice_xmls, mapa_niveis=mapa_niveis, conjunto_agendamento=conjunto_agendamento,
                config_email=config.get("email", {}), config_app=config,
                mapa_horarios=mapa_horarios, ajustes_manuais=ajustes_manuais, inicio_rodada=inicio_rodada,
                conn_alteracoes=conn_alteracoes),
            modo_teste=modo_teste, buscar_servico=vuupt.buscar_servico_por_code,
            materializar=_materializar_pela_fila)

    # Lista pedidos
    # ── Coleta pedidos das fontes relevantes ──────────────────────────────────
    if linhas_prontas is not None:
        linhas = linhas_prontas
    elif filtro_pedido:
        # Modo pedido único: extrai o ID numérico do código e vai direto
        # pro show/{id} — a busca por texto no endpoint de listagem não
        # funciona por código de pedido (confirmado via debug_busca.py).
        import re as _re
        codigo = filtro_pedido.lstrip("#").upper()
        # Primeira sequência de dígitos (não a última): 'PS-36327-R1'
        # com r'(\d+)$' viraria id 1 -- pedido errado na Stokki.
        m = _re.search(r"(\d+)", codigo)
        if not m:
            raise SystemExit(f"Não foi possível extrair ID numérico de: {filtro_pedido!r}")
        id_stokki = int(m.group(1))
        logger.info(f"Pedido específico: {codigo} (id={id_stokki})")
        linhas = [{"id": f'<a href="/show/{id_stokki}">{id_stokki}</a>',
                   "destination": "", "carrier": "", "client": "",
                   "_codigo_ps": codigo}]
    elif filtro_embarcador:
        # Modo embarcador específico: busca os status abertos para esse embarcador
        # (todos os 5 por padrão, ou só os informados via filtro_statuses)
        statuses_busca = filtro_statuses or STATUSES_EM_ABERTO
        linhas_ids_vistos: set[int] = set()
        linhas: list = []
        for status in statuses_busca:
            try:
                for linha in stokki_pedidos.iterar_todos_pedidos(
                    sess_stokki, status=status, cliente=filtro_cliente_api, pausa_entre_paginas=0.3
                ):
                    id_ = stokki_pedidos.extrair_id_da_linha(linha)
                    if id_ and id_ not in linhas_ids_vistos:
                        linhas_ids_vistos.add(id_)
                        linhas.append(linha)
            except Exception as e:
                logger.warning(f"Erro ao buscar embarcador status={status!r}: {e}")
        logger.info(
            f"Embarcador stkkc_id={filtro_stkkc_id}: {len(linhas)} pedido(s) em aberto."
        )
    else:
        linhas, completa_fontes = coletar_abertos(sess_stokki, config)
        listagem_completa = listagem_completa and completa_fontes
        logger.info(f"Total: {len(linhas)} pedido(s) a processar.")

    if not linhas:
        logger.info("Nenhum pedido encontrado.")
        if not (filtro_pedido or filtro_embarcador or modo_teste):
            _registrar_retrato_vigia([], [], listagem_completa)
        registrar_execucao(
            modo_teste=modo_teste,
            filtro=filtro_pedido or filtro_embarcador or "",
            resultados=[],
            duracao_seg=time.monotonic() - inicio_execucao,
        )
        _atender_fila()
        return

    # Processa
    resultados = []
    for i, linha in enumerate(linhas, 1):
        id_stokki  = stokki_pedidos.extrair_id_da_linha(linha)
        codigo_ps  = stokki_pedidos.extrair_codigo_ps_da_linha(linha)
        referencia = stokki_pedidos.extrair_referencia_da_linha(linha)

        # Data de saída (expedition_date) — vem limpa (DD/MM/YYYY) na
        # listagem; ausente nas linhas sintéticas (--pedido, Estação de
        # Impressão), caso em que o agendamento cai no próximo dia útil.
        data_saida = ""
        if isinstance(linha, dict):
            data_saida = re.sub(r"<[^>]+>", "", str(linha.get("expedition_date", ""))).strip()
        lancado_em = _lancado_em_da_linha(linha)

        # stkkc_id do embarcador para lookup no banco
        stkkc_id_emb = None
        if isinstance(linha, dict):
            client_html = str(linha.get("client", ""))
            m = re.search(r"#stkkc-(\d+)", client_html)
            if m:
                stkkc_id_emb = int(m.group(1))

        if not id_stokki:
            logger.warning(f"  Linha {i}: não foi possível extrair ID — pulando.")
            continue

        logger.info(f"[{i}/{len(linhas)}] {codigo_ps} (id={id_stokki})"
                    + (f" ref={referencia}" if referencia else ""))

        res = processar_pedido(
            id_stokki=id_stokki,
            codigo_ps=codigo_ps,
            sess_stokki=sess_stokki,
            catalogo=catalogo,
            vuupt=vuupt,
            anthropic_api_key=anthropic_key,
            modo_teste=modo_teste,
            referencia=referencia,
            stkkc_id_emb=stkkc_id_emb,
            data_saida=data_saida,
            lancado_em=lancado_em,
            google_maps_api_key=gmaps_key,
            indice_xmls=indice_xmls,
            mapa_niveis=mapa_niveis,
            conjunto_agendamento=conjunto_agendamento,
            config_email=config.get("email", {}),
            config_app=config,
            mapa_horarios=mapa_horarios,
            ajustes_manuais=ajustes_manuais,
            inicio_rodada=inicio_rodada,
            conn_alteracoes=conn_alteracoes,
        )
        res["fonte_coleta"] = (
            linha.get("_fonte", "manual") if isinstance(linha, dict) else "manual"
        )
        _liberar_parado_transportadora(res, config, modo_teste)
        resultados.append(res)

        if dono_trava and i % 20 == 0:
            _renovar_trava(dono_trava)

        if i < len(linhas):
            time.sleep(PAUSA_ENTRE_PEDIDOS)

    # Resumo
    ok      = [r for r in resultados if not r["erro"]]
    erros   = [r for r in resultados if r["erro"]]
    revisao = [r for r in ok if r["requer_revisao"]]

    logger.info("=" * 60)
    logger.info(f"RESUMO: {len(resultados)} processado(s)")
    logger.info(f"  OK: {len(ok)} | Erros: {len(erros)} | Revisão manual: {len(revisao)}")

    fontes = {}
    for r in ok:
        f = r["fonte_endereco"] or "desconhecida"
        fontes[f] = fontes.get(f, 0) + 1
    for fonte, qtd in sorted(fontes.items()):
        logger.info(f"  Fonte '{fonte}': {qtd}")

    if erros:
        logger.warning(f"Pedidos com erro:")
        for r in erros:
            logger.warning(f"  {r['codigo_ps']}: {r['erro']}")
    if revisao:
        logger.warning(f"Pedidos que requerem revisão manual:")
        for r in revisao:
            logger.warning(f"  {r['codigo_ps']}: {r['observacao'][:80]}")

    # Datas movidas pelo dia fixo na criação (pedido do Hugo, 13/08):
    # avisa os remetentes no mesmo e-mail do agendamento por dia fixo
    # (1 e-mail por remetente, com data original e data ajustada).
    ajustes_dia_fixo = [r["ajuste_dia_fixo"] for r in resultados if r.get("ajuste_dia_fixo")]
    if ajustes_dia_fixo:
        try:
            from roteirizacao.notificar_agendamento_dia_fixo import notificar_agendamentos_dia_fixo
            itens = [{
                "servico": {"code": a["code"], "title": a["title"], "sender_id": a["sender_id"]},
                "regiao": a["regiao"],
                "dias":   a["dias"],
                "data":   date.fromisoformat(a["data"]),
                "data_original": date.fromisoformat(a["data_original"]),
            } for a in ajustes_dia_fixo]
            # a chave-mestra é só o fallback; a tela de Notificações vale por cima
            resultado_aviso = notificar_agendamentos_dia_fixo(
                itens, config.get("email", {}), modo_teste=modo_teste,
                mestra=notificacoes_automaticas_ativas(config))
            logger.info(f"Notificação de ajuste por dia fixo: {resultado_aviso}")
        except Exception as e:
            logger.warning(f"Falha ao notificar ajustes de dia fixo (não afeta a importação): {e}")

    # Auditoria da execução: JSONL + CSV por pedido + STATUS_IMPORTACAO.md
    registrar_execucao(
        modo_teste=modo_teste,
        filtro=filtro_pedido or filtro_embarcador or ("pedidos novos" if linhas_prontas is not None else ""),
        resultados=resultados,
        duracao_seg=time.monotonic() - inicio_execucao,
    )

    # Retrato pro vigia (Hugo, 28/09): quem está aberto na Stokki e o que o
    # pipeline fez com cada um. Só em rodada sem filtro e de verdade (o
    # modo teste gravaria acao 'simulado' como motivo).
    if not (filtro_pedido or filtro_embarcador or modo_teste or linhas_prontas is not None):
        _registrar_retrato_vigia(linhas, resultados, listagem_completa)

    _atender_fila()
    return resultados


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Agente Stokki Eventos — Pipeline principal")
    parser.add_argument("--modo-teste", action="store_true",
                        help="Simula sem gravar nada no VUUPT")
    parser.add_argument("--pedido", metavar="PS-XXXXX",
                        help="Processa somente um pedido específico")
    parser.add_argument("--embarcador", metavar="ID_OU_NOME",
                        help="Processa somente pedidos de um embarcador (stkkc_id ou parte do nome)")
    parser.add_argument("--status", action="append", metavar="STATUS",
                        choices=STATUSES_EM_ABERTO,
                        help="Restringe a busca (só com --embarcador) a status específico(s) do "
                             "Stokki. Repita a flag para vários. Padrão: todos os 5 status abertos. "
                             f"Valores válidos: {', '.join(STATUSES_EM_ABERTO)}")
    parser.add_argument("--horario", action="store_true",
                        help="Rodada horária do timer: espera a vez na sessão da Stokki e desiste "
                             "se continuar ocupada (a próxima é em 1h).")
    parser.add_argument("--so-status", action="store_true",
                        help="Só relê a situação dos pedidos abertos na Stokki e regrava o retrato "
                             "(vigia_stokki_abertos); não importa nada pra Vuupt.")
    parser.add_argument("--so-novos", action="store_true",
                        help="Importa só os pedidos que ainda não passaram pela importação e regrava a "
                             "situação dos abertos (timer de 5 min e botão Atualizar do planejamento).")
    parser.add_argument("--fila-freshhub", action="store_true",
                        help="Depois dos pedidos da Stokki, atende a fila de replica do sistema novo "
                             "(destino vuupt): cria o serviço na Vuupt pelo id da Stokki e devolve o id. "
                             "Precisa de freshhub_api.url/token no config.yaml.")
    args = parser.parse_args()

    if args.so_status:
        main_status(modo_teste=args.modo_teste)
    elif args.so_novos:
        main_novos(modo_teste=args.modo_teste)
    elif args.horario:
        main_horario(modo_teste=args.modo_teste, fila_freshhub=args.fila_freshhub)
    else:
        main(modo_teste=args.modo_teste, filtro_pedido=args.pedido or "",
             filtro_embarcador=args.embarcador or "", filtro_statuses=args.status,
             fila_freshhub=args.fila_freshhub)

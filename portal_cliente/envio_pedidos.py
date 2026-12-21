# -*- coding: utf-8 -*-
"""
portal_cliente/envio_pedidos.py

Máscara de envio de pedidos (pedido do Hugo, 08/09/2026): o embarcador (ou
a equipe Fresh Log em nome dele) sobe os XMLs das NF-e pelo portal, a
gente valida, guarda o XML original numa tabela própria e enfileira a
criação do pedido na Stokki (worker: enviar_stokki.py). É a primeira
camada do "sistema próprio por cima da infra da Stokki".

Tabelas (dados/dados.db):
  portal_envios          -- um por NF-e (chave única): dados extraídos do
                            XML, caminho do XML original, status da fila,
                            resposta da Stokki, horário/agendamento do
                            destinatário, código PS-xxxxx quando conciliado.
  portal_destinatarios   -- horário de recebimento (e flag de agendamento)
                            por CNPJ/CPF de destinatário, POR embarcador --
                            perguntado uma vez só (decisão do Hugo, item 8).
  portal_solicitacoes    -- cancelar / tirar da rota (em espera) /
                            reagendar / reenviar pedidos por parte do
                            cliente (item 12); o que não dá pra aplicar
                            sozinho vira pendência pra operação, com e-mail.
  portal_clientes_envio  -- parâmetros do wizard da Stokki por embarcador
                            (regra de transformação do XML, armazém, tipo
                            de transporte, embalagem). client_id vem de
                            interno.stkkc_id.

Status da fila (portal_envios.status):
  NA_FILA -> ENVIANDO -> CRIADO | ERRO | DUPLICADO ; CANCELADO (antes de ir)
  CRIADO/DUPLICADO -> CANCELANDO -> CANCELADO | CRIADO (precisa da operação)  (06/10)

Origem do pedido (portal_envios.origem), 09/09/2026:
  xml       -- NF-e (fluxo original); chave_nfe é a chave de acesso real.
  planilha  -- pedido do Hugo, 09/09: o cliente sobe uma planilha
               .xlsx/.xls no modelo Fresh Log (uma linha por item; linhas
               com o mesmo "Pedido" viram um pedido só). Não há NF-e:
               chave_nfe recebe uma chave sintética PLANILHA-<cnpj>-<ref>
               (só pra dedupe), os itens ficam em itens_json e o worker
               cria na Stokki pelo wizard de importação por Excel
               (inventory/outbound/create/excel -- um xlsx SKU/Quantidade/
               Valor Unitário por pedido + destinatário/PO/data no form).
"""
import hashlib
import io
import json
import logging
import re
import secrets
import sqlite3
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
for _p in (_RAIZ, Path(__file__).parent):  # painel importa como portal_cliente.envio_pedidos
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chaves_sistema  # noqa: E402
import endereco_entrega  # noqa: E402
import transportadora_envio  # noqa: E402
from nucleo.fluxo_embarcador import FLUXOS, ROTULOS as FLUXO_ROTULOS  # noqa: E402

logger = logging.getLogger(__name__)

DB_PATH = _RAIZ / "dados" / "dados.db"
PASTA_XMLS = _RAIZ / "dados" / "portal_envios"
PASTA_TEMP = PASTA_XMLS / "_temporarios"
TEMP_VALIDADE_SEGUNDOS = 2 * 3600
DIAS_LISTAGEM = 30
MAX_PRODUTOS_NFE = 300   # produtos da nota na prévia (indicação de lote)

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
NS = {"nfe": NS_NFE}

STATUS_NA_FILA = "NA_FILA"
STATUS_ENVIANDO = "ENVIANDO"
STATUS_CRIADO = "CRIADO"
STATUS_ERRO = "ERRO"
STATUS_DUPLICADO = "DUPLICADO"
STATUS_CANCELADO = "CANCELADO"
STATUS_CANCELANDO = "CANCELANDO"   # cancelamento pedido pelo cliente, worker ainda vai executar (06/10)
STATUS_EM_ESPERA_CLIENTE = "EM_ESPERA_CLIENTE"   # segurado a pedido do cliente (27/10); linha em pedidos_pausados_cliente
STATUS_RETOMANDO = "RETOMANDO"   # cliente pediu pra retomar, falta a operacao/worker soltar a pausa
# Área não atendida (Hugo, 23/09): não vai pra Stokki até a equipe liberar
# no /atendimento do painel. O worker só pega NA_FILA, então fica parado.
STATUS_AGUARDANDO_LIBERACAO = "AGUARDANDO_LIBERACAO"
DIAS_MAX_AGENDAMENTO = 120  # teto da data escolhida pelo cliente (reagendar e retomar)
STATUS_ABERTOS = (STATUS_NA_FILA, STATUS_ENVIANDO, STATUS_AGUARDANDO_LIBERACAO)
ROTULOS_STATUS = {
    STATUS_NA_FILA: "Na fila",
    STATUS_ENVIANDO: "Enviando à Stokki",
    STATUS_CRIADO: "Criado na Stokki",
    STATUS_ERRO: "Erro",
    STATUS_DUPLICADO: "Já existia na Stokki",
    STATUS_CANCELADO: "Cancelado",
    STATUS_CANCELANDO: "Cancelando",
    STATUS_EM_ESPERA_CLIENTE: "Em espera (a seu pedido)",
    STATUS_RETOMANDO: "Retomando",
    STATUS_AGUARDANDO_LIBERACAO: "Aguardando liberação",
}
MOTIVOS_BLOQUEIO = {"fora_sp": "fora do estado de SP", "sp_nao_atendido": "fora da área atendida em SP"}

ORIGEM_XML = "xml"
ORIGEM_PLANILHA = "planilha"

# Pedido do cliente pra retomar um pedido em espera (28/10): o worker le essas colunas
COLUNAS_RETOMAR = {"retomar_modo": "TEXT", "retomar_data": "TEXT",
                   "retomar_hora_inicio": "TEXT", "retomar_hora_fim": "TEXT"}
MODOS_RETOMAR = ("proxima_rota", "agendamento")

TIPOS_SOLICITACAO = ("cancelar", "em_espera", "reagendar", "reenviar")
ROTULOS_SOLICITACAO = {
    "cancelar": "Cancelamento",
    "em_espera": "Tirar da rota (em espera)",
    "reagendar": "Reagendamento",
    "reenviar": "Reenvio",
    "alterar_endereco": "Alteração do endereço de entrega",
}

# Regras de transformação do XML (as MESMAS do importador por e-mail,
# agente_importacao_stokki/etapa2_processamento_xml/processar_xml.py) --
# decisão do Hugo, item 7: manter as existentes, novas só quando precisar.
REGRAS_XML = {
    "nenhuma": "XML como veio",
    "emporio_quatro_estrelas": "Consolida os itens num único produto (Quatro Estrelas)",
    "muai": "Converte itens em KG pra caixas (Muai)",
    "maiz": "Tira a barra do código do produto, 1/014 vira 1014 (Maíz Food)",
}
REGRAS_PADRAO_POR_STKKC = {98: "emporio_quatro_estrelas", 99: "muai", 93: "maiz"}


class ErroEnvio(Exception):
    pass


# Dedicado por data fora do dia fixo (Hugo, 03/10/2026 -- spec dias fixos v2):
# texto do detalhe do chip "Envio dedicado".
MOTIVO_DEDICADO_FORA_DIA_FIXO = "data fora do dia de visita da região"


# ── Banco ──────────────────────────────────────────────────────────────────────

def conectar() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS portal_envios (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            cnpj_embarcador         TEXT NOT NULL,
            chave_nfe               TEXT NOT NULL UNIQUE,
            numero_nf               TEXT,
            serie                   TEXT,
            emitida_em              TEXT,
            destinatario_doc        TEXT,
            destinatario_nome       TEXT,
            destinatario_endereco   TEXT,
            destinatario_bairro     TEXT,
            destinatario_municipio  TEXT,
            destinatario_uf         TEXT,
            destinatario_cep        TEXT,
            destinatario_telefone   TEXT,
            volumes                 INTEGER,
            peso_kg                 REAL,
            valor_nf                REAL,
            itens                   INTEGER,
            xml_path                TEXT NOT NULL,
            regra_xml               TEXT,
            status                  TEXT NOT NULL,
            tentativas              INTEGER NOT NULL DEFAULT 0,
            erro                    TEXT,
            resposta_stokki         TEXT,
            codigo_pedido           TEXT,
            horario_inicio          TEXT,
            horario_fim             TEXT,
            requer_agendamento      INTEGER NOT NULL DEFAULT 0,
            agendamento_data        TEXT,
            agendamento_hora_inicio TEXT,
            agendamento_hora_fim    TEXT,
            agendamento_pendente    INTEGER NOT NULL DEFAULT 0,
            agendamento_aplicado_em TEXT,
            observacoes             TEXT,
            enviado_por             TEXT,
            criado_em               TEXT NOT NULL,
            atualizado_em           TEXT NOT NULL,
            enviado_stokki_em       TEXT,
            criado_stokki_em        TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_portal_envios_emb ON portal_envios (cnpj_embarcador, criado_em);
        CREATE INDEX IF NOT EXISTS idx_portal_envios_status ON portal_envios (status);
        CREATE TABLE IF NOT EXISTS portal_destinatarios (
            cnpj_embarcador     TEXT NOT NULL,
            documento           TEXT NOT NULL,
            nome                TEXT,
            horario_inicio      TEXT,
            horario_fim         TEXT,
            requer_agendamento  INTEGER NOT NULL DEFAULT 0,
            atualizado_em       TEXT NOT NULL,
            PRIMARY KEY (cnpj_embarcador, documento)
        );
        CREATE TABLE IF NOT EXISTS portal_solicitacoes (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            envio_id        INTEGER NOT NULL,
            cnpj_embarcador TEXT NOT NULL,
            tipo            TEXT NOT NULL,
            detalhes        TEXT,
            status          TEXT NOT NULL DEFAULT 'PENDENTE',
            solicitado_por  TEXT,
            criado_em       TEXT NOT NULL,
            concluido_em    TEXT,
            resposta        TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_portal_solic_envio ON portal_solicitacoes (envio_id, status);
        CREATE TABLE IF NOT EXISTS portal_clientes_envio (
            cnpj            TEXT PRIMARY KEY,
            regra_xml       TEXT,
            warehouse_id    TEXT,
            tipo_transporte TEXT,
            embalagem       TEXT,
            envio_ativo     INTEGER NOT NULL DEFAULT 1,
            atualizado_em   TEXT NOT NULL
        );
        -- Colunas da planilha indicadas pelo cliente (16/11): uma linha por login
        CREATE TABLE IF NOT EXISTS portal_mapa_planilha (
            cnpj_login    TEXT PRIMARY KEY,
            mapa_json     TEXT NOT NULL,
            por           TEXT,
            atualizado_em TEXT NOT NULL
        );
    """)
    # Colunas que entraram depois (09/09, importação por planilha) -- as
    # tabelas já existem em produção, então é ALTER TABLE guardado.
    _garantir_colunas(conn, "portal_envios", {
        "origem": "TEXT NOT NULL DEFAULT 'xml'",
        "referencia": "TEXT",
        "itens_json": "TEXT",
        "data_expedicao": "TEXT",
        "linhas_planilha": "TEXT",
        # bloqueio por área não atendida (23/09)
        "bloqueio_motivo": "TEXT",
        "bloqueio_chamado_id": "INTEGER",
        # fluxo Cross (25/10): fluxo do pedido e acompanhamento da troca de NF
        # (espelho de trocas_nf_pendentes, ver trocas_nf.py)
        "fluxo": "TEXT",
        "id_stokki": "INTEGER",
        "troca_nf_status": "TEXT",
        "troca_nf_em": "TEXT",
        "troca_nf_erro": "TEXT",
        **COLUNAS_RETOMAR,
        # endereço fiscal quando o XML tem <entrega> (24/09); vazio = igual
        "endereco_fiscal": "TEXT",
        # endereço de entrega escolhido no envio (27/10, endereco_entrega.py):
        # origem fiscal|nota|cliente|ultima_entrega; json só em cliente/ultima_entrega
        "endereco_entrega_origem": "TEXT",
        "endereco_entrega_json": "TEXT",
        # transportadora escolhida na prévia (transportadora_envio.py): {id, nome, cnpj};
        # vazio = a do XML. O worker reescreve o <transporta> na cópia do lote.
        "transportadora_json": "TEXT",
    })
    _garantir_colunas(conn, "portal_clientes_envio", {"carrier_id": "TEXT", "prioridade": "TEXT"})
    conn.commit()
    return conn


def _garantir_colunas(conn: sqlite3.Connection, tabela: str, colunas: dict[str, str]) -> None:
    existentes = {r[1] for r in conn.execute(f"PRAGMA table_info({tabela})")}
    for nome, tipo in colunas.items():
        if nome not in existentes:
            conn.execute(f"ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}")


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def formatar_documento(doc: str) -> str:
    d = _so_digitos(doc)
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return d


def _hora_valida(valor) -> str | None:
    v = str(valor or "").strip()
    if re.fullmatch(r"\d{2}:\d{2}", v):
        h, m = int(v[:2]), int(v[3:])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return v
    return None


def rotulo_envio(envio: dict) -> str:
    """'NF 12345' pro XML, 'Pedido ABC-1' pra planilha -- usado em mensagens,
    e-mails e na tela."""
    if envio.get("numero_nf"):
        return f"NF {envio['numero_nf']}"
    return f"Pedido {envio.get('referencia') or '?'}"


# ── Leitura do XML da NF-e ─────────────────────────────────────────────────────

def _texto(el, caminho: str) -> str:
    if el is None:
        return ""
    achado = el.find(caminho, NS)
    return (achado.text or "").strip() if achado is not None and achado.text else ""


def _endereco_linha(el) -> str:
    """'Rua X, 10 - Compl' de um <enderDest> ou <entrega> (mesmas tags)."""
    endereco = ", ".join(p for p in (_texto(el, "nfe:xLgr"), _texto(el, "nfe:nro")) if p)
    compl = _texto(el, "nfe:xCpl")
    if compl:
        endereco = f"{endereco} - {compl}" if endereco else compl
    return endereco


def _recusar_dtd(conteudo: bytes, nome_arquivo: str = "") -> None:
    """NF-e não usa DTD nem entidades. Recusar antes de parsear fecha XXE e expansão de entidades
    (billion laughs) sem depender do expat do sistema nem de defusedxml. UTF-16 (que esconderia o
    <!DOCTYPE> do teste em bytes) também não é NF-e: recusa."""
    if conteudo[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in conteudo[:64]:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: codificação de XML não aceita (a NF-e vem em UTF-8).")
    baixo = conteudo.lower()
    if b"<!doctype" in baixo or b"<!entity" in baixo:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: XML com DTD/entidades não é aceito (a NF-e não usa).")


MAX_ITENS_NFE = 990  # limite de <det> por NF-e na SEFAZ


def ler_nfe(conteudo: bytes, nome_arquivo: str = "", permitir_entrada: bool = False) -> dict:
    """Extrai os campos que a máscara mostra/valida. Levanta ErroEnvio com
    mensagem pro usuário quando o arquivo não é uma NF-e (validação 1 do
    item 9). `permitir_entrada` (aba Pedidos de Entrada, 25/09): aceita
    tpNF=0 também -- Envios continua recusando."""
    _recusar_dtd(conteudo, nome_arquivo)
    try:
        root = ET.fromstring(conteudo)
    except ET.ParseError as e:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: não é um XML válido ({e}).")

    inf = root.find(".//nfe:infNFe", NS)
    if inf is None:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: não é o XML de uma NF-e (sem <infNFe>).")

    chave = _so_digitos(inf.get("Id", ""))
    if len(chave) != 44:
        chave = _so_digitos(_texto(root, ".//nfe:protNFe/nfe:infProt/nfe:chNFe"))
    if len(chave) != 44:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: chave de acesso da NF-e não encontrada.")

    ide, emit, dest = inf.find("nfe:ide", NS), inf.find("nfe:emit", NS), inf.find("nfe:dest", NS)
    if dest is None:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: NF-e sem destinatário (<dest>).")
    ender = dest.find("nfe:enderDest", NS)
    tipo_nf = _texto(ide, "nfe:tpNF")
    if tipo_nf == "0" and not permitir_entrada:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: NF-e de ENTRADA (tpNF=0) -- só notas de saída viram pedido de entrega.")

    dets = inf.findall("nfe:det", NS)
    if len(dets) > MAX_ITENS_NFE:
        raise ErroEnvio(f"{nome_arquivo or 'Arquivo'}: a NF-e tem {len(dets)} itens, mais que o limite de "
                        f"{MAX_ITENS_NFE} da SEFAZ -- o XML não é uma NF-e válida.")
    itens_lista = []
    for i, det in enumerate(dets, start=1):
        prod = det.find("nfe:prod", NS)
        ean = _texto(prod, "nfe:cEAN")
        try:
            qtd = float(_texto(prod, "nfe:qCom") or 0)
        except ValueError:
            qtd = 0.0
        try:
            vu = float(_texto(prod, "nfe:vUnCom") or 0)
        except ValueError:
            vu = 0.0
        ean_trib = _texto(prod, "nfe:cEANTrib")
        try:
            qtd_trib = float(_texto(prod, "nfe:qTrib") or 0)
        except ValueError:
            qtd_trib = 0.0
        itens_lista.append({
            "linha": int(det.get("nItem") or i), "sku": _texto(prod, "nfe:cProd"),
            "ean": _so_digitos(ean) if ean.upper() != "SEM GTIN" else "",
            "descricao": _texto(prod, "nfe:xProd"), "quantidade": qtd,
            "unidade": _texto(prod, "nfe:uCom"), "valor_unitario": vu,
            "ncm": _so_digitos(_texto(prod, "nfe:NCM")),
            "ean_trib": _so_digitos(ean_trib) if ean_trib.upper() != "SEM GTIN" else "",
            "unidade_trib": _texto(prod, "nfe:uTrib"), "qtd_trib": qtd_trib,
        })
    volumes = 0
    peso = 0.0
    for vol in inf.findall("nfe:transp/nfe:vol", NS):
        try:
            volumes += int(float(_texto(vol, "nfe:qVol") or 0))
        except ValueError:
            pass
        try:
            peso += float(_texto(vol, "nfe:pesoB") or _texto(vol, "nfe:pesoL") or 0)
        except ValueError:
            pass
    try:
        valor = float(_texto(inf, "nfe:total/nfe:ICMSTot/nfe:vNF") or 0)
    except ValueError:
        valor = 0.0

    endereco = _endereco_linha(ender)
    bairro, municipio, uf = _texto(ender, "nfe:xBairro"), _texto(ender, "nfe:xMun"), _texto(ender, "nfe:UF")
    cep, fone = _so_digitos(_texto(ender, "nfe:CEP")), _so_digitos(_texto(ender, "nfe:fone"))
    # Grupo <entrega> (Hugo, 24/09, caso NF 41240 Maria Dolores): local de
    # entrega diferente do endereço fiscal. É ESSE que vale pro processo todo
    # (a Stokki também lê como "Local de Entrega" e o pipeline prioriza); o
    # fiscal fica em endereco_fiscal só pra tela.
    endereco_fiscal = ""
    entrega = inf.find("nfe:entrega", NS)
    if entrega is not None and _texto(entrega, "nfe:xLgr"):
        endereco_fiscal = endereco_entrega.linha_fiscal({
            "destinatario_endereco": endereco, "destinatario_bairro": bairro, "destinatario_municipio": municipio,
            "destinatario_uf": uf, "destinatario_cep": cep})
        endereco = _endereco_linha(entrega)
        bairro, municipio, uf = _texto(entrega, "nfe:xBairro"), _texto(entrega, "nfe:xMun"), _texto(entrega, "nfe:UF")
        cep = _so_digitos(_texto(entrega, "nfe:CEP"))
        fone = _so_digitos(_texto(entrega, "nfe:fone")) or fone

    emitida = _texto(ide, "nfe:dhEmi") or _texto(ide, "nfe:dEmi")
    transporta = inf.find("nfe:transp/nfe:transporta", NS)
    # Produtos da nota (18/11): a prévia mostra pra o cliente indicar o lote (lotes_cliente.py)
    produtos = []
    for det in dets[:MAX_PRODUTOS_NFE]:
        sku = _texto(det, "nfe:prod/nfe:cProd")
        if not sku:
            continue
        try:
            qtd = round(float(_texto(det, "nfe:prod/nfe:qCom") or 0), 4)
        except ValueError:
            qtd = 0.0
        produtos.append({"sku": sku[:60], "descricao": _texto(det, "nfe:prod/nfe:xProd")[:120], "quantidade": qtd,
                         "unidade": _texto(det, "nfe:prod/nfe:uCom")[:12]})
    return {
        "chave_nfe": chave,
        "numero_nf": _texto(ide, "nfe:nNF"),
        "serie": _texto(ide, "nfe:serie"),
        "emitida_em": emitida[:19].replace("T", " ") if emitida else "",
        "emitente_cnpj": _so_digitos(_texto(emit, "nfe:CNPJ") or _texto(emit, "nfe:CPF")),
        "emitente_nome": _texto(emit, "nfe:xFant") or _texto(emit, "nfe:xNome"),
        "destinatario_doc": _so_digitos(_texto(dest, "nfe:CNPJ") or _texto(dest, "nfe:CPF")),
        "destinatario_nome": _texto(dest, "nfe:xNome"),
        "destinatario_endereco": endereco,
        "destinatario_bairro": bairro,
        "destinatario_municipio": municipio,
        "destinatario_uf": uf,
        "destinatario_cep": cep,
        "destinatario_telefone": fone,
        "endereco_fiscal": endereco_fiscal,
        "volumes": volumes or 1,
        "peso_kg": round(peso, 3),
        "valor_nf": round(valor, 2),
        "itens": len(dets),
        "produtos": produtos,
        "nome_arquivo": nome_arquivo or f"{chave}.xml",
        "transportadora_nome": _texto(transporta, "nfe:xNome"),
        "transportadora_cnpj": _so_digitos(_texto(transporta, "nfe:CNPJ") or _texto(transporta, "nfe:CPF")),
        "tipo_nf": tipo_nf,
        "itens_lista": itens_lista,
    }


EXTENSOES_PLANILHA = (".xlsx", ".xlsm", ".xls")


def e_planilha(nome: str, conteudo: bytes = b"") -> bool:
    nome_baixo = (nome or "").lower()
    if nome_baixo.endswith(EXTENSOES_PLANILHA):
        return True
    # .xls antigo (OLE2) sem extensão confiável
    return conteudo[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def expandir_upload(nome: str, conteudo: bytes) -> list[tuple[str, bytes]]:
    """Um .xml/.xlsx vira ele mesmo; um .zip vira cada .xml/.xlsx de dentro
    (o cliente costuma receber os XMLs zipados do emissor). Cuidado: .xlsx
    também começa com 'PK' -- só trata como ZIP quando NÃO for planilha."""
    nome_baixo = (nome or "").lower()
    if not e_planilha(nome, conteudo) and (nome_baixo.endswith(".zip") or conteudo[:2] == b"PK"):
        saida = []
        try:
            with zipfile.ZipFile(io.BytesIO(conteudo)) as zf:
                # teto do total descompactado: PDFs de 10 MB comprimem muito (12/11)
                if sum(i.file_size for i in zf.infolist()) > 150 * 1024 * 1024:
                    raise ErroEnvio(f"{nome}: o ZIP é grande demais depois de aberto. Envie em partes.")
                for info in zf.infolist():
                    # .pdf: documento do pedido (anexos_pedido.py, 11/11)
                    if info.is_dir() or not info.filename.lower().endswith((".xml", ".pdf") + EXTENSOES_PLANILHA):
                        continue
                    if info.file_size > (10 if info.filename.lower().endswith(".pdf") else 5) * 1024 * 1024:
                        continue
                    saida.append((Path(info.filename).name, zf.read(info)))
        except zipfile.BadZipFile:
            raise ErroEnvio(f"{nome}: ZIP inválido ou corrompido.")
        if not saida:
            raise ErroEnvio(f"{nome}: o ZIP não tem nenhum arquivo .xml ou planilha .xlsx dentro.")
        return saida
    return [(Path(nome or "arquivo.xml").name, conteudo)]


# ── Importação por planilha (XLS/XLSX) -- pedido do Hugo, 09/09/2026 ───────────
# Modelo próprio da Fresh Log: UMA LINHA POR ITEM; linhas com o mesmo valor em
# "Pedido" formam um pedido (dados do destinatário vêm da primeira linha do
# grupo). O worker converte cada pedido no xlsx que a Stokki importa
# (SKU / Quantidade / Valor Unitário) e manda o resto pelo formulário.

# (chave, rótulo no modelo, obrigatória, apelidos aceitos no cabeçalho, largura, exemplo)
COLUNAS_PLANILHA: list[tuple[str, str, bool, tuple[str, ...], int, str]] = [
    ("referencia", "Pedido (nº ou referência)", True,
     ("pedido", "n pedido", "numero do pedido", "num pedido", "referencia", "po", "numero da po", "ordem", "order", "codigo do pedido"), 22, "PED-1001"),
    ("numero_nf", "Nº da NF (opcional)", False,
     ("nf", "n nf", "numero nf", "numero da nf", "nota", "nota fiscal", "n da nf", "nfe", "nf e"), 16, "45120"),
    ("destinatario_doc", "CNPJ/CPF do destinatário", True,
     ("cnpj", "cpf", "cnpj cpf", "cnpj/cpf", "cpf/cnpj", "documento", "cnpj/cpf do destinatario", "cnpj destinatario", "cpf cnpj", "doc"), 22, "12.345.678/0001-90"),
    ("destinatario_nome", "Nome do destinatário", True,
     ("destinatario", "nome", "cliente", "razao social", "nome do destinatario", "nome fantasia", "loja"), 30, "Mercado Bom Preço Ltda"),
    ("cep", "CEP", True, ("cep",), 12, "01310-100"),
    ("logradouro", "Endereço (rua/avenida)", True, ("endereco", "logradouro", "rua", "avenida", "endereco de entrega"), 30, "Av. Paulista"),
    ("numero", "Número", True, ("numero", "n", "no", "num", "nro"), 10, "1578"),
    ("complemento", "Complemento", False, ("complemento", "compl", "apto", "sala"), 16, "Loja 2"),
    ("bairro", "Bairro", True, ("bairro",), 18, "Bela Vista"),
    ("cidade", "Cidade", True, ("cidade", "municipio"), 18, "São Paulo"),
    ("uf", "UF", True, ("uf", "estado"), 6, "SP"),
    ("telefone", "Telefone", False, ("telefone", "fone", "celular", "contato", "whatsapp"), 16, "(11) 99999-0000"),
    ("email", "E-mail do destinatário", False, ("email", "e mail", "e-mail"), 24, "compras@bompreco.com.br"),
    ("data_expedicao", "Data de expedição (DD/MM/AAAA)", False,
     ("data de expedicao", "expedicao", "data expedicao", "data", "data de saida", "data de coleta", "data entrega", "data de entrega"), 18, ""),
    ("volumes", "Volumes", False, ("volumes", "vol", "qtd volumes", "caixas", "qtd caixas"), 10, "3"),
    ("peso_kg", "Peso (kg)", False, ("peso", "peso kg", "peso (kg)", "peso bruto"), 10, "12,5"),
    ("valor_total", "Valor total do pedido (R$)", False, ("valor", "valor total", "valor do pedido", "total", "valor nf", "valor da nf"), 16, "450,00"),
    ("observacoes", "Observações", False, ("observacoes", "observacao", "obs", "instrucoes"), 30, "Entregar no fundo"),
    ("transportadora", "Transportadora (opcional)", False,
     ("transportadora", "transp", "nome da transportadora", "cnpj da transportadora", "cnpj transportadora"), 26, ""),
    ("sku", "SKU do produto", True,("sku", "codigo", "codigo do produto", "cod produto", "produto", "ean", "gtin", "item", "cod"), 18, "QE-0001"),
    ("quantidade", "Quantidade", True, ("quantidade", "qtd", "qtde", "qte", "quant", "qtd itens"), 12, "10"),
    ("valor_unitario", "Valor unitário (R$)", False,
     ("valor unitario", "vlr unitario", "vlr unit", "valor unit", "preco", "preco unitario", "unitario"), 16, "45,00"),
]
_COLUNAS_POR_CHAVE = {c[0]: c for c in COLUNAS_PLANILHA}
# Login de grupo (12/11): a planilha diz de qual empresa é cada pedido, no
# lugar do seletor da tela. Fora de COLUNAS_PLANILHA de propósito: o modelo e
# a leitura dos outros clientes não mudam (a coluna só é exigida com `empresas`).
COLUNA_EMPRESA: tuple[str, str, bool, tuple[str, ...], int, str] = (
    "empresa_cnpj", "CNPJ da empresa (quem envia)", True,
    ("cnpj da empresa", "cnpj empresa", "empresa", "cnpj do embarcador", "cnpj embarcador", "embarcador",
     "cnpj do remetente", "cnpj remetente", "remetente"), 26, "")
MAX_LINHAS_PLANILHA = 2000
MAX_ITENS_PLANILHA = 10000   # planilha de pares (um pedido por linha) multiplica itens por linha
# Revisão de segurança (19/11): um .xlsx de 2 KB pode declarar 16 mil colunas e várias abas, e o
# openpyxl (read_only) completa cada linha até a coluna declarada: o portal esgotava a memória.
# As planilhas reais têm 22 colunas e 2 abas; a de pares da Marchef (16 fixas + 100 pares de
# Sku/Quantidade = 216 colunas) cabe com folga.
MAX_COLUNAS_PLANILHA = 300
MAX_ABAS_PLANILHA = 10
UFS = {"AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ",
       "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO"}
NOMES_UF = {"AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia", "CE": "Ceará", "DF": "Distrito Federal",
            "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão", "MT": "Mato Grosso", "MS": "Mato Grosso do Sul",
            "MG": "Minas Gerais", "PA": "Pará", "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco", "PI": "Piauí",
            "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte", "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima",
            "SC": "Santa Catarina", "SP": "São Paulo", "SE": "Sergipe", "TO": "Tocantins"}


def _normalizar_texto(valor) -> str:
    """minúsculas, sem acento, só letras/dígitos/espaço/barra -- pra casar
    cabeçalhos ('Nº da NF' -> 'n da nf', 'CNPJ/CPF' -> 'cnpj/cpf')."""
    t = unicodedata.normalize("NFKD", str(valor or "")).encode("ascii", "ignore").decode()
    t = t.lower().replace("º", "").replace("°", "")
    t = re.sub(r"[^a-z0-9/ ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_APELIDOS_NORMALIZADOS: dict[str, str] = {}
for _c in (*COLUNAS_PLANILHA, COLUNA_EMPRESA):
    _APELIDOS_NORMALIZADOS[_normalizar_texto(_c[1])] = _c[0]
    for _a in _c[3]:
        _APELIDOS_NORMALIZADOS.setdefault(_normalizar_texto(_a), _c[0])


def _celula_texto(valor) -> str:
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "1" if valor else ""
    if isinstance(valor, float):
        return str(int(valor)) if valor.is_integer() else repr(valor)
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, datetime):
        return valor.strftime("%d/%m/%Y")
    if isinstance(valor, date):
        return valor.strftime("%d/%m/%Y")
    return str(valor).strip()


def _numero_br(valor) -> float | None:
    """'12,5' / '1.234,56' / 12.5 -> float; vazio -> None; lixo -> ValueError."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return float(valor)
    t = str(valor).strip().replace("R$", "").replace(" ", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif t.count(".") > 1:
        t = t.replace(".", "")
    return float(t)


def _data_planilha(valor) -> date | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    t = str(valor).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(t[:10], fmt).date()
        except ValueError:
            continue
    raise ValueError(t)


def chave_planilha(cnpj_embarcador: str, referencia: str) -> str:
    """Chave sintética única por embarcador+pedido (vai em chave_nfe só pra
    dedupe -- não é uma chave de NF-e)."""
    ref = re.sub(r"[^A-Z0-9]+", "-", str(referencia or "").upper()).strip("-")[:40]
    digest = hashlib.sha1(f"{_so_digitos(cnpj_embarcador)}|{str(referencia or '').strip().upper()}".encode()).hexdigest()[:10]
    return f"PLANILHA-{_so_digitos(cnpj_embarcador)}-{ref}-{digest}"


def _abrir_planilha(conteudo: bytes, nome: str):
    """Devolve lista de linhas (lista de valores) da primeira aba com dados.
    .xlsx via openpyxl; .xls só se xlrd estiver instalado."""
    nome_baixo = (nome or "").lower()
    if nome_baixo.endswith(".xls") or conteudo[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        try:
            import xlrd  # noqa: F401
        except ImportError:
            raise ErroEnvio(f"{nome}: o formato .xls (Excel 97-2003) não é suportado -- salve a planilha como .xlsx e envie de novo.")
        try:
            wb = xlrd.open_workbook(file_contents=conteudo, on_demand=True)   # carrega só a aba pedida
        except Exception as e:
            raise ErroEnvio(f"{nome}: não consegui abrir a planilha ({e}).")
        try:
            for i in range(min(wb.nsheets, MAX_ABAS_PLANILHA)):
                sh = wb.sheet_by_index(i)
                linhas = [[sh.cell_value(r, c) for c in range(min(sh.ncols, MAX_COLUNAS_PLANILHA))]
                          for r in range(min(sh.nrows, MAX_LINHAS_PLANILHA + 20))]
                if any(any(_celula_texto(v) for v in l) for l in linhas):
                    return linhas
                wb.unload_sheet(i)
            return []
        except ErroEnvio:
            raise
        except Exception as e:
            raise ErroEnvio(f"{nome}: não consegui ler a planilha ({type(e).__name__}).")
        finally:
            wb.release_resources()
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
    except Exception as e:
        raise ErroEnvio(f"{nome}: não consegui abrir a planilha ({type(e).__name__}). Envie um .xlsx no modelo Fresh Log.")
    try:
        for ws in wb.worksheets[:MAX_ABAS_PLANILHA]:
            if (ws.title or "").strip().lower().startswith("instru"):
                continue
            linhas = [list(row) for row in ws.iter_rows(max_row=MAX_LINHAS_PLANILHA + 21, max_col=MAX_COLUNAS_PLANILHA,
                                                        values_only=True)]
            if any(any(_celula_texto(v) for v in l) for l in linhas):
                return linhas
        return []
    except Exception as e:
        raise ErroEnvio(f"{nome}: não consegui ler a planilha ({type(e).__name__}).")
    finally:
        wb.close()


def _colunas_pelos_nomes(linha: list, guardado: dict | None) -> dict[str, int]:
    """{chave: coluna} de uma linha candidata a cabeçalho. Primeiro as colunas
    que o cliente indicou (`guardado`, de carregar_mapa_planilha: vale o nome
    do cabeçalho; nome repetido na planilha desempata pela posição guardada;
    a mesma coluna pode servir a dois campos), depois os apelidos conhecidos
    nas colunas e campos que sobraram. Campo guardado como "não tem" (None)
    não é procurado pelos apelidos."""
    nomes = [_normalizar_texto(v) for v in linha]
    col_de: dict[str, int] = {}
    for chave, alvo in (guardado or {}).items():
        if not isinstance(alvo, dict) or not alvo.get("nome"):
            continue
        achadas = [j for j, n in enumerate(nomes) if n == alvo["nome"]]
        if achadas:
            col_de[chave] = alvo["pos"] if alvo.get("pos") in achadas else achadas[0]
    fechados = {k for k, v in (guardado or {}).items() if v is None}
    usadas = set(col_de.values())
    for j, n in enumerate(nomes):
        chave = _APELIDOS_NORMALIZADOS.get(n)
        if chave and j not in usadas and chave not in col_de and chave not in fechados:
            col_de[chave] = j
    return col_de


# Planilha com um pedido por linha e os itens em pares de colunas numeradas
# (Sku1 | Quantidade1 | Sku2 | Quantidade2 ...), como a que a Marchef usa (16/11).
_CAMPOS_ITEM = ("sku", "quantidade", "valor_unitario")
_RE_PAR_SKU = re.compile(r"^(?:sku|produto|codigo|cod|item) ?(\d{1,3})$")
_RE_PAR_QTD = re.compile(r"^(?:quantidade|qtd|qtde|quant) ?(\d{1,3})$")


def _pares_de_itens(cabecalho: list, ocupadas: set[int] | None = None, avisos: list[str] | None = None) -> list[tuple[int, int]]:
    """[(coluna do SKU, coluna da quantidade)] dos pares numerados do cabeçalho,
    na ordem do número; vazio quando a planilha é de uma linha por item.
    Cabeçalho alterado pelo cliente não trava (17/11, pedido do Hugo): lê e
    explica em `avisos`. SkuN sem a QuantidadeN usa a coluna logo à direita,
    desde que ela não seja outro SKU, quantidade de outro par nem campo do
    pedido (`ocupadas`); e as colunas de SKU/quantidade do modelo, no meio de
    uma planilha de pares, valem como mais um item (o primeiro)."""
    skus: dict[int, int] = {}
    qtds: dict[int, int] = {}
    nomes = [_normalizar_texto(v) for v in cabecalho]
    for j, n in enumerate(nomes):
        for padrao, destino in ((_RE_PAR_SKU, skus), (_RE_PAR_QTD, qtds)):
            m = padrao.match(n)
            if m:
                destino.setdefault(int(m.group(1)), j)
    if not skus:
        return []
    fora = set(ocupadas or ()) | set(skus.values()) | set(qtds.values())
    notas = []
    nome = lambda j: _celula_texto(cabecalho[j])[:60]   # texto do cliente: curto no aviso e no log
    for k in sorted(skus):
        j = skus[k] + 1
        if k not in qtds and j < len(nomes) and nomes[j] and j not in fora:
            qtds[k] = j
            fora.add(j)
            notas.append(f'Coluna "{nome(j)}" lida como a quantidade do item da coluna '
                         f'"{nome(skus[k])}" (o esperado era "Quantidade{k}").')
    soltas = {}
    for j, n in enumerate(nomes):
        chave = _APELIDOS_NORMALIZADOS.get(n)
        if chave in ("sku", "quantidade") and j not in fora:
            soltas.setdefault(chave, j)
    if len(soltas) == 2:
        skus[0], qtds[0] = soltas["sku"], soltas["quantidade"]
        notas.append(f'Colunas "{nome(soltas["sku"])}" e "{nome(soltas["quantidade"])}" '
                     "lidas como um item do pedido, junto com os pares numerados.")
    if avisos is not None:
        avisos.extend(notas)
    return [(skus[k], qtds[k]) for k in sorted(skus) if k in qtds]


def _achar_cabecalho(linhas: list[list], guardado: dict | None = None) -> tuple[int, dict[str, int]]:
    """Procura nas primeiras 15 linhas a que mais parece o cabeçalho.
    Devolve (índice da linha, {chave: coluna}). Com menos de 3 colunas
    reconhecidas, devolve a primeira linha com 2+ células de texto e o que
    reconheceu nela: quem chama decide se pede ao cliente pra indicar."""
    melhor = (0, -1, {})
    for i, linha in enumerate(linhas[:15]):
        mapa = _colunas_pelos_nomes(linha, guardado)
        if len(mapa) > melhor[0]:
            melhor = (len(mapa), i, mapa)
    if melhor[0] >= 3:
        return melhor[1], melhor[2]
    for i, linha in enumerate(linhas[:15]):
        if sum(1 for v in linha if isinstance(v, str) and v.strip()) >= 2:
            return i, _colunas_pelos_nomes(linha, guardado)
    raise ErroEnvio("Não achei o cabeçalho da planilha -- mantenha uma linha com os nomes das colunas "
                    "(ou use o modelo Fresh Log, botão \"Baixar modelo\").")


class ColunasPorIndicar(ErroEnvio):
    """A planilha não tem todas as colunas obrigatórias com nome conhecido (ou
    o cliente pediu pra indicar): `dados` leva o que a tela precisa pra ele
    dizer qual coluna da planilha dele é cada campo (16/11, pedido do Hugo:
    aproveitar a planilha que o cliente já usa)."""

    def __init__(self, mensagem: str, dados: dict):
        super().__init__(mensagem)
        self.dados = dados


def _campos_planilha(com_empresa: bool) -> list[tuple]:
    return ([COLUNA_EMPRESA] if com_empresa else []) + COLUNAS_PLANILHA


def _pedido_de_indicacao(nome: str, linhas: list[list], i_cab: int, col_de: dict[str, int], campos: list[tuple],
                         faltando: list[str], pares: list[tuple[int, int]]) -> ColunasPorIndicar:
    cab = linhas[i_cab]
    dos_pares = {j for par in pares for j in par}   # as colunas dos itens não entram na escolha
    amostra = [l for l in linhas[i_cab + 1:] if any(_celula_texto(v) for v in l)][:3]
    colunas = [{"indice": j, "nome": _celula_texto(v)[:60],
                "exemplos": [_celula_texto(l[j])[:40] for l in amostra if j < len(l) and _celula_texto(l[j])]}
               for j, v in enumerate(cab) if _celula_texto(v) and j not in dos_pares]
    return ColunasPorIndicar(
        f"{nome}: indique qual coluna da sua planilha é cada informação"
        + (f" (faltam: {', '.join(faltando)})." if faltando else "."),
        {"arquivo": nome, "linha": i_cab, "colunas": colunas, "sugestao": dict(col_de), "faltando": faltando,
         "pares": len(pares),
         "campos": [{"chave": c[0], "rotulo": c[1], "obrigatoria": bool(c[2])} for c in campos]})


def carregar_mapa_planilha(conn: sqlite3.Connection, cnpj_login: str) -> dict | None:
    """Colunas que este login indicou da última vez: {chave: {"nome", "pos"} | None}."""
    r = conn.execute("SELECT mapa_json FROM portal_mapa_planilha WHERE cnpj_login = ?", (_so_digitos(cnpj_login),)).fetchone()
    try:
        mapa = json.loads(r[0]) if r else None
    except ValueError:
        return None
    return mapa if isinstance(mapa, dict) else None


def guardar_mapa_planilha(conn: sqlite3.Connection, cnpj_login: str, mapa: dict, por: str) -> None:
    conn.execute("INSERT INTO portal_mapa_planilha (cnpj_login, mapa_json, por, atualizado_em) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT(cnpj_login) DO UPDATE SET mapa_json = excluded.mapa_json, por = excluded.por, "
                 "atualizado_em = excluded.atualizado_em",
                 (_so_digitos(cnpj_login), json.dumps(mapa, ensure_ascii=False), por, _agora()))
    conn.commit()


def ler_planilha(conteudo: bytes, nome: str, cnpj_embarcador: str,
                 empresas: dict[str, str] | None = None, guardado: dict | None = None,
                 indicado: dict | None = None, pedir_indicacao: bool = False,
                 mapa_usado: dict | None = None, avisos: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Lê a planilha de pedidos. Devolve (pedidos, rejeitados):
    cada pedido tem o MESMO formato do dict de ler_nfe (pra prévia, validação
    e gravação serem as mesmas) mais origem/referencia/itens_lista/
    data_expedicao/linhas; rejeitados = {arquivo, rotulo, linha, erro}.
    `empresas` ({cnpj: nome}, login de grupo): a empresa de cada pedido vem da
    coluna "CNPJ da empresa" (primeira linha do pedido) e vira o emitente;
    sem `empresas`, todo pedido é do `cnpj_embarcador`.
    Colunas (16/11): valem os nomes do modelo Fresh Log e os apelidos, mais o
    que o cliente já indicou (`guardado`). `indicado` = {"linha": i, "colunas":
    {chave: índice}} é o que ele acabou de escolher na tela e vale sozinho;
    lido sem faltar coluna, sai em `mapa_usado` (dict de quem chama) pra guardar.
    Faltando coluna obrigatória (ou com `pedir_indicacao`), levanta
    ColunasPorIndicar no lugar de recusar a planilha.
    Cabeçalho com pares numerados (Sku1 | Quantidade1 | Sku2 ...): cada linha é
    um pedido e os itens saem dos pares preenchidos. Coluna de item com o nome
    alterado é lida assim mesmo e explicada em `avisos` (lista de quem chama)."""
    linhas = _abrir_planilha(conteudo, nome)
    if not linhas:
        raise ErroEnvio(f"{nome}: a planilha está vazia.")
    escolhas = None
    if indicado is not None:
        try:
            i_cab = int(indicado["linha"])
            escolhas = {str(k): int(v) for k, v in (indicado.get("colunas") or {}).items() if v not in (None, "")}
        except (TypeError, ValueError, AttributeError, KeyError):
            raise ErroEnvio(f"{nome}: colunas indicadas inválidas -- envie a planilha de novo.")
        if not 0 <= i_cab < min(len(linhas), 15):
            raise ErroEnvio(f"{nome}: colunas indicadas inválidas -- envie a planilha de novo.")
    else:
        i_cab, col_de = _achar_cabecalho(linhas, guardado)
    # colunas que já são campo do pedido não viram quantidade de item (volumes pode: é quantidade também)
    ocupadas = {j for k, j in (escolhas if escolhas is not None else col_de).items() if k not in (*_CAMPOS_ITEM, "volumes")}
    pares = _pares_de_itens(linhas[i_cab], ocupadas, avisos)
    campos_validos = [c for c in _campos_planilha(empresas is not None) if not (pares and c[0] in _CAMPOS_ITEM)]
    chaves = {c[0] for c in campos_validos}
    if escolhas is not None:
        col_de = {}
        for chave, j in escolhas.items():   # uma coluna pode servir a dois campos; o inverso não
            if chave in chaves and 0 <= j < len(linhas[i_cab]):
                col_de.setdefault(chave, j)
    else:
        col_de = {k: j for k, j in col_de.items() if k in chaves}
    faltando = [c[1] for c in campos_validos if c[2] and c[0] not in col_de]
    if faltando or (pedir_indicacao and indicado is None):
        raise _pedido_de_indicacao(nome, linhas, i_cab, col_de, campos_validos, faltando, pares)
    if indicado is not None and mapa_usado is not None:
        cab = linhas[i_cab]
        mapa_usado.update({c[0]: ({"nome": _normalizar_texto(cab[col_de[c[0]]]), "pos": col_de[c[0]]} if c[0] in col_de else None)
                           for c in campos_validos})
    emb_padrao = _so_digitos(cnpj_embarcador)
    hoje = date.today()
    grupos: dict[str, dict] = {}
    rejeitados: list[dict] = []
    erros_grupo: dict[str, list[str]] = {}
    total_linhas = total_itens = 0
    for n, linha in enumerate(linhas[i_cab + 1:], start=i_cab + 2):
        campos = {chave: (linha[j] if j < len(linha) else None) for chave, j in col_de.items()}
        if pares:
            brutos = [(linha[js] if js < len(linha) else None, linha[jq] if jq < len(linha) else None, None) for js, jq in pares]
            brutos = [b for b in brutos if _celula_texto(b[0]) or _celula_texto(b[1])]
        else:
            brutos = [(campos.get("sku"), campos.get("quantidade"), campos.get("valor_unitario"))]
        if not any(_celula_texto(v) for v in campos.values()) and not (pares and brutos):
            continue
        total_linhas += 1
        if total_linhas > MAX_LINHAS_PLANILHA:
            raise ErroEnvio(f"{nome}: a planilha tem mais de {MAX_LINHAS_PLANILHA} linhas -- divida em arquivos menores.")
        ref = _celula_texto(campos.get("referencia"))
        if not ref:
            rejeitados.append({"arquivo": nome, "rotulo": f"linha {n}", "linha": n, "erro": "Sem o número/referência do pedido."})
            continue
        chave_grupo = ref.strip().upper()
        total_itens += len(brutos)
        if total_itens > MAX_ITENS_PLANILHA:
            raise ErroEnvio(f"{nome}: a planilha tem mais de {MAX_ITENS_PLANILHA} itens -- divida em arquivos menores.")
        itens_linha = []
        for bruto_sku, bruto_qtd, bruto_vu in brutos:
            sku = _celula_texto(bruto_sku)
            de = f"linha {n}" + (f" ({sku})" if pares and sku else "")
            try:
                qtd = _numero_br(bruto_qtd)
            except ValueError:
                qtd = None
                erros_grupo.setdefault(chave_grupo, []).append(f"{de}: quantidade inválida ({_celula_texto(bruto_qtd)}).")
            try:
                vu = _numero_br(bruto_vu)
            except ValueError:
                vu = None
                erros_grupo.setdefault(chave_grupo, []).append(f"{de}: valor unitário inválido ({_celula_texto(bruto_vu)}).")
            if not sku:
                erros_grupo.setdefault(chave_grupo, []).append(f"{de}: sem SKU.")
            elif qtd is None or qtd <= 0:
                erros_grupo.setdefault(chave_grupo, []).append(f"{de}: quantidade precisa ser maior que zero.")
            itens_linha.append({"sku": sku, "quantidade": qtd or 0, "valor_unitario": vu, "linha": n})

        g = grupos.get(chave_grupo)
        if g is None:
            doc = _so_digitos(campos.get("destinatario_doc"))
            cep = _so_digitos(campos.get("cep"))
            uf = _celula_texto(campos.get("uf")).upper()[:2]
            logradouro = _celula_texto(campos.get("logradouro")).rstrip(" ,")
            numero = _celula_texto(campos.get("numero"))
            compl = _celula_texto(campos.get("complemento"))
            endereco = ", ".join(p for p in (logradouro, numero) if p)
            if compl:
                endereco = f"{endereco} - {compl}" if endereco else compl
            erros = erros_grupo.setdefault(chave_grupo, [])
            if len(doc) not in (11, 14):
                erros.append("CNPJ/CPF do destinatário inválido (precisa ter 14 ou 11 dígitos).")
            if not _celula_texto(campos.get("destinatario_nome")):
                erros.append("Sem o nome do destinatário.")
            if len(cep) != 8:
                erros.append("CEP inválido (8 dígitos).")
            if not logradouro:
                erros.append("Sem o endereço (rua/avenida).")
            if not numero:
                erros.append("Sem o número do endereço.")
            if not _celula_texto(campos.get("bairro")):
                erros.append("Sem o bairro.")
            if not _celula_texto(campos.get("cidade")):
                erros.append("Sem a cidade.")
            if uf not in UFS:
                erros.append(f"UF inválida ({_celula_texto(campos.get('uf')) or 'vazia'}).")
            data_exp = None
            try:
                data_exp = _data_planilha(campos.get("data_expedicao"))
            except ValueError:
                erros.append(f"Data de expedição inválida ({_celula_texto(campos.get('data_expedicao'))}) -- use DD/MM/AAAA.")
            if data_exp and data_exp < hoje:
                erros.append(f"Data de expedição {data_exp.strftime('%d/%m/%Y')} já passou.")
            volumes = peso = valor_total = None
            try:
                volumes = _numero_br(campos.get("volumes"))
                peso = _numero_br(campos.get("peso_kg"))
                valor_total = _numero_br(campos.get("valor_total"))
            except ValueError:
                erros.append("Volumes, peso ou valor total com número inválido.")
            emb = emb_padrao
            if empresas is not None:
                # o Excel come o zero à esquerda de CNPJ digitado como número
                emb = _so_digitos(_celula_texto(campos.get(COLUNA_EMPRESA[0])))
                emb = emb.zfill(14) if emb else ""
                if not emb:
                    erros.append(f"Sem o CNPJ da empresa que envia (coluna \"{COLUNA_EMPRESA[1]}\").")
                elif emb not in empresas:
                    erros.append(f"O CNPJ da empresa ({formatar_documento(emb)}) não faz parte do seu acesso.")
            g = grupos[chave_grupo] = {
                "chave_nfe": chave_planilha(emb, ref),
                "origem": ORIGEM_PLANILHA,
                "referencia": ref[:60],
                "numero_nf": _so_digitos(campos.get("numero_nf"))[:20],
                "serie": "",
                "emitida_em": "",
                "emitente_cnpj": emb,
                "emitente_nome": (empresas or {}).get(emb, ""),
                "destinatario_doc": doc,
                "destinatario_nome": _celula_texto(campos.get("destinatario_nome"))[:120],
                "destinatario_endereco": endereco[:200],
                "destinatario_logradouro": logradouro[:120],
                "destinatario_numero": numero[:20],
                "destinatario_complemento": compl[:60],
                "destinatario_bairro": _celula_texto(campos.get("bairro"))[:80],
                "destinatario_municipio": _celula_texto(campos.get("cidade"))[:80],
                "destinatario_uf": uf,
                "destinatario_cep": cep,
                "destinatario_telefone": _so_digitos(campos.get("telefone"))[:20],
                "destinatario_email": _celula_texto(campos.get("email"))[:120],
                "data_expedicao": (data_exp or hoje).isoformat(),
                "volumes": int(volumes) if volumes else 0,
                "peso_kg": round(peso or 0.0, 3),
                "valor_nf": round(valor_total or 0.0, 2),
                "observacoes": _celula_texto(campos.get("observacoes"))[:500],
                # nome ou CNPJ escrito pelo cliente; o app.py casa com o cadastro (analisar)
                "transportadora_texto": _celula_texto(campos.get("transportadora"))[:80],
                "itens_lista": [],
                "linhas": [],
                "nome_arquivo": nome,
            }
        else:
            doc_linha = _so_digitos(campos.get("destinatario_doc"))
            if doc_linha and doc_linha != g["destinatario_doc"]:
                erros_grupo.setdefault(chave_grupo, []).append(
                    f"linha {n}: destinatário diferente do da primeira linha do pedido {ref} -- use outra referência.")
            transp_linha = _celula_texto(campos.get("transportadora"))[:80]
            if transp_linha and g["transportadora_texto"] and _normalizar_texto(transp_linha) != _normalizar_texto(g["transportadora_texto"]):
                erros_grupo.setdefault(chave_grupo, []).append(
                    f"linha {n}: transportadora diferente da primeira linha do pedido {ref} -- use outra referência.")
            elif transp_linha and not g["transportadora_texto"]:
                g["transportadora_texto"] = transp_linha
            if empresas is not None:
                emb_linha = _so_digitos(_celula_texto(campos.get(COLUNA_EMPRESA[0])))
                if emb_linha and emb_linha.zfill(14) != g["emitente_cnpj"]:
                    erros_grupo.setdefault(chave_grupo, []).append(
                        f"linha {n}: empresa diferente da primeira linha do pedido {ref} -- use outra referência.")
        g["itens_lista"].extend(itens_linha)
        g["linhas"].append(n)

    pedidos = []
    for chave_grupo, g in grupos.items():
        erros = erros_grupo.get(chave_grupo) or []
        if not g["itens_lista"] or not any(i["sku"] and i["quantidade"] > 0 for i in g["itens_lista"]):
            erros.append("Nenhum item válido (SKU + quantidade).")
        if erros:
            rejeitados.append({"arquivo": nome, "rotulo": f"Pedido {g['referencia']}", "linha": g["linhas"][0] if g["linhas"] else None,
                               "erro": " ".join(dict.fromkeys(erros))})
            continue
        g["itens"] = len(g["itens_lista"])
        if not g["valor_nf"]:
            g["valor_nf"] = round(sum((i["valor_unitario"] or 0) * i["quantidade"] for i in g["itens_lista"]), 2)
        if not g["volumes"]:
            g["volumes"] = 1
        pedidos.append(g)
    return pedidos, rejeitados


def produtos_do_embarcador(conn: sqlite3.Connection, cfg: dict) -> list[sqlite3.Row] | None:
    """Produtos ativos do embarcador no catálogo local (wms_produtos), com as
    colunas id, sku, ean, dun, descricao, unidade, qtd_por_caixa, cadastro_estado (NULL pra coluna
    que o banco não tenha). None = sem tabela, ou cfg sem client_id nem nome."""
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(wms_produtos)")}
    except sqlite3.Error:
        cols = set()
    if not cols:
        return None
    cid = cfg.get("client_id")
    nome = (cfg.get("nome") or "").strip()
    cond, args = [], []
    if cid:
        cond.append("embarcador_id = ?")
        args.append(int(cid))
    if nome:
        cond.append("LOWER(embarcador) = LOWER(?)")
        args.append(nome)
    if not cond:
        return None
    sel = ", ".join(c if c in cols else f"NULL AS {c}" for c in ("id", "sku", "ean", "dun", "descricao", "unidade", "qtd_por_caixa", "cadastro_estado"))
    return conn.execute(f"SELECT {sel} FROM wms_produtos WHERE ativo = 1 AND ({' OR '.join(cond)})", args).fetchall()


def validar_skus(conn: sqlite3.Connection, pedido: dict, cfg: dict) -> tuple[list[str], list[str]]:
    """Confere os SKUs no catálogo local do Stokki (wms_produtos, sincronizado
    pelo WMS). Se o catálogo tem produtos desse embarcador e o SKU não está
    lá, é ERRO (a Stokki vai recusar); sem catálogo do embarcador, só AVISO."""
    erros, avisos = [], []
    try:
        tem = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='wms_produtos'").fetchone()
    except sqlite3.Error:
        tem = None
    if not tem:
        return erros, ["Catálogo de produtos indisponível -- os SKUs serão conferidos pela Stokki."]
    rows = produtos_do_embarcador(conn, cfg)
    if rows is None:   # cfg sem client_id nem nome
        return erros, avisos
    if not rows:
        return erros, ["Catálogo do seu embarcador ainda não sincronizado -- os SKUs serão conferidos pela Stokki."]
    conhecidos = {}
    for r in rows:
        for k in (r["sku"], r["ean"], r["dun"]):
            if k:
                conhecidos[str(k).strip().upper()] = r["descricao"]
    faltam = sorted({i["sku"] for i in pedido.get("itens_lista", []) if str(i["sku"]).strip().upper() not in conhecidos})
    if faltam:
        erros.append("SKU não encontrado no catálogo: " + ", ".join(faltam[:8]) + ("…" if len(faltam) > 8 else "") + ".")
    else:
        for i in pedido.get("itens_lista", []):
            i["descricao"] = conhecidos.get(str(i["sku"]).strip().upper(), "")
    return erros, avisos


def gerar_modelo_planilha(nome_cliente: str = "", empresas: dict[str, str] | None = None) -> bytes:
    """Modelo .xlsx pra download: aba Pedidos (cabeçalho + 3 linhas de
    exemplo = 2 pedidos) e aba Instruções. `empresas` ({cnpj: nome}, login de
    grupo): o modelo ganha a coluna "CNPJ da empresa" na frente e as
    instruções listam os CNPJs do acesso."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    colunas = ([COLUNA_EMPRESA] if empresas else []) + COLUNAS_PLANILHA
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pedidos"
    cab = Font(bold=True, color="FFFFFF")
    fundo_ob = PatternFill("solid", fgColor="0EA575")
    fundo_op = PatternFill("solid", fgColor="6B7280")
    for j, (chave, rotulo, obrig, _ap, larg, _ex) in enumerate(colunas, start=1):
        c = ws.cell(row=1, column=j, value=rotulo)
        c.font, c.fill = cab, (fundo_ob if obrig else fundo_op)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(j)].width = larg
    ws.row_dimensions[1].height = 34
    ws.freeze_panes = "A2"
    exemplos = [
        {c[0]: c[5] for c in colunas},
        {"referencia": "PED-1001", "sku": "QE-0002", "quantidade": "4", "valor_unitario": "12,50"},
        {"referencia": "PED-1002", "numero_nf": "", "destinatario_doc": "123.456.789-09", "destinatario_nome": "Ana Souza",
         "cep": "04538-132", "logradouro": "Rua Joaquim Floriano", "numero": "100", "complemento": "Apto 31", "bairro": "Itaim Bibi",
         "cidade": "São Paulo", "uf": "SP", "telefone": "(11) 98888-7777", "email": "", "data_expedicao": "", "volumes": "1",
         "peso_kg": "2", "valor_total": "", "observacoes": "Portaria 24h", "sku": "QE-0010", "quantidade": "2", "valor_unitario": "30,00"},
    ]
    if empresas:
        exemplos[0][COLUNA_EMPRESA[0]] = exemplos[2][COLUNA_EMPRESA[0]] = formatar_documento(next(iter(empresas)))
    for i, ex in enumerate(exemplos, start=2):
        for j, col in enumerate(colunas, start=1):
            v = ex.get(col[0], "")
            if v != "":
                ws.cell(row=i, column=j, value=v)
    for i in range(2, 2 + len(exemplos)):
        for j in range(1, len(colunas) + 1):
            ws.cell(row=i, column=j).font = Font(italic=True, color="9CA3AF")

    wi = wb.create_sheet("Instruções")
    wi.column_dimensions["A"].width = 110
    texto = [
        f"Modelo Fresh Log de importação de pedidos{(' · ' + nome_cliente) if nome_cliente else ''}",
        "",
        "1. Cada LINHA é um ITEM (SKU + quantidade). Linhas com o mesmo valor em \"Pedido\" formam um pedido só; os dados do",
        "   destinatário e da entrega são lidos da PRIMEIRA linha do pedido (nas outras podem ficar em branco).",
        "2. Colunas em verde são obrigatórias; em cinza, opcionais. Mantenha os nomes do cabeçalho (a ordem pode mudar).",
        "3. CNPJ/CPF, CEP e telefone podem vir com ou sem pontuação. UF com 2 letras (SP, RJ...).",
        "4. Data de expedição em DD/MM/AAAA; em branco = hoje. Não pode ser uma data passada.",
        "5. SKU é o código do produto cadastrado na Fresh Log/Stokki (também aceita o EAN/GTIN). Quantidade maior que zero.",
        "6. Valor total em branco = soma de quantidade × valor unitário. Volumes em branco = 1.",
        "7. Nº da NF é opcional (use quando a nota já existir -- ajuda a localizar o pedido depois).",
        "8. Apague as linhas de exemplo (em cinza) antes de enviar. Limite: 2.000 linhas por arquivo.",
        "",
        "Ao subir a planilha no portal, você vê uma prévia por pedido, confere o horário de recebimento de cada destinatário",
        "e confirma. Os pedidos entram na fila e são criados na Stokki automaticamente.",
    ]
    if empresas:
        texto += ["",
                  f"Seu acesso tem {len(empresas)} empresas. Na coluna \"{COLUNA_EMPRESA[1]}\", informe na PRIMEIRA linha de cada pedido",
                  "o CNPJ da empresa dona do pedido (com ou sem pontuação). A mesma planilha pode levar pedidos de várias empresas:"]
        texto += [f"   {formatar_documento(c)}  ·  {n}" for c, n in empresas.items()]
    for i, t in enumerate(texto, start=1):
        c = wi.cell(row=i, column=1, value=t)
        if i == 1:
            c.font = Font(bold=True, size=13)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def xlsx_pedido_stokki(itens: list[dict]) -> bytes:
    """Gera o xlsx no formato do modelo da Stokki
    (modelo_cadastro_de_pedido_de_saida.xlsx: SKU | Quantidade | Valor
    Unitário) pra um pedido -- é esse arquivo que vai em file_excel[]."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Planilha1"
    ws.append(["SKU", "Quantidade", "Valor Unitário"])
    for it in itens:
        q = it.get("quantidade") or 0
        q = int(q) if float(q).is_integer() else float(q)
        vu = it.get("valor_unitario")
        ws.append([str(it.get("sku") or "").strip(), q, float(vu) if vu is not None else None])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── Arquivos temporários (entre "analisar" e "confirmar") ──────────────────────
# Um token por arquivo: .xml (NF-e), .xlsx/.xls (planilha original) ou .json
# (um pedido lido da planilha, já validado, apontando pro token da planilha).

_EXT_TEMP = (".xml", ".xlsx", ".xls", ".xlsm", ".json", ".pdf")


def guardar_temporario(conteudo: bytes, extensao: str = "xml") -> str:
    PASTA_TEMP.mkdir(parents=True, exist_ok=True)
    ext = (extensao or "xml").lower().lstrip(".")
    if f".{ext}" not in _EXT_TEMP:
        ext = "bin"
    token = secrets.token_urlsafe(18)
    (PASTA_TEMP / f"{token}.{ext}").write_bytes(conteudo)
    return token


def guardar_temporario_pedido(pedido: dict, token_planilha: str) -> str:
    dados = {k: v for k, v in pedido.items()}
    dados["arquivo_token"] = token_planilha
    return guardar_temporario(json.dumps(dados, ensure_ascii=False).encode("utf-8"), "json")


def _caminho_temporario(token: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_\-]{10,40}", token or ""):
        raise ErroEnvio("Arquivo temporário inválido.")
    for ext in _EXT_TEMP:
        caminho = PASTA_TEMP / f"{token}{ext}"
        if caminho.is_file():
            return caminho
    raise ErroEnvio("O arquivo analisado já expirou -- envie o arquivo de novo.")


def limpar_temporarios() -> int:
    if not PASTA_TEMP.is_dir():
        return 0
    limite = time.time() - TEMP_VALIDADE_SEGUNDOS
    removidos = 0
    for p in PASTA_TEMP.iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < limite:
                p.unlink()
                removidos += 1
        except OSError:
            pass
    return removidos


def _caminho_definitivo(cnpj_embarcador: str, chave: str) -> Path:
    pasta = PASTA_XMLS / _so_digitos(cnpj_embarcador)
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta / f"{chave}.xml"


def _caminho_definitivo_planilha(cnpj_embarcador: str, nome_original: str) -> Path:
    pasta = PASTA_XMLS / _so_digitos(cnpj_embarcador) / "planilhas"
    pasta.mkdir(parents=True, exist_ok=True)
    seguro = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(nome_original or "planilha.xlsx").name)[:80] or "planilha.xlsx"
    return pasta / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}_{seguro}"


# ── Validações (item 9: NF-e válida, chave já enviada, emitente = cliente) ─────

def validar_item(conn: sqlite3.Connection, item: dict, cnpj_cliente: str,
                 outras_empresas: dict[str, str] | None = None) -> dict:
    """Devolve {ok, erros[], avisos[], envio_existente} pro item lido.
    `outras_empresas` ({cnpj: nome}): as demais empresas do login de grupo --
    o envio acontece numa empresa por vez (cada uma é um cliente na Stokki)."""
    erros, avisos = [], []
    planilha = item.get("origem") == ORIGEM_PLANILHA
    existente = conn.execute(
        "SELECT id, status, criado_em, codigo_pedido FROM portal_envios WHERE chave_nfe = ?", (item["chave_nfe"],)
    ).fetchone()
    if item["emitente_cnpj"] != _so_digitos(cnpj_cliente):
        do_grupo = (outras_empresas or {}).get(item["emitente_cnpj"])
        if do_grupo:
            erros.append(f"Essa nota é da {do_grupo} ({formatar_documento(item['emitente_cnpj'])}). "
                         f"Troque a empresa no seletor acima e envie de novo.")
        else:
            erros.append(f"O CNPJ emitente da nota ({formatar_documento(item['emitente_cnpj'])} · {item['emitente_nome']}) "
                         f"não é o da sua empresa.")
    if existente and existente["status"] not in (STATUS_ERRO, STATUS_CANCELADO):
        quando = (existente["criado_em"] or "")[:16].replace("-", "/")
        if quando:
            quando = f"{quando[8:10]}/{quando[5:7]}/{quando[:4]} {quando[11:16]}"
        o_que = f"O pedido {item.get('referencia')} já foi enviado" if planilha else "Essa NF-e já foi enviada"
        erros.append(f"{o_que} em {quando} ({ROTULOS_STATUS.get(existente['status'], existente['status'])}"
                     + (f", pedido {existente['codigo_pedido']}" if existente["codigo_pedido"] else "") + ").")
    elif existente:
        avisos.append(f"Já esteve na fila ({ROTULOS_STATUS[existente['status']]}) -- será reenviado.")
    if not item["destinatario_doc"]:
        erros.append("Sem CNPJ/CPF de destinatário." if planilha else "NF-e sem CNPJ/CPF de destinatário.")
    if not item["destinatario_endereco"]:
        avisos.append("Endereço do destinatário vazio" + ("." if planilha else " no XML."))
    return {"ok": not erros, "erros": erros, "avisos": avisos,
            "envio_existente": dict(existente) if existente else None}


# ── Destinatários: horário de recebimento + agendamento (item 8) ───────────────

# Embarcador cujo destinatário sem horário conhecido já sai com este, sem o
# portal perguntar (Hugo, 18/12). Ajuste do destinatário (portal ou cadastro)
# continua valendo; o padrão não é gravado como ajuste.
HORARIO_PADRAO_EMBARCADOR = {
    "50478796000160": ("08:00", "18:00"),   # Padrão Puro
}

def _conjunto_agendamento(config: dict | None) -> set[str]:
    """Documentos flegados como "Agendamento" na planilha BD_CLIENTES
    (mesma fonte da roteirização)."""
    try:
        from regras.clientes_agendamento import carregar_clientes_agendamento
        caminho = ((config or {}).get("clientes_agendamento") or {}).get("planilha", "")
        return carregar_clientes_agendamento(caminho) if caminho else set()
    except Exception as e:
        logger.warning(f"[envios] planilha de agendamento indisponível: {e}")
        return set()


def _horarios_conhecidos(config: dict | None, documentos: set[str]) -> dict[str, tuple[str, str]]:
    """Horário já conhecido pela roteirização: ajuste manual (tela de
    Planejamento) > planilha BD_CLIENTES."""
    saida: dict[str, tuple[str, str]] = {}
    try:
        from regras.complexidade_entrega import carregar_ajustes_manuais, carregar_horarios
        for doc, aj in carregar_ajustes_manuais().items():
            if doc in documentos:
                saida[doc] = (aj["horario_atendimento_inicio"], aj["horario_atendimento_fim"])
        caminho = ((config or {}).get("complexidade_entrega") or {}).get("planilha", "")
        if caminho:
            for doc, (ini, fim) in carregar_horarios(caminho).items():
                if doc in documentos and doc not in saida:
                    saida[doc] = (ini, fim)
    except Exception as e:
        logger.warning(f"[envios] horários da roteirização indisponíveis: {e}")
    return saida


def info_destinatarios(conn: sqlite3.Connection, cnpj_embarcador: str, itens: list[dict], config: dict | None) -> dict[str, dict]:
    """{documento: {nome, horario_inicio, horario_fim, requer_agendamento,
    conhecido}} -- 'conhecido' False = o portal precisa perguntar o horário
    (uma vez por CNPJ/CPF, item 8)."""
    docs = {i["destinatario_doc"] for i in itens if i.get("destinatario_doc")}
    if not docs:
        return {}
    nomes = {}
    for i in itens:
        nomes.setdefault(i.get("destinatario_doc"), i.get("destinatario_nome"))
    emb = _so_digitos(cnpj_embarcador)
    proprios = {r["documento"]: dict(r) for r in conn.execute(
        f"SELECT * FROM portal_destinatarios WHERE cnpj_embarcador = ? AND documento IN ({','.join('?' * len(docs))})",
        (emb, *sorted(docs)))}
    externos = _horarios_conhecidos(config, docs)
    agendamento = _conjunto_agendamento(config)
    saida = {}
    for doc in docs:
        p = proprios.get(doc)
        if p and p.get("horario_inicio") and p.get("horario_fim"):
            ini, fim, conhecido, origem = p["horario_inicio"], p["horario_fim"], True, "portal"
        elif doc in externos:
            ini, fim = externos[doc]
            conhecido, origem = True, "cadastro"
        elif emb in HORARIO_PADRAO_EMBARCADOR:
            (ini, fim), conhecido, origem = HORARIO_PADRAO_EMBARCADOR[emb], True, "padrao"
        else:
            ini, fim, conhecido, origem = "", "", False, ""
        saida[doc] = {
            "documento": doc, "documento_formatado": formatar_documento(doc), "nome": nomes.get(doc) or (p or {}).get("nome") or "",
            "horario_inicio": ini, "horario_fim": fim, "conhecido": conhecido, "origem": origem,
            "requer_agendamento": bool((p or {}).get("requer_agendamento")) or (doc in agendamento),
        }
    return saida


def gravar_destinatario(conn: sqlite3.Connection, cnpj_embarcador: str, documento: str, nome: str,
                        horario_inicio: str, horario_fim: str, requer_agendamento: bool, config: dict | None = None) -> None:
    """Guarda o horário de recebimento do destinatário e repassa pra
    roteirização (ajustes_complexidade_cliente, a mesma tabela que a tela
    de Planejamento usa -- prioridade sobre a planilha)."""
    ini, fim = _hora_valida(horario_inicio), _hora_valida(horario_fim)
    if not ini or not fim:
        raise ErroEnvio("Informe o horário de recebimento no formato HH:MM (início e fim).")
    if ini >= fim:
        raise ErroEnvio("O horário final de recebimento precisa ser depois do inicial.")
    doc = _so_digitos(documento)
    conn.execute("""
        INSERT INTO portal_destinatarios (cnpj_embarcador, documento, nome, horario_inicio, horario_fim, requer_agendamento, atualizado_em)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(cnpj_embarcador, documento) DO UPDATE SET
            nome = COALESCE(NULLIF(excluded.nome, ''), portal_destinatarios.nome),
            horario_inicio = excluded.horario_inicio, horario_fim = excluded.horario_fim,
            requer_agendamento = excluded.requer_agendamento, atualizado_em = excluded.atualizado_em
    """, (_so_digitos(cnpj_embarcador), doc, nome or "", ini, fim, int(bool(requer_agendamento)), _agora()))
    conn.commit()
    try:
        from regras.complexidade_entrega import (carregar_ajustes_manuais, carregar_niveis, classificar_nivel,
                                                 definir_ajuste_manual)
        ajuste = carregar_ajustes_manuais().get(doc)
        if ajuste:
            nivel = ajuste["nivel_dificuldade"]
        else:
            mapa = {}
            caminho = ((config or {}).get("complexidade_entrega") or {}).get("planilha", "")
            if caminho:
                try:
                    mapa = carregar_niveis(caminho)
                except Exception:
                    mapa = {}
            nivel, _, _ = classificar_nivel(doc, mapa)
        definir_ajuste_manual(doc, nivel, ini, fim)
    except Exception as e:
        logger.warning(f"[envios] não consegui repassar o horário de {doc} pra roteirização: {e}")


# ── Parâmetros da Stokki por embarcador ────────────────────────────────────────

def config_stokki_cliente(conn: sqlite3.Connection, cnpj_embarcador: str, config: dict | None) -> dict:
    """Parâmetros do wizard de importação pra este embarcador: client_id da
    tabela interno (stkkc_id); o resto de portal_clientes_envio, com
    padrão em config.yaml (portal_cliente.stokki_padrao)."""
    emb = _so_digitos(cnpj_embarcador)
    row = conn.execute("SELECT cnpj_embarcador, apelido, nome_remetente, stkkc_id, sender_id, email FROM interno WHERE cnpj_embarcador = ?",
                       (emb,)).fetchone()
    if not row:
        raise ErroEnvio("Embarcador não cadastrado (tabela interno).")
    padrao = ((config or {}).get("portal_cliente") or {}).get("stokki_padrao") or {}
    proprio = conn.execute("SELECT * FROM portal_clientes_envio WHERE cnpj = ?", (emb,)).fetchone()
    proprio = dict(proprio) if proprio else {}
    stkkc = row["stkkc_id"]
    regra = proprio.get("regra_xml") or REGRAS_PADRAO_POR_STKKC.get(int(stkkc) if stkkc else -1, "nenhuma")
    return {
        "cnpj": emb,
        "nome": row["apelido"] or row["nome_remetente"] or emb,
        "emails": [e.strip() for e in re.split(r"[,;\t]+", str(row["email"] or "")) if "@" in e],
        "sender_id": row["sender_id"],
        "client_id": str(stkkc) if stkkc else "",
        "warehouse_id": str(proprio.get("warehouse_id") or padrao.get("warehouse_id") or "1"),
        "tipo_transporte": proprio.get("tipo_transporte") or padrao.get("tipo_transporte") or "Fractional (LTL)",
        "embalagem": proprio.get("embalagem") or padrao.get("embalagem") or "Loose Cargo (Boxes)",
        "url_importacao": padrao.get("url_importacao")
        or "https://freshlog.stokki.com.br/pt-br/administrator/inventory/outbound/sale/xml/create/Sale",
        # Importação por planilha (09/09): wizard Excel da Stokki. carrier_id é
        # obrigatório lá (select carregado por cliente); vazio = o worker pega a
        # primeira transportadora do cliente (ou a que casar com carrier_nome).
        "url_importacao_excel": padrao.get("url_importacao_excel")
        or "https://freshlog.stokki.com.br/pt-br/administrator/inventory/outbound/create/excel",
        "carrier_id": str(proprio.get("carrier_id") or padrao.get("carrier_id") or ""),
        "carrier_nome": padrao.get("carrier_nome") or "",
        "prioridade": proprio.get("prioridade") or padrao.get("prioridade") or "",
        "regra_xml": regra if regra in REGRAS_XML else "nenhuma",
        "envio_ativo": bool(proprio.get("envio_ativo", 1)),
    }


def envio_bloqueado(conn: sqlite3.Connection, cnpj_embarcador: str, bloqueados_stokki: set[str] | None = None) -> bool:
    """Cliente bloqueado: envio desativado em portal_clientes_envio (sem linha =
    liberado) OU na lista de bloqueados lida AGORA da Stokki (bloqueados_stokki,
    de stokki.clientes_situacao.bloqueados_ao_vivo; None = nao consultada)."""
    r = conn.execute("SELECT envio_ativo FROM portal_clientes_envio WHERE cnpj = ?", (_so_digitos(cnpj_embarcador),)).fetchone()
    if r and not r["envio_ativo"]:
        return True
    return _so_digitos(cnpj_embarcador) in (bloqueados_stokki or ())


def exigir_cliente_liberado(conn: sqlite3.Connection, cnpjs: list[str], config: dict | None) -> None:
    """Consulta a Stokki na hora e levanta ErroEnvio se algum dos CNPJs estiver bloqueado."""
    from stokki import clientes_situacao
    ao_vivo = clientes_situacao.bloqueados_ao_vivo(config)
    for cnpj in cnpjs:
        if envio_bloqueado(conn, cnpj, ao_vivo):
            raise ErroEnvio(MSG_CLIENTE_BLOQUEADO)


def definir_parametros_cliente(conn: sqlite3.Connection, cnpj: str, **campos) -> None:
    permitidos = {"regra_xml", "warehouse_id", "tipo_transporte", "embalagem", "envio_ativo", "carrier_id", "prioridade"}
    campos = {k: v for k, v in campos.items() if k in permitidos and v is not None}
    if "regra_xml" in campos and campos["regra_xml"] not in REGRAS_XML:
        raise ErroEnvio(f"Regra de XML desconhecida: {campos['regra_xml']!r} (válidas: {', '.join(REGRAS_XML)}).")
    atual = conn.execute("SELECT * FROM portal_clientes_envio WHERE cnpj = ?", (_so_digitos(cnpj),)).fetchone()
    base = dict(atual) if atual else {"regra_xml": None, "warehouse_id": None, "tipo_transporte": None, "embalagem": None,
                                      "envio_ativo": 1, "carrier_id": None, "prioridade": None}
    base.update(campos)
    conn.execute("""
        INSERT INTO portal_clientes_envio (cnpj, regra_xml, warehouse_id, tipo_transporte, embalagem, envio_ativo, carrier_id, prioridade, atualizado_em)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(cnpj) DO UPDATE SET regra_xml = excluded.regra_xml, warehouse_id = excluded.warehouse_id,
            tipo_transporte = excluded.tipo_transporte, embalagem = excluded.embalagem,
            envio_ativo = excluded.envio_ativo, carrier_id = excluded.carrier_id, prioridade = excluded.prioridade,
            atualizado_em = excluded.atualizado_em
    """, (_so_digitos(cnpj), base["regra_xml"], base["warehouse_id"], base["tipo_transporte"], base["embalagem"],
          int(bool(base["envio_ativo"])), base.get("carrier_id") or None, base.get("prioridade") or None, _agora()))
    conn.commit()


# ── Confirmar envio (entra na fila) ────────────────────────────────────────────

def _identificar_area(servicos: list[dict], api_key: str | None):
    """Indireção pra teste; a regra mora na roteirização."""
    pasta = str(_RAIZ / "roteirizacao")
    if pasta not in sys.path:
        sys.path.insert(0, pasta)
    from notificar_area_nao_atendida import identificar_area_nao_atendida
    return identificar_area_nao_atendida(servicos, api_key)


def _tipo_transportadora(nome: str, cnpj: str) -> str | None:
    """Tipo (ENTREGA/RETIRADA/TERCEIROS) da transportadora do XML na
    cadastro de transportadoras; None se não há transportadora, é desconhecida ou
    está em conflito no cadastro."""
    if not nome and not cnpj:
        return None
    from regras.transportadoras import CatalogoTransportadoras
    catalogo = CatalogoTransportadoras.carregar_do_banco(DB_PATH)
    resultado = catalogo.resolver(nome, cnpj=cnpj)
    return None if resultado.conflito else resultado.tipo


def classificar_area_envio(nfe: dict, config: dict | None) -> str | None:
    """Mesma regra da roteirização (região de dia fixo -> ok; UF != SP ->
    fora_sp; SP a mais de RAIO_GRANDE_SP_KM do centro -> sp_nao_atendido).
    Monta um serviço sintético no formato de endereço da Vuupt. Qualquer
    falha (sem chave, geocodificação) deixa passar: nunca segura pedido
    por falta de dado. Desliga com portal_cliente.envios.bloqueio_area_ativo."""
    if not chaves_sistema.ligado(config, "portal_cliente.envios.bloqueio_area_ativo"):
        return None
    # Hugo 24/09 (caso PS-40084): transportadora do XML cadastrada como
    # redespacho ou retirada -> a importação troca o endereço pelo galpão
    # (regras/endereco.py), então a cidade do destinatário não importa.
    try:
        if _tipo_transportadora(nfe.get("transportadora_nome") or "", nfe.get("transportadora_cnpj") or "") in ("TERCEIROS", "RETIRADA"):
            return None
    except Exception as e:
        logger.warning(f"consulta ao cadastro de transportadoras falhou ({e}); seguindo com a checagem de área da NF {nfe.get('numero_nf')}")
    cidade_uf = f"{nfe.get('destinatario_municipio') or ''} - {nfe.get('destinatario_uf') or ''}".strip(" -")
    endereco = ", ".join(p for p in (nfe.get("destinatario_endereco"), cidade_uf, nfe.get("destinatario_cep")) if p)
    api_key = ((config or {}).get("google_maps", {}) or {}).get("api_key") or ""
    try:
        for _servico, tipo in _identificar_area([{"id": 0, "address": endereco}], api_key):
            return tipo
        return None
    except Exception as e:
        logger.warning(f"classificar_area_envio falhou ({e}); deixando passar NF {nfe.get('numero_nf')}")
        return None


def _regioes_dia_fixo():
    """roteirizacao/regioes_dia_fixo.py (caminho pelo próprio arquivo: os
    testes trocam _RAIZ por uma pasta temporária)."""
    pasta = str(Path(__file__).resolve().parent.parent / "roteirizacao")
    if pasta not in sys.path:
        sys.path.insert(0, pasta)
    import regioes_dia_fixo
    return regioes_dia_fixo


def _endereco_sintetico(nfe: dict) -> str:
    """Endereço no formato da Vuupt ('..., Cidade - UF, CEP, Brasil'), que é o
    que regioes_dia_fixo.extrair_cidade lê."""
    cidade_uf = f"{nfe.get('destinatario_municipio') or ''} - {nfe.get('destinatario_uf') or ''}".strip(" -")
    partes = [nfe.get("destinatario_endereco") or "S/N", cidade_uf, nfe.get("destinatario_cep")]
    return ", ".join(p for p in partes if p) + ", Brasil"


def avisos_fora_dia_fixo(itens: list[dict], config: dict | None = None) -> list[dict]:
    """Itens do confirmar (mesmo formato de confirmar_envios) com data de
    agendamento escolhida fora do dia de visita da região do destino (Hugo,
    03/10 -- spec dias fixos v2, 5.2). Fica de fora: sem data, agendamento
    pendente, data inválida ou passada, e quem já confirmou assim mesmo
    (aceita_fora_dia_fixo). Relê o temporário, como confirmar_envios."""
    rdf = _regioes_dia_fixo()
    hoje = date.today()
    avisos = []
    for item in itens:
        if item.get("aceita_fora_dia_fixo") or item.get("agendamento_pendente") or not item.get("agendamento_data"):
            continue
        try:
            data = date.fromisoformat(str(item.get("agendamento_data")))
        except ValueError:
            continue
        if data < hoje:
            continue
        caminho = _caminho_temporario(item.get("token", ""))
        conteudo = caminho.read_bytes()
        nfe = json.loads(conteudo.decode("utf-8")) if caminho.suffix == ".json" else ler_nfe(conteudo)
        if (caminho.suffix != ".json" and endereco_entrega.entrega_ativa(config)
                and item.get("entrega_escolha") in ("cliente", "ultima_entrega")):
            try:
                nfe = endereco_entrega.aplicar_entrega(nfe, endereco_entrega.montar_endereco(item.get("entrega_endereco") or {}))
            except endereco_entrega.ErroEndereco:
                continue  # o confirmar recusa com a mensagem certa
        regra = rdf.regra_dia_fixo_do_servico({"address": _endereco_sintetico(nfe)})
        if not regra or rdf.data_valida_na_regiao(regra, data):
            continue
        avisos.append({"token": item.get("token"), "rotulo": rotulo_envio(nfe),
                       "destinatario_nome": nfe.get("destinatario_nome") or "",
                       "data_br": data.strftime("%d/%m/%Y"), "regiao": regra.get("regiao") or regra["nome"],
                       "dias": rdf.descricao_dias(regra)})
    return avisos


MSG_XD_AUSENTE = "Produto XD não encontrado no cadastro do embarcador na Stokki. A Fresh Log foi avisada."
MSG_CLIENTE_BLOQUEADO = ("O envio de pedidos está bloqueado para a sua empresa e por isso não foi possível lançar o pedido. "
                         "Entre em contato com o Atendimento da Fresh Log para saber os detalhes do bloqueio.")


def fluxos_para_envio(conn: sqlite3.Connection, cnpj_embarcador: str) -> tuple[list[str], dict]:
    """(fluxos que o embarcador pode usar agora, {"codigo", "erro"} do XD).
    Cross sai da lista quando o XD não está no catálogo (Hugo, 25/10:
    avisa cliente e atendimento em vez de mandar o pedido sem XD). Lista
    vazia = o embarcador só tem Cross e o XD falta: nada pode ser enviado."""
    from nucleo import fluxo_embarcador as fe
    try:
        f = fe.fluxos_do_embarcador(conn, cnpj=cnpj_embarcador)
    except ValueError:
        return ["armazenagem"], {"codigo": None, "erro": None}
    disp = list(f["fluxos"])
    if "cross" in disp and not f["codigo_xd"]:
        disp.remove("cross")
    return disp, {"codigo": f["codigo_xd"], "erro": f["erro_xd"]}


def primeiro_aviso_xd_do_dia(conn: sqlite3.Connection, cnpj_embarcador: str, hoje: date | None = None) -> bool:
    """True só na primeira vez do dia por embarcador: cada prévia do portal
    detecta o XD ausente, mas o atendimento recebe um e-mail por dia (sem
    isso, reenvios em série virariam e-mails em série). Faz commit."""
    conn.execute("CREATE TABLE IF NOT EXISTS avisos_xd_ausente (cnpj TEXT NOT NULL, dia TEXT NOT NULL, "
                 "PRIMARY KEY (cnpj, dia))")
    cur = conn.execute("INSERT OR IGNORE INTO avisos_xd_ausente (cnpj, dia) VALUES (?, ?)",
                       (_so_digitos(cnpj_embarcador), (hoje or date.today()).isoformat()))
    conn.commit()
    return cur.rowcount == 1


def escolher_fluxo(item: dict, disponiveis: list[str], origem: str, rotulo: str = "") -> str:
    """Fluxo do pedido (Hugo, 24/10: com mais de um fluxo, o embarcador
    informa). Um fluxo só: é ele, sem perguntar. Pedido de planilha não tem
    NF-e, então não pode ir em Cross (o Cross troca a NF depois)."""
    disp = [f for f in FLUXOS if f in (disponiveis or [])] or ["armazenagem"]
    if origem == ORIGEM_PLANILHA:
        if str(item.get("fluxo") or "").strip() == "cross" or disp == ["cross"]:
            raise ErroEnvio(f"{rotulo}: pedido de planilha não pode ir em Cross; envie o XML da NF-e.")
        disp = [f for f in disp if f != "cross"]
    if len(disp) == 1:
        return disp[0]
    fluxo = str(item.get("fluxo") or "").strip()
    if fluxo not in disp:
        nomes = [FLUXO_ROTULOS[f] for f in disp]
        raise ErroEnvio(f"{rotulo}: informe o fluxo ({', '.join(nomes[:-1])} ou {nomes[-1]}).")
    return fluxo


def _resolver_entrega(conn: sqlite3.Connection, item: dict, nfe: dict, emb: str, sender_id: int | None,
                      config: dict | None) -> dict:
    """Endereço de entrega de um XML no confirmar (spec 2026-10-27): recalcula
    o caso no servidor, valida o endereço pelo CEP e devolve o nfe com
    _entrega_origem (fiscal|nota|cliente|ultima_entrega) e _entrega_json.
    Chave desligada: só registra a origem, pra memória já se formar."""
    rot = rotulo_envio(nfe)
    if not endereco_entrega.entrega_ativa(config):
        return {**nfe, "_entrega_origem": "nota" if nfe.get("endereco_fiscal") else "fiscal", "_entrega_json": None}
    caso = endereco_entrega.classificar_entrega(conn, nfe, emb, sender_id)
    escolha = item.get("entrega_escolha") or ""
    if escolha not in ("", "fiscal", "cliente", "ultima_entrega"):
        raise ErroEnvio(f"{rot}: escolha de endereço inválida.")
    if caso["modo"] in ("nota", "terceiros", "retirada"):
        if escolha not in ("", "fiscal"):
            raise ErroEnvio(f"{rot}: este pedido não aceita troca de endereço.")
        return {**nfe, "_entrega_origem": "nota" if caso["modo"] == "nota" else "fiscal", "_entrega_json": None}
    if caso["modo"] == "sugestao" and not escolha:
        raise ErroEnvio(f"{rot}: escolha onde entregar (no último pedido a entrega foi em outro endereço).")
    if escolha == "ultima_entrega" and caso["modo"] != "sugestao":
        raise ErroEnvio(f"{rot}: não há entrega anterior em outro endereço pra repetir.")
    if escolha not in ("cliente", "ultima_entrega"):
        return {**nfe, "_entrega_origem": "fiscal", "_entrega_json": None}
    try:
        end = endereco_entrega.montar_endereco(item.get("entrega_endereco") or {})
    except endereco_entrega.ErroEndereco as e:
        raise ErroEnvio(f"{rot}: {e}")
    gravado = {**end, "documento": nfe["destinatario_doc"], "nome": nfe["destinatario_nome"]}
    return {**endereco_entrega.aplicar_entrega(nfe, end), "_entrega_origem": escolha,
            "_entrega_json": json.dumps(gravado, ensure_ascii=False)}


def confirmar_envios(conn: sqlite3.Connection, cnpj_embarcador: str, itens: list[dict], enviado_por: str,
                     config: dict | None, regra_xml: str, fluxos_disponiveis: list[str] | None = None,
                     sender_id: int | None = None, por_empresa: dict[str, dict] | None = None) -> list[dict]:
    """Cada item: {token, horario_inicio?, horario_fim?, agendamento_data?,
    agendamento_hora_inicio?, agendamento_hora_fim?, agendamento_pendente?,
    observacoes?, entrega_escolha?, entrega_endereco?}. Relê o XML temporário
    (nunca confia no que o navegador mandou), revalida, grava o definitivo e
    cria a linha NA_FILA. sender_id: da empresa do envio, pra memória do
    endereço de entrega (_resolver_entrega).
    por_empresa (login de grupo sem seletor, 12/11): {cnpj: {"regra_xml",
    "fluxos", "sender_id"}} das empresas do login. A empresa de cada item é
    o emitente do próprio temporário (XML ou pedido de planilha) e os três
    parâmetros avulsos são ignorados; tudo é validado antes de gravar."""
    def _contexto(cnpj: str) -> dict:
        if por_empresa is None:
            return {"regra_xml": regra_xml, "fluxos": fluxos_disponiveis, "sender_id": sender_id}
        ctx = por_empresa.get(cnpj)
        if ctx is None:
            raise ErroEnvio(f"O CNPJ emitente ({formatar_documento(cnpj)}) não é de uma empresa do seu acesso.")
        return ctx

    from stokki import clientes_situacao
    bloqueados_stokki = clientes_situacao.bloqueados_ao_vivo(config) if itens else None   # 1 consulta por confirmacao
    emb_padrao = _so_digitos(cnpj_embarcador)
    if por_empresa is None and fluxos_disponiveis is not None and not fluxos_disponiveis:
        raise ErroEnvio(MSG_XD_AUSENTE)  # só Cross e o XD falta (fluxos_para_envio)
    criados = []
    lidos = []
    for item in itens:
        caminho = _caminho_temporario(item.get("token", ""))
        conteudo = caminho.read_bytes()
        if caminho.suffix == ".json":
            # pedido lido de uma planilha (gravado pelo servidor em analisar)
            nfe = json.loads(conteudo.decode("utf-8"))
            if nfe.get("origem") != ORIGEM_PLANILHA or (
                    por_empresa is None and _so_digitos(nfe.get("emitente_cnpj")) != emb_padrao):
                raise ErroEnvio("Pedido temporário inválido -- envie a planilha de novo.")
            if nfe.get("data_expedicao") and nfe["data_expedicao"] < date.today().isoformat():
                nfe["data_expedicao"] = date.today().isoformat()
        else:
            nfe = ler_nfe(conteudo)
            nfe["origem"] = ORIGEM_XML
        emb = emb_padrao if por_empresa is None else _so_digitos(nfe.get("emitente_cnpj"))
        ctx = _contexto(emb)
        if envio_bloqueado(conn, emb, bloqueados_stokki):
            raise ErroEnvio(f"{rotulo_envio(nfe)}: {MSG_CLIENTE_BLOQUEADO}" if por_empresa else MSG_CLIENTE_BLOQUEADO)
        if ctx["fluxos"] is not None and not ctx["fluxos"]:
            raise ErroEnvio(f"{rotulo_envio(nfe)}: {MSG_XD_AUSENTE}")
        v = validar_item(conn, nfe, emb)
        if not v["ok"]:
            raise ErroEnvio(f"{rotulo_envio(nfe)}: " + " ".join(v["erros"]))
        nfe["_fluxo"] = escolher_fluxo(item, ctx["fluxos"] or ["armazenagem"], nfe.get("origem") or ORIGEM_XML,
                                       rotulo_envio(nfe))
        # Transportadora escolhida na prévia: antes do endereço e da área, que
        # dependem do tipo dela (retirada/redespacho não checam região).
        # Planilha: a transportadora vem da coluna da planilha (resolvida em analisar e
        # gravada no pedido temporário, nunca do que o navegador manda aqui).
        tid = item.get("transportadora_id")
        if nfe.get("origem") != ORIGEM_XML:
            if tid:
                raise ErroEnvio(f"{rotulo_envio(nfe)}: pedido de planilha não aceita troca de transportadora na prévia.")
            tid = nfe.get("transportadora_id")
        if tid:
            try:
                transp = transportadora_envio.resolver(conn, tid)
            except transportadora_envio.ErroTransportadora as e:
                raise ErroEnvio(f"{rotulo_envio(nfe)}: {e}")
            nfe = {**transportadora_envio.aplicar_no_nfe(nfe, transp), "_transp_json": transportadora_envio.gravar_json(transp)}
        # Endereço de entrega escolhido na prévia (27/10): antes da área, pra
        # área, dia fixo e gravação já usarem o endereço de entrega.
        if nfe.get("origem") == ORIGEM_XML:
            nfe = _resolver_entrega(conn, item, nfe, emb, ctx["sender_id"], config)
        # Área não atendida (Hugo, 23/09): classifica AQUI, antes de qualquer
        # escrita -- a geocodificação grava cache por outra conexão e travaria
        # ~5 s por NF se já houvesse transação de escrita aberta nesta.
        nfe["_bloqueio_motivo"] = classificar_area_envio(nfe, config)
        lidos.append((item, caminho, conteudo, nfe, v["envio_existente"], emb, ctx))

    dest_info = {e: info_destinatarios(conn, e, [x[3] for x in lidos if x[5] == e], config) for e in {x[5] for x in lidos}}
    hoje = date.today()
    planilhas_movidas: dict[tuple[str, str], Path] = {}
    for item, caminho, conteudo, nfe, existente, emb, ctx in lidos:
        d = dest_info[emb].get(nfe["destinatario_doc"], {})
        ini = _hora_valida(item.get("horario_inicio")) or d.get("horario_inicio") or ""
        fim = _hora_valida(item.get("horario_fim")) or d.get("horario_fim") or ""
        if not ini or not fim:
            raise ErroEnvio(f"{rotulo_envio(nfe)}: informe o horário de recebimento de {nfe['destinatario_nome']}.")
        if not d.get("conhecido") or (item.get("horario_inicio") and (ini, fim) != (d.get("horario_inicio"), d.get("horario_fim"))):
            gravar_destinatario(conn, emb, nfe["destinatario_doc"], nfe["destinatario_nome"], ini, fim,
                                bool(item.get("requer_agendamento", d.get("requer_agendamento"))), config)

        requer = bool(item.get("requer_agendamento", d.get("requer_agendamento")))
        ag_data = ag_ini = ag_fim = None
        pendente = 0
        if requer:
            if item.get("agendamento_pendente"):
                pendente = 1
            else:
                try:
                    ag = date.fromisoformat(str(item.get("agendamento_data") or ""))
                except ValueError:
                    raise ErroEnvio(f"{rotulo_envio(nfe)}: {nfe['destinatario_nome']} recebe só com agendamento -- "
                                    f"informe a data ou marque 'Agendamento pendente'.")
                if ag < hoje:
                    raise ErroEnvio(f"{rotulo_envio(nfe)}: a data de agendamento precisa ser a partir de hoje.")
                ag_data = ag.isoformat()
                ag_ini = _hora_valida(item.get("agendamento_hora_inicio")) or ini
                ag_fim = _hora_valida(item.get("agendamento_hora_fim")) or fim

        planilha = nfe.get("origem") == ORIGEM_PLANILHA
        if planilha:
            # a planilha original é guardada UMA vez por arquivo; cada pedido
            # aponta pra ela (xml_path) e leva os próprios itens em itens_json
            # (login de grupo: uma cópia por empresa que tem pedido no arquivo;
            # o temporário só sai no fim, depois da última cópia)
            tk = nfe.get("arquivo_token", "")
            destino = planilhas_movidas.get((tk, emb))
            if destino is None:
                origem_plan = _caminho_temporario(tk)
                destino = _caminho_definitivo_planilha(emb, nfe.get("nome_arquivo") or origem_plan.name)
                destino.write_bytes(origem_plan.read_bytes())
                planilhas_movidas[(tk, emb)] = destino
        else:
            destino = _caminho_definitivo(emb, nfe["chave_nfe"])
            destino.write_bytes(conteudo)
        try:
            caminho.unlink()
        except OSError:
            pass
        agora = _agora()
        obs = (item.get("observacoes") or nfe.get("observacoes") or "")[:500]
        motivo = nfe.get("_bloqueio_motivo")
        campos = {
            "cnpj_embarcador": emb, "chave_nfe": nfe["chave_nfe"], "numero_nf": nfe["numero_nf"], "serie": nfe["serie"],
            "emitida_em": nfe["emitida_em"], "destinatario_doc": nfe["destinatario_doc"], "destinatario_nome": nfe["destinatario_nome"],
            "destinatario_endereco": nfe["destinatario_endereco"], "destinatario_bairro": nfe["destinatario_bairro"],
            "destinatario_municipio": nfe["destinatario_municipio"], "destinatario_uf": nfe["destinatario_uf"],
            "destinatario_cep": nfe["destinatario_cep"], "destinatario_telefone": nfe["destinatario_telefone"],
            "endereco_fiscal": nfe.get("endereco_fiscal") or None,
            "volumes": nfe["volumes"], "peso_kg": nfe["peso_kg"], "valor_nf": nfe["valor_nf"], "itens": nfe["itens"],
            "xml_path": str(destino.relative_to(_RAIZ)), "regra_xml": None if planilha else ctx["regra_xml"],
            "status": STATUS_AGUARDANDO_LIBERACAO if motivo else STATUS_NA_FILA, "tentativas": 0,
            "bloqueio_motivo": motivo, "bloqueio_chamado_id": None,
            "erro": None, "resposta_stokki": None, "codigo_pedido": None, "horario_inicio": ini, "horario_fim": fim,
            "requer_agendamento": int(requer), "agendamento_data": ag_data, "agendamento_hora_inicio": ag_ini,
            "agendamento_hora_fim": ag_fim, "agendamento_pendente": pendente, "agendamento_aplicado_em": None,
            "observacoes": obs, "enviado_por": enviado_por, "fluxo": nfe["_fluxo"],
            "criado_em": agora, "atualizado_em": agora, "enviado_stokki_em": None, "criado_stokki_em": None,
            "origem": ORIGEM_PLANILHA if planilha else ORIGEM_XML,
            "referencia": nfe.get("referencia") if planilha else None,
            "itens_json": json.dumps({
                "itens": nfe.get("itens_lista") or [],
                "destinatario": {k: nfe.get(k, "") for k in ("destinatario_logradouro", "destinatario_numero", "destinatario_complemento",
                                                             "destinatario_email")},
            }, ensure_ascii=False) if planilha else None,
            "data_expedicao": nfe.get("data_expedicao") if planilha else None,
            "linhas_planilha": ",".join(str(n) for n in nfe.get("linhas") or []) if planilha else None,
            "endereco_entrega_origem": nfe.get("_entrega_origem"), "endereco_entrega_json": nfe.get("_entrega_json"),
            "transportadora_json": nfe.get("_transp_json"),
        }
        if existente:
            sets = ", ".join(f"{k} = ?" for k in campos if k != "chave_nfe")
            conn.execute(f"UPDATE portal_envios SET {sets} WHERE id = ?",
                         (*[v for k, v in campos.items() if k != "chave_nfe"], existente["id"]))
            envio_id = existente["id"]
        else:
            cols = ", ".join(campos)
            conn.execute(f"INSERT INTO portal_envios ({cols}) VALUES ({','.join('?' * len(campos))})", tuple(campos.values()))
            envio_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        criados.append({"id": envio_id, "token": item.get("token"), "cnpj_embarcador": emb, "numero_nf": nfe["numero_nf"], "referencia": nfe.get("referencia"),
                        "origem": campos["origem"], "destinatario_nome": nfe["destinatario_nome"],
                        "status": campos["status"], "bloqueio_motivo": motivo,
                        "destinatario_municipio": nfe["destinatario_municipio"], "destinatario_uf": nfe["destinatario_uf"]})
    for tk, _emb in planilhas_movidas:
        try:
            _caminho_temporario(tk).unlink()
        except (OSError, ErroEnvio):   # mesmo arquivo, segunda empresa: já saiu
            pass
    conn.commit()
    return criados


# ── Listagem / detalhe ─────────────────────────────────────────────────────────

def _dt_br(valor: str | None) -> str:
    if not valor:
        return ""
    try:
        return datetime.strptime(valor[:19], "%Y-%m-%d %H:%M:%S").strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return valor


def _pode_reagendar(status: str, cancelamento_pedido: bool) -> bool:
    """Botao Reagendar da tabela (_linha)."""
    return status in (STATUS_NA_FILA, STATUS_CRIADO, STATUS_DUPLICADO) and not cancelamento_pedido


def _servidor_aceita_reagendar(status: str, cancelamento_pedido: bool) -> bool:
    """Guarda do aplicar_acao: alem dos status do botao, aceita ERRO e AGUARDANDO_LIBERACAO
    porque o card 'Precisa da sua atencao' (Definir data) posta reagendar neles."""
    return status in (STATUS_NA_FILA, STATUS_CRIADO, STATUS_DUPLICADO, STATUS_ERRO,
                      STATUS_AGUARDANDO_LIBERACAO) and not cancelamento_pedido


def _linha(r: sqlite3.Row, solicitacoes: dict[int, list]) -> dict:
    d = dict(r)
    pend = [s for s in solicitacoes.get(d["id"], []) if s["status"] == "PENDENTE"]
    cancelamento_pedido = d["status"] == STATUS_CANCELANDO or any(s["tipo"] == "cancelar" for s in pend)
    d.setdefault("origem", ORIGEM_XML)
    # Cancelamento solicitado (pedido ja criado na Stokki, a Fresh Log ainda
    # vai cancelar): o portal para de cobrar agendamento e nao oferece
    # reagendar -- a unica pendencia que fica e a do cancelamento (Hugo,
    # 06/10, caso PS-39959: cobrou "Definir data" por 2 semanas depois do
    # cliente pedir pra cancelar).
    if cancelamento_pedido:
        d["agendamento_pendente"] = 0
    d["endereco_fiscal"] = d.get("endereco_fiscal") or ""
    d["endereco_entrega_origem"] = d.get("endereco_entrega_origem") or ""
    d.update({
        "status_rotulo": ROTULOS_STATUS.get(d["status"], d["status"]),
        "criado_em_br": _dt_br(d["criado_em"]),
        "criado_stokki_em_br": _dt_br(d["criado_stokki_em"]),
        "emitida_em_br": _dt_br(d["emitida_em"]),
        "destinatario_doc_formatado": formatar_documento(d["destinatario_doc"] or ""),
        "endereco_curto": ", ".join(p for p in (d["destinatario_endereco"], d["destinatario_bairro"], d["destinatario_municipio"]) if p),
        "agendamento_data_br": "/".join(reversed(d["agendamento_data"].split("-"))) if d.get("agendamento_data") else "",
        "rotulo": rotulo_envio(d),
        "documento_curto": d.get("numero_nf") or d.get("referencia") or "",
        "data_expedicao_br": "/".join(reversed(d["data_expedicao"].split("-"))) if d.get("data_expedicao") else "",
        "arquivo_ext": Path(d.get("xml_path") or "").suffix.lstrip(".").lower() or "xml",
        "solicitacoes_pendentes": [{"tipo": s["tipo"], "rotulo": ROTULOS_SOLICITACAO.get(s["tipo"], s["tipo"]),
                                    "criado_em_br": _dt_br(s["criado_em"]), "detalhes": s["detalhes"]} for s in pend],
        "bloqueio_texto": (f"Não atendemos a região de {d.get('destinatario_municipio') or '?'}/{d.get('destinatario_uf') or '?'}."
                           if d["status"] == STATUS_AGUARDANDO_LIBERACAO else ""),
        "bloqueio_chamado_id": d.get("bloqueio_chamado_id"),
        "pode_cancelar": d["status"] in (STATUS_NA_FILA, STATUS_CRIADO, STATUS_ERRO, STATUS_DUPLICADO, STATUS_AGUARDANDO_LIBERACAO,
                                         STATUS_EM_ESPERA_CLIENTE) and not cancelamento_pedido,
        "pode_retomar": d["status"] == STATUS_EM_ESPERA_CLIENTE and not cancelamento_pedido,
        "pode_em_espera": d["status"] in (STATUS_CRIADO, STATUS_DUPLICADO) and not any(s["tipo"] in ("em_espera", "cancelar") for s in pend),
        "pode_reagendar": _pode_reagendar(d["status"], cancelamento_pedido),
        "pode_reenviar": d["status"] in (STATUS_ERRO, STATUS_CANCELADO),
        "pode_alterar_endereco": _pode_alterar_endereco(d),
    })
    d.pop("xml_path", None)
    d.pop("itens_json", None)
    return d


def listar_envios(conn: sqlite3.Connection, cnpj_embarcador: str, dias: int = DIAS_LISTAGEM) -> list[dict]:
    desde = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d 00:00:00")
    emb = _so_digitos(cnpj_embarcador)
    rows = conn.execute(
        "SELECT * FROM portal_envios WHERE cnpj_embarcador = ? AND (criado_em >= ? OR status IN ('NA_FILA','ENVIANDO','AGUARDANDO_LIBERACAO','EM_ESPERA_CLIENTE','RETOMANDO','CANCELANDO')) "
        "ORDER BY criado_em DESC, id DESC", (emb, desde)).fetchall()
    sol = {}
    for s in conn.execute("SELECT * FROM portal_solicitacoes WHERE cnpj_embarcador = ? AND status = 'PENDENTE'", (emb,)):
        sol.setdefault(s["envio_id"], []).append(dict(s))
    linhas = [_linha(r, sol) for r in rows]
    # PS de entrada Cross: enquanto a mercadoria não foi conferida, o cliente vê "Aguardando chegada"
    try:
        aguardando = {r[0] for r in conn.execute(
            "SELECT envio_id FROM portal_entradas WHERE cnpj_embarcador = ? AND fluxo = 'cross' "
            "AND envio_id IS NOT NULL AND conferido_em IS NULL", (emb,))}
    except sqlite3.OperationalError:   # banco sem as colunas do Cross
        aguardando = set()
    for l in linhas:
        if l["id"] in aguardando and l["status"] == STATUS_CRIADO:
            l["status_rotulo"] = "Aguardando chegada"
    # Marca de envio dedicado (Hugo, 23/09): pedidos_dedicados mora no mesmo
    # dados.db; a checagem em sqlite_master cobre banco sem a tabela ainda.
    # 03/10: casa também pelo código do pedido (a marcação automática de data
    # fora do dia fixo não conhece o envio_id) e traz o motivo.
    import pedidos_dedicados
    por_envio: dict[int, dict] = {}
    por_codigo: dict[str, dict] = {}
    if conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'pedidos_dedicados'").fetchone():
        for r in conn.execute("SELECT envio_id, codigo_pedido, valor, marcado_por FROM pedidos_dedicados "
                              "WHERE removido_em IS NULL"):
            info = {"valor": r["valor"]}
            if str(r["marcado_por"] or "").startswith(pedidos_dedicados.POR_FORA_DIA_FIXO):
                info["motivo"] = MOTIVO_DEDICADO_FORA_DIA_FIXO
            if r["envio_id"] is not None:
                por_envio[r["envio_id"]] = info
            if r["codigo_pedido"]:
                por_codigo[r["codigo_pedido"]] = info
    for l in linhas:
        codigo = pedidos_dedicados.normalizar_codigo(l.get("codigo_pedido")) if l.get("codigo_pedido") else None
        l["dedicado"] = por_envio.get(l["id"]) or (por_codigo.get(codigo) if codigo else None)
    return linhas


def resumo_envios(envios: list[dict]) -> dict:
    hoje = date.today().strftime("%d/%m/%Y")
    return {
        "total": len(envios),
        "hoje": sum(1 for e in envios if (e.get("criado_em_br") or "").startswith(hoje)),
        "na_fila": sum(1 for e in envios if e["status"] in STATUS_ABERTOS),
        "criados": sum(1 for e in envios if e["status"] == STATUS_CRIADO),
        "erros": sum(1 for e in envios if e["status"] == STATUS_ERRO),
        "em_espera": sum(1 for e in envios if e["status"] == STATUS_EM_ESPERA_CLIENTE),  # espera o Retomar do cliente
        "agendamento_pendente": sum(1 for e in envios if e.get("agendamento_pendente") and e["status"] != STATUS_CANCELADO),
        "solicitacoes_pendentes": sum(len(e["solicitacoes_pendentes"]) for e in envios),
    }


def buscar_envio(conn: sqlite3.Connection, envio_id: int, cnpj_embarcador: str) -> dict | None:
    r = conn.execute("SELECT * FROM portal_envios WHERE id = ? AND cnpj_embarcador = ?",
                     (envio_id, _so_digitos(cnpj_embarcador))).fetchone()
    return dict(r) if r else None


def caminho_xml(envio: dict) -> Path:
    return _RAIZ / envio["xml_path"]


def ler_nfe_do_envio(envio: dict) -> dict:
    """ler_nfe do XML gravado, já com a transportadora que o embarcador
    escolheu na prévia (o arquivo guardado é o original da nota)."""
    nfe = ler_nfe(caminho_xml(envio).read_bytes())
    transp = transportadora_envio.da_linha(envio)
    return transportadora_envio.aplicar_no_nfe(nfe, transp) if transp else nfe


# ── Ações do cliente (item 12) ─────────────────────────────────────────────────

def _registrar_solicitacao(conn, envio: dict, tipo: str, detalhes: str, por: str, status: str = "PENDENTE") -> int:
    conn.execute("""
        INSERT INTO portal_solicitacoes (envio_id, cnpj_embarcador, tipo, detalhes, status, solicitado_por, criado_em, concluido_em)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (envio["id"], envio["cnpj_embarcador"], tipo, detalhes, status, por, _agora(), _agora() if status != "PENDENTE" else None))
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _remover_dedicado(conn: sqlite3.Connection, envio_id: int, por: str) -> None:
    """Envio cancelado não pode continuar como dedicado no financeiro (revisão
    23/09). Mesma conexão/transação; tabela pode não existir ainda."""
    try:
        if not conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'pedidos_dedicados'").fetchone():
            return
        conn.execute("UPDATE pedidos_dedicados SET removido_em = ?, removido_por = ? WHERE envio_id = ? AND removido_em IS NULL",
                     (_agora(), f"cancelamento:{por}", envio_id))
    except sqlite3.Error as e:
        logger.warning(f"nao removeu dedicado do envio {envio_id} ao cancelar: {e}")


def _validar_agendamento(envio: dict, dados: dict) -> tuple[date, str, str]:
    """Validacao de data e janela do cliente (reagendar e retomar com agendamento)."""
    try:
        nova = date.fromisoformat(str(dados.get("data") or ""))
    except ValueError:
        raise ErroEnvio("Informe a nova data de entrega.")
    if nova < date.today():
        raise ErroEnvio("A nova data precisa ser a partir de hoje.")
    if nova > date.today() + timedelta(days=DIAS_MAX_AGENDAMENTO):
        raise ErroEnvio(f"A data precisa ser em até {DIAS_MAX_AGENDAMENTO} dias.")
    ini = _hora_valida(dados.get("hora_inicio")) or envio.get("horario_inicio") or "08:00"
    fim = _hora_valida(dados.get("hora_fim")) or envio.get("horario_fim") or "18:00"
    if fim <= ini:
        raise ErroEnvio("O horário final precisa ser depois do inicial.")
    return nova, ini, fim


def aplicar_acao(conn: sqlite3.Connection, envio: dict, tipo: str, dados: dict, por: str) -> dict:
    """Devolve {aplicado: bool, mensagem, precisa_operacao: bool}.
    - cancelar/reenviar antes de ir pra Stokki: resolve aqui mesmo.
    - o resto (pedido já criado na Stokki) vira solicitação PENDENTE pra
      operação (e-mail é disparado por quem chama), e o acompanhamento
      mostra a pendência."""
    if tipo != "retomar" and tipo not in TIPOS_SOLICITACAO:
        raise ErroEnvio("Ação inválida.")
    st = envio["status"]
    agora = _agora()
    if tipo == "retomar":
        if st != STATUS_EM_ESPERA_CLIENTE:
            raise ErroEnvio("Só um pedido em espera a seu pedido pode ser retomado.")
        modo = dados.get("modo")
        if modo not in MODOS_RETOMAR:
            raise ErroEnvio("Escolha como retomar: próxima rota ou agendamento.")
        data = ini = fim = None
        if modo == "agendamento":
            nova, ini, fim = _validar_agendamento(envio, dados)
            data = nova.isoformat()
        _garantir_colunas(conn, "portal_envios", COLUNAS_RETOMAR)
        # WHERE status: o envio passado pode estar velho (cancelamento ou segundo clique no meio)
        cur = conn.execute("UPDATE portal_envios SET status = ?, retomar_modo = ?, retomar_data = ?, retomar_hora_inicio = ?, "
                           "retomar_hora_fim = ?, atualizado_em = ? WHERE id = ? AND status = ?",
                           (STATUS_RETOMANDO, modo, data, ini, fim, agora, envio["id"], STATUS_EM_ESPERA_CLIENTE))
        conn.commit()
        if cur.rowcount == 0:
            raise ErroEnvio("Esse pedido não está mais em espera -- atualize a página.")
        return {"aplicado": False, "precisa_operacao": False, "em_andamento": True,
                "mensagem": "Retomando… você verá aqui em instantes."}
    if tipo == "cancelar":
        if st == STATUS_ENVIANDO:
            raise ErroEnvio("Esse pedido está sendo enviado à Stokki agora -- tente de novo em alguns instantes.")
        if st == STATUS_CANCELADO:
            raise ErroEnvio("Esse pedido já está cancelado.")
        if st == STATUS_CANCELANDO:
            raise ErroEnvio("O cancelamento desse pedido já está em andamento.")
        if st == STATUS_RETOMANDO:
            raise ErroEnvio("Esse pedido está sendo retomado agora -- tente de novo em alguns instantes.")
        if st in (STATUS_NA_FILA, STATUS_ERRO, STATUS_AGUARDANDO_LIBERACAO):
            conn.execute("UPDATE portal_envios SET status = ?, atualizado_em = ? WHERE id = ?", (STATUS_CANCELADO, agora, envio["id"]))
            _registrar_solicitacao(conn, envio, tipo, dados.get("motivo", ""), por, status="CONCLUIDA")
            _remover_dedicado(conn, envio["id"], por)
            conn.commit()
            return {"aplicado": True, "precisa_operacao": False, "mensagem": "Pedido cancelado -- não será enviado à Stokki."}
        # Já criado na Stokki (CRIADO/DUPLICADO): o worker portal-cliente-envios
        # cancela na Vuupt e na Stokki no próximo ciclo (06/10, spec do
        # cancelamento). Se o motorista já saiu, ele devolve pra operação.
        conn.execute("UPDATE portal_envios SET status = ?, atualizado_em = ? WHERE id = ?", (STATUS_CANCELANDO, agora, envio["id"]))
        _registrar_solicitacao(conn, envio, tipo, dados.get("motivo", ""), por)
        conn.commit()
        return {"aplicado": False, "precisa_operacao": False, "em_andamento": True,
                "mensagem": "Cancelamento em andamento -- você verá aqui em instantes."}

    if tipo == "reenviar":
        if st not in (STATUS_ERRO, STATUS_CANCELADO):
            raise ErroEnvio("Só pedidos com erro ou cancelados podem ser reenviados.")
        # Pedido que foi bloqueado por área (Hugo, 23/09): Cancelar + Reenviar
        # não fura o bloqueio -- volta pra "aguardando liberação" e a equipe
        # decide de novo (se já tinha sido liberado, libera outra vez).
        if envio.get("bloqueio_motivo"):
            conn.execute("UPDATE portal_envios SET status = ?, erro = NULL, atualizado_em = ? WHERE id = ?",
                         (STATUS_AGUARDANDO_LIBERACAO, agora, envio["id"]))
            _registrar_solicitacao(conn, envio, tipo, "", por, status="CONCLUIDA")
            conn.commit()
            return {"aplicado": True, "precisa_operacao": False,
                    "mensagem": "Pedido de volta pra fila de liberação -- a região não é atendida, a Fresh Log precisa liberar de novo."}
        conn.execute("UPDATE portal_envios SET status = ?, erro = NULL, atualizado_em = ? WHERE id = ?",
                     (STATUS_NA_FILA, agora, envio["id"]))
        _registrar_solicitacao(conn, envio, tipo, "", por, status="CONCLUIDA")
        conn.commit()
        return {"aplicado": True, "precisa_operacao": False, "mensagem": "Pedido de volta à fila -- será enviado à Stokki em instantes."}

    if tipo == "em_espera":
        if st not in (STATUS_CRIADO, STATUS_DUPLICADO):
            raise ErroEnvio("Só um pedido já criado na Stokki pode ser tirado da rota.")
        _registrar_solicitacao(conn, envio, tipo, dados.get("motivo", ""), por)
        conn.commit()
        return {"aplicado": False, "precisa_operacao": True,
                "mensagem": "Pedido de retirada da rota registrado. A Fresh Log vai colocar o pedido em espera e avisar aqui."}

    # reagendar: o servidor aplica a mesma regra que a tela (nao basta esconder o botao)
    cancelando = st == STATUS_CANCELANDO or conn.execute(
        "SELECT 1 FROM portal_solicitacoes WHERE envio_id = ? AND tipo = 'cancelar' AND status = 'PENDENTE'",
        (envio["id"],)).fetchone() is not None
    if not _servidor_aceita_reagendar(st, cancelando):
        raise ErroEnvio("Esse pedido não pode ser reagendado agora.")
    nova, ini, fim = _validar_agendamento(envio, dados)
    conn.execute("""
        UPDATE portal_envios SET agendamento_data = ?, agendamento_hora_inicio = ?, agendamento_hora_fim = ?,
            agendamento_pendente = 0, requer_agendamento = 1, agendamento_aplicado_em = NULL, atualizado_em = ? WHERE id = ?
    """, (nova.isoformat(), ini, fim, agora, envio["id"]))
    detalhe = f"{nova.strftime('%d/%m/%Y')} {ini}-{fim}"
    if st in (STATUS_NA_FILA, STATUS_ERRO):
        _registrar_solicitacao(conn, envio, tipo, detalhe, por, status="CONCLUIDA")
        conn.commit()
        return {"aplicado": True, "precisa_operacao": False, "mensagem": f"Agendamento definido pra {detalhe}."}
    if envio.get("codigo_pedido"):
        # já sabemos o PS-xxxxx: entra no fluxo normal de agendamento da
        # roteirização (atualizar_agendamentos_confirmados aplica no VUUPT)
        registrar_agendamento_pedido(conn, {**envio, "agendamento_data": nova.isoformat(),
                                            "agendamento_hora_inicio": ini, "agendamento_hora_fim": fim}, por)
        _registrar_solicitacao(conn, envio, tipo, detalhe, por, status="CONCLUIDA")
        conn.commit()
        return {"aplicado": True, "precisa_operacao": False,
                "mensagem": f"Reagendado pra {detalhe}. A nova data entra na roteirização automaticamente."}
    _registrar_solicitacao(conn, envio, tipo, detalhe, por)
    conn.commit()
    return {"aplicado": False, "precisa_operacao": True,
            "mensagem": f"Reagendamento pra {detalhe} registrado -- a Fresh Log aplica assim que o pedido estiver identificado."}


def _pode_alterar_endereco(d: dict) -> bool:
    """Botao 'Alterar endereco de entrega' do pedido barrado pela area (Hugo,
    13/11). So XML (planilha nao leva <entrega>) e so nota sem <entrega> proprio."""
    return (d["status"] == STATUS_AGUARDANDO_LIBERACAO and (d.get("origem") or ORIGEM_XML) == ORIGEM_XML
            and (d.get("endereco_entrega_origem") in ("cliente", "ultima_entrega") or not d.get("endereco_fiscal")))


class ForaDiaFixo(ErroEnvio):
    """Data de agendamento fora do dia de visita da regiao do endereco novo;
    .aviso leva regiao, dias e a proxima data de visita pra tela perguntar."""
    def __init__(self, aviso: dict):
        super().__init__(f"A data {aviso['data_br']} cai fora do dia de visita de {aviso['regiao']} ({aviso['dias']}).")
        self.aviso = aviso


def _agendamento_no_endereco_novo(envio: dict, novo: dict, dados: dict) -> str | None:
    """Data de agendamento que fica no pedido depois da troca de endereco
    (Hugo, 16/11: a regiao nova pode ter outro dia de visita). Mesma regra da
    previa do envio (avisos_fora_dia_fixo): data fora do dia de visita levanta
    ForaDiaFixo, e o cliente manda outra data (dados.agendamento_data) ou
    confirma assim mesmo (dados.aceita_fora_dia_fixo -> envio dedicado). Sem
    data, pendente ou data passada: nada a conferir."""
    atual = envio.get("agendamento_data")
    if envio.get("agendamento_pendente") or not atual:
        return atual
    if dados.get("agendamento_data"):
        data = _validar_agendamento({}, {"data": dados["agendamento_data"], "hora_inicio": "08:00", "hora_fim": "18:00"})[0]
    else:
        try:
            data = date.fromisoformat(str(atual))
        except ValueError:
            return atual
        if data < date.today():
            return atual
    if not dados.get("aceita_fora_dia_fixo"):
        rdf = _regioes_dia_fixo()
        regra = rdf.regra_dia_fixo_do_servico({"address": _endereco_sintetico(novo)})
        if regra and not rdf.data_valida_na_regiao(regra, data):
            try:
                sugestao = rdf.proxima_data_valida(regra, date.today()).isoformat()
            except ValueError:
                sugestao = ""
            raise ForaDiaFixo({"data_br": data.strftime("%d/%m/%Y"), "regiao": regra.get("regiao") or regra["nome"],
                               "dias": rdf.descricao_dias(regra), "sugestao": sugestao})
    return data.isoformat()


def alterar_endereco_bloqueado(conn: sqlite3.Connection, envio: dict, campos: dict, config: dict | None, por: str,
                               dados: dict | None = None) -> dict:
    """Cliente troca o endereco de entrega de um pedido AGUARDANDO_LIBERACAO
    (Hugo, 13/11). Parte sempre do XML original, valida pelo CEP e reavalia a
    area com o endereco novo: atendida -> NA_FILA; senao continua aguardando,
    ja com o endereco novo pra equipe decidir. dados: agendamento_data e
    aceita_fora_dia_fixo (ver _agendamento_no_endereco_novo)."""
    if not _pode_alterar_endereco(envio):
        raise ErroEnvio("Só um pedido aguardando liberação por região não atendida aceita troca de endereço por aqui.")
    if not endereco_entrega.entrega_ativa(config):
        raise ErroEnvio("A troca de endereço de entrega não está disponível. Fale com a equipe Fresh Log.")
    try:
        nfe = ler_nfe_do_envio(envio)
    except OSError:
        raise ErroEnvio("Não foi possível ler o XML deste pedido. Fale com a equipe Fresh Log.")
    if nfe.get("endereco_fiscal"):
        raise ErroEnvio("A nota já traz o local de entrega: este pedido não aceita troca de endereço.")
    try:
        end = endereco_entrega.montar_endereco(campos)
    except endereco_entrega.ErroEndereco as e:
        raise ErroEnvio(str(e))
    novo = endereco_entrega.aplicar_entrega(nfe, end)
    ag_data = _agendamento_no_endereco_novo(envio, novo, dados or {})
    # antes de escrever: a geocodificacao grava cache por outra conexao (ver confirmar_envios)
    motivo = classificar_area_envio(novo, config)
    gravado = {**end, "documento": nfe["destinatario_doc"], "nome": nfe["destinatario_nome"]}
    texto = endereco_entrega.linha_fiscal(novo)
    if ag_data != envio.get("agendamento_data"):
        texto += f" · entrega reagendada para {'/'.join(reversed(ag_data.split('-')))}"
    elif ag_data and (dados or {}).get("aceita_fora_dia_fixo"):
        texto += " · data mantida fora do dia de visita da região (envio dedicado)"
    # WHERE status: a equipe pode ter liberado (ou o cliente cancelado) com o modal aberto
    cur = conn.execute("""
        UPDATE portal_envios SET destinatario_endereco = ?, destinatario_bairro = ?, destinatario_municipio = ?,
            destinatario_uf = ?, destinatario_cep = ?, endereco_fiscal = ?, endereco_entrega_origem = 'cliente',
            endereco_entrega_json = ?, agendamento_data = ?, bloqueio_motivo = ?, status = ?, atualizado_em = ?
         WHERE id = ? AND status = ?
    """, (novo["destinatario_endereco"], novo["destinatario_bairro"], novo["destinatario_municipio"], novo["destinatario_uf"],
          novo["destinatario_cep"], novo["endereco_fiscal"], json.dumps(gravado, ensure_ascii=False), ag_data, motivo,
          STATUS_AGUARDANDO_LIBERACAO if motivo else STATUS_NA_FILA, _agora(), envio["id"], STATUS_AGUARDANDO_LIBERACAO))
    if cur.rowcount == 0:
        conn.rollback()
        raise ErroEnvio("Esse pedido não está mais aguardando liberação -- atualize a página.")
    _registrar_solicitacao(conn, envio, "alterar_endereco", texto, por, status="CONCLUIDA")
    conn.commit()
    if motivo:
        return {"aplicado": False, "precisa_operacao": False, "liberado": False, "endereco": texto,
                "mensagem": f"Endereço alterado, mas {end['municipio']}/{end['uf']} também não é região atendida -- "
                            f"o pedido continua aguardando liberação da Fresh Log."}
    return {"aplicado": True, "precisa_operacao": False, "liberado": True, "endereco": texto,
            "mensagem": "Endereço de entrega alterado -- a região é atendida e o pedido será enviado à Stokki em instantes."}


def reenviar_erros(conn: sqlite3.Connection, cnpj_embarcador: str, por: str) -> dict:
    """Reenvia de uma vez todos os envios com ERRO da empresa (Hugo, 02/10).
    Passa pelo mesmo aplicar_acao do reenvio unitário: quem tinha bloqueio de
    área volta pra liberação, o resto vai pra fila. Cancelados ficam de fora."""
    rows = conn.execute("SELECT * FROM portal_envios WHERE cnpj_embarcador = ? AND status = ?",
                        (_so_digitos(cnpj_embarcador), STATUS_ERRO)).fetchall()
    contagem = {"na_fila": 0, "liberacao": 0}
    for r in rows:
        envio = dict(r)
        aplicar_acao(conn, envio, "reenviar", {}, por)
        contagem["liberacao" if envio.get("bloqueio_motivo") else "na_fila"] += 1
    return contagem


def registrar_agendamento_pedido(conn: sqlite3.Connection, envio: dict, por: str = "portal") -> bool:
    """Grava em agendamentos_pedido (status RESPONDIDO) pra
    atualizar_agendamentos_confirmados.py aplicar a data no VUUPT --
    precisa do código PS-xxxxx e da data. Formato de data lá é DD/MM/YYYY."""
    if not envio.get("codigo_pedido") or not envio.get("agendamento_data"):
        return False
    data_br = "/".join(reversed(envio["agendamento_data"].split("-")))
    try:
        conn.execute("""
            INSERT INTO agendamentos_pedido (pedido, cnpj_destinatario, nome_destinatario, cnpj_embarcador, numero_nf,
                email_embarcador, status, data_agendada, horario_inicio_agendado, horario_fim_agendado, resposta_texto,
                solicitado_em, respondido_em)
            VALUES (?, ?, ?, ?, ?, NULL, 'RESPONDIDO', ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))
            ON CONFLICT(pedido) DO UPDATE SET status = 'RESPONDIDO', data_agendada = excluded.data_agendada,
                horario_inicio_agendado = excluded.horario_inicio_agendado, horario_fim_agendado = excluded.horario_fim_agendado,
                resposta_texto = excluded.resposta_texto, respondido_em = excluded.respondido_em, aplicado_vuupt_em = NULL
        """, (envio["codigo_pedido"], envio.get("destinatario_doc") or "", envio.get("destinatario_nome"), envio["cnpj_embarcador"],
              envio.get("numero_nf"), data_br, envio.get("agendamento_hora_inicio"), envio.get("agendamento_hora_fim"),
              f"Definido pelo portal do cliente ({por})"))
        # Pedido criado direto na Stokki (alteração de entrega pelo portal) não tem linha em portal_envios.
        if envio.get("id"):
            conn.execute("UPDATE portal_envios SET agendamento_aplicado_em = ?, atualizado_em = ? WHERE id = ?",
                         (_agora(), _agora(), envio["id"]))
        conn.commit()
        return True
    except sqlite3.OperationalError as e:
        logger.warning(f"[envios] agendamentos_pedido indisponível ({e}) -- agendamento do envio {envio.get('id')} fica só no portal.")
        return False


def listar_solicitacoes_pendentes(conn: sqlite3.Connection, cnpj_embarcador: str | None = None) -> list[dict]:
    sql = ("SELECT s.*, e.numero_nf, e.referencia, e.origem, e.destinatario_nome, e.codigo_pedido, e.status AS status_envio "
           "FROM portal_solicitacoes s JOIN portal_envios e ON e.id = s.envio_id WHERE s.status = 'PENDENTE'")
    args: tuple = ()
    if cnpj_embarcador:
        sql += " AND s.cnpj_embarcador = ?"
        args = (_so_digitos(cnpj_embarcador),)
    return [dict(r) for r in conn.execute(sql + " ORDER BY s.criado_em", args)]


def buscar_solicitacao_cancelamento(conn: sqlite3.Connection, envio_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM portal_solicitacoes WHERE envio_id = ? AND tipo = 'cancelar' AND status = 'PENDENTE' "
                     "ORDER BY id DESC LIMIT 1", (envio_id,)).fetchone()
    return dict(r) if r else None


def concluir_solicitacao(conn: sqlite3.Connection, solicitacao_id: int, resposta: str, recusada: bool = False) -> None:
    """Fecha a solicitação. Cancelamento concluído (não recusado) também
    marca o envio como CANCELADO -- é a CLI da operação fechando o que o
    worker devolveu pra ela (06/10)."""
    s = conn.execute("SELECT envio_id, tipo FROM portal_solicitacoes WHERE id = ?", (solicitacao_id,)).fetchone()
    conn.execute("UPDATE portal_solicitacoes SET status = ?, resposta = ?, concluido_em = ? WHERE id = ?",
                 ("RECUSADA" if recusada else "CONCLUIDA", resposta, _agora(), solicitacao_id))
    if s and s["tipo"] == "cancelar" and not recusada:
        conn.execute("UPDATE portal_envios SET status = ?, atualizado_em = ? WHERE id = ?",
                     (STATUS_CANCELADO, _agora(), s["envio_id"]))
        _remover_dedicado(conn, s["envio_id"], "conclusao")
        try:
            import pedidos_pausados_cliente as ppc
            ppc.fechar_por_envio(conn, s["envio_id"], "cancelado", _agora())
        except Exception as e:  # noqa: BLE001 -- a pausa nao pode travar o fechamento da solicitacao
            logger.warning(f"nao fechou a pausa do envio {s['envio_id']} ao concluir cancelamento: {e}")
    conn.commit()

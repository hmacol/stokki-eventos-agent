# -*- coding: utf-8 -*-
"""
email_documentos.py

Busca e-mails com anexos PDF (nota fiscal, boleto, carta de correção,
agendamento, etc) via IMAP -- pedido do Hugo, 05/08. Mesmo servidor/
credenciais já usados em ler_respostas_agendamento.py e
ler_respostas_insucesso.py (config.yaml -> email.remetente/.senha_app).

Diferente dos outros leitores de e-mail deste projeto (que procuram
RESPOSTAS a um e-mail específico que o agente mandou), esse procura
e-mails RECEBIDOS de terceiros com PDF anexado -- não precisa de
marcador oculto nem de casar com um e-mail enviado antes.

COMO A BUSCA FICA RÁPIDA (reestruturação de 12/08 -- antes cada
execução re-baixava o RFC822 INTEIRO, com anexos, de todo e-mail dos
últimos 7 dias só pra então checar o Message-ID no banco; ~60s por
execução com 0 e-mail novo):

  1. Cursor incremental por caixa (tabela documentos_emails_cursor):
     guarda o último UID coberto + UIDVALIDITY. A busca vira
     "UID último+1:*" -- só o que chegou desde a execução anterior.
     Sem cursor (primeira execução) ou com UIDVALIDITY trocado pelo
     servidor, cai pro comportamento antigo (SINCE N dias) uma vez,
     pra semear.
  2. Checagem de Message-ID ANTES do download pesado: um FETCH em
     lote só de headers (BODY.PEEK, não marca como lido) resolve o
     Message-ID de todos os candidatos numa chamada; cruza com o
     banco carregado em memória; só os realmente novos ganham o
     fetch completo do RFC822.

O cursor só é salvo DEPOIS que a caixa foi processada sem exceção --
se a execução morrer no meio, a próxima re-varre o mesmo intervalo e
a checagem de Message-ID pula o que já tinha sido salvo.
"""
import email
import imaplib
import io
import logging
import re
import sqlite3
import zipfile
from datetime import datetime, timedelta
from email.header import decode_header
from pathlib import Path

logger = logging.getLogger(__name__)

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993

_RAIZ = Path(__file__).parent.parent
DB_PATH = _RAIZ / "dados" / "dados.db"
PASTA_TEMP_ANEXOS = Path(__file__).parent / "dados" / "anexos_temp"

# UIDs por comando FETCH de headers -- limita o tamanho da linha de
# comando IMAP quando a primeira execução pega a janela de 7 dias inteira.
_LOTE_FETCH_HEADERS = 500

# Última falha de IMAP de cada busca (None = rodou sem erro). Até 05/10
# a falha virava lista vazia e a etapa saía "ok, 0 encontrado(s)" na
# notificação; processar_documentos.py lê isto pra marcar como erro.
ULTIMO_ERRO_IMAP: dict[str, str | None] = {"inbox": None, "embarcadores": None}


def _conectar_controle():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS documentos_emails_processados (
            message_id     TEXT PRIMARY KEY,
            processado_em  TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS documentos_emails_cursor (
            mailbox        TEXT PRIMARY KEY,
            uidvalidity    INTEGER NOT NULL,
            ultimo_uid     INTEGER NOT NULL,
            atualizado_em  TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn


def _ids_ja_processados() -> set[str]:
    """Todos os Message-IDs já processados, numa query só -- substitui
    o SELECT por mensagem (que abria uma conexão sqlite cada vez)."""
    conn = _conectar_controle()
    rows = conn.execute("SELECT message_id FROM documentos_emails_processados").fetchall()
    conn.close()
    return {r[0] for r in rows}


def _marcar_processado(message_id: str):
    if not message_id:
        return
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = _conectar_controle()
    conn.execute(
        "INSERT OR IGNORE INTO documentos_emails_processados (message_id, processado_em) VALUES (?, ?)",
        (message_id, agora),
    )
    conn.commit()
    conn.close()


def _ler_cursor(mailbox: str):
    conn = _conectar_controle()
    row = conn.execute(
        "SELECT uidvalidity, ultimo_uid FROM documentos_emails_cursor WHERE mailbox = ?",
        (mailbox,),
    ).fetchone()
    conn.close()
    return row  # (uidvalidity, ultimo_uid) ou None


def _salvar_cursor(mailbox: str, uidvalidity: int, ultimo_uid: int):
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = _conectar_controle()
    conn.execute(
        "INSERT OR REPLACE INTO documentos_emails_cursor "
        "(mailbox, uidvalidity, ultimo_uid, atualizado_em) VALUES (?, ?, ?, ?)",
        (mailbox, uidvalidity, ultimo_uid, agora),
    )
    conn.commit()
    conn.close()


def _decodificar_header(valor) -> str:
    if not valor:
        return ""
    partes = decode_header(valor)
    resultado = ""
    for texto, encoding in partes:
        if isinstance(texto, bytes):
            try:
                resultado += texto.decode(encoding or "utf-8", errors="ignore")
            except (LookupError, UnicodeDecodeError):
                resultado += texto.decode("latin-1", errors="ignore")
        else:
            resultado += texto
    return resultado


# ── Mecânica da busca incremental ───────────────────────────────────────────

def _status_mailbox(mail, mailbox: str) -> tuple[int, int]:
    status, dados = mail.status(mailbox, "(UIDVALIDITY UIDNEXT)")
    if status != "OK" or not dados or not dados[0]:
        raise RuntimeError(f"STATUS falhou pra {mailbox}: {status}")
    texto = dados[0].decode(errors="ignore")
    m_val = re.search(r"UIDVALIDITY (\d+)", texto)
    m_next = re.search(r"UIDNEXT (\d+)", texto)
    if not m_val or not m_next:
        raise RuntimeError(f"STATUS sem UIDVALIDITY/UIDNEXT pra {mailbox}: {texto!r}")
    return int(m_val.group(1)), int(m_next.group(1))


def _abrir_janela_busca(mail, mailbox: str, dias_retroativos: int) -> dict:
    """
    Decide o critério de busca da caixa (cursor UID incremental, ou
    fallback SINCE na primeira execução / UIDVALIDITY trocado) e
    captura o UIDNEXT atual. O UIDNEXT é capturado ANTES das buscas de
    propósito: e-mail que chegar durante a execução tem UID >= ele,
    então continua coberto pela próxima janela mesmo que a busca de
    agora não o veja.
    """
    uidvalidity, uidnext = _status_mailbox(mail, mailbox)
    cursor = _ler_cursor(mailbox)

    ultimo_uid = 0
    if cursor and cursor[0] == uidvalidity:
        ultimo_uid = cursor[1]
        criterio = f"UID {ultimo_uid + 1}:*"
    else:
        if cursor:
            logger.info(f"UIDVALIDITY de {mailbox} mudou ({cursor[0]} -> {uidvalidity}) "
                       f"-- cursor descartado, re-semeando pela janela de {dias_retroativos} dia(s).")
        data_limite = (datetime.now() - timedelta(days=dias_retroativos)).strftime("%d-%b-%Y")
        criterio = f"SINCE {data_limite}"

    return {"mailbox": mailbox, "uidvalidity": uidvalidity, "uidnext": uidnext,
            "ultimo_uid": ultimo_uid, "criterio": criterio}


def _buscar_uids(mail, janela: dict, criterio_extra: str = "") -> list[int]:
    criterio = (f"({criterio_extra} {janela['criterio']})" if criterio_extra
                else f"({janela['criterio']})")
    status, dados = mail.uid("search", None, criterio)
    if status != "OK":
        raise RuntimeError(f"SEARCH falhou em {janela['mailbox']}: {criterio}")
    # "UID n:*" devolve sempre a última mensagem da caixa mesmo quando o
    # UID dela é menor que n (o "*" resolve pro maior UID existente e o
    # servidor trata o intervalo como min:max) -- filtra de verdade aqui.
    uids = [int(u) for u in dados[0].split()]
    return [u for u in uids if u > janela["ultimo_uid"]]


def _fechar_janela_busca(janela: dict):
    """Salva o cursor -- chamar só depois de processar a caixa inteira
    sem exceção (ver docstring do módulo)."""
    _salvar_cursor(janela["mailbox"], janela["uidvalidity"], janela["uidnext"] - 1)


def _message_ids_dos_uids(mail, uids: list[int]) -> dict[int, str]:
    """Message-ID de cada UID via FETCH em lote só de headers
    (BODY.PEEK -- não baixa anexo nem marca como lido). É o que
    permite pular e-mail já processado ANTES do download pesado."""
    resultado: dict[int, str] = {}
    for i in range(0, len(uids), _LOTE_FETCH_HEADERS):
        lote = uids[i:i + _LOTE_FETCH_HEADERS]
        conjunto = ",".join(str(u) for u in lote)
        status, dados = mail.uid("fetch", conjunto, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        if status != "OK":
            continue
        for parte in dados:
            if not isinstance(parte, tuple) or len(parte) < 2:
                continue
            m = re.search(rb"UID (\d+)", parte[0])
            if not m:
                continue
            headers = email.message_from_bytes(parte[1])
            resultado[int(m.group(1))] = headers.get("Message-ID", "") or ""
    return resultado


def _baixar_mensagem(mail, uid: int):
    status, dados = mail.uid("fetch", str(uid), "(RFC822)")
    if status != "OK" or not dados or not dados[0] or not isinstance(dados[0], tuple):
        return None
    try:
        return email.message_from_bytes(dados[0][1])
    except Exception:
        return None


def _sanitizar_nome_anexo(nome: str) -> str:
    """Nome-base seguro pra salvar em disco. Usa só o nome-base (sem
    diretórios) -- o nome vem do header Content-Disposition do e-mail
    (ou do nome interno de um membro do ZIP), que é controlado pelo
    remetente e pode conter "../" pra tentar escrever fora de
    PASTA_TEMP_ANEXOS. Header dobrado (RFC 2822) deixa "\\r\\n " no meio
    do nome (visto em e-mail real da INBOX, 12/08) e o Windows não
    aceita quebra de linha nem <>:"|?* em nome de arquivo."""
    nome = Path(nome).name
    nome = re.sub(r"\s+", " ", nome)
    return re.sub(r'[<>:"|?*]', "_", nome).strip()


def _extrair_pdfs_de_zip(conteudo_zip: bytes, nome_zip: str) -> list[tuple[str, bytes]]:
    """[(nome_pdf, conteudo)] de cada PDF dentro do ZIP -- a Dourado e a
    Muai mandam a DANFE/NF real (e a Muai também o boleto) sempre
    dentro de um ZIP ("PDF.zip", "danfe freshlog DD-MM.zip"), nunca
    solta no e-mail (pedido do Hugo, 17/08: confirmado direto na caixa
    real, nenhum PDF de NF solto nos e-mails recentes). ZIP corrompido
    ou sem PDF dentro -- lista vazia, não é erro (mesmo tratamento de
    documento ausente usado no resto do módulo)."""
    resultado = []
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo_zip)) as zf:
            for nome_no_zip in zf.namelist():
                if not nome_no_zip.lower().endswith(".pdf"):
                    continue
                nome_pdf = _sanitizar_nome_anexo(nome_no_zip)
                if not nome_pdf:
                    continue
                try:
                    resultado.append((nome_pdf, zf.read(nome_no_zip)))
                except Exception as e:
                    logger.warning(f"  {nome_zip}: falha ao ler {nome_no_zip!r} dentro do ZIP: {e}")
    except zipfile.BadZipFile:
        logger.warning(f"  {nome_zip}: ZIP corrompido/inválido, pulando.")
    return resultado


def _extrair_pdfs_anexados(msg, uid: int, message_id: str) -> list[dict]:
    """Salva os PDFs anexados de uma mensagem em PASTA_TEMP_ANEXOS e
    devolve 1 item por PDF, no formato que o pipeline consome. PDF
    solto é salvo direto; ZIP tem cada PDF de dentro extraído (ver
    _extrair_pdfs_de_zip)."""
    itens = []
    if not msg.is_multipart():
        return itens
    assunto = _decodificar_header(msg.get("Subject", ""))
    remetente = _decodificar_header(msg.get("From", ""))

    def _salvar(nome_arquivo: str, conteudo: bytes):
        caminho_local = PASTA_TEMP_ANEXOS / f"{uid}_{nome_arquivo}"
        with open(caminho_local, "wb") as f:
            f.write(conteudo)
        itens.append({
            # Nome COM o prefixo do UID, igual ao arquivo em disco (05/10):
            # sem ele o romaneio e a retentativa não achavam o arquivo.
            "caminho_local": caminho_local, "nome_arquivo": caminho_local.name,
            "assunto_email": assunto, "remetente_email": remetente,
            "message_id": message_id,
        })

    for parte in msg.walk():
        nome_bruto = parte.get_filename()
        if not nome_bruto:
            continue
        nome_anexo = _sanitizar_nome_anexo(_decodificar_header(nome_bruto))
        if not nome_anexo:
            continue
        extensao = nome_anexo.lower()
        if not extensao.endswith(".pdf") and not extensao.endswith(".zip"):
            continue
        conteudo = parte.get_payload(decode=True)
        if not conteudo:
            continue
        if extensao.endswith(".pdf"):
            _salvar(nome_anexo, conteudo)
        else:
            for nome_pdf, conteudo_pdf in _extrair_pdfs_de_zip(conteudo, nome_anexo):
                _salvar(f"{Path(nome_anexo).stem}__{nome_pdf}", conteudo_pdf)
    return itens


def _processar_uids(mail, uids: list[int], ja_vistos: set[str],
                    marcar: bool = True) -> list[dict]:
    """Pra cada UID: pula se o Message-ID já foi processado (checado
    via headers em lote), senão baixa a mensagem completa e extrai os
    PDFs. Marca o Message-ID quando algum PDF foi salvo (mesma regra
    de antes: e-mail sem PDF não é marcado). marcar=False (modo teste)
    não grava nada no banco."""
    itens_total = []
    if not uids:
        return itens_total
    message_ids = _message_ids_dos_uids(mail, uids)
    for uid in uids:
        message_id = message_ids.get(uid, "")
        if message_id and message_id in ja_vistos:
            continue
        msg = _baixar_mensagem(mail, uid)
        if msg is None:
            continue
        itens = _extrair_pdfs_anexados(msg, uid, message_id)
        if itens:
            itens_total.extend(itens)
            if marcar:
                _marcar_processado(message_id)
            if message_id:
                ja_vistos.add(message_id)
    return itens_total


# ── Busca ampla: INBOX inteira ──────────────────────────────────────────────

def buscar_pdfs_por_email(config: dict, dias_retroativos: int = 7,
                          modo_teste: bool = False) -> list[dict]:
    """
    Conecta no IMAP, procura e-mails novos (desde o cursor da execução
    anterior; janela de dias_retroativos só na primeira execução) com
    anexo PDF ainda não processado, baixa os anexos pra uma pasta
    temporária.

    modo_teste=True baixa os PDFs normalmente mas NÃO grava nada
    (nem Message-ID nem cursor) -- um teste não pode "consumir"
    e-mails que a execução real depois pularia.

    Retorna lista de {"caminho_local", "nome_arquivo", "assunto_email",
    "remetente_email", "message_id"} -- 1 item por PDF anexado (um
    e-mail pode ter vários).
    """
    cfg_email = config.get("email", {})
    usuario = cfg_email.get("remetente", "")
    senha_app = cfg_email.get("senha_app", "")

    if not usuario or not senha_app:
        logger.warning("IMAP desativado — remetente/senha_app não configurados em config.yaml.")
        return []

    PASTA_TEMP_ANEXOS.mkdir(parents=True, exist_ok=True)
    resultado = []
    ULTIMO_ERRO_IMAP["inbox"] = None

    try:
        mail = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=30)
        mail.login(usuario, senha_app)
        mail.select("INBOX")

        janela = _abrir_janela_busca(mail, "INBOX", dias_retroativos)
        uids = _buscar_uids(mail, janela)
        logger.info(f"INBOX: {len(uids)} e-mail(s) na janela de busca "
                   f"({'incremental' if janela['ultimo_uid'] else f'{dias_retroativos} dia(s), primeira execução'}).")

        ja_vistos = _ids_ja_processados()
        resultado = _processar_uids(mail, uids, ja_vistos, marcar=not modo_teste)

        if not modo_teste:
            _fechar_janela_busca(janela)
        mail.logout()

    except Exception as e:
        logger.exception(f"Erro ao buscar PDFs por e-mail: {e}")
        ULTIMO_ERRO_IMAP["inbox"] = str(e)

    logger.info(f"{len(resultado)} PDF(s) novo(s) baixado(s) de e-mail.")
    return resultado


# ── Busca direcionada: remetentes de embarcadores conhecidos ────────────────
# Diferente de buscar_pdfs_por_email() (busca ampla, varre a INBOX inteira
# procurando qualquer PDF) -- essa busca é restrita a remetentes específicos
# de embarcadores que mandam documentos por e-mail, e olha a pasta "Todos os
# e-mails" (o Gmail organiza esse tipo de e-mail em pastas/labels por
# cliente -- confirmado com o Hugo, 10/08 -- não fica garantido estar na
# INBOX).
#
# A chave é o que vai no FROM da busca IMAP -- que casa por SUBSTRING, então
# um domínio inteiro ("@detommaso.com.br") pega qualquer remetente de lá
# (pedro@ é o mais usado, mas pode variar -- pedido do Hugo, 11/08). Mesmo
# padrão pra Vida Veg ("@vidaveg.com.br"): logistica@ é o mais usado, mas o
# time deles manda de vários endereços (adm@, logistica1@..4@, artur.neto@)
# -- confirmado nos e-mails reais, 11/08.
# "tipos" é o conjunto de tipos de documento que aquele embarcador manda e
# que o pipeline deve aproveitar (o resto vira FORA_DE_ESCOPO): a partir de
# 17/08 a Dourado e a Muai mandam Boleto E Nota Fiscal por e-mail (a DANFE
# das duas não pode mais vir da Stokki -- pedido do Hugo, ver
# EMBARCADORES_DANFE_SOMENTE_EMAIL em selecionar_pedidos.py); NUU só manda
# Boleto; o De Tommaso manda as NFs do dia (PDF consolidado,
# ver documento_splitter.py) junto com os boletos, em arquivos separados. A
# Vida Veg manda um único PDF consolidado ("DANFEs_Boletos_DD-MM-AAAA.pdf")
# que MISTURA NF e boleto no mesmo arquivo -- documento_splitter.py separa
# os dois corretamente mesmo intercalados.
REMETENTES_EMBARCADORES: dict[str, dict] = {
    "escritorio@laticiniosdourado.ind.br": {"nome": "Laticínios Dourado",
                                            "tipos": {"Boleto", "Nota Fiscal"}},
    "joao.martins@muai.com.br": {"nome": "Muai",
                                 "tipos": {"Boleto", "Nota Fiscal"}},
    "faturamento@nuualimentos.com.br": {"nome": "Maria Dolores (NUU)",
                                        "tipos": {"Boleto"}},
    # "Pedido de Venda" liberado 20/08 (pedido do Hugo): quando a De
    # Tommaso não manda Nota Fiscal pra uma entrega, esse documento do
    # sistema interno dela conta como substituto -- ver
    # SENDERS_PEDIDO_VENDA_SUBSTITUI_NF em roteirizacao/gerar_pdf_romaneios.py.
    "@detommaso.com.br": {"nome": "De Tommaso",
                          "tipos": {"Boleto", "Nota Fiscal", "Pedido de Venda"}},
    "@vidaveg.com.br": {"nome": "Vida Veg",
                        "tipos": {"Boleto", "Nota Fiscal"}},
    # Fruta Fina: de 20/08 a 10/09 era o ÚNICO canal de NF dela, e nunca
    # chegou nada (0 e-mails em 45 dias, checado na caixa em 10/09). Desde
    # 10/09 a NF sai do XML real anexado na Stokki (stokki_documentos.py)
    # e o e-mail fica só como reforço. Substring "frutafina" cobre os 4
    # endereços do onboarding (21/05): frutafina.urubici@,
    # frutafinacomercial.urubici@, financeiro.frutafina@ e
    # fiscal.frutafina@ (todos @gmail.com).
    "frutafina": {"nome": "Fruta Fina",
                  "tipos": {"Boleto", "Nota Fiscal"}},
    # Pedido do Hugo, 20/08: boleto da Jersey Vale sempre por e-mail (a
    # NF continua vindo normalmente da Stokki, só o boleto não). Domínio
    # inteiro (não um endereço só) -- mesmo padrão da De Tommaso/Vida Veg,
    # já que há 2 endereços cadastrados (administrativo@, vendas@) e o
    # time pode mandar de qualquer um dos dois -- não confirmado contra
    # e-mail real ainda.
    "@jerseyvale.com.br": {"nome": "Jersey Vale",
                          "tipos": {"Boleto"}},
}
PASTA_TODOS_OS_EMAILS = '"[Gmail]/Todos os e-mails"'


def buscar_pdfs_por_email_embarcadores(config: dict, dias_retroativos: int = 7,
                                       modo_teste: bool = False) -> list[dict]:
    """
    Busca PDFs anexados (soltos ou dentro de ZIP -- ver
    _extrair_pdfs_de_zip, usado pela Dourado/Muai pra mandar a DANFE,
    17/08) em e-mails novos (desde o cursor; janela de
    dias_retroativos só na primeira execução) vindos dos
    REMETENTES_EMBARCADORES acima. Mesmo formato de retorno de
    buscar_pdfs_por_email(), com um campo extra "tipos_permitidos"
    (os tipos que o embarcador daquele remetente manda) -- alimenta o
    mesmo pipeline depois. modo_teste: ver buscar_pdfs_por_email().

    O cursor é da CAIXA ("Todos os e-mails"), compartilhado pelos
    remetentes: a mesma janela UID é buscada uma vez por remetente
    (com FROM diferente) e fechada uma vez só, no final.
    """
    cfg_email = config.get("email", {})
    usuario = cfg_email.get("remetente", "")
    senha_app = cfg_email.get("senha_app", "")
    if not usuario or not senha_app:
        logger.warning("IMAP desativado — remetente/senha_app não configurados em config.yaml.")
        return []

    PASTA_TEMP_ANEXOS.mkdir(parents=True, exist_ok=True)
    resultado = []
    ULTIMO_ERRO_IMAP["embarcadores"] = None

    try:
        mail = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=30)
        mail.login(usuario, senha_app)
        mail.select(PASTA_TODOS_OS_EMAILS)

        janela = _abrir_janela_busca(mail, PASTA_TODOS_OS_EMAILS, dias_retroativos)
        ja_vistos = _ids_ja_processados()

        for remetente, cfg_embarcador in REMETENTES_EMBARCADORES.items():
            nome_embarcador = cfg_embarcador["nome"]
            tipos_permitidos = cfg_embarcador["tipos"]
            try:
                uids = _buscar_uids(mail, janela, criterio_extra=f'FROM "{remetente}"')
            except RuntimeError as e:
                logger.warning(str(e))
                continue

            logger.info(f"  {nome_embarcador} ({remetente}): {len(uids)} e-mail(s) na janela de busca.")

            itens = _processar_uids(mail, uids, ja_vistos, marcar=not modo_teste)
            for item in itens:
                item["tipos_permitidos"] = tipos_permitidos
            resultado.extend(itens)

        if not modo_teste:
            _fechar_janela_busca(janela)
        mail.logout()

    except Exception as e:
        logger.exception(f"Erro ao buscar PDFs de embarcadores conhecidos: {e}")
        ULTIMO_ERRO_IMAP["embarcadores"] = str(e)

    logger.info(f"{len(resultado)} PDF(s) novo(s) baixado(s) de embarcadores conhecidos.")
    return resultado

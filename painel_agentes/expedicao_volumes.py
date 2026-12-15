# -*- coding: utf-8 -*-
"""
painel_agentes/expedicao_volumes.py

Etiqueta de volume pra TODO pedido finalizado na Stokki (28/11/2026), cross incluido.
O operador digita ou bipa o PS, informa quantas caixas tem e as etiquetas 10x15 saem
pela fila de impressao (wms_fila_impressao, tipo VOLUME). Cada caixa tem um id unico
no QR (`FV|PS|n|total|id`): e ele que a bipagem do carregamento vai conferir depois.

Modulo de dados puro (sem Flask). Nunca chama a Stokki nem a Vuupt: le so o nosso
banco, e tabela de outro modulo que nao existir conta como fonte vazia.
O piloto do galpao (wms_volumes, QR de 4 campos) continua em wms_separacao.py.

Spec: docs/superpowers/specs/2026-11-28-etiqueta-volume-pedidos-stokki-design.md
"""
import logging
import re
from datetime import datetime
import secrets
import sqlite3
import time
from pathlib import Path

import etiqueta_cliente_pdf
import wms
import wms_fila_impressao
import wms_separacao

MAX_CAIXAS = 300
CONFIRMAR_ACIMA_DE = 99
LOTE_IMPRESSAO = 50    # etiquetas por trabalho da fila: 300 artes num PDF so custavam ~700 MB no painel
logger = logging.getLogger(__name__)

_ALFABETO_ID = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"   # sem 0/O e 1/I: da pra ler e digitar
_TAMANHO_ID = 8

_DDL = (
    """
CREATE TABLE IF NOT EXISTS expedicao_volumes (
    id_caixa     TEXT PRIMARY KEY,          -- o <id> do QR
    codigo       TEXT NOT NULL,             -- PS-<n>, pedido base
    numero       INTEGER NOT NULL,
    total        INTEGER NOT NULL,
    impressao_id INTEGER,
    reimpressoes INTEGER NOT NULL DEFAULT 0,
    criado_em    TEXT NOT NULL,
    criado_por   TEXT NOT NULL DEFAULT '',
    anulado_em   TEXT,
    anulado_por  TEXT
)
""",
    """
CREATE INDEX IF NOT EXISTS idx_expedicao_volumes_codigo
    ON expedicao_volumes (codigo, anulado_em)
""",
    """
CREATE TABLE IF NOT EXISTS expedicao_volumes_ignorados (   -- "zerar" a lista de prontos sem etiqueta (02/12)
    codigo TEXT PRIMARY KEY,
    em     TEXT NOT NULL
)
""",
    """
CREATE TABLE IF NOT EXISTS expedicao_pedido_stokki (   -- destinatario/transportadora lidos na Stokki (04/12)
    codigo         TEXT PRIMARY KEY,
    destinatario   TEXT NOT NULL DEFAULT '',
    endereco       TEXT NOT NULL DEFAULT '',
    cidade         TEXT NOT NULL DEFAULT '',
    uf             TEXT NOT NULL DEFAULT '',
    transportadora TEXT NOT NULL DEFAULT '',
    lido_em        TEXT NOT NULL
)
""",
)

PASTA_ANEXOS_PORTAL = Path(__file__).resolve().parent.parent / "dados" / "portal_envios" / "_anexos"
TIPOS_ANEXO_FORA = ("Boleto", "Nota Fiscal", "XML da NF-e")   # mesmos que stokki/anexar_etiqueta_portal.py
NOMES_ETIQUETA_CLIENTE = ("FABENNE", "NONNA DISTRIBUICAO")   # pelo nome do embarcador, quando o pedido nao veio pelo portal
CNPJS_ETIQUETA_CLIENTE = ("49874051000131",)   # so a Fabenne (Hugo, 03/12): dos outros o "Outro" traz NOTA, CCE...

STATUS_PRONTO_STOKKI = "Waiting for Carrier"   # "aguardando transportador" no retrato do pipeline

_RE_CODIGO = re.compile(r"^#?\s*(?:PS-?)?(\d+)(?:-R\d+)?$")


def garantir_tabela(conn) -> None:
    """Cria a tabela se nao existir (idempotente)."""
    for stmt in _DDL:
        conn.execute(stmt)


def codigo_base(texto) -> str:
    """'#ps-45352' / '45352' / 'PS-45352-R1' / o QR de uma etiqueta -> 'PS-45352'.
    Reentrega (-R) e o mesmo pedido na Stokki: a caixa e a mesma."""
    bruto = str(texto if texto is not None else "").strip().upper()
    if bruto.startswith("FV|"):
        partes = bruto.split("|")
        bruto = partes[1].strip() if len(partes) > 1 else ""
    m = _RE_CODIGO.match(bruto)
    if not m:
        raise wms.ErroWMS(f"Numero de pedido invalido: {bruto or 'vazio'}. Use o numero da Stokki (ex.: PS-45352).")
    return f"PS-{int(m.group(1))}"


def _linhas(conn, sql: str, params: tuple = ()) -> list[dict]:
    """Linhas como dict (nao depende de row_factory). Tabela/coluna de outro modulo que nao existe = []."""
    try:
        cur = conn.execute(sql, params)
        colunas = [c[0] for c in cur.description]
        return [dict(zip(colunas, r)) for r in cur.fetchall()]
    except sqlite3.OperationalError as e:
        if "no such table" in str(e).lower() or "no such column" in str(e).lower():
            return []
        raise


def _ler(conn, sql: str, params: tuple):
    """Primeira linha como dict, ou None."""
    linhas = _linhas(conn, sql, params)
    return linhas[0] if linhas else None


def dados_do_pedido(conn, codigo: str) -> dict:
    """O que vai na etiqueta e na tela, pelo codigo base. Ordem das fontes: nucleo_pedidos,
    wms_pedidos, expedicao_pedido_stokki (lido na Stokki), vigia_stokki_abertos; cada uma so preenche
    o que ainda esta vazio."""
    d = {"codigo": codigo, "conhecido": False, "embarcador": "", "destinatario": "", "endereco": "",
         "cidade": "", "uf": "", "nf": "", "transportadora": "", "cancelado": False, "sugestao": None}

    def completar(campos: dict):
        d["conhecido"] = True
        for chave, valor in campos.items():
            if not d[chave] and valor:
                d[chave] = str(valor).strip()

    nucleo = _ler(conn, "SELECT destinatario_nome, endereco, remetente_nome, status FROM nucleo_pedidos "
                        "WHERE codigo = ?", (codigo,))
    if nucleo:
        completar({"destinatario": nucleo["destinatario_nome"], "endereco": nucleo["endereco"],
                   "embarcador": nucleo["remetente_nome"]})
        d["cancelado"] = str(nucleo["status"] or "").upper() == "CANCELADO"

    galpao = _ler(conn, "SELECT * FROM wms_pedidos WHERE upper(replace(codigo_ps, '#', '')) = ? "
                        "ORDER BY id DESC LIMIT 1", (codigo,))
    if galpao:
        completar({"embarcador": galpao.get("embarcador"), "destinatario": galpao.get("destinatario"),
                   "endereco": galpao.get("endereco_destino"), "cidade": galpao.get("cidade"),
                   "uf": galpao.get("uf"), "nf": galpao.get("nf")})

    lido = _ler(conn, "SELECT destinatario, endereco, cidade, uf, transportadora FROM expedicao_pedido_stokki "
                      "WHERE codigo = ?", (codigo,))
    if lido:
        completar(lido)

    if not d["nf"]:   # NF pela fonte unica (documentos casados), nao so pelo piloto do galpao
        from nucleo import nf_pedido
        d["nf"] = nf_pedido.nf_por_codigo([codigo], conn).get(codigo, "")

    retrato = _ler(conn, "SELECT embarcador, status_stokki FROM vigia_stokki_abertos WHERE codigo = ?", (codigo,))
    if retrato:
        completar({"embarcador": retrato["embarcador"]})
        # Hugo, 28/11: so sugere o total CONFERIDO, e so com a Stokki em aguardando transportador
        if retrato["status_stokki"] == STATUS_PRONTO_STOKKI:
            lido = _ler(conn, "SELECT volumes, fonte FROM volumes_conferidos WHERE id_pedido = ?",
                        (int(codigo.split("-")[1]),))
            if lido and lido["fonte"] == "conferencia" and lido["volumes"]:
                d["sugestao"] = int(lido["volumes"])
    return d


# ---------------------------------------------------------------------------
# Dados lidos na Stokki (04/12): retirada e pedido que nao passou pelo nucleo nao tem destinatario
# nem transportadora em tabela nossa (o PS-45964 saiu com a etiqueta em branco)
# ---------------------------------------------------------------------------

REPETIR_LEITURA_APOS_MIN = 30   # pedido que a Stokki devolveu incompleto: nao reler a cada clique
ESPERAR_CONTA_STOKKI_S = 8      # espera curta pela conta: Stokki ocupada = segue sem o dado (04/12, a tela travava 30 s; com 2 s o PS-46724 saiu sem dado em 15/12)
ESPERAR_APOS_FALHA_S = 300      # Stokki ocupada/fora: nao insistir por pedido (revisao de seguranca, 04/12)
_falhas_leitura: dict[str, float] = {}   # codigo -> time.monotonic() da ultima leitura que falhou


def _ler_detalhe_stokki(codigo: str) -> dict | None:
    """Detalhe do pedido na Stokki pela conta da fila de sessoes (mesmo padrao de
    acoes_pedidos.situacao_stokki). None se a Stokki estiver ocupada ou a leitura falhar."""
    import uuid
    from stokki import sessao_uso
    dono = f"painel-etiqueta-volume-{uuid.uuid4().hex[:8]}"
    conta = sessao_uso.adquirir(dono, ttl_segundos=120, esperar_segundos=ESPERAR_CONTA_STOKKI_S, alternativa=True)
    if not conta:
        logger.warning(f"[expedicao_volumes] leitura de {codigo} na Stokki sem conta livre em {ESPERAR_CONTA_STOKKI_S}s")
        return None
    try:
        import torre_controle
        from stokki import pedidos as stokki_pedidos
        from stokki.auth import StokkiSession
        sessao = StokkiSession(torre_controle._carregar_config(), conta=conta)
        return stokki_pedidos.obter_detalhe(sessao, int(codigo.split("-")[1]))
    except Exception as e:
        logger.warning(f"[expedicao_volumes] leitura de {codigo} na Stokki falhou: {e}")
        return None
    finally:
        sessao_uso.liberar(dono)


def _campos_do_detalhe(detalhe: dict) -> dict:
    """Destinatario = bloco Destino; sem ele, Local de Entrega. Transportadora = bloco Transportadora."""
    destino = detalhe.get("destino") or detalhe.get("local_entrega") or {}
    transp = detalhe.get("transportadora") or {}
    return {"destinatario": destino.get("nome") or "", "endereco": destino.get("endereco") or "",
            "cidade": destino.get("cidade") or "", "uf": destino.get("uf") or "",
            "transportadora": transp.get("nome") or ""}


def completar_pelo_stokki(conn, codigo: str, leitor=None) -> bool:
    """Se faltar destinatario ou transportadora, le o pedido na Stokki e guarda em
    expedicao_pedido_stokki (dados_do_pedido passa a usar). True se leu agora. Nunca levanta:
    sem Stokki a etiqueta sai com o que ha. So pedido que ja existe aqui (vigia/nucleo/galpao): numero
    digitado a esmo nao abre sessao na Stokki. Falha vale 5 min sem nova tentativa. So bipar/etiquetar
    chamam isto, nunca a geracao do PDF (a fila da estacao traz ate 50 itens por lote).
    `leitor(codigo)` devolve o detalhe (o teste injeta)."""
    try:
        d = dados_do_pedido(conn, codigo)
        if not d["conhecido"] or (d["destinatario"] and d["transportadora"]):
            return False
        if time.monotonic() - _falhas_leitura.get(codigo, -1e9) < ESPERAR_APOS_FALHA_S:
            return False
        antigo = _ler(conn, "SELECT lido_em FROM expedicao_pedido_stokki WHERE codigo = ?", (codigo,))
        if antigo:
            idade = datetime.now() - datetime.strptime(antigo["lido_em"], "%Y-%m-%d %H:%M:%S")
            if idade.total_seconds() < REPETIR_LEITURA_APOS_MIN * 60:
                return False
        detalhe = (leitor or _ler_detalhe_stokki)(codigo)
        if not detalhe:
            _falhas_leitura[codigo] = time.monotonic()
            return False
        c = _campos_do_detalhe(detalhe)
        garantir_tabela(conn)
        conn.execute(
            "INSERT INTO expedicao_pedido_stokki (codigo, destinatario, endereco, cidade, uf, transportadora, lido_em) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(codigo) DO UPDATE SET destinatario=excluded.destinatario, "
            "endereco=excluded.endereco, cidade=excluded.cidade, uf=excluded.uf, "
            "transportadora=excluded.transportadora, lido_em=excluded.lido_em",
            (codigo, c["destinatario"], c["endereco"], c["cidade"], c["uf"], c["transportadora"],
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        return True
    except Exception as e:
        _falhas_leitura[codigo] = time.monotonic()
        logger.warning(f"[expedicao_volumes] completar {codigo} pela Stokki: {e}")
        return False


# ---------------------------------------------------------------------------
# Etiquetar
# ---------------------------------------------------------------------------

def conteudo_qr(codigo: str, numero: int, total: int, id_caixa: str) -> str:
    """Os 4 primeiros campos sao os do QR do piloto; o 5o e a identidade da caixa."""
    return f"FV|{codigo}|{int(numero)}|{int(total)}|{id_caixa}"


def _ativos(conn, codigo: str) -> list[dict]:
    return _linhas(conn, "SELECT * FROM expedicao_volumes WHERE codigo = ? AND anulado_em IS NULL ORDER BY numero",
                   (codigo,))


def _validar_total(total) -> int:
    if isinstance(total, int) and not isinstance(total, bool):
        n = total
    elif isinstance(total, str) and total.strip().isdigit():
        n = int(total.strip())
    else:
        n = 0
    if not 1 <= n <= MAX_CAIXAS:
        raise wms.ErroWMS(f"Quantidade de caixas deve ficar entre 1 e {MAX_CAIXAS}.")
    return n


def _novos_ids(conn, quantidade: int) -> list[str]:
    ids: list[str] = []
    while len(ids) < quantidade:
        novo = "".join(secrets.choice(_ALFABETO_ID) for _ in range(_TAMANHO_ID))
        if novo in ids or conn.execute("SELECT 1 FROM expedicao_volumes WHERE id_caixa = ?", (novo,)).fetchone():
            continue
        ids.append(novo)
    return ids


def _enfileirar(conn, codigo: str, caixas: list[dict], nome: str, reimpressao: bool = False) -> list[int]:
    """Manda as etiquetas pra fila em trabalhos de ate LOTE_IMPRESSAO (o PDF de um trabalho monta
    todas as artes na memoria). Devolve o id do trabalho de cada caixa, na ordem recebida."""
    ids: list[int] = []
    for i in range(0, len(caixas), LOTE_IMPRESSAO):
        lote = caixas[i:i + LOTE_IMPRESSAO]
        if len(caixas) <= LOTE_IMPRESSAO:
            titulo = (f"{codigo} · reimpressao de {len(lote)} volume(s)" if reimpressao
                      else f"{codigo} · {len(lote)} volume(s)")
        else:
            titulo = (f"{codigo} · {'reimpressao, ' if reimpressao else ''}volumes {lote[0]['numero']} a "
                      f"{lote[-1]['numero']} de {lote[0]['total']}")
        impressao_id = wms_fila_impressao.enfileirar(
            conn, tipo="VOLUME", tamanho="10x15", titulo=titulo, pedido_por=nome,
            itens=[conteudo_qr(codigo, c["numero"], c["total"], c["id_caixa"]) for c in lote])
        ids.extend([impressao_id] * len(lote))
    return ids


def etiquetas_do_cliente(conn, codigo: str) -> list[dict]:
    """PDFs que o embarcador (so a Fabenne) anexou no pedido pelo portal e que nao sao
    boleto/NF/XML: a etiqueta propria dele, que sai junto com as nossas. So le o nosso banco."""
    n = int(codigo.split("-")[1])
    fora = ",".join("?" * len(TIPOS_ANEXO_FORA))
    linhas = _linhas(
        conn, "SELECT a.id, a.nome_original, a.arquivo, e.codigo_pedido, e.cnpj_embarcador FROM portal_envios_anexos a "
              "JOIN portal_envios e ON e.id = a.envio_id "
              f"WHERE e.status = 'CRIADO' AND COALESCE(a.tipo, '') NOT IN ({fora}) AND e.codigo_pedido LIKE ? "
              "ORDER BY a.envio_id, a.id", (*TIPOS_ANEXO_FORA, f"%{n}%"))
    saida = []
    for r in linhas:
        if re.sub(r"\D", "", str(r["cnpj_embarcador"] or "")) not in CNPJS_ETIQUETA_CLIENTE:
            continue
        try:
            if codigo_base(r["codigo_pedido"]) != codigo:
                continue
        except wms.ErroWMS:
            continue
        saida.append({"id": r["id"], "nome": r["nome_original"] or r["arquivo"], "arquivo": r["arquivo"]})
    return saida


def pdf_etiqueta_cliente(conn, texto, anexo_id, pasta: Path | None = None) -> tuple[bytes, str]:
    """(bytes, nome) da etiqueta do cliente. So serve anexo que e deste pedido (nao abre arquivo por id solto)."""
    codigo = codigo_base(texto)
    for e in etiquetas_do_cliente(conn, codigo):
        if str(e["id"]) == str(anexo_id):
            arquivo = (pasta or PASTA_ANEXOS_PORTAL) / Path(e["arquivo"]).name
            if not arquivo.is_file():
                raise wms.ErroWMS(f"{codigo}: o arquivo da etiqueta do cliente nao esta mais no servidor.")
            return arquivo.read_bytes(), e["nome"]
    raise wms.ErroWMS(f"{codigo}: etiqueta do cliente nao encontrada.")


def espera_etiqueta_cliente(conn, codigo: str, embarcador: str = "") -> bool:
    """O pedido e de um embarcador que anexa etiqueta no portal (Fabenne)? Serve pra tela avisar quando falta."""
    if any(n in str(embarcador or "").upper() for n in NOMES_ETIQUETA_CLIENTE):
        return True
    n = int(codigo.split("-")[1])
    for r in _linhas(conn, "SELECT codigo_pedido, cnpj_embarcador FROM portal_envios WHERE codigo_pedido LIKE ?",
                     (f"%{n}%",)):
        try:
            if (codigo_base(r["codigo_pedido"]) == codigo
                    and re.sub(r"\D", "", str(r["cnpj_embarcador"] or "")) in CNPJS_ETIQUETA_CLIENTE):
                return True
        except wms.ErroWMS:
            continue
    return False


def pdf_completo(conn, texto, impressao_ids, pasta: Path | None = None) -> bytes:
    """Um PDF so: as etiquetas das caixas (trabalhos `impressao_ids` deste pedido) e, depois, as etiquetas
    do cliente de cada anexo, uma por pagina 10x15 (folha com varias etiquetas e separada: ver
    etiqueta_cliente_pdf). Sem etiqueta do cliente, sai so o das caixas."""
    import io
    from pypdf import PdfReader, PdfWriter
    codigo = codigo_base(texto)
    try:
        ids = [int(i) for i in str(impressao_ids).split(",") if i.strip()]
    except ValueError:
        ids = []
    if not 1 <= len(ids) <= 10:
        raise wms.ErroWMS("Informe os trabalhos de impressao do pedido.")
    saida = PdfWriter()
    for i in ids:
        trabalho = _trabalho_da_tela(conn, i)
        if not all(str(x).split("|")[1].strip().upper() == codigo for x in trabalho["itens"]):
            raise wms.ErroWMS(f"O trabalho de impressao {i} nao e do pedido {codigo}.")
        for pagina in PdfReader(io.BytesIO(pdf_do_trabalho(conn, i))).pages:
            saida.add_page(pagina)
    for e in etiquetas_do_cliente(conn, codigo):
        conteudo, nome = pdf_etiqueta_cliente(conn, codigo, e["id"], pasta)
        try:
            paginas = PdfReader(io.BytesIO(etiqueta_cliente_pdf.etiquetas_10x15(conteudo))).pages
        except Exception as err:  # noqa: BLE001 -- PDF do cliente corrompido: dizer qual
            raise wms.ErroWMS(f"{codigo}: nao consegui ler a etiqueta do cliente ({nome}): {err}")
        if not paginas:
            raise wms.ErroWMS(f"{codigo}: a etiqueta do cliente ({nome}) esta em branco.")
        for pagina in paginas:
            saida.add_page(pagina)
    buf = io.BytesIO()
    saida.write(buf)
    return buf.getvalue()


def situacao(conn, texto) -> dict:
    """O que a tela mostra ao bipar o pedido: os dados dele e, se ja foi etiquetado, o conjunto ativo."""
    codigo = codigo_base(texto)
    completar_pelo_stokki(conn, codigo)
    d = dados_do_pedido(conn, codigo)
    d["etiquetas_cliente"] = [{"id": e["id"], "nome": e["nome"]} for e in etiquetas_do_cliente(conn, codigo)]
    d["espera_etiqueta_cliente"] = bool(d["etiquetas_cliente"]) or espera_etiqueta_cliente(conn, codigo, d["embarcador"])
    ativos = _ativos(conn, codigo)
    d["volumes"] = None
    if ativos:
        d["volumes"] = {"total": ativos[0]["total"], "criado_em": ativos[0]["criado_em"],
                        "criado_por": ativos[0]["criado_por"],
                        "reimpressoes": max(a["reimpressoes"] for a in ativos)}
    return d


def etiquetar(conn, texto, total, operador: dict | None, *, confirmado: bool = False) -> dict:
    """Cria as caixas 1..total do pedido e manda as etiquetas 10x15 pra fila.
    Mesmo total de novo = nada muda (repetido). Devolve {"confirmar": [...]} sem gravar
    quando falta o operador confirmar (muitas caixas, pedido cancelado, troca de total)."""
    codigo = codigo_base(texto)
    total = _validar_total(total)
    nome = wms_separacao._op(operador)[1]
    completar_pelo_stokki(conn, codigo)   # fora da transacao: a Stokki pode demorar
    with wms_separacao._tx(conn):   # le dentro da transacao: toque duplo nao cria duas levas
        dados = dados_do_pedido(conn, codigo)
        ativos = _ativos(conn, codigo)
        if ativos and len(ativos) == total and ativos[0]["total"] == total:
            feitos = sorted({a["impressao_id"] for a in ativos if a["impressao_id"]})
            return {"codigo": codigo, "total": total, "impressao_id": ativos[0]["impressao_id"],
                    "impressao_ids": feitos, "trabalhos": len(feitos),
                    "repetido": True, "anuladas": 0, "conhecido": dados["conhecido"]}
        if not confirmado:
            avisos = []
            if total > CONFIRMAR_ACIMA_DE:
                avisos.append(f"Sao mesmo {total} caixas?")
            if dados["cancelado"]:
                avisos.append(f"{codigo} esta CANCELADO no nosso sistema. Etiquetar mesmo assim?")
            if ativos:
                n = len(ativos)
                avisos.append(f"{codigo} ja tem {n} etiquetas. As {n} antigas deixam de valer: "
                              f"troque todas pelas {total} novas.")
            if avisos:
                return {"confirmar": avisos}
        ts = wms.agora()
        if ativos:
            conn.execute("UPDATE expedicao_volumes SET anulado_em = ?, anulado_por = ? "
                         "WHERE codigo = ? AND anulado_em IS NULL", (ts, nome, codigo))
            # o trabalho antigo que ainda nao saiu da impressora nao deve mais sair
            trabalhos = sorted({a["impressao_id"] for a in ativos if a["impressao_id"]})
            if trabalhos:
                conn.execute("UPDATE wms_fila_impressao SET situacao = 'CANCELADO' WHERE situacao = 'PENDENTE' "
                             f"AND id IN ({','.join('?' * len(trabalhos))})", trabalhos)
        ids = _novos_ids(conn, total)
        caixas = [{"numero": n, "total": total, "id_caixa": ids[n - 1]} for n in range(1, total + 1)]
        trabalhos = _enfileirar(conn, codigo, caixas, nome)
        conn.executemany(
            "INSERT INTO expedicao_volumes (id_caixa, codigo, numero, total, impressao_id, criado_em, criado_por) "
            "VALUES (?,?,?,?,?,?,?)",
            [(c["id_caixa"], codigo, c["numero"], total, trabalhos[i], ts, nome) for i, c in enumerate(caixas)])
    feitos = sorted(set(trabalhos))
    return {"codigo": codigo, "total": total, "impressao_id": feitos[0], "impressao_ids": feitos,
            "trabalhos": len(feitos), "repetido": False, "anuladas": len(ativos), "conhecido": dados["conhecido"]}


def reimprimir(conn, texto, operador: dict | None, numero=None) -> dict:
    """Manda de novo pra fila as etiquetas ativas (todas, ou so a caixa `numero`), com os mesmos QRs."""
    codigo = codigo_base(texto)
    nome = wms_separacao._op(operador)[1]
    completar_pelo_stokki(conn, codigo)   # etiqueta que saiu sem destinatario sai certa na reimpressao
    with wms_separacao._tx(conn):
        ativos = _ativos(conn, codigo)
        if not ativos:
            raise wms.ErroWMS(f"{codigo} ainda nao tem etiqueta. Informe a quantidade de caixas e imprima.")
        alvo = ativos
        if numero not in (None, ""):
            try:
                n = int(numero)
            except (TypeError, ValueError):
                raise wms.ErroWMS("Numero da caixa invalido.")
            alvo = [a for a in ativos if a["numero"] == n]
            if not alvo:
                raise wms.ErroWMS(f"{codigo} nao tem a caixa {numero} (sao {len(ativos)} caixas).")
        trabalhos = sorted(set(_enfileirar(conn, codigo, alvo, nome, reimpressao=True)))
        conn.executemany("UPDATE expedicao_volumes SET reimpressoes = reimpressoes + 1 WHERE id_caixa = ?",
                         [(a["id_caixa"],) for a in alvo])
    return {"codigo": codigo, "quantidade": len(alvo), "impressao_id": trabalhos[0], "impressao_ids": trabalhos}


def dados_da_etiqueta(conn, conteudo: str) -> dict | None:
    """FV|PS|n|total|id -> o que vai na arte (as mesmas chaves de wms_separacao.dados_do_volume).
    None se o texto nao for desse formato ou o id nao for daquele pedido. Caixa anulada nao imprime.
    Numero e total saem da linha gravada, nao do texto."""
    partes = str(conteudo or "").strip().split("|")
    if len(partes) != 5 or partes[0].upper() != "FV":
        return None
    caixa = _ler(conn, "SELECT * FROM expedicao_volumes WHERE id_caixa = ?", (partes[4].strip().upper(),))
    if not caixa or caixa["codigo"] != partes[1].strip().upper():
        return None
    if caixa["anulado_em"]:
        raise wms.ErroWMS(f"{caixa['codigo']}: etiqueta anulada (o total de caixas mudou). Imprima o trabalho novo.")
    p = dados_do_pedido(conn, caixa["codigo"])
    return {"codigo_ps": caixa["codigo"], "numero": caixa["numero"], "total": caixa["total"],
            "qr": conteudo_qr(caixa["codigo"], caixa["numero"], caixa["total"], caixa["id_caixa"]),
            "embarcador": p["embarcador"], "destinatario": p["destinatario"], "endereco": p["endereco"],
            "cidade": p["cidade"], "uf": p["uf"], "nf": p["nf"], "transportadora": p["transportadora"]}


def _trabalho_da_tela(conn, impressao_id) -> dict:
    """O trabalho da fila, so se for de etiqueta de volume DESTE modulo (QR de 5 campos). O login do
    galpao nao entra na fila da estacao (/etiquetas/fila): pela tela ele so alcanca o que e daqui."""
    try:
        trabalho = wms_fila_impressao.obter(conn, int(impressao_id))
    except (TypeError, ValueError):
        trabalho = None
    nosso = bool(trabalho) and trabalho["tipo"] == "VOLUME" and all(
        str(i).upper().startswith("FV|") and str(i).count("|") == 4 for i in trabalho["itens"])
    if not nosso:
        raise wms.ErroWMS(f"Trabalho de impressao {impressao_id} nao e de etiqueta de volume de pedido.")
    return trabalho


def pdf_do_trabalho(conn, impressao_id) -> bytes:
    """PDF das etiquetas de um trabalho, pra tela Etiquetar abrir direto no computador (Hugo, 28/11)."""
    import wms_etiqueta_volume   # aqui dentro: ele importa este modulo
    trabalho = _trabalho_da_tela(conn, impressao_id)
    if trabalho["situacao"] == "CANCELADO":
        raise wms.ErroWMS(f"Trabalho de impressao {impressao_id} foi cancelado (o total de caixas mudou). "
                          "Bipe o pedido de novo e use Reimprimir.")
    return wms_etiqueta_volume.gerar_pdf_volumes(conn, trabalho["itens"])


def marcar_impresso(conn, impressao_id, operador: dict | None) -> dict:
    """A tela abriu o PDF: o trabalho sai da fila da estacao, pra ninguem imprimir de novo."""
    trabalho = _trabalho_da_tela(conn, impressao_id)
    feito = wms_fila_impressao.marcar_impresso(conn, trabalho["id"], wms_separacao._op(operador)[1])
    return {"impressao_id": feito["id"], "situacao": feito["situacao"]}


def zerar_prontos(conn) -> int:
    """Tira da lista "prontos sem etiqueta" todo pedido que JA esta em aguardando transportador agora
    (Hugo, 02/12: comecar do zero, so os que ficarem prontos dali pra frente). Nao bloqueia nada:
    etiquetar um desses pedidos continua valendo. Devolve quantos entraram na lista de ignorados."""
    garantir_tabela(conn)
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    novos = 0
    for r in _linhas(conn, "SELECT codigo FROM vigia_stokki_abertos WHERE status_stokki = ?", (STATUS_PRONTO_STOKKI,)):
        try:
            codigo = codigo_base(r["codigo"])
        except wms.ErroWMS:
            continue
        novos += conn.execute("INSERT OR IGNORE INTO expedicao_volumes_ignorados (codigo, em) VALUES (?, ?)",
                              (codigo, agora)).rowcount
    conn.commit()
    return novos


def prontos_sem_etiqueta(conn, limite: int = 50) -> dict:
    """Pedidos em aguardando transportador na Stokki (retrato do pipeline, atrasado ate a proxima
    rodada) que ainda nao tem etiqueta nossa: total e os `limite` mais novos. So cobranca."""
    com_etiqueta = {r["codigo"] for r in _linhas(
        conn, "SELECT DISTINCT codigo FROM expedicao_volumes WHERE anulado_em IS NULL")}
    com_etiqueta |= {r["codigo"] for r in _linhas(conn, "SELECT codigo FROM expedicao_volumes_ignorados")}
    itens = []
    for r in _linhas(conn, "SELECT codigo, embarcador, primeira_vez_em FROM vigia_stokki_abertos "
                           "WHERE status_stokki = ? ORDER BY primeira_vez_em DESC, codigo", (STATUS_PRONTO_STOKKI,)):
        try:
            codigo = codigo_base(r["codigo"])
        except wms.ErroWMS:
            continue   # codigo que nao e um pedido so: fora da lista
        if codigo not in com_etiqueta:
            itens.append({"codigo": codigo, "embarcador": r["embarcador"] or "", "desde": r["primeira_vez_em"] or ""})
    return {"total": len(itens), "itens": itens[:max(0, int(limite))]}


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["zerar-prontos"]:
        _c = wms.conectar()
        try:
            print(f"{zerar_prontos(_c)} pedido(s) saiu(ram) da lista de prontos sem etiqueta")
            print(f"agora na lista: {prontos_sem_etiqueta(_c)['total']}")
        finally:
            _c.close()
    else:
        print("uso: expedicao_volumes.py zerar-prontos")

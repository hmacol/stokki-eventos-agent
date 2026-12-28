# -*- coding: utf-8 -*-
"""
nucleo/divulgacao_rota.py

Divulgar a rota ofertada em grupos de WhatsApp (Hugo, 24/12).

A equipe clica "Divulgar em grupos" no card da rota OFERTADA do planejamento: a mesma mensagem vai pra
cada grupo de motoristas marcado, com o link publico /motorista/r/<id>-<assinatura>. O link mostra a rota
completa (endereco de cada parada e mapa; nunca nome de cliente nem pedido) e o botao "Quero esta rota":

  * reserva de 15 minutos pra quem tocou (um por vez). Nesse tempo ele entra com CPF e PIN, abre no app
    ou faz o cadastro pelo link;
  * cadastro novo: a rota fica guardada enquanto o cadastro e processado/conferido, sem prazo depois de
    enviado (a equipe libera pelo card se precisar);
  * quem abre o link durante a reserva ve "reservada" e pode entrar na fila (nome + WhatsApp). Reserva
    que acaba sem confirmacao passa a rota ao proximo da fila, por 5 minutos, com aviso por WhatsApp;
  * rota ja escolhida: pagina de agradecimento com o convite pro cadastro.

So oferta de rascunho (ofertas_rota). A pagina publica do marketplace continua dona da escolha: na
confirmacao o motorista entra na lista de elegiveis da oferta e escolhe pelo caminho de sempre
(operacao.escolher_oferta). Enquanto a reserva vale, ninguem escolhe pelo app.

Quem e quem na pagina: a `chave` sorteada aqui e guardada no navegador (e no link do aviso da fila).

Atras da chave api_motorista.divulgacao_rotas.ativo (/liberacoes).

Uso (timer stokki-divulgacao-rotas, a cada minuto):
    venv/bin/python nucleo/divulgacao_rota.py [--modo-teste]
"""
import argparse
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

import chaves_sistema                                                      # noqa: E402
from nucleo import banco, operacao                                         # noqa: E402
from nucleo.ofertas_rota_enviada import ID_BASE, _brl                      # noqa: E402
from nucleo.operacao import OperacaoInvalida                               # noqa: E402

logger = logging.getLogger(__name__)

CHAVE = "api_motorista.divulgacao_rotas.ativo"
ORIGEM_WHATSAPP = "divulgacao_rota"     # = notificar_whatsapp.ORIGEM_DIVULGACAO_ROTA (teto proprio)
LINK_PADRAO = "https://app.freshhub.com.br/motorista/r"
RESERVA_MIN = 15            # "Quero esta rota" pelo link
RESERVA_FILA_MIN = 5        # chamado da fila
CADASTRO_MIN = 40           # depois de comecar o cadastro, tempo pra terminar de enviar
MAX_FILA = 20
MAX_VISITAS = 5000          # teto do contador de aberturas do link por publicacao (ninguem enche a tabela)
MAX_POR_IP = 3              # reservas (ou entradas na fila) do mesmo IP por publicacao da rota
MAX_GRUPOS_RODADA = 3       # o gateway espera 20 s entre envios e a rodada e de minuto em minuto
MAX_TENTATIVAS_GRUPO = 3
TIPOS_GRUPO = ("INTERNO", "ESPORADICO", "GRUPOS")   # motoristas da casa, de fora e grupos gerais de frete (Hugo, 28/12)

# reserva
ATIVA, CADASTRO, CONFIRMADA, EXPIRADA, LIBERADA, ENCERRADA = "ATIVA", "CADASTRO", "CONFIRMADA", "EXPIRADA", "LIBERADA", "ENCERRADA"
ORIGEM_LINK, ORIGEM_FILA = "LINK", "FILA"
# fila
ESPERANDO, CHAMADO = "ESPERANDO", "CHAMADO"
# envio a grupo
PENDENTE, ENVIADO, FALHOU, NAO_ENVIADO = "PENDENTE", "ENVIADO", "FALHOU", "NAO_ENVIADO"
# o que a pagina mostra
S_DISPONIVEL, S_RESERVADA, S_CADASTRO, S_OCUPADA, S_CONFIRMADA, S_ESCOLHIDA, S_ENCERRADA = (
    "DISPONIVEL", "RESERVADA", "CADASTRO", "OCUPADA", "CONFIRMADA", "ESCOLHIDA", "ENCERRADA")

MSG_INDISPONIVEL = "Essa rota não está mais disponível."
MSG_RESERVA_ACABOU = "O tempo da sua reserva acabou. Abra o link de novo pra ver se a rota ainda está disponível."
_FMT = "%Y-%m-%d %H:%M:%S"
_SEMANA = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")
_CHAVE_OK = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def ligada(config: dict | None) -> bool:
    return chaves_sistema.ligado(config, CHAVE)


def _garantir(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS divulgacao_grupos (
        grupo_id TEXT PRIMARY KEY, nome TEXT, ativo INTEGER NOT NULL DEFAULT 1, atualizado_em TEXT, atualizado_por TEXT)""")
    if "tipo" not in [c[1] for c in conn.execute("PRAGMA table_info(divulgacao_grupos)")]:
        conn.execute("ALTER TABLE divulgacao_grupos ADD COLUMN tipo TEXT NOT NULL DEFAULT ''")
    conn.execute("""CREATE TABLE IF NOT EXISTS divulgacao_envios (
        id INTEGER PRIMARY KEY AUTOINCREMENT, oferta_id INTEGER NOT NULL, versao TEXT NOT NULL, grupo_id TEXT NOT NULL,
        grupo_nome TEXT, texto TEXT NOT NULL, situacao TEXT NOT NULL DEFAULT 'PENDENTE', motivo TEXT,
        tentativas INTEGER NOT NULL DEFAULT 0, pedido_por TEXT, criado_em TEXT NOT NULL, enviado_em TEXT,
        UNIQUE (oferta_id, versao, grupo_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS divulgacao_reservas (
        id INTEGER PRIMARY KEY AUTOINCREMENT, oferta_id INTEGER NOT NULL, versao TEXT NOT NULL, chave TEXT NOT NULL,
        status TEXT NOT NULL, origem TEXT NOT NULL, agent_id INTEGER, cadastro_id INTEGER, nome TEXT, ip TEXT,
        criado_em TEXT NOT NULL, expira_em TEXT, encerrado_em TEXT, motivo TEXT, avisado_equipe_em TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_divulgacao_reservas_oferta ON divulgacao_reservas(oferta_id, versao, status)")
    conn.execute("""CREATE TABLE IF NOT EXISTS divulgacao_fila (
        id INTEGER PRIMARY KEY AUTOINCREMENT, oferta_id INTEGER NOT NULL, versao TEXT NOT NULL, chave TEXT NOT NULL,
        nome TEXT NOT NULL, telefone TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ESPERANDO', ip TEXT,
        criado_em TEXT NOT NULL, chamado_em TEXT, aviso TEXT, UNIQUE (oferta_id, versao, telefone))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS divulgacao_visitas (
        oferta_id INTEGER NOT NULL, versao TEXT NOT NULL, visitante TEXT NOT NULL, primeira_em TEXT NOT NULL,
        PRIMARY KEY (oferta_id, versao, visitante))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS divulgacao_carros (
        oferta_id INTEGER PRIMARY KEY, versao TEXT NOT NULL, tipo TEXT NOT NULL, escolhido_por TEXT, escolhido_em TEXT)""")


@contextmanager
def _trava(conn: sqlite3.Connection):
    """Uma transacao de escrita por vez: dois toques no mesmo segundo nao criam duas reservas."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


# ── Link ──────────────────────────────────────────────────────────────────────

def _assinatura(segredo: str, oferta_id: int) -> str:
    return hmac.new(segredo.encode(), f"divulgacao-rota:{oferta_id}".encode(), hashlib.sha256).hexdigest()[:12]


def token(segredo: str, oferta_id: int) -> str:
    """Id + assinatura: o link nao deixa adivinhar a rota vizinha."""
    return f"{oferta_id}-{_assinatura(segredo, oferta_id)}"


def oferta_do_token(segredo: str | None, valor: str) -> int | None:
    oferta_id, _, assinatura = str(valor or "").partition("-")
    if not (segredo and oferta_id.isdigit() and assinatura):
        return None
    return int(oferta_id) if hmac.compare_digest(assinatura, _assinatura(segredo, int(oferta_id))) else None


def link(config: dict | None, oferta_id: int) -> str | None:
    """None sem api_motorista.secret_key no config (nao ha como assinar)."""
    api = (config or {}).get("api_motorista") or {}
    if not api.get("secret_key"):
        return None
    base = ((api.get("divulgacao_rotas") or {}).get("link") or LINK_PADRAO).rstrip("/")
    return f"{base}/{token(api['secret_key'], oferta_id)}"


def nova_chave() -> str:
    return secrets.token_urlsafe(18)


def _chave(valor) -> str:
    valor = str(valor or "")
    return valor if _CHAVE_OK.match(valor) else ""


# ── Oferta e reserva ──────────────────────────────────────────────────────────

def _oferta(conn: sqlite3.Connection, oferta_id: int):
    if oferta_id >= ID_BASE or not operacao._tem_tabela(conn, "ofertas_rota"):
        return None
    return conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (oferta_id,)).fetchone()


def _versao(oferta) -> str:
    """Muda a cada publicacao da rota: reserva, fila e envio de uma publicacao nao valem pra seguinte."""
    return str(oferta["criado_em"] or "")


def _aberta(oferta, agora: datetime) -> bool:
    return oferta is not None and oferta["status"] == "ABERTA" and str(oferta["data_alvo"]) >= agora.date().isoformat()


def _viva(conn: sqlite3.Connection, oferta, agora: datetime):
    return conn.execute(
        "SELECT * FROM divulgacao_reservas WHERE oferta_id = ? AND versao = ? AND status IN (?, ?) "
        "AND (expira_em IS NULL OR expira_em > ?) ORDER BY id DESC LIMIT 1",
        (oferta["rascunho_id"], _versao(oferta), ATIVA, CADASTRO, agora.strftime(_FMT))).fetchone()


def _encerrar(conn: sqlite3.Connection, reserva_id: int, status: str, motivo: str, agora: datetime) -> None:
    conn.execute("UPDATE divulgacao_reservas SET status = ?, motivo = ?, encerrado_em = ? WHERE id = ?",
                 (status, motivo[:300], agora.strftime(_FMT), reserva_id))


def _avancar(conn: sqlite3.Connection, oferta, agora: datetime):
    """Vence o que venceu e, sem reserva valendo, passa a rota ao proximo da fila (5 minutos).
    Devolve a reserva que vale agora (ou None). Chamar dentro de _trava."""
    txt = agora.strftime(_FMT)
    conn.execute("UPDATE divulgacao_reservas SET status = ?, motivo = ?, encerrado_em = ? WHERE oferta_id = ? "
                 "AND status IN (?, ?) AND expira_em IS NOT NULL AND expira_em <= ?",
                 (EXPIRADA, "o tempo acabou sem confirmação", txt, oferta["rascunho_id"], ATIVA, CADASTRO, txt))
    viva = _viva(conn, oferta, agora)
    if viva is not None:
        return viva
    prox = conn.execute("SELECT * FROM divulgacao_fila WHERE oferta_id = ? AND versao = ? AND status = ? ORDER BY id LIMIT 1",
                        (oferta["rascunho_id"], _versao(oferta), ESPERANDO)).fetchone()
    if prox is None:
        return None
    conn.execute("UPDATE divulgacao_fila SET status = ?, chamado_em = ? WHERE id = ?", (CHAMADO, txt, prox["id"]))
    conn.execute("INSERT INTO divulgacao_reservas (oferta_id, versao, chave, status, origem, nome, criado_em, expira_em) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (oferta["rascunho_id"], _versao(oferta), prox["chave"], ATIVA, ORIGEM_FILA, prox["nome"], txt,
                  (agora + timedelta(minutes=RESERVA_FILA_MIN)).strftime(_FMT)))
    return _viva(conn, oferta, agora)


def _fila(conn: sqlite3.Connection, oferta) -> list:
    return conn.execute("SELECT * FROM divulgacao_fila WHERE oferta_id = ? AND versao = ? AND status = ? ORDER BY id",
                        (oferta["rascunho_id"], _versao(oferta), ESPERANDO)).fetchall()


def estado(conn: sqlite3.Connection, oferta_id: int, chave: str | None = None, agora: datetime | None = None) -> dict:
    """O que a pagina do link mostra pra quem tem essa `chave` (vazia = visitante novo)."""
    agora = agora or datetime.now()
    _garantir(conn)
    chave = _chave(chave)
    o = _oferta(conn, oferta_id)
    if o is None or o["status"] == "CANCELADA" or str(o["data_alvo"]) < agora.date().isoformat():
        return {"situacao": S_ENCERRADA}
    if o["status"] != "ABERTA":
        minha = chave and conn.execute(
            "SELECT 1 FROM divulgacao_reservas WHERE oferta_id = ? AND versao = ? AND chave = ? AND status = ? AND agent_id = ?",
            (oferta_id, _versao(o), chave, CONFIRMADA, o["escolhido_por"])).fetchone()
        return {"situacao": S_CONFIRMADA if minha else S_ESCOLHIDA}
    with _trava(conn):
        viva = _avancar(conn, o, agora)
    if viva is None:
        return {"situacao": S_DISPONIVEL}
    if chave and hmac.compare_digest(viva["chave"], chave):
        if viva["status"] == CADASTRO:
            return {"situacao": S_CADASTRO, "enviado": viva["expira_em"] is None, "nome": (viva["nome"] or "").split(" ")[0]}
        fim = datetime.strptime(viva["expira_em"], _FMT)
        return {"situacao": S_RESERVADA, "segundos": max(0, int((fim - agora).total_seconds())), "ate": viva["expira_em"][11:16],
                "minutos": RESERVA_FILA_MIN if viva["origem"] == ORIGEM_FILA else RESERVA_MIN}
    fila = _fila(conn, o)
    posicao = next((i + 1 for i, f in enumerate(fila) if chave and hmac.compare_digest(f["chave"], chave)), None)
    return {"situacao": S_OCUPADA, "posicao": posicao, "fila": len(fila)}


def registrar_visita(conn: sqlite3.Connection, oferta_id: int, visitante: str | None, agora: datetime | None = None) -> None:
    """Contador de aberturas do link (Hugo, 24/12): um por navegador e por publicacao da rota. `visitante` e um
    id aleatorio que a pagina guarda no aparelho (nao e IP nem pessoa); quem so busca a previa do link (o
    proprio WhatsApp) nao roda a pagina e nao conta."""
    visitante = _chave(visitante)
    o = _oferta(conn, oferta_id) if visitante else None
    if o is None:
        return
    _garantir(conn)
    ja = conn.execute("SELECT COUNT(*) FROM divulgacao_visitas WHERE oferta_id = ? AND versao = ?", (oferta_id, _versao(o))).fetchone()[0]
    if ja >= MAX_VISITAS:
        return
    conn.execute("INSERT OR IGNORE INTO divulgacao_visitas (oferta_id, versao, visitante, primeira_em) VALUES (?, ?, ?, ?)",
                 (oferta_id, _versao(o), visitante, (agora or datetime.now()).strftime(_FMT)))
    conn.commit()


def motivo_reservada(conn: sqlite3.Connection, oferta_id: int, agora: datetime | None = None) -> str | None:
    """Pro app: por que essa oferta nao pode ser escolhida agora (None = pode). So leitura."""
    if not operacao._tem_tabela(conn, "divulgacao_reservas"):
        return None
    o = _oferta(conn, oferta_id)
    viva = _viva(conn, o, agora or datetime.now()) if o is not None else None
    if viva is None:
        return None
    ate = f" até {viva['expira_em'][11:16]}" if viva["expira_em"] else ""
    return f"Essa rota está reservada por outro motorista{ate}. Se ele não confirmar, ela volta a ficar disponível."


def _exigir_aberta(conn: sqlite3.Connection, oferta_id: int, agora: datetime):
    o = _oferta(conn, oferta_id)
    if not _aberta(o, agora):
        raise OperacaoInvalida(MSG_INDISPONIVEL, 409)
    return o


def _do_ip(conn: sqlite3.Connection, tabela: str, oferta, ip: str | None) -> int:
    if not ip:
        return 0
    extra = " AND origem = 'LINK'" if tabela == "divulgacao_reservas" else ""
    return conn.execute(f"SELECT COUNT(*) FROM {tabela} WHERE oferta_id = ? AND versao = ? AND ip = ?{extra}",
                        (oferta["rascunho_id"], _versao(oferta), ip)).fetchone()[0]


def reservar(conn: sqlite3.Connection, oferta_id: int, chave: str | None, ip: str | None = None,
             agora: datetime | None = None) -> str:
    """"Quero esta rota": reserva por 15 minutos. Devolve a chave de quem reservou."""
    agora = agora or datetime.now()
    _garantir(conn)
    o = _exigir_aberta(conn, oferta_id, agora)
    chave = _chave(chave) or nova_chave()
    with _trava(conn):
        viva = _avancar(conn, o, agora)
        if viva is not None:
            if hmac.compare_digest(viva["chave"], chave):
                return chave                      # ja e dele (tocou duas vezes, ou foi chamado da fila)
            raise OperacaoInvalida("Outro motorista reservou esta rota agora há pouco. Entre na fila pra ser avisado se ela voltar.", 409)
        if _do_ip(conn, "divulgacao_reservas", o, ip) >= MAX_POR_IP:
            raise OperacaoInvalida(f"Esta rota já foi reservada {MAX_POR_IP} vezes a partir desta conexão sem confirmação. "
                                   "Fale com a Fresh Log pra pegar a rota.", 429)
        conn.execute("INSERT INTO divulgacao_reservas (oferta_id, versao, chave, status, origem, ip, criado_em, expira_em) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (oferta_id, _versao(o), chave, ATIVA, ORIGEM_LINK, ip, agora.strftime(_FMT),
                      (agora + timedelta(minutes=RESERVA_MIN)).strftime(_FMT)))
    return chave


def entrar_fila(conn: sqlite3.Connection, oferta_id: int, chave: str | None, nome: str, telefone: str,
                ip: str | None = None, agora: datetime | None = None) -> str:
    """Rota reservada por outro: nome + WhatsApp pra ser avisado na ordem de chegada."""
    from nucleo import cadastro_motorista
    agora = agora or datetime.now()
    _garantir(conn)
    o = _exigir_aberta(conn, oferta_id, agora)
    nome = " ".join(str(nome or "").split())[:60]
    if len(nome) < 3:
        raise OperacaoInvalida("Informe o seu nome.")
    try:
        telefone = cadastro_motorista.validar_telefone(telefone)
    except cadastro_motorista.CadastroInvalido:
        telefone = None
    if not telefone:
        raise OperacaoInvalida("Informe o seu WhatsApp com DDD (10 ou 11 dígitos).")
    chave = _chave(chave) or nova_chave()
    with _trava(conn):
        viva = _avancar(conn, o, agora)
        if viva is None:
            raise OperacaoInvalida("A rota acabou de ficar disponível. Toque em Quero esta rota.", 409)
        if hmac.compare_digest(viva["chave"], chave):
            raise OperacaoInvalida("A reserva desta rota já é sua.", 409)
        ja = conn.execute("SELECT * FROM divulgacao_fila WHERE oferta_id = ? AND versao = ? AND telefone = ?",
                          (oferta_id, _versao(o), telefone)).fetchone()
        if ja is not None:
            if ja["status"] != ESPERANDO:
                raise OperacaoInvalida("Esse WhatsApp já foi chamado nesta rota e a reserva não foi confirmada.", 409)
            conn.execute("UPDATE divulgacao_fila SET chave = ?, nome = ? WHERE id = ?", (chave, nome, ja["id"]))
            return chave
        if len(_fila(conn, o)) >= MAX_FILA:
            raise OperacaoInvalida("A fila desta rota está cheia.", 409)
        if _do_ip(conn, "divulgacao_fila", o, ip) >= MAX_POR_IP:
            raise OperacaoInvalida("Muitas entradas na fila a partir desta conexão.", 429)
        conn.execute("INSERT INTO divulgacao_fila (oferta_id, versao, chave, nome, telefone, ip, criado_em) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (oferta_id, _versao(o), chave, nome, telefone, ip, agora.strftime(_FMT)))
    return chave


def desistir(conn: sqlite3.Connection, oferta_id: int, chave: str | None, agora: datetime | None = None) -> None:
    """"Desistir da reserva" / "Sair da fila": solta o que essa chave segura. Nada a soltar = nada acontece."""
    agora = agora or datetime.now()
    _garantir(conn)
    chave = _chave(chave)
    o = _oferta(conn, oferta_id)
    if o is None or not chave:
        return
    with _trava(conn):
        viva = _viva(conn, o, agora)
        if viva is not None and hmac.compare_digest(viva["chave"], chave):
            _encerrar(conn, viva["id"], LIBERADA, "o motorista desistiu da reserva", agora)
        conn.execute("UPDATE divulgacao_fila SET status = ? WHERE oferta_id = ? AND versao = ? AND chave = ? AND status = ?",
                     (ENCERRADA, oferta_id, _versao(o), chave, ESPERANDO))


def _tornar_elegivel(conn: sqlite3.Connection, oferta, agent_id: int, marketplace) -> None:
    """Quem veio do link nao esta na lista de elegiveis da oferta (so quem esta nela escolhe, aqui e na
    pagina publica do marketplace): entra na lista, ja com a vez aberta, e a pagina publica fica sabendo."""
    agora_utc = operacao._agora_utc_iso()
    lista, achou, mudou = [], False, False
    for e in json.loads(oferta["agent_ids_elegiveis"] or "[]"):
        e = dict(e) if isinstance(e, dict) else {"agent_id": e}
        if e.get("agent_id") == agent_id:
            achou = True
            if e.get("visivel_a_partir_de") and e["visivel_a_partir_de"] > agora_utc:
                e["visivel_a_partir_de"], mudou = agora_utc, True
        lista.append(e)
    if not achou:
        lista.append({"agent_id": agent_id, "telefone_ultimos4": None, "cpf": None, "onda": 0,
                      "visivel_a_partir_de": agora_utc, "vagas_restantes": 1, "rotas_curta": 0, "rotas_longa": 0,
                      "prioridade_rodizio": False, "origem": "divulgacao"})
    elif not mudou:
        return
    conn.execute("UPDATE ofertas_rota SET agent_ids_elegiveis = ?, sincronizado_em = NULL WHERE rascunho_id = ?",
                 (json.dumps(lista), oferta["rascunho_id"]))
    conn.commit()
    if marketplace is None:
        return
    from nucleo.marketplace_remoto import SemConexaoMarketplace
    linha = dict(conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (oferta["rascunho_id"],)).fetchone())
    try:
        marketplace.atualizar_oferta(linha)
    except SemConexaoMarketplace:
        raise OperacaoInvalida("Não consegui falar com o marketplace agora -- tente de novo em instantes.", 503)
    conn.execute("UPDATE ofertas_rota SET sincronizado_em = ? WHERE rascunho_id = ?", (banco.agora(), oferta["rascunho_id"]))
    conn.commit()


def confirmar(conn: sqlite3.Connection, oferta_id: int, chave: str | None, agent_id: int | None, marketplace=None,
              agora: datetime | None = None) -> None:
    """Quem tem a reserva vira o motorista que escolheu a rota. Levanta OperacaoInvalida com o motivo."""
    agora = agora or datetime.now()
    _garantir(conn)
    if agent_id is None:
        raise OperacaoInvalida("Seu cadastro ainda não está liberado para pegar rota. Fale com a Fresh Log.", 403)
    from nucleo import escolha_oferta
    if escolha_oferta.foi_recusado(conn, oferta_id, agent_id):      # a equipe recusou ele nesta rota (Aprovacoes)
        raise OperacaoInvalida("Essa rota não está disponível para você. Outras rotas aparecem no app, na aba Ofertas.", 403)
    o = _exigir_aberta(conn, oferta_id, agora)
    chave = _chave(chave)
    with _trava(conn):
        viva = _avancar(conn, o, agora)
    if viva is None or not chave or not hmac.compare_digest(viva["chave"], chave):
        raise OperacaoInvalida(MSG_RESERVA_ACABOU, 409)
    _tornar_elegivel(conn, o, agent_id, marketplace)
    try:
        operacao.escolher_oferta(conn, agent_id, oferta_id, marketplace=marketplace, ignorar_reserva=True)
    except OperacaoInvalida as e:
        if e.codigo != 503:          # recusa de verdade: solta a rota em vez de segurar ate o relogio acabar
            _encerrar(conn, viva["id"], LIBERADA, e.mensagem, agora)
            conn.commit()
        raise
    conn.execute("UPDATE divulgacao_reservas SET status = ?, agent_id = ?, encerrado_em = ? WHERE id = ?",
                 (CONFIRMADA, agent_id, agora.strftime(_FMT), viva["id"]))
    conn.execute("UPDATE divulgacao_fila SET status = ? WHERE oferta_id = ? AND versao = ? AND status = ?",
                 (ENCERRADA, oferta_id, _versao(o), ESPERANDO))
    conn.commit()
    logger.info("divulgacao: oferta %s confirmada pelo agente %s (reserva %s, %s)", oferta_id, agent_id, viva["id"], viva["origem"])


def vincular_cadastro(conn: sqlite3.Connection, oferta_id: int, chave: str | None, cadastro_id: int, chave_envio: str,
                      agora: datetime | None = None) -> None:
    """Quem tem a reserva comecou o cadastro pelo link: a rota fica guardada pra esse cadastro."""
    from nucleo import cadastro_motorista
    agora = agora or datetime.now()
    _garantir(conn)
    c = cadastro_motorista._por_chave(conn, cadastro_id, chave_envio)      # CadastroInvalido 404 se nao bate
    o = _exigir_aberta(conn, oferta_id, agora)
    chave = _chave(chave)
    with _trava(conn):
        viva = _avancar(conn, o, agora)
        if viva is None or not chave or not hmac.compare_digest(viva["chave"], chave):
            raise OperacaoInvalida(MSG_RESERVA_ACABOU, 409)
        conn.execute("UPDATE divulgacao_reservas SET status = ?, cadastro_id = ?, nome = ?, expira_em = ? WHERE id = ?",
                     (CADASTRO, cadastro_id, c["nome"], (agora + timedelta(minutes=CADASTRO_MIN)).strftime(_FMT), viva["id"]))


def liberar_pela_equipe(conn: sqlite3.Connection, oferta_id: int, usuario: str, agora: datetime | None = None) -> bool:
    """Botao do card: solta a reserva que esta valendo (a fila anda na proxima rodada). False = nao havia."""
    agora = agora or datetime.now()
    _garantir(conn)
    o = _oferta(conn, oferta_id)
    viva = _viva(conn, o, agora) if o is not None else None
    if viva is None:
        return False
    _encerrar(conn, viva["id"], LIBERADA, f"liberada por {usuario}", agora)
    conn.commit()
    return True


# ── Mensagens ─────────────────────────────────────────────────────────────────

def _dia(data_alvo: str) -> str:
    d = date.fromisoformat(data_alvo)
    return f"{_SEMANA[d.weekday()]}, {d:%d/%m}"


def _linhas_resumo(d: dict) -> list[str]:
    resumo = d.get("resumo") or {}
    n = int(resumo.get("total_paradas") or len(d.get("paradas") or []) or 0)
    linhas = [f"Carro: {d['veiculo']}"] if d.get("veiculo") else []
    if d.get("coleta_bairro"):
        linhas.append(f"Coleta: {d['coleta_bairro']}")
    linhas.append(f"{n} entrega{'s' if n != 1 else ''}" + (f" · saída {d['saida']}" if d.get("saida") else ""))
    if resumo.get("regiao"):
        linhas.append(str(resumo["regiao"]))
    if d.get("valor_aproximado") is not None:
        linhas.append(f"Valor: {_brl(d['valor_aproximado'])}")
    return linhas


def texto_grupo(d: dict, endereco: str) -> str:
    """Mensagem dos grupos (e do botao Copiar). `d` = oferta_detalhe.detalhe_publico.
    Sem data de pagamento (Hugo, 25/12): no grupo nao se sabe quem vai pegar (fixo e esporadico recebem em dias diferentes)."""
    linhas = [f"*Rota disponível · {_dia(d['data_alvo'])}*", *_linhas_resumo(d), d["beneficios"]]
    return "\n".join(linhas + ["", "Veja a rota completa e pegue:", endereco])


def texto_vez(d: dict, endereco: str) -> str:
    """Mensagem particular pro proximo da fila."""
    return "\n".join([
        "*Chegou a sua vez*",
        f"A rota de {_dia(d['data_alvo'])} ficou disponível e está reservada pra você por {RESERVA_FILA_MIN} minutos.",
        "", *_linhas_resumo(d), "", "Confirme agora:", endereco, "",
        f"Se passar dos {RESERVA_FILA_MIN} minutos, a rota vai pro próximo da fila."])


def _detalhe(conn: sqlite3.Connection, config: dict | None, oferta_id: int) -> dict | None:
    from nucleo import oferta_detalhe
    return oferta_detalhe.detalhe_publico(conn, oferta_id, ((config or {}).get("google_maps") or {}).get("api_key"),
                                          tipo=carro_escolhido(conn, oferta_id))


# ── Carro da divulgacao ───────────────────────────────────────────────────────

def carro_escolhido(conn: sqlite3.Connection, oferta_id: int) -> str | None:
    """Carro que a equipe escolheu divulgar nesta publicacao da rota (None = ainda nao escolheu).
    A mensagem dos grupos e a pagina do link mostram esse carro e o valor dele."""
    _garantir(conn)
    o = _oferta(conn, oferta_id)
    linha = conn.execute("SELECT tipo FROM divulgacao_carros WHERE oferta_id = ? AND versao = ?",
                         (oferta_id, _versao(o))).fetchone() if o is not None else None
    return linha["tipo"] if linha else None


def carros(conn: sqlite3.Connection, oferta_id: int, agora: datetime | None = None) -> dict:
    """O que o popup "Qual carro divulgar?" mostra: os tipos, o da rota e o ja escolhido.
    `tem_valor` False = tipo sem tarifa cadastrada: a mensagem e a pagina saem sem o valor."""
    from nucleo.oferta_detalhe import TIPO_VEICULO_SEM_CADASTRO
    from regras import tarifa_motorista
    from regras.tipo_veiculo import TIPOS_VEICULO
    o = _oferta(conn, oferta_id)
    if not _aberta(o, agora or datetime.now()):
        raise OperacaoInvalida("Só dá pra divulgar rota que está publicada para motoristas e sem motorista escolhido.", 409)
    rota = conn.execute("SELECT tipo_veiculo FROM rascunhos_rota WHERE id = ?", (oferta_id,)).fetchone()
    tarifas = tarifa_motorista.carregar_tarifas(conn)
    return {"carros": [{"codigo": t.codigo, "nome": t.nome,
                        "tem_valor": tarifa_motorista.calcular_valor_rota(t.codigo, None, tarifas) is not None} for t in TIPOS_VEICULO],
            "da_rota": (rota["tipo_veiculo"] if rota and rota["tipo_veiculo"] else None) or TIPO_VEICULO_SEM_CADASTRO,
            "escolhido": carro_escolhido(conn, oferta_id)}


def definir_carro(conn: sqlite3.Connection, oferta_id: int, tipo: str, usuario: str, agora: datetime | None = None) -> None:
    from regras.tipo_veiculo import tipo_por_codigo
    agora = agora or datetime.now()
    _garantir(conn)
    o = _oferta(conn, oferta_id)
    if not _aberta(o, agora):
        raise OperacaoInvalida("Só dá pra divulgar rota que está publicada para motoristas e sem motorista escolhido.", 409)
    if tipo_por_codigo(tipo) is None:
        raise OperacaoInvalida("Escolha o carro da divulgação entre os tipos da lista.", 400)
    conn.execute("INSERT INTO divulgacao_carros (oferta_id, versao, tipo, escolhido_por, escolhido_em) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT(oferta_id) DO UPDATE SET versao = excluded.versao, tipo = excluded.tipo, "
                 "escolhido_por = excluded.escolhido_por, escolhido_em = excluded.escolhido_em",
                 (oferta_id, _versao(o), str(tipo), usuario, agora.strftime(_FMT)))
    conn.commit()


# ── Grupos e envio ────────────────────────────────────────────────────────────

def grupos(conn: sqlite3.Connection, config: dict | None, listar=None) -> list[dict] | None:
    """Grupos em que o WhatsApp da Fresh Log esta, com a marca "de motoristas" da equipe.
    None = o gateway nao respondeu."""
    _garantir(conn)
    if listar is None:
        from integracao_openwa import listar_grupos as listar
    brutos = listar((config or {}).get("whatsapp_notificacoes") or {})
    if brutos is None:
        return None
    salvos = {r["grupo_id"]: r for r in conn.execute("SELECT grupo_id, ativo, tipo FROM divulgacao_grupos")}
    saida = [{"id": str(g["id"]), "nome": str(g.get("name") or g["id"]),
              "marcado": bool(str(g["id"]) in salvos and salvos[str(g["id"])]["ativo"]),
              "tipo": salvos[str(g["id"])]["tipo"] if str(g["id"]) in salvos else ""}
             for g in brutos if isinstance(g, dict) and g.get("id")]
    return sorted(saida, key=lambda g: g["nome"].lower())


def marcar_grupo(conn: sqlite3.Connection, grupo_id: str, nome: str, ativo: bool, usuario: str,
                 tipo: str | None = None) -> None:
    """`tipo` None mantem o que esta gravado; "" volta pra sem tipo."""
    if tipo not in (None, "", *TIPOS_GRUPO):
        raise ValueError("tipo de grupo desconhecido")
    _garantir(conn)
    conn.execute("INSERT INTO divulgacao_grupos (grupo_id, nome, ativo, tipo, atualizado_em, atualizado_por) "
                 "VALUES (?, ?, ?, COALESCE(?, ''), ?, ?) "
                 "ON CONFLICT(grupo_id) DO UPDATE SET nome = excluded.nome, ativo = excluded.ativo, tipo = COALESCE(?, tipo), "
                 "atualizado_em = excluded.atualizado_em, atualizado_por = excluded.atualizado_por",
                 (str(grupo_id), str(nome or grupo_id)[:120], int(bool(ativo)), tipo, banco.agora(), usuario, tipo))
    conn.commit()


def contadores(conn: sqlite3.Connection, oferta_ids: list) -> dict:
    """Pro card da rota no Planejamento (Hugo, 24/12): {oferta_id: {grupos, abriram, reservaram}} da ultima publicacao,
    so de rota que foi divulgada (grupo que recebeu ou link aberto). Vale mesmo depois de a rota ser escolhida.
    So leitura: sem as tabelas (ninguem divulgou ainda) devolve vazio."""
    ids = [int(i) for i in oferta_ids or []]
    if not ids or not all(operacao._tem_tabela(conn, t) for t in
                          ("ofertas_rota", "divulgacao_envios", "divulgacao_visitas", "divulgacao_reservas")):
        return {}
    linhas = conn.execute(
        "SELECT o.rascunho_id, "
        "(SELECT COUNT(*) FROM divulgacao_envios e WHERE e.oferta_id = o.rascunho_id AND e.versao = o.criado_em AND e.situacao = ?), "
        "(SELECT COUNT(*) FROM divulgacao_visitas v WHERE v.oferta_id = o.rascunho_id AND v.versao = o.criado_em), "
        "(SELECT COUNT(*) FROM divulgacao_reservas r WHERE r.oferta_id = o.rascunho_id AND r.versao = o.criado_em) "
        f"FROM ofertas_rota o WHERE o.rascunho_id IN ({','.join('?' * len(ids))})", (ENVIADO, *ids)).fetchall()
    return {l[0]: {"grupos": l[1], "abriram": l[2], "reservaram": l[3]} for l in linhas if l[1] or l[2]}


def previa(conn: sqlite3.Connection, config: dict | None, oferta_id: int, agora: datetime | None = None) -> dict:
    """O que a janela "Divulgar em grupos" mostra: mensagem, link, reserva/fila e o envio por grupo."""
    agora = agora or datetime.now()
    _garantir(conn)
    o = _oferta(conn, oferta_id)
    if not _aberta(o, agora):
        raise OperacaoInvalida("Só dá pra divulgar rota que está publicada para motoristas e sem motorista escolhido.", 409)
    endereco = link(config, oferta_id)
    if endereco is None:
        raise OperacaoInvalida("Falta api_motorista.secret_key no config: sem ela não há como montar o link da rota.", 500)
    d = _detalhe(conn, config, oferta_id)
    if d is None:
        raise OperacaoInvalida("Não achei a rota desta oferta.", 404)
    envios = {e["grupo_id"]: {"situacao": e["situacao"], "motivo": e["motivo"], "quando": e["enviado_em"] or e["criado_em"]}
              for e in conn.execute("SELECT * FROM divulgacao_envios WHERE oferta_id = ? AND versao = ?", (oferta_id, _versao(o)))}
    viva = _viva(conn, o, agora)
    abriram = conn.execute("SELECT COUNT(*) FROM divulgacao_visitas WHERE oferta_id = ? AND versao = ?", (oferta_id, _versao(o))).fetchone()[0]
    reservaram = conn.execute("SELECT COUNT(*) FROM divulgacao_reservas WHERE oferta_id = ? AND versao = ?", (oferta_id, _versao(o))).fetchone()[0]
    return {"texto": texto_grupo(d, endereco), "link": endereco, "envios": envios, "fila": len(_fila(conn, o)),
            "abriram": abriram, "reservaram": reservaram,
            "reserva": None if viva is None else {
                "status": viva["status"], "origem": viva["origem"], "nome": viva["nome"], "cadastro_id": viva["cadastro_id"],
                "ate": viva["expira_em"][11:16] if viva["expira_em"] else None}}


def pedir_envio(conn: sqlite3.Connection, config: dict | None, oferta_id: int, grupo_ids: list, usuario: str,
                agora: datetime | None = None) -> dict:
    """Poe a rota na fila de envio de cada grupo marcado. So grupo que a equipe marcou como de motoristas;
    grupo que ja recebeu esta publicacao nao recebe de novo. O timer envia, um por vez."""
    agora = agora or datetime.now()
    p = previa(conn, config, oferta_id, agora)
    o = _oferta(conn, oferta_id)
    if carro_escolhido(conn, oferta_id) is None:
        raise OperacaoInvalida("Escolha o carro da divulgação antes de enviar aos grupos.", 400)
    conhecidos = {r["grupo_id"]: r["nome"] for r in conn.execute("SELECT grupo_id, nome FROM divulgacao_grupos WHERE ativo = 1")}
    stats = {"na_fila": 0, "ja_recebeu": 0, "fora_da_lista": 0}
    for gid in dict.fromkeys(str(g) for g in grupo_ids or []):
        if gid not in conhecidos:
            stats["fora_da_lista"] += 1
            continue
        ja = p["envios"].get(gid)
        if ja and ja["situacao"] in (ENVIADO, PENDENTE):
            stats["ja_recebeu" if ja["situacao"] == ENVIADO else "na_fila"] += 1
            continue
        conn.execute("INSERT INTO divulgacao_envios (oferta_id, versao, grupo_id, grupo_nome, texto, pedido_por, criado_em) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(oferta_id, versao, grupo_id) DO UPDATE SET situacao = 'PENDENTE', "
                     "motivo = NULL, tentativas = 0, texto = excluded.texto, pedido_por = excluded.pedido_por, criado_em = excluded.criado_em",
                     (oferta_id, _versao(o), gid, conhecidos[gid], p["texto"], usuario, agora.strftime(_FMT)))
        stats["na_fila"] += 1
    conn.commit()
    return stats


def _motivo_do_canal(conn: sqlite3.Connection, assinatura: str) -> str:
    try:
        linha = conn.execute("SELECT motivo FROM notificacoes_whatsapp WHERE assinatura = ? ORDER BY id DESC LIMIT 1", (assinatura,)).fetchone()
    except sqlite3.OperationalError:
        linha = None
    return (linha[0] if linha and linha[0] else "o canal de WhatsApp não enviou")


def enviar_pendentes(conn: sqlite3.Connection, config: dict | None, modo_teste: bool = False, despachar=None,
                     agora: datetime | None = None) -> int:
    """Manda a mensagem aos grupos que estao na fila (ate MAX_GRUPOS_RODADA por rodada). Devolve quantos sairam."""
    if despachar is None:
        from notificar_whatsapp import despachar
    enviados = 0
    for e in conn.execute("SELECT * FROM divulgacao_envios WHERE situacao = ? ORDER BY id LIMIT ?", (PENDENTE, MAX_GRUPOS_RODADA)).fetchall():
        o = _oferta(conn, e["oferta_id"])
        if modo_teste:
            print(f"[modo teste] divulgacao da oferta {e['oferta_id']} pro grupo {e['grupo_nome']!r}:\n{e['texto']}\n")
            continue
        if not _aberta(o, agora or datetime.now()) or _versao(o) != e["versao"]:
            conn.execute("UPDATE divulgacao_envios SET situacao = ?, motivo = ? WHERE id = ?",
                         (NAO_ENVIADO, "a rota deixou de estar em oferta antes do envio", e["id"]))
            conn.commit()
            continue
        assinatura = f"divulgacao:{e['oferta_id']}:{e['versao']}:{e['grupo_id']}"
        situacao = despachar(config, ORIGEM_WHATSAPP, "rota_divulgada", e["texto"], assinatura, grupo_id=e["grupo_id"])
        if situacao == "enviado":
            conn.execute("UPDATE divulgacao_envios SET situacao = ?, motivo = NULL, enviado_em = ? WHERE id = ?", (ENVIADO, banco.agora(), e["id"]))
            enviados += 1
        elif situacao == "falhou":
            tentativas = e["tentativas"] + 1
            if tentativas >= MAX_TENTATIVAS_GRUPO:
                conn.execute("UPDATE divulgacao_envios SET situacao = ?, motivo = ?, tentativas = ? WHERE id = ?",
                             (FALHOU, f"o WhatsApp recusou o envio {tentativas} vezes", tentativas, e["id"]))
            else:
                conn.execute("UPDATE divulgacao_envios SET tentativas = ? WHERE id = ?", (tentativas, e["id"]))
        else:
            motivo = "WhatsApp das notificações desligado" if situacao == "desligado" else _motivo_do_canal(conn, assinatura)
            conn.execute("UPDATE divulgacao_envios SET situacao = ?, motivo = ? WHERE id = ?", (NAO_ENVIADO, motivo, e["id"]))
        conn.commit()
        logger.info("divulgacao: oferta %s -> grupo %s: %s", e["oferta_id"], e["grupo_nome"], situacao)
    return enviados


# ── Rodada do timer ───────────────────────────────────────────────────────────

def avisar_chamados(conn: sqlite3.Connection, config: dict | None, enviar=None, agora: datetime | None = None) -> int:
    """WhatsApp pro motorista da fila que ganhou a reserva. Os 5 minutos contam do aviso que saiu.
    Uma tentativa: sem aviso (canal desligado, teto, falha) a reserva segue valendo pra quem esta com a pagina aberta."""
    if enviar is None:
        from notificar_whatsapp import avisar_motorista_oferta as enviar
    avisados = 0
    for f in conn.execute("SELECT * FROM divulgacao_fila WHERE status = ? AND aviso IS NULL ORDER BY id", (CHAMADO,)).fetchall():
        o = _oferta(conn, f["oferta_id"])
        momento = agora or datetime.now()
        viva = _viva(conn, o, momento) if _aberta(o, momento) and _versao(o) == f["versao"] else None
        endereco = link(config, f["oferta_id"])
        d = _detalhe(conn, config, f["oferta_id"]) if viva is not None and endereco else None
        if viva is None or viva["chave"] != f["chave"] or d is None:
            conn.execute("UPDATE divulgacao_fila SET aviso = ? WHERE id = ?", ("sem_reserva", f["id"]))
            conn.commit()
            continue
        conn.commit()            # o envio espera o intervalo do gateway: nada de transacao aberta
        situacao = enviar(f["oferta_id"], 0, f["telefone"], texto_vez(d, f"{endereco}?k={f['chave']}"), config,
                          assinatura=f"divulgacao_fila:{f['id']}")
        conn.execute("UPDATE divulgacao_fila SET aviso = ? WHERE id = ?", (situacao, f["id"]))
        if situacao == "enviado":
            fim = ((agora or datetime.now()) + timedelta(minutes=RESERVA_FILA_MIN)).strftime(_FMT)
            conn.execute("UPDATE divulgacao_reservas SET expira_em = ? WHERE id = ? AND status = ?", (fim, viva["id"], ATIVA))
            avisados += 1
        conn.commit()
        logger.info("divulgacao: fila %s (oferta %s) avisada: %s", f["id"], f["oferta_id"], situacao)
    return avisados


def _texto_equipe(reserva, oferta) -> str:
    return (f"Rota de {_dia(str(oferta['data_alvo']))} guardada para cadastro novo: {reserva['nome'] or 'sem nome'} "
            f"(cadastro {reserva['cadastro_id']}). A rota vai pra ele quando o cadastro for liberado. "
            "Para soltar antes: Divulgar em grupos, no card da rota.")


def acompanhar_cadastros(conn: sqlite3.Connection, config: dict | None, marketplace=None, avisar_equipe=None,
                         agora: datetime | None = None) -> int:
    """Rota guardada pra cadastro novo: confirma quando o motorista ganha login com agente; solta quando o
    cadastro e recusado/refeito ou a oferta fecha. Cadastro enviado deixa de ter prazo e a equipe e avisada."""
    from nucleo import auth_motorista, cadastro_motorista
    confirmadas = 0
    for r in conn.execute("SELECT * FROM divulgacao_reservas WHERE status = ? ORDER BY id", (CADASTRO,)).fetchall():
        momento = agora or datetime.now()
        o = _oferta(conn, r["oferta_id"])
        if not _aberta(o, momento) or _versao(o) != r["versao"]:
            _encerrar(conn, r["id"], ENCERRADA, "a rota deixou de estar em oferta", momento)
            conn.commit()
            continue
        c = conn.execute("SELECT * FROM motoristas_cadastros WHERE id = ?", (r["cadastro_id"],)).fetchone()
        if c is None or c["status"] in (cadastro_motorista.STATUS_RECUSADO, cadastro_motorista.STATUS_SUBSTITUIDO):
            _encerrar(conn, r["id"], LIBERADA, "o cadastro foi recusado ou refeito", momento)
            conn.commit()
            continue
        if c["enviado_em"] and r["expira_em"] is not None:
            conn.execute("UPDATE divulgacao_reservas SET expira_em = NULL WHERE id = ?", (r["id"],))
            conn.commit()
        if c["enviado_em"] and not r["avisado_equipe_em"]:
            if avisar_equipe is None:
                from notificar_whatsapp import despachar as avisar_equipe
            avisar_equipe(config, "cadastro_motorista", "rota_guardada", _texto_equipe(r, o), f"rota_guardada:{r['id']}")
            conn.execute("UPDATE divulgacao_reservas SET avisado_equipe_em = ? WHERE id = ?", (banco.agora(), r["id"]))
            conn.commit()
        m = auth_motorista.buscar_motorista(conn, c["cpf"])
        if not (m and m.get("ativo") and m.get("agent_id")):
            continue
        try:
            confirmar(conn, r["oferta_id"], r["chave"], m["agent_id"], marketplace, agora)
            confirmadas += 1
        except OperacaoInvalida as e:
            logger.warning("divulgacao: rota guardada (reserva %s) nao foi pro cadastro %s: %s", r["id"], r["cadastro_id"], e.mensagem)
    return confirmadas


def rodar(conn: sqlite3.Connection, config: dict | None, agora: datetime | None = None, modo_teste: bool = False,
          despachar=None, enviar=None, marketplace=None, avisar_equipe=None) -> dict:
    stats = {"fila": 0, "avisados": 0, "cadastros": 0, "grupos": 0}
    if not ligada(config) and not modo_teste:
        return stats
    _garantir(conn)
    if modo_teste:               # so mostra o que sairia; nao anda fila nem grava
        enviar_pendentes(conn, config, modo_teste=True)
        for f in conn.execute("SELECT oferta_id, COUNT(*) n FROM divulgacao_fila WHERE status = ? GROUP BY oferta_id", (ESPERANDO,)):
            print(f"[modo teste] oferta {f['oferta_id']}: {f['n']} na fila")
        return stats
    momento = agora or datetime.now()
    for (oferta_id,) in conn.execute("SELECT DISTINCT oferta_id FROM divulgacao_fila WHERE status = ?", (ESPERANDO,)).fetchall():
        o = _oferta(conn, oferta_id)
        with _trava(conn):
            if not _aberta(o, momento):
                conn.execute("UPDATE divulgacao_fila SET status = ? WHERE oferta_id = ? AND status = ?", (ENCERRADA, oferta_id, ESPERANDO))
            else:
                conn.execute("UPDATE divulgacao_fila SET status = ? WHERE oferta_id = ? AND status = ? AND versao != ?",
                             (ENCERRADA, oferta_id, ESPERANDO, _versao(o)))
                _avancar(conn, o, momento)
    stats["avisados"] = avisar_chamados(conn, config, enviar, agora)
    stats["fila"] = conn.execute("SELECT COUNT(*) FROM divulgacao_fila WHERE status = ?", (ESPERANDO,)).fetchone()[0]
    stats["cadastros"] = acompanhar_cadastros(conn, config, marketplace, avisar_equipe, agora)
    stats["grupos"] = enviar_pendentes(conn, config, despachar=despachar, agora=agora)
    return stats


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Divulgacao de rota em grupos: fila da reserva, cadastro novo e envio aos grupos.")
    parser.add_argument("--modo-teste", action="store_true", help="mostra o que seria enviado; nao envia nem grava")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    from nucleo import ponte_vuupt
    from nucleo.marketplace_remoto import ClienteMarketplace
    config = ponte_vuupt._config_projeto()
    conn = banco.conectar()
    try:
        stats = rodar(conn, config, modo_teste=args.modo_teste, marketplace=ClienteMarketplace.do_config(config))
        if any(v for k, v in stats.items() if k != "fila"):
            logger.info("Divulgacao de rotas: %s", stats)
        # mesmo timer: aviso a equipe de rota pega e comunicado de rota confirmada (nao depende da chave da divulgacao)
        from nucleo import escolha_oferta
        escolhas = escolha_oferta.rodar(conn, config, modo_teste=args.modo_teste)
        if any(escolhas.values()):
            logger.info("Escolhas de oferta: %s", escolhas)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""
ouvidos_whatsapp.py

Ouvidos do assistente de WhatsApp (Hugo, 25/12/2026): quais grupos sao lidos, cursor
por grupo, mensagem do gateway normalizada, telefone de quem mandou e o registro do que
foi tratado. NAO usa IA e NAO envia nada. So grupo vinculado e lido; o texto da mensagem
so e gravado quando quem chama pede (guardar_texto). Transacoes curtas; a rede (gateway,
sempre injetavel) fica fora de transacao.

Config (secao assistente_whatsapp): grupos_piloto (vazio = todos os vinculados em que o envio e
real, ver notificar_whatsapp.envio_real_no_grupo), grupos_sombra (o que se le sem envio real;
vazio = nenhum), tratativas.grupo_id e numeros_equipe.
"""
import json
import logging
import re
from datetime import datetime, timedelta

import integracao_openwa
import notificar_whatsapp
from nucleo import atualizacao_motorista as atu, banco, espera_cliente as ec
from nucleo import grupos_embarcadores as ge, grupos_motoristas as gm

logger = logging.getLogger("nucleo.ouvidos_whatsapp")

JANELA_MAX_MIN = 15
MIN_ESPERA_LID = 2
_MIN_APOS_ENCERRAR = 30

_DDL = """
CREATE TABLE IF NOT EXISTS ouvidos_cursor (
    grupo_id TEXT PRIMARY KEY,
    ate      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ouvidos_mensagens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    wa_id      TEXT UNIQUE NOT NULL,
    grupo_id   TEXT NOT NULL,
    papel      TEXT NOT NULL,
    de         TEXT,
    nome       TEXT,
    texto      TEXT,
    quando     TEXT NOT NULL,
    tratamento TEXT,
    motivo     TEXT,
    espera_id  INTEGER,
    criado_em  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ouvidos_perguntas (
    grupo_id      TEXT PRIMARY KEY,
    agent_id      INTEGER,
    rota_id       INTEGER,
    paradas       TEXT NOT NULL,
    motivo        TEXT NOT NULL,
    pergunta      TEXT,
    perguntado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ouvidos_contatos (
    lid           TEXT PRIMARY KEY,
    telefone      TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
)
"""


def garantir_tabelas(conn) -> None:
    """So comita quando nao ha transacao aberta por quem chamou."""
    em_transacao = conn.in_transaction
    for comando in _DDL.split(";"):
        conn.execute(comando)
    if not em_transacao:
        conn.commit()


# ── Mensagem e remetente ───────────────────────────────────────────────────────

def _digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def normalizar(bruta: dict, grupo_id: str) -> dict | None:
    """Item do gateway no formato do assistente; None sem id ou sem data. `de` so sai
    preenchido para autor '@c.us' (o '@lid' e resolvido na leitura)."""
    wa_id = bruta.get("waMessageId") or bruta.get("id")
    segundos = bruta.get("timestamp")
    if not wa_id or not isinstance(segundos, (int, float)):
        return None
    autor = str(bruta.get("author") or "")
    texto = str(bruta.get("body") or "")
    if bruta.get("type") == "text" and texto:
        tipo = "texto"
    elif (bruta.get("type") in ("voice", "ptt", "audio")
          or str(bruta.get("mediaMimetype") or "").startswith("audio/")):
        tipo = "audio"
    elif bruta.get("type") == "image" or str(bruta.get("mediaMimetype") or "").startswith("image/"):
        tipo = "foto"
    else:
        tipo = "outro"
    citada = (bruta.get("metadata") or {}).get("quotedMessage") or {}
    return {"wa_id": str(wa_id), "grupo_id": grupo_id, "autor": autor,
            "de": _digitos(autor.split("@")[0]) if autor.endswith("@c.us") else "",
            "nome": str(bruta.get("chatName") or ""), "texto": texto, "tipo": tipo,
            "quando": datetime.fromtimestamp(segundos), "citada": str(citada.get("body") or ""),
            "citada_id": str(citada.get("id") or ""), "propria": bruta.get("direction") == "outgoing"}


def telefone_do_autor(conn, cfg_openwa: dict, autor: str, *,
                      resolver=integracao_openwa.telefone_do_lid) -> str:
    """Digitos do telefone de quem mandou, ou "". '@lid' usa o cache ouvidos_contatos;
    falha do gateway nao vai pro cache (tenta de novo na proxima).
    Comita; nao chamar com transacao aberta."""
    autor = str(autor or "")
    if autor.endswith("@c.us"):
        return _digitos(autor.split("@")[0])
    if not autor.endswith("@lid"):
        return ""
    garantir_tabelas(conn)
    guardado = conn.execute("SELECT telefone FROM ouvidos_contatos WHERE lid = ?", (autor,)).fetchone()
    if guardado:
        return guardado["telefone"]
    telefone = _digitos(resolver(cfg_openwa, autor))
    if telefone:
        conn.execute("INSERT OR REPLACE INTO ouvidos_contatos (lid, telefone, atualizado_em) VALUES (?,?,?)",
                     (autor, telefone, banco.agora()))
        conn.commit()
    return telefone


def _ddd_e_8(numero) -> str:
    """DDD + 8 ultimos digitos: ignora o DDI 55 e o nono digito."""
    d = _digitos(numero)
    if len(d) in (12, 13) and d.startswith("55"):
        d = d[2:]
    return d[:2] + d[-8:] if len(d) in (10, 11) else d


def _config(config) -> dict:
    return (config or {}).get("assistente_whatsapp") or {}


def equipe(config: dict) -> set[str]:
    return {d for d in (_digitos(n) for n in _config(config).get("numeros_equipe") or []) if d}


def eh_da_equipe(de: str, config: dict) -> bool:
    alvo = _ddd_e_8(de)
    return bool(alvo) and alvo in {_ddd_e_8(n) for n in equipe(config)}


def eh_do_motorista(de: str, grupo: dict) -> bool:
    """`grupo` e um item de grupos_de_motoristas ou de grupos_lidos (telefones ja em DDD + 8 digitos)."""
    return bool(de) and _ddd_e_8(de) in grupo["telefones"]


# ── Grupos que sao lidos ───────────────────────────────────────────────────────

def _no_piloto(config, grupos: list[dict]) -> list[dict]:
    """So le onde responde de verdade: grupo cujo aviso iria pro numero de teste fica de fora."""
    piloto = notificar_whatsapp.grupos_piloto(config)
    return [g for g in grupos if (not piloto or g["grupo_id"] in piloto)
            and notificar_whatsapp.envio_real_no_grupo(config, g["grupo_id"])]


def grupos_de_motoristas(conn, config: dict, agora: datetime) -> list[dict]:
    """Um item por grupo vinculado cujo motorista esta com rota EM_ROTA hoje, no fluxo da
    espera no cliente e com cadastro ativo no app."""
    pessoas = {p["principal_id"]: p for p in atu.pessoas(conn)}
    saida: dict[str, dict] = {}
    for pid, vinculo in sorted(gm._vinculos(conn).items()):
        pessoa = pessoas.get(pid)
        if not pessoa or not pessoa["agent_ids"]:
            continue
        marcas = ",".join("?" * len(pessoa["agent_ids"]))
        rota = conn.execute(
            f"SELECT id, agent_id FROM nucleo_rotas WHERE agent_id IN ({marcas}) AND data_rota = ? "
            "AND status = ? ORDER BY id DESC LIMIT 1",
            (*pessoa["agent_ids"], agora.date().isoformat(), banco.ROTA_EM_ROTA)).fetchone()
        if not rota or not ec.fluxo_ligado(config, rota["agent_id"]):
            continue
        motorista = conn.execute("SELECT cpf, nome, agent_id FROM motoristas WHERE agent_id = ? AND ativo = 1 "
                                 "ORDER BY cpf LIMIT 1", (rota["agent_id"],)).fetchone()
        if not motorista:
            continue
        if vinculo["grupo_id"] in saida:
            logger.warning("Grupo %s vinculado a mais de um motorista em rota: so o primeiro e lido",
                           vinculo["grupo_id"])
            continue
        saida[vinculo["grupo_id"]] = {
            "grupo_id": vinculo["grupo_id"], "grupo_nome": vinculo["grupo_nome"], "agent_id": rota["agent_id"],
            "rota_id": rota["id"], "telefones": {_ddd_e_8(t) for t in gm._chaves_telefone(pessoa)},
            "motorista": dict(motorista)}
    return _no_piloto(config, list(saida.values()))


def grupos_de_embarcadores(conn, config: dict, agora: datetime) -> list[dict]:
    """Um item por grupo vinculado com acionamento nao encerrado ou encerrado ha menos de
    30 min. Grupo de varios remetentes (grupo economico) junta as esperas de todos.
    Comita; nao chamar com transacao aberta."""
    ge.garantir_tabela(conn)
    ec.garantir_tabelas(conn)
    linhas = conn.execute(
        "SELECT e.id, g.grupo_id, g.grupo_nome FROM esperas_cliente e "
        "JOIN embarcadores_grupos_whatsapp g ON g.sender_id = e.sender_id "
        "WHERE e.estado != 'ENCERRADA' OR e.encerrada_em > ? ORDER BY g.grupo_id, e.id",
        (ec._txt(agora - timedelta(minutes=_MIN_APOS_ENCERRAR)),)).fetchall()
    saida: dict[str, dict] = {}
    for r in linhas:
        grupo = saida.setdefault(r["grupo_id"], {"grupo_id": r["grupo_id"], "grupo_nome": r["grupo_nome"],
                                                 "esperas": []})
        grupo["esperas"].append(ec.detalhe(conn, r["id"]))
    return _no_piloto(config, list(saida.values()))


def grupos_lidos(conn, config: dict, agora: datetime, envio_real: bool) -> list[dict]:
    """Todos os grupos vinculados (motorista com cadastro ativo no app, com ou sem rota; embarcador
    com ou sem acionamento) e o Tratativas. Sem envio_real so os de grupos_sombra (vazio = nenhum);
    com envio_real vale o filtro do piloto, menos para o Tratativas, que entra sempre (a resposta da
    equipe precisa ser lida). Comita; nao chamar com transacao aberta."""
    ge.garantir_tabela(conn)
    saida: dict[str, dict] = {}

    def incluir(grupo_id, grupo_nome, papel, **extra):
        if grupo_id in saida:
            logger.warning("Grupo %s: de %s e de %s, lido so como o primeiro", grupo_id,
                           saida[grupo_id]["papel"], papel)
            return
        saida[grupo_id] = {"grupo_id": grupo_id, "grupo_nome": grupo_nome, "papel": papel, "agent_ids": [],
                           "telefones": set(), "motorista": None, "sender_ids": [], **extra}

    pessoas = {p["principal_id"]: p for p in atu.pessoas(conn)}
    for pid, vinculo in sorted(gm._vinculos(conn).items()):
        pessoa = pessoas.get(pid)
        if not pessoa or not pessoa["agent_ids"]:
            continue
        if pessoa["cpf"]:   # dupla no mesmo agente: o cadastro e o da pessoa, nao o do agente
            filtro, valores = "cpf = ?", [pessoa["cpf"]]
        else:
            filtro, valores = f"agent_id IN ({','.join('?' * len(pessoa['agent_ids']))})", pessoa["agent_ids"]
        motorista = conn.execute(f"SELECT cpf, nome, agent_id FROM motoristas WHERE {filtro} AND ativo = 1 "
                                 "ORDER BY cpf LIMIT 1", valores).fetchone()
        if motorista:
            incluir(vinculo["grupo_id"], vinculo["grupo_nome"], "MOTORISTA", agent_ids=pessoa["agent_ids"],
                    telefones={_ddd_e_8(t) for t in gm._chaves_telefone(pessoa)}, motorista=dict(motorista))

    embarcadores: dict[str, dict] = {}   # grupo economico: varios remetentes no mesmo grupo
    for r in conn.execute("SELECT sender_id, grupo_id, grupo_nome FROM embarcadores_grupos_whatsapp "
                          "ORDER BY grupo_id, sender_id"):
        grupo = embarcadores.setdefault(r["grupo_id"], {"grupo_nome": r["grupo_nome"], "sender_ids": []})
        grupo["sender_ids"].append(r["sender_id"])
    for grupo_id, grupo in embarcadores.items():
        incluir(grupo_id, grupo["grupo_nome"], "EMBARCADOR", sender_ids=grupo["sender_ids"])

    tratativas = str((_config(config).get("tratativas") or {}).get("grupo_id") or "").strip()
    if tratativas:
        incluir(tratativas, "Tratativas", "TRATATIVAS")

    if envio_real:
        fixos = [g for g in saida.values() if g["papel"] == "TRATATIVAS"]
        return _no_piloto(config, [g for g in saida.values() if g["papel"] != "TRATATIVAS"]) + fixos
    sombra = {str(g).strip() for g in _config(config).get("grupos_sombra") or []}
    return [g for g in saida.values() if g["grupo_id"] in sombra]


# ── Quem escreveu ──────────────────────────────────────────────────────────────

def _saiu_do_sistema(conn, wa_id: str) -> bool:
    """O wa_id esta no registro de envio ou num evento de caso com papel ASSISTENTE (fala digitada a mao
    e gravada como EQUIPE nao conta). Tabela ausente = sem registro."""
    for tabela, filtro in (("notificacoes_whatsapp", "id_mensagem = ?"),
                           ("assistente_eventos", "wa_id = ? AND papel = 'ASSISTENTE'")):
        existe = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (tabela,)).fetchone()
        if existe and conn.execute(f"SELECT 1 FROM {tabela} WHERE {filtro}", (wa_id,)).fetchone():
            return True
    return False


def papel_da_mensagem(conn, msg: dict, grupo: dict, config: dict) -> str:
    """Um de casos_whatsapp.PAPEIS; `grupo` e um item de grupos_lidos. Mensagem que saiu da conta do
    gateway e do assistente se o sistema a registrou ou se termina com a assinatura dele (o registro
    pode faltar com a mensagem entregue); senao alguem da equipe digitou a mao."""
    if msg["propria"]:
        do_assistente = ((msg["wa_id"] and _saiu_do_sistema(conn, msg["wa_id"]))
                         or msg["texto"].strip().endswith(ec.ASSINATURA.strip()))
        return "ASSISTENTE" if do_assistente else "EQUIPE"
    if eh_da_equipe(msg["de"], config) or grupo["papel"] == "TRATATIVAS":
        return "EQUIPE"
    if not msg["de"]:
        return "OUTRO"
    if grupo["papel"] == "MOTORISTA":
        return "MOTORISTA" if eh_do_motorista(msg["de"], grupo) else "OUTRO"
    return "EMBARCADOR"


# ── Leitura ────────────────────────────────────────────────────────────────────

def _normalizadas(brutas: list[dict], grupo_id: str) -> list[dict]:
    """Sem repetidas: o gateway pode devolver o mesmo item em duas paginas."""
    por_id = {}
    for bruta in brutas:
        msg = normalizar(bruta, grupo_id)
        if msg:
            por_id.setdefault(msg["wa_id"], msg)
    return list(por_id.values())


def ler_novas(conn, cfg_openwa: dict, grupo_id: str, agora: datetime, *,
              listar=integracao_openwa.listar_mensagens,
              resolver=integracao_openwa.telefone_do_lid) -> list[dict] | None:
    """Mensagens ainda nao tratadas desde o cursor (no maximo JANELA_MAX_MIN atras), da mais
    antiga pra mais nova, inclusive as da propria conta (`propria`). None quando o gateway nao
    respondeu. NAO avanca o cursor: quem consome chama avancar_cursor depois de tratar e registrar.
    Mensagem de fora cujo '@lid' nao foi resolvido segura a leitura (ela e as seguintes voltam na
    proxima rodada) so enquanto tem menos de MIN_ESPERA_LID minutos; depois sai com de=""
    (remetente desconhecido). A `propria` nao consulta o telefone: o papel nao depende dele."""
    garantir_tabelas(conn)
    desde = agora - timedelta(minutes=JANELA_MAX_MIN)
    cursor = conn.execute("SELECT ate FROM ouvidos_cursor WHERE grupo_id = ?", (grupo_id,)).fetchone()
    if cursor:
        desde = max(desde, ec._ler(cursor["ate"]) or desde)
    brutas = listar(cfg_openwa, grupo_id, desde, incluir_enviadas=True)
    if brutas is None:
        return None
    novas = []
    for msg in _normalizadas(brutas, grupo_id):
        if ja_tratada(conn, msg["wa_id"]):
            continue
        if not msg["propria"]:
            msg["de"] = telefone_do_autor(conn, cfg_openwa, msg["autor"], resolver=resolver)
        if not msg["propria"] and not msg["de"] and msg["autor"].endswith("@lid"):
            if agora - msg["quando"] < timedelta(minutes=MIN_ESPERA_LID):
                logger.warning("Grupo %s: remetente @lid sem telefone; leitura para nele ate a proxima rodada",
                               grupo_id)
                break
            logger.warning("Grupo %s: remetente @lid sem telefone; segue como desconhecido", grupo_id)
        novas.append(msg)
    return novas


def avancar_cursor(conn, grupo_id: str, ate: datetime) -> None:
    """Leva o cursor do grupo ate `ate`, nunca pra tras. Comita; nao chamar com transacao aberta."""
    garantir_tabelas(conn)
    conn.execute("INSERT INTO ouvidos_cursor (grupo_id, ate) VALUES (?,?) "
                 "ON CONFLICT(grupo_id) DO UPDATE SET ate = MAX(ate, excluded.ate)", (grupo_id, ec._txt(ate)))
    conn.commit()


def ler_janela(conn, cfg_openwa: dict, grupo_id: str, desde: datetime, *,
               listar=integracao_openwa.listar_mensagens,
               resolver=integracao_openwa.telefone_do_lid) -> list[dict] | None:
    """Contexto para a IA: nao mexe no cursor nem em ouvidos_mensagens. None quando o gateway
    nao respondeu."""
    brutas = listar(cfg_openwa, grupo_id, desde)
    if brutas is None:
        return None
    lidas = _normalizadas(brutas, grupo_id)
    for msg in lidas:
        msg["de"] = telefone_do_autor(conn, cfg_openwa, msg["autor"], resolver=resolver)
    return lidas


# ── Registro do que foi tratado ────────────────────────────────────────────────

def registrar(conn, msg: dict, papel: str, tratamento: str, motivo: str = "",
              espera_id: int | None = None, guardar_texto: bool = False) -> None:
    """Comita; nao chamar com transacao aberta."""
    garantir_tabelas(conn)
    conn.execute(
        "INSERT OR IGNORE INTO ouvidos_mensagens (wa_id, grupo_id, papel, de, nome, texto, quando, tratamento, "
        "motivo, espera_id, criado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (msg["wa_id"], msg["grupo_id"], papel, msg["de"], msg["nome"], msg["texto"] if guardar_texto else None,
         ec._txt(msg["quando"]), tratamento, motivo, espera_id, banco.agora()))
    conn.commit()


def ja_tratada(conn, wa_id: str) -> bool:
    garantir_tabelas(conn)
    return conn.execute("SELECT 1 FROM ouvidos_mensagens WHERE wa_id = ?", (wa_id,)).fetchone() is not None


def resolvido_ate(conn, grupo_id: str) -> str:
    """Quando foi escrita a ultima mensagem do grupo tratada num acionamento ja encerrado, ou "".
    Comita; nao chamar com transacao aberta."""
    garantir_tabelas(conn)
    ec.garantir_tabelas(conn)
    return conn.execute("SELECT MAX(m.quando) FROM ouvidos_mensagens m JOIN esperas_cliente e ON e.id = m.espera_id "
                        "WHERE m.grupo_id = ? AND e.estado = 'ENCERRADA'", (grupo_id,)).fetchone()[0] or ""


# ── Pergunta "qual parada?" pendente ───────────────────────────────────────────

def pergunta_pendente(conn, grupo_id: str) -> dict | None:
    """`paradas` sao os ids na ordem em que foram numerados."""
    garantir_tabelas(conn)
    r = conn.execute("SELECT * FROM ouvidos_perguntas WHERE grupo_id = ?", (grupo_id,)).fetchone()
    if not r:
        return None
    return dict(r, paradas=json.loads(r["paradas"]), perguntado_em=ec._ler(r["perguntado_em"]))


def guardar_pergunta(conn, grupo_id: str, agent_id: int, rota_id: int, parada_ids: list[int], motivo: str,
                     pergunta: str, agora: datetime) -> None:
    """Comita; nao chamar com transacao aberta."""
    garantir_tabelas(conn)
    conn.execute("INSERT OR REPLACE INTO ouvidos_perguntas (grupo_id, agent_id, rota_id, paradas, motivo, pergunta, "
                 "perguntado_em) VALUES (?,?,?,?,?,?,?)",
                 (grupo_id, agent_id, rota_id, json.dumps(parada_ids), motivo, pergunta, ec._txt(agora)))
    conn.commit()


def apagar_pergunta(conn, grupo_id: str) -> None:
    """Comita; nao chamar com transacao aberta."""
    garantir_tabelas(conn)
    conn.execute("DELETE FROM ouvidos_perguntas WHERE grupo_id = ?", (grupo_id,))
    conn.commit()

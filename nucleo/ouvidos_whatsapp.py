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

_DDL = """
CREATE TABLE IF NOT EXISTS ouvidos_cursor (
    grupo_id TEXT PRIMARY KEY,
    ate      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ouvidos_lidos (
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
    """`grupo` e um item de grupos_lidos (telefones ja em DDD + 8 digitos)."""
    return bool(de) and _ddd_e_8(de) in grupo["telefones"]


# ── Grupos que sao lidos ───────────────────────────────────────────────────────

def _no_piloto(config, grupos: list[dict]) -> list[dict]:
    """So le onde responde de verdade: grupo cujo aviso iria pro numero de teste fica de fora."""
    piloto = notificar_whatsapp.grupos_piloto(config)
    return [g for g in grupos if (not piloto or g["grupo_id"] in piloto)
            and notificar_whatsapp.envio_real_no_grupo(config, g["grupo_id"])]


def grupos_lidos(conn, config: dict, agora: datetime, envio_real: bool) -> list[dict]:
    """Todos os grupos vinculados (motorista com cadastro ativo no app, com ou sem rota; embarcador
    com ou sem acionamento) e o Tratativas. Sem envio_real so os de grupos_sombra (vazio = nenhum);
    com envio_real vale o filtro do piloto, menos para o Tratativas, que entra sempre (a resposta da
    equipe precisa ser lida). Comita; nao chamar com transacao aberta."""
    ge.garantir_tabela(conn)
    saida: dict[str, dict] = {}

    def incluir(grupo_id, grupo_nome, papel, **extra):
        if grupo_id in saida:   # sem o id no log: pode trazer o telefone de quem criou o grupo
            primeiro = saida[grupo_id]
            logger.warning("Grupo de %s %s vinculado tambem como %s: lido so como o primeiro", primeiro["papel"],
                           primeiro["agent_ids"] or primeiro["sender_ids"], papel)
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


class LeituraDaSessao:
    """O `listar` de uma rodada. A primeira leitura de cada grupo sai de uma unica leitura da conta
    inteira, feita na primeira chamada: o gateway limita as requisicoes por origem, e uma por grupo a
    cada minuto estoura o limite (que e o mesmo dos envios). A releitura do mesmo grupo na rodada,
    ou um corte anterior ao da leitura da conta, vai ao gateway so por aquele grupo. Leitura da
    conta que falhou falha a primeira leitura de todos os grupos, sem uma requisicao por grupo."""

    def __init__(self, listar_sessao=None, listar_grupo=None):
        self._listar_sessao = listar_sessao or integracao_openwa.listar_mensagens_da_sessao
        self._listar_grupo = listar_grupo or integracao_openwa.listar_mensagens
        self._desde: datetime | None = None
        self._por_chat: dict[str, list[dict]] | None = None
        self._servidos: set[str] = set()
        self._atraso: dict[str, timedelta] = {}

    def atraso(self, chat_id: str) -> timedelta:
        """Quanto o que foi servido por ultimo deste grupo e mais velho que o pedido: a leitura da
        conta e feita uma vez, e a rodada pode levar minutos ate chegar a vez dele."""
        return self._atraso.get(chat_id, timedelta(0))

    def __call__(self, cfg: dict, chat_id: str, desde: datetime, *, incluir_enviadas: bool = False,
                 **opcoes) -> list[dict] | None:
        if self._desde is None:
            self._desde = desde
            brutas = self._listar_sessao(cfg, desde, incluir_enviadas=True)
            if brutas is not None:
                self._por_chat = {}
                for bruta in brutas:
                    self._por_chat.setdefault(str(bruta.get("chatId") or ""), []).append(bruta)
        if chat_id in self._servidos or desde < self._desde:
            self._atraso.pop(chat_id, None)
            return self._listar_grupo(cfg, chat_id, desde, incluir_enviadas=incluir_enviadas, **opcoes)
        self._servidos.add(chat_id)
        self._atraso[chat_id] = desde - self._desde
        if self._por_chat is None:
            return None
        corte = desde.timestamp()
        return [m for m in self._por_chat.get(chat_id, [])
                if m["timestamp"] >= corte and (incluir_enviadas or m.get("direction") != "outgoing")]


def atraso_da_leitura(listar, grupo_id: str) -> timedelta:
    """Para marcar_lido: o grupo so foi lido ate a hora da leitura que o serviu."""
    return listar.atraso(grupo_id) if isinstance(listar, LeituraDaSessao) else timedelta(0)


def ler_novas(conn, cfg_openwa: dict, grupo_id: str, agora: datetime, *,
              listar=integracao_openwa.listar_mensagens,
              resolver=integracao_openwa.telefone_do_lid, retidas: list | None = None) -> list[dict] | None:
    """Mensagens ainda nao tratadas dos ultimos JANELA_MAX_MIN minutos, da mais antiga pra mais
    nova, inclusive as da propria conta (`propria`). Le sempre a janela inteira, e nao so do cursor
    em diante: a mensagem que chega ao gateway com atraso tem hora anterior a de outra ja tratada;
    as repetidas saem por ja_tratada. None quando o gateway nao respondeu. NAO avanca o cursor: quem
    consome chama avancar_cursor depois de tratar e registrar.
    Mensagem de fora cujo '@lid' nao foi resolvido segura a leitura (ela e as seguintes voltam na
    proxima rodada) so enquanto tem menos de MIN_ESPERA_LID minutos; depois sai com de=""
    (remetente desconhecido). A hora da que segurou a leitura entra em `retidas`, quando dada.
    A `propria` nao consulta o telefone: o papel nao depende dele."""
    garantir_tabelas(conn)
    brutas = listar(cfg_openwa, grupo_id, agora - timedelta(minutes=JANELA_MAX_MIN), incluir_enviadas=True)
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
                if retidas is not None:
                    retidas.append(msg["quando"])
                break
            logger.warning("Grupo %s: remetente @lid sem telefone; segue como desconhecido", grupo_id)
        novas.append(msg)
    return novas


def avancar_cursor(conn, grupo_id: str, ate: datetime, *, comitar: bool = True) -> None:
    """Leva o cursor do grupo ate `ate`, nunca pra tras. Comita (nao chamar com transacao aberta), menos com
    `comitar` False."""
    garantir_tabelas(conn)
    conn.execute("INSERT INTO ouvidos_cursor (grupo_id, ate) VALUES (?,?) "
                 "ON CONFLICT(grupo_id) DO UPDATE SET ate = MAX(ate, excluded.ate)", (grupo_id, ec._txt(ate)))
    if comitar:
        conn.commit()


def lido_ate(conn, grupo_id: str) -> datetime | None:
    """Ate quando tudo o que se escreveu no grupo foi lido, ou None se nunca. O cursor nao serve: so anda com
    mensagem."""
    garantir_tabelas(conn)
    linha = conn.execute("SELECT ate FROM ouvidos_lidos WHERE grupo_id = ?", (grupo_id,)).fetchone()
    return ec._ler(linha[0]) if linha else None


def marcar_lido(conn, grupo_id: str, ate: datetime, *, comitar: bool = True) -> None:
    """Comita (nao chamar com transacao aberta), menos com `comitar` False."""
    garantir_tabelas(conn)
    conn.execute("INSERT OR REPLACE INTO ouvidos_lidos (grupo_id, ate) VALUES (?,?)", (grupo_id, ec._txt(ate)))
    if comitar:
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
              espera_id: int | None = None, guardar_texto: bool = False, comitar: bool = True) -> None:
    """Comita (nao chamar com transacao aberta), menos com `comitar` False."""
    garantir_tabelas(conn)
    conn.execute(
        "INSERT OR IGNORE INTO ouvidos_mensagens (wa_id, grupo_id, papel, de, nome, texto, quando, tratamento, "
        "motivo, espera_id, criado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (msg["wa_id"], msg["grupo_id"], papel, msg["de"], msg["nome"], msg["texto"] if guardar_texto else None,
         ec._txt(msg["quando"]), tratamento, motivo, espera_id, banco.agora()))
    if comitar:
        conn.commit()


def ja_tratada(conn, wa_id: str) -> bool:
    garantir_tabelas(conn)
    return conn.execute("SELECT 1 FROM ouvidos_mensagens WHERE wa_id = ?", (wa_id,)).fetchone() is not None

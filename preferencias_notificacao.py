# -*- coding: utf-8 -*-
"""
preferencias_notificacao.py

Preferencias de notificacao por embarcador (pedido do Hugo, 17/09): no
portal do cliente, o botao Notificacoes deixa o proprio embarcador ligar e
desligar cada tipo de e-mail e informar o e-mail em que quer recebe-los.
Spec: DOC_EXECUCAO_CLAUDE_RESUMO_DIARIO_EMBARCADOR.md.

Este modulo e a fonte unica das rotinas que mandam e-mail ao embarcador:
carregar_embarcadores(tipo) devolve o mesmo formato que cada rotina ja
montava na mao ({chave: {"nome", "emails"}}) mais "desligado".

  - E-mail: o campo de notificacoes (tabela preferencias_notificacao); vazio
    cai no interno.email do cadastro. O interno.email continua sendo o do
    cadastro (link de PIN, Cc de transportadora) e so o Hugo altera.
  - Sem linha na tabela = DEFAULTS (tudo ligado, menos o resumo diario).
  - interno.notificar_email = 0 NAO e mais veto (Hugo, 17/09, 2a decisao):
    pros tipos novos de 17/09 (TIPOS_OPT_IN_SE_NOTIFICAR_EMAIL_0) so muda o
    PADRAO de quem nunca salvou nada -- nascem desmarcados, e o embarcador
    liga sozinho no portal (ou o Hugo pelo /equipe). Linha gravada sempre
    vence. Os tipos antigos nunca olharam essa coluna e continuam sem olhar;
    pipeline.py e a triagem de pedidos parados seguem lendo a coluna como
    antes (la ela continua bloqueando).

A tabela fica fora da `interno` de proposito: nao depende de quem reescreve
aquela tabela.
"""
import re
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent / "dados" / "dados.db"

# Ordem = ordem das chaves na tela do portal. grupo: "acompanhamento" (so informa),
# "pedido" (um e-mail por pedido) ou "acao" (o e-mail pede uma decisao do embarcador).
TIPOS = {
    "nfs_em_rota": {
        "grupo": "acompanhamento",
        "rotulo": "Previsão do dia",
        "descricao": "Toda manhã, a lista das notas previstas para entrega no dia.",
        "default": True,
    },
    "faltas_recebimento": {
        "grupo": "acompanhamento",
        "rotulo": "Faltas no recebimento",
        "descricao": "Quando o galpão encerra um recebimento com falta, o que foi anunciado, "
                     "o que chegou e o que faltou em cada item.",
        "default": True,
    },
    "chegada_recebimento": {
        "grupo": "acompanhamento",
        "rotulo": "Chegada do caminhão no galpão",
        "descricao": "Quando o caminhão com a sua carga chega ao galpão e é conferido, "
                     "o relatório de recebimento com fotos e temperatura.",
        "default": True,
    },
    "resumo_diario": {
        "grupo": "acompanhamento",
        "rotulo": "Resumo diário",
        "descricao": "No fim do dia, o status de todas as notas: entregues, com falha e não concluídas.",
        "default": False,
    },
    "pedido_em_rota": {
        "grupo": "pedido",
        "rotulo": "Em rota",
        "descricao": "Um e-mail por pedido quando ele sai do galpão para entrega.",
        "default": False,
    },
    "entrega_concluida": {
        "grupo": "pedido",
        "rotulo": "Entregue, com o canhoto",
        "descricao": "Um e-mail por pedido na entrega, com o canhoto. Se o canhoto precisar de "
                     "validação, ele vai em outro e-mail depois.",
        "default": True,
    },
    "insucesso": {
        "grupo": "acao",
        "rotulo": "Insucesso aguardando retorno",
        "descricao": "Aviso de falha na entrega pedindo a sua decisão (reenviar, devolver...). "
                     "Desligado, a pendência continua aparecendo aqui no portal.",
        "default": True,
    },
    "pedidos_em_espera": {
        "grupo": "acao",
        "rotulo": "Pedidos em espera",
        "descricao": "Cobrança do XML da nota fiscal dos pedidos parados aguardando faturamento.",
        "default": True,
    },
    "agendamento": {
        "grupo": "acao",
        "rotulo": "Agendamento",
        "descricao": "Pedidos que precisam de data e horário de agendamento, ou que foram agendados "
                     "para o dia fixo da região.",
        "default": True,
    },
    # Unico tipo que sai por WhatsApp, nao por e-mail (Hugo, 29/09/2026): so
    # vale com um numero gravado na coluna `whatsapp`. Ligado por padrao pra
    # preencher o numero bastar; a chave serve pra pausar sem apagar o numero.
    "chamado_sem_resposta": {
        "grupo": "whatsapp",
        "rotulo": "Chamado aguardando sua resposta",
        "descricao": "Se a Fresh Log responder um chamado e você não retornar em 10 minutos, avisamos "
                     "neste WhatsApp com o link do chamado. Só em horário de atendimento.",
        "default": True,
    },
}
TIPOS_OPT_IN_SE_NOTIFICAR_EMAIL_0 = ("nfs_em_rota", "entrega_concluida", "resumo_diario",
                                     "faltas_recebimento", "chegada_recebimento")
# Tipos que saem por e-mail: so neles da pra tirar um e-mail do aviso (etiquetas por
# aviso, spec 2026-12-17-emails-por-aviso). Sem linha na tabela de exclusoes = recebe.
TIPOS_EMAIL = tuple(t for t, info in TIPOS.items() if info["grupo"] != "whatsapp")
CHAVES = ("sender_id", "stkkc_id")
MAX_EMAILS = 5

_RE_EMAIL = re.compile(r"[^\s@<>,;]+@[^\s@<>,;]+\.[^\s@<>,;]+")
# 55 + DDD (sem zero) + numero de 8 ou 9 digitos (celular comeca com 9).
_RE_WHATSAPP = re.compile(r"55[1-9]\d(9\d{8}|[2-5]\d{7})")


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def _emails_do_campo(raw) -> list[str]:
    """Mesmo split do interno.email usado no resto do projeto."""
    return [e.strip() for e in re.split(r"[,;\t]+", str(raw or "")) if e.strip() and "@" in e]


def _minusculas_unicas(emails) -> list[str]:
    unicos = []
    for bruto in emails or []:
        email = str(bruto or "").strip().lower()
        if email and email not in unicos:
            unicos.append(email)
    return unicos


def _colunas(conn: sqlite3.Connection) -> set:
    return {r[1] for r in conn.execute("PRAGMA table_info(preferencias_notificacao)")}


def _garantir_tabela(conn: sqlite3.Connection) -> None:
    colunas = ", ".join(f"{tipo} INTEGER NOT NULL DEFAULT {int(info['default'])}" for tipo, info in TIPOS.items())
    conn.execute(
        "CREATE TABLE IF NOT EXISTS preferencias_notificacao ("
        "cnpj_embarcador TEXT PRIMARY KEY, emails TEXT NOT NULL DEFAULT '', whatsapp TEXT NOT NULL DEFAULT '', "
        f"{colunas}, atualizado_em TEXT, atualizado_por TEXT)"
    )
    if "whatsapp" not in _colunas(conn):
        conn.execute("ALTER TABLE preferencias_notificacao ADD COLUMN whatsapp TEXT NOT NULL DEFAULT ''")
    # CREATE TABLE IF NOT EXISTS nao mexe em tabela que ja existe: tipo novo
    # em TIPOS precisa do ALTER TABLE, senao o banco que ja rodou (a VPS)
    # estoura "no such column" no primeiro SELECT depois do deploy. A coluna
    # nasce com o default do tipo, que e exatamente o que quem nunca salvou
    # preferencia deveria ter.
    existentes = _colunas(conn)
    for tipo, info in TIPOS.items():
        if tipo not in existentes:
            conn.execute(f"ALTER TABLE preferencias_notificacao ADD COLUMN {tipo} "
                         f"INTEGER NOT NULL DEFAULT {int(info['default'])}")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS preferencias_notificacao_exclusoes ("
        "cnpj_embarcador TEXT, email TEXT, tipo TEXT, PRIMARY KEY (cnpj_embarcador, email, tipo))"
    )


def _tabela_existe(conn: sqlite3.Connection, nome: str = "preferencias_notificacao") -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nome,)
    ).fetchone() is not None


def _exclusoes_validas(conn: sqlite3.Connection, cnpj: str, em_uso: list[str]) -> dict:
    """{tipo: [email]} gravadas pro embarcador, na ordem da lista em uso. Apaga as
    orfas (e-mail fora da lista em uso ou tipo que nao e de e-mail), sem commit."""
    linhas = conn.execute(
        "SELECT email, tipo FROM preferencias_notificacao_exclusoes WHERE cnpj_embarcador = ?", (cnpj,)
    ).fetchall()
    validas = {}
    for email, tipo in linhas:
        if email in em_uso and tipo in TIPOS_EMAIL:
            validas.setdefault(tipo, set()).add(email)
        else:
            conn.execute("DELETE FROM preferencias_notificacao_exclusoes "
                         "WHERE cnpj_embarcador = ? AND email = ? AND tipo = ?", (cnpj, email, tipo))
    return {t: [e for e in em_uso if e in validas[t]] for t in TIPOS_EMAIL if t in validas}


def _validar_exclusoes(exclusoes, em_uso: list[str]) -> dict:
    """Forma e conteudo do que veio da tela. ValueError com mensagem pronta."""
    if not isinstance(exclusoes, dict):
        raise ValueError("Dados inválidos.")
    limpas = {}
    for tipo, emails in exclusoes.items():
        if tipo not in TIPOS_EMAIL:
            raise ValueError(f"Tipo de notificação desconhecido: {str(tipo)[:40]}.")
        if not isinstance(emails, list) or not all(isinstance(e, str) for e in emails):
            raise ValueError("Dados inválidos.")
        tirados = _minusculas_unicas(emails)
        for email in tirados:
            if email not in em_uso:
                raise ValueError(f"O e-mail {email[:80]} não está na lista de e-mails.")
        if tirados:
            limpas[tipo] = [e for e in em_uso if e in tirados]
    return limpas


def _validar_emails(emails) -> list[str]:
    limpos = []
    for bruto in emails or []:
        email = str(bruto or "").strip().lower()
        if not email:
            continue
        if len(email) > 254 or not _RE_EMAIL.fullmatch(email):
            raise ValueError(f"E-mail inválido: {str(bruto).strip()[:80]!r}. Informe um endereço por linha.")
        if email not in limpos:
            limpos.append(email)
    if len(limpos) > MAX_EMAILS:
        raise ValueError(f"Informe no máximo {MAX_EMAILS} e-mails.")
    return limpos


def normalizar_whatsapp(valor) -> str:
    """Celular/fixo brasileiro com DDD -> '55DDDNUMERO' (12 ou 13 digitos).
    Aceita com ou sem pontuacao, com ou sem +55. Vazio -> ''. Invalido ->
    ValueError com mensagem pronta pra tela."""
    if not str(valor or "").strip():
        return ""
    digitos = _so_digitos(valor)
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    if not _RE_WHATSAPP.fullmatch(digitos):
        raise ValueError("Informe o celular com DDD, ex.: (11) 99999-0000.")
    return digitos


def _default_do_tipo(tipo: str, notificar_email) -> bool:
    """Padrao de quem nunca salvou preferencia. notificar_email = 0 na
    `interno` faz os tipos novos nascerem desmarcados (NULL conta como 1,
    que e o default da coluna)."""
    if tipo in TIPOS_OPT_IN_SE_NOTIFICAR_EMAIL_0 and notificar_email is not None and not notificar_email:
        return False
    return TIPOS[tipo]["default"]


def _linha_interno(conn: sqlite3.Connection, cnpj) -> tuple:
    row = conn.execute(
        "SELECT cnpj_embarcador, email, notificar_email FROM interno WHERE cnpj_embarcador = ?",
        (_so_digitos(cnpj),)
    ).fetchone()
    if not row:
        raise ValueError("Embarcador não encontrado no cadastro.")
    return row[0], row[1], row[2]


def ler(conn: sqlite3.Connection, cnpj) -> dict:
    """Preferencias do embarcador pra tela do portal. Sem linha gravada,
    devolve os defaults."""
    cnpj_cadastro, email_cadastro, notificar_email = _linha_interno(conn, cnpj)
    _garantir_tabela(conn)
    colunas = ", ".join(TIPOS)
    row = conn.execute(
        f"SELECT emails, atualizado_em, atualizado_por, whatsapp, {colunas} FROM preferencias_notificacao "
        "WHERE cnpj_embarcador = ?", (cnpj_cadastro,)
    ).fetchone()
    tipos = {tipo: _default_do_tipo(tipo, notificar_email) for tipo in TIPOS}
    if row:
        tipos = {tipo: bool(row[4 + i]) for i, tipo in enumerate(TIPOS)}
    emails = _emails_do_campo(row[0]) if row else []
    em_uso = _minusculas_unicas(emails or _emails_do_campo(email_cadastro))
    exclusoes = _exclusoes_validas(conn, cnpj_cadastro, em_uso)
    conn.commit()  # orfas apagadas
    return {
        "cnpj": cnpj_cadastro,
        "emails": emails,
        "emails_cadastro": _emails_do_campo(email_cadastro),
        "emails_em_uso": em_uso,
        "exclusoes": exclusoes,
        "whatsapp": (row[3] or "") if row else "",
        "tipos": tipos,
        "atualizado_em": row[1] if row else None,
        "atualizado_por": row[2] if row else None,
    }


def salvar(conn: sqlite3.Connection, cnpj, emails, flags: dict, por: str, whatsapp=None,
           exclusoes=None) -> dict:
    """Valida e grava (upsert). `flags` pode ser parcial: tipo nao informado
    mantem o que ja estava; `whatsapp` None mantem, '' apaga; `exclusoes`
    ({tipo: [email]}) None mantem as atuais (menos as de e-mail que saiu da
    lista), dict substitui todas. Aviso ligado nao pode ficar com todos os
    e-mails tirados. Levanta ValueError com mensagem pronta pra tela; com
    erro, nada e gravado."""
    desconhecidos = [t for t in (flags or {}) if t not in TIPOS]
    if desconhecidos:
        raise ValueError(f"Tipo de notificação desconhecido: {', '.join(map(str, desconhecidos))}.")
    limpos = _validar_emails(emails)
    atuais = ler(conn, cnpj)
    numero = atuais["whatsapp"] if whatsapp is None else normalizar_whatsapp(whatsapp)

    tipos = dict(atuais["tipos"])
    tipos.update({t: bool(v) for t, v in (flags or {}).items()})

    em_uso = _minusculas_unicas(limpos or atuais["emails_cadastro"])
    if exclusoes is None:
        tiradas = {t: [e for e in es if e in em_uso] for t, es in atuais["exclusoes"].items()}
        tiradas = {t: es for t, es in tiradas.items() if es}
    else:
        tiradas = _validar_exclusoes(exclusoes, em_uso)
    for tipo in TIPOS_EMAIL:
        if tipos[tipo] and em_uso and set(em_uso) <= set(tiradas.get(tipo, [])):
            raise ValueError(f"Deixe ao menos um e-mail em {TIPOS[tipo]['rotulo']} ou desligue o aviso.")

    colunas = ", ".join(TIPOS)
    marcadores = ", ".join("?" for _ in TIPOS)
    atualizacoes = ", ".join(f"{t} = excluded.{t}" for t in TIPOS)
    conn.execute(
        f"INSERT INTO preferencias_notificacao (cnpj_embarcador, emails, whatsapp, {colunas}, atualizado_em, atualizado_por) "
        f"VALUES (?, ?, ?, {marcadores}, ?, ?) "
        f"ON CONFLICT(cnpj_embarcador) DO UPDATE SET emails = excluded.emails, whatsapp = excluded.whatsapp, "
        f"{atualizacoes}, atualizado_em = excluded.atualizado_em, atualizado_por = excluded.atualizado_por",
        (atuais["cnpj"], ", ".join(limpos), numero, *(int(tipos[t]) for t in TIPOS), _agora(), str(por or "")[:40]),
    )
    conn.execute("DELETE FROM preferencias_notificacao_exclusoes WHERE cnpj_embarcador = ?", (atuais["cnpj"],))
    conn.executemany(
        "INSERT INTO preferencias_notificacao_exclusoes (cnpj_embarcador, email, tipo) VALUES (?, ?, ?)",
        [(atuais["cnpj"], e, t) for t, es in tiradas.items() for e in es])
    conn.commit()
    return ler(conn, cnpj)


def numero_whatsapp(conn: sqlite3.Connection, cnpj) -> str | None:
    """Numero valido gravado pelo embarcador, sem olhar chave nenhuma (aviso de
    cobranca, como a ciencia do dedicado, sai mesmo com o aviso desligado).
    So leitura: sem tabela ou sem coluna (ninguem salvou ainda) e None."""
    if not _tabela_existe(conn) or "whatsapp" not in _colunas(conn):
        return None
    row = conn.execute(
        "SELECT whatsapp FROM preferencias_notificacao WHERE cnpj_embarcador = ?",
        (_so_digitos(cnpj),)).fetchone()
    if not row:
        return None
    numero = _so_digitos(row[0])
    return numero if _RE_WHATSAPP.fullmatch(numero) else None


def whatsapp_do_embarcador(conn: sqlite3.Connection, cnpj) -> str | None:
    """Numero pro aviso de chamado sem resposta (avisar_cliente_sem_resposta.py):
    so com a chave `chamado_sem_resposta` ligada e numero valido gravado.
    So leitura: sem tabela ou sem coluna (ninguem salvou ainda) e None."""
    if not _tabela_existe(conn) or "whatsapp" not in _colunas(conn):
        return None
    row = conn.execute(
        "SELECT chamado_sem_resposta FROM preferencias_notificacao WHERE cnpj_embarcador = ?",
        (_so_digitos(cnpj),)).fetchone()
    if not row or not row[0]:
        return None
    return numero_whatsapp(conn, cnpj)


def carregar_embarcadores(tipo: str, chave: str = "sender_id", db_path=None) -> dict:
    """{chave: {"nome", "emails", "cnpj", "desligado"}} pra rotina do `tipo`.
    So leitura: banco que ainda nao tem a tabela de preferencias (ninguem
    salvou nada) vale os defaults."""
    if tipo not in TIPOS:
        raise ValueError(f"Tipo de notificacao desconhecido: {tipo}")
    if chave not in CHAVES:
        raise ValueError(f"Chave desconhecida: {chave}")
    caminho = Path(db_path) if db_path else DB_PATH
    if not caminho.exists():
        raise FileNotFoundError(f"Banco nao encontrado: {caminho}")

    conn = sqlite3.connect(caminho)
    conn.row_factory = sqlite3.Row
    try:
        if _tabela_existe(conn):
            juncao = "LEFT JOIN preferencias_notificacao p ON p.cnpj_embarcador = i.cnpj_embarcador"
            # Tipo recem-criado ainda sem a coluna no banco (a rotina de lote
            # so LE: quem cria a coluna e o portal, pela _garantir_tabela).
            # Sem esta guarda o SELECT estourava "no such column" e a rotina
            # inteira caia -- aqui, coluna que nao existe vale o default.
            coluna = f"p.{tipo}" if tipo in _colunas(conn) else "NULL"
            campos = f"p.emails AS emails_notificacao, {coluna} AS ligado"
        else:
            juncao, campos = "", "NULL AS emails_notificacao, NULL AS ligado"
        rows = conn.execute(
            f"SELECT i.cnpj_embarcador, i.{chave} AS chave, i.nome_remetente, i.apelido, i.email, "
            f"i.notificar_email, {campos} FROM interno i {juncao} WHERE i.{chave} IS NOT NULL"
        ).fetchall()
        tirados = {}
        if tipo in TIPOS_EMAIL and _tabela_existe(conn, "preferencias_notificacao_exclusoes"):
            for cnpj, email in conn.execute(
                    "SELECT cnpj_embarcador, email FROM preferencias_notificacao_exclusoes WHERE tipo = ?", (tipo,)):
                tirados.setdefault(cnpj, set()).add(email)
    finally:
        conn.close()

    embs = {}
    for r in rows:
        ligado = _default_do_tipo(tipo, r["notificar_email"]) if r["ligado"] is None else bool(r["ligado"])
        emails = _emails_do_campo(r["emails_notificacao"]) or _emails_do_campo(r["email"])
        fora = tirados.get(r["cnpj_embarcador"], set())
        # rede de seguranca: se as exclusoes tirariam todo mundo, nao valem (lista inteira, como antes)
        emails = [e for e in emails if e.strip().lower() not in fora] or emails
        embs[r["chave"]] = {
            "nome": r["apelido"] or r["nome_remetente"] or "",
            "emails": emails,
            "cnpj": _so_digitos(r["cnpj_embarcador"]),
            "desligado": not ligado,
        }
    return embs

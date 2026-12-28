# -*- coding: utf-8 -*-
"""
nucleo/escolha_oferta.py

Motorista pegou uma rota ofertada (rascunho publicado no Planejamento: pelo app, pelo link dos
grupos ou pela pagina de escolha). Hugo, 24 e 25/12:

  1. a equipe e avisada no grupo de alertas do WhatsApp (quem pegou, telefone, carro, rota), com o
     link da pagina Aprovacoes (/aprovacoes?rota=<rascunho>);
  2. motorista FIXO (bd_motoristas.POSICAO) nao passa por aprovacao: a escolha ja nasce confirmada.
     Os outros esperam a equipe, na pagina Aprovacoes ou no card da rota: Confirmar ou Recusar;
  3. confirmado, o motorista recebe o comunicado de rota confirmada, por push e por WhatsApp.
     Recusado, a rota volta a ser oferta pros outros, ele sai da lista de quem pode pegar e recebe
     o aviso de que nao foi confirmada. O WhatsApp vai pro numero dele (confirmada=True), sem o
     desvio de piloto dos outros avisos de oferta e com teto proprio.

Os envios saem pelo timer stokki-divulgacao-rotas (a cada minuto; divulgacao_rota.main chama
rodar daqui): o clique do painel so grava, porque o WhatsApp espera o intervalo do gateway. Uma
linha por escolha (rascunho, agente, hora da escolha): desistiu e outro pegou e escolha nova, com
aviso novo. So rota de hoje em diante.

A oferta de rota ja enviada (nucleo/ofertas_rota_enviada.py) tem o Confirmar/Recusar dela e nao
passa por aqui.

    venv/bin/python nucleo/divulgacao_rota.py [--modo-teste]
"""
import json
import logging
import sqlite3
from datetime import date, datetime, timedelta

from nucleo import banco, ofertas_rota_enviada
from nucleo.ofertas_rota_enviada import BAIRRO_COLETA, motorista_fixo
from nucleo.operacao import OperacaoInvalida

logger = logging.getLogger(__name__)

ORIGEM_EQUIPE = "escolha_oferta"
LINK_APP = "https://app.freshhub.com.br/motorista/abrir/ofertas"
URL_PAINEL_PADRAO = "https://app.freshhub.com.br/painel"
TITULO_PUSH = "Rota confirmada"
TITULO_PUSH_RECUSA = "Rota não confirmada"
TITULO_PUSH_RETIRADA = "Rota retirada"
AUTOMATICO = "regra do motorista fixo"      # confirmado_por de quem nao passou por aprovacao
MINUTOS_RETENTAR = 30                # envio que falhou tenta de novo a cada rodada, ate aqui
DESFEITA = "desfeita"                # a escolha mudou antes de o comunicado sair
_SEMANA = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")
_PREFIXOS_TOKEN = ("ExponentPushToken[", "ExpoPushToken[")
_WA_TENTA_DE_NOVO = ("falhou", "indeterminado")
_FMT = "%Y-%m-%d %H:%M:%S"
_ONDE = "rascunho_id = ? AND agent_id = ? AND escolhido_em = ?"


def _garantir(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS ofertas_escolhas (
        rascunho_id INTEGER NOT NULL, agent_id INTEGER NOT NULL, escolhido_em TEXT NOT NULL,
        equipe_aviso TEXT, equipe_avisada_em TEXT, confirmado_em TEXT, confirmado_por TEXT,
        push TEXT, whatsapp TEXT, comunicado_em TEXT, recusado_em TEXT, recusado_por TEXT,
        PRIMARY KEY (rascunho_id, agent_id, escolhido_em))""")
    colunas = {c[1] for c in conn.execute("PRAGMA table_info(ofertas_escolhas)")}
    for coluna in ("recusado_em", "recusado_por", "retirada"):   # tabela de 24/12 nasceu sem a recusa
        if coluna not in colunas:
            conn.execute(f"ALTER TABLE ofertas_escolhas ADD COLUMN {coluna} TEXT")


def _tem_ofertas(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ofertas_rota'").fetchone() is not None


def _dia(data_alvo: str) -> str:
    d = date.fromisoformat(str(data_alvo)[:10])
    return f"{_SEMANA[d.weekday()]}, {d:%d/%m}"


def _chave(oferta) -> tuple:
    return oferta["rascunho_id"], oferta["escolhido_por"], str(oferta["escolhido_em"] or "")


def _linha(conn: sqlite3.Connection, oferta):
    return conn.execute(f"SELECT * FROM ofertas_escolhas WHERE {_ONDE}", _chave(oferta)).fetchone()


def _oferta(conn: sqlite3.Connection, rascunho_id: int):
    return conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (rascunho_id,)).fetchone() if _tem_ofertas(conn) else None


def _motorista(conn: sqlite3.Connection, agent_id) -> dict:
    m = conn.execute("SELECT nome, telefone, tipo_veiculo, push_token FROM motoristas WHERE agent_id = ? "
                     "ORDER BY ativo DESC LIMIT 1", (agent_id,)).fetchone()
    return dict(m) if m else {"nome": f"agente {agent_id}", "telefone": None, "tipo_veiculo": None, "push_token": None}


def _escolhidas(conn: sqlite3.Connection, hoje: str, rascunho_ids: list | None = None) -> list:
    sql, args = "SELECT * FROM ofertas_rota WHERE status = 'ESCOLHIDA' AND escolhido_por IS NOT NULL AND data_alvo >= ?", [hoje]
    if rascunho_ids is not None:
        if not rascunho_ids:
            return []
        sql += f" AND rascunho_id IN ({','.join('?' * len(rascunho_ids))})"
        args += list(rascunho_ids)
    return conn.execute(sql + " ORDER BY rascunho_id", args).fetchall()


def _ainda_tenta(desde: str | None, agora: datetime) -> bool:
    try:
        return agora - datetime.strptime(str(desde)[:19], _FMT) < timedelta(minutes=MINUTOS_RETENTAR)
    except (TypeError, ValueError):
        return False


def _entregas(resumo: dict) -> str:
    n = int(resumo.get("total_paradas") or 0)
    return f"{n} entrega{'s' if n != 1 else ''}"


def _carro(motorista: dict) -> str | None:
    from regras.tipo_veiculo import tipo_por_codigo
    carro = tipo_por_codigo(motorista.get("tipo_veiculo")) if motorista.get("tipo_veiculo") else None
    return carro.nome if carro else None


def _primeiro_nome(motorista: dict) -> str:
    return (str(motorista.get("nome") or "").split() or ["motorista"])[0].title()


# ── Textos ───────────────────────────────────────────────────────────────────

def link_aprovacoes(config: dict | None, rascunho_id: int) -> str:
    base = ((config or {}).get("painel_agentes") or {}).get("url_base") or URL_PAINEL_PADRAO
    return f"{str(base).rstrip('/')}/aprovacoes?rota={rascunho_id}"


def texto_equipe(oferta, motorista: dict, link: str = "", automatico: bool = False) -> str:
    resumo = json.loads(oferta["resumo_json"] or "{}")
    quem = " · ".join(p for p in (motorista["nome"], str(motorista.get("telefone") or "").strip(), _carro(motorista)) if p)
    rota = " · ".join(p for p in (_entregas(resumo), str(resumo.get("regiao") or "")) if p)
    if automatico:
        return (f"*Motorista fixo pegou rota ofertada · {_dia(oferta['data_alvo'])}*\n{quem}\n{rota}\n"
                "Confirmado sozinho, por ser motorista fixo: ele já recebe o comunicado de rota confirmada.")
    return (f"*Motorista pegou rota ofertada · {_dia(oferta['data_alvo'])}*\n{quem}\n{rota}\n"
            f"Ele só recebe o comunicado depois da aprovação. Aprovar ou recusar:\n{link}")


def texto_motorista(oferta, motorista: dict, saida: str | None, fixo: bool = False) -> str:
    from nucleo.oferta_detalhe import texto_pagamento
    resumo = json.loads(oferta["resumo_json"] or "{}")
    pagamento = texto_pagamento(oferta["data_alvo"], fixo)      # fixo e esporadico recebem em datas diferentes
    linhas = [f"Olá, {_primeiro_nome(motorista)}! Sua rota de {_dia(oferta['data_alvo'])} está confirmada pela Fresh Log.",
              f"Coleta: {BAIRRO_COLETA}" + (f" · saída {saida}" if saida else ""),
              " · ".join(p for p in (_entregas(resumo), str(resumo.get("regiao") or "")) if p),
              f"Pagamento: {pagamento}" if pagamento else "",
              f"Veja no app, na aba Ofertas: {LINK_APP}"]
    return "\n".join(x for x in linhas if x)


def texto_recusa(oferta, motorista: dict) -> str:
    return (f"Olá, {_primeiro_nome(motorista)}. A rota de {_dia(oferta['data_alvo'])} que você pegou não foi confirmada "
            f"pela Fresh Log desta vez e voltou para as ofertas.\nOutras rotas aparecem no app, na aba Ofertas: {LINK_APP}")


def texto_retirada(oferta, motorista: dict) -> str:
    return (f"Olá, {_primeiro_nome(motorista)}. A rota de {_dia(oferta['data_alvo'])} que você pegou foi retirada de você "
            f"pela Fresh Log. Não vá para a coleta dessa rota.\nOutras rotas aparecem no app, na aba Ofertas: {LINK_APP}")


def _saida(conn: sqlite3.Connection, rascunho_id: int) -> str | None:
    try:
        r = conn.execute("SELECT start_at FROM rascunhos_rota WHERE id = ?", (rascunho_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return (str(r[0] or "")[11:16] or None) if r else None


# ── Aviso a equipe ───────────────────────────────────────────────────────────

def _confirmar_fixos(conn: sqlite3.Connection, hoje: str) -> None:
    """Motorista fixo nao passa por aprovacao (Hugo, 25/12): a escolha dele ja nasce confirmada."""
    for o in _escolhidas(conn, hoje):
        e = _linha(conn, o)
        if (e is not None and e["confirmado_em"]) or not motorista_fixo(conn, o["escolhido_por"]):
            continue
        conn.execute("INSERT OR IGNORE INTO ofertas_escolhas (rascunho_id, agent_id, escolhido_em) VALUES (?, ?, ?)", _chave(o))
        conn.execute(f"UPDATE ofertas_escolhas SET confirmado_em = ?, confirmado_por = ? WHERE {_ONDE} AND confirmado_em IS NULL",
                     (banco.agora(), AUTOMATICO, *_chave(o)))
        logger.info("escolha de oferta: rota %s, agente %s e fixo, confirmado sem aprovacao", o["rascunho_id"], o["escolhido_por"])
    conn.commit()


def _confirmar_presenca(conn: sqlite3.Connection, hoje: str) -> None:
    """Quem escolhe a rota confirma presenca no dia dela (Hugo, 27/12). Nunca sobrescreve o que ja foi marcado.
    Motorista com dono de carro fica de fora: a disponibilidade dele quem define e o dono (operacao.alvo_disponibilidade)."""
    conn.execute("""CREATE TABLE IF NOT EXISTS disponibilidade_motoristas (
        agent_id INTEGER NOT NULL, data TEXT NOT NULL, disponivel INTEGER NOT NULL, motivo TEXT,
        atualizado_em TEXT NOT NULL, PRIMARY KEY (agent_id, data))""")
    for o in _escolhidas(conn, hoje):
        conn.execute("INSERT OR IGNORE INTO disponibilidade_motoristas (agent_id, data, disponivel, motivo, atualizado_em) "
                     "SELECT ?, ?, 1, 'Escolheu uma rota', ? WHERE NOT EXISTS "
                     "(SELECT 1 FROM motoristas WHERE agent_id = ? AND responsavel_agent_id IS NOT NULL)",
                     (o["escolhido_por"], o["data_alvo"], banco.agora(), o["escolhido_por"]))
    conn.commit()


def avisar_equipe(conn: sqlite3.Connection, config: dict | None, despachar=None, agora: datetime | None = None,
                  modo_teste: bool = False) -> int:
    """WhatsApp no grupo de alertas pra cada escolha ainda nao avisada. Devolve quantos sairam."""
    agora = agora or datetime.now()
    avisados = 0
    for o in _escolhidas(conn, agora.date().isoformat()):
        e = _linha(conn, o)
        if e is not None and e["equipe_aviso"]:
            continue
        automatico = (e is not None and e["confirmado_por"] == AUTOMATICO) or (modo_teste and motorista_fixo(conn, o["escolhido_por"]))
        texto = texto_equipe(o, _motorista(conn, o["escolhido_por"]), link_aprovacoes(config, o["rascunho_id"]), automatico)
        if modo_teste:
            print(f"[modo teste] aviso a equipe (rota {o['rascunho_id']}):\n{texto}\n")
            continue
        if despachar is None:
            from notificar_whatsapp import despachar
        conn.commit()            # o envio espera o intervalo do gateway: nada de transacao aberta
        # assinatura sem a hora da escolha: quem pega e solta a mesma rota em seguida nao gera um aviso por vez
        # (a janela de repeticao do canal segura), senao gastava a cota diaria dos alertas internos
        situacao = despachar(config, ORIGEM_EQUIPE, "rota_escolhida", texto, f"rota_escolhida:{o['rascunho_id']}:{o['escolhido_por']}")
        logger.info("escolha de oferta: rota %s pega pelo agente %s, aviso a equipe: %s", o["rascunho_id"], o["escolhido_por"], situacao)
        # gateway fora: fica sem situacao e a proxima rodada tenta de novo, ate MINUTOS_RETENTAR da 1a tentativa
        primeira = (e["equipe_avisada_em"] if e else None) or agora.strftime(_FMT)
        final = not (situacao == "falhou" and _ainda_tenta(primeira, agora))
        conn.execute("INSERT INTO ofertas_escolhas (rascunho_id, agent_id, escolhido_em, equipe_aviso, equipe_avisada_em) "
                     "VALUES (?, ?, ?, ?, ?) ON CONFLICT(rascunho_id, agent_id, escolhido_em) DO UPDATE SET "
                     "equipe_aviso = excluded.equipe_aviso, equipe_avisada_em = COALESCE(equipe_avisada_em, excluded.equipe_avisada_em)",
                     (*_chave(o), situacao if final else None, primeira))
        conn.commit()
        avisados += situacao == "enviado"
    return avisados


# ── Confirmar, recusar e reenviar (botoes da equipe) ──────────────────────────

_NINGUEM = "Ninguém pegou essa rota, ou quem pegou desistiu. Recarregue a página."


def confirmar(conn: sqlite3.Connection, rascunho_id: int, usuario: str) -> dict:
    """Grava a confirmacao; o comunicado ao motorista sai na proxima rodada do timer (ate 1 minuto).
    Devolve {"ok": True, "motorista"} ou {"ok": False, "erro"}. Commita."""
    _garantir(conn)
    o = _oferta(conn, rascunho_id)
    if o is None or o["status"] != "ESCOLHIDA" or not o["escolhido_por"]:
        return {"ok": False, "erro": _NINGUEM}
    conn.execute("INSERT OR IGNORE INTO ofertas_escolhas (rascunho_id, agent_id, escolhido_em) VALUES (?, ?, ?)", _chave(o))
    cur = conn.execute(f"UPDATE ofertas_escolhas SET confirmado_em = ?, confirmado_por = ? WHERE {_ONDE} AND confirmado_em IS NULL",
                       (banco.agora(), usuario, *_chave(o)))
    conn.commit()
    nome = _motorista(conn, o["escolhido_por"])["nome"]
    if cur.rowcount == 0:
        return {"ok": False, "erro": f"{nome} já foi confirmado nessa rota."}
    logger.info("escolha de oferta: rota %s, agente %s confirmado por %s", rascunho_id, o["escolhido_por"], usuario)
    return {"ok": True, "motorista": nome}


def _tirar_elegivel(conn: sqlite3.Connection, rascunho_id: int, agent_id: int, marketplace) -> None:
    """Quem foi recusado sai da lista de quem pode pegar a rota, aqui e na pagina publica."""
    o = _oferta(conn, rascunho_id)
    lista = json.loads(o["agent_ids_elegiveis"] or "[]")
    fica = [e for e in lista if (e.get("agent_id") if isinstance(e, dict) else e) != agent_id]
    if len(fica) == len(lista):
        return
    conn.execute("UPDATE ofertas_rota SET agent_ids_elegiveis = ?, sincronizado_em = NULL WHERE rascunho_id = ?",
                 (json.dumps(fica), rascunho_id))
    conn.commit()
    if marketplace is None:
        return
    from nucleo.marketplace_remoto import SemConexaoMarketplace
    try:
        marketplace.atualizar_oferta(dict(_oferta(conn, rascunho_id)))
    except SemConexaoMarketplace:
        return          # sincronizado_em vazio: a sincronizacao de 15 min empurra a lista nova
    conn.execute("UPDATE ofertas_rota SET sincronizado_em = ? WHERE rascunho_id = ?", (banco.agora(), rascunho_id))
    conn.commit()


def recusar(conn: sqlite3.Connection, rascunho_id: int, usuario: str, marketplace=None) -> dict:
    """Botao "Recusar" (Hugo, 25/12): a rota volta a ser oferta pros outros, o recusado sai da lista de
    quem pode pegar e e avisado por push e WhatsApp na proxima rodada do timer. So antes de confirmar e
    de a rota ser enviada. Devolve como o confirmar. Commita."""
    from nucleo import desistencia_oferta, operacao
    _garantir(conn)
    o = _oferta(conn, rascunho_id)
    if o is None or o["status"] != "ESCOLHIDA" or not o["escolhido_por"]:
        return {"ok": False, "erro": _NINGUEM}
    agente, chave = o["escolhido_por"], _chave(o)
    e, nome = _linha(conn, o), _motorista(conn, agente)["nome"]
    if e is not None and e["confirmado_em"]:
        return {"ok": False, "erro": f"{nome} já foi confirmado nessa rota. Para trocar o motorista, use o Planejamento."}
    rota = ofertas_rota_enviada.rota_do_rascunho(conn, rascunho_id)
    if rota is not None and rota["status"] != banco.ROTA_CANCELADA:
        return {"ok": False, "erro": f"A rota já foi enviada com {nome}. Troque o motorista pelo Planejamento."}
    try:
        if o["aplicado_em"] is None:
            operacao.cancelar_escolha_oferta(conn, agente, rascunho_id, marketplace=marketplace)
        else:
            desistencia_oferta._rascunho(conn, agente, o, marketplace)       # tira do rascunho e reabre a oferta
    except OperacaoInvalida as exc:
        return {"ok": False, "erro": exc.mensagem}
    _tirar_elegivel(conn, rascunho_id, agente, marketplace)
    conn.execute("INSERT OR IGNORE INTO ofertas_escolhas (rascunho_id, agent_id, escolhido_em) VALUES (?, ?, ?)", chave)
    conn.execute(f"UPDATE ofertas_escolhas SET recusado_em = ?, recusado_por = ? WHERE {_ONDE}", (banco.agora(), usuario, *chave))
    conn.commit()
    logger.info("escolha de oferta: rota %s, agente %s recusado por %s", rascunho_id, agente, usuario)
    return {"ok": True, "motorista": nome}


def desfazer(conn: sqlite3.Connection, rascunho_id: int, usuario: str, marketplace=None) -> dict:
    """Botao "Desfazer escolha" no card (Hugo, 27/12): tira o motorista mesmo ja confirmado, pra equipe
    trocar. A rota volta a rascunho sem motorista e sem oferta, ele nao pega de novo e e avisado por
    push e WhatsApp na proxima rodada do timer. So antes de a rota ser enviada. Commita."""
    from nucleo import desistencia_oferta, operacao
    _garantir(conn)
    o = _oferta(conn, rascunho_id)
    if o is None or o["status"] != "ESCOLHIDA" or not o["escolhido_por"]:
        return {"ok": False, "erro": _NINGUEM}
    agente, chave = o["escolhido_por"], _chave(o)
    nome = _motorista(conn, agente)["nome"]
    rota = ofertas_rota_enviada.rota_do_rascunho(conn, rascunho_id)
    if rota is not None and rota["status"] != banco.ROTA_CANCELADA:
        return {"ok": False, "erro": f"A rota já foi enviada com {nome}. Troque o motorista pelo seletor do card."}
    try:
        if o["aplicado_em"] is None:
            operacao.cancelar_escolha_oferta(conn, agente, rascunho_id, marketplace=marketplace)
        else:
            desistencia_oferta._rascunho(conn, agente, o, marketplace)
    except OperacaoInvalida as exc:
        return {"ok": False, "erro": exc.mensagem}
    conn.execute("UPDATE ofertas_rota SET status = 'CANCELADA', sincronizado_em = NULL WHERE rascunho_id = ?", (rascunho_id,))
    conn.execute("UPDATE rascunhos_rota SET status = 'RASCUNHO', atualizado_em = datetime('now','localtime') "
                 "WHERE id = ? AND status = 'OFERTADA'", (rascunho_id,))
    conn.commit()
    _tirar_elegivel(conn, rascunho_id, agente, marketplace)
    conn.execute("INSERT OR IGNORE INTO ofertas_escolhas (rascunho_id, agent_id, escolhido_em) VALUES (?, ?, ?)", chave)
    # zera o envio: o comunicado de "rota confirmada" pode ja ter saido e este e outro
    conn.execute("UPDATE ofertas_escolhas SET recusado_em = ?, recusado_por = ?, retirada = '1', push = NULL, "
                 f"whatsapp = NULL, comunicado_em = NULL WHERE {_ONDE}", (banco.agora(), usuario, *chave))
    conn.commit()
    logger.info("escolha de oferta: rota %s, escolha do agente %s desfeita por %s", rascunho_id, agente, usuario)
    return {"ok": True, "motorista": nome}


def _assinatura(e, chave: tuple) -> str:
    if e and e["retirada"]:
        return "rota_retirada:%s:%s:%s" % chave
    return ("rota_recusada:%s:%s:%s" if e and e["recusado_em"] else "rota_confirmada:%s:%s:%s") % chave


def foi_recusado(conn: sqlite3.Connection, rascunho_id: int, agent_id) -> bool:
    """A equipe ja recusou esse motorista nesta rota: ele nao pega de novo pelo link dos grupos."""
    try:
        return conn.execute("SELECT 1 FROM ofertas_escolhas WHERE rascunho_id = ? AND agent_id = ? AND recusado_em IS NOT NULL",
                            (rascunho_id, agent_id)).fetchone() is not None
    except sqlite3.OperationalError:        # tabela (ou coluna) ainda nao criada: ninguem foi recusado
        return False


def reenviar(conn: sqlite3.Connection, rascunho_id: int, usuario: str) -> dict:
    """Botao "Reenviar comunicado" (Hugo, 25/12): reabre so o canal que nao saiu (telefone errado no
    cadastro fecha como numero_sem_whatsapp e nao seria tentado de novo). O que ja foi enviado nao repete.
    Uma tentativa na proxima rodada; se falhar de novo, o botao volta. Devolve como o confirmar. Commita."""
    _garantir(conn)
    o = _oferta(conn, rascunho_id)
    if o is None or o["status"] != "ESCOLHIDA" or not o["escolhido_por"]:
        return {"ok": False, "erro": _NINGUEM}
    e, nome = _linha(conn, o), _motorista(conn, o["escolhido_por"])["nome"]
    if e is None or not e["confirmado_em"]:
        return {"ok": False, "erro": f"{nome} ainda não foi confirmado nessa rota."}
    if not e["comunicado_em"]:
        return {"ok": False, "erro": "O comunicado ainda está saindo. Aguarde 1 minuto e recarregue a página."}
    if e["push"] == "enviado" and e["whatsapp"] == "enviado":
        return {"ok": False, "erro": f"{nome} já recebeu o comunicado por push e por WhatsApp."}
    conn.execute("UPDATE ofertas_escolhas SET push = CASE WHEN push = 'enviado' THEN push END, "
                 f"whatsapp = CASE WHEN whatsapp = 'enviado' THEN whatsapp END, comunicado_em = NULL WHERE {_ONDE}", _chave(o))
    conn.commit()
    logger.info("escolha de oferta: rota %s, comunicado ao agente %s reaberto por %s (push %s, WhatsApp %s)",
                rascunho_id, o["escolhido_por"], usuario, e["push"], e["whatsapp"])
    return {"ok": True, "motorista": nome}


# ── Comunicado ao motorista ───────────────────────────────────────────────────

def _push(motorista: dict, titulo: str, corpo: str, enviar) -> str:
    token = str(motorista.get("push_token") or "").strip()
    if not token.startswith(_PREFIXOS_TOKEN):
        return "sem_app"
    if enviar is None:
        from nucleo.push_ofertas import _enviar_http as enviar
    tickets = enviar([{"to": token, "title": titulo, "sound": "default", "priority": "high", "channelId": "default",
                       "body": corpo, "data": {"tela": "ofertas"}}])
    ticket = tickets[0] if tickets else {}
    if ticket.get("status") == "ok":
        return "enviado"
    return f"erro: {(ticket.get('details') or {}).get('error') or ticket.get('message') or 'sem resposta'}"[:120]


def comunicar(conn: sqlite3.Connection, config: dict | None, enviar_push=None, enviar_whatsapp=None,
              agora: datetime | None = None, modo_teste: bool = False) -> int:
    """Push e WhatsApp pra quem a equipe confirmou (rota confirmada) ou recusou (rota nao confirmada).
    Devolve quantos comunicados fecharam."""
    agora = agora or datetime.now()
    fechados = 0
    for e in conn.execute("SELECT * FROM ofertas_escolhas WHERE (confirmado_em IS NOT NULL OR recusado_em IS NOT NULL) "
                          "AND comunicado_em IS NULL ORDER BY COALESCE(confirmado_em, recusado_em)").fetchall():
        chave = (e["rascunho_id"], e["agent_id"], e["escolhido_em"])
        recusa = e["recusado_em"] is not None
        o = conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (e["rascunho_id"],)).fetchone()
        m = _motorista(conn, e["agent_id"])
        # confirmado que desistiu (ou a rota saiu da oferta) nao recebe "rota confirmada"; o recusado recebe sempre
        desfeita = o is None or (not recusa and (o["status"] != "ESCOLHIDA" or _chave(o) != chave))
        if not desfeita:
            d = date.fromisoformat(str(o["data_alvo"])[:10])
            if e["retirada"]:
                titulo, corpo, texto = TITULO_PUSH_RETIRADA, f"A rota de {d:%d/%m} foi retirada de você. Não vá para a coleta.", texto_retirada(o, m)
            elif recusa:
                titulo, corpo, texto = TITULO_PUSH_RECUSA, f"A rota de {d:%d/%m} não foi confirmada desta vez. Veja outras ofertas.", texto_recusa(o, m)
            else:
                titulo, corpo = TITULO_PUSH, f"Sua rota de {d:%d/%m} está confirmada. Toque para ver."
                texto = texto_motorista(o, m, _saida(conn, e["rascunho_id"]), motorista_fixo(conn, e["agent_id"]))
        if modo_teste:
            if not desfeita:
                print(f"[modo teste] comunicado ao agente {e['agent_id']} (rota {e['rascunho_id']}):\n{texto}\n")
            continue
        if desfeita:
            push, whatsapp = e["push"] or DESFEITA, e["whatsapp"] or DESFEITA     # desistiu, ou a rota saiu da oferta
        else:
            tenta = _ainda_tenta(e["recusado_em"] if recusa else e["confirmado_em"], agora)
            push, whatsapp = e["push"], e["whatsapp"]
            if push is None:
                try:
                    push = _push(m, titulo, corpo, enviar_push)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("escolha de oferta: push do comunicado falhou (rota %s): %s", e["rascunho_id"], exc)
                    push = None if tenta else "falhou"
            if whatsapp is None:
                if enviar_whatsapp is None:
                    from notificar_whatsapp import avisar_motorista_oferta as enviar_whatsapp
                conn.commit()        # o envio espera o intervalo do gateway: nada de transacao aberta
                whatsapp = enviar_whatsapp(e["rascunho_id"], e["agent_id"], m.get("telefone"), texto, config,
                                           assinatura=_assinatura(e, chave),
                                           confirmada=True)
                if whatsapp in _WA_TENTA_DE_NOVO and tenta:
                    whatsapp = None
        fim = banco.agora() if push is not None and whatsapp is not None else None
        conn.execute(f"UPDATE ofertas_escolhas SET push = ?, whatsapp = ?, comunicado_em = ? WHERE {_ONDE}", (push, whatsapp, fim, *chave))
        conn.commit()
        logger.info("escolha de oferta: comunicado de %s da rota %s ao agente %s: push %s, WhatsApp %s",
                    "recusa" if recusa else "confirmacao", e["rascunho_id"], e["agent_id"], push, whatsapp)
        fechados += fim is not None
    return fechados


# ── Card do Planejamento, pagina Aprovacoes e rodada do timer ─────────────────

def _motivo_whatsapp(conn: sqlite3.Connection, assinatura: str) -> str | None:
    """Por que o canal nao mandou (teto do dia, canal em pausa): o card mostra o motivo, nao so "nao enviado"."""
    try:
        linha = conn.execute("SELECT motivo FROM notificacoes_whatsapp WHERE assinatura = ? ORDER BY id DESC LIMIT 1", (assinatura,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return linha[0] if linha and linha[0] else None


def _envios(conn: sqlite3.Connection, e, chave: tuple) -> dict:
    assinatura = _assinatura(e, chave)
    return {"push": e["push"] if e else None, "whatsapp": e["whatsapp"] if e else None,
            "whatsapp_motivo": _motivo_whatsapp(conn, assinatura) if e and e["whatsapp"] == "nao_enviado" else None,
            "comunicado": bool(e and e["comunicado_em"])}


def situacao_dos_cards(conn: sqlite3.Connection, rascunho_ids: list, hoje: str | None = None) -> dict:
    """{rascunho_id: {motorista, telefone, escolhido_em, confirmado_em, confirmado_por, push, whatsapp, comunicado}}
    das rotas de hoje em diante que um motorista pegou pela oferta."""
    if not _tem_ofertas(conn):
        return {}
    _garantir(conn)
    saida = {}
    for o in _escolhidas(conn, hoje or date.today().isoformat(), list(rascunho_ids)):
        e, m = _linha(conn, o), _motorista(conn, o["escolhido_por"])
        saida[o["rascunho_id"]] = {
            "motorista": m["nome"], "telefone": m.get("telefone"), "escolhido_em": str(o["escolhido_em"] or "")[:16].replace("T", " "),
            "confirmado_em": (e["confirmado_em"] or "")[:16] if e else "", "confirmado_por": e["confirmado_por"] if e else None,
            **_envios(conn, e, _chave(o)),
        }
    return saida


def _item(conn: sqlite3.Connection, oferta, agent_id: int, escolhido_em: str, e) -> dict:
    from nucleo.oferta_detalhe import texto_pagamento
    m, resumo, fixo = _motorista(conn, agent_id), json.loads(oferta["resumo_json"] or "{}"), motorista_fixo(conn, agent_id)
    try:
        pelo_link = conn.execute("SELECT 1 FROM divulgacao_reservas WHERE oferta_id = ? AND agent_id = ? AND status = 'CONFIRMADA'",
                                 (oferta["rascunho_id"], agent_id)).fetchone() is not None
    except sqlite3.OperationalError:
        pelo_link = False
    return {
        "rascunho_id": oferta["rascunho_id"], "data_alvo": oferta["data_alvo"], "dia": _dia(oferta["data_alvo"]),
        "saida": _saida(conn, oferta["rascunho_id"]), "entregas": _entregas(resumo), "regiao": resumo.get("regiao"),
        "motorista": m["nome"], "telefone": m.get("telefone"), "veiculo": _carro(m), "fixo": fixo, "pelo_link": pelo_link,
        "rotas_feitas": conn.execute("SELECT COUNT(*) FROM nucleo_rotas WHERE agent_id = ? AND status = ?",
                                     (agent_id, banco.ROTA_CONCLUIDA)).fetchone()[0],
        "escolhido_em": str(escolhido_em or "")[:16].replace("T", " "), "pagamento": texto_pagamento(oferta["data_alvo"], fixo),
        "confirmado_em": (e["confirmado_em"] or "")[:16] if e else "", "confirmado_por": e["confirmado_por"] if e else None,
        "automatico": bool(e and e["confirmado_por"] == AUTOMATICO),
        "recusado_em": (e["recusado_em"] or "")[:16] if e else "", "recusado_por": e["recusado_por"] if e else None,
        "retirada": bool(e and e["retirada"]),
        **_envios(conn, e, (oferta["rascunho_id"], agent_id, escolhido_em)),
    }


def fila_aprovacoes(conn: sqlite3.Connection, hoje: str | None = None, api_key: str | None = None) -> dict:
    """Pagina Aprovacoes: {"pendentes": quem pegou rota e espera a equipe, "resolvidas": confirmados e
    recusados}, das rotas de hoje em diante. Pendente leva valor e km (a conta que o motorista ve)."""
    if not _tem_ofertas(conn):
        return {"pendentes": [], "resolvidas": []}
    _garantir(conn)
    hoje = hoje or date.today().isoformat()
    pendentes, resolvidas = [], []
    for o in _escolhidas(conn, hoje):
        e = _linha(conn, o)
        item = _item(conn, o, o["escolhido_por"], o["escolhido_em"], e)
        if e is not None and e["confirmado_em"]:
            resolvidas.append(item)
            continue
        if item["fixo"]:
            continue            # o timer confirma sozinho em ate 1 minuto: nao e decisao da equipe
        try:
            from nucleo import oferta_detalhe
            d = oferta_detalhe.detalhe(conn, o["escolhido_por"], o["rascunho_id"], api_key) or {}
            item["valor"], item["km"] = d.get("valor_aproximado"), d.get("km")
        except Exception as exc:  # noqa: BLE001 -- valor e km sao enfeite: a fila nao cai por causa deles
            logger.warning("aprovacoes: detalhe da rota %s falhou: %s", o["rascunho_id"], exc)
        pendentes.append(item)
    for e in conn.execute("SELECT e.* FROM ofertas_escolhas e JOIN ofertas_rota o ON o.rascunho_id = e.rascunho_id "
                          "WHERE e.recusado_em IS NOT NULL AND o.data_alvo >= ?", (hoje,)).fetchall():
        resolvidas.append(_item(conn, _oferta(conn, e["rascunho_id"]), e["agent_id"], e["escolhido_em"], e))
    pendentes.sort(key=lambda i: i["escolhido_em"])
    resolvidas.sort(key=lambda i: i["confirmado_em"] or i["recusado_em"], reverse=True)
    return {"pendentes": pendentes, "resolvidas": resolvidas}


def contar_pendentes(conn: sqlite3.Connection, hoje: str | None = None) -> int:
    """Quantas escolhas esperam a equipe (contador do menu). Fixo ainda nao confirmado pelo timer nao conta."""
    if not _tem_ofertas(conn):
        return 0
    _garantir(conn)
    n = 0
    for o in _escolhidas(conn, hoje or date.today().isoformat()):
        e = _linha(conn, o)
        n += not (e is not None and e["confirmado_em"]) and not motorista_fixo(conn, o["escolhido_por"])
    return n


def rodar(conn: sqlite3.Connection, config: dict | None, modo_teste: bool = False, despachar=None, enviar_push=None,
          enviar_whatsapp=None, agora: datetime | None = None) -> dict:
    stats = {"equipe": 0, "comunicados": 0}
    if not _tem_ofertas(conn):
        return stats
    _garantir(conn)
    if not modo_teste:
        hoje = (agora or datetime.now()).date().isoformat()
        _confirmar_presenca(conn, hoje)
        _confirmar_fixos(conn, hoje)
    stats["equipe"] = avisar_equipe(conn, config, despachar, agora, modo_teste)
    stats["comunicados"] = comunicar(conn, config, enviar_push, enviar_whatsapp, agora, modo_teste)
    return stats

# -*- coding: utf-8 -*-
"""
painel_agentes/wms_danfe.py

Leitor de DANFE da aba Receber do /wms (pedido do Hugo, 01/12/2026). O operador le o codigo de barras da
DANFE (chave de acesso de 44 digitos) e o sistema confere se a NF tem Pedido de Entrada (#PE) lancado:

  - tem: devolve o recebimento (o operador segue o Receber normal);
  - nao tem: a NF fica SEGURADA, uma vez por NF avisa o embarcador (e-mail; chamado no chat so quando o
    tipo "chegada_recebimento" esta ligado pra ele na tela Notificacoes) e o atendimento (WhatsApp no grupo
    grupo_atendimento_id). SEGURADA sai sozinha quando o #PE aparece (RESOLVIDA) ou quando o escritorio
    libera com um texto (LIBERADA).

"Tem Pedido de Entrada" = entrada do portal (portal_entradas.chave_nfe) OU recebimento espelhado da Stokki
(wms_recebimentos.chave_nfe, ou Ref. do Pedido = numero da NF do mesmo emitente). O espelho so existe pros
embarcadores lidos por sincronizar_recebimentos_wms (wms.pilotos): #PE lancado direto na Stokki de quem nao
esta la nao e visto e cai como "sem PE" (o escritorio libera).

Nada aqui levanta por causa de aviso: a leitura ja gravada nunca se desfaz por falha de e-mail/chamado.
"""
import html
import logging
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _RAIZ / "portal_cliente", _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import auth_cliente  # noqa: E402  (portal_cliente/auth_cliente.py)
import chamados as ch  # noqa: E402  (portal_cliente/chamados.py)
import email_utils  # noqa: E402
import notificar_whatsapp  # noqa: E402
import preferencias_notificacao  # noqa: E402
from controle_notificacoes import acao_do_config, decidir  # noqa: E402
from wms_chegada_avisos import (  # noqa: E402
    TIPO_NOTIFICACAO, _aviso_redirecionado, _envelope, _paragrafo, forcar_destino_do_config)
from wms_faltas_recebimento import EMAIL_TESTE, _caminho_do_banco  # noqa: E402

logger = logging.getLogger("wms_danfe")

COM_PE, SEGURADA, RESOLVIDA, LIBERADA = "COM_PE", "SEGURADA", "RESOLVIDA", "LIBERADA"

_DDL = """
CREATE TABLE IF NOT EXISTS wms_danfe_leituras (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    chave          TEXT NOT NULL UNIQUE,
    numero_nf      TEXT NOT NULL DEFAULT '',
    cnpj_emitente  TEXT NOT NULL DEFAULT '',
    embarcador     TEXT NOT NULL DEFAULT '',
    estado         TEXT NOT NULL,
    recebimento_id INTEGER,
    origem_pe      TEXT NOT NULL DEFAULT '',
    lido_por       TEXT NOT NULL DEFAULT '',
    lido_em        TEXT NOT NULL,
    aviso_em       TEXT NOT NULL DEFAULT '',
    aviso_resumo   TEXT NOT NULL DEFAULT '',
    chamado_id     INTEGER,
    liberado_por   TEXT NOT NULL DEFAULT '',
    liberado_texto TEXT NOT NULL DEFAULT '',
    liberado_em    TEXT NOT NULL DEFAULT ''
);
"""


class ErroDanfe(Exception):
    pass


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def garantir_tabelas(conn) -> None:
    conn.executescript(_DDL)
    conn.commit()


# --- A chave ------------------------------------------------------------------

def _dv_ok(chave: str) -> bool:
    """Digito verificador da chave de acesso (modulo 11, pesos 2..9 da direita pra esquerda)."""
    soma = sum(int(d) * (2 + i % 8) for i, d in enumerate(reversed(chave[:43])))
    resto = soma % 11
    return int(chave[43]) == (0 if resto < 2 else 11 - resto)


def chave_valida(texto) -> str | None:
    """Os 44 digitos da chave (aceita espacos/pontos do que foi digitado ou lido) ou None."""
    chave = re.sub(r"\D", "", str(texto or ""))
    return chave if len(chave) == 44 and _dv_ok(chave) else None


def partes(chave: str) -> dict:
    """CNPJ do emitente (= embarcador da remessa), serie e numero da NF, de dentro da chave."""
    return {"cnpj": chave[6:20], "serie": chave[22:25].lstrip("0") or "0", "numero": chave[25:34].lstrip("0") or "0"}


# --- Tem Pedido de Entrada? ---------------------------------------------------

def localizar_pe(conn, chave: str) -> dict | None:
    """{"origem": "stokki"|"portal", "recebimento_id", "codigo"} ou None. Espelho da Stokki primeiro
    (e ele que o Receber lista); depois a entrada anunciada no portal (o worker pode ainda nao ter criado o #PE)."""
    p = partes(chave)
    r = conn.execute("SELECT id, codigo FROM wms_recebimentos WHERE chave_nfe = ? AND estado != 'CANCELADO' LIMIT 1",
                     (chave,)).fetchone()
    if r:
        return {"origem": "stokki", "recebimento_id": r["id"], "codigo": r["codigo"]}
    try:
        for r in conn.execute(
                "SELECT r.id, r.codigo, r.ref_pedido FROM wms_recebimentos r "
                "JOIN interno i ON i.stkkc_id = CAST(r.stkkc_id AS INTEGER) "
                "WHERE r.ref_pedido != '' AND r.estado != 'CANCELADO' AND i.cnpj_embarcador = ?", (p["cnpj"],)):
            if re.sub(r"\D", "", r["ref_pedido"]).lstrip("0") == p["numero"]:
                return {"origem": "stokki", "recebimento_id": r["id"], "codigo": r["codigo"]}
        e = conn.execute("SELECT id, stokki_codigo, wms_recebimento_id FROM portal_entradas "
                         "WHERE chave_nfe = ? AND status != 'CANCELADO' LIMIT 1", (chave,)).fetchone()
    except sqlite3.OperationalError:  # banco sem interno/portal_entradas (ainda nao criadas)
        e = None
    if e:
        return {"origem": "portal", "recebimento_id": e["wms_recebimento_id"],
                "codigo": e["stokki_codigo"] or "entrada anunciada no portal"}
    return None


# --- Leitura ------------------------------------------------------------------

def _nome_embarcador(cnpj: str, conn_ch) -> str:
    try:
        cliente = auth_cliente.buscar_embarcador(conn_ch, cnpj)
    except Exception:  # noqa: BLE001
        cliente = None
    return cliente["nome"] if cliente else f"CNPJ {cnpj}"


def _resultado(row, pe=None) -> dict:
    return {"id": row["id"], "chave": row["chave"], "numero_nf": row["numero_nf"], "embarcador": row["embarcador"],
            "estado": row["estado"], "tem_pe": row["estado"] in (COM_PE, RESOLVIDA),
            "segurada": row["estado"] == SEGURADA, "recebimento_id": row["recebimento_id"],
            "codigo": (pe or {}).get("codigo", ""), "aviso": row["aviso_resumo"]}


def ler(conn, texto, usuario: str, config: dict, avisar=None) -> dict:
    """Le uma chave. Idempotente: a mesma NF lida de novo reconfere, nunca avisa duas vezes."""
    chave = chave_valida(texto)
    if not chave:
        raise ErroDanfe("Código inválido: leia o código de barras da DANFE (chave de 44 dígitos) ou digite-a inteira.")
    garantir_tabelas(conn)
    conn.row_factory = sqlite3.Row
    p = partes(chave)
    pe = localizar_pe(conn, chave)
    row = conn.execute("SELECT * FROM wms_danfe_leituras WHERE chave = ?", (chave,)).fetchone()
    if row is None:
        try:
            conn_ch = ch.conectar()
            try:
                nome = _nome_embarcador(p["cnpj"], conn_ch)
            finally:
                conn_ch.close()
        except Exception:  # noqa: BLE001
            nome = f"CNPJ {p['cnpj']}"
        conn.execute("INSERT INTO wms_danfe_leituras (chave, numero_nf, cnpj_emitente, embarcador, estado, lido_por, lido_em) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (chave, p["numero"], p["cnpj"], nome, SEGURADA, usuario, _agora()))
        conn.commit()  # solta a escrita ANTES do aviso: e-mail/WhatsApp/chamado abrem outras conexoes e esperariam por esta
        row = conn.execute("SELECT * FROM wms_danfe_leituras WHERE chave = ?", (chave,)).fetchone()
    if row["estado"] == LIBERADA:
        return _resultado(row, pe)
    if pe:
        conn.execute("UPDATE wms_danfe_leituras SET estado = ?, recebimento_id = ?, origem_pe = ? WHERE id = ?",
                     (RESOLVIDA if row["estado"] == SEGURADA and row["aviso_em"] else COM_PE,
                      pe["recebimento_id"], pe["origem"], row["id"]))
    elif not row["aviso_em"]:
        resumo = (avisar or avisar_sem_pe)(conn, dict(row), config)
        conn.execute("UPDATE wms_danfe_leituras SET aviso_em = ?, aviso_resumo = ?, chamado_id = ? WHERE id = ?",
                     (_agora(), resumo.get("texto", ""), resumo.get("chamado_id"), row["id"]))
    conn.commit()
    return _resultado(conn.execute("SELECT * FROM wms_danfe_leituras WHERE id = ?", (row["id"],)).fetchone(), pe)


def seguradas(conn) -> list[dict]:
    """NFs seguradas. Reconfere cada uma antes: o #PE que apareceu desde a leitura solta a NF sozinho."""
    garantir_tabelas(conn)
    conn.row_factory = sqlite3.Row
    for row in conn.execute("SELECT * FROM wms_danfe_leituras WHERE estado = ?", (SEGURADA,)).fetchall():
        pe = localizar_pe(conn, row["chave"])
        if pe:
            conn.execute("UPDATE wms_danfe_leituras SET estado = ?, recebimento_id = ?, origem_pe = ? WHERE id = ?",
                         (RESOLVIDA, pe["recebimento_id"], pe["origem"], row["id"]))
    conn.commit()
    return [_resultado(r) for r in conn.execute(
        "SELECT * FROM wms_danfe_leituras WHERE estado = ? ORDER BY id", (SEGURADA,))]


def liberar(conn, leitura_id: int, texto: str, usuario: str) -> dict:
    """Escritorio solta a NF mesmo sem #PE (ex.: #PE lancado direto na Stokki de embarcador fora do espelho)."""
    texto = str(texto or "").strip()
    if not texto:
        raise ErroDanfe("Escreva o motivo da liberação.")
    garantir_tabelas(conn)
    conn.row_factory = sqlite3.Row
    cur = conn.execute("UPDATE wms_danfe_leituras SET estado = ?, liberado_por = ?, liberado_texto = ?, liberado_em = ? "
                       "WHERE id = ? AND estado = ?", (LIBERADA, usuario, texto[:300], _agora(), int(leitura_id), SEGURADA))
    conn.commit()
    if not cur.rowcount:
        raise ErroDanfe("Essa NF não está segurada.")
    return _resultado(conn.execute("SELECT * FROM wms_danfe_leituras WHERE id = ?", (int(leitura_id),)).fetchone())


# --- Avisos -------------------------------------------------------------------

def texto_aviso(nome: str, numero: str) -> str:
    return (f"A NF {numero} de {nome} chegou ao galpão da Freshlog, mas não encontramos um Pedido de Entrada lançado "
            f"para ela. Sem o Pedido de Entrada não conseguimos receber a carga: lance-o em Pedidos de Entrada no "
            f"portal ou fale com o atendimento.")


def _emails_do_embarcador(cnpj: str, db_path) -> tuple[list, bool]:
    """(emails, desligado_pelo_cliente) pela preferencia do tipo chegada_recebimento."""
    for emb in preferencias_notificacao.carregar_embarcadores(TIPO_NOTIFICACAO, chave="stkkc_id", db_path=db_path).values():
        if emb.get("cnpj") == cnpj:
            return list(emb["emails"]), bool(emb["desligado"])
    return [], False


def avisar_sem_pe(conn, leitura: dict, config: dict, *, conn_ch=None, enviar=None, whatsapp=None) -> dict:
    """Embarcador (e-mail; chamado no chat so quando o tipo esta ligado) + atendimento (WhatsApp).
    Devolve {"texto": resumo das tres vias, "chamado_id"}. Cada via falha sozinha."""
    enviar = enviar or email_utils.enviar_email
    whatsapp = whatsapp or notificar_whatsapp.despachar
    cnpj, numero, nome = leitura["cnpj_emitente"], leitura["numero_nf"], leitura["embarcador"]
    texto = texto_aviso(nome, numero)
    db_path = _caminho_do_banco(conn)
    forcar = forcar_destino_do_config(config)
    ativo = email_utils.notificacoes_automaticas_ativas(config) or bool(forcar)
    resumo, chamado_id = {}, None

    try:
        decisao = decidir(TIPO_NOTIFICACAO, cnpj, fallback_acao=acao_do_config(ativo, forcar), fallback_piloto=forcar,
                          db_path=db_path)
        piloto = decisao.destino_piloto if decisao.acao == "PILOTO" else ""
        if decisao.acao == "ENVIAR" and decisao.origem == "config":
            piloto = forcar or EMAIL_TESTE  # nasce preso: so a tela solta pro cliente real
        emails, desligado = _emails_do_embarcador(cnpj, db_path)
        if decisao.acao == "NAO":
            resumo["email"] = "embarcador não avisado (desligado na tela Notificações)"
        elif desligado and not piloto:
            resumo["email"] = "embarcador não avisado (desligado pelo cliente)"
        elif not (emails or piloto):
            resumo["email"] = "embarcador sem e-mail cadastrado"
        else:
            destinos = [piloto] if piloto else emails
            aviso = _aviso_redirecionado({"emails": emails}, bool(piloto))
            corpo = _envelope("NF sem Pedido de Entrada",
                              aviso + _paragrafo(html.escape(texto)), "Freshlog Logística - aviso automático do recebimento.")
            ok = enviar(destinos, f"[Fresh Log] NF {numero} sem Pedido de Entrada", corpo, (config or {}).get("email", {}))
            resumo["email"] = ("e-mail ao embarcador enviado" if not piloto else "e-mail redirecionado (piloto)") if ok else "e-mail falhou"
            if ok and not piloto:  # o chat do cliente so abre quando o aviso real esta ligado
                conn_ch = conn_ch or ch.conectar()
                cliente = auth_cliente.buscar_embarcador(conn_ch, cnpj)
                if cliente:
                    chamado = ch.criar_chamado(conn_ch, cliente, ch.ORIGEM_SISTEMA, ch.STATUS_AGUARDANDO_FL,
                                               assunto="NF sem Pedido de Entrada", area="recebimento", pedido_ref=f"NF {numero}")
                    ch.mensagem_sistema(conn_ch, chamado, texto)
                    chamado_id = chamado["id"]
                    resumo["chamado"] = f"chamado #{chamado_id} aberto"
    except Exception as e:  # noqa: BLE001 - aviso nunca desfaz a leitura
        logger.exception("NF %s: aviso ao embarcador falhou", numero)
        resumo["email"] = f"aviso ao embarcador falhou ({e})"

    try:
        grupo = ((config or {}).get("whatsapp_notificacoes") or {}).get("grupo_atendimento_id")
        if grupo:
            via = ", ".join(v for v in (resumo.get("email"), resumo.get("chamado")) if v)
            situacao = whatsapp(config, "wms_danfe", "nf_sem_pe",
                                f"⚠️ *NF sem Pedido de Entrada*\nNF {numero} · {nome}\nChegou ao galpão sem PE lançado; "
                                f"o Receber dessa NF está segurado. ({via})", f"danfe:{leitura['chave']}", grupo_id=grupo)
            resumo["whatsapp"] = f"WhatsApp do atendimento: {situacao}"
        else:
            resumo["whatsapp"] = "WhatsApp do atendimento desligado (falta grupo_atendimento_id)"
    except Exception as e:  # noqa: BLE001
        logger.exception("NF %s: WhatsApp do atendimento falhou", numero)
        resumo["whatsapp"] = f"WhatsApp falhou ({e})"
    return {"texto": " · ".join(resumo.values()), "chamado_id": chamado_id}

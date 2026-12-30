# -*- coding: utf-8 -*-
"""
agente_logistica/ficha.py

Ficha do pedido: junta num dict tudo o que o sistema sabe de um pedido-base (agente, Stokki, vigia,
agendamento, rascunho, tentativas, chamados, tratativas, marcas, casos). So faz SELECT, sem rede.

Cada bloco e lido isolado: tabela ausente conta como vazia, e erro num bloco vira o valor vazio dele,
com log, sem derrubar os outros.
"""
import logging
import sqlite3
from datetime import date

from agente_logistica import banco, casos, datas
from agente_logistica.data_devida import ROTULOS_SEM_DATA
from agente_logistica.sensiveis import DESTINATARIO, EMBARCADOR, chave_documento
from nucleo import banco as nucleo_banco
from nucleo.prontidao_stokki import codigos_base
from vigia.vigiar import _consultar

logger = logging.getLogger(__name__)

MAX_TRATATIVAS = 20
BLOCOS = ("data_devida", "situacao", "desfecho", "stokki", "vigia", "agendamento", "rascunho", "tentativas", "chamados",
          "tratativas", "canhoto_manual", "marcas", "transportadora", "sensivel",
          "casos")


def montar(codigo: str, conn: sqlite3.Connection | None = None, blocos=None) -> dict | None:
    """A ficha do pedido, ou None se ele nao existe em lugar nenhum. Aceita '#PS-1' e a reentrega
    'PS-1-R1'; no codigo combinado ('PS-1, PS-2') vale o primeiro. `conn` precisa de row_factory=Row.
    `blocos` (nomes de BLOCOS) limita o que e lido: o que fica de fora nem e consultado, sai com o valor
    vazio e nao conta para dizer se o pedido existe."""
    base = next(iter(codigos_base(codigo)), "")
    if not base:
        return None
    blocos = BLOCOS if blocos is None else blocos
    if conn is None:
        conn = nucleo_banco.abrir(banco.DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            return _montar(conn, base, blocos)
        finally:
            conn.close()
    return _montar(conn, base, blocos)


def _montar(conn: sqlite3.Connection, base: str, blocos) -> dict | None:
    def ler(vazio, leitor, *args):
        try:
            return leitor(conn, base, *args)
        except Exception:  # noqa: BLE001 - um bloco com problema nao derruba a ficha
            logger.exception(f"{base}: falha em {leitor.__name__}, segue sem esse bloco")
            return vazio

    def bloco(nome, vazio, leitor, *args):
        return ler(vazio, leitor, *args) if nome in blocos else vazio

    pedidos = ler([], _pedidos)
    # O pedido sem servico na Vuupt aparece nos outros modulos pelo id sintetico -id_pool.
    ids = {i for p in pedidos for i in (p["vuupt_service_id"], -(p.get("id_pool") or 0)) if i}
    situacao = bloco("situacao", None, _situacao)
    ficha = {
        "codigo_base": base,
        "data_devida": bloco("data_devida", None, _data_devida, situacao),
        "situacao": situacao,
        "desfecho": bloco("desfecho", None, _desfecho),
        "stokki": bloco("stokki", {"status": None, "retrato_em": None, "desconhecida": True}, _stokki),
        "vigia": bloco("vigia", None, _vigia, situacao),
        "agendamento": bloco("agendamento", {"pedido_de_data": None, "origens": []}, _agendamento),
        "rascunho": bloco("rascunho", None, _rascunho, ids),
        "tentativas": bloco("tentativas", [], _tentativas, pedidos),
        "chamados": bloco("chamados", [], _chamados),
        "tratativas": bloco("tratativas", [], _tratativas),
        "canhoto_manual": bloco("canhoto_manual", False, _canhoto_manual),
        "marcas": bloco("marcas", dict.fromkeys(("dedicado", "segurado", "area_nao_atendida", "pausado"), False),
                        _marcas, ids),
        "transportadora": bloco("transportadora", None, _transportadora),
        "sensivel": bloco("sensivel", {"destinatario": None, "embarcador": None}, _sensivel, situacao, pedidos),
        "casos": bloco("casos", [], _casos),
    }
    existe = (pedidos or not ficha["stokki"]["desconhecida"] or any(ficha["agendamento"].values())
              or any(ficha["marcas"].values())
              or any(ficha[b] for b in ("data_devida", "situacao", "desfecho", "vigia", "rascunho", "chamados",
                                        "tratativas", "canhoto_manual", "transportadora", "casos"))
              or ler([], _paradas))   # pedido antigo: so a parada, sem linha em nucleo_pedidos
    return ficha if existe else None


def _da_base(conn: sqlite3.Connection, base: str, tabela: str, coluna: str, resto: str = "") -> list[dict]:
    """Linhas cujo codigo e deste pedido. O LIKE so corta o volume; quem decide e codigos_base
    ('#PS-1-R1' e 'PS-1, PS-2' sao do PS-1; 'PS-10' nao)."""
    return [dict(r) for r in _consultar(conn, f"SELECT * FROM {tabela} WHERE {coluna} LIKE ? {resto}", (f"%{base}%",))
            if base in codigos_base(r[coluna])]


def _linha(conn: sqlite3.Connection, tabela: str, coluna: str, valor: str, resto: str = "") -> dict | None:
    linhas = _consultar(conn, f"SELECT * FROM {tabela} WHERE {coluna} = ? {resto}", (valor,))
    return dict(linhas[0]) if linhas else None


# ── nucleo ────────────────────────────────────────────────────────────────

def _pedidos(conn, base) -> list[dict]:
    return _da_base(conn, base, "nucleo_pedidos", "codigo", "ORDER BY rowid")


def _paradas(conn, base) -> list[dict]:
    return _da_base(conn, base, "nucleo_paradas", "codigo")


def _tentativas(conn, base, pedidos) -> list[dict]:
    """O mesmo historico de tabela_pedidos.tentativas, lido so para este pedido (la a consulta remonta a
    tabela inteira): as paradas que terminaram, mais o estado atual de cada servico aberto, em rota ou fechado."""
    paradas = [dict(r) for r in _consultar(conn, """
        SELECT r.data_rota AS data, p.codigo, p.situacao, p.motivo_texto AS motivo, r.nome AS rota, r.id AS rota_id,
               r.motorista_nome AS motorista, p.completed_at AS conclusao
        FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id
        WHERE p.codigo LIKE ? ORDER BY r.data_rota, p.id
    """, (f"%{base}%",)) if base in codigos_base(r["codigo"])]
    ultima = {p["codigo"]: p for p in paradas}
    lista = [p for p in paradas if p["situacao"] in ("ENTREGUE", "PARCIAL", "INSUCESSO")]
    for s in pedidos:
        if s["status"] not in ("ABERTO", "EM_ROTA", "CANCELADO", "RETIRADA"):
            continue
        parada = ultima.get(s["codigo"], {})
        rota = parada if s["status"] == "EM_ROTA" else {}
        data = parada.get("data") or (s["agendamento_inicio"] or s["criado_em_provedor"] or s["criado_em"] or "")[:10]
        lista.append({"data": data, "codigo": s["codigo"], "situacao": s["status"], "motivo": None,
                      "rota": rota.get("rota"), "rota_id": rota.get("rota_id"), "motorista": rota.get("motorista"),
                      "conclusao": None})
    # a mesma parada em duas rotas do dia conta uma vez, como em tabela_pedidos
    unicas = {}
    for t in lista:
        unicas.setdefault((t["data"], t["codigo"], t["situacao"], t["motivo"]), t)
    return sorted(unicas.values(), key=lambda t: t["data"] or "")


# ── agente ────────────────────────────────────────────────────────────────

def _situacao(conn, base) -> dict | None:
    return _linha(conn, "agente_situacoes", "codigo_base", base)


def _desfecho(conn, base) -> dict | None:
    return _linha(conn, "agente_desfechos", "codigo_base", base)


def _casos(conn, base) -> list[dict]:
    # casos.do_pedido nao trata tabela ausente; _consultar trata
    if not _consultar(conn, "SELECT 1 FROM agente_casos WHERE codigo_base = ? LIMIT 1", (base,)):
        return []
    return casos.do_pedido(conn, base)


def _data_devida(conn, base, situacao) -> dict | None:
    d = _linha(conn, "agente_datas_devidas", "codigo_base", base)
    if not d:
        return None
    motivo = None
    if not d["data_vigente"]:   # corrigido a mao segue com fonte SEM_DATA, mas ja tem data
        # O motivo guardado e o da primeira visao; o da situacao e o da ultima apuracao.
        motivo = situacao["motivo"] if situacao else ROTULOS_SEM_DATA.get(d["sem_data_motivo"])
    return {
        "original": d["data_original"], "vigente": d["data_vigente"], "fonte": d["fonte"],
        "explicacao": d["explicacao"], "teto_estourado": bool(d["teto_estourado"]),
        "tipo_atendimento": d["tipo_atendimento"], "retroativa": bool(d["retroativa"]),
        "sem_data_motivo": motivo, "historico": datas.historico(conn, base),
    }


def _sensivel(conn, base, situacao, pedidos) -> dict:
    pedido = pedidos[-1] if pedidos else {}
    apurado = situacao or {}

    def marca(tipo: str, documento) -> dict | None:
        return _linha(conn, "clientes_sensiveis", "documento", chave_documento(documento),
                      f"AND tipo = '{tipo}' AND ativo = 1")

    return {"destinatario": marca(DESTINATARIO, apurado.get("destinatario_doc") or pedido.get("destinatario_codigo")),
            "embarcador": marca(EMBARCADOR, apurado.get("embarcador_doc") or pedido.get("remetente_codigo"))}


# ── Stokki e vigia ────────────────────────────────────────────────────────

def _stokki(conn, base) -> dict:
    # Direto na tabela: carregar_retrato_stokki abre outra conexao e cria tabela, e a ficha so le.
    aberto = _linha(conn, "vigia_stokki_abertos", "codigo", base)
    listagem = _consultar(conn, "SELECT concluida_em FROM vigia_listagens ORDER BY id DESC LIMIT 1")
    return {"status": aberto["status_stokki"] if aberto else None,
            "retrato_em": listagem[0]["concluida_em"] if listagem else None, "desconhecida": aberto is None}


def _vigia(conn, base, situacao) -> dict | None:
    linhas = _da_base(conn, base, "vigia_pedidos", "codigo", "ORDER BY desde DESC")
    if not linhas:
        return None
    ativo = situacao["codigo_ativo"] if situacao else None
    v = next((x for x in linhas if x["codigo"] == ativo), linhas[0])
    return {"estado": v["estado"], "motivo": v["motivo"], "desde": v["desde"], "vence_em": v["vence_em"],
            "vencido": bool(v["vencido"]),
            # decisao tomada em outro estado nao vale mais
            "decisao": next((d for d in _da_base(conn, base, "vigia_decisoes", "codigo")
                             if (d["codigo"], d["estado"]) == (v["codigo"], v["estado"])), None)}


# ── agendamento e planejamento ────────────────────────────────────────────

def _agendamento(conn, base) -> dict:
    pedidos = _da_base(conn, base, "agendamentos_pedido", "pedido", "ORDER BY id DESC")
    return {"pedido_de_data": pedidos[0] if pedidos else None,
            "origens": _da_base(conn, base, "agendamentos_origem", "codigo", "ORDER BY gravado_em, data")}


def _rascunho(conn, base, ids) -> dict | None:
    """O rascunho ativo de hoje em diante, do lote mais recente da data (mesmo criterio do vigia)."""
    for r in _consultar(conn, """
        SELECT r.data_alvo, r.status, r.nome, p.service_id, p.codigo
        FROM rascunhos_parada p JOIN rascunhos_rota r ON r.id = p.rascunho_id
        WHERE r.status IN ('RASCUNHO', 'OFERTADA', 'ERRO_ENVIO') AND r.data_alvo >= ?
          AND r.lote_id = (SELECT r2.lote_id FROM rascunhos_rota r2
                           WHERE r2.data_alvo = r.data_alvo AND r2.status != 'DESCARTADO'
                           ORDER BY r2.criado_em DESC, r2.id DESC LIMIT 1)
        ORDER BY r.data_alvo, r.id
    """, (date.today().isoformat(),)):
        if r["service_id"] in ids or base in codigos_base(r["codigo"]):
            return {"data_alvo": r["data_alvo"], "status": r["status"], "nome": r["nome"]}
    return None


# ── atendimento e marcas ──────────────────────────────────────────────────

def _chamados(conn, base) -> list[dict]:
    # tipo (CLIENTE | MOTORISTA) veio por ALTER TABLE: banco antigo nao tem
    return [{c: r.get(c) for c in ("id", "assunto", "status", "criado_em", "tipo")}
            for r in _da_base(conn, base, "portal_chamados", "pedido_ref", "ORDER BY id DESC")]


def _tratativas(conn, base) -> list[dict]:
    return _da_base(conn, base, "tratativas_pedido", "pedido_code", "ORDER BY id DESC")[:MAX_TRATATIVAS]


def _canhoto_manual(conn, base) -> bool:
    return bool(_da_base(conn, base, "canhotos_manuais", "codigo"))


def _marcas(conn, base, ids) -> dict:
    def marcado(tabela: str, coluna: str, onde: str = "1 = 1", params=()) -> bool:
        # SELECT *: pedidos_area_notificada de antes de 26/11 nao tem a coluna codigo
        linhas = map(dict, _consultar(conn, f"SELECT * FROM {tabela} WHERE {onde}", params))
        return any(r.get("service_id") in ids or base in codigos_base(r.get(coluna)) for r in linhas)

    return {
        "dedicado": marcado("pedidos_dedicados", "codigo_pedido", "removido_em IS NULL"),
        "segurado": marcado("pedidos_segurados", "codigo", "data_nova > ?", (date.today().isoformat(),)),
        "area_nao_atendida": marcado("pedidos_area_notificada", "codigo"),
        "pausado": marcado("pedidos_pausados_cliente", "codigo", "retomado_em IS NULL"),
    }


def _transportadora(conn, base) -> str | None:
    for tabela, ordem in (("batimento_pedidos", "visto_em"), ("expedicao_coletas_fila", "id_stokki")):
        for r in _da_base(conn, base, tabela, "codigo", f"ORDER BY {ordem} DESC"):
            if r["transportadora"]:
                return r["transportadora"]
    return None

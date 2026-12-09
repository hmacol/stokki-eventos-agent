# -*- coding: utf-8 -*-
"""
painel_agentes/retornos.py

Recebimento de retornos (Hugo, 23/10/2026): o motorista volta ao galpao
com os pedidos que nao entregou, descarrega no pallet e o recebedor confere
pelo celular (tela /retornos). Substitui o lancamento que era feito no
Fresh Hub do Lovable, agora ligado ao nosso fluxo.

Regras combinadas com o Hugo (spec 2026-10-23-recebimento-retornos-design.md):
- entra todo insucesso, de qualquer origem da baixa, e toda entrega
  parcial; so fica de fora o "Nao coletado";
- o recebedor confere caixas, avaria (com foto), confirma ou corrige o
  motivo e pode deixar observacao; foto da carga e assinatura do motorista
  sao obrigatorias por descarga;
- a confirmacao so registra e avisa: nao segura nem libera reentrega;
- divergencia (caixas diferentes, avaria, motivo corrigido) e parcial
  recebida viram mensagem no grupo "Alertas" do /atendimento;
- retorno nao recebido ate 07h do proximo dia util vira alerta no mesmo
  grupo (alertar_retornos_atrasados.py).

Fonte dos retornos: a ultima baixa da parada gravada no nucleo
(nucleo_eventos: INSUCESSO/PARCIAL do app proprio ou da sincronizacao), com
os dados de nucleo_paradas + nucleo_rotas. Servico apagado na Vuupt depois
da baixa nao tira o retorno da lista. A chave do recebimento e a parada
(nucleo_paradas.id), nunca so o codigo: reentrega reaproveita codigo.
"""
import json
import logging
import shutil
import sqlite3
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

import grupos_equipe
from insucesso_entrega.motivos_falha import MOTIVOS_FALHA
from nucleo.normalizacao import normalizar_codigo

_RAIZ = Path(__file__).parent.parent
for _p in (_RAIZ, _RAIZ / "roteirizacao"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import pedidos_retornando  # noqa: E402

logger = logging.getLogger("painel.retornos")

DB_PATH = Path(__file__).parent.parent / "dados" / "dados.db"
PASTA_ARQUIVOS = Path(__file__).parent.parent / "dados" / "retornos"  # dados/retornos/<descarga_id>/
MAX_FOTO_BYTES = 10 * 1024 * 1024
NOME_GRUPO = "Alertas"
AUTOR_ALERTA = "Recebimento de retornos"
JANELA_DIAS = 7
NAO_COLETADO_VUUPT = 5744
TEXTO_PARCIAL = "PARCIAL: avisar o cliente e solicitar a entrada no estoque"


class ErroRetorno(Exception):
    """Mensagem pro usuario (vira 400 na API)."""


def conectar(caminho=None) -> sqlite3.Connection:
    conn = sqlite3.connect(caminho or DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS retornos_descargas (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            motorista_nome   TEXT,
            motorista_cpf    TEXT,
            recebedor        TEXT,
            usuario          TEXT,
            recebido_em      TEXT,
            fotos_carga      TEXT,
            assinatura       TEXT,
            tem_divergencia  INTEGER NOT NULL DEFAULT 0,
            criado_em        TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS retornos_recebidos (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            descarga_id       INTEGER NOT NULL,
            parada_id         INTEGER NOT NULL UNIQUE,
            rota_id           INTEGER,
            service_id        INTEGER,
            codigo            TEXT,
            embarcador        TEXT,
            parcial           INTEGER NOT NULL DEFAULT 0,
            caixas_esperadas  INTEGER,
            caixas_recebidas  INTEGER,
            avaria            INTEGER NOT NULL DEFAULT 0,
            fotos_avaria      TEXT,
            motivo_original   TEXT,
            motivo_confirmado TEXT,
            motivo_corrigido  INTEGER NOT NULL DEFAULT 0,
            observacao        TEXT,
            divergente        INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_retornos_recebidos_service ON retornos_recebidos (service_id);
        CREATE INDEX IF NOT EXISTS idx_retornos_recebidos_codigo ON retornos_recebidos (codigo);
        CREATE TABLE IF NOT EXISTS retornos_alertas_atraso (
            parada_id   INTEGER PRIMARY KEY,
            alertado_em TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS retornos_encerrados (
            parada_id    INTEGER PRIMARY KEY,
            codigo       TEXT,
            motivo       TEXT NOT NULL,
            usuario      TEXT,
            encerrado_em TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS retornos_config (
            chave TEXT PRIMARY KEY,
            valor TEXT NOT NULL
        );
    """)
    # Dia de inicio = primeiro uso (o deploy). O que caiu antes ja foi
    # recebido e lancado no Lovable: nem lista nem cobranca olham pra tras.
    conn.execute("INSERT OR IGNORE INTO retornos_config (chave, valor) VALUES ('inicio', ?)",
                 (date.today().isoformat(),))
    conn.commit()
    pedidos_retornando.garantir_tabela(conn)  # fora de transacao aberta (executescript comita)
    return conn


def inicio(conn) -> str:
    return conn.execute("SELECT valor FROM retornos_config WHERE chave = 'inicio'").fetchone()[0]


def definir_inicio(conn, dia: date) -> None:
    conn.execute("INSERT INTO retornos_config (chave, valor) VALUES ('inicio', ?) "
                 "ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor", (dia.isoformat(),))
    conn.commit()


def agent_ids_lalamove(config: dict) -> set[int]:
    """Agente virtual da Lalamove na Vuupt (lalamove.agent_id_vuupt): retorno
    de Lalamove fica fora desta tela (spec, secao 3)."""
    agente = int((config.get("lalamove") or {}).get("agent_id_vuupt") or 0)
    return {agente} if agente else set()


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _normalizar_texto(texto) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(sem_acento.lower().split())


def motivos_validos() -> list[str]:
    """Motivos que o recebedor pode escolher ao corrigir (sem "Nao coletado")."""
    return sorted({m["texto"] for k, m in MOTIVOS_FALHA.items() if k != NAO_COLETADO_VUUPT})


def _ids_nao_coletado(conn) -> set[int]:
    try:
        return {r[0] for r in conn.execute(
            "SELECT id FROM motivos_ocorrencia WHERE vuupt_failed_reason_id = ? OR motivo_texto LIKE 'N_o coletado%'",
            (NAO_COLETADO_VUUPT,))}
    except sqlite3.OperationalError:
        return set()  # tabela do app proprio ausente


def _nomes_agentes(conn) -> dict[int, str]:
    """Nome do agente pelo cadastro de usuarios da Vuupt. O nucleo so tira o
    nome da planilha BD_MOTORISTAS: agente que saiu dela fica sem nome e sem
    CPF na rota, e todos caiam num card "Sem motorista" so."""
    try:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT id, nome FROM nucleo_cadastros_vuupt WHERE tipo = 'usuario' AND nome IS NOT NULL")}
    except sqlite3.OperationalError:
        return {}  # cadastro nasce no relatorio financeiro


def eh_nao_coletado(failed_reason_id, motivo_id, motivo_texto, ids_nao_coletado: set[int]) -> bool:
    return (failed_reason_id == NAO_COLETADO_VUUPT
            or (motivo_id is not None and motivo_id in ids_nao_coletado)
            # prefixo: pega "Nao Coletado - Nao Encontrado" e "- Nao Coube" (25/11)
            or _normalizar_texto(motivo_texto).startswith("nao coletado"))


# Paradas que sao retorno esperado. O filtro de "Nao coletado" fica em Python.
# Vale a ultima baixa que o NUCLEO gravou (nucleo_eventos), nao so a situacao
# da parada: a situacao e reescrita pelo espelho da Vuupt, e servico apagado
# la vira CANCELADA / fora_da_rota mesmo com a carga no carro do motorista
# (PS-44985-R2, 30/11). A situacao continua valendo pra parada sem historico.
_SQL_RETORNOS = """
    SELECT p.id AS parada_id, p.rota_id, p.service_id, p.codigo, p.destinatario_nome, p.remetente_nome,
           p.volume_caixas, COALESCE(b.tipo, p.situacao) AS baixa, p.motivo_id, p.motivo_texto,
           p.failed_reason_id, p.completed_at,
           r.motorista_nome, r.motorista_cpf, r.nome AS rota_nome, r.agent_id,
           CASE WHEN pr.id IS NOT NULL THEN substr(pr.criado_em, 1, 10)
                ELSE COALESCE(substr(p.completed_at, 1, 10), r.data_rota) END AS dia_insucesso,
           pr.id IS NOT NULL AS retirado, pr.motivo AS retirado_motivo
    FROM nucleo_paradas p
    JOIN nucleo_rotas r ON r.id = p.rota_id
    LEFT JOIN nucleo_eventos b ON b.id = (
        SELECT e.id FROM nucleo_eventos e
        WHERE e.parada_id = p.id AND e.tipo IN ('ENTREGUE', 'PARCIAL', 'INSUCESSO')
        ORDER BY e.ocorrido_em DESC, e.id DESC LIMIT 1)
    LEFT JOIN retornos_recebidos rr ON rr.parada_id = p.id
    LEFT JOIN pedidos_retornando pr ON pr.parada_id = p.id AND pr.recebido_em IS NULL
    WHERE (COALESCE(b.tipo, p.situacao) IN ('INSUCESSO', 'PARCIAL') OR pr.id IS NOT NULL)
"""


def _pedido(row, nomes_agentes: dict[int, str]) -> dict:
    retirado = bool(row["retirado"])  # tirado de rota iniciada: esta no carro (pedidos_retornando)
    parcial = row["baixa"] == "PARCIAL" and not retirado
    tipo = "RETIRADO" if retirado else ("PARCIAL" if parcial else "INSUCESSO")
    agente = row["agent_id"]
    nome = (row["motorista_nome"] or nomes_agentes.get(agente)
            or (f"Agente {agente}" if agente else "Sem motorista"))
    return {"parada_id": row["parada_id"], "rota_id": row["rota_id"], "service_id": row["service_id"],
            "codigo": row["codigo"], "destinatario": row["destinatario_nome"] or "",
            "embarcador": row["remetente_nome"] or "", "parcial": parcial, "tipo": tipo,
            "caixas_esperadas": None if parcial else row["volume_caixas"],
            "motivo": (f"Retirado da rota: {row['retirado_motivo'] or ''}".strip() if retirado
                       else row["motivo_texto"] or ""), "baixa_em": row["completed_at"] or "",
            "dia_insucesso": row["dia_insucesso"], "rota_nome": row["rota_nome"] or "",
            "motorista_nome": nome, "motorista_cpf": row["motorista_cpf"] or "", "agent_id": agente,
            "retornando_id": None, "chave": str(row["parada_id"])}


# Retornando que o nucleo nunca espelhou (pedido incluido na rota enviada e
# tirado antes do sync): sem parada, a chave da tela e do recebimento e o id
# de pedidos_retornando ("retornando_id", chave "r<id>"), que nao colide com
# parada_id. retornos_recebidos continua so com parada (NOT NULL UNIQUE).
_SQL_RETORNANDO_SEM_PARADA = """
    SELECT pr.id, pr.service_id, pr.codigo, pr.motivo, pr.criado_em, pr.agent_id, pr.motorista_nome,
           (SELECT r.nome FROM nucleo_rotas r WHERE r.vuupt_route_id = pr.vuupt_route_id
            ORDER BY r.id DESC LIMIT 1) AS rota_nome,
           (SELECT r.motorista_cpf FROM nucleo_rotas r WHERE r.vuupt_route_id = pr.vuupt_route_id
            ORDER BY r.id DESC LIMIT 1) AS motorista_cpf
    FROM pedidos_retornando pr
    WHERE pr.recebido_em IS NULL AND pr.parada_id IS NULL
"""


def _pedido_sem_parada(row, nomes_agentes: dict[int, str]) -> dict:
    agente = row["agent_id"]
    nome = (row["motorista_nome"] or nomes_agentes.get(agente)
            or (f"Agente {agente}" if agente else "Sem motorista"))
    return {"parada_id": None, "rota_id": None, "service_id": row["service_id"], "codigo": row["codigo"],
            "destinatario": "", "embarcador": "", "parcial": False, "tipo": "RETIRADO",
            "caixas_esperadas": None, "motivo": f"Retirado da rota: {row['motivo'] or ''}".strip(),
            "baixa_em": "", "dia_insucesso": (row["criado_em"] or "")[:10], "rota_nome": row["rota_nome"] or "",
            "motorista_nome": nome, "motorista_cpf": row["motorista_cpf"] or "", "agent_id": agente,
            "retornando_id": row["id"], "chave": f"r{row['id']}"}


def _chave_motorista(p: dict) -> str:
    # Rota da Vuupt nao traz CPF: o agente separa motoristas de mesmo nome.
    return p["motorista_cpf"] or (f"agente-{p['agent_id']}" if p["agent_id"] else p["motorista_nome"])


def _agrupar(pedidos: list[dict], hoje: date) -> list[dict]:
    grupos: dict[str, dict] = {}
    for p in pedidos:
        chave = _chave_motorista(p)
        g = grupos.setdefault(chave, {"chave": chave, "motorista_nome": p["motorista_nome"],
                                      "motorista_cpf": p["motorista_cpf"], "pedidos": []})
        g["pedidos"].append(p)
    for g in grupos.values():
        g["pedidos"].sort(key=lambda p: (p["dia_insucesso"], p["codigo"] or ""))
        g["total_caixas"] = sum(p["caixas_esperadas"] or 0 for p in g["pedidos"])
        g["mais_antigo"] = g["pedidos"][0]["dia_insucesso"]
        g["desde_ontem"] = g["mais_antigo"] < hoje.isoformat()
    return sorted(grupos.values(), key=lambda g: (g["mais_antigo"], g["motorista_nome"]))


def _eh_lalamove(row, agent_ids_excluir) -> bool:
    return (row["agent_id"] in agent_ids_excluir
            or (row["motorista_nome"] or "").strip().upper().startswith("LALAMOVE"))


def _retornos_pendentes(conn, hoje: date, dias: int, agent_ids_excluir=frozenset()) -> list[dict]:
    pedidos_retornando.resolver_pendentes(conn)  # parada que o nucleo espelhou depois da retirada
    ids_nc = _ids_nao_coletado(conn)
    nomes = _nomes_agentes(conn)
    desde = max((hoje - timedelta(days=dias)).isoformat(), inicio(conn))
    rows = conn.execute(_SQL_RETORNOS + " AND rr.id IS NULL"
                        " AND p.id NOT IN (SELECT parada_id FROM retornos_encerrados)").fetchall()
    # Retirado (Retornando) esta no carro e segura o pedido ate ser recebido:
    # nao some pela janela de dias nem pelo filtro da Lalamove.
    pedidos = [_pedido(r, nomes) for r in rows
               if r["retirado"] or (
                   r["dia_insucesso"] and desde <= r["dia_insucesso"] <= hoje.isoformat()
                   and not eh_nao_coletado(r["failed_reason_id"], r["motivo_id"], r["motivo_texto"], ids_nc)
                   and not _eh_lalamove(r, agent_ids_excluir))]
    pedidos += [_pedido_sem_parada(r, nomes) for r in conn.execute(_SQL_RETORNANDO_SEM_PARADA)]
    return pedidos


def listar_pendentes(conn, hoje: date, dias: int = JANELA_DIAS, agent_ids_excluir=frozenset()) -> list[dict]:
    """Retornos esperados ainda nao recebidos, agrupados por motorista."""
    return _agrupar(_retornos_pendentes(conn, hoje, dias, agent_ids_excluir), hoje)


def encerrar_sem_recebimento(conn, itens: list[tuple[int, str]], motivo: str, usuario: str) -> int:
    """Tira da lista retornos que nao serao recebidos (ex.: o pedido foi entregue
    depois em reentrega). Baixa administrativa: nao cria descarga, foto nem
    assinatura. itens = [(parada_id, codigo)]. Devolve quantos foram encerrados."""
    n = 0
    for parada_id, codigo in itens:
        n += conn.execute("INSERT OR IGNORE INTO retornos_encerrados (parada_id, codigo, motivo, usuario, encerrado_em) "
                          "VALUES (?, ?, ?, ?, ?)", (parada_id, codigo, motivo, usuario, _agora())).rowcount
    conn.commit()
    return n


def reservar_descarga(conn) -> int:
    """Cria a descarga vazia so pra ter o id (pasta das fotos) antes de gravar."""
    cur = conn.execute("INSERT INTO retornos_descargas (criado_em) VALUES (?)", (_agora(),))
    conn.commit()
    return cur.lastrowid


def descartar_descarga(conn, descarga_id: int) -> None:
    """Apaga uma descarga reservada que nao chegou a ser confirmada, com os
    arquivos que ja tinham sido salvos."""
    conn.execute("DELETE FROM retornos_descargas WHERE id = ? AND recebido_em IS NULL", (descarga_id,))
    conn.commit()
    shutil.rmtree(PASTA_ARQUIVOS / str(descarga_id), ignore_errors=True)


def _extensao_imagem(conteudo: bytes) -> str | None:
    if conteudo.startswith(b"\xff\xd8"):
        return "jpg"
    if conteudo.startswith(b"\x89PNG"):
        return "png"
    if conteudo[:4] == b"RIFF" and conteudo[8:12] == b"WEBP":
        return "webp"
    return None


def salvar_arquivo(descarga_id: int, prefixo: str, conteudo: bytes) -> str:
    """Grava uma foto/assinatura em dados/retornos/<descarga_id>/ e devolve o
    nome do arquivo. So imagem (o celular manda JPEG; assinatura e PNG)."""
    if len(conteudo) > MAX_FOTO_BYTES:
        raise ErroRetorno("Foto muito grande (máximo 10 MB).")
    ext = _extensao_imagem(conteudo)
    if not ext:
        raise ErroRetorno("Arquivo não é uma foto.")
    pasta = PASTA_ARQUIVOS / str(descarga_id)
    pasta.mkdir(parents=True, exist_ok=True)
    n = sum(1 for x in pasta.iterdir() if x.name.startswith(prefixo + "_")) + 1
    nome = f"{prefixo}_{n}.{ext}"
    (pasta / nome).write_bytes(conteudo)
    return nome


def caminho_arquivo(descarga_id: int, nome: str) -> Path | None:
    """Caminho do arquivo da descarga, ou None se nao existir / sair da pasta."""
    pasta = (PASTA_ARQUIVOS / str(descarga_id)).resolve()
    alvo = (pasta / nome).resolve()
    if alvo.parent != pasta or not alvo.is_file():
        return None
    return alvo


def enviar_gcs(config: dict, descarga_id: int) -> None:
    """Copia os arquivos da descarga pro GCS (best-effort: falha so loga, o
    disco da VPS continua sendo a copia que a tela mostra)."""
    if not config.get("gcs"):
        return
    try:
        from documentos_pedido.storage_gcs import enviar_documento
        for arq in sorted((PASTA_ARQUIVOS / str(descarga_id)).iterdir()):
            enviar_documento(config, arq, f"RETORNO-{descarga_id}", "Retorno")
    except Exception as e:
        logger.warning("descarga %s: arquivos salvos em disco, mas nao subiram pro GCS: %s", descarga_id, e)


def _paradas_por_id(conn, ids: list[int]) -> dict[int, sqlite3.Row]:
    if not ids:
        return {}
    marcas = ",".join("?" * len(ids))
    sql = _SQL_RETORNOS.replace("WHERE (COALESCE(b.tipo", f"WHERE p.id IN ({marcas}) AND (COALESCE(b.tipo")
    sql = sql.replace("SELECT p.id AS parada_id", "SELECT rr.id AS recebido_id, p.id AS parada_id")
    return {r["parada_id"]: r for r in conn.execute(sql, ids)}


def registrar_descarga(conn, *, descarga_id: int, itens: list[dict], recebedor: str, usuario: str,
                       fotos_carga: list[str], assinatura: str) -> dict:
    """Grava a conferencia de uma descarga. Esperado, motivo original e
    motorista vem sempre do nucleo, nunca do que o celular mandou."""
    recebedor = " ".join((recebedor or "").split())
    if not recebedor:
        raise ErroRetorno("Informe o nome de quem recebeu.")
    if not itens:
        raise ErroRetorno("Marque pelo menos um pedido que veio nesta descarga.")
    if not fotos_carga:
        raise ErroRetorno("Tire pelo menos uma foto da carga.")
    if not assinatura:
        raise ErroRetorno("Falta a assinatura do motorista.")

    itens = _resolver_itens_retornando(conn, itens)
    ids = [int(i["parada_id"]) for i in itens if i["parada_id"] is not None]
    ids_retornando = [int(i["retornando_id"]) for i in itens if i["parada_id"] is None]
    if len(set(ids)) != len(ids) or len(set(ids_retornando)) != len(ids_retornando):
        raise ErroRetorno("Pedido repetido na descarga.")
    paradas = _paradas_por_id(conn, ids)
    sem_parada = _retornando_sem_parada_por_id(conn, ids_retornando)
    ids_nc = _ids_nao_coletado(conn)
    nomes = _nomes_agentes(conn)
    validos = set(motivos_validos())
    linhas, motoristas = [], set()
    for item in itens:
        if item["parada_id"] is None:
            row_sp = sem_parada.get(int(item["retornando_id"]))
            if row_sp is None:
                raise ErroRetorno("Pedido não está na lista de retornos.")
            p = _pedido_sem_parada(row_sp, nomes)
        else:
            row = paradas.get(int(item["parada_id"]))
            if row is None or (not row["retirado"] and eh_nao_coletado(
                    row["failed_reason_id"], row["motivo_id"], row["motivo_texto"], ids_nc)):
                raise ErroRetorno("Pedido não está na lista de retornos.")
            p = _pedido(row, nomes)
            if row["recebido_id"] is not None:
                raise ErroRetorno(f"{p['codigo']} já foi recebido.")
        motoristas.add(_chave_motorista(p))
        caixas = item.get("caixas_recebidas")
        if caixas is None or caixas == "":
            raise ErroRetorno(f"Informe quantas caixas de {p['codigo']} voltaram.")
        caixas = int(caixas)
        if caixas < 0:
            raise ErroRetorno(f"Caixas de {p['codigo']} não pode ser negativo.")
        avaria = bool(item.get("avaria"))
        fotos_avaria = list(item.get("fotos_avaria") or [])
        if avaria and not fotos_avaria:
            raise ErroRetorno(f"Tire a foto da avaria de {p['codigo']}.")
        motivo = (item.get("motivo") or "").strip() or p["motivo"]
        if motivo != p["motivo"] and motivo not in validos:
            raise ErroRetorno(f"Motivo inválido em {p['codigo']}.")
        corrigido = _normalizar_texto(motivo) != _normalizar_texto(p["motivo"])
        caixas_diferentes = p["caixas_esperadas"] is not None and caixas != p["caixas_esperadas"]
        linhas.append({**p, "caixas_recebidas": caixas, "avaria": avaria, "fotos_avaria": fotos_avaria,
                       "motivo_confirmado": motivo, "motivo_corrigido": corrigido,
                       "observacao": (item.get("observacao") or "").strip(),
                       "divergente": caixas_diferentes or avaria or corrigido})
    if len(motoristas) > 1:
        raise ErroRetorno("A descarga é de um motorista só.")

    primeiro = linhas[0]
    tem_divergencia = any(x["divergente"] for x in linhas)
    try:
        for x in linhas:
            if x["parada_id"] is None:
                continue  # sem parada no nucleo: so baixa o Retornando (abaixo)
            conn.execute("""
                INSERT INTO retornos_recebidos (descarga_id, parada_id, rota_id, service_id, codigo, embarcador,
                    parcial, caixas_esperadas, caixas_recebidas, avaria, fotos_avaria, motivo_original,
                    motivo_confirmado, motivo_corrigido, observacao, divergente)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (descarga_id, x["parada_id"], x["rota_id"], x["service_id"], x["codigo"], x["embarcador"],
                  int(x["parcial"]), x["caixas_esperadas"], x["caixas_recebidas"], int(x["avaria"]),
                  json.dumps(x["fotos_avaria"]), x["motivo"], x["motivo_confirmado"], int(x["motivo_corrigido"]),
                  x["observacao"], int(x["divergente"])))
        pedidos_retornando.marcar_recebidos(conn, ids, descarga_id)
        if pedidos_retornando.marcar_recebidos_por_ids(conn, ids_retornando, descarga_id) != len(ids_retornando):
            raise sqlite3.IntegrityError("retornando ja recebido")  # cai no rollback abaixo
        conn.execute("""
            UPDATE retornos_descargas SET motorista_nome = ?, motorista_cpf = ?, recebedor = ?, usuario = ?,
                recebido_em = ?, fotos_carga = ?, assinatura = ?, tem_divergencia = ?
            WHERE id = ?
        """, (primeiro["motorista_nome"], primeiro["motorista_cpf"], recebedor, usuario, _agora(),
              json.dumps(list(fotos_carga)), assinatura, int(tem_divergencia), descarga_id))
        conn.commit()
    except sqlite3.IntegrityError:
        # Outra pessoa recebeu o mesmo pedido entre a leitura e a gravacao.
        conn.rollback()
        raise ErroRetorno("Um dos pedidos acabou de ser recebido por outra pessoa. Atualize a tela.")

    return {"descarga_id": descarga_id, "motorista_nome": primeiro["motorista_nome"],
            "divergentes": [x for x in linhas if x["divergente"] and x["parada_id"] is not None],
            "parciais": [x for x in linhas if x["parcial"]],
            "sem_parada": [x for x in linhas if x["parada_id"] is None]}


def _resolver_itens_retornando(conn, itens: list[dict]) -> list[dict]:
    """Item que veio so com retornando_id: se o nucleo ja espelhou a parada
    (resolver_pendentes acha agora), vira item comum de parada_id."""
    if all(i.get("parada_id") not in (None, "") for i in itens):
        return [{**i, "parada_id": int(i["parada_id"])} for i in itens]
    pedidos_retornando.resolver_pendentes(conn)
    saida = []
    for i in itens:
        if i.get("parada_id") not in (None, ""):
            saida.append({**i, "parada_id": int(i["parada_id"])})
            continue
        if i.get("retornando_id") in (None, ""):
            raise ErroRetorno("Pedido não está na lista de retornos.")
        row = conn.execute("SELECT parada_id FROM pedidos_retornando WHERE id = ? AND recebido_em IS NULL",
                           (int(i["retornando_id"]),)).fetchone()
        saida.append({**i, "parada_id": row["parada_id"] if row else None})
    return saida


def _retornando_sem_parada_por_id(conn, ids: list[int]) -> dict[int, sqlite3.Row]:
    if not ids:
        return {}
    marcas = ",".join("?" * len(ids))
    return {r["id"]: r for r in conn.execute(_SQL_RETORNANDO_SEM_PARADA + f" AND pr.id IN ({marcas})", ids)}


def _problemas(x: dict) -> list[str]:
    partes = []
    if x["caixas_esperadas"] is not None and x["caixas_recebidas"] != x["caixas_esperadas"]:
        partes.append(f"{x['caixas_recebidas']} de {x['caixas_esperadas']} cx")
    if x["avaria"]:
        partes.append("avaria")
    if x["motivo_corrigido"]:
        partes.append(f"motivo {x['motivo']} → {x['motivo_confirmado']}")
    return partes


def texto_alerta_descarga(resultado: dict, recebedor: str) -> str | None:
    """Mensagem do grupo Alertas pra uma descarga, ou None se nao ha o que avisar."""
    sem_parada = resultado.get("sem_parada") or []
    if not resultado["divergentes"] and not resultado["parciais"] and not sem_parada:
        return None
    titulo = ("Retorno com divergência" if resultado["divergentes"]
              else "Retorno parcial recebido" if resultado["parciais"] else "Retirado recebido sem parada no núcleo")
    linhas = [f"{titulo} · {resultado['motorista_nome']}", f"Recebido por {recebedor}"]
    from nucleo import nf_pedido   # NF ao lado do PS (uma busca em lote)
    mapa_nf = nf_pedido.nf_por_codigo([x["codigo"] for x in resultado["divergentes"] + resultado["parciais"] + sem_parada])

    def ps_nf(codigo):
        return f"{codigo} · NF {nf_pedido.nf_do_codigo(codigo, mapa_nf) or nf_pedido.SEM_NF}"
    vistos = set()
    for x in resultado["divergentes"] + resultado["parciais"]:
        if x["parada_id"] in vistos:
            continue
        vistos.add(x["parada_id"])
        partes = _problemas(x)
        if x["parcial"]:
            partes.append(f"{x['caixas_recebidas']} cx voltaram · {TEXTO_PARCIAL}")
        linha = f"{ps_nf(x['codigo'])} · {x['embarcador'] or 'sem embarcador'} · " + ", ".join(partes)
        if x["observacao"]:
            linha += f" · obs: {x['observacao']}"
        linhas.append(linha)
    for x in sem_parada:
        # Sem parada no nucleo nao ha linha em retornos_recebidos: so o Retornando foi baixado.
        partes = [f"{x['caixas_recebidas']} cx"] + _problemas(x)
        linha = (f"{ps_nf(x['codigo'])} · " + ", ".join(partes)
                 + " · Retornando baixado sem registro em Recebidos (o núcleo não tem a parada da rota)")
        if x["observacao"]:
            linha += f" · obs: {x['observacao']}"
        linhas.append(linha)
    linhas.append(f"Descarga #{resultado['descarga_id']} (Retornos > Recebidos)")
    return "\n".join(linhas)


def postar_alerta(conn_grupos, texto: str) -> None:
    """Posta no grupo "Alertas" do /atendimento (cria o grupo se faltar).
    conn_grupos vem de grupos_equipe.conectar."""
    row = conn_grupos.execute("SELECT id FROM equipe_grupos WHERE lower(nome) = lower(?)", (NOME_GRUPO,)).fetchone()
    grupo_id = row["id"] if row else grupos_equipe.criar_grupo(conn_grupos, NOME_GRUPO, "sistema", AUTOR_ALERTA)["id"]
    grupos_equipe.postar(conn_grupos, grupo_id, "sistema", AUTOR_ALERTA, texto[:grupos_equipe.TEXTO_MAX])


_SQL_STATUS = """
    SELECT rr.service_id, rr.codigo, rr.divergente, rr.caixas_recebidas, rr.caixas_esperadas, rr.parcial,
           rr.avaria, rr.motivo_confirmado, rr.observacao, d.id AS descarga_id, d.recebido_em, d.recebedor
    FROM retornos_recebidos rr JOIN retornos_descargas d ON d.id = rr.descarga_id
"""


def _status(row) -> dict:
    return {"descarga_id": row["descarga_id"], "recebido_em": row["recebido_em"], "recebedor": row["recebedor"],
            "divergente": bool(row["divergente"]), "codigo": row["codigo"], "parcial": bool(row["parcial"]),
            "caixas_recebidas": row["caixas_recebidas"], "caixas_esperadas": row["caixas_esperadas"],
            "avaria": bool(row["avaria"]), "motivo": row["motivo_confirmado"], "observacao": row["observacao"]}


def status_por_service_ids(conn, ids: list[int]) -> dict[int, dict]:
    ids = [i for i in ids if i]
    if not ids:
        return {}
    marcas = ",".join("?" * len(ids))
    return {r["service_id"]: _status(r) for r in conn.execute(_SQL_STATUS + f" WHERE rr.service_id IN ({marcas})", ids)}


def status_por_codigo(conn, codigo: str) -> list[dict]:
    cod = normalizar_codigo(codigo)
    return [_status(r) for r in conn.execute(_SQL_STATUS + " WHERE upper(rr.codigo) = ? ORDER BY d.recebido_em",
                                             (cod,))]


def listar_descargas(conn, limite: int = 50) -> list[dict]:
    rows = conn.execute("""
        SELECT d.id, d.motorista_nome, d.recebedor, d.recebido_em, d.tem_divergencia,
               COUNT(rr.id) AS pedidos, SUM(rr.parcial) AS parciais
        FROM retornos_descargas d LEFT JOIN retornos_recebidos rr ON rr.descarga_id = d.id
        WHERE d.recebido_em IS NOT NULL
        GROUP BY d.id ORDER BY d.recebido_em DESC, d.id DESC LIMIT ?
    """, (limite,)).fetchall()
    return [{**dict(r), "tem_divergencia": bool(r["tem_divergencia"]), "parciais": r["parciais"] or 0} for r in rows]


def detalhar_descarga(conn, descarga_id: int) -> dict | None:
    d = conn.execute("SELECT * FROM retornos_descargas WHERE id = ? AND recebido_em IS NOT NULL",
                     (descarga_id,)).fetchone()
    if not d:
        return None
    itens = conn.execute("SELECT * FROM retornos_recebidos WHERE descarga_id = ? ORDER BY codigo",
                         (descarga_id,)).fetchall()
    return {"id": d["id"], "motorista_nome": d["motorista_nome"], "recebedor": d["recebedor"],
            "recebido_em": d["recebido_em"], "tem_divergencia": bool(d["tem_divergencia"]),
            "fotos_carga": json.loads(d["fotos_carga"] or "[]"), "assinatura": d["assinatura"],
            "itens": [{**dict(i), "fotos_avaria": json.loads(i["fotos_avaria"] or "[]"),
                       "avaria": bool(i["avaria"]), "parcial": bool(i["parcial"]),
                       "divergente": bool(i["divergente"]), "motivo_corrigido": bool(i["motivo_corrigido"])}
                      for i in itens]}


def pendentes_atrasados(conn, hoje: date, dias: int = JANELA_DIAS, agent_ids_excluir=frozenset()) -> list[dict]:
    """Retornos de dias anteriores a hoje, nao recebidos e ainda nao
    cobrados no grupo (cada um e cobrado uma vez so)."""
    alertados = {r[0] for r in conn.execute("SELECT parada_id FROM retornos_alertas_atraso")}
    pedidos = [p for p in _retornos_pendentes(conn, hoje, dias, agent_ids_excluir)
               if p["parada_id"] is not None  # sem parada nao tem chave de "ja cobrado": fica so na lista
               and p["dia_insucesso"] < hoje.isoformat() and p["parada_id"] not in alertados]
    return _agrupar(pedidos, hoje)


TITULO_ATRASO = "Retornos não recebidos até 07h"


def _blocos_atraso(grupos: list[dict]) -> list[list[str]]:
    blocos = []
    for g in sorted(grupos, key=lambda g: g["motorista_nome"]):
        linhas = [g["motorista_nome"]]
        for p in g["pedidos"]:
            caixas = "parcial" if p["parcial"] else f"{p['caixas_esperadas'] or 0} cx"
            linhas.append(f"{p['codigo']} · {p['embarcador'] or 'sem embarcador'} · {caixas} · {p['motivo']}")
        blocos.append(linhas)
    return blocos


def texto_alerta_atraso(grupos: list[dict]) -> str:
    return "\n\n".join([TITULO_ATRASO] + ["\n".join(b) for b in _blocos_atraso(grupos)])


def mensagens_alerta_atraso(grupos: list[dict], limite: int = grupos_equipe.TEXTO_MAX) -> list[str]:
    """Mesma cobranca de texto_alerta_atraso, quebrada em mensagens que
    cabem no grupo (nada e cortado: cada retorno sai em alguma mensagem)."""
    msgs, atual = [], TITULO_ATRASO
    for bloco in _blocos_atraso(grupos):
        for i, linha in enumerate(bloco):
            sep = "\n\n" if i == 0 else "\n"
            if len(atual) + len(sep) + len(linha) > limite:
                msgs.append(atual)
                atual = f"{TITULO_ATRASO} (continuação)\n\n{bloco[0]}" + ("" if i == 0 else f"\n{linha}")
                continue
            atual += sep + linha
    msgs.append(atual)
    return msgs


def marcar_alertados(conn, parada_ids: list[int]) -> None:
    agora = _agora()
    conn.executemany("INSERT OR IGNORE INTO retornos_alertas_atraso (parada_id, alertado_em) VALUES (?, ?)",
                     [(pid, agora) for pid in parada_ids])
    conn.commit()

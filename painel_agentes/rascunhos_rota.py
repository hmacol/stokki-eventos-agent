# -*- coding: utf-8 -*-
"""
rascunhos_rota.py

Camada de dados dos RASCUNHOS de rota -- estado intermediário local
(SQLite, dados/dados.db) entre "sublotes calculados pelo pipeline de
roteirização" e "rota criada de verdade na VUUPT" (plano do Hugo,
12/08: transformar o mapa de rotas, hoje só leitura, num ambiente de
planejamento com ajuste manual antes de enviar).

criar_rotas_diarias.py passa a gravar um LOTE de rascunhos aqui em vez
de chamar rotas_client.criar_rota() direto (modo --gerar-rascunho). A
tela de planejamento (painel_agentes/planejamento_rotas.py, Fase 2)
lê/edita esses rascunhos; só quando o Hugo confirma o envio (Fase 3) é
que rotas_client.criar_rota() é chamado de fato.

service_id é a chave de verdade de cada parada (mesma que
rotas_client.criar_rota()/atualizar_rota() usam) -- mover uma parada
entre rascunhos é só um DELETE+INSERT, sem precisar casar com nenhum
outro identificador (CPF/CNPJ/id interno).

Lote (`lote_id`): cada rodada do pipeline grava um lote novo, sem
apagar lotes anteriores (histórico/auditoria). A tela sempre trabalha
com o lote mais recente, ainda não DESCARTADO, de uma data_alvo --
`_lote_ativo_id` centraliza esse critério.
"""
import json
import logging
import os
import re
import sqlite3
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "roteirizacao"))

from nucleo import eventos_freshhub, prontidao_stokki  # noqa: E402  (plano 1.2 do sistema novo)
from nucleo import pool as nucleo_pool  # noqa: E402  (id sintetico do pedido sem servico na Vuupt)
from regras import trava_classificacao  # noqa: E402

logger = logging.getLogger(__name__)

DB_PATH = _RAIZ / "dados" / "dados.db"

STATUS_RASCUNHO = "RASCUNHO"
STATUS_OFERTADA = "OFERTADA"
STATUS_ENVIADO = "ENVIADO"
STATUS_ERRO_ENVIO = "ERRO_ENVIO"
STATUS_DESCARTADO = "DESCARTADO"

# Acha o #N do nome da rota ('Planejamento - DD/MM/AAAA - #N', ou a
# mesma coisa com ' (cópia)' no final) -- usado tanto pra achar o
# próximo número livre (_proximo_numero_ordem) quanto pra ordenar as
# rotas na tela numericamente (listar_rascunhos_do_dia), não como
# texto (Hugo, 24/08: '#11' aparecia antes de '#2').
_PADRAO_NUMERO_ROTA = re.compile(r"#(\d+)")


def _conectar() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rascunhos_rota (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            data_alvo               TEXT NOT NULL,
            lote_id                 TEXT NOT NULL,
            nome                    TEXT NOT NULL,
            particao                TEXT,
            tipo_rota               TEXT,
            zona                    TEXT,
            tipo_veiculo            TEXT,
            agent_id                INTEGER,
            vehicle_id              INTEGER,
            motorista_nome          TEXT,
            start_location_base_id  INTEGER NOT NULL,
            end_location_base_id    INTEGER,
            start_at                TEXT NOT NULL,
            km_estimado             REAL,
            status                  TEXT NOT NULL DEFAULT 'RASCUNHO',
            vuupt_route_id          INTEGER,
            erro_envio              TEXT,
            criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            atualizado_em           TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            enviado_em              TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rascunhos_parada (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            rascunho_id        INTEGER NOT NULL REFERENCES rascunhos_rota(id) ON DELETE CASCADE,
            ordem              INTEGER NOT NULL,
            service_id         INTEGER NOT NULL,
            codigo             TEXT,
            titulo             TEXT,
            endereco           TEXT,
            latitude           REAL,
            longitude          REAL,
            sender_id          INTEGER,
            remetente_nome     TEXT,
            destinatario_nome  TEXT,
            nivel_dificuldade  INTEGER,
            volume_caixas      INTEGER,
            criado_em          TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
    """)
    # Foto do plano (Hugo, 17/10): em qual rascunho cada pedido NASCEU.
    # Só criar_lote_rascunhos grava; as edições da tela mexem em
    # rascunhos_parada. Base de roteirizacao/aderencia_plano.py.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rascunhos_plano_original (
            lote_id      TEXT NOT NULL,
            rascunho_id  INTEGER NOT NULL,
            service_id   INTEGER NOT NULL,
            gravado_em   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rascunhos_plano_original_rascunho "
                 "ON rascunhos_plano_original(rascunho_id)")
    # Envio em andamento (revisao final do pool direto da Stokki, I2): uma linha por rascunho
    # sendo enviado; o 2o clique concorrente e recusado sem tocar em nada (vale entre processos).
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rascunho_envio_trava (
            rascunho_id  INTEGER PRIMARY KEY,
            iniciado_em  TEXT NOT NULL,
            processo     TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rascunhos_rota_lote ON rascunhos_rota(lote_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rascunhos_rota_data ON rascunhos_rota(data_alvo, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rascunhos_parada_rascunho ON rascunhos_parada(rascunho_id)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_rascunhos_parada_unico ON rascunhos_parada(rascunho_id, service_id)")

    # Migração pra banco criado antes de 12/08 (CREATE TABLE IF NOT
    # EXISTS não adiciona coluna em tabela já existente).
    colunas = {row["name"] for row in conn.execute("PRAGMA table_info(rascunhos_parada)")}
    if "destinatario_nome" not in colunas:
        conn.execute("ALTER TABLE rascunhos_parada ADD COLUMN destinatario_nome TEXT")

    # Migração pra banco criado antes de 22/08 (horário padrão de
    # atendimento do destinatário, editável pelo menu de contexto da
    # tela de Planejamento -- ver regras/complexidade_entrega.py).
    if "horario_atendimento_inicio" not in colunas:
        conn.execute("ALTER TABLE rascunhos_parada ADD COLUMN horario_atendimento_inicio TEXT")
    if "horario_atendimento_fim" not in colunas:
        conn.execute("ALTER TABLE rascunhos_parada ADD COLUMN horario_atendimento_fim TEXT")

    # Migração 09/09: janela EFETIVA de horário do pedido (agendamento
    # confirmado com hora / scheduled_* real / horário de atendimento --
    # ver roteirizacao_dados.resolver_janela) -- é o que o sequenciador
    # e as travas respeitam; horario_atendimento_* acima continua sendo
    # só o cadastro do cliente (editável no modal da tela).
    for coluna in ("janela_inicio", "janela_fim", "janela_fonte"):
        if coluna not in colunas:
            conn.execute(f"ALTER TABLE rascunhos_parada ADD COLUMN {coluna} TEXT")

    # Migração pra banco criado antes de 15/08 (tipo de veículo grande,
    # ver regras/tipo_veiculo.py).
    colunas_rota = {row["name"] for row in conn.execute("PRAGMA table_info(rascunhos_rota)")}
    if "tipo_veiculo" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN tipo_veiculo TEXT")

    # Migração 28/08: rota enviada pro motorista virtual LALAMOVE vira
    # também um pedido na Lalamove (ver lalamove_integracao.py).
    for coluna in ("lalamove_order_id", "lalamove_quotation_id", "lalamove_status",
                   "lalamove_share_link", "lalamove_preco", "lalamove_erro", "lalamove_atualizado_em",
                   "lalamove_veiculo", "lalamove_special_requests"):
        if coluna not in colunas_rota:
            conn.execute(f"ALTER TABLE rascunhos_rota ADD COLUMN {coluna} TEXT")

    # Migração 03/09: horário de lançamento da corrida Lalamove escolhido
    # no card (Hugo). O timer nucleo/lancar_lalamove_programados.py lança
    # a corrida IMEDIATA quando esse horário chega -- sem o agendamento
    # (scheduleAt) da própria Lalamove. Formato 'YYYY-MM-DD HH:MM' local.
    if "lalamove_lancar_em" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN lalamove_lancar_em TEXT")
    if "lalamove_lancar_tentativas" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN lalamove_lancar_tentativas INTEGER NOT NULL DEFAULT 0")

    # Migração 11/09: km estimado passa a ser RODOVIÁRIO (Google Routes,
    # roteirizacao/km_rodoviario.py) e guarda o trecho de VOLTA ao CD
    # separado -- a volta só é paga com insucesso/parcial ou parada fora
    # da Grande SP (regras/km_cobrado.py). km_fonte_estimativa:
    # GOOGLE_ROUTES | HAVERSINE (linha reta = reserva quando a API falha).
    for coluna, tipo in (("km_volta_estimado", "REAL"), ("km_fonte_estimativa", "TEXT")):
        if coluna not in colunas_rota:
            conn.execute(f"ALTER TABLE rascunhos_rota ADD COLUMN {coluna} {tipo}")

    # Migração 22/09: duração estimada da rota, usada pelo rodízio de
    # rotas longas na alocação (ver alocacao_motoristas.py). A duração
    # REAL não serve -- confirmação em lote na Vuupt distorce o
    # timestamp (nucleo/tempos.py).
    if "horas_estimadas" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN horas_estimadas REAL")

    # Migração 29/09: motivo de a rota ter saído fraca (poucos pedidos e
    # poucas caixas) sem juntar nem segurar -- ver roteirizacao/
    # rotas_fracas.py. Vira etiqueta no card (planejamento_rotas._badges_trava).
    if "rota_fraca_motivo" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN rota_fraca_motivo TEXT")

    # Migração 03/10: a rota recebeu pedido de rota fraca na junção, que
    # aceita teto + 2 paradas e 20 km entre paradas SÓ na rota que recebe.
    # O aviso de limite (planejamento_rotas._badges_trava) usa o mesmo
    # teto nela, senão a receptora sairia com "17 paradas (máx 16)".
    if "recebeu_rota_fraca" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN recebeu_rota_fraca INTEGER NOT NULL DEFAULT 0")

    # Migração 23/10: 'TARDE' marca a rota da tarde (pedido de janela tardia
    # que não cabe na manhã; sem motorista sugerido), NULL = rota normal.
    # O nome da rota não muda -- ver roteirizacao/rota_tarde.py.
    if "turno" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN turno TEXT")

    # Migração 25/11: "Publicar para motoristas" agendado (HH:MM de hoje, guardado
    # como 'YYYY-MM-DD HH:MM'); o timer nucleo/publicar_ofertas_agendadas.py publica na hora.
    if "oferta_agendada_em" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN oferta_agendada_em TEXT")
    if "oferta_agendada_erro" not in colunas_rota:
        conn.execute("ALTER TABLE rascunhos_rota ADD COLUMN oferta_agendada_erro TEXT")

    # Migração 22/12: "Mudar data da rota" -- de que dia a rota veio, quem mudou, quando e por quê
    # (só a última mudança; a seguinte sobrescreve).
    for coluna in ("adiada_de", "adiada_motivo", "adiada_por", "adiada_em"):
        if coluna not in colunas_rota:
            conn.execute(f"ALTER TABLE rascunhos_rota ADD COLUMN {coluna} TEXT")

    conn.commit()
    return conn


def carregar_nf_por_codigo_pedido(codigos_base: set[str]) -> dict[str, str]:
    """
    {codigo_pedido BASE: "12345, 67890"} das Notas Fiscais já casadas e
    ENVIADAS na tabela documentos_processados (mesmo banco dados.db,
    populada por documentos_pedido/processar_documentos.py) -- pedido
    do Hugo, 14/08: achar/adicionar um pedido a uma rota pelo número da
    NF, na busca do pool/rotas.

    Reimplementado com sqlite3 puro (em vez de reaproveitar
    roteirizacao/gerar_pdf_romaneios.py::carregar_documentos_por_pedido)
    porque esse módulo importa PIL/pypdf/avisar_motoristas_rotas -- peso
    desnecessário num caminho chamado a cada carga da tela de
    planejamento, não só na hora de gerar 1 romaneio.

    codigos_base já deve vir normalizado (sem sufixo -R1/-R2 de
    reentrega, ver planejamento_rotas.py::_codigo_base) -- é sob o
    código BASE que o documento é casado (mesma convenção do
    romaneio). Pedido sem NF processada ainda (comum pra pedido muito
    novo, que acabou de entrar) simplesmente não entra no dict --
    ausência aqui não é erro.
    """
    # Fonte unica (23/11): nucleo/nf_pedido -- documentos_pedido e, na falta, documentos_processados.
    from nucleo import nf_pedido
    return nf_pedido.nf_por_codigo(codigos_base) if codigos_base else {}


def _parada_de_servico(servico: dict, remetentes_por_id: dict[int, str]) -> dict:
    """Extrai de um dict de serviço (formato bruto da VUUPT, já com
    '_nivel_dificuldade' injetado por criar_rotas_diarias.py) os campos
    gravados em rascunhos_parada."""
    from roteirizacao_dados import extrair_volume_caixas, extrair_nivel_dificuldade, extrair_horario_atendimento

    sender_id = servico.get("sender_id")
    lat, lng = servico.get("latitude"), servico.get("longitude")
    horario_inicio, horario_fim = extrair_horario_atendimento(servico)
    return {
        "service_id": servico["id"],
        "codigo": servico.get("code", ""),
        "titulo": servico.get("title", ""),
        "endereco": servico.get("address", ""),
        "latitude": float(lat) if lat not in (None, "") else None,
        "longitude": float(lng) if lng not in (None, "") else None,
        "sender_id": sender_id,
        "remetente_nome": remetentes_por_id.get(sender_id, "Remetente não identificado"),
        "destinatario_nome": (servico.get("customer") or {}).get("name") or "",
        "nivel_dificuldade": extrair_nivel_dificuldade(servico),
        "volume_caixas": extrair_volume_caixas(servico),
        "horario_atendimento_inicio": horario_inicio,
        "horario_atendimento_fim": horario_fim,
        # janela efetiva (roteirizacao_dados.injetar_janelas, 09/09)
        "janela_inicio": servico.get("_janela_inicio"),
        "janela_fim": servico.get("_janela_fim"),
        "janela_fonte": servico.get("_janela_fonte"),
    }


def _inserir_parada(conn: sqlite3.Connection, rascunho_id: int, ordem: int, parada: dict) -> None:
    """INSERT único de rascunhos_parada (09/09 -- antes eram 6 cópias do
    mesmo INSERT, uma por ação; a coluna nova de janela precisava entrar
    em todas). `parada` pode ser um sqlite3.Row (mover/duplicar) ou um
    dict processado (_parada_de_servico/_servico_para_pool)."""
    p = dict(parada)
    conn.execute("""
        INSERT INTO rascunhos_parada (
            rascunho_id, ordem, service_id, codigo, titulo, endereco,
            latitude, longitude, sender_id, remetente_nome, destinatario_nome,
            nivel_dificuldade, volume_caixas,
            horario_atendimento_inicio, horario_atendimento_fim,
            janela_inicio, janela_fim, janela_fonte
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        rascunho_id, ordem, p["service_id"], p["codigo"], p["titulo"],
        p["endereco"], p["latitude"], p["longitude"], p["sender_id"],
        p["remetente_nome"], p.get("destinatario_nome") or "",
        p["nivel_dificuldade"], p["volume_caixas"],
        p.get("horario_atendimento_inicio") or "00:00", p.get("horario_atendimento_fim") or "23:59",
        p.get("janela_inicio"), p.get("janela_fim"), p.get("janela_fonte"),
    ))


def criar_lote_rascunhos(data_alvo: date, rascunhos: list[dict], lote_id: str | None = None,
                         modo_teste: bool = False) -> str:
    """
    Grava um lote novo de rascunhos numa única transação.

    `rascunhos` é uma lista de dicts com as chaves: nome, particao,
    tipo_rota, zona, tipo_veiculo, agent_id, vehicle_id, motorista_nome,
    start_location_base_id, end_location_base_id, start_at,
    km_estimado, horas_estimadas, rota_fraca_motivo, recebeu_rota_fraca
    (bool; ausente = não recebeu), turno ('TARDE'; ausente = rota normal), sublote (lista de serviços brutos da
    VUUPT).

    `lote_id` explícito ACRESCENTA os rascunhos a um lote já existente
    em vez de abrir um novo -- botão "Roteirizar" da tela (Hugo, 12/08):
    a tela mostra sempre só o lote ativo mais recente, então um lote
    novo a cada roteirização da seleção esconderia os rascunhos que já
    estavam em edição.

    Retorna o lote_id usado (gerado ou repassado). `modo_teste` (criar_rotas_diarias --modo-teste
    --gerar-rascunho): o rascunho e gravado como antes, mas os eventos `roteirizado` pro freshhub nao saem.
    """
    from mapa_util import carregar_remetentes_por_sender_id

    lote_id = lote_id or f"{data_alvo.isoformat()}-{uuid.uuid4().hex[:8]}"
    remetentes_por_id = carregar_remetentes_por_sender_id()

    conn = _conectar()
    gravados: list[tuple[int, str, list[dict]]] = []  # (rascunho_id, nome, paradas) pros eventos roteirizado
    try:
        for r in rascunhos:
            cursor = conn.execute("""
                INSERT INTO rascunhos_rota (
                    data_alvo, lote_id, nome, particao, tipo_rota, zona, tipo_veiculo,
                    agent_id, vehicle_id, motorista_nome,
                    start_location_base_id, end_location_base_id,
                    start_at, km_estimado, horas_estimadas, rota_fraca_motivo, recebeu_rota_fraca, turno, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                data_alvo.isoformat(), lote_id, r["nome"], r.get("particao"),
                r.get("tipo_rota"), r.get("zona"), r.get("tipo_veiculo"), r.get("agent_id"), r.get("vehicle_id"),
                r.get("motorista_nome"), r["start_location_base_id"], r.get("end_location_base_id"),
                r["start_at"], r.get("km_estimado"), r.get("horas_estimadas"), r.get("rota_fraca_motivo"),
                1 if r.get("recebeu_rota_fraca") else 0, r.get("turno"), STATUS_RASCUNHO,
            ))
            rascunho_id = cursor.lastrowid
            paradas_gravadas: list[dict] = []
            for ordem, servico in enumerate(r["sublote"]):
                parada = _parada_de_servico(servico, remetentes_por_id)
                _inserir_parada(conn, rascunho_id, ordem, parada)
                conn.execute("INSERT INTO rascunhos_plano_original (lote_id, rascunho_id, service_id) "
                             "VALUES (?, ?, ?)", (lote_id, rascunho_id, servico["id"]))
                paradas_gravadas.append(parada)
            gravados.append((rascunho_id, r["nome"], paradas_gravadas))
        conn.commit()
        logger.info(f"Lote de rascunhos '{lote_id}' gravado: {len(rascunhos)} rascunho(s).")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    # plano 1.2 do sistema novo: cada parada do rascunho vira evento `roteirizado` no freshhub (sombra)
    config = _carregar_config()
    for rascunho_id, nome, paradas in gravados:
        _avisar_freshhub(f"roteirizado, rascunho {rascunho_id}", lambda: eventos_freshhub.roteirizados(
            config, paradas, rascunho_id=rascunho_id, rota_nome=nome, data_alvo=data_alvo.isoformat(),
            modo_teste=modo_teste))
    return lote_id


def _lote_ativo_id(conn: sqlite3.Connection, data_alvo: date) -> str | None:
    """Lote mais recente daquela data com pelo menos 1 rascunho não
    DESCARTADO -- é sempre esse que a tela mostra."""
    row = conn.execute("""
        SELECT lote_id FROM rascunhos_rota
        WHERE data_alvo = ? AND status != ?
        ORDER BY criado_em DESC LIMIT 1
    """, (data_alvo.isoformat(), STATUS_DESCARTADO)).fetchone()
    return row["lote_id"] if row else None


def _montar_rascunho(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    paradas = conn.execute(
        "SELECT * FROM rascunhos_parada WHERE rascunho_id = ? ORDER BY ordem",
        (row["id"],),
    ).fetchall()
    paradas = [dict(p) for p in paradas]
    _aplicar_volumes_etiquetados(conn, paradas)
    return {**dict(row), "paradas": paradas}


def _aplicar_volumes_etiquetados(conn: sqlite3.Connection, paradas: list[dict]) -> None:
    """Padrao (Hugo, 15/12): o volume da parada e o TOTAL DAS ETIQUETAS emitidas (expedicao_volumes,
    nao anuladas); so sem etiqueta vale o gravado no rascunho (dimension_3 da Vuupt, ponderado). Parada
    de varios pedidos soma os pedidos, e so troca se TODOS tem etiqueta. Qualquer falha = fica o gravado."""
    try:
        from expedicao_volumes import codigo_base
        bases = {}
        for p in paradas:
            try:
                bases[p["id"]] = [codigo_base(c) for c in str(p["codigo"] or "").split(",") if c.strip()]
            except Exception:
                bases[p["id"]] = []
        todos = sorted({b for lista in bases.values() for b in lista})
        if not todos:
            return
        marcas = ",".join("?" * len(todos))
        totais = {r[0]: int(r[1]) for r in conn.execute(
            f"SELECT codigo, MAX(total) FROM expedicao_volumes WHERE anulado_em IS NULL "
            f"AND codigo IN ({marcas}) GROUP BY codigo", todos) if r[1]}
        for p in paradas:
            lista = bases[p["id"]]
            if lista and all(b in totais for b in lista):
                p["volume_caixas_gravado"] = p["volume_caixas"]      # pro tamanho do carro (27/12)
                p["volume_caixas"] = sum(totais[b] for b in lista)
    except Exception as e:
        logger.warning(f"Volumes pelas etiquetas indisponiveis (segue o gravado no rascunho): {e}")


def _chave_ordem_rota(nome: str | None) -> tuple:
    """Ordena pelo #N numérico do nome (não como texto -- senão '#11'
    cai antes de '#2'); rascunho sem #N reconhecível (renomeado à mão)
    vai pro fim, em ordem alfabética entre si."""
    match = _PADRAO_NUMERO_ROTA.search(nome or "")
    if match:
        return (0, int(match.group(1)), nome or "")
    return (1, 0, nome or "")


def listar_rascunhos_do_dia(data_alvo: date) -> list[dict]:
    """Rascunhos (com paradas aninhadas) do lote ativo mais recente da
    data, prontos pra tela de planejamento -- mais as rotas ENVIADAS de
    qualquer lote da data (Hugo, 18/11: em 17/11 um lote novo gerado no
    painel as 12h41 escondeu as 18 rotas ja enviadas do lote anterior;
    rota enviada e rota real do dia, nao depende de lote)."""
    conn = _conectar()
    try:
        lote_id = _lote_ativo_id(conn, data_alvo)
        if not lote_id:
            return []
        rows = conn.execute("""
            SELECT * FROM rascunhos_rota
            WHERE data_alvo = ? AND status != ? AND (lote_id = ? OR status = ?)
        """, (data_alvo.isoformat(), STATUS_DESCARTADO, lote_id, STATUS_ENVIADO)).fetchall()
        rows = sorted(rows, key=lambda r: _chave_ordem_rota(r["nome"]))
        return [_montar_rascunho(conn, r) for r in rows]
    finally:
        conn.close()


def lote_ativo(data_alvo: date) -> str | None:
    """Lote que a tela mostra pra data (o mais recente com rascunho não descartado), ou None."""
    conn = _conectar()
    try:
        return _lote_ativo_id(conn, data_alvo)
    finally:
        conn.close()


def rascunho_vivo_por_service_id(a_partir_de: date) -> dict[int, dict]:
    """{service_id: {"rascunho_id", "data_alvo", "nome"}} dos pedidos que já estão num rascunho que a
    tela mostra (lote ativo da data + rotas ENVIADAS de qualquer lote), em toda data de `a_partir_de`
    em diante. Pedido em mais de um rascunho fica com o primeiro (data mais cedo, ordem da tela)."""
    conn = _conectar()
    try:
        datas = [r["data_alvo"] for r in conn.execute(
            "SELECT DISTINCT data_alvo FROM rascunhos_rota WHERE data_alvo >= ? AND status != ? "
            "ORDER BY data_alvo",
            (a_partir_de.isoformat(), STATUS_DESCARTADO))]
    finally:
        conn.close()
    vivos: dict[int, dict] = {}
    for d in datas:
        for r in listar_rascunhos_do_dia(date.fromisoformat(d)):
            for p in r["paradas"]:
                vivos.setdefault(p["service_id"], {"rascunho_id": r["id"], "data_alvo": d, "nome": r["nome"]})
    return vivos


def service_ids_em_rascunho_vivo(a_partir_de: date) -> set[int]:
    """Pedidos que já estão num rascunho que a tela mostra (lote ativo da data + rotas ENVIADAS de
    qualquer lote), em toda data de `a_partir_de` em diante. É o que a geração automática das 16h
    não pode replanejar (Hugo, 01/12: "o plano das 16h não deveria substituir nada" -- naquele dia
    o lote novo repetiu 103 pedidos de rotas enviadas e escondeu 3 rascunhos em edição)."""
    return set(rascunho_vivo_por_service_id(a_partir_de))


def buscar_rascunho(rascunho_id: int) -> dict | None:
    conn = _conectar()
    try:
        row = conn.execute("SELECT * FROM rascunhos_rota WHERE id = ?", (rascunho_id,)).fetchone()
        return _montar_rascunho(conn, row) if row else None
    finally:
        conn.close()


def _tocar(conn: sqlite3.Connection, rascunho_id: int):
    conn.execute(
        "UPDATE rascunhos_rota SET atualizado_em = datetime('now','localtime') WHERE id = ?",
        (rascunho_id,),
    )


ENDERECO_BASE = "Rua Zilda, 288, Casa Verde Alta, São Paulo"  # mesma base de mapa_rotas.py/criar_rotas_diarias.py


def _carregar_config() -> dict:
    import yaml
    try:
        with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except OSError:
        return {}


def _gmaps_key() -> str:
    return _carregar_config().get("google_maps", {}).get("api_key", "")


def _avisar_freshhub(descricao: str, enviar) -> None:
    """Eventos pro sistema novo sao sombra (plano 1.2): falha nunca derruba a operacao do rascunho."""
    try:
        enviar()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"eventos pro freshhub ({descricao}) nao enviados: {e}")


def _recalcular_km_silencioso(conn: sqlite3.Connection, rascunho_id: int):
    """recalcular_km, mas nunca deixa a falha de geocodificação/rede
    derrubar a ação de edição em si (mover/reordenar/adicionar/remover
    parada) -- o km só fica desatualizado até a próxima edição bem-
    sucedida, não é crítico o suficiente pra bloquear o resto."""
    try:
        recalcular_km(conn, rascunho_id, _gmaps_key())
    except Exception as e:
        logger.warning(f"Falha ao recalcular km do rascunho {rascunho_id} (não afeta a edição): {e}")


def recalcular_km(conn: sqlite3.Connection, rascunho_id: int, api_key: str) -> float | None:
    """Recalcula e grava km_estimado / km_volta_estimado /
    km_fonte_estimativa do rascunho a partir das paradas atuais
    (base -> p1 -> ... -> pN -> base).

    Desde 11/09 o km é RODOVIÁRIO pela Google Routes API
    (roteirizacao/km_rodoviario.py; decisão do Hugo -- a linha reta
    subestimava 25-35% o km pago ao motorista). Sem chave / API fora, cai
    na linha reta e marca a fonte como HAVERSINE.

    NÃO reaproveita roteirizacao_dados.calcular_km_estimado aqui: a
    premissa original (obter_coordenadas() geocodificava pelo campo
    'address' e ignorava latitude/longitude já presentes no dict) caducou
    em 18/09 -- obter_coordenadas passou a preferir a coordenada embutida.
    A função local abaixo é mantida por ora; reaproveitar ou não é
    decisão de outra frente."""
    from geocodificacao import geocodificar
    from km_rodoviario import calcular_km

    paradas = conn.execute(
        "SELECT latitude, longitude FROM rascunhos_parada WHERE rascunho_id = ? ORDER BY ordem",
        (rascunho_id,),
    ).fetchall()
    base = geocodificar(ENDERECO_BASE, api_key or "")
    coords = [(p["latitude"], p["longitude"]) for p in paradas if p["latitude"] and p["longitude"]]
    resultado = calcular_km(base, coords, api_key)
    if resultado is None:
        return None

    conn.execute(
        "UPDATE rascunhos_rota SET km_estimado = ?, km_volta_estimado = ?, km_fonte_estimativa = ? WHERE id = ?",
        (resultado.total_km, resultado.volta_km, resultado.fonte, rascunho_id),
    )
    return resultado.total_km


def mover_parada(service_id: int, rascunho_origem_id: int, rascunho_destino_id: int, nova_ordem: int):
    conn = _conectar()
    try:
        parada = conn.execute(
            "SELECT * FROM rascunhos_parada WHERE rascunho_id = ? AND service_id = ?",
            (rascunho_origem_id, service_id),
        ).fetchone()
        if not parada:
            raise ValueError(f"Parada {service_id} não encontrada no rascunho {rascunho_origem_id}.")
        conn.execute("DELETE FROM rascunhos_parada WHERE id = ?", (parada["id"],))
        conn.execute("""
            UPDATE rascunhos_parada SET ordem = ordem + 1
            WHERE rascunho_id = ? AND ordem >= ?
        """, (rascunho_destino_id, nova_ordem))
        _inserir_parada(conn, rascunho_destino_id, nova_ordem, parada)
        _tocar(conn, rascunho_origem_id)
        _tocar(conn, rascunho_destino_id)
        _recalcular_km_silencioso(conn, rascunho_origem_id)
        _recalcular_km_silencioso(conn, rascunho_destino_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def atualizar_endereco_parada(rascunho_id: int, service_id: int, endereco: str,
                               latitude: float | None, longitude: float | None) -> bool:
    """Atualiza o endereço/coordenadas cacheados de uma parada já em
    rascunho -- opção "Editar endereço" do menu de contexto (Hugo,
    18/08). Necessário porque a rota em rascunho lê de rascunhos_parada
    (cópia local gravada quando o pedido entrou no rascunho), não ao
    vivo da VUUPT: sem isto, editar o endereço na VUUPT via
    planejamento_rotas.editar_endereco_pedido não refletiria numa
    parada que já está numa rota.

    Retorna True se achou e atualizou a parada, False se ela não está
    (mais) nesse rascunho -- chamador trata como não-crítico, igual
    _recalcular_km_silencioso."""
    conn = _conectar()
    try:
        cursor = conn.execute(
            "UPDATE rascunhos_parada SET endereco = ?, latitude = ?, longitude = ? "
            "WHERE rascunho_id = ? AND service_id = ?",
            (endereco, latitude, longitude, rascunho_id, service_id),
        )
        if cursor.rowcount == 0:
            conn.rollback()
            return False
        _tocar(conn, rascunho_id)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def atualizar_nivel_horario_parada(rascunho_id: int, service_id: int, nivel: int,
                                    horario_inicio: str, horario_fim: str) -> bool:
    """Atualiza o nível de dificuldade/horário de atendimento cacheados de
    uma parada já em rascunho -- opção "Nível / horário de atendimento"
    do menu de contexto (Hugo, 22/08), mesmo padrão de
    atualizar_endereco_parada. O ajuste "de verdade" (que vale pra
    qualquer pedido futuro do mesmo cliente) é gravado à parte por
    regras.complexidade_entrega.definir_ajuste_manual; esta função só
    mantém a cópia local coerente pra quem já está numa rota não ficar
    mostrando o valor antigo até o próximo recarregamento.

    Retorna True se achou e atualizou a parada, False se ela não está
    (mais) nesse rascunho."""
    conn = _conectar()
    try:
        cursor = conn.execute(
            "UPDATE rascunhos_parada SET nivel_dificuldade = ?, "
            "horario_atendimento_inicio = ?, horario_atendimento_fim = ? "
            "WHERE rascunho_id = ? AND service_id = ?",
            (nivel, horario_inicio, horario_fim, rascunho_id, service_id),
        )
        if cursor.rowcount == 0:
            conn.rollback()
            return False
        _tocar(conn, rascunho_id)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def otimizar_sequencia(rascunho_id: int):
    """Botão explícito 'Otimizar sequência' -- roda o MESMO 2-opt do
    pipeline automático (otimizacao_rotas.ordenar_2opt) sobre as
    paradas atuais do rascunho e grava a nova ordem. Só dispara quando
    o Hugo pede (nunca automaticamente a cada edição -- reordenar a
    rota inteira depois de mover 1 parada manualmente seria
    contraintuitivo numa ferramenta de ajuste manual)."""
    from otimizacao_rotas import ordenar_2opt
    from geocodificacao import geocodificar

    api_key = _gmaps_key()
    conn = _conectar()
    try:
        paradas = conn.execute(
            "SELECT * FROM rascunhos_parada WHERE rascunho_id = ? ORDER BY ordem", (rascunho_id,),
        ).fetchall()
        if len(paradas) <= 2:
            return
        base = geocodificar(ENDERECO_BASE, api_key or "")
        if not base:
            raise ValueError("Não consegui geocodificar a base -- não dá pra otimizar sem ela.")

        # janela/nível entram no 2-opt (09/09): mesma sequência que o
        # pipeline automático produziria pra essas paradas
        servicos_fake = [
            {"id": p["service_id"], "latitude": p["latitude"], "longitude": p["longitude"],
             "code": p["codigo"], "_nivel_dificuldade": p["nivel_dificuldade"],
             "_janela_inicio": p["janela_inicio"], "_janela_fim": p["janela_fim"]}
            for p in paradas
        ]
        import roteirizacao_dados
        roteirizacao_dados.definir_coords_base(*base)
        # Rota da tarde (turno TARDE, 23/10): sequencia a partir da saída
        # dela (start_at), não das 06h -- a da manhã segue o 2-opt de sempre
        rascunho = conn.execute("SELECT turno, start_at FROM rascunhos_rota WHERE id = ?",
                                (rascunho_id,)).fetchone()
        hora_saida = (roteirizacao_dados.hora_saida_de_start_at(rascunho["start_at"])
                      if rascunho and rascunho["turno"] == "TARDE" else None)
        if hora_saida is not None:
            nova_ordem = roteirizacao_dados.ordenar_com_janelas(servicos_fake, base[0], base[1], api_key,
                                                                hora_saida=hora_saida)
        else:
            nova_ordem = ordenar_2opt(servicos_fake, base[0], base[1], api_key)
        for ordem, s in enumerate(nova_ordem):
            conn.execute(
                "UPDATE rascunhos_parada SET ordem = ? WHERE rascunho_id = ? AND service_id = ?",
                (ordem, rascunho_id, s["id"]),
            )
        _tocar(conn, rascunho_id)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def inverter_ordem(rascunho_id: int):
    """Inverte a ordem de execução das paradas -- botão "Inverter rota"
    da tela (Hugo, 17/08), útil quando o trajeto calculado fica melhor
    rodado de trás pra frente (ex: fim do dia perto de casa do
    motorista). Não precisa recalcular km (mesmo trajeto, sentido
    oposto -- soma das distâncias é a mesma), mas chama
    _recalcular_km_silencioso do mesmo jeito que reordenar_paradas/
    mover_parada, pra não deixar essa função como exceção do padrão."""
    conn = _conectar()
    try:
        paradas = conn.execute(
            "SELECT id FROM rascunhos_parada WHERE rascunho_id = ? ORDER BY ordem", (rascunho_id,),
        ).fetchall()
        n = len(paradas)
        for i, p in enumerate(paradas):
            conn.execute("UPDATE rascunhos_parada SET ordem = ? WHERE id = ?", (n - 1 - i, p["id"]))
        _tocar(conn, rascunho_id)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def mover_paradas(itens: list[dict], rascunho_destino_id: int) -> int:
    """Move várias paradas de uma vez pro mesmo rascunho DESTINO --
    seleção múltipla + "Mover selecionados" da tela (Hugo, 17/08), mesma
    mecânica de mover_parada mas numa transação só (evita N recálculos
    de km/geocodificação pra um lote inteiro).

    `itens` é uma lista de {"service_id", "rascunho_origem_id"} -- cada
    parada pode vir de uma rota de origem diferente, a seleção não
    precisa ser de uma rota só. Parada cujo service_id já está no
    destino é ignorada (mesmo edge case aceito em duplicar_rascunho: dá
    pra existir o mesmo pedido em 2 rascunhos; aqui só evita estourar a
    UNIQUE(rascunho_id, service_id) -- não é tratado como erro).

    Retorna quantas paradas foram efetivamente movidas."""
    conn = _conectar()
    try:
        ids_destino = {row["service_id"] for row in conn.execute(
            "SELECT service_id FROM rascunhos_parada WHERE rascunho_id = ?", (rascunho_destino_id,),
        ).fetchall()}
        prox = conn.execute(
            "SELECT COALESCE(MAX(ordem), -1) + 1 AS prox FROM rascunhos_parada WHERE rascunho_id = ?",
            (rascunho_destino_id,),
        ).fetchone()["prox"]

        origens_tocadas = set()
        movidas = 0
        for item in itens:
            service_id, origem_id = item["service_id"], item["rascunho_origem_id"]
            if service_id in ids_destino:
                continue
            parada = conn.execute(
                "SELECT * FROM rascunhos_parada WHERE rascunho_id = ? AND service_id = ?",
                (origem_id, service_id),
            ).fetchone()
            if not parada:
                continue
            conn.execute("DELETE FROM rascunhos_parada WHERE id = ?", (parada["id"],))
            _inserir_parada(conn, rascunho_destino_id, prox + movidas, parada)
            ids_destino.add(service_id)
            origens_tocadas.add(origem_id)
            movidas += 1

        for origem_id in origens_tocadas:
            _tocar(conn, origem_id)
            _recalcular_km_silencioso(conn, origem_id)
        if movidas:
            _tocar(conn, rascunho_destino_id)
            _recalcular_km_silencioso(conn, rascunho_destino_id)
        conn.commit()
        return movidas
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def fundir_rascunhos(rascunho_origem_id: int, rascunho_destino_id: int) -> dict:
    """Funde um rascunho no outro -- botão "Fundir com" do card (Hugo,
    17/08): todas as paradas do rascunho ORIGEM passam pro DESTINO
    (mantendo a ordem relativa, acrescentadas ao fim) e o rascunho
    ORIGEM vira DESCARTADO (mesmo mecanismo de descartar_rascunho, sem
    apagar rascunhos_parada -- não precisa limpeza extra). Só entre
    rascunhos ainda em RASCUNHO (não dá pra fundir rota já ENVIADA por
    aqui, mesma trava do drag-and-drop entre cards).

    Parada com o mesmo service_id nos dois rascunhos (edge case aceito
    em duplicar_rascunho) não é duplicada no destino -- fica só a cópia
    que já estava lá; a do rascunho origem é descartada junto com ele
    (linha órfã, inofensiva: o pool só reaparece se NENHUM rascunho
    ativo tiver aquele service_id, e o destino continua com ele).

    Retorna {"paradas_movidas", "paradas_duplicadas"}."""
    if rascunho_origem_id == rascunho_destino_id:
        raise ValueError("Não dá pra fundir uma rota com ela mesma.")
    conn = _conectar()
    try:
        origem = conn.execute("SELECT * FROM rascunhos_rota WHERE id = ?", (rascunho_origem_id,)).fetchone()
        destino = conn.execute("SELECT * FROM rascunhos_rota WHERE id = ?", (rascunho_destino_id,)).fetchone()
        if not origem or not destino:
            raise ValueError("Rota de origem ou destino não encontrada.")
        if origem["status"] != STATUS_RASCUNHO or destino["status"] != STATUS_RASCUNHO:
            raise ValueError("Só dá pra fundir rotas ainda em rascunho (não enviadas).")

        ids_destino = {row["service_id"] for row in conn.execute(
            "SELECT service_id FROM rascunhos_parada WHERE rascunho_id = ?", (rascunho_destino_id,),
        ).fetchall()}
        paradas = conn.execute(
            "SELECT * FROM rascunhos_parada WHERE rascunho_id = ? ORDER BY ordem", (rascunho_origem_id,),
        ).fetchall()
        paradas_a_mover = [p for p in paradas if p["service_id"] not in ids_destino]
        prox = conn.execute(
            "SELECT COALESCE(MAX(ordem), -1) + 1 AS prox FROM rascunhos_parada WHERE rascunho_id = ?",
            (rascunho_destino_id,),
        ).fetchone()["prox"]
        for i, p in enumerate(paradas_a_mover):
            conn.execute(
                "UPDATE rascunhos_parada SET rascunho_id = ?, ordem = ? WHERE id = ?",
                (rascunho_destino_id, prox + i, p["id"]),
            )

        conn.execute(
            "UPDATE rascunhos_rota SET status = ?, atualizado_em = datetime('now','localtime') WHERE id = ?",
            (STATUS_DESCARTADO, rascunho_origem_id),
        )
        _tocar(conn, rascunho_destino_id)
        _recalcular_km_silencioso(conn, rascunho_destino_id)
        conn.commit()
        logger.info(f"Rascunho {rascunho_origem_id} fundido em {rascunho_destino_id}: "
                    f"{len(paradas_a_mover)} parada(s) movida(s).")
        return {"paradas_movidas": len(paradas_a_mover), "paradas_duplicadas": len(paradas) - len(paradas_a_mover)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def reordenar_paradas(rascunho_id: int, ordem_service_ids: list[int]):
    conn = _conectar()
    try:
        for ordem, service_id in enumerate(ordem_service_ids):
            conn.execute(
                "UPDATE rascunhos_parada SET ordem = ? WHERE rascunho_id = ? AND service_id = ?",
                (ordem, rascunho_id, service_id),
            )
        _tocar(conn, rascunho_id)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def remover_parada(rascunho_id: int, service_id: int) -> dict | None:
    """Retorna os dados completos da parada removida (mesmas chaves de
    _parada_de_servico) pra quem chama (endpoint da tela) devolver ela
    pro pool sem precisar de reload nem depender de um estado antigo
    guardado no front."""
    conn = _conectar()
    try:
        row = conn.execute(
            "SELECT * FROM rascunhos_parada WHERE rascunho_id = ? AND service_id = ?",
            (rascunho_id, service_id),
        ).fetchone()
        conn.execute(
            "DELETE FROM rascunhos_parada WHERE rascunho_id = ? AND service_id = ?",
            (rascunho_id, service_id),
        )
        _tocar(conn, rascunho_id)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
        return dict(row) if row else None
    finally:
        conn.close()


def _recusar_se_retornando(service_ids) -> None:
    """Pedido Retornando (no carro do motorista, editar rota enviada) nao entra em rascunho.
    Le o conjunto ativo uma vez so. Falha ao ler a tabela nao barra (so loga)."""
    import pedidos_retornando
    try:
        conn = pedidos_retornando.conectar(DB_PATH)
        try:
            ativos = pedidos_retornando.ativos(conn)
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"nao checou pedido retornando ({e}); seguindo")
        return
    if any(sid in ativos for sid in service_ids):
        raise ValueError("Pedido retornando ao galpão: só entra em rota depois do recebimento em /retornos.")


def _recusar_se_ja_em_rota(paradas: list[dict]) -> None:
    """Pedido que ja e parada de um rascunho vivo de hoje em diante (inclusive da propria rota) nao entra
    em outra (regra 27 do Mudar data: tela aberta antes de uma mudanca). Falha ao ler as rotas nao barra
    (so loga)."""
    try:
        vivos = rascunho_vivo_por_service_id(date.today())
    except sqlite3.Error as e:
        logger.warning(f"nao checou pedido ja em rota ({e}); seguindo")
        return
    achados = []
    for p in paradas:
        vivo = vivos.get(p.get("service_id"))
        if vivo:
            pedido = str(p.get("codigo") or "").lstrip("#") or f"pedido {p.get('service_id')}"
            dia = date.fromisoformat(vivo["data_alvo"]).strftime("%d/%m")
            achados.append(f"{pedido} ({dia}, {vivo['nome']})")
    if not achados:
        return
    texto = "; ".join(achados[:5]) + (f" e mais {len(achados) - 5}" if len(achados) > 5 else "")
    tire = "Tire o pedido de lá" if len(achados) == 1 else "Tire os pedidos de lá"
    raise ValueError(f"Já em rota: {texto}. {tire} antes de colocar em outra rota.")


def adicionar_parada(rascunho_id: int, parada: dict, ordem: int | None = None):
    """`parada` já vem no formato processado (mesmas chaves de
    _parada_de_servico/planejamento_rotas._servico_para_pool: service_id,
    codigo, titulo, endereco, latitude, longitude, sender_id,
    remetente_nome, nivel_dificuldade, volume_caixas,
    horario_atendimento_inicio, horario_atendimento_fim) -- o endpoint da
    tela repassa o item do pool tal como já foi carregado no GET
    /planejamento, sem precisar bater na VUUPT de novo."""
    _recusar_se_retornando([parada.get("service_id")])
    _recusar_se_ja_em_rota([parada])
    trava_classificacao.recusar([parada], _carregar_config, DB_PATH)
    conn = _conectar()
    try:
        if ordem is None:
            row = conn.execute(
                "SELECT COALESCE(MAX(ordem), -1) + 1 AS prox FROM rascunhos_parada WHERE rascunho_id = ?",
                (rascunho_id,),
            ).fetchone()
            ordem = row["prox"]
        _inserir_parada(conn, rascunho_id, ordem, parada)
        _tocar(conn, rascunho_id)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def renomear_rascunho(rascunho_id: int, novo_nome: str):
    """Renomeia um rascunho -- botão de editar nome na tela de
    planejamento (Hugo, 16/08). Só edita o registro local; o front
    trava o botão pra rota já ENVIADA (o nome de verdade passa a ser o
    que está gravado na rota da VUUPT, renomear só aqui divergiria sem
    refletir lá)."""
    novo_nome = (novo_nome or "").strip()
    if not novo_nome:
        raise ValueError("Nome da rota não pode ficar vazio.")
    conn = _conectar()
    try:
        conn.execute(
            "UPDATE rascunhos_rota SET nome = ?, atualizado_em = datetime('now','localtime') WHERE id = ?",
            (novo_nome, rascunho_id),
        )
        conn.commit()
    finally:
        conn.close()


def trocar_motorista(rascunho_id: int, agent_id: int | None, vehicle_id: int | None, motorista_nome: str | None,
                     token: str | None = None, placas: dict | None = None,
                     trava_sem_carro: bool = False) -> dict:
    """Em rota ENVIADA (editar rota enviada, 10/11) a troca vai primeiro pra Vuupt
    (edicao_rota.trocar_motorista_veiculo: rota iniciada so troca o carro) e so grava
    aqui depois do ok. Recusa vira ValueError. Fora de ENVIADO so mexe no banco local.
    Em ENVIADO, motorista de verdade sem carro (regras.veiculos, placas = {vehicle_id: placa}
    ou None) e recusado com trava_sem_carro ligada; desligada passa e volta {"aviso": texto}.
    "Sem motorista" (agent_id None) sempre passa."""
    rascunho = buscar_rascunho(rascunho_id)
    retorno = {}
    enviado = bool(rascunho and rascunho["status"] == STATUS_ENVIADO)
    if enviado:
        import edicao_rota
        from regras import veiculos as veiculos_regras
        _recusar_se_lalamove_com_corrida(rascunho)
        erro_carro = veiculos_regras.verificar_carro(
            {"agent_id": agent_id, "vehicle_id": vehicle_id, "motorista_nome": motorista_nome}, placas)
        if erro_carro and trava_sem_carro:
            raise ValueError(erro_carro)
        if erro_carro:
            retorno["aviso"] = erro_carro
        resultado = edicao_rota.trocar_motorista_veiculo(token, rascunho["vuupt_route_id"], agent_id, vehicle_id)
        if not resultado["ok"]:
            raise ValueError(resultado["erro"])
        if str(agent_id or "") != str(rascunho["agent_id"] or ""):   # so o carro mudou: nao avisa
            if rascunho["agent_id"]:
                _avisar_push(rascunho["vuupt_route_id"], "motorista_saiu", agent_id=rascunho["agent_id"])
            if agent_id:
                _avisar_push(rascunho["vuupt_route_id"], "motorista_entrou", agent_id=agent_id)
        logger.info(f"Rota {rascunho['vuupt_route_id']} (rascunho {rascunho_id}): motorista/carro "
                    f"{rascunho['agent_id']}/{rascunho['vehicle_id']} -> {agent_id}/{vehicle_id}")
    try:
        conn = _conectar()
        try:
            conn.execute(
                "UPDATE rascunhos_rota SET agent_id = ?, vehicle_id = ?, motorista_nome = ? WHERE id = ?",
                (agent_id, vehicle_id, motorista_nome, rascunho_id),
            )
            _tocar(conn, rascunho_id)
            conn.commit()
        finally:
            conn.close()
    except Exception:
        if enviado:
            # a Vuupt ja trocou: card e Vuupt divergem ate alguem corrigir
            logger.error(f"Rota {rascunho['vuupt_route_id']} (rascunho {rascunho_id}): Vuupt trocou para "
                         f"agent {agent_id} / vehicle {vehicle_id}, mas o rascunho local NAO foi gravado")
        raise
    if enviado:
        # romaneio leva motorista/placa: refaz em segundo plano (best-effort)
        try:
            from documentacao_rota import agendar as _agendar_documentacao
            _agendar_documentacao(rascunho["vuupt_route_id"], rascunho["data_alvo"], motivo="motorista/carro trocado")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Romaneio da rota {rascunho['vuupt_route_id']} nao reagendado: {e}")
    return retorno


def publicar_oferta(rascunho_id: int):
    """RASCUNHO -> OFERTADA -- botão 'Publicar para motoristas' (Hugo,
    22/08). Só a transição de status; o resumo/elegibilidade e o
    registro da oferta em si vivem em regras/ofertas_rota.py (chamado
    ANTES desta função por painel_agentes/planejamento_rotas.py::
    publicar_oferta_rascunho, que decide o resumo e quem é elegível)."""
    conn = _conectar()
    try:
        conn.execute(
            "UPDATE rascunhos_rota SET status = ?, oferta_agendada_em = NULL, atualizado_em = datetime('now','localtime') "
            "WHERE id = ? AND status = ?",
            (STATUS_OFERTADA, rascunho_id, STATUS_RASCUNHO),
        )
        conn.commit()
    finally:
        conn.close()


def despublicar_oferta(rascunho_id: int):
    """OFERTADA -> RASCUNHO -- botão 'Despublicar' (Hugo, 22/08),
    desistência de publicar antes de qualquer motorista escolher (ver
    regras/ofertas_rota.cancelar_oferta pra a oferta em si, que recusa
    cancelar se já tiver sido ESCOLHIDA -- nesse caso o rascunho segue
    OFERTADA até o próximo pull aplicar a escolha)."""
    conn = _conectar()
    try:
        conn.execute(
            "UPDATE rascunhos_rota SET status = ?, oferta_agendada_em = NULL, atualizado_em = datetime('now','localtime') "
            "WHERE id = ? AND status = ?",
            (STATUS_RASCUNHO, rascunho_id, STATUS_OFERTADA),
        )
        conn.commit()
    finally:
        conn.close()


def aplicar_escolha_motorista(rascunho_id: int, agent_id: int, vehicle_id: int | None, motorista_nome: str | None):
    """Aplica a escolha de um motorista sobre uma oferta (vinda do pull
    da VPS, ver roteirizacao/sincronizar_respostas_confirmacao.py) --
    grava o motorista escolhido e volta o rascunho pra RASCUNHO, pronto
    pro fluxo normal de revisão/'Confirmar e Enviar' que já existe
    (decisão do Hugo, 22/08: a escolha do motorista nunca dispara envio
    à Vuupt sozinha). Idempotente: reaplicar a mesma escolha (ex.: pull
    rodado de novo antes do rascunho sair de OFERTADA por outro motivo)
    só regrava os mesmos campos, sem efeito colateral."""
    conn = _conectar()
    try:
        conn.execute(
            "UPDATE rascunhos_rota SET agent_id = ?, vehicle_id = ?, motorista_nome = ?, "
            "status = ?, atualizado_em = datetime('now','localtime') WHERE id = ?",
            (agent_id, vehicle_id, motorista_nome, STATUS_RASCUNHO, rascunho_id),
        )
        conn.commit()
    finally:
        conn.close()


# Espelho de criar_rotas_diarias.BASE_LOCATION_ID (operational_base_id
# da base na VUUPT, confirmado em produção) -- importar criar_rotas_
# diarias aqui só pra ler a constante puxaria selecao_modelo/rotas_client
# e todo o resto do pipeline pra dentro do painel.
BASE_LOCATION_ID = 6950


def referencia_para_rascunho_manual(data_alvo: date) -> dict:
    """
    Campos que um rascunho criado NA TELA (nova rota vazia ou rota a
    partir da seleção) herda: do primeiro rascunho do lote ativo da
    data, quando existe; senão -- data ainda sem lote, achado do Hugo
    12/08: a tela travava com "Nenhum lote ativo para essa data" mesmo
    com pool na tela -- os MESMOS padrões que criar_rotas_diarias.py
    usaria (lote_id novo no padrão de criar_lote_rascunhos, base 6950
    na ida e na volta, saída 13:00Z, partição Seco/GRANDE_SP), e o
    rascunho criado passa a ser ele mesmo o lote ativo da data.
    """
    conn = _conectar()
    try:
        lote_ativo = _lote_ativo_id(conn, data_alvo)
    finally:
        conn.close()
    # a lista traz tambem ENVIADAS de lotes anteriores (18/11): a referencia e sempre do lote ativo
    rascunhos_do_dia = [r for r in listar_rascunhos_do_dia(data_alvo) if r["lote_id"] == lote_ativo]
    if rascunhos_do_dia:
        r = rascunhos_do_dia[0]
        return {chave: r[chave] for chave in (
            "lote_id", "particao", "tipo_rota",
            "start_location_base_id", "end_location_base_id", "start_at",
        )}
    from roteirizacao_dados import start_at_rota  # mesma hora de início do criador diário (06:00 BRT)
    return {
        "lote_id": f"{data_alvo.isoformat()}-{uuid.uuid4().hex[:8]}",
        "particao": "Seco",
        "tipo_rota": "GRANDE_SP",
        "start_location_base_id": BASE_LOCATION_ID,
        "end_location_base_id": BASE_LOCATION_ID,
        "start_at": start_at_rota(data_alvo),
    }


def _proximo_numero_ordem(conn: sqlite3.Connection, data_alvo: date) -> int:
    """Próximo #N livre pro nome da rota nessa data, seguindo o mesmo
    padrão nativo do VUUPT ('Planejamento - DD/MM/AAAA - #N') que
    criar_rotas_diarias.py já usa -- olha o nome de TODOS os rascunhos
    não descartados da data (manual ou gerado pelo pipeline) e continua
    a numeração dali, em vez de reiniciar em #1 e colidir com uma rota
    que já existe."""
    maior = 0
    for row in conn.execute(
        "SELECT nome FROM rascunhos_rota WHERE data_alvo = ? AND status != ?",
        (data_alvo.isoformat(), STATUS_DESCARTADO),
    ).fetchall():
        match = _PADRAO_NUMERO_ROTA.search(row["nome"] or "")
        if match:
            maior = max(maior, int(match.group(1)))
    return maior + 1


def criar_rascunho_vazio(data_alvo: date, lote_id: str, particao: str, tipo_rota: str,
                         start_location_base_id: int, end_location_base_id: int | None,
                         start_at: str) -> int:
    """Rascunho sem paradas, usado quando o Hugo cria uma rota extra na
    tela pra receber paradas arrastadas de uma rota cheia."""
    conn = _conectar()
    try:
        nome = f"Planejamento - {data_alvo.strftime('%d/%m/%Y')} - #{_proximo_numero_ordem(conn, data_alvo)}"
        cursor = conn.execute("""
            INSERT INTO rascunhos_rota (
                data_alvo, lote_id, nome, particao, tipo_rota,
                start_location_base_id, end_location_base_id, start_at, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data_alvo.isoformat(), lote_id, nome, particao, tipo_rota,
            start_location_base_id, end_location_base_id, start_at, STATUS_RASCUNHO,
        ))
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def criar_rascunho_com_paradas(data_alvo: date, lote_id: str, particao: str, tipo_rota: str,
                               start_location_base_id: int, end_location_base_id: int | None,
                               start_at: str, paradas: list[dict]) -> int:
    """criar_rascunho_vazio + paradas já dentro, numa transação só --
    botão 'Criar rota' da seleção múltipla do pool (Hugo, 12/08):
    selecionar vários cards e virar rascunho direto, sem criar rota
    vazia e arrastar um por um. `paradas` no mesmo formato processado
    de adicionar_parada (itens do pool, tal como carregados no GET)."""
    _recusar_se_retornando([p.get("service_id") for p in paradas])
    _recusar_se_ja_em_rota(paradas)
    trava_classificacao.recusar(paradas, _carregar_config, DB_PATH)
    conn = _conectar()
    try:
        nome = f"Planejamento - {data_alvo.strftime('%d/%m/%Y')} - #{_proximo_numero_ordem(conn, data_alvo)}"
        cursor = conn.execute("""
            INSERT INTO rascunhos_rota (
                data_alvo, lote_id, nome, particao, tipo_rota,
                start_location_base_id, end_location_base_id, start_at, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data_alvo.isoformat(), lote_id, nome, particao, tipo_rota,
            start_location_base_id, end_location_base_id, start_at, STATUS_RASCUNHO,
        ))
        rascunho_id = cursor.lastrowid
        for ordem, parada in enumerate(paradas):
            _inserir_parada(conn, rascunho_id, ordem, parada)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
        return rascunho_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_PADRAO_COPIA = re.compile(r"\s*\(c[oó]pia(?:\s+\d+)?\)\s*$", re.IGNORECASE)


def _nome_copia(conn: sqlite3.Connection, nome_original: str, lote_id: str) -> str:
    """'Rota X' -> 'Rota X (cópia)', incrementando se já existir uma
    cópia com esse nome no lote (e sem empilhar sufixo em cópia de
    cópia -- primeiro tira um '(cópia)'/'(cópia N)' que já esteja no
    fim do nome original)."""
    base = _PADRAO_COPIA.sub("", nome_original).rstrip() or nome_original
    nomes_existentes = {
        row["nome"] for row in conn.execute(
            "SELECT nome FROM rascunhos_rota WHERE lote_id = ? AND status != ?",
            (lote_id, STATUS_DESCARTADO),
        ).fetchall()
    }
    candidato = f"{base} (cópia)"
    n = 2
    while candidato in nomes_existentes:
        candidato = f"{base} (cópia {n})"
        n += 1
    return candidato


def duplicar_rascunho(rascunho_id: int) -> int:
    """
    Duplica um rascunho -- inclusive um já ENVIADO (pedido do Hugo,
    13/08: "duplicar tanto as que não foram quanto as que foram
    enviadas"). rascunhos_parada continua guardando as paradas de uma
    rota ENVIADA mesmo depois do envio (enviar_rascunho só as apaga se
    removidas por conflito), então a cópia é sempre um snapshot fiel do
    que está no card no momento do clique.

    A cópia nasce SEMPRE em status RASCUNHO, no MESMO lote da origem --
    e por nascer assim, cai automaticamente na mesma trava de edição do
    resto da tela (só RASCUNHO é editável), mesmo quando a origem já
    virou ENVIADO e está travada. Motorista/base/horário são herdados
    tal como estão na origem (ponto de partida pra ajuste manual, não
    uma rota vazia); vuupt_route_id/erro_envio/enviado_em NÃO são
    herdados (INSERT novo, ficam NULL).

    Pedido com o mesmo service_id em dois rascunhos do lote (origem e
    cópia) não é impedido aqui: se ambos forem enviados sem que a
    sobreposição seja editada antes, o segundo envio esbarra na MESMA
    checagem de conflito ao vivo contra a VUUPT que enviar_rascunho já
    faz pra qualquer dado desatualizado (criar_rota_removendo_conflitos)
    -- não é um risco novo introduzido aqui.

    Retorna o id do novo rascunho.
    """
    origem = buscar_rascunho(rascunho_id)
    if not origem:
        raise ValueError(f"Rascunho {rascunho_id} não encontrado.")

    conn = _conectar()
    try:
        # 18/11: a copia vai pro lote ATIVO da data -- a origem pode ser uma
        # ENVIADA de lote anterior (a tela mostra todas); copia no lote antigo
        # tornaria ele o ativo de novo e esconderia os rascunhos do lote novo.
        lote_destino = _lote_ativo_id(conn, date.fromisoformat(origem["data_alvo"])) or origem["lote_id"]
        nome_copia = _nome_copia(conn, origem["nome"], lote_destino)
        cursor = conn.execute("""
            INSERT INTO rascunhos_rota (
                data_alvo, lote_id, nome, particao, tipo_rota, zona, tipo_veiculo,
                agent_id, vehicle_id, motorista_nome,
                start_location_base_id, end_location_base_id,
                start_at, km_estimado, horas_estimadas, turno, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            origem["data_alvo"], lote_destino, nome_copia, origem["particao"],
            origem["tipo_rota"], origem["zona"], origem.get("tipo_veiculo"), origem["agent_id"], origem["vehicle_id"],
            origem["motorista_nome"], origem["start_location_base_id"], origem["end_location_base_id"],
            origem["start_at"], origem["km_estimado"], origem.get("horas_estimadas"), origem.get("turno"),
            STATUS_RASCUNHO,
        ))
        novo_id = cursor.lastrowid
        for p in origem["paradas"]:
            _inserir_parada(conn, novo_id, p["ordem"], p)
        conn.commit()
        logger.info(f"Rascunho {rascunho_id} duplicado -> {novo_id} ('{nome_copia}').")
        return novo_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_PADRAO_NOME_AUTOMATICO = re.compile(r"^Planejamento - \d{2}/\d{2}/\d{4} - #\d+$")


def validar_nova_data(data_atual: str, nova_data: date, hoje: date | None = None) -> None:
    """Recusa (ValueError) novo dia anterior a hoje ou igual ao dia atual da rota (`data_atual` ISO)."""
    hoje = hoje or date.today()
    if nova_data < hoje:
        raise ValueError("O novo dia não pode ser anterior a hoje.")
    atual = date.fromisoformat(data_atual)
    if nova_data == atual:
        raise ValueError(f"A rota já é de {atual:%d/%m}.")


def mudar_data(rascunho_id: int, nova_data: date, usuario: str, motivo: str | None = None,
               hoje: date | None = None) -> dict:
    """Troca o dia de um rascunho em edição (RASCUNHO/ERRO_ENVIO): data, hora de saída (a mesma no
    novo dia), lote do destino, nome automático renumerado e histórico (adiada_*). Publicação
    agendada é retirada (vira aviso); lançamento da Lalamove mantém a hora no novo dia. Numa só
    transação; a foto do plano (rascunhos_plano_original) não muda. Recusa = ValueError."""
    from roteirizacao_dados import hora_saida_de_start_at, start_at_na_hora, start_at_rota
    conn = _conectar()
    try:
        row = conn.execute("SELECT * FROM rascunhos_rota WHERE id = ?", (rascunho_id,)).fetchone()
        if not row:
            raise ValueError("Rota não encontrada.")
        rascunho = dict(row)
        if rascunho["status"] not in (STATUS_RASCUNHO, STATUS_ERRO_ENVIO):
            raise ValueError(f"Só rota em edição muda de dia por aqui (status={rascunho['status']}).")
        validar_nova_data(rascunho["data_alvo"], nova_data, hoje)
        _recusar_se_lalamove_com_corrida(rascunho)

        hora = hora_saida_de_start_at(rascunho["start_at"])
        start_at = start_at_na_hora(nova_data, hora) if hora is not None else start_at_rota(nova_data)
        lote_id = _lote_ativo_id(conn, nova_data) or f"{nova_data.isoformat()}-{uuid.uuid4().hex[:8]}"
        nome_antigo = rascunho["nome"] or ""
        nome = nome_antigo
        if _PADRAO_NOME_AUTOMATICO.match(nome_antigo):
            nome = f"Planejamento - {nova_data:%d/%m/%Y} - #{_proximo_numero_ordem(conn, nova_data)}"
        elif conn.execute("SELECT 1 FROM rascunhos_rota WHERE lote_id = ? AND status != ? AND nome = ?",
                          (lote_id, STATUS_DESCARTADO, nome_antigo)).fetchone():
            nome = _nome_copia(conn, nome_antigo, lote_id)

        avisos = []
        if rascunho.get("oferta_agendada_em"):
            avisos.append("A publicação agendada foi retirada: agende de novo no novo dia.")
        lancar_em = rascunho.get("lalamove_lancar_em")
        if lancar_em:
            lancar_em = f"{nova_data.isoformat()} {lancar_em.split()[-1]}"
            conn.execute("UPDATE rascunhos_rota SET lalamove_lancar_tentativas = 0 WHERE id = ?", (rascunho_id,))

        conn.execute("""
            UPDATE rascunhos_rota
            SET data_alvo = ?, start_at = ?, lote_id = ?, nome = ?,
                oferta_agendada_em = NULL, oferta_agendada_erro = NULL, lalamove_lancar_em = ?,
                adiada_de = ?, adiada_motivo = ?, adiada_por = ?, adiada_em = datetime('now','localtime')
            WHERE id = ?
        """, (nova_data.isoformat(), start_at, lote_id, nome, lancar_em,
              rascunho["data_alvo"], motivo, usuario, rascunho_id))
        _tocar(conn, rascunho_id)
        paradas = [dict(p) for p in conn.execute(
            "SELECT * FROM rascunhos_parada WHERE rascunho_id = ? ORDER BY ordem", (rascunho_id,))]
        conn.commit()
        logger.info(f"Rascunho {rascunho_id} mudou de dia: {rascunho['data_alvo']} -> {nova_data.isoformat()} "
                    f"por {usuario}.")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    config = _carregar_config()
    _avisar_freshhub(f"roteirizado, rascunho {rascunho_id} (mudou de dia)", lambda: eventos_freshhub.roteirizados(
        config, paradas, rascunho_id=rascunho_id, rota_nome=nome, data_alvo=nova_data.isoformat()))
    return {"de": rascunho["data_alvo"], "para": nova_data.isoformat(), "nome_antigo": nome_antigo,
            "nome": nome, "avisos": avisos}


def _cancelar_no_nucleo(vuupt_route_id: int):
    """A rota deixou de valer: marca no nucleo, que e de onde o app do motorista le
    (27/12: cancelar e reenviar deixava as duas no app). Best-effort."""
    try:
        from nucleo import banco as nucleo_banco
        from nucleo.rotas import marcar_cancelada_por_vuupt_route_id
        conn = nucleo_banco.conectar(DB_PATH)
        try:
            marcar_cancelada_por_vuupt_route_id(vuupt_route_id, conn=conn)
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Rota VUUPT {vuupt_route_id} cancelada, mas não marcada no núcleo: {e}")


def descartar_rascunho(rascunho_id: int, *, permitir_enviado: bool = False):
    """As paradas não são apagadas fisicamente aqui de propósito: o
    rascunho passa a status=DESCARTADO, e como o pool de não alocados é
    sempre 'not_assigned da VUUPT menos o que está em rascunho ATIVO',
    as paradas voltam pro pool sozinhas -- sem precisar de nenhuma
    limpeza extra em rascunhos_parada.

    Só descarta RASCUNHO/ERRO_ENVIO por padrão: com a tela aberta em
    paralelo em outra sessão, o id pode ter virado ENVIADO depois do
    render -- descartar aí deixaria a rota da VUUPT sem card local
    (fantasma). permitir_enviado=True é só pros fluxos internos que
    descartam um ENVIADO de propósito, com a rota da VUUPT já
    cancelada/inexistente (preparar_cancelamento_de_parada)."""
    permitidos = [STATUS_RASCUNHO, STATUS_ERRO_ENVIO]
    if permitir_enviado:
        permitidos.append(STATUS_ENVIADO)
    conn = _conectar()
    try:
        antes = conn.execute("SELECT status, vuupt_route_id FROM rascunhos_rota WHERE id = ?",
                             (rascunho_id,)).fetchone()
        cursor = conn.execute(
            f"UPDATE rascunhos_rota SET status = ?, atualizado_em = datetime('now','localtime') "
            f"WHERE id = ? AND status IN ({','.join('?' * len(permitidos))})",
            (STATUS_DESCARTADO, rascunho_id, *permitidos),
        )
        if cursor.rowcount == 0:
            logger.warning(f"Descarte do rascunho {rascunho_id} ignorado -- status atual "
                           f"não é descartável (provável edição concorrente em outra sessão).")
        conn.commit()
    finally:
        conn.close()
    if cursor.rowcount and antes["status"] == STATUS_ENVIADO and antes["vuupt_route_id"]:
        _cancelar_no_nucleo(antes["vuupt_route_id"])


def reverter_para_rascunho(rascunho_id: int):
    """Devolve um rascunho ENVIADO pro status RASCUNHO -- usado por
    cancelar_rota_enviada (Hugo, 18/08: cancelar não deve espalhar as
    paradas de volta pro pool, e sim deixar a MESMA rota editável de
    novo em "Pendentes de envio", pronta pra ajustar e reenviar).
    vuupt_route_id/enviado_em são limpos (a rota antiga não existe
    mais); motorista/veículo/paradas continuam como estavam.

    Os campos da corrida Lalamove (order_id/status/link/preço) também
    são limpos se a corrida já morreu (ou nunca existiu) -- sem isso,
    reenviar a rota mostrava a corrida velha no card e escondia o botão
    "Lançar na Lalamove". Corrida ainda ABERTA é preservada (cancelar
    na VUUPT não cancela na Lalamove -- pendência conhecida): apagar a
    referência aqui perderia o único rastro de uma corrida paga.
    lalamove_veiculo/special_requests ficam sempre (são escolha do
    card, não estado da corrida)."""
    from lalamove_client import STATUS_FINAIS

    conn = _conectar()
    try:
        row = conn.execute(
            "SELECT lalamove_order_id, lalamove_status, lalamove_share_link, vuupt_route_id, data_alvo "
            "FROM rascunhos_rota WHERE id = ?", (rascunho_id,)).fetchone()
        # A rota da VUUPT deixou de existir: o romaneio preparado em
        # segundo plano (documentacao_rota) virou órfão -- some junto.
        if row and row["vuupt_route_id"]:
            try:
                from documentacao_rota import descartar as _descartar_documentacao
                _descartar_documentacao(row["vuupt_route_id"], row["data_alvo"])
            except Exception as e:
                logger.warning(f"Romaneio da rota {row['vuupt_route_id']} não descartado: {e}")
        corrida_aberta = bool(row and row["lalamove_order_id"]
                              and (row["lalamove_status"] or "") not in STATUS_FINAIS)
        if corrida_aberta:
            logger.warning(
                f"Rascunho {rascunho_id} revertido pra RASCUNHO com corrida Lalamove ainda aberta "
                f"(#{row['lalamove_order_id']}, status {row['lalamove_status']}) -- cancelar na VUUPT "
                f"não cancela na Lalamove; acompanhar em {row['lalamove_share_link'] or 'app da Lalamove'}.")
        limpeza_lalamove = "" if corrida_aberta else (
            ", lalamove_order_id = NULL, lalamove_quotation_id = NULL, lalamove_status = NULL,"
            " lalamove_share_link = NULL, lalamove_preco = NULL, lalamove_erro = NULL,"
            " lalamove_atualizado_em = NULL")
        conn.execute(f"""
            UPDATE rascunhos_rota
            SET status = ?, vuupt_route_id = NULL, enviado_em = NULL, erro_envio = NULL{limpeza_lalamove},
                atualizado_em = datetime('now','localtime')
            WHERE id = ?
        """, (STATUS_RASCUNHO, rascunho_id))
        conn.commit()
    finally:
        conn.close()
    if row and row["vuupt_route_id"]:
        _cancelar_no_nucleo(row["vuupt_route_id"])


def reverter_por_vuupt_route_id(vuupt_route_id: int) -> int | None:
    """Mesma coisa que reverter_para_rascunho, mas achando o rascunho
    pelo vuupt_route_id -- pra rotinas externas que cancelam a rota
    direto na VUUPT sem passar pelo botão "Cancelar rota" do painel
    (ex: roteirizacao/cancelar_rotas_sem_motorista.py, rotina diária
    das 17h45, Hugo 19/08), mantendo o rascunho local sincronizado em
    vez de ficar como ENVIADO fantasma apontando pra uma rota que não
    existe mais. Retorna o rascunho_id revertido, ou None se a rota
    não tinha rascunho local (ex: criada pelo pipeline automático sem
    --gerar-rascunho, nunca passou por /planejamento)."""
    conn = _conectar()
    try:
        row = conn.execute(
            "SELECT id FROM rascunhos_rota WHERE vuupt_route_id = ? AND status = ?",
            (vuupt_route_id, STATUS_ENVIADO),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    reverter_para_rascunho(row["id"])
    return row["id"]


def marcar_enviado(rascunho_id: int, vuupt_route_id: int):
    conn = _conectar()
    try:
        conn.execute("""
            UPDATE rascunhos_rota
            SET status = ?, vuupt_route_id = ?, erro_envio = NULL, enviado_em = datetime('now','localtime')
            WHERE id = ?
        """, (STATUS_ENVIADO, vuupt_route_id, rascunho_id))
        conn.commit()
    finally:
        conn.close()

    # Km rodoviário definitivo antes de espelhar (11/09): rascunho que veio
    # do pipeline e nunca foi editado ainda está com o km em linha reta.
    # Best-effort -- o envio já aconteceu.
    try:
        conn = _conectar()
        try:
            recalcular_km(conn, rascunho_id, _gmaps_key())
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Rota VUUPT {vuupt_route_id} (rascunho {rascunho_id}): km não recalculado no envio: {e}")

    # Espelho no núcleo próprio (Fase A do app de motoristas, ver
    # DOC_EXECUCAO_CLAUDE_APP_MOTORISTAS.md) -- best-effort: qualquer
    # falha aqui NÃO pode desfazer o envio à VUUPT que acabou de acontecer.
    try:
        from nucleo.rotas import registrar_rota_enviada
        registrar_rota_enviada(rascunho_id, vuupt_route_id)
    except Exception as e:
        logger.warning(f"Rota VUUPT {vuupt_route_id} (rascunho {rascunho_id}) enviada, mas não espelhada no núcleo: {e}")


def marcar_erro_envio(rascunho_id: int, mensagem: str) -> bool:
    """So rascunho ainda pendente (RASCUNHO/ERRO_ENVIO) vira ERRO_ENVIO: nunca rebaixa ENVIADO
    nem DESCARTADO (envio concorrente que terminou antes). Devolve se mudou."""
    conn = _conectar()
    try:
        cur = conn.execute(
            "UPDATE rascunhos_rota SET status = ?, erro_envio = ? WHERE id = ? AND status IN (?, ?)",
            (STATUS_ERRO_ENVIO, mensagem, rascunho_id, STATUS_RASCUNHO, STATUS_ERRO_ENVIO),
        )
        conn.commit()
        if cur.rowcount == 0:
            logger.info(f"Rascunho {rascunho_id}: nao esta mais pendente, erro de envio nao gravado ({mensagem})")
        return cur.rowcount > 0
    finally:
        conn.close()


def _status_rascunho(rascunho_id: int) -> str | None:
    conn = _conectar()
    try:
        row = conn.execute("SELECT status FROM rascunhos_rota WHERE id = ?", (rascunho_id,)).fetchone()
        return row["status"] if row else None
    finally:
        conn.close()


def _materializar_paradas(rascunho_id: int, paradas: list[dict], token: str, config: dict,
                          pulso=None) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Cria na Vuupt o servico das paradas de id sintetico (nucleo/materializar.py: trava por codigo,
    busca por code antes de criar). So quem foi RECUSADO por regra sai do rascunho; quem esta com a
    trava ocupada por outro envio ou teve falha tecnica (rede, 429, 5xx, modo teste) fica onde esta.
    Devolve ({codigo: motivo} das que SAIRAM do rascunho (recusa), {codigo: motivo} das que ficaram por
    trava ocupada, {codigo: causa} das que ficaram por falha tecnica).
    `pulso` = heartbeat da trava do envio (materializar.EnvioInterrompido sobe se ela foi assumida)."""
    import time
    from vuupt_client import VuuptClient
    from nucleo import banco as nucleo_banco, normalizacao
    from nucleo.materializar import materializar_servicos

    sem_servico = [p for p in paradas if nucleo_pool.eh_sem_servico(p["service_id"])]
    inicio = time.monotonic()
    conn = nucleo_banco.conectar(DB_PATH)
    try:
        res = materializar_servicos([{"id": p["service_id"], "code": p["codigo"]} for p in sem_servico],
                                    VuuptClient(token), config, conn, pulso=pulso)
    finally:
        conn.close()
    if pulso is not None:
        pulso()   # ainda dono do envio antes de tirar parada do rascunho
    falhas: dict[str, str] = {}
    removidos: dict[str, str] = {}
    ocupados: dict[str, str] = {}
    transitorios: dict[str, str] = {}
    for p in sem_servico:
        # casa pelo id (o codigo da parada pode diferir do nucleo); sem id no resultado, pelo codigo
        codigo = res.codigos.get(int(p["service_id"])) or normalizacao.normalizar_codigo(p["codigo"])
        if codigo in res.ok:
            continue
        falhas[p["codigo"]] = (res.falhas.get(codigo) or res.falhas.get(str(p["service_id"]))
                               or "servico nao criado na Vuupt (sem resultado da materializacao)")
        if codigo in res.ocupados:
            ocupados[p["codigo"]] = falhas[p["codigo"]]   # outro envio esta criando: nao descarta a parada
            continue
        if codigo in res.transitorios:
            transitorios[p["codigo"]] = res.transitorios[codigo]   # falha tecnica: nao descarta a parada
            continue
        remover_parada(rascunho_id, p["service_id"])
        removidos[p["codigo"]] = falhas[p["codigo"]]
    logger.info(f"Rascunho {rascunho_id}: {len(sem_servico) - len(falhas)} de {len(sem_servico)} pedido(s) sem "
                f"servico ganharam servico na Vuupt em {time.monotonic() - inicio:.1f}s"
                + ("; sem servico: " + "; ".join(f"{c} ({m})" for c, m in falhas.items()) if falhas else ""))
    return removidos, ocupados, transitorios


TRAVA_ENVIO_VELHA_MIN = 15   # trava de processo morto no meio do envio (restart) expira sozinha
# (o envio vivo renova a trava a cada pedido e a cada passo na Vuupt: _renovar_envio)


def _travar_envio(rascunho_id: int) -> str | None:
    """Reserva o envio do rascunho (INSERT OR IGNORE atomico, transacao curta, nunca
    atravessa chamada HTTP). Devolve a marca da reserva ou None se outro envio ja esta em
    andamento. Trava com mais de TRAVA_ENVIO_VELHA_MIN minutos e assumida."""
    marca = f"pid={os.getpid()} {uuid.uuid4().hex[:8]}"
    agora = datetime.now()
    conn = _conectar()
    try:
        with conn:
            cur = conn.execute("INSERT OR IGNORE INTO rascunho_envio_trava (rascunho_id, iniciado_em, processo) "
                               "VALUES (?, ?, ?)", (rascunho_id, agora.strftime("%Y-%m-%d %H:%M:%S"), marca))
            if cur.rowcount == 1:
                return marca
            limite = (agora - timedelta(minutes=TRAVA_ENVIO_VELHA_MIN)).strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.execute("UPDATE rascunho_envio_trava SET iniciado_em = ?, processo = ? "
                               "WHERE rascunho_id = ? AND iniciado_em < ?",
                               (agora.strftime("%Y-%m-%d %H:%M:%S"), marca, rascunho_id, limite))
            if cur.rowcount == 1:
                logger.warning(f"Rascunho {rascunho_id}: trava de envio velha (> {TRAVA_ENVIO_VELHA_MIN} min) assumida")
                return marca
            return None
    finally:
        conn.close()


def _soltar_envio(rascunho_id: int, marca: str) -> None:
    """Best-effort: se falhar, a trava expira em TRAVA_ENVIO_VELHA_MIN minutos."""
    try:
        conn = _conectar()
        try:
            with conn:
                conn.execute("DELETE FROM rascunho_envio_trava WHERE rascunho_id = ? AND processo = ?",
                             (rascunho_id, marca))
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Rascunho {rascunho_id}: trava de envio nao foi solta ({e}); expira em "
                       f"{TRAVA_ENVIO_VELHA_MIN} min")


def _renovar_envio(rascunho_id: int, marca: str) -> bool:
    """Heartbeat da trava do envio: so o dono (marca) renova iniciado_em; transacao curta, nunca
    atravessa chamada HTTP. False = outro clique/processo assumiu a trava (achou que era velha)."""
    conn = _conectar()
    try:
        with conn:
            cur = conn.execute("UPDATE rascunho_envio_trava SET iniciado_em = ? WHERE rascunho_id = ? AND processo = ?",
                               (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), rascunho_id, marca))
        return cur.rowcount == 1
    finally:
        conn.close()


_MSG_ENVIO_ASSUMIDO = ("envio assumido por outro clique/processo (a trava deste envio foi perdida): este envio "
                       "parou sem criar a rota")


def _envio_perdido(rascunho_id: int, marca: str | None) -> str | None:
    """Antes de criar a rota: ainda dono da trava (heartbeat) e rascunho ainda pendente? Devolve o
    motivo pra parar (sem mexer em status nem paradas) ou None."""
    if marca is not None and not _renovar_envio(rascunho_id, marca):
        return _MSG_ENVIO_ASSUMIDO
    status = _status_rascunho(rascunho_id)
    if status not in (STATUS_RASCUNHO, STATUS_ERRO_ENVIO):
        return f"Rascunho mudou para {status} durante o envio: este envio parou sem criar a rota."
    return None


# nucleo_pedidos.status que o NUCLEO decide sozinho (nucleo/banco.PEDIDOS_FECHADOS_PELO_NUCLEO) -> texto da tela
_FECHADO_NO_NUCLEO = {"RETIRADA": "virou retirada no galpão", "CANCELADO": "cancelado"}


def _fechados_no_nucleo(paradas: list[dict]) -> dict:
    """{service_id: status} das paradas cujo pedido o nucleo fechou (RETIRADA / CANCELADO). O nucleo manda
    (Hugo, 04/12, PS-45879): essas saem do rascunho antes do envio, em vez de a Vuupt recusar a rota
    inteira. Id negativo e o sintetico do pedido sem servico (-id_pool). Nucleo ilegivel nao barra o envio:
    so avisa no log."""
    reais = [int(p["service_id"]) for p in paradas if p.get("service_id") and int(p["service_id"]) > 0]
    sinteticos = [-int(p["service_id"]) for p in paradas if p.get("service_id") and int(p["service_id"]) < 0]
    if not reais and not sinteticos:
        return {}
    status = tuple(_FECHADO_NO_NUCLEO)
    try:
        conn = sqlite3.connect(DB_PATH)
        try:
            linhas = conn.execute(
                f"SELECT vuupt_service_id, id_pool, status FROM nucleo_pedidos "
                f"WHERE status IN ({','.join('?' * len(status))}) AND ("
                f"vuupt_service_id IN ({','.join('?' * len(reais)) or 'NULL'}) "
                f"OR (vuupt_service_id IS NULL AND id_pool IN ({','.join('?' * len(sinteticos)) or 'NULL'})))",
                (*status, *reais, *sinteticos)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"Pedidos fechados no nucleo nao conferidos antes do envio ({e}); seguindo sem a guarda")
        return {}
    return {(sid if sid is not None else -id_pool): st for sid, id_pool, st in linhas}


def enviar_rascunho(rascunho_id: int, token: str) -> dict:
    """Um envio por rascunho de cada vez: o 2o clique concorrente (ou outro processo) e
    recusado sem tocar no rascunho, no nucleo nem na Vuupt. O trabalho e _enviar_rascunho,
    que renova a trava (heartbeat) a cada pedido materializado e antes de criar a rota."""
    marca = _travar_envio(rascunho_id)
    if marca is None:
        logger.info(f"Rascunho {rascunho_id}: envio recusado, outro envio deste rascunho em andamento")
        return {"rascunho_id": rascunho_id, "ok": False, "codigos_nao_prontos": [],
                "erro": "envio deste rascunho ja em andamento"}
    try:
        return _enviar_rascunho(rascunho_id, token, marca)
    finally:
        _soltar_envio(rascunho_id, marca)


def _enviar_rascunho(rascunho_id: int, token: str, marca: str | None = None) -> dict:
    """
    Confirma e envia UM rascunho pra VUUPT de verdade (Fase 3: botão
    'Confirmar e Enviar' da tela de planejamento) -- rotas_client.
    criar_rota_removendo_conflitos() com os service_ids na ordem atual
    do rascunho, agent_id/vehicle_id escolhidos, start_at/bases
    gravados na criação do rascunho.

    Idempotente: rascunho que não está mais em status RASCUNHO (já
    ENVIADO ou DESCARTADO) é pulado sem reprocessar. ERRO_ENVIO de uma
    tentativa anterior é aceito (Hugo, 07/10): o clique em "Confirmar e
    enviar" é a tentativa explícita de reenvio -- antes o card ficava
    preso com a mensagem velha e só saía dali descartando a rota ou
    mexendo no banco. "Confirmar e enviar todas" continua mandando só
    os RASCUNHO (filtro na tela), nunca reenvia erro sozinho.

    Se algum(ns) pedido(s) do rascunho já estavam em outra rota
    (conflito com dado desatualizado, mesmo achado de produção que
    motivou criar_rota_removendo_conflitos), a rota é criada só com o
    restante e os pedidos conflitantes voltam pro pool (removidos do
    rascunho, sem apagar o rascunho -- ele fica ENVIADO com menos
    paradas que originalmente).

    Retorna {"rascunho_id", "ok", "vuupt_route_id"?, "codigos_removidos"?, "erro"?}.
    """
    from rotas_client import criar_rota_removendo_conflitos
    from fingerprint_rotas import marcar_alocado

    rascunho = buscar_rascunho(rascunho_id)
    if not rascunho:
        return {"rascunho_id": rascunho_id, "ok": False, "erro": "Rascunho não encontrado.", "codigos_nao_prontos": []}
    if rascunho["status"] not in (STATUS_RASCUNHO, STATUS_ERRO_ENVIO):
        return {"rascunho_id": rascunho_id, "ok": False, "codigos_nao_prontos": [],
                "erro": f"Rascunho não está pendente de envio (status={rascunho['status']})."}
    if not rascunho["paradas"]:
        marcar_erro_envio(rascunho_id, "Rascunho sem paradas -- nada pra enviar.")
        return {"rascunho_id": rascunho_id, "ok": False, "erro": "Rascunho sem paradas.", "codigos_nao_prontos": []}

    # A rota so sai com pedido liberado pela Stokki (plano 1.2 do sistema novo, spec 5.4): parada cujo
    # pedido o retrato do pipeline mostra em espera (desde 09/11 so esse; separacao/conferencia vao) sai do rascunho (volta ao
    # pool; o servico continua not_assigned na Vuupt) e vira evento `nao_aprontou` no freshhub. Todo retorno
    # daqui em diante leva `codigos_nao_prontos` e a hora do retrato: a tela avisa quem saiu (revisao 25/10).
    config = _carregar_config()
    retrato, retrato_em = prontidao_stokki.carregar_retrato_stokki()
    paradas, nao_prontas = prontidao_stokki.separar_prontos(rascunho["paradas"], retrato)
    codigos_nao_prontos = [p["codigo"] for p in nao_prontas]
    saiu = {"codigos_nao_prontos": codigos_nao_prontos, "retrato_stokki_em": retrato_em}
    if nao_prontas:
        for p in nao_prontas:
            remover_parada(rascunho_id, p["service_id"])
        logger.info(f"Rascunho {rascunho_id}: {len(nao_prontas)} parada(s) em espera na Stokki "
                    f"voltaram ao pool: " + ", ".join(f"{p['codigo']} ({p['situacao_stokki']})" for p in nao_prontas))
        _avisar_freshhub("nao_aprontou", lambda: eventos_freshhub.nao_aprontaram(
            config, nao_prontas, contexto={"rascunho_id": rascunho_id, "rota_nome": rascunho["nome"],
                                           "origem": "envio"}))
    # Trava de classificacao (26/12): parada de cliente (CNPJ) sem nivel volta ao pool; a tela diz quem saiu.
    presas = trava_classificacao.retidos(paradas, config, DB_PATH)
    saiu["codigos_sem_classificacao"] = {p["codigo"]: p["nome"] for p in presas}
    if presas:
        for p in presas:
            remover_parada(rascunho_id, p["service_id"])
        paradas = [p for p in paradas if p["codigo"] not in saiu["codigos_sem_classificacao"]]
        logger.info(f"Rascunho {rascunho_id}: {len(presas)} parada(s) de cliente sem classificacao voltaram "
                    f"ao pool: {trava_classificacao.descrever(presas)}")
    if not paradas and presas:
        mensagem = (f"Nada enviado: cliente (CNPJ) sem classificação: {trava_classificacao.descrever(presas)}. "
                    f"{trava_classificacao.COMO_LIBERAR}")
        marcar_erro_envio(rascunho_id, mensagem)
        return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}
    # O nucleo manda (Hugo, 04/12, PS-45879): pedido que o nucleo fechou (virou retirada, cancelado) sai do
    # rascunho aqui, com o motivo na tela. Sem isto o servico ja cancelado derrubava a rota inteira na Vuupt.
    fechados = _fechados_no_nucleo(paradas)
    fechadas = [p for p in paradas if p["service_id"] in fechados]
    saiu["codigos_fechados"] = {p["codigo"]: fechados[p["service_id"]] for p in fechadas}
    if fechadas:
        for p in fechadas:
            remover_parada(rascunho_id, p["service_id"])
        paradas = [p for p in paradas if p["service_id"] not in fechados]
        logger.info(f"Rascunho {rascunho_id}: {len(fechadas)} parada(s) de pedido fechado no nucleo sairam antes "
                    f"do envio: " + ", ".join(f"{p['codigo']} ({fechados[p['service_id']]})" for p in fechadas))
    if not paradas and fechadas:
        mensagem = ("Nada enviado: " + "; ".join(
            f"{p['codigo']} {_FECHADO_NO_NUCLEO[fechados[p['service_id']]]}" for p in fechadas)
            + (f"; {len(nao_prontas)} em espera na Stokki voltaram ao pool" if nao_prontas else "") + ".")
        marcar_erro_envio(rascunho_id, mensagem)
        return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}
    if not paradas:
        mensagem = (f"Todas as paradas estao em espera na Stokki ({len(nao_prontas)}) -- nada enviado; "
                    f"os pedidos voltaram ao pool.")
        marcar_erro_envio(rascunho_id, mensagem)
        return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}

    # Pool direto da Stokki (planejamento.fonte_pool = stokki): parada de id negativo ainda nao tem
    # servico na Vuupt; ele nasce AGORA. Quem e RECUSADO (regra ou erro permanente da Vuupt) sai do rascunho
    # (volta ao pool) e vai em codigos_sem_servico com o motivo; quem fica no rascunho por falha tecnica ou
    # trava ocupada vai em codigos_pendentes_tecnico. As outras ja estao no id real (adotar_servico
    # reescreveu o rascunho), por isso recarrega.
    saiu["codigos_sem_servico"] = {}
    saiu["codigos_pendentes_tecnico"] = {}
    if any(nucleo_pool.eh_sem_servico(p["service_id"]) for p in paradas):
        from nucleo.materializar import EnvioInterrompido

        def _pulso():
            # heartbeat: o envio longo (429, dezenas de pedidos) nao perde a trava pro 2o clique
            if marca is not None and not _renovar_envio(rascunho_id, marca):
                raise EnvioInterrompido(_MSG_ENVIO_ASSUMIDO)
        try:
            saiu["codigos_sem_servico"], ocupados, transitorios = _materializar_paradas(
                rascunho_id, paradas, token, config, pulso=_pulso)
            saiu["codigos_pendentes_tecnico"] = {**transitorios, **ocupados}
        except EnvioInterrompido as e:
            # outro envio e dono agora: nao mexe em status nem paradas (quem materializou ja esta no id real)
            logger.warning(f"Rascunho {rascunho_id}: {e}")
            return {"rascunho_id": rascunho_id, "ok": False, "erro": str(e), **saiu}
        if ocupados or transitorios:
            # outro envio (clique duplo, incremento) esta criando o servico desses pedidos, ou a Vuupt
            # falhou (rede, 429, 5xx): a rota nao sai agora (nunca parcial) e essas paradas ficam; o
            # reenvio ja encontra o id real de quem materializou
            partes = []
            if transitorios:
                partes.append("falha tecnica ao criar servico na Vuupt ("
                              + "; ".join(f"{c}: {m}" for c, m in transitorios.items()) + "): tente de novo")
            if ocupados:
                partes.append(f"pedido(s) em materializacao por outro envio, tente de novo em instantes: "
                              f"{', '.join(ocupados)}")
            removidos = saiu["codigos_sem_servico"]
            if removidos:
                # o texto fica fiel: recusa no mesmo envio tirou parada do rascunho
                fim = (f" -- nada enviado; {len(removidos)} parada(s) recusada(s) saiu(ram) do rascunho e "
                       f"voltou(aram) ao pool ({'; '.join(f'{c}: {m}' for c, m in removidos.items())}); "
                       + ("as com falha tecnica e as em materializacao por outro envio ficaram no rascunho."
                          if transitorios and ocupados else
                          "as com falha tecnica ficaram no rascunho." if transitorios else
                          "as em materializacao por outro envio ficaram no rascunho."))
            else:
                fim = " -- nada enviado, nenhuma parada descartada."
            mensagem = " | ".join(partes) + fim
            marcar_erro_envio(rascunho_id, mensagem)
            return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}
        rascunho = buscar_rascunho(rascunho_id)
        paradas = rascunho["paradas"]
        if not paradas:
            motivos = "; ".join(f"{c}: {m}" for c, m in saiu["codigos_sem_servico"].items())
            mensagem = f"Nenhuma parada ganhou servico na Vuupt -- nada enviado; os pedidos voltaram ao pool. {motivos}"
            marcar_erro_envio(rascunho_id, mensagem)
            return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}

    sublote = [{"id": p["service_id"], "code": p["codigo"]} for p in paradas]
    if any(nucleo_pool.eh_sem_servico(s["id"]) for s in sublote):   # defesa: rota nunca vai com id sintetico
        mensagem = "Parada sem servico na Vuupt ainda no rascunho -- nada enviado (id sintetico nao vai pra rota)."
        marcar_erro_envio(rascunho_id, mensagem)
        return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}

    # Reconfere logo antes de criar a rota: ainda dono da trava (heartbeat) e rascunho ainda pendente
    # (outro envio pode ter terminado/descartado). Parar aqui nao mexe em status nem paradas.
    perdido = _envio_perdido(rascunho_id, marca)
    if perdido:
        logger.warning(f"Rascunho {rascunho_id}: {perdido}")
        return {"rascunho_id": rascunho_id, "ok": False, "erro": perdido, **saiu}

    try:
        rota, sublote_criado, codigos_removidos = criar_rota_removendo_conflitos(
            token, rascunho["nome"], rascunho["start_at"], sublote,
            start_location_base_id=rascunho["start_location_base_id"],
            end_location_base_id=rascunho["end_location_base_id"],
            agent_id=rascunho["agent_id"], vehicle_id=rascunho["vehicle_id"],
        )
    except Exception as e:
        marcar_erro_envio(rascunho_id, str(e))
        return {"rascunho_id": rascunho_id, "ok": False, "erro": str(e), **saiu}

    if rota is None:
        mensagem = f"Todos os {len(sublote)} pedido(s) já estavam em outra rota -- nenhum enviado."
        if not marcar_erro_envio(rascunho_id, mensagem):
            # outro envio deste rascunho terminou antes (ENVIADO): os pedidos estao na rota DELE
            mensagem = f"Rascunho ja esta {_status_rascunho(rascunho_id)} (outro envio terminou antes): nada alterado."
        return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}

    status = _status_rascunho(rascunho_id)
    if status not in (STATUS_RASCUNHO, STATUS_ERRO_ENVIO):
        # so com envio concorrente (o heartbeat evita): nao tira parada nem sobrescreve a rota do outro
        mensagem = (f"Rota {rota['id']} criada na Vuupt, mas o rascunho ja esta {status} por outro envio: "
                    f"conferir e cancelar a rota {rota['id']} na Vuupt se estiver duplicada.")
        logger.error(f"Rascunho {rascunho_id}: {mensagem}")
        return {"rascunho_id": rascunho_id, "ok": False, "erro": mensagem, **saiu}

    # pelo id: o codigo da parada tem '#' e o de codigos_removidos nao, entao a comparacao
    # por codigo nunca casava e a parada recusada ficava no rascunho ENVIADO (07/12)
    ids_criados = {s["id"] for s in sublote_criado}
    for s in sublote:
        if s["id"] not in ids_criados:
            remover_parada(rascunho_id, s["id"])

    for s in sublote_criado:
        marcar_alocado(s["id"], rota["id"])

    marcar_enviado(rascunho_id, rota["id"])
    # O pool lido do núcleo (nucleo/pool.py) precisa ver esses pedidos
    # como EM_ROTA já -- senão, quando o lote ativo trocar, eles voltariam
    # a aparecer no pool por até 15 min (Hugo, 24/09). Gravação local, sem
    # ir na Vuupt (a rota e o route_id já são conhecidos), e DEPOIS de
    # marcar_enviado: nada entre a rota existir na Vuupt e o rascunho
    # ficar ENVIADO (um restart ali reenviaria a rota). Best-effort.
    try:
        from nucleo.pedidos import marcar_em_rota_por_service_ids
        marcar_em_rota_por_service_ids([s["id"] for s in sublote_criado], rota["id"])
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Pedidos do rascunho {rascunho_id} não marcados EM_ROTA no núcleo: {e}")
    # Motorista virtual LALAMOVE: a corrida NÃO é mais criada aqui
    # (Hugo, 30/08) -- o envio só cria a rota na VUUPT; a corrida (paga)
    # sai pelo botão "Lançar na Lalamove" do card (lancar_lalamove).

    # Documentação da rota preparada em segundo plano (Hugo, 09/09):
    # romaneio com NFs/boletos já fica pronto na pasta da data, sem
    # aparecer em tela. agendar() nunca levanta -- a rota já existe na
    # VUUPT e nada daqui pode desfazer isso.
    from documentacao_rota import agendar as _agendar_documentacao
    _agendar_documentacao(rota["id"], rascunho["data_alvo"], motivo=f"rota enviada ({rascunho['nome']})")
    # plano 1.2: o que saiu na rota vira `rota_enviada` no freshhub (sombra)
    ids_enviados = {s["id"] for s in sublote_criado}
    _avisar_freshhub("rota_enviada", lambda: eventos_freshhub.rota_enviada(
        config, [p for p in paradas if p["service_id"] in ids_enviados], vuupt_route_id=rota["id"],
        rascunho_id=rascunho_id, rota_nome=rascunho["nome"]))
    return {"rascunho_id": rascunho_id, "ok": True, "vuupt_route_id": rota["id"],
            "codigos_removidos": codigos_removidos, **saiu}


def lancar_lalamove(rascunho_id: int, token: str) -> dict:
    """Botão "Lançar na Lalamove" do card (Hugo, 30/08): separado do
    "Confirmar e enviar" -- a rota do motorista virtual LALAMOVE vira
    rota na VUUPT no envio e a corrida (paga) só é criada aqui, com o
    veículo/opcionais escolhidos no card. Idempotente via
    criar_pedido_para_rascunho (pedido já criado volta ja_existia).

    Retorna {"rascunho_id", "ok", "order_id"?, "preco"?, "erro"?}.
    """
    from lalamove_erros import formatar as formatar_erro_lalamove
    from lalamove_integracao import criar_pedido_para_rascunho, rascunho_e_lalamove

    rascunho = buscar_rascunho(rascunho_id)
    if not rascunho:
        return {"rascunho_id": rascunho_id, "ok": False, "erro": formatar_erro_lalamove("Rascunho não encontrado.")}
    if rascunho["status"] != STATUS_ENVIADO:
        return {"rascunho_id": rascunho_id, "ok": False,
                "erro": formatar_erro_lalamove(f"Rota ainda não enviada à VUUPT (status={rascunho['status']}) -- confirme o envio antes de lançar na Lalamove.")}
    if not rascunho_e_lalamove(rascunho):
        return {"rascunho_id": rascunho_id, "ok": False,
                "erro": formatar_erro_lalamove("Rota não está com o motorista virtual LALAMOVE.")}

    try:
        resultado = criar_pedido_para_rascunho(rascunho_id, token)
    except Exception as e:
        erro = formatar_erro_lalamove(e)
        logger.warning(f"Lançamento Lalamove do rascunho {rascunho_id} falhou: {erro}")
        gravar_lalamove(rascunho_id, erro=erro)
        return {"rascunho_id": rascunho_id, "ok": False, "erro": erro}
    return {"rascunho_id": rascunho_id, **resultado}


def definir_lalamove_veiculo(rascunho_id: int, codigo: str | None,
                             special_requests: list | None = None):
    """Seletor de veículo + opcionais Lalamove no card (Hugo, 29-30/08)
    -- só faz sentido antes de "Lançar na Lalamove"; depois o pedido já
    foi cotado.
    special_requests=None mantém os opcionais como estão; lista (mesmo
    vazia) substitui."""
    conn = _conectar()
    try:
        row = conn.execute("SELECT status, lalamove_order_id FROM rascunhos_rota WHERE id = ?",
                           (rascunho_id,)).fetchone()
        if not row:
            raise ValueError("Rascunho não encontrado.")
        # A trava é a corrida existir, não o envio à VUUPT: o card deixa
        # editar veículo/opcionais até "Lançar na Lalamove" (Hugo, 30/08).
        if row["lalamove_order_id"]:
            raise ValueError("Corrida já lançada na Lalamove -- o veículo não pode mais ser trocado.")
        conn.execute("UPDATE rascunhos_rota SET lalamove_veiculo = ? WHERE id = ?",
                     ((codigo or "").strip().upper() or None, rascunho_id))
        if special_requests is not None:
            lista = sorted({str(s).strip().upper() for s in special_requests if str(s).strip()})
            conn.execute("UPDATE rascunhos_rota SET lalamove_special_requests = ? WHERE id = ?",
                         (json.dumps(lista) if lista else None, rascunho_id))
        _tocar(conn, rascunho_id)
        conn.commit()
    finally:
        conn.close()


def definir_lalamove_horario(rascunho_id: int, horario: str | None) -> str | None:
    """Horário de lançamento da corrida Lalamove escolhido no card (Hugo,
    03/09): HH:MM (hora local) do dia da rota (data_alvo). O timer
    nucleo/lancar_lalamove_programados.py lança a corrida IMEDIATA quando
    esse horário chega -- o Hugo não quer usar o agendamento (scheduleAt)
    da própria Lalamove. None/'' limpa a programação. Reprogramar zera as
    tentativas e o erro anterior. Devolve o valor gravado
    ('YYYY-MM-DD HH:MM' ou None)."""
    horario = (horario or "").strip()
    if horario and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", horario):
        raise ValueError("Horário inválido -- use HH:MM.")
    conn = _conectar()
    try:
        row = conn.execute("SELECT data_alvo, lalamove_order_id FROM rascunhos_rota WHERE id = ?",
                           (rascunho_id,)).fetchone()
        if not row:
            raise ValueError("Rascunho não encontrado.")
        if row["lalamove_order_id"]:
            raise ValueError("Corrida já lançada na Lalamove -- o horário não pode mais ser alterado.")
        lancar_em = f"{row['data_alvo']} {horario}" if horario else None
        conn.execute("""
            UPDATE rascunhos_rota
            SET lalamove_lancar_em = ?, lalamove_lancar_tentativas = 0, lalamove_erro = NULL
            WHERE id = ?
        """, (lancar_em, rascunho_id))
        _tocar(conn, rascunho_id)
        conn.commit()
        return lancar_em
    finally:
        conn.close()


def agendar_oferta(rascunho_id: int, horario: str | None, agora: datetime | None = None) -> str | None:
    """Agenda o "Publicar para motoristas" pra HH:MM de hoje ou pra "DD/MM HH:MM" /
    "YYYY-MM-DD HH:MM" (Hugo, 25/11: dia da publicação editável; a data de entrega da rota não muda).
    O timer nucleo/publicar_ofertas_agendadas.py publica quando a hora chega.
    None/'' cancela. Devolve 'YYYY-MM-DD HH:MM' ou None."""
    horario = (horario or "").strip()
    agora = agora or datetime.now()
    quando = None
    if horario:
        m = re.fullmatch(r"(?:(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\s+|(\d{4})-(\d{2})-(\d{2})\s+)?([01]?\d|2[0-3]):([0-5]\d)", horario)
        if not m:
            raise ValueError("Horário inválido -- use HH:MM (hoje) ou DD/MM HH:MM.")
        try:
            if m.group(4):
                dia = date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
            elif m.group(1):
                dia = date(int(m.group(3) or agora.year), int(m.group(2)), int(m.group(1)))
                if not m.group(3) and (agora.date() - dia).days > 180:  # "02/01" digitado em dezembro = ano que vem
                    dia = dia.replace(year=dia.year + 1)
            else:
                dia = agora.date()
        except ValueError:
            raise ValueError("Data inválida -- use DD/MM HH:MM.")
        quando = f"{dia.isoformat()} {int(m.group(7)):02d}:{m.group(8)}"
    if quando and quando <= agora.strftime("%Y-%m-%d %H:%M"):
        raise ValueError(f"{horario} já passou. Use o botão sem horário pra publicar agora.")
    conn = _conectar()
    try:
        row = conn.execute("SELECT status, agent_id, data_alvo FROM rascunhos_rota WHERE id = ?", (rascunho_id,)).fetchone()
        if not row:
            raise ValueError("Rascunho não encontrado.")
        if quando and quando[:10] > row["data_alvo"]:
            raise ValueError(f"A rota é de {row['data_alvo'][8:10]}/{row['data_alvo'][5:7]}: a publicação não pode ser depois da data da entrega.")
        if quando and row["status"] != STATUS_RASCUNHO:
            raise ValueError(f"Rascunho não está em edição (status={row['status']}).")
        if quando and row["agent_id"]:
            raise ValueError("Rascunho já tem motorista definido -- desaloque antes de publicar.")
        if quando and not conn.execute("SELECT 1 FROM rascunhos_parada WHERE rascunho_id = ? LIMIT 1", (rascunho_id,)).fetchone():
            raise ValueError("Rascunho sem paradas -- nada pra publicar.")
        conn.execute("UPDATE rascunhos_rota SET oferta_agendada_em = ?, oferta_agendada_erro = NULL WHERE id = ?",
                     (quando, rascunho_id))
        _tocar(conn, rascunho_id)
        conn.commit()
        return quando
    finally:
        conn.close()


def listar_ofertas_agendadas_vencidas(ate: str | None = None) -> list[dict]:
    """Rascunhos em edição cujo horário agendado de publicação já chegou ('YYYY-MM-DD HH:MM', local)."""
    ate = ate or datetime.now().strftime("%Y-%m-%d %H:%M")
    conn = _conectar()
    try:
        rows = conn.execute("""
            SELECT * FROM rascunhos_rota
            WHERE status = ? AND oferta_agendada_em IS NOT NULL AND oferta_agendada_em <= ?
            ORDER BY oferta_agendada_em, id
        """, (STATUS_RASCUNHO, ate)).fetchall()
        return [_montar_rascunho(conn, r) for r in rows]
    finally:
        conn.close()


def baixar_agendamento_oferta(rascunho_id: int, erro: str | None = None) -> None:
    """Fecha o agendamento (publicou ou falhou). `erro` fica visível no card."""
    conn = _conectar()
    try:
        conn.execute("UPDATE rascunhos_rota SET oferta_agendada_em = NULL, oferta_agendada_erro = ? WHERE id = ?",
                     (erro, rascunho_id))
        conn.commit()
    finally:
        conn.close()


def listar_rascunhos_lalamove_programados(ate: str | None = None, max_tentativas: int = 3) -> list[dict]:
    """Rascunhos ENVIADOS, ainda sem corrida, cujo horário de lançamento
    Lalamove já chegou (lalamove_lancar_em <= `ate`, 'YYYY-MM-DD HH:MM'
    local; padrão = agora) e que ainda não esgotaram as tentativas --
    pro timer nucleo/lancar_lalamove_programados.py."""
    ate = ate or datetime.now().strftime("%Y-%m-%d %H:%M")
    conn = _conectar()
    try:
        rows = conn.execute("""
            SELECT * FROM rascunhos_rota
            WHERE status = ?
              AND COALESCE(lalamove_order_id, '') = ''
              AND lalamove_lancar_em IS NOT NULL AND lalamove_lancar_em <= ?
              AND COALESCE(lalamove_lancar_tentativas, 0) < ?
            ORDER BY lalamove_lancar_em, id
        """, (STATUS_ENVIADO, ate, max_tentativas)).fetchall()
        return [_montar_rascunho(conn, r) for r in rows]
    finally:
        conn.close()


def gravar_lalamove(rascunho_id: int, **campos):
    """Atualiza as colunas lalamove_* do rascunho (só as passadas).
    Ex.: gravar_lalamove(id, order_id='...', status='ASSIGNING_DRIVER')."""
    permitidas = {"order_id", "quotation_id", "status", "share_link", "preco", "erro", "veiculo",
                  "lancar_em", "lancar_tentativas"}
    sets, valores = [], []
    for chave, valor in campos.items():
        if chave not in permitidas:
            raise ValueError(f"Campo lalamove desconhecido: {chave}")
        sets.append(f"lalamove_{chave} = ?")
        valores.append(None if valor is None else str(valor))
    if not sets:
        return
    sets.append("lalamove_atualizado_em = datetime('now','localtime')")
    valores.append(rascunho_id)
    conn = _conectar()
    try:
        conn.execute(f"UPDATE rascunhos_rota SET {', '.join(sets)} WHERE id = ?", valores)
        conn.commit()
    finally:
        conn.close()


def listar_rascunhos_lalamove_abertos() -> list[dict]:
    """Rascunhos ENVIADOS com pedido Lalamove ainda não em status final
    (pra sincronizar_lalamove.py acompanhar)."""
    conn = _conectar()
    try:
        rows = conn.execute("""
            SELECT * FROM rascunhos_rota
            WHERE status = ? AND lalamove_order_id IS NOT NULL AND lalamove_order_id != ''
              AND COALESCE(lalamove_status, '') NOT IN ('COMPLETED', 'CANCELED', 'REJECTED', 'EXPIRED')
            ORDER BY data_alvo, id
        """, (STATUS_ENVIADO,)).fetchall()
        return [_montar_rascunho(conn, r) for r in rows]
    finally:
        conn.close()


# Espelho de roteirizacao/incrementar_rotas.py::STATUS_ROTA_HOJE_LIBERADOS
# (status que indicam que o motorista ainda não começou a rodar) --
# importar aquele módulo aqui puxaria o pipeline inteiro (selecao_modelo,
# alocacao_motoristas...) só pra ler uma constante.
STATUS_ROTA_NAO_INICIADA = {"not_started", "assigned", "accepted", "not_assigned", "scheduled"}


def _rota_do_corpo(dados_rota) -> dict:
    """Extrai o dict da rota do corpo de GET /routes/{id} -- lida com
    qualquer um dos envelopes já vistos na API da VUUPT ({"route": {...}},
    {"data": {...}}, ou o objeto sem envelope nenhum) em vez de travar
    num formato só: buscar_rota() nunca tinha sido exercitada contra uma
    resposta real antes deste botão, então o formato exato não estava
    confirmado."""
    if not isinstance(dados_rota, dict):
        return {}
    for chave in ("route", "data"):
        valor = dados_rota.get(chave)
        if isinstance(valor, dict):
            return valor
    return dados_rota


def cancelar_rota_enviada(rascunho_id: int, token: str) -> dict:
    """
    Cancela de verdade na VUUPT uma rota já enviada (rascunho status ==
    ENVIADO) -- botão "Cancelar rota" da tela de planejamento (Hugo,
    14/08). Só é permitido se o status ATUAL da rota, buscado AO VIVO
    contra a API (não o que está gravado localmente, que nunca é
    atualizado depois do envio), ainda indica que o motorista não
    começou a rodar -- ver STATUS_ROTA_NAO_INICIADA. Rota já em
    deslocamento (ou em qualquer status não reconhecido) é recusada.

    services_action="unassign" (mesma convenção de reprocessar_rotas.py):
    os pedidos da rota voltam pra not_assigned na VUUPT. O rascunho
    local passa por reverter_para_rascunho -- volta a ser RASCUNHO
    editável, com as mesmas paradas/motorista, em vez de descartado
    (Hugo, 18/08: cancelar é "desfazer o envio", não "jogar fora a
    rota").

    Retorna {"rascunho_id", "ok", "erro"?}.
    """
    from rotas_client import buscar_rota, cancelar_rota

    rascunho = buscar_rascunho(rascunho_id)
    if not rascunho:
        return {"rascunho_id": rascunho_id, "ok": False, "erro": "Rascunho não encontrado."}
    if rascunho["status"] != STATUS_ENVIADO or not rascunho["vuupt_route_id"]:
        return {"rascunho_id": rascunho_id, "ok": False,
                "erro": f"Rascunho não está enviado à VUUPT (status={rascunho['status']})."}

    route_id = rascunho["vuupt_route_id"]
    try:
        dados_rota = buscar_rota(token, route_id)
    except Exception as e:
        resposta = getattr(e, "response", None)
        if resposta is not None and resposta.status_code == 404:
            # rota não existe mais na VUUPT (excluída de vez, não só
            # cancelada) -- mesmo tratamento de "já cancelada por outra
            # via" abaixo: nada pra cancelar lá, só sincroniza o local.
            reverter_para_rascunho(rascunho_id)
            return {"rascunho_id": rascunho_id, "ok": True}
        return {"rascunho_id": rascunho_id, "ok": False,
                "erro": f"Falha ao consultar a rota #{route_id} na VUUPT: {e}"}

    status_atual = _rota_do_corpo(dados_rota).get("status")
    if status_atual == "canceled":
        # já cancelada na VUUPT por outra via -- só sincroniza o local
        reverter_para_rascunho(rascunho_id)
        return {"rascunho_id": rascunho_id, "ok": True}
    if status_atual not in STATUS_ROTA_NAO_INICIADA:
        return {"rascunho_id": rascunho_id, "ok": False,
                "erro": f"Rota #{route_id} não pode ser cancelada por aqui (status atual na VUUPT: "
                        f"'{status_atual}') -- só rotas que ainda não iniciaram deslocamento."}

    try:
        cancelar_rota(token, route_id, services_action="unassign")
    except Exception as e:
        return {"rascunho_id": rascunho_id, "ok": False, "erro": str(e)}

    reverter_para_rascunho(rascunho_id)
    return {"rascunho_id": rascunho_id, "ok": True}


def preparar_cancelamento_de_parada(rascunho_id: int, service_id: int, token: str) -> dict:
    """
    Passo prévio ao cancelamento de verdade de um pedido (VuuptClient.
    cancelar_servico, chamado por quem invoca esta função -- ver
    planejamento_rotas.cancelar_pedido) quando ele está numa rota JÁ
    ENVIADA -- botão "Cancelar pedido" da tela de planejamento (Hugo,
    15/08), estendendo cancelar_rota_enviada pra cancelar 1 PARADA em
    vez da rota inteira.

    Por quê: a rota de verdade na VUUPT (api.vuupt.com/routes) ainda
    referencia o service_id mesmo depois de cancelado via DELETE
    /services/{id} (domínio separado, app.vuupt.com) -- sem tirar a
    referência antes, a rota fica com uma parada fantasma. Desde 10/11
    (editar rota enviada) a trava é a de edicao_rota.tirar_pedido: o
    PEDIDO, checado AO VIVO, não pode ter começado (on_route/arrived/
    done); a rota pode já estar rodando. Pedido cancelado não vira
    Retornando (sai da operação).

      - Pedido é a ÚLTIMA parada da rota e nada começou: cancela a ROTA
        INTEIRA (services_action="unassign") e descarta o rascunho local.
      - Senão: tira só esse serviço (DELETE /routes/{id}/services/{sid})
        -- a rota segue ENVIADA com 1 parada a menos -- e remove a
        parada do rascunho local (remover_parada).

    Se o rascunho não estiver ENVIADO (ainda em RASCUNHO, ERRO_ENVIO ou
    já DESCARTADO), não faz nada -- quem chama já sabe que cancelar o
    serviço sozinho (+ remover_parada, se for o caso) resolve.

    Retorna {"ok": True} ou {"ok": False, "erro": "..."}.
    """
    rascunho = buscar_rascunho(rascunho_id)
    if not rascunho:
        return {"ok": False, "erro": f"Rascunho {rascunho_id} não encontrado."}
    if rascunho["status"] != STATUS_ENVIADO:
        return {"ok": True}

    from rotas_client import buscar_rota

    route_id = rascunho["vuupt_route_id"]
    try:
        dados_rota = buscar_rota(token, route_id)
    except Exception as e:
        resposta = getattr(e, "response", None)
        if resposta is not None and resposta.status_code == 404:
            # rota não existe mais na VUUPT -- nada pra tirar de lá,
            # só sincroniza o local (mesmo tratamento de cancelar_rota_enviada)
            descartar_rascunho(rascunho_id, permitir_enviado=True)
            return {"ok": True}
        return {"ok": False, "erro": f"Falha ao consultar a rota #{route_id} na VUUPT: {e}"}

    status_atual = _rota_do_corpo(dados_rota).get("status")
    if status_atual == "canceled":
        descartar_rascunho(rascunho_id, permitir_enviado=True)
        return {"ok": True}

    # Editar rota enviada (10/11): a trava deixou de ser "rota nao iniciada" -- pedido
    # nao comecado sai mesmo com a rota rodando (status ao vivo, DELETE do servico).
    # Pedido cancelado sai da operacao: nao vira Retornando.
    import edicao_rota
    resultado = edicao_rota.tirar_pedido(token, route_id, service_id)
    if not resultado["ok"] and resultado.get("fora_da_rota"):
        # o pedido ja saiu da rota por outra tela: so atualiza o card e segue pro cancelamento
        # (o PUT /cancel recusa servico comecado/entregue, e esse erro chega na tela)
        remover_parada(rascunho_id, service_id)
        return {"ok": True}
    if not resultado["ok"]:
        return {"ok": False, "erro": resultado["erro"]}
    _avisar_push(route_id, "rota_cancelada" if resultado["rota_cancelada"] else "pedido_saiu")
    if resultado["rota_cancelada"]:
        descartar_rascunho(rascunho_id, permitir_enviado=True)
        return {"ok": True}

    local = next((p for p in rascunho["paradas"] if p["service_id"] == service_id), None)
    remover_parada(rascunho_id, service_id)
    # rota_iniciada: se o cancelamento que vem depois falhar, quem chama marca Retornando
    # (retornando_se_cancelamento_falhou) -- o pedido saiu da rota mas segue no carro
    return {"ok": True, "rota_iniciada": resultado["rota_iniciada"], "vuupt_route_id": route_id,
            "codigo": (local or {}).get("codigo") or (resultado.get("servico") or {}).get("code") or "",
            "agent_id": rascunho["agent_id"], "motorista_nome": rascunho["motorista_nome"]}


# ---------------------------------------------------------------------------
# Editar rota ja enviada pela tela Planejamento (Hugo, 10/11; spec
# docs/superpowers/specs/2026-11-10-editar-rota-enviada-design.md). A regra de
# quem pode sair / se a rota comecou mora em roteirizacao/edicao_rota.py (le a
# rota ao vivo); aqui ficam as travas da tela e os efeitos locais depois do ok.
# ---------------------------------------------------------------------------

def _recusar_se_lalamove_com_corrida(rascunho: dict) -> None:
    """Rota da Lalamove com corrida lancada: o carro e o da corrida (paga), nao se edita."""
    if rascunho.get("lalamove_order_id"):
        raise ValueError("Rota da Lalamove com corrida lançada: não dá pra editar por aqui.")


def _rascunho_enviado(rascunho_id: int) -> dict:
    rascunho = buscar_rascunho(rascunho_id)
    if not rascunho:
        raise ValueError(f"Rascunho {rascunho_id} não encontrado.")
    if rascunho["status"] != STATUS_ENVIADO or not rascunho["vuupt_route_id"]:
        raise ValueError(f"Rota não está enviada à Vuupt (status={rascunho['status']}).")
    _recusar_se_lalamove_com_corrida(rascunho)
    return rascunho


def rascunho_por_vuupt_route_id(vuupt_route_id: int) -> dict | None:
    """Rascunho ENVIADO (com paradas) da rota da Vuupt, ou None."""
    conn = _conectar()
    try:
        row = conn.execute(
            "SELECT * FROM rascunhos_rota WHERE vuupt_route_id = ? AND status = ? ORDER BY id DESC LIMIT 1",
            (vuupt_route_id, STATUS_ENVIADO),
        ).fetchone()
        return _montar_rascunho(conn, row) if row else None
    finally:
        conn.close()


def adicionar_em_rota_enviada(rascunho_id: int, parada: dict, token: str, usuario: str) -> dict:
    """Inclui um pedido do pool numa rota ja enviada (inclusive iniciada), no fim da rota.
    Mesmas travas do envio: Retornando e pedido em espera na Stokki nao entram. So grava
    local depois do ok da Vuupt; recusa vira ValueError."""
    import edicao_rota
    from fingerprint_rotas import marcar_alocado

    rascunho = _rascunho_enviado(rascunho_id)
    service_id = parada["service_id"]
    _recusar_se_retornando([service_id])
    _recusar_se_ja_em_rota([parada])
    trava_classificacao.recusar([parada], _carregar_config, DB_PATH)
    retrato, _ = prontidao_stokki.carregar_retrato_stokki()
    situacao = prontidao_stokki.situacao_nao_pronta(parada.get("codigo"), retrato,
                                                    prontidao_stokki.STATUS_STOKKI_BARRA_ROTA)
    if situacao:
        raise ValueError(f"Pedido {parada.get('codigo')} está {situacao} na Stokki: "
                         f"só entra em rota depois de liberado.")

    route_id = rascunho["vuupt_route_id"]
    try:
        rota = edicao_rota.ler_rota(token, route_id)
    except edicao_rota.ErroEdicao as e:
        raise ValueError(str(e))
    if rota["status"] in edicao_rota.STATUS_ROTA_ENCERRADA:
        raise ValueError(f"Rota #{route_id} já foi encerrada — não dá pra incluir pedido.")

    from vuupt_client import VuuptClient
    if nucleo_pool.eh_sem_servico(service_id):
        # pool direto da Stokki: o servico na Vuupt nasce agora (mesma materializacao do envio)
        from nucleo import banco as nucleo_banco
        from nucleo.materializar import materializar_servicos
        conn = nucleo_banco.conectar(DB_PATH)
        try:
            res = materializar_servicos([{"id": service_id, "code": parada.get("codigo")}],
                                        VuuptClient(token), _carregar_config(), conn)
        finally:
            conn.close()
        real = next(iter(res.ok.values()), None)   # lote de 1 item: nao depende do codigo da parada
        if not real:
            motivo = next(iter(res.falhas.values()), "servico nao criado na Vuupt")
            raise ValueError(f"Pedido {parada.get('codigo')} não entrou na rota: {motivo}")
        service_id = real
        parada = dict(parada, service_id=real)

    # pedido AO VIVO: o pool pode estar velho e a Vuupt nao recusa sempre um pedido que ja
    # esta em outra rota -- so entra quem esta sem rota (not_assigned e sem route_id)
    servico = VuuptClient(token).buscar_servico_por_id(service_id)
    if not servico:
        raise ValueError(f"Não deu pra conferir o pedido {parada.get('codigo')} na Vuupt agora. Tente de novo.")
    if servico.get("status") != "not_assigned" or servico.get("route_id"):
        raise ValueError(f"Pedido {parada.get('codigo')} não está livre na Vuupt "
                         f"(status {servico.get('status')}, rota {servico.get('route_id') or '-'}): "
                         f"atualize o pool antes de incluir.")

    resultado = edicao_rota.adicionar_pedidos(token, route_id, [service_id], position="end")
    if not resultado["ok"]:
        raise ValueError(resultado["erro"])
    if resultado["falharam"]:  # qualquer recusa (mesmo item sem id) conta
        raise ValueError(f"A Vuupt recusou incluir o pedido {parada.get('codigo')} na rota #{route_id} "
                         f"(já está em outra rota ou o status não permite).")
    _avisar_push(route_id, "pedido_entrou")

    conn = _conectar()
    try:
        ordem = conn.execute(
            "SELECT COALESCE(MAX(ordem), -1) + 1 AS prox FROM rascunhos_parada WHERE rascunho_id = ?",
            (rascunho_id,),
        ).fetchone()["prox"]
        _inserir_parada(conn, rascunho_id, ordem, parada)
        _tocar(conn, rascunho_id)
        _recalcular_km_silencioso(conn, rascunho_id)
        conn.commit()
    finally:
        conn.close()
    logger.info(f"Rota {route_id} (rascunho {rascunho_id}): pedido {parada.get('codigo')} incluido por {usuario}")

    # mesmos efeitos do envio, so pra essa parada (best-effort: o pedido ja esta na rota)
    try:
        marcar_alocado(service_id, route_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Pedido {service_id} nao marcado como alocado na rota {route_id}: {e}")
    try:
        from nucleo.pedidos import marcar_em_rota_por_service_ids
        marcar_em_rota_por_service_ids([service_id], route_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Pedido {service_id} nao marcado EM_ROTA no nucleo: {e}")
    try:
        from documentacao_rota import agendar as _agendar_documentacao
        _agendar_documentacao(route_id, rascunho["data_alvo"], motivo="pedido incluido na rota")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Romaneio da rota {route_id} nao reagendado apos incluir o pedido {service_id}: {e}")
    _avisar_freshhub("rota_enviada", lambda: eventos_freshhub.rota_enviada(
        _carregar_config(), [parada], vuupt_route_id=route_id, rascunho_id=rascunho_id,
        rota_nome=rascunho["nome"]))
    return {"ok": True, "rascunho_id": rascunho_id, "vuupt_route_id": route_id, "service_id": service_id}


def reordenar_rota_enviada(rascunho_id: int, ordem_service_ids: list[int], token: str, usuario: str) -> dict:
    """Muda a ordem das paradas de uma rota ja enviada, inclusive iniciada (Hugo, 09/12).
    Pedido que o motorista ja iniciou ou finalizou (Vuupt ao vivo ou app proprio) fica na
    posicao em que esta. A ordem que vale e a do nucleo (o app do motorista le de la): grava
    nucleo e card; a Vuupt so acompanha em rota nao iniciada e a recusa dela nao desfaz nada
    (vira `aviso`, porque o romaneio sai na ordem da Vuupt). Recusa da regra = ValueError."""
    import edicao_rota
    from nucleo import banco as nucleo_banco
    from nucleo.rotas import reordenar_paradas_por_vuupt_route_id

    rascunho = _rascunho_enviado(rascunho_id)
    route_id = rascunho["vuupt_route_id"]
    nova = [int(sid) for sid in ordem_service_ids]
    anterior = [p["service_id"] for p in rascunho["paradas"]]
    conferencia = edicao_rota.conferir_reordenacao(
        token, route_id, nova, anterior, travados_extra=espelho_rota_enviada(route_id)["comecadas_app"])
    if not conferencia["ok"]:
        raise ValueError(conferencia["erro"])

    try:
        conn = nucleo_banco.conectar(DB_PATH)
        try:
            no_nucleo = reordenar_paradas_por_vuupt_route_id(route_id, nova, conn)
        finally:
            conn.close()
    except sqlite3.Error as e:
        raise ValueError(f"Não deu pra gravar a ordem nova no sistema dos motoristas: {e}")
    if not no_nucleo:
        raise ValueError("A rota ainda não chegou ao sistema dos motoristas. Tente de novo em 1 minuto.")
    reordenar_paradas(rascunho_id, nova)
    logger.info(f"Rota {route_id} (rascunho {rascunho_id}): ordem das paradas alterada por {usuario}")
    if nova != anterior:
        _avisar_push(route_id, "ordem")

    retorno = {"ok": True, "rascunho_id": rascunho_id, "vuupt_route_id": route_id}
    if not conferencia["mandar_vuupt"]:
        return retorno
    envio = edicao_rota.mandar_ordem(token, route_id, nova)
    if not envio["ok"]:
        logger.warning(f"Rota {route_id}: ordem nova gravada no nucleo, mas a Vuupt recusou: {envio['erro']}")
        retorno["aviso"] = ("Ordem atualizada no app do motorista, mas a Vuupt não aceitou a ordem nova: "
                            "o romaneio em PDF pode sair na ordem antiga.")
        return retorno
    try:
        from documentacao_rota import agendar as _agendar_documentacao
        _agendar_documentacao(route_id, rascunho["data_alvo"], motivo="ordem da rota alterada")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Romaneio da rota {route_id} nao reagendado apos mudar a ordem: {e}")
    return retorno


def _marcar_retornando_com_retry(*, service_id: int, codigo: str, vuupt_route_id: int, agent_id,
                                 motorista_nome, motivo: str, observacao: str, usuario: str) -> bool:
    """Grava o Retornando (pedido no carro). Sem ele o pedido fica roteavel no pool: 1 nova
    tentativa e, se falhar de novo, erro no log (quem chama avisa quem clicou). Nunca levanta."""
    import pedidos_retornando

    for tentativa in (1, 2):
        try:
            conn = pedidos_retornando.conectar(DB_PATH)
            try:
                pedidos_retornando.marcar(conn, service_id=service_id, codigo=codigo,
                                          vuupt_route_id=vuupt_route_id, agent_id=agent_id,
                                          motorista_nome=motorista_nome, motivo=motivo,
                                          observacao=observacao, usuario=usuario)
            finally:
                conn.close()
            return True
        except Exception as e:  # noqa: BLE001
            if tentativa == 1:
                logger.warning(f"Retornando do pedido {codigo} (rota {vuupt_route_id}) falhou, "
                               f"tentando de novo: {e}")
            else:
                logger.error(f"Retornando do pedido {codigo} (rota {vuupt_route_id}) NAO gravado "
                             f"apos 2 tentativas: {e}")
    return False


def _aviso_retornando_nao_gravado(codigo: str, motorista_nome) -> str:
    return (f"ATENÇÃO: {codigo} está no carro de {motorista_nome or 'motorista'} mas NÃO ficou "
            f"como Retornando. Não coloque em rota até receber em /retornos e avise o time.")


def retornando_se_cancelamento_falhou(preparo: dict, service_id: int, erro: str, usuario: str) -> str | None:
    """preparar_cancelamento_de_parada ja tirou o pedido de rota INICIADA, mas o cancelamento
    do servico falhou: o pedido segue vivo e esta no carro -- vira Retornando (mesmo retry e
    aviso da remocao). Devolve o texto pra quem clicou, ou None se nao havia o que marcar."""
    if not preparo.get("rota_iniciada"):
        return None
    codigo = preparo.get("codigo") or str(service_id)
    if _marcar_retornando_com_retry(
            service_id=service_id, codigo=codigo, vuupt_route_id=preparo["vuupt_route_id"],
            agent_id=preparo.get("agent_id"), motorista_nome=preparo.get("motorista_nome"),
            motivo="Cancelamento falhou na Vuupt", observacao=(erro or "")[:300], usuario=usuario):
        return (f"{codigo} saiu da rota mas o cancelamento falhou: ficou como Retornando "
                f"(está no carro); receba em /retornos.")
    return _aviso_retornando_nao_gravado(codigo, preparo.get("motorista_nome"))


def _avisar_push(route_id, tipo: str, agent_id=None) -> None:
    """Push "sua rota mudou" ao motorista (agrupado em 30 s; nunca levanta, atras da chave)."""
    try:
        from nucleo import push_motorista
        push_motorista.avisar(route_id, tipo, agent_id=agent_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Rota {route_id}: push {tipo} nao agendado: {e}")


def aplicar_efeitos_pos_remocao(*, rascunho: dict | None, resultado: dict, vuupt_route_id: int,
                                service_id: int, codigo: str, agent_id, motorista_nome,
                                motivo: str, observacao: str, usuario: str,
                                data_auditoria: date, rota_nome: str) -> dict:
    """Efeitos locais depois que a Vuupt aceitou tirar o pedido (edicao_rota.tirar_pedido ok), comuns
    ao card do Planejamento e a Excluir da Rota da Torre. Cada passo e best-effort (a Vuupt ja
    mudou): Retornando (rota iniciada) -> card (remove a parada; rota cancelada volta o rascunho a
    RASCUNHO) -> auditoria -> pool do nucleo (rota nao iniciada) -> romaneio.
    Devolve {"retornando": bool, "parada_removida": dict | None}."""
    import expedicao

    _avisar_push(vuupt_route_id, "rota_cancelada" if resultado["rota_cancelada"] else "pedido_saiu")
    retornando = False
    aviso = None
    if resultado["rota_iniciada"]:
        retornando = _marcar_retornando_com_retry(
            service_id=service_id, codigo=codigo, vuupt_route_id=vuupt_route_id, agent_id=agent_id,
            motorista_nome=motorista_nome, motivo=motivo, observacao=observacao, usuario=usuario)
        if not retornando:
            aviso = _aviso_retornando_nao_gravado(codigo, motorista_nome)

    parada_removida = None
    if rascunho:
        try:
            parada_removida = remover_parada(rascunho["id"], service_id)
            if resultado["rota_cancelada"]:
                # tambem descarta o romaneio da rota que deixou de existir
                reverter_para_rascunho(rascunho["id"])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Rascunho {rascunho['id']} nao atualizado apos tirar o pedido {codigo}: {e}")

    try:
        expedicao.registrar_exclusao(data_auditoria, vuupt_route_id, rota_nome, service_id, codigo,
                                     motivo, observacao, usuario)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Auditoria da retirada do pedido {codigo} (rota {vuupt_route_id}) nao gravada: {e}")

    if not resultado["rota_iniciada"]:
        # rota nao iniciada: o pedido volta ao pool do nucleo na hora (sem esperar a sincronizacao)
        try:
            from nucleo.pedidos import marcar_aberto_por_service_ids
            marcar_aberto_por_service_ids([service_id])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Pedido {service_id} nao voltou ABERTO no nucleo: {e}")

    data_doc = rascunho["data_alvo"] if rascunho else data_auditoria
    try:
        import documentacao_rota
        if resultado["rota_cancelada"]:
            if not rascunho:  # com rascunho, reverter_para_rascunho ja descartou
                documentacao_rota.descartar(vuupt_route_id, data_doc)
        else:
            documentacao_rota.agendar(vuupt_route_id, data_doc, motivo="pedido excluido da rota")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Romaneio da rota {vuupt_route_id} nao atualizado: {e}")
    efeitos = {"retornando": retornando, "parada_removida": parada_removida}
    if aviso:
        efeitos["aviso"] = aviso
    return efeitos


def remover_de_rota_enviada(rascunho_id: int, service_id: int, motivo: str, observacao: str,
                            token: str, usuario: str) -> dict:
    """Tira um pedido nao comecado de rota ja enviada (status ao vivo, DELETE; nunca cancela o
    pedido). Rota iniciada: o pedido esta no carro e vira Retornando ate o galpao receber.
    Ultimo pedido de rota nao iniciada: a rota e cancelada e o rascunho volta a RASCUNHO.
    Recusa vira ValueError."""
    import edicao_rota
    import expedicao

    rascunho = _rascunho_enviado(rascunho_id)
    if motivo not in expedicao.MOTIVOS_EXCLUSAO:
        raise ValueError(f"Motivo inválido: {motivo!r}. Escolha um de: {', '.join(expedicao.MOTIVOS_EXCLUSAO)}.")

    route_id = rascunho["vuupt_route_id"]
    resultado = edicao_rota.tirar_pedido(token, route_id, service_id)
    if not resultado["ok"] and resultado.get("fora_da_rota"):
        # card velho: outra tela ja tirou o pedido da rota na Vuupt -- so atualiza o local
        parada_removida = remover_parada(rascunho_id, service_id)
        logger.info(f"Rota {route_id} (rascunho {rascunho_id}): servico {service_id} ja estava fora da rota "
                    f"na Vuupt; parada local removida")
        return {"ok": True, "ja_fora_da_rota": True, "rota_cancelada": False, "rota_iniciada": False,
                "retornando": False, "parada_removida": parada_removida,
                "mensagem": "O pedido já tinha saído dessa rota na Vuupt — card atualizado."}
    if not resultado["ok"]:
        raise ValueError(resultado["erro"])

    local = next((p for p in rascunho["paradas"] if p["service_id"] == service_id), None)
    codigo = (local or {}).get("codigo") or resultado["servico"].get("code") or ""

    efeitos = aplicar_efeitos_pos_remocao(
        rascunho=rascunho, resultado=resultado, vuupt_route_id=route_id, service_id=service_id,
        codigo=codigo, agent_id=rascunho["agent_id"], motorista_nome=rascunho["motorista_nome"],
        motivo=motivo, observacao=observacao, usuario=usuario,
        data_auditoria=date.fromisoformat(rascunho["data_alvo"]), rota_nome=rascunho["nome"])
    logger.info(f"Rota {route_id} (rascunho {rascunho_id}): pedido {codigo} tirado por {usuario} "
                f"({motivo}); retornando={efeitos['retornando']} rota_cancelada={resultado['rota_cancelada']}")
    retorno = {"ok": True, "rota_cancelada": resultado["rota_cancelada"], "rota_iniciada": resultado["rota_iniciada"],
               "retornando": efeitos["retornando"], "parada_removida": efeitos["parada_removida"]}
    if efeitos.get("aviso"):
        retorno["aviso"] = efeitos["aviso"]
    return retorno


def espelho_rota_enviada(vuupt_route_id: int) -> dict:
    """Status bruto da Vuupt no espelho do nucleo (sincronizado a cada 15 min), so pra
    exibir no card: {"status_rota": str | None, "paradas": {service_id: status},
    "comecadas_app": {service_id}}. `comecadas_app` = parada que nao esta mais PENDENTE no
    nucleo (o app proprio anda na frente da Vuupt). Falha ou rota fora do espelho = vazio."""
    vazio = {"status_rota": None, "paradas": {}, "comecadas_app": set()}
    try:
        conn = sqlite3.connect(DB_PATH)
        try:
            rota = conn.execute("SELECT id, status_provedor FROM nucleo_rotas WHERE vuupt_route_id = ?",
                                (vuupt_route_id,)).fetchone()
            if not rota:
                return vazio
            paradas = conn.execute("SELECT service_id, status_provedor, situacao FROM nucleo_paradas "
                                   "WHERE rota_id = ? AND service_id IS NOT NULL", (rota[0],)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"Espelho da rota {vuupt_route_id} nao lido ({e}); card sem status da Vuupt")
        return vazio
    return {"status_rota": rota[1], "paradas": {sid: st for sid, st, _ in paradas},
            "comecadas_app": {sid for sid, _, situacao in paradas if situacao != "PENDENTE"}}

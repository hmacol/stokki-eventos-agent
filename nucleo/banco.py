# -*- coding: utf-8 -*-
"""
nucleo/banco.py

Esquema e conexão do núcleo próprio (seção 3.2 do
DOC_EXECUCAO_CLAUDE_APP_MOTORISTAS.md). Tudo em dados/dados.db, o mesmo
banco operacional do resto do projeto -- prefixo `nucleo_` pra não colidir
com as tabelas `rotas`/`rotas_paradas` do desenho de junho/2026 (vazias,
ficam intocadas até o Hugo autorizar o DROP).

Padrões (mesmos de painel_agentes/rascunhos_rota.py):
  - CREATE TABLE IF NOT EXISTS idempotente
  - migração aditiva por PRAGMA table_info (nunca DROP, nunca renomeia)
  - timestamps TEXT em datetime('now','localtime')

A tabela `motoristas` (cpf + PIN com hash, criada em junho e vazia) é
reaproveitada como cadastro de login do app -- ganha colunas novas por
ALTER TABLE, sem mexer nas existentes.

O WAL foi ligado uma vez na VPS em 11/09/2026 (`PRAGMA journal_mode=WAL`
como www-data -- ver seção 2.6 do doc); `abrir` só reafirma (no-op se já
estiver em WAL) e aplica busy_timeout de 30 s pra conviver com os jobs.
Scripts manuais na VPS: sempre `sudo -u www-data`, senão o
-wal/-shm nasce de root e os serviços ficam "readonly database".
"""
import logging
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).parent.parent
DB_PATH = _RAIZ / "dados" / "dados.db"

# ── Status ─────────────────────────────────────────────────────────────────────
PROVEDOR_VUUPT = "VUUPT"
PROVEDOR_APP = "APP"

# nucleo_rotas.status
ROTA_PLANEJADA = "PLANEJADA"
ROTA_ACEITA = "ACEITA"
ROTA_EM_ROTA = "EM_ROTA"
ROTA_CONCLUIDA = "CONCLUIDA"
ROTA_CANCELADA = "CANCELADA"

# nucleo_paradas.situacao
PARADA_PENDENTE = "PENDENTE"
PARADA_EM_DESLOCAMENTO = "EM_DESLOCAMENTO"   # motorista a caminho (evento DESLOCAMENTO, app)
PARADA_EM_ROTA = "EM_ROTA"                   # motorista no local (CHEGADA no app / on_route na VUUPT)
PARADA_ENTREGUE = "ENTREGUE"
PARADA_PARCIAL = "PARCIAL"
PARADA_INSUCESSO = "INSUCESSO"
PARADA_CANCELADA = "CANCELADA"

# nucleo_pedidos.status
PEDIDO_ABERTO = "ABERTO"
PEDIDO_EM_ROTA = "EM_ROTA"
PEDIDO_ENTREGUE = "ENTREGUE"
PEDIDO_INSUCESSO = "INSUCESSO"
PEDIDO_CANCELADO = "CANCELADO"
# Retirada no galpao (Hugo, 04/12): o pedido virou "cliente retira"/coleta de terceiro na Stokki. E decisao
# do NUCLEO (pipeline / reconciliar_pedidos_retirada): fora do pool e dos rascunhos; o servico na Vuupt,
# se existir, e cancelado por consequencia e o espelho da Vuupt nao desfaz o status.
PEDIDO_RETIRADA = "RETIRADA"
# fechamentos que o nucleo decide sozinho (nao vem do resultado de uma rota)
PEDIDOS_FECHADOS_PELO_NUCLEO = (PEDIDO_CANCELADO, PEDIDO_RETIRADA)

# nucleo_pedagios.status (Hugo, 11/09: pedágio reembolsado à parte,
# informado com foto no app e aprovado no painel antes de entrar no extrato)
PEDAGIO_PENDENTE = "PENDENTE"
PEDAGIO_APROVADO = "APROVADO"
PEDAGIO_REJEITADO = "REJEITADO"
PEDAGIO_RECEBENDO = "RECEBENDO"   # despesa somada (07/12): faltam fotos chegarem; some do painel e do extrato até fechar
PEDAGIO_CANCELADO = "CANCELADO"   # o próprio motorista desistiu (só de PENDENTE); não entra no extrato

# nucleo_pedagios.tipo (Hugo, 14/09): além do pedágio, despesas adicionais
# da rota com o MESMO fluxo (foto + aprovação no painel + extrato).
# OUTROS exige descrição; ESTACIONAMENTO e DESCARGA exigem o pedido de
# referência (parada da própria rota).
DESPESA_PEDAGIO = "PEDAGIO"
DESPESA_ESTACIONAMENTO = "ESTACIONAMENTO"
DESPESA_DESCARGA = "DESCARGA"
DESPESA_OUTROS = "OUTROS"
TIPOS_DESPESA = {DESPESA_PEDAGIO: "Pedágio", DESPESA_ESTACIONAMENTO: "Estacionamento",
                 DESPESA_DESCARGA: "Descarga", DESPESA_OUTROS: "Outros"}
DESPESAS_COM_PEDIDO = {DESPESA_ESTACIONAMENTO, DESPESA_DESCARGA}
MAX_FOTOS_DESPESA = 10   # recibos por lançamento (Hugo, 07/12)

# nucleo_ponte_vuupt.status
PONTE_PENDENTE = "PENDENTE"
PONTE_FEITO = "FEITO"
PONTE_DESISTIU = "DESISTIU"

# nucleo_eventos.origem
ORIGEM_APP = "APP"
ORIGEM_VUUPT_SYNC = "VUUPT_SYNC"
ORIGEM_PAINEL = "PAINEL"
ORIGEM_PIPELINE = "PIPELINE"

_DDL = """
CREATE TABLE IF NOT EXISTS nucleo_pedidos (
    codigo                  TEXT PRIMARY KEY,               -- PS-XXXXX (code da VUUPT = id do Stokki)
    vuupt_service_id        INTEGER,
    titulo                  TEXT,
    tipo                    TEXT NOT NULL DEFAULT 'delivery',
    destinatario_nome       TEXT,
    destinatario_codigo     TEXT,                           -- CNPJ/CPF formatado (customer.code)
    destinatario_telefone   TEXT,
    endereco                TEXT,
    latitude                REAL,
    longitude               REAL,
    horario_inicio          TEXT,                           -- janela de atendimento do destinatário
    horario_fim             TEXT,
    remetente_nome          TEXT,
    remetente_codigo        TEXT,
    sender_id               INTEGER,
    caixas                  INTEGER,                        -- dimension_3 (ponderado, ver gerar_pdf_romaneios.py)
    agendamento_inicio      TEXT,
    agendamento_fim         TEXT,
    status                  TEXT NOT NULL DEFAULT 'ABERTO',
    origem                  TEXT,                           -- PIPELINE | VUUPT_SYNC | APP | PAINEL
    dados_json              TEXT,                           -- payload/serviço bruto (nunca perder campo)
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    atualizado_em           TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_nucleo_pedidos_service ON nucleo_pedidos(vuupt_service_id);
CREATE INDEX IF NOT EXISTS idx_nucleo_pedidos_status ON nucleo_pedidos(status);

-- Um serviço da VUUPT por linha (18/11). nucleo_pedidos é o estado ATUAL por
-- código; quando a VUUPT recria o serviço com o MESMO código (reentrega sem
-- -R), a linha de lá passa pro serviço novo e a tentativa que falhou sumia.
-- Aqui ela fica: é a base pra contar serviços por dia de rota como a VUUPT.
CREATE TABLE IF NOT EXISTS nucleo_servicos (
    vuupt_service_id        INTEGER PRIMARY KEY,
    codigo                  TEXT NOT NULL,                  -- normalizado (sem '#'), igual nucleo_pedidos.codigo
    status                  TEXT NOT NULL DEFAULT 'ABERTO', -- mesmo vocabulário de nucleo_pedidos.status
    status_provedor         TEXT,
    status_done_provedor    TEXT,
    vuupt_route_id          INTEGER,                        -- rota em que o serviço está/terminou
    driver_id               INTEGER,
    reentrega_de_service_id INTEGER,                        -- recreated_order_origin_id
    criado_em_provedor      TEXT,                           -- hora local
    concluido_em            TEXT,                           -- completed_at, hora local
    excluido_em             TEXT,
    failed_reason_id        INTEGER,                        -- motivo do insucesso (28/11: baixa fora de rota nao tem parada)
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    atualizado_em           TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_nucleo_servicos_codigo ON nucleo_servicos(codigo);
CREATE INDEX IF NOT EXISTS idx_nucleo_servicos_rota ON nucleo_servicos(vuupt_route_id);

CREATE TABLE IF NOT EXISTS nucleo_rotas (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    data_rota               TEXT NOT NULL,                  -- YYYY-MM-DD
    nome                    TEXT,
    provedor                TEXT NOT NULL DEFAULT 'VUUPT',  -- VUUPT | APP (uma fonte de verdade por rota)
    vuupt_route_id          INTEGER,
    rascunho_id             INTEGER,                        -- rascunhos_rota.id de origem, quando houver
    agent_id                INTEGER,
    vehicle_id              INTEGER,
    motorista_nome          TEXT,
    motorista_cpf           TEXT,
    tipo_veiculo            TEXT,                           -- classificação da ROTA (veículo grande), não do motorista
    start_at                TEXT,
    start_location_base_id  INTEGER,
    end_location_base_id    INTEGER,
    km_estimado             REAL,
    km_real                 REAL,
    km_fonte                TEXT,                           -- ESTIMADO | GPS_APP | INFORMADO
    status                  TEXT NOT NULL DEFAULT 'PLANEJADA',
    status_provedor         TEXT,                           -- status bruto da VUUPT
    total_paradas           INTEGER NOT NULL DEFAULT 0,
    entregues               INTEGER NOT NULL DEFAULT 0,
    insucessos              INTEGER NOT NULL DEFAULT 0,
    iniciada_em             TEXT,
    concluida_em            TEXT,
    cancelada_em            TEXT,
    dados_json              TEXT,
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    atualizado_em           TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_nucleo_rotas_vuupt
    ON nucleo_rotas(vuupt_route_id) WHERE vuupt_route_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nucleo_rotas_data ON nucleo_rotas(data_rota, status);
CREATE INDEX IF NOT EXISTS idx_nucleo_rotas_agent ON nucleo_rotas(agent_id, data_rota);

CREATE TABLE IF NOT EXISTS nucleo_paradas (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    rota_id                 INTEGER NOT NULL REFERENCES nucleo_rotas(id) ON DELETE CASCADE,
    ordem                   INTEGER NOT NULL,
    service_id              INTEGER,
    codigo                  TEXT,
    titulo                  TEXT,
    destinatario_nome       TEXT,
    endereco                TEXT,
    latitude                REAL,
    longitude               REAL,
    sender_id               INTEGER,
    remetente_nome          TEXT,
    nivel_dificuldade       INTEGER,
    volume_caixas           INTEGER,
    janela_inicio           TEXT,
    janela_fim              TEXT,
    situacao                TEXT NOT NULL DEFAULT 'PENDENTE',
    status_provedor         TEXT,                           -- status bruto do serviço na VUUPT
    status_done_provedor    TEXT,                           -- status_done bruto (failed | ...)
    motivo_id               INTEGER,                        -- motivos_ocorrencia.id
    motivo_texto            TEXT,
    failed_reason_id        INTEGER,
    started_at              TEXT,                           -- saiu pra parada (DESLOCAMENTO)
    arrived_at              TEXT,                           -- chegou (CHEGADA)
    completed_at            TEXT,                           -- resultado (ENTREGUE/PARCIAL/INSUCESSO)
    tempo_deslocamento_s    INTEGER,                        -- arrived_at - started_at (Hugo, 26/08)
    tempo_no_local_s        INTEGER,                        -- completed_at - arrived_at: quanto demora pra receber
    customer_id             INTEGER,                        -- destinatário na VUUPT (clientes.customer_id)
    reagendado_para         TEXT,                           -- retorno marcado pelo motorista (REAGENDAR)
    tentativas              INTEGER NOT NULL DEFAULT 0,
    dados_json              TEXT,
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    atualizado_em           TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_nucleo_paradas_rota_service
    ON nucleo_paradas(rota_id, service_id) WHERE service_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nucleo_paradas_rota ON nucleo_paradas(rota_id, ordem);
CREATE INDEX IF NOT EXISTS idx_nucleo_paradas_codigo ON nucleo_paradas(codigo);

CREATE TABLE IF NOT EXISTS nucleo_eventos (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                    TEXT UNIQUE,                    -- gerado no aparelho: fila offline reenvia sem duplicar
    rota_id                 INTEGER,
    parada_id               INTEGER,
    agent_id                INTEGER,
    tipo                    TEXT NOT NULL,                  -- ROTA_ENVIADA, ROTA_ACEITA, ROTA_EM_ROTA, CHEGADA, ENTREGUE, INSUCESSO, GPS, FOTO...
    origem                  TEXT NOT NULL,                  -- APP | VUUPT_SYNC | PAINEL | PIPELINE
    ocorrido_em             TEXT NOT NULL,                  -- relógio de quem gerou (aparelho / VUUPT)
    recebido_em             TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    latitude                REAL,
    longitude               REAL,
    precisao_m              REAL,
    dados_json              TEXT
);
CREATE INDEX IF NOT EXISTS idx_nucleo_eventos_rota ON nucleo_eventos(rota_id, ocorrido_em);
CREATE INDEX IF NOT EXISTS idx_nucleo_eventos_parada ON nucleo_eventos(parada_id, ocorrido_em);
CREATE INDEX IF NOT EXISTS idx_nucleo_eventos_tipo ON nucleo_eventos(tipo, ocorrido_em);

CREATE TABLE IF NOT EXISTS nucleo_comprovantes (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                    TEXT UNIQUE,
    rota_id                 INTEGER,
    parada_id               INTEGER NOT NULL REFERENCES nucleo_paradas(id) ON DELETE CASCADE,
    tipo                    TEXT NOT NULL,                  -- CANHOTO | ASSINATURA | NF_DEVOLUCAO | PRODUTO | OCORRENCIA
    caminho_gcs             TEXT,                           -- gs://bucket/pedidos/{codigo}/...
    caminho_local           TEXT,
    sha256                  TEXT,
    tamanho_bytes           INTEGER,
    capturado_em            TEXT,
    enviado_em              TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    validado_em             TEXT,
    validado_por            TEXT,                           -- IA | HUMANO
    resultado_validacao     TEXT,                           -- APROVADO | REPROVADO + motivo em dados_json
    dados_json              TEXT
);
CREATE INDEX IF NOT EXISTS idx_nucleo_comprovantes_parada ON nucleo_comprovantes(parada_id);

CREATE TABLE IF NOT EXISTS nucleo_pedagios (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                    TEXT UNIQUE,                    -- gerado no aparelho (fila offline reenvia sem duplicar)
    rota_id                 INTEGER NOT NULL REFERENCES nucleo_rotas(id) ON DELETE CASCADE,
    agent_id                INTEGER,
    valor_informado         REAL NOT NULL,                  -- digitado pelo motorista
    tipo                    TEXT NOT NULL DEFAULT 'PEDAGIO', -- PEDAGIO | ESTACIONAMENTO | DESCARGA | OUTROS (TIPOS_DESPESA)
    descricao               TEXT,                           -- obrigatória em OUTROS
    parada_id               INTEGER,                        -- pedido de referência (obrigatório em ESTACIONAMENTO/DESCARGA)
    caminho_local           TEXT,                           -- foto do comprovante (disco)
    caminho_gcs             TEXT,                           -- foto no bucket (best-effort)
    sha256                  TEXT,
    tamanho_bytes           INTEGER,
    capturado_em            TEXT,
    enviado_em              TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    status                  TEXT NOT NULL DEFAULT 'PENDENTE',   -- PENDENTE | APROVADO | REJEITADO | CANCELADO (pelo motorista)
    valor_aprovado          REAL,                           -- o que entra no extrato (pode diferir do informado)
    revisado_em             TEXT,
    revisado_por            TEXT,                           -- usuário do painel
    observacao_revisao      TEXT,
    dados_json              TEXT
);
CREATE INDEX IF NOT EXISTS idx_nucleo_pedagios_rota ON nucleo_pedagios(rota_id);
CREATE INDEX IF NOT EXISTS idx_nucleo_pedagios_status ON nucleo_pedagios(status, enviado_em);

-- Despesas somadas num lançamento só (Hugo, 07/12): um lançamento (nucleo_pedagios) com
-- 1..MAX_FOTOS_DESPESA recibos. Pedágio: valor total no lançamento e fotos sem valor
-- (valor NULL). Demais tipos: valor e pedido por recibo; o lançamento guarda a soma.
-- A linha de nucleo_pedagios espelha o 1º recibo (caminho_local, sha256, hash_visual),
-- então lançamento antigo, sem linhas aqui, continua valendo como 1 foto.
CREATE TABLE IF NOT EXISTS nucleo_pedagio_fotos (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    pedagio_id              INTEGER NOT NULL REFERENCES nucleo_pedagios(id) ON DELETE CASCADE,
    ordem                   INTEGER NOT NULL,               -- 1..N, na ordem em que o motorista anexou
    valor                   REAL,                           -- NULL no pedágio (o total fica no lançamento)
    parada_id               INTEGER,                        -- pedido de referência (Estacionamento/Descarga)
    caminho_local           TEXT,
    caminho_gcs             TEXT,
    sha256                  TEXT,
    tamanho_bytes           INTEGER,
    hash_visual             TEXT,
    origem                  TEXT NOT NULL DEFAULT 'CAMERA', -- CAMERA | GALERIA
    capturado_em            TEXT,
    validacao_json          TEXT,                           -- conferência automática da foto (pedágio)
    UNIQUE (pedagio_id, ordem)
);
CREATE INDEX IF NOT EXISTS idx_nucleo_pedagio_fotos_sha ON nucleo_pedagio_fotos(sha256);

-- Trajeto da rota pro mapa do app (18/11): desenho do Google Routes guardado
-- por rota; a assinatura e dos pontos (CD + paradas validas em ordem + CD).
CREATE TABLE IF NOT EXISTS nucleo_rotas_trajeto (
    rota_id                 INTEGER PRIMARY KEY,
    assinatura              TEXT NOT NULL,
    pontos_json             TEXT NOT NULL,
    fonte                   TEXT NOT NULL,
    criado_em               TEXT NOT NULL
);

-- Trava da materializacao (26/11, pool direto da Stokki): um pedido sem servico na Vuupt
-- so ganha o servico por UM processo de cada vez (clique duplo, "enviar todas" x incremento).
-- Linha existe so enquanto alguem cria; trava velha (processo morto) expira (nucleo/materializar.py).
CREATE TABLE IF NOT EXISTS nucleo_materializacao (
    codigo                  TEXT PRIMARY KEY,
    iniciado_em             TEXT NOT NULL,
    processo                TEXT NOT NULL
);

-- Ponte nucleo -> Vuupt (12/11): o que o motorista faz no nosso app numa rota
-- da Vuupt e repetido la por nucleo/ponte_vuupt.py. Uma linha por acao.
CREATE TABLE IF NOT EXISTS nucleo_ponte_vuupt (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    rota_id                 INTEGER NOT NULL,
    parada_id               INTEGER,
    service_id              INTEGER,
    acao                    TEXT NOT NULL,                  -- ACEITAR | DESLOCAMENTO | CHEGADA | CONCLUIR
    dados_json              TEXT,
    status                  TEXT NOT NULL DEFAULT 'PENDENTE',   -- PENDENTE | FEITO | DESISTIU
    tentativas              INTEGER NOT NULL DEFAULT 0,
    proxima_em              TEXT,                           -- nao tenta antes disso (espera de foto / recuo apos erro)
    ultimo_erro             TEXT,
    resultado               TEXT,
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    feito_em                TEXT
);
CREATE INDEX IF NOT EXISTS idx_nucleo_ponte_status ON nucleo_ponte_vuupt(status, id);
CREATE INDEX IF NOT EXISTS idx_nucleo_ponte_rota ON nucleo_ponte_vuupt(rota_id, status);

-- Rota enviada que o motorista recusou ou que a equipe ofertou (17/11; sem prazo desde 21/11):
-- fica aberta pros outros escolherem no app (nucleo/ofertas_rota_enviada.py).
-- Uma linha por rota, pra sempre: rota que ja foi ofertada nao e ofertada de novo.
CREATE TABLE IF NOT EXISTS nucleo_ofertas_rota (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    rota_id                 INTEGER NOT NULL UNIQUE,
    data_rota               TEXT NOT NULL,
    agent_original          INTEGER,
    motivo                  TEXT NOT NULL,                  -- RECUSA | EQUIPE (PRAZO so no historico)
    status                  TEXT NOT NULL DEFAULT 'ABERTA', -- AGENDADA | ABERTA | ESCOLHIDA | APLICADA | RETIRADA
    elegiveis_json          TEXT,                           -- [agent_id, ...] que podem ver/escolher
    resumo_json             TEXT,
    escolhido_por           INTEGER,
    escolhido_em            TEXT,
    aviso_grupo_em          TEXT,                           -- aviso de rota disponivel ja tentado
    aviso_escolha_em        TEXT,                           -- aviso a equipe de que alguem escolheu
    motivo_retirada         TEXT,
    publicar_em             TEXT,                           -- AGENDADA: hora em que vira ABERTA
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    atualizado_em           TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_nucleo_ofertas_rota_status ON nucleo_ofertas_rota(status, data_rota);

-- Mensagem particular da rota ofertada (21/11): uma linha por oferta e motorista.
-- A hora da primeira linha de cada etapa e a abertura da etapa.
CREATE TABLE IF NOT EXISTS nucleo_ofertas_rota_mensagens (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    oferta_id               INTEGER NOT NULL,
    agent_id                INTEGER NOT NULL,
    etapa                   TEXT NOT NULL,                  -- PERTO_DO_FIM | FIXO | ESPORADICO
    situacao                TEXT NOT NULL,                  -- enviado | sem_telefone | numero_sem_whatsapp | falhou | indeterminado
    tentativas              INTEGER NOT NULL DEFAULT 1,     -- falhou/indeterminado: tenta de novo ate 3
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (oferta_id, agent_id)
);

-- Checklist de carregamento (nucleo/carregamento.py): uma linha por rota, com a
-- foto do bau carregado; itens = paradas que o motorista desmarcou (nao carregou).
-- carregamento_id e NULL ate o carregamento ser gravado: o item e achado por (rota_id, service_id).
-- Rota trocou de motorista: o checklist do anterior e arquivado com rota_id = -id e a rota em
-- rota_id_original + substituido_em (colunas de 22/11 em _migrar_colunas; rota_id segue UNIQUE).
CREATE TABLE IF NOT EXISTS nucleo_carregamentos (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    rota_id                 INTEGER NOT NULL UNIQUE,
    agent_id                INTEGER,
    uuid                    TEXT NOT NULL UNIQUE,
    placa                   TEXT,
    tipo_veiculo            TEXT,
    carregador              TEXT,
    foto_caminho            TEXT,
    foto_sha256             TEXT,
    resultado_foto          TEXT,
    ocupacao_pct            REAL,
    revisao_humana          INTEGER NOT NULL DEFAULT 0,
    qtd_carregados          INTEGER NOT NULL DEFAULT 0,
    qtd_desmarcados         INTEGER NOT NULL DEFAULT 0,
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS nucleo_carregamento_itens (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    carregamento_id         INTEGER REFERENCES nucleo_carregamentos(id),
    rota_id                 INTEGER NOT NULL,
    service_id              INTEGER,
    codigo                  TEXT,
    motivo                  TEXT,
    observacao              TEXT,
    removido_em             TEXT,                           -- NULL = ainda nao saiu da Vuupt
    criado_em               TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_nucleo_carreg_itens_rota ON nucleo_carregamento_itens(rota_id, service_id);

CREATE TABLE IF NOT EXISTS tarifas_motorista (
    tipo_veiculo            TEXT PRIMARY KEY,               -- FIORINO | VAN_HR | VUC | TRES_QUARTOS | TRUCK
    nome                    TEXT,
    valor_base              REAL NOT NULL,
    km_franquia             REAL NOT NULL,
    valor_km_adicional      REAL NOT NULL,
    ativo                   INTEGER NOT NULL DEFAULT 1,
    vigencia_inicio         TEXT,
    observacoes             TEXT,
    atualizado_em           TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS motoristas (
    cpf                     TEXT PRIMARY KEY,               -- somente dígitos
    nome                    TEXT NOT NULL,
    pin_hash                TEXT NOT NULL,
    pin_salt                TEXT NOT NULL,
    telefone                TEXT,
    ativo                   INTEGER NOT NULL DEFAULT 1,
    criado_em               TEXT DEFAULT (datetime('now','localtime')),
    atualizado_em           TEXT DEFAULT (datetime('now','localtime')),
    ultimo_login_em         TEXT
);
"""

# Colunas novas de `motoristas` (tabela de junho) -- migração aditiva.
_COLUNAS_MOTORISTAS_NOVAS = [
    ("agent_id", "INTEGER"),          # AGENT_ID_VUUPT da planilha -- chave usada por todo o resto do projeto
    ("vehicle_id", "INTEGER"),
    ("tipo_veiculo", "TEXT"),         # veículo DO MOTORISTA (tarifa) -- FIORINO | VAN_HR | ...
    ("email", "TEXT"),
    ("push_token", "TEXT"),           # Expo push token (Fase B)
    ("tentativas_pin", "INTEGER NOT NULL DEFAULT 0"),
    ("bloqueado_ate", "TEXT"),
    ("perfil", "TEXT NOT NULL DEFAULT 'MOTORISTA'"),  # MOTORISTA | TESTE (usuário do Hugo no piloto)
    ("trocar_pin", "INTEGER NOT NULL DEFAULT 0"),      # 1 = PIN inicial/resetado: o app obriga a troca no próximo login
    ("chave_pix", "TEXT"),            # 08/10: o motorista edita no app (nucleo/cadastro_motorista.py)
    ("placa", "TEXT"),                # idem; espelhada na BD_MOTORISTAS.xlsx
    ("plataforma", "TEXT"),           # 22/11: web | android | ios, informado pelo app (header X-App-Plataforma); web = PWA no iPhone, avisa por WhatsApp
    ("app_versao", "TEXT"),           # 22/11: versao do APK que o app informa (header X-App-Versao); NULL = nunca informou (APK antigo)
    ("ve_financeiro", "INTEGER NOT NULL DEFAULT 1"),   # 0 = não é dono do carro: sem extrato no app (Hugo, 08/10)
    ("responsavel_agent_id", "INTEGER"),  # 08/12: agent_id do dono do carro; so ele decide a disponibilidade deste motorista (pelo app)
]

# Cadastro pelo app (08/10): histórico das edições e fila de auto-cadastro.
_DDL_CADASTRO = """
CREATE TABLE IF NOT EXISTS motoristas_alteracoes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    cpf           TEXT NOT NULL,
    campo         TEXT NOT NULL,
    valor_antigo  TEXT,
    valor_novo    TEXT,
    alterado_em   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS motoristas_cadastros (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cpf             TEXT NOT NULL,
    nome            TEXT NOT NULL,
    telefone        TEXT,
    email           TEXT,
    chave_pix       TEXT,
    placa           TEXT,
    tipo_veiculo    TEXT,
    zonas           TEXT,                 -- csv, mesmos valores da planilha
    dias            TEXT,                 -- csv SEGUNDA..DOMINGO
    aceita_viagens  INTEGER NOT NULL DEFAULT 0,
    dono_veiculo    INTEGER NOT NULL DEFAULT 1,   -- 0 = dirige carro de outro: sem extrato no app
    chave_envio     TEXT NOT NULL,        -- autoriza o envio dos documentos
    cnh_arquivo     TEXT,
    crlv_arquivo    TEXT,
    status          TEXT NOT NULL DEFAULT 'PENDENTE',   -- PENDENTE | APROVADO | RECUSADO
    motivo          TEXT,
    agent_id        INTEGER,
    criado_em       TEXT NOT NULL,
    revisado_em     TEXT,
    revisado_por    TEXT,
    avisado_em      TEXT
);
CREATE INDEX IF NOT EXISTS idx_motoristas_cadastros_status ON motoristas_cadastros(status);
"""


# Colunas do cadastro pelo link (02/11): dados extras, 3 documentos a mais e o
# estado da criação do agente/veículo na Vuupt + aviso no grupo.
_COLUNAS_CADASTRO_LINK = [
    ("origem", "TEXT NOT NULL DEFAULT 'app'"),   # app | link
    ("data_nascimento", "TEXT"),                 # ISO
    ("emite_nf", "INTEGER"),
    ("posicao", "TEXT"),                         # FIXO | ESPORADICO
    ("celular", "TEXT"),                         # ANDROID | IPHONE
    ("veiculo_modelo", "TEXT"),
    ("veiculo_ano", "INTEGER"),
    ("refrigerado", "INTEGER"),
    ("temp_min_c", "REAL"),
    ("selfie_arquivo", "TEXT"),
    ("antt_arquivo", "TEXT"),
    ("residencia_arquivo", "TEXT"),
    ("enviado_em", "TEXT"),
    ("vuupt_email", "TEXT"),
    ("vuupt_senha_digitos", "INTEGER"),          # 6 ou 8
    ("vehicle_id", "INTEGER"),
    ("bd_motorista_id", "INTEGER"),
    ("conflito_agent_id", "INTEGER"),
    ("conflito_resolvido", "INTEGER NOT NULL DEFAULT 0"),
    ("aviso_grupo_em", "TEXT"),
    ("aviso_concluido_em", "TEXT"),
    ("boas_vindas_situacao", "TEXT"),
    ("pedido_grupo_situacao", "TEXT"),           # pedido ao Atendimento pra criar o grupo do motorista
    ("ultimo_erro", "TEXT"),
    ("tentativas", "INTEGER NOT NULL DEFAULT 0"),
    ("processando_em", "TEXT"),
    ("concluido_em", "TEXT"),
    ("conflito_tipo", "TEXT"),                   # telefone | placa
    ("agente_criado", "INTEGER"),                # 1 = o POST deste cadastro criou o agente (desfazer pode apagar)
    ("vehicle_criado", "INTEGER"),               # 1 = este cadastro criou o veículo (não reaproveitou)
    ("agente_criado_em", "TEXT"),                # quando o POST criou o agente (teto diário max_agentes_dia)
    ("ip_origem", "TEXT"),                       # IP do POST /api/cadastro-link (freio por IP no banco)
]


# Colunas novas de nucleo_pedidos (16/09): o pedido passa a ser espelhado
# FORA da rota também (pool, retirada no galpão, reentrega -R, cancelamento)
# por nucleo/sincronizar_servicos_vuupt.py -- até aqui o núcleo só via
# pedido que estivesse dentro de uma rota sincronizada.
_COLUNAS_PEDIDOS_NOVAS = [
    ("status_provedor", "TEXT"),            # status bruto do serviço na VUUPT
    ("status_done_provedor", "TEXT"),
    ("customer_id", "INTEGER"),
    ("vuupt_route_id", "INTEGER"),          # rota em que o serviço está agora (NULL = sem rota)
    ("driver_id", "INTEGER"),               # agente atribuído (retirada: o agente fixo do galpão)
    ("nota", "TEXT"),                       # note do serviço (a retirada guarda a previsão da Stokki aqui)
    ("complemento", "TEXT"),                # address_complement
    ("fluxo", "TEXT"),                      # ENTREGA | RETIRADA (título "[RETIRADA]")
    ("criado_em_provedor", "TEXT"),         # created_at da VUUPT, em hora local
    ("atualizado_em_provedor", "TEXT"),     # updated_at da VUUPT, em hora local (cursor do incremental)
    ("excluido_em", "TEXT"),                # deleted_at / sumiu da VUUPT
    ("reentrega_de_service_id", "INTEGER"),  # recreated_order_origin_id
    ("reentrega_de_codigo", "TEXT"),        # o código do pedido original, quando dá pra resolver
    # 16/09: vêm do include=zone/sender do serviço -- é o que o relatório de
    # serviços do financeiro mostra em "Zona - Nome" e "Remetente".
    ("zona", "TEXT"),
    ("zona_id", "INTEGER"),
    ("qtd_checklists", "INTEGER"),   # canhoto preenchido no app da Vuupt (vira nucleo_comprovantes no nosso)
    ("qtd_anexos", "INTEGER"),
]

FLUXO_ENTREGA = "ENTREGA"
FLUXO_RETIRADA = "RETIRADA"


# Colunas novas de nucleo_paradas (bancos criados antes de 26/08) -- migração aditiva.
_COLUNAS_PARADAS_NOVAS = [
    ("tempo_deslocamento_s", "INTEGER"),
    ("tempo_no_local_s", "INTEGER"),
    ("customer_id", "INTEGER"),   # destinatário na VUUPT (casa com clientes.customer_id) -- chave da média por destinatário
    ("reagendado_para", "TEXT"),  # motorista reagendou o retorno (evento REAGENDAR): "YYYY-MM-DD HH:MM" ou 'FIM' (depois das outras)
    ("tentativas", "INTEGER NOT NULL DEFAULT 0"),   # quantas vezes o motorista já esteve no local sem concluir
]


# Colunas novas de nucleo_rotas (11/09): km estimado rodoviário com o
# trecho de volta separado -- a volta só é paga com insucesso/parcial ou
# parada fora da Grande SP (regras/km_cobrado.py).
_COLUNAS_ROTAS_NOVAS = [
    ("km_volta_estimado", "REAL"),      # última parada -> base (mesma fonte do km_estimado)
    ("km_fonte_estimativa", "TEXT"),    # GOOGLE_ROUTES | HAVERSINE
    ("horas_estimadas", "REAL"),        # 22/09: copiada do rascunho -- rodízio de rotas longas na alocação
    ("valor_combinado", "REAL"),        # 11/11: valor acertado com o motorista; vence a tarifa no extrato (nucleo/financeiro.py)
    ("valor_combinado_motivo", "TEXT"),
    # 12/11: rota da Vuupt operada pelo NOSSO app (nucleo/ponte_vuupt.py). O sync
    # da Vuupt deixa de sobrescrever resultado e horarios que o app registrou.
    ("operada_app", "INTEGER NOT NULL DEFAULT 0"),
    # 09/12: a logistica mudou a ordem das paradas da rota enviada pelo painel. A ordem que
    # vale e a do nucleo (app do motorista); o sync da Vuupt deixa de sobrescrever.
    ("ordem_manual", "INTEGER NOT NULL DEFAULT 0"),
]


# Cadastro de motoristas no banco (Hugo, 29/10/2026): a BD_MOTORISTAS.xlsx
# vira espelho somente leitura gerado daqui (regras/motoristas_banco.py).
# AGENT_ID_VUUPT pode repetir de propósito (sem UNIQUE); a chave é o id.
_DDL_BD_MOTORISTAS = """
CREATE TABLE IF NOT EXISTS bd_motoristas (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    AGENT_ID_VUUPT     INTEGER,
    VEHICLE_ID_VUUPT   INTEGER,
    NOME_MOTORISTA     TEXT,
    ACEITA_VIAGENS     TEXT,
    DIAS_DISPONIVEIS   TEXT,
    MAX_ROTAS_DIA      INTEGER,
    ATIVO              TEXT,
    ZONAS_PREFERIDAS   TEXT,
    TELEFONE_MOTORISTA TEXT,
    EMAIL_MOTORISTA    TEXT,
    PLACA              TEXT,
    CPF_MOTORISTA      TEXT,
    TIPO_VEICULO       TEXT,
    APENAS_CARGA_SECA  TEXT,
    SEM_APP            TEXT,
    POSICAO            TEXT,
    inativado_em       TEXT,
    criado_em          TEXT NOT NULL,
    atualizado_em      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bd_motoristas_agent ON bd_motoristas(AGENT_ID_VUUPT);
CREATE INDEX IF NOT EXISTS idx_bd_motoristas_cpf ON bd_motoristas(CPF_MOTORISTA);

CREATE TABLE IF NOT EXISTS bd_motoristas_alteracoes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    motorista_id  INTEGER NOT NULL,
    agent_id      INTEGER,
    campo         TEXT NOT NULL,
    valor_antigo  TEXT,
    valor_novo    TEXT,
    origem        TEXT NOT NULL,
    alterado_em   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bd_motoristas_alt_mot ON bd_motoristas_alteracoes(motorista_id);
"""

# Atualização cadastral do motorista já existente (link por WhatsApp) e o
# grupo de WhatsApp de cada motorista.
_DDL_ATUALIZACAO_MOTORISTA = """
CREATE TABLE IF NOT EXISTS motoristas_links_atualizacao (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    bd_motorista_id  INTEGER NOT NULL,
    token_hash       TEXT NOT NULL UNIQUE,
    criado_em        TEXT,
    criado_por       TEXT,
    expira_em        TEXT,
    aberto_em        TEXT,
    concluido_em     TEXT,
    cancelado_em     TEXT,
    tentativas_cpf   INTEGER NOT NULL DEFAULT 0,
    cadastro_id      INTEGER,
    envio_destino    TEXT,
    envio_situacao   TEXT,
    enviado_em       TEXT,
    piloto           INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_links_atualizacao_mot ON motoristas_links_atualizacao(bd_motorista_id);

-- Pedido de troca de PIX pelo link único /motorista/pix (CPF + chave nova). Nunca vale na hora:
-- fica PENDENTE até a equipe decidir na /motoristas (atualizacao_motorista.decidir_pix).
CREATE TABLE IF NOT EXISTS motoristas_pix_pedidos (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    cpf              TEXT NOT NULL,
    bd_motorista_id  INTEGER,
    pix_novo         TEXT NOT NULL,
    pix_anterior     TEXT,
    criado_em        TEXT NOT NULL,
    ip_origem        TEXT,
    status           TEXT NOT NULL DEFAULT 'PENDENTE',   -- PENDENTE | APROVADO | RECUSADO | SUBSTITUIDO
    decidido_em      TEXT,
    decidido_por     TEXT
);
CREATE INDEX IF NOT EXISTS idx_pix_pedidos_cpf ON motoristas_pix_pedidos(cpf, status);

CREATE TABLE IF NOT EXISTS motoristas_grupos_whatsapp (
    bd_motorista_id  INTEGER PRIMARY KEY,
    grupo_id         TEXT NOT NULL,
    grupo_nome       TEXT,
    nome_anterior    TEXT,
    como             TEXT NOT NULL,
    confirmado_por   TEXT,
    confirmado_em    TEXT,
    renomeado_em     TEXT
);
"""


def agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _migrar_colunas(conn: sqlite3.Connection, tabela: str, colunas: list[tuple[str, str]]):
    existentes = {row[1] for row in conn.execute(f"PRAGMA table_info({tabela})")}
    for nome, tipo in colunas:
        if nome not in existentes:
            try:
                conn.execute(f"ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}")
            except sqlite3.OperationalError as e:
                # corrida logo apos o deploy: outro processo fez o ALTER entre o PRAGMA e aqui
                if "duplicate column name" not in str(e):
                    raise
                continue
            logger.info(f"nucleo: coluna {tabela}.{nome} adicionada.")


_AVISOU_ID_POOL_TRAVADO = False   # 1 WARNING por processo quando o backfill acha o banco travado


def _garantir_id_pool(conn: sqlite3.Connection):
    """id_pool: id inteiro estavel por pedido (o pool mostra -id_pool quando o
    pedido ainda nao tem servico na Vuupt). Contador proprio em
    nucleo_contadores: nunca reutiliza id de pedido apagado. Backfill unico
    ordenado por criado_em, codigo; idempotente."""
    # Estado estavel = SOMENTE LEITURA (sem BEGIN/lock de escrita a cada conectar()).
    def _precisa_migrar() -> bool:
        if conn.execute("SELECT 1 FROM nucleo_pedidos WHERE id_pool IS NULL LIMIT 1").fetchone():
            return True
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_nucleo_pedidos_id_pool'").fetchone():
            return True
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'nucleo_contadores'").fetchone():
            return True
        return conn.execute("SELECT 1 FROM nucleo_contadores WHERE nome = 'id_pool'").fetchone() is None

    if not _precisa_migrar():
        return
    global _AVISOU_ID_POOL_TRAVADO
    if not conn.in_transaction:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as e:
            # janela do deploy (revisao de seguranca M2): processo antigo ainda grava linha sem id_pool e
            # segura o banco; a conexao NAO cai por isso (portal/timers seguem). upsert_pedido preenche o
            # id_pool linha a linha e a proxima conexao tenta a migracao de novo.
            if "locked" not in str(e):
                raise
            if not _AVISOU_ID_POOL_TRAVADO:
                _AVISOU_ID_POOL_TRAVADO = True
                logger.warning("nucleo: backfill do id_pool adiado, banco travado (%s); a proxima conexao tenta "
                               "de novo. Reiniciar todos os processos que gravam nucleo_pedidos.", e)
            return
    # dentro do lock: outro processo pode ter migrado enquanto esperavamos
    conn.execute("CREATE TABLE IF NOT EXISTS nucleo_contadores (nome TEXT PRIMARY KEY, valor INTEGER NOT NULL)")
    base = conn.execute("SELECT COALESCE(MAX(id_pool), 0) FROM nucleo_pedidos").fetchone()[0]
    atual = conn.execute("SELECT valor FROM nucleo_contadores WHERE nome = 'id_pool'").fetchone()
    base = max(base, atual[0] if atual else 0)
    codigos = [r[0] for r in conn.execute(
        "SELECT codigo FROM nucleo_pedidos WHERE id_pool IS NULL ORDER BY criado_em, codigo")]
    conn.executemany("UPDATE nucleo_pedidos SET id_pool = ? WHERE codigo = ?",
                     [(base + i, c) for i, c in enumerate(codigos, 1)])
    conn.execute("INSERT INTO nucleo_contadores (nome, valor) VALUES ('id_pool', ?) "
                 "ON CONFLICT(nome) DO UPDATE SET valor = excluded.valor", (base + len(codigos),))
    if codigos:
        logger.info(f"nucleo: id_pool atribuido a {len(codigos)} pedidos.")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_nucleo_pedidos_id_pool ON nucleo_pedidos(id_pool)")
    conn.commit()


def garantir_esquema(conn: sqlite3.Connection):
    """Cria o que falta e aplica migrações aditivas. Seguro rodar a cada
    conexão (mesmo padrão de rascunhos_rota._conectar)."""
    conn.executescript(_DDL)
    conn.executescript(_DDL_CADASTRO)
    conn.executescript(_DDL_BD_MOTORISTAS)
    conn.executescript(_DDL_ATUALIZACAO_MOTORISTA)
    _migrar_colunas(conn, "motoristas", _COLUNAS_MOTORISTAS_NOVAS)
    _migrar_colunas(conn, "nucleo_ofertas_rota", [("ofertada_por", "TEXT"), ("recusados_json", "TEXT"), ("publicar_em", "TEXT")])
    _migrar_colunas(conn, "bd_motoristas", [("POSICAO", "TEXT")])   # FIXO | ESPORADICO
    # Tabela de 08/10 já existia na VPS quando dono_veiculo entrou no DDL:
    # CREATE IF NOT EXISTS não acrescenta coluna.
    _migrar_colunas(conn, "motoristas_cadastros", [("dono_veiculo", "INTEGER NOT NULL DEFAULT 1")])
    # Cadastro pelo link público (Hugo, 02/11/2026): mesma tabela, origem 'link'.
    _migrar_colunas(conn, "motoristas_cadastros", _COLUNAS_CADASTRO_LINK)
    # PIX que veio pré-preenchido no rascunho do link de atualização: o login só muda se o
    # motorista digitou outro (tabela pode já existir de uma rodada anterior deste ramo)
    _migrar_colunas(conn, "motoristas_links_atualizacao", [("pix_inicial", "TEXT"), ("pix_pendente", "TEXT")])
    _migrar_colunas(conn, "nucleo_pedidos", _COLUNAS_PEDIDOS_NOVAS)
    # edicao_local_json: {campo: quando} editado no Planejamento em pedido sem servico (o pipeline nao regrava)
    # nasceu_sem_servico: 1 = a linha NASCEU pelo caminho sem servico do pipeline (fonte stokki) e nunca teve
    # servico; sai (NULL) quando ganha servico. So linha marcada vira pedido sem servico no pool/materializacao
    # reaberto_de_retirada_em (04/12): quando o nucleo reabriu um pedido que estava RETIRADA (voltou a ser
    # entrega). So linha marcada e sem servico pode ganhar servico NOVO com o antigo cancelado (materializar).
    _migrar_colunas(conn, "nucleo_pedidos", [("id_pool", "INTEGER"), ("edicao_local_json", "TEXT"),
                                             ("nasceu_sem_servico", "INTEGER"),
                                             ("reaberto_de_retirada_em", "TEXT")])
    _garantir_id_pool(conn)
    _migrar_colunas(conn, "nucleo_paradas", _COLUNAS_PARADAS_NOVAS)
    _migrar_colunas(conn, "nucleo_rotas", _COLUNAS_ROTAS_NOVAS)
    _migrar_colunas(conn, "nucleo_servicos", [("failed_reason_id", "INTEGER")])
    _migrar_colunas(conn, "nucleo_pedagios", [("tipo", "TEXT NOT NULL DEFAULT 'PEDAGIO'"), ("descricao", "TEXT"),
                                              ("parada_id", "INTEGER"),
                                              ("origem", "TEXT NOT NULL DEFAULT 'CAMERA'"), ("hash_visual", "TEXT"),
                                              ("fotos_esperadas", "INTEGER NOT NULL DEFAULT 1")])
    conn.execute("CREATE INDEX IF NOT EXISTS idx_nucleo_pedagios_sha ON nucleo_pedagios(sha256)")
    # Checklist de carregamento arquivado quando a rota troca de motorista (revisao 22/11, M2)
    _migrar_colunas(conn, "nucleo_carregamentos", [("rota_id_original", "INTEGER"), ("substituido_em", "TEXT")])
    conn.execute("CREATE INDEX IF NOT EXISTS idx_motoristas_agent ON motoristas(agent_id)")
    # documentos_processados é de outro módulo (documentos_pedido/), mas o
    # núcleo lê a NF do pedido por codigo_pedido a cada parada montada
    # (validacao_fotos.nfs_do_pedido) -- sem índice isso vira varredura
    # da tabela inteira por parada. Só cria se a tabela já existir.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='documentos_processados'").fetchone():
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documentos_codigo_pedido ON documentos_processados(codigo_pedido)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documentos_nf ON documentos_processados(numero_nf)")
    conn.commit()


LIMIAR_LOCK_S = 5.0   # acima disso, espera por lock ou escrita aberta vira aviso no log
_log_lock = logging.getLogger("nucleo.banco.lock")


def _quem() -> str:
    return f"pid={os.getpid()} script={os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else '?'}"


class _ConexaoVigiada(sqlite3.Connection):
    """Conexao que denuncia, no log, o DONO de um lock longo do dados.db (16/12: 90 s de lock sem
    dono achado). Dois avisos: (1) ESPERA -- um execute levou mais de LIMIAR_LOCK_S (esperou o lock, ou o comando e lento);
    (2) DONO -- uma transacao de escrita ficou aberta mais de LIMIAR_LOCK_S DEPOIS de obter o lock, ate o
    commit/rollback/close, com o primeiro comando que a abriu. Nao muda o comportamento: so mede. Cobre `conn.execute`,
    `executemany`, `commit`, `rollback`, `close` e `with conn`; `conn.cursor().execute` nao passa por aqui."""
    _escrita_desde = None
    _escrita_sql = ""

    def _abriu_escrita(self, sql: str, antes: float):
        if self.in_transaction and self._escrita_desde is None:
            self._escrita_desde = antes
            self._escrita_sql = " ".join(str(sql).split())[:120]

    def _fechou_escrita(self, como: str):
        desde, sql = self._escrita_desde, self._escrita_sql
        self._escrita_desde, self._escrita_sql = None, ""
        if desde is not None:
            segurou = time.monotonic() - desde
            if segurou > LIMIAR_LOCK_S:
                _log_lock.warning("LOCK DONO: transacao de escrita ficou aberta %.1f s ate o %s (%s); abriu com: %s",
                                  segurou, como, _quem(), sql)

    def _medir(self, nome, sql, args):
        antes = time.monotonic()
        try:
            return getattr(super(), nome)(sql, *args)
        finally:
            gasto = time.monotonic() - antes
            if gasto > LIMIAR_LOCK_S:
                _log_lock.warning("LOCK ESPERA: %s levou %.1f s, esperando o lock ou comando lento (%s): %s", nome, gasto, _quem(), " ".join(str(sql).split())[:120])
            self._abriu_escrita(sql, time.monotonic())  # conta a partir de quando o lock foi obtido

    def execute(self, sql, *args):
        return self._medir("execute", sql, args)

    def executemany(self, sql, *args):
        return self._medir("executemany", sql, args)

    def commit(self):
        try:
            return super().commit()
        finally:
            self._fechou_escrita("commit")

    def rollback(self):
        try:
            return super().rollback()
        finally:
            self._fechou_escrita("rollback")

    def close(self):
        self._fechou_escrita("close sem commit")
        return super().close()

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self._fechou_escrita("fim do with")


def abrir(caminho: Path | str) -> sqlite3.Connection:
    """Fabrica unica de conexao com o dados.db: espera ate 30 s por lock
    (os timers e os servicos da VPS escrevem no mesmo arquivo) e confirma WAL.
    Sem row_factory nem esquema: quem precisa deles usa `conectar`.
    A conexao avisa no log (logger nucleo.banco.lock) quem espera (LOCK ESPERA) e quem segura (LOCK DONO) lock > 5 s."""
    conn = sqlite3.connect(caminho, timeout=30, factory=_ConexaoVigiada)
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")  # o banco ja esta em WAL; so confirma
    return conn


def conectar(caminho: Path | str | None = None) -> sqlite3.Connection:
    """Conexao do nucleo: `abrir` + row_factory=Row, foreign keys ligadas e
    esquema garantido. `caminho` so e usado em teste; producao sempre usa DB_PATH."""
    db = Path(caminho) if caminho else DB_PATH
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = abrir(db)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    garantir_esquema(conn)
    return conn
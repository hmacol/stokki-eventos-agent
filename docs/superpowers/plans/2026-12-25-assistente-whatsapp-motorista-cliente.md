# Assistente do WhatsApp (ponte motorista-cliente) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O sistema lê os grupos de WhatsApp vinculados de motoristas e embarcadores, abre o acionamento do "Espera no cliente" a partir do texto do motorista, lê a resposta do cliente no grupo e, aos 21 minutos sem resposta, decide por regra se o motorista segue ou aguarda.

**Architecture:** Uma rotina de 1 minuto consulta o gateway OpenWA (`GET /sessions/{sessao}/messages`) só nos grupos vinculados que têm motorista em rota ou acionamento aberto. Uma IA devolve apenas uma ficha estruturada; abrir, decidir, cobrar e escrever continuam nas funções e textos fixos de `nucleo/espera_cliente*.py`. Tudo fica atrás de uma chave nova, desligada por padrão.

**Tech Stack:** Python 3.11, SQLite (`dados/dados.db`), `requests`, SDK `anthropic` (mesmo padrão de `nucleo/assistente_motorista.py`), `unittest`, systemd timer.

**Spec:** `docs/superpowers/specs/2026-12-25-assistente-whatsapp-motorista-cliente-design.md` (e a base: `docs/superpowers/specs/2026-12-18-ajuda-espera-no-cliente-design.md`).

## Global Constraints

- Base: ramo `espera-cliente` (worktree `.claude/worktrees/espera-cliente`). Trabalhar em ramo novo `assistente-whatsapp` criado a partir dele (Tarefa 1).
- **Commit, push e deploy só com pedido do Hugo.** Onde um plano normal teria "commit", aqui há "Checkpoint": testes verdes + `git status --short` só com arquivos da tarefa. Se o Hugo autorizar commits locais na largada, cada checkpoint vira um commit `Assistente WhatsApp: <o que mudou e por quê>`, só com `git add` dos arquivos da tarefa.
- `py -3.11` sempre. Testes: `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest <modulo>` da raiz do worktree. Nunca misturar `nucleo.*` com `painel_agentes`/`portal_cliente` no mesmo comando.
- Nunca ler, exibir ou editar `config.yaml`. Nada escreve na Stokki, na Vuupt ou na Lalamove.
- Nenhum teste fala com o gateway nem com a Anthropic: `listar`, `interprete` e `envios` entram como parâmetros trocáveis (padrão `envios=` de `espera_cliente_avisos`).
- **Nenhuma mensagem ao grupo do embarcador contém "cobrança" nem "reentrega"** (Hugo, 25/12).
- Só grupo vinculado é lido. Texto de mensagem só é gravado quando abriu um acionamento ou foi tratado como resposta a um.
- Código e logs sem acento onde o arquivo já segue isso; textos ao usuário com acento. Transações curtas; nada de rede com transação aberta.
- Tabela nova: conferir antes na VPS que o nome não existe (`py -3.11 .claude/scripts/vps_ler.py sql "SELECT name FROM sqlite_master WHERE name LIKE 'ouvidos%'"`).
- `MAPA_DO_SISTEMA.txt` atualizado na Tarefa 10.

## Review Focus

1. **Mensagem lida duas vezes** (cursor que se sobrepõe, gateway devolvendo repetida): não abre segundo acionamento nem responde duas vezes. Teste na Tarefa 2 (`test_mesma_mensagem_nao_volta`).
2. **Grupo lido pela primeira vez ou depois de dias sem leitura**: não processa histórico antigo; no máximo 15 minutos para trás. Teste na Tarefa 2 (`test_janela_maxima_15_min`).
3. **Motorista manda três mensagens curtas seguidas** ("to aqui" / "não querem receber" / "PS 123"): um acionamento só, e a IA recebe as três juntas. Teste na Tarefa 7 (`test_mensagens_em_sequencia_um_acionamento`).
4. **Grupo de embarcador com dois acionamentos abertos e resposta que não diz de qual**: nenhum é decidido; vai para a logística. Teste na Tarefa 8 (`test_dois_abertos_resposta_ambigua_vai_para_logistica`).
5. **Gateway fora ou lento num grupo**: os outros grupos são tratados, o cursor daquele não anda e a rodada não levanta. Teste na Tarefa 10 (`test_falha_de_leitura_num_grupo_nao_para_os_outros`).

---

## Estrutura de arquivos

| Arquivo | Responsabilidade |
|---|---|
| `integracao_openwa.py` (mod.) | `listar_mensagens`: uma consulta ao gateway |
| `nucleo/ouvidos_whatsapp.py` (novo) | Quais grupos ler, cursor, normalização, registro do que foi tratado. Sem IA, sem envio |
| `nucleo/interprete_whatsapp.py` (novo) | As duas chamadas de IA e suas fichas |
| `nucleo/espera_cliente.py` (mod.) | Motivo `duvida`, coluna `pergunta`, via `WHATSAPP`, decisão `RESPOSTA`, `regra_21`, chave nova |
| `nucleo/espera_cliente_avisos.py` (mod.) | Textos novos, assinatura, confirmação no grupo, seguir sem resposta |
| `nucleo/assistente_whatsapp.py` (novo) | Rotina: lê, chama o intérprete, aciona. `tratar_motorista`, `tratar_embarcador`, `rodar`, `main` |
| `notificar_whatsapp.py` (mod.) | Piloto por grupo e `avisar_assistente` |
| `chaves_sistema.py` (mod.) | Chave `assistente_whatsapp.ativo` |
| `nucleo/assistente_motorista.py` (mod.) | `duvida` fora dos chips do app; `acionar_espera` aceita `pergunta` |
| `nucleo/espera_cliente_rotina.py` (mod.) | Passa a regra dos 21 e o aviso dos 14 |
| `infra/stokki-assistente-whatsapp.{service,timer}` (novos) | Timer de 1 minuto |

Config nova (seção `assistente_whatsapp`, lida só com `.get`):
`numeros_equipe` (lista de telefones), `grupos_piloto` (lista de ids `...@g.us`), `modelo` (padrão `claude-haiku-5-5`), `teto_diario` (padrão 150).

---

### Task 1: Ramo de trabalho, sonda de leitura e `listar_mensagens`

**Depende do Hugo:** OK para (a) commitar no ramo `espera-cliente` o ajuste do link já feito (aviso de cobrança tirado de `portal_cliente/templates/espera.html`), (b) criar o ramo/worktree `assistente-whatsapp`, (c) rodar a sonda na VPS (uma consulta de leitura ao gateway).

**Files:**
- Modify: `integracao_openwa.py`
- Test: `test_integracao_openwa_leitura.py` (raiz, novo)

**Interfaces:**
- Produces:
  - `integracao_openwa.listar_mensagens(cfg: dict, chat_id: str, desde: datetime, max_paginas: int = 3) -> list[dict] | None`: mensagens **recebidas** (`direction != "outgoing"`) do chat com `timestamp >= desde`, **mais antigas primeiro**, itens crus do gateway. `None` quando o gateway não respondeu (em qualquer página).
  - `integracao_openwa.telefone_do_lid(cfg: dict, lid: str) -> str | None`: `GET /sessions/{sessao}/contacts/{lid}/phone` → só os dígitos de `phone`; `None` em qualquer falha.

**Sonda já feita em 25/12** (`docs/revisoes/2026-12-25-sonda-leitura-openwa.md`, ler antes de começar). Na v0.23.8: a rota é `GET /sessions/{sessao}/messages` com `chatId`, `limit` (máx. 100) e `offset`; o envelope é `{"messages": [...], "total": N}`; `since`/`direction`/`orderBy` são **ignorados**; a lista vem da mais nova para a mais antiga; `timestamp` em segundos. Por isso `listar_mensagens` pagina (`offset` 0, 100, 200… até `max_paginas`), para quando acha mensagem mais antiga que `desde` ou página incompleta, e filtra data e direção no cliente.

- [ ] **Step 1:** Criar o worktree com a skill `superpowers:using-git-worktrees`: ramo `assistente-whatsapp` a partir de `espera-cliente`. Conferir `git status --short` e `git log --oneline -3`.

- [ ] **Step 2:** (feito pelo controlador em 25/12) Sonda registrada em `docs/revisoes/2026-12-25-sonda-leitura-openwa.md`. Incluir esse arquivo no commit desta tarefa.

- [ ] **Step 3: Teste que falha** em `test_integracao_openwa_leitura.py` (com `requests.get` trocado por `unittest.mock.patch`):
  - `test_monta_a_consulta`: URL termina em `/sessions/<sessao>/messages`; params têm `chatId`, `limit=100`, `offset=0`; header `X-API-Key`.
  - `test_filtra_recebidas_e_data_e_devolve_da_mais_antiga`: página com `outgoing`, `incoming` antiga e duas `incoming` novas → só as duas novas, em ordem crescente de `timestamp`.
  - `test_pagina_ate_passar_da_data`: primeira página com 100 mensagens todas novas → pede `offset=100`; segunda página com mensagem mais antiga que `desde` → para.
  - `test_para_em_max_paginas`.
  - `test_aceita_envelope_messages_ou_lista`.
  - `test_falha_de_rede_devolve_none` (também quando falha só na segunda página); `test_sem_config_devolve_none`.
  - `test_telefone_do_lid`: URL termina em `/contacts/<lid>/phone`; `{"phone": "5511999990000"}` → `"5511999990000"`; 404 ou erro de rede → `None`.

- [ ] **Step 4:** Rodar `py -3.11 -m unittest test_integracao_openwa_leitura` → FAIL (`listar_mensagens` não existe).

- [ ] **Step 5:** Implementar `listar_mensagens` e `telefone_do_lid` em `integracao_openwa.py`, no padrão de `listar_grupos` (timeout `_TIMEOUT`, nunca levantam).

- [ ] **Step 6:** Rodar de novo → PASS. **Checkpoint.**

---

### Task 2: `nucleo/ouvidos_whatsapp.py` (grupos, cursor, normalização, registro)

**Files:**
- Create: `nucleo/ouvidos_whatsapp.py`
- Test: `nucleo/test_ouvidos_whatsapp.py`

**Interfaces:**
- Consumes: `integracao_openwa.listar_mensagens`, `integracao_openwa.telefone_do_lid`; `nucleo.grupos_motoristas._vinculos`, `_chaves_telefone`; `nucleo.atualizacao_motorista.pessoas`; tabela `embarcadores_grupos_whatsapp`; `ec.CHAVE_ASSISTENTE` (Tarefa 3; até lá, a constante `"assistente_whatsapp.ativo"` local).
- Produces:
  - `JANELA_MAX_MIN = 15`
  - `garantir_tabelas(conn) -> None`: cria `ouvidos_cursor(grupo_id TEXT PRIMARY KEY, ate TEXT NOT NULL)` e `ouvidos_mensagens(id INTEGER PK AUTOINCREMENT, wa_id TEXT UNIQUE NOT NULL, grupo_id TEXT NOT NULL, papel TEXT NOT NULL, de TEXT, nome TEXT, texto TEXT, quando TEXT NOT NULL, tratamento TEXT, motivo TEXT, espera_id INTEGER, criado_em TEXT NOT NULL)` e `ouvidos_perguntas(grupo_id TEXT PRIMARY KEY, agent_id INTEGER, rota_id INTEGER, paradas TEXT NOT NULL, motivo TEXT NOT NULL, pergunta TEXT, perguntado_em TEXT NOT NULL)` e `ouvidos_contatos(lid TEXT PRIMARY KEY, telefone TEXT NOT NULL, atualizado_em TEXT NOT NULL)`.
  - `normalizar(bruta: dict, grupo_id: str) -> dict | None` → `{"wa_id": str (de `waMessageId`, senão `id`), "grupo_id": str, "autor": str (o `author` cru), "de": str, "nome": str (de `chatName`), "texto": str (de `body`), "tipo": "texto"|"audio"|"outro", "quando": datetime (de `timestamp` em segundos, `datetime.fromtimestamp`), "citada": str (de `metadata.quotedMessage.body`, senão `""`)}`; `None` se faltar id ou data. `de` sai preenchido só quando `author` termina em `@c.us` (os dígitos); para `@lid` fica `""` até `ler_novas` resolver. `tipo`: `"texto"` se `type == "text"` e há `body`; `"audio"` se `type` ∈ {`voice`, `ptt`, `audio`} ou `mediaMimetype` começa com `audio/`; senão `"outro"`.
  - `telefone_do_autor(conn, cfg_openwa: dict, autor: str, *, resolver=integracao_openwa.telefone_do_lid) -> str`: dígitos do telefone; para `@lid` usa o cache `ouvidos_contatos` e, se faltar, chama `resolver` e grava; `""` se não resolver (não grava cache de falha).
  - `equipe(config: dict) -> set[str]`: dígitos de `assistente_whatsapp.numeros_equipe`.
  - `eh_da_equipe(de: str, config: dict) -> bool`: compara pelos últimos 10 dígitos.
  - `grupos_de_motoristas(conn, config, agora: datetime) -> list[dict]`: um item por grupo vinculado cujo motorista tem rota de hoje com `status = 'EM_ROTA'` e passa em `ec.fluxo_ligado(config, agent_id)`: `{"grupo_id", "grupo_nome", "agent_id", "rota_id", "telefones": set[str], "motorista": {"cpf","nome","agent_id"}}`.
  - `grupos_de_embarcadores(conn, config, agora) -> list[dict]`: um item por grupo vinculado com acionamento não encerrado, ou encerrado há menos de 30 min: `{"grupo_id", "grupo_nome", "esperas": list[dict]}` (cada espera como `ec.detalhe`).
  - Com `assistente_whatsapp.grupos_piloto` não vazio, as duas funções devolvem só grupos dessa lista.
  - `ler_novas(conn, cfg_openwa: dict, grupo_id: str, agora: datetime, *, listar=integracao_openwa.listar_mensagens, resolver=integracao_openwa.telefone_do_lid) -> list[dict] | None`: lê desde `max(cursor, agora - 15 min)`, tira as de `wa_id` já em `ouvidos_mensagens`, preenche `de` com `telefone_do_autor`, avança o cursor para a mais nova lida. `None` (cursor parado) se `listar` devolveu `None`.
  - `ler_janela(conn, cfg_openwa, grupo_id, desde: datetime, *, listar=..., resolver=...) -> list[dict]`: leitura normalizada e com `de` resolvido, sem cursor nem gravação em `ouvidos_mensagens` (contexto para a IA).
  - `registrar(conn, msg: dict, papel: str, tratamento: str, motivo: str = "", espera_id: int | None = None, guardar_texto: bool = False) -> None`: `INSERT OR IGNORE`; `texto` só é gravado com `guardar_texto=True`.
  - `ja_tratada(conn, wa_id: str) -> bool`.

- [ ] **Step 1: Testes que falham** (banco temporário com as tabelas mínimas, no molde de `nucleo/test_espera_cliente.py`):
  - `test_normalizar_campos`: item com os campos da sonda; `author` `"5511999990000@c.us"` → `de == "5511999990000"`; `author` `"114662960058427@lid"` → `de == ""` e `autor` preservado; `timestamp` em segundos vira `datetime`; `type == "voice"` → `"audio"`; `mediaMimetype == "audio/ogg"` → `"audio"`; `type == "unknown"` com `body` vazio → `"outro"`; `metadata.quotedMessage.body` → `citada`.
  - `test_lid_resolvido_uma_vez_e_guardado`: duas mensagens do mesmo `@lid` em rodadas diferentes chamam `resolver` uma vez só; `de` vem com o telefone.
  - `test_lid_sem_telefone_fica_vazio_e_tenta_de_novo`: `resolver` → `None`; `de == ""`; na rodada seguinte `resolver` é chamado de novo.
  - `test_mesma_mensagem_nao_volta`: `listar` devolve a mesma mensagem em duas rodadas; depois de `registrar`, a segunda `ler_novas` devolve `[]`.
  - `test_janela_maxima_15_min`: sem cursor, `listar` é chamada com `desde == agora - 15 min`; com cursor de 3 dias atrás, idem.
  - `test_cursor_nao_anda_quando_o_gateway_falha`: `listar` → `None`; `ler_novas` → `None`; cursor igual ao de antes.
  - `test_so_grupo_de_motorista_em_rota`: motorista vinculado sem rota `EM_ROTA` hoje não aparece; com rota aparece com os telefones do cadastro.
  - `test_grupos_piloto_restringe`.
  - `test_embarcador_so_com_acionamento`: grupo vinculado sem espera não aparece; com espera `ABERTA` aparece; encerrada há 31 min não; há 10 min sim.
  - `test_registrar_sem_texto_por_padrao`: `registrar(..., "NAO_E_AJUDA")` grava `texto IS NULL`; com `guardar_texto=True` grava.
  - `test_eh_da_equipe_ignora_nono_digito_e_ddi`.

- [ ] **Step 2:** `py -3.11 -m unittest nucleo.test_ouvidos_whatsapp` → FAIL.
- [ ] **Step 3:** Implementar. Datas gravadas no formato `%Y-%m-%d %H:%M:%S` (o de `espera_cliente`). `garantir_tabelas` sem `commit` dentro de transação alheia (mesmo cuidado de `ec.garantir_tabelas`).
- [ ] **Step 4:** PASS. **Checkpoint.**

---

### Task 3: `espera_cliente.py`: dúvida, via WhatsApp, resposta, regra dos 21

**Files:**
- Modify: `nucleo/espera_cliente.py`, `nucleo/assistente_motorista.py` (lista de chips e `acionar_espera`)
- Test: `nucleo/test_espera_cliente.py`, `nucleo/test_chamados_motorista.py`

**Interfaces:**
- Produces:
  - `CHAVE_ASSISTENTE = "assistente_whatsapp.ativo"`; `assistente_ligado(config) -> bool`.
  - `MOTIVOS["duvida"] = {"rotulo": "Dúvida sobre o pedido", "aciona": True, "escopo": "PEDIDO", "app": False}` (os outros motivos não ganham a chave `app`; ausente = aparece no app).
  - Coluna `pergunta TEXT` em `esperas_cliente` (migração por `PRAGMA table_info` + `ALTER TABLE` em `garantir_tabelas`).
  - `abrir(conn, chamado, parada, motivo, origem, agora, pergunta: str = "") -> list[dict]`; `motivo == "duvida"` exige `3 <= len(pergunta) <= 200`, senão `ErroEspera`.
  - `DECISOES` ganha `"RESPOSTA"`; `decidir` aceita `via == "WHATSAPP"`; `RESPOSTA` exige texto de 1 a 500 caracteres, só vale em espera de motivo `duvida`, e resulta em estado `DECIDIDA`.
  - `regra_21(conn, espera: dict) -> str`: `"LOGISTICA"` se `motivo == "duvida"`; `"SEGUIR"` se `canal == "GRUPO"`, existem em `esperas_cliente_envios` (destino `GRUPO_EMBARCADOR`, situação `enviado`, `quando >= ciclo_em`) as etapas (`AVISO` ou `REABERTURA`), `COBRANCA_1` e `COBRANCA_2`, **e** a rota tem parada em aberto fora desta espera e fora do mesmo local (`chave_local` diferente); senão `"AGUARDAR"`.
  - `vai_seguir(conn, espera) -> bool`: a mesma condição de `SEGUIR` sem exigir a `COBRANCA_2` (usada no texto dos 14 min).
  - Motivos de encerramento novos, aceitos por `encerrar`: `"RESPONDIDA"`, `"SEGUIU_SEM_RESPOSTA"`.
  - `assistente_motorista.acionar_espera(conn, chamado, motorista, parada, motivo, config, origem="MOTORISTA", pergunta="")`.

- [ ] **Step 1: Testes que falham** em `nucleo/test_espera_cliente.py`:
  - `test_duvida_exige_pergunta`; `test_duvida_grava_pergunta`.
  - `test_decidir_via_whatsapp`; `test_via_invalida_continua_recusada` (`"TELEFONE"`).
  - `test_resposta_so_em_duvida`: `RESPOSTA` em espera de motivo `nota` → `ErroEspera`.
  - `test_resposta_em_duvida_fica_decidida_com_texto_e_autor`.
  - `test_regra_21_seguir`: canal GRUPO, três envios `enviado` no ciclo, outra parada em aberto em outro endereço → `"SEGUIR"`.
  - `test_regra_21_ultima_parada_aguarda`.
  - `test_regra_21_outra_parada_no_mesmo_local_aguarda`.
  - `test_regra_21_sem_cobranca_2_enviada_aguarda`; `test_regra_21_canal_email_aguarda`.
  - `test_regra_21_duvida_vai_para_logistica`.
  - `test_migracao_cria_coluna_pergunta_em_tabela_antiga`.
  
  Em `nucleo/test_chamados_motorista.py`: `test_duvida_nao_aparece_nos_chips_do_app`.

- [ ] **Step 2:** rodar os dois módulos (um comando cada) → FAIL.
- [ ] **Step 3:** Implementar. Em `assistente_motorista`, a lista de chips filtra `m.get("app", True)`.
- [ ] **Step 4:** PASS nos dois + `nucleo.test_espera_cliente_avisos`, `nucleo.test_espera_cliente_rotina` (não podem quebrar). **Checkpoint.**

---

### Task 4: Chave nova, piloto por grupo e `avisar_assistente`

**Files:**
- Modify: `chaves_sistema.py`, `notificar_whatsapp.py`, `test_chaves_sistema.py`
- Test: `test_notificar_whatsapp_espera.py`

**Interfaces:**
- Produces:
  - Chave `assistente_whatsapp.ativo` no catálogo, grupo `_G_MOT`, padrão `False`, rótulo "Assistente do WhatsApp (motorista e cliente)", com descrição longa no dicionário de explicações: lê os grupos vinculados, abre o acionamento pelo texto do motorista, lê a resposta do cliente e aplica a regra dos 21 minutos; desligada, nada é lido.
  - `notificar_whatsapp.ORIGEM_ASSISTENTE = "assistente_whatsapp"`, teto `assistente_whatsapp.teto_diario` (padrão 150), incluída em `_enviados_hoje`/`_teto`.
  - `notificar_whatsapp.grupos_piloto(config) -> set[str]`.
  - `avisar_espera(...)`: quando `grupo_id` está em `grupos_piloto(config)`, envia no próprio grupo, sem o prefixo `[teste → …]`, mesmo com `forcar_destino_whatsapp` em número. Fora da lista, comportamento de hoje.
  - `avisar_assistente(assinatura: str, grupo_id: str, grupo_nome: str, texto: str, config: dict, modo_teste: bool = False, **kw) -> str`: mensagens do assistente que não são de uma espera (pergunta da parada, áudio, "passei para a logística"). Mesmas situações e mesma trava de `avisar_espera`; exige `espera_cliente.ativo` **e** `assistente_whatsapp.ativo` ligadas; assinatura `assistente:<assinatura>`.

- [ ] **Step 1: Testes que falham:**
  - `test_chaves_sistema.py`: o total do catálogo sobe em 1 (hoje `60` na linha 37); a chave nova nasce desligada.
  - `test_notificar_whatsapp_espera.py`: `test_grupo_piloto_envia_no_proprio_grupo_sem_prefixo`; `test_grupo_fora_do_piloto_segue_a_trava`; `test_avisar_assistente_desligado_sem_a_chave_nova`; `test_avisar_assistente_assinatura`; `test_teto_proprio_da_origem_assistente`.
- [ ] **Step 2:** rodar → FAIL. **Step 3:** implementar. **Step 4:** PASS + `py -3.11 -m unittest test_chaves_sistema`. **Checkpoint.**

---

### Task 5: `nucleo/interprete_whatsapp.py` (as duas fichas da IA)

Antes de escrever a chamada, carregar a skill `claude-api`. Seguir o padrão de `assistente_motorista._cliente_anthropic` e da chamada com `output_config={"format": {"type": "json_schema", ...}}`.

**Files:**
- Create: `nucleo/interprete_whatsapp.py`
- Test: `nucleo/test_interprete_whatsapp.py`

**Interfaces:**
- Produces:
  - `class ErroInterprete(Exception)`.
  - `MODELO_PADRAO = "claude-haiku-5-5"`; modelo em `assistente_whatsapp.modelo`.
  - `interpretar_motorista(textos: list[str], paradas: list[dict], config: dict, *, cliente=None) -> dict` → `{"ajuda": bool, "parada_id": int | None, "motivo": str, "pergunta": str}`. `paradas`: `[{"id", "ordem", "codigo", "destinatario_nome", "endereco"}]`. `motivo` ∈ chaves de `ec.MOTIVOS` (inclui `duvida`).
  - `interpretar_embarcador(textos: list[str], esperas: list[dict], config: dict, *, cliente=None) -> dict` → `{"espera_id": int | None, "tipo": "DECISAO" | "TEXTO" | "NAO_E_RESPOSTA", "decisao": "RESOLVIDO" | "AGUARDAR_15" | "AGUARDAR_30" | "RETORNAR" | None}`. `esperas`: `[{"id", "codigos", "destinatario_nome", "motivo", "pergunta"}]`.
  - Validação depois do modelo (não confia no JSON): `parada_id` fora de `paradas` → `None`; `espera_id` fora de `esperas` → `None`; `motivo` desconhecido → `"outro"`; `pergunta` cortada em 200 caracteres; `tipo == "DECISAO"` sem `decisao` válida → `"TEXTO"`.
  - Qualquer exceção do SDK, timeout (20 s, `max_retries=1`) ou JSON inválido → `ErroInterprete`.

Instruções fixas do modelo (resumo do que o texto precisa dizer; a redação fica com quem implementa): devolve só a ficha; não inventa pedido; em dúvida entre duas paradas devolve `null`; `ajuda` é `false` para saudação, "cheguei", "ok", foto sem texto; a `pergunta` é uma frase neutra em português, sem xingamento, sem nome do motorista e sem falar em cobrança; para o embarcador, "pode voltar/retornar/devolver" = `RETORNAR`, "já resolvi/vão receber" = `RESOLVIDO`, "espera/aguarda X min" = o prazo mais próximo entre 15 e 30, qualquer outra orientação = `TEXTO`, conversa que não responde ao acionamento = `NAO_E_RESPOSTA`.

- [ ] **Step 1: Testes que falham** (com `cliente` falso que devolve um JSON pronto):
  - `test_ficha_do_motorista_valida_passa`.
  - `test_parada_fora_da_rota_vira_none`.
  - `test_motivo_desconhecido_vira_outro`.
  - `test_pergunta_cortada_em_200`.
  - `test_espera_fora_da_lista_vira_none`.
  - `test_decisao_invalida_vira_texto`.
  - `test_erro_do_sdk_vira_erro_interprete`; `test_json_quebrado_vira_erro_interprete`.
- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS. **Checkpoint.**

---

### Task 6: Textos e comunicação (`espera_cliente_avisos.py`)

**Files:**
- Modify: `nucleo/espera_cliente_avisos.py`
- Test: `nucleo/test_espera_cliente_avisos.py`

**Interfaces:**
- Consumes: Tarefa 3 (`duvida`, `RESPOSTA`, `WHATSAPP`, `assistente_ligado`, `vai_seguir`).
- Produces (textos exatos):
  - `ASSINATURA = "\n\n_Assistente Fresh Log_"`: acrescentada por `_whatsapp` quando o destino é `GRUPO_EMBARCADOR` ou `GRUPO_MOTORISTA` e `ec.assistente_ligado(config)`.
  - `texto_aviso_embarcador` para `duvida`: `"❓ *Dúvida do motorista sobre o pedido*\n{linha_pedidos}\nDestinatário: {dest}\n\n\"{pergunta}\"\n\nResponda aqui no grupo."` (sem link).
  - `texto_cobranca_embarcador(espera, link, agora, avisa_saida_as: str = "")` : para `duvida`, `"⏰ *Ainda sem resposta à dúvida do motorista*\n{linha_pedidos}\n\n\"{pergunta}\"\n\nResponda aqui no grupo."`; com `avisa_saida_as`, acrescenta `"\nSem resposta até {HH:MM}, o motorista segue a rota."`.
  - `texto_decisao_motorista`: decisão com `decisao_via == "PAINEL"` troca o sujeito para a logística: `"Orientação da logística {quem}: retorno de {pedidos}. Registre a não entrega no app e siga a rota."`, `"Orientação da logística {quem}: vão receber agora {pedidos}. Aguarde mais um instante no local."`, `"Orientação da logística {quem}: aguarde mais {n} min no local ({pedidos})."`. `RESPOSTA`: `"Resposta do embarcador ({por}) sobre {pedidos}: \"{texto}\""`.
  - `texto_confirmacao_embarcador(espera) -> str`: `RESOLVIDO` → `"Entendi: resolvido com o destinatário, vão receber {pedidos}. Avisei o motorista."`; `AGUARDAR_n` → `"Entendi: aguardar mais {n} min ({pedidos}). Avisei o motorista."`; `RETORNAR` → `"Entendi: retorno da mercadoria ({pedidos}). Avisei o motorista."`; `RESPOSTA` → `"Repassei ao motorista a resposta sobre {pedidos}."`; `OUTRA` → `"Passei a orientação sobre {pedidos} para a logística."`
  - `comunicar_decisao`: com `decisao_via == "WHATSAPP"` manda também `texto_confirmacao_embarcador` no grupo do embarcador (etapa `CONFIRMACAO`); com `RESPOSTA`, depois de avisar o motorista, encerra com `"RESPONDIDA"`.
  - `comunicar_encerramento`: nada sai para `RESPONDIDA` e `SEGUIU_SEM_RESPOSTA` (as mensagens próprias já saíram).
  - `_escalar` para `duvida`: não manda o e-mail com link; o motorista lê `TEXTO_ESCALADA_DUVIDA = "O embarcador ainda não respondeu. A logística vai te orientar."`
  - `passar_para_logistica(conn, espera: dict, titulo: str, situacao: str, config: dict, *, etapa: str, envios=None) -> None`: fila do chamado + aviso no grupo da logística (usa `_fila` e `_logistica`).

- [ ] **Step 1: Testes que falham:**
  - `test_aviso_de_duvida_sem_link_com_a_pergunta`.
  - `test_cobranca_2_avisa_a_hora_da_saida` e `test_cobranca_sem_aviso_quando_nao_vai_seguir`.
  - `test_nenhum_texto_ao_embarcador_fala_em_cobranca`: para cada função de texto ao embarcador (aviso, cobrança, reabertura, encerramento, confirmação, seguiu), com todos os motivos e decisões, `assertNotIn("cobrança", t.lower())` e `assertNotIn("reentrega", t.lower())`.
  - `test_decisao_pelo_painel_fala_logistica_e_nao_embarcador` (as três decisões).
  - `test_resposta_vai_entre_aspas_com_o_nome`.
  - `test_decisao_via_whatsapp_confirma_no_grupo`; `test_decisao_via_link_nao_confirma_no_grupo`.
  - `test_resposta_encerra_respondida_sem_linha_de_encerramento`.
  - `test_assinatura_so_com_a_chave_nova` (ligada: termina com a assinatura; desligada: texto de hoje, byte a byte).
  - `test_duvida_escalada_sem_email_e_com_texto_proprio`.
- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS + `nucleo.test_espera_cliente_rotina`, e em comando separado `portal_cliente.test_link_espera` e (de dentro de `painel_agentes/`) `test_espera_painel`. **Checkpoint.**

---

### Task 7: Entrada do motorista por texto (etapa 2 do desenho)

**Files:**
- Create: `nucleo/assistente_whatsapp.py`
- Test: `nucleo/test_assistente_whatsapp_motorista.py`

**Interfaces:**
- Consumes: `ouvidos_whatsapp` (Tarefa 2), `interprete_whatsapp.interpretar_motorista` (Tarefa 5), `assistente_motorista.acionar_espera(..., origem="WHATSAPP", pergunta=...)` (Tarefa 3), `notificar_whatsapp.avisar_assistente` (Tarefa 4), `chamados` (`ch.criar_chamado`, `ch.adicionar_mensagem`, `ch.entrar_na_fila`, `ch.atualizar_chamado`).
- Produces:
  - `MIN_CONTEXTO = 10`, `MIN_RESPOSTA_PARADA = 5`, `MIN_ENTRE_AUDIOS = 60`.
  - `TEXTO_AUDIO = "Não consigo ouvir áudio. Escreva aqui ou use Ajuda no app."`
  - `TEXTO_LOGISTICA = "Passei para a logística. Eles falam com você por aqui ou pelo app."`
  - `texto_qual_parada(paradas: list[dict]) -> str`: `"Sobre qual pedido? Responda com o número:\n1. {codigo} · {destinatario}\n2. …"`.
  - `tratar_motorista(conn, grupo: dict, novas: list[dict], config: dict, agora: datetime, *, interprete=interprete_whatsapp.interpretar_motorista, avisar=notificar_whatsapp.avisar_assistente, janela=ouvidos.ler_janela, acionar=assistente_motorista.acionar_espera) -> dict` (contagens por tratamento).

Regras, na ordem, para as mensagens novas de um grupo de motorista:
1. Remetente da equipe → `registrar(..., "EQUIPE")`. Remetente que não bate com `grupo["telefones"]` → `"IGNORADA_REMETENTE"`. Nada mais acontece com elas.
2. Áudio do motorista → `"AUDIO"`; manda `TEXTO_AUDIO` se não houve outro `AUDIO` respondido nesse grupo nos últimos 60 min (assinatura `audio:<grupo_id>:<AAAAMMDDHH>`).
3. Sem texto novo do motorista → fim.
4. Há pergunta pendente em `ouvidos_perguntas` para o grupo: se algum texto novo é um número válido da lista → usa a parada e o motivo/pergunta guardados, apaga a pendência e segue para o passo 7. Pendência com mais de 5 min → apaga e vai para a logística (passo 8, motivo "não disse qual pedido").
5. Chama o intérprete com os textos do motorista dos últimos 10 min (`janela`, só os dele) e as paradas em aberto da rota. `ErroInterprete` → passo 8 com o texto cru, tratamento `"FALHA_IA"`.
6. `ajuda == False` → `"NAO_E_AJUDA"`. `parada_id is None` → grava a pendência, manda `texto_qual_parada` (assinatura `parada:<grupo_id>:<HHMM>`), `"PERGUNTOU_PARADA"`; se já havia pendência, não pergunta de novo.
7. Motivo que aciona (inclui `duvida`): reutiliza o chamado aberto do motorista para a parada (mesma consulta de `chamados_motorista`: `tipo`, `motorista_cpf`, `parada_id`, status não resolvido) ou cria (`origem="whatsapp"`, status com o assistente, `parada_id` e `rota_id` gravados), acrescenta o texto do motorista como mensagem dele no chamado e chama `acionar(...)`. Parada que já tinha espera aberta → `"ANDAMENTO"` e manda o andamento no grupo com assinatura `andamento:<espera_id>` (o `despachar` não repete em 120 min). Espera nova → `"ABRIU"`, com `guardar_texto=True` e `espera_id`.
8. Motivo que não aciona, ou queda dos passos 4/5: cria/reutiliza o chamado, `ch.entrar_na_fila`, manda `TEXTO_LOGISTICA`, `"PARA_LOGISTICA"`.

Todo `registrar` leva `motivo` em português simples (rejeição sempre com o motivo) e um `logger.info` equivalente.

- [ ] **Step 1: Testes que falham** (banco temporário com rota `EM_ROTA`, duas paradas em aberto em endereços diferentes, vínculo do grupo; `interprete`, `avisar`, `janela`, `acionar` falsos):
  - `test_remetente_que_nao_e_o_motorista_e_ignorado_sem_guardar_texto`.
  - `test_mensagem_da_equipe_e_ignorada`.
  - `test_nao_e_ajuda_nao_faz_nada`.
  - `test_motivo_que_aciona_abre_chamado_e_espera` (`acionar` chamado com `origem="WHATSAPP"`, a parada certa e o motivo; chamado com `origem == "whatsapp"`).
  - `test_duvida_leva_a_pergunta_neutra`.
  - `test_mensagens_em_sequencia_um_acionamento`: três rodadas, uma mensagem nova em cada; o intérprete recebe as três na terceira; `acionar` cria uma espera só e as outras rodadas dão `ANDAMENTO`.
  - `test_parada_desconhecida_pergunta_uma_vez`; `test_resposta_com_numero_abre_a_parada_escolhida`; `test_pergunta_sem_resposta_em_5_min_vai_para_logistica`.
  - `test_motivo_que_nao_aciona_vai_para_a_fila_e_avisa_o_motorista`.
  - `test_falha_da_ia_vai_para_logistica_com_o_texto`.
  - `test_audio_responde_no_maximo_uma_vez_por_hora`.
  - `test_reutiliza_chamado_aberto_da_parada`.
- [ ] **Step 2:** `py -3.11 -m unittest nucleo.test_assistente_whatsapp_motorista` → FAIL.
- [ ] **Step 3:** Implementar `tratar_motorista` e os auxiliares. Nenhuma chamada de rede com transação aberta.
- [ ] **Step 4:** PASS + `nucleo.test_chamados_motorista`. **Checkpoint (fim da etapa 2 do desenho).**

---

### Task 8: Leitura da resposta do cliente (etapa 3 do desenho)

**Files:**
- Modify: `nucleo/assistente_whatsapp.py`
- Test: `nucleo/test_assistente_whatsapp_embarcador.py`

**Interfaces:**
- Consumes: `interprete_whatsapp.interpretar_embarcador`; `ec.decidir`; `av.comunicar_decisao`; `av.passar_para_logistica`; `avisar_assistente`.
- Produces:
  - `TEXTO_PASSEI_LOGISTICA_CLIENTE = "Passei para a logística."`
  - `texto_ja_seguiu(espera) -> str`: `"O motorista seguiu a rota às {HH:MM}. A logística combina a nova entrega."`
  - `tratar_embarcador(conn, grupo: dict, novas: list[dict], config: dict, agora: datetime, *, interprete=..., avisar=..., envios=None) -> dict`.

Regras para as mensagens novas de um grupo de embarcador (`grupo["esperas"]` = acionamentos não encerrados ou encerrados há menos de 30 min):
1. Remetente da equipe → `"EQUIPE"`, nada acontece.
2. Só texto. Agrupa os textos novos por remetente e chama o intérprete uma vez por remetente, com as esperas do grupo. Pista da citação: se alguma mensagem do remetente tem `citada` e os códigos de pedido de **exatamente uma** espera do grupo aparecem nesse texto citado, essa é a espera, e ela vence o `espera_id` do intérprete. `ErroInterprete` → `passar_para_logistica` (título `"📝 *Mensagem do embarcador não interpretada*"`, com o texto) na espera aberta mais antiga, `"FALHA_IA"`.
3. `NAO_E_RESPOSTA` → registra sem texto, nada acontece.
4. `espera_id is None` com uma única espera em `ABERTA` → é ela. Com mais de uma → `"AMBIGUA"`: `passar_para_logistica` em cada espera aberta, com o texto, e nenhuma é decidida.
5. Espera `ABERTA`:
   - motivo `duvida` (qualquer `tipo` que não seja `NAO_E_RESPOSTA`) → `ec.decidir(decisao="RESPOSTA", texto=<texto cru, cortado em 500>, por=<nome ou número>, via="WHATSAPP")` + `av.comunicar_decisao`. Tratamento `"RESPOSTA_DUVIDA"`.
   - outros motivos, `tipo == "DECISAO"` → `ec.decidir(<decisao>, via="WHATSAPP")` + `comunicar_decisao`. `RETORNAR` vale da primeira vez, sem confirmação (Hugo, 25/12). Tratamento `"DECISAO"`.
   - outros motivos, `tipo == "TEXTO"` → `ec.decidir("OUTRA", texto=...)` + `comunicar_decisao` (o fluxo de 18/12 leva à logística). Tratamento `"OUTRA"`.
6. Espera que não está `ABERTA` (aguardando prazo, decidida, ou encerrada há menos de 30 min), ou `ec.ErroEspera("ja decidida")` na corrida: encerrada por `SEGUIU_SEM_RESPOSTA` → manda `texto_ja_seguiu` + `passar_para_logistica`; senão → `passar_para_logistica` (título `"📝 *Embarcador escreveu depois da decisão*"`) + `TEXTO_PASSEI_LOGISTICA_CLIENTE`. Tratamento `"APOS_DECISAO"`. A decisão registrada não muda.

Em todos os casos de 4 a 6 o registro leva `guardar_texto=True` e o `espera_id`.

- [ ] **Step 1: Testes que falham:**
  - `test_aguardar_15_decide_e_confirma_no_grupo` (estado `AGUARDANDO_PRAZO`, `decisao_via == "WHATSAPP"`, `decisao_por` = nome do remetente).
  - `test_retornar_vale_da_primeira_vez`.
  - `test_duvida_respondida_vai_ao_motorista_e_encerra` (`decisao == "RESPOSTA"`, `decisao_texto` = texto do cliente, encerrada `RESPONDIDA`).
  - `test_texto_livre_em_motivo_de_espera_vira_outra_e_vai_para_logistica`.
  - `test_dois_abertos_resposta_ambigua_vai_para_logistica` (as duas continuam `ABERTA`).
  - `test_um_aberto_sem_espera_id_decide_o_unico`.
  - `test_citacao_com_o_codigo_escolhe_a_espera` (dois abertos, resposta citando o aviso do PS-2 → decide só a espera do PS-2).
  - `test_mensagem_da_equipe_nao_decide`.
  - `test_nao_e_resposta_nao_guarda_texto`.
  - `test_depois_da_decisao_vai_para_logistica_e_nao_muda_a_decisao`.
  - `test_depois_de_seguir_responde_que_o_motorista_seguiu`.
  - `test_falha_da_ia_vai_para_logistica`.
- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS + `nucleo.test_espera_cliente_avisos`. **Checkpoint (fim da etapa 3).**

---

### Task 9: Regra dos 21 minutos (etapa 4 do desenho)

**Files:**
- Modify: `nucleo/espera_cliente_avisos.py`, `nucleo/espera_cliente_rotina.py`
- Test: `nucleo/test_espera_cliente_avisos.py`, `nucleo/test_espera_cliente_rotina.py`

**Interfaces:**
- Consumes: `ec.regra_21`, `ec.vai_seguir`, `ec.assistente_ligado` (Tarefa 3).
- Produces:
  - `TEXTO_SEGUIR_MOTORISTA = "Sem resposta do embarcador em 21 min sobre {pedidos}. Registre a não entrega no app e siga a rota."`
  - `texto_seguiu_embarcador(espera, agora) -> str`: `"O motorista seguiu a rota às {HH:MM}, sem resposta. A logística combina a nova entrega. {linha_pedidos} ({destinatario})"`.
  - `av.seguir_sem_resposta(conn, espera, config, *, agora=None, envios=None) -> None`: marca a escalada, chamado na fila, aviso no grupo da logística (título `"🚨 *Motorista seguiu a rota sem resposta do embarcador*"`), motorista no chat e no grupo (`TEXTO_SEGUIR_MOTORISTA`), grupo do embarcador (`texto_seguiu_embarcador`), e `ec.encerrar(..., "SEGUIU_SEM_RESPOSTA")`. Relê a espera antes de mandar ao motorista: se foi decidida no meio, não manda seguir.
  - `av.escalar(...)`: com `ec.assistente_ligado(config)` e `ec.regra_21(...) == "SEGUIR"` chama `seguir_sem_resposta`; nos outros casos, o comportamento de hoje (que já é "aguarde, a logística vai ligar").
  - `av.cobrar(...)`: na cobrança 2, com a chave nova ligada e `ec.vai_seguir(...)`, passa `avisa_saida_as = (ciclo_em + 21 min)` ao texto.

- [ ] **Step 1: Testes que falham:**
  - `test_escalar_com_outras_paradas_manda_seguir_e_encerra` (motorista recebe `TEXTO_SEGUIR_MOTORISTA` no chat e no grupo; embarcador recebe o texto de saída; logística avisada; `encerrada_motivo == "SEGUIU_SEM_RESPOSTA"`).
  - `test_escalar_ultima_parada_mantem_aguardar`.
  - `test_escalar_sem_grupo_do_embarcador_mantem_aguardar`.
  - `test_escalar_com_a_chave_nova_desligada_e_o_de_18_12` (saídas idênticas às do teste que já existe).
  - `test_escalar_acionamento_aberto_pelo_app_tambem_segue`.
  - `test_decidida_durante_a_escalada_nao_manda_seguir`.
  - `test_duvida_aos_21_vai_para_logistica_sem_seguir`.
  - `test_texto_de_seguir_nao_diz_que_o_embarcador_autorizou` (`assertNotIn("autoriz", ...)`).
  - Na rotina: `test_rotina_aos_21_aplica_a_regra`; `test_cobranca_2_leva_o_aviso_de_saida_quando_vai_seguir`.
- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS nos dois módulos. **Checkpoint (fim da etapa 4).**

---

### Task 10: Rotina de 1 minuto, timer, modo teste e mapa

**Files:**
- Modify: `nucleo/assistente_whatsapp.py`, `notificar_whatsapp.py` (`NOMES_DAS_TAREFAS`), `MAPA_DO_SISTEMA.txt`
- Create: `infra/stokki-assistente-whatsapp.service`, `infra/stokki-assistente-whatsapp.timer`
- Test: `nucleo/test_assistente_whatsapp_rotina.py`

**Interfaces:**
- Produces:
  - `rodar(config: dict, *, agora=None, modo_teste=False, conn=None, listar=None, interprete_motorista=None, interprete_embarcador=None, avisar=None, envios=None) -> dict`: `{"desligado": True}` sem abrir o banco quando `espera_cliente.ativo` ou `assistente_whatsapp.ativo` está desligada ou o gateway não está configurado; senão contagens (`grupos_lidos`, `mensagens`, um campo por tratamento, `erros`).
  - `main(argv=None) -> int` com `--modo-teste` (lê os grupos e imprime, por grupo, quantas mensagens novas e de quem; **não** chama a IA, não envia, não grava e não avança cursor).
  - Units no molde de `infra/stokki-espera-cliente.*` (`Type=oneshot`, `User=www-data`, `OnFailure=stokki-alerta-falha@%n.service`, `OnCalendar=*-*-* *:*:30` para não coincidir com a rotina da espera).
  - `NOMES_DAS_TAREFAS["assistente-whatsapp"] = "Leitura dos grupos de WhatsApp pelo assistente"` (há teste que falha se unit nova de `infra/` não tiver nome).

- [ ] **Step 1: Testes que falham:**
  - `test_desligado_com_qualquer_das_duas_chaves_desligada` (não chama `listar`).
  - `test_le_so_os_grupos_devolvidos_pelos_ouvidos`.
  - `test_falha_de_leitura_num_grupo_nao_para_os_outros` (`listar` devolve `None` para o primeiro grupo e mensagens para o segundo: o segundo é tratado, `erros == 1`, cursor do primeiro não anda).
  - `test_excecao_num_grupo_nao_para_os_outros`.
  - `test_modo_teste_nao_chama_ia_nem_envia_nem_grava`.
  - `test_unit_nova_tem_nome_simples` (ou confirmar que o teste existente de `NOMES_DAS_TAREFAS` cobre).
- [ ] **Step 2:** FAIL. **Step 3:** implementar `rodar`/`main` (um `try/except` por grupo, como a rotina da espera; `sys.stdout.reconfigure(encoding="utf-8")` no topo do `main`; esperar os envios em segundo plano como `espera_cliente_rotina._esperar_segundo_plano`).
- [ ] **Step 4:** PASS.
- [ ] **Step 5:** Atualizar `MAPA_DO_SISTEMA.txt`: módulos novos, tabelas `ouvidos_*`, timer, chave, seção de config `assistente_whatsapp`, e a armadilha "o assistente só lê grupo vinculado e só com as duas chaves ligadas".
- [ ] **Step 6: Suíte completa**, um comando por grupo:
  - `py -3.11 -m unittest nucleo.test_ouvidos_whatsapp nucleo.test_interprete_whatsapp nucleo.test_assistente_whatsapp_motorista nucleo.test_assistente_whatsapp_embarcador nucleo.test_assistente_whatsapp_rotina nucleo.test_espera_cliente nucleo.test_espera_cliente_avisos nucleo.test_espera_cliente_rotina nucleo.test_chamados_motorista nucleo.test_grupos_embarcadores nucleo.test_grupos_motoristas`
  - `py -3.11 -m unittest test_chaves_sistema test_notificar_whatsapp_espera test_integracao_openwa_leitura`
  - `py -3.11 -m unittest portal_cliente.test_link_espera`
  - de dentro de `painel_agentes/`: `py -3.11 -m unittest test_espera_painel test_chaves_painel`
  
  Tudo PASS. `py -3.11 -m py_compile` nos arquivos editados. **Checkpoint.**
- [ ] **Step 7:** Revisão do ramo inteiro com `superpowers:requesting-code-review`, com foco nos cinco itens de Review Focus e nos fracassos listados no desenho.

---

### Task 11: Piloto em produção (só com "deploy" do Hugo)

Não é código. Pré-requisito: o "Espera no cliente" em produção (etapa 1 do desenho) e este ramo deployado com a chave desligada.

- [ ] O Hugo indica: um motorista de teste (número diferente do dele, cadastrado, com grupo vinculado em `/motoristas` e `agent_id` em `espera_cliente.agentes_piloto`), um grupo de prova para o "cliente" (com um segundo aparelho que não seja o número dele) vinculado ao cliente teste em `/embarcadores`, e os números da equipe.
- [ ] O Hugo (ou a sessão, com o pedido dele) põe no config da VPS a seção `assistente_whatsapp` com `grupos_piloto` = os dois grupos e `numeros_equipe`; reinicia `motorista-api` e `portal-cliente` (o config fica congelado no processo).
- [ ] Ligar a chave em `/liberacoes` (com ela desligada o `--modo-teste` só imprime "desligado").
- [ ] Rodar `--modo-teste` como `www-data`, ainda sem o timer, e ler a saída.
- [ ] Só então instalar o timer (`deploy-vps`) e conferir `systemctl list-timers`. Daí em diante, não rodar à mão com o timer ligado (a mesma mensagem é tratada duas vezes).
- [ ] Roteiro de prova, com rota de teste `EM_ROTA`:
  0. conferir qual `type` o gateway dá para um áudio (a sonda não viu nenhum) e ajustar `normalizar` se não for `voice`/`ptt`/`audio`;
  1. motorista de teste escreve "cliente não quer receber o PS-…" → aviso no grupo de prova em até 2 min, "já acionamos" no grupo do motorista;
  2. "cliente" responde "aguarda 15 min" → confirmação no grupo de prova e orientação no grupo do motorista;
  3. nova espera sem resposta → cobranças aos 7 e 14 (a segunda com a hora de saída) e, aos 21, "siga a rota" com outra parada em aberto;
  4. repetir com a última parada → "aguarde", logística avisada;
  5. uma dúvida ("pode deixar na portaria?") → pergunta neutra no grupo de prova, resposta do "cliente" chega ao motorista entre aspas com o nome;
  6. áudio do motorista → resposta fixa, uma vez.
- [ ] Conferir em `ouvidos_mensagens` que só há texto das mensagens que abriram ou responderam acionamento, e que nenhum grupo fora do piloto tem cursor.
- [ ] Ligar para todos (esvaziar `grupos_piloto` e a trava de destino) é decisão do Hugo, depois de aprovar os textos.

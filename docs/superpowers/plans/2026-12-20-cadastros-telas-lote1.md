# Cadastros por tela, lote 1 - Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dar a cada cadastro do lote 1 uma tela propria no painel (grupo "Cadastros"), com listar, incluir, editar e excluir, historico de quem mudou, so para o nivel total.

**Architecture:** Um modulo-motor `painel_agentes/cadastros_tabelas.py` (validacao, gravacao, historico, registro das rotas) + `painel_agentes/cadastros_definicoes.py` (uma definicao curta por tabela) + um modelo de pagina compartilhado. Cada cadastro ganha URL, endpoint e item de menu proprios. `painel_agentes.py` so recebe uma chamada `registrar(...)`.

**Tech Stack:** Flask (app em `painel_agentes.py`), sqlite3, `unittest`, Jinja (`base.html`).

**Spec:** `docs/superpowers/specs/2026-12-19-cadastros-telas-design.md` (com a "Revisao 20/12" no fim: o lote caiu de 11 para 4 tabelas).

## Global Constraints

- Python sempre `py -3.11`; testes de painel rodam de dentro de `painel_agentes/` com `CHAVES_SISTEMA_IGNORAR_TELA=1`.
- Nunca ler `config.yaml`: os testes trocam `painel_agentes._carregar_config` por `{"painel_agentes": {"usuario": "u", "senha": "s"}}`.
- Nunca misturar `roteirizacao`/`nucleo` com `painel_agentes` no mesmo comando de teste.
- Rotas de escrita usam `@requer_auth` (so nivel total) e `@exige_mesma_origem`.
- Textos de tela em portugues com acento; comentarios e logs sem acento (padrao do arquivo).
- Tela nova: `url_for()` no template, nunca caminho absoluto; `ProxyFix` ja existe.
- Nao commitar nem fazer deploy: o Hugo ainda nao pediu. Nunca `git add -A`.
- Toda rota nova precisa cair em `acesso_telas.TELAS` (o teste `test_toda_rota_do_painel_cai_em_alguma_tela` cobra).

## Review Focus

1. Campo obrigatorio vazio: erro 400 com a mensagem do campo, nunca 500.
2. Valor fora das opcoes (categoria, acao_padrao, fluxo, tipo_campo): 400 com o motivo, nunca estourar o CHECK da tabela.
3. Chave repetida ao incluir: 400 "ja existe", nao sobrescreve a linha.
4. Numero digitado no formato brasileiro (`340,00`) vira `340.0`; letras viram 400.
5. Login que nao e total: pagina 403 e API 403; sem sessao a API devolve 401.

---

### Task 0: Worktree e linha de base

**Files:** nenhum arquivo do projeto.

- [ ] **Step 1:** `git fetch origin` e `git worktree add C:/wt_cadastros -b cadastros-telas origin/master`. Copiar `docs/superpowers/specs/2026-12-19-cadastros-telas-design.md` e este plano para o mesmo caminho dentro do worktree (estao sem commit no working tree principal).
- [ ] **Step 2:** No worktree, de dentro de `painel_agentes/`: `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_acesso_telas`. Expected: passa (se algum teste ja falhar na linha de base por falta de `config.yaml`, anotar quais e nao tentar consertar).
- [ ] **Step 3:** Ler `regras/corte_roteirizacao.py:65-80` (formato de data e usuario gravados), `regras/tarifa_motorista.py` e `nucleo/operacao.py` (uso de `checklist_modelo`, `motivos_ocorrencia`) e anotar: formato do carimbo de data, se algum le a tabela com cache em memoria (se sim, a tela mostra um aviso "vale a partir do proximo ciclo/reinicio").

### Task 1: Motor dos cadastros (`cadastros_tabelas.py`)

**Files:**
- Create: `painel_agentes/cadastros_tabelas.py`
- Test: `painel_agentes/test_cadastros_tabelas.py`

**Interfaces:**
- Produces:
  - `class ErroCadastro(ValueError)`
  - `@dataclass(frozen=True) class Campo(nome: str, rotulo: str, tipo: str = "texto", obrigatorio: bool = False, opcoes: tuple = (), editavel: bool = True, dica: str = "")`; `tipo` em `texto | multilinha | numero | sim_nao | opcoes | json`.
  - `@dataclass(frozen=True) class Cadastro(slug, tabela, titulo, descricao, chave, campos: tuple, ordem: str, chave_automatica=False, pode_criar=True, pode_excluir=True, carimbo_agora: tuple = (), carimbo_usuario: tuple = (), validar=None)`; `validar(dados: dict) -> None` levanta `ErroCadastro`.
  - `DB_PATH` (Path de `dados/dados.db`) e `conectar() -> sqlite3.Connection` (`row_factory=Row`, `timeout=30`).
  - `garantir_historico(conn) -> None` cria `cadastros_historico(id, tabela, chave, acao, antes, depois, usuario, em)`.
  - `listar(conn, cad) -> list[dict]`; `salvar(conn, cad, dados: dict, usuario: str, chave_original=None) -> dict` (sem `chave_original` inclui, com ela edita; a chave nunca muda na edicao); `excluir(conn, cad, chave, usuario) -> dict`; `historico(conn, cad, chave) -> list[dict]`.
  - `registrar(app, requer_auth, exige_mesma_origem, usuario_atual, cadastros) -> None`: ver Task 3.

- [ ] **Step 1: Escrever os testes do motor** (tabela temporaria `t_demo(id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL UNIQUE, tipo TEXT CHECK(tipo IN ('A','B')), valor REAL, ativo INTEGER DEFAULT 1, alterado_em TEXT)` num arquivo sqlite em `tempfile`): `test_inclui_e_lista`, `test_obrigatorio_vazio_da_erro_com_nome_do_campo`, `test_opcao_invalida_da_erro_sem_estourar_check`, `test_chave_repetida_nao_sobrescreve`, `test_numero_com_virgula_vira_float` (`"340,00"` -> `340.0`), `test_numero_com_letras_da_erro`, `test_sim_nao_aceita_true_1_on_e_grava_0_ou_1`, `test_edicao_nao_muda_a_chave`, `test_editar_linha_inexistente_da_erro`, `test_excluir_em_cadastro_sem_exclusao_da_erro`, `test_carimbos_preenchem_data_e_usuario`, `test_json_invalido_da_erro`, `test_historico_guarda_antes_e_depois_nas_tres_acoes`.
- [ ] **Step 2:** Rodar `py -3.11 -m unittest test_cadastros_tabelas` (de dentro de `painel_agentes/`). Expected: falha por modulo inexistente.
- [ ] **Step 3: Implementar** o modulo. Abordagem: normalizar cada valor por `tipo` (numero aceita virgula decimal, sim_nao vira 0/1, opcoes confere contra `Campo.opcoes`, json confere com `json.loads`), SQL parametrizado montado so com nomes de coluna vindos de `Cadastro.campos`, `sqlite3.IntegrityError` traduzido em `ErroCadastro` ("ja existe ..."), historico gravado na mesma transacao da alteracao. Data dos carimbos no formato anotado na Task 0.
- [ ] **Step 4:** Rodar os testes de novo. Expected: todos passam; `py -3.11 -m py_compile cadastros_tabelas.py`.

### Task 2: Definicoes dos 4 cadastros (`cadastros_definicoes.py`)

**Files:**
- Create: `painel_agentes/cadastros_definicoes.py`
- Test: `painel_agentes/test_cadastros_tabelas.py` (nova classe `TestDefinicoes`)

**Interfaces:**
- Consumes: `Campo`, `Cadastro`, `ErroCadastro` (Task 1).
- Produces: `CADASTROS: tuple[Cadastro, ...]` na ordem do menu, e `por_slug(slug) -> Cadastro`.

Definicoes (colunas lidas na VPS em 19-20/12; `Campo.opcoes` copia os CHECK):

| slug | tabela | chave | Regras |
|---|---|---|---|
| `motivos-ocorrencia` | `motivos_ocorrencia` | `id` (automatica) | `motivo_texto` obrigatorio; `categoria` opcoes `CLIENTE, OPERACIONAL, EMBARCADOR`; `requer_liberacao_embarcador` sim_nao; `acao_padrao` opcoes `REENVIAR_AUTOMATICO, AGUARDAR_LIBERACAO, CANCELAR`; `observacoes`; `vuupt_failed_reason_id` so leitura; `pode_excluir=False` (mais de um modulo le o motivo e nao ha como saber o que aponta para ele); ordem `motivo_texto` |
| `corte-roteirizacao` | `corte_roteirizacao_config` | `chave` | `pode_criar=False`, `pode_excluir=False`; `valor` com `validar` que exige `HH:MM` valido; `carimbo_usuario=("alterado_por",)`, `carimbo_agora=("alterado_em",)`; descricao diz que e o horario de corte da roteirizacao |
| `checklists-modelo` | `checklist_modelo` | `id` (automatica) | `fluxo` opcoes `ENTREGUE, PARCIAL, NAO_ENTREGUE`; `chave`, `rotulo` obrigatorios; `tipo_campo` opcoes `TEXTO, SELECAO, FOTO, DOCUMENTO, NUMERO`; `obrigatorio` e `ativo` sim_nao; `opcoes` json e exigido quando `tipo_campo == SELECAO`; `aviso`; `ordem` numero; `pode_excluir=False` (para sumir, `ativo=0`); ordem `fluxo, ordem`; incluir as demais colunas da tabela que o DDL completo mostrar (ler `sqlite_master` na VPS: o levantamento cortou depois de `ativo`) |
| `tarifas-motorista` | `tarifas_motorista` | `tipo_veiculo` | `nome`; `valor_base`, `km_franquia`, `valor_km_adicional` numero obrigatorio; `ativo` sim_nao; `vigencia_inicio`; `observacoes`; `carimbo_agora=("atualizado_em",)`; `pode_excluir=False` |

- [ ] **Step 1: Testes** `test_slugs_e_endpoints_unicos`, `test_cada_campo_existe_na_tabela` (compara `Campo.nome` e `chave` com `PRAGMA table_info` de uma copia do DDL de producao colada no teste, uma por tabela), `test_opcoes_dos_check_batem_com_o_ddl` (parseia o `CHECK(... IN (...))` do mesmo DDL e compara com `Campo.opcoes`), `test_corte_so_aceita_hhmm` (`"13:00"` ok; `"25:00"` e `"abc"` levantam `ErroCadastro`), `test_checklist_selecao_exige_opcoes_json`.
- [ ] **Step 2:** Rodar; Expected: falha (modulo inexistente).
- [ ] **Step 3:** Implementar `CADASTROS` e `por_slug`.
- [ ] **Step 4:** Rodar; Expected: passam. Conferir tambem contra a producao: `py -3.11 .claude/scripts/vps_ler.py sql "PRAGMA table_info(<tabela>)"` para as 4 tabelas e comparar com os campos (so leitura).

### Task 3: Rotas, pagina, acesso e menu

**Files:**
- Modify: `painel_agentes/cadastros_tabelas.py` (funcao `registrar`)
- Create: `painel_agentes/templates/cadastro_tabela.html`
- Modify: `painel_agentes/painel_agentes.py` (importar os dois modulos e chamar `registrar` uma vez, depois da definicao de `requer_auth` e `exige_mesma_origem`)
- Modify: `painel_agentes/acesso_telas.py` (4 entradas em `TELAS`, grupo `"Cadastros"`)
- Modify: `painel_agentes/templates/_menu_lateral_nav.html` (nova area `Cadastros` em `AREAS_MENU`, 4 itens, `niveis: ('total',)`, icone simples no mesmo estilo)
- Test: `painel_agentes/test_cadastros_tabelas.py` (nova classe `TestRotas`)

**Interfaces:**
- Consumes: `CADASTROS` (Task 2); `requer_auth`, `exige_mesma_origem` de `painel_agentes.py`.
- Produces, por cadastro de slug `s` (endpoint com `-` trocado por `_`): `GET /cadastros/s` (endpoint `cadastro_<s>`, HTML), `GET /api/cadastros/s` -> `{"cadastro": {titulo, descricao, chave, chave_automatica, pode_criar, pode_excluir, campos: [...]}, "itens": [...]}`, `POST /api/cadastros/s/salvar` (corpo = campos + `chave_original` opcional) -> `{"ok": true, "item": {...}}` ou `{"erro": "..."}` com 400, `POST /api/cadastros/s/excluir` (corpo `{"chave": ...}`), `GET /api/cadastros/s/historico?chave=...`. Usuario gravado = `session.get("usuario") or g.nivel_acesso` (mesmo de `api_classificacoes_pp_salvar`).

- [ ] **Step 1: Testes de rota** com `painel_agentes.app.test_client()`, `_carregar_config` trocado (ver Global Constraints), `cadastros_tabelas.DB_PATH` apontando para um sqlite temporario com as 4 tabelas criadas pelo DDL do teste da Task 2, sessao com `nivel_acesso="total"`: `test_pagina_e_api_listam`, `test_salvar_inclui_e_edita`, `test_salvar_com_erro_devolve_400_e_mensagem`, `test_nivel_operador_toma_403_em_pagina_e_api`, `test_api_sem_sessao_da_401`, `test_excluir_bloqueado_devolve_400`, `test_historico_lista_a_alteracao`, `test_origem_externa_e_recusada_no_post`. Rodar tambem `test_acesso_telas` inteiro.
- [ ] **Step 2:** Rodar; Expected: falha.
- [ ] **Step 3:** Implementar `registrar` (uma funcao de view por rota criada num laco, com `app.add_url_rule(..., endpoint=...)`; a view da pagina so renderiza o template, os dados vem pela API), as entradas de `TELAS` (padroes `^/cadastros/<slug>$` e `^/api/cadastros/<slug>(/|$)`), o grupo de menu e a chamada em `painel_agentes.py`.
- [ ] **Step 4:** Implementar `cadastro_tabela.html` seguindo o visual de `templates/classificacoes_pedidos_parados.html` (barra com busca e botao "Novo", tabela, dialogo de edicao gerado a partir de `cadastro.campos`: texto, multilinha, numero, caixa sim/nao, lista para `opcoes`; campos `editavel=False` aparecem so na lista; botao "Historico"; erro do servidor aparece no dialogo). `url_for()` para todos os enderecos de API.
- [ ] **Step 5:** Rodar `TestRotas`, `test_acesso_telas` e `py -3.11 -m py_compile` em tudo que foi editado. Expected: passam.

### Task 4: Prova na tela, mapa e fechamento

**Files:**
- Modify: `MAPA_DO_SISTEMA.txt` (secao do painel: modulos novos, rotas `/cadastros/*`, tabela `cadastros_historico`, o grupo de menu)

- [ ] **Step 1:** Subir o painel local do worktree em outra porta: de dentro de `painel_agentes/`, `py -3.11 -c "import painel_agentes; painel_agentes.app.run(host='127.0.0.1', port=8099)"`, abrir `/cadastros/tarifas-motorista` e `/cadastros/corte-roteirizacao` logado como total e conferir lista, dialogo de edicao e historico (so editar em banco de teste; o `dados.db` local e de desenvolvimento, mas nao gravar nele sem copia). Parar so o processo que voce subiu.
- [ ] **Step 2:** Atualizar o mapa. Rodar de novo `test_cadastros_tabelas` e `test_acesso_telas`.
- [ ] **Step 3:** Nao commitar. Informar ao Hugo: ramo `cadastros-telas` no worktree `C:/wt_cadastros`, o que foi testado, o que ficou de fora (as tabelas sem leitor, ver spec) e que commit/deploy dependem dele.

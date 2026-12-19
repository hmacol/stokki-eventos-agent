# Cross via Pedido de Entrada — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O cliente Cross anuncia a NF de venda como Pedido de Entrada; o PS nasce travado ("Cross: aguardando chegada"); o galpão recebe (vários PEs do mesmo grupo num caminhão), confere volumes e etiqueta; depois o sistema dá baixa no `#PE` e avança o PS na Stokki.

**Architecture:** Um módulo novo `nucleo/cross_entrada.py` guarda a regra (ligação entrada ↔ PS, quem está aguardando chegada, quem é Cross via entrada) e é a única fonte que pool, rotas, rotinas, WMS e portal consultam. O resto são pontos de encaixe pequenos nos módulos que já existem. Pós-conferência é uma fila própria atendida por um timer, atrás de chave desligada.

**Tech Stack:** Python 3.11, Flask (painel/portal), SQLite `dados/dados.db`, Playwright/HTTP Stokki (`stokki/`), unittest.

**Spec:** `docs/superpowers/specs/2026-12-18-cross-via-pedido-entrada-design.md` (commit 6883da8a). Ler antes de qualquer tarefa.

## Global Constraints

- Python **`py -3.11`** local; VPS `venv/bin/python` como `www-data`. Nunca ler/editar `config.yaml`.
- Idioma: português; comentários/logs sem acento nos arquivos que já seguem esse padrão.
- Testes: `py -3.11 -m unittest <modulo>`; suítes antigas com `CHAVES_SISTEMA_IGNORAR_TELA=1`. Testes do painel rodam de dentro de `painel_agentes/`; nunca misturar `painel_agentes` com `nucleo`/`roteirizacao` no mesmo comando.
- Códigos de pedido sempre comparados por `nucleo/prontidao_stokki.codigos_base` (trata `#PS-1`, `PS-1-R2`, `"#PS-1, #PS-2"`).
- Nenhuma escrita real na Stokki em teste: sessão falsa/injetada. Primeira escrita real (planilha do `#PE`, baixa, avanço) só no piloto e com OK do Hugo.
- Chaves novas entram em `chaves_sistema._LINHAS` com padrão **False**.
- Piloto: grupo Marchef, CNPJs `54993021000184, 16967388000134, 24747187000150, 04565018000272, 23965501000108, 12957365000198, 48654566000163, 46801656000104, 29413447000760, 48654566000325`.
- Cross antigo (fluxo `cross` sem entrada) não muda de comportamento.
- `MAPA_DO_SISTEMA.txt` atualizado no commit de cada tarefa que cria arquivo, tabela, rota, chave ou timer.
- Commit por tarefa: `Área: o que mudou e por quê`, terminando com `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Só `git add` dos arquivos da tarefa.

## Review Focus

1. **Código combinado ou reentrega no pool** (`"#PS-43354, #PS-43355"`, `#PS-43354-R1`): basta um código aguardando chegada para o item inteiro ficar travado. Teste na Tarefa 1.
2. **Entrada Cross cancelada antes da chegada**: o PS some da categoria e é cancelado; a rotina das 18:06 continua sem avançá-lo. Teste na Tarefa 6.
3. **Mesma NF já enviada como pedido comum** (`portal_envios.chave_nfe` é UNIQUE): a entrada Cross é recusada com o motivo, sem criar nada. Teste na Tarefa 6.
4. **Chegada com empresa do grupo + empresa de fora do grupo**: recusa com a mensagem atual. Teste na Tarefa 8.
5. **Finalizar a conferência duas vezes** (resposta perdida no tablet): não imprime etiqueta em dobro nem enfileira pós-conferência em dobro. Teste na Tarefa 10.

---

## Fase 1 — Ligação e trava (vai para produção sozinha; sem entrada Cross nada muda)

### Task 1: Regra central `nucleo/cross_entrada.py`

**Files:**
- Create: `nucleo/cross_entrada.py`
- Test: `nucleo/test_cross_entrada.py`

**Interfaces:**
- Produces:
  - `garantir_colunas(conn) -> None` — `ALTER TABLE` guardado em `portal_entradas`: `fluxo TEXT` (NULL = armazenagem), `envio_id INTEGER` (= `portal_envios.id`), `conferido_em TEXT`, `volumes_contados INTEGER`.
  - `codigos_aguardando_chegada(conn) -> set[str]` — códigos base (via `codigos_base`) do `portal_envios.codigo_pedido` das entradas `fluxo='cross'`, `conferido_em IS NULL`, `status != 'CANCELADO'`. Tabela ausente → `set()`.
  - `ids_stokki_via_entrada(conn) -> set[int]` — `portal_envios.id_stokki` de **toda** entrada `fluxo='cross'` (conferida ou não), não nulos.
  - `MOTIVO_AGUARDANDO = "Cross aguardando chegada da mercadoria"`
  - `separar_aguardando(itens: list[dict], aguardando: set[str], chave: str = "codigo") -> tuple[list[dict], list[dict]]` — (livres, barrados); barrado ganha `"motivo": MOTIVO_AGUARDANDO`.
  - `esta_aguardando(codigo: str | None, aguardando: set[str]) -> bool`

- [ ] **Step 1: Testes que falham** — banco em memória com `portal_entradas` (colunas mínimas `id, status`) e `portal_envios` (`id, codigo_pedido, id_stokki`):
  - `test_aguardando_so_cross_nao_conferido_nao_cancelado`: 3 entradas cross (uma conferida, uma CANCELADO, uma aberta ligada ao envio `#PS-43354`) + 1 sem fluxo → `{"PS-43354"}`.
  - `test_codigo_combinado_e_reentrega_travam`: `esta_aguardando("#PS-43354, #PS-1", {"PS-43354"})` e `esta_aguardando("#PS-43354-R1", ...)` são `True`; `"#PS-1"` é `False`.
  - `test_separar_aguardando_poe_motivo`: dois itens com chave `code`, um barrado com `motivo == MOTIVO_AGUARDANDO`.
  - `test_ids_stokki_inclui_conferidos`: entrada conferida com `id_stokki=55` aparece; entrada sem fluxo não.
  - `test_sem_tabela_devolve_vazio`.
- [ ] **Step 2:** `py -3.11 -m unittest nucleo.test_cross_entrada -v` → FAIL (módulo não existe).
- [ ] **Step 3:** Implementar as funções acima.
- [ ] **Step 4:** Mesmo comando → PASS.
- [ ] **Step 5:** Commit `Cross: regra central do Cross via Pedido de Entrada (ligacao entrada-PS e aguardando chegada)` (+ MAPA).

### Task 2: Seção "Cross: aguardando chegada" no pool

**Files:**
- Modify: `painel_agentes/planejamento_rotas.py` (onde chama `anotar_situacao_stokki`, ~l. 1169 e ~l. 1380)
- Modify: `painel_agentes/templates/planejamento_rotas.html` (`secaoDoItem` ~l. 4708, montagem do `li` ~l. 3494, blocos `lista-pool-*`)
- Test: `painel_agentes/test_pool_situacao_stokki.py`

**Interfaces:**
- Consumes: `cross_entrada.codigos_aguardando_chegada`, `esta_aguardando`.
- Produces: cada item do pool tem `aguardando_chegada: bool`; elemento `#lista-pool-cross-chegada`, título "Cross: aguardando chegada".

- [ ] **Step 1: Teste que falha** `test_pool_marca_aguardando_chegada`: pool com `PS-43354` e `PS-1`, conjunto `{"PS-43354"}` → só o primeiro com `aguardando_chegada=True`. Falha no banco vira tudo `False` (nunca derruba o pool).
- [ ] **Step 2:** `cd painel_agentes && CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_pool_situacao_stokki -v` → FAIL.
- [ ] **Step 3:** Função `anotar_aguardando_chegada(pool: list[dict], aguardando: set[str]) -> None` em `planejamento_rotas.py`, chamada junto de `anotar_situacao_stokki`. No template: `li.dataset.aguardandoChegada`, e em `secaoDoItem` a **primeira** linha passa a ser `if (li.dataset.aguardandoChegada === "1") return document.getElementById("lista-pool-cross-chegada");`. Bloco novo segue o padrão visual dos blocos de situação da Stokki; o card mostra o selo "Aguardando chegada".
- [ ] **Step 4:** Teste → PASS. Rodar a tela na porta 8099 (Playwright local, bloquear `/api/torre/**`) com pool falso e ver a seção.
- [ ] **Step 5:** Commit `Planejamento: secao Cross aguardando chegada no pool`.

### Task 3: Trava nas três portas para a rota

**Files:**
- Modify: `painel_agentes/rascunhos_rota.py` (`enviar_rascunho` ~l. 1667, `adicionar_em_rota_enviada` ~l. 2263)
- Modify: `roteirizacao/incrementar_rotas.py` (~l. 748)
- Test: `painel_agentes/test_rascunhos_rota.py`, `roteirizacao/test_incrementar_rotas.py` (criar se não existir o caso)

**Interfaces:**
- Consumes: `cross_entrada.codigos_aguardando_chegada`, `separar_aguardando`.

- [ ] **Step 1: Testes que falham:**
  - `test_enviar_rascunho_tira_cross_aguardando`: parada `PS-43354` aguardando → não vai para a Vuupt, volta com `motivo` na resposta (mesmo formato de `nao_prontas`), log com o motivo.
  - `test_adicionar_em_rota_enviada_recusa_cross_aguardando`: levanta/retorna erro com `MOTIVO_AGUARDANDO`, nada é escrito.
  - `test_incrementar_rotas_pula_cross_aguardando`: `separar_aguardando(novos, ..., chave="code")` antes de `separar_prontos`; o barrado não entra.
- [ ] **Step 2:** Rodar cada suíte (separadas) → FAIL.
- [ ] **Step 3:** Encaixar a chamada nos três pontos, logo antes da prontidão.
- [ ] **Step 4:** Suítes → PASS.
- [ ] **Step 5:** Commit `Rotas: Cross aguardando chegada nao entra em rota (envio, incremento e rota enviada)`.

### Task 4: Rotinas das 18:06 e 19h40 pulam o Cross via entrada

**Files:**
- Modify: `stokki/conferir_cross_diario.py` (`rodar`)
- Test: `stokki/test_conferir_cross_diario.py` (criar)

**Interfaces:**
- Consumes: `cross_entrada.ids_stokki_via_entrada`.
- Produces: `rodar()` devolve também `"via_entrada": int` (pulados). `rodada_cross_incremento` não muda (chama `rodar`).

- [ ] **Step 1: Teste que falha** `test_rodar_pula_pedido_via_entrada`: `sessao` falsa, `iterar_todos_pedidos` devolvendo pids 10 e 55, `ids_stokki_via_entrada → {55}`, `cc.executar` mockado → chamado só com `[10]`; resultado `via_entrada == 1`.
- [ ] **Step 2:** `py -3.11 -m unittest stokki.test_conferir_cross_diario -v` → FAIL.
- [ ] **Step 3:** Ler o conjunto uma vez no começo de `rodar` (conexão `mode=ro`, igual `embarcadores_cross`) e pular com `print` "pulado: Cross via Pedido de Entrada".
- [ ] **Step 4:** → PASS.
- [ ] **Step 5:** Commit `Cross: rotina diaria e rodada 19h40 nao avancam pedido que veio por Pedido de Entrada`.

**Marco da Fase 1:** deploy (restart `painel-agentes`). Só depois disso a chave `portal_cliente.cross_entrada.ativo` pode ser ligada (Task 14).

---

## Fase 2 — Lançamento no portal

### Task 5: Entrada Cross (linha `XD`, chave e piloto)

**Files:**
- Modify: `portal_cliente/entradas.py` (`validar_entrada`, `confirmar_entradas`, `garantir_tabelas`)
- Modify: `chaves_sistema.py` (`_LINHAS`, `_DESCRICOES`)
- Test: `portal_cliente/test_entradas.py`

**Interfaces:**
- Consumes: `nucleo.fluxo_embarcador.fluxos_do_embarcador` (`codigo_xd`, `erro_xd`, `fluxos`), `cross_entrada.garantir_colunas`.
- Produces:
  - `entradas.cross_disponivel(conn, cnpj: str, config) -> bool` — chave `portal_cliente.cross_entrada.ativo` ligada **e** (CNPJ em `portal_cliente.cross_entrada.piloto_cnpjs` **ou** chave `portal_cliente.cross_entrada.todos` ligada) **e** embarcador **não** `full_cross` em `interno.fluxos`. `interno.fluxos` não é alterado.
  - `entradas.fluxo_pela_nota(nfe: dict, config) -> str` — `"cross"` quando origem XML **e** `cnpj_freshlog(config)` não vazio **e** `destinatario_doc` (só dígitos) ≠ `cnpj_freshlog`; senão `"armazenagem"`. O cliente não escolhe (Hugo, 18/12): `confirmar_entradas` e a prévia usam `fluxo_pela_nota` quando `cross_disponivel`, e ignoram qualquer `fluxo` vindo do navegador.
  - Sem `XD`: além do erro, chamar o aviso do envio Cross (`envio_pedidos`, tabela `avisos_xd_ausente`, 1x por dia por embarcador) para o atendimento.
  - `entradas.linhas_cross(nfe: dict, codigo_xd: str) -> dict` — devolve o `nfe` com `itens_lista = [{"linha": 1, "sku": codigo_xd, "ean": "", "descricao": "Volumes Cross", "quantidade": volumes, "unidade": "VOL"}]`, `volumes = nfe["volumes"] or 1`.
  - `validar_entrada(..., fluxo: str = "armazenagem")`: com `cross` não confere catálogo dos produtos da NF, não dá o aviso de destinatário ≠ Fresh Log, exige origem XML e `codigo_xd` (sem XD → erro com `erro_xd`).
  - `confirmar_entradas` grava `fluxo` = `fluxo_pela_nota(...)` quando `cross_disponivel`, senão `NULL` (armazenagem).
  - Linhas novas em `_LINHAS`: `(_G_POR, "Cross pelo Pedido de Entrada", "portal_cliente.cross_entrada.ativo", False, "cria pedido de saída e entrada na Stokki")`, descrição: "Na aba Pedidos de Entrada, nota com destinatário diferente da Fresh Log vira Cross (clientes do piloto): nasce a entrada (volumes) e o pedido de saída travado até a conferência. Full Cross fica de fora."; e `(_G_POR, "Cross pelo Pedido de Entrada: todos os clientes", "portal_cliente.cross_entrada.todos", False, "cria pedido de saída e entrada na Stokki")`, descrição: "Desligada, só os CNPJs de piloto_cnpjs; ligada, todos os clientes, menos os de Full Cross."

- [ ] **Step 1: Testes que falham:** `test_fluxo_pela_nota_destinatario_freshlog_e_armazenagem`, `test_fluxo_pela_nota_outro_destinatario_e_cross`, `test_fluxo_pela_nota_planilha_e_armazenagem`, `test_fluxo_pela_nota_sem_cnpj_freshlog_e_armazenagem`, `test_cross_disponivel_piloto_e_todos`, `test_full_cross_fica_fora`, `test_fluxo_do_navegador_e_ignorado`, `test_linhas_cross_usa_volumes`, `test_linhas_cross_sem_volume_vira_um`, `test_validar_cross_nao_exige_catalogo_nem_destinatario`, `test_validar_cross_sem_xd_recusa_com_motivo_e_avisa`, `test_confirmar_grava_fluxo_cross_e_linha_xd`.
- [ ] **Step 2:** `py -3.11 -m unittest portal_cliente.test_entradas -v` → FAIL.
- [ ] **Step 3:** Implementar.
- [ ] **Step 4:** → PASS; rodar também `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_chaves_sistema` (onde estiver) para o catálogo.
- [ ] **Step 5:** Commit `Portal: entrada Cross com linha XD de volumes, atras de chave e piloto`.

### Task 6: Lançar a entrada Cross cria o PS ligado

**Files:**
- Create: `portal_cliente/cross_lancamento.py`
- Modify: `portal_cliente/app.py` (rota de confirmar entradas)
- Modify: `portal_cliente/entradas.py` (`cancelar_entrada`)
- Test: `portal_cliente/test_cross_lancamento.py`

**Interfaces:**
- Consumes: `envio_pedidos.confirmar_envios(conn, cnpj, itens, enviado_por, config, regra_xml, fluxos_disponiveis, sender_id, por_empresa)`; `entradas.confirmar_entradas`; `entradas.validar_entrada(..., fluxo="cross")`.
- Produces: `cross_lancamento.confirmar(conn, cnpj: str, item: dict, enviado_por: str, config: dict, ctx_envio: dict) -> dict` → `{"entrada_id", "envio_id"}`. `item` traz os campos da prévia de envio (agendamento, `entrega_escolha`, transportadora...) e `data_prevista`.

- [ ] **Step 1: Testes que falham:**
  - `test_cria_envio_cross_e_entrada_ligados`: resultado com os dois ids; `portal_entradas.envio_id == envio_id`; `portal_envios.fluxo == "cross"`.
  - `test_envio_recusado_recusa_entrada`: `confirmar_envios` levanta `ErroEnvio("... fora da área")` → nenhuma linha em `portal_entradas`, mesma mensagem para o cliente.
  - `test_nf_ja_enviada_recusa` (Review Focus 3).
  - `test_cancelar_entrada_cross_cancela_envio` (Review Focus 2): envio vai para o cancelamento que já existe no portal; `codigos_aguardando_chegada` deixa de trazê-lo.
- [ ] **Step 2:** `py -3.11 -m unittest portal_cliente.test_cross_lancamento -v` → FAIL.
- [ ] **Step 3:** Ordem: validar entrada → **copiar o temporário** (os dois `confirmar_*` apagam o temporário) → `confirmar_envios` com `fluxo="cross"` → `confirmar_entradas` com `fluxo="cross"` → gravar `envio_id`. Se a entrada falhar depois do envio, apagar a linha do envio ainda `NA_FILA` e repassar o erro.
- [ ] **Step 4: Prévia de tela para o Hugo** (feedback: tela nova → opções antes): mostrar como a aba Pedidos de Entrada fica com o tipo detectado ("Cross · destinatário: <nome>", sem seletor) e os campos da prévia de envio Cross nas notas Cross. Só seguir com o layout escolhido.
- [ ] **Step 5:** Ligar a rota do portal: nota com `fluxo_pela_nota == "cross"` (e `cross_disponivel`) vai para `cross_lancamento.confirmar`; demais seguem `confirmar_entradas`. `cross_lancamento` chama `confirmar_envios` com `fluxos_disponiveis=["cross"]` (o embarcador pode não ter `cross` em `interno.fluxos`). Testes → PASS.
- [ ] **Step 6:** Commit `Portal: entrada Cross cria o pedido de saida ligado (mesma NF)`.

### Task 7: `#PE` Cross pelo wizard de planilha + amarração

**Files:**
- Modify: `portal_cliente/enviar_entradas_stokki.py` (`processar_lote` ~l. 616)
- Modify: `portal_cliente/entradas.py` (`amarrar_recebimento` ~l. 943)
- Test: `portal_cliente/test_enviar_entradas_stokki.py`, `portal_cliente/test_entradas.py`

**Interfaces:**
- Produces: entrada `fluxo='cross'` vai para `prontos_plan` (xlsx de `portal_entrada_itens`), com `referencia = numero_nf` (preencher em `confirmar_entradas` quando cross). `amarrar_recebimento` aceita o passo 3 (referência) também para `fluxo='cross'`.

- [ ] **Step 1: Testes que falham:** `test_cross_vai_pelo_wizard_de_planilha` (simular=True: arquivo `.xlsx` com 1 linha `XDMARCHEF`, qtd = volumes); `test_amarrar_por_referencia_vale_para_cross`.
- [ ] **Step 2:** → FAIL. **Step 3:** Implementar. **Step 4:** → PASS.
- [ ] **Step 5:** Commit `Entradas: #PE Cross vai a Stokki por planilha (linha XD) e amarra pela NF`.
- [ ] **Step 6 (piloto, com OK do Hugo):** primeira entrada real da Marchef; conferir na Stokki o `#PE` com `XD` e a quantidade, e no `dados.db` da VPS a amarração. `origin_id` vazio é o ponto a provar.

---

## Fase 3 — Receber por grupo

### Task 8: Chegada aceita empresas do mesmo grupo do portal

**Files:**
- Modify: `painel_agentes/wms_chegada.py` (`abrir` ~l. 218)
- Modify: `painel_agentes/wms_chegada_avisos.py` (`_embarcador` ~l. 88)
- Test: `painel_agentes/test_wms_chegada.py`, `painel_agentes/test_wms_chegada_avisos.py`

**Interfaces:**
- Produces: `wms_chegada.grupo_do_stkkc(conn, stkkc_id) -> str | None` — `cnpj_login` de `portal_grupos` em que o CNPJ do embarcador (`interno.cnpj_embarcador` pelo `stkkc_id`) é login ou membro; sem grupo → `None`. `abrir` aceita donos diferentes quando todos têm o **mesmo** grupo não nulo. Avisos (relatório, "sua carga chegou", liberação) de chegada com mais de um dono vão para o embarcador do `cnpj_login`; o texto lista as notas por empresa.

- Produces também: `detalhe()` da chegada ganha `volumes_esperados` (soma das quantidades esperadas dos itens `XD` dos recebimentos Cross da chegada; 0 sem Cross), mostrado no cabeçalho do Receber como "N volumes esperados".

- [ ] **Step 1: Testes que falham:** `test_detalhe_soma_volumes_esperados_cross`; `test_abrir_aceita_empresas_do_mesmo_grupo`; `test_abrir_recusa_grupo_mais_empresa_de_fora` (Review Focus 4, mensagem atual); `test_abrir_recusa_grupos_diferentes`; `test_aviso_de_chegada_do_grupo_vai_para_o_login`.
- [ ] **Step 2:** `cd painel_agentes && CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_wms_chegada test_wms_chegada_avisos -v` → FAIL.
- [ ] **Step 3:** Implementar. **Step 4:** → PASS; rodar `test_link_liberacao` do portal (página pública mostra a chegada inteira).
- [ ] **Step 5:** Commit `WMS: Receber junta notas de empresas do mesmo grupo no mesmo caminhao`.

---

## Fase 4 — Conferência Cross

### Task 9: Recebimento Cross usa conferência cega e trava do Receber

**Files:**
- Modify: `nucleo/cross_entrada.py`
- Modify: `painel_agentes/painel_agentes.py` (`_wms_recebimento_usa_etapas` ~l. 7037)
- Test: `nucleo/test_cross_entrada.py`, `painel_agentes/test_wms_doca_tela.py` (ou o teste de tela de etapas que já existe)

**Interfaces:**
- Produces: `cross_entrada.recebimento_e_cross(conn, recebimento_id: int) -> bool` (entrada amarrada com `fluxo='cross'`). `_wms_recebimento_usa_etapas` devolve `True` quando `recebimento_e_cross`, independentemente de `wms.pilotos`.

- [ ] **Step 1:** `test_recebimento_e_cross` (nucleo) e `test_cross_usa_etapas_fora_dos_pilotos` (painel). **Step 2:** FAIL. **Step 3:** Implementar. **Step 4:** PASS.
- [ ] **Step 5:** Commit `WMS: recebimento Cross sempre passa pelo Receber e pela conferencia cega`.

### Task 10: Finalizar conferência Cross: sem DOCA, etiqueta, marca conferido

**Files:**
- Modify: `painel_agentes/wms_conferencia.py` (`aplicar` ~l. 233)
- Modify: `painel_agentes/painel_agentes.py` (rota de encerrar ~l. 8383)
- Modify: `nucleo/cross_entrada.py`
- Test: `painel_agentes/test_wms_conferencia.py`, `nucleo/test_cross_entrada.py`

**Interfaces:**
- Consumes: `wms_pedidos.contabilizar_enderecamento(conn, recebimento_id, item_id, quantidade, uuid)`, `expedicao_volumes.etiquetar(conn, texto, total, operador, *, confirmado=True)`.
- Produces:
  - `aplicar(..., )` em recebimento Cross: **não** chama `wms.registrar_movimento` nem `ativar_caixa`; chama só `contabilizar_enderecamento` com `uuid=f"conf-{r['uuid']}"`.
  - `cross_entrada.marcar_conferido(conn, recebimento_id: int, volumes: int) -> dict | None` — grava `conferido_em`, `volumes_contados`; devolve `{"entrada_id", "codigo_pedido", "volumes_nf", "volumes_contados"}`; idempotente (segunda chamada devolve o mesmo, sem regravar).
  - Na rota de encerrar, depois de `encerrar_recebimento` e só para Cross: `marcar_conferido` → `etiquetar(conn, codigo_pedido, volumes_contados, op, confirmado=True)` só na primeira vez → enfileirar pós-conferência (Tarefa 12) → contagem ≠ NF: aviso interno ao escritório (e-mail interno; **não** manda o relatório de faltas ao cliente nesse caso, decisão do Claude a avisar o Hugo).

- [ ] **Step 1: Testes que falham:** `test_aplicar_cross_nao_lanca_na_doca` (nenhum movimento ENTRADA; `qtd_enderecada` igual ao contado); `test_encerrar_cross_com_contagem_igual_fica_enderecado`; `test_marcar_conferido_idempotente`; `test_encerrar_duas_vezes_etiqueta_uma_vez` (Review Focus 5); `test_contagem_diferente_avisa_escritorio_sem_relatorio_ao_cliente`.
- [ ] **Step 2:** FAIL. **Step 3:** Implementar. **Step 4:** PASS (suíte `test_wms_conferencia` inteira, e `test_expedicao_volumes`).
- [ ] **Step 5:** Commit `WMS: conferencia Cross fecha sem DOCA, etiqueta os volumes contados e libera o pedido`.

### Task 11: O que o cliente vê

**Files:**
- Modify: `portal_cliente/entradas.py` (`_situacao_rotulo` ~l. 716), tela de envios do portal (rótulo de status)
- Test: `portal_cliente/test_entradas.py`

- [ ] **Step 1:** `test_rotulo_cross`: antes da conferência "Aguardando chegada"; depois "Recebido (N volumes)"; com diferença "Recebido com divergência (N de M volumes)". PS ligado aparece como "Aguardando chegada" na lista de envios enquanto `conferido_em` vazio.
- [ ] **Step 2–4:** FAIL → implementar → PASS.
- [ ] **Step 5:** Commit `Portal: situacao da entrada e do pedido Cross (aguardando chegada, recebido com volumes)`.

---

## Fase 5 — Pós-conferência (baixa do `#PE` e avanço)

### Task 12: Sonda da baixa do `#PE` (só leitura, com OK do Hugo)

Sem código de produto. Antes de construir a baixa, descobrir por que a conta provider não mostrava o botão de receber em 23/11 (ver memória `reference_stokki_recebimento_operacao`).

- [ ] **Step 1:** Pedir OK ao Hugo para uma sonda **só leitura** na área provider (cada sonda é um login que derruba a sessão anterior da provider; fazer fora das rodadas).
- [ ] **Step 2:** Abrir um `#PE` Cross do piloto em "Aguardando recebimento", ler o modal (`GET .../incoming/action/incoming/{id}`) e as ações disponíveis. Registrar o resultado na memória de referência.
- [ ] **Step 3:** Se a conta não tem a ação, parar e levar ao Hugo (permissão na Stokki). Se tem, seguir para a Tarefa 13 com a sequência de POST lida.

### Task 13: Fila de pós-conferência, baixa e avanço

**Files:**
- Create: `stokki/receber_pe.py` (baixa)
- Create: `nucleo/cross_pos_conferencia.py` (fila + worker)
- Create: `infra/cross-pos-conferencia.service`, `infra/cross-pos-conferencia.timer` (a cada 5 min, 06h–23h)
- Modify: `chaves_sistema.py`, `painel_agentes/painel_agentes.py` + `templates/wms.html` (lista "Cross recebidos" com botão "Avançar agora", nível escritório)
- Test: `stokki/test_receber_pe.py`, `nucleo/test_cross_pos_conferencia.py`

**Interfaces:**
- Produces:
  - `receber_pe.dar_baixa(sessao, id_pe: int, quantidade: int) -> tuple[bool, str]` — sequência de ações da Tarefa 12 (`receiving` → `confirm_receipt` com a quantidade do `#PE`, que é a da NF). Já recebido → `(True, "ja_recebido")`.
  - Tabela `cross_pos_conferencia(entrada_id PK, etapa TEXT, status TEXT, erro TEXT, tentativas INT, atualizado_em TEXT)`; etapas `BAIXA` → `AVANCO` → `FEITO`; status `PENDENTE|ERRO|FEITO`.
  - `enfileirar(conn, entrada_id) -> None` (idempotente; chamado pela Tarefa 10).
  - `processar(conn, sessao, config, modo_teste: bool) -> dict` — por pendente: baixa → avanço com `stokki/conferir_cross.executar([pid], confirmar=not modo_teste)` com `PERFIL.update(sku=codigo_xd, linha="", conferencia="")` (igual a `conferir_cross_diario`). Falha: `status=ERRO`, `erro` com o motivo, e-mail interno uma vez; máximo 3 tentativas.
  - Chave `(_G_GAL, "Cross recebido: baixa e avanço automáticos", "wms.cross_entrada.pos_conferencia.ativo", False, "escreve na Stokki (recebe o #PE e avança o pedido)")`. Desligada: o timer não age; a lista "Cross recebidos" no `/wms` dispara `processar` de um item só.

- [ ] **Step 1: Testes que falham:** `test_baixa_ja_recebido_e_sucesso`; `test_processar_faz_baixa_depois_avanco`; `test_falha_na_baixa_nao_avanca_e_registra_motivo`; `test_desligada_nao_processa`; `test_enfileirar_duas_vezes_um_registro`; `test_modo_teste_nao_escreve`.
- [ ] **Step 2:** FAIL. **Step 3:** Implementar. **Step 4:** PASS.
- [ ] **Step 5:** Antes do deploy: `systemctl list-timers` e `ls /etc/systemd/system/` na VPS (o Hugo pode já ter algo).
- [ ] **Step 6:** Commit `Cross: fila pos-conferencia (baixa do #PE e avanco na Stokki) atras de chave desligada`.
- [ ] **Step 7 (piloto, com OK do Hugo):** primeiro Cross conferido: "Avançar agora" pela lista, conferir `#PE` Recebido e PS em "Aguardando Transportador" na Stokki; só então o Hugo decide ligar a chave.

### Task 14: Virada do piloto (operação, sem código)

- [ ] Fase 1 em produção (marco acima).
- [ ] Conferir (só nomes, `py -3.11 .claude/scripts/config_chaves.py` na VPS) que `portal_entradas.cnpj_freshlog` existe no config de produção; sem ele nada vira Cross.
- [ ] Hugo põe `portal_cliente.cross_entrada.piloto_cnpjs` no config e liga `portal_cliente.cross_entrada.ativo` em `/liberacoes`. `interno.fluxos` da Marchef não muda.
- [ ] Depois do primeiro ciclo completo da Marchef, o Hugo decide ligar `portal_cliente.cross_entrada.todos`.
- [ ] Conferir pela skill `conferir-rodada` a primeira rodada das 18:06 depois da virada: `via_entrada` > 0 quando houver pedido, nenhum PS da Marchef avançado por ela.

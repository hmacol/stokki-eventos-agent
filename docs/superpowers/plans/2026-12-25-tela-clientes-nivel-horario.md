# Cadastros > Clientes (nível, horário e dias em lote): plano

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (ou subagent-driven-development). Passos em checkbox.

**Goal:** tela `/cadastros/clientes` para revisar nível, horário e dias de vários clientes de uma vez.

**Architecture:** módulo novo `painel_agentes/clientes_cadastro.py` (lista, salvar, rotas) e template próprio. Grava em `ajustes_complexidade_cliente` pelas funções que o botão direito já usa. O motor `cadastros_tabelas.py` não muda; só o histórico dele é reaproveitado.

**Tech Stack:** Python 3.11, Flask, SQLite, unittest, JS puro no template.

**Spec:** `docs/superpowers/specs/2026-12-25-tela-clientes-nivel-horario-design.md`

## Global Constraints
- Worktree próprio a partir de `origin/master` (`C:/wt_clientes_cadastro`, ramo `cadastros-clientes`). O spec e este plano vão junto.
- Sem commit nem push até o Hugo pedir (vale sobre o "commit por tarefa" da skill).
- Testes: de dentro de `painel_agentes/`, `py -3.11 -m unittest test_clientes_cadastro`. Sempre com banco e planilha temporários; nada de Vuupt real.
- Acesso: níveis `total`, `operador`, `logistica`. Menu na área Cadastros, endpoint `cadastro_clientes`.
- A tela não cria, não apaga e não edita nome ou endereço de cliente.

## Armadilha medida em produção (25/12, só leitura)
`clientes.cnpj` tem sempre 14 dígitos (CPF completado com zeros). `ajustes_complexidade_cliente` e `nucleo_pedidos` usam 11 ou 14, e há sobras sem o zero à esquerda (10 e 13). Juntar só por dígitos duplicaria cerca de 646 clientes, e gravar o CPF com 14 dígitos não teria efeito, porque o Planejamento procura pelo documento do pedido.

## Review Focus
1. Mesmo cliente com e sem zeros à esquerda: uma linha só, e o salvar vale para todas as formas (Tarefas 1 e 2).
2. Página aberta há tempo: alterar só o nível não desfaz horário ou dias mudados depois em outro lugar (Tarefa 2).
3. Cliente sem ajuste e com horário na planilha: salvar o nível preserva o horário da planilha (Tarefa 2).
4. Horário com início maior ou igual ao fim, ou dias vazios: recusa aquela linha com o motivo e grava as outras (Tarefa 2).
5. Vuupt fora do ar ao realocar: o cadastro fica salvo e o nome do cliente volta em `avisos` (Tarefa 2).

---

### Tarefa 1: chave do documento e lista

**Files:** Create `painel_agentes/clientes_cadastro.py`, `painel_agentes/test_clientes_cadastro.py`

**Interfaces (Produces):**
- `DB_PATH: Path` (`dados/dados.db`)
- `chave(doc: str) -> str`: só dígitos, sem zeros à esquerda.
- `formas(chave: str, vistas: set[str]) -> set[str]`: `vistas` (formas achadas em ajustes e núcleo) mais a canônica. Canônica: CPF de 11 dígitos se `len(chave) <= 11` e os dígitos verificadores de `chave.zfill(11)` conferem; senão `chave.zfill(14)`.
- `listar(caminho_planilha: str) -> list[dict]`: `{"chave","documento","nome","nivel":int,"horario_inicio","horario_fim","dias":list[int],"pedidos":int,"abertos":int,"sem_classificacao":bool}`

- [ ] **Passo 1: testes que falham.** Fixture: banco temporário com `clientes`, `nucleo_pedidos`, `ajustes_complexidade_cliente`; `mock.patch` em `clientes_cadastro.DB_PATH` e `complexidade_entrega._DB_PATH`; planilha com openpyxl (colunas `CNPJ/CPF`, `Nível`, `Horário início`, `Horário fim`). CPF de teste `012.345.678-90`.
  - `test_cpf_em_tres_formas_vira_uma_linha`: `clientes` `00001234567890`, núcleo `012.345.678-90` (2 pedidos, 1 `ABERTO`), ajuste `1234567890` → 1 linha, `pedidos == 2`, `abertos == 1`.
  - `test_formas_de_cpf_inclui_11_digitos`: `"01234567890" in formas("1234567890", set())`.
  - `test_formas_de_cnpj_completa_14`: `"09749452000160" in formas("9749452000160", set())`.
  - `test_precedencia_ajuste_planilha_padrao`: ajuste vence planilha; sem os dois, CNPJ nível 2, CPF nível 1, `00:00`–`23:59`, `dias == [0..6]`, `sem_classificacao` True.
  - `test_ordem_por_pedidos_e_nome_de_reserva`: mais pedidos primeiro; sem linha em `clientes`, nome vem de `destinatario_nome`.
- [ ] **Passo 2:** rodar; falha por módulo inexistente.
- [ ] **Passo 3: implementar.** `pedidos` e `abertos` de `nucleo_pedidos` com `excluido_em IS NULL` e `COALESCE(fluxo,'ENTREGA')='ENTREGA'`; `abertos` = status `ABERTO` ou `EM_ROTA`. Valores efetivos por `nivel_efetivo`, `horario_efetivo`, `dias_efetivos` de `regras.complexidade_entrega`, procurando a chave sem zeros em mapas também reindexados por `chave()`; com dois ajustes para a mesma chave, vale o de `atualizado_em` maior. Documento vazio fica fora.
- [ ] **Passo 4:** rodar; passa.

### Tarefa 2: salvar em lote

**Files:** Modify `painel_agentes/clientes_cadastro.py`, `painel_agentes/test_clientes_cadastro.py`

**Interfaces (Consumes):** Tarefa 1; `definir_ajuste_manual(documento, nivel, inicio, fim, dias_semana)`; `cadastros_tabelas.garantir_historico(conn)`; de `planejamento_rotas`: `_service_ids_pendentes_do_cliente`, `_sem_servico_do_cliente`, `_rascunhos_ativos_com`, `realocar_pedidos_do_cliente(documento, usuario)`; `rascunhos_rota.atualizar_nivel_horario_parada`.

**Produces:** `salvar(alteracoes: list[dict], usuario: str, caminho_planilha: str) -> dict`, com `alteracoes = [{"chave", opcionais "nivel","horario_inicio","horario_fim","dias"}]` e retorno `{"salvos": [chave], "erros": [{"chave","nome","erro"}], "avisos": [{"chave","nome","aviso"}], "realocados": int}`.

- [ ] **Passo 1: testes que falham** (as funções de `planejamento_rotas` e `rascunhos_rota` entram por mock):
  - `test_so_o_campo_alterado_muda`: ajuste com nível 1, 08:00–12:00, dias `0,1`; altera `nivel=3` → horário e dias iguais.
  - `test_sem_ajuste_preserva_horario_da_planilha`.
  - `test_grava_em_todas_as_formas`: cliente do CPF acima → linhas `01234567890` e `1234567890` ambas com o valor novo, e `nivel_efetivo("012.345.678-90", {}, carregar_ajustes_manuais()) == 3`.
  - `test_linha_invalida_nao_impede_as_outras`: `18:00`–`08:00`, `dias=[]` e `nivel=5` vão para `erros`; a linha boa vai para `salvos`.
  - `test_historico_registra_antes_depois_e_usuario`: `cadastros_historico`, tabela `ajustes_complexidade_cliente`, ação `EDITOU` (`INCLUIU` sem ajuste anterior).
  - `test_sem_mudanca_real_nao_grava`.
  - `test_atualiza_parada_de_rascunho_aberto`: mock chamado com `(rascunho_id, service_id, nivel, inicio, fim)`.
  - `test_realoca_so_quando_os_dias_diminuem`: chamado ao passar de 7 para 5 dias; não chamado ao mudar só o nível nem ao aumentar dias.
  - `test_falha_na_realocacao_vira_aviso`: mock levanta `RuntimeError`; chave em `salvos` e em `avisos`. Resumo com `falhas` não vazio também vira aviso.
- [ ] **Passo 2:** rodar; falham.
- [ ] **Passo 3: implementar.** Por cliente: ler o atual (mesma regra da lista), mesclar só as chaves presentes, validar (nível em `NIVEIS_VALIDOS`; `HH:MM` e início < fim, mas só quando o horário veio na alteração; dias não vazios em 0..6), `definir_ajuste_manual` em cada forma, histórico, rascunhos, realocação. Falha em rascunho também vira `avisos`. Importar `planejamento_rotas` dentro da função. Documento da realocação: a forma canônica.
- [ ] **Passo 4:** rodar; passa.

### Tarefa 3: rotas, acesso e menu

**Files:** Modify `painel_agentes/clientes_cadastro.py`, `painel_agentes/painel_agentes.py` (junto do registro de `cadastros_tabelas`), `painel_agentes/acesso_telas.py` (`TELAS`), `painel_agentes/templates/_menu_lateral_nav.html` (área `Cadastros`), test.

**Produces:** `registrar(app, requer_auth, exige_mesma_origem, usuario_atual, caminho_planilha)` onde `caminho_planilha: () -> str` lê `config["complexidade_entrega"]["planilha"]`. `GET /cadastros/clientes` (`cadastro_clientes`), `GET /api/cadastros/clientes` → `{"itens": [...]}`, `POST /api/cadastros/clientes/salvar` com `{"alteracoes": [...]}`.

- [ ] **Passo 1: testes que falham**, carregando o app como em `test_clientes_agenda_tela.py`: nível `logistica` recebe 200 na página e na lista; `leitura` e sem login não recebem 200; POST sem `Origin` recebe 403; `alteracoes` que não é lista recebe 400.
- [ ] **Passo 2:** rodar; falham (404).
- [ ] **Passo 3: implementar.** `requer_auth(niveis=("total","operador","logistica"))`. Em `TELAS`: `("cadastro_clientes", "Clientes", "Cadastros", [r"^/cadastros/clientes$", r"^/api/cadastros/clientes(/|$)"])`. Item de menu com os mesmos níveis, título `Nível de dificuldade, horário e dias de cada cliente`.
- [ ] **Passo 4:** `py -3.11 -m unittest test_clientes_cadastro test_acesso_telas test_menu_fixadas test_cadastros_tabelas`; passa.

### Tarefa 4: tela, conferência no navegador e mapa

**Files:** Create `painel_agentes/templates/cadastro_clientes.html` (estende `base.html`, estilo de `cadastro_tabela.html`); Modify `MAPA_DO_SISTEMA.txt`.

- [ ] **Passo 1: implementar** o que o spec descreve em "A tela". Detalhes decididos:
  - URLs por `url_for`; nomes inseridos com `textContent`.
  - Busca ignora acento e pontuação do documento. 100 linhas por vez, botão `Mostrar mais`.
  - Alteradas ficam num mapa por `chave` que sobrevive a filtro e busca; valor devolvido ao original sai do mapa. Linha alterada fica destacada.
  - Barra de lote aplica só os campos preenchidos nela, nas marcadas.
  - `Salvar N alterações` envia em blocos de 25, mostra o progresso, mantém pendentes as linhas com erro (motivo na linha) e lista os avisos.
  - `confirm()` antes de salvar quando algum cliente perde dias, dizendo quantos clientes e que os pedidos em dia fechado saem das rotas.
  - `beforeunload` com alteração pendente.
- [ ] **Passo 2: navegador.** Painel em `127.0.0.1:8099` no worktree, com config falso e banco local, Playwright: filtrar, editar na linha, aplicar em lote em 2 linhas, salvar, recarregar e ver os valores. Screenshot para o Hugo.
- [ ] **Passo 3:** linha em `MAPA_DO_SISTEMA.txt` para a tela e o módulo.
- [ ] **Passo 4:** repetir os testes da Tarefa 3 e `py -3.11 -m py_compile` nos arquivos Python tocados.

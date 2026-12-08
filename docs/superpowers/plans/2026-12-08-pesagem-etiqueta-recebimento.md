# Pesagem + etiqueta por unidade no recebimento: plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pesar cada unidade no recebimento, imprimir na hora a etiqueta com o peso na Elgin L42 PRO e mostrar ao embarcador, no portal, o peso total por SKU de cada pedido (com download).

**Architecture:** O peso mora na caixa (`wms_caixas.peso_kg`). Uma "pesada" cria a caixa, enfileira a etiqueta (a fila vira registro) e registra a caixa no rascunho da conferência cega, numa rota só. Uma ponte local no PC Windows do galpão imprime o PDF pelo SumatraPDF e, depois, lê a balança. O portal lê os pesos das caixas conferidas na saída, casando pelo código do pedido.

**Tech Stack:** Python 3.11, Flask (painel e portal), SQLite, Pillow (etiqueta), openpyxl (já usado no portal), `http.server` + SumatraPDF (ponte), pyserial (etapa 2), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-08-pesagem-etiqueta-recebimento-design.md`

## Global Constraints

- Python **sempre `py -3.11`**; PowerShell 5.1 (sem `&&`); prefira Bash para encadear.
- Português em código, comentários, commits e respostas; comentários e logs **sem acento** nos arquivos que já seguem esse padrão (os módulos `wms_*.py` seguem).
- **Commit e push só quando o Hugo pedir.** Nunca `git add -A`/`.`; só os arquivos da tarefa. Outras sessões editam este working tree: `git status --short` antes de editar e antes de commitar.
- Trabalhar num **ramo/worktree isolado** `pesagem-recebimento` (skill `superpowers:using-git-worktrees`).
- Não escrever na Stokki/Vuupt; não mexer em `config.yaml`; nada de envio real de e-mail/WhatsApp.
- A NF vem em **kg** (Hugo, 08/12): a caixa pesada tem `qtd_un = peso_kg` (a conferência soma kg e compara com a NF). O `peso_kg` continua gravado (etiqueta e portal). Isso é uma linha só, em `registrar_pesada`.
- Etiqueta de caixa **10×5** com a calibração atual da Elgin L42 (`orientacao`/`margem`/`desloc` do config da VPS; não mudar a calibração).
- Teste de `wms_*`: da raiz, `py -3.11 -m unittest painel_agentes.test_<modulo> -v`. Teste de `portal_cliente`: `py -3.11 -m unittest portal_cliente.test_<modulo> -v`. Nunca misturar `painel_agentes` com `nucleo`/`roteirizacao` no mesmo comando. Suítes antigas com `CHAVES_SISTEMA_IGNORAR_TELA=1`.
- Código de pedido: comparar sempre com `nucleo.normalizacao.normalizar_codigo`.
- Atualizar `MAPA_DO_SISTEMA.txt` quando criar arquivo/rotina (Task 12).

## Review Focus

1. **Soma em kg x NF em kg:** a soma das pesadas vira a quantidade recebida; diferença de balança (ex.: 24,98 kg x 25 kg na NF) aparece como divergência na finalização. Esperado: a divergência aparece com os números certos, sem travar (Task 2 testa a soma; a tolerância, se o Hugo quiser, fica fora deste plano).
2. **Toque duplo / resposta perdida:** o mesmo `uuid` nunca gera 2 caixas nem 2 etiquetas (Task 2).
3. **Ponte fora do ar ou impressora sem papel:** a caixa e o trabalho ficam `PENDENTE` com "Reimprimir"; reimprimir não cria caixa nova (Tasks 2, 5, 7).
4. **Portal:** caixa cancelada, caixa parcial (`caixa_inteira = 0`) e pedido ainda não conferido **não somam** peso; embarcador A nunca vê pedido do B (Tasks 9, 10).
5. **Peso digitado:** vírgula decimal ("1,25"), zero, negativo, texto, `NaN`/infinito e fora da faixa do produto são recusados com mensagem (Tasks 2, 7).

---

### Task 0: Ramo isolado

- [ ] **Step 1:** Criar o worktree/ramo `pesagem-recebimento` a partir de `origin/master` (skill `superpowers:using-git-worktrees`). Rodar `git status --short` na raiz original e anotar o que é de outra sessão: não levar nada disso.
- [ ] **Step 2:** No worktree, rodar `py -3.11 -m unittest painel_agentes.test_wms_conferencia painel_agentes.test_wms_etiqueta_produto -v`. Esperado: passam (linha de base).

---

## ETAPA 1: entrada com peso digitado e impressão pela ponte

### Task 1: Colunas de dados (peso da caixa, marca e faixa do produto)

**Files:**
- Modify: `painel_agentes/wms_caixas.py` (`garantir_tabelas`, migração aditiva de `wms_caixas`)
- Modify: `painel_agentes/wms.py` (migração aditiva de `wms_produtos` junto das de `temp_min`/`temp_max`, ~linha 191; nova função ao lado de `definir_temperatura`, ~linha 594)
- Modify: `painel_agentes/painel_agentes.py` (rota nova ao lado da de temperatura)
- Test: `painel_agentes/test_wms_pesagem_dados.py` (novo)

**Interfaces:**
- Produces: colunas `wms_caixas.peso_kg REAL NULL`, `wms_caixas.uuid_pesada TEXT NULL` (índice único parcial onde não nulo); `wms_produtos.pesar_entrada INTEGER NOT NULL DEFAULT 0`, `peso_min_kg REAL NULL`, `peso_max_kg REAL NULL`.
- Produces: `wms.definir_pesagem(conn, produto_id: int, pesar_entrada: bool, peso_min_kg=None, peso_max_kg=None) -> dict` (devolve o produto). Regras: min e max juntos ou nenhum; ambos `> 0` e finitos; `min <= max`; `pesar_entrada False` zera a faixa.
- Produces: `POST /api/wms/produtos/<int:produto_id>/pesagem` com `{pesar_entrada, peso_min_kg, peso_max_kg}`, mesmo nível de acesso e `exige_mesma_origem` da rota de temperatura.

- [ ] **Step 1: Write the failing tests** em `test_wms_pesagem_dados.py` (banco temporário como em `test_wms_conferencia.py`): `test_colunas_novas_existem_e_migracao_e_idempotente` (conectar duas vezes não falha); `test_definir_pesagem_grava_flag_e_faixa`; `test_faixa_so_com_min_e_max_juntos`; `test_faixa_recusa_zero_negativo_nan_e_min_maior_que_max`; `test_desligar_zera_a_faixa`; `test_sincronizacao_com_a_stokki_nao_apaga_a_marca` (rodar a função de upsert de produto que a sincronização usa, localizada com `Grep "INSERT.*wms_produtos"` em `painel_agentes/`, sobre um produto já marcado; a marca e a faixa continuam).
- [ ] **Step 2:** Rodar `py -3.11 -m unittest painel_agentes.test_wms_pesagem_dados -v`. Esperado: FALHA (colunas/função não existem).
- [ ] **Step 3:** Implementar as migrações no mesmo estilo `PRAGMA table_info` + `ALTER TABLE` tolerando "duplicate column" (modelo: `wms.py:174-197`); implementar `definir_pesagem` e a rota. Se o teste de sincronização falhar, ajustar o upsert para **não** tocar nas colunas novas (como já faz com `temperatura`).
- [ ] **Step 4:** Rodar o teste do Step 2. Esperado: PASSA. Rodar também `py -3.11 -m unittest painel_agentes.test_wms_conferencia -v` (nada quebrou).
- [ ] **Step 5: Commit (só quando o Hugo pedir)**
  `git add painel_agentes/wms_caixas.py painel_agentes/wms.py painel_agentes/painel_agentes.py painel_agentes/test_wms_pesagem_dados.py` · `git commit -m "WMS: peso da caixa e marca de pesagem na entrada no cadastro do produto"`

### Task 2: Pesada = criar caixa + registrar na conferência

**Files:**
- Modify: `painel_agentes/wms_caixas.py` (`criar_caixas` ganha `peso_kg` e `uuid_pesada` opcionais)
- Modify: `painel_agentes/wms_conferencia.py` (função nova `registrar_pesada`)
- Test: `painel_agentes/test_wms_pesada.py` (novo)

**Interfaces:**
- Consumes: Task 1 (colunas, `pesar_entrada`, faixa); `wms_conferencia.registrar_caixa(conn, recebimento_id, item_id, serial)` e `_item_aberto`.
- Produces: `wms_caixas.criar_caixas(conn, *, produto_id, lote, validade, qtd_un, quantidade, operador=None, peso_kg: float | None = None, uuid_pesada: str | None = None) -> dict`. `peso_kg`/`uuid_pesada` só valem com `quantidade == 1` (senão `ErroWMS`); o título do trabalho na fila vira `"<descricao> · pesada <peso formatado> kg"`.
- Produces: `wms_conferencia.registrar_pesada(conn, recebimento_id: int, item_id: int, peso_kg, uuid: str, lote: str, validade, operador: dict | None = None) -> dict` devolvendo `{"serial": str, "impressao_id": int, "duplicado": bool, "peso_kg": float, "item": {"quantidade": float, "caixas": int}}`.
- Regras de `registrar_pesada`: aceita `peso_kg` numérico ou texto com vírgula ("1,25"); recusa zero/negativo/não finito/texto; recusa produto sem `pesar_entrada`; recusa fora de `peso_min_kg`/`peso_max_kg` com mensagem dizendo a faixa; `uuid` obrigatório; lote/validade seguem a regra do produto (`controla_validade`); recebimento tem de estar `ESPERADO`. Mesmo `uuid` de novo: devolve a caixa existente com `duplicado=True` **sem criar caixa nem trabalho novo** e completa o registro no rascunho se ele tinha ficado pela metade (queda entre as duas transações).

- [ ] **Step 1: Write the failing tests**: `test_pesada_cria_caixa_com_peso_e_conta_na_conferencia` (caixa `IMPRESSA`, `qtd_un == 1.25`, `peso_kg == 1.25`, trabalho `CAIXA` `PENDENTE` na fila, `totais()` do item = 1 caixa); `test_mesmo_uuid_nao_duplica_caixa_nem_etiqueta` (2 chamadas → 1 caixa, 1 trabalho, `duplicado=True`); `test_uuid_duplicado_completa_rascunho_se_faltava` (apagar a linha do rascunho e repetir); `test_aceita_virgula_decimal`; `test_recusa_zero_negativo_nan_inf_e_texto`; `test_recusa_fora_da_faixa_com_mensagem`; `test_recusa_produto_sem_pesar_entrada`; `test_recusa_recebimento_encerrado`; `test_validade_obrigatoria_quando_produto_controla`.
- [ ] **Step 2:** Rodar `py -3.11 -m unittest painel_agentes.test_wms_pesada -v`. Esperado: FALHA.
- [ ] **Step 3:** Implementar. `registrar_pesada` chama `criar_caixas(..., quantidade=1, qtd_un=peso_kg, peso_kg=..., uuid_pesada=uuid)` e depois `registrar_caixa`; a busca por `uuid_pesada` vem antes da criação.
- [ ] **Step 4:** Rodar o Step 2 e depois `test_wms_caixas`, `test_wms_conferencia`, `test_wms_etiqueta_produto` (regressão de `criar_caixas`). Esperado: tudo PASSA.
- [ ] **Step 5: Commit (só quando o Hugo pedir)** com os 3 arquivos acima: `"WMS: pesada cria a caixa com peso e conta na conferencia cega"`.

### Task 3: Cancelar uma pesada errada

**Files:**
- Modify: `painel_agentes/wms_conferencia.py` (`cancelar_pesada`)
- Modify: `painel_agentes/wms_fila_impressao.py` (`cancelar_trabalho`)
- Test: `painel_agentes/test_wms_pesada.py`

**Interfaces:**
- Produces: `wms_fila_impressao.cancelar_trabalho(conn, impressao_id: int) -> dict`: `PENDENTE -> CANCELADO`, com commit; já `IMPRESSO` fica como está (a etiqueta física existe); inexistente → `ErroWMS`.
- Produces: `wms_conferencia.cancelar_pesada(conn, recebimento_id: int, item_id: int, serial: str, operador: dict | None = None) -> dict`: remove **só** a linha dessa caixa do rascunho, chama `wms_caixas.cancelar_caixa(conn, serial, "Pesagem cancelada na conferencia", operador=operador)` e cancela o trabalho da fila se ainda pendente. Recusa caixa que não é desse recebimento/item ou que já saiu da situação `IMPRESSA`.

- [ ] **Step 1: Write the failing tests**: `test_cancelar_pesada_tira_so_aquela_caixa` (3 pesadas, cancelar a 2ª → totais = 2, as outras intactas); `test_caixa_cancelada_nao_vai_pra_doca_no_aplicar` (cancelar e rodar `aplicar` não levanta erro e não lança a caixa); `test_cancelar_marca_trabalho_pendente_como_cancelado`; `test_cancelar_trabalho_ja_impresso_mantem_impresso`; `test_recusa_caixa_de_outro_item`.
- [ ] **Step 2:** Rodar os testes. Esperado: FALHA.
- [ ] **Step 3:** Implementar.
- [ ] **Step 4:** Rodar `py -3.11 -m unittest painel_agentes.test_wms_pesada painel_agentes.test_wms_conferencia -v`. Esperado: PASSA.
- [ ] **Step 5: Commit (só quando o Hugo pedir)**: `"WMS: cancelar uma pesada errada sem apagar a linha inteira"`.

### Task 4: Etiqueta com o peso em destaque

**Files:**
- Modify: `painel_agentes/wms_etiqueta_produto.py` (`desenhar_etiqueta_produto`, `gerar_pdf_caixas`)
- Test: `painel_agentes/test_wms_etiqueta_produto.py`

**Interfaces:**
- Produces: `formatar_peso(kg: float) -> str` → `"1,250 kg"` (3 casas, vírgula, sempre "kg" minúsculo na função; a arte põe em maiúsculas).
- `desenhar_etiqueta_produto(dados)` aceita `dados["peso_kg"]`: com peso, mostra o valor **grande** e legível a ~1 m; sem peso a arte é idêntica à de hoje (as etiquetas existentes não mudam). `gerar_pdf_caixas` passa `caixa["peso_kg"]`. O QR **não muda** (continua `FL|SKU|LOTE|VAL|SERIAL`).

- [ ] **Step 1: Write the failing tests**: `test_formatar_peso` (`1.25 → "1,250 kg"`, `12 → "12,000 kg"`, `0.05 → "0,050 kg"`); `test_arte_sem_peso_nao_mudou` (a imagem de uma caixa sem `peso_kg` é byte a byte a mesma de antes: gerar antes de mexer e guardar o hash esperado, ou comparar com chamada sem a chave); `test_arte_com_peso_difere_e_cabe_na_midia` (tamanho continua `wms._LARGURA_PX × wms._ALTURA_PX`); `test_pdf_de_caixa_com_peso_gera_pagina`; `test_qr_continua_o_mesmo_com_peso` (`conteudo_qr` idêntico).
- [ ] **Step 2:** Rodar `py -3.11 -m unittest painel_agentes.test_wms_etiqueta_produto -v`. Esperado: os novos FALHAM.
- [ ] **Step 3:** Implementar. O layout fino (posição do peso entre a validade e a faixa preta, ou ao lado) é do implementador; validar olhando a imagem salva no scratchpad. Peso longo ("123,456 kg") não pode estourar a largura (usar `wms._ajustar_fonte`).
- [ ] **Step 4:** Rodar o Step 2 inteiro. Esperado: PASSA, inclusive os antigos.
- [ ] **Step 5: Commit (só quando o Hugo pedir)**: `"Etiqueta de caixa: peso em destaque quando a caixa foi pesada"`.

### Task 5: Rotas da pesada

**Files:**
- Modify: `painel_agentes/painel_agentes.py` (ao lado de `api_wms_conferencia_caixa`, ~linha 8015, usando `_wms_conferencia_chamar`)
- Test: `painel_agentes/test_wms_pesada_rotas.py` (novo, com o `app.test_client()` como os outros `test_wms_*_tela`/rotas; consultar `test_wms_doca.py` para o padrão de login/operador)

**Interfaces:**
- Consumes: Tasks 2 e 3.
- Produces:
  - `POST /api/wms/recebimentos/<int:recebimento_id>/conferencia/itens/<int:item_id>/pesada` body `{uuid, peso_kg, lote, validade}` → JSON de `registrar_pesada` + `pdf_url` (`/api/wms/pesadas/pdf/<impressao_id>`). Usa `_wms_exige_uuid_do_aparelho`.
  - `POST /api/wms/recebimentos/<int:recebimento_id>/conferencia/itens/<int:item_id>/pesada/cancelar` body `{serial}`.
  - `GET /api/wms/pesadas/pdf/<int:impressao_id>`: PDF do trabalho `CAIXA` (usa `wms_etiqueta_produto.gerar_pdf_caixas` com a **mesma** leitura de `orientacao`/`margem`/`desloc` do config usada na rota da fila, `painel_agentes.py:~8800-8825`: extrair a leitura para um helper e reaproveitar nas duas rotas, sem copiar). Recusa trabalho que não seja `CAIXA` ou que não seja de pesada.
  - `POST /api/wms/pesadas/impresso` body `{impressao_id}` → `wms_fila_impressao.marcar_impresso(conn, id, nome_do_operador)` (só `CAIXA`).
- Todas: `@requer_auth(niveis=_NIVEIS_WMS)`, `@exige_mesma_origem` nos POST, operador exigido, trava de chegada via `_wms_conferencia_chamar`.

- [ ] **Step 1: Write the failing tests**: `test_pesada_devolve_serial_e_pdf_url`; `test_pesada_sem_login_e_401`; `test_pesada_repetida_devolve_duplicado`; `test_pdf_da_pesada_e_pdf_valido`; `test_pdf_recusa_trabalho_de_volume`; `test_impresso_marca_o_trabalho`; `test_cancelar_pesada_rota`; `test_erro_de_faixa_volta_como_json_de_erro_400`.
- [ ] **Step 2:** Rodar `py -3.11 -m unittest painel_agentes.test_wms_pesada_rotas -v` (de dentro de `painel_agentes/` se o import do app exigir). Esperado: FALHA.
- [ ] **Step 3:** Implementar as rotas e o helper de config do PDF.
- [ ] **Step 4:** Rodar o Step 2 e `test_wms_conferencia`, `test_wms_pesada`. Esperado: PASSA. Se a rota da fila (`/etiquetas/fila`) tiver teste, rodar também.
- [ ] **Step 5: Commit (só quando o Hugo pedir)**: `"WMS: rotas da pesada (criar, cancelar, PDF e marcar impresso)"`.

### Task 6: Ponte do galpão (impressão)

**Files:**
- Create: `ponte_galpao/ponte_galpao.py`
- Create: `ponte_galpao/config.yaml.exemplo` (e `.gitignore` do `config.yaml` da pasta, como o `print_agent/`)
- Create: `ponte_galpao/criar_tarefa_ponte_galpao.ps1` (modelo: `print_agent/criar_tarefa_print_agent.ps1`; `schtasks /Create` sem admin, **na entrada do Windows do usuário**; `.ps1` com BOM)
- Test: `ponte_galpao/test_ponte_galpao.py`

**Interfaces:**
- Produces: servidor HTTP em `127.0.0.1:<porta>` (padrão 8765, no config) com:
  - `GET /saude` → `{ok: true, impressora, versao}`.
  - `POST /imprimir` corpo = bytes do PDF, cabeçalho `X-Token`; chama `imprimir_pdf(caminho, impressora)` que roda `SumatraPDF.exe -print-to "<impressora>" -silent <arquivo>` (mesmo caminho do `print_agent`: `%LOCALAPPDATA%\SumatraPDF\SumatraPDF.exe`); responde `{ok: true}` ou `{ok: false, erro}` (HTTP 500 com a mensagem).
  - `OPTIONS` (pré-voo): `Access-Control-Allow-Origin` só para as origens do config (`https://app.freshhub.com.br`, e `http://127.0.0.1:8099` para teste), `Access-Control-Allow-Private-Network: true`, `Access-Control-Allow-Headers: X-Token, Content-Type`.
- Regras: token obrigatório e comparado com `hmac.compare_digest`; origem fora da lista → 403; PDF deve começar por `%PDF` e ter no máximo 5 MB; só escuta `127.0.0.1`; log em arquivo sem o token; sem segredo no repositório (token e nome da impressora no `config.yaml` local).

- [ ] **Step 1: Write the failing tests** (função de impressão trocada por um falso): `test_saude_ok`; `test_imprimir_sem_token_401`; `test_imprimir_token_errado_401`; `test_imprimir_origem_nao_permitida_403`; `test_imprimir_corpo_que_nao_e_pdf_400`; `test_imprimir_pdf_chama_impressora_configurada` (o falso recebe o nome da Elgin e o caminho de um arquivo com os bytes); `test_imprimir_falha_da_impressao_vira_500_com_mensagem`; `test_preflight_responde_private_network_e_origem_certa`; `test_arquivo_temporario_apagado_depois`.
- [ ] **Step 2:** Rodar `py -3.11 -m unittest ponte_galpao.test_ponte_galpao -v`. Esperado: FALHA.
- [ ] **Step 3:** Implementar com `http.server.ThreadingHTTPServer` (sem dependência nova na etapa 1). Reconfigurar `sys.stdout` para UTF-8 no topo.
- [ ] **Step 4:** Rodar o Step 2. Esperado: PASSA.
- [ ] **Step 5 (manual, no PC do galpão, com o Hugo):** instalar o SumatraPDF (`winget install --id SumatraPDF.SumatraPDF -e`), copiar `config.yaml.exemplo` para `config.yaml` com o nome **exato** da impressora no Windows, iniciar a ponte e mandar um PDF de etiqueta de teste: `curl -X POST --data-binary @etiqueta.pdf -H "X-Token: ..." http://127.0.0.1:8765/imprimir`. Esperado: a Elgin imprime sem janela, 10×5 sem corte. **Não colar o token no chat.**
- [ ] **Step 6: Commit (só quando o Hugo pedir)** com os arquivos de `ponte_galpao/`: `"Ponte do galpao: impressao direta na Elgin L42 PRO"`.

### Task 7: Tela da pesada no Conferir Recebimento

**Files:**
- Modify: `painel_agentes/templates/wms.html` (a tela da conferência por item, perto das chamadas `/conferencia/itens/...` nas linhas ~1556, ~1684 e ~1798)
- Test: `painel_agentes/test_wms_pesada_tela.py` (novo; no estilo de `test_wms_doca_tela.py`)

**Interfaces:**
- Consumes: rotas da Task 5; ponte da Task 6. O `bootstrap`/dados do recebimento passam a trazer, por item, `pesar_entrada`, `peso_min_kg`, `peso_max_kg` (acrescentar onde a tela já recebe o produto do item; usar o campo do produto de `wms.obter_produto`).
- Comportamento: item cujo produto tem `pesar_entrada` troca o bloco de contagem por: campo **Peso (kg)** numérico (aceita vírgula), lote/validade como hoje, botão **Etiquetar** (desabilitado sem peso válido), lista das pesadas deste item com **Cancelar** (só a última não impressa ou qualquer uma com confirmação) e **Reimprimir**. A conferência continua **cega** (nada da quantidade esperada).
- Fluxo do botão: `POST .../pesada` com `uuid()` novo por toque → `fetch(pdf_url)` → `POST` ao `http://127.0.0.1:<porta>/imprimir` (`X-Token`) → se `ok`, `POST /api/wms/pesadas/impresso`. Se a ponte falhar (rede, 401, 500): mostrar o motivo em português, deixar a pesada na lista como **"não impressa"** com **Reimprimir** (repete o `fetch` do PDF + ponte, **sem** nova pesada). Impedir toque duplo (botão travado até a resposta).
- Configuração da ponte: pequeno diálogo "Impressora do galpão" guarda `urlPonte` e `tokenPonte` em `localStorage` deste PC (não vão ao servidor).

- [ ] **Step 1: Write the failing tests** (a tela com o endpoint da ponte simulado, como os ensaios existentes): `test_botao_etiquetar_so_com_peso_valido`; `test_virgula_vira_ponto_no_envio`; `test_toque_duplo_envia_uma_vez`; `test_ponte_fora_do_ar_deixa_reimprimir_sem_nova_pesada`; `test_produto_sem_marca_continua_com_a_contagem_antiga`; `test_conferencia_cega_nao_mostra_esperado`; `test_cancelar_pesada_atualiza_a_contagem`.
- [ ] **Step 2:** Rodar `py -3.11 -m unittest painel_agentes.test_wms_pesada_tela -v`. Esperado: FALHA.
- [ ] **Step 3:** Implementar na tela, reaproveitando `api()`, `uuid()` e o teclado numérico (`abrirTeclado`) já existentes.
- [ ] **Step 4:** Rodar o Step 2 e `test_wms_doca_tela`, `test_wms_conferencia`. Esperado: PASSA.
- [ ] **Step 5 (manual):** painel local **em outra porta** (`py -3.11 -c "import painel_agentes; painel_agentes.app.run(host='127.0.0.1', port=8099)"`, de dentro de `painel_agentes/`), banco de desenvolvimento, ponte local ligada: pesar 3 peças, cancelar 1, derrubar a ponte e reimprimir. Esperado: 2 caixas na contagem, nenhuma duplicada, etiquetas saem na Elgin.
- [ ] **Step 6: Commit (só quando o Hugo pedir)**: `"Galpao: tela de pesagem e etiqueta direta no Conferir Recebimento"`.

### Task 8: Marcar o produto como "pesar na entrada" no cadastro

**Files:**
- Modify: `painel_agentes/templates/wms.html` (ao lado do campo de temperatura do produto; achar com `Grep "temperatura" painel_agentes/templates/wms.html`)
- Test: `painel_agentes/test_wms_pesada_tela.py`

**Interfaces:**
- Consumes: `POST /api/wms/produtos/<id>/pesagem` (Task 1).
- Comportamento: interruptor "Pesar na entrada" + campos "Peso mínimo (kg)" e "Peso máximo (kg)" (opcionais, ambos ou nenhum); salvar chama a rota e mostra o erro dela em português; o nível de acesso é o mesmo de quem edita temperatura.

- [ ] **Step 1: Write the failing tests**: `test_interruptor_grava_pela_rota`; `test_faixa_com_so_um_lado_mostra_erro`; `test_desligar_limpa_os_campos`.
- [ ] **Step 2:** Rodar. Esperado: FALHA. **Step 3:** Implementar. **Step 4:** Rodar. Esperado: PASSA.
- [ ] **Step 5: Commit (só quando o Hugo pedir)**: `"Galpao: marca Pesar na entrada e faixa de peso no cadastro do produto"`.

---

## ETAPA 2: leitura da balança Urano (bloqueada até chegar a balança e o manual do protocolo)

### Task 9: Leitura da balança na ponte e no campo de peso

**Files:**
- Modify: `ponte_galpao/ponte_galpao.py` (`GET /peso`), `ponte_galpao/config.yaml.exemplo` (porta COM, baud, paridade)
- Create: `ponte_galpao/balanca.py` (`interpretar_quadro`, `ler_peso`)
- Modify: `painel_agentes/templates/wms.html` (campo de peso preenchido pela ponte)
- Test: `ponte_galpao/test_balanca.py`, `painel_agentes/test_wms_pesada_tela.py`

**Interfaces:**
- Produces: `balanca.interpretar_quadro(dados: bytes) -> dict | None` → `{"kg": float, "estavel": bool}` (ou `None` se o quadro for ruído); `balanca.ler_peso(porta: str, **serial) -> dict` (usa `pyserial`, timeout curto, devolve o último quadro válido). `GET /peso` (mesmas regras de token/origem) → `{ok, kg, estavel}`.
- **Pré-requisito do Hugo:** manual do protocolo da Urano + a balança + o cabo RS-232 com adaptador USB. Sem isso, **não implementar `interpretar_quadro` por palpite**: parar e pedir os quadros reais (capturar 20 leituras com um terminal serial).
- Tela: com a ponte respondendo `/peso`, o campo de peso se preenche sozinho a cada ~300 ms, mas o botão **Etiquetar só libera com `estavel == true`**; peso digitado à mão continua sempre possível; ponte sem balança cai para digitação sem travar a tela.

- [ ] **Step 1: Write the failing tests** com os quadros reais capturados: um quadro estável, um instável, um zerado, lixo; `GET /peso` com leitor falso.
- [ ] **Step 2:** Rodar. Esperado: FALHA. **Step 3:** Implementar. **Step 4:** Rodar. Esperado: PASSA.
- [ ] **Step 5 (manual):** com a Urano ligada, pesar um peso conhecido de ~1 kg. Esperado: leitura bate com o visor; peça mexendo no prato nunca libera o botão.
- [ ] **Step 6: Commit (só quando o Hugo pedir)**: `"Ponte do galpao: leitura da balanca Urano"`.

---

## ETAPA 3: portal do cliente

### Task 10: Peso por pedido e por SKU (módulo do portal)

**Files:**
- Create: `portal_cliente/pesos_pedido.py`
- Test: `portal_cliente/test_pesos_pedido.py`

**Interfaces:**
- Produces: `pesos_por_pedido(conn, codigos: list[str]) -> dict[str, dict]` onde a chave é `normalizar_codigo(codigo)` e o valor é `{"total_kg": float, "caixas": int, "skus": [{"sku": str, "descricao": str, "caixas": int, "peso_kg": float}]}`; pedido sem peso conferido **não aparece** no resultado.
- Regra do SQL (leitura): `wms_pedidos.codigo_ps` ↔ `wms_separacao_itens.pedido_id` com `etapa IN ('CONFERIDA','EXPEDIDA')` e `caixa_inteira = 1` ↔ `wms_caixas` (`peso_kg IS NOT NULL`, `situacao <> 'CANCELADA'`) ↔ `wms_produtos` (SKU). Código com vários pedidos ("PS-1, PS-2") é separado e cada parte consultada. O portal **não importa** o código do WMS (padrão de `lotes_cliente.py`): só SQL de leitura em `dados/dados.db`, que **tolera tabela ausente** (`_tem_tabela`) devolvendo `{}`.
- O módulo **não decide quem pode ver o quê**: recebe só códigos que a rota já filtrou como do cliente logado (Task 11).

- [ ] **Step 1: Write the failing tests** (banco temporário com as tabelas mínimas): `test_soma_peso_por_sku_do_pedido`; `test_pedido_nao_conferido_nao_aparece`; `test_caixa_cancelada_nao_soma`; `test_caixa_parcial_nao_soma`; `test_peso_nulo_ignorado`; `test_codigo_com_hash_e_minusculo_casa`; `test_servico_com_dois_pedidos`; `test_tabelas_ausentes_devolvem_vazio`; `test_expedida_tambem_conta`.
- [ ] **Step 2:** Rodar `py -3.11 -m unittest portal_cliente.test_pesos_pedido -v`. Esperado: FALHA.
- [ ] **Step 3:** Implementar. **Step 4:** Rodar. Esperado: PASSA.
- [ ] **Step 5: Commit (só quando o Hugo pedir)**: `"Portal: peso por pedido e SKU lido das caixas conferidas"`.

### Task 11: Rotas, coluna e download no portal

**Files:**
- Modify: `portal_cliente/app.py` (rotas ao lado de `exportar_xlsx`, ~linha 2035)
- Modify: `portal_cliente/templates/acompanhamento.html` (coluna e botão; colunas em ~linha 283)
- Test: `portal_cliente/test_pesos_pedido_api.py` (novo; padrão de `test_alterar_entrega_api.py` e `test_acesso_travas.py`)

**Interfaces:**
- Consumes: `pesos_pedido.pesos_por_pedido` (Task 10); a mesma montagem de pedidos de `api_dia`/`exportar_xlsx` (`dados.montar_dia` / `dados.montar_janela`, `_data_da_query`, `_dias_da_query`) como **única fonte da autorização**: só os códigos da lista do cliente logado vão para `pesos_por_pedido`.
- Produces:
  - `GET /api/pesos` (mesmos parâmetros de período de `/api/dia`) → `{"tem_peso": bool, "pedidos": {codigo: {total_kg, skus: [...]}}}`; `tem_peso` falso esconde a coluna para quem não usa pesagem.
  - `GET /exportar-pesos.xlsx` (mesmos parâmetros): uma linha por **pedido × SKU**: Pedido, NF, Destinatário, Data, SKU, Descrição, Caixas, Peso total (kg); aba nomeada pelo período; cabeçalho em negrito; larguras e `freeze_panes` como em `exportar_xlsx`; `login de grupo` ganha a coluna Empresa. Nome do arquivo `pesos_<cnpj>_<periodo>.xlsx`.
  - Tela: coluna **"Peso (kg)"** (total do pedido; traço se não houver) visível só com `tem_peso`; clicar abre a lista **SKU → caixas → kg** daquele pedido; botão **"Baixar pesos"** ao lado da exportação atual.
- Todas com `@requer_cliente`.

- [ ] **Step 1: Write the failing tests** (montagem de pedidos substituída por dados fixos): `test_api_pesos_devolve_so_pedidos_do_cliente` (embarcador B com peso nunca aparece para o A); `test_api_pesos_sem_login_redireciona_ou_401`; `test_tem_peso_falso_quando_nada_conferido`; `test_xlsx_tem_uma_linha_por_pedido_e_sku_e_total_certo` (abrir com `openpyxl` e conferir células); `test_xlsx_respeita_periodo`; `test_xlsx_grupo_tem_coluna_empresa`; `test_pedido_sem_peso_nao_entra_no_xlsx`.
- [ ] **Step 2:** Rodar `py -3.11 -m unittest portal_cliente.test_pesos_pedido_api -v`. Esperado: FALHA.
- [ ] **Step 3:** Implementar rotas e tela. Número no portal em formato brasileiro (`1.234,567`); na planilha, número real (não texto).
- [ ] **Step 4:** Rodar o Step 2 e `portal_cliente.test_acesso_travas`. Esperado: PASSA.
- [ ] **Step 5 (manual):** portal local em outra porta com banco de desenvolvimento e 2 pedidos com pesos; abrir a coluna, o detalhe e o arquivo no Excel. Esperado: totais conferem com a soma das etiquetas.
- [ ] **Step 6: Commit (só quando o Hugo pedir)**: `"Portal: peso por pedido e SKU com download para o embarcador"`.

### Task 12: Mapa, aviso de piloto e fechamento

**Files:**
- Modify: `MAPA_DO_SISTEMA.txt` (entradas de `wms_conferencia` pesada, `ponte_galpao/`, `portal_cliente/pesos_pedido.py`, rotas novas, e a armadilha "NF em kg x peças")
- Create: `docs/revisoes/2026-12-08-pesagem-etiqueta-recebimento.md` (o que mudou, riscos, como provar), se esse for o hábito para features do galpão (`ls docs/revisoes | tail`)

- [ ] **Step 1:** Atualizar o mapa e a revisão. Incluir o **aviso**: o produto marcado "Pesar na entrada" deve ter `unidade` kg e NF/pedido em kg; `qtd_un` da caixa = peso (saldo do galpão desse produto fica em kg).
- [ ] **Step 2:** Rodar tudo: `py -3.11 -m unittest painel_agentes.test_wms_pesagem_dados painel_agentes.test_wms_pesada painel_agentes.test_wms_conferencia painel_agentes.test_wms_etiqueta_produto -v`, depois `painel_agentes.test_wms_pesada_rotas painel_agentes.test_wms_pesada_tela` (de dentro de `painel_agentes/`, em comandos separados), `ponte_galpao.test_ponte_galpao`, `portal_cliente.test_pesos_pedido portal_cliente.test_pesos_pedido_api`. `py -3.11 -m py_compile` nos `.py` editados. Esperado: tudo PASSA.
- [ ] **Step 3: Commit (só quando o Hugo pedir)**: `"Docs: mapa e revisao da pesagem no recebimento"`.
- [ ] **Step 4:** **Deploy não faz parte deste plano.** Só com pedido explícito do Hugo ("deploy"), pela skill `deploy-vps`; a ponte é instalada à mão no PC do galpão (Task 6, Step 5).

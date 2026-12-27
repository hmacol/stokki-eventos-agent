# Push "sua rota mudou" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** edição de rota enviada feita no painel manda push (Expo) ao motorista, agrupado por rota em 30 s.

**Architecture:** módulo novo `nucleo/push_motorista.py` com fila em memória por rota (`threading.Timer` reiniciável), envio HTTP à Expo e registro em `nucleo_push_enviados`. Os pontos do painel que chamam `roteirizacao/edicao_rota.py` chamam `push_motorista.avisar(...)` depois do `ok`. Liga/desliga pela chave nova do catálogo.

**Tech Stack:** Python 3.11, `requests`, SQLite (`nucleo.banco.abrir`), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-19-push-rota-mudou-design.md`

## Global Constraints
- Chave `api_motorista.push_rota_mudou.ativo`, grupo Motoristas, padrão `False`, efeito externo "notificação no celular dos motoristas".
- Espera de agrupamento: `ESPERA_S = 30`.
- URL `https://exp.host/--/api/v2/push/send`; mensagem com `sound: "default"`, `priority: "high"`, `data: {"vuupt_route_id": <id>}`.
- Título "Sua rota mudou"; textos exatos na Task 1.
- `avisar` nunca levanta e não bloqueia; banco só por `nucleo.banco.abrir`, transação curta, NUNCA aberta durante o POST.
- Só gente no painel dispara (não `nucleo/carregamento.py`, não `roteirizacao/fechar_pedido.py`).

## Review Focus
- Rota sem motorista (agent_id None) ou rota fora do núcleo → nada sai, sem exceção (test_sem_motorista_nao_envia).
- Troca de motorista + pedido tirado na mesma janela → quem entrou recebe só "Você recebeu a rota", não dois avisos (test_troca_e_mudanca_juntas).
- Token que não é Expo (vazio, lixo) → SEM_TOKEN, não POST (test_token_invalido).
- Troca só do carro (agent_id igual) → nenhum aviso (test do gancho em rascunhos_rota).
- Falha de rede/HTTP 500 da Expo → ERRO registrado, nada levanta (test_erro_rede_registra).

---

### Task 1: módulo de push + chave

**Files:**
- Create: `nucleo/push_motorista.py`, `nucleo/test_push_motorista.py`
- Modify: `chaves_sistema.py` (`_LINHAS` logo depois de "Chegada para carregamento obrigatória"; `_DESCRICOES`), `test_chaves_sistema.py:37` (59 → 60)

**Interfaces:**
- Produces: `avisar(vuupt_route_id: int, tipo: str, agent_id: int | None = None, quantidade: int = 1) -> None`,
  `tipo` ∈ `TIPOS = ("pedido_saiu", "pedido_entrou", "ordem", "rota_cancelada", "motorista_saiu", "motorista_entrou")`
  (`motorista_*` exigem `agent_id`; os outros usam o motorista atual da rota no núcleo).
  `disparar_agora(vuupt_route_id: int) -> None` (cancela o timer e envia já; usado por teste).
  Pontos de injeção p/ teste: `_enviar_http(mensagens: list[dict]) -> list[dict]` (tickets da Expo), `_config()` → dict, `_db_path()` → Path.

Texto (corpo):
- Genérico, partes na ordem, unidas por ", ": "N pedido(s) saiu/saíram", "N pedido(s) entrou/entraram", "a ordem das paradas mudou" →
  `"Rota {nome}: {partes}. Abra o app para ver."`
- `rota_cancelada` (vence o genérico): `"A rota {nome} foi cancelada."`
- `motorista_saiu`: `"A rota {nome} não é mais sua."`; `motorista_entrou`: `"Você recebeu a rota {nome}."`
- `{nome}` = `nucleo_rotas.nome` (linha de maior id daquele `vuupt_route_id`), senão `#{vuupt_route_id}`.

No disparo: chave desligada → registra DESLIGADO por destinatário calculado (sem POST). Destinatários: cada agent de `motorista_saiu`/`motorista_entrou` com seu texto; o genérico vai ao `agent_id` atual da rota no núcleo, só se ele não estiver em nenhum dos dois conjuntos. Token = `motoristas.push_token` (`agent_id`, `ativo = 1`); válido só se começar com `ExponentPushToken[` ou `ExpoPushToken[`. Ticket `{"status":"error","details":{"error":"DeviceNotRegistered"}}` → `UPDATE motoristas SET push_token = NULL`.

Tabela (criada no próprio módulo, `CREATE TABLE IF NOT EXISTS`):
`nucleo_push_enviados(id INTEGER PRIMARY KEY AUTOINCREMENT, criado_em TEXT, vuupt_route_id INTEGER, agent_id INTEGER, resumo TEXT, titulo TEXT, corpo TEXT, status TEXT, detalhe TEXT)`; `status` ∈ ENVIADO | SEM_TOKEN | ERRO | DESLIGADO.

- [ ] **Step 1: testes que falham** em `nucleo/test_push_motorista.py` (banco temporário com `motoristas`, `nucleo_rotas`; `_enviar_http` falso que guarda as mensagens; chave via `_config`):
  - `test_agrupa_tres_mudancas_num_aviso`: avisar(7,"pedido_saiu") ×2 + avisar(7,"ordem"); `disparar_agora(7)` → 1 POST, corpo `"Rota R7: 2 pedidos saíram, a ordem das paradas mudou. Abra o app para ver."`, status ENVIADO.
  - `test_timer_reinicia`: com `ESPERA_S` = 0.2, duas chamadas a 0.1 s → um envio só depois de ~0.3 s.
  - `test_troca_de_motorista_dois_avisos`: saiu(agent 10) + entrou(agent 11) → 2 mensagens com os textos exatos.
  - `test_troca_e_mudanca_juntas`: entrou(11) + pedido_saiu, rota com agent 11 no núcleo → 1 mensagem só ("Você recebeu a rota R7.").
  - `test_rota_cancelada`, `test_sem_motorista_nao_envia`, `test_token_invalido` (SEM_TOKEN, 0 POST), `test_chave_desligada` (DESLIGADO, 0 POST), `test_device_not_registered_apaga_token`, `test_erro_rede_registra` (`_enviar_http` levanta → ERRO, nada propaga), `test_avisar_nunca_levanta` (tipo inválido → só log).
- [ ] **Step 2:** `cd /c/wt_push && py -3.11 -m unittest nucleo.test_push_motorista` → FAIL (módulo não existe).
- [ ] **Step 3:** implementar `nucleo/push_motorista.py` e a chave no catálogo.
- [ ] **Step 4:** `py -3.11 -m unittest nucleo.test_push_motorista` e `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_chaves_sistema nucleo.test_chaves_motoristas` → OK.

### Task 2: ganchos no painel + mapa

**Files:**
- Modify: `painel_agentes/rascunhos_rota.py` (troca ~995: só se `agent_id != rascunho["agent_id"]`, saiu(antigo, se havia) + entrou(novo, se há); tirar ~2206 e ~2529: `rota_cancelada` se `resultado["rota_cancelada"]` senão `pedido_saiu`; incluir ~2316: `pedido_entrou`; reordenar ~2389: `ordem`, depois de gravar no núcleo), `painel_agentes/expedicao.py` (~493, mesma regra do tirar), `painel_agentes/painel_agentes.py` (~5153: o lambda `adicionar` avisa `pedido_entrou` quando o resultado vem `ok`), `MAPA_DO_SISTEMA.txt` (módulo, tabela, chave).
- Test: `painel_agentes/test_rascunhos_rota.py` (patch de `nucleo.push_motorista.avisar`).

**Interfaces:** Consumes `push_motorista.avisar` da Task 1, importado dentro da função (`from nucleo import push_motorista`), como os outros imports do núcleo no painel.

- [ ] **Step 1: testes que falham** em `painel_agentes/test_rascunhos_rota.py`, usando os fakes já existentes ali para as funções de tirar/incluir/trocar/reordenar: `avisar` chamado com `(route_id, "pedido_saiu")` / `"rota_cancelada"` / `"pedido_entrou"` / `"ordem"`; troca 10→11 chama saiu(10) e entrou(11); troca só de carro não chama nada; recusa (`ok` False) não chama.
- [ ] **Step 2:** rodar de dentro de `painel_agentes/`: `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_rascunhos_rota` → FAIL.
- [ ] **Step 3:** inserir as chamadas.
- [ ] **Step 4:** a mesma suíte + `test_expedicao_separacao test_acompanhamento_rotas` → OK; `py_compile` nos arquivos.
- [ ] **Step 5:** commit (`Motoristas: push "sua rota mudou" ...`) só com os arquivos da tarefa, quando o Hugo pedir.

### Task 3: deploy e prova (só com o OK do Hugo)
- Push + deploy restart `painel-agentes` (conferir `painel_execucoes` antes). Prova: com a chave desligada, uma edição real grava `DESLIGADO` em `nucleo_push_enviados`; o Hugo liga a chave e tira um pedido de uma rota do login TESTE → notificação chega com o app fechado, linha ENVIADO.

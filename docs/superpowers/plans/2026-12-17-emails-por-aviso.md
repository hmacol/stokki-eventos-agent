# E-mail por tipo de aviso — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Por embarcador e por aviso de e-mail, tirar e pôr e-mails da lista em uso (etiquetas por aviso), no portal e no painel, com todas as rotinas respeitando pelo `carregar_embarcadores`.

**Architecture:** Tabela nova só com exclusões `(cnpj, email, tipo)` em `preferencias_notificacao.py`; `ler`/`salvar` ganham as exclusões e `carregar_embarcadores` filtra (sem nunca esvaziar a lista). Portal e painel só leem/gravam pelo módulo e desenham as etiquetas.

**Tech Stack:** Python 3.11, SQLite, Flask + Jinja, JS puro; testes `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-17-emails-por-aviso-design.md`

## Global Constraints

- Python sempre `py -3.11`; testes `py -3.11 -m unittest <modulo>`; testes do painel rodam de dentro de `painel_agentes/`; nunca misturar `painel_agentes` com raiz no mesmo comando.
- Tabela: `preferencias_notificacao_exclusoes (cnpj_embarcador TEXT, email TEXT, tipo TEXT, PRIMARY KEY (cnpj_embarcador, email, tipo))`.
- `email` gravado em minúsculas; toda comparação com a lista em uso é por minúsculas.
- Lista em uso = `emails` do portal, ou, vazios, os do cadastro (`interno.email`) — mesma regra de hoje em `carregar_embarcadores`.
- Tipos com etiqueta: os de `TIPOS` com `grupo != "whatsapp"` (hoje 9).
- Mensagem exata da regra: `Deixe ao menos um e-mail em <rótulo> ou desligue o aviso.` (`<rótulo>` = `TIPOS[tipo]["rotulo"]`).
- Rede de segurança: se o filtro tirar todos os e-mails da lista em uso, ele não vale (lista inteira, como hoje).
- Embarcador sem exclusão gravada: comportamento idêntico ao de hoje em todas as funções.
- Portal: CNPJ só da sessão; log sem e-mails (só contagem); textos da tela em pt-BR, "pra" em avisos, sem emoji.
- Cada arquivo editado passa em `py -3.11 -m py_compile`. Commits `Área: o que mudou e por quê`, terminando com `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; `git add` só dos arquivos da tarefa; sem push.

## Review Focus

- E-mail do cadastro com maiúscula/espaço ("Log@A.com ") tirado como `log@a.com` sai da lista do aviso — teste na Task 1.
- Trocar a lista e as exclusões no mesmo salvar: exclusão de e-mail recém-adicionado vale; de e-mail removido some — teste na Task 1.
- Aviso desligado pode ficar com todos tirados; religar com todos tirados dá o erro da regra — teste na Task 1.
- Corpo do portal com `exclusoes` malformado (lista, número, tipo de WhatsApp, e-mail fora da lista) → 400 sem gravar — teste na Task 2.
- E-mail tirado que saiu do cadastro por fora: abrir o embarcador limpa a exclusão órfã — teste na Task 1 (e visto pela Task 3 via GET).

---

### Task 1: Exclusões no módulo de preferências

**Files:**
- Modify: `preferencias_notificacao.py` (`_garantir_tabela`, `ler`, `salvar`, `carregar_embarcadores`, novo `TIPOS_EMAIL`)
- Test: `test_preferencias_notificacao.py` (nova classe `TestExclusoes(_ComBanco)`)

**Interfaces:**
- Produces:
  - `TIPOS_EMAIL: tuple[str, ...]` — tipos de `TIPOS` com grupo ≠ `whatsapp`, na ordem de `TIPOS`.
  - `ler(conn, cnpj) -> dict` com as chaves de hoje + `"emails_em_uso": list[str]` (minúsculas, sem repetir, ordem da lista) + `"exclusoes": dict[str, list[str]]` (só tipos com alguém tirado; e-mails em minúsculas, ordem de `emails_em_uso`). `ler` apaga exclusões órfãs (e-mail fora de `emails_em_uso`) e faz commit.
  - `salvar(conn, cnpj, emails, flags, por, whatsapp=None, exclusoes=None) -> dict` — `exclusoes=None` mantém (menos as órfãs); dict substitui todas. Devolve `ler()`.
  - `carregar_embarcadores(tipo, chave="sender_id", db_path=None)` — mesma assinatura; `"emails"` já filtrado pela regra.

- [ ] **Step 1: Write the failing tests** (`TestExclusoes`, CNPJ_A tem cadastro `fiscal@alfa.com; logistica@alfa.com`, sender 101)
  - `test_sem_exclusao_nada_muda`: `ler` → `exclusoes == {}`, `emails_em_uso == ["fiscal@alfa.com", "logistica@alfa.com"]`; `carregar_embarcadores("nfs_em_rota", db_path=self.db)[101]["emails"] == ["fiscal@alfa.com", "logistica@alfa.com"]`.
  - `test_tirar_um_email_de_um_aviso`: `salvar(conn, CNPJ_A, [], {}, "t", exclusoes={"nfs_em_rota": ["logistica@alfa.com"]})`; `ler()["exclusoes"] == {"nfs_em_rota": ["logistica@alfa.com"]}`; `carregar_embarcadores("nfs_em_rota")[101]["emails"] == ["fiscal@alfa.com"]` e `carregar_embarcadores("resumo_diario")[101]["emails"]` tem os dois.
  - `test_maiuscula_e_espaco_no_cadastro`: `UPDATE interno SET email='Fiscal@Alfa.com ; logistica@alfa.com'`; tirar `"FISCAL@alfa.com"` → `carregar_embarcadores("nfs_em_rota")[101]["emails"] == ["logistica@alfa.com"]`.
  - `test_aviso_ligado_sem_ninguem_da_erro`: tirar os dois de `nfs_em_rota` → `ValueError` com `"Deixe ao menos um e-mail em Previsão do dia ou desligue o aviso."`; nada gravado (`ler()["exclusoes"] == {}`).
  - `test_aviso_desligado_pode_ficar_sem_ninguem_e_religar_da_erro`: `salvar(..., {"nfs_em_rota": False}, ..., exclusoes={"nfs_em_rota": [ambos]})` passa; depois `salvar(..., {"nfs_em_rota": True}, ...)` com `exclusoes=None` → `ValueError` da regra.
  - `test_email_fora_da_lista_da_erro` e `test_tipo_whatsapp_ou_desconhecido_da_erro` (`"chamado_sem_resposta"`, `"xyz"`) → `ValueError`.
  - `test_trocar_lista_e_exclusao_no_mesmo_salvar`: `salvar(conn, CNPJ_A, ["a@alfa.com", "b@alfa.com"], {}, "t", exclusoes={"nfs_em_rota": ["b@alfa.com"]})` passa; depois `salvar(conn, CNPJ_A, ["a@alfa.com", "c@alfa.com"], {}, "t")` → `exclusoes == {}` (b saiu).
  - `test_orfa_do_cadastro_e_limpa_ao_abrir`: tirar `logistica@alfa.com`; `UPDATE interno SET email='fiscal@alfa.com; novo@alfa.com'`; `carregar_embarcadores("nfs_em_rota")[101]["emails"] == ["fiscal@alfa.com", "novo@alfa.com"]`; `ler()["exclusoes"] == {}` e a linha sumiu da tabela.
  - `test_rede_de_seguranca_nunca_esvazia`: tirar `logistica@alfa.com` com o aviso ligado; `UPDATE interno SET email='logistica@alfa.com'` (só o tirado sobra) → `carregar_embarcadores("nfs_em_rota")[101]["emails"] == ["logistica@alfa.com"]`.
  - `test_leitura_sem_tabela_de_exclusoes`: banco recém-criado sem passar por `_garantir_tabela` → `carregar_embarcadores` não estoura e devolve a lista inteira.

- [ ] **Step 2: Run and verify they fail**
  Run: `py -3.11 -m unittest test_preferencias_notificacao.TestExclusoes -v` → FAIL (`exclusoes` inesperado / `KeyError`).

- [ ] **Step 3: Implement in `preferencias_notificacao.py`**
  - `_garantir_tabela` cria a tabela de exclusões (`CREATE TABLE IF NOT EXISTS`).
  - Helper `_minusculas_unicas(lista) -> list[str]`; lista em uso = `_emails_do_campo(prefs.emails) or _emails_do_campo(interno.email)`, passada por ele.
  - `salvar`: valida tudo (tipos, e-mails na lista em uso RESULTANTE, regra do aviso ligado usando os `tipos` resultantes) antes de escrever; grava preferências e exclusões (DELETE do CNPJ + INSERT) na mesma transação; com `exclusoes=None` reaproveita as atuais filtradas pela lista nova.
  - `carregar_embarcadores`: lê as exclusões do tipo numa consulta só (tabela ausente = nenhuma); filtra por minúsculas; se sobrar vazio, mantém a lista inteira.

- [ ] **Step 4: Run the tests**
  Run: `py -3.11 -m unittest test_preferencias_notificacao -v` → todos PASS (os antigos também).
  Run: `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_notificar_nfs_em_rota test_controle_notificacoes test_controle_nas_rotinas_resumo test_preferencias_whatsapp` → PASS.

- [ ] **Step 5: Commit**
  `git add preferencias_notificacao.py test_preferencias_notificacao.py` — `Notificacoes: exclusao de e-mail por aviso (tabela nova, filtro nas rotinas sem nunca esvaziar a lista)`

### Task 2: Portal — API e etiquetas no botão Notificações

**Files:**
- Modify: `portal_cliente/app.py` (`_resposta_notificacoes`, `api_notificacoes_salvar`)
- Modify: `portal_cliente/templates/_notificacoes.html` (CSS das etiquetas + `desenhar` + submit)
- Test: `portal_cliente/test_notificacoes_portal.py` (`TestApiNotificacoes`)

**Interfaces:**
- Consumes: `pn.ler(...)["emails_em_uso"|"exclusoes"]`, `pn.salvar(..., exclusoes=...)`, `pn.TIPOS_EMAIL`.
- Produces: `GET /api/notificacoes` → JSON de hoje + `"emails_em_uso": [..]` e, em cada item de `"tipos"`, `"fora": [..]` (lista vazia quando ninguém tirado; `[]` também no tipo de WhatsApp) e `"etiquetas": bool` (tipo está em `TIPOS_EMAIL`). `POST` aceita `"exclusoes": {tipo: [email]}`; ausente = mantém.

- [ ] **Step 1: Write the failing tests**
  - `test_get_devolve_emails_em_uso_e_fora_vazio`: cliente sem nada gravado → `emails_em_uso` = cadastro em minúsculas; todo tipo com `fora == []`; `chamado_sem_resposta` com `etiquetas is False`.
  - `test_post_grava_exclusao_e_devolve`: POST `{"tipos": {}, "emails": "", "exclusoes": {"nfs_em_rota": [<1º do cadastro>]}}` → 200 e `fora` do `nfs_em_rota` com ele.
  - `test_post_sem_exclusoes_mantem`: depois do anterior, POST só com `tipos` → exclusão continua.
  - `test_exclusoes_malformadas_da_400_e_nao_grava`: cada um de `{"exclusoes": ["x"]}`, `{"exclusoes": {"nfs_em_rota": "a@b.com"}}`, `{"exclusoes": {"nfs_em_rota": [1]}}`, `{"exclusoes": {"chamado_sem_resposta": [<e-mail da lista>]}}`, `{"exclusoes": {"nfs_em_rota": ["fora@lista.com"]}}` → 400 com `erro`, e `exclusoes` gravadas continuam `{}`.
  - `test_aviso_ligado_sem_ninguem_da_400_com_a_mensagem`.
  - `test_equipe_so_leitura_nao_grava_exclusao` (mesmo padrão do `test_equipe_so_leitura_ve_mas_nao_altera`).
  - `test_html_do_botao_tem_as_etiquetas`: o HTML da tela inicial contém `ntf-etiquetas`.

- [ ] **Step 2: Run and verify they fail**
  Run (de `portal_cliente/`… conforme os testes existentes): `py -3.11 -m unittest portal_cliente.test_notificacoes_portal -v` → FAIL.

- [ ] **Step 3: Implement**
  - `app.py`: valida a forma (`dict`; valores `list` de `str`; no máximo `len(TIPOS) * MAX_EMAILS * 2` itens no total) → 400 `"Dados inválidos."`; regra → `ValueError` do módulo → 400. Log: `exclusoes=<n>` (contagem), nunca os e-mails.
  - `_notificacoes.html`: abaixo de cada chave com `etiquetas` e ligada, um `<div class="ntf-etiquetas">`: sem ninguém tirado e não aberto, um botão "todos os e-mails · personalizar"; aberto (ou com `fora` não vazio), um `<button type="button" aria-pressed>` por e-mail da lista em uso (ligado = recebe). As etiquetas seguem a caixa de e-mails ao digitar (`input` → redesenha; vazia → `emails_cadastro`); desligar a chave esconde as etiquetas do aviso. Só-leitura: botões `disabled`. Submit manda `exclusoes` = `{tipo: [e-mails com aria-pressed=false]}` de todos os tipos com etiquetas.
  - CSS com as variáveis do portal (`--acento`, `--borda`, `--texto-suave`, `--sucesso-bg`); alvo ≥ 28px de altura; `:focus-visible` como as chaves.

- [ ] **Step 4: Run the tests**
  Run: `py -3.11 -m unittest portal_cliente.test_notificacoes_portal -v` → PASS; `py -3.11 -m unittest portal_cliente.test_status_nucleo` → PASS.

- [ ] **Step 5: Commit**
  `git add portal_cliente/app.py portal_cliente/templates/_notificacoes.html portal_cliente/test_notificacoes_portal.py` — `Portal: etiquetas por aviso no botao Notificacoes (quem recebe cada e-mail)`

### Task 3: Painel — etiquetas no editor do embarcador (/notificacoes)

**Files:**
- Modify: `painel_agentes/notificacoes_tela.py` (`salvar_contato`, `_texto_contato`)
- Modify: `painel_agentes/painel_agentes.py` (`api_notificacoes_embarcador`: acrescenta `"rotulos"` e `"etiquetas"` = `list(pn.TIPOS_EMAIL)` na resposta)
- Modify: `painel_agentes/templates/notificacoes.html` (`editorEmails`)
- Test: `painel_agentes/test_notificacoes_tela.py`

**Interfaces:**
- Consumes: `pn.ler`, `pn.salvar(..., exclusoes=...)`, `pn.TIPOS`, `pn.TIPOS_EMAIL`.
- Produces: `POST /api/notificacoes/embarcador/<cnpj>` aceita `"exclusoes"` (ausente = mantém); GET já devolve `pn.ler` (com os campos novos). `_texto_contato(pref) -> str` inclui as exclusões como `"; <rótulo>: sem <e-mail>, <e-mail>"` por tipo, na ordem de `TIPOS`.

- [ ] **Step 1: Write the failing tests**
  - `test_salvar_contato_grava_exclusao_e_registra_no_historico`: `salvar_contato(CNPJ, {"exclusoes": {"nfs_em_rota": [e]}}, "painel:hugo")` → `pn.ler(...)["exclusoes"]` com ele; última linha do histórico (`historico_legivel`) com `para` contendo `"Previsão do dia: sem " + e`.
  - `test_salvar_contato_sem_exclusoes_mantem`: só `{"whatsapp": ""}` → exclusão continua.
  - `test_rota_get_embarcador_devolve_exclusoes` e `test_rota_post_exclusao_invalida_da_400` (mesmo padrão das rotas existentes em `TestRotas`).

- [ ] **Step 2: Run and verify they fail**
  Run (de `painel_agentes/`): `py -3.11 -m unittest test_notificacoes_tela -v` → FAIL.

- [ ] **Step 3: Implement**
  - `salvar_contato`: repassa `corpo["exclusoes"]` (se presente e `dict`, senão `ValueError("Dados inválidos.")`) ao `pn.salvar`.
  - `editorEmails`: depois do WhatsApp, a lista dos tipos de `TIPOS_EMAIL` (rótulo vem do GET: incluir `"rotulos": {tipo: rotulo}` na resposta da rota GET do embarcador, montado a partir de `pn.TIPOS`), cada um com as etiquetas dos `emails_em_uso` (seguem o `campoEmails` ao digitar); tipo desligado pelo cliente (`tipos[t] == false`) aparece em cinza "desligado no portal", sem etiquetas. Salvar manda `exclusoes` junto.

- [ ] **Step 4: Run the tests**
  Run (de `painel_agentes/`): `py -3.11 -m unittest test_notificacoes_tela test_liberacoes_tela test_avisos_pendencias -v` → PASS.

- [ ] **Step 5: Commit**
  `git add painel_agentes/notificacoes_tela.py painel_agentes/painel_agentes.py painel_agentes/templates/notificacoes.html painel_agentes/test_notificacoes_tela.py` — `Notificacoes (painel): etiquetas por aviso no editor do embarcador`

### Task 4: Mapa e verificação final

**Files:**
- Modify: `MAPA_DO_SISTEMA.txt` (tabela `preferencias_notificacao_exclusoes` junto da `preferencias_notificacao`, uma linha sobre a regra)

- [ ] **Step 1:** Acrescentar a tabela e a regra ("sem linha = recebe; filtro nunca esvazia a lista") no trecho que descreve `preferencias_notificacao`.
- [ ] **Step 2:** `py -3.11 -m py_compile` em todos os `.py` alterados; rodar de novo as suítes das Tasks 1–3 → PASS.
- [ ] **Step 3: Commit** `git add MAPA_DO_SISTEMA.txt` — `Mapa: tabela de exclusoes de e-mail por aviso`

Depois do plano (fora das tasks, com o Hugo): revisão de segurança do diff do portal (`differential-review`, relatório em `docs/revisoes/2026-12-17-emails-por-aviso.md`), conferir a tabela na VPS, push e deploy só com pedido dele (restart `portal-cliente` e `painel-agentes`).

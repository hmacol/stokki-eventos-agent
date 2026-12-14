# Avisos ao cliente por pedido (07h, Em rota, canhoto validado): plano de construção

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O cliente recebe às 07h a previsão do dia com os nomes do portal, um e-mail por pedido quando ele sai para entrega (opt-in) e o canhoto só depois de validado, num segundo e-mail quando for o caso.

**Architecture:** Três rotinas de lote por timer, todas no molde de `notificacao_entregas/notificar_entrega_concluida.py` (regra pura + `processar` com dependências injetadas + estado por serviço no SQLite). O "Em rota" lê a mesma lista final que o portal mostra (`portal_cliente/dados_cliente.py`). A parte do canhoto é uma camada sobre o e-mail de entregue que já existe, atrás de uma chave do catálogo de Liberações; as páginas Canhotos e Canhotos pendentes só gravam, e a rotina de 5 minutos percebe e envia.

**Tech Stack:** Python 3.11, SQLite (`dados/dados.db`), Flask (painel e portal), `unittest`, systemd timers, `email_utils.enviar_email`.

**Spec:** `docs/superpowers/specs/2026-12-14-avisos-por-pedido-em-rota-canhoto-design.md` (ler antes; este plano argumenta a partir dela).

## Global Constraints

- Base: `origin/master` em 22bc68b8 ou mais novo. Trabalhar em ramo próprio (`avisos-por-pedido`), num worktree limpo; o `master` local do Hugo tem alterações de outras sessões.
- Python sempre `py -3.11`. Testes com `py -3.11 -m unittest <modulo>`, com `CHAVES_SISTEMA_IGNORAR_TELA=1`. Não há pytest.
- Nunca rodar testes de `painel_agentes` junto com outros no mesmo comando; os de `painel_agentes` rodam de dentro de `painel_agentes/`.
- Nunca ler, copiar ou imprimir `config.yaml`. Teste que precisa de config usa dicionário montado no próprio teste.
- Nenhum teste manda e-mail de verdade nem chama a Vuupt: `enviar`, busca de rotas e de serviço são sempre injetados.
- Código, comentários, logs e commits em português; comentário e log sem acento quando o arquivo já segue esse padrão; texto que o cliente lê sempre com acento.
- Mensagem de commit `Área: o que mudou e por quê`, terminando com `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Commits só locais no ramo; **sem push e sem deploy** até o Hugo pedir. `git add` só dos arquivos da tarefa.
- Com a chave `notificacao_entregas.validacao_canhoto.ativo` desligada, o e-mail de entregue fica byte a byte como hoje.
- "Em rota" nasce desligada para todo cliente e em piloto (sem a seção `notificacao_em_rota` no config, todo envio é redirecionado para `hugo@freshlogbr.com`).
- Um e-mail "saiu para entrega" por serviço e um e-mail de canhoto por serviço, para sempre.
- Código de pedido aceito: `PS-N` ou `PS-N-RN` (regex `^PS-\d+(-R\d+)?$`), depois de tirar o `#`.
- Textos exatos de e-mail e de tela: os da spec (seções "Parte 1" a "Parte 4"). Não inventar variação.
- Criou arquivo, rotina ou timer: atualizar `MAPA_DO_SISTEMA.txt` no mesmo commit.

## Review Focus

1. **Duas rodadas ao mesmo tempo** (SMTP lento, timer de 5 min): o segundo processo não pode mandar o mesmo "saiu para entrega". Teste na Tarefa 5 (`test_reserva_antes_de_enviar`).
2. **Linha do portal com dois códigos** (`#PS-1, PS-2`, serviço que junta pedidos): não casa com o padrão; deve ser ignorada com motivo, sem derrubar a rodada. Teste na Tarefa 5 (`test_codigo_fora_do_padrao_e_ignorado`).
3. **Banco sem as tabelas do núcleo ou sem a coluna nova** (rotina roda antes da migração, banco de teste): a situação do canhoto não pode estourar; cai no comportamento de hoje. Teste na Tarefa 6 (`test_sem_tabelas_do_nucleo_nao_quebra`).
4. **Cliente que ligou a chave mas não tem e-mail**: registra "sem destinatário" uma vez e não tenta de novo a cada 5 minutos. Teste na Tarefa 5 (`test_sem_email_registra_e_nao_repete`).
5. **Pendência cujo serviço a Vuupt não devolve mais** (`buscar_servico` → `None`): continua pendente sem erro e fecha aos 30 dias. Teste na Tarefa 8 (`test_servico_sumido_segue_pendente_e_expira`).

---

## Mapa de arquivos

| Arquivo | Responsabilidade | Tarefa |
|---|---|---|
| `preferencias_notificacao.py`, `controle_notificacoes.py`, `portal_cliente/templates/_notificacoes.html`, `painel_agentes/notificacoes_tela.py` | Tipo `pedido_em_rota`, grupo "Por pedido", rótulos novos | 1 |
| `notificar_nfs_em_rota.py` | E-mail das 07h com texto e selos novos | 2 |
| `portal_cliente/dados_cliente.py` | Hora da saída pelo núcleo; lista final de pedidos das rotas para as rotinas | 3 |
| `notificacao_entregas/montar_email_em_rota.py` (novo) | Assunto e HTML do "saiu para entrega" | 4 |
| `notificacao_entregas/notificar_em_rota.py` (novo), `infra/stokki-notificar-em-rota.{service,timer}` (novos) | Rotina, estado por serviço, CLI, agenda | 5 |
| `notificacao_entregas/situacao_canhoto.py` (novo) | Regra pura da situação do canhoto e o aviso da tela | 6 |
| `chaves_sistema.py`, `notificacao_entregas/{fingerprint_notificacao_entrega,montar_email_entrega,notificar_entrega_concluida}.py` | Chave, textos novos, pendência | 7 |
| `notificacao_entregas/{montar_email_entrega,notificar_entrega_concluida}.py` | Segundo e-mail | 8 |
| `nucleo/canhotos_manuais.py`, `painel_agentes/painel_agentes.py`, `painel_agentes/templates/{canhotos,canhotos_pendentes}.html` | Páginas da equipe | 9 |

---

### Task 1: Tipo "Em rota", grupo "Por pedido" e rótulos

**Files:**
- Modify: `preferencias_notificacao.py` (`TIPOS`), `controle_notificacoes.py` (`TIPOS`), `portal_cliente/templates/_notificacoes.html` (objeto `GRUPOS`, linha ~73), `painel_agentes/notificacoes_tela.py` (`DISPARAVEIS`, `SO_PELO_TIMER`)
- Test: `test_preferencias_notificacao.py`, `test_controle_notificacoes.py`, `portal_cliente/test_notificacoes_portal.py`, `painel_agentes/test_notificacoes_tela.py`

**Interfaces:**
- Produces: `preferencias_notificacao.carregar_embarcadores("pedido_em_rota")` → `{sender_id: {"nome", "emails", "cnpj", "desligado"}}`, com `desligado=True` para quem nunca ligou; `controle_notificacoes.decidir("pedido_em_rota", cnpj, fallback_acao=..., fallback_piloto=..., db_path=...)`.

- [ ] **Step 1: Testes que falham**

Em `test_preferencias_notificacao.py`:
```python
def test_tipo_pedido_em_rota_e_grupo_por_pedido(self):
    t = pn.TIPOS
    self.assertEqual((t["pedido_em_rota"]["grupo"], t["pedido_em_rota"]["rotulo"], t["pedido_em_rota"]["default"]),
                     ("pedido", "Em rota", False))
    self.assertEqual((t["entrega_concluida"]["grupo"], t["entrega_concluida"]["rotulo"]),
                     ("pedido", "Entregue, com o canhoto"))
    self.assertEqual(t["nfs_em_rota"]["rotulo"], "Previsão do dia")
    grupos = [i["grupo"] for i in t.values()]          # cada grupo aparece em bloco único, nesta ordem
    self.assertEqual(list(dict.fromkeys(grupos)), ["acompanhamento", "pedido", "acao", "whatsapp"])
    self.assertEqual([k for k, i in t.items() if i["grupo"] == "pedido"], ["pedido_em_rota", "entrega_concluida"])

def test_pedido_em_rota_nasce_desligado_e_entrega_nao_muda(self):
    # banco com 1 embarcador em `interno` e uma linha de preferencias criada ANTES do tipo novo, com entrega_concluida=1
    embs = pn.carregar_embarcadores("pedido_em_rota", db_path=self.db)
    self.assertTrue(embs[SENDER]["desligado"])
    self.assertFalse(pn.carregar_embarcadores("entrega_concluida", db_path=self.db)[SENDER]["desligado"])
```
Em `test_controle_notificacoes.py`: trocar o `18` por `19` e acrescentar `self.assertEqual(cn.TIPOS["pedido_em_rota"]["canais"], ("email",))` e `self.assertEqual(cn.TIPOS["nfs_em_rota"]["rotulo"], "Previsão do dia")`.
Em `portal_cliente/test_notificacoes_portal.py`: o `GET /api/notificacoes` devolve um tipo `pedido_em_rota` com `grupo == "pedido"` e desmarcado; e o HTML de `_notificacoes.html` contém `pedido: 'Por pedido'`.
Em `painel_agentes/test_notificacoes_tela.py`: `DISPARAVEIS["pedido_em_rota"]["alvos"] == ("teste",)` e `"pedido_em_rota" in SO_PELO_TIMER`.

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest test_preferencias_notificacao test_controle_notificacoes portal_cliente.test_notificacoes_portal` e, de dentro de `painel_agentes/`, `py -3.11 -m unittest test_notificacoes_tela`. Esperado: FAIL (KeyError `pedido_em_rota`, 18 != 19).

- [ ] **Step 3: Implementar**
  - `preferencias_notificacao.TIPOS`: reordenar para `nfs_em_rota`, `faltas_recebimento`, `chegada_recebimento`, `resumo_diario`, `pedido_em_rota`, `entrega_concluida`, depois os de `acao` e o de `whatsapp`. Rótulos e descrições exatos da spec, Parte 4 e Parte 1.
  - `controle_notificacoes.TIPOS`: rótulo de `nfs_em_rota` → "Previsão do dia"; novo `"pedido_em_rota": {"rotulo": "Pedido em rota", "destino": "embarcador", "canais": ("email",), "quando": "timer de 5 min"}` logo depois de `nfs_em_rota`.
  - `_notificacoes.html`: `GRUPOS` ganha `pedido: 'Por pedido'`.
  - `notificacoes_tela.py`: `DISPARAVEIS["pedido_em_rota"] = {"script": "notificacao_entregas/notificar_em_rota.py", "alvos": ("teste",)}`; `SO_PELO_TIMER["pedido_em_rota"] = "Sai sozinho a cada 5 min pelo timer (05h às 21h); aqui só o teste."`.
  - Corrigir os testes existentes que citam "Notas em rota" ou "Entrega concluída" como rótulo.

- [ ] **Step 4: Rodar e ver passar** — os mesmos comandos do Step 2. Esperado: OK.

- [ ] **Step 5: Commit** — `Notificações: tipo "Em rota" por pedido, grupo "Por pedido" no portal e rótulo "Previsão do dia"`.

---

### Task 2: E-mail das 07h com os nomes do portal

**Files:**
- Modify: `notificar_nfs_em_rota.py` (`SITUACOES_NO_EMAIL`, `pedidos_saindo_hoje`, `_bloco_rota`, `montar_email`)
- Test: `test_notificar_nfs_em_rota.py`

**Interfaces:**
- Consumes: `dados_cliente.linhas_das_rotas(rotas, sender_id, motoristas, {}, status_nucleo=True)`.
- Produces: nada para outras tarefas.

- [ ] **Step 1: Testes que falham** (o arquivo importa o módulo como `mod`; ajudante novo `_p(situacao)` devolve uma linha no formato de `linhas_das_rotas` com os campos que `_bloco_rota` lê: `codigo="PS-1"`, `nf="5001"`, `destinatario="Mercado X"`, `rota="Rota 1"`, `motorista="Joao"`, `ordem=2`, `total_paradas=8`, `rota_iniciada_em=""`)
```python
def test_assunto_e_titulo_dizem_previstas(self):
    assunto, corpo = mod.montar_email("ACME", [_p("em_rota"), _p("programado")], date(2026, 12, 14))
    self.assertEqual(assunto, "Freshlog | Entregas previstas para hoje (14/12): 2 notas")
    self.assertIn("Entregas previstas para hoje", corpo)
    self.assertIn("previstas para entrega", corpo)
    self.assertNotIn("em rota</strong>", assunto)

def test_selos_iguais_aos_do_portal(self):
    _, corpo = mod.montar_email("ACME", [_p("em_rota"), _p("proxima_entrega"), _p("programado")], date(2026, 12, 14))
    self.assertEqual(corpo.count(">Em rota<"), 2)          # em_rota e proxima_entrega
    self.assertEqual(corpo.count(">Aguardando saída<"), 1)
    self.assertNotIn("Programado", corpo)

def test_tabela_tem_tres_colunas(self):
    _, corpo = mod.montar_email("ACME", [_p("em_rota")], date(2026, 12, 14))
    for cab in ("NF", "Destinatário", "Situação"):
        self.assertIn(f">{cab}</td>", corpo)
    self.assertNotIn(">Pedido</td>", corpo); self.assertNotIn(">Parada</td>", corpo)
    self.assertIn("Parada 2 de 8", corpo)                  # foi para baixo do destinatário

def test_proxima_entrega_entra_e_chama_com_status_nucleo(self):
    # linhas_das_rotas trocada por um dublê que guarda os kwargs e devolve em_rota, proxima_entrega, entregue
    self.assertEqual([p["situacao"] for p in mod.pedidos_saindo_hoje([], 1, {})], ["em_rota", "proxima_entrega"])
    self.assertTrue(self.kwargs["status_nucleo"])
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest test_notificar_nfs_em_rota`. Esperado: FAIL nos quatro.

- [ ] **Step 3: Implementar** conforme a spec, Parte 1: `SITUACOES_NO_EMAIL = ("em_rota", "proxima_entrega", "programado")`; `pedidos_saindo_hoje` passa `status_nucleo=True`; `_bloco_rota` com 3 colunas (NF em negrito + código embaixo; destinatário + "Parada N de M" e " · saída HH:MM" quando o detalhe da linha trouxer; selo); `montar_email` com assunto, título, frase e rodapé novos. Atualizar o docstring do módulo ("Entram em rota e programado") e os testes antigos que conferiam o assunto velho.

- [ ] **Step 4: Rodar e ver passar** — `py -3.11 -m unittest test_notificar_nfs_em_rota`. Esperado: OK.

- [ ] **Step 5: Commit** — `Notas 07h: e-mail vira "Entregas previstas para hoje", com Em rota só para carro que saiu e sem o Programado`.

---

### Task 3: Portal devolve a hora da saída pelo núcleo e a lista final para as rotinas

**Files:**
- Modify: `portal_cliente/dados_cliente.py` (`_execucao_no_nucleo`, `linhas_das_rotas`, duas funções novas), `chaves_sistema.py` (descrições das chaves `portal_cliente.status_nucleo.ativo` e `portal_cliente.fonte_nucleo.ativo`), `portal_cliente/fonte_nucleo.py` (cabeçalho)
- Test: `portal_cliente/test_status_nucleo.py`

**Interfaces:**
- Produces:
  - `dados_cliente.rotas_do_dia(config: dict, dia: date) -> tuple[list[dict], bool]` → `(rotas, do_nucleo)`; usa `fonte_nucleo.rotas_periodo(dia, dia)` quando `fonte_nucleo.ligada(config)`, senão `buscar_rotas_do_dia(token, dia)`.
  - `dados_cliente.pedidos_finais_das_rotas(rotas: list[dict], sender_id, motoristas: dict, dia: date, do_nucleo: bool) -> list[dict]` → as linhas de `linhas_das_rotas(..., status_nucleo=True)` depois de `_carimbar_dia`, `cancelados_na_stokki` e `unir_tentativas(..., esconder_nao_coletado=not do_nucleo)`. Cada item tem `codigo_servico`, `service_id`, `sender_id`, `situacao`, `nf`, `destinatario`, `endereco`, `motorista`, `placa`, `ordem`, `total_paradas`, `rota_iniciada_em` ("HH:MM" ou "").

- [ ] **Step 1: Testes que falham** (usar `REMETENTE`, `HOJE`, `_rota(id, *servicos, started_at=None)`, `_servico(sid, status)`, `self._nucleo` e `self._linhas` que o arquivo já tem; `_servico(11)` gera o código `PS-11`)
```python
def test_hora_da_saida_vem_do_nucleo_quando_a_vuupt_nao_tem(self):
    self._nucleo(1, {11: "PENDENTE"}, iniciada="2026-12-14 06:12:00", status="EM_ROTA")
    p = self._linhas(_rota(1, _servico(11)))[11]                      # rota sem started_at
    self.assertEqual((p["situacao"], p["rota_iniciada_em"]), ("em_rota", "06:12"))

def test_hora_da_vuupt_continua_valendo_quando_existe(self):
    self._nucleo(1, {11: "PENDENTE"}, iniciada="2026-12-14 06:12:00", status="EM_ROTA")
    rota = _rota(1, _servico(11), started_at="2026-12-14 09:30:00")                         # UTC = 06:30 local
    self.assertEqual(self._linhas(rota)[11]["rota_iniciada_em"], "06:30")

def test_pedidos_finais_marca_cancelado_na_stokki(self):
    self._nucleo(1, {11: "PENDENTE", 12: "PENDENTE"}, iniciada="2026-12-14 06:12:00", status="EM_ROTA")
    with mock.patch.object(dc, "cancelados_na_stokki", return_value={"PS-11"}):
        finais = dc.pedidos_finais_das_rotas([_rota(1, _servico(11), _servico(12))],
                                             REMETENTE, {}, HOJE, do_nucleo=False)
    sit = {p["service_id"]: p["situacao"] for p in finais}
    self.assertEqual(sit, {11: "cancelado", 12: "em_rota"})

def test_rotas_do_dia_escolhe_a_fonte_pela_chave(self):
    with mock.patch.object(dc.fonte_nucleo, "ligada", return_value=True), \
         mock.patch.object(dc.fonte_nucleo, "rotas_periodo", return_value=["N"]) as rp, \
         mock.patch.object(dc, "buscar_rotas_do_dia") as vu:
        self.assertEqual(dc.rotas_do_dia({}, HOJE), (["N"], True))
    rp.assert_called_once(); vu.assert_not_called()
```
- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest portal_cliente.test_status_nucleo`. Esperado: FAIL (hora vazia; `AttributeError: pedidos_finais_das_rotas`).

- [ ] **Step 3: Implementar.** `_execucao_no_nucleo` passa a guardar `"iniciada_em"` (texto `nucleo_rotas.iniciada_em`, hora local) além de `"saiu"`. Em `linhas_das_rotas`, com `status_nucleo` e sem hora da Vuupt, `iniciada` = `no_nucleo["iniciada_em"][11:16]`. As duas funções novas ficam junto de `_coletar_rotas`. Trocar os textos que dizem "não muda e-mails" / "os e-mails continuam pela Vuupt" nas duas descrições de chave, no docstring de `linhas_das_rotas` e no cabeçalho de `fonte_nucleo.py`: o e-mail das 07h usa os nomes do portal e o "Em rota" segue a fonte do portal; o resumo das 20h não muda.

- [ ] **Step 4: Rodar e ver passar** — `py -3.11 -m unittest portal_cliente.test_status_nucleo portal_cliente.test_tentativas portal_cliente.test_fonte_nucleo portal_cliente.test_janela_periodo`. Esperado: OK.

- [ ] **Step 5: Commit** — `Portal: hora da saída vem do núcleo quando a Vuupt não tem e lista final de pedidos das rotas fica disponível para as rotinas de aviso`.

---

### Task 4: Montagem do e-mail "saiu para entrega"

**Files:**
- Create: `notificacao_entregas/montar_email_em_rota.py`
- Test: `notificacao_entregas/test_montar_email_em_rota.py`

**Interfaces:**
- Consumes: um pedido no formato de `pedidos_finais_das_rotas` (Tarefa 3).
- Produces: `montar_assunto(p: dict) -> str`; `montar_html(p: dict, portal_url: str, aviso_topo: str = "") -> str`. Os dois usam `p["codigo_servico"]` sem o `#` como código exibido.

- [ ] **Step 1: Testes que falham**
```python
P = {"codigo_servico": "#PS-52102", "nf": "48211", "destinatario": "Empório <Vila>", "endereco": "R. Harmonia, 310",
     "motorista": "Carlos", "placa": "FKP2B41", "ordem": 2, "total_paradas": 8, "rota_iniciada_em": "06:12"}

def test_assunto_com_e_sem_nf(self):
    self.assertEqual(m.montar_assunto(P), "Freshlog | Pedido PS-52102 saiu para entrega (NF 48211)")
    self.assertEqual(m.montar_assunto({**P, "nf": ""}), "Freshlog | Pedido PS-52102 saiu para entrega")

def test_corpo_tem_os_textos_da_spec(self):
    h = m.montar_html(P, "https://portal")
    for trecho in ("EM ROTA", "Pedido PS-52102 saiu para entrega", "saiu do nosso galpão hoje, às 06:12",
                   "48211", "Carlos · Placa FKP2B41", "Parada 2 de 8", 'href="https://portal"',
                   "Acompanhe ao vivo no"):
        self.assertIn(trecho, h)
    self.assertIn("Empório &lt;Vila&gt;", h)               # texto do cadastro sempre escapado

def test_sem_hora_e_sem_motorista_o_texto_se_ajusta(self):
    h = m.montar_html({**P, "rota_iniciada_em": "", "motorista": "", "placa": ""}, "https://portal")
    self.assertIn("saiu do nosso galpão hoje.", h); self.assertNotIn(", às", h); self.assertNotIn("Motorista", h)

def test_aviso_de_piloto_aparece_no_topo(self):
    self.assertIn("iria para a@b.com", m.montar_html(P, "https://portal", aviso_topo="PILOTO: este e-mail iria para a@b.com."))
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest notificacao_entregas.test_montar_email_em_rota`. Esperado: FAIL (módulo não existe).

- [ ] **Step 3: Implementar** reaproveitando `_pilula`, `_linha` e `_bloco` de `montar_email_entrega.py` (importar, não copiar) e `email_utils.envelope_html`. Selo "EM ROTA" na cor `#2a78d6`. Linhas da ficha na ordem: Nota fiscal, Destinatário (nome e endereço), Motorista, Na rota; linha sem valor não aparece.

- [ ] **Step 4: Rodar e ver passar** — mesmo comando. Esperado: OK.

- [ ] **Step 5: Commit** — `Entregas: montagem do e-mail "Pedido saiu para entrega"`.

---

### Task 5: Rotina do "Em rota", estado por serviço e agenda

**Files:**
- Create: `notificacao_entregas/notificar_em_rota.py`, `infra/stokki-notificar-em-rota.service`, `infra/stokki-notificar-em-rota.timer`
- Modify: `MAPA_DO_SISTEMA.txt` (tabela de horários, lista de scripts, tabela nova)
- Test: `notificacao_entregas/test_notificar_em_rota.py`

**Interfaces:**
- Consumes: `montar_email_em_rota.montar_assunto/montar_html` (Tarefa 4); `dados_cliente.rotas_do_dia`, `dados_cliente.pedidos_finais_das_rotas` (Tarefa 3); `preferencias_notificacao.carregar_embarcadores("pedido_em_rota")` e `controle_notificacoes.decidir("pedido_em_rota", ...)` (Tarefa 1).
- Produces:
  - Tabela `notificacoes_em_rota` (`service_id INTEGER PRIMARY KEY, codigo, sender_id, estado NOT NULL, motivo_estado, destinatarios, tentativas_envio DEFAULT 0, primeira_vista_em, atualizado_em, enviado_em`), criada por `conectar(db_path=None) -> sqlite3.Connection`.
  - Estados: `RESERVADO`, `ENVIADO`, `PILOTO`, `IGNORADO`, `SEM_DESTINATARIO`, `FALHA_ENVIO`, `ERRO_ENVIO`. Só `FALHA_ENVIO` volta a ser tentado.
  - `processar(pedidos: list[dict], *, embarcadores: dict[int, dict], conn, enviar, portal_url: str, fallback_acao: str, fallback_piloto: str, modo_teste: bool = False, max_envios: int = 60, dormir=time.sleep, db_path=None) -> dict` com os contadores `vistos, enviados, pilotos, ignorados, sem_destinatario, falhas_envio, adiados, erros_definitivos`.
  - `coletar(config: dict, dia: date, embarcadores: dict) -> list[dict]` (rotas uma vez, `pedidos_finais_das_rotas` por `sender_id` de `embarcadores`).
  - CLI: `--modo-teste`, `--limite N` (padrão 3).

**Regra de `processar`, por pedido, na ordem (a primeira que casar vale):**
1. Já tem estado diferente de `FALHA_ENVIO` → nada (inclui `RESERVADO` antigo: não reenvia; log de aviso).
2. `situacao` fora de (`em_rota`, `proxima_entrega`): se for `entregue`, `insucesso` ou `cancelado` e ainda sem estado → `IGNORADO` "ja concluido"; qualquer outra → nada, sem registro.
3. Código fora do padrão → `IGNORADO` "codigo fora do padrao PS".
4. `controle_notificacoes.decidir` devolve `NAO` → `IGNORADO` com o motivo dela.
5. Embarcador ausente ou `desligado` → `IGNORADO` "chave desligada no portal". Sem e-mail → `SEM_DESTINATARIO`.
6. Teto de `max_envios` atingido → conta em `adiados`, sem registro.
7. Grava `RESERVADO`, **depois** chama `enviar(destinos, assunto, corpo, cabecalhos_extra={"Reply-To": "entregas@freshlogbr.com"})`. Sucesso → `ENVIADO`, ou `PILOTO` quando a decisão foi `PILOTO` (destino = piloto, com a faixa "iria para X"). Falha → `FALHA_ENVIO`; na 3ª → `ERRO_ENVIO` e o código entra em `erros_definitivos`.

`modo_teste`: ignora estado, preferência e tela; manda no máximo `max_envios` para `hugo@freshlogbr.com` com `[TESTE]` no assunto; não grava nada.

- [ ] **Step 1: Testes que falham** (arquivo novo; `RAIZ = Path(__file__).resolve().parent.parent`; banco temporário aberto com `conectar`. Ajudantes: `_p(sid, situacao="em_rota", codigo=None, sender=10)` devolve um pedido no formato da Tarefa 3, com `codigo_servico=f"#PS-{sid}"` e `nf="900"`; `_emb(desligado=False, emails=("cliente@x.com",))` devolve `{10: {...}}`; `_rodar(pedidos, embarcadores=None, enviar=None, enviar_ok=True, **kw)` chama `processar` com `fallback_acao="ENVIAR"`, `fallback_piloto=""` e `dormir=lambda s: None` por padrão; `_estados()` devolve `{service_id: estado}`. O `enviar` padrão guarda `{to, assunto, html, anexos, headers}` em `self.enviados`, igual ao `Base._enviar` de `test_notificar_entrega_concluida.py`)
```python
def test_manda_uma_vez_por_servico(self):
    c1 = self._rodar([_p(1)]); c2 = self._rodar([_p(1)])
    self.assertEqual((c1["enviados"], c2["enviados"], len(self.enviados)), (1, 0, 1))
    self.assertEqual(self.enviados[0]["assunto"], "Freshlog | Pedido PS-1 saiu para entrega (NF 900)")

def test_chave_desligada_registra_e_ligar_depois_nao_manda_os_antigos(self):
    self._rodar([_p(1)], embarcadores=self._emb(desligado=True))
    c = self._rodar([_p(1), _p(2)], embarcadores=self._emb(desligado=False))
    self.assertEqual([e["assunto"].split()[3] for e in self.enviados], ["PS-2"]); self.assertEqual(c["enviados"], 1)

def test_ja_concluido_na_primeira_vista_e_ignorado(self):
    c = self._rodar([_p(1, "entregue"), _p(2, "cancelado"), _p(3, "programado")])
    self.assertEqual((c["ignorados"], len(self.enviados)), (2, 0))
    self.assertEqual(self._estados(), {1: "IGNORADO", 2: "IGNORADO"})         # programado não deixa registro

def test_proxima_entrega_tambem_avisa(self):
    self.assertEqual(self._rodar([_p(1, "proxima_entrega")])["enviados"], 1)

def test_codigo_fora_do_padrao_e_ignorado(self):
    c = self._rodar([_p(1, codigo="#PS-1, PS-2"), _p(2, codigo="#REG-7"), _p(3, codigo="#PS-3-R1")])
    self.assertEqual((c["ignorados"], c["enviados"]), (2, 1))

def test_piloto_manda_so_ao_piloto_e_fecha(self):
    c = self._rodar([_p(1)], fallback_acao="PILOTO", fallback_piloto="piloto@x.com")
    self.assertEqual((self.enviados[0]["to"], c["pilotos"], self._estados()[1]), (["piloto@x.com"], 1, "PILOTO"))
    self.assertIn("iria para cliente@x.com", self.enviados[0]["html"])
    self.assertEqual(self._rodar([_p(1)], fallback_acao="ENVIAR")["enviados"], 0)

def test_tela_desligada_consome(self):
    self.assertEqual(self._rodar([_p(1)], fallback_acao="NAO")["ignorados"], 1)

def test_sem_email_registra_e_nao_repete(self):
    emb = self._emb(emails=[])
    c1 = self._rodar([_p(1)], embarcadores=emb); c2 = self._rodar([_p(1)], embarcadores=emb)
    self.assertEqual((c1["sem_destinatario"], c2["sem_destinatario"], self._estados()[1]), (1, 0, "SEM_DESTINATARIO"))

def test_smtp_falho_tenta_tres_vezes_e_desiste(self):
    for _ in range(3): c = self._rodar([_p(1)], enviar_ok=False)
    self.assertEqual((self._estados()[1], c["erros_definitivos"]), ("ERRO_ENVIO", ["PS-1"]))
    self.assertEqual(self._rodar([_p(1)])["enviados"], 0)

def test_reserva_antes_de_enviar(self):
    vistos = []
    self._rodar([_p(1)], enviar=lambda *a, **k: vistos.append(self._estados().get(1)) or True)
    self.assertEqual(vistos, ["RESERVADO"])

def test_teto_por_rodada_adia_o_resto(self):
    c = self._rodar([_p(i) for i in range(1, 6)], max_envios=2)
    self.assertEqual((c["enviados"], c["adiados"]), (2, 3))

def test_modo_teste_nao_grava_e_vai_para_o_hugo(self):
    self._rodar([_p(1)], embarcadores=self._emb(desligado=True), modo_teste=True)
    self.assertEqual((self.enviados[0]["to"], self._estados()), (["hugo@freshlogbr.com"], {}))
    self.assertTrue(self.enviados[0]["assunto"].startswith("[TESTE] "))

def test_timer_roda_de_cinco_em_cinco_das_05_as_21(self):
    self.assertIn("OnCalendar=*-*-* 05..21:00/5:00", (RAIZ / "infra" / "stokki-notificar-em-rota.timer").read_text())
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest notificacao_entregas.test_notificar_em_rota`. Esperado: FAIL (módulo não existe).

- [ ] **Step 3: Implementar a rotina.** `main` lê a seção `notificacao_em_rota` do config (`ativo` padrão `True`, `forcar_destino` padrão `hugo@freshlogbr.com`); `fallback_acao = controle_notificacoes.acao_do_config(ativo_efetivo, forcar)`, em que `ativo_efetivo` é falso também quando `forcar` está vazio e `email_utils.notificacoes_automaticas_ativas(config)` é falso (mesma regra de `notificar_nfs_em_rota.executar`). Log em `notificacao_entregas/dados/notificar_em_rota.log`. Sem e-mail interno por rodada; só `notificar_execucao` quando houver `erros_definitivos`, como no "Entregue". `sys.stdout.reconfigure(encoding="utf-8")` no topo.

- [ ] **Step 4: Units.** Copiar `infra/stokki-notificar-entregas.service` e `.timer` trocando a descrição, o script (`notificacao_entregas/notificar_em_rota.py`) e o `OnCalendar` para `*-*-* 05..21:00/5:00`.

- [ ] **Step 5: MAPA.** Linha na tabela de horários ("05-21h xx:00/5 · notificar-em-rota"), o script na lista de `notificacao_entregas/` e a tabela `notificacoes_em_rota`.

- [ ] **Step 6: Rodar e ver passar** — `py -3.11 -m unittest notificacao_entregas.test_notificar_em_rota notificacao_entregas.test_montar_email_em_rota` e `py -3.11 -m py_compile notificacao_entregas/notificar_em_rota.py`. Esperado: OK.

- [ ] **Step 7: Commit** — `Entregas: rotina de 5 min avisa o cliente, por pedido, quando o carro sai (opt-in, em piloto)`.

---

### Task 6: Situação do canhoto de um pedido

**Files:**
- Create: `notificacao_entregas/situacao_canhoto.py`
- Test: `notificacao_entregas/test_situacao_canhoto.py`

**Interfaces:**
- Produces:
  - Constantes `MANUAL = "MANUAL"`, `EM_VALIDACAO = "EM_VALIDACAO"`, `OK = "OK"`, `SEM_FOTO = "SEM_FOTO"`.
  - `situacao(conn: sqlite3.Connection, service_id: int, codigo: str, foto_no_checklist: bool) -> str`.
  - `aviso_revisao(conn: sqlite3.Connection, comprovante_id: int, resultado: str) -> str` (texto para a página Canhotos; `""` quando não há o que avisar).

**Regra de `situacao` (primeira que casar):** canhoto manual do `codigo` (`canhotos_manuais.existe`) → `MANUAL`; algum comprovante `CANHOTO` da parada (`nucleo_paradas.service_id = service_id`) com `resultado_validacao = 'REPROVADO'` → `EM_VALIDACAO`; algum com `resultado_validacao IS NULL` e `dados_json` com a chave `grupo` → `EM_VALIDACAO`; há comprovante `CANHOTO` ou `foto_no_checklist` → `OK`; senão `SEM_FOTO`. Tabela ausente = como se não houvesse linha.

**Regra de `aviso_revisao`:** só fala quando o serviço da parada do comprovante tem `notificacoes_entrega.canhoto_pendente = 1` (coluna da Tarefa 7; ausente = sem aviso). `resultado == "APROVADO"` e a situação virou `OK` → "O canhoto vai para o cliente por e-mail em até 5 minutos."; `APROVADO` mas ainda `EM_VALIDACAO` → "Ainda há outra foto deste pedido para revisar; o cliente recebe o canhoto quando todas estiverem aprovadas."; `REPROVADO` → "O cliente não recebe o canhoto até alguém subir a foto certa em Canhotos pendentes."

- [ ] **Step 1: Testes que falham** (banco temporário com `nucleo_paradas(id, service_id, codigo)` já com a parada 1 = serviço 100, código `PS-1`; `nucleo_comprovantes(id, parada_id, tipo, resultado_validacao, validado_por, dados_json)`; `canhotos_manuais` via `canhotos_manuais.garantir_tabela`. Ajudantes: `_comp(parada, res, por="IA", grupo=False, tipo="CANHOTO")` insere e devolve o id (`grupo=True` grava `dados_json='{"grupo": "g1"}'`); `_sit(foto=False)` = `sc.situacao(self.conn, 100, "PS-1", foto)`; `_manual(codigo)` insere a linha em `canhotos_manuais`; `_pendencia(service_id)` cria `notificacoes_entrega` com `fp.conectar` no mesmo arquivo e grava a linha com `canhoto_pendente = 1`)
```python
def test_aprovado_e_ok(self):                 self._comp(1, "APROVADO");                       self.assertEqual(self._sit(), sc.OK)
def test_reprovado_pela_ia(self):             self._comp(1, "REPROVADO");                      self.assertEqual(self._sit(), sc.EM_VALIDACAO)
def test_reprovado_por_humano(self):          self._comp(1, "REPROVADO", por="HUMANO");        self.assertEqual(self._sit(), sc.EM_VALIDACAO)
def test_dois_canhotos_um_reprovado(self):    self._comp(1, "APROVADO"); self._comp(1, "REPROVADO"); self.assertEqual(self._sit(), sc.EM_VALIDACAO)
def test_baixa_em_grupo_sem_resultado(self):  self._comp(1, None, grupo=True);                 self.assertEqual(self._sit(), sc.EM_VALIDACAO)
def test_grupo_aprovado_libera(self):         self._comp(1, "APROVADO", por="HUMANO", grupo=True); self.assertEqual(self._sit(), sc.OK)
def test_sem_conferencia_fora_de_grupo_nao_segura(self):
    self._comp(1, None); self._comp(1, "NAO_VERIFICADO");                                      self.assertEqual(self._sit(), sc.OK)
def test_manual_vence_reprovado(self):        self._comp(1, "REPROVADO"); self._manual("PS-1"); self.assertEqual(self._sit(), sc.MANUAL)
def test_fora_do_app_com_foto_no_checklist(self): self.assertEqual(self._sit(foto=True), sc.OK)
def test_sem_foto_nenhuma(self):              self.assertEqual(self._sit(foto=False), sc.SEM_FOTO)
def test_outro_tipo_de_foto_nao_conta(self):  self._comp(1, "REPROVADO", tipo="FACHADA");      self.assertEqual(self._sit(foto=False), sc.SEM_FOTO)
def test_sem_tabelas_do_nucleo_nao_quebra(self):
    vazio = sqlite3.connect(":memory:")
    self.assertEqual((sc.situacao(vazio, 99, "PS-1", True), sc.situacao(vazio, 99, "PS-1", False)), (sc.OK, sc.SEM_FOTO))
    self.assertEqual(sc.aviso_revisao(vazio, 1, "APROVADO"), "")
def test_aviso_so_fala_com_pendencia_aberta(self):
    cid = self._comp(1, "APROVADO", por="HUMANO")
    self.assertEqual(sc.aviso_revisao(self.conn, cid, "APROVADO"), "")
    self._pendencia(service_id=100)
    self.assertEqual(sc.aviso_revisao(self.conn, cid, "APROVADO"), "O canhoto vai para o cliente por e-mail em até 5 minutos.")
    self.assertIn("Canhotos pendentes", sc.aviso_revisao(self.conn, cid, "REPROVADO"))
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest notificacao_entregas.test_situacao_canhoto`. Esperado: FAIL (módulo não existe).

- [ ] **Step 3: Implementar** só com SQL de leitura; `sqlite3.OperationalError` de tabela/coluna ausente vira "sem linha". `dados_json` lido com `json.loads` tolerante.

- [ ] **Step 4: Rodar e ver passar** — mesmo comando. Esperado: OK.

- [ ] **Step 5: Commit** — `Entregas: regra da situação do canhoto (manual, em validação, ok, sem foto) lida do núcleo`.

---

### Task 7: Chave do canhoto, e-mail de entregue sem anexo reprovado e pendência

**Files:**
- Modify: `chaves_sistema.py` (`_LINHAS`, `_DESCRICOES`), `test_chaves_sistema.py` (contagem), `notificacao_entregas/fingerprint_notificacao_entrega.py`, `notificacao_entregas/montar_email_entrega.py`, `notificacao_entregas/notificar_entrega_concluida.py` (`processar`, `main`), `MAPA_DO_SISTEMA.txt` (número de chaves)
- Test: `notificacao_entregas/test_notificar_entrega_concluida.py`, `notificacao_entregas/test_controle_entrega.py`, `notificacao_entregas/test_montar_email_entrega.py`, `notificacao_entregas/test_fingerprint_notificacao_entrega.py`

**Interfaces:**
- Consumes: `situacao_canhoto.situacao` e as constantes (Tarefa 6).
- Produces:
  - Chave `notificacao_entregas.validacao_canhoto.ativo`, padrão `False`, grupo de avisos, rótulo "Canhoto reprovado espera a validação antes de ir ao cliente".
  - Em `notificacoes_entrega`: colunas `canhoto_pendente INTEGER NOT NULL DEFAULT 0`, `canhoto_tentativas INTEGER NOT NULL DEFAULT 0`, `canhoto_fechado_em TEXT`, `canhoto_motivo TEXT` (ALTER TABLE em `conectar` quando faltarem).
  - `fp.marcar_canhoto_pendente(conn, service_id: int) -> None`; `fp.pendencias_canhoto(conn) -> list[sqlite3.Row]`; `fp.fechar_canhoto(conn, service_id: int, motivo: str) -> None`; `fp.contar_falha_canhoto(conn, service_id: int) -> int` (devolve o total depois de somar).
  - `montar_email_entrega.dados_do_servico(servico, embarcador, nf, com_canhoto, aviso_canhoto: str = "")` com `aviso_canhoto` em `("", "validacao", "indisponivel")`.
  - `processar(..., situacao_canhoto=None, canhoto_manual=None)`: `situacao_canhoto(servico) -> str`; `canhoto_manual(codigo) -> Path | None`. Os dois `None` = chave desligada.

**Regra nova em `processar`** (só com `situacao_canhoto` dado, entrega com sucesso que não é retirada, e `d.acao` em `ENVIAR`/`ESPERAR`):
1. `MANUAL` → não baixa nada; anexa `canhoto_manual(codigo)` como `Canhoto_{codigo}.pdf`; envia agora mesmo se a decisão era `ESPERAR`. Se o arquivo não existir, segue o item 3.
2. `EM_VALIDACAO` → não baixa nada; envia agora, sem anexo, com `aviso_canhoto="validacao"`; marca pendência depois do envio.
3. Demais → fluxo de hoje. Se o e-mail acabar saindo sem anexo: motivo "canhoto grande demais" → texto de hoje, sem pendência; qualquer outro → `aviso_canhoto="indisponivel"` e marca pendência.
Pendência só é marcada quando o envio deu certo (estado `ENVIADO` ou `PILOTO`) e nunca em `modo_teste`.

- [ ] **Step 1: Testes que falham**

`test_chaves_sistema.py`: renomear o teste da contagem para `test_catalogo_tem_40_chaves_e_campos` e trocar o número para 40 (hoje o catálogo tem 39 e o teste diz 38; com a chave nova são 40); acrescentar `self.assertFalse(chaves_sistema.ligado({}, "notificacao_entregas.validacao_canhoto.ativo"))`.

`test_fingerprint_notificacao_entrega.py`:
```python
def test_pendencia_sobrevive_ao_registrar_e_fecha(self):
    fp.registrar(self.conn, SERVICO, "ENVIADO", destinatarios="a@x.com")
    fp.marcar_canhoto_pendente(self.conn, SERVICO["id"])
    fp.registrar(self.conn, SERVICO, "ENVIADO", destinatarios="a@x.com")   # regrava a linha inteira
    self.assertEqual([r["service_id"] for r in fp.pendencias_canhoto(self.conn)], [SERVICO["id"]])
    fp.fechar_canhoto(self.conn, SERVICO["id"], "enviado")
    self.assertEqual(fp.pendencias_canhoto(self.conn), [])

def test_banco_antigo_ganha_as_colunas(self):
    # cria notificacoes_entrega com o CREATE antigo (sem as 4 colunas) num arquivo, depois fp.conectar(arquivo)
    self.assertTrue({"canhoto_pendente", "canhoto_tentativas", "canhoto_fechado_em", "canhoto_motivo"}
                    <= {r[1] for r in conn.execute("PRAGMA table_info(notificacoes_entrega)")})
```

`test_montar_email_entrega.py`:
```python
def test_textos_do_canhoto(self):
    def corpo(aviso): return m.montar_html(m.dados_do_servico(_servico(), EMBARCADOR, "123", False, aviso_canhoto=aviso), PORTAL)
    self.assertIn("está <strong>em validação</strong> pela nossa equipe. Assim que for validado, enviamos em outro e-mail.", corpo("validacao"))
    self.assertIn("<strong>ainda não está disponível</strong>. Assim que estiver, enviamos em outro e-mail.", corpo("indisponivel"))
    self.assertIn("ainda não foi processado", corpo(""))                      # sem a chave, texto de hoje
```

`test_notificar_entrega_concluida.py` (classe nova sobre `Base`; importar `situacao_canhoto as sc`. Mudar `Base._rodar` para aceitar `sit=None` e `canhoto_manual=None`: com `sit` dado, passa `situacao_canhoto=lambda s: sit` e `canhoto_manual=canhoto_manual or (lambda cod: None)`; sem `sit`, não passa nenhum dos dois. Ajudante novo `Base._arquivo(nome) -> Path` grava um PDF falso em `self.pasta`. O corpo do e-mail fica em `["html"]`):
```python
def test_chave_desligada_fica_identico(self):
    # mesma entrega sem foto depois do prazo: sem os dois argumentos, o e-mail e o de hoje e nada fica pendente
    c = self._rodar([_servico(1, fotos=0, minutos_atras=45)])
    self.assertIn("ainda não foi processado", self.enviados[-1]["html"])
    self.assertNotIn("enviamos em outro e-mail", self.enviados[-1]["html"])
    self.assertEqual((c["sem_canhoto"], fp.pendencias_canhoto(self.conn)), (1, []))

def test_em_validacao_sai_sem_anexo_e_fica_pendente(self):
    c = self._rodar([_servico(1)], sit=sc.EM_VALIDACAO)
    e = self.enviados[-1]
    self.assertEqual((e["anexos"], c["sem_canhoto"], self.baixados), ([], 1, []))        # nem tenta baixar
    self.assertIn("em validação", e["html"])
    self.assertEqual([r["service_id"] for r in fp.pendencias_canhoto(self.conn)], [1])

def test_em_validacao_nao_espera_os_30_minutos(self):
    c = self._rodar([_servico(1, fotos=0, minutos_atras=2)], sit=sc.EM_VALIDACAO)
    self.assertEqual((c["enviados"], c["aguardando_canhoto"]), (1, 0))

def test_manual_vai_anexado_no_primeiro_email(self):
    pdf = self._arquivo("m.pdf")
    c = self._rodar([_servico(1, fotos=0)], sit=sc.MANUAL, canhoto_manual=lambda cod: pdf)
    self.assertEqual((self.enviados[-1]["anexos"], c["com_canhoto"]), ([(pdf, "Canhoto_PS-1.pdf")], 1))
    self.assertEqual(fp.pendencias_canhoto(self.conn), [])

def test_sem_foto_depois_do_prazo_usa_o_outro_texto_e_fica_pendente(self):
    self._rodar([_servico(1, fotos=0, minutos_atras=45)], sit=sc.SEM_FOTO)
    self.assertIn("ainda não está disponível", self.enviados[-1]["html"])
    self.assertEqual(len(fp.pendencias_canhoto(self.conn)), 1)

def test_download_falho_depois_do_prazo_fica_pendente(self):
    self.canhoto_ok = False                                   # o _baixar da Base devolve None
    self._rodar([_servico(1, minutos_atras=45)], sit=sc.OK)
    self.assertIn("ainda não está disponível", self.enviados[-1]["html"])
    self.assertEqual(len(fp.pendencias_canhoto(self.conn)), 1)

def test_pdf_grande_demais_nao_vira_pendencia(self):
    with mock.patch.object(n, "MAX_BYTES_ANEXO", 5):
        self._rodar([_servico(1)], sit=sc.OK)
    self.assertIn("ainda não foi processado", self.enviados[-1]["html"]); self.assertEqual(fp.pendencias_canhoto(self.conn), [])

def test_falha_de_entrega_e_retirada_nao_mudam(self):
    self._rodar([_servico(1, status_done="failed")], sit=sc.EM_VALIDACAO)
    self.assertEqual(fp.pendencias_canhoto(self.conn), [])

def test_modo_teste_nao_grava_pendencia(self):
    self._rodar([_servico(1)], sit=sc.EM_VALIDACAO, modo_teste=True)
    self.assertEqual(fp.pendencias_canhoto(self.conn), [])
```

`test_controle_entrega.py` (dentro de `TestControleEntrega`, que já tem `_tela` e `_rodar_tela`):
```python
def test_piloto_pela_tela_tambem_gera_pendencia(self):
    self._tela("PILOTO")
    c = self._rodar_tela([_servico(1)], sit=sc.EM_VALIDACAO)
    self.assertEqual((c["pilotos"], self._estado(1), len(fp.pendencias_canhoto(self.conn))), (1, r.ESTADO_PILOTO, 1))
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest test_chaves_sistema notificacao_entregas.test_fingerprint_notificacao_entrega notificacao_entregas.test_montar_email_entrega notificacao_entregas.test_notificar_entrega_concluida notificacao_entregas.test_controle_entrega`. Esperado: FAIL nos novos.

- [ ] **Step 3: Implementar.** Em `main`, só quando `chaves_sistema.ligado(config, "notificacao_entregas.validacao_canhoto.ativo")`: `situacao_canhoto=lambda s: sc.situacao(conn, s.get("id"), <código do serviço sem o #, o mesmo que `processar` usa>, regras.checklist_id_com_foto(s) is not None)` e `canhoto_manual=canhotos_manuais.caminho_canhoto_manual`. Descrição da chave em `_DESCRICOES`: o que muda para o cliente e o aviso de só ligar com a equipe revisando a página Canhotos todo dia. Atualizar no MAPA o número de chaves do catálogo.

- [ ] **Step 4: Rodar e ver passar** — os comandos do Step 2 mais `notificacao_entregas.test_regras_entrega`. Esperado: OK.

- [ ] **Step 5: Commit** — `Entregas: canhoto reprovado ou de baixa em grupo não vai no e-mail de entregue e fica pendente de validação (chave desligada)`.

---

### Task 8: Segundo e-mail, "Canhoto do pedido"

**Files:**
- Modify: `notificacao_entregas/montar_email_entrega.py`, `notificacao_entregas/notificar_entrega_concluida.py` (função nova + `main` + `resumo_texto`)
- Test: `notificacao_entregas/test_montar_email_entrega.py`, `notificacao_entregas/test_pendencias_canhoto.py` (novo)

**Interfaces:**
- Consumes: `fp.pendencias_canhoto`, `fp.fechar_canhoto`, `fp.contar_falha_canhoto` (Tarefa 7); `situacao_canhoto.situacao` (Tarefa 6).
- Produces:
  - `montar_email_entrega.montar_assunto_canhoto(dados: dict) -> str`; `montar_html_canhoto(dados: dict, portal_url: str, aviso_topo: str = "") -> str` (mesmo `dados` de `dados_do_servico`).
  - `notificar_entrega_concluida.processar_pendencias(conn, *, embarcadores: dict[int, dict], agora: datetime, enviar, situacao_canhoto, canhoto_manual, gerar_pdf, buscar_servico, buscar_nf, portal_url: str, fallback_acao: str, fallback_piloto: str, max_envios: int = MAX_ENVIOS_POR_RODADA, dormir=time.sleep, db_path=None) -> dict` com os contadores `pendentes, enviados, aguardando, fechados_sem_envio, falhas_envio`.
    - `gerar_pdf(servico: dict) -> Path | None`; `buscar_servico(service_id: int) -> dict | None`.

**Regra por pendência, na ordem:**
1. `enviado_em` da linha há mais de 30 dias → `fechar_canhoto(..., "expirou")`.
2. `situacao_canhoto` ainda `EM_VALIDACAO` ou `SEM_FOTO` → segue pendente (`aguardando`).
3. `controle_notificacoes.decidir("entrega_concluida", cnpj, ...)` → `NAO`, ou embarcador `desligado` → `fechar_canhoto(..., "cliente ou tela desligou")`.
4. `buscar_servico(service_id)` → `None` → segue pendente.
5. PDF: `MANUAL` → `canhoto_manual(codigo)`; `OK` → `gerar_pdf(servico)`. `None` → segue pendente. Maior que `MAX_BYTES_ANEXO` → `fechar_canhoto(..., "canhoto grande demais")`.
6. Destinos: decisão `PILOTO` → só o piloto, com a faixa "iria para X"; senão os e-mails gravados em `destinatarios` da linha.
7. Envia (teto de `max_envios`, pausa entre envios). Certo → `fechar_canhoto(..., "enviado")`. Falhou → `contar_falha_canhoto`; na 3ª → `fechar_canhoto(..., "erro de envio")`.

- [ ] **Step 1: Testes que falham**

`test_montar_email_entrega.py`:
```python
def test_email_do_canhoto(self):
    d = m.dados_do_servico(_servico(), EMBARCADOR, "48212", True)
    self.assertEqual(m.montar_assunto_canhoto(d), "Freshlog | Canhoto do pedido PS-36327 (NF 48212)")
    h = m.montar_html_canhoto(d, PORTAL)
    for t in ("CANHOTO VALIDADO", "Canhoto do pedido PS-36327", "foi validado",
              "O <strong>canhoto assinado</strong> segue em anexo neste e-mail (PDF)."):
        self.assertIn(t, h)
```

`test_pendencias_canhoto.py` (arquivo novo, no molde da `Base` de `test_notificar_entrega_concluida.py`. Ajudantes: `_pendente(sid, dias_atras=0, destinatarios="cliente@x.com")` registra o serviço `#PS-{sid}` como `ENVIADO`, marca a pendência e ajusta `enviado_em` para `dias_atras` antes de `AGORA`; `_rodar(sit, pdf=None, manual=None, servico=<não dado>, desligado=False, enviar_ok=True, **kw)` chama `processar_pendencias` com `situacao_canhoto=lambda s: sit`, `gerar_pdf=lambda s: pdf`, `canhoto_manual=lambda cod: manual`, `buscar_nf=lambda cod: "900"`, `fallback_acao="ENVIAR"`, e `buscar_servico` devolvendo o serviço do id pedido, ou `None` quando `servico=None` é passado; `_arquivo(nome)` grava um PDF falso):
```python
def test_sai_depois_de_aprovar(self):
    self._pendente(1); c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
    e = self.enviados[0]
    self.assertEqual((e["to"], e["assunto"], len(e["anexos"]), c["enviados"]),
                     (["cliente@x.com"], "Freshlog | Canhoto do pedido PS-1 (NF 900)", 1, 1))
    self.assertEqual(fp.pendencias_canhoto(self.conn), [])

def test_nao_sai_duas_vezes(self):
    self._pendente(1); self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf")); self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
    self.assertEqual(len(self.enviados), 1)

def test_ainda_em_validacao_espera(self):
    self._pendente(1); c = self._rodar(sit=sc.EM_VALIDACAO)
    self.assertEqual((c["aguardando"], len(self.enviados), len(fp.pendencias_canhoto(self.conn))), (1, 0, 1))

def test_upload_manual_manda_o_pdf_manual(self):
    self._pendente(1); manual = self._arquivo("manual.pdf")
    self._rodar(sit=sc.MANUAL, manual=manual, pdf=self._arquivo("outro.pdf"))
    self.assertEqual(self.enviados[0]["anexos"][0][0], manual)

def test_cliente_desligou_fecha_sem_enviar(self):
    self._pendente(1); c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), desligado=True)
    self.assertEqual((c["fechados_sem_envio"], len(self.enviados), fp.pendencias_canhoto(self.conn)), (1, 0, []))

def test_tela_em_piloto_manda_so_ao_piloto(self):
    self._pendente(1); self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), fallback_acao="PILOTO", fallback_piloto="piloto@x.com")
    self.assertEqual(self.enviados[0]["to"], ["piloto@x.com"]); self.assertIn("iria para cliente@x.com", self.enviados[0]["html"])

def test_pdf_ainda_nao_saiu_segue_pendente(self):
    self._pendente(1); self._rodar(sit=sc.OK, pdf=None)
    self.assertEqual(len(fp.pendencias_canhoto(self.conn)), 1)

def test_servico_sumido_segue_pendente_e_expira(self):
    self._pendente(1, dias_atras=3); self._rodar(sit=sc.OK, servico=None)
    self.assertEqual(len(fp.pendencias_canhoto(self.conn)), 1)
    self._pendente(2, dias_atras=31); c = self._rodar(sit=sc.OK, servico=None)
    self.assertEqual(c["fechados_sem_envio"], 1)
    self.assertEqual([r["service_id"] for r in fp.pendencias_canhoto(self.conn)], [1])

def test_smtp_falho_tres_vezes_fecha(self):
    self._pendente(1)
    for _ in range(3): self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), enviar_ok=False)
    self.assertEqual(fp.pendencias_canhoto(self.conn), [])
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest notificacao_entregas.test_pendencias_canhoto notificacao_entregas.test_montar_email_entrega`. Esperado: FAIL.

- [ ] **Step 3: Implementar.** Em `main`, depois de `processar`, só com a chave ligada e fora do `--modo-teste`: `processar_pendencias(...)` com `gerar_pdf=lambda s: canhoto_pdf(s, config, vuupt_entregas.CANHOTOS_DIR, reserva=lambda: vuupt_entregas.baixar_canhoto_pdf(token, regras.checklist_id_com_foto(s), codigo))` e `buscar_servico=lambda sid: dados_cliente.buscar_servico(token, sid)`. O teto de envios é compartilhado: `max_envios = MAX_ENVIOS_POR_RODADA - (enviados + pilotos da rodada)`. Somar os contadores ao log final.

- [ ] **Step 4: Rodar e ver passar** — toda a pasta: `py -3.11 -m unittest discover -s notificacao_entregas -t . -p "test_*.py"`. Esperado: OK.

- [ ] **Step 5: Commit** — `Entregas: segundo e-mail com o canhoto quando a equipe valida ou sobe a foto certa`.

---

### Task 9: Páginas Canhotos e Canhotos pendentes

**Files:**
- Modify: `nucleo/canhotos_manuais.py` (`pendentes`), `painel_agentes/painel_agentes.py` (`revisar_canhoto`, linha ~5785), `painel_agentes/templates/canhotos.html` (o `fetch` da linha ~103), `painel_agentes/templates/canhotos_pendentes.html`
- Test: `nucleo/test_canhotos_manuais.py`, `painel_agentes/test_canhotos_pendentes_tela.py`

**Interfaces:**
- Consumes: `situacao_canhoto.aviso_revisao` (Tarefa 6).
- Produces: cada linha de `canhotos_manuais.pendentes(...)["linhas"]` ganha `motivo` (`""` ou `"Foto reprovada pela equipe em DD/MM"`); `POST /api/canhotos/<id>/revisar` devolve também `"aviso": str`.

- [ ] **Step 1: Testes que falham**

`nucleo/test_canhotos_manuais.py`, na classe `Pendentes` (o `self.pedido(codigo, data_rota, qtd=0, ...)` do arquivo devolve o id da parada). Ajudante novo `_reprovado(pid, por="HUMANO", validado_em="2026-12-14 10:00:00")`: insere em `nucleo_comprovantes` um `CANHOTO` com `resultado_validacao='REPROVADO'`, `validado_por=por`, `validado_em` e `uuid` único.
```python
def test_reprovado_por_humano_entra_mesmo_com_checklist(self):
    self._reprovado(self.pedido("PS-7", "2026-10-06", qtd=1))
    linhas = cm.pendentes(self.conn, "2026-08-10")["linhas"]
    self.assertEqual([(l["codigo"], l["motivo"]) for l in linhas], [("PS-7", "Foto reprovada pela equipe em 14/12")])

def test_reprovado_so_pela_ia_nao_entra(self):
    self._reprovado(self.pedido("PS-7", "2026-10-06", qtd=1), por="IA")
    self.assertEqual(cm.pendentes(self.conn, "2026-08-10")["linhas"], [])

def test_com_canhoto_manual_sai_da_lista(self):
    self._reprovado(self.pedido("PS-7", "2026-10-06", qtd=1)); cm.salvar(self.conn, "PS-7", 7, b"%PDF-1", "hugo")
    self.assertEqual(cm.pendentes(self.conn, "2026-08-10")["linhas"], [])

def test_quem_nunca_teve_foto_continua_com_motivo_vazio(self):
    self.pedido("PS-1", "2026-10-01")
    self.assertEqual([l["motivo"] for l in cm.pendentes(self.conn, "2026-08-10")["linhas"]], [""])
```

`painel_agentes/test_canhotos_pendentes_tela.py`: a página mostra o texto "Foto reprovada pela equipe" quando a linha tem `motivo`; e o `POST /api/canhotos-pendentes` aceita o upload para um pedido reprovado por humano (resposta `{"ok": true}`).

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest nucleo.test_canhotos_manuais` e, de dentro de `painel_agentes/`, `py -3.11 -m unittest test_canhotos_pendentes_tela`. Esperado: FAIL.

- [ ] **Step 3: Implementar.**
  - `pendentes`: a condição `ped.qtd_checklists = 0 AND NOT EXISTS (comprovante CANHOTO/ASSINATURA)` vira `((essa condição) OR EXISTS (SELECT 1 FROM nucleo_comprovantes c WHERE c.parada_id = p.id AND c.tipo = 'CANHOTO' AND c.resultado_validacao = 'REPROVADO' AND c.validado_por = 'HUMANO'))`. O `canhotos_manuais` continua excluindo. `motivo` sai da maior `validado_em` desses comprovantes.
  - `revisar_canhoto`: com a chave `notificacao_entregas.validacao_canhoto.ativo` ligada, acrescenta `"aviso": situacao_canhoto.aviso_revisao(conn, comprovante_id, resultado)`; desligada, `"aviso": ""`. Import dentro da função, como os outros da rota. Erro no aviso nunca derruba a revisão.
  - `canhotos.html`: depois do `fetch`, se a resposta trouxer `aviso`, mostrar no mesmo lugar onde a tela já mostra o resultado da revisão.
  - `canhotos_pendentes.html`: `l.motivo` em texto pequeno embaixo do código do pedido.

- [ ] **Step 4: Rodar e ver passar** — os comandos do Step 2. Esperado: OK. Conferir o Jinja dos dois templates (`Environment(...).get_template`) e `py -3.11 -m py_compile painel_agentes/painel_agentes.py`.

- [ ] **Step 5: Commit** — `Canhotos: foto reprovada pela equipe aparece em Canhotos pendentes e a página avisa quando o canhoto vai ao cliente`.

---

## Verificação final (antes de dizer que terminou)

Rodar, cada um no seu comando, com `CHAVES_SISTEMA_IGNORAR_TELA=1`:

```
py -3.11 -m unittest test_preferencias_notificacao test_controle_notificacoes test_notificar_nfs_em_rota test_chaves_sistema test_resumo_diario_embarcador
py -3.11 -m unittest discover -s notificacao_entregas -t . -p "test_*.py"
py -3.11 -m unittest portal_cliente.test_status_nucleo portal_cliente.test_fonte_nucleo portal_cliente.test_tentativas portal_cliente.test_notificacoes_portal
py -3.11 -m unittest nucleo.test_canhotos_manuais
(de dentro de painel_agentes/)  py -3.11 -m unittest test_notificacoes_tela test_canhotos_pendentes_tela
```
Esperado: tudo OK. `test_resumo_diario_embarcador` entra para provar que o resumo das 20h não mudou.

Depois, com o Hugo: review de segurança do diff (toca `portal_cliente/`), bancada de homologação, deploy com a chave do canhoto desligada e o "Em rota" em piloto (seção "Entrega" da spec). No deploy: instalar as duas units novas (`--units --timers stokki-notificar-em-rota.timer`), reiniciar `portal-cliente` e `painel-agentes`, e provar com `notificar_em_rota.py --modo-teste` como `www-data`.

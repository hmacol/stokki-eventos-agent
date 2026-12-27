# Mudar a data de uma rota: plano de construção

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Botão "Mudar data" no card da rota do `/planejamento` que passa uma rota (rascunho ou enviada não iniciada) para outro dia, com escolha de motorista e avisos.

**Architecture:** Uma função local em `rascunhos_rota.py` troca dia, hora de saída, lote e nome de um rascunho em edição. Um módulo novo `painel_agentes/mudar_data_rota.py` orquestra: rascunho muda direto; rota enviada é cancelada na Vuupt, muda de dia, recebe o motorista escolhido e é reenviada, tudo com funções que já existem. Avisos em dois módulos: `aviso_rota_adiada.py` (equipe e embarcadores) e `nucleo/avisos_app_whatsapp.py` (motorista mantido).

**Tech Stack:** Python 3.11, Flask, SQLite, `unittest`, JS puro no template `planejamento_rotas.html`.

**Spec:** `docs/superpowers/specs/2026-12-22-mudar-data-rota-design.md` (ler antes; as regras citadas aqui como "regra N" são as de lá).

## Global Constraints

- Base: `origin/master`. Trabalhar num worktree novo, ramo `mudar-data-rota`. O working tree principal está no meio de um merge: não usar.
- O spec e este plano estão sem commit no working tree principal. Ao criar o worktree, copiar os dois para os mesmos caminhos dentro dele e incluí-los no primeiro commit.
- Commit só local e só depois do OK do Hugo para commits locais. Nunca push, nunca `git add -A`. Mensagem: `Planejamento: <o que mudou e por quê>`.
- Sempre `py -3.11`. Testes do painel rodam de dentro de `painel_agentes/`; testes de `nucleo/` e `regras/` rodam da raiz. Nunca os dois no mesmo comando. Suítes antigas: `CHAVES_SISTEMA_IGNORAR_TELA=1`.
- Nenhum teste toca a Vuupt, a Stokki, o WhatsApp ou o `dados/dados.db` real: banco em pasta temporária, clientes externos simulados.
- Não ler nem copiar `config.yaml`. Nenhuma chamada nova à API da Vuupt: só `cancelar_rota_enviada`, `enviar_rascunho` (via `confirmar_envio_rascunhos`) e `trocar_motorista`.
- Só o painel e os módulos citados mudam. Sem mudança no app do motorista.
- Toda recusa devolve o motivo escrito (texto que vai para a tela).
- Comentários e strings de log sem acento onde o arquivo já segue esse padrão; texto que aparece para pessoas tem acento.
- Template: `url_for()`/caminhos como o arquivo já faz; nada de caminho absoluto novo.
- Arquivo ou rota novos entram no `MAPA_DO_SISTEMA.txt` no mesmo commit.

## Review Focus

1. Rota enviada que já foi cancelada ou apagada na Vuupt por fora: `cancelar_rota_enviada` devolve ok sem cancelar nada; a mudança tem que seguir normalmente (Task 5).
2. Reenvio que tira todas as paradas ou falha: a rota fica em "Pendentes de envio" do novo dia com o erro, e o aviso da equipe diz que o reenvio falhou (Task 5).
3. Dia de destino sem lote, seguido de uma geração de lote naquele dia (rodada das 16h): a rota movida continua na tela (Task 1).
4. Mudar duas vezes, ou voltar para o dia original: o nome renumera sem colidir e o histórico guarda só a última mudança (Task 1).
5. Segundo clique (ou segunda aba) repetindo a mesma mudança depois da primeira terminar: recusa "A rota já é de DD/MM." sem tocar a Vuupt (Task 5).

---

### Task 1: `rascunhos_rota.mudar_data` (rascunho em edição troca de dia)

**Files:**
- Modify: `painel_agentes/rascunhos_rota.py` (migração junto das de `oferta_agendada_em`; função nova depois de `duplicar_rascunho`)
- Test: `painel_agentes/test_mudar_data_rota.py` (novo; montar como `test_oferta_agendada.py`: `DB_PATH` em pasta temporária, `mapa_util.carregar_remetentes_por_sender_id` simulado, lote criado com `criar_lote_rascunhos`)

**Interfaces:**
- Produces:
  - Colunas novas em `rascunhos_rota`: `adiada_de TEXT`, `adiada_motivo TEXT`, `adiada_por TEXT`, `adiada_em TEXT`.
  - `mudar_data(rascunho_id: int, nova_data: date, usuario: str, motivo: str | None = None, hoje: date | None = None) -> dict` devolve `{"de": "2026-12-22", "para": "2026-12-23", "nome_antigo": str, "nome": str, "avisos": list[str]}`. Toda recusa é `ValueError` com o texto.

Regras da função (regras 5, 8, 9, 10, 13 e 22 do spec):

- Só status `RASCUNHO` ou `ERRO_ENVIO`; outro status: `ValueError(f"Só rota em edição muda de dia por aqui (status={status}).")`.
- `nova_data < hoje`: `"O novo dia não pode ser anterior a hoje."`. `nova_data` igual à atual: `f"A rota já é de {DD/MM}."`. Inexistente: `"Rota não encontrada."`. Corrida Lalamove lançada: `_recusar_se_lalamove_com_corrida`.
- `start_at`: `roteirizacao_dados.start_at_na_hora(nova_data, hora_saida_de_start_at(start_at_atual))`; hora ilegível cai em `start_at_rota(nova_data)`.
- `lote_id`: `_lote_ativo_id(conn, nova_data)`; sem lote no destino, `f"{nova_data.isoformat()}-{uuid.uuid4().hex[:8]}"`.
- Nome que casa exatamente `^Planejamento - \d{2}/\d{2}/\d{4} - #\d+$` vira `f"Planejamento - {nova_data:%d/%m/%Y} - #{_proximo_numero_ordem(conn, nova_data)}"` (calcular antes de gravar a data nova). Outro nome fica; se já existir no lote de destino, `_nome_copia(conn, nome, lote_destino)`.
- `oferta_agendada_em` e `oferta_agendada_erro` viram `NULL`; se havia agendamento, entra em `avisos`: `"A publicação agendada foi retirada: agende de novo no novo dia."`.
- `lalamove_lancar_em` preenchido mantém a hora no novo dia e zera `lalamove_lancar_tentativas`.
- Grava `adiada_de` (dia anterior), `adiada_motivo`, `adiada_por`, `adiada_em` (agora local), sobrescrevendo a mudança anterior. `_tocar`.
- `rascunhos_plano_original` não muda (a foto do plano fica no lote em que o pedido nasceu).
- Depois do commit, `_avisar_freshhub` com `eventos_freshhub.roteirizados(config, paradas, rascunho_id=..., rota_nome=<nome novo>, data_alvo=<nova>)`, como `criar_lote_rascunhos` faz.

- [ ] **Step 1: Escrever os testes que falham**

```python
HOJE = date(2026, 12, 22); AMANHA = date(2026, 12, 23)

def test_muda_dia_hora_lote_e_nome(self):
    # rascunho "Planejamento - 22/12/2026 - #7", start_at "2026-12-22T16:15:00Z" (13h15 BRT), sem lote em 23/12
    r = rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
    novo = rascunhos_rota.buscar_rascunho(self.rid)
    self.assertEqual((r["de"], r["para"]), ("2026-12-22", "2026-12-23"))
    self.assertEqual(novo["data_alvo"], "2026-12-23")
    self.assertEqual(novo["start_at"], "2026-12-23T16:15:00Z")
    self.assertEqual(novo["nome"], "Planejamento - 23/12/2026 - #1")
    self.assertTrue(novo["lote_id"].startswith("2026-12-23-"))
    self.assertEqual((novo["adiada_de"], novo["adiada_por"]), ("2026-12-22", "hugo"))
    self.assertEqual([p["service_id"] for p in novo["paradas"]], [1, 2, 3])          # mesma ordem
    self.assertEqual([x["id"] for x in rascunhos_rota.listar_rascunhos_do_dia(AMANHA)], [self.rid])
    self.assertEqual(rascunhos_rota.listar_rascunhos_do_dia(HOJE), [])

def test_entra_no_lote_do_destino_e_numera_depois_do_maior(self):
    # 23/12 ja tem "Planejamento - 23/12/2026 - #4"
    ...  # nome == "Planejamento - 23/12/2026 - #5"; lote_id == lote_ativo(AMANHA)

def test_nome_digitado_fica_e_repetido_ganha_sufixo(self):
    ...  # "Litoral" fica "Litoral"; com outro "Litoral" no destino vira "Litoral (cópia)"

def test_recusas_nao_mudam_nada(self):
    # dia anterior a hoje, mesmo dia, status ENVIADO, status OFERTADA, lalamove_order_id preenchido, id inexistente
    ...  # cada uma: assertRaises(ValueError) e data_alvo intacta

def test_publicacao_agendada_e_retirada_com_aviso(self):
    ...  # oferta_agendada_em None; "publicação agendada" in r["avisos"][0]

def test_rodada_no_destino_nao_esconde_a_rota_movida(self):          # Review Focus 3
    rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
    rascunhos_rota.criar_lote_rascunhos(AMANHA, [{"nome": "Planejamento - 23/12/2026 - #2", "start_location_base_id": 1,
                                                  "start_at": "2026-12-23T09:00:00Z", "sublote": []}],
                                        lote_id=rascunhos_rota.lote_ativo(AMANHA))
    self.assertEqual(len(rascunhos_rota.listar_rascunhos_do_dia(AMANHA)), 2)
    self.assertIn(1, rascunhos_rota.service_ids_em_rascunho_vivo(HOJE))

def test_mudar_duas_vezes_e_voltar(self):                             # Review Focus 4
    ...  # 22 -> 23 -> 22: nome "Planejamento - 22/12/2026 - #N" sem repetir nome vivo do dia 22; adiada_de == "2026-12-23"
```

- [ ] **Step 2: Rodar e ver falhar**

Run (de `painel_agentes/`): `py -3.11 -m unittest test_mudar_data_rota -v`
Expected: FAIL com `AttributeError: module 'rascunhos_rota' has no attribute 'mudar_data'`

- [ ] **Step 3: Implementar a migração e `mudar_data` em `painel_agentes/rascunhos_rota.py`** conforme as regras acima, numa única transação.

- [ ] **Step 4: Rodar e ver passar**

Run: `py -3.11 -m unittest test_mudar_data_rota test_oferta_agendada -v`
Expected: PASS

- [ ] **Step 5: Commit** `Planejamento: rascunho em edicao pode mudar de dia (dia, hora de saida, lote, nome e historico)`

---

### Task 2: oferta escolhida pelo app acompanha a data e checagem da janela

**Files:**
- Modify: `regras/ofertas_rota.py` (função nova depois de `buscar_por_rascunho`)
- Modify: `painel_agentes/planejamento_rotas.py` (`checar_reagendamento_dia_fixo`)
- Test: `regras/test_ofertas_rota_mudar_data.py` (novo), `painel_agentes/test_mudar_data_rota.py`

**Interfaces:**
- Produces:
  - `ofertas_rota.mudar_data_oferta(rascunho_id: int, nova_data: str) -> dict | None`: se a oferta do rascunho está `ESCOLHIDA`, grava `data_alvo = nova_data` e `sincronizado_em = NULL` (para o próximo `push_ofertas_vps` reenviar) e devolve a linha; senão devolve `None` sem mexer.
  - `planejamento_rotas.checar_reagendamento_dia_fixo(service_ids, data, com_agendados: bool = False) -> dict`: com `com_agendados=True` o resultado ganha `"agendados": [{"service_id": int, "codigo": str, "data": "AAAA-MM-DD"}]`, um item por serviço cujo `fora_dia_fixo.data_agendada(servico)` existe e é diferente de `data`. Sem o parâmetro, o resultado é o de hoje, sem a chave.

- [ ] **Step 1: Testes que falham**

```python
# regras/test_ofertas_rota_mudar_data.py (banco temporario, como os outros testes de regras/)
def test_escolhida_acompanha_e_volta_pra_fila_de_push(self):
    # oferta do rascunho 7: ESCOLHIDA, data_alvo 2026-12-22, sincronizado_em preenchido
    linha = ofertas_rota.mudar_data_oferta(7, "2026-12-23")
    self.assertEqual(linha["escolhido_por"], 47084)
    self.assertEqual(ofertas_rota.buscar_por_rascunho(7)["data_alvo"], "2026-12-23")
    self.assertEqual([o["rascunho_id"] for o in ofertas_rota.listar_pendentes_de_envio()], [7])

def test_aberta_ou_inexistente_nao_muda(self):
    ...  # devolve None; data_alvo e sincronizado_em intactos

# painel_agentes/test_mudar_data_rota.py (VuuptClient.buscar_servico_por_id simulado)
def test_checagem_lista_agendados_de_outra_data(self):
    # servico 1 sem scheduled_start; 2 agendado 2026-12-23; 3 agendado 2026-12-26
    r = planejamento_rotas.checar_reagendamento_dia_fixo([1, 2, 3], "2026-12-23", com_agendados=True)
    self.assertEqual([(a["service_id"], a["data"]) for a in r["agendados"]], [(3, "2026-12-26")])

def test_checagem_sem_o_parametro_fica_igual(self):
    self.assertNotIn("agendados", planejamento_rotas.checar_reagendamento_dia_fixo([1], "2026-12-23"))
```

- [ ] **Step 2: Rodar e ver falhar**

Run (raiz): `py -3.11 -m unittest regras.test_ofertas_rota_mudar_data -v`; (de `painel_agentes/`): `py -3.11 -m unittest test_mudar_data_rota -v`
Expected: FAIL (`mudar_data_oferta` não existe; `com_agendados` não é aceito)

- [ ] **Step 3: Implementar as duas mudanças.** Em `checar_reagendamento_dia_fixo` o serviço já é carregado uma vez por pedido no laço: calcular o agendado ali, antes do `continue` do dia fixo.

- [ ] **Step 4: Rodar e ver passar**, incluindo as suítes vizinhas: `py -3.11 -m unittest regras.test_prioridade_ofertas -v` (raiz) e `py -3.11 -m unittest test_mudar_data_rota test_planejamento_sem_servico -v` (painel).

- [ ] **Step 5: Commit** `Planejamento: oferta escolhida pelo app acompanha a nova data e a checagem lista pedidos agendados para outro dia`

---

### Task 3: aviso de rota adiada (equipe e embarcadores)

**Files:**
- Create: `painel_agentes/aviso_rota_adiada.py`
- Modify: `controle_notificacoes.py` (dicionário de tipos, depois de `rota_cancelada`)
- Test: `painel_agentes/test_aviso_rota_adiada.py` (novo; montar como `test_aviso_rota_cancelada.py`)

**Interfaces:**
- Consumes: de `aviso_rota_cancelada`: `agrupar_por_embarcador`, `_com_nf`, `_embarcador_do_sender`, `_postar_grupo`, `_data_br`, `NOME_GRUPO`.
- Produces:
  - Tipo `"rota_adiada": {"rotulo": "Rota adiada", "destino": "embarcador", "canais": ("email",), "quando": "botão Mudar data do Planejamento"}`.
  - `aviso_rota_adiada.avisar(rascunho: dict, de: str, para: str, motivo: str, por: str, config: dict, *, avisar_embarcadores: bool, desfecho: str, sairam: dict[str, str] | None = None, db_path=None) -> dict` devolve `{"grupo": bool, "embarcadores": [{"nome", "codigos", "aviso"}]}`. `rascunho` é o retrato de ANTES da mudança (nome, motorista e paradas antigos). Nunca levanta exceção.

Textos fixos (regras 14 e 15):

- Embarcador: `"A rota de entrega de 22/12 foi adiada para 23/12: {motivo}.\nPedidos afetados: PS-1 · NF 123, PS-3 · NF 456."` (um pedido: `Pedido afetado`).
- Grupo, nesta ordem de linhas:
  `Rota adiada · {nome} · {motorista ou 'sem motorista'} · de 22/12 para 23/12`
  `Motivo: {motivo}`
  `Adiada por {por}`
  `Reenvio: {desfecho}`
  `Saíram da rota e voltaram ao pool: PS-9 (motivo); PS-8 (motivo)` (só se `sairam`)
  `{n} pedido(s) · {k} embarcador(es):`
  uma linha por embarcador `{nome} ({n}): {códigos com NF} · {aviso}`, e as prévias de piloto no fim, como no cancelamento.
- Caixa desmarcada: `aviso` de cada embarcador é `"não avisado (caixa desmarcada)"`, nenhuma conversa é aberta e `controle_notificacoes` não é consultado.
- Caixa marcada: `cn.decidir("rota_adiada", cnpj, fallback_acao="PILOTO", fallback_piloto=<forcar_destino dos chamados ou "piloto">, db_path=db_path)`. O tipo nasce em piloto mesmo com `forcar_destino` vazio. `ENVIAR` abre o chamado com `origem=ch.ORIGEM_SISTEMA`, `status=ch.STATUS_RESPONDIDO`, `assunto="Rota adiada"`, `area="entrega"`, `pedido_ref=<primeiro código>`. `PILOTO` guarda a prévia. `NAO` devolve `"NÃO avisado ({motivo})"`.

- [ ] **Step 1: Testes que falham**

```python
def test_caixa_desmarcada_so_posta_no_grupo(self):
    r = ara.avisar(RASCUNHO, "2026-12-22", "2026-12-23", "chuva na serra", "hugo", {}, avisar_embarcadores=False,
                   desfecho="reenviada para João", db_path=self.db)
    self.assertTrue(r["grupo"])
    self.assertEqual({e["aviso"] for e in r["embarcadores"]}, {"não avisado (caixa desmarcada)"})
    self.assertEqual(self._chamados(), [])
    self.assertIn("Rota adiada · #3 ZONA NORTE · João · de 22/12 para 23/12", self._ultimo_post_do_grupo())
    self.assertIn("Reenvio: reenviada para João", self._ultimo_post_do_grupo())

def test_sem_linha_na_tela_e_sem_forcar_destino_e_piloto(self):
    r = ara.avisar(..., config={}, avisar_embarcadores=True, ...)
    self.assertEqual(self._chamados(), [])
    self.assertIn("Prévia para Alfa:", self._ultimo_post_do_grupo())
    self.assertIn("foi adiada para 23/12: chuva na serra.", self._ultimo_post_do_grupo())

def test_tipo_ligado_na_tela_abre_conversa_respondida(self):
    # notificacoes_controle: ('rota_adiada', 'LIGADO')
    ...  # um chamado por embarcador, status RESPONDIDO, assunto "Rota adiada", texto com os pedidos dele e NF

def test_sairam_entra_no_grupo(self):
    ...  # sairam={"PS-9": "em espera na Stokki"} -> "Saíram da rota e voltaram ao pool: PS-9 (em espera na Stokki)"

def test_falha_no_chat_nao_derruba(self):
    ...  # ch.conectar levanta -> r["grupo"] True, avisos "NÃO avisado (erro: ...)"
```

- [ ] **Step 2: Rodar e ver falhar** (de `painel_agentes/`): `py -3.11 -m unittest test_aviso_rota_adiada -v` → `ModuleNotFoundError: aviso_rota_adiada`

- [ ] **Step 3: Criar `aviso_rota_adiada.py` e registrar o tipo em `controle_notificacoes.py`.**

- [ ] **Step 4: Rodar e ver passar**: `py -3.11 -m unittest test_aviso_rota_adiada test_aviso_rota_cancelada -v` (painel) e, da raiz, `py -3.11 -m unittest test_controle_notificacoes -v` (se algum teste contar os tipos, atualizar a contagem).

- [ ] **Step 5: Commit** `Planejamento: aviso de rota adiada no grupo da equipe e, com a caixa marcada, ao embarcador (tipo rota_adiada nasce em piloto)`

---

### Task 4: motorista mantido recebe "rota adiada" em vez de "rota cancelada"

**Files:**
- Modify: `nucleo/avisos_app_whatsapp.py` (`_DDL`, textos, `exemplos`, ramo `cancelada` de `_avisos_de_rotas`)
- Test: `nucleo/test_avisos_app_whatsapp.py`

**Interfaces:**
- Produces:
  - Tabela `avisos_app_adiamentos (rota_id INTEGER PRIMARY KEY, para_data TEXT NOT NULL, criado_em TEXT NOT NULL)` no `_DDL`.
  - `registrar_adiamento(conn, rota_id: int, para_data: str) -> None`: garante o `_DDL`, `INSERT OR REPLACE`, não faz commit.
  - `texto_rota_adiada(nome: str, quando: str, para_data: str) -> str`: `"Olá, {Primeiro}! A sua rota {quando} foi adiada para o dia {DD/MM}. Ela vai aparecer de novo no app para você aceitar. Se tiver qualquer dúvida, é só responder esta mensagem."`
  - No ramo `cancelada` de `_avisos_de_rotas`: havendo linha em `avisos_app_adiamentos` para a rota, o aviso sai com tipo `"rota_adiada"`, chave `f"rota:{id}:adiada"` e o texto acima; o `aplicar` é o mesmo (marca `cancelada_avisada`). Sem linha, tudo como hoje.
  - `exemplos()` ganha o quinto texto (`"rota_adiada"`); o docstring do módulo lista o aviso novo.

Limite aceito (regra 21): o aviso sai nas mesmas condições do "rota cancelada" de hoje, ou seja, quando a rota antiga era de hoje ou de amanhã e o motorista já tinha sido avisado dela. Rota mais distante que isso ele ainda não conhecia.

- [ ] **Step 1: Testes que falham**

```python
def test_rota_cancelada_com_adiamento_vira_rota_adiada(self):
    # rota 50 de hoje, ja avisada ao motorista, agora CANCELADA
    avisos_app_whatsapp.registrar_adiamento(self.conn, 50, "2026-12-23")
    avisos = avisos_app_whatsapp.coletar(self.conn, CONFIG, agora=AGORA)
    self.assertEqual([a["tipo"] for a in avisos], ["rota_adiada"])
    self.assertIn("foi adiada para o dia 23/12", avisos[0]["texto"])
    avisos[0]["aplicar"]()
    self.assertEqual(avisos_app_whatsapp.coletar(self.conn, CONFIG, agora=AGORA), [])   # nao repete nem manda "cancelada"

def test_cancelada_sem_adiamento_continua_rota_cancelada(self):
    ...  # tipo == "rota_cancelada", texto de hoje

def test_adiamento_de_rota_que_o_motorista_nao_conhecia_nao_avisa(self):
    ...  # linha sem `avisada`: nenhum aviso
```

- [ ] **Step 2: Rodar e ver falhar** (raiz): `py -3.11 -m unittest nucleo.test_avisos_app_whatsapp -v`

- [ ] **Step 3: Implementar.**

- [ ] **Step 4: Rodar e ver passar**: `py -3.11 -m unittest nucleo.test_avisos_app_whatsapp nucleo.test_avisos_app_whatsapp_job -v`

- [ ] **Step 5: Commit** `App motoristas: rota adiada com o mesmo motorista avisa "adiada para DD/MM" em vez de "cancelada"`

---

### Task 5: orquestração, endpoints e mapa

**Files:**
- Create: `painel_agentes/mudar_data_rota.py`
- Modify: `painel_agentes/painel_agentes.py` (dois endpoints, junto de `/api/planejamento/cancelar-e-notificar`)
- Modify: `MAPA_DO_SISTEMA.txt` (módulos novos, endpoints, aviso novo ao motorista, tipo `rota_adiada`)
- Test: `painel_agentes/test_mudar_data_rota.py`, `painel_agentes/test_mudar_data_rota_tela.py` (novo; cliente de teste do Flask com sessão, como os outros `test_*_tela.py`)

**Interfaces:**
- Consumes: `rascunhos_rota.mudar_data`, `cancelar_rota_enviada`, `trocar_motorista`, `buscar_rascunho`, `_recusar_se_lalamove_com_corrida`; `planejamento_rotas.despublicar_oferta_rascunho`, `confirmar_envio_rascunhos`, `checar_reagendamento_dia_fixo(..., com_agendados=True)`, `placas_veiculos_vuupt`; `regras.ofertas_rota.mudar_data_oferta`, `buscar_por_rascunho`; `avisar_motoristas_rotas.push_ofertas_vps`; `nucleo.ofertas_rota_enviada.config_ofertas`, `rota_do_rascunho`, `ofertar_pela_equipe`; `nucleo.avisos_app_whatsapp.registrar_adiamento`; `aviso_rota_adiada.avisar`; `regras.veiculos.verificar_carro`, `trava_sem_carro_ligada`.
- Produces:
  - `mudar_data_rota.checar(rascunho_id: int, data: str, hoje: date | None = None) -> dict`: `{"ok": True, "status": str, "motorista_nome": str | None, "fora_do_dia": [...], "agendados": [...], "escolhida_pelo_app": bool, "publicada": bool}` ou `{"ok": False, "erro": str}` (mesmas recusas de dia do Task 1). Só lê.
  - `mudar_data_rota.mudar(rascunho_id: int, nova_data: date, *, usuario: str, config: dict, motivo: str = "", motorista: str = "manter", agent_id: int | None = None, vehicle_id: int | None = None, motorista_nome: str | None = None, avisar_embarcadores: bool = False, hoje: date | None = None) -> dict`.
    - Recusa: `{"ok": False, "erro": str}`.
    - Rascunho: `{"ok": True, "tipo": "rascunho", "de", "para", "nome", "avisos": [str]}`.
    - Enviada: `{"ok": True, "tipo": "enviada", "de", "para", "nome", "reenvio": {"ok": bool, "erro"?: str, "aviso"?: str}, "sairam": {codigo: motivo}, "oferta": None | {"ok": bool, "erro"?: str}, "aviso": <retorno de aviso_rota_adiada.avisar>, "avisos": [str]}`.
  - `POST /api/planejamento/checar-mudanca-data` corpo `{rascunho_id, nova_data}`; `POST /api/planejamento/mudar-data` corpo `{rascunho_id, nova_data, motivo, motorista, agent_id, vehicle_id, motorista_nome, avisar_embarcadores}`. Os dois com `@requer_auth(niveis=("total", "operador", "logistica"))`, `@exige_mesma_origem`; o segundo também `@bloqueia_planejamento_passado`. O campo se chama `nova_data` (não `data_alvo`) para a trava de dia passado olhar o dia de origem pelo `rascunho_id`. Data inválida ou corpo incompleto: 400 com `{"erro"}`. Recusa de negócio: 200 com `{"ok": False, "erro"}`, como `cancelar-e-notificar`.

Comportamento de `mudar`:

**Rascunho** (`RASCUNHO`, `ERRO_ENVIO`, `OFERTADA`):
1. `OFERTADA`: `despublicar_oferta_rascunho`; falhou, devolve o erro dele (motorista já escolheu: espera a sincronização). Deu certo: `push_ofertas_vps` e o aviso `"A publicação para motoristas foi retirada: publique de novo em DD/MM."`.
2. `rascunhos_rota.mudar_data(...)` sem motivo.
3. `ofertas_rota.mudar_data_oferta(id, nova)`; devolveu linha: `push_ofertas_vps` e o aviso `"{motorista} escolheu esta rota pelo app para DD/MM (dia antigo): avise a mudança."`.

**Enviada** (`ENVIADO`), na ordem. Os passos 1 a 3 são a validação; nenhum toca a Vuupt:
1. `motivo` limpo de espaços e cortado em 300; vazio: `"Informe o motivo da mudança de data."`.
2. Dia: as recusas do Task 1 (mesmo dia, dia anterior a hoje).
3. `motorista` em `("manter", "outro", "ofertar")`. `manter` sem `agent_id` no rascunho: `"A rota não tem motorista para manter."`. `outro` sem `agent_id`: `"Escolha o motorista."`. `ofertar` com `config_ofertas(config)["ativo"]` falso: `"Divulgação de rotas desligada (api_motorista.rota_sem_aceite.ativo). Ligue na tela Liberações."`. Corrida Lalamove lançada: recusa. Com `trava_sem_carro_ligada(config)`, `manter`/`outro` cujo `verificar_carro` acusa erro: recusa com o texto dele.
4. Guardar o retrato do rascunho (para o aviso) e a rota antiga do núcleo (`rota_do_rascunho`).
5. `cancelar_rota_enviada`; falhou: devolve o erro e nada mudou.
6. `rascunhos_rota.mudar_data(id, nova_data, usuario, motivo)`.
7. `outro`: `trocar_motorista(id, agent_id, vehicle_id, motorista_nome)`. `ofertar`: `trocar_motorista(id, None, None, None)`. `manter` com rota antiga no núcleo: `registrar_adiamento(conn, rota_antiga["id"], nova)` e commit.
8. `confirmar_envio_rascunhos([id], config)[0]` vira `reenvio`. `sairam` junta, com motivo, `codigos_nao_prontos` (`"não liberado na Stokki"`), `codigos_fechados`, `codigos_sem_servico` e `codigos_removidos` (`"já estava em outra rota"`).
9. `ofertar` com reenvio ok: `ofertar_pela_equipe(conn, rota_do_rascunho(conn, id)["id"], usuario, gmaps_key)`. Rota ausente no núcleo ou recusa: `oferta = {"ok": False, "erro": "oferta não aberta: clique Ofertar para motoristas no card"}` (ou o erro devolvido).
10. `aviso_rota_adiada.avisar(retrato, de, para, motivo, usuario, config, avisar_embarcadores=..., desfecho=..., sairam=...)`. `desfecho`: `"reenviada para {motorista}"`, `"reenviada sem motorista e ofertada aos motoristas"`, `"reenviada sem motorista; {erro da oferta}"` ou `"REENVIO FALHOU: {erro} (rota em Pendentes de envio de DD/MM)"`.
11. Devolver o resultado. Exceção entre os passos 6 e 10 não desfaz o que já foi feito: vira texto em `avisos` e o aviso da equipe sai mesmo assim (regra 16).

- [ ] **Step 1: Testes que falham** em `test_mudar_data_rota.py`. Dublês: `rascunhos_rota.cancelar_rota_enviada` (chama `reverter_para_rascunho` e devolve ok, contando as chamadas), `planejamento_rotas.confirmar_envio_rascunhos` (marca `ENVIADO` por SQL e devolve o resultado configurado), `push_ofertas_vps`, `ofertas_rota_enviada` (`config_ofertas`, `rota_do_rascunho`, `ofertar_pela_equipe`), `avisos_app_whatsapp.registrar_adiamento`, `aviso_rota_adiada.avisar`.

```python
def test_enviada_manter(self):
    r = mdr.mudar(self.rid, AMANHA, usuario="hugo", config={}, motivo="chuva", motorista="manter", hoje=HOJE)
    novo = rascunhos_rota.buscar_rascunho(self.rid)
    self.assertEqual((r["ok"], r["tipo"], novo["status"], novo["data_alvo"]), (True, "enviada", "ENVIADO", "2026-12-23"))
    self.assertEqual(novo["agent_id"], AGENTE)
    self.assertEqual(novo["adiada_motivo"], "chuva")
    self.registrar_adiamento.assert_called_once()                  # rota antiga do nucleo, "2026-12-23"
    self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada para João")
    self.assertEqual(self.avisar.call_args.args[0]["data_alvo"], "2026-12-22")   # retrato de antes

def test_enviada_outro_motorista(self): ...     # agent_id novo gravado; registrar_adiamento nao chamado
def test_enviada_ofertar(self): ...             # agent_id None; ofertar_pela_equipe chamado com a rota NOVA; r["oferta"]["ok"]
def test_ofertar_sem_rota_no_nucleo(self): ...  # r["ok"] True; r["oferta"] == {"ok": False, "erro": "oferta não aberta: clique Ofertar para motoristas no card"}

def test_recusas_nao_tocam_a_vuupt(self):
    casos = [dict(motivo=""), dict(motivo="x", motorista="outro"), dict(motivo="x", motorista="ofertar"),   # divulgacao desligada
             dict(motivo="x", nova_data=HOJE), dict(motivo="x", nova_data=date(2026, 12, 21)), dict(motivo="x", motorista="qualquer")]
    ...  # cada um: r["ok"] False, r["erro"] nao vazio, cancelar nao chamado, data_alvo intacta
    # + rota sem motorista com motorista="manter"; + lalamove_order_id preenchido; + trava_sem_carro ligada e motorista sem carro

def test_cancelamento_recusado_pela_vuupt_nao_muda_nada(self): ...   # cancelar devolve ok False (rota iniciada): erro repassado

def test_rota_ja_cancelada_por_fora_segue(self): ...                  # Review Focus 1: cancelar devolve ok sem cancelar; mudanca completa

def test_reenvio_falha_fica_pendente_no_novo_dia(self):               # Review Focus 2
    ...  # confirmar_envio devolve {"ok": False, "erro": "Rascunho sem paradas."}
    # r["ok"] True, r["reenvio"]["ok"] False, data_alvo 23/12, status != ENVIADO, desfecho começa com "REENVIO FALHOU"

def test_sairam_vem_no_resultado_e_no_aviso(self): ...   # codigos_nao_prontos ["PS-9"] -> r["sairam"] == {"PS-9": "não liberado na Stokki"}

def test_segundo_clique_e_recusado(self):                              # Review Focus 5
    ...  # mesma chamada duas vezes: a segunda "A rota já é de 23/12."; cancelar chamado 1 vez

def test_rascunho_ofertado_perde_a_publicacao(self): ...  # status RASCUNHO no novo dia; aviso "publique de novo em 23/12"; push chamado
def test_rascunho_ofertado_ja_escolhido_recusa(self): ... # erro do despublicar; nada muda
def test_rascunho_escolhido_pelo_app_acompanha(self): ... # ofertas_rota.data_alvo 23/12; motorista mantido; aviso com o nome dele
def test_rascunho_nao_gera_aviso(self): ...               # aviso_rota_adiada.avisar nao chamado; sem motivo aceito
def test_checar_devolve_os_avisos_da_janela(self): ...    # fora_do_dia, agendados, escolhida_pelo_app, publicada
```

E em `test_mudar_data_rota_tela.py`:

```python
def test_endpoint_exige_login_e_mesma_origem(self): ...       # sem sessao: redireciona/401; origem errada: 403
def test_data_invalida_da_400(self): ...                      # nova_data "23/12" -> 400 {"erro"}
def test_dia_de_origem_passado_e_403(self): ...               # rascunho de ontem -> 403 da trava existente
def test_repassa_para_mudar_com_o_usuario_da_sessao(self): ...# mudar_data_rota.mudar chamado com usuario, motorista, avisar_embarcadores bool
def test_leitura_nao_muda_data(self): ...                     # nivel "leitura" -> 403
```

- [ ] **Step 2: Rodar e ver falhar** (de `painel_agentes/`): `py -3.11 -m unittest test_mudar_data_rota test_mudar_data_rota_tela -v`

- [ ] **Step 3: Criar `mudar_data_rota.py`.**

- [ ] **Step 4: Criar os dois endpoints em `painel_agentes.py`** e atualizar o `MAPA_DO_SISTEMA.txt`.

- [ ] **Step 5: Rodar e ver passar**, com as vizinhas: `py -3.11 -m unittest test_mudar_data_rota test_mudar_data_rota_tela test_rota_enviada_edicao test_oferta_agendada test_aviso_rota_cancelada -v`

- [ ] **Step 6: Commit** `Planejamento: mudar a data de rota enviada (cancela, muda o dia, aplica o motorista, reenvia e avisa) e de rascunho, com endpoints e mapa`

---

### Task 6: a tela

**Files:**
- Modify: `painel_agentes/templates/planejamento_rotas.html` (botão no bloco `.acoes` do card, janela nova junto de `#modal-publicar-oferta`, JS junto de `cancelarENotificar`, linha de histórico no cabeçalho do card)
- Test: `painel_agentes/test_mudar_data_rota_tela.py`

**Interfaces:**
- Consumes: `POST /api/planejamento/checar-mudanca-data`, `POST /api/planejamento/mudar-data` (Task 5); campos `adiada_de`, `adiada_motivo`, `adiada_por` do rascunho; `postJSON`, `escaparHtml`, `montarSelectMotorista` e a lista de carros que o card já usa.

O que a tela faz (seção "A janela" do spec):

- Botão `<button class="botao-mudar-data" data-rascunho-id>Mudar data</button>` em todo card com `PODE_EDITAR`, em rota em edição, publicada ou enviada. O título do botão diz o que ele faz em cada caso.
- Janela `#modal-mudar-data` no padrão de `#modal-publicar-oferta` (`modal-overlay-reagendar`): título `Mudar data da rota "{nome}" ({n} entregas)`, campo `Novo dia` (`type="date"`, `min` = hoje, vazio ao abrir), e, só para rota enviada: os três rádios de motorista, o seletor de motorista e de carro (visíveis só com "Direcionar para outro"), o campo `Motivo` e a caixa `Avisar embarcadores` **desmarcada**. "Manter {nome}" vem marcado quando a rota tem motorista e não aparece quando não tem.
- Ao escolher o dia, chama `checar-mudanca-data` e mostra dentro da janela os avisos que vierem: dia fixo (`N pedido(s) de região com dia fixo ficam fora do dia de visita: códigos`), agendados (`N pedido(s) com agendamento para outra data: PS-1 (26/12), ...`), `{nome} escolheu esta rota pelo app` e `Esta rota está publicada para motoristas: a publicação será retirada`. Erro da checagem aparece como texto e não trava o botão.
- Botão de confirmar: `Mudar e enviar` (enviada) ou `Mudar data` (rascunho). Desabilita ao clicar e mostra `Mudando...` (proteção de clique duplo). Motivo vazio em rota enviada: avisa na própria janela sem chamar o servidor.
- Resultado num `alert` com: de/para e nome novo; reenvio (ok, ou o erro e "a rota está em Pendentes de envio de DD/MM"); pedidos que saíram, com motivo; oferta; aviso do grupo e linha por embarcador (mesmo formato do `cancelarENotificar`); avisos extras. Depois, `location.href` para `?data=<novo dia>` da própria tela.
- Histórico no card: `Adiada de 22/12: {motivo}` quando há `adiada_motivo`, senão `Veio de 22/12`, com `title` "por {adiada_por}". Texto sempre por `escaparHtml`.
- O rascunho que chega ao card precisa trazer `adiada_de`, `adiada_motivo` e `adiada_por`: se `planejamento_rotas.buscar_dados_planejamento` monta o rascunho campo a campo, incluir os três (teste `test_card_recebe_o_historico`: rascunho com `adiada_de` gravado aparece com o campo no JSON da página).

- [ ] **Step 1: Testes que falham** em `test_mudar_data_rota_tela.py` (GET `/planejamento` com `buscar_dados_planejamento` simulado):

```python
def test_tela_tem_a_janela_e_o_botao(self):
    html = self.cliente.get("/planejamento").get_data(as_text=True)
    for trecho in ('id="modal-mudar-data"', "botao-mudar-data", "/api/planejamento/mudar-data",
                   "/api/planejamento/checar-mudanca-data", "Avisar embarcadores", "Ofertar para motoristas"):
        self.assertIn(trecho, html)

def test_caixa_de_embarcadores_nasce_desmarcada(self):
    ...  # o <input type="checkbox" id="mudar-data-avisar-embarcadores"> nao tem o atributo checked

def test_nivel_leitura_nao_ve_o_botao_ativo(self): ...   # PODE_EDITAR falso no HTML servido
```

- [ ] **Step 2: Rodar e ver falhar.**

- [ ] **Step 3: Implementar botão, janela, JS e histórico no template.**

- [ ] **Step 4: Rodar e ver passar** e conferir a sintaxe do JS da página: extrair os blocos `<script>` do HTML servido no teste para um arquivo temporário e rodar `node --check` nele. Expected: sem erro.

- [ ] **Step 5: Suíte completa do painel** (de `painel_agentes/`): `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest discover -p "test_*.py"`. Expected: as mesmas falhas que o `origin/master` puro já tem, nenhuma nova. Rodar o mesmo comando no `origin/master` antes, para ter a lista de comparação.

- [ ] **Step 6: Commit** `Planejamento: botao e janela Mudar data no card da rota, com avisos de dia fixo e agendamento e historico "Adiada de"`

---

## Depois das tarefas (não faz parte da execução automática)

- Ver a tela no navegador: o worktree não tem `config.yaml` nem banco, então a conferência visual do caminho do rascunho é na homologação (`homolog subir mudar-data-rota`), que exige push do ramo: só com pedido do Hugo. A homologação lê a Vuupt mas não escreve, então a rota enviada não roda lá por inteiro.
- Prova real da rota enviada em produção: primeira rota adiada de verdade ou rota de teste, combinada com o Hugo, depois do deploy que ele pedir.
- O tipo `rota_adiada` nasce em piloto; ligar o envio real ao embarcador é decisão do Hugo na tela Notificações.

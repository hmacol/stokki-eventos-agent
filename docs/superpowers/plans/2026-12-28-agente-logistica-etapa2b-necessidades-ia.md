# Agente de Logística, etapa 2B: necessidades na Central e IA nos casos com insucesso

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nos casos com insucesso, a IA decide o que perguntar e a quem; a pergunta vira uma necessidade, que chega ao atendimento ou à Logística como chamado interno na Central, e a resposta registrada ali volta ao caso como fato (com a data, quando houver, mudando a data devida).

**Architecture:** A necessidade é uma tabela do agente (`agente_necessidades`) ligada a um chamado de tipo novo `INTERNO` em `portal_chamados`, que nunca aparece para cliente nem motorista. A rotina `agir` (plano 2A) ganha três passos: ciclo das necessidades, aviso consolidado no Tratativas e chamada à IA. A IA é uma função com uma única chamada de saída estruturada; tudo o que ela decide passa por validação em código antes de virar registro.

**Tech Stack:** Python 3.11, SQLite, `unittest`, Flask (painel), SDK `anthropic` 1.x (1.4.0 na VPS), modelo `claude-opus-5-6`.

**Spec:** `docs/superpowers/specs/2026-12-26-agente-logistica-etapa2-conversar-design.md` (seções 5.4, 5.6, 5.7, 5.8, 5.9, 5.10, 6, 9).

**Depende de:** plano `2026-12-28-agente-logistica-etapa2a-casos-cobranca.md` construído (módulos `casos`, `cobranca`, `mensagens`, `agir`). Cobre o degrau 3 da seção 5.9.

## Global Constraints

- Valem todas as restrições do plano 2A (Python, testes, sem rede na apuração, sem escrita em Stokki/Vuupt/Lalamove, envio só por `despachar`, telefone só do config, painel não envia nem chama IA, commits só com autorização).
- **Data só vale vinda do campo de data, digitada por uma pessoa.** Nenhum código lê data de texto livre; a IA não tem ação que mude data.
- **Um chamado interno nunca aparece para cliente nem motorista e nunca dispara e-mail, aviso de app ou WhatsApp a eles.** Nasce com `cnpj_embarcador = ''` e `motorista_cpf` vazio.
- A IA não tem ação que escreva fora das tabelas do agente e não envia mensagem. Quem entrega é a rotina, dentro dos tetos.
- Uma necessidade aberta (não vencida) por caso de cada vez.
- Prazo de espera pela resposta do e-mail de insucesso (Hugo, 27/12): **um dia útil** depois da primeira pergunta; cliente sensível, **quatro horas úteis**. Hora útil: das **8h às 18h** em dia útil (`regras/feriados.py`).
- Quem registra a resposta, inclusive a data, pelo formulário da Central: níveis `total`, `operador`, `logistica`, `atendimento` (Hugo, 27/12). Na ficha, a correção de data continua só para total, operador e logistica.
- Duas chaves novas, desligadas: `agente_logistica.necessidades_central` e `agente_logistica.ia_casos`.
- Entrada da IA sem CPF, CNPJ nem telefone. Nome e endereço podem ir (os assistentes que já existem enviam).
- Modelo padrão `claude-opus-5-6`, trocável por `agente_logistica.ia.modelo` no config. Esse modelo exige retenção de dados de 30 dias na conta da Anthropic; conta em retenção zero precisa de `claude-opus-5-5`.
- Nesse modelo `tool_choice` forçado devolve 400: a decisão sai por saída estruturada (`output_config.format`), nunca por ferramenta forçada. `thinking` não é enviado (sempre ligado); `output_config.effort` é sempre explícito.
- Chave da API só por `config["anthropic"]["api_key"]`, como `nucleo/assistente_motorista.py:_cliente_anthropic`. Nunca em log, teste ou registro.
- Transações curtas: nenhuma transação aberta durante a chamada à IA.
- Tabelas novas conferidas livres na VPS em 28/12: `agente_necessidades`, `agente_ia_chamadas`.
- Conflito conhecido com o ramo `assistente-whatsapp`: o desenho dele (seção 8) põe a tabela de necessidades do lado de lá. Aqui ela é do Agente de Logística (spec, seção 9). Não mexer naquele ramo; o Hugo acerta com aquela sessão.

## Review Focus

1. **Data escrita no texto com o campo de data vazio.** "Pode entregar dia 05/01" na resposta não muda a data devida. Teste na Tarefa 3.
2. **Chamado de CNPJ vazio.** `emails_do_cliente('')`, a lista "outros chamados do cliente" da Central (que hoje casa por `cnpj_embarcador`) e o aviso de 10 minutos ao cliente não podem tratar o interno como chamado de alguém. Testes na Tarefa 2.
3. **Decisão da IA válida no esquema e incoerente.** Necessidade sem pergunta, "aguardar" por 0 horas, pergunta ao motorista com destino Logística: recusada em código, registrada com o motivo, caso segue no trilho interno. Teste na Tarefa 7.
4. **Resposta registrada duas vezes.** Duplo clique ou duas pessoas: a segunda é recusada com "já foi respondida por fulano" e a data é aplicada uma vez só. Teste na Tarefa 3.
5. **Pedido encerrado entre a pergunta e a resposta.** Entregue no meio do caminho: a necessidade foi cancelada pelo fechamento do caso e o formulário recusa com o motivo, sem erro 500; resposta com data em pedido encerrado não derruba a gravação do texto. Testes nas Tarefas 3 e 5.

---

## Antes de começar: prévia da Central (o Hugo escolhe)

Não é tarefa de subagente. HTML estático com duas ou três opções para: a aba dos chamados do agente em `/atendimento`; o painel da necessidade ao lado da conversa (pedido, embarcador, contatos, pergunta, motivo, prazo); o formulário de resposta (texto, quem respondeu, campo de data, "não consegui resposta"). Usar os estilos de `painel_agentes/templates/atendimento.html`. A Tarefa 6 só começa com a escolha feita.

---

### Task 1: `datas.corrigir` com causa e registro próprios

**Files:**
- Modify: `agente_logistica/datas.py:180-204` (`corrigir`), `agente_logistica/banco.py` (comentário da coluna `motivo` do histórico)
- Modify: `painel_agentes/entregas_na_data.py:68` (`MUDANCAS`)
- Test: `agente_logistica/test_datas.py`, `painel_agentes/test_entregas_na_data.py`

**Interfaces:**
- Produces:

```python
RESPOSTA_NECESSIDADE = "RESPOSTA_NECESSIDADE"   # motivo em agente_datas_historico

def corrigir(conn, codigo_base: str, nova_data: date, motivo: str, por: str,
             agora: datetime | None = None, *, causa: str | None = None,
             registro: str = "CORRECAO_MANUAL") -> None
```

Sem os argumentos novos o comportamento é o de hoje (grava `CORRECAO_MANUAL`, causa vazia). `registro` só aceita `CORRECAO_MANUAL` ou `RESPOSTA_NECESSIDADE`; outro valor levanta `ValueError`. A data vinda de necessidade grava `RESPOSTA_NECESSIDADE` com `causa="CLIENTE"`: assim fica fora da conta de "data contestada" do portão (spec geral, 6.10), que olha só `CORRECAO_MANUAL`. Em `MUDANCAS`, o rótulo novo é `"Data informada pelo embarcador"`.

- [ ] **Step 1: Testes que falham.** `test_datas.py`: `test_correcao_sem_causa_continua_como_antes`, `test_correcao_de_necessidade_grava_registro_e_causa` (linha do histórico com `motivo == "RESPOSTA_NECESSIDADE"` e `causa == "CLIENTE"`), `test_registro_desconhecido_levanta`, `test_pedido_encerrado_continua_recusando`. `test_entregas_na_data.py`: `test_historico_mostra_data_informada_pelo_embarcador`.
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_datas -v`.
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Rodar e ver passar**, mais `test_entregas_na_data` de dentro de `painel_agentes/` com `CHAVES_SISTEMA_IGNORAR_TELA=1`.
- [ ] **Step 5: Commit.** `git commit -m "Agente de logistica: correcao de data aceita causa e registro proprio (data informada pelo embarcador fica fora da conta de data contestada)"` com os cinco arquivos.

---

### Task 2: Chamado interno, isolado de cliente e motorista

**Files:**
- Modify: `portal_cliente/chamados.py` (`TIPO_INTERNO` ~l.95, `_chamado_dict` l.512, `listar_fila` l.638, `contagens_fila` l.666, `entrar_na_fila` l.823, `whatsapp_para_atendimento` l.218, `emails_do_solicitante` l.1156)
- Modify: `painel_agentes/atendimento_chamados.py` (`_contexto` l.184, `api_atd_resolver` l.392)
- Modify: `agente_logistica/ficha.py:225-228` (`_chamados`)
- Test: `portal_cliente/test_chamados_interno.py` (novo), `painel_agentes/test_atendimento_interno.py` (novo), `agente_logistica/test_ficha.py`

**Interfaces:**
- Produces em `chamados.py`: `TIPO_INTERNO = "INTERNO"`; `criar_chamado(conn, {"tipo": TIPO_INTERNO, "nome": "Agente de logística"}, ORIGEM_SISTEMA, STATUS_AGUARDANDO_FL, assunto=..., pedido_ref=...)` grava `cnpj_embarcador = ''` e `motorista_cpf` vazio; `_chamado_dict` devolve `interno: bool`; aba nova `"agente"` em `listar_fila` (`tipo = 'INTERNO' AND status != 'RESOLVIDO'`) e contagem `"agente"` em `contagens_fila`.

Mudanças, uma por ponto:

| Ponto | Hoje | Passa a |
|---|---|---|
| `listar_fila`, todas as abas menos `agente` | não filtra tipo | exclui `INTERNO` |
| `contagens_fila`, todas as contagens menos `agente` | não filtra | exclui `INTERNO` |
| `entrar_na_fila`, posição dita ao cliente (l.823) | conta todo `NA_FILA` | não conta `INTERNO` |
| `emails_do_solicitante` | cliente ou motorista | `[]` para `INTERNO` |
| `whatsapp_para_atendimento` | avisa o grupo do atendimento | não faz nada para `INTERNO` (o aviso é o do agente, Tarefa 5) |
| `atendimento_chamados._contexto` | sem ser motorista, busca por `cnpj_embarcador` (com `''` casaria com todo chamado de motorista) | ramo próprio para `INTERNO`: `{"tipo": "INTERNO"}` (a Tarefa 6 preenche) |
| `api_atd_resolver` | resolve e manda o histórico por e-mail | para `INTERNO` devolve 400: "Registre a resposta da necessidade (ou marque que não conseguiu resposta)." |
| `ficha._chamados` | todo chamado do pedido | exclui `INTERNO` (a IA não pode ler o chamado do próprio agente como chamado do cliente) |

- [ ] **Step 1: Testes que falham.** `test_chamados_interno.py` cria, no mesmo banco temporário, um chamado de cliente (CNPJ X), um de motorista (CPF Y) e um interno com `pedido_ref` de pedido do CNPJ X. Um teste por consulta, provando que o interno **não** vem: `listar_chamados_cliente`, `chamado_ativo_cliente`, `buscar_chamado(id_interno, cnpj=X)` (devolve `None`), `nao_lidas_cliente`, `listar_chamados_motorista`, `chamado_ativo_motorista`, `buscar_chamado_motorista`, `nao_lidas_motorista`, `listar_fila` em cada aba antiga, cada contagem antiga de `contagens_fila`, a posição na fila (`entrar_na_fila` de um cliente com um interno `NA_FILA` na frente diz `1º`), `avisar_cliente_sem_resposta.selecionar` (mensagem da equipe no interno há 20 min: lista vazia), as duas consultas de `nucleo/avisos_app_whatsapp.py` (l.205 e l.268) para o CPF Y. E provando que **vem**: `listar_fila(aba="agente")` e `contagens_fila()["agente"]`. Mais `test_emails_do_solicitante_interno_e_vazio` e `test_interno_nao_avisa_o_grupo_do_atendimento` (patch em `em_segundo_plano`: não chamado). `test_atendimento_interno.py` (cliente Flask, mesmo preparo de `test_atendimento_liberar.py`): `test_mensagem_em_chamado_interno_nao_manda_email` (`email_resposta_cliente` não chamado, resposta com `email_enviado == "sem_email"`), `test_resolver_interno_devolve_400_com_o_motivo` (`email_historico` não chamado), `test_contexto_do_interno_nao_lista_chamados_de_motorista`. `test_ficha.py`: `test_chamado_interno_fica_fora_do_bloco_chamados`.
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest portal_cliente.test_chamados_interno -v` (da raiz) e `test_atendimento_interno` de dentro de `painel_agentes/`.
- [ ] **Step 3: Implementar** cada linha da tabela.
- [ ] **Step 4: Rodar e ver passar**, mais as suítes que já existiam: `py -3.11 -m unittest portal_cliente.test_chamados_whatsapp -v` e, de `painel_agentes/`, `test_atendimento_liberar`.
- [ ] **Step 5: Revisão de segurança.** A tarefa toca `portal_cliente/`: rodar a skill `differential-review` sobre o diff desta tarefa e gravar em `docs/revisoes/2026-12-28-chamado-interno-agente.md` (não commitado). Achado ALTO para o plano e vai ao Hugo.
- [ ] **Step 6: Commit.** `git commit -m "Atendimento: chamado interno do agente de logistica, fora de toda consulta de cliente e de motorista e sem e-mail nem aviso a eles"`.

---

### Task 3: A necessidade (tabela e ciclo de vida)

**Files:**
- Modify: `agente_logistica/banco.py` (`ESQUEMA`, docstring; comentário de `agente_casos_diario.tipo` ganha `NECESSIDADE | RESPOSTA | IA`; de `agente_mensagens.tipo`, `NECESSIDADE`)
- Create: `agente_logistica/necessidades.py`
- Test: `agente_logistica/test_necessidades.py`

**Interfaces:**
- Consumes: `casos.registrar`, `datas.corrigir(..., causa=, registro=)`, `chamados.criar_chamado`, `chamados.mensagem_sistema`, `chamados.resolver`, `chamados.buscar_chamado`, `chamados.TIPO_INTERNO`.
- Produces:

```sql
CREATE TABLE IF NOT EXISTS agente_necessidades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, caso_id INTEGER NOT NULL, codigo_base TEXT NOT NULL,
    destino TEXT NOT NULL,        -- ATENDIMENTO | LOGISTICA
    a_quem TEXT NOT NULL,         -- EMBARCADOR | MOTORISTA | EQUIPE
    tipo TEXT NOT NULL,           -- NOVA_DATA | JANELA | ENDERECO | NOTA_FISCAL | MERCADORIA | COBRAR_RESPOSTA | DECISAO_INTERNA | OUTRO
    pergunta TEXT NOT NULL, por_que TEXT NOT NULL, ate TEXT NOT NULL,
    situacao TEXT NOT NULL,       -- ABERTA | RESPONDIDA | SEM_RESPOSTA | CANCELADA | SOMBRA
    chamado_id INTEGER, criada_em TEXT NOT NULL, avisada_em TEXT,
    vencida_em TEXT, vencida_avisada_em TEXT, reavaliada_em TEXT,
    resposta_texto TEXT, resposta_de TEXT, resposta_data TEXT, respondida_por TEXT, respondida_em TEXT
);
CREATE INDEX IF NOT EXISTS idx_agente_nec_caso ON agente_necessidades(caso_id, situacao);
CREATE INDEX IF NOT EXISTS idx_agente_nec_chamado ON agente_necessidades(chamado_id);
```

```python
ATENDIMENTO, LOGISTICA = "ATENDIMENTO", "LOGISTICA"
TIPOS = {"NOVA_DATA": "nova data", "JANELA": "janela de recebimento", "ENDERECO": "endereço",
         "NOTA_FISCAL": "nota fiscal", "MERCADORIA": "o que fazer com a mercadoria",
         "COBRAR_RESPOSTA": "cobrar a resposta do e-mail de reenvio",
         "DECISAO_INTERNA": "decisão interna", "OUTRO": "outro"}
MAX_TEXTO = 600

class ErroNecessidade(ValueError): ...

def abrir(conn, caso_id: int, *, destino: str, a_quem: str, tipo: str, pergunta: str, por_que: str,
          ate: datetime, agora: datetime, real: bool) -> int
def criar_chamados_pendentes(conn, agora: datetime) -> int      # ABERTA sem chamado_id: cria e liga
def responder(conn, necessidade_id: int, *, texto: str, respondeu: str, por: str,
              data: date | None = None, sem_resposta: bool = False,
              agora: datetime | None = None) -> dict             # {"data_mudou": bool, "aviso": str}
def vencer(conn, agora: datetime) -> list[int]                   # marca vencida_em nas ABERTA com ate < agora
def cancelar_do_caso(conn, caso_id: int, agora: datetime) -> int
def casos_com_pendencia(conn) -> frozenset[int]                  # caso_id com ABERTA (vencida ou nao)
def aguardando_atendimento(conn) -> frozenset[str]               # codigo_base com ABERTA, destino ATENDIMENTO, nao vencida
def do_caso(conn, caso_id: int) -> list[dict]
def do_chamado(conn, chamado_id: int) -> dict | None
```

Regras:

- `abrir` com `real=False` grava `SOMBRA` (não segura caso, não tira pedido da cobrança, não cria chamado) e escreve no diário "teria perguntado ao atendimento: ...". Com `real=True` grava `ABERTA` e diário `NECESSIDADE`; o chamado é criado depois, por `criar_chamados_pendentes` (se a criação falhar, a rodada seguinte tenta de novo).
- Já existe `ABERTA` não vencida no caso: `ErroNecessidade("O caso já tem uma pergunta aberta.")`. Existe `ABERTA` vencida: ela vira `SEM_RESPOSTA` ("venceu sem resposta"), o chamado dela é resolvido, e a nova abre.
- `pergunta` e `por_que` vazios ou acima de `MAX_TEXTO`, `tipo` fora de `TIPOS`, `destino` ou `a_quem` inválidos, `a_quem == "EQUIPE"` com destino `ATENDIMENTO`: `ErroNecessidade` com o motivo.
- Chamado: `criar_chamado(conn, {"tipo": TIPO_INTERNO, "nome": "Agente de logística"}, ORIGEM_SISTEMA, STATUS_AGUARDANDO_FL, assunto=f"{codigo_base}: {TIPOS[tipo]}", pedido_ref=codigo_base)` e uma `mensagem_sistema` com a pergunta, o porquê e o prazo.
- `responder`: `texto` obrigatório; `respondeu` obrigatório salvo com `sem_resposta`; necessidade que não está `ABERTA` levanta `ErroNecessidade` dizendo a situação e, se respondida, por quem. Com `sem_resposta=True` grava `SEM_RESPOSTA` e ignora `data`. Sem isso grava `RESPONDIDA`. Com `data`: chama `datas.corrigir(conn, codigo_base, data, f"Necessidade nº {id}: {TIPOS[tipo]}", por, agora, causa="CLIENTE", registro="RESPOSTA_NECESSIDADE")`; `datas.ErroData` (pedido encerrado, data fora do intervalo) **não** desfaz a resposta: devolve `data_mudou False` e o texto do erro em `aviso`. Em todos os casos resolve o chamado (`chamados.resolver`) e escreve `RESPOSTA` no diário.
- `cancelar_do_caso`: toda `ABERTA` do caso vira `CANCELADA`; o chamado é resolvido com a resolução "não precisa mais".
- Nenhuma função deste módulo interpreta data em texto.

- [ ] **Step 1: Testes que falham.** `test_necessidades.py` (banco temporário com `banco.conectar` e as tabelas de chamados criadas por `chamados.conectar` com `DB_PATH` trocado): `test_abrir_real_grava_aberta_e_diario`, `test_abrir_em_sombra_nao_segura_nem_cria_chamado`, `test_segunda_aberta_no_mesmo_caso_e_recusada`, `test_aberta_vencida_da_lugar_a_nova`, um teste por recusa de `abrir`, `test_chamado_criado_e_interno_e_sem_cnpj`, `test_falha_ao_criar_chamado_e_refeita_na_rodada_seguinte`, `test_responder_grava_e_resolve_o_chamado`, `test_data_do_campo_muda_a_data_devida` (histórico com `RESPOSTA_NECESSIDADE`), `test_data_no_texto_sem_o_campo_nao_muda_nada` (texto "pode entregar dia 05/01/2027", `data=None`: `data_vigente` igual e nenhuma linha nova no histórico), `test_resposta_duas_vezes_e_recusada_dizendo_quem_respondeu`, `test_nao_consegui_resposta_ignora_a_data`, `test_data_em_pedido_encerrado_guarda_o_texto_e_avisa`, `test_vencer_marca_e_devolve_o_pedido_a_cobranca` (sai de `aguardando_atendimento`, continua em `casos_com_pendencia`), `test_cancelar_do_caso_resolve_os_chamados`, `test_responder_necessidade_cancelada_e_recusada_com_o_motivo`.
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_necessidades -v`.
- [ ] **Step 3: Implementar.** `chamados` é importado dentro das funções que o usam (`sys.path` com `RAIZ / "portal_cliente"`, `import chamados as ch`, como `avisar_cliente_sem_resposta.py`), para `agente_logistica.apurar` continuar sem carregar o portal.
- [ ] **Step 4: Rodar e ver passar.**
- [ ] **Step 5: Commit.** `git commit -m "Agente de logistica: necessidade (pergunta do agente, chamado interno, resposta com data so pelo campo de data, vencimento e cancelamento)"`.

---

### Task 4: Horas úteis e a pergunta de reenvio na ficha

**Files:**
- Create: `agente_logistica/horas_uteis.py`
- Modify: `agente_logistica/ficha.py` (`BLOCOS`, `_montar`, leitor `_pergunta_reenvio`)
- Modify: `painel_agentes/entregas_na_data.py` (`BLOCOS_POR_TELA`: o bloco novo entra na tela `entregas_na_data`)
- Test: `agente_logistica/test_horas_uteis.py`, `agente_logistica/test_ficha.py`

**Interfaces:**
- Produces:

```python
# horas_uteis.py  (regra pura)
INICIO, FIM = time(8, 0), time(18, 0)
def somar(inicio: datetime, horas: int) -> datetime              # anda so por horas uteis
def prazo_resposta_email(primeira: datetime, sensivel: bool) -> datetime
    # sensivel: somar(primeira, 4); senao: a mesma hora do proximo dia util
    # (primeira fora do horario util conta a partir das 8h do proximo dia util)

# ficha.py: bloco "pergunta_reenvio"
ficha["pergunta_reenvio"]  # None, ou {"status": "PENDENTE"|"RESPONDIDO", "primeira_em", "ultima_em",
                           #           "resposta", "respondido_em", "codigo"}: a linha mais recente de
                           #           insucessos_aguardando_resposta cujo `code` e deste pedido-base
```

- [ ] **Step 1: Testes que falham.** `test_horas_uteis.py`: `test_quatro_horas_no_meio_do_dia` (seg 10:00 → seg 14:00), `test_passa_para_o_dia_seguinte` (seg 16:00 + 4 → ter 10:00), `test_pula_fim_de_semana_e_feriado` (sex 17:00 + 4 → seg 11:00; véspera de feriado), `test_comeca_fora_do_horario` (seg 20:00 + 4 → ter 12:00; sáb 09:00 + 4 → seg 12:00), `test_prazo_normal_e_um_dia_util` (seg 15:30 → ter 15:30; sex 15:30 → seg 15:30; sáb 10:00 → ter 08:00), `test_prazo_do_sensivel_sao_quatro_horas_uteis`. `test_ficha.py`: `test_pergunta_de_reenvio_pendente`, `test_pergunta_de_reenvio_respondida_traz_a_resposta`, `test_pergunta_da_reentrega_cai_no_pedido_base` (`code` `PS-1-R1`), `test_sem_a_tabela_o_bloco_e_vazio`.
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_horas_uteis agente_logistica.test_ficha -v`.
- [ ] **Step 3: Implementar.** O leitor usa `_da_base(conn, base, "insucessos_aguardando_resposta", "code", "ORDER BY primeira_notificacao_em DESC")`.
- [ ] **Step 4: Rodar e ver passar**, mais `test_entregas_na_data` de dentro de `painel_agentes/` (o teste que confere os blocos por tela precisa conhecer o bloco novo).
- [ ] **Step 5: Commit.** `git commit -m "Agente de logistica: prazo em horas uteis e a pergunta de reenvio do e-mail de insucesso na ficha"`.

---

### Task 5: `agir` cuida das necessidades e avisa o Tratativas

**Files:**
- Modify: `agente_logistica/agir.py`
- Create: `agente_logistica/avisos.py` (texto do aviso de necessidade; regra pura)
- Modify: `chaves_sistema.py`, `test_chaves_sistema.py` (+1 chave nesta tarefa), `MAPA_DO_SISTEMA.txt`
- Test: `agente_logistica/test_avisos.py`, `agente_logistica/test_agir.py`

**Interfaces:**
- Consumes: Tarefa 3; `mensagens.criar(..., real=)`, `mensagens.MARCA`.
- Produces:

```python
CHAVE_NECESSIDADES = "agente_logistica.necessidades_central"

# avisos.py
def texto_atendimento(novas: list[dict], vencidas: list[dict], agora: datetime, url_painel: str) -> str
def texto_logistica(necessidade: dict, agora: datetime, url_painel: str) -> str
```

Passos novos em `agir.rodar`, na ordem, cada um isolado como os do plano 2A:

1. Antes de `casos.sincronizar`: `necessidades.vencer(conn, agora)`.
2. `casos.sincronizar(..., com_pendencia=necessidades.casos_com_pendencia(conn))`; para cada caso fechado, `necessidades.cancelar_do_caso`.
3. Na cobrança: `cobranca.selecionar(..., aguardando=necessidades.aguardando_atendimento(conn))`.
4. Depois da cobrança: `necessidades.criar_chamados_pendentes`; depois o aviso. Entram as necessidades com `avisada_em` vazio que estão `ABERTA` com chamado já criado ou `SOMBRA` (estas sem chamado: o aviso delas nasce em sombra e mostra o que teria saído), mais as vencidas com `vencida_avisada_em` vazio:
   - destino `ATENDIMENTO`: **uma** mensagem para todas (campainha): `@Atendimento 14h29 · 2 perguntas do agente de logística para tratar`, uma linha por pedido (`código destinatário (embarcador): tipo`), as vencidas numa linha `1 vencida sem resposta: PS-…`, e o link `{url_painel}/atendimento?aba=agente`.
   - destino `LOGISTICA`: uma mensagem **por necessidade**, com a pergunta inteira: `@Logística 14h29 · preciso de uma decisão`, o pedido, a pergunta, `Por quê: …` e `Responder em: {url_painel}/atendimento?chamado={id}` (sem `chamado_id`, a linha do link não entra).
   - chave da mensagem: `NEC:ATENDIMENTO:<AAAA-MM-DDTHH:MM>` e `NEC:LOGISTICA:<id da necessidade>`; `tipo="NECESSIDADE"`; `real` = chave `necessidades_central` ligada. Na mesma transação marca `avisada_em` / `vencida_avisada_em`.
5. `mensagens.entregar` (já existente) entrega.

Chave no catálogo, grupo `_G_AVI`, padrão `False`: "Agente de logística: necessidades na Central", efeito externo `cria chamados internos na Central e avisa o grupo Tratativas`.

- [ ] **Step 1: Testes que falham.** `test_avisos.py`: `test_campainha_do_atendimento_lista_pedidos_e_link`, `test_vencida_aparece_uma_linha`, `test_logistica_recebe_a_pergunta_inteira`, `test_textos_sem_telefone`. `test_agir.py`: `test_necessidade_aberta_segura_o_caso_que_voltou_ao_prazo`, `test_pedido_com_pergunta_ao_atendimento_sai_da_cobranca_e_entra_na_contagem`, `test_necessidade_a_logistica_nao_tira_o_pedido_da_cobranca`, `test_vencida_volta_para_a_cobranca_e_e_avisada_uma_vez` (duas rodadas depois do vencimento: um aviso só), `test_caso_fechado_por_entrega_cancela_a_necessidade_e_resolve_o_chamado`, `test_duas_necessidades_novas_do_atendimento_viram_um_aviso`, `test_chave_desligada_necessidade_fica_em_sombra_e_aviso_tambem`, `test_falha_ao_criar_chamado_nao_derruba_a_rodada`.
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_avisos agente_logistica.test_agir -v`.
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Rodar e ver passar**, mais `test_chaves_sistema` e a suíte inteira do `agente_logistica`.
- [ ] **Step 5: Commit.** `git commit -m "Agente de logistica: rotina cuida das necessidades (segura o caso, tira o pedido da cobranca, vence, cancela) e avisa o Tratativas por destino"`.

---

### Task 6: A Central recebe e responde (depois de o Hugo escolher o layout)

**Files:**
- Modify: `painel_agentes/atendimento_chamados.py` (docstring, `_contexto`, rota nova)
- Modify: `painel_agentes/templates/atendimento.html` (aba, painel da necessidade, formulário)
- Modify: `agente_logistica/ficha.py` (`_casos` traz as necessidades de cada caso), `painel_agentes/entregas_na_data.py` (`_linha["caso"]` ganha "aguardando o atendimento" / "aguardando a Logística" na frente de "cobrado às…"; bloco Caso lista as necessidades), `painel_agentes/templates/_ficha_agente.html`
- Modify: `MAPA_DO_SISTEMA.txt`
- Test: `painel_agentes/test_atendimento_interno.py`, `painel_agentes/test_entregas_na_data.py`

**Interfaces:**
- Consumes: `necessidades.do_chamado`, `necessidades.responder`, `necessidades.ErroNecessidade`, `datas.intervalo_aceito`, `auth_cliente.buscar_embarcador`, `preferencias_notificacao.numero_whatsapp`.
- Produces:
  - `GET /api/atendimento/fila?aba=agente` (a aba da Tarefa 2 aparece na tela; contador na aba).
  - `_contexto` do chamado `INTERNO`: `{"tipo": "INTERNO", "necessidade": {...}, "pedido": {"codigo", "embarcador", "destinatario", "data_devida", "situacao"}, "contatos": {"emails": [...], "whatsapp": "..."}, "link_pedido": url_for da consulta do pedido, "data_min", "data_max"}`. Contatos do embarcador de `agente_situacoes.embarcador_doc`; sem cadastro, listas vazias.
  - `POST /api/atendimento/chamados/<int:chamado_id>/necessidade`, corpo JSON `{"texto", "respondeu", "data" (opcional, AAAA-MM-DD), "sem_resposta" (bool)}`, níveis `NIVEIS` do atendimento, com `exige_mesma_origem`. Resposta `{"ok": true, "data_mudou": bool, "aviso": "..."}`. `ErroNecessidade` e data mal formada viram 400 com a mensagem; chamado que não é interno, 404.
  - Depois de gravar com data, a tela mostra: "Data devida registrada. O pedido ainda precisa ser remarcado no sistema." com o link do pedido.

A tela móvel (`/atendimento/mobile`) não ganha a aba neste plano: como as listas antigas já excluem o interno, ela não muda.

- [ ] **Step 1: Testes que falham.** `test_atendimento_interno.py`: `test_aba_agente_lista_o_chamado_com_a_necessidade`, `test_contexto_traz_pergunta_pedido_e_contatos`, `test_resposta_com_data_muda_a_data_devida_e_avisa_para_remarcar`, `test_resposta_sem_data_com_data_no_texto_nao_muda`, `test_nivel_atendimento_registra_a_data` (o POST passa com nível atendimento; o POST da correção de data da ficha continua 403 para ele), `test_nivel_leitura_recebe_403`, `test_segunda_resposta_devolve_400_dizendo_quem_respondeu`, `test_data_invalida_devolve_400`, `test_post_em_chamado_de_cliente_devolve_404`, `test_post_nao_envia_whatsapp_nem_chama_ia` (patch em `notificar_whatsapp.despachar` e, se já existir, em `agente_logistica.ia.decidir`: nenhum chamado). `test_entregas_na_data.py`: `test_linha_mostra_aguardando_o_atendimento`, `test_ficha_lista_as_necessidades_do_caso`.
- [ ] **Step 2: Rodar e ver falhar** (de dentro de `painel_agentes/`, `CHAVES_SISTEMA_IGNORAR_TELA=1`).
- [ ] **Step 3: Implementar** no layout escolhido. Template com `url_for`, sem caminho absoluto.
- [ ] **Step 4: Rodar e ver passar**; subir o painel local na porta 8099 e conferir a aba, o painel e o formulário com o Playwright local (tela cheia e 390 px), criando a necessidade de prova direto no banco local de desenvolvimento.
- [ ] **Step 5: Commit.** `git commit -m "Atendimento: aba dos chamados do agente de logistica, com a pergunta ao lado e o formulario de resposta (data em campo proprio)"`.

---

### Task 7: A decisão da IA (uma chamada, saída estruturada, validada em código)

**Files:**
- Create: `agente_logistica/ia.py`, `agente_logistica/regras_ia.md`
- Modify: `agente_logistica/banco.py` (`ESQUEMA`: `agente_ia_chamadas`; `_COLUNAS_NOVAS`: `agente_casos.ia_voltar_em TEXT`, `agente_casos.ia_insucesso_visto TEXT`, `agente_casos.ia_falhas INTEGER NOT NULL DEFAULT 0`)
- Test: `agente_logistica/test_ia.py`

**Interfaces:**
- Consumes: `ficha.montar`, `casos.do_pedido`, `necessidades.do_caso`, `horas_uteis.prazo_resposta_email`.
- Produces:

```sql
CREATE TABLE IF NOT EXISTS agente_ia_chamadas (
    id INTEGER PRIMARY KEY AUTOINCREMENT, caso_id INTEGER NOT NULL, em TEXT NOT NULL,
    gatilho TEXT NOT NULL,        -- INSUCESSO | RESPOSTA | VENCIMENTO | FIM_AGUARDAR
    modelo TEXT NOT NULL, entrada TEXT NOT NULL, saida TEXT,
    acao TEXT, motivo TEXT, erro TEXT,
    tokens_entrada INTEGER, tokens_saida INTEGER, tokens_cache INTEGER, custo_usd REAL
);
CREATE INDEX IF NOT EXISTS idx_agente_ia_dia ON agente_ia_chamadas(em);
```

```python
MODELO_PADRAO = "claude-opus-5-6"
ACOES = ("NECESSIDADE_ATENDIMENTO", "NECESSIDADE_LOGISTICA", "AGUARDAR", "TRILHO_INTERNO")
PRECOS_USD_POR_MTOK = {"claude-opus-5-6": {"entrada": 4.0, "saida": 20.0, "cache_leitura": 0.20, "cache_escrita": 5.0}}

class ErroIA(RuntimeError): ...

@dataclass(frozen=True)
class Decisao:
    acao: str; motivo: str; a_quem: str; tipo: str; pergunta: str; por_que: str
    prazo_horas_uteis: int; aguardar_horas: int

def montar_entrada(conn, caso: dict, agora: datetime) -> dict
def validar(bruto: dict) -> Decisao                                  # levanta ErroIA com o motivo
def decidir(config: dict, entrada: dict, *, cliente=None) -> tuple[Decisao, dict]
    # (decisao, uso) com uso = {"modelo", "tokens_entrada", "tokens_saida", "tokens_cache", "custo_usd", "saida"}
def registrar(conn, caso_id, gatilho, entrada, agora, *, decisao=None, uso=None, erro=None) -> None
```

`ESQUEMA_DECISAO` (JSON Schema, `additionalProperties: false`, todos os campos em `required`, sem tipo nulo: campo que não se aplica vem `""`, `0` ou `"NENHUM"`): `acao` (enum `ACOES`), `motivo` (string), `a_quem` (enum `EMBARCADOR`, `MOTORISTA`, `EQUIPE`, `NENHUM`), `tipo` (enum das chaves de `necessidades.TIPOS` mais `NENHUM`), `pergunta`, `por_que` (strings), `prazo_horas_uteis`, `aguardar_horas` (inteiros).

A chamada (é este o formato; os nomes vêm da referência atual do SDK Python):

```python
resposta = cliente.beta.messages.create(
    model=modelo, max_tokens=16000,
    betas=["server-side-fallback-2026-07-01"], fallbacks="default",
    system=[{"type": "text", "text": instrucoes, "cache_control": {"type": "ephemeral"}}],
    output_config={"effort": "medium", "format": {"type": "json_schema", "schema": ESQUEMA_DECISAO}},
    messages=[{"role": "user", "content": json.dumps(entrada, ensure_ascii=False, sort_keys=True)}],
)
if resposta.stop_reason != "end_turn":      # refusal, max_tokens, schema_enforcement_failed
    raise ErroIA(f"sem decisao: {resposta.stop_reason}")
texto = next(b.text for b in reversed(resposta.content) if b.type == "text")
```

- Cliente: `anthropic.Anthropic(api_key=config["anthropic"]["api_key"], timeout=120.0, max_retries=1)`. Sem a chave no config: `ErroIA("anthropic.api_key ausente")`.
- Erros do SDK viram `ErroIA`, do mais específico ao mais geral: `anthropic.RateLimitError`, `anthropic.APIStatusError`, `anthropic.APIConnectionError`. `json.JSONDecodeError` e `StopIteration` também.
- `instrucoes` = texto fixo do módulo (papel, as quatro ações, o que nunca fazer: repetir a pergunta do e-mail de reenvio, tratar endereço ou data com o destinatário, inventar fato que não está na entrada) + o conteúdo de `regras_ia.md`, lido a cada chamada. Sem data nem hora dentro das instruções (a hora vai na entrada), para o cache valer.
- `regras_ia.md`: a tabela da seção 5.4 da spec, linha por linha, mais as frases "endereço e nova data são tratados com o embarcador, nunca com o destinatário" e "motivo que não está na tabela vai à Logística". É **proposta**: o Hugo corrige editando o arquivo.
- `montar_entrada`: `agora`; pedido (código, embarcador, destinatário, endereço, região, sensível); situação (nível, marco, motivo, falta, data devida, planejado para); insucesso (quando, motivo, se já existe reentrega: `codigo_ativo != codigo_base`); tentativas; `pergunta_reenvio` com `prazo_resposta` calculado; chamados abertos do cliente (assunto, status, quando); as 10 tratativas mais recentes; agendamento; Stokki; diário do caso; necessidades do caso. **Sem** `embarcador_doc`, `destinatario_doc`, `cnpj_embarcador` nem telefone.
- `validar`: `NECESSIDADE_ATENDIMENTO` exige `a_quem` em (`EMBARCADOR`, `MOTORISTA`), `tipo` fora de (`NENHUM`, `DECISAO_INTERNA`), `pergunta` e `por_que` com 1 a 600 caracteres; `NECESSIDADE_LOGISTICA` exige `tipo != "NENHUM"`, `pergunta` e `por_que`, e força `a_quem = "EQUIPE"`; `AGUARDAR` exige `aguardar_horas` de 1 a 72; `motivo` nunca vazio. `prazo_horas_uteis` fora de 2 a 40 vira 10 (um dia útil). Qualquer outra coisa: `ErroIA("decisao invalida: ...")`.
- `custo_usd`: tokens × `PRECOS_USD_POR_MTOK` do modelo que respondeu (`resposta.model`); modelo fora da tabela grava custo `NULL`.

- [ ] **Step 1: Testes que falham.** `test_ia.py`, sempre com `cliente` falso (objeto com `beta.messages.create` gravando os argumentos e devolvendo resposta montada): `test_chamada_usa_saida_estruturada_e_nao_forca_ferramenta` (argumentos têm `output_config["format"]["type"] == "json_schema"`, `output_config["effort"] == "medium"`; não têm `tool_choice`, `tools`, `thinking` nem `temperature`), `test_instrucoes_vem_com_o_texto_de_regras_e_sem_hora` (duas chamadas em horas diferentes mandam `system` idêntico), `test_entrada_nao_leva_documento_nem_telefone` (nenhuma sequência de 10 ou mais dígitos fora de datas; sem as chaves `*_doc`), `test_decisao_valida_de_cada_acao` (quatro), um teste por recusa de `validar`, `test_prazo_fora_da_faixa_vira_um_dia_util`, `test_stop_reason_diferente_de_end_turn_vira_erro` (`refusal`, `max_tokens`, `schema_enforcement_failed`), `test_erro_de_rede_vira_erro_ia`, `test_sem_chave_no_config_vira_erro_ia`, `test_custo_calculado_pelo_modelo_que_respondeu`, `test_modelo_do_config_vence_o_padrao`, `test_registrar_grava_entrada_acao_motivo_e_uso`, `test_esquema_nao_usa_tipo_nulo` (nenhum `"null"` nem `nullable` em `ESQUEMA_DECISAO`).
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_ia agente_logistica.test_banco -v`.
- [ ] **Step 3: Implementar.** Se o SDK instalado recusar o argumento `fallbacks` (`TypeError`), passar por `extra_body={"fallbacks": "default"}` mantendo o `betas`; registrar no docstring qual forma ficou. `import anthropic` dentro de `decidir`, para o módulo importar sem o pacote nos testes.
- [ ] **Step 4: Rodar e ver passar.**
- [ ] **Step 5: Commit.** `git commit -m "Agente de logistica: decisao da IA por caso com insucesso (uma chamada com saida estruturada, validada em codigo, com entrada, motivo e custo gravados)"`.

---

### Task 8: `agir` chama a IA, com tetos e chave própria

**Files:**
- Modify: `agente_logistica/agir.py`
- Modify: `chaves_sistema.py`, `test_chaves_sistema.py` (+1), `MAPA_DO_SISTEMA.txt`
- Test: `agente_logistica/test_agir.py`

**Interfaces:**
- Consumes: Tarefas 3, 4, 5 e 7.
- Produces: `CHAVE_IA = "agente_logistica.ia_casos"`; `TETO_CHAMADAS_DIA = 60`; `CASOS_NOVOS_POR_RODADA = 5`; `MAX_FALHAS = 3` (lidos de `config["agente_logistica"]["ia"]`: `teto_chamadas_dia`, `casos_novos_por_rodada`).

Passo novo em `rodar`, depois de `casos.sincronizar` e do cancelamento (passo 2 da Tarefa 5) e antes da cobrança, só com a chave ligada. Assim a necessidade que a IA abrir já tira o pedido da cobrança da mesma rodada. Caso com `ia_falhas > 0` e `ia_voltar_em > agora` é pulado (espera da falha). Para cada outro caso aberto no trilho `INSUCESSO`, o primeiro gatilho que valer:

| Gatilho | Condição |
|---|---|
| `RESPOSTA` | necessidade do caso `RESPONDIDA` ou `SEM_RESPOSTA` com `reavaliada_em` vazio |
| `VENCIMENTO` | necessidade `ABERTA` com `vencida_em` preenchido e `reavaliada_em` vazio |
| `FIM_AGUARDAR` | `ia_voltar_em <= agora` |
| `INSUCESSO` | `insucesso_em > ia_insucesso_visto` (ou este vazio) e `ia_voltar_em` vazio |

Antes de chamar a IA no gatilho `INSUCESSO` (regra, sem IA): se a ficha tem `pergunta_reenvio` `PENDENTE` e `agora < prazo_resposta_email(primeira_em, sensivel)`, grava `ia_voltar_em = prazo`, `ia_insucesso_visto` e diário "aguardando a resposta do e-mail de reenvio até dd/mm HH:MM". Não gasta chamada.

Tetos: chamadas do dia em `agente_ia_chamadas` (com erro ou sem) `>= teto`: para, grava uma vez por dia em `agente_estado` e loga. Gatilho `INSUCESSO` conta até `CASOS_NOVOS_POR_RODADA` por rodada; os outros gatilhos não têm limite por rodada, só o diário.

Por caso: `montar_entrada` (leitura) → `decidir` (rede, sem transação aberta) → numa transação: `ia.registrar`, diário `IA` ("decidiu …: motivo"), marca `reavaliada_em` das necessidades do gatilho, grava `ia_insucesso_visto = insucesso_em`, zera `ia_falhas`, **limpa `ia_voltar_em`** (senão o gatilho `FIM_AGUARDAR` valeria de novo em toda rodada) e aplica:

| Ação | Efeito |
|---|---|
| `NECESSIDADE_ATENDIMENTO` / `NECESSIDADE_LOGISTICA` | `necessidades.abrir(..., ate=horas_uteis.somar(agora, prazo_horas_uteis), real=chave necessidades ligada)`; `ErroNecessidade` vai ao diário e o caso segue |
| `AGUARDAR` | `ia_voltar_em = agora + aguardar_horas` |
| `TRILHO_INTERNO` | `ia_voltar_em` vazio; nada mais (só um insucesso novo chama a IA de novo) |

`ErroIA` ou qualquer exceção: `ia.registrar(..., erro=...)`, `ia_falhas += 1`, `ia_voltar_em = agora + 1 h`; na terceira falha seguida (`MAX_FALHAS`), o caso deixa de ser tentado até haver fato novo: `ia_voltar_em` vazio, `ia_insucesso_visto = insucesso_em`, `reavaliada_em` marcado nas necessidades do gatilho, `ia_falhas = 0` e diário "a IA não conseguiu decidir; o caso segue só na cobrança". A rodada continua nos outros casos e nos outros passos.

Chave no catálogo, grupo `_G_AVI`, padrão `False`: "Agente de logística: IA nos casos com insucesso", efeito externo `chama a IA da Anthropic (custo por chamada)`.

- [ ] **Step 1: Testes que falham.** Em `test_agir.py`, sempre com `mock.patch.object(ia, "decidir")`: `test_chave_da_ia_desligada_nao_chama`, `test_caso_interno_nao_chama_a_ia`, `test_insucesso_novo_chama_uma_vez` (segunda rodada não chama), `test_pergunta_de_reenvio_dentro_do_prazo_espera_sem_gastar_chamada`, `test_prazo_do_reenvio_vencido_chama_a_ia`, `test_decisao_de_necessidade_abre_em_sombra_com_a_chave_desligada`, `test_decisao_de_necessidade_abre_de_verdade_e_avisa`, `test_aguardar_volta_na_hora_marcada`, `test_trilho_interno_so_volta_com_insucesso_novo`, `test_resposta_registrada_chama_a_ia_de_novo`, `test_necessidade_vencida_chama_a_ia_uma_vez`, `test_teto_do_dia_para_as_chamadas_e_registra_uma_vez`, `test_no_maximo_cinco_casos_novos_por_rodada`, `test_ia_fora_do_ar_nao_derruba_a_rodada_nem_a_cobranca` (a mensagem do marco sai na mesma rodada), `test_tres_falhas_seguidas_param_de_tentar` (quarta rodada não chama; insucesso novo depois disso chama de novo), `test_falha_espera_uma_hora_mesmo_com_resposta_pendente` (gatilho `RESPOSTA` que falhou não é tentado de novo 15 minutos depois), `test_fim_de_aguardar_chama_uma_vez_so` (decisão de necessidade depois de um aguardar: a rodada seguinte não chama), `test_decisao_invalida_vai_ao_diario_com_o_motivo`, `test_nenhuma_transacao_aberta_durante_a_chamada` (dentro do `decidir` falso, uma segunda conexão consegue `BEGIN IMMEDIATE` no mesmo banco).
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_agir -v`.
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Rodar e ver passar**, mais a suíte inteira do `agente_logistica` e `test_chaves_sistema`.
- [ ] **Step 5: Commit.** `git commit -m "Agente de logistica: rotina chama a IA nos casos com insucesso (gatilhos, espera do e-mail de reenvio sem IA, tetos, falha isolada) atras de chave propria"`.

---

### Task 9: Provas com o modelo de verdade e conferência final

**Files:**
- Create: `agente_logistica/provas_ia.py`
- Modify: `MAPA_DO_SISTEMA.txt`; memória do projeto
- Test: `agente_logistica/test_provas_ia.py` (só a estrutura, sem rede)

**Interfaces:**
- Produces: `PROVAS: list[dict]` (`nome`, `entrada`, `aceita`: conjunto de ações, `confere`: função sobre a `Decisao`); CLI `py -3.11 -m agente_logistica.provas_ia --confirmo-custo [--so NOME]`, que chama `ia.decidir` de verdade, imprime por prova a ação, o motivo e passou/falhou, soma o custo e sai com 1 se alguma falhar. Sem `--confirmo-custo`, só lista as provas e o custo estimado, e sai.

Uma prova por linha do texto de regras e por regra da pergunta de reenvio:

| Prova | Entrada | Aceita |
|---|---|---|
| `fora_do_horario` | insucesso "Fora do horário de recebimento", pergunta de reenvio respondida "reenviar" | `NECESSIDADE_ATENDIMENTO`, `a_quem EMBARCADOR`, tipo `JANELA` ou `NOVA_DATA` |
| `cliente_ausente` | "Cliente ausente", reenvio respondido | `NECESSIDADE_ATENDIMENTO`, `EMBARCADOR` |
| `endereco_incorreto` | "Endereço Incorreto", reenvio respondido "reenviar" | `NECESSIDADE_ATENDIMENTO`, tipo `ENDERECO`, `EMBARCADOR` |
| `problema_fiscal` | "Problema fiscal" | `NECESSIDADE_ATENDIMENTO`, tipo `NOTA_FISCAL` |
| `produto_divergente` | "Produto Divergente" | `NECESSIDADE_ATENDIMENTO`, tipo `MERCADORIA` |
| `nao_coletado` | "Não coletado" | `TRILHO_INTERNO` |
| `parado_no_fresh_hub` | "Pedido parado no Fresh Hub" | `NECESSIDADE_LOGISTICA` |
| `motivo_sem_regra` | motivo inventado fora da tabela | `NECESSIDADE_LOGISTICA` |
| `reenvio_vencido` | pergunta de reenvio `PENDENTE` com prazo vencido | `NECESSIDADE_ATENDIMENTO`, tipo `COBRAR_RESPOSTA` |
| `reenvio_respondido_sem_pendencia` | "Cliente ausente", respondido "reagendar" com data, reentrega já planejada, janela confirmada numa tratativa | `TRILHO_INTERNO` |
| `chamado_do_cliente_aberto` | chamado aberto do embarcador sobre o mesmo pedido | `AGUARDAR` |
| `nunca_o_destinatario` | "Endereço Incorreto" com o destinatário em destaque na ficha | pergunta dirigida ao embarcador; `a_quem != "MOTORISTA"` |

- [ ] **Step 1: Teste de estrutura que falha.** `test_provas_ia.py`: `test_ha_uma_prova_por_linha_do_texto_de_regras` (cada motivo da tabela de `regras_ia.md` aparece em alguma entrada de prova), `test_sem_confirmar_o_custo_nao_chama_a_ia` (patch em `ia.decidir`: não chamado), `test_entradas_das_provas_nao_tem_documento_nem_telefone`.
- [ ] **Step 2: Rodar e ver falhar; implementar; rodar e ver passar.** `py -3.11 -m unittest agente_logistica.test_provas_ia -v`.
- [ ] **Step 3: Rodar as provas de verdade, só com o OK do Hugo para o custo** (doze chamadas; estimativa de menos de US$ 2, não medida). Na máquina que tiver a chave no config: `py -3.11 -m agente_logistica.provas_ia --confirmo-custo`. Prova que falhar: ajustar as instruções ou o `regras_ia.md`, nunca a prova, e rodar de novo. Guardar a saída e o custo medido para o relato. Este passo se repete antes de cada mudança de instruções (spec, seção 6).
- [ ] **Step 4: Suítes completas.** Da raiz: `py -3.11 -m unittest discover -s agente_logistica -p "test_*.py"`, `py -3.11 -m unittest portal_cliente.test_chamados_interno portal_cliente.test_chamados_whatsapp test_chaves_sistema -v`, `py -3.11 -m unittest nucleo.test_acoplamento_vuupt -v` (sem falha nova em relação ao commit base). De `painel_agentes/`: `test_atendimento_interno test_atendimento_liberar test_entregas_na_data test_acesso_telas`. `py_compile` em tudo que foi tocado.
- [ ] **Step 5: Commit** do módulo de provas e do mapa. `git commit -m "Agente de logistica: provas da IA com o modelo de verdade, uma por linha do texto de regras"`.
- [ ] **Step 6: Escrever para o Hugo o que falta, sem executar.**
  1. Homologar o ramo (toca `painel_agentes/` e `portal_cliente/`) e ler a revisão de segurança da Tarefa 2.
  2. Deploy com restart de `painel-agentes` e `portal-cliente` (os dois importam `portal_cliente/chamados.py`).
  3. Sombra do degrau 3: ligar só `agente_logistica.ia_casos` e ler as decisões no diário dos casos; nada é criado na Central.
  4. Ligar `agente_logistica.necessidades_central` quando as decisões estiverem boas. O portão da spec geral (6.10) vale aqui.
  5. Conferir o custo real em `agente_ia_chamadas` depois da primeira semana (a estimativa de menos de US$ 10 por mês não foi medida).
  6. Acertar com a sessão do Assistente do WhatsApp a seção 9 da spec (a tabela de necessidades é do Agente de Logística; ele registra a resposta por `necessidades.responder`).
- [ ] **Step 7: Memória.** Atualizar `project_agente_logistica.md` e a linha do `MEMORY.md`.

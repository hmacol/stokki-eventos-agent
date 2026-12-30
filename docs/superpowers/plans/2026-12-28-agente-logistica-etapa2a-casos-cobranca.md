# Agente de Logística, etapa 2A: casos, cobrança por marco e modo sombra

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O agente abre um caso para cada pedido que perde um marco ou a data, cobra a Logística com uma mensagem por marco no grupo Tratativas e deixa tudo registrado, começando em modo sombra (compõe e mostra, não envia).

**Architecture:** Uma rotina nova (`python -m agente_logistica.agir`), em unit e timer próprios, roda dois minutos depois de cada apuração. Ela só lê `agente_situacoes` (que a apuração já grava) e escreve em tabelas novas `agente_*`. A regra de quem entra em cada mensagem é função pura; o envio passa por `notificar_whatsapp.despachar`. Duas chaves desligadas separam "compor" de "enviar".

**Tech Stack:** Python 3.11, SQLite (`dados/dados.db`), `unittest`, Flask (painel), systemd (timer), gateway OpenWA pelo `notificar_whatsapp`.

**Spec:** `docs/superpowers/specs/2026-12-26-agente-logistica-etapa2-conversar-design.md` (seções 5.1, 5.2, 5.3, 5.5, 5.7, 5.8, 5.9). Spec geral: `docs/superpowers/specs/2026-12-25-agente-logistica-design.md`.

**Este plano cobre os degraus 1 (sombra) e 2 (cobrança real) da seção 5.9.** Necessidades na Central e IA (seções 5.4 e 5.6, degrau 3) estão no plano `2026-12-28-agente-logistica-etapa2b-necessidades-ia.md`, que depende deste.

## Global Constraints

- Python sempre `py -3.11`. Testes com `unittest`, sem pytest.
- Testes de `agente_logistica` rodam da raiz: `py -3.11 -m unittest agente_logistica.test_X -v`. Testes do painel rodam de dentro de `painel_agentes/` com `CHAVES_SISTEMA_IGNORAR_TELA=1`. Nunca os dois no mesmo comando.
- A apuração (`agente_logistica/apurar.py`) continua sem rede. Tudo que usa rede fica em `agir.py`, e nenhuma falha de `agir` pode interromper a apuração (são processos separados; `apurar.py` não importa `agir`, `mensagens` nem `notificar_whatsapp`).
- Nada escreve na Stokki, na Vuupt ou na Lalamove. Nenhum arquivo novo importa cliente da Vuupt (`nucleo/test_acoplamento_vuupt.py`).
- Todo envio de WhatsApp passa por `notificar_whatsapp.despachar`. Nenhuma chamada direta a `integracao_openwa` fora dele.
- Origem própria `agente_logistica` no `despachar`, teto diário padrão **12** mensagens, que não gasta o teto dos outros avisos.
- O painel nunca envia WhatsApp pelo agente: só grava nas tabelas. Quem envia é a rotina `agir`. É isso que mantém a homologação sem saída.
- Telefone só pelo config (`assistente_whatsapp.tratativas.logistica` e `.atendimento`, só dígitos). Nenhum número em tabela, log, teste com valor real ou documento. O texto guardado usa a marca `@Logística` / `@Atendimento`; o número entra só na hora do envio.
- As duas chaves nascem **desligadas**: `agente_logistica.casos` e `agente_logistica.cobranca_tratativas`.
- Valores do desenho: caso só para EM_RISCO e ATRASADO com data devida vencida há até **30** dias (`consulta.DIAS_ATRASADO_ANTIGO`); marcos às **16:00**, **22:30**, **05:30**, **10:00** (constantes de `situacao.py`); mensagem diária às **08:00** em dia útil; até **8** pedidos por mensagem.
- Tabelas novas criadas pelo módulo em `banco.ESQUEMA`. Nomes conferidos livres na VPS em 28/12: `agente_casos`, `agente_casos_diario`, `agente_cobrancas`, `agente_mensagens`, `agente_estado`.
- Transações curtas: nenhuma transação aberta durante `despachar` (ele pode esperar até 20 s pelo intervalo mínimo).
- Rejeição sempre com o motivo, na tela, no log e no registro.
- Estilo dos arquivos de `agente_logistica/`: comentário e log sem acento; texto que a equipe lê, com acento.
- `MAPA_DO_SISTEMA.txt` atualizado no mesmo commit que cria arquivo, rotina ou tabela.
- Commit local só com autorização do Hugo para este plano; mensagem `Agente de logistica: ...`; só `git add` dos arquivos da tarefa. Push e deploy só com pedido explícito dele.
- `integracao_openwa.enviar_texto(cfg, chat_id, texto, mencoes=None)` e `notificar_whatsapp.despachar(..., grupo_id=None, mencoes=None)` **já existem no master** (o ramo do Assistente do WhatsApp entrou em 28/12 e foi trazido para este ramo pelo merge `3e2eb9e4`). A Tarefa 4 só usa; não mexe em `integracao_openwa.py`.

## Review Focus

1. **Rotina parada na hora do marco.** Se `agir` volta horas depois (unit falhou, VPS reiniciou), a mensagem das 05h30 não pode sair às 14h. Vale a janela de 2 horas; passou, nada sai (quem avisa que a rotina parou é o `stokki-alerta-falha` da unit). Teste na Tarefa 3.
2. **Virada do dia no marco das 22h30.** Uma rodada às 00h14 ainda está dentro da janela do marco de ontem: a chave e as datas dos pedidos são as de ontem. Teste na Tarefa 3.
3. **Tratativas sem configuração com a chave de envio ligada.** `despachar` sem `grupo_id` cai no grupo padrão das notificações: a mensagem iria para o grupo errado. Sem grupo do Tratativas, a mensagem fica `NAO_ENVIADA` com motivo e `despachar` não é chamado. Teste na Tarefa 4.
4. **Apuração parada.** Com `agente_situacoes` velha (mais de 30 min), cobrar seria repetir uma foto antiga. A rodada registra e sai sem abrir caso nem cobrar. Teste na Tarefa 5.
5. **Dia de ligar com passivo grande.** Na primeira rodada com a chave ligada, só clientes sensíveis ganham caso; os outros 100 pedidos já atrasados não entram em nenhuma mensagem. Teste na Tarefa 2.

---

## Antes de começar: prévia das telas (o Hugo escolhe)

Não é tarefa de subagente. Quem conduz o plano monta um HTML estático com duas ou três opções de layout para cada item abaixo e manda ao Hugo; as Tarefas 1 a 5 seguem enquanto ele escolhe, a Tarefa 6 só começa com a escolha feita.

- Estado do caso na linha de `/entregas-na-data` (ex.: "cobrado às 22h44", "ciente até 05/01").
- Bloco "Caso" na ficha do pedido: diário e botão "Ciente" (motivo + "até quando").
- Aba "Mensagens do agente": texto inteiro, hora, destino e situação (sombra, enviada, não enviada com o motivo).

Usar os estilos de `painel_agentes/templates/entregas_na_data.html` e `_ficha_agente.html`. Arquivo no scratchpad da sessão, não no repositório.

**Ramo em dia.** O ramo `agente-logistica-etapa2` nasceu do master de 26/12 (`67a71ca6`). Antes da Tarefa 1: `git fetch origin` e, se o master andou, `git merge origin/master` (sem rebase; é commit local, entra na mesma autorização do Hugo). **Feito em 28/12** (merge `3e2eb9e4`, 107 commits, sem conflito; o catálogo tinha 66 chaves depois dele). O catálogo de chaves e `notificar_whatsapp.py` são os arquivos com mais chance de ter mudado; por isso as tarefas dizem "+2" na contagem do catálogo, sem número fixo.

---

### Task 1: Tabelas novas e o insucesso gravado na situação

**Files:**
- Modify: `agente_logistica/banco.py` (docstring, `ESQUEMA`, `garantir_esquema`)
- Modify: `agente_logistica/apurar.py:116-139` (`_gravar_situacao`)
- Test: `agente_logistica/test_banco.py`, `agente_logistica/test_apurar.py`

**Interfaces:**
- Produces: tabelas abaixo; colunas `agente_situacoes.insucesso_em` (texto `banco.FMT`) e `agente_situacoes.insucesso_motivo`, gravadas a cada apuração a partir de `fato["insucesso_em"]` e `fato["insucesso_motivo"]`.

```sql
CREATE TABLE IF NOT EXISTS agente_estado (chave TEXT PRIMARY KEY, valor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agente_casos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_base TEXT NOT NULL,
    trilho TEXT NOT NULL,                 -- INTERNO | INSUCESSO
    situacao_abertura TEXT NOT NULL, marco_abertura INTEGER, motivo_abertura TEXT,
    ultima_situacao TEXT NOT NULL, ultimo_marco INTEGER,
    aberto_em TEXT NOT NULL, fechado_em TEXT,
    fecho TEXT,                           -- ENTREGUE_NA_DATA | ENTREGUE_FORA_DA_DATA | ENTREGUE | VOLTOU_AO_PRAZO | SEM_DATA | CANCELADO | RETIRADO | SEM_REGISTRO | ATRASADO_ANTIGO
    ciente_ate TEXT, ciente_motivo TEXT, ciente_por TEXT, ciente_em TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agente_casos_aberto ON agente_casos(codigo_base) WHERE fechado_em IS NULL;
CREATE INDEX IF NOT EXISTS idx_agente_casos_base ON agente_casos(codigo_base);
CREATE TABLE IF NOT EXISTS agente_casos_diario (
    id INTEGER PRIMARY KEY AUTOINCREMENT, caso_id INTEGER NOT NULL, em TEXT NOT NULL,
    tipo TEXT NOT NULL,                   -- ABERTURA | SITUACAO | TRILHO | COBRANCA | CIENTE | ENCERRAMENTO
    texto TEXT NOT NULL, dados TEXT       -- dados: JSON opcional
);
CREATE INDEX IF NOT EXISTS idx_agente_diario ON agente_casos_diario(caso_id, id);
CREATE TABLE IF NOT EXISTS agente_cobrancas (
    chave TEXT PRIMARY KEY,               -- MARCO<n>:<AAAA-MM-DD> | DIARIA:<AAAA-MM-DD>
    rodada_em TEXT NOT NULL, qtd_pedidos INTEGER NOT NULL, mensagem_id INTEGER
);
CREATE TABLE IF NOT EXISTS agente_mensagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT, chave TEXT NOT NULL UNIQUE, criada_em TEXT NOT NULL,
    tipo TEXT NOT NULL,                   -- MARCO | DIARIA
    destino TEXT NOT NULL,                -- LOGISTICA | ATENDIMENTO
    texto TEXT NOT NULL, qtd_pedidos INTEGER NOT NULL DEFAULT 0,
    situacao TEXT NOT NULL,               -- PENDENTE | SOMBRA | ENVIADA | NAO_ENVIADA | FALHOU
    motivo TEXT, resolvida_em TEXT
);
```

- [ ] **Step 1: Testes que falham.** Em `test_banco.py`: `test_tabelas_da_etapa2_existem` (as cinco tabelas aparecem em `sqlite_master` depois de `banco.conectar`); `test_banco_antigo_ganha_as_colunas_de_insucesso` (cria `agente_situacoes` com o esquema antigo, sem as duas colunas, chama `banco.garantir_esquema` e confere `PRAGMA table_info`; chamar duas vezes não levanta); `test_dois_casos_abertos_do_mesmo_pedido_sao_recusados` (segundo `INSERT` com `fechado_em IS NULL` levanta `sqlite3.IntegrityError`; com o primeiro fechado, passa). Em `test_apurar.py`: `test_situacao_guarda_o_ultimo_insucesso` (pedido com parada INSUCESSO: `insucesso_em` e `insucesso_motivo` preenchidos na linha; pedido sem insucesso: os dois `NULL`).
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_banco agente_logistica.test_apurar -v`. Esperado: os quatro testes novos falham (tabela ou coluna inexistente).
- [ ] **Step 3: Implementar.** Acrescentar o SQL acima a `ESQUEMA` e as tabelas ao docstring. Em `garantir_esquema`, depois do `executescript`, aplicar `_COLUNAS_NOVAS = (("agente_situacoes", "insucesso_em", "TEXT"), ("agente_situacoes", "insucesso_motivo", "TEXT"))` com `ALTER TABLE ... ADD COLUMN` só quando `PRAGMA table_info` não tem a coluna (mesmo padrão de `portal_cliente/chamados.py:_migrar`). Em `_gravar_situacao`, incluir os dois campos no dict `campos` (`agora_txt(fato["insucesso_em"])` ou `None`). A comparação `mudou` não muda.
- [ ] **Step 4: Rodar e ver passar.** Mesmo comando, mais `agente_logistica.test_ficha agente_logistica.test_consulta`. Esperado: tudo OK. Se `test_apurar` contar linhas pelas tabelas de `TABELAS` (linha 24), as tabelas novas não entram na lista: a apuração não escreve nelas.
- [ ] **Step 5: Commit.** `git add agente_logistica/banco.py agente_logistica/apurar.py agente_logistica/test_banco.py agente_logistica/test_apurar.py` e `git commit -m "Agente de logistica: tabelas dos casos e ultimo insucesso gravado na situacao (base da etapa 2)"`.

---

### Task 2: O caso (abrir, acompanhar, fechar, ciente)

**Files:**
- Create: `agente_logistica/casos.py`
- Test: `agente_logistica/test_casos.py`

**Interfaces:**
- Consumes: tabelas da Tarefa 1; `consulta.DIAS_ATRASADO_ANTIGO`; `banco.agora_txt`, `banco.FMT`.
- Produces:

```python
INTERNO, INSUCESSO = "INTERNO", "INSUCESSO"
MAX_DIAS_CIENTE = 30

class ErroCaso(ValueError): ...

def ligado_em(conn, agora: datetime) -> datetime
    # 1a chamada grava agente_estado['casos_ligado_em'] = agora; depois devolve o gravado.
    # Ajuste da revisao final (28/12): guarda tambem 'casos_ultima_rodada' a cada chamada; se a
    # ultima rodada tem mais de MAX_PARADA (24 h), a ancora vira `agora` (religar a chave depois
    # de um teste nao despeja o que atrasou no intervalo). O limite de 24 h e decisao a confirmar.
def sincronizar(conn, agora: datetime, ligado: datetime,
                com_pendencia: frozenset[int] = frozenset()) -> dict
    # {"abertos": [caso_id], "fechados": [caso_id], "erros": int}
def abertos(conn) -> list[dict]
    # um dict por caso aberto: colunas de agente_casos (com "id") + as de agente_situacoes do pedido
def registrar(conn, caso_id: int, tipo: str, texto: str, agora: datetime, dados: dict | None = None) -> None
    # INSERT no diario, sem commit (quem chama abre a transacao)
def do_pedido(conn, codigo_base: str) -> list[dict]
    # todos os casos do pedido, do mais novo pro mais antigo, cada um com "diario": [linhas em ordem]
def marcar_ciente(conn, caso_id: int, motivo: str, ate: date, por: str, agora: datetime | None = None) -> None
```

Regras de `sincronizar` (uma transação curta por caso; erro num pedido faz `rollback`, loga e segue):

| Linha em `agente_situacoes` | Caso aberto? | O que faz |
|---|---|---|
| EM_RISCO, ou ATRASADO com `data_vigente >= hoje - 30`; e (`sensivel = 1` ou `desde > ligado`) | não | abre; trilho INSUCESSO se `insucesso_em` preenchido, senão INTERNO; diário `ABERTURA` com situação, marco e motivo |
| a mesma, mas `sensivel = 0` e `desde <= ligado` (passivo) | não | não abre |
| NO_PRAZO, SEM_DATA ou ATRASADO antigo | não | não abre |
| `(situacao, marco)` diferente de `(ultima_situacao, ultimo_marco)` | sim | atualiza os dois campos; diário `SITUACAO` com o motivo novo |
| `insucesso_em` preenchido e trilho INTERNO | sim | trilho vira INSUCESSO; diário `TRILHO` |
| NO_PRAZO | sim | fecha `VOLTOU_AO_PRAZO`, salvo se o id está em `com_pendencia` |
| SEM_DATA | sim | fecha `SEM_DATA`, salvo `com_pendencia` |
| ATRASADO com `data_vigente < hoje - 30` | sim | fecha `ATRASADO_ANTIGO`, salvo `com_pendencia` |
| linha sumiu e há `agente_desfechos` | sim | fecha sempre: ENTREGUE vira `ENTREGUE_NA_DATA` (`na_data_vigente = 1`), `ENTREGUE_FORA_DA_DATA` (`na_data_vigente = 0`) ou só `ENTREGUE` (`na_data_vigente` vazio: sem data vigente não se afirma atraso); os outros desfechos viram o próprio nome |
| linha sumiu e não há desfecho | sim | fica como está (a apuração só apaga a linha junto com o desfecho) |

Todo fechamento grava `fechado_em`, `fecho` e diário `ENCERRAMENTO`. Risco novo depois do fechamento abre **outro** caso.

`marcar_ciente`: motivo vazio levanta `ErroCaso("Informe o motivo.")`; `ate` anterior a hoje ou mais de `MAX_DIAS_CIENTE` dias à frente levanta `ErroCaso` com o intervalo aceito; caso fechado ou inexistente levanta `ErroCaso`. Grava `ciente_ate`, `ciente_motivo`, `ciente_por`, `ciente_em` e diário `CIENTE` ("Ciente até dd/mm: motivo (por fulano)"). Marcar de novo sobrescreve. Não toca em data devida nem em situação.

- [ ] **Step 1: Testes que falham.** `test_casos.py` monta o banco com `banco.conectar(tmp)` e insere direto em `agente_situacoes`, `agente_datas_devidas` e `agente_desfechos` (helper `_situacao(base, situacao, marco=None, desde=..., sensivel=0, data_vigente=..., insucesso_em=None)`). `agora = datetime(2026, 11, 10, 9, 0)`, `ligado = datetime(2026, 11, 9, 8, 0)`. Um teste por linha da tabela acima, com estes nomes: `test_risco_novo_abre_caso_interno`, `test_insucesso_abre_no_trilho_insucesso`, `test_passivo_nao_sensivel_nao_abre`, `test_passivo_sensivel_abre`, `test_no_prazo_sem_data_e_atrasado_antigo_nao_abrem`, `test_mudanca_de_marco_vai_para_o_diario`, `test_insucesso_no_meio_do_caso_troca_o_trilho`, `test_voltou_ao_prazo_fecha`, `test_pendencia_segura_o_caso_ate_o_desfecho` (com o id em `com_pendencia`: NO_PRAZO não fecha; desfecho ENTREGUE fecha), `test_atrasado_ha_mais_de_30_dias_fecha_como_antigo`, `test_entregue_na_data_e_fora_da_data`, `test_risco_depois_de_fechado_abre_outro_caso` (dois casos em `do_pedido`, o novo primeiro), `test_segunda_rodada_igual_nao_escreve_nada` (contagem do diário não muda), `test_erro_num_pedido_nao_derruba_os_outros` (patch em `casos.registrar` levantando na primeira chamada), `test_ligado_em_grava_uma_vez`. Para o ciente: `test_ciente_grava_e_vai_para_o_diario`, `test_ciente_sem_motivo_recusa`, `test_ciente_com_data_passada_ou_alem_de_30_dias_recusa`, `test_ciente_em_caso_fechado_recusa`.
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_casos -v`. Esperado: `ModuleNotFoundError: agente_logistica.casos`.
- [ ] **Step 3: Implementar `casos.py`** com as assinaturas e a tabela acima. `abertos` faz `LEFT JOIN agente_situacoes`; caso cujo pedido não tem mais linha vem com as colunas da situação em `None`.
- [ ] **Step 4: Rodar e ver passar.** Mesmo comando. Esperado: 19 testes OK.
- [ ] **Step 5: Commit.** `git add agente_logistica/casos.py agente_logistica/test_casos.py`; `git commit -m "Agente de logistica: caso por pedido em risco (abre, acompanha, fecha sozinho, ciente da equipe)"`.

---

### Task 3: Quem entra em cada cobrança e o texto da mensagem

**Files:**
- Create: `agente_logistica/cobranca.py` (regra pura: sem banco, sem rede)
- Test: `agente_logistica/test_cobranca.py`

**Interfaces:**
- Consumes: dicts de `casos.abertos`; `situacao.HORA_MARCO_*`; `regras.feriados.eh_dia_util`, `dia_util_anterior`.
- Produces:

```python
JANELA = timedelta(hours=2)
MAX_PEDIDOS = 8
HORA_DIARIA = time(8, 0)

def devidas(agora: datetime, feitas: set[str]) -> list[tuple[str, int | None, date]]
    # [(chave, marco, dia)]; marco None = diaria. So as que estao na janela e fora de `feitas`.
def selecionar(casos: list[dict], marco: int | None, dia: date, hoje: date,
               aguardando: frozenset[str] = frozenset()) -> tuple[list[dict], int]
    # (pedidos na ordem da mensagem, quantos ficaram de fora por estar em `aguardando`)
def texto(marco: int | None, dia: date, pedidos: list[dict], n_aguardando: int,
          agora: datetime, url_painel: str) -> str
```

`devidas`: para cada marco `n` com hora `h` e para `d` em (hoje, ontem): se `combine(d, h) <= agora < combine(d, h) + JANELA` e `MARCO{n}:{d}` não está em `feitas`, entra `(chave, n, d)`. Diária: `eh_dia_util(hoje)` e `08:00 <= agora < 10:00`, chave `DIARIA:{hoje}`.

`selecionar` (sendo `D` a `data_vigente` do pedido):

| Cobrança | Entra o caso com |
|---|---|
| Marco 1 (16:00) | EM_RISCO, `marco == 1`, `dia_util_anterior(D) == dia` |
| Marco 2 (22:30) | EM_RISCO, `D == dia + 1`, `planejado_para` vazio |
| Marco 3 (05:30) | EM_RISCO, `D == dia`, `marco` em (1, 2, 3, 5) |
| Marco 4 (10:00) | EM_RISCO, `D == dia`, `marco == 4` |
| Diária (08:00) | ATRASADO, ou EM_RISCO com `marco` vazio (risco só pelo vigia) |

Fora da lista em qualquer cobrança: caso com `ciente_ate >= hoje`; caso sem linha de situação. Pedido cujo `codigo_base` está em `aguardando` sai da lista e soma no segundo valor. Ordem: `sensivel` primeiro, depois `data_vigente` mais antiga, depois `codigo_base`.

`texto`, primeira linha por cobrança (N = total da lista, não o que coube):

| Cobrança | Primeira linha |
|---|---|
| Marco 1 | `@Logística 16h14 · 3 pedidos ainda em espera na Stokki` |
| Marco 2 | `@Logística 22h44 · 6 pedidos de amanhã (29/12) ainda fora de rota` (rodada depois da meia-noite, quando a data-alvo já é o dia de `agora`: `de hoje (29/12)`) |
| Marco 3 | `@Logística 05h44 · 2 pedidos de hoje (29/12) sem rota enviada com motorista` |
| Marco 4 | `@Logística 10h14 · 1 pedido de hoje (29/12) com rota ainda não iniciada` |
| Diária | `@Logística 08h14 · 5 pedidos atrasados ou com pendência` |

Depois, uma linha por pedido (até `MAX_PEDIDOS`): `★ ` só para sensível, `codigo_ativo` (ou o `codigo_base`), `destinatario_nome` e `embarcador_nome` entre parênteses, cada nome sem sequência de 10 ou mais dígitos seguidos (documento ou telefone colado no nome) e cortado em 30 caracteres; no marco 1 e na diária a linha termina com ` · devida dd/mm`. Passou de 8: `e mais N · {url_painel}/entregas-na-data?situacao=EM_RISCO&data=AAAA-MM-DD` (marco 1: sem `data`; diária: sem filtro nenhum, só `{url_painel}/entregas-na-data`, porque a lista dela mistura atrasados e em risco). Com `n_aguardando > 0`, última linha `N aguardando resposta do embarcador`. A hora da primeira linha é a de `agora`. O texto nunca traz telefone.

- [ ] **Step 1: Testes que falham.** Casos de `devidas`: `test_marco_devido_na_primeira_rodada_depois_da_hora` (22:44 devolve `("MARCO2:2026-12-28", 2, date(2026,12,28))`), `test_marco_ja_feito_nao_volta`, `test_rotina_parada_perde_o_marco` (05:30 visto às 08:00: fora da janela, não devolve), `test_rodada_depois_da_meia_noite_ainda_e_o_marco_de_ontem` (00:14 de 29/12 devolve a chave de 28/12 com `dia` 28/12), `test_diaria_so_em_dia_util` (sábado e feriado não devolvem; segunda 08:14 devolve), `test_diaria_fora_da_janela_nao_sai` (10:14 não devolve). Casos de `selecionar`, um por linha da tabela, mais `test_marco2_ignora_pedido_ja_planejado`, `test_marco1_na_sexta_pega_pedido_de_segunda`, `test_ciente_sai_e_volta_no_dia_seguinte_ao_prazo`, `test_aguardando_sai_da_lista_e_entra_na_contagem`, `test_ordem_sensivel_depois_data_mais_antiga`. Casos de `texto`: `test_primeira_linha_de_cada_cobranca` (as cinco linhas da tabela, com singular e plural), `test_nove_pedidos_mostram_oito_e_o_link`, `test_linha_de_aguardando`, `test_nome_longo_e_cortado_em_30`, `test_texto_nao_tem_digitos_de_telefone` (nenhuma sequência de 10 ou mais dígitos).
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_cobranca -v`. Esperado: `ModuleNotFoundError`.
- [ ] **Step 3: Implementar `cobranca.py`.**
- [ ] **Step 4: Rodar e ver passar.** Esperado: todos OK.
- [ ] **Step 5: Commit.** `git add agente_logistica/cobranca.py agente_logistica/test_cobranca.py`; `git commit -m "Agente de logistica: regra de quem entra na cobranca de cada marco e texto da mensagem (sem banco, sem rede)"`.

---

### Task 4: Mensagens do agente e envio com marcação

**Files:**
- Modify: `notificar_whatsapp.py` (docstring do topo, constantes de origem ~linha 183, `_enviados_hoje` ~l.778, `_teto` ~l.806)
- Create: `agente_logistica/mensagens.py`
- Test: `test_notificar_whatsapp_agente.py` (novo, na raiz), `agente_logistica/test_mensagens.py`

**Interfaces:**
- Consumes (já no master): `notificar_whatsapp.despachar(config, origem, tipo, texto, assinatura=None, modo_teste=False, conn=None, agora=None, dormir=time.sleep, grupo_id=None, mencoes=None) -> str`, que repassa `mencoes` (lista de números só com dígitos) a `integracao_openwa.enviar_texto`.
- Produces em `notificar_whatsapp`: `ORIGEM_AGENTE_LOGISTICA = "agente_logistica"`, `TETO_AGENTE_LOGISTICA_PADRAO = 12`. Teto lido de `config["agente_logistica"]["teto_whatsapp_dia"]` (ramo novo em `_teto`, no padrão do `ORIGEM_ASSISTENTE`). A origem conta sozinha em `_enviados_hoje` (entra na condição `origem = ?`) e entra na tupla `proprias`.
- Produces em `mensagens`:

```python
LOGISTICA, ATENDIMENTO = "LOGISTICA", "ATENDIMENTO"
MARCA = {LOGISTICA: "@Logística", ATENDIMENTO: "@Atendimento"}
PENDENTE, SOMBRA, ENVIADA, NAO_ENVIADA, FALHOU = "PENDENTE", "SOMBRA", "ENVIADA", "NAO_ENVIADA", "FALHOU"
VALIDADE = timedelta(hours=2)

def criar(conn, chave: str, tipo: str, destino: str, texto: str, qtd_pedidos: int,
          agora: datetime, real: bool) -> int | None
    # INSERT OR IGNORE pela chave, sem commit; None se a chave ja existia. real=False nasce SOMBRA; True nasce PENDENTE.
def tratativas(config: dict | None) -> tuple[str | None, dict[str, str]]
    # (grupo, {LOGISTICA: numero, ATENDIMENTO: numero}); grupo = agente_logistica.tratativas_grupo_id
    # ou, na falta, assistente_whatsapp.tratativas.grupo_id
def entregar(conn, config: dict | None, agora: datetime) -> dict
    # processa as PENDENTE; {"enviadas": n, "nao_enviadas": n, "falharam": n}
def listar(conn, dias: int = 14) -> list[dict]     # mais nova primeiro
```

`entregar`, por mensagem PENDENTE, nesta ordem:

| Condição | Situação final | Motivo gravado |
|---|---|---|
| `criada_em` há mais de `VALIDADE` | NAO_ENVIADA | `passou da hora` |
| sem grupo do Tratativas no config | NAO_ENVIADA | `grupo Tratativas não configurado` (não chama `despachar`) |
| `despachar` devolve `enviado` | ENVIADA | |
| devolve `nao_enviado` | NAO_ENVIADA | o motivo da última linha de `notificacoes_whatsapp` daquela assinatura (teto, canal em pausa) |
| devolve `desligado` | NAO_ENVIADA | `WhatsApp desligado ou sem configuração` |
| devolve `modo_teste` | NAO_ENVIADA | `modo teste` |
| devolve `falhou`, ou levanta | FALHOU | `gateway fora do ar ou envio recusado` |

Chamada: `despachar(config, ORIGEM_AGENTE_LOGISTICA, tipo, texto_final, assinatura=chave, conn=conn, agora=agora, grupo_id=grupo, mencoes=[numero] ou None)`. `texto_final` troca `MARCA[destino]` por `@<numero>` quando há número daquele destino no config; sem número, o texto vai com a marca e sem `mencoes`. O `agora` passado a cada `despachar` avança dentro do lote (`agora` sem microssegundos + segundos inteiros decorridos desde o começo de `entregar`): com o mesmo `agora` para todas, o intervalo mínimo entre envios do `despachar` era furado a partir da terceira pendente. `NAO_ENVIADA` sem motivo gravado pelo canal usa o motivo de reserva `o canal não informou o motivo (teto do dia ou canal em pausa)`. `cancelar_pendentes(conn, motivo, agora) -> int` marca toda `PENDENTE` como `NAO_ENVIADA` com o motivo (usada por `agir` quando a chave da cobrança está desligada). Mensagem FALHOU ou NAO_ENVIADA não é tentada de novo. O log traz só id, chave e situação, nunca o texto final.

- [ ] **Step 1: Testes que falham.** `test_notificar_whatsapp_agente.py` (mesmo preparo de `test_notificar_whatsapp_espera.py`): `test_teto_do_agente_e_proprio` (12 `enviado` da origem `agente_logistica` no dia: a 13ª volta `nao_enviado`; 12 de outra origem não contam), `test_agente_nao_gasta_o_teto_dos_outros_avisos`. `test_mensagens.py`: `test_criar_real_nasce_pendente_e_sombra_nasce_sombra`, `test_chave_repetida_nao_cria_de_novo`, um teste por linha da tabela de `entregar` (patch em `mensagens.notificar_whatsapp.despachar`), `test_numero_entra_so_no_envio` (o texto passado a `despachar` tem `@5511...`; o texto em `agente_mensagens` continua com `@Logística`), `test_sem_numero_vai_com_a_marca_e_sem_mencao`, `test_grupo_proprio_do_agente_vence_o_do_assistente`, `test_falha_nao_e_tentada_de_novo` (segunda chamada de `entregar` não chama `despachar`), `test_nenhuma_transacao_aberta_durante_o_despachar` (dentro do `despachar` falso, `conn.in_transaction` é `False`).
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest test_notificar_whatsapp_agente agente_logistica.test_mensagens -v`.
- [ ] **Step 3: Implementar.** No docstring de `notificar_whatsapp.py`, registrar a origem nova e que ela é exceção ao limite de 200 caracteres (a lista vai inteira, decisão do Hugo de 25/12 sobre o apoio da Quécia).
- [ ] **Step 4: Rodar e ver passar.** Mesmo comando, mais `py -3.11 -m unittest test_notificar_whatsapp_escala test_notificar_whatsapp_cross test_notificar_whatsapp_espera test_integracao_openwa_leitura -v` (não podem regredir). `test_notificar_whatsapp` já tinha falhas antes deste ramo: comparar com o resultado no commit base, não exigir verde.
- [ ] **Step 5: Commit.** `git add notificar_whatsapp.py test_notificar_whatsapp_agente.py agente_logistica/mensagens.py agente_logistica/test_mensagens.py`; `git commit -m "Agente de logistica: mensagens do agente com modo sombra e envio pelo despachar marcando o responsavel (origem e teto proprios)"`.

---

### Task 5: A rotina `agir`, as duas chaves e o timer

**Files:**
- Create: `agente_logistica/agir.py`
- Create: `infra/stokki-agente-agir.service`, `infra/stokki-agente-agir.timer`
- Modify: `chaves_sistema.py` (`_LINHAS`, `_DESCRICOES`)
- Modify: `test_chaves_sistema.py` (contagem do catálogo: +2), `MAPA_DO_SISTEMA.txt`
- Test: `agente_logistica/test_agir.py`

**Interfaces:**
- Consumes: `casos`, `cobranca`, `mensagens`, `consulta.ultima_apuracao`, `chaves_sistema.ligado`, `apurar._carregar_config` (mesmo loader), a URL do painel vem de `config["portal_cliente"]["chamados"]["url_painel"]`, com padrão `https://app.freshhub.com.br/painel` (o mesmo valor que `portal_cliente/chamados.url_painel` lê; `agir` não importa aquele módulo neste plano).
- Produces:

```python
CHAVE_CASOS = "agente_logistica.casos"
CHAVE_COBRANCA = "agente_logistica.cobranca_tratativas"
APURACAO_MAX = timedelta(minutes=30)

def rodar(conn, config: dict | None, agora: datetime | None = None) -> dict
    # {"desligada": bool, "apuracao_velha": bool, "casos_abertos": n, "casos_fechados": n,
    #  "cobrancas": [chave], "mensagens": {...de mensagens.entregar}, "erros": n}
def main(argv=None) -> None
```

Passos de `rodar`, cada um em `try/except` próprio (erro soma em `erros`, loga com `logger.exception` e segue):

1. Chave `agente_logistica.casos` desligada: devolve `{"desligada": True}` sem tocar no banco.
2. `consulta.ultima_apuracao` vazia ou mais velha que `APURACAO_MAX`: loga aviso, devolve `apuracao_velha`.
3. `casos.ligado_em` e `casos.sincronizar`.
4. Para cada `(chave, marco, dia)` de `cobranca.devidas(agora, feitas)` (`feitas` = chaves de `agente_cobrancas`): `selecionar` sobre `casos.abertos`; numa só transação, grava `agente_cobrancas`, cria a mensagem (`real` = chave da cobrança ligada) se houver pedido e escreve `COBRANCA` no diário de **cada** pedido da lista, inclusive os que ficaram no "e mais N". Lista vazia grava a cobrança com `qtd_pedidos = 0` e não cria mensagem.
5. `mensagens.entregar`.

Ajustes decididos na execução (28/12), por cima dos passos acima:

- **Marco só com apuração posterior à hora dele.** No passo 4, um marco só é cobrado se `ultima_apuracao >= datetime.combine(dia do marco, cobranca.HORAS_MARCO[marco])` (diária: `HORA_DIARIA`). Senão a rodada loga, põe a chave em `adiadas` e **não grava** `agente_cobrancas`: a janela de 2 horas dá novas tentativas. Sem isso, uma rodada logo depois da hora, com a foto de antes, gravava o marco com zero pedidos e a cobrança do dia sumia.
- **`sincronizar` que levanta pula o passo 4** naquela rodada (não consome marco com casos velhos); o passo 5 continua.
- **Chave da cobrança desligada corta o envio na hora:** antes do passo 5, `mensagens.cancelar_pendentes(conn, "cobrança no Tratativas desligada na tela Liberações", agora)`. Se isso falhar, a entrega da rodada é pulada.
- **Diário `COBRANCA` não afirma envio:** `Entrou na cobrança das 22h30 para a Logística` (sombra: acrescenta `(composta em sombra, sem envio)`); `dados = {"chave", "marco", "sombra"}`. O que houve com a mensagem é a situação dela em `agente_mensagens`.
- O retorno de `rodar` tem também `adiadas` e `casos_falharam`; `NOMES_DAS_TAREFAS["agente-agir"]` em `notificar_whatsapp.py` dá nome à unit no alerta de falha.

`main`: reconfigura `stdout` para UTF-8, `logging.basicConfig` igual ao da apuração, abre com `banco.conectar()`, loga uma linha de resumo; sai com código 1 só quando o passo 3 levantou (a unit falha e `stokki-alerta-falha` avisa).

Chaves no catálogo, grupo `_G_AVI`, as duas com padrão `False`:

| Rótulo | Caminho | Efeito externo |
|---|---|---|
| Agente de logística: casos e mensagens em sombra | `agente_logistica.casos` | `None` |
| Agente de logística: cobrança no grupo Tratativas | `agente_logistica.cobranca_tratativas` | `mensagem no grupo Tratativas marcando a Logística` |

Descrições em `_DESCRICOES`: a primeira diz que abre casos, escreve o diário e compõe as mensagens sem enviar; a segunda, que envia de verdade e depende também do WhatsApp ligado e do grupo Tratativas configurado.

Units: cópia das de `stokki-agente-apurar`, com `ExecStart=/opt/stokki-eventos/venv/bin/python -m agente_logistica.agir`, `OnFailure=stokki-alerta-falha@%n.service` e `OnCalendar=*-*-* *:14,29,44,59:00` (dois minutos depois da apuração, que roda em :12/:27/:42/:57).

- [ ] **Step 1: Testes que falham.** `test_agir.py` usa banco temporário, `agora` fixo e `config` em dict; o envio é sempre `mock.patch.object(mensagens.notificar_whatsapp, "despachar")`. Casos: `test_chave_desligada_nao_toca_no_banco`, `test_apuracao_velha_nao_abre_nem_cobra`, `test_sombra_compoe_e_nao_envia` (mensagem `SOMBRA`, `despachar` não chamado, cobrança gravada, diário `COBRANCA` no caso), `test_real_envia_marcando_a_logistica` (confere `grupo_id` e `mencoes`), `test_segunda_rodada_do_mesmo_marco_nao_repete`, `test_lista_vazia_registra_o_marco_sem_mensagem`, `test_pedido_alem_dos_oito_tambem_ganha_diario`, `test_gateway_fora_nao_derruba_a_rodada` (`despachar` levanta: `rodar` devolve normal, mensagem `FALHOU`), `test_erro_na_cobranca_nao_impede_a_entrega_das_outras`, `test_dia_de_ligar_so_cobra_sensiveis` (120 pedidos atrasados com `desde` anterior, 3 sensíveis: 3 casos e mensagem diária com 3), `test_caso_fechado_sai_da_cobranca_seguinte`, `test_apurar_nao_importa_agir` (o módulo `agente_logistica.apurar`, importado num subprocesso limpo, não carrega `agente_logistica.agir`, `agente_logistica.mensagens` nem `notificar_whatsapp` em `sys.modules`). Em `test_chaves_sistema.py`: ajustar a contagem e acrescentar `test_chaves_do_agente_nascem_desligadas`.
- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest agente_logistica.test_agir test_chaves_sistema -v`.
- [ ] **Step 3: Implementar** `agir.py`, as duas linhas do catálogo, as units e o mapa (seção do `agente_logistica/`, linha do timer em "xx:14/29/44/59", tabelas novas na seção de tabelas e as duas chaves).
- [ ] **Step 4: Rodar e ver passar.** `py -3.11 -m unittest agente_logistica.test_agir agente_logistica.test_casos agente_logistica.test_cobranca agente_logistica.test_mensagens agente_logistica.test_apurar test_chaves_sistema -v`, depois `py -3.11 -m unittest nucleo.test_acoplamento_vuupt -v` (comparar com o commit base: já tinha falha antiga, não pode ganhar falha nova) e `py -3.11 -m agente_logistica.agir` local (esperado: linha de log "desligada pela chave").
- [ ] **Step 5: Commit.** `git add agente_logistica/agir.py agente_logistica/test_agir.py infra/stokki-agente-agir.service infra/stokki-agente-agir.timer chaves_sistema.py test_chaves_sistema.py MAPA_DO_SISTEMA.txt`; `git commit -m "Agente de logistica: rotina agir (casos e cobranca por marco), duas chaves desligadas e timer proprio dois minutos depois da apuracao"`.

---

### Task 6: O que a equipe vê (depois de o Hugo escolher o layout)

**Files:**
- Modify: `agente_logistica/ficha.py` (`BLOCOS`, `_montar`, leitor novo `_casos`)
- Modify: `painel_agentes/entregas_na_data.py` (docstring das rotas, `BLOCOS_POR_TELA`, `ficha_da_tela`, `_dados_pedidos`, `_linha`, rota da aba, rota nova)
- Modify: `painel_agentes/templates/entregas_na_data.html`, `painel_agentes/templates/_ficha_agente.html`
- Modify: `MAPA_DO_SISTEMA.txt` (linha de `entregas_na_data.py`)
- Test: `agente_logistica/test_ficha.py`, `painel_agentes/test_entregas_na_data.py`

**Interfaces:**
- Consumes: `casos.do_pedido`, `casos.marcar_ciente`, `casos.ErroCaso`, `mensagens.listar`.
- Produces:
  - `ficha.montar(...)["casos"]`: lista de `casos.do_pedido` (vazia quando o bloco não é lido). Bloco `"casos"` em `ficha.BLOCOS` e nos blocos de `entregas_na_data` em `BLOCOS_POR_TELA`.
  - `ficha_da_tela(...)["casos"]` (cada caso com rótulo do trilho, como terminou, "ciente até" e o diário em frases) e `["pode_ciente"]` (`nivel in NIVEIS_DATA` e há caso aberto).
  - `_linha(...)["caso"]`: texto curto do estado, nesta ordem de preferência: `ciente até dd/mm`; `cobrado às HHhMM de dd/mm` (última linha `COBRANCA` do diário); `caso aberto`; vazio sem caso.
  - `GET /entregas-na-data?aba=mensagens`: lista de `mensagens.listar(conn)` com texto inteiro, hora, destino e situação em português ("Sombra: não enviada", "Enviada", "Não enviada: motivo", "Falhou: motivo").
  - `POST /api/entregas-na-data/casos/<int:caso_id>/ciente`, corpo `{"motivo": "...", "ate": "AAAA-MM-DD"}`, níveis `NIVEIS_DATA` (total, operador, logistica), com `exige_mesma_origem`. `ErroCaso` vira 400 com a mensagem.

- [ ] **Step 1: Testes que falham.** `test_ficha.py`: `test_bloco_casos_traz_os_casos_com_diario` e `test_sem_o_bloco_casos_nao_consulta`. `test_entregas_na_data.py`: `test_linha_mostra_o_estado_do_caso` (cobrado, ciente, sem caso), `test_aba_mensagens_lista_sombra_e_enviada` (o texto inteiro aparece escapado), `test_aba_mensagens_nao_mostra_numero_de_telefone` (o HTML não tem sequência de 10 ou mais dígitos mesmo com número no config do teste), `test_ficha_mostra_o_caso_e_o_diario`, `test_ciente_grava_e_some_o_botao_de_quem_nao_pode` (nível atendimento e leitura recebem 403 no POST e não veem o botão), `test_ciente_sem_motivo_devolve_400_com_a_mensagem`, `test_ciente_exige_mesma_origem`, `test_post_do_painel_nao_chama_o_despachar` (patch em `notificar_whatsapp.despachar`: não chamado em nenhuma rota desta tarefa).
- [ ] **Step 2: Rodar e ver falhar.** Da raiz: `py -3.11 -m unittest agente_logistica.test_ficha -v`. De `painel_agentes/`: `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_entregas_na_data -v`.
- [ ] **Step 3: Implementar** no layout que o Hugo escolheu na prévia. A aba nova entra no `<nav class="abas">` depois de "Clientes sensíveis". Em `_dados_pedidos`, os casos abertos e a última cobrança de cada um vêm em **uma** consulta para a página inteira, não uma por linha. Sem caminho absoluto no template: `url_for`.
- [ ] **Step 4: Rodar e ver passar.** Os dois comandos do Step 2, mais `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_acesso_telas -v` de dentro de `painel_agentes/`. Depois, subir o painel local em outra porta (`py -3.11 -c "import painel_agentes; painel_agentes.app.run(host='127.0.0.1', port=8099)"` de dentro de `painel_agentes/`) e abrir as três telas com o Playwright local, com tela cheia e com 390 px de largura.
- [ ] **Step 5: Commit.** `git add agente_logistica/ficha.py agente_logistica/test_ficha.py painel_agentes/entregas_na_data.py painel_agentes/test_entregas_na_data.py painel_agentes/templates/entregas_na_data.html painel_agentes/templates/_ficha_agente.html MAPA_DO_SISTEMA.txt`; `git commit -m "Entregas na data: estado do caso na linha, bloco Caso com diario e Ciente na ficha, aba Mensagens do agente (sombra e enviadas)"`.

---

### Task 7: Conferência final e o que fica para o Hugo ligar

**Files:**
- Modify: nenhum de produto. Atualiza a memória do projeto (`project_agente_logistica.md`).

- [ ] **Step 1: Suítes.** Da raiz: `py -3.11 -m unittest discover -s agente_logistica -p "test_*.py"` (esperado: tudo OK; eram 214 antes deste plano) e `py -3.11 -m unittest test_integracao_openwa_leitura test_notificar_whatsapp_agente test_notificar_whatsapp_espera test_chaves_sistema -v`. De `painel_agentes/`: `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_entregas_na_data test_acesso_telas -v`. `py -3.11 -m py_compile` em todo arquivo `.py` tocado.
- [ ] **Step 2: Revisão de segurança antes de qualquer deploy.** O plano não toca módulo exposto na internet (`portal_cliente/`, `nucleo/api_motorista.py`). Confirmar com `git diff --stat <base>..HEAD`; se algum entrou, rodar a skill `differential-review` antes.
- [ ] **Step 3: Escrever para o Hugo o que falta, sem executar nada disso.** São passos dele ou a pedido dele:
  1. Homologar o ramo (toca `painel_agentes/`): `py -3.11 .claude/scripts/vps_ops.py homolog subir agente-logistica-etapa2` depois do push.
  2. Deploy com `--units --timers stokki-agente-agir.timer --restart painel-agentes`.
  3. No config da VPS, a seção `assistente_whatsapp.tratativas` (`grupo_id`, `logistica`, `atendimento`) e, para o grupo de prova, `agente_logistica.tratativas_grupo_id`. Quem edita o config é o Hugo.
  4. Degrau 1: ligar `agente_logistica.casos` em `/liberacoes` e olhar a aba "Mensagens do agente" por alguns dias.
  5. Degrau 2: ligar `agente_logistica.cobranca_tratativas` com o grupo de prova; depois apagar `agente_logistica.tratativas_grupo_id` para valer o grupo de verdade. O portão da spec geral (6.10) vale aqui.
- [ ] **Step 4: Memória.** Atualizar `project_agente_logistica.md` e a linha do `MEMORY.md` com o estado (construído, sem push, chaves desligadas).

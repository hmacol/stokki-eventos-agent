# Agente de Logística, etapa 1 (Enxergar): plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** cada pedido aberto ganha uma data devida que não anda sozinha e uma situação (no prazo, em risco, atrasado, sem data) apurada a cada 15 minutos só pelo banco, visível na tela "Entregas na data" e na ficha do pedido, com marca de cliente sensível.

**Architecture:** pacote novo `agente_logistica/` na raiz. Regras puras (`data_devida.py`, `situacao.py`) sem banco nem rede; `fatos.py` lê o núcleo, o vigia e o retrato da Stokki; `apurar.py` é o job que grava. A tela é um módulo do painel com `registrar(app, ...)`. Nenhuma IA nesta etapa.

**Tech Stack:** Python 3.11, SQLite (`dados/dados.db`), Flask (painel), `unittest`, systemd (timer).

**Spec:** `docs/superpowers/specs/2026-12-25-agente-logistica-design.md` (seção 6). Ler antes de começar.

**Fora deste plano:** a seção 6.6 da spec (Perguntar ao agente, com IA) ganha plano próprio depois que esta parte estiver em uso. A spec permite adiar.

## Global Constraints

- Idioma: português em código, comentários, commits. Sem acento em comentário e log se o arquivo vizinho segue esse padrão.
- Python: sempre `py -3.11`. Testes: `py -3.11 -m unittest <modulo> -v`, da raiz do worktree. Testes do painel rodam de dentro de `painel_agentes/`. Nunca misturar os dois no mesmo comando.
- Suítes antigas: `CHAVES_SISTEMA_IGNORAR_TELA=1`.
- Nenhum arquivo de `agente_logistica/` importa `vuupt_client`, `rotas_client`, `otimizacao_client` nem `pipeline` (`nucleo/test_acoplamento_vuupt.py` cobra os três primeiros).
- Nenhuma chamada de rede. Nenhuma escrita fora das tabelas `agente_*` e `clientes_sensiveis*`. Nenhuma coluna nova em tabela existente.
- Conexão: `nucleo.banco.abrir(caminho)` (30 s). Commit por pedido; nenhuma transação aberta durante laço longo.
- O corte vem de `regras.corte_roteirizacao.obter_corte(db_path)`, nunca de número fixo.
- Chave do pedido: código base, por `nucleo.prontidao_stokki.codigos_base(codigo)` (tira `#`, `-R`, e separa código combinado).
- Não ler, editar nem exibir `config.yaml`. Não rodar nada na VPS que altere estado.
- **Commit:** a regra do projeto é commit só quando o Hugo pede. Os passos "Commit" abaixo são commits locais no ramo `agente-logistica` e só valem se o Hugo autorizar no início da execução. Sem autorização, pular os passos de commit e seguir. Push e deploy nunca, sem pedido. `git add` só dos arquivos da tarefa.
- `MAPA_DO_SISTEMA.txt` atualizado na Tarefa 12.
- Dois testes antigos podem já estar vermelhos (`painel_agentes/test_menu_fixadas.py`, `test_notificar_whatsapp.py`). Rodar os dois ANTES da Tarefa 1 e anotar o resultado no relatório. Não consertar o que já estava quebrado.

## Review Focus

1. **Retrato da Stokki velho ou vazio (fim de semana, pipeline parado).** Pedido não pode ser fechado nem virar "pronto" por sumir do retrato: fechamento só com evidência no núcleo. Teste na Tarefa 8.
2. **Data devida não pode andar.** Rodar a apuração duas vezes, com `agendamento_inicio` empurrado entre uma e outra, mantém `data_original` e `data_vigente`. Teste na Tarefa 7.
3. **Correção manual não pode ser desfeita pela rodada seguinte.** Depois de `corrigir`, a data do cliente antiga (inalterada) não sobrescreve a vigente. Teste na Tarefa 7.
4. **Código combinado e reentrega.** `"PS-1, PS-2"` gera duas linhas; `PS-1-R1` cai na linha de `PS-1` e não cria data nova. Teste na Tarefa 6.
5. **Documento com zero à esquerda perdido ou formatado.** `"01.234.567/0001-89"`, `"1234567000189"` e `"01234567000189"` casam o mesmo cliente sensível. Teste na Tarefa 5.

---

## Estrutura de arquivos

| Arquivo | Responsabilidade |
|---|---|
| `regras/data_entrega.py` (novo) | Composição "região + dias do cliente" (sai do `pipeline.py`) e `proximo_dia_de_rota`. |
| `agente_logistica/banco.py` | Esquema das 7 tabelas e `conectar`. |
| `agente_logistica/data_devida.py` | Regra pura da data devida. |
| `agente_logistica/situacao.py` | Regra pura da situação e dos marcos. |
| `agente_logistica/sensiveis.py` | Marca de cliente sensível e sugestões. |
| `agente_logistica/fatos.py` | Lê o banco e devolve um dict de fatos por pedido-base. |
| `agente_logistica/datas.py` | Grava a data devida, aplica eventos que mudam a vigente, correção manual. |
| `agente_logistica/apurar.py` | Job de 15 min. |
| `agente_logistica/consulta.py` | Leituras da tela: lista, contagem, indicador. |
| `agente_logistica/ficha.py` | Tudo sobre um pedido, num dict. |
| `painel_agentes/entregas_na_data.py` + `templates/entregas_na_data.html` | Tela. |
| `painel_agentes/templates/_ficha_agente.html` | Blocos novos da ficha em `/consulta/pedido/<codigo>`. |
| `infra/stokki-agente-apurar.{service,timer}` | Timer. |

Cada módulo de `agente_logistica/` tem `test_<modulo>.py` ao lado.

---

### Task 1: `regras/data_entrega.py`

Tira do `pipeline.py` a composição região + dias do cliente, para o módulo novo usar sem importar o pipeline (que carrega Stokki, Vuupt e Playwright).

**Files:**
- Create: `regras/data_entrega.py`, `regras/test_data_entrega.py`
- Modify: `pipeline.py:549-575` (definição vira import)

**Interfaces:**
- Produces:
  - `PRAZO_MAX_DESVIO_CLIENTE_DIAS = 14`
  - `ajustar_dia_fixo_e_dias_do_cliente(data: date, endereco: str, dias_cliente: list[int]) -> tuple[date, dict | None]` (corpo movido sem alteração)
  - `proximo_dia_de_rota(momento: datetime, endereco: str, dias_cliente: list[int], corte: time) -> date`

- [ ] **Step 1: Rodar os testes de base e anotar**

Run: `py -3.11 -m unittest test_pipeline_agendamento_automatico -v` e, de dentro de `painel_agentes/`, `py -3.11 -m unittest test_menu_fixadas -v`; da raiz, `py -3.11 -m unittest test_notificar_whatsapp -v`.
Expected: anotar quais passam hoje. É a linha de base de todo o plano.

- [ ] **Step 2: Escrever o teste que falha**

```python
# regras/test_data_entrega.py
SP = "Rua Augusta, 1000 - Consolação, São Paulo - SP, 01304-001"
CAMPINAS = "Av. Francisco Glicério, 100 - Centro, Campinas - SP, 13012-100"
BARUERI = "Alameda Rio Negro, 500 - Alphaville, Barueri - SP, 06454-000"
TODOS = list(range(7))
CORTE = time(13, 0)

def test_antes_do_corte_e_o_proximo_dia_util(self):
    self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), SP, TODOS, CORTE), date(2026, 11, 10))
def test_depois_do_corte_pula_um_dia(self):
    self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 14, 0), SP, TODOS, CORTE), date(2026, 11, 11))
def test_regiao_com_dia_fixo_vai_para_o_dia_de_visita(self):   # Campinas = quarta
    self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), CAMPINAS, TODOS, CORTE), date(2026, 11, 11))
def test_barueri_terca_ja_e_dia_de_visita(self):
    self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), BARUERI, TODOS, CORTE), date(2026, 11, 10))
def test_cliente_que_so_recebe_sexta(self):
    self.assertEqual(proximo_dia_de_rota(datetime(2026, 11, 9, 10, 0), SP, [4], CORTE), date(2026, 11, 13))
def test_pipeline_continua_expondo_a_funcao(self):
    import pipeline
    self.assertIs(pipeline.ajustar_dia_fixo_e_dias_do_cliente, data_entrega.ajustar_dia_fixo_e_dias_do_cliente)
```

- [ ] **Step 3: Rodar e ver falhar**

Run: `py -3.11 -m unittest regras.test_data_entrega -v`
Expected: FAIL (módulo não existe).

- [ ] **Step 4: Implementar**

Mover `PRAZO_MAX_DESVIO_CLIENTE_DIAS` e `ajustar_dia_fixo_e_dias_do_cliente` para `regras/data_entrega.py` sem mudar o corpo (o import de `regioes_dia_fixo` continua dentro da função). No `pipeline.py`, trocar a definição por `from regras.data_entrega import PRAZO_MAX_DESVIO_CLIENTE_DIAS, ajustar_dia_fixo_e_dias_do_cliente  # noqa: F401`. `proximo_dia_de_rota` = `regras.agendamento_automatico.data_automatica(momento, corte=corte)` passado por `ajustar_dia_fixo_e_dias_do_cliente`.

- [ ] **Step 5: Rodar e ver passar**

Run: `py -3.11 -m unittest regras.test_data_entrega test_pipeline_agendamento_automatico -v`
Expected: PASS, com o mesmo resultado do Step 1 para a suíte antiga.

- [ ] **Step 6: Commit** (se autorizado)

`git add regras/data_entrega.py regras/test_data_entrega.py pipeline.py` · `Regras: ajuste de regiao + dias do cliente sai do pipeline para regras/data_entrega (o agente de logistica usa sem importar o pipeline)`

---

### Task 2: `agente_logistica/banco.py`

**Files:**
- Create: `agente_logistica/__init__.py`, `agente_logistica/banco.py`, `agente_logistica/test_banco.py`

**Interfaces:**
- Produces: `DB_PATH`, `FMT = "%Y-%m-%d %H:%M:%S"`, `conectar(db_path: Path | None = None) -> sqlite3.Connection` (`nucleo.banco.abrir` + `row_factory = sqlite3.Row` + `garantir_esquema`), `garantir_esquema(conn) -> None`, `agora_txt(agora: datetime | None = None) -> str`.

Esquema (datas `AAAA-MM-DD`, carimbos em `FMT`):

```sql
CREATE TABLE IF NOT EXISTS agente_datas_devidas (
    codigo_base           TEXT PRIMARY KEY,
    data_original         TEXT,            -- nunca muda depois de preenchida; NULL = ainda sem data
    data_vigente          TEXT,
    fonte                 TEXT NOT NULL,   -- CLIENTE | PRIMEIRA_GRAVADA | PRAZO_3DU | RECALCULADA | SEM_DATA
    sem_data_motivo       TEXT,
    tipo_atendimento      TEXT,            -- GRANDE_SP | DIA_FIXO | REDESPACHO | RETIRADA | SEM_ENDERECO
    explicacao            TEXT,
    teto_estourado        INTEGER NOT NULL DEFAULT 0,
    entrada_em            TEXT,
    entrada_fonte         TEXT,            -- NUCLEO | RETRATO_STOKKI
    retroativa            INTEGER NOT NULL DEFAULT 0,
    -- estado para detectar eventos sem repetir (Tarefa 7)
    data_cliente_vista    TEXT,
    insucesso_visto_em    TEXT,
    em_espera_desde       TEXT,
    pausado               INTEGER NOT NULL DEFAULT 0,
    alteracao_endereco_id INTEGER,
    criado_em             TEXT NOT NULL,
    atualizado_em         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agente_datas_historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_base TEXT NOT NULL,
    de TEXT, para TEXT,
    motivo TEXT NOT NULL,   -- CLIENTE_INFORMOU | CORRECAO_MANUAL | REENTREGA | LIBERADO_ESPERA | RETOMADA_PAUSA | ENDERECO_ALTERADO
    causa TEXT,             -- CLIENTE | OPERACAO | DESTINATARIO | NULL (nao classificada)
    por TEXT, observacao TEXT, em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agente_datas_hist ON agente_datas_historico(codigo_base);
CREATE TABLE IF NOT EXISTS agente_situacoes (
    codigo_base TEXT PRIMARY KEY, codigo_ativo TEXT,
    situacao TEXT NOT NULL,           -- NO_PRAZO | EM_RISCO | ATRASADO | SEM_DATA
    marco INTEGER, motivo TEXT, falta TEXT, falta_ate TEXT,
    data_vigente TEXT, planejado_para TEXT, sensivel INTEGER NOT NULL DEFAULT 0,
    embarcador_nome TEXT, embarcador_doc TEXT, destinatario_nome TEXT, destinatario_doc TEXT,
    regiao TEXT, status_stokki TEXT, vigia_estado TEXT,
    desde TEXT NOT NULL, atualizado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agente_situacoes ON agente_situacoes(situacao, data_vigente);
CREATE TABLE IF NOT EXISTS agente_situacoes_historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT, codigo_base TEXT NOT NULL,
    situacao TEXT NOT NULL, marco INTEGER, motivo TEXT, desde TEXT NOT NULL, ate TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agente_sit_hist ON agente_situacoes_historico(codigo_base);
CREATE TABLE IF NOT EXISTS agente_desfechos (
    codigo_base TEXT PRIMARY KEY, desfecho TEXT NOT NULL,   -- ENTREGUE | CANCELADO | RETIRADO | SEM_REGISTRO
    data_original TEXT, data_vigente TEXT, entregue_em TEXT,
    na_data_original INTEGER, na_data_vigente INTEGER,
    retroativa INTEGER NOT NULL DEFAULT 0, fechado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clientes_sensiveis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL CHECK(tipo IN ('EMBARCADOR','DESTINATARIO')),
    documento TEXT NOT NULL,          -- so digitos, sem zeros a esquerda
    nome TEXT, motivo TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1,
    marcado_por TEXT NOT NULL, marcado_em TEXT NOT NULL, desmarcado_por TEXT, desmarcado_em TEXT,
    UNIQUE(tipo, documento)
);
CREATE TABLE IF NOT EXISTS clientes_sensiveis_sugestoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, tipo TEXT NOT NULL, documento TEXT NOT NULL, nome TEXT,
    sinal TEXT NOT NULL,              -- SEGUNDA_TENTATIVA | CHAMADO | JANELA
    codigo TEXT, status TEXT NOT NULL DEFAULT 'PENDENTE',   -- PENDENTE | ACEITA | DISPENSADA
    criado_em TEXT NOT NULL, decidido_por TEXT, decidido_em TEXT,
    UNIQUE(tipo, documento, sinal)
);
```

- [ ] **Step 1: Conferir os nomes na VPS (só leitura)**

Com a skill `vps`, consultar `sqlite_master` do banco de produção por tabelas `agente_%` e `clientes_sensiveis%`.
Expected: nenhuma. Se existir, parar e avisar o Hugo.

- [ ] **Step 2: Teste que falha**

```python
def test_esquema_e_idempotente(self):
    conn = banco.conectar(self.db); banco.garantir_esquema(conn)
    nomes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    self.assertLessEqual({"agente_datas_devidas", "agente_datas_historico", "agente_situacoes",
                          "agente_situacoes_historico", "agente_desfechos", "clientes_sensiveis",
                          "clientes_sensiveis_sugestoes"}, nomes)
def test_conexao_devolve_linhas_por_nome(self):
    self.assertIs(banco.conectar(self.db).row_factory, sqlite3.Row)
```

- [ ] **Step 3: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_banco -v` → FAIL (módulo não existe)
- [ ] **Step 4: Implementar** `banco.py` com o esquema acima.
- [ ] **Step 5: Ver passar** · mesmo comando → PASS
- [ ] **Step 6: Commit** (se autorizado) · `Agente de logistica: tabelas de data devida, situacao, desfecho e cliente sensivel`

---

### Task 3: `agente_logistica/data_devida.py` (regra pura)

**Files:**
- Create: `agente_logistica/data_devida.py`, `agente_logistica/test_data_devida.py`

**Interfaces:**
- Consumes: `regras.data_entrega.proximo_dia_de_rota`, `regras.feriados.somar_dias_uteis(d: date, dias: int) -> date`, `roteirizacao.regioes_dia_fixo.regra_dia_fixo_do_servico({"address": ...}) -> dict | None`.
- Produces:

```python
RETIRADA, AGUARDANDO_DATA_CLIENTE, AREA_NAO_ATENDIDA = "RETIRADA", "AGUARDANDO_DATA_CLIENTE", "AREA_NAO_ATENDIDA"
AGUARDANDO_TRANSPORTADORA, DEDICADO_SEM_DATA, SEM_CADASTRO_NUCLEO = "AGUARDANDO_TRANSPORTADORA", "DEDICADO_SEM_DATA", "SEM_CADASTRO_NUCLEO"
ROTULOS_SEM_DATA: dict[str, str]     # motivo -> frase para a tela

@dataclass(frozen=True)
class Pedido:
    entrada_em: datetime
    endereco: str
    dias_cliente: list[int]
    corte: time
    data_cliente: date | None = None
    primeira_gravada: date | None = None
    sem_data_motivo: str | None = None
    redespacho: bool = False

@dataclass(frozen=True)
class DataDevida:
    data: date | None
    fonte: str                 # CLIENTE | PRIMEIRA_GRAVADA | PRAZO_3DU | RECALCULADA | SEM_DATA
    tipo_atendimento: str      # GRANDE_SP | DIA_FIXO | REDESPACHO | RETIRADA | SEM_ENDERECO
    explicacao: str            # frase em portugues para a ficha
    teto_estourado: bool = False
    sem_data_motivo: str | None = None

def calcular(p: Pedido) -> DataDevida
```

Ordem da regra (spec 6.1):
1. `sem_data_motivo == RETIRADA` → sem data, mesmo com data marcada.
2. `data_cliente` → ela, fonte CLIENTE.
3. Qualquer outro `sem_data_motivo` → sem data.
4. Endereço com regra de dia fixo → `primeira_gravada` (fonte PRIMEIRA_GRAVADA) ou, sem ela, `proximo_dia_de_rota(entrada_em, ...)` (fonte RECALCULADA). Tipo DIA_FIXO, ou REDESPACHO se `p.redespacho`.
5. Sem regra (Grande SP) → `prazo = somar_dias_uteis(entrada_em.date(), 3)`; `candidata = primeira_gravada or proximo_dia_de_rota(...)`. Se `candidata > prazo`: vale a candidata, `teto_estourado=True`, fonte PRIMEIRA_GRAVADA ou RECALCULADA. Senão vale o prazo, fonte PRAZO_3DU.
6. Endereço vazio sem motivo → sem data, motivo SEM_CADASTRO_NUCLEO, tipo SEM_ENDERECO.

- [ ] **Step 1: Teste que falha** (endereços e corte da Tarefa 1)

```python
def _p(self, **k):
    base = dict(entrada_em=datetime(2026, 11, 9, 10, 0), endereco=SP, dias_cliente=TODOS, corte=CORTE)
    return Pedido(**{**base, **k})

def test_grande_sp_e_o_terceiro_dia_util(self):
    r = calcular(self._p()); self.assertEqual((r.data, r.fonte, r.tipo_atendimento), (date(2026, 11, 12), "PRAZO_3DU", "GRANDE_SP"))
def test_grande_sp_ignora_primeira_gravada_anterior_ao_prazo(self):
    self.assertEqual(calcular(self._p(primeira_gravada=date(2026, 11, 10))).data, date(2026, 11, 12))
def test_primeira_gravada_depois_do_prazo_vale_e_marca_teto(self):
    r = calcular(self._p(primeira_gravada=date(2026, 11, 16)))
    self.assertEqual((r.data, r.fonte, r.teto_estourado), (date(2026, 11, 16), "PRIMEIRA_GRAVADA", True))
def test_cliente_que_so_recebe_sexta_estoura_o_teto(self):
    r = calcular(self._p(dias_cliente=[4])); self.assertEqual((r.data, r.fonte, r.teto_estourado), (date(2026, 11, 13), "RECALCULADA", True))
def test_feriado_nao_conta_no_prazo(self):     # 20/11/2026 = Consciencia Negra
    self.assertEqual(calcular(self._p(entrada_em=datetime(2026, 11, 18, 9, 0))).data, date(2026, 11, 24))
def test_data_do_cliente_vence_tudo(self):
    r = calcular(self._p(data_cliente=date(2026, 11, 20), primeira_gravada=date(2026, 11, 10)))
    self.assertEqual((r.data, r.fonte), (date(2026, 11, 20), "CLIENTE"))
def test_dia_fixo_usa_a_primeira_gravada(self):
    r = calcular(self._p(endereco=CAMPINAS, primeira_gravada=date(2026, 11, 11)))
    self.assertEqual((r.data, r.fonte, r.tipo_atendimento), (date(2026, 11, 11), "PRIMEIRA_GRAVADA", "DIA_FIXO"))
def test_dia_fixo_sem_gravada_recalcula(self):
    r = calcular(self._p(endereco=CAMPINAS)); self.assertEqual((r.data, r.fonte), (date(2026, 11, 11), "RECALCULADA"))
def test_redespacho_e_so_o_rotulo(self):
    self.assertEqual(calcular(self._p(endereco=CAMPINAS, redespacho=True)).tipo_atendimento, "REDESPACHO")
def test_retirada_nunca_tem_data(self):
    r = calcular(self._p(sem_data_motivo=RETIRADA, data_cliente=date(2026, 11, 20)))
    self.assertEqual((r.data, r.fonte, r.sem_data_motivo), (None, "SEM_DATA", RETIRADA))
def test_aguardando_data_do_cliente_sem_data(self):
    self.assertIsNone(calcular(self._p(sem_data_motivo=AGUARDANDO_DATA_CLIENTE)).data)
def test_cliente_informou_a_data_deixa_de_estar_sem_data(self):
    self.assertEqual(calcular(self._p(sem_data_motivo=AGUARDANDO_DATA_CLIENTE, data_cliente=date(2026, 11, 17))).data, date(2026, 11, 17))
def test_sem_endereco_fica_sem_data(self):
    r = calcular(self._p(endereco="")); self.assertEqual((r.data, r.sem_data_motivo), (None, SEM_CADASTRO_NUCLEO))
def test_explicacao_nunca_vem_vazia(self):
    self.assertTrue(calcular(self._p()).explicacao)
```

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_data_devida -v` → FAIL
- [ ] **Step 3: Implementar** `calcular` na ordem acima. A `explicacao` cita a regra e a data de entrada, por exemplo `"3º dia útil depois da entrada (09/11)"`.
- [ ] **Step 4: Ver passar** · mesmo comando → PASS
- [ ] **Step 5: Commit** (se autorizado) · `Agente de logistica: regra pura da data devida (cliente, dia fixo, 3o dia util, sem data)`

---

### Task 4: `agente_logistica/situacao.py` (regra pura)

**Files:**
- Create: `agente_logistica/situacao.py`, `agente_logistica/test_situacao.py`

**Interfaces:**
- Consumes: `regras.feriados.dia_util_anterior(d) -> date`.
- Produces:

```python
NO_PRAZO, EM_RISCO, ATRASADO, SEM_DATA = "NO_PRAZO", "EM_RISCO", "ATRASADO", "SEM_DATA"
HORA_MARCO_STOKKI = time(16, 0)      # marco 1: dia util anterior a D
HORA_MARCO_PLANEJADO = time(22, 30)  # marco 2: vespera (dia corrido) de D
HORA_MARCO_ROTA = time(5, 30)        # marco 3: D (igual a vigia.regras.HORA_LIMITE_ROTA)
HORA_MARCO_INICIO = time(10, 0)      # marco 4: D

@dataclass(frozen=True)
class Fatos:
    data_vigente: date | None
    sem_data_rotulo: str | None = None
    em_espera: bool = False
    planejado_para: date | None = None       # menor data entre rascunho ativo e rota viva
    rota_enviada: bool = False
    rota_tem_motorista: bool = False
    rota_iniciada: bool = False
    insucesso_em: datetime | None = None
    insucesso_motivo: str | None = None
    vigia_vencido: bool = False
    vigia_motivo: str | None = None

@dataclass(frozen=True)
class Situacao:
    nivel: str
    marco: int | None
    motivo: str
    falta: str | None
    falta_ate: datetime | None

def classificar(f: Fatos, agora: datetime) -> Situacao
```

Ordem (primeira que casar; D = `data_vigente`):
1. `data_vigente is None` → SEM_DATA, motivo = `sem_data_rotulo`.
2. `agora.date() > D` → ATRASADO, motivo `"data devida DD/MM passou sem entrega"`.
3. `planejado_para > D` → ATRASADO, motivo `"planejado para DD/MM, depois da data devida"`.
4. Marco 1: `em_espera` e `agora >= (dia_util_anterior(D), 16:00)` → EM_RISCO.
5. Marco 2: `planejado_para is None` e `agora >= (D - 1 dia, 22:30)` → EM_RISCO, motivo `"sem rota para DD/MM"`.
6. Marco 3: `agora >= (D, 05:30)` e não (`rota_enviada` e `rota_tem_motorista`) → EM_RISCO.
7. Marco 4: `agora >= (D, 10:00)` e não `rota_iniciada` → EM_RISCO.
8. Marco 5: `insucesso_em` com data igual a D → EM_RISCO, motivo com `insucesso_motivo`.
9. `vigia_vencido` → EM_RISCO, `marco=None`, motivo = `vigia_motivo`.
10. Senão NO_PRAZO, com `falta`/`falta_ate` = o próximo marco ainda não cumprido (ex.: `"entrar em rascunho ou rota"`, até véspera 22:30).

Em EM_RISCO, `falta` diz o que resolve o marco e `falta_ate` é o prazo do marco seguinte.

- [ ] **Step 1: Teste que falha** (D = quinta 12/11/2026)

```python
D = date(2026, 11, 12)
def _f(self, **k): return Fatos(**{**dict(data_vigente=D), **k})
def _c(self, f, *quando): return classificar(f, datetime(*quando))

def test_sem_data(self):
    s = self._c(self._f(data_vigente=None, sem_data_rotulo="retirada no galpão"), 2026, 11, 10, 9, 0)
    self.assertEqual((s.nivel, s.motivo), (SEM_DATA, "retirada no galpão"))
def test_dia_seguinte_sem_entrega_e_atrasado(self):
    self.assertEqual(self._c(self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True), 2026, 11, 13, 0, 1).nivel, ATRASADO)
def test_planejado_para_depois_e_atrasado_na_hora(self):
    s = self._c(self._f(planejado_para=date(2026, 11, 13)), 2026, 11, 10, 9, 0)
    self.assertEqual(s.nivel, ATRASADO); self.assertIn("13/11", s.motivo)
def test_em_espera_antes_das_16h_da_vespera_ainda_no_prazo(self):
    self.assertEqual(self._c(self._f(em_espera=True, planejado_para=D), 2026, 11, 11, 15, 59).nivel, NO_PRAZO)
def test_em_espera_as_16h_da_vespera_e_risco_marco_1(self):
    s = self._c(self._f(em_espera=True, planejado_para=D), 2026, 11, 11, 16, 0); self.assertEqual((s.nivel, s.marco), (EM_RISCO, 1))
def test_marco_1_usa_o_dia_util_anterior(self):      # D = segunda 23/11; sexta 20/11 e feriado
    f = Fatos(data_vigente=date(2026, 11, 23), em_espera=True, planejado_para=date(2026, 11, 23))
    self.assertEqual(classificar(f, datetime(2026, 11, 19, 16, 0)).marco, 1)
    self.assertEqual(classificar(f, datetime(2026, 11, 19, 15, 0)).nivel, NO_PRAZO)
def test_sem_rota_as_22h30_da_vespera_e_risco_marco_2(self):
    self.assertEqual(self._c(self._f(), 2026, 11, 11, 22, 29).nivel, NO_PRAZO)
    self.assertEqual(self._c(self._f(), 2026, 11, 11, 22, 30).marco, 2)
def test_rascunho_nao_enviado_as_5h30_e_marco_3(self):
    self.assertEqual(self._c(self._f(planejado_para=D), 2026, 11, 12, 5, 30).marco, 3)
def test_rota_enviada_sem_motorista_e_marco_3(self):
    self.assertEqual(self._c(self._f(planejado_para=D, rota_enviada=True), 2026, 11, 12, 6, 0).marco, 3)
def test_rota_nao_iniciada_as_10h_e_marco_4(self):
    self.assertEqual(self._c(self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True), 2026, 11, 12, 10, 0).marco, 4)
def test_insucesso_no_dia_e_marco_5(self):
    f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True,
                insucesso_em=datetime(2026, 11, 12, 11, 0), insucesso_motivo="cliente fechado")
    s = self._c(f, 2026, 11, 12, 11, 5); self.assertEqual((s.nivel, s.marco), (EM_RISCO, 5)); self.assertIn("cliente fechado", s.motivo)
def test_vigia_vencido_sem_marco_perdido_e_risco(self):
    s = self._c(self._f(planejado_para=D, vigia_vencido=True, vigia_motivo="rascunho com erro"), 2026, 11, 10, 9, 0)
    self.assertEqual((s.nivel, s.marco, s.motivo), (EM_RISCO, None, "rascunho com erro"))
def test_no_prazo_diz_o_que_falta_e_ate_quando(self):
    s = self._c(self._f(), 2026, 11, 10, 9, 0)
    self.assertEqual((s.nivel, s.falta_ate), (NO_PRAZO, datetime(2026, 11, 11, 22, 30))); self.assertTrue(s.falta)
def test_tudo_cumprido_no_dia_segue_no_prazo(self):
    f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True)
    self.assertEqual(self._c(f, 2026, 11, 12, 15, 0).nivel, NO_PRAZO)
```

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_situacao -v` → FAIL
- [ ] **Step 3: Implementar** `classificar` na ordem acima.
- [ ] **Step 4: Ver passar** · mesmo comando → PASS
- [ ] **Step 5: Commit** (se autorizado) · `Agente de logistica: regra pura da situacao (marcos de risco ate a data devida)`

---

### Task 5: `agente_logistica/sensiveis.py`

**Files:**
- Create: `agente_logistica/sensiveis.py`, `agente_logistica/test_sensiveis.py`

**Interfaces:**
- Consumes: `banco.conectar`, `banco.agora_txt`.
- Produces:

```python
EMBARCADOR, DESTINATARIO = "EMBARCADOR", "DESTINATARIO"
SINAIS = ("SEGUNDA_TENTATIVA", "CHAMADO", "JANELA")
class ErroSensivel(ValueError): ...

def chave_documento(doc) -> str                    # so digitos, sem zeros a esquerda; "" se vazio
def marcar(conn, tipo: str, documento, nome: str, motivo: str, por: str) -> int      # id; reativa se ja existia
def desmarcar(conn, id_: int, por: str) -> None
def listar(conn, so_ativos: bool = True) -> list[dict]
def ativos(conn) -> set[tuple[str, str]]           # {(tipo, chave_documento)}
def eh_sensivel(ativos_: set, destinatario_doc, embarcador_doc) -> bool
def sugerir(conn, tipo: str, documento, nome: str, sinal: str, codigo: str) -> bool  # True se criou
def listar_sugestoes(conn) -> list[dict]           # so PENDENTE
def decidir_sugestao(conn, id_: int, aceitar: bool, por: str, motivo: str = "") -> None
```

Regras: `marcar` exige `motivo` não vazio e documento com dígitos (senão `ErroSensivel`). `sugerir` não cria se já há marca ativa do mesmo cliente, nem se já existe sugestão do mesmo (tipo, documento, sinal) em qualquer status (dispensada não volta). `decidir_sugestao(aceitar=True)` chama `marcar` com `motivo` informado ou, vazio, o rótulo do sinal.

- [ ] **Step 1: Teste que falha**

```python
def test_documento_casa_com_e_sem_zero_e_formatado(self):
    self.assertEqual(chave_documento("01.234.567/0001-89"), chave_documento("1234567000189"))
    self.assertEqual(chave_documento("01234567000189"), "1234567000189")
def test_marcar_e_reconhecer(self):
    marcar(self.conn, DESTINATARIO, "01.234.567/0001-89", "Mercado X", "reclamou de atraso", "hugo")
    self.assertTrue(eh_sensivel(ativos(self.conn), "1234567000189", None))
    self.assertFalse(eh_sensivel(ativos(self.conn), "99999999000199", "1234567000189"))   # tipo importa
def test_marca_de_embarcador(self):
    marcar(self.conn, EMBARCADOR, "11222333000144", "Emb A", "contrato novo", "hugo")
    self.assertTrue(eh_sensivel(ativos(self.conn), "000", "11.222.333/0001-44"))
def test_motivo_obrigatorio(self):
    with self.assertRaises(ErroSensivel): marcar(self.conn, DESTINATARIO, "123", "X", "  ", "hugo")
def test_desmarcar_guarda_quem_e_some_dos_ativos(self):
    i = marcar(self.conn, DESTINATARIO, "123", "X", "m", "hugo"); desmarcar(self.conn, i, "quecia")
    self.assertEqual(ativos(self.conn), set())
    self.assertEqual(listar(self.conn, so_ativos=False)[0]["desmarcado_por"], "quecia")
def test_remarcar_reativa_a_mesma_linha(self):
    i = marcar(self.conn, DESTINATARIO, "123", "X", "m", "hugo"); desmarcar(self.conn, i, "hugo")
    self.assertEqual(marcar(self.conn, DESTINATARIO, "123", "X", "voltou", "hugo"), i)
def test_sugestao_uma_por_cliente_e_sinal(self):
    self.assertTrue(sugerir(self.conn, DESTINATARIO, "123", "X", "SEGUNDA_TENTATIVA", "PS-1"))
    self.assertFalse(sugerir(self.conn, DESTINATARIO, "0123", "X", "SEGUNDA_TENTATIVA", "PS-2"))
def test_dispensada_nao_volta(self):
    sugerir(self.conn, DESTINATARIO, "123", "X", "JANELA", "PS-1")
    decidir_sugestao(self.conn, listar_sugestoes(self.conn)[0]["id"], False, "hugo")
    self.assertFalse(sugerir(self.conn, DESTINATARIO, "123", "X", "JANELA", "PS-9"))
def test_aceitar_marca_o_cliente(self):
    sugerir(self.conn, EMBARCADOR, "555", "Emb", "CHAMADO", "PS-1")
    decidir_sugestao(self.conn, listar_sugestoes(self.conn)[0]["id"], True, "hugo")
    self.assertIn((EMBARCADOR, "555"), ativos(self.conn))
def test_cliente_ja_marcado_nao_ganha_sugestao(self):
    marcar(self.conn, DESTINATARIO, "123", "X", "m", "hugo")
    self.assertFalse(sugerir(self.conn, DESTINATARIO, "123", "X", "JANELA", "PS-1"))
```

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_sensiveis -v` → FAIL
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Ver passar** → PASS
- [ ] **Step 5: Commit** (se autorizado) · `Agente de logistica: marca de cliente sensivel e sugestoes`

---

### Task 6: `agente_logistica/fatos.py`

Lê o banco e devolve um dict por pedido-base. É a única parte que conhece as tabelas dos outros módulos.

**Files:**
- Create: `agente_logistica/fatos.py`, `agente_logistica/test_fatos.py`

**Interfaces:**
- Consumes: `vigia.vigiar.coletar_fatos(conn, hoje) -> list[dict]`, `vigia.banco.ultima_listagem_completa(conn) -> str | None`, `vigia.vigiar.HORAS_RETRATO_VALIDO`, `nucleo.prontidao_stokki.{codigos_base, STATUS_STOKKI_BARRA_ROTA, EMBARCADORES_ESPERA_NAO_BARRA}`, `regras.complexidade_entrega.{carregar_ajustes_manuais, dias_efetivos}`, `regras.transportadoras.CatalogoTransportadoras.carregar_do_banco(db_path).resolver_por_endereco(endereco)`, `roteirizacao.registro_dia_fixo.data_nao_e_do_cliente(conn, {"id": sid, "code": codigo}, data) -> bool`.
- Produces:

```python
def retrato_ok(conn, agora: datetime) -> bool      # ultima listagem completa ha menos de HORAS_RETRATO_VALIDO
def coletar(conn, agora: datetime, *, ajustes_cliente: dict | None = None, catalogo=None) -> list[dict]
```

`ajustes_cliente` e `catalogo` são injetáveis para teste; `None` carrega os reais (falha ao carregar o catálogo vira "sem redespacho" com log, não derruba a rodada).

Chaves de cada dict:

| Chave | Tipo | De onde |
|---|---|---|
| `codigo_base`, `codigo_ativo`, `codigos` | str, str, list[str] | fatos do vigia agrupados por `codigos_base(f["codigo"])`; ativo = o de `_criado` mais recente |
| `tentativa` | int | número depois de `-R` no `codigo_ativo`, 0 se não há |
| `service_id`, `status_nucleo` | int/None, str/None | fato do vigia |
| `embarcador_nome`, `embarcador_doc`, `destinatario_nome`, `destinatario_doc`, `endereco` | str | `nucleo_pedidos` do `codigo_ativo` (`remetente_nome`, `remetente_codigo`, `destinatario_nome`, `destinatario_codigo`, `endereco`); só retrato: `vigia_stokki_abertos.embarcador`, resto vazio |
| `entrada_em`, `entrada_fonte` | datetime, str | menor `COALESCE(criado_em_provedor, criado_em)` entre as linhas do núcleo da base (NUCLEO) e `vigia_stokki_abertos.primeira_vez_em` (RETRATO_STOKKI) |
| `data_cliente`, `hora_marcada_cliente` | date/None, bool | (a) `agendamentos_pedido` RESPONDIDO de algum código da base (`data_agendada` DD/MM/AAAA; hora = `horario_inicio_agendado` não vazio); senão (b) data de `agendamento_inicio` do ativo, se `data_nao_e_do_cliente(...)` for False; (c) pedido dedicado: a data de `agendamento_inicio`, qualquer que seja a origem |
| `primeira_gravada` | date/None | linha de menor `gravado_em` em `agendamentos_origem` com `codigo` em `codigos` + base e `origem IN ('AUTOMATICO','DIA_FIXO')` |
| `sem_data_motivo` | str/None | nesta ordem: estado do vigia `AGUARDANDO_RETIRADA` → RETIRADA; sem linha no núcleo → AGUARDANDO_TRANSPORTADORA se `acao_pipeline` contém `redespacho` ou `transportadora`, senão SEM_CADASTRO_NUCLEO; em `pedidos_area_notificada` (por `service_id` ou `codigo`) → AREA_NAO_ATENDIDA; em `pedidos_dedicados` (`removido_em IS NULL`) sem `agendamento_inicio` → DEDICADO_SEM_DATA; `agendamentos_pedido` PENDENTE → AGUARDANDO_DATA_CLIENTE |
| `redespacho` | bool | `catalogo.resolver_por_endereco(endereco) is not None` |
| `dias_cliente` | list[int] | `dias_efetivos(destinatario_doc, ajustes_cliente)` |
| `status_stokki` | str/None | `vigia_stokki_abertos.status_stokki` da base (cru) |
| `em_espera` | bool | status em `STATUS_STOKKI_BARRA_ROTA` e embarcador fora de `EMBARCADORES_ESPERA_NAO_BARRA` |
| `stokki_desconhecida` | bool | base fora de `vigia_stokki_abertos` |
| `planejado_para` | date/None | menor entre `rascunho_data` do fato e `data_rota` da rota viva |
| `rota_enviada`, `rota_tem_motorista`, `rota_iniciada` | bool | `nucleo_paradas p JOIN nucleo_rotas r` com `p.codigo` em `codigos`, `r.status != 'CANCELADA'`, rota de maior `data_rota`: existe; `agent_id` ou `motorista_nome` preenchido; `iniciada_em` preenchido |
| `insucesso_em`, `insucesso_motivo` | datetime/None, str/None | parada mais recente da base com `situacao = 'INSUCESSO'` (`completed_at`, `motivo_texto`) |
| `vigia_estado`, `vigia_vencido`, `vigia_motivo` | str/None, bool, str/None | `vigia_pedidos` do `codigo_ativo` |
| `pausado`, `retomado_em` | bool, datetime/None | `pedidos_pausados_cliente`: linha aberta (`retomado_em IS NULL`); senão o `retomado_em` mais recente |
| `alteracao_endereco_id`, `alteracao_endereco_em` | int/None, datetime/None | maior `id` em `alteracoes_entrega_portal` com `codigo_base` igual e `status = 'APLICADA'` |
| `chamado_cnpj` | str/None | `portal_chamados` com `tipo = 'CLIENTE'`, `status != 'RESOLVIDO'` e `pedido_ref` cujo `codigos_base` contém a base → `cnpj_embarcador` |

Tabela que não existe no banco conta como vazia (mesmo critério de `vigia.vigiar._consultar`); qualquer outro erro sobe.

- [ ] **Step 1: Teste que falha**

Montar o banco como `vigia/test_vigiar.py` faz (o `ESQUEMA` de lá + `nucleo.banco.garantir_esquema` não servem juntos: usar `nucleo.banco.conectar(db)` + `vigia.banco.garantir_esquema` + `roteirizacao.registro_dia_fixo.conectar(db)` e criar à mão só as tabelas pequenas que faltarem). Testes:

```python
def test_reentrega_cai_na_linha_do_original(self):
    # nucleo_pedidos: PS-1 (INSUCESSO) e PS-1-R1 (ABERTO, criado depois); ambos abertos na Stokki
    f = self._por_base()["PS-1"]
    self.assertEqual((f["codigo_ativo"], f["tentativa"]), ("PS-1-R1", 1)); self.assertNotIn("PS-1-R1", self._por_base())
def test_codigo_combinado_vira_duas_linhas(self):   # nucleo_pedidos.codigo = "PS-2, PS-3"
    self.assertLessEqual({"PS-2", "PS-3"}, set(self._por_base()))
def test_data_empurrada_pelo_sistema_nao_e_do_cliente(self):
    # agendamento_inicio 2026-11-12 com linha AUTOMATICO nessa data; primeira linha AUTOMATICO em 2026-11-10
    f = self._por_base()["PS-4"]; self.assertEqual((f["data_cliente"], f["primeira_gravada"]), (None, date(2026, 11, 10)))
def test_data_sem_linha_de_origem_e_do_cliente(self):
    self.assertEqual(self._por_base()["PS-5"]["data_cliente"], date(2026, 11, 20))
def test_agendamento_respondido_com_hora(self):     # data_agendada "20/11/2026", horario_inicio_agendado "08:00"
    f = self._por_base()["PS-6"]; self.assertEqual((f["data_cliente"], f["hora_marcada_cliente"]), (date(2026, 11, 20), True))
def test_so_no_retrato_da_stokki(self):             # sem nucleo_pedidos; ultima_acao "aguardando_redespacho"
    f = self._por_base()["PS-7"]; self.assertEqual((f["sem_data_motivo"], f["entrada_fonte"], f["endereco"]), ("AGUARDANDO_TRANSPORTADORA", "RETRATO_STOKKI", ""))
def test_em_espera_respeita_a_excecao_do_embarcador(self):
    self.assertTrue(self._por_base()["PS-8"]["em_espera"])      # On hold, embarcador comum
    self.assertFalse(self._por_base()["PS-9"]["em_espera"])     # On hold, "PADRAO PURO LTDA"
def test_ausente_do_retrato_e_desconhecida_e_nao_pronta(self):
    f = self._por_base()["PS-10"]; self.assertEqual((f["stokki_desconhecida"], f["em_espera"]), (True, False))
def test_rota_viva_com_motorista_e_iniciada(self):
    f = self._por_base()["PS-11"]
    self.assertEqual((f["planejado_para"], f["rota_enviada"], f["rota_tem_motorista"], f["rota_iniciada"]), (date(2026, 11, 12), True, True, True))
def test_rota_cancelada_nao_conta(self):
    self.assertFalse(self._por_base()["PS-12"]["rota_enviada"])
def test_tabela_ausente_nao_derruba(self):          # banco sem pedidos_pausados_cliente nem alteracoes_entrega_portal
    self.assertFalse(self._por_base()["PS-5"]["pausado"])
def test_retrato_velho(self):
    self.assertFalse(fatos.retrato_ok(self.conn, self.agora + timedelta(hours=31)))
```

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_fatos -v` → FAIL
- [ ] **Step 3: Implementar** `coletar` e `retrato_ok`. Uma consulta por tabela, carregada em dict antes do laço (padrão de `vigia.vigiar.coletar_fatos`), nunca uma consulta por pedido.
- [ ] **Step 4: Ver passar** → PASS
- [ ] **Step 5: Conferir o acoplamento** · `py -3.11 -m unittest nucleo.test_acoplamento_vuupt -v` → PASS
- [ ] **Step 6: Commit** (se autorizado) · `Agente de logistica: fatos por pedido-base lidos do nucleo, vigia e retrato da Stokki`

---

### Task 7: `agente_logistica/datas.py`

Grava a data devida na primeira vez, aplica os eventos que mudam a vigente e faz a correção manual.

**Files:**
- Create: `agente_logistica/datas.py`, `agente_logistica/test_datas.py`

**Interfaces:**
- Consumes: `data_devida.{Pedido, calcular}`, `regras.data_entrega.proximo_dia_de_rota`, dict de `fatos.coletar`.
- Produces:

```python
class ErroData(ValueError): ...
def garantir(conn, fato: dict, corte: time, agora: datetime, retroativa: bool = False) -> sqlite3.Row
def aplicar_eventos(conn, linha: sqlite3.Row, fato: dict, corte: time, agora: datetime) -> sqlite3.Row
def corrigir(conn, codigo_base: str, nova_data: date, motivo: str, por: str, agora: datetime | None = None) -> None
def historico(conn, codigo_base: str) -> list[dict]
```

`garantir`: sem linha, calcula e insere (`data_original = data_vigente`), já com `data_cliente_vista`, `insucesso_visto_em`, `pausado`, `alteracao_endereco_id` e `em_espera_desde` iguais ao fato (o que já existia na primeira visão não é evento). Com linha, devolve a linha. Linha com `data_original` NULL e fato que agora dá data: preenche `data_original` e `data_vigente` uma vez (não é mudança, não vai para o histórico).

`aplicar_eventos`, nesta ordem, cada um comparando o fato com o estado guardado e atualizando o estado mesmo quando a data não muda:

| Evento | Condição | Nova vigente | motivo / causa |
|---|---|---|---|
| Cliente informou | `fato["data_cliente"]` não nula e diferente de `data_cliente_vista` | a data do cliente | CLIENTE_INFORMOU / CLIENTE |
| Reentrega | `fato["insucesso_em"]` posterior a `insucesso_visto_em` | `max(vigente, proximo_dia_de_rota(insucesso_em, ...))` | REENTREGA / NULL, `observacao` = motivo do insucesso |
| Entrou em espera | `fato["em_espera"]` e `em_espera_desde` NULL | não muda; grava `em_espera_desde` | — |
| Saiu da espera | não `em_espera` e `em_espera_desde` preenchido | `max(vigente, proximo_dia_de_rota(agora, ...))`; limpa `em_espera_desde` | LIBERADO_ESPERA / CLIENTE |
| Pausou | `fato["pausado"]` e `pausado = 0` | não muda; `pausado = 1` | — |
| Retomou | não `pausado` no fato e `pausado = 1` | `max(vigente, proximo_dia_de_rota(retomado_em or agora, ...))`; `pausado = 0` | RETOMADA_PAUSA / CLIENTE |
| Endereço alterado | `alteracao_endereco_id` do fato maior que o guardado | `proximo_dia_de_rota(alteracao_endereco_em, endereco novo, ...)` | ENDERECO_ALTERADO / CLIENTE |

Só grava histórico e muda `data_vigente` quando a data nova é diferente da atual. Pedido sem `data_vigente` (sem data) não recebe evento de data, só atualiza o estado. Limite conhecido, para o relatório final: "saiu da espera" conta qualquer espera como pendência do cliente, porque o motivo da espera não fica gravado.

`corrigir`: exige `motivo` não vazio e linha existente (senão `ErroData`); muda só `data_vigente`; histórico CORRECAO_MANUAL com `por`, `observacao = motivo`, causa NULL; em pedido sem data, preenche também `data_original`.

- [ ] **Step 1: Teste que falha**

```python
def test_primeira_vez_grava_original_igual_a_vigente(self):
    l = garantir(self.conn, self.fato(), CORTE, self.agora); self.assertEqual((l["data_original"], l["data_vigente"], l["fonte"]), ("2026-11-12", "2026-11-12", "PRAZO_3DU"))
def test_data_nao_anda_quando_o_sistema_empurra(self):          # Review Focus 2
    l = garantir(self.conn, self.fato(primeira_gravada=date(2026, 11, 10)), CORTE, self.agora)
    f2 = self.fato(primeira_gravada=date(2026, 11, 10))          # mesma primeira linha; agendamento ja andou
    l2 = aplicar_eventos(self.conn, garantir(self.conn, f2, CORTE, self.agora), f2, CORTE, self.agora + timedelta(days=5))
    self.assertEqual((l2["data_original"], l2["data_vigente"]), (l["data_original"], l["data_vigente"]))
    self.assertEqual(historico(self.conn, "PS-1"), [])
def test_cliente_informa_data_muda_a_vigente_e_nao_a_original(self):
    l = garantir(self.conn, self.fato(), CORTE, self.agora)
    l = aplicar_eventos(self.conn, l, self.fato(data_cliente=date(2026, 11, 20)), CORTE, self.agora)
    self.assertEqual((l["data_original"], l["data_vigente"]), ("2026-11-12", "2026-11-20"))
    h = historico(self.conn, "PS-1")[0]; self.assertEqual((h["motivo"], h["causa"], h["de"], h["para"]), ("CLIENTE_INFORMOU", "CLIENTE", "2026-11-12", "2026-11-20"))
def test_correcao_manual_nao_e_desfeita_pela_data_do_cliente_antiga(self):   # Review Focus 3
    f = self.fato(data_cliente=date(2026, 11, 20)); l = garantir(self.conn, f, CORTE, self.agora)
    corrigir(self.conn, "PS-1", date(2026, 11, 25), "cliente pediu por telefone", "quecia")
    l = aplicar_eventos(self.conn, garantir(self.conn, f, CORTE, self.agora), f, CORTE, self.agora)
    self.assertEqual(l["data_vigente"], "2026-11-25")
def test_correcao_exige_motivo(self):
    garantir(self.conn, self.fato(), CORTE, self.agora)
    with self.assertRaises(ErroData): corrigir(self.conn, "PS-1", date(2026, 11, 25), " ", "quecia")
def test_insucesso_que_ja_existia_na_primeira_visao_nao_e_evento(self):
    f = self.fato(insucesso_em=datetime(2026, 11, 9, 8, 0)); l = garantir(self.conn, f, CORTE, self.agora)
    aplicar_eventos(self.conn, l, f, CORTE, self.agora); self.assertEqual(historico(self.conn, "PS-1"), [])
def test_insucesso_novo_empurra_a_vigente_uma_vez(self):         # quinta 12/11 11h -> sexta 13/11
    l = garantir(self.conn, self.fato(), CORTE, self.agora); f = self.fato(insucesso_em=datetime(2026, 11, 12, 11, 0), insucesso_motivo="cliente fechado")
    l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 12, 11, 5)); self.assertEqual((l["data_original"], l["data_vigente"]), ("2026-11-12", "2026-11-13"))
    aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 12, 11, 20)); self.assertEqual(len(historico(self.conn, "PS-1")), 1)
def test_sair_da_espera_empurra_e_nunca_antecipa(self):
    l = garantir(self.conn, self.fato(), CORTE, self.agora)                      # vigente 12/11
    l = aplicar_eventos(self.conn, l, self.fato(em_espera=True), CORTE, datetime(2026, 11, 10, 9, 0)); self.assertEqual(l["data_vigente"], "2026-11-12")
    l = aplicar_eventos(self.conn, l, self.fato(), CORTE, datetime(2026, 11, 16, 9, 0))   # liberado segunda 16/11 antes do corte
    self.assertEqual(l["data_vigente"], "2026-11-17"); self.assertEqual(historico(self.conn, "PS-1")[0]["motivo"], "LIBERADO_ESPERA")
def test_liberado_cedo_nao_antecipa(self):
    l = garantir(self.conn, self.fato(), CORTE, self.agora)
    l = aplicar_eventos(self.conn, l, self.fato(em_espera=True), CORTE, datetime(2026, 11, 9, 11, 0))
    l = aplicar_eventos(self.conn, l, self.fato(), CORTE, datetime(2026, 11, 9, 12, 0)); self.assertEqual(l["data_vigente"], "2026-11-12")
def test_pausa_e_retomada(self):
    l = garantir(self.conn, self.fato(), CORTE, self.agora); l = aplicar_eventos(self.conn, l, self.fato(pausado=True), CORTE, self.agora)
    l = aplicar_eventos(self.conn, l, self.fato(retomado_em=datetime(2026, 11, 18, 9, 0)), CORTE, datetime(2026, 11, 18, 9, 5))
    self.assertEqual(l["data_vigente"], "2026-11-19"); self.assertEqual(historico(self.conn, "PS-1")[0]["motivo"], "RETOMADA_PAUSA")
def test_endereco_alterado_recalcula_pela_regiao_nova(self):     # SP -> Campinas, terca 10/11 10h -> quarta 11/11
    l = garantir(self.conn, self.fato(), CORTE, self.agora)
    f = self.fato(endereco=CAMPINAS, alteracao_endereco_id=7, alteracao_endereco_em=datetime(2026, 11, 10, 10, 0))
    self.assertEqual(aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 10, 10, 5))["data_vigente"], "2026-11-11")
def test_sem_data_que_ganha_data_preenche_a_original(self):
    garantir(self.conn, self.fato(sem_data_motivo="AGUARDANDO_DATA_CLIENTE"), CORTE, self.agora)
    l = garantir(self.conn, self.fato(sem_data_motivo="AGUARDANDO_DATA_CLIENTE", data_cliente=date(2026, 11, 17)), CORTE, self.agora)
    self.assertEqual((l["data_original"], l["fonte"]), ("2026-11-17", "CLIENTE")); self.assertEqual(historico(self.conn, "PS-1"), [])
```

`self.fato(**k)` devolve um dict com todas as chaves da Tarefa 6, base `PS-1`, endereço `SP`, `entrada_em` segunda 09/11/2026 10:00, sobrepondo `k`.

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_datas -v` → FAIL
- [ ] **Step 3: Implementar.** Cada função faz o próprio `commit`.
- [ ] **Step 4: Ver passar** → PASS
- [ ] **Step 5: Commit** (se autorizado) · `Agente de logistica: data devida gravada uma vez, eventos que mudam a vigente e correcao manual`

---

### Task 8: `agente_logistica/apurar.py`, chave, timer

**Files:**
- Create: `agente_logistica/apurar.py`, `agente_logistica/test_apurar.py`, `infra/stokki-agente-apurar.service`, `infra/stokki-agente-apurar.timer`
- Modify: `chaves_sistema.py` (`_LINHAS`, `_DESCRICOES`), `test_chaves_sistema.py` e `painel_agentes/test_liberacoes_tela.py` (contagens/listas que a chave nova mexe), `notificar_whatsapp.py` (`NOMES_DAS_TAREFAS`)

**Interfaces:**
- Consumes: `fatos.{coletar, retrato_ok}`, `datas.{garantir, aplicar_eventos}`, `situacao.{Fatos, classificar}`, `data_devida.ROTULOS_SEM_DATA`, `sensiveis.{ativos, eh_sensivel, sugerir}`, `regras.corte_roteirizacao.obter_corte(db_path)`, `chaves_sistema.ligado(config, "agente_logistica.apurar")`.
- Produces: `rodar(conn, agora: datetime | None = None, gravar: bool = True) -> dict` com `{"total", "por_situacao": {...}, "fechados", "retrato_ok", "novos"}`; `main(argv=None)` com `--resumo` (não grava).

Comportamento de `rodar`:
1. `primeira_carga` = tabela `agente_datas_devidas` vazia. Nela, todo pedido entra com `retroativa=1`.
2. Para cada fato: `garantir` → `aplicar_eventos` → `classificar` → grava em `agente_situacoes`. Situação ou marco diferente do anterior fecha a linha antiga em `agente_situacoes_historico` e reinicia `desde`. Commit por pedido.
   `regiao` em `agente_situacoes` = `regra["nome"]` de `regioes_dia_fixo.regra_dia_fixo_do_servico({"address": endereco})`, `"Grande SP"` sem regra, vazio sem endereço.
3. Pedido pausado (`linha["pausado"]`) é classificado como SEM_DATA com rótulo "pausado pelo cliente", mantendo a data guardada.
4. Sugestões de cliente sensível: `tentativa >= 1` → DESTINATARIO / SEGUNDA_TENTATIVA; `chamado_cnpj` → EMBARCADOR / CHAMADO; `hora_marcada_cliente` → DESTINATARIO / JANELA. Sem documento, não sugere.
5. Fechamento: base que estava em `agente_situacoes` e não veio nos fatos. Só fecha com evidência no núcleo, olhando as linhas de `nucleo_pedidos` e `nucleo_paradas` dos códigos da base:
   - parada `ENTREGUE` ou `PARCIAL` → ENTREGUE, `entregue_em = max(completed_at)`, `na_data_original = entregue_em.date() <= data_original`, idem vigente;
   - pedido `CANCELADO` → CANCELADO; `RETIRADA` → RETIRADO;
   - sem linha no núcleo (só existia no retrato): fecha como SEM_REGISTRO **só se** `retrato_ok`;
   - senão não fecha nem apaga: a linha fica como está e conta em `resumo["sem_evidencia"]`.
   Ao fechar: grava `agente_desfechos`, fecha o histórico e apaga de `agente_situacoes`. `agente_datas_devidas` nunca é apagada.
6. `main`: carrega o config como `aviso_saida_sem_carregamento._carregar_config` faz; chave desligada → log "desligado" e sai 0. Reconfigura `stdout` para UTF-8. Loga o resumo por situação.

Chave em `chaves_sistema._LINHAS`: no mesmo grupo das chaves da Torre/Planejamento, rótulo `"Agente de logística: apuração de entregas na data"`, caminho `agente_logistica.apurar`, padrão `True`, efeito externo `None`. Descrição: `"A cada 15 minutos calcula a data devida e a situação de cada pedido aberto (tela Entregas na data). Só lê o banco e grava nas tabelas do agente; não envia nada."`

Units no padrão de `infra/stokki-vigia-pedidos.*`: `ExecStart=/opt/stokki-eventos/venv/bin/python -m agente_logistica.apurar`, `OnCalendar=*-*-* *:12,27,42,57:00` (2 min depois do vigia). `NOMES_DAS_TAREFAS["agente-apurar"] = "Apuração das entregas na data"`.

- [ ] **Step 1: Teste que falha**

```python
def test_primeira_rodada_cria_situacao_e_marca_retroativa(self):
    r = apurar.rodar(self.conn, self.agora); self.assertEqual(r["total"], 3)
    self.assertEqual(self._data("PS-1")["retroativa"], 1)
def test_pedido_novo_depois_da_primeira_carga_nao_e_retroativo(self):
    apurar.rodar(self.conn, self.agora); self._novo_pedido("PS-50"); apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
    self.assertEqual(self._data("PS-50")["retroativa"], 0)
def test_mudanca_de_situacao_vai_para_o_historico(self):
    apurar.rodar(self.conn, datetime(2026, 11, 10, 9, 0)); apurar.rodar(self.conn, datetime(2026, 11, 11, 22, 31))
    self.assertEqual(self._situacao("PS-1")["situacao"], "EM_RISCO"); self.assertEqual(self._hist("PS-1")[0]["situacao"], "NO_PRAZO")
def test_situacao_igual_nao_duplica_historico(self):
    apurar.rodar(self.conn, self.agora); apurar.rodar(self.conn, self.agora + timedelta(minutes=15)); self.assertEqual(self._hist("PS-1"), [])
def test_entregue_na_data_fecha_com_desfecho(self):
    apurar.rodar(self.conn, self.agora); self._entregar("PS-1", "2026-11-12 14:00:00"); apurar.rodar(self.conn, datetime(2026, 11, 12, 14, 12))
    d = self._desfecho("PS-1"); self.assertEqual((d["desfecho"], d["na_data_original"], d["na_data_vigente"]), ("ENTREGUE", 1, 1)); self.assertIsNone(self._situacao("PS-1"))
def test_entregue_atrasado(self):
    apurar.rodar(self.conn, self.agora); self._entregar("PS-1", "2026-11-13 09:00:00"); apurar.rodar(self.conn, datetime(2026, 11, 13, 9, 12))
    self.assertEqual(self._desfecho("PS-1")["na_data_original"], 0)
def test_cancelado_fecha_sem_contar_entrega(self):
    apurar.rodar(self.conn, self.agora); self._cancelar("PS-2"); apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
    self.assertEqual(self._desfecho("PS-2")["desfecho"], "CANCELADO")
def test_sumiu_sem_evidencia_nao_fecha(self):                    # Review Focus 1
    apurar.rodar(self.conn, self.agora); self._apagar_do_retrato("PS-7")          # so existia no retrato
    self._envelhecer_retrato(horas=40); r = apurar.rodar(self.conn, self.agora + timedelta(hours=40))
    self.assertIsNotNone(self._situacao("PS-7")); self.assertIsNone(self._desfecho("PS-7")); self.assertEqual(r["sem_evidencia"], 1)
def test_so_do_retrato_fecha_como_sem_registro_com_retrato_bom(self):
    apurar.rodar(self.conn, self.agora); self._apagar_do_retrato("PS-7"); apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
    self.assertEqual(self._desfecho("PS-7")["desfecho"], "SEM_REGISTRO")
def test_pausado_vira_sem_data_e_guarda_a_data(self):
    apurar.rodar(self.conn, self.agora); self._pausar("PS-1"); apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
    self.assertEqual(self._situacao("PS-1")["situacao"], "SEM_DATA"); self.assertEqual(self._data("PS-1")["data_vigente"], "2026-11-12")
def test_cliente_sensivel_marca_a_linha(self):
    sensiveis.marcar(self.conn, "DESTINATARIO", self.DOC_PS1, "X", "m", "hugo"); apurar.rodar(self.conn, self.agora)
    self.assertEqual(self._situacao("PS-1")["sensivel"], 1)
def test_reentrega_gera_sugestao_de_sensivel(self):
    self._reentrega("PS-1"); apurar.rodar(self.conn, self.agora)
    self.assertEqual(sensiveis.listar_sugestoes(self.conn)[0]["sinal"], "SEGUNDA_TENTATIVA")
def test_resumo_nao_grava(self):
    apurar.rodar(self.conn, self.agora, gravar=False); self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM agente_situacoes").fetchone()[0], 0)
def test_chave_desligada_nao_roda(self):
    with mock.patch.object(apurar, "_carregar_config", return_value={"agente_logistica": {"apurar": False}}), mock.patch.object(apurar, "rodar") as r:
        apurar.main([]); r.assert_not_called()
```

O `setUp` reaproveita o montador de banco da Tarefa 6 com três pedidos: `PS-1` (Grande SP, entrada 09/11 10h), `PS-2` (Campinas) e `PS-7` (só no retrato).

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_apurar -v` → FAIL
- [ ] **Step 3: Implementar** `apurar.py`.
- [ ] **Step 4: Ver passar** → PASS
- [ ] **Step 5: Chave, units e nome da tarefa.** Depois: `py -3.11 -m unittest test_chaves_sistema test_notificar_whatsapp -v` e, em `painel_agentes/`, `py -3.11 -m unittest test_liberacoes_tela -v`.
Expected: nada que passava no Step 1 da Tarefa 1 passa a falhar; a unit nova não aparece na lista de "sem nome".
- [ ] **Step 6: Rodar contra o banco local, sem gravar**

Run: `py -3.11 -m agente_logistica.apurar --resumo`
Expected: termina sem erro e imprime o total por situação (o banco local é de 17/08; os números não importam, importa não quebrar em dado real).
- [ ] **Step 7: Commit** (se autorizado) · `Agente de logistica: apuracao de 15 min (data devida, situacao, historico e desfecho), chave e timer`

---

### Task 9: `agente_logistica/consulta.py`

**Files:**
- Create: `agente_logistica/consulta.py`, `agente_logistica/test_consulta.py`

**Interfaces:**
- Produces:

```python
ORDEM_SITUACAO = ("ATRASADO", "EM_RISCO", "NO_PRAZO", "SEM_DATA")
def listar(conn, filtros: dict | None = None) -> list[dict]
def contar(conn) -> dict            # {"ATRASADO": n, "EM_RISCO": n, "NO_PRAZO": n, "SEM_DATA": n, "sensiveis_em_risco": n}
def indicador(conn, hoje: date) -> dict
def ultima_apuracao(conn) -> str | None      # MAX(atualizado_em) de agente_situacoes
```

`listar`: filtros opcionais `situacao`, `embarcador` (contém, sem diferenciar maiúscula), `regiao`, `data` (AAAA-MM-DD da vigente), `so_sensiveis` (bool), `q` (contém no código ou no destinatário). Sem `situacao`, devolve ATRASADO e EM_RISCO. Ordem: `ORDEM_SITUACAO`, depois sensível primeiro, depois `data_vigente` crescente. Cada item traz as colunas de `agente_situacoes` mais `data_original` e `retroativa`.

`indicador`: base = pedidos-base com `data_original` entre `hoje - 7` e `hoje - 1`, `retroativa = 0`, fora os com desfecho CANCELADO, RETIRADO ou SEM_REGISTRO. Entregue conta pelo desfecho; ainda aberto conta como falha. Devolve `{"base", "na_original", "na_vigente", "pct_original", "pct_vigente"}`; percentuais inteiros arredondados; `base == 0` → percentuais `None`.

- [ ] **Step 1: Teste que falha**

```python
def test_padrao_lista_atrasados_e_em_risco_nessa_ordem(self):
    self.assertEqual([i["codigo_base"] for i in listar(self.conn)], ["PS-A", "PS-R-SENSIVEL", "PS-R1", "PS-R2"])   # R1 vence antes de R2
def test_filtro_de_situacao_e_so_sensiveis(self):
    self.assertEqual(len(listar(self.conn, {"situacao": "NO_PRAZO"})), 2)
    self.assertEqual([i["codigo_base"] for i in listar(self.conn, {"so_sensiveis": True})], ["PS-R-SENSIVEL"])
def test_busca_por_destinatario_ignora_maiuscula(self):
    self.assertEqual(len(listar(self.conn, {"q": "mercado x", "situacao": "NO_PRAZO"})), 1)
def test_contagem(self):
    self.assertEqual(contar(self.conn), {"ATRASADO": 1, "EM_RISCO": 3, "NO_PRAZO": 2, "SEM_DATA": 1, "sensiveis_em_risco": 1})
def test_indicador(self):
    # na janela: 2 entregues na data, 1 entregue atrasado na original e em dia na vigente, 1 ainda aberto,
    # 1 cancelado (fora), 1 retroativo (fora), 1 com data original de 8 dias atras (fora)
    self.assertEqual(indicador(self.conn, date(2026, 11, 20)), {"base": 4, "na_original": 2, "na_vigente": 3, "pct_original": 50, "pct_vigente": 75})
def test_indicador_sem_base(self):
    self.assertIsNone(indicador(self.conn, date(2027, 6, 1))["pct_original"])
```

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_consulta -v` → FAIL
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Ver passar** → PASS
- [ ] **Step 5: Commit** (se autorizado) · `Agente de logistica: leituras da tela (lista de risco, contagem e percentual na data)`

---

### Task 10: tela "Entregas na data"

**Files:**
- Create: `painel_agentes/entregas_na_data.py`, `painel_agentes/templates/entregas_na_data.html`, `painel_agentes/test_entregas_na_data.py`
- Modify: `painel_agentes/painel_agentes.py` (chamada de `registrar` junto das outras, ~l. 9546), `painel_agentes/acesso_telas.py` (`TELAS`), `painel_agentes/templates/_menu_lateral_nav.html` (`AREAS_MENU`, área Entregas, logo depois de `vigia_pedidos`), `painel_agentes/contadores_menu.py`, `painel_agentes/test_menu_fixadas.py` (`ORGANIZACAO["Entregas"]` ganha `"entregas_na_data"` depois de `"vigia_pedidos"`; total 46 → 47)

**Interfaces:**
- Consumes: `agente_logistica.{banco, consulta, sensiveis, datas}`.
- Produces: `registrar(app, *, requer_auth, exige_mesma_origem)`; endpoint da página `entregas_na_data`.

Níveis: `NIVEIS_VER = ("total", "operador", "logistica", "atendimento", "leitura")`, `NIVEIS_SENSIVEL = ("total", "operador", "logistica", "atendimento")`, `NIVEIS_DATA = ("total", "operador", "logistica")`.

| Rota | Método | Níveis | Faz |
|---|---|---|---|
| `/entregas-na-data` | GET | VER | Página. Query: `aba` (`pedidos` padrão, `sensiveis`), `situacao`, `embarcador`, `regiao`, `data`, `so_sensiveis`, `q` |
| `/api/entregas-na-data/data-devida/<codigo_base>` | POST | DATA | JSON `{"data": "AAAA-MM-DD", "motivo": "..."}` → `datas.corrigir(..., por=usuário da sessão)`; `ErroData` → 400 com `{"erro": ...}` |
| `/api/entregas-na-data/sensiveis` | POST | SENSIVEL | JSON `{"tipo", "documento", "nome", "motivo"}` → `sensiveis.marcar`; `ErroSensivel` → 400 |
| `/api/entregas-na-data/sensiveis/<int:id>/desmarcar` | POST | SENSIVEL | `sensiveis.desmarcar` |
| `/api/entregas-na-data/sugestoes/<int:id>` | POST | SENSIVEL | JSON `{"aceitar": bool, "motivo": ""}` → `sensiveis.decidir_sugestao` |

Todo POST com `@exige_mesma_origem`. `TELAS`: `("entregas_na_data", "Entregas na data", "Entregas", [r"^/entregas-na-data$", r"^/api/entregas-na-data/"])`. Menu: rótulo `Entregas na data`, título `Entregas na data: pedidos em risco de perder a data devida`, `niveis` = `NIVEIS_VER`, badge `entregas_na_data`. Contador: `_contar_entregas_na_data()` → `{"qtd": ATRASADO + EM_RISCO, "criticas": ATRASADO + sensiveis_em_risco}`, visível aos `NIVEIS_VER`.

Página (spec 6.5): cabeçalho com hora da última apuração e idade do retrato da Stokki (`nucleo.prontidao_stokki.carregar_retrato_stokki()[1]`); quatro contadores que filtram por situação; linha do indicador (`"sem pedidos na janela"` quando `pct_original` é `None`); filtros; tabela com Situação, Pedido (★ se sensível), Cliente (destinatário e embarcador), Devida (com `planejado para DD/MM` em linha menor quando diferente), Motivo (com a situação na Stokki em linha menor: em separação, em conferência, em espera), Falta (com o prazo), e links "ficha" (`url_for('consulta_pedido', codigo=codigo_ativo)`) e "ver no Vigia" (`url_for('vigia_pedidos')`). Aba Clientes sensíveis: marcados (com desmarcar), sugestões pendentes (aceitar/dispensar) e formulário de marcar. Só `url_for()` nos links; `BASE_PATH` nas chamadas de API, como `cadastro_produtos.html`. Estado vazio: "Nenhum pedido atrasado ou em risco." Linha `SEM_DATA` mostra o rótulo do motivo no lugar da data. `stokki_desconhecida` aparece como "situação na Stokki desconhecida" com a idade do retrato.

- [ ] **Step 1: Teste que falha** (montagem de app e sessão como `painel_agentes/test_cadastro_produtos.py`)

```python
def test_pagina_abre_para_quem_ve(self):
    for nivel in ("total", "operador", "logistica", "atendimento", "leitura"):
        self.assertEqual(self.get("/entregas-na-data", nivel).status_code, 200)
def test_galpao_nao_ve(self):
    self.assertIn(self.get("/entregas-na-data", "galpao").status_code, (302, 403))
def test_lista_mostra_atrasado_antes_e_estrela_do_sensivel(self):
    html = self.get("/entregas-na-data", "logistica").get_data(as_text=True)
    self.assertLess(html.index("PS-A"), html.index("PS-R1")); self.assertIn("★", html)
def test_vazio_tem_mensagem(self):
    self._limpar(); self.assertIn("Nenhum pedido atrasado ou em risco", self.get("/entregas-na-data", "total").get_data(as_text=True))
def test_corrigir_data_grava_quem_e_o_motivo(self):
    r = self.post("/api/entregas-na-data/data-devida/PS-R1", "logistica", {"data": "2026-11-25", "motivo": "cliente pediu"})
    self.assertEqual(r.status_code, 200); h = datas.historico(self.conn(), "PS-R1")[0]
    self.assertEqual((h["motivo"], h["para"], h["observacao"]), ("CORRECAO_MANUAL", "2026-11-25", "cliente pediu")); self.assertTrue(h["por"])
def test_corrigir_sem_motivo_da_400(self):
    self.assertEqual(self.post("/api/entregas-na-data/data-devida/PS-R1", "logistica", {"data": "2026-11-25", "motivo": ""}).status_code, 400)
def test_atendimento_e_leitura_nao_corrigem_data(self):
    for nivel in ("atendimento", "leitura"):
        self.assertIn(self.post("/api/entregas-na-data/data-devida/PS-R1", nivel, {"data": "2026-11-25", "motivo": "x"}).status_code, (302, 403))
def test_leitura_nao_marca_sensivel(self):
    self.assertIn(self.post("/api/entregas-na-data/sensiveis", "leitura", {"tipo": "DESTINATARIO", "documento": "123", "nome": "X", "motivo": "m"}).status_code, (302, 403))
def test_marcar_aceitar_e_dispensar(self):
    self.assertEqual(self.post("/api/entregas-na-data/sensiveis", "atendimento", {"tipo": "DESTINATARIO", "documento": "123", "nome": "X", "motivo": "m"}).status_code, 200)
    self.assertEqual(self.post(f"/api/entregas-na-data/sugestoes/{self.sug_id}", "atendimento", {"aceitar": False}).status_code, 200)
def test_post_de_outra_origem_e_barrado(self):
    self.assertEqual(self.post("/api/entregas-na-data/sensiveis", "total", {}, origem="http://outro").status_code, 403)
def test_contador_do_menu(self):
    self.assertEqual(contadores_menu._contar_entregas_na_data(), {"qtd": 4, "criticas": 2})
```

- [ ] **Step 2: Ver falhar** · em `painel_agentes/`: `py -3.11 -m unittest test_entregas_na_data -v` → FAIL
- [ ] **Step 3: Implementar** módulo, template, registro, `TELAS`, menu, contador e `ORGANIZACAO`.
- [ ] **Step 4: Ver passar** · em `painel_agentes/`: `py -3.11 -m unittest test_entregas_na_data test_acesso_telas test_menu_fixadas -v`
Expected: `test_entregas_na_data` e `test_acesso_telas` PASS; `test_menu_fixadas` com o mesmo resultado da linha de base, sem falha nova causada por esta tela.
- [ ] **Step 5: Ver a tela de verdade**

Subir o painel em outra porta (`py -3.11 -c "import painel_agentes; painel_agentes.app.run(host='127.0.0.1', port=8099)"`, de dentro de `painel_agentes/`), rodar `py -3.11 -m agente_logistica.apurar` no banco local e abrir `/entregas-na-data` com Playwright (skill `webapp-testing`): as duas abas carregam, o filtro por situação funciona, corrigir data e marcar sensível gravam. Guardar uma captura de cada aba para mostrar ao Hugo. Encerrar só o processo que subiu.
- [ ] **Step 6: Commit** (se autorizado) · `Painel: tela Entregas na data (pedidos em risco de perder a data devida, percentual na data e clientes sensiveis)`

---

### Task 11: ficha do pedido

**Files:**
- Create: `agente_logistica/ficha.py`, `agente_logistica/test_ficha.py`, `painel_agentes/templates/_ficha_agente.html`
- Modify: `painel_agentes/painel_agentes.py:6220-6238` (rota `consulta_pedido` passa `ficha=`), `painel_agentes/templates/consulta_pedido.html` (inclui o parcial), `painel_agentes/test_entregas_na_data.py` (teste da ficha na tela)

**Interfaces:**
- Consumes: tabelas do agente; `nucleo.tabela_pedidos.tentativas(chaves, conn)`; `nucleo.prontidao_stokki.carregar_retrato_stokki`.
- Produces: `montar(codigo: str, conn=None) -> dict | None` (None se a base não existe em lugar nenhum). Chaves:

| Chave | Conteúdo | Fonte |
|---|---|---|
| `codigo_base` | str | |
| `data_devida` | `{original, vigente, fonte, explicacao, teto_estourado, tipo_atendimento, retroativa, sem_data_motivo, historico: [...]}` ou None | `agente_datas_devidas`, `datas.historico` |
| `situacao` | linha de `agente_situacoes` ou None | |
| `desfecho` | linha de `agente_desfechos` ou None | |
| `stokki` | `{status, retrato_em, desconhecida}` | `vigia_stokki_abertos`, `carregar_retrato_stokki` |
| `vigia` | `{estado, motivo, desde, vence_em, vencido, decisao}` ou None | `vigia_pedidos`, `vigia_decisoes` |
| `agendamento` | `{pedido_de_data: linha de agendamentos_pedido ou None, origens: [linhas de agendamentos_origem]}` | |
| `rascunho` | `{data_alvo, status, nome}` ou None | `rascunhos_rota`/`rascunhos_parada` |
| `tentativas` | lista | `tabela_pedidos.tentativas` |
| `chamados` | `[{id, assunto, status, criado_em}]` | `portal_chamados`, casando `codigos_base(pedido_ref)` |
| `tratativas` | lista (últimas 20) | `tratativas_pedido` |
| `canhoto_manual` | bool | `canhotos_manuais` |
| `marcas` | `{dedicado, segurado, area_nao_atendida, pausado}` | `pedidos_dedicados`, `pedidos_segurados`, `pedidos_area_notificada`, `pedidos_pausados_cliente` |
| `transportadora` | str ou None | `batimento_pedidos.transportadora`, senão `expedicao_coletas_fila` |
| `sensivel` | `{destinatario: linha ou None, embarcador: linha ou None}` | `clientes_sensiveis` |

Cada bloco é lido isolado: tabela ausente ou erro de leitura de UM bloco vira o valor vazio daquele bloco com log, e os demais seguem (a ficha nunca derruba a `/consulta`). Antes de escrever cada consulta, ler o `CREATE TABLE` da tabela de origem.

O parcial `_ficha_agente.html` mostra, no topo da página do pedido: data devida (original, vigente, explicação, histórico) com o botão "Corrigir data devida" para `NIVEIS_DATA` (chama a API da Tarefa 10); situação com motivo e o que falta; e os demais blocos em seções. Sem linha do agente ainda: "Este pedido ainda não foi apurado."

- [ ] **Step 1: Teste que falha**

```python
def test_ficha_junta_data_situacao_e_historico(self):
    f = ficha.montar("PS-1", self.conn)
    self.assertEqual((f["data_devida"]["original"], f["situacao"]["situacao"]), ("2026-11-12", "NO_PRAZO")); self.assertEqual(len(f["data_devida"]["historico"]), 1)
def test_aceita_codigo_da_reentrega_e_com_cerquilha(self):
    self.assertEqual(ficha.montar("#PS-1-R1", self.conn)["codigo_base"], "PS-1")
def test_chamado_casa_pelo_codigo_normalizado(self):       # pedido_ref gravado como "#PS-1"
    self.assertEqual(len(ficha.montar("PS-1", self.conn)["chamados"]), 1)
def test_pedido_fechado_traz_o_desfecho(self):
    self.assertEqual(ficha.montar("PS-9", self.conn)["desfecho"]["desfecho"], "ENTREGUE")
def test_tabela_ausente_nao_derruba_os_outros_blocos(self):
    self.conn.execute("DROP TABLE tratativas_pedido"); f = ficha.montar("PS-1", self.conn)
    self.assertEqual(f["tratativas"], []); self.assertIsNotNone(f["data_devida"])
def test_pedido_inexistente(self):
    self.assertIsNone(ficha.montar("PS-999999", self.conn))
```

E em `painel_agentes/test_entregas_na_data.py`:

```python
def test_consulta_do_pedido_mostra_a_data_devida(self):
    html = self.get("/consulta/pedido/PS-R1", "logistica").get_data(as_text=True)
    self.assertIn("Data devida", html); self.assertIn("Corrigir data devida", html)
def test_leitura_ve_a_ficha_sem_o_botao(self):
    self.assertNotIn("Corrigir data devida", self.get("/consulta/pedido/PS-R1", "leitura").get_data(as_text=True))
def test_ficha_com_erro_nao_derruba_a_consulta(self):
    with mock.patch("agente_logistica.ficha.montar", side_effect=RuntimeError("x")):
        self.assertEqual(self.get("/consulta/pedido/PS-R1", "logistica").status_code, 200)
```

- [ ] **Step 2: Ver falhar** · `py -3.11 -m unittest agente_logistica.test_ficha -v` e, em `painel_agentes/`, `py -3.11 -m unittest test_entregas_na_data -v` → FAIL
- [ ] **Step 3: Implementar** `ficha.py`, o parcial e a mudança na rota (chamada a `ficha.montar` dentro de `try`, como a leitura de retornos logo abaixo na mesma função).
- [ ] **Step 4: Ver passar** → PASS nos dois comandos.
- [ ] **Step 5: Ver na tela** · mesmo roteiro do Step 5 da Tarefa 10, abrindo a ficha de um pedido da lista e usando "Corrigir data devida". Captura para o Hugo.
- [ ] **Step 6: Commit** (se autorizado) · `Consulta: ficha do pedido ganha data devida, situacao, Stokki, vigia, chamados e tratativas num lugar so`

---

### Task 12: mapa, documentos e prova final

**Files:**
- Modify: `MAPA_DO_SISTEMA.txt` (pacote `agente_logistica/`, tela, tabelas, timer, chave), `DOC_EXECUCAO_CLAUDE_AGENTE_ANALISTA.md` (nota no topo apontando a spec de 25/12 e os três pontos que ela muda)

- [ ] **Step 1: Atualizar o MAPA** nas seções de rotinas, telas, timers e tabelas, no formato das entradas vizinhas (vigia).
- [ ] **Step 2: Nota no doc de 04/10**, três linhas: cliente sensível passa a existir; a conversa deixa de ser só template; ver a spec nova.
- [ ] **Step 3: Suíte completa do pacote**

Run: `py -3.11 -m unittest discover -s agente_logistica -p "test_*.py" -v` e `py -3.11 -m unittest regras.test_data_entrega nucleo.test_acoplamento_vuupt vigia.test_vigiar test_pipeline_agendamento_automatico -v`; em `painel_agentes/`: `py -3.11 -m unittest test_entregas_na_data test_acesso_telas test_vigia_acao_tela -v`.
Expected: PASS em tudo que é novo; nas suítes antigas, o mesmo resultado da linha de base.
- [ ] **Step 4: Compilar** · `py -3.11 -m py_compile` em cada `.py` criado ou alterado → sem saída.
- [ ] **Step 5: Verificador de botões** · pelo PowerShell: `py -3.11 -m verificador_botoes.verificar_botoes --tela /entregas-na-data` → nenhum botão quebrado.
- [ ] **Step 6: Commit** (se autorizado) · `Mapa: agente de logistica etapa 1 (pacote, tela Entregas na data, timer e tabelas)`
- [ ] **Step 7: Relatório ao Hugo**, com: o que foi feito; as capturas das telas; a linha de base dos testes antigos; os limites conhecidos (saída da espera conta como pendência do cliente; data editada direto na Vuupt é lida como do cliente; entrada aproximada quando não há primeira data gravada); como o portão da spec 6.10 será medido (risco avisado antes do atraso: `agente_situacoes_historico`; datas contestadas: linhas CORRECAO_MANUAL em `agente_datas_historico`); e o que falta para produção, que é decisão dele: homologação, commit/push, deploy com `systemctl enable --now stokki-agente-apurar.timer` e restart do `painel-agentes`.

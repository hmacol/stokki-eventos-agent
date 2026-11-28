# Bipagem das caixas no carregamento — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O carregador escolhe a rota no app do galpão, bipa a etiqueta de cada caixa, resolve o que faltou e fecha o carregamento; o escritório vê um selo por rota e recebe aviso quando uma rota sai sem conferência.

**Architecture:** Módulo de dados novo `painel_agentes/expedicao_carregamento.py` (sem Flask) com três tabelas próprias, lendo rotas/paradas de `nucleo_rotas`/`nucleo_paradas` e caixas de `expedicao_volumes` (etapa 1). Tirar pedido da rota reaproveita o miolo do checklist do motorista (`nucleo/carregamento.py`), exposto numa função pública. Rotas `/api/wms/carregar/*`, duas telas novas no `wms.html`, selo anotado nos cards da Torre e do planejamento, e uma rotina de lote que avisa o grupo da logística.

**Tech Stack:** Python 3.11, Flask, SQLite (`dados/dados.db`), `unittest`, JS puro no `wms.html`, systemd timer.

**Spec:** `docs/superpowers/specs/2026-11-28-bipagem-carregamento-design.md`

## Global Constraints

- Ramo `bipagem-carregamento` (worktree `.claude/worktrees/bipagem-carregamento`, saído de `origin/master` 552ca41). Commits locais fazem parte do plano; **push, homologação e deploy só com pedido do Hugo**.
- `git add` só dos arquivos da tarefa; nunca `git add -A`. Commit: `Galpão: o que mudou e por quê` (ou `Núcleo:`/`Torre:`/`Planejamento:` conforme a área).
- Python: sempre `py -3.11`. Testes de `painel_agentes` rodam **de dentro de `painel_agentes/`**; testes de `nucleo` e da raiz rodam **da raiz**. Nunca os dois no mesmo comando.
- Comentários e mensagens de erro dos módulos de dados sem acento (padrão dos `wms_*.py`); texto de tela com acento.
- Tudo desligado por padrão: `expedicao.carregamento_bipado.ativo` (tela + selo) e `expedicao.carregamento_bipado.avisar_saida_sem_conferencia` (aviso). Nada age sem a chave.
- Nada sai da rota antes do **Fechar carregamento**. "Não carregado" nunca cancela pedido: só tira a parada da rota.
- Homologação nunca escreve na Vuupt: lá a retirada é simulada e registrada em `homologacao.registro.registrar_envio`.
- Não mudar o comportamento de `nucleo/carregamento.confirmar` (checklist do motorista): `nucleo.test_carregamento` continua verde.
- Não mudar `expedicao_volumes.py` além do que uma tarefa disser. O QR aceito é o da etapa 1: `FV|<PS>|<n>|<total>|<id>`.
- Motivos de "não carregado": `nucleo.carregamento.MOTIVOS_DESMARCAR` = ("Não coube", "Não Encontrado", "Outros"); "Outros" exige observação.
- Rotas carregáveis: `nucleo_rotas.data_rota` hoje ou amanhã, `status` em (`PLANEJADA`, `ACEITA`).
- Toda recusa diz o motivo e o que fazer (regra do Hugo).
- Tabelas novas `expedicao_carregamentos`, `expedicao_carregamento_bipes`, `expedicao_carregamento_marcas`, `expedicao_carregamento_avisos`: **conferir na VPS se os nomes estão livres** antes do deploy (`vps_ler.py sql "SELECT name FROM sqlite_master WHERE name LIKE 'expedicao_carreg%'"`).
- Atualizar `MAPA_DO_SISTEMA.txt` no commit de cada tarefa que cria arquivo, rota, tela ou rotina.
- Tela nova: mostrar a prévia ao Hugo antes de codar (Tarefa 7, passo 1).

## Review Focus

1. **Dois celulares bipam a mesma caixa ao mesmo tempo** → uma conta, a outra recebe "já foi bipada"; nunca duas linhas ativas. (Tarefa 3, `test_duas_conexoes_bipando_a_mesma_caixa`)
2. **Fechar tocado duas vezes, ou repetido depois de falha na Vuupt** → cada parada sai da rota uma vez só; a repetição só tenta o que falta. (Tarefa 5, `test_fechar_com_falha_repete_so_o_que_falta`)
3. **A rota sai (motorista inicia) no meio da bipagem** → toda ação que grava é recusada com "essa rota já saiu"; o que foi bipado fica. (Tarefa 3, `test_rota_que_ja_saiu_so_consulta`)
4. **O total do pedido é trocado na etiquetagem depois de bipado** → os bipes das etiquetas anuladas deixam de contar e o pedido volta a pendente; carregamento fechado vira "falta 1 pedido". (Tarefa 5, `test_fechado_vira_pendente_quando_a_rota_muda`)
5. **Parada com dois pedidos, um etiquetado e um sem etiqueta** → o etiquetado exige bipe, o outro aceita confirmação à mão; a parada só fecha com os dois. (Tarefa 4, `test_parada_com_dois_pedidos`)

---

## Estrutura de arquivos

| Arquivo | Papel |
|---|---|
| Modificar `nucleo/carregamento.py` | função pública `tirar_parada_nao_carregada` (miolo do checklist reaproveitado) |
| Modificar `nucleo/test_carregamento.py` | testes da função nova |
| Criar `painel_agentes/expedicao_carregamento.py` | tabelas, leitura da rota, bipe, marcações, fechar/reabrir, selo, aviso (dados) |
| Criar `painel_agentes/test_expedicao_carregamento.py` | testes de dados (tarefas 2 a 5, 8, 9) |
| Modificar `painel_agentes/painel_agentes.py` | rotas `/api/wms/carregar/*`, `carregar_ativo` no bootstrap |
| Criar `painel_agentes/test_expedicao_carregamento_tela.py` | testes das rotas |
| Modificar `painel_agentes/templates/wms.html` | telas Carregar (lista e rota) + bloco "Subiram sem etiqueta" |
| Modificar `painel_agentes/test_wms_telas.py` | guarda das ligações da tela |
| Modificar `painel_agentes/planejamento_rotas.py`, `torre_controle.py` + templates | selo por rota |
| Modificar `notificar_whatsapp.py`, `test_notificar_whatsapp.py` | texto e envio do aviso |
| Criar `aviso_saida_sem_carregamento.py` (raiz) | rotina de lote do aviso |
| Criar `infra/stokki-aviso-carregamento.service` e `.timer` | a cada 10 min, 04h às 20h |
| Modificar `MAPA_DO_SISTEMA.txt` | registrar tudo |

Vocabulário usado em todo o plano:

- **estado do carregamento**: `SEM_CONFERENCIA` (nada feito), `CARREGANDO` (aberto com alguma ação), `CONFERIDO` (fechado e tudo resolvido), `PENDENTE` (fechado, mas a rota mudou e sobrou parada por resolver).
- **situação da parada**: `PENDENTE`, `CARREGADA`, `NAO_CARREGADA`, `FORA` (coleta ou recoleta de canhoto: nada a carregar).
- **situação do pedido** dentro da parada: `COMPLETO`, `FALTAM` (etiquetado, falta bipar), `SEM_ETIQUETA` (sem etiqueta e sem confirmação), `CONFIRMADO_SEM_ETIQUETA`.

---

### Task 1: Núcleo — tirar uma parada não carregada (função pública)

**Files:**
- Modify: `nucleo/carregamento.py` (`_efeitos_no_painel` ~181, `_tirar_da_vuupt_ou_local` ~206, laço de `confirmar` ~347-384)
- Modify: `nucleo/test_carregamento.py`

**Interfaces:**
- Consumes: o que já existe no arquivo.
- Produces:
  - `tirar_parada_nao_carregada(conn, rota, parada, motivo, observacao, *, usuario: str, tirar=None) -> dict`
    - `rota`, `parada`: linhas de `nucleo_rotas` / `nucleo_paradas`.
    - Já removida antes (`_ja_removida`) → `{"ok": True, "ja_removida": True, "rota_cancelada": False}` sem chamar nada.
    - Senão chama `tirar(rota, parada, motivo, observacao)` (padrão: `_tirar_da_vuupt_ou_local` **sem** conferir o motorista e com `usuario` na auditoria). Exceção vira `{"ok": False, "erro": "Falha ao tirar da rota: ..."}`.
    - Deu certo → os mesmos efeitos locais do checklist (parada `CANCELADA`, `nucleo_carregamento_itens` com `removido_em`, contadores, rota cancelada quando `rota_cancelada`, pedido de volta ao pool salvo réplica/`ja_fora_da_rota`), **commit**, e devolve o resultado (`ok`, `rota_cancelada`, ...). Rota do app que ficou sem nenhuma parada é cancelada aqui (como o fim de `confirmar` faz).
    - Homologação (`homologacao.ambiente.homolog_ativo()`), rota da Vuupt e `tirar` não informado: não chama a Vuupt; registra `registrar_envio("vuupt", "DELETE simulado", f"rota {vuupt_route_id} servico {service_id}", f"galpao: {codigo} nao carregado ({motivo})", None)` e segue como sucesso.
  - `_tirar_da_vuupt_ou_local(..., usuario: str | None = None, conferir_motorista: bool = True)` e `_efeitos_no_painel(..., usuario: str | None = None)`: parâmetros novos com o comportamento atual por padrão (`usuario` padrão = `f"app:{motorista}"`; `conferir_motorista=False` passa `agent_id_esperado=None`).

- [ ] **Step 1: Escrever os testes que falham** — classe nova no fim de `nucleo/test_carregamento.py`, herdando a montagem de `TestConfirmar`:

```python
class TestTirarParadaNaoCarregada(TestConfirmar):
    def _tirar(self, parada, tirar=None, motivo="Não coube", obs=None):
        return carregamento.tirar_parada_nao_carregada(self.conn, self.rota, parada, motivo, obs,
                                                       usuario="galpao:Ana", tirar=tirar or _TirarFalso())

    def test_tira_grava_e_devolve_o_pedido_ao_pool(self):
        p = self._paradas()[1]
        r = self._tirar(p, motivo="Outros", obs="caixa molhada")
        self.assertTrue(r["ok"])
        self.assertEqual(self.conn.execute("SELECT situacao FROM nucleo_paradas WHERE id=?", (p["id"],)).fetchone()[0],
                         banco.PARADA_CANCELADA)
        self.assertEqual(self.conn.execute("SELECT status FROM nucleo_pedidos WHERE codigo=?", (p["codigo"],)).fetchone()[0],
                         banco.PEDIDO_ABERTO)
        item = self.conn.execute("SELECT * FROM nucleo_carregamento_itens").fetchone()
        self.assertEqual((item["service_id"], item["motivo"], item["observacao"]), (p["service_id"], "Outros", "caixa molhada"))
        self.assertIsNotNone(item["removido_em"])
        self.assertIsNone(item["carregamento_id"])
        self.assertEqual(self.conn.execute("SELECT total_paradas FROM nucleo_rotas WHERE id=?", (self.rota["id"],)).fetchone()[0], 2)

    def test_repetir_nao_chama_de_novo(self):
        p, tirar = self._paradas()[0], _TirarFalso()
        self._tirar(p, tirar)
        p = self.conn.execute("SELECT * FROM nucleo_paradas WHERE id=?", (p["id"],)).fetchone()
        r = self._tirar(p, tirar)
        self.assertEqual((r["ok"], r["ja_removida"], tirar.chamadas), (True, True, [p["id"]]))

    def test_falha_nao_grava_nada(self):
        p = self._paradas()[0]
        r = self._tirar(p, _TirarFalso(falhas={p["id"]: "Vuupt ocupada"}))
        self.assertEqual((r["ok"], r["erro"]), (False, "Vuupt ocupada"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM nucleo_carregamento_itens").fetchone()[0], 0)
        self.assertEqual(self._paradas()[0]["situacao"], banco.PARADA_PENDENTE)

    def test_excecao_no_tirar_vira_erro(self):
        def quebra(*a, **k):
            raise RuntimeError("boom")
        r = self._tirar(self._paradas()[0], quebra)
        self.assertEqual((r["ok"], "boom" in r["erro"]), (False, True))

    def test_ultima_parada_de_rota_do_app_cancela_a_rota(self):
        for p in self._paradas():
            r = self._tirar(p)
        self.assertTrue(r["rota_cancelada"])
        self.assertEqual(self.conn.execute("SELECT status FROM nucleo_rotas WHERE id=?", (self.rota["id"],)).fetchone()[0],
                         banco.ROTA_CANCELADA)

    def test_padrao_nao_confere_o_motorista_e_audita_com_o_usuario(self):
        rota = self._rota(provedor=banco.PROVEDOR_VUUPT, vuupt_route_id=777)
        p = self._paradas(rota)[0]
        visto = {}
        def tirar_pedido(token, route_id, service_id, agent_id_esperado=None, interativo=False, tempo_esgotado=None):
            visto.update(agent=agent_id_esperado, interativo=interativo)
            return {"ok": True, "rota_cancelada": False, "rota_iniciada": False, "servico": {"code": p["codigo"]}}
        with mock.patch("edicao_rota.tirar_pedido", tirar_pedido, create=True), \
                mock.patch.object(carregamento, "_efeitos_no_painel") as efeitos:
            r = carregamento.tirar_parada_nao_carregada(self.conn, rota, p, "Não coube", None, usuario="galpao:Ana")
        self.assertTrue(r["ok"])
        self.assertEqual(visto, {"agent": None, "interativo": True})
        self.assertEqual(efeitos.call_args.kwargs.get("usuario") or efeitos.call_args.args[-1], "galpao:Ana")

    def test_homologacao_simula_sem_chamar_a_vuupt(self):
        rota = self._rota(provedor=banco.PROVEDOR_VUUPT, vuupt_route_id=778)
        p = self._paradas(rota)[0]
        with mock.patch("homologacao.ambiente.homolog_ativo", return_value=True), \
                mock.patch("homologacao.registro.registrar_envio") as registro, \
                mock.patch("edicao_rota.tirar_pedido", side_effect=AssertionError("nao era pra chamar"), create=True):
            r = carregamento.tirar_parada_nao_carregada(self.conn, rota, p, "Não coube", None, usuario="galpao:Ana")
        self.assertTrue(r["ok"])
        self.assertEqual(registro.call_count, 1)
        self.assertEqual(self._paradas(rota)[0]["situacao"], banco.PARADA_CANCELADA)
```

  (Se `mock.patch("edicao_rota.tirar_pedido", ...)` não resolver porque `edicao_rota` ainda não foi importado, importar no teste com o mesmo `sys.path` que `_tirar_da_vuupt_ou_local` usa: `roteirizacao/`.)

- [ ] **Step 2: Rodar e ver falhar**

Run (raiz): `py -3.11 -m unittest nucleo.test_carregamento.TestTirarParadaNaoCarregada -v`
Expected: `AttributeError: module 'nucleo.carregamento' has no attribute 'tirar_parada_nao_carregada'`.

- [ ] **Step 3: Implementar.** Extrair de `confirmar` os efeitos locais de uma remoção (linhas que vão do `UPDATE nucleo_paradas ... CANCELADA` até o `marcar_aberto_por_service_ids`) para `_gravar_efeitos_da_remocao(conn, rota, parada, motivo, observacao, resultado, replica) -> bool` (devolve se a rota foi cancelada), e fazer `confirmar` chamá-la no mesmo ponto. `tirar_parada_nao_carregada` usa a mesma função.

- [ ] **Step 4: Rodar e ver passar**

Run: `py -3.11 -m unittest nucleo.test_carregamento -v`
Expected: OK, com todos os testes antigos do checklist.

- [ ] **Step 5: Commit**

```bash
git add nucleo/carregamento.py nucleo/test_carregamento.py
git commit -m "Núcleo: tirar parada não carregada vira função pública (reuso do checklist pela bipagem do galpão; simulada na homologação)"
```

---

### Task 2: Dados — tabelas, chaves e leitura da rota

**Files:**
- Create: `painel_agentes/expedicao_carregamento.py`
- Create: `painel_agentes/test_expedicao_carregamento.py`

**Interfaces:**
- Consumes: `nucleo.banco` (`conectar`, constantes de status), `nucleo.carregamento._veiculo(conn, agent_id) -> (placa, tipo)`, `nucleo.normalizacao.normalizar_codigo`, `expedicao_volumes` (`garantir_tabela`, tabela `expedicao_volumes`), `wms.DB_PATH`, `wms.ErroWMS`.
- Produces:
  - `config_bipagem(config: dict | None) -> {"ativo": bool, "avisar": bool}` — de `expedicao.carregamento_bipado.{ativo, avisar_saida_sem_conferencia}`; `avisar` só é verdadeiro com `ativo`.
  - `garantir_tabelas(conn) -> None`; `conectar(caminho=None)` = `nucleo.banco.conectar(caminho or wms.DB_PATH)` + `expedicao_volumes.garantir_tabela` + `garantir_tabelas` + commit.
  - `pedidos_da_parada(codigo) -> list[str] | None` — códigos base `PS-<n>`; `None` = fora da conferência.
  - `motivo_fora(codigo) -> str | None` — `"canhoto"` (algum pedaço termina em `-C<n>` e nenhum é pedido), `"coleta"` (nada é pedido), `None`.
  - `rotas_para_carregar(conn, hoje: date | None = None) -> list[dict]` — `{"rota_id", "nome", "data_rota", "motorista", "placa", "paradas", "caixas_esperadas", "caixas_bipadas", "estado"}`, ordenado por `data_rota`, `motorista`.
  - `painel_da_rota(conn, rota_id, hoje=None) -> dict`:
    ```
    {"rota": {"rota_id", "nome", "data_rota", "motorista", "placa", "status", "somente_leitura": bool, "motivo_leitura": str},
     "estado": <estado do carregamento>, "fechado_em", "fechado_por",
     "paradas": [{"service_id", "ordem", "codigo", "destinatario", "embarcador", "situacao", "fora": None|"coleta"|"canhoto",
                  "nao_carregado": None | {"motivo", "observacao", "operador"},
                  "pedidos": [{"codigo", "situacao", "total": int | None, "bipadas": int,
                               "caixas": [{"numero", "bipada": bool, "origem": None|"BIPE"|"DIGITADO", "operador", "bipado_em"}],
                               "sem_etiqueta": None | {"caixas", "operador", "marcado_em"}}]}],
     "totais": {"paradas", "paradas_resolvidas", "caixas_esperadas", "caixas_bipadas", "caixas_digitadas",
                "pedidos_sem_etiqueta", "paradas_nao_carregadas", "todas_nao_carregadas": bool}}
    ```
    Rota que não existe → `ErroWMS("Rota nao encontrada.")`.
  - `estado_da_rota(conn, rota_id) -> dict` — `{"estado", "caixas_esperadas", "caixas_bipadas", "caixas_digitadas", "pedidos_sem_etiqueta", "paradas_nao_carregadas", "faltam": <paradas pendentes>}`.
  - `carregamento_conferido(conn, rota_id) -> bool` — `estado == "CONFERIDO"` (o que a etapa 3 vai consultar).

Tabelas:

```sql
CREATE TABLE IF NOT EXISTS expedicao_carregamentos (
    rota_id        INTEGER PRIMARY KEY,           -- nucleo_rotas.id
    estado         TEXT NOT NULL DEFAULT 'ABERTO', -- ABERTO | FECHADO
    aberto_em      TEXT NOT NULL,
    aberto_por     TEXT NOT NULL DEFAULT '',
    fechado_em     TEXT,
    fechado_por    TEXT,
    caixas_bipadas INTEGER NOT NULL DEFAULT 0,
    caixas_digitadas INTEGER NOT NULL DEFAULT 0,
    pedidos_sem_etiqueta INTEGER NOT NULL DEFAULT 0,
    paradas_nao_carregadas INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS expedicao_carregamento_bipes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    rota_id      INTEGER NOT NULL,
    id_caixa     TEXT NOT NULL,                   -- expedicao_volumes.id_caixa
    codigo       TEXT NOT NULL,                   -- pedido base
    numero       INTEGER NOT NULL,
    service_id   INTEGER,
    origem       TEXT NOT NULL DEFAULT 'BIPE',    -- BIPE | DIGITADO
    operador     TEXT NOT NULL DEFAULT '',
    bipado_em    TEXT NOT NULL,
    desfeito_em  TEXT,
    desfeito_por TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_exp_carreg_bipes_ativo
    ON expedicao_carregamento_bipes (rota_id, id_caixa) WHERE desfeito_em IS NULL;
CREATE TABLE IF NOT EXISTS expedicao_carregamento_marcas (
    rota_id     INTEGER NOT NULL,
    service_id  INTEGER NOT NULL,
    codigo      TEXT NOT NULL DEFAULT '',         -- pedido base (SEM_ETIQUETA) ou '' (NAO_CARREGADO, da parada)
    situacao    TEXT NOT NULL,                    -- SEM_ETIQUETA | NAO_CARREGADO
    caixas      INTEGER,
    motivo      TEXT,
    observacao  TEXT,
    operador    TEXT NOT NULL DEFAULT '',
    marcado_em  TEXT NOT NULL,
    removido_em TEXT,                             -- NAO_CARREGADO: quando saiu da rota
    PRIMARY KEY (rota_id, service_id, codigo)
);
CREATE TABLE IF NOT EXISTS expedicao_carregamento_avisos (
    rota_id    INTEGER PRIMARY KEY,
    avisado_em TEXT NOT NULL
);
```

**Ruling sobre a spec:** a spec fala em uma tabela "paradas" para o que é resolvido sem bipe. Aqui "carregado sem etiqueta" é **por pedido** e "não carregado" é **por parada** (o Review Focus 5 exige isso), por isso a tabela chama `expedicao_carregamento_marcas` e tem `codigo` na chave.

Regras de leitura:
- Rota carregável: `data_rota` em (hoje, amanhã) e `status` em (`PLANEJADA`, `ACEITA`). Fora disso `somente_leitura = True` com `motivo_leitura`: `"Essa rota ja saiu: so consulta."` (`EM_ROTA`/`CONCLUIDA`), `"Rota cancelada."`, `"Rota de outro dia: so consulta."`.
- Paradas: `nucleo_paradas` da rota com `situacao <> 'CANCELADA'`, por `ordem`. `destinatario` = `destinatario_nome`, `embarcador` = `remetente_nome`.
- `pedidos_da_parada`: separa por vírgula, normaliza cada pedaço; pedaço que casa `^PS-?(\d+)((?:-[RC]\d+)*)$`: último sufixo `-C<n>` → descartado (recoleta de canhoto); senão → `PS-<n>`. Lista vazia → `None`.
- Caixas esperadas do pedido: linhas ativas de `expedicao_volumes` (`anulado_em IS NULL`) do código. Bipe conta se `desfeito_em IS NULL` **e** o `id_caixa` ainda é ativo.
- Situação do pedido: marca `SEM_ETIQUETA` → `CONFIRMADO_SEM_ETIQUETA` (vale mesmo que o pedido tenha sido etiquetado depois); sem conjunto ativo → `SEM_ETIQUETA`; todas as ativas bipadas → `COMPLETO`; senão `FALTAM`.
- Situação da parada: `fora` → `FORA`; marca `NAO_CARREGADO` → `NAO_CARREGADA`; todos os pedidos `COMPLETO`/`CONFIRMADO_SEM_ETIQUETA` → `CARREGADA`; senão `PENDENTE`.
- Estado do carregamento: sem linha em `expedicao_carregamentos` → `SEM_CONFERENCIA`; `ABERTO` → `CARREGANDO`; `FECHADO` e nenhuma parada `PENDENTE` → `CONFERIDO`; `FECHADO` com parada `PENDENTE` → `PENDENTE`.
- `totais.paradas` e `paradas_resolvidas` não contam parada `FORA`. `paradas_nao_carregadas` conta as marcas `NAO_CARREGADO` da rota (inclusive as que já saíram). `todas_nao_carregadas` = há parada de pedido, todas estão `NAO_CARREGADA` e não sobra parada `FORA` (ou seja: fechando, a rota fica vazia e é cancelada).

- [ ] **Step 1: Escrever os testes que falham** em `test_expedicao_carregamento.py` (cabeçalho e `sys.path` como `test_expedicao_volumes.py`):

```python
import wms
import wms_separacao as sep
import expedicao_carregamento as ec
import expedicao_volumes as ev
from nucleo import banco

HOJE = date(2026, 11, 30)
ANA, BIA = {"id": "1", "nome": "Ana"}, {"id": "2", "nome": "Bia"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        sep.conectar(self.db).close()        # tabelas do galpao (fila de impressao que o etiquetar usa); em producao ja existem
        self.conn = ec.conectar(self.db)
        self.addCleanup(self.conn.close)
        self.rota = self.nova_rota("João Silva", 10)

    def nova_rota(self, motorista, agent_id, data="2026-11-30", status="ACEITA", provedor="APP", vuupt=None, rascunho=None):
        cur = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, nome, agent_id, motorista_nome, status, provedor, vuupt_route_id, rascunho_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (data, f"Rota {motorista}", agent_id, motorista, status, provedor, vuupt, rascunho))
        self.conn.commit()
        return cur.lastrowid

    def parada(self, service_id, codigo, ordem=None, rota_id=None, dest="Mercado Bom", emb="FABENNE"):
        self.conn.execute(
            "INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, destinatario_nome, remetente_nome) VALUES (?,?,?,?,?,?)",
            (rota_id or self.rota, ordem or service_id, service_id, codigo, dest, emb))
        self.conn.execute("INSERT OR REPLACE INTO nucleo_pedidos (codigo, vuupt_service_id, status) VALUES (?, ?, 'EM_ROTA')",
                          (codigo, service_id))
        self.conn.commit()

    def etiquetar(self, codigo, total):
        """Etiqueta o pedido e devolve os QRs das caixas, na ordem 1..total."""
        ev.etiquetar(self.conn, codigo, total, ANA, confirmado=True)
        return [ev.conteudo_qr(r["codigo"], r["numero"], r["total"], r["id_caixa"]) for r in self.conn.execute(
            "SELECT * FROM expedicao_volumes WHERE codigo = ? AND anulado_em IS NULL ORDER BY numero", (ev.codigo_base(codigo),))]

    def painel(self, rota_id=None):
        return ec.painel_da_rota(self.conn, rota_id or self.rota, hoje=HOJE)


class TestConfigETabelas(Base):
    def test_chaves_desligadas_por_padrao(self):
        self.assertEqual(ec.config_bipagem({}), {"ativo": False, "avisar": False})
        self.assertEqual(ec.config_bipagem({"expedicao": {"carregamento_bipado": {"ativo": True}}}), {"ativo": True, "avisar": False})
        self.assertEqual(ec.config_bipagem({"expedicao": {"carregamento_bipado": {"avisar_saida_sem_conferencia": True}}}),
                         {"ativo": False, "avisar": False})          # aviso so com a tela ligada
        self.assertEqual(ec.config_bipagem({"expedicao": {"carregamento_bipado": {"ativo": True, "avisar_saida_sem_conferencia": True}}}),
                         {"ativo": True, "avisar": True})

    def test_tabelas_criadas(self):
        nomes = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master")}
        self.assertTrue({"expedicao_carregamentos", "expedicao_carregamento_bipes", "expedicao_carregamento_marcas",
                         "expedicao_carregamento_avisos", "idx_exp_carreg_bipes_ativo"} <= nomes)


class TestPedidosDaParada(Base):
    def test_codigos(self):
        self.assertEqual(ec.pedidos_da_parada("#PS-45352"), ["PS-45352"])
        self.assertEqual(ec.pedidos_da_parada("PS-1-R2"), ["PS-1"])
        self.assertEqual(ec.pedidos_da_parada("#PS-1, PS-2-R1"), ["PS-1", "PS-2"])
        self.assertEqual(ec.pedidos_da_parada("PS-1, PS-2-C1"), ["PS-1"])
        self.assertIsNone(ec.pedidos_da_parada("PS-9-C1"))
        self.assertIsNone(ec.pedidos_da_parada("PS-9-R1-C1"))
        self.assertIsNone(ec.pedidos_da_parada("COLETA QUATRO ESTRELAS"))
        self.assertIsNone(ec.pedidos_da_parada(None))
        self.assertEqual((ec.motivo_fora("PS-9-C1"), ec.motivo_fora("COLETA QUATRO ESTRELAS"), ec.motivo_fora("PS-9")),
                         ("canhoto", "coleta", None))


class TestLeituraDaRota(Base):
    def test_painel_sem_nada_feito(self):
        self.parada(1, "#PS-1"); self.parada(2, "PS-2, PS-3"); self.parada(3, "COLETA QUATRO ESTRELAS"); self.parada(4, "PS-4-C1")
        self.etiquetar("PS-1", 2); self.etiquetar("PS-2", 1)
        p = self.painel()
        self.assertEqual((p["estado"], p["rota"]["motorista"], p["rota"]["placa"], p["rota"]["somente_leitura"]),
                         ("SEM_CONFERENCIA", "João Silva", None, False))
        self.assertEqual([(x["service_id"], x["situacao"], x["fora"]) for x in p["paradas"]],
                         [(1, "PENDENTE", None), (2, "PENDENTE", None), (3, "FORA", "coleta"), (4, "FORA", "canhoto")])
        self.assertEqual([(q["codigo"], q["situacao"], q["total"], q["bipadas"]) for q in p["paradas"][1]["pedidos"]],
                         [("PS-2", "FALTAM", 1, 0), ("PS-3", "SEM_ETIQUETA", None, 0)])
        t = p["totais"]
        self.assertEqual((t["paradas"], t["paradas_resolvidas"], t["caixas_esperadas"], t["caixas_bipadas"]), (2, 0, 3, 0))
        self.assertFalse(ec.carregamento_conferido(self.conn, self.rota))

    def test_placa_vem_do_cadastro_do_motorista(self):
        self.conn.execute("INSERT INTO motoristas (cpf, nome, pin_hash, pin_salt, agent_id, placa, tipo_veiculo) "
                          "VALUES ('1', 'João', 'h', 's', 10, 'ABC1D23', 'FIORINO')")
        self.conn.commit()
        self.assertEqual(self.painel()["rota"]["placa"], "ABC1D23")

    def test_parada_cancelada_some(self):
        self.parada(1, "PS-1"); self.parada(2, "PS-2")
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE service_id = 2")
        self.assertEqual([x["service_id"] for x in self.painel()["paradas"]], [1])

    def test_rotas_para_carregar_hoje_e_amanha_nao_iniciadas(self):
        self.parada(1, "PS-1")
        amanha = self.nova_rota("Bruno", 11, data="2026-12-01", status="PLANEJADA")
        self.nova_rota("Saiu", 12, status="EM_ROTA"); self.nova_rota("Cancelada", 13, status="CANCELADA")
        self.nova_rota("Depois", 14, data="2026-12-02"); self.nova_rota("Ontem", 15, data="2026-11-29")
        rotas = ec.rotas_para_carregar(self.conn, hoje=HOJE)
        self.assertEqual([(r["rota_id"], r["motorista"], r["estado"]) for r in rotas],
                         [(self.rota, "João Silva", "SEM_CONFERENCIA"), (amanha, "Bruno", "SEM_CONFERENCIA")])
        self.assertEqual(rotas[0]["paradas"], 1)

    def test_rota_que_ja_saiu_e_somente_leitura(self):
        saiu = self.nova_rota("Saiu", 12, status="EM_ROTA")
        r = self.painel(saiu)["rota"]
        self.assertEqual((r["somente_leitura"], r["motivo_leitura"]), (True, "Essa rota ja saiu: so consulta."))
        with self.assertRaisesRegex(wms.ErroWMS, "Rota nao encontrada"):
            self.painel(99999)
```

- [ ] **Step 2: Rodar e ver falhar**

Run (em `painel_agentes/`): `py -3.11 -m unittest test_expedicao_carregamento -v`
Expected: `No module named 'expedicao_carregamento'`.

- [ ] **Step 3: Implementar** o módulo com as funções da interface e as regras de leitura acima. Uma função interna `_montar(conn, rota_id, hoje)` calcula tudo de uma vez; `painel_da_rota`, `estado_da_rota` e `rotas_para_carregar` saem dela.

- [ ] **Step 4: Rodar e ver passar**

Run: `py -3.11 -m unittest test_expedicao_carregamento test_expedicao_volumes -v`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add painel_agentes/expedicao_carregamento.py painel_agentes/test_expedicao_carregamento.py
git commit -m "Galpão: tabelas e leitura da rota pra bipagem do carregamento (paradas, pedidos, caixas esperadas, estado)"
```

---

### Task 3: Bipar, digitar a caixa e desfazer

**Files:**
- Modify: `painel_agentes/expedicao_carregamento.py`, `painel_agentes/test_expedicao_carregamento.py`

**Interfaces:**
- Consumes: Task 2; `wms_separacao._tx(conn)` (transação `BEGIN IMMEDIATE`), `wms_separacao._op(operador) -> (id, nome)`, `wms.agora()`.
- Produces (recusa = `wms.ErroWMS` com a mensagem; todas exigem rota carregável e carregamento não `FECHADO`):
  - `bipar(conn, rota_id, texto, operador, hoje=None) -> {"codigo", "numero", "total", "bipadas", "service_id", "pedido_completo": bool}`
  - `digitar_caixa(conn, rota_id, codigo, numero, operador, hoje=None) -> <mesmo formato>` — grava `origem='DIGITADO'`
  - `desfazer_bipe(conn, rota_id, codigo, operador, numero=None, hoje=None) -> {"desfeitos": int}`
  - A primeira ação que grava cria a linha de `expedicao_carregamentos` (`ABERTO`, `aberto_por`).

Mensagens exatas (sem acento; `{quem}` = operador e hora `HH:MM` do bipe anterior):

| Situação | Mensagem |
|---|---|
| rota somente leitura | o `motivo_leitura` da rota |
| carregamento fechado | `Carregamento fechado. Toque em Reabrir pra continuar.` |
| texto não é `FV\|...` | `Isso nao e etiqueta de caixa.` |
| `FV\|...` de 4 campos | `Etiqueta sem identificacao da caixa (antiga): confirme o pedido a mao.` |
| id não existe ou não é do PS do texto | `Etiqueta nao reconhecida. Reimprima a etiqueta do pedido.` |
| caixa anulada | `Etiqueta antiga do {codigo}: o total de caixas mudou. Use a etiqueta nova.` |
| pedido em outra rota de hoje/amanhã ainda não saída | `Essa caixa e da rota de {motorista}, nao desta.` |
| pedido em rota nenhuma | `{codigo} nao esta nesta rota.` |
| parada marcada não carregada | `{codigo} esta como nao carregado. Desfaca a marcacao antes de bipar.` |
| pedido confirmado sem etiqueta | `{codigo} foi confirmado sem etiqueta. Desfaca a confirmacao antes de bipar.` |
| caixa já bipada nesta rota | `Caixa {n} do {codigo} ja foi bipada ({quem}).` |
| `digitar_caixa`: pedido sem etiqueta | `{codigo} nao tem etiqueta: use Carregado sem etiqueta.` |
| `digitar_caixa`: número fora de 1..total | `{codigo} tem {total} caixas: a caixa {numero} nao existe.` |
| `desfazer_bipe` sem nada a desfazer | `Nenhuma caixa bipada do {codigo} nesta rota.` |

- [ ] **Step 1: Escrever os testes que falham**

```python
class TestBipar(Base):
    def setUp(self):
        super().setUp()
        self.parada(1, "PS-1"); self.parada(2, "PS-2, PS-3")
        self.qr1 = self.etiquetar("PS-1", 2); self.qr2 = self.etiquetar("PS-2", 1)

    def bipar(self, texto, op=ANA, rota=None):
        return ec.bipar(self.conn, rota or self.rota, texto, op, hoje=HOJE)

    def test_bipe_certo_conta_e_abre_o_carregamento(self):
        r = self.bipar(self.qr1[0])
        self.assertEqual((r["codigo"], r["numero"], r["total"], r["bipadas"], r["service_id"], r["pedido_completo"]),
                         ("PS-1", 1, 2, 1, 1, False))
        self.assertTrue(self.bipar(self.qr1[1])["pedido_completo"])
        p = self.painel()
        self.assertEqual((p["estado"], p["paradas"][0]["situacao"], p["totais"]["caixas_bipadas"]), ("CARREGANDO", "CARREGADA", 2))
        c = self.conn.execute("SELECT estado, aberto_por FROM expedicao_carregamentos WHERE rota_id = ?", (self.rota,)).fetchone()
        self.assertEqual(tuple(c), ("ABERTO", "Ana"))

    def test_recusas_com_o_motivo(self):
        outra = self.nova_rota("Bruno", 11)
        self.parada(9, "PS-9", rota_id=outra); qr9 = self.etiquetar("PS-9", 1)
        solto = self.etiquetar("PS-50", 1)
        self.bipar(self.qr1[0])
        casos = [(self.qr1[0], r"Caixa 1 do PS-1 ja foi bipada \(Ana"), (qr9[0], "Essa caixa e da rota de Bruno, nao desta."),
                 (solto[0], "PS-50 nao esta nesta rota."), ("7891234567890", "Isso nao e etiqueta de caixa."),
                 ("FV|PS-1|1|2", "Etiqueta sem identificacao da caixa"), ("FV|PS-1|1|2|ZZZZZZZZ", "Etiqueta nao reconhecida"),
                 (self.qr1[1].replace("PS-1|", "PS-2|"), "Etiqueta nao reconhecida")]
        for texto, erro in casos:
            with self.assertRaisesRegex(wms.ErroWMS, erro, msg=texto):
                self.bipar(texto)
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 1)

    def test_etiqueta_anulada_e_bipes_antigos_deixam_de_contar(self):
        self.bipar(self.qr1[0])
        novas = self.etiquetar("PS-1", 3)                      # total trocado: as 2 antigas foram anuladas
        with self.assertRaisesRegex(wms.ErroWMS, "Etiqueta antiga do PS-1"):
            self.bipar(self.qr1[1])
        q = self.painel()["paradas"][0]["pedidos"][0]
        self.assertEqual((q["total"], q["bipadas"], q["situacao"]), (3, 0, "FALTAM"))
        self.assertEqual(self.bipar(novas[0])["bipadas"], 1)

    def test_reentrega_usa_a_mesma_caixa_em_outra_rota_de_outro_dia(self):
        self.bipar(self.qr1[0])
        self.conn.execute("UPDATE nucleo_rotas SET data_rota = '2026-11-28', status = 'CONCLUIDA' WHERE id = ?", (self.rota,))
        nova = self.nova_rota("Bruno", 11)
        self.parada(7, "PS-1-R1", rota_id=nova)
        self.assertEqual(self.bipar(self.qr1[0], rota=nova)["bipadas"], 1)

    def test_duas_conexoes_bipando_a_mesma_caixa(self):
        outra = ec.conectar(self.db); self.addCleanup(outra.close)
        ec.bipar(self.conn, self.rota, self.qr1[0], ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "ja foi bipada"):
            ec.bipar(outra, self.rota, self.qr1[0], BIA, hoje=HOJE)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamento_bipes WHERE desfeito_em IS NULL").fetchone()[0], 1)

    def test_rota_que_ja_saiu_so_consulta(self):
        self.bipar(self.qr1[0])
        self.conn.execute("UPDATE nucleo_rotas SET status = 'EM_ROTA' WHERE id = ?", (self.rota,)); self.conn.commit()
        with self.assertRaisesRegex(wms.ErroWMS, "Essa rota ja saiu"):
            self.bipar(self.qr1[1])
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 1)        # o que foi bipado fica

    def test_digitar_caixa(self):
        r = ec.digitar_caixa(self.conn, self.rota, "ps-1", 2, ANA, hoje=HOJE)
        self.assertEqual((r["numero"], r["bipadas"]), (2, 1))
        self.assertEqual(self.painel()["totais"]["caixas_digitadas"], 1)
        for numero, erro in ((2, "ja foi bipada"), (3, "PS-1 tem 2 caixas: a caixa 3 nao existe"), ("x", "caixa x nao existe")):
            with self.assertRaisesRegex(wms.ErroWMS, erro):
                ec.digitar_caixa(self.conn, self.rota, "PS-1", numero, ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "PS-3 nao tem etiqueta"):
            ec.digitar_caixa(self.conn, self.rota, "PS-3", 1, ANA, hoje=HOJE)

    def test_desfazer_uma_e_todas(self):
        self.bipar(self.qr1[0]); self.bipar(self.qr1[1])
        self.assertEqual(ec.desfazer_bipe(self.conn, self.rota, "PS-1", BIA, numero=2, hoje=HOJE), {"desfeitos": 1})
        self.assertEqual(self.bipar(self.qr1[1])["bipadas"], 2)             # da pra bipar de novo
        self.assertEqual(ec.desfazer_bipe(self.conn, self.rota, "PS-1", BIA, hoje=HOJE), {"desfeitos": 2})
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 0)
        desfeito = self.conn.execute("SELECT desfeito_por FROM expedicao_carregamento_bipes WHERE desfeito_em IS NOT NULL").fetchall()
        self.assertEqual({d[0] for d in desfeito}, {"Bia"})
        with self.assertRaisesRegex(wms.ErroWMS, "Nenhuma caixa bipada do PS-1"):
            ec.desfazer_bipe(self.conn, self.rota, "PS-1", BIA, hoje=HOJE)
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest test_expedicao_carregamento.TestBipar -v` → `AttributeError ... 'bipar'`.

- [ ] **Step 3: Implementar.** Toda a checagem e a gravação dentro de `_tx`; a corrida de dois celulares é decidida pelo índice único (`sqlite3.IntegrityError` → a mensagem de "ja foi bipada").

- [ ] **Step 4: Rodar e ver passar** — `py -3.11 -m unittest test_expedicao_carregamento -v` → OK.

- [ ] **Step 5: Commit**

```bash
git add painel_agentes/expedicao_carregamento.py painel_agentes/test_expedicao_carregamento.py
git commit -m "Galpão: bipar a caixa no carregamento (recusa com o motivo, caixa digitada, desfazer)"
```

---

### Task 4: Carregado sem etiqueta e não carregado

**Files:**
- Modify: `painel_agentes/expedicao_carregamento.py`, `painel_agentes/test_expedicao_carregamento.py`

**Interfaces:**
- Consumes: Tasks 2 e 3; `nucleo.carregamento.MOTIVOS_DESMARCAR`, `MOTIVO_OUTROS`.
- Produces (mesmas pré-condições de rota carregável e carregamento não fechado):
  - `confirmar_sem_etiqueta(conn, rota_id, service_id, codigo, caixas, operador, hoje=None) -> {"codigo", "caixas"}`
  - `marcar_nao_carregado(conn, rota_id, service_id, motivo, observacao, operador, hoje=None) -> {"pedidos": [codigos], "bipes_desfeitos": int}`
  - `desfazer_marca(conn, rota_id, service_id, operador, codigo="", hoje=None) -> {"desfeita": situacao}` — `codigo` vazio desfaz o "não carregado" da parada; com código desfaz o "sem etiqueta" do pedido.
  - `subiram_sem_etiqueta(conn, dias: int = 7) -> list[dict]` — `{"codigo", "caixas", "operador", "marcado_em", "rota_id", "motorista", "data_rota"}`, mais novos primeiro.

Regras e mensagens:
- `confirmar_sem_etiqueta`: `caixas` inteiro de 1 a 300 (`Informe quantas caixas subiram (1 a 300).`); o pedido tem de ser da parada (`{codigo} nao e desta parada.`); pedido com conjunto ativo → `{codigo} tem etiqueta: bipe as caixas.`; parada não carregada → `{codigo} esta como nao carregado. Desfaca a marcacao antes.` Repetir troca a quantidade.
- `marcar_nao_carregado`: motivo fora da lista → `Motivo invalido. Escolha: Não coube, Não Encontrado, Outros.`; "Outros" sem observação → `Descreva o motivo em Outros.`; parada `FORA` → `Essa parada nao tem caixa pra carregar.`; parada que não é da rota → `Parada nao encontrada nesta rota.` Efeitos: desfaz os bipes ativos de **todos** os pedidos da parada, apaga as marcas `SEM_ETIQUETA` dela e grava a marca `NAO_CARREGADO` (`removido_em` vazio).
- `desfazer_marca` de `NAO_CARREGADO` com `removido_em` preenchido → `{codigo da parada} ja saiu da rota. Pra voltar, fale com o escritorio.`

- [ ] **Step 1: Escrever os testes que falham**

```python
class TestMarcas(Base):
    def setUp(self):
        super().setUp()
        self.parada(1, "PS-1"); self.parada(2, "PS-2, PS-3"); self.parada(3, "COLETA QUATRO ESTRELAS")
        self.qr1 = self.etiquetar("PS-1", 2); self.qr2 = self.etiquetar("PS-2", 1)

    def test_parada_com_dois_pedidos(self):
        with self.assertRaisesRegex(wms.ErroWMS, "PS-2 tem etiqueta: bipe as caixas"):
            ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 1, ANA, hoje=HOJE)
        self.assertEqual(ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "ps-3", 4, ANA, hoje=HOJE), {"codigo": "PS-3", "caixas": 4})
        self.assertEqual(self.painel()["paradas"][1]["situacao"], "PENDENTE")          # falta bipar o PS-2
        ec.bipar(self.conn, self.rota, self.qr2[0], ANA, hoje=HOJE)
        p = self.painel()
        self.assertEqual((p["paradas"][1]["situacao"], p["totais"]["pedidos_sem_etiqueta"]), ("CARREGADA", 1))
        self.assertEqual(p["paradas"][1]["pedidos"][1]["sem_etiqueta"]["caixas"], 4)

    def test_sem_etiqueta_continua_valendo_se_etiquetarem_depois(self):
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 4, ANA, hoje=HOJE)
        self.etiquetar("PS-3", 4)
        self.assertEqual(self.painel()["paradas"][1]["pedidos"][1]["situacao"], "CONFIRMADO_SEM_ETIQUETA")

    def test_sem_etiqueta_entradas_ruins(self):
        for caixas in (0, 301, "x", None):
            with self.assertRaisesRegex(wms.ErroWMS, "Informe quantas caixas subiram"):
                ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", caixas, ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "PS-1 nao e desta parada"):
            ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-1", 1, ANA, hoje=HOJE)

    def test_nao_carregado_desfaz_os_bipes_e_resolve_a_parada(self):
        ec.bipar(self.conn, self.rota, self.qr2[0], ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 4, ANA, hoje=HOJE)
        r = ec.marcar_nao_carregado(self.conn, self.rota, 2, "Não coube", None, BIA, hoje=HOJE)
        self.assertEqual(r, {"pedidos": ["PS-2", "PS-3"], "bipes_desfeitos": 1})
        par = self.painel()["paradas"][1]
        self.assertEqual((par["situacao"], par["nao_carregado"]["motivo"], par["nao_carregado"]["operador"]),
                         ("NAO_CARREGADA", "Não coube", "Bia"))
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 0)
        with self.assertRaisesRegex(wms.ErroWMS, "PS-2 esta como nao carregado"):
            ec.bipar(self.conn, self.rota, self.qr2[0], ANA, hoje=HOJE)
        self.assertEqual(ec.desfazer_marca(self.conn, self.rota, 2, BIA, hoje=HOJE), {"desfeita": "NAO_CARREGADO"})
        self.assertEqual(self.painel()["paradas"][1]["situacao"], "PENDENTE")

    def test_nao_carregado_entradas_ruins(self):
        casos = [(2, "Quebrou", None, "Motivo invalido"), (2, "Outros", "  ", "Descreva o motivo em Outros"),
                 (3, "Não coube", None, "Essa parada nao tem caixa pra carregar"), (99, "Não coube", None, "Parada nao encontrada nesta rota")]
        for service_id, motivo, obs, erro in casos:
            with self.assertRaisesRegex(wms.ErroWMS, erro):
                ec.marcar_nao_carregado(self.conn, self.rota, service_id, motivo, obs, ANA, hoje=HOJE)

    def test_subiram_sem_etiqueta(self):
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 4, ANA, hoje=HOJE)
        lista = ec.subiram_sem_etiqueta(self.conn)
        self.assertEqual([(x["codigo"], x["caixas"], x["operador"], x["motorista"]) for x in lista], [("PS-3", 4, "Ana", "João Silva")])
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest test_expedicao_carregamento.TestMarcas -v` → `AttributeError`.
- [ ] **Step 3: Implementar** as quatro funções com as regras acima.
- [ ] **Step 4: Rodar e ver passar** — `py -3.11 -m unittest test_expedicao_carregamento -v` → OK.
- [ ] **Step 5: Commit**

```bash
git add painel_agentes/expedicao_carregamento.py painel_agentes/test_expedicao_carregamento.py
git commit -m "Galpão: carregado sem etiqueta (por pedido) e não carregado (por parada) na bipagem do carregamento"
```

---

### Task 5: Fechar, reabrir e rota reenviada

**Files:**
- Modify: `painel_agentes/expedicao_carregamento.py`, `painel_agentes/test_expedicao_carregamento.py`

**Interfaces:**
- Consumes: Tasks 1 a 4; `nucleo.carregamento.tirar_parada_nao_carregada(conn, rota, parada, motivo, observacao, *, usuario, tirar=None)`.
- Produces:
  - `fechar(conn, rota_id, operador, *, tirar=None, hoje=None) -> dict`
    - parada pendente → `{"ok": False, "pendentes": [{"service_id", "codigo", "falta": str}]}` (ex.: `"PS-2: faltam 1 de 3 caixas"`, `"PS-3 sem etiqueta: confirme ou marque nao carregado"`), nada muda;
    - retirada falhou → `{"ok": False, "falhas": [{"service_id", "codigo", "erro"}], "removidos": [service_ids]}`, carregamento continua `ABERTO`; falha com `vuupt_indisponivel` interrompe as demais (entram em `falhas` com o mesmo erro);
    - sucesso → `{"ok": True, "estado": "CONFERIDO", "rota_cancelada": bool, "totais": {...}}`, grava `FECHADO`, `fechado_em/por` e os quatro totais. `usuario` da retirada = `f"galpao:{nome}"`.
    - já fechado e conferido → devolve o mesmo sucesso sem fazer nada.
  - `reabrir(conn, rota_id, operador, hoje=None) -> {"estado": "CARREGANDO"}` — só rota carregável; carregamento que não está fechado → `Carregamento ja esta aberto.`
  - Herança: ao ler uma rota **sem** linha em `expedicao_carregamentos` e com `rascunho_id`, se existir rota `CANCELADA` com o mesmo `rascunho_id` que tenha carregamento, bipes e marcas passam para a rota nova (a mais recente, se houver mais de uma) e o estado é mantido. Rota sem `rascunho_id` não herda.

- [ ] **Step 1: Escrever os testes que falham**

```python
class _Tirar:
    def __init__(self, falhas=None):
        self.chamadas, self.falhas = [], dict(falhas or {})
    def __call__(self, rota, parada, motivo, observacao, **_kw):
        self.chamadas.append(parada["service_id"])
        if parada["service_id"] in self.falhas:
            return {"ok": False, **self.falhas[parada["service_id"]]}
        return {"ok": True, "rota_cancelada": False, "rota_iniciada": False}


class TestFechar(Base):
    def setUp(self):
        super().setUp()
        self.parada(1, "PS-1"); self.parada(2, "PS-2"); self.parada(3, "PS-3"); self.parada(4, "COLETA QUATRO ESTRELAS")
        self.qr1 = self.etiquetar("PS-1", 2)

    def resolver_tudo(self):
        for qr in self.qr1:
            ec.bipar(self.conn, self.rota, qr, ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 3, ANA, hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 3, "Não coube", None, ANA, hoje=HOJE)

    def test_nao_fecha_com_pendencia(self):
        ec.bipar(self.conn, self.rota, self.qr1[0], ANA, hoje=HOJE)
        r = ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.assertFalse(r["ok"])
        self.assertEqual([(p["service_id"], p["falta"]) for p in r["pendentes"]],
                         [(1, "PS-1: faltam 1 de 2 caixas"), (2, "PS-2 sem etiqueta: confirme ou marque nao carregado"),
                          (3, "PS-3 sem etiqueta: confirme ou marque nao carregado")])
        self.assertEqual(self.painel()["estado"], "CARREGANDO")

    def test_fecha_tira_os_nao_carregados_e_grava_os_totais(self):
        self.resolver_tudo()
        tirar = _Tirar()
        r = ec.fechar(self.conn, self.rota, BIA, tirar=tirar, hoje=HOJE)
        self.assertEqual((r["ok"], r["estado"], r["rota_cancelada"], tirar.chamadas), (True, "CONFERIDO", False, [3]))
        c = self.conn.execute("SELECT * FROM expedicao_carregamentos WHERE rota_id = ?", (self.rota,)).fetchone()
        self.assertEqual((c["estado"], c["fechado_por"], c["caixas_bipadas"], c["caixas_digitadas"], c["pedidos_sem_etiqueta"],
                          c["paradas_nao_carregadas"]), ("FECHADO", "Bia", 2, 0, 1, 1))
        self.assertEqual(self.conn.execute("SELECT situacao FROM nucleo_paradas WHERE service_id = 3").fetchone()[0], "CANCELADA")
        self.assertIsNotNone(self.conn.execute("SELECT removido_em FROM nucleo_carregamento_itens WHERE service_id = 3").fetchone()[0])
        self.assertTrue(ec.carregamento_conferido(self.conn, self.rota))
        self.assertEqual(ec.fechar(self.conn, self.rota, BIA, tirar=tirar, hoje=HOJE)["ok"], True)   # repetir nao tira de novo
        self.assertEqual(tirar.chamadas, [3])
        with self.assertRaisesRegex(wms.ErroWMS, "Carregamento fechado"):
            ec.bipar(self.conn, self.rota, self.qr1[0], ANA, hoje=HOJE)

    def test_fechar_com_falha_repete_so_o_que_falta(self):
        self.resolver_tudo()
        ec.desfazer_marca(self.conn, self.rota, 2, ANA, codigo="PS-2", hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 2, "Não Encontrado", None, ANA, hoje=HOJE)
        falha = _Tirar(falhas={3: {"erro": "Vuupt ocupada, tente de novo.", "vuupt_indisponivel": True}})
        r = ec.fechar(self.conn, self.rota, ANA, tirar=falha, hoje=HOJE)
        self.assertEqual((r["ok"], r["removidos"], [f["service_id"] for f in r["falhas"]]), (False, [2], [3]))
        self.assertEqual(self.painel()["estado"], "CARREGANDO")
        ok = _Tirar()
        self.assertTrue(ec.fechar(self.conn, self.rota, ANA, tirar=ok, hoje=HOJE)["ok"])
        self.assertEqual(ok.chamadas, [3])                       # a 2 ja tinha saido

    def test_vuupt_fora_interrompe_as_demais(self):
        self.resolver_tudo()
        ec.desfazer_marca(self.conn, self.rota, 2, ANA, codigo="PS-2", hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 2, "Não Encontrado", None, ANA, hoje=HOJE)
        fora = _Tirar(falhas={2: {"erro": "Vuupt sem resposta.", "vuupt_indisponivel": True}})
        r = ec.fechar(self.conn, self.rota, ANA, tirar=fora, hoje=HOJE)
        self.assertEqual((fora.chamadas, [f["service_id"] for f in r["falhas"]]), ([2], [2, 3]))

    def test_tudo_nao_carregado_cancela_a_rota(self):
        for sid in (1, 2, 3):
            ec.marcar_nao_carregado(self.conn, self.rota, sid, "Não coube", None, ANA, hoje=HOJE)
        self.assertFalse(self.painel()["totais"]["todas_nao_carregadas"])     # a coleta (parada 4) continua na rota
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE service_id = 4"); self.conn.commit()
        self.assertTrue(self.painel()["totais"]["todas_nao_carregadas"])
        r = ec.fechar(self.conn, self.rota, ANA, hoje=HOJE)           # rota do app: retirada local de verdade
        self.assertEqual((r["ok"], r["rota_cancelada"]), (True, True))

    def test_reabrir(self):
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.assertEqual(ec.reabrir(self.conn, self.rota, BIA, hoje=HOJE), {"estado": "CARREGANDO"})
        with self.assertRaisesRegex(wms.ErroWMS, "ja saiu da rota"):
            ec.desfazer_marca(self.conn, self.rota, 3, ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "Carregamento ja esta aberto"):
            ec.reabrir(self.conn, self.rota, BIA, hoje=HOJE)

    def test_fechado_vira_pendente_quando_a_rota_muda(self):
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.parada(8, "PS-8")                                              # escritorio incluiu um pedido
        e = ec.estado_da_rota(self.conn, self.rota)
        self.assertEqual((e["estado"], e["faltam"]), ("PENDENTE", 1))
        self.assertFalse(ec.carregamento_conferido(self.conn, self.rota))
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE service_id = 8"); self.conn.commit()
        self.etiquetar("PS-1", 3)                                           # total trocado depois de bipado
        self.assertEqual(ec.estado_da_rota(self.conn, self.rota)["estado"], "PENDENTE")

    def test_rota_cancelada_e_reenviada_herda_o_carregamento(self):
        self.conn.execute("UPDATE nucleo_rotas SET rascunho_id = 55 WHERE id = ?", (self.rota,))
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CANCELADA' WHERE id = ?", (self.rota,))
        nova = self.nova_rota("Bruno", 11, rascunho=55)
        self.parada(1, "PS-1", rota_id=nova); self.parada(2, "PS-2", rota_id=nova)
        self.assertEqual(ec.estado_da_rota(self.conn, nova)["estado"], "CONFERIDO")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamento_bipes WHERE rota_id = ?", (nova,)).fetchone()[0], 2)
        sem = self.nova_rota("Caio", 12)                                    # sem rascunho: nao herda
        self.assertEqual(ec.estado_da_rota(self.conn, sem)["estado"], "SEM_CONFERENCIA")
```

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest test_expedicao_carregamento.TestFechar -v` → `AttributeError`.
- [ ] **Step 3: Implementar.** A marca `NAO_CARREGADO` recebe `removido_em` logo depois de cada retirada que deu certo (commit por parada, como o checklist), para a repetição pular as que já saíram. A parada entregue a `tirar_parada_nao_carregada` é a linha de `nucleo_paradas` (inclusive já `CANCELADA`, que volta como `ja_removida`).
- [ ] **Step 4: Rodar e ver passar** — `py -3.11 -m unittest test_expedicao_carregamento -v` → OK.
- [ ] **Step 5: Commit**

```bash
git add painel_agentes/expedicao_carregamento.py painel_agentes/test_expedicao_carregamento.py
git commit -m "Galpão: fechar e reabrir o carregamento (não carregados saem da rota no fechamento; rota reenviada herda)"
```

---

### Task 6: Rotas `/api/wms/carregar/*`

**Files:**
- Modify: `painel_agentes/painel_agentes.py` (import junto dos `wms_*`; rotas depois das de `/api/wms/etiquetar/*`; `_wms_bootstrap`)
- Create: `painel_agentes/test_expedicao_carregamento_tela.py`
- Modify: `MAPA_DO_SISTEMA.txt`

**Interfaces:**
- Consumes: Tasks 2 a 5; do painel: `requer_auth(niveis=_NIVEIS_WMS)`, `exige_mesma_origem`, `_wms_exige_operador()`, `_sep_corpo()`, `_wms_json_erro`, `_carregar_config()`.
- Produces (JSON; erro de regra = 400 `{"erro"}`; chave desligada = 400 `{"erro": "Carregamento por bipagem desligado."}` em todas):

| Método e caminho | Corpo | Chama |
|---|---|---|
| GET `/api/wms/carregar/rotas` | | `{"rotas": rotas_para_carregar}` |
| GET `/api/wms/carregar/rotas/<int:rota_id>` | | `painel_da_rota` |
| POST `.../rotas/<id>/bipe` | `{texto}` | `bipar` + `"painel"` atualizado |
| POST `.../rotas/<id>/caixa` | `{codigo, numero}` | `digitar_caixa` + `"painel"` |
| POST `.../rotas/<id>/desfazer` | `{codigo, numero?}` | `desfazer_bipe` + `"painel"` |
| POST `.../rotas/<id>/paradas/<int:service_id>/sem-etiqueta` | `{codigo, caixas}` | `confirmar_sem_etiqueta` + `"painel"` |
| POST `.../rotas/<id>/paradas/<int:service_id>/nao-carregado` | `{motivo, observacao}` | `marcar_nao_carregado` + `"painel"` |
| POST `.../rotas/<id>/paradas/<int:service_id>/desfazer` | `{codigo?}` | `desfazer_marca` + `"painel"` |
| POST `.../rotas/<id>/fechar` | | `fechar` + `"painel"` (status 200 mesmo com `ok: false`) |
| POST `.../rotas/<id>/reabrir` | | `reabrir` + `"painel"` |
| GET `/api/wms/carregar/sem-etiqueta` | | `{"pedidos": subiram_sem_etiqueta}` |

- Um auxiliar `_carregar_chamar(funcao)` no molde de `_sep_chamar`, abrindo `expedicao_carregamento.conectar()` e conferindo a chave. Todos os POST: `@exige_mesma_origem` + `_wms_exige_operador()`.
- `_wms_bootstrap` ganha `"carregar_ativo": bool` e `"motivos_nao_carregado": list(MOTIVOS_DESMARCAR)`.

- [ ] **Step 1: Escrever os testes que falham** (mesmo `Base` de `test_expedicao_volumes_tela.py`, com `CFG` contendo `{"expedicao": {"carregamento_bipado": {"ativo": True}}}`; no `setUp`, via `ec.conectar()`: uma rota de hoje (`date.today()`, `ACEITA`, provedor `APP`) em `self.rota`, com as paradas 1 `PS-1` (etiquetado com 2 caixas; QRs em `self.qr1`), 2 `PS-2` e 3 `PS-3` (sem etiqueta)):

```python
class TestRotasCarregar(Base):
    def test_fluxo_pelas_rotas(self):
        c = self.cliente("galpao")
        with self.operador(ANA):
            self.assertEqual([r["rota_id"] for r in c.get("/api/wms/carregar/rotas").get_json()["rotas"]], [self.rota])
            base = f"/api/wms/carregar/rotas/{self.rota}"
            r = self.post(c, base + "/bipe", {"texto": self.qr1[0]}).get_json()
            self.assertEqual((r["codigo"], r["bipadas"], r["painel"]["estado"]), ("PS-1", 1, "CARREGANDO"))
            self.assertEqual(self.post(c, base + "/caixa", {"codigo": "PS-1", "numero": 2}).get_json()["pedido_completo"], True)
            self.assertEqual(self.post(c, base + "/paradas/2/sem-etiqueta", {"codigo": "PS-2", "caixas": 3}).status_code, 200)
            self.assertEqual(self.post(c, base + "/paradas/3/nao-carregado", {"motivo": "Não coube"}).status_code, 200)
            f = self.post(c, base + "/fechar").get_json()
            self.assertEqual((f["ok"], f["painel"]["estado"]), (True, "CONFERIDO"))
            self.assertEqual(self.post(c, base + "/reabrir").get_json()["estado"], "CARREGANDO")
            self.assertEqual([p["codigo"] for p in c.get("/api/wms/carregar/sem-etiqueta").get_json()["pedidos"]], ["PS-2"])

    def test_recusa_vira_400_com_o_motivo_e_fechar_pendente_e_200(self):
        c = self.cliente("galpao")
        with self.operador(ANA):
            base = f"/api/wms/carregar/rotas/{self.rota}"
            r = self.post(c, base + "/bipe", {"texto": "7891234567890"})
            self.assertEqual((r.status_code, r.get_json()["erro"]), (400, "Isso nao e etiqueta de caixa."))
            f = self.post(c, base + "/fechar")
            self.assertEqual((f.status_code, f.get_json()["ok"], len(f.get_json()["pendentes"])), (200, False, 3))
            self.assertEqual(c.get("/api/wms/carregar/rotas/99999").status_code, 400)

    def test_sem_operador_sem_nivel_e_chave_desligada(self):
        c = self.cliente("galpao")
        base = f"/api/wms/carregar/rotas/{self.rota}"
        with self.operador(None):
            self.assertEqual(self.post(c, base + "/bipe", {"texto": self.qr1[0]}).status_code, 409)
        with self.operador(ANA):
            self.assertEqual(self.cliente("expedicao").get("/api/wms/carregar/rotas").status_code, 403)
            with mock.patch.object(painel_agentes, "_carregar_config", return_value={"painel_agentes": CFG["painel_agentes"]}):
                r = c.get("/api/wms/carregar/rotas")
                self.assertEqual((r.status_code, r.get_json()["erro"]), (400, "Carregamento por bipagem desligado."))
                self.assertFalse(c.get("/api/wms/bootstrap").get_json()["carregar_ativo"])
            self.assertTrue(c.get("/api/wms/bootstrap").get_json()["carregar_ativo"])
```

  (As rotas do teste são de `data_rota = date.today()`; as funções usam o "hoje" real quando `hoje` não é passado.)

- [ ] **Step 2: Rodar e ver falhar** — `py -3.11 -m unittest test_expedicao_carregamento_tela -v` → 404.
- [ ] **Step 3: Implementar** as rotas e o bootstrap.
- [ ] **Step 4: Rodar e ver passar** — `py -3.11 -m unittest test_expedicao_carregamento_tela test_expedicao_volumes_tela test_wms_separacao_tela -v` → OK.
- [ ] **Step 5: Atualizar `MAPA_DO_SISTEMA.txt`**: bloco novo "Bipagem do carregamento" logo depois de "Etiqueta de volume de todo pedido da Stokki" (módulo, tabelas, rotas, chaves, o que sai da rota e quando), a lista de tabelas e a linha de `carregamento.py` (função pública nova).
- [ ] **Step 6: Commit**

```bash
git add painel_agentes/painel_agentes.py painel_agentes/test_expedicao_carregamento_tela.py MAPA_DO_SISTEMA.txt
git commit -m "Galpão: rotas /api/wms/carregar (rotas do dia, bipe, sem etiqueta, não carregado, fechar, reabrir), desligadas por chave"
```

---

### Task 7: Telas Carregar no app do galpão

**Files:**
- Modify: `painel_agentes/templates/wms.html`
- Modify: `painel_agentes/test_wms_telas.py`

**Interfaces:**
- Consumes: rotas da Task 6; do `wms.html`: `api()`, `ir()`, `toast()`, `bip()`, `esc()`, `dataHoraBr()`, `S.operador`, `S.ctx.bipar`, `lerCodigo`, `abrirCamera()`, `sepResultado(ok, titulo, detalhe)` (aviso verde/vermelho grande, com som), `pedirQuantidade()`, `BOOT.carregar_ativo`, `BOOT.motivos_nao_carregado`.
- Produces: telas `carregar` (lista de rotas) e `carregarRota` (bipagem), e o bloco "Subiram sem etiqueta" na tela `etiquetar`.

- [ ] **Step 1: PARAR e mostrar a prévia ao Hugo**, em tamanho de celular (390×844), com 2 ou 3 opções para a tela da rota. O que varia entre as opções: (a) lista por parada com os pedidos dentro, como no rascunho da spec; (b) só o que falta em cima e o que já está completo recolhido embaixo; (c) contador grande no topo e lista compacta. Esperar a escolha. Nenhum código de tela antes disso.

- [ ] **Step 2: Escrever o teste que falha**

```python
class TestTelaCarregar(unittest.TestCase):
    def test_telas_e_ligacoes(self):
        for trecho in ("TELAS.carregar =", "TELAS.carregarRota =", 'data-ir="carregar"', "BOOT.carregar_ativo",
                       "/carregar/rotas", "/bipe", "/caixa", "/sem-etiqueta", "/nao-carregado", "/fechar", "/reabrir",
                       "/carregar/sem-etiqueta", "BOOT.motivos_nao_carregado"):
            self.assertIn(trecho, _WMS, trecho)

    def test_bipe_sem_foco_fica_na_tela_da_rota(self):
        self.assertIn("S.tela === 'carregarRota'", _WMS)

    def test_fechar_avisa_quando_a_rota_vai_ser_cancelada(self):
        self.assertIn("todas_nao_carregadas", _WMS)
```

- [ ] **Step 3: Implementar** conforme a opção escolhida. Comportamento fixo, qualquer que seja o layout:
  - Botão **Carregar** no Início só com `BOOT.carregar_ativo`; subtítulo com o número de rotas a carregar.
  - Lista de rotas: motorista, placa, data (marca "amanhã"), `N paradas`, andamento (`12 de 31 caixas`) e o estado em palavras.
  - Tela da rota: campo de bipe com foco + câmera; `S.ctx.bipar` aponta para o bipe (e `'carregarRota'` entra na condição de `lerCodigo`, junto de `'etiquetar'`); cada resposta redesenha a lista com o `painel` devolvido; bipe certo → `sepResultado(true, 'PS-1', '2 de 2')`; recusa → `sepResultado(false, ...)` com a mensagem do servidor.
  - Tocar num pedido abre as ações dele: caixas bipadas com "desfazer"; "Digitar caixa" (pede o número); "Carregado sem etiqueta" (pede quantas caixas) só para pedido sem etiqueta; "Não carregado" (motivos de `BOOT.motivos_nao_carregado`; "Outros" pede a observação) para a parada; "Desfazer" da marcação.
  - Marcar não carregado com caixas já bipadas: `confirm('Desça as N caixas já bipadas deste pedido. Continuar?')` antes de enviar; parada com mais de um pedido: o texto diz quais vão junto.
  - **Fechar carregamento**: `ok: false` com `pendentes` → lista o que falta; com `falhas` → lista o pedido e o erro, e diz "o que já saiu ficou gravado: toque em Fechar de novo"; `totais.todas_nao_carregadas` → `confirm('Nenhum pedido foi carregado: a rota será cancelada. Fechar mesmo assim?')` antes de enviar.
  - Fechado: faixa "Carregamento conferido · quem · hora" e botão **Reabrir**. Rota `somente_leitura`: mostra o motivo e esconde campo e botões.
  - Parada `FORA`: linha cinza "coleta: nada a carregar" / "recoleta de canhoto: nada a carregar".
  - Sem rede: `toast('Sem conexão. Repita o bipe: nada foi contado.', true)`.
  - Tela Etiquetar: bloco "Subiram sem etiqueta (últimos 7 dias)" abaixo dos prontos, só com `BOOT.carregar_ativo` e se houver itens; tocar preenche o pedido.

- [ ] **Step 4: Rodar os testes** — `py -3.11 -m unittest test_wms_telas test_expedicao_carregamento_tela -v` → OK.

- [ ] **Step 5: Prova no navegador**, painel local em outra porta (nunca 8070), banco temporário, viewport 390×844, no molde do ensaio da etapa 1: duas rotas, pedidos etiquetados e sem etiqueta, uma coleta; bipar por teclado sem foco, recusa de caixa de outra rota, digitar caixa, sem etiqueta, não carregado, fechar com pendência, fechar de verdade (rota do app), reabrir; conferir que não há erro de JavaScript. Guardar as capturas para o Hugo.

- [ ] **Step 6: Commit**

```bash
git add painel_agentes/templates/wms.html painel_agentes/test_wms_telas.py
git commit -m "Galpão: telas Carregar (rotas do dia e bipagem da rota) e bloco Subiram sem etiqueta"
```

---

### Task 8: Selo do carregamento na Torre e no planejamento

**Files:**
- Modify: `painel_agentes/expedicao_carregamento.py`, `painel_agentes/test_expedicao_carregamento.py`
- Modify: `painel_agentes/planejamento_rotas.py` (junto de `_ofertas_das_rotas_enviadas`, ~450 e ~1221) e `templates/planejamento_rotas.html`
- Modify: `painel_agentes/torre_controle.py` (junto de `_anotar_nf_torre`, ~2093, chamado em `buscar_dados_torre`) e o template da Torre
- Modify: `MAPA_DO_SISTEMA.txt`

**Interfaces:**
- Produces:
  - `selos_por_vuupt_route_id(conn, vuupt_route_ids: list) -> dict[int, dict]` — só para rotas que existem em `nucleo_rotas`; cada selo: `{"estado", "texto", "cor", "detalhes": [str]}`.
  - `planejamento_rotas._carregamento_das_rotas_enviadas(rascunhos: list[dict]) -> None` → `rascunho["carregamento"] = selo | None`.
  - `torre_controle._anotar_carregamento_torre(rotas: list[dict]) -> None` → `card["carregamento"] = selo | None` (a chave do card com o id da rota da Vuupt é a mesma que `_montar_card_rota` já expõe).
  - As duas anotações não fazem nada (deixam `None`) com a chave `ativo` desligada, e nunca derrubam a tela: qualquer exceção vira log e `None`.

Textos e cores do selo:

| Estado | `texto` | `cor` | `detalhes` |
|---|---|---|---|
| `CONFERIDO` | `Carregamento conferido · 31 caixas` | `verde` | `"2 pedidos sem etiqueta"`, `"1 não carregado"`, `"3 caixas digitadas"` (só os que forem > 0; singular/plural certos) |
| `CARREGANDO` | `Carregando · 12 de 31 caixas` | `amarelo` | idem |
| `PENDENTE` | `Falta 1 pedido` / `Faltam 2 pedidos` | `amarelo` | idem |
| `SEM_CONFERENCIA`, rota não saiu | `Sem conferência` | `cinza` | `[]` |
| `SEM_CONFERENCIA`, rota `EM_ROTA`/`CONCLUIDA` | `Saiu sem conferência` | `vermelho` | `[]` |

Rota sem nenhuma parada de pedido (só coleta) → sem selo (`None`).

- [ ] **Step 1: Escrever os testes que falham** (dados, em `test_expedicao_carregamento.py`):

```python
class TestSelos(Base):
    def test_textos_por_estado(self):
        self.conn.execute("UPDATE nucleo_rotas SET vuupt_route_id = 501 WHERE id = ?", (self.rota,))
        self.parada(1, "PS-1"); self.parada(2, "PS-2"); self.parada(3, "PS-3")
        qr = self.etiquetar("PS-1", 2)
        selo = lambda: ec.selos_por_vuupt_route_id(self.conn, [501, 999])
        self.assertEqual(selo(), {501: {"estado": "SEM_CONFERENCIA", "texto": "Sem conferência", "cor": "cinza", "detalhes": []}})
        ec.bipar(self.conn, self.rota, qr[0], ANA, hoje=HOJE)
        self.assertEqual((selo()[501]["texto"], selo()[501]["cor"]), ("Carregando · 1 de 2 caixas", "amarelo"))
        ec.digitar_caixa(self.conn, self.rota, "PS-1", 2, ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 3, ANA, hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 3, "Não coube", None, ANA, hoje=HOJE)
        ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        s = selo()[501]
        self.assertEqual((s["texto"], s["cor"], s["detalhes"]),
                         ("Carregamento conferido · 2 caixas", "verde", ["1 pedido sem etiqueta", "1 não carregado", "1 caixa digitada"]))
        self.parada(8, "PS-8")
        self.assertEqual(selo()[501]["texto"], "Falta 1 pedido")

    def test_saiu_sem_conferencia_e_rota_so_de_coleta(self):
        self.conn.execute("UPDATE nucleo_rotas SET vuupt_route_id = 501, status = 'EM_ROTA' WHERE id = ?", (self.rota,))
        self.parada(1, "PS-1")
        so_coleta = self.nova_rota("Bruno", 11, vuupt=502); self.parada(9, "COLETA QUATRO ESTRELAS", rota_id=so_coleta)
        s = ec.selos_por_vuupt_route_id(self.conn, [501, 502])
        self.assertEqual((s[501]["texto"], s[501]["cor"]), ("Saiu sem conferência", "vermelho"))
        self.assertNotIn(502, s)
```

  E, nos testes de cada tela (arquivo de teste existente do planejamento e da Torre, ou um novo `test_selo_carregamento_telas.py`): com a chave desligada a anotação deixa `None`; com a chave ligada e um banco temporário, o rascunho/card da rota 501 recebe o selo; o template contém a marcação do selo (`carregamento.texto`).

- [ ] **Step 2: Rodar e ver falhar.**
- [ ] **Step 3: Implementar** `selos_por_vuupt_route_id` (uma consulta para achar as rotas, depois `_montar` por rota) e as duas anotações. No template, o selo entra no cabeçalho do card da rota, com `title` listando os `detalhes`, reaproveitando as classes de selo que o card já usa (não criar paleta nova).
- [ ] **Step 4: Rodar** — `py -3.11 -m unittest test_expedicao_carregamento <testes de tela tocados> -v` → OK. Abrir `/planejamento` e a Torre no painel local (outra porta) e conferir que as telas carregam com a chave ligada e desligada.
- [ ] **Step 5: Atualizar o `MAPA_DO_SISTEMA.txt`** e **commit**

```bash
git add painel_agentes/expedicao_carregamento.py painel_agentes/test_expedicao_carregamento.py painel_agentes/planejamento_rotas.py painel_agentes/torre_controle.py painel_agentes/templates/planejamento_rotas.html <template da Torre> <testes de tela> MAPA_DO_SISTEMA.txt
git commit -m "Torre e Planejamento: selo do carregamento por rota (conferido, carregando, falta pedido, sem conferência)"
```

---

### Task 9: Aviso no grupo quando a rota sai sem conferência

**Files:**
- Modify: `painel_agentes/expedicao_carregamento.py`, `painel_agentes/test_expedicao_carregamento.py`
- Modify: `notificar_whatsapp.py`, `test_notificar_whatsapp.py`
- Create: `aviso_saida_sem_carregamento.py` (raiz)
- Create: `infra/stokki-aviso-carregamento.service`, `infra/stokki-aviso-carregamento.timer`
- Modify: `MAPA_DO_SISTEMA.txt`

**Interfaces:**
- Produces:
  - `expedicao_carregamento.rotas_que_sairam_sem_conferencia(conn, agora: datetime | None = None, janela_min: int = 30) -> list[dict]` — rotas com `data_rota` = dia de `agora`, `status = 'EM_ROTA'`, `iniciada_em` entre `agora - janela_min` e `agora`, estado diferente de `CONFERIDO`, com ao menos uma parada de pedido, e **sem** linha em `expedicao_carregamento_avisos`. Cada item: `{"rota_id", "nome", "motorista", "placa", "estado", "caixas_bipadas", "caixas_esperadas"}`, por `iniciada_em`.
  - `expedicao_carregamento.marcar_avisadas(conn, rota_ids: list[int], agora=None) -> None` (commit).
  - `notificar_whatsapp.texto_saida_sem_carregamento(rotas: list, agora: datetime | None = None) -> str`
  - `notificar_whatsapp.avisar_saida_sem_carregamento(rotas: list, config: dict, modo_teste: bool = False, **kw) -> str` — `"nao_relevante"` sem rotas; senão `despachar(config, "aviso_carregamento", "saida_sem_carregamento", texto, assinatura, modo_teste=..., grupo_id=_cfg(config).get("grupo_logistica_id"), **kw)`, com `assinatura = "saida_sem_carregamento:" + "-".join(ids em ordem)`. Nunca levanta exceção (devolve `"falhou"`).
  - Script `aviso_saida_sem_carregamento.py [--modo-teste]`: lê o `config.yaml`; chave `avisar` desligada → loga e sai 0; busca as rotas, chama `avisar_saida_sem_carregamento` e **só** com retorno `"enviado"` chama `marcar_avisadas`. Sai 0 sempre que não houver exceção inesperada.

Texto (uma linha por rota, no máximo 15; o resto vira "… e mais N"):

```
🚚 *Saíram sem carregamento conferido* · 30/11 06:12
• João Silva (ABC1D23) · Rota João Silva: 12 de 31 caixas bipadas
• Bruno (sem placa) · Rota Bruno: sem conferência nenhuma
```

  (`PENDENTE` → "carregamento fechado, mas falta pedido".)

Units (formato das existentes em `infra/`): service `Type=oneshot`, `User=www-data`, `WorkingDirectory=/opt/stokki-eventos`, `OnFailure=stokki-alerta-falha@%n.service`, `ExecStart=/opt/stokki-eventos/venv/bin/python /opt/stokki-eventos/aviso_saida_sem_carregamento.py`; timer `OnCalendar=*-*-* 04..19:00/10:00`, `Persistent=false`.

- [ ] **Step 1: Escrever os testes que falham**

Em `test_expedicao_carregamento.py`:

```python
class TestSairamSemConferencia(Base):
    AGORA = datetime(2026, 11, 30, 6, 12)

    def sair(self, rota_id, quando):
        self.conn.execute("UPDATE nucleo_rotas SET status = 'EM_ROTA', iniciada_em = ? WHERE id = ?", (quando, rota_id)); self.conn.commit()

    def test_so_rota_de_hoje_que_saiu_ha_pouco_sem_conferencia_e_ainda_nao_avisada(self):
        self.parada(1, "PS-1"); qr = self.etiquetar("PS-1", 2)
        ec.bipar(self.conn, self.rota, qr[0], ANA, hoje=HOJE)
        conferida = self.nova_rota("Conferida", 11); self.parada(2, "PS-2", rota_id=conferida)
        ec.confirmar_sem_etiqueta(self.conn, conferida, 2, "PS-2", 1, ANA, hoje=HOJE); ec.fechar(self.conn, conferida, ANA, hoje=HOJE)
        antiga = self.nova_rota("Antiga", 12); self.parada(3, "PS-3", rota_id=antiga)
        coleta = self.nova_rota("Coleta", 13); self.parada(4, "COLETA QUATRO ESTRELAS", rota_id=coleta)
        nao_saiu = self.nova_rota("Parada", 14); self.parada(5, "PS-5", rota_id=nao_saiu)
        for rota_id, quando in ((self.rota, "2026-11-30 06:05:00"), (conferida, "2026-11-30 06:06:00"),
                                (antiga, "2026-11-30 05:00:00"), (coleta, "2026-11-30 06:07:00")):
            self.sair(rota_id, quando)
        achadas = ec.rotas_que_sairam_sem_conferencia(self.conn, agora=self.AGORA)
        self.assertEqual([(r["rota_id"], r["motorista"], r["estado"], r["caixas_bipadas"], r["caixas_esperadas"]) for r in achadas],
                         [(self.rota, "João Silva", "CARREGANDO", 1, 2)])
        ec.marcar_avisadas(self.conn, [self.rota], agora=self.AGORA)
        self.assertEqual(ec.rotas_que_sairam_sem_conferencia(self.conn, agora=self.AGORA), [])
```

Em `test_notificar_whatsapp.py`, no padrão de `TestTextoRotasSemBaixa` / `TestAvisarRotasSemBaixa`:

```python
ROTAS_SAIDA = [{"rota_id": 7, "nome": "Rota João", "motorista": "João Silva", "placa": "ABC1D23", "estado": "CARREGANDO",
                "caixas_bipadas": 12, "caixas_esperadas": 31},
               {"rota_id": 9, "nome": "Rota Bruno", "motorista": "Bruno", "placa": None, "estado": "SEM_CONFERENCIA",
                "caixas_bipadas": 0, "caixas_esperadas": 4}]

class TestTextoSaidaSemCarregamento(unittest.TestCase):
    def test_uma_linha_por_rota(self):
        t = nw.texto_saida_sem_carregamento(ROTAS_SAIDA, AGORA)
        self.assertIn("Saíram sem carregamento conferido", t)
        self.assertIn("• João Silva (ABC1D23) · Rota João: 12 de 31 caixas bipadas", t)
        self.assertIn("• Bruno (sem placa) · Rota Bruno: sem conferência nenhuma", t)

    def test_corta_em_15_rotas(self):
        muitas = [dict(ROTAS_SAIDA[1], rota_id=i, motorista=f"M{i}") for i in range(20)]
        t = nw.texto_saida_sem_carregamento(muitas, AGORA)
        self.assertEqual(t.count("• "), 15)
        self.assertIn("… e mais 5", t)

class TestAvisarSaidaSemCarregamento(_ComBanco):
    def test_vai_pro_grupo_da_logistica_e_sem_rotas_nao_envia(self):
        # mesmo molde de TestAvisarRotasSemBaixa: enviado com grupo_logistica_id; "nao_relevante" com lista vazia;
        # sem grupo_logistica_id cai no grupo padrao; modo_teste devolve "modo_teste" sem enviar
```

  (Escrever o corpo do último teste copiando as três asserções de `TestAvisarRotasSemBaixa`, trocando a função.)

  Script: teste em `test_aviso_saida_sem_carregamento.py` (raiz), com `rotas_que_sairam_sem_conferencia`, `avisar_saida_sem_carregamento` e `marcar_avisadas` simulados: chave desligada não consulta nada; `"enviado"` marca as rotas; `"nao_enviado"`, `"desligado"`, `"modo_teste"` e `"falhou"` **não** marcam.

- [ ] **Step 2: Rodar e ver falhar** (dados em `painel_agentes/`; `py -3.11 -m unittest test_notificar_whatsapp test_aviso_saida_sem_carregamento -v` na raiz).
- [ ] **Step 3: Implementar.** Conferir em `nucleo/sincronizar_vuupt.py` o formato em que `iniciada_em` é gravado (hora local `YYYY-MM-DD HH:MM:SS`); se for outro, converter antes de comparar, com teste.
- [ ] **Step 4: Rodar e ver passar**; rodar `py -3.11 aviso_saida_sem_carregamento.py --modo-teste` local (banco local congelado: esperado "chave desligada" ou "nenhuma rota").
- [ ] **Step 5: `MAPA_DO_SISTEMA.txt`** (rotina, horário, chaves, tabela de avisos; unit NÃO instalada até o deploy) e **commit**

```bash
git add painel_agentes/expedicao_carregamento.py painel_agentes/test_expedicao_carregamento.py notificar_whatsapp.py test_notificar_whatsapp.py aviso_saida_sem_carregamento.py test_aviso_saida_sem_carregamento.py infra/stokki-aviso-carregamento.service infra/stokki-aviso-carregamento.timer MAPA_DO_SISTEMA.txt
git commit -m "Galpão: aviso no grupo da logística quando a rota sai sem carregamento conferido (desligado por chave)"
```

---

## Depois do plano (só com pedido do Hugo)

- Push, bancada de homologação (a retirada da rota é simulada lá) e deploy: reiniciar o `painel-agentes`; instalar o timer do aviso; conferir antes os nomes das tabelas na VPS.
- Ligar as chaves no `config.yaml` da VPS, uma de cada vez: primeiro `ativo` (tela + selo), depois, com o galpão já usando, `avisar_saida_sem_conferencia`. Conferir que `whatsapp_notificacoes.grupo_logistica_id` está preenchido.
- Primeiro uso real: uma rota carregada de verdade, com um pedido marcado como não carregado saindo da rota na Vuupt.

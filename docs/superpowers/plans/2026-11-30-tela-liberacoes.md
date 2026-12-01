# Tela Liberações Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tirar as chaves de liga/desliga do `config.yaml` como única fonte: um módulo único decide (tela > config > padrão) e a tela `/liberacoes` do painel deixa o nível total ligar e desligar, com histórico.

**Architecture:** `chaves_sistema.py` na raiz guarda o catálogo das 32 chaves, lê a tabela `chaves_sistema` do `dados/dados.db` em modo somente leitura (cache de 5 s por processo) e cai para o config em qualquer erro. Cada ponto que hoje lê a chave do config passa a chamar `chaves_sistema.ligado(config, caminho)`. A tela no painel usa `definir` / `seguir_config` e mostra `estado` e `historico`. É o mesmo desenho de `controle_notificacoes.py`.

**Tech Stack:** Python 3.11, Flask (painel), SQLite, unittest. Sem dependência nova.

**Spec:** `docs/superpowers/specs/2026-11-30-tela-liberacoes-design.md` (ler antes de qualquer tarefa; a tabela do catálogo está lá).

## Global Constraints

- Trabalhar em worktree novo a partir de `origin/master`, ramo `tela-liberacoes` (skill `superpowers:using-git-worktrees`). A master local está atrás e suja: não tocar nela.
- Python: sempre `py -3.11`. Testes com `py -3.11 -m unittest`. Testes de `painel_agentes` rodam de dentro de `painel_agentes/`; nunca misturar com `nucleo`/`roteirizacao` no mesmo comando.
- Nunca ler, imprimir ou gravar `config.yaml`. Estado das chaves na VPS só por `py -3.11 .claude/scripts/config_chaves.py --bools`.
- Nada muda no deploy: com a tabela vazia ou ausente, toda chave devolve exatamente o que devolve hoje (mesmo padrão e mesma interpretação do valor).
- Erro de banco nunca vira exceção nem derruba rotina: vale o config, com aviso no log.
- Leitura não cria arquivo nem tabela (abre `file:...?mode=ro`). Só a tela (escrita) cria as tabelas.
- Nomes fixos: módulo `chaves_sistema.py`; tabelas `chaves_sistema` e `chaves_sistema_historico`; rota `/liberacoes`; item de menu "Liberações".
- Tela só para nível total, fora do catálogo de `acesso_telas`, como a `/notificacoes`. POST com `@requer_auth` e `@exige_mesma_origem`; template só com `url_for()`.
- Comentários e logs sem acento onde o arquivo já segue esse padrão. Textos de tela em português com acento.
- Commits locais no ramo, formato `Área: o que mudou e por quê`, só dos arquivos da tarefa (`git add` nominal). Sem push, PR ou deploy: isso é pedido do Hugo.
- Nenhuma chave é ligada por código, migração ou teste contra o banco real.

## Review Focus

1. **Banco indisponível** (arquivo ausente, tabela ausente, banco travado, processo rodando como root): `ligado()` devolve o valor do config e não cria `dados.db`, `-wal` nem tabela. Teste na Tarefa 1.
2. **Valor em texto no config** (`"true"`, `"sim"`, `"false"`, `"0"`): cada chave repete a interpretação de hoje. Em chave `texto`, `"false"` é desligado; em chave `bool`, texto não vazio continua ligado como hoje. Teste na Tarefa 1.
3. **Mudança feita em outro processo**: o painel grava e a `motorista-api` enxerga em até 5 s; no próprio painel vale na hora. Teste na Tarefa 1.
4. **Testes rodados na VPS depois que alguém mexeu na tela**: os testes dos módulos não podem depender do banco de produção. `CHAVES_SISTEMA_IGNORAR_TELA=1` faz `ligado()` pular a tabela. Teste na Tarefa 1; usado nos comandos de teste das Tarefas 2 a 4.
5. **POST repetido ou inválido na tela**: ligar o que já está ligado não pede confirmação nem duplica histórico; caminho fora do catálogo ou `ligado` não booleano responde 400. Teste na Tarefa 5.

---

### Task 1: Módulo `chaves_sistema.py`

**Files:**
- Create: `chaves_sistema.py`
- Test: `test_chaves_sistema.py`

**Interfaces:**
- Produces:
  - `DB_PATH: Path` (`<raiz>/dados/dados.db`, substituível nos testes)
  - `CACHE_SEGUNDOS = 5`
  - `GRUPOS: tuple[str, ...]` = `("Motoristas", "Portal do cliente", "Galpão, Stokki e impressão", "Financeiro e escritório", "Avisos internos")`
  - `CATALOGO: dict[str, dict]`, na ordem da tela. Chave = caminho no config. Campos: `grupo`, `rotulo`, `descricao`, `padrao: bool`, `efeito_externo: str`, `confirma_ligar: bool`, `confirma_desligar: bool`, `leitura: "bool" | "estrito" | "texto"`.
  - `ligado(config: dict | None, caminho: str) -> bool`
  - `conectar(db_path=None) -> sqlite3.Connection` (leitura e escrita; cria as duas tabelas)
  - `definir(conn, caminho: str, ligado: bool, por: str) -> None`
  - `seguir_config(conn, caminho: str, por: str) -> None`
  - `estado(conn, config: dict | None) -> list[dict]`, um item por chave do catálogo com: `caminho`, `grupo`, `rotulo`, `descricao`, `efeito_externo`, `confirma_ligar`, `confirma_desligar`, `ligado: bool`, `origem: "tela" | "config" | "padrao"`, `por`, `em`, `valor_config: bool | None`, `diverge: bool`, `piloto: bool`, `destino_teste: bool`.
  - `historico(conn, limite: int = 50) -> list[dict]` com `caminho`, `rotulo`, `de`, `para`, `por`, `em` (`de`/`para` em `"ligado" | "desligado" | "config"`).
  - `consulta(config: dict | None, raiz: Path | None = None) -> list[dict]` com `rotulo`, `valor`: as 4 linhas do grupo só de consulta.

- [ ] **Step 1: Escrever os testes (falhando)** em `test_chaves_sistema.py`, com banco temporário (`tempfile`) e `chaves_sistema.DB_PATH` substituído no `setUp`, que também limpa o cache do módulo. `self.conn` vem de `cs.conectar()`; os testes de banco ausente/corrompido usam um caminho próprio, sem `conectar`:

```python
C = "api_motorista.checklist_carregamento.ativo"   # padrao desligado, leitura bool
B = "portal_cliente.envios.bloqueio_area_ativo"    # padrao ligado
T = "pix_motoristas.ativo"                          # leitura texto
E = "stokki.devolucao_cancelamento.ativo"           # leitura estrito

def test_catalogo_tem_32_chaves_e_campos(self):
    self.assertEqual(len(cs.CATALOGO), 32)
    for caminho, item in cs.CATALOGO.items():
        self.assertEqual(set(item), {"grupo", "rotulo", "descricao", "padrao", "efeito_externo",
                                     "confirma_ligar", "confirma_desligar", "leitura"})
        self.assertIn(item["grupo"], cs.GRUPOS)
        self.assertIn(item["leitura"], ("bool", "estrito", "texto"))

def test_sem_banco_e_sem_config_vale_o_padrao(self):
    # DB_PATH aponta pra arquivo que nao existe
    for caminho, item in cs.CATALOGO.items():
        self.assertIs(cs.ligado({}, caminho), item["padrao"])
        self.assertIs(cs.ligado(None, caminho), item["padrao"])
    self.assertFalse(cs.DB_PATH.exists())           # leitura nao cria arquivo

def test_config_vence_o_padrao(self):
    self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": True}}}, C))
    self.assertFalse(cs.ligado({"portal_cliente": {"envios": {"bloqueio_area_ativo": False}}}, B))

def test_tela_vence_o_config(self):
    cs.definir(self.conn, C, True, "hugo")
    self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": False}}}, C))
    cs.definir(self.conn, C, False, "hugo")
    self.assertFalse(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": True}}}, C))

def test_seguir_config_apaga_o_registro(self):
    cs.definir(self.conn, C, True, "hugo"); cs.seguir_config(self.conn, C, "hugo")
    self.assertFalse(cs.ligado({}, C))
    self.assertEqual([h["para"] for h in cs.historico(self.conn)], ["config", "ligado"])

def test_leituras(self):
    self.assertFalse(cs.ligado({"pix_motoristas": {"ativo": "false"}}, T))
    self.assertTrue(cs.ligado({"pix_motoristas": {"ativo": "sim"}}, T))
    self.assertFalse(cs.ligado({"stokki": {"devolucao_cancelamento": {"ativo": "true"}}}, E))
    self.assertTrue(cs.ligado({"stokki": {"devolucao_cancelamento": {"ativo": True}}}, E))
    self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": "false"}}}, C))  # bool(): como hoje

def test_secao_que_nao_e_dict_nao_quebra(self):
    self.assertFalse(cs.ligado({"api_motorista": None}, C))
    self.assertFalse(cs.ligado({"api_motorista": "x"}, C))

def test_caminho_fora_do_catalogo_levanta(self):
    with self.assertRaises(KeyError): cs.ligado({}, "nao.existe")
    with self.assertRaises(KeyError): cs.definir(self.conn, "nao.existe", True, "hugo")

def test_banco_corrompido_cai_no_config_e_loga(self):
    cs.DB_PATH.write_bytes(b"isto nao e sqlite")
    with self.assertLogs("chaves_sistema", level="WARNING"):
        self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": True}}}, C))

def test_tabela_ausente_nao_loga_aviso(self):
    sqlite3.connect(cs.DB_PATH).close()             # banco valido, sem a tabela
    with self.assertNoLogs("chaves_sistema", level="WARNING"):
        self.assertFalse(cs.ligado({}, C))

def test_cache_expira_e_definir_invalida_no_processo(self):
    self.assertFalse(cs.ligado({}, C))
    outro = sqlite3.connect(cs.DB_PATH)             # "outro processo": grava direto
    outro.execute("INSERT INTO chaves_sistema(caminho, ligado, por, em) VALUES (?,1,'x','2026-11-30 10:00:00')", (C,))
    outro.commit(); outro.close()
    self.assertFalse(cs.ligado({}, C))              # ainda no cache
    with mock.patch("chaves_sistema.time.monotonic", return_value=time.monotonic() + cs.CACHE_SEGUNDOS + 1):
        self.assertTrue(cs.ligado({}, C))
    cs.definir(self.conn, C, False, "hugo")
    self.assertFalse(cs.ligado({}, C))              # definir() invalida na hora

def test_ignorar_tela_por_variavel_de_ambiente(self):
    cs.definir(self.conn, C, True, "hugo")
    with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}):
        self.assertFalse(cs.ligado({}, C))

def test_definir_o_mesmo_valor_nao_duplica_historico(self):
    cs.definir(self.conn, C, True, "hugo"); cs.definir(self.conn, C, True, "hugo")
    self.assertEqual(len(cs.historico(self.conn)), 1)

def test_estado_origem_divergencia_e_avisos(self):
    config = {"portal_cliente": {"alteracao_entrega": {"ativo": True, "piloto_cnpjs": ["1"]},
                                 "cotacao": {"forcar_destino": "x@y"}}}
    cs.definir(self.conn, "portal_cliente.alteracao_entrega.ativo", False, "hugo")
    por = {i["caminho"]: i for i in cs.estado(self.conn, config)}
    a = por["portal_cliente.alteracao_entrega.ativo"]
    self.assertEqual((a["ligado"], a["origem"], a["por"], a["valor_config"], a["diverge"], a["piloto"]),
                     (False, "tela", "hugo", True, True, True))
    self.assertTrue(por["portal_cliente.cotacao.considerar_retorno"]["destino_teste"])
    self.assertEqual(por[C]["origem"], "padrao"); self.assertIsNone(por[C]["valor_config"])
    self.assertEqual(list(por), list(cs.CATALOGO))  # ordem do catalogo

def test_consulta_mostra_fontes_e_chaves_yaml(self):
    # raiz temporaria com chaves.yaml: expedicao.reentrega_automatica: false
    linhas = {l["rotulo"]: l["valor"] for l in cs.consulta({"planejamento": {"fonte_pool": "stokki"}}, raiz=tmp)}
    self.assertEqual(linhas["Pool do planejamento"], "stokki")
    self.assertEqual(linhas["Resultado da expedição"], "vuupt")
    self.assertEqual(linhas["Reentrega automática"], "desligado")
    self.assertEqual(linhas["Fechar rota do app não iniciada"], "desligado")
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `py -3.11 -m unittest test_chaves_sistema -v`
Expected: erro de import (`No module named 'chaves_sistema'`).

- [ ] **Step 3: Implementar `chaves_sistema.py`**

Decisões que o teste não fixa:
- `CATALOGO`: copiar da tabela do spec (seção "Catálogo"), na mesma ordem, 32 linhas. `padrao` = coluna "Padrão do código". `leitura`: `texto` para `atualizacao_motoristas.ativo`, `pix_motoristas.ativo` e `ciencia_dedicado.ativo`; `estrito` para `stokki.devolucao_cancelamento.ativo`; `bool` para as demais. Antes de fixar, conferir que `nucleo/api_motorista._parse_bool` e `ciencia_dedicado._ligado` aceitam os mesmos textos; se divergirem, `texto` segue `_parse_bool` e a chave do `ciencia_dedicado` fica como está hoje (não entra na Tarefa 3; avisar no relatório).
- `confirma_ligar` = `bool(efeito_externo)`. `confirma_desligar` = verdadeiro só em `portal_cliente.envios.bloqueio_area_ativo`, `api_motorista.ponte_vuupt.ativo`, `api_motorista.ponte_vuupt.todos`, `whatsapp_notificacoes.ativo`.
- `descricao` e `efeito_externo`: partir do spec; o texto final é ajustado nas Tarefas 2 a 4, quando cada ponto de leitura é lido.
- Leitura: `sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=2)`, um `SELECT caminho, ligado, por, em FROM chaves_sistema`, guardado em cache do módulo por `CACHE_SEGUNDOS` (`time.monotonic`). Arquivo ausente e "no such table" = sem registros, sem aviso. Qualquer outro `sqlite3.Error` = sem registros + `logger.warning`. Cache guarda também o resultado vazio.
- `definir` e `seguir_config` limpam o cache do processo. `definir` com o mesmo valor já gravado não escreve nada.
- Tabelas: `chaves_sistema(caminho TEXT PRIMARY KEY, ligado INTEGER NOT NULL, por TEXT, em TEXT)`; `chaves_sistema_historico(id INTEGER PRIMARY KEY AUTOINCREMENT, caminho TEXT, de TEXT, para TEXT, por TEXT, em TEXT)`. `em` no formato `YYYY-MM-DD HH:MM:SS`, hora local.
- `piloto`: a seção mãe do caminho tem chave começando com `pilot` ou chamada `agentes`, com lista não vazia. `destino_teste`: a seção mãe tem chave começando com `forcar_destino` com texto não vazio.
- `consulta`: `planejamento.fonte_pool` e `expedicao.fonte_resultado` (ausente = `"vuupt"`); `chaves.yaml` da raiz: `expedicao.reentrega_automatica` e `finalizar_rotas_entregues.fechar_app_nao_iniciada` (ausente = desligado).

- [ ] **Step 4: Rodar e ver passar**

Run: `py -3.11 -m unittest test_chaves_sistema -v`
Expected: todos OK.

- [ ] **Step 5: Commit**

```bash
git add chaves_sistema.py test_chaves_sistema.py
git commit -m "Liberacoes: modulo chaves_sistema (tela > config > padrao) pra tirar as chaves de liga/desliga do config"
```

---

### Regra comum das Tarefas 2, 3 e 4 (pontos de leitura)

Para cada chave da tarefa:

1. Achar todas as leituras: `git grep -n "<nome_da_secao>" -- '*.py' ':!*test_*'` e seguir quem lê o `ativo` (ou o campo da chave) daquela seção. Os arquivos listados na tarefa são os pontos conhecidos; pode haver mais.
2. Trocar só a expressão que lê o valor por `chaves_sistema.ligado(config, "<caminho>")`, usando o mesmo dicionário de config que a função já tem em mãos. O resto da função não muda. Onde a seção é normalizada num dicionário (`config_carregamento`, `config_ofertas`, `config_compras`...), a troca é no campo desse dicionário.
3. Importar `chaves_sistema` do jeito que o arquivo já importa `controle_notificacoes` ou outro módulo da raiz.
4. Onde a função recebe só a seção e não o config inteiro, subir a decisão para quem tem o config. Não reconstruir config a partir da seção.
5. Ajustar `descricao` e `efeito_externo` da chave no `CATALOGO` com o que o código realmente faz.
6. Teste novo por chave, no arquivo de teste que o módulo já tem (criar `test_<modulo>_chave.py` ao lado se não houver), com `chaves_sistema.DB_PATH` apontando para banco temporário:

```python
def test_tela_liga_mesmo_com_config_desligado(self):
    cs.definir(self.conn, CAMINHO, True, "teste")
    self.assertTrue(<funcao_do_modulo>(CONFIG_COM_A_CHAVE_DESLIGADA))

def test_tela_desliga_mesmo_com_config_ligado(self):
    cs.definir(self.conn, CAMINHO, False, "teste")
    self.assertFalse(<funcao_do_modulo>(CONFIG_COM_A_CHAVE_LIGADA))
```

7. Rodar os testes existentes do módulo com `CHAVES_SISTEMA_IGNORAR_TELA=1` e ver passar sem alterar nenhum teste antigo. Teste antigo que precise mudar é sinal de comportamento alterado: parar e relatar.

Chave que acabar não sendo trocada (leitura que não dá para isolar) sai do `CATALOGO`, o teste `test_catalogo_tem_32_chaves` é ajustado e o motivo vai no relatório da tarefa.

### Task 2: Pontos de leitura do grupo Motoristas

**Files:**
- Modify: `nucleo/ofertas_rota_enviada.py:88-91` (`rota_sem_aceite.ativo`, `.todos`)
- Modify: `nucleo/ponte_vuupt.py:99-102` (`ponte_vuupt.ativo`, `.todos`)
- Modify: `nucleo/validacao_fotos.py:122-124` e `:512`
- Modify: `nucleo/carregamento.py:58-61` (`checklist_carregamento.ativo`)
- Modify: `nucleo/api_motorista.py:350`, `:422`, `:480`
- Modify: `nucleo/cadastro_motorista_link.py:76`
- Modify: `painel_agentes/painel_agentes.py:5898` (`atualizacao_motoristas.ativo`)
- Modify: `chaves_sistema.py` (textos do grupo)
- Test: arquivos `test_*` de cada módulo em `nucleo/` e `painel_agentes/`

**Interfaces:**
- Consumes: `chaves_sistema.ligado(config, caminho)`, `chaves_sistema.definir(conn, caminho, ligado, por)`, `chaves_sistema.conectar(db_path)`, `chaves_sistema.DB_PATH`.

- [ ] **Step 1:** Escrever os dois testes da regra comum para as 9 chaves do grupo.
- [ ] **Step 2:** Run: `py -3.11 -m unittest discover -s nucleo -p "test_*.py"` → os testes novos falham.
- [ ] **Step 3:** Aplicar a regra comum nos arquivos acima. Atenção: `nucleo/notificar_whatsapp.py` lê as seções `cadastro_motorista_link`, `atualizacao_motoristas` e `rota_sem_aceite` (linhas ~745, 1368, 1408, 1444, 1608); conferir se alguma dessas lê `ativo` e trocar também.
- [ ] **Step 4:** Run (da raiz): `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest discover -s nucleo -p "test_*.py"` → OK. Run (de `painel_agentes/`): `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest discover -p "test_*.py"` → OK. Rodar de novo só os testes novos sem a variável → OK.
- [ ] **Step 5:** Commit: `Liberacoes: chaves do app dos motoristas passam a consultar chaves_sistema`.

### Task 3: Pontos de leitura do grupo Portal do cliente

**Files:**
- Modify: `portal_cliente/alterar_entrega.py:61-62`
- Modify: `portal_cliente/endereco_entrega.py:45`
- Modify: `portal_cliente/envio_pedidos.py:1506` (`bloqueio_area_ativo`)
- Modify: `portal_cliente/cotacao.py:131` e arredores (`regras_de`: `considerar_retorno`, `abrir_chamado_no_aceite`, `visivel_cliente`)
- Modify: `ciencia_dedicado.py:132-137`
- Modify: `consulta_transportadora.py:235-236`
- Modify: `chaves_sistema.py` (textos do grupo)
- Test: `portal_cliente/test_*.py`, testes da raiz dos dois módulos

**Interfaces:**
- Consumes: as mesmas da Tarefa 2.

- [ ] **Step 1:** Escrever os dois testes da regra comum para as 8 chaves do grupo.
- [ ] **Step 2:** Run: `py -3.11 -m unittest discover -s portal_cliente -p "test_*.py"` → os novos falham.
- [ ] **Step 3:** Aplicar a regra comum. Na cotação, as três chaves entram em `regras_de(config)`: o dicionário de regras devolvido sai com os três campos já decididos por `ligado()`, e os leitores (`cotacao.py:156`, `:480`, `:850`, `app.py:727`, `cotacao_web.py:72`) seguem lendo o dicionário.
- [ ] **Step 4:** Run: `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest discover -s portal_cliente -p "test_*.py"` → OK; idem para os testes de `ciencia_dedicado` e `consulta_transportadora` na raiz; os novos sem a variável → OK.
- [ ] **Step 5:** Commit: `Liberacoes: chaves do portal do cliente passam a consultar chaves_sistema`.

### Task 4: Pontos de leitura de Galpão, Financeiro e Avisos internos

**Files:**
- Modify: `stokki/informar_nf_portal.py:165-166`
- Modify: `stokki/devolucao_estoque.py:457`
- Modify: `retiradas/regras_retirada.py:67-70`
- Modify: `vigia_fila_impressao.py:213-214`
- Modify: `painel_agentes/wms_faltas_recebimento.py:94`
- Modify: `roteirizacao/documentacao_rota.py:119`
- Modify: `painel_agentes/pagamentos_pontuais.py:149-150`
- Modify: `painel_agentes/compras.py:137-138` (`ativo`, `aprovacao_ativa`)
- Modify: `painel_agentes/painel_agentes.py:4985-4988` (`itau_remessa.ativo`)
- Modify: `notificar_dedicados_financeiro.py:113` (`financeiro.ativo`)
- Modify: `notificar_whatsapp.py:686` (`_cfg`: devolve a seção com `ativo` e `avisar_chamados` já decididos), e os leitores diretos da seção fora dele: `portal_cliente/chamados.py:221-222`
- Modify: `alertar_falha_job.py:139-140`
- Modify: `notificar_execucao_agente.py:167-168`
- Modify: `chaves_sistema.py` (textos dos três grupos)
- Test: testes de cada módulo

**Interfaces:**
- Consumes: as mesmas da Tarefa 2.

- [ ] **Step 1:** Escrever os dois testes da regra comum para as 15 chaves.
- [ ] **Step 2:** Rodar os testes dos módulos tocados → os novos falham.
- [ ] **Step 3:** Aplicar a regra comum. Pontos de atenção:
  - `whatsapp_notificacoes.ativo` é a chave geral de todo WhatsApp. Outros arquivos pegam a seção crua (`nucleo/grupos_motoristas.py:241`, `nucleo/ofertas_rota_enviada.py:612`, `painel_agentes/compras.py:395`, `painel_agentes/pagamentos_pontuais.py:548`, `painel_agentes/painel_agentes.py:6010/6059`, `consulta_transportadora.py:351`). Para cada um, conferir se o `ativo` da seção é lido adiante (inclusive dentro de `integracao_openwa`); se for, a decisão passa por `ligado()`. Listar no relatório cada ponto conferido e o que foi feito.
  - `stokki/devolucao_estoque.py:457` hoje exige `is True`: `leitura` da chave é `estrito`.
  - `roteirizacao/*` e `painel_agentes/*` não rodam no mesmo comando de teste.
- [ ] **Step 4:** Rodar os testes de cada pasta tocada, um comando por pasta, com `CHAVES_SISTEMA_IGNORAR_TELA=1` → OK; os novos sem a variável → OK.
- [ ] **Step 5:** Commit: `Liberacoes: chaves de galpao, financeiro e avisos internos passam a consultar chaves_sistema`.

### Task 5: Tela `/liberacoes`

**Files:**
- Modify: `painel_agentes/painel_agentes.py` (rotas, logo depois do bloco `# --- Notificacoes (24/10)`)
- Create: `painel_agentes/templates/liberacoes.html`
- Modify: o template do menu lateral que contém o item "Notificações" (achar com `git grep -n "url_for('notificacoes')" -- painel_agentes/templates`)
- Create: `painel_agentes/test_liberacoes_tela.py` (espelhar o teste das rotas de `/notificacoes`: `git grep -ln "api/notificacoes" -- 'painel_agentes/test_*.py'`)
- Modify: `MAPA_DO_SISTEMA.txt`, `CLAUDE.md`

**Interfaces:**
- Consumes: `chaves_sistema.conectar()`, `estado(conn, config)`, `historico(conn)`, `consulta(config)`, `definir`, `seguir_config`, `CATALOGO`, `GRUPOS`.
- Produces:
  - `GET /liberacoes` → `liberacoes.html` com `grupos` (lista de `{nome, itens}` na ordem de `GRUPOS`, itens de `estado`), `consulta`, `historico`, `total_ligadas`, `total_desligadas`.
  - `POST /api/liberacoes/definir`, corpo `{caminho, ligado: bool, confirmado?: bool}` → `200 {"ok": true}`; `409 {"erro", "confirmar": true, "caminho", "efeito"}`; `400 {"erro"}`.
  - `POST /api/liberacoes/seguir-config`, corpo `{caminho}` → `200 {"ok": true}`; `400 {"erro"}`.

- [ ] **Step 1: Escrever os testes (falhando)** em `painel_agentes/test_liberacoes_tela.py`, com `chaves_sistema.DB_PATH` em banco temporário e `_carregar_config` substituído por um dicionário fixo:

```python
C = "api_motorista.checklist_carregamento.ativo"      # confirma_ligar
P = "api_motorista.ponte_vuupt.ativo"                 # confirma_desligar
D = "documentacao_rota.ativo"                         # sem confirmacao

def test_tela_so_para_nivel_total(self):
    self.assertEqual(self.como("leitura").get("/liberacoes").status_code, 403)   # mesmo codigo que /notificacoes devolve
    self.assertEqual(self.como("total").get("/liberacoes").status_code, 200)

def test_tela_lista_todos_os_grupos_e_as_32_chaves(self):
    html = self.como("total").get("/liberacoes").get_data(as_text=True)
    for g in cs.GRUPOS: self.assertIn(g, html)
    for item in cs.CATALOGO.values(): self.assertIn(item["rotulo"], html)
    self.assertIn("De onde o sistema lê", html)

def test_ligar_com_efeito_externo_pede_confirmacao(self):
    r = self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True})
    self.assertEqual(r.status_code, 409); self.assertTrue(r.get_json()["confirmar"])
    self.assertFalse(cs.ligado({}, C))
    r = self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True, "confirmado": True})
    self.assertEqual(r.status_code, 200); self.assertTrue(cs.ligado({}, C))

def test_desligar_ponte_pede_confirmacao_e_desligar_comum_nao(self):
    self.assertEqual(self.post("/api/liberacoes/definir", {"caminho": P, "ligado": False}).status_code, 409)
    self.assertEqual(self.post("/api/liberacoes/definir", {"caminho": D, "ligado": False}).status_code, 200)

def test_repetir_o_estado_atual_nao_pede_confirmacao_nem_duplica_historico(self):
    self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True, "confirmado": True})
    r = self.post("/api/liberacoes/definir", {"caminho": C, "ligado": True})
    self.assertEqual(r.status_code, 200)
    self.assertEqual(len(cs.historico(self.conn)), 1)

def test_entrada_invalida_da_400(self):
    for corpo in ({"caminho": "nao.existe", "ligado": True}, {"caminho": C, "ligado": "sim"}, {"caminho": C}, []):
        self.assertEqual(self.post("/api/liberacoes/definir", corpo).status_code, 400)
    self.assertEqual(self.post("/api/liberacoes/seguir-config", {"caminho": "nao.existe"}).status_code, 400)

def test_seguir_config_volta_ao_valor_do_config(self):
    self.post("/api/liberacoes/definir", {"caminho": D, "ligado": False})
    self.assertEqual(self.post("/api/liberacoes/seguir-config", {"caminho": D}).status_code, 200)
    self.assertTrue(cs.ligado({}, D))

def test_historico_guarda_o_usuario_logado(self):
    self.post("/api/liberacoes/definir", {"caminho": D, "ligado": False})
    self.assertEqual(cs.historico(self.conn)[0]["por"], "hugo")

def test_post_de_outra_origem_e_recusado(self):
    r = self.client.post("/api/liberacoes/definir", json={"caminho": D, "ligado": False},
                         headers={"Origin": "https://outro.site"})
    self.assertEqual(r.status_code, 403)
    self.assertTrue(cs.ligado({}, D))

def test_tela_nao_mostra_valor_de_destino_nem_lista_de_piloto(self):
    # config de teste com forcar_destino "segredo@x.com" e piloto_cnpjs ["11222333000144"]
    html = self.como("total").get("/liberacoes").get_data(as_text=True)
    self.assertNotIn("segredo@x.com", html); self.assertNotIn("11222333000144", html)
```

Os auxiliares `como`, `post` e os códigos de recusa seguem o teste existente de `/notificacoes`; se ele devolve outro código para nível sem acesso, usar o mesmo.

- [ ] **Step 2:** Run (de `painel_agentes/`): `py -3.11 -m unittest test_liberacoes_tela -v` → falha (404).

- [ ] **Step 3: Implementar rotas e template**
  - Rotas com os mesmos decoradores e o mesmo padrão de autor (`session.get("usuario") or g.nivel_acesso`) das rotas de `/notificacoes`. Confirmação: `409` quando o estado atual é diferente do pedido, a chave tem `confirma_ligar`/`confirma_desligar` naquele sentido e `confirmado` não é `True`. `efeito` = `efeito_externo` da chave. Log `liberacoes.definir caminho=... ligado=... por=...`.
  - Template no visual da `notificacoes.html`: um bloco por grupo; cada linha com rótulo, descrição, etiqueta do efeito externo, estado, origem em texto ("Definido na tela por X em DD/MM HH:MM", "Vindo do config", "Padrão do sistema"), aviso "O config diz o contrário" quando `diverge`, avisos "Tem lista de piloto" / "Destino preso em teste", botão de ligar/desligar e, só quando `origem == "tela"`, botão "Voltar a seguir o config". No topo: contagem e filtro "só as desligadas" (no navegador, sem rota). Bloco "De onde o sistema lê" só com rótulo e valor. Atalho "Mensagens a clientes e transportadoras → Notificações". Histórico no pé. Sem caminho absoluto: `url_for()`.
  - Menu: item "Liberações" ao lado de "Notificações", com a mesma condição de exibição.
  - `MAPA_DO_SISTEMA.txt`: tela, módulo, tabelas e a regra "tela > config > padrão". `CLAUDE.md`: uma linha em Convenções dizendo que as chaves do catálogo se ligam pela `/liberacoes` e que, depois de mexida na tela, o config não vale para a chave.

- [ ] **Step 4:** Run (de `painel_agentes/`): `py -3.11 -m unittest test_liberacoes_tela -v` → OK. Depois `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest discover -p "test_*.py"` → OK (inclui `test_acesso_telas`: a rota nova fica fora do catálogo como a `/notificacoes`; se o teste cobrar, seguir o tratamento que `/notificacoes` tem lá).

- [ ] **Step 5:** Commit: `Liberacoes: tela /liberacoes pro nivel total ligar e desligar as chaves, com historico`.

### Task 6: Prova de ponta a ponta

**Files:**
- Nenhum arquivo de produto. Capturas no scratchpad da sessão.

**Interfaces:**
- Consumes: tudo acima.

- [ ] **Step 1:** Varredura de sobras. Run: `git grep -nE "get\([\"'](ativo|todos)[\"']" -- '*.py' ':!*test_*' ':!app_motorista'`. Para cada linha que leia uma seção do catálogo sem passar por `chaves_sistema`, corrigir ou justificar no relatório. Qualquer chave de liga/desliga encontrada fora do catálogo e fora da `/notificacoes` entra numa lista para o Hugo (não entra no código sem ele ver).
- [ ] **Step 2:** `py -3.11 -m py_compile` em todos os arquivos alterados → sem saída.
- [ ] **Step 3:** Todas as suítes, um comando por pasta (raiz, `nucleo`, `portal_cliente`, `roteirizacao`, `regras`, `retiradas`, `stokki`, e `painel_agentes` de dentro dela), com `CHAVES_SISTEMA_IGNORAR_TELA=1`. Comparar com a mesma rodada em `origin/master` limpo: nenhuma falha nova.
- [ ] **Step 4:** Subir o painel do worktree em outra porta (de `painel_agentes/`): `py -3.11 -c "import painel_agentes; painel_agentes.app.run(host='127.0.0.1', port=8099)"`. Com Playwright local (bloquear `/api/torre/**`, cookie Secure desligado), entrar como nível total, abrir `/liberacoes`, ligar "Checklist de carregamento" (confirmar), ver a origem mudar e o histórico registrar, clicar "Voltar a seguir o config". Salvar capturas da tela inteira e da confirmação. Encerrar só o processo que esta tarefa subiu.
- [ ] **Step 5:** Conferir que o banco local ficou sem registro: `py -3.11 -c "import chaves_sistema as c; k=c.conectar(); print(k.execute('select count(*) from chaves_sistema').fetchone())"` → `(0,)`.
- [ ] **Step 6:** Entregar ao Hugo as capturas, a lista do Step 1 e o roteiro de deploy: reiniciar `painel-agentes`, `motorista-api` e `portal-cliente`; abrir `/liberacoes` na VPS uma vez (cria as tabelas como `www-data`); comparar a coluna de estado da tela com `config_chaves.py --bools` rodado antes do deploy: tem que bater linha a linha.

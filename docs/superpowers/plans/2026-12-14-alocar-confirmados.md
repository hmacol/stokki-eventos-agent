# Rotas sem motorista + "Alocar confirmados" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A roteirização para de sugerir motorista e um botão novo "Alocar confirmados" distribui só quem confirmou presença.

**Architecture:** `criar_rotas_diarias.py` deixa de chamar a alocação (rascunho e rota saem com motorista vazio). `planejamento_rotas.alocar_motoristas_rascunhos` ganha `so_confirmados`: filtra o catálogo pelos confirmados da data, pula rota da tarde e ordena as rotas por escassez. Rota Flask e botão novos reaproveitam o JS do "Alocar motoristas".

**Tech Stack:** Python 3.11 (`py -3.11`), Flask, SQLite, unittest, JS puro no template.

**Spec:** `docs/superpowers/specs/2026-12-14-alocar-confirmados-design.md`

## Global Constraints

- Sem commit e sem push: o Hugo pede. Nenhum passo de commit neste plano.
- Rodar testes com `CHAVES_SISTEMA_IGNORAR_TELA=1`. Testes de `painel_agentes` rodam de dentro de `painel_agentes/`; nunca misturar com `roteirizacao` no mesmo comando.
- `so_confirmados=False` (padrão) não pode mudar nada no "Alocar motoristas" de hoje.
- Confirmado = linha `disponivel = 1` em `disponibilidade_motoristas` na data (`carregar_ajustes_dia`).
- Textos de tela em português com acento; comentários seguem o estilo do arquivo.
- Não ler `config.yaml`.

## Review Focus

1. Confirmado INATIVO no cadastro: não recebe rota e não aparece em "confirmados sem rota".
2. Confirmado que não existe no catálogo (agent_id só no app): ignorado, sem erro.
3. Confirmado que já tem rota no dia (rascunho ou ENVIADO) com `MAX_ROTAS_DIA=1`: não recebe a segunda e não aparece em "sem rota".
4. Linha `disponivel = 0` ("não vou"): não conta como confirmado.
5. Segundo clique seguido: nada muda, resposta diz que nenhuma rota aguardava.

---

### Task 1: Roteirização sem motorista

**Files:**
- Modify: `roteirizacao/criar_rotas_diarias.py` (imports ~117-127; `roteirizar_para_rascunhos` ~701-838; `main` ~903-919, ~1146-1293, ~1384-1393)
- Modify: `painel_agentes/planejamento_rotas.py` (`roteirizar_selecionados` ~1523-1545: só a chamada)
- Modify: `roteirizacao/test_espera_rota_tarde.py`, `roteirizacao/test_rotas_fracas_integracao.py`, `roteirizacao/test_pausados_criar_rotas.py` (tiram os mocks de nomes que saem do módulo)
- Test: `roteirizacao/test_roteirizacao_sem_motorista.py` (novo)

**Interfaces:**
- Produces: `roteirizar_para_rascunhos(servicos, data_alvo, config=None, indice_inicial=1, sufixo_label="", modelo_forcado=None, tamanho_maximo=TAMANHO_MAXIMO_ROTA) -> list[dict]` (sai o parâmetro `contagem_alocacoes_dia`); todo rascunho com `agent_id`, `vehicle_id`, `motorista_nome` = `None`.
- `continuar_do_planejado` não muda de assinatura (a contagem devolvida deixa de ser usada pelo `main`).

- [ ] **Step 1: teste novo que falha**

`roteirizacao/test_roteirizacao_sem_motorista.py`, no molde de `TestRascunhoMarcaReceptora` (mesmos mocks, sem `selecionar_motorista_equitativo`, `CatalogoMotoristas`, `carregar_ajustes_dia`, `carregar_historico_justica`):

```python
def test_rascunho_da_manha_nasce_sem_motorista(self):
    rascunhos = self._rascunhos([_servico(1), _servico(2)])
    self.assertEqual([(r["agent_id"], r["vehicle_id"], r["motorista_nome"]) for r in rascunhos],
                     [(None, None, None)])

def test_criador_nao_conhece_mais_a_alocacao(self):
    for nome in ("selecionar_motorista_equitativo", "contar_motoristas_elegiveis"):
        self.assertFalse(hasattr(crd, nome), nome)
```

- [ ] **Step 2: rodar e ver falhar**

Run (de `roteirizacao/`): `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_roteirizacao_sem_motorista -v`
Expected: FAIL (`hasattr` verdadeiro).

- [ ] **Step 3: `roteirizar_para_rascunhos`**

Tirar catálogo, ajustes, contagem, histórico e a chamada da alocação; os três campos de motorista do rascunho viram `None`; log passa a dizer "sem motorista (alocar no planejamento)"; docstring sem "alocação equitativa". Sai o parâmetro `contagem_alocacoes_dia`; `roteirizar_selecionados` para de montar e passar a contagem.

- [ ] **Step 4: `main`**

Tirar catálogo, `contagem_alocacoes_dia`, `rotas_sem_motorista`, `ajustes_disponibilidade`, `historico`, a ordenação por escassez de `_rotear_particao` e a escolha de motorista; rascunho com os três campos `None`; caminho direto na Vuupt com `agent_id=None, vehicle_id=None`. A etapa do resumo fica:

```python
resumo_etapas["Alocação de motoristas"] = {
    "status": "ok",
    "detalhe": f"{prefixo_teste}Rotas nascem sem motorista: alocar no planejamento "
               f"(Motoristas > Alocar confirmados).",
}
```

Tirar os imports que ficaram sem uso (`CatalogoMotoristas`, `carregar_ajustes_dia`, `selecionar_motorista_equitativo`, `contar_motoristas_elegiveis`, `carregar_historico_justica`), conferindo com Grep que não há outro uso no arquivo.

- [ ] **Step 5: ajustar os testes antigos**

Tirar dos `patch.multiple`/`patch.object` os nomes removidos; em `test_espera_rota_tarde` sai `contagem_alocacoes_dia=` e o `selecionar.call_count`; em `test_rotas_fracas_integracao.test_receptora_de_105_caixas_continua_fiorino` fica só a asserção de `tipo_veiculo`.

- [ ] **Step 6: rodar a suíte da roteirização**

Run (de `roteirizacao/`): `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest discover -p "test_*.py"`
Expected: mesmas falhas (se houver) de antes da mudança, nenhuma nova. Tirar a linha de base antes do Step 3.

### Task 2: `so_confirmados` em `alocar_motoristas_rascunhos`

**Files:**
- Modify: `painel_agentes/planejamento_rotas.py` (`alocar_motoristas_rascunhos` ~1816-1895; import de `contar_motoristas_elegiveis`)
- Test: `painel_agentes/test_alocar_confirmados.py` (novo)

**Interfaces:**
- Produces: `alocar_motoristas_rascunhos(data_alvo: date, so_confirmados: bool = False) -> dict`. Chaves de sempre (`alocados`, `sem_elegivel`, `ja_tinham`, `sem_paradas`). Com `so_confirmados=True` acrescenta `confirmados: int` (confirmados ativos do catálogo), `confirmados_sem_rota: list[str]` (nomes, ordem alfabética, de quem terminou sem nenhuma rota no dia) e `tarde: int` (rotas da tarde puladas).

- [ ] **Step 1: testes que falham**

`painel_agentes/test_alocar_confirmados.py`, com o `setUp` de `TestMotoristaDaReceptoraNoPainel` (`test_rota_fraca_painel.py:205`), mas `carregar_ajustes_dia` e `classificar_rota_zona` configuráveis por teste (zona pelo `address` da primeira parada, ex. endereço começando com "SUL" = "ZONA SUL"). Um teste por linha:

```python
test_so_confirmado_recebe_rota            # M1 FIXO sem linha, M2 confirmado -> rota vai pro M2
test_nao_vou_nao_conta                    # M1 {"disponivel": False} -> sem_elegivel == ["Rota 1"], confirmados == 0
test_fixo_antes_de_esporadico             # M1 ESPORADICO e M2 FIXO confirmados -> M2
test_quem_rodou_menos                     # dois FIXO; parametros_alocacao -> {"rotas_7d": {1: 3, 2: 0}} -> M2
test_rota_mais_restrita_primeiro          # Rota 1 NORTE (M1, M2), Rota 2 SUL (só M1); M1 FIXO -> {2: M1, 1: M2}
test_rota_da_tarde_fica_de_fora           # turno "TARDE" -> tarde == 1, trocar_motorista não chamado
test_rota_com_motorista_nao_e_tocada      # agent_id 9 -> ja_tinham == 1
test_ninguem_confirmou                    # ajustes {} -> alocados == [], confirmados == 0, sem trocar_motorista
test_confirmados_sem_rota                 # 3 confirmados, 1 rota -> confirmados_sem_rota com os 2 nomes que sobraram
test_inativo_confirmado_fica_de_fora      # ativo=False -> não aloca, não entra em confirmados nem em sem_rota
test_confirmado_fora_do_catalogo          # ajuste do agent 999 -> ignorado, sem erro
test_confirmado_que_ja_tem_rota           # M1 em rascunho ENVIADO, max 1 -> rota nova vai pro M2; M1 fora de sem_rota
test_segundo_clique_nao_muda_nada         # lista já com agent_id -> alocados == []
test_sem_a_chave_nada_muda                # so_confirmados=False: escolhe M1 sem linha (escala semanal) e não devolve "confirmados"
```

- [ ] **Step 2: rodar e ver falhar**

Run (de `painel_agentes/`): `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_alocar_confirmados -v`
Expected: FAIL (`TypeError: unexpected keyword 'so_confirmados'`).

- [ ] **Step 3: implementar**

Separar o laço em duas fases: (1) montar `pendentes` (rascunho, sublote, horas) na ordem da lista, contando `ja_tinham`, `sem_paradas` e, só no modo confirmados, `tarde`; (2) alocar. No modo confirmados: `motoristas = [m for m in catalogo.motoristas if m.ativo and (ajustes.get(m.agent_id) or {}).get("disponivel")]` e `pendentes` ordenado por `(contar_motoristas_elegiveis(...), -horas)` antes da fase 2 (ordenação estável, calculada uma vez, como fazia a rodada das 16h). `confirmados_sem_rota` sai da contagem do dia depois do laço.

- [ ] **Step 4: rodar**

Run (de `painel_agentes/`): `CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_alocar_confirmados test_rota_fraca_painel test_rota_tarde_tela test_incrementar_rascunhos -v`
Expected: PASS.

### Task 3: rota Flask, botão e mapa

**Files:**
- Modify: `painel_agentes/painel_agentes.py` (junto de `api_alocar_motoristas`, ~4410)
- Modify: `painel_agentes/templates/planejamento_rotas.html` (menu ~3101; `alocarMotoristas` ~6280; lista de ids ~8342; listeners ~8858)
- Modify: `MAPA_DO_SISTEMA.txt` (linha "Alocação de motorista" e passo 4 do fluxo das 16h)
- Test: `painel_agentes/test_alocar_confirmados.py` (classe de rota)

**Interfaces:**
- Consumes: `alocar_motoristas_rascunhos(data_alvo, so_confirmados=True)` da Task 2.
- Produces: `POST /api/planejamento/alocar-confirmados` com `{data_alvo}` -> `{ok, alocados, sem_elegivel, ja_tinham, sem_paradas, confirmados, confirmados_sem_rota, tarde}`; mesmos decoradores de `alocar-motoristas`. Botão `id="botao-alocar-confirmados"`.

- [ ] **Step 1: teste da rota que falha**

No molde de `test_reagendar_fora_dia_fixo.py` (cliente de teste do Flask): POST com `data_alvo` chama `alocar_motoristas_rascunhos` com `so_confirmados=True` e devolve 200 com `ok`; sem `data_alvo` devolve 400.

- [ ] **Step 2: rota**

`api_alocar_confirmados`, cópia enxuta de `api_alocar_motoristas` com `so_confirmados=True`. Conferir se `acesso_telas.py` libera `/api/planejamento/*` por prefixo; se listar rota a rota, incluir a nova.

- [ ] **Step 3: botão e JS**

Botão logo abaixo de "Alocar motoristas", texto "Alocar confirmados", `title`: "Distribui nas rotas sem motorista só quem confirmou presença nesse dia (pelo app ou marcado na Disponibilidade). Fixo primeiro, depois quem rodou menos; rota com menos opções recebe antes. Rota que já tem motorista e rota da tarde não são alteradas."
`alocarMotoristas(botao, soConfirmados)` escolhe a URL e monta as linhas extras:
- `confirmados === 0`: "Ninguém confirmou presença para esse dia. Nada foi alterado."
- `sem_elegivel`: "Sem confirmado compatível (zona, viagem, porte do carro, carga seca ou rodízio) pra: ..."
- `confirmados_sem_rota`: "Confirmados que ficaram sem rota: ..."
- `tarde`: "N rota(s) da tarde ficaram de fora."
Incluir o id na lista de botões desabilitados em data passada e o listener.

- [ ] **Step 4: mapa e verificação**

Atualizar o `MAPA_DO_SISTEMA.txt`. Rodar `py -3.11 -m py_compile` nos `.py` editados, a suíte de `painel_agentes` (de dentro da pasta) e abrir o /planejamento local em porta de teste (8099) para ver o botão no menu e o clique respondendo.

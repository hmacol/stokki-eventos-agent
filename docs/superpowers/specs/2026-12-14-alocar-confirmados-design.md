# Rotas nascem sem motorista + botão "Alocar confirmados"

Data: 14/12/2026. Pedido do Hugo. Tamanho: mudança pequena.

## O que o Hugo pediu

1. Toda rota criada pela roteirização ou pelo "Criar rota" nasce sem motorista.
2. Um botão no menu Motoristas do /planejamento aloca, nas rotas, os motoristas
   confirmados, com base nas preferências de cada um.
3. Sempre dar preferência aos motoristas fixos.
4. Considerar quem rodou menos.
5. É um botão NOVO, "Alocar confirmados". O "Alocar motoristas" de hoje continua.

O motivo não foi dito. Leitura do Claude (não confirmada): a sugestão das 16h sai
antes de os motoristas confirmarem presença, então quem aparece na rota nem sempre
é quem vai rodar.

## Como é hoje

- Rodada das 16h (`roteirizacao/criar_rotas_diarias.py`, `_rotear_particao`) e botão
  "Roteirizar" (`roteirizar_para_rascunhos`, mesmo arquivo) chamam
  `selecionar_motorista_equitativo` e gravam o rascunho já com motorista sugerido.
- "+ Nova rota" (`rascunhos_rota.criar_rascunho_vazio`) e "Criar rota" da seleção
  (`criar_rascunho_com_paradas`) já nascem sem motorista. Rota da tarde também.
- "Alocar motoristas" (`planejamento_rotas.alocar_motoristas_rascunhos`) preenche os
  rascunhos sem motorista com a mesma função. Quem entra: escala semanal
  (`DIAS_DISPONIVEIS`) corrigida pelos ajustes do dia (`disponibilidade_motoristas`).
  Só exige confirmação com `disponibilidade_confirmacao.exigir` ligada e data = amanhã.
- A ordem de escolha já é: FIXO antes de ESPORADICO; depois menos rotas no dia,
  menos rotas longas em 7 dias (só em rota longa), menos rotas em 7 e em 30 dias.
- A rodada das 16h aloca primeiro a rota com menos motoristas possíveis (Hugo,
  20/08, caso Zona Sul) e, no empate, a mais longa. O botão não faz isso.
- A rodada das 16h fecha a etapa "Alocação de motoristas" como erro, com
  `[ALERTA_ALOCACAO]`, quando sobra rota sem motorista.

## O que muda

### 1. Roteirização não escolhe mais motorista

- `roteirizar_para_rascunhos` e `_rotear_particao` deixam de chamar
  `selecionar_motorista_equitativo`: rascunho sai com `agent_id`, `vehicle_id` e
  `motorista_nome` vazios. Vale também para o caminho antigo que cria a rota direto
  na Vuupt (sem rascunho), para não sobrar um criador que ainda aloca.
- Sai a ordenação por escassez de `_rotear_particao` (vai para o botão, item 2).
- A etapa "Alocação de motoristas" do resumo da rodada deixa de dar erro por rota
  sem motorista: vira informativa ("rotas nascem sem motorista; alocar no
  planejamento"). O alerta de porte sem motorista cadastrado (3/4, Truck) some da
  rodada e passa a aparecer no resultado do botão.
- "+ Nova rota" e "Criar rota" não mudam (já nascem sem motorista).

### 2. Botão "Alocar confirmados"

- Onde: menu "Motoristas ▾" do /planejamento, logo abaixo de "Alocar motoristas".
- Rota: `POST /api/planejamento/alocar-confirmados`, mesmos níveis e guardas do
  `alocar-motoristas`.
- Quem entra: só motorista com linha `disponivel = 1` em `disponibilidade_motoristas`
  na data da tela. A escala semanal não conta aqui, em nenhuma data.
  Por isso o "Salvar" da tela Disponibilidade grava só as linhas que a pessoa
  marcou ou desmarcou (decisão do Hugo, 14/12): antes gravava uma linha pra todo
  motorista ativo, e quem estava só marcado pela escala virava confirmado.
- Quais rotas: rascunhos do lote ativo em RASCUNHO, com parada e sem motorista. Rota
  que já tem motorista não é tocada.
- Regras por rota: as mesmas de hoje (zona, viagem, porte exato do carro, carga
  seca, rodízio de placa, máximo de rotas no dia).
- Ordem entre motoristas: a de hoje (fixo primeiro, depois quem rodou menos).
- Ordem entre rotas: primeiro a que tem menos confirmados possíveis; no empate, a
  mais longa. É a regra de 20/08 trazida da rodada das 16h.
- Resultado na tela: rotas que receberam motorista; rotas sem confirmado compatível;
  confirmados que ficaram sem rota. Ninguém confirmou na data: avisa e não altera nada.

Implementação pretendida: `alocar_motoristas_rascunhos` ganha um parâmetro
`so_confirmados` (padrão falso = comportamento de hoje, sem mudança). Com ele ligado,
o catálogo é filtrado pelos confirmados e as rotas são ordenadas por escassez antes
do laço. Uma função só, dois botões.

## Caminhos considerados

- A. Botão novo ao lado do atual. ESCOLHIDO pelo Hugo. Não tira a alocação pela
  escala semanal; custa dois botões parecidos no menu.
- B. Mudar o "Alocar motoristas" para só confirmados. Um botão só, mas some a
  alocação pela escala semanal.
- C. Ligar `disponibilidade_confirmacao.exigir`. Descartado: só vale para amanhã e
  muda outras telas.

## Escolhas do Claude (o Hugo pode corrigir)

1. "Confirmado" = marcado disponível na data, pelo app (Agenda) ou pela equipe na
   tela Disponibilidade. O banco não guarda quem marcou.
2. Rota da tarde fica de fora do "Alocar confirmados" (ela nasce sem motorista de
   propósito desde 23/10 e a maioria dos motoristas faz 1 rota por dia). O "Alocar
   motoristas" antigo segue como está.
3. A ordem "rota mais difícil primeiro" entra só no botão novo.
4. O resultado lista os confirmados que ficaram sem rota.
5. Nenhuma trava nova no "Confirmar e enviar": rota sem motorista continua podendo
   ser enviada, como hoje.

## Fora do escopo

- Mexer no "Alocar motoristas", "Desalocar", marketplace, aviso de escala.
- `incrementar_rotas.py` (não aloca motorista).
- O painel flutuante "Confirmados e alocados" (ramo `painel-confirmados-flutuante`,
  1 commit fora da master, mexe no mesmo menu): quem juntar os dois ramos resolve
  um conflito pequeno na lista de botões.

## Como provar

- Testes unitários: rascunhos da roteirização saem sem motorista; botão novo só usa
  confirmados, respeita fixo e quem rodou menos, aloca a rota mais restrita
  primeiro, pula rota da tarde, não toca rota com motorista; `so_confirmados=False`
  mantém o resultado de hoje.
- Suítes existentes de `roteirizacao/` e `painel_agentes/` verdes (as que esperavam
  motorista sugerido na roteirização são ajustadas).
- Tela: painel local em porta de teste, clique no botão com dados de exemplo.

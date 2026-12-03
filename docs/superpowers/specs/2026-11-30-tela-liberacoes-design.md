# Tela Liberações: chaves de liga/desliga do sistema fora do config.yaml

Data: 30/11/2026. Pedido do Hugo. Base de código: `origin/master` (34b4c439).

## Por que

Hoje cada funcionalidade em piloto ou desligada é controlada por uma chave
`ativo` no `config.yaml` da VPS. Para ligar ou desligar é preciso SSH, editar
um arquivo de segredos e, nos serviços, reiniciar. Ninguém além de quem tem
terminal sabe o que está ligado. O Hugo quer uma tela onde os administradores
vejam, agrupado e em português claro, o que cada chave libera, e liguem ou
desliguem dali.

A `/notificacoes` (26/10) já resolveu isso para os envios a clientes e
transportadoras. Esta tela cobre o resto.

## Objetivos

- Uma tela no painel (`/liberacoes`), só para nível total, com todas as chaves
  de liga/desliga agrupadas por área, cada uma com nome claro, uma frase do que
  libera, se tem efeito para fora da empresa, o estado atual e de onde ele vem.
- Ligar e desligar pela tela, com histórico de quem mudou e quando.
- A mudança vale sem SSH e sem reiniciar serviço.

## Fora do escopo

- Chaves de envio a clientes e transportadoras: continuam na `/notificacoes`.
  A tela nova só mostra um atalho para lá.
- Editar `forcar_destino`, listas de piloto (`pilotos`, `piloto_cnpjs`) ou
  qualquer valor que não seja liga/desliga. A linha da chave mostra o aviso
  "tem lista de piloto" ou "destino preso em teste" quando a seção tiver esses
  campos preenchidos, sem mostrar o conteúdo.
- `wms.caixas_ativo`: só é lida quando `wms.pilotos` não existe, e na VPS
  existe. A chave está inerte; caixas por embarcador ficam na lista de pilotos.
- Trocar `planejamento.fonte_pool` e `expedicao.fonte_resultado`: aparecem num
  grupo só de consulta (valor atual), sem botão. A virada tem passos próprios.
- `lalamove.sandbox` e `api_motorista.gcs_ativo`: são ambiente, não liberação.
- Qualquer escrita no `config.yaml`.

## O que não pode acontecer

- O deploy mudar o comportamento de alguma rotina. Chave sem registro na tela
  vale exatamente o que vale hoje.
- A tela ou a tabela com problema derrubar rotina ou serviço: erro de banco
  cai para o valor do config e registra aviso no log.
- Um clique ligar algo que manda mensagem para fora sem confirmação.
- A tela exibir ou gravar segredo.

## Restrições encontradas

- Existem 73 funções `_carregar_config` espalhadas, uma por módulo. Não há um
  carregador único onde sobrepor valores.
- `motorista-api`, `portal-cliente` e `painel-agentes` guardam o config em
  memória na subida (ex.: `app.config["CONFIG_PROJETO"]`). Sobrepor no
  carregamento só valeria depois de reiniciar.
- O banco local está congelado; as tabelas novas nascem na VPS na primeira
  consulta, como `www-data` (mesmo padrão de `controle_notificacoes`). Os nomes
  `chaves_sistema` e `chaves_sistema_historico` não existem na VPS (conferido
  em 30/11).

## Caminhos considerados

1. **Tela grava no `config.yaml`.** Descartado: o processo web passaria a
   escrever no arquivo de segredos, e os serviços continuariam precisando
   reiniciar.
2. **Sobrepor os valores do banco dentro dos carregadores de config.** Poucas
   linhas por módulo, mas não vale para os serviços que guardam o config em
   memória, justamente onde estão as chaves do app e do portal.
3. **Módulo único consultado no ponto de leitura (escolhido).** Um módulo
   `chaves_sistema.py` na raiz com o catálogo das chaves e a função
   `ligado(config, caminho)`. Cada ponto que hoje lê a chave do config passa a
   chamar essa função. Ordem: registro da tela, senão valor do config, senão o
   padrão que o código já usa. Vale na hora nos serviços e na próxima rodada
   nos timers. É o mesmo desenho de `controle_notificacoes.decidir`.

O Hugo deixou a escolha técnica comigo; fui de 3.

## Desenho

### `chaves_sistema.py` (raiz)

- `CATALOGO`: dicionário na ordem da tela. Chave = caminho no config (ex.:
  `api_motorista.checklist_carregamento.ativo`). Campos: `grupo`, `rotulo`,
  `descricao` (uma frase), `padrao` (o padrão que o código usa hoje quando a
  chave não existe), `efeito_externo` (texto curto ou vazio), `confirma_ligar`
  e `confirma_desligar` (bool), `leitura` (como o valor do config é
  interpretado hoje naquele ponto: `bool()`, `is True`, `_ligado` ou
  `_parse_bool`; `ligado()` repete a mesma interpretação para nada mudar).
- Tabelas, criadas com `CREATE TABLE IF NOT EXISTS` na conexão:
  `chaves_sistema(caminho PK, ligado INTEGER, por, em)` e
  `chaves_sistema_historico(id, caminho, de, para, por, em)`.
- `ligado(config, caminho, conn=None) -> bool`: registro da tela; sem registro,
  o valor do config no caminho (aceitando bool e os textos que `_parse_bool`
  já aceita); sem valor, `padrao`. Caminho fora do catálogo levanta erro
  (pega erro de digitação nos testes). Erro de banco: valor do config + aviso
  no log, nunca exceção.
- `definir(conn, caminho, ligado, por)`: grava e registra no histórico.
- `seguir_config(conn, caminho, por)`: apaga o registro da tela; a chave volta
  a valer o config/padrão. Também vai para o histórico.
- Autor do histórico: `session.get("usuario") or g.nivel_acesso`, como em
  `_autor_notificacoes`.
- `estado(conn, config)`: lista para a tela com valor efetivo e origem
  ("definido na tela por X em D", "config", "padrão do sistema").
- Sem cache, ou cache de poucos segundos se o construtor medir necessidade.

### Pontos de leitura

Cada linha do catálogo abaixo tem um ou mais pontos no código que leem a
chave. Todos trocam a leitura direta por `chaves_sistema.ligado(...)`,
mantendo o resto da função como está. O construtor localiza todos os pontos de
cada chave (algumas são lidas em dois arquivos, ex.: `cadastro_motorista_link`
em `nucleo/api_motorista.py` e `nucleo/cadastro_motorista_link.py`).

### Tela `/liberacoes` (painel)

- Só nível total, fora do catálogo de `acesso_telas`, como a `/notificacoes`.
  Item "Liberações" no menu lateral, no grupo "Sistema" (primeiro item).
- Um bloco por grupo, na ordem do catálogo. Cada linha: rótulo, descrição,
  etiqueta de efeito externo quando houver, estado (Ligado/Desligado), origem,
  avisos de piloto, botão de trocar.
- No topo, filtro "só as desligadas" e a contagem de ligadas/desligadas.
- Trocar chave que pede confirmação naquele sentido responde 409 até vir
  `confirmado: true`; a confirmação repete o texto do efeito externo. O resto
  vale na hora.
- Depois que a chave tem registro na tela, o config deixa de valer para ela.
  Por isso a linha mostra um aviso quando o valor do config é diferente do da
  tela, e tem o botão "voltar a seguir o config".
- Histórico das últimas mudanças no pé da página.
- Rotas POST com `@requer_auth` e `@exige_mesma_origem`, `url_for()` no
  template.

### Catálogo (estado da VPS em 30/11)

"Ausente" = a chave não existe no config da VPS e vale o padrão do código.
A coluna "Efeito externo" é o meu entendimento; o construtor confirma lendo
cada ponto de leitura e ajusta o texto.

| Grupo | Rótulo | Caminho no config | Padrão do código | VPS hoje | Efeito externo |
|---|---|---|---|---|---|
| Motoristas | Rota ofertada aos motoristas | `api_motorista.rota_sem_aceite.ativo` | desligado | ligado | mensagem a motoristas |
| Motoristas | Rota ofertada: vale para todos | `api_motorista.rota_sem_aceite.todos` | desligado | ? (não é bool na VPS ou ausente) | mensagem a motoristas |
| Motoristas | Ponte app → Vuupt | `api_motorista.ponte_vuupt.ativo` | desligado | ligado | escreve na Vuupt |
| Motoristas | Ponte: vale para todos | `api_motorista.ponte_vuupt.todos` | desligado | ligado | escreve na Vuupt |
| Motoristas | Validação de fotos | `api_motorista.validacao_fotos.ativo` | desligado | ligado | motorista refaz a foto no app |
| Motoristas | Checklist de carregamento | `api_motorista.checklist_carregamento.ativo` | desligado | ausente (desligado) | motorista não sai sem conferir |
| Motoristas | Cadastro por link | `cadastro_motorista_link.ativo` | desligado | ligado | mensagem a motoristas |
| Motoristas | Atualização de cadastro | `atualizacao_motoristas.ativo` | desligado | ligado | mensagem a motoristas |
| Motoristas | Renomear grupos de WhatsApp dos motoristas | `atualizacao_motoristas.renomear_grupos` | desligado | a conferir | renomeia de verdade os grupos de WhatsApp dos motoristas |
| Motoristas | PIX por link | `pix_motoristas.ativo` | desligado | ligado | mensagem a motoristas |
| Portal do cliente | Alterar entrega | `portal_cliente.alteracao_entrega.ativo` | desligado | ligado (com lista de piloto) | cliente altera pedido |
| Portal do cliente | Endereço de entrega do XML | `portal_cliente.envios.endereco_entrega_ativo` | desligado | ligado | muda o endereço que vai à Stokki |
| Portal do cliente | Bloqueio de área no envio | `portal_cliente.envios.bloqueio_area_ativo` | ligado | ausente (ligado) | proteção: desligar deixa passar pedido fora da região |
| Portal do cliente | Cotação: considerar retorno | `portal_cliente.cotacao.considerar_retorno` | ligado | ligado | muda o preço mostrado |
| Portal do cliente | Cotação: abrir chamado no aceite | `portal_cliente.cotacao.abrir_chamado_no_aceite` | ligado | ligado | |
| Portal do cliente | Calculadora de frete visível ao cliente | `portal_cliente.cotacao.visivel_cliente` | desligado | ausente (desligado) | cliente passa a ver a cotação |
| Portal do cliente | Ciência do dedicado fora do dia fixo | `ciencia_dedicado.ativo` | desligado | ausente (desligado) | e-mail a clientes |
| Portal do cliente | Consulta de transportadora | `consulta_transportadora.ativo` | desligado | ausente (desligado) | e-mail a embarcadores |
| Galpão, Stokki e impressão | Estação informa a NF no portal | `estacao_impressao.informar_nf_portal.ativo` | desligado | ligado | |
| Galpão, Stokki e impressão | Devolução de estoque no cancelamento | `stokki.devolucao_cancelamento.ativo` | desligado | ausente (desligado) | escreve na Stokki |
| Galpão, Stokki e impressão | Retiradas | `retiradas.ativo` | ligado | ligado | |
| Galpão, Stokki e impressão | Vigia da fila de impressão | `vigia_impressao.ativo` | ligado | ausente (ligado) | |
| Galpão, Stokki e impressão | Faltas no recebimento | `notificacao_faltas_recebimento.ativo` | ligado | ausente (ligado) | conferir destinatário |
| Galpão, Stokki e impressão | Documentação da rota | `documentacao_rota.ativo` | ligado | ausente (ligado) | |
| Financeiro e escritório | Pagamentos pontuais | `pagamentos_pontuais.ativo` | desligado | ligado | aviso em grupo de WhatsApp |
| Financeiro e escritório | Compras: aviso no WhatsApp | `compras.ativo` | desligado | ausente (desligado, aviso simulado) | aviso em grupo de WhatsApp |
| Financeiro e escritório | Compras: exigir aprovação | `compras.aprovacao_ativa` | desligado | ausente (desligado) | |
| Financeiro e escritório | Remessa Itaú | `itau_remessa.ativo` | desligado | ausente (desligado) | gera arquivo de pagamento |
| Financeiro e escritório | Dedicados para o financeiro | `financeiro.ativo` | ligado | ausente (ligado) | e-mail interno |
| Avisos internos | WhatsApp: chave geral | `whatsapp_notificacoes.ativo` | desligado | ligado | TODO envio por WhatsApp: equipe, motoristas e clientes |
| Avisos internos | WhatsApp: avisar chamados | `whatsapp_notificacoes.avisar_chamados` | ligado | ligado | grupos internos |
| Avisos internos | Alerta de falha de rotina | `alertas_jobs.ativo` | ligado | ausente (ligado) | e-mail interno |
| Avisos internos | Aviso de execução | `notificacao_execucao.ativo` | ligado | ligado | e-mail interno |

Grupo só de consulta, "De onde o sistema lê": `planejamento.fonte_pool` e
`expedicao.fonte_resultado` (ambas ausentes na VPS: Vuupt).

Chaves que ficam com a `/notificacoes` e não entram no catálogo:
`notificacoes_automaticas`, `notificacao_transportadoras`,
`notificacao_pedidos_em_espera`, `notificacao_entregas`,
`notificacao_nfs_em_rota`, `resumo_diario_embarcador`,
`whatsapp_notificacoes.clientes`.

`confirma_ligar` = verdadeiro para toda chave com efeito externo preenchido.
`confirma_desligar` = verdadeiro onde desligar para a operação: "Bloqueio de
área no envio", as duas da "Ponte app → Vuupt" (motorista deixa de operar a
rota no app) e "WhatsApp: chave geral".

`ciencia_dedicado`, `consulta_transportadora` e faltas: o `ativo` liga a
funcionalidade; o envio continua passando por `controle_notificacoes.decidir`.
Não há conflito com a `/notificacoes`.

### Testes e verificação

- `test_chaves_sistema.py` (raiz): ordem tela > config > padrão; textos de
  bool; caminho fora do catálogo; erro de banco cai no config; histórico.
- Um teste que percorre o catálogo e confere que, com banco vazio e config
  vazio, `ligado()` devolve o padrão da tabela acima (garante "nada muda no
  deploy").
- Testes existentes dos módulos tocados continuam passando.
- Teste das rotas da tela em `painel_agentes/` (rodado de dentro da pasta):
  nível não total recebe 403; ligar com `confirma` pede confirmação.
- Antes do deploy, o Hugo vê a tela rodando local (porta 8099). Depois do
  deploy, conferir na VPS que o estado de cada chave é o mesmo de antes.

### Entrega

- Ramo próprio a partir de `origin/master`, em worktree (a master local está
  62 commits atrás e com trabalho de outras sessões).
- `MAPA_DO_SISTEMA.txt` atualizado no mesmo commit (tela, módulo, tabelas).
- Deploy reinicia `painel-agentes`, `motorista-api`, `portal-cliente`, `portal-cliente-envios`
  (`enviar_stokki.py --loop`), `portal-cliente-chamados` (`chamados.py ler --loop`) e
  `portal-cliente-entradas` (`enviar_entradas_stokki.py --loop`, se instalado): os daemons `--loop`
  importam módulos com chave e ficam com o código antigo em memória até reiniciar.
- `CLAUDE.md` e o mapa passam a dizer que essas chaves se ligam pela tela.
- Nenhuma chave é ligada no deploy. O Hugo liga pela tela.

## Deixado para o construtor

- Texto final de cada `descricao` e `efeito_externo`, depois de ler o ponto
  de leitura de cada chave.
- Se `rota_sem_aceite.todos` existe na VPS com outro tipo.
- Visual da tela, seguindo o da `/notificacoes`.
- Chave de liga/desliga que apareça no código e não esteja no catálogo: entra
  no grupo que fizer sentido e é avisada ao Hugo na entrega.

## Decidido com o Hugo (30/11)

- `chaves.yaml` (raiz, versionado): `expedicao.reentrega_automatica` (pausada
  em 28/11) e `finalizar_rotas_entregues.fechar_app_nao_iniciada` aparecem no
  grupo só de consulta, sem botão. Continuam mudando por commit + deploy.
- Homologação: a bancada não é usada (está com `recebimento-etapas` e só roda
  painel e portal). Prova: testes automáticos, tela mostrada ao Hugo rodando
  local em outra porta e, depois do deploy, conferência de que nenhum estado
  mudou em produção.
- Depois de ver a tela (30/11): chave nova `atualizacao_motoristas.renomear_grupos` (renomear
  grupos de WhatsApp dos motoristas, 33 chaves no total) e o item "Liberações" do menu sai de
  "Clientes" e vai para o grupo "Sistema".
- Desenho aprovado; segue para o plano.

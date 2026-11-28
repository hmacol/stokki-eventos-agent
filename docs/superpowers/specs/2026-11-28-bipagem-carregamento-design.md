# Bipagem das caixas no carregamento (etapa 2 de 3)

Data: 28/11/2026. Pedido do Hugo. Estado: desenho aprovado ("vamos seguir", 28/11), nada
implementado.
Etapa 1 (etiqueta de volume com QR único por caixa) está em produção desde 28/11:
`docs/superpowers/specs/2026-11-28-etiqueta-volume-pedidos-stokki-design.md`.

## Por quê

Hoje o caminhão sai sem nenhuma prova de que todos os pedidos da rota subiram. O Hugo quer
que o carregador bipe a etiqueta de cada caixa no carregamento, para o sistema provar, caixa
a caixa, o que foi carregado. Na etapa 3 (fora deste documento) a rota com carregamento
fechado libera, no app do motorista, o checklist de carregamento com a foto do baú.

## O que o Hugo decidiu

- Quem bipa é o **carregador**, caixa por caixa (não existe palete fechado).
- **Faltou caixa, o carregador resolve na hora:** marca o pedido como não carregado, com
  motivo; o pedido sai da rota e volta ao pool, como no checklist de hoje. Pedido incompleto
  não vai: é tudo ou nada por pedido.
- **Pedido da rota sem etiqueta nossa:** o carregador confirma à mão, informando quantas
  caixas subiu; fica registrado (quem, quando) e o escritório vê a lista para cobrar a
  etiquetagem. A operação não para.
- **Rota que sai sem carregamento fechado:** a Torre e o planejamento mostram um selo por
  rota, e sai um aviso no grupo da logística.
- Caminho de construção **A**: tela "Carregar" dentro do app do galpão (ver Caminhos).

## Objetivos

- O carregador escolhe a rota, bipa as caixas e fecha o carregamento pelo celular da doca.
- Bipe errado é recusado na hora, com o motivo (caixa de outra rota, etiqueta anulada, caixa
  repetida, pedido fora de rota).
- O escritório enxerga, por rota, se o carregamento foi conferido, está em andamento ou não
  foi feito, e quais pedidos subiram sem etiqueta.
- O que for gravado aqui é o que a etapa 3 vai consultar para liberar o motorista.

## Fora desta etapa

- Qualquer mudança no app do motorista e no checklist dele (`nucleo/carregamento.py`,
  chave `api_motorista.checklist_carregamento` segue DESLIGADA).
- Travar a saída do caminhão: aqui é registro, selo e aviso. A trava vem na etapa 3.
- Retirada no galpão e coleta de transportadora (não estão em rota; têm a folha de coleta).
- Ordem de carregamento (última entrega primeiro), ocupação do baú, peso.
- Funcionar sem rede.
- Etiquetar pelo celular da doca (a etiquetagem continua no computador).

## O que não pode acontecer

- Uma caixa contar duas vezes na mesma rota, ou contar para a rota errada.
- Pedido sair da rota por engano de toque: nada sai da rota antes do **Fechar carregamento**.
- Pedido ser cancelado: "não carregado" só tira da rota (volta ao pool), como hoje.
- A tela travar a operação por falha nossa: toda recusa diz o motivo e o que fazer.
- Aviso em massa no grupo no dia em que ligar: o aviso tem chave própria, desligada.
- A bancada de homologação escrever na Vuupt (lá a retirada da rota é simulada).

## Caminhos considerados

- **A. Tela "Carregar" no app do galpão (escolhido).** Mesmo login, mesmo PIN de operador,
  leitura por câmera e por leitor já prontas (`templates/wms.html`). Tabelas novas para os
  bipes. Custo: o `wms.html` cresce mais.
- **B. Página própria fora do app do galpão.** Mais leve para bipar, mas refaz a
  identificação do operador e a câmera.
- **C. Bipagem no app do motorista.** Câmera nativa e funciona sem rede, mas quem bipa vira
  o motorista (ou o carregador precisa de login lá) e toda mudança depende de publicar o app.
- Descartado: guardar os bipes em `nucleo_carregamentos` (o registro do checklist do
  motorista é um por rota e nasce com a foto do baú; misturar amarraria esta etapa a um
  recurso desligado).

## Como funciona

### Fluxo do carregador

1. No app do galpão (celular da doca), toca **Carregar** no Início. Operador identificado
   pelo PIN, como nas outras telas.
2. Escolhe a rota: lista das rotas de **hoje e de amanhã** que ainda não saíram e não foram
   canceladas, com motorista, placa, número de pedidos e o andamento (12 de 31 caixas).
3. A tela da rota mostra cada parada com os pedidos e a contagem (3 de 5).
4. Bipa caixa por caixa (câmera ou leitor). Bipe certo soma no pedido e mostra um aviso
   verde grande com "PS-45352 · 3 de 5"; bipe recusado mostra vermelho com o motivo.
5. O que não fecha com bipe ele resolve tocando no pedido:
   - **sem etiqueta nossa:** "Carregado sem etiqueta" + quantas caixas subiram;
   - **faltou / não coube / não achou:** "Não carregado" + motivo (+ observação).
6. Quando toda parada está resolvida, **Fechar carregamento**. Só aí os não carregados saem
   da rota.

```
┌ Carregar · João Silva · ABC-1D23 ─┐
│ [ bipe a caixa            ] 📷    │
│                                   │
│   ✔ PS-45352   2 de 2             │
│                                   │
│ 12 de 31 caixas · 3 de 9 paradas  │
├───────────────────────────────────┤
│ 1 MARCHEF · Empório Alphaville    │
│   PS-45360              3 de 5    │
│ 2 M. DOLORES · Mercado Bom        │
│   PS-45358              0 de 1    │
│ 3 FABENNE · Mercado Exemplo     ✔ │
│   PS-45352              2 de 2    │
│ 4 MOMBAK · Padaria Central        │
│   PS-45340        sem etiqueta    │
├───────────────────────────────────┤
│ [ Fechar carregamento ]           │
└───────────────────────────────────┘
```

O desenho acima é rascunho. **Antes de codar a tela, mostrar a prévia ao Hugo** (regra dele
para tela nova), em tamanho de celular.

### De onde vêm a rota e os pedidos

- Rotas: `nucleo_rotas` (`data_rota` hoje ou amanhã, `status` PLANEJADA ou ACEITA, sem
  `cancelada_em`). Motorista em `motorista_nome`; placa pelo cadastro do motorista
  (`motoristas.placa`, mesma consulta de `nucleo/carregamento._veiculo`).
- Paradas: `nucleo_paradas` da rota, na `ordem`, situação diferente de CANCELADA.
- Pedidos da parada: o `codigo` da parada pode trazer mais de um pedido (`PS-1, PS-2`) e
  reentrega (`PS-1-R1`). Vira lista de códigos base com `nucleo/prontidao_stokki.codigos_base`
  (reentrega = mesmo pedido, mesma caixa).
- Caixas esperadas de cada pedido: o conjunto ativo de `expedicao_volumes` daquele código
  (etapa 1). Sem conjunto ativo = "sem etiqueta nossa".
- **Parada que não é pedido** (código que não é `PS-<n>`, como a parada fixa "COLETA QUATRO
  ESTRELAS", que busca mercadoria no cliente): não tem caixa pra subir. Fica **fora da
  conferência**: aparece na lista como "coleta: nada a carregar", não pede bipe, não entra
  nas contagens e nunca pode ser marcada como não carregada por esta tela.
- **Parada `PS-<n>-C1`** (recoleta de canhoto): também **fora da conferência**. É o clone
  que `validacao_checklists/validar_checklists.py` cria quando a foto do canhoto de um pedido
  já ENTREGUE é reprovada: o motorista volta ao cliente só para buscar o canhoto, sem
  mercadoria. Aparece como "recoleta de canhoto: nada a carregar". Regra: o último sufixo do
  código é `-C<n>` → fora; `-R<n>` → reentrega, conta como o pedido base. (O código de hoje,
  `prontidao_stokki._codigo_base` e o regex de `expedicao_volumes.codigo_base`, só conhece o
  `-R`; o `-C` é tratado antes de chegar neles.)
- Tudo isso é lido a cada abertura/atualização da tela: se o escritório põe ou tira pedido da
  rota, a lista muda sozinha.

### Regras do bipe

O texto bipado é o QR da etapa 1, `FV|<PS>|<n>|<total>|<id>`. Vale o `<id>` (a caixa).

| Situação | Resposta |
|---|---|
| caixa ativa, de pedido desta rota, ainda não bipada | conta; mostra `PS · n de total` |
| caixa já bipada nesta rota | recusa: "caixa 2 do PS-45352 já foi bipada (Ana, 05:12)" |
| caixa de pedido que está em outra rota de hoje/amanhã | recusa: "essa caixa é da rota do João Silva" |
| caixa de pedido que não está em rota nenhuma | recusa: "PS-45352 não está nesta rota" |
| etiqueta anulada (o total mudou) | recusa: "etiqueta antiga do PS-45352: use a nova" |
| pedido marcado como não carregado | recusa: "PS-45352 está como não carregado; desfaça antes" |
| QR do piloto do galpão (4 campos, sem id) | recusa: "etiqueta sem identificação da caixa: confirme o pedido à mão" |
| texto que não é etiqueta de volume | recusa: "isso não é etiqueta de caixa" |

- **Desfazer:** tocar no pedido mostra as caixas bipadas; dá para desfazer uma (a caixa
  desceu) ou todas. O bipe desfeito fica gravado, marcado como desfeito.
- **Etiqueta que não lê** (rasgada, molhada): o carregador digita o número da caixa no pedido
  ("caixa 3"); conta igual, registrado como **digitado**. Decisão minha, ver abaixo.
- **Mesmo bipe duas vezes por rede ruim:** a segunda resposta é "já bipada", sem contar em dobro.
- Uma caixa pode ser bipada em rotas de dias diferentes (reentrega usa a mesma etiqueta): a
  regra de repetição é **por rota**.
- Se a etiquetagem trocar o total de um pedido depois dos bipes, as etiquetas antigas foram
  anuladas: os bipes delas deixam de contar e o pedido volta a "faltam caixas".

### Quando uma parada está resolvida

- **Carregada:** todos os pedidos da parada com todas as caixas ativas bipadas, ou
  confirmados como "carregado sem etiqueta".
- **Não carregada:** marcada com motivo. Motivos: os mesmos do checklist
  (`nucleo/carregamento.MOTIVOS_DESMARCAR`: "Não coube", "Não Encontrado", "Outros";
  "Outros" exige observação).
- A unidade de "não carregado" é a **parada** (é a unidade que sai da rota). Parada com dois
  pedidos em que um ficou incompleto: sai a parada inteira, e a tela avisa "o PS-2 vai junto".
- "Carregado sem etiqueta" só é oferecido para pedido **sem** conjunto ativo de etiquetas.
  Pedido etiquetado tem de ser bipado (ou as caixas digitadas).
- A confirmação "carregado sem etiqueta" é um fato daquele carregamento e **continua
  valendo** se o pedido for etiquetado depois (o escritório vai ser cobrado justamente a
  etiquetar): não reabre o carregamento nem vira pendência, antes ou depois do Fechar. O
  carregador pode desfazer a confirmação e bipar, se quiser.
- Marcar "não carregado" num pedido com caixas já bipadas: a tela avisa "desça as N caixas já
  bipadas" e os bipes dele são desfeitos.

### Fechar o carregamento

- Só fecha com toda parada resolvida; senão a tela lista o que falta.
- Ao fechar, para cada parada não carregada, o sistema tira o pedido da rota pelo mesmo
  caminho do "Tirar da rota" do painel: `roteirizacao/edicao_rota.tirar_pedido` (rota da
  Vuupt; chamada interativa, uma tentativa, tempo curto) ou só local (rota do app próprio), e
  `rascunhos_rota.aplicar_efeitos_pos_remocao` (card do planejamento, auditoria, romaneio).
  Usuário da auditoria: `galpao:<nome do operador>`.
- Cada retirada é gravada em `nucleo_carregamento_itens` (com `removido_em`), que é de onde
  sai o selo **"Não carregado"** do pool (`nao_carregados_recentes`) e o que o checklist do
  motorista já entende como "esse já saiu".
- Falha ao tirar algum (Vuupt ocupada, pedido já começou): o carregamento **não fecha**; o
  que já saiu fica gravado, a tela diz qual falhou e por quê, e o Fechar de novo só repete o
  que falta. Mesmo comportamento do checklist.
- Se todas as paradas ficarem não carregadas, a rota fica vazia e a rotina de retirada
  cancela a rota (comportamento atual de `tirar_pedido`); a tela avisa antes de fechar.
- Fechado, grava quem fechou e quando, e os totais (caixas bipadas, caixas digitadas, pedidos
  sem etiqueta, paradas não carregadas).

### Depois de fechado

- **Reabrir:** o carregador pode reabrir enquanto a rota não saiu (subiu mais uma caixa,
  errou). O que já saiu da rota **não volta** por aqui; para isso é o escritório.
- **A rota mudou depois de fechada** (escritório incluiu pedido): o carregamento passa a
  "fechado com pendência" e o selo mostra "falta 1 pedido"; o carregador abre, bipa e fecha.
- **Trocou o motorista:** o carregamento é da rota (do caminhão já carregado) e continua
  valendo. Se a carga trocar de caminhão de verdade, o carregador reabre e desfaz/rebipa.
- **Rota cancelada e reenviada:** "Cancelar rota" no planejamento devolve a rota a
  "Pendentes de envio" e o reenvio cria outra linha em `nucleo_rotas` (outro `id`, mesmo
  `rascunho_id`). O carregamento **acompanha**: quando a rota nova tem o mesmo `rascunho_id`
  de uma rota cancelada que tinha carregamento, bipes, confirmações e o estado passam para a
  rota nova (mesma regra da troca de motorista: a carga já está no caminhão). O que mudou de
  pedido entre uma e outra aparece como pendência. Rota sem `rascunho_id` não herda.
- **Rota que já saiu:** a tela fica só para consulta; não aceita bipe nem fechar.

### Selo na Torre e no planejamento

Um selo por rota do dia, no card da rota (`painel_agentes/torre_controle.py` e
`painel_agentes/planejamento_rotas.py` + os templates deles):

- **Carregamento conferido · 31 caixas** (verde); com detalhe quando houver:
  "2 pedidos sem etiqueta", "1 não carregado", "3 caixas digitadas";
- **Carregando · 12 de 31** (amarelo);
- **Falta 1 pedido** (amarelo; fechado e a rota mudou);
- **Sem conferência** (cinza antes de sair; vermelho se a rota já saiu).

Mostrar o dado, não sigla. O selo só aparece com a chave ligada (ver Chaves).

Lista para o escritório cobrar a etiquetagem: na tela Etiquetar do app do galpão, um bloco
"Subiram sem etiqueta (últimos 7 dias)" com pedido, rota, quem confirmou, quantas caixas.

### Aviso no grupo da logística

- Quando: a rota de hoje passa a ter `iniciada_em` (motorista iniciou) e o carregamento não
  está fechado (sem conferência, carregando ou com pendência).
- Como: função nova em `notificar_whatsapp.py`, enviando com
  `despachar(..., grupo_id=whatsapp_notificacoes.grupo_logistica_id)`. Sem o id do grupo no
  config, cai no grupo de alertas, como o aviso de rotas sem baixa.
- **Uma mensagem por rodada, listando as rotas novas** (não uma mensagem por rota): os
  alertas internos dividem um teto diário (padrão 20) e 20 segundos entre envios; uma
  mensagem por rota, num dia ruim, comeria a cota de insucesso e de falha de execução.
- **Cada rota entra em uma mensagem só.** A barreira de repetição do `despachar` vale 120
  minutos; aqui a rota avisada fica gravada (padrão `_ja_enviada_alguma_vez`, como em
  `avisar_rotas_fracas`) e não volta.
- **Só rota que saiu há pouco:** a rodada considera rota com `iniciada_em` nos últimos 90
  minutos (a sincronização das rotas roda a cada 30 minutos). Assim, ligar a chave no meio do dia não despeja as rotas que já saíram, e uma
  parada da rotina não gera avalanche depois.
- Texto: "Saíram sem carregamento conferido:" + uma linha por rota, "<motorista> (<placa>),
  rota <nome>: 12 de 31 caixas bipadas" ou "... sem conferência nenhuma".
- Quem dispara: rotina nova de lote, a cada 10 minutos das 04h às 20h, que olha as rotas de
  hoje iniciadas (timer novo em `infra/`). O atraso entre o motorista iniciar e a rota
  aparecer como iniciada no nosso banco é o da sincronização que já existe.
- Aceita `--modo-teste` (não envia; mostra o que enviaria).

### O que é gravado (tabelas novas)

Nomes sugeridos; **conferir na VPS se estão livres** antes de criar (o banco local está
congelado). Já existem lá `expedicao_coletas*`, `expedicao_exclusoes`,
`expedicao_avisos_enviados`, `expedicao_volumes`.

`expedicao_carregamentos` — um por rota:

| campo | para quê |
|---|---|
| `rota_id` (único) | `nucleo_rotas.id` |
| `estado` | ABERTO ou FECHADO |
| `aberto_em`, `aberto_por` | primeiro bipe/ação |
| `fechado_em`, `fechado_por` | último fechamento |
| `caixas_bipadas`, `caixas_digitadas`, `pedidos_sem_etiqueta`, `paradas_nao_carregadas` | totais do fechamento |

`expedicao_carregamento_bipes` — um por caixa bipada:

| campo | para quê |
|---|---|
| `rota_id`, `id_caixa` | a caixa nesta rota (única entre os não desfeitos) |
| `codigo`, `numero` | pedido base e nº da caixa, para mostrar |
| `service_id` | a parada |
| `origem` | BIPE ou DIGITADO |
| `operador`, `bipado_em` | quem e quando |
| `desfeito_em`, `desfeito_por` | preenchidos ao desfazer |

`expedicao_carregamento_marcas` — o que foi resolvido sem bipe. "Carregado sem etiqueta" é
**por pedido** (uma parada pode juntar um pedido etiquetado e outro sem etiqueta); "não
carregado" é **por parada**:

| campo | para quê |
|---|---|
| `rota_id`, `service_id`, `codigo` | a parada e, no SEM_ETIQUETA, o pedido (vazio no NAO_CARREGADO) |
| `situacao` | SEM_ETIQUETA ou NAO_CARREGADO |
| `caixas` | quantas subiram (SEM_ETIQUETA) |
| `motivo`, `observacao` | NAO_CARREGADO |
| `operador`, `marcado_em` | quem e quando |
| `removido_em` | NAO_CARREGADO: quando saiu da rota (vazio = ainda não) |

Para a etapa 3, uma função única responde "o carregamento desta rota está conferido?"
(fechado e sem pendência). É o que o checklist do motorista vai consultar.

### Onde fica e quem acessa

- Tela **Carregar**: botão no Início do app do galpão (`/wms`), níveis do app (`galpao`,
  `total`, `operador`), operador do PIN obrigatório para toda ação que grava. Rotas sob
  `/api/wms/carregar/*`, já cobertas pela tela `wms` de `acesso_telas.TELAS`.
- Exige rede; sem rede a tela diz "sem conexão, repita o bipe" e não conta nada.
- Módulo de dados novo sem Flask (sugestão: `painel_agentes/expedicao_carregamento.py`),
  no estilo de `expedicao_volumes.py`.

### Chaves (config.yaml, tudo desligado por padrão)

```yaml
expedicao:
  carregamento_bipado:
    ativo: false                    # tela Carregar + selo nas telas
    avisar_saida_sem_conferencia: false   # aviso no grupo; só faz sentido com ativo: true
```

Duas chaves porque são dois momentos: o galpão começa a usar a tela (e o escritório vê o
selo) antes de o grupo receber aviso por toda rota que ainda sai sem bipagem. Ligar é
decisão do Hugo, pelo config da VPS.

### Homologação

A bancada nunca escreve na Vuupt. Lá, fechar um carregamento com parada não carregada
**simula** a retirada (grava tudo local e registra em `/homologacao/envios`), no mesmo
padrão de "Homologação: conclui simulada" das coletas. O aviso do grupo também só é
registrado.

## Decisões minhas (o Hugo pode trocar)

- Lista de rotas: hoje e amanhã, não iniciadas e não canceladas.
- Etiqueta ilegível: o carregador digita o número da caixa; fica marcado como digitado e
  aparece no selo. Alternativa mais dura: obrigar a reimprimir no computador.
- QR antigo do piloto do galpão (sem id da caixa) não é aceito no bipe: o pedido entra como
  "sem etiqueta" (confirmação à mão).
- "Não carregado" é por parada; pedido que divide a parada vai junto.
- Nada sai da rota antes do Fechar (protege contra toque errado); o custo é o escritório só
  ver o pedido de volta no pool depois do fechamento.
- Reabrir é livre para o carregador enquanto a rota não saiu.
- Troca de motorista não invalida o carregamento.
- Duas chaves (tela/selo e aviso).
- Aviso: uma mensagem por rodada listando as rotas novas (não uma por rota), rotina a cada
  10 minutos das 04h às 20h, só rota que saiu nos últimos 90 minutos (a sincronização das rotas roda a cada 30 minutos), cada rota avisada uma
  vez. O aviso divide o teto diário dos alertas internos (padrão 20).
- Parada que não é pedido (coleta no cliente) fica fora da conferência.
- Rota cancelada e reenviada herda o carregamento pelo rascunho de origem.
- "Carregado sem etiqueta" continua valendo se o pedido for etiquetado depois.
- Bloco "Subiram sem etiqueta" fica na tela Etiquetar do galpão (não numa tela nova).
- Parada `-C1` (recoleta de canhoto) fica fora da conferência: respondido pelo código
  (`validar_checklists.py`: clone de pedido já entregue, só para buscar o canhoto), não pelo
  Hugo. Se na prática ela levar mercadoria, a regra muda para "conta como o pedido base".

## Fica para quem for construir

- Nomes finais de tabelas, módulo e rotas; índices (inclusive o índice único de caixa ativa
  em `expedicao_volumes`, pendência da revisão da etapa 1).
- Onde exatamente o selo entra em cada card (Torre e planejamento) e como buscar o estado de
  todas as rotas da tela em uma consulta só.
- Como a tela atualiza quando duas pessoas bipam a mesma rota (recarregar a cada bipe ou
  consulta periódica curta).
- Som e vibração do bipe (o app já tem `bip(ok)`), tamanho do aviso verde/vermelho.
- Nome do timer do aviso e do script; onde o script mora.
- Como simular a retirada na homologação (o gancho que as coletas usam).
- Testes: `unittest` de dentro de `painel_agentes/` para dados e rotas (cada linha da tabela
  de regras do bipe, desfazer, digitado, sem etiqueta, não carregado, fechar com falha na
  retirada e repetir, reabrir, rota que mudou, duas conexões bipando a mesma caixa); teste
  da função de aviso no padrão de `test_notificar_whatsapp.py`; ensaio no navegador em
  tamanho de celular com banco temporário.
- Atualizar `MAPA_DO_SISTEMA.txt` no mesmo commit de cada peça.

## Dependências e riscos conhecidos

- **Só prova o que tem etiqueta.** Em 28/11 havia cerca de 350 pedidos prontos sem etiqueta
  nossa; enquanto o galpão não etiquetar tudo, o selo vai mostrar muitos "sem etiqueta".
- **Tirar da rota fala com a Vuupt** na hora do fechamento (madrugada): Vuupt ocupada faz o
  fechamento esperar e repetir. O painel já faz essa mesma chamada no "Tirar da rota".
- **Rota iniciada chega com atraso** ao nosso banco quando a rota é da Vuupt: o aviso pode
  sair minutos depois da saída.
- O id do grupo da logística ainda não está no config da VPS.

## O que esta etapa deixa pronto para a etapa 3

- Por rota: carregamento conferido ou não, quem fechou e quando, o que ficou.
- Os pedidos não carregados já fora da rota e gravados onde o checklist do motorista olha.
- Etapa 3: o checklist do app passa a exigir carregamento conferido e fica só com a foto do
  baú. As pendências dele (tirar o worker de romaneio de dentro do `motorista-api`, validar
  o carregador antes da foto, erro no envio duplo, publicar o app) continuam valendo.

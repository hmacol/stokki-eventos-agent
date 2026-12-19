# Cross via Pedido de Entrada

Data: 18/12/2026. Decisões do Hugo nas conversas de 16 a 18/12/2026. Revisado por um leitor independente
(builder check) em 18/12; as contradições que ele achou no código estão corrigidas abaixo.

## Intenção

Hoje o Cross entra como pedido de saída: o cliente sobe a NF de venda no portal, o PS nasce na Stokki com um item
`XD<EMBARCADOR>` e a nota original é colocada por "Trocar NF". A rotina das 18:06 avança todo PS Cross "Aberto"
e a das 19h40 põe em rota. Não há registro de **quando a mercadoria chega** nem de **quantos volumes chegaram**, e
o pedido pode ir para rota antes de existir no galpão.

O fluxo novo começa pela entrada: o cliente anuncia a NF que vai mandar, o galpão recebe e confere os volumes na
tela Receber, etiqueta na conferência, e só então o pedido avança e entra em rota.

Direção de longo prazo (Hugo, 18/12): operar esses pedidos **só no núcleo e no nosso sistema**, sem a Stokki.
Nesta entrega a Stokki continua recebendo o `#PE` (por planilha) e o PS, porque o pool e a rota ainda dependem dela;
tirar o PS da Stokki fica para o projeto "Rota nasce no núcleo".

## Objetivos

- O cliente lança a NF de venda na aba **Pedidos de Entrada** do portal. **O tipo sai do destinatário da nota**
  (Hugo, 18/12): destinatário = CNPJ da Fresh Log → armazenagem; qualquer outro → Cross. O cliente não escolhe.
- Fluxo padrão **para todos os clientes** (Hugo, 18/12), menos os de Full Cross (próximo projeto).
- O PS existe desde o lançamento (o cliente acompanha no portal), mas **não pode ser roteirizado nem avançado**
  até a conferência e a etiquetagem.
- O galpão recebe pela tela **Receber** de sempre, juntando no mesmo caminhão notas de **empresas do mesmo grupo**
  (caso Marchef), e confere **volumes**, não produtos.
- O galpão **etiqueta na conferência**.
- Fechada a conferência: o `#PE` recebe baixa na Stokki e o PS avança sozinho para "Aguardando Transportador".

## Fora do escopo

- Mudar o Cross antigo (Quatro Estrelas, Dourado, Fruta Fina e os outros): segue na rotina das 18:06 como hoje.
- Conferir produto a produto no Cross.
- Corrigir a quantidade do PS na Stokki quando o galpão conta diferente (Hugo: "deixar a Stokki como estiver").
- Tirar o PS da Stokki.
- Etiqueta impressa pelo cliente no portal (ramo `etiquetas-cliente-cross`): esta entrega não depende dele.
- **Full Cross** (Muai, Maíz, Vidaveg, Khappy; `interno.fluxos = full_cross`): **projeto seguinte** (Hugo, 18/12).
  A detecção pelo destinatário vale para ele, mas o resto não: o PS leva produtos reais, e a Stokki recusa PS sem
  saldo, que só nasce quando o `#PE` chega a "Recebido" lá. Desenho combinado: entrada com produtos reais →
  recebimento por produto montando o picking → baixa do `#PE` → PS criado a partir do XML guardado → conferência
  final monta o pedido → etiqueta e rota. Nesta entrega, embarcador `full_cross` continua como hoje.
- Criar o `XD` sozinho na Stokki para quem não tem.

## Anti-objetivos (falha mesmo funcionando)

- PS Cross via entrada ir para rota, ou ser avançado na Stokki, sem a mercadoria conferida e etiquetada.
- Saldo de `XD` cair na DOCA do nosso WMS e aparecer como estoque a guardar.
- O recebimento Cross virar "divergência" e mandar relatório de faltas ao cliente quando a contagem bateu.
- O documento do pedido deixar de ser a nota original.
- Os Cross antigos pararem de avançar.

## Piloto

**Grupo Marchef** (Hugo, 18/12). Lido na VPS em 18/12: 10 embarcadores (Marchef 60, Gourmar 61, Fonseca 62,
Três M 63, JEE 65, AOS Areia 66, Itaueira 67, Copacam 68, Almaz 69, Itaueira filial 0003 101), todos com
`interno.fluxos = armazenagem`, todos com `XD` ativo e marcado **CONGELADO** (`XDMARCHEF`, `XDGOURMAR`, `XDFONSECA`,
`XDTRESM`, `XDJEE`, `XDAREIASARGILA`, `XDITAUEIRA` ×2, `XDCOPACAM`, `XDALMAZ`).

- A Marchef **mistura Cross e armazenagem**; o tipo de cada nota sai do destinatário (seção 1). As notas de
  armazenagem dela vêm sempre para o CNPJ único da Fresh Log (Hugo, 18/12). `interno.fluxos` **não muda**.
- O caminhão chega **misturado entre empresas do grupo, com notas diferentes**.
- A Marchef usa login de grupo no portal (`portal_grupos`, `auth_cliente.empresas_do_login`).

## Restrições do sistema atual (verificadas no código em 17-18/12)

- Entrada do portal: `portal_cliente/entradas.py` (`portal_entradas`, `portal_entrada_itens`), uma entrada por NF
  (chave única). Vira `#PE` na Stokki pelo worker `portal_cliente/enviar_entradas_stokki.py`, volta como
  `wms_recebimentos` pela sincronização (`sincronizar_recebimentos_wms.py`, insert em `painel_agentes/wms_pedidos.py`)
  e é amarrada por `entradas.amarrar_recebimento`. **O Receber só enxerga o que existe na Stokki.**
- O worker manda XML pelo wizard `incoming/xml/multiple`, e a Stokki lê os SKUs do próprio XML (os produtos da NF).
  `portal_entrada_itens` só é usado no wizard de **planilha** (`ep.xlsx_pedido_stokki`), que manda `origin_id` vazio
  (não provado em produção) e é amarrado por `referencia` quando `origem='planilha'`.
- `entradas.validar_entrada`/`conferir_itens` recusam produto não cadastrado e avisam quando o destinatário não é
  a Fresh Log.
- `painel_agentes/wms_chegada.abrir()` junta N recebimentos numa chegada (`wms_chegada_recebimentos`), mas **recusa
  embarcadores diferentes** ("faça um Receber para cada embarcador"), porque relatório, e-mail e página de liberação
  mostram a chegada inteira para um dono só.
- Classe de temperatura da chegada: cadastro dos produtos das linhas (`_produtos_da_carga`); no Cross é o `XD`.
- Conferência cega (`painel_agentes/wms_conferencia.py`) só vale para embarcador com `etapas` em `wms.pilotos`
  (`_wms_recebimento_usa_etapas`); `aplicar()` lança ENTRADA na DOCA e chama `contabilizar_enderecamento`.
  O encerramento (`painel_agentes.py` ~l. 8383) e `entradas.sincronizar_status` comparam `qtd_enderecada` com o
  anunciado.
- `sincronizar_recebimentos_wms.fechar_finalizados_na_stokki`/`fechar_recebidos_na_stokki` fecham sozinhos o
  recebimento quando o `#PE` sai dos abertos na Stokki.
- Baixa de `#PE` na Stokki: rotas mapeadas só em leitura (área `provider`, POST `incoming/action` com `arrival`,
  `receiving`, `receipt`, `confirm_receipt`); **nunca provada**, e em 23/11 a conta provider não mostrava o botão
  de receber.
- PS Cross: envio do portal (`portal_cliente/enviar_stokki.py`, `nucleo/fluxo_embarcador.py` resolve o `XD`,
  quantidade = soma dos `qVol` ou 1) + fila `trocas_nf_pendentes` (`portal_cliente/trocas_nf.py`).
- Avanço do Cross: `stokki/conferir_cross_diario.py` (timer 18:06) pega todo embarcador com `cross` em
  `interno.fluxos` (menos `EXCLUIDOS`, Jersey Vale) e avança todo PS "Aberto"; `roteirizacao/rodada_cross_incremento.py`
  (19h40) avança de novo e põe em rota. O avanço clica "Pular Impressão". Perfis por cliente em
  `stokki/conferir_cross.py` `PERFIS`.
- Pool: `secaoDoItem` em `painel_agentes/templates/planejamento_rotas.html`. Três portas para a rota:
  `enviar_rascunho`, `incrementar_rotas`, `rascunhos_rota.adicionar_em_rota_enviada`. A prontidão
  (`nucleo/prontidao_stokki.STATUS_STOKKI_BARRA_ROTA`) só barra "On hold"/"Em espera": **"Aberto" passa**.
- Login concorrente na Stokki derruba a outra sessão.

## Caminhos considerados

- **A. PS nasce no fim da conferência.** Zero risco de pool; o cliente não vê o pedido antes da chegada.
- **B. PE só no nosso WMS, sem `#PE` na Stokki.** O `wms_recebimentos` depende de `id_stokki` e a sincronização
  fecha o que não está aberto lá. Fica para quando a operação sair da Stokki.
- **C. PS criado no lançamento, travado até a conferência (ESCOLHIDO pelo Hugo)**, com **categoria própria no pool**.

## Desenho

### 1. Lançamento (portal, aba Pedidos de Entrada)

- **Tipo pelo destinatário (Hugo, 18/12), sem seletor:** NF por XML com destinatário ≠ `portal_entradas.cnpj_freshlog`
  é Cross; igual é armazenagem; planilha é sempre armazenagem (não tem destinatário). Vale quando a chave está ligada
  e o embarcador está no piloto (ou a chave "todos" está ligada), e o embarcador **não** é `full_cross`. Fora disso
  continua como hoje (o aviso de destinatário e armazenagem). Sem `cnpj_freshlog` no config nada vira Cross.
- A prévia mostra o tipo detectado ("Cross · destinatário: <nome>") antes de o cliente confirmar.
- Cross sem `XD` do embarcador no catálogo: a nota é recusada com o motivo ("cadastre o produto XD do embarcador")
  e o atendimento é avisado, pelo aviso que o envio Cross já tem (`avisos_xd_ausente`, 1x por dia por embarcador).
- `interno.fluxos` não é usado nem alterado por esta regra (marcar `cross` em todos faria a rotina das 18:06 listar
  na Stokki os abertos de cada cliente todo dia).
- A prévia Cross pede o que a prévia de envio Cross já pede (agendamento, endereço de entrega, transportadora),
  reaproveitando as mesmas validações. Se o PS seria recusado (fora de área, cliente bloqueado, NF já enviada),
  a entrada também é recusada, com o motivo. *(decisão do Claude)*
- O aviso "destinatário não é a Fresh Log" não vale para Cross.
- Do mesmo XML saem:
  - **Entrada**: `portal_entradas` com `fluxo = 'cross'` e **uma linha** `XD<EMBARCADOR>`, quantidade = soma dos
    `qVol` (ou 1). Vai para a Stokki como `#PE` **pelo wizard de planilha** (referência = número da NF). O primeiro
    envio real do piloto prova o wizard de planilha (`origin_id` vazio).
  - **PS**: pelo envio Cross que já existe (`XD` + troca de NF para a original).
- Ligação entre os dois pela chave da NF (mesmo embarcador).
- Cancelar a entrada Cross cancela o PS enquanto nada foi conferido.

### 2. Pool e rotinas: "Cross: aguardando chegada"

- O servidor marca `aguardando_chegada` no PS ligado a uma entrada Cross ainda não conferida e etiquetada.
- `secaoDoItem` põe esses itens numa seção nova **"Cross: aguardando chegada"**, verificada antes de qualquer outra.
- **Trava no servidor** nas três portas (`enviar_rascunho`, `incrementar_rotas`, `adicionar_em_rota_enviada`): recusa
  com o motivo ("Cross aguardando chegada da mercadoria") na tela e no log. Não há segunda proteção.
- `conferir_cross_diario.py` (18:06) e `rodada_cross_incremento.py` (19h40) **pulam todo PS que veio por Pedido de
  Entrada**, conferido ou não: o avanço desses é só o da seção 4. Isso é obrigatório antes de pôr `cross` no fluxo da
  Marchef (senão a rotina pega os PS dela). Os Cross antigos não mudam.

### 3. Chegada, conferência e etiqueta

- **Receber com o grupo**: `wms_chegada.abrir()` passa a aceitar recebimentos de embarcadores diferentes **quando
  todos são do mesmo grupo do portal** (`portal_grupos`: mesmo `cnpj_login`). Relatório de recebimento, e-mail
  "sua carga chegou" e link de liberação vão para o **login do grupo** e listam as notas por empresa.
  Vale para qualquer carga do grupo (Cross e armazenagem). *(decisão do Claude)*
- Total da chegada = soma dos volumes esperados dos PEs, mostrado no Receber.
- Temperatura pelo `XD` (Marchef: CONGELADO).
- **Conferência cega para todo PE Cross**, mesmo de embarcador fora de `wms.pilotos`/`etapas`; a armazenagem do
  mesmo embarcador segue o que já é hoje. *(decisão do Claude)*
- Conta volumes, NF por NF.
- **Etiqueta na conferência**: ao confirmar a contagem de uma NF, o galpão imprime as etiquetas de volume do PS
  (uma por volume contado, pela fila de impressão que já existe).
- Ao finalizar a conferência de um PE Cross: **não lança na DOCA** e não abre Guardar, mas grava a quantidade contada
  como endereçada (`qtd_enderecada`), para o encerramento e o status do portal fecharem sem "divergência".
- Contagem ≠ NF: no nosso lado vale a **contagem do galpão** (volume da parada, etiqueta, bipagem); o escritório é
  avisado; **a Stokki fica como está** (o PS lá continua com os volumes da NF).

### 4. Depois da conferência (automático)

Em ordem, por PE Cross conferido e etiquetado:

1. **Baixa do `#PE` na Stokki** (área provider, `incoming/action`). Antes de construir: uma sonda só de leitura
   para descobrir por que a conta provider não mostrava o botão; o primeiro POST real é no piloto, com OK do Hugo.
   A sincronização não pode fechar nem reabrir errado o recebimento que já fechamos.
2. O PS perde `aguardando_chegada` e sai da seção do pool.
3. **Avanço do PS** de "Aberto" a "Aguardando Transportador" na Stokki, logo após a conferência, reaproveitando
   `conferir_cross`/`avancar_cross` (perfil do `XD` de cada empresa do grupo). Como a Stokki ficou com a quantidade
   da NF, o avanço usa o N da NF.

Falha em qualquer passo fica registrada com o motivo e avisa o escritório; sem retentativa infinita.
Chave liga/desliga nova no catálogo (`chaves_sistema.py`, em `/liberacoes`), **desligada** no início: desligada,
o PS conferido fica numa lista "Cross recebidos" e o avanço é disparado à mão.

### 5. O que o cliente vê

- Pedidos de Entrada: "Aguardando chegada" → "Recebido (N volumes)" → divergência, se houver.
- O PS aparece nos envios desde o lançamento, com status "Aguardando chegada" até a conferência.

### 6. Chaves

- `portal_cliente.cross_entrada.ativo` + `piloto_cnpjs` (os 10 CNPJs da Marchef) e
  `portal_cliente.cross_entrada.todos` (estende a todos os clientes, menos Full Cross), as duas desligadas.
- Chave do pós-conferência automático (seção 4), desligada.
- A chave só é ligada depois da trava (seção 2) estar em produção.

## Deixado para o construtor

- Onde guardar `fluxo` e a ligação entrada ↔ PS.
- Como o pool descobre `aguardando_chegada` (consulta ao `dados.db` na montagem do pool, como a prontidão).
- Como a conferência sabe que o recebimento é Cross (entrada amarrada, ou SKU `XD`).
- Perfis do `conferir_cross` para os `XD` da Marchef.
- Layout da etiqueta (usar a etiqueta de volume que já existe).
- MAPA_DO_SISTEMA.txt atualizado no mesmo commit.

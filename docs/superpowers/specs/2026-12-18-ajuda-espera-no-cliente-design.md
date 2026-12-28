# Motorista esperando no cliente: ajuda por motivo, acionamento do embarcador e cobrança

Data: 18/12/2026. Desenho conversado com o Hugo em 18/12; aguardando a aprovação dele neste documento.
Base de código: `origin/master` (o `master` local está bem atrás e cheio de alterações de outras
sessões: trabalhar em worktree próprio a partir de `origin/master`).
Revisado por um leitor independente em 18/12; os achados dele estão incorporados e marcados "(revisão)".

## Por quê

Quando o motorista fica preso num destinatário (nota com problema, pedido não reconhecido, sem
agendamento, fila), quem resolve é o embarcador, que fala com o cliente dele. Hoje o motorista
precisa avisar a Fresh Log, e a Fresh Log precisa avisar o embarcador à mão. O Hugo quer encurtar
esse caminho **sem pôr o motorista para falar com o cliente**: o motorista diz o motivo com um toque,
o sistema aciona o embarcador sozinho, cobra se ele não responder, e o motorista fica sabendo que
alguém está cuidando.

Sucesso para o Hugo: o embarcador é avisado em menos de 1 minuto depois do toque do motorista, decide
pelo link sem ninguém da Fresh Log no meio, e o motorista recebe a orientação sem precisar perguntar
de novo.

## Como é hoje (não refazer)

| Peça | Onde | Como funciona |
|---|---|---|
| Botão "Solicitar ajuda para este pedido" | `app_motorista/app/rota/[id].tsx` → aba Ajuda (`app/(tabs)/ajuda.tsx`) | Abre o chat já no pedido (`POST /api/atendimento/conversas {parada_id}`) |
| Chat do motorista | `nucleo/chamados_motorista.py`, `nucleo/assistente_motorista.py`, dados em `portal_chamados` (`portal_cliente/chamados.py`) | Pergunta "O que aconteceu?" com chips (`PROBLEMAS_ENTREGA`), depois conversa com o modelo; só vai para a logística se o motorista pedir. **Textos, chips e mensagens vêm todos do servidor** |
| Tela da logística | `/atendimento` do painel, aba "Motoristas" | Mostra todo chamado de motorista não resolvido |
| Grupo de WhatsApp de cada motorista | tabela `motoristas_grupos_whatsapp`, `nucleo/grupos_motoristas.py`, tela `/motoristas` | Vínculo confirmado à mão; já se envia mensagem nesses grupos |
| Envio de WhatsApp em grupo | `notificar_whatsapp.despachar(..., grupo_id=...)` sobre `integracao_openwa.py` | Tem teto diário por origem, intervalo entre mensagens, registro e trava de piloto |
| Links públicos sem login | `portal_cliente/link_liberacao.py`, `link_ciencia.py` (itsdangerous, salt próprio, página + POST) | Padrão a copiar para o link novo |
| Horário de chegada na parada | `nucleo_paradas.arrived_at` / `completed_at` | Rota do app: evento do aparelho. Rota Vuupt: vem do sincronismo (pode atrasar alguns minutos) |
| Chaves liga/desliga | `chaves_sistema.py`, tela `/liberacoes` | Chave nova entra no catálogo |

O que **não existe**: vínculo de embarcador com grupo de WhatsApp; link para o embarcador decidir;
qualquer cobrança automática; envio de push pelo servidor (o `push_token` é só guardado).

## Objetivo

1. O motorista escolhe o motivo numa lista e o embarcador é acionado na hora.
2. O embarcador decide o que o motorista faz por um link, sem login.
3. Sem resposta, o sistema cobra e depois escala para a logística.
4. O motorista é sempre orientado a aguardar e vê o que está acontecendo.
5. Com 30 minutos no local sem baixa, o sistema pergunta ao motorista se quer acionar o cliente.

## Fora desta versão

- Relatório de tempo de espera por destinatário (vai para a lista "Melhorias Fresh Hub").
- Ler a resposta que o embarcador escreve no grupo. O robô só envia; a decisão vale pelo link ou
  registrada pela logística.
- Push pelo servidor e mudanças de tela no app. A meta é sair **sem OTA**.
- Qualquer escrita na Vuupt ou na Stokki. A decisão do embarcador é uma orientação ao motorista; a
  baixa (entregue ou não entregue) continua sendo feita por ele como hoje.

## O que tornaria isto um fracasso

- Mensagem real saindo para grupo de embarcador antes de o Hugo liberar.
- Cobrança sem fim, ou mais de um acionamento aberto para a mesma parada, enchendo o grupo do cliente.
- Motorista recebendo "pode retornar" que o embarcador não deu.
- Motorista sem acionamento porque o embarcador não tinha grupo vinculado.

## Caminhos considerados

1. **Pendurar no chat de ajuda que já existe (escolhido).** O motivo abre o chamado como hoje e cria
   o acionamento; link no padrão dos links públicos do portal; rotina de 1 em 1 minuto para cobrança,
   prazos e os 30 minutos. A logística acompanha na tela que já usa, e como o chat é dirigido pelo
   servidor não precisa de atualização do app.
2. **Módulo separado com tela própria "Motoristas aguardando".** Visão dedicada, mas cria uma segunda
   fila para a logística e repete o que o chat já faz.
3. **Cobrança disparada pelo app.** Descartado: app fechado não cobra.

O Hugo deixou o "como" comigo; segui o caminho 1.

## Desenho

### 1. Lista de motivos no chat (decidido pelo Hugo, com acréscimos meus)

Ao tocar em "Solicitar ajuda para este pedido", a pergunta passa a ser **"Que tipo de ajuda você
precisa?"** com:

| # | Motivo | Aciona o embarcador? |
|---|---|---|
| 1 | Demora com o cliente vazio (possível problema na nota) | Sim (Hugo) |
| 2 | Problema de nota fiscal confirmado com o cliente | Sim (Hugo) |
| 3 | Espera já passa de 30 minutos | Sim (Hugo) |
| 4 | Cliente não reconhece o pedido | Sim (Hugo) |
| 5 | Pedido sem agendamento | Sim (Hugo) |
| 6 | Local fechado / ninguém atende | Sim (**escolha minha**: o embarcador é quem consegue ligar para o cliente) |
| 7 | Não achei o endereço | Não: segue o fluxo de hoje |
| 8 | Produto faltando ou avariado | Não: segue o fluxo de hoje |
| 9 | Outro | Não: segue o fluxo de hoje |

Os motivos 7 a 9 já existem e continuam com o assistente e a logística. A lista atual
(`PROBLEMAS_ENTREGA`) é substituída por esta; "Cliente recusou ou não reconhece" vira o 4,
"Demora pra receber / fora do horário" vira o 3 e "Nota, boleto ou canhoto" vira o 2.

Com a chave desligada, ou para motorista fora do piloto (seção 9), vale a lista e o fluxo de hoje,
sem mudança nenhuma.

Quando o motivo aciona (revisão; **escolhas minhas**):

- Só em **parada em aberto**. Parada já baixada (entregue, parcial, não entregue) ou cancelada mostra
  a lista de hoje e segue o fluxo de hoje: problema de canhoto depois da entrega não aciona ninguém.
- Parada em aberto **sem chegada registrada** aciona do mesmo jeito; o tempo de espera conta do
  toque e a mensagem ao embarcador não diz "no local desde".
- A lista aparece por dois caminhos (botão da parada e aba Ajuda → assunto → pedido); a regra vale
  igual nos dois.

Motivo que aciona **não passa pelo modelo**. O motorista lê na hora "Recebido. Estamos acionando o
embarcador agora. Aguarde mais um instante no local." e, assim que o aviso sai de verdade (alguns
segundos depois), a resposta fixa:

> Já avisamos o embarcador às 10:32. Aguarde mais um instante no local: estamos em contato com o
> cliente. A orientação chega aqui e no seu grupo.

Com as opções "Falar com a logística" (como hoje) e, nos motivos 1 e 2, o convite para mandar a foto
da nota pelo botão de câmera que o chat já tem. Foto enviada no chamado aparece na página do link.

### 2. O acionamento

Um registro novo por espera (tabela nova; sugestão de nome `esperas_cliente`), ligado ao chamado e à
parada, guardando: motivo, origem (motorista ou pergunta dos 30 minutos), quando chegou, canal usado
(grupo, e-mail), cada envio feito, a decisão (qual, quem, quando, texto), prazo de espera e como
terminou.

Regras:

- **Um acionamento aberto por parada, e a trava é pela parada, não pelo chamado** (revisão: pela aba
  Ajuda o motorista consegue abrir um segundo chamado para a mesma parada; o segundo toque não pode
  disparar de novo, só mostrar o andamento do que já está aberto).
- **Paradas do mesmo embarcador, destinatário e endereço** (o "grupo de baixa" do app) viram um
  acionamento só, com todos os códigos na mensagem. (**Escolha minha.**)
- **Vários embarcadores no mesmo endereço** (confirmado pelo Hugo em 18/12): cada embarcador
  tem o seu acionamento, o seu link e decide só pelos pedidos dele. Motivos que são do local (1, 3 e
  6) acionam todos os embarcadores com pedido em aberto naquele endereço na rota; motivos que são do
  pedido (2, 4 e 5) acionam só o embarcador do pedido tocado. A orientação ao motorista sempre diz de
  quais pedidos é ("Retorno autorizado para o PS-12345"), para ele não sair com a carga de outro.
- **Termina sozinho** quando a parada recebe a baixa (entregue, parcial ou não entregue): a cobrança
  para, o grupo do embarcador recebe uma linha de encerramento ("Entrega concluída às 10:58") e o
  link passa a só mostrar o registro. (**Escolha minha** a mensagem de encerramento.)
- **Também termina** (revisão; **escolha minha**) quando o motorista reagenda a parada (ela volta a
  pendente e ele vai embora), quando a parada ou a rota é cancelada e quando a logística resolve o
  chamado. Nesses casos a cobrança para e o grupo do embarcador recebe uma linha dizendo o que houve.

### 3. Mensagens de WhatsApp

**No grupo do embarcador** (texto proposto):

> 🚚 *Motorista aguardando no destinatário*
> Pedido PS-12345 · NF 4567
> Destinatário: Mercado Bom Preço (Pinheiros)
> Motivo: Problema de nota fiscal confirmado com o cliente
> No local desde 10:02
>
> Diga o que o motorista deve fazer: https://app.freshhub.com.br/cliente/espera/…

**No grupo do motorista:**

> João, já acionamos o embarcador sobre o pedido PS-12345 (Mercado Bom Preço). Aguarde mais um
> instante no local: estamos em contato com o cliente. A orientação chega aqui e no app.

O nome do embarcador nas mensagens segue o nome curto (regra dos relatórios).

### 4. Cobrança e escalada (7 minutos é do Hugo; o limite é proposta aprovada por ele)

Contado do primeiro aviso, enquanto não houver decisão nem baixa:

| Minuto | O que sai |
|---|---|
| 7 | Cobrança no grupo do embarcador ("Ainda sem resposta · motorista há 41 min no local" + link) |
| 14 | Segunda cobrança, igual |
| 21 | Para de insistir no grupo. E-mail ao embarcador com o mesmo link; chamado entra na fila da logística (apita no `/atendimento`) e sai aviso no grupo da logística (`grupo_logistica_id`) pedindo para ligar |

A cada cobrança o motorista recebe uma mensagem **no chat do app** ("Cobramos o embarcador de novo
às 10:39. Aguarde mais um instante."). No grupo de WhatsApp dele só saem o aviso inicial, a escalada
e a decisão, para não encher o grupo. (**Escolha minha** essa divisão.)

As mensagens ao motorista no chat entram como fala do assistente, não como aviso de sistema
(revisão: só fala de assistente ou da equipe acende o contador da aba Ajuda), e cada uma leva de
novo a opção "Falar com a logística" (cada fala nova apaga os botões da anterior).

**Embarcador sem grupo vinculado:** o primeiro aviso vai por e-mail com o link, e a logística é
avisada na hora (fila + grupo da logística), sem esperar os 21 minutos. As cobranças de 7 e 14
minutos não saem; o motorista recebe as mesmas mensagens.

**Aviso que não saiu** (teto do dia atingido, canal em pausa, gateway fora): tratado igual a
embarcador sem grupo, com o motivo gravado. O motorista nunca lê "já avisamos o embarcador" sem que
alguma coisa tenha saído de verdade: se nem o e-mail sair, o texto dele vira "A logística já foi
avisada e vai falar com o cliente". (Revisão; **escolha minha**.)

### 5. Página do link (decisões aprovadas pelo Hugo)

Sem login, no portal do cliente, no padrão de `link_liberacao.py`. O token carrega só o id do
acionamento e vale 48 horas (**escolha minha**).

```
Fresh Log · Motorista aguardando no destinatário
Pedido PS-12345 · NF 4567 · Mercado Bom Preço (Pinheiros)
Motivo: Problema de nota fiscal confirmado com o cliente
Motorista no local há 34 min            [fotos enviadas pelo motorista]

Seu nome: [______________]

O que o motorista deve fazer?
[ Já resolvi com o destinatário, vão receber agora ]
[ Aguardar mais 15 min ]   [ Aguardar mais 30 min ]
[ Pode retornar com a mercadoria ]
[ Outra orientação (escrever) ]
```

- **Nome obrigatório** (3 a 80 letras, como na liberação de recebimento): o link fica num grupo, então
  é o que registra quem decidiu. (**Escolha minha.**)
- **Já resolvi / Aguardar 15 / Aguardar 30:** vai direto ao motorista. A cobrança para. "Já resolvi"
  conta como 15 minutos de prazo. Se o prazo vencer sem baixa, o acionamento reabre: nova mensagem
  no grupo do embarcador ("O prazo venceu e o motorista continua aguardando" + link), a página volta
  a aceitar decisão e a contagem de 7/14/21 recomeça.
- **Pode retornar com a mercadoria:** antes de confirmar, a página mostra o aviso (texto aprovado
  pelo Hugo em 18/12): *"O retorno da mercadoria gera cobrança de reentrega conforme a tabela vigente."* e
  pede confirmação. Confirmado, o motorista recebe "Retorno autorizado pelo embarcador (Fulano,
  10:41). Registre a não entrega no app e siga a rota." É decisão final.
- **Outra orientação:** o texto **não** vai direto ao motorista. O chamado entra na fila da
  logística com o texto, e o motorista recebe "O embarcador mandou uma orientação; a logística já
  te passa." É final para o link.
- **Primeira resposta vale.** Quem abrir depois vê o que foi decidido, por quem e quando. A página só
  volta a aceitar decisão na reabertura por prazo vencido.
- A orientação chega ao motorista como mensagem no chat do app (acende o aviso da aba Ajuda) e no
  grupo de WhatsApp dele. A logística vê tudo no chamado, sem precisar aprovar (decisão do Hugo: a
  decisão é do embarcador).

**Decisão registrada pela logística:** no chamado, na tela `/atendimento`, um botão "Registrar
decisão do embarcador" com as mesmas opções, para quando ele responder por texto no grupo ou por
telefone. Grava o usuário do painel como quem registrou. (**Escolha minha**; sem isso a cobrança
continuaria rodando.)

### 6. Pergunta aos 30 minutos (aprovado pelo Hugo)

Parada de rota de hoje com chegada registrada há 30 minutos ou mais, sem baixa e sem acionamento:
o motorista recebe, **uma vez por parada**, a pergunta no chat do app (chamado novo ligado à parada,
ou o que já estiver aberto para ela) e no grupo de WhatsApp dele:

> Você está há 30 min no Mercado Bom Preço. Quer que a gente acione o cliente?
> [ Sim, acionar ]   [ Não, já estou sendo atendido ]

"Sim" abre o acionamento com o motivo 3. "Não" encerra a pergunta. Sem resposta, nada é acionado.

Atenção (revisão): hoje o servidor só interpreta botão de resposta quando o chamado está com o
assistente. Os botões desta pergunta e os do fluxo de espera precisam funcionar com o chamado em
qualquer situação (na fila, com atendente), senão o "Sim, acionar" vira texto comum.

Limite conhecido: em rota operada pela Vuupt a chegada depende do sincronismo, então a pergunta
pode sair alguns minutos depois dos 30.

### 7. Vínculo embarcador → grupo de WhatsApp

Tabela nova (sugestão `embarcadores_grupos_whatsapp`: embarcador, id e nome do grupo, quem
confirmou, quando). Na tela `/embarcadores` do painel, cada embarcador ganha o campo "Grupo de
WhatsApp", escolhido da lista de grupos que o robô enxerga (`integracao_openwa.listar_grupos`), com
sugestão pelo nome. Embarcadores do mesmo grupo econômico podem apontar para o mesmo grupo. O número
do robô precisa estar no grupo; grupo que o robô não enxerga não aparece para escolher.

### 8. Rotina

Um timer novo a cada minuto (padrão de `infra/stokki-publicar-ofertas-agendadas.timer`), rodando um
módulo novo no `nucleo/` que: envia o que ficou sem sair, cobra aos 7 e 14, escala aos 21, reabre
prazo vencido, encerra o que recebeu baixa e faz a pergunta dos 30 minutos. O primeiro aviso sai no
momento do toque (em segundo plano, para não travar a resposta ao motorista); a rotina é a rede de
segurança. Aceita `--modo-teste`. Transações curtas (o `dados.db` trava com transação longa).

Funciona a qualquer hora em que houver rota na rua. Escalada fora do horário da logística segue o
que o chat já faz (e-mail para a caixa da logística).

### 9. Liga/desliga e piloto

- Chave nova no catálogo de `chaves_sistema.py`, **desligada por padrão**, visível em `/liberacoes`.
  Desligada = fluxo de hoje, nada novo acontece.
- Trava de destino no padrão das outras (`forcar_destino_whatsapp`: ausente = não envia, número =
  piloto com o destino real na primeira linha, vazio = envio real). E-mail ao embarcador preso em
  `forcar_destino` como os demais.
- **Piloto por lista de motoristas** (revisão; **escolha minha**): enquanto a trava de destino não
  for envio real, só os motoristas de uma lista no config (como `api_motorista.ponte_vuupt.agentes`)
  entram no fluxo novo; os outros continuam no de hoje. Sem isso, motorista de verdade leria "já
  avisamos o embarcador" com a mensagem indo só para o número do Hugo. No piloto o Hugo faz o papel
  do embarcador: recebe a mensagem, abre o link e decide.
- Origem própria no `notificar_whatsapp` com teto diário próprio no config, para o volume destas
  mensagens não comer o teto dos outros avisos nem passar despercebido.
- Ligar o envio real é decisão do Hugo.

O que o `notificar_whatsapp` **não** dá pronto (revisão), e o construtor precisa tratar:

- A trava de piloto não está no `despachar`: cada `avisar_*` escreve a sua.
- Origem que não entra nas listas de `_enviados_hoje` e `_teto` cai no teto interno compartilhado
  (20 por dia).
- A mesma assinatura não repete em 120 minutos: aviso, cada cobrança, reabertura e encerramento
  precisam de assinaturas diferentes.
- Há um intervalo global de 20 segundos, com espera, entre quaisquer envios: com vários acionamentos
  ao mesmo tempo as mensagens saem em fila, e nada disso pode segurar a resposta ao motorista nem
  uma transação aberta no banco.

## Restrições

- Nada escreve na Vuupt, na Stokki ou na Lalamove.
- Telas e links seguem `app.freshhub.com.br/<serviço>` com `url_for()`.
- Rejeição sempre com o motivo (tela, log e registro): acionamento que não saiu diz por quê.
- Tabela nova: conferir o nome no banco da VPS antes (o banco local está congelado).
- `MAPA_DO_SISTEMA.txt` atualizado no mesmo commit; timer novo conferido com `systemctl list-timers`
  antes de criar.
- Commit, push e deploy só quando o Hugo pedir.
- A homologação só tem painel e portal (revisão): serve para a página do link, o vínculo de grupos e
  o botão da logística. O toque do motorista e a rotina só rodam em produção, por isso o piloto por
  lista de motoristas da seção 9.

## Como provar que funciona

- Testes novos do módulo da rotina (cobrança nos minutos certos, escalada, reabertura, encerramento
  por baixa, um acionamento por parada, embarcador sem grupo, chave desligada) e da página do link
  (token inválido/vencido, primeira resposta vale, nome obrigatório, confirmação do retorno).
- Testes existentes continuam passando: `nucleo/test_chamados_motorista.py`,
  `portal_cliente/test_link_*.py`, suítes do `notificar_whatsapp`.
- Na homologação: página do link, vínculo de grupos e o botão "Registrar decisão do embarcador".
- Em produção, no piloto (motorista de teste na lista, destino no número do Hugo): abrir ajuda num
  pedido de teste, receber a mensagem, abrir o link, decidir, e ver a orientação no chat do
  motorista; depois deixar sem resposta e conferir as cobranças de 7 e 14 e a escalada de 21.

## Fica com quem for construir

- Como representar "aguardando embarcador" no chamado (status ou etapa) sem apitar a fila antes da
  escalada.
- De onde tirar o e-mail do embarcador (a mesma fonte dos avisos de entrega já existentes).
- Nomes finais de tabelas, colunas, chave e arquivo; desenho da página dentro do visual do portal.
- Se a mensagem dos 30 minutos no WhatsApp leva um link que abre o app na ajuda do pedido ou só o
  texto.

## Respondido pelo Hugo em 18/12

1. Vários embarcadores no mesmo endereço: vale a regra da seção 2 (cada um decide pelos seus
   pedidos; motivo do local aciona todos, motivo do pedido aciona só o dono).
2. Texto do aviso de reentrega no "Pode retornar": o da seção 5.
3. Teto diário de mensagens desta origem: 150 por dia.

O motivo 6 (local fechado) acionar o embarcador segue como escolha minha, apresentada ao Hugo sem
objeção.

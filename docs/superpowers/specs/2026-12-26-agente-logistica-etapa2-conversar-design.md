# Agente de Logística, etapa 2 (Conversar): casos, cobrança interna e necessidades ao atendimento

Data: 26/12/2026. Conversado com o Hugo em 26 e 27/12 e **aprovado por ele em
28/12** ("aprovado, pode escrever o plano da etapa 2"). Ramo `agente-logistica-etapa2` (worktree
`.claude/worktrees/agente-logistica-etapa2`, a partir de origin/master
67a71ca6).

Status: **desenho aprovado, nada construído**. Planos de construção:
`docs/superpowers/plans/2026-12-28-agente-logistica-etapa2a-casos-cobranca.md`
e `...etapa2b-necessidades-ia.md`. Continua o desenho geral de
`2026-12-25-agente-logistica-design.md` (aqui chamado "spec geral"). Onde os
dois divergem sobre a etapa 2, vale este.

Marcas usadas: **(Hugo)** é decisão ou frase dele. **[escolha minha]** foi
decidido por quem escreveu e pode ser derrubado. **[proposta]** é regra de
negócio que ele ainda não ditou: vale a proposta até ele corrigir.

## 1. Por quê

A etapa 1 está em produção desde 26/12 e mostra, por pedido, se a data vai
ser cumprida. Ela não faz ninguém agir: quem olha a tela e cobra as áreas
continua sendo o Hugo. A etapa 2 é o agente passando a agir sobre o risco:
abre um caso para o pedido que perdeu um marco ou a data, cobra quem resolve,
acompanha até o pedido sair e deixa escrito o que viu e o que fez.

Retrato da produção em 26/12 (124 pedidos em risco ou atrasados há até 30
dias):

- Todos esperam algo de dentro: 65 precisam entrar em rascunho ou rota e 59
  precisam ter a rota enviada com motorista.
- 57 tiveram insucesso. Cerca de 36 pedem conversa com o embarcador (fora do
  horário de recebimento 11, problema fiscal 9, cliente ausente ou local
  fechado 8, endereço incorreto 3, outros 5). Os outros 21 são internos,
  quase todos "não coletado".
- A Central de Atendimento recebeu 33 chamados em 30 dias. Um chamado por
  pedido em risco afogaria a tela.
- O sistema **já pergunta** ao embarcador, por e-mail com botões, o que fazer
  depois de cada insucesso (seção 5.4). Em 30 dias saíram 330 perguntas: 193
  respondidas e 137 sem resposta, que ninguém cobra.

## 2. Decisões do Hugo

| Assunto | Decisão |
|---|---|
| Quem fala com cliente e motorista (26/12) | "Esse assistente de logística só vai reportar ao assistente de organização e atendimento as necessidades. Quem vai tocar a comunicação toda tanto com motoristas quanto com clientes vai ser o atendimento." |
| Apoio da Quécia e áreas internas (26/12) | "agente pode falar direto." Não passa pelo atendimento. |
| Qual assistente (26/12) | É o Assistente do WhatsApp (ramo `assistente-whatsapp`, desenho `2026-12-26-assistente-whatsapp-agente-autonomo-design.md`), não o chat `/assistente`. Confirmado por ele na conversa daquele projeto; aqui a leitura foi dita a ele e não contestada. |
| Por onde a necessidade chega (26/12) | "Acho que pode chegar na Central mesmo." Central = tela `/atendimento`. |
| Enquanto o assistente não está ligado (26/12) | A necessidade vira chamado na Central e uma pessoa do atendimento trata. Quando o assistente ligar, ele assume os mesmos chamados. |
| Como construir (26/12) | "pode seguir pelo caminho 3": regra para o que é de dentro, IA só para pedido com insucesso. |
| Portão (26/12) | Vale só para ligar em produção (spec geral, 6.10). |
| Espera pela resposta do e-mail de insucesso (27/12) | "pode seguir com as duas propostas": um dia útil depois da primeira pergunta; cliente sensível, quatro horas úteis. Depois disso o atendimento cobra (seção 5.4). |
| Atendimento registrar a data do embarcador (27/12) | Mesma resposta: o nível atendimento registra a data pelo formulário da necessidade na Central e ela já muda a data devida (seção 5.6). |
| Como uma pessoa da equipe é chamada (26/12, na conversa do Assistente do WhatsApp) | "Sempre vamos considerar os aviso para a Quécia como avisos no Grupo Tratativas, se possível, marcando quem for o resposável, se for a quécia o celular de Logística, se for o Atendimento o celular do atendimento." |
| Apoio humano (25/12) | Tudo que o agente não resolver sozinho ele pede à Quécia, "como se fosse eu mesmo solicitando", pelo WhatsApp "a princípio". |
| Alterações no sistema (25/12) | Passam por aprovação de uma pessoa até haver confiança. |

## 3. Metas, não metas e o que seria fracasso

**Metas**

- Todo pedido que perde um marco ou a data tem um caso aberto, com dono do
  próximo passo e prazo.
- A Logística recebe, logo depois de cada marco, uma cobrança só, com a lista
  do que perdeu aquele marco e os clientes sensíveis primeiro.
- O que depende de cliente ou motorista chega ao atendimento como pergunta
  pronta, e a resposta volta ao caso como fato.
- Cada caso deixa um diário que serve para medir e, na etapa 5, aprender.
- Dá para ver por vários dias o que o agente **teria** enviado antes de ele
  enviar qualquer coisa (modo sombra).

**Não metas**

- Falar com cliente, motorista ou destinatário.
- Alterar pedido, agendamento, rota ou baixa. Quando a resposta pede uma
  mudança (remarcar, trocar endereço), quem faz é a pessoa, nas telas que já
  existem. A fila de aprovação com execução automática fica para as etapas 3
  e 4.
- Ler respostas no WhatsApp. Isso só existe no ramo do Assistente do
  WhatsApp; quando estiver em produção, a resposta citando a mensagem passa a
  valer (seção 9).
- Tratar o passivo inteiro no dia de ligar (seção 5.5).
- Sugerir em qual rota o pedido entra (etapa 4) e conferir baixa (etapa 3).

**Seria fracasso, mesmo funcionando**

- O grupo Tratativas ou a Central virarem ruído: mensagem demais, repetida,
  ou sobre pedido que a equipe já sabe por que está parado.
- Uma data devida mudar por interpretação da IA.
- Um chamado do agente aparecer para o cliente no portal ou para o motorista
  no app, ou disparar e-mail a eles.
- A apuração da etapa 1 parar porque o WhatsApp ou a IA falharam.

## 4. Caminhos considerados

| | Como é | Troca |
|---|---|---|
| 1. Tudo por regra, IA só redige | Tabela fixa: cada situação tem quem cobrar e o que pedir. | Previsível e barato. Insucesso varia demais e a regra fixa acaba perguntando a coisa errada. |
| 2. IA conduz todo caso | Cada pedido em risco vira um caso conduzido por IA. | Flexível. Seriam 124 conversas de IA para dizer "falta rota", e a Quécia receberia 124 mensagens. |
| **3. Regra para o que é de dentro, IA para o que tem insucesso** | Cobrança interna por marco, consolidada, sem IA. IA só no caso com insucesso, para decidir o que perguntar e a quem. | IA onde há o que interpretar (57 dos 124 hoje). Não depende de ler respostas no WhatsApp. |

**Escolhido: 3**, pelo Hugo, por recomendação de quem escreveu.

Sobre a entrega da necessidade enquanto o Assistente do WhatsApp não existe:
**A** (chamado na Central tratado por pessoa) contra **B** (esperar o
assistente). **Escolhido: A**, pelo Hugo. B prenderia este projeto ao outro.

## 5. Desenho

### 5.1 Visão geral

```
apuração da etapa 1 (a cada 15 min, só banco)
        |
   rotina nova "agir", logo depois de cada apuração
        |-- abre, atualiza e fecha CASOS          (regra, sem IA)
        |-- trilho interno: cobrança por marco    (regra, sem IA)
        |       '-> 1 mensagem no Tratativas, marcando a Logística
        |-- trilho com insucesso: IA lê a ficha e decide
        |       '-> NECESSIDADE
        |             |- ao atendimento -> chamado interno na Central
        |             '- à Logística    -> chamado interno na Central
        |           + 1 aviso no Tratativas, marcando o responsável
        '-- resposta registrada na Central -> fato no caso -> IA decide o próximo passo
```

A apuração continua sem rede. Tudo que usa rede (WhatsApp, IA) fica na rotina
nova, e uma falha dela nunca interrompe a apuração.

### 5.2 O caso

- **Abre** quando um pedido passa a EM_RISCO ou ATRASADO (atrasado só com
  data devida vencida há até 30 dias, o mesmo corte da aba "Atrasados
  antigos"). Um caso aberto por pedido-base.
- **Não abre** para SEM_DATA (retirada, área não atendida, aguardando data):
  o vigia já cobra esses. **[escolha minha]**
- **Fecha sozinho** quando o pedido ganha desfecho na etapa 1 (entregue,
  cancelado, retirado, sem registro) ou volta a NO_PRAZO. O caso guarda como
  terminou: entregue na data, entregue fora da data, voltou ao prazo,
  cancelado. Risco novo depois disso abre outro caso; a ficha mostra todos os
  casos do pedido.
- **Exceção: necessidade aberta segura o caso.** Pedido com insucesso volta a
  NO_PRAZO assim que a reentrega é planejada, mas a pergunta ao embarcador
  (janela, endereço, nota) continua valendo: sem a resposta, o motorista
  volta ao mesmo problema. Enquanto houver necessidade aberta, o caso só
  fecha por desfecho do pedido. **[escolha minha]**
- **Passou de 30 dias de atraso:** o caso fecha como "atrasado antigo" e o
  pedido segue só na aba dos antigos. **[escolha minha]**
- **Trilho:** "com insucesso" quando o pedido-base tem insucesso registrado
  e ainda não foi entregue; senão "interno". O fato `insucesso_motivo` da
  etapa 1 é o último insucesso do pedido-base mesmo depois de criada a
  reentrega, então a IA recebe também se a reentrega já existe e decide se
  ainda há o que perguntar. Um caso com insucesso também entra nas cobranças
  internas, porque ele continua precisando de rota (com a exceção da seção
  5.3).
- **Diário:** cada coisa que o agente viu ou fez no caso, com data e hora:
  abertura (situação, marco, motivo), mudança de situação, cobrança em que o
  pedido entrou, decisão da IA com o motivo, necessidade aberta, resposta
  recebida, "ciente" da equipe, encerramento.

### 5.3 Trilho interno: cobrança por marco, sem IA

Os marcos são os da etapa 1 (spec geral, 6.2): 16h do dia útil anterior
(liberado na Stokki), 22h30 da véspera (em rascunho ou rota), 05h30 do dia
(rota enviada), 10h do dia (com motorista e iniciada).

- Na primeira rodada depois de cada marco, **uma mensagem** no grupo
  Tratativas, marcando o celular da Logística, com os pedidos que perderam
  aquele marco. Sem pedido na lista, não há mensagem.
- **Atrasados e risco sem marco:** uma mensagem por dia útil, às 8h, com os
  casos que nenhuma cobrança de marco alcança: pedido que já passou da data,
  pedido planejado para depois da data devida e pedido em risco só por prazo
  vencido no vigia. **[escolha minha: horário e frequência]**
- **Pergunta pendente tira o pedido da cobrança.** Pedido com necessidade
  aberta ao atendimento não entra em "fora de rota": a Logística não é
  cobrada a pôr em rota o que ainda depende da resposta do embarcador. Volta
  a ser cobrado quando a necessidade é respondida ou vence. Na mensagem ele
  aparece numa linha de contagem ("3 aguardando resposta do embarcador").
  **[escolha minha]**
- **Ordem da lista:** clientes sensíveis primeiro, depois a data devida mais
  antiga. Até 8 pedidos por mensagem; o resto vira "e mais N" com o link da
  tela já filtrada. **[escolha minha]**
- **Não precisa de resposta.** Quando o pedido entra na rota ou a rota sai, a
  apuração seguinte vê e o caso segue ou fecha sozinho.
- **"Ciente" (novo):** na ficha, a equipe pode marcar o caso como ciente, com
  motivo e uma data "até quando". O pedido sai das cobranças até essa data e
  volta sozinho depois. Não mexe na data devida nem no indicador: o atraso
  continua contando. Sem isso, o mesmo pedido que a equipe já sabe por que
  está parado apareceria em toda mensagem. Pode usar: total, operador,
  logistica. **[escolha minha]**
- **Quem é marcado:** a Logística em todos os marcos, inclusive o das 16h
  (galpão), porque o Hugo definiu a Quécia como o ponto de apoio.
  **[escolha minha]**
- **Horário:** as mensagens das 22h30 e das 05h30 saem nesse horário mesmo
  (cerca de 22h42 e 05h42), porque é quando ainda dá para agir.
  **[escolha minha]**

Exemplo (códigos inventados):

```
@Logística  22h42 · 6 pedidos de amanhã (29/12) ainda fora de rota
★ PS-47120 Mambo Itaim (Brandco)
★ PS-47133 CBD Pinheiros (Maria Dolores)
PS-47101 Rest. Y (Emb. B)
PS-47108 Padaria Z (Emb. C)
e mais 2 · app.freshhub.com.br/painel/entregas-na-data?...
```

### 5.4 Trilho com insucesso: a IA decide o que perguntar

A IA é chamada quando o caso com insucesso abre, quando uma necessidade dele
é respondida ou vence, e quando termina um "aguardar" que ela mesma pediu.
Não roda a cada 15 minutos.

Ela recebe a ficha do pedido (`agente_logistica/ficha.py`, que já junta
tentativas, chamados, tratativas, agendamento, Stokki e cliente sensível), o
diário do caso e o texto de regras. Escolhe **uma** destas ações, sempre com
o motivo:

| Ação | O que faz |
|---|---|
| Abrir necessidade ao atendimento | Pergunta pronta para o embarcador ou o motorista (seção 5.6) |
| Abrir necessidade à Logística | Decisão interna que a regra não cobre, pedida à Quécia |
| Aguardar | Nada a fazer agora; volta ao caso na hora que indicar (por exemplo, já existe chamado aberto do cliente sobre o mesmo assunto) |
| Deixar no trilho interno | O insucesso não pede conversa (por exemplo "não coletado"); o caso segue só nas cobranças por marco |

**A pergunta de reenvio que já existe.**
`insucesso_entrega/notificar_insucesso_aguardando_resposta.py` manda ao
embarcador, depois de cada insucesso, um e-mail com botões (reenviar, não
reenviar, reagendar com data), no máximo um por dia por pedido, e o clique
já cria a reentrega (`aplicar_resposta_insucesso.py`, tabela
`insucessos_aguardando_resposta`). O agente convive com esse fluxo assim:

- A ficha passa a ler essa tabela (hoje não lê): a IA sabe se a pergunta
  saiu, quando, e o que foi respondido.
- O agente **nunca repete** o que o e-mail já perguntou.
- Enquanto a pergunta está sem resposta e dentro do prazo, a IA aguarda.
- Passou do prazo sem resposta: necessidade ao atendimento para **cobrar a
  resposta** do embarcador. Prazo **(Hugo, 27/12)**: um dia útil depois da
  primeira pergunta; para cliente sensível, quatro horas úteis. Hora útil
  conta das 8h às 18h em dia útil, pelo mesmo calendário de feriados da
  etapa 1. **[escolha minha]**
- Respondido "reenviar" ou "reagendar": o que falta é rota, e o caso segue no
  trilho interno. A IA só abre necessidade se o motivo do insucesso deixa
  algo sem resposta que o botão não cobre (endereço, janela, nota).

A IA **não** tem ação que escreva fora das tabelas do agente, não envia
mensagem por conta própria e não muda data. O que ela decide vira registro
no diário; quem entrega é a rotina, dentro dos tetos da seção 5.8.

**Texto de regras** (arquivo editável, lido a cada chamada). Conteúdo
inicial, **[proposta]** para o Hugo corrigir:

| Motivo do insucesso | Necessidade típica | A quem |
|---|---|---|
| Fora do horário de recebimento | Confirmar a janela de recebimento e a próxima data | Embarcador |
| Cliente ausente, local fechado | Confirmar que o destinatário recebe e quando | Embarcador |
| Endereço incorreto | Confirmar o endereço | Embarcador |
| Problema fiscal | Pedir a nota corrigida ou a orientação | Embarcador |
| Produto divergente ou avariado, cliente não reconheceu o pedido | O que fazer com a mercadoria | Embarcador |
| Não coletado | Nenhuma conversa; trilho interno | |
| Pedido parado no Fresh Hub, motivo sem regra | Pedir decisão | Logística |

Endereço e nova data são tratados com o embarcador, nunca com o destinatário
(leitura de 25/12, não contestada). Motivo que não está na tabela vai à
Logística. Cada regra nova que o Hugo ditar entra neste texto.

### 5.5 Passivo no dia de ligar

No dia em que os casos forem ligados, só abre caso:

- para pedido que entrar em risco ou atrasar dali em diante;
- para pedido de cliente sensível que já esteja em risco ou atrasado há até
  30 dias (26 hoje).

O resto do passivo continua na tela "Entregas na data", sem caso e sem
cobrança. **(Hugo aprovou junto com o caminho 3)**

### 5.6 A necessidade

É o pedido que o agente faz a alguém e o lugar onde a resposta volta. Uma
tabela do próprio agente, com:

- o caso e o pedido;
- **destino:** atendimento ou Logística;
- **a quem perguntar:** embarcador, motorista ou a própria equipe;
- **tipo:** nova data, janela de recebimento, endereço, nota fiscal, o que
  fazer com a mercadoria, decisão interna, outro;
- **a pergunta**, pronta para ser repassada, e **por quê**;
- **até quando**;
- **situação:** aberta, respondida, sem resposta, cancelada;
- **a resposta** (abaixo) e o chamado da Central ligado a ela.

**Como chega.** Cada necessidade cria um chamado na Central de um **tipo
novo, interno** (`portal_chamados.tipo`, hoje só `CLIENTE` e `MOTORISTA`):

- O chamado interno nasce com o CNPJ do embarcador **vazio** e sem CPF de
  motorista: o embarcador e o pedido ficam na necessidade. Assim ele não
  aparece no portal nem no app mesmo que alguma consulta esqueça de filtrar
  o tipo. **[escolha minha]**
- Mensagem escrita num chamado interno não manda e-mail nem aviso de app a
  ninguém.
- Quatro pontos de hoje não filtram o tipo e precisam passar a filtrar: a
  aba Fila e o contador dela (`portal_cliente/chamados.py`, `listar_fila` e
  `contagens_fila`), a posição "Nº na fila" dita ao cliente (os chamados
  internos não podem contar) e o bloco de chamados da ficha do agente, que
  faria a IA ler o chamado do próprio agente como chamado do cliente.
- Na tela `/atendimento` ele aparece numa aba própria, com a necessidade ao
  lado (pedido, embarcador, contato que o sistema tiver, pergunta, motivo,
  prazo) e o formulário de resposta.

**Aviso.** Na rodada em que houver necessidade nova, **uma** mensagem no
Tratativas por destino, marcando o celular do Atendimento ou o da Logística.
Para o atendimento é campainha (quantas, de quais pedidos, link da Central).
Para a Logística a pergunta vai inteira na mensagem, porque a decisão do
Hugo de 25/12 é que o pedido de apoio à Quécia acontece no WhatsApp.

**Como a resposta volta.** Quem tratou registra no chamado:

- o que foi respondido (texto) e quem respondeu do outro lado;
- **a data**, em campo próprio, quando a resposta traz data nova;
- ou "não consegui resposta", com o que tentou.

Regra: **data só vale quando vem do campo de data, digitada por uma
pessoa.** A IA nunca tira data de texto livre. Com data preenchida, o agente
muda a data vigente daquele pedido pela função que já existe
(`agente_logistica.datas.corrigir`), com a causa "cliente", o usuário que
registrou e a necessidade como motivo. O formulário lembra que o pedido
ainda precisa ser remarcado no sistema, com o link. **[escolha minha]**

Dois pontos do que existe hoje mudam por causa disso:

- `datas.corrigir` não recebe causa (grava correção manual com causa vazia)
  e recusa pedido já encerrado. Passa a aceitar a causa, e a data vinda de
  necessidade fica **fora** da conta de "data contestada" do portão (spec
  geral, 6.10), porque não é a equipe discordando da regra.
- Na ficha, só total, operador e logistica corrigem a data devida. O
  formulário da Central é usado pelo nível atendimento, que passa a poder
  registrar a data informada pelo embarcador, só por ali. **(Hugo, 27/12)**

Registrada a resposta, o chamado é resolvido, o fato entra no diário e a IA
é chamada para decidir o próximo passo.

**Vencimento.** Passou do "até quando" sem resposta: a necessidade entra uma
vez no aviso seguinte como vencida e a IA reavalia (pode pedir apoio à
Logística). Não há segunda cobrança automática. **[escolha minha]**

**Cancelamento.** Se o caso fechar sozinho (o pedido foi entregue), as
necessidades abertas são canceladas e os chamados resolvidos com a nota "não
precisa mais".

### 5.7 O que a equipe vê

- **Entregas na data:** cada linha mostra o estado do caso (cobrado às
  22h42, aguardando o atendimento, ciente até 05/01). A ficha ganha o bloco
  "Caso", com o diário, as necessidades e o botão "Ciente".
- **Mensagens do agente:** lista de tudo que o agente enviou ou **teria
  enviado** (modo sombra), com o texto inteiro, a hora e para quem. É por ela
  que o Hugo decide ligar.
- **Central (`/atendimento`):** aba dos chamados internos e o formulário de
  resposta.

Layout: prévia com opções para o Hugo escolher antes de construir cada tela.

### 5.8 Travas em código

- Origem própria em `notificar_whatsapp.despachar`, com teto diário próprio
  (padrão 12 mensagens) que não gasta o dos outros avisos. **[escolha minha]**
- Todo envio passa por `despachar`. Nenhuma chamada direta ao gateway.
- Teto diário de chamadas de IA e de casos novos com IA por rodada; estourou,
  o agente para de chamar a IA, registra e o caso fica só no trilho interno.
- Uma necessidade aberta por caso de cada vez.
- A IA é uma função trocável nos testes; sem a chave dela ligada, o caso com
  insucesso fica só no trilho interno.
- Nada escreve na Stokki, na Vuupt ou na Lalamove; nenhum arquivo importa
  cliente da Vuupt (`nucleo/test_acoplamento_vuupt.py`).
- Na homologação nada sai: WhatsApp e IA ficam atrás da mesma guarda.

### 5.9 Liga/desliga e degraus

Quatro chaves no catálogo (`chaves_sistema.py`), todas nascendo desligadas:

| Chave | O que liga |
|---|---|
| Casos | Abre casos, escreve o diário e **compõe** as mensagens, sem enviar (sombra) |
| Cobrança no Tratativas | Envio real das mensagens |
| Necessidades na Central | Criação real dos chamados internos |
| IA nos casos | Chamada à IA no trilho com insucesso |

Degraus, cada um ligado pelo Hugo:

1. **Sombra:** só "Casos" (e "IA", se ele quiser ver as decisões). Nada sai.
2. **Cobrança interna real**, com o Tratativas apontado para um grupo de
   prova e depois para o grupo de verdade.
3. **Necessidades na Central** e IA.

O portão da spec geral (6.10) vale para os degraus 2 e 3.

### 5.10 IA, custo e onde roda

- Rotina nova em unit e timer próprios, alguns minutos depois de cada
  apuração (conferir `systemctl list-timers` antes de criar). Transações
  curtas: o banco nunca fica travado durante chamada de rede.
- É o primeiro uso de IA com ferramentas no módulo. Modelo configurável;
  modelo, SDK e formato das ferramentas são definidos no plano, consultando a
  referência atual da API.
- Custo: estimativa emprestada do Assistente do WhatsApp (US$ 0,04 a 0,13
  por caso com o Opus). Com 57 casos com insucesso em 30 dias, fica abaixo de
  US$ 10 por mês. Não medido.
- Cada chamada fica gravada: o que entrou, a ação escolhida, o motivo.

## 6. Como provar que funciona

- **Regra, por tabela de casos:** abertura e fechamento de caso; lista de
  cada marco; ordem e corte da lista; "ciente" tira e devolve o pedido;
  passivo no dia de ligar; teto; ciclo da necessidade (aberta, respondida,
  sem resposta, cancelada, vencida).
- **Chamado interno isolado:** teste para cada consulta do lado do cliente e
  do motorista provando que o tipo interno não aparece, e para o envio de
  e-mail e de aviso de app provando que não dispara.
- **Data:** resposta sem o campo de data nunca muda a data vigente, mesmo com
  data escrita no texto.
- **IA:** um caso de prova por linha do texto de regras, rodado com o modelo
  de verdade antes de cada mudança de instruções.
- **Falha isolada:** gateway fora do ar e IA fora do ar não derrubam a
  rotina nem a apuração.
- Suítes da etapa 1 continuam passando.
- **Em produção:** os degraus da seção 5.9, começando pela sombra.

## 7. Restrições

- Envio real desligado por padrão (ADR-0004). Ligar é decisão do Hugo.
- Rejeição sempre com o motivo (tela, log e registro).
- Tabela nova: conferir o nome no banco da VPS antes. Tabelas do módulo
  criadas por ele mesmo (ADR-0005).
- Segredos e telefones só pelo config; nenhum número neste documento, em log
  ou em registro de caso.
- `MAPA_DO_SISTEMA.txt` atualizado no mesmo commit; checklist de tela nova
  (`TELAS`, menu, tour).
- Commit, push e deploy só quando o Hugo pedir.

## 8. Decisões anteriores que este desenho muda

- Spec geral, "Conversa" (25/12): o agente conversava com embarcador e
  motorista na Central. Agora ele só abre a necessidade; quem conversa é o
  atendimento.
- Spec geral, não meta "Conversar pelo WhatsApp. Ele é só campainha":
  continua valendo para o atendimento. A cobrança à Logística leva a lista e
  a pergunta no próprio WhatsApp, pela decisão de 25/12 sobre a Quécia.
- Spec geral, etapa 2 com fila de propostas: a fila de aprovação sai da
  etapa 2 e fica para as etapas 3 e 4.

## 9. Encontro com o Assistente do WhatsApp

O desenho dele (seção 8) prevê uma "porta" para as necessidades, como tabela
dele, no segundo plano de construção (1B), ainda não escrito. Este desenho
propõe o contrário, e os dois precisam ser acertados antes de ele construir a
porta:

- A tabela de necessidades é **do Agente de Logística**, porque existe antes
  e é a mesma que a pessoa usa na Central. **[escolha minha]**
- Quando o assistente ligar, ele pega as necessidades abertas com destino
  "atendimento", conduz a conversa e registra a resposta pela mesma função
  que o formulário da Central usa. Data continua exigindo o campo próprio; se
  ele não tiver certeza da data, devolve o texto e uma pessoa confirma.
- Marcar pessoas no envio: o gateway aceita, e `integracao_openwa.enviar_texto`
  ainda não passa o campo. O plano 1A dele faz a mesma mudança (tarefa 5).
  Quem chegar primeiro ao master faz; o outro reaproveita.
- Grupo Tratativas e os dois celulares: um lugar só no config. O plano 1A
  dele já define `assistente_whatsapp.tratativas.{grupo_id, logistica,
  atendimento}` e `enviar_texto(mencoes=...)`; este projeto usa os mesmos
  nomes. A marcação exige o número no texto da mensagem, então a tela
  "Mensagens do agente", o diário e os logs mostram o número mascarado
  (seção 7).
- Quando a leitura de grupos dele estiver em produção, a resposta da equipe
  no Tratativas **citando** a mensagem do agente passa a valer como resposta
  da necessidade à Logística.

## 10. Fica com quem construir

- Nomes de tabelas, módulos, chaves e origem do WhatsApp; formato do diário.
- Texto das mensagens e das instruções da IA; esquema das ferramentas.
- Como o motivo do insucesso chega estruturado ao caso (hoje ele só fica
  dentro do texto do motivo em `agente_situacoes`).
- Como a rotina sabe que um marco "acabou de passar" e que já cobrou aquele
  marco naquele dia.
- Valores dos tetos; nome e horário do timer.
- Nome do tipo interno em `portal_chamados` e da aba na Central.
- Layout das telas (prévia para o Hugo escolher).

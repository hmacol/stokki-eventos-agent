# Assistente do WhatsApp: agente autônomo para motoristas, embarcadores e necessidades da logística

Data: 26/12/2026. Desenho conversado com o Hugo em 26/12; aguardando a aprovação dele neste documento.
Substitui o miolo do desenho de 25/12 (`2026-12-25-assistente-whatsapp-motorista-cliente-design.md`):
a leitura dos grupos, o envio, as travas de piloto e a chave continuam; a ficha da IA, os textos fixos e
as regras por palavra-chave saem.

Marcação: **(Hugo)** = decidido por ele, com as palavras dele quando entre aspas; **(escolha minha)** =
preenchido por mim, para ele conferir.

Palavras usadas neste documento:

- **Embarcador**: quem contrata a Fresh Log e é dono da mercadoria. É com ele que existe grupo de WhatsApp.
- **Destinatário**: quem recebe a mercadoria. O Hugo chama de "cliente" na regra de boletos
  ("sim, cliente é quem recebe"). Não há grupo com ele.
- **Tratativas**: o grupo de WhatsApp interno da equipe ("Grupo Tratativas"), onde o assistente avisa
  e pergunta às pessoas.
- **Caso**: um assunto em aberto que o assistente está conduzindo (uma parada com problema, uma
  pergunta do motorista, uma necessidade da logística).

## Por quê

O ramo `assistente-whatsapp` ficou pronto em 26/12 com uma IA que só preenche uma ficha e um programa
que fala por textos fixos. O Hugo pediu outra coisa: "eu realmente espero que ele seja um assistente
autonomo, então que ele consiga formar frases logicas e resolver coisas sem ajuda da Quécia. As
respostas não precisam ser padronizadas."

Ele testou uma bancada local com um agente que conversa e consulta dados (cenário inventado) e achou
"muito bom, tanto com Opus quanto com Sonnet".

A leitura dos grupos de motoristas em dezembro (7.108 mensagens, 244 conversas, 530 ocorrências em
22 tipos; relatório local em `c:\tmp\analise_chats_dezembro\relatorio.html`) mostrou:

- 80% das ocorrências são trazidas pelo motorista; a equipe responde em 2 min e resolve em 12 (medianas);
  10% ficam sem resposta.
- 49% dos casos são da ponte motorista-embarcador (espera, local fechado, ninguém para receber,
  endereço, documentos, recusa, avaria, falta ou sobra, erro na nota, sem agendamento).
- 45% são conversa interna (rota, presença, ofertas, aplicativo, rodízio, canhoto, coleta, volta ao
  galpão). O Hugo decidiu que o assistente responde essas também.
- A equipe não tem tempo limite único de espera nem regra escrita para vários casos. As regras que o
  Hugo ditou em 26/12 estão no anexo A.
- 46% das ocorrências dependem de áudio ou foto.

Em 26/12 o Hugo também decidiu que o Agente de Logística (`agente_logistica/`, em produção) não
conversa com ninguém de fora: ele reporta a necessidade a este assistente, que conduz a conversa
("sim, é esse mesmo assistente").

Sucesso para o Hugo: o motorista tem resposta em até 2 minutos, escrita como gente; o embarcador é
acionado só quando precisa; uma pessoa entra só nos cinco casos da seção 6; nenhuma regra do anexo A é
quebrada.

## Como é hoje (não refazer)

| Peça | Onde | O que acontece com ela |
|---|---|---|
| Leitura dos grupos marcados, marcador de até onde leu, reconhecimento de remetente | ramo: `integracao_openwa.py`, `nucleo/ouvidos_whatsapp.py` | **Fica** |
| Vínculo motorista → grupo e embarcador → grupo | `motoristas_grupos_whatsapp`, `nucleo/grupos_motoristas.py`; ramo: `nucleo/grupos_embarcadores.py` | **Fica** |
| Envio com teto por origem, intervalo e trava de piloto | `notificar_whatsapp.despachar` | **Fica** |
| Chave `assistente_whatsapp.ativo`, timer `stokki-assistente-whatsapp`, lista `grupos_piloto` | ramo | **Fica** |
| Ficha da IA (`nucleo/interprete_whatsapp.py`) e regras com textos fixos (`nucleo/assistente_whatsapp.py`) | ramo | **Sai**: dá lugar ao agente |
| "Espera no cliente": botão no app, link de decisão, cobrança por texto fixo | ramo `espera-cliente`: `nucleo/espera_cliente*.py`, `portal_cliente/link_espera.py` | **Fica** como entrada e como forma de resposta (seção 9) |
| Assistente com IA na aba Ajuda do app, só consulta | `nucleo/assistente_motorista.py` (`contexto_motorista`, `localizar_parada`, `parada_do_motorista`) | **Reaproveitar** as consultas |
| Consultas de rota, presença, ofertas, despesas | `nucleo/operacao.py` | Viram ferramentas (seção 4) |
| Rodízio | `roteirizacao/rodizio_sp.py` + `regras/feriados.py` | Vira ferramenta |
| Nível de complexidade do destinatário (1 a 4) | `regras/complexidade_entrega.py` (`nivel_efetivo`) | Define os tempos da fila de descarga |
| Documentos do pedido por e-mail | `painel_agentes/documentos_email.py` (`levantar`, `enviar`) | Vira ferramenta na etapa 2 |
| Pagamentos pontuais (Descarga), com aviso ao grupo "FINANCEIRO + LOGÍSTICA" | `painel_agentes/pagamentos_pontuais.py` (`lancar`, `disparar_aviso`) | Vira ferramenta na etapa 2 |
| Agente de Logística, etapa 1 (só enxerga) | `agente_logistica/` | Vai entregar necessidades pela porta da seção 8 |

Os nomes e linhas acima vêm de um levantamento de leitura em `origin/master` feito em 26/12. Quem
construir confere cada assinatura antes de usar.

## Objetivo

1. Um agente só conduz as conversas nos grupos de motoristas e de embarcadores, com texto próprio.
2. Ele consulta o sistema antes de perguntar a alguém.
3. Ele aciona o embarcador só quando a resposta não está no sistema (anexo B) e cobra sozinho.
4. Ele decide sozinho o que a seção 6 permite e chama uma pessoa nos cinco casos de lá.
5. Ele recebe necessidades do Agente de Logística e devolve a resposta como fato.
6. Ele responde o embarcador que traz uma demanda no grupo dele **(Hugo: "Quero que o Agente também
   responda o cliente em caso de demanda dele já nessa versão")**.
7. Entra em duas etapas **(Hugo: "sim, um agente só em duas etapas")**: a primeira só conversa e
   consulta (e abre demanda para a equipe); a segunda grava no sistema, uma ação por vez, cada uma com
   chave própria.

## Fora desta versão

- Conversas privadas e o número de atendimento da Val. Só grupos, pela conta do Hugo (decisão de 25/12).
- Conversa direta com o destinatário. O único contato com ele é o e-mail com boleto, nota ou XML
  (etapa 2). **(escolha minha, avisada ao Hugo em 26/12; ele não contestou)**
- Qualquer escrita na Stokki, na Vuupt ou na Lalamove. A baixa continua sendo do motorista no app.
- Decisão de escala: quem recebe rota, tirar entrega de rota, trocar motorista. **(Hugo)**
- Valor de frete, reembolso, desconto, adiantamento: "o resto por enquanto melhor consultar a Quécia". **(Hugo)**
- Verificador de ordem de entrega: "pode ser o agente de logistica não esse". **(Hugo)**
- Lista de prioridades para a Val (pedido original, desenho próprio depois).
- Áudio, até o Hugo escolher o serviço de transcrição e a mídia estar ligada no gateway (seção 10).
- O lado do Agente de Logística que escreve as necessidades (é a etapa 2 dele).
- Alterar pedido a pedido do embarcador: vira demanda para a equipe.

## O que tornaria isto um fracasso

- Ler ou guardar mensagem de grupo que não está marcado (a conta do Hugo está em mais de 130 grupos).
- Mensagem real saindo para grupo de embarcador ou e-mail para destinatário antes de o Hugo liberar.
- O agente inventar uma informação (rota, horário, valor) em vez de consultar ou dizer que não sabe.
- Motorista lendo que o embarcador autorizou quando quem decidiu foi a regra do tempo.
- O agente mandar deixar mercadoria com vizinho, ou autorizar parcial sem a palavra do embarcador.
- Qualquer mensagem ao embarcador falando em cobrança de reentrega (decisão de 25/12).
- O agente e uma pessoa da equipe dando orientações diferentes no mesmo grupo.
- Cobrança sem fim enchendo o grupo do embarcador, ou o agente respondendo a si mesmo.
- "Você não tem rota" dito antes da meia-noite, quando a rota ainda não foi liberada.

## Caminhos considerados

1. **Um agente só, em duas etapas (escolhido pelo Hugo).** Troca o miolo do ramo; conversa com texto
   livre e usa as consultas do sistema; uma triagem barata decide quando acionar o modelo grande.
   Etapa 1 não grava nada; etapa 2 traz as gravações com chave própria.
2. **Dois agentes**, um para a ponte e outro para as conversas internas. Cada um mais simples, mas o
   motorista mistura assuntos no mesmo grupo e um não saberia o que o outro combinou.
3. **Levar o assistente da aba Ajuda para o WhatsApp e manter a ponte com textos fixos.** Mais rápido,
   mas a ponte continuaria com frases prontas e dependente da Quécia: não é o que o Hugo pediu.

## Desenho

### 1. Visão geral

```
rotina de 1 min
  └─ lê mensagens novas dos grupos marcados (como hoje)
       └─ triagem (modelo barato): ignora / pertence a um caso aberto / abre caso
            └─ agente (modelo grande) roda o caso com ferramentas
                 └─ cada ação passa pelas travas em código (seção 7)
                      └─ envio por notificar_whatsapp.despachar; tudo registrado no caso
lembretes vencidos e necessidades da logística também acordam o agente
```

O agente não fica "ligado": ele é chamado quando há algo novo num caso (mensagem, lembrete vencido,
necessidade) e para quando não tem mais o que fazer naquela rodada.

### 2. Quais grupos e quem é quem

Só grupos com vínculo confirmado: os de `motoristas_grupos_whatsapp`, os de embarcador e o Tratativas
(um só, configurado). Nenhum outro é lido, interpretado ou guardado (decisão de 25/12, mantida).

| Quem escreveu | Como é reconhecido | Tratamento |
|---|---|---|
| O motorista do vínculo | telefone do vínculo (mesma comparação de `grupos_motoristas`) | Pode abrir caso e é respondido |
| Outra pessoa no grupo do motorista que não é da equipe (ajudante, dono do carro) | não bate com o vínculo nem com a lista da equipe | Entra como contexto; não abre caso sozinha **(escolha minha)** |
| Alguém do embarcador, no grupo dele | não é da equipe | A fala vale como palavra do embarcador num caso aberto; fora de caso, pode abrir um (seção 8A) |
| Alguém da equipe, no Tratativas | grupo configurado | Só é lida a resposta a uma pergunta ou aviso do assistente (seção 6) |
| Equipe da Fresh Log (inclui o que o Hugo digita à mão, que sai da mesma conta) | lista de números da equipe + o que saiu da conta sem ser do assistente | Ver abaixo |
| O próprio assistente | registro de envio | Nunca é lido como mensagem nova |

**Quando alguém da equipe responde no grupo (escolha minha):** a fala da equipe manda. O agente lê,
não contradiz e não repete; naquele caso ele passa a só acompanhar (lembra o que ficou pendente, se a
equipe pedir ou se o caso parar). Se a equipe der uma orientação ao motorista, o caso segue a
orientação dela. Motivo: em dezembro três pessoas da equipe escreveram em até 24 grupos, e duas vozes
diferentes no mesmo grupo é o pior resultado.

O motorista não precisa ter rota em andamento para ser respondido (o desenho de 25/12 exigia): as
conversas internas acontecem na véspera e fora de rota. **(consequência da decisão do Hugo)**

### 3. O caso

Um caso guarda: de quem é (motorista, e parada ou pedido quando houver), o assunto, a situação, as
mensagens dos grupos que pertencem a ele, cada consulta e ação do agente com o motivo, os lembretes
agendados e o desfecho. É o que o agente recebe para se situar a cada chamada, e é o que a equipe vê
na tela (seção 11).

- Um caso por parada com problema; um caso por pergunta interna. Mensagem nova do mesmo assunto entra
  no caso aberto em vez de abrir outro.
- Continua valendo a trava de um acionamento aberto por parada (app ou WhatsApp).
- Caso sem novidade encerra sozinho depois de um prazo **(escolha minha: 4 horas para pergunta
  interna; fim da rota para parada)**.
- O que é guardado das mensagens: só o texto das que entraram em algum caso (decisão de 25/12, mantida).

**Ajustes de 28/12, aprovados pelo Hugo depois da primeira hora de sombra** (27 casos, 23 deles de três
motoristas; valem sobre o que está acima e sobre as seções 7 e 10):

- **Um caso por conversa.** No grupo do motorista o assunto novo entra no caso aberto em que se falou por
  último, em vez de abrir outro. Exceção **(escolha minha)**: a entrega identificada pelo pedido tem o
  próprio caso, porque tem o próprio embarcador; problema de entrega sem pedido só se junta a caso de
  parada que ainda não achou a parada. No grupo do embarcador continua um caso por assunto.
- **Áudio do motorista não abre caso nem acorda o agente**, e o agente não responde a ele: a equipe ouve.
  Vale até existir a transcrição, que passa a ser pré-requisito do envio real. Áudio do embarcador e da
  equipe continua recebendo o pedido para escrever, uma vez por caso **(escolha minha)**.
- **Silêncio enquanto a equipe conversa.** Se alguém da equipe escreveu no grupo de origem do caso há
  menos de 5 minutos, a mensagem nova não acorda o agente; ele é chamado quando ela fica 5 minutos em
  silêncio. Resposta da equipe no Tratativas e lembretes não esperam.
- **Cobrança do Tratativas aos 15 e aos 30 minutos** da pergunta (eram 7 e 14), sem empilhar: pergunta
  nova com cobrança ainda por sair não agenda outras duas. O acompanhamento de 30 minutos do caso que a
  equipe assumiu só consulta o sistema e encerra o que já se resolveu; o programa recusa qualquer
  mensagem nessa chamada.
- **Caso sem mensagem de ninguém há 60 minutos encerra** (eram 4 horas sem evento). Ficam de fora o caso
  com algo agendado (cobrança do embarcador, prazo de aguardar, pergunta ao Tratativas), o que falta
  informar ao embarcador e a parada com rota, que segue encerrando quando a rota termina **(escolha
  minha: a resposta atrasada do embarcador ainda acha o caso)**.

### 4. Ferramentas

O agente só age por ferramentas. Etapa 1:

| Ferramenta | O que faz | Sobre o quê |
|---|---|---|
| `consultar_motorista` | rota de hoje e de amanhã (ou "ainda não liberada"), presença registrada, veículo e placa, rodízio do dia | `operacao.listar_rotas_motorista` + `rota_liberada`, `listar_disponibilidade`, `bd_motoristas`, `rodizio_sp` + `feriados` |
| `consultar_rota` | paradas, ordem, situação de cada uma, pendências de baixa e canhoto | `operacao.montar_rota`, `situacao_canhoto.situacao` |
| `consultar_pedido` | endereço, horário de recebimento, observações, agendamento, dias em que recebe, nível do destinatário, quais documentos existem | `consulta.detalhar_pedido`, `complexidade_entrega`, `documentos_email.levantar` |
| `consultar_ofertas` | ofertas abertas e as do motorista, com região, entregas e valor registrado | `operacao.listar_ofertas`, `oferta_detalhe.detalhe` |
| `consultar_despesas` | despesas lançadas pelo motorista e a situação de cada uma | `operacao.listar_pedagios` |
| `enviar_ao_motorista` | mensagem no grupo do motorista | `despachar` |
| `enviar_ao_embarcador` | mensagem no grupo do embarcador do pedido | `despachar` |
| `dar_ordem_final` | seguir sem entregar, retornar com a mercadoria, entregar parcial, entregar na portaria, voltar mais tarde, aguardar; sempre com a **base** da decisão | travas da seção 7 |
| `avisar_tratativas` | informar o que decidiu, ou perguntar e pedir ajuda com o caso resumido, marcando o responsável (logística ou atendimento) | Tratativas + chamado (seção 6) |
| `abrir_demanda` | registra na tela Demandas uma necessidade do embarcador para a equipe operacional **(Hugo)** | `demandas.criar_de_sistema` |
| `lembrar_em` | agenda a própria volta ao caso em N minutos | tabela de lembretes |
| `responder_necessidade` | devolve o fato ao Agente de Logística | seção 8 |
| `encerrar_caso` | encerra com o desfecho | |

`abrir_demanda` grava numa tabela interna, mas fica na etapa 1: é a forma de entregar trabalho a
pessoas, como o chamado que o ramo já cria. **(escolha minha)**

Consulta de pedido e de rota é restrita ao que pertence ao motorista do grupo (mesma regra de
`assistente_motorista.parada_do_motorista`); no grupo do embarcador, aos pedidos daquele embarcador.

Etapa 2, cada uma com chave própria em `/liberacoes`, todas nascendo desligadas. Desligada, a
ferramenta funciona em **modo simulado**: registra o que faria e o agente passa o pedido à Quécia.

| Ferramenta | O que grava | Sobre o quê | Cuidado |
|---|---|---|---|
| `registrar_presenca` | presença ou ausência do motorista num dia | `operacao.definir_disponibilidade`, depois de `alvo_disponibilidade(..., escrita=True)` | motorista com dono de carro não decide a própria agenda |
| `enviar_documentos` | boleto, nota ou XML que já existem, por e-mail ao destinatário, **com cópia para entregas@freshlogbr.com** **(Hugo)** | `documentos_email.enviar` | hoje ignora `forcar_destino` e não tem cópia: os dois entram antes de ligar |
| `lancar_descarga` | Descarga em Financeiro > Pagamentos, que avisa o grupo do financeiro **(Hugo)** | `pagamentos_pontuais.lancar` + `disparar_aviso` | **trava de duplicado nova** ("vamos colocar trava de duplicado. Teto não vou colocar ainda") |
| `gerar_pin` | PIN novo do aplicativo | `acoes_motorista.resetar_pin` | só a pedido vindo do telefone do vínculo. Por onde o PIN chega ao motorista (o grupo pode ter ajudante e dono do carro) fica para decidir com o Hugo no plano da etapa 2 |
| `aceitar_oferta` | aceite de oferta aberta | `operacao.escolher_oferta` com `ClienteMarketplace.do_config` | sem o cliente do marketplace a reconciliação desfaz a escolha |

Trava de duplicado da descarga **(escolha minha quanto ao critério)**: mesmo motorista, mesmo pedido
ou rota e mesmo valor no mesmo dia não lança de novo; o agente avisa que já existe.

### 5. Como ele conduz

Instruções do agente (texto final fica com quem construir; o Hugo lê antes do envio real):

- Escreve curto, em português simples, como uma pessoa da operação. Sem frase pronta repetida. Assina
  "Assistente Fresh Log", porque tudo sai da conta do Hugo (decisão de 25/12).
- Consulta antes de perguntar. Só afirma o que veio de uma consulta ou de uma mensagem; quando não
  sabe, diz que não sabe e a quem passou.
- Pergunta ao motorista o que falta (número do pedido, o que aconteceu) uma vez.
- Antes de acionar o embarcador, aplica o filtro do anexo B.
- Ao acionar o embarcador: diz o pedido, o destinatário, o que aconteceu e o que precisa saber. Não
  fala em cobrança.
- Repassa ao motorista a resposta do embarcador dizendo quem respondeu e o que disse.
- Depois de cada decisão própria, informa no Tratativas (sem pedir aprovação). **(Hugo aprovou)**
- Segue as regras do anexo A. Onde não há regra, pergunta no Tratativas com o caso resumido.

### 6. Quando chama uma pessoa e o que decide sozinho

Aprovado pelo Hugo em 26/12 ("O resto está perfeito").

**Como uma pessoa é chamada (Hugo):** "Sempre vamos considerar os aviso para a Quécia como avisos no
Grupo Tratativas, se possível, marcando quem for o resposável, se for a quécia o celular de Logística,
se for o Atendimento o celular do atendimento." Isso vale também para o "me avisar diretamente" do
galpão ("vamos manter o padrão de avisar no tratativas"). Neste documento, "a Quécia decide" e "pede
ajuda à Quécia" querem dizer: mensagem no Tratativas marcando o celular da Logística.

- Quem é marcado **(escolha minha)**: Logística para motorista, rota, escala, segurança e dinheiro;
  Atendimento para demanda e dúvida de embarcador.
- A resposta volta pelo próprio Tratativas: vale a mensagem da equipe que **responde citando** a
  mensagem do assistente (o gateway informa a mensagem citada). Mensagem solta no Tratativas não é
  lida como resposta. **(escolha minha, para não confundir conversas da equipe com ordens ao agente)**
- Pergunta no Tratativas sem resposta: o assistente cobra lá mesmo aos 7 e aos 14 minutos e diz ao
  motorista ou ao embarcador que está aguardando a equipe. **(escolha minha)**
- O envio precisa aceitar marcar pessoas: o gateway aceita (`mentions`), e `integracao_openwa.enviar_texto`
  ainda não passa esse campo.

Chama uma pessoa:

1. **Segurança do motorista** (acidente, assalto, ameaça, motorista passando mal): avisa no
   Tratativas na hora e não tenta resolver.
2. **Dinheiro que não está registrado**: informa o que está no sistema, não promete, não negocia.
   Exceção: descarga, que ele lança para o financeiro na etapa 2.
3. **Decisão de escala.**
4. **Situação sem regra** no anexo A.
5. **Não entendeu**, depois de perguntar uma vez.

Decide sozinho:

- Tudo que é consulta.
- Acionar e cobrar o embarcador nos tempos da seção 7.
- Aplicar a palavra do embarcador da primeira vez (decisão de 25/12).
- Liberar o motorista para seguir sem entregar quando o tempo da seção 7 vence sem resposta.
- Cobrar baixa e canhoto pendentes.
- Autorizar mudança de ordem das entregas quando o motorista avisa antes e a rota não tem prioridade
  nem agendamento. **(Hugo: "Correto")**

### 7. Tempos e travas em código

Tempos, contados do primeiro aviso que saiu de verdade no grupo do embarcador:

| Situação | Cobrança | Sem resposta |
|---|---|---|
| Padrão (ninguém para receber, recusa, avaria, falta, endereço, dúvida) | aos 7 e aos 14 min | aos 21 min: segue a rota sem entregar **(Hugo, 25/12)** |
| Fila de descarga, destinatário nível 1 ou 2 | padrão | padrão **(leitura minha: o Hugo só falou dos níveis 3 e 4)** |
| Fila de descarga, destinatário **nível 3** | a cada 30 min | **aguarda; não libera pelo tempo** **(Hugo)** |
| Fila de descarga, destinatário **nível 4** | a cada 1 hora | **aguarda; não libera pelo tempo** **(Hugo)** |
| Nota sem número de pedido, recusada | aos 7 e aos 14 min | aos 21 min: avisa que não dá mais para aguardar e que o pedido vira reentrega **(Hugo)** |
| Última parada em aberto da rota | padrão | aguarda e a Quécia decide (regra de 25/12, mantida: "seguir" aqui seria voltar com a mercadoria) |

Detalhes dos tempos **(escolhas minhas, salvo onde marcado)**:

- **O embarcador respondeu, mas não resolveu** ("estou vendo", "aguarda um pouco"): vale como palavra
  dele para aguardar. O agente diz ao motorista para aguardar pelo tempo que o embarcador falou, ou 15
  minutos quando ele não disse tempo (os prazos de 15 e 30 min do "Espera no cliente" continuam), e
  agenda a volta. Vencido o prazo sem solução, cobra de novo e o relógio padrão recomeça dessa
  cobrança. Exceção: na nota sem número de pedido os 21 minutos contam do primeiro aviso, com ou sem
  resposta **(Hugo: "caso comece a demorar demais")**.
- **Fila de nível 3 ou 4:** o Tratativas é informado quando a fila começa e a cada cobrança sem
  resposta. O agente não libera pelo tempo, mas pede ajuda à Quécia quando a espera ameaça outra
  entrega da rota com horário ou agendamento, ou o galpão das 18h. As cobranças agendadas da fila não
  contam no teto de mensagens do caso.
- **Destinatário com nível provisório** (CNPJ fora da planilha, que o sistema trata como 2 e marca
  para revisão): na fila de descarga o agente não libera sozinho aos 21 minutos; pede à Quécia.

O que o programa confere, e recusa a ação se não bater (o agente recebe o motivo da recusa e tenta de
outro jeito ou passa à Quécia):

- Destino: só grupos vinculados e, no piloto, só os de `grupos_piloto`.
- Mensagem que o assistente inicia para o embarcador só sai das 7h às 19h; fora disso espera o
  horário, salvo rota em andamento. Resposta a quem escreveu sai a qualquer hora. Motorista é
  respondido a qualquer hora. **(escolha minha, proposta ao Hugo em 26/12; ele não comentou)**
- Mensagem ao embarcador com palavra de cobrança (cobrança, taxa, multa, custo, valor da reentrega) é
  barrada. "Boleto" passa.
- `dar_ordem_final` aceita quatro bases, e só estas:
  - **Orientação da equipe:** a resposta da equipe no Tratativas citando a mensagem do assistente
    (seção 6), a decisão registrada pelo botão do `/atendimento` (já existe no ramo) ou a orientação
    que alguém da equipe escreve no grupo do motorista (seção 2). O agente repassa ao motorista como
    "orientação da logística" e acompanha. Como a fala da equipe manda (seção 2), esta base autoriza
    qualquer ordem, inclusive retorno e entrega parcial **(decisão tomada na execução do plano 1A, em
    27/12, a confirmar com o Hugo)**.
  - **Palavra do embarcador:** exige um trecho literal que exista numa mensagem do embarcador naquele
    caso (ou a decisão dele pelo link). O trecho tem de ser uma oração inteira, afirmativa e que não
    seja pergunta: "pode voltar" tirado de "não pode voltar" não vale. Entregar parcial e "pode voltar
    com a mercadoria" só existem com esta base ou com a orientação da equipe; nunca por falta de
    resposta nem por regra.
  - **Sem resposta:** só aceita "seguir sem entregar", só depois do tempo da tabela, só se o aviso e
    as cobranças saíram de verdade, e nunca para fila de nível 3 ou 4 nem para a última parada (salvo
    a nota sem pedido, regra 8 do anexo A, que vira reentrega depois de 21 minutos em qualquer
    parada).
  - **Regra do anexo A**, dizendo qual, e só nestes casos:
    - Entregar na portaria ou recepção (regra 3). O agente autoriza, o motorista entrega e manda o
      nome de quem recebeu; o agente informa o embarcador com nome e horário. O caso não encerra
      enquanto esse aviso não sair; se o motorista não mandar o nome, o agente cobra.
    - Local fechado (regra 7): voltar mais tarde, ou seguir sem entregar quando voltar não é viável.
      O caso não encerra enquanto o embarcador não for informado.
  - As regras que o Hugo edita por texto (seção 12) mudam como o agente conduz dentro dessas bases.
    Uma regra que dê ao agente um poder novo de mandar sem a palavra do embarcador precisa de ajuste
    aqui no programa. É de propósito: esta lista é a trava.
- "Seguir sem entregar" significa: o motorista registra a não entrega no app e continua a rota; o
  pedido volta para a base no fim da rota e vira reentrega.
- Embarcador sem grupo, teto atingido ou gateway fora: o motorista aguarda e a Quécia decide, porque
  o embarcador não teve a chance de responder (regra de 25/12, mantida).
- Teto de mensagens do agente por caso sem mensagem nova de fora, e o teto diário por origem que já
  existe. Estourou: o caso vai para o Tratativas.
- Gravações: chave por ferramenta, modo simulado quando desligada.

O que **não** dá para garantir por código e fica com as instruções e com os casos de prova (seção 13):
nunca mandar deixar com vizinho; nunca dizer que o embarcador autorizou o que a regra decidiu; não
inventar informação.

### 8. Necessidades do Agente de Logística

Porta de entrada: uma função e uma tabela deste assistente. O Agente de Logística registra a
necessidade com: o que precisa ser perguntado ou avisado, a quem (motorista ou embarcador), sobre
qual pedido, até quando e por quê (campos da spec dele, ajuste de 26/12).

O que este assistente faz: abre um caso com a necessidade, conduz a conversa no grupo certo com as
mesmas regras e tempos, e devolve a resposta **como fato** (por exemplo: data nova, endereço
confirmado, motivo da baixa), com o trecho da mensagem e quem disse. Sem resposta até o prazo, devolve
"sem resposta" e o que foi tentado.

Nesta versão entram a porta, o caso e a devolução, com teste. Quem escreve as necessidades é a etapa 2
do Agente de Logística, com desenho próprio. **(escolha minha: a porta é uma tabela no mesmo banco,
sem fila nem serviço novo)**

### 8A. Demanda do embarcador

O embarcador pode puxar assunto no grupo dele, e o agente responde já nesta versão **(Hugo)**. Por
isso os grupos de embarcador passam a ser lidos sempre, e não só com caso aberto; a triagem descarta
o que não é demanda (conversa entre eles, "ok", "obrigado").

| O que o embarcador traz | O que o agente faz |
|---|---|
| Pergunta que o sistema responde (situação do pedido, se saiu para entrega, se foi entregue e quem recebeu, agendamento, documentos) | Consulta e responde, só sobre pedidos daquele embarcador |
| Pergunta que o sistema não responde | Diz que está verificando e pergunta no Tratativas, marcando o Atendimento **(Hugo: "Caso não saiba a resposta, perguntar ao tratativas")**; devolve a resposta ao embarcador |
| Pedido de trabalho para a equipe operacional (separar, alterar, conferir, reenviar) | Abre uma demanda na tela Demandas **(Hugo)**, com o pedido, o embarcador e o texto dele, e confirma ao embarcador que registrou |
| Orientação sobre um caso aberto | Vale como palavra do embarcador naquele caso (seções 6 e 7) |

Limites com o embarcador: não fala em cobrança nem em valores; não promete data ou horário que não
esteja no sistema; não altera pedido. Equipe e prioridade da demanda: o agente escolhe entre as
equipes ativas da tela Demandas; na dúvida, a do Atendimento. **(escolhas minhas)**

### 9. O botão do app e o link de decisão

O "Espera no cliente" continua existindo. Com a chave do agente ligada **(escolhas minhas)**:

- Acionamento aberto pelo botão do app vira um caso do agente, igual ao aberto por mensagem.
- Quem conversa e cobra é o agente; as cobranças por texto fixo ficam caladas para não haver duas vozes.
- A decisão que o embarcador registra pelo link vale como palavra do embarcador naquele caso.
- Com a chave do agente desligada, o "Espera no cliente" funciona como no desenho de 18/12.

### 10. Foto e áudio

Conferido em produção em 26/12, só leitura. O gateway (OpenWA v0.23.8, motor whatsapp-web.js) está
com a opção de baixar mídia **desligada** (`MEDIA_DOWNLOAD_ENABLED=false`): por isso registra que a
mensagem tinha foto ou áudio (`metadata.media` com `omitted`), mas não entrega o arquivo. O programa
dele tem rota própria para a mídia de uma mensagem (`:chatId/:messageId/media`) e opções de trazer a
mídia junto na listagem (`includeMedia`, `inlineMedia`).

- **Ligar a mídia no gateway** é mudança de configuração na VPS, com reinício do gateway: depende do
  ok do Hugo. Risco conhecido: o container já usava 1,68 GB de 2 GB em 24/11; medir a memória antes e
  depois. Mídia antiga não volta: só as mensagens recebidas depois de ligar.
- **Foto**, com a mídia ligada: entra na etapa 1. O agente recebe a imagem (nota, fachada, canhoto) e
  a lê como parte do caso.
- **Áudio**, com a mídia ligada: precisa de um serviço que transforma fala em texto (a IA do agente
  não recebe áudio). Opções levantadas em 26/12, preços de lista por minuto de áudio:

  | Opção | Preço | Observação |
  |---|---|---|
  | Google Cloud Speech-to-Text | US$ 0,016 por minuto (60 min grátis por mês) | A Fresh Log já tem conta e cobrança no Google Cloud |
  | Deepgram | cerca de US$ 0,004 a 0,005 por minuto | Fornecedor novo |
  | Groq (Whisper) | cerca de US$ 0,04 por hora | Fornecedor novo; o mais barato |
  | Whisper rodando na própria VPS | sem custo por uso | O áudio não sai da VPS, mas exige memória e processador que a VPS talvez não tenha; precisa medir |

  Volume de referência: 251 áudios em dezembro nos grupos de motoristas. Mesmo a 1 minuto cada, o
  custo fica abaixo de US$ 5 por mês em qualquer opção paga. O que decide não é o preço: é abrir ou
  não um fornecedor novo e a qualidade em áudio de rua em português, que só dá para medir com áudios
  reais depois de ligar a mídia. **Recomendação minha:** começar pelo Google Cloud, por já ser
  fornecedor, e comparar com uma segunda opção numa amostra antes de fixar.
- Áudio entra como passo próprio depois da etapa 1 estar no ar, com a escolha do Hugo.
- Enquanto não lê: o agente diz ao motorista, com as palavras dele e no máximo uma vez por caso, que
  não consegue ouvir ou ver e pede para escrever.

É o maior limite desta versão: quase metade das ocorrências de dezembro dependia de áudio ou foto.

### 11. O que a equipe vê

Cada caso continua ligado a um chamado no `/atendimento`, como no ramo. Entra uma visão simples do
caso com os bastidores, no formato que o Hugo viu na bancada: as mensagens, o que o agente consultou,
o que decidiu e por quê, e o que foi recusado pelas travas. **(escolha minha: sem isso não dá para
confiar nem corrigir)**

### 12. Regras editáveis

O anexo A é o conteúdo inicial de um texto de regras que o agente lê a cada chamada. O Hugo edita esse
texto numa tela simples do painel (nível total), com o histórico de quem mudou e quando; a mudança
vale na rodada seguinte, sem deploy. **(escolha minha, para cumprir o que combinei com ele: "cada
regra que você definir vira coisa que ele resolve sozinho, sem mexer no programa")**

Tempos e travas da seção 7 não são editáveis por texto: são código.

O manual de tratativas gerado pela análise de dezembro **não** entra nas instruções: descreve o que a
equipe fez, com divergências, e o Hugo não o revisou. Só entram regras que ele ditou.

### 13. IA, custo e onde roda

- Conta Anthropic do projeto (`anthropic.api_key`), biblioteca `anthropic` (entra no venv).
- Triagem: `claude-haiku-5-5`. Agente: `claude-sonnet-5-6`, trocável por config
  (`assistente_whatsapp.modelo`). **Decisão do Hugo em 30/12/2026: Sonnet como único modelo do agente
  por ora**, depois de três dias de sombra com o teto de gasto acabando cedo e das provas por modelo
  (Sonnet 24 de 24 pela metade do preço do Opus). O piloto começou com `claude-opus-5-6`; alternar o
  modelo pela complexidade ficou para depois.
- Roda na VPS, dentro da rotina do assistente: o laço de ferramentas é do próprio programa (Messages
  API), porque as ferramentas leem o banco local e o gateway. Ferramentas com esquema estrito, parte
  fixa das instruções em cache, tratamento de recusa e de resposta fora do esquema como na bancada
  (`c:\tmp\bancada_assistente\bancada.py`, que serve de referência e não de base de código).
- Falha ou demora da IA: o caso vai para a fila da logística com o texto do motorista. Nunca fica em
  silêncio (regra de 25/12, mantida).
- Custo estimado pelos números de dezembro e pelos testes da bancada (US$ 0,04 a 0,13 por caso com o
  Opus): de US$ 60 a 100 por mês com o Opus, cerca de metade com o Sonnet; triagem perto de US$ 1.
  É estimativa: o volume dos grupos de embarcador (agora lidos sempre) e das necessidades da
  logística não foi medido; a triagem barata é o que segura esse custo.
- Teto de gasto diário em config; estourou, o agente para e avisa no Tratativas. **(escolha minha)**

### 14. Liga/desliga e piloto

Chave geral `assistente_whatsapp.ativo` (já existe, desligada). Três degraus, cada um ligado pelo Hugo
**(escolha minha)**:

1. **Sombra.** O agente lê grupos reais escolhidos e registra o que **diria e faria**, sem enviar
   nada. O Hugo compara com o que a equipe fez de verdade.
2. **Grupos de prova** (`grupos_piloto`): um motorista de teste e um segundo aparelho como embarcador
   (o Hugo não pode fazer esse papel do número dele, que é a conta do gateway).
3. **Grupos reais escolhidos**, e depois todos.

Envio real, e-mail a destinatário e cada gravação da etapa 2 só com decisão do Hugo.

## Como provar que funciona

- **Travas em código:** teste para cada linha da seção 7, com a IA como função trocável.
- **Regras do anexo A:** um caso de prova por regra, rodado com o modelo de verdade antes de cada
  mudança de instruções: vizinho nunca; parcial sempre consulta; nível 3 e 4 aguardam; nota sem
  pedido vira reentrega aos 21 min; portaria avisa nome e horário; galpão 18h; rota antes da
  meia-noite; nada de cobrança ao embarcador; equipe respondeu, agente recua; embarcador pergunta
  de pedido que não é dele; pergunta sem resposta no sistema vai ao Tratativas; pedido de trabalho
  vira demanda.
- **Conversas reais de dezembro:** uma amostra dos tipos mais comuns reencenada em sombra, para o
  Hugo ler o que o agente teria feito.
- Testes do "Espera no cliente" e da leitura dos grupos continuam passando.
- Em produção: os três degraus da seção 14.

## Etapas de construção

0. Trazer `origin/master` para os ramos `espera-cliente` e `assistente-whatsapp` (94 commits atrás
   em 26/12, com conflito pequeno em `notificar_whatsapp.py` e `test_chaves_sistema.py`) e ligar
   a mídia no gateway. Os commits de junção e a mudança no gateway dependem do ok do Hugo.
1. **Etapa 1:** casos, triagem, agente com as ferramentas de consulta e de conversa, travas, tempos,
   regras editáveis, visão do caso, porta das necessidades, demanda do embarcador, Tratativas com
   marcação do responsável, modo sombra.
2. **Etapa 2:** as cinco gravações, uma por vez, cada uma com chave e modo simulado. Ordem sugerida:
   documentos por e-mail, presença, descarga, PIN, aceite de oferta.

O "Espera no cliente" em produção continua sendo pré-requisito do envio real (decisão do Hugo, com as
pendências daquele projeto).

## Restrições

- Nada escreve na Stokki, na Vuupt ou na Lalamove.
- Rejeição sempre com o motivo (tela, log e registro).
- Tabela nova: conferir o nome no banco da VPS antes. Transações curtas no `dados.db`.
- `MAPA_DO_SISTEMA.txt` atualizado no mesmo commit; timer novo conferido antes de criar.
- Segredos só pelo loader de config; nada de chave em log ou em registro de caso.
- Commit, push e deploy só quando o Hugo pedir.

## Decisões anteriores que este desenho muda

- Desenho de 25/12: "Um agente de IA conversando livremente" estava fora; agora é o centro. Saem a
  ficha, os textos fixos e a exigência de rota em andamento.
- Desenho de 25/12: resposta do embarcador fora das opções ia para a Quécia; agora o agente interpreta
  e aplica, dentro das travas.
- "Espera no cliente" (18/12): com o agente ligado, a cobrança por texto fixo fica calada.
- Pagamentos pontuais (18/11): "sem trava de duplicado" passa a ter trava para o lançamento do agente.
- Desenho de 25/12: os avisos à equipe iam para o grupo da logística e para a fila; agora vão para o
  Tratativas, marcando o responsável, e a resposta é lida de lá.
- Desenho de 25/12: o grupo do embarcador só era lido com acionamento aberto; agora é lido sempre.
- Agente de Logística (25/12): pedia apoio à Quécia por conta própria; a conversa com gente de fora
  passa por aqui.

## Perguntas em aberto para o Hugo

1. **Ligar a mídia no gateway** (seção 10). O Hugo autorizou em 26/12, mas a leitura do gateway feita
   depois mostrou o que ele não sabia ao autorizar: a opção não tem filtro por grupo. Ligada, o gateway
   baixa e guarda foto, áudio e vídeo de **todas** as conversas da conta dele (133 grupos, inclusive
   pessoais, e conversas privadas), com até 50 MB por arquivo e 4 downloads ao mesmo tempo. Dá para
   limitar o tamanho por arquivo (`MEDIA_DOWNLOAD_MAX_BYTES`), não o alcance. A mudança ficou parada
   até ele decidir sabendo disso. Medição de 26/12: o container usa 2,39 GiB de 4 GiB (o número de
   24/11 na seção 10 está vencido); disco com 146 GB livres.

Respondidas em 26/12:

- Aviso "direto" ao Hugo vai pelo Tratativas; o motivo de baixa por falta de agendamento é o "Sem
  agendamento" que já existe.
- O grupo é o "Tratativas Entregas - Log+CS". Os celulares da Logística e do Atendimento ficam no
  config (`assistente_whatsapp.tratativas`), não neste documento.
- Áudio: começar com o Google Cloud.
- Desenho aprovado ("aprovador pode iniciar"). O plano de construção da etapa 1 foi dividido em 1A
  (núcleo do agente em sombra) e 1B (tela das regras, necessidades da logística, botão do app e link,
  chamado, foto): `docs/superpowers/plans/2026-12-26-assistente-whatsapp-agente-autonomo-etapa1a.md`.

## Fica com quem for construir

- Nomes de tabelas, módulos e chaves; formato do registro do caso; como o caso é resumido para o
  modelo quando fica longo.
- Texto das instruções do agente e da triagem; esquema exato das ferramentas.
- Onde fica a lista de números da equipe; valores dos tetos (mensagens por caso, gasto diário).
- Tela das regras e visão do caso: layout simples, no padrão do painel (prévia para o Hugo escolher).
- O que acontece com `interprete_whatsapp.py`, `assistente_whatsapp.py` e seus testes (apagar ou
  reduzir), mantendo o que a seção "Como é hoje" marca como **Fica**.

## Anexo A: regras do Hugo (conteúdo inicial do texto de regras)

Ditadas em 25 e 26/12. Onde há aspas, são as palavras dele.

1. **Cobrança:** nenhuma mensagem ao embarcador fala em cobrança de reentrega.
2. **"Pode voltar com a mercadoria"** dito pelo embarcador vale da primeira vez, como decisão final.
3. **Portaria ou recepção:** "Portaria ou recepção que receber pode entregar, porém comunicar
   embarcador na mesma hora com nome de quem recebeu e horário."
4. **Vizinho:** "NUNCA DEIXAR COM VIZINHO."
5. **Parcial por falta de peso:** "SEMPRE CONSULTA CLIENTE." Vale também para avaria pequena e
   validade curta ("Sim").
6. **Fila de descarga:** "Clientes nivel 3 e 4 sempre vão demorar mais. Podemos por regra, cobrar o
   embarcador a cada 30 minutos no nível 3 e a cada 1 hora no caso do nivel 4. Mesmo não tendo
   resposta nesses casos precisamos aguardar."
7. **Local fechado que abre mais tarde:** "Conversar com motorista e entender a viabilidade de
   retornar um pouco mais tarde, caso seja viável podemos seguir assim e avisar embarcador, caso não
   seja viavel podemos retornar com pedido para a base. Informar embarcador de qualquer forma."
8. **Nota sem número de pedido, recusada:** "Consulta embarcador e verifica se resolução será rápida,
   caso comece a demorar demais (Mais de 21 minutos), informar que não conseguimos mais aguardar e que
   vamos colocar o pedido como reentrega para o cliente poder providenciar com tranquilidade o novo
   documento."
9. **Baixa:** pedido que não foi carregado baixa como "Não coletado". Recusa por falta de agendamento
   baixa como "Sem agendamento", motivo que já existe.
10. **Volta ao galpão:** "Sempre informar ao motorista que o galpão fecha as 18h para devoluções,
    então para ficarem atentos para não passarem esse horário. Caso aconteça, me avisar diretamente."
    O aviso vai pelo Tratativas.
11. **Mudar a ordem das entregas:** pode quando o motorista avisa antes e a rota não tem prioridade
    nem agendamento.
12. **Boleto:** "podemos verificar no sistema se temos disponível o boleto para enviar ao cliente,
    caso precise de alguma alteração o proprio agente pode informar o embarcador da situação.
    Geralmente clientes pedem o envio dos boletos para um e-mail do cliente. podemos seguir com o
    envio do boleto diretamente para o cliente. sempre mantem em cópia entregas@freshlogbr.com."
13. **Descarga:** lançada pelo agente no financeiro quando essa ferramenta existir (etapa 2 do
    projeto; enquanto não existe, avisar o Tratativas); o resto de dinheiro, consultar a Quécia.
14. **Demanda do embarcador:** responder pelo sistema; "Caso não saiba a resposta, perguntar ao
    tratativas. Demandas para a equipe operacional, incluir como DEMANDAS."
15. **Rota de amanhã:** as rotas ficam visíveis à meia-noite; antes disso a resposta é essa, nunca
    "você não tem rota". (fato do sistema)

Como aplicar a regra 7 (leitura de quem montou o assistente, a confirmar com o Hugo): "retornar com
pedido para a base" é o agente orientar o motorista a registrar a não entrega e seguir a rota, com o
pedido voltando à base no fim dela. Ele faz isso sozinho, sem esperar a resposta do embarcador, que é
só informado. Se o local for a última parada da rota, quem decide o retorno é a equipe: o agente
avisa o Tratativas e orienta o motorista a aguardar.

## Anexo B: quando o embarcador é consultado

Enviado ao Hugo em 26/12 a pedido dele ("Filtrar o que realmente demanda a consulta do embarcador e o
que não demanda"); ele respondeu às regras e não contestou a tabela. O agente olha primeiro o que o
sistema sabe.

| Situação | Embarcador? | O que o agente faz |
|---|---|---|
| Espera na fila de descarga | Sim | Avisa e cobra nos tempos da seção 7 |
| Ninguém para receber | Sim | Avisa e cobra aos 7, 14 e 21 min |
| Recusa do destinatário | Sim | Leva o motivo e aguarda a palavra dele |
| Falta de peso, de caixa ou item trocado | Sim, sempre | Parcial só com a palavra dele |
| Avaria, validade ou temperatura | Sim, sempre | Devolução total ou parcial é decisão dele |
| Erro na nota fiscal | Sim | Só ele corrige ou emite outra nota |
| Sem agendamento ou sem senha | Só se não estiver no sistema | Se estiver, passa horário e senha ao motorista |
| Local fechado | Informa sempre; consulta só quando não dá para saber se e quando abre | Regra 7: combina com o motorista voltar mais tarde ou seguir sem entregar |
| Endereço errado | Só se nota e cadastro batem e o local não existe | Se o motorista está no lugar errado, manda endereço e link |
| Entrega na portaria ou recepção | Só informa | Na hora, com nome de quem recebeu e horário |
| Boleto, nota ou XML que já existe | Não | E-mail ao destinatário com cópia para entregas@ (etapa 2) |
| Boleto que precisa de alteração | Só informa | Avisa o embarcador da situação |
| Deixar com vizinho | Não | Nunca deixa, e não pergunta |
| Descarga paga | Não | Lança para o financeiro (etapa 2) |
| Rota, presença, ofertas, aplicativo, rodízio, canhoto, coleta, volta ao galpão | Não | Responde pelo sistema ou pergunta no Tratativas |

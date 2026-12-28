# Assistente do WhatsApp: ponte entre motorista e cliente, com cobrança e decisão por regra

Data: 25/12/2026. Desenho conversado com o Hugo em 25/12; aguardando a aprovação dele neste documento.
Base de código: ramo `espera-cliente` (worktree `.claude/worktrees/espera-cliente`, 2 commits sem push,
59 commits atrás de `origin/master`). Este desenho é construído **em cima** dele.

Marcação usada: **(Hugo)** = decidido por ele na conversa; **(escolha minha)** = preenchido por mim,
para ele conferir.

## Por quê

Quando o motorista tem um problema ou dúvida com um pedido, o caminho hoje é: motorista → Quécia
(Logística) → Val (Atendimento) → cliente. A Val pergunta ao cliente, mas não cobra de novo em poucos
minutos, e o fluxo todo atrasa com o motorista parado e a rota travada.

O Hugo quer um assistente que leia os grupos de WhatsApp dos motoristas e dos clientes e faça essa
ponte sozinho: recebe a dúvida do motorista, avisa o cliente na hora, cobra, devolve a orientação ao
motorista e, se o cliente não responder, decide por regra se o motorista segue a rota ou aguarda.

Sucesso para o Hugo: o cliente é avisado assim que o motorista escreve; ninguém da Fresh Log precisa
lembrar de cobrar; o motorista nunca fica sem orientação depois de 21 minutos.

## Como é hoje (não refazer)

| Peça | Onde | Estado |
|---|---|---|
| "Espera no cliente": motivo no app aciona o grupo do embarcador com link de decisão, cobra aos 7 e 14 min, escala aos 21, pergunta aos 30 min no local | ramo `espera-cliente`: `nucleo/espera_cliente.py`, `espera_cliente_avisos.py`, `espera_cliente_rotina.py`, `grupos_embarcadores.py`, `portal_cliente/link_espera.py`, botão "Registrar decisão do embarcador" no `/atendimento`. Spec: `2026-12-18-ajuda-espera-no-cliente-design.md` | Construído e revisado, **fora de produção**, chave desligada |
| Vínculo motorista → grupo de WhatsApp | tabela `motoristas_grupos_whatsapp`, `nucleo/grupos_motoristas.py` | Em produção, 73 grupos marcados |
| Vínculo embarcador → grupo de WhatsApp | `nucleo/grupos_embarcadores.py`, tela `/embarcadores` | Só no ramo `espera-cliente` |
| Envio de WhatsApp | `notificar_whatsapp.despachar` sobre `integracao_openwa.py` (gateway OpenWA, **conta do Hugo**) | Em produção; teto por origem, intervalo de 20 s, trava de piloto por aviso |
| Leitura de mensagens recebidas | não existe no código. O gateway guarda o que recebe em `/opt/openwa/data/openwa.sqlite` | A chave que o sistema usa é restrita a envio em chats escolhidos |
| IA no chat do motorista | `nucleo/assistente_motorista.py` (config `anthropic.api_key`) | Em produção |

## Objetivo

1. O motorista escreve a dúvida no grupo dele, em texto livre, e o acionamento abre sem precisar do app.
2. O cliente é avisado no grupo dele **assim que** a mensagem do motorista é reconhecida; a contagem
   de 7, 14 e 21 minutos começa nesse aviso. **(Hugo)**
3. A resposta que o cliente escreve no grupo é lida e vira a orientação ao motorista.
4. Aos 21 minutos sem resposta, o assistente decide por regra se o motorista segue ou aguarda, e a
   Quécia é avisada como rede de segurança. **(Hugo)**

## Fora desta versão

- Conversas privadas e o número de atendimento da Val. Só grupos, pela conta do Hugo. **(Hugo)**
- Lista de prioridades para a Val: é a etapa 5, com desenho próprio depois.
- Áudio, foto e figurinha como entrada. Só texto (ver "Entrada pelo WhatsApp").
- Um agente de IA conversando livremente. A IA só interpreta; quem fala e decide são regras e textos fixos.
- Qualquer escrita na Stokki, na Vuupt ou na Lalamove. A baixa continua sendo do motorista no app.

## O que tornaria isto um fracasso

- Ler ou guardar mensagem de grupo que não está marcado (a conta do Hugo está em mais de 130 grupos,
  inclusive pessoais).
- Mensagem real saindo para grupo de cliente antes de o Hugo liberar.
- Resposta do cliente mal interpretada e aplicada sem o cliente ver o que foi entendido.
- Motorista lendo que "o embarcador autorizou" quando quem decidiu foi a regra dos 21 minutos.
- Dois acionamentos para a mesma parada (um pelo app, outro pelo WhatsApp).
- Cobrança sem fim enchendo o grupo do cliente.

## Caminhos considerados

1. **Dar ouvidos ao "Espera no cliente" (escolhido).** Uma rotina lê os grupos marcados; a IA só
   interpreta a mensagem e abre o mesmo acionamento que o botão do app abre. Cobrança, tetos, piloto,
   registro e textos são os que já existem. Custo: o "Espera no cliente" precisa ir para produção antes.
2. **Agente de IA conversando livremente nos dois grupos.** Cobre qualquer assunto, mas escreve texto
   próprio em nome do Hugo para clientes, é difícil de testar e refaz a cobrança que já existe.
3. **Sem IA, por comando** ("ajuda PS-123"). Previsível, mas motorista não segue formato e não ganha
   nada do botão do app.

O Hugo seguiu a conversa pelo caminho 1.

## Desenho

### 1. Quais grupos são lidos

Só os grupos com vínculo confirmado: os de `motoristas_grupos_whatsapp` e os de embarcador
(`grupos_embarcadores`). Nenhum outro grupo é lido, interpretado ou guardado. **(escolha minha)**

Do que é lido, o sistema guarda: um marcador por grupo de até onde já leu, e o texto apenas das
mensagens que abriram um acionamento ou foram tratadas como resposta a um. **(escolha minha)**

"Nós" x "de fora": mensagem enviada pelo próprio assistente é reconhecida pelo registro de envio;
números da equipe ficam numa lista no config. O que o Hugo digita à mão sai da mesma conta: conta
como equipe.

### 2. Entrada pelo WhatsApp (motorista)

Uma mensagem só é considerada quando: veio de grupo de motorista vinculado; o remetente é o telefone
do motorista do vínculo (mesma comparação de telefone de `grupos_motoristas`); e ele tem rota de hoje
em andamento no núcleo. Fora disso, nada acontece.

A IA recebe as mensagens de texto recentes do motorista naquele grupo (janela curta, sugestão 10 min)
e a lista de paradas em aberto da rota (código, destinatário, bairro), e devolve só uma ficha:

- é pedido de ajuda sobre um pedido? (sim/não)
- qual parada (ou "não sei")
- qual motivo da lista do "Espera no cliente" (1 a 9), ou o motivo novo **"Dúvida sobre o pedido"**
- no caso de dúvida: a pergunta reescrita em uma frase neutra, de até 200 caracteres

O que acontece com a ficha:

| Ficha | Ação |
|---|---|
| Não é pedido de ajuda ("ok", "bom dia", "cheguei") | Nada |
| É ajuda, parada clara, motivo 1 a 6 | Abre o acionamento como se o motorista tivesse tocado o motivo no app (cria o chamado dele, origem `whatsapp`) |
| É ajuda, motivo 7 a 9 | Fluxo de hoje: chamado na fila da logística; o motorista lê no grupo "Passei para a logística" |
| "Dúvida sobre o pedido" **(Hugo: "motorista questionando de um pedido")** | Abre acionamento com esse motivo; a frase neutra vai ao grupo do cliente como a pergunta do motorista **(escolha minha: a frase é reescrita pela IA, não é o texto cru do motorista)** |
| É ajuda, mas não dá para saber a parada | Pergunta fixa no grupo do motorista com as paradas em aberto numeradas; ele responde com o número. Sem resposta em 5 min, vai para a logística **(escolha minha)** |
| A IA falhou ou demorou | Chamado na fila da logística com o texto do motorista. Nunca fica em silêncio |

Áudio: motorista com rota em andamento que manda áudio recebe, no máximo uma vez por hora, a resposta
fixa "Não consigo ouvir áudio. Escreva aqui ou use Ajuda no app." **(escolha minha; motorista usa
muito áudio, é o maior limite desta versão)**

A trava de um acionamento aberto por parada continua valendo: se já existe (aberto pelo app ou pelo
WhatsApp), a mensagem nova só recebe o andamento.

O primeiro aviso ao cliente sai na mesma rodada em que a mensagem é reconhecida. Meta: até 2 minutos
depois de o motorista escrever. As orientações ao motorista saem no grupo dele e no chat do app, como
no desenho de 18/12.

### 3. Leitura da resposta do cliente

Enquanto houver acionamento aberto para um grupo de embarcador, as mensagens de texto novas desse
grupo, de quem não é da equipe, passam pela IA junto com os acionamentos abertos daquele grupo. Ficha:
qual acionamento, e qual decisão entre as que já existem no link.

| O que o cliente escreveu | Ação |
|---|---|
| "Já resolvi", "vão receber" / "aguarda 15" / "aguarda 30" | Aplica a decisão (`espera_cliente.decidir`, via `whatsapp`, por = nome/número de quem escreveu) e confirma no grupo o que entendeu: "Entendi: aguardar mais 15 min. Avisei o motorista." **(escolha minha: a confirmação é o que deixa o cliente corrigir um engano)** |
| "Pode voltar com a mercadoria" | Vale da primeira vez, como decisão final, sem pedir confirmação **(Hugo, 25/12)**: aplica e confirma no grupo "Entendi: retorno da mercadoria do PS-…. Avisei o motorista." A mensagem não fala em cobrança **(Hugo)** |
| Outra orientação, resposta ambígua, ou não dá para saber de qual acionamento | Vai para a Quécia (fila da logística + grupo da logística) com o texto. Nunca é chutada |
| Não é resposta (conversa de outro assunto) | Nada; a cobrança continua |

**Resposta a uma "Dúvida sobre o pedido" (Hugo, 25/12):** o texto do cliente vai **direto ao
motorista**, entre aspas e com o nome de quem respondeu, sem passar pela logística:
`Resposta do embarcador (Carla): "pode deixar na portaria"`. O assistente confirma no grupo do cliente
que repassou, a logística vê tudo no chamado e o acionamento encerra como respondido. Isto vale só
para a dúvida; nos motivos 1 a 6, "outra orientação" continua indo para a Quécia, como aprovado em
18/12.

O que a dúvida tem de diferente dos motivos 1 a 6 **(escolhas minhas)**:

- Aviso próprio no grupo do cliente ("Dúvida do motorista sobre o pedido PS-…" + a pergunta), sem o
  link de decisão: os botões aguardar/retornar não servem para uma pergunta. A resposta vale pelo
  texto no grupo.
- Cobrança aos 7 e 14 minutos igual. Aos 21 sem resposta **não** se aplica a regra de seguir com
  reentrega: a dúvida vai para a Quécia e o motorista lê que a logística vai orientar.
- É um desfecho novo no acionamento (respondida, com o texto e o autor), além dos que existem.

Para os motivos 1 a 6, o link de decisão continua valendo e continua indo em cada aviso. Se o gateway informar a mensagem
citada (responder a uma mensagem), isso identifica o acionamento sem depender da IA.

Mensagem da equipe no grupo do cliente não conta como decisão; a equipe registra pelo botão do
painel que já existe. **(escolha minha)**

Correção depois do "Entendi: …" **(escolha minha)**: a primeira decisão continua valendo e o
motorista já foi orientado; o assistente não troca decisão sozinho. O grupo segue sendo lido enquanto
o acionamento não encerra e por 30 minutos depois da decisão final; mensagem do cliente nesse período
que pareça correção ou orientação nova vai para a Quécia com o texto, e o cliente lê "Passei para a
logística".

`espera_cliente.decidir` hoje só aceita as vias LINK e PAINEL; entra a via WHATSAPP.

### 4. Cobrança e a regra dos 21 minutos

Contado do primeiro aviso ao cliente: cobrança aos 7 e aos 14 minutos, como já construído. **(Hugo)**

Aos 21 minutos sem decisão, nos motivos 1 a 6 (motorista parado no destinatário), além do que o desenho de 18/12 já faz (e-mail ao embarcador, chamado na
fila da logística, aviso no grupo da logística):

- **A rota tem outras paradas em aberto → SEGUIR.** O motorista lê: "Sem resposta do embarcador em 21
  min. Registre a não entrega no app e siga a rota." O grupo do cliente lê só que o motorista seguiu a
  rota e que a logística combina a nova entrega. O acionamento encerra como "seguiu sem resposta".
- **É a última parada em aberto → AGUARDAR.** O motorista lê que deve aguardar e que a logística vai
  orientar; a Quécia decide pelo botão do painel.

**(Hugo: decide por regra, Quécia de rede de segurança. Escolha minha: o critério "tem outras paradas
em aberto", por ser o que dá para apurar sem estimar atraso.)**

Detalhes **(escolhas minhas)**:

- **Nenhuma mensagem deste fluxo fala em cobrança de reentrega ao cliente (Hugo, 25/12: gera
  desconforto desnecessário).** A cobrança, quando houver, é tratada pela Fresh Log fora do
  assistente, como hoje.
- Quando a regra vai dar SEGUIR, a cobrança dos 14 minutos já avisa: "Sem resposta até HH:MM, o
  motorista segue a rota." (sem falar em cobrança)
- O texto ao motorista nunca diz que o embarcador autorizou.
- Cliente que responde depois de o motorista seguir lê "O motorista seguiu a rota às HH:MM. A
  logística combina a reentrega." e a logística é avisada.
- A Quécia pode decidir antes dos 21 minutos pelo botão do painel; a decisão dela vence a regra.
- **A regra só manda SEGUIR quando o aviso saiu de verdade no grupo do cliente** e as duas cobranças
  também. Embarcador sem grupo, teto atingido ou gateway fora (casos em que o código já escala na
  hora, em `avisar_inicio`): o motorista aguarda e a Quécia decide, porque o cliente não teve a chance
  de responder.
- A regra vale para acionamento aberto pelo app ou pelo WhatsApp, e só com a chave nova ligada. Com
  ela desligada, os 21 minutos fazem o que o desenho de 18/12 faz.
- Decisão registrada pela Quécia no painel sai ao motorista como "orientação da logística", com texto
  próprio (hoje `texto_decisao_motorista` escreve "autorizado pelo embarcador" também para decisão do
  painel). Se o retorno decidido por ela é cobrado ou não, é tratado pela logística como hoje.

### 5. Identificação das mensagens

Como tudo sai da conta do Hugo, as mensagens deste fluxo levam a assinatura "Assistente Fresh Log"
para o cliente e o motorista saberem que não é o Hugo digitando. **(escolha minha)**

### 6. Como ler o gateway (a confirmar antes de construir)

Atualizado em 25/12 depois de ler a documentação do OpenWA: o gateway tem consulta de mensagens por
grupo (`GET /sessions/{sessao}/messages`, com `chatId`, `since` e `direction`), e é esse o caminho
escolhido: sem webhook e sem ler o arquivo de dados. Para não consultar dezenas de grupos por
minuto, só são consultados os grupos de motorista com rota em andamento e os de embarcador com
acionamento aberto. Falta confirmar na versão que roda na VPS (v0.23.8): a construção começa com uma
sonda só de leitura num grupo de prova.

A chave que o sistema usa foi aberta para todos os chats em 02/10; se a sonda der acesso negado,
liberar a leitura depende do Hugo. Risco conhecido: o container do gateway já usava 1,68 GB de 2 GB
em 24/11.

### 7. IA

Mesma conta Anthropic do projeto (`anthropic.api_key`). Modelo rápido e barato, escolhido por quem
construir; a IA só devolve a ficha estruturada e nunca escreve mensagem, exceto a frase neutra da
"Dúvida sobre o pedido". Só é chamada para mensagem de remetente válido em grupo marcado.

### 8. Liga/desliga e piloto

- Chave nova no catálogo (`chaves_sistema.py`), desligada por padrão, separada da chave do "Espera no
  cliente": desligada, os grupos não são lidos e nada muda.
- Piloto pelas travas que o "Espera no cliente" já tem (lista de motoristas e destino forçado), com um
  grupo de prova fazendo o papel do grupo do cliente e o Hugo respondendo como cliente.
- A trava de destino de hoje só aceita telefone e envia em conversa privada (`destino_whatsapp`,
  `avisar_espera`). Para este fluxo entra uma lista de grupos de piloto no config
  (`assistente_whatsapp.grupos_piloto`): enquanto ela tiver grupos, só eles são lidos e as mensagens
  destinadas a eles saem no próprio grupo; o resto continua na trava de hoje. **(escolha minha)**
- O Hugo não consegue fazer o papel do cliente do número dele: é a conta do gateway e conta como
  equipe. O grupo de prova precisa de um segundo aparelho como "cliente" e de um motorista de teste
  com outro número; quais, o Hugo escolhe na hora do piloto.
- Origem própria no teto de mensagens. Ligar o envio real é decisão do Hugo.

## Etapas

1. **"Espera no cliente" em produção, em piloto.** É pré-requisito e decisão do Hugo (push, deploy e
   as pendências daquele projeto: expiração do link, layout da página, textos).
2. Leitura dos grupos e entrada do motorista por texto.
3. Leitura da resposta do cliente.
4. Regra dos 21 minutos.
5. Lista de prioridades para a Val (desenho próprio).

O plano de construção cobre as etapas 2 a 4, uma por vez.

## Restrições

- Nada escreve na Stokki, na Vuupt ou na Lalamove.
- Rejeição sempre com o motivo (tela, log e registro): mensagem que não abriu acionamento diz por quê.
- Tabela nova: conferir o nome no banco da VPS antes. Transações curtas no `dados.db`.
- `MAPA_DO_SISTEMA.txt` atualizado no mesmo commit; timer novo conferido antes de criar.
- Commit, push e deploy só quando o Hugo pedir. Trabalho em worktree próprio a partir do ramo
  `espera-cliente` atualizado com `origin/master`.

## Decisões anteriores que este desenho muda

- Agente de Logística (25/12, manhã): "conversa com embarcador e motorista só na Central; WhatsApp é
  campainha". Neste fluxo a conversa é no WhatsApp. **(leitura minha do pedido do Hugo)**
- "Espera no cliente" (18/12): "ler a resposta que o embarcador escreve no grupo" estava fora; aqui
  entra. E o motorista passa a poder seguir sem decisão do embarcador, pela regra dos 21 minutos.

## Como provar que funciona

- Testes novos: leitura só de grupo marcado; remetente que não é o motorista é ignorado; cada linha
  das tabelas das seções 2 e 3; "pode voltar" só com SIM; regra dos 21 nos dois casos; falha da IA cai
  na logística; chave desligada não lê nada. A IA entra nos testes como função trocável.
- Testes do "Espera no cliente" continuam passando.
- Em produção, no piloto: motorista de teste escreve no grupo de teste, o grupo de prova recebe o
  aviso em até 2 min, o Hugo responde por texto e a orientação chega ao motorista; depois, sem
  resposta, conferir 7, 14 e os dois desfechos dos 21.

## Fica com quem for construir

- Nomes de tabelas, chave, módulo e timer (ou se entra na rotina de 1 minuto que já existe).
- Formato exato da ficha da IA e o texto das instruções dela.
- Onde fica a lista de números da equipe.
- Textos finais das mensagens novas, dentro do padrão simples dos avisos (o Hugo aprova antes do envio real).

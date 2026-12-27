# FreshLog Motorista: textos e respostas para o Play Console

Rascunho de 24/12/2026 para colar no Console. Nada daqui foi enviado à Google.
Política de privacidade: https://app.freshhub.com.br/motorista/privacidade

## 1. Dados do app (Criar app)

| Campo | Valor |
|---|---|
| Nome do app (máx. 30) | FreshLog Motorista |
| Idioma padrão | Português (Brasil) |
| App ou jogo | App |
| Grátis ou pago | Grátis |
| Pacote | br.com.freshlog.motorista |
| Categoria | Negócios |
| E-mail de contato (público) | atendimento@freshlogbr.com |
| Política de privacidade | URL acima |

## 2. Ficha da loja

**Descrição curta (máx. 80):**
App dos motoristas parceiros da Fresh Log: rotas, entregas e extrato.

**Descrição completa (máx. 4000):**
O FreshLog Motorista é o aplicativo de trabalho dos motoristas e entregadores parceiros da Fresh Log. O acesso é restrito a quem já tem cadastro aprovado pela equipe.

Com o app você pode:
- Ver as rotas do dia e dos próximos dias, com a ordem das paradas e o mapa do trajeto.
- Aceitar ou recusar rotas e escolher rotas disponíveis.
- Registrar cada entrega com foto do canhoto, assinatura e ocorrências.
- Fazer o checklist e fotografar o baú no carregamento.
- Lançar pedágios e despesas com foto.
- Conversar com a equipe de logística na aba Ajuda, por texto, foto ou áudio.
- Acompanhar o extrato financeiro das rotas feitas.
- Informar a sua disponibilidade para os próximos dias.

Como funciona o acesso: o login é feito com CPF e um PIN pessoal, que você troca no primeiro acesso. Se ainda não é motorista parceiro, peça o cadastro à equipe da Fresh Log.

Sobre os seus dados: o app usa a localização apenas enquanto está aberto, para registrar o trajeto e o local das entregas. Câmera e microfone só são usados quando você tira uma foto ou grava um áudio. Detalhes na política de privacidade.

**Texto sugerido para "Novidades" da primeira versão:**
Primeira versão do FreshLog Motorista na Google Play.

**Imagens (prontas em `docs/play_store/arte/`):**
- Ícone 512x512 PNG: `icone-512.png` (original em `icone-original-1024x1024.jpg`).
- Imagem de destaque 1024x500: `destaque-1024x500.png` (original em `destaque-original-1440x703.jpg`).
- Capturas de tela de celular, em `capturas/`: `01-rotas.png`, `02-rota.png`, `03-parada.png` e `05-ajuda.png` (1080x1920) e `04-agenda.png` (1080x2160, com o calendário de domingo a sábado). Feitas com a conta do revisor; os nomes de teste foram trocados por nomes de demonstração só na imagem.

**Arquivo do app para subir:** `freshlog-motorista-1.3.1-vc10.aab` (versão 1.3.1, versionCode 10, build EAS 47720ebb, de 24/12/2026). O `vc9` tem o calendário antigo e não deve ser usado. O `.aab` fica fora do repositório.

## 3. Conteúdo do app (declarações)

| Pergunta | Resposta |
|---|---|
| Anúncios | Não contém anúncios |
| Acesso ao app | **Restrito**: precisa de credenciais (ver item 5) |
| Público-alvo e conteúdo | Apenas maiores de 18 anos; não é voltado a crianças |
| Classificação de conteúdo | Questionário todo "não" (sem violência, sexo, jogos de azar, UGC público); categoria "Utilitário/Produtividade" |
| App de notícias | Não |
| Apps de governo | Não |
| App financeiro | Mostra extrato de pagamentos do próprio motorista, mas não oferece empréstimo, carteira nem pagamentos: marcar "Nenhum destes" |
| Saúde | Não |
| ID de publicidade | Não usa (responder "Não") |
| Exclusão de conta | URL: a política de privacidade (seção 9 descreve o pedido por e-mail) |

## 4. Segurança dos dados (formulário "Data safety")

Perguntas gerais:
- O app coleta ou compartilha algum dos tipos de dados exigidos? **Sim**
- Todos os dados são criptografados em trânsito? **Sim** (HTTPS)
- Você oferece uma forma de os usuários pedirem a exclusão dos dados? **Sim** (e-mail, URL da política)

Tipos de dados. "Compartilhado" = **Não** em todos: a Fresh Log só usa prestadores que processam em seu nome (hospedagem, notificações, mapas), o que a Google não conta como compartilhamento. Não há uso para publicidade nem venda. Todos são **coletados**, **não opcionais** (necessários para o funcionamento do app), finalidade **"Funcionalidade do app"**, salvo onde indicado.

| Categoria Google | Tipo | Observação |
|---|---|---|
| Informações pessoais | Nome | Cadastro |
| Informações pessoais | Endereço de e-mail | Cadastro |
| Informações pessoais | Número de telefone | Cadastro |
| Informações pessoais | IDs de usuário | CPF e id do motorista (login) |
| Informações financeiras | Informações de pagamento do usuário | Chave Pix. Finalidades: Funcionalidade do app e Gerenciamento de conta |
| Local | Localização aproximada | Só com o app em uso |
| Local | Localização precisa | Só com o app em uso (sem coleta em segundo plano) |
| Fotos e vídeos | Fotos | Canhoto, baú, pedágio, despesas, CNH e CRLV |
| Áudio | Gravações de voz ou som | Só quando o motorista grava na Ajuda; **opcional** |
| Mensagens | Outras mensagens no app | Chat da aba Ajuda |
| Arquivos e documentos | Arquivos e documentos | CNH e documento do veículo, se enviados como arquivo |
| Atividade no app | Interações no app | Rotas aceitas, entregas, ocorrências, disponibilidade |
| Identificadores de dispositivo | Dispositivo ou outros IDs | Token de notificação push. Finalidade: Funcionalidade do app |

Tipos que **não** coletamos: contatos, calendário, histórico de navegação, informações de saúde, SMS/chamadas, informações de crédito, dados raciais/religiosos, diagnósticos de falhas (não há SDK de crash/analytics no app).

⚠️ Conferir antes de enviar: se algum dia entrar Sentry, Firebase ou outro SDK de análise, esta tabela muda.

## 5. Acesso ao app (revisor da Google)

O Console pede credenciais de teste porque o app tem login. Formato:
- Instruções: "Abrir o app, informar CPF e PIN abaixo. No primeiro acesso o app pede troca de PIN."
- CPF de teste: **000.000.000-04** (conta "Revisor Google Play (teste)", criada em 24/12/2026, sem troca de PIN obrigatória)
- PIN: está só na VPS, em `/root/play-revisor-pin.txt` (o arquivo tem três linhas: título, CPF e PIN; ler com `ssh ... "cat /root/play-revisor-pin.txt"`; não colar no chat)

A conta usa um agente fictício (999004) e não enxerga nenhum dado real de cliente (0 ofertas, extrato zerado). Ela tem uma rota de demonstração: "[TESTE] Rota de demonstração (revisor Google Play)", rota 2220 do núcleo, com 3 paradas inventadas (TESTE-101 a 103, Av. Paulista, Ibirapuera e Praça da Sé), criada com data de 24/12/2026.

**Antes de enviar o app para revisão, mudar a data da rota 2220 para o dia do envio**: o app mostra na tela inicial só rotas de hoje e dos próximos dias; a de dia passado vai para o histórico.

## 6. Permissões sensíveis (declarações)

- **Localização:** apenas em primeiro plano ("ACCESS_FINE_LOCATION" e "ACCESS_COARSE_LOCATION"). Não há `ACCESS_BACKGROUND_LOCATION`, então **não** precisa do formulário de localização em segundo plano.
- **Câmera e microfone:** acesso comum, sem declaração extra.

## 7. Teste fechado (conta pessoal)

- Criar a faixa **Teste fechado**, lista de e-mails dos testadores (mínimo 12, que aceitem o convite e fiquem inscritos por 14 dias seguidos).
- Os testadores precisam de conta Google. Os motoristas que usam Android e aceitarem passam o e-mail Google para o Hugo.
- Só depois dos 14 dias o Console libera "Solicitar acesso à produção". Se o público for só motorista, vale permanecer no teste fechado para sempre.

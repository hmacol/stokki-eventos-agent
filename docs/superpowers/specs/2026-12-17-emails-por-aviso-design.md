# E-mail por tipo de aviso (etiquetas por aviso)

Data: 17/12/2026. Pedido do Hugo, nesta conversa.

## Por quê

Cada embarcador tem uma lista só de e-mails, e todos os avisos saem pra ela inteira. A Vidaveg tem endereços que servem a fluxos diferentes (ex.: `logistica1@vidaveg.com.br` não deve receber a previsão das 07h, mas continua nos outros avisos). Com o envio real do e-mail das 07h prestes a ser ligado (chave `notificacao_nfs_em_rota.envio_real`, em produção desde 17/12, desligada), o Hugo quer escolher, por embarcador, quem recebe cada aviso.

## Objetivo

- Por embarcador e por tipo de aviso de e-mail, tirar e pôr e-mails da lista em uso.
- Editável pelo próprio cliente no portal (botão Notificações) e pela equipe no painel (tela /notificacoes, editor do embarcador).
- Todas as rotinas que mandam e-mail ao embarcador respeitam isso sem mudança nelas.

## Não é objetivo

- E-mail fora da lista geral só pra um aviso (a lista continua uma só; a etiqueta só tira e põe quem já está nela).
- Mexer no aviso por WhatsApp (`chamado_sem_resposta`): fica como está, sem etiquetas.
- Mexer no `interno.email` (cadastro), que continua sendo do Hugo.
- Tirar os destinatários fixos/cópias que alguma rotina acrescenta por conta própria (ex.: Cc de transportadora).

## Anti-objetivos (falha mesmo que funcione)

- Embarcador sem nenhuma exclusão gravada passar a receber diferente de hoje.
- Aviso ligado ficar sem ninguém sem que quem salvou perceba.
- O portal aceitar do corpo da requisição dado que mude outro embarcador, ou que grave e-mail que não está na lista.

## Abordagens consideradas

Tela (decidida pelo Hugo, prévias no artifact "Notificações: quem recebe cada aviso"):
- **A. Por aviso: etiquetas dos e-mails embaixo de cada chave** — ESCOLHIDA. Menor mudança na tela atual, boa no celular.
- B. Grade avisos × e-mails: aperta no celular com 5 colunas.
- C. Por e-mail, cada endereço abre seus avisos: um clique a mais pra ver cada e-mail.

Guarda (escolha do Claude, o Hugo falou de resultado e deixou o como):
- **Tabela de exclusões `(cnpj, email, tipo)`** — ESCOLHIDA. Sem linha = recebe; e-mail novo e aviso novo nascem recebendo; a tabela atual não muda.
- Coluna JSON em `preferencias_notificacao`: obriga validar/migrar JSON e mexe na tabela que o portal reescreve inteira no upsert.
- Uma coluna de e-mails por tipo: 9 colunas, e vira "lista por aviso" (a abordagem que o Hugo não escolheu).

## Como funciona

### Dados (`preferencias_notificacao.py`)

- Tabela nova `preferencias_notificacao_exclusoes (cnpj_embarcador TEXT, email TEXT, tipo TEXT, PRIMARY KEY (cnpj_embarcador, email, tipo))`. Criada por `_garantir_tabela` (só o caminho de escrita: portal e painel). O caminho de leitura das rotinas tolera a tabela ausente (= nenhuma exclusão), como já faz com a tabela de preferências.
- `email` sempre em minúsculas; a comparação com a lista é por minúsculas (o cadastro tem e-mail com maiúscula).
- **Lista em uso** = `emails` gravados no portal, ou, vazios, os do cadastro (`interno.email`). É a mesma regra que `carregar_embarcadores` já usa hoje. As etiquetas mostram a lista em uso.
- Tipos com etiqueta: todos de `TIPOS` cujo grupo não é `whatsapp` (hoje 9).

### Leitura e gravação

- `ler(conn, cnpj)` passa a devolver também `emails_em_uso` (lista) e `exclusoes` (`{tipo: [email, ...]}`, só tipos com alguém tirado).
- `salvar(conn, cnpj, emails, flags, por, whatsapp=None, exclusoes=None)`: `exclusoes=None` mantém as atuais; um dict substitui todas as do embarcador. Na mesma transação das preferências:
  - tipo desconhecido ou de WhatsApp → `ValueError`;
  - e-mail que não está na lista em uso resultante (depois de trocar `emails`) → `ValueError`;
  - exclusões de e-mails que saíram da lista são apagadas (mesmo com `exclusoes=None`);
  - aviso **ligado** com todos os e-mails da lista em uso tirados → `ValueError("Deixe ao menos um e-mail em <rótulo> ou desligue o aviso.")`. Aviso desligado pode ficar com todos tirados.
  - Com erro, nada é gravado.
- `carregar_embarcadores(tipo)` remove de `emails` os excluídos daquele tipo (minúsculas).
- **Rede de segurança (decisão do Claude, após a revisão):** se o filtro tirar TODOS os e-mails da lista em uso, ele não vale e a rotina recebe a lista inteira, como hoje. Fecha três furos: (1) rotinas que leem a lista ignorando o "desligado" (`notificar_ciencia_dedicado.py` com o tipo `agendamento`, a confirmação do clique em `insucesso_entrega/aplicar_resposta_insucesso.py` com o tipo `insucesso`) nunca ficam sem destinatário; (2) o cadastro mudar por fora (`interno.email` alterado pelo Hugo, `cadastro_embarcador.py`, `embarcadores_stokki`) e sobrar só e-mail tirado; (3) `notificar_entrega_concluida.aplicar_preferencias` (linha 141, `pref.get("emails") or emb["emails"]`) cair no cadastro sem filtro. Assim nenhuma rotina muda e "aviso ligado sem ninguém" nunca acontece em silêncio.
- **Exclusão órfã** (e-mail que saiu da lista em uso por fora do `salvar`): não vale enquanto o e-mail não está na lista (o filtro só olha quem está nela). `ler()` só as esconde (não grava nada: é chamado no meio de transações alheias, como `cadastro_embarcador.aprovar`); o próximo `salvar()` do embarcador as apaga, então a ressurreição só acontece se o e-mail sair e voltar ao cadastro sem ninguém salvar as Notificações no meio (revisão final, 17/12). Aceito como limite conhecido.
- Filiais: em produção (17/12) nenhum `sender_id` nem `stkkc_id` se repete na `interno`, então exclusão por CNPJ casa 1:1 com a chave das rotinas.

### Portal (`portal_cliente/app.py` + `templates/_notificacoes.html`)

- `GET /api/notificacoes` devolve também `emails_em_uso` e, em cada tipo, a lista `fora` (e-mails tirados).
- `POST /api/notificacoes` aceita `exclusoes` (`{tipo: [email]}`); ausente = mantém. Validação de forma no app (dict de listas de strings, no máximo um item por tipo×e-mail da lista); regra no módulo. CNPJ sempre da sessão, `_exige_pode_enviar` e `exige_mesma_origem` como hoje. Log sem os e-mails (só contagem de exclusões).
- Tela: cada aviso ligado mostra "todos os e-mails · personalizar" quando ninguém foi tirado; com alguém tirado (ou depois de clicar), as etiquetas dos e-mails da lista. Clique na etiqueta tira/põe. As etiquetas seguem a caixa de e-mails enquanto a pessoa digita (lista em branco = etiquetas do cadastro). Aviso desligado não mostra etiquetas. Usuário só-leitura vê as etiquetas sem poder clicar. Etiqueta é `<button>` com `aria-pressed`.

### Painel (`painel_agentes/notificacoes_tela.py`, `painel_agentes.py`, `templates/notificacoes.html`)

- O editor do embarcador ganha, embaixo dos e-mails e WhatsApp, a lista dos avisos de e-mail com as mesmas etiquetas. Aviso desligado pelo cliente aparece em cinza "desligado no portal", sem etiquetas (o painel não liga/desliga aviso do cliente aqui).
- `salvar_contato` aceita `exclusoes` e grava como `painel:<usuario>`; o histórico do controle registra a mudança em texto legível (ex.: "Previsão do dia: sem logistica1@vidaveg.com.br").

### Rotinas

Nenhuma muda: as 15 chamadas de `carregar_embarcadores` (insucesso, entregas, em rota, 07h, resumo, espera, agendamento, dia fixo, faltas e chegada no recebimento, DANFE) passam a receber a lista já filtrada.

## Restrições

- Banco local congelado: conferir o nome da tabela e as colunas na VPS antes do deploy.
- `portal_cliente/` é exposto à internet: revisão de segurança (skill `differential-review`) antes do deploy, relatório em `docs/revisoes/`.
- Deploy reinicia `portal-cliente` e `painel-agentes`. Workers `--loop` que leem preferências (`portal-cliente-envios`/`entradas`) não dependem disto.
- Atualizar `MAPA_DO_SISTEMA.txt` (tabela nova).

## Deixado pro construtor

- Nomes internos de funções e CSS; estrutura dos testes (unittest, nos arquivos de teste existentes de cada módulo).
- Como o histórico do painel resume várias mudanças de uma vez.

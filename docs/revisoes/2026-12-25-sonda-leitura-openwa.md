# Sonda de leitura do OpenWA (25/12/2026)

Três consultas só de leitura no gateway da VPS (v0.23.8), com a chave que o sistema já usa, nos
grupos internos de alertas. Nenhum texto, telefone ou nome foi impresso: só status, nomes de campos
e formatos.

## O que vale na v0.23.8

- `GET {base_url}/sessions/{sessao}/messages?chatId=<grupo>&limit=<n>&offset=<n>` responde 200 com a
  chave atual. Envelope: `{"messages": [...], "total": N}`.
- **`since`, `direction` e `orderBy` são ignorados** nesta versão. A lista vem sempre da mais nova
  para a mais antiga. `limit` máximo efetivo: 100. `offset` funciona. Filtro de data e de direção é
  feito do nosso lado.
- Campos de cada mensagem: `id`, `waMessageId`, `chatId`, `chatName`, `author`, `from`, `to`, `body`,
  `type`, `direction` (`incoming` | `outgoing`), `timestamp` (**segundos**), `createdAt`, `status`,
  `mediaPath`, `mediaMimetype`, `metadata`, `sessionId`.
- Mensagem recebida em grupo: `from` = id do grupo, `author` = **`<15 dígitos>@lid`** (identificador
  interno do WhatsApp, não o telefone), `chatName` = nome de exibição de quem mandou.
- `GET .../contacts/<lid>/phone` → `{"contactId": "<lid>", "phone": "<dígitos>"}`: converte o `@lid`
  em telefone. (`GET .../contacts/check/<número>` devolve o caminho inverso em `whatsappId`.)
- `GET .../groups/<id>` lista participantes só com `id` (`@c.us`) e `number`, sem `@lid`.
- Resposta citando outra mensagem: `metadata.quotedMessage = {"id": ..., "body": <texto citado>}`.
- Tipos vistos: `text`, `image`, `unknown` (com `body` vazio). **O tipo de áudio não apareceu na
  amostra**: conferir no piloto (a documentação fala em `voice`).

## Consequências para o plano

- `listar_mensagens` pagina por `offset` e filtra data/direção no cliente.
- O remetente é resolvido de `@lid` para telefone por `contacts/<lid>/phone`, com cache em tabela.
- A citação (`quotedMessage.body`) entra como pista de qual acionamento o cliente está respondendo.

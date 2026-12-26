# Assistente do WhatsApp: revisão final do ramo (26/12/2026)

Ramo `assistente-whatsapp` (parte do `espera-cliente`), 0c470f8c..ac26bc64. Revisão do ramo
inteiro, uma onda de correção (de5cf123), uma re-revisão dela e um ajuste final (ac26bc64). Este
arquivo guarda o que mudou em relação ao desenho e o que ficou para olhar no piloto.

Desenho: `docs/superpowers/specs/2026-12-25-assistente-whatsapp-motorista-cliente-design.md`.
Plano (a Tarefa 11 é o piloto): `docs/superpowers/plans/2026-12-25-assistente-whatsapp-motorista-cliente.md`.

## O que a revisão mudou no comportamento

- **Regra dos 21 min.** Antes de mandar o motorista seguir, a rotina da espera lê o grupo do
  embarcador na hora. Qualquer mensagem de quem não é da equipe desde o início do ciclo (texto,
  áudio, foto, remetente sem telefone), ou leitura que falha, vira escalada normal: motorista
  aguarda e a logística é acionada, com o motivo (`espera_cliente_avisos._conferir_silencio`).
- **Só lê e só segue onde o envio é real.** Trava `espera_cliente.forcar_destino_whatsapp` em
  número e `grupos_piloto` vazio: nenhum grupo é lido. Havendo `grupos_piloto`, só eles são lidos
  e só neles vale o "seguir" (`notificar_whatsapp.envio_real_no_grupo`).
- **`numeros_equipe` vazio para a rotina**, com o motivo no log e na saída.
- **Áudio, foto ou outro não-texto do cliente** com espera aberta: uma resposta fixa por espera
  pedindo texto.
- **Dúvida do motorista com pergunta vetada** (cobrança, reentrega, taxa, multa, link, número
  longo) ou curta demais: vai para a logística; o cliente não recebe mais a frase genérica.
- **Sem dizer de qual acionamento**, a resposta do cliente só é aplicada se houver uma única
  espera viva no grupo; senão vai para a logística como ambígua.
- **Contexto da IA** não reapresenta mensagem de espera já encerrada ("ok, obrigado" não reabre).
- **Falha de WhatsApp no "siga a rota"** chega à logística com o título de falha.
- Toda mensagem do assistente sai assinada; chamado vindo do WhatsApp aparece no atendimento
  (computador e celular) como "pelo WhatsApp (responder no grupo)".

## Pendências para o piloto (nada disso foi corrigido)

1. Na escalada por "há mensagem no grupo", o motorista ainda lê "o embarcador ainda não
   respondeu" e o embarcador recebe o e-mail "ainda não recebemos a sua orientação", mesmo tendo
   escrito algo (`espera_cliente_avisos._escalar`).
2. A resposta ao não-texto vale para tudo que o gateway não entrega como texto: figurinha,
   documento e, se o gateway listar, evento do grupo. Esses mesmos itens também impedem o
   "seguir". Conferir no piloto que tipos chegam (o tipo do áudio nunca foi visto na sonda).
3. "Passei para a logística" ao cliente sai uma vez por espera só dentro de 120 min; nesse
   prazo, quem já leu essa frase não recebe "O motorista seguiu a rota às…" ao escrever de novo.
4. "retorno em 10min", "retorno em 1h", "retorno em meia hora" ainda liberam RETORNAR se a IA
   também errar a ficha (`interprete_whatsapp._OUTRO_SENTIDO`).
5. Pergunta vetada com acionamento já vivo vai para a logística em vez de responder "em
   andamento"; o caso vetado pode voltar à IA por até 10 min.
6. Mensagem do cliente escrita durante "aguarde 15" e nunca lida (gateway fora por mais de
   15 min) não impede o "seguir" do ciclo seguinte.
7. Com a trava em número, os dois grupos (motorista e embarcador) precisam estar em
   `grupos_piloto`; só o do embarcador faz o "siga" do motorista ir ao número de teste.
8. Depois de "seguiu sem resposta", nova mensagem do motorista sobre a mesma parada abre
   acionamento novo, com o cliente já avisado da saída.
9. Embarcador sem grupo e sem e-mail (motivos do local): o motorista que pediu pelo WhatsApp só
   tem retorno no chat do app.
10. O texto do cliente repassado à logística vive só na mensagem de WhatsApp; com teto ou gateway
    fora, o chamado entra na fila sem o texto.
11. `ouvidos_mensagens` guarda telefone e nome de toda mensagem lida, sem limpeza.
12. Imagem com legenda vira "outro": o relato do motorista escrito na legenda se perde.
13. Depois de uma parada da rotina, cobrança 1, cobrança 2 e "seguiu" podem sair em minutos
    seguidos.
14. Não há tela para ver por que uma mensagem não abriu acionamento (só por SQL em
    `ouvidos_mensagens.tratamento/motivo`).
15. Leitura com `limit=100` por grupo por minuto: medir a carga no gateway com muitos motoristas.
16. Sem trava de instância única: não rodar a rotina à mão com o timer ligado.
17. A hora da decisão registrada é a do início da rodada (encurta em segundos o "aguarde 15").
18. A rotina devolve 0 mesmo com erros; gateway fora não dispara o alerta de falha do systemd.
19. Correção ac26bc64 (grupo fora do piloto não segue; outra parada sem endereço não conta como
    outro local) não passou por revisor independente. Só torna o "seguir" mais raro.

## O que a revisão não avaliou

Qualidade real da classificação da IA (nenhuma chamada real foi feita); comportamento do gateway
com áudio, `chatName` e conversão de `@lid`; templates do painel e do portal para os estados
novos; envio de texto de clientes a uma API externa e leitura de grupos sem aviso aos
participantes (decisão de negócio).

## Fora do ramo

`test_notificar_whatsapp.test_toda_tarefa_do_infra_tem_nome_simples` já falhava na base (units
antigas de `infra/` sem nome simples). A unit nova tem nome.

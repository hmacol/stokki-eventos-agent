# Mudar a data de uma rota (rascunho ou enviada)

Desenho de 22/12/2026. Pedido do Hugo.

## Por quê

Em 22/12 uma rota do Litoral com 10 entregas, já lançada, teve que ficar para o dia
seguinte. Hoje a rota fica presa ao dia em que nasceu (`rascunhos_rota.data_alvo` e
`start_at` são gravados na criação e nenhuma função os muda). "Cancelar rota" devolve a
rota para "Pendentes de envio" do MESMO dia. Para adiar, a equipe remonta a rota no dia
seguinte, parada por parada.

O Hugo quer deixar a rota lançada hoje para o dia certo, direcionada a um motorista ou
aberta em Ofertas, e vê-la em "Rotas enviadas" do dia escolhido.

## O que se quer

- Um botão **"Mudar data"** no card da rota do `/planejamento`, para rota em rascunho e
  para rota enviada que ainda não saiu.
- A rota troca de dia com as mesmas paradas, a mesma ordem, o mesmo carro e a mesma
  hora de saída. Cada rota continua no estado em que estava: rascunho segue rascunho,
  enviada segue enviada. (No reenvio, o envio de sempre pode tirar pedido que não está
  pronto, fechado ou em conflito; ver regra 19.)
- Na rota enviada, quem muda a data escolhe o motorista: manter, direcionar para outro
  ou ofertar para motoristas.
- Quando uma rota enviada muda de dia, ficam sabendo: o motorista (pelo app, como hoje),
  a equipe (grupo interno) e, se a caixa for marcada, os embarcadores.

## O que não se quer

- **Fora do escopo:** montar do zero uma rota para um dia futuro (já se faz pela data no
  topo do planejamento); mudar a data de rota que já saiu; mexer em rota de dia que já
  passou (a regra de 23/08, dia passado é só consulta, continua valendo).
- **Seria um fracasso mesmo funcionando:** pedido perdido ou duplicado na troca (em duas
  rotas vivas, ou fora de rota e fora do pool); a rota mudar de dia na tela e continuar
  no dia antigo na Vuupt ou no app do motorista; embarcador avisado sem a caixa marcada;
  a rodada automática das 16h esconder ou replanejar a rota que foi movida.

## Restrições

- Código base: `origin/master` (9e8b185e em 22/12). O working tree principal
  (`c:\agente_stokki_eventos`) está com HEAD solto, no meio de um merge e 111 commits
  atrás: **construir num worktree novo a partir de `origin/master`**.
- Só o painel (`painel_agentes/`) muda. Sem mudança no app do motorista (sem OTA).
- Vuupt: só pelas funções que já existem (`rascunhos_rota.cancelar_rota_enviada`,
  `enviar_rascunho`, `trocar_motorista`). Nenhuma chamada nova à API.
- Testes com `unittest`, rodados de dentro de `painel_agentes/`, com a Vuupt simulada.
  Nada de escrita real na Vuupt nem envio real durante a construção.
- Tela nova segue `url_for()`; arquivo/rota novos entram no `MAPA_DO_SISTEMA.txt`.

## Caminhos considerados

| | Como | Troca |
|---|---|---|
| **A (escolhido)** | Cancela a rota na Vuupt, muda o dia do rascunho, aplica o motorista e reenvia | Só peças já em produção; romaneio e documentos se refazem no dia certo; motorista aceita de novo. Custo: número novo de rota na Vuupt; se o reenvio falhar a rota fica pendente no novo dia com o erro no card |
| B | Mudar a data da mesma rota na Vuupt (PUT) | Mantém número e aceite, mas nunca foi testado se a Vuupt aceita; o aceite valeria para um dia que o motorista não confirmou; código novo preso à Vuupt, de onde o sistema está saindo |
| C | Copiar a rota para o novo dia e cancelar a antiga | Deixa histórico no dia antigo, mas o mesmo pedido não pode estar em duas rotas vivas: a antiga teria que ser descartada de qualquer jeito |

O Hugo entregou o "como"; o caminho A é escolha do Claude. O histórico que o C daria
entra no A como uma linha no card.

## Como fica

### A janela

Rascunho: pede só o novo dia.

Enviada:

```
Mudar data da rota "Litoral" (10 entregas)
Novo dia:   [23/12/2026]
Motorista:  (•) Manter Fulano
            ( ) Direcionar para outro: [escolher motorista e carro]
            ( ) Ofertar para motoristas
Motivo:     [__________________________]   (obrigatório)
[ ] Avisar embarcadores
                       [Cancelar]  [Mudar e enviar]
```

- "Manter" vem marcado quando a rota tem motorista; sem motorista, nada vem marcado e
  "Manter" não aparece.
- Ao escolher o dia, a janela mostra dois avisos, se houver (nenhum trava, nenhum abre
  outra janela):
  - "N pedido(s) de região com dia fixo ficam fora do dia de visita: códigos" (consulta
    `/api/planejamento/checar-dia-fixo` com os pedidos da rota);
  - "N pedido(s) com agendamento para outra data: códigos e datas". O agendamento do
    pedido não é alterado.
- Rascunho cujo motorista escolheu a rota pelo app: a janela avisa "Fulano escolheu esta
  rota para 22/12" (regra 20).
- Depois de mudar, a tela mostra o resultado com um link "Ver em 23/12"
  (`/planejamento?data=...`).

### Regras

Decididas pelo Hugo:

1. Vale para rascunho e para enviada.
2. A rota precisa aparecer em "Rotas enviadas" do dia escolhido (quando era enviada).
3. Enviada: opções de motorista manter / direcionar para outro / ofertar.
4. Avisos: motorista, equipe e embarcadores; a caixa "Avisar embarcadores" vem
   **desmarcada**.

Escolhas do Claude (o Hugo pode trocar):

5. Novo dia: de hoje em diante e diferente do dia atual da rota. Sem trava de feriado
   ou domingo.
6. Rota enviada só muda se ainda não saiu: mesma checagem ao vivo do "Cancelar rota"
   (`STATUS_ROTA_NAO_INICIADA`). Rota com corrida Lalamove aberta é recusada com o
   motivo na tela.
7. Tudo é validado ANTES de tocar na Vuupt (dia, motivo, motorista, divulgação de rotas
   ligada quando a opção é ofertar). Recusa sempre com o motivo escrito.
8. Hora de saída: a mesma hora local, no novo dia (rota da tarde continua da tarde).
9. Rascunho publicado em Ofertas (`OFERTADA`) ou com publicação agendada: a publicação é
   retirada na mudança e a tela avisa "publique de novo no novo dia". Motivo: quem pode
   ver a oferta depende do dia (rodízio, disponibilidade).
10. No dia de destino a rota entra no lote que a tela já mostra (`lote_ativo`); se o dia
    não tem lote, nasce um. Assim a rodada das 16h acrescenta ao lado dela e não a
    esconde (ela já pula pedido que está em rascunho vivo).
11. "Ofertar para motoristas" usa a oferta de rota enviada que já existe
    (`nucleo/ofertas_rota_enviada.ofertar_pela_equipe`): a rota é reenviada sem motorista
    e aberta na aba Ofertas no mesmo clique (`marcar_enviado` já grava a rota em
    `nucleo_rotas` na hora, por `nucleo/rotas.registrar_rota_enviada`). Se esse espelho
    falhar, a rota muda de dia do mesmo jeito e o resultado diz "oferta não aberta: clique
    Ofertar para motoristas no card".
12. Reenvio falhou depois do cancelamento: a rota fica em "Pendentes de envio" do novo
    dia com o erro no card; "Confirmar e Enviar" tenta de novo. Nada volta para o dia
    antigo.
13. Histórico no card: "Adiada de 22/12: motivo" (enviada) ou "Veio de 22/12" (rascunho),
    com quem mudou e quando gravados. Guarda só a última mudança.
14. Aviso da equipe: sempre que uma rota ENVIADA muda de dia, no grupo "Rotas canceladas"
    do `/atendimento` (o mesmo do cancelamento), começando por "Rota adiada": rota,
    motorista, de/para, motivo, quem mudou, pedidos por embarcador e o que aconteceu com o
    reenvio (reenviada para Fulano / ofertada / reenvio falhou).
15. Aviso ao embarcador (só com a caixa marcada): conversa no chat do portal por
    embarcador, com os pedidos dele e as NFs: "A rota de entrega de 22/12 foi adiada para
    23/12: motivo. Pedidos afetados: ...". Passa pela tela Notificações com um tipo novo
    `rota_adiada` ("Rota adiada"), que **nasce em PILOTO** independente do config (a
    prévia vai para o grupo, nada chega ao embarcador) até o Hugo mudar na tela. Como a
    nova data já está na mensagem, a conversa não deve ficar cobrando resposta da equipe
    na fila.
16. Os avisos saem quando a data mudou, mesmo que o reenvio tenha falhado. Falha de
    aviso nunca desfaz a mudança.
17. Mudança de rascunho não gera aviso nem pede motivo.
18. Sem chave liga/desliga: é um botão manual, disponível para os níveis que já cancelam
    rota (total, operador, logística).
19. O reenvio é o envio de sempre: `_enviar_rascunho` tira da rota pedido em espera na
    Stokki, fechado no núcleo ou em conflito, e ele volta ao pool. A rota pode chegar ao
    novo dia menor. Quem saiu aparece no resultado da tela e no aviso da equipe.
20. Rascunho com motorista que escolheu a rota pelo app (`ofertas_rota` ESCOLHIDA): o
    motorista continua na rota e a data da oferta acompanha (`ofertas_rota.data_alvo`),
    para o app dele mostrar o dia certo. A janela avisa a equipe (ver "A janela"); ele
    ainda aceita ou recusa quando a rota for enviada.
21. Motorista mantido em rota enviada: em vez de "rota cancelada", ele recebe "sua rota
    de 22/12 foi adiada para 23/12", na hora, para qualquer dia de destino, pelo mesmo
    canal e com as mesmas chaves e tetos dos avisos do app
    (`nucleo/avisos_app_whatsapp.py`, que hoje só olha rotas de hoje e de amanhã). Nada
    novo é ligado. Motorista trocado ou rota ofertada: o motorista antigo recebe "rota
    cancelada", como hoje.

### Nome da rota e rodada da noite (decidido pelo Hugo em 22/12)

O nome padrão carrega o dia e o número: `Planejamento - 22/12/2026 - #7`. Esse dia no
nome é lido por `roteirizacao/incrementar_rotas.py` (acha as rotas do dia pelo prefixo) e
por `painel_agentes/mapa_rotas.buscar_rotas_para_mapa`.

22. Nome no padrão é trocado para o novo dia com o próximo número livre
    (`Planejamento - 23/12/2026 - #N`); nome que a equipe digitou fica como está. A rota
    movida vira uma rota normal do novo dia: aparece no `/mapa` e pode receber pedido
    novo na rodada da noite, como qualquer rota daquele dia.

Descartado: manter o nome antigo (a rota ficaria congelada, mas apareceria como "22/12"
no app do motorista, na Vuupt e no romaneio, e fora do `/mapa`).

Desenho aprovado pelo Hugo em 22/12/2026.

### Sequência da rota enviada

1. Validar tudo (regra 7).
2. `cancelar_rota_enviada` (checa ao vivo, cancela na Vuupt com os pedidos soltos, rota
   volta a rascunho).
3. Mudar dia, hora de saída e lote do rascunho; gravar o histórico.
4. Aplicar o motorista escolhido (ofertar = sem motorista).
5. `enviar_rascunho`.
6. Se a opção foi ofertar: abrir a oferta (regra 11).
7. Avisos (regras 14 a 16).

## O que fica para quem constrói

- Nome e lugar da função, do endpoint (sugestão: `POST /api/planejamento/mudar-data`) e
  das colunas do histórico.
- Nome digitado pela equipe que se repete no dia de destino: resolver como
  `duplicar_rascunho` resolve.
- Como trocar o aviso do motorista mantido (regra 21) sem que o "rota cancelada" saia
  junto.
- Checar ou não a prontidão dos pedidos antes de cancelar (regra 19), para avisar na
  janela quem vai sair.
- O que fazer com o que acompanha o rascunho e depende do dia. Conferir pelo menos:
  `rascunhos_plano_original`, horário programado da Lalamove, confirmação de rota pelo
  motorista (`regras/confirmacao_rotas.py`), evento `roteirizado` do freshhub
  (`nucleo/eventos_freshhub.py`) e quem mais lê `rascunhos_rota.data_alvo`.
- Reaproveitar ou não o módulo `aviso_rota_cancelada.py` para o aviso novo.
- Estado da conversa do portal na regra 15, conforme o que `portal_cliente/chamados.py`
  oferece.
- Proteção contra clique duplo.

## Como provar

- Testes novos cobrindo: rascunho muda de dia e aparece no lote certo; rascunho
  publicado perde a publicação; enviada com manter / outro / ofertar; recusa por rota
  iniciada, dia passado, mesmo dia, motivo vazio, Lalamove aberta e divulgação desligada
  (nada tocado na Vuupt em nenhuma recusa); reenvio que falha deixa a rota pendente no
  novo dia; aviso da equipe sempre, embarcador só com a caixa; piloto não abre conversa;
  nome padrão trocado e nome digitado mantido; pedido tirado no reenvio listado no
  resultado; motorista mantido recebe "adiada" e não "cancelada"; oferta escolhida pelo
  app acompanha a data.
- Suítes existentes do painel continuam verdes.
- Tela conferida no navegador em outra porta (rascunho: fluxo completo; enviada: janela
  e recusas).
- A bancada de homologação só lê a Vuupt, então o caminho da rota enviada não roda lá
  por inteiro. A prova real em produção (primeira rota adiada de verdade, ou uma rota de
  teste) fica combinada com o Hugo.

## Acréscimos depois da revisão final (22/12/2026, aprovados pelo Hugo: "pode fazer tudo, push e as duas correções")

23. **Pedido que já está em rota de outro dia não volta ao Pool.** O Pool da tela, a criação de
    rota a partir de pedidos selecionados e o incremento das rodadas passam a descontar os
    pedidos de TODO rascunho vivo de hoje em diante (`rascunhos_rota.service_ids_em_rascunho_vivo`,
    o mesmo critério que a geração das 16h já usa), e não só os do dia que está sendo visto.
    Antes, um rascunho de outro dia (o caso comum depois do botão Mudar data, ou um reenvio que
    falhou) deixava os pedidos soltos no Pool dos outros dias e eles podiam entrar numa segunda
    rota. A tela diz quantos pedidos ficaram fora do Pool por esse motivo e quais são (código,
    dia e rota), para ninguém procurar um pedido que "sumiu". Rascunho de dia passado que nunca
    foi enviado não segura pedido: ele volta ao Pool, como hoje.
24. **Aviso de rodízio no novo dia.** Ao escolher o dia na janela Mudar data, se o carro que vai
    na rota (o atual, em "Manter" e no rascunho; o escolhido, em "Direcionar para outro") tem a
    placa no rodízio naquele dia e a rota tem parada no Centro Expandido, a janela avisa:
    "A placa XXX está no rodízio em DD/MM e a rota tem parada no Centro Expandido." É a mesma
    regra do aviso de troca de carro do card (rodízio por dia, só com parada no Centro
    Expandido). Só avisa, não trava. Sem a lista de carros da Vuupt, não avisa.

## Acréscimos de 22/12/2026 à noite (pedido do Hugo: "corrige a Torre e os outros pontos que ficaram de fora")

25. **A Torre não conta como "sem rota" o pedido que já está em rota de outro dia.** O backlog da
    Torre (atrasados, pool e futuros, e o chip "Sem rota" do Planejamento) passa a descontar os
    pedidos de todo rascunho vivo de hoje em diante, e não só os do dia visto: o mesmo critério
    da regra 23.
26. **O botão "Incrementar" do Pool segue a regra 23.** O pedido selecionado que já está em rota
    de outro dia não entra em rascunho nenhum e conta nos "indisponíveis".
27. **Pedido que já está em rota não entra em outra.** Arrastar pedido do Pool para uma rota
    (rascunho ou enviada) e "Criar rota" com pedidos selecionados recusam o pedido que já é parada
    de um rascunho vivo de hoje em diante (inclusive da própria rota ou de outra do mesmo dia),
    dizendo em qual rota e de qual dia ele está. É a defesa contra tela aberta antes de uma
    mudança: o Pool já não mostra esses pedidos. Mover parada entre rotas e duplicar rota não
    mudam. Se a leitura das rotas falhar, não trava (só registra), como a trava do Retornando.
28. **A janela Mudar data ignora resposta de checagem de outra abertura.** A resposta atrasada da
    checagem de uma rota não escreve avisos na janela aberta depois para outra rota, mesmo com o
    mesmo dia escolhido.

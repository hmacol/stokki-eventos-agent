# Rotas abertas: fechamento a 1h e aviso ao motorista as 4h

Data: 09/12/2026. Pedido do Hugo depois de fechar a mao 16 rotas que ficaram abertas desde novembro.

## Por que

Rota que fica aberta nao entra na contabilizacao do financeiro do motorista. Hoje a rotina das 23h30
(`roteirizacao/finalizar_rotas_entregues.py`) fecha a rota com tudo finalizado em tres casos: iniciada
pelo motorista, Lalamove e rota operada pelo nosso app. Ficam de fora:

- a rota de motorista de verdade, nunca iniciada e fora do nosso app (so aparece no log);
- a rota com pedido ainda aberto: ninguem avisa o motorista (o aviso das 15h45 vai so pro grupo interno).

## Objetivo

1. A 1h, fechar toda rota de dia anterior em que todos os pedidos estao finalizados.
2. As 4h, avisar no WhatsApp privado o motorista que tem rota de dia anterior com pedido aberto,
   por tres dias, sempre dizendo que sem a baixa a rota nao e contabilizada no financeiro.

Fora do escopo: dar baixa em pedido pelo motorista, cancelar duplicata, mexer no nucleo, tela nova.
O que nao pode acontecer: mensagem real a motorista sem o Hugo ligar; rota ficar com o agente do token.

## Caminhos considerados

- **Estender a rotina que ja existe (escolhido).** Ela ja le a Vuupt, fecha pela troca de agente
  com devolucao conferida e para a rodada se a devolucao falhar.
- Rotina nova independente: duplicaria a troca de agente e as travas. Descartado.
- Aviso pelo app (push): o servidor nao manda push. Descartado.

## Desenho

### 1h: fechar (`finalizar_rotas_entregues.py`)

- Timer novo `infra/stokki-finalizar-rotas-entregues-1h.timer` (01:00), apontando pro mesmo service.
  O das 23h30 fica.
- Caso novo: rota `assigned`/`not_started`, com motorista de verdade (nem Lalamove, nem agente do
  token, nem vazio), fora do nosso app, de dia ANTERIOR, com tudo finalizado. Fecha pela mesma
  `finalizar_rota_pela_troca`. Atras da chave nova `finalizar_rotas_entregues.fechar_nao_iniciada`
  no `chaves.yaml` (desligada se faltar), ao lado da `fechar_app_nao_iniciada`.
- "Finalizado" continua sendo o `_tudo_entregue` de hoje: todo servico `done` (entregue ou sem
  sucesso) ou cancelado, com pelo menos um `done`. Rota so com cancelados nao fecha: so log.
- `DIAS_ATRAS` sobe de 14 pra 45.
- O limite `MAX_TROCAS_POR_RODADA` (15) passa a valer pra soma das rotas do app com as do caso novo.

### 4h: avisar (`roteirizacao/avisar_rotas_abertas.py`, novo)

- Le as rotas da Vuupt dos ultimos 3 dias (ontem, anteontem e o dia antes), nao encerradas, com
  servico aberto (nem `done` nem cancelado). E a janela que da os "tres dias": a rota de 08/12 e
  lembrada em 09, 10 e 11/12 e depois para sozinha, sem tabela de controle. Passado isso ela
  continua no aviso interno das 15h45 (`cancelar_rotas_sem_motorista.py`), que ja existe.
- Uma mensagem por motorista por dia, juntando as rotas dele. Telefone e nome de `motoristas`
  pelo `agent_id`. Assinatura `rota_aberta:<agent_id>:<data de hoje>` (nao repete no mesmo dia).
- Fora: Lalamove, agente do token, rota sem motorista, motorista sem telefone. Esses saem no log.
- Envio por `notificar_whatsapp.avisar_motorista_app_privado` (canal e teto dos avisos do app),
  tipo `rota_aberta`.
- Trava propria, mesma regra do canal: `avisos_rotas_abertas.forcar_destino_whatsapp` no config.
  Ausente = DESLIGADO; numero = piloto (tudo vai pra la); `""` = real no privado.
- `--modo-teste`: so lista quem receberia e o texto.
- Timer `infra/stokki-avisar-rotas-abertas.timer` (04:00) + service, com `OnFailure` do alerta.

Texto (uma rota):

> Olá, Iago. A rota de 08/12 ainda tem 3 pedidos sem baixa: PS-46005, PS-46047 e PS-46076.
> Sem a baixa a rota não é encerrada e não entra na contabilização do seu financeiro.
> Dê a baixa no app o quanto antes.

Com mais de uma rota, uma linha por rota. Ate 8 codigos por rota, depois "e mais N".

## Ligar (decisao do Hugo)

1. Deploy com tudo desligado; rodar os dois com `--modo-teste` na VPS e ler a lista.
2. Piloto: `avisos_rotas_abertas.forcar_destino_whatsapp` com o numero dele.
3. Real: trocar pra `""`. Fechamento novo: `fechar_nao_iniciada: true` no `chaves.yaml`.

## Nao medido

Se a troca de agente manda aviso no app Vuupt do motorista (em 09/12 foram 12 rotas a mao).

## Fica pro construtor

Nomes de funcao, formato do log, testes (`roteirizacao/test_*.py`, unittest) e a linha no
`MAPA_DO_SISTEMA.txt`.

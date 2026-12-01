# Rodada Cross + incremento das 19:40 (desenho)

Aprovado pelo Hugo em 30/11/2026.

## Por que

Os pedidos Cross (Quatro Estrelas principalmente) nascem "Aberto" na Stokki pela importação de XML
(16:20, 17:20, 18:50, 19:50). A rotina `stokki-conferir-cross-diario` (18:06) leva de "Aberto" a
"Aguardando Transportador", mas o que é criado depois dela fica parado até o dia seguinte: em 30/11
foram 22 pedidos da Quatro Estrelas (PS-45568 a PS-45589), criados na importação das 18:50. Depois de
avançar, o Hugo ainda seleciona os pedidos no pool e clica "Incrementar" à mão.

## O que faz

Rodada nova, todo dia às 19:40 (`stokki-cross-incremento.timer`):

1. **Avança o Cross**: a mesma rotina das 18:06 (todos os embarcadores com fluxo cross, menos Jersey
   Vale, 79). Falha num pedido não trava os outros nem o resto da rodada.
2. **Monta a seleção**: lista na Stokki os pedidos em "Aguardando Transportador" desses embarcadores.
3. **Incrementa só a seleção**: `incrementar_rotas.py` restrito a esses códigos. Primeiro rota já
   enviada à Vuupt, depois rascunho (decisão do Hugo: "Enviada e rascunho"), com as travas de sempre.
   O resto do pool não é tocado (nem dia fixo, nem área não atendida, nem realocação).
4. **Avisa o Hugo no WhatsApp**, no grupo só dele (`whatsapp_notificacoes.grupo_resumo_email_id`):
   quantos avançaram, quantas falhas, quantos entraram em rota (enviada / rascunho) e quantos ficaram
   pendentes, com o motivo e os códigos. Sem nada avançado, sem falha, sem entrada e sem pendente: não
   manda.

Junto: a importação da Quatro Estrelas perde o horário das 19:50 (ficam 16:20, 17:20, 18:50). É o timer
`importacao-stokki-quatro-estrelas.timer`, do 2º projeto, mexido direto na VPS.

## Decisões

- **Quais pedidos** (Hugo): todo pedido Cross em "Aguardando Transportador" ainda sem rota, tenha sido
  avançado às 18:06, às 19:40 ou à mão.
- **O que conta como Cross** (meu): pedido em "Aguardando Transportador" de embarcador com fluxo cross.
  O sistema não marca o fluxo por pedido; pedido de armazenagem de embarcador misto, já pronto, entra.
- **Reentrega fica de fora** (meu): só casa o código exato (`PS-1`); `PS-1-R1` não entra na seleção.
- **Data automática não segura** (Hugo, depois do 1º modo teste na VPS): pedido que chega depois do
  corte das 14h ganha data automática D+2, e os 22 da Quatro Estrelas de 30/11 ficariam todos pendentes.
  Na seleção, a data com origem AUTOMATICO é ignorada e o pedido entra na rota do dia seguinte, como
  pelo botão "Incrementar". Data do cliente/equipe e dia fixo de região continuam valendo.
- **Horário** (Hugo): 19:40, e a importação das 19:50 é cancelada.
- **A rodada das 18:06 continua como está**, sem incremento nem aviso.
- **Saída do processo**: falha de pedido no Cross não derruba a unit (vai na mensagem); erro do
  incremento ou da Stokki derruba (exit 1, `stokki-alerta-falha`).
- **Pendente sempre com motivo**: sem rota com espaço, aguardando agendamento, data futura, área não
  atendida, em espera na Stokki, pausado/dedicado/segurado/retornando/cliente não recebe no dia.

## Abordagens consideradas

1. **Segundo horário no timer das 18:06 + script orquestrador novo** (escolhida): reaproveita
   `conferir_cross_diario` e `incrementar_rotas`, com uma opção de seleção no incremento.
2. Importador da Quatro Estrelas dispara o avanço ao terminar: amarra dois projetos (deploy por scp).
3. Incremento do pool inteiro às 19:40: religa o automático que o Hugo desligou em 09/11.

## Fora do escopo

- Corrigir as falhas de Burin e Fruta Fina no Cross (SKU XD ausente na página do pedido).
- Avisar o motorista quando a rota enviada dele ganha pedido.
- Expedir os 35 pedidos antigos da Quatro Estrelas parados em "Aguardando Transportador".

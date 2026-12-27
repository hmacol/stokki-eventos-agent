# Push pro motorista quando a rota dele muda (design curto)

19/12/2026. Pedido do Hugo: "monta o envio de push quando a rota mudar".

## Intenção
Rota já enviada mudou no painel → o motorista dela fica sabendo na hora, com som, mesmo com o
app fechado. Hoje ele só vê quando abre o app (o servidor guarda `motoristas.push_token`, mas não
envia nada). O token só existe a partir do APK 1.3.1 (Firebase), então o começo é naturalmente um
piloto: em 19/12 só o login TESTE do Hugo tem token.

## Decisões do Hugo
- **Gatilhos (opção A):** só mudanças feitas por gente no painel: tirar pedido, incluir pedido,
  trocar motorista (avisa quem sai e quem entra) e **mudar a ordem das paradas**.
  Fora: mudança direta na Vuupt, retirada automática das 03h30 (`roteirizacao/fechar_pedido.py`),
  o próprio motorista tirando pedido no checklist de carregamento (`nucleo/carregamento.py`).
- **Envio (caminho 2):** na hora, agrupado por rota: cada mudança reinicia uma espera de 30 s
  daquela rota; passados 30 s sem mudança nova, sai UM aviso com o resumo.

## Abordagens consideradas
1. Na hora, um aviso por mudança: simples, mas 5 pedidos tirados = 5 notificações.
2. **Na hora, agrupado por rota (escolhida):** rápido e sem encher o celular; a espera fica na
   memória do painel (reinício nesses 30 s perde o aviso; o app mostra a mudança ao abrir).
3. Fila no banco + timer de 1 min: sobrevive a reinício, mas atrasa, cria unit nova e escreve
   mais no `dados.db` (histórico de lock).

## Como (minhas escolhas, o Hugo pode corrigir)
- **Módulo novo `nucleo/push_motorista.py`**:
  - `avisar(vuupt_route_id, tipo, quantidade=1, agent_id=None)` com `tipo` em
    `pedido_saiu | pedido_entrou | ordem | motorista_saiu | motorista_entrou | rota_cancelada`.
    Nunca levanta, não atrasa o clique.
  - Acumula por rota num dicionário em memória com `threading.Timer(30 s)`, que reinicia a cada
    chamada da mesma rota (trava com `threading.Lock`).
  - No disparo: confere a chave; acha o(s) motorista(s) e o token em `motoristas`
    (`agent_id` → `push_token`); a rota sai do núcleo (o espelho imediato já atualizou) e
    `motorista_saiu` leva o `agent_id` antigo; monta o texto; faz o POST para
    `https://exp.host/--/api/v2/push/send` (`sound: "default"`, `priority: "high"`, `data: {rota}`);
    grava o resultado.
- **Texto:** título "Sua rota mudou". Corpo: "Rota <nome que o app mostra>: 2 pedidos saíram,
  1 entrou, a ordem das paradas mudou. Abra o app para ver." Quem saiu: "A rota <nome> não é
  mais sua." Quem entrou: "Você recebeu a rota <nome>." Rota cancelada (tirou o último pedido):
  "A rota <nome> foi cancelada."
- **Chave nova** `api_motorista.push_rota_mudou.ativo` no catálogo (`chaves_sistema.py`, grupo
  dos motoristas), padrão **desligada**, liga em `/liberacoes`. Sem lista de pilotos (o token já
  limita a quem tem o 1.3.1).
- **Registro:** tabela `nucleo_push_enviados` (quando, rota, agent_id, tipo resumido, título,
  corpo, status `ENVIADO | SEM_TOKEN | ERRO | DESLIGADO`, erro/ticket). Ticket com
  `DeviceNotRegistered` → apaga o `push_token` daquele motorista (app desinstalado).
- **Ganchos (só no painel, depois do `ok`):** `painel_agentes/rascunhos_rota.py` (tirar ~2206 e
  ~2529, incluir ~2316, trocar motorista ~995, reordenar ~2372/2393), `painel_agentes/expedicao.py`
  (tirar ~493), `painel_agentes/painel_agentes.py` (lote do pool ~5153, incluir).
  `edicao_rota.trocar_motorista_veiculo` passa a devolver `agent_id_anterior` (já lê a rota ao vivo).
- **Homologação:** a guarda (`homologacao/guarda.py`) só deixa conectar em nome permitido;
  `exp.host` não está na lista → nada sai. Teste local: o POST é injetável (sem rede nos testes).

## Não é
- Não toca o app (sem OTA): tocar na notificação abre o app, que recarrega as rotas ao abrir.
  Abrir direto na rota fica para depois (precisa OTA).
- Não manda push de oferta de rota, mudança da Vuupt ou retirada automática.
- Sem recibos da Expo (só o ticket da resposta).

## Pronto quando
- Testes unitários: agrupamento (3 chamadas em 30 s = 1 envio com o resumo), troca de motorista
  (2 envios), chave desligada (nada sai, registra DESLIGADO), sem token (SEM_TOKEN),
  `DeviceNotRegistered` (token apagado), erro de rede não levanta.
- Em produção, com a chave ligada: o Hugo tira um pedido de uma rota de teste do login TESTE no
  painel e a notificação chega no celular dele com o app fechado; a linha aparece em
  `nucleo_push_enviados`.
- Deploy reinicia o `painel-agentes` (conferir `painel_execucoes` antes: reinício mata agente rodando).

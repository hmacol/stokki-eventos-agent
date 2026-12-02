# Mapa das leituras da Vuupt (01/12/2026)

Levantamento de todo ponto em que o legado ainda LÊ a Vuupt e usa o dado para decidir, agir ou mostrar.
Base: `origin/master` no commit `42b3c83a`. Complementa o `DOC_EXECUCAO_CLAUDE_SAIDA_VUUPT.md` (plano) e a
trava `nucleo/test_acoplamento_vuupt.py` (lista de arquivos que chamam a Vuupt).

Decisão do Hugo que orienta o corte (28/11): **continuar alimentando a Vuupt, mas não depender dela para nada.**
Então escrita e leitura feita só para conseguir escrever FICAM; leitura que decide ou mostra SAI.

## Andamento do corte (ramo `cortar-lacos-vuupt`)

| Etapa | Situação | O que entrou |
|---|---|---|
| 1. O espelho para de rebaixar | feita | `nucleo/em_rota.py`; sync de serviços grava EM_ROTA para `not_assigned` com rota válida; pool tira quem tem parada nossa; geração das 16h não replaneja o que já está planejado e continua o lote ativo; `comparar_pool` ajustado |
| 2. Uma pergunta nossa para "está em rota?" | feita em parte | pipeline não cancela serviço de pedido em rota; `cancelar_cancelados_stokki`, `atualizar_agendamentos_confirmados`, `reconciliar_pedidos_retirada` e `reagendar_feriado` tratam pedido em rota como em rota |
| 3. Rotas do dia pelo núcleo | pronta, DESLIGADA | `nucleo/rotas_do_dia.py` + chave `planejamento.fonte_rotas_do_dia` (ausente = vuupt); `buscar_rotas_do_dia` virou o ponto único e teve o fuso corrigido no caminho da Vuupt; sombra em produção em 01/12: 12 x 12 rotas de 02/12 e 13 x 13 de 01/12, 0 divergências |
| 4. Travas pelo núcleo | feita | `em_rota.execucao_da_rota` (o que o nosso banco sabe da execução); `edicao_rota` (tirar pedido, trocar motorista, rota iniciada), "Cancelar rota" do Planejamento e a trava do incremento em rota de hoje passam a recusar quando a rota ou o pedido já começou no NOSSO app, mesmo com a Vuupt dizendo que não. Só acrescenta trava, nunca afrouxa |
| 5. Resultado da entrega | em parte, chaves DESLIGADAS | e-mail de entrega concluída lê o núcleo atrás de `notificacao_entregas.fonte_resultado` (ausente = vuupt), com sombra `notificacao_entregas/comparar_fontes.py` e canhoto da Vuupt só de reserva; duas correções do resultado lido do núcleo (reentrega copia o serviço completo; retrato da parada vale sobre o pedido); comprovante do portal usa a NOSSA foto mesmo sem checklist na Vuupt. O miolo veio do worktree `saida-vuupt-leituras`, que estava sem commit desde 29/11 |
| 6. Telas e identidade | só o fuso | a cópia do portal de `buscar_rotas_do_dia` passou a pedir o dia LOCAL em UTC. O resto NÃO foi feito: portal do dia, e-mails das 07h e das 20h, Torre e mapa seguem lendo a Vuupt; a identidade do embarcador segue sendo o `sender_id` da Vuupt; casamento de NF e boleto segue pelo título e CNPJ da Vuupt |

Etapa 5, o que falta: ligar as duas chaves depois da sombra (`expedicao.fonte_resultado` e
`notificacao_entregas.fonte_resultado`); pergunta de reenvio e lista de Pedidos Parados ainda leem `done` da Vuupt;
e o resultado "do núcleo" de rota NÃO operada pelo app continua sendo cópia da Vuupt (laço 1) até todos os
motoristas baixarem pelo nosso app.

Ficou de fora da etapa 2, de propósito: o pipeline continua ATUALIZANDO (PUT) o serviço de pedido em rota sem
aceite (endereço, volumes), como sempre fez; `conferir_pool` e a trava de reentrega do `expedir_pedidos` leem o
resultado da entrega (laço 4); o portal (`alterar_entrega`, `solicitacoes_execucao`) e o `realocar` da tela usam
travas ao vivo (laço 5).

Etapa 3, o que falta pra ligar a chave: rodar a sombra por alguns dias (`py -3.11 -m nucleo.rotas_do_dia --data hoje`
e `--data amanha`) e ligar `planejamento.fonte_rotas_do_dia: nucleo` no config da VPS. Não cobertos pela chave: a
cópia do portal (`portal_cliente/dados_cliente.buscar_rotas_do_dia`, que alimenta o portal e os e-mails das 07h e das
20h e ainda tem o fuso cru) e as telas que chamam `listar_rotas` direto (Torre, mapa). Rota que só existe no app (sem
id na Vuupt) fica fora da lista do núcleo até os consumidores aceitarem rota sem esse id.

## Como este mapa foi feito e o que foi conferido

- Inventário mecânico: 73 arquivos de produção falam com a Vuupt; cerca de 55 leem.
- Quatro varreduras de leitura de código (planejamento, execução, documentos, portal), cerca de 150 pontos.
  Cerca de 80 deles DECIDEM algo sozinhos.
- **Conferido diretamente (código e, onde indicado, banco de produção):**
  - pool devolve pedido que já está em rota (código + 105 paradas medidas na VPS em 01/12);
  - pipeline cancela serviço `not_assigned` sem tirar da rota (`pipeline.py:830-931`);
  - guarda do cancelamento some quando a leitura falha (`roteirizacao/cancelar_servico.py:108`);
  - romaneio apaga os PDFs da data e regenera só o que a Vuupt lista (`gerar_pdf_romaneios.py`);
  - `buscar_rotas_do_dia` filtra o dia sem converter fuso (`avisar_motoristas_rotas.py:145`);
  - "Excluir da rota" devolve ao pool quando a Vuupt diz que a rota não começou (`rascunhos_rota.py`, `aplicar_efeitos_pos_remocao`);
  - rota operada pelo nosso app não aparece como iniciada na Vuupt (comentário em `nucleo/sincronizar_vuupt.py:413`).
- **Todo o resto veio das varreduras e não foi conferido ponto a ponto.** O que está marcado "(inf.)" é dedução,
  não leitura direta do código. Conferir antes de mexer em cada ponto.
- Não lido: `config.yaml` da VPS (valor real das chaves de fonte).

Classes: **DECIDE** (muda comportamento sozinho) · **TELA** (só mostra a uma pessoa) · **PRÉ** (lê só para escrever
na própria Vuupt; fica enquanto a réplica existir) · **SOMBRA** (só compara ou exporta).

## Os seis laços

Os 150 pontos se reduzem a seis mecanismos. Cortar o mecanismo resolve todos os pontos dele.

### Laço 1: o espelho copia a Vuupt por cima do nosso estado (causa raiz)

`nucleo/sincronizar_servicos_vuupt.py` (15 min), `nucleo/sincronizar_vuupt.py` (xx:15/xx:45) e `ressincronizar_ids`
(logo depois de cada escrita pela tela ou pelo portal) gravam no núcleo o que a Vuupt diz, por cima do que nós
já sabíamos. Por isso **trocar uma leitura para o núcleo não corta o laço**: o núcleo é a Vuupt com atraso.

| O que é sobrescrito | Efeito |
|---|---|
| status do pedido (`not_assigned` vira ABERTO) | pedido em rota sem aceite volta ao pool (bug de 01/12) |
| `agendamento_inicio/fim`, `vuupt_route_id`, `driver_id` (sem COALESCE) | data e rota que nós gravamos são trocadas |
| serviço com `deleted_at` ou 404 | vira CANCELADO no núcleo (evento PEDIDO_SUMIU_DA_VUUPT) |
| serviço reagrupado ("PS-1, PS-2") | a linha antiga perde o `vuupt_service_id` e some do pool |
| parada ausente na listagem da rota | vira CANCELADA ("Retirada desta rota na VUUPT") |
| rota com 404 | `nucleo_rotas` vira CANCELADA |
| `agent_id` da rota | copiado cru; o motorista pode perder a rota no app (inf.) |
| `nucleo_paradas.situacao`, `nucleo_servicos.status` | o "resultado lido do núcleo" (`nucleo/resultados.py`) continua sendo a Vuupt |

Quem herda sem saber: pool, portal (`pode_anexar`, `_vivos`, `decidir`), cancelamentos automáticos, vigia de
documentos, relatórios do financeiro, batimento das 07:25, e a chave `expedicao.fonte_resultado: nucleo`.

### Laço 2: a régua "`not_assigned` = pedido livre no pool"

Serviço em rota enviada sem aceite do motorista, em rota agendada e em rascunho continua `not_assigned` na Vuupt.
Todo ponto que usa essa régua pode agir sobre pedido que já está em rota.

| Ponto | O que faz com a régua | Classe | Quando |
|---|---|---|---|
| `nucleo/pool.py:50,174` | monta o pool (só `status = ABERTO`, sem olhar rota) | DECIDE | 16h, 19h40, tela |
| `pipeline.py:830-931` | cancelado na Stokki ou virou retirada: cancela o serviço; senão reescreve (PUT). Não tira da rota | DECIDE | 5 min e de hora em hora |
| `pipeline.py:817-847` + `fingerprint_status_vuupt.py` | fora de `not_assigned`: para de atualizar o pedido (12 h; `done` para sempre) | DECIDE | idem |
| `roteirizacao/cancelar_cancelados_stokki.py:168-198` | "no pool" = `not_assigned` e sem rascunho ENVIADO: cancela. Rota do incremento ou manual não tem rascunho (inf.) | DECIDE | 15 min, 07-22h |
| `atualizar_agendamentos_confirmados.py:181-208` | só aplica a data confirmada se `not_assigned` | DECIDE | 16h, 18h |
| `reconciliar_pedidos_retirada.py:85-89` | DELETE automático do que virou retirada, sobre o universo `not_assigned` | DECIDE | 08-20h, de 2 em 2 h |
| `reagendar_feriado.py:128-133` | reagenda o pool; lê a Vuupt mesmo com fonte núcleo | DECIDE | manual |
| `roteirizacao/conferir_pool.py:120-128` | outro serviço do pedido `done` na Vuupt + Stokki "Enviado": cancela e tira dos rascunhos | DECIDE | 16h |
| `roteirizacao/datas_automaticas.py:73-95` | quem está em rota (lista da Vuupt) não anda a data | DECIDE (proteção) | 16h |
| `roteirizacao/incrementar_rotas.py:529-869` | "já em rota", rotas candidatas e trava de rota iniciada, tudo pela lista da Vuupt | DECIDE | 19h40, botão |
| `nucleo/materializar.py:411-425` | serviço fora de `not_assigned`: recusa e a parada sai do envio | PRÉ + tira parada | envio de rascunho |
| `expedir_pedidos.py:485-551` | `not_assigned` na Vuupt: não duplica a reentrega e responde "disponível" ao embarcador | DECIDE | reentregas |
| `painel_agentes/planejamento_rotas.py:2721-2790` | realocar pedidos do cliente: tira de rota e reagenda, sem aviso | DECIDE | botão |
| `portal_cliente/alterar_entrega.py:81-107` | aceita ou recusa a alteração do cliente pelo status e `route_id` da Vuupt | DECIDE | ação do cliente |
| `portal_cliente/solicitacoes_execucao.py:333-376` | de qual rota tirar; sem `route_id` na Vuupt, "fora de rota confirmado" | DECIDE | ação do cliente, painel |

Substituto: uma única pergunta respondida por nós, "este pedido está em rota?" = tem parada em rascunho
ENVIADO/OFERTADA ou em `nucleo_paradas` de rota não cancelada.

### Laço 3: "quais são as rotas do dia e o que tem nelas" vem da Vuupt

`buscar_rotas_do_dia` (duas cópias: `roteirizacao/avisar_motoristas_rotas.py:145` e `portal_cliente/dados_cliente.py:323`)
e `rotas_client.listar_rotas`. As duas cópias filtram `start_at` pelo dia sem converter fuso; a Vuupt devolve UTC,
então rota que sai entre 21h e 23h59 cai no dia seguinte. A função certa existe: `nucleo/normalizacao.janela_utc_do_dia`.

| Ponto | O que faz com a lista | Classe | Quando |
|---|---|---|---|
| `roteirizacao/gerar_pdf_romaneios.py:1308` | apaga todos os PDFs da data e gera 1 por rota listada; sem erro quando a lista vem incompleta | DECIDE | 04:00, botão |
| `roteirizacao/atualizar_volumes_conferidos.py:131` | escolhe de quais pedidos ler o volume na Stokki | DECIDE | 03:50 |
| `roteirizacao/documentacao_rota.py:296-396` | rota não listada "não é preparada" (só log) | DECIDE | envio e edição de rota |
| `roteirizacao/batimento_rota.py:210` | escolhe os pedidos a tirar da rota (sem NF / não liberado) | DECIDE | 03:30, 03:35 |
| `notificacao_transportadoras/notificar_transportadoras.py:311` | "vai por transportadora" pelo endereço e rotas da Vuupt; manda XML | DECIDE | 04:10 |
| `notificar_nfs_em_rota.py:300` | e-mail ao embarcador "NFs saindo hoje" | DECIDE | 07:00 |
| `resumo_diario_embarcador.py:448` | e-mail das 20h: entregue / falha / não concluída | DECIDE | 20:00 |
| `roteirizacao/avisar_motoristas_rotas.py:600` | quem recebe aviso, nº de entregas, horário | DECIDE | manual |
| `portal_cliente/dados_cliente.py:323-408` | situação, "Parada N de M", motorista, KPIs, Excel | TELA | cada abertura do portal |
| `portal_cliente/assistente.py:73-81` | contexto do assistente que responde ao cliente | TELA | chat |
| `painel_agentes/torre_controle.py:1260-1349` | cards, fila de insucessos, KPIs | TELA | Torre |
| `painel_agentes/expedicao.py:269-379` | tela da Expedição e PDF | TELA | tela |
| `painel_agentes/mapa_rotas.py:91` | mapa | TELA | tela |
| `roteirizacao/cancelar_rotas_sem_motorista.py:193` | alerta de rota sem baixa | TELA | 15:45 |
| `revisar_complexidade_entrega.py:116` | planilha de revisão | TELA | manual |

Substituto que já existe: `nucleo.rotas.listar_rotas_dia(data, com_paradas=True)` (`nucleo/rotas.py:185`);
`registrar_rota_enviada` (`nucleo/rotas.py:123`) grava `nucleo_rotas` e `nucleo_paradas` no envio do rascunho.
Lacuna a fechar antes: o incremento e a edição de rota enviada precisam gravar a parada no núcleo na hora (hoje
dependem do sync, inf.).

### Laço 4: o resultado da entrega (entregue / insucesso / canhoto) vem da Vuupt

| Ponto | O que faz | Classe | Chave de fonte | Quando |
|---|---|---|---|---|
| `expedir_pedidos.py:192-260` | `done/success` na Vuupt: expede na Stokki, baixa reserva do WMS, anexa canhoto. Sem volta | DECIDE | `expedicao.fonte_resultado` (ausente = vuupt) | 08-19h, 30 min |
| `expedir_pedidos.py:1643-1694` | `done/failed`: tratativa, pergunta de reenvio ao embarcador, e-mail e WhatsApp | DECIDE | a mesma | idem |
| `expedir_pedidos.py:303-335` | PDF do canhoto anexado na Stokki | DECIDE | com `nucleo`, usa o comprovante próprio | idem |
| `notificacao_entregas/vuupt_entregas.py:29-39` | e-mail "ENTREGUE / NÃO ENTREGUE" ao embarcador | DECIDE | nenhuma em master | 06-23h, 5 min |
| `insucesso_entrega/aplicar_resposta_insucesso.py:210,294` | reentrega `done` na Vuupt fica; senão DELETE e vira Retornando | DECIDE | nenhuma | clique do embarcador |
| `painel_agentes/pedidos_parados_triagem.py:740-840` | tira da lista o que a Vuupt dá como entregue | DECIDE | nenhuma | tela |
| `painel_agentes/pedidos_parados_triagem.py:1585-1662` | classifica sozinho e grava tratativa | DECIDE | nenhuma | botão |
| `painel_agentes/acoes_pedidos.py:127-181` | bloqueia reenvio se a Vuupt diz serviço vivo | DECIDE | nenhuma | botão |
| `validacao_checklists/validar_checklists.py:189-303` | reprovado: clona o serviço -C1 | DECIDE | nenhuma | sem timer na VPS |
| `portal_cliente/app.py:772-792`, `link_canhoto.py:62-73` | exige checklist com imagem NA VUUPT antes de tentar o comprovante próprio | DECIDE | nenhuma | clique do cliente |
| `comprovante_entrega/gerar_comprovante.py:68-113` | fotos: núcleo primeiro, Vuupt de reserva; texto do PDF (sucesso/insucesso, endereço) da Vuupt | TELA | ordem fixa | abertura do comprovante |
| `portal_cliente/dados_cliente.py:513-527` | card de 30 dias | TELA | nenhuma | portal |
| `verificar_entregues_nao_expedidos.py:126-250` | e-mail interno | TELA | nenhuma | 07:15 |
| `painel_agentes/consulta_expedicao.py:246-345` | veredito "no caminhão / no galpão / entregue" | TELA | nenhuma | tela |
| `batimento/medir.py:226-318` | tabelas `batimento_*` | SOMBRA/TELA | nenhuma | 07:25 |

Substituto: `nucleo.resultados.listar_concluidos` e `nucleo_comprovantes` (existem). **Só vale depois do laço 1**:
hoje `nucleo_paradas.situacao` e `nucleo_servicos.status` são cópia da Vuupt para rota não operada pelo app, e a
Vuupt ainda ganha quando fecha parada que o app não fechou.

### Laço 5: travas ao vivo ("a rota já começou?", "o pedido está em andamento?")

Rota operada pelo nosso app não aparece como iniciada na Vuupt (ela só sabe o que a ponte repete).

| Ponto | Trava | Classe | Quando |
|---|---|---|---|
| `roteirizacao/edicao_rota.py:68-166` | regra única de "pode sair", "rota iniciada", "só troca o carro" | DECIDE | botões; batimento 03:30 |
| `painel_agentes/expedicao.py:399-494` | "Excluir da rota": não iniciada (Vuupt) devolve ao pool; iniciada vira Retornando | DECIDE | Expedição, Torre |
| `painel_agentes/rascunhos_rota.py:1982-2120` | cancelar rota enviada; 404 ou `canceled` descarta o rascunho | DECIDE | botão, portal |
| `roteirizacao/cancelar_servico.py:107-117` | não cancela em andamento; some se a leitura falhar | DECIDE | portal |
| `painel_agentes/acoes_pedidos.py:230-358` | trava antes de cancelar, mudar endereço, agendar | PRÉ | botões |
| `painel_agentes/cancelar_finalizacao.py:105-116` | `done` da Vuupt vale no lugar do núcleo | PRÉ | botão |
| `painel_agentes/torre_controle.py:443-646` | marcar entregue / sem sucesso: trava pela Vuupt e escreve só na Vuupt | PRÉ | botões |
| `nucleo/carregamento.py:207-233` | checklist de carregamento (rota APP não lê a Vuupt) | PRÉ | app |

Substituto: `nucleo_rotas.iniciada_em/status` e `nucleo_paradas.situacao`, que o app grava direto.
`aplicar_resposta_insucesso._rota_em_andamento` já faz certo (núcleo primeiro, Vuupt em OU).

### Laço 6: identidade e cadastro

| Ponto | Dependência | Classe |
|---|---|---|
| `portal_cliente/auth_cliente.py:160-264` | `sender_id` da Vuupt é a identidade do embarcador: filtra dados, confere dono, chave de cache | DECIDE (autorização) |
| `documentos_pedido/matcher.py:292-379`, `processar_documentos.py:127-183` | dono da NF/boleto pelo título e cliente (CNPJ) na Vuupt; pedido sem serviço lá nunca casa | DECIDE |
| `ler_planilha_entregas_nuu.py:512-626` | casa NF com pedido pelo título na Vuupt e grava agendamento confirmado | DECIDE |
| `roteirizacao/notificar_agendamento_pendente.py:93` | CNPJ do cliente (Vuupt) decide e-mail urgente ao remetente | DECIDE |
| `painel_agentes/planejamento_rotas.py:2546-2583` | CNPJ decide de qual cliente se edita nível, horário e dias | DECIDE |
| `coleta_emporio_quatro_estrelas/lancar_coleta.py:116-258` | "já lancei hoje" conferido na Vuupt | DECIDE |
| `lalamove_integracao.py:246` | telefone do destinatário | DECIDE (conteúdo) |
| `sincronizar_cpf_motoristas.py`, `sincronizar_placas_motoristas.py` | CPF e placa vindos de `/agents` e `/vehicles` | DECIDE (indireto, manual) |
| config `lalamove.agent_id_vuupt`, motivo `5744`, `agent_id` na planilha de motoristas | IDs da Vuupt como chave | DECIDE |

Substitutos verificados nas varreduras: `nucleo_pedidos.destinatario_codigo`, `destinatario_telefone`, `customer_id`,
`titulo`; `cnpj_embarcador` em `interno`; `bd_motoristas`. Formato do título no núcleo x Vuupt não conferido.

## O que fica (enquanto a réplica existir)

- Escrita: `nucleo/ponte_vuupt.py`, `nucleo/materializar.py`, `rotas_client` (criar, editar, cancelar rota),
  `roteirizacao/finalizar_rotas_entregues.py`, `nucleo/baixa_sem_app.py`, `retiradas/acompanhar_retiradas.py`,
  `vincular_veiculos_motoristas.py`.
- Leitura só para escrever (PRÉ): achar o id do serviço, o `customer_id` do contato, a rota onde aplicar.
- Sombra: `nucleo/comparar_vuupt.py`, `nucleo/comparar_pool.py`, `nucleo/exportar_historico_vuupt.py`,
  `verificar_pedidos_duplicados_vuupt.py` (roda em modo relatório), `expedir_pedidos.py --sombra-resultado`.

## Chaves de fonte que existem hoje

| Chave | Cobre | Não cobre |
|---|---|---|
| `planejamento.fonte_pool` (`vuupt` / `nucleo` / `freshhub` / `stokki`) | de onde sai a lista do pool; `stokki` também o pedido sem serviço | pedido com serviço que já está em rota; `reagendar_feriado` e laboratório leem a Vuupt salvo `stokki` |
| `expedicao.fonte_resultado` (`vuupt` / `nucleo`; ausente = vuupt) | entregues e insucessos da expedição | o núcleo que ela lê é cópia da Vuupt (laço 1) |
| `api_motorista.ponte_vuupt.*` | liga a réplica app -> Vuupt | é escrita |

Portal, romaneio, avisos, Torre e e-mail de entrega não têm chave de fonte em `origin/master`.

## Ordem de corte sugerida

1. **Laço 1, o espelho para de mandar em nós.** O sync só preenche o que não sabemos e nunca rebaixa estado que nós
   gravamos (em rota, agendamento, motorista). Sem isso, nenhuma troca de fonte corta o laço. Inclui o filtro do pool
   por rota (correção do bug de 01/12).
2. **Laço 2, uma pergunta nossa para "está em rota?".** Função única usada por pipeline, cancelamentos, agendamentos,
   retirada e portal.
3. **Laço 3, rotas do dia pelo núcleo** nos jobs da madrugada (romaneio, volumes, batimentos, transportadoras) e nos
   e-mails das 07h e 20h. Resolve o fuso junto. Antes: incremento e edição de rota gravam a parada no núcleo na hora.
4. **Laço 5, travas pelo núcleo** (rota iniciada pelo app).
5. **Laço 4, resultado da entrega**: e-mail de entrega, expedição na Stokki (a mais sensível, por último), comprovante
   do portal sem exigir checklist da Vuupt.
6. **Laço 6 e telas** (portal do dia, Torre, identidade por CNPJ): maior volume, menor risco de ação errada.

Cada etapa com sombra e volta por configuração, como o plano mestre já exige.

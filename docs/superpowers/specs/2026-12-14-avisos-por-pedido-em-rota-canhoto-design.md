# Avisos ao cliente: programado às 07h, em rota e entregue por pedido, canhoto validado depois

Data: 14/12/2026. Base de código: `origin/master` em 22bc68b8.
Especificação aprovada pelo Hugo em 14/12. Prévia com os e-mails desenhados: https://claude.ai/artifact/324KEkf7VaVWHbbxydcUW2

## Por quê

O cliente (embarcador) não entendia se o pedido estava na rua ou parado no galpão. A primeira etapa
arrumou o portal (commit e3029815, chave `portal_cliente.status_nucleo.ativo`, ligada em 14/12):
"Em rota" = o carro saiu, "Próxima entrega" = o motorista está indo para aquele cliente, e o
"Programado" sumiu. Esta etapa leva a mesma clareza para os e-mails.

O que o Hugo definiu em 14/12:

1. Às 07h, um e-mail com tudo que está programado para o dia.
2. Depois, e-mails **por pedido**, só para o cliente que ativar no botão Notificações do portal:
   um quando o pedido entra em rota e um quando é entregue, com o canhoto.
3. Se o canhoto precisar de validação, o e-mail de entregue diz isso; quando a equipe validar, o
   canhoto vai em outro e-mail.
4. Se a equipe reprovar a foto, o cliente não recebe nada na hora; o e-mail do canhoto só sai
   quando alguém subir a foto certa.

## O que já existe (não refazer)

| Peça | Onde | Estado em 14/12 |
|---|---|---|
| E-mail das 07h, um por embarcador | `notificar_nfs_em_rota.py`, tipo `nfs_em_rota`, timer `stokki-notificar-nfs-em-rota` | Roda todo dia, só em piloto (vai para o Hugo) |
| E-mail "Entregue" por pedido, com canhoto em PDF | `notificacao_entregas/` (`notificar_entrega_concluida.py`, `regras_entrega.py`, `montar_email_entrega.py`), tipo `entrega_concluida`, timer `stokki-notificar-entregas` a cada 5 min, 06h às 23h | Ligado para clientes de verdade desde 17/11 |
| Liga/desliga do cliente | `preferencias_notificacao.py` (`TIPOS`), tela `portal_cliente/templates/_notificacoes.html`, `GET/POST /api/notificacoes` | 47 embarcadores com preferência; 42 com `entrega_concluida` ligada |
| Liga/piloto/desliga da Fresh Log | `controle_notificacoes.py` (`TIPOS`, `decidir`), tela `/notificacoes` do painel (`painel_agentes/notificacoes_tela.py`) | `entrega_concluida` LIGADO; `nfs_em_rota` sem linha (vale o config = piloto) |
| Conferência automática da foto do canhoto no app | `nucleo/validacao_fotos.py`, resultado em `nucleo_comprovantes.resultado_validacao` (`APROVADO`/`REPROVADO`/NULL) e `validado_por` (`IA`/`HUMANO`) | Ligada. Foto `REPROVADO` gravada = o motorista seguiu sem conseguir melhorar |
| Página **Canhotos** | `/canhotos` em `painel_agentes/painel_agentes.py`, `POST /api/canhotos/<id>/revisar` → `nucleo/operacao.revisar_comprovante` | No ar. 51 canhotos `REPROVADO` por IA sem revisão; entram 3 a 9 por dia; última revisão humana em 03/12 |
| Página **Canhotos pendentes** | `/canhotos-pendentes`, `nucleo/canhotos_manuais.py` (`pendentes`, `salvar`, `caminho_canhoto_manual`) | No ar. Lista entregues sem nenhum comprovante; o escritório sobe o canhoto |
| Regra de "saiu" e os nomes do portal | `portal_cliente/dados_cliente.py`: `linhas_das_rotas(..., status_nucleo=True)`; fonte das rotas pela chave `portal_cliente.fonte_nucleo.ativo` (`portal_cliente/fonte_nucleo.py`) | No ar |

## Objetivo

1. E-mail das 07h com o texto e os selos corretos ("previstas para hoje", nomes do portal).
2. E-mail novo "Pedido saiu para entrega", um por pedido, opt-in do cliente.
3. E-mail de entregue que não anexa canhoto reprovado e avisa que está em validação.
4. E-mail novo "Canhoto do pedido", quando a equipe aprova a foto ou sobe a foto certa.
5. No portal, o cliente enxerga um bloco "Por pedido" com as duas chaves.

Fora do escopo:
- WhatsApp. Só e-mail.
- Mudar o que o portal mostra no botão Canhoto do pedido (ver "Limites aceitos").
- O status "Carregado" pela bipagem (`docs/superpowers/specs/2026-12-04-status-carregado-portal-email-design.md`):
  continua parado. Aquele desenho ainda fala em "Programado" e muda o mesmo e-mail das 07h; precisa
  ser revisto contra este antes de ser construído.
- Ligar o envio real do e-mail das 07h ou do "Em rota". Quem liga é o Hugo, pela tela Notificações.
- Resumo das 20h (`resumo_diario_embarcador.py`): não muda.

O que seria fracasso mesmo funcionando:
- Cliente receber dois e-mails "saiu para entrega" do mesmo pedido, ou dois de canhoto.
- Cliente receber "saiu para entrega" de pedido que o portal mostra como "Aguardando saída".
- Cliente que nunca ativou "Em rota" receber esse e-mail.
- Ligar a chave nova do canhoto e um cliente nunca mais receber o canhoto de um pedido que a
  equipe aprovou.
- Qualquer mudança no que os 42 clientes do "Entregue" recebem enquanto a chave nova do canhoto
  estiver desligada.
- Um clique na página Canhotos ficar esperando SMTP.

## Caminhos considerados

**Frequência do aviso de saída**
- Um por dia por cliente, com corte ao meio-dia: era a minha recomendação. Descartado pelo Hugo.
- Um a cada carro que sai: descartado junto.
- **Um por pedido, opt-in: escolhido pelo Hugo.** Um cliente tem em média 8 pedidos por dia em
  rota (maior dia da semana: 57); quem ativar recebe um e-mail por pedido na saída e outro na
  entrega. O Hugo sabe do volume.

**O aviso de saída e o e-mail das 07h**
- Substituir o das 07h pelo aviso de saída: descartado pelo Hugo.
- **Conviver: escolhido.** Às 07h a previsão do dia; na saída, o aviso por pedido.

**Onde a equipe valida o canhoto**
- Tela nova: desnecessária.
- Retomar o ramo `correcao-canhoto` de outubro: não entra aqui.
- **Páginas Canhotos e Canhotos pendentes, que já existem: escolhido pelo Hugo.**

**Como o "Aprovar" vira e-mail** (decisão minha)
- Mandar o e-mail dentro do clique: prende a tela no SMTP e cria um segundo caminho de envio.
- **A rotina de 5 minutos do "Entregue" percebe a aprovação e manda: escolhido.** O cliente recebe
  em até 5 minutos; a tela só grava a revisão, como hoje.

**De onde o "Em rota" lê** (decisão minha)
- Direto das tabelas do núcleo, com montagem própria da linha: duplicaria a regra do portal e as
  duas poderiam divergir.
- **As mesmas funções do portal (`dados_cliente`), com `status_nucleo=True`: escolhido.** O e-mail
  nunca diz algo diferente da tela.

## Parte 1: e-mail das 07h

Em `notificar_nfs_em_rota.py`:

- Assunto: `Freshlog | Entregas previstas para hoje (DD/MM): N nota(s)`. Sai o "em rota" do assunto.
- Título "Entregas previstas para hoje"; frase "temos N nota(s) sua(s) previstas para entrega em N rota(s)".
- `pedidos_saindo_hoje` chama `linhas_das_rotas(..., status_nucleo=True)`. `SITUACOES_NO_EMAIL`
  passa a incluir `proxima_entrega`.
- Selo por pedido: "Em rota" quando a situação é `em_rota` ou `proxima_entrega`; "Aguardando saída"
  nos demais. O selo "Programado" some.
- Tabela com 3 colunas: NF (com o código do pedido embaixo), Destinatário (com "Parada N de M" e a
  hora de saída embaixo, quando houver), Situação. Cinco colunas estouram no celular.
- Cabeçalho de cada rota: "Rota N · Motorista: Nome · Placa XXX" (como hoje).
- Rodapé do envelope: "previsão diária automática das entregas".
- Rótulo do tipo `nfs_em_rota`: "Previsão do dia", descrição "Toda manhã, a lista das notas
  previstas para entrega no dia." em `preferencias_notificacao.TIPOS` e em
  `controle_notificacoes.TIPOS`. A chave interna continua `nfs_em_rota`.

Continua um por dia, às 07h, com as mesmas travas. Sem chave nova: este e-mail só vai para o Hugo hoje.

## Parte 2: e-mail "Pedido saiu para entrega"

Rotina nova, no molde de `notificacao_entregas/notificar_entrega_concluida.py` (estado por serviço,
`--modo-teste`, teto por rodada, pausa entre envios, resumo no log).

**Tipo novo `pedido_em_rota`**
- `preferencias_notificacao.TIPOS`: grupo novo `pedido`, rótulo "Em rota", descrição "Um e-mail
  por pedido quando ele sai do galpão para entrega.", `default: False`. O `_garantir_tabela` já cria
  a coluna com ALTER TABLE.
- `controle_notificacoes.TIPOS`: rótulo "Pedido em rota", destino embarcador, canal e-mail, quando
  "timer de 5 min".
- Config: seção `notificacao_em_rota` com os defaults seguros do projeto (sem a seção: ativo e
  redirecionado para o Hugo). A tela Notificações vale por cima, como nos outros tipos.

**Quando manda**
- A cada rodada, monta os pedidos do dia com as funções do portal (`dados_cliente`, respeitando
  `portal_cliente.fonte_nucleo.ativo` para a fonte das rotas e sempre com `status_nucleo=True`),
  com as rotas buscadas uma vez para todos os embarcadores.
- Vale a lista **final** que o portal mostra, não a linha crua de `linhas_das_rotas`: depois de
  `unir_tentativas` e de `cancelados_na_stokki` (`_montar_dia` faz as duas coisas). Pedido
  cancelado na Stokki que ainda está numa rota iniciada aparece "Cancelado" no portal e não pode
  receber "saiu para entrega"; serviço duplicado de pedido já entregue também não.
- Candidato: pedido cuja situação final é `em_rota` ou `proxima_entrega`, de rota do dia, com
  código no padrão `PS-N` ou `PS-N-RN` (mesmo padrão do "Entregue"; a linha traz `#PS-N`, tirar o
  `#` antes de comparar). A chave do estado é o `service_id` da tentativa atual: reentrega é
  serviço novo e avisa de novo.
- Hora da saída: hoje `rota_iniciada_em` da linha vem só do `started_at` da Vuupt e fica vazia
  quando quem sabe da saída é o núcleo (justamente quando o e-mail dispara). `_execucao_no_nucleo`
  passa a devolver a hora de `nucleo_rotas.iniciada_em` e a linha usa essa hora quando a da Vuupt
  faltar. Sem hora nenhuma, o e-mail sai sem o trecho "às HH:MM".
- Pedido que já está `entregue` ou `insucesso` quando a rotina o vê pela primeira vez não recebe
  "saiu para entrega": fica registrado como ignorado ("já concluído"). O e-mail de entregue cobre.
- Um e-mail por serviço, para sempre: tabela de estado própria com `service_id` como chave
  (nome sugerido `notificacoes_em_rota`), no mesmo desenho de `notificacoes_entrega`
  (estado, motivo, destinatários, tentativas, datas). Reservar o estado antes de enviar.
- Cliente com a chave desligada, tipo DESLIGADO/geral desligado na tela, ou sem e-mail: registra
  o serviço como ignorado/sem destinatário. **Ligar vale dali para frente**: ativar a chave às 10h
  não dispara e-mails dos pedidos que saíram às 06h.
- Piloto: manda só para o piloto, com a faixa "iria para X", e o estado fica final (o cliente não
  recebe depois), como no "Entregue".
- Falha de SMTP: tenta de novo nas rodadas seguintes, até 3 vezes, como no "Entregue".
- Teto de 60 envios por rodada; o resto entra na próxima.

**Conteúdo**
- Assunto: `Freshlog | Pedido PS-N saiu para entrega (NF X)`; sem NF conhecida, sem o parêntese.
- Selo "EM ROTA" e título "Pedido PS-N saiu para entrega".
- Abertura: "Olá! O pedido **PS-N** saiu do nosso galpão hoje, às HH:MM."
- Ficha (rótulo à esquerda, valor à direita): Nota fiscal; Destinatário (nome e, embaixo, o
  endereço); Motorista ("Nome · Placa XXX", só o que houver); Na rota ("Parada N de M").
- Fecho: "Acompanhe ao vivo no portal do cliente." com link, e a assinatura padrão.
- `Reply-To: entregas@freshlogbr.com`, como no "Entregue".
- Layout de `email_utils.envelope_html`, com as mesmas peças do e-mail de entregue (selo, ficha).

**Agenda**
- Units novas `infra/stokki-notificar-em-rota.service` e `.timer`: a cada 5 minutos, das 05h às 21h
  (na semana de 07 a 14/12, 59 de 99 rotas saíram antes das 08h e houve saídas às 18h e 20h).
- Sem e-mail interno de resumo a cada rodada (só log), para não gerar 190 e-mails por dia.
- Tela Notificações: `DISPARAVEIS["pedido_em_rota"]` só com o alvo "teste", e nota em
  `SO_PELO_TIMER`.

## Parte 3: canhoto em validação e o segundo e-mail

Tudo desta parte fica atrás de uma chave nova no catálogo de Liberações (`chaves_sistema.py`),
**desligada por padrão**. Nome sugerido `notificacao_entregas.validacao_canhoto.ativo`, rótulo
"Canhoto reprovado espera a validação antes de ir ao cliente". Motivo: o "Entregue" está no ar para
42 clientes e há 51 canhotos parados sem revisão; ligar isto sem a equipe revisando a fila todo dia
deixaria cliente sem canhoto. Com a chave desligada, o e-mail de entregue fica exatamente como hoje.

**Situação do canhoto de um pedido** (função pura nova, lendo só o banco)

Para o serviço entregue, acha a parada do núcleo (`nucleo_paradas.service_id`) e os comprovantes
`tipo = 'CANHOTO'` dela em `nucleo_comprovantes`. Um pedido pode ter mais de um (um por NF).
A primeira linha que casar vale.

| # | Situação | Regra | E-mail de entregue | Pendência |
|---|---|---|---|---|
| 1 | `MANUAL` | Existe canhoto manual do pedido (`canhotos_manuais`) | Anexa o PDF manual | Não |
| 2 | `EM_VALIDACAO` | Algum comprovante da parada está `REPROVADO` (por IA ou por humano) | Sem anexo, texto "em validação" | Sim |
| 3 | `EM_VALIDACAO` | Algum comprovante da parada é de **baixa em grupo** (`dados_json.grupo`) e ainda está sem resultado | Sem anexo, texto "em validação" | Sim |
| 4 | `OK` | Há comprovante na parada e nenhum caiu nas linhas 2 e 3; ou não há comprovante no núcleo mas há foto no checklist da Vuupt (Lalamove, terceiros) | Anexa o comprovante, como hoje | Não |
| 5 | `SEM_FOTO` | Nenhuma foto em lugar nenhum, depois da espera de 30 min que já existe | Sem anexo, texto "ainda não disponível" | Sim |

- Linha 3: a baixa em grupo (uma foto para 30 a 40 notas) nasce sem resultado e "sempre vai pra
  conferência humana" (decisão do Hugo de 26/11, `nucleo/operacao.registrar_comprovante_lote`).
  Aprovar na página Canhotos, aba "Sem conferência", libera. Foram 27 canhotos assim na semana de
  07 a 14/12. **Confirmado pelo Hugo em 14/12**: a baixa em grupo segura o canhoto até aprovarem.
- Demais comprovantes sem conferência (`resultado_validacao` NULL fora de grupo, ou
  `NAO_VERIFICADO`) não seguram o anexo (decisão minha): senão, com a conferência automática fora
  do ar, nenhum canhoto sairia.
- `REPROVADO` por IA e por humano dão o mesmo e-mail ao cliente. A diferença é interna: o
  reprovado por humano espera a foto certa em Canhotos pendentes.
- Linha 1 muda o primeiro e-mail também: hoje ele nunca anexa o canhoto manual
  (`notificar_entrega_concluida.canhoto_pdf`). Com a chave ligada, havendo canhoto manual, é ele
  que vai anexado.
- Situação `OK` mas o PDF não saiu (download falhou): trata como linha 5, com pendência; a rodada
  seguinte tenta de novo e manda o segundo e-mail quando conseguir.
- Situação `OK` mas o PDF passa de 15 MB: fica como hoje (sem anexo, texto apontando para o
  portal) e **sem** pendência, porque uma nova tentativa daria no mesmo.
- Assinatura na tela (`tipo = 'ASSINATURA'`): não há nenhuma em produção; não entra na regra.
- Retirada e entrega com falha não mudam.

**Textos novos no e-mail de entregue** (`montar_email_entrega.py`), no lugar de "ainda não foi
processado":
- "em validação": "O canhoto desta entrega está **em validação** pela nossa equipe. Assim que for
  validado, enviamos em outro e-mail."
- "ainda não disponível": "O canhoto desta entrega **ainda não está disponível**. Assim que
  estiver, enviamos em outro e-mail."

**Pendência do canhoto**
- Quando o e-mail de entregue sai sem anexo pelas linhas 2, 3 ou 5, o registro do serviço em
  `notificacoes_entrega` guarda que o canhoto ficou pendente (coluna nova; nome a critério de quem
  construir). Os destinatários daquele envio já ficam em `notificacoes_entrega.destinatarios`.
  Atenção: `fingerprint_notificacao_entrega.registrar` reescreve a linha inteira no conflito; a
  coluna nova precisa sobreviver a isso.
- Só nasce pendência em e-mail que foi de verdade ao cliente (ou ao piloto, quando em piloto).
  Os 51 canhotos antigos não têm pendência: o e-mail deles já saiu com o anexo.

**Segundo e-mail: "Canhoto do pedido"**
- A cada rodada do timer do "Entregue", a rotina relê a situação dos serviços com canhoto pendente.
  Virou `MANUAL` ou `OK` → manda o e-mail e fecha a pendência.
- Isso acontece de três jeitos: alguém aprova na página Canhotos tudo que estava reprovado ou sem
  conferência do pedido; alguém sobe o canhoto em Canhotos pendentes; ou a foto que faltava chega
  depois (motorista sem sinal) e passa na conferência.
- Os dados do pedido para montar o e-mail: `vuupt_entregas.buscar_concluidos` só cobre cerca de
  12 horas; pendência mais velha precisa buscar o serviço um a um (`dados_cliente.buscar_servico`).
- Anexo: havendo canhoto manual, é ele (`canhotos_manuais.caminho_canhoto_manual`); senão, o
  comprovante próprio gerado como hoje (`canhoto_pdf`, com o PDF da Vuupt de reserva).
- Assunto: `Freshlog | Canhoto do pedido PS-N (NF X)`. Selo "CANHOTO VALIDADO", título "Canhoto do
  pedido PS-N". Abertura: "Olá! O canhoto da entrega do pedido **PS-N**, concluída em DD/MM às
  HH:MM, foi validado." Bloco: "O **canhoto assinado** segue em anexo neste e-mail (PDF)."
  Mesma ficha do e-mail de entregue.
- Destinatários: os mesmos do e-mail de entregue daquele pedido, desde que a chave
  `entrega_concluida` do cliente e a tela Notificações continuem permitindo na hora do envio.
  Se não permitirem, a pendência fecha sem enviar, com o motivo gravado.
- Pendência com mais de 30 dias fecha sem enviar, com o motivo gravado (decisão minha).
- Um por pedido. Falha de SMTP: mesma regra de novas tentativas.

**Página Canhotos**
- Aprovar e reprovar continuam só gravando a revisão. Nenhum envio dentro do clique.
- Depois de aprovar um comprovante cujo pedido tem pendência aberta, a tela avisa: "O canhoto vai
  para o cliente por e-mail em até 5 minutos." Depois de reprovar: "O cliente não recebe o canhoto
  até alguém subir a foto certa em Canhotos pendentes."

**Página Canhotos pendentes**
- `canhotos_manuais.pendentes` passa a listar também o pedido entregue cujo canhoto foi reprovado
  por uma pessoa (`REPROVADO` com `validado_por = 'HUMANO'`) e que ainda não tem canhoto manual.
  Hoje esse pedido fica de fora por **duas** condições da consulta, e o ramo novo precisa passar
  pelas duas: `NOT EXISTS` comprovante `CANHOTO` na parada, e `ped.qtd_checklists = 0` (a ponte
  copia toda foto para o checklist da Vuupt, sem olhar a validação, e o sincronismo conta).
- A linha mostra o motivo ("Foto reprovada pela equipe em DD/MM"), para diferenciar de quem nunca
  teve foto.
- O upload (`POST /api/canhotos-pendentes`) funciona para esses pedidos como já funciona para os
  outros. Subiu, a rotina manda o segundo e-mail na rodada seguinte.
- Reprovado só pela IA, ainda sem revisão humana, não entra aqui: o lugar dele é a página Canhotos.

## Parte 4: botão Notificações do portal

Em `portal_cliente/templates/_notificacoes.html` (o objeto `GRUPOS`) e `preferencias_notificacao.TIPOS`:

```
ACOMPANHAMENTO DAS ENTREGAS
  [x] Previsão do dia            Toda manhã, a lista das notas previstas para entrega no dia.
  ... (demais como hoje)
POR PEDIDO
  [ ] Em rota                    Um e-mail por pedido quando ele sai do galpão para entrega.
  [x] Entregue, com o canhoto    Um e-mail por pedido na entrega, com o canhoto. Se o canhoto
                                 precisar de validação, ele vai em outro e-mail depois.
AVISOS QUE PEDEM UMA AÇÃO SUA
  ... (como hoje)
```

- Grupo novo `pedido` ("Por pedido"), logo depois de "Acompanhamento das entregas".
- `entrega_concluida` muda de grupo e de rótulo ("Entregue, com o canhoto"); chave interna, coluna
  e valor de cada cliente não mudam. Quem recebe hoje continua recebendo.
- "Em rota" nasce desligada para todos (escolha confirmada pelo Hugo). O Hugo pode ligar por
  cliente em `/equipe`, como nas outras.
- A descrição do "Entregue" fala do segundo e-mail mesmo com a chave do canhoto desligada: nesse
  caso ele simplesmente não acontece.

## Textos que deixam de ser verdade

A descrição das chaves `portal_cliente.status_nucleo.ativo` e `portal_cliente.fonte_nucleo.ativo`
em `chaves_sistema.py`, a docstring de `linhas_das_rotas` em `dados_cliente.py` e o cabeçalho de
`portal_cliente/fonte_nucleo.py` dizem que os e-mails não mudam / continuam pela Vuupt. Passam a
ser falsos: o das 07h usa `status_nucleo=True` e o "Em rota" segue a fonte do portal. Atualizar.

## Respondido pelo código (levantamento de 14/12)

- `linhas_das_rotas` devolve por pedido: `codigo`, `nf`, `destinatario`, `endereco`, `motorista`,
  `placa`, `ordem`, `total_paradas`, `rota`, `rota_iniciada_em`, `sender_id`, `service_id`,
  `situacao`, `situacao_rotulo`.
- `notificar_nfs_em_rota.py` e `resumo_diario_embarcador.py` chamam `linhas_das_rotas` sem
  `status_nucleo`; só o primeiro muda.
- `nucleo_comprovantes` só guarda a foto que foi enviada de fato. As tentativas reprovadas antes
  ficam em `nucleo_validacoes_foto`. Logo, comprovante `REPROVADO` = foto que precisa de olho humano.
- `revisar_comprovante` grava `validado_por = 'HUMANO'` e registra o evento `FOTO_REVISADA`.
- `decidir` de `regras_entrega.py` hoje olha só a foto no checklist da Vuupt
  (`checklist_id_com_foto`); a situação do núcleo é uma camada nova por cima.
- A conferência da foto é síncrona no envio (`nucleo/operacao.py`, registro do comprovante): quando
  o e-mail de entregue decide, o resultado já existe.
- Coluna nova de preferência: rotina que roda antes de o portal criar a coluna não quebra, porque
  coluna ausente cai no padrão do tipo (`preferencias_notificacao.carregar_embarcadores`).
  Mudar a ordem de `TIPOS` é seguro.
- `test_controle_notificacoes.py` conta 18 tipos (vira 19). `test_chaves_sistema.py` conta 38
  chaves, mas o catálogo já tem 39 desde 22bc68b8 (teste quebrado por outra frente); com a chave
  nova vira 40.
- Trocar o rótulo de `nfs_em_rota` e de `entrega_concluida` mexe em textos que aparecem em testes
  (`portal_cliente/test_notificacoes_portal.py`, `test_preferencias_notificacao.py`).

## Limites aceitos

- "Saiu" quer dizer que o carro iniciou a rota, não que a caixa foi conferida dentro dele. Pedido
  esquecido no galpão numa rota que saiu recebe "saiu para entrega", como o portal já mostra
  "Em rota". Resolve-se quando a bipagem do carregamento estiver ligada.
- Rota iniciada fora do nosso app pode levar até 30 minutos para aparecer como saída.
- O "Em rota" pode sair antes das 07h (carro que sai às 05h avisa às 05h) e, portanto, antes do
  e-mail da previsão do dia.
- O botão Canhoto do portal continua mostrando a foto mesmo enquanto ela está "em validação".
  O e-mail e o portal podem discordar nesse intervalo. Fora do escopo; avisado ao Hugo.
- Login de grupo: a preferência vale por CNPJ, como nas outras notificações.

## Deixado para quem for construir

- Nome do módulo da rotina nova e se ela mora em `notificacao_entregas/` ou num pacote próprio.
- Nome da tabela de estado do "Em rota" e da coluna de pendência do canhoto.
- Onde fica a função da situação do canhoto, desde que seja pura e testável sem rede.
- Como a rotina do "Em rota" reaproveita a coleta do portal sem pagar a montagem inteira do dia
  por embarcador (as rotas são buscadas uma vez).
- Textos internos de log e os avisos exatos das telas além dos citados.

## Testes esperados

- 07h: assunto e título novos; selo "Em rota" só para carro que saiu; "Aguardando saída" no resto;
  `proxima_entrega` entra na lista; nada de "Programado".
- Em rota: manda uma vez por serviço; não manda para chave desligada; ligar depois não manda os
  antigos; pedido já entregue na primeira vista é ignorado; piloto manda só ao piloto e fecha;
  reentrega avisa de novo; SMTP falho tenta de novo; teto por rodada.
- Situação do canhoto: as cinco linhas da tabela, pedido com dois canhotos (um aprovado, um
  reprovado), reprovado por humano, canhoto manual vence, baixa em grupo segura, sem conferência
  fora de grupo não segura, download falho vira pendência, PDF grande demais não vira.
- Em rota: pedido cancelado na Stokki em rota iniciada não recebe; hora da saída vem do núcleo
  quando a Vuupt não tem; sem hora, o texto sai sem ela.
- Entregue: chave desligada = e-mail idêntico ao de hoje; chave ligada e `EM_VALIDACAO` = sem anexo,
  texto novo, pendência gravada; `SEM_FOTO` = o outro texto, pendência gravada.
- Segundo e-mail: sai depois do aprovar; sai depois do upload, com o PDF manual; sai quando a foto
  atrasada chega; não sai duas vezes; não sai se o cliente desligou; pendência de 30 dias fecha;
  pendência de mais de 12 horas ainda consegue os dados do pedido.
- Canhotos pendentes: reprovado por humano aparece mesmo com `qtd_checklists > 0`; reprovado só
  por IA não aparece; com canhoto manual some.
- Portal: grupo "Por pedido" com as duas chaves; "Em rota" nasce desligada; valor de
  `entrega_concluida` de quem já tinha não muda.

## Entrega

Ramo próprio. Toca `portal_cliente/` (módulo exposto): review de segurança antes do deploy.
Passa pela bancada de homologação (lá nenhum e-mail sai). Em produção sobe com a chave do canhoto
desligada e o "Em rota" em piloto e desligado para todos os clientes. Ligar é do Hugo, nesta ordem
sugerida: equipe revisando a fila da página Canhotos todo dia → chave do canhoto → "Em rota" no
envio real.

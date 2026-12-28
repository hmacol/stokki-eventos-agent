# Agente de Logística: desenho geral e etapa 1 (Enxergar)

Data: 25/12/2026. Pedido do Hugo nesta data. Ramo `agente-logistica`
(worktree `.claude/worktrees/agente-logistica`, a partir de origin/master
6b8df0e3).

Status: **desenho, nada construído**. Este documento cobre a arquitetura
geral e detalha só a etapa 1. As etapas 2 a 5 ganham cada uma o seu desenho
quando chegar a vez.

Itens marcados **[proposta aceita]** eram perguntas abertas: em 25/12 o Hugo
mandou seguir com as propostas de quem escreveu, sem revisar uma a uma, e
corrige ao ler. Itens marcados **[escolha minha]** foram decididos por quem
escreveu e podem ser derrubados.

## 1. O que é e por quê

O Hugo quer um responsável pela logística com uma meta só: **todo pedido
entregue na data em que deve ser entregue**. Nas palavras dele, o agente:

- acompanha todos os pedidos do galpão e sabe dizer tudo sobre cada um;
- fala com todas as áreas da empresa, direciona e pede urgência;
- identifica clientes mais sensíveis;
- sugere inclusões em rotas e revisa rotas criadas;
- comunica clientes de pendências, redefine datas, confirma endereço;
- confere com o motorista, em tempo real, se a entrega aconteceu e por que
  uma baixa saiu errada, e ajusta;
- aprende com o que consome e propõe melhorias.

Por quê: hoje o sistema avisa o que **já venceu ou travou** (vigia, Torre).
Ninguém mede se o pedido **vai** chegar na data, e quem costura as áreas
para isso acontecer é o Hugo.

## 2. Decisões do Hugo (25/12)

| Assunto | Decisão |
|---|---|
| Fonte de dados | 100% o núcleo (`nucleo_*` em `dados/dados.db`). Stokki só quando o núcleo não tem o dado. Vuupt é espelho e não é consultada. |
| Alterações no sistema | Passam por aprovação de uma pessoa até haver confiança. |
| Autonomia | Caminho B: o agente conversa e cobra sozinho; o que altera pedido ou rota vai para aprovação. Cada tipo de ação ganha autonomia depois de histórico de acertos, e quem libera é o Hugo. |
| Conversa | Toda conversa do agente com embarcadores e motoristas acontece na Central de Atendimento. O WhatsApp só avisa que há algo na Central, para todos (inclusive equipe). |
| Apoio humano | Tudo que o agente não resolver sozinho e precisar de gente, ele pede à Quécia (Logística), como se fosse o próprio Hugo pedindo. Essas conversas são pelo WhatsApp, a princípio. |
| Data devida | Regra da seção 6.1, aprovada. |
| Cliente sensível | Regra da seção 6.4, aprovada. |
| Como construir | Abordagem C da seção 4. |

### Ajuste do Hugo em 26/12: quem fala é o atendimento

Vale por cima das linhas "Autonomia" e "Conversa" da tabela acima e de tudo
neste documento que diga que o agente de logística conversa com alguém de
fora.

- O agente de logística **não conversa com motorista nem com cliente**. Ele
  só **reporta a necessidade** ao assistente de organização e atendimento
  (o que precisa ser perguntado ou avisado, a quem, sobre qual pedido, até
  quando e por quê).
- **Quem conduz toda a comunicação**, com motoristas e com clientes, é o
  atendimento.
- A resposta volta ao agente de logística como fato (data nova, endereço
  confirmado, motivo da baixa), para ele seguir o caso.

Não muda a etapa 1, que não conversa com ninguém. Muda o desenho das etapas
2 e 3. A decidir no desenho da etapa 2:

- como a necessidade chega ao atendimento (fila própria, chamado, demanda) e
  como a resposta volta ligada ao caso;
- se o pedido de apoio à Quécia e os pedidos às áreas internas (galpão,
  expedição) também passam pelo assistente de atendimento ou continuam
  saindo direto do agente de logística;
- qual é exatamente o "assistente de organização e atendimento": o
  assistente do atendimento que já existe (`assistente_atendimento/`, chat
  em `/assistente`) ou um novo.

Leituras de quem escreveu, apresentadas ao Hugo e não contestadas:

- "Central de Atendimento" é a tela `/atendimento` do painel (chamados do
  portal e do app, `portal_chamados`), não a central de WhatsApp da
  Evolution (`atendimento/`, parada desde 01/09).
- Conversar não é alterar o sistema: o agente abre e conduz conversa
  sozinho.
- O destinatário fica de fora: endereço e nova data são tratados com o
  embarcador.

### O que muda em relação à spec de 04/10

`DOC_EXECUCAO_CLAUDE_AGENTE_ANALISTA.md` continua sendo a base (construir em
cima de vigia, Torre e assistentes; escrita só com aprovação; falar só com
embarcador e motorista). Mudam três pontos, que devem ser atualizados naquele
documento quando a etapa correspondente for construída:

1. Lá não havia critério por cliente. Agora existe a marca "cliente
   sensível".
2. Lá as mensagens eram templates fixos e a IA só triava. Agora o agente
   conduz a conversa (detalhe na etapa 2).
3. Lá o aviso de WhatsApp pedia para continuar no Sistema de Atendimento.
   Isso se mantém e passa a valer também para motorista e equipe.

## 3. Metas, não metas e o que seria fracasso

**Metas (projeto inteiro)**

- Cada pedido aberto tem uma data devida que não se mexe sozinha.
- Risco de perder a data aparece antes de a data passar, com o motivo e o
  que falta acontecer.
- O agente age sobre o risco: conversa, cobra, propõe.
- Toda alteração proposta tem evidência, aprovação e registro.
- Cada caso deixa um diário que serve para medir acerto e para aprender.

**Não metas**

- Substituir o vigia, a Torre ou o batimento. O agente lê deles.
- Falar com o destinatário.
- Conversar pelo WhatsApp. Ele é só campainha.
- Mudar código ou regra do sistema sozinho. "Aprender" é usar o diário nas
  decisões e entregar propostas de melhoria ao Hugo.
- Criar ou alterar rota sem clique humano (ADR-0003). Dar autonomia a uma
  ação de rota exige ADR novo.

**Seria fracasso, mesmo funcionando**

- A data devida "andar" e esconder o atraso.
- Virar mais uma fila que ninguém olha.
- Mensagem errada a cliente ou baixa errada por interpretação da IA.
- A conta de "está atrasado" depender de IA.

## 4. Abordagens consideradas

| | Como é | Troca |
|---|---|---|
| A. Regras decidem, IA só redige | Regra fixa calcula data, risco e próximo passo; a IA escreve e lê mensagens. | Previsível e barato, mas toda situação nova exige programar. Não raciocina sobre caso imprevisto. |
| B. IA no comando de tudo | Um agente olha todos os pedidos e decide o que é risco e o que fazer. | Flexível, mas "atrasado ou não" vira interpretação, o custo cresce com o volume e é difícil provar acerto. |
| **C. Regras apuram os fatos, IA cuida dos casos** | Data devida, situação e risco são calculados por regra, sem IA. Pedido em risco abre um caso, e só aí a IA entra, com ferramentas limitadas. | Julgamento onde ele é necessário, meta medida por número testável, custo proporcional aos casos. |

**Escolhida: C**, pelo Hugo, por recomendação de quem escreveu.

## 5. Arquitetura geral

```
núcleo + retrato da Stokki + vigia
        |
   [1] FATOS (regra, sem IA)  -> data devida, situação, risco por pedido
        |
   [2] CASO (pedido em risco)  -> diário: o que viu, o que fez, como terminou
        |
   [3] IA com ferramentas limitadas
        |-- ler ficha / consultar Stokki           (leitura)
        |-- reportar a necessidade ao atendimento  (sozinho; quem fala é o atendimento, ajuste de 26/12)
        '-- PROPOR alteração                       (fila de aprovação)
                    |
              pessoa aprova -> executor chama a ação que já existe
```

Módulo novo `agente_logistica/` na raiz, ao lado do núcleo. Tela no painel.
Nenhum arquivo dele importa cliente da Vuupt (o teste
`nucleo/test_acoplamento_vuupt.py` já cobra isso).

### Etapas

| Etapa | Entrega | Usa IA | Escreve fora das próprias tabelas |
|---|---|---|---|
| 1. Enxergar | Data devida, risco, ficha do pedido, cliente sensível, pergunta ao agente | só na pergunta (leitura) | não |
| 2. Conversar | Casos, diário e **reporte das necessidades ao assistente de atendimento**, que conduz a conversa com motorista e cliente (ajuste de 26/12, seção 2); pedido de apoio à Quécia | sim | necessidades entregues ao atendimento |
| 3. Conferir entrega | Confronta baixa com canhoto, localização e o que o motorista diz; propõe correção | sim | via aprovação |
| 4. Rotas | Sugere encaixe e revisa rota criada | sim | via aprovação |
| 5. Aprender | Placar de acerto por tipo de ação, autonomia liberada pelo Hugo, propostas de melhoria | sim | não |

Cada etapa só é **ligada em produção** com a anterior em uso e aprovada pelo
Hugo. O desenho e a construção da etapa seguinte podem correr em paralelo,
com a chave desligada (ajuste do Hugo em 26/12, seção 6.10).

### O que as etapas 2 a 5 já sabem que vão precisar

Registrado aqui para o desenho de cada uma. Não faz parte da etapa 1.

- **Fila de propostas.** Não existe fila genérica de aprovação. Modelo:
  aprovação como `portal_solicitacoes` + `solicitacoes_execucao` (tipo →
  executor, dependências injetáveis, recusa com motivo), execução como
  `stokki_cancelamentos_fila` (estados, tentativas, órfãos), antes/depois em
  JSON como `alteracoes_entrega_portal`. Transição atômica
  (`UPDATE ... WHERE status='PROPOSTA'` + `rowcount`). Guardar o estado visto
  na proposta e reconferir ao aprovar. O executor chama
  `painel_agentes/acoes_pedidos.py` e registra em `tratativas`. O nome
  "Aprovações" já é da oferta de rota.
- **Conversa com embarcador.** `chamados.criar_chamado` + `mensagem_sistema`
  já permite abrir conversa. Melhor modelo: `notificar_ciencia_dedicado.py`.
  Furos: os avisos de WhatsApp só olham mensagem de origem `equipe`; a IA só
  responde em `COM_ASSISTENTE`; o chamado guarda um pedido só, em texto
  livre; login de grupo econômico não vê chamado aberto no CNPJ de um
  membro.
- **Conversa com motorista.** Ninguém inicia conversa com motorista hoje. A
  tabela aceita. O badge do app não conta mensagem `sistema` e não há push do
  chat.
- **Equipe.** `painel_usuarios` não tem telefone. Chamado não tem equipe de
  destino. Demandas (`demandas.criar_de_sistema`) direciona a uma equipe, mas
  só avisa na tela. "Galpão" não é equipe e expedição não entra em
  `/atendimento`.
- **Apoio humano pela Quécia, no WhatsApp (decisão de 25/12).** É a única
  conversa do agente que acontece no WhatsApp, e sai do número do Hugo (o
  OpenWA já usa o número dele). O que falta existir: ler a resposta dela (o
  sistema hoje só envia; o gateway guarda as mensagens recebidas, mas nada as
  lê), ligar cada resposta ao caso certo e ter teto próprio de envio. A
  definir no desenho da etapa 2: se a conversa é no privado dela com o Hugo
  ou num grupo só para isso; se as mensagens se identificam como do agente;
  se a aprovação de alterações também é dela e por ali; e o que acontece
  fora do horário dela ou quando ela não responde.
- **WhatsApp.** Ponto único de envio: `notificar_whatsapp.despachar`, com
  teto por origem. Sai pelo número do Hugo no OpenWA. Resposta no WhatsApp
  não entra no chamado.
- **IA com ferramentas.** Não há uso de ferramentas (tool use) no repo. A
  etapa 1 introduz, só com leitura.

## 6. Etapa 1: Enxergar

### 6.1 Data devida

Uma data por pedido-base (código sem `-R`/`-C`, por
`nucleo/normalizacao.normalizar_codigo`).

**Regra aprovada**

1. Há data agendada pelo cliente: é ela.
2. Não há: é o próximo dia de rota da região depois da entrada, respeitando
   o corte, os dias em que o cliente recebe e os feriados.
3. Teto de 3 dias úteis da entrada na Grande SP.
4. Fora de SP: entrega à transportadora no dia fixo da região. Depois disso o
   pedido sai da conta do agente.

**Como aplicar com o que existe**

- **Data do cliente** = `agendamentos_pedido` com status RESPONDIDO
  (`data_agendada`, em DD/MM/AAAA), ou `nucleo_pedidos.agendamento_inicio`
  cuja data **não** tem linha em `agendamentos_origem`. Data com origem
  DIA_FIXO, AUTOMATICO ou EQUIPE não é do cliente.
- **Sem data do cliente, a fonte preferida é a primeira data que o sistema
  gravou para o pedido**: a linha mais antiga (`gravado_em`) de
  `agendamentos_origem` com origem AUTOMATICO ou DIA_FIXO para o código
  base. Ela foi calculada pelo pipeline na entrada, com a hora real de
  lançamento na Stokki, o corte daquele momento, a data de saída informada
  pelo embarcador (`expedition_date`, que vale como data mínima), a região e
  os dias do cliente. As linhas dessa tabela nunca são apagadas, então a
  primeira não "anda". **[escolha minha]**
- **Só quando não há essa linha** a data é recalculada, como descrito abaixo.
  Nesse caso a **entrada** é o registro mais antigo entre
  `COALESCE(criado_em_provedor, criado_em)` do pedido original e
  `vigia_stokki_abertos.primeira_vez_em`, e a data de saída do embarcador
  não é conhecida. O registro guarda qual das duas fontes foi usada.
- **Corte** = o valor gravado em `corte_roteirizacao_config`
  (`regras/corte_roteirizacao.obter_corte`), nunca um número fixo no código.
- **Recálculo (sem linha gravada)**: partir de
  `regras/agendamento_automatico.data_automatica(entrada, corte=...)`, ajustar
  pela região e pelos dias do cliente
  (`regioes_dia_fixo.regra_dia_fixo_do_servico`, `proxima_data_valida`,
  `complexidade_entrega.dias_efetivos` e `proximo_dia_atendido`,
  `regras/feriados`). A linha do núcleo vira o formato esperado por
  `pool.pedido_para_servico`.
- **Regiões com dia fixo** (Campinas, Baixada, Vale, Sorocaba, Piracicaba,
  Barueri, ABCD): a data devida é o próximo dia de visita válido. O teto de
  3 dias úteis vale só onde não há dia fixo. **[escolha minha]**, coerente
  com o item 2 da regra.
- **Grande SP sem dia fixo [proposta aceita]**: a data devida é o **3º dia
  útil depois da entrada** (`regras/feriados.somar_dias_uteis(entrada, 3)`),
  que é o prazo que a operação já usa. Se a primeira data gravada pelo
  sistema for posterior (data de saída do embarcador ou dias do cliente),
  vale essa, a maior das duas. O próximo dia de rota (D+1 até o corte, D+2
  depois) aparece na tela e na ficha como "planejado para" e não é a data
  devida. Motivo: a rota fraca segura pedido de propósito dentro dos 3 dias
  úteis (`roteirizacao/rotas_fracas.py`, `pedidos_segurados`); com a data
  devida em D+1/D+2, todo pedido segurado viraria ATRASADO.
- **Dias do cliente ou da região além do teto**: vale a data calculada e
  fica registrado que o teto não coube. **[escolha minha]**
- **Redespacho**: o endereço no núcleo já é o galpão da transportadora, e
  `ENDERECOS_DIA_FIXO` tem prioridade sobre a cidade. A mesma conta serve. O
  tipo é reconhecido por
  `regras/transportadoras.CatalogoTransportadoras.resolver_por_endereco`.
- **Sem data devida** (aparecem na lista com o motivo e a idade, fora da
  conta de risco): retirada no galpão; cliente AGENDA que ainda não informou
  data; área não atendida (`pedidos_area_notificada`); pedido aguardando
  definição de transportadora, que só existe no retrato da Stokki e não tem
  endereço no núcleo; dedicado sem data marcada. O vigia continua cobrando
  esses pedidos pelos prazos dele. **[escolha minha]**

Já existem dois `calcular_data_entrega` com regras diferentes
(`pipeline.py`, `sincronizar_pedidos_wms.py`). Não criar um terceiro solto:
a função nova compõe as regras puras de `regras/` e `roteirizacao/`.
`pipeline.ajustar_dia_fixo_e_dias_do_cliente` é a composição certa, mas mora
no `pipeline.py`; como reaproveitar fica com quem construir.

**A data não anda**

`datas_automaticas.andar_datas_automaticas` empurra a data de quem não saiu,
e o espelho da Vuupt sobrescreve `agendamento_inicio`. Por isso a data devida
é **gravada na primeira vez que o pedido é visto** e guardada em tabela
própria, com dois campos:

- `data_original`: nunca muda.
- `data_vigente`: começa igual à original e só muda por um motivo
  registrado.

Motivos que mudam a `data_vigente`:

| Motivo | Muda? |
|---|---|
| O cliente informa ou troca a data (agendamento RESPONDIDO, data sem origem) | Sim |
| O sistema empurra a data automática | Não |
| A equipe corrige a data devida na tela (6.5), com motivo | Sim |
| A equipe reagenda no Planejamento (origem EQUIPE) | Não muda; é plano da operação. Se foi a pedido do cliente, a equipe corrige a data devida na tela |
| Insucesso e reentrega (-R) | A original segue valendo para o indicador; a vigente passa ao próximo dia de rota da região depois do insucesso |
| Pedido "Em espera" na Stokki por pendência do embarcador (falta de NF/XML) | A vigente passa ao próximo dia de rota depois da liberação |
| Cliente pausa o pedido e depois retoma | SEM_DATA enquanto pausado; na retomada, a vigente passa ao próximo dia de rota |
| Cliente troca o endereço pelo portal | A vigente é recalculada pela região nova, a partir do dia da troca |

As cinco últimas linhas são **[proposta aceita]**. Princípio: a data vigente
só muda quando a causa é do cliente ou quando a equipe corrige com motivo.
"Próximo dia de rota" aqui é a conta do recálculo acima (corte, região, dias
do cliente, feriados), a partir do momento do evento.

Toda mudança vai para um histórico (de, para, motivo, quem, quando). Cada
mudança guarda também de quem foi a causa (cliente, operação, destinatário),
para o indicador separar atraso da operação de atraso causado pelo cliente.

Limite conhecido: data editada direto na Vuupt chega ao núcleo sem linha de
origem e é lida como data do cliente. Aceito na etapa 1. **[escolha minha]**

Na primeira execução, os pedidos já abertos recebem data calculada pela
entrada registrada e ficam marcados como retroativos.

### 6.2 Situação em relação à data

Calculada por regra pura (sem banco, sem rede), testada por tabela de casos.

| Situação | Quando |
|---|---|
| NO_PRAZO | Nenhum marco perdido. |
| EM_RISCO | Algum marco abaixo foi perdido, ou o vigia marcou o pedido como vencido. |
| ATRASADO | A data vigente passou sem entrega, ou o pedido está planejado para depois dela. |
| SEM_DATA | Casos sem data devida (6.1). |
| ENTREGUE_NA_DATA / ENTREGUE_ATRASADO | Fechamento, para o indicador. Entrega = parada ENTREGUE no núcleo (`nucleo_paradas.completed_at`). |

**Marcos para um pedido com data vigente D** **[proposta aceita]** (o das
05h30 é o que o vigia já usa; os demais horários são de quem escreveu)

| # | O que precisa ter acontecido | Até quando | De onde se lê |
|---|---|---|---|
| 1 | Pedido não está "Em espera" na Stokki | 16h do dia útil anterior a D | `vigia_stokki_abertos.status_stokki` (retrato) |
| 2 | Pedido está em rascunho ou rota com data até D | 22h30 da véspera de D | `rascunhos_rota`/`rascunhos_parada`, `nucleo_rotas`/`nucleo_paradas` |
| 3 | Rota enviada e com motorista | 05h30 de D | `nucleo_rotas` |
| 4 | Rota iniciada | 10h de D | `nucleo_rotas.iniciada_em` |
| 5 | Sem insucesso na parada | durante D | `nucleo_paradas.situacao` |
| 6 | Entregue | fim de D | `nucleo_paradas` |

- Pedido em rascunho ou rota com data **depois** de D vira ATRASADO na hora
  (atraso planejado), sem esperar D.
- Estado do vigia vencido leva a EM_RISCO com o motivo do vigia.
- "Em separação" e "Em conferência" na Stokki aparecem como informação, não
  como risco, antes do marco 1.
- O marco 1 reusa `nucleo/prontidao_stokki.py`, inclusive a exceção dos
  embarcadores em que "Em espera" não barra.
- "Ausente do retrato" **não** conta como pronto aqui: fica "situação na
  Stokki desconhecida", com a idade do retrato.
- Cada linha diz o motivo em palavras ("sem rota para amanhã", "em espera na
  Stokki desde 14h") e o que falta acontecer até quando.

**Ordem da lista**: ATRASADO, depois EM_RISCO, pela data vigente mais
próxima. Dentro de cada nível, cliente sensível primeiro.

### 6.3 Ficha do pedido

Uma função única, `agente_logistica/ficha.py`, monta tudo sobre um pedido.
Ela alimenta a tela e, depois, é a ferramenta "ler ficha" da IA.

Estende `/consulta/pedido/<codigo>` (não cria uma segunda ficha). Hoje
`nucleo/consulta.detalhar_pedido` traz pedido, paradas, eventos e fotos.
Passa a trazer também:

| Bloco | Fonte |
|---|---|
| Data devida, como foi calculada, histórico de mudanças | tabelas novas |
| Situação, marco perdido, o que falta | tabelas novas |
| Situação na Stokki e idade do retrato | `vigia_stokki_abertos`, `galpao_pedidos` |
| Estado e prazo do vigia, decisão | `vigia_pedidos`, `vigia_decisoes` |
| Pedido de data ao cliente, origem da data | `agendamentos_pedido`, `agendamentos_origem` |
| Rascunho de rota | `rascunhos_rota`, `rascunhos_parada` |
| Todas as tentativas (original e -R) | como `nucleo/tabela_pedidos.tentativas` |
| Chamados | `portal_chamados.pedido_ref` (texto livre; casa pelo código normalizado, melhor esforço) |
| Tratativas | `tratativas_pedido` |
| Canhoto subido pelo painel | `canhotos_manuais` |
| Dedicado, segurado, área não atendida | `pedidos_dedicados`, `pedidos_segurados`, `pedidos_area_notificada` |
| Transportadora | `batimento_pedidos`, `expedicao_coletas_fila` |
| Cliente sensível | tabela nova |

Consulta ao vivo na Stokki fica fora da ficha. Entra na etapa 2 como
ferramenta do agente, pelas funções de `stokki/` e respeitando a sessão
compartilhada.

### 6.4 Cliente sensível

**Regra aprovada**

- Marca manual por embarcador ou por destinatário, com motivo.
- Sinais automáticos só **sugerem** a marca: segunda tentativa de entrega,
  chamado aberto sobre o pedido, entrega com janela de horário.
- Pedido de cliente sensível sobe na lista.

**Como**

- Tabela própria (não coluna em `interno`, que não tem dono de esquema, nem
  a planilha BD_CLIENTES). Chave: tipo (EMBARCADOR ou DESTINATARIO) +
  documento só com dígitos. Campos: nome, motivo, ativo, quem e quando.
  Desmarcar guarda quem e quando.
- Comparação de documento tolerante a zero à esquerda perdido e a CNPJ de
  13 dígitos (ver `_formas_documento`).
- Sugestões em tabela própria, uma por cliente e por sinal, com estado
  PENDENTE, ACEITA ou DISPENSADA. Dispensada não volta.
- Quem cada sinal sugere **[escolha minha]**: segunda tentativa sugere o
  destinatário; chamado aberto sobre o pedido sugere o embarcador; janela de
  horário sugere o destinatário.
- "Janela de horário" aqui é só a hora marcada pelo cliente num agendamento,
  não o horário de funcionamento do cadastro (`horario_inicio/fim`, que
  quase todo cliente tem e encheria a fila de sugestões). **[escolha minha]**
- Quem marca: total, operador, logistica, atendimento.

### 6.5 Tela

Tela nova **"Entregas na data"**, no mesmo grupo do menu do Vigia. Módulo
separado com `registrar(app, ...)`, como `painel_agentes/cadastro_produtos.py`.

```
Entregas na data                       apurado 14:27 · retrato Stokki 14:20
[ Atrasados 4 ]  [ Em risco 11 ]  [ No prazo 212 ]  [ Sem data 9 ]
Últimos 7 dias: 93% na data original · 96% na data vigente

Filtro: embarcador | região | data devida | só sensíveis        [buscar]

 Situação   Pedido     Cliente             Devida   Motivo                        Falta
 ATRASADO   PS-41822 ★ Mercado X (Emb. A)  24/12    insucesso ontem, sem reentrega entrar em rota de 26/12
 EM RISCO   PS-41901   Rest. Y (Emb. B)    26/12    em espera na Stokki desde 11h  liberar até 16h de hoje
 EM RISCO   PS-41877 ★ Atacado Z (Emb. A)  26/12    sem rota para amanhã           entrar em rascunho até 22h30
 ...
 ★ = cliente sensível            [ficha]  [ver no Vigia]

Abas: Pedidos | Clientes sensíveis (marcados + sugestões) | Perguntar ao agente
```

- Vê: total, operador, logistica, atendimento, leitura.
- Sem botão de ação sobre o pedido nesta etapa, com uma exceção: **Corrigir
  data devida**, na ficha. Pede a data nova e o motivo, muda só a vigente e
  fica no histórico como correção manual. Pode usar: total, operador,
  logistica. É também como se mede "data contestada" no portão da 6.10.
  **[escolha minha]**
- A linha leva à ficha e ao Vigia, onde as demais ações já existem.
- **Indicador "% na data"**: base = pedidos com data devida nos últimos 7
  dias corridos, até ontem. Conta pelo pedido-base (a reentrega não é um
  pedido novo). Não entregue conta como falha. Ficam fora: cancelados, sem
  data e os retroativos da primeira carga. **[escolha minha]**
- Contador no menu: quantidade = atrasados + em risco; críticos = atrasados
  + sensíveis em risco.
- Segue o checklist de tela nova (`TELAS` em `acesso_telas.py`, `AREAS_MENU`,
  `ORGANIZACAO`, contador, tour, MAPA).

**Relação com as telas atuais**: o Vigia responde "o que está parado e quem
age". Esta responde "vai chegar na data?". A Torre não muda nesta etapa.

### 6.6 Perguntar ao agente

Caixa de pergunta em linguagem natural, só para a equipe interna. É o
primeiro uso de IA com ferramentas no sistema, e só com leitura.

- Ferramentas: ler a ficha de um pedido; listar pedidos por situação,
  embarcador, região ou data; buscar pedido por nome de cliente ou NF.
- A IA responde com o que as ferramentas devolveram e cita os pedidos. Não
  tem ferramenta de escrita nem de envio.
- Cada pergunta, as ferramentas chamadas e a resposta ficam gravadas (hoje
  não há registro do que os assistentes respondem).
- Chave própria no catálogo (`chaves_sistema.py`), nascendo desligada.
- Modelo configurável. Modelo, versão do SDK e formato das ferramentas são
  definidos no plano, consultando a referência atual da API.

É a última fatia da etapa 1 e pode ser adiada sem afetar as demais.
**[escolha minha]**

### 6.7 Apuração

- Job `python -m agente_logistica.apurar`, a cada 15 minutos, logo depois do
  vigia (que roda em :10/:25/:40/:55). Só lê e grava no banco; nenhuma
  chamada de rede.
- Parte de `vigia_pedidos` (já resolve reentrega, pedido combinado e pedido
  que só existe no retrato da Stokki) e cruza com o núcleo e os rascunhos.
- Grava a situação atual por pedido e um histórico de transições. O
  histórico é o que permite, depois, medir se o risco foi avisado antes do
  atraso.
- Ao fechar o pedido, grava o desfecho (entregue quando, na data original?
  na vigente?).
- Unit `infra/stokki-agente-apurar.{service,timer}` no padrão de
  `infra/stokki-vigia-pedidos.*`, com nome em
  `notificar_whatsapp.NOMES_DAS_TAREFAS`.
- Chave no catálogo para ligar e desligar a apuração.

### 6.8 Banco

- Tabelas novas criadas pelo próprio módulo (`CREATE TABLE IF NOT EXISTS`),
  conexão por `nucleo.banco.abrir` (30 s). Nenhuma coluna nova em tabela
  existente.
- Commit por pedido, sem transação aberta durante trabalho longo.
- Antes de nomear tabela, conferir na VPS que o nome não existe (o banco
  local está congelado).
- Nomes e colunas ficam com quem construir. O conteúdo mínimo: data devida
  (original, vigente, entrada e sua fonte, regra aplicada em texto, tipo de
  atendimento, retroativa), histórico de datas, situação atual (nível,
  marco, motivo, o que falta, sensível), histórico de situações, desfecho,
  clientes sensíveis, sugestões, perguntas ao agente.

### 6.9 Testes

- Regras de data devida e de situação: testes de tabela, puros, com os
  casos deste documento (corte, feriado, dia fixo, dias do cliente,
  redespacho, data do cliente, data que o sistema empurrou, reentrega).
- Apuração: banco SQLite temporário.
- Tela: testes rodados de dentro de `painel_agentes/`.
- `py -3.11 -m unittest`, com `CHAVES_SISTEMA_IGNORAR_TELA=1` onde as suítes
  antigas pedem.
- Dois testes existentes parecem já estar vermelhos antes desta mudança
  (`test_menu_fixadas`, por 4 itens `cadastro_*`; `test_notificar_whatsapp`,
  por 11 units sem nome). Conferir rodando antes de começar; não consertar
  sem pedido.

### 6.10 Portão para ligar a etapa 2

**[alterado pelo Hugo em 26/12]** O portão vale só para **ligar** a etapa 2
em produção. Ele não segura mais o desenho nem a construção, que começam já,
com a chave desligada, enquanto a apuração da etapa 1 roda (no ar desde
26/12). Motivo dele: esperar 10 dias úteis para começar atrasaria muito o
projeto. E o ajuste de 26/12 (seção 2) baixou o risco: o agente só reporta
para dentro, e um aviso errado para a equipe custa menos do que uma mensagem
errada a um cliente.

Na hora de ligar, o Hugo olha os números dos dias de apuração que tiverem
passado e decide. O que ele olha:

- todo pedido que perdeu a data apareceu antes como EM_RISCO;
- datas devidas contestadas pela equipe em menos de 5% dos pedidos;
- o Hugo diz que confia na lista.

Os 10 dias úteis deixam de ser prazo mínimo e viram referência: com menos
dias, desde que limpos, ele pode ligar. Cuidado ao ler os números: as semanas
de Natal e Ano Novo são atípicas e dizem menos do que uma semana normal.

## 7. Restrições

- Idioma, estilo e convenções do `CLAUDE.md`; `MAPA_DO_SISTEMA.txt`
  atualizado no mesmo commit.
- ADR-0003 (rota só com clique humano), ADR-0004 (envio real nasce
  desligado), ADR-0005 (um SQLite, dono da tabela é quem cria).
- Stokki: só pelas funções de `stokki/`; a sessão é compartilhada e login
  concorrente derruba a outra.
- O núcleo ainda recebe parte dos dados do espelho da Vuupt (o sync
  sobrescreve agendamento e rota). O módulo lê só o núcleo; o que alimenta o
  núcleo está fora deste desenho.
- Commit e deploy só quando o Hugo pedir.

## 8. Fica com quem construir

- Nomes de tabelas, colunas, arquivos e funções.
- Como reaproveitar `ajustar_dia_fixo_e_dias_do_cliente` sem importar o
  `pipeline.py` inteiro.
- Ordem das fatias da etapa 1. Sugestão: data devida → situação e apuração
  → tela → ficha → cliente sensível → perguntar ao agente.
- Layout fino da tela. Pelo costume do projeto, mostrar prévia ao Hugo antes
  de fechar.

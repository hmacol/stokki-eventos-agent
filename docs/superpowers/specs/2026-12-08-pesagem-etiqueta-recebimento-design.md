# Pesagem + etiqueta por unidade no recebimento (design)

Data: 08/12/2026. Autor: Claude, a pedido do Hugo. Estado: **aguardando aprovação**.

## Intenção e por quê

Alguns produtos chegam com peso diferente a cada unidade. No recebimento o operador
precisa pesar cada peça e colar na hora uma etiqueta com aquele peso. Não dá pra
gerar as etiquetas antes (hoje `criar_caixas` imprime antes de conferir), porque o
peso só existe depois de pesar.

O Hugo não disse pra que o peso serve depois da etiqueta. Premissa deste design:
**peso impresso + gravado na caixa**, sem estoque em kg e sem cobrança por peso.

## Metas

- Por unidade: pesar → "Etiquetar" → etiqueta sai **direto na impressora**, sem aba
  nem janela de impressão, e a unidade já conta na conferência.
- A conferência continua **cega** (não mostra a quantidade esperada).
- Funciona **sem balança** (peso digitado) e passa a ler a **Urano** quando ela chegar.
- Nenhuma pesagem se perde se a impressora ou a ponte falharem.

## Não metas / anti-metas

- O peso fica na caixa (`peso_kg`) de um jeito que dê pra **compartilhar com o cliente depois**: o Hugo disse (08/12) que o peso será mostrado ao cliente quando a caixa for bipada na conferência de saída (`wms_separacao.conferir_bipe`). A tela do portal é uma **etapa 3 separada**, ainda por desenhar (ver Em aberto).
- Não mexer na Stokki, nem em estoque em kg, nem em cobrança por peso.
- Não trocar o fluxo de quem não pesa (produto sem a marca "pesar na entrada" segue como hoje).
- Anti-meta: etiqueta impressa sem registro no sistema, ou registro sem etiqueta.

## Restrições

- Operador usa **PC com Windows**. Impressora: **Elgin L42 PRO** (a mesma da etiqueta de caixa 10×5, com a calibração atual).
- A VPS não enxerga a impressora nem a balança: a ponte roda no PC do galpão.
- Reaproveitar: `wms_caixas` (serial/eventos), `wms_conferencia` (rascunho cego), `wms_fila_impressao` (tipo CAIXA), `wms_etiqueta_produto` (arte).
- Trabalho em paralelo com outras sessões: só mexer nos arquivos desta tarefa.

## Abordagens consideradas

**Onde guardar o peso**
- A. Peso vira `qtd_un` (kg). Descartada: mexe no significado do saldo.
- **B. Coluna nova `peso_kg` na caixa. Escolhida (call do Claude).** Ajuste do Hugo em 08/12: a NF vem em **kg**, então a caixa pesada tem `qtd_un = peso_kg` (o saldo e a conferência desses produtos ficam em kg).
- C. Só imprimir o peso, sem gravar. Descartada: etiqueta sem registro.

**Como imprimir direto**
- A. Chrome com `--kiosk-printing`. Descartada: só impressora padrão, não garantido com PDF.
- **B. Ponte local no PC do galpão. Escolhida pelo Hugo.**
- C. Comando direto pela rede à impressora. Descartada: exige modo da impressora que não foi confirmado.

## Design

### Dados
- `wms_caixas.peso_kg REAL NULL` (migração idempotente em `garantir_tabelas`).
- `wms_produtos`: flag `pesar_entrada`, e `peso_min_kg` / `peso_max_kg` (faixa aceita; vazio = sem checagem).

### Servidor (painel_agentes)
Rota nova em `Conferir Recebimento`:
`POST /api/wms/recebimentos/<id>/conferencia/itens/<item>/pesada` com `{peso_kg, uuid}`.
Numa transação: valida (produto pesa, peso > 0, dentro da faixa, recebimento aberto) →
cria 1 caixa com `peso_kg` → enfileira trabalho CAIXA (PENDENTE) → registra a caixa no
rascunho da conferência. Devolve serial, `impressao_id` e o PDF da etiqueta.
Idempotente pelo `uuid` do aparelho (toque duplo não gera 2 caixas).
Cancelar pesada errada: cancelar **só aquela caixa** e tirá-la do rascunho (hoje o
"Recontar" limpa a linha inteira).

### Etiqueta
Mesmo tamanho 10×5 da caixa, com **peso em kg em destaque**, produto, lote/validade e o QR do serial.
Layout fino é do construtor, validado na impressora real.

### Ponte do galpão (programa no PC Windows)
Servidor HTTP só em `127.0.0.1`, em Python, no estilo do `print_agent/`:
- `POST /imprimir` recebe o PDF e imprime **na Elgin L42 PRO** por impressora nomeada (SumatraPDF `-print-to <nome> -silent`, como o `print_agent` já faz).
- `GET /peso` lê a balança serial e devolve `{kg, estavel}`. Entra na etapa 2.
- Aceita só a origem `app.freshhub.com.br` + um token curto configurado na tela; responde ao pré-voo do Chrome para rede privada (`Access-Control-Allow-Private-Network`).
- Configuração (nome da impressora, porta COM, token) em arquivo local; sem segredos no repositório.

### Tela
Em Conferir Recebimento, produto com `pesar_entrada` mostra: campo de peso (lido da
ponte quando houver, **sempre editável à mão**), botão Etiquetar liberado só com peso
estável/válido. Ao tocar: chama a rota, manda o PDF à ponte, e ao receber "ok" chama
`/etiquetar/impresso` (já existe). Ponte fora do ar ou erro de impressão: a caixa e o
trabalho **ficam na fila PENDENTE** e aparece "Reimprimir"; nada se perde.

### Etapas
1. Dado + rota + etiqueta + ponte só com `/imprimir` + tela com peso digitado. Já usável sem balança.
2. Leitura da Urano (`GET /peso`, modo estável), quando a balança e o manual do protocolo chegarem.
3. Portal do cliente: peso total por SKU em cada pedido + download de todos os pedidos (ver Em aberto). Depende só da etapa 1 e da conferência de saída; pode andar em paralelo à 2.

## Em aberto (do construtor ou do Hugo)
- Protocolo de comunicação da Urano (aguarda balança/manual; vale a pergunta ao vendedor sobre RS-232 e estabilidade).
- Etapa 3, decidida pelo Hugo (08/12): o cliente (= o **embarcador**, dono do produto) vê **no portal, por pedido, o peso total por SKU**, e consegue **baixar um arquivo com a informação de todos os pedidos**. Detalhes por conta do construtor, como calls do Claude: só conta caixa já bipada na conferência de saída (antes disso o pedido mostra "aguardando conferência"); só pedidos do embarcador logado; período como filtro do arquivo; formato do arquivo Excel (.xlsx) se a biblioteca já estiver no ambiente do portal, senão CSV com separador `;` e BOM (abre certo no Excel brasileiro); sem peso por peça no portal. Caminho do dado: pedido → itens de separação → caixa (serial) → `peso_kg`. O portal não importa o código do WMS (precedente: `portal_cliente/lotes_cliente.py`), então a leitura entra como módulo pequeno próprio.
- A marca `pesar_entrada` e a faixa de peso ficam em `wms_produtos` (cadastro do WMS). Confirmar na construção que a sincronização com a Stokki não apaga colunas locais (mesmo cuidado de `temperatura`, `temp_min`, `temp_max`).
- Quais produtos recebem a marca `pesar_entrada` e as faixas de peso.
- Se, ao cancelar uma pesada, a etiqueta antiga deve constar como anulada na fila (recomendado: sim).

## Verificação
Testes novos no estilo de `test_wms_conferencia.py` (rota, idempotência, faixa, cancelar uma
caixa, falha de impressão deixa PENDENTE) e um teste manual com a Elgin L42 PRO real.

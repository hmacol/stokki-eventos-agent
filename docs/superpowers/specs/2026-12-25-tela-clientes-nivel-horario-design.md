# Cadastros > Clientes: revisar nível, horário e dias em lote

## Para que serve
Revisar vários clientes (destinatários) de uma vez. Hoje só se corrige um por vez, pelo botão
direito num pedido do Planejamento.

**Não é:** cadastro de cliente (não cria, não apaga, não edita nome ou endereço), nem troca da
planilha BD_CLIENTES.

## Caminhos considerados
- **A. Tela própria em formato de planilha (escolhida pelo Hugo):** edição na linha e em lote.
- B. Modelo das outras telas de Cadastros (`cadastros_tabelas.py`): rápido, mas um cliente por vez.
- C. Excel baixa e sobe: bom para volume grande, mas arquivo antigo desfaz correção recente.

## A tela
- **Linhas:** todo destinatário da tabela `clientes`, dos pedidos do núcleo e dos ajustes já
  gravados, unidos pelo CNPJ/CPF só com dígitos.
- **Colunas:** marcar, nome, CNPJ/CPF, nível, horário (das/até), dias, total de pedidos.
- **Ordem:** mais pedidos primeiro. A tela mostra 100 por vez.
- **Filtros:** busca por nome ou documento, nível, "sem classificação" (não está nos ajustes nem
  na planilha) e "com pedido em aberto".
- **Edição:** na própria linha, ou marcar várias e aplicar nível, horário ou dias. "Marcar todas"
  marca só as linhas que estão à vista.
- **Salvar:** um botão, com o número de alterações. Sair com alteração pendente avisa.

## O que acontece ao salvar
- Grava em `ajustes_complexidade_cliente`, a mesma tabela do botão direito. Planejamento, rodadas
  e portal passam a usar o valor sem outra mudança.
- Só vão as linhas alteradas, e nelas só os campos alterados. O restante é completado no servidor
  com o valor atual, para uma página aberta há tempo não desfazer correção feita em outro lugar.
- Cliente sem ajuste anterior: ao salvar qualquer campo, os três ficam fixados e a planilha deixa
  de valer para ele (é como o botão direito já funciona).
- Rascunhos de rota abertos com pedido do cliente têm nível e horário atualizados.
- Se algum cliente passou a receber em menos dias, a tela pede confirmação antes, porque os pedidos
  dele em dia fechado saem das rotas (mesma regra de hoje). Falha numa realocação não desfaz o
  cadastro e aparece na tela com o nome do cliente.
- Cada alteração fica no histórico (`cadastros_historico`): quem, quando, de quanto para quanto.

## Acesso
Os mesmos níveis do botão direito: total, operador e logística. Entra em `acesso_telas.TELAS` e no
menu, área Cadastros. Endereço: `/cadastros/clientes`.

## Fora desta versão
Importar/exportar Excel, desfazer em lote, mudar o menu do Planejamento.

## Construção
Partir de `origin/master` em worktree próprio (o ramo local está atrás da produção). Testes da
montagem da lista e do salvar. Conferir a tela no navegador em porta de teste, sem gravar em
produção.

# Cidades atendidas em cadastro

**Intencao (Hugo, 30/12):** ter no cadastro a lista geral das cidades atendidas, para o sistema considerar
ao aceitar ou barrar um pedido.

## Abordagens
1. **A lista vale no lugar do raio de 35 km (escolhida).** Permite incluir e retirar cidades. Custo: cidade
   escrita errada no endereco passa a ser barrada.
2. Raio mantido, lista so acrescenta excecoes. Mais tolerante, mas nao deixa retirar cidade dentro do raio.

## Desenho
- Tabela `cidades_atendidas` (cidade, uf, ativa, observacoes), tela Cadastros > Cidades atendidas (nivel total).
- `classificar_pedido` consulta a lista; sem lista ou sem cidade no endereco, vale a regra antiga.
- Carga inicial no 1o acesso a tela: Grande SP ate 35 km + cidades de dia fixo.
- Dias fixos continuam no codigo. Fora do escopo: filtro por distancia do Planejamento, km cobrado, /cliente/regioes.

# Cadastros por tela (lote 1) - desenho

Data: 19/12/2026. Pedido do Hugo: "tudo o que for cadastrado direto na base quero incluir em Cadastros na tela do sistema e controlar por la". Decisoes dele: uma tela por cadastro; ir em lotes, comecando pelos pequenos.

## Intencao
Parar de inserir/alterar linhas por SQL ou script. Cada cadastro passa a ter sua tela no painel, em um grupo novo "Cadastros" do menu lateral.

## Objetivos
- Listar, buscar, incluir, editar e excluir (ou inativar) cada cadastro pela tela.
- Cada alteracao registra quem mudou e quando.
- Nivel de acesso `total` (mesma regra de /classificacoes-pedidos-parados).

## Nao objetivos
- Nao muda regra de nenhum script que le essas tabelas.
- Nao mexe em tabela que ja tem tela (embarcadores, motoristas, veiculos, classificacoes de pedidos parados, usuarios, produtos/areas do WMS, equipes de demandas).
- Lotes 2 e 3 (medios e grandes) ficam para depois; `clientes` (5.378 linhas) e caso a parte.

## Lote 1 (11 telas)
Tabelas da producao, esquema lido na VPS em 19/12:

| Tela | Tabela | Chave | Campos editaveis |
|---|---|---|---|
| Clientes bloqueados | clientes_bloqueados | valor | tipo (CLIENTE/TRANSPORTADORA), motivo |
| UFs nao atendidas | ufs_nao_atendidos | uf | motivo |
| Motivos de ocorrencia | motivos_ocorrencia | id | motivo_texto, categoria, requer_liberacao_embarcador, acao_padrao, observacoes (vuupt_failed_reason_id so leitura) |
| Parametros da roteirizacao | roteirizacao_config | chave | valor, descricao (chave so leitura: nao se cria chave que nenhum codigo le) |
| Corte da roteirizacao | corte_roteirizacao_config | chave | valor (chave so leitura) |
| Modelos de checklist | checklist_modelo | id | fluxo, chave, rotulo, tipo_campo, obrigatorio, opcoes (JSON), aviso, ordem, ativo |
| Padroes de NF provisoria | padroes_nf_provisoria | id | padrao, tipo_match, ativo, descricao |
| Remetentes ignorados | remetentes_ignorados | id | tipo, padrao, match, ativo, motivo |
| Embarcadores com excecao | embarcadores_excecao_aberto | cnpj_embarcador | nome, observacoes |
| Tarifas de motorista | tarifas_motorista | tipo_veiculo | nome, valor_base, km_franquia, valor_km_adicional, ativo, vigencia_inicio, observacoes |
| Classificacoes de pedidos (legado) | classificacoes_pedidos | codigo | label, descricao, cor, ativo, ordem |

Fora do lote: `emails_processados_caixas` (e um registro de e-mails ja lidos, nao um cadastro).

## Abordagens consideradas
1. **Uma rota por tela dentro de painel_agentes.py**, como as telas de hoje. Descartada: o arquivo ja tem mudancas nao commitadas de outras sessoes e ficaria com 11 x 3 rotas a mais.
2. **Tela unica generica** guiada por configuracao. Descartada pelo Hugo (quer uma tela por cadastro).
3. **Modulo novo `painel_agentes/cadastros_tabelas.py`** com uma funcao-base (listar/salvar/excluir + historico) e uma definicao curta por tabela (campos, validacoes), registrado em `painel_agentes.py` com uma unica linha; uma URL, um item de menu e um modelo de pagina compartilhado por tela. **Escolhida**: cada cadastro tem sua tela e seu endereco, mas o codigo repetido existe uma vez so e o toque nos arquivos compartilhados fica minimo.

## Decisoes de implementacao (minhas, para o Hugo corrigir)
- URLs `/cadastros/<nome>`, APIs em `/api/cadastros/<nome>`; entram em `acesso_telas.py` como grupo "Cadastros", nivel total.
- Historico em tabela nova `cadastros_historico` (tabela, chave, usuario, antes, depois, quando).
- Excluir e permitido onde a tabela nao tem coluna `ativo`; onde tem, a tela inativa. Cadastro em uso por outra tabela mostra o aviso antes de excluir.
- Validacoes seguem os CHECK das tabelas (ex.: categoria, acao_padrao, tipo).
- Trabalhar em worktree proprio, porque o working tree principal tem 80 arquivos alterados por outras sessoes; sem commit ate o Hugo pedir.
- Teste: `painel_agentes/test_cadastros_tabelas.py` (banco temporario), mais prova no painel local em outra porta (8099).

## Revisao 20/12 (levantamento de quem le cada tabela)
Ao montar o plano, busquei no codigo (este repo e `agente_importacao_stokki`) quem le cada tabela do lote. Sete delas **nao tem nenhum leitor**, entao uma tela nao controlaria nada:
- `clientes_bloqueados`, `ufs_nao_atendidos`, `padroes_nf_provisoria`, `remetentes_ignorados`, `embarcadores_excecao_aberto`: nenhuma referencia em codigo ou docs.
- `classificacoes_pedidos`: so aparece no mapa; o cadastro vivo e `pedidos_parados_classificacoes` (ja tem tela).
- `roteirizacao_config`: so citada em comentarios; os parametros reais (franquia, valor base, limites) estao no codigo.

Lote 1 construido agora = 4 tabelas com leitor: `motivos_ocorrencia`, `corte_roteirizacao_config`, `checklist_modelo`, `tarifas_motorista`. O motor aceita uma tabela nova com uma definicao so; as sete ficam aguardando decisao do Hugo (pode haver leitor fora destes repos, por exemplo codigo solto na VPS).

## A verificar na construcao
- Se `classificacoes_pedidos` ainda e lida por algum codigo ou ficou so de legado (se for morta, sai do lote).
- Quem le `roteirizacao_config` e `corte_roteirizacao_config` e se algum cache precisa ser invalidado depois da edicao.
- Em producao, o painel roda como www-data: o historico precisa ser criado pelo mesmo caminho das outras tabelas do painel.

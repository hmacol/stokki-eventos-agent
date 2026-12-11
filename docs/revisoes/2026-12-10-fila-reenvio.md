# Revisão de segurança — fila de Reenvio da /pedidos (commit 24e723a9 / 5a3caa2d)

Data: 10/12/2026. Escopo: `painel_agentes/acoes_pedidos.py`, `painel_agentes/painel_agentes.py`,
`portal_cliente/enviar_stokki.py`, `stokki/fila_reenvio.py` (novo). Estratégia: FOCADA, só o diff do commit.
Risco: MÉDIO (estado novo em banco, trava da sessão Stokki, rota GET nova). Sem remoção de validação.

## Resultado: nenhum achado alto ou médio

| Ponto | Conclusão |
|---|---|
| Entrada nova `GET /api/pedidos/acao/reenvio/andamento` | `requer_auth(NIVEIS_ACAO)`, só leitura, `ids` inteiros (400 se inválido), teto de 50. Coberta por `^/api/pedidos/` da tela `pedidos_tabela` (acesso por tela). |
| `POST /api/pedidos/acao/reenvio` | Inalterada: `requer_auth`, `exige_mesma_origem`; `usuario` vem de `_autor_acao_pedidos()` (sessão), não do corpo. |
| SQL | Valores sempre por `?`. Os f-strings montam só lista de `?` ou nomes de coluna fixos em código (`_gravar`). Sem injeção. |
| Autorização do worker | O worker executa linha gravada pelo painel já autenticado; `acoes_pedidos.reenviar` roda inteiro de novo (motivo, grupo, tentativa aberta na Vuupt, cancelado na Stokki). Sem atalho. |
| Falha fecha, não abre | `stokki(codigo)` devolvendo `None` vira "não deu pra conferir a Stokki"; nunca cria às cegas. |
| Duplicidade | `enfileirar` não duplica linha aberta (NA_FILA/RODANDO). Órfã volta à fila em 15 min; o reenvio confere o que já existe (fingerprint) antes de criar. MAX_TENTATIVAS=3. |
| Trava da sessão Stokki | Worker adquire/libera `DONO_TRAVA` em `try/finally`; painel usa dono único e espera só 15 s. Sem deadlock novo. |
| Exposição | `portal_cliente/app.py` (web) não importa `enviar_stokki` (só cita em comentário); é o worker. A mudança não cria rota nova no portal do cliente. |

## Observações baixas (não bloqueiam)

1. `andamento` devolve o texto de `erro` gravado (pode ter `str(e)` de falha de rede/sessão) a qualquer login com acesso a /pedidos. Interno e autenticado; se quiser, trocar por mensagem genérica na tela e deixar o detalhe só no log.
2. `_trava_reenvio` é trava em memória do processo do painel; painel e worker são processos distintos, então a proteção entre os dois é o `enfileirar` (dedup) + o fingerprint. Funciona, mas é a única barreira contra reenvio duplo simultâneo.
3. `sys.path.append(painel_agentes)` no worker para importar `acoes_pedidos`/`tratativas` (acopla worker ao painel). Funciona; é dívida de estrutura, não de segurança.

## Cobertura e limites

Rodei `stokki.test_fila_reenvio` (5 OK) e `test_acoes_pedidos` (73 OK). Não li o histórico git linha a linha (código novo, sem remoção), não executei o worker contra a Stokki real e não confirmei qual unit systemd roda `enviar_stokki.py`.

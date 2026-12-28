# Espera no cliente: ajuda por motivo, acionamento do embarcador e cobrança — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O motorista escolhe o motivo da ajuda, o sistema aciona o embarcador por WhatsApp com um link de decisão, cobra aos 7 e 14 minutos, escala aos 21, e pergunta ao motorista aos 30 minutos de espera.

**Architecture:** O acionamento ("espera") é um registro novo ligado ao chamado do chat que já existe. Um módulo de dados/estado (`nucleo/espera_cliente.py`) não envia nada; um módulo de avisos faz os envios (WhatsApp, e-mail, mensagem no chat); uma rotina de 1 minuto aplica o que venceu. O link do embarcador copia o padrão de `portal_cliente/link_liberacao.py`. Nada muda no app: chips e mensagens vêm do servidor.

**Tech Stack:** Python 3.11, Flask, SQLite (`dados/dados.db`), itsdangerous, unittest, systemd timer, OpenWA via `notificar_whatsapp.despachar`.

**Spec:** `docs/superpowers/specs/2026-12-18-ajuda-espera-no-cliente-design.md` (ler inteiro antes de começar; os textos das mensagens estão lá).

## Global Constraints

- Trabalhar em worktree próprio a partir de `origin/master` (conferido em e20d4225). O `master` local está defasado e sujo.
- Python sempre `py -3.11`. Testes com `unittest`, rodados da raiz: `py -3.11 -m unittest nucleo.test_x -v`. Nunca misturar módulos de `painel_agentes` com `nucleo`/`roteirizacao` no mesmo comando; testes de `painel_agentes` rodam de dentro de `painel_agentes/`.
- Testes que leem chave do catálogo fixam `CHAVES_SISTEMA_IGNORAR_TELA=1` com `mock.patch.dict(os.environ, ...)` no `setUp`.
- Nunca ler, editar ou exibir `config.yaml`. Configuração nova entra só por `config.get(...)` com padrão seguro.
- Nada escreve na Vuupt, na Stokki ou na Lalamove. Nenhum envio real em teste: `despachar`, `enviar_email` e `em_segundo_plano` são sempre injetados ou trocados por duplos.
- Chave `espera_cliente.ativo` **desligada por padrão**. Com ela desligada, ou motorista fora do piloto, o comportamento é exatamente o de hoje.
- Cobrança aos **7** e **14** minutos, escalada aos **21**, pergunta aos **30** minutos de chegada, link válido por **48 horas**, teto **150** mensagens por dia, nome de quem decide com **3 a 80** letras.
- Texto fixo do retorno: `O retorno da mercadoria gera cobrança de reentrega conforme a tabela vigente.`
- Um acionamento aberto por parada; a trava é pela parada, não pelo chamado.
- Rejeição sempre com o motivo, na tela, no log e gravado.
- Transações curtas: nenhum `sleep` nem chamada de rede com escrita aberta no `dados.db`.
- Telas e links com `url_for()`, nunca caminho absoluto no template.
- Código, comentários e mensagens em português; comentários e log sem acento onde o arquivo já segue esse padrão.
- **Commit, push e deploy só quando o Hugo pedir.** Cada tarefa termina com os testes passando e `git status --short` conferido; o passo "commit" só é executado se o Hugo autorizou commits no ramo do worktree.
- `MAPA_DO_SISTEMA.txt` atualizado na tarefa que cria arquivo, rotina ou tela.

## Review Focus

1. **Dois toques quase simultâneos na mesma parada** (motorista toca duas vezes, ou botão da parada e aba Ajuda): deve existir uma espera só e uma mensagem só no grupo. Teste na Tarefa 1.
2. **Decisão chegando depois da baixa** (embarcador abre o link com a entrega já feita): a página mostra o registro e não manda orientação ao motorista. Teste na Tarefa 5.
3. **Gateway fora no primeiro aviso**: o motorista não lê "já avisamos o embarcador"; cai no caminho de e-mail e logística. Teste na Tarefa 3.
4. **Parada sem `sender_id`** (pedido sem embarcador identificado): não quebra; trata como embarcador sem grupo e sem e-mail, logística avisada na hora. Teste na Tarefa 1 e na Tarefa 3.
5. **Rotina rodando duas vezes no mesmo minuto ou depois de ficar parada** (timer atrasado 10 minutos): não manda cobrança 1 e 2 juntas nem repete a mesma etapa. Teste na Tarefa 6.

---

## Mapa de arquivos

| Arquivo | Responsabilidade |
|---|---|
| `nucleo/espera_cliente.py` (novo) | Tabelas, motivos, chave/piloto, abrir, decidir, encerrar, o que venceu. Não envia nada. |
| `nucleo/grupos_embarcadores.py` (novo) | Vínculo embarcador → grupo de WhatsApp. |
| `nucleo/espera_cliente_avisos.py` (novo) | Textos e envios: grupo do embarcador, e-mail, grupo e chat do motorista, logística. |
| `nucleo/espera_cliente_rotina.py` (novo) | Rotina de 1 minuto (`main`, `--modo-teste`). |
| `portal_cliente/link_espera.py` + `templates/espera.html`, `espera_erro.html` (novos) | Página pública de decisão. |
| `notificar_whatsapp.py` | Origem `espera_cliente`, teto próprio, `avisar_espera`. |
| `nucleo/grupos_motoristas.py` | `grupo_do_motorista`. |
| `nucleo/assistente_motorista.py`, `nucleo/chamados_motorista.py` | Lista nova de motivos, chips `espera:*`, etapa `espera`. |
| `chaves_sistema.py` | Chave `espera_cliente.ativo`. |
| `painel_agentes/painel_agentes.py`, `templates/embarcadores_portal.html` | Campo "Grupo de WhatsApp" por embarcador. |
| `painel_agentes/atendimento_chamados.py`, `templates/atendimento.html`, `atendimento_mobile.html` | Card da espera e "Registrar decisão do embarcador". |
| `portal_cliente/app.py` | Registrar `link_espera`. |
| `infra/stokki-espera-cliente.service`, `.timer` (novos) | Timer de 1 minuto. |
| `MAPA_DO_SISTEMA.txt` | Entradas novas. |

Configuração lida (seção `espera_cliente`, toda opcional):

```yaml
espera_cliente:
  ativo: false                     # chave do catalogo
  forcar_destino_whatsapp: "55..." # ausente = nao envia; numero = piloto; "" = envio real
  forcar_destino_email: "x@y"      # ausente = nao envia e-mail ao embarcador; endereco = piloto; "" = real
  agentes_piloto: [4242]           # enquanto nao for envio real, so estes agent_id entram no fluxo
  teto_diario: 150
```

---

### Task 1: Dados e estado da espera

**Files:**
- Create: `nucleo/espera_cliente.py`
- Test: `nucleo/test_espera_cliente.py`
- Modify: `chaves_sistema.py` (linha nova em `_LINHAS`, grupo Motoristas, padrão `False`, com efeito externo: "manda WhatsApp e e-mail a embarcadores e motoristas quando o motorista pede ajuda por espera no cliente"; descrição em `_DESCRICOES`)

**Interfaces:**
- Consumes: `nucleo.banco.conectar`, `nucleo.operacao.chave_grupo_baixa(conn, p)`, `chaves_sistema.ligado(config, caminho)`, `nucleo.nf_pedido.codigo_base`.
- Produces:

```python
MOTIVOS: dict[str, dict]   # ordem da lista do spec; cada um {"rotulo": str, "aciona": bool, "escopo": "LOCAL" | "PEDIDO" | None}
# chaves, nesta ordem: vazio_nota, nota, espera30, nao_reconhece, sem_agendamento, fechado, endereco, produto, outro
# LOCAL = vazio_nota, espera30, fechado · PEDIDO = nota, nao_reconhece, sem_agendamento · aciona=False nos tres ultimos
DECISOES = ("RESOLVIDO", "AGUARDAR_15", "AGUARDAR_30", "RETORNAR", "OUTRA")
ESTADOS = ("ABERTA", "AGUARDANDO_PRAZO", "DECIDIDA", "ENCERRADA")
MIN_COBRANCA_1, MIN_COBRANCA_2, MIN_ESCALADA, MIN_PERGUNTA = 7, 14, 21, 30

class ErroEspera(Exception): ...

def garantir_tabelas(conn) -> None
def destino_whatsapp(config: dict) -> str | None        # None = desligado, "5511..." = piloto, "" = real
def destino_email(config: dict) -> str | None           # mesma regra, com forcar_destino_email
def fluxo_ligado(config: dict, agent_id: int | None) -> bool
def parada_em_aberto(parada) -> bool                    # situacao em PENDENTE, EM_DESLOCAMENTO, EM_ROTA
def espera_da_parada(conn, parada_id: int) -> dict | None   # a espera nao ENCERRADA que cobre a parada
def abrir(conn, chamado: dict, parada: dict, motivo: str, origem: str, agora: datetime) -> list[dict]
def detalhe(conn, espera_id: int) -> dict | None
def do_chamado(conn, chamado_id: int) -> list[dict]
def decidir(conn, espera_id: int, decisao: str, por: str, via: str, texto: str = "", agora: datetime | None = None) -> dict
def encerrar(conn, espera_id: int, motivo: str, agora: datetime | None = None) -> dict
def reabrir(conn, espera_id: int, agora: datetime) -> dict
def marcar_canal(conn, espera_id: int, canal: str) -> None   # canal GRUPO | EMAIL | NENHUM
def marcar_cobranca(conn, espera_id: int, numero: int) -> None
def marcar_escalada(conn, espera_id: int, agora: datetime) -> None
def registrar_envio(conn, espera_id: int, destino: str, etapa: str, situacao: str, motivo: str | None = None) -> None
def pergunta_feita(conn, parada_id: int) -> bool
def registrar_pergunta(conn, parada_id: int, chamado_id: int, agora: datetime) -> None
def responder_pergunta(conn, parada_id: int, resposta: str) -> None        # "SIM" | "NAO"
def pendencias(conn, agora: datetime) -> list[tuple[str, dict]]
# acoes: "ENCERRAR" (dict leva "motivo_encerramento"), "REABRIR", "ESCALAR", "COBRAR_2", "COBRAR_1"
```

Tabelas (criadas por `garantir_tabelas`, `CREATE TABLE IF NOT EXISTS`):

- `esperas_cliente`: `id`, `chamado_id`, `rota_id`, `parada_id` (a tocada), `codigos` (texto "PS-1, PS-2"), `sender_id`, `embarcador_nome`, `destinatario_nome`, `agent_id`, `motorista_cpf`, `motivo`, `origem` (`MOTORISTA` | `AUTO_30`), `estado`, `canal`, `inicio_em` (chegada, ou o toque quando não há chegada), `tem_chegada` (0/1), `ciclo_em`, `cobrancas` (0..2), `escalada_em`, `decisao`, `decisao_texto`, `decisao_por`, `decisao_via` (`LINK` | `PAINEL`), `decisao_em`, `prazo_ate`, `encerrada_em`, `encerrada_motivo`, `criado_em`, `atualizado_em`.
- `esperas_cliente_paradas`: `espera_id`, `parada_id`, `tentativas_no_inicio`; `UNIQUE(espera_id, parada_id)`.
- `esperas_cliente_decisoes`: histórico (`espera_id`, `decisao`, `texto`, `por`, `via`, `em`).
- `esperas_cliente_envios`: `espera_id`, `destino` (`EMBARCADOR_GRUPO` | `EMBARCADOR_EMAIL` | `MOTORISTA_GRUPO` | `MOTORISTA_CHAT` | `LOGISTICA`), `etapa`, `situacao`, `motivo`, `quando`.
- `esperas_cliente_perguntas`: `parada_id` PRIMARY KEY, `chamado_id`, `perguntado_em`, `resposta`.

Regras que os testes fixam:

- `abrir` agrupa por embarcador. Motivo de escopo `PEDIDO`: uma espera, cobrindo a parada tocada e as do mesmo `chave_grupo_baixa`. Escopo `LOCAL`: uma espera por embarcador com parada em aberto na mesma rota e no mesmo destinatário + endereço (comparados como em `operacao._so_alnum`). Embarcador sem `sender_id` agrupa por `remetente_nome`.
- Parada que já tem espera não encerrada não entra em espera nova; `abrir` devolve a existente no lugar. Feito dentro de `BEGIN IMMEDIATE` para dois toques simultâneos não duplicarem.
- `abrir` levanta `ErroEspera` se o motivo não aciona ou se a parada tocada não está em aberto.
- `decidir`: só em estado `ABERTA`; senão `ErroEspera("ja decidida")`. `RESOLVIDO` e `AGUARDAR_15` → `AGUARDANDO_PRAZO` com `prazo_ate = agora + 15 min`; `AGUARDAR_30` → +30; `RETORNAR` e `OUTRA` → `DECIDIDA`. `OUTRA` exige texto (3 a 500 caracteres). Grava também em `esperas_cliente_decisoes`.
- `reabrir`: `AGUARDANDO_PRAZO` → `ABERTA`, `ciclo_em = agora`, `cobrancas = 0`, `escalada_em = NULL`, campos `decisao*` e `prazo_ate` limpos (o histórico fica).
- `pendencias`, por espera não encerrada, devolve **no máximo uma** ação, nesta prioridade:
  1. `ENCERRAR` se: todas as paradas cobertas têm `completed_at` ou situação `ENTREGUE`/`PARCIAL`/`INSUCESSO` (motivo `BAIXA`); ou estão `CANCELADA` ou a rota está `CANCELADA` (`CANCELADA`); ou alguma tem `tentativas > tentativas_no_inicio` (`REAGENDADA`); ou o chamado está `RESOLVIDO` (`CHAMADO_RESOLVIDO`).
  2. `REABRIR` se `AGUARDANDO_PRAZO` e `agora >= prazo_ate`.
  3. Em `ABERTA`, com `m` = minutos desde `ciclo_em`: `ESCALAR` se `m >= 21` e `escalada_em` vazio; senão `COBRAR_2` se `m >= 14`, `canal == "GRUPO"` e `cobrancas == 1`; senão `COBRAR_1` se `m >= 7`, `canal == "GRUPO"` e `cobrancas == 0`.
- `fluxo_ligado`: chave ligada **e** (`destino_whatsapp(config) == ""` **ou** `agent_id` em `agentes_piloto`).

- [ ] **Step 1: Conferir na VPS (só leitura, skill `vps`) que não existe tabela com os nomes `esperas_cliente*` nem `embarcadores_grupos_whatsapp`.** Esperado: nenhuma linha em `sqlite_master`. Se existir, parar e avisar o Hugo.

- [ ] **Step 2: Escrever os testes que falham** em `nucleo/test_espera_cliente.py` (SQLite temporário, `banco.DB_PATH` trocado, rota materializada como em `nucleo/test_chamados_motorista.py::_rascunho`, com paradas de dois embarcadores no mesmo endereço):

```python
def test_motivo_do_pedido_abre_uma_espera_so_do_embarcador_tocado
def test_motivo_do_local_abre_uma_espera_por_embarcador_no_mesmo_endereco
def test_grupo_de_baixa_entra_na_mesma_espera_com_todos_os_codigos      # codigos == "PS-100, PS-101"
def test_segundo_abrir_na_mesma_parada_devolve_a_existente              # len(tabela) continua 1
def test_dois_abrir_em_conexoes_diferentes_nao_duplicam                 # Review Focus 1
def test_parada_sem_sender_id_abre_espera_com_sender_none               # Review Focus 4
def test_parada_ja_baixada_ou_motivo_que_nao_aciona_levanta_erro
def test_sem_chegada_conta_do_toque_e_tem_chegada_zero
def test_decidir_aguardar_15_poe_prazo_e_segunda_decisao_levanta_erro
def test_decidir_outra_exige_texto
def test_pendencias_nos_minutos_6_7_14_21                               # [], COBRAR_1, COBRAR_2, ESCALAR
def test_pendencias_sem_grupo_nao_cobra_e_ja_escalada_nao_escala
def test_pendencias_atrasada_20_min_devolve_so_cobrar_1                 # Review Focus 5: uma acao por rodada
def test_prazo_vencido_reabre_e_zera_contagem
def test_encerra_por_baixa_reagendada_cancelada_e_chamado_resolvido     # motivo_encerramento de cada um
def test_fluxo_ligado_chave_piloto_e_real
def test_pergunta_registrada_uma_vez_por_parada_e_resposta_gravada
```

- [ ] **Step 3: Rodar e ver falhar.** `py -3.11 -m unittest nucleo.test_espera_cliente -v` → falha de import.

- [ ] **Step 4: Implementar `nucleo/espera_cliente.py` e a linha do catálogo em `chaves_sistema.py`.**

- [ ] **Step 5: Rodar e ver passar.** Mesma linha do Step 3 → OK. Rodar também `py -3.11 -m unittest test_chaves_sistema -v` se existir na raiz (o catálogo tem teste de contagem de chaves: ajustar o número esperado).

- [ ] **Step 6: Commit** (se autorizado): `Espera no cliente: dados e estado do acionamento (tabelas, motivos, cobranca 7/14/21)`.

---

### Task 2: Grupos de WhatsApp (embarcador e motorista) e origem no `notificar_whatsapp`

**Files:**
- Create: `nucleo/grupos_embarcadores.py`, `nucleo/test_grupos_embarcadores.py`
- Modify: `nucleo/grupos_motoristas.py` (função nova), `nucleo/test_grupos_motoristas.py`
- Modify: `notificar_whatsapp.py`; Create: `test_notificar_whatsapp_espera.py` (raiz, como os outros `test_notificar_whatsapp_*.py`)

**Interfaces:**
- Consumes: `integracao_openwa.listar_grupos(cfg)`, `nucleo.atualizacao_motorista.pessoas(conn)`, `grupos_motoristas._vinculos(conn)`, tabela `interno` (`sender_id`, `cnpj_embarcador`, `apelido`, `nome_remetente`, `email`), `auth_cliente.emails_do_campo`.
- Produces:

```python
# nucleo/grupos_embarcadores.py
def garantir_tabela(conn) -> None          # embarcadores_grupos_whatsapp(sender_id PK, grupo_id, grupo_nome, confirmado_por, confirmado_em)
def grupo_do_embarcador(conn, sender_id: int | None) -> dict | None      # {"grupo_id", "grupo_nome"}
def contato_do_embarcador(conn, sender_id: int | None) -> dict           # {"nome": apelido ou nome_remetente ou "", "emails": [...]}
def listar(conn, cfg_openwa: dict, *, listar_grupos=integracao_openwa.listar_grupos) -> dict
# {"erro": str | None, "grupos": [{"grupo_id","grupo_nome"}], "embarcadores": [{"sender_id","cnpj","nome","grupo": {...} | None, "sugestoes": [...]}]}
def confirmar(conn, sender_id: int, grupo_id: str, grupo_nome: str, usuario: str) -> None    # grupo_id "" desfaz

# nucleo/grupos_motoristas.py
def grupo_do_motorista(conn, agent_id: int | None) -> dict | None        # {"grupo_id", "grupo_nome"} do vinculo confirmado

# notificar_whatsapp.py
ORIGEM_ESPERA = "espera_cliente"
ORIGEM_ESPERA_PILOTO = "espera_cliente_piloto"
ORIGENS_ESPERA = (ORIGEM_ESPERA, ORIGEM_ESPERA_PILOTO)
TETO_ESPERA_PADRAO = 150
def avisar_espera(espera_id: int, etapa: str, grupo_id: str, grupo_nome: str, texto: str, config: dict,
                  modo_teste: bool = False, **kw) -> str
# situacoes: desligado | modo_teste | enviado | falhou | nao_enviado
```

Decisões:

- `listar`: sugestão = grupo cujo nome, sem acento e em maiúsculas, contém o nome do embarcador (ou a primeira palavra com 4+ letras). Gateway fora (`listar_grupos` devolve `None`) → `erro` preenchido e listas vazias. Não filtra por prefixo `FRESHLOG +` (esse prefixo é dos grupos de motorista; estes ficam **fora** das opções).
- `avisar_espera` segue `avisar_motorista_link_atualizacao`: lê `espera_cliente.forcar_destino_whatsapp` pela mesma regra de `destino_link_atualizacao` (reusar via `nucleo.espera_cliente.destino_whatsapp`, importado dentro da função para não criar ciclo); ausente → `"desligado"`; número → piloto, texto ganha `[teste → grupo {grupo_nome}]\n` na frente e vai para `{numero}@c.us` com `ORIGEM_ESPERA_PILOTO`; vazio → grupo real com `ORIGEM_ESPERA`. Assinatura `espera:{espera_id}:{etapa}`. Nunca levanta.
- `_enviados_hoje`: `ORIGENS_ESPERA` contam juntas (`origem IN (...)`), e entram na lista `proprias` do ramo `else`. `_teto`: `espera_cliente.teto_diario`, padrão `TETO_ESPERA_PADRAO`.

- [ ] **Step 1: Testes que falham.**

```python
# nucleo/test_grupos_embarcadores.py
def test_confirmar_grava_troca_e_desfaz
def test_grupo_do_embarcador_none_para_sender_none_ou_sem_vinculo
def test_contato_usa_apelido_e_separa_emails                 # "a@x.com; b@x.com" -> 2
def test_listar_sugere_pelo_nome_e_esconde_grupos_de_motorista
def test_listar_com_gateway_fora_devolve_erro

# nucleo/test_grupos_motoristas.py (acrescentar)
def test_grupo_do_motorista_pelo_agent_id_e_none_sem_vinculo

# test_notificar_whatsapp_espera.py
def test_sem_a_chave_de_destino_nao_envia                    # "desligado", despachar nao chamado
def test_piloto_manda_pro_numero_com_o_grupo_na_primeira_linha
def test_real_manda_pro_grupo
def test_etapas_diferentes_nao_caem_na_janela_de_repeticao   # AVISO e COBRANCA_1 seguidas: ambas "enviado"
def test_teto_proprio_de_150_nao_soma_com_o_interno
```

- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest nucleo.test_grupos_embarcadores nucleo.test_grupos_motoristas test_notificar_whatsapp_espera -v`
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Rodar e ver passar**, e rodar as suítes antigas do WhatsApp: `py -3.11 -m unittest test_notificar_whatsapp test_notificar_whatsapp_atualizacao -v` → OK.
- [ ] **Step 5: Commit** (se autorizado): `Espera no cliente: grupo de WhatsApp por embarcador e origem propria com teto de 150`.

---

### Task 3: Avisos (textos e envios)

**Files:**
- Create: `nucleo/espera_cliente_avisos.py`, `nucleo/test_espera_cliente_avisos.py`
- Create: `portal_cliente/link_espera.py` (só o token), `portal_cliente/test_link_espera.py` (só os testes de token)

**Interfaces:**
- Consumes: tudo que as Tarefas 1 e 2 produzem; `chamados` (`ch.adicionar_mensagem`, `ch.entrar_na_fila`, `ch.buscar_chamado`, `ch.email_para_atendimento`, `ch.em_segundo_plano`, `ch.ORIGEM_ASSISTENTE`, `ch.STATUS_COM_ASSISTENTE`); `notificar_whatsapp.despachar` (grupo da logística: `whatsapp_notificacoes.grupo_logistica_id`, origem `"espera_cliente_logistica"`); `email_utils.enviar_email(destinos, assunto, html, cfg_email)`; `portal_cliente/link_espera.url` (Tarefa 5; até lá o parâmetro `link` vem pronto).
- Produces:

```python
OPCAO_ATENDENTE = {"rotulo": "Falar com a logística", "acao": "atendente", "estilo": "principal"}
OPCOES_PERGUNTA_30 = [{"rotulo": "Sim, acionar", "valor": "espera:sim", "acao": "chip"},
                      {"rotulo": "Não, já estou sendo atendido", "valor": "espera:nao", "acao": "chip"}]

def link_da_espera(espera_id: int, config: dict) -> str      # usa portal_cliente.secret_key e url_base do config
def texto_aviso_embarcador(espera: dict, link: str, agora: datetime) -> str
def texto_cobranca_embarcador(espera: dict, link: str, agora: datetime) -> str
def texto_reabertura_embarcador(espera: dict, link: str) -> str
def texto_encerramento_embarcador(espera: dict) -> str
def texto_motorista_grupo(espera: dict, etapa: str) -> str   # etapa AVISO | ESCALADA | DECISAO
def texto_decisao_motorista(espera: dict) -> str
TEXTO_RECEBIDO = "Recebido. Estamos acionando o embarcador agora. Aguarde mais um instante no local."
def avisar_inicio(conn, espera: dict, config: dict, *, agora=None, envios: "Envios | None" = None) -> str  # canal: GRUPO | EMAIL | NENHUM
def mensagem_inicial_chat(conn, chamado: dict, esperas: list[dict], canais: list[str]) -> dict
def iniciar_envios(conn, espera_ids: list[int], config: dict, *, envios=None) -> list[str]
# avisar_inicio de cada espera que ainda esta sem canal + mensagem_inicial_chat no chamado; devolve os canais.
# Primeiro parametro e a conexao porque roda por ch.em_segundo_plano (que abre a conexao e passa na frente).
def cobrar(conn, espera: dict, numero: int, config: dict, *, agora=None, envios=None) -> None
def escalar(conn, espera: dict, config: dict, *, agora=None, envios=None) -> None
def comunicar_decisao(conn, espera: dict, config: dict, *, envios=None) -> None
def comunicar_reabertura(conn, espera: dict, config: dict, *, envios=None) -> None
def comunicar_encerramento(conn, espera: dict, config: dict, *, envios=None) -> None
def perguntar_30(conn, parada: dict, rota: dict, motorista: dict, config: dict, *, agora=None, envios=None) -> dict | None
```

`Envios` é um `@dataclass` com três funções trocáveis nos testes: `whatsapp(espera_id, etapa, grupo_id, grupo_nome, texto, config) -> str` (padrão `notificar_whatsapp.avisar_espera`), `email(destinos, assunto, html, config) -> bool` e `logistica(texto, config, assinatura) -> str`. `envios_padrao() -> Envios` monta o de produção e é o que vale quando `envios` é `None` (os testes de outras tarefas trocam `envios_padrao` por um duplo).

Esta tarefa também cria `portal_cliente/link_espera.py` só com a parte do token (`_SALT = "espera-cliente"`, `VALIDADE_HORAS = 48`, `gerar`, `ler`, `url`, assinaturas na Tarefa 5) e os dois testes de token em `portal_cliente/test_link_espera.py`; a Tarefa 5 acrescenta a página no mesmo arquivo. `link_da_espera` usa esse `url`.

Sem import circular: `espera_cliente_avisos` importa `assistente_motorista` só dentro de `perguntar_30` (a Tarefa 4 faz `assistente_motorista` importar este módulo).

Regras que os testes fixam:

- Textos: os do spec, seções 3, 4, 5 e 6. `texto_aviso_embarcador` omite a linha "No local desde" quando `tem_chegada == 0`. Várias paradas: `Pedidos PS-1, PS-2`. NF ao lado do código quando `nf_pedido.nf_por_codigo` tiver.
- `avisar_inicio`: embarcador com grupo → WhatsApp; se a situação for `enviado`, canal `GRUPO`. Sem grupo, ou situação diferente de enviado → e-mail para `contato_do_embarcador(...)["emails"]` passando pela trava `destino_email` (ausente = não envia; endereço = só para ele, assunto com `[teste]`); enviou → canal `EMAIL`, senão `NENHUM`. Canal diferente de `GRUPO` → `escalar` na hora. Sempre grava `registrar_envio` com situação e motivo, e chama `marcar_canal`. Com canal `GRUPO` ou `EMAIL`, manda também `texto_motorista_grupo(espera, "AVISO")` no grupo do motorista (`grupo_do_motorista`); motorista sem grupo vinculado só recebe pelo chat.
- `mensagem_inicial_chat`: se algum canal é `GRUPO` ou `EMAIL`, o texto é o do spec ("Já avisamos o embarcador às HH:MM. Aguarde mais um instante no local…"); se todos são `NENHUM`, "A logística já foi avisada e vai falar com o cliente. Aguarde mais um instante no local." Origem `ORIGEM_ASSISTENTE`, autor `"Assistente"`, opções `[OPCAO_ATENDENTE]`. Motivos `vazio_nota` e `nota` acrescentam "Se puder, mande a foto da nota pelo botão da câmera."
- `cobrar`: WhatsApp no grupo do embarcador (etapa `COBRANCA_{numero}`), `marcar_cobranca`, e mensagem no chat do motorista ("Cobramos o embarcador de novo às HH:MM. Aguarde mais um instante.") com `[OPCAO_ATENDENTE]`. Nada no grupo do motorista.
- `escalar`: `marcar_escalada`; se o chamado está `COM_ASSISTENTE`, `ch.entrar_na_fila`, e fora do horário o e-mail para a logística como em `chamados_motorista.atd_acao`; aviso no grupo da logística; e-mail ao embarcador com o link (se ainda não foi por e-mail); mensagem no chat e no grupo do motorista ("O embarcador ainda não respondeu. A logística vai ligar para o cliente. Aguarde mais um instante.").
- `comunicar_decisao`: mensagem no chat (assistente, com `[OPCAO_ATENDENTE]`) e no grupo do motorista com `texto_decisao_motorista`, que sempre cita os códigos; `OUTRA` → o texto do embarcador **não** vai ao motorista: chat diz "O embarcador mandou uma orientação; a logística já te passa.", o chamado entra na fila e a logística recebe o texto no grupo dela.
- `comunicar_encerramento`: uma linha no grupo do embarcador conforme `encerrada_motivo` (`BAIXA` → "Entrega concluída às HH:MM" ou "Não entregue às HH:MM" conforme a situação da parada; `REAGENDADA`, `CANCELADA`, `CHAMADO_RESOLVIDO` com texto próprio). Não manda nada se o canal nunca foi `GRUPO`.
- Nenhuma função levanta por falha de envio: registra e segue.
- Envio de WhatsApp nunca acontece com transação de escrita aberta (o `despachar` dorme até 20 s).

- [ ] **Step 1: Testes que falham** (duplos de `Envios` que gravam as chamadas):

```python
def test_token_ida_e_volta_e_url                                   # portal_cliente/test_link_espera.py
def test_token_adulterado_outro_segredo_outro_salt_ou_vencido_em_48h   # idem
def test_aviso_com_grupo_manda_no_grupo_do_embarcador_e_do_motorista
def test_texto_sem_chegada_nao_diz_no_local_desde
def test_sem_grupo_vai_por_email_e_escala_na_hora
def test_gateway_fora_cai_no_email_e_motorista_nao_le_ja_avisamos_se_nada_saiu    # Review Focus 3
def test_sender_none_sem_email_vira_canal_nenhum_e_logistica_avisada              # Review Focus 4
def test_email_em_piloto_vai_so_para_o_destino_forcado
def test_cobranca_fala_no_chat_do_motorista_e_nao_no_grupo_dele
def test_mensagens_ao_motorista_sao_do_assistente_e_levam_falar_com_a_logistica
def test_escalada_poe_o_chamado_na_fila_e_avisa_logistica
def test_decisao_retornar_cita_os_codigos_e_quem_autorizou
def test_decisao_outra_nao_repassa_o_texto_ao_motorista_e_vai_pra_fila
def test_encerramento_por_baixa_manda_uma_linha_no_grupo
def test_pergunta_30_cria_chamado_com_os_dois_botoes_e_grava_a_pergunta
def test_pergunta_30_nao_repete_para_a_mesma_parada
```

- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest nucleo.test_espera_cliente_avisos portal_cliente.test_link_espera -v`
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Rodar e ver passar.**
- [ ] **Step 5: Commit** (se autorizado): `Espera no cliente: textos e envios (grupo, e-mail, chat do motorista, logistica)`.

---

### Task 4: Chat do motorista (lista de motivos, chips e etapa de espera)

**Files:**
- Modify: `nucleo/assistente_motorista.py`, `nucleo/chamados_motorista.py`
- Test: `nucleo/test_chamados_motorista.py` (acrescentar classe `TestEsperaNoChat`)

**Interfaces:**
- Consumes: `espera_cliente.fluxo_ligado`, `parada_em_aberto`, `espera_da_parada`, `abrir`, `MOTIVOS`; `espera_cliente_avisos.avisar_inicio`, `mensagem_inicial_chat`; `assistente.parada_do_motorista`.
- Produces: `assistente_motorista.ETAPA_ESPERA = "espera"`; `assistente_motorista.acionar_espera(conn, chamado, motorista, parada, motivo, config, origem="MOTORISTA") -> list[dict]` (mensagens novas do chat).

Decisões:

- `_opcoes_problemas` e `_perguntar_problema` passam a receber o chamado, o motorista e o config. Com `fluxo_ligado(config, agent_id)` **e** parada do chamado em aberto: pergunta `"Que tipo de ajuda você precisa?"` e chips `{"rotulo": MOTIVOS[k]["rotulo"], "valor": "problema:" + k, "acao": "chip"}` na ordem de `MOTIVOS`. Senão: a pergunta e a lista de hoje (`PROBLEMAS_ENTREGA` continua no arquivo).
- Na `ETAPA_PROBLEMA`: chave que aciona → `acionar_espera`. Chaves `endereco`, `produto`, `outro` → o tratamento de hoje (título provisório com `MOTIVOS[chave]["rotulo"]`).
- `acionar_espera`: se `espera_da_parada` já existe, responde com o andamento ("O embarcador já foi avisado às HH:MM. Aguarde mais um instante.", ou `TEXTO_RECEBIDO` se o aviso ainda não saiu) e não dispara. Senão `abrir`, grava `assunto` do chamado (`"{rotulo} · {codigo}"`) e `etapa_assistente = ETAPA_ESPERA`, responde na hora com `TEXTO_RECEBIDO` (assistente, `[OPCAO_ATENDENTE]`) e chama `ch.em_segundo_plano(espera_cliente_avisos.iniciar_envios, ids, config)`. O "Já avisamos o embarcador às HH:MM" só é escrito pelo `iniciar_envios`, depois que algo saiu de verdade (o `despachar` pode esperar até 20 s, por isso não roda dentro da resposta ao motorista). O teste roda com `em_segundo_plano` síncrono.
- Na `ETAPA_ESPERA`, texto livre ou foto do motorista **não** vai ao modelo: resposta fixa "Recebido. Seguimos em contato com o cliente; se precisar, toque em Falar com a logística." com `[OPCAO_ATENDENTE]`.
- Em `chamados_motorista.atd_mensagem`, **antes** do `if chamado["status"] == ch.STATUS_COM_ASSISTENTE`: chip que começa com `espera:` é tratado em qualquer status. `espera:sim` → `acionar_espera(..., motivo="espera30", origem="AUTO_30")` com a parada do chamado; `espera:nao` → grava a resposta em `esperas_cliente_perguntas` e responde "Certo. Se precisar, é só chamar." A fala do motorista (o rótulo do chip) é gravada antes, como hoje.

- [ ] **Step 1: Testes que falham** (config com a chave ligada, `forcar_destino_whatsapp: ""`, grupos vinculados, duplo de `Envios`):

```python
def test_chave_desligada_mostra_a_lista_e_a_pergunta_de_hoje
def test_motorista_fora_do_piloto_mostra_a_lista_de_hoje
def test_chave_ligada_mostra_que_tipo_de_ajuda_com_nove_motivos_na_ordem
def test_parada_ja_entregue_mostra_a_lista_de_hoje
def test_motivo_que_aciona_nao_chama_o_modelo_e_responde_recebido    # duplo do Anthropic nao e chamado
def test_ja_avisamos_so_aparece_depois_do_envio_em_segundo_plano
def test_motivo_endereco_segue_para_o_modelo_como_hoje
def test_segundo_chamado_na_mesma_parada_mostra_andamento_e_nao_dispara
def test_texto_livre_durante_a_espera_tem_resposta_fixa
def test_chip_espera_sim_funciona_com_chamado_na_fila_e_em_atendimento
def test_chip_espera_nao_grava_a_resposta
def test_lista_nova_aparece_tambem_pelo_caminho_assunto_pedido       # aba Ajuda -> entrega_problema -> parada
```

- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest nucleo.test_chamados_motorista -v`
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Rodar e ver passar** a suíte inteira do arquivo (os testes antigos não podem mudar de resultado).
- [ ] **Step 5: Commit** (se autorizado): `App motorista: ajuda por motivo aciona o embarcador (lista nova, etapa de espera, chips em qualquer status)`.

---

### Task 5: Página do link do embarcador

**Files:**
- Modify: `portal_cliente/link_espera.py` e `portal_cliente/test_link_espera.py` (nascem na Tarefa 3 com o token; aqui entra a página)
- Create: `portal_cliente/templates/espera.html`, `portal_cliente/templates/espera_erro.html`
- Modify: `portal_cliente/app.py` (registrar, logo abaixo de `link_liberacao.registrar`)

**Interfaces:**
- Consumes: `espera_cliente.detalhe`, `decidir`, `ErroEspera`; `espera_cliente_avisos.comunicar_decisao`; anexos do chamado (`ch.mensagens`, `ch.caminho_anexo`).
- Produces:

```python
_SALT = "espera-cliente"
VALIDADE_HORAS = 48
def gerar(espera_id: int, segredo: str) -> str
def ler(token: str, segredo: str, validade_horas: int = VALIDADE_HORAS) -> int | None
def url(espera_id: int, segredo: str, url_base: str) -> str          # {url_base}/espera/{token}
def registrar(app, *, config: dict, secret: str, db_path=None, comunicar=None) -> None
# rotas: GET /espera/<token> · POST /espera/<token>/decidir · GET /espera/<token>/foto/<path:arquivo>
```

Decisões:

- Formulário: `nome`, `decisao` (`resolvido` | `aguardar_15` | `aguardar_30` | `retornar` | `outra`), `texto` (só `outra`), `confirmo_retorno` (`1`). `retornar` sem `confirmo_retorno=1` devolve a página (status 200) no passo de confirmação, mostrando o texto fixo da reentrega e os botões "Confirmar retorno" e "Voltar".
- Ordem das conferências no POST, como em `link_liberacao`: primeiro o estado (espera que não está `ABERTA` → redirect 303 para a página, em modo leitura), depois a decisão válida, depois o nome (3 a 80), depois o texto de `outra`. Erro devolve a página com status 400, a mensagem e o que foi digitado.
- Modo leitura mostra: decisão, quem, quando; e se encerrada, o motivo. Em `AGUARDANDO_PRAZO` mostra "Aguardando até HH:MM".
- Fotos: só anexos de imagem do chamado da espera, servidos pela rota da foto depois de validar o token e que o arquivo pertence ao chamado.
- `comunicar(espera: dict, config: dict)` roda depois de gravar; falha dele nunca desfaz a decisão. O padrão é `lambda e, c: ch.em_segundo_plano(espera_cliente_avisos.comunicar_decisao, e, c)`: o WhatsApp pode esperar até 20 s e a página não fica presa nisso.
- `via="LINK"`, `por=nome`.
- **Antes de fechar o visual:** mostrar ao Hugo 2 ou 3 opções de layout da página (ele pediu prévia para toda tela nova) e seguir a escolhida. A estrutura e os campos acima não mudam com o layout.

- [ ] **Step 1: Testes que falham** (app Flask mínimo, como `portal_cliente/test_link_liberacao.py`):

```python
def test_pagina_mostra_pedidos_motivo_e_tempo_no_local
def test_nome_obrigatorio_de_3_a_80
def test_aguardar_15_grava_e_comunica_e_redireciona
def test_retornar_pede_confirmacao_com_o_texto_da_reentrega      # assertIn do texto fixo
def test_retornar_confirmado_grava_decidida
def test_outra_exige_texto
def test_segunda_resposta_nao_muda_e_mostra_quem_decidiu
def test_espera_encerrada_por_baixa_mostra_registro_e_nao_comunica   # Review Focus 2
def test_depois_do_prazo_reaberto_aceita_nova_decisao
def test_foto_de_outro_chamado_da_404
```

- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest portal_cliente.test_link_espera -v`
- [ ] **Step 3: Implementar módulo, templates e o registro em `app.py`.**
- [ ] **Step 4: Rodar e ver passar**, mais `py -3.11 -m unittest portal_cliente.test_link_liberacao portal_cliente.test_link_ciencia -v`.
- [ ] **Step 5: Prévia para o Hugo** com as opções de layout; aplicar a escolhida; rodar os testes de novo.
- [ ] **Step 6: Commit** (se autorizado): `Portal: link publico para o embarcador decidir o que o motorista faz na espera`.

---

### Task 6: Rotina de 1 minuto e timer

**Files:**
- Create: `nucleo/espera_cliente_rotina.py`, `nucleo/test_espera_cliente_rotina.py`, `infra/stokki-espera-cliente.service`, `infra/stokki-espera-cliente.timer`
- Modify: `notificar_whatsapp.py` (só `NOMES_DAS_TAREFAS`)

**Interfaces:**
- Consumes: `espera_cliente.pendencias`, `reabrir`, `encerrar`, `fluxo_ligado`; `espera_cliente_avisos.cobrar`, `escalar`, `comunicar_reabertura`, `comunicar_encerramento`, `perguntar_30`, `avisar_inicio`.
- Produces: `def rodar(config: dict, *, agora: datetime | None = None, modo_teste: bool = False, envios=None, conn=None) -> dict` (contagens por ação) e `def main(argv=None) -> int`.

Decisões:

- Chave desligada → `rodar` sai sem tocar em nada (devolve `{"desligado": True}`).
- Ordem: (1) esperas `ABERTA` com `canal` vazio há mais de 5 minutos → `iniciar_envios` (rede de segurança do envio em segundo plano; 5 e não 1 porque o envio em segundo plano de vários embarcadores pode passar de 1 minuto e a segunda tentativa cairia em e-mail e escalada falsos); (2) `pendencias` → uma ação por espera; (3) pergunta dos 30 minutos.
- Pergunta dos 30 minutos: paradas com `r.data_rota = hoje`, rota não cancelada, `arrived_at` preenchido, `completed_at` vazio, situação em aberto, `agora - arrived_at >= 30 min`, sem espera para a parada, sem linha em `esperas_cliente_perguntas`, `fluxo_ligado(config, r.agent_id)` e motorista com login no app (`motoristas.agent_id`). `arrived_at` está em hora local (`sincronizar_vuupt` já converte com `vuupt_para_local`).
- Cada espera é tratada em `try/except` próprio: erro numa não para as outras; o erro vai para o log com o id.
- Em `--modo-teste` a rotina não chama nenhuma função de `espera_cliente_avisos`: lista o que venceu e imprime.
- `notificar_whatsapp.NOMES_DAS_TAREFAS` ganha a entrada `espera-cliente` (o teste `test_toda_tarefa_do_infra_tem_nome_simples` exige um nome para cada unit de `infra/`; ele já falha na base por 12 units de outras frentes, que não são desta tarefa: não mexer nelas).
- `main`: reconfigura `sys.stdout` para UTF-8, lê o config pelo mesmo carregador de `portal_cliente/chamados.carregar_config`, aceita `--modo-teste`, que não envia WhatsApp nem e-mail e não grava nada: só imprime o que faria.
- Units: copiar `infra/stokki-publicar-ofertas-agendadas.{service,timer}`; `WorkingDirectory=/opt/stokki-eventos`, `ExecStart=/opt/stokki-eventos/venv/bin/python /opt/stokki-eventos/nucleo/espera_cliente_rotina.py`, `User=www-data`, `OnFailure=stokki-alerta-falha@%n.service`, `OnCalendar=*-*-* *:*:00`, `AccuracySec=15s`.

- [ ] **Step 1: Testes que falham:**

```python
def test_chave_desligada_nao_faz_nada
def test_minuto_7_cobra_uma_vez_e_segunda_rodada_no_mesmo_minuto_nao_repete     # Review Focus 5
def test_rotina_atrasada_manda_so_a_cobranca_1_nesta_rodada                     # Review Focus 5
def test_minuto_21_escala_e_depois_nao_cobra_mais
def test_prazo_vencido_reabre_e_avisa_o_grupo
def test_baixa_encerra_e_para_a_cobranca
def test_espera_sem_canal_ha_mais_de_5_minutos_e_enviada_pela_rotina
def test_espera_sem_canal_ha_2_minutos_nao_e_reenviada_pela_rotina
def test_30_minutos_pergunta_uma_vez_e_so_para_quem_esta_no_fluxo
def test_30_minutos_nao_pergunta_se_ja_existe_espera_ou_parada_baixada
def test_erro_em_uma_espera_nao_impede_as_outras
def test_modo_teste_nao_envia_nem_grava
```

- [ ] **Step 2: Rodar e ver falhar.** `py -3.11 -m unittest nucleo.test_espera_cliente_rotina -v`
- [ ] **Step 3: Implementar a rotina e as duas units.**
- [ ] **Step 4: Rodar e ver passar.** E rodar à mão, sem enviar nada: `py -3.11 nucleo/espera_cliente_rotina.py --modo-teste` → termina com código 0 e imprime as contagens (com a chave desligada, "desligado").
- [ ] **Step 5: Commit** (se autorizado): `Espera no cliente: rotina de 1 minuto (cobranca, escalada, prazo, encerramento, pergunta dos 30 min) e timer`.

---

### Task 7: Painel (grupo do embarcador e decisão registrada pela logística)

**Files:**
- Modify: `painel_agentes/painel_agentes.py`, `painel_agentes/templates/embarcadores_portal.html`
- Modify: `painel_agentes/atendimento_chamados.py`, `painel_agentes/templates/atendimento.html`, `painel_agentes/templates/atendimento_mobile.html`
- Test: `painel_agentes/test_espera_painel.py` (rodar de dentro de `painel_agentes/`)

**Interfaces:**
- Consumes: `grupos_embarcadores.listar`, `confirmar`; `espera_cliente.do_chamado`, `decidir`, `ErroEspera`; `espera_cliente_avisos.comunicar_decisao`.
- Produces (rotas):
  - `GET /api/embarcadores/grupos` → o dicionário de `grupos_embarcadores.listar`. `@requer_auth(niveis=("total",))`.
  - `POST /api/embarcadores/grupos/confirmar` corpo `{"sender_id": int, "grupo_id": str, "grupo_nome": str}` → `{"ok": true}`. `@requer_auth(niveis=("total",))` + `@exige_mesma_origem`.
  - `POST /api/atendimento/chamados/<id>/espera/decidir` corpo `{"espera_id": int, "decisao": "RESOLVIDO|AGUARDAR_15|AGUARDAR_30|RETORNAR|OUTRA", "texto": str}` → payload do chamado. Mesmos decoradores das outras ações do atendimento. `via="PAINEL"`, `por=` nome do usuário logado. Depois de gravar, comunica por `ch.em_segundo_plano(espera_cliente_avisos.comunicar_decisao, espera, config)`.
  - `_contexto_motorista` passa a devolver `"esperas": espera_cliente.do_chamado(conn, chamado["id"])`.

Decisões:

- Tela `/embarcadores`: coluna "Grupo de WhatsApp" com o nome do grupo vinculado ou "sem grupo", e um seletor carregado por `GET /api/embarcadores/grupos` com a sugestão no topo. Gateway fora → a coluna mostra o erro devolvido, e os vínculos já gravados continuam aparecendo.
- Tela `/atendimento`, painel lateral do chamado de motorista: um card por espera com embarcador, pedidos, motivo, tempo no local, canal, cobranças feitas, decisão atual, e (só em estado `ABERTA`) o botão "Registrar decisão do embarcador" com as cinco opções; `RETORNAR` mostra o mesmo aviso de reentrega e pede confirmação; `OUTRA` abre o campo de texto.
- Espera de outro chamado (`espera.chamado_id != id`) → 404. `ErroEspera` → 409 com a mensagem.

- [ ] **Step 1: Testes que falham:**

```python
def test_listar_grupos_exige_nivel_total
def test_confirmar_grava_e_desfaz_o_grupo_do_embarcador
def test_contexto_do_chamado_traz_as_esperas
def test_registrar_decisao_pelo_painel_grava_via_painel_e_comunica
def test_decisao_em_espera_de_outro_chamado_da_404
def test_decisao_repetida_da_409_com_o_motivo
```

- [ ] **Step 2: Rodar e ver falhar.** De dentro de `painel_agentes/`: `py -3.11 -m unittest test_espera_painel -v`
- [ ] **Step 3: Implementar rotas e templates.**
- [ ] **Step 4: Rodar e ver passar.** Depois subir o painel na porta de teste (`py -3.11 -c "import painel_agentes; painel_agentes.app.run(host='127.0.0.1', port=8099)"`, de dentro de `painel_agentes/`) e abrir `/embarcadores` e `/atendimento` para conferir que as duas telas carregam sem erro de template.
- [ ] **Step 5: Commit** (se autorizado): `Painel: grupo de WhatsApp por embarcador e registro da decisao do embarcador no atendimento`.

---

### Task 8: Mapa, verificação geral e entrega ao Hugo

**Files:**
- Modify: `MAPA_DO_SISTEMA.txt`

- [ ] **Step 1: Atualizar o mapa:** os quatro módulos novos do `nucleo/`, `portal_cliente/link_espera.py`, as tabelas `esperas_cliente*` e `embarcadores_grupos_whatsapp`, o timer `stokki-espera-cliente` na tabela de horários, a chave `espera_cliente.ativo`, a seção de config `espera_cliente` e a armadilha "o robô não lê resposta escrita no grupo".
- [ ] **Step 2: Compilar tudo que foi editado.** `py -3.11 -m py_compile <cada arquivo .py novo ou alterado>` → sem saída.
- [ ] **Step 3: Rodar todas as suítes tocadas**, em comandos separados por pasta:
  - raiz: `py -3.11 -m unittest nucleo.test_espera_cliente nucleo.test_espera_cliente_avisos nucleo.test_espera_cliente_rotina nucleo.test_grupos_embarcadores nucleo.test_grupos_motoristas nucleo.test_chamados_motorista test_notificar_whatsapp test_notificar_whatsapp_espera -v`
  - raiz: `py -3.11 -m unittest portal_cliente.test_link_espera portal_cliente.test_link_liberacao portal_cliente.test_chamados_whatsapp -v`
  - `painel_agentes/`: `py -3.11 -m unittest test_espera_painel test_chaves_painel -v`
  - Esperado: tudo OK.
- [ ] **Step 4: Conferir o spec item por item** (seções 1 a 9 e "O que tornaria isto um fracasso") e anotar qualquer desvio.
- [ ] **Step 5: Entregar ao Hugo** com: o que foi feito, o resultado dos testes, o que só dá para provar em produção (toque do motorista e rotina, no piloto), e o que ele precisa fazer para o piloto: vincular os grupos em `/embarcadores`, pôr no config da VPS a seção `espera_cliente` (número dele em `forcar_destino_whatsapp`, o `agent_id` do motorista de teste em `agentes_piloto`) e ligar a chave em `/liberacoes`. Perguntar se quer commit, push e deploy.

Depois do deploy (só a pedido do Hugo): reiniciar `motorista-api`, `portal-cliente` e `painel-agentes`; copiar as duas units, `daemon-reload`, `enable --now stokki-espera-cliente.timer`; conferir a primeira rodada com a skill `conferir-rodada`.

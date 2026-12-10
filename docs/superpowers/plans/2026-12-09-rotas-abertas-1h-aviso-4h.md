# Rotas abertas: fechamento a 1h e aviso as 4h - Plano de implementacao

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** fechar a 1h toda rota de dia anterior com tudo finalizado e avisar as 4h, por WhatsApp privado, o motorista com pedido aberto em rota dos ultimos 3 dias.

**Architecture:** o fechamento e um caso novo dentro de `roteirizacao/finalizar_rotas_entregues.py` (mesma troca de agente), disparado por um segundo timer. O aviso e um script novo e sem estado, `roteirizacao/avisar_rotas_abertas.py`, que le a Vuupt e manda pelo canal `notificar_whatsapp.avisar_motorista_app_privado`.

**Tech Stack:** Python 3.11, unittest, systemd timers, API Vuupt (`rotas_client`), OpenWA (`notificar_whatsapp`).

**Spec:** `docs/superpowers/specs/2026-12-09-rotas-abertas-1h-aviso-4h-design.md`

## Global Constraints

- Tudo nasce DESLIGADO: chave `finalizar_rotas_entregues.fechar_nao_iniciada: false` no `chaves.yaml`; aviso sem `avisos_rotas_abertas.forcar_destino_whatsapp` no config nao envia.
- Nunca ler nem editar `config.yaml`. Testes mockam `_carregar_config`.
- `--modo-teste` nunca escreve na Vuupt nem manda WhatsApp.
- Comentarios e logs sem acento (padrao dos dois arquivos). Texto ao motorista COM acento.
- Testes: `cd roteirizacao && CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest test_finalizar_rotas_entregues test_avisar_rotas_abertas`.
- Sem commit ate o Hugo pedir.

## Review Focus

1. Rota de HOJE nao iniciada com tudo finalizado (rodada das 23h30): o caso novo NAO fecha (so dia anterior). Teste na Task 1.
2. `start_at` em UTC: rota das 22h locais vira dia seguinte em UTC. A data da rota e a local (`vuupt_para_local`). Teste nas Tasks 1 e 2.
3. Rota do nosso app (`ids_app`) nao pode entrar duas vezes (caso do app e caso novo). Teste na Task 1.
4. Motorista com duas rotas abertas recebe UMA mensagem; Lalamove/agente do token/sem telefone nao recebem. Teste na Task 2.
5. Teto ou canal em pausa no meio do lote: para de enviar, sai com 0 e loga quem ficou. Teste na Task 2.

---

### Task 1: fechamento da rota nunca iniciada de motorista de verdade

**Files:**
- Modify: `roteirizacao/finalizar_rotas_entregues.py`
- Modify: `chaves.yaml`
- Test: `roteirizacao/test_finalizar_rotas_entregues.py`

**Interfaces:**
- Produces: `data_local_da_rota(rota: dict) -> date | None` (data local de `start_at`, via `nucleo.normalizacao.vuupt_para_local`; None se ausente/ilegivel). A Task 2 importa esta funcao.
- Produces: `rotas_motorista_para_finalizar(rotas: list[dict], ids_app: set[int], hoje: date) -> list[dict]`.

- [ ] **Step 1: testes que falham** (em `test_finalizar_rotas_entregues.py`; `_rota` ganha o parametro `inicio="2026-12-08 12:00:00"` gravado em `start_at`)

```python
HOJE = date(2026, 12, 9)

class RotaDeMotoristaTest(unittest.TestCase):
    def test_so_nao_iniciada_de_dia_anterior_fora_do_app_com_motorista_real(self):
        pega = lambda rid=9, **kw: f.rotas_motorista_para_finalizar([_rota(rid=rid, **kw)], {7}, HOJE)
        self.assertEqual(len(pega(status="assigned")), 1)
        self.assertEqual(len(pega(status="not_started")), 1)
        self.assertEqual(pega(status="started"), [])
        self.assertEqual(pega(status="assigned", servicos=("done", "assigned")), [])
        self.assertEqual(pega(status="assigned", servicos=("canceled",)), [])
        self.assertEqual(pega(status="assigned", agente=None), [])
        self.assertEqual(pega(status="assigned", agente=f.AGENTE_LALAMOVE), [])
        self.assertEqual(pega(status="assigned", agente=f.AGENTE_DO_TOKEN), [])
        self.assertEqual(pega(rid=7, status="assigned"), [])                      # do app: vai pelo outro caso
        self.assertEqual(pega(status="assigned", inicio="2026-12-09 12:00:00"), [])  # rota de hoje
        self.assertEqual(pega(status="assigned", inicio=None), [])

    def test_data_da_rota_e_a_local(self):
        # 01:30 UTC de 09/12 = 22:30 de 08/12 em Sao Paulo
        self.assertEqual(f.data_local_da_rota({"start_at": "2026-12-09 01:30:00"}), date(2026, 12, 8))
        self.assertIsNone(f.data_local_da_rota({"start_at": "lixo"}))
```

Em `MainTest`: `_main` ganha `chave_mot=False` (vira `fechar_nao_iniciada` no dict de chaves) e chama `f.main(modo_teste=modo_teste, hoje=HOJE)`. Testes novos:
- `test_chave_do_motorista_desligada_nao_troca`: `_main(True, False, [_rota("assigned", rid=99)])` -> `[]`.
- `test_chave_do_motorista_ligada_troca`: com `chave_mot=True` -> `[99]`.
- `test_limite_vale_pra_soma`: 10 rotas do app + 10 de motorista, as duas chaves ligadas -> `len(chamadas) == f.MAX_TROCAS_POR_RODADA`.
- Em `ChavesTest`: `chaves["finalizar_rotas_entregues"]["fechar_nao_iniciada"] is False`.

- [ ] **Step 2: rodar e ver falhar** (`AttributeError: rotas_motorista_para_finalizar`).

- [ ] **Step 3: implementar**
  - `DIAS_ATRAS = 45`.
  - `data_local_da_rota` e `rotas_motorista_para_finalizar` (status em `STATUS_ROTA_NAO_INICIADA`, `id` fora de `ids_app`, agente real como em `rotas_app_para_finalizar`, `data_local_da_rota(r) < hoje`, `_tudo_entregue`).
  - `main`: le a chave `fechar_nao_iniciada`; lista `motorista` como faz com `app` (em modo teste lista mesmo desligada, com o log de "chave DESLIGADA"); `presas` exclui `motorista`; o corte de `MAX_TROCAS_POR_RODADA` vale pra `app + motorista` (app primeiro); o laco de troca ganha a origem `"motorista"` com `elegivel = lambda rs: rotas_motorista_para_finalizar(rs, ids_app, hoje)`; a linha final do log inclui a contagem.
  - `ids_app` passa a ser lido uma vez so (hoje e lido dentro do `if`).
  - Docstring do topo: paragrafo "09/12 (Hugo)" com o caso novo e o timer da 1h.
  - `chaves.yaml`: `fechar_nao_iniciada: false` com comentario de 09/12.

- [ ] **Step 4: rodar a suite inteira do arquivo e ver passar.**

### Task 2: aviso das 4h ao motorista

**Files:**
- Create: `roteirizacao/avisar_rotas_abertas.py`
- Test: `roteirizacao/test_avisar_rotas_abertas.py`

**Interfaces:**
- Consumes: `finalizar_rotas_entregues.data_local_da_rota`, `AGENTE_LALAMOVE`, `AGENTE_DO_TOKEN`; `rotas_client.listar_rotas`; `notificar_whatsapp.avisar_motorista_app_privado(nome, telefone, texto, config, tipo, assinatura, modo_teste=False) -> (situacao, piloto)`.
- Produces:
  - `DIAS_DE_LEMBRETE = 3`, `MAX_CODIGOS = 8`.
  - `rotas_abertas_por_agente(rotas: list[dict], hoje: date) -> dict[int, list[dict]]`; item `{"rota_id", "data": date, "codigos": list[str]}`, ordenado por data.
  - `texto_rota_aberta(nome: str, rotas: list[dict]) -> str`.
  - `config_do_canal(config: dict) -> dict | None` (None = desligado).
  - `main(modo_teste=False, hoje=None, avisar=..., dormir=time.sleep) -> int` (0 = ok).

- [ ] **Step 1: testes que falham**

```python
HOJE = date(2026, 12, 9)

def _rota(rid, agente, inicio, servicos, status="assigned"):
    return {"id": rid, "status": status, "agent_id": agente, "start_at": inicio,
            "services": {"data": [{"id": i, "code": c, "status": s} for i, (c, s) in enumerate(servicos, 1)]}}

class RotasAbertasTest(unittest.TestCase):
    def test_janela_de_tres_dias_e_so_servico_aberto(self):
        rotas = [
            _rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned"), ("#PS-2", "done"), ("PS-3", "canceled")]),
            _rota(2, 50, "2026-12-06 12:00:00", [("#PS-4", "on_route")]),
            _rota(3, 50, "2026-12-05 12:00:00", [("#PS-5", "assigned")]),   # 4 dias: fora
            _rota(4, 50, "2026-12-09 12:00:00", [("#PS-6", "assigned")]),   # hoje: fora
            _rota(5, 50, "2026-12-08 12:00:00", [("#PS-7", "assigned")], status="finished"),
            _rota(6, 50, "2026-12-08 12:00:00", [("#PS-8", "done")]),       # nada aberto
            _rota(7, a.AGENTE_LALAMOVE, "2026-12-08 12:00:00", [("#PS-9", "assigned")]),
            _rota(8, a.AGENTE_DO_TOKEN, "2026-12-08 12:00:00", [("#PS-10", "assigned")]),
            _rota(9, None, "2026-12-08 12:00:00", [("#PS-11", "assigned")]),
        ]
        self.assertEqual(a.rotas_abertas_por_agente(rotas, HOJE), {50: [
            {"rota_id": 2, "data": date(2026, 12, 6), "codigos": ["PS-4"]},
            {"rota_id": 1, "data": date(2026, 12, 8), "codigos": ["PS-1"]}]})

class TextoTest(unittest.TestCase):
    def test_uma_rota(self):
        self.assertEqual(
            a.texto_rota_aberta("Iago Mendes", [{"rota_id": 1, "data": date(2026, 12, 8),
                                                 "codigos": ["PS-46005", "PS-46047", "PS-46076"]}]),
            "Olá, Iago. A rota de 08/12 ainda tem 3 pedidos sem baixa: PS-46005, PS-46047 e PS-46076.\n"
            "Sem a baixa a rota não é encerrada e não entra na contabilização do seu financeiro.\n"
            "Dê a baixa no app o quanto antes.")

    def test_um_pedido_no_singular(self):
        self.assertIn("ainda tem 1 pedido sem baixa: PS-1.", a.texto_rota_aberta("Ana", [
            {"rota_id": 1, "data": date(2026, 12, 8), "codigos": ["PS-1"]}]))

    def test_varias_rotas_e_corte_de_codigos(self):
        t = a.texto_rota_aberta("Ana Lima", [
            {"rota_id": 1, "data": date(2026, 12, 7), "codigos": [f"PS-{i}" for i in range(1, 11)]},
            {"rota_id": 2, "data": date(2026, 12, 8), "codigos": ["PS-20"]}])
        self.assertEqual(t.splitlines(), [
            "Olá, Ana. Você tem rotas com pedidos sem baixa:",
            "• 07/12: 10 pedidos (PS-1, PS-2, PS-3, PS-4, PS-5, PS-6, PS-7, PS-8 e mais 2)",
            "• 08/12: 1 pedido (PS-20)",
            "Sem a baixa as rotas não são encerradas e não entram na contabilização do seu financeiro.",
            "Dê a baixa no app o quanto antes."])

class CanalTest(unittest.TestCase):
    def test_trava_ausente_desliga_numero_e_piloto_vazio_e_real(self):
        self.assertIsNone(a.config_do_canal({}))
        self.assertIsNone(a.config_do_canal({"avisos_rotas_abertas": {"forcar_destino_whatsapp": None}}))
        base = {"avisos_app_motoristas": {"teto_diario": 40, "forcar_destino_whatsapp": ""}}
        piloto = a.config_do_canal({**base, "avisos_rotas_abertas": {"forcar_destino_whatsapp": "11999990000"}})
        self.assertEqual(piloto["avisos_app_motoristas"], {"teto_diario": 40, "forcar_destino_whatsapp": "11999990000"})
        real = a.config_do_canal({"avisos_rotas_abertas": {"forcar_destino_whatsapp": ""}})
        self.assertEqual(real["avisos_app_motoristas"]["forcar_destino_whatsapp"], "")
```

`MainTest` (mock de `_carregar_config`, `listar_rotas`, `_motoristas_por_agente` -> `{50: {"nome": "Iago Mendes", "telefone": "11970000000"}, 51: {"nome": "Sem Fone", "telefone": ""}, 52: {...}}`; `avisar` injetado gravando as chamadas; `dormir` no-op):
- `test_desligado_nao_chama_avisar`: config sem a trava -> `avisar` nunca chamado, retorno 0.
- `test_envia_um_por_motorista_com_assinatura_do_dia`: duas rotas do agente 50 -> 1 chamada, `tipo == "rota_aberta"`, `assinatura == "rota_aberta:50:2026-12-09"`.
- `test_sem_telefone_e_agente_desconhecido_nao_recebem`: agentes 51 e 99 -> nenhuma chamada.
- `test_modo_teste_repassa_modo_teste`: `avisar` recebe `modo_teste=True`.
- `test_teto_para_o_lote`: `avisar` devolve `("teto", False)` na 1a -> a 2a nao e chamada, retorno 0.

- [ ] **Step 2: rodar e ver falhar** (`ModuleNotFoundError: avisar_rotas_abertas`).

- [ ] **Step 3: implementar `avisar_rotas_abertas.py`**
  - Cabecalho igual ao de `finalizar_rotas_entregues.py` (sys.path, stdout UTF-8, `_carregar_config`, logging em `dados/avisar_rotas_abertas.log`, argparse `--modo-teste`).
  - Filtro da Vuupt: `start_at >= hoje - 4 dias 00:00:00` e `< hoje + 1 dia` (folga do UTC); a janela de verdade e `hoje - DIAS_DE_LEMBRETE <= data_local < hoje`.
  - Rota encerrada = status em `{"finished", "canceled"}`; servico fechado = `{"done", "canceled", "cancelled"}`; codigo sem o `#`.
  - `_motoristas_por_agente()`: `SELECT agent_id, nome, telefone FROM motoristas WHERE ativo = 1 AND agent_id IS NOT NULL` via `nucleo.banco.conectar()`.
  - `main`: sem trava e sem modo teste -> log "DESLIGADO" e 0. Em modo teste sem trava, loga o texto de cada um sem chamar `avisar`. Entre envios `dormir(random.uniform(5, 15))`. Situacao `teto` ou `canal_em_pausa` interrompe. Log por motorista (`nome`, rotas, situacao) e linha final com totais.

- [ ] **Step 4: rodar as duas suites e ver passar; `py -3.11 -m py_compile` nos dois scripts.**

### Task 3: timers e mapa

**Files:**
- Create: `infra/stokki-finalizar-rotas-entregues-1h.timer` (`OnCalendar=*-*-* 01:00:00`, `Unit=stokki-finalizar-rotas-entregues.service`, demais linhas iguais ao timer das 23h30)
- Create: `infra/stokki-avisar-rotas-abertas.service` (copia do service do finalizar, trocando descricao e script)
- Create: `infra/stokki-avisar-rotas-abertas.timer` (`OnCalendar=*-*-* 04:00:00`)
- Modify: `MAPA_DO_SISTEMA.txt` (linha do indice "Rota entregue que ficou aberta", descricao do `finalizar_rotas_entregues.py`, entrada nova do `avisar_rotas_abertas.py`, lista de timers)

- [ ] **Step 1:** criar os tres arquivos de unit.
- [ ] **Step 2:** atualizar o mapa (so as linhas desta feature).
- [ ] **Step 3:** rodar os dois scripts locais com `--modo-teste` e conferir que so listam.

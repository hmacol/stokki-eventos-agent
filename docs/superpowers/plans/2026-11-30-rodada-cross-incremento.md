# Rodada Cross + incremento das 19:40: plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Às 19:40, avançar o Cross na Stokki, encaixar nas rotas só os pedidos Cross em "Aguardando Transportador" e avisar o Hugo no WhatsApp quantos entraram e quantos ficaram pendentes.

**Architecture:** Um orquestrador novo (`roteirizacao/rodada_cross_incremento.py`) chama, no mesmo processo, `conferir_cross_diario.rodar` (extraído do `main`), lista a seleção na Stokki e chama `incrementar_rotas.main(so_codigos=...)`, que passa a devolver o resultado por pedido. O texto e o envio moram em `notificar_whatsapp.py`.

**Tech Stack:** Python 3.11, unittest, systemd (timer na VPS), OpenWA via `notificar_whatsapp.despachar`.

**Spec:** `docs/superpowers/specs/2026-11-30-rodada-cross-incremento-design.md`

## Global Constraints

- Sem `so_codigos`, `incrementar_rotas.main` se comporta exatamente como hoje (os testes existentes passam sem mudar asserção).
- Seleção casa o código exato normalizado (`nucleo.normalizacao.normalizar_codigo`); reentrega (`-R1`) não entra.
- O filtro da seleção roda logo depois de `listar_pool_not_assigned`, antes de pausados/dia fixo/área.
- `--modo-teste`: Cross sem `--confirmar`, incremento em modo teste, WhatsApp em modo teste.
- Comentários e logs sem acento nos arquivos que já seguem esse padrão (`stokki/`, `notificar_whatsapp.py`).
- Sem commit/push/deploy sem pedido do Hugo. Timer só é habilitado depois de uma rodada `--modo-teste` na VPS.

## Review Focus

- Seleção vazia (nenhum Cross em Aguardando Transportador): não chama o incremento, não manda mensagem, exit 0.
- Stokki fora do ar no avanço ou na listagem: mensagem diz o erro, exit 1, incremento não roda às cegas no pool inteiro.
- Incremento sem rota enviada nem rascunho aberto (RuntimeError de hoje): todos os selecionados viram pendentes com esse motivo e a mensagem sai.
- Pedido selecionado que já está em rota/rascunho: não conta como pendente nem como "entrou".
- Lista longa de pendentes: mensagem corta os códigos (15) e diz quantos faltam.

---

### Task 1: `incrementar_rotas.main` aceita seleção e devolve o resultado

**Files:**
- Modify: `roteirizacao/incrementar_rotas.py` (`main`, CLI)
- Modify: `roteirizacao/test_incrementar_rotas.py` (`_rodar` aceita `so_codigos`, guarda `self.resultado`)
- Test: `roteirizacao/test_incrementar_rotas_so_codigos.py`

**Interfaces:**
- Produces: `main(modo_teste: bool = False, so_codigos: set[str] | None = None) -> dict` com
  `{"selecionados": int, "em_rota": [codigo], "em_rascunho": [codigo], "ja_em_rota": [codigo], "pendentes": [{"codigo": str, "motivo": str}], "erro": str | None}`.
  Códigos como vêm do pool (`s["code"]`). `so_codigos` no formato `PS-123`.
- CLI: `--codigos PS-1 PS-2 ...`.

- [ ] Testes (falhando): só o selecionado chega ao dia fixo e ao rascunho; reentrega fora; órfão vira pendente "sem rota com espaco"; já em rascunho vai em `ja_em_rota`; sem rota nem rascunho → `erro` e pendentes; `so_codigos=None` → `selecionados == 2`.
- [ ] Implementar: filtro no topo; dicionário `destinos` por id preenchido nos pontos de saída; `_montar_resultado`.
- [ ] `py -3.11 -m unittest roteirizacao.test_incrementar_rotas roteirizacao.test_incrementar_rotas_prontidao roteirizacao.test_incrementar_rotas_so_codigos` → OK.

### Task 2: `conferir_cross_diario.rodar`

**Files:**
- Modify: `stokki/conferir_cross_diario.py`
- Test: `stokki/test_conferir_cross_diario.py`

**Interfaces:**
- Produces: `rodar(confirmar: bool, sessao=None) -> dict` com `{"abertos": int, "avancados": int, "falhas": int}`; `embarcadores_cross() -> list[dict]` (público; cada um com `stkkc`, `apelido`, `codigo_xd`). `main()` continua saindo 1 se houve falha.

- [ ] Testes: conta avançados/falhas com `cc.executar` mockado; sem `--confirmar` avançados = 0; embarcador sem XD é pulado.
- [ ] Implementar e rodar `py -3.11 -m unittest stokki.test_conferir_cross_diario`.

### Task 3: texto e envio do WhatsApp

**Files:**
- Modify: `notificar_whatsapp.py`
- Test: `test_notificar_whatsapp_cross.py`

**Interfaces:**
- Produces: `texto_cross_incremento(cross: dict, incremento: dict | None, agora: datetime | None = None, modo_teste: bool = False) -> str` ("" quando não há nada a dizer); `avisar_cross_incremento(cross, incremento, config, modo_teste=False, **kw) -> str` (origem `cross_incremento`, grupo `grupo_resumo_email_id`; sem grupo → `"desligado"`; texto vazio → `"nao_relevante"`).
- `cross` pode trazer `"erro"`; `incremento` pode ser `None` (não rodou).

- [ ] Testes: texto do exemplo do desenho; nada a dizer → ""; erro da Stokki; erro do incremento; mais de 15 pendentes corta.
- [ ] Implementar e rodar `py -3.11 -m unittest test_notificar_whatsapp_cross test_notificar_whatsapp`.

### Task 4: orquestrador, unit, timer e mapa

**Files:**
- Create: `roteirizacao/rodada_cross_incremento.py`, `infra/stokki-cross-incremento.service`, `infra/stokki-cross-incremento.timer`
- Modify: `MAPA_DO_SISTEMA.txt`
- Test: `roteirizacao/test_rodada_cross_incremento.py`

**Interfaces:**
- Consumes: Task 1, 2, 3.
- Produces: `codigos_aguardando(sessao, embarcadores) -> set[str]`; `rodar(modo_teste: bool) -> int` (0 ok, 1 erro de Stokki/incremento).

- [ ] Testes: os cinco itens do Review Focus que cabem aqui (seleção vazia, Stokki fora, erro do incremento → exit 1, falha de pedido no Cross → exit 0, modo teste repassado).
- [ ] Implementar; unit `Type=oneshot`, `User=www-data`, `WorkingDirectory=/opt/stokki-eventos/roteirizacao`, `OnFailure=stokki-alerta-falha@%n.service`; timer `*-*-* 19:40:00`.
- [ ] Atualizar o mapa (tabela de horários e lista de arquivos).
- [ ] Rodar todos os testes das Tasks 1 a 4.

### Task 5 (com o OK do Hugo): deploy e prova

- [ ] Commit, push, PR; deploy (`vps_ops.py deploy --units`), sem habilitar o timer.
- [ ] `rodada_cross_incremento.py --modo-teste` na VPS como www-data; mostrar a saída ao Hugo.
- [ ] Habilitar `stokki-cross-incremento.timer`; tirar `OnCalendar=Mon..Fri 19:50` do timer do importador (backup do arquivo; `daemon-reload` sem `restart` do timer, que dispara a unit na hora) e conferir com `systemctl list-timers`.
- [ ] Conferir a 1ª rodada real (skill conferir-rodada).

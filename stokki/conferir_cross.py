# -*- coding: utf-8 -*-
"""
stokki/conferir_cross.py -- leva pedido Cross (Quatro Estrelas, 1 item XD) de
"Aberto" ate "Aguardando Transportador" na area de operador da Stokki, pelos
mesmos passos de um operador (provado em 22/11 no PS-44696):

  1. Aberto        -> Em separacao : Selecao de Pedidos por Lista, operador
                                     Recebimentofrio01, "Iniciar separacao por lista"
  2. Em separacao  -> Em Conferencia: Estacao de Conferencia 1, search do pedido e
                                     "Sim" em "finalizar a separacao por lista"
  3. Em Conferencia-> Aguardando Transportador: search abre a conferencia; digitar o
                                     SKU XD + Enter embala o item; "Pular Impressao" nos
                                     dialogos de DANFE; "Fechar e Imprimir" (packaging/store)

Retoma pela situacao atual do pedido (idempotente: Aguardando Transportador e
pulado). Para no primeiro erro. A conferencia fica no nome do usuario da conta
provider (ClaudeIA). Nada e impresso (sempre "Pular Impressao").

Guardas (para se nao bater): cliente Quatro Estrelas na linha/na conferencia,
quantidade de produtos = 1 e SKU na tela = o esperado.

Rodar na VPS, como www-data (entra na fila da conta provider):
    sudo -u www-data venv/bin/python stokki/conferir_cross.py --cliente dourado --pedidos 44717 44755-44803            # so mostra o plano
    sudo -u www-data venv/bin/python stokki/conferir_cross.py --cliente dourado --pedidos 44717 44755-44803 --confirmar
Clientes (PERFIS): qe = Quatro Estrelas (XDQUATROESTRELAS), dourado = Laticinios Dourado (XDDOURADO).
"""
import argparse
import re
import sys
from pathlib import Path

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import yaml  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import TimeoutError as PlaywrightTimeout  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from stokki import avancar_cross as ac  # noqa: E402
from stokki import estacao_impressao as ei  # noqa: E402
from stokki.sessao_uso import na_vez_da_provider  # noqa: E402

URL_CONFERENCIA = f"{ei.BASE_URL}/pt-br/provider/operation/order/packaging"
FINAL = "Aguardando Transportador"
# perfil por cliente Cross: SKU XD, texto da coluna Cliente na Selecao (truncada) e do cartao na conferencia
PERFIS = {
    "qe": {"sku": "XDQUATROESTRELAS", "linha": "COMERCIO DE CER", "conferencia": "QUATRO ESTRELAS"},
    "dourado": {"sku": "XDDOURADO", "linha": "LATICINIOS DOUR", "conferencia": "DOURADO"},
}
PERFIL: dict = dict(PERFIS["qe"])   # main() troca conforme --cliente


class Parar(Exception):
    pass


class NaoECross(Parar):
    """Pedido de armazenagem (itens de verdade, nenhum SKU XD): nao e Cross, fica como esta."""


SEM_XD = 2   # retorno de executar(): parou num pedido de armazenagem; nao e sucesso (0) nem falha (1)


# texto "Quantidade embalada: k de N" da tela de conferencia ('' quando some)
_JS_CONTADOR = "() => (document.body.innerText.match(/Quantidade embalada:\\s*\\d+\\s*de\\s*\\d+/) || [''])[0]"


def _situacao(page, pid: int) -> str:
    """Situacao do pedido; no Dourado a pagina cola um rotulo depois dela ("Aberto Entrega Expressa")."""
    s = ac.situacao_do_pedido(page, pid)
    for conhecida in (FINAL, "Em separação", "Em Conferência", "Aberto"):
        if s.startswith(conhecida):
            return conhecida
    return s


def _abrir_conferencia(page, pid: int) -> None:
    """Abre a Estacao de Conferencia 1 e busca o pedido (Enter)."""
    page.goto(URL_CONFERENCIA, wait_until="domcontentloaded", timeout=45_000)
    ei._aguardar_pagina_acalmar(page)
    sel = page.locator("#select_packing_station")
    if sel.count():
        alvo = next((o.strip() for o in sel.locator("option").all_inner_texts() if "Conferência 1" in o), None)
        if alvo:
            sel.select_option(label=alvo)
    busca = page.locator("#input_search:visible").first
    if not busca.count():
        raise Parar("campo de busca da conferencia nao visivel")
    busca.fill(f"#PS-{pid}")
    busca.press("Enter")
    # segue assim que aparece o dialogo "finalizar separacao" ou a tela da conferencia
    alvo = page.locator("#btn_picking_list:visible").or_(page.get_by_placeholder(re.compile("c.digo do produto", re.I)))
    try:
        alvo.first.wait_for(state="visible", timeout=15_000)
    except PlaywrightTimeout:
        pass   # os guardas de quem chamou dizem o que faltou
    page.wait_for_timeout(500)


def _checar_sku(page, pid: int) -> None:
    """Antes de iniciar a separacao: o pedido so pode ter o SKU XD do perfil (nenhum outro XD).
    Le a pagina do pedido que _situacao() acabou de abrir (nao recarrega)."""
    texto = page.inner_text("body").upper()
    xds = set(re.findall(r"XD[A-Z0-9\-]+", texto))
    # so e armazenagem se a tabela de itens carregou (#ITM-n); pagina sem itens segue parando com alarme
    if not xds and "#ITM-" in texto:
        raise NaoECross("pedido de armazenagem (itens na pagina, nenhum SKU XD): nao e Cross, fica como esta")
    if xds != {PERFIL["sku"]}:
        raise Parar(f"SKU XD na pagina do pedido {sorted(xds)} != {{{PERFIL['sku']}}}")


def _fase1_separacao(page, pid: int) -> None:
    page.goto(ac.URL_PICKING, wait_until="domcontentloaded", timeout=45_000)
    ei._aguardar_pagina_acalmar(page)
    for seletor in ("#btn_option_order", "#btn_order"):
        btn = page.locator(seletor).first
        try:
            btn.wait_for(state="visible", timeout=4000)
            btn.click()
        except PlaywrightTimeout:
            pass
    page.wait_for_timeout(500)
    campo = page.locator("input:visible:not([type=hidden]):not([type=checkbox])").first
    if not campo.count():
        raise Parar("campo do filtro de pedido unico nao encontrado")
    campo.fill(f"#PS-{pid}")
    campo.press("Enter")
    page.locator("tr", has_text=f"PS-{pid}").first.wait_for(state="visible", timeout=15_000)
    linhas = [tr for tr in page.locator("tr").all() if f"PS-{pid}" in (tr.inner_text() or "")]
    if len(linhas) != 1:
        raise Parar(f"filtro devolveu {len(linhas)} linha(s) para PS-{pid}")
    celulas = [" ".join(c.split()) for c in linhas[0].locator("td").all_inner_texts()]
    print("   linha da selecao:", celulas)
    if PERFIL["linha"] not in " ".join(celulas).upper():
        raise Parar(f"cliente da linha nao bate com o perfil ({PERFIL['linha']})")
    # a coluna "Quantidade de Produtos" e a quantidade do item XD (= volumes da NF), nao o numero de linhas;
    # "um unico item" ja foi garantido por _checar_sku (so o XD do perfil na pagina do pedido)
    page.get_by_text("Selecionar Operador da Tarefa").first.click()
    seletor = page.locator('button[data-id="select_operator"]').first
    seletor.wait_for(state="visible", timeout=15_000)
    seletor.click()
    opcao = page.locator(".dropdown-menu.show").get_by_text(ac.OPERADOR_PADRAO, exact=True)
    opcao.first.wait_for(state="visible", timeout=5000)
    if opcao.count() != 1:
        raise Parar(f"operador '{ac.OPERADOR_PADRAO}' nao achado exatamente 1 vez ({opcao.count()})")
    opcao.first.click()
    page.keyboard.press("Escape")
    page.wait_for_function("() => { const b = document.querySelector('#btn_next_operator'); return b && !b.disabled; }",
                           timeout=5000)
    page.locator("#btn_next_operator").first.click()
    # sinal de sucesso da Stokki; a situacao e conferida em seguida por executar()
    page.get_by_text("Separação iniciada!").first.wait_for(state="visible", timeout=45_000)


def _fase2_finalizar_separacao(page, pid: int) -> None:
    _abrir_conferencia(page, pid)
    sim = page.locator("#btn_picking_list:visible")
    if sim.count() != 1:
        raise Parar("dialogo 'finalizar separacao por lista' nao apareceu")
    try:   # espera a resposta do envio em vez de 8 s fixos (sair da pagina antes cortaria o envio)
        with page.expect_response(lambda r: r.request.method == "POST", timeout=20_000):
            sim.click()
    except PlaywrightTimeout:
        pass   # nao vi o POST: ja esperei 20 s; a situacao lida a seguir decide
    page.wait_for_timeout(1000)


def _fase3_conferir(page, pid: int) -> None:
    _abrir_conferencia(page, pid)
    corpo = page.inner_text("body").upper()
    if PERFIL["conferencia"] not in corpo:
        raise Parar(f"cartao do cliente na conferencia nao bate com o perfil ({PERFIL['conferencia']})")
    skus = set(re.findall(r"SKU:\s*([A-Z0-9\-]+)", corpo))
    campo = page.get_by_placeholder(re.compile("c.digo do produto", re.I)).first
    if not skus and re.search(r"\d+ ITE(M|NS) EMBALADO", corpo):
        total = 0   # retomada: tudo ja embalado, falta so fechar (PS-44970)
        print("   item XD ja embalado: so fechar a conferencia")
    else:
        if skus != {PERFIL["sku"]}:
            raise Parar(f"SKUs na conferencia {sorted(skus)} != {{{PERFIL['sku']}}}")
        m = re.search(r"Quantidade embalada:\s*\d+\s*de\s*(\d+)", page.inner_text("body"))
        total = int(m.group(1)) if m else 1
        print(f"   item XD: {total} unidade(s) a embalar")
    for _ in range(total):   # cada leitura do SKU embala 1 unidade; ao completar a Stokki abre o dialogo de impressao
        try:
            antes = page.evaluate(_JS_CONTADOR)
            campo.fill(PERFIL["sku"])
            campo.press("Enter")
            try:   # segue quando o contador muda ou o dialogo de impressao abre
                page.wait_for_function(
                    "(a) => document.querySelector('.modal.show') || (" + _JS_CONTADOR + ")() !== a",
                    arg=antes, timeout=8000)
            except PlaywrightTimeout:
                pass
            if page.locator(".modal.show").count():
                break
        except PlaywrightError as e:
            if "navigation" in str(e) or "context was destroyed" in str(e):
                break
            raise
    clicou_fechar = False
    for _ in range(40):
        page.wait_for_timeout(1000)
        try:
            pular =page.locator(".modal.show button:visible", has_text="Pular Impressão")
            if page.locator(".modal.show").count():
                if pular.count():
                    pular.first.click()
                    continue
                if "Finalizando embalagem" in page.locator(".modal.show").first.inner_text():
                    continue   # passagem: a Stokki fecha a conferencia sozinha (visto no PS-44774, 8 unidades)
                raise Parar("modal inesperado na conferencia: " + page.locator(".modal.show").first.inner_text()[:200].replace("\n", " "))
            if not clicou_fechar:
                fb = page.get_by_role("button", name=re.compile("Fechar e Imprimir")).first
                if fb.count() and fb.is_enabled():
                    try:
                        fb.click(timeout=3000)
                    except PlaywrightTimeout:
                        continue   # o dialogo da DANFE abriu por cima do botao (PS-44970): a proxima volta trata
                    clicou_fechar = True
                    continue
            break
        except PlaywrightError as e:
            if "navigation" in str(e) or "context was destroyed" in str(e):
                break   # a estacao recarregou: a conferencia fechou (quem confirma e a situacao final)
            raise
    # Em alguns pedidos o "Pular Impressao" ja fecha a conferencia (sem "Fechar e Imprimir"):
    # quem decide se deu certo e a situacao final conferida por executar().


@na_vez_da_provider
def executar(pids: list[int], confirmar: bool) -> int:
    config = yaml.safe_load((_RAIZ / "config.yaml").read_text(encoding="utf-8")) or {}
    usuario, senha = ei._credenciais_provider(config)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = ei._novo_contexto_disfarcado(browser).new_page()
            ei._login_provider(page, usuario, senha)
            for pid in pids:
                situacao = _situacao(page, pid)
                print(f"== PS-{pid}: situacao = {situacao}")
                if situacao == FINAL:
                    continue
                if situacao not in ("Aberto", "Em separação", "Em Conferência"):
                    print(f"PARADO: situacao inesperada em PS-{pid}: {situacao}")
                    return 1
                if not confirmar:
                    if situacao == "Aberto":
                        try:
                            _checar_sku(page, pid)
                            print("   SKU ok; (sem --confirmar: nada enviado)")
                        except Parar as e:
                            print(f"   ATENCAO: {e}")
                    else:
                        print("   (sem --confirmar: nada enviado)")
                    continue
                try:
                    if situacao == "Aberto":
                        _checar_sku(page, pid)
                        _fase1_separacao(page, pid)
                        situacao = _situacao(page, pid)
                        print(f"   apos fase 1: {situacao}")
                    if situacao == "Em separação":
                        _fase2_finalizar_separacao(page, pid)
                        situacao = _situacao(page, pid)
                        print(f"   apos fase 2: {situacao}")
                    if situacao == "Em Conferência":
                        _fase3_conferir(page, pid)
                        situacao = _situacao(page, pid)
                        print(f"   apos fase 3: {situacao}")
                except NaoECross as e:
                    print(f"   PS-{pid}: {e}")
                    return SEM_XD
                except (Parar, PlaywrightTimeout) as e:
                    print(f"PARADO em PS-{pid}: {str(e)[:300]}")
                    print("print:", ac._print(page, f"{pid}_conferir_parado"))
                    return 1
                if situacao != FINAL:
                    print(f"PARADO: PS-{pid} terminou em '{situacao}', esperado '{FINAL}'.")
                    print("print:", ac._print(page, f"{pid}_conferir_final"))
                    return 1
                print(f"   OK PS-{pid} -> {FINAL}")
        finally:
            browser.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Cross: Aberto -> Aguardando Transportador.")
    ap.add_argument("--cliente", choices=sorted(PERFIS), required=True)
    ap.add_argument("--pedidos", nargs="+", required=True, help="ids (44717) ou faixas (44755-44803)")
    ap.add_argument("--confirmar", action="store_true", help="executa (sem isso so mostra a situacao)")
    a = ap.parse_args()
    PERFIL.update(PERFIS[a.cliente])
    pids: list[int] = []
    for tok in a.pedidos:
        ini, _, fim = tok.replace("PS-", "").partition("-")
        pids.extend(range(int(ini), int(fim or ini) + 1))
    return executar(pids, a.confirmar)


if __name__ == "__main__":
    sys.exit(main())

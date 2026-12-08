# -*- coding: utf-8 -*-
"""
Ensaio ponta a ponta no navegador da pesagem no Conferir Recebimento: pesa 3 unidades, cada uma imprime
pela PONTE de verdade (impressora falsa), cancela uma, derruba a ponte e confere o aviso/Reimprimir.
Painel de verdade (codigo do worktree) com banco TEMPORARIO e config de mentira, porta 8199; ponte em
porta livre. Nada toca producao, Stokki ou impressora real.

Uso (de dentro de painel_agentes/ do worktree):  py -3.11 ensaio_pesagem.py [pasta_dos_prints]
"""
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, ".")
sys.path.insert(0, "..")
import acesso_telas  # noqa: E402
import wms  # noqa: E402
from test_fila_etiquetas_tela import painel_agentes as pa  # noqa: E402
from ponte_galpao import servidor  # noqa: E402

PRINTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None
PORTA = 8199
BASE = f"http://127.0.0.1:{PORTA}"
TOKEN = "token-de-ensaio-0123456789"
CFG = {"painel_agentes": {"usuario": "u", "senha": "s"},
       "wms": {"pilotos": [{"id": 48, "nome": "X", "caixas": True, "etapas": True}]}}

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
for alvo, valor in ((wms, Path(tmp.name) / "dados.db"), (acesso_telas, Path(tmp.name) / "a.db")):
    mock.patch.object(alvo, "DB_PATH", valor).start()
mock.patch.object(pa, "_carregar_config", return_value=CFG).start()
import wms_chegada  # noqa: E402
mock.patch.object(wms_chegada, "estado_do_recebimento", return_value="LIBERADA").start()

import wms_doca  # noqa: E402
conn = wms_doca.conectar()
conn.execute("INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, ean, qtd_por_caixa, "
             "unidade, controla_validade, atualizado_em) VALUES (1, 900, 'QJ001', 'QUEIJO PECA', 'EMB', 48, "
             "'7240001700001', 1, 'KG', 0, 'x')")
conn.execute("INSERT INTO wms_recebimentos (id, id_stokki, codigo, embarcador, estado, lido_em, atualizado_em) "
             "VALUES (1, 5001, '#PE-5001', 'EMB', 'ESPERADO', '2026-12-08 10:00:00', '2026-12-08 10:00:00')")
conn.execute("INSERT INTO wms_recebimento_itens (id, recebimento_id, linha, descricao, qtd_embalagem, qtd_un, "
             "produto_id) VALUES (10, 1, 1, 'QUEIJO PECA', 1, 25, 1)")
conn.commit()
wms.definir_pesagem(conn, 1, True, 0.5, 5)
ANA = wms.criar_operador(conn, "Ana", "1111")
conn.close()

impressas = []
cfg_ponte = servidor.validar_config({"porta": 0, "token": TOKEN, "impressora": "Elgin Falsa", "origens": [BASE]})
ponte = servidor.criar_servidor(cfg_ponte, imprimir=lambda caminho, nome: impressas.append(Path(caminho).read_bytes()[:4]))
PORTA_PONTE = ponte.server_address[1]
threading.Thread(target=ponte.serve_forever, daemon=True).start()

pa.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False, TEMPLATES_AUTO_RELOAD=True)
threading.Thread(target=lambda: pa.app.run(host="127.0.0.1", port=PORTA, use_reloader=False, threaded=True),
                 daemon=True).start()
time.sleep(1.5)


def cookie(nivel):
    c = pa.app.test_client()
    with c.session_transaction() as s:
        s["nivel_acesso"] = nivel
        s["usuario"] = "ensaio-" + nivel
    ck = c.get_cookie(pa.app.config.get("SESSION_COOKIE_NAME", "session"))
    return {"name": ck.key, "value": ck.value, "url": BASE}


from playwright.sync_api import sync_playwright  # noqa: E402

erros, falhas = [], []


def conferir(cond, texto):
    print(("  ok   " if cond else "  FALHA") + " " + texto)
    if not cond:
        falhas.append(texto)


with sync_playwright() as p:
    nv = p.chromium.launch()
    ctx = nv.new_context(viewport={"width": 420, "height": 900})
    ctx.add_cookies([cookie("galpao")])
    ctx.add_init_script(
        "try{localStorage.setItem('wms_ponte_url','http://127.0.0.1:%d');localStorage.setItem('wms_ponte_token','%s')}"
        "catch(e){}" % (PORTA_PONTE, TOKEN))
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: erros.append(str(e)))
    pg.on("dialog", lambda d: d.accept())

    def shot(nome):
        if PRINTS:
            PRINTS.mkdir(parents=True, exist_ok=True)
            pg.screenshot(path=str(PRINTS / (nome + ".png")), full_page=True)

    pg.goto(BASE + "/wms")
    pg.wait_for_timeout(800)
    st = pg.evaluate("""async ([id, pin]) => (await fetch('/api/wms/operador/entrar', {method:'POST',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify({operador_id:id, pin:pin})})).status""",
                     [ANA["id"], "1111"])
    conferir(st == 200, "operador entrou")
    pg.reload()
    pg.wait_for_timeout(600)

    print("NAVEGACAO")
    pg.click('[data-ir="receberHub"]')
    pg.wait_for_timeout(500)
    pg.click('[data-ir="receber"]')
    pg.wait_for_selector('[data-rec="1"]', timeout=5000)
    pg.click('[data-rec="1"]')
    pg.wait_for_selector("[data-pesar]", timeout=5000)
    conferir(pg.locator("[data-pesar]").count() == 1, "item com 'Pesar e etiquetar'")
    pg.wait_for_function("document.querySelector('#ponte-estado') && document.querySelector('#ponte-estado').textContent.length > 0",
                         timeout=5000)
    conferir("fora do ar" not in pg.inner_text("#ponte-estado").lower(), "ponte detectada: " + pg.inner_text("#ponte-estado"))
    shot("1-tela")

    def pesar(txt):
        pg.fill("#rec-peso-0", txt)
        pg.dispatch_event("#rec-peso-0", "input")
        pg.click("[data-pesar]")

    print("PESAR 3 UNIDADES")
    for peso in ("1,25", "2,10", "0,80"):
        antes = len(impressas)
        pesar(peso)
        for _ in range(40):
            if len(impressas) > antes:
                break
            pg.wait_for_timeout(150)
        pg.wait_for_timeout(700)
        conferir(len(impressas) == antes + 1, f"{peso} kg imprimiu pela ponte (PDF recebido: {impressas[-1:] }")
    conferir(all(b == b"%PDF" for b in impressas), "todas as impressoes eram PDF")
    shot("2-tres-pesadas")
    corpo = pg.inner_text("body")
    conferir("1,250" in corpo and "2,100" in corpo and "0,800" in corpo, "tela lista as 3 pesadas")

    print("FORA DA FAIXA")
    antes = len(impressas)
    pesar("9")
    pg.wait_for_timeout(700)
    conferir(len(impressas) == antes, "peso fora da faixa nao imprime")

    print("CANCELAR UMA")
    if pg.locator("[data-cancelar-pesada]").count():
        pg.locator("[data-cancelar-pesada]").first.click()
        pg.wait_for_timeout(800)
        conferir(pg.locator("[data-cancelar-pesada]").count() == 2, "sobraram 2 pesadas")
    else:
        conferir(False, "botao cancelar pesada nao existe")

    print("PONTE FORA DO AR")
    ponte.shutdown()
    ponte.server_close()
    pesar("1,00")
    pg.wait_for_timeout(4000)
    corpo = pg.inner_text("body")
    conferir("NÃO impressa" in corpo or "nao impressa" in corpo.lower() or "não impressa" in corpo.lower(),
             "avisa etiqueta nao impressa")
    conferir(pg.locator("[data-reimprimir]").count() >= 1, "oferece Reimprimir")
    shot("3-ponte-fora")

print("\nerros de pagina:", erros or "nenhum")
print("FALHAS:", falhas or "nenhuma")
sys.exit(1 if (falhas or erros) else 0)

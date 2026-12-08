# -*- coding: utf-8 -*-
"""
Tela da pesagem no Conferir Recebimento (wms.html).

A logica (ler peso, validar faixa, pesar -> imprimir -> marcar, trava de toque duplo, uuid da tentativa)
fica num bloco JS puro entre `// <pesada-puro>` e `// </pesada-puro>`: aqui ele roda de verdade no Node,
com dependencias falsas. O resto (HTML/ligacoes) e conferido pelo HTML servido.

    py -3.11 -m unittest test_wms_pesada_tela   (de dentro de painel_agentes/)
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_AQUI = Path(__file__).parent
for _p in (_AQUI.parent, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_wms_doca_tela import Base  # noqa: E402

HTML = _AQUI / "templates" / "wms.html"

ROTEIRO = r"""
const fs = require('fs'), vm = require('vm');
const html = fs.readFileSync(process.argv[2], 'utf8');
const m = html.match(/\/\/ <pesada-puro>([\s\S]*?)\/\/ <\/pesada-puro>/);
if (!m) { console.log(JSON.stringify({sem_bloco: true})); process.exit(0); }
const P = vm.runInNewContext(m[1] + '\n;PesadaTela', {});
const out = {};
const tenta = async (f) => { try { return { ok: await f() }; } catch (e) { return { erro: String(e.message || e) }; } };
(async () => {
  out.lerPeso = ['1,25', '1.25', ' 2 ', '0,005', '12', '', 'abc', '0', '0,000', '-1', '1,2,3', '1e3', '1,2345', null, undefined, '1 kg']
    .map((t) => P.lerPeso(t));
  out.faixa = [P.validarFaixa(1, 0.5, 5), P.validarFaixa(0.5, 0.5, 5), P.validarFaixa(5, 0.5, 5),
    P.validarFaixa(0.3, 0.5, 5), P.validarFaixa(5.5, 0.5, 5), P.validarFaixa(99, null, null), P.validarFaixa(99, undefined, undefined)];
  out.kg = [P.formatarKg(1.25), P.formatarKg(12), P.formatarKg(0.05)];

  const mk = (over) => {
    const log = [];
    const deps = Object.assign({
      postPesada: async (e) => { log.push('post'); return { serial: 'C0000001', impressao_id: 7, pdf_url: '/api/wms/pesadas/pdf/7', item: { quantidade: e.peso_kg, caixas: 1 } }; },
      buscarPdf: async (u) => { log.push('pdf:' + u); return new Uint8Array([37, 80, 68, 70]); },
      enviarPonte: async (b) => { log.push('ponte:' + b.length); },
      marcarImpresso: async (id) => { log.push('marcar:' + id); },
    }, over || {});
    return { log, deps };
  };

  let t = mk();
  const r1 = await P.pesarEImprimir(t.deps, { peso_kg: 1.25, uuid: 'u1' });
  out.sucesso = { log: t.log, impresso: r1.impresso, erro: r1.erroImpressao, serial: r1.res.serial };

  t = mk({ enviarPonte: async () => { t.log.push('ponte'); throw new Error('Ponte fora do ar'); } });
  const r2 = await P.pesarEImprimir(t.deps, { peso_kg: 2, uuid: 'u2' });
  out.ponte_falha = { log: t.log, impresso: r2.impresso, erro: r2.erroImpressao, serial: r2.res.serial };

  t = mk({ postPesada: async () => { t.log.push('post'); throw new Error('Peso fora da faixa'); } });
  out.post_falha = { log: t.log, ...(await tenta(() => P.pesarEImprimir(t.deps, { peso_kg: 9, uuid: 'u3' }))) };

  t = mk({ marcarImpresso: async () => { t.log.push('marcar'); throw new Error('rede'); } });
  const r4 = await P.pesarEImprimir(t.deps, { peso_kg: 1, uuid: 'u4' });
  out.marcar_falha = { impresso: r4.impresso, erro: r4.erroImpressao };

  t = mk();
  const r5 = await P.reimprimir(t.deps, { impressao_id: 9, pdf_url: '/api/wms/pesadas/pdf/9' });
  out.reimprimir_ok = { log: t.log, impresso: r5.impresso };
  t = mk({ enviarPonte: async () => { throw new Error('sem papel'); } });
  const r6 = await P.reimprimir(t.deps, { impressao_id: 9, pdf_url: '/api/wms/pesadas/pdf/9' });
  out.reimprimir_falha = { impresso: r6.impresso, erro: r6.erroImpressao };

  let chamadas = 0; let solta;
  const lenta = P.executarUma(() => { chamadas++; return new Promise((res) => { solta = res; }); });
  const a = lenta(); const b = lenta(); const c = lenta();
  solta('x'); await a;
  const d = lenta(); solta('y'); await d;
  out.trava = { chamadas, segundaIgnorada: (await b) === undefined && (await c) === undefined };

  const est = {}; let n = 0; const gerar = () => 'uuid-' + (++n);
  const u1 = P.uuidDaTentativa(est, 3, gerar); const u2 = P.uuidDaTentativa(est, 3, gerar);
  const outro = P.uuidDaTentativa(est, 4, gerar);
  P.limparUuid(est, 3);
  const u3 = P.uuidDaTentativa(est, 3, gerar);
  out.uuid = { mesmo: u1 === u2, outroItemDiferente: outro !== u1, novoDepoisDeLimpar: u3 !== u1 };
  console.log(JSON.stringify(out));
})();
"""


class LogicaPura(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if not node:
            raise unittest.SkipTest("node nao instalado")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        roteiro = Path(tmp.name) / "roteiro.js"
        roteiro.write_text(ROTEIRO, encoding="utf-8")
        r = subprocess.run([node, str(roteiro), str(HTML)], capture_output=True, text=True, encoding="utf-8",
                           timeout=60)
        if r.returncode != 0:
            raise AssertionError("node falhou: " + r.stderr[-800:])
        cls.out = json.loads(r.stdout)

    def setUp(self):
        self.assertNotIn("sem_bloco", self.out, "bloco // <pesada-puro> ausente no wms.html")

    def test_ler_peso(self):
        esperado = [1.25, 1.25, 2, 0.005, 12, None, None, None, None, None, None, None, None, None, None, None]
        self.assertEqual(self.out["lerPeso"], esperado)

    def test_validar_faixa(self):
        ok = ""
        self.assertEqual(self.out["faixa"][:3], [ok, ok, ok])           # limites incluidos
        self.assertIn("0,500", self.out["faixa"][3])
        self.assertIn("5,000", self.out["faixa"][4])
        self.assertEqual(self.out["faixa"][5:], [ok, ok])                # sem faixa, qualquer peso

    def test_formatar_kg(self):
        self.assertEqual(self.out["kg"], ["1,250 kg", "12,000 kg", "0,050 kg"])

    def test_pesar_e_imprimir_na_ordem_certa(self):
        o = self.out["sucesso"]
        self.assertEqual(o["log"], ["post", "pdf:/api/wms/pesadas/pdf/7", "ponte:4", "marcar:7"])
        self.assertTrue(o["impresso"])
        self.assertEqual(o["serial"], "C0000001")

    def test_ponte_fora_do_ar_mantem_a_pesada_e_marca_nao_impressa(self):
        o = self.out["ponte_falha"]
        self.assertEqual(o["log"], ["post", "pdf:/api/wms/pesadas/pdf/7", "ponte"])   # nao marcou impresso
        self.assertFalse(o["impresso"])
        self.assertIn("Ponte fora do ar", o["erro"])
        self.assertEqual(o["serial"], "C0000001")                                       # a pesada existe

    def test_erro_do_servidor_na_pesada_nao_imprime_nada(self):
        o = self.out["post_falha"]
        self.assertEqual(o["log"], ["post"])
        self.assertIn("fora da faixa", o["erro"])

    def test_falha_so_em_marcar_impresso_nao_vira_reimpressao(self):
        o = self.out["marcar_falha"]
        self.assertTrue(o["impresso"])      # a etiqueta saiu; so o aviso ao servidor falhou

    def test_reimprimir_nao_cria_pesada(self):
        self.assertEqual(self.out["reimprimir_ok"]["log"], ["pdf:/api/wms/pesadas/pdf/9", "ponte:4", "marcar:9"])
        self.assertTrue(self.out["reimprimir_ok"]["impresso"])
        self.assertFalse(self.out["reimprimir_falha"]["impresso"])
        self.assertIn("sem papel", self.out["reimprimir_falha"]["erro"])

    def test_toque_duplo_executa_uma_vez(self):
        self.assertEqual(self.out["trava"]["chamadas"], 2)       # 3 toques seguidos = 1; depois de soltar, +1
        self.assertTrue(self.out["trava"]["segundaIgnorada"])

    def test_uuid_da_tentativa_se_repete_ate_limpar(self):
        self.assertEqual(self.out["uuid"], {"mesmo": True, "outroItemDiferente": True, "novoDepoisDeLimpar": True})


class HtmlDaTela(Base):
    """O que o HTML servido precisa trazer pra pesagem funcionar (ligacoes, chaves do navegador)."""

    def setUp(self):
        super().setUp()
        self.entrar("galpao")
        self.html = self.cliente.get("/wms").get_data(as_text=True)

    def test_pagina_traz_bloco_puro_e_ligacoes(self):
        for trecho in ("// <pesada-puro>", "// </pesada-puro>", "data-pesar=", "rec-peso-", "data-reimprimir=",
                       "data-cancelar-pesada=", "wms_ponte_url", "wms_ponte_token", "/pesada", "/pesadas/impresso",
                       "it.pesar_entrada"):
            self.assertIn(trecho, self.html, trecho)

    def test_cadastro_do_produto_traz_a_marca_pesar_na_entrada(self):
        for trecho in ("chk-pesar", "inp-pmin", "inp-pmax", "/pesagem", "Pesar na entrada"):
            self.assertIn(trecho, self.html, trecho)

    def test_marca_pesar_so_aparece_pra_quem_administra(self):
        bloco = re.search(r"S\.podeAdministrar \? `[^`]*chk-pesar", self.html, re.S)
        self.assertIsNotNone(bloco, "chk-pesar precisa estar dentro do bloco S.podeAdministrar")

    def test_pesada_repetida_entra_na_lista_e_peso_novo_troca_o_uuid(self):
        """Revisao final 08/12 (1 e 2): sem isso a pesada refeita fica sem Cancelar/Reimprimir e o uuid antigo gruda."""
        self.assertIn("some((x) => x.serial === r.res.serial)", self.html)
        self.assertNotIn("if (!r.res.duplicado) (it.pesadas", self.html)
        self.assertRegex(self.html, r"addEventListener\('input', \(\) => \{ PesadaTela\.limparUuid\(ctx\.pesadaUuid, i\)")

    def test_scripts_da_pagina_tem_sintaxe_valida(self):
        """Erro de sintaxe no wms.html derruba a tela inteira do galpao: confere cada <script> com node --check."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node nao instalado")
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", self.html, re.S)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as pasta:
            for n, corpo in enumerate(scripts):
                arq = Path(pasta) / f"s{n}.js"
                arq.write_text(corpo, encoding="utf-8")
                r = subprocess.run([node, "--check", str(arq)], capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(r.returncode, 0, f"script {n}: {r.stderr[:600]}")

    def test_checagem_de_sintaxe_pega_erro_de_verdade(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node nao instalado")
        with tempfile.TemporaryDirectory() as pasta:
            arq = Path(pasta) / "quebrado.js"
            arq.write_text("const a = (1 + ;", encoding="utf-8")
            self.assertNotEqual(subprocess.run([node, "--check", str(arq)], capture_output=True).returncode, 0)

    def test_token_da_ponte_so_no_navegador_nunca_no_html_do_servidor(self):
        self.assertNotRegex(self.html, r"X-Token['\"]?\s*:\s*['\"][A-Za-z0-9_\-]{16,}")

    def test_conferencia_cega_continua_sem_mostrar_esperado_na_pesada(self):
        bloco = re.search(r"const pesadaHtml = .*?\n  \};", self.html, re.S)
        self.assertIsNotNone(bloco, "pesadaHtml ausente")
        self.assertNotIn("qtd_un", bloco.group(0))


if __name__ == "__main__":
    unittest.main()

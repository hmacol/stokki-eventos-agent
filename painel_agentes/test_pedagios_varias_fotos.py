# -*- coding: utf-8 -*-
"""
Tela /financeiro/pedagios com despesas somadas (Hugo, 07/12): um lancamento com varios
recibos mostra uma miniatura por foto, o valor/pedido de cada um e serve a foto N em
/financeiro/pedagios/<id>/foto?n=N. Lancamento ainda RECEBENDO (faltam fotos) nao aparece.

    py -3.11 -m unittest test_pedagios_varias_fotos   (de dentro de painel_agentes/)
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from nucleo import banco, operacao  # noqa: E402

import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("painel_agentes_app", _AQUI / "painel_agentes.py")
painel_agentes = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = painel_agentes
_spec.loader.exec_module(painel_agentes)


class TestPedagiosVariasFotos(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.pasta = Path(self._tmp.name)
        db = self.pasta / "dados.db"
        for p in (mock.patch.object(banco, "DB_PATH", db),
                  mock.patch.object(painel_agentes.acesso_telas, "DB_PATH", db),
                  mock.patch.object(painel_agentes.contadores_menu, "contadores", return_value={})):
            p.start()
            self.addCleanup(p.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        self.rota = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, nome, provedor, agent_id, motorista_nome, status) "
            "VALUES ('2026-12-07', 'R1', 'APP', 7, 'JOAO', 'EM_ROTA')").lastrowid
        self.paradas = [self.conn.execute(
            "INSERT INTO nucleo_paradas (rota_id, ordem, codigo, destinatario_nome, situacao) VALUES (?, ?, ?, ?, 'PENDENTE')",
            (self.rota, i, f"#PS-{i}", f"Cliente {i}")).lastrowid for i in (1, 2)]
        self.conn.commit()
        # arquivos de verdade pra rota servir
        self.fotos = []
        for i in range(1, 4):
            f = self.pasta / f"r{i}.jpg"
            f.write_bytes(f"foto-{i}".encode())
            self.fotos.append(str(f))
        painel_agentes.app.config["TESTING"] = True
        self.cliente = painel_agentes.app.test_client()
        with self.cliente.session_transaction() as sess:
            sess["nivel_acesso"] = "total"
            sess["usuario"] = "teste"

    def _item(self, i, **extra):
        return {"caminho_local": self.fotos[i], "sha256": f"sha{i}", "tamanho_bytes": 7, **extra}

    def _tela(self):
        r = self.cliente.get("/financeiro/pedagios?status=TODOS")
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def test_pedagio_varias_fotos_um_total(self):
        operacao.registrar_despesa(self.conn, self.rota, 7, "u1", "PEDAGIO", [self._item(0), self._item(1), self._item(2)],
                                   valor_total=47.8, capturado_em="2026-12-07 10:00:00")
        item = operacao.listar_pedagios_painel(self.conn, None)[0]
        self.assertEqual([f["ordem"] for f in item["fotos"]], [1, 2, 3])
        html = self._tela()
        self.assertEqual(html.count('class="miniatura"'), 3)
        self.assertIn("3 recibos · um total só", html)
        self.assertIn("recibo 2 de 3", html)
        self.assertIn("47,80", html)
        pid = item["id"]
        for n, esperado in ((1, b"foto-1"), (2, b"foto-2"), (3, b"foto-3"), (None, b"foto-1")):
            r = self.cliente.get(f"/financeiro/pedagios/{pid}/foto" + (f"?n={n}" if n else ""))
            self.assertEqual((r.status_code, r.data), (200, esperado))
        self.assertEqual(self.cliente.get(f"/financeiro/pedagios/{pid}/foto?n=9").data, b"foto-1")   # ordem inexistente: foto do lançamento

    def test_estacionamento_soma_mostra_valor_e_pedido_de_cada_recibo(self):
        operacao.registrar_despesa(self.conn, self.rota, 7, "u2", "ESTACIONAMENTO", [
            self._item(0, valor=18.0, parada_id=self.paradas[0]), self._item(1, valor=22.5, parada_id=self.paradas[1])],
            capturado_em="2026-12-07 10:00:00")
        html = self._tela()
        self.assertEqual(html.count('class="miniatura"'), 2)
        self.assertIn("1. R$ 18,00 · pedido PS-1", html)
        self.assertIn("2. R$ 22,50 · pedido PS-2", html)
        self.assertIn("40,50", html)

    def test_lancamento_recebendo_nao_aparece_e_nao_conta(self):
        operacao.registrar_foto_despesa(self.conn, self.rota, 7, "u3", "PEDAGIO", self._item(0), ordem=1, total=2,
                                        valor_total=10.0, capturado_em="2026-12-07 10:00:00")
        self.assertEqual(operacao.listar_pedagios_painel(self.conn, None), [])
        self.assertEqual(operacao.contar_pedagios_painel(self.conn), {})
        self.assertNotIn('class="miniatura"', self._tela())
        # a última foto fecha: aparece pendente
        operacao.registrar_foto_despesa(self.conn, self.rota, 7, "u3", "PEDAGIO", self._item(1), ordem=2, total=2,
                                        valor_total=10.0, capturado_em="2026-12-07 10:00:00")
        self.assertEqual([p["status"] for p in operacao.listar_pedagios_painel(self.conn, None)], ["PENDENTE"])
        self.assertEqual(operacao.contar_pedagios_painel(self.conn), {"PENDENTE": 1})

    def test_aba_aguardando_fotos_lista_so_o_incompleto_sem_botao_de_revisar(self):
        operacao.registrar_foto_despesa(self.conn, self.rota, 7, "u4", "PEDAGIO", self._item(0), ordem=1, total=3,
                                        valor_total=30.0, capturado_em="2026-12-07 10:00:00")
        operacao.registrar_despesa(self.conn, self.rota, 7, "u5", "PEDAGIO", [self._item(1)], valor_total=5.0,
                                   capturado_em="2026-12-07 10:05:00")
        self.assertEqual(operacao.contar_aguardando_fotos(self.conn), 1)
        self.assertEqual(operacao.contar_pedagios_painel(self.conn), {"PENDENTE": 1})   # menu/abas antigas não contam o incompleto
        r = self.cliente.get("/financeiro/pedagios?status=RECEBENDO")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertEqual(html.count('class="miniatura"'), 1)
        self.assertIn("Chegaram 1 de 3 fotos", html)
        self.assertNotIn('data-acao="APROVADO"', html)
        self.assertEqual(self._tela().count('class="miniatura"'), 1)   # "Todos" só mostra o completo (u5)
        # a aba tem o contador
        self.assertRegex(self.cliente.get("/financeiro/pedagios").get_data(as_text=True),
                         r'data-status="RECEBENDO">Aguardando fotos<span class="n">1</span>')

    def test_revisar_lancamento_recebendo_e_recusado(self):
        operacao.registrar_foto_despesa(self.conn, self.rota, 7, "u6", "PEDAGIO", self._item(0), ordem=1, total=2,
                                        valor_total=10.0, capturado_em="2026-12-07 10:00:00")
        pid = self.conn.execute("SELECT id FROM nucleo_pedagios WHERE uuid = 'u6'").fetchone()[0]
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            operacao.revisar_pedagio(self.conn, pid, "APROVADO", "teste")
        self.assertEqual(ctx.exception.codigo, 409)

    def test_lancamento_antigo_de_uma_foto_continua_funcionando(self):
        self.conn.execute("INSERT INTO nucleo_pedagios (uuid, rota_id, agent_id, valor_informado, status, caminho_local) "
                          "VALUES ('velho', ?, 7, 12.5, 'PENDENTE', ?)", (self.rota, self.fotos[0]))
        self.conn.commit()
        html = self._tela()
        self.assertEqual(html.count('class="miniatura"'), 1)
        pid = self.conn.execute("SELECT id FROM nucleo_pedagios WHERE uuid = 'velho'").fetchone()[0]
        self.assertEqual(self.cliente.get(f"/financeiro/pedagios/{pid}/foto?n=1").data, b"foto-1")


if __name__ == "__main__":
    unittest.main()

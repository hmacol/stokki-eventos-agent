# -*- coding: utf-8 -*-
"""
test_enviar_rascunho_fechados.py -- rede de seguranca do "Confirmar e enviar" (Hugo, 04/12, PS-45879).

O nucleo manda: parada de pedido que o NUCLEO fechou (RETIRADA ou CANCELADO) sai do rascunho antes do
envio e a tela diz quem saiu e por que. Em 03/12 o PS-45879 (virou retirada) ficou no rascunho da rota 4
e a Vuupt recusou a rota inteira ("Servico nao pode ser atribuido no status atual").

    py -3.11 -m unittest test_enviar_rascunho_fechados -v   (de dentro de painel_agentes/)
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import rascunhos_rota  # noqa: E402


def _inserir_rascunho(paradas, status="ERRO_ENVIO"):
    conn = rascunhos_rota._conectar()
    try:
        cur = conn.execute(
            "INSERT INTO rascunhos_rota (data_alvo, lote_id, nome, agent_id, vehicle_id, motorista_nome, "
            "start_location_base_id, end_location_base_id, start_at, status) "
            "VALUES ('2026-12-04', 'lote-teste', 'Planejamento - 04/12/2026 - #4', 42642, 1, 'Clayson', "
            "6950, 6950, '2026-12-04T09:00:00Z', ?)", (status,))
        rid = cur.lastrowid
        for ordem, (sid, codigo) in enumerate(paradas):
            conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, service_id, codigo) VALUES (?, ?, ?, ?)",
                         (rid, ordem, sid, codigo))
        conn.commit()
        return rid
    finally:
        conn.close()


def _nucleo(linhas):
    """nucleo_pedidos minimo no mesmo arquivo (em producao e o mesmo dados.db)."""
    conn = rascunhos_rota._conectar()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS nucleo_pedidos (codigo TEXT PRIMARY KEY, vuupt_service_id INTEGER, "
                     "id_pool INTEGER, status TEXT)")
        conn.executemany("INSERT INTO nucleo_pedidos VALUES (?, ?, ?, ?)", linhas)
        conn.commit()
    finally:
        conn.close()


def _servicos_no_rascunho(rid):
    conn = rascunhos_rota._conectar()
    try:
        return [r[0] for r in conn.execute("SELECT service_id FROM rascunhos_parada WHERE rascunho_id = ? "
                                           "ORDER BY ordem", (rid,))]
    finally:
        conn.close()


def _status(rid):
    conn = rascunhos_rota._conectar()
    try:
        return conn.execute("SELECT status FROM rascunhos_rota WHERE id = ?", (rid,)).fetchone()[0]
    finally:
        conn.close()


class EnviarRascunhoFechadosTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.criar = mock.Mock(side_effect=lambda token, nome, start_at, sublote, **kw: ({"id": 888}, list(sublote), []))
        patches = [
            mock.patch.object(rascunhos_rota, "DB_PATH", Path(self._tmp.name) / "dados.db"),
            mock.patch("rotas_client.criar_rota_removendo_conflitos", self.criar),
            mock.patch("fingerprint_rotas.marcar_alocado"),
            mock.patch("nucleo.rotas.registrar_rota_enviada"),
            mock.patch("nucleo.pedidos.marcar_em_rota_por_service_ids"),
            mock.patch("documentacao_rota.agendar"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_caso_ps_45879_retirada_sai_do_rascunho_e_a_rota_vai_com_o_resto(self):
        rid = _inserir_rascunho([(55620746, "#PS-45354-R1"), (55634904, "#PS-45879"), (55634906, "#PS-45873")])
        _nucleo([("PS-45354-R1", 55620746, 1, "ABERTO"), ("PS-45879", 55634904, 2, "RETIRADA"),
                 ("PS-45873", 55634906, 3, "ABERTO")])

        resultado = rascunhos_rota.enviar_rascunho(rid, "token")

        self.assertTrue(resultado["ok"], resultado)
        self.assertEqual([s["id"] for s in self.criar.call_args.args[3]], [55620746, 55634906])
        self.assertEqual(resultado["codigos_fechados"], {"#PS-45879": "RETIRADA"})
        self.assertEqual(_servicos_no_rascunho(rid), [55620746, 55634906])
        self.assertEqual(_status(rid), "ENVIADO")

    def test_cancelado_no_nucleo_tambem_sai(self):
        rid = _inserir_rascunho([(101, "#PS-1"), (102, "#PS-2")])
        _nucleo([("PS-1", 101, 1, "CANCELADO"), ("PS-2", 102, 2, "ABERTO")])

        resultado = rascunhos_rota.enviar_rascunho(rid, "token")

        self.assertTrue(resultado["ok"], resultado)
        self.assertEqual(resultado["codigos_fechados"], {"#PS-1": "CANCELADO"})
        self.assertEqual([s["id"] for s in self.criar.call_args.args[3]], [102])

    def test_rascunho_so_com_pedido_fechado_nao_chama_a_vuupt_e_diz_o_motivo(self):
        rid = _inserir_rascunho([(55634904, "#PS-45879")], status="RASCUNHO")
        _nucleo([("PS-45879", 55634904, 2, "RETIRADA")])

        resultado = rascunhos_rota.enviar_rascunho(rid, "token")

        self.assertFalse(resultado["ok"])
        self.criar.assert_not_called()
        self.assertIn("#PS-45879", resultado["erro"])
        self.assertIn("retirada", resultado["erro"].lower())
        self.assertEqual(_status(rid), "ERRO_ENVIO")

    def test_pedido_aberto_ou_fora_do_nucleo_segue_normal(self):
        rid = _inserir_rascunho([(101, "#PS-1"), (102, "#PS-2")])
        _nucleo([("PS-1", 101, 1, "ABERTO")])            # PS-2 nem esta no nucleo (espelho atrasado)

        resultado = rascunhos_rota.enviar_rascunho(rid, "token")

        self.assertTrue(resultado["ok"], resultado)
        self.assertEqual(resultado["codigos_fechados"], {})
        self.assertEqual([s["id"] for s in self.criar.call_args.args[3]], [101, 102])

    def test_nucleo_ilegivel_nao_barra_o_envio(self):
        """Banco sem a tabela do nucleo (ou travado): so avisa no log, o envio segue como antes."""
        rid = _inserir_rascunho([(101, "#PS-1")])

        resultado = rascunhos_rota.enviar_rascunho(rid, "token")

        self.assertTrue(resultado["ok"], resultado)
        self.assertEqual(resultado["codigos_fechados"], {})


if __name__ == "__main__":
    unittest.main()

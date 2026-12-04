# -*- coding: utf-8 -*-
"""
Retirada decidida pelo NUCLEO (Hugo, 04/12, caso PS-45879): o pedido que vira retirada no galpao
ganha o status RETIRADA no nucleo, com ou sem servico na Vuupt, e a Vuupt e so consequencia. O
espelho da Vuupt nunca desfaz essa decisao (servico cancelado nao vira CANCELADO, servico ainda
not_assigned nao reabre). Banco temporario, sem rede.

    py -3.11 -m unittest nucleo.test_retirada_nucleo
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nucleo import banco, pedidos, sincronizar_servicos_vuupt as sinc


def _payload(codigo):
    return {"title": f"#{codigo} - NF1 / EMB / DEST", "code": f"#{codigo}", "type": "delivery", "sender_id": 11,
            "customer": {"name": "DEST", "address": "RUA A 1"}}


def _servico(sid, code, status="not_assigned", **extra):
    base = {"id": sid, "code": code, "title": code, "status": status, "sender_id": 11, "route_id": None,
            "address": "RUA A 1", "customer": {"name": "DEST"}}
    base.update(extra)
    return base


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(banco, "DB_PATH", Path(tmp.name) / "t.db")
        p.start()
        self.addCleanup(p.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)

    def com_servico(self, codigo="PS-45879", sid=55634904):
        pedidos.registrar_importacao(_payload(codigo), {"id": sid}, "criado", conn=self.conn)
        sinc.sincronizar_servicos([_servico(sid, f"#{codigo}")], self.conn)

    def status(self, codigo="PS-45879"):
        return pedidos.buscar_pedido(codigo, conn=self.conn)["status"]

    def eventos(self):
        return [r["tipo"] for r in self.conn.execute("SELECT tipo FROM nucleo_eventos ORDER BY id")]


class FecharComServicoTest(_Base):
    def test_aberto_com_servico_vira_retirada_com_evento(self):
        self.com_servico()
        mudou = pedidos.fechar_com_servico("#PS-45879", 55634904, banco.PEDIDO_RETIRADA,
                                           "virou retirada no galpao via CLIENTE RETIRA", banco.ORIGEM_PIPELINE,
                                           conn=self.conn)
        self.assertTrue(mudou)
        self.assertEqual(self.status(), "RETIRADA")
        self.assertIn("PEDIDO_RETIRADA", self.eventos())

    def test_cancelado_na_stokki_fecha_como_cancelado(self):
        self.com_servico()
        self.assertTrue(pedidos.fechar_com_servico("PS-45879", 55634904, banco.PEDIDO_CANCELADO,
                                                   "cancelado na Stokki", banco.ORIGEM_PIPELINE, conn=self.conn))
        self.assertEqual(self.status(), "CANCELADO")
        self.assertIn("PEDIDO_CANCELADO", self.eventos())

    def test_so_fecha_o_que_esta_aberto_e_com_aquele_servico(self):
        self.com_servico()
        self.assertFalse(pedidos.fechar_com_servico("PS-45879", 999, banco.PEDIDO_RETIRADA, "x",
                                                    banco.ORIGEM_PIPELINE, conn=self.conn))   # outro servico
        self.assertEqual(self.status(), "ABERTO")
        sinc.sincronizar_servicos([_servico(55634904, "#PS-45879", status="done", status_done="success")], self.conn)
        self.assertFalse(pedidos.fechar_com_servico("PS-45879", 55634904, banco.PEDIDO_RETIRADA, "x",
                                                    banco.ORIGEM_PIPELINE, conn=self.conn))   # ja entregue
        self.assertEqual(self.status(), "ENTREGUE")

    def test_status_que_nao_e_fechamento_e_recusado(self):
        self.com_servico()
        with self.assertRaises(ValueError):
            pedidos.fechar_com_servico("PS-45879", 55634904, banco.PEDIDO_EM_ROTA, "x", banco.ORIGEM_PIPELINE,
                                       conn=self.conn)


class SemServicoTest(_Base):
    def test_pedido_sem_servico_que_vira_retirada_ganha_o_status_retirada(self):
        pedidos.registrar_importacao(_payload("PS-11"), None, "nucleo_sem_servico", conn=self.conn)
        self.assertTrue(pedidos.cancelar_sem_servico("PS-11", "virou retirada", banco.ORIGEM_PIPELINE,
                                                     conn=self.conn, status=banco.PEDIDO_RETIRADA))
        self.assertEqual(self.status("PS-11"), "RETIRADA")
        self.assertIn("PEDIDO_RETIRADA", self.eventos())

    def test_sem_informar_status_continua_cancelado(self):
        pedidos.registrar_importacao(_payload("PS-11"), None, "nucleo_sem_servico", conn=self.conn)
        self.assertTrue(pedidos.cancelar_sem_servico("PS-11", "cancelado na Stokki", banco.ORIGEM_PIPELINE,
                                                     conn=self.conn))
        self.assertEqual(self.status("PS-11"), "CANCELADO")


class EspelhoNaoDesfazTest(_Base):
    """O nucleo manda: o espelho da Vuupt nao troca RETIRADA por CANCELADO nem reabre."""

    def setUp(self):
        super().setUp()
        self.com_servico()
        pedidos.fechar_com_servico("PS-45879", 55634904, banco.PEDIDO_RETIRADA, "virou retirada",
                                   banco.ORIGEM_PIPELINE, conn=self.conn)

    def test_servico_cancelado_na_vuupt_nao_vira_cancelado(self):
        stats = sinc.sincronizar_servicos([_servico(55634904, "#PS-45879", status="canceled")], self.conn)
        self.assertEqual(self.status(), "RETIRADA")
        self.assertEqual(stats["cancelados"], 0)
        self.assertNotIn("PEDIDO_CANCELADO", self.eventos())

    def test_servico_ainda_not_assigned_nao_reabre(self):
        """O cancelamento na Vuupt falhou: o servico segue not_assigned la, mas o pedido nao volta ao pool."""
        sinc.sincronizar_servicos([_servico(55634904, "#PS-45879", status="not_assigned")], self.conn)
        self.assertEqual(self.status(), "RETIRADA")

    def test_servico_apagado_na_vuupt_nao_vira_cancelado(self):
        sinc.sincronizar_servicos([_servico(55634904, "#PS-45879", deleted_at="2026-12-04 10:00:00")], self.conn)
        self.assertEqual(self.status(), "RETIRADA")

    def test_servico_que_sumiu_da_vuupt_404_nao_vira_cancelado(self):
        with mock.patch.object(sinc, "_buscar_servico", return_value=None):
            sinc.ressincronizar_ids(mock.Mock(), [55634904], conn=self.conn)
        self.assertEqual(self.status(), "RETIRADA")

    def test_fato_de_execucao_ainda_entra(self):
        """Se mesmo assim foi entregue (alguem reativou na Vuupt), o fato da rua vale."""
        sinc.sincronizar_servicos([_servico(55634904, "#PS-45879", status="done", status_done="success")], self.conn)
        self.assertEqual(self.status(), "ENTREGUE")

    def test_espelho_de_rotas_tambem_nao_desfaz(self):
        """Revisao 04/12: o espelho de ROTAS grava o status do pedido pela parada (PENDENTE -> EM_ROTA,
        CANCELADA -> CANCELADO). Pedido RETIRADA ainda na rota (a saida falhou, a proxima rodada tenta de
        novo) nao volta a EM_ROTA nem vira CANCELADO; entregue continua valendo (fato da rua)."""
        from nucleo import sincronizar_vuupt
        rota = {"id": 5548772, "name": "Planejamento - #4", "status": "assigned", "agent_id": 1, "vehicle_id": 1,
                "start_at": "2026-12-04 12:00:00",
                "services": {"data": [_servico(55634904, "#PS-45879", status="assigned")]}}
        sincronizar_vuupt.sincronizar_rotas([rota], self.conn)
        self.assertEqual(self.status(), "RETIRADA")
        rota["services"]["data"][0]["status"] = "canceled"
        sincronizar_vuupt.sincronizar_rotas([rota], self.conn)
        self.assertEqual(self.status(), "RETIRADA")
        rota["services"]["data"][0].update(status="done", status_done="success",
                                           completed_at="2026-12-04 15:00:00")
        sincronizar_vuupt.sincronizar_rotas([rota], self.conn)
        self.assertEqual(self.status(), "ENTREGUE")

    def test_retirada_fica_fora_do_pool(self):
        from nucleo import pool
        self.assertEqual([s for s in pool.listar_pool(self.conn) if "45879" in str(s.get("code"))], [])


if __name__ == "__main__":
    unittest.main()

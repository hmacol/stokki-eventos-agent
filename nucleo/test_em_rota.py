# -*- coding: utf-8 -*-
"""
test_em_rota.py

Etapa 1 do corte de laços com a Vuupt: pedido que já está em rota não volta ao pool só porque o
serviço continua `not_assigned` lá (rota enviada sem motorista aceito). Sem rede, banco temporário.

    py -3.11 -m unittest nucleo.test_em_rota -v
"""
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, em_rota, pool, sincronizar_servicos_vuupt as sinc

HOJE = date.today().isoformat()
ONTEM = (date.today() - timedelta(days=1)).isoformat()
AMANHA = (date.today() + timedelta(days=1)).isoformat()


def _servico(service_id=5001, code="#PS-100", status="not_assigned", route_id=None):
    return {"id": service_id, "code": code, "title": f"{code} - 12 / BRAZO / CLIENTE", "status": status,
            "status_done": None, "address": "Rua A, 1 - São Paulo - SP", "sender_id": 11, "dimension_3": 4,
            "customer_id": 77, "route_id": route_id, "driver_id": None, "deleted_at": None,
            "recreated_order_origin_id": None, "type": "delivery",
            "created_at": "2026-09-16 12:00:00", "updated_at": "2026-09-16 13:00:00",
            "customer": {"name": "Cliente A", "code": "12.345.678/0001-90"}}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patch = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        self._patch.start()
        self.conn = banco.conectar()

    def tearDown(self):
        self.conn.close()
        self._patch.stop()
        self._tmp.cleanup()

    def _rota(self, vuupt_route_id, data_rota=HOJE, status=banco.ROTA_PLANEJADA):
        cur = self.conn.execute("INSERT INTO nucleo_rotas (data_rota, nome, vuupt_route_id, status) VALUES (?, ?, ?, ?)",
                                (data_rota, f"Rota {vuupt_route_id}", vuupt_route_id, status))
        return cur.lastrowid

    def _parada(self, rota_id, service_id, situacao=banco.PARADA_PENDENTE):
        self.conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, situacao) VALUES (?, 0, ?, ?, ?)",
                          (rota_id, service_id, "PS-100", situacao))

    def _status(self, codigo="PS-100"):
        return self.conn.execute("SELECT status FROM nucleo_pedidos WHERE codigo = ?", (codigo,)).fetchone()["status"]

    def _no_pool(self):
        return [s["id"] for s in pool.listar_pool(self.conn)]


class TestSincronizadorNaoRebaixa(_Base):
    """`not_assigned` com rota: o espelho de serviços não grava mais ABERTO por cima do EM_ROTA."""

    def test_sem_rota_continua_aberto_e_no_pool(self):
        sinc.sincronizar_servicos([_servico()], self.conn)
        self.assertEqual(self._status(), banco.PEDIDO_ABERTO)
        self.assertEqual(self._no_pool(), [5001])

    def test_rota_de_hoje_sem_aceite_fica_em_rota_e_fora_do_pool(self):
        self._rota(900, HOJE)
        sinc.sincronizar_servicos([_servico(route_id=900)], self.conn)
        self.assertEqual(self._status(), banco.PEDIDO_EM_ROTA)
        self.assertEqual(self._no_pool(), [])

    def test_o_bug_de_01_12_envio_marca_em_rota_e_o_sync_nao_desfaz(self):
        from nucleo import pedidos
        sinc.sincronizar_servicos([_servico()], self.conn)
        self._rota(900, AMANHA)
        pedidos.marcar_em_rota_por_service_ids([5001], 900, self.conn)       # envio do rascunho
        sinc.sincronizar_servicos([_servico(route_id=900)], self.conn)       # rodada de 15 min, sem aceite
        self.assertEqual(self._status(), banco.PEDIDO_EM_ROTA)
        self.assertEqual(self._no_pool(), [])

    def test_rota_que_o_nucleo_ainda_nao_conhece_segura_o_pedido(self):
        sinc.sincronizar_servicos([_servico(route_id=901)], self.conn)
        self.assertEqual(self._status(), banco.PEDIDO_EM_ROTA)

    def test_rota_cancelada_devolve_o_pedido_ao_pool(self):
        self._rota(900, HOJE, status=banco.ROTA_CANCELADA)
        sinc.sincronizar_servicos([_servico(route_id=900)], self.conn)
        self.assertEqual(self._status(), banco.PEDIDO_ABERTO)
        self.assertEqual(self._no_pool(), [5001])

    def test_rota_de_dia_passado_sem_aceite_nao_segura_o_pedido(self):
        self._rota(900, ONTEM)
        sinc.sincronizar_servicos([_servico(route_id=900)], self.conn)
        self.assertEqual(self._status(), banco.PEDIDO_ABERTO)
        self.assertEqual(self._no_pool(), [5001])

    def test_saiu_da_rota_na_vuupt_volta_a_aberto(self):
        self._rota(900, HOJE)
        sinc.sincronizar_servicos([_servico(route_id=900)], self.conn)
        sinc.sincronizar_servicos([_servico(route_id=None)], self.conn)
        self.assertEqual(self._status(), banco.PEDIDO_ABERTO)

    def test_outros_status_nao_mudam(self):
        self._rota(900, HOJE)
        for status, esperado in (("assigned", banco.PEDIDO_EM_ROTA), ("canceled", banco.PEDIDO_CANCELADO)):
            self.assertEqual(sinc.status_no_nucleo(_servico(status=status, route_id=900), self.conn), esperado)


class TestPoolPelaNossaEvidencia(_Base):
    """Mesmo com status ABERTO, pedido com parada nossa em rota de hoje em diante fica fora do pool."""

    def setUp(self):
        super().setUp()
        sinc.sincronizar_servicos([_servico()], self.conn)   # ABERTO, sem rota na Vuupt

    def test_parada_viva_de_rota_de_hoje_tira_do_pool(self):
        self._parada(self._rota(None, HOJE), 5001)
        self.assertEqual(self._status(), banco.PEDIDO_ABERTO)
        self.assertEqual(self._no_pool(), [])

    def test_parada_cancelada_ou_rota_cancelada_nao_tira(self):
        self._parada(self._rota(None, HOJE), 5001, situacao=banco.PARADA_CANCELADA)
        self._parada(self._rota(None, HOJE, status=banco.ROTA_CANCELADA), 5001)
        self.assertEqual(self._no_pool(), [5001])

    def test_rota_de_ontem_nao_tira(self):
        self._parada(self._rota(None, ONTEM), 5001)
        self.assertEqual(self._no_pool(), [5001])

    def _rascunho(self, status, data_alvo, service_id=5001):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS rascunhos_rota (id INTEGER PRIMARY KEY, data_alvo TEXT, status TEXT,
                                                       vuupt_route_id INTEGER);
            CREATE TABLE IF NOT EXISTS rascunhos_parada (id INTEGER PRIMARY KEY, rascunho_id INTEGER, service_id INTEGER);
        """)
        cur = self.conn.execute("INSERT INTO rascunhos_rota (data_alvo, status) VALUES (?, ?)", (data_alvo, status))
        self.conn.execute("INSERT INTO rascunhos_parada (rascunho_id, service_id) VALUES (?, ?)", (cur.lastrowid, service_id))

    def test_rascunho_enviado_de_amanha_tira_do_pool(self):
        self._rascunho("ENVIADO", AMANHA)
        self.assertEqual(self._no_pool(), [])

    def test_rascunho_nao_enviado_descartado_ou_de_ontem_nao_tira(self):
        for status, dia in (("RASCUNHO", AMANHA), ("DESCARTADO", AMANHA), ("ENVIADO", ONTEM)):
            self._rascunho(status, dia)
        self.assertEqual(self._no_pool(), [5001])

    def test_banco_sem_tabela_de_rascunho_nao_quebra(self):
        self.assertEqual(em_rota.service_ids_em_rota(self.conn), set())


class TestServicoEmRota(_Base):
    """Etapa 2: quem tem o serviço da Vuupt na mão e ia tratá-lo como livre só por estar not_assigned."""

    def test_pelo_route_id_do_proprio_servico(self):
        self._rota(900, HOJE)
        self.assertTrue(em_rota.servico_em_rota(self.conn, _servico(route_id=900)))
        self.assertFalse(em_rota.servico_em_rota(self.conn, _servico(route_id=None)))

    def test_pela_nossa_parada_mesmo_sem_route_id_na_vuupt(self):
        self._parada(self._rota(None, AMANHA), 5001)
        self.assertTrue(em_rota.servico_em_rota(self.conn, _servico(route_id=None)))

    def test_rota_cancelada_ou_de_ontem_nao_conta(self):
        self._rota(900, HOJE, status=banco.ROTA_CANCELADA)
        self._rota(901, ONTEM)
        self.assertFalse(em_rota.servico_em_rota(self.conn, _servico(route_id=900)))
        self.assertFalse(em_rota.servico_em_rota(self.conn, _servico(route_id=901)))

    def test_sem_servico_e_falso(self):
        self.assertFalse(em_rota.servico_em_rota(self.conn, None))
        self.assertFalse(em_rota.servico_em_rota_agora(None))

    def test_agora_le_o_banco_sem_criar_nem_migrar(self):
        self._rota(900, HOJE)
        self.conn.commit()
        self.assertTrue(em_rota.servico_em_rota_agora(_servico(route_id=900)))

    def test_livres_agora_tira_quem_esta_em_rota_e_mantem_o_resto(self):
        self._rota(900, HOJE)
        self._parada(self._rota(None, AMANHA), 5003)
        self.conn.commit()
        lista = [_servico(5001, "#PS-1", route_id=900), _servico(5002, "#PS-2"), _servico(5003, "#PS-3")]
        self.assertEqual([s["id"] for s in em_rota.livres_agora(lista)], [5002])

    def test_livres_agora_sem_banco_devolve_a_lista_inteira(self):
        lista = [_servico(5001, "#PS-1", route_id=900)]
        with mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "nao_existe.db"),                 self.assertLogs(em_rota.logger, "WARNING"):
            self.assertEqual(em_rota.livres_agora(lista), lista)

    def test_agora_sem_banco_devolve_falso_e_nao_cria_arquivo(self):
        sem_banco = Path(self._tmp.name) / "nao_existe.db"
        with mock.patch.object(banco, "DB_PATH", sem_banco), self.assertLogs(em_rota.logger, "WARNING"):
            self.assertFalse(em_rota.servico_em_rota_agora(_servico(route_id=900)))
        self.assertFalse(sem_banco.exists())


class TestExecucaoDaRota(_Base):
    """Etapa 4: o que o nosso banco sabe da execução de uma rota (pra travas de edição)."""

    def test_rota_que_nao_conhecemos_e_none(self):
        self.conn.commit()
        self.assertIsNone(em_rota.execucao_da_rota(900))
        self.assertIsNone(em_rota.execucao_da_rota(None))

    def test_planejada_com_paradas_pendentes_nao_esta_iniciada(self):
        self._parada(self._rota(900, HOJE), 5001)
        self.conn.commit()
        self.assertEqual(em_rota.execucao_da_rota(900), {"iniciada": False, "situacoes": {5001: banco.PARADA_PENDENTE}})

    def test_iniciada_pelo_status_pelo_carimbo_ou_por_uma_parada(self):
        self._rota(901, HOJE, status=banco.ROTA_EM_ROTA)
        rid = self._rota(902, HOJE)
        self.conn.execute("UPDATE nucleo_rotas SET iniciada_em = '2026-12-01 06:10:00' WHERE id = ?", (rid,))
        self._parada(self._rota(903, HOJE), 5001, situacao=banco.PARADA_EM_DESLOCAMENTO)
        self._parada(self._rota(904, HOJE), 5002, situacao=banco.PARADA_CANCELADA)
        self.conn.commit()
        self.assertEqual([em_rota.execucao_da_rota(i)["iniciada"] for i in (901, 902, 903, 904)],
                         [True, True, True, False])

    def test_sem_banco_devolve_none_com_aviso(self):
        with mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "nao_existe.db"),                 self.assertLogs(em_rota.logger, "WARNING"):
            self.assertIsNone(em_rota.execucao_da_rota(900))


if __name__ == "__main__":
    unittest.main()

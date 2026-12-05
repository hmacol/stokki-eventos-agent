# -*- coding: utf-8 -*-
"""
test_rotas_torre.py

Torre de Controle lida do núcleo (torre.fonte_dados = nucleo): rotas no formato da listagem da
Vuupt, tendência, contagem de amanhã e o selo "fora do app". Sem rede, banco temporário.

    py -3.11 -m unittest nucleo.test_rotas_torre -v
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, rotas_torre as rt  # noqa: E402

DIA = date(2026, 12, 4)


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

    def _rota(self, vuupt_route_id=900, status=banco.ROTA_EM_ROTA, agent_id=47, data=DIA, operada_app=0,
              atualizado="2026-12-04 10:15:00"):
        cur = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, nome, vuupt_route_id, status, agent_id, start_at, operada_app, "
            "atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (data.isoformat(), f"Planejamento - {data:%d/%m/%Y} - #{vuupt_route_id}", vuupt_route_id, status,
             agent_id, f"{data.isoformat()} 06:00:00", operada_app, atualizado))
        self.conn.commit()
        return cur.lastrowid

    def _parada(self, rota_id, service_id, ordem, situacao=banco.PARADA_PENDENTE, completed_at=None,
                failed_reason_id=None, motivo_texto=None, status_provedor=None, atualizado="2026-12-04 09:00:00"):
        self.conn.execute(
            "INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, titulo, latitude, longitude, sender_id, "
            "situacao, completed_at, failed_reason_id, motivo_texto, status_provedor, atualizado_em) "
            "VALUES (?, ?, ?, ?, ?, -23.5, -46.6, 11, ?, ?, ?, ?, ?, ?)",
            (rota_id, ordem, service_id, f"PS-{service_id}", f"#PS-{service_id} - CLI", situacao, completed_at,
             failed_reason_id, motivo_texto, status_provedor, atualizado))
        self.conn.commit()


class TestRotasPeriodo(_Base):
    def test_formato_da_listagem_da_vuupt_com_horario_em_utc(self):
        rid = self._rota()
        self._parada(rid, 2, 2, banco.PARADA_INSUCESSO, "2026-12-04 09:30:00", failed_reason_id=7,
                     motivo_texto="Cliente ausente")
        self._parada(rid, 1, 1, banco.PARADA_ENTREGUE, "2026-12-04 08:00:00")
        self._parada(rid, 3, 3, banco.PARADA_EM_DESLOCAMENTO)
        self._parada(rid, 4, 4)
        (rota,) = rt.rotas_periodo(DIA, DIA, self.conn)
        self.assertEqual((rota["id"], rota["agent_id"], rota["status"], rota["start_at"]),
                         (900, 47, "started", "2026-12-04 09:00:00"))
        s = rota["services"]["data"]
        self.assertEqual([x["id"] for x in s], [1, 2, 3, 4])
        self.assertEqual((s[0]["code"], s[0]["status"], s[0]["status_done"], s[0]["completed_at"]),
                         ("#PS-1", "done", "success", "2026-12-04 11:00:00"))
        self.assertEqual((s[1]["status_done"], s[1]["failed_reason_id"], s[1]["_motivo_texto"]),
                         ("failed", 7, "Cliente ausente"))
        self.assertEqual((s[2]["status"], s[3]["status"]), ("on_route", "assigned"))
        self.assertIsNone(s[3]["completed_at"])

    def test_cancelado_na_rota_aparece_e_quem_saiu_da_rota_nao(self):
        rid = self._rota()
        self._parada(rid, 1, 1, banco.PARADA_CANCELADA, status_provedor="canceled")
        self._parada(rid, 2, 2, banco.PARADA_CANCELADA, status_provedor="fora_da_rota")
        (rota,) = rt.rotas_periodo(DIA, DIA, self.conn)
        self.assertEqual([(x["id"], x["status"]) for x in rota["services"]["data"]], [(1, "canceled")])

    def test_rota_cancelada_vem_marcada_e_rota_sem_id_da_vuupt_fica_fora(self):
        self._rota(vuupt_route_id=901, status=banco.ROTA_CANCELADA)
        self._rota(vuupt_route_id=None)
        self.assertEqual([(r["id"], r["status"]) for r in rt.rotas_periodo(DIA, DIA, self.conn)], [(901, "canceled")])

    def test_periodo_inclui_as_pontas(self):
        self._rota(vuupt_route_id=1, data=date(2026, 12, 1))
        self._rota(vuupt_route_id=2, data=date(2026, 12, 4))
        self._rota(vuupt_route_id=3, data=date(2026, 12, 5))
        self.assertEqual(sorted(r["id"] for r in rt.rotas_periodo(date(2026, 12, 1), DIA, self.conn)), [1, 2])

    def test_atualizado_em_e_o_mais_recente_entre_rota_e_paradas(self):
        rid = self._rota(atualizado="2026-12-04 10:15:00")
        self._parada(rid, 1, 1, atualizado="2026-12-04 10:45:00")
        (rota,) = rt.rotas_periodo(DIA, DIA, self.conn)
        self.assertEqual(rota["_atualizado_em"], "2026-12-04 10:45:00")


class TestForaDoApp(_Base):
    def test_motorista_que_nao_usa_o_app_leva_o_selo(self):
        self._rota(vuupt_route_id=1, agent_id=45594)
        (rota,) = rt.rotas_periodo(DIA, DIA, self.conn)
        self.assertTrue(rota["_fora_do_app"])

    def test_rota_operada_pelo_app_nao_leva(self):
        self._rota(vuupt_route_id=1, agent_id=47, operada_app=1)
        (rota,) = rt.rotas_periodo(DIA, DIA, self.conn)
        self.assertFalse(rota["_fora_do_app"])

    def test_rota_ainda_nao_iniciada_de_quem_usou_o_app_na_semana_nao_leva(self):
        """operada_app só vira 1 na 1ª ação no app: de manhã cedo toda rota está com 0."""
        self._rota(vuupt_route_id=1, agent_id=47, operada_app=1, data=date(2026, 12, 1))
        self._rota(vuupt_route_id=2, agent_id=47, operada_app=0, status=banco.ROTA_PLANEJADA)
        rotas = {r["id"]: r for r in rt.rotas_periodo(DIA, DIA, self.conn)}
        self.assertFalse(rotas[2]["_fora_do_app"])

    def test_uso_do_app_de_mais_de_7_dias_nao_conta(self):
        self._rota(vuupt_route_id=1, agent_id=47, operada_app=1, data=date(2026, 11, 20))
        self._rota(vuupt_route_id=2, agent_id=47, operada_app=0)
        rotas = {r["id"]: r for r in rt.rotas_periodo(DIA, DIA, self.conn)}
        self.assertTrue(rotas[2]["_fora_do_app"])


class TestConcluidosPorDia(_Base):
    def test_conta_pelo_dia_local_da_conclusao_com_falhas_a_parte(self):
        rid = self._rota()
        self._parada(rid, 1, 1, banco.PARADA_ENTREGUE, "2026-12-04 08:00:00")
        self._parada(rid, 2, 2, banco.PARADA_PARCIAL, "2026-12-04 22:30:00")   # 01:30 UTC do dia 5
        self._parada(rid, 3, 3, banco.PARADA_INSUCESSO, "2026-12-04 09:00:00")
        self._parada(rid, 4, 4, banco.PARADA_ENTREGUE, "2026-12-03 10:00:00")
        self._parada(rid, 5, 5)
        self.assertEqual(rt.concluidos_por_dia([date(2026, 12, 3), DIA, date(2026, 12, 5)], self.conn),
                         {"2026-12-03": (1, 0), "2026-12-04": (3, 1), "2026-12-05": (0, 0)})

    def test_entrega_em_rota_cancelada_depois_conta_e_parada_cancelada_nao(self):
        """03/12: rotas #8 e #10 canceladas às 13h22 já com as baixas feitas; a Vuupt conta as baixas."""
        cancelada = self._rota(vuupt_route_id=1, status=banco.ROTA_CANCELADA)
        self._parada(cancelada, 1, 1, banco.PARADA_ENTREGUE, "2026-12-04 08:00:00")
        self._parada(cancelada, 2, 2, banco.PARADA_CANCELADA, "2026-12-04 08:10:00")
        self.assertEqual(rt.concluidos_por_dia([DIA], self.conn), {"2026-12-04": (1, 0)})

    def test_servico_repetido_conta_uma_vez(self):
        a = self._rota(vuupt_route_id=2)
        b = self._rota(vuupt_route_id=3)
        self._parada(a, 2, 1, banco.PARADA_ENTREGUE, "2026-12-04 08:00:00")
        self._parada(b, 2, 1, banco.PARADA_ENTREGUE, "2026-12-04 08:05:00")
        self.assertEqual(rt.concluidos_por_dia([DIA], self.conn), {"2026-12-04": (1, 0)})

    def _servico(self, sid, status, concluido_em, excluido_em=None):
        self.conn.execute("INSERT INTO nucleo_servicos (vuupt_service_id, codigo, status, concluido_em, excluido_em) "
                          "VALUES (?, ?, ?, ?, ?)", (sid, f"PS-{sid}", status, concluido_em, excluido_em))
        self.conn.commit()

    def test_baixa_fora_de_rota_vem_do_espelho_de_servicos(self):
        """30/11: PS-44705 baixado sem rota nenhuma; a Vuupt conta."""
        self._servico(70, banco.PEDIDO_ENTREGUE, "2026-12-04 12:57:33")
        self._servico(71, banco.PEDIDO_INSUCESSO, "2026-12-04 13:00:00")
        self._servico(72, banco.PEDIDO_ENTREGUE, "2026-12-04 13:00:00", excluido_em="2026-12-04 14:00:00")
        self.assertEqual(rt.concluidos_por_dia([DIA], self.conn), {"2026-12-04": (2, 1)})

    def test_espelho_nao_duplica_servico_com_parada_concluida_em_outro_dia(self):
        """O horário da Vuupt chega até 30 min depois do app: 23h50 no app, 00h15 no espelho."""
        rid = self._rota()
        self._parada(rid, 5, 1, banco.PARADA_ENTREGUE, "2026-12-03 23:50:00")
        self._servico(5, banco.PEDIDO_ENTREGUE, "2026-12-04 00:15:00")
        self.assertEqual(rt.concluidos_por_dia([date(2026, 12, 3), DIA], self.conn),
                         {"2026-12-03": (1, 0), "2026-12-04": (0, 0)})

    def test_dia_em_utc_pra_sombra(self):
        """A Vuupt conta o dia em UTC: 22h30 local do dia 4 é dia 5 lá."""
        rid = self._rota()
        self._parada(rid, 1, 1, banco.PARADA_ENTREGUE, "2026-12-04 22:30:00")
        self._parada(rid, 2, 2, banco.PARADA_ENTREGUE, "2026-12-04 10:00:00")
        self.assertEqual(rt.concluidos_por_dia([DIA, date(2026, 12, 5)], self.conn, deslocamento_horas=3),
                         {"2026-12-04": (1, 0), "2026-12-05": (1, 0)})


class TestContagensERota(_Base):
    def test_contar_rotas_dia_sem_canceladas(self):
        self._rota(vuupt_route_id=1)
        self._rota(vuupt_route_id=2, status=banco.ROTA_CANCELADA)
        self.assertEqual(rt.contar_rotas_dia(DIA, self.conn), 1)

    def test_rota_por_vuupt_id_mesmo_cancelada(self):
        self._rota(vuupt_route_id=55, status=banco.ROTA_CANCELADA, agent_id=12)
        self.assertEqual(rt.rota_por_vuupt_id(55, self.conn), {"name": "Planejamento - 04/12/2026 - #55", "agent_id": 12})
        self.assertIsNone(rt.rota_por_vuupt_id(56, self.conn))


class TestChave(unittest.TestCase):
    def test_ausente_ou_invalida_segue_pela_vuupt(self):
        self.assertEqual(rt.fonte_torre({}), rt.FONTE_VUUPT)
        self.assertEqual(rt.fonte_torre(None), rt.FONTE_VUUPT)
        with self.assertLogs("nucleo.rotas_torre", "WARNING"):
            self.assertEqual(rt.fonte_torre({"torre": {"fonte_dados": "nuvem"}}), rt.FONTE_VUUPT)

    def test_nucleo(self):
        self.assertEqual(rt.fonte_torre({"torre": {"fonte_dados": " Nucleo "}}), rt.FONTE_NUCLEO)


if __name__ == "__main__":
    unittest.main()

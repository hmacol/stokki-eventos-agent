# -*- coding: utf-8 -*-
"""
"Reabrir rota" da tela /acompanhamento (18/12): rota concluida do nosso app volta pra
EM_ROTA e a parada refeita nasce no nucleo, sem Vuupt.

    cd painel_agentes && py -3.11 -m unittest test_reabrir_rota
"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from nucleo import banco, operacao  # noqa: E402

import reabrir_rota as rr  # noqa: E402

AGORA = datetime(2026, 12, 18, 12, 0, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.conn = banco.conectar(Path(self._tmp.name) / "dados.db")
        self.addCleanup(self.conn.close)
        self.rota = self._rota("APP", None)
        self.parada = self.conn.execute(
            "INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, destinatario_nome, endereco, latitude, longitude,"
            " situacao, completed_at, started_at, arrived_at, motivo_texto) VALUES (?, 1, NULL, 'PS-10', 'Mercado Bom',"
            " 'Rua A, 1', -23.5, -46.6, 'ENTREGUE', '2026-12-18 09:00:00', '2026-12-18 08:10:00', '2026-12-18 08:50:00', NULL)",
            (self.rota,)).lastrowid
        self.conn.commit()

    def _rota(self, provedor, vuupt_route_id, concluida_em="2026-12-18 10:00:00", status="CONCLUIDA"):
        rid = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, nome, provedor, vuupt_route_id, agent_id, status, concluida_em, total_paradas,"
            " entregues) VALUES ('2026-12-18', 'Rota 1', ?, ?, 7, ?, ?, 1, 1)",
            (provedor, vuupt_route_id, status, concluida_em)).lastrowid
        self.conn.commit()
        return rid

    def reabrir(self, parada_id=None, motivo="Motorista baixou o pedido errado"):
        return rr.reabrir_para_refazer(self.conn, parada_id or self.parada, "ana", motivo, AGORA)

    def recusa(self, trecho, **kw):
        with self.assertRaises(rr.Recusado) as c:
            self.reabrir(**kw)
        self.assertIn(trecho, str(c.exception))

    def status(self, rota=None):
        return self.conn.execute("SELECT status FROM nucleo_rotas WHERE id = ?", (rota or self.rota,)).fetchone()["status"]


class TestReabrir(Base):
    def test_reabre_a_rota_e_cria_parada_nova_sem_servico(self):
        r = self.reabrir()
        self.assertEqual((r["novo_codigo"], self.status()), ("PS-10", "EM_ROTA"))
        antiga, nova = [dict(x) for x in self.conn.execute("SELECT * FROM nucleo_paradas ORDER BY id")]
        self.assertEqual((antiga["situacao"], antiga["completed_at"]), ("ENTREGUE", "2026-12-18 09:00:00"))
        self.assertEqual((nova["service_id"], nova["codigo"], nova["situacao"], nova["ordem"]), (None, "PS-10", "PENDENTE", 2))
        for campo in ("completed_at", "started_at", "arrived_at", "motivo_texto"):
            self.assertIsNone(nova[campo], campo)
        self.assertEqual((nova["destinatario_nome"], nova["endereco"]), ("Mercado Bom", "Rua A, 1"))

    def test_eventos_dizem_quem_e_por_que(self):
        self.reabrir()
        for tipo in ("ROTA_REABERTA", "FINALIZACAO_CANCELADA"):
            ev = self.conn.execute("SELECT * FROM nucleo_eventos WHERE tipo = ?", (tipo,)).fetchone()
            self.assertEqual((ev["rota_id"], ev["parada_id"], ev["origem"]), (self.rota, self.parada, "PAINEL"))
            for trecho in ("ana", "Motorista baixou o pedido errado", "ENTREGUE"):
                self.assertIn(trecho, ev["dados_json"])

    def test_contadores_contam_a_parada_nova(self):
        self.reabrir()
        r = self.conn.execute("SELECT total_paradas, entregues FROM nucleo_rotas WHERE id = ?", (self.rota,)).fetchone()
        self.assertEqual((r["total_paradas"], r["entregues"]), (2, 1))

    def test_baixar_a_parada_nova_fecha_a_rota_de_novo(self):
        self.reabrir()
        nova = self.conn.execute("SELECT id FROM nucleo_paradas ORDER BY id DESC").fetchone()["id"]
        r = operacao.registrar_evento_parada(self.conn, nova, 7, {"uuid": "u-1", "tipo": "ENTREGUE"})
        self.assertEqual(r["rota_status"], "CONCLUIDA")
        self.assertEqual(self.status(), "CONCLUIDA")

    def test_uma_vez_por_parada(self):
        self.reabrir()
        self.recusa("dá pra reabrir uma rota concluída")

    def test_rota_com_ponte_da_vuupt_tambem_reabre(self):
        rid = self._rota("VUUPT", 5000)
        pid = self.conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, situacao) VALUES (?, 1, 900, 'PS-20', 'INSUCESSO')",
                                (rid,)).lastrowid
        self.conn.commit()
        from unittest import mock
        with mock.patch.object(operacao.ponte_vuupt, "rota_operavel", return_value=True):
            self.reabrir(pid)
        self.assertEqual(self.status(rid), "EM_ROTA")


class TestTravas(Base):
    def test_motivo_obrigatorio(self):
        self.recusa("motivo", motivo="  ")
        self.assertEqual(self.status(), "CONCLUIDA")

    def test_rota_em_andamento_fica_no_cancelar_finalizacao(self):
        self.conn.execute("UPDATE nucleo_rotas SET status = 'EM_ROTA' WHERE id = ?", (self.rota,))
        self.conn.commit()
        self.recusa("dá pra reabrir uma rota concluída")

    def test_rota_do_app_da_vuupt_nao_reabre(self):
        rid = self._rota("VUUPT", 5000)
        pid = self.conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, situacao) VALUES (?, 1, 900, 'PS-20', 'ENTREGUE')",
                                (rid,)).lastrowid
        self.conn.commit()
        self.recusa("lance um pedido novo", parada_id=pid)
        self.assertEqual(self.status(rid), "CONCLUIDA")

    def test_prazo_de_24h(self):
        self.conn.execute("UPDATE nucleo_rotas SET concluida_em = ? WHERE id = ?",
                          ((AGORA - timedelta(hours=25)).strftime("%Y-%m-%d %H:%M:%S"), self.rota))
        self.conn.commit()
        self.recusa("mais de 24h")
        self.conn.execute("UPDATE nucleo_rotas SET concluida_em = NULL WHERE id = ?", (self.rota,))
        self.conn.commit()
        self.recusa("mais de 24h")

    def test_parada_sem_baixa_nao_tem_o_que_refazer(self):
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'PENDENTE' WHERE id = ?", (self.parada,))
        self.conn.commit()
        self.recusa("não tem baixa")

    def test_pode_reabrir_pro_botao(self):
        rota = self.conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (self.rota,)).fetchone()
        self.assertTrue(rr.pode_reabrir(rota, AGORA))
        self.assertFalse(rr.pode_reabrir(rota, AGORA + timedelta(days=2)))


if __name__ == "__main__":
    unittest.main()

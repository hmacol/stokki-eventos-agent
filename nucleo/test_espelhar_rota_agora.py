# -*- coding: utf-8 -*-
"""
Rota alterada no painel (tirar/incluir pedido, trocar motorista) reflete no
nucleo NA HORA, sem esperar a rodada de 15/30 min: e de la que o app do
motorista le. Sem rede e sem tocar no dados.db real.

Rodar (raiz do repo): py -3.11 -m unittest nucleo.test_espelhar_rota_agora -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, sincronizar_vuupt

ROTA = 900


def _servico(service_id, code, status="assigned"):
    return {"id": service_id, "code": code, "title": f"{code} - 123 / BRAZO / CLIENTE", "status": status,
            "status_done": None, "address": "Rua A, 1", "latitude": -23.5, "longitude": -46.6,
            "sender_id": 11, "dimension_3": 3}


def _rota(servicos, agent_id=1234, status="not_started"):
    return {"id": ROTA, "name": f"Planejamento - #{ROTA}", "status": status, "agent_id": agent_id,
            "vehicle_id": 55, "start_at": "2026-12-10 09:00:00", "services": {"data": servicos}}


class TestEspelharRotaAgora(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        p = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "teste.db")
        p.start()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(p.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        # a rota ja esta no nucleo com 2 paradas, como fica depois do envio
        sincronizar_vuupt.sincronizar_rotas([_rota([_servico(1, "#PS-1"), _servico(2, "#PS-2")])],
                                            self.conn, {1234: "Iago"})
        self.conn.commit()

    def _espelhar(self, corpo=None, erro=None):
        busca = mock.Mock(return_value={"route": corpo}, side_effect=erro)
        with mock.patch("rotas_client.buscar_rota", busca):
            feito = sincronizar_vuupt.espelhar_rota_agora("tok", ROTA)
        return feito, busca

    def _paradas(self):
        return {r["service_id"]: r["situacao"] for r in self.conn.execute(
            "SELECT p.service_id, p.situacao FROM nucleo_paradas p JOIN nucleo_rotas r ON r.id = p.rota_id "
            "WHERE r.vuupt_route_id = ?", (ROTA,))}

    def _rota_nucleo(self):
        return self.conn.execute("SELECT * FROM nucleo_rotas WHERE vuupt_route_id = ?", (ROTA,)).fetchone()

    def test_pedido_tirado_some_do_nucleo_na_hora(self):
        feito, _ = self._espelhar(_rota([_servico(1, "#PS-1")]))
        self.assertTrue(feito)
        self.assertEqual(self._paradas(), {1: banco.PARADA_PENDENTE, 2: banco.PARADA_CANCELADA})

    def test_pedido_incluido_aparece_no_nucleo_na_hora(self):
        feito, _ = self._espelhar(_rota([_servico(1, "#PS-1"), _servico(2, "#PS-2"), _servico(3, "#PS-3")]))
        self.assertTrue(feito)
        self.assertEqual(self._paradas().get(3), banco.PARADA_PENDENTE)

    def test_troca_de_motorista_leva_o_nome_do_cadastro(self):
        self.conn.execute("INSERT INTO motoristas (cpf, nome, pin_hash, pin_salt, agent_id) "
                          "VALUES ('11122233344', 'Renato Forte', 'x', 'y', 777)")
        self.conn.commit()
        self._espelhar(_rota([_servico(1, "#PS-1"), _servico(2, "#PS-2")], agent_id=777))
        rota = self._rota_nucleo()
        self.assertEqual(rota["agent_id"], 777)
        self.assertEqual(rota["motorista_nome"], "Renato Forte")

    def test_mesmo_motorista_mantem_o_nome(self):
        self._espelhar(_rota([_servico(1, "#PS-1")]))
        self.assertEqual(self._rota_nucleo()["motorista_nome"], "Iago")

    def test_rota_que_o_nucleo_nao_conhece_nao_consulta_a_vuupt(self):
        busca = mock.Mock()
        with mock.patch("rotas_client.buscar_rota", busca):
            feito = sincronizar_vuupt.espelhar_rota_agora("tok", 123456)
        self.assertFalse(feito)
        busca.assert_not_called()

    def test_vuupt_fora_nao_levanta_e_nao_mexe(self):
        feito, _ = self._espelhar(erro=requests.exceptions.ConnectionError("fora"))
        self.assertFalse(feito)
        self.assertEqual(self._paradas(), {1: banco.PARADA_PENDENTE, 2: banco.PARADA_PENDENTE})

    def test_rota_cancelada_na_vuupt_sai_do_app(self):
        self._espelhar(_rota([_servico(1, "#PS-1"), _servico(2, "#PS-2")], status="canceled"))
        self.assertEqual(self._rota_nucleo()["status"], banco.ROTA_CANCELADA)


if __name__ == "__main__":
    unittest.main()

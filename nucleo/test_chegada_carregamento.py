# -*- coding: utf-8 -*-
"""
test_chegada_carregamento.py

Informe de chegada para carregamento (botao "Cheguei para carregar" do app,
depois do aceite) e a trava do "Iniciar rota" pela chave
api_motorista.chegada_carregamento.trava.
    CHAVES_SISTEMA_IGNORAR_TELA=1 py -3.11 -m unittest nucleo.test_chegada_carregamento -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, operacao, ponte_vuupt
from regras.km_cobrado import COORD_CD

_TRAVA_LIGADA = {"api_motorista": {"chegada_carregamento": {"trava": True}}}


class TestChegadaCarregamento(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patches = [mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db"),
                         mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}),
                         mock.patch.object(ponte_vuupt, "_config", {})]
        for p in self._patches:
            p.start()
        self.conn = banco.conectar()

    def tearDown(self):
        self.conn.close()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _rota(self, agent_id=10, status="ACEITA"):
        cur = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, agent_id, status, provedor) VALUES ('2026-11-23', ?, ?, ?)",
            (agent_id, status, banco.PROVEDOR_APP))
        self.conn.commit()
        return self.conn.execute("SELECT * FROM nucleo_rotas WHERE id=?", (cur.lastrowid,)).fetchone()

    def test_registra_com_distancia_do_galpao(self):
        rota = self._rota()
        r = operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, "2026-12-03 05:40:00",
                                                   COORD_CD[0], COORD_CD[1], "u1")
        self.assertEqual(r["chegada_carregamento"]["em"], "2026-12-03 05:40:00")
        self.assertEqual(r["chegada_carregamento"]["distancia_km"], 0.0)

    def test_sem_gps_registra_sem_distancia(self):
        rota = self._rota()
        r = operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, None, None, None, "u1")
        self.assertIsNone(r["chegada_carregamento"]["distancia_km"])

    def test_coordenada_invalida_vira_sem_gps(self):
        for i, (lat, lng) in enumerate([(float("nan"), -46.0), (float("inf"), -46.0), ("abc", -46.0), (95.0, -46.0)]):
            rota = self._rota()
            r = operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, None, lat, lng, f"u{i}")
            self.assertIsNone(r["chegada_carregamento"]["distancia_km"])
            ev = self.conn.execute("SELECT latitude, longitude FROM nucleo_eventos WHERE uuid = ?", (f"u{i}",)).fetchone()
            self.assertEqual((ev["latitude"], ev["longitude"]), (None, None))

    def test_longe_nao_barra(self):
        rota = self._rota()
        r = operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, None, -23.0, -46.0, "u1")
        self.assertGreater(r["chegada_carregamento"]["distancia_km"], 50)

    def test_repetido_nao_duplica(self):
        rota = self._rota()
        operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, "2026-12-03 05:40:00", None, None, "u1")
        operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, "2026-12-03 06:00:00", None, None, "u2")
        n = self.conn.execute("SELECT COUNT(*) FROM nucleo_eventos WHERE tipo = ?",
                              (operacao.EVENTO_CHEGADA_CARREGAMENTO,)).fetchone()[0]
        self.assertEqual(n, 1)

    def test_so_depois_do_aceite(self):
        for status in ("PLANEJADA", "EM_ROTA"):
            rota = self._rota(status=status)
            with self.assertRaises(operacao.OperacaoInvalida):
                operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, None, None, None, f"u-{status}")

    def test_outro_motorista_nao_informa(self):
        rota = self._rota()
        with self.assertRaises(operacao.OperacaoInvalida):
            operacao.informar_chegada_carregamento(self.conn, rota["id"], 99, None, None, None, "u1")

    def test_informe_de_motorista_anterior_nao_vale(self):
        rota = self._rota()
        operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, None, None, None, "u1")
        self.conn.execute("UPDATE nucleo_rotas SET agent_id = 20 WHERE id = ?", (rota["id"],))
        rota = self.conn.execute("SELECT * FROM nucleo_rotas WHERE id=?", (rota["id"],)).fetchone()
        self.assertIsNone(operacao.chegada_carregamento(self.conn, rota))

    def test_trava_desligada_inicia_sem_informe(self):
        rota = self._rota()
        self.assertEqual(operacao.iniciar_rota(self.conn, rota["id"], 10)["status"], banco.ROTA_EM_ROTA)

    def test_trava_ligada_exige_informe(self):
        rota = self._rota()
        with mock.patch.object(ponte_vuupt, "_config", _TRAVA_LIGADA):
            self.assertTrue(operacao.montar_rota(self.conn, rota)["chegada_exigida"])
            with self.assertRaises(operacao.OperacaoInvalida) as e:
                operacao.iniciar_rota(self.conn, rota["id"], 10)
            self.assertEqual(e.exception.codigo, 409)
            operacao.informar_chegada_carregamento(self.conn, rota["id"], 10, None, None, None, "u1")
            self.assertEqual(operacao.iniciar_rota(self.conn, rota["id"], 10)["status"], banco.ROTA_EM_ROTA)


if __name__ == "__main__":
    unittest.main()

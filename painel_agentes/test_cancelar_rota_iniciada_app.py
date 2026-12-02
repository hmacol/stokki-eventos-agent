# -*- coding: utf-8 -*-
"""
test_cancelar_rota_iniciada_app.py

"Cancelar rota" do Planejamento em rota operada pelo NOSSO app (01/12/2026, etapa 4 do corte de
lacos com a Vuupt): a Vuupt nao sabe que a rota comecou no app e ainda responde nao iniciada; o
nosso banco sabe, e a rota nao e cancelada.

Rodar (de painel_agentes/):
    py -3.11 -m unittest test_cancelar_rota_iniciada_app -v
"""
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(_RAIZ / "roteirizacao"))

import rascunhos_rota  # noqa: E402
import rotas_client  # noqa: E402
from nucleo import em_rota  # noqa: E402

DIA = date(2026, 12, 2)


class TestCancelarRotaIniciadaNoApp(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cancelar = mock.Mock()
        for patcher in (
            mock.patch.object(rascunhos_rota, "DB_PATH", Path(self.tmp.name) / "dados.db"),
            mock.patch("mapa_util.carregar_remetentes_por_sender_id", lambda: {}),
            mock.patch.object(rascunhos_rota, "_recalcular_km_silencioso", lambda conn, rid: None),
            mock.patch.object(rascunhos_rota, "_avisar_freshhub", lambda *a, **k: None),
            mock.patch.object(rotas_client, "buscar_rota", lambda token, rid: {"route": {"id": rid, "status": "scheduled"}}),
            mock.patch.object(rotas_client, "cancelar_rota", self.cancelar),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        rascunhos_rota.criar_lote_rascunhos(DIA, [{
            "nome": "Planejamento - 02/12/2026 - #4", "start_location_base_id": 1, "start_at": "2026-12-02T09:00:00Z",
            "sublote": [{"id": 1, "code": "PS-1", "address": "Rua 1", "latitude": -23.5, "longitude": -46.6,
                         "dimension_3": 1}]}])
        conn = rascunhos_rota._conectar()
        try:
            conn.execute("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = 99")
            conn.commit()
            self.rascunho_id = conn.execute("SELECT id FROM rascunhos_rota").fetchone()["id"]
        finally:
            conn.close()

    def _status(self):
        return rascunhos_rota.buscar_rascunho(self.rascunho_id)["status"]

    def test_rota_iniciada_no_nosso_app_nao_e_cancelada(self):
        with mock.patch.object(em_rota, "execucao_da_rota", return_value={"iniciada": True, "situacoes": {1: "ENTREGUE"}}):
            r = rascunhos_rota.cancelar_rota_enviada(self.rascunho_id, "tok")
        self.assertFalse(r["ok"])
        self.assertIn("nosso app", r["erro"])
        self.cancelar.assert_not_called()
        self.assertEqual(self._status(), "ENVIADO")

    def test_rota_nao_iniciada_em_lugar_nenhum_cancela_como_sempre(self):
        with mock.patch.object(em_rota, "execucao_da_rota", return_value={"iniciada": False, "situacoes": {1: "PENDENTE"}}):
            r = rascunhos_rota.cancelar_rota_enviada(self.rascunho_id, "tok")
        self.assertTrue(r["ok"])
        self.cancelar.assert_called_once()
        self.assertEqual(self._status(), "RASCUNHO")

    def test_rota_que_o_nosso_banco_nao_conhece_vale_so_a_vuupt(self):
        with mock.patch.object(em_rota, "execucao_da_rota", return_value=None):
            self.assertTrue(rascunhos_rota.cancelar_rota_enviada(self.rascunho_id, "tok")["ok"])


if __name__ == "__main__":
    unittest.main()

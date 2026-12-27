# -*- coding: utf-8 -*-
"""
Mudar a data de um rascunho (Hugo, 22/12): a oferta ja ESCOLHIDA pelo app
acompanha a nova data e volta pra fila de push.

    py -3.11 -m unittest regras.test_ofertas_rota_mudar_data -v
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))

from regras import ofertas_rota


class TestMudarDataOferta(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(ofertas_rota, "_DB_PATH", Path(self.tmp.name) / "dados.db")
        p.start()
        self.addCleanup(p.stop)

    def _oferta(self, rascunho_id, escolhida):
        ofertas_rota.criar_ou_atualizar_oferta(rascunho_id, date(2026, 12, 22), {}, [{"agent_id": 47084}])
        if escolhida:
            ofertas_rota.aplicar_resposta_remota(rascunho_id, 47084, "2026-12-22 08:00:00")
        ofertas_rota.marcar_sincronizadas([ofertas_rota.buscar_por_rascunho(rascunho_id)["id"]])

    def test_escolhida_acompanha_e_volta_pra_fila_de_push(self):
        self._oferta(7, escolhida=True)
        self.assertEqual(ofertas_rota.listar_pendentes_de_envio(), [])
        linha = ofertas_rota.mudar_data_oferta(7, "2026-12-23")
        self.assertEqual(linha["escolhido_por"], 47084)
        self.assertEqual(ofertas_rota.buscar_por_rascunho(7)["data_alvo"], "2026-12-23")
        self.assertEqual([o["rascunho_id"] for o in ofertas_rota.listar_pendentes_de_envio()], [7])

    def test_aberta_ou_inexistente_nao_muda(self):
        self._oferta(8, escolhida=False)
        antes = ofertas_rota.buscar_por_rascunho(8)
        self.assertIsNone(ofertas_rota.mudar_data_oferta(8, "2026-12-23"))
        self.assertEqual(ofertas_rota.buscar_por_rascunho(8), antes)
        self.assertIsNotNone(antes["sincronizado_em"])
        self.assertIsNone(ofertas_rota.mudar_data_oferta(999, "2026-12-23"))


if __name__ == "__main__":
    unittest.main()

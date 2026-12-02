# -*- coding: utf-8 -*-
"""
Trava do incremento em rota de HOJE operada pelo nosso app (01/12/2026, etapa 4 do corte de lacos
com a Vuupt): a Vuupt nao sabe que a rota comecou no app; o nosso banco sabe e a rota fica bloqueada.

Rodar (da raiz):  py -3.11 -m unittest roteirizacao.test_incrementar_rotas_iniciada_app -v
"""
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import incrementar_rotas as inc  # noqa: E402


def _rota(dia: date, status="scheduled"):
    return {"id": 7, "name": "Planejamento", "status": status, "start_at": f"{dia.isoformat()}T09:00:00Z"}


class TestRotaDeHojeIniciadaNoApp(unittest.TestCase):
    def _bloqueada(self, rota, nosso):
        with mock.patch.object(inc.em_rota, "execucao_da_rota", return_value=nosso) as leitura:
            return inc._rota_e_de_hoje_ou_passada(rota), leitura

    def test_de_hoje_nao_iniciada_em_lugar_nenhum_continua_liberada(self):
        bloqueada, _ = self._bloqueada(_rota(date.today()), {"iniciada": False, "situacoes": {}})
        self.assertFalse(bloqueada)

    def test_de_hoje_iniciada_no_nosso_app_fica_bloqueada(self):
        bloqueada, _ = self._bloqueada(_rota(date.today()), {"iniciada": True, "situacoes": {1: "ENTREGUE"}})
        self.assertTrue(bloqueada)

    def test_de_hoje_que_o_nosso_banco_nao_conhece_vale_so_a_vuupt(self):
        self.assertFalse(self._bloqueada(_rota(date.today()), None)[0])
        self.assertTrue(self._bloqueada(_rota(date.today(), status="started"), None)[0])

    def test_de_amanha_nem_consulta_o_nosso_banco(self):
        bloqueada, leitura = self._bloqueada(_rota(date.today() + timedelta(days=1)), {"iniciada": True})
        self.assertFalse(bloqueada)
        leitura.assert_not_called()

    def test_de_ontem_segue_sempre_bloqueada(self):
        self.assertTrue(self._bloqueada(_rota(date.today() - timedelta(days=1)), None)[0])


if __name__ == "__main__":
    unittest.main()

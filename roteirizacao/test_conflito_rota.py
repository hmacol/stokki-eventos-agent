# -*- coding: utf-8 -*-
"""
test_conflito_rota.py

criar_rota_removendo_conflitos: pedido que "já faz parte de uma rota" sai
do lote e o resto segue. Achado 28/09: com reentrega (PS-1-R1) a regex
só pegava "PS-1", nada casava e a rota inteira caía em erro.

Rodar (da raiz):
    python -m unittest roteirizacao.test_conflito_rota -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import rotas_client


def _falso_criar_rota(conflitos: list[str]):
    """criar_rota que recusa enquanto o próximo código de `conflitos`
    estiver entre os serviços enviados."""
    chamadas = []

    def criar(token, nome, start_at, start_location_base_id, service_ids, **_):
        chamadas.append(list(service_ids))
        if conflitos and conflitos[0][1] in service_ids:
            codigo, _sid = conflitos.pop(0)
            raise Exception(f"Serviço já faz parte de uma rota: #{codigo}")
        return {"id": 999, "services": service_ids}

    return criar, chamadas


class TestConflitoRota(unittest.TestCase):
    def _rodar(self, sublote, conflitos):
        criar, chamadas = _falso_criar_rota(conflitos)
        with mock.patch.object(rotas_client, "criar_rota", side_effect=criar):
            rota, final, removidos = rotas_client.criar_rota_removendo_conflitos(
                "t", "Rota X", "2026-09-29 08:00:00", sublote, start_location_base_id=1)
        return rota, final, removidos, chamadas

    def test_reentrega_com_sufixo_sai_do_lote(self):
        sublote = [{"id": 1, "code": "#PS-100"}, {"id": 2, "code": "#PS-100-R1"}, {"id": 3, "code": "PS-200"}]
        rota, final, removidos, _ = self._rodar(sublote, [("PS-100-R1", 2)])
        self.assertIsNotNone(rota)
        self.assertEqual([s["id"] for s in final], [1, 3])
        self.assertEqual(removidos, ["PS-100-R1"])

    def test_original_nao_derruba_a_reentrega(self):
        sublote = [{"id": 1, "code": "#PS-100"}, {"id": 2, "code": "#PS-100-R1"}]
        _, final, removidos, _ = self._rodar(sublote, [("PS-100", 1)])
        self.assertEqual([s["id"] for s in final], [2])
        self.assertEqual(removidos, ["PS-100"])

    def test_servico_combinado(self):
        sublote = [{"id": 1, "code": "#PS-1, #PS-2"}, {"id": 3, "code": "PS-3"}]
        _, final, _, _ = self._rodar(sublote, [("PS-2", 1)])
        self.assertEqual([s["id"] for s in final], [3])

    def test_reentrega_pelo_titulo_sai_pelo_id_do_link(self):
        # 07/12 ('Planejamento - 08/12/2026 - #3'): o erro da Vuupt traz o TITULO do servico
        # ("#PS-45485 - ... (reentrega R1)"), nao o codigo PS-45485-R1; so o id do link identifica.
        erro = ("400 Bad Request for url https://api.vuupt.com/api/v1/routes -- corpo da resposta: "
                "{'message': 'Erro inserindo item - Serviço não pode ser atribuído porque já faz parte de uma "
                "rota: <a href=\"/manager/orders/55592851\" target=\"_blank\">#PS-45485 - 68436 / Laticinio "
                "Costa Nilo / HORTI VILA DAS FRUTAS (reentrega R1)</a>', 'status_code': 400}")
        sublote = [{"id": 55735056, "code": "#PS-46147"}, {"id": 55592851, "code": "#PS-45485-R1"},
                   {"id": 55722582, "code": "#PS-46128"}]
        chamadas = []

        def criar(token, nome, start_at, start_location_base_id, service_ids, **_):
            chamadas.append(list(service_ids))
            if 55592851 in service_ids:
                raise Exception(erro)
            return {"id": 999}

        with mock.patch.object(rotas_client, "criar_rota", side_effect=criar):
            rota, final, removidos = rotas_client.criar_rota_removendo_conflitos(
                "t", "Rota X", "2026-12-08 09:00:00", sublote, start_location_base_id=1)
        self.assertIsNotNone(rota)
        self.assertEqual([s["id"] for s in final], [55735056, 55722582])
        self.assertEqual(removidos, ["PS-45485-R1"])
        self.assertEqual(len(chamadas), 2)

    def test_id_do_link_nao_tira_o_original_com_o_mesmo_numero(self):
        # original PS-100 e reentrega PS-100-R1 no mesmo lote: o titulo do erro diz "#PS-100", mas o id e da reentrega
        erro = ('já faz parte de uma rota: <a href="/manager/orders/2">#PS-100 - x (reentrega R1)</a>')
        sublote = [{"id": 1, "code": "#PS-100"}, {"id": 2, "code": "#PS-100-R1"}]
        criar = mock.Mock(side_effect=[Exception(erro), {"id": 999}])
        with mock.patch.object(rotas_client, "criar_rota", criar):
            _, final, removidos = rotas_client.criar_rota_removendo_conflitos(
                "t", "Rota X", "2026-12-08 09:00:00", sublote, start_location_base_id=1)
        self.assertEqual([s["id"] for s in final], [1])
        self.assertEqual(removidos, ["PS-100-R1"])

    def test_codigo_desconhecido_propaga(self):
        sublote = [{"id": 1, "code": "PS-1"}]
        with mock.patch.object(rotas_client, "criar_rota",
                               side_effect=Exception("Serviço já faz parte de uma rota: #PS-9")):
            with self.assertRaises(Exception):
                rotas_client.criar_rota_removendo_conflitos(
                    "t", "Rota X", "2026-09-29 08:00:00", sublote, start_location_base_id=1)


if __name__ == "__main__":
    unittest.main()

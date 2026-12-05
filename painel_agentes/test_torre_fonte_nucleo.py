# -*- coding: utf-8 -*-
"""
test_torre_fonte_nucleo.py

Torre com torre.fonte_dados = nucleo (Hugo, 05/12): rotas, tendência, KPIs de período e "amanhã"
saem do núcleo (nucleo/rotas_torre) sem nenhuma chamada à Vuupt, e a rota de quem não usa o nosso
app leva o selo "fora do app · atualizado às HH:MM". Sem rede nem SQLite.

    py -3.11 -m unittest painel_agentes.test_torre_fonte_nucleo -v
"""
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import torre_controle as tc  # noqa: E402
from nucleo import rotas_torre  # noqa: E402

HOJE = date(2026, 12, 4)   # sexta
NUCLEO = rotas_torre.FONTE_NUCLEO
_VUUPT_PROIBIDA = mock.Mock(side_effect=AssertionError("fonte nucleo nao pode chamar a Vuupt"))


def _rota_nucleo(rota_id=900, fora_do_app=False):
    return {
        "id": rota_id, "name": "Planejamento - 04/12/2026 - #1", "agent_id": 47, "status": "started",
        "start_at": "2026-12-04 09:00:00", "_fora_do_app": fora_do_app, "_atualizado_em": "2026-12-04 10:45:00",
        "services": {"data": [
            {"id": 1, "code": "#PS-1", "title": "#PS-1 - CLI", "status": "done", "status_done": "success",
             "completed_at": "2026-12-04 11:00:00", "latitude": -23.5, "longitude": -46.6, "sender_id": 11},
            {"id": 2, "code": "#PS-2", "title": "#PS-2 - CLI", "status": "done", "status_done": "failed",
             "failed_reason_id": None, "_motivo_texto": "Cliente ausente", "completed_at": "2026-12-04 12:00:00",
             "latitude": None, "longitude": None, "sender_id": 11},
            {"id": 3, "code": "#PS-3", "title": "#PS-3 - CLI", "status": "assigned", "sender_id": 11},
        ]},
    }


class TestRotasAbertas(unittest.TestCase):
    def _coletar(self, rotas):
        with mock.patch.object(tc, "listar_rotas", _VUUPT_PROIBIDA), \
             mock.patch.object(tc.rotas_torre, "rotas_periodo", return_value=rotas) as periodo, \
             mock.patch.object(tc, "_exclusoes_da_rota", return_value=[]), \
             mock.patch.object(tc, "_rota_ids_com_exclusao_no_dia", return_value=set()), \
             mock.patch.object(tc, "_buscar_tratadas", return_value={}), \
             mock.patch.object(tc.tratativas, "enriquecer_motorista"), \
             mock.patch.object(tc, "datetime", wraps=datetime) as dt:
            dt.now.return_value = datetime(2026, 12, 4, 11, 0)
            resultado = tc._coletar_rotas_abertas("t", HOJE, {47: "Fulano"}, set(), NUCLEO)
        periodo.assert_called_once_with(date(2026, 11, 20), HOJE)
        return resultado

    def test_le_do_nucleo_e_monta_o_card_igual(self):
        rotas, agregado, brutas_hoje = self._coletar([_rota_nucleo()])
        (card,) = rotas
        self.assertEqual((card["id"], card["motorista"], card["data_rota"], card["entregues"], card["insucessos"],
                          card["estado"]), (900, "Fulano", "2026-12-04", 1, 1, "em_andamento"))
        self.assertEqual([p["situacao"] for p in card["pedidos"]], ["entregue", "insucesso", "pendente"])
        self.assertEqual(agregado["insucessos_lista"][0]["motivo_insucesso"], "Cliente ausente")
        self.assertEqual(len(brutas_hoje), 1)
        self.assertFalse(card["fora_do_app"])

    def test_rota_fora_do_app_leva_selo_com_a_hora(self):
        (card,), _, _ = self._coletar([_rota_nucleo(fora_do_app=True)])
        self.assertTrue(card["fora_do_app"])
        self.assertEqual(card["atualizado_em"], "10:45")


class TestTendenciaKpisAmanha(unittest.TestCase):
    def test_tendencia_pula_fim_de_semana_e_divide_sucesso_e_falha(self):
        contagem = {"2026-12-03": (10, 2), "2026-12-04": (5, 0), "2026-12-02": (0, 0)}
        with mock.patch.object(tc.rotas_torre, "concluidos_por_dia", side_effect=lambda dias: {
                d.isoformat(): contagem.get(d.isoformat(), (0, 0)) for d in dias}) as cpd, \
             mock.patch.object(tc, "_eh_fim_de_semana", side_effect=lambda d: d.weekday() >= 5):
            dados = tc._tendencia_com_cache(_VUUPT_PROIBIDA, date(2026, 12, 7), NUCLEO)   # segunda
        self.assertEqual([d["data"] for d in dados],
                         ["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
                          "2026-12-07"])
        self.assertEqual(dados[4], {"rotulo": "03/12", "data": "2026-12-03", "total": 10, "sucesso": 8, "falha": 2})
        cpd.assert_called_once()

    def test_kpis_de_periodo_leem_o_nucleo_sem_cache(self):
        with mock.patch.object(tc, "listar_rotas", _VUUPT_PROIBIDA), \
             mock.patch.object(tc.rotas_torre, "rotas_periodo", return_value=[_rota_nucleo()]) as periodo:
            tc._cache_kpis_periodo.clear()
            kpis = tc._montar_kpis_periodo("t", HOJE, [_rota_nucleo()], 10, NUCLEO)
        self.assertEqual(kpis["dia"]["atual"]["entregues"], 1)
        self.assertEqual(kpis["dia"]["atual"]["motivos_insucesso"], [{"motivo": "Cliente ausente", "qtd": 1}])
        self.assertEqual(tc._cache_kpis_periodo, {})
        # período fechado no dia: o fim exclusivo da Torre vira o último dia inclusive do núcleo
        self.assertIn(mock.call(date(2026, 12, 3), date(2026, 12, 3)), periodo.call_args_list)

    def test_amanha_conta_rotas_no_nucleo(self):
        with mock.patch.object(tc.rascunhos_rota, "listar_rascunhos_do_dia", return_value=[]), \
             mock.patch.object(tc, "listar_rotas", _VUUPT_PROIBIDA), \
             mock.patch.object(tc.rotas_torre, "contar_rotas_dia", return_value=4) as contar, \
             mock.patch("planejamento_rotas._badges_trava", return_value=[]):
            resumo = tc._resumo_amanha(HOJE, "t", NUCLEO)
        contar.assert_called_once_with(date(2026, 12, 5))
        self.assertEqual(resumo["rotas_vuupt"], 4)

    def test_rota_cancelada_pega_nome_no_nucleo(self):
        with mock.patch.object(tc.rotas_torre, "rota_por_vuupt_id", return_value={"name": "Rota X", "agent_id": 47}), \
             mock.patch("rotas_client.buscar_rota", _VUUPT_PROIBIDA), \
             mock.patch.object(tc, "_exclusoes_por_rota", return_value=[]):
            card = tc._montar_card_rota_cancelada("t", HOJE, 55, {47: "Fulano"}, NUCLEO)
        self.assertEqual((card["nome"], card["motorista"]), ("Rota X", "Fulano"))


class TestAuxiliares(unittest.TestCase):
    def test_motivo_usa_o_texto_do_app_so_sem_id(self):
        self.assertEqual(tc._texto_motivo({"failed_reason_id": None, "_motivo_texto": "Fechado"}), "Fechado")
        with mock.patch.object(tc, "texto_do_motivo", return_value="Do de-para") as tdm:
            self.assertEqual(tc._texto_motivo({"failed_reason_id": 7, "_motivo_texto": "Fechado"}), "Do de-para")
        tdm.assert_called_once_with(7)

    def test_hora_da_atualizacao(self):
        agora = datetime(2026, 12, 4, 11, 0)
        self.assertEqual(tc._hora_atualizacao("2026-12-04 10:45:08", agora), "10:45")
        self.assertEqual(tc._hora_atualizacao("2026-12-03 18:45:08", agora), "03/12 18:45")
        self.assertIsNone(tc._hora_atualizacao(None, agora))


if __name__ == "__main__":
    unittest.main()

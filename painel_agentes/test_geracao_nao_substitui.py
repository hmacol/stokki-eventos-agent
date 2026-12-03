# -*- coding: utf-8 -*-
"""
test_geracao_nao_substitui.py

A geracao automatica das 16h nao substitui o que ja foi planejado (Hugo, 01/12/2026: naquele dia o
lote novo repetiu 103 pedidos de rotas enviadas e escondeu 3 rascunhos em edicao). Aqui: o que a
geracao precisa saber dos rascunhos (quem ja esta planejado, qual lote continuar, proximo #N).

Rodar (de painel_agentes/):
    py -3.11 -m unittest test_geracao_nao_substitui -v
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

DIA = date(2026, 12, 2)
OUTRO_DIA = date(2026, 12, 3)
ANTES = date(2026, 12, 1)


def _rota(nome, ids, agent_id=None):
    return {"nome": nome, "start_location_base_id": 1, "start_at": "2026-12-02T09:00:00Z", "agent_id": agent_id,
            "sublote": [{"id": i, "code": f"PS-{i}", "address": f"Rua {i}", "latitude": -23.5, "longitude": -46.6,
                         "dimension_3": 1} for i in ids]}


class TestGeracaoNaoSubstitui(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patcher in (
            mock.patch.object(rascunhos_rota, "DB_PATH", Path(self.tmp.name) / "dados.db"),
            mock.patch("mapa_util.carregar_remetentes_por_sender_id", lambda: {}),
            mock.patch.object(rascunhos_rota, "_recalcular_km_silencioso", lambda conn, rid: None),
            mock.patch.object(rascunhos_rota, "_avisar_freshhub", lambda *a, **k: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        # o dia como estava em 01/12 as 16h: lote das 14h42 com #4 enviada, #12 em edicao, #13 descartada
        self.lote = rascunhos_rota.criar_lote_rascunhos(DIA, [
            _rota("Planejamento - 02/12/2026 - #4", [1, 2], agent_id=10),
            _rota("Planejamento - 02/12/2026 - #12", [3], agent_id=20),
            _rota("Planejamento - 02/12/2026 - #13", [4], agent_id=30),
        ])
        self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = 99 WHERE nome LIKE '%#4'")
        self._sql("UPDATE rascunhos_rota SET status = 'DESCARTADO' WHERE nome LIKE '%#13'")

    def _sql(self, sql, params=()):
        conn = rascunhos_rota._conectar()
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    def test_enviada_e_rascunho_em_edicao_contam_descartada_nao(self):
        self.assertEqual(rascunhos_rota.service_ids_em_rascunho_vivo(ANTES), {1, 2, 3})

    def test_olha_toda_data_de_hoje_em_diante(self):
        rascunhos_rota.criar_lote_rascunhos(OUTRO_DIA, [_rota("Planejamento - 03/12/2026 - #1", [7])])
        self.assertEqual(rascunhos_rota.service_ids_em_rascunho_vivo(ANTES), {1, 2, 3, 7})
        self.assertEqual(rascunhos_rota.service_ids_em_rascunho_vivo(OUTRO_DIA), {7})

    def test_lote_ativo_e_o_que_a_geracao_continua(self):
        self.assertEqual(rascunhos_rota.lote_ativo(DIA), self.lote)
        self.assertIsNone(rascunhos_rota.lote_ativo(OUTRO_DIA))

    def test_rota_nova_no_mesmo_lote_nao_esconde_o_rascunho_em_edicao(self):
        import criar_rotas_diarias as crd
        indice, contagem = crd.continuar_do_planejado(rascunhos_rota.listar_rascunhos_do_dia(DIA))
        self.assertEqual((indice, contagem), (13, {10: 1, 20: 1}))   # #13 descartada nao conta; segue do #12
        rascunhos_rota.criar_lote_rascunhos(DIA, [_rota(f"Planejamento - 02/12/2026 - #{indice}", [5])],
                                            lote_id=rascunhos_rota.lote_ativo(DIA))
        nomes = sorted(r["nome"].split("#")[1] for r in rascunhos_rota.listar_rascunhos_do_dia(DIA))
        self.assertEqual(nomes, ["12", "13", "4"])   # a enviada, a em edicao e a nova, todas na tela

    def test_tirar_ja_planejados(self):
        import criar_rotas_diarias as crd
        pool = [{"id": 1, "code": "#PS-1"}, {"id": 3, "code": "#PS-3"}, {"id": 5, "code": "#PS-5"}, {"id": -9, "code": "#PS-9"}]
        livres, fora = crd.tirar_ja_planejados(pool, rascunhos_rota.service_ids_em_rascunho_vivo(ANTES))
        self.assertEqual(([s["id"] for s in livres], [s["id"] for s in fora]), ([5, -9], [1, 3]))


if __name__ == "__main__":
    unittest.main()

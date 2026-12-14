# -*- coding: utf-8 -*-
"""
Rotas nascem sem motorista (Hugo, 14/12): a roteirizacao (rodada das 16h e
botao Roteirizar) nao sugere mais motorista; quem aloca e o botao
"Alocar confirmados" do planejamento.
Rodar (de roteirizacao/): py -3.11 -m unittest test_roteirizacao_sem_motorista -v
"""
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import criar_rotas_diarias as crd

TERCA = date(2026, 9, 29)


def _servico(i, caixas=1):
    return {"id": i, "code": f"#PS-{1000 + i}", "address": f"Rua {i}, Sao Paulo - SP, 01000-000, Brasil",
            "_nivel_dificuldade": 1, "_tipo_carga": "Seco", "latitude": -23.54, "longitude": -46.63,
            "dimension_3": caixas, "sender_id": 1, "created_at": "2026-09-28 15:00:00"}


class TestRoteirizarSemMotorista(unittest.TestCase):
    def setUp(self):
        # um motorista elegivel pra qualquer rota: mesmo com ele no cadastro, a rota nasce vazia
        from tempfile import TemporaryDirectory
        from regras import disponibilidade_motoristas, prioridade_ofertas
        from regras.preferencias_motoristas import CatalogoMotoristas, MotoristaPreferencias
        import alocacao_motoristas
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fulano = MotoristaPreferencias(
            agent_id=7, vehicle_id=70, nome="Fulano", aceita_viagens=True, dias_disponiveis=list(range(7)),
            max_rotas_dia=5, ativo=True, zonas_preferidas=[])
        for patcher in (
            mock.patch.object(CatalogoMotoristas, "carregar", return_value=mock.Mock(motoristas=[fulano])),
            mock.patch.object(disponibilidade_motoristas, "_DB_PATH", Path(tmp.name) / "d.db"),
            mock.patch.object(prioridade_ofertas, "_DB_PATH", Path(tmp.name) / "nao_existe.db"),
            mock.patch.object(alocacao_motoristas, "classificar_rota_viagem", lambda *a, **k: False),
            mock.patch.object(alocacao_motoristas, "classificar_rota_zona", lambda *a, **k: None),
            mock.patch.object(alocacao_motoristas, "sublote_em_area_rodizio", lambda *a, **k: False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _rascunhos(self, *sublotes):
        plano = {"label": "Geral", "modelo": "X", "sublotes": list(sublotes),
                 "rotas_fracas": {"juntadas": 0, "motivos": {}, "receptoras": set()}}
        patches = dict(
            carregar_niveis=mock.Mock(return_value={}), carregar_horarios=mock.Mock(return_value={}),
            carregar_ajustes_manuais=mock.Mock(return_value={}),
            carregar_tipos_carga_por_sender=mock.Mock(return_value={}), _preparar_janelas=mock.Mock(),
            geocodificar=mock.Mock(return_value=None), planejar_sublotes=mock.Mock(return_value=[plano]),
            classificar_rota_viagem=mock.Mock(return_value=False), classificar_rota_zona=mock.Mock(return_value=None),
            estimar_tempo_rota=mock.Mock(return_value=1.0),
        )
        servicos = [s for sub in sublotes for s in sub]
        with mock.patch.multiple(crd, **patches):
            return crd.roteirizar_para_rascunhos(servicos, TERCA, config={"google_maps": {}})

    def test_rascunho_da_manha_nasce_sem_motorista(self):
        rascunhos = self._rascunhos([_servico(1), _servico(2)], [_servico(3)])
        self.assertEqual([(r["agent_id"], r["vehicle_id"], r["motorista_nome"]) for r in rascunhos],
                         [(None, None, None), (None, None, None)])

    def test_criador_nao_conhece_mais_a_alocacao(self):
        for nome in ("selecionar_motorista_equitativo", "contar_motoristas_elegiveis"):
            self.assertFalse(hasattr(crd, nome), nome)


if __name__ == "__main__":
    unittest.main()

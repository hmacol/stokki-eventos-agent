# -*- coding: utf-8 -*-
"""
Botao "Avisar motoristas (WhatsApp)" do planejamento (Hugo, 14/12): alem de quem tem rota,
avisa quem confirmou presenca na data (linha disponivel = 1 em disponibilidade_motoristas)
e ficou sem rota. Quem nao confirmou nao recebe nada.
Rodar (de painel_agentes/): py -3.11 -m unittest test_avisar_escala_sem_rota -v
"""
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import notificar_whatsapp as nw  # noqa: E402
import planejamento_rotas  # noqa: E402
import rascunhos_rota  # noqa: E402
from regras.preferencias_motoristas import MotoristaPreferencias  # noqa: E402

DIA = date(2026, 12, 15)
LALAMOVE = 99


def _motorista(agent_id, nome, telefone="11988880000", ativo=True):
    return MotoristaPreferencias(agent_id=agent_id, vehicle_id=agent_id * 10, nome=nome, aceita_viagens=True,
                                 dias_disponiveis=list(range(7)), max_rotas_dia=1, ativo=ativo,
                                 zonas_preferidas=[], telefone=telefone)


def _rota(numero, agent_id, paradas=2, status="RASCUNHO"):
    return {"nome": f"Planejamento - 15/12/2026 - #{numero}", "agent_id": agent_id, "motorista_nome": None,
            "status": status, "zona": "ZONA NORTE", "start_at": "2026-12-15T09:00:00Z",
            "paradas": [{"id": i} for i in range(paradas)]}


class TestAvisarEscalaSemRota(unittest.TestCase):
    def _avisar(self, motoristas, rascunhos, ajustes):
        enviados = []

        def envio(data_alvo, agent_id, telefone, texto, config, modo_teste=False):
            enviados.append((agent_id, texto))
            return "enviado"

        with mock.patch.object(planejamento_rotas, "_carregar_config", return_value={}), \
                mock.patch.object(planejamento_rotas, "_dados_lalamove", return_value={"agent_id": LALAMOVE}), \
                mock.patch.object(planejamento_rotas.CatalogoMotoristas, "carregar",
                                  return_value=mock.Mock(motoristas=motoristas)), \
                mock.patch.object(rascunhos_rota, "listar_rascunhos_do_dia", return_value=rascunhos), \
                mock.patch.object(planejamento_rotas, "carregar_ajustes_dia", return_value=ajustes), \
                mock.patch.object(nw, "avisar_motorista_escala", side_effect=envio), \
                mock.patch.object(nw.chaves_sistema, "ligado", return_value=False):
            resultado = planejamento_rotas.avisar_escala_motoristas(DIA)
        return resultado, dict(enviados)

    def test_confirmado_sem_rota_recebe_aviso_de_sem_rota(self):
        ana, beto = _motorista(1, "Ana Souza"), _motorista(2, "Beto Lima")
        confirmou = {"disponivel": True, "motivo": None}
        r, textos = self._avisar([ana, beto], [_rota(1, 1)], {1: confirmou, 2: confirmou})
        self.assertIn("Você está escalado", textos[1])
        self.assertEqual(textos[2], nw.texto_sem_rota_motorista("Beto", DIA))
        self.assertEqual(r["sem_rota"], [{"agent_id": 2, "nome": "Beto Lima", "situacao": "enviado"}])
        self.assertEqual([m["agent_id"] for m in r["motoristas"]], [1])

    def test_quem_nao_confirmou_nao_recebe_nada(self):
        ana, beto, caio = _motorista(1, "Ana Souza"), _motorista(2, "Beto Lima"), _motorista(3, "Caio Reis")
        r, textos = self._avisar([ana, beto, caio], [_rota(1, 1)],
                                 {3: {"disponivel": False, "motivo": "atestado"}})
        self.assertEqual(sorted(textos), [1])
        self.assertEqual(r["sem_rota"], [])

    def test_inativo_e_lalamove_confirmados_ficam_de_fora(self):
        confirmou = {"disponivel": True, "motivo": None}
        r, textos = self._avisar([_motorista(4, "Davi Inativo", ativo=False), _motorista(LALAMOVE, "Lalamove")],
                                 [], {4: confirmou, LALAMOVE: confirmou})
        self.assertEqual(textos, {})
        self.assertEqual(r["sem_rota"], [])

    def test_rota_enviada_conta_como_rota(self):
        confirmou = {"disponivel": True, "motivo": None}
        r, textos = self._avisar([_motorista(1, "Ana Souza")], [_rota(1, 1, status="ENVIADO")], {1: confirmou})
        self.assertIn("Você está escalado", textos[1])
        self.assertEqual(r["sem_rota"], [])

    def test_rota_sem_parada_nao_vira_aviso_de_sem_rota(self):
        # motorista preso num rascunho ainda vazio: estado indefinido, nao recebe nenhum dos dois avisos
        confirmou = {"disponivel": True, "motivo": None}
        r, textos = self._avisar([_motorista(1, "Ana Souza")], [_rota(1, 1, paradas=0)], {1: confirmou})
        self.assertEqual(textos, {})
        self.assertEqual(r["sem_rota"], [])

    def test_confirmado_sem_rota_e_sem_telefone_aparece_no_resultado(self):
        confirmou = {"disponivel": True, "motivo": None}
        r, textos = self._avisar([_motorista(2, "Beto Lima", telefone=None)], [], {2: confirmou})
        self.assertEqual(textos, {})
        self.assertEqual(r["sem_telefone"], ["Beto Lima"])
        self.assertEqual(r["sem_rota"], [])

    def test_sem_rota_sai_em_ordem_alfabetica(self):
        confirmou = {"disponivel": True, "motivo": None}
        r, _ = self._avisar([_motorista(2, "Zeca Alves"), _motorista(3, "ana Souza")], [],
                            {2: confirmou, 3: confirmou})
        self.assertEqual([m["nome"] for m in r["sem_rota"]], ["ana Souza", "Zeca Alves"])


if __name__ == "__main__":
    unittest.main()

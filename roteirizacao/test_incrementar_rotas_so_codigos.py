# -*- coding: utf-8 -*-
"""
test_incrementar_rotas_so_codigos.py -- incrementar_rotas.main(so_codigos=...) (rodada Cross das 19h40,
Hugo 30/11): só os pedidos da seleção passam pelo incremento (o resto do pool não é tocado, nem pelo dia
fixo) e o main devolve o destino de cada um: rota enviada, rascunho, já em rota ou pendente com o motivo.

Rodar (da raiz):  py -3.11 -m unittest roteirizacao.test_incrementar_rotas_so_codigos -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import incrementar_rotas as inc  # noqa: E402
from test_incrementar_rotas import TestMainComRascunho, _servico  # noqa: E402

RASCUNHO_ABERTO = [{"id": 7, "status": "RASCUNHO", "paradas": []}]


class TestSoCodigos(TestMainComRascunho):
    # herdados da base rodam lá; aqui só a seleção
    test_sem_rota_enviada_vai_pro_rascunho_e_pula_quem_ja_esta_nele = None
    test_modo_teste_repassa_pro_rascunho = None
    test_sem_rota_e_sem_rascunho_aberto_e_erro = None
    test_pausado_fica_fora_do_pool_antes_do_dia_fixo = None
    test_reentrega_do_pausado_fica_fora = None

    def test_so_o_selecionado_passa_pelo_dia_fixo_e_vai_pro_rascunho(self):
        self._rodar([], RASCUNHO_ABERTO, so_codigos={"PS-1"})
        self.assertEqual([s["id"] for s in self.aplicar_dia_fixo.call_args[0][0]], [1])
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [1])
        self.assertEqual(self.resultado["selecionados"], 1)
        self.assertEqual(self.resultado["em_rascunho"], ["#PS-1"])
        self.assertEqual(self.resultado["em_rota"], [])
        self.assertEqual(self.resultado["pendentes"], [])
        self.assertIsNone(self.resultado["erro"])

    def test_reentrega_nao_entra_na_selecao(self):
        pool = [_servico(1), dict(_servico(3), code="#PS-1-R1")]
        self._rodar([], RASCUNHO_ABERTO, pool=pool, so_codigos={"PS-1"})
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [1])
        self.assertEqual(self.resultado["selecionados"], 1)

    def test_codigo_combinado_entra_se_uma_parte_esta_na_selecao(self):
        pool = [dict(_servico(1), code="#PS-1, #PS-9"), _servico(2)]
        self._rodar([], RASCUNHO_ABERTO, pool=pool, so_codigos={"PS-9"},
                    res_rascunho={"alocados": [{"codigo": "#PS-1, #PS-9"}], "orfaos": []})
        self.assertEqual(self.resultado["em_rascunho"], ["#PS-1, #PS-9"])

    def test_quem_nao_coube_vira_pendente_com_motivo(self):
        self._rodar([], RASCUNHO_ABERTO, so_codigos={"PS-1", "PS-2"},
                    res_rascunho={"alocados": [{"codigo": "#PS-1"}], "orfaos": ["#PS-2"]})
        self.assertEqual(self.resultado["em_rascunho"], ["#PS-1"])
        self.assertEqual(self.resultado["pendentes"], [{"codigo": "#PS-2", "motivo": "sem rota com espaço"}])

    def test_quem_ja_esta_em_rascunho_nao_e_pendente_nem_entrou(self):
        rascunhos = [{"id": 7, "status": "RASCUNHO", "paradas": [{"service_id": 2}]}]
        self._rodar([], rascunhos, so_codigos={"PS-1", "PS-2"})
        self.assertEqual(self.resultado["ja_em_rota"], ["#PS-2"])
        self.assertEqual(self.resultado["em_rascunho"], ["#PS-1"])
        self.assertEqual(self.resultado["pendentes"], [])

    def test_quem_esta_em_rota_de_outro_dia_e_ja_em_rota(self):
        # Mudar data (regra 23): rascunho vivo de outro dia tambem e "ja em rota", nunca pendente
        self._rodar([], RASCUNHO_ABERTO, so_codigos={"PS-1", "PS-2"}, vivos={2})
        self.assertEqual(self.resultado["ja_em_rota"], ["#PS-2"])
        self.assertEqual(self.resultado["em_rascunho"], ["#PS-1"])
        self.assertEqual(self.resultado["pendentes"], [])

    def test_pausado_da_selecao_vira_pendente(self):
        self._rodar([], RASCUNHO_ABERTO, so_codigos={"PS-1", "PS-2"}, pausados={"PS-1"},
                    res_rascunho={"alocados": [{"codigo": "#PS-2"}], "orfaos": []})
        self.assertEqual(self.resultado["pendentes"],
                         [{"codigo": "#PS-1", "motivo": "em espera a pedido do cliente"}])

    def test_sem_rota_nem_rascunho_aberto_todos_pendentes_com_o_erro(self):
        resumo = self._rodar([], [{"id": 7, "status": "ENVIADO", "paradas": []}], so_codigos={"PS-1"})
        self.assertEqual(resumo["status"], "erro")
        self.assertIn("Nenhuma rota de hoje", self.resultado["erro"])
        self.assertEqual(self.resultado["pendentes"], [{"codigo": "#PS-1", "motivo": "incremento não concluído"}])

    # Data automática (pedido que chegou depois do corte das 14h ganha D+2): na seleção ela não segura
    # o pedido (Hugo, 30/11). data_alvo do harness = 06/10/2026.
    def _pool_com_data(self, **extra):
        return [dict(_servico(1), scheduled_start="2026-10-07T08:00:00-03:00", **extra), _servico(2)]

    def _rodar_com_regra(self, regra, pool, so_codigos):
        with mock.patch.object(inc, "regra_dia_fixo_do_servico", return_value=regra):
            self._rodar([], RASCUNHO_ABERTO, pool=pool, so_codigos=so_codigos,
                        res_rascunho={"alocados": [], "orfaos": []})

    def test_data_automatica_nao_segura_o_pedido_da_selecao(self):
        self._rodar_com_regra(None, self._pool_com_data(_data_automatica=True), {"PS-1"})
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [1])
        self.assertEqual(self.resultado["pendentes"], [])

    def test_data_do_cliente_continua_segurando(self):
        self._rodar_com_regra(None, self._pool_com_data(), {"PS-1"})
        self.inc_rascunho.assert_not_called()
        self.assertEqual(self.resultado["pendentes"], [{"codigo": "#PS-1", "motivo": "agendado pra outra data"}])

    def test_data_automatica_em_regiao_de_dia_fixo_continua_segurando(self):
        self._rodar_com_regra({"nome": "Sorocaba"}, self._pool_com_data(_data_automatica=True), {"PS-1"})
        self.inc_rascunho.assert_not_called()
        self.assertEqual(self.resultado["pendentes"], [{"codigo": "#PS-1", "motivo": "agendado pra outra data"}])

    def test_sem_selecao_a_data_automatica_segura_como_antes(self):
        self._rodar_com_regra(None, self._pool_com_data(_data_automatica=True), None)
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [2])

    def test_selecao_sem_ninguem_no_pool_sai_sem_tocar_em_nada(self):
        self._rodar([], RASCUNHO_ABERTO, so_codigos={"PS-99"})
        self.inc_rascunho.assert_not_called()
        self.assertEqual(self.resultado["selecionados"], 0)
        self.assertEqual(self.resultado["pendentes"], [])

    def test_sem_selecao_o_pool_inteiro_entra_como_antes(self):
        self._rodar([], RASCUNHO_ABERTO)
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [1, 2])
        self.assertEqual(self.resultado["selecionados"], 2)


if __name__ == "__main__":
    unittest.main()

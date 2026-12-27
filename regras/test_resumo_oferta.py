# -*- coding: utf-8 -*-
"""
Testes de regras/resumo_oferta.py: a quantidade de entregas da oferta
conta endereços diferentes, não pedidos (Hugo, 24/12).

    py -3.11 -m unittest regras.test_resumo_oferta -v
"""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))

from regras import resumo_oferta  # noqa: E402

RUA_A = "Rua das Flores, 100, Centro, Campinas - SP, 13010-000, Brasil"
RUA_B = "Av. Brasil, 2000, Jardim, Campinas - SP, 13020-000, Brasil"


class ContarEnderecos(unittest.TestCase):
    def test_pedidos_do_mesmo_endereco_contam_uma_entrega(self):
        paradas = [{"endereco": RUA_A} for _ in range(8)]
        self.assertEqual(resumo_oferta.contar_enderecos(paradas), 1)

    def test_enderecos_diferentes_contam_separado(self):
        paradas = [{"endereco": RUA_A}, {"endereco": RUA_B}, {"endereco": RUA_A}]
        self.assertEqual(resumo_oferta.contar_enderecos(paradas), 2)

    def test_maiuscula_e_espaco_sobrando_nao_separam(self):
        paradas = [{"endereco": RUA_A}, {"endereco": "  " + RUA_A.upper().replace(", ", ",  ") + " "}]
        self.assertEqual(resumo_oferta.contar_enderecos(paradas), 1)

    def test_parada_sem_endereco_conta_sozinha(self):
        paradas = [{"endereco": RUA_A}, {"endereco": None}, {"endereco": ""}, {}]
        self.assertEqual(resumo_oferta.contar_enderecos(paradas), 4)

    def test_sem_paradas(self):
        self.assertEqual(resumo_oferta.contar_enderecos([]), 0)

    def test_juntar_fica_com_a_primeira_de_cada_endereco_na_ordem_da_rota(self):
        paradas = [{"endereco": RUA_A, "codigo": "1"}, {"endereco": RUA_B, "codigo": "2"},
                   {"endereco": RUA_A.lower(), "codigo": "3"}, {"endereco": None, "codigo": "4"}, {"endereco": "", "codigo": "5"}]
        self.assertEqual([p["codigo"] for p in resumo_oferta.juntar_enderecos(paradas)], ["1", "2", "4", "5"])


class MontarResumo(unittest.TestCase):
    def test_total_paradas_e_por_endereco_e_o_resto_segue_por_pedido(self):
        avisar = types.SimpleNamespace(_zona_da_rota=lambda sublote, api_key: "CAMPINAS")
        romaneios = types.SimpleNamespace(calcular_peso_paradas=lambda paradas: (30.0, len(paradas), len(paradas)))
        paradas = [{"endereco": RUA_A, "volume_caixas": 2, "nivel_dificuldade": 1},
                   {"endereco": RUA_A, "volume_caixas": 3, "nivel_dificuldade": 1},
                   {"endereco": RUA_B, "volume_caixas": 1, "nivel_dificuldade": 2}]
        with mock.patch.dict(sys.modules, {"avisar_motoristas_rotas": avisar, "gerar_pdf_romaneios": romaneios}):
            resumo = resumo_oferta.montar_resumo(paradas)
        self.assertEqual(resumo["total_paradas"], 2)                       # 3 pedidos, 2 endereços
        self.assertEqual(resumo["total_caixas"], 6)
        self.assertEqual(sum(resumo["paradas_por_nivel"].values()), 3)     # níveis e peso seguem por pedido
        self.assertEqual(resumo["peso_paradas_com_dado"], 3)


if __name__ == "__main__":
    unittest.main()

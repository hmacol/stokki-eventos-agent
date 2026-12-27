# -*- coding: utf-8 -*-
"""py -3.11 -m unittest agente_logistica.test_data_devida"""
import unittest
from datetime import date, datetime, time

from agente_logistica.data_devida import (
    AGUARDANDO_DATA_CLIENTE, RETIRADA, SEM_CADASTRO_NUCLEO, Pedido, calcular,
)

SP = "Rua Augusta, 1000 - Consolação, São Paulo - SP, 01304-001"
CAMPINAS = "Av. Francisco Glicério, 100 - Centro, Campinas - SP, 13012-100"
TODOS = list(range(7))
CORTE = time(13, 0)


class CalcularTest(unittest.TestCase):
    def _p(self, **k):
        base = dict(entrada_em=datetime(2026, 11, 9, 10, 0), endereco=SP, dias_cliente=TODOS, corte=CORTE)
        return Pedido(**{**base, **k})

    def test_grande_sp_e_o_terceiro_dia_util(self):
        r = calcular(self._p())
        self.assertEqual((r.data, r.fonte, r.tipo_atendimento), (date(2026, 11, 12), "PRAZO_3DU", "GRANDE_SP"))

    def test_grande_sp_ignora_primeira_gravada_anterior_ao_prazo(self):
        self.assertEqual(calcular(self._p(primeira_gravada=date(2026, 11, 10))).data, date(2026, 11, 12))

    def test_primeira_gravada_depois_do_prazo_vale_e_marca_teto(self):
        r = calcular(self._p(primeira_gravada=date(2026, 11, 16)))
        self.assertEqual((r.data, r.fonte, r.teto_estourado), (date(2026, 11, 16), "PRIMEIRA_GRAVADA", True))

    def test_cliente_que_so_recebe_sexta_estoura_o_teto(self):
        r = calcular(self._p(dias_cliente=[4]))
        self.assertEqual((r.data, r.fonte, r.teto_estourado), (date(2026, 11, 13), "RECALCULADA", True))

    def test_feriado_nao_conta_no_prazo(self):     # 20/11/2026 = Consciencia Negra
        self.assertEqual(calcular(self._p(entrada_em=datetime(2026, 11, 18, 9, 0))).data, date(2026, 11, 24))

    def test_data_do_cliente_vence_tudo(self):
        r = calcular(self._p(data_cliente=date(2026, 11, 20), primeira_gravada=date(2026, 11, 10)))
        self.assertEqual((r.data, r.fonte), (date(2026, 11, 20), "CLIENTE"))

    def test_dia_fixo_usa_a_primeira_gravada(self):
        r = calcular(self._p(endereco=CAMPINAS, primeira_gravada=date(2026, 11, 11)))
        self.assertEqual((r.data, r.fonte, r.tipo_atendimento), (date(2026, 11, 11), "PRIMEIRA_GRAVADA", "DIA_FIXO"))

    def test_dia_fixo_sem_gravada_recalcula(self):
        r = calcular(self._p(endereco=CAMPINAS))
        self.assertEqual((r.data, r.fonte), (date(2026, 11, 11), "RECALCULADA"))

    def test_redespacho_e_so_o_rotulo(self):
        self.assertEqual(calcular(self._p(endereco=CAMPINAS, redespacho=True)).tipo_atendimento, "REDESPACHO")

    def test_retirada_nunca_tem_data(self):
        r = calcular(self._p(sem_data_motivo=RETIRADA, data_cliente=date(2026, 11, 20)))
        self.assertEqual((r.data, r.fonte, r.sem_data_motivo), (None, "SEM_DATA", RETIRADA))

    def test_aguardando_data_do_cliente_sem_data(self):
        self.assertIsNone(calcular(self._p(sem_data_motivo=AGUARDANDO_DATA_CLIENTE)).data)

    def test_cliente_informou_a_data_deixa_de_estar_sem_data(self):
        r = calcular(self._p(sem_data_motivo=AGUARDANDO_DATA_CLIENTE, data_cliente=date(2026, 11, 17)))
        self.assertEqual(r.data, date(2026, 11, 17))

    def test_sem_endereco_fica_sem_data(self):
        r = calcular(self._p(endereco=""))
        self.assertEqual((r.data, r.sem_data_motivo), (None, SEM_CADASTRO_NUCLEO))

    def test_explicacao_nunca_vem_vazia(self):
        self.assertTrue(calcular(self._p()).explicacao)


if __name__ == "__main__":
    unittest.main()

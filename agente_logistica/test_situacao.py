# -*- coding: utf-8 -*-
import unittest
from datetime import date, datetime

from agente_logistica.situacao import (ATRASADO, EM_RISCO, NO_PRAZO, SEM_DATA,
                                       Fatos, classificar)

D = date(2026, 11, 12)   # quinta


class TestClassificar(unittest.TestCase):
    def _f(self, **k):
        return Fatos(**{**dict(data_vigente=D), **k})

    def _c(self, f, *quando):
        return classificar(f, datetime(*quando))

    def test_sem_data(self):
        s = self._c(self._f(data_vigente=None, sem_data_rotulo="retirada no galpão"), 2026, 11, 10, 9, 0)
        self.assertEqual((s.nivel, s.motivo), (SEM_DATA, "retirada no galpão"))

    def test_dia_seguinte_sem_entrega_e_atrasado(self):
        f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True)
        self.assertEqual(self._c(f, 2026, 11, 13, 0, 1).nivel, ATRASADO)

    def test_planejado_para_depois_e_atrasado_na_hora(self):
        s = self._c(self._f(planejado_para=date(2026, 11, 13)), 2026, 11, 10, 9, 0)
        self.assertEqual(s.nivel, ATRASADO)
        self.assertIn("13/11", s.motivo)

    def test_em_espera_antes_das_16h_da_vespera_ainda_no_prazo(self):
        self.assertEqual(self._c(self._f(em_espera=True, planejado_para=D), 2026, 11, 11, 15, 59).nivel, NO_PRAZO)

    def test_em_espera_as_16h_da_vespera_e_risco_marco_1(self):
        s = self._c(self._f(em_espera=True, planejado_para=D), 2026, 11, 11, 16, 0)
        self.assertEqual((s.nivel, s.marco), (EM_RISCO, 1))

    def test_marco_1_usa_o_dia_util_anterior(self):      # D = segunda 23/11; sexta 20/11 e feriado
        f = Fatos(data_vigente=date(2026, 11, 23), em_espera=True, planejado_para=date(2026, 11, 23))
        self.assertEqual(classificar(f, datetime(2026, 11, 19, 16, 0)).marco, 1)
        self.assertEqual(classificar(f, datetime(2026, 11, 19, 15, 0)).nivel, NO_PRAZO)

    def test_sem_rota_as_22h30_da_vespera_e_risco_marco_2(self):
        self.assertEqual(self._c(self._f(), 2026, 11, 11, 22, 29).nivel, NO_PRAZO)
        self.assertEqual(self._c(self._f(), 2026, 11, 11, 22, 30).marco, 2)

    def test_rascunho_nao_enviado_as_5h30_e_marco_3(self):
        self.assertEqual(self._c(self._f(planejado_para=D), 2026, 11, 12, 5, 30).marco, 3)

    def test_rota_enviada_sem_motorista_e_marco_3(self):
        self.assertEqual(self._c(self._f(planejado_para=D, rota_enviada=True), 2026, 11, 12, 6, 0).marco, 3)

    def test_rota_nao_iniciada_as_10h_e_marco_4(self):
        f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True)
        self.assertEqual(self._c(f, 2026, 11, 12, 10, 0).marco, 4)

    def test_insucesso_no_dia_e_marco_5(self):
        f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True,
                    insucesso_em=datetime(2026, 11, 12, 11, 0), insucesso_motivo="cliente fechado")
        s = self._c(f, 2026, 11, 12, 11, 5)
        self.assertEqual((s.nivel, s.marco), (EM_RISCO, 5))
        self.assertIn("cliente fechado", s.motivo)

    def test_vigia_vencido_sem_marco_perdido_e_risco(self):
        s = self._c(self._f(planejado_para=D, vigia_vencido=True, vigia_motivo="rascunho com erro"),
                    2026, 11, 10, 9, 0)
        self.assertEqual((s.nivel, s.marco, s.motivo), (EM_RISCO, None, "rascunho com erro"))

    def test_no_prazo_diz_o_que_falta_e_ate_quando(self):
        s = self._c(self._f(), 2026, 11, 10, 9, 0)
        self.assertEqual((s.nivel, s.falta_ate), (NO_PRAZO, datetime(2026, 11, 11, 22, 30)))
        self.assertTrue(s.falta)

    def test_tudo_cumprido_no_dia_segue_no_prazo(self):
        f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True)
        self.assertEqual(self._c(f, 2026, 11, 12, 15, 0).nivel, NO_PRAZO)

    def test_em_risco_o_prazo_e_o_do_marco_seguinte(self):
        s = self._c(self._f(), 2026, 11, 11, 22, 30)
        self.assertEqual(s.falta_ate, datetime(2026, 11, 12, 5, 30))
        self.assertTrue(s.falta)

    def test_marco_4_tem_o_fim_do_dia_como_prazo(self):
        f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True)
        self.assertEqual(self._c(f, 2026, 11, 12, 10, 0).falta_ate, datetime(2026, 11, 12, 23, 59))

    def test_tudo_cumprido_falta_entregar_ate_o_fim_do_dia(self):
        f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True)
        s = self._c(f, 2026, 11, 12, 15, 0)
        self.assertEqual((s.nivel, s.falta, s.falta_ate),
                         (NO_PRAZO, "entregar o pedido", datetime(2026, 11, 12, 23, 59)))

    def test_insucesso_tem_o_fim_do_dia_como_prazo(self):
        f = self._f(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True,
                    insucesso_em=datetime(2026, 11, 12, 11, 0))
        self.assertEqual(self._c(f, 2026, 11, 12, 11, 5).falta_ate, datetime(2026, 11, 12, 23, 59))

    def test_prazo_em_risco_pula_os_que_ja_passaram(self):
        s = self._c(self._f(), 2026, 11, 12, 8, 0)
        self.assertEqual((s.marco, s.falta_ate), (2, datetime(2026, 11, 12, 10, 0)))

    def test_prazo_em_risco_na_vespera_e_o_da_rota(self):
        s = self._c(self._f(), 2026, 11, 11, 22, 30)
        self.assertEqual((s.marco, s.falta_ate), (2, datetime(2026, 11, 12, 5, 30)))

    def test_sem_data_sem_rotulo_tem_motivo(self):
        s = self._c(self._f(data_vigente=None), 2026, 11, 10, 9, 0)
        self.assertEqual(s.motivo, "sem data definida")

    def test_vigia_sem_motivo_tem_motivo(self):
        s = self._c(self._f(planejado_para=D, vigia_vencido=True), 2026, 11, 10, 9, 0)
        self.assertEqual(s.motivo, "pendência apontada pelo vigia")

    def test_marco_perdido_vence_o_vigia(self):
        s = self._c(self._f(vigia_vencido=True, vigia_motivo="rascunho com erro"), 2026, 11, 11, 22, 30)
        self.assertEqual(s.marco, 2)

    def test_marco_perdido_vence_o_insucesso(self):
        f = self._f(planejado_para=D, insucesso_em=datetime(2026, 11, 12, 6, 0))
        self.assertEqual(self._c(f, 2026, 11, 12, 6, 5).marco, 3)

    def test_dois_marcos_perdidos_vale_o_menor(self):
        self.assertEqual(self._c(self._f(), 2026, 11, 12, 10, 0).marco, 2)


if __name__ == "__main__":
    unittest.main()

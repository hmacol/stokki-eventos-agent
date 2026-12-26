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

    def test_insucesso_sem_reentrega_planejada_e_marco_5(self):
        # a vigente (12/11) ja foi empurrada pelo insucesso; a vespera dela e 11/11
        ontem, hoje = datetime(2026, 11, 10, 15, 0), datetime(2026, 11, 11, 14, 0)
        casos = [   # (insucesso, motivo, agora, motivo esperado, falta_ate)
            (hoje, "cliente fechado", (2026, 11, 11, 14, 12),
             "insucesso em 11/11: cliente fechado, sem reentrega planejada", datetime(2026, 11, 11, 22, 30)),
            (hoje, None, (2026, 11, 11, 14, 12),
             "insucesso em 11/11, sem reentrega planejada", datetime(2026, 11, 11, 22, 30)),
            (ontem, "cliente fechado", (2026, 11, 11, 9, 0),
             "insucesso em 10/11: cliente fechado, sem reentrega planejada", datetime(2026, 11, 11, 22, 30)),
            (ontem, None, (2026, 11, 11, 22, 30),
             "insucesso em 10/11, sem reentrega planejada", datetime(2026, 11, 12, 5, 30)),
            (ontem, None, (2026, 11, 12, 11, 0),
             "insucesso em 10/11, sem reentrega planejada", datetime(2026, 11, 12, 23, 59)),
        ]
        for em, motivo, agora, esperado, ate in casos:
            with self.subTest(em=em, motivo=motivo, agora=agora):
                s = self._c(self._f(insucesso_em=em, insucesso_motivo=motivo), *agora)
                self.assertEqual((s.nivel, s.marco, s.motivo, s.falta, s.falta_ate),
                                 (EM_RISCO, 5, esperado, "entrar em rota de 12/11", ate))

    def test_insucesso_sem_reentrega_vence_a_espera(self):
        s = self._c(self._f(em_espera=True, insucesso_em=datetime(2026, 11, 10, 15, 0)), 2026, 11, 11, 17, 0)
        self.assertEqual(s.marco, 5)

    def test_insucesso_com_tentativa_nova_volta_aos_marcos_normais(self):
        f = self._f(planejado_para=D, insucesso_em=datetime(2026, 11, 10, 15, 0))
        s = self._c(f, 2026, 11, 11, 23, 0)
        self.assertEqual((s.nivel, s.falta), (NO_PRAZO, "enviar a rota com motorista"))
        self.assertEqual(self._c(f, 2026, 11, 12, 5, 30).marco, 3)

    def test_atrasado_diz_o_que_falta_e_o_insucesso(self):
        em_rota = dict(planejado_para=D, rota_enviada=True, rota_tem_motorista=True, rota_iniciada=True)
        insucesso = dict(insucesso_em=datetime(2026, 11, 12, 15, 0))
        depois = date(2026, 11, 16)
        passou = "data devida 12/11 passou sem entrega"
        casos = [   # (fatos, motivo, falta), em 13/11
            ({}, passou, "entrar em rascunho ou rota"),
            (dict(em_espera=True), passou, "liberar o pedido da espera"),
            (dict(planejado_para=D), passou, "enviar a rota com motorista"),
            (em_rota, passou, "entregar o pedido"),
            (insucesso, f"{passou}; insucesso em 12/11", "entrar em rascunho ou rota"),
            ({**insucesso, "insucesso_motivo": "cliente fechado"},
             f"{passou}; insucesso em 12/11: cliente fechado", "entrar em rascunho ou rota"),
        ]
        for fatos, motivo, falta in casos:
            with self.subTest(fatos):
                s = self._c(self._f(**fatos), 2026, 11, 13, 9, 0)
                self.assertEqual((s.nivel, s.marco, s.motivo, s.falta, s.falta_ate),
                                 (ATRASADO, None, motivo, falta, None))
        s = self._c(self._f(planejado_para=depois), 2026, 11, 11, 9, 0)
        self.assertEqual((s.motivo, s.falta, s.falta_ate),
                         ("planejado para 16/11, depois da data devida", "enviar a rota com motorista", None))
        s = self._c(self._f(planejado_para=depois, **insucesso), 2026, 11, 12, 16, 0)
        self.assertEqual(s.motivo, "planejado para 16/11, depois da data devida; insucesso em 12/11")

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

    def test_dois_marcos_perdidos_vale_o_menor(self):
        self.assertEqual(self._c(self._f(), 2026, 11, 12, 10, 0).marco, 2)


if __name__ == "__main__":
    unittest.main()

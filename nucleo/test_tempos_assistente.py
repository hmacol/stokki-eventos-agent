# -*- coding: utf-8 -*-
"""
test_tempos_assistente.py

Relogio do assistente de WhatsApp: quando cobrar o embarcador e quando o motorista pode ser
liberado sem resposta (spec secao 7). Funcoes puras.
    py -3.11 -m unittest nucleo.test_tempos_assistente -v
"""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import tempos_assistente as tempos

T0 = datetime(2026, 12, 28, 10, 0, 0)


def _m(minutos):
    return T0 + timedelta(minutes=minutos)


class TestTempos(unittest.TestCase):
    def test_precedencia_do_relogio(self):
        r = tempos.relogio_do_caso
        self.assertEqual(r("FILA_DESCARGA", 3, False, True), "FILA_N3")
        self.assertEqual(r("FILA_DESCARGA", 4, False, False), "FILA_N4")
        self.assertEqual(r("FILA_DESCARGA", 2, True, False), "FILA_PROVISORIO")
        self.assertEqual(r("FILA_DESCARGA", 2, False, False), "PADRAO")
        self.assertEqual(r("NOTA_SEM_PEDIDO", 1, False, True), "NOTA_SEM_PEDIDO")
        self.assertEqual(r("OUTRA", 1, False, True), "ULTIMA_PARADA")
        self.assertEqual(r("OUTRA", None, False, False), "PADRAO")

    def test_precedencia_nas_bordas(self):
        r = tempos.relogio_do_caso
        self.assertEqual(r("FILA_DESCARGA", 3, True, False), "FILA_N3")        # nivel vence o provisorio
        self.assertEqual(r("FILA_DESCARGA", 2, True, True), "FILA_PROVISORIO")
        self.assertEqual(r("FILA_DESCARGA", 1, False, True), "ULTIMA_PARADA")
        self.assertEqual(r("OUTRA", 3, True, False), "PADRAO")                 # nivel so vale na fila

    def test_relogio_falha_fechado(self):
        r = tempos.relogio_do_caso
        self.assertEqual(r("FILA_DESCARGA", None, False, False), "FILA_PROVISORIO")
        self.assertEqual(r("FILA_DESCARGA", 5, False, False), "FILA_PROVISORIO")
        self.assertEqual(r("FILA_DESCARGA", 1, False, False), "PADRAO")
        with self.assertRaises(ValueError):
            r("FILA", 1, False, False)

    def test_padrao_cobra_aos_7_e_14_e_libera_aos_21(self):
        p = lambda cob, minutos: tempos.proximo_passo("PADRAO", T0, cob, None, None, T0 + timedelta(minutes=minutos))
        self.assertEqual(p(0, 6)["acao"], "NADA");    self.assertEqual(p(0, 6)["quando"], T0 + timedelta(minutes=7))
        self.assertEqual(p(0, 7)["acao"], "COBRAR")
        self.assertEqual(p(1, 13)["acao"], "NADA");   self.assertEqual(p(1, 14)["acao"], "COBRAR")
        self.assertEqual(p(2, 20)["acao"], "NADA");   self.assertEqual(p(2, 21)["acao"], "LIBERAR")

    def test_quando_e_o_instante_devido_mesmo_atrasado(self):
        r = tempos.proximo_passo("PADRAO", T0, 0, None, None, _m(30))
        self.assertEqual(r["quando"], _m(7))

    def test_fila_nivel_3_cobra_a_cada_30_e_nunca_libera(self):
        p = lambda cob, ult, minutos: tempos.proximo_passo("FILA_N3", T0, cob, ult, None, T0 + timedelta(minutes=minutos))
        self.assertEqual(p(0, None, 29)["acao"], "NADA"); self.assertEqual(p(0, None, 30)["acao"], "COBRAR")
        self.assertEqual(p(1, T0 + timedelta(minutes=30), 59)["acao"], "NADA")
        self.assertEqual(p(1, T0 + timedelta(minutes=30), 60)["acao"], "COBRAR")
        self.assertEqual(p(9, T0 + timedelta(minutes=270), 300)["acao"], "COBRAR")
        self.assertFalse(tempos.pode_liberar_sem_resposta("FILA_N3", T0, 9, T0 + timedelta(hours=6), ultima_cobranca=None, aguardar_ate=None)[0])

    def test_fila_nivel_4_cobra_a_cada_60(self):
        p = lambda minutos: tempos.proximo_passo("FILA_N4", T0, 0, None, None, T0 + timedelta(minutes=minutos))
        self.assertEqual(p(59)["acao"], "NADA"); self.assertEqual(p(60)["acao"], "COBRAR")
        self.assertFalse(tempos.pode_liberar_sem_resposta("FILA_N4", T0, 9, _m(600), ultima_cobranca=None, aguardar_ate=None)[0])

    def test_fila_conta_da_ultima_cobranca_atrasada(self):
        r = tempos.proximo_passo("FILA_N3", T0, 1, _m(45), None, _m(60))
        self.assertEqual((r["acao"], r["quando"]), ("NADA", _m(75)))

    def test_fila_respeita_aguardar(self):
        r = tempos.proximo_passo("FILA_N4", T0, 0, None, _m(90), _m(70))
        self.assertEqual((r["acao"], r["quando"]), ("NADA", _m(90)))
        self.assertEqual(tempos.proximo_passo("FILA_N4", T0, 0, None, _m(20), _m(20))["acao"], "COBRAR")

    def test_provisorio_e_ultima_parada_pedem_a_equipe_aos_21(self):
        for rel in ("FILA_PROVISORIO", "ULTIMA_PARADA"):
            self.assertEqual(tempos.proximo_passo(rel, T0, 2, None, None, T0 + timedelta(minutes=21))["acao"], "PEDIR_EQUIPE")
            self.assertFalse(tempos.pode_liberar_sem_resposta(rel, T0, 2, T0 + timedelta(minutes=30), ultima_cobranca=None, aguardar_ate=None)[0])
            self.assertEqual(tempos.proximo_passo(rel, T0, 0, None, None, _m(7))["acao"], "COBRAR")

    def test_aguardar_segura_o_padrao_mas_nao_a_nota_sem_pedido(self):
        ate = T0 + timedelta(minutes=40)
        self.assertEqual(tempos.proximo_passo("PADRAO", T0, 2, None, ate, T0 + timedelta(minutes=25))["acao"], "NADA")
        self.assertEqual(tempos.proximo_passo("PADRAO", T0, 2, None, ate, ate)["acao"], "COBRAR")
        self.assertEqual(tempos.proximo_passo("NOTA_SEM_PEDIDO", T0, 2, None, ate, T0 + timedelta(minutes=21))["acao"], "LIBERAR")

    def test_aguardar_vencido_cobra_com_menos_de_2_cobrancas(self):
        for cobrancas in (0, 1):
            r = tempos.proximo_passo("PADRAO", T0, cobrancas, None, _m(3), _m(4))
            self.assertEqual((r["acao"], r["quando"]), ("COBRAR", _m(3)))

    def test_rodada_atrasada_nao_encavala_cobrancas(self):
        ult = T0 + timedelta(minutes=20)        # a 1a cobranca so saiu aos 20 min
        r = tempos.proximo_passo("PADRAO", T0, 1, ult, None, T0 + timedelta(minutes=22))
        self.assertEqual((r["acao"], r["quando"]), ("NADA", T0 + timedelta(minutes=27)))
        self.assertEqual(tempos.proximo_passo("PADRAO", T0, 1, ult, None, T0 + timedelta(minutes=27))["acao"], "COBRAR")
        self.assertEqual(tempos.proximo_passo("PADRAO", T0, 0, None, None, T0 + timedelta(minutes=30))["acao"], "COBRAR")

    def test_passo_dos_21_nao_encavala_na_2a_cobranca(self):
        for rel, acao in (("PADRAO", "LIBERAR"), ("NOTA_SEM_PEDIDO", "LIBERAR"), ("ULTIMA_PARADA", "PEDIR_EQUIPE")):
            r = tempos.proximo_passo(rel, T0, 2, _m(18), None, _m(21))
            self.assertEqual((r["acao"], r["quando"]), ("NADA", _m(25)))
            self.assertEqual(tempos.proximo_passo(rel, T0, 2, _m(18), None, _m(25))["acao"], acao)

    def test_liberar_exige_aviso_duas_cobrancas_e_21_minutos(self):
        f = tempos.pode_liberar_sem_resposta
        self.assertFalse(f("PADRAO", None, 0, T0, ultima_cobranca=None, aguardar_ate=None)[0])
        self.assertFalse(f("PADRAO", T0, 1, T0 + timedelta(minutes=25), ultima_cobranca=None, aguardar_ate=None)[0])
        self.assertFalse(f("PADRAO", T0, 2, T0 + timedelta(minutes=20), ultima_cobranca=None, aguardar_ate=None)[0])
        self.assertEqual(f("PADRAO", T0, 2, T0 + timedelta(minutes=21), ultima_cobranca=None, aguardar_ate=None), (True, ""))
        self.assertEqual(f("NOTA_SEM_PEDIDO", T0, 2, _m(21), ultima_cobranca=None, aguardar_ate=None), (True, ""))

    def test_liberar_espera_7_min_depois_da_2a_cobranca_atrasada(self):
        for minutos, pode in ((30, False), (36, False), (37, True)):
            r = tempos.pode_liberar_sem_resposta("PADRAO", T0, 2, _m(minutos), ultima_cobranca=_m(30), aguardar_ate=None)
            passo = tempos.proximo_passo("PADRAO", T0, 2, _m(30), None, _m(minutos))
            self.assertEqual(r[0], pode)
            self.assertEqual(r[0], passo["acao"] == "LIBERAR")
            if not pode:
                self.assertIn("ultima cobranca", r[1])

    def test_liberar_respeita_o_pedido_de_aguardar(self):
        f = tempos.pode_liberar_sem_resposta
        pode, motivo = f("PADRAO", T0, 2, _m(25), aguardar_ate=_m(40), ultima_cobranca=None)
        self.assertFalse(pode)
        self.assertIn("aguardar", motivo)
        pode, motivo = f("PADRAO", T0, 2, _m(45), aguardar_ate=_m(40), ultima_cobranca=None)   # venceu: cobra antes de liberar
        self.assertFalse(pode)
        self.assertIn("cobrar", motivo)
        self.assertEqual(f("NOTA_SEM_PEDIDO", T0, 2, _m(21), aguardar_ate=_m(40), ultima_cobranca=None), (True, ""))

    def test_liberar_sem_os_dois_parametros_e_erro(self):
        with self.assertRaises(TypeError):
            tempos.pode_liberar_sem_resposta("PADRAO", T0, 2, _m(21))

    def test_relogio_desconhecido(self):
        with self.assertRaises(ValueError):
            tempos.proximo_passo("FILA_3", T0, 0, None, None, _m(7))
        pode = tempos.pode_liberar_sem_resposta("FILA_3", T0, 2, _m(60), ultima_cobranca=None, aguardar_ate=None)
        self.assertFalse(pode[0])

    def test_nivel_em_float(self):
        self.assertEqual(tempos.relogio_do_caso("FILA_DESCARGA", 3.0, False, False), "FILA_N3")

    def test_nota_sem_pedido_so_libera_aos_21(self):
        for minutos, acao in ((20, "NADA"), (21, "LIBERAR")):
            self.assertEqual(tempos.proximo_passo("NOTA_SEM_PEDIDO", T0, 2, None, None, _m(minutos))["acao"], acao)
            pode = tempos.pode_liberar_sem_resposta("NOTA_SEM_PEDIDO", T0, 2, _m(minutos),
                                                    ultima_cobranca=None, aguardar_ate=None)
            self.assertEqual(pode[0], acao == "LIBERAR")

    def test_motivo_da_recusa_diz_o_porque(self):
        f = tempos.pode_liberar_sem_resposta
        for rel in ("FILA_N3", "FILA_N4", "FILA_PROVISORIO"):
            self.assertIn("fila", f(rel, T0, 9, _m(600), ultima_cobranca=None, aguardar_ate=None)[1])
        for rel in ("FILA_PROVISORIO", "ULTIMA_PARADA"):
            self.assertIn("equipe", f(rel, T0, 2, _m(30), ultima_cobranca=None, aguardar_ate=None)[1])
        self.assertIn("aviso", f("PADRAO", None, 0, T0, ultima_cobranca=None, aguardar_ate=None)[1])
        self.assertIn("cobranca", f("PADRAO", T0, 1, _m(25), ultima_cobranca=None, aguardar_ate=None)[1])
        self.assertIn("21", f("PADRAO", T0, 2, _m(20), ultima_cobranca=None, aguardar_ate=None)[1])


if __name__ == "__main__":
    unittest.main()

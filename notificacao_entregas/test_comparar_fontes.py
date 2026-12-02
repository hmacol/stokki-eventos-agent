# -*- coding: utf-8 -*-
"""py -3.11 -m unittest notificacao_entregas.test_comparar_fontes"""
import unittest
from datetime import timedelta

from notificacao_entregas import comparar_fontes as cf
from notificacao_entregas import regras_entrega as r
from notificacao_entregas.test_notificar_entrega_concluida import AGORA, EMBARCADORES, _servico

CFG = r.ConfigEntregas(ativo=False, forcar_destino="x@teste.com")   # a sombra compara mesmo com o envio desligado


def _comparar(da_vuupt, do_nucleo):
    return cf.comparar(da_vuupt, do_nucleo, embarcadores=EMBARCADORES, cfg=CFG, agora=AGORA)


class TestCompararFontes(unittest.TestCase):
    def test_fontes_iguais_nao_acusam_nada(self):
        res = _comparar([_servico(1), _servico(2, status_done="failed")],
                        [_servico(1), _servico(2, status_done="failed")])
        self.assertEqual((res["emails_vuupt"], res["emails_nucleo"]), (2, 2))
        self.assertEqual((res["so_no_nucleo"], res["so_na_vuupt"], res["diferentes"]), ([], [], []))
        self.assertFalse(cf.muda_o_email(res))

    def test_horario_diferente_e_so_informativo(self):
        mais_cedo = (AGORA - timedelta(minutes=35)).strftime("%Y-%m-%d %H:%M:%S")
        res = _comparar([_servico(1)], [_servico(1, completed_at=mais_cedo)])
        self.assertEqual(list(res["diferentes"][0]["campos"]), ["concluido_em"])
        self.assertFalse(cf.muda_o_email(res))

    def test_canhoto_destinatario_e_resultado_diferentes_mudam_o_email(self):
        res = _comparar([_servico(1), _servico(2)],
                        [_servico(1, fotos=0, customer={"name": "Outro"}), _servico(2, status_done="failed")])
        campos = {d["codigo"]: set(d["campos"]) for d in res["diferentes"]}
        self.assertEqual(campos["PS-1"], {"com_canhoto", "destinatario"})
        self.assertIn("sucesso", campos["PS-2"])
        self.assertTrue(cf.muda_o_email(res))

    def test_email_que_so_uma_fonte_mandaria(self):
        antigo = _servico(3, minutos_atras=60 * 13)                       # fora da janela de 12h: ignorado
        res = _comparar([_servico(1), antigo], [_servico(2), _servico(3)])
        self.assertEqual([(i["codigo"], i["na_outra"]) for i in res["so_na_vuupt"]], [("PS-1", "ausente")])
        self.assertEqual(sorted((i["codigo"], i["na_outra"]) for i in res["so_no_nucleo"]),
                         [("PS-2", "ausente"), ("PS-3", "antigo")])
        self.assertTrue(cf.muda_o_email(res))


if __name__ == "__main__":
    unittest.main()

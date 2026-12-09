# -*- coding: utf-8 -*-
import unittest
from datetime import date
from unittest import mock

import notificar_whatsapp as nw

ROTAS = [{"rotulo": "Rota 3", "zona": "ZONA LESTE", "paradas": 1, "saida": "06:30"},
         {"rotulo": "Rota 5", "zona": None, "paradas": 12, "saida": None}]


class TextoEscala(unittest.TestCase):
    def test_amanha_com_rotas(self):
        t = nw.texto_escala_motorista("Joao", date(2026, 12, 10), ROTAS, hoje=date(2026, 12, 9))
        self.assertIn("escalado amanhã (quinta, 10/12)", t)
        self.assertIn("• Rota 3 · ZONA LESTE · 1 parada · saída 06:30", t)
        self.assertIn("• Rota 5 · 12 paradas", t)


class TravaEscala(unittest.TestCase):
    CFG = {"whatsapp_notificacoes": {"ativo": True}, "escala_motoristas": {"ativo": True}}

    def _enviar(self, extra):
        cfg = {**self.CFG, **extra}
        with mock.patch.object(nw, "gateway_clientes_ok", return_value=True), \
                mock.patch.object(nw, "despachar", return_value="enviado") as d:
            r = nw.avisar_motorista_escala(date(2026, 12, 10), 7, "(11) 98888-7777", "oi", cfg, modo_teste=True)
        return r, d

    def test_sem_chave_nao_envia(self):
        r, d = self._enviar({})
        self.assertEqual(r, "desligado")
        d.assert_not_called()

    def test_chave_da_tela_desligada_nao_envia(self):
        r, d = self._enviar({"escala_motoristas": {"ativo": False, "forcar_destino_whatsapp": ""}})
        self.assertEqual(r, "desligado")
        d.assert_not_called()

    def test_piloto_vai_so_pro_numero_forcado(self):
        r, d = self._enviar({"escala_motoristas": {"ativo": True, "forcar_destino_whatsapp": "11 97777-0000"}})
        self.assertEqual(r, "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "11977770000@c.us")
        self.assertTrue(d.call_args.args[3].startswith("[teste → +5511988887777]"))

    def test_real_vai_pro_motorista(self):
        r, d = self._enviar({"escala_motoristas": {"ativo": True, "forcar_destino_whatsapp": ""}})
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511988887777@c.us")


if __name__ == "__main__":
    unittest.main()

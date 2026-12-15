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
        self.assertEqual(t, "Olá, *Joao*! 👋\nVocê está escalado *amanhã (quinta, 10/12)* na Fresh Log.\n\n"
                            "🚚 *Rota 3*\n• Paradas: 1\n• Saída: 06:30\n\n"
                            "🚚 *Rota 5*\n• Paradas: 12\n\n"
                            "📲 O roteiro completo está no app.\nResponda ✅ para confirmar que viu.")
        self.assertNotIn("ZONA", t)


class TextoSemRota(unittest.TestCase):
    """Aviso a quem confirmou presenca e ficou sem rota (Hugo, 14/12)."""

    def test_amanha(self):
        self.assertEqual(
            nw.texto_sem_rota_motorista("Ana", date(2026, 12, 15), hoje=date(2026, 12, 14)),
            "Olá, *Ana*! 👋\n*Amanhã (terça, 15/12)* você não tem rota na Fresh Log.\n\n"
            "Obrigado por confirmar a disponibilidade. Se surgir alguma rota, avisamos por aqui.")

    def test_hoje(self):
        t = nw.texto_sem_rota_motorista("Ana", date(2026, 12, 14), hoje=date(2026, 12, 14))
        self.assertTrue(t.startswith("Olá, *Ana*! 👋\n*Hoje (segunda, 14/12)* você não tem rota na Fresh Log."), t)

    def test_outro_dia_da_semana(self):
        hoje = date(2026, 12, 14)
        self.assertIn("*Na sexta, 18/12* você não tem rota", nw.texto_sem_rota_motorista("Ana", date(2026, 12, 18), hoje=hoje))
        self.assertIn("*No sábado, 19/12* você não tem rota", nw.texto_sem_rota_motorista("Ana", date(2026, 12, 19), hoje=hoje))

    def test_sem_nome(self):
        self.assertTrue(nw.texto_sem_rota_motorista("", date(2026, 12, 15), hoje=date(2026, 12, 14)).startswith("Olá, *motorista*!"))


class TravaEscala(unittest.TestCase):
    CFG = {"whatsapp_notificacoes": {"ativo": True}}

    def _enviar(self, extra):
        cfg = {**self.CFG, **extra}
        with mock.patch.object(nw, "gateway_clientes_ok", return_value=True), \
                mock.patch.object(nw, "despachar", return_value="enviado") as d:
            r = nw.avisar_motorista_escala(date(2026, 12, 10), 7, "(11) 98888-7777", "oi", cfg, modo_teste=True)
        return r, d

    def test_piloto_sem_numero_de_teste_nao_envia(self):
        for extra in ({}, {"escala_motoristas": {"forcar_destino_whatsapp": ""}},
                      {"escala_motoristas": {"envio_real": False}}):
            r, d = self._enviar(extra)
            self.assertEqual(r, "desligado", extra)
            d.assert_not_called()

    def test_piloto_cai_no_destino_forcado_dos_clientes(self):
        r, d = self._enviar({"whatsapp_notificacoes": {"ativo": True, "clientes": {"forcar_destino": "11966660000"}}})
        self.assertEqual(d.call_args.kwargs["grupo_id"], "11966660000@c.us")

    def test_piloto_vai_so_pro_numero_forcado(self):
        r, d = self._enviar({"escala_motoristas": {"forcar_destino_whatsapp": "11 97777-0000"}})
        self.assertEqual(r, "enviado")
        self.assertEqual(d.call_args.kwargs["grupo_id"], "11977770000@c.us")
        self.assertTrue(d.call_args.args[3].startswith("[teste → +5511988887777]"))

    def test_real_vai_pro_motorista(self):
        # chave ligada vence o numero de teste: vai pro telefone do motorista, sem o prefixo de teste
        r, d = self._enviar({"escala_motoristas": {"envio_real": True, "forcar_destino_whatsapp": "11 97777-0000"}})
        self.assertEqual(d.call_args.kwargs["grupo_id"], "5511988887777@c.us")
        self.assertEqual(d.call_args.args[3], "oi")


if __name__ == "__main__":
    unittest.main()

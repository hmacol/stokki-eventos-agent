import unittest
from datetime import date

from nucleo import pedir_confirmacao_presenca as p
from regras.disponibilidade_motoristas import confirmacao_exigida


class TestTexto(unittest.TestCase):
    def test_cabe_em_200_e_traz_o_dia(self):
        t = p.texto_pedido(date(2026, 12, 12))
        self.assertLessEqual(len(t), p.MAX_MENSAGEM)
        self.assertIn("sáb 12/12", t)


class TestPedir(unittest.TestCase):
    def test_envia_ao_grupo_com_assinatura_do_dia(self):
        chamadas = []
        def despachar(config, origem, tipo, texto, assinatura, modo_teste=False, grupo_id=None):
            chamadas.append((assinatura, grupo_id, modo_teste))
            return "enviado"
        r = p.pedir({}, hoje=date(2026, 12, 11), despachar=despachar, achar_grupo=lambda: "g@g.us")
        self.assertEqual(r, "enviado")
        self.assertEqual(chamadas, [("presenca:2026-12-12", "g@g.us", False)])

    def test_sem_grupo_nao_envia(self):
        def despachar(*a, **k):
            raise AssertionError("nao devia enviar")
        self.assertEqual(p.pedir({}, hoje=date(2026, 12, 11), despachar=despachar, achar_grupo=lambda: None), "sem_grupo")


class TestConfirmacaoExigida(unittest.TestCase):
    LIGADA = {"disponibilidade_confirmacao": {"exigir": True}}

    def test_so_amanha_e_so_com_chave(self):
        hoje = date(2026, 12, 11)
        self.assertTrue(confirmacao_exigida(date(2026, 12, 12), self.LIGADA, hoje))
        self.assertFalse(confirmacao_exigida(date(2026, 12, 11), self.LIGADA, hoje))
        self.assertFalse(confirmacao_exigida(date(2026, 12, 14), self.LIGADA, hoje))
        self.assertFalse(confirmacao_exigida(date(2026, 12, 12), {}, hoje))


if __name__ == "__main__":
    unittest.main()

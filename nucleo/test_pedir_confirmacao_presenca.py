import unittest
from datetime import date, datetime
from unittest.mock import patch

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
        self.assertEqual(chamadas, [("presenca:2026-12-14", "g@g.us", False)])

    def test_sem_grupo_nao_envia(self):
        def despachar(*a, **k):
            raise AssertionError("nao devia enviar")
        self.assertEqual(p.pedir({}, hoje=date(2026, 12, 11), despachar=despachar, achar_grupo=lambda: None), "sem_grupo")

    def test_acha_o_grupo_pelo_nome_no_gateway(self):
        grupos = [{"id": "outro@g.us", "name": "Rotas FRESHLOG antigo"}, {"id": "g@g.us", "name": "Rotas  FreshLog"}]
        chamadas = []
        def despachar(config, origem, tipo, texto, assinatura, modo_teste=False, grupo_id=None):
            chamadas.append(grupo_id)
            return "enviado"
        with patch("integracao_openwa.listar_grupos", return_value=grupos):
            self.assertEqual(p.pedir({}, hoje=date(2026, 12, 11), despachar=despachar), "enviado")
        cfg = {"api_motorista": {"rota_sem_aceite": {"grupo_id": "fixo@g.us"}}}
        p.pedir(cfg, hoje=date(2026, 12, 11), despachar=despachar)
        self.assertEqual(chamadas, ["g@g.us", "fixo@g.us"])


class TestDiasSemRota(unittest.TestCase):
    def test_pula_pedido_e_exigencia(self):
        def despachar(*a, **k):
            raise AssertionError("nao devia enviar")
        # dia sem rota ou fim de semana: nao sai nada
        for hoje in (date(2026, 12, 24), date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2), date(2027, 1, 3)):
            self.assertEqual(p.pedir({}, hoje=hoje, despachar=despachar, achar_grupo=lambda: "g"), "sem_rota")
        cfg = {"disponibilidade_confirmacao": {"exigir": True}}
        self.assertFalse(confirmacao_exigida(date(2026, 12, 24), cfg, hoje=date(2026, 12, 23)))

    def test_fala_do_proximo_dia_com_rota(self):
        chamadas = []
        def despachar(config, origem, tipo, texto, assinatura, modo_teste=False, grupo_id=None):
            chamadas.append((assinatura, texto))
            return "enviado"
        # qua 30/12 -> seg 04/01; sex 11/12 -> seg 14/12; qui 10/12 -> sex 11/12 ("amanha")
        for hoje in (date(2026, 12, 30), date(2026, 12, 11), date(2026, 12, 10)):
            p.pedir({}, hoje=hoje, despachar=despachar, achar_grupo=lambda: "g")
        self.assertEqual([a for a, _ in chamadas], ["presenca:2027-01-04", "presenca:2026-12-14", "presenca:2026-12-11"])
        self.assertTrue(chamadas[0][1].startswith("Próxima rota (seg 04/01):"))
        self.assertTrue(chamadas[2][1].startswith("Rota de amanhã (sex 11/12):"))
        self.assertLessEqual(max(len(x) for _, x in chamadas), p.MAX_MENSAGEM)


class TestConfirmacaoExigida(unittest.TestCase):
    LIGADA = {"disponibilidade_confirmacao": {"exigir": True}}

    def test_so_amanha_e_so_com_chave(self):
        hoje = date(2026, 12, 11)   # sexta: a proxima rota e segunda 14/12
        self.assertTrue(confirmacao_exigida(date(2026, 12, 14), self.LIGADA, hoje))
        self.assertFalse(confirmacao_exigida(date(2026, 12, 10), self.LIGADA, hoje))
        self.assertFalse(confirmacao_exigida(date(2026, 12, 12), self.LIGADA, hoje))
        self.assertFalse(confirmacao_exigida(date(2026, 12, 15), self.LIGADA, hoje))
        self.assertFalse(confirmacao_exigida(date(2026, 12, 14), {}, hoje))
        for dia in (date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 3)):
            self.assertTrue(confirmacao_exigida(date(2027, 1, 4), self.LIGADA, dia))

    def test_hoje_vale_ate_as_12h(self):
        # Hugo, 23/12: a meia-noite a rota de amanha vira a de hoje e a regra nao pode desligar
        dia = date(2026, 12, 23)
        self.assertTrue(confirmacao_exigida(dia, self.LIGADA, agora=datetime(2026, 12, 23, 0, 5)))
        self.assertTrue(confirmacao_exigida(dia, self.LIGADA, agora=datetime(2026, 12, 23, 11, 59)))
        self.assertFalse(confirmacao_exigida(dia, self.LIGADA, agora=datetime(2026, 12, 23, 12, 0)))
        self.assertTrue(confirmacao_exigida(date(2026, 12, 29), self.LIGADA, agora=datetime(2026, 12, 28, 15, 0)))
        self.assertFalse(confirmacao_exigida(dia, {}, agora=datetime(2026, 12, 23, 8, 0)))


if __name__ == "__main__":
    unittest.main()

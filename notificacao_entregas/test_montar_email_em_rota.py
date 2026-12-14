# -*- coding: utf-8 -*-
import unittest

from notificacao_entregas import montar_email_em_rota as m

P = {"codigo_servico": "#PS-52102", "nf": "48211", "destinatario": "Empório <Vila>", "endereco": "R. Harmonia, 310",
     "motorista": "Carlos", "placa": "FKP2B41", "ordem": 2, "total_paradas": 8, "rota_iniciada_em": "06:12"}


class TestMontarEmailEmRota(unittest.TestCase):
    def test_assunto_com_e_sem_nf(self):
        self.assertEqual(m.montar_assunto(P), "Freshlog | Pedido PS-52102 saiu para entrega (NF 48211)")
        self.assertEqual(m.montar_assunto({**P, "nf": ""}), "Freshlog | Pedido PS-52102 saiu para entrega")
        self.assertEqual(m.montar_assunto({**P, "nf": None}), "Freshlog | Pedido PS-52102 saiu para entrega")

    def test_corpo_tem_os_textos_da_spec(self):
        h = m.montar_html(P, "https://portal")
        for trecho in ("EM ROTA", "Pedido PS-52102 saiu para entrega", "saiu do nosso galpão hoje, às 06:12",
                       "48211", "Carlos · Placa FKP2B41", "Parada 2 de 8", 'href="https://portal"',
                       "Acompanhe ao vivo no"):
            self.assertIn(trecho, h)
        self.assertIn("Empório &lt;Vila&gt;", h)  # texto do cadastro sempre escapado
        self.assertNotIn("Empório <Vila>", h)

    def test_sem_hora_e_sem_motorista_o_texto_se_ajusta(self):
        h = m.montar_html({**P, "rota_iniciada_em": "", "motorista": "", "placa": ""}, "https://portal")
        self.assertIn("saiu do nosso galpão hoje.", h)
        self.assertNotIn(", às", h)
        self.assertNotIn("Motorista", h)

    def test_campos_none_nao_viram_texto_none(self):
        vazio = {k: None for k in P}
        vazio["codigo_servico"] = "PS-1"
        h = m.montar_html(vazio, "https://portal")
        self.assertNotIn("None", h)
        self.assertNotIn("Parada", h)

    def test_so_motorista_ou_so_placa(self):
        self.assertIn("Carlos", m.montar_html({**P, "placa": ""}, "https://portal"))
        self.assertNotIn("Placa", m.montar_html({**P, "placa": ""}, "https://portal"))
        self.assertIn("Placa FKP2B41", m.montar_html({**P, "motorista": ""}, "https://portal"))

    def test_rodape_diz_onde_desligar(self):
        h = m.montar_html(P, "https://portal")
        self.assertIn('Você recebe este aviso porque a opção "Em rota" está ligada em Notificações, no portal do '
                      'cliente. Para parar de receber, desligue por lá.', h)
        self.assertNotIn("contato de logística", h)

    def test_aviso_de_piloto_aparece_no_topo(self):
        self.assertIn("iria para a@b.com",
                      m.montar_html(P, "https://portal", aviso_topo="PILOTO: este e-mail iria para a@b.com."))


if __name__ == "__main__":
    unittest.main()

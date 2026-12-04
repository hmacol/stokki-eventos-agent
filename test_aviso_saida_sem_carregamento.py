"""Script aviso_saida_sem_carregamento.py: consulta, envio e marcacao simulados (nada vai ao WhatsApp).
Rodar (da raiz): py -3.11 -m unittest test_aviso_saida_sem_carregamento -v
"""
import unittest
from unittest.mock import MagicMock, patch

import aviso_saida_sem_carregamento as av

ROTAS = [{"rota_id": i, "nome": f"Rota {i}", "motorista": "M", "estado": "SEM_CONFERENCIA", "caixas_bipadas": 0, "caixas_esperadas": 1} for i in (7, 9)]


class TestMain(unittest.TestCase):
    def rodar(self, config, situacao="enviado", modo_teste=False, rotas=ROTAS):
        ec = MagicMock()
        ec.config_bipagem.return_value = {"ativo": True, "avisar": True}
        ec.rotas_que_sairam_sem_conferencia.return_value = rotas
        nw = MagicMock()
        nw.avisar_saida_sem_carregamento.return_value = situacao
        with patch.object(av, "_modulo_carregamento", return_value=ec), patch.object(av, "_modulo_whatsapp", return_value=nw):
            av.main(modo_teste=modo_teste, config=config)
        return ec, nw

    def test_chave_desligada_nao_consulta_nada(self):
        ec = MagicMock()
        ec.config_bipagem.return_value = {"ativo": True, "avisar": False}
        with patch.object(av, "_modulo_carregamento", return_value=ec):
            self.assertEqual(av.main(config={}), "desligado")
        ec.conectar.assert_not_called()
        ec.rotas_que_sairam_sem_conferencia.assert_not_called()

    def test_enviado_marca_as_rotas(self):
        ec, nw = self.rodar({})
        nw.avisar_saida_sem_carregamento.assert_called_once()
        self.assertEqual(ec.marcar_avisadas.call_args[0][1], [7, 9])
        ec.conectar.return_value.close.assert_called_once()

    def test_mais_de_15_rotas_marca_so_as_listadas(self):
        vinte = [dict(ROTAS[0], rota_id=i) for i in range(1, 21)]
        ec, nw = self.rodar({}, rotas=vinte)
        self.assertEqual(ec.marcar_avisadas.call_args[0][1], list(range(1, 16)))

    def test_o_resto_nao_marca(self):
        for situacao in ("nao_enviado", "desligado", "modo_teste", "falhou"):
            with self.subTest(situacao):
                ec, _ = self.rodar({}, situacao=situacao)
                ec.marcar_avisadas.assert_not_called()

    def test_sem_rotas_nao_avisa_nem_marca(self):
        ec = MagicMock()
        ec.config_bipagem.return_value = {"ativo": True, "avisar": True}
        ec.rotas_que_sairam_sem_conferencia.return_value = []
        nw = MagicMock()
        with patch.object(av, "_modulo_carregamento", return_value=ec), patch.object(av, "_modulo_whatsapp", return_value=nw):
            self.assertEqual(av.main(config={}), "nenhuma_rota")
        nw.avisar_saida_sem_carregamento.assert_not_called()
        ec.marcar_avisadas.assert_not_called()


if __name__ == "__main__":
    unittest.main()

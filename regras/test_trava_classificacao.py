# -*- coding: utf-8 -*-
"""
Trava de classificacao (26/12, Hugo): pedido de entrega cujo destinatario e CNPJ sem
classificacao (nem planilha, nem ajuste manual) nao entra em rota. CPF e nivel 1 direto.

    py -3.11 -m unittest regras.test_trava_classificacao -v
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from regras import complexidade_entrega as ce
from regras import trava_classificacao as trava

CNPJ_NOVO = "11222333000181"
CNPJ_DA_PLANILHA = "06057223000171"
CPF = "12345678909"
MAPA = ce.PorDocumento({"6057223000171": 3})   # planilha sem o zero a esquerda


def _servico(sid, doc, nome="Cliente"):
    return {"id": sid, "code": f"#PS-{sid}", "customer": {"code": doc, "name": nome}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "dados.db"
        self.ajustes = {}
        for p in (mock.patch.object(trava, "DB_PATH", self.db),
                  mock.patch.object(trava.ce, "carregar_niveis", side_effect=lambda c: MAPA),
                  mock.patch.object(trava.ce, "carregar_ajustes_manuais", side_effect=lambda: self.ajustes)):
            p.start()
            self.addCleanup(p.stop)


class TestPendente(unittest.TestCase):
    def test_so_cnpj_sem_classificacao_fica_pendente(self):
        self.assertTrue(trava.pendente(CNPJ_NOVO, MAPA, {}))
        self.assertTrue(trava.pendente("11.222.333/0001-81", MAPA, {}))
        self.assertFalse(trava.pendente(CNPJ_DA_PLANILHA, MAPA, {}))
        self.assertFalse(trava.pendente(CNPJ_NOVO, MAPA, {CNPJ_NOVO: {}}))
        self.assertFalse(trava.pendente(CPF, MAPA, {}))
        self.assertFalse(trava.pendente("", MAPA, {}))

    def test_planilha_que_nao_carregou_nao_retem_ninguem(self):
        self.assertFalse(trava.pendente(CNPJ_NOVO, {}, {}))


class TestSepararEConferir(Base):
    def _separar(self, servicos):
        return trava.separar(servicos, MAPA, self.ajustes)

    def test_separa_e_a_parada_do_retido_e_reconhecida_sem_documento(self):
        livres, retidos = self._separar([_servico(1, CNPJ_NOVO, "Mercado Novo"), _servico(2, CPF)])
        self.assertEqual([s["id"] for s in livres], [2])
        self.assertEqual([s["id"] for s in retidos], [1])
        achados = trava.retidos([{"service_id": 1, "codigo": "#PS-1"}, {"service_id": 2, "codigo": "#PS-2"}], {})
        self.assertEqual([(a["codigo"], a["nome"]) for a in achados], [("#PS-1", "Mercado Novo")])

    def test_acha_pelo_codigo_quando_o_id_mudou(self):
        self._separar([_servico(-5, CNPJ_NOVO)])
        self.assertEqual(len(trava.retidos([{"service_id": 900, "codigo": "PS--5"}], {})), 1)

    def test_classificar_libera_na_hora(self):
        self._separar([_servico(1, CNPJ_NOVO)])
        self.ajustes[CNPJ_NOVO] = {"nivel_dificuldade": 2}
        self.assertEqual(trava.retidos([{"service_id": 1, "codigo": "#PS-1"}], {}), [])

    def test_pedido_que_deixou_de_estar_pendente_sai_do_registro(self):
        self._separar([_servico(1, CNPJ_NOVO)])
        self._separar([_servico(1, CPF)])   # destinatario corrigido
        self.assertEqual(trava.retidos([{"service_id": 1, "codigo": "#PS-1"}], {}), [])

    def test_sem_registro_nao_le_a_planilha(self):
        self.assertEqual(trava.retidos([{"service_id": 1, "codigo": "#PS-1"}], {}), [])
        trava.ce.carregar_niveis.assert_not_called()

    def test_recusar_diz_o_pedido_o_cliente_e_o_que_fazer(self):
        self._separar([_servico(1, CNPJ_NOVO, "Mercado Novo")])
        with self.assertRaises(ValueError) as erro:
            trava.recusar([{"service_id": 1, "codigo": "#PS-1"}], {})
        for trecho in ("PS-1", "Mercado Novo", "sem classificação", "Cadastros > Clientes"):
            self.assertIn(trecho, str(erro.exception))


if __name__ == "__main__":
    unittest.main()

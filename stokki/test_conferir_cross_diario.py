# -*- coding: utf-8 -*-
"""
stokki/test_conferir_cross_diario.py -- rodar() conta abertos, avancados, falhas e armazenagem (a rodada
Cross das 19h40 usa a contagem no aviso do WhatsApp) e o main continua saindo 1 quando algum pedido falhou.
Pedido de armazenagem (sem SKU XD) de embarcador que tambem faz Cross fica como esta e NAO e falha.

Rodar (da raiz):  py -3.11 -m unittest stokki.test_conferir_cross_diario -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from stokki import conferir_cross_diario as ccd  # noqa: E402

EMBARCADORES = [
    {"stkkc": 98, "apelido": "QE", "codigo_xd": "XDQUATROESTRELAS", "erro_xd": None},
    {"stkkc": 12, "apelido": "SEM XD", "codigo_xd": None, "erro_xd": "sem produto XD"},
]


def _linha(pid):
    return {"id": f'<a href="/pt-br/administrator/inventory/outbound/show/{pid}">#PS-{pid}</a>'}


class TestRodar(unittest.TestCase):
    def _rodar(self, confirmar, retornos, linhas=None, via_entrada=()):
        self.executar = mock.Mock(side_effect=retornos)
        self.iterar = mock.Mock(return_value=iter(linhas or [_linha(3), _linha(1), _linha(2)]))
        with mock.patch.object(ccd, "embarcadores_cross", return_value=EMBARCADORES), \
                mock.patch.object(ccd.cross_entrada, "carregar_ids_stokki_via_entrada",
                                  return_value=set(via_entrada)), \
                mock.patch.object(ccd.stokki_pedidos, "iterar_todos_pedidos", self.iterar), \
                mock.patch.object(ccd.cc, "executar", self.executar):
            return ccd.rodar(confirmar, sessao=mock.Mock())

    def test_conta_avancados_e_falhas_e_nao_para_na_falha(self):
        res = self._rodar(True, [0, 1, 0])
        self.assertEqual(res, {"abertos": 3, "avancados": 2, "falhas": 1, "armazenagem": 0, "via_entrada": 0})
        self.assertEqual([c.args[0] for c in self.executar.call_args_list], [[1], [2], [3]])
        self.assertTrue(all(c.args[1] is True for c in self.executar.call_args_list))

    def test_pedido_de_armazenagem_nao_conta_como_falha_nem_como_avancado(self):
        res = self._rodar(True, [0, ccd.cc.SEM_XD, 1])
        self.assertEqual(res, {"abertos": 3, "avancados": 1, "falhas": 1, "armazenagem": 1, "via_entrada": 0})

    def test_sem_confirmar_nada_avanca(self):
        res = self._rodar(False, [0, 0, 0])
        self.assertEqual(res, {"abertos": 3, "avancados": 0, "falhas": 0, "armazenagem": 0, "via_entrada": 0})
        self.assertTrue(all(c.args[1] is False for c in self.executar.call_args_list))

    def test_rodar_pula_pedido_via_entrada(self):
        for confirmar in (True, False):
            res = self._rodar(confirmar, [0], linhas=[_linha(10), _linha(55)], via_entrada={55})
            self.assertEqual([c.args[0] for c in self.executar.call_args_list], [[10]])
            self.assertEqual(res["via_entrada"], 1)
            self.assertEqual(res["abertos"], 2)

    def test_linha_fim_mostra_via_entrada_so_quando_maior_que_zero(self):
        import contextlib
        import io
        for via, esperado in (({55}, "1 via Pedido de Entrada"), ((), None)):
            saida = io.StringIO()
            with contextlib.redirect_stdout(saida):
                self._rodar(True, [0, 0], linhas=[_linha(10), _linha(55)], via_entrada=via)
            fim = [l for l in saida.getvalue().splitlines() if l.startswith("fim:")][0]
            if esperado:
                self.assertIn(esperado, fim)
            else:
                self.assertNotIn("Pedido de Entrada", fim)

    def test_embarcador_sem_xd_e_pulado(self):
        self._rodar(True, [0, 0, 0])
        self.assertEqual(self.iterar.call_count, 1)
        self.assertEqual(self.iterar.call_args.kwargs["cliente"], "98")
        self.assertEqual(ccd.cc.PERFIL["sku"], "XDQUATROESTRELAS")


class TestMain(unittest.TestCase):
    def _main(self, falhas, armazenagem=0):
        with mock.patch.object(ccd, "rodar", return_value={"abertos": 2, "avancados": 2 - falhas - armazenagem,
                                                           "falhas": falhas, "armazenagem": armazenagem}), \
                mock.patch.object(sys, "argv", ["conferir_cross_diario.py", "--confirmar"]):
            return ccd.main()

    def test_sai_1_quando_algum_pedido_falhou(self):
        self.assertEqual(self._main(1), 1)

    def test_sai_0_sem_falha(self):
        self.assertEqual(self._main(0), 0)

    def test_sai_0_quando_so_ha_pedido_de_armazenagem(self):
        self.assertEqual(self._main(0, armazenagem=2), 0)


if __name__ == "__main__":
    unittest.main()

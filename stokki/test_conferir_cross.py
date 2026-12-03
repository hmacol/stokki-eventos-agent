# -*- coding: utf-8 -*-
"""
stokki/test_conferir_cross.py -- a trava de SKU separa "pedido de armazenagem" (a pagina mostra itens e
nenhum SKU XD: fica como esta, sem alarme) de parada de verdade (outro XD, ou pagina sem itens), e
executar() devolve SEM_XD no primeiro caso, sem print de tela.

Rodar (da raiz):  py -3.11 -m unittest stokki.test_conferir_cross -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from stokki import conferir_cross as cc  # noqa: E402

CABECALHO = "Pedido de Saida\nID do Pedido: #PS-45550\nItens solicitados:\nNR. ID SKU Nome Quantidade\n"


def _pagina(itens: str):
    return mock.Mock(inner_text=mock.Mock(return_value=CABECALHO + itens))


class TestChecarSku(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(cc.PERFIL, {"sku": "XDBURIN"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_so_o_xd_do_embarcador_passa(self):
        cc._checar_sku(_pagina("1 #ITM-900 XDBURIN CROSS DOCKING BURIN 3 UN"), 1)

    def test_itens_de_verdade_sem_xd_e_pedido_de_armazenagem(self):
        with self.assertRaises(cc.NaoECross):
            cc._checar_sku(_pagina("1 #ITM-513 CARNE1 CARNE DE JACA PCT 2KG 6 UN"), 45550)

    def test_nao_e_cross_tambem_e_parar(self):
        # quem so conhece Parar (modo sem --confirmar) continua tratando
        self.assertTrue(issubclass(cc.NaoECross, cc.Parar))

    def test_pagina_sem_itens_continua_parando_com_alarme(self):
        with self.assertRaises(cc.Parar) as ctx:
            cc._checar_sku(_pagina(""), 1)
        self.assertNotIsInstance(ctx.exception, cc.NaoECross)

    def test_xd_de_outro_embarcador_continua_parando_com_alarme(self):
        with self.assertRaises(cc.Parar) as ctx:
            cc._checar_sku(_pagina("1 #ITM-7 XDFRUTAFINA CROSS 1 UN"), 1)
        self.assertNotIsInstance(ctx.exception, cc.NaoECross)

    def test_xd_do_embarcador_junto_com_outro_xd_continua_parando(self):
        with self.assertRaises(cc.Parar) as ctx:
            cc._checar_sku(_pagina("1 #ITM-900 XDBURIN X 1 UN\n2 #ITM-7 XDFRUTAFINA Y 1 UN"), 1)
        self.assertNotIsInstance(ctx.exception, cc.NaoECross)


class TestExecutar(unittest.TestCase):
    def _executar(self, checar):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "config.yaml").write_text("{}", encoding="utf-8")
        self.print_tela = mock.Mock(return_value="x.png")
        self.fase1 = mock.Mock()
        patches = (
            mock.patch.object(cc, "_RAIZ", Path(tmp.name)),
            mock.patch.object(cc, "sync_playwright", mock.MagicMock()),
            mock.patch.object(cc.ei, "_credenciais_provider", return_value=("u", "s")),
            mock.patch.object(cc.ei, "_novo_contexto_disfarcado", mock.MagicMock()),
            mock.patch.object(cc.ei, "_login_provider"),
            mock.patch.object(cc, "_situacao", return_value="Aberto"),
            mock.patch.object(cc, "_checar_sku", side_effect=checar),
            mock.patch.object(cc, "_fase1_separacao", self.fase1),
            mock.patch.object(cc.ac, "_print", self.print_tela),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return cc.executar([45550], True)

    def test_armazenagem_devolve_sem_xd_sem_print_e_sem_mexer_no_pedido(self):
        self.assertEqual(self._executar(cc.NaoECross("armazenagem")), cc.SEM_XD)
        self.print_tela.assert_not_called()
        self.fase1.assert_not_called()

    def test_parada_de_verdade_continua_devolvendo_1_com_print(self):
        self.assertEqual(self._executar(cc.Parar("SKU XD na pagina do pedido ['XDOUTRO'] != {XDBURIN}")), 1)
        self.print_tela.assert_called_once()
        self.fase1.assert_not_called()

    def test_sem_xd_nao_se_confunde_com_sucesso_nem_com_falha(self):
        self.assertNotIn(cc.SEM_XD, (0, 1))


if __name__ == "__main__":
    unittest.main()

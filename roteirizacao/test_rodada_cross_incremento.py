# -*- coding: utf-8 -*-
"""
test_rodada_cross_incremento.py -- rodada Cross das 19h40 (Hugo 30/11): avança o Cross, lista a seleção
na Stokki, incrementa só ela e avisa o Hugo. Tudo que sai do processo é mockado.

Rodar (da raiz):  py -3.11 -m unittest roteirizacao.test_rodada_cross_incremento -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import rodada_cross_incremento as rci  # noqa: E402

EMBARCADORES = [{"stkkc": 98, "apelido": "QE", "codigo_xd": "XDQE"}, {"stkkc": 18, "apelido": "DOURADO", "codigo_xd": None}]
CROSS_OK = {"abertos": 2, "avancados": 2, "falhas": 0}
INC_OK = {"selecionados": 2, "em_rota": ["#PS-3"], "em_rascunho": ["#PS-4"], "ja_em_rota": [], "pendentes": [],
          "erro": None}


def _linha(pid):
    return {"id": f'<a href="/pt-br/administrator/inventory/outbound/show/{pid}">#PS-{pid}</a>'}


class TestCodigosAguardando(unittest.TestCase):
    def test_lista_aguardando_transportador_de_cada_embarcador_cross(self):
        iterar = mock.Mock(side_effect=[iter([_linha(3), _linha(4)]), iter([_linha(9)])])
        with mock.patch.object(rci.stokki_pedidos, "iterar_todos_pedidos", iterar):
            self.assertEqual(rci.codigos_aguardando("sessao", EMBARCADORES), {"PS-3", "PS-4", "PS-9"})
        self.assertEqual([c.kwargs for c in iterar.call_args_list],
                         [{"status": "Waiting for Carrier", "cliente": "98"},
                          {"status": "Waiting for Carrier", "cliente": "18"}])


class TestRodar(unittest.TestCase):
    def _rodar(self, modo_teste=False, cross=CROSS_OK, codigos=frozenset({"PS-3", "PS-4"}), inc=INC_OK,
               sessao_erro=None):
        self.cross = mock.Mock(side_effect=cross if isinstance(cross, Exception) else None, return_value=cross)
        self.codigos = mock.Mock(side_effect=codigos if isinstance(codigos, Exception) else None,
                                 return_value=set(codigos) if not isinstance(codigos, Exception) else None)
        self.inc = mock.Mock(return_value=inc)
        self.avisar = mock.Mock(return_value="enviado")
        patches = [
            mock.patch.object(rci.incrementar_rotas, "_carregar_config", return_value={}),
            mock.patch.object(rci, "StokkiSession", side_effect=sessao_erro, return_value="sessao"),
            mock.patch.object(rci.conferir_cross_diario, "rodar", self.cross),
            mock.patch.object(rci.conferir_cross_diario, "embarcadores_cross", return_value=EMBARCADORES),
            mock.patch.object(rci, "codigos_aguardando", self.codigos),
            mock.patch.object(rci.incrementar_rotas, "main", self.inc),
            mock.patch.object(rci.notificar_whatsapp, "avisar_cross_incremento", self.avisar),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return rci.rodar(modo_teste)

    def test_rodada_normal_incrementa_so_a_selecao_e_avisa(self):
        self.assertEqual(self._rodar(), 0)
        self.cross.assert_called_once_with(confirmar=True, sessao="sessao")
        self.inc.assert_called_once_with(modo_teste=False, so_codigos={"PS-3", "PS-4"})
        cross, inc, _config = self.avisar.call_args.args
        self.assertEqual((cross, inc), (CROSS_OK, INC_OK))
        self.assertFalse(self.avisar.call_args.kwargs["modo_teste"])

    def test_modo_teste_nao_confirma_nada(self):
        self.assertEqual(self._rodar(modo_teste=True), 0)
        self.cross.assert_called_once_with(confirmar=False, sessao="sessao")
        self.inc.assert_called_once_with(modo_teste=True, so_codigos={"PS-3", "PS-4"})
        self.assertTrue(self.avisar.call_args.kwargs["modo_teste"])

    def test_selecao_vazia_nao_chama_o_incremento(self):
        self.assertEqual(self._rodar(codigos=frozenset()), 0)
        self.inc.assert_not_called()
        self.assertIsNone(self.avisar.call_args.args[1])

    def test_falha_de_pedido_no_cross_nao_derruba_a_rodada(self):
        self.assertEqual(self._rodar(cross={"abertos": 3, "avancados": 1, "falhas": 2}), 0)
        self.inc.assert_called_once()

    def test_stokki_fora_nao_incrementa_e_sai_1_com_o_motivo(self):
        self.assertEqual(self._rodar(sessao_erro=RuntimeError("login recusado (403)"),
                                     codigos=RuntimeError("login recusado (403)")), 1)
        self.inc.assert_not_called()
        cross, inc, _config = self.avisar.call_args.args
        self.assertIn("login recusado (403)", cross["erro"])
        self.assertIsNone(inc)

    def test_avanco_quebrou_mas_a_selecao_listou_o_incremento_roda_e_sai_1(self):
        self.assertEqual(self._rodar(cross=RuntimeError("navegador caiu")), 1)
        self.inc.assert_called_once()
        self.assertIn("navegador caiu", self.avisar.call_args.args[0]["erro"])

    def test_erro_do_incremento_sai_1(self):
        self.assertEqual(self._rodar(inc=dict(INC_OK, erro="Nenhuma rota de hoje")), 1)
        self.avisar.assert_called_once()


if __name__ == "__main__":
    unittest.main()

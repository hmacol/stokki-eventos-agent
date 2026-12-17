# -*- coding: utf-8 -*-
"""
Cadastro das classificacoes de Pedidos Parados (17/12).

Rodar (de dentro de painel_agentes/):
    py -3.11 -m unittest test_pedidos_parados_classificacoes -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import pedidos_parados_classificacoes as cad  # noqa: E402
import pedidos_parados_triagem as ppt  # noqa: E402


class TestCadastro(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "t.db"
        p = mock.patch.object(ppt, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.conn = ppt._conectar()
        self.addCleanup(self.conn.close)

    def _id(self, nome):
        return cad.obter(self.conn, nome)["id"]

    def test_semente_traz_as_onze_opcoes_de_antes(self):
        nomes = [c["nome"] for c in cad.listar(self.conn)]
        self.assertEqual(len(nomes), 11)
        demanda = {c["nome"] for c in cad.listar(self.conn) if c["cria_demanda"]}
        self.assertEqual(demanda, {"Cancelados", "Devolução Parcial", "Descartar", "Retornar para Estoque",
                                   "Verificar com Cliente"})
        self.assertEqual(cad.obter(self.conn, "Verificar com Cliente")["equipe_padrao"], "Atendimento")

    def test_semente_nao_ressuscita_o_que_foi_excluido(self):
        cad.excluir(self.conn, self._id("Descartar"))
        cad.garantir(self.conn)
        self.assertIsNone(cad.obter(self.conn, "Descartar"))

    def test_criar_e_nome_repetido(self):
        c = cad.criar(self.conn, "  Avaria   total ", True, "", "", "hugo")
        self.assertEqual((c["nome"], c["cria_demanda"], cad.titulo_da_demanda(c)), ("Avaria total", True, "Avaria total"))
        with self.assertRaises(cad.ErroClassificacao):
            cad.criar(self.conn, "avaria TOTAL", False, "", "", "hugo")
        with self.assertRaises(cad.ErroClassificacao):
            cad.criar(self.conn, "  ", False, "", "", "hugo")

    def test_renomear_acompanha_pedidos_ja_classificados(self):
        c = cad.criar(self.conn, "Avaria", False, "", "", "hugo")
        ppt.classificar("1", "f", "Avaria", "x")
        cad.editar(self.conn, c["id"], "Avaria total", False, "", "", "hugo")
        conn = ppt._conectar()
        self.assertEqual(conn.execute("SELECT classificacao FROM pedidos_parados_classificacao").fetchone()[0],
                         "Avaria total")
        self.assertEqual(cad.em_uso(conn, "Avaria total"), 1)
        conn.close()

    def test_sistema_nao_renomeia_nem_exclui_mas_muda_titulo(self):
        i = self._id("Cancelados")
        with self.assertRaises(cad.ErroClassificacao):
            cad.editar(self.conn, i, "Cancelado", True, "x", "", "hugo")
        with self.assertRaises(cad.ErroClassificacao):
            cad.excluir(self.conn, i)
        c = cad.editar(self.conn, i, "Cancelados", True, "Cancelar pedido", "Estoque", "hugo")
        self.assertEqual((c["titulo_demanda"], c["equipe_padrao"]), ("Cancelar pedido", "Estoque"))

    def test_classificacao_com_botao_proprio_nao_vira_demanda(self):
        i = self._id("Reenvio")
        self.assertFalse(cad.editar(self.conn, i, "Reenvio", True, "", "", "hugo")["cria_demanda"])

    def test_excluir_livre_mantem_rotulo_nos_pedidos(self):
        ppt.classificar("1", "f", "Descartar", "x")
        cad.excluir(self.conn, self._id("Descartar"))
        with self.assertRaises(ValueError):
            ppt.classificar("2", "f", "Descartar", "x")
        conn = ppt._conectar()
        self.assertEqual(cad.em_uso(conn, "Descartar"), 1)
        conn.close()

    def test_classificar_aceita_opcao_nova(self):
        cad.criar(self.conn, "Avaria", False, "", "", "hugo")
        ppt.classificar("1", "f", "Avaria", "x")

    def test_encaminhar_segue_a_chave_do_cadastro(self):
        cad.editar(self.conn, self._id("Devolução Parcial"), "Devolução Parcial", False, "", "", "hugo")
        with mock.patch.object(ppt, "_vuupt") as v:
            with self.assertRaises(ValueError):
                ppt.encaminhar_operacao("A", "Devolução Parcial", "x", equipe_id=1)
        v.assert_not_called()


if __name__ == "__main__":
    unittest.main()

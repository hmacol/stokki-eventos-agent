# -*- coding: utf-8 -*-
"""py -3.11 -m unittest stokki.test_fila_reenvio"""
import sqlite3
import unittest
from unittest import mock

from stokki import fila_reenvio as fr


class TestFilaReenvio(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.evento = mock.Mock()

    def _linha(self, fila_id):
        return fr.andamento(self.conn, [fila_id])[0]

    def test_enfileirar_nao_duplica_enquanto_aberto(self):
        a = fr.enfileirar(self.conn, 101, "#PS-1", "cliente recusou", "hugo")
        b = fr.enfileirar(self.conn, 101, "#PS-1", "cliente recusou", "hugo")
        self.assertTrue(a["novo"])
        self.assertFalse(b["novo"])
        self.assertEqual(a["fila_id"], b["fila_id"])
        self.assertEqual(fr.pendentes(self.conn), 1)

    def test_ok_grava_o_codigo_novo(self):
        f = fr.enfileirar(self.conn, 101, "#PS-1", "cliente recusou", "hugo")["fila_id"]
        reenviar = mock.Mock(return_value={"ok": True, "novo_code": "#PS-1-R1", "erro": ""})
        total = fr.processar(self.conn, reenviar=reenviar, registrar_evento=self.evento)
        reenviar.assert_called_once_with(101, "cliente recusou", "hugo")
        self.assertEqual(total["ok"], 1)
        self.assertEqual(self._linha(f)["status"], "OK")
        self.assertEqual(self._linha(f)["novo_code"], "#PS-1-R1")
        self.evento.assert_not_called()
        self.assertEqual(fr.pendentes(self.conn), 0)

    def test_recusa_de_regra_vira_erro_e_tratativa(self):
        f = fr.enfileirar(self.conn, 101, "#PS-1", "cliente recusou", "hugo")["fila_id"]
        fr.processar(self.conn, registrar_evento=self.evento,
                     reenviar=lambda *a: {"ok": False, "novo_code": "", "erro": "pedido cancelado na Stokki."})
        self.assertEqual(self._linha(f)["status"], "ERRO")
        self.assertEqual(self._linha(f)["erro"], "pedido cancelado na Stokki.")
        self.assertEqual(self.evento.call_args[0][2], "REENVIO_FALHOU")

    def test_excecao_tenta_de_novo_ate_o_limite(self):
        f = fr.enfileirar(self.conn, 101, "#PS-1", "cliente recusou", "hugo")["fila_id"]
        reenviar = mock.Mock(side_effect=RuntimeError("401"))
        for _ in range(fr.MAX_TENTATIVAS - 1):
            total = fr.processar(self.conn, reenviar=reenviar, registrar_evento=self.evento)
            self.assertEqual(total["de_novo"], 1)
            self.assertEqual(self._linha(f)["status"], "NA_FILA")
        fr.processar(self.conn, reenviar=reenviar, registrar_evento=self.evento)
        self.assertEqual(self._linha(f)["status"], "ERRO")
        self.assertEqual(reenviar.call_count, fr.MAX_TENTATIVAS)

    def test_rodando_esquecida_volta_pra_fila(self):
        f = fr.enfileirar(self.conn, 101, "#PS-1", "cliente recusou", "hugo")["fila_id"]
        self.conn.execute("UPDATE reenvios_fila SET status = 'RODANDO', atualizado_em = '2000-01-01 00:00:00'")
        self.assertEqual(fr.pendentes(self.conn), 1)
        self.assertEqual(self._linha(f)["status"], "NA_FILA")


if __name__ == "__main__":
    unittest.main()

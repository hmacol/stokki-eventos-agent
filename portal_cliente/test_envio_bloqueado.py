# -*- coding: utf-8 -*-
"""
Cliente com envio desativado (portal_clientes_envio.envio_ativo = 0) ou bloqueado na Stokki (consultada na hora) não lança
pedido: o portal avisa do bloqueio e manda procurar o Atendimento.

    py -3.11 -m unittest portal_cliente.test_envio_bloqueado
"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
for _p in (_AQUI.parent, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import envio_pedidos as ep  # noqa: E402

CNPJ = "22830809000183"


class EnvioBloqueadoTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE portal_clientes_envio (cnpj TEXT PRIMARY KEY, envio_ativo INTEGER NOT NULL DEFAULT 1)")

    def test_sem_linha_esta_liberado(self):
        self.assertFalse(ep.envio_bloqueado(self.conn, CNPJ))

    def test_flag_manual_desativada_bloqueia(self):
        self.conn.execute("INSERT INTO portal_clientes_envio VALUES (?, 1)", (CNPJ,))
        self.assertFalse(ep.envio_bloqueado(self.conn, CNPJ))
        self.conn.execute("UPDATE portal_clientes_envio SET envio_ativo = 0")
        self.assertTrue(ep.envio_bloqueado(self.conn, "22.830.809/0001-83"))

    def test_bloqueado_na_stokki_bloqueia_mesmo_com_flag_ativa(self):
        self.conn.execute("INSERT INTO portal_clientes_envio VALUES (?, 1)", (CNPJ,))
        self.assertTrue(ep.envio_bloqueado(self.conn, "22.830.809/0001-83", {CNPJ}))
        self.assertFalse(ep.envio_bloqueado(self.conn, CNPJ, {"11111111000111"}))
        self.assertFalse(ep.envio_bloqueado(self.conn, CNPJ, None))   # nao deu pra consultar: segue

    def test_exigir_consulta_a_stokki_na_hora_e_barra_com_mensagem_do_atendimento(self):
        with mock.patch("stokki.clientes_situacao.bloqueados_ao_vivo", return_value={CNPJ}) as consulta:
            with self.assertRaises(ep.ErroEnvio) as e:
                ep.exigir_cliente_liberado(self.conn, [CNPJ], {})
        consulta.assert_called_once()
        self.assertIn("Atendimento", str(e.exception))
        self.assertIn("bloqueio", str(e.exception))

    def test_exigir_libera_quando_a_stokki_nao_responde(self):
        with mock.patch("stokki.clientes_situacao.bloqueados_ao_vivo", return_value=None):
            ep.exigir_cliente_liberado(self.conn, [CNPJ], {})   # nao levanta


if __name__ == "__main__":
    unittest.main()

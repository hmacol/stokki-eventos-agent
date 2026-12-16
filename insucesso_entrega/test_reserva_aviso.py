# -*- coding: utf-8 -*-
"""Reserva da marca ANTES do e-mail de insucesso (lock do banco nao gera reenvio)."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "insucesso_entrega"))

import fingerprint_aguardando_resposta as fp  # noqa: E402


class TestReservaAviso(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(fp, "DB_PATH", Path(self.tmp.name) / "d.db")
        p.start()
        self.addCleanup(p.stop)

    def test_reserva_bloqueia_reenvio_e_desfazer_libera(self):
        self.assertTrue(fp.pode_notificar(10))
        ok, anterior = fp.reservar_notificacao(10, 5, sender_id=1, code="PS-1")
        self.assertTrue(ok)
        self.assertIsNone(anterior)
        self.assertFalse(fp.pode_notificar(10))      # lock depois do e-mail nao reenviaria
        self.assertTrue(fp.desfazer_reserva(10, anterior))
        self.assertTrue(fp.pode_notificar(10))       # envio falhou: tenta de novo no proximo ciclo

    def test_desfazer_restaura_ultima_notificacao_anterior(self):
        fp.reservar_notificacao(11, 5)
        conn = fp._conectar()
        conn.execute("UPDATE insucessos_aguardando_resposta SET ultima_notificacao_em = '2020-01-01 10:00:00'")
        conn.commit()
        conn.close()
        ok, anterior = fp.reservar_notificacao(11, 5)
        self.assertEqual(anterior, "2020-01-01 10:00:00")
        fp.desfazer_reserva(11, anterior)
        self.assertTrue(fp.pode_notificar(11))

    def test_banco_travado_apos_retentativas_nao_levanta(self):
        travado = sqlite3.OperationalError("database is locked")
        with mock.patch.object(fp, "ESPERAS_LOCK", (0, 0)), mock.patch.object(fp, "_conectar", side_effect=travado) as c:
            self.assertEqual(fp.reservar_notificacao(12, 5), (False, None))
            self.assertEqual(c.call_count, 3)

    def test_outro_erro_do_banco_sobe(self):
        with mock.patch.object(fp, "ESPERAS_LOCK", (0,)), \
                mock.patch.object(fp, "_conectar", side_effect=sqlite3.OperationalError("no such table: x")):
            with self.assertRaises(sqlite3.OperationalError):
                fp.reservar_notificacao(13, 5)


if __name__ == "__main__":
    unittest.main()

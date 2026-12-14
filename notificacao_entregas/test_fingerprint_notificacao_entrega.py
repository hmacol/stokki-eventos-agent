# -*- coding: utf-8 -*-
"""py -3.11 -m unittest notificacao_entregas.test_fingerprint_notificacao_entrega"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from notificacao_entregas import fingerprint_notificacao_entrega as fp

SERVICO = {"id": 111, "code": "#PS-36327", "sender_id": 900, "status_done": "success",
           "completed_at": "2026-09-17 12:22:19"}


class TestFingerprint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.conn = fp.conectar(Path(self._tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def test_sem_registro(self):
        self.assertEqual(fp.estados(self.conn, [111, 222]), {})
        self.assertEqual(fp.estados(self.conn, []), {})

    def test_registrar_e_ler(self):
        fp.registrar(self.conn, SERVICO, "AGUARDANDO_CANHOTO", motivo="aguardando canhoto")
        self.assertEqual(fp.estados(self.conn, [111]), {111: "AGUARDANDO_CANHOTO"})
        linha = self.conn.execute("SELECT * FROM notificacoes_entrega").fetchone()
        self.assertEqual((linha["codigo"], linha["sender_id"], linha["status_done"]), ("PS-36327", 900, "success"))
        self.assertIsNone(linha["enviado_em"])

    def test_transicao_preserva_primeira_vista_e_marca_envio(self):
        fp.registrar(self.conn, SERVICO, "AGUARDANDO_CANHOTO")
        antes = self.conn.execute("SELECT primeira_vista_em FROM notificacoes_entrega").fetchone()[0]
        self.conn.execute("UPDATE notificacoes_entrega SET primeira_vista_em='2026-01-01 00:00:00'")
        fp.registrar(self.conn, SERVICO, "ENVIADO", com_canhoto=True, destinatarios="a@x.com, b@x.com")
        linha = self.conn.execute("SELECT * FROM notificacoes_entrega").fetchone()
        self.assertTrue(antes)
        self.assertEqual(linha["primeira_vista_em"], "2026-01-01 00:00:00")
        self.assertEqual((linha["estado"], linha["com_canhoto"], linha["destinatarios"]),
                         ("ENVIADO", 1, "a@x.com, b@x.com"))
        self.assertIsNotNone(linha["enviado_em"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM notificacoes_entrega").fetchone()[0], 1)

    def test_tres_falhas_de_envio_viram_erro_definitivo(self):
        self.assertEqual(fp.registrar_falha_envio(self.conn, SERVICO), "FALHA_ENVIO")
        self.assertEqual(fp.registrar_falha_envio(self.conn, SERVICO), "FALHA_ENVIO")
        self.assertEqual(fp.registrar_falha_envio(self.conn, SERVICO), "ERRO_ENVIO")
        self.assertEqual(fp.estados(self.conn, [111]), {111: "ERRO_ENVIO"})

    def test_muitos_ids_passam_do_limite_de_parametros_do_sqlite(self):
        fp.registrar(self.conn, SERVICO, "ENVIADO")
        self.assertEqual(fp.estados(self.conn, list(range(1, 2500))), {111: "ENVIADO"})

    def test_pendencia_sobrevive_ao_registrar_e_fecha(self):
        fp.registrar(self.conn, SERVICO, "ENVIADO", destinatarios="a@x.com")
        fp.marcar_canhoto_pendente(self.conn, SERVICO["id"])
        fp.registrar(self.conn, SERVICO, "ENVIADO", destinatarios="a@x.com")   # regrava a linha inteira
        self.assertEqual([r["service_id"] for r in fp.pendencias_canhoto(self.conn)], [SERVICO["id"]])
        fp.fechar_canhoto(self.conn, SERVICO["id"], "enviado")
        self.assertEqual(fp.pendencias_canhoto(self.conn), [])
        linha = self.conn.execute("SELECT canhoto_fechado_em, canhoto_motivo FROM notificacoes_entrega").fetchone()
        self.assertIsNotNone(linha["canhoto_fechado_em"])
        self.assertEqual(linha["canhoto_motivo"], "enviado")

    def test_contar_falha_canhoto_soma_e_sobrevive_ao_registrar(self):
        fp.registrar(self.conn, SERVICO, "ENVIADO")
        fp.marcar_canhoto_pendente(self.conn, SERVICO["id"])
        self.assertEqual(fp.contar_falha_canhoto(self.conn, SERVICO["id"]), 1)
        fp.registrar(self.conn, SERVICO, "ENVIADO")
        self.assertEqual(fp.contar_falha_canhoto(self.conn, SERVICO["id"]), 2)

    def _linha(self):
        return self.conn.execute("SELECT * FROM notificacoes_entrega WHERE service_id = ?", (SERVICO["id"],)).fetchone()

    def test_fechamento_sem_envio_atrasado_nao_sobrescreve_enviado(self):
        fp.registrar(self.conn, SERVICO, "ENVIADO")
        fp.marcar_canhoto_pendente(self.conn, SERVICO["id"])
        self.assertTrue(fp.reservar_canhoto(self.conn, SERVICO["id"]))
        fp.fechar_canhoto(self.conn, SERVICO["id"], "enviado")          # quem tem a reserva fecha (pendente = 2)
        self.assertEqual((self._linha()["canhoto_pendente"], self._linha()["canhoto_motivo"]), (0, "enviado"))
        self.assertFalse(fp.fechar_canhoto_sem_envio(self.conn, SERVICO["id"], "cliente ou tela desligou"))
        self.assertEqual(self._linha()["canhoto_motivo"], "enviado")

    def test_fechamento_sem_envio_age_na_linha_pendente(self):
        fp.registrar(self.conn, SERVICO, "ENVIADO")
        fp.marcar_canhoto_pendente(self.conn, SERVICO["id"])
        self.assertTrue(fp.fechar_canhoto_sem_envio(self.conn, SERVICO["id"], "expirou"))
        self.assertEqual((self._linha()["canhoto_pendente"], self._linha()["canhoto_motivo"]), (0, "expirou"))

    def test_reserva_grava_a_hora_e_liberar_limpa(self):
        fp.registrar(self.conn, SERVICO, "ENVIADO")
        fp.marcar_canhoto_pendente(self.conn, SERVICO["id"])
        self.assertTrue(fp.reservar_canhoto(self.conn, SERVICO["id"]))
        self.assertIsNotNone(self._linha()["canhoto_reservado_em"])
        fp.liberar_canhoto(self.conn, SERVICO["id"])
        self.assertIsNone(self._linha()["canhoto_reservado_em"])

    def test_reservas_presas_so_as_reservadas_antes_do_horario(self):
        for sid, quando in ((1, "2026-09-17 10:00:00"), (2, "2026-09-17 11:30:00")):
            fp.registrar(self.conn, {**SERVICO, "id": sid, "code": f"#PS-{sid}"}, "ENVIADO")
            self.conn.execute("UPDATE notificacoes_entrega SET canhoto_pendente = 2, canhoto_reservado_em = ? "
                              "WHERE service_id = ?", (quando, sid))
        self.conn.commit()
        self.assertEqual([r["codigo"] for r in fp.reservas_presas(self.conn, "2026-09-17 11:00:00")], ["PS-1"])

    def test_banco_antigo_ganha_as_colunas(self):
        arquivo = Path(self._tmp.name) / "antigo.db"
        antigo = sqlite3.connect(arquivo)
        antigo.execute("""
            CREATE TABLE notificacoes_entrega (
                service_id INTEGER PRIMARY KEY, codigo TEXT, sender_id INTEGER, status_done TEXT,
                completed_at TEXT, estado TEXT NOT NULL, motivo_estado TEXT,
                com_canhoto INTEGER NOT NULL DEFAULT 0, destinatarios TEXT,
                tentativas_envio INTEGER NOT NULL DEFAULT 0, primeira_vista_em TEXT NOT NULL,
                atualizado_em TEXT NOT NULL, enviado_em TEXT)""")
        antigo.execute("INSERT INTO notificacoes_entrega (service_id, estado, primeira_vista_em, atualizado_em) "
                       "VALUES (5, 'ENVIADO', 'x', 'x')")
        antigo.commit()
        antigo.close()
        conn = fp.conectar(arquivo)
        try:
            self.assertTrue({"canhoto_pendente", "canhoto_tentativas", "canhoto_fechado_em", "canhoto_motivo",
                             "canhoto_reservado_em"}
                            <= {r[1] for r in conn.execute("PRAGMA table_info(notificacoes_entrega)")})
            linha = conn.execute("SELECT canhoto_pendente, canhoto_tentativas FROM notificacoes_entrega").fetchone()
            self.assertEqual((linha[0], linha[1]), (0, 0))
            conn.close()
            conn = fp.conectar(arquivo)   # segunda vez nao tenta ALTER de novo
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()

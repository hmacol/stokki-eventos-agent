# -*- coding: utf-8 -*-
"""py -3.11 -m unittest stokki.test_anexar_etiqueta_portal -v"""
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from stokki import anexar_etiqueta_portal as aep

FABENNE = "49874051000131"
OUTRO = "48654566000163"
AGORA = datetime(2026, 11, 30, 10, 0, 0)
ATIVO = {"estacao_impressao": {"anexar_etiqueta_portal": {"ativo": True}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pasta = Path(self.tmp.name)
        self.db = self.pasta / "dados.db"
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE portal_envios (id INTEGER PRIMARY KEY, cnpj_embarcador TEXT, status TEXT, codigo_pedido TEXT)")
        conn.execute("CREATE TABLE portal_envios_anexos (id INTEGER PRIMARY KEY, envio_id INTEGER, arquivo TEXT, "
                     "tipo TEXT, criado_em TEXT)")
        conn.commit()
        conn.close()
        p = mock.patch.object(aep, "avisar_equipe")
        self.m_aviso = p.start()
        self.addCleanup(p.stop)
        self.chamadas = []

    def _anexo(self, anexo_id, envio_id=1, codigo="PS-100", cnpj=FABENNE, tipo="Outro", status="CRIADO", arquivo=True):
        nome = f"e_{anexo_id}.pdf"
        if arquivo:
            (self.pasta / nome).write_bytes(b"%PDF-1.4")
        conn = sqlite3.connect(self.db)
        if not conn.execute("SELECT 1 FROM portal_envios WHERE id = ?", (envio_id,)).fetchone():
            conn.execute("INSERT INTO portal_envios VALUES (?,?,?,?)", (envio_id, cnpj, status, codigo))
        conn.execute("INSERT INTO portal_envios_anexos VALUES (?,?,?,?,?)",
                     (anexo_id, envio_id, nome, tipo, "2026-11-29 10:00:00"))
        conn.commit()
        conn.close()

    def _exec(self, erro=""):
        def f(_config, prontos):
            self.chamadas.append([(c["codigo_pedido"], c["rotulo"]) for c, _ in prontos])
            return {c["anexo_id"]: erro for c, _ in prontos}
        return f

    def _rodar(self, config=ATIVO, **kw):
        return aep.anexar_etiquetas_do_portal(config, agora=AGORA, db_path=self.db, pasta_anexos=self.pasta, **kw)

    def _estado(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT anexo_id, status, tentativas FROM portal_etiqueta_stokki ORDER BY anexo_id").fetchall()
        except sqlite3.OperationalError:       # nada gravado: a tabela nem foi criada
            return []
        finally:
            conn.close()


class TestAnexarEtiqueta(Base):
    def test_desligada_nao_faz_nada(self):
        self._anexo(1)
        r = self._rodar(config={}, executar=self._exec())
        self.assertIn("desligada", r["motivo"])
        self.assertEqual(self.chamadas, [])

    def test_anexa_so_fabenne_e_so_o_que_nao_e_boleto_nf_xml(self):
        self._anexo(1, envio_id=1, codigo="PS-100")
        self._anexo(2, envio_id=2, codigo="PS-101", tipo="Boleto")
        self._anexo(3, envio_id=3, codigo="PS-102", tipo="Nota Fiscal")
        self._anexo(4, envio_id=4, codigo="PS-103", tipo="XML da NF-e")
        self._anexo(5, envio_id=5, codigo="PS-104", cnpj=OUTRO)
        r = self._rodar(executar=self._exec())
        self.assertEqual(self.chamadas, [[("PS-100", "Etiqueta")]])
        self.assertEqual(r["anexadas"], ["PS-100"])
        self.assertEqual(self._estado(), [(1, "ANEXADA", 0)])

    def test_segunda_etiqueta_do_pedido_ganha_rotulo_numerado(self):
        self._anexo(1)
        self._anexo(2)
        self._rodar(executar=self._exec())
        self.assertEqual(self.chamadas, [[("PS-100", "Etiqueta"), ("PS-100", "Etiqueta 2")]])

    def test_ja_anexada_nao_sobe_de_novo_e_mantem_a_numeracao(self):
        self._anexo(1)
        self._rodar(executar=self._exec())
        self._anexo(2)
        self.chamadas.clear()
        self._rodar(executar=self._exec())
        self.assertEqual(self.chamadas, [[("PS-100", "Etiqueta 2")]])

    def test_pedido_nao_criado_na_stokki_fica_de_fora(self):
        self._anexo(1, status="ENVIANDO")
        r = self._rodar(executar=self._exec())
        self.assertEqual(r["candidatos"], 0)
        self.assertEqual(self.chamadas, [])

    def test_falha_tenta_3_vezes_e_avisa_a_equipe(self):
        self._anexo(1)
        for _ in range(2):
            r = self._rodar(executar=self._exec("deu ruim"))
            self.assertEqual(r["desistidos"], [])
        r = self._rodar(executar=self._exec("deu ruim"))
        self.assertEqual(len(r["desistidos"]), 1)
        self.m_aviso.assert_called_once()
        self.assertEqual(self._estado(), [(1, "ERRO", 3)])
        self.chamadas.clear()
        self._rodar(executar=self._exec())
        self.assertEqual(self.chamadas, [])          # ERRO nao e tentado de novo

    def test_arquivo_sumido_vira_erro_direto(self):
        self._anexo(1, arquivo=False)
        r = self._rodar(executar=self._exec())
        self.assertEqual(len(r["desistidos"]), 1)
        self.assertEqual(self.chamadas, [])

    def test_stokki_fora_nao_gasta_tentativa(self):
        self._anexo(1)

        def cai(*_a):
            raise RuntimeError("provider ocupada")
        r = self._rodar(executar=cai)
        self.assertIn("indisponível", r["motivo"])
        self.assertEqual(self._estado(), [])

    def test_dry_run_so_lista_mesmo_desligada(self):
        self._anexo(1)
        r = self._rodar(config={}, dry_run=True, executar=self._exec())
        self.assertEqual(r["simulados"], ["PS-100"])
        self.assertEqual(self.chamadas, [])

    def test_so_codigos_limita_o_piloto(self):
        self._anexo(1, envio_id=1, codigo="PS-100")
        self._anexo(2, envio_id=2, codigo="PS-200")
        cfg = {"estacao_impressao": {"anexar_etiqueta_portal": {"ativo": True, "so_codigos": ["PS-200"]}}}
        self._rodar(config=cfg, executar=self._exec())
        self.assertEqual(self.chamadas, [[("PS-200", "Etiqueta")]])


if __name__ == "__main__":
    unittest.main()

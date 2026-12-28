# -*- coding: utf-8 -*-
"""
Quem ja tem rota no dia nao ve, nao e avisado e nao pega outra oferta (Hugo, 27/12).

    py -3.11 -m unittest nucleo.test_rota_no_dia -v
"""
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from nucleo import banco, operacao  # noqa: E402
from nucleo.operacao import OperacaoInvalida  # noqa: E402
from regras import ofertas_rota  # noqa: E402

AGENTE, OFERTA, OUTRA = 4343, 100, 200


class TestRotaNoDia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "t.db"
        for alvo, nome in ((banco, "DB_PATH"), (ofertas_rota, "_DB_PATH")):
            p = mock.patch.object(alvo, nome, db)
            p.start()
            self.addCleanup(p.stop)
        ofertas_rota._conectar().close()
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, data_alvo TEXT, lote_id TEXT, "
                          "status TEXT, agent_id INTEGER, criado_em TEXT)")
        self.data = (date.today() + timedelta(days=2)).isoformat()
        self.conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, criado_em) "
                          "VALUES (?, ?, '{}', ?, 'v1')", (OFERTA, self.data, json.dumps([{"agent_id": AGENTE}])))
        self.conn.commit()

    def _rascunho(self, rid=OUTRA, status="RASCUNHO", agente=AGENTE, lote="L2", criado="2", data=None):
        self.conn.execute("INSERT INTO rascunhos_rota VALUES (?, ?, ?, ?, ?, ?)",
                          (rid, data or self.data, lote, status, agente, criado))
        self.conn.commit()

    def _rota(self, status="PLANEJADA", rascunho=None):
        self.conn.execute("INSERT INTO nucleo_rotas (data_rota, agent_id, status, rascunho_id) VALUES (?, ?, ?, ?)",
                          (self.data, AGENTE, status, rascunho))
        self.conn.commit()

    def _ve(self):
        abertas = operacao.listar_ofertas(self.conn, AGENTE)["abertas"]
        avisos = ofertas_rota.listar_liberacoes_pendentes("2999-01-01T00:00:00Z")
        self.assertEqual(bool(abertas), bool(avisos))           # aviso e lista andam juntos
        return bool(abertas)

    def test_sem_rota_ve_a_oferta(self):
        self.assertTrue(self._ve())

    def test_rota_atribuida_a_mao_esconde_e_recusa_a_escolha(self):
        self._rascunho()
        self.assertFalse(self._ve())
        with self.assertRaises(OperacaoInvalida) as ctx:
            operacao.escolher_oferta(self.conn, AGENTE, OFERTA)
        self.assertIn("já tem rota", ctx.exception.mensagem)

    def test_rota_enviada_esconde(self):
        self._rota(rascunho=OUTRA)
        self.assertFalse(self._ve())

    def test_rota_cancelada_de_outro_dia_ou_descartada_nao_conta(self):
        self._rascunho(300, data="2000-01-01")
        self._rascunho(301, status="DESCARTADO")
        self._rascunho(OUTRA, status="ENVIADO")
        self._rota(status="CANCELADA", rascunho=OUTRA)
        self.assertTrue(self._ve())

    def test_rascunho_de_lote_antigo_nao_conta(self):
        self._rascunho(300, lote="L1", criado="1")
        self._rascunho(301, agente=None, lote="L2", criado="2")
        self.assertTrue(self._ve())

    def test_cadastro_com_duas_rotas_por_dia(self):
        self.conn.execute("INSERT INTO bd_motoristas (AGENT_ID_VUUPT, MAX_ROTAS_DIA, NOME_MOTORISTA, criado_em, atualizado_em) VALUES (?, 2, 'joao', '1', '1')", (AGENTE,))
        self._rascunho(OUTRA, status="ENVIADO")
        self._rota(rascunho=OUTRA)                               # mesma rota: conta uma vez
        self.assertTrue(self._ve())
        self._rota()
        self.assertFalse(self._ve())

    def test_lista_corrompida_nao_derruba_o_aviso_das_outras(self):
        self.conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, criado_em) "
                          "VALUES (101, ?, '{}', 'lixo', 'v1')", (self.data,))
        self.conn.commit()
        self.assertEqual(len(ofertas_rota.listar_liberacoes_pendentes("2999-01-01T00:00:00Z")), 1)

    def test_usuario_de_teste_sempre_ve(self):
        self._rascunho(agente=ofertas_rota.AGENT_ID_USUARIO_TESTE)
        self.assertFalse(ofertas_rota.motorista_lotado(self.conn, ofertas_rota.AGENT_ID_USUARIO_TESTE, self.data))


if __name__ == "__main__":
    unittest.main()

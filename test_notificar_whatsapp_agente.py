# -*- coding: utf-8 -*-
"""py -3.11 -m unittest test_notificar_whatsapp_agente"""
import os
import sqlite3
import unittest
from datetime import datetime
from unittest import mock

import notificar_whatsapp as nw

AGORA = datetime(2026, 12, 28, 10, 0)
WA = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s", "grupo_id": "g@g.us",
      "intervalo_min_seg": 0}


class Teto(unittest.TestCase):
    def setUp(self):
        # a chave le so o config do teste (nunca a tela do banco de verdade)
        p = mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"})
        p.start()
        self.addCleanup(p.stop)
        env = mock.patch.object(nw.integracao_openwa, "enviar_texto", return_value=(True, "m"))
        self.enviar = env.start()
        self.addCleanup(env.stop)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)

    def _mandar(self, origem, n, config=None):
        return nw.despachar(config or {"whatsapp_notificacoes": dict(WA)}, origem, "t", "oi", f"{origem}:{n}",
                            conn=self.conn, agora=AGORA, dormir=mock.MagicMock())

    def test_teto_do_agente_e_proprio(self):
        for n in range(12):
            self.assertEqual(self._mandar("outra", n), "enviado")
        for n in range(12):
            self.assertEqual(self._mandar(nw.ORIGEM_AGENTE_LOGISTICA, n), "enviado")
        self.assertEqual(self._mandar(nw.ORIGEM_AGENTE_LOGISTICA, 12), "nao_enviado")
        self.assertEqual(nw.TETO_AGENTE_LOGISTICA_PADRAO, 12)

    def test_teto_do_agente_vem_do_config(self):
        config = {"whatsapp_notificacoes": dict(WA), "agente_logistica": {"teto_whatsapp_dia": 1}}
        self.assertEqual(self._mandar(nw.ORIGEM_AGENTE_LOGISTICA, 1, config), "enviado")
        self.assertEqual(self._mandar(nw.ORIGEM_AGENTE_LOGISTICA, 2, config), "nao_enviado")

    def test_agente_nao_gasta_o_teto_dos_outros_avisos(self):
        for n in range(3):
            self._mandar(nw.ORIGEM_AGENTE_LOGISTICA, n)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, "alerta_qualquer"), 0)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, nw.ORIGEM_ASSISTENTE), 0)
        self.assertEqual(nw._enviados_hoje(self.conn, AGORA, nw.ORIGEM_AGENTE_LOGISTICA), 3)

    def test_mensagem_longa_do_agente_vai_inteira(self):
        texto = "\n".join(f"linha {n} " + "x" * 60 for n in range(12))
        self.assertEqual(nw.despachar({"whatsapp_notificacoes": dict(WA)}, nw.ORIGEM_AGENTE_LOGISTICA, "t", texto,
                                      conn=self.conn, agora=AGORA), "enviado")
        self.assertEqual(self.enviar.call_args.args[2], texto)


if __name__ == "__main__":
    unittest.main()

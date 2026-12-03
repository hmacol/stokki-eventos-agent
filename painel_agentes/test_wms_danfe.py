# -*- coding: utf-8 -*-
"""
Leitor de DANFE do Receber (wms_danfe.py): chave valida, achar o Pedido de Entrada, NF segurada e aviso unico.

    py -3.11 -m unittest test_wms_danfe   (de dentro de painel_agentes/)
"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _RAIZ / "portal_cliente", _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import wms_danfe as wd  # noqa: E402

CNPJ = "11222333000181"


def chave(cnpj=CNPJ, numero=1234):
    """Chave de 44 digitos com DV correto: UF 35, AAMM, CNPJ, modelo 55, serie 1, numero, tpEmis, cNF."""
    base = "352512" + cnpj + "55" + "001" + f"{numero:09d}" + "1" + "12345678"
    soma = sum(int(d) * (2 + i % 8) for i, d in enumerate(reversed(base)))
    resto = soma % 11
    return base + str(0 if resto < 2 else 11 - resto)


def banco():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE wms_recebimentos (id INTEGER PRIMARY KEY, codigo TEXT, stkkc_id TEXT DEFAULT '', estado TEXT DEFAULT 'ESPERADO',
                                       chave_nfe TEXT DEFAULT '', ref_pedido TEXT DEFAULT '');
        CREATE TABLE interno (stkkc_id INTEGER, cnpj_embarcador TEXT);
        CREATE TABLE portal_entradas (id INTEGER PRIMARY KEY, chave_nfe TEXT, status TEXT, stokki_codigo TEXT, wms_recebimento_id INTEGER);
    """)
    return conn


class TestChave(unittest.TestCase):
    def test_valida_e_ignora_separadores(self):
        c = chave()
        self.assertEqual(wd.chave_valida(c), c)
        self.assertEqual(wd.chave_valida(" ".join(c[i:i + 4] for i in range(0, 44, 4))), c)

    def test_dv_errado_tamanho_errado_e_lixo(self):
        c = chave()
        errada = c[:43] + str((int(c[43]) + 1) % 10)
        for ruim in (errada, c[:40], "", None, "abc"):
            self.assertIsNone(wd.chave_valida(ruim))

    def test_partes(self):
        self.assertEqual(wd.partes(chave(numero=1234)), {"cnpj": CNPJ, "serie": "1", "numero": "1234"})


class TestLocalizarPe(unittest.TestCase):
    def setUp(self):
        self.conn = banco()

    def test_sem_nada_nao_tem(self):
        self.assertIsNone(wd.localizar_pe(self.conn, chave()))

    def test_recebimento_espelhado_pela_chave(self):
        self.conn.execute("INSERT INTO wms_recebimentos (id, codigo, chave_nfe) VALUES (7, '#PE-1', ?)", (chave(),))
        self.assertEqual(wd.localizar_pe(self.conn, chave())["recebimento_id"], 7)

    def test_recebimento_cancelado_nao_conta(self):
        self.conn.execute("INSERT INTO wms_recebimentos (id, codigo, chave_nfe, estado) VALUES (7, '#PE-1', ?, 'CANCELADO')", (chave(),))
        self.assertIsNone(wd.localizar_pe(self.conn, chave()))

    def test_ref_do_pedido_igual_ao_numero_do_mesmo_emitente(self):
        self.conn.execute("INSERT INTO interno VALUES (48, ?)", (CNPJ,))
        self.conn.execute("INSERT INTO wms_recebimentos (id, codigo, stkkc_id, ref_pedido) VALUES (8, '#PE-2', '48', '001234')")
        self.assertEqual(wd.localizar_pe(self.conn, chave(numero=1234))["recebimento_id"], 8)

    def test_ref_do_pedido_de_outro_emitente_nao_conta(self):
        self.conn.execute("INSERT INTO interno VALUES (48, '99999999000199')")
        self.conn.execute("INSERT INTO wms_recebimentos (id, codigo, stkkc_id, ref_pedido) VALUES (8, '#PE-2', '48', '1234')")
        self.assertIsNone(wd.localizar_pe(self.conn, chave(numero=1234)))

    def test_entrada_do_portal(self):
        self.conn.execute("INSERT INTO portal_entradas (chave_nfe, status, stokki_codigo) VALUES (?, 'ANUNCIADO', '')", (chave(),))
        pe = wd.localizar_pe(self.conn, chave())
        self.assertEqual(pe["origem"], "portal")

    def test_entrada_cancelada_do_portal_nao_conta(self):
        self.conn.execute("INSERT INTO portal_entradas (chave_nfe, status) VALUES (?, 'CANCELADO')", (chave(),))
        self.assertIsNone(wd.localizar_pe(self.conn, chave()))


class TestLer(unittest.TestCase):
    def setUp(self):
        self.conn = banco()
        self.avisos = []
        p = mock.patch.object(wd.ch, "conectar", side_effect=RuntimeError("sem banco do portal"))
        p.start()
        self.addCleanup(p.stop)

    def _avisar(self, conn, leitura, config):
        self.avisos.append(leitura["numero_nf"])
        return {"texto": "avisado", "chamado_id": None}

    def _ler(self, texto=None):
        return wd.ler(self.conn, texto or chave(), "Jonas", {}, avisar=self._avisar)

    def test_chave_invalida_levanta(self):
        with self.assertRaises(wd.ErroDanfe):
            self._ler("123")

    def test_com_pe_nao_avisa(self):
        self.conn.execute("INSERT INTO wms_recebimentos (id, codigo, chave_nfe) VALUES (7, '#PE-1', ?)", (chave(),))
        r = self._ler()
        self.assertTrue(r["tem_pe"])
        self.assertEqual((r["estado"], r["recebimento_id"], self.avisos), (wd.COM_PE, 7, []))

    def test_sem_pe_segura_e_avisa_uma_vez(self):
        r = self._ler()
        self.assertEqual((r["estado"], r["segurada"], self.avisos), (wd.SEGURADA, True, ["1234"]))
        self._ler()
        self.assertEqual(self.avisos, ["1234"])  # segunda leitura reconfere, nao avisa de novo

    def test_pe_que_aparece_depois_resolve(self):
        self._ler()
        self.conn.execute("INSERT INTO wms_recebimentos (id, codigo, chave_nfe) VALUES (7, '#PE-1', ?)", (chave(),))
        self.assertEqual(wd.seguradas(self.conn), [])
        self.assertEqual(self.conn.execute("SELECT estado FROM wms_danfe_leituras").fetchone()[0], wd.RESOLVIDA)

    def test_liberar_exige_texto_e_so_vale_pra_segurada(self):
        lid = self._ler()["id"]
        with self.assertRaises(wd.ErroDanfe):
            wd.liberar(self.conn, lid, "  ", "ana")
        self.assertEqual(wd.liberar(self.conn, lid, "PE direto na Stokki", "ana")["estado"], wd.LIBERADA)
        with self.assertRaises(wd.ErroDanfe):
            wd.liberar(self.conn, lid, "de novo", "ana")
        self.assertEqual(self._ler()["estado"], wd.LIBERADA)  # liberada continua liberada


class TestAvisarSemPe(unittest.TestCase):
    LEITURA = {"chave": chave(), "cnpj_emitente": CNPJ, "numero_nf": "1234", "embarcador": "Acme"}

    def _rodar(self, decisao_acao, origem="tela", emails=("acme@x.com",), desligado=False, grupo="g@g.us"):
        conn = banco()
        enviar, wpp, conn_ch = mock.Mock(return_value=True), mock.Mock(return_value="enviado"), mock.MagicMock()
        decisao = mock.Mock(acao=decisao_acao, origem=origem, destino_piloto="hugo@teste")
        config = {"whatsapp_notificacoes": {"grupo_atendimento_id": grupo}} if grupo else {}
        with mock.patch.object(wd, "decidir", return_value=decisao), \
                mock.patch.object(wd, "_emails_do_embarcador", return_value=(list(emails), desligado)), \
                mock.patch.object(wd.auth_cliente, "buscar_embarcador", return_value={"cnpj": CNPJ, "sender_id": 1, "nome": "Acme"}), \
                mock.patch.object(wd.ch, "criar_chamado", return_value={"id": 55}) as criar, \
                mock.patch.object(wd.ch, "mensagem_sistema"):
            r = wd.avisar_sem_pe(conn, dict(self.LEITURA), config, conn_ch=conn_ch, enviar=enviar, whatsapp=wpp)
        return r, enviar, wpp, criar

    def test_enviar_manda_email_ao_cliente_abre_chamado_e_avisa_o_atendimento(self):
        r, enviar, wpp, criar = self._rodar("ENVIAR")
        self.assertEqual(enviar.call_args.args[0], ["acme@x.com"])
        self.assertEqual(r["chamado_id"], 55)
        self.assertEqual(wpp.call_args.kwargs["grupo_id"], "g@g.us")

    def test_piloto_redireciona_o_email_e_nao_abre_chamado(self):
        r, enviar, wpp, criar = self._rodar("PILOTO")
        self.assertEqual(enviar.call_args.args[0], ["hugo@teste"])
        criar.assert_not_called()
        self.assertIsNone(r["chamado_id"])
        wpp.assert_called_once()  # o atendimento sempre e avisado

    def test_nasce_preso_quando_a_decisao_vem_do_config(self):
        r, enviar, wpp, criar = self._rodar("ENVIAR", origem="config")
        self.assertNotEqual(enviar.call_args.args[0], ["acme@x.com"])
        criar.assert_not_called()

    def test_tela_em_NAO_nao_manda_ao_embarcador_mas_avisa_o_atendimento(self):
        r, enviar, wpp, criar = self._rodar("NAO")
        enviar.assert_not_called()
        wpp.assert_called_once()

    def test_sem_grupo_do_atendimento_nao_chama_o_whatsapp(self):
        r, enviar, wpp, criar = self._rodar("ENVIAR", grupo="")
        wpp.assert_not_called()
        self.assertIn("grupo_atendimento_id", r["texto"])

    def test_falha_no_whatsapp_nao_levanta(self):
        conn = banco()
        wpp = mock.Mock(side_effect=RuntimeError("fora do ar"))
        with mock.patch.object(wd, "decidir", return_value=mock.Mock(acao="NAO", origem="tela", destino_piloto="")), \
                mock.patch.object(wd, "_emails_do_embarcador", return_value=([], False)):
            r = wd.avisar_sem_pe(conn, dict(self.LEITURA), {"whatsapp_notificacoes": {"grupo_atendimento_id": "g"}},
                                 enviar=mock.Mock(), whatsapp=wpp)
        self.assertIn("falhou", r["texto"])


if __name__ == "__main__":
    unittest.main()

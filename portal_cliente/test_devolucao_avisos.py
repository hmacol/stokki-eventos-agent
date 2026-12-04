# -*- coding: utf-8 -*-
"""Avisos da devolucao de estoque no worker do portal (galpao e operacao).

    py -3.11 -m unittest discover -s portal_cliente -p "test_devolucao_avisos.py"
"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

sys.path.append(str(_RAIZ / "painel_agentes"))   # demandas (no fim: nao deixa painel_agentes.py ganhar do pacote)

import enviar_stokki as es  # noqa: E402

ITENS = [{"sku": "FABMLT", "nome": "Fabenne Merlot", "movido": 4.0, "destino": "FABENNE-1"}]
CONFIG = {"email": {"email_atendimento": "atend@x.com", "email_responsavel": "resp@x.com"}}


def _conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE interno (cnpj_embarcador TEXT, apelido TEXT, nome_remetente TEXT, stkkc_id INTEGER)")
    c.execute("INSERT INTO interno VALUES ('1', 'FABENNE', 'Fabenne Vinhos Ltda', 777)")
    c.execute("INSERT INTO interno VALUES ('2', NULL, 'Sem Apelido Ltda', 888)")
    return c


class NomeEmbarcador(unittest.TestCase):
    def test_apelido_nome_e_fallbacks(self):
        c = _conn()
        self.assertEqual(es._nome_embarcador_stokki(c, 777), "FABENNE")
        self.assertEqual(es._nome_embarcador_stokki(c, "888"), "Sem Apelido Ltda")
        self.assertEqual(es._nome_embarcador_stokki(c, 999), "#stkkc-999")
        self.assertEqual(es._nome_embarcador_stokki(c, 0), "embarcador não identificado")
        self.assertEqual(es._nome_embarcador_stokki(c, None), "embarcador não identificado")

    def test_erro_de_banco_cai_no_id(self):
        self.assertEqual(es._nome_embarcador_stokki(sqlite3.connect(":memory:"), 5), "#stkkc-5")


class AvisoGalpao(unittest.TestCase):
    def _chamar(self, retorno):
        with mock.patch("notificar_whatsapp.avisar_devolucao_galpao", return_value=retorno) as a:
            return es._avisar_devolucao_galpao(_conn(), CONFIG, 43101, 777, ITENS), a

    def test_enviado_e_modo_teste_sao_ok(self):
        for ret in ("enviado", "modo_teste"):
            r, a = self._chamar(ret)
            self.assertTrue(r)
        self.assertEqual(a.call_args.args[:3], (43101, "FABENNE", ITENS))

    def test_desligado_loga_ps_e_endereco_sem_levantar(self):
        with self.assertLogs("portal_envios", level="WARNING") as lg:
            r, _ = self._chamar("desligado")
        self.assertTrue(r)
        self.assertIn("PS-43101", lg.output[0])
        self.assertIn("FABENNE-1", lg.output[0])

    def test_falhou_e_nao_enviado_levantam_pra_nao_marcar_avisado(self):
        for ret in ("falhou", "nao_enviado"):
            with self.assertLogs("portal_envios", level="WARNING") as lg:
                with self.assertRaises(RuntimeError):
                    self._chamar(ret)
            self.assertIn("FABENNE-1", lg.output[0])


class AvisoGalpaoNaoSaiu(unittest.TestCase):
    ITENS2 = [{"sku": "FABMLT", "nome": "Fabenne Merlot", "movido": 4.0, "destino": "FABENNE-1"},
              {"sku": "FABMO1", "nome": "Fabenne Moscato", "movido": 2.5, "destino": "FABENNE-2"}]

    def test_nao_enviado_avisa_operacao_com_tudo(self):
        with mock.patch("notificar_whatsapp.avisar_devolucao_galpao", return_value="nao_enviado"),                 mock.patch.object(es, "_avisar_devolucao_operacao") as op:
            with self.assertRaises(RuntimeError):
                es._avisar_devolucao_galpao(_conn(), CONFIG, 43101, 777, self.ITENS2)
        op.assert_called_once()
        motivo = op.call_args.args[3]
        self.assertTrue(motivo.startswith("aviso ao galpao nao saiu (nao_enviado): avisar a equipe para guardar"))
        for trecho in ("FABMLT", "FABENNE-1", "FABMO1", "FABENNE-2", "2,5"):
            self.assertIn(trecho, motivo)
        self.assertEqual(motivo.count(" | "), 2)

    def test_desligado_sem_grupo_avisa_operacao_sem_levantar(self):
        # sem grupo_cancelados_id so o log nao chega a ninguem: a operacao recebe a lista, sem reenvio
        with mock.patch("notificar_whatsapp.avisar_devolucao_galpao", return_value="desligado"), \
                mock.patch.object(es, "_avisar_devolucao_operacao") as op:
            with self.assertLogs("portal_envios", level="WARNING"):
                r = es._avisar_devolucao_galpao(_conn(), CONFIG, 43101, 777, self.ITENS2)
        self.assertTrue(r)
        op.assert_called_once()
        motivo = op.call_args.args[3]
        self.assertTrue(motivo.startswith("aviso ao galpao nao saiu (desligado): avisar a equipe para guardar"))
        for trecho in ("FABMLT", "FABENNE-1", "FABMO1", "FABENNE-2"):
            self.assertIn(trecho, motivo)

    def test_desligado_com_o_grupo_configurado_e_falha(self):
        # grupo no config mas WhatsApp desligado no geral (ou gateway sem configurar): ninguem avisou o galpao
        cfg = {**CONFIG, "whatsapp_notificacoes": {"grupo_cancelados_id": "123@g.us"}}
        with mock.patch("notificar_whatsapp.avisar_devolucao_galpao", return_value="desligado"), \
                mock.patch.object(es, "_avisar_devolucao_operacao") as op:
            with self.assertLogs("portal_envios", level="WARNING"):
                with self.assertRaises(RuntimeError):
                    es._avisar_devolucao_galpao(_conn(), cfg, 43101, 777, self.ITENS2)
        op.assert_called_once()
        motivo = op.call_args.args[3]
        self.assertTrue(motivo.startswith("aviso ao galpao nao saiu (falhou): avisar a equipe para guardar"))
        for trecho in ("FABMLT", "FABENNE-1", "FABMO1", "FABENNE-2"):
            self.assertIn(trecho, motivo)


class AvisoOperacao(unittest.TestCase):
    def test_email_e_whatsapp_com_escape(self):
        with mock.patch.object(es, "enviar_email") as em, \
                mock.patch("notificar_whatsapp.avisar_devolucao_pendente") as wa:
            es._avisar_devolucao_operacao(CONFIG, 43101, "FABENNE", "duvida <b>x</b> | FABMLT: movido 2 de 4")
        self.assertEqual(em.call_args.args[0], ["atend@x.com"])
        self.assertEqual(em.call_args.args[1], "[Stokki] Devolução de estoque precisa de conferência · PS-43101")
        html = em.call_args.args[2]
        self.assertIn("PS-43101", html)
        self.assertIn("FABENNE", html)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertNotIn("<b>x</b>", html)
        self.assertIn("<li>", html)
        self.assertIn("Virtual", html)
        wa.assert_called_once_with(43101, "FABENNE", "duvida <b>x</b> | FABMLT: movido 2 de 4", CONFIG)

    def test_sem_atendimento_usa_responsavel(self):
        with mock.patch.object(es, "enviar_email") as em, mock.patch("notificar_whatsapp.avisar_devolucao_pendente"):
            es._avisar_devolucao_operacao({"email": {"email_responsavel": "resp@x.com"}}, 1, "E", "m")
        self.assertEqual(em.call_args.args[0], ["resp@x.com"])

    def test_nunca_levanta_e_whatsapp_sai_mesmo_com_email_quebrado(self):
        with mock.patch.object(es, "enviar_email", side_effect=RuntimeError("smtp")), \
                mock.patch("notificar_whatsapp.avisar_devolucao_pendente") as wa:
            es._avisar_devolucao_operacao(CONFIG, 1, "E", "m")
        wa.assert_called_once()
        with mock.patch.object(es, "enviar_email"), \
                mock.patch("notificar_whatsapp.avisar_devolucao_pendente", side_effect=RuntimeError("x")):
            es._avisar_devolucao_operacao(CONFIG, 1, "E", "m")


class DemandaDevolucao(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._dir = tempfile.TemporaryDirectory()
        self.db = Path(self._dir.name) / "d.db"
        self.addCleanup(self._dir.cleanup)
        # o aviso no grupo gravaria no dados.db de verdade: aqui nao
        self._p = mock.patch("demandas._avisar_grupo")
        self._p.start()
        self.addCleanup(self._p.stop)

    def _demandas(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        try:
            return c.execute("SELECT d.titulo, d.descricao, d.origem, d.pedido_codigo, d.prioridade, q.nome AS equipe "
                             "FROM demandas d JOIN demandas_equipes q ON q.id = d.equipe_id").fetchall()
        finally:
            c.close()

    def test_cria_pro_estoque_com_pedido_e_enderecos(self):
        es._criar_demanda_devolucao(45266, "BURIN", ITENS, caminho=self.db)
        (d,) = self._demandas()
        self.assertEqual(d["equipe"], "Estoque")
        self.assertEqual(d["origem"], "devolucao_estoque")
        self.assertEqual(d["pedido_codigo"], "PS-45266")
        self.assertIn("PS-45266", d["titulo"])
        self.assertIn("FABMLT", d["descricao"])
        self.assertIn("FABENNE-1", d["descricao"])

    def test_mesmo_aviso_nao_duplica_e_item_novo_gera_outra(self):
        es._criar_demanda_devolucao(45266, "BURIN", ITENS, caminho=self.db)
        es._criar_demanda_devolucao(45266, "BURIN", ITENS, caminho=self.db)
        self.assertEqual(len(self._demandas()), 1)
        mais = ITENS + [{"sku": "FABMO1", "nome": "Moscato", "movido": 2.0, "destino": "FABENNE-2"}]
        es._criar_demanda_devolucao(45266, "BURIN", mais, caminho=self.db)
        self.assertEqual(len(self._demandas()), 2)

    def test_erro_nao_levanta(self):
        with mock.patch("demandas.conectar", side_effect=RuntimeError("banco travado")):
            with self.assertLogs("portal_envios", level="WARNING") as lg:
                es._criar_demanda_devolucao(45266, "BURIN", ITENS, caminho=self.db)
        self.assertIn("demanda pro Estoque não criada", lg.output[0])


if __name__ == "__main__":
    unittest.main()

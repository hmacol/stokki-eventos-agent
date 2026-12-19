# -*- coding: utf-8 -*-
"""Aviso da rodada Cross das 19h40 no WhatsApp do Hugo.  py -3.11 -m unittest test_notificar_whatsapp_cross"""
import unittest
from datetime import datetime
from unittest import mock

import notificar_whatsapp as nw

AGORA = datetime(2026, 11, 30, 19, 58)
CROSS = {"abertos": 22, "avancados": 22, "falhas": 0}


def _inc(em_rota=0, em_rascunho=0, ja=0, pendentes=(), erro=None):
    return {"selecionados": em_rota + em_rascunho + ja + len(pendentes),
            "em_rota": [f"#PS-{100 + i}" for i in range(em_rota)],
            "em_rascunho": [f"#PS-{200 + i}" for i in range(em_rascunho)],
            "ja_em_rota": [f"#PS-{300 + i}" for i in range(ja)],
            "pendentes": [{"codigo": c, "motivo": m} for c, m in pendentes], "erro": erro}


class TextoCrossIncremento(unittest.TestCase):
    def test_exemplo_do_desenho(self):
        inc = _inc(em_rota=4, em_rascunho=15, pendentes=[("#PS-45570", "sem rota com espaço"),
                                                         ("#PS-45581", "aguardando confirmação de agendamento"),
                                                         ("#PS-45588", "sem rota com espaço")])
        self.assertEqual(nw.texto_cross_incremento(CROSS, inc, AGORA).split("\n"), [
            "🚚 *Cross 19:58* · 30/11",
            "Stokki: 22 avançados, 0 falhas",
            "Rotas: 19 entraram (4 em rota enviada, 15 em rascunho)",
            "3 pendentes: 2 sem rota com espaço, 1 aguardando confirmação de agendamento",
            "PS-45570, PS-45581, PS-45588",
        ])

    def test_via_entrada_aparece_so_quando_maior_que_zero(self):
        inc = _inc(em_rota=1)
        t = nw.texto_cross_incremento({"abertos": 3, "avancados": 1, "falhas": 0, "via_entrada": 2}, inc, AGORA)
        self.assertIn("Stokki: 1 avançado, 0 falhas, 2 via Pedido de Entrada (não avançados)", t)
        t0 = nw.texto_cross_incremento({"abertos": 3, "avancados": 1, "falhas": 0, "via_entrada": 0}, inc, AGORA)
        self.assertIn("Stokki: 1 avançado, 0 falhas\n", t0)

    def test_singular_e_ja_em_rota(self):
        t = nw.texto_cross_incremento({"abertos": 2, "avancados": 1, "falhas": 1},
                                      _inc(em_rascunho=1, ja=3, pendentes=[("#PS-9", "dedicado")]), AGORA)
        self.assertIn("Stokki: 1 avançado, 1 falha", t)
        self.assertIn("Rotas: 1 entrou (0 em rota enviada, 1 em rascunho)", t)
        self.assertIn("3 já estavam em rota", t)
        self.assertIn("1 pendente: 1 dedicado", t)

    def test_nada_a_dizer_devolve_vazio(self):
        zero = {"abertos": 0, "avancados": 0, "falhas": 0}
        self.assertEqual(nw.texto_cross_incremento(zero, None, AGORA), "")
        self.assertEqual(nw.texto_cross_incremento(zero, _inc(ja=5), AGORA), "")

    def test_so_pendente_ja_e_motivo_pra_avisar(self):
        zero = {"abertos": 0, "avancados": 0, "falhas": 0}
        t = nw.texto_cross_incremento(zero, _inc(pendentes=[("#PS-9", "sem rota com espaço")]), AGORA)
        self.assertIn("1 pendente: 1 sem rota com espaço", t)

    def test_erro_da_stokki_e_incremento_que_nao_rodou(self):
        t = nw.texto_cross_incremento({"abertos": 0, "avancados": 0, "falhas": 0, "erro": "login recusado (403)"},
                                      None, AGORA)
        self.assertIn("⚠️ Stokki: login recusado (403)", t)
        self.assertIn("Incremento não rodou", t)

    def test_erro_do_incremento(self):
        t = nw.texto_cross_incremento(CROSS, _inc(pendentes=[("#PS-9", "incremento não concluído")],
                                                  erro="Nenhuma rota de hoje na VUUPT nem rascunho aberto"), AGORA)
        self.assertIn("⚠️ Incremento falhou: Nenhuma rota de hoje na VUUPT nem rascunho aberto", t)
        self.assertIn("1 pendente: 1 incremento não concluído", t)

    def test_muitos_pendentes_corta_os_codigos(self):
        pend = [(f"#PS-{i}", "sem rota com espaço") for i in range(1, 21)]
        ultima = nw.texto_cross_incremento(CROSS, _inc(pendentes=pend), AGORA).split("\n")[-1]
        self.assertEqual(ultima.count("PS-"), 15)
        self.assertTrue(ultima.endswith("e mais 5"))

    def test_modo_teste_marca_o_titulo(self):
        self.assertTrue(nw.texto_cross_incremento(CROSS, _inc(em_rota=1), AGORA, modo_teste=True)
                        .startswith("[Teste] 🚚 *Cross 19:58*"))


class AvisarCrossIncremento(unittest.TestCase):
    CONFIG = {"whatsapp_notificacoes": {"ativo": True, "grupo_id": "g@g.us", "grupo_resumo_email_id": "hugo@g.us"}}

    def test_vai_pro_grupo_so_do_hugo(self):
        with mock.patch.object(nw, "despachar", return_value="enviado") as d:
            self.assertEqual(nw.avisar_cross_incremento(CROSS, _inc(em_rota=1), self.CONFIG, agora=AGORA), "enviado")
        self.assertEqual(d.call_args.args[1:3], ("cross_incremento", "cross_incremento"))
        self.assertEqual(d.call_args.kwargs["grupo_id"], "hugo@g.us")
        self.assertFalse(d.call_args.kwargs["modo_teste"])

    def test_sem_o_grupo_fica_desligado(self):
        with mock.patch.object(nw, "despachar") as d:
            self.assertEqual(nw.avisar_cross_incremento(
                CROSS, _inc(em_rota=1), {"whatsapp_notificacoes": {"ativo": True, "grupo_id": "g@g.us"}}), "desligado")
        d.assert_not_called()

    def test_nada_a_dizer_nao_envia(self):
        with mock.patch.object(nw, "despachar") as d:
            self.assertEqual(nw.avisar_cross_incremento({"abertos": 0, "avancados": 0, "falhas": 0}, None,
                                                        self.CONFIG), "nao_relevante")
        d.assert_not_called()

    def test_modo_teste_e_repassado(self):
        with mock.patch.object(nw, "despachar", return_value="modo_teste") as d:
            nw.avisar_cross_incremento(CROSS, _inc(em_rota=1), self.CONFIG, modo_teste=True, agora=AGORA)
        self.assertTrue(d.call_args.kwargs["modo_teste"])
        self.assertTrue(d.call_args.args[3].startswith("[Teste] "))


if __name__ == "__main__":
    unittest.main()

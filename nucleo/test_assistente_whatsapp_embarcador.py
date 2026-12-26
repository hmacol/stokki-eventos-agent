# -*- coding: utf-8 -*-
"""
test_assistente_whatsapp_embarcador.py

Leitura da resposta do cliente no grupo do embarcador (Hugo, 25/12/2026). Mesma base
temporaria de test_espera_cliente_avisos; decidir e comunicar_decisao sao os de verdade,
interprete, avisar e envios sao duplos. Nenhuma rede.
    py -3.11 -m unittest nucleo.test_assistente_whatsapp_embarcador -v
"""
import hashlib
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

import notificar_whatsapp  # noqa: E402
from nucleo import assistente_whatsapp as aw, espera_cliente as ec, grupos_embarcadores as ge  # noqa: E402
from nucleo import interprete_whatsapp as iw, ouvidos_whatsapp as ov  # noqa: E402
from nucleo import test_espera_cliente_avisos as base  # noqa: E402

AGORA, GRUPO_EMB = base.AGORA, base.GRUPO_EMB
TELEFONE, EQUIPE = "5511999991234", "5511888880000"


class Base(base.Base):
    def setUp(self):
        super().setUp()
        self.config["assistente_whatsapp"] = {"numeros_equipe": [EQUIPE]}
        self.config["espera_cliente"]["forcar_destino_whatsapp"] = ""
        self.config["whatsapp_notificacoes"] = dict(base.GATEWAY)
        self.ficha = {"espera_id": None, "tipo": "DECISAO", "decisao": "AGUARDAR_15"}
        self.interpretados, self.avisos = [], []
        self._n = 0

    # duplos -------------------------------------------------------------------
    def _interprete(self, textos, esperas, config):
        self.assertFalse(self.conn.in_transaction)
        self.interpretados.append((textos, [e["id"] for e in esperas]))
        if isinstance(self.ficha, Exception):
            raise self.ficha
        return self.ficha

    def _avisar(self, assinatura, grupo_id, grupo_nome, texto, config):
        self.assertFalse(self.conn.in_transaction)
        self.avisos.append((assinatura, grupo_id, texto))
        return "enviado"

    # ajudantes ----------------------------------------------------------------
    def aberta(self, codigo="PS-100", motivo="nota", pergunta=""):
        e = ec.abrir(self.conn, self.chamado, self.parada(codigo), motivo, "MOTORISTA", AGORA, pergunta=pergunta)[0]
        return self.com_canal(e)

    def duas_abertas(self):
        ge.confirmar(self.conn, 22, GRUPO_EMB, "Grupo EMB A", "hugo")   # grupo economico
        return self.aberta("PS-100"), self.aberta("PS-200")

    def msg(self, texto="pode aguardar 15 min", de=TELEFONE, nome="Maria Cliente", tipo="texto", citada="",
            minutos=1):
        self._n += 1
        return {"wa_id": f"W{self._n}", "grupo_id": GRUPO_EMB, "autor": f"{de}@c.us", "de": de, "nome": nome,
                "texto": texto if tipo == "texto" else "", "tipo": tipo,
                "quando": AGORA + timedelta(minutes=minutos), "citada": citada}

    def grupo(self):
        grupos = ov.grupos_de_embarcadores(self.conn, self.config, AGORA + timedelta(minutes=2))
        return grupos[0] if grupos else {"grupo_id": GRUPO_EMB, "grupo_nome": "Grupo EMB A", "esperas": []}

    def tratar(self, *novas):
        return aw.tratar_embarcador(self.conn, self.grupo(), list(novas), self.config, AGORA + timedelta(minutes=2),
                                    interprete=self._interprete, avisar=self._avisar, envios=self.duplo.envios())

    def espera(self, e):
        return ec.detalhe(self.conn, e["id"])

    def registros(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM ouvidos_mensagens ORDER BY id")]

    def no_embarcador(self):
        return [c["texto"] for c in self.duplo.de("whatsapp") if c["grupo_id"] == GRUPO_EMB]


class TestDecisao(Base):
    def test_aguardar_15_decide_e_confirma_no_grupo(self):
        e = self.aberta()
        self.assertEqual(self.tratar(self.msg()), {"DECISAO": 1})
        f = self.espera(e)
        self.assertEqual((f["estado"], f["decisao"], f["decisao_via"], f["decisao_por"]),
                         ("AGUARDANDO_PRAZO", "AGUARDAR_15", "WHATSAPP", "Maria Cliente"))
        [confirmacao] = self.no_embarcador()
        self.assertTrue(confirmacao.startswith("Entendi: aguardar mais 15 min"), confirmacao)
        [r] = self.registros()
        self.assertEqual((r["tratamento"], r["texto"], r["espera_id"]), ("DECISAO", "pode aguardar 15 min", e["id"]))
        self.assertEqual(self.avisos, [])

    def test_retornar_vale_da_primeira_vez(self):
        e = self.aberta()
        self.ficha = dict(self.ficha, decisao="RETORNAR")
        self.tratar(self.msg("pode voltar com a mercadoria"))
        f = self.espera(e)
        self.assertEqual((f["estado"], f["decisao"]), ("DECIDIDA", "RETORNAR"))

    def test_duvida_respondida_vai_ao_motorista_e_encerra(self):
        e = self.aberta(motivo="duvida", pergunta="Pode deixar na portaria?")
        self.ficha = dict(self.ficha, tipo="TEXTO", decisao=None)
        self.assertEqual(self.tratar(self.msg("pode sim"), self.msg("na portaria")), {"RESPOSTA_DUVIDA": 2})
        f = self.espera(e)
        self.assertEqual((f["decisao"], f["decisao_texto"], f["encerrada_motivo"]),
                         ("RESPOSTA", "pode sim\nna portaria", "RESPONDIDA"))
        self.assertIn("pode sim", self.msgs_assistente()[-1]["texto"])
        self.assertEqual([t for t, _ in self.interpretados], [["pode sim", "na portaria"]])

    def test_texto_livre_em_motivo_de_espera_vira_outra_e_vai_para_logistica(self):
        e = self.aberta()
        self.ficha = dict(self.ficha, tipo="TEXTO", decisao=None)
        self.assertEqual(self.tratar(self.msg("fala com o João da recepção")), {"OUTRA": 1})
        f = self.espera(e)
        self.assertEqual((f["decisao"], f["decisao_texto"]), ("OUTRA", "fala com o João da recepção"))
        [log] = self.duplo.de("logistica")
        self.assertIn("fala com o João da recepção", log["texto"])

    def test_dois_abertos_resposta_ambigua_vai_para_logistica(self):
        a, b = self.duas_abertas()
        self.assertEqual(self.tratar(self.msg()), {"AMBIGUA": 1})
        self.assertEqual([self.espera(a)["estado"], self.espera(b)["estado"]], ["ABERTA", "ABERTA"])
        logs = self.duplo.de("logistica")
        self.assertEqual([c["espera_id"] for c in logs], [a["id"], b["id"]])
        self.assertTrue(all("pode aguardar 15 min" in c["texto"] for c in logs))
        [r] = self.registros()
        self.assertEqual((r["texto"], r["espera_id"]), ("pode aguardar 15 min", a["id"]))

    def test_um_aberto_sem_espera_id_decide_o_unico(self):
        a, b = self.duas_abertas()
        ec.encerrar(self.conn, a["id"], "BAIXA", AGORA)
        self.assertEqual(self.tratar(self.msg()), {"DECISAO": 1})
        self.assertEqual(self.espera(b)["decisao"], "AGUARDAR_15")

    def test_um_aberto_e_outro_vivo_sem_espera_id_e_ambigua(self):
        self.ficha = dict(self.ficha, decisao="RETORNAR")
        for decisao, estado in (("AGUARDAR_15", "AGUARDANDO_PRAZO"), ("RETORNAR", "DECIDIDA")):
            with self.subTest(estado):
                self.duplo.chamadas.clear()
                a, b = self.duas_abertas()
                ec.decidir(self.conn, a["id"], decisao, "x", "PAINEL", agora=AGORA)
                self.assertEqual(self.tratar(self.msg("pode voltar")), {"AMBIGUA": 1})
                self.assertEqual([self.espera(a)["estado"], self.espera(b)["estado"]], [estado, "ABERTA"])
                self.assertEqual([c["espera_id"] for c in self.duplo.de("logistica")], [b["id"]])
                for e in (a, b):
                    ec.encerrar(self.conn, e["id"], "BAIXA", AGORA)

    def test_citacao_com_o_codigo_escolhe_a_espera(self):
        a, b = self.duas_abertas()
        for espera_id in (None, b["id"]):
            self.ficha = dict(self.ficha, espera_id=espera_id)
            self.tratar(self.msg(citada="🚚 *Motorista aguardando no destinatário*\nPedido PS-200"))
        self.assertEqual([self.espera(a)["estado"], self.espera(b)["estado"]], ["ABERTA", "AGUARDANDO_PRAZO"])

    def test_citacao_e_interprete_divergem_vai_para_logistica(self):
        a, b = self.duas_abertas()
        self.ficha = dict(self.ficha, espera_id=a["id"])
        self.assertEqual(self.tratar(self.msg(citada="Pedido PS-200")), {"AMBIGUA": 1})
        self.assertEqual([self.espera(a)["estado"], self.espera(b)["estado"]], ["ABERTA", "ABERTA"])
        self.assertEqual([c["espera_id"] for c in self.duplo.de("logistica")], [a["id"], b["id"]])

    def test_citacoes_de_esperas_diferentes_no_mesmo_lote_vai_para_logistica(self):
        a, b = self.duas_abertas()
        lote = (self.msg("esse pode voltar", citada="Pedido PS-200"), self.msg("e esse espera", citada="Pedido PS-100"))
        self.assertEqual(self.tratar(*lote), {"AMBIGUA": 2})
        self.assertEqual([self.espera(a)["estado"], self.espera(b)["estado"]], ["ABERTA", "ABERTA"])
        self.assertEqual(len(self.duplo.de("logistica")), 2)

    def test_citacao_de_codigo_que_e_prefixo_de_outro(self):
        esperas = [{"id": 1, "codigos": "PS-20"}, {"id": 2, "codigos": "PS-200"}]
        for citada, ids in (("Pedido PS-200", [2]), ("Pedido PS-20 · NF 1", [1]), ("Pedido PS-2000", [])):
            self.assertEqual([e["id"] for e in aw._esperas_citadas([{"citada": citada}], esperas)], ids, citada)

    def test_resposta_da_duvida_e_cortada_em_500(self):
        e = self.aberta(motivo="duvida", pergunta="Pode deixar na portaria?")
        self.assertEqual(self.tratar(self.msg("a" * 600)), {"RESPOSTA_DUVIDA": 1})
        self.assertEqual(self.espera(e)["decisao_texto"], "a" * 500)


class TestAnterior(Base):
    def test_mensagem_anterior_ao_acionamento_nao_decide(self):
        e = self.aberta()
        self.ficha = dict(self.ficha, decisao="RETORNAR")
        self.assertEqual(self.tratar(self.msg("pode voltar", minutos=-5)), {"ANTERIOR_AO_ACIONAMENTO": 1})
        self.assertEqual((self.interpretados, self.espera(e)["estado"]), ([], "ABERTA"))
        [r] = self.registros()
        self.assertEqual((r["texto"], r["espera_id"]), (None, None))
        self.assertEqual((self.duplo.chamadas, self.avisos), ([], []))

    def test_lote_com_mensagem_antes_e_depois_so_a_de_depois_vai_ao_interprete(self):
        e = self.aberta()
        lote = (self.msg("pode voltar", minutos=-5), self.msg(minutos=0))
        self.assertEqual(self.tratar(*lote), {"ANTERIOR_AO_ACIONAMENTO": 1, "DECISAO": 1})
        self.assertEqual([t for t, _ in self.interpretados], [["pode aguardar 15 min"]])
        self.assertEqual(self.espera(e)["estado"], "AGUARDANDO_PRAZO")

    def test_resposta_escrita_antes_da_reabertura_e_lida_depois_ainda_vale(self):
        e = self.aberta()
        ec.decidir(self.conn, e["id"], "AGUARDAR_15", "x", "WHATSAPP", agora=AGORA)
        ec.reabrir(self.conn, e["id"], AGORA + timedelta(minutes=15))
        self.ficha = dict(self.ficha, decisao="RETORNAR")
        self.assertEqual(self.tratar(self.msg("pode voltar", minutos=14)), {"DECISAO": 1})
        self.assertEqual(self.espera(e)["decisao"], "RETORNAR")

    def test_espera_mais_nova_que_a_mensagem_e_ambigua(self):
        ge.confirmar(self.conn, 22, GRUPO_EMB, "Grupo EMB A", "hugo")
        a = self.aberta("PS-100")
        b = self.com_canal(ec.abrir(self.conn, self.chamado, self.parada("PS-200"), "nota", "MOTORISTA",
                                    AGORA + timedelta(minutes=2))[0])
        self.ficha = dict(self.ficha, espera_id=b["id"])
        self.assertEqual(self.tratar(self.msg(minutos=1)), {"AMBIGUA": 1})
        self.assertEqual([self.espera(a)["estado"], self.espera(b)["estado"]], ["ABERTA", "ABERTA"])
        self.assertEqual(len(self.duplo.de("logistica")), 2)

    def test_nao_e_resposta_nao_guarda_texto(self):
        e = self.aberta()
        self.ficha = {"espera_id": None, "tipo": "NAO_E_RESPOSTA", "decisao": None}
        self.assertEqual(self.tratar(self.msg("bom dia")), {"NAO_E_RESPOSTA": 1})
        self.assertEqual(self.espera(e)["estado"], "ABERTA")
        [r] = self.registros()
        self.assertEqual((r["texto"], r["espera_id"]), (None, None))
        self.assertEqual((self.duplo.chamadas, self.avisos), ([], []))


class TestDepois(Base):
    def test_depois_da_decisao_vai_para_logistica_e_nao_muda_a_decisao(self):
        e = self.aberta()
        ec.decidir(self.conn, e["id"], "RETORNAR", "x", "PAINEL", agora=AGORA)
        primeira = self.msg("esperem, vão receber")
        self.assertEqual(self.tratar(primeira), {"APOS_DECISAO": 1})
        self.assertEqual(self.espera(e)["decisao"], "RETORNAR")
        [log] = self.duplo.de("logistica")
        self.assertIn("Embarcador escreveu depois da decisão", log["texto"])
        self.assertIn("esperem, vão receber", log["texto"])
        aviso = (f"apos:{e['id']}", GRUPO_EMB, aw.TEXTO_PASSEI_LOGISTICA_CLIENTE)
        self.assertEqual(self.avisos, [aviso])
        [r] = self.registros()
        self.assertEqual((r["texto"], r["espera_id"]), ("esperem, vão receber", e["id"]))
        self.tratar(self.msg("alô?"))   # a segunda nao pode cair na janela de repeticao da logistica
        self.assertEqual(self.avisos, [aviso] * 2)   # mesma assinatura: o despachar nao repete ao cliente
        etapas = [c["etapa"] for c in self.duplo.de("logistica")]
        self.assertEqual(etapas, [f"LOGISTICA_APOS_DECISAO_{hashlib.sha1(w).hexdigest()[:10]}" for w in (b"W1", b"W2")])

    def test_sem_espera_aberta_usa_a_mais_recente(self):
        a, b = self.duas_abertas()
        ec.encerrar(self.conn, b["id"], "BAIXA", AGORA)
        ec.decidir(self.conn, a["id"], "RETORNAR", "x", "PAINEL", agora=AGORA + timedelta(minutes=1))
        self.assertEqual(self.tratar(self.msg()), {"APOS_DECISAO": 1})
        self.assertEqual([c["espera_id"] for c in self.duplo.de("logistica")], [a["id"]])

    def test_falha_ao_comunicar_a_decisao_vai_para_logistica(self):
        e = self.aberta()
        with mock.patch.object(aw.av, "comunicar_decisao", side_effect=RuntimeError("segredo")), \
                self.assertLogs("nucleo.assistente_whatsapp", "INFO") as logs:
            m = self.msg()
            self.assertEqual(self.tratar(m), {"DECISAO": 1})
        self.assertNotIn("segredo", "\n".join(logs.output))
        self.assertNotIn("aguardar", "\n".join(logs.output))
        self.assertEqual(self.espera(e)["decisao"], "AGUARDAR_15")
        [r] = self.registros()
        self.assertEqual((r["tratamento"], r["motivo"], r["espera_id"]),
                         ("DECISAO", "decidiu, mas a comunicação falhou", e["id"]))
        [log] = self.duplo.de("logistica")
        self.assertIn("Decisão do embarcador registrada, mas o aviso falhou", log["texto"])
        self.assertIn("pode aguardar 15 min", log["texto"])
        self.assertEqual(self.tratar(m), {})
        self.assertEqual(self.avisos, [])

    def test_depois_de_seguir_responde_que_o_motorista_seguiu(self):
        e = self.aberta()
        ec.encerrar(self.conn, e["id"], "SEGUIU_SEM_RESPOSTA", AGORA)
        self.assertEqual(self.tratar(self.msg()), {"APOS_DECISAO": 1})
        self.assertEqual([t for _, _, t in self.avisos],
                         [f"O motorista seguiu a rota às {AGORA:%H:%M}. A logística combina a nova entrega."])
        self.assertEqual(len(self.duplo.de("logistica")), 1)

    def test_decidida_na_corrida_vai_para_logistica(self):
        e = self.aberta()

        def interprete(textos, esperas, config):
            ec.decidir(self.conn, e["id"], "RETORNAR", "x", "LINK", agora=AGORA)
            return self.ficha

        self._interprete = interprete
        self.assertEqual(self.tratar(self.msg()), {"APOS_DECISAO": 1})
        self.assertEqual(self.espera(e)["decisao"], "RETORNAR")
        self.assertEqual(len(self.avisos), 1)

    def test_falha_da_ia_vai_para_logistica(self):
        e = self.aberta()
        self.ficha = iw.ErroInterprete("falha ao interpretar (Timeout)")
        with self.assertLogs("nucleo.assistente_whatsapp", "INFO") as logs:
            self.assertEqual(self.tratar(self.msg("segredo do cliente")), {"FALHA_IA": 1})
        self.assertNotIn("segredo", "\n".join(logs.output))
        self.assertNotIn(TELEFONE, "\n".join(logs.output))
        self.assertEqual(self.espera(e)["estado"], "ABERTA")
        [log] = self.duplo.de("logistica")
        self.assertIn("Mensagem do embarcador não interpretada", log["texto"])
        self.assertIn("segredo do cliente", log["texto"])


class TestQuemEscreveu(Base):
    def test_mensagem_da_equipe_nao_decide(self):
        e = self.aberta()
        self.assertEqual(self.tratar(self.msg(de=EQUIPE)), {"EQUIPE": 1})
        self.assertEqual(self.espera(e)["estado"], "ABERTA")
        self.assertEqual((self.interpretados, self.registros()[0]["texto"]), ([], None))

    def test_mensagem_ja_tratada_e_pulada(self):
        self.aberta()
        m = self.msg()
        self.tratar(m)
        self.assertEqual(self.tratar(m), {})
        self.assertEqual((len(self.interpretados), len(self.registros())), (1, 1))

    def test_remetente_desconhecido_nao_decide_e_vai_para_logistica(self):
        a, b = self.duas_abertas()
        self.assertEqual(self.tratar(self.msg(de="")), {"REMETENTE_DESCONHECIDO": 1})
        self.assertEqual((self.interpretados, self.espera(a)["estado"]), ([], "ABERTA"))
        [log] = self.duplo.de("logistica")
        self.assertEqual(log["espera_id"], a["id"])
        self.assertIn("remetente não identificado", log["texto"])
        self.assertIn("pode aguardar 15 min", log["texto"])
        [r] = self.registros()
        self.assertEqual((r["texto"], r["espera_id"]), ("pode aguardar 15 min", a["id"]))

    def test_remetente_desconhecido_sem_espera_aberta_so_registra(self):
        e = self.aberta()
        ec.decidir(self.conn, e["id"], "RETORNAR", "x", "PAINEL", agora=AGORA)
        self.assertEqual(self.tratar(self.msg(de="")), {"REMETENTE_DESCONHECIDO": 1})
        self.assertEqual((self.registros()[0]["texto"], self.duplo.chamadas, self.avisos), (None, [], []))

    def test_sem_nome_vai_o_final_do_telefone(self):
        for nome in ("", "+55 11 99999-1234"):
            self.assertEqual(aw._por({"nome": nome, "de": TELEFONE}), "contato final 1234")
        e = self.aberta()
        self.tratar(self.msg(nome=""))
        self.assertEqual(self.espera(e)["decisao_por"], "contato final 1234")

    def test_audio_ou_imagem_com_espera_aberta_pede_texto_uma_vez(self):
        e = self.aberta()
        self.assertEqual(self.tratar(self.msg(tipo="outro"), self.msg(tipo="audio")), {"NAO_TEXTO": 2})
        self.tratar(self.msg(tipo="audio"))
        self.assertEqual(self.espera(e)["estado"], "ABERTA")
        self.assertEqual((self.interpretados, self.duplo.chamadas), ([], []))
        self.assertEqual(self.avisos, [(f"naotexto:{e['id']}", GRUPO_EMB, "Não consigo ouvir áudio nem abrir imagem "
                                                                          "por aqui. Pode responder por texto?")])

    def test_pedido_de_texto_que_nao_saiu_tenta_de_novo(self):
        self.aberta()
        enviar, self._avisar = self._avisar, lambda *a: enviar(*a) and "falhou"
        self.tratar(self.msg(tipo="audio"))
        self._avisar = enviar
        self.tratar(self.msg(tipo="audio"))
        self.assertEqual(len(self.avisos), 2)

    def test_audio_que_nao_pede_resposta(self):
        e = self.aberta()
        self.tratar(self.msg(tipo="audio", de=EQUIPE))
        self.tratar(self.msg(tipo="audio", minutos=-5))   # antes do acionamento
        ec.decidir(self.conn, e["id"], "RETORNAR", "x", "PAINEL", agora=AGORA)
        self.tratar(self.msg(tipo="audio"))               # sem espera aberta
        self.assertEqual(self.avisos, [])

    def test_resposta_grande_demais_vai_para_logistica(self):
        e = self.aberta()
        self.ficha = dict(self.ficha, tipo="TEXTO", decisao=None)
        self.assertEqual(self.tratar(self.msg("a" * 501)), {"PARA_LOGISTICA": 1})
        self.assertEqual(self.espera(e)["estado"], "ABERTA")
        self.assertEqual(len(self.duplo.de("logistica")), 1)
        self.assertEqual(self.registros()[0]["espera_id"], e["id"])

    def test_grupo_sem_espera_so_registra(self):
        self.assertEqual(self.tratar(self.msg()), {"SEM_ESPERA": 1})
        self.assertEqual((self.interpretados, self.duplo.chamadas, self.registros()[0]["texto"]), ([], [], None))


class TestAssinatura(Base):
    def test_mensagens_ao_embarcador_saem_assinadas(self):
        self.config["espera_cliente"]["ativo"] = self.config["assistente_whatsapp"]["ativo"] = True
        self._avisar = notificar_whatsapp.avisar_assistente
        with mock.patch.object(notificar_whatsapp, "despachar", return_value="enviado") as d:
            e = self.aberta()
            self.tratar(self.msg(tipo="audio"))
            ec.decidir(self.conn, e["id"], "RETORNAR", "x", "PAINEL", agora=AGORA)
            self.tratar(self.msg("esperem"))
            ec.encerrar(self.conn, e["id"], "BAIXA", AGORA - timedelta(hours=1))
            f = self.aberta()
            ec.encerrar(self.conn, f["id"], "SEGUIU_SEM_RESPOSTA", AGORA)
            self.tratar(self.msg("alô"))
        fim = "\n\n_Assistente Fresh Log_"
        self.assertEqual([c.args[3] for c in d.call_args_list],
                         [aw.TEXTO_NAO_TEXTO_CLIENTE + fim, aw.TEXTO_PASSEI_LOGISTICA_CLIENTE + fim,
                          aw.texto_ja_seguiu(self.espera(f)) + fim])


class TestTextos(unittest.TestCase):
    def test_textos_ao_embarcador_sem_termos_proibidos(self):
        for texto in (aw.TEXTO_PASSEI_LOGISTICA_CLIENTE, aw.TEXTO_NAO_TEXTO_CLIENTE,
                      aw.texto_ja_seguiu({"encerrada_em": "2026-12-25 10:00:00"})):
            self.assertNotIn("cobrança", texto.lower())
            self.assertNotIn("reentrega", texto.lower())


if __name__ == "__main__":
    unittest.main()

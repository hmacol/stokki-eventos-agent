# -*- coding: utf-8 -*-
"""
test_ferramentas_acao.py

Ferramentas de acao do agente do assistente de WhatsApp: o que sai, o que e recusado e o que fica gravado no
caso (relogio, lembretes, eventos). Envio falso que guarda as chamadas; nenhuma rede, nenhum config de verdade,
telefones inventados. O banco e o de test_ferramentas_consulta.
    py -3.11 -m unittest nucleo.test_ferramentas_acao -v
"""
import inspect
import unittest
from dataclasses import replace
from datetime import timedelta
from unittest import mock

from nucleo import casos_whatsapp as casos, espera_cliente as ec, ferramentas_assistente as fer
from nucleo import grupos_embarcadores, tempos_assistente as tempos
from nucleo import test_ferramentas_consulta as consulta   # o modulo, para nao rodar os testes dele de novo
from regras import complexidade_entrega as ce

import demandas   # painel_agentes/, no caminho por ferramentas_assistente

T0 = consulta.AGORA
MOTORISTA, EMBARCADOR, TRATATIVAS = "MOT@g.us", "EMB@g.us", "TRAT@g.us"
LOGISTICA, ATENDIMENTO = "5511900000001", "5511900000002"


class Base(consulta.Base):
    def setUp(self):
        super().setUp()
        self.enviados = []
        self.config["assistente_whatsapp"] = {"tratativas": {
            "grupo_id": TRATATIVAS, "logistica": LOGISTICA, "atendimento": ATENDIMENTO}}
        p = mock.patch.object(demandas, "DB_PATH", self.pasta / "t.db")
        p.start()
        self.addCleanup(p.stop)
        demandas.conectar().close()
        grupos_embarcadores.garantir_tabela(self.conn)
        self.conn.executemany("INSERT INTO embarcadores_grupos_whatsapp (sender_id, grupo_id) VALUES (?, ?)",
                              [(5, EMBARCADOR), (8, "EMB8@g.us")])
        self.conn.commit()

    def _enviar(self, falha):
        def enviar(grupo, texto, mencoes):
            self.assertFalse(self.conn.in_transaction, "envio com transacao aberta")
            if falha:
                return False, None
            self.enviados.append((grupo, texto, mencoes))
            return True, f"WA{len(self.enviados)}"
        return enviar

    def _contexto(self, papel, envio_real, envio_falha, caso, **grupo):
        caso_id = casos.abrir(self.conn, assunto="local fechado", agora=T0, **caso)
        return fer.Contexto(
            conn=self.conn, config=self.config, caso=casos.obter(self.conn, caso_id),
            grupo={"grupo_id": caso["grupo_id"], "grupo_nome": "G", "papel": papel, "agent_ids": [],
                   "telefones": set(), "motorista": None, "sender_ids": [], **grupo},
            agora=T0, envio_real=envio_real, enviar=self._enviar(envio_falha))

    def ctx(self, envio_real=True, envio_falha=False, nivel=None, **caso):
        """Parada PS-100, com outras duas em aberto na rota."""
        if nivel:
            self.ler_niveis.side_effect = lambda _: ce.PorDocumento({consulta.CNPJ_NA_PLANILHA: nivel})
        parada = self.conn.execute("SELECT id FROM nucleo_paradas WHERE codigo = 'PS-100'").fetchone()["id"]
        return self._contexto("MOTORISTA", envio_real, envio_falha, {
            "tipo": "PARADA", "grupo_id": MOTORISTA, "grupo_embarcador_id": EMBARCADOR, "codigo": "PS-100",
            "rota_id": self.rota_hoje, "parada_id": parada, **caso}, agent_ids=[consulta.AGENT])

    def ctx_embarcador(self, envio_real=True):
        return self._contexto("EMBARCADOR", envio_real, False, {
            "tipo": "EMBARCADOR", "grupo_id": EMBARCADOR, "grupo_embarcador_id": EMBARCADOR, "codigo": "PS-100"},
            sender_ids=[5])

    def ctx_com_aviso(self, minutos_atras, cobrancas=0, relogio="PADRAO", ultima_cobranca=None, **campos):
        ctx = self.ctx()
        casos.atualizar(self.conn, ctx.caso["id"], relogio=relogio, situacao="AGUARDANDO_EMBARCADOR",
                        primeiro_aviso_em=T0 - timedelta(minutes=minutos_atras), cobrancas=cobrancas,
                        ultima_cobranca_em=ultima_cobranca, **campos)
        return self.recarregar(ctx)

    def ctx_que_explode(self):
        ctx = self.ctx()
        del ctx.grupo["agent_ids"]
        return ctx

    def recarregar(self, ctx):
        return replace(ctx, caso=self.caso(ctx))

    def caso(self, ctx):
        return casos.obter(self.conn, ctx.caso["id"])

    def eventos(self, ctx, tipo=None):
        return [e for e in casos.eventos(self.conn, ctx.caso["id"]) if tipo in (None, e["tipo"])]

    def vencidos(self, minutos):
        return casos.lembretes_vencidos(self.conn, T0 + timedelta(minutes=minutos))


class TestEnvio(Base):
    def test_sombra_nao_envia_e_registra_simulado(self):
        ctx = self.ctx(envio_real=False)
        self.assertNotIn("recusado", fer.enviar_ao_motorista(ctx, "Vou verificar."))
        self.assertEqual(self.enviados, [])
        self.assertTrue(casos.eventos(self.conn, ctx.caso["id"])[-1]["dados"]["simulado"])

    def test_mensagem_leva_a_assinatura(self):
        fer.enviar_ao_motorista(self.ctx(envio_real=True), "Vou verificar.")
        self.assertTrue(self.enviados[0][1].endswith("_Assistente Fresh Log_"))

    def test_envio_real_guarda_o_id_da_mensagem_e_o_papel(self):
        ctx = self.ctx()
        fer.enviar_ao_motorista(ctx, "Vou verificar.")
        self.assertEqual(self.enviados, [(MOTORISTA, "Vou verificar." + ec.ASSINATURA, None)])
        evento, = self.eventos(ctx)
        self.assertEqual((evento["tipo"], evento["papel"], evento["wa_id"], evento["texto"]),
                         ("ACAO", "ASSISTENTE", "WA1", "Vou verificar."))
        self.assertEqual(evento["dados"], {"ferramenta": "enviar_ao_motorista", "simulado": False})
        self.assertEqual(casos.casos_do_envio(self.conn, "WA1"), {ctx.caso["id"]})

    def test_mensagem_ao_motorista_nao_sai_no_grupo_do_embarcador(self):
        ctx = self.ctx_embarcador()
        self.assertIn("recusado", fer.enviar_ao_motorista(ctx, "A taxa sai depois."))
        self.assertIn("recusado", fer.dar_ordem_final(ctx, "AGUARDAR", "REGRA", "", 3, 5, "Aguarde."))
        self.assertEqual(self.enviados, [])


class TestEmbarcador(Base):
    def test_cobranca_ao_embarcador_e_barrada_com_a_palavra(self):
        ctx = self.ctx(envio_real=True)
        r = fer.enviar_ao_embarcador(ctx, "Haverá taxa de reentrega.", "OUTRA")
        self.assertIn("taxa", r["recusado"]); self.assertEqual(self.enviados, [])
        self.assertEqual([e["texto"] for e in self.eventos(ctx)], [r["recusado"]])
        self.assertEqual(self.eventos(ctx)[0]["tipo"], "RECUSA")

    def test_sem_grupo_do_embarcador_e_recusado(self):
        r = fer.enviar_ao_embarcador(self.ctx(grupo_embarcador_id=None), "Ninguém atende.", "OUTRA")
        self.assertEqual(r, {"recusado": "embarcador sem grupo: o motorista aguarda e a equipe decide; "
                                         "pergunte no Tratativas"})

    def test_caso_interno_a_noite_nao_puxa_assunto_com_o_embarcador(self):
        ctx = replace(self.ctx(tipo="INTERNO"), agora=T0.replace(hour=20))
        self.assertIn("recusado", fer.enviar_ao_embarcador(ctx, "Bom dia.", "OUTRA"))
        self.assertEqual(self.enviados, [])

    def test_primeiro_aviso_inicia_o_relogio_e_agenda_a_cobranca_dos_7(self):
        ctx = self.ctx(envio_real=True)
        fer.enviar_ao_embarcador(ctx, "O motorista está no local e ninguém atende.", "OUTRA")
        caso = casos.obter(self.conn, ctx.caso["id"])
        self.assertEqual((caso["relogio"], caso["situacao"]), ("PADRAO", "AGUARDANDO_EMBARCADOR"))
        self.assertEqual(casos.lembretes_vencidos(self.conn, T0 + timedelta(minutes=7))[0]["caso_id"], caso["id"])
        self.assertEqual(self.vencidos(6), [])

    def test_so_caso_de_parada_tem_relogio(self):
        for ctx in (self.ctx_embarcador(), self.ctx(tipo="INTERNO")):
            with self.subTest(ctx.caso["tipo"]):
                for pendente in (0, 1):
                    casos.atualizar(self.conn, ctx.caso["id"], pendente_informar_embarcador=pendente)
                    fer.enviar_ao_embarcador(self.recarregar(ctx), "O PS-100 foi entregue às 10h.", "OUTRA")
                    caso = self.caso(ctx)
                    self.assertEqual((caso["relogio"], caso["primeiro_aviso_em"], caso["situacao"],
                                      caso["pendente_informar_embarcador"]), (None, None, "ABERTO", 0))
        self.assertEqual([g for g, _, _ in self.enviados], [EMBARCADOR] * 4)
        self.assertEqual(self.vencidos(600), [])

    def test_em_sombra_o_relogio_anda_igual(self):
        ctx = self.ctx(envio_real=False)
        fer.enviar_ao_embarcador(ctx, "Ninguém atende.", "OUTRA")
        self.assertEqual(self.caso(ctx)["primeiro_aviso_em"], ec._txt(T0))
        self.assertEqual((len(self.vencidos(7)), self.enviados), (1, []))

    def test_envio_que_falhou_nao_inicia_o_relogio(self):
        ctx = self.ctx(envio_real=True, envio_falha=True)
        self.assertEqual(fer.enviar_ao_embarcador(ctx, "x" * 20, "OUTRA"), {"recusado": "o envio falhou"})
        self.assertIsNone(casos.obter(self.conn, ctx.caso["id"])["primeiro_aviso_em"])
        self.assertEqual((self.caso(ctx)["situacao"], self.vencidos(60)), ("ABERTO", []))

    def test_fila_de_nivel_3_usa_o_relogio_de_30_minutos(self):
        ctx = self.ctx(envio_real=True, nivel=3)
        fer.enviar_ao_embarcador(ctx, "Motorista na fila de descarga.", "FILA_DESCARGA")
        self.assertEqual(casos.obter(self.conn, ctx.caso["id"])["relogio"], "FILA_N3")
        self.assertEqual(casos.lembretes_vencidos(self.conn, T0 + timedelta(minutes=29)), [])
        self.assertEqual(len(casos.lembretes_vencidos(self.conn, T0 + timedelta(minutes=30))), 1)

    def test_fila_com_servico_agrupado_usa_o_nivel_do_primeiro_pedido(self):
        ctx = self.ctx(nivel=4, codigo="PS-100, PS-101")
        fer.enviar_ao_embarcador(ctx, "Motorista na fila.", "FILA_DESCARGA")
        self.assertEqual(self.caso(ctx)["relogio"], "FILA_N4")

    def test_pedido_de_outro_embarcador_ou_inexistente_nao_e_citado(self):
        ctx = self.ctx()
        for texto, codigo in (("O PS-999 também está parado.", "PS-999"), ("Pedido #ps-999", "PS-999"),
                              ("PS-100 e PS 999", "PS-999"), ("PS\u2011999", "PS-999"), ("PS-*999*", "PS-999"),
                              ("PS999.", "PS-999"), ("PS-100-R7", "PS-100-R7"), ("PE-12345", "PE-12345")):
            with self.subTest(texto):
                self.assertEqual(fer.enviar_ao_embarcador(ctx, texto, "OUTRA"),
                                 {"recusado": f"o pedido {codigo} nao e deste embarcador"})
        self.assertEqual((self.enviados, self.caso(ctx)["primeiro_aviso_em"]), ([], None))

    def test_pedidos_do_mesmo_embarcador_e_o_do_caso_sao_citados(self):
        for ctx, texto in ((self.ctx(), "O #PS-100 e o ps-200, do Recife - PE, 50030-000, às 10h."),
                           (self.ctx(parada_id=None, codigo="PS-777"), "O PS-777 está parado."),
                           (self.ctx(parada_id=None, codigo="PS-777, PS-778"), "O PS-778 está parado.")):
            with self.subTest(texto):
                self.assertNotIn("recusado", fer.enviar_ao_embarcador(ctx, texto, "OUTRA"))

    def test_servico_agrupado_nao_libera_o_pedido_de_outro_embarcador(self):
        ctx = self.ctx(parada_id=None, codigo="PS-100, PS-999")
        self.assertIn("PS-999", fer.enviar_ao_embarcador(ctx, "O PS-999 está parado.", "OUTRA")["recusado"])

    def test_informe_com_o_relogio_rodando_nao_conta_como_cobranca(self):
        ctx = replace(self.ctx_com_aviso(minutos_atras=7, pendente_informar_embarcador=1),
                      gatilho=fer.GATILHO_COBRANCA)
        fer.enviar_ao_embarcador(ctx, "Entregue na portaria para o José.", "OUTRA", espera_resposta=False)
        caso = self.caso(ctx)
        self.assertEqual((caso["cobrancas"], caso["ultima_cobranca_em"], caso["pendente_informar_embarcador"]),
                         (0, None, 0))
        self.assertNotIn("cobranca_agendada", self.eventos(ctx)[-1]["dados"])
        self.assertEqual(self.vencidos(600), [])

    def test_fila_sem_nivel_confirmado_ou_sem_pedido_e_provisoria(self):
        for caso in ({"codigo": "PS-CNPJ-FORA-DA-PLANILHA"}, {"codigo": None}, {"codigo": "PS-999"}):
            with self.subTest(caso):
                ctx = self.ctx(parada_id=None, **caso)
                fer.enviar_ao_embarcador(ctx, "Motorista na fila.", "FILA_DESCARGA")
                self.assertEqual(self.caso(ctx)["relogio"], "FILA_PROVISORIO")

    def test_ultima_parada_em_aberto_usa_o_relogio_dela(self):
        self.baixar("PS-200")
        self.baixar("PS-CNPJ-FORA-DA-PLANILHA")
        ctx = self.ctx()
        fer.enviar_ao_embarcador(ctx, "Ninguém atende.", "OUTRA")
        self.assertEqual(self.caso(ctx)["relogio"], "ULTIMA_PARADA")

    def test_cobranca_conta_uma_vez_por_rodada_e_agenda_a_seguinte(self):
        ctx = replace(self.ctx_com_aviso(minutos_atras=7), gatilho=fer.GATILHO_COBRANCA + "; x")
        fer.executar(ctx, "enviar_ao_embarcador", {"texto": "Alguma posição?", "situacao": "OUTRA"})
        fer.executar(ctx, "enviar_ao_embarcador", {"texto": "O pedido é o PS-100.", "situacao": "OUTRA"})
        caso = self.caso(ctx)
        self.assertEqual((caso["cobrancas"], caso["ultima_cobranca_em"]), (1, ec._txt(T0)))
        self.assertEqual([e["dados"].get("cobranca_agendada") for e in self.eventos(ctx)], [True, None])
        self.assertEqual((self.vencidos(6), len(self.vencidos(7))), ([], 1))   # os 14 do primeiro aviso

    def test_cobranca_conta_mesmo_se_a_ia_disser_que_nao_espera_resposta(self):
        ctx = replace(self.ctx_com_aviso(minutos_atras=7), gatilho=fer.GATILHO_COBRANCA)
        fer.enviar_ao_embarcador(ctx, "Alguma posição?", "OUTRA", espera_resposta=False)
        self.assertEqual((self.caso(ctx)["cobrancas"], len(self.vencidos(7))), (1, 1))

    def test_primeiro_contato_inicia_o_relogio_mesmo_sem_esperar_resposta(self):
        ctx = self.ctx()
        self._ordem(ctx, "AGUARDAR", "REGRA")   # aguardar nao e decisao
        self._informar(ctx, "Ninguém atende.")
        caso = self.caso(ctx)
        self.assertEqual((caso["situacao"], caso["relogio"], caso["primeiro_aviso_em"]),
                         ("AGUARDANDO_EMBARCADOR", "PADRAO", ec._txt(T0)))
        self.assertEqual([l["motivo"] for l in self.vencidos(7)], [fer.MOTIVO_RELOGIO])

    def _ordem(self, ctx, ordem, base, citacao="", regra=-1):
        self.assertNotIn("recusado", fer.executar(ctx, "dar_ordem_final", {
            "ordem": ordem, "base": base, "citacao": citacao, "regra": regra, "minutos": -1, "texto": "Combinado."}))

    def _informar(self, ctx, texto, espera_resposta=False):
        self.assertNotIn("recusado", fer.executar(ctx, "enviar_ao_embarcador", {
            "texto": texto, "situacao": "OUTRA", "espera_resposta": espera_resposta}))

    def _sem_relogio(self, ctx):
        caso = self.caso(ctx)
        self.assertEqual((caso["situacao"], caso["relogio"], caso["primeiro_aviso_em"]), ("ABERTO", None, None))
        self.assertNotIn(fer.MOTIVO_RELOGIO, [l["motivo"] for l in self.vencidos(600)])

    def test_informar_o_retorno_que_o_embarcador_pediu_nao_inicia_cobranca(self):
        ctx = self.ctx_com_aviso(minutos_atras=5)
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="Pode voltar.")
        self._ordem(ctx, "RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR", "pode voltar")
        self._informar(ctx, "Combinado, o motorista está retornando.")
        self._sem_relogio(ctx)

    def test_informar_que_seguiu_sem_resposta_nao_inicia_cobranca_nem_em_sombra(self):
        for envio_real in (True, False):
            with self.subTest(envio_real=envio_real):
                ctx = replace(self.ctx_com_aviso(21, 2, ultima_cobranca=T0 - timedelta(minutes=7)),
                              envio_real=envio_real)
                self._ordem(ctx, "SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA")
                self._informar(ctx, "Sem retorno, o motorista seguiu viagem.")
                self._sem_relogio(ctx)

    def test_segundo_informe_da_portaria_nao_inicia_cobranca(self):
        ctx = self.ctx()
        self._ordem(ctx, "ENTREGAR_NA_PORTARIA", "REGRA", regra=3)
        self._informar(ctx, "Será entregue na portaria.")
        self._informar(replace(ctx, agora=T0 + timedelta(minutes=10)), "Entregue na portaria para o José.")
        self._sem_relogio(ctx)
        self.assertEqual(self.caso(ctx)["pendente_informar_embarcador"], 0)

    def test_problema_novo_depois_da_decisao_inicia_relogio_novo_mesmo_com_o_pendente(self):
        ctx = self.ctx()
        self._ordem(ctx, "VOLTAR_MAIS_TARDE", "REGRA", regra=7)
        self._informar(ctx, "O local segue fechado. Como seguimos?", espera_resposta=True)
        caso = self.caso(ctx)
        self.assertEqual((caso["situacao"], caso["relogio"], caso["pendente_informar_embarcador"]),
                         ("AGUARDANDO_EMBARCADOR", "PADRAO", 0))
        self.assertEqual([l["motivo"] for l in self.vencidos(7)], [fer.MOTIVO_RELOGIO])

    def test_esquema_exige_dizer_se_espera_resposta(self):
        esquema = next(f for f in fer.ACOES if f["name"] == "enviar_ao_embarcador")["input_schema"]
        self.assertEqual(esquema["properties"]["espera_resposta"]["type"], "boolean")
        self.assertIn("espera_resposta", esquema["required"])

    def test_cobranca_que_falhou_nao_conta_e_pode_ser_refeita(self):
        ctx = replace(self.ctx_com_aviso(minutos_atras=7), gatilho=fer.GATILHO_COBRANCA, enviar=self._enviar(True))
        fer.enviar_ao_embarcador(ctx, "Alguma posição?", "OUTRA")
        self.assertEqual((self.caso(ctx)["cobrancas"], ctx.gatilho), (0, fer.GATILHO_COBRANCA))

    def test_cobranca_depois_do_aguardar_vencido_recomeca_o_relogio(self):
        ctx = replace(self.ctx_com_aviso(minutos_atras=40, cobrancas=2, aguardar_ate=T0),
                      gatilho=fer.GATILHO_COBRANCA)
        fer.enviar_ao_embarcador(ctx, "Conseguiu verificar?", "OUTRA")
        caso = self.caso(ctx)
        self.assertEqual((caso["cobrancas"], caso["primeiro_aviso_em"], caso["aguardar_ate"]), (0, ec._txt(T0), None))
        self.assertEqual((self.vencidos(6), len(self.vencidos(7))), ([], 1))

    def test_nota_sem_pedido_nao_recomeca_os_21_minutos(self):
        ctx = replace(self.ctx_com_aviso(minutos_atras=14, cobrancas=1, relogio="NOTA_SEM_PEDIDO", aguardar_ate=T0),
                      gatilho=fer.GATILHO_COBRANCA)
        fer.enviar_ao_embarcador(ctx, "Conseguiu o número?", "NOTA_SEM_PEDIDO")
        caso = self.caso(ctx)
        self.assertEqual((caso["cobrancas"], caso["primeiro_aviso_em"]), (2, ec._txt(T0 - timedelta(minutes=14))))


class TestOrdemFinal(Base):
    def _diz(self, ctx, papel, texto):
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel=papel, texto=texto)

    def test_aguardar_sem_tempo_dito_usa_15_minutos_e_agenda_a_volta(self):
        ctx = self.ctx(envio_real=True)
        self._diz(ctx, "EMBARCADOR", "Aguarda um pouco")
        fer.dar_ordem_final(ctx, "AGUARDAR", "PALAVRA_EMBARCADOR", "aguarda um pouco", -1, -1,
                            "O embarcador pediu para aguardar.")
        self.assertTrue(casos.obter(self.conn, ctx.caso["id"])["aguardar_ate"])
        self.assertEqual(casos.lembretes_vencidos(self.conn, T0 + timedelta(minutes=14)), [])
        self.assertEqual(len(casos.lembretes_vencidos(self.conn, T0 + timedelta(minutes=15))), 1)

    def _aguardar(self, ctx, base, citacao=""):
        self.assertNotIn("recusado", fer.dar_ordem_final(self.recarregar(ctx), "AGUARDAR", base, citacao, 3, 15,
                                                         "Aguarde."))

    def test_aguardar_com_citacao_que_nao_confere_so_manda_a_mensagem(self):
        for base, papel_de_quem_disse in (("PALAVRA_EMBARCADOR", None), ("PALAVRA_EMBARCADOR", "MOTORISTA"),
                                          ("ORIENTACAO_EQUIPE", "EMBARCADOR")):
            with self.subTest(base=base, disse=papel_de_quem_disse):
                ctx = self.ctx(parada_id=None)
                fer.enviar_ao_embarcador(ctx, "Ninguém atende.", "OUTRA")
                if papel_de_quem_disse:
                    self._diz(ctx, papel_de_quem_disse, "Aguarda um pouco")
                self.enviados.clear()
                self._aguardar(ctx, base, "aguarda um pouco")
                self.assertEqual([g for g, _, _ in self.enviados], [MOTORISTA])
                self.assertIsNone(self.caso(ctx)["aguardar_ate"])
                self.assertEqual([(l["motivo"], l["quando"]) for l in self.vencidos(600)
                                  if l["caso_id"] == ctx.caso["id"]],
                                 [(fer.MOTIVO_RELOGIO, ec._txt(T0 + timedelta(minutes=7)))])

    def test_aguardar_sem_pedido_do_embarcador_antes_do_aviso_nao_adia_a_cobranca(self):
        for base in ("SEM_RESPOSTA", "REGRA"):
            with self.subTest(base):
                ctx = self.ctx(parada_id=None)
                self._aguardar(ctx, base)
                caso = self.caso(ctx)
                self.assertEqual((caso["aguardar_ate"], caso["pendente_informar_embarcador"]), (None, 0))
                # so o lembrete da espera sem relogio (K3), que nao pausa nada
                self.assertEqual([l["motivo"] for l in self.vencidos(600) if l["caso_id"] == caso["id"]],
                                 [fer.MOTIVO_AGUARDAR])
                fer.enviar_ao_embarcador(self.recarregar(ctx), "Ninguém atende.", "OUTRA")
                self.assertEqual([[l["motivo"] for l in self.vencidos(m) if l["caso_id"] == caso["id"]] for m in (6, 7)],
                                 [[], [fer.MOTIVO_RELOGIO]])

    def test_aguardar_sem_pedido_do_embarcador_depois_do_aviso_mantem_os_21_minutos(self):
        ctx = self.ctx()
        fer.enviar_ao_embarcador(ctx, "Ninguém atende.", "OUTRA")
        self._aguardar(ctx, "SEM_RESPOSTA")
        self.assertEqual([l["motivo"] for l in self.vencidos(600)], [fer.MOTIVO_RELOGIO])
        for minutos in (7, 14):
            caso = self.caso(ctx)
            passo = tempos.proximo_passo(caso["relogio"], ec._ler(caso["primeiro_aviso_em"]), caso["cobrancas"],
                                         ec._ler(caso["ultima_cobranca_em"]), ec._ler(caso["aguardar_ate"]),
                                         T0 + timedelta(minutes=minutos))
            self.assertEqual(passo["acao"], "COBRAR")
            fer.enviar_ao_embarcador(replace(self.recarregar(ctx), agora=T0 + timedelta(minutes=minutos),
                                             gatilho=fer.GATILHO_COBRANCA), "Alguma posição?", "OUTRA")
        r = fer.dar_ordem_final(replace(self.recarregar(ctx), agora=T0 + timedelta(minutes=21)),
                                "SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Pode seguir.")
        self.assertNotIn("recusado", r)

    def _pausas(self, ctx):
        return self.caso(ctx)["aguardar_ate"], [l["motivo"] for l in self.vencidos(600)].count(fer.MOTIVO_AGUARDAR)

    def test_a_mesma_mensagem_pausa_uma_vez_so(self):
        ctx = self.ctx_com_aviso(minutos_atras=2)
        self._diz(ctx, "EMBARCADOR", "Aguarda um pouco")
        self._aguardar(ctx, "PALAVRA_EMBARCADOR", "aguarda um pouco")
        pausa = self._pausas(ctx)
        self.assertEqual(pausa, (ec._txt(T0 + timedelta(minutes=15)), 1))
        self.assertIs(self.eventos(ctx, "ACAO")[-1]["dados"]["pausa"], True)
        mais_tarde = replace(ctx, agora=T0 + timedelta(minutes=10))
        self._aguardar(mais_tarde, "PALAVRA_EMBARCADOR", "aguarda um pouco")
        self.assertEqual((self._pausas(ctx), len(self.enviados)), (pausa, 2))   # a mensagem sai, nada e adiado
        self.assertNotIn("pausa", self.eventos(ctx, "ACAO")[-1]["dados"])
        # vale a ordem de registro: esta foi escrita antes da pausa, mas so lida depois
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0 - timedelta(minutes=1), papel="EMBARCADOR",
                               texto="Mais 10 minutos")
        self._aguardar(mais_tarde, "PALAVRA_EMBARCADOR", "mais 10 minutos")
        self.assertEqual(self._pausas(ctx), (ec._txt(T0 + timedelta(minutes=25)), 2))

    def test_mensagem_de_antes_do_relogio_recomecar_nao_pausa(self):
        ctx = self.ctx_com_aviso(minutos_atras=40, aguardar_ate=T0)
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0 - timedelta(minutes=16), papel="EMBARCADOR",
                               texto="Aguarda um pouco")
        fer.enviar_ao_embarcador(replace(ctx, gatilho=fer.GATILHO_COBRANCA), "Conseguiu verificar?", "OUTRA")
        self._aguardar(ctx, "PALAVRA_EMBARCADOR", "aguarda um pouco")
        self.assertEqual(self._pausas(ctx), (None, 0))
        self._diz(ctx, "EMBARCADOR", "Mais 10 minutos")
        self._aguardar(ctx, "PALAVRA_EMBARCADOR", "mais 10 minutos")
        self.assertEqual(self._pausas(ctx), (ec._txt(T0 + timedelta(minutes=15)), 1))

    def test_aguardar_por_orientacao_da_equipe_agenda_a_volta(self):
        ctx = self.ctx()
        self._diz(ctx, "EQUIPE", "Segura ele aí.")
        self._aguardar(ctx, "ORIENTACAO_EQUIPE", "segura ele aí")
        self.assertEqual([l["motivo"] for l in self.vencidos(15)], [fer.MOTIVO_AGUARDAR])
        self.assertEqual(self.caso(ctx)["aguardar_ate"], ec._txt(T0 + timedelta(minutes=15)))

    def _responde(self, ctx, minutos_atras):
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0 - timedelta(minutes=minutos_atras),
                               papel="EMBARCADOR", texto="Estou vendo com o cliente.")

    def test_sem_resposta_nao_vale_se_o_embarcador_respondeu_depois_do_aviso(self):
        for relogio, minutos_atras, recusa in (("PADRAO", 16, True), ("PADRAO", 21, True), ("PADRAO", 30, False),
                                               ("NOTA_SEM_PEDIDO", 16, False)):
            with self.subTest(relogio=relogio, resposta_ha=minutos_atras):
                self.enviados.clear()
                ctx = self.ctx_com_aviso(21, 2, relogio, ultima_cobranca=T0 - timedelta(minutes=7))
                casos.garantir_tabelas(self.conn)
                self.conn.execute("DELETE FROM assistente_eventos")   # o caso e o mesmo nas quatro voltas
                self._responde(ctx, minutos_atras)
                r = fer.dar_ordem_final(ctx, "SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Pode seguir.")
                if recusa:
                    self.assertEqual(r, {"recusado": "o embarcador respondeu depois do aviso: use a palavra dele "
                                                     "(AGUARDAR ou a ordem que ele deu) ou pergunte no Tratativas"})
                self.assertEqual((len(self.enviados), "recusado" in r), (0 if recusa else 1, recusa))

    def test_informar_a_decisao_por_regra_nao_inicia_cobranca(self):
        ctx = self.ctx()
        fer.dar_ordem_final(ctx, "VOLTAR_MAIS_TARDE", "REGRA", "", 7, -1, "Volte às 14h.")
        fer.enviar_ao_embarcador(self.recarregar(ctx), "Local fechado; o motorista volta às 14h.", "OUTRA",
                                 espera_resposta=False)
        caso = self.caso(ctx)
        self.assertEqual((caso["relogio"], caso["primeiro_aviso_em"], caso["situacao"],
                          caso["pendente_informar_embarcador"]), (None, None, "ABERTO", 0))
        self.assertEqual((len(self.enviados), self.vencidos(600)), (2, []))

    def test_ordem_que_decide_tira_o_caso_da_espera_e_aguardar_nao(self):
        ctx = self.ctx_com_aviso(minutos_atras=5)
        self._diz(ctx, "EMBARCADOR", "Aguarda um pouco")
        self._aguardar(ctx, "PALAVRA_EMBARCADOR", "aguarda um pouco")
        self.assertEqual(self.caso(ctx)["situacao"], "AGUARDANDO_EMBARCADOR")
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="Pode voltar.")
        fer.dar_ordem_final(self.recarregar(ctx), "RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR", "pode voltar", -1,
                            -1, "O embarcador disse que pode voltar.")
        self.assertEqual(self.caso(ctx)["situacao"], "ABERTO")

    def test_ordem_que_decide_zera_o_relogio_e_o_proximo_aviso_comeca_outro(self):
        ctx = self.ctx_com_aviso(25, 2, "NOTA_SEM_PEDIDO", ultima_cobranca=T0 - timedelta(minutes=11),
                                 aguardar_ate=T0 + timedelta(minutes=5))
        self._diz(ctx, "EMBARCADOR", "Volta mais tarde.")
        fer.dar_ordem_final(ctx, "VOLTAR_MAIS_TARDE", "PALAVRA_EMBARCADOR", "volta mais tarde", -1, -1, "Volte às 14h.")
        caso = self.caso(ctx)
        self.assertEqual([caso[c] for c in ("situacao", "relogio", "primeiro_aviso_em", "cobrancas",
                                            "ultima_cobranca_em", "aguardar_ate")],
                         ["ABERTO", None, None, 0, None, None])
        volta = T0 + timedelta(hours=4)
        ctx = replace(self.recarregar(ctx), agora=volta)
        fer.enviar_ao_embarcador(ctx, "O motorista voltou e o local segue fechado.", "OUTRA")
        caso = self.caso(ctx)
        self.assertEqual((caso["situacao"], caso["relogio"], caso["primeiro_aviso_em"]),
                         ("AGUARDANDO_EMBARCADOR", "PADRAO", ec._txt(volta)))
        self.assertEqual((self.vencidos(246), len(self.vencidos(247))), ([], 1))
        r = fer.dar_ordem_final(replace(ctx, caso=caso), "SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Siga.")
        self.assertIn("ainda nao pode liberar", r["recusado"])

    def test_retorno_sem_citacao_do_embarcador_e_recusado_e_nada_sai(self):
        ctx = self.ctx(envio_real=True)
        r = fer.dar_ordem_final(ctx, "RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR",
                                "pode voltar", -1, -1, "Pode voltar com a mercadoria.")
        self.assertIn("recusado", r); self.assertEqual(self.enviados, [])
        self.assertEqual([e["tipo"] for e in self.eventos(ctx)], ["RECUSA"])

    def test_retorno_com_a_palavra_do_embarcador_sai(self):
        ctx = self.ctx()
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="Pode voltar.")
        r = fer.dar_ordem_final(ctx, "RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR", "pode voltar", -1, -1,
                                "O embarcador disse que pode voltar.")
        self.assertNotIn("recusado", r)
        self.assertEqual(self.enviados[0][0], MOTORISTA)
        self.assertEqual(self.eventos(ctx)[-1]["dados"]["ordem"], "RETORNAR_COM_MERCADORIA")

    def test_seguir_sem_resposta_antes_dos_21_e_recusado(self):
        ctx = self.ctx_com_aviso(minutos_atras=15, cobrancas=2)
        self.assertIn("recusado", fer.dar_ordem_final(ctx, "SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1,
                                                      "Pode seguir."))

    def test_grupo_do_embarcador_nao_lido_recusa_a_ordem_por_falta_de_resposta(self):
        ordem = ("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Pode seguir.")
        for relogio in ("PADRAO", "NOTA_SEM_PEDIDO"):
            with self.subTest(relogio):
                self.enviados.clear()
                ctx = self.ctx_com_aviso(21, 2, relogio)
                r = fer.dar_ordem_final(replace(ctx, embarcador_lido=False), *ordem)
                for trecho in ("um dos grupos (do embarcador, do motorista ou o Tratativas) nao pode ser lido",
                               "aguardar"):
                    self.assertIn(trecho, r["recusado"])
                self.assertEqual(self.enviados, [])
                self.assertEqual(fer.dar_ordem_final(ctx, *ordem), {"ok": True})
                casos.encerrar(self.conn, ctx.caso["id"], "x", T0)

    def test_silencio_em_duvida_recusa_a_ordem_por_falta_de_resposta(self):
        ordem = ("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Pode seguir.")
        possivel = {"possivel_resposta": True}
        do_embarcador, na_vida_do_caso = ((5, True), (22, False)), ((5, True), (22, True))   # depois e antes do aviso
        for relogio in ("PADRAO", "NOTA_SEM_PEDIDO"):
            for tipo, papel, dados, trecho, quando in (
                    ("MENSAGEM", "OUTRO", possivel, "pergunte de novo a ele", do_embarcador),
                    ("MENSAGEM", "EMBARCADOR", possivel, "pergunte de novo a ele", do_embarcador),
                    ("POSSIVEL_RESPOSTA", "", {**possivel, "grupo": "EMBARCADOR"}, "passe ao Tratativas", do_embarcador),
                    ("POSSIVEL_RESPOSTA", "", {**possivel, "grupo": "TRATATIVAS"}, "a equipe pode ter", na_vida_do_caso),
                    ("POSSIVEL_RESPOSTA", "", {**possivel, "grupo": "MOTORISTA"}, "a equipe pode ter", na_vida_do_caso),
                    ("MENSAGEM", "OUTRO", {**possivel, "grupo": "MOTORISTA"}, "a equipe pode ter", na_vida_do_caso),
                    ("MENSAGEM", "EQUIPE", possivel, "a equipe ja falou", na_vida_do_caso),
                    ("MENSAGEM", "EQUIPE", None, "a equipe ja falou", na_vida_do_caso)):
                for minutos, recusa in quando:
                    with self.subTest(relogio, papel=papel, tipo=tipo, minutos=minutos):
                        self.enviados.clear()
                        ctx = self.ctx_com_aviso(21, 2, relogio)
                        casos.registrar_evento(self.conn, ctx.caso["id"], tipo, T0 - timedelta(minutes=minutos),
                                               papel=papel, texto="pode aguardar", dados=dados)
                        r = fer.dar_ordem_final(ctx, *ordem)
                        self.assertEqual((trecho in r.get("recusado", ""), len(self.enviados)), (recusa, int(not recusa)))
                        casos.encerrar(self.conn, ctx.caso["id"], "x", T0)

    def test_grupo_do_embarcador_nao_lido_ainda_aceita_a_palavra_dele(self):
        ctx = replace(self.ctx_com_aviso(21, 2), embarcador_lido=False)
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR",
                               texto="pode voltar com a mercadoria")
        r = fer.dar_ordem_final(ctx, "RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR",
                                "pode voltar com a mercadoria", -1, -1, "Pode voltar.")
        self.assertEqual(r, {"ok": True})

    def test_seguir_sem_resposta_aos_21_sai_mas_nao_na_ultima_parada(self):
        ordem = ("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Pode seguir.")
        ctx = self.ctx_com_aviso(21, 2, ultima_cobranca=T0 - timedelta(minutes=7))
        self.assertNotIn("recusado", fer.dar_ordem_final(ctx, *ordem))
        self.baixar("PS-200")   # no meio da espera; o relogio do caso continua PADRAO
        self.baixar("PS-CNPJ-FORA-DA-PLANILHA")
        self.assertIn("ultima parada", fer.dar_ordem_final(ctx, *ordem)["recusado"])

    def test_sem_aviso_ao_embarcador_a_recusa_diz_que_falta_avisar(self):
        r = fer.dar_ordem_final(self.ctx(), "SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Pode seguir.")
        self.assertIn("ainda nao saiu", r["recusado"])

    def test_portaria_pela_regra_3_segura_o_encerramento_ate_informar_o_embarcador(self):
        ctx = self.ctx(envio_real=True)
        self.assertNotIn("recusado", fer.dar_ordem_final(
            ctx, "ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1,
            "Pode entregar na portaria. Me diga o nome de quem recebeu."))
        self.assertEqual([l["motivo"] for l in self.vencidos(10)], ["cobrar nome de quem recebeu na portaria"])
        ctx = self.recarregar(ctx)
        self.assertEqual(fer.encerrar_caso(ctx, "ENTREGUE_NA_PORTARIA"), {"recusado": "falta informar o embarcador"})
        fer.enviar_ao_embarcador(ctx, "Entregue na portaria às 10:42 para o José.", "OUTRA")
        self.assertNotIn("recusado", fer.encerrar_caso(self.recarregar(ctx), "ENTREGUE_NA_PORTARIA"))

    def _portaria(self, ctx):
        r = fer.dar_ordem_final(ctx, "ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1, "Pode entregar na portaria.")
        self.assertEqual(self.caso(ctx)["pendente_informar_embarcador"], 1)
        return r

    def test_regra_sem_grupo_do_embarcador_encerra_depois_de_avisar_o_tratativas(self):
        ctx = self.ctx(grupo_embarcador_id=None)
        self.assertIn("avise o Tratativas", self._portaria(ctx)["aviso"])
        self.assertEqual(fer.encerrar_caso(self.recarregar(ctx), "x"), {"recusado": "falta informar o embarcador"})
        falhou = replace(self.recarregar(ctx), enviar=self._enviar(True))
        fer.avisar_tratativas(falhou, "INFORMAR", "LOGISTICA", "Avisem o embarcador.")
        self.assertIn("recusado", fer.encerrar_caso(self.recarregar(ctx), "x"))   # o aviso nao saiu
        fer.avisar_tratativas(self.recarregar(ctx), "INFORMAR", "LOGISTICA", "Avisem o embarcador.")
        self.assertNotIn("recusado", fer.encerrar_caso(self.recarregar(ctx), "x"))

    def test_regra_com_grupo_do_embarcador_nao_encerra_so_com_aviso_ao_tratativas(self):
        ctx = self.ctx()
        self.assertNotIn("aviso", self._portaria(ctx))
        fer.avisar_tratativas(self.recarregar(ctx), "INFORMAR", "LOGISTICA", "Liberei na portaria.")
        self.assertEqual(fer.encerrar_caso(self.recarregar(ctx), "x"), {"recusado": "falta informar o embarcador"})

    def test_ordem_que_nao_saiu_nao_muda_o_caso(self):
        ctx = self.ctx(envio_falha=True)
        r = fer.dar_ordem_final(ctx, "ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1, "Pode entregar na portaria.")
        self.assertEqual(r, {"recusado": "o envio falhou"})
        self.assertEqual((self.caso(ctx)["pendente_informar_embarcador"], self.vencidos(60)), (0, []))


class TestLiberacaoSoPorOrdem(Base):
    """A1: frase que tira o motorista do local so chega ao grupo dele por ordem que libera."""
    SEGUIR = ("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", "", -1, -1, "Sem resposta do embarcador: pode seguir a rota.")

    def recusada(self, ctx, resultado, *trechos):
        for trecho in ("dar_ordem_final", "reescreva", *trechos):
            self.assertIn(trecho, resultado["recusado"])
        recusa = self.eventos(ctx, "RECUSA")[-1]
        self.assertEqual((recusa["texto"], self.enviados), (resultado["recusado"], []))
        return recusa

    def test_mensagem_solta_que_libera_e_recusada(self):
        ctx = self.ctx()
        texto = "Pode seguir a rota sem entregar, pode voltar com a mercadoria."
        recusa = self.recusada(ctx, fer.enviar_ao_motorista(ctx, texto), "enviar_ao_motorista")
        self.assertEqual(recusa["dados"], {"ferramenta": "enviar_ao_motorista", "texto": texto})

    def test_aguardar_com_texto_que_libera_e_recusada(self):
        ctx = self.ctx()
        r = fer.dar_ordem_final(ctx, "AGUARDAR", "REGRA", "", 6, -1, "Pode seguir a rota, liberado.")
        self.assertEqual(self.recusada(ctx, r, "AGUARDAR")["dados"]["ordem"], "AGUARDAR")

    def test_recusa_do_texto_nao_gasta_a_pausa_da_mensagem(self):
        ctx = self.ctx_com_aviso(minutos_atras=2)
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="Aguarda um pouco")
        pausar = ("AGUARDAR", "PALAVRA_EMBARCADOR", "aguarda um pouco", -1, 15)
        self.recusada(ctx, fer.dar_ordem_final(ctx, *pausar, "Aguarde 15 minutos, depois pode ir."))
        self.assertEqual(fer.dar_ordem_final(ctx, *pausar, "O embarcador pediu 15 minutos. Aguarde."), {"ok": True})
        self.assertEqual(self.caso(ctx)["aguardar_ate"], ec._txt(T0 + timedelta(minutes=15)))

    def test_portaria_so_barra_voltar_e_retornar(self):
        ctx = self.ctx()
        portaria = ("ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1)
        self.recusada(ctx, fer.dar_ordem_final(ctx, *portaria, "Pode retornar com a mercadoria para a base."),
                      "ENTREGAR_NA_PORTARIA")
        self.assertEqual(self.caso(ctx)["pendente_informar_embarcador"], 0)
        self.assertEqual(fer.dar_ordem_final(ctx, *portaria, "Entregue na portaria e pode seguir."), {"ok": True})

    def test_parcial_com_texto_que_libera_e_recusada(self):
        ctx = self.ctx()
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="Entrega o que tem.")
        r = fer.dar_ordem_final(ctx, "ENTREGAR_PARCIAL", "PALAVRA_EMBARCADOR", "entrega o que tem", -1, -1,
                                "Entregue o que tem e pode seguir.")
        self.recusada(ctx, r, "ENTREGAR_PARCIAL")

    def test_ordem_que_libera_sai_e_depois_dela_a_frase_repetida_tambem(self):
        ctx = self.ctx_com_aviso(21, 2, ultima_cobranca=T0 - timedelta(minutes=7))
        self.assertIn("recusado", fer.enviar_ao_motorista(ctx, "Sim, pode seguir."))
        self.assertEqual(fer.dar_ordem_final(ctx, *self.SEGUIR), {"ok": True})
        self.assertEqual(fer.enviar_ao_motorista(self.recarregar(ctx), "Sim, pode seguir."), {"ok": True})
        self.assertEqual([t.removesuffix(ec.ASSINATURA) for _, t, _ in self.enviados], [self.SEGUIR[-1], "Sim, pode seguir."])

    def test_a_liberacao_anterior_nao_vale_com_relogio_novo_correndo(self):
        ctx = self.ctx_com_aviso(5)
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="pode voltar mais tarde")
        ordem = ("VOLTAR_MAIS_TARDE", "PALAVRA_EMBARCADOR", "pode voltar mais tarde", -1, -1, "Pode voltar mais tarde.")
        self.assertEqual(fer.dar_ordem_final(ctx, *ordem), {"ok": True})
        texto = "Pode seguir a rota e registrar a não entrega."
        self.assertEqual(fer.enviar_ao_motorista(self.recarregar(ctx), texto), {"ok": True})   # sem relogio: sai
        depois = replace(self.recarregar(ctx), agora=T0 + timedelta(hours=2))
        self.assertEqual(fer.enviar_ao_embarcador(depois, "O motorista voltou e o local segue fechado.", "OUTRA"),
                         {"ok": True})
        self.assertEqual(self.caso(ctx)["relogio"], "PADRAO")
        self.enviados.clear()
        recusa = self.recusada(ctx, fer.enviar_ao_motorista(self.recarregar(depois), texto),
                               "aviso novo ao embarcador")
        self.assertEqual(recusa["dados"], {"ferramenta": "enviar_ao_motorista", "texto": texto})

    def test_liberacao_no_imperativo_ou_com_marca_tambem_e_recusada(self):
        ctx = self.ctx()
        for texto in ("Siga para a próxima entrega, não precisa esperar.", "Retorne com a mercadoria para o galpão.",
                      "Pode sair daí e dar sequência na rota.", "Pode prosseguir.", "Podem seguir.",
                      "pode *seguir*", "Pode\nseguir"):
            with self.subTest(texto):
                self.recusada(ctx, fer.enviar_ao_motorista(ctx, texto), "enviar_ao_motorista")

    def test_depois_de_ordem_que_nao_libera_a_frase_continua_recusada(self):
        ctx = self.ctx()
        portaria = ("ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1, "Pode entregar na portaria.")
        self.assertEqual(fer.dar_ordem_final(ctx, *portaria), {"ok": True})
        self.enviados.clear()
        self.recusada(ctx, fer.enviar_ao_motorista(self.recarregar(ctx), "Pode seguir."))

    def test_ordem_sem_liberar_depois_da_que_liberou_nao_carrega_a_frase(self):
        ctx = self.ctx_com_aviso(21, 2, ultima_cobranca=T0 - timedelta(minutes=7))
        fer.dar_ordem_final(ctx, *self.SEGUIR)
        self.enviados.clear()
        r = fer.dar_ordem_final(self.recarregar(ctx), "AGUARDAR", "REGRA", "", 6, -1, "Pode voltar com a mercadoria.")
        self.recusada(ctx, r, "AGUARDAR")

    def test_frase_negada_ou_em_suspenso_sai(self):
        ctx = self.ctx()
        for texto in ("Ainda não pode seguir, aguarde.", "Te aviso se pode seguir."):
            with self.subTest(texto):
                self.assertEqual(fer.enviar_ao_motorista(ctx, texto), {"ok": True})
        self.assertEqual(len(self.enviados), 2)

    def test_em_sombra_a_recusa_e_a_mesma(self):
        ctx = self.ctx(envio_real=False)
        self.recusada(ctx, fer.enviar_ao_motorista(ctx, "Pode ir embora."))
        self.assertEqual(self.eventos(ctx, "ACAO"), [])


class TestRegraNaoPassaPorCimaDeFala(Base):
    """A2: com fala do embarcador ou da equipe (ou grupo sem leitura), a regra nao tira o motorista do local."""
    SEGUIR = ("SEGUIR_SEM_ENTREGAR", "REGRA", "", 7, -1, "Pode seguir a rota, registre a não entrega.")
    VOLTAR = ("VOLTAR_MAIS_TARDE", "REGRA", "", 7, -1, "Pode sair e voltar às 14h.")

    def recusada(self, ctx, ordem):
        r = fer.dar_ordem_final(self.recarregar(ctx), *ordem)
        for trecho in ("a regra nao passa por cima", "PALAVRA_EMBARCADOR", "pergunte no Tratativas"):
            self.assertIn(trecho, r.get("recusado", ""))
        self.assertEqual(self.enviados, [])

    def test_embarcador_respondeu_depois_do_aviso(self):
        ctx = self.ctx_com_aviso(minutos_atras=5)
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR",
                               texto="Não libera, estou falando com o cliente, ele já vai abrir.")
        for lido in (False, True):
            for ordem in (self.SEGUIR, self.VOLTAR):
                with self.subTest(lido=lido, ordem=ordem[0]):
                    self.recusada(replace(ctx, embarcador_lido=lido), ordem)
        self.assertEqual(self.caso(ctx)["relogio"], "PADRAO")

    def test_equipe_falou_no_caso_com_ou_sem_relogio(self):
        for relogio in ("PADRAO", None):   # um de cada vez: a parada com caso aberto devolve o mesmo caso
            ctx = self.ctx_com_aviso(minutos_atras=5) if relogio else self.ctx()
            with self.subTest(relogio=relogio):
                self.assertEqual(ctx.caso["relogio"], relogio)
                casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EQUIPE", texto="Segura ele aí.")
                self.recusada(ctx, self.SEGUIR)
                casos.encerrar(self.conn, ctx.caso["id"], "x", T0)

    def test_possivel_resposta(self):
        possivel = {"possivel_resposta": True}
        for tipo, papel, dados in (("MENSAGEM", "EMBARCADOR", possivel), ("MENSAGEM", "OUTRO", possivel),
                                   ("POSSIVEL_RESPOSTA", "", {**possivel, "grupo": "EMBARCADOR"}),
                                   ("POSSIVEL_RESPOSTA", "", {**possivel, "grupo": "TRATATIVAS"}),
                                   ("MENSAGEM", "OUTRO", {**possivel, "grupo": "MOTORISTA"})):
            with self.subTest(tipo=tipo, papel=papel, dados=dados):
                ctx = self.ctx_com_aviso(minutos_atras=5)
                casos.registrar_evento(self.conn, ctx.caso["id"], tipo, T0, papel=papel, texto="ok", dados=dados)
                self.recusada(ctx, self.SEGUIR)
                casos.encerrar(self.conn, ctx.caso["id"], "x", T0)

    def test_grupo_sem_leitura_so_conta_com_relogio(self):
        ctx = self.ctx_com_aviso(minutos_atras=5)
        self.recusada(replace(ctx, embarcador_lido=False), self.SEGUIR)
        casos.encerrar(self.conn, ctx.caso["id"], "x", T0)
        self.assertEqual(fer.dar_ordem_final(replace(self.ctx(), embarcador_lido=False), *self.SEGUIR), {"ok": True})

    def test_no_minuto_zero_sem_ninguem_ter_falado_a_regra_vale(self):
        for ordem in (self.SEGUIR, self.VOLTAR):
            with self.subTest(ordem[0]):
                ctx = self.ctx()
                self.assertEqual(fer.dar_ordem_final(ctx, *ordem), {"ok": True})
                casos.encerrar(self.conn, ctx.caso["id"], "x", T0)
        self.assertEqual(len(self.enviados), 2)

    def test_com_relogio_e_sem_fala_a_regra_tambem_vale(self):
        self.assertEqual(fer.dar_ordem_final(self.ctx_com_aviso(minutos_atras=5), *self.SEGUIR), {"ok": True})

    def test_portaria_e_aguardar_nao_tiram_do_local_e_seguem_aceitas(self):
        ctx = self.ctx_com_aviso(minutos_atras=5)
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="Estou vendo.")
        for ordem in (("AGUARDAR", "REGRA", "", 7, -1, "Aguarde."),
                      ("ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1, "Pode entregar na portaria.")):
            self.assertEqual(fer.dar_ordem_final(self.recarregar(ctx), *ordem), {"ok": True})

    def test_regra_7_em_fila_e_recusada_e_o_relogio_fica(self):
        ctx = self.ctx_com_aviso(5, relogio="FILA_N4")
        r = fer.dar_ordem_final(ctx, "VOLTAR_MAIS_TARDE", "REGRA", "", 7, -1, "Pode sair da fila e voltar mais tarde.")
        self.assertIn("nao se aplica", r["recusado"])
        self.assertEqual((self.enviados, self.caso(ctx)["relogio"]), ([], "FILA_N4"))


class TestAguardarComLimite(Base):
    def test_mais_de_120_minutos_e_recusado_antes_do_envio(self):
        ctx = self.ctx()
        casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EQUIPE", texto="Segura ele aí.")
        aguardar = ("AGUARDAR", "ORIENTACAO_EQUIPE", "segura ele aí", -1)
        r = fer.dar_ordem_final(ctx, *aguardar, 121, "Aguarde.")
        self.assertIn("120", r["recusado"])
        self.assertEqual((self.enviados, self.caso(ctx)["aguardar_ate"], self.vencidos(6000)), ([], None, []))
        self.assertEqual(fer.dar_ordem_final(ctx, *aguardar, 120, "Aguarde."), {"ok": True})
        self.assertEqual(self.caso(ctx)["aguardar_ate"], ec._txt(T0 + timedelta(minutes=120)))


class TestAguardarSemRelogio(Base):
    """K3: AGUARDAR aceito em caso sem relogio sempre deixa quem volte ao caso."""
    REGRA = ("AGUARDAR", "REGRA", "", 6)

    def pendentes(self, ctx):
        return [(r["motivo"], r["quando"]) for r in self.conn.execute(
            "SELECT motivo, quando FROM assistente_lembretes WHERE caso_id = ? AND feito_em IS NULL ORDER BY id",
            (ctx.caso["id"],))]

    def test_sem_minutos_deixa_o_lembrete_da_espera_padrao_e_nao_pausa_nada(self):
        ctx = self.ctx()
        self.assertEqual(fer.dar_ordem_final(ctx, *self.REGRA, -1, "Aguarde no local, por favor."), {"ok": True})
        self.assertEqual((self.pendentes(ctx), self.caso(ctx)["aguardar_ate"]),
                         ([(fer.MOTIVO_AGUARDAR, ec._txt(T0 + timedelta(minutes=fer.MIN_AGUARDAR)))], None))

    def test_com_minutos_o_lembrete_e_no_prazo_dito(self):
        ctx = self.ctx()
        fer.dar_ordem_final(ctx, *self.REGRA, 40, "Aguarde no local, por favor.")
        self.assertEqual(self.pendentes(ctx), [(fer.MOTIVO_AGUARDAR, ec._txt(T0 + timedelta(minutes=40)))])

    def test_segundo_aguardar_nao_empilha_lembrete(self):
        ctx = self.ctx()
        for _ in range(2):
            fer.dar_ordem_final(self.recarregar(ctx), *self.REGRA, -1, "Aguarde no local, por favor.")
        self.assertEqual(len(self.pendentes(ctx)), 1)

    def test_com_relogio_segue_sem_lembrete_proprio(self):
        ctx = self.ctx_com_aviso(minutos_atras=2)
        self.assertEqual(fer.dar_ordem_final(ctx, *self.REGRA, -1, "Aguarde no local, por favor."), {"ok": True})
        self.assertEqual(self.pendentes(ctx), [])


class TestTratativas(Base):
    def test_registro_diferente_do_texto_enviado(self):
        ctx = self.ctx()
        fer._avisar_tratativas(ctx, "INFORMAR", "LOGISTICA", "cabecalho\nlinha A\nlinha B", registro="cabecalho\nlinha A")
        self.assertIn("linha B", self.enviados[0][1])
        self.assertEqual(self.eventos(ctx)[-1]["texto"], "cabecalho\nlinha A")
        falhou = replace(ctx, enviar=self._enviar(True))
        fer._avisar_tratativas(falhou, "INFORMAR", "LOGISTICA", "cabecalho\nlinha A\nlinha B", registro="cabecalho\nlinha A")
        self.assertNotIn("linha B", str(self.eventos(ctx, "RECUSA")))

    def test_tratativas_marca_o_responsavel(self):
        ctx = self.ctx(envio_real=True)
        fer.avisar_tratativas(ctx, "PERGUNTAR", "LOGISTICA", "Motorista relatou acidente na rota 12.")
        grupo, texto, mencoes = self.enviados[0]
        self.assertEqual(grupo, "TRAT@g.us"); self.assertEqual(mencoes, ["5511900000001"])
        self.assertTrue(texto.startswith("@5511900000001"))
        self.assertNotIn(LOGISTICA, str(self.eventos(ctx)))   # o caso vai para a IA: sem telefone

    def test_perguntar_espera_a_equipe_e_agenda_15_e_30(self):
        ctx = self.ctx()
        fer.avisar_tratativas(ctx, "PERGUNTAR", "ATENDIMENTO", "Podem ver?")
        self.assertEqual(self.enviados[0][2], [ATENDIMENTO])
        self.assertEqual(self.caso(ctx)["situacao"], "AGUARDANDO_EQUIPE")
        self.assertEqual([len(self.vencidos(m)) for m in (14, 15, 29, 30)], [0, 1, 1, 2])
        self.assertEqual({l["motivo"] for l in self.vencidos(30)}, {"cobrar o Tratativas"})

    def test_pergunta_nova_com_cobranca_por_sair_nao_empilha_outras_duas(self):
        ctx = self.ctx()
        for texto in ("Podem ver?", "E o boleto?", "Ele segue esperando."):
            fer.avisar_tratativas(ctx, "PERGUNTAR", "LOGISTICA", texto)
        self.assertEqual(len(self.vencidos(600)), 2)
        casos.cancelar_lembretes(self.conn, ctx.caso["id"], T0, fer.MOTIVO_TRATATIVAS)   # a equipe respondeu
        fer.avisar_tratativas(ctx, "PERGUNTAR", "LOGISTICA", "Outra dúvida.")
        self.assertEqual(len(self.vencidos(600)), 2)

    def test_cobrar_o_tratativas_nao_agenda_outras_cobrancas(self):
        fer.avisar_tratativas(replace(self.ctx(), gatilho="cobrar o Tratativas"), "PERGUNTAR", "LOGISTICA", "E aí?")
        self.assertEqual(self.vencidos(60), [])

    def test_informar_nao_espera_resposta(self):
        ctx = self.ctx()
        fer.avisar_tratativas(ctx, "INFORMAR", "LOGISTICA", "Liberei na portaria.")
        self.assertEqual((self.caso(ctx)["situacao"], self.vencidos(60)), ("ABERTO", []))

    def test_sem_configuracao_recusa_no_real_e_simula_na_sombra(self):
        self.config["assistente_whatsapp"] = {}
        ctx = self.ctx(envio_real=True)
        self.assertEqual(fer.avisar_tratativas(ctx, "PERGUNTAR", "LOGISTICA", "Podem ver?"),
                         {"recusado": "Tratativas nao configurado"})
        self.assertEqual([e["tipo"] for e in self.eventos(ctx)], ["ERRO"])
        ctx = replace(ctx, envio_real=False)
        self.assertNotIn("recusado", fer.avisar_tratativas(ctx, "PERGUNTAR", "LOGISTICA", "Podem ver?"))
        self.assertEqual(self.caso(ctx)["situacao"], "AGUARDANDO_EQUIPE")


class TestDemandaLembreteEncerrar(Base):
    def total(self):
        return self.conn.execute("SELECT COUNT(*) FROM demandas").fetchone()[0]

    def test_demanda_em_sombra_nao_cria_linha(self):
        ctx = self.ctx_embarcador(envio_real=False)
        r = fer.abrir_demanda(ctx, "Reenviar XML do PS-100", "pedido do embarcador", 1, "NORMAL")
        self.assertNotIn("recusado", r)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM demandas").fetchone()[0], 0)
        self.assertTrue(self.eventos(ctx)[-1]["dados"]["simulado"])

    def test_demanda_real_fica_ligada_ao_caso(self):
        ctx = self.ctx_embarcador()
        r = fer.abrir_demanda(ctx, "Reenviar XML do PS-100", "pedido do embarcador", 1, "ALTA")
        d = self.conn.execute("SELECT * FROM demandas").fetchone()
        self.assertEqual((d["origem"], d["origem_ref"], d["criado_por"], d["criado_por_nome"], d["pedido_codigo"],
                          d["prioridade"]), ("assistente_whatsapp", f"caso:{ctx.caso['id']}", "assistente",
                                             "Assistente Fresh Log", "PS-100", "ALTA"))
        self.assertEqual((r["demanda_id"], r["ja_existia"]), (d["id"], False))
        self.assertTrue(fer.abrir_demanda(ctx, "Outra coisa", "", 1, "NORMAL")["ja_existia"])

    def test_demanda_com_equipe_inexistente_ou_titulo_ruim_diz_o_motivo(self):
        ctx = self.ctx_embarcador()
        self.assertIn("equipe", fer.abrir_demanda(ctx, "Reenviar XML", "", 999, "NORMAL")["recusado"])
        self.assertIn("título", fer.abrir_demanda(ctx, "x" * 200, "", 1, "NORMAL")["recusado"])
        self.assertEqual((self.total(), len(self.eventos(ctx, "RECUSA"))), (0, 2))

    def test_lembrar_em_agenda_a_volta(self):
        ctx = self.ctx()
        self.assertNotIn("recusado", fer.lembrar_em(ctx, 20, "ver se a doca abriu"))
        self.assertEqual((self.vencidos(19), [l["motivo"] for l in self.vencidos(20)]), ([], ["ver se a doca abriu"]))
        self.assertIn("recusado", fer.lembrar_em(ctx, 0, "já"))

    def test_lembrar_em_recusa_motivo_reservado_da_rotina(self):
        ctx = self.ctx()
        for motivo in (fer.GATILHO_COBRANCA + "; urgente", " " + fer.GATILHO_COBRANCA, fer.MOTIVO_RELOGIO,
                       fer.MOTIVO_TRATATIVAS, fer.MOTIVO_PORTARIA, fer.MOTIVO_AGUARDAR, fer.MOTIVO_AJUDA,
                       fer.MOTIVO_ACOMPANHAR):
            with self.subTest(motivo):
                self.assertIn("reservado", fer.lembrar_em(ctx, 5, motivo)["recusado"])
        self.assertEqual(self.vencidos(600), [])

    def test_encerrar_cancela_lembretes_e_nao_muda_desfecho_de_caso_encerrado(self):
        ctx = self.ctx()
        fer.lembrar_em(ctx, 20, "x")
        fer.encerrar_caso(ctx, "RESOLVIDO")
        self.assertEqual(self.vencidos(60), [])
        self.assertIn("recusado", fer.encerrar_caso(self.recarregar(ctx), "OUTRO"))
        self.assertEqual(self.caso(ctx)["desfecho"], "RESOLVIDO")


class TestExecutar(Base):
    def test_toda_ferramenta_tem_funcao_com_os_parametros_do_esquema(self):
        self.assertEqual({f["name"] for f in fer.FERRAMENTAS}, set(fer._FUNCOES))
        for f in fer.FERRAMENTAS:
            parametros = list(inspect.signature(fer._FUNCOES[f["name"]]).parameters)
            self.assertEqual(parametros, ["ctx", *f["input_schema"]["properties"]], f["name"])

    def test_consulta_vira_evento_e_a_negada_vira_recusa(self):
        ctx = self.ctx()
        r = fer.executar(ctx, "consultar_pedido", {"codigo": "PS-100"})
        self.assertEqual(r["codigo"], "PS-100")
        fer.executar(ctx, "consultar_pedido", {"codigo": "PS-999"})
        consulta_, recusa = self.eventos(ctx)
        self.assertEqual((consulta_["tipo"], consulta_["dados"]),
                         ("CONSULTA", {"ferramenta": "consultar_pedido", "entrada": {"codigo": "PS-100"},
                                       "resultado": r}))
        self.assertEqual((recusa["tipo"], recusa["texto"]), ("RECUSA", "pedido nao pertence a este grupo"))

    def test_ferramenta_desconhecida(self):
        self.assertEqual(fer.executar(self.ctx(), "apagar_tudo", {}), {"recusado": "ferramenta desconhecida"})

    def test_acompanhamento_so_aceita_consulta_e_encerramento(self):
        ctx = replace(self.ctx(), gatilho=fer.MOTIVO_ACOMPANHAR + ": a equipe respondeu ha 30 minutos")
        antes = self.caso(ctx)
        for f in fer.ACOES:
            if f["name"] != "encerrar_caso":
                with self.subTest(f["name"]):
                    self.assertIn("em silencio", fer.executar(ctx, f["name"], {})["recusado"])
        self.assertEqual((self.caso(ctx), self.enviados, self.vencidos(600)), (antes, [], []))
        self.assertEqual(fer.executar(ctx, "consultar_pedido", {"codigo": "PS-100"})["codigo"], "PS-100")
        self.assertEqual(fer.executar(ctx, "encerrar_caso", {"desfecho": "RESOLVIDO"}), {"ok": True})

    def test_caso_encerrado_so_aceita_consulta(self):
        ctx = self.ctx()
        fer.executar(ctx, "encerrar_caso", {"desfecho": "RESOLVIDO"})
        antes = self.caso(ctx)
        for f in fer.ACOES:
            with self.subTest(f["name"]):
                self.assertEqual(fer.executar(ctx, f["name"], {}), {"recusado": "o caso ja esta encerrado"})
        self.assertEqual((self.caso(ctx), self.enviados, self.vencidos(600)), (antes, [], []))
        self.assertEqual(len(self.eventos(ctx, "RECUSA")), len(fer.ACOES))
        self.assertNotIn("recusado", fer.executar(ctx, "consultar_rota", {"dia": "HOJE"}))

    def test_cada_ferramenta_ve_o_caso_como_a_anterior_deixou(self):
        ctx = self.ctx()
        fer.executar(ctx, "dar_ordem_final", {
            "ordem": "ENTREGAR_NA_PORTARIA", "base": "REGRA", "citacao": "", "regra": 3, "minutos": -1,
            "texto": "Pode entregar na portaria."})
        self.assertEqual(fer.executar(ctx, "encerrar_caso", {"desfecho": "x"}),
                         {"recusado": "falta informar o embarcador"})

    def test_teto_de_mensagens_manda_o_caso_ao_tratativas_uma_vez(self):
        ctx = self.ctx(envio_real=True)
        for _ in range(6):
            fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"}); ctx = self.recarregar(ctx)
        self.assertIn("recusado", fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"}))
        self.assertIn("recusado", fer.executar(self.recarregar(ctx), "enviar_ao_motorista", {"texto": "oi"}))
        self.assertEqual(sum(1 for g, _, _ in self.enviados if g == "TRAT@g.us"), 1)

    def test_teto_avisa_de_novo_se_estourar_depois_de_mensagem_nova(self):
        self.config["assistente_whatsapp"]["teto_mensagens_caso"] = 1
        ctx = self.ctx()
        for _ in range(2):
            casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="MOTORISTA", texto="oi")
            for _ in range(3):
                fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"})
        self.assertEqual([g for g, _, _ in self.enviados], [MOTORISTA, TRATATIVAS] * 2)

    def test_teto_vazio_no_config_usa_o_padrao(self):
        self.config["assistente_whatsapp"]["teto_mensagens_caso"] = None
        ctx = self.ctx()
        for _ in range(fer.TETO_MENSAGENS):
            self.assertEqual(fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"}), {"ok": True})
        self.assertIn("teto", fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"})["recusado"])

    def test_fala_que_pode_ser_de_outro_caso_nao_zera_o_teto_nem_repete_o_aviso(self):
        self.config["assistente_whatsapp"]["teto_mensagens_caso"] = 1
        ctx = self.ctx()
        fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"})
        for marca in ("possivel_resposta", "varios_casos"):
            casos.registrar_evento(self.conn, ctx.caso["id"], "MENSAGEM", T0, papel="EMBARCADOR", texto="ok",
                                   dados={marca: True})
            self.assertIn("teto", fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"})["recusado"])
        self.assertEqual([g for g, _, _ in self.enviados], [MOTORISTA, TRATATIVAS])

    def test_aviso_automatico_do_teto_nao_conta_como_informar_o_embarcador(self):
        self.config["assistente_whatsapp"]["teto_mensagens_caso"] = 1
        ctx = self.ctx(grupo_embarcador_id=None)
        fer.dar_ordem_final(ctx, "ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1, "Pode entregar na portaria.")
        fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"})
        self.assertEqual(self.enviados[-1][0], TRATATIVAS)
        self.assertEqual(self.caso(ctx)["pendente_informar_embarcador"], 1)

    def test_teto_nao_barra_a_cobranca_agendada_e_barra_o_resto(self):
        self.config["assistente_whatsapp"]["teto_mensagens_caso"] = 1
        ctx = self.ctx_com_aviso(minutos_atras=7)
        fer.enviar_ao_motorista(ctx, "Estou vendo.")
        ctx.gatilho = fer.GATILHO_COBRANCA
        cobrar = ("enviar_ao_embarcador", {"texto": "Alguma posição?", "situacao": "OUTRA"})
        self.assertIn("teto", fer.executar(ctx, "enviar_ao_motorista", {"texto": "oi"})["recusado"])
        self.assertNotIn("recusado", fer.executar(ctx, *cobrar))
        self.assertEqual((self.enviados[-1][0], self.caso(ctx)["cobrancas"]), (EMBARCADOR, 1))
        self.assertIn("teto", fer.executar(ctx, *cobrar)["recusado"])   # a segunda da rodada nao e cobranca

    def test_excecao_na_ferramenta_vira_erro_sem_texto(self):
        with self.assertLogs(fer.logger, "WARNING"):
            r = fer.executar(self.ctx_que_explode(), "consultar_rota", {"dia": "HOJE"})
        self.assertEqual(r, {"recusado": "erro interno"})

    def test_erro_guarda_so_o_tipo_e_desfaz_o_que_ficou_pela_metade(self):
        ctx = self.ctx()

        def quebra(ctx):
            ctx.conn.execute("UPDATE assistente_casos SET desfecho = 'pela metade'")
            raise ValueError("11988887777")
        with mock.patch.dict(fer._FUNCOES, {"consultar_ofertas": quebra}), self.assertLogs(fer.logger, "WARNING") as log:
            fer.executar(ctx, "consultar_ofertas", {})
        evento, = self.eventos(ctx)
        self.assertEqual((evento["tipo"], evento["texto"]), ("ERRO", "ValueError"))
        self.assertNotIn("11988887777", str(evento) + str(log.output))
        self.assertIsNone(self.caso(ctx)["desfecho"])


if __name__ == "__main__":
    unittest.main()

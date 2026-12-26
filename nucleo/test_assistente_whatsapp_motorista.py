# -*- coding: utf-8 -*-
"""
test_assistente_whatsapp_motorista.py

Entrada do motorista por texto no assistente do WhatsApp (Hugo, 25/12/2026). SQLite
temporario; interprete, avisar e janela sao duplos e o acionar e o de verdade, anotado.
Nenhuma rede.
    py -3.11 -m unittest nucleo.test_assistente_whatsapp_motorista -v
"""
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

import chamados as ch  # noqa: E402  (portal_cliente/chamados.py)
import notificar_whatsapp  # noqa: E402
from nucleo import assistente_motorista as am, assistente_whatsapp as aw, banco, rotas  # noqa: E402
from nucleo import espera_cliente as ec, grupos_embarcadores as ge  # noqa: E402
from nucleo import interprete_whatsapp as iw, ouvidos_whatsapp as ov  # noqa: E402

AGORA = datetime(2026, 12, 25, 10, 0, 0)
GRUPO, GRUPO_EMB, AGENT, CPF = "mot@g.us", "emb@g.us", 4242, "12345678901"
TELEFONE, EQUIPE = "5511999990000", "5511888880000"
CONFIG = {"espera_cliente": {"ativo": True, "forcar_destino_whatsapp": ""},
          "assistente_whatsapp": {"ativo": True, "numeros_equipe": [EQUIPE]}}


def _parada(ordem, codigo, destinatario, endereco):
    return {"ordem": ordem, "codigo": codigo, "titulo": destinatario, "destinatario_nome": destinatario,
            "endereco": endereco, "latitude": -23.5, "longitude": -46.6, "volume_caixas": 1}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        db = Path(self._tmp.name) / "t.db"
        for alvo, nome, valor in ((banco, "DB_PATH", db), (ch, "DB_PATH", db),
                                  (ch, "em_segundo_plano", lambda *a, **k: None)):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"})
        env.start()
        self.addCleanup(env.stop)
        ch.conectar().close()
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        hoje = date.today().isoformat()
        rotas.materializar_rascunho({
            "id": 1, "data_alvo": hoje, "nome": "Planejamento - #1", "agent_id": AGENT, "motorista_nome": "João",
            "start_at": f"{hoje} 07:00:00", "km_estimado": 10.0, "status": "RASCUNHO",
            "paradas": [_parada(1, "PS-100", "MERCADO CENTRAL", "Rua A, 1"),
                        _parada(2, "PS-200", "PADARIA SOL", "Rua B, 2")]}, banco.PROVEDOR_APP, conn=self.conn)
        rota_id = self.conn.execute("SELECT id FROM nucleo_rotas").fetchone()["id"]
        self.conn.execute("UPDATE nucleo_rotas SET status = ?", (banco.ROTA_EM_ROTA,))
        self.conn.execute("UPDATE nucleo_paradas SET sender_id = 11, remetente_nome = 'EMBARCADOR X'")
        self.conn.commit()
        ge.garantir_tabela(self.conn)
        ge.confirmar(self.conn, 11, GRUPO_EMB, "Embarcador X", "hugo")
        self.p1, self.p2 = [r["id"] for r in self.conn.execute("SELECT id FROM nucleo_paradas ORDER BY ordem")]
        self.grupo = {"grupo_id": GRUPO, "grupo_nome": "João", "agent_id": AGENT, "rota_id": rota_id,
                      "telefones": {"1199990000"}, "motorista": {"cpf": CPF, "nome": "João", "agent_id": AGENT}}
        self.ficha = {"ajuda": True, "parada_id": self.p1, "motivo": "fechado", "pergunta": ""}
        self.interpretados, self.avisos, self.acionados, self.historico = [], [], [], []
        self.logistica = []
        self._n = 0

    # duplos -------------------------------------------------------------------
    def _interprete(self, textos, paradas, config):
        self.assertFalse(self.conn.in_transaction)
        self.interpretados.append((textos, paradas))
        if isinstance(self.ficha, Exception):
            raise self.ficha
        return self.ficha

    def _avisar(self, assinatura, grupo_id, grupo_nome, texto, config):
        self.assertFalse(self.conn.in_transaction)
        self.avisos.append((assinatura, grupo_id, texto))
        return "enviado"

    def _janela(self, conn, cfg_openwa, grupo_id, desde):
        self.assertFalse(conn.in_transaction)
        return [m for m in self.historico if m["quando"] >= desde]

    def _acionar(self, conn, chamado, motorista, parada, motivo, config, **kw):
        self.acionados.append(dict(kw, chamado=chamado, parada_id=parada["id"], motivo=motivo))
        return am.acionar_espera(conn, chamado, motorista, parada, motivo, config, **kw)

    def _avisar_logistica(self, conn, chamado, config, novo=False):
        self.assertFalse(conn.in_transaction)
        self.logistica.append((chamado["id"], chamado["status"], novo))

    # ajudantes ----------------------------------------------------------------
    def msg(self, texto="o cliente está fechado", de=TELEFONE, tipo="texto", quando=AGORA):
        self._n += 1
        m = {"wa_id": f"W{self._n}", "grupo_id": GRUPO, "autor": f"{de}@c.us", "de": de, "nome": "Fulano",
             "texto": texto if tipo == "texto" else "", "tipo": tipo, "quando": quando, "citada": ""}
        self.historico.append(m)
        return m

    def tratar(self, *novas, agora=AGORA, **kw):
        return aw.tratar_motorista(self.conn, self.grupo, list(novas), CONFIG, agora, **{
            "interprete": self._interprete, "avisar": self._avisar, "janela": self._janela,
            "acionar": self._acionar, "avisar_logistica": self._avisar_logistica, **kw})

    def registros(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM ouvidos_mensagens ORDER BY id")]

    def chamados(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM portal_chamados ORDER BY id")]

    def falas(self, chamado_id):
        return [m["texto"] for m in ch.mensagens(self.conn, chamado_id) if m["origem"] == ch.ORIGEM_CLIENTE]

    def esperas(self):
        ec.garantir_tabelas(self.conn)
        return [dict(r) for r in self.conn.execute("SELECT * FROM esperas_cliente ORDER BY id")]


class TestRemetente(Base):
    def test_remetente_que_nao_e_o_motorista_e_ignorado_sem_guardar_texto(self):
        self.assertEqual(self.tratar(self.msg(de="5511777770000")), {"IGNORADA_REMETENTE": 1})
        r = self.registros()[0]
        self.assertEqual((r["tratamento"], r["texto"]), ("IGNORADA_REMETENTE", None))
        self.assertTrue(r["motivo"])
        self.assertEqual((self.interpretados, self.avisos, self.chamados()), ([], [], []))

    def test_remetente_sem_telefone_conta_separado(self):
        self.assertEqual(self.tratar(self.msg(de="")), {"REMETENTE_SEM_TELEFONE": 1})
        self.assertEqual(self.registros()[0]["texto"], None)
        self.assertEqual((self.interpretados, self.avisos, self.chamados()), ([], [], []))

    def test_mensagem_da_equipe_e_ignorada(self):
        self.assertEqual(self.tratar(self.msg(de=EQUIPE)), {"EQUIPE": 1})
        self.assertEqual(self.registros()[0]["texto"], None)
        self.assertEqual((self.interpretados, self.avisos, self.chamados()), ([], [], []))

    def test_foto_do_motorista_fica_registrada_e_nada_acontece(self):
        self.assertEqual(self.tratar(self.msg(tipo="outro")), {"SEM_TEXTO": 1})
        self.assertEqual((self.interpretados, self.avisos), ([], []))

    def test_mensagem_ja_tratada_nao_e_tratada_de_novo(self):
        m = self.msg()
        self.tratar(m)
        self.assertEqual(self.tratar(m), {})
        self.assertEqual((len(self.interpretados), len(self.acionados)), (1, 1))


class TestAcionamento(Base):
    def test_nao_e_ajuda_nao_faz_nada(self):
        self.ficha = dict(self.ficha, ajuda=False)
        self.assertEqual(self.tratar(self.msg("bom dia")), {"NAO_E_AJUDA": 1})
        self.assertEqual((self.acionados, self.avisos, self.chamados()), ([], [], []))
        self.assertIsNone(self.registros()[0]["texto"])

    def test_motivo_que_aciona_abre_chamado_e_espera(self):
        self.assertEqual(self.tratar(self.msg()), {"ABRIU": 1})
        a = self.acionados[0]
        self.assertEqual((a["origem"], a["parada_id"], a["motivo"]), ("WHATSAPP", self.p1, "fechado"))
        c = self.chamados()[0]
        self.assertEqual((c["origem"], c["tipo"], c["motorista_cpf"], c["parada_id"], c["rota_id"]),
                         ("whatsapp", ch.TIPO_MOTORISTA, CPF, self.p1, self.grupo["rota_id"]))
        self.assertEqual(self.falas(c["id"]), ["o cliente está fechado"])
        r, e = self.registros()[0], self.esperas()[0]
        self.assertEqual((r["tratamento"], r["texto"], r["espera_id"]), ("ABRIU", "o cliente está fechado", e["id"]))
        self.assertEqual(self.avisos, [])   # o aviso de abertura sai pelo espera_cliente_avisos

    def test_duvida_leva_a_pergunta_neutra(self):
        self.ficha = dict(self.ficha, motivo="duvida", pergunta="Pode deixar na portaria?")
        self.assertEqual(self.tratar(self.msg("posso deixar na portaria?")), {"ABRIU": 1})
        self.assertEqual(self.acionados[0]["pergunta"], "Pode deixar na portaria?")
        self.assertEqual(self.esperas()[0]["pergunta"], "Pode deixar na portaria?")

    def test_duvida_sem_grupo_do_embarcador_vai_para_logistica(self):
        self.conn.execute("DELETE FROM embarcadores_grupos_whatsapp")
        self.conn.commit()
        self.ficha = dict(self.ficha, motivo="duvida", pergunta="Pode deixar na portaria?")
        self.assertEqual(self.tratar(self.msg()), {"PARA_LOGISTICA": 1})
        self.assertEqual((self.acionados, self.esperas()), ([], []))
        self.assertEqual(self.registros()[0]["motivo"], "dúvida e o embarcador não tem grupo")

    def test_dois_textos_na_rodada_uma_chamada_ao_interprete(self):
        self.assertEqual(self.tratar(self.msg("cheguei"), self.msg("está fechado")), {"ABRIU": 2})
        self.assertEqual([t for t, _ in self.interpretados], [["cheguei", "está fechado"]])
        self.assertEqual([r["tratamento"] for r in self.registros()], ["ABRIU", "ABRIU"])
        self.assertEqual(self.falas(self.chamados()[0]["id"]), ["cheguei\nestá fechado"])

    def test_mensagens_em_sequencia_um_acionamento(self):
        resultados = [self.tratar(self.msg(t, quando=AGORA + timedelta(minutes=i)),
                                  agora=AGORA + timedelta(minutes=i))
                      for i, t in enumerate(("um", "dois", "três"))]
        self.assertEqual(resultados, [{"ABRIU": 1}, {"ANDAMENTO": 1}, {"ANDAMENTO": 1}])
        self.assertEqual(self.interpretados[2][0], ["um", "dois", "três"])
        self.assertEqual((len(self.esperas()), len(self.chamados())), (1, 1))
        espera = self.esperas()[0]["id"]
        self.assertEqual([(a, g, t) for a, g, t in self.avisos],
                         [(f"andamento:{espera}", GRUPO, self.avisos[0][2])] * 2)
        self.assertIn("Estamos acionando", self.avisos[0][2])
        self.assertEqual([r["texto"] for r in self.registros()], ["um", None, None])

    def test_janela_so_com_os_textos_do_motorista_sem_repetir(self):
        self.msg("antiga", quando=AGORA - timedelta(minutes=11))
        self.msg("antes", quando=AGORA - timedelta(minutes=3))
        self.msg("da equipe", de=EQUIPE, quando=AGORA - timedelta(minutes=2))
        self.msg(tipo="audio", quando=AGORA - timedelta(minutes=1))
        self.tratar(self.msg("agora"))
        self.assertEqual(self.interpretados[0][0], ["antes", "agora"])
        self.assertEqual([p["id"] for p in self.interpretados[0][1]], [self.p1, self.p2])

    def _pergunta_e_encerra(self, motivo):
        self.ficha = dict(self.ficha, motivo="duvida", pergunta="Pode deixar na portaria?")
        self.msg("cheguei", quando=AGORA - timedelta(minutes=1))
        self.assertEqual(self.tratar(self.msg("posso deixar na portaria?")), {"ABRIU": 1})
        ec.encerrar(self.conn, self.esperas()[0]["id"], motivo, AGORA + timedelta(minutes=2))
        if motivo == "BAIXA":
            self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE' WHERE id = ?", (self.p1,))
            self.conn.commit()

        def interprete(textos, paradas, config):   # quem ainda ve a pergunta antiga acha que e ajuda
            self.interpretados.append((textos, paradas))
            return dict(self.ficha, ajuda=any("portaria" in t for t in textos),
                        parada_id=self.p1 if self.p1 in [p["id"] for p in paradas] else None)

        depois = AGORA + timedelta(minutes=4)
        r = self.tratar(self.msg("ok obrigado", quando=depois), agora=depois, interprete=interprete)
        self.assertEqual(self.interpretados[-1][0], ["ok obrigado"])
        self.assertEqual((r, len(self.esperas()), self.avisos), ({"NAO_E_AJUDA": 1}, 1, []))

    def test_duvida_respondida_nao_volta_no_contexto(self):
        self._pergunta_e_encerra("RESPONDIDA")

    def test_parada_baixada_nao_volta_no_contexto(self):
        self._pergunta_e_encerra("BAIXA")

    def test_acionamento_vivo_continua_no_contexto(self):
        self.tratar(self.msg("um"))
        depois = AGORA + timedelta(minutes=1)
        self.tratar(self.msg("dois", quando=depois), agora=depois)
        self.assertEqual(self.interpretados[-1][0], ["um", "dois"])

    def test_gateway_fora_na_janela_usa_os_textos_novos(self):
        self.msg("antes", quando=AGORA - timedelta(minutes=3))
        self.assertEqual(self.tratar(self.msg("agora"), janela=lambda *a: None), {"ABRIU": 1})
        self.assertEqual(self.interpretados[0][0], ["agora"])

    def test_tres_rodadas_o_chamado_criado_tem_as_tres_mensagens(self):
        for minuto, texto, ajuda in ((0, "cheguei", False), (1, "toquei a campainha", False), (2, "fechado", True)):
            self.ficha = dict(self.ficha, ajuda=ajuda)
            quando = AGORA + timedelta(minutes=minuto)
            self.tratar(self.msg(texto, quando=quando), agora=quando)
        self.assertEqual(self.falas(self.chamados()[0]["id"]), ["cheguei\ntoquei a campainha\nfechado"])

    def test_reutiliza_chamado_aberto_da_parada(self):
        c = ch.criar_chamado(self.conn, {"tipo": ch.TIPO_MOTORISTA, "cpf": CPF, "nome": "João", "agent_id": AGENT},
                             origem="chat", status=ch.STATUS_COM_ASSISTENTE)
        ch.atualizar_chamado(self.conn, c["id"], parada_id=self.p1)
        self.tratar(self.msg())
        self.assertEqual([x["id"] for x in self.chamados()], [c["id"]])
        self.assertEqual(self.esperas()[0]["chamado_id"], c["id"])

    def test_erro_ao_acionar_vai_para_logistica(self):
        def recusa(*a, **k):
            raise ec.ErroEspera("parada inexistente")

        self.assertEqual(self.tratar(self.msg(), acionar=recusa), {"PARA_LOGISTICA": 1})
        self.assertIn("parada inexistente", self.registros()[0]["motivo"])
        self.assertEqual(self.chamados()[0]["status"], ch.STATUS_AGUARDANDO_FL)
        self.assertEqual(self.falas(self.chamados()[0]["id"]), ["o cliente está fechado"])

    def test_acionar_que_nao_abriu_a_espera_vai_para_logistica(self):
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE' WHERE id = ?", (self.p1,))
        self.conn.commit()
        parada = dict(self.conn.execute("SELECT * FROM nucleo_paradas WHERE id = ?", (self.p1,)).fetchone())
        with mock.patch.object(aw, "_paradas_abertas", return_value=[parada]), \
                self.assertLogs("nucleo.assistente_motorista", "WARNING"):   # baixada no meio da rodada
            self.assertEqual(self.tratar(self.msg()), {"PARA_LOGISTICA": 1})
        self.assertIn("parada ja baixada", self.registros()[0]["motivo"])
        self.assertEqual(self.esperas(), [])


class TestLogistica(Base):
    def test_motivo_que_nao_aciona_vai_para_a_fila_e_avisa_o_motorista(self):
        self.ficha = dict(self.ficha, motivo="produto")
        self.assertEqual(self.tratar(self.msg("caixa avariada")), {"PARA_LOGISTICA": 1})
        c = self.chamados()[0]
        self.assertEqual((c["status"], c["origem"]), (ch.STATUS_AGUARDANDO_FL, "whatsapp"))
        self.assertEqual(self.falas(c["id"]), ["caixa avariada"])
        self.assertEqual(self.avisos, [(f"logistica:{c['id']}", GRUPO, aw.TEXTO_LOGISTICA)])
        self.assertEqual((self.acionados, self.registros()[0]["texto"]), ([], None))

    def test_pergunta_vetada_vai_para_a_logistica_com_o_contexto(self):
        for parada_id in (self.p1, None):   # sem parada tambem: nada de "qual pedido?"
            with self.subTest(parada_id=parada_id):
                self.avisos.clear()
                self.ficha = dict(self.ficha, parada_id=parada_id, motivo="duvida", pergunta=iw.PERGUNTA_NEUTRA)
                self.historico.clear()
                self.msg("cheguei", quando=AGORA - timedelta(minutes=1))
                self.assertEqual(self.tratar(self.msg("tem taxa de descarga?")), {"PARA_LOGISTICA": 1})
                c = self.chamados()[-1]
                self.assertEqual((c["status"], c["parada_id"]), (ch.STATUS_AGUARDANDO_FL, parada_id))
                self.assertEqual(self.falas(c["id"]), ["cheguei\ntem taxa de descarga?"])
                self.assertEqual(self.avisos, [(f"logistica:{c['id']}", GRUPO, aw.TEXTO_LOGISTICA)])
        self.assertEqual((self.acionados, self.esperas()), ([], []))
        self.assertIsNone(ov.pergunta_pendente(self.conn, GRUPO))

    def test_chamado_ja_com_atendente_nao_volta_para_a_fila(self):
        self.ficha = dict(self.ficha, motivo="produto")
        self.tratar(self.msg("caixa avariada"))
        c = self.chamados()[0]
        ch.atualizar_chamado(self.conn, c["id"], status=ch.STATUS_EM_ATENDIMENTO)
        self.tratar(self.msg("mais uma"))
        self.assertEqual([x["status"] for x in self.chamados()], [ch.STATUS_EM_ATENDIMENTO])

    def test_falha_da_ia_vai_para_logistica_com_o_texto(self):
        self.ficha = iw.ErroInterprete("falha ao interpretar (Timeout)")
        with self.assertLogs("nucleo.assistente_whatsapp", "INFO") as logs:
            self.assertEqual(self.tratar(self.msg("segredo do motorista")), {"FALHA_IA": 1})
        self.assertNotIn("segredo", "\n".join(logs.output))
        self.assertNotIn(TELEFONE, "\n".join(logs.output))
        self.assertEqual(self.falas(self.chamados()[0]["id"]), ["segredo do motorista"])
        self.assertEqual(self.avisos[0][2], aw.TEXTO_LOGISTICA)


class TestAvisoALogistica(Base):
    def setUp(self):
        super().setUp()
        self.ficha = dict(self.ficha, motivo="produto")

    def test_passo_8_avisa_a_logistica_uma_vez_por_chamado(self):
        self.tratar(self.msg("caixa avariada"))
        self.tratar(self.msg("duas caixas"))
        c = self.chamados()[0]["id"]
        self.assertEqual(self.logistica, [(c, ch.STATUS_AGUARDANDO_FL, True)])

    def test_com_atendente_online_nao_manda_email(self):
        ch.gravar_status_atendente(self.conn, "hugo", "Hugo", "ONLINE")
        dentro = {"dentro": True, "motivo": None, "volta_em": ""}
        with mock.patch.object(ch, "situacao_horario", return_value=dentro):
            self.tratar(self.msg("caixa avariada"))
        self.assertEqual(self.chamados()[0]["status"], ch.STATUS_NA_FILA)
        self.assertEqual(self.logistica, [])

    def test_aviso_padrao_e_o_email_do_chat_do_app(self):
        fundo = []
        with mock.patch.object(ch, "em_segundo_plano", lambda fn, *a, **k: fundo.append((fn, a, k))):
            aw.tratar_motorista(self.conn, self.grupo, [self.msg("caixa avariada")], CONFIG, AGORA,
                                interprete=self._interprete, avisar=self._avisar, janela=self._janela)
        [(fn, (chamado, mensagem, config), extra)] = fundo
        self.assertEqual((fn, chamado["id"], mensagem["texto"], config, extra),
                         (ch.email_para_atendimento, self.chamados()[0]["id"], "caixa avariada", CONFIG,
                          {"novo": True}))

    def test_motivo_que_nao_aciona_sem_parada_vai_direto_para_logistica(self):
        self.ficha = dict(self.ficha, parada_id=None)
        self.assertEqual(self.tratar(self.msg("pneu furou")), {"PARA_LOGISTICA": 1})
        c = self.chamados()[0]
        self.assertIsNone(c["parada_id"])
        self.assertEqual(self.falas(c["id"]), ["pneu furou"])
        self.assertIsNone(ov.pergunta_pendente(self.conn, GRUPO))
        self.assertEqual([a for a, _, _ in self.avisos], [f"logistica:{c['id']}"])


class TestQualParada(Base):
    def setUp(self):
        super().setUp()
        self.ficha = dict(self.ficha, parada_id=None)

    def test_parada_desconhecida_pergunta_uma_vez(self):
        self.assertEqual(self.tratar(self.msg()), {"PERGUNTOU_PARADA": 1})
        self.assertEqual(self.tratar(self.msg("e aí?")), {"PERGUNTOU_PARADA": 1})
        self.assertEqual(self.avisos, [(f"parada:{GRUPO}:1000", GRUPO,
                                        "Sobre qual pedido? Responda com o número:\n"
                                        "1. PS-100 · MERCADO CENTRAL\n2. PS-200 · PADARIA SOL")])
        self.assertIsNone(self.registros()[0]["texto"])

    def test_resposta_com_numero_abre_a_parada_escolhida(self):
        self.ficha = dict(self.ficha, motivo="duvida", pergunta="Pode deixar na portaria?")
        self.tratar(self.msg())
        depois = AGORA + timedelta(minutes=2)
        self.assertEqual(self.tratar(self.msg(" 2. ", quando=depois), agora=depois), {"ABRIU": 1})
        a = self.acionados[0]
        self.assertEqual((a["parada_id"], a["motivo"], a["pergunta"]), (self.p2, "duvida", "Pode deixar na portaria?"))
        self.assertEqual(len(self.interpretados), 1)
        self.assertIsNone(ov.pergunta_pendente(self.conn, GRUPO))
        self.assertEqual(self.falas(self.chamados()[0]["id"]), ["o cliente está fechado\n 2."])

    def test_numero_fora_da_lista_passa_pelo_interprete_sem_perguntar_de_novo(self):
        self.tratar(self.msg())
        self.assertEqual(self.tratar(self.msg("7")), {"PERGUNTOU_PARADA": 1})
        self.assertEqual((len(self.interpretados), len(self.avisos)), (2, 1))

    def test_falha_da_ia_com_pergunta_pendente_nao_vence_depois(self):
        self.tratar(self.msg())
        self.ficha = iw.ErroInterprete("falha ao interpretar (Timeout)")
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.assertEqual(self.tratar(self.msg("não sei")), {"FALHA_IA": 1})
        self.assertEqual(self.tratar(agora=AGORA + timedelta(minutes=6)), {})

    def test_pergunta_sem_resposta_em_5_min_vai_para_logistica(self):
        self.tratar(self.msg())
        self.assertEqual(self.tratar(agora=AGORA + timedelta(minutes=5)), {})
        self.assertEqual(self.tratar(agora=AGORA + timedelta(minutes=6)), {"PARA_LOGISTICA": 1})
        c = self.chamados()[0]
        self.assertEqual((c["status"], c["parada_id"]), (ch.STATUS_AGUARDANDO_FL, None))
        self.assertEqual(self.falas(c["id"]), ["o cliente está fechado"])
        self.assertTrue(any("não disse qual pedido" in m["texto"] for m in ch.mensagens(self.conn, c["id"])))
        self.assertEqual(self.avisos[-1][2], aw.TEXTO_LOGISTICA)
        self.assertIsNone(ov.pergunta_pendente(self.conn, GRUPO))
        self.assertEqual(self.tratar(agora=AGORA + timedelta(minutes=7)), {})

    def test_pergunta_de_outra_rota_e_apagada_e_ignorada(self):
        ov.guardar_pergunta(self.conn, GRUPO, AGENT, self.grupo["rota_id"] + 1, [self.p2, self.p1], "fechado", "",
                            AGORA - timedelta(minutes=30))
        self.ficha = dict(self.ficha, ajuda=False)
        self.assertEqual(self.tratar(), {})
        self.assertIsNone(ov.pergunta_pendente(self.conn, GRUPO))
        self.assertEqual(self.tratar(self.msg("1")), {"NAO_E_AJUDA": 1})
        self.assertEqual((self.acionados, self.chamados(), self.avisos), ([], [], []))

    def test_resposta_dentro_do_prazo_lida_depois_ainda_vale(self):
        self.tratar(self.msg())
        resposta = self.msg("1", quando=AGORA + timedelta(minutes=4))
        self.assertEqual(self.tratar(resposta, agora=AGORA + timedelta(minutes=6)), {"ABRIU": 1})


class TestAssinatura(Base):
    def test_mensagens_ao_motorista_saem_assinadas(self):
        config = dict(CONFIG, whatsapp_notificacoes={"ativo": True, "base_url": "http://gateway.invalid",
                                                     "api_key": "x", "sessao": "s"})
        with mock.patch.object(notificar_whatsapp, "despachar", return_value="enviado") as d:
            for msg, ficha in ((self.msg(tipo="audio"), {}), (self.msg("caixa avariada"), {"motivo": "produto"}),
                               (self.msg("fechado"), {"parada_id": None})):
                self.ficha = dict(self.ficha, **ficha, **({} if "motivo" in ficha else {"motivo": "fechado"}))
                aw.tratar_motorista(self.conn, self.grupo, [msg], config, AGORA, interprete=self._interprete,
                                    janela=self._janela, avisar_logistica=self._avisar_logistica)
        textos = [c.args[3] for c in d.call_args_list]
        fim = "\n\n_Assistente Fresh Log_"
        self.assertEqual(textos[:2], [aw.TEXTO_AUDIO + fim, aw.TEXTO_LOGISTICA + fim])
        self.assertTrue(textos[2].startswith("Sobre qual pedido?") and textos[2].endswith("PADARIA SOL" + fim), textos[2])


class TestAudio(Base):
    def test_audio_responde_no_maximo_uma_vez_por_hora(self):
        def audio(minutos):
            quando = AGORA + timedelta(minutes=minutos)
            return self.tratar(self.msg(tipo="audio", quando=quando), agora=quando)

        for minutos in (0, 30, 59):
            self.assertEqual(audio(minutos), {"AUDIO": 1})
        self.assertEqual(self.avisos, [(f"audio:{GRUPO}:2026122510", GRUPO, aw.TEXTO_AUDIO)])
        audio(61)   # o ultimo RESPONDIDO foi ha 61 min, mesmo com outros audios no meio
        self.assertEqual([a for a, _, _ in self.avisos], [f"audio:{GRUPO}:2026122510", f"audio:{GRUPO}:2026122511"])
        self.assertEqual(self.interpretados, [])

    def test_audio_sem_resposta_enviada_tenta_de_novo_no_proximo(self):
        for n, situacao in enumerate(("falhou", "desligado", "nao_enviado", "enviado", "enviado")):
            def avisar(*a, situacao=situacao):
                self._avisar(*a)
                return situacao

            quando = AGORA + timedelta(minutes=n)
            self.tratar(self.msg(tipo="audio", quando=quando), agora=quando, avisar=avisar)
        self.assertEqual(len(self.avisos), 4)   # o quinto ja tem resposta enviada ha menos de 1 hora


if __name__ == "__main__":
    unittest.main()

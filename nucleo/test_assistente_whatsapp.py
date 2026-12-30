# -*- coding: utf-8 -*-
"""
test_assistente_whatsapp.py

Rotina do assistente do WhatsApp: leitura dos grupos, separacao por caso, quando o agente e acordado, lembretes,
encerramento e o caminho do envio real. Gateway, IA e envio falsos; numeros inventados; nenhuma rede, nenhum
config de verdade. O banco e o de test_ferramentas_acao.
    py -3.11 -m unittest nucleo.test_assistente_whatsapp -v
"""
import contextlib
import io
import json
import sqlite3
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import integracao_openwa
import notificar_whatsapp
from nucleo import assistente_whatsapp as aw, banco, casos_whatsapp as casos, espera_cliente as ec
from nucleo import ferramentas_assistente as fer, grupos_motoristas as gm, ouvidos_whatsapp as ouvidos
from nucleo import test_agente_whatsapp as ia, test_ferramentas_acao as acao, test_ferramentas_consulta as consulta
from nucleo import travas_assistente as travas

T0 = acao.T0
usa, fim = ia.usa, ia.fim
ouvidos_grupos = ouvidos.grupos_lidos   # o de verdade, para quem o troca
EMB, TRAT = acao.EMBARCADOR, acao.TRATATIVAS
TEL_MOTORISTA, TEL_AJUDANTE, TEL_EQUIPE, TEL_EMB = "5511900000011", "5511900000012", "5511900000013", "5511900000014"
CPF_2, AGENT_2 = "98765432100", 5151


def _msg(texto, de, citada_id=None, **extra):
    m = {"body": texto, "author": f"{de}@c.us", "type": "text", "chatName": "Fulano", "direction": "incoming", **extra}
    if citada_id:
        m["metadata"] = {"quotedMessage": {"id": citada_id, "body": "x"}}
    return m


def msg_motorista(texto, **extra):
    return _msg(texto, TEL_MOTORISTA, **extra)


def msg_equipe(texto, **extra):
    return _msg(texto, TEL_EQUIPE, **extra)


def msg_emb(texto, **extra):
    return _msg(texto, TEL_EMB, **extra)


def msg_propria(texto, wa_id):
    return _msg(texto, "5511900000099", waMessageId=wa_id, direction="outgoing")


class Cliente:
    """IA falsa: a triagem sai de `itens` (listas em fila; a ultima se repete), o agente de `respostas`; acabou a
    fila, o agente termina com "ok"."""
    def __init__(self, conn):
        self.conn, self.itens, self.respostas, self.explode = conn, [], [], False
        self.chamadas, self.gatilhos, self.fichas = 0, [], []
        self.messages = SimpleNamespace(create=self._triar)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._agente))

    def _entrada(self):
        assert not self.conn.in_transaction, "IA chamada com transacao aberta"
        self.chamadas += 1

    def _triar(self, **pedido):
        self._entrada()
        if not self.itens:
            raise RuntimeError("triagem fora do ar")
        return ia.estruturado(self.itens.pop(0) if len(self.itens) > 1 else self.itens[0])

    def _agente(self, **pedido):
        self._entrada()
        if len(pedido["messages"]) == 1:
            ficha = pedido["messages"][0]["content"]
            self.fichas.append(ficha)
            self.gatilhos.append(json.loads(ficha.split("<motivo_da_chamada>\n")[1].split("\n</")[0]))
        if self.explode:
            raise RuntimeError("texto secreto 5511900000011")
        return self.respostas.pop(0) if self.respostas else fim("ok")

    def agente(self, respostas):
        self.respostas = list(respostas)

    def agente_explode(self):
        self.explode = True

    @property
    def chamadas_do_agente(self):
        return len(self.gatilhos)

    @property
    def ultimo_gatilho(self):
        return self.gatilhos[-1]


class Base(acao.Base):
    def setUp(self):
        super().setUp()
        self.cliente, self.brutas, self.envio_falha = Cliente(self.conn), {}, False
        self._n, self._montados = 0, []
        self._planilha, self.config = self.config, self._config   # a base guarda ali o dict de config
        self.conn.execute("UPDATE bd_motoristas SET TELEFONE_MOTORISTA = '(11) 90000-0011'")
        self._vincular(self.conn.execute("SELECT id FROM bd_motoristas").fetchone()[0], consulta.CPF, "João",
                       consulta.AGENT, "g-mot")

    def _vincular(self, bd_id, cpf, nome, agent_id, grupo_id):
        self.conn.execute("INSERT INTO motoristas (cpf, nome, pin_hash, pin_salt, agent_id) VALUES (?,?,'h','s',?)",
                          (cpf, nome, agent_id))
        self.conn.commit()
        gm.confirmar(self.conn, bd_id, grupo_id, f"FRESHLOG + {nome}", "nome", "hugo")

    def segundo_motorista(self):
        cur = self.conn.execute(
            "INSERT INTO bd_motoristas (AGENT_ID_VUUPT, NOME_MOTORISTA, CPF_MOTORISTA, TELEFONE_MOTORISTA, ATIVO, "
            "criado_em, atualizado_em) VALUES (?, 'Bia', ?, '(11) 90000-0011', 'SIM', 'x', 'x')", (AGENT_2, CPF_2))
        self._vincular(cur.lastrowid, CPF_2, "Bia", AGENT_2, "g-mot2")

    def _config(self, *, ativo=True, envio_real=False, espera_cliente=True, grupos_sombra=("g-mot", EMB, TRAT),
                forcar="", **assistente):
        tratativas = {"grupo_id": TRAT, "logistica": acao.LOGISTICA, "atendimento": acao.ATENDIMENTO}
        return {"complexidade_entrega": self._planilha["complexidade_entrega"], "espera_cliente": {"ativo": espera_cliente, "forcar_destino_whatsapp": forcar},
                "whatsapp_notificacoes": {"ativo": True, "base_url": "http://gateway.invalid", "api_key": "k",
                                          "sessao": "s", "intervalo_min_seg": 0},
                "assistente_whatsapp": {"ativo": ativo, "envio_real": envio_real, "numeros_equipe": [TEL_EQUIPE],
                                        "grupos_sombra": list(grupos_sombra), "tratativas": tratativas, **assistente}}

    # gateway, IA e envio --------------------------------------------------------
    def gateway(self, grupo_id, mensagens):
        """O que o grupo tem para ler (None = gateway fora). Ids m1, m2... e um segundo entre uma e outra."""
        if mensagens is None:
            self.brutas[grupo_id] = None
            return
        for m in mensagens:
            self._n += 1
            m.setdefault("waMessageId", f"m{self._n}")
            m.setdefault("timestamp", (T0 - timedelta(minutes=1) + timedelta(seconds=self._n)).timestamp())
            self.brutas.setdefault(grupo_id, []).append(m)

    def _listar(self, cfg, grupo_id, desde, **opcoes):
        brutas = self.brutas.get(grupo_id, [])
        return None if brutas is None else [m for m in brutas if m["timestamp"] >= desde.timestamp()]

    def _envio(self, grupo_id, texto, mencoes):
        self.assertFalse(self.conn.in_transaction, "envio com transacao aberta")
        if self.envio_falha:
            return False, None
        self.enviados.append((grupo_id, texto, mencoes))
        return True, f"WA{len(self.enviados)}"

    def falsos(self, agora=T0):
        return {"conn": self.conn, "agora": agora, "listar": self._listar, "cliente": self.cliente,
                "enviar": self._envio}

    def rodar(self, minutos=0, **config):
        """Os casos montados a mao (caso_aberto) passam a ser do modo desta rodada: caso do outro modo e encerrado
        no comeco dela (TestTrocaDeModo, que chama aw.rodar direto)."""
        if self._montados:
            self.conn.executemany("UPDATE assistente_casos SET simulado = ? WHERE id = ?",
                                  [(int(not config.get("envio_real")), caso) for caso in self._montados])
            self.conn.commit()
        return aw.rodar(self.config(**config), **self.falsos(T0 + timedelta(minutes=minutos)))

    def triagem(self, *rodadas):
        self.cliente.itens = list(rodadas)

    def triagem_nova(self, tipo, assunto, codigo=""):
        self.triagem([ia.item([str(n) for n in range(1, 30)], "NOVO", -1, tipo, assunto, codigo)])

    def triagem_caso(self, caso_id, codigo=""):
        self.triagem([ia.item([str(n) for n in range(1, 30)], "CASO", caso_id, codigo=codigo)])

    def triagem_ignora(self):
        self.triagem([ia.item([str(n) for n in range(1, 30)], "IGNORAR")])

    # casos ----------------------------------------------------------------------
    def caso_aberto(self, grupo_id, tipo="INTERNO", **campos):
        caso = casos.abrir(self.conn, tipo=tipo, grupo_id=grupo_id, assunto="local fechado", agora=T0, **campos)
        self._montados.append(caso)
        return caso

    def lidos_ate(self, minutos):
        """Os tres grupos lidos ate meio minuto antes: a rodada seguinte nao ve buraco de leitura."""
        for grupo in ("g-mot", EMB, TRAT):
            ouvidos.marcar_lido(self.conn, grupo, T0 + timedelta(minutes=minutos, seconds=-30))

    def ctx_real(self, caso_id):
        """Contexto de ferramenta, com envio real, do caso aberto no grupo do motorista."""
        grupo = {"grupo_id": "g-mot", "grupo_nome": "G", "papel": "MOTORISTA", "agent_ids": [consulta.AGENT],
                 "telefones": set(), "motorista": None, "sender_ids": []}
        return fer.Contexto(conn=self.conn, config=self.config(envio_real=True), caso=self.obter(caso_id), grupo=grupo,
                            agora=T0, envio_real=True, enviar=self._envio)

    def em_rota(self):
        self.conn.execute("UPDATE nucleo_rotas SET status = 'EM_ROTA' WHERE id = ?", (self.rota_hoje,))
        self.conn.commit()

    def parada_id(self, codigo="PS-100"):
        return self.conn.execute("SELECT id FROM nucleo_paradas WHERE codigo = ?", (codigo,)).fetchone()[0]

    def caso_de_parada_aberto(self, rota_em_andamento=True, **campos):
        if rota_em_andamento:
            self.em_rota()
        return self.caso_aberto("g-mot", "PARADA", **{
            "rota_id": self.rota_hoje, "parada_id": self.parada_id(), "codigo": "PS-100", "sender_id": 5,
            "grupo_embarcador_id": EMB, "agent_id": consulta.AGENT, **campos})

    def caso_aguardando_embarcador(self, aviso_ha_minutos, cobrancas=0, relogio="PADRAO",
                                   motivo=fer.MOTIVO_RELOGIO, **campos):
        caso = self.caso_de_parada_aberto()
        casos.atualizar(self.conn, caso, **{
            "situacao": "AGUARDANDO_EMBARCADOR", "relogio": relogio, "cobrancas": cobrancas,
            "primeiro_aviso_em": T0 - timedelta(minutes=aviso_ha_minutos), **campos})
        casos.agendar_lembrete(self.conn, caso, T0, motivo)
        ouvidos.marcar_lido(self.conn, EMB, T0 - timedelta(minutes=1))
        return caso

    def caso_com_pergunta_no_tratativas(self, wa_id):
        caso = self.caso_aberto("g-mot")
        casos.registrar_evento(self.conn, caso, "ACAO", T0, papel="ASSISTENTE", texto="Libero?", wa_id=wa_id)
        casos.atualizar(self.conn, caso, situacao="AGUARDANDO_EQUIPE")
        return caso

    def registrar_envio_do_sistema(self, wa_id):
        self.conn.execute(notificar_whatsapp._SCHEMA)
        self.conn.execute("INSERT INTO notificacoes_whatsapp (criado_em, origem, tipo, situacao, id_mensagem) "
                          "VALUES ('x', 'o', 't', 'enviado', ?)", (wa_id,))
        self.conn.commit()

    def obter(self, caso_id):
        return casos.obter(self.conn, caso_id)

    def do_tipo(self, caso_id, tipo):
        return [e for e in casos.eventos(self.conn, caso_id) if e["tipo"] == tipo]

    def pendentes(self, caso_id):
        return [(r["motivo"], r["quando"]) for r in self.conn.execute(
            "SELECT motivo, quando FROM assistente_lembretes WHERE caso_id = ? AND feito_em IS NULL ORDER BY id",
            (caso_id,))]

    def unico_caso(self):
        ids = [r[0] for r in self.conn.execute("SELECT id FROM assistente_casos")]
        self.assertEqual(len(ids), 1)
        return self.obter(ids[0])

    def registros(self):
        return {r["wa_id"]: r["tratamento"] for r in self.conn.execute("SELECT * FROM ouvidos_mensagens")}

    def cursores(self):
        ouvidos.garantir_tabelas(self.conn)
        return {r["grupo_id"]: r["ate"] for r in self.conn.execute("SELECT * FROM ouvidos_cursor")}


def _hora(minutos):
    return ec._txt(T0 + timedelta(minutes=minutos))


class TestDesligado(Base):
    def test_desligado_sem_a_chave(self):
        self.assertTrue(aw.rodar(self.config(ativo=False), conn=self.conn)["desligado"])

    def test_nao_depende_da_chave_da_espera_no_cliente(self):
        self.assertNotIn("desligado", aw.rodar(self.config(espera_cliente=False), **self.falsos()))

    def test_sem_gateway_nao_roda_nem_abre_o_banco(self):
        config = self.config()
        config["whatsapp_notificacoes"]["api_key"] = ""
        with mock.patch.object(banco, "conectar", side_effect=AssertionError("abriu o banco")):
            self.assertIn("gateway", aw.rodar(config)["motivo"])

    def test_sem_numeros_da_equipe_nao_roda_e_diz_o_motivo(self):
        for numeros in (None, [], [""]):
            with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
                self.assertIn("numeros_equipe", aw.rodar(self.config(numeros_equipe=numeros), conn=self.conn)["motivo"])

    def test_envio_real_sem_tratativas_configurado_nao_roda(self):
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            r = aw.rodar(self.config(envio_real=True, tratativas={}), conn=self.conn)
        self.assertIn("Tratativas", r["motivo"])

    def test_envio_real_diz_o_que_falta_no_tratativas(self):
        completo = {"grupo_id": TRAT, "logistica": acao.LOGISTICA, "atendimento": acao.ATENDIMENTO}
        for falta in completo:
            with self.subTest(falta), self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
                r = aw.rodar(self.config(envio_real=True, tratativas={**completo, falta: ""}), conn=self.conn)
                self.assertTrue(r["motivo"].endswith(f"sem {falta}"), r["motivo"])
        self.assertNotIn("desligado", self.rodar(tratativas={}))   # em sombra nao faz falta


class TestMensagens(Base):
    def test_cinco_mensagens_picadas_abrem_um_caso_e_chamam_o_agente_uma_vez(self):
        self.gateway("g-mot", [msg_motorista(t) for t in ("oi", "to aqui", "no mercado", "ta fechado", "PS-100")])
        self.triagem([{"mensagens": ["m1", "m2", "m3", "m4", "m5"], "destino": "NOVO", "caso_id": -1,
                       "tipo": "PARADA", "assunto": "local fechado"}])
        aw.rodar(self.config(), **self.falsos())
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assistente_casos").fetchone()[0], 1)
        self.assertEqual((self.cliente.chamadas_do_agente, self.cliente.ultimo_gatilho), (1, "mensagens novas"))
        self.assertEqual([e["texto"] for e in self.do_tipo(self.unico_caso()["id"], "MENSAGEM")],
                         ["oi", "to aqui", "no mercado", "ta fechado", "PS-100"])

    def test_mesma_mensagem_em_duas_rodadas_nao_e_tratada_de_novo(self):
        self.gateway("g-mot", [msg_motorista("tenho rota amanha?")])
        self.triagem_nova("INTERNO", "rota")
        aw.rodar(self.config(), **self.falsos())
        aw.rodar(self.config(), **self.falsos())
        self.assertEqual(self.cliente.chamadas_do_agente, 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assistente_casos").fetchone()[0], 1)

    def test_duas_rodadas_ao_mesmo_tempo_nao_gravam_o_evento_duas_vezes(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_motorista("ainda fechado")])
        rodada = aw._Rodada(self.conn, self.config(), False, lambda: T0, self.cliente, self._envio, {})
        grupo, = (g for g in ouvidos.grupos_lidos(self.conn, self.config(), T0, False) if g["grupo_id"] == "g-mot")
        msg, = aw._ler_com_papel(self.conn, self.config(), grupo, T0, {"listar": self._listar})
        for _ in range(2):   # as duas leram antes de qualquer uma guardar
            rodada._guardar(grupo, msg, {caso: {}})
        self.assertEqual((len(self.do_tipo(caso, "MENSAGEM")), self.registros()), (1, {"m1": "CASO"}))
        self.assertFalse(self.conn.in_transaction)

    def test_grupo_servido_pela_leitura_da_conta_fica_lido_ate_a_hora_dela(self):
        """A rodada pode durar minutos: o grupo que e servido depois nao foi lido ate a hora em que chegou a vez dele."""
        agora = [T0]
        leitura = {"listar": ouvidos.LeituraDaSessao(listar_sessao=lambda cfg, desde, **opcoes: [])}
        rodada = aw._Rodada(self.conn, self.config(), False, lambda: agora[0], self.cliente, self._envio, leitura)
        rodada.grupos = {g["grupo_id"]: g for g in ouvidos.grupos_lidos(self.conn, self.config(), T0, False)}
        self.assertTrue(rodada.ler_grupo(rodada.grupos["g-mot"]))
        agora[0] = T0 + timedelta(minutes=2)
        self.assertTrue(rodada.ler_grupo(rodada.grupos[EMB]))
        self.assertEqual((ouvidos.lido_ate(self.conn, "g-mot"), ouvidos.lido_ate(self.conn, EMB)), (T0, T0))

    def test_cursor_vai_ate_a_ultima_mensagem_lida_e_ignorada_fica_sem_texto(self):
        self.gateway("g-mot", [msg_motorista("ok"), msg_motorista("obrigado")])
        self.triagem_ignora()
        self.rodar()
        self.assertEqual(self.cursores(), {"g-mot": "2026-12-28 09:59:02"})
        self.assertEqual(self.registros(), {"m1": "IGNORADA", "m2": "IGNORADA"})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ouvidos_mensagens WHERE texto IS NOT NULL")
                         .fetchone()[0], 0)
        self.assertEqual(self.cliente.chamadas_do_agente, 0)

    def test_gasto_da_triagem_entra_no_dia(self):
        self.gateway("g-mot", [msg_motorista("ok")])
        self.triagem_ignora()
        self.rodar()
        self.assertEqual(self.conn.execute("SELECT chamadas FROM assistente_gasto").fetchone()[0], 1)

    def test_mensagem_de_caso_aberto_entra_nele(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_motorista("ainda fechado")])
        self.triagem_caso(caso)
        self.rodar()
        self.assertEqual(self.unico_caso()["id"], caso)
        self.assertEqual(self.registros(), {"m1": "CASO"})
        self.assertEqual(self.cliente.chamadas_do_agente, 1)

    def test_tipo_sem_texto_vai_em_dados_e_telefone_nunca_vai_no_autor(self):
        self.gateway("g-mot", [msg_motorista("", type="ptt"), msg_motorista("olha", type="image", chatName="+55 11 90000-0011"),
                               msg_motorista("oi", chatName="")])
        self.triagem_nova("INTERNO", "audio")
        self.rodar()
        eventos = self.do_tipo(self.unico_caso()["id"], "MENSAGEM")
        self.assertEqual([(e["autor"], e["dados"]) for e in eventos],
                         [("Fulano", {"tipo": "audio"}), ("", {"tipo": "foto"}), ("", {})])
        self.assertNotIn("90000", self.cliente.fichas[0])

    def test_mensagem_lida_com_atraso_fica_depois_da_ultima_nota(self):
        caso = self.caso_aberto("g-mot")
        casos.registrar_evento(self.conn, caso, "NOTA", T0, papel="ASSISTENTE", texto="nota")
        self.gateway("g-mot", [msg_motorista("escrita antes da nota, lida depois")])
        self.triagem_caso(caso)
        self.rodar(1)
        self.assertEqual([e["tipo"] for e in casos.eventos(self.conn, caso)], ["NOTA", "MENSAGEM", "GATILHO", "NOTA"])

    def test_um_caso_com_mensagem_de_dois_grupos_roda_uma_vez(self):
        caso = self.caso_de_parada_aberto()
        self.gateway("g-mot", [msg_motorista("e ai?")])
        self.gateway(EMB, [msg_emb("estou vendo")])
        self.triagem_caso(caso)
        self.rodar()
        self.assertEqual(self.cliente.chamadas_do_agente, 1)
        self.assertEqual([e["papel"] for e in self.do_tipo(caso, "MENSAGEM")], ["MOTORISTA", "EMBARCADOR"])


class TestAbertura(Base):
    def abrir_parada(self, codigo):
        self.gateway("g-mot", [msg_motorista("fechado")])
        self.triagem_nova("PARADA", "local fechado", codigo)
        self.rodar()
        return self.unico_caso()

    def test_parada_acha_a_rota_em_andamento_pelo_codigo(self):
        self.em_rota()
        c = self.abrir_parada("#ps-100")
        self.assertEqual((c["codigo"], c["rota_id"], c["parada_id"], c["sender_id"], c["grupo_embarcador_id"],
                          c["agent_id"], c["simulado"]),
                         ("PS-100", self.rota_hoje, self.parada_id(), 5, EMB, consulta.AGENT, 1))

    def test_parada_fora_da_rota_em_andamento_abre_sem_esses_campos(self):
        for codigo, em_rota in (("PS-100", False), ("PS-999", True), ("", True)):
            with self.subTest(codigo):
                casos.garantir_tabelas(self.conn)
                ouvidos.garantir_tabelas(self.conn)
                self.conn.execute("DELETE FROM assistente_casos")
                self.conn.execute("DELETE FROM ouvidos_mensagens")
                self.brutas.clear()
                if em_rota:
                    self.em_rota()
                c = self.abrir_parada(codigo)
                self.assertEqual((c["codigo"], c["rota_id"], c["parada_id"], c["sender_id"], c["grupo_embarcador_id"]),
                                 (codigo or None, None, None, None, None))

    def test_mais_de_um_codigo_grava_o_primeiro(self):
        self.em_rota()
        c = self.abrir_parada("PS-200, PS-100")
        self.assertEqual((c["codigo"], c["parada_id"]), ("PS-200", self.parada_id("PS-200")))

    def test_servico_agrupado_vale_para_cada_codigo(self):
        self.em_rota()
        self.conn.execute("UPDATE nucleo_paradas SET codigo = '#PS-100, #PS-101' WHERE codigo = 'PS-100'")
        self.conn.commit()
        c = self.abrir_parada("PS-101")
        self.assertEqual((c["codigo"], c["parada_id"]), ("PS-100", self.parada_id("#PS-100, #PS-101")))

    def trocar_codigos(self, **codigos):
        """PS_200="PS-100-C1": a parada PS-200 passa a ter esse codigo."""
        self.em_rota()
        for de, para in codigos.items():
            self.conn.execute("UPDATE nucleo_paradas SET codigo = ? WHERE codigo = ?", (para, de.replace("_", "-")))
        self.conn.commit()

    def test_so_o_numero_acha_a_parada_e_grava_o_codigo_dela(self):
        self.em_rota()
        for escrito in ("ps 100", "100", "pedido 100", "PS100", "ps 100 r1"):
            with self.subTest(escrito):
                c = self.abrir_parada(escrito)
                self.assertEqual((c["codigo"], c["parada_id"], c["grupo_embarcador_id"]),
                                 ("PS-100", self.parada_id(), EMB))
                self.conn.execute("DELETE FROM assistente_casos")
                self.conn.execute("DELETE FROM ouvidos_mensagens")
                self.conn.commit()
                self.brutas.clear()

    def test_codigo_sem_sufixo_acha_a_unica_reentrega_com_o_numero(self):
        self.trocar_codigos(PS_100="#PS-100-R1")
        c = self.abrir_parada("PS-100")
        self.assertEqual((c["codigo"], c["parada_id"]), ("PS-100-R1", self.parada_id("#PS-100-R1")))

    def test_duas_paradas_com_o_mesmo_numero_nao_acham_nenhuma(self):
        self.trocar_codigos(PS_100="PS-100-R1", PS_200="PS-100-C1")
        c = self.abrir_parada("PS-100")
        self.assertEqual((c["codigo"], c["parada_id"], c["rota_id"]), ("PS-100", None, None))

    def test_codigo_exato_vence_o_numero_repetido(self):
        self.trocar_codigos(PS_200="PS-100-C1")
        self.assertEqual(self.abrir_parada("PS-100")["parada_id"], self.parada_id())

    def test_numero_do_sufixo_nao_se_junta_ao_do_pedido(self):
        self.trocar_codigos(PS_200="PS-1001")
        self.trocar_codigos(PS_100="PS-300")
        self.assertIsNone(self.abrir_parada("PS-100-R1")["parada_id"])

    def test_numero_de_menos_de_3_digitos_nao_acha(self):
        self.trocar_codigos(PS_100="PS-12")
        self.assertIsNone(self.abrir_parada("12")["parada_id"])

    def test_codigo_que_chega_depois_completa_o_caso_antes_do_agente(self):
        self.em_rota()
        caso = self.abrir_parada("")["id"]
        self.gateway("g-mot", [msg_motorista("e o ps 100", timestamp=(T0 + timedelta(seconds=30)).timestamp())])
        self.triagem_caso(caso, "ps 100")
        self.rodar(minutos=1)
        c = self.obter(caso)
        self.assertEqual((c["codigo"], c["rota_id"], c["parada_id"], c["sender_id"], c["grupo_embarcador_id"]),
                         ("PS-100", self.rota_hoje, self.parada_id(), 5, EMB))
        self.assertNotIn("PS-100", self.cliente.fichas[0])
        self.assertIn("PS-100", self.cliente.fichas[-1])

    def test_codigo_que_chega_depois_nao_troca_a_parada_do_caso(self):
        caso = self.caso_de_parada_aberto()
        self.gateway("g-mot", [msg_motorista("depois vou no 200")])
        self.triagem_caso(caso, "200")
        self.rodar()
        self.assertEqual((self.obter(caso)["codigo"], self.obter(caso)["parada_id"]), ("PS-100", self.parada_id()))

    def test_parada_que_ja_tem_outro_caso_aberto_nao_entra_no_segundo(self):
        self.caso_de_parada_aberto()
        segundo = self.caso_aberto("g-mot", "PARADA")
        self.gateway("g-mot", [msg_motorista("ps 100")])
        self.triagem_caso(segundo, "ps 100")
        self.rodar()
        self.assertIsNone(self.obter(segundo)["parada_id"])

    def test_parada_que_ja_tem_caso_aberto_continua_nele(self):
        caso = self.caso_de_parada_aberto()
        self.assertEqual(self.abrir_parada("PS-100")["id"], caso)

    def test_caso_de_embarcador_nasce_com_o_proprio_grupo(self):
        self.gateway(EMB, [msg_emb("cade o PS-100?")])
        self.triagem_nova("EMBARCADOR", "situacao do pedido", "PS-100")
        self.rodar()
        c = self.unico_caso()
        self.assertEqual((c["tipo"], c["grupo_id"], c["grupo_embarcador_id"], c["codigo"]),
                         ("EMBARCADOR", EMB, EMB, "PS-100"))


class TestEquipe(Base):
    def test_equipe_no_grupo_do_motorista_assume_e_nao_acorda_o_agente(self):
        caso, outro = self.caso_aberto("g-mot"), self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, caso, T0 + timedelta(minutes=5), "ver")
        self.gateway("g-mot", [msg_equipe("pode seguir a rota")])
        self.rodar()
        self.assertEqual([self.obter(c)["equipe_assumiu"] for c in (caso, outro)], [1, 1])
        # o lembrete do agente sai; fica so o de acompanhamento
        self.assertEqual((self.cliente.chamadas, self.pendentes(caso)), (0, [(fer.MOTIVO_ACOMPANHAR, _hora(30))]))

    def test_equipe_que_assume_deixa_um_lembrete_de_acompanhamento(self):
        caso = self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, caso, T0 + timedelta(minutes=5), "ver")
        quando = lambda minuto: (T0 + timedelta(minutes=minuto)).timestamp()
        self.gateway("g-mot", [msg_equipe("bom dia, João", timestamp=quando(0))])
        self.rodar()
        self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_ACOMPANHAR, _hora(30))])
        self.gateway("g-mot", [msg_equipe("já estou vendo", timestamp=quando(10))])   # fala nova reagenda, sem empilhar
        self.rodar(10)
        self.assertEqual((self.pendentes(caso), self.cliente.chamadas), ([(fer.MOTIVO_ACOMPANHAR, _hora(40))], 0))
        for minuto in (30, 40, 41):
            self.lidos_ate(minuto)
            self.rodar(minuto)
        gatilho, = self.cliente.gatilhos
        self.assertTrue(gatilho.startswith(fer.MOTIVO_ACOMPANHAR + ":"), gatilho)
        for trecho in ("30 minutos", "segue aberto"):
            self.assertIn(trecho, gatilho)
        c = self.obter(caso)
        self.assertEqual((self.pendentes(caso), c["equipe_assumiu"], c["situacao"]), ([], 1, "ABERTO"))

    def test_acompanhamento_de_caso_encerrado_antes_nao_acorda(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_equipe("pode deixar comigo")])
        self.rodar()
        casos.encerrar(self.conn, caso, "RESOLVIDO", T0 + timedelta(minutes=5))
        self.lidos_ate(30)
        self.rodar(30)
        self.assertEqual((self.cliente.chamadas, self.pendentes(caso)), (0, []))

    def test_acompanhamento_com_o_relogio_do_embarcador_nao_vira_liberacao(self):
        caso = self.caso_aguardando_embarcador(1)
        self.gateway("g-mot", [msg_equipe("bom dia, João")])
        self.rodar(envio_real=True)
        self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_ACOMPANHAR, _hora(30))])
        self.cliente.agente([usa("dar_ordem_final", {
            "ordem": "SEGUIR_SEM_ENTREGAR", "base": "SEM_RESPOSTA", "citacao": "", "regra": -1, "minutos": -1,
            "texto": "Pode seguir a rota."}), fim("tentei")])
        self.lidos_ate(30)
        self.rodar(30, envio_real=True)
        gatilho, = self.cliente.gatilhos
        self.assertTrue(gatilho.startswith(fer.MOTIVO_ACOMPANHAR), gatilho)
        self.assertEqual([g for g, _, _ in self.enviados if g == "g-mot"], [])
        self.assertIn("a equipe ja falou", self.do_tipo(caso, "RECUSA")[0]["texto"])

    def test_equipe_sem_caso_aberto_e_ignorada(self):
        self.gateway("g-mot", [msg_equipe("bom dia")])
        self.rodar()
        self.assertEqual((self.registros(), self.cliente.chamadas), ({"m1": "IGNORADA"}, 0))

    def test_o_que_o_hugo_digita_na_conta_vale_como_equipe_e_aviso_do_sistema_e_ignorado(self):
        caso = self.caso_aberto("g-mot")
        self.registrar_envio_do_sistema("SIS1")
        self.gateway("g-mot", [msg_propria("sua rota de amanhã foi liberada", wa_id="SIS1"),
                               msg_propria("pode seguir, eu resolvo", wa_id="MAO1")])
        self.rodar()
        textos = [e["texto"] for e in casos.eventos(self.conn, caso) if e["papel"] == "EQUIPE"]
        self.assertEqual((textos, self.cliente.chamadas), (["pode seguir, eu resolvo"], 0))
        self.assertEqual(self.registros(), {"SIS1": "IGNORADA", "MAO1": "CASO"})

    def test_mensagem_nova_depois_que_a_equipe_assumiu_muda_o_gatilho(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_equipe("pode seguir"), msg_motorista("ok, seguindo")])
        self.triagem_caso(caso)
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, [])   # a equipe acabou de falar no grupo
        self.rodar(5)
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas; a equipe ja respondeu neste caso"])
        self.assertNotIn("pode seguir", json.dumps(self.cliente.itens))

    def test_equipe_que_respondeu_antes_de_o_caso_existir_tambem_assume(self):
        self.gateway("g-mot", [msg_equipe("bom dia"), msg_motorista("ta fechado"), msg_equipe("pode seguir")])
        self.triagem_nova("INTERNO", "local fechado")
        self.rodar()
        self.rodar(5)
        c = self.unico_caso()
        self.assertEqual([e["texto"] for e in self.do_tipo(c["id"], "MENSAGEM")], ["ta fechado", "pode seguir"])
        self.assertEqual(c["equipe_assumiu"], 1)
        self.assertIn("a equipe ja respondeu", self.cliente.ultimo_gatilho)

    def test_equipe_no_grupo_do_embarcador_assume_pela_triagem(self):
        caso = self.caso_aguardando_embarcador(1)
        self.gateway(EMB, [msg_equipe("ja estou vendo com voces")])
        self.triagem_caso(caso)
        self.conn.execute("UPDATE assistente_lembretes SET quando = ?", (_hora(6),))
        self.conn.commit()
        self.rodar()
        self.assertEqual((self.obter(caso)["equipe_assumiu"], self.pendentes(caso), self.cliente.chamadas_do_agente),
                         (1, [(fer.MOTIVO_ACOMPANHAR, _hora(30))], 0))
        self.gateway(EMB, [msg_equipe("libera?"), msg_emb("pode liberar")])
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas; a equipe ja respondeu neste caso"])


class TestConversa(Base):
    """Ajustes de 28/12/2026, depois da primeira hora de sombra: um caso por conversa, audio do motorista, silencio
    enquanto a equipe conversa e acompanhamento sem mensagem."""

    def total(self):
        return self.conn.execute("SELECT COUNT(*) FROM assistente_casos").fetchone()[0]

    # um caso por conversa -------------------------------------------------------
    def test_assunto_novo_do_motorista_entra_no_caso_aberto(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_motorista("e o boleto, como fica?")])
        self.triagem_nova("INTERNO", "pergunta sobre boleto")
        r = self.rodar()
        self.assertEqual((self.unico_caso()["id"], r["casos_novos"], self.cliente.chamadas_do_agente), (caso, 0, 1))
        self.assertEqual([e["texto"] for e in self.do_tipo(caso, "MENSAGEM")], ["e o boleto, como fica?"])

    def test_dois_assuntos_na_mesma_leva_viram_um_caso(self):
        self.gateway("g-mot", [msg_motorista("tenho rota amanha?"), msg_motorista("e o boleto?")])
        self.triagem([ia.item(["1"], assunto="rota"), ia.item(["2"], assunto="boleto")])
        r = self.rodar()
        self.assertEqual((r["casos_novos"], self.cliente.chamadas_do_agente), (1, 1))
        self.assertEqual(len(self.do_tipo(self.unico_caso()["id"], "MENSAGEM")), 2)

    def test_assunto_novo_entra_no_caso_em_que_se_falou_por_ultimo(self):
        antigo, recente = self.caso_aberto("g-mot"), self.caso_aberto("g-mot")
        casos.registrar_evento(self.conn, antigo, "NOTA", T0 + timedelta(minutes=1), papel="ASSISTENTE", texto="nota")
        self.gateway("g-mot", [msg_motorista("mais uma coisa", timestamp=(T0 + timedelta(minutes=2)).timestamp())])
        self.triagem_nova("INTERNO", "outra pergunta")
        self.rodar(2)
        self.assertEqual((len(self.do_tipo(antigo, "MENSAGEM")), len(self.do_tipo(recente, "MENSAGEM"))), (1, 0))

    def test_entrega_identificada_pelo_pedido_tem_o_proprio_caso(self):
        interno = self.caso_aberto("g-mot")
        self.em_rota()
        self.gateway("g-mot", [msg_motorista("PS-100 ta fechado")])
        self.triagem_nova("PARADA", "local fechado", "PS-100")
        self.rodar()
        novo, = (r[0] for r in self.conn.execute("SELECT id FROM assistente_casos WHERE id != ?", (interno,)))
        self.assertEqual((self.obter(novo)["tipo"], self.obter(novo)["parada_id"]), ("PARADA", self.parada_id()))
        self.assertEqual(self.do_tipo(interno, "MENSAGEM"), [])

    def test_problema_de_entrega_sem_pedido_so_se_junta_a_parada_ainda_sem_pedido(self):
        self.caso_aberto("g-mot")       # pergunta interna: o caso nao teria como chamar o embarcador
        self.caso_de_parada_aberto()    # outra entrega, com o embarcador dela
        self.gateway("g-mot", [msg_motorista("cheguei no proximo, ta fechado")])
        self.triagem_nova("PARADA", "local fechado")
        self.rodar()
        self.assertEqual(self.total(), 3)
        self.gateway("g-mot", [msg_motorista("ninguem atende a campainha")])
        self.triagem_nova("PARADA", "ninguem atende")
        self.rodar()
        self.assertEqual(self.total(), 3)
        sem_pedido = self.conn.execute("SELECT MAX(id) FROM assistente_casos").fetchone()[0]
        self.assertEqual(len(self.do_tipo(sem_pedido, "MENSAGEM")), 2)

    def test_grupo_do_embarcador_segue_com_um_caso_por_assunto(self):
        self.caso_aberto(EMB, "EMBARCADOR", grupo_embarcador_id=EMB)
        self.gateway(EMB, [msg_emb("preciso de outra coisa")])
        self.triagem_nova("EMBARCADOR", "pedido novo")
        self.rodar()
        self.assertEqual(self.total(), 2)

    # audio do motorista ---------------------------------------------------------
    def test_audio_do_motorista_nao_abre_caso_nem_acorda_o_agente(self):
        self.gateway("g-mot", [msg_motorista("", type="ptt")])
        self.triagem_nova("INTERNO", "áudio sem texto")
        self.rodar()
        self.assertEqual((self.total(), self.registros(), self.cliente.chamadas_do_agente), (0, {"m1": "IGNORADA"}, 0))

    def test_audio_do_motorista_em_caso_aberto_fica_registrado_e_so_o_texto_acorda(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_motorista("", type="ptt")])
        self.triagem_caso(caso)
        self.rodar()
        self.assertEqual(([e["dados"] for e in self.do_tipo(caso, "MENSAGEM")], self.cliente.chamadas_do_agente),
                         ([{"tipo": "audio"}], 0))
        self.gateway("g-mot", [msg_motorista("o cliente nao quer receber")])
        self.rodar(1)
        self.assertEqual(self.cliente.chamadas_do_agente, 1)
        self.assertIn("mensagem sem texto", self.cliente.fichas[0])   # o agente ve que houve um audio

    def test_audio_do_embarcador_ainda_acorda_o_agente(self):
        caso = self.caso_de_parada_aberto()
        self.gateway(EMB, [msg_emb("", type="ptt")])
        self.triagem_caso(caso)
        self.rodar()
        self.assertEqual(self.cliente.chamadas_do_agente, 1)

    def test_triagem_fora_do_ar_so_com_audio_do_motorista_nao_abre_caso(self):
        self.gateway("g-mot", [msg_motorista("", type="ptt")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar()
        self.assertEqual((self.total(), self.cliente.chamadas_do_agente), (0, 0))

    # silencio enquanto a equipe conversa ----------------------------------------
    def test_com_a_equipe_conversando_o_agente_espera_5_minutos_de_silencio_dela(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_equipe("ja estou vendo"), msg_motorista("ta bom, aguardo")])
        self.triagem_caso(caso)
        for minuto in (0, 4):
            self.rodar(minuto)
            self.assertEqual(self.cliente.chamadas, 1, minuto)   # so a triagem
        self.rodar(5)
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas; a equipe ja respondeu neste caso"])
        self.rodar(6)
        self.assertEqual(self.cliente.chamadas_do_agente, 1)

    def test_equipe_que_volta_a_falar_adia_de_novo(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_equipe("ja estou vendo"), msg_motorista("ta bom")])
        self.triagem_caso(caso)
        self.rodar()
        self.gateway("g-mot", [msg_equipe("falei com o cliente", timestamp=(T0 + timedelta(minutes=3)).timestamp())])
        for minuto, chamadas in ((3, 0), (5, 0), (7, 0), (8, 1)):
            self.rodar(minuto)
            self.assertEqual(self.cliente.chamadas_do_agente, chamadas, minuto)

    def test_equipe_que_falou_antes_de_o_caso_existir_tambem_segura(self):
        self.gateway("g-mot", [msg_equipe("bom dia, pessoal"), msg_motorista("tenho rota amanha?")])
        self.triagem_nova("INTERNO", "rota")
        self.rodar()
        self.assertEqual((self.total(), self.cliente.chamadas_do_agente), (1, 0))
        self.rodar(5)
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas"])   # a fala dela nao era deste caso

    def test_equipe_falando_em_outro_grupo_nao_segura_o_caso(self):
        caso = self.caso_aberto("g-mot")
        self.gateway(EMB, [msg_equipe("bom dia a todos")])
        self.gateway("g-mot", [msg_motorista("tenho rota amanha?")])
        self.triagem_caso(caso)   # no grupo do embarcador o caso nao existe, e a equipe nao abre assunto
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas"])

    # acompanhamento em silencio -------------------------------------------------
    def test_acompanhamento_nao_escreve_a_ninguem_e_o_caso_encerra_por_inatividade(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_equipe("pode deixar comigo")])
        self.rodar(envio_real=True)
        self.cliente.agente([usa("avisar_tratativas", {"tipo": "PERGUNTAR", "responsavel": "LOGISTICA",
                                                       "texto": "Ainda precisam de algo neste caso?"}),
                             usa("enviar_ao_motorista", {"texto": "Deu certo?"}), fim("sem como saber")])
        self.lidos_ate(30)
        self.rodar(30, envio_real=True)
        c = self.obter(caso)
        self.assertEqual((self.enviados, c["situacao"], self.pendentes(caso)), ([], "ABERTO", []))
        self.assertEqual([r["dados"]["ferramenta"] for r in self.do_tipo(caso, "RECUSA")],
                         ["avisar_tratativas", "enviar_ao_motorista"])
        self.lidos_ate(60)
        self.rodar(60, envio_real=True)
        self.assertEqual(self.obter(caso)["desfecho"], "SEM_NOVIDADE")


class TestTratativas(Base):
    def test_resposta_no_tratativas_so_vale_citando_o_assistente(self):
        caso = self.caso_com_pergunta_no_tratativas(wa_id="W9")
        self.gateway(TRAT, [msg_equipe("libera ele", citada_id="W9"), msg_equipe("alguem viu o PS-1?")])
        aw.rodar(self.config(envio_real=True), **self.falsos())
        textos = [e["texto"] for e in casos.eventos(self.conn, caso) if e["papel"] == "EQUIPE"]
        self.assertEqual(textos, ["libera ele"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ouvidos_mensagens WHERE texto LIKE '%PS-1%'")
                         .fetchone()[0], 0)
        self.assertEqual((self.cliente.gatilhos, self.cliente.chamadas), (["mensagens novas"], 1))
        self.assertEqual(self.obter(caso)["equipe_assumiu"], 0)

    def test_resposta_a_caso_encerrado_fica_registrada_sem_acordar_o_agente(self):
        caso = self.caso_com_pergunta_no_tratativas(wa_id="W9")
        casos.encerrar(self.conn, caso, "RESOLVIDO", T0)
        self.gateway(TRAT, [msg_equipe("libera ele", citada_id="W9")])
        self.rodar()
        self.assertEqual((len(self.do_tipo(caso, "MENSAGEM")), self.cliente.chamadas), (1, 0))


class TestLembretes(Base):
    def test_lembrete_vencido_acorda_o_agente_com_o_gatilho_do_relogio(self):
        self.caso_aguardando_embarcador(aviso_ha_minutos=7, cobrancas=0)
        self.rodar()
        self.assertIn("cobranca devida", self.cliente.ultimo_gatilho)

    def test_os_tres_gatilhos_do_relogio(self):
        for relogio, minutos, cobrancas, esperado in (
                ("PADRAO", 7, 0, fer.GATILHO_COBRANCA),
                ("FILA_N3", 30, 0, fer.GATILHO_COBRANCA + "; fila de nivel 3 ou 4: informe tambem o Tratativas"),
                ("FILA_N4", 60, 0, fer.GATILHO_COBRANCA + "; fila de nivel 3 ou 4: informe tambem o Tratativas"),
                ("PADRAO", 21, 2, "tempo vencido: pode liberar"),
                ("ULTIMA_PARADA", 21, 2, "tempo vencido: pedir a equipe")):
            with self.subTest(relogio=relogio, minutos=minutos):
                caso = self.caso_aguardando_embarcador(minutos, cobrancas, relogio)
                self.rodar()
                self.assertEqual(self.cliente.gatilhos, [esperado])
                casos.encerrar(self.conn, caso, "x", T0)
                self.cliente.gatilhos.clear()

    def test_prazo_de_aguardar_vencido_cobra(self):
        self.caso_aguardando_embarcador(16, motivo=fer.MOTIVO_AGUARDAR, aguardar_ate=T0)
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, [fer.GATILHO_COBRANCA])

    def test_lembrete_adiantado_nao_acorda_e_volta_na_hora_certa(self):
        caso = self.caso_aguardando_embarcador(1)
        self.rodar()
        self.assertEqual((self.cliente.chamadas, self.pendentes(caso)), (0, [(fer.MOTIVO_RELOGIO, _hora(6))]))

    def test_lembrete_orfao_do_relogio_conclui_sem_acordar(self):
        for campos in ({"situacao": "ABERTO", "relogio": None, "primeiro_aviso_em": None},
                       {"situacao": "AGUARDANDO_EQUIPE", "equipe_assumiu": 1}, {"relogio": None}, {"primeiro_aviso_em": None}):
            with self.subTest(campos):
                caso = self.caso_aguardando_embarcador(7, **campos)
                self.assertEqual(self.rodar()["erros"], 0)
                self.assertEqual((self.cliente.chamadas, self.pendentes(caso)), (0, []))
                casos.encerrar(self.conn, caso, "x", T0)

    def test_prazo_de_aguardar_em_caso_sem_relogio_acorda_o_agente(self):
        caso = self.caso_de_parada_aberto()   # embarcador ainda nao avisado
        casos.registrar_evento(self.conn, caso, "MENSAGEM", T0, papel="EQUIPE", texto="Segura ele aí 30 minutos.")
        r = fer.dar_ordem_final(self.ctx_real(caso), "AGUARDAR", "ORIENTACAO_EQUIPE", "segura ele aí 30 minutos", -1,
                                30, "Aguarde no local, por favor.")
        self.assertEqual((r, self.pendentes(caso)), ({"ok": True}, [(fer.MOTIVO_AGUARDAR, _hora(30))]))
        self.lidos_ate(30)
        self.rodar(30, envio_real=True)
        gatilho, = self.cliente.gatilhos
        self.assertTrue(gatilho.startswith(fer.MOTIVO_AGUARDAR + ";"), gatilho)
        self.assertEqual((self.pendentes(caso), self.obter(caso)["situacao"]), ([], "ABERTO"))
        self.rodar(31, envio_real=True)
        self.assertEqual(self.cliente.chamadas_do_agente, 1)

    def test_aguardar_por_regra_em_caso_sem_relogio_acorda_o_agente_no_prazo(self):
        caso = self.caso_de_parada_aberto()
        r = fer.dar_ordem_final(self.ctx_real(caso), "AGUARDAR", "REGRA", "", 6, -1, "Aguarde no local, por favor.")
        self.assertEqual((r, self.pendentes(caso)), ({"ok": True}, [(fer.MOTIVO_AGUARDAR, _hora(15))]))
        for minuto in (14, 15, 16):
            self.lidos_ate(minuto)
            self.rodar(minuto, envio_real=True)
        gatilho, = self.cliente.gatilhos
        self.assertTrue(gatilho.startswith(fer.MOTIVO_AGUARDAR + ";"), gatilho)
        self.assertEqual(self.pendentes(caso), [])

    def test_aguardar_por_regra_seguido_de_ordem_que_decide_nao_acorda(self):
        caso = self.caso_de_parada_aberto()
        fer.dar_ordem_final(self.ctx_real(caso), "AGUARDAR", "REGRA", "", 6, -1, "Aguarde no local, por favor.")
        self.assertEqual(fer.dar_ordem_final(self.ctx_real(caso), "ENTREGAR_NA_PORTARIA", "REGRA", "", 3, -1,
                                             "Pode entregar na portaria."), {"ok": True})
        self.lidos_ate(15)
        self.rodar(15, envio_real=True)
        self.assertEqual([g for g in self.cliente.gatilhos if g.startswith(fer.MOTIVO_AGUARDAR)], [])
        self.assertNotIn(fer.MOTIVO_AGUARDAR, [motivo for motivo, _ in self.pendentes(caso)])

    def test_aguardar_por_regra_e_aviso_ao_embarcador_em_seguida_seguem_o_relogio(self):
        caso = self.caso_de_parada_aberto()
        fer.dar_ordem_final(self.ctx_real(caso), "AGUARDAR", "REGRA", "", 6, -1, "Aguarde no local, por favor.")
        self.assertEqual(fer.enviar_ao_embarcador(self.ctx_real(caso), "O PS-100 está com o local fechado.", "OUTRA"),
                         {"ok": True})
        self.assertEqual(self.obter(caso)["aguardar_ate"], None)   # a espera sem pedido provado nao pausa o relogio
        for minuto in (7, 14, 15):
            self.lidos_ate(minuto)
            self.rodar(minuto, envio_real=True)
        self.assertEqual(self.cliente.gatilhos, [fer.GATILHO_COBRANCA] * 2)

    def test_lembrete_de_aguardar_sem_prazo_vencido_no_caso_conclui_sem_acordar(self):
        for aguardar_ate in (None, T0 + timedelta(minutes=10)):   # a decisao zerou o prazo; um pedido novo o adiou
            with self.subTest(aguardar_ate=aguardar_ate):
                caso = self.caso_de_parada_aberto()
                casos.atualizar(self.conn, caso, aguardar_ate=aguardar_ate)
                casos.agendar_lembrete(self.conn, caso, T0, fer.MOTIVO_AGUARDAR)
                self.rodar()
                self.assertEqual((self.cliente.chamadas, self.pendentes(caso)), (0, []))
                casos.encerrar(self.conn, caso, "x", T0)

    def test_cobranca_que_saiu_nao_duplica_o_lembrete(self):
        caso = self.caso_aguardando_embarcador(7)
        self.cliente.agente([usa("enviar_ao_embarcador", {"texto": "Alguma novidade?", "situacao": "OUTRA",
                                                          "espera_resposta": True}), fim("cobrei")])
        self.rodar(envio_real=True)
        self.assertEqual((self.obter(caso)["cobrancas"], self.pendentes(caso)),
                         (1, [(fer.MOTIVO_RELOGIO, _hora(7))]))
        self.assertEqual([g for g, _, _ in self.enviados], [EMB])

    def test_cobranca_que_nao_saiu_ganha_lembrete_novo_daqui_a_5_minutos(self):
        for falha, respostas in ((False, []), (True, [usa("enviar_ao_embarcador", {
                "texto": "Alguma novidade?", "situacao": "OUTRA", "espera_resposta": True}), fim("falhou")])):
            with self.subTest(falha=falha):
                caso = self.caso_aguardando_embarcador(7)
                self.envio_falha = falha
                self.cliente.agente(respostas)
                self.cliente.gatilhos.clear()
                self.rodar(envio_real=True)
                self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_RELOGIO, _hora(5))])
                self.rodar(1, envio_real=True)
                self.assertEqual(self.cliente.chamadas_do_agente, 1)
                self.rodar(5, envio_real=True)
                self.assertEqual(self.cliente.gatilhos, [fer.GATILHO_COBRANCA] * 2)
                casos.encerrar(self.conn, caso, "x", T0)

    def test_dois_lembretes_do_relogio_na_mesma_rodada_acordam_uma_vez(self):
        caso = self.caso_aguardando_embarcador(7)
        casos.agendar_lembrete(self.conn, caso, T0, fer.MOTIVO_AGUARDAR)
        self.rodar()
        self.assertEqual((self.cliente.chamadas, len(self.pendentes(caso))), (1, 1))

    def test_relogio_sem_lembrete_ganha_um_menos_com_a_equipe(self):
        caso = self.caso_aguardando_embarcador(1)
        for assumiu, esperado in ((1, []), (0, [(fer.MOTIVO_RELOGIO, _hora(6))])):
            casos.cancelar_lembretes(self.conn, caso, T0)
            casos.atualizar(self.conn, caso, equipe_assumiu=assumiu)
            self.rodar()
            self.assertEqual(self.pendentes(caso), esperado)

    def test_caso_encerrado_durante_a_rodada_conclui_sem_acordar(self):
        caso = self.caso_aberto("g-mot")
        for motivo in ("ver a porta", fer.MOTIVO_PORTARIA, fer.MOTIVO_TRATATIVAS):
            casos.agendar_lembrete(self.conn, caso, T0, motivo)
        self.cliente.agente([usa("encerrar_caso", {"desfecho": "RESOLVIDO"}), fim("ok")])
        self.assertEqual(self.rodar()["erros"], 0)
        self.assertEqual((self.cliente.gatilhos, self.pendentes(caso)), (["lembrete: ver a porta"], []))

    def test_cobranca_do_tratativas_so_com_a_equipe_devendo_resposta(self):
        for situacao, esperado in (("AGUARDANDO_EQUIPE", [fer.MOTIVO_TRATATIVAS]), ("ABERTO", [])):
            caso = self.caso_aberto("g-mot")
            casos.atualizar(self.conn, caso, situacao=situacao)
            casos.agendar_lembrete(self.conn, caso, T0, fer.MOTIVO_TRATATIVAS)
            self.cliente.gatilhos.clear()
            self.rodar()
            self.assertEqual((self.cliente.gatilhos, self.pendentes(caso)), (esperado, []))

    def test_portaria_acorda_com_o_proprio_motivo(self):
        casos.agendar_lembrete(self.conn, self.caso_aberto("g-mot"), T0, fer.MOTIVO_PORTARIA)
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, [fer.MOTIVO_PORTARIA])

    def test_motivo_do_agente_nunca_abre_o_gatilho(self):
        casos.agendar_lembrete(self.conn, self.caso_aberto("g-mot"), T0, fer.GATILHO_COBRANCA + " ja")
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, ["lembrete: cobranca devida ja"])

    def test_lembrete_do_agente_nao_repete_o_caso_acordado_por_mensagem(self):
        caso = self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, caso, T0, "ver a porta")
        casos.agendar_lembrete(self.conn, caso, T0, fer.MOTIVO_PORTARIA)
        self.gateway("g-mot", [msg_motorista("abriu")])
        self.triagem_caso(caso)
        self.rodar()
        self.assertEqual((self.cliente.gatilhos, self.pendentes(caso)), (["mensagens novas", fer.MOTIVO_PORTARIA], []))

    def test_grupo_fora_da_leitura_pede_ajuda_e_conclui(self):
        caso = self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, caso, T0, "ver")
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(grupos_sombra=[EMB])
        self.assertEqual((self.cliente.chamadas, [e["texto"] for e in self.do_tipo(caso, "ERRO")]),
                         (0, ["GrupoForaDaLeitura"]))
        self.assertNotIn("ver", [m for m, _ in self.pendentes(caso)])


class TestReleituraBase(Base):
    ORDEM = {"ordem": "SEGUIR_SEM_ENTREGAR", "base": "SEM_RESPOSTA", "citacao": "", "regra": -1, "minutos": 0,
             "texto": "Pode seguir a rota."}

    def liberavel(self):
        self.cliente.agente([usa("dar_ordem_final", self.ORDEM), fim("liberei")])
        return self.caso_aguardando_embarcador(21, 2)

    def ordens(self):
        return [g for g, _, _ in self.enviados if g == "g-mot"]


class TestReleitura(TestReleituraBase):
    """C1: o relogio so cobra ou libera depois de reler o grupo do embarcador."""

    def segura(self, caso, erros=True):
        with self.assertLogs("nucleo", "WARNING") if erros else contextlib.nullcontext():
            self.rodar(envio_real=True)
        self.assertEqual((self.ordens(), self.pendentes(caso)[0]), ([], (fer.MOTIVO_RELOGIO, _hora(0))))
        self.assertNotIn("tempo vencido: pode liberar", self.cliente.gatilhos)

    def test_releitura_limpa_acorda_como_antes(self):
        caso = self.liberavel()
        self.rodar(envio_real=True)
        self.assertEqual((self.cliente.gatilhos, self.ordens()), (["tempo vencido: pode liberar"], ["g-mot"]))
        self.assertIsNone(self.obter(caso)["relogio"])

    def test_leitura_que_falha_segura_e_pede_ajuda_uma_vez_depois_de_10_minutos(self):
        caso = self.liberavel()
        self.gateway(EMB, None)
        self.segura(caso)
        with self.assertLogs("nucleo", "WARNING"):
            self.rodar(9, envio_real=True)
            self.assertEqual(self.enviados, [])
            for minuto in (10, 11, 12):
                self.rodar(minuto, envio_real=True)
        (grupo, texto, _), = self.enviados
        self.assertEqual(grupo, TRAT)
        self.assertIn("Não consegui ler o grupo do embarcador e o motorista está aguardando", texto)
        c = self.obter(caso)
        self.assertEqual((c["situacao"], self.pendentes(caso), self.cliente.chamadas),
                         ("AGUARDANDO_EMBARCADOR", [(fer.MOTIVO_RELOGIO, _hora(0))], 0))
        self.brutas.clear()   # o gateway volta: o relogio segue de onde parou
        self.rodar(13, envio_real=True)
        self.assertEqual(self.ordens(), ["g-mot"])

    def test_mensagem_retida_segura(self):
        caso = self.liberavel()
        self.gateway(EMB, [_msg("aguarda ai", "x", author="1@lid", timestamp=(T0 - timedelta(minutes=1)).timestamp())])
        with mock.patch.object(ouvidos, "telefone_do_autor", return_value=""):
            self.segura(caso)

    def test_triagem_que_falha_poe_a_resposta_no_caso_e_segura(self):
        caso = self.liberavel()
        self.gateway(EMB, [msg_emb("aguarda ai")])
        self.segura(caso)
        self.assertEqual([e["texto"] for e in self.do_tipo(self.unico_caso()["id"], "MENSAGEM")], ["aguarda ai"])
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas"])   # a IA tentou liberar: a trava recusou
        self.assertEqual(len(self.do_tipo(caso, "RECUSA")), 1)

    def test_resposta_que_chega_no_meio_da_rodada(self):
        caso = self.liberavel()
        self.triagem_caso(caso)
        original, vezes = self._listar, []

        def listar(cfg, grupo_id, desde, **opcoes):
            if grupo_id == EMB:
                vezes.append(1)
                if len(vezes) == 2:
                    self.gateway(EMB, [msg_emb("aguarda ai")])
            return original(cfg, grupo_id, desde, **opcoes)
        self._listar = listar
        self.segura(caso, erros=False)
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas"])

    def test_triagem_falha_com_varios_casos_esperando_marca_a_fala(self):
        a = self.caso_aguardando_embarcador(1)
        b = self.caso_de_parada_aberto(parada_id=self.parada_id("PS-200"), codigo="PS-200")
        casos.atualizar(self.conn, b, situacao="AGUARDANDO_EMBARCADOR", relogio="PADRAO", primeiro_aviso_em=T0)
        self.gateway(EMB, [msg_emb("pode voltar")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar()
        self.assertEqual([self.do_tipo(c, "MENSAGEM")[0]["dados"] for c in (a, b)], [{"possivel_resposta": True}] * 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assistente_casos").fetchone()[0], 2)

    def test_triagem_falha_com_pergunta_aberta_a_equipe_tambem_entra_no_caso(self):
        caso = self.caso_aguardando_embarcador(1, situacao="AGUARDANDO_EQUIPE")
        self.gateway(EMB, [msg_emb("aguarda ai")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar()
        self.assertEqual((self.unico_caso()["id"], len(self.do_tipo(caso, "MENSAGEM"))), (caso, 1))


    def motorista_cobra(self):
        """Relogio vencido, mas quem acorda o agente e o motorista; o lembrete do relogio e so para depois."""
        caso = self.liberavel()
        self.conn.execute("UPDATE assistente_lembretes SET quando = ?", (_hora(5),))
        self.conn.commit()
        self.gateway("g-mot", [msg_motorista("posso ir?")])
        self.triagem_caso(caso)
        return caso

    def test_motorista_escreve_com_a_leitura_limpa_e_a_ordem_sai(self):
        self.motorista_cobra()
        self.rodar(envio_real=True)
        self.assertEqual((self.cliente.gatilhos, self.ordens()), (["mensagens novas"], ["g-mot"]))

    def test_motorista_escreve_com_o_tratativas_ilegivel_e_a_ordem_nao_sai(self):
        for problema in ("gateway fora", "retida"):
            with self.subTest(problema):
                self.brutas.clear()
                self.cliente.gatilhos.clear()
                caso = self.motorista_cobra()
                self.gateway(TRAT, None if problema == "gateway fora" else [
                    _msg("segura", "x", author="1@lid", timestamp=(T0 - timedelta(minutes=1)).timestamp())])
                telefone = ouvidos.telefone_do_autor
                with mock.patch.object(ouvidos, "telefone_do_autor", lambda conn, cfg, autor, **kw: telefone(
                        conn, cfg, autor, resolver=lambda *a: "")), self.assertLogs("nucleo", "WARNING"):
                    self.rodar(envio_real=True)
                self.assertEqual((self.cliente.gatilhos, self.ordens()), (["mensagens novas"], []))
                self.assertIn("nao pode ser lido", self.do_tipo(caso, "RECUSA")[0]["texto"])
                casos.encerrar(self.conn, caso, "x", T0)

    def test_equipe_responde_no_meio_da_rodada_em_que_o_motorista_escreve(self):
        caso = self.motorista_cobra()
        casos.registrar_evento(self.conn, caso, "ACAO", T0 - timedelta(minutes=2), papel="ASSISTENTE", texto="Informe",
                               wa_id="W9")
        original, vezes = self._listar, []

        def listar(cfg, grupo_id, desde, **opcoes):
            if grupo_id == TRAT:
                vezes.append(1)
                if len(vezes) == 2:
                    self.gateway(TRAT, [msg_equipe("segura ele", citada_id="W9")])
            return original(cfg, grupo_id, desde, **opcoes)
        self._listar = listar
        self.rodar(envio_real=True)
        self.assertEqual((self.cliente.gatilhos, self.ordens()), (["mensagens novas"], []))
        self.assertIn("segura ele", self.cliente.fichas[0])
        self.assertIn("a equipe ja falou", self.do_tipo(caso, "RECUSA")[0]["texto"])

    def test_relogio_nao_le_o_mesmo_grupo_duas_vezes_seguidas(self):
        self.liberavel()
        original, lidos = self._listar, []

        def listar(cfg, grupo_id, desde, **opcoes):
            lidos.append(grupo_id)
            return original(cfg, grupo_id, desde, **opcoes)
        self._listar = listar
        self.rodar(envio_real=True)
        self.assertEqual(([lidos.count(g) for g in (EMB, TRAT, "g-mot")], self.ordens()), ([2, 2, 2], ["g-mot"]))

    def test_motorista_escreve_com_o_grupo_do_embarcador_ilegivel_e_a_ordem_nao_sai(self):
        def gateway_fora():
            self.gateway(EMB, None)

        def retida():
            self.gateway(EMB, [_msg("aguarda", "x", author="1@lid", timestamp=(T0 - timedelta(minutes=1)).timestamp())])
        telefone = ouvidos.telefone_do_autor
        for problema in (gateway_fora, retida):
            with self.subTest(problema.__name__):
                self.brutas.clear()
                self.cliente.gatilhos.clear()
                caso = self.motorista_cobra()
                problema()
                with mock.patch.object(ouvidos, "telefone_do_autor",
                                       lambda conn, cfg, autor, **kw: telefone(conn, cfg, autor, resolver=lambda *a: "")), \
                        self.assertLogs("nucleo", "WARNING"):
                    self.rodar(envio_real=True)
                self.assertEqual((self.cliente.gatilhos, self.ordens()), (["mensagens novas"], []))
                self.assertIn("nao pode ser lido", self.do_tipo(caso, "RECUSA")[0]["texto"])
                casos.encerrar(self.conn, caso, "x", T0)

    def test_resposta_que_chega_na_releitura_entra_antes_de_o_agente_rodar(self):
        caso = self.motorista_cobra()
        original, vezes = self._listar, []

        def listar(cfg, grupo_id, desde, **opcoes):
            if grupo_id == EMB:
                vezes.append(1)
                if len(vezes) == 2:
                    self.gateway(EMB, [msg_emb("aguarda ai")])
            return original(cfg, grupo_id, desde, **opcoes)
        self._listar = listar
        self.rodar(envio_real=True)
        self.assertEqual((self.cliente.gatilhos, self.ordens()), (["mensagens novas"], []))
        self.assertIn("aguarda ai", self.cliente.fichas[0])
        self.assertIn("respondeu depois do aviso", self.do_tipo(caso, "RECUSA")[0]["texto"])

    def test_equipe_que_assume_na_releitura_cancela_o_lembrete_sem_acordar(self):
        caso = self.liberavel()
        casos.cancelar_lembretes(self.conn, caso, T0)
        casos.agendar_lembrete(self.conn, caso, T0, "ver a porta")
        self.triagem_caso(caso)
        original, vezes = self._listar, []

        def listar(cfg, grupo_id, desde, **opcoes):
            if grupo_id == EMB:
                vezes.append(1)
                if len(vezes) == 2:
                    self.gateway(EMB, [msg_equipe("ja estou vendo")])
            return original(cfg, grupo_id, desde, **opcoes)
        self._listar = listar
        self.rodar(envio_real=True)
        self.assertEqual((self.cliente.gatilhos, self.pendentes(caso), self.obter(caso)["equipe_assumiu"]),
                         ([], [(fer.MOTIVO_ACOMPANHAR, _hora(30))], 1))


class TestPossivelResposta(TestReleituraBase):
    """O que pode ser resposta do embarcador, ou esconder uma, acaba com a liberacao por silencio."""
    LIBERAR, PEDIR = "tempo vencido: pode liberar", "tempo vencido: pedir a equipe"

    def insistir(self):
        """IA que sempre tenta liberar por falta de resposta."""
        def agente_teimoso(**pedido):
            if len(pedido["messages"]) == 1:
                self.cliente.respostas = [usa("dar_ordem_final", self.ORDEM), fim("tentei")]
            return original(**pedido)
        original = self.cliente.beta.messages.create
        self.cliente.beta.messages.create = agente_teimoso

    def marcas(self, caso):
        return [e["dados"] for e in self.do_tipo(caso, "MENSAGEM")]

    def nao_libera(self, caso, *minutos, **config):
        for minuto in minutos:
            self.rodar(minuto, envio_real=True, **config)
        self.assertEqual(self.ordens(), [])
        self.assertNotIn(self.LIBERAR, self.cliente.gatilhos)
        self.assertIn(self.PEDIR, self.cliente.gatilhos)

    # F1 -------------------------------------------------------------------------
    def fora_do_ar(self, ate):
        """Gateway fora ate o minuto dado; o embarcador escreve no minuto 1. Avisado ha 3 min."""
        self.insistir()
        caso = self.caso_aguardando_embarcador(3)
        casos.atualizar(self.conn, caso, cobrancas=2)
        self.rodar(envio_real=True)
        self.gateway(EMB, None)
        with self.assertLogs("nucleo", "WARNING"):
            for minuto in range(1, ate):
                self.rodar(minuto, envio_real=True)
        self.brutas.clear()
        self.gateway(EMB, [msg_emb("aguarda ai, nao libera", timestamp=(T0 + timedelta(minutes=1)).timestamp())])
        self.triagem_caso(caso)
        self.enviados.clear()
        return caso

    def test_gateway_fora_18_minutos(self):
        caso = self.fora_do_ar(18)
        self.nao_libera(caso, 18, 19, 20, 25)
        evento, = self.do_tipo(caso, "POSSIVEL_RESPOSTA")
        self.assertEqual((evento["dados"], evento["texto"]), ({"possivel_resposta": True, "grupo": "EMBARCADOR"},
                         "o grupo do embarcador ficou sem ser lido de 28/12 10:00 ate 28/12 10:03: ele pode ter "
                         "respondido nesse tempo"))
        self.assertIn("possivel resposta do embarcador", self.cliente.gatilhos[0])
        ajudas = [t for g, t, _ in self.enviados if g == TRAT]
        self.assertEqual(len(ajudas), 1)
        self.assertIn("sem conseguir ler o grupo do embarcador", ajudas[0])

    def test_gateway_fora_12_minutos_le_a_resposta_sem_marca(self):
        caso = self.fora_do_ar(12)
        self.rodar(12, envio_real=True)
        self.assertEqual((self.marcas(caso), self.do_tipo(caso, "POSSIVEL_RESPOSTA"), self.ordens()), ([{}], [], []))

    def test_teto_de_gasto_estourado(self):
        for volta in (18, 14 * 60 + 1):   # orcamento aumentado, e renovado a meia-noite
            with self.subTest(volta):
                self.insistir()
                caso = self.liberavel()
                self.cliente.gatilhos.clear()
                casos.somar_gasto(self.conn, T0.date(), 5.0)
                for minuto in (0, volta - 2):   # 841 = 00:01
                    self.rodar(minuto, envio_real=True, teto_gasto_dia_usd=5)
                self.assertEqual(self.cliente.gatilhos, [])
                self.enviados.clear()
                self.rodar(volta, envio_real=True, teto_gasto_dia_usd=50 if volta == 18 else 5)
                self.assertEqual((self.ordens(), len(self.do_tipo(caso, "POSSIVEL_RESPOSTA"))), ([], 3))   # um por grupo
                self.assertNotIn(self.LIBERAR, self.cliente.gatilhos)
                self.assertEqual(len([g for g, _, _ in self.enviados if g == TRAT]), 1)
                if volta == 18:
                    self.nao_libera(caso, 19, teto_gasto_dia_usd=50)
                casos.encerrar(self.conn, caso, "x", T0)
                self.conn.execute("DELETE FROM assistente_gasto")
                self.conn.commit()

    def test_grupo_nunca_lido_por_inteiro_conta_como_buraco(self):
        self.insistir()
        caso = self.caso_aguardando_embarcador(21, 2)
        self.conn.execute("DELETE FROM ouvidos_lidos")
        self.conn.commit()
        self.nao_libera(caso, 0, 1)
        self.assertEqual(len(self.do_tipo(caso, "POSSIVEL_RESPOSTA")), 1)

    def test_caso_avisado_depois_do_buraco_nao_e_marcado(self):
        caso = self.caso_aguardando_embarcador(10)
        ouvidos.marcar_lido(self.conn, EMB, T0 - timedelta(hours=1))
        self.rodar()
        self.assertEqual(self.do_tipo(caso, "POSSIVEL_RESPOSTA"), [])

    # F2 -------------------------------------------------------------------------
    def test_remetente_nao_identificado(self):
        self.insistir()
        caso = self.liberavel()
        self.triagem_ignora()
        self.gateway(EMB, [_msg("pode aguardar", "x", author="grupo@g.us")])
        self.nao_libera(caso, 0, 1)
        evento, = self.do_tipo(caso, "MENSAGEM")
        self.assertEqual((evento["papel"], evento["dados"]), ("OUTRO", {"possivel_resposta": True}))
        self.assertIn("possivel resposta do embarcador", self.cliente.gatilhos[0])
        self.assertIn("pode aguardar", self.cliente.fichas[0])

    # F3 e F4 --------------------------------------------------------------------
    def dois_casos(self):
        """O primeiro com relogio vencido; o segundo, do mesmo grupo, sem relogio."""
        self.insistir()
        return self.liberavel(), self.caso_aberto(EMB, "EMBARCADOR", codigo="PS-200", grupo_embarcador_id=EMB)

    def test_ok_sem_dizer_de_qual_pedido_que_a_triagem_ignora(self):
        a, b = self.dois_casos()
        self.triagem_ignora()
        self.gateway(EMB, [msg_emb("ok")])
        self.nao_libera(a, 0, 1)
        self.assertEqual((self.marcas(a), self.marcas(b)), ([{"possivel_resposta": True}], []))

    def test_triagem_manda_para_o_outro_caso_ou_para_caso_novo(self):
        for novo in (False, True):
            with self.subTest(novo=novo):
                self.cliente.gatilhos.clear()
                self.brutas.clear()
                a, b = self.dois_casos()
                if novo:
                    self.triagem_nova("EMBARCADOR", "nao libera")
                else:
                    self.triagem_caso(b)
                self.gateway(EMB, [msg_emb("nao libera")])
                self.nao_libera(a, 0, 1)
                self.assertEqual(self.marcas(a), [{"possivel_resposta": True}])
                outro = self.conn.execute("SELECT MAX(id) FROM assistente_casos").fetchone()[0]
                self.assertEqual((outro == b, self.marcas(outro)), (not novo, [{"varios_casos": True}]))
                self.conn.execute("UPDATE assistente_casos SET situacao = 'ENCERRADO'")
                self.conn.commit()

    def dois_com_relogio(self):
        """Dois casos de parada do mesmo motorista e do mesmo embarcador, os dois com o relogio vencido."""
        self.insistir()
        b = self.caso_de_parada_aberto(parada_id=self.parada_id("PS-200"), codigo="PS-200")
        casos.atualizar(self.conn, b, situacao="AGUARDANDO_EMBARCADOR", relogio="PADRAO", cobrancas=2,
                        primeiro_aviso_em=T0 - timedelta(minutes=21))
        casos.agendar_lembrete(self.conn, b, T0, fer.MOTIVO_RELOGIO)
        return self.liberavel(), b

    def test_codigo_de_um_caso_e_possivel_resposta_no_outro(self):
        a, b = self.dois_com_relogio()
        self.triagem_caso(a)   # mesmo com a triagem errada
        self.gateway(EMB, [msg_emb("PS-200 pode voltar, o outro aguarda")])
        for minuto in (0, 1):
            self.rodar(minuto, envio_real=True)
        self.assertEqual((self.marcas(a), self.marcas(b), self.ordens()), ([{"possivel_resposta": True}], [{}], []))
        self.assertEqual([e["texto"] for e in self.do_tipo(a, "GATILHO")][1:], [self.PEDIR])

    def test_equipe_fala_no_grupo_do_embarcador(self):
        """Citando o envio do caso ou nao, com a triagem ignorando ou mandando para outro caso: a fala chega nele."""
        for cita, ignora in ((True, True), (True, False), (False, True)):
            with self.subTest(cita=cita, ignora=ignora):
                self.brutas.clear()
                a, b = self.dois_casos()
                casos.registrar_evento(self.conn, a, "ACAO", T0, papel="ASSISTENTE", texto="Avisei.", wa_id=f"WA-{a}")
                if ignora:
                    self.triagem_ignora()
                else:
                    self.triagem_caso(b)
                self.gateway(EMB, [msg_equipe("segura o motorista", citada_id=f"WA-{a}" if cita else None)])
                for minuto in (0, 1, 2):
                    self.rodar(minuto, envio_real=True)
                self.assertEqual((self.ordens(), self.marcas(a)), ([], [{} if cita else {"possivel_resposta": True}]))
                self.assertEqual((self.obter(a)["equipe_assumiu"], self.marcas(b)), (int(cita), []))
                self.conn.execute("UPDATE assistente_casos SET situacao = 'ENCERRADO'")
                self.conn.commit()

    def test_equipe_sem_dizer_de_qual_caso_nao_assume_nenhum(self):
        a, b = self.dois_com_relogio()
        self.triagem_caso(b)
        self.gateway(EMB, [msg_equipe("segura o motorista")])
        self.rodar(envio_real=True)
        for caso in (a, b):
            self.assertEqual((self.marcas(caso), self.obter(caso)["equipe_assumiu"]), ([{"possivel_resposta": True}], 0))
            self.assertIn((fer.MOTIVO_RELOGIO, _hora(0)), self.pendentes(caso))
        self.assertEqual(len(self.cliente.gatilhos), 2)
        self.assertIn("a equipe pode ter falado deste caso", self.cliente.gatilhos[0])
        self.nao_libera(a, 1)

    # G4 -------------------------------------------------------------------------
    def test_codigo_no_tratativas_liga_a_fala_ao_caso(self):
        a, b = self.dois_com_relogio()
        for texto, marcas in (("segura o PS-100", ([{}], [])), ("segura ele", ([], [])),
                              ("segura o PS-100 e o PS-200", ([{"varios_casos": True}], [{"varios_casos": True}]))):
            with self.subTest(texto):
                self.conn.execute("DELETE FROM assistente_eventos")
                self.conn.commit()
                self.brutas.clear()
                self.gateway(TRAT, [msg_equipe(texto)])
                with mock.patch.object(aw.agente, "rodar_caso"):
                    self.rodar(envio_real=True)
                self.assertEqual((self.marcas(a), self.marcas(b)), marcas)
                self.assertLessEqual({e["papel"] for e in self.do_tipo(a, "MENSAGEM")}, {"EQUIPE"})

    # G1 -------------------------------------------------------------------------
    def test_buraco_no_tratativas_ou_no_grupo_do_motorista(self):
        for grupo, papel, ajuda in ((TRAT, "TRATATIVAS", "sem conseguir ler este grupo"),
                                    ("g-mot", "MOTORISTA", "sem conseguir ler o grupo do motorista")):
            with self.subTest(papel):
                self.insistir()
                self.brutas.clear()
                self.enviados.clear()
                self.cliente.gatilhos.clear()
                ouvidos.garantir_tabelas(self.conn)
                self.conn.execute("DELETE FROM ouvidos_lidos")
                caso = self.caso_aguardando_embarcador(3, 2)
                casos.registrar_evento(self.conn, caso, "ACAO", T0, papel="ASSISTENTE", texto="Informe", wa_id="W9")
                self.rodar(envio_real=True)
                self.gateway(grupo, None)
                with self.assertLogs("nucleo", "WARNING"):
                    for minuto in range(1, 18):
                        self.rodar(minuto, envio_real=True)
                self.brutas.clear()
                self.gateway(grupo, [msg_equipe("segura ele", citada_id="W9",
                                                timestamp=(T0 + timedelta(minutes=1)).timestamp())])
                self.enviados.clear()
                self.nao_libera(caso, 18, 19, 20, 25)
                evento, = self.do_tipo(caso, "POSSIVEL_RESPOSTA")
                self.assertEqual(evento["dados"], {"possivel_resposta": True, "grupo": papel})
                self.assertIn("a equipe pode ter falado deste caso", self.cliente.gatilhos[0])
                self.assertEqual([ajuda in t for g, t, _ in self.enviados if g == TRAT], [True])
                casos.encerrar(self.conn, caso, "x", T0)

    def test_buraco_no_tratativas_conta_mesmo_com_o_relogio_recomecado(self):
        caso = self.caso_aguardando_embarcador(-15)   # avisado de novo as 10h15; o Tratativas so foi lido ate as 10h
        ouvidos.marcar_lido(self.conn, TRAT, T0)
        ouvidos.marcar_lido(self.conn, EMB, T0 + timedelta(minutes=19))
        ouvidos.marcar_lido(self.conn, "g-mot", T0 + timedelta(minutes=19))
        self.rodar(20)
        self.assertEqual([e["dados"]["grupo"] for e in self.do_tipo(caso, "POSSIVEL_RESPOSTA")], ["TRATATIVAS"])

    # H1 -------------------------------------------------------------------------
    def test_remetente_nao_identificado_no_grupo_do_motorista(self):
        self.insistir()
        for no_meio in (False, True):   # ja la no comeco da rodada, ou chega antes do lembrete do relogio
            with self.subTest(no_meio=no_meio):
                self.brutas.clear()
                self.cliente.gatilhos.clear()
                caso = self.caso_aguardando_embarcador(21, 2)
                self.triagem_ignora()
                original, vezes = Base._listar, []

                def listar(cfg, grupo_id, desde, **opcoes):
                    if grupo_id == "g-mot":
                        vezes.append(1)
                        if len(vezes) == 1 + no_meio:
                            self.gateway("g-mot", [_msg("segura ele ai", "5511900000077")])
                    return original(self, cfg, grupo_id, desde, **opcoes)
                self._listar = listar
                self.nao_libera(caso, 0, 1)
                evento, = self.do_tipo(caso, "MENSAGEM")
                self.assertEqual((evento["papel"], evento["texto"], evento["dados"]),
                                 ("OUTRO", "segura ele ai", {"possivel_resposta": True, "grupo": "MOTORISTA"}))
                self.assertEqual(self.obter(caso)["equipe_assumiu"], 0)
                self.assertIn("a equipe pode ter falado", self.cliente.gatilhos[0])
                casos.encerrar(self.conn, caso, "x", T0)

    # H2 -------------------------------------------------------------------------
    def test_buraco_antes_do_primeiro_aviso(self):
        for grupo in (TRAT, "g-mot"):
            with self.subTest(grupo):
                self.insistir()
                self.brutas.clear()
                self.cliente.gatilhos.clear()
                caso = self.caso_de_parada_aberto()
                for lido in (TRAT, "g-mot", EMB):
                    ouvidos.marcar_lido(self.conn, lido, T0 + timedelta(minutes=0 if lido == grupo else 17))
                self.rodar(18, envio_real=True)
                self.assertEqual(len(self.do_tipo(caso, "POSSIVEL_RESPOSTA")), 1)
                casos.atualizar(self.conn, caso, situacao="AGUARDANDO_EMBARCADOR", relogio="PADRAO", cobrancas=2,
                                primeiro_aviso_em=T0 + timedelta(minutes=19))
                self.nao_libera(caso, 20, 30, 40, 41)
                casos.encerrar(self.conn, caso, "x", T0)

    def test_buraco_no_grupo_do_embarcador_so_marca_caso_com_relogio(self):
        caso = self.caso_de_parada_aberto()
        for lido in (TRAT, "g-mot"):
            ouvidos.marcar_lido(self.conn, lido, T0 + timedelta(minutes=17))
        self.rodar(18)
        self.assertEqual(self.do_tipo(caso, "POSSIVEL_RESPOSTA"), [])

    # H3 -------------------------------------------------------------------------
    def tres_casos_e_buraco(self):
        a = self.caso_de_parada_aberto()
        b = self.caso_de_parada_aberto(parada_id=self.parada_id("PS-200"), codigo="PS-200")
        c = self.caso_aberto("g-mot")
        for lido in ("g-mot", EMB):
            ouvidos.marcar_lido(self.conn, lido, T0 + timedelta(minutes=17))
        ouvidos.marcar_lido(self.conn, TRAT, T0)
        return a, b, c

    def test_buraco_no_tratativas_pede_ajuda_uma_vez_com_todos_os_casos(self):
        ids = self.tres_casos_e_buraco()
        for minuto in (18, 19, 28, 29):
            self.rodar(minuto, envio_real=True)
        (grupo, texto, _), = self.enviados
        self.assertEqual((grupo, texto.count("FRESHLOG + João")), (TRAT, 3))
        for trecho in ("sem conseguir ler este grupo", "PS-100", "PS-200", "local fechado"):
            self.assertIn(trecho, texto)
        for caso in ids:
            self.assertEqual((self.pendentes(caso), self.obter(caso)["situacao"]), ([], "ABERTO"))
        # a resposta que cita o pedido vale para os tres; com o codigo de um, so nele serve de citacao
        self.gateway(TRAT, [msg_equipe(t, citada_id="WA1", timestamp=(T0 + timedelta(minutes=29)).timestamp())
                            for t in ("segura todos", "PS-200 pode voltar")])
        self.rodar(30, envio_real=True)
        varios = {"varios_casos": True}
        self.assertEqual([self.marcas(caso) for caso in ids], [[varios, varios], [varios, {}], [varios, varios]])

    def test_cada_caso_guarda_so_a_propria_linha_do_pedido_de_ajuda_do_buraco(self):
        proprios = {}
        for codigo, assunto, remetente, grupo in (("PS-100", "local fechado", 5, EMB),
                                                  ("PS-200", "nota recusada", 8, "EMB8@g.us"),
                                                  ("PS-300", "fila na doca", 9, "EMB9@g.us")):
            caso = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g-mot", assunto=assunto, agora=T0, codigo=codigo,
                               sender_id=remetente, grupo_embarcador_id=grupo)
            proprios[caso] = (codigo, assunto)
        for lido in ("g-mot", EMB):
            ouvidos.marcar_lido(self.conn, lido, T0 + timedelta(minutes=17))
        ouvidos.marcar_lido(self.conn, TRAT, T0)
        self.rodar(18, envio_real=True)
        (grupo, enviado, _), = self.enviados
        self.assertEqual(grupo, TRAT)
        for caso, (codigo, assunto) in proprios.items():
            self.assertIn(f"FRESHLOG + João - {codigo} - {assunto}", enviado)
            evento, = self.do_tipo(caso, "ACAO")
            self.assertEqual((evento["wa_id"], evento["texto"]),
                             ("WA1", f"{aw.TEXTO_BURACO['TRATATIVAS']}\nFRESHLOG + João - {codigo} - {assunto}"))
            for outro in set(proprios) - {caso}:
                for trecho in proprios[outro]:
                    self.assertNotIn(trecho, json.dumps(self.do_tipo(caso, "ACAO"), ensure_ascii=False))
        self.assertEqual(casos.casos_do_envio(self.conn, "WA1"), set(proprios))

    def test_ajuda_do_buraco_que_nao_saiu_e_reenviada_uma_vez(self):
        ids = self.tres_casos_e_buraco()
        self.envio_falha = True
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(18, envio_real=True)
        self.assertEqual([self.pendentes(caso) for caso in ids], [[(fer.MOTIVO_AJUDA, _hora(28))]] * 3)
        self.envio_falha = False
        for minuto in (28, 29, 38):
            self.rodar(minuto, envio_real=True)
        (_, texto, _), = self.enviados
        self.assertIn("PS-200", texto)
        self.assertEqual([self.pendentes(caso) for caso in ids], [[]] * 3)

    def test_buraco_lista_so_os_casos_do_grupo(self):
        self.segundo_motorista()
        a = self.caso_de_parada_aberto()
        b = self.caso_aberto("g-mot2")
        for lido in (TRAT, EMB):
            ouvidos.marcar_lido(self.conn, lido, T0 + timedelta(minutes=17))
        for lido in ("g-mot", "g-mot2"):
            ouvidos.marcar_lido(self.conn, lido, T0)
        self.rodar(18, envio_real=True)
        self.assertEqual([("João" in t, "Bia" in t) for _, t, _ in self.enviados], [(True, False), (False, True)])
        self.assertEqual([len(self.do_tipo(caso, "POSSIVEL_RESPOSTA")) for caso in (a, b)], [1, 1])

    def test_caso_do_proprio_tratativas_nao_e_marcado(self):
        caso = self.caso_aberto(TRAT)
        self.rodar(18, envio_real=True)
        self.assertEqual((self.do_tipo(caso, "POSSIVEL_RESPOSTA"), self.enviados), ([], []))

    # G2 -------------------------------------------------------------------------
    def test_grupo_do_motorista_ilegivel(self):
        self.insistir()
        for motivo, gatilhos in ((fer.MOTIVO_RELOGIO, []), ("ver a porta", ["lembrete: ver a porta"])):
            with self.subTest(motivo):
                caso = self.caso_aguardando_embarcador(21, 2, motivo=motivo)
                self.gateway("g-mot", None)
                with self.assertLogs("nucleo", "WARNING"):
                    self.rodar(envio_real=True)
                self.assertEqual((self.cliente.gatilhos, self.ordens()), (gatilhos, []))
                if gatilhos:
                    self.assertIn("nao pode ser lido", self.do_tipo(caso, "RECUSA")[0]["texto"])
                else:
                    self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_RELOGIO, _hora(0))])
                casos.encerrar(self.conn, caso, "x", T0)

    def test_equipe_escreve_no_grupo_do_motorista_no_meio_da_rodada(self):
        self.insistir()
        for motivo in (fer.MOTIVO_RELOGIO, "ver a porta"):
            with self.subTest(motivo):
                self.brutas.clear()
                caso = self.caso_aguardando_embarcador(21, 2, motivo=motivo)
                original, vezes = Base._listar, []

                def listar(cfg, grupo_id, desde, **opcoes):
                    if grupo_id == "g-mot":
                        vezes.append(1)
                        if len(vezes) == 2:
                            self.gateway("g-mot", [msg_equipe("segura ele ai")])
                    return original(self, cfg, grupo_id, desde, **opcoes)
                self._listar = listar
                self.rodar(envio_real=True)
                self.assertEqual((self.ordens(), self.marcas(caso), self.obter(caso)["equipe_assumiu"]), ([], [{}], 1))
                casos.encerrar(self.conn, caso, "x", T0)

    # G5 -------------------------------------------------------------------------
    def pausa_e_silencio(self, base, citacao):
        """O agente faz o motorista aguardar citando a fala; depois cobra quando o relogio manda e tenta liberar."""
        original = self.cliente.beta.messages.create

        def agente(**pedido):
            if len(pedido["messages"]) == 1:
                gatilho = json.loads(pedido["messages"][0]["content"].split("<motivo_da_chamada>\n")[1].split("\n</")[0])
                acao_do_agente = usa("dar_ordem_final", self.ORDEM)
                if gatilho == "mensagens novas":
                    acao_do_agente = usa("dar_ordem_final", {**self.ORDEM, "ordem": "AGUARDAR", "base": base,
                                                             "citacao": citacao, "texto": "Aguarde um pouco."})
                elif gatilho.startswith(fer.GATILHO_COBRANCA):
                    acao_do_agente = usa("enviar_ao_embarcador", {"texto": "Alguma novidade?", "situacao": "OUTRA",
                                                                  "espera_resposta": True})
                self.cliente.respostas = [acao_do_agente, fim("ok")]
            return original(**pedido)
        self.cliente.beta.messages.create = agente
        for minuto in range(37):
            self.rodar(minuto, envio_real=True)
        self.assertEqual(self.cliente.gatilhos[:4], ["mensagens novas"] + [fer.GATILHO_COBRANCA] * 3)
        return [t for g, t, _ in self.enviados if g == "g-mot"]

    def test_fala_da_equipe_nao_some_quando_o_relogio_recomeca(self):
        caso = self.equipe_responde("segura ele, estou ligando la", "AGUARDANDO_EMBARCADOR")
        textos = self.pausa_e_silencio("ORIENTACAO_EQUIPE", "segura ele, estou ligando la")
        self.assertEqual((len(textos), self.cliente.gatilhos[4:]), (1, [self.PEDIR]))
        self.assertIn("a equipe ja falou", self.do_tipo(caso, "RECUSA")[0]["texto"])

    def test_embarcador_que_pediu_tempo_e_sumiu_ainda_libera(self):
        caso = self.caso_aguardando_embarcador(10, 1)
        self.triagem_caso(caso)
        self.gateway(EMB, [msg_emb("aguarda uns 10 minutos")])
        textos = self.pausa_e_silencio("PALAVRA_EMBARCADOR", "aguarda uns 10 minutos")
        self.assertEqual((len(textos), self.cliente.gatilhos[4:]), (2, [self.LIBERAR]))

    def test_resposta_que_cita_o_envio_vai_para_o_caso_dele(self):
        a, b = self.dois_casos()
        casos.registrar_evento(self.conn, a, "ACAO", T0, papel="ASSISTENTE", texto="Avisei.", wa_id="WA-A")
        self.triagem_ignora()
        self.gateway(EMB, [msg_emb("pode voltar", citada_id="WA-A")])
        self.rodar(envio_real=True)
        self.assertEqual((self.marcas(a), self.marcas(b), self.ordens()), ([{}], [], []))

    def test_um_caso_so_e_a_triagem_manda_para_ele(self):
        caso = self.liberavel()
        self.triagem_caso(caso)
        self.gateway(EMB, [msg_emb("pode voltar")])
        self.rodar(envio_real=True)
        self.assertEqual((self.marcas(caso), self.ordens(), self.cliente.gatilhos), ([{}], [], ["mensagens novas"]))

    def test_triagem_falha_com_outro_caso_aberto_sem_relogio(self):
        a, b = self.dois_casos()
        self.gateway(EMB, [msg_emb("pode voltar")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(envio_real=True)
        self.assertEqual((self.marcas(a), self.marcas(b), self.ordens()), ([{"possivel_resposta": True}], [], []))

    # F5 -------------------------------------------------------------------------
    def equipe_responde(self, texto, situacao="AGUARDANDO_EQUIPE"):
        caso = self.caso_aguardando_embarcador(25, 2, situacao=situacao)
        casos.registrar_evento(self.conn, caso, "ACAO", T0 - timedelta(minutes=1), papel="ASSISTENTE", texto="Libero?",
                               wa_id="W9")
        self.gateway(TRAT, [msg_equipe(texto, citada_id="W9")])
        return caso

    def test_equipe_manda_segurar(self):
        self.insistir()
        caso = self.equipe_responde("segura ele, estou ligando la")
        self.rodar(envio_real=True)
        self.assertEqual((self.cliente.gatilhos, self.ordens()), (["mensagens novas"], []))
        self.nao_libera(caso, 1)

    def test_equipe_manda_segurar_no_meio_da_rodada(self):
        """A resposta chega ao gateway depois da leitura do comeco da rodada e antes do lembrete do relogio."""
        original = self._listar
        for situacao in ("AGUARDANDO_EMBARCADOR", "AGUARDANDO_EQUIPE"):   # informe, que nao para o relogio, e pergunta
            with self.subTest(situacao):
                self.insistir()
                self.brutas.clear()
                self.cliente.gatilhos.clear()
                leituras = []

                def listar(cfg, grupo_id, desde, **opcoes):
                    leituras.append(grupo_id)
                    lidas = original(cfg, grupo_id, desde, **opcoes)
                    return [] if leituras == [grupo_id] or leituras.count(TRAT) == 1 and grupo_id == TRAT else lidas
                caso = self.equipe_responde("segura ele, estou ligando la", situacao)
                self._listar = listar
                self.rodar(envio_real=True)
                self.assertEqual(self.ordens(), [])
                if situacao == "AGUARDANDO_EMBARCADOR":
                    self.assertEqual(self.cliente.gatilhos, ["mensagens novas"])
                    self.assertIn((fer.MOTIVO_RELOGIO, _hora(0)), self.pendentes(caso))
                self.nao_libera(caso, 1, 2, 3, 4, 5, 6)
                casos.encerrar(self.conn, caso, "x", T0)

    def test_tratativas_que_nao_se_le_segura_a_liberacao(self):
        self.insistir()
        for problema in ("gateway fora", "retida"):
            with self.subTest(problema):
                self.brutas.clear()
                self.enviados.clear()
                caso = self.liberavel()
                self.gateway(TRAT, None if problema == "gateway fora" else [
                    _msg("segura", "x", author="1@lid", timestamp=(T0 - timedelta(minutes=1)).timestamp())])
                with mock.patch.object(ouvidos, "telefone_do_autor", return_value=""), \
                        self.assertLogs("nucleo", "WARNING"):
                    self.rodar(envio_real=True)
                self.assertEqual((self.cliente.gatilhos, self.ordens(), self.pendentes(caso)),
                                 ([], [], [(fer.MOTIVO_RELOGIO, _hora(0))]))
                casos.encerrar(self.conn, caso, "x", T0)

    def test_tratativas_que_segue_sem_leitura_pede_ajuda_uma_vez(self):
        caso = self.liberavel()
        self.gateway(TRAT, None)
        with self.assertLogs("nucleo", "WARNING"):
            for minuto in (0, 10, 11):
                self.rodar(minuto, envio_real=True)
        (grupo, texto, _), = self.enviados
        self.assertEqual((grupo, self.cliente.chamadas, self.pendentes(caso)),
                         (TRAT, 0, [(fer.MOTIVO_RELOGIO, _hora(0))]))
        self.assertIn("Não consegui tratar este caso", texto)

    def test_cobranca_nao_depende_do_tratativas(self):
        self.caso_aguardando_embarcador(8)
        self.gateway(TRAT, None)
        with self.assertLogs("nucleo", "WARNING"):
            self.rodar(envio_real=True)
        self.assertEqual(self.cliente.gatilhos, [fer.GATILHO_COBRANCA])

    def test_sombra_sem_o_tratativas_na_leitura_ainda_simula_a_liberacao(self):
        self.liberavel()
        self.rodar(grupos_sombra=["g-mot", EMB])
        self.assertEqual(self.cliente.gatilhos, [self.LIBERAR])

    def test_ordem_que_cita_a_equipe_continua_aceita(self):
        self.equipe_responde("manda ele seguir a rota")
        self.cliente.agente([usa("dar_ordem_final", {**self.ORDEM, "base": "ORIENTACAO_EQUIPE",
                                                     "citacao": "manda ele seguir a rota"}), fim("ok")])
        self.rodar(envio_real=True)
        self.assertEqual(self.ordens(), ["g-mot"])


class TestPendencia(Base):
    """I1, I2 e I3: nada se perde entre a leitura, o agente e o pedido de ajuda."""
    def test_processo_que_morre_antes_do_agente_acorda_o_caso_na_rodada_seguinte(self):
        self.gateway("g-mot", [msg_motorista("fechado")])
        self.triagem_nova("INTERNO", "local fechado")
        with mock.patch.object(aw.agente, "rodar_caso", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.rodar()
        self.brutas.clear()
        self.rodar(1)
        self.rodar(2)
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas"])

    def test_agente_que_falhou_nao_e_repetido_a_cada_minuto(self):
        self.gateway("g-mot", [msg_motorista("fechado")])
        self.triagem_nova("INTERNO", "local fechado")
        self.cliente.agente_explode()
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar()
        self.rodar(1)
        self.assertEqual(self.cliente.chamadas_do_agente, 1)

    def test_grupo_fora_da_leitura_vira_erro_e_pedido_de_ajuda(self):
        caso = self.caso_de_parada_aberto()
        self.gateway(EMB, [msg_emb("pode voltar")])
        self.triagem_caso(caso)
        with mock.patch.object(ouvidos, "grupos_lidos") as lidos, \
                self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            lidos.side_effect = lambda *a: [g for g in ouvidos_grupos(*a) if g["grupo_id"] != "g-mot"]
            self.rodar(envio_real=True)
            self.rodar(1, envio_real=True)
        self.assertEqual([e["texto"] for e in self.do_tipo(caso, "ERRO")], ["GrupoForaDaLeitura"])
        self.assertEqual([g for g, _, _ in self.enviados], [TRAT])

    def test_caso_que_nao_abre_vira_erro_e_pedido_de_ajuda(self):
        self.gateway("g-mot", [msg_motorista("fechado")])
        self.triagem_nova("INTERNO", "local fechado")
        ouvidos.marcar_lido(self.conn, TRAT, T0)   # sem buraco: a primeira consulta ao caso e a que falha
        obter, falhas = casos.obter, [sqlite3.OperationalError("database is locked")]

        def travado(conn, caso_id):
            if falhas:
                raise falhas.pop()
            return obter(conn, caso_id)
        with mock.patch.object(casos, "obter", travado), self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(envio_real=True)
        caso = self.unico_caso()["id"]
        self.assertEqual(([e["texto"] for e in self.do_tipo(caso, "ERRO")], len(self.enviados)), (["OperationalError"], 1))

    def ajuda_que_nao_saiu(self):
        self.gateway("g-mot", [msg_motorista("fechado")])
        self.triagem_nova("PARADA", "local fechado")
        self.cliente.agente_explode()
        self.envio_falha = True
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(envio_real=True)
        caso = self.unico_caso()["id"]
        self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_AJUDA, _hora(10))])
        return caso

    def test_ajuda_que_nao_saiu_e_reenviada_sem_a_ia(self):
        caso = self.ajuda_que_nao_saiu()
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(10, envio_real=True)
        self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_AJUDA, _hora(20))])
        self.envio_falha = False
        self.rodar(20, envio_real=True)
        self.rodar(21, envio_real=True)
        (grupo, texto, _), = self.enviados
        self.assertEqual((grupo, self.cliente.chamadas_do_agente), (TRAT, 1))
        self.assertIn("Não consegui tratar este caso. Podem assumir?", texto)
        self.assertNotIn(fer.MOTIVO_AJUDA, [m for m, _ in self.pendentes(caso)])

    def test_erro_dentro_do_pedido_de_ajuda_ainda_agenda_o_reenvio(self):
        self.gateway("g-mot", [msg_motorista("fechado")])
        self.triagem_nova("PARADA", "local fechado")
        self.cliente.agente_explode()
        self.envio_falha = True
        original = casos.registrar_evento

        def travado(conn, caso_id, tipo, *args, **kw):
            if tipo == "RECUSA":
                raise sqlite3.OperationalError("database is locked")
            return original(conn, caso_id, tipo, *args, **kw)
        with mock.patch.object(casos, "registrar_evento", travado), \
                self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(envio_real=True)
        caso = self.unico_caso()["id"]
        self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_AJUDA, _hora(10))])
        self.envio_falha = False
        self.rodar(10, envio_real=True)
        self.assertEqual([g for g, _, _ in self.enviados], [TRAT])
        self.assertNotIn(fer.MOTIVO_AJUDA, [m for m, _ in self.pendentes(caso)])

    def test_ajuda_de_caso_encerrado_nao_sai(self):
        caso = self.ajuda_que_nao_saiu()
        casos.encerrar(self.conn, caso, "RESOLVIDO", T0)
        self.envio_falha = False
        self.rodar(10, envio_real=True)
        self.assertEqual((self.enviados, self.pendentes(caso)), ([], []))

    def test_falha_no_meio_da_leitura_nao_trata_a_mensagem_duas_vezes(self):
        self.gateway("g-mot", [msg_motorista("fechado"), msg_motorista("PS-100")])
        self.triagem_nova("PARADA", "local fechado")
        for alvo, funcao in ((casos, "registrar_evento"), (ouvidos, "registrar")):
            with self.subTest(funcao):
                original, falhas = getattr(alvo, funcao), [1]

                def travado(*args, **kw):
                    if falhas and "PS-100" in (kw.get("texto"), args[1]["texto"] if alvo is ouvidos else ""):
                        falhas.pop()
                        raise sqlite3.OperationalError("database is locked")
                    return original(*args, **kw)
                with mock.patch.object(alvo, funcao, travado), \
                        self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
                    self.assertEqual(self.rodar()["erros"], 1)
                caso = self.unico_caso()["id"]
                self.assertEqual((self.registros(), self.cursores()), ({"m1": "CASO"}, {"g-mot": "2026-12-28 09:59:01"}))
                self.triagem_caso(caso)
                self.rodar(1)
                self.assertEqual(self.unico_caso()["id"], caso)
                self.assertEqual([e["texto"] for e in self.do_tipo(caso, "MENSAGEM")], ["fechado", "PS-100"])
                for tabela in ("assistente_casos", "assistente_eventos", "ouvidos_mensagens", "ouvidos_cursor"):
                    self.conn.execute(f"DELETE FROM {tabela}")
                self.conn.commit()
                self.triagem_nova("PARADA", "local fechado")


class TestRelogioComAEquipe(Base):
    """I4: perguntar a equipe nao para o relogio do embarcador."""
    def test_resposta_da_equipe_devolve_o_relogio_e_para_de_cobra_la(self):
        # avisado 9h57, pergunta as 10h00, resposta 10h06
        caso = self.caso_aguardando_embarcador(3)
        casos.cancelar_lembretes(self.conn, caso, T0)
        casos.agendar_lembrete(self.conn, caso, T0 + timedelta(minutes=4), fer.MOTIVO_RELOGIO)
        ctx = fer.Contexto(conn=self.conn, config=self.config(envio_real=True), caso=self.obter(caso),
                           grupo={"papel": "MOTORISTA"}, agora=T0, envio_real=True, enviar=self._envio)
        fer.avisar_tratativas(ctx, "PERGUNTAR", "LOGISTICA", "Libero?")
        self.rodar(4, envio_real=True)
        self.assertEqual((self.cliente.chamadas, self.obter(caso)["situacao"]), (0, "AGUARDANDO_EQUIPE"))
        self.assertIn((fer.MOTIVO_RELOGIO, _hora(9)), self.pendentes(caso))
        self.gateway(TRAT, [msg_equipe("vou ver", citada_id="WA1", timestamp=(T0 + timedelta(minutes=6)).timestamp())])
        self.rodar(7, envio_real=True)
        self.assertEqual((self.obter(caso)["situacao"], self.pendentes(caso), self.cliente.gatilhos),
                         ("AGUARDANDO_EMBARCADOR", [(fer.MOTIVO_RELOGIO, _hora(9))], ["mensagens novas"]))
        self.rodar(9, envio_real=True)
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas", fer.GATILHO_COBRANCA])

    def test_resposta_da_equipe_sem_relogio_deixa_o_caso_aberto(self):
        caso = self.caso_com_pergunta_no_tratativas(wa_id="W9")
        casos.agendar_lembrete(self.conn, caso, T0, fer.MOTIVO_TRATATIVAS)
        self.gateway(TRAT, [msg_equipe("libera", citada_id="W9")])
        self.rodar()
        self.assertEqual((self.obter(caso)["situacao"], self.pendentes(caso), self.cliente.gatilhos),
                         ("ABERTO", [], ["mensagens novas"]))

    def test_falha_da_ia_na_cobranca_nao_para_o_relogio(self):
        caso = self.caso_aguardando_embarcador(7)
        self.cliente.agente_explode()
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(envio_real=True)
        self.assertEqual((self.obter(caso)["situacao"], [g for g, _, _ in self.enviados]), ("AGUARDANDO_EMBARCADOR", [TRAT]))
        self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_RELOGIO, _hora(5))])
        self.cliente.explode = False
        self.rodar(7, envio_real=True)
        self.assertEqual(self.cliente.gatilhos, [fer.GATILHO_COBRANCA] * 2)


class TestIaForaDoAr(Base):
    """I5: um caso e um pedido de ajuda, nao um por leva."""
    def test_tres_levas_com_a_triagem_falhando(self):
        for grupo, fala in (("g-mot", msg_motorista), (EMB, msg_emb)):
            with self.subTest(grupo):
                self.cliente.agente_explode()
                self.enviados.clear()
                for minuto in range(3):
                    quando = (T0 + timedelta(minutes=minuto) - timedelta(seconds=5)).timestamp()
                    self.gateway(grupo, [fala(f"oi {minuto}", timestamp=quando)])
                    with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
                        self.rodar(minuto, envio_real=True)
                caso = self.unico_caso()["id"]
                self.assertEqual((len(self.do_tipo(caso, "MENSAGEM")), len(self.enviados)), (3, 1))
                self.conn.execute("DELETE FROM assistente_casos")
                self.conn.execute("DELETE FROM assistente_eventos")
                self.conn.commit()

    def falhar(self, caso, *minutos):
        self.cliente.agente_explode()
        for minuto in minutos:
            casos.agendar_lembrete(self.conn, caso, T0 + timedelta(minutes=minuto), "ver")
            with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
                self.rodar(minuto, envio_real=True)
        return len(self.enviados)

    def test_agente_falhando_duas_vezes_pede_ajuda_uma(self):
        caso = self.caso_aberto("g-mot")
        self.assertEqual(self.falhar(caso, 0, 5), 1)
        self.assertEqual(self.falhar(caso, 30), 2)

    def test_depois_da_resposta_da_equipe_pode_pedir_de_novo(self):
        caso = self.caso_aberto("g-mot")
        self.assertEqual(self.falhar(caso, 0), 1)
        casos.registrar_evento(self.conn, caso, "MENSAGEM", T0, papel="EQUIPE", texto="tenta de novo")
        self.assertEqual(self.falhar(caso, 5), 2)


class TestFalaEmVariosCasos(Base):
    """S1: a fala da equipe so e citavel no caso de que ela trata."""
    def citavel(self, texto, **extra):
        a = self.caso_aberto("g-mot", codigo="PS-100")
        b = self.caso_aberto("g-mot", codigo="PS-200")
        casos.registrar_evento(self.conn, a, "ACAO", T0, papel="ASSISTENTE", texto="Aguarde.", wa_id="WA-A")
        self.gateway("g-mot", [msg_equipe(texto, **extra)])
        self.rodar()
        self.assertEqual([self.obter(c)["equipe_assumiu"] for c in (a, b)], [1, 1])
        r = [not self.do_tipo(c, "MENSAGEM")[-1]["dados"].get("varios_casos") for c in (a, b)]
        for c in (a, b):
            casos.encerrar(self.conn, c, "x", T0)
        self.conn.execute("DELETE FROM assistente_eventos")   # o id do envio se repete no proximo subteste
        self.conn.commit()
        return r

    def test_so_no_caso_citado_ou_no_unico_codigo_escrito(self):
        for texto, extra, esperado in (("pode voltar", {}, [False, False]),
                                       ("pode voltar", {"citada_id": "WA-A"}, [True, False]),
                                       ("ps 200 pode voltar", {}, [False, True]),
                                       ("PS-100 e PS-200 podem voltar", {}, [False, False]),
                                       ("PS-100-R1 pode voltar", {}, [False, False]),
                                       ("PS-200 pode voltar", {"citada_id": "WA-A"}, [False, False])):
            with self.subTest(texto, **extra):
                self.assertEqual(self.citavel(texto, **extra), esperado)

    def test_com_um_caso_so_nada_muda(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_equipe("pode voltar")])
        self.rodar()
        self.assertEqual(self.do_tipo(caso, "MENSAGEM")[0]["dados"], {})


class TestTetoNoMeio(Base):
    """S2: o teto vale antes de cada chamada, nao so no comeco da rodada."""
    def setUp(self):
        super().setUp()
        custo = mock.patch.object(aw.agente, "custo_usd", return_value=1.0)
        custo.start()
        self.addCleanup(custo.stop)

    def test_estoura_depois_do_primeiro_caso(self):
        a, b = self.caso_aberto("g-mot"), self.caso_aberto("g-mot")
        for caso in (a, b):
            casos.registrar_evento(self.conn, caso, "MENSAGEM", T0, papel="MOTORISTA", texto="oi")
            casos.agendar_lembrete(self.conn, caso, T0, "ver")
        r = self.rodar(envio_real=True, teto_gasto_dia_usd=1)
        self.assertTrue(r["teto_gasto"])
        self.assertEqual((self.cliente.chamadas, len(self.enviados), len(self.pendentes(b))), (1, 1, 1))
        self.rodar(1, envio_real=True, teto_gasto_dia_usd=1)
        self.assertEqual(len(self.enviados), 1)
        self.rodar(2, envio_real=True)   # com o teto folgado, a pendencia do segundo ainda esta la
        self.assertEqual((len(self.do_tipo(a, "GATILHO")), self.do_tipo(b, "GATILHO")[0]["texto"]), (1, "mensagens novas"))

    def test_pedido_de_ajuda_sai_com_o_teto_estourado_no_comeco(self):
        caso = self.caso_aberto("g-mot")
        casos.registrar_evento(self.conn, caso, "ERRO", T0, texto="ErroAgente")
        for motivo in (fer.MOTIVO_AJUDA, "ver"):
            casos.agendar_lembrete(self.conn, caso, T0, motivo)
        casos.somar_gasto(self.conn, T0.date(), 5.0)
        self.assertTrue(self.rodar(envio_real=True)["teto_gasto"])
        textos = [t for _, t, _ in self.enviados]
        self.assertEqual(len(textos), 2)   # o aviso do teto e o pedido
        self.assertIn("Não consegui tratar este caso", textos[1])
        self.assertIn("FRESHLOG + João", textos[1])
        self.assertEqual((self.cliente.chamadas, "ver" in [m for m, _ in self.pendentes(caso)]), (0, True))

    def test_releitura_que_estoura_o_teto_nao_roda_o_agente_nem_perde_a_mensagem(self):
        caso = self.caso_aguardando_embarcador(1)
        casos.registrar_evento(self.conn, caso, "MENSAGEM", T0, papel="MOTORISTA", texto="posso ir?")
        original, vezes = self._listar, []

        def listar(cfg, grupo_id, desde, **opcoes):
            if grupo_id == EMB:
                vezes.append(1)
                if len(vezes) == 2:
                    self.gateway(EMB, [msg_emb("oi")])
            return original(cfg, grupo_id, desde, **opcoes)
        self._listar = listar
        self.triagem_ignora()
        self.rodar(teto_gasto_dia_usd=1)
        self.assertEqual((self.cliente.chamadas, self.cliente.gatilhos), (1, []))
        self.rodar(1)
        gatilho, = self.cliente.gatilhos
        self.assertTrue(gatilho.startswith("mensagens novas; possivel resposta"), gatilho)   # o "oi" ignorado

    def test_teto_atingido_na_releitura_da_equipe_nao_vira_pedido_de_ajuda_por_grupo_ilegivel(self):
        caso = self.caso_aguardando_embarcador(31, 2)
        self.conn.execute("UPDATE assistente_lembretes SET quando = ?", (_hora(-10),))   # parado ha 10 minutos
        self.conn.commit()
        for grupo in ("g-mot", EMB, TRAT):
            ouvidos.marcar_lido(self.conn, grupo, T0 - timedelta(minutes=1))
        original, vezes = self._listar, []

        def listar(cfg, grupo_id, desde, **opcoes):
            if grupo_id == TRAT:
                vezes.append(1)
                if len(vezes) == 2:   # outra rodada, ao mesmo tempo, gastou o resto do dia
                    casos.somar_gasto(self.conn, T0.date(), 5.0)
            return original(cfg, grupo_id, desde, **opcoes)
        self._listar = listar
        self.assertTrue(self.rodar(envio_real=True)["teto_gasto"])
        texto, = (t for _, t, _ in self.enviados)   # so o aviso do teto
        self.assertIn(aw.TEXTO_TETO, texto)
        self.assertEqual((self.do_tipo(caso, "ERRO"), self.cliente.gatilhos), ([], []))
        self.assertEqual(self.pendentes(caso), [(fer.MOTIVO_RELOGIO, _hora(-10))])

    def test_estoura_na_triagem_nao_le_o_grupo_seguinte(self):
        self.gateway("g-mot", [msg_motorista("ok")])
        self.gateway(EMB, [msg_emb("oi")])
        self.triagem_ignora()
        self.rodar(teto_gasto_dia_usd=1)
        self.assertEqual((self.cliente.chamadas, self.registros()), (1, {"m1": "IGNORADA"}))


class TestEncerramento(Base):
    def test_parada_encerra_quando_a_rota_termina(self):
        caso = self.caso_de_parada_aberto(rota_em_andamento=False)
        self.rodar()
        self.assertEqual(self.obter(caso)["desfecho"], "ROTA_ENCERRADA")

    def test_parada_com_rota_em_andamento_continua(self):
        caso = self.caso_de_parada_aberto()
        self.rodar(13 * 60)
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")

    def test_parada_sem_rota_encerra_com_60_minutos_sem_mensagem(self):
        caso = self.caso_aberto("g-mot", "PARADA")
        for minuto, situacao in ((59, "ABERTO"), (60, "ENCERRADO")):
            self.lidos_ate(minuto)   # um buraco de leitura deixaria um pedido de ajuda agendado
            self.rodar(minuto)
            self.assertEqual(self.obter(caso)["situacao"], situacao)
        self.assertEqual(self.obter(caso)["desfecho"], "SEM_NOVIDADE")

    def test_embarcador_por_informar_segura_o_caso_ate_12_horas(self):
        caso = self.caso_de_parada_aberto(rota_em_andamento=False)
        casos.atualizar(self.conn, caso, pendente_informar_embarcador=1)
        self.rodar()
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")
        self.rodar(12 * 60)
        self.assertEqual(self.obter(caso)["desfecho"], "ROTA_ENCERRADA")

    def test_pergunta_interna_sem_mensagem_ha_60_minutos_encerra(self):
        caso = self.caso_aberto("g-mot")
        self.lidos_ate(60)   # lidos ate ali: um buraco de leitura deixaria um pedido de ajuda agendado
        self.assertEqual(self.rodar(60)["encerrados"], 1)
        self.assertEqual(self.obter(caso)["desfecho"], "SEM_NOVIDADE")

    def test_mensagem_nova_recomeca_os_60_minutos(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_motorista("ainda aqui", timestamp=(T0 + timedelta(minutes=30)).timestamp())])
        self.triagem_caso(caso)
        for minuto, situacao in ((30, "ABERTO"), (60, "ABERTO"), (90, "ENCERRADO")):
            self.lidos_ate(minuto)
            self.rodar(minuto)
            self.assertEqual(self.obter(caso)["situacao"], situacao, minuto)

    def test_caso_com_lembrete_por_vencer_nao_encerra_por_inatividade(self):
        caso = self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, caso, T0 + timedelta(minutes=90), "ver se voltou ao galpao")
        self.lidos_ate(60)
        self.rodar(60)
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")

    def test_caso_de_sombra_nao_continua_com_o_envio_real(self):
        caso = self.caso_aguardando_embarcador(7)
        self.conn.execute("UPDATE assistente_casos SET simulado = 1")
        self.conn.commit()
        aw.rodar(self.config(envio_real=True), **self.falsos())
        self.assertEqual((self.obter(caso)["desfecho"], self.cliente.chamadas, self.enviados), ("SOMBRA", 0, []))


class TestFalhas(Base):
    def test_gateway_fora_num_grupo_nao_para_os_outros(self):
        self.segundo_motorista()
        self.gateway("g-mot", None)
        self.gateway("g-mot2", [msg_motorista("oi")])
        self.triagem_ignora()
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            r = aw.rodar(self.config(grupos_sombra=["g-mot", "g-mot2"]), **self.falsos())
        self.assertEqual((r["erros"], r["grupos_lidos"]), (1, 1))

    def test_falha_do_agente_vira_erro_e_aviso_ao_tratativas(self):
        self.gateway("g-mot", [msg_motorista("socorro")])
        self.triagem_nova("INTERNO", "ajuda")
        self.cliente.agente_explode()
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING") as logs:
            r = aw.rodar(self.config(envio_real=True), **self.falsos())
        self.assertEqual(r["erros"], 1)
        (grupo, texto, mencoes), = self.enviados
        self.assertEqual((grupo, mencoes), (TRAT, [acao.LOGISTICA]))
        for trecho in ("Não consegui tratar este caso. Podem assumir?", "ajuda", "socorro", "FRESHLOG + João"):
            self.assertIn(trecho, texto)
        caso = self.unico_caso()
        self.assertEqual((caso["situacao"], [e["texto"] for e in self.do_tipo(caso["id"], "ERRO")]),
                         ("AGUARDANDO_EQUIPE", ["ErroAgente"]))
        for segredo in ("secreto", "socorro", "5511"):
            self.assertNotIn(segredo, "\n".join(logs.output))

    def test_falha_num_caso_nao_para_os_outros(self):
        a, b = self.caso_aberto("g-mot"), self.caso_aberto("g-mot")
        for caso in (a, b):
            casos.agendar_lembrete(self.conn, caso, T0, "ver")
        self.cliente.agente([ia.parou("refusal"), fim("ok")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.assertEqual(self.rodar()["erros"], 1)
        self.assertEqual((len(self.do_tipo(a, "ERRO")), len(self.do_tipo(b, "NOTA"))), (1, 1))

    def test_falha_depois_de_encerrar_nao_reabre_nem_pede_ajuda(self):
        caso = self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, caso, T0, "ver")
        self.cliente.agente([usa("encerrar_caso", {"desfecho": "RESOLVIDO"}), ia.parou("refusal")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(envio_real=True)
        self.assertEqual((self.obter(caso)["situacao"], self.enviados), ("ENCERRADO", []))

    def test_falha_da_triagem_abre_caso_com_as_do_motorista_e_marca_as_de_desconhecido(self):
        self.gateway("g-mot", [msg_motorista("ninguem atende"), _msg("eu sou o ajudante", TEL_AJUDANTE)])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            r = self.rodar()
        c = self.unico_caso()
        self.assertEqual((r["erros"], c["tipo"], c["assunto"]), (1, "INTERNO", "triagem falhou"))
        self.assertEqual([(e["texto"], e["dados"]) for e in self.do_tipo(c["id"], "MENSAGEM")],
                         [("ninguem atende", {}),
                          ("eu sou o ajudante", {"possivel_resposta": True, "grupo": "MOTORISTA"})])
        self.assertEqual((self.cliente.chamadas_do_agente, self.registros()), (1, {"m1": "CASO", "m2": "CASO"}))

    def test_falha_da_triagem_no_grupo_do_embarcador_tambem_nao_fica_em_silencio(self):
        self.gateway(EMB, [msg_emb("pode voltar"), msg_equipe("ok")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar()
        c = self.unico_caso()
        self.assertEqual((c["tipo"], c["assunto"], c["grupo_embarcador_id"]), ("EMBARCADOR", "triagem falhou", EMB))
        self.rodar(5)   # a equipe falou no grupo: o agente espera o silencio dela
        self.assertEqual(self.cliente.chamadas_do_agente, 1)


class TestTeto(Base):
    def test_teto_de_gasto_para_a_ia(self):
        casos.somar_gasto(self.conn, T0.date(), 5.0)
        self.gateway("g-mot", [msg_motorista("oi")])
        r = aw.rodar(self.config(), **self.falsos())
        self.assertTrue(r["teto_gasto"])
        self.assertEqual(self.cliente.chamadas, 0)

    def test_teto_do_config_avisa_o_tratativas_uma_vez_no_dia(self):
        casos.somar_gasto(self.conn, T0.date(), 1.0)
        self.envio_falha = True
        self.rodar(envio_real=True, teto_gasto_dia_usd=1)
        self.envio_falha = False   # o aviso que nao saiu e tentado de novo
        for minuto in (1, 2):
            self.rodar(minuto, envio_real=True, teto_gasto_dia_usd=1)
        (grupo, _, mencoes), = self.enviados
        self.assertEqual((grupo, mencoes), (TRAT, [acao.LOGISTICA]))
        c = self.unico_caso()
        self.assertEqual((c["tipo"], c["assunto"], c["situacao"]), ("INTERNO", "teto de gasto", "ENCERRADO"))
        casos.somar_gasto(self.conn, T0.date() + timedelta(days=1), 1.0)
        self.rodar(24 * 60, envio_real=True, teto_gasto_dia_usd=1)
        self.assertEqual(len(self.enviados), 2)

    def test_com_o_gasto_do_dia_esgotado_o_caso_parado_ainda_encerra(self):
        parado, recente = self.caso_aberto("g-mot"), self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, parado, T0 + timedelta(minutes=30), fer.MOTIVO_ACOMPANHAR)   # nao foi tratado
        casos.registrar_evento(self.conn, recente, "MENSAGEM", T0 + timedelta(minutes=40), papel="MOTORISTA")
        casos.somar_gasto(self.conn, T0.date(), 5.0)
        r = self.rodar(90)
        self.assertEqual((r["teto_gasto"], r["encerrados"], self.cliente.chamadas), (True, 1, 0))
        self.assertEqual((self.obter(parado)["desfecho"], self.obter(recente)["situacao"]), ("SEM_NOVIDADE", "ABERTO"))

    def test_abaixo_do_teto_segue(self):
        casos.somar_gasto(self.conn, T0.date(), 4.99)
        self.assertNotIn("teto_gasto", self.rodar())


class TestSombra(Base):
    def test_sombra_nunca_chama_o_envio(self):
        self.gateway("g-mot", [msg_motorista("tenho rota?")])
        self.triagem_nova("INTERNO", "rota")
        self.cliente.agente([usa("enviar_ao_motorista", {"texto": "Sai à meia-noite."}), fim("ok")])
        aw.rodar(self.config(envio_real=False), **self.falsos())
        self.assertEqual(self.enviados, [])
        caso = self.unico_caso()
        self.assertEqual(([e["dados"]["simulado"] for e in self.do_tipo(caso["id"], "ACAO")], caso["simulado"]),
                         ([True], 1))

    def test_so_le_os_grupos_da_sombra(self):
        lidos = []
        falsos = {**self.falsos(), "listar": lambda cfg, grupo, desde, **kw: lidos.append(grupo) or []}
        aw.rodar(self.config(grupos_sombra=["g-mot"]), **falsos)
        self.assertEqual(lidos, ["g-mot"])


class TestModoTeste(Base):
    def test_modo_teste_so_conta(self):
        caso = self.caso_aguardando_embarcador(7)
        self.gateway("g-mot", [msg_motorista("fechado"), msg_equipe("oi"), _msg("oi", TEL_AJUDANTE),
                               msg_propria("x" + ec.ASSINATURA, "A1")])
        self.gateway(EMB, [msg_emb("oi")])
        antes, saida = self.pendentes(caso), io.StringIO()
        with contextlib.redirect_stdout(saida):
            r = aw.rodar(self.config(), modo_teste=True, **self.falsos())
        self.assertEqual((r["mensagens"], r["grupos_lidos"], r["erros"]), (5, 3, 0))
        self.assertEqual((self.cliente.chamadas, self.enviados, self.registros(), self.cursores(), self.pendentes(caso)),
                         (0, [], {}, {}, antes))
        self.assertEqual(saida.getvalue().splitlines(), [
            "[modo teste] grupo MOTORISTA: 4 novas (MOTORISTA=1, EMBARCADOR=0, EQUIPE=1, OUTRO=1, ASSISTENTE=1)",
            "[modo teste] grupo EMBARCADOR: 1 novas (MOTORISTA=0, EMBARCADOR=1, EQUIPE=0, OUTRO=0, ASSISTENTE=0)",
            "[modo teste] grupo TRATATIVAS: 0 novas (MOTORISTA=0, EMBARCADOR=0, EQUIPE=0, OUTRO=0, ASSISTENTE=0)"])


    def test_sem_gateway_injetado_a_rodada_le_a_conta_numa_requisicao_so(self):
        self.gateway("g-mot", [dict(msg_motorista("fechado"), chatId="g-mot")])
        self.gateway(EMB, [dict(msg_emb("oi"), chatId=EMB)])
        da_conta = self.brutas["g-mot"] + self.brutas[EMB] + [dict(msg_emb("fora"), chatId="outro", waMessageId="x",
                                                                   timestamp=T0.timestamp())]
        falsos = {k: v for k, v in self.falsos().items() if k != "listar"}
        with mock.patch.object(integracao_openwa, "listar_mensagens_da_sessao", return_value=da_conta) as sessao, \
                mock.patch.object(integracao_openwa, "listar_mensagens") as por_grupo, \
                contextlib.redirect_stdout(io.StringIO()):
            r = aw.rodar(self.config(), modo_teste=True, **falsos)
        self.assertEqual((r["mensagens"], r["grupos_lidos"], r["erros"]), (2, 3, 0))
        self.assertEqual((sessao.call_count, por_grupo.call_count), (1, 0))


class TestEnvioReal(Base):
    """O caminho de verdade ate integracao_openwa.enviar_texto, que e falso."""
    LIDOS = {"g-mot": {}, EMB: {}, TRAT: {}}   # os grupos que a rodada le

    def mandar(self, grupo, texto, mencoes=None, **config):
        with mock.patch.object(integracao_openwa, "enviar_texto", return_value=(True, "WAREAL")) as gateway:
            r = aw._enviar(self.conn, self.config(envio_real=True, **config), self.LIDOS, grupo, texto, mencoes)
        return r, [(c.args[1], c.args[2], c.kwargs.get("mencoes")) for c in gateway.call_args_list]

    def ja_enviados_hoje(self, quantos):
        self.conn.execute(notificar_whatsapp._SCHEMA)
        for n in range(quantos):
            notificar_whatsapp._registrar(self.conn, notificar_whatsapp.datetime.now(),
                                          notificar_whatsapp.ORIGEM_ASSISTENTE, "assistente_whatsapp", f"a{n}", "enviado")

    def test_grupo_que_a_rodada_nao_le_nao_recebe(self):
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING") as logs:
            self.assertEqual(self.mandar("EMB8@g.us", "oi"), ((False, None), []))
        self.assertNotIn("EMB8", "\n".join(logs.output))

    def test_tratativas_recebe_mesmo_fora_da_lista_de_lidos(self):
        self.LIDOS = {}
        with self.assertLogs("notificar_whatsapp", "INFO"):
            self.assertEqual(self.mandar(TRAT, "oi")[0], (True, "WAREAL"))

    def test_os_ultimos_20_envios_do_dia_ficam_para_o_tratativas(self):
        self.ja_enviados_hoje(5)
        with self.assertLogs("notificar_whatsapp", "INFO"):   # faltam 20: ainda sai
            self.assertEqual(self.mandar("g-mot", "oi", teto_diario=25)[0], (True, "WAREAL"))
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING") as logs:   # faltam 19
            self.assertEqual(self.mandar("g-mot", "texto secreto", teto_diario=25), ((False, None), []))
            self.assertEqual(self.mandar(EMB, "texto secreto", teto_diario=25), ((False, None), []))
        self.assertNotIn("secreto", "\n".join(logs.output))
        self.assertIn("Tratativas", logs.output[0])
        with self.assertLogs("notificar_whatsapp", "INFO"):
            self.assertEqual(self.mandar(TRAT, "socorro", teto_diario=25)[0], (True, "WAREAL"))
        self.assertEqual(notificar_whatsapp.saldo_assistente(self.conn, self.config(teto_diario=25)), 18)

    def test_manda_no_grupo_e_devolve_o_id_mesmo_com_a_espera_no_cliente_desligada(self):
        with self.assertLogs("notificar_whatsapp", "INFO"):
            r, chamadas = self.mandar("g-mot", "oi" + ec.ASSINATURA, espera_cliente=False)
        self.assertEqual((r, chamadas), ((True, "WAREAL"), [("g-mot", "oi" + ec.ASSINATURA, None)]))

    def test_mencao_chega_ao_gateway(self):
        with self.assertLogs("notificar_whatsapp", "INFO"):
            _, chamadas = self.mandar(TRAT, f"@{acao.LOGISTICA} oi" + ec.ASSINATURA, [acao.LOGISTICA])
        self.assertEqual(chamadas[0][2], [acao.LOGISTICA])

    def test_mesmo_texto_duas_vezes_sai_duas_vezes(self):
        with self.assertLogs("notificar_whatsapp", "INFO"):
            for _ in range(2):
                self.assertEqual(self.mandar("g-mot", "oi")[0], (True, "WAREAL"))

    def test_grupo_fora_do_piloto_nao_conta_como_enviado(self):
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            r, chamadas = self.mandar(EMB, "oi", forcar="5511900000088", grupos_piloto=["g-mot"])
        self.assertEqual((r, chamadas), ((False, None), []))

    def test_tratativas_no_piloto_vai_para_o_numero_de_teste(self):
        with self.assertLogs("notificar_whatsapp", "INFO"):
            r, chamadas = self.mandar(TRAT, "oi", forcar="5511900000088", grupos_piloto=["g-mot"])
        self.assertEqual((r[0], chamadas[0][0]), (True, "5511900000088@c.us"))

    def test_teto_diario_do_envio_vira_falha(self):
        with self.assertLogs(level="INFO"):
            self.assertEqual(self.mandar("g-mot", "oi", teto_diario=0), ((False, None), []))


class TestCodigoDeOutroPedido(Base):
    """A5: fala com codigo de pedido escrito que nao e exatamente o do caso nunca serve de citacao nele."""
    def chega(self, grupo, texto, citacao, cita_o_envio=False):
        """A fala chega ao caso do PS-100 (esperando o embarcador) pelo grupo dado: (marcas, serve de citacao)."""
        caso = self.caso_aguardando_embarcador(5)
        casos.registrar_evento(self.conn, caso, "ACAO", T0 - timedelta(minutes=3), papel="ASSISTENTE", texto="Libero?",
                               wa_id=f"WAQ{caso}")
        self.triagem_caso(caso)
        self.brutas.clear()
        extra = {"citada_id": f"WAQ{caso}"} if cita_o_envio else {}
        self.gateway(grupo, [(msg_emb if grupo == EMB else msg_equipe)(texto, **extra)])
        self.rodar(envio_real=True)
        eventos = self.do_tipo(caso, "MENSAGEM")
        confere = travas.citacao_confere(citacao, eventos, "EMBARCADOR" if grupo == EMB else "EQUIPE")
        casos.encerrar(self.conn, caso, "x", T0)
        return [e["dados"] for e in eventos], confere, caso

    def test_resposta_no_tratativas_que_cita_a_pergunta_do_caso_e_fala_de_outro_pedido(self):
        caso = self.caso_de_parada_aberto()
        casos.registrar_evento(self.conn, caso, "ACAO", T0 - timedelta(minutes=3), papel="ASSISTENTE", texto="Libero?",
                               wa_id="WAQ1")
        casos.atualizar(self.conn, caso, situacao="AGUARDANDO_EQUIPE")
        self.gateway(TRAT, [msg_equipe("O PS-300 pode voltar com a mercadoria", citada_id="WAQ1")])
        self.rodar(envio_real=True)
        eventos = self.do_tipo(caso, "MENSAGEM")
        self.assertEqual([e["dados"] for e in eventos], [{"varios_casos": True}])
        self.assertFalse(travas.citacao_confere("O PS-300 pode voltar com a mercadoria", eventos, "EQUIPE"))

    def test_grupo_do_embarcador_com_um_caso_so_e_a_triagem_fora_do_ar(self):
        caso = self.caso_aguardando_embarcador(5)
        self.gateway(EMB, [msg_emb("PS-300 pode voltar com a mercadoria")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar(envio_real=True)
        eventos = self.do_tipo(caso, "MENSAGEM")
        self.assertEqual([e["dados"] for e in eventos], [{"possivel_resposta": True}])
        self.assertFalse(travas.citacao_confere("PS-300 pode voltar com a mercadoria", eventos, "EMBARCADOR"))

    def test_codigo_do_caso_junto_com_o_de_pedido_sem_caso_aberto(self):
        for grupo, marca in ((TRAT, "varios_casos"), (EMB, "possivel_resposta"), ("g-mot", "varios_casos")):
            with self.subTest(grupo):
                marcas, confere, _ = self.chega(grupo, "PS-100 segura, PS-300 pode liberar", "PS-300 pode liberar")
                self.assertEqual((marcas, confere), ([{marca: True}], False))

    def test_codigo_de_outro_pedido_citando_o_envio_do_caso(self):
        for grupo, marca in ((TRAT, "varios_casos"), (EMB, "possivel_resposta"), ("g-mot", "varios_casos")):
            with self.subTest(grupo):
                marcas, confere, _ = self.chega(grupo, "PS-300 pode voltar", "PS-300 pode voltar", cita_o_envio=True)
                self.assertEqual((marcas, confere), ([{marca: True}], False))

    def test_so_o_codigo_do_caso_continua_citavel(self):
        for grupo in (TRAT, EMB, "g-mot"):
            with self.subTest(grupo):
                self.assertEqual(self.chega(grupo, "PS-100 pode voltar", "PS-100 pode voltar")[:2], ([{}], True))

    def test_fala_sem_codigo_segue_como_antes(self):
        for grupo in (EMB, "g-mot"):
            with self.subTest(grupo):
                self.assertEqual(self.chega(grupo, "pode voltar", "pode voltar")[:2], ([{}], True))

    def test_reentrega_escrita_com_traco_que_nao_quebra_e_o_codigo_que_e(self):
        original = self.caso_aberto("g-mot", codigo="PS-100")
        reentrega = self.caso_aberto("g-mot", codigo="PS-100-R2")
        self.gateway(TRAT, [msg_equipe("PS-100\u2011R2 pode voltar")])
        self.rodar(envio_real=True)
        self.assertEqual([[e["dados"] for e in self.do_tipo(c, "MENSAGEM")] for c in (original, reentrega)], [[], [{}]])


class TestTrocaDeModo(Base):
    """A6: o caso nao atravessa a troca entre envio real e sombra, em nenhum dos sentidos."""
    def test_cobranca_simulada_nao_conta_para_liberar_de_verdade(self):
        caso = self.caso_aguardando_embarcador(0)   # aviso real, agora
        self.conn.execute("UPDATE assistente_lembretes SET quando = ? WHERE caso_id = ?", (_hora(7), caso))
        self.conn.commit()
        for minuto in (7, 14):   # a chave do envio real foi desligada nesse meio tempo
            self.lidos_ate(minuto)
            self.cliente.agente([usa("enviar_ao_embarcador", {"texto": "Conseguiu verificar?", "situacao": "OUTRA",
                                                              "espera_resposta": True}), fim("ok")])
            aw.rodar(self.config(envio_real=False), **self.falsos(T0 + timedelta(minutes=minuto)))
        c = self.obter(caso)
        self.assertEqual((c["situacao"], c["desfecho"], c["cobrancas"], self.pendentes(caso), self.cliente.chamadas),
                         ("ENCERRADO", "ENVIO_REAL_DESLIGADO", 0, [], 0))
        self.lidos_ate(21)   # chave religada
        self.cliente.agente([usa("dar_ordem_final", {
            "ordem": "SEGUIR_SEM_ENTREGAR", "base": "SEM_RESPOSTA", "citacao": "", "regra": -1, "minutos": -1,
            "texto": "Sem resposta do embarcador: pode seguir a rota e registrar a não entrega."}), fim("ok")])
        aw.rodar(self.config(envio_real=True), **self.falsos(T0 + timedelta(minutes=21)))
        self.assertEqual((self.enviados, self.do_tipo(caso, "ACAO"), self.obter(caso)["situacao"]), ([], [], "ENCERRADO"))

    def test_caso_aberto_em_sombra_continua_em_sombra(self):
        caso = self.caso_aberto("g-mot", simulado=True)
        self.assertEqual(aw.rodar(self.config(envio_real=False), **self.falsos())["encerrados"], 0)
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")

    def test_modo_teste_nao_encerra_nada(self):
        caso = self.caso_aberto("g-mot")
        with contextlib.redirect_stdout(io.StringIO()):
            aw.rodar(self.config(envio_real=False), modo_teste=True, **self.falsos())
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")


class TestHoraAnteriorAoCursor(Base):
    """A7: a mensagem que chega ao gateway com atraso, com hora anterior a de outra ja tratada, ainda e lida."""
    def test_resposta_atrasada_entra_no_caso_e_nada_e_tratado_duas_vezes(self):
        caso = self.caso_aguardando_embarcador(0)   # aviso as 10h
        self.triagem_caso(caso)
        as_10h = lambda minuto: (T0 + timedelta(minutes=minuto)).timestamp()
        with mock.patch.object(self.cliente.messages, "create", wraps=self.cliente.messages.create) as triagem:
            self.gateway(EMB, [msg_emb("bom dia", timestamp=as_10h(7))])
            self.rodar(8, envio_real=True)
            self.assertEqual(self.cursores()[EMB], _hora(7))
            # escrita as 10h05, so chegou ao gateway as 10h09
            self.gateway(EMB, [msg_emb("não libera, o cliente já vai abrir", timestamp=as_10h(5))])
            for minuto in (9, 10):
                self.rodar(minuto, envio_real=True)
            self.assertEqual(triagem.call_count, 2)   # uma por mensagem nova
        self.assertEqual([e["texto"] for e in self.do_tipo(caso, "MENSAGEM")],
                         ["bom dia", "não libera, o cliente já vai abrir"])
        self.assertEqual(self.registros(), {"m1": "CASO", "m2": "CASO"})


class TestListaDeEventos(unittest.TestCase):
    def test_o_evento_do_buraco_de_leitura_esta_na_lista(self):
        self.assertIn(aw.EVENTO_BURACO, casos.EVENTOS)


class TestMain(unittest.TestCase):
    def rodar_main(self, *args, **resultado):
        saida = io.StringIO()
        with mock.patch.object(aw, "rodar", return_value=resultado) as rodar, \
                mock.patch.object(aw.ch, "carregar_config", dict), mock.patch.object(aw.logging, "basicConfig"), \
                contextlib.redirect_stdout(saida):
            self.assertEqual(aw.main(list(args)), 0)
        return rodar.call_args.kwargs, saida.getvalue()

    def test_main(self):
        self.assertEqual(self.rodar_main("--modo-teste", erros=0), ({"modo_teste": True}, "Contagens: erros=0\n"))
        self.assertIn("chave x", self.rodar_main(desligado=True, motivo="chave x")[1])

    def test_unit_aponta_para_o_arquivo_e_tem_nome_simples(self):
        unit = Path(aw.__file__).parent.parent / "infra" / "stokki-assistente-whatsapp.service"
        self.assertIn("nucleo/assistente_whatsapp.py", unit.read_text(encoding="utf-8"))
        self.assertEqual(notificar_whatsapp.NOMES_DAS_TAREFAS.get("assistente-whatsapp"),
                         "Leitura dos grupos de WhatsApp pelo assistente")


if __name__ == "__main__":
    unittest.main()

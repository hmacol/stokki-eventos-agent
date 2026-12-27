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

T0 = acao.T0
usa, fim = ia.usa, ia.fim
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
        self._n = 0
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
        return casos.abrir(self.conn, tipo=tipo, grupo_id=grupo_id, assunto="local fechado", agora=T0, **campos)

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
        aw.rodar(self.config(), **self.falsos())
        self.assertEqual([self.obter(c)["equipe_assumiu"] for c in (caso, outro)], [1, 1])
        self.assertEqual((self.cliente.chamadas, self.pendentes(caso)), (0, []))

    def test_equipe_sem_caso_aberto_e_ignorada(self):
        self.gateway("g-mot", [msg_equipe("bom dia")])
        self.rodar()
        self.assertEqual((self.registros(), self.cliente.chamadas), ({"m1": "IGNORADA"}, 0))

    def test_o_que_o_hugo_digita_na_conta_vale_como_equipe_e_aviso_do_sistema_e_ignorado(self):
        caso = self.caso_aberto("g-mot")
        self.registrar_envio_do_sistema("SIS1")
        self.gateway("g-mot", [msg_propria("sua rota de amanhã foi liberada", wa_id="SIS1"),
                               msg_propria("pode seguir, eu resolvo", wa_id="MAO1")])
        aw.rodar(self.config(), **self.falsos())
        textos = [e["texto"] for e in casos.eventos(self.conn, caso) if e["papel"] == "EQUIPE"]
        self.assertEqual((textos, self.cliente.chamadas), (["pode seguir, eu resolvo"], 0))
        self.assertEqual(self.registros(), {"SIS1": "IGNORADA", "MAO1": "CASO"})

    def test_mensagem_nova_depois_que_a_equipe_assumiu_muda_o_gatilho(self):
        caso = self.caso_aberto("g-mot")
        self.gateway("g-mot", [msg_equipe("pode seguir"), msg_motorista("ok, seguindo")])
        self.triagem_caso(caso)
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas; a equipe ja respondeu neste caso"])
        self.assertNotIn("pode seguir", json.dumps(self.cliente.itens))

    def test_equipe_que_respondeu_antes_de_o_caso_existir_tambem_assume(self):
        self.gateway("g-mot", [msg_equipe("bom dia"), msg_motorista("ta fechado"), msg_equipe("pode seguir")])
        self.triagem_nova("INTERNO", "local fechado")
        self.rodar()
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
                         (1, [], 0))
        self.gateway(EMB, [msg_equipe("libera?"), msg_emb("pode liberar")])
        self.rodar()
        self.assertEqual(self.cliente.gatilhos, ["mensagens novas; a equipe ja respondeu neste caso"])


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
        aw.rodar(self.config(), **self.falsos())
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
                       {"situacao": "AGUARDANDO_EQUIPE"}, {"relogio": None}, {"primeiro_aviso_em": None}):
            with self.subTest(campos):
                caso = self.caso_aguardando_embarcador(7, **campos)
                self.assertEqual(self.rodar()["erros"], 0)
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

    def test_grupo_fora_da_leitura_deixa_o_lembrete_pendente(self):
        caso = self.caso_aberto("g-mot")
        casos.agendar_lembrete(self.conn, caso, T0, "ver")
        self.rodar(grupos_sombra=[EMB])
        self.assertEqual((self.cliente.chamadas, len(self.pendentes(caso))), (0, 1))


class TestEncerramento(Base):
    def test_parada_encerra_quando_a_rota_termina(self):
        caso = self.caso_de_parada_aberto(rota_em_andamento=False)
        aw.rodar(self.config(), **self.falsos())
        self.assertEqual(self.obter(caso)["desfecho"], "ROTA_ENCERRADA")

    def test_parada_com_rota_em_andamento_continua(self):
        caso = self.caso_de_parada_aberto()
        self.rodar(13 * 60)
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")

    def test_parada_sem_rota_encerra_em_12_horas(self):
        caso = self.caso_aberto("g-mot", "PARADA")
        self.rodar(12 * 60 - 1)
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")
        self.rodar(12 * 60)
        self.assertEqual(self.obter(caso)["desfecho"], "ROTA_ENCERRADA")

    def test_embarcador_por_informar_segura_o_caso_ate_12_horas(self):
        caso = self.caso_de_parada_aberto(rota_em_andamento=False)
        casos.atualizar(self.conn, caso, pendente_informar_embarcador=1)
        self.rodar()
        self.assertEqual(self.obter(caso)["situacao"], "ABERTO")
        self.rodar(12 * 60)
        self.assertEqual(self.obter(caso)["desfecho"], "ROTA_ENCERRADA")

    def test_pergunta_interna_parada_ha_4_horas_encerra(self):
        caso = self.caso_aberto("g-mot")
        self.assertEqual(self.rodar(4 * 60)["encerrados"], 1)
        self.assertEqual(self.obter(caso)["desfecho"], "SEM_NOVIDADE")

    def test_caso_de_sombra_nao_continua_com_o_envio_real(self):
        caso = self.caso_aguardando_embarcador(7)
        self.conn.execute("UPDATE assistente_casos SET simulado = 1")
        self.conn.commit()
        self.rodar(envio_real=True)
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

    def test_falha_da_triagem_abre_caso_so_com_as_do_motorista(self):
        self.gateway("g-mot", [msg_motorista("ninguem atende"), _msg("eu sou o ajudante", TEL_AJUDANTE)])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            r = self.rodar()
        c = self.unico_caso()
        self.assertEqual((r["erros"], c["tipo"], c["assunto"]), (1, "INTERNO", "triagem falhou"))
        self.assertEqual([e["texto"] for e in self.do_tipo(c["id"], "MENSAGEM")], ["ninguem atende"])
        self.assertEqual((self.cliente.chamadas_do_agente, self.registros()), (1, {"m1": "CASO", "m2": "IGNORADA"}))

    def test_falha_da_triagem_no_grupo_do_embarcador_tambem_nao_fica_em_silencio(self):
        self.gateway(EMB, [msg_emb("pode voltar"), msg_equipe("ok")])
        with self.assertLogs("nucleo.assistente_whatsapp", "WARNING"):
            self.rodar()
        c = self.unico_caso()
        self.assertEqual((c["tipo"], c["assunto"], c["grupo_embarcador_id"]), ("EMBARCADOR", "triagem falhou", EMB))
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


class TestEnvioReal(Base):
    """O caminho de verdade ate integracao_openwa.enviar_texto, que e falso."""
    def mandar(self, grupo, texto, mencoes=None, **config):
        with mock.patch.object(integracao_openwa, "enviar_texto", return_value=(True, "WAREAL")) as gateway:
            r = aw._enviar(self.conn, self.config(envio_real=True, **config), grupo, texto, mencoes)
        return r, [(c.args[1], c.args[2], c.kwargs.get("mencoes")) for c in gateway.call_args_list]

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

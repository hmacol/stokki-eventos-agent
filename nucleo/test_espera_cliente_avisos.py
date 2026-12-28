# -*- coding: utf-8 -*-
"""
test_espera_cliente_avisos.py

Textos e envios da espera no cliente (Hugo, 18/12/2026): grupo do embarcador, e-mail,
grupo e chat do motorista, grupo da logistica, pergunta dos 30 minutos. Nada sai: WhatsApp,
e-mail e logistica passam por um duplo de Envios que grava as chamadas; em_segundo_plano e
o WhatsApp do atendimento viram registro. SQLite temporario.
    py -3.11 -m unittest nucleo.test_espera_cliente_avisos -v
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
from nucleo import banco, espera_cliente as ec, espera_cliente_avisos as av, rotas  # noqa: E402
from nucleo import grupos_embarcadores as ge, grupos_motoristas as gm, nf_pedido  # noqa: E402
from nucleo import ouvidos_whatsapp as ov  # noqa: E402

AGORA = datetime(2026, 12, 18, 10, 0, 0)
CPF, AGENT = "12345678901", 4242
GRUPO_EMB, GRUPO_MOT = "emb11@g.us", "mot@g.us"
EQUIPE = "5511888880000"
GATEWAY = {"ativo": True, "base_url": "http://gateway.invalid", "api_key": "x", "sessao": "s"}


def _parada(ordem, codigo, sender_id, remetente, dest="MERCADO BOM PRECO", ende="Rua A, 1"):
    return {"ordem": ordem, "codigo": codigo, "titulo": codigo, "destinatario_nome": dest, "endereco": ende,
            "latitude": -23.5, "longitude": -46.6, "volume_caixas": 1, "sender_id": sender_id,
            "remetente_nome": remetente}


def _rascunho(paradas):
    data = date.today().isoformat()
    return {"id": 1, "data_alvo": data, "nome": "Planejamento - #1", "agent_id": AGENT, "motorista_nome": "Teste",
            "start_at": f"{data} 07:00:00", "km_estimado": 10.0, "status": "RASCUNHO", "paradas": paradas}


class Duplo:
    """Envios falsos: grava cada chamada e se a conexao tinha transacao de escrita aberta."""

    def __init__(self, conn, whatsapp="enviado", email=True, logistica="enviado"):
        self.conn = conn
        self.whats, self.mail, self.log = whatsapp, email, logistica
        self.chamadas: list[dict] = []

    def envios(self) -> av.Envios:
        return av.Envios(whatsapp=self._whatsapp, email=self._email, logistica=self._logistica)

    def _whatsapp(self, espera_id, etapa, grupo_id, grupo_nome, texto, config):
        self.chamadas.append({"tipo": "whatsapp", "espera_id": espera_id, "etapa": etapa, "grupo_id": grupo_id,
                              "texto": texto, "transacao": self.conn.in_transaction})
        return self.whats

    def _email(self, destinos, assunto, html, config):
        self.chamadas.append({"tipo": "email", "destinos": destinos, "assunto": assunto, "texto": html,
                              "transacao": self.conn.in_transaction})
        return self.mail

    def _logistica(self, espera_id, etapa, texto, config):
        self.chamadas.append({"tipo": "logistica", "espera_id": espera_id, "etapa": etapa, "texto": texto,
                              "transacao": self.conn.in_transaction})
        return self.log

    def de(self, tipo):
        return [c for c in self.chamadas if c["tipo"] == tipo]


class Base(unittest.TestCase):
    PARADAS = [
        _parada(1, "PS-100", 11, "EMB A"),
        _parada(2, "PS-101", 11, "EMB A"),                       # mesmo grupo de baixa da PS-100
        _parada(3, "PS-200", 22, "EMB B", dest="PADARIA SOL", ende="Rua B, 2"),
    ]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        raiz = Path(self._tmp.name)
        db = raiz / "t.db"
        self.bg: list[tuple] = []
        patches = [
            mock.patch.object(banco, "DB_PATH", db),
            mock.patch.object(ch, "DB_PATH", db),
            mock.patch.object(ch, "PASTA_ANEXOS", raiz / "chamados"),
            mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}),
            # nada roda em thread nem sai pelo WhatsApp do atendimento
            mock.patch.object(ch, "em_segundo_plano", lambda fn, *a, **k: self.bg.append((fn.__name__, a, k))),
            mock.patch.object(ch, "whatsapp_para_atendimento", lambda *a, **k: None),
            mock.patch.object(gm, "grupo_do_motorista", lambda conn, agent_id: (
                {"grupo_id": GRUPO_MOT, "grupo_nome": "FRESHLOG + JOAO"} if agent_id == AGENT else None)),
            mock.patch.object(nf_pedido, "nf_por_codigo", lambda codigos, conn=None: {"PS-100": "4567"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)
        c = banco.conectar()
        self.rota_id = rotas.materializar_rascunho(_rascunho(self.PARADAS), banco.PROVEDOR_APP, conn=c)
        c.close()
        self.conn = ch.conectar()
        self.addCleanup(self.conn.close)
        self.ids = {r["codigo"]: r["id"] for r in self.conn.execute(
            "SELECT id, codigo FROM nucleo_paradas WHERE rota_id = ?", (self.rota_id,))}
        self.conn.execute("CREATE TABLE interno (sender_id INTEGER, cnpj_embarcador TEXT, apelido TEXT, "
                          "nome_remetente TEXT, email TEXT)")
        self.conn.execute("INSERT INTO interno VALUES (11, '1', 'Emb A', 'EMB A LTDA', 'a@emb.com')")
        self.conn.execute("INSERT INTO interno VALUES (22, '2', 'Emb B', 'EMB B LTDA', 'b@emb.com; b2@emb.com')")
        self.conn.commit()
        ge.confirmar(self.conn, 11, GRUPO_EMB, "Grupo EMB A", "hugo")      # o 22 nao tem grupo
        self.chamado = ch.criar_chamado(
            self.conn, {"tipo": ch.TIPO_MOTORISTA, "cpf": CPF, "nome": "João da Silva", "agent_id": AGENT,
                        "rota_id": self.rota_id}, origem="chat", status=ch.STATUS_COM_ASSISTENTE)
        self.config = {"portal_cliente": {"secret_key": "segredo", "url_base": "https://app.freshhub.com.br/cliente",
                                          "chamados": {"email_logistica": "logistica@teste.local"}},
                       "espera_cliente": {"forcar_destino_email": ""}}
        self.duplo = Duplo(self.conn)

    # helpers -----------------------------------------------------------------
    def parada(self, codigo):
        return dict(self.conn.execute("SELECT * FROM nucleo_paradas WHERE id = ?", (self.ids[codigo],)).fetchone())

    def abrir(self, codigo="PS-100", motivo="nota"):
        return ec.abrir(self.conn, self.chamado, self.parada(codigo), motivo, "MOTORISTA", AGORA)[0]

    def msgs_assistente(self):
        return [m for m in ch.mensagens(self.conn, self.chamado["id"]) if m["origem"] == ch.ORIGEM_ASSISTENTE]

    def envios_gravados(self, espera_id):
        return [dict(r) for r in self.conn.execute(
            "SELECT destino, etapa, situacao, motivo FROM esperas_cliente_envios WHERE espera_id = ? ORDER BY id",
            (espera_id,))]

    def status_chamado(self):
        return ch.buscar_chamado(self.conn, self.chamado["id"])["status"]

    def com_canal(self, e, canal="GRUPO"):
        ec.marcar_canal(self.conn, e["id"], canal)
        return ec.detalhe(self.conn, e["id"])


class TestAvisoInicial(Base):
    def test_aviso_com_grupo_manda_no_grupo_do_embarcador_e_do_motorista(self):
        self.conn.execute("UPDATE nucleo_paradas SET arrived_at = '2026-12-18 09:20:00' WHERE id = ?",
                          (self.ids["PS-100"],))
        self.conn.commit()
        e = self.abrir("PS-100", "nota")
        canal = av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=self.duplo.envios())
        self.assertEqual(canal, "GRUPO")
        self.assertEqual(ec.detalhe(self.conn, e["id"])["canal"], "GRUPO")
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([(z["etapa"], z["grupo_id"]) for z in zaps],
                         [("AVISO", GRUPO_EMB), ("MOTORISTA_AVISO", GRUPO_MOT)])
        emb = zaps[0]["texto"]
        self.assertIn("🚚 *Motorista aguardando no destinatário*", emb)
        self.assertIn("Pedidos PS-100 · NF 4567, PS-101", emb)
        self.assertIn("Destinatário: MERCADO BOM PRECO", emb)
        self.assertIn("Motivo: Problema de nota fiscal confirmado com o cliente", emb)
        self.assertIn("No local desde 09:20", emb)
        self.assertIn("Diga o que o motorista deve fazer: https://app.freshhub.com.br/cliente/espera/", emb)
        self.assertIn("João, já acionamos o embarcador sobre os pedidos PS-100, PS-101 (MERCADO BOM PRECO). "
                      "Aguarde mais um instante no local: estamos em contato com o cliente. "
                      "A orientação chega aqui e no app.", zaps[1]["texto"])
        # com grupo: sem e-mail, sem logistica, sem escalar
        self.assertEqual(self.duplo.de("email") + self.duplo.de("logistica"), [])
        self.assertIsNone(ec.detalhe(self.conn, e["id"])["escalada_em"])
        self.assertEqual(self.status_chamado(), ch.STATUS_COM_ASSISTENTE)
        self.assertEqual([(g["destino"], g["situacao"]) for g in self.envios_gravados(e["id"])],
                         [("GRUPO_EMBARCADOR", "enviado"), ("GRUPO_MOTORISTA", "enviado")])
        # nenhum envio com transacao de escrita aberta
        self.assertFalse(any(c["transacao"] for c in self.duplo.chamadas))

    def test_texto_sem_chegada_nao_diz_no_local_desde(self):
        base = {"id": 1, "codigos": "PS-1", "destinatario_nome": "PADARIA SOL", "motivo": "fechado",
                "inicio_em": "2026-12-18 09:50:00"}
        sem = av.texto_aviso_embarcador(dict(base, tem_chegada=0), "https://x/espera/t", AGORA)
        com = av.texto_aviso_embarcador(dict(base, tem_chegada=1), "https://x/espera/t", AGORA)
        self.assertNotIn("No local desde", sem)
        self.assertIn("No local desde 09:50", com)
        self.assertIn("Pedido PS-1\n", sem)
        self.assertNotIn("Pedidos", sem)
        self.assertIn("Motivo: Local fechado / ninguém atende", sem)

    def test_sem_grupo_vai_por_email_e_escala_na_hora(self):
        e = self.abrir("PS-200", "nota")            # embarcador 22: sem grupo, com e-mail
        canal = av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=self.duplo.envios())
        self.assertEqual(canal, "EMAIL")
        emails = self.duplo.de("email")
        self.assertEqual(len(emails), 1)
        self.assertEqual(emails[0]["destinos"], ["b@emb.com", "b2@emb.com"])
        self.assertNotIn("[teste]", emails[0]["assunto"])
        self.assertIn("PS-200", emails[0]["assunto"])
        self.assertIn("https://app.freshhub.com.br/cliente/espera/", emails[0]["texto"])
        # escala na hora: fila, e-mail da logistica (fora do horario) e grupo da logistica
        self.assertIsNotNone(ec.detalhe(self.conn, e["id"])["escalada_em"])
        self.assertIn(self.status_chamado(), (ch.STATUS_NA_FILA, ch.STATUS_AGUARDANDO_FL))
        self.assertEqual(len(self.duplo.de("logistica")), 1)
        self.assertIn("PS-200", self.duplo.de("logistica")[0]["texto"])
        # o motorista le o aviso no grupo dele; nada no grupo do embarcador (nao tem)
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["MOTORISTA_AVISO"])
        gravados = [(g["destino"], g["situacao"]) for g in self.envios_gravados(e["id"])]
        self.assertIn(("GRUPO_EMBARCADOR", "sem_grupo"), gravados)
        self.assertIn(("EMAIL_EMBARCADOR", "enviado"), gravados)
        self.assertIn(("GRUPO_LOGISTICA", "enviado"), gravados)

    def test_gateway_fora_cai_no_email_e_motorista_nao_le_ja_avisamos_se_nada_saiu(self):
        duplo = Duplo(self.conn, whatsapp="desligado", email=False)
        e = self.abrir("PS-100", "nota")
        canais = av.iniciar_envios(self.conn, [e["id"]], self.config, envios=duplo.envios())
        self.assertEqual(canais, ["NENHUM"])
        self.assertEqual([z["etapa"] for z in duplo.de("whatsapp")], ["AVISO"])   # nada no grupo do motorista
        self.assertEqual(duplo.de("email")[0]["destinos"], ["a@emb.com"])
        self.assertEqual(len(duplo.de("logistica")), 1)
        textos = [m["texto"] for m in self.msgs_assistente()]
        self.assertFalse(any("Já avisamos" in t for t in textos))
        self.assertIn("A logística já foi avisada e vai falar com o cliente. Aguarde mais um instante no local.",
                      textos[-1])
        self.assertIn("Se puder, mande a foto da nota pelo botão da câmera.", textos[-1])
        gravados = {g["destino"]: g for g in self.envios_gravados(e["id"])}
        self.assertEqual(gravados["GRUPO_EMBARCADOR"]["situacao"], "desligado")
        self.assertTrue(gravados["GRUPO_EMBARCADOR"]["motivo"])
        self.assertEqual(gravados["EMAIL_EMBARCADOR"]["situacao"], "falhou")

        # e-mail saindo: o motorista le "Ja avisamos"
        duplo2 = Duplo(self.conn, whatsapp="falhou", email=True)
        e2 = self.abrir("PS-200", "sem_agendamento")
        self.assertEqual(av.iniciar_envios(self.conn, [e2["id"]], self.config, envios=duplo2.envios()), ["EMAIL"])
        ultima = self.msgs_assistente()[-1]["texto"]
        self.assertTrue(ultima.startswith("Já avisamos o embarcador às "))
        self.assertIn("Aguarde mais um instante no local: estamos em contato com o cliente. "
                      "A orientação chega aqui e no seu grupo.", ultima)
        self.assertIn(av.TEXTO_LOGISTICA_TAMBEM, ultima)     # canal EMAIL ja escalou na hora
        self.assertNotIn("foto da nota", ultima)

    def test_canal_grupo_nao_diz_que_a_logistica_ja_foi_avisada(self):
        e = self.abrir("PS-100", "nota")
        self.assertEqual(av.iniciar_envios(self.conn, [e["id"]], self.config, envios=self.duplo.envios()), ["GRUPO"])
        ultima = self.msgs_assistente()[-1]["texto"]
        self.assertTrue(ultima.startswith("Já avisamos o embarcador às "))
        self.assertNotIn(av.TEXTO_LOGISTICA_TAMBEM, ultima)
        self.assertTrue(ultima.endswith(av.TEXTO_FOTO_NOTA))

    def test_sender_none_sem_email_vira_canal_nenhum_e_logistica_avisada(self):
        self.conn.execute("UPDATE nucleo_paradas SET sender_id = NULL WHERE id = ?", (self.ids["PS-200"],))
        self.conn.commit()
        e = self.abrir("PS-200", "nao_reconhece")
        self.assertIsNone(e["sender_id"])
        self.assertEqual(av.iniciar_envios(self.conn, [e["id"]], self.config, envios=self.duplo.envios()),
                         ["NENHUM"])
        self.assertEqual(self.duplo.de("whatsapp") + self.duplo.de("email"), [])
        self.assertEqual(len(self.duplo.de("logistica")), 1)
        self.assertIn(self.status_chamado(), (ch.STATUS_NA_FILA, ch.STATUS_AGUARDANDO_FL))
        self.assertEqual(ec.detalhe(self.conn, e["id"])["canal"], "NENHUM")
        gravados = {g["destino"]: g for g in self.envios_gravados(e["id"])}
        self.assertEqual(gravados["GRUPO_EMBARCADOR"]["situacao"], "sem_grupo")
        self.assertEqual(gravados["EMAIL_EMBARCADOR"]["situacao"], "sem_email")
        self.assertTrue(gravados["EMAIL_EMBARCADOR"]["motivo"])
        self.assertIn("A logística já foi avisada", self.msgs_assistente()[-1]["texto"])

    def test_email_em_piloto_vai_so_para_o_destino_forcado(self):
        self.config["espera_cliente"]["forcar_destino_email"] = "hugo@teste.local"
        e = self.abrir("PS-200", "nota")
        self.assertEqual(av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=self.duplo.envios()),
                         "EMAIL")
        mail = self.duplo.de("email")[0]
        self.assertEqual(mail["destinos"], ["hugo@teste.local"])
        self.assertTrue(mail["assunto"].startswith("[teste] "))
        self.assertIn("b@emb.com", mail["texto"])           # destino real anotado no corpo

        # trava ausente: nao envia e-mail, canal NENHUM com o motivo gravado
        del self.config["espera_cliente"]["forcar_destino_email"]
        duplo = Duplo(self.conn)
        e2 = self.abrir("PS-100", "nota")
        self.conn.execute("DELETE FROM embarcadores_grupos_whatsapp")
        self.conn.commit()
        self.assertEqual(av.avisar_inicio(self.conn, e2, self.config, agora=AGORA, envios=duplo.envios()), "NENHUM")
        self.assertEqual(duplo.de("email"), [])
        gravados = {g["destino"]: g for g in self.envios_gravados(e2["id"])}
        self.assertEqual(gravados["EMAIL_EMBARCADOR"]["situacao"], "desligado")
        self.assertIn("forcar_destino_email", gravados["EMAIL_EMBARCADOR"]["motivo"])

    # final F8 ------------------------------------------------------------------
    def test_aviso_ja_enviado_neste_ciclo_nao_repete_e_volta_o_canal(self):
        e = self.abrir("PS-100", "nota")
        self.assertEqual(av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=self.duplo.envios()), "GRUPO")
        # o marcar_canal se perdeu (ex.: processo caiu logo depois do envio)
        self.conn.execute("UPDATE esperas_cliente SET canal = NULL WHERE id = ?", (e["id"],))
        self.conn.execute("UPDATE esperas_cliente_envios SET quando = ? WHERE espera_id = ?",
                          (ec._txt(AGORA + timedelta(minutes=1)), e["id"]))
        self.conn.commit()
        duplo = Duplo(self.conn)
        e = ec.detalhe(self.conn, e["id"])
        self.assertEqual(av.avisar_inicio(self.conn, e, self.config, agora=AGORA + timedelta(minutes=6),
                                          envios=duplo.envios()), "GRUPO")
        self.assertEqual(duplo.chamadas, [])                 # nada sai: nem e-mail, nem escalada
        f = ec.detalhe(self.conn, e["id"])
        self.assertEqual((f["canal"], f["escalada_em"]), ("GRUPO", None))

    def test_aviso_enviado_em_ciclo_anterior_nao_conta(self):
        e = self.abrir("PS-100", "nota")
        ec.registrar_envio(self.conn, e["id"], "GRUPO_EMBARCADOR", "AVISO", "enviado")
        self.conn.execute("UPDATE esperas_cliente_envios SET quando = ? WHERE espera_id = ?",
                          (ec._txt(AGORA - timedelta(minutes=1)), e["id"]))   # antes do ciclo_em
        self.conn.commit()
        self.assertEqual(av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=self.duplo.envios()), "GRUPO")
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["AVISO", "MOTORISTA_AVISO"])


class TestCobrancaEscalada(Base):
    def test_cobranca_fala_no_chat_do_motorista_e_nao_no_grupo_dele(self):
        e = self.com_canal(self.abrir("PS-100"))
        av.cobrar(self.conn, e, 1, self.config, agora=AGORA + timedelta(minutes=7), envios=self.duplo.envios())
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([(z["etapa"], z["grupo_id"]) for z in zaps], [("COBRANCA_1", GRUPO_EMB)])
        # sem chegada registrada (rereview N4): "aguardando há", nunca "no local"
        self.assertIn("Ainda sem resposta · motorista aguardando há 7 min*", zaps[0]["texto"])
        self.assertNotIn("no local", zaps[0]["texto"])
        self.assertIn("/espera/", zaps[0]["texto"])
        com_chegada = av.texto_cobranca_embarcador(dict(e, tem_chegada=1), "https://x/espera/t",
                                                   AGORA + timedelta(minutes=7))
        self.assertIn("Ainda sem resposta · motorista há 7 min no local*", com_chegada)
        self.assertEqual(ec.detalhe(self.conn, e["id"])["cobrancas"], 1)
        ultima = self.msgs_assistente()[-1]
        self.assertEqual(ultima["texto"], "Cobramos o embarcador de novo às 10:07. Aguarde mais um instante.")
        self.assertEqual(ultima["opcoes"], [av.OPCAO_ATENDENTE])
        self.assertEqual(self.envios_gravados(e["id"])[-1]["etapa"], "COBRANCA_1")

    def test_mensagens_ao_motorista_sao_do_assistente_e_levam_falar_com_a_logistica(self):
        e = self.abrir("PS-100")
        envios = self.duplo.envios()
        with mock.patch.object(ch, "adicionar_mensagem", wraps=ch.adicionar_mensagem) as espiao:
            av.iniciar_envios(self.conn, [e["id"]], self.config, envios=envios)
            e = ec.detalhe(self.conn, e["id"])
            av.cobrar(self.conn, e, 1, self.config, agora=AGORA + timedelta(minutes=7), envios=envios)
            av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=envios)
            d = ec.decidir(self.conn, e["id"], "AGUARDAR_15", "Fulano", "LINK", agora=AGORA + timedelta(minutes=25))
            av.comunicar_decisao(self.conn, d, self.config, envios=envios)
        falas = [c for c in espiao.call_args_list if c.args[2] != ch.ORIGEM_SISTEMA]
        self.assertEqual(len(falas), 4)
        for c in falas:
            self.assertEqual(c.args[2:4], (ch.ORIGEM_ASSISTENTE, "Assistente"))
            self.assertEqual(c.kwargs["opcoes"], [av.OPCAO_ATENDENTE])
        self.assertEqual(ch.nao_lidas_motorista(self.conn, CPF), 4)    # fala de assistente acende a aba Ajuda

    def test_escalada_poe_o_chamado_na_fila_e_avisa_logistica(self):
        e = self.com_canal(self.abrir("PS-100"))
        av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=self.duplo.envios())
        self.assertEqual(ec.detalhe(self.conn, e["id"])["escalada_em"], "2026-12-18 10:21:00")
        # ninguem online: fica aguardando a logistica e o e-mail vai pra caixa dela
        self.assertEqual(self.status_chamado(), ch.STATUS_AGUARDANDO_FL)
        self.assertEqual([b[0] for b in self.bg], ["email_para_atendimento"])
        log = self.duplo.de("logistica")
        self.assertEqual(len(log), 1)
        self.assertIn("ligar para o cliente", log[0]["texto"].lower())
        self.assertIn("PS-100", log[0]["texto"])
        self.assertIn("João da Silva", log[0]["texto"])
        # embarcador recebe o link por e-mail (o aviso tinha ido so pelo grupo)
        self.assertEqual(self.duplo.de("email")[0]["destinos"], ["a@emb.com"])
        texto = "O embarcador ainda não respondeu. A logística vai ligar para o cliente. Aguarde mais um instante."
        self.assertEqual(self.msgs_assistente()[-1]["texto"], texto)
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([(z["etapa"], z["grupo_id"]) for z in zaps], [("MOTORISTA_ESCALADA", GRUPO_MOT)])
        self.assertIn(texto, zaps[0]["texto"])

        # chamado ja na fila: nao entra de novo
        self.bg.clear()
        e2 = self.com_canal(self.abrir("PS-200"), "EMAIL")
        av.escalar(self.conn, e2, self.config, agora=AGORA, envios=self.duplo.envios())
        self.assertEqual(self.bg, [])
        self.assertEqual(len(self.duplo.de("email")), 1)        # ja tinha ido por e-mail: nao repete

    # final F4/F5 ----------------------------------------------------------------
    def test_logistica_leva_a_espera_e_a_etapa(self):
        e = self.com_canal(self.abrir("PS-100"))
        av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=self.duplo.envios())
        [log] = self.duplo.de("logistica")
        self.assertEqual((log["espera_id"], log["etapa"]), (e["id"], "LOGISTICA_ESCALADA"))

    def test_logistica_com_a_trava_ausente_nao_sai_e_grava_o_motivo(self):
        import notificar_whatsapp
        self.config["whatsapp_notificacoes"] = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s",
                                                "grupo_id": "interno@g.us", "grupo_logistica_id": "log@g.us"}
        self.assertNotIn("forcar_destino_whatsapp", self.config["espera_cliente"])
        envios = av.Envios(whatsapp=notificar_whatsapp.avisar_espera, email=self.duplo._email,
                           logistica=av.envios_padrao().logistica)
        e = self.com_canal(self.abrir("PS-100"))
        with mock.patch.object(notificar_whatsapp, "despachar", side_effect=AssertionError("saiu WhatsApp")):
            av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=envios)
        gravados = {g["destino"]: g for g in self.envios_gravados(e["id"])}
        self.assertEqual(gravados["GRUPO_LOGISTICA"]["situacao"], "desligado")
        self.assertIn("forcar_destino_whatsapp", gravados["GRUPO_LOGISTICA"]["motivo"])

    def test_fila_que_levanta_nao_impede_logistica_nem_o_aviso_ao_motorista(self):
        e = self.com_canal(self.abrir("PS-100"))
        with mock.patch.object(ch, "entrar_na_fila", side_effect=RuntimeError("banco travado")), \
                self.assertLogs("nucleo.espera_cliente_avisos", level="ERROR") as log:
            av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=self.duplo.envios())
        self.assertIn(str(e["id"]), log.output[0])
        self.assertEqual(len(self.duplo.de("logistica")), 1)
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["MOTORISTA_ESCALADA"])
        self.assertEqual(self.msgs_assistente()[-1]["texto"], av.TEXTO_ESCALADA)
        falha = [g for g in self.envios_gravados(e["id"]) if g["destino"] == "FILA_LOGISTICA"]
        self.assertEqual([(g["etapa"], g["situacao"]) for g in falha], [("ESCALADA", "falhou")])
        self.assertIn("banco travado", falha[0]["motivo"])


class TestDecisaoEncerramento(Base):
    def test_decisao_retornar_cita_os_codigos_e_quem_autorizou(self):
        e = self.com_canal(self.abrir("PS-100"))
        d = ec.decidir(self.conn, e["id"], "RETORNAR", "Fulano", "LINK", agora=AGORA + timedelta(minutes=10))
        texto = av.texto_decisao_motorista(d)
        self.assertIn("Retorno autorizado pelo embarcador (Fulano, 10:10)", texto)
        self.assertIn("PS-100, PS-101", texto)
        self.assertIn("Registre a não entrega no app e siga a rota.", texto)
        av.comunicar_decisao(self.conn, d, self.config, envios=self.duplo.envios())
        self.assertEqual(self.msgs_assistente()[-1]["texto"], texto)
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([(z["etapa"], z["grupo_id"], z["texto"]) for z in zaps],
                         [("MOTORISTA_DECISAO", GRUPO_MOT, texto)])
        self.assertEqual(self.duplo.de("logistica"), [])
        self.assertEqual(self.status_chamado(), ch.STATUS_COM_ASSISTENTE)
        for decisao, trecho in (("RESOLVIDO", "vão receber agora"), ("AGUARDAR_30", "mais 30 min")):
            t = av.texto_decisao_motorista(dict(d, decisao=decisao))
            self.assertIn(trecho, t)
            self.assertIn("PS-100, PS-101", t)

    def test_decisao_outra_nao_repassa_o_texto_ao_motorista_e_vai_pra_fila(self):
        e = self.com_canal(self.abrir("PS-100"))
        d = ec.decidir(self.conn, e["id"], "OUTRA", "Fulano", "LINK", texto="Entregar na portaria dos fundos",
                       agora=AGORA + timedelta(minutes=5))
        av.comunicar_decisao(self.conn, d, self.config, envios=self.duplo.envios())
        chat = self.msgs_assistente()[-1]["texto"]
        self.assertIn("O embarcador mandou uma orientação", chat)
        self.assertIn("a logística já te passa", chat)
        self.assertNotIn("portaria", chat)
        zap = self.duplo.de("whatsapp")[0]
        self.assertEqual(zap["grupo_id"], GRUPO_MOT)
        self.assertNotIn("portaria", zap["texto"])
        log = self.duplo.de("logistica")
        self.assertEqual(len(log), 1)
        self.assertIn("Entregar na portaria dos fundos", log[0]["texto"])
        self.assertIn("Fulano", log[0]["texto"])
        self.assertIn(self.status_chamado(), (ch.STATUS_NA_FILA, ch.STATUS_AGUARDANDO_FL))

    # final F3 ------------------------------------------------------------------
    def test_decisao_com_a_parada_ja_entregue_encerra_e_nao_fala_com_o_motorista(self):
        e = self.com_canal(self.abrir("PS-100"))
        d = ec.decidir(self.conn, e["id"], "RETORNAR", "Fulano", "LINK", agora=AGORA + timedelta(minutes=10))
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = '2026-12-18 10:11:00' "
                          "WHERE id IN (?, ?)", (self.ids["PS-100"], self.ids["PS-101"]))
        self.conn.commit()
        antes = len(self.msgs_assistente())
        av.comunicar_decisao(self.conn, d, self.config, envios=self.duplo.envios())
        self.assertEqual(len(self.msgs_assistente()), antes)            # nada no chat do motorista
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["ENCERRAMENTO"])   # so a linha do embarcador
        self.assertEqual(self.duplo.de("whatsapp")[0]["grupo_id"], GRUPO_EMB)
        fim = ec.detalhe(self.conn, e["id"])
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ENCERRADA", "BAIXA"))

    def test_encerramento_por_baixa_manda_uma_linha_no_grupo(self):
        e = self.com_canal(self.abrir("PS-100"))
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = '2026-12-18 10:58:00' "
                          "WHERE id IN (?, ?)", (self.ids["PS-100"], self.ids["PS-101"]))
        self.conn.commit()
        fim = ec.encerrar(self.conn, e["id"], "BAIXA", AGORA + timedelta(minutes=59))
        av.comunicar_encerramento(self.conn, fim, self.config, envios=self.duplo.envios())
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([(z["etapa"], z["grupo_id"]) for z in zaps], [("ENCERRAMENTO", GRUPO_EMB)])
        self.assertIn("Entrega concluída às 10:58", zaps[0]["texto"])
        self.assertNotIn("\n", zaps[0]["texto"])
        self.assertIn("Não entregue às 10:58", av.texto_encerramento_embarcador(
            dict(fim, baixa_situacao="INSUCESSO", baixa_em="2026-12-18 10:58:00")))
        for motivo in ("REAGENDADA", "CANCELADA", "CHAMADO_RESOLVIDO"):
            linha = av.texto_encerramento_embarcador(dict(fim, encerrada_motivo=motivo))
            self.assertTrue(linha)
            self.assertNotIn("\n", linha)
        # rereview N8: chamado resolvido pode ter sido o proprio motorista: texto neutro
        linha = av.texto_encerramento_embarcador(dict(fim, encerrada_motivo="CHAMADO_RESOLVIDO"))
        self.assertTrue(linha.startswith("Atendimento encerrado às 10:59: a situação foi resolvida · Pedidos PS-100"),
                        linha)
        self.assertNotIn("logística", linha)
        self.assertNotIn("Fresh Log", linha)
        # canal nunca foi GRUPO: nada sai
        duplo = Duplo(self.conn)
        e2 = self.com_canal(self.abrir("PS-200"), "EMAIL")
        av.comunicar_encerramento(self.conn, ec.encerrar(self.conn, e2["id"], "CANCELADA", AGORA), self.config,
                                  envios=duplo.envios())
        self.assertEqual(duplo.chamadas, [])


class TestRereview(Base):
    """Segunda revisao: decisao durante o envio (N1), resultado por pedido no encerramento (N5) e
    encerramento calado da espera vencida (N2)."""

    def _decide_no_envio(self, e, tipo, etapa):
        """Envios cujo `tipo` (whatsapp|logistica) decide a espera no meio da etapa, como o embarcador
        que toca o link enquanto o despachar dorme."""
        def decide(*args):
            if args[1] == etapa and ec.detalhe(self.conn, e["id"])["estado"] == "ABERTA":
                ec.decidir(self.conn, e["id"], "RETORNAR", "Fulano", "LINK", agora=AGORA + timedelta(minutes=8))
            return getattr(self.duplo, "_" + tipo)(*args)
        campos = {"whatsapp": self.duplo._whatsapp, "email": self.duplo._email, "logistica": self.duplo._logistica}
        campos[tipo] = decide
        return av.Envios(**campos)

    def textos_chat(self):
        return [m["texto"] for m in self.msgs_assistente()]

    def test_cobranca_decidida_durante_o_envio_nao_manda_aguarde_ao_motorista(self):
        e = self.com_canal(self.abrir("PS-100"))
        envios = self._decide_no_envio(e, "whatsapp", "COBRANCA_1")
        av.cobrar(self.conn, e, 1, self.config, agora=AGORA + timedelta(minutes=7), envios=envios)
        self.assertEqual(ec.detalhe(self.conn, e["id"])["cobrancas"], 1)          # a marca continua
        self.assertFalse(any(t.startswith("Cobramos o embarcador") for t in self.textos_chat()))

    def test_escalada_decidida_durante_o_envio_nao_manda_aguarde_ao_motorista(self):
        e = self.com_canal(self.abrir("PS-100"))
        envios = self._decide_no_envio(e, "logistica", "LOGISTICA_ESCALADA")
        av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=envios)
        self.assertTrue(ec.detalhe(self.conn, e["id"])["escalada_em"])
        self.assertNotIn(av.TEXTO_ESCALADA, self.textos_chat())
        self.assertNotIn("MOTORISTA_ESCALADA", [z["etapa"] for z in self.duplo.de("whatsapp")])

    def test_primeiro_aviso_decidido_durante_o_envio_nao_manda_ja_avisamos(self):
        e = self.abrir("PS-100")
        envios = self._decide_no_envio(e, "whatsapp", "AVISO")
        self.assertEqual(av.iniciar_envios(self.conn, [e["id"]], self.config, envios=envios), ["GRUPO"])
        self.assertEqual(ec.detalhe(self.conn, e["id"])["canal"], "GRUPO")
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["AVISO"])   # nada no grupo do motorista
        self.assertFalse(any(t.startswith("Já avisamos") for t in self.textos_chat()))

    def test_encerramento_com_resultados_diferentes_diz_o_de_cada_pedido(self):
        e = self.com_canal(self.abrir("PS-100"))
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = '2026-12-18 10:50:00' "
                          "WHERE id = ?", (self.ids["PS-100"],))
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'INSUCESSO', completed_at = '2026-12-18 10:58:00' "
                          "WHERE id = ?", (self.ids["PS-101"],))
        self.conn.commit()
        self.assertEqual(ec.motivo_encerramento(self.conn, e, AGORA), "BAIXA")
        fim = ec.encerrar(self.conn, e["id"], "BAIXA", AGORA + timedelta(minutes=59))
        av.comunicar_encerramento(self.conn, fim, self.config, envios=self.duplo.envios())
        [zap] = self.duplo.de("whatsapp")
        self.assertEqual(zap["texto"], "Atendimento encerrado às 10:58 · PS-100 entregue · PS-101 não entregue")
        self.assertNotIn("Entrega concluída", zap["texto"])

    def test_espera_expirada_encerra_sem_avisar_ninguem(self):
        e = self.com_canal(self.abrir("PS-100"))
        fim = ec.encerrar(self.conn, e["id"], "EXPIRADA", AGORA + timedelta(hours=13))
        av.comunicar_encerramento(self.conn, fim, self.config, envios=self.duplo.envios())
        self.assertEqual(self.duplo.chamadas, [])
        self.assertEqual(self.msgs_assistente(), [])


class TestReaberturaEFalhas(Base):
    def test_reabertura_manda_o_prazo_venceu_no_grupo_do_embarcador(self):
        e = self.com_canal(self.abrir("PS-100"))
        ec.decidir(self.conn, e["id"], "AGUARDAR_15", "Fulano", "LINK", agora=AGORA)
        r = ec.reabrir(self.conn, e["id"], AGORA + timedelta(minutes=15))
        av.comunicar_reabertura(self.conn, r, self.config, envios=self.duplo.envios())
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([(z["etapa"], z["grupo_id"]) for z in zaps], [("REABERTURA_1015", GRUPO_EMB)])
        self.assertIn("O prazo venceu e o motorista continua aguardando", zaps[0]["texto"])
        self.assertIn("/espera/", zaps[0]["texto"])
        self.assertEqual(self.envios_gravados(e["id"])[-1]["etapa"], "REABERTURA")

    def test_envios_que_levantam_nao_derrubam_nenhuma_funcao_e_ficam_registrados(self):
        def explode(*a, **k):
            raise RuntimeError("gateway caiu")

        envios = av.Envios(whatsapp=explode, email=explode, logistica=explode)
        log = self.enterContext(self.assertLogs("nucleo.espera_cliente_avisos", level="WARNING"))
        e = self.abrir("PS-100")
        self.assertEqual(av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=envios), "NENHUM")
        gravados = {g["destino"]: g for g in self.envios_gravados(e["id"])}
        for destino in ("GRUPO_EMBARCADOR", "EMAIL_EMBARCADOR", "GRUPO_LOGISTICA"):
            self.assertEqual(gravados[destino]["situacao"], "falhou", destino)
            self.assertTrue(gravados[destino]["motivo"], destino)

        e = self.com_canal(e)
        av.cobrar(self.conn, e, 1, self.config, agora=AGORA + timedelta(minutes=7), envios=envios)
        self.assertEqual(ec.detalhe(self.conn, e["id"])["cobrancas"], 1)
        av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=envios)
        d = ec.decidir(self.conn, e["id"], "OUTRA", "Fulano", "LINK", texto="Ligar antes", agora=AGORA)
        av.comunicar_decisao(self.conn, d, self.config, envios=envios)

        e2 = self.com_canal(self.abrir("PS-200"))
        ec.decidir(self.conn, e2["id"], "AGUARDAR_15", "Fulano", "LINK", agora=AGORA)
        r = ec.reabrir(self.conn, e2["id"], AGORA + timedelta(minutes=15))
        ge.confirmar(self.conn, 22, "emb22@g.us", "Grupo EMB B", "hugo")
        av.comunicar_reabertura(self.conn, r, self.config, envios=envios)
        fim = ec.encerrar(self.conn, e2["id"], "CANCELADA", AGORA + timedelta(minutes=20))
        av.comunicar_encerramento(self.conn, fim, self.config, envios=envios)

        falhas = self.conn.execute("SELECT destino, etapa, motivo FROM esperas_cliente_envios "
                                   "WHERE situacao = 'falhou'").fetchall()
        etapas = {(f["destino"], f["etapa"]) for f in falhas}
        for esperado in (("GRUPO_EMBARCADOR", "COBRANCA_1"), ("GRUPO_LOGISTICA", "ESCALADA"),
                         ("EMAIL_EMBARCADOR", "ESCALADA"), ("GRUPO_MOTORISTA", "DECISAO"),
                         ("GRUPO_LOGISTICA", "DECISAO_OUTRA"), ("GRUPO_EMBARCADOR", "REABERTURA"),
                         ("GRUPO_EMBARCADOR", "ENCERRAMENTO")):
            self.assertIn(esperado, etapas)
        self.assertTrue(all(f["motivo"] for f in falhas))
        self.assertTrue(all("gateway caiu" in linha for linha in log.output))


class TestAssistenteTextos(Base):
    """Textos e comunicacao do assistente do WhatsApp (Hugo, 25/12)."""

    PERGUNTA = "Pode deixar na portaria?"

    def duvida(self):
        return ec.abrir(self.conn, self.chamado, self.parada("PS-100"), "duvida", "MOTORISTA", AGORA,
                        pergunta=self.PERGUNTA)[0]

    def decidida(self, e, decisao, via="WHATSAPP", texto=""):
        return ec.decidir(self.conn, e["id"], decisao, "Fulano", via, texto=texto,
                          agora=AGORA + timedelta(minutes=10))

    def ligar(self):
        self.config["assistente_whatsapp"] = {"ativo": True}

    def test_aviso_de_duvida_sem_link_com_a_pergunta(self):
        texto = av.texto_aviso_embarcador(self.duvida(), "https://x/espera/t", AGORA)
        self.assertEqual(texto, "❓ *Dúvida do motorista sobre o pedido*\nPedidos PS-100 · NF 4567, PS-101\n"
                                "Destinatário: MERCADO BOM PRECO\n\n\"Pode deixar na portaria?\"\n\n"
                                "Responda aqui no grupo.")

    def test_cobranca_2_avisa_a_hora_da_saida(self):
        d = self.duvida()
        base = ("⏰ *Ainda sem resposta à dúvida do motorista*\nPedidos PS-100 · NF 4567, PS-101\n\n"
                "\"Pode deixar na portaria?\"\n\nResponda aqui no grupo.")
        saida = "\nSem resposta até 10:21, o motorista segue a rota."
        self.assertEqual(av.texto_cobranca_embarcador(d, "https://x/espera/t", AGORA), base)
        self.assertEqual(av.texto_cobranca_embarcador(d, "https://x/espera/t", AGORA, "10:21"), base + saida)
        nota = dict(d, motivo="nota")
        sem = av.texto_cobranca_embarcador(nota, "https://x/espera/t", AGORA)
        self.assertEqual(av.texto_cobranca_embarcador(nota, "https://x/espera/t", AGORA, "10:21"), sem + saida)

    def test_cobranca_sem_aviso_quando_nao_vai_seguir(self):
        e = self.com_canal(self.abrir("PS-100"))
        av.cobrar(self.conn, e, 1, self.config, agora=AGORA + timedelta(minutes=7), envios=self.duplo.envios())
        [zap] = self.duplo.de("whatsapp")
        self.assertNotIn("segue a rota", zap["texto"])

    def test_nenhum_texto_ao_embarcador_fala_em_cobranca(self):
        link, base = "https://x/espera/t", self.duvida()
        # funcao de texto nova ao embarcador obriga a entrar aqui
        self.assertEqual({n for n in dir(av) if n.startswith("texto_") and n.endswith("_embarcador")},
                         {"texto_aviso_embarcador", "texto_cobranca_embarcador", "texto_reabertura_embarcador",
                          "texto_encerramento_embarcador", "texto_confirmacao_embarcador",
                          "texto_seguiu_embarcador"})
        textos = []
        for motivo in ec.MOTIVOS:
            for chegada in (0, 1):
                e = dict(base, motivo=motivo, tem_chegada=chegada)
                textos += [av.texto_aviso_embarcador(e, link, AGORA), av.texto_cobranca_embarcador(e, link, AGORA),
                           av.texto_cobranca_embarcador(e, link, AGORA, "10:21"),
                           av.texto_reabertura_embarcador(e, link), av.texto_seguiu_embarcador(e, AGORA)]
        for fim in ("BAIXA", "REAGENDADA", "CANCELADA", "CHAMADO_RESOLVIDO"):
            for situacao in ("ENTREGUE", "INSUCESSO"):
                textos.append(av.texto_encerramento_embarcador(
                    dict(base, encerrada_motivo=fim, baixa_situacao=situacao)))
        textos.append(av.texto_encerramento_embarcador(
            dict(base, encerrada_motivo="BAIXA", baixa_por_codigo=[("PS-100", "entregue")])))
        for decisao in ec.DECISOES:
            textos.append(av.texto_confirmacao_embarcador(dict(base, decisao=decisao)))
        for t in textos:
            self.assertNotIn("cobrança", t.lower())
            self.assertNotIn("reentrega", t.lower())

    def test_texto_de_confirmacao_de_cada_decisao(self):
        base, pedidos = self.duvida(), "os pedidos PS-100, PS-101"
        for decisao, esperado in (
                ("RESOLVIDO", f"Entendi: resolvido com o destinatário, vão receber {pedidos}. Avisei o motorista."),
                ("AGUARDAR_15", f"Entendi: aguardar mais 15 min ({pedidos}). Avisei o motorista."),
                ("AGUARDAR_30", f"Entendi: aguardar mais 30 min ({pedidos}). Avisei o motorista."),
                ("RETORNAR", f"Entendi: retorno da mercadoria ({pedidos}). Avisei o motorista."),
                ("RESPOSTA", f"Repassei ao motorista a resposta sobre {pedidos}."),
                ("OUTRA", f"Passei a orientação sobre {pedidos} para a logística.")):
            self.assertEqual(av.texto_confirmacao_embarcador(dict(base, decisao=decisao)), esperado)

    def test_decisao_pelo_painel_fala_logistica_e_nao_embarcador(self):
        e = dict(self.duvida(), decisao_por="maria", decisao_em="2026-12-18 10:10:00", decisao_via="PAINEL")
        quem, pedidos = "(maria, 10:10)", "os pedidos PS-100, PS-101"
        for decisao, esperado in (
                ("RETORNAR", f"Orientação da logística {quem}: retorno dos pedidos PS-100, PS-101. "
                             "Registre a não entrega no app e siga a rota."),
                ("RESOLVIDO", f"Orientação da logística {quem}: vão receber agora {pedidos}. "
                              "Aguarde mais um instante no local."),
                ("AGUARDAR_15", f"Orientação da logística {quem}: aguarde mais 15 min no local ({pedidos})."),
                ("AGUARDAR_30", f"Orientação da logística {quem}: aguarde mais 30 min no local ({pedidos}).")):
            self.assertEqual(av.texto_decisao_motorista(dict(e, decisao=decisao)), esperado)
        um = dict(e, codigos="PS-100", decisao="RETORNAR")
        self.assertIn("retorno do pedido PS-100.", av.texto_decisao_motorista(um))

    def test_resposta_vai_entre_aspas_com_o_nome(self):
        d = self.decidida(self.duvida(), "RESPOSTA", texto="Pode sim")
        self.assertEqual(av.texto_decisao_motorista(d),
                         'Resposta do embarcador (Fulano) sobre os pedidos PS-100, PS-101: "Pode sim"')

    def test_decisao_via_whatsapp_confirma_no_grupo(self):
        d = self.decidida(self.com_canal(self.abrir("PS-100")), "AGUARDAR_15")
        av.comunicar_decisao(self.conn, d, self.config, envios=self.duplo.envios())
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([(z["etapa"], z["grupo_id"]) for z in zaps],
                         [("MOTORISTA_DECISAO", GRUPO_MOT), ("CONFIRMACAO", GRUPO_EMB)])
        self.assertEqual(zaps[1]["texto"], av.texto_confirmacao_embarcador(d))
        ultimo = self.envios_gravados(d["id"])[-1]
        self.assertEqual((ultimo["destino"], ultimo["etapa"]), ("GRUPO_EMBARCADOR", "CONFIRMACAO"))

    def test_decisao_via_link_nao_confirma_no_grupo(self):
        d = self.decidida(self.com_canal(self.abrir("PS-100")), "AGUARDAR_15", via="LINK")
        av.comunicar_decisao(self.conn, d, self.config, envios=self.duplo.envios())
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["MOTORISTA_DECISAO"])

    def test_resposta_encerra_respondida_sem_linha_de_encerramento(self):
        d = self.decidida(self.com_canal(self.duvida()), "RESPOSTA", texto="Pode sim")
        av.comunicar_decisao(self.conn, d, self.config, envios=self.duplo.envios())
        fim = ec.detalhe(self.conn, d["id"])
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ENCERRADA", "RESPONDIDA"))
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["MOTORISTA_DECISAO", "CONFIRMACAO"])
        self.assertIn('"Pode sim"', self.msgs_assistente()[-1]["texto"])
        for motivo in ("RESPONDIDA", "SEGUIU_SEM_RESPOSTA"):
            duplo = Duplo(self.conn)
            av.comunicar_encerramento(self.conn, dict(fim, encerrada_motivo=motivo), self.config,
                                      envios=duplo.envios())
            self.assertEqual(duplo.chamadas, [], motivo)

    def test_assinatura_so_com_a_chave_nova(self):
        self.assertEqual(av.ASSINATURA, "\n\n_Assistente Fresh Log_")
        e = self.abrir("PS-100")
        link = av.link_da_espera(e["id"], self.config)
        for ligada in (False, True):
            if ligada:
                self.ligar()
            self.conn.execute("DELETE FROM esperas_cliente_envios")
            self.conn.commit()
            duplo = Duplo(self.conn)
            with mock.patch.object(av, "link_da_espera", return_value=link):
                av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=duplo.envios())
            completa = dict(e, motorista_nome="João da Silva", embarcador_curto="Emb A")
            fim = av.ASSINATURA if ligada else ""
            self.assertEqual([z["texto"] for z in duplo.de("whatsapp")],
                             [av.texto_aviso_embarcador(completa, link, AGORA) + fim,
                              av.texto_motorista_grupo(completa, "AVISO") + fim])
        # logistica nao leva assinatura
        duplo = Duplo(self.conn)
        av.escalar(self.conn, self.com_canal(e), self.config, agora=AGORA, envios=duplo.envios())
        self.assertNotIn("Assistente Fresh Log", duplo.de("logistica")[0]["texto"])

    def test_duvida_escalada_sem_email_e_com_texto_proprio(self):
        e = self.com_canal(self.duvida())
        av.escalar(self.conn, e, self.config, agora=AGORA + timedelta(minutes=21), envios=self.duplo.envios())
        texto = "O embarcador ainda não respondeu. A logística vai te orientar."
        self.assertEqual(av.TEXTO_ESCALADA_DUVIDA, texto)
        self.assertEqual(self.duplo.de("email"), [])
        self.assertEqual(len(self.duplo.de("logistica")), 1)
        self.assertEqual(self.msgs_assistente()[-1]["texto"], texto)
        [zap] = self.duplo.de("whatsapp")
        self.assertTrue(zap["texto"].endswith(texto), zap["texto"])

    def test_duvida_que_nao_chega_ao_grupo_vai_direto_para_a_logistica(self):
        sem_grupo = ec.abrir(self.conn, self.chamado, self.parada("PS-200"), "duvida", "MOTORISTA", AGORA,
                             pergunta=self.PERGUNTA)[0]              # embarcador 22: so tem e-mail
        for e, situacao in ((self.duvida(), "falhou"), (sem_grupo, "enviado")):
            duplo = Duplo(self.conn, whatsapp=situacao)
            self.assertEqual(av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=duplo.envios()), "NENHUM")
            self.assertEqual(duplo.de("email"), [])
            [log] = duplo.de("logistica")
            self.assertIn(f'\nPergunta: "{self.PERGUNTA}"\n', log["texto"])
            self.assertIn("A pergunta não chegou ao grupo do embarcador.", log["texto"])

    def test_passar_para_logistica_poe_na_fila_e_avisa_o_grupo(self):
        e = self.com_canal(self.abrir("PS-100"))
        av.passar_para_logistica(self.conn, e, "📝 *Titulo*", "Situacao tal", self.config, etapa="AMBIGUA",
                                 envios=self.duplo.envios())
        self.assertEqual(self.status_chamado(), ch.STATUS_AGUARDANDO_FL)
        [log] = self.duplo.de("logistica")
        self.assertEqual((log["espera_id"], log["etapa"]), (e["id"], "LOGISTICA_AMBIGUA"))
        self.assertTrue(log["texto"].startswith("📝 *Titulo*\nSituacao tal\nMotorista: João da Silva"), log["texto"])
        self.assertEqual(self.duplo.de("whatsapp") + self.duplo.de("email"), [])


class TestRegra21(Base):
    """Aos 21 min sem resposta, com o assistente ligado (Hugo, 25/12)."""

    AOS_21 = AGORA + timedelta(minutes=21)
    SEGUIR = ("Sem resposta do embarcador em 21 min sobre os pedidos PS-100, PS-101. "
              "Registre a não entrega no app e siga a rota.")

    def setUp(self):
        super().setUp()
        self.config["assistente_whatsapp"] = {"ativo": True, "numeros_equipe": [EQUIPE]}
        self.config["espera_cliente"]["forcar_destino_whatsapp"] = ""
        self.config["whatsapp_notificacoes"] = dict(GATEWAY)
        self.no_grupo, self.lidos = [], []   # o que o gateway devolve do grupo do embarcador; leituras feitas

    def _listar(self, cfg, grupo_id, desde):
        self.assertFalse(self.conn.in_transaction)
        self.lidos.append((grupo_id, desde))
        return self.no_grupo

    def bruta(self, autor="5511999991234@c.us", tipo="text", texto="pode voltar"):
        return {"waMessageId": f"W{len(self.no_grupo)}", "author": autor, "type": tipo, "body": texto,
                "timestamp": (AGORA + timedelta(minutes=20)).timestamp()}

    def ler(self, *args):
        return ov.ler_janela(*args, listar=self._listar, resolver=lambda cfg, lid: None)

    def cobrada(self, codigo="PS-100", motivo="nota", canal="GRUPO", pergunta=""):
        """Espera avisada e cobrada duas vezes no grupo do embarcador."""
        e = ec.abrir(self.conn, self.chamado, self.parada(codigo), motivo, "MOTORISTA", AGORA, pergunta=pergunta)[0]
        e = self.com_canal(e, canal)
        for etapa in ("AVISO", "COBRANCA_1", "COBRANCA_2"):
            ec.registrar_envio(self.conn, e["id"], "GRUPO_EMBARCADOR", etapa, "enviado")
        self.conn.execute("UPDATE esperas_cliente_envios SET quando = ?", (ec._txt(AGORA + timedelta(minutes=1)),))
        self.conn.commit()
        return ec.detalhe(self.conn, e["id"])

    def escalar(self, e):
        av.escalar(self.conn, e, self.config, agora=self.AOS_21, envios=self.duplo.envios(), ler=self.ler)
        return ec.detalhe(self.conn, e["id"])

    def assert_aguardar(self, fim):
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ABERTA", None))
        self.assertTrue(fim["escalada_em"])
        self.assertEqual(self.msgs_assistente()[-1]["texto"], av.TEXTO_ESCALADA)
        self.assertNotIn("siga a rota", " ".join(c["texto"] for c in self.duplo.chamadas))

    def test_escalar_com_outras_paradas_manda_seguir_e_encerra(self):
        self.assertEqual(av.TEXTO_SEGUIR_MOTORISTA, "Sem resposta do embarcador em 21 min sobre {pedidos}. "
                                                    "Registre a não entrega no app e siga a rota.")
        fim = self.escalar(self.cobrada())
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ENCERRADA", "SEGUIU_SEM_RESPOSTA"))
        self.assertEqual(fim["escalada_em"], "2026-12-18 10:21:00")
        self.assertEqual(self.msgs_assistente()[-1]["texto"], self.SEGUIR)
        self.assertEqual(self.msgs_assistente()[-1]["opcoes"], [av.OPCAO_ATENDENTE])
        # ordem: motorista, embarcador, logistica
        self.assertEqual([(c["tipo"], c["etapa"]) for c in self.duplo.chamadas],
                         [("whatsapp", "MOTORISTA_SEGUIR"), ("whatsapp", "SEGUIU"), ("logistica", "LOGISTICA_SEGUIU")])
        mot, emb = self.duplo.de("whatsapp")
        self.assertEqual((mot["grupo_id"], mot["texto"]), (GRUPO_MOT, self.SEGUIR + av.ASSINATURA))
        self.assertEqual((emb["grupo_id"], emb["texto"]), (GRUPO_EMB,
                         "O motorista seguiu a rota às 10:21, sem resposta. A logística combina a nova entrega. "
                         "Pedidos PS-100 · NF 4567, PS-101 (MERCADO BOM PRECO)" + av.ASSINATURA))
        [log] = self.duplo.de("logistica")
        self.assertTrue(log["texto"].startswith("🚨 *Motorista seguiu a rota sem resposta do embarcador*\n"),
                        log["texto"])
        self.assertEqual(self.status_chamado(), ch.STATUS_AGUARDANDO_FL)
        self.assertFalse(any(c["transacao"] for c in self.duplo.chamadas))

    def test_escalar_ultima_parada_mantem_aguardar(self):
        e = self.cobrada()
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE' WHERE id = ?", (self.ids["PS-200"],))
        self.conn.commit()
        self.assert_aguardar(self.escalar(e))

    def test_escalar_sem_grupo_do_embarcador_mantem_aguardar(self):
        self.assert_aguardar(self.escalar(self.cobrada("PS-200", canal="EMAIL")))

    def test_escalar_com_a_chave_nova_desligada_e_o_de_18_12(self):
        del self.config["assistente_whatsapp"]
        self.assert_aguardar(self.escalar(self.cobrada()))
        self.assertEqual([(z["etapa"], z["grupo_id"]) for z in self.duplo.de("whatsapp")],
                         [("MOTORISTA_ESCALADA", GRUPO_MOT)])
        self.assertIn(av.TEXTO_ESCALADA, self.duplo.de("whatsapp")[0]["texto"])
        self.assertEqual(self.duplo.de("email")[0]["destinos"], ["a@emb.com"])
        self.assertIn("ligar para o cliente", self.duplo.de("logistica")[0]["texto"].lower())
        self.assertIn("O embarcador não respondeu no grupo.", self.duplo.de("logistica")[0]["texto"])
        self.assertEqual(self.lidos, [])

    def assert_escalou_com(self, fim, situacao):
        self.assert_aguardar(fim)
        [log] = self.duplo.de("logistica")
        self.assertIn(f"\n{situacao}\n", log["texto"])
        self.assertNotIn("não respondeu no grupo", log["texto"])
        self.assertIn(situacao, ch.buscar_chamado(self.conn, self.chamado["id"])["resumo_assistente"])

    def test_mensagem_no_grupo_impede_o_seguir(self):
        for nome, bruta in (("texto", {}), ("audio", {"tipo": "voice", "texto": ""}), ("foto", {"tipo": "image", "texto": ""}),
                            ("sem telefone", {"autor": "114662960058427@lid"}), ("sem autor", {"autor": ""})):
            with self.subTest(nome):
                self.no_grupo = [self.bruta(**bruta)]
                self.duplo = Duplo(self.conn)
                e = self.cobrada()
                self.assert_escalou_com(self.escalar(e), av.SITUACAO_MENSAGEM_NO_GRUPO)
                self.assertEqual(self.lidos[-1], (GRUPO_EMB, AGORA))   # desde o ciclo_em
                ec.encerrar(self.conn, e["id"], "BAIXA", self.AOS_21)
        self.assertEqual(av.SITUACAO_MENSAGEM_NO_GRUPO, "Há mensagem no grupo do embarcador que o assistente não "
                                                        "aplicou. Leia o grupo antes de ligar.")

    def test_mensagem_so_da_equipe_nao_impede_o_seguir(self):
        self.no_grupo = [self.bruta(autor=f"{EQUIPE}@c.us")]
        self.assertEqual(self.escalar(self.cobrada())["encerrada_motivo"], "SEGUIU_SEM_RESPOSTA")

    def test_leitura_que_falha_impede_o_seguir(self):
        self.no_grupo = None
        self.assert_escalou_com(self.escalar(self.cobrada()), av.SITUACAO_GRUPO_NAO_LIDO)
        self.assertEqual(av.SITUACAO_GRUPO_NAO_LIDO, "Não consegui ler o grupo do embarcador para confirmar que não "
                                                     "houve resposta.")

    def test_leitura_que_levanta_impede_o_seguir_sem_logar_a_mensagem(self):
        def ler(*args):
            raise RuntimeError("segredo 5511999991234")

        self.ler = ler
        with self.assertLogs("nucleo.espera_cliente_avisos", "WARNING") as log:
            self.assert_escalou_com(self.escalar(self.cobrada()), av.SITUACAO_GRUPO_NAO_LIDO)
        self.assertNotIn("segredo", "\n".join(log.output))

    def test_decidida_durante_a_leitura_nao_escala(self):
        e = self.cobrada()

        def ler(*args):
            ec.decidir(self.conn, e["id"], "AGUARDAR_15", "Fulano", "WHATSAPP", agora=self.AOS_21)
            return None

        self.ler = ler
        fim = self.escalar(e)
        self.assertEqual((fim["estado"], fim["escalada_em"]), ("AGUARDANDO_PRAZO", None))
        self.assertEqual(self.duplo.chamadas, [])

    def test_so_segue_com_envio_real_no_grupo_do_embarcador(self):
        self.config["espera_cliente"]["forcar_destino_whatsapp"] = "5511900000000"
        e = self.cobrada()
        self.assert_aguardar(self.escalar(e))
        self.assertEqual(self.lidos, [])
        ec.encerrar(self.conn, e["id"], "BAIXA", self.AOS_21)
        self.config["assistente_whatsapp"]["grupos_piloto"] = [GRUPO_EMB]
        self.duplo = Duplo(self.conn)
        self.assertEqual(self.escalar(self.cobrada())["encerrada_motivo"], "SEGUIU_SEM_RESPOSTA")

    def test_grupo_fora_da_lista_de_piloto_nao_e_lido_nem_segue(self):
        self.config["espera_cliente"]["forcar_destino_whatsapp"] = ""
        self.config["assistente_whatsapp"]["grupos_piloto"] = ["outro@g.us"]
        e = self.cobrada()
        duplo = Duplo(self.conn)
        av.cobrar(self.conn, e, 2, self.config, agora=AGORA + timedelta(minutes=14), envios=duplo.envios())
        self.assertNotIn("segue a rota", duplo.de("whatsapp")[0]["texto"])
        self.assert_aguardar(self.escalar(e))
        self.assertEqual(self.lidos, [])

    def test_cobranca_2_so_promete_a_saida_com_envio_real(self):
        for trava, promete in (("5511900000000", False), ("", True)):
            self.config["espera_cliente"]["forcar_destino_whatsapp"] = trava
            duplo, e = Duplo(self.conn), self.cobrada()
            av.cobrar(self.conn, e, 2, self.config, agora=AGORA + timedelta(minutes=14), envios=duplo.envios())
            self.assertEqual("segue a rota" in duplo.de("whatsapp")[0]["texto"], promete)
            ec.encerrar(self.conn, e["id"], "BAIXA", self.AOS_21)

    def test_whatsapp_que_nao_sai_no_seguir_conta_como_falha(self):
        for situacao in ("falhou", "nao_enviado", "desligado"):
            with self.subTest(situacao):
                self.duplo = Duplo(self.conn, whatsapp=situacao)
                with self.assertLogs("nucleo.espera_cliente_avisos", "ERROR"):
                    fim = self.escalar(self.cobrada())
                self.assertEqual(fim["encerrada_motivo"], "SEGUIU_SEM_RESPOSTA")
                [log] = self.duplo.de("logistica")
                self.assertIn("mas um aviso falhou*\nFalhou: grupo do motorista, grupo do embarcador.", log["texto"])

    def test_motorista_sem_grupo_nao_conta_como_falha_no_seguir(self):
        with mock.patch.object(gm, "grupo_do_motorista", lambda conn, agent_id: None):
            self.escalar(self.cobrada())
        [log] = self.duplo.de("logistica")
        self.assertEqual(log["etapa"], "LOGISTICA_SEGUIU")

    def test_escalar_acionamento_aberto_pelo_app_tambem_segue(self):
        e = self.abrir("PS-100")          # origem MOTORISTA: aberto pela lista de ajuda do app
        envios = self.duplo.envios()
        av.avisar_inicio(self.conn, e, self.config, agora=AGORA, envios=envios)
        for numero in (1, 2):
            av.cobrar(self.conn, ec.detalhe(self.conn, e["id"]), numero, self.config,
                      agora=AGORA + timedelta(minutes=7 * numero), envios=envios)
        self.assertEqual(self.escalar(ec.detalhe(self.conn, e["id"]))["encerrada_motivo"], "SEGUIU_SEM_RESPOSTA")

    def test_decidida_antes_de_seguir_nao_manda_nada(self):
        e = self.cobrada()                # lida antes da decisao
        ec.decidir(self.conn, e["id"], "AGUARDAR_15", "Fulano", "LINK", agora=AGORA + timedelta(minutes=20))
        fim = self.escalar(e)
        self.assertEqual((fim["estado"], fim["escalada_em"]), ("AGUARDANDO_PRAZO", None))
        self.assertEqual(self.duplo.chamadas, [])
        self.assertEqual(self.msgs_assistente(), [])

    def test_decisao_durante_os_envios_e_recusada(self):
        e = self.cobrada()
        recusas = []

        def whatsapp(*args):
            if args[1] == "MOTORISTA_SEGUIR":
                try:
                    ec.decidir(self.conn, e["id"], "AGUARDAR_15", "Fulano", "LINK", agora=self.AOS_21)
                except ec.ErroEspera as exc:
                    recusas.append(str(exc))
            return self.duplo._whatsapp(*args)

        envios = av.Envios(whatsapp=whatsapp, email=self.duplo._email, logistica=self.duplo._logistica)
        av.escalar(self.conn, e, self.config, agora=self.AOS_21, envios=envios, ler=self.ler)
        self.assertEqual(recusas, ["ja decidida"])
        fim = ec.detalhe(self.conn, e["id"])
        self.assertEqual((fim["estado"], fim["encerrada_motivo"], fim["decisao"]),
                         ("ENCERRADA", "SEGUIU_SEM_RESPOSTA", None))
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["MOTORISTA_SEGUIR", "SEGUIU"])

    def test_falha_no_aviso_ao_motorista_avisa_a_logistica_e_mantem_encerrada(self):
        e = self.cobrada()
        with mock.patch.object(av, "_chat", side_effect=RuntimeError("5511999999999")), \
                self.assertLogs("nucleo.espera_cliente_avisos", level="ERROR") as log:
            fim = self.escalar(e)
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ENCERRADA", "SEGUIU_SEM_RESPOSTA"))
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["MOTORISTA_SEGUIR", "SEGUIU"])
        [aviso] = self.duplo.de("logistica")
        self.assertTrue(aviso["texto"].startswith(
            "🚨 *Motorista seguiu a rota sem resposta, mas um aviso falhou*\nFalhou: chat do motorista."),
            aviso["texto"])
        self.assertNotIn("5511999999999", "\n".join(log.output))

    def test_falha_tambem_no_aviso_a_logistica_so_loga(self):
        with mock.patch.object(av, "passar_para_logistica", side_effect=RuntimeError("banco travado")), \
                self.assertLogs("nucleo.espera_cliente_avisos", level="ERROR"):
            fim = self.escalar(self.cobrada())
        self.assertEqual(fim["encerrada_motivo"], "SEGUIU_SEM_RESPOSTA")
        self.assertEqual([z["etapa"] for z in self.duplo.de("whatsapp")], ["MOTORISTA_SEGUIR", "SEGUIU"])

    def test_duvida_aos_21_vai_para_logistica_sem_seguir(self):
        fim = self.escalar(self.cobrada(motivo="duvida", pergunta="Pode deixar na portaria?"))
        self.assertEqual((fim["estado"], fim["encerrada_motivo"]), ("ABERTA", None))
        self.assertEqual(self.msgs_assistente()[-1]["texto"], av.TEXTO_ESCALADA_DUVIDA)
        self.assertNotIn("siga a rota", " ".join(c["texto"] for c in self.duplo.chamadas))

    def test_duvida_escalada_leva_a_pergunta_para_a_logistica(self):
        self.escalar(self.cobrada(motivo="duvida", pergunta="Pode deixar na portaria?"))
        texto = self.duplo.de("logistica")[0]["texto"]
        self.assertTrue(texto.startswith("❓ *Dúvida do motorista sem resposta do embarcador*\n"), texto)
        self.assertIn('\nPergunta: "Pode deixar na portaria?"\n', texto)
        self.assertNotIn("ligar para o cliente", texto.lower())

    def test_texto_de_seguir_nao_diz_que_o_embarcador_autorizou(self):
        e = self.cobrada()
        for texto in (av.TEXTO_SEGUIR_MOTORISTA, av.texto_seguiu_embarcador(e, self.AOS_21)):
            for proibido in ("autoriz", "cobran", "reentrega"):
                self.assertNotIn(proibido, texto.lower())


class TestPergunta30(Base):
    def motorista(self):
        return {"cpf": CPF, "nome": "joão da silva", "agent_id": AGENT}

    def rota(self):
        return dict(self.conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (self.rota_id,)).fetchone())

    def test_pergunta_30_cria_chamado_com_os_dois_botoes_e_grava_a_pergunta(self):
        self.conn.execute("UPDATE nucleo_paradas SET arrived_at = '2026-12-18 09:30:00', situacao = 'EM_ROTA' "
                          "WHERE id = ?", (self.ids["PS-200"],))
        self.conn.commit()
        c = av.perguntar_30(self.conn, self.parada("PS-200"), self.rota(), self.motorista(), self.config,
                            agora=AGORA, envios=self.duplo.envios())
        self.assertIsNotNone(c)
        self.assertNotEqual(c["id"], self.chamado["id"])
        self.assertEqual(c["parada_id"], self.ids["PS-200"])
        self.assertEqual(c["tipo"], ch.TIPO_MOTORISTA)
        self.assertEqual(c["motorista_cpf"], CPF)
        msgs = ch.mensagens(self.conn, c["id"])
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["origem"], ch.ORIGEM_ASSISTENTE)
        self.assertEqual(msgs[0]["texto"], "Você está há 30 min no PADARIA SOL. Quer que a gente acione o cliente?")
        self.assertEqual(msgs[0]["opcoes"], av.OPCOES_PERGUNTA_30)
        self.assertTrue(ec.pergunta_feita(self.conn, self.ids["PS-200"]))
        zaps = self.duplo.de("whatsapp")
        self.assertEqual([z["grupo_id"] for z in zaps], [GRUPO_MOT])
        self.assertIn("Você está há 30 min no PADARIA SOL", zaps[0]["texto"])
        self.assertFalse(zaps[0]["transacao"])

        # parada que ja tem chamado aberto: a pergunta entra nele
        ch.atualizar_chamado(self.conn, self.chamado["id"], parada_id=self.ids["PS-100"])
        c2 = av.perguntar_30(self.conn, self.parada("PS-100"), self.rota(), self.motorista(), self.config,
                             agora=AGORA, envios=self.duplo.envios())
        self.assertEqual(c2["id"], self.chamado["id"])
        self.assertEqual(self.msgs_assistente()[-1]["opcoes"], av.OPCOES_PERGUNTA_30)

    def test_pergunta_30_assinada_so_com_a_chave_do_assistente(self):
        for codigo, ligada, fim in (("PS-200", False, ""), ("PS-100", True, av.ASSINATURA)):
            self.config["assistente_whatsapp"] = {"ativo": ligada}
            duplo = Duplo(self.conn)
            av.perguntar_30(self.conn, self.parada(codigo), self.rota(), self.motorista(), self.config, agora=AGORA,
                            envios=duplo.envios())
            [zap] = duplo.de("whatsapp")
            self.assertTrue(zap["texto"].endswith("Responda pela aba Ajuda do app." + fim), zap["texto"])

    def test_pergunta_30_nao_repete_para_a_mesma_parada(self):
        args = (self.conn, self.parada("PS-200"), self.rota(), self.motorista(), self.config)
        self.assertIsNotNone(av.perguntar_30(*args, agora=AGORA, envios=self.duplo.envios()))
        self.assertIsNone(av.perguntar_30(*args, agora=AGORA + timedelta(minutes=1), envios=self.duplo.envios()))
        n = self.conn.execute("SELECT COUNT(*) FROM portal_chamados WHERE parada_id = ?",
                              (self.ids["PS-200"],)).fetchone()[0]
        self.assertEqual(n, 1)
        self.assertEqual(len(self.duplo.de("whatsapp")), 1)

    # final F1 ------------------------------------------------------------------
    def test_pergunta_30_grava_todas_as_paradas_do_local_antes_de_enviar(self):
        irmas = [self.ids["PS-100"], self.ids["PS-101"]]
        gravadas_no_envio = []

        def whatsapp(*args):
            gravadas_no_envio.append([ec.pergunta_feita(self.conn, i) for i in irmas])
            return self.duplo._whatsapp(*args)

        envios = av.Envios(whatsapp=whatsapp, email=self.duplo._email, logistica=self.duplo._logistica)
        c = av.perguntar_30(self.conn, self.parada("PS-100"), self.rota(), self.motorista(), self.config,
                            agora=AGORA, envios=envios, irmas=irmas)
        self.assertEqual(gravadas_no_envio, [[True, True]])
        linhas = self.conn.execute("SELECT parada_id, chamado_id FROM esperas_cliente_perguntas ORDER BY parada_id").fetchall()
        self.assertEqual([tuple(r) for r in linhas], [(i, c["id"]) for i in sorted(irmas)])
        # uma irma ja perguntada: nada se repete
        self.assertIsNone(av.perguntar_30(self.conn, self.parada("PS-101"), self.rota(), self.motorista(), self.config,
                                          agora=AGORA, envios=self.duplo.envios(), irmas=irmas))
        self.assertEqual(len(self.duplo.de("whatsapp")), 1)


if __name__ == "__main__":
    unittest.main()

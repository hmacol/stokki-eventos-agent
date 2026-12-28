# -*- coding: utf-8 -*-
"""
Painel: grupo de WhatsApp de cada embarcador (/embarcadores) e decisao do embarcador registrada
pela logistica no chamado do motorista (/atendimento). Banco temporario, nada sai (WhatsApp e
segundo plano trocados por gravadores).

    cd painel_agentes && py -3.11 -m unittest test_espera_painel -v
"""
import builtins
import io
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import yaml

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _RAIZ / "portal_cliente", _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_pagamentos_pontuais import painel_agentes  # noqa: E402  (importa o painel sem arquivo de segredos)
import acesso_telas  # noqa: E402
import chamados as ch  # noqa: E402
from nucleo import assistente_motorista, espera_cliente as ec, espera_cliente_avisos, grupos_embarcadores as ge  # noqa: E402
from portal_cliente import auth_cliente as contas  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
CFG = {"painel_agentes": {"usuario": "u_teste", "senha": "s_teste"}}
AVISO_RETORNO = "O retorno da mercadoria gera cobrança de reentrega conforme a tabela vigente."
GRUPOS_GATEWAY = [{"id": "111@g.us", "name": "Mercado Bom Preco Entregas"},
                  {"id": "222@g.us", "name": "Outro Cliente"},
                  {"id": "333@g.us", "name": "FRESHLOG + Joao"}]
AGORA_NUCLEO = datetime(2026, 12, 18, 10, 40)   # o "agora" do nucleo (validade de 12 h da espera) fica fixo


class _Relogio(datetime):
    @classmethod
    def now(cls, tz=None):
        return AGORA_NUCLEO


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        db = Path(self._tmp.name) / "dados.db"
        # banco temporario para o atendimento (chamados), as contas do portal e os acessos por tela;
        # outros modulos do painel que abram o proprio DB_PATH nao sao trocados aqui
        for alvo in (ch, contas, acesso_telas):
            p = mock.patch.object(alvo, "DB_PATH", db)
            p.start()
            self.addCleanup(p.stop)
        import portal_cliente.auth_cliente as contas_pacote
        p = mock.patch.object(contas_pacote, "DB_PATH", db)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(ec, "datetime", _Relogio)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(painel_agentes, "_carregar_config", side_effect=lambda: CFG)
        p.start()
        self.addCleanup(p.stop)
        # As rotas do atendimento guardam a _carregar_config original, que faz open() de config.yaml no
        # namespace do modulo do painel. Troca so esse `open` (nao o builtins): o painel_agentes nao abre o
        # config.yaml real; outro modulo que abra o arquivo por conta propria nao passa por aqui.
        # Qualquer outro caminho segue pro open de verdade.
        abrir = builtins.open

        def _open(arq, *a, **kw):
            if str(arq).endswith("config.yaml"):
                return io.StringIO(yaml.safe_dump(CFG))
            return abrir(arq, *a, **kw)
        p = mock.patch.object(painel_agentes, "open", _open, create=True)
        p.start()
        self.addCleanup(p.stop)
        painel_agentes.app.config["TESTING"] = True

        self.conn = ch.conectar()
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE IF NOT EXISTS interno (cnpj_embarcador TEXT, sender_id INTEGER, "
                          "nome_remetente TEXT, apelido TEXT, email TEXT, observacoes TEXT)")
        self.conn.execute("INSERT INTO interno VALUES ('12345678000195', 7, 'MERCADO BOM PRECO LTDA', 'Bom Preco', "
                          "'x@y.com', NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS motoristas (cpf TEXT, nome TEXT, telefone TEXT, email TEXT, "
                          "agent_id INTEGER, tipo_veiculo TEXT, perfil TEXT)")
        self.conn.commit()
        ec.garantir_tabelas(self.conn)

    def cliente(self, nivel="total"):
        c = painel_agentes.app.test_client()
        if nivel:
            with c.session_transaction() as s:
                s["nivel_acesso"] = nivel
                s["usuario"] = "maria"
        return c


class TestGrupoDoEmbarcador(Base):
    def _listar_com_gateway(self, retorno=GRUPOS_GATEWAY):
        real = ge.listar
        return mock.patch.object(ge, "listar", side_effect=lambda conn, cfg: real(
            conn, cfg, listar_grupos=lambda _cfg: retorno))

    def test_listar_grupos_exige_nivel_total(self):
        with self._listar_com_gateway():
            self.assertEqual(self.cliente("operador").get("/api/embarcadores/grupos").status_code, 403)
            self.assertEqual(self.cliente(None).get("/api/embarcadores/grupos").status_code, 401)
            resp = self.cliente("total").get("/api/embarcadores/grupos")
        self.assertEqual(resp.status_code, 200)
        dados = resp.get_json()
        self.assertIsNone(dados["erro"])
        self.assertEqual([g["grupo_id"] for g in dados["grupos"]], ["111@g.us", "222@g.us"])   # sem grupo de motorista
        emb = dados["embarcadores"][0]
        self.assertEqual((emb["sender_id"], emb["nome"]), (7, "Bom Preco"))
        self.assertEqual([s["grupo_id"] for s in emb["sugestoes"]], ["111@g.us"])

    def test_confirmar_grava_e_desfaz_o_grupo_do_embarcador(self):
        corpo = {"sender_id": 7, "grupo_id": "111@g.us", "grupo_nome": "Mercado Bom Preco Entregas"}
        resp = self.cliente().post("/api/embarcadores/grupos/confirmar", json=corpo, headers=ORIGEM)
        self.assertEqual((resp.status_code, resp.get_json()), (200, {"ok": True}))
        self.assertEqual(ge.grupo_do_embarcador(self.conn, 7),
                         {"grupo_id": "111@g.us", "grupo_nome": "Mercado Bom Preco Entregas"})
        por = self.conn.execute("SELECT confirmado_por FROM embarcadores_grupos_whatsapp WHERE sender_id = 7").fetchone()[0]
        self.assertEqual(por, "maria")
        # a tela mostra o nome do grupo vinculado
        self.assertIn("Mercado Bom Preco Entregas", self.cliente().get("/embarcadores").get_data(as_text=True))
        # grupo_id vazio desfaz
        resp = self.cliente().post("/api/embarcadores/grupos/confirmar",
                                   json={"sender_id": 7, "grupo_id": "", "grupo_nome": ""}, headers=ORIGEM)
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(ge.grupo_do_embarcador(self.conn, 7))

    def test_confirmar_barra_origem_nivel_e_corpo_invalido(self):
        corpo = {"sender_id": 7, "grupo_id": "111@g.us", "grupo_nome": "G"}
        url = "/api/embarcadores/grupos/confirmar"
        self.assertEqual(self.cliente().post(url, json=corpo, headers={"Origin": "http://outro.site"}).status_code, 403)
        self.assertEqual(self.cliente("operador").post(url, json=corpo, headers=ORIGEM).status_code, 403)
        for ruim in ({}, {"sender_id": "7", "grupo_id": "x", "grupo_nome": ""}, {"sender_id": 7, "grupo_id": 5},
                     {"sender_id": 999, "grupo_id": "x", "grupo_nome": "G"}):
            resp = self.cliente().post(url, json=ruim, headers=ORIGEM)
            self.assertEqual(resp.status_code, 400, ruim)
            self.assertTrue(resp.get_json()["erro"])
        self.assertIsNone(ge.grupo_do_embarcador(self.conn, 7))

    def test_recusa_do_vinculo_vai_pro_log_com_o_motivo(self):
        with self.assertLogs(painel_agentes.__name__, level="WARNING") as log:
            resp = self.cliente().post("/api/embarcadores/grupos/confirmar",
                                       json={"sender_id": 999, "grupo_id": "x", "grupo_nome": "G"}, headers=ORIGEM)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("sender_id=999", log.output[0])
        self.assertIn("por=maria", log.output[0])
        self.assertIn("não encontrado", log.output[0])

    def test_gateway_fora_devolve_o_erro_e_a_tela_mantem_os_vinculos(self):
        ge.confirmar(self.conn, 7, "111@g.us", "Mercado Bom Preco Entregas", "maria")
        with self._listar_com_gateway(None):
            dados = self.cliente().get("/api/embarcadores/grupos").get_json()
        self.assertEqual(dados["erro"], "Gateway do WhatsApp indisponível: não foi possível ler os grupos.")
        self.assertIn("Mercado Bom Preco Entregas", self.cliente().get("/embarcadores").get_data(as_text=True))

    def test_tela_embarcadores_sem_vinculo_diz_sem_grupo(self):
        resp = self.cliente().get("/embarcadores")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Grupo de WhatsApp", html)
        self.assertIn("sem grupo", html)


class TestDecisaoPeloPainel(Base):
    def setUp(self):
        super().setUp()
        self.chamado = ch.criar_chamado(
            self.conn, {"tipo": ch.TIPO_MOTORISTA, "cpf": "11122233344", "agent_id": 5, "nome": "Joao Motorista"},
            ch.ORIGEM_CLIENTE, ch.STATUS_NA_FILA, assunto="Espera no cliente")
        self.outro = ch.criar_chamado(
            self.conn, {"tipo": ch.TIPO_MOTORISTA, "cpf": "99988877766", "agent_id": 6, "nome": "Outro"},
            ch.ORIGEM_CLIENTE, ch.STATUS_NA_FILA, assunto="Outro")
        self.espera_id = self._espera(self.chamado["id"])
        self.agendadas = []
        p = mock.patch.object(ch, "em_segundo_plano", side_effect=lambda fn, *a, **k: self.agendadas.append((fn, a)))
        p.start()
        self.addCleanup(p.stop)

    def _espera(self, chamado_id, motivo="nota"):
        cur = self.conn.execute(
            "INSERT INTO esperas_cliente (chamado_id, codigos, sender_id, embarcador_nome, destinatario_nome, motivo, "
            "origem, estado, canal, inicio_em, tem_chegada, ciclo_em, cobrancas, criado_em, atualizado_em) "
            "VALUES (?, 'PS-1, PS-2', 7, 'MERCADO BOM PRECO LTDA', 'Padaria Central', ?, 'MOTORISTA', 'ABERTA', 'GRUPO', "
            "'2026-12-18 10:00:00', 1, '2026-12-18 10:00:00', 1, '2026-12-18 10:00:00', '2026-12-18 10:00:00')",
            (chamado_id, motivo))
        self.conn.commit()
        return cur.lastrowid

    def _decidir(self, chamado_id=None, **corpo):
        corpo = {"espera_id": self.espera_id, "decisao": "RESOLVIDO", "texto": "", **corpo}
        return self.cliente().post(f"/api/atendimento/chamados/{chamado_id or self.chamado['id']}/espera/decidir",
                                   json=corpo, headers=ORIGEM)

    def _contexto(self, chamado_id=None):
        ctx = {"rota": None, "extrato": None, "tarifa": None}
        with mock.patch.object(assistente_motorista, "contexto_motorista", return_value=ctx), \
                mock.patch.object(assistente_motorista, "paradas_pendentes", return_value=[]):
            resp = self.cliente().get(f"/api/atendimento/chamados/{chamado_id or self.chamado['id']}")
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()["contexto"]

    def test_contexto_do_chamado_traz_as_esperas(self):
        esperas = self._contexto()["esperas"]
        self.assertEqual([e["id"] for e in esperas], [self.espera_id])
        e = esperas[0]
        self.assertEqual(e["motivo_rotulo"], ec.MOTIVOS["nota"]["rotulo"])
        self.assertEqual(e["embarcador_curto"], "Bom Preco")
        self.assertEqual(e["canal_rotulo"], "Grupo de WhatsApp")
        self.assertEqual(e["inicio_hora"], "10:00")
        self.assertEqual(e["estado_rotulo"], "Aguardando o embarcador")
        self.assertEqual(self._contexto(self.outro["id"])["esperas"], [])

    def test_canal_em_palavras(self):
        for canal, rotulo in (("EMAIL", "E-mail"), ("NENHUM", "Aviso não saiu"), (None, "Ainda não enviado")):
            self.conn.execute("UPDATE esperas_cliente SET canal = ? WHERE id = ?", (canal, self.espera_id))
            self.conn.commit()
            self.assertEqual(self._contexto()["esperas"][0]["canal_rotulo"], rotulo)

    def test_registrar_decisao_pelo_painel_grava_via_painel_e_comunica(self):
        resp = self._decidir(decisao="AGUARDAR_30")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()["chamado"]["id"], self.chamado["id"])
        e = ec.detalhe(self.conn, self.espera_id)
        self.assertEqual((e["estado"], e["decisao"], e["decisao_via"], e["decisao_por"]),
                         ("AGUARDANDO_PRAZO", "AGUARDAR_30", "PAINEL", "maria"))
        self.assertEqual(len(self.agendadas), 1)
        fn, args = self.agendadas[0]
        self.assertIs(fn, espera_cliente_avisos.comunicar_decisao)
        self.assertEqual((args[0]["id"], args[0]["decisao"]), (self.espera_id, "AGUARDAR_30"))
        self.assertEqual(args[1], CFG)

    def test_decisao_outra_guarda_o_texto_e_texto_curto_da_400(self):
        resp = self._decidir(decisao="OUTRA", texto="ok")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("3 a 500", resp.get_json()["erro"])
        self.assertEqual(self.agendadas, [])
        self.assertEqual(self._decidir(decisao="OUTRA", texto="Pode deixar com o porteiro").status_code, 200)
        self.assertEqual(ec.detalhe(self.conn, self.espera_id)["decisao_texto"], "Pode deixar com o porteiro")

    def test_texto_de_decisao_que_nao_e_outra_nao_fica_gravado(self):
        # rereview W3
        self.assertEqual(self._decidir(decisao="AGUARDAR_15", texto="ligar antes").status_code, 200)
        e = ec.detalhe(self.conn, self.espera_id)
        self.assertEqual(e["decisao"], "AGUARDAR_15")
        self.assertFalse(e["decisao_texto"])
        self.assertFalse(self.conn.execute("SELECT texto FROM esperas_cliente_decisoes").fetchone()[0])

    def test_resposta_do_assistente_tem_rotulo_e_nao_vira_opcao_do_select(self):
        eid = self.espera_id
        self.conn.execute("UPDATE esperas_cliente SET motivo = 'duvida' WHERE id = ?", (eid,))
        self.conn.commit()
        ec.decidir(self.conn, eid, "RESPOSTA", "Maria Souza", "WHATSAPP", texto="Pode sim")
        e = self._contexto()["esperas"][0]
        self.assertEqual((e["decisao_rotulo"], e["decisao_texto"]), ("Resposta do embarcador", "Pode sim"))
        for caminho in ("/atendimento", "/atendimento/mobile"):
            html = self.cliente().get(caminho).get_data(as_text=True)
            self.assertNotIn("Resposta do embarcador", html, caminho)
            self.assertNotIn('"RESPOSTA"', html, caminho)

    def test_espera_expirada_mostra_encerrada_sem_decisao(self):
        # rereview N2: rotulo do card
        ec.encerrar(self.conn, self.espera_id, "EXPIRADA")
        self.assertEqual(self._contexto()["esperas"][0]["estado_rotulo"], "Esta espera foi encerrada sem decisão.")

    def test_espera_vencida_nao_aceita_decisao_pelo_painel(self):
        # rereview N2: aberta ha mais de 12 h encerra calada (comunicar_encerramento nao manda nada na EXPIRADA)
        self.conn.execute("UPDATE esperas_cliente SET criado_em = '2026-12-17 22:00:00' WHERE id = ?", (self.espera_id,))
        self.conn.commit()
        with self.assertLogs("painel.atendimento", level="WARNING"):
            resp = self._decidir()
        self.assertEqual((resp.status_code, resp.get_json()["erro"]), (409, "Esta espera já foi encerrada."))
        e = ec.detalhe(self.conn, self.espera_id)
        self.assertEqual((e["estado"], e["encerrada_motivo"], e["decisao"]), ("ENCERRADA", "EXPIRADA", None))

    def test_corpo_invalido_da_400_com_mensagem(self):
        for ruim in ({"decisao": "XYZ"}, {"espera_id": "1"}, {"espera_id": None}, {"texto": 5}):
            resp = self._decidir(**ruim)
            self.assertEqual(resp.status_code, 400, ruim)
            self.assertTrue(resp.get_json()["erro"])
        self.assertEqual(self.agendadas, [])

    def test_decisao_em_espera_de_outro_chamado_da_404(self):
        resp = self._decidir(chamado_id=self.outro["id"])
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(resp.get_json()["erro"])
        self.assertEqual(self._decidir(espera_id=9999).status_code, 404)
        self.assertEqual(self._decidir(chamado_id=99999).status_code, 404)
        self.assertEqual(ec.detalhe(self.conn, self.espera_id)["estado"], "ABERTA")
        self.assertEqual(self.agendadas, [])

    def test_decisao_repetida_da_409_com_o_motivo(self):
        self.assertEqual(self._decidir().status_code, 200)
        with self.assertLogs("painel.atendimento", level="WARNING") as log:
            resp = self._decidir(decisao="RETORNAR")
        self.assertEqual(resp.status_code, 409)
        msg = resp.get_json()["erro"]
        self.assertRegex(msg, r"^Esta espera já foi decidida: Já resolvi com o destinatário, por maria às \d\d:\d\d\.$")
        self.assertIn("(409)", log.output[0])
        self.assertIn(f"espera={self.espera_id}", log.output[0])
        self.assertIn("por=maria", log.output[0])
        self.assertIn(msg, log.output[0])
        self.assertEqual(len(self.agendadas), 1)   # a segunda nao comunica nada
        self.assertEqual(ec.detalhe(self.conn, self.espera_id)["decisao"], "RESOLVIDO")

    def test_decisao_em_espera_encerrada_da_409_encerrada(self):
        self.conn.execute("UPDATE esperas_cliente SET estado = 'ENCERRADA' WHERE id = ?", (self.espera_id,))
        self.conn.commit()
        resp = self._decidir()
        self.assertEqual((resp.status_code, resp.get_json()["erro"]), (409, "Esta espera já foi encerrada."))

    def test_decisao_com_a_parada_ja_entregue_encerra_e_da_409_sem_avisar_o_motorista(self):
        self.conn.execute("CREATE TABLE IF NOT EXISTS nucleo_paradas (id INTEGER PRIMARY KEY, situacao TEXT, "
                          "completed_at TEXT, tentativas INTEGER)")
        self.conn.execute("INSERT INTO nucleo_paradas (id, situacao, completed_at, tentativas) "
                          "VALUES (900, 'ENTREGUE', '2026-12-18 10:20:00', 0)")
        self.conn.execute("INSERT INTO esperas_cliente_paradas (espera_id, parada_id) VALUES (?, 900)", (self.espera_id,))
        self.conn.commit()
        resp = self._decidir(decisao="RETORNAR")
        self.assertEqual((resp.status_code, resp.get_json()["erro"]), (409, "Esta espera já foi encerrada."))
        e = ec.detalhe(self.conn, self.espera_id)
        self.assertEqual((e["estado"], e["encerrada_motivo"], e["decisao"]), ("ENCERRADA", "BAIXA", None))
        self.assertEqual([(fn, args[0]["id"]) for fn, args in self.agendadas],
                         [(espera_cliente_avisos.comunicar_encerramento, self.espera_id)])

    def test_recusa_de_corpo_e_de_espera_alheia_vai_pro_log(self):
        with self.assertLogs("painel.atendimento", level="WARNING") as log:
            self.assertEqual(self._decidir(decisao="XYZ").status_code, 400)
            self.assertEqual(self._decidir(chamado_id=self.outro["id"]).status_code, 404)
        self.assertIn("(400)", log.output[0])
        self.assertIn("Decisão inválida.", log.output[0])
        self.assertIn("(404)", log.output[1])

    def test_decisao_exige_nivel_e_mesma_origem(self):
        url = f"/api/atendimento/chamados/{self.chamado['id']}/espera/decidir"
        corpo = {"espera_id": self.espera_id, "decisao": "RESOLVIDO"}
        self.assertEqual(self.cliente("galpao").post(url, json=corpo, headers=ORIGEM).status_code, 403)
        self.assertEqual(self.cliente().post(url, json=corpo, headers={"Origin": "http://outro.site"}).status_code, 403)
        self.assertEqual(ec.detalhe(self.conn, self.espera_id)["estado"], "ABERTA")


class TestTelasCarregam(Base):
    """As duas telas (desktop e celular) renderizam sem erro de template e trazem a decisao e o aviso."""

    def test_atendimento_desktop_e_mobile_renderizam(self):
        for caminho in ("/atendimento", "/atendimento/mobile"):
            resp = self.cliente().get(caminho)
            self.assertEqual(resp.status_code, 200, caminho)
            html = resp.get_data(as_text=True)
            self.assertIn("Registrar decisão do embarcador", html, caminho)
            self.assertIn(AVISO_RETORNO, html, caminho)
            self.assertIn("espera/decidir", html, caminho)
            # rereview W4: o select comeca vazio e o vazio e recusado sem chamar o servidor
            self.assertIn('<select data-espera-decisao aria-label="Decisão do embarcador">'
                          '<option value="" selected>Escolha…</option>', html, caminho)
            self.assertIn("if (!decisao) { alert('Escolha a decisão do embarcador.'); return; }", html, caminho)

    def test_embarcadores_renderiza_com_a_coluna_do_grupo(self):
        html = self.cliente().get("/embarcadores").get_data(as_text=True)
        self.assertIn("/api/embarcadores/grupos", html)
        self.assertIn("/api/embarcadores/grupos/confirmar", html)


class RotuloDaOrigem(unittest.TestCase):
    def test_chamado_do_whatsapp_nao_aparece_como_pelo_portal(self):
        for tela in ("atendimento.html", "atendimento_mobile.html"):
            html = (Path(__file__).parent / "templates" / tela).read_text(encoding="utf-8")
            self.assertIn("c.origem === 'whatsapp' ? 'WhatsApp (responder no grupo)' : 'portal'", html, tela)


if __name__ == "__main__":
    unittest.main()

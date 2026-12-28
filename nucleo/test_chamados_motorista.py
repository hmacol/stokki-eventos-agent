# -*- coding: utf-8 -*-
"""
test_chamados_motorista.py

Testes do chat do motorista (aba Ajuda do app -- Hugo, 12/09/2026):
isolamento entre motoristas, triagem do assistente (modelo simulado),
escalada pra logística dentro e fora do horário, resposta da equipe
chegando no app, assunto urgente pulando a triagem e a fila do painel
separando motorista de cliente. Sem rede, sem e-mail, sem Claude:
SQLite temporário e o cliente Anthropic trocado por um duplo.
    python -m unittest nucleo.test_chamados_motorista -v
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

import chamados as ch  # noqa: E402  (portal_cliente/chamados.py)
from nucleo import api_motorista, assistente_motorista, auth_motorista as auth, banco, rotas  # noqa: E402
from nucleo import espera_cliente as ec, espera_cliente_avisos as av  # noqa: E402
from nucleo import grupos_embarcadores as ge, grupos_motoristas as gm  # noqa: E402

CPF, PIN, AGENT = "12345678901", "123456", 4242
CPF2, PIN2, AGENT2 = "99999999999", "654321", 777
GRUPO_EMB, GRUPO_MOT = "emb11@g.us", "mot@g.us"


def _rascunho(rascunho_id=1, agent_id=AGENT, data=None):
    data = data or date.today().isoformat()
    return {
        "id": rascunho_id, "data_alvo": data, "nome": f"Planejamento - #{rascunho_id}", "agent_id": agent_id,
        "motorista_nome": "Teste", "start_at": f"{data} 07:00:00", "km_estimado": 50.0, "status": "RASCUNHO",
        "paradas": [
            {"ordem": 1, "codigo": "PS-100", "titulo": "A", "destinatario_nome": "MERCADO CENTRAL",
             "endereco": "Rua A, 1", "latitude": -23.50, "longitude": -46.60, "volume_caixas": 4},
            {"ordem": 2, "codigo": "PS-200", "titulo": "B", "destinatario_nome": "PADARIA SOL",
             "endereco": "Rua B, 2", "latitude": -23.55, "longitude": -46.65, "volume_caixas": 2},
        ],
    }


class _RespostaFake:
    """Imita o retorno de messages.create com output_config json_schema."""
    def __init__(self, dados: dict):
        self.stop_reason = "end_turn"
        self.content = [mock.Mock(type="text", text=json.dumps(dados, ensure_ascii=False))]


class TestChatMotorista(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        raiz = Path(self._tmp.name)
        db = raiz / "t.db"
        # O núcleo e o atendimento moram no MESMO dados.db
        self._patches = [mock.patch.object(banco, "DB_PATH", db),
                         mock.patch.object(ch, "DB_PATH", db),
                         mock.patch.object(ch, "PASTA_ANEXOS", raiz / "chamados")]
        for p in self._patches:
            p.start()
        # E-mail nunca sai no teste: em_segundo_plano vira registro do que iria
        self.emails: list[tuple] = []
        self._patch_bg = mock.patch.object(ch, "em_segundo_plano",
                                           lambda fn, *a, **k: self.emails.append((fn.__name__, a, k)))
        self._patch_bg.start()

        self.config = {"api_motorista": {"secret_key": "segredo"},
                       "anthropic": {"api_key": "chave-de-teste"},
                       "portal_cliente": {"chamados": {"email_logistica": "logistica@freshlogbr.com",
                                                       "email_atendimento": "entregas@freshlogbr.com"}}}
        self.app = api_motorista.criar_app(self.config)
        self.cli = self.app.test_client()
        conn = banco.conectar()
        auth.criar_ou_atualizar_motorista(conn, CPF, "João da Silva", PIN, agent_id=AGENT, tipo_veiculo="FIORINO")
        auth.criar_ou_atualizar_motorista(conn, CPF2, "Outro Motorista", PIN2, agent_id=AGENT2)
        rotas.materializar_rascunho(_rascunho(), banco.PROVEDOR_APP, conn=conn)
        conn.close()

    def tearDown(self):
        self._patch_bg.stop()
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    # helpers -----------------------------------------------------------------
    def _auth(self, cpf=CPF, pin=PIN):
        r = self.cli.post("/api/login", json={"cpf": cpf, "pin": pin})
        self.assertEqual(r.status_code, 200, r.get_json())
        return {"Authorization": f"Bearer {r.get_json()['acesso']}"}

    def _iniciar(self, h):
        r = self.cli.post("/api/atendimento/conversas", headers=h)
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def _modelo(self, **campos):
        dados = {"resposta": "Ok.", "area": "entrega_problema", "assunto": "Teste", "resumo": "resumo",
                 "resolvido": False, "precisa_atendente": False, **campos}
        cliente = mock.Mock()
        cliente.messages.create.return_value = _RespostaFake(dados)
        return mock.patch.object(assistente_motorista, "_cliente_anthropic", return_value=cliente), cliente

    def _online(self):
        conn = ch.conectar()
        ch.gravar_status_atendente(conn, "hugo", "Hugo", "ONLINE")
        conn.close()

    # testes ------------------------------------------------------------------
    def test_estado_vazio_e_abertura_da_conversa(self):
        h = self._auth()
        e = self.cli.get("/api/atendimento/estado", headers=h).get_json()
        self.assertIsNone(e["ativo"])
        self.assertEqual(e["chamados"], [])
        self.assertEqual([a["valor"] for a in e["areas"]], list(ch.AREAS_MOTORISTA))
        self.assertIn("horario", e["situacao"])

        j = self._iniciar(h)
        self.assertEqual(j["chamado"]["status"], "COM_ASSISTENTE")
        self.assertEqual(len(j["mensagens"]), 1)
        self.assertEqual(j["mensagens"][0]["origem"], "assistente")
        # a saudação já traz os assuntos como chips
        self.assertEqual([o["valor"] for o in j["mensagens"][0]["opcoes"]], list(ch.AREAS_MOTORISTA))
        self.assertIn("João", j["mensagens"][0]["texto"])

        # o chamado nasce como MOTORISTA e não vaza pra listagem de cliente
        conn = ch.conectar()
        c = ch.buscar_chamado(conn, j["chamado"]["id"])
        self.assertEqual((c["tipo"], c["motorista_cpf"], c["agent_id"]), ("MOTORISTA", CPF, AGENT))
        self.assertTrue(c["de_motorista"])
        self.assertEqual(c["solicitante"], "João da Silva")
        self.assertEqual(ch.listar_chamados_cliente(conn, ""), [])
        conn.close()

    def test_triagem_area_parada_e_conversa_com_o_modelo(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]

        # 1) assunto por chip -> pergunta qual parada, com as paradas da rota
        r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                          json={"texto": "Problema na entrega", "chip": "entrega_problema"})
        self.assertEqual(r.status_code, 200, r.get_json())
        msgs = r.get_json()["mensagens"]
        self.assertEqual(msgs[-1]["origem"], "assistente")
        rotulos = [o["rotulo"] for o in msgs[-1]["opcoes"]]
        self.assertTrue(any("MERCADO CENTRAL" in x for x in rotulos), rotulos)
        self.assertEqual(rotulos[-1], "Não é sobre um pedido")
        cartao = msgs[-1]["opcoes"][0]["pedido"]
        self.assertEqual((cartao["codigo"], cartao["caixas"], cartao["situacao_rotulo"]), ("PS-100", 4, "Pendente"))

        # 2) pedido por chip -> vira a parada em foco e pergunta o que houve
        r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                          json={"texto": "1 · MERCADO CENTRAL", "chip": "PS-100"})
        ultima = r.get_json()["mensagens"][-1]
        self.assertIn("Parada 1", ultima["texto"])
        self.assertEqual(ultima["opcoes"][0]["valor"], "problema:fechado")
        conn = ch.conectar()
        c = ch.buscar_chamado(conn, chamado_id)
        self.assertEqual(c["pedido_ref"], "PS-100")
        self.assertEqual(c["area"], "entrega_problema")
        self.assertEqual(c["etapa_assistente"], "problema")
        self.assertIsNotNone(c["rota_id"])
        conn.close()

        # 3) texto livre -> modelo responde e o resumo/assunto ficam no chamado
        patch, cliente = self._modelo(resposta="Anotei, vou chamar a logística.", assunto="Cliente fechado",
                                      resumo="Motorista na parada 1, cliente fechado", precisa_atendente=True)
        with patch:
            r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                              json={"texto": "O cliente está fechado"})
        self.assertEqual(r.get_json()["mensagens"][-1]["texto"], "Anotei, vou chamar a logística.")
        self.assertEqual(r.get_json()["mensagens"][-1]["opcoes"][0]["acao"], "atendente")
        conn = ch.conectar()
        c = ch.buscar_chamado(conn, chamado_id)
        conn.close()
        self.assertEqual(c["assunto"], "Cliente fechado")
        self.assertIn("parada 1", c["resumo_assistente"])
        # o prompt levou a rota e as paradas reais do motorista
        sistema = cliente.messages.create.call_args.kwargs["system"]
        self.assertIn("MERCADO CENTRAL", sistema)
        self.assertIn("PADARIA SOL", sistema)
        self.assertIn("R$ 340", sistema.replace("340.0", "340"))

    def test_texto_livre_na_etapa_parada_nao_vira_referencia(self):
        # Achado em produção (12/09): o motorista respondeu "qual parada?"
        # contando o problema, e o texto virou a "parada" do chamado.
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                      json={"texto": "Problema na entrega", "chip": "entrega_problema"})
        patch, _ = self._modelo(resposta="Qual parada?", precisa_atendente=True)
        with patch:
            self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                          json={"texto": "O cliente esta fechado, ja esperei 15 minutos"})
        conn = ch.conectar()
        c = ch.buscar_chamado(conn, chamado_id)
        conn.close()
        self.assertEqual(c["pedido_ref"], "")
        self.assertEqual(c["etapa_assistente"], "livre")
        # mas citar a parada no texto ainda casa
        with self._modelo(resposta="Ok")[0]:
            self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                          json={"texto": "é o PS-200 da padaria"})
        conn = ch.conectar()
        self.assertEqual(ch.buscar_chamado(conn, chamado_id)["pedido_ref"], "PS-200")
        conn.close()

    def _marcar(self, codigo, situacao):
        conn = banco.conectar()
        conn.execute("UPDATE nucleo_paradas SET situacao = ? WHERE codigo = ?", (situacao, codigo))
        conn.commit()
        conn.close()

    def _falar(self, h, chamado_id, texto, chip=None):
        r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                          json={"texto": texto, **({"chip": chip} if chip else {})})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def _chamado(self, chamado_id):
        conn = ch.conectar()
        try:
            return ch.buscar_chamado(conn, chamado_id)
        finally:
            conn.close()

    def test_lista_de_pedidos_traz_todos_pendentes_primeiro(self):
        # Hugo, 13/09: antes só as 6 pendentes -- problema de canhoto/avaria
        # depois da entrega não tinha como apontar o pedido.
        self._marcar("PS-100", "ENTREGUE")
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        msg = self._falar(h, chamado_id, "Problema na entrega", "entrega_problema")["mensagens"][-1]
        codigos = [o["pedido"]["codigo"] for o in msg["opcoes"] if o.get("pedido")]
        self.assertEqual(codigos, ["PS-200", "PS-100"])
        self.assertIn("Toque no cliente", msg["texto"])

    def test_pedido_pelo_numero_e_com_relato_vai_direto_pro_modelo(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        self._falar(h, chamado_id, "Problema na entrega", "entrega_problema")
        # só o número: acha a parada e pergunta o que houve
        msg = self._falar(h, chamado_id, "200")["mensagens"][-1]
        self.assertIn("PADARIA SOL", msg["texto"])
        self.assertEqual(self._chamado(chamado_id)["pedido_ref"], "PS-200")

        # número + relato na etapa parada: não pergunta de novo, conversa
        outro = self._iniciar(h)["chamado"]["id"]
        self._falar(h, outro, "Problema na entrega", "entrega_problema")
        patch, cliente = self._modelo(resposta="Há quanto tempo?", sugestoes=["Menos de 10 min", "Mais de 30 min"])
        with patch:
            msg = self._falar(h, outro, "o PS-200 ta fechado ninguem atende")["mensagens"][-1]
        self.assertEqual(self._chamado(outro)["pedido_ref"], "PS-200")
        cliente.messages.create.assert_called_once()
        self.assertEqual([o["rotulo"] for o in msg["opcoes"]], ["Menos de 10 min", "Mais de 30 min", "Falar com a logística"])

    def test_chip_de_problema_vira_assunto_e_modelo_pergunta_com_sugestoes(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        self._falar(h, chamado_id, "Problema na entrega", "entrega_problema")
        self._falar(h, chamado_id, "2 · PADARIA SOL", "PS-200")
        patch, cliente = self._modelo(resposta="Há quanto tempo está esperando?",
                                      sugestoes=["Menos de 10 min", "10 a 30 min", "Mais de 30 min", "x", "y"])
        with patch:
            msg = self._falar(h, chamado_id, "Local fechado / ninguém atende", "problema:fechado")["mensagens"][-1]
        self.assertEqual(len([o for o in msg["opcoes"] if o["acao"] == "chip"]), 4)
        sistema = cliente.messages.create.call_args.kwargs["system"]
        self.assertIn("UMA pergunta por vez", sistema)
        self.assertIn("Pedido citado: PS-200", sistema)
        self.assertEqual(cliente.messages.create.call_args.kwargs["messages"][-1]["content"], "Local fechado / ninguém atende")
        # "Outro" não gasta modelo: pede a frase
        outro = self._iniciar(h)["chamado"]["id"]
        self._falar(h, outro, "Problema na entrega", "entrega_problema")
        self._falar(h, outro, "1 · MERCADO CENTRAL", "PS-100")
        self.assertIn("uma frase", self._falar(h, outro, "Outro", "problema:outro")["mensagens"][-1]["texto"])

    def test_modelo_pede_pedido_mostra_lista_uma_vez_so(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        patch, _ = self._modelo(resposta="Qual pedido?", pedir_pedido=True)
        with patch:
            msg = self._falar(h, chamado_id, "o cliente nao quer receber")["mensagens"][-1]
            self.assertTrue(any(o.get("pedido") for o in msg["opcoes"]))
            self.assertEqual(self._chamado(chamado_id)["etapa_assistente"], "parada")
            # escreveu de novo sem escolher: não insiste com a lista
            msg = self._falar(h, chamado_id, "ele disse que nao pediu")["mensagens"][-1]
        self.assertFalse(any(o.get("pedido") for o in msg["opcoes"]))
        self.assertEqual(self._chamado(chamado_id)["etapa_assistente"], "livre")

    def test_ja_contou_o_problema_nao_pergunta_de_novo(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        with self._modelo(resposta="x", pedir_pedido=True)[0]:
            msg = self._falar(h, chamado_id, "o cliente disse que nao fez esse pedido")["mensagens"][-1]
        self.assertEqual(msg["texto"], "Entendi. Qual pedido? Toque no cliente na lista.")
        patch, cliente = self._modelo(resposta="Ele recusou tudo ou só parte?", sugestoes=["Tudo", "Só parte"])
        with patch:
            msg = self._falar(h, chamado_id, "2 · PADARIA SOL", "PS-200")["mensagens"][-1]
        cliente.messages.create.assert_called_once()
        self.assertEqual(msg["texto"], "Ele recusou tudo ou só parte?")
        self.assertEqual(self._chamado(chamado_id)["pedido_ref"], "PS-200")

    def test_ajuda_pelo_cartao_do_pedido(self):
        # "Solicitar ajuda para este pedido" no cartão da parada (Hugo, 13/09)
        conn = banco.conectar()
        parada_id = conn.execute("SELECT id FROM nucleo_paradas WHERE codigo = 'PS-200'").fetchone()[0]
        conn.close()
        h = self._auth()
        r = self.cli.post("/api/atendimento/conversas", headers=h, json={"parada_id": parada_id})
        self.assertEqual(r.status_code, 200, r.get_json())
        j = r.get_json()
        msg = j["mensagens"][-1]
        self.assertIn("PADARIA SOL", msg["texto"])
        self.assertEqual(msg["opcoes"][0]["valor"], "problema:fechado")
        c = self._chamado(j["chamado"]["id"])
        self.assertEqual((c["pedido_ref"], c["parada_id"], c["area"], c["etapa_assistente"]),
                         ("PS-200", parada_id, "entrega_problema", "problema"))
        self.assertIsNotNone(c["rota_id"])
        # tocar de novo volta pra mesma conversa, não abre outra
        r2 = self.cli.post("/api/atendimento/conversas", headers=h, json={"parada_id": parada_id}).get_json()
        self.assertEqual(r2["chamado"]["id"], j["chamado"]["id"])
        # pedido de outro motorista não abre
        h2 = self._auth(CPF2, PIN2)
        self.assertEqual(self.cli.post("/api/atendimento/conversas", headers=h2, json={"parada_id": parada_id}).status_code, 404)

    def test_sem_rota_pede_o_numero_do_pedido(self):
        h = self._auth(CPF2, PIN2)
        chamado_id = self._iniciar(h)["chamado"]["id"]
        msg = self._falar(h, chamado_id, "Problema na entrega", "entrega_problema")["mensagens"][-1]
        self.assertIn("número do pedido", msg["texto"])
        msg = self._falar(h, chamado_id, "38905")["mensagens"][-1]
        self.assertIn("PS-38905", msg["texto"])
        self.assertEqual(self._chamado(chamado_id)["pedido_ref"], "PS-38905")

    def test_codigo_base_e_localizar_por_numero(self):
        self.assertEqual(assistente_motorista.codigo_base("#PS-38905-R2"), "PS-38905")
        paradas = [{"ordem": 3, "codigo": "#PS-38905-R2", "destinatario_nome": "EZEQUIEL"}]
        self.assertIs(assistente_motorista.localizar_parada("ps 38905", paradas), paradas[0])
        self.assertIs(assistente_motorista.localizar_parada("38905", paradas), paradas[0])
        self.assertIsNone(assistente_motorista.localizar_parada("3890", paradas))

    def test_assunto_urgente_pula_a_triagem(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                          json={"texto": "Veículo, acidente ou atraso", "chip": "veiculo"})
        msg = r.get_json()["mensagens"][-1]
        self.assertIn("urgente", msg["texto"])
        self.assertEqual([o["acao"] for o in msg["opcoes"]], ["atendente"])   # sem "resolveu"
        self.assertEqual(r.get_json()["chamado"]["assunto"], "Veículo / acidente / atraso")

    def test_pedir_logistica_dentro_e_fora_do_horario(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                      json={"texto": "quebrou o carro", "chip": "veiculo"})

        # fora do horário da logística (madrugada): vira chamado + e-mail
        with mock.patch.object(ch, "situacao_horario",
                               return_value={"dentro": False, "motivo": "depois", "volta_em": "amanhã às 6h"}):
            r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/acao", headers=h, json={"tipo": "atendente"})
        self.assertEqual(r.get_json()["chamado"]["status"], "AGUARDANDO_FL")
        self.assertEqual([e[0] for e in self.emails], ["email_para_atendimento"])
        self.emails.clear()

        # dentro do horário e com atendente online: entra na fila, sem e-mail
        self._online()
        conn = ch.conectar()
        ch.atualizar_chamado(conn, chamado_id, status=ch.STATUS_COM_ASSISTENTE)
        conn.close()
        with mock.patch.object(ch, "situacao_horario", return_value={"dentro": True, "motivo": None, "volta_em": ""}):
            r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/acao", headers=h, json={"tipo": "atendente"})
        self.assertEqual(r.get_json()["chamado"]["status"], "NA_FILA")
        self.assertEqual(self.emails, [])

    def test_audio_so_no_atendimento_humano(self):
        # Hugo, 08/10: o motorista manda áudio só depois que a conversa chega
        # na logística; o assistente não ouve áudio.
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        url = f"/api/atendimento/chamados/{chamado_id}/mensagens"
        gravacao = lambda: {"texto": "Áudio", "anexos": (io.BytesIO(b"\x00\x00\x00\x18ftypM4A "), "gravacao.m4a")}

        r = self.cli.post(url, headers=h, data=gravacao(), content_type="multipart/form-data")
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertEqual(list((Path(self._tmp.name) / "chamados").rglob("*.m4a")), [])

        conn = ch.conectar()
        ch.entrar_na_fila(conn, ch.buscar_chamado(conn, chamado_id), self.config)
        conn.close()
        r = self.cli.post(url, headers=h, data=gravacao(), content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_json())
        anexo = next(m for m in r.get_json()["mensagens"] if m["anexos"])["anexos"][0]
        self.assertEqual(anexo["tipo"], "m4a")

        r = self.cli.get(f"/api/atendimento/chamados/{chamado_id}/anexos/{anexo['arquivo']}", headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.mimetype.startswith("audio/"), r.mimetype)
        self.assertNotIn("attachment", r.headers.get("Content-Disposition", ""))

    def test_resposta_da_equipe_chega_no_app_e_conta_como_nao_lida(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        conn = ch.conectar()
        chamado = ch.buscar_chamado(conn, chamado_id)
        ch.entrar_na_fila(conn, chamado, self.config)
        chamado = ch.buscar_chamado(conn, chamado_id)
        _, chamado, mandar = ch.registrar_mensagem_equipe(conn, chamado, "hugo", "Hugo",
                                                          "Pode dar o insucesso e seguir.", [], self.config)
        # motorista sem e-mail cadastrado: nada de e-mail, o app é o canal
        self.assertTrue(mandar)
        self.assertEqual(ch.emails_do_solicitante(conn, chamado), [])
        self.assertEqual(ch.nao_lidas_motorista(conn, CPF), 1)
        conn.close()

        self.assertEqual(self.cli.get("/api/atendimento/nao-lidas", headers=h).get_json()["nao_lidas"], 1)
        r = self.cli.get(f"/api/atendimento/chamados/{chamado_id}", headers=h).get_json()
        self.assertEqual(r["mensagens"][-1]["texto"], "Pode dar o insucesso e seguir.")
        self.assertEqual(r["mensagens"][-1]["origem"], "equipe")
        # abrir a conversa zera o não lido
        self.assertEqual(self.cli.get("/api/atendimento/nao-lidas", headers=h).get_json()["nao_lidas"], 0)

    def test_app_que_informa_versao_abre_a_conversa(self):
        # 16/12: com X-App-Versao/X-App-Plataforma repetidos a requisicao segurava a escrita do
        # banco e o marcar_lidas (outra conexao) esperava 30 s por ela mesma e devolvia 500.
        cabecalhos = {"X-App-Versao": "1.2.0", "X-App-Plataforma": "android"}
        r = self.cli.post("/api/login", json={"cpf": CPF, "pin": PIN}, headers=cabecalhos)
        h = {"Authorization": f"Bearer {r.get_json()['acesso']}", **cabecalhos}
        chamado_id = self._iniciar(h)["chamado"]["id"]
        self.assertEqual(self.cli.get(f"/api/atendimento/chamados/{chamado_id}", headers=h).status_code, 200)

    def test_motorista_nao_ve_conversa_de_outro(self):
        h1, h2 = self._auth(), self._auth(CPF2, PIN2)
        meu = self._iniciar(h1)["chamado"]["id"]
        self.assertEqual(self.cli.get(f"/api/atendimento/chamados/{meu}", headers=h2).status_code, 404)
        self.assertEqual(self.cli.post(f"/api/atendimento/chamados/{meu}/mensagens", headers=h2,
                                       json={"texto": "oi"}).status_code, 404)
        self.assertEqual(self.cli.post(f"/api/atendimento/chamados/{meu}/acao", headers=h2,
                                       json={"tipo": "atendente"}).status_code, 404)
        self.assertEqual(self.cli.get("/api/atendimento/estado", headers=h2).get_json()["chamados"], [])
        self.assertEqual(self.cli.get("/api/atendimento/estado", headers=h1).get_json()["ativo"]["chamado"]["id"], meu)

    def test_encerrar_e_reabrir(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/acao", headers=h, json={"tipo": "resolvido"})
        self.assertEqual(r.get_json()["chamado"]["status"], "RESOLVIDO")
        self.assertEqual(r.get_json()["chamado"]["resolvido_por"], "assistente")
        # sem e-mail cadastrado, o histórico não é disparado
        self.assertEqual(self.emails, [])
        # mensagem nova reabre
        patch, _ = self._modelo(resposta="Voltei.")
        with patch:
            r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h, json={"texto": "voltou o problema"})
        self.assertNotEqual(r.get_json()["chamado"]["status"], "RESOLVIDO")

    def test_fila_do_painel_separa_motorista_de_cliente(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        conn = ch.conectar()
        ch.entrar_na_fila(conn, ch.buscar_chamado(conn, chamado_id), self.config)
        ch.criar_chamado(conn, {"cnpj": "00000000000191", "nome": "CLIENTE X"}, origem="chat",
                         status=ch.STATUS_NA_FILA, assunto="Pedido atrasado")
        motoristas = ch.listar_fila(conn, "motoristas")
        self.assertEqual([c["id"] for c in motoristas], [chamado_id])
        self.assertTrue(motoristas[0]["de_motorista"])
        self.assertEqual(motoristas[0]["solicitante"], "João da Silva")
        fila = ch.listar_fila(conn, "fila")
        self.assertEqual(len(fila), 2)                                  # uma fila só
        contagens = ch.contagens_fila(conn)
        self.assertEqual((contagens["motoristas"], contagens["fila"]), (1, 2))
        # área do motorista é traduzida pelo catálogo dele, não pelo do cliente
        ch.atualizar_chamado(conn, chamado_id, area="pagamento")
        self.assertEqual(ch.buscar_chamado(conn, chamado_id)["area_rotulo"], "Pagamento (rota, km, pedágio)")
        conn.close()

    def test_horario_da_logistica_e_mais_largo_que_o_do_cliente(self):
        cedo = datetime(2026, 9, 14, 6, 30)         # segunda, 6h30
        sabado = datetime(2026, 9, 19, 10, 0)
        self.assertFalse(ch.situacao_horario(self.config, cedo)["dentro"])
        self.assertTrue(ch.situacao_horario(self.config, cedo, ch.PERFIL_LOGISTICA)["dentro"])
        self.assertFalse(ch.situacao_horario(self.config, sabado)["dentro"])
        self.assertTrue(ch.situacao_horario(self.config, sabado, ch.PERFIL_LOGISTICA)["dentro"])
        # almoço do cliente não vale pra logística
        almoco = datetime(2026, 9, 14, 13, 30)
        self.assertEqual(ch.situacao_horario(self.config, almoco)["motivo"], "almoco")
        self.assertTrue(ch.situacao_horario(self.config, almoco, ch.PERFIL_LOGISTICA)["dentro"])


class _EnviosFalsos:
    """Duplo de espera_cliente_avisos.Envios: grava cada envio e diz que saiu. Nada sai."""

    def __init__(self):
        self.chamadas: list[tuple] = []

    def envios(self) -> av.Envios:
        return av.Envios(whatsapp=self._whatsapp, email=self._email, logistica=self._logistica)

    def _whatsapp(self, espera_id, etapa, grupo_id, grupo_nome, texto, config):
        self.chamadas.append(("whatsapp", etapa, grupo_id))
        return "enviado"

    def _email(self, destinos, assunto, html, config):
        self.chamadas.append(("email", assunto))
        return True

    def _logistica(self, espera_id, etapa, texto, config):
        self.chamadas.append(("logistica", etapa))
        return "enviado"


class TestEsperaNoChat(unittest.TestCase):
    """Ajuda por espera no cliente (Hugo, 18/12/2026): lista de motivos, motivo que aciona o
    embarcador sem passar pelo modelo, etapa de espera e botões da pergunta dos 30 minutos em
    qualquer status. Os envios passam por um duplo; em_segundo_plano roda o iniciar_envios na
    hora (ou só grava, quando o teste quer ver a ordem) e só grava o resto."""

    # mesmo banco, app e motoristas do TestChatMotorista
    tearDown = TestChatMotorista.tearDown
    _auth, _iniciar, _falar, _chamado, _modelo, _marcar = (
        TestChatMotorista._auth, TestChatMotorista._iniciar, TestChatMotorista._falar,
        TestChatMotorista._chamado, TestChatMotorista._modelo, TestChatMotorista._marcar)

    def setUp(self):
        TestChatMotorista.setUp(self)
        self._patch_bg.stop()
        self.rodar_na_hora = True
        self.em_fundo: list[tuple] = []
        self._patch_bg = mock.patch.object(ch, "em_segundo_plano", self._segundo_plano)
        self._patch_bg.start()
        self.envios = _EnviosFalsos()
        for p in (mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}),
                  mock.patch.object(av, "envios_padrao", self.envios.envios),
                  mock.patch.object(gm, "grupo_do_motorista", lambda conn, agent_id: (
                      {"grupo_id": GRUPO_MOT, "grupo_nome": "FRESHLOG + JOAO"} if agent_id == AGENT else None))):
            p.start()
            self.addCleanup(p.stop)
        self.config["portal_cliente"]["secret_key"] = "segredo"
        self.config["espera_cliente"] = {"ativo": True, "forcar_destino_whatsapp": ""}
        conn = ch.conectar()
        conn.execute("UPDATE nucleo_paradas SET sender_id = 11, remetente_nome = 'EMB A'")
        conn.execute("UPDATE nucleo_rotas SET status = ?", (banco.ROTA_EM_ROTA,))   # a lista nova so vale em rota iniciada
        conn.execute("CREATE TABLE interno (sender_id INTEGER, cnpj_embarcador TEXT, apelido TEXT, "
                     "nome_remetente TEXT, email TEXT)")
        conn.execute("INSERT INTO interno VALUES (11, '1', 'Emb A', 'EMB A LTDA', 'a@emb.com')")
        conn.commit()
        ge.confirmar(conn, 11, GRUPO_EMB, "Grupo EMB A", "hugo")
        self.ids = {r["codigo"]: r["id"] for r in conn.execute("SELECT id, codigo FROM nucleo_paradas")}
        conn.close()

    def _segundo_plano(self, fn, *a, **k):
        self.em_fundo.append((fn, a, k))
        if fn is av.iniciar_envios and self.rodar_na_hora:
            self._rodar(fn, a, k)

    def _rodar(self, fn, a, k):
        conn = ch.conectar()
        try:
            fn(conn, *a, **k)
        finally:
            conn.close()

    # helpers -----------------------------------------------------------------
    def _pela_parada(self, h, codigo="PS-100"):
        r = self.cli.post("/api/atendimento/conversas", headers=h, json={"parada_id": self.ids[codigo]})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def _textos(self, chamado_id):
        conn = ch.conectar()
        try:
            return [m["texto"] for m in ch.mensagens(conn, chamado_id) if m["origem"] == ch.ORIGEM_ASSISTENTE]
        finally:
            conn.close()

    def _esperas(self):
        conn = ch.conectar()
        try:
            ec.garantir_tabelas(conn)
            return [dict(r) for r in conn.execute("SELECT * FROM esperas_cliente ORDER BY id")]
        finally:
            conn.close()

    def _lista_de_hoje(self, msg):
        self.assertTrue(msg["texto"].endswith("O que aconteceu?"), msg["texto"])
        self.assertEqual([o["valor"] for o in msg["opcoes"]],
                         ["problema:" + k for k in assistente_motorista.PROBLEMAS_ENTREGA])

    def _lista_nova(self, msg):
        self.assertTrue(msg["texto"].endswith("Que tipo de ajuda você precisa?"), msg["texto"])
        self.assertEqual(msg["opcoes"], [{"rotulo": m["rotulo"], "valor": "problema:" + k, "acao": "chip"}
                                         for k, m in ec.MOTIVOS.items() if m.get("app", True)])

    # testes ------------------------------------------------------------------
    def test_duvida_nao_aparece_nos_chips_do_app(self):
        msg = self._pela_parada(self._auth())["mensagens"][-1]
        self.assertIn("duvida", ec.MOTIVOS)
        self.assertNotIn("problema:duvida", [o["valor"] for o in msg["opcoes"]])

    def test_chave_desligada_mostra_a_lista_e_a_pergunta_de_hoje(self):
        self.config["espera_cliente"]["ativo"] = False
        self._lista_de_hoje(self._pela_parada(self._auth())["mensagens"][-1])

    def test_motorista_fora_do_piloto_mostra_a_lista_de_hoje(self):
        self.config["espera_cliente"].update(forcar_destino_whatsapp="5511999999999", agentes_piloto=[AGENT2])
        self._lista_de_hoje(self._pela_parada(self._auth())["mensagens"][-1])
        # no piloto: lista nova
        self.config["espera_cliente"]["agentes_piloto"] = [AGENT]
        self._lista_nova(self._pela_parada(self._auth(), "PS-200")["mensagens"][-1])

    def test_chave_ligada_mostra_que_tipo_de_ajuda_com_nove_motivos_na_ordem(self):
        msg = self._pela_parada(self._auth())["mensagens"][-1]
        self._lista_nova(msg)
        self.assertEqual(len(msg["opcoes"]), 9)
        self.assertEqual(msg["opcoes"][0]["rotulo"], "Demora com o cliente vazio (possível problema na nota)")
        self.assertEqual(msg["opcoes"][-1]["rotulo"], "Outro")
        self.assertIn("MERCADO CENTRAL", msg["texto"])

    def test_parada_ja_entregue_mostra_a_lista_de_hoje(self):
        self._marcar("PS-100", "ENTREGUE")
        self._lista_de_hoje(self._pela_parada(self._auth())["mensagens"][-1])

    def test_rota_nao_iniciada_mostra_a_lista_de_hoje_e_nao_abre_espera(self):
        # rereview N4: olhando a rota de amanha a noite, o motivo nao aciona o embarcador
        def status_da_rota(status):
            conn = ch.conectar()
            conn.execute("UPDATE nucleo_rotas SET status = ?", (status,))
            conn.commit()
            conn.close()

        status_da_rota(banco.ROTA_PLANEJADA)
        h = self._auth()
        r = self._pela_parada(h)
        self._lista_de_hoje(r["mensagens"][-1])
        patch, _ = self._modelo()
        with patch:
            self._falar(h, r["chamado"]["id"], "Problema de nota fiscal confirmado com o cliente", "problema:nota")
        self.assertEqual(self._esperas(), [])
        self.assertEqual(self.em_fundo, [])
        self.assertEqual(self.envios.chamadas, [])
        # aceita mas nao iniciada tambem nao vale
        status_da_rota(banco.ROTA_ACEITA)
        conn = ch.conectar()
        try:
            self.assertIsNone(assistente_motorista._parada_em_espera(
                conn, {"parada_id": self.ids["PS-200"]}, {"agent_id": AGENT}, self.config))
        finally:
            conn.close()
        # rota em andamento: lista nova
        status_da_rota(banco.ROTA_EM_ROTA)
        self._lista_nova(self._pela_parada(h, "PS-200")["mensagens"][-1])

    def test_motivo_que_aciona_nao_chama_o_modelo_e_responde_recebido(self):
        h = self._auth()
        chamado_id = self._pela_parada(h)["chamado"]["id"]
        patch, cliente = self._modelo()
        with patch:
            r = self._falar(h, chamado_id, "Problema de nota fiscal confirmado com o cliente", "problema:nota")
        cliente.messages.create.assert_not_called()
        recebido = next(m for m in r["mensagens"] if m["texto"] == av.TEXTO_RECEBIDO)
        self.assertEqual(recebido["origem"], "assistente")
        c = self._chamado(chamado_id)
        self.assertEqual(c["assunto"], "Problema de nota fiscal confirmado com o cliente · PS-100")
        self.assertEqual(c["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)
        self.assertEqual(c["status"], ch.STATUS_COM_ASSISTENTE)
        [e] = self._esperas()
        self.assertEqual((e["motivo"], e["origem"], e["chamado_id"], e["parada_id"]),
                         ("nota", "MOTORISTA", chamado_id, self.ids["PS-100"]))
        # os envios foram pelo em_segundo_plano (aqui, na hora) e o grupo do embarcador recebeu
        self.assertEqual([f for f, _, _ in self.em_fundo], [av.iniciar_envios])
        self.assertIn(("whatsapp", "AVISO", GRUPO_EMB), self.envios.chamadas)
        self.assertTrue(self._textos(chamado_id)[-1].startswith("Já avisamos o embarcador às "))

    def test_ja_avisamos_so_aparece_depois_do_envio_em_segundo_plano(self):
        self.rodar_na_hora = False
        h = self._auth()
        chamado_id = self._pela_parada(h)["chamado"]["id"]
        r = self._falar(h, chamado_id, "Local fechado / ninguém atende", "problema:fechado")
        self.assertEqual(r["mensagens"][-1]["texto"], av.TEXTO_RECEBIDO)
        self.assertEqual(r["mensagens"][-1]["opcoes"], [assistente_motorista.OPCAO_ATENDENTE])
        self.assertFalse(any("Já avisamos" in t for t in self._textos(chamado_id)))
        self.assertEqual(self.envios.chamadas, [])          # nada saiu dentro da resposta ao motorista
        [(fn, args, kwargs)] = self.em_fundo
        self.assertIs(fn, av.iniciar_envios)
        self.assertEqual(args[0], [e["id"] for e in self._esperas()])
        self._rodar(fn, args, kwargs)                       # o "segundo plano" roda agora
        self.assertIn(("whatsapp", "AVISO", GRUPO_EMB), self.envios.chamadas)
        self.assertTrue(self._textos(chamado_id)[-1].startswith("Já avisamos o embarcador às "))

    def test_motivo_endereco_segue_para_o_modelo_como_hoje(self):
        h = self._auth()
        chamado_id = self._pela_parada(h)["chamado"]["id"]
        patch, cliente = self._modelo(resposta="O número existe?", sugestoes=["Sim", "Não"])
        with patch:
            msg = self._falar(h, chamado_id, "Não achei o endereço", "problema:endereco")["mensagens"][-1]
        cliente.messages.create.assert_called_once()
        self.assertEqual(cliente.messages.create.call_args.kwargs["messages"][-1]["content"], "Não achei o endereço")
        self.assertEqual(msg["texto"], "O número existe?")
        self.assertEqual(self._chamado(chamado_id)["etapa_assistente"], "livre")
        self.assertEqual(self._esperas(), [])
        self.assertEqual(self.em_fundo, [])
        # modelo fora: fica o título provisório com o rótulo do motivo
        outro = self._pela_parada(h, "PS-200")["chamado"]["id"]
        with mock.patch.object(assistente_motorista, "_cliente_anthropic", side_effect=RuntimeError("fora")), \
                self.assertLogs("nucleo.assistente_motorista", level="ERROR"):
            self._falar(h, outro, "Produto faltando ou avariado", "problema:produto")
        self.assertEqual(self._chamado(outro)["assunto"], "Produto faltando ou avariado · PS-200")

    def test_segundo_chamado_na_mesma_parada_mostra_andamento_e_nao_dispara(self):
        self.rodar_na_hora = False
        h = self._auth()
        primeiro = self._pela_parada(h)["chamado"]["id"]
        self._falar(h, primeiro, "Problema de nota fiscal confirmado com o cliente", "problema:nota")

        def segundo_chamado():
            # aba Ajuda -> assunto -> pedido: abre outro chamado para a mesma parada
            cid = self._iniciar(h)["chamado"]["id"]
            self._falar(h, cid, "Problema na entrega", "entrega_problema")
            self._falar(h, cid, "1 · MERCADO CENTRAL", "PS-100")
            return cid, self._falar(h, cid, "Local fechado / ninguém atende", "problema:fechado")["mensagens"][-1]

        # aviso ainda não saiu: o motorista lê o "Recebido"
        cid, msg = segundo_chamado()
        self.assertEqual(msg["texto"], av.TEXTO_RECEBIDO)
        self.assertEqual(msg["opcoes"], [assistente_motorista.OPCAO_ATENDENTE])
        self.assertEqual(self._chamado(cid)["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)

        fn, args, kwargs = self.em_fundo[0]
        self._rodar(fn, args, kwargs)
        conn = ch.conectar()
        quando = conn.execute("SELECT quando FROM esperas_cliente_envios WHERE etapa = 'AVISO' "
                              "AND destino = 'GRUPO_EMBARCADOR'").fetchone()[0]
        conn.close()
        _, msg = segundo_chamado()
        self.assertEqual(msg["texto"], f"O embarcador já foi avisado às {quando[11:16]}. Aguarde mais um instante.")
        # uma espera só, um disparo só
        self.assertEqual(len(self._esperas()), 1)
        self.assertEqual([f for f, _, _ in self.em_fundo], [av.iniciar_envios])
        self.assertEqual(len([c for c in self.envios.chamadas if c[1] == "AVISO"]), 1)

    def test_texto_livre_durante_a_espera_tem_resposta_fixa(self):
        h = self._auth()
        chamado_id = self._pela_parada(h)["chamado"]["id"]
        self._falar(h, chamado_id, "Pedido sem agendamento", "problema:sem_agendamento")
        fixa = "Recebido. Seguimos em contato com o cliente; se precisar, toque em Falar com a logística."
        patch, cliente = self._modelo()
        with patch:
            msg = self._falar(h, chamado_id, "o cliente disse que vai demorar")["mensagens"][-1]
            self.assertEqual((msg["texto"], msg["opcoes"]), (fixa, [assistente_motorista.OPCAO_ATENDENTE]))
            r = self.cli.post(f"/api/atendimento/chamados/{chamado_id}/mensagens", headers=h,
                              data={"texto": "", "anexos": (io.BytesIO(b"\xff\xd8\xff\xe0foto"), "nota.jpg")},
                              content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(r.get_json()["mensagens"][0]["anexos"])
        self.assertEqual(r.get_json()["mensagens"][-1]["texto"], fixa)
        cliente.messages.create.assert_not_called()
        self.assertEqual(self._chamado(chamado_id)["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)

    def _pergunta_feita(self, codigo, status):
        """Chamado da parada com a pergunta dos 30 minutos já feita e o status pedido."""
        chamado_id = self._pela_parada(self._auth(), codigo)["chamado"]["id"]
        conn = ch.conectar()
        ch.atualizar_chamado(conn, chamado_id, status=status)
        ec.registrar_pergunta(conn, self.ids[codigo], chamado_id, datetime.now())
        conn.close()
        return chamado_id

    def _resposta_da_pergunta(self, codigo):
        conn = ch.conectar()
        try:
            return conn.execute("SELECT resposta FROM esperas_cliente_perguntas WHERE parada_id = ?",
                                (self.ids[codigo],)).fetchone()[0]
        finally:
            conn.close()

    def test_chip_espera_sim_funciona_com_chamado_na_fila_e_em_atendimento(self):
        h = self._auth()
        for codigo, status in (("PS-100", ch.STATUS_NA_FILA), ("PS-200", ch.STATUS_EM_ATENDIMENTO)):
            chamado_id = self._pergunta_feita(codigo, status)
            r = self._falar(h, chamado_id, "Sim, acionar", "espera:sim")
            falas = [(m["origem"], m["texto"]) for m in r["mensagens"]]
            self.assertEqual(falas[0], ("cliente", "Sim, acionar"), codigo)     # a fala dele vem antes
            self.assertIn(("assistente", av.TEXTO_RECEBIDO), falas, codigo)
            c = self._chamado(chamado_id)
            self.assertEqual(c["status"], status, codigo)
            self.assertEqual(c["assunto"], f"Espera já passa de 30 minutos · {codigo}")
            e = self._esperas()[-1]
            self.assertEqual((e["motivo"], e["origem"], e["parada_id"], e["chamado_id"]),
                             ("espera30", "AUTO_30", self.ids[codigo], chamado_id), codigo)
            self.assertEqual(self._resposta_da_pergunta(codigo), "SIM")
        self.assertEqual(len(self._esperas()), 2)

    def test_chip_espera_nao_grava_a_resposta(self):
        h = self._auth()
        chamado_id = self._pergunta_feita("PS-100", ch.STATUS_COM_ASSISTENTE)
        patch, cliente = self._modelo()
        with patch:
            msg = self._falar(h, chamado_id, "Não, já estou sendo atendido", "espera:nao")["mensagens"][-1]
        cliente.messages.create.assert_not_called()
        self.assertEqual(msg["texto"], "Certo. Se precisar, é só chamar.")
        self.assertEqual(self._resposta_da_pergunta("PS-100"), "NAO")
        self.assertEqual(self._esperas(), [])
        self.assertEqual(self.envios.chamadas, [])

    # final F6a -----------------------------------------------------------------
    def _perguntado_pela_rotina(self, codigo="PS-100"):
        """Chamado criado pela própria pergunta dos 30 minutos (como a rotina faz)."""
        conn = ch.conectar()
        try:
            parada = dict(conn.execute("SELECT * FROM nucleo_paradas WHERE id = ?", (self.ids[codigo],)).fetchone())
            rota = dict(conn.execute("SELECT * FROM nucleo_rotas WHERE id = ?", (parada["rota_id"],)).fetchone())
            c = av.perguntar_30(conn, parada, rota, {"cpf": CPF, "nome": "João", "agent_id": AGENT}, self.config,
                                agora=datetime.now(), envios=self.envios.envios())
        finally:
            conn.close()
        return c["id"]

    def test_nao_resolve_o_chamado_da_pergunta_e_o_botao_do_pedido_abre_um_novo_com_a_lista(self):
        h = self._auth()
        chamado_id = self._perguntado_pela_rotina()
        r = self._falar(h, chamado_id, "Não, já estou sendo atendido", "espera:nao")
        self.assertIn("Certo. Se precisar, é só chamar.", [m["texto"] for m in r["mensagens"]])
        self.assertEqual(self._chamado(chamado_id)["status"], ch.STATUS_RESOLVIDO)
        self.assertEqual(self._resposta_da_pergunta("PS-100"), "NAO")
        novo = self._pela_parada(h)
        self.assertNotEqual(novo["chamado"]["id"], chamado_id)
        self._lista_nova(novo["mensagens"][-1])

    def test_nao_depois_de_o_motorista_escrever_nao_resolve(self):
        h = self._auth()
        chamado_id = self._perguntado_pela_rotina()
        conn = ch.conectar()
        ch.adicionar_mensagem(conn, ch.buscar_chamado(conn, chamado_id), ch.ORIGEM_CLIENTE, "João", "cliente demorando")
        conn.close()
        self._falar(h, chamado_id, "Não, já estou sendo atendido", "espera:nao")
        self.assertNotEqual(self._chamado(chamado_id)["status"], ch.STATUS_RESOLVIDO)

    # fix round 1 --------------------------------------------------------------
    def _segundo_chamado_tocando(self, h, chip="problema:fechado", rotulo="Local fechado / ninguém atende"):
        """Aba Ajuda -> assunto -> PS-100 -> motivo: outro chamado na mesma parada."""
        cid = self._iniciar(h)["chamado"]["id"]
        self._falar(h, cid, "Problema na entrega", "entrega_problema")
        self._falar(h, cid, "1 · MERCADO CENTRAL", "PS-100")
        return cid, self._falar(h, cid, rotulo, chip)["mensagens"][-1]

    def _espera_id(self):
        return self._esperas()[-1]["id"]

    def test_dois_toques_quase_juntos_disparam_um_aviso_so(self):
        h = self._auth()
        primeiro = self._pela_parada(h)["chamado"]["id"]
        self._falar(h, primeiro, "Problema de nota fiscal confirmado com o cliente", "problema:nota")
        # corrida: o segundo toque passa pela checagem antes do primeiro gravar e o abrir
        # devolve a espera existente
        with mock.patch.object(ec, "espera_da_parada", return_value=None):
            segundo, msg = self._segundo_chamado_tocando(h)
        self.assertEqual(len(self._esperas()), 1)
        self.assertEqual([f for f, _, _ in self.em_fundo], [av.iniciar_envios])
        self.assertEqual(len([c for c in self.envios.chamadas if c[1] == "AVISO"]), 1)
        recebidos = [t for c in (primeiro, segundo) for t in self._textos(c) if t == av.TEXTO_RECEBIDO]
        self.assertEqual(len(recebidos), 1)
        self.assertTrue(msg["texto"].startswith("O embarcador já foi avisado às "), msg["texto"])
        c = self._chamado(segundo)
        self.assertEqual(c["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)
        self.assertFalse(c["assunto"])                       # o assunto do segundo chamado não é reescrito

    def test_banco_travado_no_abrir_nao_deixa_o_chamado_em_espera(self):
        h = self._auth()
        falha = "Não consegui processar sua mensagem agora. Quer falar com a logística?"
        travado = mock.patch.object(ec, "abrir", side_effect=sqlite3.OperationalError("database is locked"))
        # pelo botão "Sim, acionar" (chamado na fila)
        pela_pergunta = self._pergunta_feita("PS-100", ch.STATUS_NA_FILA)
        with travado, self.assertLogs("nucleo.assistente_motorista", level="ERROR"):
            msg = self._falar(h, pela_pergunta, "Sim, acionar", "espera:sim")["mensagens"][-1]
        self.assertEqual((msg["texto"], msg["opcoes"]), (falha, [assistente_motorista.OPCAO_ATENDENTE]))
        self.assertNotEqual(self._chamado(pela_pergunta)["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)
        # pelo motivo na lista
        pelo_motivo = self._pela_parada(h, "PS-200")["chamado"]["id"]
        with travado, self.assertLogs("nucleo.assistente_motorista", level="ERROR"):
            msg = self._falar(h, pelo_motivo, "Pedido sem agendamento", "problema:sem_agendamento")["mensagens"][-1]
        self.assertEqual(msg["texto"], falha)
        self.assertNotEqual(self._chamado(pelo_motivo)["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)
        self.assertEqual(self._esperas(), [])
        self.assertEqual(self.em_fundo, [])

    def _em_espera(self, h, codigo="PS-100"):
        chamado_id = self._pela_parada(h, codigo)["chamado"]["id"]
        self._falar(h, chamado_id, "Problema de nota fiscal confirmado com o cliente", "problema:nota")
        self.assertEqual(self._chamado(chamado_id)["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)
        return chamado_id

    def test_espera_decidida_ou_encerrada_volta_a_conversa_com_o_modelo(self):
        h = self._auth()
        fixa = "Recebido. Seguimos em contato com o cliente; se precisar, toque em Falar com a logística."
        decidida = self._em_espera(h, "PS-100")
        conn = ch.conectar()
        ec.decidir(conn, self._espera_id(), "RETORNAR", "Fulano", "LINK")
        conn.close()
        patch, cliente = self._modelo(resposta="Pode registrar a não entrega.")
        with patch:
            msg = self._falar(h, decidida, "posso ir embora?")["mensagens"][-1]
        cliente.messages.create.assert_called_once()
        self.assertEqual(msg["texto"], "Pode registrar a não entrega.")
        self.assertEqual(self._chamado(decidida)["etapa_assistente"], "livre")

        encerrada = self._em_espera(h, "PS-200")
        conn = ch.conectar()
        ec.encerrar(conn, self._espera_id(), "BAIXA")
        conn.close()
        patch, cliente = self._modelo(resposta="Certo.")
        with patch:
            msg = self._falar(h, encerrada, "entreguei, e agora?")["mensagens"][-1]
        cliente.messages.create.assert_called_once()
        self.assertNotEqual(msg["texto"], fixa)
        self.assertEqual(self._chamado(encerrada)["etapa_assistente"], "livre")

    def test_espera_aguardando_prazo_mantem_a_resposta_fixa(self):
        h = self._auth()
        chamado_id = self._em_espera(h)
        conn = ch.conectar()
        ec.decidir(conn, self._espera_id(), "AGUARDAR_15", "Fulano", "LINK")
        conn.close()
        patch, cliente = self._modelo()
        with patch:
            msg = self._falar(h, chamado_id, "vai demorar?")["mensagens"][-1]
        cliente.messages.create.assert_not_called()
        self.assertEqual(msg["texto"],
                         "Recebido. Seguimos em contato com o cliente; se precisar, toque em Falar com a logística.")
        self.assertEqual(self._chamado(chamado_id)["etapa_assistente"], assistente_motorista.ETAPA_ESPERA)

    def test_andamento_de_espera_ja_decidida_mostra_a_orientacao(self):
        h = self._auth()
        self._em_espera(h)
        conn = ch.conectar()
        ec.decidir(conn, self._espera_id(), "RETORNAR", "Fulano", "LINK")
        esperado = av.texto_decisao_motorista(ec.detalhe(conn, self._espera_id()))
        conn.close()
        _, msg = self._segundo_chamado_tocando(h)
        self.assertEqual(msg["texto"], esperado)
        self.assertIn("Retorno autorizado pelo embarcador", msg["texto"])
        self.assertEqual(len(self._esperas()), 1)

    def test_chip_espera_sim_em_chamado_resolvido_e_recusado(self):
        h = self._auth()
        chamado_id = self._pergunta_feita("PS-100", ch.STATUS_RESOLVIDO)
        with self.assertLogs("nucleo.assistente_motorista", level="WARNING"):
            msg = self._falar(h, chamado_id, "Sim, acionar", "espera:sim")["mensagens"][-1]
        self.assertEqual(msg["texto"], "Não consegui acionar o embarcador (esta conversa já foi encerrada). "
                                       "Toque em Falar com a logística.")
        self.assertEqual(self._esperas(), [])
        self.assertEqual(self.em_fundo, [])
        self.assertEqual(self.envios.chamadas, [])

    def test_lista_nova_aparece_tambem_pelo_caminho_assunto_pedido(self):
        h = self._auth()
        chamado_id = self._iniciar(h)["chamado"]["id"]
        self._falar(h, chamado_id, "Problema na entrega", "entrega_problema")
        msg = self._falar(h, chamado_id, "2 · PADARIA SOL", "PS-200")["mensagens"][-1]
        self._lista_nova(msg)
        self.assertIn("PADARIA SOL", msg["texto"])


if __name__ == "__main__":
    unittest.main()

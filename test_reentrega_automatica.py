# -*- coding: utf-8 -*-
"""
test_reentrega_automatica.py

Reentrega automática de insucesso sem resposta em 12h (Hugo, 28/09) e a
reentrega copiando as caixas do original.

Rodar (da raiz):
    python -m unittest test_reentrega_automatica -v
"""
import unittest
from datetime import datetime, timezone
from unittest import mock

import expedir_pedidos as ep

AGORA = datetime(2026, 9, 30, 20, 0, tzinfo=timezone.utc)
LIVRE = dict(duplicado=False, agendado=False, respondido=False, tratado_na_torre=False)
ABERTO = dict(aberto_stokki=True)


def _servico(horas_atras=13, **extra):
    concluido = AGORA.timestamp() - horas_atras * 3600
    s = {"id": 1, "code": "#PS-100", "title": "Cliente X", "failed_reason_id": 8490,
         "completed_at": datetime.fromtimestamp(concluido, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")}
    s.update(extra)
    return s


class TestDecidirReentregaAuto(unittest.TestCase):
    def test_passou_12h_sem_decisao_reentrega(self):
        ok, _ = ep.decidir_reentrega_auto(_servico(13), AGORA, **LIVRE, **ABERTO)
        self.assertTrue(ok)

    def test_antes_de_12h_espera(self):
        ok, motivo = ep.decidir_reentrega_auto(_servico(11), AGORA, **LIVRE, **ABERTO)
        self.assertFalse(ok)
        self.assertIn("12h", motivo)

    def test_decisao_humana_ou_do_cliente_prevalece(self):
        for chave in LIVRE:
            with self.subTest(chave=chave):
                ok, _ = ep.decidir_reentrega_auto(_servico(30), AGORA, **{**LIVRE, chave: True}, **ABERTO)
                self.assertFalse(ok)

    def test_motivo_que_nao_reenvia_sozinho(self):
        ok, motivo = ep.decidir_reentrega_auto(_servico(30, failed_reason_id=8366), AGORA, **LIVRE, **ABERTO)
        self.assertFalse(ok)
        self.assertIn("não reenvia sozinho", motivo)

    def test_teto_da_cadeia(self):
        ok, _ = ep.decidir_reentrega_auto(_servico(30, code="#PS-100-R1"), AGORA, **LIVRE, **ABERTO)
        self.assertTrue(ok)
        ok, motivo = ep.decidir_reentrega_auto(_servico(30, code="#PS-100-R2"), AGORA, **LIVRE, **ABERTO)
        self.assertFalse(ok)
        self.assertIn("decisão humana", motivo)

    def test_trava_de_seguranca_da_revisao(self):
        casos = {
            "velho demais": (_servico(50), {}),
            "anterior à regra": (_servico(13, completed_at="2026-09-28 20:00:00"), {}),
            "combinado": (_servico(20, code="#PS-1, #PS-2"), {}),
            "fechado na Stokki": (_servico(20), {"aberto_stokki": False}),
            "sem retrato": (_servico(20), {"aberto_stokki": None}),
            "recriado à mão": (_servico(20), {"reentrega_na_vuupt": True}),
            "motivo fora do de-para": (_servico(20, failed_reason_id=99999), {}),
            "não reconheceu": (_servico(20, failed_reason_id=5563), {}),
        }
        for nome, (serv, extra) in casos.items():
            with self.subTest(nome):
                ok, _ = ep.decidir_reentrega_auto(serv, AGORA, **LIVRE, **{**ABERTO, **extra})
                self.assertFalse(ok)

    def test_retirada_nao_reenvia(self):
        ok, _ = ep.decidir_reentrega_auto(_servico(30, title="[RETIRADA] X"), AGORA, **LIVRE, **ABERTO)
        self.assertFalse(ok)


class TestDuplicarCopiaCaixas(unittest.TestCase):
    def test_reentrega_leva_caixas_nota_e_skills(self):
        vuupt = mock.Mock()
        vuupt.buscar_servico_por_code.return_value = None
        vuupt.criar_servico.return_value = {"id": 9}
        original = {"id": 1, "code": "#PS-100", "title": "T", "dimension_3": 7, "note": "portaria",
                    "skills": [{"id": 11, "name": "Seco-2"}], "customer_id": 5, "sender_id": 6}
        ep.duplicar_servico_por_insucesso(vuupt, original)
        payload = vuupt.criar_servico.call_args[0][0]
        self.assertEqual(payload["dimension_3"], 7)
        self.assertEqual(payload["note"], "portaria")
        self.assertEqual(payload["skills"], [{"id": 11}])
        self.assertEqual(payload["code"], "#PS-100-R1")

    def test_insucesso_lido_do_nucleo_copia_do_servico_completo_da_vuupt(self):
        completo = {"id": 1, "code": "#PS-100", "title": "T", "zone_id": 3, "duration_id": 4, "phone_number": "11",
                    "dimension_1": 2, "dimension_3": 7, "note": "portaria", "skills": [{"id": 11}]}
        vuupt = mock.Mock()
        vuupt.buscar_servico_por_code.return_value = None
        vuupt.criar_servico.return_value = {"id": 9}
        vuupt.listar_servicos.return_value = [completo]
        do_nucleo = {"id": 1, "code": "#PS-100", "title": "T do nucleo", "_fonte": "nucleo"}
        ep.duplicar_servico_por_insucesso(vuupt, do_nucleo)
        payload = vuupt.criar_servico.call_args[0][0]
        self.assertEqual((payload["zone_id"], payload["duration_id"], payload["phone_number"], payload["dimension_1"],
                          payload["skills"], payload["title"]), (3, 4, "11", 2, [{"id": 11}], "T (reentrega R1)"))

    def test_insucesso_do_nucleo_sem_o_servico_na_vuupt_nao_cria_reentrega(self):
        for resposta in ([], [{"id": 2}], RuntimeError("fora do ar")):
            vuupt = mock.Mock()
            vuupt.listar_servicos.side_effect = [resposta] if isinstance(resposta, list) else resposta
            self.assertIsNone(ep.duplicar_servico_por_insucesso(vuupt, {"id": 1, "code": "#PS-100", "_fonte": "nucleo"}))
            vuupt.criar_servico.assert_not_called()

    def test_nao_duplica_se_reentrega_ja_esta_no_pool(self):
        achados = {"PS-100": {"code": "PS-100", "status": "failed"},
                   "#PS-100-R1": {"code": "#PS-100-R1", "status": "not_assigned"}}
        vuupt = mock.Mock()
        vuupt.buscar_servico_por_code.side_effect = lambda c: achados.get(c)
        original = {"id": 1, "code": "#PS-100", "status": "failed"}
        self.assertIsNone(ep.duplicar_servico_por_insucesso(vuupt, original))
        vuupt.criar_servico.assert_not_called()

    def test_pool_acha_r2_com_r1_apagado_e_ignora_excluido(self):
        vuupt = mock.Mock()
        original = {"id": 1, "code": "#PS-100", "status": "done"}
        achados = {"#PS-100-R2": {"code": "#PS-100-R2", "status": "not_assigned"}}
        vuupt.buscar_servico_por_code.side_effect = lambda c: achados.get(c)
        self.assertEqual(ep.servico_ja_no_pool(vuupt, original)["code"], "#PS-100-R2")
        achados["#PS-100-R2"]["deleted_at"] = "2026-11-20 10:00:00"
        self.assertIsNone(ep.servico_ja_no_pool(vuupt, original))


class TestChaveReentregaAutomatica(unittest.TestCase):
    def test_arquivo_ausente_e_desligada(self):
        with mock.patch.object(ep, "_RAIZ", ep.Path(__file__).parent / "pasta_que_nao_existe"):
            self.assertFalse(ep.reentrega_automatica_ligada())

    def test_le_a_chave_do_arquivo(self):
        import tempfile
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = ep.Path(pasta) / "chaves.yaml"
            with mock.patch.object(ep, "_RAIZ", ep.Path(pasta)):
                arquivo.write_text("expedicao:\n  reentrega_automatica: true\n", encoding="utf-8")
                self.assertTrue(ep.reentrega_automatica_ligada())
                arquivo.write_text("outra:\n  coisa: true\n", encoding="utf-8")
                self.assertFalse(ep.reentrega_automatica_ligada())

    def test_chaves_do_repo_estao_pausadas(self):
        self.assertFalse(ep.reentrega_automatica_ligada())  # Hugo, 28/11


class TestReentregarOrquestracao(unittest.TestCase):
    def setUp(self):
        # a chave real (chaves.yaml) esta desligada desde 28/11; aqui testa a regra ligada
        p = mock.patch.object(ep, "reentrega_automatica_ligada", return_value=True)
        self.ligada = p.start()
        self.addCleanup(p.stop)

    def test_chave_desligada_nao_cria_e_lista_quem_espera(self):
        self.ligada.return_value = False
        with mock.patch.object(ep.fingerprint_duplicacao_insucesso, "ja_duplicado", return_value=False), \
             mock.patch.object(ep.fingerprint_duplicacao_agendada, "ja_agendado", return_value=False), \
             mock.patch("fingerprint_aguardando_resposta.ja_respondido", return_value=False), \
             mock.patch.object(ep, "_ids_tratados_na_torre", return_value=set()), \
             mock.patch.object(ep, "_fatos_do_banco", return_value=({"PS-100"}, set())), \
             mock.patch.object(ep, "VuuptClient") as cliente, \
             mock.patch.object(ep, "duplicar_servico_por_insucesso") as dup:
            r = ep.reentregar_insucessos_sem_resposta("t", [_servico(20)], modo_teste=False, agora=AGORA)
        dup.assert_not_called()
        cliente.assert_not_called()
        self.assertEqual(r["criadas"], [])
        self.assertEqual(len(r["aguardando_humano"]), 1)
        self.assertIn("pausada", r["aguardando_humano"][0])

    def test_cria_so_quem_venceu_e_registra(self):
        vencido, novo = _servico(20, id=1, code="#PS-1"), _servico(2, id=2, code="#PS-2")
        marcados = {}
        with mock.patch.object(ep.fingerprint_duplicacao_insucesso, "ja_duplicado", side_effect=lambda sid: sid in marcados), \
             mock.patch.object(ep.fingerprint_duplicacao_insucesso, "marcar_duplicado", side_effect=marcados.__setitem__), \
             mock.patch.object(ep.fingerprint_duplicacao_agendada, "ja_agendado", return_value=False), \
             mock.patch("fingerprint_aguardando_resposta.ja_respondido", return_value=False), \
             mock.patch.object(ep, "_ids_tratados_na_torre", return_value=set()), \
             mock.patch.object(ep, "_fatos_do_banco", return_value=({"PS-1", "PS-2"}, set())), \
             mock.patch("aplicar_resposta_insucesso._adquirir_trava", return_value=True), \
             mock.patch("aplicar_resposta_insucesso._liberar_trava"), \
             mock.patch.object(ep, "VuuptClient"), \
             mock.patch.object(ep, "duplicar_servico_por_insucesso", return_value={"code": "#PS-1-R1"}) as dup, \
             mock.patch.object(ep.tratativas, "registrar_evento") as evento:
            r = ep.reentregar_insucessos_sem_resposta("t", [vencido, novo], modo_teste=False, agora=AGORA)
        self.assertEqual(r["criadas"], ["PS-1 -> #PS-1-R1"])
        dup.assert_called_once()
        self.assertEqual(marcados, {1: "#PS-1-R1"})
        self.assertEqual(evento.call_args[0][2], "REENVIO_AUTOMATICO")

    def test_trava_ocupada_adia(self):
        with mock.patch.object(ep.fingerprint_duplicacao_insucesso, "ja_duplicado", return_value=False), \
             mock.patch.object(ep.fingerprint_duplicacao_agendada, "ja_agendado", return_value=False), \
             mock.patch("fingerprint_aguardando_resposta.ja_respondido", return_value=False), \
             mock.patch.object(ep, "_ids_tratados_na_torre", return_value=set()), \
             mock.patch.object(ep, "_fatos_do_banco", return_value=({"PS-100"}, set())), \
             mock.patch("aplicar_resposta_insucesso._adquirir_trava", return_value=False), \
             mock.patch.object(ep, "VuuptClient"), \
             mock.patch.object(ep, "duplicar_servico_por_insucesso") as dup:
            r = ep.reentregar_insucessos_sem_resposta("t", [_servico(20)], modo_teste=False, agora=AGORA)
        dup.assert_not_called()
        self.assertEqual(r["criadas"], [])


class TestRespostaNaoReenviar(unittest.TestCase):
    """Resposta "nao reenviar" do embarcador (aplicar_resposta_insucesso._cancelar_reentrega).
    Producao 30/11 (PS-44985): as reentregas R1 e R2 ja tinham saido e falhado de novo; o
    "cancelar" apagou as duas da Vuupt, a tentativa sumiu das rotas e o retorno saiu da tela.
    Regra do Hugo (01/12): rota nao iniciada pode excluir; rota iniciada, o motorista e
    avisado no app pra retornar com o pedido e a parada trava; o atendimento e sempre avisado."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        import aplicar_resposta_insucesso as resposta
        from nucleo import banco
        self.resposta = resposta
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Path(self._tmp.name) / "dados.db"
        self.conn = banco.conectar(self.db)
        self._patch = mock.patch.object(resposta, "_DB_PATH", self.db)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.conn.close()
        self._tmp.cleanup()

    def _rota(self, status="PLANEJADA", situacao="PENDENTE", operada_app=1):
        self.conn.execute("INSERT INTO nucleo_rotas (id, data_rota, nome, vuupt_route_id, agent_id, motorista_nome, "
                          "status, operada_app) VALUES (1, '2026-12-01', 'Planejamento #1', 900, 44, 'João', ?, ?)",
                          (status, operada_app))
        self.conn.execute("INSERT INTO nucleo_paradas (id, rota_id, ordem, service_id, codigo, situacao) "
                          "VALUES (10, 1, 1, 77, 'PS-1-R1', ?)", (situacao,))
        self.conn.commit()

    def _cancelar(self, status, status_done=None, route_id=None, token=""):
        vuupt = mock.Mock()
        vuupt.buscar_servico_por_code.return_value = {"id": 77, "code": "#PS-1-R1", "status": status,
                                                      "status_done": status_done, "route_id": route_id}
        with mock.patch("fingerprint_duplicacao_insucesso.buscar_novo_code", return_value="#PS-1-R1"),              mock.patch("fingerprint_duplicacao_insucesso.marcar_cancelado") as marcar:
            ok, detalhe = self.resposta._cancelar_reentrega({"service_id": 1, "code": "#PS-1"}, vuupt, token)
        return ok, detalhe, vuupt, marcar

    def _parada(self):
        return self.conn.execute("SELECT situacao, motivo_texto FROM nucleo_paradas WHERE id = 10").fetchone()

    def _retornando(self):
        import pedidos_retornando
        c = pedidos_retornando.conectar(self.db)
        try:
            return [dict(r) for r in c.execute("SELECT * FROM pedidos_retornando WHERE recebido_em IS NULL")]
        finally:
            c.close()

    def test_reentrega_ja_feita_nao_e_apagada_da_vuupt(self):
        for status_done, trecho in (("failed", "insucesso"), ("success", "ENTREGUE")):
            with self.subTest(status_done=status_done):
                ok, detalhe, vuupt, marcar = self._cancelar("done", status_done, route_id=900)
                self.assertTrue(ok)
                vuupt.cancelar_servico.assert_not_called()
                marcar.assert_called_once_with(1)  # a recusa fica registrada: nunca reenviar
                self.assertIn(trecho, detalhe)

    def test_reentrega_no_pool_e_apagada(self):
        ok, detalhe, vuupt, marcar = self._cancelar("not_assigned")
        self.assertTrue(ok)
        vuupt.cancelar_servico.assert_called_once_with(77)
        marcar.assert_called_once_with(1)
        self.assertEqual(self._retornando(), [])

    def test_rota_nao_iniciada_exclui_sem_retorno(self):
        self._rota("PLANEJADA")
        ok, _, vuupt, _ = self._cancelar("assigned", route_id=900)
        self.assertTrue(ok)
        vuupt.cancelar_servico.assert_called_once_with(77)
        self.assertEqual(self._retornando(), [])
        self.assertEqual(self._parada()["situacao"], "PENDENTE")  # a sincronizacao tira a parada

    def test_rota_iniciada_trava_a_parada_e_manda_o_motorista_retornar(self):
        self._rota("EM_ROTA")
        ok, detalhe, vuupt, marcar = self._cancelar("assigned", route_id=900)
        self.assertTrue(ok)
        vuupt.cancelar_servico.assert_called_once_with(77)   # sai da Vuupt: nunca mais e roteirizado
        marcar.assert_called_once_with(1)
        p = self._parada()
        self.assertEqual(p["situacao"], "CANCELADA")          # o app recusa iniciar/finalizar parada cancelada
        self.assertIn("retorne com o pedido", p["motivo_texto"].lower())
        ret = self._retornando()                               # entra na /retornos ate o galpao receber
        self.assertEqual([(r["service_id"], r["parada_id"], r["motorista_nome"]) for r in ret], [(77, 10, "João")])
        self.assertIn("João", detalhe)
        self.assertIn("avisado no app", detalhe)

    def test_motorista_no_app_da_vuupt_nao_recebe_aviso_e_o_atendimento_fica_sabendo(self):
        self._rota("EM_ROTA", operada_app=0)
        _, detalhe, _, _ = self._cancelar("assigned", route_id=900)
        self.assertEqual(len(self._retornando()), 1)
        self.assertNotIn("avisado no app", detalhe)
        self.assertIn("AVISAR o motorista", detalhe)

    def test_parada_ja_em_deslocamento_tambem_trava(self):
        # nucleo ainda nao viu a rota comecar, mas o servico ja esta em andamento na Vuupt
        self._rota("ACEITA", situacao="EM_DESLOCAMENTO")
        self._cancelar("on_route", route_id=900)
        self.assertEqual(self._parada()["situacao"], "CANCELADA")
        self.assertEqual(len(self._retornando()), 1)

    def test_rota_iniciada_so_na_vuupt_ao_vivo_tambem_conta(self):
        # motorista no app da Vuupt: o nucleo so espelha a cada 15 min
        self._rota("ACEITA")
        ao_vivo = {"id": 900, "status": "started", "servicos": []}
        with mock.patch("edicao_rota.ler_rota", return_value=ao_vivo) as ler:
            self._cancelar("accepted", route_id=900, token="tok")
        ler.assert_called_once_with("tok", 900)
        self.assertEqual(self._parada()["situacao"], "CANCELADA")
        self.assertEqual(len(self._retornando()), 1)

    def test_atendimento_recebe_a_situacao_de_cada_pedido(self):
        with mock.patch.object(self.resposta, "enviar_email") as enviar:
            self.resposta._notificar_atendimento_cancelamento(
                {"email_atendimento": "atendimento@teste"}, "Cliente ausente",
                [("#PS-1", True, "No carro de João: motorista avisado para retornar com o pedido."),
                 ("#PS-2", True, ""), ("#PS-3", False, "")],
                "Resposta dada pela página web.", "cliente@teste")
        corpo = enviar.call_args[0][2]
        self.assertIn("No carro de João", corpo)
        self.assertIn("Reenvio não será feito", corpo)
        self.assertIn("FALHA", corpo)


if __name__ == "__main__":
    unittest.main()

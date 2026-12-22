# -*- coding: utf-8 -*-
"""Mudar a data de um rascunho em edicao (Hugo, 22/12).
Rodar de dentro de painel_agentes/: py -3.11 -m unittest test_mudar_data_rota -v"""
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import rascunhos_rota  # noqa: E402

HOJE = date(2026, 12, 22)
AMANHA = date(2026, 12, 23)


class TestMudarData(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(rascunhos_rota, "DB_PATH", Path(self.tmp.name) / "dados.db"),
                  mock.patch("mapa_util.carregar_remetentes_por_sender_id", lambda: {}),
                  mock.patch.object(rascunhos_rota, "_carregar_config", lambda: {}),
                  mock.patch.object(rascunhos_rota.eventos_freshhub, "roteirizados")):
            p.start()
            self.addCleanup(p.stop)
        self.rid = self._criar(HOJE, "Planejamento - 22/12/2026 - #7", "2026-12-22T16:15:00Z", [1, 2, 3])

    def _criar(self, dia, nome, start_at, service_ids=()):
        rascunhos_rota.criar_lote_rascunhos(dia, [{"nome": nome, "start_location_base_id": 1,
                                                   "start_at": start_at, "sublote": []}])
        rid = [r for r in rascunhos_rota.listar_rascunhos_do_dia(dia) if r["nome"] == nome][-1]["id"]
        conn = rascunhos_rota._conectar()
        for ordem, sid in enumerate(service_ids):
            conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, service_id) VALUES (?, ?, ?)",
                         (rid, ordem, sid))
        conn.commit()
        conn.close()
        return rid

    def _sql(self, sql, params=()):
        conn = rascunhos_rota._conectar()
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def test_muda_dia_hora_lote_e_nome(self):
        r = rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        novo = rascunhos_rota.buscar_rascunho(self.rid)
        self.assertEqual((r["de"], r["para"]), ("2026-12-22", "2026-12-23"))
        self.assertEqual(r["nome_antigo"], "Planejamento - 22/12/2026 - #7")
        self.assertEqual(r["nome"], novo["nome"])
        self.assertEqual(novo["data_alvo"], "2026-12-23")
        self.assertEqual(novo["start_at"], "2026-12-23T16:15:00Z")
        self.assertEqual(novo["nome"], "Planejamento - 23/12/2026 - #1")
        self.assertTrue(novo["lote_id"].startswith("2026-12-23-"))
        self.assertEqual((novo["adiada_de"], novo["adiada_por"]), ("2026-12-22", "hugo"))
        self.assertTrue(novo["adiada_em"])
        self.assertEqual([p["service_id"] for p in novo["paradas"]], [1, 2, 3])
        self.assertEqual([x["id"] for x in rascunhos_rota.listar_rascunhos_do_dia(AMANHA)], [self.rid])
        self.assertEqual(rascunhos_rota.listar_rascunhos_do_dia(HOJE), [])

    def test_motivo_e_start_at_ilegivel(self):
        self._sql("UPDATE rascunhos_rota SET start_at = 'lixo' WHERE id = ?", (self.rid,))
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", motivo="cliente fechado", hoje=HOJE)
        novo = rascunhos_rota.buscar_rascunho(self.rid)
        self.assertEqual(novo["adiada_motivo"], "cliente fechado")
        self.assertEqual(novo["start_at"], "2026-12-23T09:00:00Z")  # start_at_rota: 06:00 BRT

    def test_entra_no_lote_do_destino_e_numera_depois_do_maior(self):
        self._criar(AMANHA, "Planejamento - 23/12/2026 - #4", "2026-12-23T09:00:00Z")
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        novo = rascunhos_rota.buscar_rascunho(self.rid)
        self.assertEqual(novo["nome"], "Planejamento - 23/12/2026 - #5")
        self.assertEqual(novo["lote_id"], rascunhos_rota.lote_ativo(AMANHA))

    def test_nome_digitado_fica_e_repetido_ganha_sufixo(self):
        self._sql("UPDATE rascunhos_rota SET nome = 'Litoral' WHERE id = ?", (self.rid,))
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        self.assertEqual(rascunhos_rota.buscar_rascunho(self.rid)["nome"], "Litoral")
        # volta pro dia 22 e cria outro "Litoral" no 23: agora a repetida ganha sufixo
        self._sql("UPDATE rascunhos_rota SET data_alvo = '2026-12-22' WHERE id = ?", (self.rid,))
        self._criar(AMANHA, "Litoral", "2026-12-23T09:00:00Z")
        r = rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        self.assertEqual(r["nome"], "Litoral (cópia)")
        self.assertEqual(rascunhos_rota.buscar_rascunho(self.rid)["nome"], "Litoral (cópia)")

    def test_recusas_nao_mudam_nada(self):
        casos = [
            (self.rid, date(2026, 12, 21), None, None),
            (self.rid, HOJE, None, None),
            (self.rid, AMANHA, "UPDATE rascunhos_rota SET status = 'ENVIADO' WHERE id = ?", None),
            (self.rid, AMANHA, "UPDATE rascunhos_rota SET status = 'OFERTADA' WHERE id = ?", None),
            (self.rid, AMANHA, "UPDATE rascunhos_rota SET lalamove_order_id = 'X1' WHERE id = ?", None),
            (999999, AMANHA, None, None),
        ]
        for rid, dia, prep, _ in casos:
            self._sql("UPDATE rascunhos_rota SET status = 'RASCUNHO', lalamove_order_id = NULL WHERE id = ?",
                      (self.rid,))
            if prep:
                self._sql(prep, (self.rid,))
            with self.assertRaises(ValueError, msg=f"{dia} {prep}"):
                rascunhos_rota.mudar_data(rid, dia, "hugo", hoje=HOJE)
            antes = rascunhos_rota.buscar_rascunho(self.rid)
            self.assertEqual(antes["data_alvo"], "2026-12-22", msg=f"{dia} {prep}")
            self.assertIsNone(antes["adiada_de"])

    def test_textos_das_recusas(self):
        with self.assertRaisesRegex(ValueError, "não pode ser anterior a hoje"):
            rascunhos_rota.mudar_data(self.rid, date(2026, 12, 21), "hugo", hoje=HOJE)
        with self.assertRaisesRegex(ValueError, r"A rota já é de 22/12\."):
            rascunhos_rota.mudar_data(self.rid, HOJE, "hugo", hoje=HOJE)
        with self.assertRaisesRegex(ValueError, "Rota não encontrada"):
            rascunhos_rota.mudar_data(999999, AMANHA, "hugo", hoje=HOJE)
        self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO' WHERE id = ?", (self.rid,))
        with self.assertRaisesRegex(ValueError, r"Só rota em edição muda de dia por aqui \(status=ENVIADO\)"):
            rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)

    def test_validar_nova_data(self):
        rascunhos_rota.validar_nova_data("2026-12-22", AMANHA, hoje=HOJE)  # nao levanta
        with self.assertRaisesRegex(ValueError, "anterior a hoje"):
            rascunhos_rota.validar_nova_data("2026-12-22", date(2026, 12, 21), hoje=HOJE)
        with self.assertRaisesRegex(ValueError, r"A rota já é de 23/12\."):
            rascunhos_rota.validar_nova_data("2026-12-23", AMANHA, hoje=HOJE)

    def test_publicacao_agendada_e_retirada_com_aviso(self):
        self._sql("UPDATE rascunhos_rota SET oferta_agendada_em = '2026-12-22 18:30', "
                  "oferta_agendada_erro = 'x' WHERE id = ?", (self.rid,))
        r = rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        novo = rascunhos_rota.buscar_rascunho(self.rid)
        self.assertIsNone(novo["oferta_agendada_em"])
        self.assertIsNone(novo["oferta_agendada_erro"])
        self.assertIn("publicação agendada", r["avisos"][0])

    def test_sem_agendamento_sem_aviso(self):
        self.assertEqual(rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)["avisos"], [])

    def test_lalamove_mantem_hora_no_novo_dia_e_zera_tentativas(self):
        self._sql("UPDATE rascunhos_rota SET lalamove_lancar_em = '2026-12-22 08:30', "
                  "lalamove_lancar_tentativas = 3 WHERE id = ?", (self.rid,))
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        novo = rascunhos_rota.buscar_rascunho(self.rid)
        self.assertEqual(novo["lalamove_lancar_em"], "2026-12-23 08:30")
        self.assertEqual(novo["lalamove_lancar_tentativas"], 0)

    def test_plano_original_nao_muda(self):
        self._sql("INSERT INTO rascunhos_plano_original (lote_id, rascunho_id, service_id) VALUES ('L', ?, 1)",
                  (self.rid,))
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        conn = rascunhos_rota._conectar()
        linhas = [tuple(x) for x in conn.execute(
            "SELECT lote_id, rascunho_id, service_id FROM rascunhos_plano_original WHERE rascunho_id = ?",
            (self.rid,))]
        conn.close()
        self.assertEqual(linhas, [("L", self.rid, 1)])

    def test_avisa_freshhub_com_nome_e_data_novos(self):
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        _, kw = rascunhos_rota.eventos_freshhub.roteirizados.call_args
        self.assertEqual(kw["rota_nome"], "Planejamento - 23/12/2026 - #1")
        self.assertEqual(kw["data_alvo"], "2026-12-23")
        self.assertEqual(kw["rascunho_id"], self.rid)

    def test_rodada_no_destino_nao_esconde_a_rota_movida(self):
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        rascunhos_rota.criar_lote_rascunhos(AMANHA, [{"nome": "Planejamento - 23/12/2026 - #2",
                                                      "start_location_base_id": 1,
                                                      "start_at": "2026-12-23T09:00:00Z", "sublote": []}],
                                            lote_id=rascunhos_rota.lote_ativo(AMANHA))
        self.assertEqual(len(rascunhos_rota.listar_rascunhos_do_dia(AMANHA)), 2)
        self.assertIn(1, rascunhos_rota.service_ids_em_rascunho_vivo(HOJE))

    def test_mudar_duas_vezes_e_voltar(self):
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        r = rascunhos_rota.mudar_data(self.rid, HOJE, "ana", motivo="voltou", hoje=HOJE)
        novo = rascunhos_rota.buscar_rascunho(self.rid)
        self.assertEqual(r["nome"], "Planejamento - 22/12/2026 - #1")
        self.assertEqual(novo["data_alvo"], "2026-12-22")
        self.assertEqual((novo["adiada_de"], novo["adiada_por"], novo["adiada_motivo"]),
                         ("2026-12-23", "ana", "voltou"))
        self.assertEqual(novo["start_at"], "2026-12-22T16:15:00Z")

    def test_voltar_nao_repete_nome_vivo_do_dia(self):
        rascunhos_rota.mudar_data(self.rid, AMANHA, "hugo", hoje=HOJE)
        self._criar(HOJE, "Planejamento - 22/12/2026 - #1", "2026-12-22T09:00:00Z")
        r = rascunhos_rota.mudar_data(self.rid, HOJE, "hugo", hoje=HOJE)
        self.assertEqual(r["nome"], "Planejamento - 22/12/2026 - #2")


class TestChecagemAgendados(unittest.TestCase):
    """checar_reagendamento_dia_fixo(com_agendados=True) lista pedidos agendados pra outra data."""

    def setUp(self):
        import fora_dia_fixo
        import planejamento_rotas
        self.pr = planejamento_rotas
        servicos = {1: {"id": 1, "scheduled_start": None},
                    2: {"id": 2, "scheduled_start": "2026-12-23 15:00:00"},
                    3: {"id": 3, "scheduled_start": "2026-12-26 15:00:00"}}
        vuupt = mock.Mock()
        vuupt.buscar_servico_por_id.side_effect = lambda sid: servicos[sid]
        for p in (mock.patch.object(self.pr, "VuuptClient", return_value=vuupt),
                  mock.patch.object(self.pr, "_carregar_config", return_value={}),
                  mock.patch.object(self.pr, "eh_sem_servico", return_value=False),
                  mock.patch.object(self.pr, "regra_dia_fixo_do_servico", return_value=None),
                  mock.patch.object(fora_dia_fixo, "carregar_tipos_carga", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def test_checagem_lista_agendados_de_outra_data(self):
        r = self.pr.checar_reagendamento_dia_fixo([1, 2, 3], "2026-12-23", com_agendados=True)
        self.assertEqual([(a["service_id"], a["data"]) for a in r["agendados"]], [(3, "2026-12-26")])
        self.assertEqual(r["fora_do_dia"], [])

    def test_checagem_sem_o_parametro_fica_igual(self):
        r = self.pr.checar_reagendamento_dia_fixo([1, 2, 3], "2026-12-23")
        self.assertNotIn("agendados", r)
        self.assertEqual(r, {"ok": True, "fora_do_dia": []})


AGENTE = 47084
ROTA_VUUPT_ANTIGA = 555
ROTA_VUUPT_NOVA = 777


class _BaseOrquestracao(unittest.TestCase):
    """mudar_data_rota com banco temporario e todo cliente externo simulado: cancelar na Vuupt
    (reverte o rascunho e devolve ok), envio (marca ENVIADO por SQL), push das ofertas, nucleo
    (conexao, rota do rascunho, oferta, registro do adiamento) e o aviso da equipe."""

    def setUp(self):
        import avisar_motoristas_rotas
        import aviso_rota_adiada
        import documentacao_rota
        import mudar_data_rota
        import planejamento_rotas
        from nucleo import avisos_app_whatsapp, banco as nucleo_banco, ofertas_rota_enviada, sincronizar_vuupt
        from regras import ofertas_rota
        from regras import veiculos as veiculos_regras
        self.mdr = mudar_data_rota
        self.ofertas_rota = ofertas_rota
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        banco = Path(self.tmp.name) / "dados.db"
        self.conn_nucleo = mock.MagicMock(name="conn_nucleo")
        # rota do nucleo pelo vuupt_route_id atual do rascunho (a "mais nova" do rascunho)
        self.rotas_nucleo = {ROTA_VUUPT_ANTIGA: {"id": 10, "vuupt_route_id": ROTA_VUUPT_ANTIGA},
                             ROTA_VUUPT_NOVA: {"id": 11, "vuupt_route_id": ROTA_VUUPT_NOVA}}
        self.resultado_envio = {"ok": True}
        self.agente_no_envio = "nao enviado"
        for p in (mock.patch.object(rascunhos_rota, "DB_PATH", banco),
                  mock.patch.object(ofertas_rota, "_DB_PATH", banco),
                  mock.patch("mapa_util.carregar_remetentes_por_sender_id", lambda: {}),
                  mock.patch.object(rascunhos_rota, "_carregar_config", lambda: {}),
                  mock.patch.object(rascunhos_rota.eventos_freshhub, "roteirizados"),
                  mock.patch.object(documentacao_rota, "descartar")):
            p.start()
            self.addCleanup(p.stop)

        def dubl(alvo, nome, **kw):
            p = mock.patch.object(alvo, nome, **kw)
            m = p.start()
            self.addCleanup(p.stop)
            return m

        self._cancelar_original = rascunhos_rota.cancelar_rota_enviada
        self.cancelar = dubl(rascunhos_rota, "cancelar_rota_enviada", side_effect=self._cancelar)
        self.confirmar = dubl(planejamento_rotas, "confirmar_envio_rascunhos", side_effect=self._confirmar)
        self.placas = dubl(planejamento_rotas, "placas_veiculos_vuupt", return_value={})
        self.push = dubl(avisar_motoristas_rotas, "push_ofertas_vps", return_value={"enviadas": 0, "falha": False})
        self.config_ofertas = dubl(ofertas_rota_enviada, "config_ofertas", return_value={"ativo": True})
        self.rota_do_rascunho = dubl(ofertas_rota_enviada, "rota_do_rascunho", side_effect=self._rota_do_rascunho)
        self.ofertar = dubl(ofertas_rota_enviada, "ofertar_pela_equipe", return_value={"ok": True, "oferta_id": 1})
        self.conectar = dubl(nucleo_banco, "conectar", return_value=self.conn_nucleo)
        self.registrar_adiamento = dubl(avisos_app_whatsapp, "registrar_adiamento")
        self.desfazer_adiamento = dubl(avisos_app_whatsapp, "desfazer_adiamento")
        self.espelhar = dubl(sincronizar_vuupt, "espelhar_rota_agora", return_value=True)   # nunca a Vuupt
        self.avisar =dubl(aviso_rota_adiada, "avisar", return_value={"grupo": True, "embarcadores": []})
        self.trava = dubl(veiculos_regras, "trava_sem_carro_ligada", return_value=False)
        self.seletor = dubl(planejamento_rotas, "seletor_veiculos", return_value=[])   # checar: nunca a Vuupt

        rascunhos_rota.criar_lote_rascunhos(HOJE, [{"nome": "Planejamento - 22/12/2026 - #7",
                                                    "start_location_base_id": 1,
                                                    "start_at": "2026-12-22T16:15:00Z", "sublote": []}])
        self.rid = rascunhos_rota.listar_rascunhos_do_dia(HOJE)[-1]["id"]
        for ordem, sid in enumerate((1, 2, 3)):
            self._sql("INSERT INTO rascunhos_parada (rascunho_id, ordem, service_id, codigo) VALUES (?, ?, ?, ?)",
                      (self.rid, ordem, sid, f"#PS-{sid}"))
        self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ?, agent_id = ?, vehicle_id = 9, "
                  "motorista_nome = 'João' WHERE id = ?", (ROTA_VUUPT_ANTIGA, AGENTE, self.rid))

    # -- dubles ---------------------------------------------------------------
    def _cancelar(self, rid, token):
        rascunhos_rota.reverter_para_rascunho(rid)
        return {"rascunho_id": rid, "ok": True}

    def _confirmar(self, ids, config):
        rid = ids[0]
        self.agente_no_envio = rascunhos_rota.buscar_rascunho(rid)["agent_id"]
        r = {"rascunho_id": rid, "codigos_nao_prontos": [], **self.resultado_envio}
        if r["ok"]:
            r.setdefault("vuupt_route_id", ROTA_VUUPT_NOVA)
            self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ? WHERE id = ?",
                      (r["vuupt_route_id"], rid))
        else:
            rascunhos_rota.marcar_erro_envio(rid, r["erro"])
        return [r]

    def _rota_do_rascunho(self, conn, rid):
        return self.rotas_nucleo.get(rascunhos_rota.buscar_rascunho(rid)["vuupt_route_id"])

    # -- ajudantes ------------------------------------------------------------
    def _sql(self, sql, params=()):
        conn = rascunhos_rota._conectar()
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def _mudar(self, **kw):
        args = dict(usuario="hugo", config={}, motivo="chuva", motorista="manter", hoje=HOJE)
        args.update(kw)
        return self.mdr.mudar(self.rid, args.pop("nova_data", AMANHA), **args)

    def _rascunho(self):
        return rascunhos_rota.buscar_rascunho(self.rid)


class TestMudarEnviada(_BaseOrquestracao):

    def test_enviada_manter(self):
        r = self._mudar()
        novo = self._rascunho()
        self.assertEqual((r["ok"], r["tipo"], novo["status"], novo["data_alvo"]), (True, "enviada", "ENVIADO", "2026-12-23"))
        self.assertEqual(novo["agent_id"], AGENTE)
        self.assertEqual(self.agente_no_envio, AGENTE)
        self.assertEqual(novo["adiada_motivo"], "chuva")
        self.assertEqual(novo["vuupt_route_id"], ROTA_VUUPT_NOVA)
        self.registrar_adiamento.assert_called_once_with(self.conn_nucleo, 10, "2026-12-23")   # rota ANTIGA do nucleo
        self.conn_nucleo.commit.assert_called()
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada para João")
        self.assertEqual(self.avisar.call_args.args[0]["data_alvo"], "2026-12-22")   # retrato de antes
        self.assertEqual(self.avisar.call_args.args[1:5], ("2026-12-22", "2026-12-23", "chuva", "hugo"))
        self.assertIs(self.avisar.call_args.kwargs["avisar_embarcadores"], False)
        self.assertEqual((r["de"], r["para"], r["nome"]), ("2026-12-22", "2026-12-23", "Planejamento - 23/12/2026 - #1"))
        self.assertEqual(r["reenvio"], {"ok": True})
        self.assertIsNone(r["oferta"])
        self.assertEqual(r["aviso"], {"grupo": True, "embarcadores": []})
        self.ofertar.assert_not_called()

    def test_motivo_limpo_e_cortado(self):
        self._mudar(motivo="  cliente   fechado " + "x" * 400, avisar_embarcadores=True)
        motivo = self._rascunho()["adiada_motivo"]
        self.assertTrue(motivo.startswith("cliente fechado x"))
        self.assertEqual(len(motivo), 300)
        self.assertEqual(self.avisar.call_args.args[3], motivo)
        self.assertIs(self.avisar.call_args.kwargs["avisar_embarcadores"], True)

    def test_enviada_outro_motorista(self):
        r = self._mudar(motorista="outro", agent_id=999, vehicle_id=8, motorista_nome="Maria")
        novo = self._rascunho()
        self.assertTrue(r["ok"])
        self.assertEqual((novo["agent_id"], novo["vehicle_id"], novo["motorista_nome"]), (999, 8, "Maria"))
        self.assertEqual(self.agente_no_envio, 999)          # reenviada ja com o motorista novo
        self.registrar_adiamento.assert_not_called()         # o antigo recebe "rota cancelada"
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada para Maria")

    def test_enviada_ofertar(self):
        r = self._mudar(motorista="ofertar", config={"google_maps": {"api_key": "CHAVE"}})
        novo = self._rascunho()
        self.assertIsNone(novo["agent_id"])
        self.assertIsNone(self.agente_no_envio)               # reenviada sem motorista
        self.ofertar.assert_called_once_with(self.conn_nucleo, 11, "hugo", "CHAVE")   # rota NOVA do nucleo
        self.assertEqual(r["oferta"], {"ok": True})
        self.registrar_adiamento.assert_not_called()
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada sem motorista e ofertada aos motoristas")

    def test_ofertar_sem_rota_no_nucleo(self):
        espelhos = {"rota nova ausente": {ROTA_VUUPT_ANTIGA: self.rotas_nucleo[ROTA_VUUPT_ANTIGA]},
                    "mais nova ainda e a antiga": None}
        for caso, rotas in espelhos.items():
            with self.subTest(caso):
                self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ?, data_alvo = '2026-12-22', "
                          "agent_id = ? WHERE id = ?", (ROTA_VUUPT_ANTIGA, AGENTE, self.rid))
                self.ofertar.reset_mock()
                if rotas is None:   # espelho da rota nova falhou: a mais nova do rascunho e a cancelada
                    self.rota_do_rascunho.side_effect = lambda conn, rid: self.rotas_nucleo[ROTA_VUUPT_ANTIGA]
                else:
                    self.rotas_nucleo = rotas
                r = self._mudar(motorista="ofertar")
                self.assertTrue(r["ok"])
                self.assertEqual(r["oferta"], {"ok": False,
                                               "erro": "oferta não aberta: clique Ofertar para motoristas no card"})
                self.ofertar.assert_not_called()
                self.assertEqual(self.avisar.call_args.kwargs["desfecho"],
                                 "reenviada sem motorista; oferta não aberta: clique Ofertar para motoristas no card")

    def test_ofertar_recusado_pelo_nucleo_devolve_o_erro(self):
        self.ofertar.return_value = {"ok": False, "erro": "Essa rota já foi ofertada."}
        r = self._mudar(motorista="ofertar")
        self.assertEqual(r["oferta"], {"ok": False, "erro": "Essa rota já foi ofertada."})
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada sem motorista; Essa rota já foi ofertada.")

    def test_recusas_nao_tocam_a_vuupt(self):
        casos = {
            "motivo vazio": (dict(motivo="   "), None),
            "outro sem motorista": (dict(motivo="x", motorista="outro"), None),
            "divulgacao desligada": (dict(motivo="x", motorista="ofertar"), "ofertas_off"),
            "mesmo dia": (dict(motivo="x", nova_data=HOJE), None),
            "dia passado": (dict(motivo="x", nova_data=date(2026, 12, 21)), None),
            "opcao invalida": (dict(motivo="x", motorista="qualquer"), None),
            "manter sem motorista": (dict(motivo="x"),
                                     "UPDATE rascunhos_rota SET agent_id = NULL, motorista_nome = NULL WHERE id = ?"),
            "lalamove": (dict(motivo="x"), "UPDATE rascunhos_rota SET lalamove_order_id = 'L1' WHERE id = ?"),
            "sem carro com a trava": (dict(motivo="x"), "trava"),
        }
        esperados = {
            "motivo vazio": "Informe o motivo da mudança de data.",
            "outro sem motorista": "Escolha o motorista.",
            "divulgacao desligada": ("Divulgação de rotas desligada (api_motorista.rota_sem_aceite.ativo). "
                                     "Ligue na tela Liberações."),
            "mesmo dia": "A rota já é de 22/12.",
            "dia passado": "O novo dia não pode ser anterior a hoje.",
            "manter sem motorista": "A rota não tem motorista para manter.",
            "lalamove": "Rota da Lalamove com corrida lançada: não dá pra editar por aqui.",
        }
        for caso, (kw, prep) in casos.items():
            with self.subTest(caso):
                self._sql("UPDATE rascunhos_rota SET agent_id = ?, vehicle_id = 9, motorista_nome = 'João', "
                          "lalamove_order_id = NULL WHERE id = ?", (AGENTE, self.rid))
                self.config_ofertas.return_value = {"ativo": prep != "ofertas_off"}
                self.trava.return_value = prep == "trava"
                if prep == "trava":
                    self._sql("UPDATE rascunhos_rota SET vehicle_id = NULL WHERE id = ?", (self.rid,))
                elif prep and prep.startswith("UPDATE"):
                    self._sql(prep, (self.rid,))
                r = self._mudar(**kw)
                self.assertFalse(r["ok"])
                self.assertTrue(r["erro"])
                if caso in esperados:
                    self.assertEqual(r["erro"], esperados[caso])
                antes = self._rascunho()
                self.assertEqual((antes["data_alvo"], antes["status"]), ("2026-12-22", "ENVIADO"))
                self.assertIsNone(antes["adiada_de"])
        self.cancelar.assert_not_called()
        self.confirmar.assert_not_called()
        self.avisar.assert_not_called()

    def test_trava_de_carro_olha_o_motorista_novo(self):
        self.trava.return_value = True
        self.placas.return_value = {8: "ABC1D23"}
        r = self._mudar(motorista="outro", agent_id=999, vehicle_id=None, motorista_nome="Maria")
        self.assertFalse(r["ok"])
        self.assertIn("Maria", r["erro"])
        self.cancelar.assert_not_called()
        r = self._mudar(motorista="outro", agent_id=999, vehicle_id=8, motorista_nome="Maria")
        self.assertTrue(r["ok"])

    def test_cancelamento_recusado_pela_vuupt_nao_muda_nada(self):
        erro = ("Rota #555 não pode ser cancelada por aqui (status atual na VUUPT: 'on_route') -- "
                "só rotas que ainda não iniciaram deslocamento.")
        self.cancelar.side_effect = None
        self.cancelar.return_value = {"rascunho_id": self.rid, "ok": False, "erro": erro}
        r = self._mudar()
        self.assertEqual(r, {"ok": False, "erro": erro})
        antes = self._rascunho()
        self.assertEqual((antes["data_alvo"], antes["status"], antes["vuupt_route_id"]),
                         ("2026-12-22", "ENVIADO", ROTA_VUUPT_ANTIGA))
        self.confirmar.assert_not_called()
        self.avisar.assert_not_called()
        self.registrar_adiamento.assert_not_called()

    def _usar_cancelar_real(self, **buscar):
        """O cancelar_rota_enviada de verdade, com a Vuupt (rotas_client) simulada."""
        import rotas_client
        self.cancelar.side_effect = self._cancelar_original
        for nome, kw in (("buscar_rota", buscar), ("cancelar_rota", {})):
            p = mock.patch.object(rotas_client, nome, **kw)
            setattr(self, f"vuupt_{nome}", p.start())
            self.addCleanup(p.stop)

    def test_rota_ja_cancelada_por_fora_segue(self):   # Review Focus 1
        self._usar_cancelar_real(return_value={"route": {"status": "canceled"}})
        r = self._mudar()
        self.vuupt_cancelar_rota.assert_not_called()
        novo = self._rascunho()
        self.assertTrue(r["ok"])
        self.assertEqual((novo["status"], novo["data_alvo"], novo["vuupt_route_id"]),
                         ("ENVIADO", "2026-12-23", ROTA_VUUPT_NOVA))
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada para João")

    def test_rota_apagada_na_vuupt_segue(self):   # Review Focus 1 (404)
        erro_404 = Exception("404")
        erro_404.response = mock.Mock(status_code=404)
        self._usar_cancelar_real(side_effect=erro_404)
        r = self._mudar()
        self.vuupt_cancelar_rota.assert_not_called()
        self.assertTrue(r["ok"])
        self.assertEqual(self._rascunho()["data_alvo"], "2026-12-23")

    def test_rota_nao_iniciada_cancela_de_verdade_antes_de_mudar(self):
        self._usar_cancelar_real(return_value={"status": "assigned"})
        r = self._mudar(config={"vuupt_api": {"token": "TOKEN"}})
        self.vuupt_cancelar_rota.assert_called_once_with("TOKEN", ROTA_VUUPT_ANTIGA, services_action="unassign")
        self.assertTrue(r["ok"])
        self.assertEqual(self._rascunho()["data_alvo"], "2026-12-23")

    def test_rota_iniciada_recusada_ao_vivo(self):
        self._usar_cancelar_real(return_value={"status": "on_route"})
        r = self._mudar()
        self.assertFalse(r["ok"])
        self.assertIn("on_route", r["erro"])
        self.vuupt_cancelar_rota.assert_not_called()
        self.assertEqual((self._rascunho()["data_alvo"], self._rascunho()["status"]), ("2026-12-22", "ENVIADO"))
        self.avisar.assert_not_called()

    def test_reenvio_falha_fica_pendente_no_novo_dia(self):   # Review Focus 2
        self.resultado_envio = {"ok": False, "erro": "Rascunho sem paradas."}
        r = self._mudar()
        novo = self._rascunho()
        self.assertTrue(r["ok"])
        self.assertEqual(r["reenvio"], {"ok": False, "erro": "Rascunho sem paradas."})
        self.assertEqual(novo["data_alvo"], "2026-12-23")
        self.assertNotEqual(novo["status"], "ENVIADO")
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"],
                         "REENVIO FALHOU: Rascunho sem paradas. (rota em Pendentes de envio de 23/12)")

    def test_excecao_depois_do_cancelamento_avisa_e_nao_reenvia(self):   # regras 14 e 16
        with mock.patch.object(rascunhos_rota, "trocar_motorista", side_effect=RuntimeError("banco travado")), \
                self.assertLogs("mudar_data_rota", "ERROR"):
            r = self._mudar(motorista="outro", agent_id=999, motorista_nome="Maria")
        self.assertTrue(r["ok"])
        self.confirmar.assert_not_called()                # nunca reenvia com o motorista errado
        self.avisar.assert_called_once()
        self.assertTrue(self.avisar.call_args.kwargs["desfecho"].startswith("REENVIO FALHOU: banco travado"))
        self.assertIn("Pendentes de envio de 23/12", self.avisar.call_args.kwargs["desfecho"])
        self.assertTrue(any("banco travado" in a for a in r["avisos"]))
        self.assertEqual(self._rascunho()["data_alvo"], "2026-12-23")

    def test_excecao_no_envio_ainda_avisa(self):
        self.confirmar.side_effect = RuntimeError("caiu")
        with self.assertLogs("mudar_data_rota", "ERROR"):
            r = self._mudar()
        self.assertTrue(r["ok"])
        self.assertFalse(r["reenvio"]["ok"])
        self.avisar.assert_called_once()
        self.assertTrue(self.avisar.call_args.kwargs["desfecho"].startswith("REENVIO FALHOU: caiu"))

    def test_data_que_nao_muda_depois_do_cancelamento_nao_avisa(self):   # regra 16: aviso so se a data mudou
        for motorista, kw in (("manter", {}), ("ofertar", {}), ("outro", dict(agent_id=999, motorista_nome="Maria"))):
            with self.subTest(motorista):
                with mock.patch.object(rascunhos_rota, "mudar_data", side_effect=ValueError("x")), \
                        self.assertLogs("mudar_data_rota", "ERROR"):
                    r = self._mudar(motorista=motorista, **kw)
                self.assertFalse(r["ok"])
                self.assertEqual(r["erro"], "A rota foi cancelada na Vuupt, mas a data não mudou: x. "
                                            "Ela está em Pendentes de envio de 22/12.")
                self.assertEqual((self._rascunho()["data_alvo"], self._rascunho()["status"]), ("2026-12-22", "RASCUNHO"))
                self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ? WHERE id = ?",
                          (ROTA_VUUPT_ANTIGA, self.rid))
        self.assertEqual(self.cancelar.call_count, 3)
        self.avisar.assert_not_called()
        self.registrar_adiamento.assert_not_called()
        self.confirmar.assert_not_called()
        self.ofertar.assert_not_called()

    def test_clique_duplo_ao_vivo_nao_gera_segundo_aviso(self):
        # o 2o pedido acha a rota ja cancelada e o mudar_data dele recusa: nada de aviso falso
        self.assertTrue(self._mudar()["ok"])
        self._sql("UPDATE rascunhos_rota SET data_alvo = '2026-12-22' WHERE id = ?", (self.rid,))   # leu antes
        with mock.patch.object(rascunhos_rota, "mudar_data", side_effect=ValueError("A rota já é de 23/12.")), \
                self.assertLogs("mudar_data_rota", "ERROR"):
            r = self._mudar()
        self.assertEqual(r, {"ok": False, "erro": "A rota foi cancelada na Vuupt, mas a data não mudou: "
                                                  "A rota já é de 23/12. Ela está em Pendentes de envio de 22/12."})
        self.avisar.assert_called_once()

    def test_registro_do_adiamento_falha_e_reenvia_mesmo_assim(self):
        self.registrar_adiamento.side_effect = RuntimeError("nucleo fora")
        with self.assertLogs("mudar_data_rota", "WARNING"):
            r = self._mudar()
        self.assertTrue(r["reenvio"]["ok"])
        self.assertTrue(any("nucleo fora" in a for a in r["avisos"]))
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada para João")

    def test_sairam_vem_no_resultado_e_no_aviso(self):
        self.resultado_envio = {"ok": True, "codigos_nao_prontos": ["PS-9"], "codigos_fechados": {"PS-8": "RETIRADA"},
                                "codigos_sem_servico": {"PS-7": "fora da área"}, "codigos_removidos": ["PS-6"]}
        r = self._mudar()
        esperado = {"PS-9": "não liberado na Stokki", "PS-8": "virou retirada no galpão",
                    "PS-7": "fora da área", "PS-6": "já estava em outra rota"}
        self.assertEqual(r["sairam"], esperado)
        self.assertEqual(self.avisar.call_args.kwargs["sairam"], esperado)

    def test_aviso_de_carro_do_envio_vai_no_reenvio(self):
        self.resultado_envio = {"ok": True, "aviso": "João está sem carro"}
        self.assertEqual(self._mudar()["reenvio"], {"ok": True, "aviso": "João está sem carro"})

    def test_segundo_clique_e_recusado(self):   # Review Focus 5
        self.assertTrue(self._mudar()["ok"])
        r = self._mudar()
        self.assertEqual(r, {"ok": False, "erro": "A rota já é de 23/12."})
        self.cancelar.assert_called_once()
        self.confirmar.assert_called_once()
        self.avisar.assert_called_once()


class TestMudarEnviadaRevisaoFinal(_BaseOrquestracao):
    """Correcoes da revisao final (A1 a A6 do final-fix-brief)."""

    FALHOU_MANTER = ("O reenvio falhou: João vai receber \"rota cancelada\" "
                     "(e \"nova rota\" quando ela for reenviada).")
    ESPELHO_FALHOU = ("A rota antiga pode continuar aparecendo no app do motorista por até 30 minutos "
                      "(o espelho imediato falhou).")

    def _oferta_escolhida(self, agente=AGENTE):
        self.ofertas_rota.criar_ou_atualizar_oferta(self.rid, HOJE, {}, [{"agent_id": agente}])
        self.ofertas_rota.aplicar_resposta_remota(self.rid, agente, "2026-12-22 08:00:00")

    # A1 -----------------------------------------------------------------------
    def test_a1_reenvio_falha_desfaz_o_adiamento(self):
        self.resultado_envio = {"ok": False, "erro": "Rascunho sem paradas."}
        r = self._mudar()
        self.registrar_adiamento.assert_called_once_with(self.conn_nucleo, 10, "2026-12-23")
        self.desfazer_adiamento.assert_called_once_with(self.conn_nucleo, 10)
        self.assertIn(self.FALHOU_MANTER, r["avisos"])

    def test_a1_excecao_no_reenvio_desfaz_o_adiamento(self):
        self.confirmar.side_effect = RuntimeError("caiu")
        with self.assertLogs("mudar_data_rota", "ERROR"):
            r = self._mudar()
        self.desfazer_adiamento.assert_called_once_with(self.conn_nucleo, 10)
        self.assertIn(self.FALHOU_MANTER, r["avisos"])

    def test_a1_reenvio_ok_nao_desfaz(self):
        r = self._mudar()
        self.desfazer_adiamento.assert_not_called()
        self.assertNotIn(self.FALHOU_MANTER, r["avisos"])

    def test_a1_outro_motorista_nao_desfaz_nem_avisa(self):
        self.resultado_envio = {"ok": False, "erro": "x"}
        r = self._mudar(motorista="outro", agent_id=999, vehicle_id=8, motorista_nome="Maria")
        self.desfazer_adiamento.assert_not_called()
        self.assertFalse(any(a.startswith("O reenvio falhou") for a in r["avisos"]))

    def test_a1_desfazer_que_falha_vira_aviso(self):
        self.resultado_envio = {"ok": False, "erro": "x"}
        self.desfazer_adiamento.side_effect = RuntimeError("nucleo fora")
        with self.assertLogs("mudar_data_rota", "WARNING"):
            r = self._mudar()
        self.assertTrue(any("nucleo fora" in a for a in r["avisos"]))
        self.assertIn(self.FALHOU_MANTER, r["avisos"])

    # A2 -----------------------------------------------------------------------
    def test_a2_espelha_a_rota_antiga_depois_do_reenvio_e_antes_do_aviso(self):
        ordem = []
        self.espelhar.side_effect = lambda token, rota: ordem.append(("espelho", rota)) or True
        self.confirmar.side_effect = lambda ids, config: ordem.append(("reenvio",)) or self._confirmar(ids, config)
        self.avisar.side_effect = lambda *a, **kw: ordem.append(("aviso",)) or {"grupo": True, "embarcadores": []}
        r = self._mudar(config={"vuupt_api": {"token": "TOKEN"}})
        self.espelhar.assert_called_once_with("TOKEN", ROTA_VUUPT_ANTIGA)
        self.assertEqual(ordem, [("reenvio",), ("espelho", ROTA_VUUPT_ANTIGA), ("aviso",)])
        self.assertNotIn(self.ESPELHO_FALHOU, r["avisos"])

    def test_a2_espelho_depois_do_desfazer_e_antes_da_oferta(self):
        ordem = []
        self.resultado_envio = {"ok": False, "erro": "x"}
        self.desfazer_adiamento.side_effect = lambda conn, rid: ordem.append("desfazer")
        self.espelhar.side_effect = lambda token, rota: ordem.append("espelho") or True
        self._mudar()
        self.assertEqual(ordem, ["desfazer", "espelho"])
        ordem.clear()
        self.resultado_envio = {"ok": True}
        self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ?, data_alvo = '2026-12-22' "
                  "WHERE id = ?", (ROTA_VUUPT_ANTIGA, self.rid))
        self.ofertar.side_effect = lambda *a: ordem.append("oferta") or {"ok": True}
        self._mudar(motorista="ofertar")
        self.assertEqual(ordem, ["espelho", "oferta"])

    def test_a2_espelho_em_todas_as_opcoes_e_mesmo_com_reenvio_falho(self):
        for motorista, kw in (("ofertar", {}), ("outro", dict(agent_id=999, motorista_nome="Maria"))):
            with self.subTest(motorista):
                self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ?, data_alvo = '2026-12-22', "
                          "agent_id = ? WHERE id = ?", (ROTA_VUUPT_ANTIGA, AGENTE, self.rid))
                self.espelhar.reset_mock()
                self._mudar(motorista=motorista, **kw)
                self.espelhar.assert_called_once_with("", ROTA_VUUPT_ANTIGA)
        self.resultado_envio = {"ok": False, "erro": "x"}
        self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ?, data_alvo = '2026-12-22', "
                  "agent_id = ? WHERE id = ?", (ROTA_VUUPT_ANTIGA, AGENTE, self.rid))
        self.espelhar.reset_mock()
        self._mudar()
        self.espelhar.assert_called_once_with("", ROTA_VUUPT_ANTIGA)

    def test_a2_espelho_falho_ou_com_excecao_vira_aviso_e_nao_recusa(self):
        for efeito in ({"return_value": False}, {"side_effect": RuntimeError("caiu")}):
            with self.subTest(efeito):
                self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ?, data_alvo = '2026-12-22' "
                          "WHERE id = ?", (ROTA_VUUPT_ANTIGA, self.rid))
                self.espelhar.reset_mock(return_value=True, side_effect=True)
                self.espelhar.configure_mock(**efeito)
                r = self._mudar()
                self.assertTrue(r["ok"])
                self.assertTrue(r["reenvio"]["ok"])
                self.assertIn(self.ESPELHO_FALHOU, r["avisos"])
                self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada para João")

    def test_a2_sem_rota_vuupt_no_retrato_nao_espelha(self):
        # o retrato vem do 1o buscar_rascunho: simula rota enviada sem id da Vuupt no retrato
        original = rascunhos_rota.buscar_rascunho
        chamadas = []

        def buscar(rid):
            chamadas.append(rid)
            r = original(rid)
            return dict(r, vuupt_route_id=None) if len(chamadas) == 1 else r
        with mock.patch.object(rascunhos_rota, "buscar_rascunho", side_effect=buscar):
            r = self._mudar()
        self.assertTrue(r["ok"])
        self.espelhar.assert_not_called()
        self.assertNotIn(self.ESPELHO_FALHOU, r["avisos"])

    # A3 -----------------------------------------------------------------------
    def test_a3_manter_sem_rota_antiga_no_nucleo_avisa(self):
        self.rota_do_rascunho.side_effect = lambda conn, rid: None
        r = self._mudar()
        self.registrar_adiamento.assert_not_called()
        self.assertIn("Não achei a rota antiga no núcleo: João pode receber \"rota cancelada\" "
                      "em vez de \"rota adiada\".", r["avisos"])

    def test_a3_rota_antiga_presente_nao_avisa(self):
        r = self._mudar()
        self.assertFalse(any(a.startswith("Não achei a rota antiga") for a in r["avisos"]))

    # A4 -----------------------------------------------------------------------
    def test_a4_excecao_na_troca_marca_erro_no_card(self):
        with mock.patch.object(rascunhos_rota, "trocar_motorista", side_effect=RuntimeError("banco travado")), \
                self.assertLogs("mudar_data_rota", "ERROR"):
            self._mudar(motorista="outro", agent_id=999, motorista_nome="Maria")
        novo = self._rascunho()
        self.assertEqual((novo["status"], novo["erro_envio"], novo["data_alvo"]),
                         ("ERRO_ENVIO", "banco travado", "2026-12-23"))

    def test_a4_excecao_no_reenvio_marca_erro_no_card(self):
        self.confirmar.side_effect = RuntimeError("caiu")
        with self.assertLogs("mudar_data_rota", "ERROR"):
            self._mudar()
        novo = self._rascunho()
        self.assertEqual((novo["status"], novo["erro_envio"]), ("ERRO_ENVIO", "caiu"))

    def test_a4_reenvio_que_ja_marcou_o_erro_nao_marca_de_novo(self):
        self.resultado_envio = {"ok": False, "erro": "Rascunho sem paradas."}
        with mock.patch.object(rascunhos_rota, "marcar_erro_envio", wraps=rascunhos_rota.marcar_erro_envio) as marcar:
            self._mudar()
        marcar.assert_called_once_with(self.rid, "Rascunho sem paradas.")   # so o do envio

    def test_a4_excecao_engolida_pelo_confirmar_marca_erro_no_card(self):
        # confirmar_envio_rascunhos devolve ok falso sem marcar quando o enviar_rascunho levanta
        self.confirmar.side_effect = lambda ids, config: [{"rascunho_id": ids[0], "ok": False, "erro": "timeout"}]
        r = self._mudar()
        novo = self._rascunho()
        self.assertEqual((novo["status"], novo["erro_envio"]), ("ERRO_ENVIO", "timeout"))
        self.assertEqual(r["reenvio"], {"ok": False, "erro": "timeout"})

    def test_a4_marcar_erro_que_falha_vira_aviso(self):
        self.confirmar.side_effect = RuntimeError("caiu")
        with mock.patch.object(rascunhos_rota, "marcar_erro_envio", side_effect=RuntimeError("disco cheio")), \
                self.assertLogs("mudar_data_rota", "ERROR"):
            r = self._mudar()
        self.assertTrue(r["ok"])
        self.assertTrue(any("disco cheio" in a for a in r["avisos"]))
        self.avisar.assert_called_once()

    # A5 -----------------------------------------------------------------------
    def test_a5_manter_leva_a_oferta_escolhida_para_o_novo_dia(self):
        self._oferta_escolhida()
        self._mudar(config={"confirmacao_rotas": {"url_base": "u"}})
        self.assertEqual(self.ofertas_rota.buscar_por_rascunho(self.rid)["data_alvo"], "2026-12-23")
        self.push.assert_called_once_with({"url_base": "u"})

    def test_a5_sem_oferta_escolhida_nao_faz_push(self):
        self._mudar()
        self.push.assert_not_called()

    def test_a5_outro_e_ofertar_nao_mexem_na_oferta(self):
        self._oferta_escolhida()
        for motorista, kw in (("outro", dict(agent_id=999, motorista_nome="Maria")), ("ofertar", {})):
            with self.subTest(motorista):
                self._sql("UPDATE rascunhos_rota SET status = 'ENVIADO', vuupt_route_id = ?, data_alvo = '2026-12-22', "
                          "agent_id = ? WHERE id = ?", (ROTA_VUUPT_ANTIGA, AGENTE, self.rid))
                self._mudar(motorista=motorista, **kw)
                self.assertEqual(self.ofertas_rota.buscar_por_rascunho(self.rid)["data_alvo"], "2026-12-22")
        self.push.assert_not_called()

    def test_a5_falha_na_oferta_vira_aviso_e_reenvia(self):
        with mock.patch.object(self.ofertas_rota, "mudar_data_oferta", side_effect=RuntimeError("travado")), \
                self.assertLogs("mudar_data_rota", "WARNING"):
            r = self._mudar()
        self.assertTrue(r["reenvio"]["ok"])
        self.assertTrue(any("travado" in a for a in r["avisos"]))

    # A6 -----------------------------------------------------------------------
    def test_a6_outro_com_o_mesmo_motorista_e_adiamento_com_o_carro_novo(self):
        self._oferta_escolhida()
        r = self._mudar(motorista="outro", agent_id=AGENTE, vehicle_id=8, motorista_nome="João")
        novo = self._rascunho()
        self.assertEqual((novo["agent_id"], novo["vehicle_id"]), (AGENTE, 8))
        self.registrar_adiamento.assert_called_once_with(self.conn_nucleo, 10, "2026-12-23")
        self.assertEqual(self.ofertas_rota.buscar_por_rascunho(self.rid)["data_alvo"], "2026-12-23")
        self.assertEqual(self.avisar.call_args.kwargs["desfecho"], "reenviada para João")
        self.assertTrue(r["reenvio"]["ok"])

    def test_a6_mesmo_motorista_com_reenvio_falho_desfaz(self):
        self.resultado_envio = {"ok": False, "erro": "x"}
        r = self._mudar(motorista="outro", agent_id=AGENTE, vehicle_id=8, motorista_nome="João")
        self.desfazer_adiamento.assert_called_once_with(self.conn_nucleo, 10)
        self.assertIn(self.FALHOU_MANTER, r["avisos"])


class TestPedidoSimultaneo(_BaseOrquestracao):
    """Guarda de clique duplo no servidor: um mudar por rascunho de cada vez."""

    def _primeiro_preso_no_cancelamento(self):
        import threading
        dentro, solta = threading.Event(), threading.Event()
        normal = self.cancelar.side_effect

        def preso(rid, token):
            dentro.set()
            solta.wait(10)
            return normal(rid, token)
        self.cancelar.side_effect = preso
        resultado = {}
        t = threading.Thread(target=lambda: resultado.update(self._mudar()))
        t.start()
        self.assertTrue(dentro.wait(10))
        return t, solta, resultado, normal

    def test_segundo_pedido_enquanto_o_primeiro_roda_e_recusado(self):
        t, solta, primeiro, normal = self._primeiro_preso_no_cancelamento()
        try:
            r = self._mudar()
        finally:
            solta.set()
            t.join(10)
        self.assertEqual(r, {"ok": False, "erro": "Esta rota já está mudando de data: aguarde terminar."})
        self.assertTrue(primeiro["ok"])
        self.assertEqual(self.cancelar.call_count, 1)
        self.avisar.assert_called_once()
        # o id foi liberado: a nova chamada e aceita (e recusada pelo dia, nao pela guarda)
        self.assertEqual(self._mudar(), {"ok": False, "erro": "A rota já é de 23/12."})

    def test_id_liberado_quando_o_primeiro_termina_em_excecao(self):
        self.cancelar.side_effect = RuntimeError("caiu")
        with self.assertRaises(RuntimeError):
            self._mudar()
        self.cancelar.side_effect = self._cancelar
        self.assertTrue(self._mudar()["ok"])

    def test_rascunhos_diferentes_nao_se_bloqueiam(self):
        rascunhos_rota.criar_lote_rascunhos(HOJE, [{"nome": "Litoral", "start_location_base_id": 1,
                                                    "start_at": "2026-12-22T09:00:00Z", "sublote": []}],
                                            lote_id=self._rascunho()["lote_id"])
        conn = rascunhos_rota._conectar()
        outro = conn.execute("SELECT id FROM rascunhos_rota WHERE nome = 'Litoral'").fetchone()[0]
        conn.close()
        t, solta, primeiro, _ = self._primeiro_preso_no_cancelamento()
        try:
            r = self.mdr.mudar(outro, AMANHA, usuario="hugo", config={}, hoje=HOJE)
        finally:
            solta.set()
            t.join(10)
        self.assertTrue(r["ok"], r)
        self.assertTrue(primeiro["ok"])


class TestMudarRascunho(_BaseOrquestracao):
    def setUp(self):
        super().setUp()
        self._sql("UPDATE rascunhos_rota SET status = 'RASCUNHO', vuupt_route_id = NULL WHERE id = ?", (self.rid,))

    def _oferta(self, escolhida):
        self.ofertas_rota.criar_ou_atualizar_oferta(self.rid, HOJE, {}, [{"agent_id": AGENTE}])
        if escolhida:
            self.ofertas_rota.aplicar_resposta_remota(self.rid, AGENTE, "2026-12-22 08:00:00")

    def test_rascunho_ofertado_perde_a_publicacao(self):
        self._oferta(escolhida=False)
        self._sql("UPDATE rascunhos_rota SET status = 'OFERTADA' WHERE id = ?", (self.rid,))
        r = self._mudar(config={"confirmacao_rotas": {"url_base": "u"}})
        novo = self._rascunho()
        self.assertEqual((r["ok"], r["tipo"]), (True, "rascunho"))
        self.assertEqual((novo["status"], novo["data_alvo"]), ("RASCUNHO", "2026-12-23"))
        self.assertEqual(self.ofertas_rota.buscar_por_rascunho(self.rid)["status"], "CANCELADA")
        self.assertIn("A publicação para motoristas foi retirada: publique de novo em 23/12.", r["avisos"])
        self.push.assert_called_once_with({"url_base": "u"})
        self.cancelar.assert_not_called()

    def test_rascunho_ofertado_em_dia_recusado_nao_perde_a_publicacao(self):
        self._oferta(escolhida=False)
        self._sql("UPDATE rascunhos_rota SET status = 'OFERTADA' WHERE id = ?", (self.rid,))
        r = self._mudar(nova_data=HOJE)
        self.assertEqual(r, {"ok": False, "erro": "A rota já é de 22/12."})
        self.assertEqual(self._rascunho()["status"], "OFERTADA")
        self.assertEqual(self.ofertas_rota.buscar_por_rascunho(self.rid)["status"], "ABERTA")
        self.push.assert_not_called()

    def test_rascunho_ofertado_ja_escolhido_recusa(self):
        self._oferta(escolhida=True)
        self._sql("UPDATE rascunhos_rota SET status = 'OFERTADA' WHERE id = ?", (self.rid,))
        r = self._mudar()
        self.assertEqual(r, {"ok": False, "erro": "Um motorista já escolheu essa rota -- aguarde a sincronização "
                                                  "aplicar a escolha."})
        novo = self._rascunho()
        self.assertEqual((novo["status"], novo["data_alvo"]), ("OFERTADA", "2026-12-22"))
        self.assertEqual(self.ofertas_rota.buscar_por_rascunho(self.rid)["data_alvo"], "2026-12-22")
        self.push.assert_not_called()

    def test_rascunho_escolhido_pelo_app_acompanha(self):
        self._oferta(escolhida=True)
        rascunhos_rota.aplicar_escolha_motorista(self.rid, AGENTE, 9, "João")
        r = self._mudar()
        self.assertEqual(self.ofertas_rota.buscar_por_rascunho(self.rid)["data_alvo"], "2026-12-23")
        self.assertEqual(self._rascunho()["agent_id"], AGENTE)
        self.assertIn("João escolheu esta rota pelo app para 22/12 (dia antigo): avise a mudança.", r["avisos"])
        self.push.assert_called_once()

    def test_rascunho_nao_gera_aviso(self):
        r = self._mudar(motivo="", motorista="qualquer")   # sem motivo e sem escolha de motorista: aceito
        novo = self._rascunho()
        self.assertEqual(r, {"ok": True, "tipo": "rascunho", "de": "2026-12-22", "para": "2026-12-23",
                             "nome": "Planejamento - 23/12/2026 - #1", "avisos": []})
        self.assertEqual((novo["status"], novo["adiada_de"]), ("RASCUNHO", "2026-12-22"))
        self.assertIsNone(novo["adiada_motivo"])
        self.avisar.assert_not_called()
        self.cancelar.assert_not_called()
        self.confirmar.assert_not_called()
        self.push.assert_not_called()

    def test_rascunho_erro_envio_tambem_muda(self):
        self._sql("UPDATE rascunhos_rota SET status = 'ERRO_ENVIO' WHERE id = ?", (self.rid,))
        self.assertTrue(self._mudar()["ok"])
        self.assertEqual(self._rascunho()["data_alvo"], "2026-12-23")

    def test_recusas_do_rascunho(self):
        self.assertEqual(self._mudar(nova_data=date(2026, 12, 21)),
                         {"ok": False, "erro": "O novo dia não pode ser anterior a hoje."})
        self._sql("UPDATE rascunhos_rota SET status = 'DESCARTADO' WHERE id = ?", (self.rid,))
        r = self._mudar()
        self.assertFalse(r["ok"])
        self.assertIn("status=DESCARTADO", r["erro"])
        self.assertEqual(self.mdr.mudar(999999, AMANHA, usuario="hugo", config={}, hoje=HOJE),
                         {"ok": False, "erro": "Rota não encontrada."})


class TestChecar(_BaseOrquestracao):
    def setUp(self):
        super().setUp()
        import planejamento_rotas
        p = mock.patch.object(planejamento_rotas, "checar_reagendamento_dia_fixo", return_value={
            "ok": True, "fora_do_dia": [{"service_id": 2, "codigo": "PS-2"}],
            "agendados": [{"service_id": 3, "codigo": "PS-3", "data": "2026-12-26"}]})
        self.checagem = p.start()
        self.addCleanup(p.stop)
        self._sql("UPDATE rascunhos_rota SET status = 'OFERTADA', vuupt_route_id = NULL WHERE id = ?", (self.rid,))

    def test_checar_devolve_os_avisos_da_janela(self):
        self.ofertas_rota.criar_ou_atualizar_oferta(self.rid, HOJE, {}, [{"agent_id": AGENTE}])
        self.ofertas_rota.aplicar_resposta_remota(self.rid, AGENTE, "2026-12-22 08:00:00")
        r = self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE)
        self.checagem.assert_called_once_with([1, 2, 3], "2026-12-23", com_agendados=True)
        self.assertEqual(r, {"ok": True, "status": "OFERTADA", "motorista_nome": "João",
                             "fora_do_dia": [{"service_id": 2, "codigo": "PS-2"}],
                             "agendados": [{"service_id": 3, "codigo": "PS-3", "data": "2026-12-26"}],
                             "escolhida_pelo_app": True, "publicada": True,
                             "carros_em_rodizio": [], "tem_centro_expandido": False})
        self.assertEqual(self._rascunho()["data_alvo"], "2026-12-22")   # so le

    def test_checar_rascunho_sem_oferta(self):
        self._sql("UPDATE rascunhos_rota SET status = 'RASCUNHO' WHERE id = ?", (self.rid,))
        r = self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE)
        self.assertEqual((r["escolhida_pelo_app"], r["publicada"]), (False, False))

    def test_checar_recusa_o_dia(self):
        self.assertEqual(self.mdr.checar(self.rid, "2026-12-22", hoje=HOJE), {"ok": False, "erro": "A rota já é de 22/12."})
        self.assertEqual(self.mdr.checar(self.rid, "2026-12-21", hoje=HOJE),
                         {"ok": False, "erro": "O novo dia não pode ser anterior a hoje."})
        self.assertEqual(self.mdr.checar(999999, "2026-12-23", hoje=HOJE), {"ok": False, "erro": "Rota não encontrada."})
        self.assertFalse(self.mdr.checar(self.rid, "23/12", hoje=HOJE)["ok"])
        self.checagem.assert_not_called()


class TestChecarRodizio(TestChecar):
    """Regra 24 (22/12): a checagem devolve os carros em rodizio no NOVO dia e se a rota tem
    parada no Centro Expandido. Falha em qualquer dos dois nao derruba a checagem."""
    # os da checagem ja rodam na classe mae
    test_checar_devolve_os_avisos_da_janela = test_checar_rascunho_sem_oferta = test_checar_recusa_o_dia = None

    CONFIG = {"vuupt_api": {"token": "T"}}

    def test_checar_devolve_carros_em_rodizio_do_novo_dia(self):
        self.seletor.return_value = [{"vehicle_id": 5, "placa": "RDZ5E55", "rodizio_no_dia": True},
                                     {"vehicle_id": 6, "placa": "LVR6F66", "rodizio_no_dia": False}]
        r = self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE, config=self.CONFIG)
        self.assertTrue(r["ok"])
        self.assertEqual(r["carros_em_rodizio"], [5])
        self.seletor.assert_called_once_with(self.CONFIG, AMANHA)   # o novo dia, nao o da rota (22/12)

    def test_checar_sem_lista_de_carros_nao_falha(self):
        self.seletor.side_effect = RuntimeError("Vuupt fora")
        with self.assertLogs(self.mdr.logger, "WARNING") as log:
            r = self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE, config=self.CONFIG)
        self.assertTrue(r["ok"])
        self.assertEqual(r["carros_em_rodizio"], [])
        self.assertIn("Vuupt fora", log.output[0])

    def test_checar_sem_config_nao_falha(self):
        for config in (None, {}):
            with self.assertLogs(self.mdr.logger, "WARNING"):
                r = self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE, config=config)
            self.assertTrue(r["ok"], config)
            self.assertEqual(r["carros_em_rodizio"], [], config)
        self.seletor.assert_not_called()   # sem config nao tenta a Vuupt

    def test_checar_tem_centro_expandido(self):
        self.assertFalse(self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE)["tem_centro_expandido"])  # sem coordenada
        self._sql("UPDATE rascunhos_parada SET latitude = -23.5503, longitude = -46.6339 "   # Praca da Se
                  "WHERE rascunho_id = ? AND service_id = 2", (self.rid,))
        self.assertTrue(self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE)["tem_centro_expandido"])
        import planejamento_rotas
        with mock.patch.object(planejamento_rotas, "_anotar_centro_expandido", side_effect=RuntimeError("sem poligono")):
            with self.assertLogs(self.mdr.logger, "WARNING"):
                r = self.mdr.checar(self.rid, "2026-12-23", hoje=HOJE)
        self.assertTrue(r["ok"])
        self.assertFalse(r["tem_centro_expandido"])
        self.assertEqual(self._rascunho()["data_alvo"], "2026-12-22")   # so le


if __name__ == "__main__":
    unittest.main()

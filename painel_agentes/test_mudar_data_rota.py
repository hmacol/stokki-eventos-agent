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


if __name__ == "__main__":
    unittest.main()

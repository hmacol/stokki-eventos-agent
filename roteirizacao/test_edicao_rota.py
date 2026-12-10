# -*- coding: utf-8 -*-
"""
Regra unica de edicao de rota enviada (le a rota AO VIVO da Vuupt).
Rodar (da raiz): py -3.11 -m unittest roteirizacao.test_edicao_rota -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import edicao_rota


def _servico(i, status="assigned", code=None):
    return {"id": i, "code": code or f"#PS-{i}", "status": status, "dimension_3": 1.5}


def _corpo(servicos, status="not_started", agent_id=10, vehicle_id=20, rid=7):
    return {"route": {"id": rid, "status": status, "agent_id": agent_id, "vehicle_id": vehicle_id,
                      "services": {"data": servicos}}}


class _Rotas:
    """Duble de rotas_client com a rota em memoria."""

    def __init__(self, corpo=None, erro_busca=None, erro_escrita=None):
        self.corpo = corpo
        self.erro_busca = erro_busca
        self.erro_escrita = erro_escrita
        self.deletes, self.cancelamentos, self.puts, self.adds = [], [], [], []
        self.ordens = []
        self.kwargs = []          # kwargs extras de cada chamada (interativo so quando pedido)
        self.resp_add = {"data": {"info": {"failed": []}}}

    def buscar_rota(self, token, route_id, include=None, **kw):
        self.kwargs.append(("buscar", kw))
        if self.erro_busca:
            raise self.erro_busca
        return self.corpo

    def remover_servico_da_rota(self, token, route_id, service_id, **kw):
        self.kwargs.append(("remover", kw))
        if self.erro_escrita:
            raise self.erro_escrita
        self.deletes.append((route_id, service_id))
        return {"success": True}

    def cancelar_rota(self, token, route_id, services_action="keep", **kw):
        self.kwargs.append(("cancelar", kw))
        if self.erro_escrita:
            raise self.erro_escrita
        self.cancelamentos.append((route_id, services_action))

    def atualizar_motorista_veiculo(self, token, route_id, agent_id, vehicle_id):
        self.puts.append((route_id, agent_id, vehicle_id))
        return {"id": route_id, "agent_id": agent_id, "vehicle_id": vehicle_id}

    def adicionar_atividades(self, token, route_id, service_ids, position="optimize"):
        self.adds.append((route_id, list(service_ids), position))
        return self.resp_add

    def atualizar_rota(self, token, route_id, service_ids):
        if self.erro_escrita:
            raise self.erro_escrita
        self.ordens.append((route_id, list(service_ids)))
        return {"id": route_id}


class TestEdicaoRota(unittest.TestCase):
    def _com(self, rotas):
        p = mock.patch.object(edicao_rota, "rotas_client", rotas)
        p.start()
        self.addCleanup(p.stop)
        # o espelho imediato do nucleo roda em outra linha de execucao: aqui so se confere a chamada
        e = mock.patch.object(edicao_rota, "_espelhar_no_nucleo")
        self.espelho = e.start()
        self.addCleanup(e.stop)
        return rotas

    def test_ler_rota_formato(self):
        r = self._com(_Rotas(_corpo([_servico(1)])))
        rota = edicao_rota.ler_rota("t", 7)
        self.assertEqual(rota, {"id": 7, "name": None, "status": "not_started", "agent_id": 10, "vehicle_id": 20,
                                "servicos": [{"id": 1, "code": "#PS-1", "status": "assigned",
                                              "dimension_3": 1.5}]})

    def test_ler_rota_404(self):
        resp = mock.Mock(status_code=404)
        self._com(_Rotas(erro_busca=requests.exceptions.HTTPError("404", response=resp)))
        with self.assertRaises(edicao_rota.ErroEdicao) as cm:
            edicao_rota.ler_rota("t", 7)
        self.assertEqual(str(cm.exception), "Rota #7 não existe mais na Vuupt.")

    def test_tira_pendente_usa_delete(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2)])))
        res = edicao_rota.tirar_pedido("t", 7, 1)
        self.assertTrue(res["ok"])
        self.assertFalse(res["rota_cancelada"])
        self.assertEqual(r.deletes, [(7, 1)])
        self.assertEqual(res["servico"]["id"], 1)

    def test_recusa_pelo_status_ao_vivo(self):
        r = self._com(_Rotas(_corpo([_servico(1, "on_route"), _servico(2)], status="started")))
        res = edicao_rota.tirar_pedido("t", 7, 1)
        self.assertFalse(res["ok"])
        self.assertIn("já começou", res["erro"])
        self.assertEqual(r.deletes, [])

    def test_recusa_entregue_e_insucesso(self):
        r = self._com(_Rotas(_corpo([_servico(1, "done"), _servico(2)], status="started")))
        res = edicao_rota.tirar_pedido("t", 7, 1)
        self.assertFalse(res["ok"])
        self.assertIn("concluído", res["erro"])
        self.assertEqual(r.deletes, [])

    def test_recusa_cancelado(self):
        r = self._com(_Rotas(_corpo([_servico(1, "canceled"), _servico(2)])))
        res = edicao_rota.tirar_pedido("t", 7, 1)
        self.assertFalse(res["ok"])
        self.assertEqual(r.deletes, [])

    def test_ultimo_pedido_sem_nada_comecado_cancela_rota(self):
        r = self._com(_Rotas(_corpo([_servico(1)])))
        res = edicao_rota.tirar_pedido("t", 7, 1)
        self.assertTrue(res["ok"])
        self.assertTrue(res["rota_cancelada"])
        self.assertEqual(r.cancelamentos, [(7, "unassign")])
        self.assertEqual(r.deletes, [])

    def test_ultimo_pendente_com_entregue_nao_cancela_rota(self):
        r = self._com(_Rotas(_corpo([_servico(1, "done"), _servico(2)], status="started")))
        res = edicao_rota.tirar_pedido("t", 7, 2)
        self.assertTrue(res["ok"])
        self.assertFalse(res["rota_cancelada"])
        self.assertTrue(res["rota_iniciada"])
        self.assertEqual(r.cancelamentos, [])
        self.assertEqual(r.deletes, [(7, 2)])

    def test_pedido_fora_da_rota(self):
        self._com(_Rotas(_corpo([_servico(1)])))
        res = edicao_rota.tirar_pedido("t", 7, 99)
        self.assertEqual(res, {"ok": False, "fora_da_rota": True, "erro": "Pedido 99 não está mais nessa rota."})

    def test_rota_encerrada_recusa(self):
        for st in ("finished", "canceled"):
            r = self._com(_Rotas(_corpo([_servico(1), _servico(2)], status=st)))
            res = edicao_rota.tirar_pedido("t", 7, 1)
            self.assertFalse(res["ok"], st)
            self.assertEqual(r.deletes, [])
            self.assertEqual(r.cancelamentos, [])

    def test_troca_motorista_recusada_em_rota_iniciada(self):
        r = self._com(_Rotas(_corpo([_servico(1, "on_route")], status="started", agent_id=10)))
        res = edicao_rota.trocar_motorista_veiculo("t", 7, 11, 30)
        self.assertEqual(res, {"ok": False, "erro": "Rota já começou: só o carro pode mudar."})
        self.assertEqual(r.puts, [])

    def test_troca_so_carro_em_rota_iniciada(self):
        r = self._com(_Rotas(_corpo([_servico(1, "on_route")], status="started", agent_id=10)))
        res = edicao_rota.trocar_motorista_veiculo("t", 7, 10, 30)
        self.assertTrue(res["ok"])
        self.assertEqual(r.puts, [(7, 10, 30)])

    def test_troca_motorista_em_rota_nao_iniciada(self):
        for st in ("assigned", "accepted"):
            r = self._com(_Rotas(_corpo([_servico(1, st)], agent_id=10)))
            res = edicao_rota.trocar_motorista_veiculo("t", 7, 11, 30)
            self.assertTrue(res["ok"], st)
            self.assertEqual(r.puts, [(7, 11, 30)])

    def test_troca_recusada_em_rota_encerrada(self):
        r = self._com(_Rotas(_corpo([_servico(1, "done")], status="finished")))
        res = edicao_rota.trocar_motorista_veiculo("t", 7, 10, 30)
        self.assertFalse(res["ok"])
        self.assertEqual(r.puts, [])

    def test_adicionar_devolve_falharam(self):
        r = self._com(_Rotas())
        r.resp_add = {"data": {"info": {"failed": [{"id": 9}]}}}
        res = edicao_rota.adicionar_pedidos("t", 7, [8, 9])
        self.assertEqual(res, {"ok": True, "falharam": [9]})
        self.assertEqual(r.adds, [(7, [8, 9], "end")])

    def test_adicionar_erro_vira_ok_false(self):
        r = self._com(_Rotas())
        r.adicionar_atividades = mock.Mock(side_effect=RuntimeError("boom"))
        res = edicao_rota.adicionar_pedidos("t", 7, [8])
        self.assertFalse(res["ok"])
        self.assertIn("boom", res["erro"])

    # ── 10/12: alteracao aceita pela Vuupt reflete no nucleo (app do motorista) na hora ──

    def test_alteracao_aceita_espelha_a_rota_no_nucleo(self):
        self._com(_Rotas(_corpo([_servico(1), _servico(2)])))
        edicao_rota.tirar_pedido("t", 7, 1)
        self.espelho.assert_called_once_with("t", 7)

        self._com(_Rotas(_corpo([_servico(1)], agent_id=10)))
        edicao_rota.trocar_motorista_veiculo("t", 7, 11, 30)
        self.espelho.assert_called_once_with("t", 7)

        self._com(_Rotas())
        edicao_rota.adicionar_pedidos("t", 7, [8])
        self.espelho.assert_called_once_with("t", 7)

    def test_ultimo_pedido_cancela_a_rota_e_espelha(self):
        self._com(_Rotas(_corpo([_servico(1)])))
        edicao_rota.tirar_pedido("t", 7, 1)
        self.espelho.assert_called_once_with("t", 7)

    def test_recusa_ou_falha_na_vuupt_nao_espelha(self):
        self._com(_Rotas(_corpo([_servico(1, "done"), _servico(2)], status="started")))
        edicao_rota.tirar_pedido("t", 7, 1)                       # recusado pelo status
        self.espelho.assert_not_called()

        self._com(_Rotas(_corpo([_servico(1), _servico(2)]), erro_escrita=RuntimeError("boom")))
        edicao_rota.tirar_pedido("t", 7, 1)                       # DELETE falhou
        self.espelho.assert_not_called()

        self._com(_Rotas(_corpo([_servico(1, "on_route")], status="started", agent_id=10)))
        edicao_rota.trocar_motorista_veiculo("t", 7, 11, 30)      # rota iniciada: motorista nao troca
        self.espelho.assert_not_called()

        r = self._com(_Rotas())
        r.adicionar_atividades = mock.Mock(side_effect=RuntimeError("boom"))
        edicao_rota.adicionar_pedidos("t", 7, [8])
        self.espelho.assert_not_called()

    def test_espelho_roda_fora_da_chamada_e_nunca_levanta(self):
        from nucleo import sincronizar_vuupt
        with mock.patch.object(sincronizar_vuupt, "espelhar_rota_agora", side_effect=RuntimeError("banco travado")) as f:
            edicao_rota._espelhar_no_nucleo("t", 7).join(timeout=10)
        f.assert_called_once_with("t", 7)

    # ── M1/M2 (revisao de seguranca 22/11): checklist de carregamento ─────────

    def test_padrao_nao_passa_interativo_ao_client(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2)])))
        edicao_rota.tirar_pedido("t", 7, 1)
        self.assertEqual(r.kwargs, [("buscar", {}), ("remover", {})])

    def test_interativo_chega_ao_client(self):
        r = self._com(_Rotas(_corpo([_servico(1)])))
        res = edicao_rota.tirar_pedido("t", 7, 1, interativo=True)
        self.assertTrue(res["rota_cancelada"])
        self.assertEqual(r.kwargs, [("buscar", {"interativo": True}), ("cancelar", {"interativo": True})])

    def test_interativo_429_na_leitura_vira_mensagem_curta(self):
        erro = requests.exceptions.HTTPError("429 Too Many Requests", response=mock.Mock(status_code=429))
        r = self._com(_Rotas(erro_busca=erro))
        res = edicao_rota.tirar_pedido("t", 7, 1, interativo=True)
        self.assertEqual(res, {"ok": False, "erro": edicao_rota.MSG_VUUPT_OCUPADA, "vuupt_indisponivel": True})
        self.assertEqual(r.deletes, [])

    def test_interativo_timeout_e_429_no_delete_viram_mensagem_curta(self):
        for erro, msg in ((requests.exceptions.ReadTimeout("lento"), edicao_rota.MSG_VUUPT_SEM_RESPOSTA),
                          (requests.exceptions.HTTPError("429", response=mock.Mock(status_code=429)),
                           edicao_rota.MSG_VUUPT_OCUPADA)):
            self._com(_Rotas(_corpo([_servico(1), _servico(2)]), erro_escrita=erro))
            self.assertEqual(edicao_rota.tirar_pedido("t", 7, 1, interativo=True),
                             {"ok": False, "erro": msg, "vuupt_indisponivel": True})

    def test_interativo_erro_comum_nao_marca_indisponivel(self):
        self._com(_Rotas(_corpo([_servico(1), _servico(2)]), erro_escrita=RuntimeError("boom")))
        self.assertEqual(edicao_rota.tirar_pedido("t", 7, 1, interativo=True), {"ok": False, "erro": "boom"})

    def test_tempo_esgotado_antes_da_escrita_nao_chama_delete(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2)])))
        res = edicao_rota.tirar_pedido("t", 7, 1, interativo=True, tempo_esgotado=lambda: True)
        self.assertEqual(res, {"ok": False, "erro": edicao_rota.MSG_TEMPO_ESGOTADO, "tempo_esgotado": True})
        self.assertEqual((r.deletes, r.cancelamentos), ([], []))
        self.assertEqual([k for k, _ in r.kwargs], ["buscar"])          # so a leitura

    def test_tempo_sobrando_segue(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2)])))
        self.assertTrue(edicao_rota.tirar_pedido("t", 7, 1, tempo_esgotado=lambda: False)["ok"])
        self.assertEqual(r.deletes, [(7, 1)])

    def test_padrao_429_mantem_mensagem_antiga(self):
        erro = requests.exceptions.HTTPError("429 Too Many Requests", response=mock.Mock(status_code=429))
        self._com(_Rotas(erro_busca=erro))
        res = edicao_rota.tirar_pedido("t", 7, 1)
        self.assertEqual(res["erro"], "Falha ao consultar a rota #7 na Vuupt: 429 Too Many Requests")

    def test_rota_de_outro_motorista_na_vuupt_nao_mexe_em_nada(self):
        for servicos in ([_servico(1), _servico(2)], [_servico(1)]):      # DELETE e cancel
            r = self._com(_Rotas(_corpo(servicos, agent_id=10)))
            res = edicao_rota.tirar_pedido("t", 7, 1, agent_id_esperado=99)
            self.assertEqual(res, {"ok": False, "rota_de_outro_motorista": True,
                                   "erro": "Esta rota não é mais sua. Fale com a logística."})
            self.assertEqual((r.deletes, r.cancelamentos), ([], []))

    def test_rota_sem_motorista_na_vuupt_conta_como_de_outro(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2)], agent_id=None)))
        res = edicao_rota.tirar_pedido("t", 7, 1, agent_id_esperado=10)
        self.assertTrue(res["rota_de_outro_motorista"])
        self.assertEqual(r.deletes, [])

    def test_mesmo_motorista_segue(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2)], agent_id=10)))
        self.assertTrue(edicao_rota.tirar_pedido("t", 7, 1, agent_id_esperado=10)["ok"])
        self.assertEqual(r.deletes, [(7, 1)])

    # --- mudar a ordem de rota enviada (09/12): conferir ao vivo, sem escrever ---

    def test_conferir_rota_nao_iniciada_manda_pra_vuupt(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2), _servico(3)])))
        self.assertEqual(edicao_rota.conferir_reordenacao("t", 7, [3, 1, 2], [1, 2, 3]),
                         {"ok": True, "mandar_vuupt": True})
        self.assertEqual(r.ordens, [])     # conferir nao escreve

    def test_conferir_rota_iniciada_aceita_os_pendentes_e_nao_manda_pra_vuupt(self):
        servicos = [_servico(1, "done"), _servico(2, "on_route"), _servico(3), _servico(4, "accepted")]
        self._com(_Rotas(_corpo(servicos, status="started")))
        self.assertEqual(edicao_rota.conferir_reordenacao("t", 7, [1, 2, 4, 3], [1, 2, 3, 4]),
                         {"ok": True, "mandar_vuupt": False})

    def test_conferir_recusa_mexer_em_iniciado_ou_finalizado(self):
        for status in ("on_route", "arrived", "done"):
            self._com(_Rotas(_corpo([_servico(1, status), _servico(2), _servico(3)], status="started")))
            res = edicao_rota.conferir_reordenacao("t", 7, [2, 1, 3], [1, 2, 3])
            self.assertFalse(res["ok"], status)
            self.assertIn("#PS-1 já foi iniciado ou finalizado", res["erro"])

    def test_conferir_respeita_comecado_no_app(self):
        # a Vuupt ainda mostra assigned, mas o app do motorista ja comecou o pedido 1
        self._com(_Rotas(_corpo([_servico(1), _servico(2), _servico(3)])))
        self.assertFalse(edicao_rota.conferir_reordenacao("t", 7, [2, 1, 3], [1, 2, 3], travados_extra={1})["ok"])
        # mexendo so nos pendentes passa, e a Vuupt fica de fora (a rota ja comecou no app)
        self.assertEqual(edicao_rota.conferir_reordenacao("t", 7, [1, 3, 2], [1, 2, 3], travados_extra={1}),
                         {"ok": True, "mandar_vuupt": False})

    def test_conferir_trava_pela_ordem_que_a_tela_mostrava(self):
        # card velho (o incremento reordenou so na Vuupt): vale a posicao que a tela mostrava
        self._com(_Rotas(_corpo([_servico(2), _servico(1, "done"), _servico(3)], status="started")))
        self.assertTrue(edicao_rota.conferir_reordenacao("t", 7, [1, 3, 2], [1, 2, 3])["ok"])

    def test_conferir_recusa_lista_diferente_da_rota_viva(self):
        self._com(_Rotas(_corpo([_servico(1), _servico(2), _servico(3)])))
        for nova, anterior in (([2, 1], [1, 2]), ([1, 2, 3, 4], [1, 2, 3, 4]), ([1, 1, 2], [1, 2, 3]),
                               ([3, 2, 1], [1, 2])):
            res = edicao_rota.conferir_reordenacao("t", 7, nova, anterior)
            self.assertTrue(res.get("rota_mudou"), (nova, anterior))
            self.assertIn("Recarregue a tela", res["erro"])

    def test_conferir_recusa_rota_encerrada(self):
        for status in ("finished", "canceled"):
            self._com(_Rotas(_corpo([_servico(1, "done"), _servico(2, "done")], status=status)))
            res = edicao_rota.conferir_reordenacao("t", 7, [1, 2], [1, 2])
            self.assertFalse(res["ok"])
            self.assertIn("já foi encerrada", res["erro"])

    def test_conferir_nao_manda_quando_a_vuupt_ja_esta_na_ordem(self):
        self._com(_Rotas(_corpo([_servico(2), _servico(1)])))
        self.assertEqual(edicao_rota.conferir_reordenacao("t", 7, [2, 1], [1, 2]),
                         {"ok": True, "mandar_vuupt": False})

    def test_mandar_ordem_faz_o_put_e_nunca_levanta(self):
        r = self._com(_Rotas(_corpo([_servico(1), _servico(2)])))
        self.assertEqual(edicao_rota.mandar_ordem("t", 7, [2, 1]), {"ok": True})
        self.assertEqual(r.ordens, [(7, [2, 1])])
        self._com(_Rotas(_corpo([_servico(1), _servico(2)]), erro_escrita=RuntimeError("409 orders.cannot_update")))
        self.assertEqual(edicao_rota.mandar_ordem("t", 7, [2, 1]), {"ok": False, "erro": "409 orders.cannot_update"})

    def test_rota_iniciada(self):
        self.assertFalse(edicao_rota.rota_iniciada({"status": "not_started", "servicos": [{"status": "assigned"}]}))
        self.assertTrue(edicao_rota.rota_iniciada({"status": "started", "servicos": []}))
        self.assertTrue(edicao_rota.rota_iniciada({"status": "finished", "servicos": []}))
        for st in ("on_route", "arrived", "done"):
            self.assertTrue(edicao_rota.rota_iniciada({"status": "x", "servicos": [{"status": st}]}), st)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
test_rota_enviada_edicao.py -- editar rota ja enviada pela tela Planejamento (Hugo, 10/11):
trocar motorista/carro, incluir pedido do pool e tirar pedido nao comecado (com motivo), mesmo
com a rota iniciada. Tirado de rota iniciada vira Retornando (fica no carro ate o galpao receber).
O "Cancelar pedido" em rota enviada usa a mesma regra (pedido nao comecado sai, mesmo com a rota
iniciada) e nao vira Retornando. Rota da Lalamove com corrida lancada nao aceita edicao.

Nenhum teste toca na Vuupt nem no dados.db real: o banco vai pra uma pasta temporaria e o
rotas_client e um duble com a rota "ao vivo" em memoria (edicao_rota roda de verdade por cima).

    py -3.11 -m unittest test_rota_enviada_edicao -v   (de dentro de painel_agentes/)
"""
import copy
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import rascunhos_rota  # noqa: E402
import expedicao  # noqa: E402
import planejamento_rotas  # noqa: E402
import pedidos_retornando  # noqa: E402
from nucleo import banco as nucleo_banco  # noqa: E402

ROTA_ID = 900
DATA_ROTA = "2026-11-12"  # dia da rota != hoje: a auditoria tem que levar o dia da rota
AGENTE, AGENTE_NOVO = 47084, 51111


def _parada(sid, codigo):
    return {"service_id": sid, "codigo": codigo, "titulo": "", "endereco": f"Rua {sid}, São Paulo - SP",
            "latitude": -23.5, "longitude": -46.6, "sender_id": 10, "remetente_nome": "X",
            "destinatario_nome": "", "nivel_dificuldade": 1, "volume_caixas": 2,
            "horario_atendimento_inicio": "00:00", "horario_atendimento_fim": "23:59",
            "janela_inicio": None, "janela_fim": None, "janela_fonte": None}


class _VuuptFalsa:
    """Rota ao vivo em memoria + registro das chamadas de escrita."""

    def __init__(self, status_rota="assigned", servicos=None, agent_id=AGENTE):
        self.rota = {"id": ROTA_ID, "status": status_rota, "agent_id": agent_id, "vehicle_id": 1,
                     "services": [dict(s) for s in (servicos or [])]}
        self.chamadas = []
        self.recusar_add = []
        self.servicos_vivos = {}  # GET /services/{id}; ausente = livre no pool
        self.failed_sem_id = False

    def buscar_servico_por_id(self, service_id):
        return self.servicos_vivos.get(service_id, {"id": service_id, "status": "not_assigned", "route_id": None})

    def buscar_rota(self, token, route_id, include=None):
        return {"route": copy.deepcopy(self.rota)}

    def remover_servico_da_rota(self, token, route_id, service_id):
        self.chamadas.append(("DELETE", service_id))
        self.rota["services"] = [s for s in self.rota["services"] if s["id"] != service_id]
        return {}

    def cancelar_rota(self, token, route_id, services_action="keep"):
        self.chamadas.append(("CANCELAR", services_action))
        self.rota["status"] = "canceled"
        return {}

    def atualizar_motorista_veiculo(self, token, route_id, agent_id, vehicle_id):
        self.chamadas.append(("PUT", agent_id, vehicle_id))
        self.rota.update(agent_id=agent_id, vehicle_id=vehicle_id)
        return {"id": route_id, "agent_id": agent_id, "vehicle_id": vehicle_id}

    def adicionar_atividades(self, token, route_id, service_ids, position="end"):
        self.chamadas.append(("POST", list(service_ids), position))
        falhas = [sid for sid in service_ids if sid in self.recusar_add]
        self.rota["services"] += [{"id": sid, "code": f"#PS-{sid}", "status": "assigned"}
                                  for sid in service_ids if sid not in falhas]
        if self.failed_sem_id:
            return {"data": {"info": {"failed": [{"message": "already in route"}]}}}
        return {"data": {"info": {"failed": [{"id": sid} for sid in falhas]}}}

    def escritas(self):
        return [c for c in self.chamadas if c[0] in ("DELETE", "CANCELAR", "PUT", "POST")]


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        self.vuupt = _VuuptFalsa()
        self.retrato = ({}, None)
        self.agendar = mock.Mock(return_value=True)
        self.descartar_doc = mock.Mock(return_value=0)
        self.rota_enviada = mock.Mock()
        self.marcar_alocado = mock.Mock()
        self.marcar_em_rota = mock.Mock()
        self.marcar_aberto = mock.Mock(return_value=1)
        self.push = mock.Mock()
        patches = [
            mock.patch.object(rascunhos_rota, "DB_PATH", self.db),
            mock.patch.object(expedicao, "_DB_PATH", self.db),
            mock.patch.object(rascunhos_rota, "_carregar_config", return_value={}),
            mock.patch.object(rascunhos_rota, "_recalcular_km_silencioso"),
            mock.patch("nucleo.push_motorista.avisar", self.push),
            mock.patch("rotas_client.buscar_rota", self.vuupt.buscar_rota),
            mock.patch("rotas_client.remover_servico_da_rota", self.vuupt.remover_servico_da_rota),
            mock.patch("rotas_client.cancelar_rota", self.vuupt.cancelar_rota),
            mock.patch("rotas_client.atualizar_motorista_veiculo", self.vuupt.atualizar_motorista_veiculo),
            mock.patch("rotas_client.adicionar_atividades", self.vuupt.adicionar_atividades),
            mock.patch("vuupt_client.VuuptClient", return_value=self.vuupt),
            mock.patch("rotas_client.atualizar_rota", side_effect=AssertionError("PUT com lista nao deve ser usado")),
            mock.patch("documentacao_rota.agendar", self.agendar),
            mock.patch("documentacao_rota.descartar", self.descartar_doc),
            mock.patch("fingerprint_rotas.marcar_alocado", self.marcar_alocado),
            mock.patch("nucleo.pedidos.marcar_em_rota_por_service_ids", self.marcar_em_rota),
            mock.patch("nucleo.pedidos.marcar_aberto_por_service_ids", self.marcar_aberto),
            mock.patch.object(rascunhos_rota.eventos_freshhub, "rota_enviada", self.rota_enviada),
            mock.patch.object(rascunhos_rota.prontidao_stokki, "carregar_retrato_stokki",
                              side_effect=lambda *a, **k: self.retrato),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _rota_viva(self, status_rota, servicos):
        self.vuupt.rota["status"] = status_rota
        self.vuupt.rota["services"] = [dict(s) for s in servicos]

    def _inserir_rascunho(self, paradas, status="ENVIADO", lalamove_order_id=None, agent_id=AGENTE):
        conn = rascunhos_rota._conectar()
        try:
            cur = conn.execute(
                "INSERT INTO rascunhos_rota (data_alvo, lote_id, nome, agent_id, vehicle_id, motorista_nome, "
                "start_location_base_id, end_location_base_id, start_at, status, vuupt_route_id, lalamove_order_id) "
                "VALUES (?, 'lote-teste', 'Planejamento - 12/11/2026 - #3', ?, 1, 'Vinicius', "
                "6950, 6950, '2026-11-12T09:00:00Z', ?, ?, ?)",
                (DATA_ROTA, agent_id, status, ROTA_ID if status == "ENVIADO" else None, lalamove_order_id))
            rid = cur.lastrowid
            for ordem, p in enumerate(paradas):
                rascunhos_rota._inserir_parada(conn, rid, ordem, p)
            conn.commit()
            return rid
        finally:
            conn.close()

    def _rascunho(self, rid):
        return rascunhos_rota.buscar_rascunho(rid)

    def _retornando(self):
        conn = pedidos_retornando.conectar(self.db)
        try:
            return pedidos_retornando.ativos(conn)
        finally:
            conn.close()

    def _exclusoes(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT data_alvo, rota_id, service_id, codigo_pedido, motivo, observacao, usuario "
                                "FROM expedicao_exclusoes").fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()


class TrocarMotoristaTestCase(_Base):
    def test_troca_motorista_enviada_chama_vuupt_e_grava(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, 77, "Caio", token="tk")
        self.assertEqual(self.vuupt.escritas(), [("PUT", AGENTE_NOVO, 77)])
        r = self._rascunho(rid)
        self.assertEqual((r["agent_id"], r["vehicle_id"], r["motorista_nome"]), (AGENTE_NOVO, 77, "Caio"))
        self.agendar.assert_called_once_with(ROTA_ID, DATA_ROTA, motivo="motorista/carro trocado")
        self.assertEqual(self.push.call_args_list, [mock.call(ROTA_ID, "motorista_saiu", agent_id=AGENTE),
                                                    mock.call(ROTA_ID, "motorista_entrou", agent_id=AGENTE_NOVO)])

    def test_troca_motorista_enviada_erro_nao_grava(self):
        # rota iniciada: motorista nao muda (so o carro)
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"},
                                    {"id": 102, "code": "#PS-2", "status": "assigned"}])
        with self.assertRaisesRegex(ValueError, "Rota já começou: só o carro pode mudar."):
            rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, 77, "Caio", token="tk")
        self.assertEqual(self.vuupt.escritas(), [])
        self.agendar.assert_not_called()
        r = self._rascunho(rid)
        self.assertEqual((r["agent_id"], r["vehicle_id"], r["motorista_nome"]), (AGENTE, 1, "Vinicius"))
        self.push.assert_not_called()

    def test_troca_so_carro_em_rota_iniciada_passa(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "on_route"}])
        rascunhos_rota.trocar_motorista(rid, AGENTE, 77, "Vinicius", token="tk")
        self.assertEqual(self.vuupt.escritas(), [("PUT", AGENTE, 77)])
        self.assertEqual(self._rascunho(rid)["vehicle_id"], 77)
        self.push.assert_not_called()           # so o carro mudou: motorista nao e avisado

    def test_troca_para_motorista_sem_carro_trava_ligada_recusa(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        placas = {5: ".Seco", 77: "ABC1D23"}
        texto = "Motorista Caio sem carro cadastrado: escolha o carro no card ou cadastre o veículo dele."
        for vehicle_id in (5, None):  # placa generica ou sem carro
            with self.assertRaises(ValueError) as ctx:
                rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, vehicle_id, "Caio", token="tk",
                                                placas=placas, trava_sem_carro=True)
            self.assertEqual(str(ctx.exception), texto)
        self.assertEqual(self.vuupt.escritas(), [])
        self.assertEqual(self._rascunho(rid)["agent_id"], AGENTE)
        # "sem motorista" e agente virtual passam mesmo com a trava
        rascunhos_rota.trocar_motorista(rid, None, None, None, token="tk", placas=placas, trava_sem_carro=True)
        rascunhos_rota.trocar_motorista(rid, 50258, None, "LALAMOVE", token="tk", placas=placas,
                                        trava_sem_carro=True)
        self.assertEqual(self.vuupt.escritas(), [("PUT", None, None), ("PUT", 50258, None)])

    def test_troca_para_motorista_sem_carro_trava_desligada_avisa(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        resultado = rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, 5, "Caio", token="tk",
                                                    placas={5: ".Seco"}, trava_sem_carro=False)
        self.assertIn("Motorista Caio sem carro cadastrado", resultado["aviso"])
        self.assertEqual(self.vuupt.escritas(), [("PUT", AGENTE_NOVO, 5)])
        self.assertEqual(self._rascunho(rid)["agent_id"], AGENTE_NOVO)
        # com carro de verdade nao ha aviso
        self.assertEqual(rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, 77, "Caio", token="tk",
                                                         placas={77: "ABC1D23"}), {})

    def test_falha_local_depois_da_vuupt_loga_erro(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        with mock.patch.object(rascunhos_rota, "_tocar", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs(rascunhos_rota.logger, level="ERROR") as logs, \
                self.assertRaises(sqlite3.OperationalError):
            rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, 77, "Caio", token="tk")
        self.assertIn(f"rascunho {rid}", logs.output[0])
        self.assertIn(str(AGENTE_NOVO), logs.output[0])

    def test_troca_em_rascunho_nao_chama_vuupt(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")], status="RASCUNHO")
        rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, 77, "Caio")
        self.assertEqual(self.vuupt.escritas(), [])
        self.assertEqual(self._rascunho(rid)["agent_id"], AGENTE_NOVO)


class AdicionarTestCase(_Base):
    def test_adicionar_em_enviada_grava_parada_e_agenda_romaneio(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"}])
        nova = _parada(105, "#PS-5")
        resultado = rascunhos_rota.adicionar_em_rota_enviada(rid, nova, "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertEqual(self.vuupt.escritas(), [("POST", [105], "end")])
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101, 105])
        self.marcar_alocado.assert_called_once_with(105, ROTA_ID)
        self.marcar_em_rota.assert_called_once_with([105], ROTA_ID)
        self.agendar.assert_called_once_with(ROTA_ID, DATA_ROTA, motivo="pedido incluido na rota")
        self.push.assert_called_once_with(ROTA_ID, "pedido_entrou", agent_id=None)
        self.rota_enviada.assert_called_once()
        paradas_evento = self.rota_enviada.call_args.args[1]
        self.assertEqual([p["service_id"] for p in paradas_evento], [105])
        self.assertEqual(self.rota_enviada.call_args.kwargs["vuupt_route_id"], ROTA_ID)
        self.assertEqual(self.rota_enviada.call_args.kwargs["rascunho_id"], rid)

    def test_adicionar_recusa_em_espera_stokki(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        self.retrato = ({"PS-5": "On hold"}, "10/11 10:00")
        with self.assertRaisesRegex(ValueError, "Em espera"):
            rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [])
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])

    def test_adicionar_em_separacao_stokki_passa(self):
        # Hugo, 09/11: so "Em espera" barra; separacao/conferencia vao pra rota
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        self.retrato = ({"PS-5": "Separating"}, "10/11 10:00")
        rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [("POST", [105], "end")])

    def test_adicionar_recusa_retornando(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        conn = pedidos_retornando.conectar(self.db)
        try:
            pedidos_retornando.marcar(conn, service_id=105, codigo="#PS-5", vuupt_route_id=555, agent_id=1,
                                      motorista_nome="Joao", motivo="Outros", observacao="", usuario="x")
        finally:
            conn.close()
        with self.assertRaisesRegex(ValueError, "Pedido retornando ao galpão"):
            rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [])

    def test_adicionar_recusa_rota_encerrada(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("finished", [{"id": 101, "code": "#PS-1", "status": "done"}])
        with self.assertRaisesRegex(ValueError, f"Rota #{ROTA_ID} já foi encerrada — não dá pra incluir pedido."):
            rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [])

    def test_adicionar_recusado_pela_vuupt_nao_grava(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        self.vuupt.recusar_add = [105]
        with self.assertRaises(ValueError):
            rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])
        self.agendar.assert_not_called()

    def test_adicionar_recusa_pedido_que_ja_esta_em_outra_rota(self):
        # revisao final: confere o servico AO VIVO antes do POST (nao depende do info.failed)
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        for vivo in ({"id": 105, "status": "assigned", "route_id": 777},
                     {"id": 105, "status": "not_assigned", "route_id": 777},
                     {"id": 105, "status": "canceled", "route_id": None}):
            self.vuupt.servicos_vivos[105] = vivo
            with self.assertRaisesRegex(ValueError, "não está livre na Vuupt"):
                rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.vuupt.servicos_vivos[105] = None  # GET falhou
        with self.assertRaisesRegex(ValueError, "Não deu pra conferir"):
            rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [])
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])

    def test_adicionar_failed_sem_id_conta_como_recusa(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        self.vuupt.failed_sem_id = True
        with self.assertRaisesRegex(ValueError, "A Vuupt recusou"):
            rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])

    def test_adicionar_efeitos_locais_que_falham_nao_derrubam(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        self.marcar_alocado.side_effect = sqlite3.OperationalError("locked")
        self.agendar.side_effect = RuntimeError("fila cheia")
        resultado = rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101, 105])


class RemoverTestCase(_Base):
    def test_remover_em_rota_iniciada_marca_retornando(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"},
                                    {"id": 102, "code": "#PS-2", "status": "assigned"}])
        resultado = rascunhos_rota.remover_de_rota_enviada(rid, 102, "Não coube", "sem espaco", "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertTrue(resultado["retornando"])
        self.assertFalse(resultado["rota_cancelada"])
        self.assertEqual(self.vuupt.escritas(), [("DELETE", 102)])
        self.push.assert_called_once_with(ROTA_ID, "pedido_saiu", agent_id=None)
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])
        ativos = self._retornando()
        self.assertEqual(list(ativos), [102])
        self.assertEqual((ativos[102]["vuupt_route_id"], ativos[102]["agent_id"], ativos[102]["motorista_nome"],
                          ativos[102]["motivo"], ativos[102]["usuario"]),
                         (ROTA_ID, AGENTE, "Vinicius", "Não coube", "hugo"))
        self.assertEqual(self._exclusoes(), [(DATA_ROTA, ROTA_ID, 102, "#PS-2", "Não coube", "sem espaco", "hugo")])
        self.agendar.assert_called_once()
        self.marcar_aberto.assert_not_called()  # Retornando nao volta ao pool
        self.assertEqual(self._rascunho(rid)["status"], "ENVIADO")

    def test_remover_em_rota_nao_iniciada_nao_marca_retornando(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "accepted"},
                                     {"id": 102, "code": "#PS-2", "status": "assigned"}])
        resultado = rascunhos_rota.remover_de_rota_enviada(rid, 102, "Outros", "", "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertFalse(resultado["retornando"])
        self.assertEqual(self.vuupt.escritas(), [("DELETE", 102)])
        self.assertEqual(self._retornando(), {})
        self.assertEqual([e[:3] for e in self._exclusoes()], [(DATA_ROTA, ROTA_ID, 102)])
        self.assertEqual(resultado["parada_removida"]["service_id"], 102)
        self.marcar_aberto.assert_called_once_with([102])

    def test_remover_ultimo_pedido_de_rota_nao_iniciada_cancela_e_volta_rascunho(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"}])
        resultado = rascunhos_rota.remover_de_rota_enviada(rid, 101, "Outros", "", "tk", "hugo")
        self.assertTrue(resultado["rota_cancelada"])
        self.assertEqual(self.vuupt.escritas(), [("CANCELAR", "unassign")])
        self.push.assert_called_once_with(ROTA_ID, "rota_cancelada", agent_id=None)
        r = self._rascunho(rid)
        self.assertEqual((r["status"], r["vuupt_route_id"], r["paradas"]), ("RASCUNHO", None, []))
        self.descartar_doc.assert_called_once()
        self.agendar.assert_not_called()
        self.marcar_aberto.assert_called_once_with([101])

    def test_remover_quando_ja_saiu_da_rota_atualiza_card(self):
        # card velho: a Torre ja tirou o 102 da rota na Vuupt
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"}])
        resultado = rascunhos_rota.remover_de_rota_enviada(rid, 102, "Outros", "", "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertTrue(resultado["ja_fora_da_rota"])
        self.assertEqual(resultado["mensagem"], "O pedido já tinha saído dessa rota na Vuupt — card atualizado.")
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])
        self.assertEqual(self.vuupt.escritas(), [])
        self.assertEqual(self._retornando(), {})
        self.assertEqual(self._rascunho(rid)["status"], "ENVIADO")

    def test_falha_na_auditoria_nao_impede_retornando(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"},
                                    {"id": 102, "code": "#PS-2", "status": "assigned"}])
        with mock.patch.object(expedicao, "registrar_exclusao", side_effect=sqlite3.OperationalError("locked")):
            resultado = rascunhos_rota.remover_de_rota_enviada(rid, 102, "Outros", "", "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertEqual(list(self._retornando()), [102])
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])

    def test_remover_sem_motivo_valido_recusa(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"},
                                     {"id": 102, "code": "#PS-2", "status": "assigned"}])
        for motivo in (None, "", "qualquer"):
            with self.assertRaisesRegex(ValueError, "Motivo"):
                rascunhos_rota.remover_de_rota_enviada(rid, 102, motivo, "", "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [])
        self.assertEqual(len(self._rascunho(rid)["paradas"]), 2)
        self.assertEqual(self._exclusoes(), [])

    def test_remover_pedido_comecado_recusa_pelo_status_ao_vivo(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "assigned"},
                                    {"id": 102, "code": "#PS-2", "status": "on_route"}])
        with self.assertRaisesRegex(ValueError, "já começou"):
            rascunhos_rota.remover_de_rota_enviada(rid, 102, "Outros", "", "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [])
        self.assertEqual(self._retornando(), {})
        self.assertEqual(self._exclusoes(), [])


class LalamoveTestCase(_Base):
    def test_lalamove_com_corrida_recusa_edicao(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")], lalamove_order_id="LL-1")
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"},
                                     {"id": 102, "code": "#PS-2", "status": "assigned"}])
        with self.assertRaisesRegex(ValueError, "Lalamove"):
            rascunhos_rota.trocar_motorista(rid, AGENTE_NOVO, 77, "Caio", token="tk")
        with self.assertRaisesRegex(ValueError, "Lalamove"):
            rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(105, "#PS-5"), "tk", "hugo")
        with self.assertRaisesRegex(ValueError, "Lalamove"):
            rascunhos_rota.remover_de_rota_enviada(rid, 102, "Outros", "", "tk", "hugo")
        self.assertEqual(self.vuupt.escritas(), [])
        r = self._rascunho(rid)
        self.assertEqual((r["agent_id"], len(r["paradas"])), (AGENTE, 2))


class CancelarPedidoTestCase(_Base):
    def setUp(self):
        super().setUp()
        self.vuupt_client = mock.Mock()
        for p in (mock.patch.object(planejamento_rotas, "_carregar_config", return_value={}),
                  mock.patch.object(planejamento_rotas, "VuuptClient", return_value=self.vuupt_client),
                  mock.patch.object(planejamento_rotas, "_ressincronizar")):
            p.start()
            self.addCleanup(p.stop)

    def test_cancelar_pedido_em_rota_iniciada_usa_regra_nova(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2"), _parada(103, "#PS-3")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"},
                                    {"id": 102, "code": "#PS-2", "status": "assigned"},
                                    {"id": 103, "code": "#PS-3", "status": "on_route"}])
        # pendente sai (DELETE antes do cancelamento) e nao vira Retornando
        resultado = planejamento_rotas.cancelar_pedido(102, rid)
        self.assertTrue(resultado["ok"], resultado)
        self.assertEqual(self.vuupt.escritas(), [("DELETE", 102)])
        self.vuupt_client.cancelar_servico_oficial.assert_called_once_with(102)
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101, 103])
        self.assertEqual(self._retornando(), {})
        # on_route recusa e nao cancela
        resultado = planejamento_rotas.cancelar_pedido(103, rid)
        self.assertFalse(resultado["ok"])
        self.assertIn("já começou", resultado["erro"])
        self.assertEqual(self.vuupt.escritas(), [("DELETE", 102)])
        self.vuupt_client.cancelar_servico_oficial.assert_called_once_with(102)
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101, 103])

    def test_cancelamento_que_falha_em_rota_iniciada_vira_retornando(self):
        # revisao final: o DELETE tirou o pedido da rota rodando, mas o PUT /cancel falhou --
        # o pedido segue vivo e no carro: vira Retornando e a resposta avisa
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"},
                                    {"id": 102, "code": "#PS-2", "status": "assigned"}])
        self.vuupt_client.cancelar_servico_oficial.side_effect = planejamento_rotas.VuuptAPIError("500 da Vuupt")
        resultado = planejamento_rotas.cancelar_pedido(102, rid, usuario="hugo")
        self.assertFalse(resultado["ok"])
        self.assertIn("500 da Vuupt", resultado["erro"])
        self.assertIn("Retornando", resultado["aviso"])
        ativo = self._retornando()[102]
        self.assertEqual((ativo["vuupt_route_id"], ativo["codigo"], ativo["usuario"]), (ROTA_ID, "#PS-2", "hugo"))

    def test_cancelamento_que_falha_em_rota_nao_iniciada_nao_vira_retornando(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("assigned", [{"id": 101, "code": "#PS-1", "status": "assigned"},
                                     {"id": 102, "code": "#PS-2", "status": "assigned"}])
        self.vuupt_client.cancelar_servico_oficial.side_effect = planejamento_rotas.VuuptAPIError("500 da Vuupt")
        resultado = planejamento_rotas.cancelar_pedido(102, rid)
        self.assertEqual(resultado, {"ok": False, "erro": "500 da Vuupt"})
        self.assertEqual(self._retornando(), {})

    def test_cancelar_quando_ja_saiu_da_rota_segue_cancelando(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")])
        self._rota_viva("started", [{"id": 101, "code": "#PS-1", "status": "done"}])
        resultado = planejamento_rotas.cancelar_pedido(102, rid)
        self.assertTrue(resultado["ok"], resultado)
        self.assertEqual(self.vuupt.escritas(), [])
        self.vuupt_client.cancelar_servico_oficial.assert_called_once_with(102)
        self.assertEqual([p["service_id"] for p in self._rascunho(rid)["paradas"]], [101])
        self.assertEqual(self._retornando(), {})


class ConfirmarEnvioTravaCarroTestCase(_Base):
    """planejamento.trava_sem_carro: ligada barra o rascunho sem carro; desligada (padrao) envia
    e devolve aviso. Os outros rascunhos seguem nos dois casos."""

    def setUp(self):
        super().setUp()
        self.sem_carro = self._inserir_rascunho([_parada(101, "#PS-1")], status="RASCUNHO")
        self.com_carro = self._inserir_rascunho([_parada(102, "#PS-2")], status="RASCUNHO")
        conn = rascunhos_rota._conectar()
        conn.execute("UPDATE rascunhos_rota SET vehicle_id = 5 WHERE id = ?", (self.sem_carro,))
        conn.execute("UPDATE rascunhos_rota SET vehicle_id = 6 WHERE id = ?", (self.com_carro,))
        conn.commit()
        conn.close()
        self.enviar = mock.Mock(side_effect=lambda rid, token: {"ok": True, "rascunho_id": rid})
        for p in (mock.patch.object(planejamento_rotas, "placas_veiculos_vuupt",
                                    return_value={5: ".Seco", 6: "ABC1D23"}),
                  mock.patch.object(rascunhos_rota, "enviar_rascunho", self.enviar)):
            p.start()
            self.addCleanup(p.stop)

    def test_trava_desligada_envia_e_avisa(self):
        for config in ({}, {"planejamento": {"trava_sem_carro": False}}):
            self.enviar.reset_mock()
            res = planejamento_rotas.confirmar_envio_rascunhos([self.sem_carro, self.com_carro], config)
            self.assertEqual([r["ok"] for r in res], [True, True])
            self.assertIn("Motorista Vinicius sem carro cadastrado", res[0]["aviso"])
            self.assertNotIn("aviso", res[1])
            self.assertEqual(self.enviar.call_count, 2)

    def test_trava_ligada_barra_so_o_sem_carro(self):
        res = planejamento_rotas.confirmar_envio_rascunhos(
            [self.sem_carro, self.com_carro], {"planejamento": {"trava_sem_carro": True}})
        self.assertEqual([r["ok"] for r in res], [False, True])
        self.assertEqual(res[0]["erro"], "Motorista Vinicius sem carro cadastrado: escolha o carro no card "
                                         "ou cadastre o veículo dele.")
        self.enviar.assert_called_once_with(self.com_carro, "")

    def test_excecao_num_rascunho_nao_para_os_outros(self):
        """Revisao final I2: "enviar todas" segue depois de uma excecao e diz qual falhou."""
        def enviar(rid, token):
            if rid == self.sem_carro:
                raise RuntimeError("Vuupt fora do ar")
            return {"ok": True, "rascunho_id": rid}
        self.enviar.side_effect = enviar
        with self.assertLogs(planejamento_rotas.logger, "ERROR"):
            res = planejamento_rotas.confirmar_envio_rascunhos([self.sem_carro, self.com_carro], {})
        self.assertEqual((res[0]["rascunho_id"], res[0]["ok"], res[0]["erro"]), (self.sem_carro, False, "Vuupt fora do ar"))
        self.assertEqual(res[1], {"ok": True, "rascunho_id": self.com_carro})
        self.assertEqual(self.enviar.call_count, 2)


class RascunhoPorRotaTestCase(_Base):
    def test_rascunho_por_vuupt_route_id_so_enviado(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        self.assertEqual(rascunhos_rota.rascunho_por_vuupt_route_id(ROTA_ID)["id"], rid)
        self.assertIsNone(rascunhos_rota.rascunho_por_vuupt_route_id(12345))
        conn = rascunhos_rota._conectar()
        try:
            conn.execute("UPDATE rascunhos_rota SET status = 'DESCARTADO' WHERE id = ?", (rid,))
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(rascunhos_rota.rascunho_por_vuupt_route_id(ROTA_ID))


class StatusVuuptCardTestCase(_Base):
    def _espelho(self, status_rota, paradas):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("CREATE TABLE nucleo_rotas (id INTEGER PRIMARY KEY, vuupt_route_id INTEGER, "
                         "status_provedor TEXT)")
            conn.execute("CREATE TABLE nucleo_paradas (id INTEGER PRIMARY KEY, rota_id INTEGER, "
                         "service_id INTEGER, status_provedor TEXT, situacao TEXT NOT NULL DEFAULT 'PENDENTE')")
            conn.execute("INSERT INTO nucleo_rotas (id, vuupt_route_id, status_provedor) VALUES (1, ?, ?)",
                         (ROTA_ID, status_rota))
            for sid, st in paradas:
                conn.execute("INSERT INTO nucleo_paradas (rota_id, service_id, status_provedor) VALUES (1, ?, ?)",
                             (sid, st))
            conn.commit()
        finally:
            conn.close()

    def test_card_enviado_ganha_status_vuupt_e_rota_iniciada(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2"), _parada(103, "#PS-3")])
        self._espelho("assigned", [(101, "done"), (102, "assigned")])
        r = self._rascunho(rid)
        planejamento_rotas._anotar_rota_enviada(r)
        self.assertEqual([p["status_vuupt"] for p in r["paradas"]], ["done", "assigned", None])
        self.assertTrue(r["rota_iniciada"])

    def test_card_enviado_sem_espelho_nao_quebra(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        r = self._rascunho(rid)
        planejamento_rotas._anotar_rota_enviada(r)
        self.assertEqual(r["paradas"][0]["status_vuupt"], None)
        self.assertFalse(r["rota_iniciada"])

    def test_card_marca_parada_comecada_no_app(self):
        # app proprio na frente da Vuupt: o espelho ainda diz assigned, o nucleo ja diz ENTREGUE
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2"), _parada(103, "#PS-3")])
        self._espelho("assigned", [(101, "assigned"), (102, "assigned")])
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE' WHERE service_id = 101")
            conn.commit()
        finally:
            conn.close()
        r = self._rascunho(rid)
        planejamento_rotas._anotar_rota_enviada(r)
        self.assertEqual([p["comecada_app"] for p in r["paradas"]], [True, False, False])


class ReordenarEnviadaTestCase(_Base):
    """Mudar a ordem das paradas de rota ja enviada (Hugo, 09/12): parada iniciada ou
    finalizada pelo motorista (Vuupt ao vivo ou app proprio) nao muda de posicao. A ordem
    que vale e a do nucleo (app do motorista); a Vuupt so acompanha em rota nao iniciada."""

    def setUp(self):
        super().setUp()
        self.ordens = []
        p = mock.patch("rotas_client.atualizar_rota", self._put_ordem)
        p.start()
        self.addCleanup(p.stop)

    def _put_ordem(self, token, route_id, service_ids):
        self.ordens.append(list(service_ids))
        return {"id": route_id}

    def _tres(self, status_rota="assigned", status=("assigned", "assigned", "assigned"),
              situacoes=("PENDENTE", "PENDENTE", "PENDENTE")):
        """Rascunho enviado com 3 paradas, a rota ao vivo na Vuupt e a rota no nucleo."""
        from nucleo import banco as nucleo_banco
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2"), _parada(103, "#PS-3")])
        self._rota_viva(status_rota, [{"id": 101 + i, "code": f"#PS-{i + 1}", "status": st}
                                      for i, st in enumerate(status)])
        if situacoes is not None:
            conn = nucleo_banco.conectar(self.db)
            try:
                conn.execute("INSERT INTO nucleo_rotas (id, data_rota, vuupt_route_id) VALUES (1, ?, ?)",
                             (DATA_ROTA, ROTA_ID))
                for i, situacao in enumerate(situacoes):
                    conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, service_id, situacao) "
                                 "VALUES (1, ?, ?, ?)", (i + 1, 101 + i, situacao))
                conn.commit()
            finally:
                conn.close()
        return rid

    def _ordem_nucleo(self):
        conn = sqlite3.connect(self.db)
        try:
            return [r[0] for r in conn.execute("SELECT service_id FROM nucleo_paradas WHERE rota_id = 1 ORDER BY ordem")]
        finally:
            conn.close()

    def _ordem_manual(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT ordem_manual FROM nucleo_rotas WHERE id = 1").fetchone()[0]
        finally:
            conn.close()

    def _ordem_card(self, rid):
        return [p["service_id"] for p in self._rascunho(rid)["paradas"]]

    def test_rota_nao_iniciada_grava_nucleo_card_vuupt_e_refaz_romaneio(self):
        rid = self._tres()
        resultado = rascunhos_rota.reordenar_rota_enviada(rid, [103, 101, 102], "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertNotIn("aviso", resultado)
        self.assertEqual(self._ordem_nucleo(), [103, 101, 102])
        self.assertEqual(self._ordem_manual(), 1)
        self.assertEqual(self._ordem_card(rid), [103, 101, 102])
        self.assertEqual(self.ordens, [[103, 101, 102]])
        self.agendar.assert_called_once_with(ROTA_ID, DATA_ROTA, motivo="ordem da rota alterada")
        self.push.assert_called_once_with(ROTA_ID, "ordem", agent_id=None)

    def test_rota_iniciada_reordena_os_pendentes_sem_tocar_na_vuupt(self):
        rid = self._tres("started", ("done", "assigned", "assigned"), ("ENTREGUE", "PENDENTE", "PENDENTE"))
        resultado = rascunhos_rota.reordenar_rota_enviada(rid, [101, 103, 102], "tk", "hugo")
        self.assertNotIn("aviso", resultado)
        self.assertEqual(self._ordem_nucleo(), [101, 103, 102])
        self.assertEqual(self._ordem_card(rid), [101, 103, 102])
        self.assertEqual(self.ordens, [])
        self.agendar.assert_not_called()
        self.push.assert_called_once_with(ROTA_ID, "ordem", agent_id=None)

    def test_recusa_mexer_em_finalizado_e_nao_grava_nada(self):
        rid = self._tres("started", ("done", "assigned", "assigned"), ("ENTREGUE", "PENDENTE", "PENDENTE"))
        with self.assertRaises(ValueError) as cm:
            rascunhos_rota.reordenar_rota_enviada(rid, [102, 101, 103], "tk", "hugo")
        self.assertIn("#PS-1 já foi iniciado ou finalizado", str(cm.exception))
        self.assertEqual(self._ordem_nucleo(), [101, 102, 103])
        self.assertEqual(self._ordem_manual(), 0)
        self.assertEqual(self._ordem_card(rid), [101, 102, 103])
        self.assertEqual(self.ordens, [])

    def test_recusa_mexer_em_iniciado_no_app_que_a_vuupt_ainda_nao_sabe(self):
        rid = self._tres(situacoes=("EM_DESLOCAMENTO", "PENDENTE", "PENDENTE"))
        with self.assertRaises(ValueError):
            rascunhos_rota.reordenar_rota_enviada(rid, [102, 101, 103], "tk", "hugo")
        self.assertEqual(self._ordem_nucleo(), [101, 102, 103])
        rascunhos_rota.reordenar_rota_enviada(rid, [101, 103, 102], "tk", "hugo")
        self.assertEqual(self._ordem_nucleo(), [101, 103, 102])
        self.assertEqual(self.ordens, [])     # comecou no app: a Vuupt fica de fora

    def test_recusa_da_vuupt_nao_desfaz_a_ordem_e_vira_aviso(self):
        rid = self._tres()
        with mock.patch("rotas_client.atualizar_rota", side_effect=RuntimeError("409 orders.cannot_update")):
            resultado = rascunhos_rota.reordenar_rota_enviada(rid, [103, 101, 102], "tk", "hugo")
        self.assertTrue(resultado["ok"])
        self.assertIn("romaneio", resultado["aviso"])
        self.assertEqual(self._ordem_nucleo(), [103, 101, 102])
        self.assertEqual(self._ordem_card(rid), [103, 101, 102])
        self.agendar.assert_not_called()

    def test_rota_fora_do_nucleo_recusa_e_nao_grava(self):
        rid = self._tres(situacoes=None)
        with self.assertRaises(ValueError) as cm:
            rascunhos_rota.reordenar_rota_enviada(rid, [102, 101, 103], "tk", "hugo")
        self.assertIn("ainda não chegou ao sistema dos motoristas", str(cm.exception))
        self.assertEqual(self._ordem_card(rid), [101, 102, 103])
        self.assertEqual(self.ordens, [])

    def test_rascunho_nao_enviado_e_lalamove_com_corrida_recusam(self):
        rid = self._inserir_rascunho([_parada(101, "#PS-1"), _parada(102, "#PS-2")], status="RASCUNHO")
        with self.assertRaises(ValueError):
            rascunhos_rota.reordenar_rota_enviada(rid, [102, 101], "tk", "hugo")
        rid = self._inserir_rascunho([_parada(201, "#PS-7"), _parada(202, "#PS-8")], lalamove_order_id="L1")
        with self.assertRaises(ValueError) as cm:
            rascunhos_rota.reordenar_rota_enviada(rid, [202, 201], "tk", "hugo")
        self.assertIn("Lalamove", str(cm.exception))
        self.assertEqual(self.ordens, [])


class CancelarMarcaNucleoTestCase(_Base):
    """27/12: cancelar e reenviar deixava a rota velha viva no nucleo -- o app mostrava duas."""

    def _enviada(self):
        from nucleo.rotas import materializar_rascunho
        rid = self._inserir_rascunho([_parada(101, "#PS-1")])
        conn = nucleo_banco.conectar(self.db)
        try:
            materializar_rascunho(rascunhos_rota.buscar_rascunho(rid), nucleo_banco.PROVEDOR_VUUPT, ROTA_ID, conn=conn)
        finally:
            conn.close()
        return rid

    def _status_nucleo(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT status FROM nucleo_rotas WHERE vuupt_route_id = ?", (ROTA_ID,)).fetchone()[0]
        finally:
            conn.close()

    def test_cancelar_rota_enviada_cancela_no_nucleo(self):
        rid = self._enviada()
        self.assertTrue(rascunhos_rota.cancelar_rota_enviada(rid, "tok")["ok"])
        self.assertEqual(self._status_nucleo(), nucleo_banco.ROTA_CANCELADA)

    def test_descartar_enviado_cancela_no_nucleo(self):
        rid = self._enviada()
        rascunhos_rota.descartar_rascunho(rid, permitir_enviado=True)
        self.assertEqual(self._status_nucleo(), nucleo_banco.ROTA_CANCELADA)

    def test_descarte_recusado_nao_mexe_no_nucleo(self):
        rid = self._enviada()
        rascunhos_rota.descartar_rascunho(rid)  # ENVIADO sem permitir_enviado: ignorado
        self.assertEqual(self._status_nucleo(), nucleo_banco.ROTA_PLANEJADA)


class CentroExpandidoCardTestCase(unittest.TestCase):
    """Aviso de rodizio na troca de carro: o card sabe se a rota passa no Centro Expandido
    (poligono real de dados/centro_expandido_sp.json)."""

    def test_marca_rota_com_parada_no_centro_expandido(self):
        se = {"latitude": -23.5503, "longitude": -46.6339}          # Praca da Se
        guarulhos = {"latitude": -23.4538, "longitude": -46.5333}
        sem_coord = {"latitude": None, "longitude": None}
        rascunhos = [{"paradas": [guarulhos, se]}, {"paradas": [guarulhos, sem_coord]}, {"paradas": []}]
        planejamento_rotas._anotar_centro_expandido(rascunhos)
        self.assertEqual([r["tem_centro_expandido"] for r in rascunhos], [True, False, False])


if __name__ == "__main__":
    unittest.main()

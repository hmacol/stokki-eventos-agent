# -*- coding: utf-8 -*-
"""
test_rotas_do_dia.py

Etapa 3 do corte de laços com a Vuupt: as rotas do dia lidas do nosso banco, no formato da listagem
da Vuupt, atrás da chave planejamento.fonte_rotas_do_dia, e a sombra que compara as duas fontes.
Sem rede, banco temporário.

    py -3.11 -m unittest nucleo.test_rotas_do_dia -v
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "roteirizacao"))

from nucleo import banco, rotas_do_dia as rdd

DIA = date(2026, 12, 2)


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patch = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        self._patch.start()
        self.conn = banco.conectar()

    def tearDown(self):
        self.conn.close()
        self._patch.stop()
        self._tmp.cleanup()

    def _rota(self, vuupt_route_id=900, nome="Planejamento - 02/12/2026 - #4", status=banco.ROTA_PLANEJADA,
              agent_id=47, data=DIA):
        cur = self.conn.execute("INSERT INTO nucleo_rotas (data_rota, nome, vuupt_route_id, status, agent_id, start_at) "
                                "VALUES (?, ?, ?, ?, ?, '2026-12-02 06:00:00')",
                                (data.isoformat(), nome, vuupt_route_id, status, agent_id))
        return cur.lastrowid

    def _parada(self, rota_id, service_id, ordem, codigo, situacao=banco.PARADA_PENDENTE, caixas=3):
        self.conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, titulo, endereco, sender_id, "
                          "volume_caixas, situacao) VALUES (?, ?, ?, ?, ?, ?, 11, ?, ?)",
                          (rota_id, ordem, service_id, codigo, f"#{codigo} - 1 / EMB / CLI", f"Rua {service_id}, 1",
                           caixas, situacao))
        self.conn.commit()


class TestDoNucleo(_Base):
    def test_formato_da_listagem_da_vuupt_na_ordem_de_visita(self):
        rid = self._rota()
        self._parada(rid, 2, 2, "PS-2")
        self._parada(rid, 1, 1, "PS-1")
        (rota,) = rdd.do_nucleo(DIA, self.conn)
        self.assertEqual((rota["id"], rota["name"], rota["agent_id"], rota["status"]),
                         (900, "Planejamento - 02/12/2026 - #4", 47, "scheduled"))
        servicos = rota["services"]["data"]
        self.assertEqual([s["id"] for s in servicos], [1, 2])
        primeiro = servicos[0]
        self.assertEqual((primeiro["code"], primeiro["address"], primeiro["sender_id"], primeiro["dimension_3"],
                          primeiro["status"]), ("#PS-1", "Rua 1, 1", 11, 3, "assigned"))

    def test_volume_vem_do_pedido_atual_e_nao_do_momento_do_envio(self):
        """Sombra de 01/12 em produção: a parada guardava 30 caixas do envio; o pedido e a Vuupt, 14."""
        rid = self._rota()
        self._parada(rid, 1, 1, "PS-1", caixas=30)
        self._parada(rid, 2, 2, "PS-2", caixas=5)        # sem linha de pedido: vale o da parada
        self.conn.execute("INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, caixas) VALUES ('PS-1', 1, 14)")
        self.conn.commit()
        (rota,) = rdd.do_nucleo(DIA, self.conn)
        self.assertEqual([s["dimension_3"] for s in rota["services"]["data"]], [14, 5])

    def test_rota_e_parada_canceladas_ficam_fora(self):
        rid = self._rota()
        self._parada(rid, 1, 1, "PS-1")
        self._parada(rid, 2, 2, "PS-2", situacao=banco.PARADA_CANCELADA)
        self._parada(self._rota(901, "cancelada", status=banco.ROTA_CANCELADA), 3, 1, "PS-3")
        rotas = rdd.do_nucleo(DIA, self.conn)
        self.assertEqual([[s["code"] for s in r["services"]["data"]] for r in rotas], [["#PS-1"]])

    def test_status_sai_da_nossa_situacao(self):
        rid = self._rota(status=banco.ROTA_EM_ROTA)
        for i, situacao in enumerate((banco.PARADA_PENDENTE, banco.PARADA_EM_DESLOCAMENTO, banco.PARADA_EM_ROTA,
                                      banco.PARADA_ENTREGUE, banco.PARADA_INSUCESSO), start=1):
            self._parada(rid, i, i, f"PS-{i}", situacao=situacao)
        (rota,) = rdd.do_nucleo(DIA, self.conn)
        self.assertEqual(rota["status"], "started")
        self.assertEqual([(s["status"], s["status_done"]) for s in rota["services"]["data"]],
                         [("assigned", None), ("on_route", None), ("arrived", None), ("done", "success"),
                          ("done", "failed")])

    def test_rota_sem_motorista_deixa_a_parada_pendente_como_not_assigned(self):
        self._parada(self._rota(agent_id=None), 1, 1, "PS-1")
        self.assertEqual(rdd.do_nucleo(DIA, self.conn)[0]["services"]["data"][0]["status"], "not_assigned")

    def test_rota_so_do_app_fica_fora_por_padrao_e_avisa(self):
        self._parada(self._rota(None, "so no app"), 1, 1, "PS-1")
        with self.assertLogs(rdd.logger, "WARNING"):
            self.assertEqual(rdd.do_nucleo(DIA, self.conn), [])
        self.assertEqual(len(rdd.do_nucleo(DIA, self.conn, so_com_id_vuupt=False)), 1)

    def test_so_o_dia_pedido(self):
        self._parada(self._rota(data=date(2026, 12, 3)), 1, 1, "PS-1")
        self.assertEqual(rdd.do_nucleo(DIA, self.conn), [])


class TestFonte(unittest.TestCase):
    def test_ausente_ou_desconhecida_e_vuupt(self):
        self.assertEqual(rdd.fonte_rotas({}), "vuupt")
        self.assertEqual(rdd.fonte_rotas(None), "vuupt")
        with self.assertLogs(rdd.logger, "WARNING"):
            self.assertEqual(rdd.fonte_rotas({"planejamento": {"fonte_rotas_do_dia": "freshhub"}}), "vuupt")

    def test_nucleo(self):
        self.assertEqual(rdd.fonte_rotas({"planejamento": {"fonte_rotas_do_dia": " Nucleo "}}), "nucleo")


def _rv(rid, servicos, nome="R", agent=47):
    return {"id": rid, "name": nome, "agent_id": agent, "services": {"data": servicos}}


def _sv(sid, code=None, address="Rua A, 1", sender=11, caixas=3):
    return {"id": sid, "code": code or f"#PS-{sid}", "address": address, "sender_id": sender, "dimension_3": caixas}


class TestSombra(unittest.TestCase):
    def test_iguais_nao_divergem_mesmo_com_cerquilha_e_espacos(self):
        vuupt = [_rv(1, [_sv(1), _sv(2, address="Rua  B,  2")])]
        nucleo = [_rv(1, [_sv(1, code="PS-1"), _sv(2, address="rua b, 2", caixas=3.0)])]
        self.assertEqual(rdd.comparar(vuupt, nucleo)["divergencias"], 0)

    def test_aponta_cada_tipo_de_diferenca(self):
        vuupt = [_rv(1, [_sv(1), _sv(2), _sv(3)]), _rv(2, [_sv(9)])]
        nucleo = [_rv(1, [_sv(2), _sv(1, caixas=7), _sv(4)], agent=99), _rv(3, [_sv(8)]), _rv(None, [], nome="app")]
        r = rdd.comparar(vuupt, nucleo)
        self.assertEqual((len(r["rotas_so_na_vuupt"]), len(r["rotas_so_no_nucleo"]), r["so_no_app"]), (1, 1, ["app"]))
        self.assertEqual((len(r["servicos_so_na_vuupt"]), len(r["servicos_so_no_nucleo"])), (1, 1))
        self.assertEqual((r["ordem"], len(r["cabecalho"]), len(r["campos"])), (["R"], 1, 1))
        self.assertEqual(r["divergencias"], 7)
        self.assertIn("dimension_3", rdd.resumir(r))


class TestFuncaoCentral(unittest.TestCase):
    """roteirizacao/avisar_motoristas_rotas.buscar_rotas_do_dia: chave de fonte, queda pra Vuupt e fuso."""

    def setUp(self):
        import avisar_motoristas_rotas as amr
        self.amr = amr

    def _rodar(self, config, nucleo=None, erro=None):
        vuupt = [{"id": 1, "status": "scheduled"}, {"id": 2, "status": "canceled"}]
        with mock.patch.object(self.amr, "_carregar_config", return_value=config), \
                mock.patch.object(self.amr, "listar_rotas", return_value=vuupt) as listar, \
                mock.patch.object(rdd, "do_nucleo", side_effect=erro, return_value=nucleo) as do_nucleo:
            return self.amr.buscar_rotas_do_dia("tok", DIA), listar, do_nucleo

    def test_sem_chave_le_a_vuupt_sem_as_canceladas(self):
        rotas, _listar, do_nucleo = self._rodar({})
        self.assertEqual([r["id"] for r in rotas], [1])
        do_nucleo.assert_not_called()

    def test_janela_da_vuupt_e_o_dia_local_em_utc(self):
        _rotas, listar, _ = self._rodar({})
        filtro = listar.call_args.kwargs["filtro"]
        self.assertEqual([f["value"] for f in filtro], ["2026-12-02 03:00:00", "2026-12-03 03:00:00"])

    def test_chave_nucleo_nao_chama_a_vuupt(self):
        rotas, listar, _ = self._rodar({"planejamento": {"fonte_rotas_do_dia": "nucleo"}}, nucleo=[{"id": 7}])
        self.assertEqual(rotas, [{"id": 7}])
        listar.assert_not_called()

    def test_nucleo_fora_do_ar_cai_pra_vuupt_com_erro_no_log(self):
        with self.assertLogs(self.amr.logger, "ERROR"):
            rotas, listar, _ = self._rodar({"planejamento": {"fonte_rotas_do_dia": "nucleo"}},
                                           erro=RuntimeError("banco travado"))
        self.assertEqual([r["id"] for r in rotas], [1])
        listar.assert_called_once()


if __name__ == "__main__":
    unittest.main()

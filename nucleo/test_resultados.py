# -*- coding: utf-8 -*-
"""
test_resultados.py

Resultado da entrega lido do nucleo no formato da Vuupt e a sombra nucleo x
Vuupt (nucleo/resultados.py). Sem rede e sem tocar no dados.db real.

    py -3.11 -m unittest nucleo.test_resultados -v
"""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, resultados, sincronizar_servicos_vuupt as sinc
from nucleo.normalizacao import FUSO_LOCAL

AGORA = datetime(2026, 11, 27, 20, 0, tzinfo=FUSO_LOCAL)


def _servico_vuupt(service_id, code, status_done="success", completed_at="2026-11-27 21:00:00", fotos=1, **extra):
    """Formato de GET /services?include=checklistAnswers (UTC sem fuso)."""
    base = {"id": service_id, "code": code, "title": f"{code} - 12 / BRAZO / CLIENTE", "status": "done",
            "status_done": status_done, "completed_at": completed_at, "failed_reason_id": None,
            "address": "Rua A, 1 - São Paulo - SP", "sender_id": 11, "dimension_3": 4, "customer_id": 77,
            "type": "delivery", "customer": {"name": "Cliente A"},
            "checklistAnswers": {"data": [{"id": 9, "images_quantity": fotos, "validated_at": None}] if fotos else []}}
    base.update(extra)
    return base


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

    def rota(self, status=banco.ROTA_CONCLUIDA, operada_app=1):
        """vuupt_route_id e unico: 900 na primeira rota do teste, 901 na segunda..."""
        self._rotas = getattr(self, "_rotas", 0) + 1
        cur = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, nome, status, operada_app, vuupt_route_id) VALUES (?,?,?,?,?)",
            ("2026-11-27", "Rota #1", status, operada_app, 899 + self._rotas))
        return cur.lastrowid

    def parada(self, rota_id, service_id, codigo, situacao=banco.PARADA_ENTREGUE,
               completed_at="2026-11-27 18:00:00", canhotos=1, failed_reason_id=None, destinatario="Cliente A"):
        cur = self.conn.execute(
            """INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, titulo, destinatario_nome, endereco,
                                           sender_id, volume_caixas, situacao, completed_at, failed_reason_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (rota_id, 1, service_id, codigo, f"#{codigo} - 12 / BRAZO / CLIENTE", destinatario, "Rua A, 1", 11, 6,
             situacao, completed_at, failed_reason_id))
        for _ in range(canhotos):
            self.conn.execute("INSERT INTO nucleo_comprovantes (rota_id, parada_id, tipo) VALUES (?,?,'CANHOTO')",
                              (rota_id, cur.lastrowid))
        return cur.lastrowid


class TestListarConcluidos(_Base):
    def test_entregue_sai_no_formato_da_vuupt(self):
        sinc.sincronizar_servicos([_servico_vuupt(5001, "#PS-45302", status="assigned", status_done=None,
                                                  completed_at=None)], self.conn)
        self.parada(self.rota(), 5001, "PS-45302")
        (s,) = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        self.assertEqual((s["id"], s["code"], s["status"], s["status_done"]), (5001, "#PS-45302", "done", "success"))
        # hora local do nucleo volta como a Vuupt devolve (UTC sem fuso)
        self.assertEqual(s["completed_at"], "2026-11-27 21:00:00")
        self.assertEqual(s["checklistAnswers"]["data"][0]["images_quantity"], 1)
        self.assertEqual((s["sender_id"], s["customer"]["name"], s["route_id"]), (11, "Cliente A", 900))
        self.assertEqual((s["_fonte"], s["_operada_app"]), ("nucleo", True))

    def test_parcial_conta_como_sucesso_e_insucesso_fica_de_fora(self):
        rota = self.rota()
        self.parada(rota, 5001, "PS-100", banco.PARADA_PARCIAL)
        self.parada(rota, 5002, "PS-101", banco.PARADA_INSUCESSO, failed_reason_id=5431, canhotos=0)
        self.parada(rota, 5003, "PS-102", banco.PARADA_PENDENTE, completed_at=None, canhotos=0)
        entregues = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        falhas = resultados.listar_concluidos(resultados.FALHA, 24, self.conn, AGORA)
        self.assertEqual([s["code"] for s in entregues], ["#PS-100"])
        self.assertEqual([(s["code"], s["failed_reason_id"], s["checklistAnswers"]["data"]) for s in falhas],
                         [("#PS-101", 5431, [])])

    def test_rota_cancelada_fora_da_janela_e_codigo_nao_ps_nao_entram(self):
        self.parada(self.rota(status=banco.ROTA_CANCELADA), 5001, "PS-100")
        rota = self.rota()
        self.parada(rota, 5002, "PS-101", completed_at="2026-11-25 10:00:00")
        self.parada(rota, 5003, "COLETA QUATRO ESTRELAS")
        self.assertEqual(resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA), [])

    def test_servico_em_duas_paradas_sai_uma_vez_com_a_mais_recente(self):
        self.parada(self.rota(), 5001, "PS-100", completed_at="2026-11-27 10:00:00")
        self.parada(self.rota(), 5001, "PS-100", completed_at="2026-11-27 15:00:00")
        (s,) = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        self.assertEqual(s["completed_at"], "2026-11-27 18:00:00")

    def test_baixado_fora_de_rota_entra_pelo_espelho_de_servicos(self):
        # reentrega baixada pelo painel: sem parada; a tentativa anterior falhou numa rota
        self.parada(self.rota(), 5001, "PS-100", banco.PARADA_INSUCESSO, failed_reason_id=5431, canhotos=0)
        sinc.sincronizar_servicos([_servico_vuupt(5002, "#PS-100", fotos=0)], self.conn)
        (s,) = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        self.assertEqual((s["id"], s["code"], s["completed_at"], s["_parada_id"], s["checklistAnswers"]["data"]),
                         (5002, "#PS-100", "2026-11-27 21:00:00", None, []))

    def test_reentrega_com_o_mesmo_codigo_nao_empresta_o_endereco_do_outro_servico(self):
        # PS-45060 (29/11): falhou em Osasco (5001) e foi reentregue noutro endereco (5002, mesmo codigo)
        self.parada(self.rota(), 5001, "PS-100", banco.PARADA_INSUCESSO, failed_reason_id=5431, canhotos=0)
        sinc.sincronizar_servicos([_servico_vuupt(5002, "#PS-100", status="assigned", status_done=None,
                                                  completed_at=None, address="Rua B, 9", note="outra nota")], self.conn)
        (s,) = resultados.listar_concluidos(resultados.FALHA, 24, self.conn, AGORA)
        self.assertEqual((s["id"], s["address"], s["customer"]["name"], s["sender_id"], s["note"], s["dimension_3"]),
                         (5001, "Rua A, 1", "Cliente A", 11, None, 6))

    def test_retrato_da_parada_vale_sobre_o_pedido_atualizado_depois(self):
        sinc.sincronizar_servicos([_servico_vuupt(5001, "#PS-100", status="assigned", status_done=None,
                                                  completed_at=None, customer={"name": "Nome novo"},
                                                  address="Rua nova, 2", note="portaria")], self.conn)
        self.parada(self.rota(), 5001, "PS-100", destinatario="Cliente A (reentrega R1) (reentrega R2)")
        (s,) = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        self.assertEqual((s["address"], s["customer"]["name"], s["dimension_3"]), ("Rua A, 1", "Cliente A", 6))
        self.assertEqual((s["note"], s["customer_id"]), ("portaria", 77))   # o resto vem do pedido

    def test_insucesso_fora_de_rota_traz_o_motivo_do_espelho(self):
        sinc.sincronizar_servicos([_servico_vuupt(5001, "#PS-100", "failed", fotos=0, failed_reason_id=5431)],
                                  self.conn)
        (s,) = resultados.listar_concluidos(resultados.FALHA, 24, self.conn, AGORA)
        self.assertEqual((s["id"], s["failed_reason_id"]), (5001, 5431))

    def test_parada_viva_vence_o_espelho_de_servicos(self):
        # o espelho ja diz entregue (baixa pelo app da Vuupt) mas a parada ainda nao: espera a parada
        sinc.sincronizar_servicos([_servico_vuupt(5001, "#PS-100")], self.conn)
        self.parada(self.rota(), 5001, "PS-100", banco.PARADA_EM_ROTA, completed_at=None, canhotos=0)
        self.assertEqual(resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA), [])

    def test_sem_pedido_no_nucleo_usa_os_dados_da_parada(self):
        self.parada(self.rota(), 5001, "PS-100")
        (s,) = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        self.assertEqual((s["title"], s["sender_id"], s["customer"]["name"]),
                         ("#PS-100 - 12 / BRAZO / CLIENTE", 11, "Cliente A"))


class TestComparar(_Base):
    def test_listas_iguais_nao_tem_divergencia(self):
        self.parada(self.rota(), 5001, "PS-100")
        nucleo = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        r = resultados.comparar(nucleo, [_servico_vuupt(5001, "#PS-100", completed_at="2026-11-27 21:00:40")], self.conn)
        self.assertEqual((r["total_nucleo"], r["total_vuupt"]), (1, 1))
        self.assertEqual((r["so_no_nucleo"], r["so_na_vuupt"], r["diferentes"]), ([], [], []))

    def test_so_no_nucleo_e_o_lado_perigoso(self):
        self.parada(self.rota(), 5001, "PS-100")
        nucleo = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        r = resultados.comparar(nucleo, [], self.conn)
        self.assertEqual([(d["code"], d["operada_app"]) for d in r["so_no_nucleo"]], [("#PS-100", True)])

    def test_so_na_vuupt_vem_com_o_motivo(self):
        self.parada(self.rota(), 5001, "PS-100", banco.PARADA_EM_ROTA, completed_at=None, canhotos=0)
        self.parada(self.rota(status=banco.ROTA_CANCELADA), 5002, "PS-101")
        sinc.sincronizar_servicos([_servico_vuupt(5003, "#PS-102", fotos=0)], self.conn)
        self.conn.execute("UPDATE nucleo_pedidos SET fluxo = ? WHERE codigo = 'PS-102'", (banco.FLUXO_RETIRADA,))
        vuupt = [_servico_vuupt(5001, "#PS-100"), _servico_vuupt(5002, "#PS-101"), _servico_vuupt(5003, "#PS-102"),
                 _servico_vuupt(5004, "#PS-103")]
        r = resultados.comparar([], vuupt, self.conn)
        self.assertEqual({d["code"]: d["motivo"] for d in r["so_na_vuupt"]},
                         {"#PS-100": "parada EM_ROTA", "#PS-101": "so em rota cancelada",
                          "#PS-102": "retirada (sem rota)", "#PS-103": "sem parada nem pedido no nucleo"})

    def test_horario_motivo_e_canhoto_diferentes(self):
        rota = self.rota()
        self.parada(rota, 5001, "PS-100", canhotos=0)
        self.parada(rota, 5002, "PS-101", banco.PARADA_INSUCESSO, failed_reason_id=5431, canhotos=0)
        entregues = resultados.listar_concluidos(resultados.SUCESSO, 24, self.conn, AGORA)
        falhas = resultados.listar_concluidos(resultados.FALHA, 24, self.conn, AGORA)
        r = resultados.comparar(entregues, [_servico_vuupt(5001, "#PS-100", completed_at="2026-11-27 23:30:00")],
                                self.conn)
        self.assertEqual(r["diferentes"][0]["campos"],
                         {"completed_at": ["2026-11-27 21:00:00", "2026-11-27 23:30:00"], "canhoto": [False, True]})
        r = resultados.comparar(falhas, [_servico_vuupt(5002, "#PS-101", "failed", fotos=0, failed_reason_id=6830)],
                                self.conn)
        self.assertEqual(r["diferentes"][0]["campos"], {"failed_reason_id": [5431, 6830]})


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
test_batimento_rota.py -- decisao dos dois batimentos das rotas do dia (sem NF / nao liberado na Stokki).

Rodar (da raiz):  py -3.11 -m unittest roteirizacao.test_batimento_rota -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import batimento_rota as br  # noqa: E402


def servico(sid, code, status="assigned", sender=1):
    return {"id": sid, "code": code, "status": status, "sender_id": sender}


def rota(rid, servicos, status="assigned"):
    return {"id": rid, "name": f"Rota {rid}", "status": status, "services": {"data": servicos}}


class TestCandidatos(unittest.TestCase):
    def test_rota_comecada_ou_encerrada_fica_fora(self):
        rotas = [rota(1, [servico(1, "#PS-1")]),
                 rota(2, [servico(2, "#PS-2")], status="started"),
                 rota(3, [servico(3, "#PS-3", status="on_route")]),
                 rota(4, [servico(4, "#PS-4")], status="finished")]
        self.assertEqual([s["id"] for _r, s in br.candidatos(rotas)], [1])

    def test_servico_que_nao_pode_sair_nao_e_candidato(self):
        rotas = [rota(1, [servico(1, "#PS-1"), servico(2, "#PS-2", status="canceled")])]
        self.assertEqual([s["id"] for _r, s in br.candidatos(rotas)], [1])


class TestSemNf(unittest.TestCase):
    def _motivo(self, sender, docs, tem_nf):
        av = {"nfs": [({}, None)] if tem_nf else [], "nf_dispensada": False}
        with mock.patch.object(br, "avaliar_documentos_pedido", return_value=av):
            return br.motivo_sem_nf(servico(1, "#PS-1", sender=sender), docs)

    def test_sem_nf_sai(self):
        self.assertEqual(self._motivo(1, {}, False), "Sem nota fiscal no romaneio")

    def test_com_nf_fica(self):
        self.assertIsNone(self._motivo(1, {}, True))

    def test_nf_dispensada_fica(self):
        av = {"nfs": [], "nf_dispensada": True}
        with mock.patch.object(br, "avaliar_documentos_pedido", return_value=av):
            self.assertIsNone(br.motivo_sem_nf(servico(1, "#PS-1"), {}))

    def test_regua_real_isenta_canhoteira_e_cobra_o_resto(self):
        # sem mock: sender da canhoteira (Padrao Puro) e isento; outro sender sem documento sai
        self.assertIsNone(br.motivo_sem_nf(servico(1, "#PS-1", sender=12887364), {}))
        self.assertEqual(br.motivo_sem_nf(servico(2, "#PS-2", sender=999), {}), "Sem nota fiscal no romaneio")


class TestNaoPronto(unittest.TestCase):
    def test_os_quatro_status_tiram(self):
        retrato = {"PS-1": "Open", "PS-2": "Separating", "PS-3": "Ready to Pack", "PS-4": "On hold",
                   "PS-5": "Waiting for Carrier"}
        motivos = [br.motivo_nao_pronto(servico(i, f"#PS-{i}"), retrato) for i in range(1, 6)]
        self.assertEqual(motivos, ["Em aberto na Stokki", "Em separação na Stokki",
                                   "Em conferência na Stokki", "Em espera na Stokki", None])

    def test_reentrega_usa_o_codigo_base(self):
        self.assertEqual(br.motivo_nao_pronto(servico(1, "#PS-1-R2"), {"PS-1": "Open"}), "Em aberto na Stokki")

    def test_decidir_prontidao(self):
        itens = [(rota(1, []), servico(1, "#PS-1")), (rota(1, []), servico(2, "#PS-2"))]
        tirar = br.decidir("prontidao", itens, {"PS-2": "Separating"})
        self.assertEqual([(s["id"], m) for _r, s, m in tirar], [(2, "Em separação na Stokki")])


class TestTrava(unittest.TestCase):
    def test_trava(self):
        self.assertTrue(br.passa_da_trava(10, 6))
        self.assertFalse(br.passa_da_trava(10, 5))
        self.assertFalse(br.passa_da_trava(3, 3))   # dia pequeno nao trava


if __name__ == "__main__":
    unittest.main()

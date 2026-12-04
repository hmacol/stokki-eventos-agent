# -*- coding: utf-8 -*-
"""
Retirada que volta a ser entrega reabre sozinha (Hugo, 04/12, decisao 3): o nucleo devolve o pedido
a ABERTO. Se o servico antigo foi cancelado na Vuupt, a linha volta SEM servico (id sintetico no pool)
e a materializacao cria um servico NOVO no envio -- a unica excecao a "codigo que ja teve servico nao
ganha outro". O espelho nao religa o servico cancelado antigo. Banco temporario, Vuupt falsa.

    py -3.11 -m unittest nucleo.test_reabrir_retirada
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nucleo import banco, materializar, normalizacao, pedidos, pool, sincronizar_servicos_vuupt as sinc

SID = 55634904


def _payload(codigo="PS-45879"):
    return {"title": f"#{codigo} - NF1 / PADRAO PURO / ERIC", "code": f"#{codigo}", "type": "delivery",
            "dimension_3": 1, "sender_id": 11,
            "customer": {"name": "ERIC", "code": "123", "address": "RUA A 1, Sao Paulo - SP"},
            "scheduled_start": "2026-12-04T07:00:00-03:00", "scheduled_end": "2026-12-04T10:00:00-03:00",
            "_skill_nome": "Seco-2"}


def _servico(status="not_assigned", sid=SID, **extra):
    base = {"id": sid, "code": "#PS-45879", "title": "x", "status": status, "sender_id": 11, "route_id": None,
            "address": "RUA A 1", "customer": {"name": "ERIC"}}
    base.update(extra)
    return base


class FakeVuupt:
    def __init__(self, existente=None):
        self.existente = existente
        self.criados_direto: list[dict] = []
        self.chamadas: list[str] = []

    def buscar_servico_por_code(self, code):
        return self.existente

    def skill_ids_por_nome(self, *nomes):
        return [55]

    def salvar_fingerprint_importacao(self, payload, customer_id=None, sender_id=None):
        pass

    def criar_ou_atualizar_servico(self, payload, ignorar_cancelado=False):
        self.chamadas.append(f"criar_ou_atualizar ignorar_cancelado={ignorar_cancelado}")
        if self.existente and not (ignorar_cancelado and self.existente.get("status") == "canceled"):
            return None, "pulado_atribuido"   # como a Vuupt real: acha o servico pelo code e pula
        self.criados_direto.append(payload)
        return {"service": {"id": 990, "code": payload["code"], "status": "not_assigned"}}, "criado"


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(banco, "DB_PATH", Path(tmp.name) / "t.db")
        p.start()
        self.addCleanup(p.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS rascunhos_parada (id INTEGER PRIMARY KEY, rascunho_id INTEGER NOT NULL,
                ordem INTEGER, service_id INTEGER NOT NULL, codigo TEXT, UNIQUE(rascunho_id, service_id));
        """)

    def linha(self, codigo="PS-45879"):
        return pedidos.buscar_pedido(codigo, conn=self.conn)

    def retirada_com_servico_cancelado(self):
        """O caminho do PS-45879: tinha servico, virou retirada, servico cancelado na Vuupt."""
        pedidos.registrar_importacao(_payload(), {"id": SID}, "criado", conn=self.conn)
        sinc.sincronizar_servicos([_servico()], self.conn)
        pedidos.fechar_com_servico("PS-45879", SID, banco.PEDIDO_RETIRADA, "virou retirada", banco.ORIGEM_PIPELINE,
                                   conn=self.conn)
        sinc.sincronizar_servicos([_servico("canceled")], self.conn)
        self.assertEqual(self.linha()["status"], "RETIRADA")


class ReabrirTest(_Base):
    def test_sem_servico_volta_a_aberto(self):
        pedidos.registrar_importacao(_payload("PS-11"), None, "nucleo_sem_servico", conn=self.conn)
        pedidos.cancelar_sem_servico("PS-11", "virou retirada", banco.ORIGEM_PIPELINE, conn=self.conn,
                                     status=banco.PEDIDO_RETIRADA)
        self.assertTrue(pedidos.reabrir_retirada("PS-11", "voltou a ser entrega", banco.ORIGEM_PIPELINE,
                                                 conn=self.conn))
        self.assertEqual(self.linha("PS-11")["status"], "ABERTO")
        self.assertTrue(pedidos.eh_sem_servico_legitimo(self.conn, "PS-11"))
        tipos = [r["tipo"] for r in self.conn.execute("SELECT tipo FROM nucleo_eventos ORDER BY id")]
        self.assertIn("PEDIDO_REABERTO", tipos)

    def test_so_reabre_o_que_esta_em_retirada(self):
        pedidos.registrar_importacao(_payload("PS-11"), None, "nucleo_sem_servico", conn=self.conn)
        self.assertFalse(pedidos.reabrir_retirada("PS-11", "x", banco.ORIGEM_PIPELINE, conn=self.conn))   # ABERTO
        pedidos.cancelar_sem_servico("PS-11", "cancelado na Stokki", banco.ORIGEM_PIPELINE, conn=self.conn)
        self.assertFalse(pedidos.reabrir_retirada("PS-11", "x", banco.ORIGEM_PIPELINE, conn=self.conn))   # CANCELADO
        self.assertEqual(self.linha("PS-11")["status"], "CANCELADO")

    def test_servico_vivo_continua_ligado(self):
        """O cancelamento na Vuupt tinha falhado: o servico segue not_assigned e e o mesmo que volta."""
        pedidos.registrar_importacao(_payload(), {"id": SID}, "criado", conn=self.conn)
        sinc.sincronizar_servicos([_servico()], self.conn)
        pedidos.fechar_com_servico("PS-45879", SID, banco.PEDIDO_RETIRADA, "x", banco.ORIGEM_PIPELINE, conn=self.conn)
        self.assertTrue(pedidos.reabrir_retirada("PS-45879", "voltou", banco.ORIGEM_PIPELINE, conn=self.conn))
        self.assertEqual((self.linha()["status"], self.linha()["vuupt_service_id"]), ("ABERTO", SID))

    def test_servico_cancelado_volta_sem_servico_e_entra_no_pool(self):
        self.retirada_com_servico_cancelado()
        self.assertTrue(pedidos.reabrir_retirada("PS-45879", "voltou a ser entrega", banco.ORIGEM_PIPELINE,
                                                 conn=self.conn, desvincular_servico=True))
        linha = self.linha()
        self.assertEqual((linha["status"], linha["vuupt_service_id"]), ("ABERTO", None))
        self.assertTrue(pedidos.eh_sem_servico_legitimo(self.conn, "PS-45879"))
        itens = [s for s in pool.listar_pool(self.conn, incluir_sem_servico=True) if s["code"] == "#PS-45879"]
        self.assertEqual(len(itens), 1)
        self.assertLess(itens[0]["id"], 0)                       # id sintetico
        self.assertEqual(itens[0]["status"], "not_assigned")     # nao herda o 'canceled' do servico antigo

    def test_espelho_nao_religa_o_servico_cancelado_antigo(self):
        self.retirada_com_servico_cancelado()
        pedidos.reabrir_retirada("PS-45879", "voltou", banco.ORIGEM_PIPELINE, conn=self.conn,
                                 desvincular_servico=True)
        sinc.sincronizar_servicos([_servico("canceled")], self.conn)
        linha = self.linha()
        self.assertEqual((linha["status"], linha["vuupt_service_id"]), ("ABERTO", None))


    def test_servico_antigo_cancelado_nao_derruba_o_servico_novo(self):
        """Revisao 04/12: depois do envio a linha tem o servico NOVO; uma releitura do antigo (cancelado, mesmo
        codigo) nao pode trocar o id nem fechar o pedido de novo."""
        self.retirada_com_servico_cancelado()
        pedidos.reabrir_retirada("PS-45879", "voltou", banco.ORIGEM_PIPELINE, conn=self.conn,
                                 desvincular_servico=True)
        sinc.sincronizar_servicos([_servico("not_assigned", sid=990)], self.conn)    # o novo, criado no envio
        self.assertEqual((self.linha()["status"], self.linha()["vuupt_service_id"]), ("ABERTO", 990))
        sinc.sincronizar_servicos([_servico("canceled")], self.conn)                   # o antigo volta na leitura
        self.assertEqual((self.linha()["status"], self.linha()["vuupt_service_id"]), ("ABERTO", 990))


class MaterializarReabertoTest(_Base):
    def reaberto(self) -> int:
        ReabrirTest.retirada_com_servico_cancelado(self)
        pedidos.reabrir_retirada("PS-45879", "voltou a ser entrega", banco.ORIGEM_PIPELINE, conn=self.conn,
                                 desvincular_servico=True)
        return pedidos.id_sintetico(self.linha())

    def test_envio_cria_servico_novo_mesmo_com_o_antigo_cancelado(self):
        sid = self.reaberto()
        vuupt = FakeVuupt(existente=_servico("canceled"))
        res = materializar.materializar_servicos([{"id": sid, "code": "#PS-45879"}], vuupt, {}, self.conn)
        self.assertEqual(res.falhas, {})
        self.assertEqual(res.ok, {"PS-45879": 990})
        self.assertEqual(vuupt.chamadas, ["criar_ou_atualizar ignorar_cancelado=True"])   # sem isso a Vuupt pularia
        self.assertEqual(normalizacao.normalizar_codigo(vuupt.criados_direto[0]["code"]), "PS-45879")
        self.assertEqual(self.linha()["vuupt_service_id"], 990)

    def test_pedido_que_nao_foi_reaberto_continua_recusado(self):
        """A regra de sempre: linha sem id cujo codigo ja teve servico nao ganha outro."""
        ReabrirTest.retirada_com_servico_cancelado(self)
        self.conn.execute("UPDATE nucleo_pedidos SET status = 'ABERTO', vuupt_service_id = NULL, "
                          "nasceu_sem_servico = 1 WHERE codigo = 'PS-45879'")
        self.conn.commit()
        sid = pedidos.id_sintetico(self.linha())
        vuupt = FakeVuupt(existente=_servico("canceled"))
        res = materializar.materializar_servicos([{"id": sid, "code": "#PS-45879"}], vuupt, {}, self.conn)
        self.assertIn("PS-45879", res.falhas)
        self.assertEqual(vuupt.chamadas, [])

    def test_reaberto_com_servico_vivo_fora_de_nao_atribuido_e_recusado(self):
        """Alguem recriou e atribuiu na Vuupt por fora: nao cria um segundo."""
        sid = self.reaberto()
        vuupt = FakeVuupt(existente=_servico("assigned", sid=777))
        res = materializar.materializar_servicos([{"id": sid, "code": "#PS-45879"}], vuupt, {}, self.conn)
        self.assertIn("PS-45879", res.falhas)
        self.assertEqual(vuupt.chamadas, [])


if __name__ == "__main__":
    unittest.main()

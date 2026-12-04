# -*- coding: utf-8 -*-
"""
O nucleo fecha o pedido e tira a parada do rascunho ANTES de a Vuupt ser tocada (Hugo, 04/12,
caso PS-45879). Banco temporario (nucleo + rascunhos no mesmo arquivo, como em producao), sem rede.

    py -3.11 -m unittest roteirizacao.test_fechar_pedido
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from nucleo import banco, pedidos, sincronizar_servicos_vuupt as sinc  # noqa: E402
from roteirizacao import fechar_pedido  # noqa: E402

SID = 55634904


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "t.db"
        p = mock.patch.object(banco, "DB_PATH", db)
        p.start()
        self.addCleanup(p.stop)
        painel = str(_RAIZ / "painel_agentes")   # no fim do sys.path, como o conferir_pool faz: nao sombreia nada
        if painel not in sys.path:
            sys.path.append(painel)
        import rascunhos_rota
        self.rr = rascunhos_rota
        p2 = mock.patch.object(rascunhos_rota, "DB_PATH", db)
        p2.start()
        self.addCleanup(p2.stop)
        rascunhos_rota._conectar().close()   # cria as tabelas de rascunho (em producao ja existem)
        conn = banco.conectar()
        try:
            pedidos.registrar_importacao({"code": "#PS-45879", "title": "#PS-45879 - x / PADRAO PURO / ERIC"},
                                         {"id": SID}, "criado", conn=conn)
            sinc.sincronizar_servicos([{"id": SID, "code": "#PS-45879", "title": "x", "status": "not_assigned",
                                        "route_id": None, "customer": {}}], conn)
        finally:
            conn.close()

    def _rascunho(self, status, data="2099-12-04"):
        conn = self.rr._conectar()
        try:
            cur = conn.execute(
                "INSERT INTO rascunhos_rota (data_alvo, lote_id, nome, agent_id, vehicle_id, motorista_nome, "
                "start_location_base_id, end_location_base_id, start_at, status) "
                "VALUES (?, 'lote', 'Planejamento - #4', 1, 1, 'Clayson', 6950, 6950, '2099-12-04T09:00:00Z', ?)",
                (data, status))
            rid = cur.lastrowid
            conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, service_id, codigo) VALUES (?, 0, ?, ?)",
                         (rid, SID, "#PS-45879"))
            conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, service_id, codigo) VALUES (?, 1, 777, ?)",
                         (rid, "#PS-45873"))
            conn.commit()
            return rid
        finally:
            conn.close()

    def _paradas(self, rid):
        conn = self.rr._conectar()
        try:
            return [r[0] for r in conn.execute("SELECT service_id FROM rascunhos_parada WHERE rascunho_id = ? "
                                               "ORDER BY ordem", (rid,))]
        finally:
            conn.close()

class FecharPeloNucleoTest(_Base):
    def test_caso_ps_45879_retirada_fecha_no_nucleo_e_sai_do_rascunho(self):
        rid = self._rascunho(self.rr.STATUS_ERRO_ENVIO)
        r = fechar_pedido.fechar_pelo_nucleo("#PS-45879", SID, banco.PEDIDO_RETIRADA,
                                             "virou retirada no galpao via CLIENTE RETIRA", banco.ORIGEM_PIPELINE)
        self.assertTrue(r["fechou"])
        self.assertEqual(r["status_nucleo"], "RETIRADA")
        self.assertEqual(r["rascunhos"], [rid])
        self.assertEqual(self._paradas(rid), [777])            # so a parada da retirada saiu
        self.assertEqual(pedidos.buscar_pedido("PS-45879")["status"], "RETIRADA")

    def test_rascunho_enviado_nao_e_mexido(self):
        rid = self._rascunho(self.rr.STATUS_ENVIADO)
        r = fechar_pedido.fechar_pelo_nucleo("PS-45879", SID, banco.PEDIDO_RETIRADA, "x", banco.ORIGEM_PIPELINE)
        self.assertEqual(r["rascunhos"], [])
        self.assertEqual(self._paradas(rid), [SID, 777])

    def test_rodada_repetida_diz_que_ja_estava(self):
        fechar_pedido.fechar_pelo_nucleo("PS-45879", SID, banco.PEDIDO_RETIRADA, "x", banco.ORIGEM_PIPELINE)
        r = fechar_pedido.fechar_pelo_nucleo("PS-45879", SID, banco.PEDIDO_RETIRADA, "x", banco.ORIGEM_PIPELINE)
        self.assertFalse(r["fechou"])
        self.assertTrue(r["ja_estava"])

    def test_pedido_fora_do_nucleo_ainda_sai_do_rascunho(self):
        rid = self._rascunho(self.rr.STATUS_RASCUNHO)
        r = fechar_pedido.fechar_pelo_nucleo("PS-1", SID, banco.PEDIDO_CANCELADO, "cancelado na Stokki",
                                             banco.ORIGEM_PIPELINE)
        self.assertFalse(r["fechou"])
        self.assertFalse(r["ja_estava"])
        self.assertIsNone(r["status_nucleo"])
        self.assertEqual(self._paradas(rid), [777])


class RetirarDeRotaEnviadaTest(_Base):
    """Decisao 2 do Hugo (04/12): pedido em rota enviada que vira retirada sai sozinho da rota."""

    ROTA_VIVA = {"id": 5548772, "name": "Planejamento - #4", "status": "not_started", "agent_id": 1,
                 "vehicle_id": 1, "servicos": [{"id": SID, "code": "#PS-45879", "status": "not_assigned"},
                                               {"id": 777, "code": "#PS-45873", "status": "not_assigned"}]}

    def setUp(self):
        super().setUp()
        self.rr, self.er = fechar_pedido._modulos()
        self.vuupt = mock.Mock()
        self.ler = mock.patch.object(self.er, "ler_rota", return_value=dict(self.ROTA_VIVA)).start()
        self.preparar = mock.patch.object(self.rr, "preparar_cancelamento_de_parada",
                                          return_value={"ok": True}).start()
        self.tirar = mock.patch.object(self.er, "tirar_pedido",
                                       return_value={"ok": True, "rota_cancelada": False}).start()
        self.addCleanup(mock.patch.stopall)
        conn = banco.conectar()
        try:   # em rota enviada o nucleo guarda o pedido como EM_ROTA
            conn.execute("UPDATE nucleo_pedidos SET status = 'EM_ROTA' WHERE codigo = 'PS-45879'")
            conn.commit()
        finally:
            conn.close()

    def _enviado(self):
        rid = self._rascunho(self.rr.STATUS_ENVIADO)
        conn = self.rr._conectar()
        try:
            conn.execute("UPDATE rascunhos_rota SET vuupt_route_id = 5548772 WHERE id = ?", (rid,))
            conn.commit()
        finally:
            conn.close()
        return rid

    def _retirar(self, servico=None):
        return fechar_pedido.retirar_de_rota_enviada(
            "token", "#PS-45879", servico or {"id": SID, "status": "not_assigned", "route_id": 5548772},
            "virou retirada no galpao via CLIENTE RETIRA", banco.ORIGEM_PIPELINE, self.vuupt)

    def test_rota_do_planejamento_nucleo_primeiro_depois_rota_depois_vuupt(self):
        rid = self._enviado()
        ordem = []
        self.preparar.side_effect = lambda *a: (ordem.append(("rota", pedidos.buscar_pedido("PS-45879")["status"])),
                                                {"ok": True})[1]
        self.vuupt.cancelar_servico_oficial.side_effect = lambda sid: ordem.append(("vuupt", sid))
        r = self._retirar()
        self.assertTrue(r["ok"], r)
        self.assertEqual(ordem, [("rota", "RETIRADA"), ("vuupt", SID)])   # o nucleo ja tinha decidido
        self.preparar.assert_called_once_with(rid, SID, "token")
        self.assertEqual((r["rota"], r["motorista"], r["rota_cancelada"]), ("Planejamento - #4", "Clayson", False))
        self.assertEqual(pedidos.buscar_pedido("PS-45879")["status"], "RETIRADA")

    def test_rota_sem_rascunho_sai_pela_edicao_da_rota(self):
        r = self._retirar()
        self.assertTrue(r["ok"], r)
        self.tirar.assert_called_once_with("token", 5548772, SID)
        self.preparar.assert_not_called()
        self.vuupt.cancelar_servico_oficial.assert_called_once_with(SID)

    def test_unico_pedido_da_rota_cancela_a_rota(self):
        self._enviado()
        self.ler.return_value = dict(self.ROTA_VIVA, servicos=[self.ROTA_VIVA["servicos"][0]])
        self.assertTrue(self._retirar()["rota_cancelada"])

    def test_rota_iniciada_nao_e_mexida(self):
        self._enviado()
        self.ler.return_value = dict(self.ROTA_VIVA, status="started")
        r = self._retirar()
        self.assertFalse(r["ok"])
        self.assertIn("iniciada", r["erro"])
        self.preparar.assert_not_called()
        self.vuupt.cancelar_servico_oficial.assert_not_called()
        self.assertEqual(pedidos.buscar_pedido("PS-45879")["status"], "EM_ROTA")   # a carga pode estar no carro

    def test_vuupt_nao_liberou_a_parada_nao_cancela_o_servico(self):
        self._enviado()
        self.preparar.return_value = {"ok": False, "erro": "429 Too Many Requests"}
        r = self._retirar()
        self.assertFalse(r["ok"])
        self.assertIn("429", r["erro"])
        self.vuupt.cancelar_servico_oficial.assert_not_called()

    def test_falha_so_no_cancelamento_e_aviso_nao_erro(self):
        self._enviado()
        self.vuupt.cancelar_servico_oficial.side_effect = RuntimeError("500")
        r = self._retirar()
        self.assertTrue(r["ok"])
        self.assertIn("não foi cancelado", r["aviso"])

    def test_sem_rota_conhecida_devolve_o_motivo(self):
        r = self._retirar({"id": SID, "status": "not_assigned", "route_id": None})
        self.assertFalse(r["ok"])
        self.assertIn("rota", r["erro"])
        self.ler.assert_not_called()


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Lancar a entrada Cross cria o pedido de saida (PS) ligado (spec
docs/superpowers/specs/2026-12-18-cross-via-pedido-entrada-design.md, Task 6).
Sem rede: Stokki (bloqueados), area e gravacao do destinatario ficam simulados.

    py -3.11 -m unittest portal_cliente.test_cross_lancamento -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import envio_pedidos as ep  # noqa: E402
import entradas  # noqa: E402
import cross_lancamento  # noqa: E402
from nucleo import cross_entrada  # noqa: E402
from test_entradas import (AMANHA, BasePortal, CHAVE_ON, CNPJ, FL, OUTRO_DEST, xml_remessa)  # noqa: E402


class TestCrossLancamento(BasePortal):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict("os.environ", {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}),
                  mock.patch("stokki.clientes_situacao.bloqueados_ao_vivo", return_value=set()),
                  mock.patch.object(ep, "classificar_area_envio", return_value=None),
                  mock.patch.object(ep, "gravar_destinatario"),
                  mock.patch.object(entradas.fe, "fluxos_do_embarcador", return_value={
                      "fluxos": ["cross"], "codigo_xd": "XD-CLIENTE", "erro_xd": None})):
            p.start()
            self.addCleanup(p.stop)
        self.config = {**FL, **CHAVE_ON}
        self.ctx = {"regra_xml": "nenhuma", "sender_id": 1}

    def _item(self, nf="41221", **extra):
        token = ep.guardar_temporario(xml_remessa(nf=nf, dest=OUTRO_DEST))
        return {"token": token, "data_prevista": AMANHA, "horario_inicio": "08:00", "horario_fim": "17:00", **extra}

    def _n(self, tabela):
        return self.conn.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]

    def test_cria_envio_cross_e_entrada_ligados(self):
        r = cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.assertEqual(set(r) >= {"entrada_id", "envio_id"}, True)
        self.assertEqual(self.conn.execute("SELECT envio_id, fluxo FROM portal_entradas WHERE id = ?",
                                           (r["entrada_id"],)).fetchone()[:], (r["envio_id"], "cross"))
        env = self.conn.execute("SELECT fluxo, status, numero_nf FROM portal_envios WHERE id = ?", (r["envio_id"],)).fetchone()
        self.assertEqual((env["fluxo"], env["status"], env["numero_nf"]), ("cross", ep.STATUS_NA_FILA, "41221"))

    def test_envio_recusado_recusa_entrada(self):
        with mock.patch.object(ep, "confirmar_envios", side_effect=ep.ErroEnvio("NF 41221: fora da área")):
            with self.assertRaises(ep.ErroEnvio) as c:
                cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.assertIn("fora da área", str(c.exception))
        self.assertEqual((self._n("portal_entradas"), self._n("portal_envios")), (0, 0))

    def test_nf_ja_enviada_recusa(self):
        ep.confirmar_envios(self.conn, CNPJ, [self._item()], "cliente", self.config, "nenhuma", fluxos_disponiveis=["cross"])
        with self.assertRaises(ep.ErroEnvio) as c:
            cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.assertIn("já foi enviada", str(c.exception))
        self.assertEqual((self._n("portal_entradas"), self._n("portal_envios")), (0, 1))

    def test_entrada_recusada_nem_cria_envio(self):
        # validar_entrada recusa (XML ausente do XD) antes de qualquer escrita
        with mock.patch.object(entradas.fe, "fluxos_do_embarcador",
                               return_value={"fluxos": ["cross"], "codigo_xd": None, "erro_xd": "sem XD"}):
            with self.assertRaises(ep.ErroEnvio):
                cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.assertEqual((self._n("portal_entradas"), self._n("portal_envios")), (0, 0))

    def test_entrada_falha_depois_do_envio_apaga_o_envio(self):
        with mock.patch.object(entradas, "confirmar_entradas", side_effect=ep.ErroEnvio("a data já passou")):
            with self.assertRaises(ep.ErroEnvio):
                cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.assertEqual((self._n("portal_entradas"), self._n("portal_envios")), (0, 0))

    def test_xd_ausente_chama_o_aviso_uma_vez(self):
        avisos = []
        with mock.patch.object(entradas.fe, "fluxos_do_embarcador",
                               return_value={"fluxos": ["cross"], "codigo_xd": None, "erro_xd": "sem XD"}):
            for _ in range(2):
                with self.assertRaises(ep.ErroEnvio):
                    cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx,
                                               ao_avisar_xd=avisos.append)
        self.assertEqual(avisos, [{"cnpj": CNPJ, "erro": "sem XD"}])   # 1x por dia

    def test_cancelar_entrada_cross_cancela_envio(self):
        r = cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.conn.execute("UPDATE portal_envios SET codigo_pedido = '#PS-10' WHERE id = ?", (r["envio_id"],))
        self.conn.commit()
        self.assertEqual(cross_entrada.codigos_aguardando_chegada(self.conn), {"PS-10"})
        entrada = entradas.buscar_entrada(self.conn, r["entrada_id"], CNPJ)
        res = entradas.cancelar_entrada(self.conn, entrada, "cliente", {"cnpj": CNPJ}, self.config, motivo="desisti")
        self.assertTrue(res["aplicado"])
        self.assertEqual(self.conn.execute("SELECT status FROM portal_envios WHERE id = ?", (r["envio_id"],)).fetchone()[0],
                         ep.STATUS_CANCELADO)
        self.assertEqual(self.conn.execute("SELECT tipo, status FROM portal_solicitacoes WHERE envio_id = ?",
                                           (r["envio_id"],)).fetchone()[:], ("cancelar", "CONCLUIDA"))
        self.assertEqual(cross_entrada.codigos_aguardando_chegada(self.conn), set())

    def test_cancelar_entrada_cross_com_pedido_criado_vai_pro_cancelamento_do_portal(self):
        r = cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.conn.execute("UPDATE portal_envios SET status = ? WHERE id = ?", (ep.STATUS_CRIADO, r["envio_id"]))
        self.conn.commit()
        entrada = entradas.buscar_entrada(self.conn, r["entrada_id"], CNPJ)
        entradas.cancelar_entrada(self.conn, entrada, "cliente", {"cnpj": CNPJ}, self.config)
        self.assertEqual(self.conn.execute("SELECT status FROM portal_envios WHERE id = ?", (r["envio_id"],)).fetchone()[0],
                         ep.STATUS_CANCELANDO)   # o worker cancela na Vuupt/Stokki

    def test_envio_que_nao_deixa_cancelar_mantem_a_entrada(self):
        r = cross_lancamento.confirmar(self.conn, CNPJ, self._item(), "cliente", self.config, self.ctx)
        self.conn.execute("UPDATE portal_envios SET status = ? WHERE id = ?", (ep.STATUS_ENVIANDO, r["envio_id"]))
        self.conn.commit()
        entrada = entradas.buscar_entrada(self.conn, r["entrada_id"], CNPJ)
        with self.assertRaises(ep.ErroEnvio):
            entradas.cancelar_entrada(self.conn, entrada, "cliente", {"cnpj": CNPJ}, self.config)
        self.assertEqual(self.conn.execute("SELECT status FROM portal_entradas WHERE id = ?", (r["entrada_id"],)).fetchone()[0],
                         entradas.STATUS_ANUNCIADO)

    def test_fluxo_do_item_le_a_nota_do_temporario(self):
        self.assertEqual(cross_lancamento.fluxo_do_item(self.conn, CNPJ, self._item(), self.config), "cross")
        fl = {"token": ep.guardar_temporario(xml_remessa(nf="41230"))}
        self.assertEqual(cross_lancamento.fluxo_do_item(self.conn, CNPJ, fl, self.config), "armazenagem")
        self.assertEqual(cross_lancamento.fluxo_do_item(self.conn, CNPJ, self._item(nf="41231"), {}), "armazenagem")  # chave off


if __name__ == "__main__":
    unittest.main()

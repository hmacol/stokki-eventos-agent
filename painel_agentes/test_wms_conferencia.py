# -*- coding: utf-8 -*-
"""
Conferencia cega: o rascunho nao mexe em estoque; so aplicar lanca na DOCA.
Rodar (de dentro de painel_agentes/): py -3.11 -m unittest test_wms_conferencia -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import wms  # noqa: E402
import wms_caixas  # noqa: E402
import wms_conferencia as conf  # noqa: E402
import wms_doca  # noqa: E402
import wms_pedidos  # noqa: E402
import wms_separacao  # noqa: E402
import expedicao_volumes  # noqa: E402
from wms import ErroWMS  # noqa: E402


class TestConferenciaCega(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.conn = wms_doca.conectar(Path(self._tmp.name) / "dados.db")
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, ean, dun, "
            "qtd_por_caixa, unidade, controla_validade, atualizado_em) VALUES (1, 900, '72400017', "
            "'COXINHA FESTA', 'MARIA DOLORES', 48, '724000170000', NULL, 6, 'UN', 1, '2026-09-21 10:00:00')")
        self.conn.execute("INSERT INTO wms_recebimentos (id, id_stokki, codigo, estado, lido_em, atualizado_em) "
                          "VALUES (1, 5001, '#PE-5001', 'ESPERADO', '2026-11-01 10:00:00', '2026-11-01 10:00:00')")
        self.conn.execute("INSERT INTO wms_recebimento_itens (id, recebimento_id, linha, descricao, qtd_embalagem, "
                          "qtd_un, produto_id) VALUES (10, 1, 1, 'COXINHA FESTA', 1, 12, 1)")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _saldo_doca(self):
        wms_doca.garantir_doca(self.conn)
        return wms._saldo_atual(self.conn, "DOC1-P1", 1, "L1", "2027-01-01")

    def _enderecada(self):
        return self.conn.execute("SELECT qtd_enderecada FROM wms_recebimento_itens WHERE id = 10").fetchone()[0]

    def test_registrar_nao_mexe_em_estoque_nem_na_barra(self):
        conf.registrar_quantidade(self.conn, 1, 10, 10, "l1", "2027-01-01", "u1")
        self.assertEqual(self._saldo_doca(), 0)
        self.assertEqual(self._enderecada(), 0)
        self.assertEqual(conf.totais(self.conn, 1)[10]["quantidade"], 10)

    def test_uuid_repetido_nao_soma_duas_vezes(self):
        conf.registrar_quantidade(self.conn, 1, 10, 10, "L1", None, "u1")
        r = conf.registrar_quantidade(self.conn, 1, 10, 10, "L1", None, "u1")
        self.assertTrue(r["duplicado"])
        self.assertEqual(conf.totais(self.conn, 1)[10]["quantidade"], 10)

    def test_resumo_usa_o_rascunho_e_aplicar_lanca_na_doca(self):
        conf.registrar_quantidade(self.conn, 1, 10, 10, "L1", "2027-01-01", "u1")
        res = wms_pedidos.resumo_encerramento(self.conn, 1, conf.totais(self.conn, 1))
        self.assertEqual((res["linhas"][0]["recebido"], res["linhas"][0]["situacao"]), (10.0, "FALTA"))
        self.assertEqual(conf.aplicar(self.conn, 1), 1)
        self.assertEqual(self._saldo_doca(), 10)
        self.assertEqual(self._enderecada(), 10)
        self.assertEqual(conf.totais(self.conn, 1), {})
        self.assertEqual(conf.aplicar(self.conn, 1), 0)   # nada a lancar de novo

    def test_recontagem_limpa_so_a_linha(self):
        conf.registrar_quantidade(self.conn, 1, 10, 9, "L1", None, "u1")
        conf.limpar_item(self.conn, 1, 10)
        self.assertEqual(conf.totais(self.conn, 1), {})
        conf.registrar_quantidade(self.conn, 1, 10, 12, "L1", None, "u2")
        self.assertEqual(conf.totais(self.conn, 1)[10]["quantidade"], 12)

    def test_quantidade_invalida_e_recebimento_encerrado(self):
        with self.assertRaises(ErroWMS):
            conf.registrar_quantidade(self.conn, 1, 10, 0, "", None, "u1")
        self.conn.execute("UPDATE wms_recebimentos SET estado = 'ENDERECADO' WHERE id = 1")
        self.conn.commit()
        with self.assertRaises(ErroWMS):
            conf.registrar_quantidade(self.conn, 1, 10, 5, "", None, "u1")

    def test_caixa_registrada_so_vira_estoque_ao_aplicar(self):
        cria = wms_caixas.criar_caixas(self.conn, produto_id=1, lote="L1", validade="2027-01-01",
                                       qtd_un=6, quantidade=2)
        s1, s2 = cria["seriais"][0], cria["seriais"][1]
        r = conf.registrar_caixa(self.conn, 1, 10, s1)
        self.assertFalse(r["duplicado"])
        self.assertTrue(conf.registrar_caixa(self.conn, 1, 10, s1)["duplicado"])   # bipe repetido nao soma
        conf.registrar_caixa(self.conn, 1, 10, s2)
        self.assertEqual(conf.totais(self.conn, 1)[10], {"quantidade": 12.0, "caixas": 2})
        self.assertEqual(wms_caixas.obter_caixa(self.conn, s1)["situacao"], "IMPRESSA")
        self.assertEqual(self._saldo_doca(), 0)
        conf.aplicar(self.conn, 1)
        self.assertEqual(wms_caixas.obter_caixa(self.conn, s1)["situacao"], "EM_ESTOQUE")
        self.assertEqual(self._saldo_doca(), 12)
        self.assertEqual(self._enderecada(), 12)

    def test_caixa_de_outro_produto_e_recusada(self):
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, ean, dun, "
            "qtd_por_caixa, unidade, controla_validade, atualizado_em) VALUES (2, 901, 'X', 'OUTRO', 'MD', 48, "
            "'1', NULL, 6, 'UN', 1, '2026-09-21 10:00:00')")
        self.conn.commit()
        s = wms_caixas.criar_caixas(self.conn, produto_id=2, lote="L1", validade="2027-01-01", qtd_un=6, quantidade=1)["seriais"][0]
        with self.assertRaises(ErroWMS):
            conf.registrar_caixa(self.conn, 1, 10, s)


if __name__ == "__main__":
    unittest.main()


class TestFinalizarCross(unittest.TestCase):
    """Conferencia de recebimento Cross: sem DOCA, etiqueta os volumes contados, marca conferido."""

    def setUp(self):
        from unittest import mock
        from nucleo import cross_entrada
        self.ce = cross_entrada
        self._tmp = tempfile.TemporaryDirectory()
        self.conn = wms_separacao.conectar(Path(self._tmp.name) / "dados.db")
        expedicao_volumes.garantir_tabela(self.conn)
        self.conn.execute(
            "INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, ean, dun, "
            "qtd_por_caixa, unidade, controla_validade, atualizado_em) VALUES (1, 900, 'XD1', "
            "'Volumes Cross', 'CLIENTE X', 48, '1', NULL, 1, 'VOL', 0, '2026-09-21 10:00:00')")
        self.conn.execute("INSERT INTO wms_recebimentos (id, id_stokki, codigo, estado, lido_em, atualizado_em) "
                          "VALUES (1, 5001, '#PE-5001', 'ESPERADO', '2026-11-01 10:00:00', '2026-11-01 10:00:00')")
        self.conn.execute("INSERT INTO wms_recebimento_itens (id, recebimento_id, linha, descricao, qtd_embalagem, "
                          "qtd_un, produto_id) VALUES (10, 1, 1, 'Volumes Cross', 1, 5, 1)")
        self.conn.execute("CREATE TABLE portal_envios (id INTEGER PRIMARY KEY, codigo_pedido TEXT, id_stokki INTEGER)")
        self.conn.execute("CREATE TABLE portal_entradas (id INTEGER PRIMARY KEY, status TEXT, volumes INTEGER, "
                          "wms_recebimento_id INTEGER)")
        cross_entrada.garantir_colunas(self.conn)
        self.conn.execute("INSERT INTO portal_envios VALUES (1, '#PS-77', 77)")
        self.conn.execute("INSERT INTO portal_entradas (id, status, volumes, wms_recebimento_id, fluxo, envio_id) "
                          "VALUES (1, 'CHEGOU', 5, 1, 'cross', 1)")
        self.conn.commit()
        p = mock.patch("expedicao_volumes.completar_pelo_stokki", lambda *a, **k: None)
        p.start()
        self.addCleanup(p.stop)
        self.enviados = []

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _enviar(self, destinos, assunto, corpo, cfg, **k):
        self.enviados.append((destinos, assunto, corpo))
        return True

    def _contar(self, qtd):
        conf.registrar_quantidade(self.conn, 1, 10, qtd, "", None, "u1")

    def _entradas_doca(self):
        return self.conn.execute("SELECT COUNT(*) FROM wms_movimentos WHERE tipo = 'ENTRADA'").fetchone()[0]

    def _estado(self):
        return self.conn.execute("SELECT estado FROM wms_recebimentos WHERE id = 1").fetchone()[0]

    def _encerrar(self, qtd=None):
        """O que a rota faz: aplicar + encerrar + finalizar_cross (volumes lidos antes de aplicar)."""
        volumes = conf.volumes_do_rascunho(self.conn, 1)
        conf.aplicar(self.conn, 1)
        try:
            wms_pedidos.encerrar_recebimento(self.conn, 1, "")
        except ErroWMS:
            pass   # repeticao: ja encerrado (a rota trata como sucesso)
        return conf.finalizar_cross(self.conn, 1, volumes, None, {}, enviar=self._enviar)

    def test_aplicar_cross_nao_lanca_na_doca(self):
        self._contar(5)
        self.assertEqual(conf.aplicar(self.conn, 1), 1)
        self.assertEqual(self._entradas_doca(), 0)
        self.assertEqual(self.conn.execute("SELECT qtd_enderecada FROM wms_recebimento_itens WHERE id = 10").fetchone()[0], 5)
        self.assertEqual(conf.totais(self.conn, 1), {})

    def test_encerrar_cross_com_contagem_igual_fica_enderecado(self):
        self._contar(5)
        r = self._encerrar()
        self.assertEqual(self._estado(), "ENDERECADO")
        self.assertEqual(r["volumes_contados"], 5)
        self.assertEqual(self.conn.execute("SELECT volumes_contados FROM portal_entradas").fetchone()[0], 5)
        self.assertIsNotNone(self.conn.execute("SELECT conferido_em FROM portal_entradas").fetchone()[0])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_volumes WHERE codigo = 'PS-77' "
                                           "AND anulado_em IS NULL").fetchone()[0], 5)
        self.assertEqual(self.enviados, [])   # contagem igual a NF: ninguem avisado

    def test_marcar_conferido_idempotente(self):
        a = self.ce.marcar_conferido(self.conn, 1, 5)
        self.assertEqual({k: a[k] for k in ("entrada_id", "codigo_pedido", "volumes_nf", "volumes_contados")},
                         {"entrada_id": 1, "codigo_pedido": "#PS-77", "volumes_nf": 5, "volumes_contados": 5})
        em = self.conn.execute("SELECT conferido_em FROM portal_entradas").fetchone()[0]
        b = self.ce.marcar_conferido(self.conn, 1, 9)   # segunda chamada nao regrava
        self.assertEqual(b["volumes_contados"], 5)
        self.assertEqual(tuple(self.conn.execute("SELECT conferido_em, volumes_contados FROM portal_entradas").fetchone()),
                         (em, 5))
        self.assertIsNone(self.ce.marcar_conferido(self.conn, 99, 5))   # nao e Cross

    def test_encerrar_duas_vezes_etiqueta_uma_vez(self):
        self._contar(5)
        self._encerrar()
        antes = self.conn.execute("SELECT COUNT(*) FROM wms_fila_impressao").fetchone()[0]
        self._encerrar()   # resposta perdida, operador aperta de novo (rascunho ja vazio)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM wms_fila_impressao").fetchone()[0], antes)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_volumes WHERE codigo = 'PS-77' "
                                           "AND anulado_em IS NULL").fetchone()[0], 5)

    def test_contagem_diferente_avisa_escritorio_sem_relatorio_ao_cliente(self):
        self._contar(4)
        r = self._encerrar()
        self.assertEqual(r["volumes_contados"], 4)
        self.assertEqual(len(self.enviados), 1)
        destinos, assunto, corpo = self.enviados[0]
        self.assertEqual(destinos, ["entregas@freshlogbr.com"])
        self.assertIn("PS-77", assunto)
        self.assertIn("4", corpo)
        self.assertIn("5", corpo)
        self.assertEqual(self._estado(), "DIVERGENCIA")   # o relatorio de faltas ao cliente fica a cargo da rota (pulado p/ Cross)

    def test_falha_do_etiquetar_e_recuperada_no_segundo_encerrar(self):
        from unittest import mock
        self._contar(4)
        with mock.patch("expedicao_volumes.etiquetar", side_effect=RuntimeError("impressao fora")):
            with self.assertRaises(RuntimeError):
                self._encerrar()
        linha = self.conn.execute("SELECT conferido_em, volumes_contados FROM portal_entradas").fetchone()
        self.assertEqual(tuple(linha), (None, 4))   # nao ficou conferido sem etiqueta; contagem guardada
        self.assertEqual(self.enviados, [])
        r = self._encerrar()   # segundo encerrar: rascunho vazio, usa a contagem guardada
        self.assertEqual(r["volumes_contados"], 4)
        self.assertIsNotNone(self.conn.execute("SELECT conferido_em FROM portal_entradas").fetchone()[0])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_volumes WHERE codigo = 'PS-77' "
                                           "AND anulado_em IS NULL").fetchone()[0], 4)
        self.assertEqual(len(self.enviados), 1)   # aviso interno (4 != 5) uma vez so
        self._encerrar()
        self.assertEqual(len(self.enviados), 1)

    def test_marcar_conferido_concorrente_so_uma_primeira_vez(self):
        from unittest import mock
        real = self.ce.situacao_conferencia
        antiga = real(self.conn, 1)   # os dois encerrares leram "ainda nao conferido"
        a = self.ce.marcar_conferido(self.conn, 1, 5)
        with mock.patch.object(self.ce, "situacao_conferencia", side_effect=[antiga, real(self.conn, 1)]):
            b = self.ce.marcar_conferido(self.conn, 1, 5)
        self.assertTrue(a["primeira_vez"])
        self.assertFalse(b["primeira_vez"])   # UPDATE ... WHERE conferido_em IS NULL afetou 0 linhas

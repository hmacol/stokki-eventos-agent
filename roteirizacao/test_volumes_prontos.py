# -*- coding: utf-8 -*-
"""
Modo --prontos do atualizar_volumes_conferidos.py: le o total conferido dos pedidos que
estao em "aguardando transportador" na Stokki e ainda nao tem leitura (sugestao de caixas
da etiqueta de volume, 28/11).
Rodar (da raiz):  py -3.11 -m unittest roteirizacao.test_volumes_prontos
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import atualizar_volumes_conferidos as avc  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory()
        self.addCleanup(self.pasta.cleanup)
        self.db = Path(self.pasta.name) / "t.db"
        self.db_vazio = Path(self.pasta.name) / "vazio.db"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE vigia_stokki_abertos (codigo TEXT PRIMARY KEY, id_stokki INTEGER, embarcador TEXT, "
                    "status_stokki TEXT, fonte TEXT, primeira_vez_em TEXT, ultima_vez_em TEXT)")
        con.executemany("INSERT INTO vigia_stokki_abertos VALUES (?,?,?,?,?,?,?)", [
            ("PS-1", 1, "A", "Waiting for Carrier", "prioritario", "2026-11-28 09:00:00", "x"),   # ja lido
            ("PS-2", 2, "A", "Waiting for Carrier", "prioritario", "2026-11-28 10:00:00", "x"),
            ("PS-3", 3, "A", "Ready to Pack", "em_separacao", "2026-11-28 11:00:00", "x"),        # em conferencia
            ("PS-4", 4, "A", "Waiting for Carrier", "prioritario", "2026-11-28 12:00:00", "x"),
            ("PS-5", None, "A", "Waiting for Carrier", "prioritario", "2026-11-28 13:00:00", "x")])  # sem id
        con.commit()
        con.close()
        avc.gravar(1, 3, "nfe", self.db)


class TestProntosSemLeitura(Base):
    def test_so_pronto_sem_leitura_mais_novo_primeiro(self):
        self.assertEqual(avc.ids_prontos_sem_leitura(self.db), [4, 2])
        self.assertEqual(avc.ids_prontos_sem_leitura(self.db, limite=1), [4])

    def test_sem_as_tabelas_devolve_vazio(self):
        self.assertEqual(avc.ids_prontos_sem_leitura(self.db_vazio), [])

    def test_modo_prontos_le_e_grava(self):
        detalhe = {"quantidade_volumes": 6, "fonte_volumes": "conferencia"}
        with patch("stokki.pedidos.obter_detalhe", return_value=detalhe) as lido:
            self.assertEqual(avc.main_prontos(self.db, sessao=object(), limite=80), 0)
        self.assertEqual(sorted(c.args[1] for c in lido.call_args_list), [2, 4])
        self.assertEqual(avc.carregar({1, 2, 4}, self.db),
                         {1: (3, "nfe"), 2: (6, "conferencia"), 4: (6, "conferencia")})   # o 1 nao foi relido
        self.assertEqual(avc.ids_prontos_sem_leitura(self.db), [])

    def test_stokki_fora_sai_com_erro_e_nada_pra_ler_sai_bem(self):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO vigia_stokki_abertos VALUES "
                    "('PS-6', 6, 'A', 'Waiting for Carrier', 'prioritario', '2026-11-28 14:00:00', 'x')")
        con.commit()
        con.close()
        with patch("stokki.pedidos.obter_detalhe", side_effect=RuntimeError("500")):
            self.assertEqual(avc.main_prontos(self.db, sessao=object(), limite=80), 1)   # 3 de 3 falharam
        with patch("stokki.pedidos.obter_detalhe", side_effect=AssertionError("nao era pra ler")):
            self.assertEqual(avc.main_prontos(self.db_vazio, sessao=object(), limite=80), 0)

    def test_um_ou_dois_pedidos_com_erro_nao_disparam_o_alerta_de_falha(self):
        # revisao final: de hora em hora sao 1 a 3 pedidos; um pedido que da erro sempre (e por isso
        # e relido toda rodada) viraria "falhou tudo" e alerta de falha a cada hora
        with patch("stokki.pedidos.obter_detalhe", side_effect=RuntimeError("500")):
            self.assertEqual(avc.main_prontos(self.db, sessao=object(), limite=80), 0)   # 2 de 2
            self.assertEqual(avc.main_prontos(self.db, sessao=object(), limite=1), 0)    # 1 de 1


class CompletarDestinos(unittest.TestCase):
    """08/12 (PS-46224): etiqueta saiu sem destinatario porque a Stokki estava ocupada na bipagem."""

    def test_pedido_etiquetado_sem_destino_e_completado_no_lote(self):
        with tempfile.TemporaryDirectory() as pasta:
            db = Path(pasta) / "t.db"
            sys.path.insert(0, str(Path(__file__).parent.parent / "painel_agentes"))
            import expedicao_volumes as ev
            con = sqlite3.connect(db)
            ev.garantir_tabela(con)
            con.execute("CREATE TABLE vigia_stokki_abertos (codigo TEXT, id_stokki INTEGER, embarcador TEXT, "
                        "status_stokki TEXT)")
            con.execute("INSERT INTO vigia_stokki_abertos VALUES ('PS-9', 9, 'A', 'Waiting for Carrier')")
            con.execute("INSERT INTO expedicao_volumes (id_caixa, codigo, numero, total, criado_em) "
                        "VALUES ('X','PS-9',1,1,datetime('now','localtime'))")
            con.commit()
            self.assertEqual(avc.codigos_etiquetados_sem_destino(db), ["PS-9"])
            detalhe = {"destino": {"nome": "LOJA X"}, "transportadora": {"nome": "J3 FLEX"}}
            with patch("stokki.pedidos.obter_detalhe", return_value=detalhe):
                self.assertEqual(avc.completar_destinos(object(), db), 1)
            self.assertEqual(con.execute("SELECT destinatario FROM expedicao_pedido_stokki").fetchone()[0], "LOJA X")
            self.assertEqual(avc.codigos_etiquetados_sem_destino(db), [])
            con.close()


class TestAplicarCaixas(Base):
    """14/12 (PS-46676): caixas do planejamento = volumes da Stokki x fator, sem passar pela Vuupt."""

    def setUp(self):
        super().setUp()
        con = sqlite3.connect(self.db)
        con.executescript("""
            CREATE TABLE nucleo_pedidos (codigo TEXT PRIMARY KEY, sender_id INTEGER, caixas INTEGER, status TEXT,
                                         excluido_em TEXT, atualizado_em TEXT);
            CREATE TABLE interno (sender_id INTEGER, fator_ponderado REAL);
            CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, status TEXT);
            CREATE TABLE rascunhos_parada (rascunho_id INTEGER, codigo TEXT, volume_caixas INTEGER);
            INSERT INTO interno VALUES (11, 1.5), (12, NULL);
            INSERT INTO nucleo_pedidos VALUES ('PS-2', 11, 2, 'ABERTO', NULL, 'x'), ('PS-2-R1', 11, 2, 'EM_ROTA', NULL, 'x'),
                ('PS-20', 11, 2, 'ABERTO', NULL, 'x'), ('PS-4', 12, 1, 'ABERTO', NULL, 'x'),
                ('PS-7', 99, 3, 'ABERTO', NULL, 'x'), ('PS-8', 11, 2, 'ENTREGUE', NULL, 'x');
            INSERT INTO rascunhos_rota VALUES (1, 'RASCUNHO'), (2, 'ENVIADO');
            INSERT INTO rascunhos_parada VALUES (1, '#PS-2', 2), (2, '#PS-2', 2), (1, '#PS-20', 2);
        """)
        con.commit()
        con.close()

    def _caixas(self):
        con = sqlite3.connect(self.db)
        try:
            return (dict(con.execute("SELECT codigo, caixas FROM nucleo_pedidos")),
                    con.execute("SELECT rascunho_id, codigo, volume_caixas FROM rascunhos_parada ORDER BY 1, 2").fetchall())
        finally:
            con.close()

    def test_grava_no_nucleo_e_no_rascunho_vivo(self):
        self.assertEqual(avc.aplicar_caixas(2, 10, self.db), 3)   # PS-2, PS-2-R1 e a parada do rascunho 1
        pedidos, paradas = self._caixas()
        self.assertEqual((pedidos["PS-2"], pedidos["PS-2-R1"], pedidos["PS-20"]), (15, 15, 2))   # PS-20 nao e o PS-2
        self.assertEqual(paradas, [(1, "#PS-2", 15), (1, "#PS-20", 2), (2, "#PS-2", 2)])        # rota enviada fica
        self.assertEqual(avc.aplicar_caixas(2, 10, self.db), 0)                                  # nada a mudar

    def test_fator_vazio_vale_1_e_sem_embarcador_ou_fechado_fica(self):
        self.assertEqual(avc.aplicar_caixas(4, 6, self.db), 1)
        self.assertEqual(avc.aplicar_caixas(7, 6, self.db), 0)   # sender 99 sem linha em interno
        self.assertEqual(avc.aplicar_caixas(8, 6, self.db), 0)   # ENTREGUE
        pedidos, _ = self._caixas()
        self.assertEqual((pedidos["PS-4"], pedidos["PS-7"], pedidos["PS-8"]), (6, 3, 2))

    def test_sem_as_tabelas_nao_derruba(self):
        self.assertEqual(avc.aplicar_caixas(2, 10, self.db_vazio), 0)

    def test_leitura_aplica_as_caixas(self):
        detalhe = {"quantidade_volumes": 10, "fonte_volumes": "conferencia"}
        with patch("stokki.pedidos.obter_detalhe", return_value=detalhe):
            avc.atualizar(object(), [2], self.db)
        self.assertEqual(self._caixas()[0]["PS-2"], 15)


if __name__ == "__main__":
    unittest.main()

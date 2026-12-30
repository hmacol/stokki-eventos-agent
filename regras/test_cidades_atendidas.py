# -*- coding: utf-8 -*-
"""py -3.11 -m unittest regras.test_cidades_atendidas"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ / "roteirizacao"))

from regras import cidades_atendidas as ca  # noqa: E402
import notificar_area_nao_atendida as area  # noqa: E402
import regioes_dia_fixo as rdf  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.db = Path(pasta.name) / "dados.db"
        p = mock.patch.object(ca, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)

    def _sql(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def _classificar(self, endereco, coords):
        return area.classificar_pedido(
            {"address": endereco}, "k", (0.0, 0.0), rdf.extrair_cidade, rdf.extrair_uf, rdf.dia_fixo_da_cidade,
            lambda s, k: coords, lambda a, b, c, d: abs(a - c), 35.0)


PERTO, LONGE = (10.0, 0.0), (90.0, 0.0)     # a distancia falsa e a propria latitude


class TestLista(_Base):
    def test_sem_tabela_vale_a_regra_antiga_e_nada_e_criado(self):
        self.assertIsNone(ca.situacao("Osasco", "SP"))
        self.assertFalse(self.db.exists())
        self.assertIsNone(self._classificar("Rua A, 1, Osasco - SP, 06000-000", PERTO))
        self.assertEqual(self._classificar("Rua A, 1, Atibaia - SP, 12940-000", LONGE), area.TIPO_SP_NAO_ATENDIDO)

    def test_lista_manda_nos_dois_sentidos(self):
        ca.garantir()
        self._sql("INSERT INTO cidades_atendidas (cidade, uf, ativa) VALUES ('Atibaia', 'SP', 1)")
        self._sql("UPDATE cidades_atendidas SET ativa = 0 WHERE cidade = 'Osasco'")
        self.assertIsNone(self._classificar("Rua A, 1, ATIBAIA - SP, 12940-000", LONGE))
        self.assertEqual(self._classificar("Rua A, 1, Osasco - SP, 06000-000", PERTO), area.TIPO_SP_NAO_ATENDIDO)
        # dia fixo desligado na lista tambem deixa de ser atendido
        self._sql("UPDATE cidades_atendidas SET ativa = 0 WHERE cidade = 'Campinas'")
        self.assertEqual(self._classificar("Rua A, 1, Campinas - SP, 13000-000", LONGE), area.TIPO_SP_NAO_ATENDIDO)

    def test_fora_do_estado(self):
        ca.garantir()
        end = "Rua A, 1, Extrema - MG, 37640-000"
        self.assertEqual(self._classificar(end, LONGE), area.TIPO_FORA_SP)
        self._sql("INSERT INTO cidades_atendidas (cidade, uf, ativa) VALUES ('Extrema', 'MG', 1)")
        self.assertIsNone(self._classificar(end, LONGE))

    def test_sem_cidade_no_endereco_usa_a_regra_antiga(self):
        ca.garantir()
        self.assertIsNone(self._classificar("Galpao sem padrao", PERTO))
        # numero da rua lido como cidade (visto na producao): nao e cidade
        self.assertIsNone(self._classificar("Rua A, 125 - SP, 01000-000", PERTO))

    def test_acento_hifen_e_cidade_truncada(self):
        ca.garantir()
        for nome in ("SAO BERNARDO DO CAMPO", "Biritiba-Mirim", "SAO JOSE DOS CA"):
            self.assertTrue(ca.situacao(nome, "SP"), nome)
        self.assertFalse(ca.situacao("SAO JOSE", "SP"))

    def test_carga_inicial_cobre_dias_fixos_e_nao_volta_depois(self):
        ca.garantir()
        cidades = [c for r in rdf.REGIOES for c in r["cidades"]] + [e["cidade"] for e in rdf.ENDERECOS_DIA_FIXO]
        for nome in cidades:
            self.assertTrue(ca.situacao(nome, "SP"), nome)
        self._sql("DELETE FROM cidades_atendidas WHERE cidade = 'Osasco'")
        ca.garantir()
        self.assertFalse(ca.situacao("Osasco", "SP"))

    def test_lista_vazia_volta_a_regra_antiga(self):
        ca.garantir()
        self._sql("DELETE FROM cidades_atendidas")
        self.assertIsNone(ca.situacao("Osasco", "SP"))


if __name__ == "__main__":
    unittest.main()

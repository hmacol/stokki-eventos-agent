# -*- coding: utf-8 -*-
"""
Testes das leituras da tela "Entregas na data", num banco temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_consulta -v
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import banco
from agente_logistica.consulta import contar, indicador, listar, ultima_apuracao


class TestConsulta(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = banco.conectar(Path(tmp.name) / "t.db")
        self.addCleanup(self.conn.close)

        # inseridos fora de ordem de proposito
        self._situacao("PS-N1", "NO_PRAZO", "2026-11-21", destinatario="Mercado X Centro", embarcador="Emb Bravo")
        self._situacao("PS-R2", "EM_RISCO", "2026-11-23", embarcador="Emb Bravo", regiao="Santos")
        self._situacao("PS-S", "SEM_DATA", None)
        self._situacao("PS-R1", "EM_RISCO", "2026-11-22", ativo="PS-R1-R2")
        self._situacao("PS-R-SENSIVEL", "EM_RISCO", "2026-11-25", sensivel=1, destinatario="JOSÉ 100% Natural")
        self._situacao("PS-N2", "NO_PRAZO", "2026-11-22")
        self._situacao("PS-A", "ATRASADO", "2026-11-19", atualizado="2026-11-20 10:15:00")
        self._devida("PS-A", "2026-11-17", retroativa=1)

        # janela do indicador para hoje = 20/11: de 13/11 a 19/11
        self._devida("PS-E1", "2026-11-13")
        self._desfecho("PS-E1", "ENTREGUE", 1, 1)
        self._devida("PS-E2", "2026-11-19")
        self._desfecho("PS-E2", "ENTREGUE", 1, 1)
        self._devida("PS-E3", "2026-11-16")
        self._desfecho("PS-E3", "ENTREGUE", 0, 1)
        self._devida("PS-ABERTO", "2026-11-18")
        for base, desfecho in (("PS-CANC", "CANCELADO"), ("PS-RET", "RETIRADO"), ("PS-SR", "SEM_REGISTRO")):
            self._devida(base, "2026-11-16")
            self._desfecho(base, desfecho, None, None)
        self._devida("PS-RETRO", "2026-11-16", retroativa=1)
        self._desfecho("PS-RETRO", "ENTREGUE", 1, 1)
        self._devida("PS-VELHO", "2026-11-12")
        self._devida("PS-HOJE", "2026-11-20")
        self._devida("PS-SEM", None)

    def _situacao(self, base, situacao, vigente, sensivel=0, destinatario="Padaria", embarcador="Emb Alfa",
                  regiao="Grande SP", ativo=None, atualizado="2026-11-20 10:00:00"):
        with self.conn:
            self.conn.execute(
                "INSERT INTO agente_situacoes (codigo_base, codigo_ativo, situacao, data_vigente, sensivel, "
                "embarcador_nome, destinatario_nome, regiao, desde, atualizado_em) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (base, ativo or base, situacao, vigente, sensivel, embarcador, destinatario, regiao,
                 atualizado, atualizado))

    def _devida(self, base, original, retroativa=0, vigente=None):
        with self.conn:
            self.conn.execute(
                "INSERT INTO agente_datas_devidas (codigo_base, data_original, data_vigente, fonte, retroativa, "
                "criado_em, atualizado_em) VALUES (?, ?, ?, 'CLIENTE', ?, ?, ?)",
                (base, original, vigente or original, retroativa, "2026-11-01 00:00:00", "2026-11-01 00:00:00"))

    def _desfecho(self, base, desfecho, na_original, na_vigente):
        with self.conn:
            self.conn.execute(
                "INSERT INTO agente_desfechos (codigo_base, desfecho, na_data_original, na_data_vigente, "
                "fechado_em) VALUES (?, ?, ?, ?, ?)",
                (base, desfecho, na_original, na_vigente, "2026-11-19 18:00:00"))

    def _bases(self, filtros=None):
        return [i["codigo_base"] for i in listar(self.conn, filtros)]

    def test_padrao_lista_atrasados_e_em_risco_nessa_ordem(self):
        self.assertEqual(self._bases(), ["PS-A", "PS-R-SENSIVEL", "PS-R1", "PS-R2"])   # R1 vence antes de R2

    def test_item_traz_situacao_data_original_e_retroativa(self):
        primeiro, segundo = listar(self.conn)[:2]
        self.assertEqual((primeiro["data_original"], primeiro["retroativa"], primeiro["data_vigente"]),
                         ("2026-11-17", 1, "2026-11-19"))
        self.assertEqual((segundo["data_original"], segundo["retroativa"]), (None, None))
        self.assertIsNone(primeiro["entrada_em"])
        self.conn.execute("UPDATE agente_datas_devidas SET entrada_em = '2026-11-12 08:00:00'")
        self.assertEqual(listar(self.conn)[0]["entrada_em"], "2026-11-12 08:00:00")

    def test_filtro_de_situacao_e_so_sensiveis(self):
        self.assertEqual(self._bases({"situacao": "NO_PRAZO"}), ["PS-N1", "PS-N2"])
        self.assertEqual(self._bases({"so_sensiveis": True}), ["PS-R-SENSIVEL"])
        self.assertEqual(self._bases({"situacao": "QUALQUER"}), [])

    def test_filtros_de_embarcador_regiao_e_data(self):
        self.assertEqual(self._bases({"embarcador": "bravo"}), ["PS-R2"])
        self.assertEqual(self._bases({"regiao": "Santos"}), ["PS-R2"])
        self.assertEqual(self._bases({"data": "2026-11-22"}), ["PS-R1"])
        self.assertEqual(self._bases({"data": "2026-11-22' OR '1'='1"}), [])

    def test_filtro_vazio_e_ignorado(self):
        vazios = {"situacao": "", "embarcador": None, "regiao": "", "data": "", "so_sensiveis": False, "q": ""}
        self.assertEqual(self._bases(vazios), self._bases())

    def test_busca_por_destinatario_ignora_maiuscula(self):
        self.assertEqual(len(listar(self.conn, {"q": "mercado x", "situacao": "NO_PRAZO"})), 1)
        self.assertEqual(self._bases({"q": "josé"}), ["PS-R-SENSIVEL"])

    def test_busca_por_codigo_e_texto_literal(self):
        self.assertEqual(self._bases({"q": "r1-r2"}), ["PS-R1"])
        self.assertEqual(self._bases({"q": "100%"}), ["PS-R-SENSIVEL"])
        self.assertEqual(self._bases({"q": "_"}), [])

    def test_contagem(self):
        self.assertEqual(contar(self.conn),
                         {"ATRASADO": 1, "ATRASADO_ANTIGO": 0, "EM_RISCO": 3, "NO_PRAZO": 2, "SEM_DATA": 1,
                          "sensiveis_em_risco": 1})

    def _com_antigos(self):
        self._situacao("PS-ANT1", "ATRASADO", "2026-10-20", sensivel=1)   # 31 dias antes de 20/11
        self._situacao("PS-ANT2", "ATRASADO", "2026-08-04")
        self._situacao("PS-LIMITE", "ATRASADO", "2026-10-21")            # 30 dias: ainda e recente

    def test_atrasado_ha_mais_de_30_dias_fica_na_lista_dos_antigos(self):
        self._com_antigos()
        hoje = date(2026, 11, 20)
        antigos = [i["codigo_base"] for i in listar(self.conn, {"antigos": True}, hoje)]
        recentes = [i["codigo_base"] for i in listar(self.conn, {"antigos": False}, hoje)]
        self.assertEqual(antigos, ["PS-ANT1", "PS-ANT2"])
        self.assertEqual(recentes, ["PS-LIMITE", "PS-A", "PS-R-SENSIVEL", "PS-R1", "PS-R2"])

    def test_sem_pedir_a_separacao_a_lista_traz_todos_os_atrasados(self):
        self._com_antigos()
        self.assertEqual(self._bases({"situacao": "ATRASADO"}), ["PS-ANT1", "PS-ANT2", "PS-LIMITE", "PS-A"])

    def test_antigos_aceitam_os_outros_filtros(self):
        self._com_antigos()
        itens = listar(self.conn, {"antigos": True, "so_sensiveis": True}, date(2026, 11, 20))
        self.assertEqual([i["codigo_base"] for i in itens], ["PS-ANT1"])

    def test_contagem_com_a_data_de_hoje_separa_os_antigos(self):
        self._com_antigos()
        c = contar(self.conn, date(2026, 11, 20))
        self.assertEqual((c["ATRASADO"], c["ATRASADO_ANTIGO"], c["EM_RISCO"]), (2, 2, 3))
        self.assertEqual(contar(self.conn)["ATRASADO"], 4)

    def test_indicador(self):
        # na janela: 2 entregues na data, 1 entregue atrasado na original e em dia na vigente, 1 ainda aberto;
        # ficam fora cancelado, retirado, sem registro, retroativo, 8 dias atras, hoje e sem data
        self.assertEqual(indicador(self.conn, date(2026, 11, 20)),
                         {"base": 4, "base_vigente": 4, "na_original": 2, "na_vigente": 3,
                          "pct_original": 50, "pct_vigente": 75})

    def test_indicador_remarcado_para_o_futuro_nao_entra_na_base_da_vigente(self):
        self._devida("PS-FUTURO", "2026-11-17", vigente="2026-11-30")
        r = indicador(self.conn, date(2026, 11, 20))
        self.assertEqual((r["base"], r["na_original"], r["pct_original"]), (5, 2, 40))
        self.assertEqual((r["base_vigente"], r["na_vigente"], r["pct_vigente"]), (4, 3, 75))

    def test_indicador_remarcado_e_entregue_na_vigente(self):
        # acerto na vigente e falha na original; o segundo so tem a vigente dentro da janela
        for base, original in (("PS-REMARCADO", "2026-11-14"), ("PS-ANTIGO", "2026-11-05")):
            self._devida(base, original, vigente="2026-11-18")
            self._desfecho(base, "ENTREGUE", 0, 1)
        self._devida("PS-CANC2", "2026-11-05", vigente="2026-11-18")
        self._desfecho("PS-CANC2", "CANCELADO", None, None)
        r = indicador(self.conn, date(2026, 11, 20))
        self.assertEqual((r["base"], r["na_original"], r["pct_original"]), (5, 2, 40))
        self.assertEqual((r["base_vigente"], r["na_vigente"], r["pct_vigente"]), (6, 5, 83))

    def test_indicador_sem_base(self):
        self.assertEqual(indicador(self.conn, date(2027, 6, 1)),
                         {"base": 0, "base_vigente": 0, "na_original": 0, "na_vigente": 0,
                          "pct_original": None, "pct_vigente": None})

    def test_ultima_apuracao(self):
        self.assertEqual(ultima_apuracao(self.conn), "2026-11-20 10:15:00")
        with self.conn:
            self.conn.execute("DELETE FROM agente_situacoes")
        self.assertIsNone(ultima_apuracao(self.conn))


if __name__ == "__main__":
    unittest.main()

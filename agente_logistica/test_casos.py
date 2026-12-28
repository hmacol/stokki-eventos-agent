# -*- coding: utf-8 -*-
"""
Testes do caso por pedido em risco, num banco temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_casos -v
"""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import banco, casos

AGORA = datetime(2026, 11, 10, 9, 0)
LIGADO = datetime(2026, 11, 9, 8, 0)
HOJE = AGORA.date()
NOVO = "2026-11-10 08:00:00"      # situacao que comecou depois de ligar os casos
PASSIVO = "2026-11-09 08:00:00"   # ja estava assim quando os casos foram ligados


class TestCasos(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = banco.conectar(Path(tmp.name) / "t.db")
        self.addCleanup(self.conn.close)

    def _situacao(self, base, situacao, marco=None, desde=NOVO, sensivel=0, data_vigente="2026-11-10",
                  insucesso_em=None, motivo="sem rota"):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO agente_situacoes (codigo_base, situacao, marco, motivo, data_vigente, "
                "sensivel, insucesso_em, desde, atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (base, situacao, marco, motivo, data_vigente, sensivel, insucesso_em, desde, desde))

    def _desfecho(self, base, desfecho, na_vigente=None):
        """Como a apuracao: grava o desfecho e apaga a linha da situacao."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO agente_desfechos (codigo_base, desfecho, na_data_vigente, fechado_em) "
                "VALUES (?, ?, ?, ?)", (base, desfecho, na_vigente, NOVO))
            self.conn.execute("DELETE FROM agente_situacoes WHERE codigo_base = ?", (base,))

    def _sincronizar(self, **kwargs):
        return casos.sincronizar(self.conn, AGORA, LIGADO, **kwargs)

    def _abrir(self, base="PS-1", **kwargs):
        self._situacao(base, "EM_RISCO", 1, **kwargs)
        return self._sincronizar()["abertos"][0]

    def _caso(self, base="PS-1"):
        return casos.do_pedido(self.conn, base)[0]

    def _tipos(self, base="PS-1"):
        return [d["tipo"] for d in self._caso(base)["diario"]]

    def _total_diario(self):
        return self.conn.execute("SELECT COUNT(*) FROM agente_casos_diario").fetchone()[0]

    # ── abrir ────────────────────────────────────────────────────────────

    def test_risco_novo_abre_caso_interno(self):
        self._situacao("PS-1", "EM_RISCO", 2, motivo="sem motorista")
        resultado = self._sincronizar()
        caso = self._caso()
        self.assertEqual(resultado, {"abertos": [caso["id"]], "fechados": [], "erros": 0})
        self.assertEqual(
            (caso["trilho"], caso["situacao_abertura"], caso["marco_abertura"], caso["motivo_abertura"],
             caso["ultima_situacao"], caso["ultimo_marco"], caso["aberto_em"], caso["fechado_em"]),
            ("INTERNO", "EM_RISCO", 2, "sem motorista", "EM_RISCO", 2, "2026-11-10 09:00:00", None))
        [linha] = caso["diario"]
        self.assertEqual(linha["tipo"], "ABERTURA")
        self.assertEqual(linha["texto"], "Caso aberto: em risco. sem motorista")
        [aberto] = casos.abertos(self.conn)
        self.assertEqual(
            (aberto["id"], aberto["codigo_base"], aberto["situacao"], aberto["marco"], aberto["data_vigente"],
             aberto["desde"]), (caso["id"], "PS-1", "EM_RISCO", 2, "2026-11-10", NOVO))

    def test_insucesso_abre_no_trilho_insucesso(self):
        self._abrir(insucesso_em=NOVO)
        self.assertEqual(self._caso()["trilho"], "INSUCESSO")
        self.assertEqual(self._tipos(), ["ABERTURA"])

    def test_passivo_nao_sensivel_nao_abre(self):
        self._situacao("PS-1", "EM_RISCO", 1, desde=PASSIVO)
        self._situacao("PS-2", "ATRASADO", desde=banco.agora_txt(LIGADO))
        self.assertEqual(self._sincronizar()["abertos"], [])
        self.assertEqual(casos.abertos(self.conn), [])

    def test_passivo_sensivel_abre(self):
        self._situacao("PS-1", "EM_RISCO", 1, desde=PASSIVO, sensivel=1)
        self.assertEqual(len(self._sincronizar()["abertos"]), 1)

    def test_no_prazo_sem_data_e_atrasado_antigo_nao_abrem(self):
        self._situacao("PS-1", "NO_PRAZO", sensivel=1)
        self._situacao("PS-2", "SEM_DATA", sensivel=1, data_vigente=None)
        self._situacao("PS-3", "ATRASADO", sensivel=1, data_vigente=(HOJE - timedelta(days=31)).isoformat())
        self._situacao("PS-4", "ATRASADO", data_vigente=(HOJE - timedelta(days=30)).isoformat())
        self._sincronizar()
        self.assertEqual([c["codigo_base"] for c in casos.abertos(self.conn)], ["PS-4"])

    # ── acompanhar ───────────────────────────────────────────────────────

    def test_mudanca_de_marco_vai_para_o_diario(self):
        self._abrir()
        self._situacao("PS-1", "EM_RISCO", 3, motivo="rota nao saiu")
        self._sincronizar()
        caso = self._caso()
        self.assertEqual((caso["ultima_situacao"], caso["ultimo_marco"], caso["marco_abertura"]), ("EM_RISCO", 3, 1))
        self.assertEqual(self._tipos(), ["ABERTURA", "SITUACAO"])
        self.assertEqual(caso["diario"][1]["texto"], "Mudou para em risco: rota nao saiu")

    def test_insucesso_no_meio_do_caso_troca_o_trilho(self):
        self._abrir()
        self._situacao("PS-1", "EM_RISCO", 1, insucesso_em=NOVO)
        self._sincronizar()
        self._sincronizar()
        self.assertEqual(self._caso()["trilho"], "INSUCESSO")
        self.assertEqual(self._tipos(), ["ABERTURA", "TRILHO"])

    def test_segunda_rodada_igual_nao_escreve_nada(self):
        self._abrir()
        antes = (self._total_diario(), self.conn.total_changes)
        self.assertEqual(self._sincronizar(), {"abertos": [], "fechados": [], "erros": 0})
        self.assertEqual((self._total_diario(), self.conn.total_changes), antes)

    def test_erro_num_pedido_nao_derruba_os_outros(self):
        self._situacao("PS-1", "EM_RISCO", 1)
        self._situacao("PS-2", "EM_RISCO", 1)
        original, chamadas = casos.registrar, []

        def falhar_na_primeira(*args, **kwargs):
            chamadas.append(1)
            if len(chamadas) == 1:
                raise RuntimeError("falha de teste")
            original(*args, **kwargs)

        with mock.patch.object(casos, "registrar", falhar_na_primeira), self.assertLogs(casos.logger, "ERROR"):
            resultado = self._sincronizar()
        self.assertEqual((len(resultado["abertos"]), resultado["erros"]), (1, 1))
        self.assertEqual([c["codigo_base"] for c in casos.abertos(self.conn)], ["PS-2"])

    def test_textos_do_diario_nao_trazem_codigo_interno(self):
        self._situacao("PS-1", "EM_RISCO", 2, motivo=None)
        self._sincronizar()
        self._situacao("PS-1", "ATRASADO", motivo=None, insucesso_em=NOVO)
        self._sincronizar()
        self._situacao("PS-1", "NO_PRAZO", motivo="na rota de amanha", insucesso_em=NOVO)
        self._sincronizar()
        diario = self._caso()["diario"]
        self.assertEqual(
            [d["texto"] for d in diario],
            ["Caso aberto: em risco.", "Mudou para atrasado", "Teve insucesso na entrega.",
             "Mudou para no prazo: na rota de amanha", "Caso encerrado: voltou ao prazo."])
        for linha in diario:
            for codigo in ("EM_RISCO", "ATRASADO", "NO_PRAZO", "INSUCESSO", "INTERNO", "VOLTOU_AO_PRAZO", "marco"):
                self.assertNotIn(codigo, linha["texto"])
        dados = [json.loads(d["dados"]) for d in diario]
        self.assertEqual(dados[0], {"situacao": "EM_RISCO", "marco": 2})
        self.assertEqual(dados[-1], {"fecho": "VOLTOU_AO_PRAZO"})

    # ── fechar ───────────────────────────────────────────────────────────

    def _assert_fechado(self, fecho, base="PS-1"):
        caso = self._caso(base)
        self.assertEqual((caso["fecho"], caso["fechado_em"]), (fecho, "2026-11-10 09:00:00"))
        self.assertEqual(caso["diario"][-1]["tipo"], "ENCERRAMENTO")
        self.assertNotIn(base, [c["codigo_base"] for c in casos.abertos(self.conn)])

    def test_voltou_ao_prazo_fecha(self):
        caso_id = self._abrir()
        self._situacao("PS-1", "NO_PRAZO")
        self.assertEqual(self._sincronizar()["fechados"], [caso_id])
        self._assert_fechado("VOLTOU_AO_PRAZO")

    def test_sem_data_fecha_o_caso(self):
        self._abrir()
        self._situacao("PS-1", "SEM_DATA", data_vigente=None)
        self._sincronizar()
        self._assert_fechado("SEM_DATA")

    def test_pendencia_segura_o_caso_ate_o_desfecho(self):
        caso_id = self._abrir()
        for situacao, vigente in (("NO_PRAZO", "2026-11-12"), ("SEM_DATA", None), ("ATRASADO", "2026-09-01")):
            self._situacao("PS-1", situacao, data_vigente=vigente)
            self.assertEqual(self._sincronizar(com_pendencia=frozenset({caso_id}))["fechados"], [])
            self.assertEqual(self._caso()["ultima_situacao"], situacao)
        self._desfecho("PS-1", "ENTREGUE", 1)
        self.assertEqual(self._sincronizar(com_pendencia=frozenset({caso_id}))["fechados"], [caso_id])
        self._assert_fechado("ENTREGUE_NA_DATA")

    def test_atrasado_ha_mais_de_30_dias_fecha_como_antigo(self):
        self._abrir()
        self._situacao("PS-1", "ATRASADO", data_vigente=(HOJE - timedelta(days=30)).isoformat())
        self.assertEqual(self._sincronizar()["fechados"], [])
        self._situacao("PS-1", "ATRASADO", data_vigente=(HOJE - timedelta(days=31)).isoformat())
        self._sincronizar()
        self._assert_fechado("ATRASADO_ANTIGO")

    def test_entregue_na_data_e_fora_da_data(self):
        esperado = {"PS-1": ("ENTREGUE", 1, "ENTREGUE_NA_DATA"), "PS-2": ("ENTREGUE", 0, "ENTREGUE_FORA_DA_DATA"),
                    "PS-3": ("CANCELADO", None, "CANCELADO"), "PS-4": ("RETIRADO", None, "RETIRADO"),
                    "PS-5": ("SEM_REGISTRO", None, "SEM_REGISTRO")}
        for base in esperado:
            self._situacao(base, "EM_RISCO", 1)
        self._sincronizar()
        for base, (desfecho, na_vigente, _) in esperado.items():
            self._desfecho(base, desfecho, na_vigente)
        self.assertEqual(len(self._sincronizar()["fechados"]), 5)
        for base, (_, _, fecho) in esperado.items():
            self._assert_fechado(fecho, base)

    def test_entregue_sem_data_vigente_fecha_como_entregue(self):
        self._abrir()
        self._desfecho("PS-1", "ENTREGUE", None)
        self._sincronizar()
        self._assert_fechado("ENTREGUE")
        self.assertEqual(self._caso()["diario"][-1]["texto"], "Caso encerrado: entregue.")

    def test_linha_sumiu_sem_desfecho_fica_aberto(self):
        caso_id = self._abrir()
        with self.conn:
            self.conn.execute("DELETE FROM agente_situacoes")
        self.assertEqual(self._sincronizar(), {"abertos": [], "fechados": [], "erros": 0})
        [aberto] = casos.abertos(self.conn)
        self.assertEqual((aberto["id"], aberto["codigo_base"], aberto["situacao"], aberto["data_vigente"]),
                         (caso_id, "PS-1", None, None))

    def test_risco_depois_de_fechado_abre_outro_caso(self):
        primeiro = self._abrir()
        self._situacao("PS-1", "NO_PRAZO")
        self._sincronizar()
        segundo = self._abrir()
        do_pedido = casos.do_pedido(self.conn, "PS-1")
        self.assertEqual([c["id"] for c in do_pedido], [segundo, primeiro])
        self.assertEqual([d["tipo"] for d in do_pedido[1]["diario"]], ["ABERTURA", "SITUACAO", "ENCERRAMENTO"])

    def test_ligado_em_grava_uma_vez(self):
        self.assertEqual(casos.ligado_em(self.conn, LIGADO), LIGADO)
        self.assertEqual(casos.ligado_em(self.conn, LIGADO + timedelta(hours=1)), LIGADO)
        self.assertFalse(self.conn.in_transaction)

    def _rodada(self, agora):
        return casos.sincronizar(self.conn, agora, casos.ligado_em(self.conn, agora))

    def test_religar_depois_de_parada_longa_nao_abre_o_passivo_do_intervalo(self):
        self._rodada(LIGADO)
        desde = "2026-11-12 08:00:00"
        self._situacao("PS-1", "ATRASADO", desde=desde, data_vigente="2026-11-11")
        self._situacao("PS-2", "ATRASADO", desde=desde, data_vigente="2026-11-11")
        self._situacao("PS-3", "ATRASADO", desde=desde, data_vigente="2026-11-11", sensivel=1)
        religado = datetime(2026, 11, 18, 9, 0)
        with self.assertLogs(casos.logger, "WARNING") as log:
            self._rodada(religado)
        self.assertIn("ancora renovada depois de parada de 217 horas", "\n".join(log.output))
        self.assertEqual([c["codigo_base"] for c in casos.abertos(self.conn)], ["PS-3"])
        self.assertEqual(casos.ligado_em(self.conn, religado), religado)
        self.assertFalse(self.conn.in_transaction)

    def test_parada_curta_mantem_a_ancora(self):
        self._rodada(LIGADO)
        self._situacao("PS-1", "EM_RISCO", 1, desde=banco.agora_txt(LIGADO + timedelta(hours=1)))
        with self.assertNoLogs(casos.logger, "WARNING"):
            self._rodada(LIGADO + timedelta(hours=3))
        self.assertEqual(casos.ligado_em(self.conn, LIGADO + timedelta(hours=3)), LIGADO)
        self.assertEqual([c["codigo_base"] for c in casos.abertos(self.conn)], ["PS-1"])

    def test_ancora_antiga_sem_registro_de_ultima_rodada_e_mantida(self):
        with self.conn:
            self.conn.execute("INSERT INTO agente_estado (chave, valor) VALUES ('casos_ligado_em', ?)",
                              (banco.agora_txt(LIGADO),))
        depois = LIGADO + timedelta(days=9)
        self.assertEqual(casos.ligado_em(self.conn, depois), LIGADO)
        [ultima] = self.conn.execute("SELECT valor FROM agente_estado WHERE chave = 'casos_ultima_rodada'").fetchone()
        self.assertEqual(ultima, banco.agora_txt(depois))

    # ── ciente ───────────────────────────────────────────────────────────

    def test_ciente_grava_e_vai_para_o_diario(self):
        caso_id = self._abrir()
        casos.marcar_ciente(self.conn, caso_id, " cliente pediu ", HOJE, "maria", AGORA)
        casos.marcar_ciente(self.conn, caso_id, "remarcado", HOJE + timedelta(days=30), "joao", AGORA)
        caso = self._caso()
        self.assertEqual(
            (caso["ciente_ate"], caso["ciente_motivo"], caso["ciente_por"], caso["ciente_em"],
             caso["ultima_situacao"]), ("2026-12-10", "remarcado", "joao", "2026-11-10 09:00:00", "EM_RISCO"))
        self.assertEqual([d["texto"] for d in caso["diario"] if d["tipo"] == "CIENTE"],
                         ["Ciente até 10/11: cliente pediu (por maria)", "Ciente até 10/12: remarcado (por joao)"])
        self.assertFalse(self.conn.in_transaction)

    def test_ciente_sem_motivo_recusa(self):
        caso_id = self._abrir()
        for motivo in ("", "   ", None):
            with self.assertRaisesRegex(casos.ErroCaso, "Informe o motivo."):
                casos.marcar_ciente(self.conn, caso_id, motivo, HOJE, "maria", AGORA)
        self.assertIsNone(self._caso()["ciente_ate"])

    def test_ciente_com_data_passada_ou_alem_de_30_dias_recusa(self):
        caso_id = self._abrir()
        for ate in (date(2026, 11, 9), HOJE + timedelta(days=31)):
            with self.assertRaisesRegex(casos.ErroCaso, "entre 10/11/2026 e 10/12/2026"):
                casos.marcar_ciente(self.conn, caso_id, "motivo", ate, "maria", AGORA)
        self.assertIsNone(self._caso()["ciente_ate"])

    def test_ciente_em_caso_fechado_recusa(self):
        caso_id = self._abrir()
        self._situacao("PS-1", "NO_PRAZO")
        self._sincronizar()
        antes = self._total_diario()
        for alvo in (caso_id, 999):
            with self.assertRaises(casos.ErroCaso):
                casos.marcar_ciente(self.conn, alvo, "motivo", HOJE, "maria", AGORA)
        self.assertEqual(self._total_diario(), antes)
        self.assertIsNone(self._caso()["ciente_ate"])


if __name__ == "__main__":
    unittest.main()

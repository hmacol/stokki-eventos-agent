# -*- coding: utf-8 -*-
"""
Testes da data devida gravada (original e vigente), dos eventos e da correcao manual, num banco
temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_datas -v
"""
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import banco
from agente_logistica.datas import ErroData, aplicar_eventos, corrigir, garantir, historico

SP = "Rua Augusta, 1000 - Consolação, São Paulo - SP, 01304-001"
CAMPINAS = "Av. Francisco Glicério, 100 - Centro, Campinas - SP, 13012-100"
CORTE = time(13, 0)


class TestDatas(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "t.db"
        self.conn = banco.conectar(self.db)
        self.addCleanup(self.conn.close)
        self.agora = datetime(2026, 11, 9, 10, 15)

    def fato(self, **k) -> dict:
        base = {
            "codigo_base": "PS-1", "codigo_ativo": "PS-1", "codigos": ["PS-1"], "tentativa": 0,
            "service_id": 1, "status_nucleo": "ABERTO",
            "embarcador_nome": "Emb A", "embarcador_doc": "11222333000144",
            "destinatario_nome": "Mercado X", "destinatario_doc": "1234567000189", "endereco": SP,
            "entrada_em": datetime(2026, 11, 9, 10, 0), "entrada_fonte": "NUCLEO",
            "data_cliente": None, "hora_marcada_cliente": False, "primeira_gravada": None,
            "sem_data_motivo": None, "redespacho": False, "dias_cliente": [0, 1, 2, 3, 4, 5, 6],
            "status_stokki": "New order", "em_espera": False, "stokki_desconhecida": False,
            "planejado_para": None, "rota_enviada": False, "rota_tem_motorista": False, "rota_iniciada": False,
            "insucesso_em": None, "insucesso_motivo": None,
            "vigia_estado": None, "vigia_vencido": False, "vigia_motivo": None,
            "pausado": False, "retomado_em": None,
            "alteracao_endereco_id": None, "alteracao_endereco_em": None, "chamado_cnpj": None,
        }
        assert set(k) <= set(base), set(k) - set(base)
        return {**base, **k}

    def _linha(self) -> dict:
        return dict(self.conn.execute("SELECT * FROM agente_datas_devidas WHERE codigo_base = 'PS-1'").fetchone())

    # --- garantir ---

    def test_primeira_vez_grava_original_igual_a_vigente(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        self.assertEqual((l["data_original"], l["data_vigente"], l["fonte"]),
                         ("2026-11-12", "2026-11-12", "PRAZO_3DU"))
        self.assertEqual((l["entrada_em"], l["entrada_fonte"], l["tipo_atendimento"], l["retroativa"]),
                         ("2026-11-09 10:00:00", "NUCLEO", "GRANDE_SP", 0))

    def test_retroativa_fica_marcada(self):
        self.assertEqual(garantir(self.conn, self.fato(), CORTE, self.agora, retroativa=True)["retroativa"], 1)

    def test_primeira_visao_guarda_o_estado_e_nada_vira_evento(self):
        f = self.fato(data_cliente=date(2026, 11, 20), insucesso_em=datetime(2026, 11, 9, 8, 0), em_espera=True,
                      pausado=True, alteracao_endereco_id=7, alteracao_endereco_em=datetime(2026, 11, 9, 9, 0))
        l = garantir(self.conn, f, CORTE, self.agora)
        self.assertEqual(
            (l["data_cliente_vista"], l["insucesso_visto_em"], l["em_espera_desde"], l["pausado"],
             l["alteracao_endereco_id"]),
            ("2026-11-20", "2026-11-09 08:00:00", "2026-11-09 10:15:00", 1, 7))
        self.assertEqual(dict(aplicar_eventos(self.conn, l, f, CORTE, self.agora)), dict(l))
        self.assertEqual(historico(self.conn, "PS-1"), [])

    def test_sem_data_que_ganha_data_preenche_a_original(self):
        garantir(self.conn, self.fato(sem_data_motivo="AGUARDANDO_DATA_CLIENTE"), CORTE, self.agora)
        f = self.fato(sem_data_motivo="AGUARDANDO_DATA_CLIENTE", data_cliente=date(2026, 11, 17))
        l = garantir(self.conn, f, CORTE, self.agora)
        self.assertEqual((l["data_original"], l["fonte"]), ("2026-11-17", "CLIENTE"))
        self.assertEqual((l["data_vigente"], l["sem_data_motivo"]), ("2026-11-17", None))
        aplicar_eventos(self.conn, l, f, CORTE, self.agora)
        self.assertEqual(historico(self.conn, "PS-1"), [])

    # --- eventos ---

    def test_data_nao_anda_quando_o_sistema_empurra(self):
        l = garantir(self.conn, self.fato(primeira_gravada=date(2026, 11, 10)), CORTE, self.agora)
        f2 = self.fato(primeira_gravada=date(2026, 11, 10))   # mesma primeira linha; agendamento ja andou
        l2 = aplicar_eventos(self.conn, garantir(self.conn, f2, CORTE, self.agora), f2, CORTE,
                             self.agora + timedelta(days=5))
        self.assertEqual((l2["data_original"], l2["data_vigente"]), (l["data_original"], l["data_vigente"]))
        self.assertEqual(historico(self.conn, "PS-1"), [])

    def test_cliente_informa_data_muda_a_vigente_e_nao_a_original(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        l = aplicar_eventos(self.conn, l, self.fato(data_cliente=date(2026, 11, 20)), CORTE, self.agora)
        self.assertEqual((l["data_original"], l["data_vigente"]), ("2026-11-12", "2026-11-20"))
        h = historico(self.conn, "PS-1")[0]
        self.assertEqual((h["motivo"], h["causa"], h["de"], h["para"]),
                         ("CLIENTE_INFORMOU", "CLIENTE", "2026-11-12", "2026-11-20"))

    def test_insucesso_que_ja_existia_na_primeira_visao_nao_e_evento(self):
        f = self.fato(insucesso_em=datetime(2026, 11, 9, 8, 0))
        l = garantir(self.conn, f, CORTE, self.agora)
        aplicar_eventos(self.conn, l, f, CORTE, self.agora)
        self.assertEqual(historico(self.conn, "PS-1"), [])

    def test_insucesso_novo_empurra_a_vigente_uma_vez(self):   # quinta 12/11 11h -> sexta 13/11
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        f = self.fato(insucesso_em=datetime(2026, 11, 12, 11, 0), insucesso_motivo="cliente fechado")
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 12, 11, 5))
        self.assertEqual((l["data_original"], l["data_vigente"]), ("2026-11-12", "2026-11-13"))
        aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 12, 11, 20))
        h = historico(self.conn, "PS-1")
        self.assertEqual(len(h), 1)
        self.assertEqual((h[0]["motivo"], h[0]["causa"], h[0]["observacao"]), ("REENTREGA", None, "cliente fechado"))

    def test_sair_da_espera_empurra_e_nunca_antecipa(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)   # vigente 12/11
        l = aplicar_eventos(self.conn, l, self.fato(em_espera=True), CORTE, datetime(2026, 11, 10, 9, 0))
        self.assertEqual((l["data_vigente"], l["em_espera_desde"]), ("2026-11-12", "2026-11-10 09:00:00"))
        l = aplicar_eventos(self.conn, l, self.fato(), CORTE, datetime(2026, 11, 16, 9, 0))   # segunda, antes do corte
        self.assertEqual((l["data_vigente"], l["em_espera_desde"]), ("2026-11-17", None))
        self.assertEqual(historico(self.conn, "PS-1")[0]["motivo"], "LIBERADO_ESPERA")

    def test_liberado_cedo_nao_antecipa(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        l = aplicar_eventos(self.conn, l, self.fato(em_espera=True), CORTE, datetime(2026, 11, 9, 11, 0))
        l = aplicar_eventos(self.conn, l, self.fato(), CORTE, datetime(2026, 11, 9, 12, 0))
        self.assertEqual((l["data_vigente"], l["em_espera_desde"]), ("2026-11-12", None))
        self.assertEqual(historico(self.conn, "PS-1"), [])

    def test_fora_do_retrato_da_stokki_nao_conta_como_liberado(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)   # vigente 12/11
        l = aplicar_eventos(self.conn, l, self.fato(em_espera=True), CORTE, datetime(2026, 11, 10, 9, 0))
        sumiu = self.fato(em_espera=False, stokki_desconhecida=True)
        l = aplicar_eventos(self.conn, l, sumiu, CORTE, datetime(2026, 11, 16, 9, 0))
        self.assertEqual((l["data_vigente"], l["em_espera_desde"]), ("2026-11-12", "2026-11-10 09:00:00"))
        self.assertEqual(historico(self.conn, "PS-1"), [])
        # voltou ao retrato fora da espera: agora sim foi liberado
        l = aplicar_eventos(self.conn, l, self.fato(), CORTE, datetime(2026, 11, 16, 9, 15))
        self.assertEqual((l["data_vigente"], l["em_espera_desde"]), ("2026-11-17", None))
        self.assertEqual([h["motivo"] for h in historico(self.conn, "PS-1")], ["LIBERADO_ESPERA"])

    def test_pausa_e_retomada(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        l = aplicar_eventos(self.conn, l, self.fato(pausado=True), CORTE, self.agora)
        l = aplicar_eventos(self.conn, l, self.fato(retomado_em=datetime(2026, 11, 18, 9, 0)), CORTE,
                            datetime(2026, 11, 18, 9, 5))
        self.assertEqual(l["data_vigente"], "2026-11-19")
        self.assertEqual(historico(self.conn, "PS-1")[0]["motivo"], "RETOMADA_PAUSA")

    def test_endereco_alterado_recalcula_pela_regiao_nova(self):   # SP -> Campinas, terca 10/11 10h -> quarta 11/11
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        f = self.fato(endereco=CAMPINAS, alteracao_endereco_id=7,
                      alteracao_endereco_em=datetime(2026, 11, 10, 10, 0))
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 10, 10, 5))
        self.assertEqual(l["data_vigente"], "2026-11-11")

    def test_troca_dentro_da_grande_sp_vira_o_3o_dia_util_da_troca(self):   # terca 10/11 -> sexta 13/11
        l = garantir(self.conn, self.fato(primeira_gravada=date(2026, 11, 10)), CORTE, self.agora)   # vigente 12/11
        f = self.fato(primeira_gravada=date(2026, 11, 10), alteracao_endereco_id=7,
                      alteracao_endereco_em=datetime(2026, 11, 10, 10, 0))
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 10, 10, 5))
        self.assertEqual((l["data_original"], l["data_vigente"]), ("2026-11-12", "2026-11-13"))
        h = historico(self.conn, "PS-1")
        self.assertEqual([(x["motivo"], x["causa"], x["de"], x["para"]) for x in h],
                         [("ENDERECO_ALTERADO", "CLIENTE", "2026-11-12", "2026-11-13")])

    def test_endereco_novo_sem_data_mantem_a_vigente(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        f = self.fato(sem_data_motivo="AREA_NAO_ATENDIDA", alteracao_endereco_id=7,
                      alteracao_endereco_em=datetime(2026, 11, 10, 10, 0))
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 10, 10, 5))
        self.assertEqual((l["data_vigente"], l["alteracao_endereco_id"]), ("2026-11-12", 7))
        self.assertEqual(historico(self.conn, "PS-1"), [])

    def test_endereco_alterado_depois_que_a_vigente_passou_da_data_do_cliente_recalcula(self):
        cliente = dict(data_cliente=date(2026, 11, 10))
        l = garantir(self.conn, self.fato(**cliente), CORTE, self.agora)
        insucesso = dict(insucesso_em=datetime(2026, 11, 10, 11, 0))
        l = aplicar_eventos(self.conn, l, self.fato(**cliente, **insucesso), CORTE, datetime(2026, 11, 10, 11, 5))
        self.assertEqual(l["data_vigente"], "2026-11-11")
        f = self.fato(**cliente, **insucesso, alteracao_endereco_id=7,
                      alteracao_endereco_em=datetime(2026, 11, 10, 12, 0))
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 10, 12, 5))
        self.assertEqual(l["data_vigente"], "2026-11-13")
        self.assertEqual([h["motivo"] for h in historico(self.conn, "PS-1")], ["REENTREGA", "ENDERECO_ALTERADO"])

    def test_endereco_alterado_nao_apaga_a_data_do_cliente(self):
        l = garantir(self.conn, self.fato(data_cliente=date(2026, 11, 20)), CORTE, self.agora)
        f = self.fato(data_cliente=date(2026, 11, 20), endereco=CAMPINAS, alteracao_endereco_id=7,
                      alteracao_endereco_em=datetime(2026, 11, 10, 10, 0))
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 10, 10, 5))
        self.assertEqual((l["data_vigente"], l["alteracao_endereco_id"]), ("2026-11-20", 7))
        l2 = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 10, 10, 20))
        self.assertEqual(dict(l2), dict(l))
        self.assertEqual(historico(self.conn, "PS-1"), [])

    def test_mesmo_fato_de_novo_nao_muda_nada(self):
        depois = datetime(2026, 11, 18, 9, 5)
        casos = {
            "CLIENTE_INFORMOU": ({}, dict(data_cliente=date(2026, 11, 24))),
            "REENTREGA": ({}, dict(insucesso_em=datetime(2026, 11, 18, 9, 0, 0, 500000))),   # fracao de segundo
            "LIBERADO_ESPERA": (dict(em_espera=True), {}),
            "RETOMADA_PAUSA": (dict(pausado=True), dict(retomado_em=datetime(2026, 11, 18, 9, 0))),
            "ENDERECO_ALTERADO": ({}, dict(alteracao_endereco_id=7, endereco=CAMPINAS,
                                           alteracao_endereco_em=datetime(2026, 11, 18, 9, 0))),
        }
        for motivo, (antes, novo) in casos.items():
            with self.subTest(motivo):
                self.conn.execute("DELETE FROM agente_datas_devidas")
                self.conn.execute("DELETE FROM agente_datas_historico")
                self.conn.commit()
                velha = garantir(self.conn, self.fato(**antes), CORTE, self.agora)
                l = aplicar_eventos(self.conn, velha, self.fato(**novo), CORTE, depois)
                self.assertEqual([h["motivo"] for h in historico(self.conn, "PS-1")], [motivo])
                # linha nova ou a linha velha que o chamador ainda tinha na mao
                for linha in (l, velha):
                    aplicar_eventos(self.conn, linha, self.fato(**novo), CORTE, depois + timedelta(days=2))
                    self.assertEqual(self._linha(), dict(l))
                    self.assertEqual(len(historico(self.conn, "PS-1")), 1)

    def test_sem_data_so_atualiza_o_estado(self):
        sem = dict(sem_data_motivo="AREA_NAO_ATENDIDA")
        l = garantir(self.conn, self.fato(**sem, em_espera=True, pausado=True), CORTE, self.agora)
        f = self.fato(**sem, insucesso_em=datetime(2026, 11, 12, 11, 0), alteracao_endereco_id=7,
                      alteracao_endereco_em=datetime(2026, 11, 12, 10, 0))
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 12, 11, 5))
        self.assertEqual((l["data_original"], l["data_vigente"]), (None, None))
        self.assertEqual((l["insucesso_visto_em"], l["em_espera_desde"], l["pausado"], l["alteracao_endereco_id"]),
                         ("2026-11-12 11:00:00", None, 0, 7))
        self.assertEqual(historico(self.conn, "PS-1"), [])

    def test_erro_no_historico_desfaz_a_vigente(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        self.conn.execute("CREATE TEMP TRIGGER falha BEFORE INSERT ON agente_datas_historico "
                          "BEGIN SELECT RAISE(ABORT, 'falhou'); END")
        with self.assertRaises(sqlite3.Error):
            aplicar_eventos(self.conn, l, self.fato(data_cliente=date(2026, 11, 20)), CORTE, self.agora)
        with self.assertRaises(sqlite3.Error):
            corrigir(self.conn, "PS-1", date(2026, 11, 25), "motivo", "quecia", self.agora)
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self._linha(), dict(l))

    def test_cada_escrita_fica_gravada_para_outra_conexao(self):
        outra = banco.conectar(self.db)
        self.addCleanup(outra.close)

        def vigente():
            self.assertFalse(self.conn.in_transaction)
            return outra.execute("SELECT data_vigente FROM agente_datas_devidas").fetchone()[0]

        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        self.assertEqual(vigente(), "2026-11-12")
        aplicar_eventos(self.conn, l, self.fato(data_cliente=date(2026, 11, 20)), CORTE, self.agora)
        self.assertEqual(vigente(), "2026-11-20")
        corrigir(self.conn, "PS-1", date(2026, 11, 25), "motivo", "quecia", self.agora)
        self.assertEqual(vigente(), "2026-11-25")

    # --- correcao manual ---

    def test_correcao_muda_so_a_vigente_e_guarda_quem(self):
        garantir(self.conn, self.fato(), CORTE, self.agora)
        corrigir(self.conn, "PS-1", date(2026, 11, 25), " cliente pediu ", "quecia", self.agora)
        l = self._linha()
        self.assertEqual((l["data_original"], l["data_vigente"], l["fonte"]), ("2026-11-12", "2026-11-25", "PRAZO_3DU"))
        h = historico(self.conn, "PS-1")[0]
        h.pop("id")
        self.assertEqual(h, {"codigo_base": "PS-1", "de": "2026-11-12", "para": "2026-11-25",
                             "motivo": "CORRECAO_MANUAL", "causa": None, "por": "quecia",
                             "observacao": "cliente pediu", "em": "2026-11-09 10:15:00"})

    def test_correcao_manual_nao_e_desfeita_pela_data_do_cliente_antiga(self):
        f = self.fato(data_cliente=date(2026, 11, 20))
        garantir(self.conn, f, CORTE, self.agora)
        corrigir(self.conn, "PS-1", date(2026, 11, 25), "cliente pediu por telefone", "quecia", self.agora)
        l = aplicar_eventos(self.conn, garantir(self.conn, f, CORTE, self.agora), f, CORTE, self.agora)
        self.assertEqual(l["data_vigente"], "2026-11-25")

    def test_correcao_no_meio_da_rodada_nao_se_perde(self):
        l = garantir(self.conn, self.fato(), CORTE, self.agora)
        corrigir(self.conn, "PS-1", date(2026, 11, 25), "cliente pediu", "quecia", self.agora)   # a rodada ja tinha lido a linha
        f = self.fato(insucesso_em=datetime(2026, 11, 12, 11, 0))
        l = aplicar_eventos(self.conn, l, f, CORTE, datetime(2026, 11, 12, 11, 5))
        self.assertEqual(l["data_vigente"], "2026-11-25")

    def test_correcao_exige_motivo(self):
        garantir(self.conn, self.fato(), CORTE, self.agora)
        for motivo in (" ", "", None):
            with self.assertRaises(ErroData):
                corrigir(self.conn, "PS-1", date(2026, 11, 25), motivo, "quecia", self.agora)
        self.assertEqual(self._linha()["data_vigente"], "2026-11-12")

    def test_correcao_recusa_data_fora_do_intervalo(self):   # hoje = 09/11/2026
        garantir(self.conn, self.fato(), CORTE, self.agora)
        for data in (date(26, 11, 25), date(2026, 9, 9), date(2027, 11, 10)):
            with self.subTest(data), self.assertRaisesRegex(
                    ErroData, r"Data fora do intervalo aceito \(de 10/09/2026 a 09/11/2027\)\."):
                corrigir(self.conn, "PS-1", data, "motivo", "quecia", self.agora)
        self.assertEqual((self._linha()["data_vigente"], historico(self.conn, "PS-1")), ("2026-11-12", []))
        for data in (date(2026, 9, 10), date(2027, 11, 9)):
            corrigir(self.conn, "PS-1", data, "motivo", "quecia", self.agora)
            self.assertEqual(self._linha()["data_vigente"], data.isoformat())

    def test_correcao_recusa_pedido_encerrado(self):
        garantir(self.conn, self.fato(), CORTE, self.agora)
        with self.conn:
            self.conn.execute("INSERT INTO agente_desfechos (codigo_base, desfecho, fechado_em) "
                              "VALUES ('PS-1', 'ENTREGUE', '2026-11-09 10:00:00')")
        with self.assertRaisesRegex(ErroData, "já foi encerrado"):
            corrigir(self.conn, "PS-1", date(2026, 11, 25), "motivo", "quecia", self.agora)
        self.assertEqual((self._linha()["data_vigente"], historico(self.conn, "PS-1")), ("2026-11-12", []))

    def test_correcao_exige_pedido_existente(self):
        with self.assertRaises(ErroData):
            corrigir(self.conn, "PS-99", date(2026, 11, 25), "motivo", "quecia", self.agora)
        self.assertFalse(self.conn.in_transaction)

    def test_correcao_em_pedido_sem_data_preenche_a_original(self):
        f = self.fato(sem_data_motivo="AREA_NAO_ATENDIDA")
        garantir(self.conn, f, CORTE, self.agora)
        corrigir(self.conn, "PS-1", date(2026, 11, 25), "combinado", "quecia", self.agora)
        l = garantir(self.conn, self.fato(), CORTE, self.agora)   # ganhar data depois nao desfaz a correcao
        self.assertEqual((l["data_original"], l["data_vigente"]), ("2026-11-25", "2026-11-25"))
        h = historico(self.conn, "PS-1")
        self.assertEqual([(x["de"], x["para"]) for x in h], [(None, "2026-11-25")])


if __name__ == "__main__":
    unittest.main()

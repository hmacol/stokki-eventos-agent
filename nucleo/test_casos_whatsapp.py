# -*- coding: utf-8 -*-
"""
test_casos_whatsapp.py

Casos, eventos, lembretes e gasto do agente do assistente de WhatsApp. SQLite temporario.
    py -3.11 -m unittest nucleo.test_casos_whatsapp -v
"""
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, casos_whatsapp as casos  # noqa: E402

T0 = datetime(2026, 12, 26, 10, 0, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.conn = banco.conectar(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.conn.close)
        casos.garantir_tabelas(self.conn)

    def interno(self, **extra):
        return casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0, **extra)

    def parada(self, **extra):
        return casos.abrir(self.conn, tipo="PARADA", grupo_id="g1", assunto="y", agora=T0, parada_id=7, **extra)


class TestCasos(Base):
    def test_parada_ja_aberta_devolve_o_mesmo_caso(self):
        a = casos.abrir(self.conn, tipo="PARADA", grupo_id="g1", assunto="fechado", agora=T0, parada_id=7)
        b = casos.abrir(self.conn, tipo="PARADA", grupo_id="g1", assunto="de novo", agora=T0, parada_id=7)
        self.assertEqual(a, b)

    def test_parada_encerrada_abre_caso_novo(self):
        a = self.parada()
        casos.encerrar(self.conn, a, "RESOLVIDO", T0)
        self.assertNotEqual(self.parada(), a)

    def test_interno_abre_caso_novo_a_cada_assunto(self):
        a = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="rota", agora=T0)
        b = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="pin", agora=T0)
        self.assertNotEqual(a, b)

    def test_caso_novo_nasce_aberto(self):
        c = casos.obter(self.conn, self.parada(simulado=True))
        self.assertEqual((c["situacao"], c["simulado"], c["equipe_assumiu"], c["pendente_informar_embarcador"],
                          c["cobrancas"], c["aberto_em"], c["atualizado_em"]),
                         ("ABERTO", 1, 0, 0, 0, "2026-12-26 10:00:00", "2026-12-26 10:00:00"))
        self.assertIsNone(casos.obter(self.conn, 999))

    def test_abertos_do_grupo_inclui_o_grupo_do_embarcador(self):
        c = casos.abrir(self.conn, tipo="PARADA", grupo_id="g1", assunto="x", agora=T0, parada_id=7,
                        grupo_embarcador_id="e9")
        self.assertEqual([x["id"] for x in casos.abertos_do_grupo(self.conn, "e9")], [c])
        self.assertEqual([x["id"] for x in casos.abertos_do_grupo(self.conn, "g1")], [c])
        casos.encerrar(self.conn, c, "RESOLVIDO", T0)
        self.assertEqual(casos.abertos_do_grupo(self.conn, "g1"), [])

    def test_atualizar_grava_e_nao_mexe_em_atualizado_em(self):
        c = self.parada()
        casos.atualizar(self.conn, c, situacao="AGUARDANDO_EMBARCADOR", cobrancas=1,
                        aguardar_ate=T0 + timedelta(minutes=15, microseconds=5))
        caso = casos.obter(self.conn, c)
        self.assertEqual((caso["situacao"], caso["cobrancas"], caso["aguardar_ate"], caso["atualizado_em"]),
                         ("AGUARDANDO_EMBARCADOR", 1, "2026-12-26 10:15:00", "2026-12-26 10:00:00"))

    def test_atualizar_recusa_coluna_desconhecida(self):
        c = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0)
        with self.assertRaises(ValueError):
            casos.atualizar(self.conn, c, id=99)
        for coluna in ("aberto_em", "tipo", "grupo_id", "assunto = '', id"):
            with self.assertRaises(ValueError):
                casos.atualizar(self.conn, c, **{coluna: 1})

    def test_funciona_com_conexao_de_tuplas(self):
        c = self.interno()
        casos.registrar_evento(self.conn, c, "NOTA", T0, texto="n")
        conn = sqlite3.connect(Path(self._tmp.name) / "t.db")
        self.addCleanup(conn.close)
        self.assertEqual(casos.obter(conn, c)["assunto"], "x")
        self.assertEqual(casos.eventos(conn, c)[0]["texto"], "n")


class TestEventos(Base):
    def test_eventos_em_ordem_com_dados_em_dict(self):
        c = self.interno()
        casos.registrar_evento(self.conn, c, "MENSAGEM", T0, papel="MOTORISTA", autor="Fulano", texto="oi")
        casos.registrar_evento(self.conn, c, "ACAO", T0 + timedelta(minutes=1), dados={"cobranca": True})
        primeiro, segundo = casos.eventos(self.conn, c)
        self.assertEqual((primeiro["texto"], primeiro["autor"], primeiro["dados"]), ("oi", "Fulano", {}))
        self.assertEqual(segundo["dados"], {"cobranca": True})
        self.assertEqual(casos.obter(self.conn, c)["atualizado_em"], "2026-12-26 10:01:00")

    def test_casos_do_envio_acha_pelo_wa_id(self):
        c = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0)
        casos.registrar_evento(self.conn, c, "ACAO", T0, papel="ASSISTENTE", texto="oi", wa_id="W1")
        casos.registrar_evento(self.conn, c, "MENSAGEM", T0, papel="MOTORISTA", texto="ok", wa_id="W2")
        self.assertEqual(casos.casos_do_envio(self.conn, "W1"), {c})
        self.assertEqual(casos.casos_do_envio(self.conn, "W2"), set())


class TestLembretes(Base):
    def test_vencidos_so_de_caso_aberto_mais_antigo_primeiro(self):
        a, b = self.interno(), self.interno()
        depois = casos.agendar_lembrete(self.conn, a, T0 + timedelta(minutes=14), "segunda")
        antes = casos.agendar_lembrete(self.conn, b, T0 + timedelta(minutes=7), "primeira")
        casos.agendar_lembrete(self.conn, a, T0 + timedelta(hours=2), "futuro")
        agora = T0 + timedelta(minutes=14)
        self.assertEqual([x["id"] for x in casos.lembretes_vencidos(self.conn, agora)], [antes, depois])
        casos.concluir_lembrete(self.conn, antes, agora)
        self.assertEqual([x["id"] for x in casos.lembretes_vencidos(self.conn, agora)], [depois])
        self.assertEqual(casos.cancelar_lembretes(self.conn, a, agora), 2)
        self.assertEqual(casos.lembretes_vencidos(self.conn, T0 + timedelta(hours=3)), [])

    def test_tem_lembrete_pendente_so_dos_motivos_pedidos_e_do_caso(self):
        a, b = self.interno(), self.interno()
        lembrete = casos.agendar_lembrete(self.conn, a, T0 + timedelta(hours=2), "relogio")
        casos.agendar_lembrete(self.conn, a, T0, "outro")
        self.assertTrue(casos.tem_lembrete_pendente(self.conn, a, ("prazo", "relogio")))
        self.assertFalse(casos.tem_lembrete_pendente(self.conn, a, ("prazo",)))
        self.assertFalse(casos.tem_lembrete_pendente(self.conn, b, ("prazo", "relogio")))
        casos.concluir_lembrete(self.conn, lembrete, T0)
        self.assertFalse(casos.tem_lembrete_pendente(self.conn, a, ("relogio",)))

    def test_cancelar_so_os_lembretes_de_um_motivo(self):
        c = self.interno()
        for motivo in ("equipe", "equipe", "relogio"):
            casos.agendar_lembrete(self.conn, c, T0, motivo)
        self.assertEqual(casos.cancelar_lembretes(self.conn, c, T0, "equipe"), 2)
        self.assertEqual([l["motivo"] for l in casos.lembretes_vencidos(self.conn, T0)], ["relogio"])

    def test_sem_comitar_a_transacao_de_quem_chamou_desfaz_tudo(self):
        c = self.interno()
        casos.agendar_lembrete(self.conn, c, T0, "x")
        self.conn.execute("BEGIN IMMEDIATE")
        casos.registrar_evento(self.conn, c, "MENSAGEM", T0, texto="oi", comitar=False)
        casos.atualizar(self.conn, c, equipe_assumiu=1, comitar=False)
        casos.cancelar_lembretes(self.conn, c, T0, comitar=False)
        casos.concluir_lembrete(self.conn, casos.agendar_lembrete(self.conn, c, T0, "y", comitar=False), T0, comitar=False)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual((casos.eventos(self.conn, c), casos.obter(self.conn, c)["equipe_assumiu"],
                          len(casos.lembretes_vencidos(self.conn, T0))), ([], 0, 1))

    def test_encerrar_cancela_lembretes(self):
        c = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0)
        casos.agendar_lembrete(self.conn, c, T0 + timedelta(minutes=7), "cobranca")
        casos.encerrar(self.conn, c, "RESPONDIDO", T0)
        self.assertEqual(casos.lembretes_vencidos(self.conn, T0 + timedelta(hours=1)), [])
        caso = casos.obter(self.conn, c)
        self.assertEqual((caso["situacao"], caso["desfecho"], caso["encerrado_em"]),
                         ("ENCERRADO", "RESPONDIDO", "2026-12-26 10:00:00"))


class TestParados(Base):
    def test_sem_mensagem_ha_60_minutos_encerra_menos_a_parada_com_rota(self):
        i = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0)
        e = casos.abrir(self.conn, tipo="EMBARCADOR", grupo_id="g1", assunto="x", agora=T0)
        sem_rota = casos.abrir(self.conn, tipo="PARADA", grupo_id="g1", assunto="y", agora=T0)
        com_rota = casos.abrir(self.conn, tipo="PARADA", grupo_id="g1", assunto="y", agora=T0, parada_id=7, rota_id=3)
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=59)), [])
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=60)), [i, e, sem_rota])
        self.assertEqual(casos.obter(self.conn, i)["desfecho"], "SEM_NOVIDADE")
        self.assertEqual(casos.obter(self.conn, com_rota)["situacao"], "ABERTO")

    def test_os_60_minutos_contam_da_ultima_mensagem_e_nao_do_que_o_agente_fez(self):
        e = casos.abrir(self.conn, tipo="EMBARCADOR", grupo_id="g1", assunto="x", agora=T0)
        casos.registrar_evento(self.conn, e, "MENSAGEM", T0 + timedelta(minutes=30), papel="EMBARCADOR")
        for tipo in ("GATILHO", "ACAO", "NOTA"):   # cobranca ao Tratativas, nota: nao sao conversa
            casos.registrar_evento(self.conn, e, tipo, T0 + timedelta(minutes=50), papel="ASSISTENTE")
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=89)), [])
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=90)), [e])
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(hours=9)), [])

    def test_caso_com_algo_agendado_ou_com_o_embarcador_por_informar_nao_encerra(self):
        agendado = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0)
        lembrete = casos.agendar_lembrete(self.conn, agendado, T0 + timedelta(hours=2), "relogio do embarcador")
        por_informar = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0)
        casos.atualizar(self.conn, por_informar, pendente_informar_embarcador=1)
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=119)), [])
        casos.concluir_lembrete(self.conn, lembrete, T0 + timedelta(minutes=119))
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=119)), [agendado])

    def test_lembrete_vencido_ha_60_minutos_que_ninguem_tratou_nao_segura_o_caso(self):
        """Rotina parada pelo teto de gasto: o lembrete venceu e ficou por fazer."""
        c = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g1", assunto="x", agora=T0)
        casos.agendar_lembrete(self.conn, c, T0 + timedelta(minutes=30), "cobrar o Tratativas")
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=89)), [])   # ainda pode ser tratado
        self.assertEqual(casos.encerrar_parados(self.conn, T0 + timedelta(minutes=90)), [c])
        self.assertEqual(casos.lembretes_vencidos(self.conn, T0 + timedelta(hours=9)), [])


class TestGasto(Base):
    def test_gasto_soma_por_dia(self):
        self.assertEqual(casos.gasto_do_dia(self.conn, T0.date()), 0.0)
        casos.somar_gasto(self.conn, T0.date(), 0.10)
        casos.somar_gasto(self.conn, T0.date(), 0.05)
        self.assertAlmostEqual(casos.gasto_do_dia(self.conn, T0.date()), 0.15)
        self.assertEqual(casos.gasto_do_dia(self.conn, T0.date() + timedelta(days=1)), 0.0)
        self.assertEqual(self.conn.execute("SELECT chamadas FROM assistente_gasto").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()

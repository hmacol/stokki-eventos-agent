# -*- coding: utf-8 -*-
"""Segundo e-mail ("Canhoto do pedido"), com Vuupt, SMTP e PDF falsos.

    py -3.11 -m unittest notificacao_entregas.test_pendencias_canhoto
"""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from notificacao_entregas import fingerprint_notificacao_entrega as fp
from notificacao_entregas import notificar_entrega_concluida as n
from notificacao_entregas import regras_entrega as r
from notificacao_entregas import situacao_canhoto as sc

AGORA = datetime(2026, 9, 17, 15, 0, 0, tzinfo=timezone.utc)
_DADO = object()
_C_ENTREGUE = {"vistos": 0, "enviados": 0, "com_canhoto": 0, "sem_canhoto": 0, "falhas_de_entrega": 0, "retiradas": 0,
               "aguardando_canhoto": 0, "ignorados": 0, "sem_destinatario": 0, "falhas_envio": 0, "adiados": 0,
               "pilotos": 0}


def _servico(sid) -> dict:
    return {"id": sid, "code": f"#PS-{sid}", "title": "t", "sender_id": 900, "status": "done",
            "status_done": "success", "completed_at": "2026-09-16 14:00:00",
            "address": "Rua X 1, Sao Paulo - SP", "customer": {"data": {"name": f"Cliente {sid}"}},
            "checklistAnswers": {"data": [{"id": sid * 10, "images_quantity": 1}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.pasta = Path(self._tmp.name)
        self.db = self.pasta / "t.db"
        self.conn = fp.conectar(self.db)
        self.enviados: list[dict] = []
        self.smtp_ok = True
        self.ao_enviar = None
        self.buscados: list[int] = []

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _enviar(self, destinatarios, assunto, corpo_html, cc=None, anexos=None, cabecalhos_extra=None):
        self.enviados.append({"to": destinatarios, "assunto": assunto, "html": corpo_html, "cc": cc or [],
                              "anexos": anexos or [], "headers": cabecalhos_extra or {}})
        if self.ao_enviar:
            self.ao_enviar()
        return self.smtp_ok

    def _arquivo(self, nome) -> Path:
        p = self.pasta / nome
        p.write_bytes(b"%PDF-1.4 canhoto")
        return p

    def _pendente(self, sid, dias_atras=0, destinatarios="cliente@x.com", estado=r.ESTADO_ENVIADO):
        fp.registrar(self.conn, _servico(sid), estado, destinatarios=destinatarios)
        fp.marcar_canhoto_pendente(self.conn, sid)
        quando = (AGORA.astimezone(r.FUSO_LOCAL) - timedelta(days=dias_atras)).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("UPDATE notificacoes_entrega SET enviado_em = CASE WHEN enviado_em IS NULL THEN NULL "
                          "ELSE ? END, atualizado_em = ? WHERE service_id = ?", (quando, quando, sid))
        self.conn.commit()

    def _rodar(self, sit, pdf=None, manual=None, servico=_DADO, desligado=False, enviar_ok=True, conn=None,
               agora=AGORA, **kw):
        self.smtp_ok = enviar_ok
        embarcadores = {900: {"nome": "Fruta Boa", "emails": ["cadastro@frutaboa.com"], "cnpj": "11111111000111",
                              "notificar_email": 1, "fator_ponderado": 1.0, "desligado": desligado}}
        kw.setdefault("situacao_canhoto", lambda p: sit)
        kw.setdefault("gerar_pdf", lambda s: pdf)
        kw.setdefault("fallback_acao", "ENVIAR")
        kw.setdefault("fallback_piloto", "")

        def buscar(sid):
            self.buscados.append(sid)
            return None if servico is None else _servico(sid)
        return n.processar_pendencias(
            conn or self.conn, embarcadores=embarcadores, agora=agora, enviar=self._enviar,
            canhoto_manual=lambda cod: manual,
            buscar_servico=buscar,
            buscar_nf=lambda cod: "900", portal_url="https://app.freshhub.com.br/cliente",
            dormir=lambda s: None, db_path=self.db, **kw)

    def _linha(self, sid):
        return self.conn.execute("SELECT * FROM notificacoes_entrega WHERE service_id = ?", (sid,)).fetchone()


class TestPendencias(Base):
    def test_sai_depois_de_aprovar(self):
        self._pendente(1); c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        e = self.enviados[0]
        self.assertEqual((e["to"], e["assunto"], len(e["anexos"]), c["enviados"]),
                         (["cliente@x.com"], "Freshlog | Canhoto do pedido PS-1 (NF 900)", 1, 1))
        self.assertEqual(fp.pendencias_canhoto(self.conn), [])
        self.assertEqual(e["anexos"][0][1], "Canhoto_PS-1.pdf")
        self.assertEqual(e["headers"].get("Reply-To"), n.REPLY_TO)
        self.assertIn("CANHOTO VALIDADO", e["html"])
        self.assertEqual((self._linha(1)["canhoto_pendente"], self._linha(1)["canhoto_motivo"]), (0, "enviado"))

    def test_vai_para_todos_os_destinatarios_gravados(self):
        self._pendente(1, destinatarios="a@x.com, b@x.com")
        self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual(self.enviados[0]["to"], ["a@x.com", "b@x.com"])

    def test_nao_sai_duas_vezes(self):
        self._pendente(1); self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf")); self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual(len(self.enviados), 1)

    def test_ainda_em_validacao_espera(self):
        self._pendente(1); c = self._rodar(sit=sc.EM_VALIDACAO)
        self.assertEqual((c["aguardando"], len(self.enviados), len(fp.pendencias_canhoto(self.conn))), (1, 0, 1))

    def test_sem_foto_espera(self):
        self._pendente(1); c = self._rodar(sit=sc.SEM_FOTO, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["aguardando"], len(self.enviados), len(fp.pendencias_canhoto(self.conn))), (1, 0, 1))

    def test_upload_manual_manda_o_pdf_manual(self):
        self._pendente(1); manual = self._arquivo("manual.pdf")
        self._rodar(sit=sc.MANUAL, manual=manual, pdf=self._arquivo("outro.pdf"))
        self.assertEqual(self.enviados[0]["anexos"][0][0], manual)

    def test_cliente_desligou_fecha_sem_enviar(self):
        self._pendente(1); c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), desligado=True)
        self.assertEqual((c["fechados_sem_envio"], len(self.enviados), fp.pendencias_canhoto(self.conn)), (1, 0, []))
        self.assertEqual(self._linha(1)["canhoto_motivo"], "cliente ou tela desligou")

    def test_config_ou_tela_nao_fecha_sem_enviar(self):
        self._pendente(1); c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), fallback_acao="NAO")
        self.assertEqual((c["fechados_sem_envio"], len(self.enviados), fp.pendencias_canhoto(self.conn)), (1, 0, []))

    def test_tela_em_piloto_manda_so_ao_piloto(self):
        self._pendente(1); self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), fallback_acao="PILOTO", fallback_piloto="piloto@x.com")
        self.assertEqual(self.enviados[0]["to"], ["piloto@x.com"]); self.assertIn("iria para cliente@x.com", self.enviados[0]["html"])
        self.assertEqual(fp.pendencias_canhoto(self.conn), [])

    def test_pdf_ainda_nao_saiu_segue_pendente(self):
        self._pendente(1); self._rodar(sit=sc.OK, pdf=None)
        self.assertEqual(len(fp.pendencias_canhoto(self.conn)), 1)

    def test_manual_sem_arquivo_segue_pendente(self):
        self._pendente(1); self._rodar(sit=sc.MANUAL, manual=None, pdf=self._arquivo("c.pdf"))
        self.assertEqual((len(self.enviados), len(fp.pendencias_canhoto(self.conn))), (0, 1))

    def test_manual_sem_arquivo_nao_gasta_busca(self):
        self._pendente(1)
        c = self._rodar(sit=sc.MANUAL, manual=None, pdf=self._arquivo("c.pdf"))
        self.assertEqual((self.buscados, c["aguardando"], c["adiados"]), ([], 1, 0))

    def test_pdf_grande_demais_fecha_sem_enviar(self):
        self._pendente(1)
        with mock.patch.object(n, "MAX_BYTES_ANEXO", 5), self.assertLogs("notificar_entregas", level="WARNING"):
            c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["fechados_sem_envio"], self.enviados, fp.pendencias_canhoto(self.conn)), (1, [], []))
        self.assertEqual(self._linha(1)["canhoto_motivo"], "canhoto grande demais")

    def test_servico_sumido_segue_pendente_e_expira(self):
        self._pendente(1, dias_atras=3); self._rodar(sit=sc.OK, servico=None)
        self.assertEqual(len(fp.pendencias_canhoto(self.conn)), 1)
        self._pendente(2, dias_atras=31); c = self._rodar(sit=sc.OK, servico=None)
        self.assertEqual(c["fechados_sem_envio"], 1)
        self.assertEqual([r["service_id"] for r in fp.pendencias_canhoto(self.conn)], [1])
        self.assertEqual(self._linha(2)["canhoto_motivo"], "expirou")

    def test_expira_antes_de_olhar_a_situacao(self):
        self._pendente(1, dias_atras=31)
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["fechados_sem_envio"], self.enviados), (1, []))

    def test_piloto_sem_enviado_em_expira_pelo_atualizado_em(self):
        # estado PILOTO nao grava enviado_em: a idade vem de atualizado_em
        self._pendente(1, dias_atras=31, estado=r.ESTADO_PILOTO)
        self.assertIsNone(self._linha(1)["enviado_em"])
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["fechados_sem_envio"], self.enviados), (1, []))

    def test_linha_sem_destinatarios_fecha_sem_enviar(self):
        self._pendente(1, destinatarios="")
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["fechados_sem_envio"], self.enviados, fp.pendencias_canhoto(self.conn)), (1, [], []))
        self.assertEqual(self._linha(1)["canhoto_motivo"], "sem destinatario gravado")

    def test_smtp_falho_tres_vezes_fecha(self):
        self._pendente(1)
        for _ in range(2): self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), enviar_ok=False)
        with self.assertLogs("notificar_entregas", level="WARNING") as log:
            self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), enviar_ok=False)
        self.assertIn("PS-1: canhoto NAO enviado depois de 3 tentativas", log.output[0])
        self.assertEqual(fp.pendencias_canhoto(self.conn), [])
        self.assertEqual((len(self.enviados), self._linha(1)["canhoto_motivo"]), (3, "erro de envio"))

    def test_smtp_falho_uma_vez_tenta_de_novo(self):
        self._pendente(1)
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), enviar_ok=False)
        self.assertEqual((c["falhas_envio"], len(fp.pendencias_canhoto(self.conn))), (1, 1))
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["enviados"], fp.pendencias_canhoto(self.conn)), (1, []))

    def test_teto_de_envios(self):
        for sid in (1, 2, 3):
            self._pendente(sid)
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), max_envios=2)
        self.assertEqual((c["pendentes"], c["enviados"], len(self.enviados)), (3, 2, 2))
        self.assertEqual([p["service_id"] for p in fp.pendencias_canhoto(self.conn)], [3])
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"), max_envios=0)
        self.assertEqual((c["enviados"], len(fp.pendencias_canhoto(self.conn))), (0, 1))

    def test_erro_em_uma_pendencia_nao_para_as_outras(self):
        self._pendente(1); self._pendente(2)
        pdf = self._arquivo("c.pdf")

        def gerar(s):
            if s["id"] == 1:
                raise ValueError("PDF corrompido")
            return pdf
        with self.assertLogs("notificar_entregas", level="ERROR"):
            c = self._rodar(sit=sc.OK, gerar_pdf=gerar)
        self.assertEqual([e["assunto"] for e in self.enviados], ["Freshlog | Canhoto do pedido PS-2 (NF 900)"])
        self.assertEqual((c["enviados"], [p["service_id"] for p in fp.pendencias_canhoto(self.conn)]), (1, [1]))


class TestFotoSoNoChecklistDaVuupt(Base):
    """Lalamove/terceiros: sem comprovante no nucleo, a foto chega depois no checklist da Vuupt.
    A releitura usa o espelho do nucleo (nucleo_pedidos.qtd_checklists), sem chamar a Vuupt."""

    def setUp(self):
        super().setUp()
        self.conn.execute("CREATE TABLE nucleo_pedidos (id INTEGER PRIMARY KEY, vuupt_service_id INTEGER, "
                          "qtd_checklists INTEGER)")
        self.conn.commit()

    def _espelho(self, sid, qtd):
        self.conn.execute("DELETE FROM nucleo_pedidos WHERE vuupt_service_id = ?", (sid,))
        self.conn.execute("INSERT INTO nucleo_pedidos (vuupt_service_id, qtd_checklists) VALUES (?, ?)", (sid, qtd))
        self.conn.commit()

    def _rodar_real(self, **kw):
        return self._rodar(sit=None, situacao_canhoto=lambda p: n.situacao_da_pendencia(self.conn, p), **kw)

    def test_checklist_chega_no_espelho_e_o_canhoto_sai(self):
        self._pendente(1); self._espelho(1, 0)
        c = self._rodar_real(pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["aguardando"], self.buscados, self.enviados), (1, [], []))
        self._espelho(1, 1)
        c = self._rodar_real(pdf=self._arquivo("c.pdf"))
        self.assertEqual((self.buscados, c["enviados"], len(self.enviados)), ([1], 1, 1))
        self.assertEqual(len(self.enviados[0]["anexos"]), 1)
        self.assertEqual(fp.pendencias_canhoto(self.conn), [])

    def test_espelho_em_zero_nao_chama_a_vuupt(self):
        self._pendente(1); self._espelho(1, 0)
        for _ in range(3):
            c = self._rodar_real(pdf=self._arquivo("c.pdf"))
        self.assertEqual((self.buscados, self.enviados, c["aguardando"]), ([], [], 1))
        self.assertEqual(len(fp.pendencias_canhoto(self.conn)), 1)

    def test_pdf_que_nao_sai_segue_pendente_e_tenta_de_novo(self):
        self._pendente(1); self._espelho(1, 1)
        self._rodar_real(pdf=None)
        self._rodar_real(pdf=None)
        self.assertEqual((self.buscados, self.enviados, len(fp.pendencias_canhoto(self.conn))), ([1, 1], [], 1))


class TestOkPeloNucleo(Base):
    """Ligacao real da classe A: OK pelo comprovante do nucleo, sem olhar o espelho da Vuupt."""

    def setUp(self):
        super().setUp()
        self.conn.executescript("""
            CREATE TABLE nucleo_pedidos (id INTEGER PRIMARY KEY, vuupt_service_id INTEGER, qtd_checklists INTEGER);
            CREATE TABLE nucleo_paradas (id INTEGER PRIMARY KEY, service_id INTEGER, codigo TEXT);
            CREATE TABLE nucleo_comprovantes (id INTEGER PRIMARY KEY, parada_id INTEGER, tipo TEXT,
                                              resultado_validacao TEXT, dados_json TEXT);
            INSERT INTO nucleo_pedidos (vuupt_service_id, qtd_checklists) VALUES (1, 1), (2, 1);
            INSERT INTO nucleo_paradas (id, service_id, codigo) VALUES (20, 2, '#PS-2');
            INSERT INTO nucleo_comprovantes (parada_id, tipo, resultado_validacao) VALUES (20, 'CANHOTO', 'APROVADO');
        """)
        self._pendente(1); self._pendente(2)

    def test_so_espelho_e_classe_b_comprovante_do_nucleo_e_classe_a(self):
        p1, p2 = (dict(self._linha(sid)) for sid in (1, 2))
        self.assertEqual((n.situacao_da_pendencia(self.conn, p1), n.situacao_da_pendencia(self.conn, p2)),
                         (sc.OK, sc.OK))
        self.assertEqual((n.ok_pelo_nucleo_da_pendencia(self.conn, p1), n.ok_pelo_nucleo_da_pendencia(self.conn, p2)),
                         (False, True))


class TestRodarPendencias(Base):
    """Bloco das pendencias no main: erro fora do laco nao derruba o fim da rodada."""

    def _rodar_main(self):
        return n.rodar_pendencias(
            self.conn, config={}, token="", cfg=r.ConfigEntregas(ativo=True, forcar_destino=""), agora=AGORA,
            embarcadores={}, enviar=self._enviar, portal_url="https://app.freshhub.com.br/cliente", max_envios=60)

    def test_banco_travado_devolve_none_e_loga(self):
        with mock.patch.object(n.fp, "pendencias_canhoto", side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs("notificar_entregas", level="ERROR") as log:
            self.assertIsNone(self._rodar_main())
        self.assertIn("database is locked", "\n".join(log.output))

    def test_sem_erro_devolve_os_contadores(self):
        p = self._rodar_main()
        self.assertEqual((p["pendentes"], p["enviados"], p["reservas_presas"]), (0, 0, 0))


class TestTetoDeBuscas(Base):
    def test_so_o_limite_de_buscas_por_rodada_o_resto_adiado(self):
        total = n.MAX_BUSCAS_SERVICO_POR_RODADA + 3
        for sid in range(1, total + 1):
            self._pendente(sid)
        c = self._rodar(sit=sc.OK, pdf=None)
        self.assertEqual(len(self.buscados), n.MAX_BUSCAS_SERVICO_POR_RODADA)
        self.assertEqual((c["adiados"], c["aguardando"], c["fechados_sem_envio"], self.enviados),
                         (3, n.MAX_BUSCAS_SERVICO_POR_RODADA, 0, []))
        self.assertEqual(len(fp.pendencias_canhoto(self.conn)), total)

    def test_aprovada_pelo_nucleo_passa_na_frente_das_presas_pelo_espelho(self):
        # 10 mais novas OK so pelo espelho (PDF nunca sai) nao seguram a antiga OK pelo nucleo
        for sid in range(1, n.MAX_BUSCAS_SERVICO_POR_RODADA + 1):
            self._pendente(sid, dias_atras=0)
        self._pendente(99, dias_atras=5)
        pdf = self._arquivo("c.pdf")
        c = self._rodar(sit=sc.OK, gerar_pdf=lambda s: pdf if s["id"] == 99 else None,
                        ok_pelo_nucleo=lambda p: p["service_id"] == 99)
        self.assertEqual(self.buscados[0], 99)
        self.assertEqual([e["assunto"] for e in self.enviados], ["Freshlog | Canhoto do pedido PS-99 (NF 900)"])
        self.assertEqual((c["enviados"], c["adiados"], len(self.buscados)), (1, 1, n.MAX_BUSCAS_SERVICO_POR_RODADA))

    def test_manual_passa_na_frente_das_presas_pelo_espelho(self):
        for sid in range(1, n.MAX_BUSCAS_SERVICO_POR_RODADA + 1):
            self._pendente(sid, dias_atras=0)
        self._pendente(99, dias_atras=5)
        manual = self._arquivo("m.pdf")
        c = self._rodar(sit=None, situacao_canhoto=lambda p: sc.MANUAL if p["service_id"] == 99 else sc.OK,
                        manual=manual, pdf=None, ok_pelo_nucleo=lambda p: False)
        self.assertEqual((self.buscados[0], c["enviados"]), (99, 1))

    def test_rodizio_busca_todas_as_presas_em_duas_rodadas(self):
        total = n.MAX_BUSCAS_SERVICO_POR_RODADA + 2
        for sid in range(1, total + 1):
            self._pendente(sid)
        self._rodar(sit=sc.OK, pdf=None, ok_pelo_nucleo=lambda p: False)
        self._rodar(sit=sc.OK, pdf=None, ok_pelo_nucleo=lambda p: False, agora=AGORA + timedelta(minutes=5))
        self.assertEqual(len(self.buscados), 2 * n.MAX_BUSCAS_SERVICO_POR_RODADA)
        self.assertEqual(set(self.buscados), set(range(1, total + 1)))


class TestReserva(Base):
    """Um e-mail de canhoto por servico, mesmo com duas rodadas ao mesmo tempo (timer + manual)."""

    def test_segunda_rodada_disparada_durante_o_envio_nao_reenvia(self):
        self._pendente(1)
        pdf = self._arquivo("c.pdf")
        internas = []

        def outra_rodada():
            self.ao_enviar = None
            conn2 = fp.conectar(self.db)
            try:
                internas.append(self._rodar(sit=sc.OK, pdf=pdf, conn=conn2))
            finally:
                conn2.close()
        self.ao_enviar = outra_rodada
        self._rodar(sit=sc.OK, pdf=pdf)
        self.assertEqual(len(self.enviados), 1)
        self.assertEqual(internas[0]["enviados"], 0)
        self.assertEqual(fp.pendencias_canhoto(self.conn), [])

    def test_rodada_que_leu_a_lista_antes_da_reserva_nao_reenvia(self):
        # a rodada externa ja listou a pendencia; a interna reserva e envia primeiro
        self._pendente(1)
        pdf = self._arquivo("c.pdf")
        disparou = []

        def situacao(p):
            if not disparou:
                disparou.append(1)
                conn2 = fp.conectar(self.db)
                try:
                    self._rodar(sit=sc.OK, pdf=pdf, conn=conn2)
                finally:
                    conn2.close()
            return sc.OK
        c = self._rodar(sit=None, pdf=pdf, situacao_canhoto=situacao)
        self.assertEqual(len(self.enviados), 1)
        self.assertEqual((c["pendentes"], c["enviados"]), (1, 0))

    def test_fechamento_atrasado_nao_sobrescreve_o_enviado(self):
        # a rodada externa listou a pendencia; a interna envia; a externa ve o cliente desligado
        self._pendente(1)
        pdf = self._arquivo("c.pdf")
        disparou = []

        def situacao(p):
            if not disparou:
                disparou.append(1)
                conn2 = fp.conectar(self.db)
                try:
                    self._rodar(sit=sc.OK, pdf=pdf, conn=conn2)
                finally:
                    conn2.close()
            return sc.OK
        c = self._rodar(sit=None, pdf=pdf, situacao_canhoto=situacao, desligado=True)
        self.assertEqual((len(self.enviados), c["fechados_sem_envio"]), (1, 0))
        self.assertEqual(self._linha(1)["canhoto_motivo"], "enviado")

    def _reservar_ha(self, sid, horas):
        quando = (AGORA.astimezone(r.FUSO_LOCAL).replace(tzinfo=None) - timedelta(hours=horas))
        self.conn.execute("UPDATE notificacoes_entrega SET canhoto_pendente = ?, canhoto_reservado_em = ? "
                          "WHERE service_id = ?", (fp.CANHOTO_RESERVADO, quando.strftime("%Y-%m-%d %H:%M:%S"), sid))
        self.conn.commit()

    def test_reserva_presa_ha_mais_de_uma_hora_aparece_no_log(self):
        self._pendente(1); self._reservar_ha(1, 2)
        with self.assertLogs("notificar_entregas", level="WARNING") as log:
            c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["reservas_presas"], self.enviados), (1, []))
        self.assertIn("PS-1", "\n".join(log.output))
        self.assertIn("reserva(s) de canhoto presa(s)", n.resumo_texto(_C_ENTREGUE, c))

    def test_reserva_recente_nao_conta(self):
        self._pendente(1); self._reservar_ha(1, 0)
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual(c["reservas_presas"], 0)
        self.assertNotIn("presa", n.resumo_texto(_C_ENTREGUE, c))

    def test_reserva_que_ficou_para_tras_nao_vira_reenvio(self):
        # processo caiu entre a reserva e o fechamento: o e-mail pode ter saido
        self._pendente(1)
        self.conn.execute("UPDATE notificacoes_entrega SET canhoto_pendente = ? WHERE service_id = 1",
                          (fp.CANHOTO_RESERVADO,))
        self.conn.commit()
        c = self._rodar(sit=sc.OK, pdf=self._arquivo("c.pdf"))
        self.assertEqual((c["pendentes"], self.enviados), (0, []))


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Rotina do "Em rota" com SMTP falso e banco temporario.

    py -3.11 -m unittest notificacao_entregas.test_notificar_em_rota
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notificacao_entregas import notificar_em_rota as n

RAIZ = Path(__file__).resolve().parent.parent


def _p(sid, situacao="em_rota", codigo=None, sender=10) -> dict:
    return {"service_id": sid, "codigo_servico": codigo or f"#PS-{sid}", "sender_id": sender,
            "situacao": situacao, "nf": "900", "destinatario": f"Cliente {sid}", "endereco": "Rua X, 1",
            "motorista": "Joao", "placa": "ABC1D23", "ordem": 1, "total_paradas": 3,
            "rota_iniciada_em": "06:30"}


def _emb(desligado=False, emails=("cliente@x.com",)) -> dict:
    return {10: {"nome": "Cliente X", "emails": list(emails), "cnpj": "00000000000191", "desligado": desligado}}


class TestProcessar(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "t.db"
        self.conn = n.conectar(self.db)
        self.enviados: list[dict] = []

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _enviar(self, destinatarios, assunto, corpo_html, cc=None, anexos=None, cabecalhos_extra=None):
        self.enviados.append({"to": destinatarios, "assunto": assunto, "html": corpo_html, "cc": cc or [],
                              "anexos": anexos or [], "headers": cabecalhos_extra or {}})
        return self._ok

    _ok = True

    def _rodar(self, pedidos, embarcadores=None, enviar=None, enviar_ok=True, **kw):
        self._ok = enviar_ok
        kw.setdefault("fallback_acao", "ENVIAR")
        kw.setdefault("fallback_piloto", "")
        kw.setdefault("dormir", lambda s: None)
        return n.processar(
            pedidos, embarcadores=embarcadores or _emb(), conn=self.conn, enviar=enviar or self._enviar,
            portal_url="https://app.freshhub.com.br/cliente", db_path=self.db, **kw)

    def _estados(self) -> dict:
        return {r["service_id"]: r["estado"] for r in self.conn.execute("SELECT service_id, estado FROM notificacoes_em_rota")}

    def test_manda_uma_vez_por_servico(self):
        c1 = self._rodar([_p(1)]); c2 = self._rodar([_p(1)])
        self.assertEqual((c1["enviados"], c2["enviados"], len(self.enviados)), (1, 0, 1))
        self.assertEqual(self.enviados[0]["assunto"], "Freshlog | Pedido PS-1 saiu para entrega (NF 900)")
        self.assertEqual(self.enviados[0]["headers"].get("Reply-To"), "entregas@freshlogbr.com")

    def test_chave_desligada_registra_e_ligar_depois_nao_manda_os_antigos(self):
        self._rodar([_p(1)], embarcadores=_emb(desligado=True))
        c = self._rodar([_p(1), _p(2)], embarcadores=_emb(desligado=False))
        self.assertEqual([e["assunto"].split()[3] for e in self.enviados], ["PS-2"]); self.assertEqual(c["enviados"], 1)

    def test_ja_concluido_na_primeira_vista_e_ignorado(self):
        c = self._rodar([_p(1, "entregue"), _p(2, "cancelado"), _p(3, "programado")])
        self.assertEqual((c["ignorados"], len(self.enviados)), (2, 0))
        self.assertEqual(self._estados(), {1: "IGNORADO", 2: "IGNORADO"})         # programado não deixa registro

    def test_proxima_entrega_tambem_avisa(self):
        self.assertEqual(self._rodar([_p(1, "proxima_entrega")])["enviados"], 1)

    def test_codigo_fora_do_padrao_e_ignorado(self):
        c = self._rodar([_p(1, codigo="#PS-1, PS-2"), _p(2, codigo="#REG-7"), _p(3, codigo="#PS-3-R1")])
        self.assertEqual((c["ignorados"], c["enviados"]), (2, 1))

    def test_piloto_manda_so_ao_piloto_e_fecha(self):
        c = self._rodar([_p(1)], fallback_acao="PILOTO", fallback_piloto="piloto@x.com")
        self.assertEqual((self.enviados[0]["to"], c["pilotos"], self._estados()[1]), (["piloto@x.com"], 1, "PILOTO"))
        self.assertIn("iria para cliente@x.com", self.enviados[0]["html"])
        self.assertEqual(self._rodar([_p(1)], fallback_acao="ENVIAR")["enviados"], 0)

    def test_tela_desligada_consome(self):
        self.assertEqual(self._rodar([_p(1)], fallback_acao="NAO")["ignorados"], 1)

    def test_sem_email_registra_e_nao_repete(self):
        emb = _emb(emails=[])
        c1 = self._rodar([_p(1)], embarcadores=emb); c2 = self._rodar([_p(1)], embarcadores=emb)
        self.assertEqual((c1["sem_destinatario"], c2["sem_destinatario"], self._estados()[1]), (1, 0, "SEM_DESTINATARIO"))

    def test_smtp_falho_tenta_tres_vezes_e_desiste(self):
        for _ in range(3): c = self._rodar([_p(1)], enviar_ok=False)
        self.assertEqual((self._estados()[1], c["erros_definitivos"]), ("ERRO_ENVIO", ["PS-1"]))
        self.assertEqual(self._rodar([_p(1)])["enviados"], 0)

    def test_reserva_antes_de_enviar(self):
        vistos = []
        self._rodar([_p(1)], enviar=lambda *a, **k: vistos.append(self._estados().get(1)) or True)
        self.assertEqual(vistos, ["RESERVADO"])

    def test_rodada_concorrente_nao_manda_o_mesmo_pedido_duas_vezes(self):
        def enviar_e_rodar_outra(destinos, assunto, corpo, **kw):
            self.enviados.append({"assunto": assunto})
            if "PS-2" in assunto:                      # no meio da rodada A, a rodada B (outra conexao) processa o PS-1
                outra = n.conectar(self.db)
                try:
                    n.processar([_p(1)], embarcadores=_emb(), conn=outra, enviar=self._enviar,
                                portal_url="x", fallback_acao="ENVIAR", fallback_piloto="", dormir=lambda s: None,
                                db_path=self.db)
                finally:
                    outra.close()
            return True
        c = self._rodar([_p(2), _p(1)], enviar=enviar_e_rodar_outra)
        self.assertEqual(sum("PS-1" in e["assunto"] for e in self.enviados), 1)
        self.assertEqual((c["enviados"], c["falhas_envio"]), (1, 0))

    def test_teto_por_rodada_adia_o_resto(self):
        c = self._rodar([_p(i) for i in range(1, 6)], max_envios=2)
        self.assertEqual((c["enviados"], c["adiados"]), (2, 3))

    def test_modo_teste_nao_grava_e_vai_para_o_hugo(self):
        self._rodar([_p(1)], embarcadores=_emb(desligado=True), modo_teste=True)
        self.assertEqual((self.enviados[0]["to"], self._estados()), (["hugo@freshlogbr.com"], {}))
        self.assertTrue(self.enviados[0]["assunto"].startswith("[TESTE] "))

    def test_pedido_sem_service_id_e_pulado_sem_gravar_nem_enviar(self):
        for _ in range(3):
            with self.assertLogs(n.logger, level="WARNING"):
                c = self._rodar([_p(None, codigo="#PS-7")])
        self.assertEqual((c["sem_service_id"], c["enviados"], len(self.enviados)), (1, 0, 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notificacoes_em_rota").fetchone()[0], 0)

    def test_erro_em_um_pedido_nao_derruba_os_outros(self):
        real, chamadas = n.montar_html, []

        def montar_html(*a, **k):
            chamadas.append(1)
            if len(chamadas) == 1:
                raise RuntimeError("boom")
            return real(*a, **k)
        with mock.patch.object(n, "montar_html", side_effect=montar_html), \
                self.assertLogs(n.logger, level="ERROR") as logs:
            c = self._rodar([_p(1), _p(2)])
        self.assertEqual([e["assunto"].split()[3] for e in self.enviados], ["PS-2"])
        self.assertEqual(c["enviados"], 1)
        self.assertIn("PS-1", "\n".join(logs.output))
        self.assertNotIn(1, self._estados())

    def test_timer_roda_de_cinco_em_cinco_das_05_as_21(self):
        self.assertIn("OnCalendar=*-*-* 05..21:00/5:00", (RAIZ / "infra" / "stokki-notificar-em-rota.timer").read_text())



class TestRegraDoConfig(unittest.TestCase):
    def test_sem_a_secao_e_piloto_para_o_hugo(self):
        self.assertEqual(n.regra_do_config({}), ("PILOTO", "hugo@freshlogbr.com"))

    def test_com_a_secao_vale_o_que_ela_diz(self):
        self.assertEqual(n.regra_do_config({"notificacao_em_rota": {"forcar_destino": ""}}), ("ENVIAR", ""))
        self.assertEqual(n.regra_do_config({"notificacao_em_rota": {"forcar_destino": "piloto@x.com"}}),
                         ("PILOTO", "piloto@x.com"))
        self.assertEqual(n.regra_do_config({"notificacao_em_rota": {"ativo": False, "forcar_destino": ""}}),
                         ("NAO", ""))

    def test_envio_real_respeita_a_chave_mestra(self):
        config = {"notificacao_em_rota": {"forcar_destino": ""}, "notificacoes_automaticas": {"ativo": False}}
        self.assertEqual(n.regra_do_config(config), ("NAO", ""))


if __name__ == "__main__":
    unittest.main()

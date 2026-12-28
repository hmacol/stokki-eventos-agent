# -*- coding: utf-8 -*-
"""
Testes das mensagens do agente (nada e enviado: despachar/enviar_texto falsos). Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_mensagens -v
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import banco, mensagens

AGORA = datetime(2026, 12, 28, 10, 0)
NUM_LOG, NUM_ATE = "5511900000001", "5511900000002"
TEXTO = "@Logística 10h00 · 1 pedido atrasado"


def _config(**tratativas):
    t = {"grupo_id": "trat@g.us", "logistica": NUM_LOG, "atendimento": NUM_ATE, **tratativas}
    return {"assistente_whatsapp": {"tratativas": t}}


class Base(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.conn = banco.conectar(Path(pasta.name) / "dados.db")
        self.addCleanup(self.conn.close)

    def _criar(self, chave="MARCO1:2026-12-28", destino=mensagens.LOGISTICA, texto=TEXTO,
               agora=AGORA, real=True):
        with self.conn:
            return mensagens.criar(self.conn, chave, "MARCO", destino, texto, 1, agora, real)

    def _linha(self, mid):
        return dict(self.conn.execute("SELECT * FROM agente_mensagens WHERE id = ?", (mid,)).fetchone())

    def _entregar(self, config=None, devolve="enviado", agora=AGORA):
        with mock.patch.object(mensagens.notificar_whatsapp, "despachar", return_value=devolve) as d:
            resumo = mensagens.entregar(self.conn, _config() if config is None else config, agora)
        return resumo, d


class Criar(Base):
    def test_criar_real_nasce_pendente_e_sombra_nasce_sombra(self):
        self.assertEqual(self._linha(self._criar("a"))["situacao"], mensagens.PENDENTE)
        self.assertEqual(self._linha(self._criar("b", real=False))["situacao"], mensagens.SOMBRA)

    def test_chave_repetida_nao_cria_de_novo(self):
        self.assertIsNotNone(self._criar("a"))
        self.assertIsNone(self._criar("a", texto="outro"))
        self.assertEqual([m["texto"] for m in mensagens.listar(self.conn, dias=100000)], [TEXTO])

    def test_criar_nao_faz_commit(self):
        mensagens.criar(self.conn, "a", "MARCO", mensagens.LOGISTICA, TEXTO, 1, AGORA, True)
        self.conn.rollback()
        self.assertEqual(mensagens.listar(self.conn, dias=100000), [])

    def test_listar_mais_nova_primeiro_e_so_os_ultimos_dias(self):
        hoje = datetime.now()
        for chave, dias in (("velha", 20), ("ontem", 1), ("hoje", 0)):
            self._criar(chave, agora=hoje - timedelta(days=dias))
        self.assertEqual([m["chave"] for m in mensagens.listar(self.conn)], ["hoje", "ontem"])
        self.assertEqual(len(mensagens.listar(self.conn, dias=30)), 3)


class Tratativas(unittest.TestCase):
    def test_secoes_ausentes_ou_vazias_nao_levantam(self):
        for config in (None, {}, {"agente_logistica": None, "assistente_whatsapp": None},
                       {"assistente_whatsapp": {"tratativas": None}}):
            self.assertEqual(mensagens.tratativas(config), (None, {}), config)

    def test_grupo_proprio_do_agente_vence_o_do_assistente(self):
        config = _config()
        config["agente_logistica"] = {"tratativas_grupo_id": "prova@g.us"}
        self.assertEqual(mensagens.tratativas(config),
                         ("prova@g.us", {mensagens.LOGISTICA: NUM_LOG, mensagens.ATENDIMENTO: NUM_ATE}))
        self.assertEqual(mensagens.tratativas(_config())[0], "trat@g.us")


class Cancelar(Base):
    def test_cancelar_pendentes_marca_com_o_motivo(self):
        a, b = self._criar("a"), self._criar("b")
        sombra = self._criar("c", real=False)
        with self.assertLogs(mensagens.logger, "INFO") as log:
            self.assertEqual(mensagens.cancelar_pendentes(self.conn, "desligada", AGORA), 2)
        self.assertFalse(self.conn.in_transaction)
        for mid in (a, b):
            linha = self._linha(mid)
            self.assertEqual((linha["situacao"], linha["motivo"], linha["resolvida_em"]),
                             (mensagens.NAO_ENVIADA, "desligada", banco.agora_txt(AGORA)))
        self.assertEqual(self._linha(sombra)["situacao"], mensagens.SOMBRA)
        self.assertNotIn("atrasado", "\n".join(log.output))
        self.assertEqual(mensagens.cancelar_pendentes(self.conn, "desligada", AGORA), 0)


class Entregar(Base):
    def assertResolvida(self, mid, situacao, motivo=None):
        linha = self._linha(mid)
        self.assertEqual((linha["situacao"], linha["motivo"]), (situacao, motivo))
        self.assertEqual(linha["resolvida_em"], banco.agora_txt(AGORA))

    def test_enviado(self):
        mid = self._criar()
        resumo, d = self._entregar()
        self.assertEqual(resumo, {"enviadas": 1, "nao_enviadas": 0, "falharam": 0})
        self.assertResolvida(mid, mensagens.ENVIADA)
        self.assertEqual(d.call_args.args[1:3], (mensagens.notificar_whatsapp.ORIGEM_AGENTE_LOGISTICA, "MARCO"))
        self.assertEqual(d.call_args.kwargs, {"assinatura": "MARCO1:2026-12-28", "conn": self.conn, "agora": AGORA,
                                              "grupo_id": "trat@g.us", "mencoes": [NUM_LOG]})

    def test_passou_da_hora(self):
        velha = self._criar("velha", agora=AGORA - timedelta(hours=2, seconds=1))
        limite = self._criar("limite", agora=AGORA - timedelta(hours=2))
        resumo, d = self._entregar()
        self.assertEqual(resumo, {"enviadas": 1, "nao_enviadas": 1, "falharam": 0})
        self.assertResolvida(velha, mensagens.NAO_ENVIADA, "passou da hora")
        self.assertResolvida(limite, mensagens.ENVIADA)
        self.assertEqual(d.call_count, 1)

    def test_sem_grupo_nao_chama_despachar(self):
        mid = self._criar()
        resumo, d = self._entregar(config={"assistente_whatsapp": {"tratativas": {"logistica": NUM_LOG}}})
        d.assert_not_called()
        self.assertEqual(resumo["nao_enviadas"], 1)
        self.assertResolvida(mid, mensagens.NAO_ENVIADA, "grupo Tratativas não configurado")

    def test_nao_enviado_grava_o_motivo_do_canal(self):
        # despachar de verdade: o motivo vem da tabela notificacoes_whatsapp
        mid = self._criar()
        config = _config()
        config["whatsapp_notificacoes"] = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s"}
        config["agente_logistica"] = {"teto_whatsapp_dia": 0}
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}), \
                mock.patch.object(mensagens.notificar_whatsapp.integracao_openwa, "enviar_texto") as env:
            resumo = mensagens.entregar(self.conn, config, AGORA)
        env.assert_not_called()
        self.assertEqual(resumo["nao_enviadas"], 1)
        self.assertResolvida(mid, mensagens.NAO_ENVIADA, mensagens.notificar_whatsapp.MOTIVO_TETO)

    def test_nao_enviado_sem_motivo_gravado_usa_o_texto_de_reserva(self):
        # banco sem a tabela notificacoes_whatsapp: a consulta do motivo nao pode derrubar o lote
        ids = [self._criar("a"), self._criar("b")]
        with self.assertLogs(mensagens.logger, "WARNING") as log:
            self.assertEqual(self._entregar(devolve="nao_enviado")[0]["nao_enviadas"], 2)
        saida = "\n".join(log.output)
        self.assertIn("no such table", saida)
        self.assertNotIn("atrasado", saida)
        self.assertNotIn(NUM_LOG, saida)
        for mid in ids:
            self.assertResolvida(mid, mensagens.NAO_ENVIADA,
                                 "o canal não informou o motivo (teto do dia ou canal em pausa)")

    def test_relogio_avanca_entre_mensagens_do_lote(self):
        self._criar("a")
        self._criar("b")
        relogio, recebidos = [100.0], []

        def falso(*a, **k):
            recebidos.append(k["agora"])
            relogio[0] += 20.4
            return "enviado"

        with mock.patch.object(mensagens.time, "monotonic", side_effect=lambda: relogio[0]), \
                mock.patch.object(mensagens.notificar_whatsapp, "despachar", side_effect=falso):
            mensagens.entregar(self.conn, _config(), AGORA)
        self.assertEqual(recebidos, [AGORA, AGORA + timedelta(seconds=20)])

    def _lote_de_tres(self, agora, segundos_por_envio):
        """despachar de verdade; envio e dormir falsos adiantam o relogio falso. Devolve os passos."""
        for chave in ("a", "b", "c"):
            self._criar(chave)
        config = _config()
        config["whatsapp_notificacoes"] = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s",
                                           "intervalo_min_seg": 20}
        relogio, passos = [100.0], []
        real = mensagens.notificar_whatsapp.despachar

        def dormir(segundos):
            passos.append(("dorme", segundos))
            relogio[0] += segundos

        def enviar(*a, **k):
            passos.append(("envio", None))
            relogio[0] += segundos_por_envio
            return True, "m"

        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}), \
                mock.patch.object(mensagens.time, "monotonic", side_effect=lambda: relogio[0]), \
                mock.patch.object(mensagens.notificar_whatsapp, "despachar",
                                  side_effect=lambda *a, **k: real(*a, dormir=dormir, **k)), \
                mock.patch.object(mensagens.notificar_whatsapp.integracao_openwa, "enviar_texto",
                                  side_effect=enviar):
            self.assertEqual(mensagens.entregar(self.conn, config, agora)["enviadas"], 3)
        return passos

    def test_intervalo_minimo_vale_para_todas_do_lote(self):
        self.assertEqual(self._lote_de_tres(AGORA, 0),
                         [("envio", None), ("dorme", 20), ("envio", None), ("dorme", 20), ("envio", None)])

    def test_intervalo_minimo_vale_com_agora_quebrado(self):
        # em producao agora vem de datetime.now(), com microssegundos
        passos = self._lote_de_tres(AGORA.replace(microsecond=700000), 0.3)
        self.assertEqual([p for p, _ in passos], ["envio", "dorme", "envio", "dorme", "envio"])
        for espera in (passos[1][1], passos[3][1]):
            self.assertGreaterEqual(espera, 19)

    def test_desligado(self):
        mid = self._criar()
        self.assertEqual(self._entregar(devolve="desligado")[0]["nao_enviadas"], 1)
        self.assertResolvida(mid, mensagens.NAO_ENVIADA, "WhatsApp desligado ou sem configuração")

    def test_modo_teste(self):
        mid = self._criar()
        self.assertEqual(self._entregar(devolve="modo_teste")[0]["nao_enviadas"], 1)
        self.assertResolvida(mid, mensagens.NAO_ENVIADA, "modo teste")

    def test_falhou(self):
        mid = self._criar()
        self.assertEqual(self._entregar(devolve="falhou")[0]["falharam"], 1)
        self.assertResolvida(mid, mensagens.FALHOU, "gateway fora do ar ou envio recusado")

    def test_despachar_que_levanta_vira_falhou_e_o_log_nao_traz_texto_nem_numero(self):
        mid = self._criar()
        with mock.patch.object(mensagens.notificar_whatsapp, "despachar",
                               side_effect=RuntimeError(f"erro {NUM_LOG}")), \
                self.assertLogs(mensagens.logger, "INFO") as log:
            self.assertEqual(mensagens.entregar(self.conn, _config(), AGORA)["falharam"], 1)
        self.assertResolvida(mid, mensagens.FALHOU, "gateway fora do ar ou envio recusado")
        saida = "\n".join(log.output)
        self.assertIn("MARCO1:2026-12-28", saida)
        self.assertNotIn(NUM_LOG, saida)
        self.assertNotIn("atrasado", saida)

    def test_sombra_nao_e_entregue(self):
        self._criar(real=False)
        _, d = self._entregar()
        d.assert_not_called()

    def test_numero_entra_so_no_envio(self):
        mid = self._criar(destino=mensagens.ATENDIMENTO, texto="@Atendimento 10h00 · x")
        _, d = self._entregar()
        self.assertEqual(d.call_args.args[3], f"@{NUM_ATE} 10h00 · x")
        self.assertEqual(d.call_args.kwargs["mencoes"], [NUM_ATE])
        self.assertEqual(self._linha(mid)["texto"], "@Atendimento 10h00 · x")

    def test_sem_numero_vai_com_a_marca_e_sem_mencao(self):
        self._criar()
        _, d = self._entregar(config=_config(logistica=None))
        self.assertEqual(d.call_args.args[3], TEXTO)
        self.assertIsNone(d.call_args.kwargs["mencoes"])

    def test_numero_com_mascara_vira_so_digitos(self):
        self._criar()
        _, d = self._entregar(config=_config(logistica="+55 (11) 90000-0001"))
        self.assertEqual(d.call_args.args[3], f"@{NUM_LOG} 10h00 · 1 pedido atrasado")
        self.assertEqual(d.call_args.kwargs["mencoes"], [NUM_LOG])
        self.assertEqual(mensagens.tratativas(_config(logistica=int(NUM_LOG)))[1][mensagens.LOGISTICA], NUM_LOG)

    def test_numero_sem_digitos_e_como_nao_ter(self):
        self._criar()
        _, d = self._entregar(config=_config(logistica="(a preencher)"))
        self.assertEqual(d.call_args.args[3], TEXTO)
        self.assertIsNone(d.call_args.kwargs["mencoes"])

    def _registro_do_canal(self, assinatura):
        with self.conn:
            self.conn.execute(mensagens.notificar_whatsapp._SCHEMA)
            mensagens.notificar_whatsapp._registrar(
                self.conn, AGORA - timedelta(hours=3), mensagens.notificar_whatsapp.ORIGEM_AGENTE_LOGISTICA,
                "MARCO", assinatura, "enviado")

    def test_pendente_que_o_canal_ja_enviou_vira_enviada_sem_reenviar(self):
        # caiu entre o envio e o UPDATE: vale mesmo que a pendente ja tenha passado da hora
        mid = self._criar(agora=AGORA - timedelta(hours=3))
        self._registro_do_canal("MARCO1:2026-12-28")
        resumo, d = self._entregar()
        d.assert_not_called()
        self.assertEqual(resumo, {"enviadas": 1, "nao_enviadas": 0, "falharam": 0})
        self.assertResolvida(mid, mensagens.ENVIADA)

    def test_registro_de_outra_assinatura_nao_conta(self):
        self._criar()
        self._registro_do_canal("MARCO2:2026-12-28")
        _, d = self._entregar()
        d.assert_called_once()

    def test_falha_nao_e_tentada_de_novo(self):
        self._criar()
        self._entregar(devolve="falhou")
        resumo, d = self._entregar()
        d.assert_not_called()
        self.assertEqual(resumo, {"enviadas": 0, "nao_enviadas": 0, "falharam": 0})

    def test_nenhuma_transacao_aberta_durante_o_despachar(self):
        self._criar("velha", agora=AGORA - timedelta(hours=3))
        self._criar("a")
        self._criar("b")
        abertas = []

        def falso(*a, **k):
            abertas.append(self.conn.in_transaction)
            return "enviado"

        with mock.patch.object(mensagens.notificar_whatsapp, "despachar", side_effect=falso):
            mensagens.entregar(self.conn, _config(), AGORA)
        self.assertEqual(abertas, [False, False])
        self.assertFalse(self.conn.in_transaction)


if __name__ == "__main__":
    unittest.main()

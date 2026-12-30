# -*- coding: utf-8 -*-
"""
Testes da rotina agir, num banco temporario (nada e enviado: despachar falso). Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_agir -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(RAIZ))

from agente_logistica import agir, banco, casos, mensagens

AGORA = datetime(2026, 11, 10, 8, 0)    # terca, dentro da janela da cobranca diaria
ANTES = "2026-11-09 08:00:00"           # casos ligados
NOVO = "2026-11-09 09:00:00"            # situacao que comecou depois de ligar os casos
DIARIA = "DIARIA:2026-11-10"
NUM_LOG = "5511900000001"
URL = "https://app.freshhub.com.br/painel"


def _config(casos_ligados=True, cobranca=False):
    return {"agente_logistica": {"casos": casos_ligados, "cobranca_tratativas": cobranca},
            "assistente_whatsapp": {"tratativas": {"grupo_id": "trat@g.us", "logistica": NUM_LOG}}}


class Base(unittest.TestCase):
    def setUp(self):
        ambiente = mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"})
        ambiente.start()
        self.addCleanup(ambiente.stop)
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.conn = banco.conectar(Path(pasta.name) / "dados.db")
        self.addCleanup(self.conn.close)
        envio = mock.patch.object(mensagens.notificar_whatsapp, "despachar", return_value="enviado")
        self.despachar = envio.start()
        self.addCleanup(envio.stop)

    def _ligado_antes(self):
        with self.conn:
            self.conn.execute("INSERT INTO agente_estado (chave, valor) VALUES ('casos_ligado_em', ?)", (ANTES,))

    def _situacao(self, base, situacao="ATRASADO", desde=NOVO, sensivel=0, atualizado=AGORA,
                  data_vigente="2026-11-09"):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO agente_situacoes (codigo_base, situacao, motivo, data_vigente, sensivel, "
                "destinatario_nome, desde, atualizado_em) VALUES (?, ?, 'sem rota', ?, ?, ?, ?, ?)",
                (base, situacao, data_vigente, sensivel, f"Mercado {base}", desde, banco.agora_txt(atualizado)))

    def _rodar(self, config=None, agora=AGORA):
        return agir.rodar(self.conn, _config() if config is None else config, agora)

    def _linhas(self, sql, *valores):
        return [dict(r) for r in self.conn.execute(sql, valores)]

    def _cobrancas(self):
        return self._linhas("SELECT * FROM agente_cobrancas ORDER BY chave")

    def _mensagens(self):
        return self._linhas("SELECT * FROM agente_mensagens ORDER BY id")

    def _diario(self, tipo="COBRANCA"):
        return self._linhas("SELECT c.codigo_base, d.texto, d.dados FROM agente_casos_diario d "
                            "JOIN agente_casos c ON c.id = d.caso_id WHERE d.tipo = ? ORDER BY d.id", tipo)


class Rodar(Base):
    def test_chave_desligada_nao_toca_no_banco(self):
        conn = mock.Mock()
        self.assertEqual(agir.rodar(conn, _config(casos_ligados=False), AGORA), {"desligada": True})
        self.assertEqual(agir.rodar(conn, None, AGORA), {"desligada": True})   # nasce desligada
        self.assertEqual(conn.mock_calls, [])

    def test_apuracao_velha_nao_abre_nem_cobra(self):
        self._ligado_antes()
        for atualizado in (None, AGORA - timedelta(minutes=30, seconds=1)):
            if atualizado:
                self._situacao("PS-1", atualizado=atualizado)
            with self.assertLogs(agir.logger, "WARNING"):
                resultado = self._rodar()
            self.assertTrue(resultado["apuracao_velha"])
            self.assertEqual((resultado["casos_abertos"], resultado["cobrancas"], resultado["erros"]), (0, [], 0))
        self.assertEqual(self._linhas("SELECT * FROM agente_casos"), [])
        self.assertEqual(self._cobrancas(), [])

    def test_apuracao_no_limite_ainda_vale(self):
        self._ligado_antes()
        self._situacao("PS-1", atualizado=AGORA - timedelta(minutes=30))
        self.assertEqual(self._rodar()["casos_abertos"], 1)

    def test_marco_com_apuracao_anterior_a_hora_fica_para_a_proxima(self):
        chave = "MARCO2:2026-11-09"
        self._ligado_antes()
        self._situacao("PS-1", "NO_PRAZO", data_vigente="2026-11-10", atualizado=datetime(2026, 11, 9, 22, 27))
        with self.assertLogs(agir.logger, "INFO") as log:
            resultado = self._rodar(agora=datetime(2026, 11, 9, 22, 30, 2))
        self.assertEqual((resultado["adiadas"], resultado["cobrancas"], resultado["erros"]), ([chave], [], 0))
        self.assertEqual(self._cobrancas(), [])
        self.assertIn(f"{chave}: apuracao de 2026-11-09 22:27:00", "\n".join(log.output))
        self._situacao("PS-1", "EM_RISCO", data_vigente="2026-11-10", atualizado=datetime(2026, 11, 9, 22, 42))
        resultado = self._rodar(agora=datetime(2026, 11, 9, 22, 44))
        self.assertEqual((resultado["adiadas"], resultado["cobrancas"]), ([], [chave]))
        self.assertEqual([(c["chave"], c["qtd_pedidos"]) for c in self._cobrancas()], [(chave, 1)])
        self.assertEqual([m["chave"] for m in self._mensagens()], [chave])

    def test_apuracao_atrasada_nao_consome_o_marco(self):
        self._ligado_antes()
        self._situacao("PS-1", "NO_PRAZO", data_vigente="2026-11-10", atualizado=datetime(2026, 11, 9, 22, 27))
        resultado = self._rodar(agora=datetime(2026, 11, 9, 22, 44))
        self.assertFalse(resultado["apuracao_velha"])
        self.assertEqual(resultado["adiadas"], ["MARCO2:2026-11-09"])
        self.assertEqual(self._cobrancas(), [])

    def test_diaria_espera_a_apuracao_depois_das_oito(self):
        self._ligado_antes()
        self._situacao("PS-1", atualizado=AGORA - timedelta(minutes=3))
        resultado = self._rodar()
        self.assertEqual((resultado["adiadas"], resultado["cobrancas"]), ([DIARIA], []))
        self.assertEqual(self._cobrancas(), [])
        self._situacao("PS-1", atualizado=AGORA + timedelta(minutes=12))
        self.assertEqual(self._rodar(agora=AGORA + timedelta(minutes=14))["cobrancas"], [DIARIA])

    def test_sombra_compoe_e_nao_envia(self):
        self._ligado_antes()
        self._situacao("PS-1")
        resultado = self._rodar()
        self.assertEqual(
            (resultado["desligada"], resultado["apuracao_velha"], resultado["casos_abertos"],
             resultado["casos_fechados"], resultado["cobrancas"], resultado["erros"]),
            (False, False, 1, 0, [DIARIA], 0))
        self.despachar.assert_not_called()
        [msg] = self._mensagens()
        self.assertEqual((msg["chave"], msg["tipo"], msg["destino"], msg["situacao"], msg["qtd_pedidos"]),
                         (DIARIA, "DIARIA", "LOGISTICA", "SOMBRA", 1))
        self.assertIn("PS-1", msg["texto"])
        [cobranca] = self._cobrancas()
        self.assertEqual((cobranca["chave"], cobranca["qtd_pedidos"], cobranca["mensagem_id"], cobranca["rodada_em"]),
                         (DIARIA, 1, msg["id"], "2026-11-10 08:00:00"))
        [linha] = self._diario()
        self.assertEqual(linha["texto"], "Entrou na cobrança diária das 08h para a Logística (composta em sombra, sem envio)")
        self.assertEqual(json.loads(linha["dados"]), {"chave": DIARIA, "marco": None, "sombra": True})

    def test_real_envia_marcando_a_logistica(self):
        self._ligado_antes()
        self._situacao("PS-1")
        resultado = self._rodar(_config(cobranca=True))
        self.assertEqual(resultado["mensagens"], {"enviadas": 1, "nao_enviadas": 0, "falharam": 0})
        self.assertEqual(self.despachar.call_args.kwargs["grupo_id"], "trat@g.us")
        self.assertEqual(self.despachar.call_args.kwargs["mencoes"], [NUM_LOG])
        self.assertTrue(self.despachar.call_args.args[3].startswith(f"@{NUM_LOG} 08h00"))
        self.assertEqual(self._mensagens()[0]["situacao"], "ENVIADA")
        [linha] = self._diario()
        self.assertEqual(linha["texto"], "Entrou na cobrança diária das 08h para a Logística")
        self.assertEqual(json.loads(linha["dados"]), {"chave": DIARIA, "marco": None, "sombra": False})

    def test_cobranca_de_marco_diz_a_hora_do_marco_no_diario(self):
        agora = datetime(2026, 11, 9, 22, 45)   # marco 2: vespera da data devida
        self._ligado_antes()
        self._situacao("PS-1", "EM_RISCO", data_vigente="2026-11-10", atualizado=agora)
        self.assertEqual(self._rodar(agora=agora)["cobrancas"], ["MARCO2:2026-11-09"])
        self.assertEqual(self._mensagens()[0]["tipo"], "MARCO")
        [linha] = self._diario()
        self.assertEqual(linha["texto"], "Entrou na cobrança das 22h30 para a Logística (composta em sombra, sem envio)")
        self.assertEqual(json.loads(linha["dados"]), {"chave": "MARCO2:2026-11-09", "marco": 2, "sombra": True})

    def test_segunda_rodada_do_mesmo_marco_nao_repete(self):
        self._ligado_antes()
        self._situacao("PS-1")
        self._rodar(_config(cobranca=True))
        resultado = self._rodar(_config(cobranca=True), AGORA + timedelta(minutes=15))
        self.assertEqual(resultado["cobrancas"], [])
        self.assertEqual((len(self._cobrancas()), len(self._mensagens()), len(self._diario())), (1, 1, 1))
        self.assertEqual(self.despachar.call_count, 1)

    def test_lista_vazia_registra_o_marco_sem_mensagem(self):
        self._situacao("PS-1", "NO_PRAZO")
        resultado = self._rodar()
        self.assertEqual((resultado["cobrancas"], resultado["erros"]), ([DIARIA], 0))
        [cobranca] = self._cobrancas()
        self.assertEqual((cobranca["qtd_pedidos"], cobranca["mensagem_id"]), (0, None))
        self.assertEqual(self._mensagens(), [])

    def test_pedido_alem_dos_oito_tambem_ganha_diario(self):
        self._ligado_antes()
        for i in range(11):
            self._situacao(f"PS-{i:02d}")
        self._rodar({**_config(), "portal_cliente": {"chamados": {"url_painel": "https://exemplo/painel/"}}})
        [msg] = self._mensagens()
        self.assertIn("e mais 3 · https://exemplo/painel/entregas-na-data", msg["texto"])
        self.assertEqual(msg["qtd_pedidos"], 11)
        self.assertEqual(len({d["codigo_base"] for d in self._diario()}), 11)

    def test_url_do_painel_padrao(self):
        self._ligado_antes()
        for i in range(9):
            self._situacao(f"PS-{i}")
        self._rodar()
        self.assertIn(f"{URL}/entregas-na-data", self._mensagens()[0]["texto"])

    def test_dia_de_ligar_so_cobra_sensiveis(self):
        for i in range(120):
            self._situacao(f"PS-{i:03d}", desde=ANTES, sensivel=int(i < 3))
        resultado = self._rodar()
        self.assertEqual(resultado["casos_abertos"], 3)
        self.assertEqual(self._mensagens()[0]["qtd_pedidos"], 3)
        self.assertEqual(len(self._diario()), 3)

    def test_caso_fechado_sai_da_cobranca_seguinte(self):
        self._ligado_antes()
        self._situacao("PS-1")
        self._situacao("PS-2")
        self._rodar()
        amanha = AGORA + timedelta(days=1)
        with self.conn:   # como a apuracao: grava o desfecho e apaga a situacao
            self.conn.execute("INSERT INTO agente_desfechos (codigo_base, desfecho, fechado_em) "
                              "VALUES ('PS-1', 'ENTREGUE', ?)", (banco.agora_txt(amanha),))
            self.conn.execute("DELETE FROM agente_situacoes WHERE codigo_base = 'PS-1'")
        self._situacao("PS-2", atualizado=amanha)
        resultado = self._rodar(agora=amanha)
        self.assertEqual(resultado["casos_fechados"], 1)
        msg = self._mensagens()[-1]
        self.assertEqual((msg["chave"], msg["qtd_pedidos"]), ("DIARIA:2026-11-11", 1))
        self.assertNotIn("PS-1", msg["texto"])


class Falhas(Base):
    def setUp(self):
        super().setUp()
        self._ligado_antes()
        self._situacao("PS-1")

    def _pendente_antiga(self):
        with self.conn:
            mensagens.criar(self.conn, "antiga", "MARCO", mensagens.LOGISTICA, "@Logística x", 1, AGORA, True)

    def test_chave_da_cobranca_desligada_nao_envia_pendente_antiga(self):
        self._pendente_antiga()
        resultado = self._rodar()
        self.despachar.assert_not_called()
        self.assertEqual(resultado["erros"], 0)
        antiga = self._mensagens()[0]
        self.assertEqual((antiga["situacao"], antiga["motivo"], antiga["resolvida_em"]),
                         ("NAO_ENVIADA", "cobrança no Tratativas desligada na tela Liberações",
                          "2026-11-10 08:00:00"))

    def test_gateway_fora_nao_derruba_a_rodada(self):
        self.despachar.side_effect = RuntimeError("fora do ar")
        resultado = self._rodar(_config(cobranca=True))
        self.assertEqual(resultado["mensagens"], {"enviadas": 0, "nao_enviadas": 0, "falharam": 1})
        self.assertEqual(self._mensagens()[0]["situacao"], "FALHOU")

    def test_erro_ao_ler_a_apuracao_nao_abre_nem_cobra(self):
        with mock.patch.object(agir.consulta, "ultima_apuracao", side_effect=RuntimeError("x")), \
                self.assertLogs(agir.logger, "ERROR"):
            resultado = self._rodar()
        self.assertEqual((resultado["erros"], resultado["casos_abertos"], resultado["cobrancas"]), (1, 0, []))
        self.assertFalse(resultado["casos_falharam"])

    def test_erro_nos_casos_adia_a_cobranca_e_entrega_as_pendentes(self):
        self._pendente_antiga()
        with mock.patch.object(agir.casos, "sincronizar", side_effect=RuntimeError("x")), \
                self.assertLogs(agir.logger, "ERROR"):
            resultado = self._rodar(_config(cobranca=True))
        self.assertEqual((resultado["erros"], resultado["casos_falharam"]), (1, True))
        self.assertEqual((resultado["cobrancas"], self._cobrancas()), ([], []))
        self.assertEqual(resultado["mensagens"]["enviadas"], 1)

    def test_erro_de_um_pedido_nos_casos_conta_sem_marcar_falha(self):
        with mock.patch.object(agir.casos, "sincronizar",
                               return_value={"abertos": [], "fechados": [], "erros": 2}):
            resultado = self._rodar()
        self.assertEqual((resultado["erros"], resultado["casos_falharam"]), (2, False))

    def test_erro_na_cobranca_nao_impede_a_entrega_das_outras(self):
        devidas = [("MARCO3:2026-11-10", 3, AGORA.date()), (DIARIA, None, AGORA.date())]
        real = agir.cobranca.texto

        def texto(marco, *a):
            if marco == 3:
                raise RuntimeError("x")
            return real(marco, *a)

        self._situacao("PS-2", "EM_RISCO", data_vigente="2026-11-10")
        with self.conn:
            self.conn.execute("UPDATE agente_situacoes SET marco = 3 WHERE codigo_base = 'PS-2'")
        with mock.patch.object(agir.cobranca, "devidas", return_value=devidas), \
                mock.patch.object(agir.cobranca, "texto", side_effect=texto), \
                self.assertLogs(agir.logger, "ERROR"):
            resultado = self._rodar(_config(cobranca=True))
        self.assertEqual((resultado["erros"], resultado["cobrancas"]), (1, [DIARIA]))
        self.assertEqual([c["chave"] for c in self._cobrancas()], [DIARIA])   # a que falhou tenta de novo
        self.assertEqual(resultado["mensagens"]["enviadas"], 1)

    def test_cobranca_mensagem_e_diario_saem_juntos_ou_nada(self):
        with self.conn:   # os casos abrem, mas o diario da cobranca falha
            self.conn.execute("CREATE TRIGGER falha BEFORE INSERT ON agente_casos_diario "
                              "WHEN NEW.tipo = 'COBRANCA' BEGIN SELECT RAISE(ABORT, 'x'); END")
        with self.assertLogs(agir.logger, "ERROR"):
            resultado = self._rodar(_config(cobranca=True))
        self.assertEqual((resultado["erros"], resultado["cobrancas"]), (1, []))
        self.assertEqual((self._cobrancas(), self._mensagens(), self._diario()), ([], [], []))
        self.despachar.assert_not_called()

    def test_erro_na_entrega_nao_derruba_a_rodada(self):
        with mock.patch.object(agir.mensagens, "entregar", side_effect=RuntimeError("x")), \
                self.assertLogs(agir.logger, "ERROR"):
            resultado = self._rodar()
        self.assertEqual((resultado["erros"], resultado["cobrancas"], resultado["mensagens"]), (1, [DIARIA], {}))

    def test_entregar_e_chamado_sem_transacao_aberta(self):
        abertas = []

        def falso(conn, config, agora):
            abertas.append(conn.in_transaction)
            return {}

        with mock.patch.object(agir.mensagens, "entregar", side_effect=falso):
            self._rodar()
        self.assertEqual(abertas, [False])


class Principal(unittest.TestCase):
    def _main(self, ligada=True, **resultado):
        conn = mock.Mock()
        base = {"desligada": False, "apuracao_velha": False, "casos_abertos": 0, "casos_fechados": 0,
                "casos_falharam": False, "cobrancas": [], "adiadas": [], "mensagens": {}, "erros": 0, **resultado}
        with mock.patch.object(agir, "_carregar_config", return_value=_config(casos_ligados=ligada)), \
                mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}), \
                mock.patch.object(agir.banco, "conectar", return_value=conn) as conectar, \
                mock.patch.object(agir, "rodar", return_value=base), \
                self.assertLogs(agir.logger, "INFO") as log:
            agir.main([])
        return conectar, conn, "\n".join(log.output)

    def test_desligada_nao_abre_o_banco(self):
        conectar, _, saida = self._main(ligada=False)
        conectar.assert_not_called()
        self.assertIn("desligada pela chave agente_logistica.casos", saida)

    def test_erro_fora_dos_casos_nao_derruba_a_unit(self):
        _, conn, saida = self._main(erros=1)
        conn.close.assert_called_once()
        self.assertIn("1 erro(s)", saida)

    def test_main_com_rodar_desligada_sai_com_zero(self):
        with mock.patch.object(agir, "_carregar_config", return_value=_config()), \
                mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}), \
                mock.patch.object(agir.banco, "conectar", return_value=mock.Mock()), \
                mock.patch.object(agir, "rodar", return_value={"desligada": True}), \
                self.assertLogs(agir.logger, "INFO") as log:
            agir.main([])
        self.assertIn("desligada pela chave agente_logistica.casos", "\n".join(log.output))

    def test_falha_nos_casos_sai_com_codigo_1(self):
        with self.assertRaises(SystemExit) as saida:
            self._main(casos_falharam=True, erros=1)
        self.assertEqual(saida.exception.code, 1)

    def test_apurar_nao_importa_agir(self):
        codigo = ("import sys; import agente_logistica.apurar; "
                  "print([m for m in ('agente_logistica.agir', 'agente_logistica.mensagens', "
                  "'notificar_whatsapp') if m in sys.modules])")
        saida = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True, check=True)
        self.assertEqual(saida.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()

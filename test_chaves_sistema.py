# -*- coding: utf-8 -*-
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import chaves_sistema as cs

C = "api_motorista.checklist_carregamento.ativo"   # padrao desligado, leitura bool
B = "portal_cliente.envios.bloqueio_area_ativo"    # padrao ligado
T = "pix_motoristas.ativo"                          # leitura texto
E = "stokki.devolucao_cancelamento.ativo"           # leitura estrito


class Base(unittest.TestCase):
    def setUp(self):
        # a tela precisa valer: a suite pode rodar com CHAVES_SISTEMA_IGNORAR_TELA=1
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CHAVES_SISTEMA_IGNORAR_TELA", None)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db_original = cs.DB_PATH
        cs.DB_PATH = self.tmp / "dados.db"
        self.addCleanup(setattr, cs, "DB_PATH", self.db_original)
        cs.limpar_cache()
        self.addCleanup(cs.limpar_cache)


class TesteSemBanco(Base):
    def test_catalogo_tem_55_chaves_e_campos(self):
        self.assertEqual(len(cs.CATALOGO), 68)
        self.assertFalse(cs.ligado({}, "assistente_whatsapp.ativo"))
        self.assertFalse(cs.ligado({}, "assistente_whatsapp.envio_real"))
        self.assertEqual({cs.CATALOGO[f"assistente_whatsapp.{c}"]["grupo"] for c in ("ativo", "envio_real")},
                         {"Motoristas"})
        self.assertFalse(cs.ligado({}, "notificacao_entregas.validacao_canhoto.ativo"))
        self.assertIn("Desligar depois de ligada segura os canhotos que já estavam pendentes: o cliente que leu "
                      "que receberia o canhoto em outro e-mail fica sem ele até a chave voltar.",
                      cs.CATALOGO["notificacao_entregas.validacao_canhoto.ativo"]["descricao"])
        for caminho, item in cs.CATALOGO.items():
            self.assertEqual(set(item), {"grupo", "rotulo", "descricao", "padrao", "efeito_externo",
                                         "confirma_ligar", "confirma_desligar", "leitura", "efeito_desligar"})
            self.assertEqual(bool(item["efeito_desligar"]), item["confirma_desligar"], caminho)
            self.assertIn(item["grupo"], cs.GRUPOS)
            self.assertIn(item["leitura"], ("bool", "estrito", "texto", "texto_estrito"))

    def test_chaves_do_agente_nascem_desligadas(self):
        casos, cobranca = "agente_logistica.casos", "agente_logistica.cobranca_tratativas"
        for caminho in (casos, cobranca):
            self.assertFalse(cs.ligado({}, caminho), caminho)
            self.assertEqual(cs.CATALOGO[caminho]["grupo"], "Avisos internos")
        self.assertIsNone(cs.CATALOGO[casos]["efeito_externo"])
        self.assertEqual(cs.CATALOGO[cobranca]["efeito_externo"],
                         "mensagem no grupo Tratativas marcando a Logística")
        self.assertIn("sem enviar", cs.CATALOGO[casos]["descricao"])
        self.assertIn("Tratativas", cs.CATALOGO[cobranca]["descricao"])

    def test_renomear_grupos_esta_no_grupo_motoristas_depois_da_atualizacao(self):
        r = "atualizacao_motoristas.renomear_grupos"
        caminhos = list(cs.CATALOGO)
        self.assertEqual(cs.CATALOGO[r]["grupo"], "Motoristas")
        self.assertEqual(caminhos.index(r), caminhos.index("atualizacao_motoristas.ativo") + 1)
        self.assertEqual((cs.CATALOGO[r]["padrao"], cs.CATALOGO[r]["leitura"],
                          cs.CATALOGO[r]["confirma_ligar"], cs.CATALOGO[r]["confirma_desligar"]),
                         (False, "texto", True, False))

    def test_chaves_da_etiqueta_do_portal_e_da_leitura_pela_camera_estao_no_grupo_do_galpao(self):
        etiqueta, camera = "estacao_impressao.anexar_etiqueta_portal.ativo", "wms.leitura_etiqueta.ativo"
        caminhos = list(cs.CATALOGO)
        self.assertEqual(caminhos.index(etiqueta), caminhos.index("estacao_impressao.informar_nf_portal.ativo") + 1)
        self.assertEqual(caminhos.index(camera), caminhos.index("notificacao_faltas_recebimento.ativo") + 1)
        for caminho in (etiqueta, camera):
            item = cs.CATALOGO[caminho]
            self.assertEqual((item["grupo"], item["padrao"], item["leitura"], item["confirma_ligar"],
                              item["confirma_desligar"]),
                             ("Galpão, Stokki e impressão", False, "bool", True, False), caminho)
            self.assertNotEqual(item["descricao"], item["rotulo"], caminho)   # tem descricao propria

    def test_sem_banco_e_sem_config_vale_o_padrao(self):
        for caminho, item in cs.CATALOGO.items():
            self.assertIs(cs.ligado({}, caminho), item["padrao"])
            self.assertIs(cs.ligado(None, caminho), item["padrao"])
        self.assertFalse(cs.DB_PATH.exists())           # leitura nao cria arquivo

    def test_config_vence_o_padrao(self):
        self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": True}}}, C))
        self.assertFalse(cs.ligado({"portal_cliente": {"envios": {"bloqueio_area_ativo": False}}}, B))

    def test_leituras(self):
        self.assertFalse(cs.ligado({"pix_motoristas": {"ativo": "false"}}, T))
        self.assertTrue(cs.ligado({"pix_motoristas": {"ativo": "sim"}}, T))
        self.assertFalse(cs.ligado({"stokki": {"devolucao_cancelamento": {"ativo": "true"}}}, E))
        self.assertTrue(cs.ligado({"stokki": {"devolucao_cancelamento": {"ativo": True}}}, E))
        self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": "false"}}}, C))  # bool(): como hoje

    def test_leitura_texto_estrito(self):
        # como ciencia_dedicado._ligado: True ou "true"/"sim"/"1" (strip + minusculas); o resto desliga
        D = "ciencia_dedicado.ativo"
        self.assertEqual(cs.CATALOGO[D]["leitura"], "texto_estrito")
        for valor, esperado in ((True, True), ("Sim ", True), (" TRUE", True), ("1", True),
                                ("yes", False), (1, False), ("false", False), (False, False), (None, False)):
            self.assertIs(cs.ligado({"ciencia_dedicado": {"ativo": valor}}, D), esperado, repr(valor))

    def test_folha_com_none_e_desligado_mas_secao_ausente_e_padrao(self):
        # YAML "ativo:" sem valor = None = desligado em todo ponto de leitura (bool(None), _parse_bool(None))
        for caminho in (B, T, E):
            partes = caminho.split(".")
            cfg = {}
            alvo = cfg
            for p in partes[:-1]:
                alvo = alvo.setdefault(p, {})
            alvo[partes[-1]] = None
            self.assertFalse(cs.ligado(cfg, caminho), caminho)
        self.assertTrue(cs.ligado({"portal_cliente": {"envios": None}}, B))     # secao None = padrao
        self.assertTrue(cs.ligado({"portal_cliente": {}}, B))                   # secao sem a chave = padrao

    def test_estado_com_folha_none_reporta_config_desligado(self):
        cfg = {"portal_cliente": {"envios": {"bloqueio_area_ativo": None}}}
        with cs.conectar() as conn:
            item = {i["caminho"]: i for i in cs.estado(conn, cfg)}[B]
        self.assertIs(item["valor_config"], False)
        self.assertEqual((item["origem"], item["ligado"]), ("config", False))

    def test_secao_que_nao_e_dict_nao_quebra(self):
        self.assertFalse(cs.ligado({"api_motorista": None}, C))
        self.assertFalse(cs.ligado({"api_motorista": "x"}, C))

    def test_caminho_fora_do_catalogo_levanta(self):
        with self.assertRaises(KeyError):
            cs.ligado({}, "nao.existe")

    def test_banco_corrompido_cai_no_config_e_loga(self):
        cs.DB_PATH.write_bytes(b"isto nao e sqlite")
        with self.assertLogs("chaves_sistema", level="WARNING"):
            self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": True}}}, C))

    def test_tabela_ausente_nao_loga_aviso(self):
        sqlite3.connect(cs.DB_PATH).close()             # banco valido, sem a tabela
        with self.assertNoLogs("chaves_sistema", level="WARNING"):
            self.assertFalse(cs.ligado({}, C))

    def test_consulta_mostra_fontes_e_chaves_yaml(self):
        linhas = {l["rotulo"]: l["valor"]
                  for l in cs.consulta({"planejamento": {"fonte_pool": "stokki"}}, raiz=self.tmp)}
        self.assertEqual(linhas["Pool do planejamento"], "Stokki")
        self.assertEqual(linhas["Resultado da expedição"], "Vuupt")
        self.assertEqual(linhas["Rotas do dia (planejamento)"], "Vuupt")
        self.assertEqual(linhas["Resultado do e-mail de entrega"], "Vuupt")
        self.assertEqual(linhas["Torre de Controle"], "Vuupt")

    def test_consulta_mostra_o_que_o_codigo_decide(self):
        def valores(config, yaml=""):
            (self.tmp / "chaves.yaml").write_text(yaml, encoding="utf-8")
            return {l["rotulo"]: l["valor"] for l in cs.consulta(config, raiz=self.tmp)}
        # fonte desconhecida ou fora das aceitas: cai pra Vuupt (nucleo.pool.fonte_pool / expedir_pedidos)
        v = valores({"planejamento": {"fonte_pool": " Freshhub "}, "expedicao": {"fonte_resultado": "stokki"}})
        self.assertEqual((v["Pool do planejamento"], v["Resultado da expedição"]), ("Freshhub", "Vuupt"))
        v = valores({"planejamento": {"fonte_pool": "nucleo"}, "expedicao": {"fonte_resultado": "NUCLEO"}})
        self.assertEqual((v["Pool do planejamento"], v["Resultado da expedição"]), ("Núcleo", "Núcleo"))
        v = valores({"planejamento": {"fonte_pool": "banana"}})
        self.assertEqual(v["Pool do planejamento"], "Vuupt")
        v = valores({"torre": {"fonte_dados": "nucleo"}, "planejamento": {"fonte_rotas_do_dia": "nucleo"},
                     "notificacao_entregas": {"fonte_resultado": "nucleo"}})
        self.assertEqual((v["Torre de Controle"], v["Rotas do dia (planejamento)"],
                          v["Resultado do e-mail de entrega"]), ("Núcleo", "Núcleo", "Núcleo"))

    def test_chaves_do_chaves_yaml_aparecem_na_tela_com_o_valor_do_arquivo(self):
        (self.tmp / "chaves.yaml").write_text(
            "expedicao:\n  reentrega_automatica: true\nfinalizar_rotas_entregues:\n  fechar_app_nao_iniciada: true\n",
            encoding="utf-8")
        with mock.patch.object(cs, "_RAIZ", self.tmp):
            itens = {i["caminho"]: i for i in cs.estado(cs.conectar(), {})}
        self.assertTrue(itens["expedicao.reentrega_automatica"]["ligado"])
        self.assertEqual(itens["expedicao.reentrega_automatica"]["origem"], "config")
        self.assertTrue(itens["finalizar_rotas_entregues.fechar_app_nao_iniciada"]["ligado"])
        self.assertFalse(itens["finalizar_rotas_entregues.fechar_nao_iniciada"]["ligado"])
        self.assertEqual(itens["finalizar_rotas_entregues.fechar_nao_iniciada"]["origem"], "padrao")

    def test_chaves_yaml_ilegivel_avisa_no_log(self):
        (self.tmp / "chaves.yaml").write_text("a: [", encoding="utf-8")
        with self.assertLogs("chaves_sistema", level="WARNING"):
            self.assertEqual(cs._dados_chaves_yaml(self.tmp), {})
        with self.assertNoLogs("chaves_sistema", level="WARNING"):   # arquivo ausente nao e erro
            self.assertEqual(cs._dados_chaves_yaml(self.tmp / "nao_existe"), {})

    def test_chaves_de_padrao_ligado_sao_exatamente_estas(self):
        # "nada muda no deploy": essas 17 ja valiam ligadas antes da tela; edicao acidental do catalogo quebra aqui
        ligadas = {"portal_cliente.envios.bloqueio_area_ativo", "portal_cliente.cotacao.considerar_retorno",
                   "portal_cliente.cotacao.abrir_chamado_no_aceite", "retiradas.ativo", "vigia_impressao.ativo",
                   "notificacao_faltas_recebimento.ativo", "documentacao_rota.ativo", "financeiro.ativo",
                   "whatsapp_notificacoes.avisar_chamados", "alertas_jobs.ativo", "notificacao_execucao.ativo",
                   "notificacoes_automaticas.ativo", "notificacao_em_rota.ativo", "notificacao_nfs_em_rota.ativo",
                   "resumo_diario_embarcador.ativo", "notificacao_pedidos_em_espera.ativo", "lalamove.sandbox",
                   "agente_logistica.apurar"}   # nova (25/12), nasce ligada: so grava nas tabelas do agente
        self.assertEqual({c for c, i in cs.CATALOGO.items() if i["padrao"]}, ligadas)
        for caminho in cs.CATALOGO:
            self.assertIs(cs.ligado({}, caminho), caminho in ligadas, caminho)


class TesteComBanco(Base):
    def setUp(self):
        super().setUp()
        self.conn = cs.conectar()
        self.addCleanup(self.conn.close)

    def test_tela_vence_o_config(self):
        cs.definir(self.conn, C, True, "hugo")
        self.assertTrue(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": False}}}, C))
        cs.definir(self.conn, C, False, "hugo")
        self.assertFalse(cs.ligado({"api_motorista": {"checklist_carregamento": {"ativo": True}}}, C))

    def test_seguir_config_apaga_o_registro(self):
        cs.definir(self.conn, C, True, "hugo")
        cs.seguir_config(self.conn, C, "hugo")
        self.assertFalse(cs.ligado({}, C))
        self.assertEqual([h["para"] for h in cs.historico(self.conn)], ["config", "ligado"])

    def test_caminho_fora_do_catalogo_levanta_ao_definir(self):
        with self.assertRaises(KeyError):
            cs.definir(self.conn, "nao.existe", True, "hugo")

    def test_cache_expira_e_definir_invalida_no_processo(self):
        self.assertFalse(cs.ligado({}, C))
        outro = sqlite3.connect(cs.DB_PATH)             # "outro processo": grava direto
        outro.execute("INSERT INTO chaves_sistema(caminho, ligado, por, em) VALUES (?,1,'x','2026-11-30 10:00:00')", (C,))
        outro.commit()
        outro.close()
        self.assertFalse(cs.ligado({}, C))              # ainda no cache
        with mock.patch("chaves_sistema.time.monotonic", return_value=time.monotonic() + cs.CACHE_SEGUNDOS + 1):
            self.assertTrue(cs.ligado({}, C))
        cs.definir(self.conn, C, False, "hugo")
        self.assertFalse(cs.ligado({}, C))              # definir() invalida na hora

    def test_ignorar_tela_por_variavel_de_ambiente(self):
        cs.definir(self.conn, C, True, "hugo")
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}):
            self.assertFalse(cs.ligado({}, C))

    def test_definir_o_mesmo_valor_nao_duplica_historico(self):
        cs.definir(self.conn, C, True, "hugo")
        cs.definir(self.conn, C, True, "hugo")
        self.assertEqual(len(cs.historico(self.conn)), 1)

    def test_estado_origem_divergencia_e_avisos(self):
        config = {"portal_cliente": {"alteracao_entrega": {"ativo": True, "piloto_cnpjs": ["1"]},
                                     "cotacao": {"forcar_destino": "x@y"}}}
        cs.definir(self.conn, "portal_cliente.alteracao_entrega.ativo", False, "hugo")
        por = {i["caminho"]: i for i in cs.estado(self.conn, config)}
        a = por["portal_cliente.alteracao_entrega.ativo"]
        self.assertEqual((a["ligado"], a["origem"], a["por"], a["valor_config"], a["diverge"], a["piloto"]),
                         (False, "tela", "hugo", True, True, True))
        self.assertTrue(por["portal_cliente.cotacao.considerar_retorno"]["destino_teste"])
        self.assertEqual(por[C]["origem"], "padrao")
        self.assertIsNone(por[C]["valor_config"])
        self.assertEqual(list(por), list(cs.CATALOGO))  # ordem do catalogo


class TesteLeituraRobusta(Base):
    """Erro de banco depois de uma leitura boa: vale a tela que ja foi lida, nao o config."""

    CONFIG_LIGADO = {"api_motorista": {"checklist_carregamento": {"ativo": True}}}

    def setUp(self):
        super().setUp()
        self.conn = cs.conectar()
        self.addCleanup(self.conn.close)
        self.relogio = [1000.0]
        patcher = mock.patch("chaves_sistema.time.monotonic", side_effect=lambda: self.relogio[0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _passa(self, segundos):
        self.relogio[0] += segundos

    def test_erro_depois_de_leitura_boa_mantem_o_valor_da_tela(self):
        cs.definir(self.conn, C, False, "hugo")          # tela desligada, config ligado
        self.assertFalse(cs.ligado(self.CONFIG_LIGADO, C))
        self._passa(cs.CACHE_SEGUNDOS + 1)
        with mock.patch("chaves_sistema.sqlite3.connect", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("chaves_sistema", level="WARNING"):
                self.assertFalse(cs.ligado(self.CONFIG_LIGADO, C))
            cs.limpar_cache()                             # limpar_cache nao apaga o ultimo valor lido
            with self.assertLogs("chaves_sistema", level="WARNING"):
                self.assertFalse(cs.ligado(self.CONFIG_LIGADO, C))

    def test_erro_sem_leitura_boa_antes_vale_o_config(self):
        cs.limpar_cache()
        with mock.patch("chaves_sistema.sqlite3.connect", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("chaves_sistema", level="WARNING"):
                self.assertTrue(cs.ligado(self.CONFIG_LIGADO, C))

    def test_erro_e_cacheado_e_o_banco_volta_sozinho(self):
        cs.definir(self.conn, C, False, "hugo")
        cs.ligado(self.CONFIG_LIGADO, C)
        self._passa(cs.CACHE_SEGUNDOS + 1)
        with mock.patch("chaves_sistema.sqlite3.connect", side_effect=sqlite3.OperationalError("locked")) as con:
            with self.assertLogs("chaves_sistema", level="WARNING"):
                cs.ligado(self.CONFIG_LIGADO, C)
            cs.ligado(self.CONFIG_LIGADO, C)
            self.assertEqual(con.call_count, 1)           # o erro tambem vale pela janela do cache
        self._passa(cs.CACHE_SEGUNDOS + 1)
        outro = sqlite3.connect(cs.DB_PATH)
        outro.execute("UPDATE chaves_sistema SET ligado=1")
        outro.commit()
        outro.close()
        self.assertTrue(cs.ligado(self.CONFIG_LIGADO, C))

    def test_validade_do_cache_conta_depois_da_leitura(self):
        real = sqlite3.connect

        def lenta(*a, **kw):
            self._passa(10)                               # leitura lenta (banco travado ate dar timeout)
            return real(*a, **kw)

        with mock.patch("chaves_sistema.sqlite3.connect", side_effect=lenta) as con:
            cs.ligado({}, C)
            self._passa(2)                                # 2 s depois do fim da leitura: ainda vale
            cs.ligado({}, C)
            self.assertEqual(con.call_count, 1)
            self._passa(cs.CACHE_SEGUNDOS)
            cs.ligado({}, C)
            self.assertEqual(con.call_count, 2)

    def test_erro_de_so_ao_checar_o_arquivo_nao_levanta(self):
        with mock.patch.object(type(cs.DB_PATH), "exists", side_effect=PermissionError("negado")):
            with self.assertLogs("chaves_sistema", level="WARNING"):
                self.assertTrue(cs.ligado(self.CONFIG_LIGADO, C))

    def test_so_o_valor_1_ignora_a_tela_e_avisa_uma_vez(self):
        cs.definir(self.conn, C, True, "hugo")
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "0"}):
            self.assertTrue(cs.ligado({}, C))
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": ""}):
            self.assertTrue(cs.ligado({}, C))
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}),                 mock.patch.object(cs, "_avisou_ignorar", False):
            with self.assertLogs("chaves_sistema", level="WARNING"):
                self.assertFalse(cs.ligado({}, C))
            with self.assertNoLogs("chaves_sistema", level="WARNING"):
                self.assertFalse(cs.ligado({}, C))


if __name__ == "__main__":
    unittest.main()

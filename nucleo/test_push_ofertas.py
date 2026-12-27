# -*- coding: utf-8 -*-
"""
test_push_ofertas.py

Push de oferta de rota aberta (nucleo/push_ofertas.py). SQLite temporario, sem rede: a lista de
ofertas do app e o envio ao Expo sao de mentira.
    python -m unittest nucleo.test_push_ofertas -v
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

import chaves_sistema
from nucleo import auth_motorista as auth, banco, oferta_detalhe, operacao, push_ofertas

TOKEN = "ExponentPushToken[abc]"
LIGADA = {"api_motorista": {"push_ofertas": {"ativo": True}}}


class TestPushOfertas(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        self._db.start()
        self.conn = banco.conectar()
        for agente, cpf, token in ((1, "11111111111", TOKEN), (2, "22222222222", None), (3, "33333333333", "lixo")):
            auth.criar_ou_atualizar_motorista(self.conn, cpf, f"Motorista {agente}", "123456", agent_id=agente, tipo_veiculo="FIORINO")
            self.conn.execute("UPDATE motoristas SET push_token = ? WHERE agent_id = ?", (token, agente))
        self.conn.execute("CREATE TABLE ofertas_rota (rascunho_id INTEGER PRIMARY KEY, criado_em TEXT)")
        self.conn.execute("INSERT INTO ofertas_rota VALUES (10, '2026-12-23 10:00:00')")
        self.conn.execute("CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, nome TEXT, tipo_veiculo TEXT, start_at TEXT, "
                          "km_estimado REAL, km_volta_estimado REAL, km_fonte_estimativa TEXT)")
        self.conn.execute("CREATE TABLE rascunhos_parada (rascunho_id INTEGER, ordem INTEGER, codigo TEXT, endereco TEXT, "
                          "latitude REAL, longitude REAL, volume_caixas INTEGER)")
        self.conn.execute("INSERT INTO rascunhos_rota VALUES (10, 'Rota 1', 'FIORINO', '2026-12-29 07:00:00', 40, 10, 'GOOGLE')")
        self.conn.execute("INSERT INTO rascunhos_parada VALUES (10, 1, '#PS-1', 'Rua A, 1, Centro, Santos - SP', -23.9, -46.3, 3)")
        auth.criar_ou_atualizar_motorista(self.conn, "44444444444", "Teste", "123456", agent_id=28438, tipo_veiculo="FIORINO")
        self.conn.execute("UPDATE motoristas SET telefone = '11999990000' WHERE agent_id = 28438")
        self.conn.commit()
        self.abertas = [{"rascunho_id": 10, "data_alvo": "2026-12-29", "resumo": {}, "status": "ABERTA"}]
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._db.stop)
        self.addCleanup(self.conn.close)
        p = mock.patch.object(operacao, "listar_ofertas", lambda conn, agent_id: {"abertas": self.abertas, "minhas": []})
        p.start()
        self.addCleanup(p.stop)
        self.enviados = []

    def _enviar(self, mensagens):
        self.enviados.extend(mensagens)
        return [{"status": "ok", "id": f"t{i}"} for i, _ in enumerate(mensagens)]

    def _rodar(self, config=LIGADA, **kw):
        with mock.patch.object(chaves_sistema, "_registros_da_tela", return_value={}):
            return push_ofertas.rodar(self.conn, config, enviar=self._enviar, **kw)

    def test_avisa_so_quem_tem_token_valido_e_so_uma_vez(self):
        r = self._rodar()
        self.assertEqual((r["motoristas"], r["enviados"]), (1, 1))
        self.assertEqual(self.enviados[0]["to"], TOKEN)
        self.assertEqual(self.enviados[0]["data"], {"tela": "ofertas"})
        self.assertIn("29/12", self.enviados[0]["body"])
        self.assertEqual(self._rodar()["enviados"], 0)
        self.assertEqual(len(self.enviados), 1)

    def test_republicar_avisa_de_novo(self):
        self._rodar()
        self.conn.execute("UPDATE ofertas_rota SET criado_em = '2026-12-23 10:30:00' WHERE rascunho_id = 10")
        self.conn.commit()
        self.assertEqual(self._rodar()["enviados"], 1)

    def test_varias_novas_vao_num_push_so(self):
        self.conn.execute("INSERT INTO ofertas_rota VALUES (11, '2026-12-23 10:05:00')")
        self.conn.commit()
        self.abertas.append({"rascunho_id": 11, "data_alvo": "2026-12-30", "resumo": {}, "status": "ABERTA"})
        self._rodar()
        self.assertEqual(len(self.enviados), 1)
        self.assertIn("2 rotas", self.enviados[0]["body"])

    def test_chave_desligada_nao_envia_nem_registra(self):
        r = self._rodar({"api_motorista": {"push_ofertas": {"ativo": False}}})
        self.assertEqual(r["enviados"], 0)
        self.assertEqual(self.enviados, [])
        self.assertIsNone(self.conn.execute("SELECT name FROM sqlite_master WHERE name='nucleo_push_ofertas'").fetchone())

    def test_modo_teste_nao_envia_nem_grava(self):
        with mock.patch("builtins.print"):
            r = self._rodar(modo_teste=True)
        self.assertEqual((r["motoristas"], r["enviados"]), (1, 0))
        self.assertEqual(self.enviados, [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM nucleo_push_ofertas").fetchone()[0], 0)

    def test_falha_de_rede_nao_grava_e_tenta_de_novo(self):
        def quebra(_):
            raise OSError("sem rede")
        with mock.patch.object(chaves_sistema, "_registros_da_tela", return_value={}):
            r = push_ofertas.rodar(self.conn, LIGADA, enviar=quebra)
        self.assertEqual((r["enviados"], r["erros"]), (0, 1))
        self.assertEqual(self._rodar()["enviados"], 1)

    def test_token_morto_e_apagado(self):
        def morto(msgs):
            return [{"status": "error", "message": "x", "details": {"error": "DeviceNotRegistered"}}]
        with mock.patch.object(chaves_sistema, "_registros_da_tela", return_value={}):
            r = push_ofertas.rodar(self.conn, LIGADA, enviar=morto)
        self.assertEqual(r["erros"], 1)
        self.assertIsNone(self.conn.execute("SELECT push_token FROM motoristas WHERE agent_id = 1").fetchone()[0])

    def test_detalhe_aberto_a_todo_motorista_e_a_trava_volta_pro_piloto(self):
        self.assertIsNone(oferta_detalhe.detalhe(self.conn, None, 10))                    # sem agente nunca
        self.assertIsNotNone(oferta_detalhe.detalhe(self.conn, 1, 10)["valor_aproximado"])   # Hugo, 24/12: aberto a todos
        with mock.patch.object(oferta_detalhe, "ABERTO_A_TODOS", False):
            self.assertIsNone(oferta_detalhe.detalhe(self.conn, 1, 10))
            self.assertIsNotNone(oferta_detalhe.detalhe(self.conn, 28438, 10))

    def test_detalhe_com_valor_endereco_e_beneficios(self):
        d = oferta_detalhe.detalhe(self.conn, 28438, 10)
        self.assertEqual(d["saida"], "07:00")
        self.assertEqual(d["paradas"][0]["endereco"], "Rua A, 1, Centro, Santos - SP")
        self.assertIn("Pedágio e descarga", d["beneficios"])
        self.assertIsNotNone(d["valor_aproximado"])
        self.assertIsNone(oferta_detalhe.detalhe(self.conn, 28438, 999))
        self.assertFalse(d["minha"])

    def test_detalhe_da_rota_ja_escolhida_avisa_que_e_minha(self):
        minhas = [{"rascunho_id": 10, "data_alvo": "2026-12-29", "resumo": {}, "status": "ESCOLHIDA"}]
        with mock.patch.object(operacao, "listar_ofertas", lambda conn, agent_id: {"abertas": [], "minhas": minhas}):
            self.assertTrue(oferta_detalhe.detalhe(self.conn, 28438, 10)["minha"])

    def _ruas(self, total, volta):
        """Google de mentira: km pelas ruas e um desenho de 3 pontos; conta as chamadas."""
        from types import SimpleNamespace
        self.chamadas = 0

        def km(base, coords, api_key, **kw):
            self.chamadas += 1
            return SimpleNamespace(total_km=total, volta_km=volta, fonte=oferta_detalhe.km_rodoviario.FONTE_GOOGLE)
        a = mock.patch.object(oferta_detalhe.km_rodoviario, "calcular_km", km)
        b = mock.patch.object(oferta_detalhe.km_rodoviario, "tracar_google", lambda pontos, chave, **kw: [(-23.5, -46.6), (-23.7, -46.5), (-23.9, -46.3)])
        a.start(); b.start()
        self.addCleanup(a.stop); self.addCleanup(b.stop)

    def test_fora_da_grande_sp_o_km_conta_a_volta_ate_a_base(self):
        self._ruas(200.0, 80.0)                      # a parada do setUp fica em Santos
        d = oferta_detalhe.detalhe(self.conn, 28438, 10, "chave")
        self.assertEqual((d["km"], d["volta_conta"]), (200.0, True))
        self.assertEqual(d["caminho"], [[-23.5, -46.6], [-23.7, -46.5], [-23.9, -46.3]])
        oferta_detalhe.detalhe(self.conn, 28438, 10, "chave")
        self.assertEqual(self.chamadas, 1)           # km e desenho ficam guardados

    def test_dentro_da_grande_sp_a_volta_nao_entra(self):
        self._ruas(60.0, 25.0)
        self.conn.execute("UPDATE rascunhos_parada SET latitude = -23.56, longitude = -46.65")
        self.conn.commit()
        d = oferta_detalhe.detalhe(self.conn, 28438, 10, "chave")
        self.assertEqual((d["km"], d["volta_conta"]), (35.0, False))

    def test_parada_trocada_refaz_o_km(self):
        self._ruas(200.0, 80.0)
        oferta_detalhe.detalhe(self.conn, 28438, 10, "chave")
        self.conn.execute("UPDATE rascunhos_parada SET latitude = -24.0")
        self.conn.commit()
        oferta_detalhe.detalhe(self.conn, 28438, 10, "chave")
        self.assertEqual(self.chamadas, 2)

    def test_whatsapp_so_pro_piloto_uma_vez_com_link_direto(self):
        enviados = []

        def zap(oferta_id, agent_id, telefone, texto, config, **kw):
            enviados.append((agent_id, telefone, texto))
            return "enviado"
        self.assertEqual(push_ofertas.whatsapp_motoristas(self.conn, LIGADA, enviar=zap), 1)
        self.assertEqual(push_ofertas.whatsapp_motoristas(self.conn, LIGADA, enviar=zap), 0)
        self.assertEqual([e[0] for e in enviados], [28438])
        self.assertIn("/motorista/abrir/oferta/10", enviados[0][2])
        self.assertIn("Valor: R$", enviados[0][2])

    def test_whatsapp_com_envio_real_vai_pra_todo_motorista_com_telefone_uma_vez(self):
        # Hugo, 24/12: aberto a todos; so quando o config manda pro numero do proprio motorista (chave vazia)
        real = {"api_motorista": {"push_ofertas": {"ativo": True}, "rota_sem_aceite": {"forcar_destino_whatsapp": ""}}}
        self.conn.execute("UPDATE motoristas SET telefone = '11988880001' WHERE agent_id = 1")
        self.conn.commit()
        enviados = []

        def zap(oferta_id, agent_id, telefone, texto, config, **kw):
            enviados.append(agent_id)
            return "enviado"
        self.assertEqual(push_ofertas.whatsapp_motoristas(self.conn, real, enviar=zap), 2)
        self.assertEqual(push_ofertas.whatsapp_motoristas(self.conn, real, enviar=zap), 0)
        self.assertEqual(enviados, [1, 28438])                       # 2 e 3 nao tem telefone
        piloto = {"api_motorista": {"push_ofertas": {"ativo": True}, "rota_sem_aceite": {"forcar_destino_whatsapp": "5511999990000"}}}
        self.conn.execute("DELETE FROM nucleo_push_ofertas")
        self.conn.commit()
        enviados.clear()
        push_ofertas.whatsapp_motoristas(self.conn, piloto, enviar=zap)
        self.assertEqual(enviados, [28438])                          # desvio de teste ligado: so o piloto, sem copia por motorista

    def test_canal_fora_para_a_rodada_no_primeiro_motorista(self):
        real = {"api_motorista": {"push_ofertas": {"ativo": True}, "rota_sem_aceite": {"forcar_destino_whatsapp": ""}}}
        self.conn.execute("UPDATE motoristas SET telefone = '11988880001' WHERE agent_id IN (1, 2)")
        self.conn.commit()
        tentados = []

        def zap(oferta_id, agent_id, telefone, texto, config, **kw):
            tentados.append(agent_id)
            return "falhou"
        self.assertEqual(push_ofertas.whatsapp_motoristas(self.conn, real, enviar=zap), 0)
        self.assertEqual(tentados, [1])

    def test_proximo_pagamento_dia_11_ou_26_e_dia_util(self):
        from datetime import date
        f = oferta_detalhe.proximo_pagamento
        self.assertEqual(f(date(2026, 12, 29)), date(2027, 1, 11))    # segunda
        self.assertEqual(f(date(2026, 12, 5)), date(2026, 12, 11))    # sexta
        self.assertEqual(f(date(2027, 1, 12)), date(2027, 1, 26))     # terça
        self.assertEqual(f(date(2026, 7, 5)), date(2026, 7, 13))      # 11/07 é sábado: segunda
        self.assertEqual(f(date(2026, 12, 11)), date(2026, 12, 28))   # 26/12 é sábado: segunda
        self.assertEqual(oferta_detalhe.texto_pagamento("2026-12-29"), "segunda-feira, 11/01")

    def test_whatsapp_desligado_tenta_de_novo(self):
        self.assertEqual(push_ofertas.whatsapp_motoristas(self.conn, LIGADA, enviar=lambda *a, **k: "desligado"), 0)
        self.assertEqual(push_ofertas.whatsapp_motoristas(self.conn, LIGADA, enviar=lambda *a, **k: "enviado"), 1)

    def test_whatsapp_nao_enviado_nao_repete_e_a_assinatura_leva_a_publicacao(self):
        chamadas = []

        def enviar(*a, **k):
            chamadas.append(k.get("assinatura"))
            return "nao_enviado"
        push_ofertas.whatsapp_motoristas(self.conn, LIGADA, enviar=enviar)
        push_ofertas.whatsapp_motoristas(self.conn, LIGADA, enviar=enviar)      # rodada seguinte: nao tenta de novo
        self.assertEqual(len(chamadas), len(set(chamadas)))
        for assinatura in chamadas:
            self.assertRegex(assinatura, r"^oferta_rota:\d+:\d+:.+")       # termina na versao da publicacao


if __name__ == "__main__":
    unittest.main()

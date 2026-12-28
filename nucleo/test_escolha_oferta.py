# -*- coding: utf-8 -*-
"""
Testes de nucleo/escolha_oferta.py (Hugo, 24/12): motorista pegou a rota ofertada -> aviso a equipe;
"Confirmar motorista" no card -> comunicado de rota confirmada ao motorista, por push e WhatsApp.

    py -3.11 -m unittest nucleo.test_escolha_oferta -v
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from nucleo import auth_motorista as auth, banco, escolha_oferta as eo, oferta_detalhe  # noqa: E402

ROTA, AGENTE, OUTRO = 3741, 4343, 5151
TOKEN = "ExponentPushToken[abc]"


class TestEscolhaOferta(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        p.start()
        self.addCleanup(p.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        self.conn.execute("""CREATE TABLE ofertas_rota (id INTEGER PRIMARY KEY, rascunho_id INTEGER UNIQUE, data_alvo TEXT,
                             resumo_json TEXT, agent_ids_elegiveis TEXT, status TEXT DEFAULT 'ABERTA', escolhido_por INTEGER,
                             escolhido_em TEXT, criado_em TEXT, sincronizado_em TEXT, aplicado_em TEXT)""")
        self.conn.execute("CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, start_at TEXT)")
        self.data = (date.today() + timedelta(days=3)).isoformat()
        self.conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, criado_em) VALUES (?, ?, ?, '[]', 'v1')",
                          (ROTA, self.data, json.dumps({"total_paradas": 1, "regiao": "ZONA OESTE"})))
        self.conn.execute("INSERT INTO rascunhos_rota (id, start_at) VALUES (?, ?)", (ROTA, f"{self.data} 09:00:00"))
        auth.criar_ou_atualizar_motorista(self.conn, "12345678901", "joao da silva", "123456", agent_id=AGENTE, tipo_veiculo="VUC")
        auth.criar_ou_atualizar_motorista(self.conn, "98765432100", "Maria Souza", "123456", agent_id=OUTRO, tipo_veiculo="FIORINO")
        self.conn.execute("UPDATE motoristas SET telefone = '11998765432', push_token = ? WHERE agent_id = ?", (TOKEN, AGENTE))
        self.conn.commit()
        self.agora = datetime.now()
        self.equipe, self.pushes, self.whats = [], [], []
        self.situacao_equipe = self.situacao_whats = "enviado"

    # ── apoio ──
    def _escolher(self, agente=AGENTE, quando="2026-12-24 20:31:00"):
        self.conn.execute("UPDATE ofertas_rota SET status = 'ESCOLHIDA', escolhido_por = ?, escolhido_em = ? WHERE rascunho_id = ?",
                          (agente, quando, ROTA))
        self.conn.commit()

    def _despachar(self, config, origem, tipo, texto, assinatura):
        self.equipe.append((origem, tipo, texto, assinatura))
        return self.situacao_equipe

    def _push(self, mensagens):
        self.pushes.extend(mensagens)
        return [{"status": "ok", "id": "t1"} for _ in mensagens]

    def _whatsapp(self, oferta_id, agent_id, telefone, texto, config, **kw):
        self.whats.append({"oferta": oferta_id, "agente": agent_id, "telefone": telefone, "texto": texto, **kw})
        return self.situacao_whats

    def _rodar(self, **kw):
        return eo.rodar(self.conn, {}, despachar=self._despachar, enviar_push=self._push, enviar_whatsapp=self._whatsapp,
                        agora=kw.pop("agora", self.agora), **kw)

    def _linha(self):
        return dict(self.conn.execute("SELECT * FROM ofertas_escolhas WHERE rascunho_id = ?", (ROTA,)).fetchone())

    # ── desfazer a escolha (Hugo, 27/12) ──
    def _preparar_desfazer(self, confirmar=True):
        for col in ("nome TEXT", "status TEXT", "agent_id INTEGER", "vehicle_id INTEGER", "motorista_nome TEXT", "atualizado_em TEXT"):
            self.conn.execute(f"ALTER TABLE rascunhos_rota ADD COLUMN {col}")
        self.conn.execute("UPDATE rascunhos_rota SET nome = 'Rota 1', status = 'RASCUNHO', agent_id = ?, motorista_nome = 'joao'", (AGENTE,))
        self._escolher()
        self.conn.execute("UPDATE ofertas_rota SET aplicado_em = 'x', agent_ids_elegiveis = ?", (json.dumps([AGENTE, OUTRO]),))
        self.conn.commit()
        self._rodar()
        if confirmar:
            eo.confirmar(self.conn, ROTA, "hugo")
            self._rodar()
        self.pushes.clear()
        self.whats.clear()

    def test_desfazer_confirmado_libera_a_rota_e_avisa_o_motorista(self):
        self._preparar_desfazer()
        self.assertEqual(eo.desfazer(self.conn, ROTA, "hugo"), {"ok": True, "motorista": "joao da silva"})
        r = self.conn.execute("SELECT status, agent_id, motorista_nome FROM rascunhos_rota").fetchone()
        self.assertEqual(tuple(r), ("RASCUNHO", None, None))
        o = self.conn.execute("SELECT status, agent_ids_elegiveis, sincronizado_em FROM ofertas_rota").fetchone()
        self.assertEqual((o[0], json.loads(o[1]), o[2]), ("CANCELADA", [OUTRO], None))
        self.assertTrue(eo.foi_recusado(self.conn, ROTA, AGENTE))
        self._rodar()
        self.assertEqual((len(self.pushes), len(self.whats)), (1, 1))
        self.assertIn("retirada", self.whats[0]["texto"])
        self.assertTrue(self.whats[0]["assinatura"].startswith("rota_retirada:"))
        self._rodar()
        self.assertEqual((len(self.pushes), len(self.whats)), (1, 1))

    def test_desfazer_antes_de_confirmar_tambem_avisa(self):
        self._preparar_desfazer(confirmar=False)
        self.assertTrue(eo.desfazer(self.conn, ROTA, "hugo")["ok"])
        self._rodar()
        self.assertEqual(len(self.whats), 1)

    def test_nao_desfaz_rota_em_envio(self):
        self._preparar_desfazer()
        self.conn.execute("UPDATE rascunhos_rota SET status = 'ENVIADO'")
        self.conn.commit()
        r = eo.desfazer(self.conn, ROTA, "hugo")
        self.assertFalse(r["ok"])
        self.assertEqual(self.conn.execute("SELECT status FROM ofertas_rota").fetchone()[0], "ESCOLHIDA")

    # ── aviso a equipe ──
    def test_oferta_aberta_nao_avisa_ninguem(self):
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 0})
        self.assertEqual((self.equipe, self.pushes, self.whats), ([], [], []))

    def test_rota_pega_avisa_a_equipe_uma_vez_com_quem_pegou(self):
        self._escolher()
        self.assertEqual(self._rodar(), {"equipe": 1, "comunicados": 0})
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 0})          # rodada seguinte: nada de novo
        self.assertEqual(len(self.equipe), 1)
        origem, tipo, texto, assinatura = self.equipe[0]
        self.assertEqual((origem, tipo, assinatura), ("escolha_oferta", "rota_escolhida", f"rota_escolhida:{ROTA}:{AGENTE}"))
        for trecho in ("Motorista pegou rota ofertada", "joao da silva", "11998765432", "VUC", "1 entrega", "ZONA OESTE", "Aprovar ou recusar",
                       f"https://app.freshhub.com.br/painel/aprovacoes?rota={ROTA}"):
            self.assertIn(trecho, texto)
        self.assertEqual((self.pushes, self.whats), ([], []))                     # o motorista so e avisado depois do clique

    def test_desistiu_e_outro_pegou_avisa_de_novo(self):
        self._escolher()
        self._rodar()
        self._escolher(OUTRO, "2026-12-24 21:00:00")
        self.assertEqual(self._rodar()["equipe"], 1)
        self.assertIn("Maria Souza", self.equipe[1][2])

    def test_rota_de_dia_que_ja_passou_nao_avisa(self):
        self._escolher()
        self.conn.execute("UPDATE ofertas_rota SET data_alvo = ?", ((date.today() - timedelta(days=1)).isoformat(),))
        self.conn.commit()
        self.assertEqual(self._rodar()["equipe"], 0)
        self.assertEqual(self.equipe, [])

    def test_gateway_fora_tenta_de_novo_e_para_depois_do_prazo(self):
        self._escolher()
        self.situacao_equipe = "falhou"
        self._rodar()
        self._rodar()
        self.assertEqual(len(self.equipe), 2)                                      # tentou nas duas rodadas
        self.assertIsNone(self._linha()["equipe_aviso"])
        self._rodar(agora=self.agora + timedelta(minutes=eo.MINUTOS_RETENTAR + 1))
        self.assertEqual(self._linha()["equipe_aviso"], "falhou")                  # passou do prazo: fica registrado e para
        self._rodar(agora=self.agora + timedelta(minutes=eo.MINUTOS_RETENTAR + 2))
        self.assertEqual(len(self.equipe), 3)

    def test_canal_desligado_registra_e_nao_repete(self):
        self._escolher()
        self.situacao_equipe = "desligado"
        self._rodar()
        self._rodar()
        self.assertEqual((len(self.equipe), self._linha()["equipe_aviso"]), (1, "desligado"))

    # ── confirmar ──
    def test_confirmar_sem_escolha_recusa_com_o_motivo(self):
        r = eo.confirmar(self.conn, ROTA, "hugom")
        self.assertFalse(r["ok"])
        self.assertIn("Ninguém pegou essa rota", r["erro"])
        self.assertFalse(eo.confirmar(self.conn, 999, "hugom")["ok"])

    def test_confirmar_manda_push_e_whatsapp_pro_motorista_uma_vez(self):
        self._escolher()
        self._rodar()
        self.assertEqual(eo.confirmar(self.conn, ROTA, "hugom"), {"ok": True, "motorista": "joao da silva"})
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 1})
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 0})
        self.assertEqual((len(self.pushes), len(self.whats)), (1, 1))
        push = self.pushes[0]
        dia = date.fromisoformat(self.data)
        self.assertEqual((push["to"], push["title"], push["data"]), (TOKEN, "Rota confirmada", {"tela": "ofertas"}))
        self.assertIn(f"{dia:%d/%m}", push["body"])
        w = self.whats[0]
        self.assertEqual((w["oferta"], w["agente"], w["telefone"], w["confirmada"]), (ROTA, AGENTE, "11998765432", True))
        self.assertEqual(w["assinatura"], f"rota_confirmada:{ROTA}:{AGENTE}:2026-12-24 20:31:00")
        for trecho in ("Olá, Joao!", "está confirmada pela Fresh Log", "Casa Verde Alta", "saída 09:00", "1 entrega", "ZONA OESTE", eo.LINK_APP):
            self.assertIn(trecho, w["texto"])
        linha = self._linha()
        self.assertEqual((linha["confirmado_por"], linha["push"], linha["whatsapp"]), ("hugom", "enviado", "enviado"))
        self.assertIsNotNone(linha["comunicado_em"])

    def test_confirmar_duas_vezes_recusa_a_segunda(self):
        self._escolher()
        self.assertTrue(eo.confirmar(self.conn, ROTA, "hugom")["ok"])
        r = eo.confirmar(self.conn, ROTA, "outra")
        self.assertFalse(r["ok"])
        self.assertIn("já foi confirmado", r["erro"])
        self.assertEqual(self._linha()["confirmado_por"], "hugom")

    def test_motorista_sem_app_recebe_so_o_whatsapp(self):
        self.conn.execute("UPDATE motoristas SET push_token = NULL WHERE agent_id = ?", (AGENTE,))
        self._escolher()
        eo.confirmar(self.conn, ROTA, "hugom")
        self._rodar()
        linha = self._linha()
        self.assertEqual((self.pushes, len(self.whats), linha["push"], linha["whatsapp"]), ([], 1, "sem_app", "enviado"))

    def test_reenviar_manda_so_o_canal_que_nao_saiu(self):
        # telefone errado no cadastro (caso real de 25/12): fecha como numero_sem_whatsapp e nao tentaria de novo
        self._escolher()
        self.assertIn("ainda não foi confirmado", eo.reenviar(self.conn, ROTA, "hugom")["erro"])
        eo.confirmar(self.conn, ROTA, "hugom")
        self.assertIn("ainda está saindo", eo.reenviar(self.conn, ROTA, "hugom")["erro"])
        self.situacao_whats = "numero_sem_whatsapp"
        self._rodar()
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 0})                 # final: nao tenta sozinho
        self.conn.execute("UPDATE motoristas SET telefone = '11912345678' WHERE agent_id = ?", (AGENTE,))
        self.conn.commit()
        self.assertEqual(eo.reenviar(self.conn, ROTA, "outra"), {"ok": True, "motorista": "joao da silva"})
        linha = self._linha()
        self.assertEqual((linha["push"], linha["whatsapp"], linha["comunicado_em"], linha["confirmado_por"]),
                         ("enviado", None, None, "hugom"))
        self.situacao_whats = "enviado"
        self.assertEqual(self._rodar(agora=self.agora + timedelta(hours=3)), {"equipe": 0, "comunicados": 1})
        self.assertEqual((len(self.pushes), len(self.whats)), (1, 2))                    # push nao repete
        self.assertEqual(self.whats[1]["telefone"], "11912345678")
        self.assertEqual((self._linha()["push"], self._linha()["whatsapp"]), ("enviado", "enviado"))
        r = eo.reenviar(self.conn, ROTA, "hugom")
        self.assertFalse(r["ok"])
        self.assertIn("já recebeu o comunicado", r["erro"])

    def test_reenviar_que_falha_de_novo_fecha_na_mesma_rodada(self):
        self._escolher()
        eo.confirmar(self.conn, ROTA, "hugom")
        self.situacao_whats = "sem_telefone"
        self._rodar()
        self.assertTrue(eo.reenviar(self.conn, ROTA, "hugom")["ok"])
        self.situacao_whats = "falhou"
        self.assertEqual(self._rodar(agora=self.agora + timedelta(hours=3)), {"equipe": 0, "comunicados": 1})
        self.assertEqual(self._linha()["whatsapp"], "falhou")                           # o botao volta no card

    def test_reenviar_sem_escolha_recusa_com_o_motivo(self):
        self.assertIn("Ninguém pegou essa rota", eo.reenviar(self.conn, ROTA, "hugom")["erro"])

    # ── fixo nao passa por aprovacao; esporadico espera na fila (Hugo, 25/12) ──
    def _fixo(self, agente=AGENTE):
        self.conn.execute("INSERT INTO bd_motoristas (NOME_MOTORISTA, CPF_MOTORISTA, ATIVO, AGENT_ID_VUUPT, POSICAO, criado_em, atualizado_em) "
                          "VALUES ('Joao', '12345678901', '1', ?, 'FIXO', '2026-12-01', '2026-12-01')", (str(agente),))
        self.conn.commit()

    def _elegiveis(self, *agentes):
        self.conn.execute("UPDATE ofertas_rota SET agent_ids_elegiveis = ? WHERE rascunho_id = ?",
                          (json.dumps([{"agent_id": a} for a in agentes]), ROTA))
        self.conn.commit()

    def _oferta(self):
        return self.conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (ROTA,)).fetchone()

    def test_motorista_fixo_e_confirmado_sozinho_e_ja_recebe_o_comunicado(self):
        self._fixo()
        self._escolher()
        self.assertEqual(self._rodar(), {"equipe": 1, "comunicados": 1})
        texto = self.equipe[0][2]
        self.assertIn("Motorista fixo pegou rota ofertada", texto)
        self.assertIn("Confirmado sozinho", texto)
        self.assertNotIn("Aprovar ou recusar", texto)
        linha = self._linha()
        self.assertEqual((linha["confirmado_por"], linha["push"], linha["whatsapp"]), (eo.AUTOMATICO, "enviado", "enviado"))
        self.assertIn(f"Pagamento: {oferta_detalhe.texto_pagamento(self.data, True)}", self.whats[0]["texto"])
        self.assertEqual(eo.contar_pendentes(self.conn), 0)
        fila = eo.fila_aprovacoes(self.conn)
        self.assertEqual((fila["pendentes"], len(fila["resolvidas"]), fila["resolvidas"][0]["automatico"]), ([], 1, True))

    def test_esporadico_espera_na_fila_de_aprovacoes(self):
        self._escolher()
        self._rodar()
        self.assertEqual(eo.contar_pendentes(self.conn), 1)
        fila = eo.fila_aprovacoes(self.conn)
        self.assertEqual(fila["resolvidas"], [])
        p = fila["pendentes"][0]
        self.assertEqual((p["rascunho_id"], p["motorista"], p["telefone"], p["veiculo"], p["fixo"], p["rotas_feitas"], p["pelo_link"]),
                         (ROTA, "joao da silva", "11998765432", "VUC", False, 0, False))
        self.assertEqual((p["entregas"], p["regiao"], p["saida"], p["escolhido_em"]), ("1 entrega", "ZONA OESTE", "09:00", "2026-12-24 20:31"))
        self.assertEqual(p["pagamento"], oferta_detalhe.texto_pagamento(self.data, False))
        eo.confirmar(self.conn, ROTA, "hugom")
        self._rodar()
        self.assertIn(f"Pagamento: {oferta_detalhe.texto_pagamento(self.data, False)}", self.whats[0]["texto"])
        fila = eo.fila_aprovacoes(self.conn)
        self.assertEqual((fila["pendentes"], fila["resolvidas"][0]["confirmado_por"], fila["resolvidas"][0]["automatico"]), ([], "hugom", False))

    def test_pagamento_do_fixo_fecha_por_periodo_e_o_do_esporadico_e_o_proximo_11_ou_26(self):
        pg = oferta_detalhe.proximo_pagamento
        fixo = {date(2027, 1, 5): date(2027, 1, 26), date(2027, 1, 9): date(2027, 1, 26),       # 25 a 9 -> dia 26
                date(2027, 1, 10): date(2027, 2, 11), date(2027, 1, 24): date(2027, 2, 11),     # 10 a 24 -> dia 11 seguinte
                date(2027, 1, 25): date(2027, 2, 26), date(2026, 12, 31): date(2027, 1, 26)}
        for rota, paga in fixo.items():
            self.assertEqual(pg(rota, fixo=True), paga, rota)
        self.assertEqual(pg(date(2027, 1, 10)), date(2027, 1, 11))
        self.assertEqual(pg(date(2027, 1, 12)), date(2027, 1, 26))
        self.assertEqual(pg(date(2027, 1, 26)), date(2027, 2, 11))

    # ── recusar ──
    def test_recusar_devolve_a_rota_pra_oferta_tira_o_motorista_e_avisa(self):
        self._elegiveis(AGENTE, OUTRO)
        self._escolher()
        self._rodar()
        self.assertEqual(eo.recusar(self.conn, ROTA, "hugom"), {"ok": True, "motorista": "joao da silva"})
        o = self._oferta()
        self.assertEqual((o["status"], o["escolhido_por"]), ("ABERTA", None))
        self.assertEqual([e["agent_id"] for e in json.loads(o["agent_ids_elegiveis"])], [OUTRO])     # ele nao pega de novo
        self.assertTrue(eo.foi_recusado(self.conn, ROTA, AGENTE))
        self.assertFalse(eo.foi_recusado(self.conn, ROTA, OUTRO))
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 1})
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 0})
        self.assertEqual((len(self.pushes), len(self.whats)), (1, 1))
        self.assertEqual(self.pushes[0]["title"], "Rota não confirmada")
        w = self.whats[0]
        self.assertEqual((w["telefone"], w["assinatura"], w["confirmada"]),
                         ("11998765432", f"rota_recusada:{ROTA}:{AGENTE}:2026-12-24 20:31:00", True))
        for trecho in ("Olá, Joao.", "não foi confirmada", "voltou para as ofertas", eo.LINK_APP):
            self.assertIn(trecho, w["texto"])
        fila = eo.fila_aprovacoes(self.conn)
        r = fila["resolvidas"][0]
        self.assertEqual((fila["pendentes"], r["recusado_por"], r["push"], r["whatsapp"]), ([], "hugom", "enviado", "enviado"))
        self._escolher(OUTRO, "2026-12-24 21:00:00")                                               # outro pega: fila de novo
        self.assertEqual([p["motorista"] for p in eo.fila_aprovacoes(self.conn)["pendentes"]], ["Maria Souza"])

    def test_recusar_escolha_ja_aplicada_tira_o_motorista_do_rascunho(self):
        for coluna in ("nome TEXT", "status TEXT", "agent_id INTEGER", "vehicle_id INTEGER", "motorista_nome TEXT", "atualizado_em TEXT"):
            self.conn.execute(f"ALTER TABLE rascunhos_rota ADD COLUMN {coluna}")
        self.conn.execute("UPDATE rascunhos_rota SET nome = 'Rota 1', status = 'RASCUNHO', agent_id = ?, motorista_nome = 'joao'", (AGENTE,))
        self._elegiveis(AGENTE, OUTRO)
        self._escolher()
        self.conn.execute("UPDATE ofertas_rota SET aplicado_em = '2026-12-24 20:45:00'")
        self.conn.commit()
        self.assertTrue(eo.recusar(self.conn, ROTA, "hugom")["ok"])
        self.assertEqual(tuple(self.conn.execute("SELECT status, agent_id, motorista_nome FROM rascunhos_rota").fetchone()), ("OFERTADA", None, None))
        o = self._oferta()
        self.assertEqual((o["status"], o["escolhido_por"], o["aplicado_em"]), ("ABERTA", None, None))
        self.assertEqual([e["agent_id"] for e in json.loads(o["agent_ids_elegiveis"])], [OUTRO])
        self.assertTrue(eo.foi_recusado(self.conn, ROTA, AGENTE))

    def test_recusar_sem_escolha_ou_depois_de_confirmado_recusa_com_o_motivo(self):
        self.assertIn("Ninguém pegou essa rota", eo.recusar(self.conn, ROTA, "hugom")["erro"])
        self._escolher()
        eo.confirmar(self.conn, ROTA, "hugom")
        r = eo.recusar(self.conn, ROTA, "outra")
        self.assertFalse(r["ok"])
        self.assertIn("já foi confirmado", r["erro"])
        self.assertEqual(self._oferta()["status"], "ESCOLHIDA")
        self.assertFalse(eo.foi_recusado(self.conn, ROTA, AGENTE))

    def test_desistiu_depois_de_confirmado_nao_recebe_comunicado(self):
        self._escolher()
        eo.confirmar(self.conn, ROTA, "hugom")
        self.conn.execute("UPDATE ofertas_rota SET status = 'ABERTA', escolhido_por = NULL, escolhido_em = NULL")
        self.conn.commit()
        self._rodar()
        linha = self._linha()
        self.assertEqual((self.pushes, self.whats), ([], []))
        self.assertEqual((linha["push"], linha["whatsapp"]), (eo.DESFEITA, eo.DESFEITA))

    def test_whatsapp_que_falhou_tenta_de_novo_sem_repetir_o_push(self):
        self._escolher()
        eo.confirmar(self.conn, ROTA, "hugom")
        self.situacao_whats = "falhou"
        self.assertEqual(self._rodar()["comunicados"], 0)
        self.assertEqual((self._linha()["push"], self._linha()["whatsapp"]), ("enviado", None))
        self.situacao_whats = "enviado"
        self.assertEqual(self._rodar()["comunicados"], 1)
        self.assertEqual((len(self.pushes), len(self.whats)), (1, 2))

    def test_whatsapp_nao_enviado_e_final(self):
        self._escolher()
        eo.confirmar(self.conn, ROTA, "hugom")
        self.situacao_whats = "nao_enviado"
        self.assertEqual(self._rodar()["comunicados"], 1)
        self._rodar()
        self.assertEqual((len(self.whats), self._linha()["whatsapp"]), (1, "nao_enviado"))

    def test_push_com_erro_do_expo_fica_registrado(self):
        self._escolher()
        eo.confirmar(self.conn, ROTA, "hugom")
        eo.rodar(self.conn, {}, despachar=self._despachar, enviar_whatsapp=self._whatsapp, agora=self.agora,
                 enviar_push=lambda m: [{"status": "error", "details": {"error": "DeviceNotRegistered"}}])
        self.assertEqual(self._linha()["push"], "erro: DeviceNotRegistered")

    # ── card e modo teste ──
    def test_situacao_do_card_acompanha_cada_passo(self):
        self.assertEqual(eo.situacao_dos_cards(self.conn, [ROTA]), {})
        self._escolher()
        card = eo.situacao_dos_cards(self.conn, [ROTA, 1])[ROTA]
        self.assertEqual((card["motorista"], card["telefone"], card["escolhido_em"], card["confirmado_em"], card["comunicado"]),
                         ("joao da silva", "11998765432", "2026-12-24 20:31", "", False))
        eo.confirmar(self.conn, ROTA, "hugom")
        self._rodar()
        card = eo.situacao_dos_cards(self.conn, [ROTA])[ROTA]
        self.assertEqual((card["confirmado_por"], card["push"], card["whatsapp"], card["comunicado"]), ("hugom", "enviado", "enviado", True))
        self.assertEqual(len(card["confirmado_em"]), 16)
        self.assertEqual(eo.situacao_dos_cards(self.conn, []), {})

    def test_modo_teste_so_mostra(self):
        self._escolher()
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            self.assertEqual(self._rodar(modo_teste=True), {"equipe": 0, "comunicados": 0})
        self.assertIn("[modo teste] aviso a equipe", saida.getvalue())
        self.assertEqual((self.equipe, self.pushes, self.whats), ([], [], []))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ofertas_escolhas").fetchone()[0], 0)

    def test_banco_sem_tabela_de_ofertas_nao_quebra(self):
        self.conn.execute("DROP TABLE ofertas_rota")
        self.assertEqual(self._rodar(), {"equipe": 0, "comunicados": 0})
        self.assertEqual(eo.situacao_dos_cards(self.conn, [ROTA]), {})
        self.assertFalse(eo.confirmar(self.conn, ROTA, "hugom")["ok"])

    # ── escolher confirma presenca (Hugo, 27/12) ──
    def _presencas(self):
        return [tuple(r) for r in self.conn.execute("SELECT agent_id, data, disponivel FROM disponibilidade_motoristas")]

    def test_escolher_confirma_presenca_no_dia_da_rota(self):
        self._escolher()
        self._rodar()
        self._rodar()
        self.assertEqual(self._presencas(), [(AGENTE, self.data, 1)])

    def test_escolha_nao_sobrescreve_indisponivel_marcado_depois(self):
        self._escolher()
        self._rodar()
        self.conn.execute("UPDATE disponibilidade_motoristas SET disponivel = 0")
        self._rodar()
        self.assertEqual(self._presencas(), [(AGENTE, self.data, 0)])

    def test_motorista_com_dono_de_carro_nao_confirma_sozinho(self):
        self.conn.execute("UPDATE motoristas SET responsavel_agent_id = ? WHERE agent_id = ?", (OUTRO, AGENTE))
        self._escolher()
        self._rodar()
        self.assertEqual(self._presencas(), [])

    def test_modo_teste_nao_grava_presenca(self):
        self._escolher()
        with contextlib.redirect_stdout(io.StringIO()):
            self._rodar(modo_teste=True)
        self.assertFalse(self.conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'disponibilidade_motoristas'").fetchone()
                         and self._presencas())


if __name__ == "__main__":
    unittest.main()

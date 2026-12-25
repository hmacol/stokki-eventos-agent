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

from nucleo import auth_motorista as auth, banco, escolha_oferta as eo  # noqa: E402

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
        for trecho in ("Motorista pegou rota ofertada", "joao da silva", "11998765432", "VUC", "1 entrega", "ZONA OESTE", "Confirmar motorista"):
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


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Janela "Divulgar em grupos" do card da rota OFERTADA (Hugo, 24/12): POST
/api/planejamento/divulgar-rota/{carro,previa,enviar,grupo,liberar}. As regras (reserva, fila, envio)
sao testadas em nucleo/test_divulgacao_rota.py; aqui o contrato HTTP (login, nivel, mesma origem,
chave desligada, corpo) e o caminho ate o banco.

    py -3.11 -m unittest test_divulgar_grupos_tela -v   (de dentro de painel_agentes/)
"""
import builtins
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_CONFIG_FALSO = "painel_agentes:\n  usuario: u\n  senha: s\n  secret_key: chave-de-teste\n"
_open_real = builtins.open


def _open_sem_config(arq, *a, **kw):
    # O worktree nao tem config.yaml (segredo): o painel so precisa dele pra subir.
    if Path(str(arq)).name == "config.yaml" and not Path(str(arq)).exists():
        return io.StringIO(_CONFIG_FALSO)
    return _open_real(arq, *a, **kw)


_spec = importlib.util.spec_from_file_location("painel_agentes_app", _AQUI / "painel_agentes.py")
painel_agentes = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = painel_agentes
with mock.patch.object(builtins, "open", _open_sem_config):
    _spec.loader.exec_module(painel_agentes)

import integracao_openwa  # noqa: E402
from nucleo import banco, divulgacao_rota as dv  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
BASE = "/api/planejamento/divulgar-rota"
OFERTA = 3707
LIGADA = {"painel_agentes": {"usuario": "u", "senha": "s"},
          "api_motorista": {"secret_key": "segredo-de-teste", "divulgacao_rotas": {"ativo": True}}}
GRUPOS = [{"id": "111@g.us", "name": "Motoristas ZL"}, {"id": "222@g.us", "name": "Agregados SP"},
          {"id": "333@g.us", "name": "Familia"}]


class TestDivulgarGruposTela(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.config = json.loads(json.dumps(LIGADA))
        self.grupos = list(GRUPOS)
        for p in (mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}),
                  mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db"),
                  mock.patch.object(integracao_openwa, "listar_grupos", lambda cfg: self.grupos),
                  mock.patch.object(painel_agentes, "_carregar_config", lambda: self.config)):
            p.start()
            self.addCleanup(p.stop)
        self.data = (date.today() + timedelta(days=3)).isoformat()
        conn = banco.conectar()
        conn.execute("""CREATE TABLE ofertas_rota (id INTEGER PRIMARY KEY, rascunho_id INTEGER UNIQUE, data_alvo TEXT,
                        resumo_json TEXT, agent_ids_elegiveis TEXT, status TEXT DEFAULT 'ABERTA', escolhido_por INTEGER,
                        escolhido_em TEXT, criado_em TEXT, sincronizado_em TEXT, aplicado_em TEXT)""")
        conn.execute("""CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, nome TEXT, status TEXT, data_alvo TEXT, agent_id INTEGER,
                        vehicle_id INTEGER, motorista_nome TEXT, tipo_veiculo TEXT, start_at TEXT, km_estimado REAL, atualizado_em TEXT)""")
        conn.execute("""CREATE TABLE rascunhos_parada (id INTEGER PRIMARY KEY, rascunho_id INTEGER, ordem INTEGER, codigo TEXT,
                        endereco TEXT, latitude REAL, longitude REAL, volume_caixas INTEGER)""")
        conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, criado_em, sincronizado_em) "
                     "VALUES (?, ?, ?, '[]', 'v1', 'x')", (OFERTA, self.data, json.dumps({"total_paradas": 2, "regiao": "Zona Sul"})))
        conn.execute("INSERT INTO rascunhos_rota (id, nome, status, data_alvo, tipo_veiculo, start_at) VALUES (?, 'Planejamento #1', 'OFERTADA', ?, 'FIORINO', ?)",
                     (OFERTA, self.data, f"{self.data} 09:00:00"))
        conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, codigo, endereco, latitude, longitude, volume_caixas) "
                     "VALUES (?, 1, 'PS-SEGREDO-1', 'Rua A, 100 - Moema', -23.60, -46.66, 2)", (OFERTA,))
        conn.commit()
        conn.close()
        painel_agentes.app.config["TESTING"] = True
        self.cliente = painel_agentes.app.test_client()

    def _logar(self, nivel="operador"):
        with self.cliente.session_transaction() as sess:
            sess["nivel_acesso"] = nivel
            sess["usuario"] = "teste"

    def _post(self, caminho, corpo, **kw):
        return self.cliente.post(f"{BASE}/{caminho}", json=corpo, headers=kw.pop("headers", ORIGEM), **kw)

    def _envios(self):
        conn = banco.conectar()
        try:
            return {r["grupo_id"]: r["situacao"] for r in conn.execute("SELECT grupo_id, situacao FROM divulgacao_envios")}
        finally:
            conn.close()

    def test_exige_login_nivel_e_mesma_origem(self):
        corpos = {"previa": {"rascunho_id": OFERTA}, "enviar": {"rascunho_id": OFERTA, "grupos": ["111@g.us"]},
                  "grupo": {"grupo_id": "111@g.us", "nome": "x", "ativo": True}, "liberar": {"rascunho_id": OFERTA},
                  "carro": {"rascunho_id": OFERTA, "tipo": "VAN_HR"}}
        for caminho, corpo in corpos.items():
            self.assertEqual(self._post(caminho, corpo).status_code, 401, caminho)                 # sem sessao
        self._logar("leitura")
        for caminho, corpo in corpos.items():
            self.assertEqual(self._post(caminho, corpo).status_code, 403, caminho)                 # so leitura
        self._logar("logistica")
        for caminho, corpo in corpos.items():
            self.assertEqual(self._post(caminho, corpo, headers={}).status_code, 403, caminho)     # sem Origin
        self.assertEqual(self._envios() if self._tem_tabela() else {}, {})

    def _tem_tabela(self):
        conn = banco.conectar()
        try:
            return conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'divulgacao_envios'").fetchone() is not None
        finally:
            conn.close()

    def test_confirmar_motorista_da_oferta(self):
        # botao "Confirmar motorista" do card (Hugo, 24/12; nucleo/escolha_oferta.py): nao depende da chave da divulgacao
        self.config["api_motorista"]["divulgacao_rotas"]["ativo"] = False
        url, corpo = "/api/planejamento/confirmar-motorista-oferta", {"rascunho_id": OFERTA}
        self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 401)        # sem sessao
        self._logar("leitura")
        self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 403)        # so leitura
        self._logar()
        self.assertEqual(self.cliente.post(url, json=corpo).status_code, 403)                        # sem Origin
        self.assertEqual(self.cliente.post(url, json={}, headers=ORIGEM).status_code, 400)
        r = self.cliente.post(url, json=corpo, headers=ORIGEM)                                       # ninguem pegou
        self.assertEqual(r.status_code, 409)
        self.assertIn("Ninguém pegou essa rota", r.get_json()["erro"])
        import planejamento_rotas
        self.assertEqual(planejamento_rotas._escolhas_oferta([OFERTA]), {})
        conn = banco.conectar()
        conn.execute("UPDATE ofertas_rota SET status = 'ESCOLHIDA', escolhido_por = 4343, escolhido_em = '2026-12-24 20:31:00'")
        conn.commit()
        conn.close()
        card = planejamento_rotas._escolhas_oferta([OFERTA])[OFERTA]
        self.assertEqual((card["motorista"], card["confirmado_em"]), ("agente 4343", ""))            # card mostra o botao
        r = self.cliente.post(url, json=corpo, headers=ORIGEM)
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "motorista": "agente 4343"}))
        card = planejamento_rotas._escolhas_oferta([OFERTA])[OFERTA]
        self.assertEqual((card["confirmado_por"], card["push"], card["comunicado"]), ("teste", None, False))   # comunicado sai pelo timer
        r = self.cliente.post(url, json=corpo, headers=ORIGEM)
        self.assertEqual(r.status_code, 409)
        self.assertIn("já foi confirmado", r.get_json()["erro"])

    def test_pagina_aprovacoes_fila_confirmar_e_recusar(self):
        # pagina Aprovacoes (Hugo, 25/12): fila de quem pegou rota e espera a equipe; link do aviso do grupo
        self.assertEqual(self.cliente.get("/aprovacoes").status_code, 302)                           # sem sessao: login
        self.assertEqual(self.cliente.get("/api/aprovacoes").status_code, 401)
        corpo = {"rascunho_id": OFERTA}
        self.assertEqual(self.cliente.post("/api/aprovacoes/recusar", json=corpo, headers=ORIGEM).status_code, 401)
        self._logar("leitura")
        pagina = self.cliente.get(f"/aprovacoes?rota={OFERTA}")
        self.assertEqual(pagina.status_code, 200)
        self.assertIn("const PODE_DECIDIR = false;", pagina.get_data(as_text=True))                  # leitura so acompanha
        self.assertEqual(self.cliente.post("/api/aprovacoes/recusar", json=corpo, headers=ORIGEM).status_code, 403)
        self.assertEqual(self.cliente.post("/api/aprovacoes/confirmar", json=corpo, headers=ORIGEM).status_code, 403)
        self._logar()
        html = self.cliente.get("/aprovacoes").get_data(as_text=True)
        self.assertIn("const PODE_DECIDIR = true;", html)
        self.assertIn('data-contador="aprovacoes_oferta"', html)                                     # item do menu com contador
        self.assertEqual(self.cliente.get("/api/aprovacoes").get_json(), {"pendentes": [], "resolvidas": []})
        self.assertEqual(self.cliente.post("/api/aprovacoes/recusar", json=corpo).status_code, 403)  # sem Origin
        self.assertEqual(self.cliente.post("/api/aprovacoes/recusar", json={}, headers=ORIGEM).status_code, 400)
        r = self.cliente.post("/api/aprovacoes/recusar", json=corpo, headers=ORIGEM)                 # ninguem pegou
        self.assertEqual(r.status_code, 409)
        self.assertIn("Ninguém pegou essa rota", r.get_json()["erro"])
        conn = banco.conectar()
        conn.execute("UPDATE ofertas_rota SET status = 'ESCOLHIDA', escolhido_por = 4343, escolhido_em = '2026-12-24 20:31:00', "
                     "agent_ids_elegiveis = '[{\"agent_id\": 4343}, {\"agent_id\": 77}]'")
        conn.commit()
        fila = self.cliente.get("/api/aprovacoes").get_json()
        self.assertEqual([(p["rascunho_id"], p["motorista"], p["fixo"]) for p in fila["pendentes"]], [(OFERTA, "agente 4343", False)])
        import contadores_menu
        self.assertEqual(contadores_menu._contar_aprovacoes_oferta(), {"qtd": 1, "criticas": 0})
        r = self.cliente.post("/api/aprovacoes/recusar", json=corpo, headers=ORIGEM)
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "motorista": "agente 4343"}))
        o = conn.execute("SELECT status, escolhido_por, agent_ids_elegiveis FROM ofertas_rota").fetchone()
        self.assertEqual((o[0], o[1], o[2]), ("ABERTA", None, '[{"agent_id": 77}]'))
        fila = self.cliente.get("/api/aprovacoes").get_json()
        self.assertEqual((fila["pendentes"], fila["resolvidas"][0]["recusado_por"]), ([], "teste"))
        self.assertEqual(contadores_menu._contar_aprovacoes_oferta(), {"qtd": 0, "criticas": 0})
        conn.execute("UPDATE ofertas_rota SET status = 'ESCOLHIDA', escolhido_por = 77, escolhido_em = '2026-12-24 21:10:00'")
        conn.commit()
        conn.close()
        r = self.cliente.post("/api/aprovacoes/confirmar", json=corpo, headers=ORIGEM)               # o proximo que pegou
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "motorista": "agente 77"}))

    def test_reenviar_comunicado_da_oferta(self):
        # botao "Reenviar comunicado" do card (Hugo, 25/12): so reabre o canal que nao saiu
        url, corpo = "/api/planejamento/reenviar-comunicado-oferta", {"rascunho_id": OFERTA}
        self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 401)        # sem sessao
        self._logar("leitura")
        self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 403)        # so leitura
        self._logar()
        self.assertEqual(self.cliente.post(url, json=corpo).status_code, 403)                        # sem Origin
        self.assertEqual(self.cliente.post(url, json={}, headers=ORIGEM).status_code, 400)
        conn = banco.conectar()
        conn.execute("UPDATE ofertas_rota SET status = 'ESCOLHIDA', escolhido_por = 4343, escolhido_em = '2026-12-24 20:31:00'")
        conn.commit()
        r = self.cliente.post(url, json=corpo, headers=ORIGEM)                                       # nem confirmado
        self.assertEqual(r.status_code, 409)
        self.assertIn("ainda não foi confirmado", r.get_json()["erro"])
        self.cliente.post("/api/planejamento/confirmar-motorista-oferta", json=corpo, headers=ORIGEM)
        conn.execute("UPDATE ofertas_escolhas SET push = 'enviado', whatsapp = 'numero_sem_whatsapp', comunicado_em = '2026-12-25 00:04:56'")
        conn.commit()
        r = self.cliente.post(url, json=corpo, headers=ORIGEM)
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "motorista": "agente 4343"}))
        linha = conn.execute("SELECT push, whatsapp, comunicado_em FROM ofertas_escolhas").fetchone()
        conn.close()
        self.assertEqual(tuple(linha), ("enviado", None, None))

    def test_chave_desligada_recusa_com_o_motivo(self):
        self.config["api_motorista"]["divulgacao_rotas"]["ativo"] = False
        self._logar()
        r = self._post("previa", {"rascunho_id": OFERTA})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Liberações", r.get_json()["erro"])
        self.assertEqual(self._post("enviar", {"rascunho_id": OFERTA, "grupos": ["111@g.us"]}).status_code, 400)
        self.assertFalse(self._tem_tabela())

    def test_previa_traz_mensagem_link_e_grupos_do_whatsapp(self):
        self._logar()
        r = self._post("previa", {"rascunho_id": OFERTA})
        self.assertEqual(r.status_code, 200, r.get_json())
        d = r.get_json()
        self.assertIn("*Rota disponível", d["texto"])
        self.assertIn(d["link"], d["texto"])
        self.assertTrue(d["link"].startswith(f"https://app.freshhub.com.br/motorista/r/{OFERTA}-"))
        self.assertNotIn("PS-SEGREDO", d["texto"])
        self.assertNotIn("Rua A", d["texto"])                       # endereco so na pagina do link
        self.assertEqual([(g["nome"], g["marcado"]) for g in d["grupos"]],
                         [("Agregados SP", False), ("Familia", False), ("Motoristas ZL", False)])
        self.assertEqual((d["envios"], d["fila"], d["reserva"]), ({}, 0, None))
        self.assertEqual((d["abriram"], d["reservaram"]), (0, 0))                       # contador de aberturas do link

    def test_popup_do_carro_grava_e_a_mensagem_sai_com_o_carro_escolhido(self):
        self._logar()
        d = self._post("carro", {"rascunho_id": OFERTA}).get_json()                       # so abrir o popup nao grava nada
        self.assertEqual([c["nome"] for c in d["carros"]], ["Fiorino", "VAN/HR", "VUC", "3/4", "Truck"])
        self.assertEqual((d["da_rota"], d["escolhido"]), ("FIORINO", None))
        self.assertIn("Carro: Fiorino", self._post("previa", {"rascunho_id": OFERTA}).get_json()["texto"])
        r = self._post("carro", {"rascunho_id": OFERTA, "tipo": "VAN_HR"})
        self.assertEqual((r.status_code, r.get_json()["escolhido"]), (200, "VAN_HR"))
        texto = self._post("previa", {"rascunho_id": OFERTA}).get_json()["texto"]
        self.assertIn("Carro: VAN/HR\nColeta: Casa Verde Alta, São Paulo\n", texto)
        self.assertNotIn("aprox", texto)
        r = self._post("carro", {"rascunho_id": OFERTA, "tipo": "CARROCA"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("tipos da lista", r.get_json()["erro"])
        self.assertEqual(self._post("carro", {"rascunho_id": 999}).status_code, 409)

    def test_enviar_sem_escolher_o_carro_recusa_com_o_motivo(self):
        self._logar()
        self._post("grupo", {"grupo_id": "111@g.us", "nome": "Motoristas ZL", "ativo": True})
        r = self._post("enviar", {"rascunho_id": OFERTA, "grupos": ["111@g.us"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Escolha o carro", r.get_json()["erro"])
        self.assertEqual(self._envios(), {})

    def test_whatsapp_fora_do_ar_ainda_deixa_copiar(self):
        self.grupos = None
        self._logar()
        d = self._post("previa", {"rascunho_id": OFERTA}).get_json()
        self.assertIsNone(d["grupos"])
        self.assertIn("*Rota disponível", d["texto"])

    def test_tipo_do_grupo_pela_rota(self):
        self._logar()
        corpo = {"grupo_id": "111@g.us", "nome": "Motoristas ZL", "ativo": True}
        self.assertEqual(self._post("grupo", {**corpo, "tipo": "INTERNO"}).status_code, 200)
        self.assertEqual(self._post("grupo", {**corpo, "tipo": "OUTRO"}).status_code, 400)
        grupos = self._post("previa", {"rascunho_id": OFERTA}).get_json()["grupos"]
        self.assertEqual({g["id"]: g["tipo"] for g in grupos}, {"111@g.us": "INTERNO", "222@g.us": "", "333@g.us": ""})

    def test_marca_grupo_e_so_grupo_marcado_entra_na_fila_de_envio(self):
        self._logar()
        self.assertEqual(self._post("grupo", {"grupo_id": "111@g.us", "nome": "Motoristas ZL", "ativo": True}).status_code, 200)
        self._post("carro", {"rascunho_id": OFERTA, "tipo": "FIORINO"})
        r = self._post("enviar", {"rascunho_id": OFERTA, "grupos": ["111@g.us", "333@g.us"]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual({k: r.get_json()[k] for k in ("na_fila", "ja_recebeu", "fora_da_lista")},
                         {"na_fila": 1, "ja_recebeu": 0, "fora_da_lista": 1})
        self.assertEqual(self._envios(), {"111@g.us": "PENDENTE"})
        d = self._post("previa", {"rascunho_id": OFERTA}).get_json()
        self.assertEqual(d["envios"]["111@g.us"]["situacao"], "PENDENTE")
        self.assertEqual([g["marcado"] for g in d["grupos"]], [False, False, True])
        # desmarcar tira o grupo da lista de divulgacao
        self._post("grupo", {"grupo_id": "111@g.us", "nome": "Motoristas ZL", "ativo": False})
        self.assertFalse(any(g["marcado"] for g in self._post("previa", {"rascunho_id": OFERTA}).get_json()["grupos"]))

    def test_corpo_incompleto_e_rota_fora_de_oferta_dao_o_motivo(self):
        self._logar()
        for caminho, corpo in (("previa", {}), ("enviar", {"rascunho_id": OFERTA}), ("enviar", {"rascunho_id": OFERTA, "grupos": []}),
                               ("grupo", {"nome": "x"}), ("liberar", {"rascunho_id": "abc"})):
            r = self._post(caminho, corpo)
            self.assertEqual(r.status_code, 400, (caminho, corpo))
            self.assertTrue(r.get_json()["erro"], (caminho, corpo))
        r = self._post("previa", {"rascunho_id": 999})
        self.assertEqual(r.status_code, 409)
        self.assertIn("publicada para motoristas", r.get_json()["erro"])

    def test_previa_mostra_a_reserva_e_a_equipe_libera(self):
        conn = banco.conectar()
        dv.reservar(conn, OFERTA, None, "1.1.1.1", datetime.now())
        conn.close()
        self._logar()
        d = self._post("previa", {"rascunho_id": OFERTA}).get_json()
        self.assertEqual((d["reserva"]["status"], d["reserva"]["origem"]), ("ATIVA", "LINK"))
        self.assertRegex(d["reserva"]["ate"], r"^\d\d:\d\d$")
        r = self._post("liberar", {"rascunho_id": OFERTA})
        self.assertEqual((r.status_code, r.get_json()["liberada"]), (200, True))
        self.assertIsNone(self._post("previa", {"rascunho_id": OFERTA}).get_json()["reserva"])
        self.assertFalse(self._post("liberar", {"rascunho_id": OFERTA}).get_json()["liberada"])


if __name__ == "__main__":
    unittest.main()

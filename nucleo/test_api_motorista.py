# -*- coding: utf-8 -*-
"""
test_api_motorista.py

Testes da API do app de motoristas (Fase B): login CPF+PIN com bloqueio,
tokens, rota do dia, aceitar/iniciar, eventos de parada idempotentes,
comprovante em disco, GPS -> km real, finalizar, financeiro, ofertas e
disponibilidade. Tudo num SQLite temporário, sem rede, sem GCS.
    python -m unittest nucleo.test_api_motorista -v
"""
import io
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import api_motorista, auth_motorista as auth, banco, rotas

CPF = "12345678901"
PIN = "123456"
AGENT = 4242


def _rascunho(rascunho_id=1, agent_id=AGENT, data=None, km=50.0, paradas=None):
    data = data or date.today().isoformat()
    r = {
        "id": rascunho_id, "data_alvo": data, "lote_id": "L", "nome": f"Planejamento - #{rascunho_id}",
        "agent_id": agent_id, "vehicle_id": None, "motorista_nome": "Teste", "tipo_veiculo": None,
        "start_location_base_id": 1, "end_location_base_id": 1, "start_at": f"{data} 07:00:00",
        "km_estimado": km, "status": "RASCUNHO", "vuupt_route_id": None,
        "paradas": [
            {"ordem": 1, "service_id": None, "codigo": "PS-A", "titulo": "Cliente A", "endereco": "Rua A, 1",
             "latitude": -23.50, "longitude": -46.60, "nivel_dificuldade": 1, "volume_caixas": 2},
            {"ordem": 2, "service_id": None, "codigo": "PS-B", "titulo": "Cliente B", "endereco": "Rua B, 2",
             "latitude": -23.55, "longitude": -46.65, "nivel_dificuldade": 2, "volume_caixas": 1},
        ],
    }
    if paradas is not None:
        r["paradas"] = paradas
    return r


def _parada_grupo(ordem, codigo, destinatario="Transportadora Alfa", endereco="Rua T, 100", sender_id=10):
    return {"ordem": ordem, "service_id": None, "codigo": codigo, "titulo": destinatario, "destinatario_nome": destinatario,
            "endereco": endereco, "latitude": -23.5, "longitude": -46.6, "sender_id": sender_id,
            "remetente_nome": f"Embarcador {sender_id}", "nivel_dificuldade": 1, "volume_caixas": 1}


class TestApiMotorista(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        raiz = Path(self._tmp.name)
        self._patch_db = mock.patch.object(banco, "DB_PATH", raiz / "t.db")
        self._patch_db.start()
        self.app = api_motorista.criar_app({
            "api_motorista": {"secret_key": "segredo-de-teste", "pasta_comprovantes": str(raiz / "fotos"), "gcs_ativo": False},
        })
        self.cli = self.app.test_client()
        conn = banco.conectar()
        conn.execute("CREATE TABLE motivos_ocorrencia (id INTEGER PRIMARY KEY, vuupt_failed_reason_id INTEGER, motivo_texto TEXT, categoria TEXT)")
        conn.execute("INSERT INTO motivos_ocorrencia VALUES (1, 5431, 'Local fechado', 'CLIENTE')")
        conn.execute("""CREATE TABLE checklist_modelo (id INTEGER PRIMARY KEY, fluxo TEXT, chave TEXT, rotulo TEXT, tipo_campo TEXT,
                        obrigatorio INTEGER, opcoes TEXT, aviso TEXT, ordem INTEGER, ativo INTEGER DEFAULT 1)""")
        conn.execute("INSERT INTO checklist_modelo (fluxo, chave, rotulo, tipo_campo, obrigatorio, opcoes, ordem) VALUES ('ENTREGUE','nome_recebedor','Nome','TEXTO',1,NULL,1)")
        conn.commit()
        auth.criar_ou_atualizar_motorista(conn, CPF, "Motorista Teste", PIN, agent_id=AGENT, tipo_veiculo="VAN_HR")
        conn.close()

    def tearDown(self):
        self._patch_db.stop()
        self._tmp.cleanup()

    # helpers -----------------------------------------------------------------
    def _login(self, cpf=CPF, pin=PIN):
        return self.cli.post("/api/login", json={"cpf": cpf, "pin": pin})

    def _auth(self):
        r = self._login()
        self.assertEqual(r.status_code, 200, r.get_json())
        self.tokens = r.get_json()
        return {"Authorization": f"Bearer {self.tokens['acesso']}"}

    def _rota_app(self, **kw):
        conn = banco.conectar()
        rota_id = rotas.materializar_rascunho(_rascunho(**kw), banco.PROVEDOR_APP, conn=conn)
        conn.close()
        return rota_id

    # testes ------------------------------------------------------------------
    def test_saude_sem_login(self):
        self.assertEqual(self.cli.get("/api/saude").status_code, 200)
        self.assertEqual(self.cli.get("/api/rotas").status_code, 401)

    def test_login_bloqueio_e_refresh(self):
        self.assertEqual(self._login(pin="000000").status_code, 401)
        self.assertEqual(self._login(cpf="99999999999").status_code, 401)
        for _ in range(4):
            self._login(pin="000000")
        self.assertEqual(self._login().status_code, 429)   # 5 erros -> bloqueado mesmo com PIN certo

        conn = banco.conectar()
        conn.execute("UPDATE motoristas SET bloqueado_ate = NULL WHERE cpf = ?", (CPF,))
        conn.commit()
        conn.close()
        h = self._auth()
        self.assertEqual(self.cli.get("/api/eu", headers=h).get_json()["agent_id"], AGENT)
        r = self.cli.post("/api/refresh", json={"refresh": self.tokens["refresh"]})
        self.assertEqual(r.status_code, 200)
        self.assertIn("acesso", r.get_json())

        # Trocar o PIN invalida o token antigo
        conn = banco.conectar()
        auth.criar_ou_atualizar_motorista(conn, CPF, "Motorista Teste", "654321")
        conn.close()
        self.assertEqual(self.cli.get("/api/eu", headers=h).status_code, 401)

    def test_fluxo_completo_da_rota(self):
        h = self._auth()
        rota_id = self._rota_app()
        amanha = (date.today() + timedelta(days=1)).isoformat()
        self._rota_app(rascunho_id=2, data=amanha)
        self._rota_app(rascunho_id=3, agent_id=999)   # de outro motorista

        r = self.cli.get("/api/rotas", headers=h).get_json()
        self.assertEqual([x["id"] for x in r["rotas"]], [rota_id, 2])
        self.assertTrue(r["rotas"][0]["editavel"])
        self.assertEqual(self.cli.get("/api/rotas/3", headers=h).status_code, 404)

        r = self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={"uuid": "u-aceite"}, headers=h)
        self.assertEqual(r.get_json()["status"], "ACEITA")
        r = self.cli.post(f"/api/rotas/{rota_id}/iniciar", json={"latitude": -23.49, "longitude": -46.66}, headers=h)
        self.assertEqual(r.get_json()["status"], "EM_ROTA")
        paradas = r.get_json()["paradas"]

        # GPS em lote (idempotente por uuid)
        pontos = [{"uuid": f"g{i}", "rota_id": rota_id, "ocorrido_em": f"2026-08-26 08:0{i}:00",
                   "latitude": -23.49 - 0.01 * i, "longitude": -46.66 + 0.01 * i, "precisao_m": 10} for i in range(5)]
        self.assertEqual(self.cli.post("/api/gps", json={"pontos": pontos}, headers=h).get_json()["novos"], 5)
        self.assertEqual(self.cli.post("/api/gps", json={"pontos": pontos}, headers=h).get_json()["novos"], 0)

        # Deslocamento -> chegada -> entrega na 1ª parada, com checklist; reenvio idempotente
        p1, p2 = paradas[0]["id"], paradas[1]["id"]
        r = self.cli.post(f"/api/paradas/{p1}/eventos", json={"uuid": "e0", "tipo": "DESLOCAMENTO", "ocorrido_em": "2026-08-26 07:50:00"}, headers=h)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["parada"]["situacao"], "EM_DESLOCAMENTO")
        self.assertEqual(r.get_json()["parada"]["started_at"], "2026-08-26 07:50:00")
        self.assertEqual(r.get_json()["contadores"]["pendentes"], 2)
        r = self.cli.post(f"/api/paradas/{p1}/eventos", json={"uuid": "e1", "tipo": "CHEGADA", "ocorrido_em": "2026-08-26 08:10:00"}, headers=h)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["parada"]["situacao"], "EM_ROTA")
        self.assertEqual(r.get_json()["parada"]["arrived_at"], "2026-08-26 08:10:00")
        ev = {"uuid": "e2", "tipo": "ENTREGUE", "ocorrido_em": "2026-08-26 08:20:00",
              "checklist": {"nome_recebedor": "Maria", "vinculo": "Porteiro"}, "latitude": -23.50, "longitude": -46.60}
        r = self.cli.post(f"/api/paradas/{p1}/eventos", json=ev, headers=h)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["parada"]["situacao"], "ENTREGUE")
        # Durações gravadas: saiu 07:50 -> chegou 08:10 (1200s) -> recebeu 08:20 (600s)
        self.assertEqual(r.get_json()["parada"]["tempo_deslocamento_s"], 1200)
        self.assertEqual(r.get_json()["parada"]["tempo_no_local_s"], 600)
        r = self.cli.post(f"/api/paradas/{p1}/eventos", json=ev, headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ja_registrado"])

        # Comprovante (foto) em disco
        foto = (io.BytesIO(b"\xff\xd8\xff conteudo"), "canhoto.jpg")
        r = self.cli.post(f"/api/paradas/{p1}/comprovantes", headers=h,
                          data={"arquivo": foto, "tipo": "CANHOTO", "uuid": "f1"}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertFalse(r.get_json()["gcs"])
        arquivos = list((Path(self._tmp.name) / "fotos" / "PS-A").glob("*.jpg"))
        self.assertEqual(len(arquivos), 1)
        r = self.cli.post(f"/api/paradas/{p1}/comprovantes", headers=h,
                          data={"arquivo": (io.BytesIO(b"x"), "c.jpg"), "tipo": "CANHOTO", "uuid": "f1"}, content_type="multipart/form-data")
        self.assertTrue(r.get_json()["ja_registrado"])

        # Reagendar na 2ª parada: esteve no local 5 min, marca retorno; parada volta a PENDENTE
        self.cli.post(f"/api/paradas/{p2}/eventos", json={"uuid": "r0", "tipo": "DESLOCAMENTO", "ocorrido_em": "2026-08-26 08:30:00"}, headers=h)
        self.cli.post(f"/api/paradas/{p2}/eventos", json={"uuid": "r1", "tipo": "CHEGADA", "ocorrido_em": "2026-08-26 08:40:00"}, headers=h)
        r = self.cli.post(f"/api/paradas/{p2}/eventos", json={"uuid": "r2", "tipo": "REAGENDAR", "ocorrido_em": "2026-08-26 08:45:00"}, headers=h)
        self.assertEqual(r.status_code, 400)   # sem novo_horario
        r = self.cli.post(f"/api/paradas/{p2}/eventos", json={"uuid": "r2", "tipo": "REAGENDAR", "ocorrido_em": "2026-08-26 08:45:00",
                                                              "novo_horario": "2026-08-26 11:00", "observacoes": "voltar às 11"}, headers=h)
        self.assertEqual(r.status_code, 201, r.get_json())
        pr = r.get_json()["parada"]
        self.assertEqual((pr["situacao"], pr["reagendado_para"], pr["tentativas"], pr["arrived_at"]), ("PENDENTE", "2026-08-26 11:00", 1, None))
        self.assertEqual(r.get_json()["rota_status"], "EM_ROTA")
        conn = banco.conectar()
        ev = conn.execute("SELECT dados_json FROM nucleo_eventos WHERE uuid = 'r2'").fetchone()[0]
        conn.close()
        self.assertIn('"tempo_no_local_s": 300', ev)
        # 'FIM' também vale; volta, chega de novo e aí sim conclui
        r = self.cli.post(f"/api/paradas/{p2}/eventos", json={"uuid": "r3", "tipo": "REAGENDAR", "novo_horario": "fim"}, headers=h)
        self.assertEqual(r.get_json()["parada"]["reagendado_para"], "FIM")
        self.assertEqual(r.get_json()["parada"]["tentativas"], 2)

        # Insucesso sem motivo -> 400; com motivo -> conclui a rota sozinha
        r = self.cli.post(f"/api/paradas/{p2}/eventos", json={"uuid": "e3", "tipo": "INSUCESSO"}, headers=h)
        self.assertEqual(r.status_code, 400)
        r = self.cli.post(f"/api/paradas/{p2}/eventos", json={"uuid": "e3", "tipo": "INSUCESSO", "motivo_id": 1,
                                                              "ocorrido_em": "2026-08-26 09:00:00"}, headers=h)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["parada"]["motivo_texto"], "Local fechado")
        self.assertEqual(r.get_json()["rota_status"], "CONCLUIDA")

        rota = self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()
        self.assertEqual((rota["entregues"], rota["insucessos"]), (1, 1))
        self.assertEqual(rota["km_fonte"], "GPS_APP")
        self.assertGreater(rota["km_real"], 3.0)       # 5 pontos GPS + chegada/entrega
        self.assertEqual(len(rota["paradas"][0]["comprovantes"]), 1)

        # Finalizar de novo é idempotente (já concluída)
        r = self.cli.post(f"/api/rotas/{rota_id}/finalizar", json={}, headers=h)
        self.assertEqual(r.get_json()["status"], "CONCLUIDA")

        # Pedágio (Hugo, 11/09): foto + valor, fica PENDENTE; idempotente por uuid
        recibo = (io.BytesIO(b"\xff\xd8\xff recibo"), "recibo.jpg")
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios", headers=h,
                          data={"arquivo": recibo, "valor": "12,50", "uuid": "ped1"}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual(r.get_json()["pedagios"][0]["status"], "PENDENTE")
        self.assertEqual(r.get_json()["pedagios"][0]["valor_informado"], 12.5)
        self.assertEqual(len(list((Path(self._tmp.name) / "fotos" / f"rota-{rota_id}").glob("pedagio_*.jpg"))), 1)
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios", headers=h,
                          data={"arquivo": (io.BytesIO(b"x"), "r.jpg"), "valor": "12.5", "uuid": "ped1"}, content_type="multipart/form-data")
        self.assertTrue(r.get_json()["ja_registrado"])
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios", headers=h,
                          data={"arquivo": (io.BytesIO(b"x"), "r.jpg"), "valor": "abc", "uuid": "ped2"}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()["pedagios"]), 1)

        # Financeiro: VAN_HR, km real ~3-4 km + volta estimada (rota teve
        # INSUCESSO -> volta conta) -> ainda dentro da franquia: base 550.
        # Pedágio pendente aparece separado e NÃO entra no total.
        fin = self.cli.get(f"/api/financeiro?de={date.today()}&ate={date.today()}", headers=h).get_json()
        self.assertEqual(fin["total"], 550.0)
        self.assertEqual(fin["pedagio_pendente"], 12.5)
        self.assertFalse(fin["valores_provisorios"])
        self.assertEqual(fin["tarifa"]["tipo_tarifa"], "VAN_HR")
        linha = fin["linhas"][0]
        self.assertEqual(linha["km_detalhe"]["motivo_volta"], "INSUCESSO")
        self.assertTrue(linha["km_detalhe"]["volta_estimada"])
        self.assertGreater(linha["km"], rota["km_real"])

        # Painel aprova com outro valor -> entra no total
        from nucleo import operacao
        conn = banco.conectar()
        ped_id = conn.execute("SELECT id FROM nucleo_pedagios WHERE uuid = 'ped1'").fetchone()[0]
        operacao.revisar_pedagio(conn, ped_id, "APROVADO", "hugo", 12.0, "recibo ok")
        conn.close()
        fin = self.cli.get(f"/api/financeiro?de={date.today()}&ate={date.today()}", headers=h).get_json()
        self.assertEqual((fin["total"], fin["total_rotas"], fin["total_pedagio"], fin["pedagio_pendente"]), (562.0, 550.0, 12.0, 0.0))
        self.assertEqual(fin["por_dia"][0]["valor"], 562.0)

    def test_comprovante_tipo_invalido_nao_grava_arquivo(self):
        # `tipo` entra no nome do arquivo: precisa ser validado ANTES de gravar
        # em disco, senão "../.." escreve fora da pasta de comprovantes.
        h = self._auth()
        rota_id = self._rota_app()
        self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={"uuid": "u-aceite"}, headers=h)
        p1 = self.cli.post(f"/api/rotas/{rota_id}/iniciar", json={}, headers=h).get_json()["paradas"][0]["id"]
        antes = {p for p in Path(self._tmp.name).rglob("*") if p.is_file()}
        for tipo in ("../../fora", "XYZ"):
            r = self.cli.post(f"/api/paradas/{p1}/comprovantes", headers=h,
                              data={"arquivo": (io.BytesIO(b"\xff\xd8\xff x"), "c.jpg"), "tipo": tipo, "uuid": f"t-{tipo}"},
                              content_type="multipart/form-data")
            self.assertEqual(r.status_code, 400, r.get_json())
        depois = {p for p in Path(self._tmp.name).rglob("*") if p.is_file()}
        self.assertEqual({p for p in depois - antes if p.suffix == ".jpg"}, set())

    # baixa em grupo (Hugo, 26/11) ---------------------------------------------
    def _rota_grupo(self):
        """PS-1..3 = mesmo embarcador, destinatario e endereco (grupo); PS-4 outro
        destinatario; PS-5 mesmo destinatario/endereco mas outro embarcador."""
        h = self._auth()
        paradas = [_parada_grupo(1, "PS-1"), _parada_grupo(2, "PS-2", endereco="rua t,  100 "),
                   _parada_grupo(3, "PS-3"), _parada_grupo(4, "PS-4", destinatario="Outro Cliente"),
                   _parada_grupo(5, "PS-5", sender_id=20)]
        conn = banco.conectar()
        rota_id = rotas.materializar_rascunho(_rascunho(paradas=paradas), banco.PROVEDOR_APP, conn=conn)
        conn.close()
        self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={"uuid": "u-aceite"}, headers=h)
        ps = self.cli.post(f"/api/rotas/{rota_id}/iniciar", json={}, headers=h).get_json()["paradas"]
        return h, rota_id, ps

    def _itens(self, ps, uuid_base="i"):
        return [{"parada_id": p["id"], "uuid": f"{uuid_base}-{p['id']}"} for p in ps]

    def test_grupo_baixa_une_mesmo_embarcador_destinatario_e_endereco(self):
        _h, _rota, ps = self._rota_grupo()
        g = [p["grupo_baixa"] for p in ps]
        self.assertTrue(g[0])
        self.assertEqual(g[0], g[1])
        self.assertEqual(g[0], g[2])
        self.assertNotEqual(g[0], g[3])   # outro destinatario
        self.assertNotEqual(g[0], g[4])   # outro embarcador: nunca mistura

    def test_lote_entregue_baixa_todos_e_reenvio_e_idempotente(self):
        h, rota_id, ps = self._rota_grupo()
        itens = self._itens(ps[:3])
        corpo = {"uuid": "lote-1", "tipo": "ENTREGUE", "ocorrido_em": "2026-11-26 10:00:00", "itens": itens,
                 "checklist": {"nome_recebedor": "Maria", "fotos_qtd": {"foto_canhoto": 1}}}
        r = self.cli.post("/api/paradas/lote/eventos", json=corpo, headers=h)
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertFalse(r.get_json()["ja_registrado"])
        rota = self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()
        self.assertEqual([p["situacao"] for p in rota["paradas"][:3]], ["ENTREGUE"] * 3)
        self.assertEqual([p["situacao"] for p in rota["paradas"][3:]], ["PENDENTE"] * 2)
        r = self.cli.post("/api/paradas/lote/eventos", json=corpo, headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ja_registrado"])

    def test_lote_retoma_depois_de_cair_no_meio(self):
        h, _rota, ps = self._rota_grupo()
        itens = self._itens(ps[:3])
        # a 1a parada ja foi baixada por uma tentativa que caiu: o reenvio completa as outras
        self.cli.post(f"/api/paradas/{itens[0]['parada_id']}/eventos", headers=h,
                      json={"uuid": itens[0]["uuid"], "tipo": "ENTREGUE"})
        r = self.cli.post("/api/paradas/lote/eventos", json={"uuid": "lote-1", "tipo": "ENTREGUE", "itens": itens}, headers=h)
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual([i["ja_registrado"] for i in r.get_json()["itens"]], [True, False, False])

    def test_lote_recusa_pedido_de_fora_do_grupo_sem_gravar_nada(self):
        h, rota_id, ps = self._rota_grupo()
        for fora in (ps[3], ps[4]):
            r = self.cli.post("/api/paradas/lote/eventos", headers=h,
                              json={"uuid": "lote-x", "tipo": "ENTREGUE", "itens": self._itens([ps[0], fora])})
            self.assertEqual(r.status_code, 409, r.get_json())
        rota = self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()
        self.assertEqual({p["situacao"] for p in rota["paradas"]}, {"PENDENTE"})
        r = self.cli.post("/api/paradas/lote/eventos", json={"uuid": "l", "tipo": "ENTREGUE", "itens": self._itens(ps[:1])}, headers=h)
        self.assertEqual(r.status_code, 400)   # grupo de 1 nao e lote

    def test_lote_insucesso_exige_motivo_e_vale_pra_todos(self):
        h, rota_id, ps = self._rota_grupo()
        itens = self._itens(ps[:3])
        r = self.cli.post("/api/paradas/lote/eventos", json={"uuid": "l", "tipo": "INSUCESSO", "itens": itens}, headers=h)
        self.assertEqual(r.status_code, 400)
        rota = self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()
        self.assertEqual({p["situacao"] for p in rota["paradas"]}, {"PENDENTE"})
        r = self.cli.post("/api/paradas/lote/eventos", json={"uuid": "l", "tipo": "INSUCESSO", "motivo_id": 1, "itens": itens}, headers=h)
        self.assertEqual(r.status_code, 201, r.get_json())
        rota = self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()
        self.assertEqual([p["motivo_texto"] for p in rota["paradas"][:3]], ["Local fechado"] * 3)

    def test_lote_so_aceita_entregue_parcial_ou_insucesso(self):
        h, _rota, ps = self._rota_grupo()
        r = self.cli.post("/api/paradas/lote/eventos", json={"uuid": "l", "tipo": "CHEGADA", "itens": self._itens(ps[:3])}, headers=h)
        self.assertEqual(r.status_code, 400)

    def test_lote_comprovante_uma_foto_n_linhas_e_vai_pra_conferencia_manual(self):
        h, _rota, ps = self._rota_grupo()
        itens = self._itens(ps[:3], "f")
        import json as _json
        def enviar(conteudo=b"\xff\xd8\xff canhoto do grupo"):
            return self.cli.post("/api/paradas/lote/comprovantes", headers=h, content_type="multipart/form-data",
                                 data={"arquivo": (io.BytesIO(conteudo), "c.jpg"), "tipo": "CANHOTO", "uuid": "lote-f",
                                       "itens": _json.dumps(itens)})
        r = enviar()
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual(len(r.get_json()["itens"]), 3)
        conn = banco.conectar()
        linhas = conn.execute("SELECT * FROM nucleo_comprovantes ORDER BY parada_id").fetchall()
        conn.close()
        self.assertEqual([l["parada_id"] for l in linhas], [i["parada_id"] for i in itens])
        self.assertEqual(len({l["caminho_local"] for l in linhas}), 1)          # uma foto so em disco
        self.assertEqual(len(list((Path(self._tmp.name) / "fotos").rglob("*.jpg"))), 1)
        self.assertEqual({l["resultado_validacao"] for l in linhas}, {None})    # "Sem conferencia" no painel
        self.assertIn('"revisao_humana": true', linhas[0]["dados_json"])
        r = enviar(b"outro conteudo")                                            # reenvio: nada novo
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ja_registrado"])
        conn = banco.conectar()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM nucleo_comprovantes").fetchone()[0], 3)
        conn.close()
        self.assertEqual(len(list((Path(self._tmp.name) / "fotos").rglob("*.jpg"))), 1)

    def test_lote_comprovante_recusa_pedido_de_fora_do_grupo_sem_gravar_arquivo(self):
        h, _rota, ps = self._rota_grupo()
        import json as _json
        r = self.cli.post("/api/paradas/lote/comprovantes", headers=h, content_type="multipart/form-data",
                          data={"arquivo": (io.BytesIO(b"\xff\xd8\xff x"), "c.jpg"), "tipo": "CANHOTO", "uuid": "lote-f",
                                "itens": _json.dumps(self._itens([ps[0], ps[3]], "f"))})
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertEqual(list((Path(self._tmp.name) / "fotos").rglob("*.jpg")) if (Path(self._tmp.name) / "fotos").exists() else [], [])

    def test_motorista_cancela_pedagio_pendente(self):
        h = self._auth()
        rota_id = self._rota_app()
        self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={}, headers=h)
        self.cli.post(f"/api/rotas/{rota_id}/iniciar", json={}, headers=h)
        for uuid in ("pc1", "pc2"):
            r = self.cli.post(f"/api/rotas/{rota_id}/pedagios", headers=h,
                              data={"arquivo": (io.BytesIO(b"x"), "r.jpg"), "valor": "10", "uuid": uuid}, content_type="multipart/form-data")
            self.assertEqual(r.status_code, 201, r.get_json())
        ped = {p["uuid"]: p["id"] for p in self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()["pedagios"]}
        fin = self.cli.get(f"/api/financeiro?de={date.today()}&ate={date.today()}", headers=h).get_json()
        self.assertEqual(fin["pedagio_pendente"], 20.0)

        # Cancela o 1º: vira CANCELADO, sai do pendente do extrato, idempotente
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios/{ped['pc1']}/cancelar", headers=h)
        self.assertEqual(r.status_code, 200, r.get_json())
        por_uuid = {p["uuid"]: p for p in r.get_json()["pedagios"]}
        self.assertEqual((por_uuid["pc1"]["status"], por_uuid["pc2"]["status"]), ("CANCELADO", "PENDENTE"))
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios/{ped['pc1']}/cancelar", headers=h)
        self.assertEqual(r.status_code, 200)
        fin = self.cli.get(f"/api/financeiro?de={date.today()}&ate={date.today()}", headers=h).get_json()
        self.assertEqual((fin["pedagio_pendente"], fin["linhas"][0]["pedagios"]), (10.0, 1))

        # Painel já aprovou o 2º -> não cancela mais (409); pedágio de outra rota -> 404
        from nucleo import operacao
        conn = banco.conectar()
        operacao.revisar_pedagio(conn, ped["pc2"], "APROVADO", "hugo")
        conn.close()
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios/{ped['pc2']}/cancelar", headers=h)
        self.assertEqual(r.status_code, 409)
        self.assertIn("revisado", r.get_json()["erro"])
        r = self.cli.post(f"/api/rotas/{rota_id + 1}/pedagios/{ped['pc2']}/cancelar", headers=h)
        self.assertEqual(r.status_code, 404)
        conn = banco.conectar()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM nucleo_eventos WHERE tipo = 'PEDAGIO_CANCELADO'").fetchone()[0], 1)
        conn.close()

    def test_despesas_adicionais_estacionamento_descarga_outros(self):
        # Hugo, 14/09: mesmo fluxo do pedágio, com tipo; Outros exige descrição.
        h = self._auth()
        rota_id = self._rota_app()
        self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={}, headers=h)
        self.cli.post(f"/api/rotas/{rota_id}/iniciar", json={}, headers=h)

        def enviar(uuid, **campos):
            return self.cli.post(f"/api/rotas/{rota_id}/pedagios", headers=h, content_type="multipart/form-data",
                                 data={"arquivo": (io.BytesIO(uuid.encode()), "r.jpg"), "valor": "15", "uuid": uuid, **campos})

        conn = banco.conectar()
        paradas = [x[0] for x in conn.execute("SELECT id FROM nucleo_paradas WHERE rota_id = ? ORDER BY ordem", (rota_id,))]
        conn.close()
        # Estacionamento e Descarga exigem o pedido de referência, desta rota
        r = enviar("d0", tipo="ESTACIONAMENTO")
        self.assertEqual(r.status_code, 400)
        self.assertIn("pedido de referência", r.get_json()["erro"])
        r = enviar("d0b", tipo="DESCARGA", parada_id="999999")
        self.assertEqual(r.status_code, 400)
        self.assertIn("não é desta rota", r.get_json()["erro"])
        self.assertEqual(enviar("d1", tipo="ESTACIONAMENTO", parada_id=str(paradas[0])).status_code, 201)
        self.assertEqual(enviar("d2", tipo="descarga", parada_id=str(paradas[-1])).status_code, 201)
        r = enviar("d3", tipo="OUTROS")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Descreva", r.get_json()["erro"])
        self.assertEqual(enviar("d4", tipo="OUTROS", descricao="Balsa").status_code, 201)
        self.assertEqual(enviar("d5", tipo="GASOLINA").status_code, 400)
        self.assertEqual(enviar("d6").status_code, 201)             # app antigo: sem tipo = pedágio

        por_uuid = {p["uuid"]: p for p in self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()["pedagios"]}
        self.assertEqual(sorted(por_uuid), ["d1", "d2", "d4", "d6"])
        self.assertEqual((por_uuid["d1"]["tipo"], por_uuid["d1"]["tipo_rotulo"]), ("ESTACIONAMENTO", "Estacionamento"))
        self.assertEqual(por_uuid["d1"]["parada_id"], paradas[0])
        self.assertTrue(por_uuid["d1"]["pedido_codigo"])
        self.assertEqual(por_uuid["d2"]["tipo"], "DESCARGA")
        self.assertEqual((por_uuid["d4"]["tipo"], por_uuid["d4"]["descricao"]), ("OUTROS", "Balsa"))
        self.assertEqual(por_uuid["d6"]["tipo"], "PEDAGIO")
        pasta = Path(self._tmp.name) / "fotos" / f"rota-{rota_id}"
        self.assertEqual(len(list(pasta.glob("estacionamento_*.jpg"))), 1)
        # tudo pendente entra no pendente do extrato, como o pedágio
        fin = self.cli.get(f"/api/financeiro?de={date.today()}&ate={date.today()}", headers=h).get_json()
        self.assertEqual(fin["pedagio_pendente"], 60.0)

    def test_despesas_somadas_varias_fotos_num_lancamento(self):
        # Hugo, 07/12: pedágio = total + N fotos sem valor; demais tipos = valor e pedido por
        # recibo, o lançamento guarda a soma. O app manda 1 foto por requisição (ordem/total_fotos);
        # o lançamento só vira PENDENTE quando a última chega. Teto de 10 fotos.
        h = self._auth()
        rota_id = self._rota_app()
        self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={}, headers=h)
        self.cli.post(f"/api/rotas/{rota_id}/iniciar", json={}, headers=h)
        conn = banco.conectar()
        paradas = [x[0] for x in conn.execute("SELECT id FROM nucleo_paradas WHERE rota_id = ? ORDER BY ordem", (rota_id,))]
        conn.close()

        def foto(uuid, ordem, total, **campos):
            return self.cli.post(f"/api/rotas/{rota_id}/pedagios", headers=h, content_type="multipart/form-data",
                                 data={"arquivo": (io.BytesIO(f"{uuid}{ordem}".encode()), "r.jpg"), "uuid": uuid,
                                       "ordem": str(ordem), "total_fotos": str(total), **campos})

        def lista():
            return {p["uuid"]: p for p in self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()["pedagios"]}

        def extrato():
            return self.cli.get(f"/api/financeiro?de={date.today()}&ate={date.today()}", headers=h).get_json()["pedagio_pendente"]

        # Pedágio: 3 fotos, 1 total. Antes da última o lançamento é RECEBENDO e não entra no extrato.
        self.assertEqual(foto("m1", 1, 3, valor="47,80").status_code, 201)
        self.assertEqual(foto("m1", 2, 3, valor="47,80").status_code, 201)
        self.assertEqual((lista()["m1"]["status"], lista()["m1"]["n_fotos"]), ("RECEBENDO", 2))
        self.assertEqual(extrato(), 0.0)
        # reenvio do mesmo recibo (fila offline) não duplica
        r = foto("m1", 2, 3, valor="47,80")
        self.assertTrue(r.get_json()["ja_registrado"])
        r = foto("m1", 3, 3, valor="47,80")
        self.assertEqual(r.status_code, 201, r.get_json())
        ped = lista()["m1"]
        self.assertEqual((ped["status"], ped["tipo"], ped["valor_informado"], ped["n_fotos"]), ("PENDENTE", "PEDAGIO", 47.8, 3))
        self.assertEqual([i["valor"] for i in ped["itens"]], [None, None, None])
        self.assertEqual(len(list((Path(self._tmp.name) / "fotos" / f"rota-{rota_id}").glob("pedagio_m1_*.jpg"))), 3)
        self.assertEqual(extrato(), 47.8)
        # fechado: não aceita foto nova
        self.assertEqual(foto("m1", 4, 4, valor="47,80").status_code, 409)
        # teto de 10, ordem fora do total, sem total do pedágio
        self.assertIn("1 a 10", foto("m3", 1, 11, valor="5").get_json()["erro"])
        self.assertEqual(foto("m3", 3, 2, valor="5").status_code, 400)
        self.assertEqual(foto("m5", 1, 2).status_code, 400)
        for i in range(1, 11):
            self.assertEqual(foto("m4", i, 10, valor="5").status_code, 201)
        self.assertEqual((lista()["m4"]["status"], lista()["m4"]["n_fotos"]), ("PENDENTE", 10))

        # Estacionamento: 3 recibos em 3 pedidos, soma no lançamento
        recibos = [("18", paradas[0], "camera"), ("22,5", paradas[-1], "galeria"), ("15", paradas[0], "camera")]
        for i, (v, par, org) in enumerate(recibos, start=1):
            r = foto("e1", i, 3, tipo="ESTACIONAMENTO", valor=v, parada_id=str(par), origem=org)
            self.assertEqual(r.status_code, 201, r.get_json())
        est = lista()["e1"]
        self.assertEqual((est["status"], est["valor_informado"], est["n_fotos"]), ("PENDENTE", 55.5, 3))
        self.assertEqual([(i["valor"], i["parada_id"], i["origem"]) for i in est["itens"]],
                         [(18.0, paradas[0], "CAMERA"), (22.5, paradas[-1], "GALERIA"), (15.0, paradas[0], "CAMERA")])
        self.assertIsNone(est["parada_id"])            # pedidos diferentes: cada recibo guarda o seu
        # pedido ou valor faltando num recibo; Outros pede descrição
        self.assertIn("pedido de referência", foto("e2", 1, 2, tipo="ESTACIONAMENTO", valor="5").get_json()["erro"])
        self.assertIn("Informe o valor", foto("e3", 1, 2, tipo="DESCARGA", parada_id=str(paradas[0])).get_json()["erro"])
        self.assertEqual(foto("o2", 1, 2, tipo="OUTROS", valor="5").status_code, 400)
        for i, v in enumerate(("10", "7"), start=1):
            self.assertEqual(foto("o1", i, 2, tipo="OUTROS", descricao="Balsa", valor=v).status_code, 201)
        self.assertEqual(lista()["o1"]["valor_informado"], 17.0)

        # Motorista cancela um lançamento ainda RECEBENDO
        foto("c1", 1, 2, valor="9")
        pid = lista()["c1"]["id"]
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios/{pid}/cancelar", headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual({p["uuid"]: p["status"] for p in r.get_json()["pedagios"]}["c1"], "CANCELADO")
        self.assertEqual(foto("c1", 2, 2, valor="9").status_code, 409)     # foto atrasada do cancelado: descartada

        # extrato: 47,80 + 5 + 55,50 + 17 (RECEBENDO e cancelado não entram)
        self.assertEqual(extrato(), 125.3)

    def test_pedagio_so_em_rota_em_andamento_ou_concluida(self):
        h = self._auth()
        rota_id = self._rota_app()
        r = self.cli.post(f"/api/rotas/{rota_id}/pedagios", headers=h,
                          data={"arquivo": (io.BytesIO(b"x"), "r.jpg"), "valor": "5", "uuid": "p-cedo"}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()["pedagios"], [])

    def test_painel_pedagios_filtra_por_periodo_e_motorista(self):
        from nucleo import operacao
        ontem = (date.today() - timedelta(days=1)).isoformat()
        semana = (date.today() - timedelta(days=8)).isoformat()
        r_hoje = self._rota_app(rascunho_id=1)
        r_ontem = self._rota_app(rascunho_id=2, data=ontem)
        r_outro = self._rota_app(rascunho_id=3, data=semana, agent_id=999)
        conn = banco.conectar()
        conn.execute("UPDATE nucleo_rotas SET motorista_nome = 'Zé Outro' WHERE id = ?", (r_outro,))
        for uuid, rota_id, agent, valor, status in (("a", r_hoje, AGENT, 10.0, "PENDENTE"), ("b", r_ontem, AGENT, 20.0, "APROVADO"),
                                                     ("c", r_outro, 999, 30.0, "PENDENTE")):
            conn.execute("""INSERT INTO nucleo_pedagios (uuid, rota_id, agent_id, valor_informado, status, valor_aprovado)
                            VALUES (?, ?, ?, ?, ?, ?)""", (uuid, rota_id, agent, valor, status, valor if status == "APROVADO" else None))
        conn.commit()

        # Sem filtro: só pendentes por padrão; TODOS traz os 3, mais recente (data da rota) primeiro
        self.assertEqual([p["uuid"] for p in operacao.listar_pedagios_painel(conn)], ["a", "c"])
        self.assertEqual([p["uuid"] for p in operacao.listar_pedagios_painel(conn, None)], ["a", "b", "c"])
        # Período da rota (inclusive) e motorista
        self.assertEqual([p["uuid"] for p in operacao.listar_pedagios_painel(conn, None, data_inicio=ontem)], ["a", "b"])
        self.assertEqual([p["uuid"] for p in operacao.listar_pedagios_painel(conn, None, data_inicio=ontem, data_fim=ontem)], ["b"])
        self.assertEqual([p["uuid"] for p in operacao.listar_pedagios_painel(conn, None, agent_id=999)], ["c"])
        self.assertEqual(operacao.listar_pedagios_painel(conn, "PENDENTE", data_inicio=ontem, agent_id=999), [])
        # Contagens das abas respeitam os mesmos filtros
        self.assertEqual(operacao.contar_pedagios_painel(conn), {"PENDENTE": 2, "APROVADO": 1})
        self.assertEqual(operacao.contar_pedagios_painel(conn, data_inicio=ontem), {"PENDENTE": 1, "APROVADO": 1})
        self.assertEqual(operacao.contar_pedagios_painel(conn, agent_id=999), {"PENDENTE": 1})
        # Opções do filtro de motorista: quem já mandou pedágio, em ordem alfabética
        self.assertEqual(operacao.motoristas_com_pedagio(conn),
                         [{"agent_id": AGENT, "nome": "Teste"}, {"agent_id": 999, "nome": "Zé Outro"}])
        conn.close()

    def test_rota_de_amanha_so_avisa_e_libera_a_meia_noite(self):
        h = self._auth()
        amanha = (date.today() + timedelta(days=1)).isoformat()
        rota_id = self._rota_app(data=amanha)

        lista = self.cli.get(f"/api/rotas?de={amanha}&ate={amanha}", headers=h).get_json()["rotas"]
        self.assertEqual(len(lista), 1)
        for r in (lista[0], self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()):
            self.assertFalse(r["liberada"])
            self.assertEqual(r["paradas"], [])
            self.assertIsNone(r["nome"])
            self.assertEqual(r["total_paradas"], 0)
            self.assertEqual(r["start_at"], f"{amanha} 07:00:00")
            self.assertNotIn("km_estimado", r)
        for acao in ("aceitar", "recusar", "iniciar"):
            self.assertEqual(self.cli.post(f"/api/rotas/{rota_id}/{acao}", json={}, headers=h).status_code, 409, acao)
        conn = banco.conectar()
        parada_id = conn.execute("SELECT id FROM nucleo_paradas WHERE rota_id = ?", (rota_id,)).fetchone()["id"]
        self.assertEqual(conn.execute("SELECT status FROM nucleo_rotas WHERE id = ?", (rota_id,)).fetchone()["status"], "PLANEJADA")
        conn.close()
        self.assertEqual(self.cli.post(f"/api/paradas/{parada_id}/eventos", json={"uuid": "u1", "tipo": "CHEGADA"}, headers=h).status_code, 409)

        # Virou o dia: a mesma rota abre inteira.
        class _Amanha(date):
            @classmethod
            def today(cls):
                return date.fromisoformat(amanha)
        from nucleo import operacao
        with mock.patch.object(operacao, "date", _Amanha):
            r = self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()
            self.assertTrue(r["liberada"])
            self.assertEqual(len(r["paradas"]), 2)
            self.assertEqual(self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={}, headers=h).status_code, 200)

    def test_rota_vuupt_e_somente_leitura_mas_aceite_alimenta_confirmacao(self):
        h = self._auth()
        conn = banco.conectar()
        conn.execute("""CREATE TABLE confirmacoes_rota (id INTEGER PRIMARY KEY, vuupt_route_id INTEGER, agent_id INTEGER,
                        data_rota TEXT, token TEXT, status TEXT DEFAULT 'AGUARDANDO', motivo_recusa TEXT, respondido_em TEXT)""")
        conn.execute("INSERT INTO confirmacoes_rota (vuupt_route_id, agent_id, data_rota, token) VALUES (777, ?, ?, 't')", (AGENT, date.today().isoformat()))
        conn.commit()
        rota_id = rotas.materializar_rascunho(_rascunho(), banco.PROVEDOR_VUUPT, vuupt_route_id=777, conn=conn)
        conn.close()

        r = self.cli.get(f"/api/rotas/{rota_id}", headers=h).get_json()
        self.assertFalse(r["editavel"])
        self.assertEqual(r["confirmacao"]["status"], "AGUARDANDO")
        self.assertEqual(self.cli.post(f"/api/rotas/{rota_id}/iniciar", json={}, headers=h).status_code, 409)
        p1 = r["paradas"][0]["id"]
        self.assertEqual(self.cli.post(f"/api/paradas/{p1}/eventos", json={"uuid": "x", "tipo": "ENTREGUE"}, headers=h).status_code, 409)

        r = self.cli.post(f"/api/rotas/{rota_id}/recusar", json={"motivo": "carro quebrado"}, headers=h).get_json()
        self.assertEqual(r["confirmacao"]["status"], "RECUSADO")
        self.assertEqual(r["confirmacao"]["motivo_recusa"], "carro quebrado")
        r = self.cli.post(f"/api/rotas/{rota_id}/aceitar", json={}, headers=h).get_json()
        self.assertEqual(r["confirmacao"]["status"], "CONFIRMADO")
        self.assertEqual(r["status"], "ACEITA")

    def test_ofertas_claim_atomico_e_cancelamento(self):
        h = self._auth()
        import json as _json
        conn = banco.conectar()
        conn.execute("""CREATE TABLE ofertas_rota (id INTEGER PRIMARY KEY, rascunho_id INTEGER UNIQUE, data_alvo TEXT,
                        resumo_json TEXT, agent_ids_elegiveis TEXT, status TEXT DEFAULT 'ABERTA', escolhido_por INTEGER,
                        escolhido_em TEXT, criado_em TEXT, sincronizado_em TEXT, aplicado_em TEXT)""")
        hoje = date.today().isoformat()
        conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, sincronizado_em) VALUES (10, ?, ?, ?, 'x')",
                     (hoje, _json.dumps({"regiao": "ZONA NORTE", "paradas": 12}), _json.dumps([{"agent_id": AGENT, "cpf": CPF}])))
        conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis) VALUES (11, ?, '{}', ?)",
                     (hoje, _json.dumps([{"agent_id": 1}])))
        conn.execute("INSERT INTO bd_motoristas (AGENT_ID_VUUPT, MAX_ROTAS_DIA, NOME_MOTORISTA, criado_em, atualizado_em) "
                     "VALUES (?, 2, 'm', '1', '1')", (AGENT,))        # o setUp ja da uma rota hoje a ele
        conn.commit()
        conn.close()

        r = self.cli.get("/api/ofertas", headers=h).get_json()
        self.assertEqual([o["rascunho_id"] for o in r["abertas"]], [10])
        self.assertEqual(self.cli.post("/api/ofertas/11/escolher", headers=h).status_code, 404)
        r = self.cli.post("/api/ofertas/10/escolher", headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["minhas"][0]["rascunho_id"], 10)
        self.assertEqual(self.cli.post("/api/ofertas/10/escolher", headers=h).status_code, 409)  # já escolhida

        conn = banco.conectar()
        row = conn.execute("SELECT status, escolhido_por, sincronizado_em FROM ofertas_rota WHERE rascunho_id = 10").fetchone()
        self.assertEqual((row[0], row[1], row[2]), ("ESCOLHIDA", AGENT, None))  # sincronizado_em=NULL -> push pra VPS
        conn.close()

        # A escolhida diz se o rascunho ja virou rota enviada (o app tira das "Proximas rotas" quando a rota chega).
        self.assertIsNone(self.cli.get("/api/ofertas", headers=h).get_json()["minhas"][0]["rota_id"])
        rota_id = self._rota_app()
        conn = banco.conectar()
        conn.execute("UPDATE nucleo_rotas SET rascunho_id = 10, provedor = ? WHERE id = ?", (banco.PROVEDOR_VUUPT, rota_id))
        conn.commit()
        conn.close()
        self.assertEqual(self.cli.get("/api/ofertas", headers=h).get_json()["minhas"][0]["rota_id"], rota_id)

        # Piloto da oferta completa: a escolhida leva valor, saida e dia de pagamento (card "Proximas rotas" do app).
        from nucleo import oferta_detalhe
        with mock.patch.object(oferta_detalhe, "PILOTO", {AGENT}), \
             mock.patch.object(oferta_detalhe, "detalhe", return_value={"valor_aproximado": 524.42, "saida": "09:00"}):
            minha = self.cli.get("/api/ofertas", headers=h).get_json()["minhas"][0]
        self.assertEqual((minha["valor_aproximado"], minha["saida"]), (524.42, "09:00"))
        self.assertTrue(minha["pagamento"])

        r = self.cli.post("/api/ofertas/10/cancelar", headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["abertas"]), 1)

    def _oferta_aplicada(self, rascunho_id):
        """Oferta ja escolhida pelo motorista e aplicada no planejamento (rascunho com o nome dele)."""
        conn = banco.conectar()
        conn.execute("""CREATE TABLE IF NOT EXISTS ofertas_rota (id INTEGER PRIMARY KEY, rascunho_id INTEGER UNIQUE, data_alvo TEXT,
                        resumo_json TEXT, agent_ids_elegiveis TEXT, status TEXT DEFAULT 'ABERTA', escolhido_por INTEGER,
                        escolhido_em TEXT, criado_em TEXT, sincronizado_em TEXT, aplicado_em TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS rascunhos_rota (id INTEGER PRIMARY KEY, nome TEXT, status TEXT, agent_id INTEGER,
                        vehicle_id INTEGER, motorista_nome TEXT, atualizado_em TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS ofertas_avisos (rascunho_id INTEGER NOT NULL, agent_id INTEGER NOT NULL,
                        onda INTEGER NOT NULL DEFAULT 0, avisado_em TEXT NOT NULL, PRIMARY KEY (rascunho_id, agent_id))""")
        conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, status, escolhido_por, "
                     "escolhido_em, criado_em, sincronizado_em, aplicado_em) VALUES (?, ?, '{}', ?, 'ESCOLHIDA', ?, 'e', 'c0', 'x', 'a')",
                     (rascunho_id, (date.today() + timedelta(days=3)).isoformat(), json.dumps([{"agent_id": AGENT}, {"agent_id": 7}]), AGENT))
        conn.execute("INSERT INTO rascunhos_rota (id, nome, status, agent_id, vehicle_id, motorista_nome) VALUES (?, 'Planejamento #1', 'RASCUNHO', ?, 9, 'Motorista Teste')",
                     (rascunho_id, AGENT))
        conn.execute("INSERT INTO ofertas_avisos VALUES (?, 7, 0, 'antes')", (rascunho_id,))
        conn.commit()
        conn.close()

    def _desistir_como_piloto(self, h, rascunho_id):
        """POST /cancelar com o motorista no piloto. Devolve (resposta, info que iria no e-mail da equipe ou None)."""
        import threading
        from nucleo import desistencia_oferta, oferta_detalhe
        avisado, infos = threading.Event(), []
        def aviso(_cfg, info):
            infos.append(info)
            avisado.set()
        with mock.patch.object(oferta_detalhe, "PILOTO", {AGENT}), mock.patch.object(oferta_detalhe, "detalhe", return_value=None), \
             mock.patch.object(desistencia_oferta, "avisar_equipe", side_effect=aviso):
            r = self.cli.post(f"/api/ofertas/{rascunho_id}/cancelar", headers=h)
            if r.status_code == 200:
                self.assertTrue(avisado.wait(5), "e-mail da equipe nao foi disparado")
        return r, (infos[0] if infos else None)

    def test_piloto_desiste_de_rota_ja_no_planejamento_e_ela_volta_a_ser_oferta(self):
        from nucleo import desistencia_oferta
        h = self._auth()
        self._oferta_aplicada(30)
        # Com a trava religada (ABERTO_A_TODOS False), fora do piloto segue como antes: depois de aplicada nao desiste pelo app.
        from nucleo import oferta_detalhe
        with mock.patch.object(oferta_detalhe, "ABERTO_A_TODOS", False):
            r = self.cli.post("/api/ofertas/30/cancelar", headers=h)
            self.assertEqual(r.status_code, 409)
            self.assertNotIn("pode_desistir", self.cli.get("/api/ofertas", headers=h).get_json()["minhas"][0])

        r, info = self._desistir_como_piloto(h, 30)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual([o["rascunho_id"] for o in r.get_json()["abertas"]], [30])     # voltou a ser oferta
        self.assertEqual(r.get_json()["minhas"], [])
        self.assertEqual((info["resultado"], info["motorista"], info["rota"]), (desistencia_oferta.REABERTA, "Motorista Teste", "Planejamento #1"))
        conn = banco.conectar()
        rasc = conn.execute("SELECT status, agent_id, vehicle_id, motorista_nome FROM rascunhos_rota WHERE id = 30").fetchone()
        self.assertEqual(tuple(rasc), ("OFERTADA", None, None, None))
        o = conn.execute("SELECT status, escolhido_por, aplicado_em, criado_em, sincronizado_em FROM ofertas_rota WHERE rascunho_id = 30").fetchone()
        self.assertEqual((o["status"], o["escolhido_por"], o["aplicado_em"], o["sincronizado_em"]), ("ABERTA", None, None, None))
        self.assertNotEqual(o["criado_em"], "c0")       # versao nova: o push de rota nova sai de novo pros outros
        # so quem desistiu fica marcado como ja avisado
        self.assertEqual([a["agent_id"] for a in conn.execute("SELECT agent_id FROM ofertas_avisos WHERE rascunho_id = 30")], [AGENT])
        conn.close()

    def test_piloto_nao_desiste_se_a_operacao_ja_mexeu_no_rascunho(self):
        h = self._auth()
        self._oferta_aplicada(31)
        conn = banco.conectar()
        conn.execute("UPDATE rascunhos_rota SET agent_id = 7 WHERE id = 31")
        conn.commit()
        conn.close()
        r, info = self._desistir_como_piloto(h, 31)
        self.assertEqual(r.status_code, 409)
        self.assertIn("alterada pela operação", r.get_json()["erro"])
        self.assertIsNone(info)

    def test_piloto_desiste_de_rota_ja_enviada_ate_iniciar(self):
        from nucleo import desistencia_oferta, ofertas_rota_enviada
        h = self._auth()
        self._oferta_aplicada(32)
        rota_id = self._rota_app(data=(date.today() + timedelta(days=3)).isoformat())
        conn = banco.conectar()
        conn.execute("UPDATE nucleo_rotas SET rascunho_id = 32, provedor = ?, status = ? WHERE id = ?",
                     (banco.PROVEDOR_VUUPT, banco.ROTA_ACEITA, rota_id))
        conn.execute("UPDATE rascunhos_rota SET status = 'ENVIADO' WHERE id = 32")
        conn.commit()
        conn.close()
        with mock.patch.object(ofertas_rota_enviada, "montar_resumo", return_value={"paradas": 2}):
            # chave da oferta de rota enviada desligada: recusa registrada, sem oferta, e o e-mail diz
            r, info = self._desistir_como_piloto(h, 32)
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertEqual(info["resultado"], desistencia_oferta.ENVIADA_SEM_OFERTA)
            self.assertEqual(r.get_json()["minhas"], [])        # saiu das escolhidas dele
            conn = banco.conectar()
            self.assertEqual(conn.execute("SELECT status FROM nucleo_rotas WHERE id = ?", (rota_id,)).fetchone()[0], banco.ROTA_PLANEJADA)
            ev = conn.execute("SELECT tipo, dados_json FROM nucleo_eventos WHERE rota_id = ? ORDER BY id DESC LIMIT 1", (rota_id,)).fetchone()
            self.assertEqual(ev["tipo"], "ROTA_RECUSADA")
            self.assertIn(desistencia_oferta.MOTIVO, ev["dados_json"])
            self.assertIsNone(ofertas_rota_enviada.oferta_da_rota(conn, rota_id))
            # ele aceita de novo e, com a chave ligada, a desistencia abre a rota pros outros na hora (rota de daqui a 3 dias)
            conn.execute("UPDATE nucleo_rotas SET status = ? WHERE id = ?", (banco.ROTA_ACEITA, rota_id))
            conn.execute("INSERT INTO nucleo_eventos (tipo, origem, rota_id, agent_id, ocorrido_em) VALUES ('ROTA_ACEITA', 'APP', ?, ?, ?)",
                         (rota_id, AGENT, banco.agora()))
            conn.commit()
            conn.close()
            self.app.config["CONFIG_PROJETO"]["api_motorista"]["rota_sem_aceite"] = {"ativo": True}
            r, info = self._desistir_como_piloto(h, 32)
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertEqual(info["resultado"], desistencia_oferta.ENVIADA_OFERTADA)
            conn = banco.conectar()
            oferta = ofertas_rota_enviada.oferta_da_rota(conn, rota_id)
            self.assertEqual((oferta["status"], oferta["motivo"], oferta["agent_original"]),
                             (ofertas_rota_enviada.ABERTA, ofertas_rota_enviada.MOTIVO_RECUSA, AGENT))
            # rota ja iniciada nao tem desistencia
            conn.execute("DELETE FROM nucleo_ofertas_rota WHERE rota_id = ?", (rota_id,))
            conn.execute("UPDATE nucleo_rotas SET status = ? WHERE id = ?", (banco.ROTA_EM_ROTA, rota_id))
            conn.execute("INSERT INTO nucleo_eventos (tipo, origem, rota_id, agent_id, ocorrido_em) VALUES ('ROTA_ACEITA', 'APP', ?, ?, ?)",
                         (rota_id, AGENT, banco.agora()))
            conn.commit()
            conn.close()
            r, info = self._desistir_como_piloto(h, 32)
            self.assertEqual(r.status_code, 409)
            self.assertIn("não dá mais pra desistir", r.get_json()["erro"])

    def test_ofertas_escolha_passa_pela_pagina_publica(self):
        # Hugo, 14/09: com o marketplace configurado, a disputa é na página
        # pública; aqui só espelha. Sem isso a reconciliação desfazia a escolha.
        from nucleo import marketplace_remoto, operacao
        h = self._auth()
        import json as _json
        conn = banco.conectar()
        conn.execute("""CREATE TABLE ofertas_rota (id INTEGER PRIMARY KEY, rascunho_id INTEGER UNIQUE, data_alvo TEXT,
                        resumo_json TEXT, agent_ids_elegiveis TEXT, status TEXT DEFAULT 'ABERTA', escolhido_por INTEGER,
                        escolhido_em TEXT, criado_em TEXT, sincronizado_em TEXT, aplicado_em TEXT)""")
        hoje = date.today().isoformat()
        for rid in (20, 21, 22):
            conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, sincronizado_em) VALUES (?, ?, '{}', ?, 'x')",
                         (rid, hoje, _json.dumps([{"agent_id": AGENT, "vagas_restantes": 3}])))
        conn.execute("INSERT INTO bd_motoristas (AGENT_ID_VUUPT, MAX_ROTAS_DIA, NOME_MOTORISTA, criado_em, atualizado_em) "
                     "VALUES (?, 3, 'm', '1', '1')", (AGENT,))        # cadastro com 3 rotas por dia
        conn.commit()
        conn.close()

        remoto = mock.Mock()
        self.app.config["CONFIG_PROJETO"]["confirmacao_rotas"] = {"url_base": "https://x", "sync_secret": "s"}
        with mock.patch.object(marketplace_remoto.ClienteMarketplace, "do_config", return_value=remoto):
            # ganhou lá -> espelha aqui, já sincronizado
            remoto.escolher.return_value = (200, {"ok": True, "escolhido_em": "2026-09-14 10:00:00"})
            r = self.cli.post("/api/ofertas/20/escolher", headers=h)
            self.assertEqual(r.status_code, 200, r.get_json())
            remoto.escolher.assert_called_once_with(20, AGENT)
            conn = banco.conectar()
            row = conn.execute("SELECT status, escolhido_por, escolhido_em, sincronizado_em FROM ofertas_rota WHERE rascunho_id = 20").fetchone()
            conn.close()
            self.assertEqual((row[0], row[1], row[2]), ("ESCOLHIDA", AGENT, "2026-09-14 10:00:00"))
            self.assertIsNotNone(row[3])

            # outro motorista ganhou lá -> 409 e a oferta sai da lista do app
            remoto.escolher.return_value = (409, {"erro": "Essa rota não está mais disponível -- outro motorista já escolheu (ou ela foi retirada)."})
            r = self.cli.post("/api/ofertas/21/escolher", headers=h)
            self.assertEqual(r.status_code, 409)
            self.assertNotIn(21, [o["rascunho_id"] for o in self.cli.get("/api/ofertas", headers=h).get_json()["abertas"]])

            # página pública fora do ar -> 503 e NADA muda aqui
            remoto.escolher.side_effect = marketplace_remoto.SemConexaoMarketplace("timeout")
            self.assertEqual(self.cli.post("/api/ofertas/22/escolher", headers=h).status_code, 503)
            conn = banco.conectar()
            self.assertEqual(conn.execute("SELECT status FROM ofertas_rota WHERE rascunho_id = 22").fetchone()[0], "ABERTA")
            conn.close()

            # cancelar: passa lá e espelha
            remoto.cancelar.return_value = (200, {"ok": True})
            r = self.cli.post("/api/ofertas/20/cancelar", headers=h)
            self.assertEqual(r.status_code, 200, r.get_json())
            remoto.cancelar.assert_called_once_with(20, AGENT)
            self.assertIn(20, [o["rascunho_id"] for o in r.get_json()["abertas"]])

            # já aplicada no planejamento -> não cancela nem chama a página
            remoto.escolher.side_effect = None
            remoto.escolher.return_value = (200, {"ok": True})
            self.cli.post("/api/ofertas/20/escolher", headers=h)
            conn = banco.conectar()
            conn.execute("UPDATE ofertas_rota SET aplicado_em = 'x' WHERE rascunho_id = 20")
            conn.commit()
            conn.close()
            remoto.cancelar.reset_mock()
            self.assertEqual(self.cli.post("/api/ofertas/20/cancelar", headers=h).status_code, 409)
            remoto.cancelar.assert_not_called()

    def test_disponibilidade(self):
        h = self._auth()
        hoje = date.today()
        r = self.cli.put("/api/disponibilidade", json={"de": hoje.isoformat(), "ate": (hoje + timedelta(days=2)).isoformat(),
                                                       "disponivel": False, "motivo": "férias"}, headers=h)
        self.assertEqual(r.get_json()["dias"], 3)
        r = self.cli.get(f"/api/disponibilidade?de={hoje}&ate={hoje + timedelta(days=5)}", headers=h).get_json()
        self.assertEqual(len(r["ajustes"]), 3)
        self.assertFalse(r["ajustes"][0]["disponivel"])
        r = self.cli.put("/api/disponibilidade", json={"data": hoje.isoformat(), "disponivel": None}, headers=h)
        self.assertEqual(len(r.get_json()["ajustes"]), 0)

    def test_disponibilidade_dono_decide_pelo_motorista_do_carro(self):
        # Erick (AGENT) e dono do carro do Caio (agent 555): so o Erick decide
        # a disponibilidade do Caio; o Caio le a agenda mas nao grava.
        conn = banco.conectar()
        auth.criar_ou_atualizar_motorista(conn, "11122233344", "Caio", "123456", agent_id=555)
        auth.criar_ou_atualizar_motorista(conn, "55566677788", "Outro", "123456", agent_id=777)
        conn.execute("UPDATE motoristas SET responsavel_agent_id = ? WHERE agent_id = 555", (AGENT,))
        conn.commit()
        conn.close()
        hoje = date.today().isoformat()
        h = self._auth()
        r = self.cli.put("/api/disponibilidade", json={"data": hoje, "disponivel": False, "agent_id": 555}, headers=h)
        self.assertEqual(r.status_code, 200, r.get_json())
        r = self.cli.get(f"/api/disponibilidade?de={hoje}&ate={hoje}&agent_id=555", headers=h).get_json()
        self.assertEqual([a["disponivel"] for a in r["ajustes"]], [False])
        self.assertEqual(r["gerenciados"], [{"agent_id": 555, "nome": "Caio"}])
        self.assertEqual(self.cli.get(f"/api/disponibilidade?de={hoje}&ate={hoje}", headers=h).get_json()["ajustes"], [])

        r = self.cli.post("/api/login", json={"cpf": "11122233344", "pin": "123456"}).get_json()
        hc = {"Authorization": f"Bearer {r['acesso']}"}
        self.assertEqual(self.cli.get(f"/api/disponibilidade?de={hoje}&ate={hoje}", headers=hc).get_json()["ajustes"][0]["disponivel"], False)
        self.assertEqual(self.cli.put("/api/disponibilidade", json={"data": hoje, "disponivel": True}, headers=hc).status_code, 403)

        r = self.cli.post("/api/login", json={"cpf": "55566677788", "pin": "123456"}).get_json()
        ho = {"Authorization": f"Bearer {r['acesso']}"}
        self.assertEqual(self.cli.put("/api/disponibilidade", json={"data": hoje, "disponivel": True, "agent_id": 555}, headers=ho).status_code, 403)

    def test_checklist(self):
        h = self._auth()
        r = self.cli.get("/api/checklist", headers=h).get_json()
        self.assertEqual(r["fluxos"]["ENTREGUE"][0]["chave"], "nome_recebedor")
        self.assertEqual(r["motivos"][0]["motivo_texto"], "Local fechado")

    def test_troca_de_pin_obrigatoria_no_primeiro_acesso(self):
        # PIN inicial igual pra todos (Hugo, 08/10): o cadastro marca trocar_pin
        # e o app obriga a troca no primeiro acesso.
        conn = banco.conectar()
        auth.criar_ou_atualizar_motorista(conn, "98765432100", "Novato", "123456", agent_id=7, trocar_pin=True)
        conn.close()
        r = self._login(cpf="98765432100", pin="123456")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["motorista"]["trocar_pin"])
        self.assertFalse(self._login().get_json()["motorista"]["trocar_pin"])   # motorista do setUp: sem troca
        h = {"Authorization": f"Bearer {r.get_json()['acesso']}"}

        # Com o PIN provisório só /eu e /trocar-pin respondem (revisão 08/10)
        self.assertEqual(self.cli.get("/api/eu", headers=h).status_code, 200)
        self.assertEqual(self.cli.get("/api/rotas", headers=h).status_code, 403)
        self.assertEqual(self.cli.get("/api/atendimento/nao-lidas", headers=h).status_code, 403)

        # PIN atual errado -> 401 (e conta tentativa como no login)
        r = self.cli.post("/api/trocar-pin", json={"pin_atual": "000000", "pin_novo": "482913"}, headers=h)
        self.assertEqual(r.status_code, 401)
        # PIN novo fora do formato, igual ao atual ou fácil demais -> 400
        for fraco in ("12345", "123456", "111111", "654321", "012345", "987654"):
            r = self.cli.post("/api/trocar-pin", json={"pin_atual": "123456", "pin_novo": fraco}, headers=h)
            self.assertEqual(r.status_code, 400, fraco)

        # Troca certa: tokens novos, flag limpa, token antigo morre, PIN novo entra e libera o resto
        r = self.cli.post("/api/trocar-pin", json={"pin_atual": "123456", "pin_novo": "482913"}, headers=h)
        self.assertEqual(r.status_code, 200, r.get_json())
        novo = r.get_json()
        self.assertFalse(novo["motorista"]["trocar_pin"])
        self.assertEqual(self.cli.get("/api/eu", headers=h).status_code, 401)
        h2 = {"Authorization": f"Bearer {novo['acesso']}"}
        self.assertEqual(self.cli.get("/api/eu", headers=h2).status_code, 200)
        self.assertEqual(self.cli.get("/api/rotas", headers=h2).status_code, 200)
        self.assertEqual(self._login(cpf="98765432100", pin="123456").status_code, 401)
        self.assertFalse(self._login(cpf="98765432100", pin="482913").get_json()["motorista"]["trocar_pin"])


class TestApiPixLinkUnico(unittest.TestCase):
    """/api/pix (link unico de troca de PIX): flag, data de nascimento obrigatoria e freio por IP."""
    CPF_VALIDO = "52998224725"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patch_db = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        self._patch_db.start()

    def tearDown(self):
        self._patch_db.stop()
        self._tmp.cleanup()

    def _cli_pix(self, ativo=True):
        cfg = {"api_motorista": {"secret_key": "segredo-de-teste", "pasta_comprovantes": "x", "gcs_ativo": False}}
        if ativo:
            cfg["pix_motoristas"] = {"ativo": True}
        return api_motorista.criar_app(cfg).test_client()

    def test_pix_desligado_responde_503(self):
        r = self._cli_pix(ativo=False).post("/api/pix", json={"cpf": self.CPF_VALIDO, "chave_pix": "p", "data_nascimento": "1990-05-17"})
        self.assertEqual(r.status_code, 503)

    def test_pix_exige_data_de_nascimento(self):
        r = self._cli_pix().post("/api/pix", json={"cpf": self.CPF_VALIDO, "chave_pix": "p"})
        self.assertEqual((r.status_code, r.get_json()["erro"]), (400, "Informe a data de nascimento."))

    def test_pix_tem_freio_por_ip_mesmo_com_cpf_que_nao_e_de_motorista(self):
        cli = self._cli_pix()
        corpo = {"cpf": self.CPF_VALIDO, "chave_pix": "p", "data_nascimento": "1990-05-17"}
        for _ in range(60):   # LIMITE_ROTA_IP_HORA
            self.assertEqual(cli.post("/api/pix", json=corpo).status_code, 201)
        self.assertEqual(cli.post("/api/pix", json=corpo).status_code, 429)


if __name__ == "__main__":
    unittest.main()

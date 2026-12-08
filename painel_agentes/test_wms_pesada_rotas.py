# -*- coding: utf-8 -*-
"""
Rotas da pesagem na entrada: marcar o produto, pesar, cancelar, PDF da etiqueta e marcar impressa.

    py -3.11 -m unittest test_wms_pesada_rotas   (de dentro de painel_agentes/)
"""
import sys
import unittest
import uuid as _uuid
from pathlib import Path

_AQUI = Path(__file__).parent
for _p in (_AQUI.parent, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import wms  # noqa: E402
import wms_caixas  # noqa: E402
import wms_doca  # noqa: E402
import wms_fila_impressao  # noqa: E402
from test_wms_doca_tela import Base, ORIGEM  # noqa: E402

REC, ITEM = 1, 10


def _u():
    return str(_uuid.uuid4())


class BasePesagem(Base):
    def setUp(self):
        super().setUp()
        conn = wms_doca.conectar()
        conn.execute("INSERT INTO wms_recebimentos (id, id_stokki, codigo, estado, lido_em, atualizado_em) "
                     "VALUES (1, 5001, '#PE-5001', 'ESPERADO', '2026-12-08 10:00:00', '2026-12-08 10:00:00')")
        conn.execute("INSERT INTO wms_recebimento_itens (id, recebimento_id, linha, descricao, qtd_embalagem, "
                     "qtd_un, produto_id) VALUES (10, 1, 1, 'ITEM', 1, 25, 1)")
        conn.commit()
        wms.definir_pesagem(conn, 1, True, 0.5, 5)
        conn.close()

    def url(self, fim=""):
        return f"/api/wms/recebimentos/{REC}/conferencia/itens/{ITEM}/pesada{fim}"

    def pesar(self, peso="1,25", uuid=None, **extra):
        return self.cliente.post(self.url(), json={"uuid": uuid or _u(), "peso_kg": peso, "lote": "L1",
                                                   **extra}, headers=ORIGEM)

    def serial_de(self, r):
        return r.get_json()["serial"]


class MarcaDoProduto(Base):
    def post(self, corpo, produto=1):
        return self.cliente.post(f"/api/wms/produtos/{produto}/pesagem", json=corpo, headers=ORIGEM)

    def test_galpao_recebe_403(self):
        self.entrar("galpao")
        self.assertEqual(self.post({"pesar_entrada": True}).status_code, 403)

    def test_total_grava_marca_e_faixa(self):
        self.entrar("total")
        r = self.post({"pesar_entrada": True, "peso_min_kg": "0,5", "peso_max_kg": "3"})
        self.assertEqual(r.status_code, 200)
        p = r.get_json()["produto"]
        self.assertEqual((p["pesar_entrada"], p["peso_min_kg"], p["peso_max_kg"]), (True, 0.5, 3.0))

    def test_faixa_incompleta_400(self):
        self.entrar("total")
        self.assertEqual(self.post({"pesar_entrada": True, "peso_min_kg": "0,5"}).status_code, 400)

    def test_desligar_zera(self):
        self.entrar("total")
        self.post({"pesar_entrada": True, "peso_min_kg": 1, "peso_max_kg": 2})
        p = self.post({"pesar_entrada": False}).get_json()["produto"]
        self.assertEqual((p["pesar_entrada"], p["peso_min_kg"]), (False, None))

    def test_produto_inexistente_404(self):
        self.entrar("total")
        self.assertEqual(self.post({"pesar_entrada": True}, produto=999).status_code, 404)


class Pesada(BasePesagem):
    def setUp(self):
        super().setUp()
        self.entrar("galpao")
        self.operador()

    def test_pesada_devolve_serial_e_pdf_url(self):
        r = self.pesar("1,25")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        j = r.get_json()
        self.assertTrue(j["serial"].startswith("C"))
        self.assertEqual(j["peso_kg"], 1.25)
        self.assertEqual(j["item"], {"quantidade": 1.25, "caixas": 1})
        self.assertTrue(j["pdf_url"].endswith(f"/api/wms/pesadas/pdf/{j['impressao_id']}"))

    def test_recebimento_traz_marca_faixa_e_pesadas_do_item(self):
        item = self.cliente.get(f"/api/wms/recebimentos/{REC}").get_json()["itens"][0]
        self.assertTrue(item["pesar_entrada"])
        self.assertEqual((item["peso_min_kg"], item["peso_max_kg"]), (0.5, 5.0))
        self.assertEqual(item["pesadas"], [])
        serial = self.serial_de(self.pesar("1,25"))
        item = self.cliente.get(f"/api/wms/recebimentos/{REC}").get_json()["itens"][0]
        self.assertEqual([(p["serial"], p["peso_kg"], p["impresso"]) for p in item["pesadas"]],
                         [(serial, 1.25, False)])

    def test_sem_login_nao_passa(self):
        self.cliente.get("/sair")
        with self.cliente.session_transaction() as s:
            s.clear()
        r = self.pesar()
        self.assertIn(r.status_code, (401, 403))

    def test_sem_operador_409(self):
        with self.cliente.session_transaction() as s:
            s.pop("wms_operador", None)
        self.assertEqual(self.pesar().status_code, 409)

    def test_uuid_fora_do_formato_do_aparelho_400(self):
        r = self.cliente.post(self.url(), json={"uuid": "cx-forjado", "peso_kg": 1, "lote": "L1"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)

    def test_sem_uuid_400(self):
        r = self.cliente.post(self.url(), json={"peso_kg": 1, "lote": "L1"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)

    def test_pesada_repetida_devolve_duplicado(self):
        u = _u()
        a = self.pesar("1,5", uuid=u).get_json()
        b = self.pesar("1,5", uuid=u).get_json()
        self.assertFalse(a["duplicado"])
        self.assertTrue(b["duplicado"])
        self.assertEqual(a["serial"], b["serial"])

    def test_erro_de_faixa_volta_400_com_mensagem(self):
        r = self.pesar("9")
        self.assertEqual(r.status_code, 400)
        self.assertIn("faixa", r.get_json()["erro"])

    def test_peso_invalido_400(self):
        for peso in ("abc", "0", "-1", "", None):
            with self.subTest(peso=peso):
                self.assertEqual(self.pesar(peso).status_code, 400)

    def test_mesma_origem_obrigatoria(self):
        r = self.cliente.post(self.url(), json={"uuid": _u(), "peso_kg": 1, "lote": "L1"},
                              headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_cancelar_pesada(self):
        a = self.serial_de(self.pesar("1"))
        b = self.serial_de(self.pesar("2"))
        r = self.cliente.post(self.url("/cancelar"), json={"serial": a}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.get_json()["item"], {"quantidade": 2.0, "caixas": 1})
        self.assertEqual(r.get_json()["serial"], a)
        self.assertNotEqual(a, b)

    def test_cancelar_caixa_que_nao_e_pesada_400(self):
        conn = wms_caixas.conectar()
        comum = wms_caixas.criar_caixas(conn, produto_id=1, lote="L1", validade=None, qtd_un=1,
                                        quantidade=1)["seriais"][0]
        conn.close()
        r = self.cliente.post(self.url("/cancelar"), json={"serial": comum}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)


class PdfEImpresso(BasePesagem):
    def setUp(self):
        super().setUp()
        self.entrar("galpao")
        self.operador()

    def test_pdf_da_pesada_e_pdf_valido(self):
        j = self.pesar("1,25").get_json()
        r = self.cliente.get(j["pdf_url"])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertTrue(r.data.startswith(b"%PDF"))

    def test_pdf_usa_a_calibracao_do_config(self):
        self.cfg["wms"]["etiqueta_orientacao"] = "retrato"
        j = self.pesar("1,25").get_json()
        retrato = self.cliente.get(j["pdf_url"]).data
        self.cfg["wms"]["etiqueta_orientacao"] = "paisagem"
        paisagem = self.cliente.get(j["pdf_url"]).data
        self.assertFalse(retrato == paisagem)

    def test_pdf_recusa_trabalho_de_volume(self):
        conn = wms_caixas.conectar()
        i = wms_fila_impressao.enfileirar(conn, tipo="VOLUME", tamanho="10x15", itens=["FV|PS-1|1|1"], titulo="v")
        conn.commit()
        conn.close()
        self.assertEqual(self.cliente.get(f"/api/wms/pesadas/pdf/{i}").status_code, 400)

    def test_pdf_recusa_trabalho_de_caixa_comum(self):
        conn = wms_caixas.conectar()
        i = wms_caixas.criar_caixas(conn, produto_id=1, lote="L1", validade=None, qtd_un=1,
                                    quantidade=1)["impressao_id"]
        conn.close()
        self.assertEqual(self.cliente.get(f"/api/wms/pesadas/pdf/{i}").status_code, 400)

    def test_pdf_de_trabalho_inexistente_404(self):
        self.assertEqual(self.cliente.get("/api/wms/pesadas/pdf/9999").status_code, 404)

    def test_impresso_marca_o_trabalho(self):
        j = self.pesar("1,25").get_json()
        r = self.cliente.post("/api/wms/pesadas/impresso", json={"impressao_id": j["impressao_id"]},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.get_json()["trabalho"]["situacao"], "IMPRESSO")
        self.assertEqual(r.get_json()["trabalho"]["impresso_por"], "Ana")

    def test_impresso_recusa_trabalho_de_volume(self):
        conn = wms_caixas.conectar()
        i = wms_fila_impressao.enfileirar(conn, tipo="VOLUME", tamanho="10x15", itens=["FV|PS-1|1|1"], titulo="v")
        conn.commit()
        conn.close()
        r = self.cliente.post("/api/wms/pesadas/impresso", json={"impressao_id": i}, headers=ORIGEM)
        self.assertEqual(r.status_code, 400)

    def test_impresso_sem_operador_409(self):
        j = self.pesar("1").get_json()
        with self.cliente.session_transaction() as s:
            s.pop("wms_operador", None)
        r = self.cliente.post("/api/wms/pesadas/impresso", json={"impressao_id": j["impressao_id"]},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 409)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Rotas do painel da chegada (Receber) e trava da conferencia sem checklist.

    py -3.11 -m unittest test_wms_chegada_tela   (de dentro de painel_agentes/)

Nenhum e-mail sai: as funcoes de wms_chegada_avisos sao trocadas por mock.
"""
import io
import uuid
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
for _p in (_AQUI.parent, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_wms_doca_tela as doca  # noqa: E402
import wms  # noqa: E402
import wms_caixas  # noqa: E402
import wms_chegada  # noqa: E402
import wms_chegada_avisos  # noqa: E402
import wms_doca  # noqa: E402
from test_fila_etiquetas_tela import painel_agentes  # noqa: E402

ORIGEM = doca.ORIGEM
OK_CLIENTE = [{"enviado": True}]


def _png():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 10, 10)).save(buf, format="PNG")
    return buf.getvalue()


class Base(doca.Base):
    def setUp(self):
        super().setUp()
        self.cfg["portal_cliente"] = {"secret_key": "segredo-de-teste"}
        self.etapas()
        self.entrar("total")
        self.operador()
        self.pasta = Path(wms.DB_PATH).parent / "chegadas"
        for nome, retorno in (("avisar_escritorio", {"enviado": True}),
                              ("avisar_cliente_chegada", OK_CLIENTE),
                              ("pedir_liberacao", {"enviado": True, "motivo": "", "destinos": ["a@b.c"]})):
            p = mock.patch.object(wms_chegada_avisos, nome, return_value=retorno)
            setattr(self, "m_" + nome, p.start())
            self.addCleanup(p.stop)

    def receb(self, id_stokki=1, embarcador="EMB", produto=1):
        conn = wms_caixas.conectar()
        cur = conn.execute(
            "INSERT INTO wms_recebimentos (id_stokki, stkkc_id, embarcador, lido_em, atualizado_em) "
            "VALUES (?, ?, ?, '2026-11-22', '2026-11-22')", (id_stokki, "E1", embarcador))
        rid = cur.lastrowid
        conn.execute("INSERT INTO wms_recebimento_itens (recebimento_id, linha, qtd_embalagem, produto_id) "
                     "VALUES (?, 1, 1, ?)", (rid, produto))
        conn.commit()
        conn.close()
        return rid

    def produto_frio(self, classe="REFRIGERADO"):
        conn = wms_caixas.conectar()
        conn.execute("UPDATE wms_produtos SET temperatura = ? WHERE id = 1", (classe,))
        conn.commit()
        conn.close()

    def abrir(self, rid, uuid=doca.UUID):
        r = self.enviar("/api/wms/chegadas", {"uuid": uuid, "recebimento_ids": [rid]})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()["chegada"]["id"]

    def foto(self, cid, tipo):
        return self.cliente.post(f"/api/wms/chegadas/{cid}/fotos", headers=ORIGEM,
                                 data={"tipo": tipo, "foto": (io.BytesIO(_png()), "f.png")},
                                 content_type="multipart/form-data")

    def dados(self, **mud):
        d = {"motorista": "Jose Silva", "placa": "ABC1D23", "integra": True, "observacao": "",
             "temperaturas": {"REFRIGERADO": "5"}}
        d.update(mud)
        d["temperaturas"] = dict(d["temperaturas"])
        d["temperaturas"].setdefault("AMBIENTE", "22")   # produto sem marca = ambiente: tambem mede
        return d

    def chegada_pronta(self, rid, **mud):
        cid = self.abrir(rid)
        for tipo in ("CAMINHAO_ABERTO", "CARGA", "TERMOMETRO", "AVARIA"):
            self.assertEqual(self.foto(cid, tipo).status_code, 200)
        r = self.enviar(f"/api/wms/chegadas/{cid}/concluir", self.dados(**mud))
        self.assertEqual(r.status_code, 200, r.get_json())
        return cid, r.get_json()

    def aguardando(self):
        self.produto_frio()
        rid = self.receb()
        cid, r = self.chegada_pronta(rid, temperaturas={"REFRIGERADO": "12"})
        self.assertEqual(r["chegada"]["estado"], "AGUARDANDO_ESCRITORIO")
        return rid, cid


class Lista(Base):
    def test_lista_marca_chegada_estado(self):
        rid = self.receb()
        rec = self.cliente.get("/api/wms/recebimentos").get_json()["recebimentos"][0]
        self.assertEqual((rec["usa_etapas"], rec["chegada_estado"], rec["chegada_id"]), (True, "SEM_CHEGADA", None))
        cid = self.abrir(rid)
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertEqual((rec["usa_etapas"], rec["chegada_estado"], rec["chegada_id"]), (True, "RASCUNHO", cid))

    def test_lista_le_o_config_um_numero_fixo_de_vezes(self):
        leituras = []
        for n, novos in ((1, (1,)), (5, (2, 3, 4, 5))):
            for id_stokki in novos:
                self.receb(id_stokki=id_stokki)
            painel_agentes._carregar_config.reset_mock()
            self.assertEqual(len(self.cliente.get("/api/wms/recebimentos").get_json()["recebimentos"]), n)
            leituras.append(painel_agentes._carregar_config.call_count)
        self.assertEqual(leituras[0], leituras[1])


class Trava(Base):
    MSG = "Faça o Receber (checklist da chegada) antes de conferir."

    def tres_rotas(self, rid):
        return [
            self.enviar("/api/wms/caixas/C0000001/ativar", {"recebimento_id": rid}),
            self.enviar(f"/api/wms/recebimentos/{rid}/itens/1/enderecar", {"qtd": 1, "uuid": "x"}),
            self.enviar(f"/api/wms/recebimentos/{rid}/encerrar", {}),
        ]

    def test_conferir_sem_chegada_e_barrado(self):
        rid = self.receb()
        self.entrar("galpao")   # o escritorio pode encerrar o que nao veio (test_escritorio_encerra_...)
        for r in self.tres_rotas(rid):
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.get_json()["erro"], self.MSG)

    def test_conferir_com_chegada_liberada_passa(self):
        rid = self.receb()
        self.chegada_pronta(rid)
        self.assertEqual(self.tres_rotas(rid)[0].status_code, 400)  # caixa inexistente: passou da trava
        for r in self.tres_rotas(rid):
            self.assertNotEqual((r.get_json() or {}).get("erro"), self.MSG)
        r = self.enviar(f"/api/wms/recebimentos/{rid}/itens/1/enderecar", {"qtd": 1, "uuid": "x1"})
        self.assertEqual(r.status_code, 200, r.get_json())

    def encerrar(self, rid):
        with mock.patch.object(painel_agentes.wms_faltas_recebimento, "notificar_faltas",
                               return_value={"enviado": False, "motivo": "teste"}) as m:
            r = self.enviar(f"/api/wms/recebimentos/{rid}/encerrar", {"observacao": "não veio"})
        return r, m

    def test_escritorio_encerra_recebimento_sem_chegada(self):
        rid = self.receb()
        conn = wms_caixas.conectar()
        conn.execute("UPDATE wms_recebimento_itens SET qtd_un = 6 WHERE recebimento_id = ?", (rid,))
        conn.commit()
        conn.close()
        r, m = self.encerrar(rid)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["recebimento"]["estado"], "DIVERGENCIA")
        m.assert_called_once()   # a falta segue o relatorio de sempre

    def test_escritorio_encerra_depois_de_nao_recebida(self):
        rid, cid = self.aguardando()
        self.assertEqual(self.enviar(f"/api/wms/chegadas/{cid}/nao-receber", {"motivo": "carga quente"}).status_code, 200)
        r, _ = self.encerrar(rid)
        self.assertEqual(r.status_code, 200, r.get_json())

    def test_recebimento_traz_o_motivo_da_carga_nao_recebida(self):
        # a tela de encerrar sem receber preenche a observacao com ele
        rid, cid = self.aguardando()
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertEqual(rec["nao_recebida_motivo"], "")
        self.enviar(f"/api/wms/chegadas/{cid}/nao-receber", {"motivo": "carga quente"})
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertEqual((rec["chegada_estado"], rec["nao_recebida_motivo"]), ("SEM_CHEGADA", "carga quente"))
        rec = self.cliente.get("/api/wms/recebimentos").get_json()["recebimentos"][0]
        self.assertEqual(rec["nao_recebida_motivo"], "carga quente")
        self.abrir(rid, uuid="u-de-novo")   # chegou de novo: chegada viva, sem motivo
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertEqual((rec["chegada_estado"], rec["nao_recebida_motivo"]), ("RASCUNHO", ""))

    def test_escritorio_nao_encerra_com_chegada_viva(self):
        rid, cid = self.aguardando()
        r, m = self.encerrar(rid)
        self.assertEqual((r.status_code, r.get_json()["erro"]), (400, self.MSG))
        m.assert_not_called()
        self.enviar(f"/api/wms/chegadas/{cid}/nao-receber", {"motivo": "carga quente"})
        self.abrir(rid, uuid="u-rascunho")   # rascunho tambem e chegada viva
        self.assertEqual(self.encerrar(rid)[0].status_code, 400)

    def test_galpao_nao_encerra_sem_chegada(self):
        rid = self.receb()
        self.entrar("galpao")
        r, m = self.encerrar(rid)
        self.assertEqual((r.status_code, r.get_json()["erro"]), (400, self.MSG))
        m.assert_not_called()

    def ja_conferido(self, rid, qtd=2):
        conn = wms_caixas.conectar()
        conn.execute("UPDATE wms_recebimento_itens SET qtd_enderecada = ? WHERE recebimento_id = ?", (qtd, rid))
        conn.commit()
        conn.close()

    def test_recebimento_ja_em_conferencia_segue_sem_checklist(self):
        rid = self.receb()
        self.ja_conferido(rid)   # comecou no fluxo antigo, antes de o embarcador ganhar etapas
        self.entrar("galpao")
        rec = self.cliente.get("/api/wms/recebimentos").get_json()["recebimentos"][0]
        self.assertEqual((rec["usa_etapas"], rec["chegada_estado"], rec["chegada_id"]), (True, "JA_EM_CONFERENCIA", None))
        r = self.enviar(f"/api/wms/recebimentos/{rid}/itens/1/enderecar", {"qtd": 1, "uuid": "x2"})
        self.assertEqual(r.status_code, 200, r.get_json())
        r, _ = self.encerrar(rid)
        self.assertEqual(r.status_code, 200, r.get_json())

    def test_recebimento_com_chegada_recusada_continua_na_trava(self):
        rid, cid = self.aguardando()
        self.enviar(f"/api/wms/chegadas/{cid}/nao-receber", {"motivo": "carga quente"})
        self.ja_conferido(rid)
        self.entrar("galpao")
        self.assertEqual(self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]["chegada_estado"],
                         "SEM_CHEGADA")
        for r in self.tres_rotas(rid):
            self.assertEqual(r.get_json()["erro"], self.MSG)

    def test_embarcador_sem_etapas_nao_tem_trava(self):
        self.cfg["wms"]["pilotos"] = []
        rid = self.receb()
        for r in self.tres_rotas(rid):
            self.assertNotEqual((r.get_json() or {}).get("erro"), self.MSG)
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertFalse(rec["usa_etapas"])


class CrossUsaEtapas(Base):
    """Recebimento de entrada Cross passa pelo Receber e pela conferencia cega, mesmo fora de wms.pilotos."""
    def _amarrar(self, rid, fluxo):
        conn = wms_caixas.conectar()
        conn.execute("CREATE TABLE IF NOT EXISTS portal_entradas (id INTEGER PRIMARY KEY, status TEXT, "
                     "fluxo TEXT, wms_recebimento_id INTEGER)")
        conn.execute("INSERT INTO portal_entradas (status, fluxo, wms_recebimento_id) VALUES ('CHEGOU', ?, ?)",
                     (fluxo, rid))
        conn.commit()
        conn.close()

    def test_cross_usa_etapas_fora_dos_pilotos(self):
        self.cfg["wms"]["pilotos"] = []
        rid = self.receb()
        self._amarrar(rid, "cross")
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertTrue(rec["usa_etapas"])
        self.entrar("galpao")
        for r in Trava.tres_rotas(self, rid):
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.get_json()["erro"], Trava.MSG)

    def test_flag_por_item_cross_fora_dos_pilotos(self):
        self.cfg["wms"]["pilotos"] = []
        cross, normal = self.receb(id_stokki=1), self.receb(id_stokki=2)
        self._amarrar(cross, "cross")
        self.assertTrue(self.cliente.get(f"/api/wms/recebimentos/{cross}").get_json()["itens"][0]["usa_etapas"])
        self.assertFalse(self.cliente.get(f"/api/wms/recebimentos/{normal}").get_json()["itens"][0]["usa_etapas"])

    def test_filtro_para_conferir_usa_o_flag_do_recebimento(self):
        html = (Path(painel_agentes.app.root_path) / "templates" / "wms.html").read_text(encoding="utf-8")
        self.assertIn("const paraConferir = (x) => !x.usa_etapas ||", html)

    def test_armazenagem_fora_dos_pilotos_segue_sem_etapas(self):
        self.cfg["wms"]["pilotos"] = []
        rid = self.receb()
        self._amarrar(rid, None)
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertFalse(rec["usa_etapas"])


class ReceberTodos(Base):
    """wms.receber_todos: o Receber vale pra qualquer embarcador, sem trava de conferir."""
    def setUp(self):
        super().setUp()
        self.cfg["wms"]["pilotos"] = []
        self.cfg["wms"]["receber_todos"] = True

    def test_lista_marca_chegada_mas_nao_usa_etapas(self):
        rid = self.receb()
        rec = self.cliente.get("/api/wms/recebimentos").get_json()["recebimentos"][0]
        self.assertEqual((rec["usa_etapas"], rec["chegada_estado"], rec["chegada_id"]), (False, "SEM_CHEGADA", None))
        cid = self.abrir(rid)
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertEqual((rec["usa_etapas"], rec["chegada_estado"], rec["chegada_id"]), (False, "RASCUNHO", cid))

    def test_conferir_sem_chegada_nao_e_barrado(self):
        rid = self.receb()
        r = self.enviar(f"/api/wms/recebimentos/{rid}/encerrar", {})
        self.assertNotEqual((r.get_json() or {}).get("erro"), Trava.MSG)

    def test_bootstrap_avisa_a_tela(self):
        self.assertTrue(self.cliente.get("/api/wms/bootstrap").get_json()["receber_todos"])
        self.cfg["wms"]["receber_todos"] = False
        self.assertFalse(self.cliente.get("/api/wms/bootstrap").get_json()["receber_todos"])

    def test_desligada_e_sem_etapas_nao_marca_nada(self):
        self.cfg["wms"]["receber_todos"] = False
        self.receb()
        rec = self.cliente.get("/api/wms/recebimentos").get_json()["recebimentos"][0]
        self.assertEqual((rec["usa_etapas"], rec["chegada_estado"], rec["chegada_id"]), (False, "SEM_CHEGADA", None))


class EntradaNaDoca(Base):
    """ENTRADA por quantidade na doca (/movimentos) so pela conferencia de recebimento liberado."""
    def saldo_doca(self):
        conn = wms.conectar()
        try:
            return sum(s["quantidade"] for s in wms.saldos_produto(conn, 1) if s["posicao"] == "DOC1-P1")
        finally:
            conn.close()

    def entrada(self, rota="/api/wms/movimentos", **mud):
        m = {"uuid": "x" + uuid.uuid4().hex, "tipo": "ENTRADA", "produto_id": 1,
             "lote": "L1", "quantidade": 3, "destino": "DOC1-P1"}
        m.update(mud)
        if rota.endswith("lote"):
            return self.enviar(rota, {"movimentos": [m]})
        return self.enviar(rota, m)

    def setUp(self):
        super().setUp()
        self.cfg["wms"]["pilotos"] = [{"id": 48, "nome": "X", "etapas": True}]   # sem caixas: entrada por quantidade
        conn = wms.conectar()
        wms_doca.garantir_doca(conn)
        wms.criar_area(conn, "C1", "CONTAINER", "Container 1")
        wms.criar_posicao(conn, doca.POS)
        conn.close()

    def test_entrada_na_doca_sem_recebimento_e_barrada(self):
        r = self.entrada()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["erro"], "Entrada na doca só pela conferência de um recebimento.")
        self.assertEqual(self.saldo_doca(), 0)

    def test_entrada_na_doca_sem_chegada_liberada_e_barrada(self):
        rid = self.receb()
        r = self.entrada(recebimento_id=rid)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["erro"], Trava.MSG)
        self.assertEqual(self.saldo_doca(), 0)

    def test_entrada_na_doca_com_chegada_liberada_passa(self):
        rid = self.receb()
        self.chegada_pronta(rid)
        r = self.entrada(recebimento_id=rid)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.saldo_doca(), 3)

    def test_entrada_na_doca_de_produto_de_outro_recebimento_e_barrada(self):
        rid = self.receb()
        self.chegada_pronta(rid)
        conn = wms.conectar()
        conn.execute("INSERT INTO wms_produtos (id, stokki_id, sku, descricao, embarcador, embarcador_id, unidade, "
                     "atualizado_em) VALUES (2, 901, 'X2', 'OUTRO', 'EMB', 48, 'UN', '2026-09-21 10:00:00')")
        conn.commit()
        conn.close()
        r = self.entrada(recebimento_id=rid, produto_id=2)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["erro"], "Esse produto não é deste recebimento.")

    def test_entrada_avulsa_fora_da_doca_continua_livre(self):
        r = self.entrada(destino=doca.POS)
        self.assertEqual(r.status_code, 200, r.get_json())

    def test_lote_com_entrada_na_doca_respeita_a_trava(self):
        rid = self.receb()
        r = self.entrada("/api/wms/movimentos/lote", recebimento_id=rid)
        res = r.get_json()["resultados"][0]
        self.assertFalse(res["ok"])
        self.assertEqual(res["erro"], Trava.MSG)
        self.assertEqual(self.saldo_doca(), 0)


class Fluxo(Base):
    def test_fluxo_completo_na_faixa(self):
        self.produto_frio()
        rid = self.receb()
        cid, r = self.chegada_pronta(rid)
        self.assertEqual(r["chegada"]["estado"], "LIBERADA")
        self.m_avisar_cliente_chegada.assert_called_once()
        self.m_avisar_escritorio.assert_not_called()
        self.assertEqual(r["avisos"], {"escritorio": None, "cliente": OK_CLIENTE})
        det = self.cliente.get(f"/api/wms/chegadas/{cid}").get_json()
        self.assertEqual(det["faixas"], {"REFRIGERADO": [0.0, 7.0]})
        self.assertEqual(det["classes"], ["REFRIGERADO"])

    def test_fora_da_faixa_avisa_escritorio_e_nao_o_cliente(self):
        self.aguardando()
        self.m_avisar_cliente_chegada.assert_not_called()
        self.assertEqual(self.m_avisar_escritorio.call_args.args[3], "TEMPERATURA")

    def test_avaria_avisa_escritorio(self):
        rid = self.receb()
        self.chegada_pronta(rid, integra=False, observacao="caixas amassadas")
        self.assertEqual(self.m_avisar_escritorio.call_args.args[3], "AVARIA")

    def test_falha_de_aviso_nao_desfaz(self):
        self.m_avisar_cliente_chegada.side_effect = RuntimeError("smtp")
        rid = self.receb()
        cid, r = self.chegada_pronta(rid)
        self.assertEqual(r["chegada"]["estado"], "LIBERADA")
        self.assertEqual(r["avisos"]["cliente"], None)

    def test_falha_do_aviso_do_escritorio_nao_desfaz(self):
        self.produto_frio()
        self.m_avisar_escritorio.side_effect = RuntimeError("smtp")
        rid = self.receb()
        cid, r = self.chegada_pronta(rid, temperaturas={"REFRIGERADO": "12"})
        self.assertEqual(r["chegada"]["estado"], "AGUARDANDO_ESCRITORIO")
        self.assertEqual(r["avisos"]["escritorio"], {"TEMPERATURA": None})

    def test_foto_e_remocao_depois_de_concluir_400(self):
        cid, _ = self.chegada_pronta(self.receb())
        self.assertEqual(self.foto(cid, "CARGA").status_code, 400)
        fid = self.cliente.get(f"/api/wms/chegadas/{cid}").get_json()["chegada"]["fotos"][0]["id"]
        r = self.cliente.delete(f"/api/wms/chegadas/{cid}/fotos/{fid}", headers=ORIGEM)
        self.assertEqual(r.status_code, 400)

    def test_concluir_invalido_400(self):
        cid = self.abrir(self.receb())
        r = self.enviar(f"/api/wms/chegadas/{cid}/concluir", {})
        self.assertEqual(r.status_code, 400)
        self.assertIn("erro", r.get_json())

    def test_foto_grande_demais_400(self):
        cid = self.abrir(self.receb())
        with mock.patch.object(wms_chegada, "MAX_FOTO_BYTES", 10):
            r = self.foto(cid, "CARGA")
        self.assertEqual(r.status_code, 400)

    def test_remover_foto(self):
        cid = self.abrir(self.receb())
        fid = self.foto(cid, "CARGA").get_json()["foto"]["id"]
        r = self.cliente.delete(f"/api/wms/chegadas/{cid}/fotos/{fid}", headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.cliente.get(f"/api/wms/chegadas/{cid}").get_json()["chegada"]["fotos"], [])

    def test_relatorio_pdf(self):
        cid, _ = self.chegada_pronta(self.receb())
        r = self.cliente.get(f"/wms/chegadas/{cid}/relatorio.pdf")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content_type, "application/pdf")
        self.assertTrue(r.data.startswith(b"%PDF"))

    def test_foto_servida_e_de_outra_chegada_404(self):
        a = self.abrir(self.receb(1), uuid="u-a")
        b = self.abrir(self.receb(2), uuid="u-b")
        fid = self.foto(a, "CARGA").get_json()["foto"]["id"]
        ok = self.cliente.get(f"/wms/chegadas/{a}/foto/{fid}")
        ok.close()
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.cliente.get(f"/wms/chegadas/{b}/foto/{fid}").status_code, 404)


class Descartar(Base):
    def apagar(self, cid):
        return self.cliente.delete(f"/api/wms/chegadas/{cid}", headers=ORIGEM)

    def test_descartar_rascunho(self):
        rid = self.receb()
        cid = self.abrir(rid)
        self.assertEqual(self.foto(cid, "CARGA").status_code, 200)
        r = self.apagar(cid)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.cliente.get(f"/api/wms/chegadas/{cid}").status_code, 404)
        self.assertEqual(list(self.pasta.glob("*")), [])
        rec = self.cliente.get(f"/api/wms/recebimentos/{rid}").get_json()["recebimento"]
        self.assertEqual((rec["chegada_estado"], rec["chegada_id"]), ("SEM_CHEGADA", None))

    def test_concluida_nao_descarta(self):
        cid, _ = self.chegada_pronta(self.receb())
        r = self.apagar(cid)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["erro"], "Esse checklist já foi concluído: não dá para descartar.")
        self.assertEqual(self.cliente.get(f"/api/wms/chegadas/{cid}").status_code, 200)

    def test_exige_operador_e_mesma_origem(self):
        cid = self.abrir(self.receb())
        self.assertEqual(self.cliente.delete(f"/api/wms/chegadas/{cid}").status_code, 403)
        with self.cliente.session_transaction() as s:
            s.pop("wms_operador")
        self.assertEqual(self.apagar(cid).status_code, 409)
        self.assertEqual(self.cliente.get(f"/api/wms/chegadas/{cid}").status_code, 200)


class Escritorio(Base):
    def test_galpao_nao_decide(self):
        rid, cid = self.aguardando()
        self.entrar("galpao")
        for rota, corpo in (("pedir-liberacao", {}), ("liberar-por-fora", {"texto": "x" * 12}),
                            ("nao-receber", {"motivo": "temperatura"})):
            r = self.enviar(f"/api/wms/chegadas/{cid}/{rota}", corpo)
            self.assertEqual(r.status_code, 403, rota)

    def test_pedir_liberacao_devolve_link(self):
        rid, cid = self.aguardando()
        r = self.enviar(f"/api/wms/chegadas/{cid}/pedir-liberacao", {})
        self.assertEqual(r.status_code, 200, r.get_json())
        corpo = r.get_json()
        self.assertIn("/liberacao/", corpo["link"])
        self.assertTrue(corpo["envio"]["enviado"])
        self.assertEqual(self.m_pedir_liberacao.call_args.args[3], corpo["link"])

    def test_pedir_liberacao_fora_do_estado_400(self):
        cid = self.abrir(self.receb())
        r = self.enviar(f"/api/wms/chegadas/{cid}/pedir-liberacao", {})
        self.assertEqual(r.status_code, 400)

    def test_liberar_por_fora_libera_e_avisa_cliente(self):
        rid, cid = self.aguardando()
        r = self.enviar(f"/api/wms/chegadas/{cid}/liberar-por-fora", {"texto": "Cliente autorizou por telefone"})
        self.assertEqual(r.status_code, 200, r.get_json())
        ch = r.get_json()["chegada"]
        self.assertEqual((ch["estado"], ch["liberacao_nome"]), ("LIBERADA", "teste"))
        self.m_avisar_cliente_chegada.assert_called_once()

    def test_nao_receber(self):
        rid, cid = self.aguardando()
        r = self.enviar(f"/api/wms/chegadas/{cid}/nao-receber", {"motivo": "carga quente"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["chegada"]["estado"], "NAO_RECEBIDA")
        self.m_avisar_cliente_chegada.assert_not_called()

    def test_erro_de_regra_vira_400(self):
        rid, cid = self.aguardando()
        r = self.enviar(f"/api/wms/chegadas/{cid}/nao-receber", {"motivo": ""})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["erro"], "Informe o motivo.")


class TelasNoHtml(Base):
    """Marcadores das telas Receber no HTML do /wms (nao ha harness de JS)."""

    def test_marcadores(self):
        self.entrar("galpao")
        h = self.cliente.get("/wms").get_data(as_text=True)
        for m in ("TELAS.receberHub", "3 etapas, na ordem", "TELAS.receberChegada", "TELAS.chegada1", "TELAS.chegada2", "TELAS.chegadaAguardando",
                  "Pedir liberação ao cliente", 'capture="environment"', "Relatório de Recebimento (PDF)",
                  "outro embarcador: faça um Receber separado", "Sem rede: a foto não foi enviada. Tente de novo."):
            self.assertIn(m, h)

    def test_inicio_tem_um_botao_recebimento_que_abre_as_3_etapas(self):
        # Hugo, 01/12: o botao do Inicio levava direto ao Receber; vira Recebimento (pagina das 3 etapas)
        # e os atalhos Conferir Recebimento e Guardar saem do Inicio. A aba de baixo ganha o mesmo nome.
        self.entrar("galpao")
        h = self.cliente.get("/wms").get_data(as_text=True)
        self.assertIn('data-ir="receberHub" style="grid-column:1 / -1"><b>Recebimento</b><span id="ini-recebimento">', h)
        self.assertIn("' para receber · ' + resumo.conferir + ' para conferir · ' + resumo.guardar + ' para guardar'", h)
        self.assertIn('data-aba="receber"><span class="ic">⇩</span>Recebimento</button>', h)
        self.assertNotIn("ini-chegada-n", h)
        self.assertNotIn("'Conferir Recebimento' : 'Receber'}</b><span id=\"ini-receber\">", h)

    def test_pedir_liberacao_desabilitado_depois_da_resposta(self):
        self.entrar("galpao")
        h = self.cliente.get("/wms").get_data(as_text=True)
        self.assertIn("id=\"btn-pedir\" ${c.resposta_cliente ? 'disabled' : ''}>Pedir liberação ao cliente", h)
        self.assertIn("O cliente já respondeu pelo link.", h)

    def test_ja_em_conferencia_vai_para_conferir(self):
        self.entrar("galpao")
        h = self.cliente.get("/wms").get_data(as_text=True)
        self.assertIn("['LIBERADA', 'JA_EM_CONFERENCIA'].includes(x.chegada_estado)", h)

    def test_encerrar_sem_receber_so_para_o_escritorio(self):
        self.entrar("galpao")
        h = self.cliente.get("/wms").get_data(as_text=True)
        self.assertIn("Encerrar sem receber", h)
        self.assertIn("S.podeAdministrar && x.chegada_estado === 'SEM_CHEGADA'", h)
        self.assertIn("ev.stopPropagation(); encerrarSemReceber(", h)   # nao marca o item da lista
        self.assertIn("Este recebimento será encerrado sem conferência. O que não foi conferido conta como "
                      "falta e o cliente recebe o relatório de faltas.", h)
        self.assertIn("'Carga não recebida: ' + r.recebimento.nao_recebida_motivo", h)
        self.assertIn('value="${esc(ctx.observacao || \'\')}"', h)

    def test_descartar_nas_duas_telas(self):
        self.entrar("galpao")
        h = self.cliente.get("/wms").get_data(as_text=True)
        self.assertIn("Descartar este checklist", h)
        self.assertEqual(h.count("${BOTAO_DESCARTAR}"), 2)
        self.assertEqual(h.count("ligarDescartar(ctx);"), 2)
        self.assertIn("api('/chegadas/' + id, { method: 'DELETE' })", h)


if __name__ == "__main__":
    unittest.main()

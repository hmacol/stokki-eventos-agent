"""
Folha de separacao na tela /expedicao: rotas /api/expedicao/separacao[/<rota_id>] (PDF de uma rota ou de
todas as rotas do dia) e os botoes da tela.
Rodar (de dentro de painel_agentes): py -3.11 -m unittest test_expedicao_separacao -v
"""
import io
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import expedicao  # noqa: E402
import gerar_folha_separacao as gfs  # noqa: E402
from test_fila_etiquetas_tela import painel_agentes  # noqa: E402

CFG = {"painel_agentes": {"usuario": "u", "senha": "s"}}
DIA = date(2026, 12, 3)


def _folha(numero: int, rota_id: int, pedidos: int):
    itens = [{"posicao": i, "codigo": f"PS-{i}", "embarcador": "DOURADO", "cliente": f"Cliente {i}",
              "volumes": 1, "volumes_conferidos": True} for i in range(1, pedidos + 1)]
    rota = {"id": rota_id, "name": f"Planejamento - 03/12 - #{numero}"}
    return rota, gfs.gerar_folha(rota, itens, "JOAO", DIA)


def _montar(_data_alvo, rota_id=None):
    folhas = [_folha(2, 202, 3), _folha(10, 210, 17)]      # a de 17 pedidos tem 2 paginas
    if rota_id is None:
        return folhas
    achadas = [f for f in folhas if f[0]["id"] == rota_id]
    if not achadas:
        raise ValueError("Rota nao encontrada")
    return achadas


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        for alvo, nome, valor in ((expedicao.gpr, "PASTA_ROMANEIOS", Path(tmp.name)),
                                  (expedicao.gfs, "montar_folhas", _montar),
                                  (painel_agentes, "_carregar_config", mock.Mock(return_value=CFG))):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        painel_agentes.app.config["TESTING"] = True

    def cliente(self, nivel="expedicao"):
        c = painel_agentes.app.test_client()
        with c.session_transaction() as s:
            s["nivel_acesso"] = nivel
            s["usuario"] = "teste"
        return c


class TestRotas(Base):
    def _paginas(self, resposta) -> int:
        self.assertEqual(resposta.mimetype, "application/pdf")
        return len(PdfReader(io.BytesIO(resposta.data)).pages)

    def test_uma_rota(self):
        r = self.cliente().get("/api/expedicao/separacao/202?data=2026-12-03")
        self.assertEqual(r.status_code, 200)
        self.assertIn("rota2_id202", r.headers["Content-Disposition"])
        self.assertEqual(self._paginas(r), 1)

    def test_todas_junta_as_paginas_na_ordem(self):
        r = self.cliente().get("/api/expedicao/separacao?data=2026-12-03")
        self.assertEqual(r.status_code, 200)
        self.assertIn("todas", r.headers["Content-Disposition"])
        self.assertEqual(self._paginas(r), 3)          # 1 pagina da rota #2 + 2 da rota #10

    def test_rota_inexistente_da_404(self):
        self.assertEqual(self.cliente().get("/api/expedicao/separacao/999?data=2026-12-03").status_code, 404)

    def test_sem_rota_com_pedido_da_404(self):
        with mock.patch.object(expedicao.gfs, "montar_folhas", return_value=[]):
            self.assertEqual(self.cliente().get("/api/expedicao/separacao?data=2026-12-03").status_code, 404)

    def test_galpao_nao_acessa(self):
        r = self.cliente("galpao").get("/api/expedicao/separacao?data=2026-12-03")
        self.assertNotEqual(r.status_code, 200)


class TestTela(Base):
    def test_botoes_na_tela(self):
        rotas = [{"id": 202, "nome": "Rota 2", "motorista": "JOAO", "placa": None, "pedidos": 3,
                  "inicio": "13:00", "pedidos_chip": [], "cancelada": False}]
        with mock.patch.object(painel_agentes, "listar_rotas_do_dia", return_value=rotas):
            html = self.cliente().get("/expedicao?data=2026-12-03").get_data(as_text=True)
        self.assertIn("/api/expedicao/separacao/202", html)               # uma rota
        self.assertIn("Imprimir todas as folhas de separação", html)      # todas
        self.assertIn("/api/expedicao/separacao?data=2026-12-03", html)


if __name__ == "__main__":
    unittest.main()


class NfNaFolha(unittest.TestCase):
    """A NF aparece sempre na linha do pedido (Quatro Estrelas: documento ou, sem ele, o numero do titulo)."""

    def _itens(self, mapa_nf):
        servicos = [
            {"code": "#PS-1", "sender_id": 21785428, "title": "#PS-1 - 183179 / QUATRO ESTRELAS / ANA"},
            {"code": "#PS-2-R1", "sender_id": 21785428, "title": "#PS-2 - 183180 / QUATRO ESTRELAS / BIA"},
            {"code": "#PS-3", "sender_id": 999, "title": "#PS-3 - 777 / OUTRO / CIA"},
        ]
        with mock.patch.object(gfs.rom.volumes_conferidos, "carregar", return_value={}), \
                mock.patch.object(gfs.rom, "_volumes_do_pedido", return_value=(True, 1, True)), \
                mock.patch.object(gfs.nf_pedido, "nf_por_codigo", return_value=mapa_nf):
            return gfs.montar_itens(servicos, {}, {})

    def test_nf_do_documento_vale_e_reentrega_usa_a_do_original(self):
        itens = self._itens({"PS-1": "5001", "PS-2": "5002", "PS-3": "6001"})
        self.assertEqual([i["nf"] for i in itens], ["5001", "5002", "6001"])

    def test_quatro_estrelas_sem_documento_usa_o_numero_do_titulo(self):
        itens = self._itens({})
        self.assertEqual([i["nf"] for i in itens], ["183179", "183180", ""])   # outro embarcador sem doc fica vazio ("—")

    def test_varias_nfs_e_sem_nf_desenham_sem_quebrar(self):
        itens = [{"posicao": 1, "codigo": "PS-1", "embarcador": "X", "cliente": "Y", "volumes": 1,
                  "volumes_conferidos": True, "nf": "183179, 183180, 183181, 183182"},
                 {"posicao": 2, "codigo": "PS-2", "embarcador": "X", "cliente": "Y", "volumes": 1,
                  "volumes_conferidos": True, "nf": ""}]
        paginas = gfs.gerar_folha({"id": 1, "name": "Planejamento - #1"}, itens, "JOAO", DIA)
        self.assertEqual(len(paginas), 1)

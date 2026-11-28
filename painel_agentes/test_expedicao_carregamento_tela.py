"""
Rotas /api/wms/carregar/* (app do galpao): bipagem das caixas no carregamento da rota.
Rodar (de dentro de painel_agentes): py -3.11 -m unittest test_expedicao_carregamento_tela -v
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import acesso_telas  # noqa: E402
import wms  # noqa: E402
import wms_separacao as sep  # noqa: E402
import expedicao_carregamento as ec  # noqa: E402
import expedicao_volumes as ev  # noqa: E402
from test_fila_etiquetas_tela import painel_agentes  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
CFG = {"painel_agentes": {"usuario": "u", "senha": "s"},
       "expedicao": {"carregamento_bipado": {"ativo": True}}}
ANA = {"id": "1", "nome": "Ana"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        for alvo, valor in ((wms, Path(self._tmp.name) / "dados.db"), (acesso_telas, Path(self._tmp.name) / "a.db")):
            p = mock.patch.object(alvo, "DB_PATH", valor)
            p.start()
            self.addCleanup(p.stop)
        for nome, valor in (("_carregar_config", mock.Mock(return_value=CFG)), ("_wms_gravar_operador", mock.Mock())):
            p = mock.patch.object(painel_agentes, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        sep.conectar().close()
        painel_agentes.app.config["TESTING"] = True
        conn = ec.conectar()
        try:
            self.rota = conn.execute(
                "INSERT INTO nucleo_rotas (data_rota, nome, agent_id, motorista_nome, status, provedor) "
                "VALUES (?, 'Rota Joao', 10, 'João Silva', 'ACEITA', 'APP')", (date.today().isoformat(),)).lastrowid
            for sid, codigo in ((1, "PS-1"), (2, "PS-2"), (3, "PS-3")):
                conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, destinatario_nome, remetente_nome) "
                             "VALUES (?,?,?,?,?,?)", (self.rota, sid, sid, codigo, "Mercado Bom", "FABENNE"))
                conn.execute("INSERT OR REPLACE INTO nucleo_pedidos (codigo, vuupt_service_id, status) VALUES (?, ?, 'EM_ROTA')",
                             (codigo, sid))
            conn.commit()
            ev.etiquetar(conn, "PS-1", 2, ANA, confirmado=True)
            self.qr1 = [ev.conteudo_qr(r["codigo"], r["numero"], r["total"], r["id_caixa"]) for r in conn.execute(
                "SELECT * FROM expedicao_volumes WHERE codigo = ? AND anulado_em IS NULL ORDER BY numero", (ev.codigo_base("PS-1"),))]
        finally:
            conn.close()

    def cliente(self, nivel="galpao"):
        c = painel_agentes.app.test_client()
        with c.session_transaction() as s:
            s["nivel_acesso"] = nivel
            s["usuario"] = "teste"
        return c

    def operador(self, op):
        return mock.patch.object(painel_agentes, "_wms_operador_atual", return_value=op)

    def post(self, c, url, corpo=None):
        return c.post(url, json=corpo or {}, headers=ORIGEM)


class TestRotasCarregar(Base):
    def test_fluxo_pelas_rotas(self):
        c = self.cliente("galpao")
        with self.operador(ANA):
            self.assertEqual([r["rota_id"] for r in c.get("/api/wms/carregar/rotas").get_json()["rotas"]], [self.rota])
            base = f"/api/wms/carregar/rotas/{self.rota}"
            r = self.post(c, base + "/bipe", {"texto": self.qr1[0]}).get_json()
            self.assertEqual((r["codigo"], r["bipadas"], r["painel"]["estado"]), ("PS-1", 1, "CARREGANDO"))
            self.assertEqual(self.post(c, base + "/caixa", {"codigo": "PS-1", "numero": 2}).get_json()["pedido_completo"], True)
            self.assertEqual(self.post(c, base + "/paradas/2/sem-etiqueta", {"codigo": "PS-2", "caixas": 3}).status_code, 200)
            self.assertEqual(self.post(c, base + "/paradas/3/nao-carregado", {"motivo": "Não coube"}).status_code, 200)
            f = self.post(c, base + "/fechar").get_json()
            self.assertEqual((f["ok"], f["painel"]["estado"]), (True, "CONFERIDO"))
            self.assertEqual(self.post(c, base + "/reabrir").get_json()["estado"], "CARREGANDO")
            self.assertEqual([p["codigo"] for p in c.get("/api/wms/carregar/sem-etiqueta").get_json()["pedidos"]], ["PS-2"])

    def test_recusa_vira_400_com_o_motivo_e_fechar_pendente_e_200(self):
        c = self.cliente("galpao")
        with self.operador(ANA):
            base = f"/api/wms/carregar/rotas/{self.rota}"
            r = self.post(c, base + "/bipe", {"texto": "7891234567890"})
            self.assertEqual((r.status_code, r.get_json()["erro"]), (400, "Isso nao e etiqueta de caixa."))
            f = self.post(c, base + "/fechar")
            self.assertEqual((f.status_code, f.get_json()["ok"], len(f.get_json()["pendentes"])), (200, False, 3))
            self.assertEqual(c.get("/api/wms/carregar/rotas/99999").status_code, 400)

    def test_sem_operador_sem_nivel_e_chave_desligada(self):
        c = self.cliente("galpao")
        base = f"/api/wms/carregar/rotas/{self.rota}"
        with self.operador(None):
            self.assertEqual(self.post(c, base + "/bipe", {"texto": self.qr1[0]}).status_code, 409)
        with self.operador(ANA):
            self.assertEqual(self.cliente("expedicao").get("/api/wms/carregar/rotas").status_code, 403)
            with mock.patch.object(painel_agentes, "_carregar_config", return_value={"painel_agentes": CFG["painel_agentes"]}):
                r = c.get("/api/wms/carregar/rotas")
                self.assertEqual((r.status_code, r.get_json()["erro"]), (400, "Carregamento por bipagem desligado."))
                self.assertFalse(c.get("/api/wms/bootstrap").get_json()["carregar_ativo"])
            self.assertTrue(c.get("/api/wms/bootstrap").get_json()["carregar_ativo"])


if __name__ == "__main__":
    unittest.main()

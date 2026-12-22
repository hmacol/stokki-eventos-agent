# -*- coding: utf-8 -*-
"""
Endpoints do botao "Mudar data" do Planejamento (Hugo, 22/12): POST
/api/planejamento/checar-mudanca-data e /api/planejamento/mudar-data. A orquestracao
e testada em test_mudar_data_rota.py; aqui so o contrato HTTP (login, nivel, CSRF,
trava de dia passado, corpo).

    py -3.11 -m unittest test_mudar_data_rota_tela -v   (de dentro de painel_agentes/)
"""
import builtins
import importlib.util
import io
import sys
import tempfile
import unittest
from datetime import date, timedelta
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

import acesso_telas  # noqa: E402
import mudar_data_rota  # noqa: E402
import rascunhos_rota  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
CONFIG = {"painel_agentes": {"usuario": "u", "senha": "s"}, "vuupt_api": {"token": "T"}}
MUDAR = "/api/planejamento/mudar-data"
CHECAR = "/api/planejamento/checar-mudanca-data"


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        db = Path(self._tmp.name) / "dados.db"
        for p in (mock.patch.object(acesso_telas, "DB_PATH", db),
                  mock.patch.object(rascunhos_rota, "DB_PATH", db),
                  mock.patch("mapa_util.carregar_remetentes_por_sender_id", lambda: {}),
                  mock.patch.object(painel_agentes, "_carregar_config", return_value=CONFIG)):
            p.start()
            self.addCleanup(p.stop)
        self.mudar = self._dubl("mudar", {"ok": True, "tipo": "rascunho"})
        self.checar = self._dubl("checar", {"ok": True, "status": "RASCUNHO"})
        painel_agentes.app.config["TESTING"] = True
        self.cliente = painel_agentes.app.test_client()

    def _dubl(self, nome, retorno):
        p = mock.patch.object(mudar_data_rota, nome, return_value=retorno)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def _logar(self, nivel="operador"):
        with self.cliente.session_transaction() as sess:
            sess["nivel_acesso"] = nivel
            sess["usuario"] = "teste"

    def _rascunho_do_dia(self, dia):
        rascunhos_rota.criar_lote_rascunhos(dia, [{"nome": "Litoral", "start_location_base_id": 1,
                                                   "start_at": f"{dia.isoformat()}T09:00:00Z", "sublote": []}])
        return rascunhos_rota.listar_rascunhos_do_dia(dia)[-1]["id"]


class TestEndpoints(_Base):

    def test_endpoint_exige_login_e_mesma_origem(self):
        corpo = {"rascunho_id": 1, "nova_data": "2026-12-23", "motivo": "x"}
        for url in (MUDAR, CHECAR):
            self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 401, url)   # sem sessao
        self._logar("total")
        for url in (MUDAR, CHECAR):
            self.assertEqual(self.cliente.post(url, json=corpo).status_code, 403, url)                   # sem Origin
            r = self.cliente.post(url, json=corpo, headers={"Origin": "http://outro.site"})
            self.assertEqual(r.status_code, 403, url)
        self.mudar.assert_not_called()
        self.checar.assert_not_called()

    def test_leitura_nao_muda_data(self):
        corpo = {"rascunho_id": 1, "nova_data": "2026-12-23", "motivo": "x"}
        for nivel in ("leitura",):
            self._logar(nivel)
            for url in (MUDAR, CHECAR):
                self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 403, (nivel, url))
        self.mudar.assert_not_called()
        for nivel in ("total", "operador", "logistica"):
            self._logar(nivel)
            self.assertEqual(self.cliente.post(MUDAR, json=corpo, headers=ORIGEM).status_code, 200, nivel)

    def test_data_invalida_da_400(self):
        self._logar()
        for url in (MUDAR, CHECAR):
            for corpo in ({"rascunho_id": 1, "nova_data": "23/12"}, {"rascunho_id": 1},
                          {"nova_data": "2026-12-23"}, {"rascunho_id": "x", "nova_data": "2026-12-23"}):
                r = self.cliente.post(url, json=corpo, headers=ORIGEM)
                self.assertEqual(r.status_code, 400, (url, corpo))
                self.assertTrue(r.get_json()["erro"], (url, corpo))
        r = self.cliente.post(MUDAR, json={"rascunho_id": 1, "nova_data": "2026-12-23", "agent_id": "abc"},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.mudar.assert_not_called()
        self.checar.assert_not_called()

    def test_dia_de_origem_passado_e_403(self):
        self._logar()
        rid = self._rascunho_do_dia(date.today() - timedelta(days=1))
        r = self.cliente.post(MUDAR, json={"rascunho_id": rid, "nova_data": date.today().isoformat(), "motivo": "x"},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 403)
        self.assertIn("já passou", r.get_json()["erro"])
        self.mudar.assert_not_called()

    def test_repassa_para_mudar_com_o_usuario_da_sessao(self):
        self._logar()
        self.mudar.return_value = {"ok": True, "tipo": "enviada", "para": "2026-12-23"}
        r = self.cliente.post(MUDAR, json={"rascunho_id": "42", "nova_data": "2026-12-23", "motivo": " chuva ",
                                           "motorista": "outro", "agent_id": "77", "vehicle_id": 8,
                                           "motorista_nome": "Maria", "avisar_embarcadores": True},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "tipo": "enviada", "para": "2026-12-23"})
        self.mudar.assert_called_once_with(42, date(2026, 12, 23), usuario="teste", config=CONFIG, motivo=" chuva ",
                                           motorista="outro", agent_id=77, vehicle_id=8, motorista_nome="Maria",
                                           avisar_embarcadores=True)

    def test_campos_ausentes_viram_vazios_e_caixa_so_com_true(self):
        self._logar()
        self.cliente.post(MUDAR, json={"rascunho_id": 42, "nova_data": "2026-12-23", "avisar_embarcadores": "sim"},
                          headers=ORIGEM)
        self.mudar.assert_called_once_with(42, date(2026, 12, 23), usuario="teste", config=CONFIG, motivo="",
                                           motorista="", agent_id=None, vehicle_id=None, motorista_nome=None,
                                           avisar_embarcadores=False)

    def test_recusa_de_negocio_e_200_com_o_motivo(self):
        self._logar()
        self.mudar.return_value = {"ok": False, "erro": "Informe o motivo da mudança de data."}
        r = self.cliente.post(MUDAR, json={"rascunho_id": 42, "nova_data": "2026-12-23"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": False, "erro": "Informe o motivo da mudança de data."})

    def test_checar_repassa_rascunho_e_data(self):
        self._logar("logistica")
        r = self.cliente.post(CHECAR, json={"rascunho_id": 42, "nova_data": "2026-12-23"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "status": "RASCUNHO"})
        self.checar.assert_called_once_with(42, "2026-12-23")


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Trava de classificacao (26/12) nas rodadas automaticas: pedido de CNPJ sem
classificacao fica fora do criador diario e do incremento, e sai aviso no WhatsApp.

    py -3.11 -m unittest roteirizacao.test_trava_rodadas -v   (da raiz)
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import incrementar_rotas as inc  # noqa: E402
import test_incrementar_rotas as base_inc  # noqa: E402
import test_pausados_criar_rotas as base_criador  # noqa: E402
from regras import trava_classificacao as trava  # noqa: E402

CNPJ = "11222333000181"
MAPA = {"99999999000199": 1}


def _pool(base):
    retido = {**base(1), "customer": {"code": CNPJ, "name": "Mercado Novo"}}
    livre = {**base(2), "customer": {"code": "12345678909", "name": "Pessoa"}}
    return [retido, livre]


def _preparar(teste, modulo):
    tmp = tempfile.TemporaryDirectory()
    teste.addCleanup(tmp.cleanup)
    teste.avisar = mock.Mock()
    patches = [
        mock.patch.object(trava, "DB_PATH", Path(tmp.name) / "trava.db"),
        mock.patch.object(modulo, "carregar_niveis", return_value=MAPA),
        mock.patch.object(modulo, "carregar_horarios", return_value={}),
        mock.patch.object(modulo, "carregar_ajustes_manuais", return_value={}),
        mock.patch.object(modulo, "carregar_tipos_carga_por_sender", return_value={}),
        mock.patch("notificar_whatsapp.avisar_sem_classificacao", teste.avisar),
    ]
    for p in patches:
        p.start()
        teste.addCleanup(p.stop)


class TestCriadorDiario(base_criador._RodarCriador, unittest.TestCase):
    def test_retido_nao_entra_na_rota_e_o_grupo_e_avisado(self):
        preparar_janelas = mock.Mock(side_effect=RuntimeError("para aqui"))
        _preparar(self, base_criador.crd)
        try:
            self._rodar(_pool(base_criador._servico),
                        extras=(mock.patch.object(base_criador.crd, "_preparar_janelas", preparar_janelas),))
        except RuntimeError:
            pass
        self.assertEqual([s["id"] for s in preparar_janelas.call_args[0][0]], [2])
        self.assertEqual([s["id"] for s in self.avisar.call_args[0][0]], [1])


class TestIncremento(base_inc.TestMainComRascunho):
    def setUp(self):
        _preparar(self, inc)

    def test_retido_nao_entra_no_rascunho_e_o_grupo_e_avisado(self):
        self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": []}], pool=_pool(base_inc._servico))
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [2])
        self.assertEqual([s["id"] for s in self.avisar.call_args[0][0]], [1])


for _nome in [n for n in dir(base_inc.TestMainComRascunho) if n.startswith("test_")]:
    if _nome != "test_retido_nao_entra_no_rascunho_e_o_grupo_e_avisado":
        setattr(TestIncremento, _nome, None)

if __name__ == "__main__":
    unittest.main()

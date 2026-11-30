# -*- coding: utf-8 -*-
"""
Rota de leitura de lote e validade pela camera (Conferir Recebimento) e a flag no bootstrap.

    py -3.11 -m unittest test_wms_leitura_etiqueta_tela   (de dentro de painel_agentes/)

O modelo e sempre trocado por mock: nenhuma chamada real a Anthropic.
"""
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
for _p in (_AQUI.parent, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_wms_doca_tela as doca  # noqa: E402
import wms_leitura_etiqueta  # noqa: E402

ORIGEM = doca.ORIGEM
URL = "/api/wms/ler-etiqueta"
LIDO = ({"legivel": True, "lote": "l001", "validade": "2030-01-01", "motivo": ""}, {"entrada": 1, "saida": 1})


def _jpeg():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (80, 40), (180, 180, 180)).save(buf, format="JPEG")
    return buf.getvalue()


class Base(doca.Base):
    def setUp(self):
        super().setUp()
        self.etapas()
        self.entrar("total")
        self.operador()

    def ligar(self):
        self.cfg["wms"]["leitura_etiqueta"] = {"ativo": True}
        self.cfg["anthropic"] = {"api_key": "chave-de-teste"}

    def ler(self, conteudo=None, headers=ORIGEM):
        dados = {} if conteudo is None else {"foto": (io.BytesIO(conteudo), "f.jpg")}
        return self.cliente.post(URL, headers=headers, data=dados, content_type="multipart/form-data")


class Rota(Base):
    def test_sem_login_nao_le(self):
        self.cliente.get("/logout")
        with self.cliente.session_transaction() as s:
            s.clear()
        r = self.ler(_jpeg())
        self.assertIn(r.status_code, (401, 302, 403))

    def test_sem_origem_e_recusado(self):
        self.ligar()
        with mock.patch.object(wms_leitura_etiqueta, "_chamar_modelo", return_value=LIDO) as m:
            r = self.ler(_jpeg(), headers={})
        self.assertEqual(r.status_code, 403)
        m.assert_not_called()

    def test_desligado_por_padrao_nao_chama_o_modelo(self):
        with mock.patch.object(wms_leitura_etiqueta, "_chamar_modelo", return_value=LIDO) as m:
            r = self.ler(_jpeg())
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["ok"])
        m.assert_not_called()

    def test_le_lote_e_validade(self):
        self.ligar()
        with mock.patch.object(wms_leitura_etiqueta, "_chamar_modelo", return_value=LIDO):
            r = self.ler(_jpeg())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "lote": "L001", "validade": "2030-01-01"})

    def test_falha_do_modelo_vira_motivo_e_nao_500(self):
        self.ligar()
        with mock.patch.object(wms_leitura_etiqueta, "_chamar_modelo", side_effect=RuntimeError("fora do ar")):
            r = self.ler(_jpeg())
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["ok"])
        self.assertTrue(r.get_json()["motivo"])

    def test_sem_arquivo(self):
        self.ligar()
        r = self.ler(None)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["ok"])

    def test_foto_grande_demais_nem_chama_o_modelo(self):
        self.ligar()
        grande = b"\xff" * (wms_leitura_etiqueta.MAX_FOTO_BYTES + 10)
        with mock.patch.object(wms_leitura_etiqueta, "_chamar_modelo", return_value=LIDO) as m:
            r = self.ler(grande)
        self.assertFalse(r.get_json()["ok"])
        self.assertIn("grande", r.get_json()["motivo"].lower())
        m.assert_not_called()


class Bootstrap(Base):
    def boot(self):
        r = self.cliente.get("/api/wms/bootstrap")
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def test_flag_desligada_por_padrao(self):
        self.assertFalse(self.boot()["leitura_etiqueta"])

    def test_flag_ligada(self):
        self.ligar()
        self.assertTrue(self.boot()["leitura_etiqueta"])

    def test_ligado_sem_chave_fica_desligado(self):
        self.cfg["wms"]["leitura_etiqueta"] = {"ativo": True}
        self.assertFalse(self.boot()["leitura_etiqueta"])


if __name__ == "__main__":
    unittest.main()

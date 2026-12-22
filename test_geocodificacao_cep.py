# -*- coding: utf-8 -*-
"""Conferencia do geocodificador contra o centro do CEP (caso PS-47397)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import geocodificacao as g

END = "Rua Francisco Vasconcelos 220, Santo Amaro, Sao Paulo - SP, 04710-230, Brasil"
RUA_ERRADA = (-23.6130795, -46.5286335)   # rua homonima na zona leste
CEP_CERTO = (-23.6250943, -46.6998439)    # Santo Amaro


def _resp(lat, lng):
    r = mock.Mock()
    r.raise_for_status.return_value = None
    r.json.return_value = {"status": "OK", "results": [{"geometry": {"location": {"lat": lat, "lng": lng}}}]}
    return r


class GeocodificacaoCep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.object(g, "DB_PATH", Path(self.tmp.name) / "d.db")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def _get(self, rua, cep):
        def fake(url, params=None, timeout=None):
            return _resp(*(cep if str(params["address"]).count(",") == 0 else rua))
        return mock.patch.object(g.requests, "get", side_effect=fake)

    def test_rua_longe_do_cep_usa_o_cep(self):
        with self._get(RUA_ERRADA, CEP_CERTO):
            self.assertEqual(g.geocodificar(END, "k"), CEP_CERTO)
        # fica no cache ja corrigido
        self.assertEqual(g._buscar_cache(g._normalizar_endereco(END)), CEP_CERTO)

    def test_rua_perto_do_cep_mantem_a_rua(self):
        perto = (-23.6260, -46.7010)
        with self._get(perto, CEP_CERTO):
            self.assertEqual(g.geocodificar(END, "k"), perto)

    def test_cep_generico_de_cidade_nao_confere(self):
        with mock.patch.object(g.requests, "get", return_value=_resp(*RUA_ERRADA)) as m:
            self.assertEqual(g.geocodificar("Rua X 1, Cajamar - SP, 07750-000, Brasil", "k"), RUA_ERRADA)
            self.assertEqual(m.call_count, 1)

    def test_cep_nao_resolvido_mantem_a_rua(self):
        vazio = mock.Mock()
        vazio.raise_for_status.return_value = None
        vazio.json.return_value = {"status": "ZERO_RESULTS", "results": []}
        def fake(url, params=None, timeout=None):
            return _resp(*RUA_ERRADA) if "," in str(params["address"]) else vazio
        with mock.patch.object(g.requests, "get", side_effect=fake):
            self.assertEqual(g.geocodificar(END, "k"), RUA_ERRADA)

    def test_erro_do_requests_nao_vaza_a_chave_no_log(self):
        erro = g.requests.HTTPError("403 for url: https://maps.googleapis.com/maps/api/geocode/json?address=x&key=SEGREDO123&region=br")
        with mock.patch.object(g.requests, "get", side_effect=erro):
            with self.assertLogs(g.logger, level="WARNING") as cap:
                g.geocodificar(END, "SEGREDO123")
        self.assertNotIn("SEGREDO123", "\n".join(cap.output))


if __name__ == "__main__":
    unittest.main()

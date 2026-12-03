"""wms_leitura_etiqueta: lote e validade lidos da foto da embalagem (modelo de visao mockado)."""
import io
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import wms_leitura_etiqueta as L  # noqa: E402

HOJE = date(2026, 11, 28)


def _jpeg(lado=300) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (lado, lado // 2), (200, 200, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def _cfg(**extra):
    return {"ativo": True, "modelo": "claude-haiku-5-5", "api_key": "x", **extra}


def _modelo(resposta, tokens=None):
    chamadas = []

    def chamar(cfg, imagem, media_type):
        chamadas.append((cfg["modelo"], media_type, imagem))
        if isinstance(resposta, Exception):
            raise resposta
        return resposta, tokens or {"entrada": 900, "saida": 40}
    chamar.chamadas = chamadas
    return chamar


class TestConfig(unittest.TestCase):
    def test_desligado_por_padrao(self):
        self.assertFalse(L.config_leitura({})["ativo"])
        self.assertFalse(L.config_leitura(None)["ativo"])
        self.assertFalse(L.config_leitura({"wms": {"leitura_etiqueta": {}}})["ativo"])

    def test_liga_e_le_modelo_e_chave(self):
        c = L.config_leitura({"wms": {"leitura_etiqueta": {"ativo": True, "modelo": "m1"}},
                              "anthropic": {"api_key": "k"}})
        self.assertTrue(c["ativo"])
        self.assertEqual((c["modelo"], c["api_key"]), ("m1", "k"))

    def test_ligado_sem_chave_conta_como_desligado(self):
        c = L.config_leitura({"wms": {"leitura_etiqueta": {"ativo": True}}})
        self.assertFalse(c["ativo"])

    def test_modelo_padrao(self):
        c = L.config_leitura({"wms": {"leitura_etiqueta": {"ativo": True}}, "anthropic": {"api_key": "k"}})
        self.assertEqual(c["modelo"], L.MODELO_PADRAO)


class TestLer(unittest.TestCase):
    def test_le_lote_e_validade(self):
        chamar = _modelo({"legivel": True, "lote": "l001-a", "validade": "2027-11-28", "motivo": ""})
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE, chamar=chamar)
        self.assertTrue(r["ok"])
        self.assertEqual((r["lote"], r["validade"]), ("L001-A", "2027-11-28"))
        self.assertEqual(chamar.chamadas[0][1], "image/jpeg")

    def test_so_lote(self):
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE,
                           chamar=_modelo({"legivel": True, "lote": "001", "validade": None, "motivo": ""}))
        self.assertTrue(r["ok"])
        self.assertEqual((r["lote"], r["validade"]), ("001", None))

    def test_so_validade(self):
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE,
                           chamar=_modelo({"legivel": True, "lote": None, "validade": "2027-01-31", "motivo": ""}))
        self.assertTrue(r["ok"])
        self.assertEqual((r["lote"], r["validade"]), (None, "2027-01-31"))

    def test_nao_legivel_nao_chuta(self):
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE,
                           chamar=_modelo({"legivel": False, "lote": "001", "validade": "2027-01-31",
                                           "motivo": "foto tremida"}))
        self.assertFalse(r["ok"])
        self.assertNotIn("lote", r)
        self.assertIn("tremida", r["motivo"])

    def test_nada_encontrado(self):
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE,
                           chamar=_modelo({"legivel": True, "lote": None, "validade": None, "motivo": ""}))
        self.assertFalse(r["ok"])
        self.assertTrue(r["motivo"])

    def test_validade_invalida_e_descartada_mas_lote_fica(self):
        for ruim in ("2027-13-40", "28/11/2027", "abc", "2027-02-30"):
            r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE,
                               chamar=_modelo({"legivel": True, "lote": "001", "validade": ruim, "motivo": ""}))
            self.assertTrue(r["ok"], ruim)
            self.assertEqual((r["lote"], r["validade"]), ("001", None), ruim)

    def test_validade_fora_da_janela_e_descartada(self):
        # fabricacao lida como validade (passado distante) e ano impossivel
        for ruim in ("2019-12-31", "2060-01-01"):
            r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE,
                               chamar=_modelo({"legivel": True, "lote": "001", "validade": ruim, "motivo": ""}))
            self.assertIsNone(r["validade"], ruim)

    def test_validade_vencida_recente_continua_valida(self):
        # a conferencia precisa ver (e o operador decide) uma carga ja vencida
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE,
                           chamar=_modelo({"legivel": True, "lote": "001", "validade": "2026-10-01", "motivo": ""}))
        self.assertEqual(r["validade"], "2026-10-01")

    def test_lote_com_lixo_e_limpo_ou_descartado(self):
        def lote(txt):
            return L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE, chamar=_modelo(
                {"legivel": True, "lote": txt, "validade": "2027-01-31", "motivo": ""}))["lote"]
        self.assertEqual(lote("  lote 123/B  "), "LOTE 123/B")
        self.assertIsNone(lote("<script>alert(1)</script>"))
        self.assertIsNone(lote("x" * 60))
        self.assertIsNone(lote("   "))

    def test_falha_do_modelo_nao_levanta(self):
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE, chamar=_modelo(RuntimeError("rede")))
        self.assertFalse(r["ok"])
        self.assertIn("digite", r["motivo"].lower())

    def test_recusa_do_modelo(self):
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE, chamar=_modelo(None))
        self.assertFalse(r["ok"])

    def test_resposta_torta_do_modelo(self):
        r = L.ler_etiqueta(_cfg(), _jpeg(), hoje=HOJE, chamar=_modelo({"lixo": 1}))
        self.assertFalse(r["ok"])

    def test_imagem_invalida_nem_chama_o_modelo(self):
        chamar = _modelo({"legivel": True, "lote": "1", "validade": None, "motivo": ""})
        r = L.ler_etiqueta(_cfg(), b"isto nao e imagem", hoje=HOJE, chamar=chamar)
        self.assertFalse(r["ok"])
        self.assertEqual(chamar.chamadas, [])

    def test_foto_vazia(self):
        r = L.ler_etiqueta(_cfg(), b"", hoje=HOJE, chamar=_modelo({}))
        self.assertFalse(r["ok"])

    def test_foto_grande_e_reduzida_antes_do_modelo(self):
        from PIL import Image
        chamar = _modelo({"legivel": True, "lote": "1", "validade": None, "motivo": ""})
        L.ler_etiqueta(_cfg(), _jpeg(4000), hoje=HOJE, chamar=chamar)
        enviada = Image.open(io.BytesIO(chamar.chamadas[0][2]))
        self.assertEqual(max(enviada.size), L.LADO_MAX)

    def test_desligado_nao_chama_o_modelo(self):
        chamar = _modelo({})
        r = L.ler_etiqueta({"ativo": False}, _jpeg(), hoje=HOJE, chamar=chamar)
        self.assertFalse(r["ok"])
        self.assertEqual(chamar.chamadas, [])


if __name__ == "__main__":
    unittest.main()

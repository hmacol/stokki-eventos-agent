"""py -3.11 -m unittest nucleo.test_interprete_whatsapp

Cliente Anthropic falso: nenhum teste fala com a rede.
"""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from nucleo import interprete_whatsapp as iw

PARADAS = [
    {"id": 7, "ordem": 1, "codigo": "PS-100", "destinatario_nome": "Mercado Azul", "endereco": "Rua A, 10",
     "telefone": "11988887777"},
    {"id": 9, "ordem": 2, "codigo": "PS-101", "destinatario_nome": "Emporio Sol", "endereco": "Rua B, 20"},
]
ESPERAS = [{"id": 3, "codigos": ["PS-100"], "destinatario_nome": "Mercado Azul", "motivo": "fechado",
            "pergunta": None, "telefone": "11977776666"}]


class ClienteFalso:
    def __init__(self, resposta=None, erro=None, stop_reason="end_turn"):
        self.texto = resposta if isinstance(resposta, str) else json.dumps(resposta)
        self.erro, self.stop_reason, self.chamada = erro, stop_reason, None
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.chamada = kwargs
        if self.erro:
            raise self.erro
        return SimpleNamespace(stop_reason=self.stop_reason, content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=self.texto)])


def _motorista(**mudancas):
    return dict({"ajuda": True, "parada_id": 9, "motivo": "fechado", "pergunta": "O local está fechado?"}, **mudancas)


def _embarcador(**mudancas):
    return dict({"espera_id": 3, "tipo": "DECISAO", "decisao": "RETORNAR"}, **mudancas)


class TestMotorista(unittest.TestCase):
    def _ficha(self, resposta, config=None):
        return iw.interpretar_motorista(["ta fechado"], PARADAS, config or {}, cliente=ClienteFalso(resposta))

    def test_ficha_do_motorista_valida_passa(self):
        self.assertEqual(self._ficha(_motorista()), _motorista())

    def test_parada_fora_da_rota_vira_none(self):
        for invalida in (999, "9", True, None, [9]):
            self.assertIsNone(self._ficha(_motorista(parada_id=invalida))["parada_id"], invalida)

    def test_motivo_desconhecido_vira_outro(self):
        for invalido in ("greve", None, ["fechado"]):
            self.assertEqual(self._ficha(_motorista(motivo=invalido))["motivo"], "outro", invalido)
        self.assertEqual(self._ficha(_motorista(motivo="duvida"))["motivo"], "duvida")

    def test_pergunta_cortada_em_200(self):
        self.assertEqual(self._ficha(_motorista(pergunta="a" * 500))["pergunta"], "a" * 200)

    def test_chamada_ao_modelo(self):
        cliente = ClienteFalso(_motorista())
        iw.interpretar_motorista(["oi", "ta fechado"], PARADAS, {}, cliente=cliente)
        c = cliente.chamada
        self.assertEqual(c["model"], "claude-haiku-5-5")
        self.assertEqual(c["timeout"], 20.0)
        formato = c["output_config"]["format"]
        self.assertEqual(formato["type"], "json_schema")
        self.assertIn("duvida", formato["schema"]["properties"]["motivo"]["enum"])
        enviado = c["system"] + json.dumps(c["messages"], ensure_ascii=False)
        self.assertIn("ta fechado", enviado)
        self.assertIn("Mercado Azul", enviado)
        self.assertNotIn("11988887777", enviado)

    def test_modelo_do_config(self):
        cliente = ClienteFalso(_motorista())
        iw.interpretar_motorista(["x"], PARADAS, {"assistente_whatsapp": {"modelo": "outro-modelo"}}, cliente=cliente)
        self.assertEqual(cliente.chamada["model"], "outro-modelo")


class TestEmbarcador(unittest.TestCase):
    def _ficha(self, resposta):
        return iw.interpretar_embarcador(["pode voltar"], ESPERAS, {}, cliente=ClienteFalso(resposta))

    def test_ficha_do_embarcador_valida_passa(self):
        self.assertEqual(self._ficha(_embarcador()), _embarcador())

    def test_espera_fora_da_lista_vira_none(self):
        for invalida in (999, "3", True, None):
            self.assertIsNone(self._ficha(_embarcador(espera_id=invalida))["espera_id"], invalida)

    def test_decisao_invalida_vira_texto(self):
        for invalida in ("OUTRA", None, "talvez"):
            ficha = self._ficha(_embarcador(decisao=invalida))
            self.assertEqual((ficha["tipo"], ficha["decisao"]), ("TEXTO", None), invalida)

    def test_decisao_so_acompanha_tipo_decisao(self):
        self.assertIsNone(self._ficha(_embarcador(tipo="TEXTO"))["decisao"])

    def test_tipo_desconhecido_nao_e_resposta(self):
        self.assertEqual(self._ficha(_embarcador(tipo="x"))["tipo"], "NAO_E_RESPOSTA")

    def test_telefone_da_espera_nao_vai_ao_modelo(self):
        cliente = ClienteFalso(_embarcador())
        iw.interpretar_embarcador(["pode voltar"], ESPERAS, {}, cliente=cliente)
        enviado = cliente.chamada["system"] + json.dumps(cliente.chamada["messages"], ensure_ascii=False)
        self.assertIn("PS-100", enviado)
        self.assertNotIn("11977776666", enviado)


class TestErros(unittest.TestCase):
    def _falha(self, cliente, config=None):
        with self.assertRaises(iw.ErroInterprete):
            iw.interpretar_motorista(["x"], PARADAS, config or {}, cliente=cliente)
        with self.assertRaises(iw.ErroInterprete):
            iw.interpretar_embarcador(["x"], ESPERAS, config or {}, cliente=cliente)

    def test_erro_do_sdk_vira_erro_interprete(self):
        self._falha(ClienteFalso(erro=TimeoutError("demorou")))

    def test_json_quebrado_vira_erro_interprete(self):
        self._falha(ClienteFalso("{nao e json"))
        self._falha(ClienteFalso([1, 2]))

    def test_resposta_incompleta_ou_recusada_vira_erro_interprete(self):
        for motivo in ("refusal", "max_tokens"):
            self._falha(ClienteFalso(_motorista(), stop_reason=motivo))

    def test_sem_chave_vira_erro_interprete(self):
        self._falha(None, {})

    def test_cliente_real_quando_nao_injetado(self):
        falso = ClienteFalso(_motorista())
        with mock.patch.object(iw, "_cliente_anthropic", return_value=falso) as fabrica:
            iw.interpretar_motorista(["x"], PARADAS, {"a": 1})
        fabrica.assert_called_once_with({"a": 1})
        self.assertEqual(falso.chamada["timeout"], 20.0)


if __name__ == "__main__":
    unittest.main()

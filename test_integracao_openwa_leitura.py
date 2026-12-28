# -*- coding: utf-8 -*-
"""Testes da leitura de mensagens no OpenWA (integracao_openwa). Nada vai pra rede.

Rodar:  py -3.11 -m unittest test_integracao_openwa_leitura
"""
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import requests

import integracao_openwa

CFG = {"base_url": "http://gateway.teste/api/", "api_key": "chave", "sessao": "s1"}
GRUPO = "123@g.us"
DESDE = datetime(2026, 12, 25, 10, 0)
T0 = int(DESDE.timestamp())


def _resposta(dados):
    resp = MagicMock()
    resp.json.return_value = dados
    return resp


def _msg(segundos, direction="incoming"):
    return {"id": f"m{segundos}", "direction": direction, "timestamp": T0 + segundos}


def _pagina(mensagens):
    return _resposta({"messages": mensagens, "total": 999})


def _pagina_cheia(inicio):
    """100 mensagens novas, da mais nova pra mais antiga, terminando em `inicio`."""
    return _pagina([_msg(s) for s in range(inicio + 99, inicio - 1, -1)])


@patch("integracao_openwa.requests.get")
class ListarMensagensTest(unittest.TestCase):
    def _offsets(self, get):
        return [c.kwargs["params"]["offset"] for c in get.call_args_list]

    def test_monta_a_consulta(self, get):
        get.return_value = _pagina([])
        self.assertEqual(integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE), [])
        args, kwargs = get.call_args
        self.assertEqual(args[0], "http://gateway.teste/api/sessions/s1/messages")
        self.assertEqual(kwargs["params"], {"chatId": GRUPO, "limit": 100, "offset": 0})
        self.assertEqual(kwargs["headers"], {"X-API-Key": "chave"})

    def test_filtra_recebidas_e_data_e_devolve_da_mais_antiga(self, get):
        get.return_value = _pagina(
            [_msg(30, "outgoing"), _msg(20), {"id": "sem-hora", "direction": "incoming"},
             _msg(0), _msg(-60)])
        msgs = integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE)
        self.assertEqual(msgs, [_msg(0), _msg(20)])

    def test_incluir_enviadas_devolve_as_que_sairam_da_conta(self, get):
        get.return_value = _pagina([_msg(30, "outgoing"), _msg(20), _msg(-60, "outgoing")])
        msgs = integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE, incluir_enviadas=True)
        self.assertEqual(msgs, [_msg(20), _msg(30, "outgoing")])

    def test_pagina_ate_passar_da_data(self, get):
        get.side_effect = [_pagina_cheia(100),
                           _pagina([_msg(50)] + [_msg(-s) for s in range(1, 100)])]
        msgs = integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE)
        self.assertEqual(self._offsets(get), [0, 100])
        self.assertEqual(len(msgs), 101)
        self.assertEqual(msgs[0], _msg(50))
        self.assertEqual(msgs[-1], _msg(199))

    def test_para_em_max_paginas_e_a_leitura_que_nao_chegou_ao_corte_falhou(self, get):
        get.side_effect = [_pagina_cheia(200), _pagina_cheia(100), _pagina_cheia(0)]
        with self.assertLogs("integracao_openwa", "WARNING") as logs:
            self.assertIsNone(integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE, max_paginas=2))
        self.assertEqual(self._offsets(get), [0, 100])
        self.assertNotIn(GRUPO, "\n".join(logs.output))

    def test_tres_paginas_cheias_sem_chegar_ao_corte_sao_falha(self, get):
        get.side_effect = [_pagina_cheia(200), _pagina_cheia(100), _pagina_cheia(0)]
        with self.assertLogs("integracao_openwa", "WARNING"):
            self.assertIsNone(integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE))
        self.assertEqual(self._offsets(get), [0, 100, 200])

    def test_terceira_pagina_que_chega_ao_corte_e_leitura_completa(self, get):
        get.side_effect = [_pagina_cheia(200), _pagina_cheia(100),
                           _pagina([_msg(s) for s in range(99, 0, -1)] + [_msg(-1)])]
        self.assertEqual(len(integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE)), 299)

    def test_aceita_envelope_messages_ou_lista(self, get):
        for dados in ([_msg(5)], {"messages": [_msg(5)], "total": 1}):
            get.return_value = _resposta(dados)
            self.assertEqual(integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE), [_msg(5)])
        get.return_value = _resposta({"erro": "x"})
        self.assertIsNone(integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE))

    def test_falha_de_rede_devolve_none(self, get):
        for efeitos in ([requests.ConnectionError("fora")],
                        [_pagina_cheia(0), requests.Timeout("demorou")]):
            get.side_effect = efeitos
            with self.assertLogs("integracao_openwa", "WARNING"):
                self.assertIsNone(integracao_openwa.listar_mensagens(CFG, GRUPO, DESDE))

    def test_sem_config_devolve_none(self, get):
        self.assertIsNone(integracao_openwa.listar_mensagens({}, GRUPO, DESDE))
        self.assertIsNone(integracao_openwa.listar_mensagens(CFG, "", DESDE))
        get.assert_not_called()


@patch("integracao_openwa.requests.get")
class ListarMensagensDaSessaoTest(unittest.TestCase):
    def test_consulta_sem_filtro_de_chat(self, get):
        get.return_value = _pagina([])
        self.assertEqual(integracao_openwa.listar_mensagens_da_sessao(CFG, DESDE), [])
        args, kwargs = get.call_args
        self.assertEqual(args[0], "http://gateway.teste/api/sessions/s1/messages")
        self.assertEqual(kwargs["params"], {"limit": 100, "offset": 0})

    def test_traz_todos_os_chats_filtra_data_e_direcao(self, get):
        de_a, de_b = dict(_msg(20), chatId="a@g.us"), dict(_msg(10), chatId="b@g.us")
        enviada = dict(_msg(30, "outgoing"), chatId="a@g.us")
        get.return_value = _pagina([enviada, de_a, de_b, dict(_msg(-60), chatId="a@g.us")])
        self.assertEqual(integracao_openwa.listar_mensagens_da_sessao(CFG, DESDE), [de_b, de_a])
        self.assertEqual(integracao_openwa.listar_mensagens_da_sessao(CFG, DESDE, incluir_enviadas=True),
                         [de_b, de_a, enviada])

    def test_cinco_paginas_cheias_sem_chegar_ao_corte_sao_falha(self, get):
        get.side_effect = [_pagina_cheia(400), _pagina_cheia(300), _pagina_cheia(200), _pagina_cheia(100),
                           _pagina_cheia(0)]
        self.assertIsNone(integracao_openwa.listar_mensagens_da_sessao(CFG, DESDE))
        self.assertEqual(get.call_count, 5)

    def test_falha_de_rede_e_sem_config_devolvem_none(self, get):
        get.side_effect = requests.ConnectionError("fora")
        self.assertIsNone(integracao_openwa.listar_mensagens_da_sessao(CFG, DESDE))
        self.assertIsNone(integracao_openwa.listar_mensagens_da_sessao({}, DESDE))


@patch("integracao_openwa.requests.post")
class EnviarTextoTest(unittest.TestCase):
    def test_mencoes_viram_mentions(self, post):
        post.return_value = _resposta({"messageId": "W9"})
        r = integracao_openwa.enviar_texto(CFG, GRUPO, "oi @5511999990000", mencoes=["5511999990000"])
        self.assertEqual(r, (True, "W9"))
        self.assertEqual(post.call_args.kwargs["json"],
                         {"chatId": GRUPO, "text": "oi @5511999990000", "mentions": ["5511999990000@c.us"]})

    def test_sem_mencoes_nao_manda_o_campo(self, post):
        post.return_value = _resposta({"messageId": "W9"})
        for mencoes in (None, []):
            integracao_openwa.enviar_texto(CFG, GRUPO, "oi", mencoes)
            self.assertEqual(post.call_args.kwargs["json"], {"chatId": GRUPO, "text": "oi"})


@patch("integracao_openwa.requests.get")
class TelefoneDoLidTest(unittest.TestCase):
    LID = "111222333444555@lid"

    def test_telefone_do_lid(self, get):
        get.return_value = _resposta({"contactId": self.LID, "phone": "5511999990000"})
        self.assertEqual(integracao_openwa.telefone_do_lid(CFG, self.LID), "5511999990000")
        args, kwargs = get.call_args
        self.assertEqual(args[0],
                         f"http://gateway.teste/api/sessions/s1/contacts/{self.LID}/phone")
        self.assertEqual(kwargs["headers"], {"X-API-Key": "chave"})

    def test_falha_devolve_none(self, get):
        nao_achou = MagicMock()
        nao_achou.raise_for_status.side_effect = requests.HTTPError("404")
        for efeito in (nao_achou, requests.ConnectionError("fora")):
            get.side_effect = [efeito]
            with self.assertLogs("integracao_openwa", "WARNING"):
                self.assertIsNone(integracao_openwa.telefone_do_lid(CFG, self.LID))

    def test_sem_telefone_ou_sem_config_devolve_none(self, get):
        get.return_value = _resposta({"contactId": self.LID, "phone": None})
        self.assertIsNone(integracao_openwa.telefone_do_lid(CFG, self.LID))
        get.reset_mock()
        self.assertIsNone(integracao_openwa.telefone_do_lid({}, self.LID))
        self.assertIsNone(integracao_openwa.telefone_do_lid(CFG, ""))
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
test_chaves_portal.py

Grupo "Portal do cliente" da tela de Liberacoes: cada ponto de leitura decide pela tela
(chaves_sistema) antes do config, a cada chamada (sem reiniciar). Banco temporario.
    cd portal_cliente && py -3.11 -m unittest test_chaves_portal -v
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _RAIZ / "roteirizacao", _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chaves_sistema as cs  # noqa: E402
import alterar_entrega  # noqa: E402
import ciencia_dedicado  # noqa: E402
import consulta_transportadora  # noqa: E402
import cotacao  # noqa: E402
import endereco_entrega  # noqa: E402
import envio_pedidos  # noqa: E402


def _cfg(caminho, valor):
    """Config so com a chave do caminho (ex.: 'a.b.ativo' -> {'a': {'b': {'ativo': valor}}})."""
    partes = caminho.split(".")
    raiz = atual = {}
    for p in partes[:-1]:
        atual = atual.setdefault(p, {})
    atual[partes[-1]] = valor
    return raiz


def _area(config):
    """True se classificar_area_envio chegou a classificar (bloqueio ligado)."""
    nfe = {"destinatario_endereco": "Rua A, 1", "destinatario_municipio": "Curitiba",
           "destinatario_uf": "PR", "destinatario_cep": "01001000"}
    with mock.patch.object(envio_pedidos, "_identificar_area", return_value=[({"id": 0}, "fora_sp")]):
        return envio_pedidos.classificar_area_envio(nfe, config) == "fora_sp"


# caminho -> funcao(config) que devolve o que o ponto de leitura decide
PONTOS = {
    "portal_cliente.alteracao_entrega.ativo": lambda c: alterar_entrega.ativa_para(c, "00000000000191"),
    "portal_cliente.envios.endereco_entrega_ativo": endereco_entrega.entrega_ativa,
    "portal_cliente.envios.bloqueio_area_ativo": _area,
    "portal_cliente.cotacao.considerar_retorno": lambda c: cotacao.regras_de(c)["considerar_retorno"],
    "portal_cliente.cotacao.abrir_chamado_no_aceite": lambda c: cotacao.regras_de(c)["abrir_chamado_no_aceite"],
    "portal_cliente.cotacao.visivel_cliente": lambda c: cotacao.regras_de(c)["visivel_cliente"],
    "ciencia_dedicado.ativo": lambda c: ciencia_dedicado.cfg(c)["ativo"],
    "consulta_transportadora.ativo": lambda c: consulta_transportadora.config_consulta(c)["ativo"],
}


class TestChavesPortal(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # a tela precisa valer: a suite inteira roda com CHAVES_SISTEMA_IGNORAR_TELA=1
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CHAVES_SISTEMA_IGNORAR_TELA", None)
        self.db_original = cs.DB_PATH
        cs.DB_PATH = self.tmp / "chaves.db"
        self.addCleanup(setattr, cs, "DB_PATH", self.db_original)
        cs.limpar_cache()
        self.addCleanup(cs.limpar_cache)
        self.conn = cs.conectar()
        self.addCleanup(self.conn.close)

    def test_tela_liga_mesmo_com_config_desligado(self):
        for caminho, ponto in PONTOS.items():
            with self.subTest(caminho):
                cs.definir(self.conn, caminho, True, "teste")
                self.assertTrue(ponto(_cfg(caminho, False)))

    def test_tela_desliga_mesmo_com_config_ligado(self):
        for caminho, ponto in PONTOS.items():
            with self.subTest(caminho):
                cs.definir(self.conn, caminho, False, "teste")
                self.assertFalse(ponto(_cfg(caminho, True)))

    def test_sem_tela_vale_o_config_como_sempre(self):
        # (ausente, None, True, False, "false") como cada ponto de leitura antigo decidia
        esperado = {
            "portal_cliente.alteracao_entrega.ativo": (False, False, True, False, True),
            "portal_cliente.envios.endereco_entrega_ativo": (False, False, True, False, True),
            "portal_cliente.envios.bloqueio_area_ativo": (True, False, True, False, True),
            "portal_cliente.cotacao.considerar_retorno": (True, True, True, False, True),
            "portal_cliente.cotacao.abrir_chamado_no_aceite": (True, True, True, False, True),
            "portal_cliente.cotacao.visivel_cliente": (False, False, True, False, True),
            "ciencia_dedicado.ativo": (False, False, True, False, False),
            "consulta_transportadora.ativo": (False, False, True, False, True),
        }
        for caminho, ponto in PONTOS.items():
            valores = ({}, _cfg(caminho, None), _cfg(caminho, True), _cfg(caminho, False), _cfg(caminho, "false"))
            obtido = tuple(bool(ponto(v)) for v in valores)
            self.assertEqual(obtido, esperado[caminho], caminho)

    def test_estado_mostra_o_mesmo_que_a_cotacao_decide(self):
        # ausente, None, "", True, False: o que a tela mostra e o que cotacao.regras_de decide
        for campo in ("considerar_retorno", "abrir_chamado_no_aceite", "visivel_cliente"):
            caminho = "portal_cliente.cotacao." + campo
            for valor in (cs._FALTA, None, "", True, False):
                config = {} if valor is cs._FALTA else _cfg(caminho, valor)
                with self.subTest(campo=campo, valor=valor):
                    item = {i["caminho"]: i for i in cs.estado(self.conn, config)}[caminho]
                    self.assertIs(item["ligado"], cotacao.regras_de(config)[campo])
                    self.assertIs(cs.ligado(config, caminho), item["ligado"])

    def test_cotacao_decide_a_cada_chamada(self):
        c = "portal_cliente.cotacao.visivel_cliente"
        config = _cfg(c, False)
        self.assertFalse(cotacao.regras_de(config)["visivel_cliente"])
        cs.definir(self.conn, c, True, "teste")
        self.assertTrue(cotacao.regras_de(config)["visivel_cliente"])   # mesmo config, sem reiniciar


if __name__ == "__main__":
    unittest.main()

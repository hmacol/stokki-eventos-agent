# -*- coding: utf-8 -*-
"""
test_chaves_painel.py

Tela de Liberacoes, pontos de leitura que moram em painel_agentes (faltas no recebimento, pagamentos
pontuais, compras, remessa Itau): decidem pela tela (chaves_sistema) antes do config, a cada chamada.
    cd painel_agentes && py -3.11 -m unittest test_chaves_painel -v
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
for _p in (_AQUI.parent, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chaves_sistema as cs  # noqa: E402
import compras  # noqa: E402
import expedicao_carregamento  # noqa: E402
import pagamentos_pontuais  # noqa: E402
from test_pagamentos_pontuais import painel_agentes  # noqa: E402  (importa o painel sem arquivo de segredos)
import wms_faltas_recebimento  # noqa: E402
import wms_leitura_etiqueta  # noqa: E402


def _cfg(caminho, valor):
    """Config so com a chave do caminho (ex.: 'a.b.ativo' -> {'a': {'b': {'ativo': valor}}})."""
    partes = caminho.split(".")
    raiz = atual = {}
    for p in partes[:-1]:
        atual = atual.setdefault(p, {})
    atual[partes[-1]] = valor
    return raiz


def _cfg_secao_sem_chave(caminho):
    return _cfg(caminho.rsplit(".", 1)[0] + ".outro", 1)


def _itau(config):
    """True se o painel considera a remessa Itau ligada (_config_itau != None)."""
    with mock.patch.object(painel_agentes, "_carregar_config", return_value=config):
        return painel_agentes._config_itau() is not None


def _leitura_etiqueta(config):
    """config_leitura com a chave do modelo presente: so a chave de liga/desliga decide."""
    return wms_leitura_etiqueta.config_leitura({**config, "anthropic": {"api_key": "k"}})["ativo"]


# caminho -> funcao(config) que devolve o que o ponto de leitura decide
PONTOS = {
    "notificacao_faltas_recebimento.ativo": wms_faltas_recebimento.rotina_ativa,
    "pagamentos_pontuais.ativo": lambda c: pagamentos_pontuais.config_pagamentos(c)["ativo"],
    "compras.ativo": lambda c: compras.config_compras(c)["ativo"],
    "compras.aprovacao_ativa": lambda c: compras.config_compras(c)["aprovacao_ativa"],
    "itau_remessa.ativo": _itau,
    "wms.leitura_etiqueta.ativo": _leitura_etiqueta,
    "expedicao.carregamento_bipado.ativo": lambda c: expedicao_carregamento.config_bipagem(c)["ativo"],
}


class TestChavesPainel(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # a tela precisa valer: a suite inteira pode rodar com CHAVES_SISTEMA_IGNORAR_TELA=1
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
        # (secao ausente, chave ausente, None, True, False, "false") como cada ponto de leitura antigo decidia
        esperado = {
            "notificacao_faltas_recebimento.ativo": (True, True, False, True, False, True),
            "pagamentos_pontuais.ativo": (False, False, False, True, False, True),
            "compras.ativo": (False, False, False, True, False, True),
            "compras.aprovacao_ativa": (False, False, False, True, False, True),
            "itau_remessa.ativo": (False, False, False, True, False, True),
            "wms.leitura_etiqueta.ativo": (False, False, False, True, False, True),
            "expedicao.carregamento_bipado.ativo": (False, False, False, True, False, True),
        }
        for caminho, ponto in PONTOS.items():
            valores = ({}, _cfg_secao_sem_chave(caminho), _cfg(caminho, None), _cfg(caminho, True),
                       _cfg(caminho, False), _cfg(caminho, "false"))
            obtido = tuple(bool(ponto(v)) for v in valores)
            self.assertEqual(obtido, esperado[caminho], caminho)

    def test_itau_ligado_pela_tela_sem_secao_no_config_cai_em_config_incompleta(self):
        cs.definir(self.conn, "itau_remessa.ativo", True, "teste")
        with mock.patch.object(painel_agentes, "_carregar_config", return_value={}):
            cfg = painel_agentes._config_itau()
        self.assertEqual(cfg, {})                                     # ligado, mas sem dados da conta
        self.assertIsNone(painel_agentes._conta_itau_ou_motivo(cfg)[0])

    def test_leitura_de_etiqueta_ligada_pela_tela_sem_chave_do_modelo_continua_desligada(self):
        cs.definir(self.conn, "wms.leitura_etiqueta.ativo", True, "teste")
        self.assertFalse(wms_leitura_etiqueta.config_leitura({})["ativo"])
        self.assertTrue(wms_leitura_etiqueta.config_leitura({"anthropic": {"api_key": "k"}})["ativo"])

    def test_compras_decide_a_cada_chamada(self):
        config = _cfg("compras.ativo", False)
        self.assertFalse(compras.config_compras(config)["ativo"])
        cs.definir(self.conn, "compras.ativo", True, "teste")
        self.assertTrue(compras.config_compras(config)["ativo"])      # mesmo config, sem reiniciar

    def test_compras_mantem_grupo_id(self):
        config = {"compras": {"ativo": False, "grupo_id": " 123@g.us "}}
        self.assertEqual(compras.config_compras(config)["grupo_id"], "123@g.us")
        self.assertEqual(pagamentos_pontuais.config_pagamentos(
            {"pagamentos_pontuais": {"grupo_id": "9@g.us"}})["grupo_id"], "9@g.us")


if __name__ == "__main__":
    unittest.main()

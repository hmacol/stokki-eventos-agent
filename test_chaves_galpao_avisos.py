# -*- coding: utf-8 -*-
"""
test_chaves_galpao_avisos.py

Tela de Liberacoes, grupos "Galpao, Stokki e impressao", "Financeiro e escritorio" (parte da raiz) e
"Avisos internos" (e as chaves que entraram em 17/12: WhatsApp de clientes, cadastro de produto na
Stokki, trava de motorista sem carro e confirmacao de presenca): cada ponto de leitura decide pela tela (chaves_sistema) antes do config, a cada
chamada (sem reiniciar). Banco temporario. Os pontos de painel_agentes ficam em
painel_agentes/test_chaves_painel.py.
    py -3.11 -m unittest test_chaves_galpao_avisos -v
"""
import copy
import datetime
import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent
for _p in (_RAIZ, _RAIZ / "roteirizacao", _RAIZ / "portal_cliente"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chaves_sistema as cs  # noqa: E402
import alertar_falha_job  # noqa: E402
import documentacao_rota  # noqa: E402
import chamados  # noqa: E402
import notificar_dedicados_financeiro  # noqa: E402
import notificar_execucao_agente  # noqa: E402
import notificar_whatsapp  # noqa: E402
import vigia_fila_impressao  # noqa: E402
from retiradas import regras_retirada  # noqa: E402
from stokki import anexar_etiqueta_portal, devolucao_estoque, informar_nf_portal  # noqa: E402
import cadastrar_produtos_stokki  # noqa: E402
from regras import disponibilidade_motoristas, veiculos  # noqa: E402


def _cfg(caminho, valor):
    """Config so com a chave do caminho (ex.: 'a.b.ativo' -> {'a': {'b': {'ativo': valor}}})."""
    partes = caminho.split(".")
    raiz = atual = {}
    for p in partes[:-1]:
        atual = atual.setdefault(p, {})
    atual[partes[-1]] = valor
    return raiz


def _cfg_secao_sem_chave(caminho):
    """Secao do caminho presente, mas sem a chave (so outro campo)."""
    return _cfg(caminho.rsplit(".", 1)[0] + ".outro", 1)


class _Parou(Exception):
    """Sentinela: o ponto de leitura deixou a rotina seguir (nao parou na chave desligada)."""


def _nf_portal(config):
    """True se informar_nfs_do_portal passou da chave (nao devolveu 'desligada')."""
    with tempfile.TemporaryDirectory() as pasta:
        r = informar_nf_portal.informar_nfs_do_portal(config, db_path=Path(pasta) / "t.db", ler_aguardando=lambda c: set())
    return not r["motivo"].startswith("desligada")


def _etiqueta_portal(config):
    """True se anexar_etiquetas_do_portal passou da chave (nao devolveu 'desligada')."""
    with tempfile.TemporaryDirectory() as pasta,             mock.patch.object(anexar_etiqueta_portal, "candidatos", return_value=[]):
        r = anexar_etiqueta_portal.anexar_etiquetas_do_portal(config, db_path=Path(pasta) / "t.db")
    return not r["motivo"].startswith("desligada")


def _retiradas(config):
    base = dict(config)
    secao = dict(base.get("retiradas") or {})
    secao.update(agent_id=1, customer_id=2)
    base["retiradas"] = secao
    return regras_retirada.config_retiradas(base)["ativo"]


def _vigia(config):
    with mock.patch.object(vigia_fila_impressao, "_config", return_value=config), \
            mock.patch.object(vigia_fila_impressao, "sqlite3", mock.Mock(connect=mock.Mock(side_effect=_Parou))):
        try:
            vigia_fila_impressao.main(modo_teste=True)
        except _Parou:
            return True
    return False


def _documentacao(config):
    with mock.patch.object(documentacao_rota, "_cfg", return_value=config.get("documentacao_rota") or {}):
        return documentacao_rota._ativo()


def _financeiro(config):
    with mock.patch.object(notificar_dedicados_financeiro.pedidos_dedicados, "listar_quinzena", side_effect=_Parou):
        try:
            notificar_dedicados_financeiro.executar(config, datetime.date(2026, 11, 16), False, conn=object())
        except _Parou:
            return True
    return False


def _alertas(config):
    with mock.patch.object(alertar_falha_job, "_config", return_value=config), \
            mock.patch.object(alertar_falha_job, "_arquivo_estado", side_effect=_Parou):
        try:
            alertar_falha_job.main(["x.service"])
        except _Parou:
            return True
    return False


def _execucao(config):
    with mock.patch.object(notificar_execucao_agente, "montar_assunto", return_value="a"), \
            mock.patch.object(notificar_execucao_agente, "montar_html", return_value="b"), \
            mock.patch.object(notificar_execucao_agente, "enviar_email", return_value=True) as envio:
        notificar_execucao_agente.notificar_execucao({}, 1.0, False, config)
    return envio.called


def _wa(config):
    return bool(notificar_whatsapp._cfg(config).get("ativo"))


def _wa_chamados(config):
    """chamados_ligado com a chave geral e o grupo ja resolvidos: so avisar_chamados decide."""
    base = copy.deepcopy(config)
    wa = dict(base.get("whatsapp_notificacoes") or {})
    wa.update(ativo=True, grupo_atendimento_id="a")
    base["whatsapp_notificacoes"] = wa
    return notificar_whatsapp.chamados_ligado(base)


def _wa_clientes(config):
    """clientes_ligado com a chave geral e o gateway ja resolvidos: so clientes.ativo decide."""
    base = copy.deepcopy(config)
    wa = dict(base.get("whatsapp_notificacoes") or {})
    wa.update(ativo=True, base_url="http://x", api_key="k", sessao="s")
    base["whatsapp_notificacoes"] = wa
    return notificar_whatsapp.clientes_ligado(base)


def _confirmacao_presenca(config):
    hoje = datetime.date(2026, 12, 17)
    return disponibilidade_motoristas.confirmacao_exigida(hoje + datetime.timedelta(days=1), config, hoje)


# caminho -> funcao(config) que devolve o que o ponto de leitura decide
PONTOS = {
    "estacao_impressao.informar_nf_portal.ativo": _nf_portal,
    "estacao_impressao.anexar_etiqueta_portal.ativo": _etiqueta_portal,
    "stokki.devolucao_cancelamento.ativo": devolucao_estoque.ligado,
    "retiradas.ativo": _retiradas,
    "vigia_impressao.ativo": _vigia,
    "documentacao_rota.ativo": _documentacao,
    "financeiro.ativo": _financeiro,
    "whatsapp_notificacoes.ativo": _wa,
    "whatsapp_notificacoes.avisar_chamados": _wa_chamados,
    "alertas_jobs.ativo": _alertas,
    "notificacao_execucao.ativo": _execucao,
    "whatsapp_notificacoes.clientes.ativo": _wa_clientes,
    "cadastro_produtos.stokki_ativo": cadastrar_produtos_stokki.ativo,
    "planejamento.trava_sem_carro": veiculos.trava_sem_carro_ligada,
    "disponibilidade_confirmacao.exigir": _confirmacao_presenca,
}


class Base(unittest.TestCase):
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
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)


class TestChavesGalpaoAvisos(Base):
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
            "estacao_impressao.informar_nf_portal.ativo": (False, False, False, True, False, True),
            "estacao_impressao.anexar_etiqueta_portal.ativo": (False, False, False, True, False, True),
            "stokki.devolucao_cancelamento.ativo": (False, False, False, True, False, False),
            "retiradas.ativo": (True, True, False, True, False, True),
            "vigia_impressao.ativo": (True, True, False, True, False, True),
            "documentacao_rota.ativo": (True, True, False, True, False, True),
            "financeiro.ativo": (True, True, False, True, False, True),
            "whatsapp_notificacoes.ativo": (False, False, False, True, False, True),
            "whatsapp_notificacoes.avisar_chamados": (True, True, False, True, False, True),
            "alertas_jobs.ativo": (True, True, False, True, False, True),
            "notificacao_execucao.ativo": (True, True, False, True, False, True),
            "whatsapp_notificacoes.clientes.ativo": (False, False, False, True, False, True),
            "cadastro_produtos.stokki_ativo": (False, False, False, True, False, False),
            "planejamento.trava_sem_carro": (False, False, False, True, False, True),
            "disponibilidade_confirmacao.exigir": (False, False, False, True, False, True),
        }
        for caminho, ponto in PONTOS.items():
            valores = ({}, _cfg_secao_sem_chave(caminho), _cfg(caminho, None), _cfg(caminho, True),
                       _cfg(caminho, False), _cfg(caminho, "false"))
            obtido = tuple(bool(ponto(v)) for v in valores)
            self.assertEqual(obtido, esperado[caminho], caminho)

    def test_catalogo_bate_com_a_leitura_dos_pontos(self):
        for caminho in PONTOS:
            self.assertIn(caminho, cs.CATALOGO)
        self.assertEqual(cs.CATALOGO["stokki.devolucao_cancelamento.ativo"]["leitura"], "estrito")
        self.assertEqual(cs.CATALOGO["cadastro_produtos.stokki_ativo"]["leitura"], "estrito")


class TestWhatsappGeral(Base):
    def test_cfg_devolve_copia_com_ativo_decidido(self):
        config = {"whatsapp_notificacoes": {"ativo": False, "avisar_chamados": True, "grupo_id": "g",
                                            "clientes": {"ativo": True}}}
        original = copy.deepcopy(config)
        cs.definir(self.conn, "whatsapp_notificacoes.ativo", True, "teste")
        cfg = notificar_whatsapp._cfg(config)
        self.assertIs(cfg["ativo"], True)
        self.assertIs(config["whatsapp_notificacoes"]["ativo"], False)
        self.assertEqual(cfg["grupo_id"], "g")                        # os outros campos seguem
        self.assertEqual(notificar_whatsapp._cfg_clientes(config), {"ativo": True})
        self.assertEqual(config, original)                            # nunca mexe no dicionario do chamador

    def test_cfg_sem_secao_continua_nao_configurado(self):
        self.assertFalse(notificar_whatsapp.integracao_openwa.configurado(notificar_whatsapp._cfg({})))
        self.assertFalse(notificar_whatsapp.integracao_openwa.configurado(notificar_whatsapp._cfg(None)))

    def test_chave_geral_manda_em_despachar_clientes_e_chamados(self):
        wa = {"ativo": False, "base_url": "http://x", "api_key": "k", "sessao": "s", "grupo_id": "g",
              "grupo_atendimento_id": "a", "clientes": {"ativo": True}}
        config = {"whatsapp_notificacoes": wa}
        self.assertEqual(notificar_whatsapp._despachar(config, "o", "t", "x", "a", False, None, None, None, None), "desligado")
        self.assertFalse(notificar_whatsapp.chamados_ligado(config))
        self.assertFalse(notificar_whatsapp.clientes_ligado(config))
        self.assertFalse(notificar_whatsapp.gateway_clientes_ok(config))
        cs.definir(self.conn, "whatsapp_notificacoes.ativo", True, "teste")
        self.assertTrue(notificar_whatsapp.chamados_ligado(config))
        self.assertTrue(notificar_whatsapp.clientes_ligado(config))
        self.assertTrue(notificar_whatsapp.gateway_clientes_ok(config))
        self.assertEqual(notificar_whatsapp._despachar(config, "o", "t", "x", "a", True, None, None, None, None), "modo_teste")
        cs.definir(self.conn, "whatsapp_notificacoes.avisar_chamados", False, "teste")
        self.assertFalse(notificar_whatsapp.chamados_ligado(config))

    def test_clientes_ativo_sem_tela_vale_o_config(self):
        wa = {"ativo": True, "base_url": "http://x", "api_key": "k", "sessao": "s", "clientes": {"ativo": False}}
        self.assertFalse(notificar_whatsapp.clientes_ligado({"whatsapp_notificacoes": wa}))

    def test_chamados_do_portal_decide_pela_tela_nas_duas_chaves(self):
        wa = {"ativo": False, "avisar_chamados": True, "grupo_atendimento_id": "a"}
        config = {"whatsapp_notificacoes": wa}
        with mock.patch.object(chamados, "em_segundo_plano") as fundo:
            chamados.whatsapp_para_atendimento({"id": 1}, config)
            self.assertFalse(fundo.called)                            # config desligado
            cs.definir(self.conn, "whatsapp_notificacoes.ativo", True, "teste")
            chamados.whatsapp_para_atendimento({"id": 1}, config)
            self.assertEqual(fundo.call_count, 1)                     # tela ligou
            cs.definir(self.conn, "whatsapp_notificacoes.avisar_chamados", False, "teste")
            chamados.whatsapp_para_atendimento({"id": 1}, config)
            self.assertEqual(fundo.call_count, 1)                     # tela desligou so os chamados
            cs.seguir_config(self.conn, "whatsapp_notificacoes.avisar_chamados", "teste")
            chamados.whatsapp_para_atendimento({"id": 1}, {"whatsapp_notificacoes": {"ativo": True}})
            self.assertEqual(fundo.call_count, 1)                     # sem grupo_atendimento_id nao avisa


class TestDecideACadaChamada(Base):
    def test_ponto_novo_decide_sem_reiniciar(self):
        config = _cfg("vigia_impressao.ativo", False)
        self.assertFalse(_vigia(config))
        cs.definir(self.conn, "vigia_impressao.ativo", True, "teste")
        self.assertTrue(_vigia(config))                               # mesmo config, sem reiniciar


if __name__ == "__main__":
    unittest.main()

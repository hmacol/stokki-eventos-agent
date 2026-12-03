# -*- coding: utf-8 -*-
"""
test_chaves_motoristas.py

Grupo "Motoristas" da tela de Liberacoes: cada ponto de leitura decide pela tela
(chaves_sistema) antes do config, a cada chamada (sem reiniciar). Banco temporario.
    py -3.11 -m unittest nucleo.test_chaves_motoristas -v
(painel_agentes: ver painel_agentes/test_chave_atualizacao.py)
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

import chaves_sistema as cs  # noqa: E402
from nucleo import api_motorista, auth_motorista as auth, banco, cadastro_motorista_link  # noqa: E402
from nucleo import carregamento, grupos_motoristas, ofertas_rota_enviada, operacao, ponte_vuupt, validacao_fotos  # noqa: E402

CPF, PIN = "12345678901", "123456"


def _cfg(caminho, valor):
    """Config so com a chave do caminho (ex.: 'a.b.ativo' -> {'a': {'b': {'ativo': valor}}})."""
    partes = caminho.split(".")
    raiz = atual = {}
    for p in partes[:-1]:
        atual = atual.setdefault(p, {})
    atual[partes[-1]] = valor
    return raiz


class BaseChave(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db_original = cs.DB_PATH
        # a tela precisa valer: a suite inteira roda com CHAVES_SISTEMA_IGNORAR_TELA=1
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CHAVES_SISTEMA_IGNORAR_TELA", None)
        cs.DB_PATH = self.tmp / "chaves.db"
        self.addCleanup(setattr, cs, "DB_PATH", self.db_original)
        cs.limpar_cache()
        self.addCleanup(cs.limpar_cache)
        self.conn = cs.conectar()
        self.addCleanup(self.conn.close)


# caminho -> funcao(config) que devolve o que o ponto de leitura decide
PONTOS = {
    "api_motorista.rota_sem_aceite.ativo": lambda c: ofertas_rota_enviada.config_ofertas(c)["ativo"],
    "api_motorista.rota_sem_aceite.todos": lambda c: ofertas_rota_enviada.config_ofertas(c)["todos"],
    "api_motorista.ponte_vuupt.ativo": lambda c: ponte_vuupt.config_ponte(c)["ativo"],
    "api_motorista.ponte_vuupt.todos": lambda c: ponte_vuupt.config_ponte(c)["todos"],
    "api_motorista.validacao_fotos.ativo": lambda c: validacao_fotos.config_validacao(c)["ativo"],
    "api_motorista.checklist_carregamento.ativo": lambda c: carregamento.config_carregamento(c)["ativo"],
    "api_motorista.chegada_carregamento.trava": lambda c: operacao.trava_chegada_ligada(c),
    "cadastro_motorista_link.ativo": lambda c: cadastro_motorista_link.link_ativo(c),
}


class TestPontosDeConfig(BaseChave):
    pass


def _gerar(caminho, ponto):
    def liga(self):
        cs.definir(self.conn, caminho, True, "teste")
        self.assertTrue(ponto(_cfg(caminho, False)))
        self.assertTrue(ponto({}))

    def desliga(self):
        cs.definir(self.conn, caminho, False, "teste")
        self.assertFalse(ponto(_cfg(caminho, True)))

    def sem_tela_vale_o_config(self):
        self.assertTrue(ponto(_cfg(caminho, True)))
        self.assertFalse(ponto(_cfg(caminho, False)))
        self.assertFalse(ponto({}))
        self.assertFalse(ponto(_cfg(caminho, None)))

    return liga, desliga, sem_tela_vale_o_config


for _caminho, _ponto in PONTOS.items():
    _nome = _caminho.replace(".", "_")
    _liga, _desliga, _sem = _gerar(_caminho, _ponto)
    setattr(TestPontosDeConfig, f"test_{_nome}_tela_liga_mesmo_com_config_desligado", _liga)
    setattr(TestPontosDeConfig, f"test_{_nome}_tela_desliga_mesmo_com_config_ligado", _desliga)
    setattr(TestPontosDeConfig, f"test_{_nome}_sem_tela_vale_o_config", _sem)


class TestRenomearGrupos(BaseChave):
    """modo_renomear: so a chave renomear_grupos decide aqui (canal de WhatsApp ligado e envio real no resto)."""
    R = "atualizacao_motoristas.renomear_grupos"
    WA = {"base_url": "http://x/api", "api_key": "k", "sessao": "s", "ativo": True}

    def _cfg(self, valor, tem_chave=True):
        atu = {"forcar_destino_whatsapp": ""}
        if tem_chave:
            atu["renomear_grupos"] = valor
        return {"whatsapp_notificacoes": dict(self.WA), "atualizacao_motoristas": atu}

    def test_renomear_grupos_tela_liga_mesmo_com_config_desligado(self):
        self.assertEqual(grupos_motoristas.modo_renomear(self._cfg(False)), "desligado")
        cs.definir(self.conn, self.R, True, "teste")
        self.assertEqual(grupos_motoristas.modo_renomear(self._cfg(False)), "real")

    def test_renomear_grupos_tela_desliga_mesmo_com_config_ligado(self):
        self.assertEqual(grupos_motoristas.modo_renomear(self._cfg(True)), "real")
        cs.definir(self.conn, self.R, False, "teste")
        self.assertEqual(grupos_motoristas.modo_renomear(self._cfg(True)), "desligado")

    def test_renomear_grupos_sem_tela_equivale_a_expressao_antiga(self):
        # tabela: valor no config -> o que a expressao antiga (_parse_bool) decidia
        for valor, tem, esperado in ((None, False, "desligado"), (None, True, "desligado"), (True, True, "real"),
                                     (False, True, "desligado"), ("false", True, "desligado"), ("sim", True, "real")):
            self.assertEqual(grupos_motoristas.modo_renomear(self._cfg(valor, tem)), esperado, (valor, tem))
        # secao ausente e config vazio
        for cfg in ({}, {"whatsapp_notificacoes": dict(self.WA)}, None):
            self.assertEqual(grupos_motoristas.modo_renomear(cfg), "desligado")


class TestApiMotorista(BaseChave):
    """Chaves lidas dentro do app Flask ja no ar: a tela vale na proxima chamada, sem reiniciar."""

    def setUp(self):
        super().setUp()
        self._patch_db = mock.patch.object(banco, "DB_PATH", self.tmp / "t.db")
        self._patch_db.start()
        self.addCleanup(self._patch_db.stop)

    def _app(self, config=None):
        cfg = {"api_motorista": {"secret_key": "x", "pasta_comprovantes": str(self.tmp / "f"), "gcs_ativo": False}}
        for caminho, valor in (config or {}).items():
            atual = cfg
            partes = caminho.split(".")
            for p in partes[:-1]:
                atual = atual.setdefault(p, {})
            atual[partes[-1]] = valor
        return api_motorista.criar_app(cfg).test_client()

    def _off(self, resp):
        return resp.status_code == 503

    def test_cadastro_link_tela_liga_mesmo_com_config_desligado(self):
        cli = self._app({"cadastro_motorista_link.ativo": False})
        self.assertTrue(self._off(cli.get("/cadastro")))
        cs.definir(self.conn, "cadastro_motorista_link.ativo", True, "teste")
        self.assertFalse(self._off(cli.get("/cadastro")))

    def test_cadastro_link_tela_desliga_mesmo_com_config_ligado(self):
        cli = self._app({"cadastro_motorista_link.ativo": True})
        self.assertFalse(self._off(cli.get("/cadastro")))
        cs.definir(self.conn, "cadastro_motorista_link.ativo", False, "teste")
        self.assertTrue(self._off(cli.get("/cadastro")))

    def test_atualizacao_tela_liga_mesmo_com_config_desligado(self):
        cli = self._app({"atualizacao_motoristas.ativo": "false"})
        self.assertTrue(self._off(cli.get("/atualizar/abc")))
        cs.definir(self.conn, "atualizacao_motoristas.ativo", True, "teste")
        self.assertFalse(self._off(cli.get("/atualizar/abc")))

    def test_atualizacao_tela_desliga_mesmo_com_config_ligado(self):
        cli = self._app({"atualizacao_motoristas.ativo": "sim"})
        self.assertFalse(self._off(cli.get("/atualizar/abc")))
        cs.definir(self.conn, "atualizacao_motoristas.ativo", False, "teste")
        self.assertTrue(self._off(cli.get("/atualizar/abc")))

    def test_atualizacao_texto_false_continua_desligado_sem_tela(self):
        cli = self._app({"atualizacao_motoristas.ativo": "false"})
        self.assertTrue(self._off(cli.get("/atualizar/abc")))

    def test_pix_tela_liga_mesmo_com_config_desligado(self):
        cli = self._app({"pix_motoristas.ativo": False})
        self.assertTrue(self._off(cli.get("/pix")))
        cs.definir(self.conn, "pix_motoristas.ativo", True, "teste")
        self.assertFalse(self._off(cli.get("/pix")))

    def test_pix_tela_desliga_mesmo_com_config_ligado(self):
        cli = self._app({"pix_motoristas.ativo": True})
        self.assertFalse(self._off(cli.get("/pix")))
        cs.definir(self.conn, "pix_motoristas.ativo", False, "teste")
        self.assertTrue(self._off(cli.get("/pix")))

    def _checklist(self, cli):
        conn = banco.conectar()
        conn.execute("CREATE TABLE motivos_ocorrencia (id INTEGER PRIMARY KEY, vuupt_failed_reason_id INTEGER, motivo_texto TEXT, categoria TEXT)")
        conn.execute("""CREATE TABLE checklist_modelo (id INTEGER PRIMARY KEY, fluxo TEXT, chave TEXT, rotulo TEXT, tipo_campo TEXT,
                        obrigatorio INTEGER, opcoes TEXT, aviso TEXT, ordem INTEGER, ativo INTEGER DEFAULT 1)""")
        auth.criar_ou_atualizar_motorista(conn, CPF, "Motorista Teste", PIN, agent_id=4242, tipo_veiculo="VAN_HR")
        conn.commit()
        conn.close()
        tokens = cli.post("/api/login", json={"cpf": CPF, "pin": PIN}).get_json()
        return {"Authorization": f"Bearer {tokens['acesso']}"}

    def test_validacao_fotos_e_checklist_publicados_ao_app_seguem_a_tela(self):
        cli = self._app()
        h = self._checklist(cli)

        def lido():
            r = cli.get("/api/checklist", headers=h).get_json()
            return r["validacao_fotos"]["ativo"], r["carregamento"]["ativo"]

        self.assertEqual(lido(), (False, False))
        cs.definir(self.conn, "api_motorista.validacao_fotos.ativo", True, "teste")
        cs.definir(self.conn, "api_motorista.checklist_carregamento.ativo", True, "teste")
        self.assertEqual(lido(), (True, True))

    def test_validacao_fotos_tela_desliga_mesmo_com_config_ligado(self):
        cli = self._app({"api_motorista.validacao_fotos.ativo": True,
                         "api_motorista.checklist_carregamento.ativo": True})
        h = self._checklist(cli)
        self.assertEqual(cli.get("/api/checklist", headers=h).get_json()["validacao_fotos"]["ativo"], True)
        cs.definir(self.conn, "api_motorista.validacao_fotos.ativo", False, "teste")
        cs.definir(self.conn, "api_motorista.checklist_carregamento.ativo", False, "teste")
        r = cli.get("/api/checklist", headers=h).get_json()
        self.assertEqual((r["validacao_fotos"]["ativo"], r["carregamento"]["ativo"]), (False, False))


if __name__ == "__main__":
    unittest.main()

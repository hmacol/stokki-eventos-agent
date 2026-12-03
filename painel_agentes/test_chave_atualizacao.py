# -*- coding: utf-8 -*-
"""
test_chave_atualizacao.py

Chave atualizacao_motoristas.ativo no painel: a tela de Liberacoes vale por cima do config,
a cada chamada. Banco temporario das chaves.

    cd painel_agentes && py -3.11 -m unittest test_chave_atualizacao -v
"""
import builtins
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_CONFIG_FALSO = "painel_agentes:\n  usuario: u\n  senha: s\n  secret_key: chave-de-teste\n"
_open_real = builtins.open


def _open_sem_config(arq, *a, **kw):
    # O worktree nao tem config.yaml (segredo): o painel so precisa dele pra subir.
    if Path(str(arq)).name == "config.yaml" and not Path(str(arq)).exists():
        return io.StringIO(_CONFIG_FALSO)
    return _open_real(arq, *a, **kw)


_spec = importlib.util.spec_from_file_location("painel_agentes_app", _AQUI / "painel_agentes.py")
painel_agentes = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = painel_agentes
with mock.patch.object(builtins, "open", _open_sem_config):
    _spec.loader.exec_module(painel_agentes)

import chaves_sistema as cs  # noqa: E402

CAMINHO = "atualizacao_motoristas.ativo"


class TestChaveAtualizacao(unittest.TestCase):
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

    def test_tela_liga_mesmo_com_config_desligado(self):
        cs.definir(self.conn, CAMINHO, True, "teste")
        self.assertTrue(painel_agentes._pagina_atualizacao_ligada({"atualizacao_motoristas": {"ativo": False}}))

    def test_tela_desliga_mesmo_com_config_ligado(self):
        cs.definir(self.conn, CAMINHO, False, "teste")
        self.assertFalse(painel_agentes._pagina_atualizacao_ligada({"atualizacao_motoristas": {"ativo": True}}))

    def test_sem_tela_vale_o_config_como_texto(self):
        ligada = painel_agentes._pagina_atualizacao_ligada
        self.assertTrue(ligada({"atualizacao_motoristas": {"ativo": True}}))
        self.assertTrue(ligada({"atualizacao_motoristas": {"ativo": "sim"}}))
        self.assertFalse(ligada({"atualizacao_motoristas": {"ativo": "false"}}))
        self.assertFalse(ligada({"atualizacao_motoristas": {"ativo": None}}))
        self.assertFalse(ligada({}))
        self.assertFalse(ligada(None))


if __name__ == "__main__":
    unittest.main()

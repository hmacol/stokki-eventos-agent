# -*- coding: utf-8 -*-
"""
test_torre_tratar.py

Testes da Fila de acao da Torre (Hugo, 16/09):
  - duplicar um pedido pela Torre marca a excecao como tratada (o item
    sai da fila na hora, sem precisar clicar "Tratar" depois);
  - a lista de respostas prontas do botao "Tratar" vem do backend e
    termina em "Outro" (campo livre).

Nenhum teste toca na VUUPT nem no dados.db real: o banco vai pra uma
pasta temporaria e o cliente da VUUPT e um dublê.
Rodar (da raiz):
    py -3.11 -m unittest painel_agentes.test_torre_tratar -v
"""
import contextlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import torre_controle  # noqa: E402


class _VuuptFalso:
    def __init__(self, token):
        self.token = token

    def buscar_servico_por_code(self, codigo):
        return {"id": 555, "code": codigo, "title": "Cliente Exemplo"}


def _fingerprint_falso():
    modulo = types.ModuleType("fingerprint_duplicacao_insucesso")
    modulo.marcados = []
    modulo.ja_duplicado = lambda sid: False
    modulo.buscar_novo_code = lambda sid: None
    modulo.marcar_duplicado = lambda sid, novo: modulo.marcados.append((sid, novo))
    return modulo


class TestDuplicarMarcaTratado(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._patches = [
            mock.patch.object(torre_controle, "_RAIZ", Path(self._tmp.name)),
            mock.patch.object(torre_controle, "VuuptClient", _VuuptFalso),
            mock.patch.object(torre_controle, "_carregar_config", lambda: {"vuupt_api": {"token": "x"}}),
            mock.patch.object(torre_controle, "tratativas"),
        ]
        for p in self._patches:
            p.start()
        self._fingerprint = _fingerprint_falso()
        sys.modules["fingerprint_duplicacao_insucesso"] = self._fingerprint

    def tearDown(self):
        for p in self._patches:
            p.stop()
        sys.modules.pop("fingerprint_duplicacao_insucesso", None)
        self._tmp.cleanup()

    def _expedir(self, novo):
        modulo = types.SimpleNamespace(duplicar_servico_por_insucesso=lambda vuupt, servico: novo)
        return mock.patch.object(torre_controle, "_expedir_pedidos_raiz", lambda: modulo)

    def test_duplicacao_ok_marca_excecao_como_tratada(self):
        with self._expedir({"id": 999, "code": "#PS-1-R2"}):
            resultado = torre_controle.duplicar_pedido_manual(
                555, "#PS-1", motorista="Joao", rota="Planejamento - 16/09/2026 - #1")

        self.assertTrue(resultado["ok"])
        self.assertEqual(resultado["novo_code"], "#PS-1-R2")
        tratadas = torre_controle._buscar_tratadas(["insucesso:#PS-1"])
        self.assertIn("insucesso:#PS-1", tratadas)
        registro = tratadas["insucesso:#PS-1"]
        self.assertEqual(registro["tipo"], "Insucesso")
        self.assertIn("#PS-1-R2", registro["motivo"])
        self.assertIn("Cliente Exemplo", registro["descricao"])

    def test_duplicacao_ok_nao_registra_evento_tratada_duplicado(self):
        # REENVIO_MANUAL ja conta a historia no log de tratativas; nao
        # precisa de um EXCECAO_TRATADA em cima com o mesmo texto.
        with self._expedir({"id": 999, "code": "#PS-1-R2"}):
            torre_controle.duplicar_pedido_manual(555, "#PS-1")
        tipos = [c.args[2] for c in torre_controle.tratativas.registrar_evento.call_args_list]
        self.assertEqual(tipos, ["REENVIO_MANUAL"])

    def test_falha_na_vuupt_nao_marca_tratada(self):
        with self._expedir(None):
            resultado = torre_controle.duplicar_pedido_manual(555, "#PS-1")
        self.assertFalse(resultado["ok"])
        self.assertEqual(torre_controle._buscar_tratadas(["insucesso:#PS-1"]), {})

    def test_ja_duplicado_antes_nao_marca_tratada(self):
        self._fingerprint.ja_duplicado = lambda sid: True
        self._fingerprint.buscar_novo_code = lambda sid: "#PS-1-R2"
        with self._expedir({"id": 999, "code": "#PS-1-R3"}):
            resultado = torre_controle.duplicar_pedido_manual(555, "#PS-1")
        self.assertFalse(resultado["ok"])
        self.assertEqual(torre_controle._buscar_tratadas(["insucesso:#PS-1"]), {})


    # no_nucleo=True (fonte stokki, 01/12): a reentrega nasce so no nucleo; a Vuupt nao e chamada.

    @contextlib.contextmanager
    def _nucleo(self, retorno=None, erro=None):
        with mock.patch("nucleo.banco.conectar"), \
                mock.patch("nucleo.pedidos.criar_reentrega_sem_servico", side_effect=erro, return_value=retorno) as criar:
            yield criar

    def test_cria_no_nucleo_sem_tocar_na_vuupt_e_registra(self):
        with self._expedir(None), self._nucleo("PS-1-R1") as criar:   # _expedir(None): a Vuupt falharia
            resultado = torre_controle.duplicar_pedido_manual(
                555, "#PS-1", origem="PEDIDOS", servico_original={"id": 555, "code": "#PS-1"},
                texto="hugo: Reenvio → {novo}", marcar_tratado=False, no_nucleo=True)
        self.assertEqual(resultado, {"ok": True, "novo_code": "#PS-1-R1"})
        self.assertEqual(criar.call_args.args[1], 555)
        self.assertEqual(self._fingerprint.marcados, [(555, "#PS-1-R1")])
        self.assertEqual(torre_controle.tratativas.registrar_evento.call_args.kwargs["texto"], "hugo: Reenvio → #PS-1-R1")

    def test_ja_no_pool_recusa_sem_criar_pela_vuupt(self):
        with self._expedir({"id": 999, "code": "#PS-1-R9"}), self._nucleo(erro=ValueError("PS-1-R1 ja esta no pool")):
            resultado = torre_controle.duplicar_pedido_manual(
                555, "#PS-1", servico_original={"id": 555}, marcar_tratado=False, no_nucleo=True)
        self.assertFalse(resultado["ok"])
        self.assertTrue(resultado["no_pool"])
        self.assertIn("PS-1-R1", resultado["erro"])
        self.assertEqual(self._fingerprint.marcados, [])

    def test_original_sem_payload_cai_no_caminho_da_vuupt(self):
        with self._expedir({"id": 999, "code": "#PS-1-R2"}), self._nucleo(None):
            resultado = torre_controle.duplicar_pedido_manual(
                555, "#PS-1", servico_original={"id": 555}, marcar_tratado=False, no_nucleo=True)
        self.assertEqual(resultado, {"ok": True, "novo_code": "#PS-1-R2"})

    def test_sem_no_nucleo_nao_mexe_no_nucleo(self):
        with self._expedir({"id": 999, "code": "#PS-1-R2"}), self._nucleo("PS-1-R1") as criar:
            torre_controle.duplicar_pedido_manual(555, "#PS-1", servico_original={"id": 555}, marcar_tratado=False)
        criar.assert_not_called()


class TestTratarEmLote(unittest.TestCase):
    """Tratar por lote (Hugo, 30/09): a Fila de acao deixa selecionar
    varios itens e marcar todos com o mesmo motivo de uma vez."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._patches = [
            mock.patch.object(torre_controle, "_RAIZ", Path(self._tmp.name)),
            mock.patch.object(torre_controle, "tratativas"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def test_marca_todos_com_o_mesmo_motivo(self):
        itens = [
            {"id": "insucesso:#PS-1", "tipo": "Insucesso", "descricao": "#PS-1 / A",
             "motorista": "Joao", "rota": "Rota 1"},
            {"id": "insucesso:#PS-2", "tipo": "Insucesso", "descricao": "#PS-2 / B",
             "motorista": "Maria", "rota": "Rota 2"},
            {"id": "semrota:2026-09-30:3", "tipo": "Sem rota", "descricao": "3 sem rota"},
        ]
        qtd = torre_controle.marcar_excecoes_tratadas(itens, "2026-09-30", "Reagendado / lote")

        self.assertEqual(qtd, 3)
        tratadas = torre_controle._buscar_tratadas([i["id"] for i in itens])
        self.assertEqual(set(tratadas), {i["id"] for i in itens})
        for registro in tratadas.values():
            self.assertEqual(registro["motivo"], "Reagendado / lote")

    def test_registra_tratativa_por_pedido_com_motorista_e_rota(self):
        itens = [
            {"id": "insucesso:#PS-1", "tipo": "Insucesso", "descricao": "#PS-1",
             "motorista": "Joao", "rota": "Rota 1"},
            {"id": "semrota:2026-09-30:3", "tipo": "Sem rota", "descricao": "3 sem rota"},
        ]
        torre_controle.marcar_excecoes_tratadas(itens, "2026-09-30", "Cliente ausente")

        chamadas = torre_controle.tratativas.registrar_evento.call_args_list
        self.assertEqual(len(chamadas), 1)   # "Sem rota" nao tem pedido por tras
        self.assertEqual(chamadas[0].args[:3], ("#PS-1", "TORRE", "EXCECAO_TRATADA"))
        self.assertEqual(chamadas[0].kwargs["motorista_nome"], "Joao")
        self.assertEqual(chamadas[0].kwargs["rota_nome"], "Rota 1")
        self.assertEqual(chamadas[0].kwargs["texto"], "Cliente ausente")

    def test_item_sem_id_e_ignorado(self):
        itens = [{"id": "", "tipo": "x"}, {"tipo": "y"},
                 {"id": "insucesso:#PS-9", "tipo": "Insucesso", "descricao": "#PS-9"}]
        qtd = torre_controle.marcar_excecoes_tratadas(itens, "2026-09-30", "Outro")
        self.assertEqual(qtd, 1)
        self.assertEqual(set(torre_controle._buscar_tratadas(["insucesso:#PS-9"])), {"insucesso:#PS-9"})


class TestRespostasTratativa(unittest.TestCase):

    def test_lista_vem_do_backend_e_termina_em_outro(self):
        respostas = torre_controle.RESPOSTAS_TRATATIVA
        self.assertGreaterEqual(len(respostas), 5)
        self.assertEqual(respostas[-1], "Outro")
        self.assertEqual(len(respostas), len(set(respostas)))


class TestVersaoTela(unittest.TestCase):
    """Aba da torre aberta antes de um deploy ficava com o JS antigo pra
    sempre (17/09: backend novo gravando 'Duplicado -> ...' e a aba velha
    ainda no prompt() de texto livre). A tela compara a versao que veio
    no payload com a primeira que viu e se recarrega quando muda."""

    def test_versao_muda_quando_um_arquivo_da_tela_muda(self):
        import os
        with tempfile.TemporaryDirectory() as pasta:
            a, b = Path(pasta) / "a.html", Path(pasta) / "b.py"
            a.write_text("x"); b.write_text("y")
            os.utime(a, (1000, 1000)); os.utime(b, (2000, 2000))
            antes = torre_controle._calcular_versao_tela([a, b])
            self.assertEqual(antes, torre_controle._calcular_versao_tela([a, b]))
            os.utime(a, (3000, 3000))
            self.assertNotEqual(antes, torre_controle._calcular_versao_tela([a, b]))

    def test_arquivo_ausente_nao_quebra(self):
        with tempfile.TemporaryDirectory() as pasta:
            versao = torre_controle._calcular_versao_tela([Path(pasta) / "nao_existe.html"])
        self.assertIsInstance(versao, str)
        self.assertTrue(versao)

    def test_versao_do_processo_esta_definida(self):
        self.assertIsInstance(torre_controle.VERSAO_TELA, str)
        self.assertTrue(torre_controle.VERSAO_TELA)


if __name__ == "__main__":
    unittest.main()

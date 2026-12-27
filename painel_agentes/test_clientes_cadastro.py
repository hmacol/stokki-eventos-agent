# -*- coding: utf-8 -*-
"""
Tela Cadastros > Clientes (nivel, horario e dias em lote).

    (de dentro de painel_agentes) py -3.11 -m unittest test_clientes_cadastro
"""
import builtins
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import clientes_cadastro as cc  # noqa: E402
import planejamento_rotas  # noqa: E402
import rascunhos_rota  # noqa: E402
from regras import complexidade_entrega as ce  # noqa: E402

CPF = "01234567890"
CNPJ = "49749452000160"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        pasta = Path(self._tmp.name)
        self.banco = pasta / "dados.db"
        self.planilha = str(pasta / "BD_CLIENTES.xlsx")
        self.planilha_linhas([])
        self.sql("CREATE TABLE clientes (cnpj TEXT, nome TEXT)")
        self.sql("CREATE TABLE nucleo_pedidos (destinatario_codigo TEXT, destinatario_nome TEXT, status TEXT, "
                 "fluxo TEXT, excluido_em TEXT)")
        for alvo, nome in ((cc, "DB_PATH"), (ce, "_DB_PATH")):
            p = mock.patch.object(alvo, nome, self.banco)
            p.start()
            self.addCleanup(p.stop)
        self.mocks = {}
        for alvo, nome, valor in (
                (planejamento_rotas, "_service_ids_pendentes_do_cliente", []),
                (planejamento_rotas, "_sem_servico_do_cliente", []),
                (planejamento_rotas, "_rascunhos_ativos_com", {}),
                (planejamento_rotas, "realocar_pedidos_do_cliente", {"realocados": [], "falhas": []}),
                (rascunhos_rota, "atualizar_nivel_horario_parada", True)):
            p = mock.patch.object(alvo, nome, return_value=valor)
            self.mocks[nome] = p.start()
            self.addCleanup(p.stop)

    def sql(self, comando, *args):
        conn = sqlite3.connect(self.banco)
        try:
            linhas = conn.execute(comando, args).fetchall()
            conn.commit()
            return linhas
        finally:
            conn.close()

    def planilha_linhas(self, linhas):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["CNPJ/CPF", "Nível", "Horário início", "Horário fim"])
        for linha in linhas:
            ws.append(linha)
        wb.save(self.planilha)

    def pedido(self, doc, nome="Loja", status="ENTREGUE"):
        self.sql("INSERT INTO nucleo_pedidos VALUES (?,?,?,NULL,NULL)", doc, nome, status)

    def listar(self):
        return {i["chave"]: i for i in cc.listar(self.planilha)}

    def salvar(self, *alteracoes):
        return cc.salvar(list(alteracoes), "hugo", self.planilha)


class TestLista(Base):
    def test_cpf_em_tres_formas_vira_uma_linha(self):
        self.sql("INSERT INTO clientes VALUES (?,?)", "000" + CPF, "MARIA")
        self.pedido("012.345.678-90", status="ABERTO")
        self.pedido("012.345.678-90")
        ce.definir_ajuste_manual(CPF, 3, "08:00", "12:00")
        itens = cc.listar(self.planilha)
        self.assertEqual(1, len(itens))
        self.assertEqual((2, 1, 3, "MARIA"), (itens[0]["pedidos"], itens[0]["abertos"], itens[0]["nivel"],
                                              itens[0]["nome"]))
        self.assertEqual(CPF, itens[0]["documento"])

    def test_formas_de_cpf_inclui_11_digitos(self):
        self.assertIn(CPF, cc.formas("1234567890", set()))

    def test_formas_de_cnpj_completa_14(self):
        self.assertIn("09749452000160", cc.formas("9749452000160", set()))

    def test_precedencia_ajuste_planilha_padrao(self):
        self.planilha_linhas([[CNPJ, 4, "07:00", "09:00"], ["11111111000111", 3, None, None]])
        ce.definir_ajuste_manual(CNPJ, 2, "08:00", "12:00", [0, 1])
        self.sql("INSERT INTO clientes VALUES (?,?)", "11111111000111", "B")
        self.sql("INSERT INTO clientes VALUES (?,?)", "22222222000122", "C")
        self.sql("INSERT INTO clientes VALUES (?,?)", "000" + CPF, "D")
        itens = self.listar()
        a = itens[CNPJ]
        self.assertEqual((2, "08:00", "12:00", [0, 1], False),
                         (a["nivel"], a["horario_inicio"], a["horario_fim"], a["dias"], a["sem_classificacao"]))
        self.assertEqual((3, False), (itens["11111111000111"]["nivel"], itens["11111111000111"]["sem_classificacao"]))
        c = itens["22222222000122"]
        self.assertEqual((2, "00:00", "23:59", list(range(7)), True),
                         (c["nivel"], c["horario_inicio"], c["horario_fim"], c["dias"], c["sem_classificacao"]))
        self.assertEqual(1, itens["1234567890"]["nivel"])
        self.assertFalse(itens["1234567890"]["sem_classificacao"])   # CPF e nivel 1 direto (26/12)

    def test_ordem_por_pedidos_e_nome_de_reserva(self):
        self.sql("INSERT INTO clientes VALUES (?,?)", CNPJ, "SEM PEDIDO")
        self.pedido("11111111000111", nome="COM PEDIDO")
        itens = cc.listar(self.planilha)
        self.assertEqual(["COM PEDIDO", "SEM PEDIDO"], [i["nome"] for i in itens])


class TestSalvar(Base):
    def setUp(self):
        super().setUp()
        self.sql("INSERT INTO clientes VALUES (?,?)", CNPJ, "VERO")

    def ajuste(self, doc=CNPJ):
        return ce.carregar_ajustes_manuais()[doc]

    def test_so_o_campo_alterado_muda(self):
        ce.definir_ajuste_manual(CNPJ, 1, "08:00", "12:00", [0, 1])
        r = self.salvar({"chave": CNPJ, "nivel": 3})
        self.assertEqual([CNPJ], r["salvos"])
        a = self.ajuste()
        self.assertEqual((3, "08:00", "12:00", "0,1"),
                         (a["nivel_dificuldade"], a["horario_atendimento_inicio"],
                          a["horario_atendimento_fim"], a["dias_semana"]))

    def test_sem_ajuste_preserva_horario_da_planilha(self):
        self.planilha_linhas([[CNPJ, 4, "07:00", "09:00"]])
        self.salvar({"chave": CNPJ, "nivel": 1})
        a = self.ajuste()
        self.assertEqual(("07:00", "09:00"), (a["horario_atendimento_inicio"], a["horario_atendimento_fim"]))

    def test_grava_em_todas_as_formas(self):
        self.pedido("012.345.678-90")
        ce.definir_ajuste_manual("1234567890", 1, "00:00", "23:59")
        self.salvar({"chave": "1234567890", "nivel": 3})
        ajustes = ce.carregar_ajustes_manuais()
        self.assertEqual(3, ajustes[CPF]["nivel_dificuldade"])
        self.assertEqual(3, ajustes["1234567890"]["nivel_dificuldade"])
        self.assertEqual(3, ce.nivel_efetivo("012.345.678-90", {}, ajustes))

    def test_linha_invalida_nao_impede_as_outras(self):
        for doc in ("11111111000111", "22222222000122", "33333333000133"):
            self.sql("INSERT INTO clientes VALUES (?,?)", doc, doc)
        r = self.salvar({"chave": "11111111000111", "horario_inicio": "18:00", "horario_fim": "08:00"},
                        {"chave": "22222222000122", "dias": []},
                        {"chave": "33333333000133", "nivel": 5},
                        {"chave": CNPJ, "nivel": 3})
        self.assertEqual([CNPJ], r["salvos"])
        self.assertEqual(["11111111000111", "22222222000122", "33333333000133"], [e["chave"] for e in r["erros"]])
        self.assertEqual([CNPJ], list(ce.carregar_ajustes_manuais()))

    def test_historico_registra_antes_depois_e_usuario(self):
        self.salvar({"chave": CNPJ, "nivel": 3})
        self.salvar({"chave": CNPJ, "nivel": 4})
        linhas = self.sql("SELECT tabela, chave, acao, antes, depois, usuario FROM cadastros_historico ORDER BY id")
        self.assertEqual([("ajustes_complexidade_cliente", CNPJ, "INCLUIU"),
                          ("ajustes_complexidade_cliente", CNPJ, "EDITOU")], [l[:3] for l in linhas])
        self.assertEqual((3, 4, "hugo"), (json.loads(linhas[1][3])["nivel"], json.loads(linhas[1][4])["nivel"],
                                          linhas[1][5]))

    def test_sem_mudanca_real_nao_grava(self):
        r = self.salvar({"chave": CNPJ, "nivel": 2})   # 2 ja e o padrao do CNPJ
        self.assertEqual([CNPJ], r["salvos"])
        self.assertEqual({}, ce.carregar_ajustes_manuais())

    def test_atualiza_parada_de_rascunho_aberto(self):
        self.mocks["_service_ids_pendentes_do_cliente"].return_value = [7]
        self.mocks["_rascunhos_ativos_com"].return_value = {7: {"id": 55}}
        self.salvar({"chave": CNPJ, "nivel": 3})
        self.mocks["atualizar_nivel_horario_parada"].assert_called_once_with(55, 7, 3, "00:00", "23:59")

    def test_realoca_quando_os_dias_vao_com_dia_fechado(self):
        realocar = self.mocks["realocar_pedidos_do_cliente"]
        self.salvar({"chave": CNPJ, "nivel": 3})
        realocar.assert_not_called()
        realocar.return_value = {"realocados": ["PS-1"], "falhas": []}
        r = self.salvar({"chave": CNPJ, "dias": [0, 1, 2, 3, 4]})
        realocar.assert_called_once_with(CNPJ, "hugo")
        self.assertEqual(1, r["realocados"])
        realocar.reset_mock()
        self.salvar({"chave": CNPJ, "dias": [0, 1, 2, 3, 4]})   # repetir depois de uma falha
        realocar.assert_called_once()
        realocar.reset_mock()
        self.salvar({"chave": CNPJ, "dias": list(range(7))})
        realocar.assert_not_called()

    def test_falha_na_realocacao_vira_aviso(self):
        self.mocks["realocar_pedidos_do_cliente"].side_effect = RuntimeError("Vuupt fora")
        r = self.salvar({"chave": CNPJ, "dias": [0]})
        self.assertEqual([CNPJ], r["salvos"])
        self.assertEqual("VERO", r["avisos"][0]["nome"])
        self.assertIn("Vuupt fora", r["avisos"][0]["aviso"])
        self.mocks["realocar_pedidos_do_cliente"].side_effect = None
        self.mocks["realocar_pedidos_do_cliente"].return_value = {
            "realocados": [], "falhas": [{"codigo": "PS-9", "erro": "x"}]}
        ce.definir_ajuste_manual(CNPJ, 2, "00:00", "23:59", [0, 1])
        r = self.salvar({"chave": CNPJ, "dias": [0]})
        self.assertIn("PS-9", r["avisos"][0]["aviso"])


if __name__ == "__main__":
    unittest.main()


def _carregar_app():
    """O app le o config ao ser importado; aqui vai um config falso so em memoria."""
    falso = "painel_agentes:\n  usuario: teste\n  senha: teste\n  secret_key: teste\n"
    abrir = builtins.open

    def abrir_falso(arquivo, *args, **kwargs):
        if Path(str(arquivo)).name == "config.yaml":
            return io.StringIO(falso)
        return abrir(arquivo, *args, **kwargs)

    with mock.patch("builtins.open", abrir_falso):
        spec = importlib.util.spec_from_file_location("painel_agentes_app", _AQUI / "painel_agentes.py")
        modulo = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = modulo
        spec.loader.exec_module(modulo)
    return modulo


class TestRevisao(Base):
    SEM_ZERO, COM_ZERO = "9749452000160", "09749452000160"

    def test_mostra_o_que_o_planejamento_usa_com_a_planilha_sem_o_zero(self):
        self.planilha_linhas([[self.SEM_ZERO, 4, "07:00", "09:00"]])
        self.pedido(self.COM_ZERO)
        item = self.listar()[self.SEM_ZERO]
        self.assertEqual((4, "07:00", False), (item["nivel"], item["horario_inicio"], item["sem_classificacao"]))
        self.salvar({"chave": self.SEM_ZERO, "nivel": 3})
        self.assertEqual(3, ce.nivel_efetivo(self.COM_ZERO, {}, ce.carregar_ajustes_manuais()))

    def test_ajuste_em_outra_forma_nao_aparece_como_vigente(self):
        ce.definir_ajuste_manual("1234567890", 4, "00:00", "23:59", [0])
        self.pedido(CPF)
        item = self.listar()["1234567890"]
        self.assertEqual((1, list(range(7))), (item["nivel"], item["dias"]))
        self.salvar({"chave": "1234567890", "nivel": 4})
        ajustes = ce.carregar_ajustes_manuais()
        self.assertEqual(4, ce.nivel_efetivo(CPF, {}, ajustes))
        self.assertEqual(list(range(7)), ce.dias_efetivos("1234567890", ajustes))

    def test_falha_no_historico_nao_grava_e_repetir_funciona(self):
        self.sql("INSERT INTO clientes VALUES (?,?)", CNPJ, "VERO")
        with mock.patch.object(cc, "_registrar_historico", side_effect=sqlite3.OperationalError("locked")):
            r = self.salvar({"chave": CNPJ, "dias": [0]})
        self.assertEqual(1, len(r["erros"]))
        self.assertEqual({}, ce.carregar_ajustes_manuais())
        self.salvar({"chave": CNPJ, "dias": [0]})
        self.mocks["realocar_pedidos_do_cliente"].assert_called_once()

    def test_procura_pedidos_por_todas_as_formas_vistas(self):
        self.pedido("000" + CPF, status="ABERTO")
        self.salvar({"chave": "1234567890", "dias": [0]})
        buscadas = {c.args[0] for c in self.mocks["_service_ids_pendentes_do_cliente"].call_args_list}
        self.assertIn("000" + CPF, buscadas)
        self.assertEqual(["000" + CPF],
                         [c.args[0] for c in self.mocks["realocar_pedidos_do_cliente"].call_args_list])

    def test_correcao_feita_durante_o_lote_nao_e_desfeita(self):
        outro = "11111111000111"
        for doc in (CNPJ, outro):
            self.sql("INSERT INTO clientes VALUES (?,?)", doc, doc)
        ce.definir_ajuste_manual(outro, 2, "08:00", "12:00", [0, 1])
        self.mocks["realocar_pedidos_do_cliente"].side_effect = lambda *a: (
            ce.definir_ajuste_manual(outro, 2, "13:00", "17:00", [4]), {"realocados": []})[1]
        self.salvar({"chave": CNPJ, "dias": [0]}, {"chave": outro, "nivel": 3})
        a = ce.carregar_ajustes_manuais()[outro]
        self.assertEqual((3, "13:00", "4"), (a["nivel_dificuldade"], a["horario_atendimento_inicio"], a["dias_semana"]))

    def test_devolve_os_valores_gravados_e_avisa_o_que_ficou_na_rota(self):
        self.sql("INSERT INTO clientes VALUES (?,?)", CNPJ, "VERO")
        self.mocks["realocar_pedidos_do_cliente"].return_value = {
            "realocados": [], "falhas": [], "sem_data": ["PS-2"], "rota_iniciada": ["PS-3"]}
        r = self.salvar({"chave": CNPJ, "dias": [0]})
        self.assertEqual({"nivel": 2, "horario_inicio": "00:00", "horario_fim": "23:59", "dias": [0]},
                         r["valores"][CNPJ])
        texto = " ".join(a["aviso"] for a in r["avisos"])
        self.assertIn("PS-2", texto)
        self.assertIn("PS-3", texto)
        self.assertTrue(all(a["repetir"] for a in r["avisos"]))


class TestRotas(Base):
    @classmethod
    def setUpClass(cls):
        cls.painel = _carregar_app()
        cls.painel.app.config["TESTING"] = True

    def setUp(self):
        super().setUp()
        p = mock.patch.object(self.painel, "_carregar_config",
                              return_value={"painel_agentes": {"usuario": "t", "senha": "t"},
                                            "complexidade_entrega": {"planilha": self.planilha}})
        p.start()
        self.addCleanup(p.stop)
        self.web = self.painel.app.test_client()
        self.sql("INSERT INTO clientes VALUES (?,?)", CNPJ, "VERO")

    def logar(self, nivel):
        with self.web.session_transaction() as sess:
            sess["nivel_acesso"] = nivel

    def postar(self, corpo, origem="http://localhost"):
        return self.web.post("/api/cadastros/clientes/salvar", json=corpo,
                             headers={"Origin": origem} if origem else {})

    def test_logistica_abre_lista_e_salva(self):
        self.logar("logistica")
        self.assertEqual(200, self.web.get("/cadastros/clientes").status_code)
        self.assertEqual("VERO", self.web.get("/api/cadastros/clientes").get_json()["itens"][0]["nome"])
        r = self.postar({"alteracoes": [{"chave": CNPJ, "nivel": 3}]})
        self.assertEqual([CNPJ], r.get_json()["salvos"])

    def test_leitura_e_sem_login_nao_entram(self):
        self.assertNotEqual(200, self.web.get("/api/cadastros/clientes").status_code)
        self.logar("leitura")
        for caminho in ("/cadastros/clientes", "/api/cadastros/clientes"):
            self.assertNotEqual(200, self.web.get(caminho).status_code)

    def test_post_de_outra_origem_e_corpo_invalido(self):
        self.logar("total")
        self.assertEqual(403, self.postar({"alteracoes": []}, origem=None).status_code)
        self.assertEqual(400, self.postar({"alteracoes": "x"}).status_code)

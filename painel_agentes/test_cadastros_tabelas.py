# -*- coding: utf-8 -*-
"""Testes dos cadastros por tela (motor, definicoes e rotas). Rodar de dentro de painel_agentes/."""
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("CHAVES_SISTEMA_IGNORAR_TELA", "1")

import cadastros_tabelas as ct

DDL_DEMO = """CREATE TABLE t_demo (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    tipo TEXT CHECK(tipo IN ('A','B')),
    valor REAL,
    ativo INTEGER DEFAULT 1,
    extra TEXT,
    alterado_por TEXT,
    alterado_em TEXT)"""

DEMO = ct.Cadastro(
    slug="demo", tabela="t_demo", titulo="Demo", descricao="d", chave="id", chave_automatica=True,
    campos=(
        ct.Campo("nome", "Nome", obrigatorio=True),
        ct.Campo("tipo", "Tipo", tipo="opcoes", opcoes=("A", "B")),
        ct.Campo("valor", "Valor", tipo="numero"),
        ct.Campo("ativo", "Ativo", tipo="sim_nao"),
        ct.Campo("extra", "Extra", tipo="json"),
    ),
    ordem="nome", carimbo_agora=("alterado_em",), carimbo_usuario=("alterado_por",))

SEM_EXCLUSAO = ct.Cadastro(
    slug="demo2", tabela="t_demo", titulo="Demo2", descricao="d", chave="id", chave_automatica=True,
    campos=DEMO.campos, ordem="nome", pode_excluir=False)


def _banco():
    fd, caminho = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(caminho)
    conn.row_factory = sqlite3.Row
    conn.execute(DDL_DEMO)
    conn.commit()
    ct.garantir_historico(conn)
    return conn, caminho


class TestMotor(unittest.TestCase):

    def setUp(self):
        self.conn, self.caminho = _banco()
        self.addCleanup(lambda: Path(self.caminho).unlink(missing_ok=True))
        self.addCleanup(self.conn.close)

    def test_inclui_e_lista(self):
        item = ct.salvar(self.conn, DEMO, {"nome": "x", "tipo": "A"}, "hugo")
        self.assertEqual(item["nome"], "x")
        self.assertEqual([i["nome"] for i in ct.listar(self.conn, DEMO)], ["x"])

    def test_obrigatorio_vazio_da_erro_com_nome_do_campo(self):
        with self.assertRaisesRegex(ct.ErroCadastro, "Nome"):
            ct.salvar(self.conn, DEMO, {"nome": "  ", "tipo": "A"}, "hugo")

    def test_opcao_invalida_da_erro_sem_estourar_check(self):
        with self.assertRaisesRegex(ct.ErroCadastro, "Tipo"):
            ct.salvar(self.conn, DEMO, {"nome": "x", "tipo": "Z"}, "hugo")

    def test_chave_repetida_nao_sobrescreve(self):
        ct.salvar(self.conn, DEMO, {"nome": "x", "tipo": "A"}, "hugo")
        with self.assertRaisesRegex(ct.ErroCadastro, "já existe"):
            ct.salvar(self.conn, DEMO, {"nome": "x", "tipo": "B"}, "hugo")
        self.assertEqual(ct.listar(self.conn, DEMO)[0]["tipo"], "A")

    def test_numero_com_virgula_vira_float(self):
        self.assertEqual(ct.salvar(self.conn, DEMO, {"nome": "a", "valor": "340,00"}, "h")["valor"], 340.0)
        self.assertEqual(ct.salvar(self.conn, DEMO, {"nome": "b", "valor": "1.234,5"}, "h")["valor"], 1234.5)

    def test_numero_com_letras_da_erro(self):
        with self.assertRaisesRegex(ct.ErroCadastro, "Valor"):
            ct.salvar(self.conn, DEMO, {"nome": "a", "valor": "abc"}, "h")

    def test_sim_nao_aceita_true_1_on_e_grava_0_ou_1(self):
        for i, (entrada, esperado) in enumerate([(True, 1), ("1", 1), ("on", 1), (False, 0), ("0", 0), ("", 0)]):
            item = ct.salvar(self.conn, DEMO, {"nome": f"n{i}", "ativo": entrada}, "h")
            self.assertEqual(item["ativo"], esperado, entrada)

    def test_edicao_nao_muda_a_chave(self):
        item = ct.salvar(self.conn, DEMO, {"nome": "x"}, "h")
        novo = ct.salvar(self.conn, DEMO, {"id": 999, "nome": "y"}, "h", chave_original=item["id"])
        self.assertEqual(novo["id"], item["id"])
        self.assertEqual(novo["nome"], "y")

    def test_edicao_parcial_mantem_o_resto(self):
        item = ct.salvar(self.conn, DEMO, {"nome": "x", "tipo": "B"}, "h")
        novo = ct.salvar(self.conn, DEMO, {"nome": "x2"}, "h", chave_original=item["id"])
        self.assertEqual(novo["tipo"], "B")

    def test_editar_linha_inexistente_da_erro(self):
        with self.assertRaisesRegex(ct.ErroCadastro, "não encontrado"):
            ct.salvar(self.conn, DEMO, {"nome": "x"}, "h", chave_original=123)

    def test_excluir_em_cadastro_sem_exclusao_da_erro(self):
        item = ct.salvar(self.conn, SEM_EXCLUSAO, {"nome": "x"}, "h")
        with self.assertRaisesRegex(ct.ErroCadastro, "exclusão"):
            ct.excluir(self.conn, SEM_EXCLUSAO, item["id"], "h")

    def test_incluir_em_cadastro_sem_inclusao_da_erro(self):
        so_editar = ct.Cadastro(slug="d3", tabela="t_demo", titulo="D3", descricao="", chave="id",
                                chave_automatica=True, campos=DEMO.campos, ordem="nome", pode_criar=False)
        with self.assertRaisesRegex(ct.ErroCadastro, "inclusão"):
            ct.salvar(self.conn, so_editar, {"nome": "x"}, "h")

    def test_carimbos_preenchem_data_e_usuario(self):
        item = ct.salvar(self.conn, DEMO, {"nome": "x"}, "hugo")
        self.assertEqual(item["alterado_por"], "hugo")
        self.assertRegex(item["alterado_em"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

    def test_json_invalido_da_erro(self):
        with self.assertRaisesRegex(ct.ErroCadastro, "Extra"):
            ct.salvar(self.conn, DEMO, {"nome": "x", "extra": "{nao e json"}, "h")
        ct.salvar(self.conn, DEMO, {"nome": "y", "extra": '["a","b"]'}, "h")

    def test_validar_do_cadastro_roda_sobre_o_registro_mesclado(self):
        def regra(d):
            if d.get("tipo") == "B" and not d.get("valor"):
                raise ct.ErroCadastro("Tipo B exige valor.")
        c = ct.Cadastro(slug="d4", tabela="t_demo", titulo="D4", descricao="", chave="id", chave_automatica=True,
                        campos=DEMO.campos, ordem="nome", validar=regra)
        with self.assertRaisesRegex(ct.ErroCadastro, "exige valor"):
            ct.salvar(self.conn, c, {"nome": "x", "tipo": "B"}, "h")
        item = ct.salvar(self.conn, c, {"nome": "y", "tipo": "A", "valor": "5"}, "h")
        with self.assertRaisesRegex(ct.ErroCadastro, "exige valor"):
            ct.salvar(self.conn, c, {"tipo": "B", "valor": ""}, "h", chave_original=item["id"])

    def test_historico_guarda_antes_e_depois_nas_tres_acoes(self):
        item = ct.salvar(self.conn, DEMO, {"nome": "x"}, "ana")
        ct.salvar(self.conn, DEMO, {"nome": "y"}, "bia", chave_original=item["id"])
        ct.excluir(self.conn, DEMO, item["id"], "cris")
        h = ct.historico(self.conn, DEMO, item["id"])
        self.assertEqual([x["acao"] for x in h], ["EXCLUIU", "EDITOU", "INCLUIU"])
        self.assertEqual([x["usuario"] for x in h], ["cris", "bia", "ana"])
        self.assertEqual(h[1]["antes"]["nome"], "x")
        self.assertEqual(h[1]["depois"]["nome"], "y")
        self.assertIsNone(h[2]["antes"])

    def test_chave_textual_exige_o_campo_e_nao_muda(self):
        self.conn.execute("CREATE TABLE t_txt (cod TEXT PRIMARY KEY, nome TEXT)")
        c = ct.Cadastro(slug="txt", tabela="t_txt", titulo="T", descricao="", chave="cod",
                        campos=(ct.Campo("cod", "Código", obrigatorio=True), ct.Campo("nome", "Nome")), ordem="cod")
        with self.assertRaisesRegex(ct.ErroCadastro, "Código"):
            ct.salvar(self.conn, c, {"nome": "a"}, "h")
        ct.salvar(self.conn, c, {"cod": "SP", "nome": "a"}, "h")
        novo = ct.salvar(self.conn, c, {"cod": "RJ", "nome": "b"}, "h", chave_original="SP")
        self.assertEqual(novo["cod"], "SP")
        with self.assertRaisesRegex(ct.ErroCadastro, "já existe"):
            ct.salvar(self.conn, c, {"cod": "SP", "nome": "z"}, "h")


# DDL das tabelas na producao (VPS, 19-20/12/2026)
DDL_PRODUCAO = {
    "cidades_atendidas": """CREATE TABLE cidades_atendidas (
        id INTEGER PRIMARY KEY AUTOINCREMENT, cidade TEXT NOT NULL COLLATE NOCASE, uf TEXT NOT NULL DEFAULT 'SP',
        ativa INTEGER NOT NULL DEFAULT 1, observacoes TEXT, UNIQUE (cidade, uf))""",
    "motivos_ocorrencia": """CREATE TABLE motivos_ocorrencia (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        vuupt_failed_reason_id INTEGER UNIQUE,
        motivo_texto TEXT NOT NULL UNIQUE,
        categoria TEXT NOT NULL DEFAULT 'OPERACIONAL'
                     CHECK(categoria IN ('CLIENTE','OPERACIONAL','EMBARCADOR')),
        requer_liberacao_embarcador INTEGER NOT NULL DEFAULT 0,
        acao_padrao TEXT NOT NULL DEFAULT 'REENVIAR_AUTOMATICO'
                     CHECK(acao_padrao IN ('REENVIAR_AUTOMATICO','AGUARDAR_LIBERACAO','CANCELAR')),
        observacoes TEXT,
        criado_em TEXT DEFAULT (datetime('now','localtime')))""",
    "corte_roteirizacao_config": """CREATE TABLE corte_roteirizacao_config (
        chave TEXT PRIMARY KEY, valor TEXT NOT NULL, alterado_por TEXT, alterado_em TEXT)""",
    "checklist_modelo": """CREATE TABLE checklist_modelo (
        id INTEGER PRIMARY KEY AUTOINCREMENT, fluxo TEXT NOT NULL, chave TEXT NOT NULL, rotulo TEXT NOT NULL,
        tipo_campo TEXT NOT NULL, obrigatorio INTEGER NOT NULL DEFAULT 1, opcoes TEXT, aviso TEXT,
        ordem INTEGER NOT NULL DEFAULT 0, ativo INTEGER NOT NULL DEFAULT 1,
        criado_em TEXT DEFAULT (datetime('now','localtime')))""",
    "tarifas_motorista": """CREATE TABLE tarifas_motorista (
        tipo_veiculo TEXT PRIMARY KEY, nome TEXT, valor_base REAL NOT NULL, km_franquia REAL NOT NULL,
        valor_km_adicional REAL NOT NULL, ativo INTEGER NOT NULL DEFAULT 1, vigencia_inicio TEXT,
        observacoes TEXT, atualizado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')))""",
}


def _banco_producao():
    fd, caminho = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(caminho)
    conn.row_factory = sqlite3.Row
    for ddl in DDL_PRODUCAO.values():
        conn.execute(ddl)
    conn.commit()
    return conn, caminho


class TestDefinicoes(unittest.TestCase):

    def setUp(self):
        import cadastros_definicoes as cd
        self.cd = cd
        self.conn, self.caminho = _banco_producao()
        self.addCleanup(lambda: Path(self.caminho).unlink(missing_ok=True))
        self.addCleanup(self.conn.close)

    def test_slugs_unicos_e_tabela_com_ddl(self):
        slugs = [c.slug for c in self.cd.CADASTROS]
        self.assertEqual(len(slugs), len(set(slugs)))
        for c in self.cd.CADASTROS:
            self.assertIn(c.tabela, DDL_PRODUCAO)
            self.assertIs(self.cd.por_slug(c.slug), c)

    def test_cada_campo_existe_na_tabela(self):
        for c in self.cd.CADASTROS:
            cols = {r["name"] for r in self.conn.execute(f'PRAGMA table_info("{c.tabela}")')}
            self.assertIn(c.chave, cols, c.slug)
            for campo in c.campos:
                self.assertIn(campo.nome, cols, f"{c.slug}.{campo.nome}")
            for col in c.carimbo_agora + c.carimbo_usuario:
                self.assertIn(col, cols, f"{c.slug}.{col}")
            self.assertIn(c.chave if not c.chave_automatica else "id", cols)

    def test_opcoes_dos_check_batem_com_o_ddl(self):
        for c in self.cd.CADASTROS:
            for campo in c.campos:
                m = re.search(rf"CHECK\(\s*{campo.nome}\s+IN\s*\(([^)]*)\)\)", DDL_PRODUCAO[c.tabela])
                if m and campo.tipo == "opcoes":
                    do_ddl = tuple(x.strip().strip("'") for x in m.group(1).split(","))
                    self.assertEqual(do_ddl, campo.opcoes, f"{c.slug}.{campo.nome}")

    def test_corte_so_aceita_hhmm(self):
        c = self.cd.CORTE_ROTEIRIZACAO
        self.conn.execute("INSERT INTO corte_roteirizacao_config VALUES ('corte_roteirizacao','13:00','x','2026-12-01 10:00:00')")
        self.conn.commit()
        item = ct.salvar(self.conn, c, {"valor": "14:30"}, "hugo", chave_original="corte_roteirizacao")
        self.assertEqual((item["valor"], item["alterado_por"]), ("14:30", "hugo"))
        for ruim in ("25:00", "abc", "1:00", "13:60"):
            with self.assertRaisesRegex(ct.ErroCadastro, "HH:MM"):
                ct.salvar(self.conn, c, {"valor": ruim}, "hugo", chave_original="corte_roteirizacao")
        with self.assertRaisesRegex(ct.ErroCadastro, "inclusão"):
            ct.salvar(self.conn, c, {"valor": "10:00"}, "hugo")

    def test_checklist_opcoes_preenchidas_devem_ser_lista_json(self):
        c = self.cd.CHECKLISTS_MODELO
        base = {"fluxo": "ENTREGUE", "chave": "k", "rotulo": "R", "tipo_campo": "SELECAO"}
        ct.salvar(self.conn, c, dict(base), "h")                                   # SELECAO sem opcoes (como na producao)
        ct.salvar(self.conn, c, {**base, "chave": "k2", "opcoes": '["a","b"]'}, "h")
        with self.assertRaisesRegex(ct.ErroCadastro, "lista JSON"):
            ct.salvar(self.conn, c, {**base, "chave": "k3", "opcoes": '{"a":1}'}, "h")

    def test_motivo_novo_com_defaults_e_categoria_invalida(self):
        c = self.cd.MOTIVOS_OCORRENCIA
        item = ct.salvar(self.conn, c, {"motivo_texto": "Cliente ausente", "categoria": "CLIENTE",
                                        "acao_padrao": "REENVIAR_AUTOMATICO", "requer_liberacao_embarcador": False}, "h")
        self.assertEqual(item["requer_liberacao_embarcador"], 0)
        with self.assertRaisesRegex(ct.ErroCadastro, "Categoria"):
            ct.salvar(self.conn, c, {"motivo_texto": "Outro", "categoria": "XYZ", "acao_padrao": "CANCELAR"}, "h")

    def test_tarifa_aceita_virgula_e_carimba(self):
        c = self.cd.TARIFAS_MOTORISTA
        item = ct.salvar(self.conn, c, {"tipo_veiculo": "VUC", "valor_base": "340,00", "km_franquia": "65",
                                        "valor_km_adicional": "1,00"}, "h")
        self.assertEqual(item["valor_base"], 340.0)
        self.assertRegex(item["atualizado_em"], r"^\d{4}-")
        with self.assertRaisesRegex(ct.ErroCadastro, "Valor base"):
            ct.salvar(self.conn, c, {"valor_base": ""}, "h", chave_original="VUC")


class TestRotas(unittest.TestCase):

    def setUp(self):
        import painel_agentes
        import cadastros_definicoes as cd
        self.pa, self.cd = painel_agentes, cd
        self.conn, self.caminho = _banco_producao()
        self.conn.execute("INSERT INTO corte_roteirizacao_config VALUES ('corte_roteirizacao','13:00','x','2026-12-01 10:00:00')")
        self.conn.execute("INSERT INTO tarifas_motorista (tipo_veiculo, nome, valor_base, km_franquia, valor_km_adicional) "
                          "VALUES ('FIORINO','Fiorino',340,65,1)")
        self.conn.commit()
        self.addCleanup(lambda: Path(self.caminho).unlink(missing_ok=True))
        self.addCleanup(self.conn.close)
        p = mock.patch.object(ct, "DB_PATH", Path(self.caminho))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(painel_agentes, "_carregar_config",
                              return_value={"painel_agentes": {"usuario": "u", "senha": "s"}})
        p.start()
        self.addCleanup(p.stop)
        painel_agentes.app.config["TESTING"] = True
        self.cli = painel_agentes.app.test_client()

    def _logar(self, nivel="total", usuario="ana"):
        with self.cli.session_transaction() as s:
            s["nivel_acesso"] = nivel
            s["usuario"] = usuario

    def _post(self, url, corpo):
        return self.cli.post(url, json=corpo, headers={"Origin": "http://localhost"})

    def test_pagina_e_api_listam(self):
        self._logar()
        r = self.cli.get("/cadastros/tarifas-motorista")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Tarifas de motorista", r.get_data(as_text=True))
        j = self.cli.get("/api/cadastros/tarifas-motorista").get_json()
        self.assertEqual([i["tipo_veiculo"] for i in j["itens"]], ["FIORINO"])
        self.assertEqual(j["cadastro"]["chave"], "tipo_veiculo")

    def test_todas_as_paginas_abrem(self):
        self._logar()
        for c in self.cd.CADASTROS:
            self.assertEqual(self.cli.get(f"/cadastros/{c.slug}").status_code, 200, c.slug)
            self.assertEqual(self.cli.get(f"/api/cadastros/{c.slug}").status_code, 200, c.slug)

    def test_salvar_inclui_edita_e_registra_quem_mexeu(self):
        self._logar(usuario="ana")
        r = self._post("/api/cadastros/tarifas-motorista/salvar",
                       {"tipo_veiculo": "VUC", "valor_base": "700,50", "km_franquia": "65", "valor_km_adicional": "2"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        r = self._post("/api/cadastros/tarifas-motorista/salvar",
                       {"chave_original": "VUC", "valor_base": "710", "km_franquia": "65", "valor_km_adicional": "2"})
        self.assertEqual(r.get_json()["item"]["valor_base"], 710.0)
        h = self.cli.get("/api/cadastros/tarifas-motorista/historico?chave=VUC").get_json()["historico"]
        self.assertEqual([(x["acao"], x["usuario"]) for x in h], [("EDITOU", "ana"), ("INCLUIU", "ana")])

    def test_salvar_com_erro_devolve_400_e_mensagem(self):
        self._logar()
        r = self._post("/api/cadastros/corte-roteirizacao/salvar", {"chave_original": "corte_roteirizacao", "valor": "99:99"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("HH:MM", r.get_json()["erro"])
        r = self._post("/api/cadastros/tarifas-motorista/salvar",
                       {"tipo_veiculo": "FIORINO", "valor_base": "1", "km_franquia": "1", "valor_km_adicional": "1"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("já existe", r.get_json()["erro"])

    def test_nivel_operador_toma_403_em_pagina_e_api(self):
        self._logar(nivel="operador")
        for url in ("/cadastros/tarifas-motorista", "/api/cadastros/tarifas-motorista"):
            self.assertEqual(self.cli.get(url).status_code, 403, url)
        self.assertEqual(self._post("/api/cadastros/tarifas-motorista/salvar", {}).status_code, 403)

    def test_api_sem_sessao_da_401(self):
        self.assertEqual(self.cli.get("/api/cadastros/tarifas-motorista").status_code, 401)

    def test_excluir_bloqueado_devolve_400(self):
        self._logar()
        r = self._post("/api/cadastros/tarifas-motorista/excluir", {"chave": "FIORINO"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("exclusão", r.get_json()["erro"])

    def test_origem_externa_e_recusada_no_post(self):
        self._logar()
        r = self.cli.post("/api/cadastros/tarifas-motorista/salvar", json={}, headers={"Origin": "http://outro-site.com"})
        self.assertEqual(r.status_code, 403)

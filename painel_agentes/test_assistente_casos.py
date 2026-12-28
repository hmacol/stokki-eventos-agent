# -*- coding: utf-8 -*-
"""
Painel: casos do assistente do WhatsApp (/assistente/casos), so leitura. Banco temporario, nada sai.

    cd painel_agentes && py -3.11 -m unittest test_assistente_casos -v
"""
import builtins
import io
import logging
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import yaml

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _RAIZ / "portal_cliente", _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_pagamentos_pontuais import painel_agentes  # noqa: E402  (importa o painel sem arquivo de segredos)
import acesso_telas  # noqa: E402
import assistente_casos  # noqa: E402
import menu_fixadas  # noqa: E402
from nucleo import banco, casos_whatsapp as casos, grupos_embarcadores as ge  # noqa: E402

CFG = {"painel_agentes": {"usuario": "u_teste", "senha": "s_teste"}}
AGORA = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0)


def semear(conn):
    """Um caso de parada em aberto (conversa, envio em sombra, aviso ao Tratativas, recusa, nota) e um
    encerrado de anteontem. Devolve (id do aberto, id do encerrado)."""
    ge.garantir_tabela(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS interno (cnpj_embarcador TEXT, sender_id INTEGER, nome_remetente TEXT, "
                 "apelido TEXT, email TEXT, observacoes TEXT)")
    conn.execute("INSERT INTO interno VALUES ('12345678000195', 7, 'MERCADO BOM PRECO LTDA', 'Bom Preco', NULL, NULL)")
    motorista = conn.execute("INSERT INTO bd_motoristas (AGENT_ID_VUUPT, NOME_MOTORISTA, TELEFONE_MOTORISTA, criado_em, atualizado_em) "
                             "VALUES (55, 'Joao Pereira', '11999998888', '2026-01-01', '2026-01-01')").lastrowid
    conn.execute("INSERT INTO motoristas_grupos_whatsapp (bd_motorista_id, grupo_id, grupo_nome, como) "
                 "VALUES (?, 'm@g.us', 'FRESHLOG + Joao', 'MANUAL')", (motorista,))
    conn.commit()
    ge.confirmar(conn, 7, "e@g.us", "Bom Preco Entregas", "maria")

    aberto = casos.abrir(conn, tipo="PARADA", grupo_id="m@g.us", grupo_embarcador_id="e@g.us", agent_id=55,
                         parada_id=1, codigo="PS-101", assunto="Cliente fechado na Cantina do Porto",
                         simulado=True, agora=AGORA)
    casos.atualizar(conn, aberto, situacao="AGUARDANDO_EMBARCADOR")

    def evento(minutos, tipo, **kw):
        casos.registrar_evento(conn, aberto, tipo, AGORA + timedelta(minutes=minutos), **kw)

    evento(0, "MENSAGEM", papel="MOTORISTA", autor="Joao", texto="cheguei e ta tudo fechado, liga 11 98888-7777")
    evento(1, "GATILHO", texto="mensagem nova no grupo")
    evento(1, "CONSULTA", dados={"ferramenta": "consultar_pedido", "entrada": {"codigo": "PS-101"}, "resultado": {}})
    evento(2, "ACAO", papel="ASSISTENTE", texto="Bom dia! O cliente esta fechado.",
           dados={"ferramenta": "enviar_ao_embarcador", "simulado": True})
    evento(3, "ACAO", papel="ASSISTENTE", texto="Motorista parado na Cantina.",
           dados={"ferramenta": "avisar_tratativas", "simulado": True, "tipo": "PERGUNTAR", "responsavel": "LOGISTICA"})
    evento(4, "RECUSA", texto="o embarcador ainda nao foi avisado",
           dados={"ferramenta": "dar_ordem_final", "ordem": "SEGUIR_SEM_ENTREGAR", "base": "SEM_RESPOSTA",
                  "texto": "Pode seguir"})
    evento(5, "NOTA", papel="ASSISTENTE", texto="Aguardando o embarcador responder.")

    antigo = casos.abrir(conn, tipo="EMBARCADOR", grupo_id="e@g.us", grupo_embarcador_id="e@g.us", sender_id=7,
                         assunto="Pedido de segunda via",
                         agora=AGORA - timedelta(days=2))
    casos.encerrar(conn, antigo, "SEM_NOVIDADE", AGORA - timedelta(days=2))
    return aberto, antigo


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        db = Path(self._tmp.name) / "dados.db"
        abrir = builtins.open

        def _open(arq, *a, **kw):
            if str(arq).endswith("config.yaml"):
                return io.StringIO(yaml.safe_dump(CFG))
            return abrir(arq, *a, **kw)
        for p in (mock.patch.object(banco, "DB_PATH", db),
                  mock.patch.object(acesso_telas, "DB_PATH", db),
                  mock.patch.object(menu_fixadas, "DB_PATH", db),
                  mock.patch.object(painel_agentes, "_carregar_config", side_effect=lambda: CFG),
                  mock.patch.object(painel_agentes, "open", _open, create=True)):
            p.start()
            self.addCleanup(p.stop)
        painel_agentes.app.config["TESTING"] = True
        logging.getLogger("nucleo.banco").setLevel(logging.WARNING)   # colunas criadas no banco novo
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        self.aberto, self.antigo = semear(self.conn)

    def cliente(self, nivel="logistica"):
        c = painel_agentes.app.test_client()
        if nivel:
            with c.session_transaction() as s:
                s["nivel_acesso"] = nivel
                s["usuario"] = "maria"
        return c

    def pagina(self, url, nivel="logistica"):
        """So o <main>: o menu lateral fica de fora das conferencias."""
        resp = self.cliente(nivel).get(url)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        return html[html.index("<main>"):html.index("</main>")]


class TestAcesso(Base):
    def test_sem_login_redireciona(self):
        for url in ("/assistente/casos", f"/assistente/casos/{self.aberto}"):
            resp = self.cliente(None).get(url)
            self.assertEqual(resp.status_code, 302, url)
            self.assertIn("/login", resp.headers["Location"])

    def test_niveis(self):
        for url in ("/assistente/casos", f"/assistente/casos/{self.aberto}"):
            for nivel in ("total", "logistica", "atendimento"):
                self.assertEqual(self.cliente(nivel).get(url).status_code, 200, (url, nivel))
            self.assertEqual(self.cliente("operador").get(url).status_code, 403, url)


class TestLista(Base):
    def test_abertos_hoje_e_todos(self):
        html = self.pagina("/assistente/casos")
        for trecho in ("Cliente fechado na Cantina do Porto", "FRESHLOG + Joao", "Joao Pereira", "Bom Preco",
                       "Aguardando o embarcador", f'href="/assistente/casos/{self.aberto}"'):
            self.assertIn(trecho, html)
        self.assertNotIn("Pedido de segunda via", html)
        self.assertNotIn("AGUARDANDO_EMBARCADOR", html)
        self.assertNotIn("Pedido de segunda via", self.pagina("/assistente/casos?ver=hoje"))
        todos = self.pagina("/assistente/casos?ver=todos")
        self.assertIn("Pedido de segunda via", todos)
        self.assertIn("Encerrado sem novidade", todos)


    def cartao(self, html, caso_id):
        return html.split(f'href="/assistente/casos/{caso_id}"')[1].split("</a>")[0]

    def test_selo_sombra_so_no_caso_simulado(self):
        html = self.pagina("/assistente/casos?ver=todos")
        selo = '<span class="selo">sombra</span>'
        self.assertIn(selo, self.cartao(html, self.aberto))
        self.assertNotIn(selo, self.cartao(html, self.antigo))

    def test_caso_de_embarcador_mostra_o_nome_do_grupo(self):
        cartao = self.cartao(self.pagina("/assistente/casos?ver=todos"), self.antigo)
        self.assertIn("Bom Preco Entregas", cartao)
        self.assertNotIn("Grupo sem nome", cartao)
        self.assertIn("Grupo: <b>Bom Preco Entregas</b>", self.pagina(f"/assistente/casos/{self.antigo}"))


class TestNome(unittest.TestCase):
    def test_telefone_sai_do_nome_em_qualquer_formato(self):
        for nome in ("Joao +55 11 9 8888 7777", "Joao 11.98888.7777", "Joao-11988887777", "Joao 11 9 8888-7777",
                     "Joao (11) 98888-7777", "Joao @5511988887777"):
            self.assertEqual(assistente_casos._nome(nome), "Joao", nome)
        for nome in ("+55 (11) 98888-7777", "123456789012345@lid", "5511988887777@c.us"):
            self.assertEqual(assistente_casos._nome(nome), "", nome)
        self.assertEqual(assistente_casos._nome("FRESHLOG + Joao 2"), "FRESHLOG + Joao 2")


class TestDetalhe(Base):
    def test_tres_blocos(self):
        html = self.pagina(f"/assistente/casos/{self.aberto}")
        conversa, resto = html.split('id="t-equipe"')
        equipe, bastidores = resto.split('id="t-bastidores"')
        self.assertIn("cheguei e ta tudo fechado", conversa)
        self.assertIn("Bom dia! O cliente esta fechado.", conversa)
        self.assertIn("não enviado (sombra)", conversa)
        self.assertIn("Motorista parado na Cantina.", equipe)
        self.assertIn("Pergunta para a logística", equipe)
        for trecho in ("Consultou o pedido PS-101", "Recusada: o embarcador ainda nao foi avisado", "Pode seguir",
                       "Seguir sem entregar", "Aguardando o embarcador responder."):
            self.assertIn(trecho, bastidores)
        for sigla in ("RECUSA", "SEGUIR_SEM_ENTREGAR", "enviar_ao_embarcador", "consultar_pedido"):
            self.assertNotIn(sigla, html)

    def test_texto_das_mensagens_sai_como_foi_escrito(self):
        casos.registrar_evento(self.conn, self.aberto, "ACAO", AGORA, papel="ASSISTENTE",
                               texto="Doca 12345678901, ligue 11 97777-6666",
                               dados={"ferramenta": "enviar_ao_motorista", "simulado": True})
        html = self.pagina(f"/assistente/casos/{self.aberto}")
        self.assertIn("liga 11 98888-7777", html)
        self.assertIn("Doca 12345678901, ligue 11 97777-6666", html)

    def test_telefone_nunca_vira_autor_nem_nome_de_grupo(self):
        caso = casos.abrir(self.conn, tipo="INTERNO", grupo_id="n@g.us", assunto="Duvida", agora=AGORA)
        self.conn.execute("INSERT INTO motoristas_grupos_whatsapp (bd_motorista_id, grupo_id, grupo_nome, como) "
                          "VALUES (999, 'n@g.us', '+55 11 96666-5555', 'MANUAL')")
        self.conn.commit()
        for autor in ("5511955554444", "123456789012345@lid", "(11) 94444-3333"):
            casos.registrar_evento(self.conn, caso, "MENSAGEM", AGORA, papel="MOTORISTA", autor=autor, texto="oi")
        for url in (f"/assistente/casos/{caso}", "/assistente/casos"):
            html = self.pagina(url)
            for numero in ("96666", "95555", "123456789012345", "94444"):
                self.assertNotIn(numero, html)
            self.assertIn("Grupo sem nome", html)
        self.assertIn("10:00 · Motorista<", self.pagina(f"/assistente/casos/{caso}"))

    def test_buraco_de_leitura_tem_titulo_proprio(self):
        intervalo = "o grupo do embarcador ficou sem ser lido de 28/12 10:00 ate 28/12 10:03"
        casos.registrar_evento(self.conn, self.aberto, "POSSIVEL_RESPOSTA", AGORA, texto=intervalo,
                               dados={"possivel_resposta": True})
        bastidores = self.pagina(f"/assistente/casos/{self.aberto}").split('id="t-bastidores"')[1]
        self.assertIn("Leitura do grupo com buraco: pode haver resposta não lida", bastidores)
        self.assertIn(intervalo, bastidores)
        self.assertNotIn("Fez uma ação", bastidores)
        self.assertNotIn("POSSIVEL_RESPOSTA", bastidores)

    def test_mensagem_sem_dono_certo_avisa_que_nao_serve_de_base(self):
        aviso = "não serve de base para ordem"
        self.assertNotIn(aviso, self.pagina(f"/assistente/casos/{self.aberto}"))
        for marca in ("possivel_resposta", "varios_casos"):
            casos.registrar_evento(self.conn, self.aberto, "MENSAGEM", AGORA, papel="EMBARCADOR", autor="Ana",
                                   texto=f"fala {marca}", dados={marca: True})
        conversa = self.pagina(f"/assistente/casos/{self.aberto}").split('id="t-equipe"')[0]
        self.assertEqual(conversa.count(aviso), 2)
        self.assertIn(f"Ana · Embarcador · {aviso}", conversa)

    def test_menu_do_detalhe_marca_o_mesmo_item_da_lista(self):
        for url in ("/assistente/casos", f"/assistente/casos/{self.aberto}"):
            html = self.cliente().get(url).get_data(as_text=True)
            self.assertIn('data-area-atual="Clientes"', html, url)
            self.assertRegex(html, r'<a href="/assistente/casos" class="mn-tela mn-ativa"[^>]*aria-current="page"')

    def test_sem_nome_cadastrado_nao_quebra(self):
        sem = casos.abrir(self.conn, tipo="INTERNO", grupo_id="x@g.us", assunto="Duvida solta", agora=AGORA)
        self.assertIn("Grupo sem nome", self.pagina(f"/assistente/casos/{sem}"))

    def test_id_inexistente(self):
        self.assertEqual(self.cliente().get("/assistente/casos/999").status_code, 404)


if __name__ == "__main__":
    unittest.main()

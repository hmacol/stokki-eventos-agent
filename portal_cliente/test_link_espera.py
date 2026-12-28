# -*- coding: utf-8 -*-
"""Link publico da espera do motorista no cliente (/espera/<token>).

Token e pagina (app Flask minimo, como test_link_liberacao): `comunicar` e um duble que so
registra; nada vai ao WhatsApp nem ao e-mail.

Rodar (da raiz): py -3.11 -m unittest portal_cliente.test_link_espera
"""
import builtins
import io
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from flask import Flask
from itsdangerous import URLSafeTimedSerializer

_AQUI = Path(__file__).resolve().parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# antes de nucleo.espera_cliente, que poe painel_agentes/ no sys.path e faria `painel_agentes` virar o
# painel_agentes.py (quebra test_link_liberacao quando rodam no mesmo comando)
from painel_agentes import wms_chegada  # noqa: E402,F401
import chamados as ch  # noqa: E402
import link_espera  # noqa: E402
from nucleo import espera_cliente as ec  # noqa: E402

HTTPS = "https://localhost"
CNPJ = "54993021000184"
SEGREDO = "segredo-de-teste"


class TokenEspera(unittest.TestCase):
    def test_token_ida_e_volta_e_url(self):
        token = link_espera.gerar(42, SEGREDO)
        self.assertEqual(link_espera.ler(token, SEGREDO), 42)
        url = link_espera.url(42, SEGREDO, "https://app.freshhub.com.br/cliente/")
        self.assertTrue(url.startswith("https://app.freshhub.com.br/cliente/espera/"))
        self.assertEqual(link_espera.ler(url.rsplit("/", 1)[1], SEGREDO), 42)

    def test_token_adulterado_outro_segredo_outro_salt_ou_vencido_em_48h(self):
        token = link_espera.gerar(42, SEGREDO)
        self.assertIsNone(link_espera.ler(token[:-2] + "xx", SEGREDO))
        self.assertIsNone(link_espera.ler(token, "outro-segredo"))
        self.assertIsNone(link_espera.ler("lixo", SEGREDO))
        # outra finalidade (salt do link de liberacao) nao vale
        outro = URLSafeTimedSerializer(SEGREDO).dumps({"e": 42}, salt="liberacao-recebimento")
        self.assertIsNone(link_espera.ler(outro, SEGREDO))
        # vale 47 h, vence depois de 48 h
        assinado = URLSafeTimedSerializer(SEGREDO).dumps({"e": 42}, salt=link_espera._SALT)
        agora = time.time()
        with mock.patch.object(time, "time", return_value=agora + 47 * 3600):
            self.assertEqual(link_espera.ler(assinado, SEGREDO), 42)
        with mock.patch.object(time, "time", return_value=agora + 49 * 3600):
            self.assertIsNone(link_espera.ler(assinado, SEGREDO))
        self.assertEqual(link_espera.VALIDADE_HORAS, 48)


AVISO_RETORNO = "O motorista será orientado a retornar com a mercadoria. Esta decisão é final."
CONFIG = {}
# horarios fixos das fotos em relacao a abertura da espera (nada depende do relogio)
ANTES, ABERTA_EM, DEPOIS = "2026-12-18 09:00:00", "2026-12-18 10:00:00", "2026-12-18 10:30:00"
AGORA_NUCLEO = datetime(2026, 12, 18, 10, 40)   # o "agora" do nucleo (validade de 12 h da espera) fica fixo


class _Relogio(datetime):
    @classmethod
    def now(cls, tz=None):
        return AGORA_NUCLEO


class PaginaEspera(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "dados.db"
        self.pasta = Path(tmp.name) / "chamados"
        for p in (mock.patch.object(ch, "DB_PATH", self.db), mock.patch.object(ch, "PASTA_ANEXOS", self.pasta),
                  mock.patch.object(ec, "datetime", _Relogio)):
            p.start()
            self.addCleanup(p.stop)
        self.conn = ch.conectar()      # cria as tabelas do chamado no banco de teste
        self.addCleanup(self.conn.close)
        ec.garantir_tabelas(self.conn)
        self.comunicados = []
        self.comunicar_falha = False

    def _comunicar(self, espera, config):
        self.comunicados.append((espera["id"], espera["decisao"]))
        if self.comunicar_falha:
            raise RuntimeError("whatsapp fora")

    def _chamado(self):
        cur = self.conn.execute(
            "INSERT INTO portal_chamados (cnpj_embarcador, nome_cliente, assunto, status, origem, criado_em, atualizado_em) "
            "VALUES ('1', 'Motorista', 'Espera', 'ABERTO', 'MOTORISTA', '2026-12-18 10:00:00', '2026-12-18 10:00:00')")
        self.conn.commit()
        return cur.lastrowid

    def _foto(self, chamado_id, nome="foto.jpg", conteudo=b"jpg-falso", origem=ch.ORIGEM_CLIENTE, criado_em=DEPOIS):
        pasta = self.pasta / str(chamado_id)
        pasta.mkdir(parents=True, exist_ok=True)
        (pasta / nome).write_bytes(conteudo)
        self.conn.execute(
            "INSERT INTO portal_chamados_mensagens (chamado_id, origem, autor, canal, texto, anexos, criado_em) "
            "VALUES (?, ?, 'Motorista', 'PORTAL', 'foto', ?, ?)",
            (chamado_id, origem, json.dumps([{"nome": nome, "arquivo": nome, "tamanho": len(conteudo), "tipo": "jpg"}]),
             criado_em))
        self.conn.commit()

    def _espera(self, chamado_id=None, minutos=34, motivo="nota", sender_id=1):   # criado_em fixo: ABERTA_EM
        chamado_id = chamado_id or self._chamado()
        agora = ec._txt(datetime.now())
        cur = self.conn.execute(
            "INSERT INTO esperas_cliente (chamado_id, sender_id, codigos, embarcador_nome, destinatario_nome, motivo, origem, "
            "inicio_em, tem_chegada, ciclo_em, criado_em, atualizado_em) VALUES (?,?,?,?,?,?,'MOTORISTA',?,1,?,?,?)",
            (chamado_id, sender_id, "PS-12345", "MARIA", "Mercado Bom Preço", motivo,
             ec._txt(datetime.now() - timedelta(minutes=minutos)), agora, ABERTA_EM, agora))
        self.conn.commit()
        return cur.lastrowid

    def _cliente(self):
        app = Flask("teste_espera", root_path=str(_AQUI), template_folder="templates")
        app.config["TESTING"] = True

        @app.route("/logo")
        def regioes_logo():
            return ""

        link_espera.registrar(app, config=CONFIG, secret=SEGREDO, db_path=self.db, comunicar=self._comunicar)
        return app.test_client()

    def _url(self, eid, resto=""):
        return f"/espera/{link_espera.gerar(eid, SEGREDO)}{resto}"

    def _estado(self, eid):
        return ec.detalhe(self.conn, eid)

    def _decidir(self, c, eid, **dados):
        return c.post(self._url(eid, "/decidir"), data=dados)

    def test_pagina_mostra_pedidos_motivo_e_tempo_no_local(self):
        eid = self._espera()
        r = self._cliente().get(self._url(eid))
        self.assertEqual(r.status_code, 200)
        texto = r.get_data(as_text=True)
        for esperado in ("PS-12345", "Mercado Bom Preço", ec.MOTIVOS["nota"]["rotulo"], "Motorista no local há 34 min",
                         'name="nome"', "O que o motorista deve fazer?", 'value="resolvido"', 'value="aguardar_15"',
                         'value="aguardar_30"', 'value="retornar"', 'value="outra"', 'name="texto"'):
            self.assertIn(esperado, texto)

    def test_nome_obrigatorio_de_3_a_80(self):
        eid = self._espera()
        c = self._cliente()
        for nome in ("", "  ", "Jo", "x" * 81):
            r = self._decidir(c, eid, nome=nome, decisao="aguardar_15")
            self.assertEqual(r.status_code, 400, nome)
            self.assertIn("Informe o seu nome", r.get_data(as_text=True))
        self.assertEqual(self._estado(eid)["estado"], "ABERTA")
        self.assertEqual(self.comunicados, [])
        # decisao invalida tambem volta com o motivo
        r = self._decidir(c, eid, nome="Maria Souza", decisao="talvez")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Escolha o que o motorista deve fazer", r.get_data(as_text=True))
        # o que foi digitado volta preenchido
        r = self._decidir(c, eid, nome="Jo", decisao="aguardar_15")
        self.assertIn('value="Jo"', r.get_data(as_text=True))

    def test_aguardar_15_grava_e_comunica_e_redireciona(self):
        eid = self._espera()
        c = self._cliente()
        r = self._decidir(c, eid, nome="Maria Souza", decisao="aguardar_15")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(link_espera.ler(r.headers["Location"].rsplit("/", 1)[1], SEGREDO), eid)
        e = self._estado(eid)
        self.assertEqual((e["estado"], e["decisao"], e["decisao_por"], e["decisao_via"]),
                         ("AGUARDANDO_PRAZO", "AGUARDAR_15", "Maria Souza", "LINK"))
        self.assertEqual(self.comunicados, [(eid, "AGUARDAR_15")])
        pagina = c.get(self._url(eid)).get_data(as_text=True)
        self.assertIn("Aguardando até", pagina)
        self.assertNotIn('name="nome"', pagina)

    def test_falha_do_comunicar_nao_desfaz_a_decisao(self):
        eid = self._espera()
        self.comunicar_falha = True
        with self.assertLogs("portal_cliente.link_espera", "ERROR"):
            r = self._decidir(self._cliente(), eid, nome="Maria Souza", decisao="resolvido")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self._estado(eid)["decisao"], "RESOLVIDO")

    def test_retornar_pede_confirmacao_sem_falar_em_cobranca(self):
        eid = self._espera()
        r = self._decidir(self._cliente(), eid, nome="Maria Souza", decisao="retornar")
        self.assertEqual(r.status_code, 200)
        texto = r.get_data(as_text=True)
        self.assertIn(AVISO_RETORNO, texto)
        self.assertNotIn("cobrança", texto)   # Hugo 25/12: o cliente nao le aviso de cobranca
        self.assertNotIn("reentrega", texto)
        self.assertIn("Confirmar retorno", texto)
        self.assertIn("Voltar", texto)
        self.assertEqual(self._estado(eid)["estado"], "ABERTA")
        self.assertEqual(self.comunicados, [])

    def test_retornar_confirmado_grava_decidida(self):
        eid = self._espera()
        r = self._decidir(self._cliente(), eid, nome="Maria Souza", decisao="retornar", confirmo_retorno="1")
        self.assertEqual(r.status_code, 303)
        e = self._estado(eid)
        self.assertEqual((e["estado"], e["decisao"], e["decisao_por"]), ("DECIDIDA", "RETORNAR", "Maria Souza"))
        self.assertEqual(self.comunicados, [(eid, "RETORNAR")])

    def test_outra_exige_texto(self):
        eid = self._espera()
        c = self._cliente()
        for texto in ("", "ab", "x" * 501):
            r = self._decidir(c, eid, nome="Maria Souza", decisao="outra", texto=texto)
            self.assertEqual(r.status_code, 400, texto[:5])
            self.assertIn("de 3 a 500", r.get_data(as_text=True))
        self.assertEqual(self._estado(eid)["estado"], "ABERTA")
        r = self._decidir(c, eid, nome="Maria Souza", decisao="outra", texto="Deixe com o porteiro")
        self.assertEqual(r.status_code, 303)
        e = self._estado(eid)
        self.assertEqual((e["decisao"], e["decisao_texto"]), ("OUTRA", "Deixe com o porteiro"))

    def test_segunda_resposta_nao_muda_e_mostra_quem_decidiu(self):
        eid = self._espera()
        c = self._cliente()
        self._decidir(c, eid, nome="Maria Souza", decisao="retornar", confirmo_retorno="1")
        r = self._decidir(c, eid, nome="Outra Pessoa", decisao="resolvido")
        self.assertEqual(r.status_code, 303)
        r = self._decidir(c, eid, nome="", decisao="x")     # estado vem antes da validacao do form
        self.assertEqual(r.status_code, 303)
        e = self._estado(eid)
        self.assertEqual((e["decisao"], e["decisao_por"]), ("RETORNAR", "Maria Souza"))
        self.assertEqual(len(self.comunicados), 1)
        pagina = c.get(self._url(eid)).get_data(as_text=True)
        self.assertIn("Maria Souza", pagina)
        self.assertIn("Pode retornar com a mercadoria", pagina)
        self.assertNotIn('name="nome"', pagina)

    def test_espera_encerrada_por_baixa_mostra_registro_e_nao_comunica(self):
        eid = self._espera()
        ec.encerrar(self.conn, eid, "BAIXA")
        c = self._cliente()
        r = self._decidir(c, eid, nome="Maria Souza", decisao="resolvido")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.comunicados, [])
        pagina = c.get(self._url(eid)).get_data(as_text=True)
        self.assertIn("entrega já foi registrada", pagina)
        self.assertNotIn('name="nome"', pagina)

    def test_depois_do_prazo_reaberto_aceita_nova_decisao(self):
        eid = self._espera()
        c = self._cliente()
        self._decidir(c, eid, nome="Maria Souza", decisao="aguardar_15")
        ec.reabrir(self.conn, eid, datetime.now())
        pagina = c.get(self._url(eid)).get_data(as_text=True)
        self.assertIn('name="nome"', pagina)
        r = self._decidir(c, eid, nome="Maria Souza", decisao="aguardar_30")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self._estado(eid)["decisao"], "AGUARDAR_30")
        self.assertEqual(len(self.comunicados), 2)

    def test_foto_do_chamado_aparece_e_e_servida(self):
        chamado = self._chamado()
        eid = self._espera(chamado)
        self._foto(chamado, "porta.jpg", b"conteudo-da-foto")
        c = self._cliente()
        self.assertIn("/foto/porta.jpg", c.get(self._url(eid)).get_data(as_text=True))
        r = c.get(self._url(eid, "/foto/porta.jpg"))
        self.addCleanup(r.close)
        self.assertEqual((r.status_code, r.data), (200, b"conteudo-da-foto"))

    def test_foto_de_outro_chamado_da_404(self):
        meu, outro = self._chamado(), self._chamado()
        self._foto(outro, "alheia.jpg")
        self._foto(meu, "minha.jpg")
        (self.pasta / "segredo.txt").write_bytes(b"x")
        eid = self._espera(meu)
        c = self._cliente()
        for arquivo in ("alheia.jpg", "inexistente.jpg", "../segredo.txt", "..%2Fsegredo.txt"):
            self.assertEqual(c.get(self._url(eid, f"/foto/{arquivo}")).status_code, 404, arquivo)
        self.assertEqual(c.get("/espera/lixo/foto/minha.jpg").status_code, 404)

    def test_foto_da_equipe_ou_de_antes_da_espera_nao_aparece_e_da_404(self):
        chamado = self._chamado()
        self._foto(chamado, "antiga.jpg", criado_em=ANTES)
        eid = self._espera(chamado)
        self._foto(chamado, "equipe.jpg", origem=ch.ORIGEM_EQUIPE)   # depois da espera: so a origem a exclui
        self._foto(chamado, "valida.jpg")
        c = self._cliente()
        pagina = c.get(self._url(eid)).get_data(as_text=True)
        self.assertIn("/foto/valida.jpg", pagina)
        for arquivo in ("equipe.jpg", "antiga.jpg"):
            self.assertNotIn(arquivo, pagina)
            self.assertEqual(c.get(self._url(eid, f"/foto/{arquivo}")).status_code, 404, arquivo)

    def test_chamado_com_esperas_de_dois_embarcadores_nao_mostra_foto_em_nenhum_link(self):
        chamado = self._chamado()
        a = self._espera(chamado, sender_id=1)
        b = self._espera(chamado, sender_id=2)
        self._foto(chamado, "nf_do_a.jpg")
        c = self._cliente()
        for eid in (a, b):
            self.assertNotIn("nf_do_a.jpg", c.get(self._url(eid)).get_data(as_text=True))
            self.assertNotIn("Fotos enviadas", c.get(self._url(eid)).get_data(as_text=True))
            self.assertEqual(c.get(self._url(eid, "/foto/nf_do_a.jpg")).status_code, 404)

    def test_esperas_sem_sender_id_no_mesmo_chamado_nao_mostram_foto(self):
        chamado = self._chamado()
        a = self._espera(chamado, sender_id=None)
        b = self._espera(chamado, sender_id=None)
        self._foto(chamado, "sem_dono.jpg")
        c = self._cliente()
        for eid in (a, b):
            self.assertNotIn("sem_dono.jpg", c.get(self._url(eid)).get_data(as_text=True))
            self.assertEqual(c.get(self._url(eid, "/foto/sem_dono.jpg")).status_code, 404)
        # espera unica sem sender_id continua mostrando a foto do motorista
        sozinha = self._espera(sender_id=None)
        self._foto(ec.detalhe(self.conn, sozinha)["chamado_id"], "unica.jpg")
        self.assertIn("/foto/unica.jpg", c.get(self._url(sozinha)).get_data(as_text=True))

    # final F3/F10 ------------------------------------------------------------
    def _parada_entregue(self, eid):
        self.conn.execute("CREATE TABLE IF NOT EXISTS nucleo_paradas (id INTEGER PRIMARY KEY, situacao TEXT, "
                          "completed_at TEXT, tentativas INTEGER)")
        self.conn.execute("INSERT INTO nucleo_paradas (id, situacao, completed_at, tentativas) "
                          "VALUES (900, 'ENTREGUE', '2026-12-18 10:20:00', 0)")
        self.conn.execute("INSERT INTO esperas_cliente_paradas (espera_id, parada_id) VALUES (?, 900)", (eid,))
        self.conn.commit()

    def test_decisao_com_a_parada_ja_entregue_encerra_e_nao_comunica_a_decisao(self):
        eid = self._espera()
        self._parada_entregue(eid)
        fundo = []
        with mock.patch.object(ch, "em_segundo_plano", lambda fn, *a, **k: fundo.append((fn.__name__, a))):
            r = self._decidir(self._cliente(), eid, nome="Maria Souza", decisao="retornar", confirmo_retorno="1")
        self.assertEqual(r.status_code, 303)
        caminho, _, query = r.headers["Location"].partition("?")
        self.assertEqual(link_espera.ler(caminho.rsplit("/", 1)[1], SEGREDO), eid)
        self.assertEqual(query, "nao_registrada=1")                     # rereview W5: a resposta nao valeu
        e = self._estado(eid)
        self.assertEqual((e["estado"], e["encerrada_motivo"], e["decisao"]), ("ENCERRADA", "BAIXA", None))
        self.assertEqual(self.comunicados, [])
        self.assertEqual([(n, a[0]["id"]) for n, a in fundo], [("comunicar_encerramento", eid)])

    def test_contador_ao_vivo_so_com_espera_em_andamento_e_chegada(self):
        c = self._cliente()
        prazo = self._espera()
        self._decidir(c, prazo, nome="Maria Souza", decisao="aguardar_15")      # AGUARDANDO_PRAZO
        self.assertIn("Motorista no local há", c.get(self._url(prazo)).get_data(as_text=True))
        decidida = self._espera()
        self._decidir(c, decidida, nome="Maria Souza", decisao="retornar", confirmo_retorno="1")
        encerrada = self._espera()
        ec.encerrar(self.conn, encerrada, "BAIXA")
        sem_chegada = self._espera()
        self.conn.execute("UPDATE esperas_cliente SET tem_chegada = 0 WHERE id = ?", (sem_chegada,))
        self.conn.commit()
        for eid in (decidida, encerrada, sem_chegada):
            self.assertNotIn("Motorista no local há", c.get(self._url(eid)).get_data(as_text=True), eid)

    # rereview ------------------------------------------------------------------
    NAO_REGISTRADA = ("Sua resposta não foi registrada: esta espera já não aguardava decisão. "
                      "Veja abaixo o que ficou registrado.")

    def _confere_nao_registrada(self, c, eid, r):
        """Redirect com o aviso; a pagina mostra a frase so com o aviso na URL."""
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["Location"].endswith("?nao_registrada=1"), r.headers["Location"])
        com = c.get(self._url(eid) + "?nao_registrada=1").get_data(as_text=True)
        self.assertIn(self.NAO_REGISTRADA, com)
        self.assertIn('<div class="erro" role="alert">' + self.NAO_REGISTRADA, com)
        self.assertNotIn('name="nome"', com)
        self.assertNotIn(self.NAO_REGISTRADA, c.get(self._url(eid)).get_data(as_text=True))

    def test_enter_no_nome_nao_manda_ja_resolvi(self):
        # W1: botao padrao desabilitado antes do "resolvido" bloqueia o envio implicito (Enter / Ir)
        pagina = self._cliente().get(self._url(self._espera())).get_data(as_text=True)
        form = pagina.index("<form")
        trava = pagina.index('<button type="submit" disabled hidden aria-hidden="true"></button>')
        self.assertLess(form, trava)
        self.assertLess(trava, pagina.index('value="resolvido"'))
        self.assertLess(trava, pagina.index('name="nome"'))

    def test_resposta_tardia_em_espera_ja_decidida_avisa_que_nao_valeu(self):
        eid = self._espera()
        c = self._cliente()
        self._decidir(c, eid, nome="Maria Souza", decisao="retornar", confirmo_retorno="1")
        with self.assertLogs("portal_cliente.link_espera", "INFO") as log:
            r = self._decidir(c, eid, nome="Outra Pessoa", decisao="aguardar_15")
        self.assertIn("recusada", log.output[0])
        self._confere_nao_registrada(c, eid, r)
        self.assertEqual(self._estado(eid)["decisao_por"], "Maria Souza")

    def test_resposta_com_a_espera_encerrada_na_hora_avisa_que_nao_valeu(self):
        eid = self._espera()
        self._parada_entregue(eid)
        c = self._cliente()
        with mock.patch.object(ch, "em_segundo_plano", lambda fn, *a, **k: None), \
                self.assertLogs("portal_cliente.link_espera", "INFO") as log:
            r = self._decidir(c, eid, nome="Maria Souza", decisao="aguardar_15")
        self.assertIn("BAIXA", log.output[0])
        self._confere_nao_registrada(c, eid, r)

    def test_resposta_que_perde_a_corrida_no_decidir_avisa_que_nao_valeu(self):
        eid = self._espera()
        c = self._cliente()
        with mock.patch.object(ec, "decidir", side_effect=ec.ErroEspera("ja decidida")), \
                self.assertLogs("portal_cliente.link_espera", "INFO") as log:
            r = self._decidir(c, eid, nome="Maria Souza", decisao="aguardar_15")
        self.assertIn("ja decidida", log.output[0])
        self.assertEqual(self.comunicados, [])
        ec.decidir(self.conn, eid, "RESOLVIDO", "Logistica", "PAINEL")   # quem ganhou a corrida
        self._confere_nao_registrada(c, eid, r)

    def test_texto_escrito_com_outro_botao_volta_400_e_nao_grava(self):
        eid = self._espera()
        c = self._cliente()
        frase = ("Você escreveu uma orientação e tocou em outro botão. Para enviar o texto, toque em "
                 "“Enviar outra orientação”. Para usar o outro botão, apague o texto.")
        for decisao in ("aguardar_15", "resolvido", "retornar"):   # retornar: antes da confirmacao
            with self.assertLogs("portal_cliente.link_espera", "INFO") as log:
                r = self._decidir(c, eid, nome="Maria Souza", decisao=decisao, texto="Deixe na portaria")
            self.assertEqual(r.status_code, 400, decisao)
            pagina = r.get_data(as_text=True)
            self.assertIn(frase, pagina)
            self.assertNotIn("Confirmar retorno", pagina)
            self.assertIn('value="Maria Souza"', pagina)
            self.assertIn("Deixe na portaria</textarea>", pagina)
            self.assertIn("recusada", log.output[0])
        e = self._estado(eid)
        self.assertEqual((e["estado"], e["decisao"]), ("ABERTA", None))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM esperas_cliente_decisoes").fetchone()[0], 0)
        self.assertEqual(self.comunicados, [])

    def test_espera_ja_encerrada_pela_rotina_no_meio_nao_agenda_segunda_linha(self):
        # N7: a rotina encerrou (e mandou a linha) entre a leitura do link e o encerrar dele
        eid = self._espera()
        self._parada_entregue(eid)
        fundo = []
        real = ec.motivo_encerramento

        def rotina_encerra_antes(conn, e, *a):
            fim = real(conn, e, *a)
            ec.encerrar(self.conn, eid, fim)
            return fim

        with mock.patch.object(ec, "motivo_encerramento", side_effect=rotina_encerra_antes), \
                mock.patch.object(ch, "em_segundo_plano", lambda fn, *a, **k: fundo.append(fn.__name__)):
            r = self._decidir(self._cliente(), eid, nome="Maria Souza", decisao="aguardar_15")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(fundo, [])
        self.assertEqual(self._estado(eid)["encerrada_motivo"], "BAIXA")

    def test_espera_vencida_nao_aceita_decisao_e_diz_sem_decisao(self):
        # N2: aberta ha mais de 12 h (o agora do nucleo e AGORA_NUCLEO)
        eid = self._espera()
        self.conn.execute("UPDATE esperas_cliente SET criado_em = '2026-12-17 22:00:00' WHERE id = ?", (eid,))
        self.conn.commit()
        c = self._cliente()
        with mock.patch.object(ch, "em_segundo_plano", lambda fn, *a, **k: None), \
                self.assertLogs("portal_cliente.link_espera", "INFO"):
            r = self._decidir(c, eid, nome="Maria Souza", decisao="aguardar_15")
        self.assertEqual(r.status_code, 303)
        e = self._estado(eid)
        self.assertEqual((e["estado"], e["encerrada_motivo"], e["decisao"]), ("ENCERRADA", "EXPIRADA", None))
        self.assertEqual(self.comunicados, [])
        self.assertIn("Esta espera foi encerrada sem decisão.", c.get(self._url(eid)).get_data(as_text=True))

    def test_chamado_resolvido_tem_frase_neutra(self):
        # N8: quem resolveu pode ter sido o proprio motorista
        eid = self._espera()
        ec.encerrar(self.conn, eid, "CHAMADO_RESOLVIDO")
        pagina = self._cliente().get(self._url(eid)).get_data(as_text=True)
        self.assertIn("Esta espera foi encerrada: a situação foi resolvida.", pagina)
        self.assertNotIn("Fresh Log já resolveu", pagina)

    def test_resposta_do_assistente_aparece_com_o_texto_e_o_motivo_do_fim(self):
        eid = self._espera(motivo="duvida")
        ec.decidir(self.conn, eid, "RESPOSTA", "Maria Souza", "WHATSAPP", texto="Pode sim")
        ec.encerrar(self.conn, eid, "RESPONDIDA")
        c = self._cliente()
        pagina = c.get(self._url(eid)).get_data(as_text=True)
        self.assertIn("Resposta do embarcador (Pode sim).", pagina)
        self.assertIn("A dúvida do motorista foi respondida.", pagina)
        outra = self._espera()
        ec.encerrar(self.conn, outra, "SEGUIU_SEM_RESPOSTA")
        self.assertIn("O motorista seguiu a rota. A logística combina a nova entrega.",
                      c.get(self._url(outra)).get_data(as_text=True))

    def test_token_invalido_404_em_todas_as_rotas(self):
        c = self._cliente()
        for r in (c.get("/espera/lixo"), c.post("/espera/lixo/decidir", data={}), c.get("/espera/lixo/foto/a.jpg")):
            self.assertEqual(r.status_code, 404)
        self.assertIn("Link inválido ou vencido", c.get("/espera/lixo").get_data(as_text=True))
        self.assertEqual(self._cliente().get(self._url(99999)).status_code, 404)


class RotaLivreNoAppReal(unittest.TestCase):
    """Os 3 endpoints da espera passam pelo before_request do app real (troca de PIN pendente, sem login)."""

    @classmethod
    def setUpClass(cls):
        real_open = builtins.open

        def abrir(arq, *a, **k):  # worktree sem config.yaml (segredo): so o import do app ve um de teste
            if str(arq).endswith("config.yaml") and not Path(arq).exists():
                return io.StringIO("portal_cliente: {secret_key: teste-teste-teste-teste-teste-teste-1234}")
            return real_open(arq, *a, **k)

        try:
            with mock.patch.object(builtins, "open", abrir):
                import app as portal
        except ModuleNotFoundError as e:
            nome = (e.name or "").split(".")[0]
            if not nome or (_RAIZ / nome).exists() or (_RAIZ / f"{nome}.py").exists() or (_AQUI / f"{nome}.py").exists():
                raise
            raise unittest.SkipTest(f"app do portal nao importa neste ambiente (falta {e.name})")
        cls.portal = portal

    def setUp(self):
        import auth_cliente
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "dados.db"
        self.fundo = []   # salvaguarda: nada sai em segundo plano pelo app real
        for p in (mock.patch.object(auth_cliente, "DB_PATH", db), mock.patch.object(ch, "DB_PATH", db),
                  mock.patch.object(ch, "PASTA_ANEXOS", Path(tmp.name) / "chamados"),
                  mock.patch.object(ch, "em_segundo_plano", lambda fn, *a, **k: self.fundo.append(fn))):
            p.start()
            self.addCleanup(p.stop)
        conn = ch.conectar()
        self.addCleanup(conn.close)
        ec.garantir_tabelas(conn)
        agora = ec._txt(datetime.now())
        conn.execute("INSERT INTO esperas_cliente (codigos, motivo, origem, inicio_em, ciclo_em, criado_em, atualizado_em) "
                     "VALUES ('PS-1', 'nota', 'MOTORISTA', ?, ?, ?, ?)", (agora, agora, agora, agora))
        conn.commit()
        c = auth_cliente.conectar()
        c.execute("CREATE TABLE interno (cnpj_embarcador TEXT, sender_id INTEGER, nome_remetente TEXT, "
                  "apelido TEXT, email TEXT)")
        c.execute("INSERT INTO interno VALUES (?, 100, 'LOJA', NULL, 'a@b.c')", (CNPJ,))
        c.commit()
        conta = auth_cliente.definir_pin(c, CNPJ, "135790", trocar_pin=True)
        c.close()
        self.cli = self.portal.app.test_client()
        with self.cli.session_transaction(base_url=HTTPS) as s:
            s["cnpj"], s["v"] = CNPJ, auth_cliente.versao_conta(conta)
        self.token = link_espera.gerar(1, self.portal._SECRET)

    def _confere(self, cli):
        self.assertEqual(cli.get(f"/espera/{self.token}", base_url=HTTPS).status_code, 200)
        # nome vazio: a propria pagina responde 400 (sem gravar nem comunicar), nunca 302
        r = cli.post(f"/espera/{self.token}/decidir", data={"nome": "", "decisao": "aguardar_15"}, base_url=HTTPS)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(cli.get(f"/espera/{self.token}/foto/nao-existe.jpg", base_url=HTTPS).status_code, 404)
        self.assertEqual(self.fundo, [])

    def test_endpoints_abrem_com_troca_de_pin_pendente(self):
        self.assertEqual(self.cli.get("/", base_url=HTTPS).status_code, 302)   # a trava da troca vale
        self._confere(self.cli)

    def test_endpoints_abrem_sem_sessao(self):
        self._confere(self.portal.app.test_client())


if __name__ == "__main__":
    unittest.main()

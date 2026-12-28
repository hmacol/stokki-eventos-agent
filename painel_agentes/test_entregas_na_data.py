# -*- coding: utf-8 -*-
"""
Tela "Entregas na data" (agente de logistica): lista de risco, correcao da data, clientes
sensiveis e a ficha do pedido em /consulta/pedido.

    py -3.11 -m unittest test_entregas_na_data   (de dentro de painel_agentes/)
"""
import builtins
import html as html_lib
import importlib.util
import io
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

CONFIG = {"painel_agentes": {"usuario": "u", "senha": "s"}}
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

import acesso_telas  # noqa: E402
import contadores_menu  # noqa: E402
import entregas_na_data  # noqa: E402
import menu_fixadas  # noqa: E402
import notificar_whatsapp  # noqa: E402
import retornos  # noqa: E402
from agente_logistica import banco, datas, sensiveis  # noqa: E402
from nucleo import banco as nucleo_banco  # noqa: E402
from vigia import banco as vigia_banco  # noqa: E402

TELA = "/entregas-na-data"
API = "/api/entregas-na-data"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        for p in (mock.patch.object(entregas_na_data, "caminho_banco", return_value=self.db),
                  mock.patch.object(menu_fixadas, "DB_PATH", self.db),
                  mock.patch.object(acesso_telas, "DB_PATH", self.db),
                  mock.patch.object(painel_agentes, "_carregar_config", return_value=CONFIG),
                  # "hoje" da correcao: a data aceita tem intervalo e o teste nao pode vencer
                  mock.patch.object(datas, "datetime", mock.Mock(now=lambda: datetime(2026, 11, 20, 12, 0))),
                  # "hoje" do corte dos atrasados antigos: os pedidos do teste sao de novembro
                  mock.patch.object(entregas_na_data, "_hoje", return_value=date(2026, 11, 20))):
            p.start()
            self.addCleanup(p.stop)
        painel_agentes.app.config["TESTING"] = True
        self._semear()

    def _semear(self):
        self._situacao("PS-N1", "NO_PRAZO", "2026-11-21")
        self._situacao("PS-R1", "EM_RISCO", "2026-11-22", motivo="sem rota para 22/11", planejado_para="2026-11-21",
                       falta="entrar em rascunho ou rota", falta_ate="2026-11-21 22:30:00",
                       status_stokki="Separating")
        self._situacao("PS-R2", "EM_RISCO", "2026-11-23", regiao="Santos", embarcador_nome="Emb Bravo",
                       falta="entregar o pedido", falta_ate="2026-11-23 23:59:00")
        self._situacao("PS-VIP", "EM_RISCO", "2026-11-25", sensivel=1, status_stokki=None)
        self._situacao("PS-A", "ATRASADO", "2026-11-19", motivo="data devida 19/11 passou sem entrega",
                       destinatario_nome="<script>alert(1)</script>")
        self._situacao("PS-S", "SEM_DATA", None, motivo="Aguardando o cliente informar a data")
        conn = self.conn()
        sensiveis.sugerir(conn, sensiveis.DESTINATARIO, "11222333000144", "Mercado Sugerido", "CHAMADO", "PS-R1")
        self.sug_id = sensiveis.listar_sugestoes(conn)[0]["id"]

    def _situacao(self, base, situacao, vigente, **extra):
        campos = {"codigo_base": base, "codigo_ativo": base, "situacao": situacao, "data_vigente": vigente,
                  "motivo": "motivo", "embarcador_nome": "Emb Alfa", "destinatario_nome": "Padaria",
                  "regiao": "Grande SP", "status_stokki": "Waiting for Carrier",
                  "desde": "2026-11-20 10:00:00", "atualizado_em": "2026-11-20 10:00:00", **extra}
        conn = self.conn()
        conn.execute(f"INSERT INTO agente_situacoes ({', '.join(campos)}) VALUES ({', '.join('?' for _ in campos)})",
                     tuple(campos.values()))
        conn.execute("INSERT INTO agente_datas_devidas (codigo_base, data_original, data_vigente, fonte, criado_em, "
                     "atualizado_em) VALUES (?, ?, ?, ?, '2026-11-01 00:00:00', '2026-11-01 00:00:00')",
                     (base, vigente, vigente, "CLIENTE" if vigente else "SEM_DATA"))
        conn.commit()

    def _limpar(self):
        conn = self.conn()
        conn.execute("DELETE FROM agente_situacoes")
        conn.commit()

    def conn(self):
        c = banco.conectar(self.db)
        self.addCleanup(c.close)
        return c

    def cliente(self, nivel):
        cl = painel_agentes.app.test_client()
        with cl.session_transaction() as s:
            s["nivel_acesso"] = nivel
            s["usuario"] = "maria"
        return cl

    def get(self, caminho, nivel="total"):
        return self.cliente(nivel).get(caminho)

    def html(self, caminho=TELA, nivel="total"):
        r = self.get(caminho, nivel)
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def post(self, caminho, nivel, corpo, origem="http://localhost"):
        return self.cliente(nivel).post(caminho, json=corpo, headers={"Origin": origem})

    @staticmethod
    def linha(html, codigo):
        """Texto visivel da linha do pedido na tabela."""
        corpo = re.search(rf'<tr data-pedido="{codigo}".*?</tr>', html, re.S).group(0)
        return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", corpo)).split())

    @staticmethod
    def pedidos(html):
        return re.findall(r'<tr data-pedido="([^"]+)"', html)


class TestPagina(Base):
    def test_pagina_abre_para_quem_ve(self):
        for nivel in ("total", "operador", "logistica", "atendimento", "leitura"):
            for aba in ("", "?aba=sensiveis"):
                self.assertEqual(self.get(TELA + aba, nivel).status_code, 200)

    def test_galpao_nao_ve(self):
        self.assertIn(self.get(TELA, "galpao").status_code, (302, 403))

    def test_lista_mostra_atrasado_antes_e_estrela_do_sensivel(self):
        html = self.html(nivel="logistica")
        self.assertEqual(self.pedidos(html), ["PS-A", "PS-VIP", "PS-R1", "PS-R2"])
        self.assertIn("★", self.linha(html, "PS-VIP"))
        self.assertNotIn("★", self.linha(html, "PS-R1"))

    def test_vazio_tem_mensagem(self):
        self._limpar()
        self.assertIn("Nenhum pedido atrasado ou em risco", self.html())

    def test_atrasado_antigo_sai_da_lista_e_do_numero_e_vai_para_a_aba_dele(self):
        self._situacao("PS-ANT", "ATRASADO", "2026-10-20", motivo="data devida 20/10 passou sem entrega")
        html = self.html()
        self.assertEqual(self.pedidos(html), ["PS-A", "PS-VIP", "PS-R1", "PS-R2"])
        self.assertIn('<div class="rotulo">Atrasados</div><div class="numeros">1</div>', html)
        self.assertIn("Atrasados antigos (1)", html)
        antigos = self.html(TELA + "?aba=antigos", nivel="leitura")
        self.assertEqual(self.pedidos(antigos), ["PS-ANT"])
        self.assertIn("há mais de 30 dias", antigos)
        self.assertIn("20/10", self.linha(antigos, "PS-ANT"))

    def test_atrasado_de_30_dias_ainda_fica_na_lista_principal(self):
        self._situacao("PS-LIMITE", "ATRASADO", "2026-10-21")
        self.assertIn("PS-LIMITE", self.pedidos(self.html()))
        self.assertEqual(self.pedidos(self.html(TELA + "?aba=antigos")), [])

    def test_aba_dos_antigos_filtra_e_ignora_o_filtro_de_situacao(self):
        self._situacao("PS-ANT", "ATRASADO", "2026-10-20")
        self._situacao("PS-ANT-SANTOS", "ATRASADO", "2026-09-01", regiao="Santos")
        casos = {"?aba=antigos": ["PS-ANT-SANTOS", "PS-ANT"], "?aba=antigos&regiao=Santos": ["PS-ANT-SANTOS"],
                 "?aba=antigos&q=ps-ant-s": ["PS-ANT-SANTOS"], "?aba=antigos&situacao=EM_RISCO": ["PS-ANT-SANTOS", "PS-ANT"]}
        for query, esperado in casos.items():
            with self.subTest(query):
                self.assertEqual(self.pedidos(self.html(TELA + query)), esperado)
        filtrada = self.html(TELA + "?aba=antigos&regiao=Santos")
        self.assertIn('name="aba" value="antigos"', filtrada)   # filtrar de novo continua na aba

    def test_aba_dos_antigos_vazia_tem_mensagem(self):
        self.assertIn("Nenhum pedido atrasado há mais de 30 dias", self.html(TELA + "?aba=antigos"))

    def test_linha_mostra_prazo_planejado_e_situacao_na_stokki(self):
        html = self.html()
        r1 = self.linha(html, "PS-R1")
        for trecho in ("Em risco", "22/11", "planejado para 21/11", "Sem rota para 22/11", "em separação",
                       "Entrar em rascunho ou rota", "até 22:30 de 21/11"):
            self.assertIn(trecho, r1)
        self.assertIn("até o fim do dia 23/11", self.linha(html, "PS-R2"))

    def test_linha_mostra_a_data_original_quando_difere_da_vigente(self):
        self.assertNotIn("original", self.linha(self.html(), "PS-R1"))
        conn = self.conn()
        conn.execute("UPDATE agente_datas_devidas SET data_original = '2026-11-20' WHERE codigo_base = 'PS-R1'")
        conn.commit()
        self.assertIn("22/11 original 20/11", self.linha(self.html(), "PS-R1"))

    def test_stokki_desconhecida_aparece_com_a_idade_do_retrato(self):
        self.assertIn("situação na Stokki desconhecida (sem retrato)", self.linha(self.html(), "PS-VIP"))
        quando = (datetime.now() - timedelta(hours=3)).strftime("%d/%m %H:%M")
        with mock.patch.object(entregas_na_data, "carregar_retrato_stokki", return_value=({}, quando)):
            html = self.html()
        self.assertIn("situação na Stokki desconhecida (retrato de há 3 h)", self.linha(html, "PS-VIP"))
        self.assertNotIn("desconhecida", self.linha(html, "PS-R1"))

    def test_sem_data_mostra_o_motivo_no_lugar_da_data(self):
        html = self.html(TELA + "?situacao=SEM_DATA")
        self.assertEqual(self.pedidos(html), ["PS-S"])
        self.assertEqual(self.linha(html, "PS-S").count("Aguardando o cliente informar a data"), 1)
        self.assertNotIn("aberto há", self.linha(html, "PS-S"))   # sem entrada guardada

    def test_sem_data_mostra_a_idade_do_pedido(self):
        conn = self.conn()
        conn.execute("UPDATE agente_datas_devidas SET entrada_em = ?",
                     ((datetime.now() - timedelta(days=3, hours=1)).strftime(banco.FMT),))
        conn.commit()
        self.assertIn("aberto há 3 dias", self.linha(self.html(TELA + "?situacao=SEM_DATA"), "PS-S"))
        self.assertNotIn("aberto há", self.linha(self.html(), "PS-R1"))

    def test_retroativo_tem_rotulo(self):
        conn = self.conn()
        conn.execute("UPDATE agente_datas_devidas SET retroativa = 1 WHERE codigo_base = 'PS-A'")
        conn.commit()
        html = self.html()
        self.assertIn("anterior ao acompanhamento", self.linha(html, "PS-A"))
        self.assertNotIn("anterior ao acompanhamento", self.linha(html, "PS-R1"))

    def test_link_do_vigia_abre_filtrado_no_pedido(self):
        conn = self.conn()
        conn.execute("UPDATE agente_situacoes SET codigo_ativo = 'PS-7-R1, PS-8' WHERE codigo_base = 'PS-R1'")
        conn.commit()
        linha = re.search(r'<tr data-pedido="PS-R1".*?</tr>', self.html(), re.S).group(0)
        link = html_lib.unescape(re.search(r'href="([^"]*)">ver no Vigia', linha).group(1))
        caminho, _, query = link.partition("?")
        self.assertEqual((caminho, parse_qs(query)), ("/vigia", {"aba": ["abertos"], "busca": ["PS-7-R1, PS-8"]}))

    def test_campos_de_data_tem_limites(self):
        html = self.html()
        self.assertRegex(html, r'<input type="date" id="f-data"[^>]* min="2020-01-01"')
        self.assertRegex(html, r'<input type="date" id="d-data"[^>]* min="2026-09-21" max="2027-11-20"')

    def test_filtros(self):
        casos = {"?situacao=NO_PRAZO": ["PS-N1"], "?regiao=Santos": ["PS-R2"], "?embarcador=bravo": ["PS-R2"],
                 "?data=2026-11-22": ["PS-R1"], "?q=ps-vip": ["PS-VIP"], "?so_sensiveis=1": ["PS-VIP"],
                 "?so_sensiveis=0": ["PS-A", "PS-VIP", "PS-R1", "PS-R2"],
                 "?situacao=INVENTADA": ["PS-A", "PS-VIP", "PS-R1", "PS-R2"]}
        for query, esperado in casos.items():
            with self.subTest(query):
                self.assertEqual(self.pedidos(self.html(TELA + query)), esperado)

    def test_sigla_interna_nao_aparece_e_dado_sai_escapado(self):
        html = self.html()
        texto = re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", html, flags=re.S)
        for sigla in ("EM_RISCO", "NO_PRAZO", "SEM_DATA", "Separating"):
            self.assertNotIn(sigla, texto)
        self.assertNotIn("<script>alert(1)", html)
        self.assertIn("&lt;script&gt;alert(1)", html)

    def test_indicador(self):
        self.assertIn("sem pedidos na janela", self.html())
        ontem = (date.today() - timedelta(days=1)).isoformat()
        conn = self.conn()
        for base, na_data in (("PS-E1", 1), ("PS-E2", 0)):
            conn.execute("INSERT INTO agente_datas_devidas (codigo_base, data_original, data_vigente, fonte, criado_em, "
                         "atualizado_em) VALUES (?, ?, ?, 'CLIENTE', '', '')", (base, ontem, ontem))
            conn.execute("INSERT INTO agente_desfechos (codigo_base, desfecho, na_data_original, na_data_vigente, "
                         "fechado_em) VALUES (?, 'ENTREGUE', ?, 1, '')", (base, na_data))
        conn.commit()
        html = self.html()
        self.assertIn("50%", html)
        self.assertIn("100%", html)
        conn.execute("UPDATE agente_datas_devidas SET data_original = '2020-01-02' WHERE codigo_base = 'PS-E2'")
        conn.commit()
        texto = " ".join(re.sub(r"<[^>]+>", "", self.html()).split())
        self.assertIn("100% na data original (1 pedido) · 100% contando as mudanças de data (2 pedidos)", texto)
        conn.execute("UPDATE agente_datas_devidas SET data_original = '2020-01-02' WHERE codigo_base = 'PS-E1'")
        conn.commit()
        texto = " ".join(re.sub(r"<[^>]+>", "", self.html()).split())
        self.assertIn("sem pedidos na janela pela data original · 100% contando as mudanças de data (2 pedidos)", texto)

    def test_botoes_so_para_quem_pode(self):
        self.assertIn('data-corrigir="', self.html(nivel="logistica"))
        for nivel in ("atendimento", "leitura"):
            self.assertNotIn('data-corrigir="', self.html(nivel=nivel))
        self.assertIn('id="form-marcar"', self.html(TELA + "?aba=sensiveis", "atendimento"))
        leitura = self.html(TELA + "?aba=sensiveis", "leitura")
        self.assertIn("Mercado Sugerido", leitura)
        self.assertNotIn('id="form-marcar"', leitura)
        self.assertNotIn('data-decidir="', leitura)


class TestCorrigirData(Base):
    URL = API + "/data-devida/PS-R1"

    def test_corrigir_data_grava_quem_e_o_motivo(self):
        r = self.post(self.URL, "logistica", {"data": "2026-11-25", "motivo": "cliente pediu"})
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "mudou": True}))
        h = datas.historico(self.conn(), "PS-R1")[0]
        self.assertEqual((h["motivo"], h["para"], h["observacao"], h["por"]),
                         ("CORRECAO_MANUAL", "2026-11-25", "cliente pediu", "maria"))
        # a situacao so e refeita na proxima apuracao, mas a data nova ja aparece
        linha = self.linha(self.html(), "PS-R1")
        self.assertIn("25/11", linha)
        self.assertIn("situação muda na próxima apuração", linha)

    def test_mesma_data_avisa_que_nada_mudou(self):
        r = self.post(self.URL, "logistica", {"data": "2026-11-22", "motivo": "x"})
        self.assertEqual((r.status_code, r.get_json()), (200, {
            "ok": True, "mudou": False, "mensagem": "A data devida já era essa; nada mudou."}))
        self.assertEqual(datas.historico(self.conn(), "PS-R1"), [])

    def test_data_implausivel_e_recusada(self):
        r = self.post(self.URL, "logistica", {"data": "0026-11-25", "motivo": "x"})
        self.assertEqual((r.status_code, r.get_json()["erro"]),
                         (400, "Data fora do intervalo aceito (de 21/09/2026 a 20/11/2027)."))
        self.assertEqual(datas.historico(self.conn(), "PS-R1"), [])
        self.assertIn("22/11", self.linha(self.html(), "PS-R1"))

    def test_pedido_encerrado_nao_e_corrigido(self):
        conn = self.conn()
        conn.execute("INSERT INTO agente_desfechos (codigo_base, desfecho, fechado_em) "
                     "VALUES ('PS-R1', 'ENTREGUE', '2026-11-20 14:30:00')")
        conn.commit()
        for data in ("2026-11-25", "2026-11-22"):   # data nova e a mesma data
            r = self.post(self.URL, "logistica", {"data": data, "motivo": "x"})
            self.assertEqual(r.status_code, 400)
            self.assertIn("já foi encerrado", r.get_json()["erro"])
        self.assertEqual(datas.historico(self.conn(), "PS-R1"), [])

    def test_corrigir_sem_motivo_da_400(self):
        r = self.post(self.URL, "logistica", {"data": "2026-11-25", "motivo": ""})
        self.assertEqual(r.status_code, 400)
        self.assertIn("motivo", r.get_json()["erro"])

    def test_entrada_invalida_da_400_com_o_motivo(self):
        for corpo in ({"data": "2026-02-30", "motivo": "x"}, {"data": "25/11/2026", "motivo": "x"}, {"motivo": "x"},
                      {"data": 5, "motivo": "x"}, {"data": "2026-11-25", "motivo": 5}, [], None):
            with self.subTest(corpo):
                r = self.post(self.URL, "logistica", corpo)
                self.assertEqual(r.status_code, 400)
                self.assertTrue(r.get_json()["erro"])
        r = self.cliente("logistica").post(self.URL, data="{quebrado", headers={"Origin": "http://localhost"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.post(API + "/data-devida/PS-NAOTEM", "logistica",
                                   {"data": "2026-11-25", "motivo": "x"}).status_code, 400)
        self.assertEqual(datas.historico(self.conn(), "PS-R1"), [])

    def test_atendimento_e_leitura_nao_corrigem_data(self):
        for nivel in ("atendimento", "leitura"):
            self.assertIn(self.post(self.URL, nivel, {"data": "2026-11-25", "motivo": "x"}).status_code, (302, 403))
        self.assertEqual(datas.historico(self.conn(), "PS-R1"), [])


class TestSensiveis(Base):
    MARCA = {"tipo": "DESTINATARIO", "documento": "123", "nome": "X", "motivo": "m"}

    def test_leitura_nao_mexe_em_sensivel(self):
        for caminho, corpo in (("/sensiveis", self.MARCA), ("/sensiveis/1/desmarcar", {}),
                               (f"/sugestoes/{self.sug_id}", {"aceitar": True})):
            self.assertIn(self.post(API + caminho, "leitura", corpo).status_code, (302, 403))
        self.assertEqual(sensiveis.listar(self.conn()), [])

    def test_marcar_e_desmarcar(self):
        self.assertEqual(self.post(API + "/sensiveis", "atendimento", self.MARCA).status_code, 200)
        marca = sensiveis.listar(self.conn())[0]
        self.assertEqual((marca["nome"], marca["motivo"], marca["marcado_por"]), ("X", "m", "maria"))
        self.assertIn(f'data-desmarcar="{marca["id"]}"', self.html(TELA + "?aba=sensiveis"))
        url = f"{API}/sensiveis/{marca['id']}/desmarcar"
        self.assertEqual(self.post(url, "atendimento", {}).status_code, 200)
        self.assertEqual(sensiveis.listar(self.conn()), [])
        r = self.post(url, "atendimento", {})
        self.assertEqual(r.status_code, 404)
        self.assertTrue(r.get_json()["erro"])

    def test_marca_invalida_da_400_com_o_motivo(self):
        for troca in ({"tipo": "OUTRO"}, {"documento": "abc"}, {"motivo": " "}, {"nome": {}}, {"tipo": []}):
            with self.subTest(troca):
                r = self.post(API + "/sensiveis", "total", {**self.MARCA, **troca})
                self.assertEqual(r.status_code, 400)
                self.assertTrue(r.get_json()["erro"])
        self.assertEqual(self.post(API + "/sensiveis", "total", None).status_code, 400)

    def test_dispensar_e_nao_decide_duas_vezes(self):
        url = f"{API}/sugestoes/{self.sug_id}"
        self.assertEqual(self.post(url, "atendimento", {"aceitar": "false"}).status_code, 400)
        self.assertEqual(self.post(url, "atendimento", {"aceitar": False}).status_code, 200)
        self.assertEqual(sensiveis.listar(self.conn()), [])
        r = self.post(url, "atendimento", {"aceitar": True})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["erro"])

    def test_aceitar_marca_o_cliente(self):
        r = self.post(f"{API}/sugestoes/{self.sug_id}", "atendimento", {"aceitar": True, "motivo": ""})
        self.assertEqual(r.status_code, 200)
        marca = sensiveis.listar(self.conn())[0]
        self.assertEqual((marca["nome"], marca["motivo"]), ("Mercado Sugerido", "abriu chamado"))

    def test_post_de_outra_origem_e_barrado(self):
        for caminho in ("/sensiveis", "/sensiveis/1/desmarcar", "/sugestoes/1", "/data-devida/PS-R1"):
            self.assertEqual(self.post(API + caminho, "total", {}, origem="http://outro").status_code, 403)


class TestFicha(Base):
    """A ficha no topo de /consulta/pedido. Codigos PS-<numero>: "PS-R1" e lido como a reentrega 1 de "PS"."""
    URL = "/consulta/pedido/PS-501"

    def setUp(self):
        super().setUp()
        for alvo in (nucleo_banco, retornos):
            p = mock.patch.object(alvo, "DB_PATH", self.db)
            p.start()
            self.addCleanup(p.stop)
        self._situacao("PS-501", "EM_RISCO", "2026-11-22", motivo="sem rota para 22/11", status_stokki="Separating",
                       falta="entrar em rascunho ou rota", falta_ate="2026-11-21 22:30:00")
        self._situacao("PS-502", "SEM_DATA", None, motivo="Área não atendida")
        conn = nucleo_banco.conectar(self.db)
        for codigo in ("PS-501", "PS-503"):   # PS-502 o nucleo nao tem; PS-503 o agente ainda nao viu
            conn.execute("INSERT INTO nucleo_pedidos (codigo, status, destinatario_nome) VALUES (?, 'ABERTO', 'Padaria')",
                         (codigo,))
        conn.commit()
        conn.close()

    def texto(self, caminho=URL, nivel="logistica"):
        """Texto visivel da pagina."""
        html = re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", self.html(caminho, nivel), flags=re.S)
        return " ".join(html_lib.unescape(html).split())

    def test_consulta_do_pedido_mostra_a_data_devida(self):
        html = self.get(self.URL, "logistica").get_data(as_text=True)
        self.assertIn("Data devida", html)
        self.assertIn("Corrigir data devida", html)
        self.assertIn('data-corrigir="PS-501" data-vigente="2026-11-22"', html)
        self.assertRegex(html, r'<input type="date" id="d-data"[^>]* min="2026-09-21" max="2027-11-20"')
        texto = self.texto()
        for trecho in ("22/11", "Em risco", "Sem rota para 22/11", "Entrar em rascunho ou rota", "até 22:30 de 21/11"):
            self.assertIn(trecho, texto)

    def test_leitura_ve_a_ficha_sem_o_botao(self):
        for nivel in ("leitura", "atendimento"):
            html = self.get(self.URL, nivel).get_data(as_text=True)
            self.assertIn("Data devida", html)
            self.assertNotIn("Corrigir data devida", html)

    def test_ficha_com_erro_nao_derruba_a_consulta(self):
        with mock.patch("agente_logistica.ficha.montar", side_effect=RuntimeError("x")), \
                self.assertLogs("painel_agentes_app", "ERROR"):
            r = self.get(self.URL, "logistica")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("Data devida", r.get_data(as_text=True))

    def test_pedido_ainda_nao_apurado(self):
        texto = self.texto("/consulta/pedido/PS-503")
        self.assertIn("Este pedido ainda não foi apurado.", texto)
        self.assertNotIn("Corrigir data devida", texto)

    def test_pedido_que_o_nucleo_nao_tem_abre_so_com_a_ficha(self):
        texto = self.texto("/consulta/pedido/PS-502")
        self.assertIn("Área não atendida", texto)
        self.assertNotIn("passagem(ns)", texto)
        self.assertEqual(self.get("/consulta/pedido/PS-999999", "logistica").status_code, 404)

    def test_correcao_aparece_no_historico_com_quem_e_por_que(self):
        r = self.post(API + "/data-devida/PS-501", "logistica", {"data": "2026-11-25", "motivo": "<b>pediu</b>"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("<b>pediu</b>", self.html(self.URL))
        texto = self.texto()
        for trecho in ("25/11", "de 22/11 para 25/11", "Corrigida pela equipe", "maria", "<b>pediu</b>",
                       "muda na próxima apuração"):
            self.assertIn(trecho, texto)

    def test_sem_data_corrigida_a_mao_mostra_a_data_e_nao_o_motivo(self):
        self.post(API + "/data-devida/PS-502", "logistica", {"data": "2026-11-25", "motivo": "combinado"})
        f = entregas_na_data.ficha_da_tela("PS-502", nivel="logistica", telas=None)
        self.assertEqual((f["data"]["vigente"], f["data"]["sem_data"]), ("25/11", ""))

    def test_blocos_em_frases_sem_sigla_interna(self):
        conn = self.conn()
        vigia_banco.garantir_esquema(conn)
        conn.execute("INSERT INTO vigia_stokki_abertos (codigo, status_stokki, primeira_vez_em, ultima_vez_em) "
                     "VALUES ('PS-501', 'On hold', 'x', 'x')")
        conn.execute("INSERT INTO vigia_pedidos (codigo, estado, desde, vence_em, vencido, visto_em) VALUES "
                     "('PS-501', 'NO_POOL', '2026-11-19 09:00:00', '2026-11-20 18:00:00', 1, 'x')")
        conn.execute("CREATE TABLE portal_chamados (id INTEGER PRIMARY KEY, assunto TEXT, pedido_ref TEXT, status TEXT, "
                     "criado_em TEXT)")
        conn.execute("INSERT INTO portal_chamados VALUES (7, 'Cadê?', '#PS-501', 'NA_FILA', '2026-11-19 10:00:00')")
        conn.execute("CREATE TABLE tratativas_pedido (id INTEGER PRIMARY KEY, pedido_code TEXT, evento TEXT, "
                     "motivo_texto TEXT, texto TEXT, motorista_nome TEXT, criado_em TEXT)")
        conn.execute("INSERT INTO tratativas_pedido VALUES (1, 'PS-501', 'REENVIO_AUTOMATICO', 'Fechado', NULL, NULL, "
                     "'2026-11-19 10:00:00')")
        conn.execute("INSERT INTO tratativas_pedido VALUES (2, 'PS-501', 'EVENTO_NOVO', NULL, NULL, NULL, '')")
        conn.commit()
        texto = self.texto()
        for trecho in ("Em espera", "No pool sem rota", "prazo vencido em 20/11 18:00", "Cadê?", "Na fila",
                       "Reenvio automático", "Evento novo"):
            self.assertIn(trecho, texto)
        for sigla in ("EM_RISCO", "NO_POOL", "NA_FILA", "On hold", "REENVIO_AUTOMATICO", "None"):
            self.assertNotIn(sigla, texto)

    def test_fora_do_retrato_nao_e_apresentado_como_em_espera(self):
        conn = self.conn()
        conn.execute("UPDATE agente_datas_devidas SET em_espera_desde = '2026-11-19 10:00:00'")
        conn.commit()
        texto = self.texto()
        self.assertIn("Situação na Stokki desconhecida", texto)
        self.assertNotIn("Em espera", texto)

    # ── codigo combinado ─────────────────────────────────────────────────

    def _combinado(self):
        """PS-601 e PS-602 num servico so, cada um com a sua data devida."""
        for base, data in (("PS-601", "2026-11-24"), ("PS-602", "2026-11-27")):
            self._situacao(base, "EM_RISCO", data, codigo_ativo="PS-601, PS-602")
        conn = self.conn()
        conn.execute("INSERT INTO nucleo_pedidos (codigo, status) VALUES ('PS-601, PS-602', 'ABERTO')")
        conn.commit()

    def test_link_da_lista_abre_e_corrige_o_pedido_da_linha(self):
        self._combinado()
        linha = re.search(r'<tr data-pedido="PS-602".*?</tr>', self.html(nivel="logistica"), re.S).group(0)
        link = html_lib.unescape(re.search(r'href="([^"]*/consulta/pedido/[^"]*)"', linha).group(1))
        html = self.html(link, "logistica")
        self.assertIn('data-corrigir="PS-602" data-vigente="2026-11-27"', html)
        self.assertIn("Ficha do pedido PS-602", self.texto(link))
        self.post(API + "/data-devida/PS-602", "logistica", {"data": "2026-11-30", "motivo": "x"})
        self.assertIn('data-corrigir="PS-602" data-vigente="2026-11-30"', self.html(link, "logistica"))
        self.assertEqual(datas.historico(self.conn(), "PS-601"), [])

    def test_base_que_nao_e_do_codigo_e_ignorada(self):
        self._combinado()
        for base in ("PS-501", "", "PS-60", "x"):
            html = self.html(f"/consulta/pedido/PS-601, PS-602?base={base}", "logistica")
            self.assertIn('data-corrigir="PS-601"', html)
            self.assertNotIn('data-corrigir="PS-501"', html)
        self.assertNotIn("Ficha do pedido", self.texto())   # codigo simples: ja esta no titulo

    # ── acesso por tela ──────────────────────────────────────────────────

    def _encher(self):
        """Uma linha em cada bloco da ficha do PS-501."""
        conn = self.conn()
        vigia_banco.garantir_esquema(conn)
        amanha = (date.today() + timedelta(days=1)).isoformat()
        conn.executescript(f"""
            INSERT INTO vigia_pedidos (codigo, estado, desde, visto_em) VALUES ('PS-501', 'NO_POOL', '2026-11-19', 'x');
            CREATE TABLE portal_chamados (id INTEGER PRIMARY KEY, assunto TEXT, pedido_ref TEXT, status TEXT,
                criado_em TEXT, tipo TEXT);
            INSERT INTO portal_chamados VALUES (7, 'Assunto do cliente', 'PS-501', 'NA_FILA', '2026-11-19', 'CLIENTE');
            INSERT INTO portal_chamados VALUES (8, 'Assunto da rua', 'PS-501', 'NA_FILA', '2026-11-19', 'MOTORISTA');
            CREATE TABLE tratativas_pedido (id INTEGER PRIMARY KEY, pedido_code TEXT, evento TEXT, motivo_texto TEXT,
                texto TEXT, motorista_nome TEXT, criado_em TEXT);
            INSERT INTO tratativas_pedido VALUES (1, 'PS-501', 'REENVIO_MANUAL', NULL, NULL, NULL, '2026-11-19');
            CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, data_alvo TEXT, lote_id TEXT, nome TEXT, status TEXT,
                criado_em TEXT);
            CREATE TABLE rascunhos_parada (rascunho_id INTEGER, service_id INTEGER, codigo TEXT);
            INSERT INTO rascunhos_rota VALUES (1, '{amanha}', 'L', 'Rota Rascunhada', 'RASCUNHO', 'x');
            INSERT INTO rascunhos_parada VALUES (1, 1, 'PS-501');
            INSERT INTO clientes_sensiveis (tipo, documento, nome, motivo, marcado_por, marcado_em)
                VALUES ('DESTINATARIO', '99', 'Cliente Vip', 'm', 'p', 'x');
            UPDATE agente_situacoes SET destinatario_doc = '99' WHERE codigo_base = 'PS-501';
        """)

    # tela -> (leitores de agente_logistica.ficha, o que aparece na pagina)
    BLOCOS = {
        "entregas_na_data": (("_data_devida", "_situacao", "_desfecho", "_sensivel"),
                             ("Data devida", "Em risco", "Cliente Vip")),
        "vigia_pedidos": (("_vigia",), ("No pool sem rota",)),
        "planejamento": (("_rascunho",), ("Rota Rascunhada",)),
        "historico_tratativas": (("_tratativas",), ("Reenvio manual",)),
        "atendimento": (("_chamados",), ("Assunto do cliente", "Assunto da rua")),
    }

    def _personalizado(self, *telas):
        conn = acesso_telas.conectar()
        try:
            acesso_telas.criar(conn, "ana", "Ana", "leitura", "segredo1", "chefe", set(), acesso_telas.EQUIPES[0])
            conn.execute("UPDATE painel_usuarios SET trocar_senha = 0")
            conn.commit()
            acesso_telas.salvar(conn, "ana", list(telas), "chefe")
        finally:
            conn.close()
        cl = painel_agentes.app.test_client()
        self.assertEqual(cl.post("/login", data={"usuario": "ana", "senha": "segredo1"}).status_code, 302)
        return cl

    def _conferir_blocos(self, cliente, ve):
        """So os blocos das telas `ve` aparecem, e os leitores dos outros nem rodam."""
        rodaram = set()
        espioes = []
        for leitores, _ in self.BLOCOS.values():
            for nome in leitores:
                def espiao(*a, _real=getattr(entregas_na_data.ficha, nome), _nome=nome):
                    rodaram.add(_nome)
                    return _real(*a)
                espioes.append(mock.patch.object(entregas_na_data.ficha, nome, espiao))
        for p in espioes:
            p.start()
        try:
            r = cliente.get(self.URL)
        finally:
            for p in espioes:
                p.stop()
        self.assertEqual(r.status_code, 200)
        html = re.sub(r"<style.*?</style>", "", r.get_data(as_text=True), flags=re.S)
        html = html[html.index('class="cabecalho-pedido"'):]   # o menu tem os nomes das telas
        for tela, (leitores, textos) in self.BLOCOS.items():
            with self.subTest(tela):
                for texto in textos:
                    (self.assertIn if tela in ve else self.assertNotIn)(texto, html)
                self.assertEqual(rodaram & set(leitores), set(leitores) if tela in ve else set())
        return html

    def test_total_ve_todos_os_blocos(self):
        self._encher()
        self.assertIn("Corrigir data devida", self._conferir_blocos(self.cliente("total"), self.BLOCOS))

    def test_leitura_nao_ve_os_chamados(self):
        self._encher()
        html = self._conferir_blocos(self.cliente("leitura"), set(self.BLOCOS) - {"atendimento"})
        self.assertNotIn("Corrigir data devida", html)

    def test_personalizado_so_com_a_consulta_nao_ve_as_outras_telas(self):
        self._encher()
        cliente = self._personalizado("consulta")
        html = self._conferir_blocos(cliente, ())
        self.assertNotIn("Corrigir data devida", html)
        self.assertNotIn("ainda não foi apurado", html)
        self.assertIn("Stokki", html)
        r = cliente.post(API + "/data-devida/PS-501", json={"data": "2026-11-25", "motivo": "x"},
                         headers={"Origin": "http://localhost"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(datas.historico(self.conn(), "PS-501"), [])
        self.assertEqual(cliente.get("/consulta/pedido/PS-502").status_code, 404)   # so o agente conhece

    def test_personalizado_com_entregas_na_data_ve_a_data_e_nao_os_chamados(self):
        self._encher()
        html = self._conferir_blocos(self._personalizado("consulta", "entregas_na_data"), {"entregas_na_data"})
        self.assertIn("Corrigir data devida", html)

    def test_niveis_da_ficha_sao_os_da_tela_de_origem(self):
        with painel_agentes.app.test_request_context():
            for tela, caminho, niveis, _ in entregas_na_data.BLOCOS_POR_TELA:
                with self.subTest(tela):
                    self.assertIn(tela, acesso_telas.PAGINAS)
                    self.assertEqual(painel_agentes.url_for(tela), caminho)
                    vista = painel_agentes.app.view_functions[tela]
                    da_rota = dict(zip(vista.__code__.co_freevars, (c.cell_contents for c in vista.__closure__)))
                    self.assertEqual(set(niveis), set(da_rota["niveis"]))
        blocos = [b for *_, bs in entregas_na_data.BLOCOS_POR_TELA for b in bs]
        self.assertEqual(sorted(blocos), sorted(entregas_na_data.ficha.BLOCOS))   # nenhum bloco fica sem dono

    # ── texto ────────────────────────────────────────────────────────────

    def test_chamado_de_motorista_aparece_como_tal(self):
        self._encher()
        secao = dict(entregas_na_data.ficha_da_tela("PS-501", nivel="total", telas=None)["secoes"])["Chamados"]
        self.assertEqual([(t, "aberto por motorista" in d) for t, d in secao],
                         [("Assunto da rua", True), ("Assunto do cliente", False)])

    def test_erro_ao_formatar_uma_secao_nao_derruba_as_outras(self):
        self._encher()
        for funcao, some in (("_secao_vigia", "No pool sem rota"), ("_ficha_data", "Data devida"),
                             ("_ficha_situacao", "Em risco")):
            def quebra(*a):
                raise ValueError("x")
            with self.subTest(funcao), mock.patch.object(entregas_na_data, funcao, quebra), \
                    self.assertLogs("painel.entregas_na_data", "ERROR"):
                texto = self.texto(nivel="total").split("PS-501", 2)[2]
                self.assertNotIn(some, texto)
                self.assertIn("Assunto do cliente", texto)

    def test_pedido_encerrado_mostra_quando_fechou_e_nao_corrige(self):
        conn = self.conn()
        conn.execute("DELETE FROM agente_situacoes WHERE codigo_base = 'PS-501'")
        conn.execute("INSERT INTO agente_desfechos (codigo_base, desfecho, fechado_em) "
                     "VALUES ('PS-501', 'CANCELADO', '2026-11-20 14:30:00')")
        conn.commit()
        html = self.html(self.URL, "total")
        self.assertIn("Cancelado em 20/11 14:30", self.texto())
        self.assertIn("Data devida", html)
        self.assertNotIn("Corrigir data devida", html)

    def test_quando_so_mostra_hora_se_o_valor_tem_hora(self):
        casos = {"2026-11-19": "19/11", "19/11/2026": "19/11", "2026-11-19 00:00:00": "19/11 00:00",
                 "2026-11-19T08:05:00": "19/11 08:05", None: "", "x": ""}
        for valor, esperado in casos.items():
            self.assertEqual(entregas_na_data._quando(valor), esperado)


class TestCaso(Base):
    """O que a equipe ve do caso: linha da lista, ficha, botao Ciente e aba das mensagens."""
    URL = "/consulta/pedido/PS-501"
    ABA = TELA + "?aba=mensagens"
    texto = TestFicha.texto

    def setUp(self):
        super().setUp()
        for alvo in (nucleo_banco, retornos):
            p = mock.patch.object(alvo, "DB_PATH", self.db)
            p.start()
            self.addCleanup(p.stop)
        self._situacao("PS-501", "EM_RISCO", "2026-11-22")

    def _por(self, tabela, **campos):
        conn = self.conn()
        cursor = conn.execute(f"INSERT INTO {tabela} ({', '.join(campos)}) VALUES ({', '.join('?' for _ in campos)})",
                              tuple(campos.values()))
        conn.commit()
        return cursor.lastrowid

    def _caso(self, base="PS-501", **extra):
        return self._por("agente_casos", **{"codigo_base": base, "trilho": "INTERNO", "situacao_abertura": "EM_RISCO",
                                            "ultima_situacao": "EM_RISCO", "aberto_em": "2026-11-20 16:14:00", **extra})

    def _diario(self, caso, texto, em="2026-11-20 16:14:00", tipo="ABERTURA", dados=None):
        self._por("agente_casos_diario", caso_id=caso, em=em, tipo=tipo, texto=texto, dados=dados)

    def _msg(self, chave, situacao, texto="@Logística\nPS-501 Padaria", motivo=None):
        return self._por("agente_mensagens", chave=chave, criada_em=datetime.now().strftime(banco.FMT), tipo="MARCO",
                         destino="LOGISTICA", texto=texto, qtd_pedidos=1, situacao=situacao, motivo=motivo)

    def _cobranca(self, caso, chave, situacao, em="2026-11-20 22:44:00"):
        mensagem = self._msg(chave, situacao) if situacao else None
        self._por("agente_cobrancas", chave=chave, rodada_em=em, qtd_pedidos=1, mensagem_id=mensagem)
        self._diario(caso, "Entrou na cobrança das 22h30 para a Logística", em, "COBRANCA",
                     f'{{"chave": "{chave}", "marco": 2, "sombra": false}}')

    def _ciente(self, caso, nivel="logistica", motivo="cliente fechado", ate=None, **kw):
        ate = (date.today() + timedelta(days=5)).isoformat() if ate is None else ate
        return self.post(f"{API}/casos/{caso}/ciente", nivel, {"motivo": motivo, "ate": ate}, **kw)

    def test_linha_mostra_o_estado_do_caso(self):
        for base in ("PS-SOM", "PS-NAO", "PS-SEMMSG", "PS-VENC", "PS-FIM"):
            self._situacao(base, "EM_RISCO", "2026-11-22")
        antiga = self._caso("PS-R1")
        self._cobranca(antiga, "A", "SOMBRA", "2026-11-19 16:00:00")   # vale a ultima cobranca
        self._cobranca(antiga, "B", "ENVIADA")
        self._cobranca(self._caso("PS-R2", ciente_ate="2026-11-25"), "C", "ENVIADA")
        self._caso("PS-VIP")
        self._cobranca(self._caso("PS-SOM"), "D", "SOMBRA")
        self._cobranca(self._caso("PS-NAO"), "E", "FALHOU")
        self._cobranca(self._caso("PS-SEMMSG"), "F", None)
        self._caso("PS-VENC", ciente_ate="2026-11-19")   # ciente vencido nao vale
        self._caso("PS-FIM", fechado_em="2026-11-20 18:00:00", fecho="VOLTOU_AO_PRAZO")
        html = self.html()
        esperado = {"PS-R1": "cobrado às 22h44 de 20/11", "PS-R2": "ciente até 25/11", "PS-VIP": "caso aberto",
                    "PS-SOM": "cobrança em sombra às 22h44 de 20/11", "PS-NAO": "cobrança não enviada às 22h44 de 20/11",
                    "PS-SEMMSG": "cobrança não enviada às 22h44 de 20/11", "PS-VENC": "caso aberto"}
        for base, texto in esperado.items():
            with self.subTest(base):
                self.assertIn(f"Em risco {texto}", self.linha(html, base))
        for base in ("PS-A", "PS-FIM"):
            for texto in ("caso aberto", "cobr", "ciente"):
                self.assertNotIn(texto, self.linha(html, base))

    def _com_dados_ruins(self, dados):
        caso = self._caso()
        self._diario(caso, "Entrou na cobrança das 22h30 para a Logística", "2026-11-20 22:44:00", "COBRANCA", dados)

    def test_diario_com_dados_ruins_nao_derruba_a_lista(self):
        for dados in (None, "", "{x"):
            with self.subTest(dados=dados):
                self.conn().execute("DELETE FROM agente_casos").connection.commit()
                self._com_dados_ruins(dados)
                self.assertIn("cobrança não enviada às 22h44 de 20/11", self.linha(self.html(), "PS-501"))

    def test_ficha_com_dados_ruins_no_diario_abre(self):
        for dados in (None, "", "{x"):
            with self.subTest(dados=dados):
                self.conn().execute("DELETE FROM agente_casos").connection.commit()
                self._com_dados_ruins(dados)
                self.assertIn("Entrou na cobrança das 22h30", self.texto())

    def test_casos_da_lista_vem_em_uma_consulta(self):
        for base in ("PS-R1", "PS-R2", "PS-VIP"):
            self._cobranca(self._caso(base), base, "ENVIADA")
        comandos = []

        def conectar():
            conn = banco.conectar(self.db)
            conn.set_trace_callback(comandos.append)
            return conn

        with mock.patch.object(entregas_na_data, "conectar", conectar):
            self.html()
        self.assertEqual(len([c for c in comandos if c.startswith("SELECT") and "agente_casos" in c]), 1)

    def test_aba_mensagens_lista_sombra_e_enviada(self):
        for nivel in ("total", "operador", "logistica", "atendimento", "leitura"):
            html = self.html(self.ABA, nivel)
            self.assertIn("ainda não compôs mensagem", html)
        self._msg("A", "SOMBRA", "@Logística 22h44\n★ PS-501 <b>Padaria</b>")
        self._msg("B", "ENVIADA")
        self._msg("C", "NAO_ENVIADA", motivo="passou da hora")
        self._msg("D", "FALHOU", motivo="gateway fora do ar")
        self._msg("E", "PENDENTE")
        html = self.html(self.ABA)
        self.assertIn("@Logística 22h44\n★ PS-501 &lt;b&gt;Padaria&lt;/b&gt;</pre>", html)
        for trecho in ("Sombra: não enviada", ">Enviada<", "Não enviada: passou da hora", "Falhou: gateway fora do ar",
                       "Aguardando envio", "Tratativas · @Logística", "1 pedido"):
            self.assertIn(trecho, html)
        visivel = re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", html, flags=re.S)
        for sigla in ("SOMBRA", "NAO_ENVIADA", "FALHOU", "PENDENTE", "LOGISTICA"):
            self.assertNotIn(sigla, visivel)
        self.assertIn('class="ativa">Mensagens do agente</a>', html)
        self.conn().execute("UPDATE agente_mensagens SET destino = 'Compras' WHERE chave = 'A'").connection.commit()
        self.assertIn("Tratativas · Compras", self.html(self.ABA))

    def test_aba_mensagens_nao_mostra_numero_de_telefone(self):
        config = {**CONFIG, "assistente_whatsapp": {"tratativas": {"grupo_id": "120363000000000001@g.us",
                                                                   "logistica": "5511900000001"}}}
        self._msg("A", "ENVIADA")
        with mock.patch.object(painel_agentes, "_carregar_config", return_value=config):
            html = self.html(self.ABA)
        self.assertIn("@Logística", html)
        self.assertIsNone(re.search(r"\d{10,}", html))

    def test_ficha_mostra_o_caso_e_o_diario(self):
        self.assertNotIn("Aberto desde", self.html(self.URL))
        velho = self._caso(fechado_em="2026-11-12 05:44:00", fecho="VOLTOU_AO_PRAZO",
                           aberto_em="2026-11-12 05:42:00")
        self._diario(velho, "Caso aberto: em risco.", "2026-11-12 05:42:00")
        caso = self._caso(trilho="INSUCESSO")
        self._diario(caso, "Caso aberto: em risco. <i>sem rota</i>")
        self._cobranca(caso, "A", "ENVIADA")
        self.assertNotIn("<i>sem rota</i>", self.html(self.URL))
        texto = self.texto()
        for trecho in ("Aberto desde 20/11 16h14", "insucesso na entrega", "<i>sem rota</i>", "20/11 22h44",
                       "1 caso anterior deste pedido (terminou: voltou ao prazo em 12/11)"):
            self.assertIn(trecho, texto)
        self.assertLess(texto.index("Entrou na cobrança das 22h30"), texto.index("<i>sem rota</i>"))  # mais novo antes
        for sigla in ("VOLTOU_AO_PRAZO", "INSUCESSO", "EM_RISCO", "COBRANCA", '"chave"'):
            self.assertNotIn(sigla, texto)

    def test_ficha_de_caso_encerrado_diz_como_terminou_sem_botao(self):
        self._caso(fechado_em="2026-11-21 09:00:00", fecho="ENTREGUE_FORA_DA_DATA")
        self.assertIn("Encerrado em 21/11 09h00: entregue fora da data", self.texto())
        self.assertNotIn('id="dlg-ciente"', self.html(self.URL))

    def test_ciente_grava_e_some_o_botao_de_quem_nao_pode(self):
        caso = self._caso()
        ate = date.today() + timedelta(days=5)
        for nivel in ("atendimento", "leitura"):
            html = self.html(self.URL, nivel)
            self.assertIn("Aberto desde", html)
            self.assertNotIn("data-ciente=", html)
            self.assertNotIn('id="dlg-ciente"', html)
            self.assertEqual(self._ciente(caso, nivel).status_code, 403)
        for nivel in ("total", "operador", "logistica"):
            self.assertIn(f'data-ciente="{caso}"', self.html(self.URL, nivel))
        r = self._ciente(caso, motivo="cliente fechado", ate=ate.isoformat())
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True}))
        linha = self.conn().execute("SELECT ciente_ate, ciente_motivo, ciente_por FROM agente_casos").fetchone()
        self.assertEqual(tuple(linha), (ate.isoformat(), "cliente fechado", "maria"))
        self.assertIn(f"Ciente até {ate:%d/%m}: cliente fechado (por maria)", self.texto())
        self.assertRegex(self.html(self.URL), r'data-ciente="\d+">Mudar</button>')

    def test_ciente_sem_motivo_devolve_400_com_a_mensagem(self):
        caso = self._caso()
        r = self._ciente(caso, motivo="  ")
        self.assertEqual((r.status_code, r.get_json()), (400, {"erro": "Informe o motivo."}))
        for ate, trecho in (("", "até quando"), ("31/12/2026", "formato"),
                            ((date.today() + timedelta(days=31)).isoformat(), "Informe uma data entre")):
            r = self._ciente(caso, ate=ate)
            self.assertEqual(r.status_code, 400)
            self.assertIn(trecho, r.get_json()["erro"])
        r = self._ciente(999)
        self.assertEqual(r.status_code, 400)
        self.assertIn("já foi encerrado", r.get_json()["erro"])
        self.assertIsNone(self.conn().execute("SELECT ciente_ate FROM agente_casos").fetchone()[0])

    def test_ciente_exige_mesma_origem(self):
        caso = self._caso()
        self.assertEqual(self._ciente(caso, origem="http://outro").status_code, 403)
        self.assertIsNone(self.conn().execute("SELECT ciente_ate FROM agente_casos").fetchone()[0])

    def test_post_do_painel_nao_chama_o_despachar(self):
        caso = self._caso()
        self._msg("A", "PENDENTE")
        with mock.patch.object(notificar_whatsapp, "despachar") as despachar:
            self.assertEqual(self._ciente(caso).status_code, 200)
            for caminho in (TELA, self.ABA, self.URL):
                self.html(caminho)
        despachar.assert_not_called()
        self.assertEqual(self.conn().execute("SELECT situacao FROM agente_mensagens").fetchone()[0], "PENDENTE")


class TestContador(Base):
    def test_contador_do_menu(self):
        self.assertEqual(contadores_menu._contar_entregas_na_data(), {"qtd": 4, "criticas": 2})
        niveis = contadores_menu.NIVEIS_POR_CONTADOR["entregas_na_data"]
        self.assertEqual(niveis, entregas_na_data.NIVEIS_VER)

    def test_contador_do_menu_nao_conta_atrasado_antigo(self):
        self._situacao("PS-ANT", "ATRASADO", "2026-10-20")
        self.assertEqual(contadores_menu._contar_entregas_na_data(), {"qtd": 4, "criticas": 2})

    def test_banco_sem_as_tabelas_conta_zero(self):
        with mock.patch.object(entregas_na_data, "caminho_banco", return_value=Path(self._tmp.name) / "vazio.db"), \
                self.assertLogs("painel.entregas_na_data", "WARNING"):
            self.assertEqual(contadores_menu._contar_entregas_na_data(), {"qtd": 0, "criticas": 0})


if __name__ == "__main__":
    unittest.main()

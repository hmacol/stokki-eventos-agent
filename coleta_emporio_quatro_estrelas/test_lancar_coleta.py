# -*- coding: utf-8 -*-
"""
Coleta do Emporio Quatro Estrelas pelo nucleo (Hugo, 29/11): a coleta nasce em
nucleo_pedidos SEM servico e a materializacao (mesmo caminho dos pedidos) cria o
servico na Vuupt; a rota com o motorista da vez continua saindo na hora.
Vuupt falsa, banco temporario, sem rede. Rodar (da raiz):
    py -3.11 -m unittest discover -s coleta_emporio_quatro_estrelas -p "test_*.py" -v
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))

import fingerprint_importacao
import lancar_coleta
from nucleo import banco, pedidos

SEGUNDA = date(2026, 11, 30)
CODIGO = "COLETA QUATRO ESTRELAS 30-11-2026"


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "t.db"
        for alvo in (banco, fingerprint_importacao):
            p = mock.patch.object(alvo, "DB_PATH", self.db)
            p.start()
            self.addCleanup(p.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE rascunhos_parada (id INTEGER PRIMARY KEY, rascunho_id INTEGER NOT NULL,
                ordem INTEGER, service_id INTEGER NOT NULL, codigo TEXT, UNIQUE(rascunho_id, service_id));
        """)
        # VuuptClient de verdade, so com a rede trocada: o corpo do POST /services e o real
        self.vuupt = lancar_coleta.VuuptClient("token-de-teste")
        self.posts = []
        self.existente = None

        def criar_servico(payload):
            self.posts.append(payload)
            return {"service": {"id": 777, "code": payload["code"], "status": "not_assigned",
                                "customer_id": payload.get("customer_id")}}

        self.vuupt.criar_servico = criar_servico
        self.vuupt.buscar_servico_por_code = lambda code: self.existente

    def _linha(self):
        return pedidos.buscar_pedido(CODIGO, conn=self.conn)


class CodigoDaColeta(unittest.TestCase):
    def test_codigo_tem_a_data_e_nao_parece_pedido(self):
        self.assertEqual(lancar_coleta.codigo_da_coleta(SEGUNDA), CODIGO)
        # fora do padrao de codigo de pedido (PS-123): as rotinas de pedido seguem ignorando a coleta
        from nucleo.sincronizar_servicos_vuupt import _RE_CODIGO_PEDIDO
        self.assertIsNone(_RE_CODIGO_PEDIDO.match(CODIGO))


class CriarServicoPeloNucleo(_Base):
    def test_nasce_no_nucleo_e_o_servico_sai_pela_materializacao(self):
        sid = lancar_coleta.criar_servico_pelo_nucleo(self.vuupt, SEGUNDA, {}, self.conn)

        self.assertEqual(sid, 777)
        # o que vai pra Vuupt e o mesmo de sempre, so o codigo ganhou a data (sem objeto customer vazio)
        self.assertEqual(self.posts, [{"title": "COLETA QUATRO ESTRELAS", "code": CODIGO, "type": "pickup",
                                       "customer_id": lancar_coleta.CUSTOMER_ID_COLETA}])
        linha = self._linha()
        self.assertEqual(linha["vuupt_service_id"], 777)
        self.assertEqual(linha["tipo"], "pickup")
        self.assertEqual(linha["status"], banco.PEDIDO_ABERTO)
        self.assertEqual(linha["titulo"], "COLETA QUATRO ESTRELAS")

    def test_vuupt_fora_do_ar_a_coleta_fica_no_nucleo_e_o_erro_diz_o_motivo(self):
        def cai(payload):
            raise RuntimeError("Status 503: fora do ar")
        self.vuupt.criar_servico = cai

        with self.assertRaises(RuntimeError) as erro:
            lancar_coleta.criar_servico_pelo_nucleo(self.vuupt, SEGUNDA, {}, self.conn)

        self.assertIn(CODIGO, str(erro.exception))
        self.assertIn("503", str(erro.exception))
        linha = self._linha()
        self.assertIsNone(linha["vuupt_service_id"])
        self.assertEqual(linha["status"], banco.PEDIDO_ABERTO)
        self.assertTrue(pedidos.eh_sem_servico_legitimo(self.conn, CODIGO))

    def test_rodar_de_novo_depois_da_falha_cria_um_servico_so(self):
        def cai(payload):
            raise RuntimeError("Status 503: fora do ar")
        bom = self.vuupt.criar_servico
        self.vuupt.criar_servico = cai
        with self.assertRaises(RuntimeError):
            lancar_coleta.criar_servico_pelo_nucleo(self.vuupt, SEGUNDA, {}, self.conn)

        self.vuupt.criar_servico = bom
        sid = lancar_coleta.criar_servico_pelo_nucleo(self.vuupt, SEGUNDA, {}, self.conn)

        self.assertEqual(sid, 777)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM nucleo_pedidos").fetchone()[0], 1)

    def test_servico_que_ja_existe_na_vuupt_com_o_codigo_do_dia_e_adotado(self):
        self.existente = {"id": 555, "code": CODIGO, "status": "not_assigned"}

        sid = lancar_coleta.criar_servico_pelo_nucleo(self.vuupt, SEGUNDA, {}, self.conn)

        self.assertEqual(sid, 555)
        self.assertEqual(self.posts, [])
        self.assertEqual(self._linha()["vuupt_service_id"], 555)


class MainDaRotina(_Base):
    """A rotina inteira num dia util: servico pelo nucleo, rota com o motorista da vez, pedido EM_ROTA."""

    def _rodar(self, modo_teste=False, coleta_de_hoje=None):
        self.rotas = []

        def criar_rota(token, **kw):
            self.rotas.append(kw)
            return {"id": 4242}

        class _Hoje(date):
            @classmethod
            def today(cls):
                return SEGUNDA

        self.estado = {"contagem": {}}
        with mock.patch.object(lancar_coleta, "_carregar_config", return_value={"vuupt_api": {"token": "t"}}), \
                mock.patch.object(lancar_coleta, "VuuptClient", return_value=self.vuupt), \
                mock.patch.object(lancar_coleta, "_buscar_coleta_de_hoje", return_value=coleta_de_hoje), \
                mock.patch.object(lancar_coleta, "criar_rota", side_effect=criar_rota), \
                mock.patch.object(lancar_coleta, "notificar_execucao") as notificar, \
                mock.patch.object(lancar_coleta, "_carregar_estado", return_value=self.estado), \
                mock.patch.object(lancar_coleta, "_salvar_estado"), \
                mock.patch.object(lancar_coleta.feriados, "eh_dia_util", return_value=True), \
                mock.patch.object(lancar_coleta, "date", _Hoje):
            lancar_coleta.main(modo_teste=modo_teste)
        return notificar.call_args[0][0]["Coleta Empório Quatro Estrelas"]

    def test_dia_util_cria_servico_pelo_nucleo_rota_e_marca_em_rota(self):
        etapa = self._rodar()

        self.assertEqual(etapa["status"], "ok", etapa)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.rotas[0]["service_ids"], [777])
        self.assertEqual(self.rotas[0]["agent_id"], lancar_coleta.AGENT_ID_ERICK)   # segunda: so o Erick
        linha = self._linha()
        self.assertEqual(linha["status"], banco.PEDIDO_EM_ROTA)
        self.assertEqual(linha["vuupt_route_id"], 4242)
        self.assertEqual(self.estado["contagem"], {str(lancar_coleta.AGENT_ID_ERICK): 1})

    def test_modo_teste_nao_grava_nada(self):
        etapa = self._rodar(modo_teste=True)

        self.assertEqual(etapa["status"], "ok", etapa)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.rotas, [])
        self.assertIsNone(self._linha())

    def test_coleta_ja_lancada_hoje_na_vuupt_nao_duplica(self):
        etapa = self._rodar(coleta_de_hoje={"id": 1, "route_id": 2})

        self.assertEqual(etapa["status"], "ok", etapa)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.rotas, [])
        self.assertIsNone(self._linha())

    def test_falha_ao_criar_o_servico_vira_erro_e_nao_cria_rota(self):
        def cai(payload):
            raise RuntimeError("Status 503: fora do ar")
        self.vuupt.criar_servico = cai

        etapa = self._rodar()

        self.assertEqual(etapa["status"], "erro")
        self.assertIn("503", etapa["detalhe"])
        self.assertEqual(self.rotas, [])


if __name__ == "__main__":
    unittest.main()

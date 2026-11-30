# -*- coding: utf-8 -*-
"""pipeline.py --so-novos (timer de 5 min e botao Atualizar do planejamento, Hugo 30/11: "os pedidos
entram no planejamento assim que forem lancados na Stokki"): lista os abertos, importa SO quem ainda
nao passou pela importacao (fora do retrato vigia_stokki_abertos e fora do nucleo) e regrava a
situacao de todos sem tirar ninguem do retrato.

    py -3.11 -m unittest test_pipeline_so_novos -v
"""
import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pipeline
from vigia import banco as vigia_banco


def _linha(id_, status="Open", fonte="em_separacao"):
    return {"id": f'<a href="/show/{id_}">{id_}</a>', "client": "EMB QUALQUER #stkkc-500",
            "_codigo_ps": f"PS-{id_}", "_status_stokki": status, "_fonte": fonte}


def _codigos(linhas):
    return [pipeline.stokki_pedidos.extrair_codigo_ps_da_linha(l) for l in linhas]


class _ComRetrato(unittest.TestCase):
    """Retrato com o PS-1 (ja importado) e o PS-9 (aberto, fora da listagem da vez); nucleo com o PS-2."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(vigia_banco, "DB_PATH", Path(tmp.name) / "dados.db")
        p.start()
        self.addCleanup(p.stop)
        conn = vigia_banco.conectar()
        vigia_banco.registrar_listagem_stokki(
            [{"codigo": "PS-1", "status_stokki": "Open", "acao": "criado"},
             {"codigo": "PS-9", "status_stokki": "Open", "acao": "ignorado"}], completa=True, conn=conn)
        conn.close()
        p = mock.patch("nucleo.pedidos.buscar_pedido",
                       side_effect=lambda codigo: {"codigo": "PS-2"} if "PS-2" in codigo else None)
        p.start()
        self.addCleanup(p.stop)

    def _retrato(self):
        conn = vigia_banco.conectar()
        try:
            return {r["codigo"]: (r["status_stokki"], r["ultima_acao"])
                    for r in conn.execute("SELECT * FROM vigia_stokki_abertos")}
        finally:
            conn.close()


class FiltrarNovosTest(_ComRetrato):
    def test_so_passa_quem_nao_esta_no_retrato_nem_no_nucleo(self):
        linhas = [_linha(1), _linha(2), _linha(3), {"id": "sem codigo"}]
        self.assertEqual(_codigos(pipeline.filtrar_novos(linhas)), ["PS-3"])

    def test_retrato_vazio_e_nucleo_vazio_todos_sao_novos(self):
        conn = vigia_banco.conectar()
        conn.execute("DELETE FROM vigia_stokki_abertos")
        conn.commit()
        conn.close()
        self.assertEqual(_codigos(pipeline.filtrar_novos([_linha(1), _linha(3)])), ["PS-1", "PS-3"])


class MainNovosTest(_ComRetrato):
    def setUp(self):
        super().setUp()
        p = mock.patch("stokki.sessao_uso.adquirir", return_value="principal")
        self.adquirir = p.start()
        self.addCleanup(p.stop)
        p = mock.patch("stokki.sessao_uso.liberar")
        self.liberar = p.start()
        self.addCleanup(p.stop)
        for nome in ("_carregar_config", "StokkiSession"):
            p = mock.patch.object(pipeline, nome)
            p.start()
            self.addCleanup(p.stop)
        self.listagem = [_linha(1, "Waiting for Carrier", "aguardando_transportador"), _linha(2),
                         _linha(3, "Separating")]

    def _rodar(self, **kw):
        resultado = [{"codigo_ps": "#PS-3", "acao": "gravado_nucleo", "erro": None, "observacao": ""}]
        with mock.patch.object(pipeline, "coletar_abertos", return_value=(self.listagem, True)), \
             mock.patch.object(pipeline, "main", return_value=resultado) as main:
            pipeline.main_novos(**kw)
        return main

    def test_importa_so_o_novo_e_regrava_a_situacao_de_todos(self):
        main = self._rodar()

        self.assertEqual(_codigos(main.call_args.kwargs["linhas_prontas"]), ["PS-3"])
        dono = self.adquirir.call_args.args[0]
        self.assertEqual(main.call_args.kwargs["dono_trava"], dono)
        self.assertTrue(dono.startswith("pipeline-novos:"))     # por processo: timer e botao nao se misturam
        self.assertEqual(self._retrato(), {
            "PS-1": ("Waiting for Carrier", "criado"),           # situacao nova, acao da importacao mantida
            "PS-2": ("Open", None),
            "PS-3": ("Separating", "gravado_nucleo"),
            "PS-9": ("Open", "ignorado"),                        # fora da listagem: ninguem sai do retrato
        })
        self.liberar.assert_called_once_with(dono)

    def test_sem_pedido_novo_nao_importa_mas_regrava_a_situacao(self):
        self.listagem = self.listagem[:2]
        main = self._rodar()

        main.assert_not_called()
        self.assertEqual(self._retrato()["PS-1"], ("Waiting for Carrier", "criado"))

    def test_modo_teste_nao_grava_o_retrato(self):
        main = self._rodar(modo_teste=True)

        self.assertTrue(main.call_args.kwargs["modo_teste"])
        self.assertEqual(self._retrato(), {"PS-1": ("Open", "criado"), "PS-9": ("Open", "ignorado")})

    def test_stokki_ocupada_desiste_sem_listar_e_sem_erro(self):
        self.adquirir.return_value = False
        with mock.patch.object(pipeline, "coletar_abertos") as coletar, \
             mock.patch("stokki.sessao_uso.em_uso", return_value="pipeline"):
            pipeline.main_novos()
        coletar.assert_not_called()
        self.liberar.assert_not_called()
        self.assertLess(self.adquirir.call_args.kwargs["esperar_segundos"], 5 * 60)   # desiste antes do proximo timer

    def test_erro_na_importacao_solta_a_vez(self):
        with mock.patch.object(pipeline, "coletar_abertos", return_value=(self.listagem, True)), \
             mock.patch.object(pipeline, "main", side_effect=RuntimeError("Vuupt fora")):
            with self.assertRaises(RuntimeError):
                pipeline.main_novos()
        self.liberar.assert_called_once()


class MainComLinhasProntasTest(unittest.TestCase):
    """main(linhas_prontas=...): processa as linhas recebidas sem listar a Stokki nem gravar o retrato."""

    def test_processa_as_linhas_recebidas_e_devolve_os_resultados(self):
        res = {"codigo_ps": "#PS-3", "acao": "gravado_nucleo", "erro": None, "requer_revisao": False,
               "fonte_endereco": "destino", "observacao": ""}
        with contextlib.ExitStack() as pilha:
            def troca(nome, **kw):
                return pilha.enter_context(mock.patch.object(pipeline, nome, **kw))
            troca("_carregar_config", return_value={"vuupt_api": {"token": "t"}})
            for nome in ("indexar_xmls", "carregar_niveis", "carregar_horarios", "carregar_ajustes_manuais",
                         "carregar_clientes_agendamento", "CatalogoTransportadoras", "StokkiSession",
                         "VuuptClient", "alteracoes_entrega", "_liberar_parado_transportadora"):
                troca(nome)
            pilha.enter_context(mock.patch.object(pipeline.atexit, "register"))
            pilha.enter_context(mock.patch.object(pipeline.time, "sleep"))
            coletar = troca("coletar_abertos")
            retrato = troca("_registrar_retrato_vigia")
            processar = troca("processar_pedido", return_value=dict(res))
            registrar = troca("registrar_execucao")

            resultados = pipeline.main(dono_trava="pipeline-novos:1", linhas_prontas=[_linha(3)])

        coletar.assert_not_called()
        retrato.assert_not_called()
        self.assertEqual(processar.call_args.kwargs["codigo_ps"], "PS-3")
        self.assertEqual([r["acao"] for r in resultados], ["gravado_nucleo"])
        self.assertEqual(resultados[0]["fonte_coleta"], "em_separacao")
        self.assertEqual(registrar.call_args.kwargs["filtro"], "pedidos novos")


if __name__ == "__main__":
    unittest.main()

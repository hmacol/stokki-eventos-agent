# -*- coding: utf-8 -*-
"""
Pedido que ja esta em rota de outro dia fica fora do Pool e da criacao por selecionados
(regra 23 do Mudar data, Hugo 22/12): o desconto passa a ser de TODO rascunho vivo de hoje
em diante (rascunhos_rota.service_ids_em_rascunho_vivo), nao so do dia visto, e o Pool diz
quais ficaram fora (em_rota_de_outro_dia). Regra 26: o botao Incrementar tambem. Regra 27: pedido
que ja esta em rota nao entra em outra (arrastar, Criar rota, rota enviada).
Banco temporario, Vuupt e pool simulados, sem rede.

    py -3.11 -m unittest test_pool_rota_outro_dia -v   (de dentro de painel_agentes/)
"""
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import planejamento_rotas as pr  # noqa: E402
import rascunhos_rota  # noqa: E402

HOJE = date.today()
AMANHA = HOJE + timedelta(days=1)
ONTEM = HOJE - timedelta(days=1)


def _nome(dia, n=1):
    return f"Planejamento - {dia.strftime('%d/%m/%Y')} - #{n}"


def _servico(sid):
    return {"id": sid, "code": f"#PS-{sid}", "address": f"Rua {sid}, Sao Paulo - SP",
            "latitude": -23.5, "longitude": -46.6, "dimension_3": 1, "sender_id": 1}


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "dados.db"
        for p in (mock.patch.object(rascunhos_rota, "DB_PATH", self.db),
                  mock.patch("registro_dia_fixo.DB_PATH", self.db),
                  mock.patch("nucleo.banco.DB_PATH", self.db)):
            p.start()
            self.addCleanup(p.stop)
        rascunhos_rota._conectar().close()

    def _rascunho(self, dia, service_ids, status=rascunhos_rota.STATUS_RASCUNHO, n=1):
        with closing(rascunhos_rota._conectar()) as conn:
            rid = conn.execute(
                "INSERT INTO rascunhos_rota (data_alvo, lote_id, nome, start_location_base_id, start_at, status) "
                "VALUES (?, ?, ?, 1, ?, ?)",
                (dia.isoformat(), f"lote-{dia.isoformat()}", _nome(dia, n), f"{dia.isoformat()}T09:00:00Z",
                 status)).lastrowid
            for ordem, sid in enumerate(service_ids):
                conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, service_id, codigo) "
                             "VALUES (?, ?, ?, ?)", (rid, ordem, sid, f"#PS-{sid}"))
            conn.commit()
        return rid


class TestRascunhoVivoPorServiceId(_Base):
    def test_rascunho_vivo_por_service_id(self):
        r_hoje = self._rascunho(HOJE, [1, 2])
        r_amanha = self._rascunho(AMANHA, [3], status=rascunhos_rota.STATUS_ENVIADO)
        self._rascunho(ONTEM, [4])
        self._rascunho(AMANHA, [5], status=rascunhos_rota.STATUS_DESCARTADO, n=2)
        vivos = rascunhos_rota.rascunho_vivo_por_service_id(HOJE)
        self.assertEqual(vivos, {
            1: {"rascunho_id": r_hoje, "data_alvo": HOJE.isoformat(), "nome": _nome(HOJE)},
            2: {"rascunho_id": r_hoje, "data_alvo": HOJE.isoformat(), "nome": _nome(HOJE)},
            3: {"rascunho_id": r_amanha, "data_alvo": AMANHA.isoformat(), "nome": _nome(AMANHA)},
        })
        # o conjunto de sempre sai da mesma conta
        self.assertEqual(rascunhos_rota.service_ids_em_rascunho_vivo(HOJE), {1, 2, 3})
        self.assertEqual(rascunhos_rota.service_ids_em_rascunho_vivo(AMANHA), {3})


class TestPool(_Base):
    def _pool(self, data_alvo, brutos):
        patches = [
            mock.patch.object(pr, "carregar_remetentes_por_sender_id", return_value={}),
            mock.patch.object(pr, "VuuptClient"),
            mock.patch.object(pr, "listar_pool_not_assigned", return_value=brutos),
            mock.patch.object(pr.rascunhos_rota, "carregar_nf_por_codigo_pedido", return_value={}),
            mock.patch.object(pr, "carregar_niveis", return_value={}),
            mock.patch.object(pr, "carregar_horarios", return_value={}),
            mock.patch.object(pr, "carregar_ajustes_manuais", return_value={}),
            mock.patch.object(pr, "carregar_janelas_confirmadas", return_value={}),
            mock.patch("notificar_area_nao_atendida.identificar_area_nao_atendida", return_value=[]),
            mock.patch("notificar_area_nao_atendida.identificar_fora_regiao_sp", return_value=set()),
            mock.patch("dedicados.dedicados_por_servico", return_value={}),
            mock.patch("pedidos_segurados.segurados_por_servico", return_value={}),
            mock.patch("pedidos_retornando.retornando_por_servico", return_value={}),
            mock.patch.object(pr, "_datas_agendadas_confirmadas", return_value={}),
            mock.patch.object(pr, "_aviso_dia_fixo", return_value=None),
            mock.patch.object(pr, "marcar_pausados_cliente"),
            mock.patch.object(pr, "anotar_nao_carregados"),
            mock.patch.object(pr, "carregar_retrato_stokki", return_value=({}, None)),
            mock.patch.object(pr, "anotar_situacao_stokki"),
            mock.patch.object(pr, "_resumo_pedidos_agendados", return_value=[]),
            mock.patch.object(pr, "config_retiradas", return_value={"ativo": False}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return pr.buscar_pool_e_agendados(data_alvo, {"vuupt_api": {"token": "t"}, "google_maps": {"api_key": ""}})

    def test_pool_nao_mostra_pedido_em_rascunho_de_outro_dia(self):
        self._rascunho(AMANHA, [1])
        r = self._pool(HOJE, [_servico(1), _servico(2)])
        self.assertEqual([p["service_id"] for p in r["pool"]], [2])
        self.assertEqual(r["em_rota_de_outro_dia"], [
            {"service_id": 1, "codigo": "#PS-1", "data_alvo": AMANHA.isoformat(), "rota": _nome(AMANHA)}])

    def test_pool_do_proprio_dia_fica_igual(self):
        self._rascunho(HOJE, [1])
        r = self._pool(HOJE, [_servico(1), _servico(2)])
        self.assertEqual([p["service_id"] for p in r["pool"]], [2])
        self.assertEqual(r["em_rota_de_outro_dia"], [])

    def test_rascunho_de_dia_passado_nao_segura_pedido(self):
        self._rascunho(ONTEM, [3])
        r = self._pool(HOJE, [_servico(3)])
        self.assertEqual([p["service_id"] for p in r["pool"]], [3])
        self.assertEqual(r["em_rota_de_outro_dia"], [])

    def test_rascunho_descartado_nao_segura_pedido(self):
        self._rascunho(AMANHA, [3], status=rascunhos_rota.STATUS_DESCARTADO)
        r = self._pool(HOJE, [_servico(3)])
        self.assertEqual([p["service_id"] for p in r["pool"]], [3])
        self.assertEqual(r["em_rota_de_outro_dia"], [])

    def test_ordem_por_dia_e_codigo_e_so_quem_estava_no_pool_bruto(self):
        depois = HOJE + timedelta(days=2)
        self._rascunho(depois, [4])
        self._rascunho(AMANHA, [12, 3, 99])   # 99 nao esta no pool bruto (ja saiu do not_assigned)
        r = self._pool(HOJE, [_servico(4), _servico(12), _servico(3)])
        self.assertEqual(r["pool"], [])
        self.assertEqual([(x["data_alvo"], x["codigo"]) for x in r["em_rota_de_outro_dia"]],
                         [(AMANHA.isoformat(), "#PS-12"), (AMANHA.isoformat(), "#PS-3"),
                          (depois.isoformat(), "#PS-4")])


class TestRoteirizarSelecionados(_Base):
    def _rodar(self, service_ids, brutos):
        import criar_rotas_diarias
        self.roteirizar = mock.Mock(return_value=[{"sublote": [{"id": 2}], "nome": "x"}])
        patches = [
            mock.patch.object(pr, "_carregar_config", return_value={}),
            mock.patch.object(pr, "VuuptClient"),
            mock.patch.object(pr, "listar_pool_not_assigned", return_value=brutos),
            mock.patch.object(pr.rascunhos_rota, "referencia_para_rascunho_manual", return_value={"lote_id": 1}),
            mock.patch.object(pr.rascunhos_rota, "criar_lote_rascunhos"),
            mock.patch.object(criar_rotas_diarias, "roteirizar_para_rascunhos", self.roteirizar),
            mock.patch("pedidos_pausados_cliente.codigos_pausados", return_value=set()),
            mock.patch("pedidos_retornando._ativos_ou_vazio", return_value={}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return pr.roteirizar_selecionados(HOJE, service_ids)

    def test_criar_rotas_de_selecionados_pula_pedido_de_outro_dia(self):
        self._rascunho(AMANHA, [1])
        r = self._rodar([1, 2], [_servico(1), _servico(2)])
        self.assertEqual([s["id"] for s in self.roteirizar.call_args[0][0]], [2])
        self.assertEqual(r["pedidos_indisponiveis"], 1)

    def test_numeracao_continua_so_do_dia_visto(self):
        self._rascunho(AMANHA, [1], n=9)
        self._rascunho(HOJE, [5], n=2)
        self._rodar([2], [_servico(2)])
        self.assertEqual(self.roteirizar.call_args.kwargs["indice_inicial"], 3)


def _parada(sid, codigo=None):
    """Item do Pool no formato que a tela repassa (sem coordenada: o Incrementar cai no rascunho com menos pedidos)."""
    return {"service_id": sid, "codigo": f"#PS-{sid}" if codigo is None else codigo, "titulo": "",
            "endereco": f"Rua {sid}, Sao Paulo - SP", "latitude": None, "longitude": None, "sender_id": 1,
            "remetente_nome": "X", "destinatario_nome": "", "nivel_dificuldade": 1, "volume_caixas": 1,
            "horario_atendimento_inicio": "00:00", "horario_atendimento_fim": "23:59",
            "janela_inicio": None, "janela_fim": None, "janela_fonte": None}


class TestIncrementarDoPool(_Base):
    """Regra 26: o botao "Incrementar" do Pool segue a regra 23."""

    def setUp(self):
        super().setUp()
        catalogo = mock.Mock()
        catalogo.motoristas = []
        patches = [
            mock.patch.object(pr, "_carregar_config", return_value={"google_maps": {"api_key": ""}, "motoristas": {}}),
            mock.patch.object(rascunhos_rota, "adicionar_parada"),
            mock.patch.object(rascunhos_rota, "otimizar_sequencia"),
            mock.patch.object(pr, "carregar_tipos_carga_por_sender", return_value={}),
            mock.patch.object(pr, "macro_regiao_do_servico", return_value="GRANDE_SP"),
            mock.patch.object(pr, "classificar_rota_viagem", return_value=False),
            mock.patch.object(pr, "classificar_zona", return_value=None),
            mock.patch.object(pr, "obter_coordenadas", return_value=None),
            mock.patch("geocodificacao.geocodificar", return_value=None),
            mock.patch("pedidos_retornando.retornando_por_servico", return_value={}),
            mock.patch.object(pr.CatalogoMotoristas, "carregar", return_value=catalogo),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_incrementar_do_pool_pula_pedido_de_rota_de_outro_dia(self):
        self._rascunho(AMANHA, [1])
        rid_hoje = self._rascunho(HOJE, [5])
        r = pr.incrementar_rascunhos_com_selecionados(HOJE, [_parada(1), _parada(2)])
        self.assertEqual([c.args[:2] for c in rascunhos_rota.adicionar_parada.call_args_list], [(rid_hoje, _parada(2))])
        self.assertEqual([a["codigo"] for a in r["alocados"]], ["#PS-2"])
        self.assertEqual(r["pedidos_indisponiveis"], 1)


def _ja_em_rota(*itens):
    """Texto da recusa da regra 27 para (codigo, dia, rota)."""
    pedidos = [f"{c} ({d.strftime('%d/%m')}, {rota})" for c, d, rota in itens]
    texto = "; ".join(pedidos[:5]) + (f" e mais {len(pedidos) - 5}" if len(pedidos) > 5 else "")
    frase = "Tire o pedido de lá" if len(pedidos) == 1 else "Tire os pedidos de lá"
    return f"Já em rota: {texto}. {frase} antes de colocar em outra rota."


class TestPedidoJaEmRota(_Base):
    """Regra 27: pedido que ja e parada de um rascunho vivo de hoje em diante nao entra em outra rota."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(rascunhos_rota, "_recalcular_km_silencioso")
        p.start()
        self.addCleanup(p.stop)

    def _paradas(self, rid):
        return [p["service_id"] for p in rascunhos_rota.buscar_rascunho(rid)["paradas"]]

    def test_adicionar_parada_recusa_pedido_que_ja_esta_em_rota(self):
        self._rascunho(AMANHA, [47414])
        rid_hoje = self._rascunho(HOJE, [5])
        with self.assertRaises(ValueError) as cm:
            rascunhos_rota.adicionar_parada(rid_hoje, _parada(47414))
        self.assertEqual(str(cm.exception), "Já em rota: PS-47414 (" + AMANHA.strftime("%d/%m") + ", "
                         + _nome(AMANHA) + "). Tire o pedido de lá antes de colocar em outra rota.")
        self.assertEqual(self._paradas(rid_hoje), [5])

    def test_adicionar_parada_recusa_pedido_que_ja_esta_em_rota_na_mesma_rota(self):
        rid = self._rascunho(HOJE, [7])
        with self.assertRaises(ValueError) as cm:
            rascunhos_rota.adicionar_parada(rid, _parada(7))
        self.assertEqual(str(cm.exception), _ja_em_rota(("PS-7", HOJE, _nome(HOJE))))
        self.assertEqual(self._paradas(rid), [7])

    def test_sem_codigo_usa_o_id_do_pedido(self):
        self._rascunho(AMANHA, [8])
        rid_hoje = self._rascunho(HOJE, [5])
        with self.assertRaises(ValueError) as cm:
            rascunhos_rota.adicionar_parada(rid_hoje, _parada(8, codigo=""))
        self.assertEqual(str(cm.exception), _ja_em_rota(("pedido 8", AMANHA, _nome(AMANHA))))

    def _criar(self, paradas):
        return rascunhos_rota.criar_rascunho_com_paradas(HOJE, f"lote-{HOJE.isoformat()}", "Seco", "NORMAL", 1, None,
                                                         f"{HOJE.isoformat()}T09:00:00Z", paradas)

    def _qtd_rascunhos(self):
        with closing(rascunhos_rota._conectar()) as conn:
            return conn.execute("SELECT COUNT(*) FROM rascunhos_rota").fetchone()[0]

    def test_criar_rota_com_paradas_recusa_e_nao_cria_nada(self):
        self._rascunho(AMANHA, [1, 2, 3, 4, 5, 6])
        antes = self._qtd_rascunhos()
        with self.assertRaises(ValueError) as cm:
            self._criar([_parada(sid) for sid in (1, 2, 3, 4, 5, 6, 9)])
        self.assertEqual(str(cm.exception), _ja_em_rota(*[(f"PS-{sid}", AMANHA, _nome(AMANHA)) for sid in range(1, 7)]))
        self.assertIn(" e mais 1. Tire os pedidos de lá antes de colocar em outra rota.", str(cm.exception))
        self.assertEqual(str(cm.exception).count("PS-"), 5)
        # dois pedidos: plural, sem "e mais"
        with self.assertRaises(ValueError) as cm:
            self._criar([_parada(9), _parada(1), _parada(2)])
        self.assertEqual(str(cm.exception), "Já em rota: PS-1 ({d}, {n}); PS-2 ({d}, {n}). Tire os pedidos de lá "
                         "antes de colocar em outra rota.".format(d=AMANHA.strftime("%d/%m"), n=_nome(AMANHA)))
        self.assertEqual(self._qtd_rascunhos(), antes)

    def test_criar_rota_com_paradas_grava_o_nome_padrao(self):
        self._rascunho(HOJE, [5], n=2)
        rid = self._criar([_parada(9)])
        nome = rascunhos_rota.buscar_rascunho(rid)["nome"]
        self.assertEqual(nome, _nome(HOJE, 3))
        self.assertTrue(rascunhos_rota._PADRAO_NOME_AUTOMATICO.match(nome), nome)
        self.assertEqual(self._paradas(rid), [9])

    def test_adicionar_em_rota_enviada_recusa_antes_da_vuupt(self):
        rid = self._rascunho(HOJE, [5], status=rascunhos_rota.STATUS_ENVIADO)
        with closing(rascunhos_rota._conectar()) as conn:
            conn.execute("UPDATE rascunhos_rota SET vuupt_route_id = 900 WHERE id = ?", (rid,))
            conn.commit()
        self._rascunho(AMANHA, [1])
        with mock.patch.object(rascunhos_rota.prontidao_stokki, "carregar_retrato_stokki",
                               side_effect=AssertionError("leu a Stokki")) as stokki, \
                mock.patch("edicao_rota.ler_rota", side_effect=AssertionError("leu a Vuupt")) as ler_rota, \
                mock.patch("vuupt_client.VuuptClient", side_effect=AssertionError("chamou a Vuupt")) as cliente:
            with self.assertRaises(ValueError) as cm:
                rascunhos_rota.adicionar_em_rota_enviada(rid, _parada(1), "tk", "hugo")
        self.assertEqual(str(cm.exception), _ja_em_rota(("PS-1", AMANHA, _nome(AMANHA))))
        stokki.assert_not_called()
        ler_rota.assert_not_called()
        cliente.assert_not_called()
        self.assertEqual(self._paradas(rid), [5])

    def test_pedido_de_rascunho_de_dia_passado_nao_e_recusado(self):
        self._rascunho(ONTEM, [3])
        rid = self._rascunho(HOJE, [5])
        rascunhos_rota.adicionar_parada(rid, _parada(3))
        self.assertEqual(self._paradas(rid), [5, 3])

    def test_rascunho_descartado_nao_recusa(self):
        self._rascunho(AMANHA, [3], status=rascunhos_rota.STATUS_DESCARTADO)
        rid = self._rascunho(HOJE, [5])
        rascunhos_rota.adicionar_parada(rid, _parada(3))
        self.assertEqual(self._paradas(rid), [5, 3])

    def test_falha_ao_ler_rotas_nao_trava(self):
        self._rascunho(AMANHA, [3])
        rid = self._rascunho(HOJE, [5])
        with mock.patch.object(rascunhos_rota, "rascunho_vivo_por_service_id",
                               side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs(rascunhos_rota.logger, "WARNING") as logs:
            rascunhos_rota.adicionar_parada(rid, _parada(3))
            novo = self._criar([_parada(3)])
        self.assertEqual(self._paradas(rid), [5, 3])
        self.assertEqual(self._paradas(novo), [3])
        self.assertTrue(any("nao checou pedido ja em rota (database is locked); seguindo" in m for m in logs.output),
                        logs.output)

    def test_mover_parada_e_duplicar_continuam_funcionando(self):
        r1 = self._rascunho(HOJE, [3])
        r2 = self._rascunho(HOJE, [5], n=2)
        rascunhos_rota.mover_parada(3, r1, r2, 0)
        self.assertEqual((self._paradas(r1), self._paradas(r2)), ([], [3, 5]))
        copia = rascunhos_rota.duplicar_rascunho(r2)
        self.assertEqual(self._paradas(copia), [3, 5])


if __name__ == "__main__":
    unittest.main()

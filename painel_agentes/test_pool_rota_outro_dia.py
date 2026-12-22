# -*- coding: utf-8 -*-
"""
Pedido que ja esta em rota de outro dia fica fora do Pool e da criacao por selecionados
(regra 23 do Mudar data, Hugo 22/12): o desconto passa a ser de TODO rascunho vivo de hoje
em diante (rascunhos_rota.service_ids_em_rascunho_vivo), nao so do dia visto, e o Pool diz
quais ficaram fora (em_rota_de_outro_dia). Banco temporario, Vuupt e pool simulados, sem rede.

    py -3.11 -m unittest test_pool_rota_outro_dia -v   (de dentro de painel_agentes/)
"""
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


if __name__ == "__main__":
    unittest.main()

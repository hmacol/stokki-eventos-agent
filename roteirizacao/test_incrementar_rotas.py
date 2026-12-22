# -*- coding: utf-8 -*-
"""
test_incrementar_rotas.py

Testes dos padrões do incremento de rotas (pedido do Hugo, 10/09):
  - corte por pedido (19h até 05/10, agora 22h): só entra pedido que
    chegou na VUUPT até as 22h do último dia útil anterior à data alvo
    (incrementar_rotas.limite_corte_pedidos / chegou_dentro_do_corte);
  - sem teto de pedidos por rota: _cabe_na_rota só olha caixas (rota
    comum) ou os limites do tipo de veículo grande;
  - 05/10: sobra vai pro rascunho aberto, pedido já em rascunho não é
    "novo" (main() com Vuupt/banco/e-mail mockados).

Rodar (da raiz):
    python -m unittest roteirizacao.test_incrementar_rotas -v
"""
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import incrementar_rotas as inc
from criar_rotas_diarias import TZ_BRASILIA, VOLUME_MAXIMO_ROTA
from regras.tipo_veiculo import classificar_tipo_veiculo


class TestCorte22h(unittest.TestCase):

    def test_limite_dia_util_seguinte(self):
        # quinta 11/09 -> corte quarta 10/09 22:00 (Brasília; era 19h até 05/10)
        limite = inc.limite_corte_pedidos(date(2026, 9, 11))
        self.assertEqual(limite, datetime(2026, 9, 10, 22, 0, tzinfo=TZ_BRASILIA))

    def test_limite_segunda_volta_pra_sexta(self):
        # segunda 14/09 -> corte sexta 11/09 22:00 (pedido do fim de
        # semana espera o rascunho de segunda 16h)
        limite = inc.limite_corte_pedidos(date(2026, 9, 14))
        self.assertEqual(limite, datetime(2026, 9, 11, 22, 0, tzinfo=TZ_BRASILIA))

    def test_pedido_antes_do_corte_entra(self):
        s = {"id": 1, "created_at": "2026-09-10T21:59:00-03:00"}
        self.assertTrue(inc.chegou_dentro_do_corte(s, date(2026, 9, 11)))

    def test_pedido_exatamente_22h_entra(self):
        s = {"id": 1, "created_at": "2026-09-10T22:00:00-03:00"}
        self.assertTrue(inc.chegou_dentro_do_corte(s, date(2026, 9, 11)))

    def test_pedido_depois_do_corte_fica_de_fora(self):
        s = {"id": 1, "created_at": "2026-09-10T22:01:00-03:00"}
        self.assertFalse(inc.chegou_dentro_do_corte(s, date(2026, 9, 11)))

    def test_pedido_de_sabado_fica_de_fora_da_segunda(self):
        s = {"id": 1, "created_at": "2026-09-12T10:00:00-03:00"}
        self.assertFalse(inc.chegou_dentro_do_corte(s, date(2026, 9, 14)))

    def test_pedido_de_sexta_antes_das_22h_entra_na_segunda(self):
        s = {"id": 1, "created_at": "2026-09-11T17:30:00-03:00"}
        self.assertTrue(inc.chegou_dentro_do_corte(s, date(2026, 9, 14)))

    def test_formato_sem_fuso_e_utc(self):
        # Formato real da API (confirmado 10/09): 'AAAA-MM-DD HH:MM:SS'
        # sem fuso, em UTC. 22:56 UTC = 19:56 Brasília (caso real
        # PS-38969) -> entra com o corte de 22h; 01:30 UTC do dia 11 =
        # 22:30 Brasília -> sai.
        entra = {"id": 1, "created_at": "2026-09-10 22:56:20"}
        sai = {"id": 2, "created_at": "2026-09-11 01:30:00"}
        self.assertTrue(inc.chegou_dentro_do_corte(entra, date(2026, 9, 11)))
        self.assertFalse(inc.chegou_dentro_do_corte(sai, date(2026, 9, 11)))

    def test_19h16_utc_e_16h16_brasilia_entra(self):
        # Caso real PS-38515: '2026-09-10 19:16:52' (UTC) = 16:16 Brasília
        s = {"id": 1, "created_at": "2026-09-10 19:16:52"}
        self.assertTrue(inc.chegou_dentro_do_corte(s, date(2026, 9, 11)))

    def test_formato_utc_e_convertido(self):
        # 00:30Z = 21:30 Brasília -> entra; 01:30Z = 22:30 -> sai
        entra = {"id": 1, "created_at": "2026-09-11T00:30:00Z"}
        sai = {"id": 2, "created_at": "2026-09-11T01:30:00Z"}
        self.assertTrue(inc.chegou_dentro_do_corte(entra, date(2026, 9, 11)))
        self.assertFalse(inc.chegou_dentro_do_corte(sai, date(2026, 9, 11)))

    def test_sem_created_at_nao_barra(self):
        self.assertTrue(inc.chegou_dentro_do_corte({"id": 1}, date(2026, 9, 11)))
        self.assertTrue(inc.chegou_dentro_do_corte({"id": 1, "created_at": "lixo"}, date(2026, 9, 11)))

    def test_rodada_a_tarde_corte_no_futuro_nao_barra_ninguem(self):
        # quarta 15h mirando quinta: corte = quarta 19h, ainda no futuro
        # -- qualquer pedido já existente chegou antes dele.
        agora = datetime(2026, 9, 10, 15, 0, tzinfo=TZ_BRASILIA)
        s = {"id": 1, "created_at": agora.isoformat()}
        self.assertTrue(inc.chegou_dentro_do_corte(s, date(2026, 9, 11)))


def _rota_comum(qtd, caixas):
    return {"qtd": qtd, "caixas": caixas, "enderecos": {f"end{i}" for i in range(qtd)},
            "tipo_veiculo": None}


class TestReceptoraDeRotaFracaNoIncremento(unittest.TestCase):
    """Rota com 101-110 caixas pode ser receptora de rota fraca rodando de
    Fiorino (Hugo, 03/10): o incremento nao pode le-la como VAN/HR e deixar
    crescer ate 400 caixas."""

    def test_101_a_110_com_fiorino_ou_sem_motorista_e_fiorino_com_teto_110(self):
        for tipo_motorista in ("FIORINO", None):
            tipo, teto = inc._veiculo_da_rota_existente(105, 3, tipo_motorista)
            self.assertIsNone(tipo)
            self.assertEqual(teto, 110)
            rota = {"qtd": 4, "caixas": 105, "enderecos": {"a", "b", "c"}, "tipo_veiculo": tipo, "teto_caixas": teto}
            self.assertTrue(inc._cabe_na_rota(rota, 5, "d"))
            self.assertFalse(inc._cabe_na_rota(rota, 6, "d"))

    def test_101_a_110_com_van_hr_continua_van_hr(self):
        tipo, _ = inc._veiculo_da_rota_existente(105, 3, "VAN_HR")
        self.assertEqual(tipo.codigo, "VAN_HR")

    def test_acima_de_110_e_rota_comum_nao_mudam(self):
        self.assertEqual(inc._veiculo_da_rota_existente(150, 1, "FIORINO")[0].codigo, "VAN_HR")
        self.assertEqual(inc._veiculo_da_rota_existente(80, 3, "FIORINO"), (None, VOLUME_MAXIMO_ROTA))


class TestTetoDePedidos(unittest.TestCase):

    def test_rota_comum_vai_ate_15_pedidos(self):
        # 07/10 (Hugo): 14 pedidos recebe o 15º; 15 não recebe mais nada
        self.assertTrue(inc._cabe_na_rota(_rota_comum(14, 40), 1, "novo"))
        self.assertFalse(inc._cabe_na_rota(_rota_comum(15, 40), 1, "novo"))
        self.assertFalse(inc._cabe_na_rota(_rota_comum(30, 40), 1, "novo"))

    def test_veiculo_grande_nao_tem_teto_de_pedidos(self):
        tipo = classificar_tipo_veiculo(150, 1)
        rota = {"qtd": 30, "caixas": 150, "enderecos": {"cd"}, "tipo_veiculo": tipo}
        self.assertTrue(inc._cabe_na_rota(rota, 1, "cd"))

    def test_rota_comum_respeita_teto_de_caixas(self):
        self.assertTrue(inc._cabe_na_rota(_rota_comum(5, VOLUME_MAXIMO_ROTA - 2), 2, "novo"))
        self.assertFalse(inc._cabe_na_rota(_rota_comum(5, VOLUME_MAXIMO_ROTA - 2), 3, "novo"))

    def test_rota_veiculo_grande_segue_limites_do_tipo(self):
        tipo = classificar_tipo_veiculo(150, 1)
        self.assertIsNotNone(tipo, "150 caixas num endereço deveria classificar como veículo grande")
        rota = {"qtd": 8, "caixas": 150, "enderecos": {"cd"}, "tipo_veiculo": tipo}
        # mesmo endereço, dentro do volume do tipo: cabe
        self.assertTrue(inc._cabe_na_rota(rota, 1, "cd"))
        # estoura o volume do tipo: não cabe
        self.assertFalse(inc._cabe_na_rota(rota, tipo.volume_maximo_cx, "cd"))


def _servico(sid):
    return {"id": sid, "code": f"#PS-{sid}", "address": f"Rua {sid}, São Paulo - SP",
            "latitude": -23.5, "longitude": -46.6, "dimension_3": 1, "sender_id": 1}


class TestMainComRascunho(unittest.TestCase):
    """main() de ponta a ponta com tudo que sai do processo mockado."""

    def _rodar(self, rotas, rascunhos, modo_teste=False, res_rascunho=None, pool=None, pausados=frozenset(),
               so_codigos=None, vivos=frozenset()):
        pool = pool if pool is not None else [_servico(1), _servico(2)]
        self.aplicar_dia_fixo = mock.Mock(return_value=[])
        modulos_falsos = {
            "pedidos_segurados": mock.Mock(separar_segurados=lambda s, d: (s, [])),
            "dedicados": mock.Mock(separar_dedicados=lambda s: (s, [])),
            "fora_dia_fixo": mock.Mock(),
        }
        catalogo = mock.Mock(motoristas=[])
        self.inc_rascunho = mock.Mock(return_value=res_rascunho or {"alocados": [{"codigo": "#PS-1"}], "orfaos": []})
        self.notificar = mock.Mock()
        self.adicionar = mock.Mock()
        # rascunhos vivos de hoje em diante (regra 23 do Mudar data): nunca o dados.db de verdade
        self.vivos = mock.Mock(return_value=set(vivos))
        patches = [
            mock.patch.dict(sys.modules, modulos_falsos),
            mock.patch.object(inc, "_carregar_config", return_value={}),
            mock.patch.object(inc.CatalogoMotoristas, "carregar", return_value=catalogo),
            mock.patch.object(inc, "carregar_tipos_carga_por_sender", return_value={}),
            mock.patch.object(inc, "VuuptClient"),
            mock.patch.object(inc, "_data_alvo_rotas", return_value=date(2026, 10, 6)),
            mock.patch.object(inc, "listar_pool_not_assigned", return_value=pool),
            mock.patch.object(inc, "listar_rotas", return_value=rotas),
            mock.patch.object(inc, "aplicar_regioes_dia_fixo", self.aplicar_dia_fixo),
            mock.patch("pedidos_pausados_cliente.codigos_pausados", return_value=set(pausados)),
            mock.patch.object(inc, "identificar_area_nao_atendida", return_value=[]),
            mock.patch.object(inc, "carregar_clientes_agendamento", return_value=set()),
            mock.patch.object(inc, "identificar_pendentes", return_value=[]),
            mock.patch.object(inc, "geocodificar", return_value=None),
            mock.patch.object(inc, "macro_regiao_do_servico", return_value="GRANDE_SP"),
            mock.patch.object(inc, "classificar_rota_viagem", return_value=False),
            mock.patch.object(inc, "classificar_zona", return_value=None),
            mock.patch.object(inc, "adicionar_atividades", self.adicionar),
            mock.patch.object(inc, "agendar_documentacao_varias"),
            mock.patch.object(inc, "aguardar_documentacao"),
            mock.patch.object(inc, "notificar_execucao", self.notificar),
            mock.patch.object(inc.rascunhos_rota, "listar_rascunhos_do_dia", return_value=rascunhos),
            mock.patch.object(inc.rascunhos_rota, "service_ids_em_rascunho_vivo", self.vivos),
            mock.patch("mapa_util.carregar_remetentes_por_sender_id", return_value={}),
            mock.patch("planejamento_rotas.incrementar_rascunhos_com_selecionados", self.inc_rascunho),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.resultado = inc.main(modo_teste=modo_teste, so_codigos=so_codigos)
        if not self.notificar.call_args:  # saida antecipada (nenhum pedido novo) nao notifica
            return None
        return self.notificar.call_args[0][0]["Incremento de rotas"]

    def test_sem_rota_enviada_vai_pro_rascunho_e_pula_quem_ja_esta_nele(self):
        rascunhos = [{"id": 7, "status": "RASCUNHO", "paradas": [{"service_id": 2}]}]
        resumo = self._rodar([], rascunhos)
        self.assertEqual(resumo["status"], "ok")
        paradas = self.inc_rascunho.call_args[0][1]
        self.assertEqual([p["service_id"] for p in paradas], [1])
        self.assertFalse(self.inc_rascunho.call_args[1]["modo_teste"])
        self.adicionar.assert_not_called()
        self.assertIn("1 em rascunho", resumo["detalhe"])

    def test_modo_teste_repassa_pro_rascunho(self):
        self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": []}], modo_teste=True)
        self.assertTrue(self.inc_rascunho.call_args[1]["modo_teste"])

    def test_sem_rota_e_sem_rascunho_aberto_e_erro(self):
        resumo = self._rodar([], [{"id": 7, "status": "ENVIADO", "paradas": []}])
        self.assertEqual(resumo["status"], "erro")
        self.inc_rascunho.assert_not_called()

    # Em espera a pedido do cliente (27/10): pausado sai do pool ANTES do dia
    # fixo (senao o dia fixo grava data e avisa o remetente de pedido pausado).
    def test_pausado_fica_fora_do_pool_antes_do_dia_fixo(self):
        self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": []}], pausados={"PS-1"})
        self.assertEqual([s["id"] for s in self.aplicar_dia_fixo.call_args[0][0]], [2])
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [2])

    def test_reentrega_do_pausado_fica_fora(self):
        pool = [dict(_servico(1), code="#PS-1-R1"), _servico(2)]
        self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": []}], pool=pool, pausados={"PS-1"})
        self.assertEqual([s["id"] for s in self.aplicar_dia_fixo.call_args[0][0]], [2])

    def test_pool_segue_sem_tabela(self):
        self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": []}])
        self.assertEqual([s["id"] for s in self.aplicar_dia_fixo.call_args[0][0]], [1, 2])

    # Revisao final 02/11: a data automatica e marcada ANTES de procurar
    # agendamento pendente (data automatica nunca vale como agendamento do AGENDA).
    def test_marca_data_automatica_antes_do_agendamento_pendente(self):
        def marcar(servicos, db_path=None):
            for s in servicos:
                s["_data_automatica"] = True
            return len(servicos)
        with mock.patch("datas_automaticas.marcar_datas_automaticas", side_effect=marcar):
            self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": []}])
            vistos = inc.identificar_pendentes.call_args[0][0]
        self.assertEqual([s["id"] for s in vistos], [1, 2])
        self.assertTrue(all(s.get("_data_automatica") for s in vistos))


class TestIncrementoSemServico(unittest.TestCase):
    """Pool direto da Stokki (Task 5): pedido de id sintetico ganha o servico na Vuupt antes de
    adicionar_atividades; quem falha na materializacao fica fora (nunca vai id negativo pra rota)."""
    _rodar = TestMainComRascunho._rodar

    def _rota(self):
        return {"id": 50, "name": "Planejamento - 06/10/2026 - #1", "start_at": "2099-10-06T09:00:00Z",
                "status": "not_started", "agent_id": None, "vehicle_id": None, "services": {"data": []}}

    def _pool(self):
        return [{"id": -7, "code": "#PS-7", "address": "Rua 7, São Paulo - SP", "dimension_3": 1, "sender_id": 1}]

    def test_incremento_materializa_antes_de_adicionar(self):
        vistos = []

        def materializar(itens, vuupt, config):
            vistos.extend(s["id"] for s in itens)
            return inc.materializar.ResultadoMaterializacao(ok={"PS-7": 901})
        with mock.patch.object(inc.materializar, "materializar_servicos", side_effect=materializar):
            self._rodar([self._rota()], [], pool=self._pool())
        self.assertEqual(vistos, [-7])
        self.adicionar.assert_called_once()
        self.assertEqual(self.adicionar.call_args.args[2], [901])

    def test_incremento_pula_quem_nao_materializa(self):
        res = inc.materializar.ResultadoMaterializacao(falhas={"PS-7": "pedido PS-7 esta CANCELADO no nucleo"})
        with mock.patch.object(inc.materializar, "materializar_servicos", return_value=res):
            self._rodar([self._rota()], [], pool=self._pool())
        self.adicionar.assert_not_called()

    def test_falha_tecnica_pula_so_nesta_rodada_com_log_proprio(self):
        res = inc.materializar.ResultadoMaterializacao(
            falhas={"PS-7": "falha tecnica ao criar servico na Vuupt (429): tente de novo"}, transitorios={"PS-7": "429"})
        with mock.patch.object(inc.materializar, "materializar_servicos", return_value=res), \
                self.assertLogs(inc.logger, "WARNING") as logs:
            self.assertFalse(inc._garantir_servico({"id": -7, "code": "#PS-7"}, "vuupt", {}))
        self.assertTrue(any("falha tecnica" in m and "proxima rodada" in m for m in logs.output))
        self.assertFalse(any(" ERROR:" in m or m.startswith("ERROR") for m in logs.output))

    def test_422_da_vuupt_registra_erro_no_incremento(self):
        """Fix round 1 da onda 2: erro PERMANENTE da Vuupt e recusa (ERROR com o motivo), nao WARNING de rodada."""
        import tempfile
        from nucleo import banco, pedidos
        from nucleo.test_materializar import _VuuptQueRecusa, _payload
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(banco, "DB_PATH", Path(tmp.name) / "t.db"):
            pedidos.registrar_importacao(_payload("PS-70"), None, "nucleo_sem_servico")
            sid = pedidos.id_sintetico(pedidos.buscar_pedido("PS-70"))
            with self.assertLogs(inc.logger, "ERROR") as logs:
                ok = inc._garantir_servico({"id": sid, "code": "#PS-70"}, _VuuptQueRecusa({"PS-70": 422}), {})
        self.assertFalse(ok)
        self.assertTrue(any("PS-70" in m and "Status 422" in m for m in logs.output))

    def test_ocupado_por_outro_envio_e_warning_nao_error(self):
        """Onda 3 (nit): trava ocupada nao e recusa: WARNING de rodada."""
        res = inc.materializar.ResultadoMaterializacao(
            falhas={"PS-7": "outro envio esta criando o servico de PS-7"}, ocupados={"PS-7"})
        with mock.patch.object(inc.materializar, "materializar_servicos", return_value=res), \
                self.assertLogs(inc.logger, "WARNING") as logs:
            self.assertFalse(inc._garantir_servico({"id": -7, "code": "#PS-7"}, "vuupt", {}))
        self.assertTrue(any("outro envio" in m for m in logs.output))
        self.assertFalse(any(m.startswith("ERROR") for m in logs.output))

    def test_incremento_com_id_real_nao_materializa(self):
        with mock.patch.object(inc.materializar, "materializar_servicos") as m:
            self._rodar([self._rota()], [], pool=[_servico(1)])
        m.assert_not_called()
        self.assertEqual(self.adicionar.call_args.args[2], [1])


class TestRetornandoNoIncremento(unittest.TestCase):
    """Editar rota enviada (10/11): pedido Retornando (no carro do motorista) nao e encaixado.
    Classe propria (reusa o _rodar) pra nao ser herdada pelas subclasses de TestMainComRascunho."""
    _rodar = TestMainComRascunho._rodar

    def test_incremento_pula_retornando(self):
        ativos = {1: {"motorista_nome": "Joao", "motivo": "x", "criado_em": "2026-11-10 10:00:00"}}
        with mock.patch("pedidos_retornando._ativos_ou_vazio", return_value=ativos):
            self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": []}])
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [2])


class TestRascunhoDeOutroDiaNoIncremento(unittest.TestCase):
    """Mudar data (regra 23, 22/12): pedido em rascunho vivo de OUTRO dia continua not_assigned na
    Vuupt, mas ja esta planejado -- nao e "novo" (nem rota enviada, nem rascunho do dia).
    Classe propria (reusa o _rodar) pra nao ser herdada pelas subclasses de TestMainComRascunho."""
    _rodar = TestMainComRascunho._rodar

    def _rota(self):
        return {"id": 50, "name": "Planejamento - 06/10/2026 - #1", "start_at": "2099-10-06T09:00:00Z",
                "status": "not_started", "agent_id": None, "vehicle_id": None, "services": {"data": []}}

    def test_pedido_em_rascunho_de_outro_dia_nao_e_novo(self):
        with self.assertLogs(inc.logger, "INFO") as logs:
            self._rodar([self._rota()], [{"id": 7, "status": "RASCUNHO", "paradas": []}], vivos={2})
        self.vivos.assert_called_once_with(date.today())
        self.assertEqual([sid for c in self.adicionar.call_args_list for sid in c.args[2]], [1])
        self.assertNotIn(2, [p["service_id"] for c in self.inc_rascunho.call_args_list for p in c.args[1]])
        self.assertTrue(any("1 pedido(s) já estão em rota de outro dia e ficam onde estão." in m
                            for m in logs.output), logs.output)

    def test_rascunho_do_proprio_dia_nao_conta_como_outro_dia(self):
        # o vivo inclui o proprio dia: so a linha de sempre, sem a de outro dia
        with self.assertLogs(inc.logger, "INFO") as logs:
            self._rodar([], [{"id": 7, "status": "RASCUNHO", "paradas": [{"service_id": 2}]}], vivos={2})
        self.assertEqual([p["service_id"] for p in self.inc_rascunho.call_args[0][1]], [1])
        self.assertTrue(any("1 pedido(s) já estão em rascunho de 06/10/2026" in m for m in logs.output))
        self.assertFalse(any("rota de outro dia" in m for m in logs.output))


if __name__ == "__main__":
    unittest.main()

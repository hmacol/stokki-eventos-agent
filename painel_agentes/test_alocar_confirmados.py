# -*- coding: utf-8 -*-
"""
Botao "Alocar confirmados" do planejamento (Hugo, 14/12): distribui nas rotas
sem motorista so quem confirmou presenca na data (linha disponivel = 1 em
disponibilidade_motoristas), fixo primeiro, depois quem rodou menos, e a rota
com menos opcoes recebe antes. O "Alocar motoristas" antigo nao muda.
Rodar (de painel_agentes/): py -3.11 -m unittest test_alocar_confirmados -v
"""
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(Path(__file__).parent))

import rascunhos_rota  # noqa: E402
import planejamento_rotas  # noqa: E402
import alocacao_motoristas  # noqa: E402
from regras.preferencias_motoristas import MotoristaPreferencias  # noqa: E402

DIA = date(2026, 10, 6)  # terca
NORTE, SUL = "ZONA NORTE", "ZONA SUL"
SIM, NAO = {"disponivel": True, "motivo": None}, {"disponivel": False, "motivo": None}


def _m(agent_id, posicao="ESPORADICO", zonas=(NORTE, SUL), ativo=True, max_rotas=1):
    return MotoristaPreferencias(
        agent_id=agent_id, vehicle_id=agent_id * 10, nome=f"M{agent_id}", aceita_viagens=True,
        dias_disponiveis=list(range(7)), max_rotas_dia=max_rotas, ativo=ativo,
        zonas_preferidas=list(zonas), posicao=posicao)


def _rota(rid, zona=NORTE, agent_id=None, status=rascunhos_rota.STATUS_RASCUNHO, turno=None, horas=3.0):
    paradas = [{"service_id": rid * 10 + i, "codigo": f"PS-{rid * 10 + i}", "endereco": f"{zona} Rua {i}",
                "sender_id": 1, "latitude": -23.50, "longitude": -46.60, "nivel_dificuldade": 1,
                "volume_caixas": 5, "janela_inicio": None, "janela_fim": None} for i in (1, 2)]
    return {"id": rid, "nome": f"Rota {rid}", "status": status, "agent_id": agent_id, "turno": turno,
            "data_alvo": DIA.isoformat(), "horas_estimadas": horas, "recebeu_rota_fraca": 0, "paradas": paradas}


class TestAlocarConfirmados(unittest.TestCase):
    def setUp(self):
        self.motoristas: list = []
        self.ajustes: dict = {}
        self.parametros: dict = {}
        self.rascunhos: list = []
        self.trocar = mock.Mock()
        historico = mock.Mock()
        historico.parametros_alocacao.side_effect = lambda horas: self.parametros
        for patcher in (
            mock.patch.object(planejamento_rotas, "_carregar_config", lambda: {}),
            mock.patch.object(planejamento_rotas.CatalogoMotoristas, "carregar",
                              lambda *a, **k: mock.Mock(motoristas=self.motoristas)),
            mock.patch.object(planejamento_rotas, "carregar_ajustes_dia", lambda d: self.ajustes),
            mock.patch.object(planejamento_rotas, "carregar_historico_justica", lambda *a, **k: historico),
            mock.patch.object(planejamento_rotas, "carregar_tipos_carga_por_sender", lambda *a, **k: {}),
            mock.patch.object(planejamento_rotas.rascunhos_rota, "trocar_motorista", self.trocar),
            mock.patch.object(planejamento_rotas.rascunhos_rota, "listar_rascunhos_do_dia", lambda d: self.rascunhos),
            mock.patch.object(alocacao_motoristas, "confirmacao_exigida", lambda d: False),
            mock.patch.object(alocacao_motoristas, "classificar_rota_viagem", lambda *a, **k: False),
            mock.patch.object(alocacao_motoristas, "classificar_rota_zona",
                              lambda sublote, *a, **k: SUL if sublote[0]["address"].startswith(SUL) else NORTE),
            mock.patch.object(alocacao_motoristas, "sublote_em_area_rodizio", lambda *a, **k: False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _alocar(self, so_confirmados=True):
        res = planejamento_rotas.alocar_motoristas_rascunhos(DIA, so_confirmados=so_confirmados)
        gravado = {c.args[0]: c.args[1] for c in self.trocar.call_args_list}
        self.assertEqual({a["rascunho_id"]: a["agent_id"] for a in res["alocados"]}, gravado)
        return res, gravado

    def test_so_confirmado_recebe_rota(self):
        self.motoristas = [_m(1, "FIXO"), _m(2)]
        self.ajustes = {2: SIM}
        self.rascunhos = [_rota(1)]
        res, gravado = self._alocar()
        self.assertEqual(gravado, {1: 2})
        self.assertEqual(res["confirmados"], 1)

    def test_nao_vou_nao_conta(self):
        self.motoristas = [_m(1)]
        self.ajustes = {1: NAO}
        self.rascunhos = [_rota(1)]
        res, gravado = self._alocar()
        self.assertEqual(gravado, {})
        self.assertEqual((res["confirmados"], res["sem_elegivel"]), (0, ["Rota 1"]))

    def test_fixo_antes_de_esporadico(self):
        self.motoristas = [_m(1), _m(2, "FIXO")]
        self.ajustes = {1: SIM, 2: SIM}
        self.rascunhos = [_rota(1)]
        self.assertEqual(self._alocar()[1], {1: 2})

    def test_quem_rodou_menos(self):
        self.motoristas = [_m(1, "FIXO"), _m(2, "FIXO")]
        self.ajustes = {1: SIM, 2: SIM}
        self.parametros = {"rotas_7d": {1: 3, 2: 0}}
        self.rascunhos = [_rota(1)]
        self.assertEqual(self._alocar()[1], {1: 2})

    def _cenario_zona_sul(self):
        # M1 atende norte e sul; M2 so norte. A rota do sul so tem o M1.
        self.motoristas = [_m(1, "FIXO"), _m(2, "FIXO", zonas=(NORTE,))]
        self.ajustes = {1: SIM, 2: SIM}
        self.rascunhos = [_rota(1, NORTE), _rota(2, SUL)]

    def test_rota_mais_restrita_primeiro(self):
        self._cenario_zona_sul()
        res, gravado = self._alocar()
        self.assertEqual(gravado, {2: 1, 1: 2})
        self.assertEqual(res["sem_elegivel"], [])

    def test_empate_a_mais_longa_primeiro(self):
        self.motoristas = [_m(1, "FIXO")]
        self.ajustes = {1: SIM}
        self.rascunhos = [_rota(1, horas=3.0), _rota(2, horas=8.0)]
        res, gravado = self._alocar()
        self.assertEqual(gravado, {2: 1})
        self.assertEqual(res["sem_elegivel"], ["Rota 1"])

    def test_rota_da_tarde_fica_de_fora(self):
        self.motoristas = [_m(1)]
        self.ajustes = {1: SIM}
        self.rascunhos = [_rota(1, turno="TARDE")]
        res, gravado = self._alocar()
        self.assertEqual(gravado, {})
        self.assertEqual((res["tarde"], res["sem_elegivel"], res["confirmados_sem_rota"]), (1, [], ["M1"]))

    def test_rota_com_motorista_nao_e_tocada(self):
        self.motoristas = [_m(1)]
        self.ajustes = {1: SIM}
        self.rascunhos = [_rota(1, agent_id=9)]
        res, gravado = self._alocar()
        self.assertEqual((gravado, res["ja_tinham"]), ({}, 1))

    def test_ninguem_confirmou(self):
        self.motoristas = [_m(1, "FIXO"), _m(2)]
        self.rascunhos = [_rota(1)]
        res, gravado = self._alocar()
        self.assertEqual((gravado, res["confirmados"], res["confirmados_sem_rota"]), ({}, 0, []))

    def test_confirmados_sem_rota(self):
        self.motoristas = [_m(3), _m(1), _m(2)]
        self.ajustes = {1: SIM, 2: SIM, 3: SIM}
        self.rascunhos = [_rota(1)]
        res, gravado = self._alocar()
        self.assertEqual(gravado, {1: 1})
        self.assertEqual((res["confirmados"], res["confirmados_sem_rota"]), (3, ["M2", "M3"]))

    def test_inativo_confirmado_fica_de_fora(self):
        self.motoristas = [_m(1, "FIXO", ativo=False), _m(2)]
        self.ajustes = {1: SIM, 2: SIM}
        self.rascunhos = [_rota(1), _rota(2)]
        res, gravado = self._alocar()
        self.assertEqual(gravado, {1: 2})
        self.assertEqual((res["confirmados"], res["confirmados_sem_rota"]), (1, []))

    def test_confirmado_fora_do_catalogo(self):
        self.motoristas = [_m(2)]
        self.ajustes = {999: SIM, 2: SIM}
        self.rascunhos = [_rota(1)]
        res, gravado = self._alocar()
        self.assertEqual((gravado, res["confirmados"]), ({1: 2}, 1))

    def test_confirmado_que_ja_tem_rota(self):
        self.motoristas = [_m(1, "FIXO"), _m(2)]
        self.ajustes = {1: SIM, 2: SIM}
        self.rascunhos = [_rota(5, agent_id=1, status=rascunhos_rota.STATUS_ENVIADO), _rota(1)]
        res, gravado = self._alocar()
        self.assertEqual(gravado, {1: 2})
        self.assertEqual(res["confirmados_sem_rota"], [])

    def test_segundo_clique_nao_muda_nada(self):
        self.motoristas = [_m(1), _m(2)]
        self.ajustes = {1: SIM, 2: SIM}
        self.rascunhos = [_rota(1, agent_id=1), _rota(2, agent_id=2)]
        res, gravado = self._alocar()
        self.assertEqual((gravado, res["alocados"], res["ja_tinham"]), ({}, [], 2))

    def test_sem_a_chave_vale_a_escala_semanal(self):
        self.motoristas = [_m(1)]
        self.rascunhos = [_rota(1)]
        res, gravado = self._alocar(so_confirmados=False)
        self.assertEqual(gravado, {1: 1})
        self.assertEqual(set(res), {"alocados", "sem_elegivel", "ja_tinham", "sem_paradas"})

    def test_sem_a_chave_mantem_a_ordem_da_lista(self):
        self._cenario_zona_sul()
        res, gravado = self._alocar(so_confirmados=False)
        self.assertEqual(gravado, {1: 1})
        self.assertEqual(res["sem_elegivel"], ["Rota 2"])


def _carregar_painel():
    """Sobe o app do painel sem config.yaml (mesmo truque de test_notificacoes_tela)."""
    import builtins
    import importlib.util
    import io
    abrir = builtins.open

    def sem_config(arq, *a, **kw):
        if Path(str(arq)).name == "config.yaml" and not Path(str(arq)).exists():
            return io.StringIO("painel_agentes:\n  usuario: u\n  senha: s\n  secret_key: chave-de-teste\n")
        return abrir(arq, *a, **kw)

    nome = "painel_agentes_app"
    if nome not in sys.modules:
        spec = importlib.util.spec_from_file_location(nome, Path(__file__).parent / "painel_agentes.py")
        sys.modules[nome] = importlib.util.module_from_spec(spec)
        with mock.patch.object(builtins, "open", sem_config):
            spec.loader.exec_module(sys.modules[nome])
    return sys.modules[nome]


class TestRotaAlocarConfirmados(unittest.TestCase):
    URL = "/api/planejamento/alocar-confirmados"
    ORIGEM = {"Origin": "http://localhost"}
    RESULTADO = {"alocados": [], "sem_elegivel": [], "ja_tinham": 0, "sem_paradas": 0,
                 "confirmados": 2, "confirmados_sem_rota": ["M1"], "tarde": 0}

    def setUp(self):
        from tempfile import TemporaryDirectory
        import acesso_telas
        self.painel = _carregar_painel()
        tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.alocar = mock.Mock(return_value=dict(self.RESULTADO))
        for alvo, attr, kw in (
            (acesso_telas, "DB_PATH", {"new": Path(tmp.name) / "dados.db"}),
            (self.painel, "_carregar_config", {"return_value": {"painel_agentes": {"usuario": "u", "senha": "s"}}}),
            (self.painel, "alocar_motoristas_rascunhos", {"new": self.alocar}),
        ):
            p = mock.patch.object(alvo, attr, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.painel.app.config["TESTING"] = True
        self.cliente = self.painel.app.test_client()
        self.hoje = date.today()

    def _logar(self, nivel="operador"):
        with self.cliente.session_transaction() as sess:
            sess["nivel_acesso"] = nivel
            sess["usuario"] = "ana"

    def test_aloca_so_os_confirmados_da_data(self):
        self._logar()
        r = self.cliente.post(self.URL, json={"data_alvo": self.hoje.isoformat()}, headers=self.ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, **self.RESULTADO})
        self.alocar.assert_called_once_with(self.hoje, so_confirmados=True)

    def test_sem_data_nao_aloca(self):
        self._logar()
        r = self.cliente.post(self.URL, json={}, headers=self.ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.alocar.assert_not_called()

    def test_leitura_nao_pode(self):
        self._logar("leitura")
        r = self.cliente.post(self.URL, json={"data_alvo": self.hoje.isoformat()}, headers=self.ORIGEM)
        self.assertEqual(r.status_code, 403)
        self.alocar.assert_not_called()

    def test_botao_antigo_continua_sem_a_chave(self):
        self._logar()
        r = self.cliente.post("/api/planejamento/alocar-motoristas", json={"data_alvo": self.hoje.isoformat()},
                              headers=self.ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.alocar.assert_called_once_with(self.hoje)


class TestModalDisponibilidadeSoOQueMudou(unittest.TestCase):
    """O Salvar da Disponibilidade manda so as linhas que a pessoa mexeu (Hugo, 14/12):
    quem so esta marcado pela escala semanal nao vira linha disponivel = 1, senao o
    "Alocar confirmados" trataria a escala como confirmacao. O comportamento no
    navegador foi provado com Playwright; aqui fica a guarda do fonte."""

    def test_salvar_pula_checkbox_que_nao_mudou(self):
        fonte = (Path(__file__).parent / "templates" / "planejamento_rotas.html").read_text(encoding="utf-8")
        inicio = fonte.index("async function salvarDisponibilidade(")
        corpo = fonte[inicio:fonte.index("\n  }", inicio)]
        self.assertIn("if (chk.checked === chk.defaultChecked) return;", corpo)
        self.assertIn("if (Object.keys(ajustes).length)", corpo)


if __name__ == "__main__":
    unittest.main()

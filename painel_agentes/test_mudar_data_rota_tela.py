# -*- coding: utf-8 -*-
"""
Endpoints do botao "Mudar data" do Planejamento (Hugo, 22/12): POST
/api/planejamento/checar-mudanca-data e /api/planejamento/mudar-data. A orquestracao
e testada em test_mudar_data_rota.py; aqui so o contrato HTTP (login, nivel, CSRF,
trava de dia passado, corpo).

    py -3.11 -m unittest test_mudar_data_rota_tela -v   (de dentro de painel_agentes/)
"""
import builtins
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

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
import mudar_data_rota  # noqa: E402
import rascunhos_rota  # noqa: E402

ORIGEM = {"Origin": "http://localhost"}
CONFIG = {"painel_agentes": {"usuario": "u", "senha": "s"}, "vuupt_api": {"token": "T"}}
MUDAR = "/api/planejamento/mudar-data"
CHECAR = "/api/planejamento/checar-mudanca-data"
SEM_RESPOSTA = ("Sem resposta do servidor. A rota pode já ter sido cancelada na Vuupt: recarregue a página para "
                "ver em que estado ela ficou antes de tentar de novo.")


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        db = Path(self._tmp.name) / "dados.db"
        for p in (mock.patch.object(acesso_telas, "DB_PATH", db),
                  mock.patch.object(rascunhos_rota, "DB_PATH", db),
                  mock.patch("mapa_util.carregar_remetentes_por_sender_id", lambda: {}),
                  mock.patch.object(painel_agentes, "_carregar_config", return_value=CONFIG)):
            p.start()
            self.addCleanup(p.stop)
        self.mudar = self._dubl("mudar", {"ok": True, "tipo": "rascunho"})
        self.checar = self._dubl("checar", {"ok": True, "status": "RASCUNHO"})
        painel_agentes.app.config["TESTING"] = True
        self.cliente = painel_agentes.app.test_client()

    def _dubl(self, nome, retorno):
        p = mock.patch.object(mudar_data_rota, nome, return_value=retorno)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def _logar(self, nivel="operador"):
        with self.cliente.session_transaction() as sess:
            sess["nivel_acesso"] = nivel
            sess["usuario"] = "teste"

    def _rascunho_do_dia(self, dia):
        rascunhos_rota.criar_lote_rascunhos(dia, [{"nome": "Litoral", "start_location_base_id": 1,
                                                   "start_at": f"{dia.isoformat()}T09:00:00Z", "sublote": []}])
        return rascunhos_rota.listar_rascunhos_do_dia(dia)[-1]["id"]


class TestEndpoints(_Base):

    def test_endpoint_exige_login_e_mesma_origem(self):
        corpo = {"rascunho_id": 1, "nova_data": "2026-12-23", "motivo": "x"}
        for url in (MUDAR, CHECAR):
            self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 401, url)   # sem sessao
        self._logar("total")
        for url in (MUDAR, CHECAR):
            self.assertEqual(self.cliente.post(url, json=corpo).status_code, 403, url)                   # sem Origin
            r = self.cliente.post(url, json=corpo, headers={"Origin": "http://outro.site"})
            self.assertEqual(r.status_code, 403, url)
        self.mudar.assert_not_called()
        self.checar.assert_not_called()

    def test_leitura_nao_muda_data(self):
        corpo = {"rascunho_id": 1, "nova_data": "2026-12-23", "motivo": "x"}
        for nivel in ("leitura",):
            self._logar(nivel)
            for url in (MUDAR, CHECAR):
                self.assertEqual(self.cliente.post(url, json=corpo, headers=ORIGEM).status_code, 403, (nivel, url))
        self.mudar.assert_not_called()
        for nivel in ("total", "operador", "logistica"):
            self._logar(nivel)
            self.assertEqual(self.cliente.post(MUDAR, json=corpo, headers=ORIGEM).status_code, 200, nivel)

    def test_data_invalida_da_400(self):
        self._logar()
        for url in (MUDAR, CHECAR):
            for corpo in ({"rascunho_id": 1, "nova_data": "23/12"}, {"rascunho_id": 1},
                          {"nova_data": "2026-12-23"}, {"rascunho_id": "x", "nova_data": "2026-12-23"}):
                r = self.cliente.post(url, json=corpo, headers=ORIGEM)
                self.assertEqual(r.status_code, 400, (url, corpo))
                self.assertTrue(r.get_json()["erro"], (url, corpo))
        r = self.cliente.post(MUDAR, json={"rascunho_id": 1, "nova_data": "2026-12-23", "agent_id": "abc"},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 400)
        self.mudar.assert_not_called()
        self.checar.assert_not_called()

    def test_dia_de_origem_passado_e_403(self):
        self._logar()
        rid = self._rascunho_do_dia(date.today() - timedelta(days=1))
        r = self.cliente.post(MUDAR, json={"rascunho_id": rid, "nova_data": date.today().isoformat(), "motivo": "x"},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 403)
        self.assertIn("já passou", r.get_json()["erro"])
        self.mudar.assert_not_called()

    def test_repassa_para_mudar_com_o_usuario_da_sessao(self):
        self._logar()
        self.mudar.return_value = {"ok": True, "tipo": "enviada", "para": "2026-12-23"}
        r = self.cliente.post(MUDAR, json={"rascunho_id": "42", "nova_data": "2026-12-23", "motivo": " chuva ",
                                           "motorista": "outro", "agent_id": "77", "vehicle_id": 8,
                                           "motorista_nome": "Maria", "avisar_embarcadores": True},
                              headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "tipo": "enviada", "para": "2026-12-23"})
        self.mudar.assert_called_once_with(42, date(2026, 12, 23), usuario="teste", config=CONFIG, motivo=" chuva ",
                                           motorista="outro", agent_id=77, vehicle_id=8, motorista_nome="Maria",
                                           avisar_embarcadores=True)

    def test_campos_ausentes_viram_vazios_e_caixa_so_com_true(self):
        self._logar()
        self.cliente.post(MUDAR, json={"rascunho_id": 42, "nova_data": "2026-12-23", "avisar_embarcadores": "sim"},
                          headers=ORIGEM)
        self.mudar.assert_called_once_with(42, date(2026, 12, 23), usuario="teste", config=CONFIG, motivo="",
                                           motorista="", agent_id=None, vehicle_id=None, motorista_nome=None,
                                           avisar_embarcadores=False)

    def test_recusa_de_negocio_e_200_com_o_motivo(self):
        self._logar()
        self.mudar.return_value = {"ok": False, "erro": "Informe o motivo da mudança de data."}
        r = self.cliente.post(MUDAR, json={"rascunho_id": 42, "nova_data": "2026-12-23"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": False, "erro": "Informe o motivo da mudança de data."})

    def test_checar_repassa_rascunho_e_data(self):
        self._logar("logistica")
        r = self.cliente.post(CHECAR, json={"rascunho_id": 42, "nova_data": "2026-12-23"}, headers=ORIGEM)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "status": "RASCUNHO"})
        self.checar.assert_called_once_with(42, "2026-12-23", config=CONFIG)   # regra 24: lista de carros do novo dia


def _dados_tela(dia, rascunhos):
    """O minimo de buscar_dados_planejamento pra a tela montar o script principal (com mapa)."""
    return {"data_alvo": dia.strftime("%d/%m/%Y"), "data_alvo_iso": dia.isoformat(), "rascunhos": rascunhos,
            "pool": [], "pool_retiradas": [], "retrato_stokki_em": None, "resumo_agendados": [],
            "base": {"lat": -23.5, "lng": -46.6}, "google_maps_key": "chave-falsa", "motoristas": [],
            "lalamove": {}, "resumo_ofertas": {"total": 0, "por_regiao": []}, "disponibilidade_ajustes": {},
            "exige_confirmacao": False, "limite_alerta_caixas": 30, "travas": {"tipos_veiculo": {}},
            "tipos_carga_por_sender": {}}


def _funcao_js(html, nome):
    """Codigo de `function nome(...) {...}` (ou async) do HTML servido, pelas chaves balanceadas."""
    inicio = html.index(f"function {nome}(")
    if html[max(0, inicio - 6):inicio] == "async ":
        inicio -= 6
    i = html.index(") {", inicio) + 2
    nivel = 0
    for j in range(i, len(html)):
        nivel += {"{": 1, "}": -1}.get(html[j], 0)
        if nivel == 0:
            return html[inicio:j + 1]
    raise AssertionError(f"funcao {nome} sem fim")


# Roda as funcoes da janela no node com um DOM de mentira: clique em Confirmar, resposta
# controlada pelo teste (o botao fica desabilitado enquanto ela nao chega).
_JS_CENARIOS = r"""
const els = {};
const el = id => els[id] || (els[id] = { id, value: "", checked: false, disabled: false, textContent: "", hidden: false,
                                         classList: { add() {}, remove() {} } });
let radio = null;
global.document = { getElementById: el, querySelector: s => (s.includes("mudar-data-motorista") ? radio : null),
                    querySelectorAll: () => [] };
global.MOTORISTAS = [{ agent_id: 77, nome: "Maria", vehicle_id: 8 }];
const chamadas = [], alertas = [];
let responder = null, rejeitar = null, recarregou = false;
global.postJSON = (url, corpo) => { chamadas.push([url, corpo]); return new Promise((r, j) => { responder = r; rejeitar = j; }); };
global.VEICULOS = [{ vehicle_id: 8, placa: "ABC1D23", dono: "Maria", rodizio_no_dia: true }];
global.VEICULOS_FALHOU = false;
global.alert = t => alertas.push(t);
global.location = { pathname: "/painel/planejamento", href: "", reload() { recarregou = true; } };
const espera = () => new Promise(r => setTimeout(r, 0));
const enviada = { id: 5, status: "ENVIADO", agent_id: 10 };
const saida = {};
(async () => {
  el("botao-mudar-data-confirmar").textContent = "Mudar e enviar";
  el("mudar-data-dia").value = "2026-12-23";
  el("mudar-data-avisar-embarcadores").checked = false;
  await confirmarMudarData(enviada);
  saida.sem_motivo = { chamadas: chamadas.length, erro: el("mudar-data-erro").textContent };

  el("mudar-data-motivo").value = "  chuva forte ";
  radio = { value: "outro" };
  el("mudar-data-select-motorista").value = "77";
  el("mudar-data-select-veiculo").value = "8";
  let p = confirmarMudarData(enviada);
  await espera();
  saida.durante = { disabled: el("botao-mudar-data-confirmar").disabled, texto: el("botao-mudar-data-confirmar").textContent,
                    cancelar: el("botao-mudar-data-cancelar").disabled, corpo: chamadas[0] };
  confirmarMudarData(enviada);   // 2o clique com o 1o pendente: o botao desabilitado nao chega aqui, mas a funcao tambem nao repete
  responder({ ok: false, erro: "Esta rota já está mudando de data: aguarde terminar." });
  await p; await espera();
  saida.recusa = { disabled: el("botao-mudar-data-confirmar").disabled, texto: el("botao-mudar-data-confirmar").textContent,
                   erro: el("mudar-data-erro").textContent, recarregou, chamadas: chamadas.length };

  radio = { value: "manter" };
  p = confirmarMudarData(enviada); await espera();
  responder({ ok: false, erro: "A rota foi cancelada na Vuupt, mas a data não mudou: x. Ela está em Pendentes de envio de 22/12." });
  await p;
  saida.cancelada = { recarregou, alerta: alertas[alertas.length - 1], disabled: el("botao-mudar-data-confirmar").disabled };

  // C1: sem resposta (502/504 do Caddy, rede) mostra o aviso fixo e reabilita; 400 com {"erro"} mostra o erro
  recarregou = false;
  saida.sem_resposta = [];
  for (const falha of [new SyntaxError("Unexpected token '<', \"<html>\" is not valid JSON"),
                       new TypeError("Failed to fetch"), new Error("agent_id/vehicle_id inválido: x")]) {
    el("botao-mudar-data-confirmar").disabled = false;
    el("botao-mudar-data-confirmar").textContent = "Mudar e enviar";
    p = confirmarMudarData(enviada); await espera();
    rejeitar(falha);
    await p;
    saida.sem_resposta.push({ erro: el("mudar-data-erro").textContent, disabled: el("botao-mudar-data-confirmar").disabled,
                              cancelar: el("botao-mudar-data-cancelar").disabled, texto: el("botao-mudar-data-confirmar").textContent,
                              recarregou });
  }

  // C3: a janela abriu para enviada, mas o servidor mudou como rascunho
  el("botao-mudar-data-confirmar").disabled = false;
  p = confirmarMudarData(enviada); await espera();
  responder({ ok: true, tipo: "rascunho", de: "2026-12-22", para: "2026-12-23", nome: "Litoral", avisos: [] });
  await p;
  saida.desatualizada = alertas[alertas.length - 1];

  recarregou = false;
  el("botao-mudar-data-confirmar").disabled = false;   // janela aberta de novo (abrirMudarData reabilita)
  p = confirmarMudarData({ id: 6, status: "RASCUNHO" }); await espera();
  saida.corpo_rascunho = chamadas[chamadas.length - 1][1];
  responder({ ok: true, tipo: "rascunho", de: "2026-12-22", para: "2026-12-24", nome: "Planejamento - 24/12/2026 - #3", avisos: [] });
  await p;
  saida.ok = { href: location.href, alerta: alertas[alertas.length - 1], recarregou };

  saida.texto_enviada = textoResultadoMudarData({
    ok: true, tipo: "enviada", de: "2026-12-22", para: "2026-12-23", nome: "Litoral",
    reenvio: { ok: false, erro: "Vuupt fora" }, sairam: { "PS-9": "não liberado na Stokki" },
    oferta: { ok: false, erro: "oferta não aberta: clique Ofertar para motoristas no card" },
    aviso: { grupo: true, embarcadores: [{ nome: "Marchef", codigos: ["PS-1", "PS-2"], aviso: "não avisado (caixa desmarcada)" }] },
    avisos: ["Aviso extra"] });
  // C4: o erro do aviso do grupo vai na linha do FALHOU
  saida.grupo_falhou = [
    textoResultadoMudarData({ ok: true, tipo: "enviada", de: "2026-12-22", para: "2026-12-23", nome: "L",
      reenvio: { ok: true }, aviso: { grupo: false, embarcadores: [], erro: "gateway fora" }, avisos: [] }),
    textoResultadoMudarData({ ok: true, tipo: "enviada", de: "2026-12-22", para: "2026-12-23", nome: "L",
      reenvio: { ok: true }, aviso: { grupo: false, embarcadores: [] }, avisos: [] })];
  // C3: rascunho aberto como rascunho nao leva o aviso
  saida.rascunho_normal = textoResultadoMudarData({ ok: true, tipo: "rascunho", de: "2026-12-22", para: "2026-12-23",
                                                    nome: "L", avisos: [] }, false);
  // C2: na janela o carro nao mostra o rodizio do dia da pagina; no card continua
  saida.veiculo = { card: montarSelectVeiculo({ vehicle_id: 8 }), janela: montarSelectVeiculo({ vehicle_id: 8 }, true) };
  saida.checagem =avisosChecagemMudarData({ ok: true, fora_do_dia: [{ codigo: "PS-1" }, { codigo: "PS-2" }],
    agendados: [{ codigo: "PS-3", data: "2026-12-26" }], escolhida_pelo_app: true, motorista_nome: "Fulano",
    publicada: true }, "2026-12-22");
  saida.checagem_erro = avisosChecagemMudarData({ ok: false, erro: "A rota já está nesse dia." }, "2026-12-22");
  saida.historico = [historicoAdiadaHtml({ adiada_de: "2026-12-22", adiada_motivo: "<b>chuva</b>", adiada_por: "ana" }),
                     historicoAdiadaHtml({ adiada_de: "2026-12-22", adiada_motivo: null, adiada_por: "ana" }),
                     historicoAdiadaHtml({ adiada_de: null })];

  // regra 24: rodizio no novo dia, recalculado sem chamar o servidor de novo ao trocar motorista/carro
  global.VEICULOS = [...VEICULOS, { vehicle_id: 5, placa: "RDZ5E55" }, { vehicle_id: 6, placa: "LVR6F66" }];
  const rodizio = () => el("mudar-data-aviso-rodizio").innerHTML;
  const checarCom = async (rota, dia, resposta) => {
    el("mudar-data-dia").value = dia;
    const q = checarMudancaData(rota); await espera();
    const durante = rodizio();
    responder(resposta); await q;
    return durante;
  };
  const comRodizio = { ok: true, carros_em_rodizio: [5, 7], tem_centro_expandido: true };
  const enviada5 = { id: 7, status: "ENVIADO", agent_id: 10, vehicle_id: 5, data_alvo: "2026-12-22" };
  const rz = saida.rodizio = {};
  radio = { value: "manter" };
  await checarCom(enviada5, "2026-12-23", comRodizio);
  rz.manter = rodizio();
  const chamadasAntes = chamadas.length;
  radio = { value: "ofertar" }; mostrarAvisoRodizioMudarData(enviada5); rz.ofertar = rodizio();
  radio = { value: "outro" };
  for (const [nome, valor] of [["outro6", "6"], ["outro5", "5"], ["outro7", "7"], ["outro_sem_carro", ""]]) {
    el("mudar-data-select-veiculo").value = valor; mostrarAvisoRodizioMudarData(enviada5); rz[nome] = rodizio();
  }
  rz.sem_chamar_o_servidor = chamadas.length === chamadasAntes;
  el("mudar-data-select-veiculo").value = "5";
  rz.durante_outro_dia = await checarCom(enviada5, "2026-12-24", comRodizio);   // trocar o dia apaga ate a resposta
  rz.outro5_dia24 = rodizio();
  radio = { value: "manter" };
  await checarCom(enviada5, "2026-12-23", { ...comRodizio, tem_centro_expandido: false });
  rz.sem_centro = [rodizio()];
  radio = { value: "outro" }; el("mudar-data-select-veiculo").value = "5"; mostrarAvisoRodizioMudarData(enviada5);
  rz.sem_centro.push(rodizio());
  radio = null;
  await checarCom({ id: 8, status: "RASCUNHO", vehicle_id: 5, data_alvo: "2026-12-22" }, "2026-12-23", comRodizio);
  rz.rascunho = rodizio();
  await checarCom({ id: 8, status: "RASCUNHO", vehicle_id: 6, data_alvo: "2026-12-22" }, "2026-12-23", comRodizio);
  rz.rascunho_livre = rodizio();
  await checarCom({ id: 8, status: "RASCUNHO", vehicle_id: 5, data_alvo: "2026-12-22" }, "2026-12-23",
                  { ok: false, erro: "A rota já é de 23/12." });
  rz.recusa = rodizio();

  // regra 28: a resposta atrasada da checagem da rota A nao escreve na janela aberta depois para a rota B
  global.RASCUNHOS = [{ id: 21, status: "RASCUNHO", paradas: [], vehicle_id: 5, data_alvo: "2026-12-22" },
                      { id: 22, status: "RASCUNHO", paradas: [], vehicle_id: 6, data_alvo: "2026-12-22" }];
  global.montarSelectMotorista = () => "";
  global.motoristaDaRota = () => "";
  const janela = () => ({ avisos: el("mudar-data-avisos").innerHTML, texto: el("mudar-data-avisos").textContent,
                          rodizio: rodizio() });
  const at = saida.atrasada = {};
  abrirMudarData(21);
  el("mudar-data-dia").value = "2026-12-23";
  const qA = checarMudancaData(RASCUNHOS[0]); await espera();
  const responderA = responder;
  abrirMudarData(22);
  el("mudar-data-dia").value = "2026-12-23";
  const qB = checarMudancaData(RASCUNHOS[1]); await espera();
  at.antes = janela();
  responderA({ ...comRodizio, fora_do_dia: [{ codigo: "PS-A" }] }); await qA;
  at.depois_de_A = janela();
  at.checagem_depois_de_A = checagemMudarData;
  responder({ ok: true, fora_do_dia: [{ codigo: "PS-B" }] }); await qB;
  at.depois_de_B = janela();
  at.checagem_depois_de_B = checagemMudarData;
  console.log(JSON.stringify(saida));
})();
"""


class TestTela(_Base):
    """A janela "Mudar data" no /planejamento (tarefa 6): HTML servido com o rascunho do banco de teste."""

    def setUp(self):
        super().setUp()
        p = mock.patch("regras.corte_roteirizacao.detalhe_corte",
                       return_value={"hhmm": "13:00", "alterado_por": "", "alterado_em": ""})
        p.start()
        self.addCleanup(p.stop)
        self.dia = date.today()
        self.rid = self._rascunho_do_dia(self.dia)

    def _html(self, nivel="operador"):
        self._logar(nivel)
        dados = _dados_tela(self.dia, rascunhos_rota.listar_rascunhos_do_dia(self.dia))
        with mock.patch.object(painel_agentes, "buscar_dados_planejamento", return_value=dados):
            r = self.cliente.get("/planejamento")
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    # sem despejar o HTML inteiro (centenas de KB) na falha
    def _tem(self, html, trecho):
        self.assertTrue(trecho in html, f"falta no HTML: {trecho}")

    def _casa(self, html, padrao):
        self.assertTrue(re.search(padrao, html), f"nada casa no HTML: {padrao}")

    def test_tela_tem_a_janela_e_o_botao(self):
        html = self._html()
        for trecho in ('id="modal-mudar-data"', "botao-mudar-data", "/api/planejamento/mudar-data",
                       "/api/planejamento/checar-mudanca-data", "Avisar embarcadores", "Ofertar para motoristas",
                       "Direcionar para outro", 'id="mudar-data-dia"', 'type="date"'):
            self._tem(html, trecho)
        # janela no padrao das outras (overlay que o foco/Esc do painel ja cobre)
        self._casa(html, r'<div class="modal-overlay-reagendar" id="modal-mudar-data">')
        # o clique no card chega na janela
        self._casa(html, r'classList\.contains\("botao-mudar-data"\)\)\s*\{\s*abrirMudarData\(')
        # URLs pelo postJSON (que poe o BASE_PATH do prefixo), nunca fetch com caminho absoluto
        self.assertIsNone(re.search(r'fetch\(\s*["\'`]/api/planejamento/(mudar-data|checar-mudanca-data)', html))
        self._tem(html, 'postJSON("/api/planejamento/mudar-data"')
        self._tem(html, 'postJSON("/api/planejamento/checar-mudanca-data"')

    def test_caixa_de_embarcadores_nasce_desmarcada(self):
        html = self._html()
        caixas = re.findall(r'<input[^>]*id="mudar-data-avisar-embarcadores"[^>]*>', html)
        self.assertEqual(len(caixas), 1, caixas)
        self.assertIn('type="checkbox"', caixas[0])
        self.assertNotIn("checked", caixas[0])
        # e volta desmarcada toda vez que a janela abre
        self.assertIn('getElementById("mudar-data-avisar-embarcadores").checked = false', _funcao_js(html, "abrirMudarData"))

    def test_nivel_leitura_nao_ve_o_botao_ativo(self):
        self._tem(self._html("leitura"), "const PODE_EDITAR = false;")
        html = self._html("operador")
        self._tem(html, "const PODE_EDITAR = true;")
        # o botao so e montado com PODE_EDITAR (leitura nao ve), em qualquer status de rota
        self._casa(html, r'\$\{PODE_EDITAR \? `<button type="button" class="botao-mudar-data" data-rascunho-id=')

    def test_card_recebe_o_historico(self):
        with closing(rascunhos_rota._conectar()) as conn:
            conn.execute("UPDATE rascunhos_rota SET adiada_de = '2026-12-21', adiada_motivo = 'chuva', "
                         "adiada_por = 'ana' WHERE id = ?", (self.rid,))
            conn.commit()
        html = self._html()
        rascunhos = json.loads(re.search(r"const RASCUNHOS = (.*);\n", html).group(1))
        card = next(r for r in rascunhos if r["id"] == self.rid)
        self.assertEqual((card["adiada_de"], card["adiada_motivo"], card["adiada_por"]), ("2026-12-21", "chuva", "ana"))
        self._tem(html, "${historicoAdiadaHtml(rascunho)}")

    @unittest.skipUnless(shutil.which("node"), "node ausente")
    def test_janela_no_node(self):
        html = self._html()
        codigo = "\n".join(_funcao_js(html, n) for n in (
            "escaparHtml", "diaMesBr", "avisosChecagemMudarData", "textoResultadoMudarData",
            "historicoAdiadaHtml", "confirmarMudarData", "montarSelectVeiculo", "checarMudancaData",
            "carroDaRotaMudarData", "avisoRodizioMudarData", "mostrarAvisoRodizioMudarData", "abrirMudarData"))
        self._tem(html, "let checagemMudarData = null;")
        codigo = ("let checagemMudarData = null;\nlet aberturaMudarData = 0;\nconst DATA_ALVO_ISO = '2026-12-22';\n"
                  + codigo)
        escaparHtml_falso = ("const _escapes = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;', \"'\": '&#39;'};\n"
                             "global.document_escapar = s => String(s).replace(/[&<>\"']/g, c => _escapes[c]);\n")
        # escaparHtml de verdade usa um <div>; no node troca pela mesma regra sem DOM
        codigo = codigo.replace(_funcao_js(html, "escaparHtml"),
                                "function escaparHtml(t) { return document_escapar(t == null ? '' : t); }")
        arq = Path(self._tmp.name) / "janela.js"
        arq.write_text(escaparHtml_falso + codigo + _JS_CENARIOS, encoding="utf-8")
        r = subprocess.run(["node", str(arq)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(r.stdout)

        # motivo vazio em rota enviada: avisa na janela e nao chama o servidor
        self.assertEqual(s["sem_motivo"], {"chamadas": 0, "erro": "Informe o motivo da mudança de data."})
        # do clique ate a resposta: confirmar e cancelar desabilitados, "Mudando..."
        self.assertEqual((s["durante"]["disabled"], s["durante"]["texto"], s["durante"]["cancelar"]),
                         (True, "Mudando...", True))
        self.assertEqual(s["durante"]["corpo"], [MUDAR, {
            "rascunho_id": 5, "nova_data": "2026-12-23", "motivo": "chuva forte", "motorista": "outro",
            "agent_id": 77, "vehicle_id": 8, "motorista_nome": "Maria", "avisar_embarcadores": False}])
        # recusa comum: so mostra na janela e reabilita (o 2o clique pendente nao gerou outra chamada)
        self.assertEqual(s["recusa"], {"disabled": False, "texto": "Mudar e enviar",
                                       "erro": "Esta rota já está mudando de data: aguarde terminar.",
                                       "recarregou": False, "chamadas": 1})
        # cancelou na Vuupt e a data nao mudou: mostra e recarrega
        self.assertTrue(s["cancelada"]["recarregou"])
        self.assertTrue(s["cancelada"]["disabled"])   # a pagina vai recarregar: nao reabilita
        self.assertIn("A rota foi cancelada na Vuupt", s["cancelada"]["alerta"])
        # C1: 502/504/rede = aviso fixo, nunca "Unexpected token <"; 400 com {"erro"} mostra o erro; sempre reabilita
        reabilitado = {"disabled": False, "cancelar": False, "texto": "Mudar e enviar", "recarregou": False}
        self.assertEqual(s["sem_resposta"], [dict(reabilitado, erro=SEM_RESPOSTA), dict(reabilitado, erro=SEM_RESPOSTA),
                                             dict(reabilitado, erro="agent_id/vehicle_id inválido: x")])
        # C3: janela de enviada, servidor mudou como rascunho
        self.assertIn("Atenção: a rota não estava mais enviada. Mudou só o dia; ela está em Pendentes de envio "
                      "de 23/12.", s["desatualizada"])
        self.assertNotIn("Atenção", s["rascunho_normal"])
        self.assertNotIn("Atenção", s["ok"]["alerta"])
        # C4
        self.assertIn("FALHOU o aviso no grupo Rotas canceladas -- avise o Atendimento. Erro: gateway fora",
                      s["grupo_falhou"][0])
        self.assertIn("FALHOU o aviso no grupo Rotas canceladas -- avise o Atendimento.\n", s["grupo_falhou"][1])
        self.assertNotIn("Erro:", s["grupo_falhou"][1])
        # C2
        self.assertIn("(rodízio no dia)", s["veiculo"]["card"])
        self.assertNotIn("rodízio", s["veiculo"]["janela"])
        self.assertIn("ABC1D23 — Maria</option>", s["veiculo"]["janela"])
        abrir = _funcao_js(html, "abrirMudarData")
        self.assertEqual(len(re.findall(r"montarSelectVeiculo\(", abrir)), 2)
        self.assertEqual(len(re.findall(r"montarSelectVeiculo\(\{[^}]*\}, true\)", abrir)), 2)
        # rascunho: so o dia; sucesso vai pro novo dia na propria tela
        self.assertEqual(s["corpo_rascunho"], {"rascunho_id": 6, "nova_data": "2026-12-23"})
        self.assertEqual(s["ok"]["href"], "/painel/planejamento?data=2026-12-24")
        self.assertIn("de 22/12 para 24/12", s["ok"]["alerta"])
        self.assertIn("Planejamento - 24/12/2026 - #3", s["ok"]["alerta"])

        t = s["texto_enviada"]
        for trecho in ("de 22/12 para 23/12", "Litoral", "Vuupt fora", "Pendentes de envio de 23/12",
                       "• PS-9: não liberado na Stokki", "oferta não aberta", "Aviso postado no grupo Rotas canceladas.",
                       "• Marchef (2): não avisado (caixa desmarcada)", "Aviso extra"):
            self.assertIn(trecho, t)
        self.assertEqual(s["checagem"], [
            "2 pedido(s) de região com dia fixo ficam fora do dia de visita: PS-1, PS-2",
            "1 pedido(s) com agendamento para outra data: PS-3 (26/12)",
            "Fulano escolheu esta rota pelo app para 22/12",
            "Esta rota está publicada para motoristas: a publicação será retirada"])
        self.assertEqual(s["checagem_erro"], ["A rota já está nesse dia."])
        self.assertEqual(s["historico"][0],
                         '<span class="selo-tarde selo-adiada" title="por ana">Adiada de 22/12: &lt;b&gt;chuva&lt;/b&gt;</span>')
        self.assertIn(">Veio de 22/12</span>", s["historico"][1])
        self.assertEqual(s["historico"][2], "")

        # regra 24: rodizio no novo dia (so avisa, nao trava)
        def aviso(placa, dia="23/12"):
            return f"<div>A placa {placa} está no rodízio em {dia} e a rota tem parada no Centro Expandido.</div>"
        rz = s["rodizio"]
        self.assertEqual(rz["manter"], aviso("RDZ5E55"))
        self.assertEqual(rz["ofertar"], "")
        self.assertEqual(rz["outro6"], "")
        self.assertEqual(rz["outro5"], aviso("RDZ5E55"))
        self.assertEqual(rz["outro7"], aviso("do carro escolhido"))   # em rodizio, placa fora de VEICULOS
        self.assertEqual(rz["outro_sem_carro"], "")
        self.assertTrue(rz["sem_chamar_o_servidor"])
        self.assertEqual(rz["durante_outro_dia"], "")
        self.assertEqual(rz["outro5_dia24"], aviso("RDZ5E55", "24/12"))
        self.assertEqual(rz["sem_centro"], ["", ""])
        self.assertEqual(rz["rascunho"], aviso("RDZ5E55"))
        self.assertEqual(rz["rascunho_livre"], "")
        self.assertEqual(rz["recusa"], "")
        # abrir a janela zera o aviso; trocar o radio, o motorista ou o carro recalcula
        self._tem(abrir, "checagemMudarData = null;")
        self._tem(abrir, 'document.getElementById("mudar-data-aviso-rodizio").innerHTML = "";')
        self._casa(abrir, r"el\.onchange = \(\) => \{[^}]*mostrarAvisoRodizioMudarData\(r\);")
        self._casa(abrir, r"selectMotorista\.onchange = \(\) => \{[^}]*\}[^}]*mostrarAvisoRodizioMudarData\(r\);\s*\};")
        self._tem(abrir, "selectVeiculo.onchange = () => mostrarAvisoRodizioMudarData(r);")
        self._tem(html, 'id="mudar-data-aviso-rodizio"')

        # regra 28: com a rota B aberta no mesmo dia, a resposta atrasada da rota A nao muda nada
        at = s["atrasada"]
        self.assertEqual(at["antes"], {"avisos": "", "texto": "Conferindo o novo dia...", "rodizio": ""})
        self.assertEqual(at["depois_de_A"], at["antes"])
        self.assertIsNone(at["checagem_depois_de_A"])
        # a resposta de B, depois, escreve normalmente
        self.assertEqual(at["depois_de_B"]["avisos"],
                         "<div>1 pedido(s) de região com dia fixo ficam fora do dia de visita: PS-B</div>")
        self.assertEqual(at["checagem_depois_de_B"],
                         {"dia": "2026-12-23", "resp": {"ok": True, "fora_do_dia": [{"codigo": "PS-B"}]}})
        self._tem(html, "let aberturaMudarData = 0;")

    @unittest.skipUnless(shutil.which("node"), "node ausente")
    def test_postjson_de_verdade_entrega_os_erros_que_a_janela_separa(self):
        # C1: o confirmarMudarData separa pelo tipo do erro que o postJSON real deixa passar
        js = _funcao_js(self._html(), "postJSON") + r"""
const BASE_PATH = "/painel";
const casos = {
  "400": () => Promise.resolve({ ok: false, json: async () => ({ erro: "Data inválida: 23/12" }) }),
  "502": () => Promise.resolve({ ok: false, json: async () => JSON.parse("<html>502 Bad Gateway</html>") }),
  "rede": () => Promise.reject(new TypeError("Failed to fetch")),
};
(async () => {
  const saida = {};
  for (const [nome, resposta] of Object.entries(casos)) {
    global.fetch = resposta;
    try { await postJSON("/api/planejamento/mudar-data", {}); saida[nome] = "sem erro"; }
    catch (e) { saida[nome] = [e.constructor.name, e.message]; }
  }
  console.log(JSON.stringify(saida));
})();
"""
        arq = Path(self._tmp.name) / "postjson.js"
        arq.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", str(arq)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(r.stdout)
        self.assertEqual(s["400"], ["Error", "Data inválida: 23/12"])
        self.assertEqual(s["502"][0], "SyntaxError")
        self.assertEqual(s["rede"][0], "TypeError")


FORA = [{"service_id": 1, "codigo": "#PS-1", "data_alvo": "2026-12-23", "rota": "Planejamento - 23/12/2026 - #1"},
        {"service_id": 2, "codigo": "#PS-2", "data_alvo": "2026-12-24", "rota": "<b>Litoral</b>"}]


class TestTelaRotaDeOutroDia(TestTela):
    """Regra 23 (22/12): o pool diz quantos pedidos ficaram fora por já estarem em rota de outro dia."""
    # os da janela ja rodam na classe mae
    test_tela_tem_a_janela_e_o_botao = test_caixa_de_embarcadores_nasce_desmarcada = None
    test_nivel_leitura_nao_ve_o_botao_ativo = test_card_recebe_o_historico = None
    test_janela_no_node = test_postjson_de_verdade_entrega_os_erros_que_a_janela_separa = None

    def _html_com(self, fora):
        self._logar()
        dados = dict(_dados_tela(self.dia, rascunhos_rota.listar_rascunhos_do_dia(self.dia)), em_rota_de_outro_dia=fora)
        with mock.patch.object(painel_agentes, "buscar_dados_planejamento", return_value=dados):
            r = self.cliente.get("/planejamento")
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def test_html_traz_a_lista_e_o_texto(self):
        html = self._html_com(FORA)
        self.assertEqual(json.loads(re.search(r"const EM_ROTA_DE_OUTRO_DIA = (.*);\n", html).group(1)), FORA)
        self._tem(html, 'id="fora-pool-outro-dia"')
        self._tem(html, "fora do Pool: já estão em rota de outro dia")
        # na carga e no "Atualizar" do pool, pela mesma funcao
        self._tem(html, "renderizarForaPoolOutroDia(EM_ROTA_DE_OUTRO_DIA);")
        self._tem(html, "renderizarForaPoolOutroDia(dados.em_rota_de_outro_dia);")

    def test_api_do_pool_traz_a_lista(self):
        self._logar()
        resultado = {"pool": [], "em_rota_de_outro_dia": FORA, "pool_retiradas": [], "retrato_stokki_em": None,
                     "retrato_stokki": {}, "resumo_agendados": []}
        with mock.patch.object(painel_agentes, "buscar_pool_e_agendados", return_value=resultado):
            r = self.cliente.get(f"/api/planejamento/pool?data={self.dia.isoformat()}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["em_rota_de_outro_dia"], FORA)

    @unittest.skipUnless(shutil.which("node"), "node ausente")
    def test_linha_no_node(self):
        html = self._html_com(FORA)
        codigo = "\n".join(_funcao_js(html, n) for n in ("diaMesBr", "foraPoolOutroDiaHtml", "renderizarForaPoolOutroDia"))
        js = r"""
const _escapes = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
function escaparHtml(t) { return String(t == null ? '' : t).replace(/[&<>"']/g, c => _escapes[c]); }
const el = { innerHTML: "x", hidden: false };
global.document = { getElementById: id => (id === "fora-pool-outro-dia" ? el : null) };
""" + codigo + r"""
const saida = { html: foraPoolOutroDiaHtml(LISTA), vazio: foraPoolOutroDiaHtml([]), nulo: foraPoolOutroDiaHtml(null) };
renderizarForaPoolOutroDia(LISTA); saida.cheio = { html: el.innerHTML, hidden: el.hidden };
renderizarForaPoolOutroDia([]); saida.limpo = { html: el.innerHTML, hidden: el.hidden };
console.log(JSON.stringify(saida));
""".replace("LISTA", json.dumps(FORA))
        arq = Path(self._tmp.name) / "fora_pool.js"
        arq.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", str(arq)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(r.stdout)
        self.assertEqual(s["html"], '<span title="PS-1 (23/12, Planejamento - 23/12/2026 - #1); PS-2 (24/12, '
                                    '&lt;b&gt;Litoral&lt;/b&gt;)">2 pedido(s) fora do Pool: já estão em rota de '
                                    'outro dia</span>')
        self.assertEqual((s["vazio"], s["nulo"]), ("", ""))
        self.assertEqual(s["cheio"], {"html": s["html"], "hidden": False})
        self.assertEqual(s["limpo"], {"html": "", "hidden": True})

    @unittest.skipUnless(shutil.which("node"), "node ausente")
    def test_scripts_da_pagina_tem_sintaxe_valida(self):
        html = self._html_com(FORA)
        scripts = re.findall(r"<script(?![^>]*\b(?:src|type)=)[^>]*>(.*?)</script>", html, re.S)
        self.assertTrue(scripts)
        for n, corpo in enumerate(scripts):
            arq = Path(self._tmp.name) / f"s{n}.js"
            arq.write_text(corpo, encoding="utf-8")
            r = subprocess.run(["node", "--check", str(arq)], capture_output=True, text=True, encoding="utf-8",
                               timeout=60)
            self.assertEqual(r.returncode, 0, f"script {n}: {r.stderr[:600]}")


if __name__ == "__main__":
    unittest.main()

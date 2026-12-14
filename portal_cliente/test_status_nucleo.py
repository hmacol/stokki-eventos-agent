# -*- coding: utf-8 -*-
"""
Status do pedido no portal pelo que o NÚCLEO registrou (Hugo, 14/12: "Programado" confundia o
cliente). Em rota = o carro saiu; Próxima entrega = o motorista está indo pra aquele cliente;
em rota que ainda não saiu = "Aguardando saída". Chave portal_cliente.status_nucleo.ativo.

    py -3.11 -m unittest portal_cliente.test_status_nucleo
"""
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chaves_sistema  # noqa: E402
import dados_cliente as dc  # noqa: E402

HOJE = date(2026, 12, 14)
REMETENTE = 100


def _servico(sid, status="assigned", **extra):
    return {"id": sid, "code": f"PS-{sid}", "sender_id": REMETENTE, "status": status,
            "status_done": None, "failed_reason_id": None, "dimension_3": 1,
            "address": "Rua X 10, Sao Paulo - SP", "completed_at": None,
            "customer": {"data": {"name": "DESTINO"}}, **extra}


def _rota(rota_id, *servicos, started_at=None):
    utc = datetime.combine(HOJE, datetime.min.time()).replace(hour=11)   # 08:00 em SP
    return {"id": rota_id, "name": f"Rota {rota_id}", "status": "scheduled", "agent_id": None,
            "start_at": utc.strftime("%Y-%m-%d %H:%M:%S"), "started_at": started_at,
            "services": {"data": list(servicos)}}


class StatusNucleoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "dados.db"
        conn = sqlite3.connect(self.db)
        conn.executescript("""
            CREATE TABLE nucleo_rotas (id INTEGER PRIMARY KEY, vuupt_route_id INTEGER, status TEXT,
                                       iniciada_em TEXT);
            CREATE TABLE nucleo_paradas (id INTEGER PRIMARY KEY, rota_id INTEGER, service_id INTEGER,
                                         situacao TEXT, failed_reason_id INTEGER, completed_at TEXT);
        """)
        conn.commit()
        conn.close()
        p = mock.patch.object(dc, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(dc, "nf_por_codigo", lambda codigos: {})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def _nucleo(self, rota_id, paradas, iniciada=None, status="PLANEJADA"):
        """paradas: {service_id: situacao} ou {service_id: (situacao, completed_at)}."""
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO nucleo_rotas (id, vuupt_route_id, status, iniciada_em) VALUES (?,?,?,?)",
                     (rota_id, rota_id, status, iniciada))
        for sid, sit in paradas.items():
            sit, feito = sit if isinstance(sit, tuple) else (sit, None)
            conn.execute("INSERT INTO nucleo_paradas (rota_id, service_id, situacao, completed_at) VALUES (?,?,?,?)",
                         (rota_id, sid, sit, feito))
        conn.commit()
        conn.close()

    def _linhas(self, *rotas, ligado=True):
        return {p["service_id"]: p for p in dc.linhas_das_rotas(list(rotas), REMETENTE, {}, {}, status_nucleo=ligado)}

    def test_hora_da_saida_vem_do_nucleo_quando_a_vuupt_nao_tem(self):
        self._nucleo(1, {11: "PENDENTE"}, iniciada="2026-12-14 06:12:00", status="EM_ROTA")
        p = self._linhas(_rota(1, _servico(11)))[11]                      # rota sem started_at
        self.assertEqual((p["situacao"], p["rota_iniciada_em"]), ("em_rota", "06:12"))

    def test_hora_da_vuupt_continua_valendo_quando_existe(self):
        self._nucleo(1, {11: "PENDENTE"}, iniciada="2026-12-14 06:12:00", status="EM_ROTA")
        rota = _rota(1, _servico(11), started_at="2026-12-14 09:30:00")   # UTC = 06:30 local
        self.assertEqual(self._linhas(rota)[11]["rota_iniciada_em"], "06:30")

    def test_hora_do_nucleo_fora_do_formato_fica_vazia(self):
        self._nucleo(1, {11: "PENDENTE"}, iniciada="ontem", status="EM_ROTA")
        self.assertEqual(self._linhas(_rota(1, _servico(11)))[11]["rota_iniciada_em"], "")

    def test_pedidos_finais_marca_cancelado_na_stokki(self):
        self._nucleo(1, {11: "PENDENTE", 12: "PENDENTE"}, iniciada="2026-12-14 06:12:00", status="EM_ROTA")
        with mock.patch.object(dc, "cancelados_na_stokki", return_value={"PS-11"}):
            finais = dc.pedidos_finais_das_rotas([_rota(1, _servico(11), _servico(12))],
                                                 REMETENTE, {}, HOJE, do_nucleo=False)
        sit = {p["service_id"]: p["situacao"] for p in finais}
        self.assertEqual(sit, {11: "cancelado", 12: "em_rota"})

    def test_rotas_do_dia_escolhe_a_fonte_pela_chave(self):
        with mock.patch.object(dc.fonte_nucleo, "ligada", return_value=True), \
             mock.patch.object(dc.fonte_nucleo, "rotas_periodo", return_value=["N"]) as rp, \
             mock.patch.object(dc, "buscar_rotas_do_dia") as vu:
            self.assertEqual(dc.rotas_do_dia({}, HOJE), (["N"], True))
        rp.assert_called_once()
        vu.assert_not_called()

    def test_desligado_fica_como_sempre(self):
        self._nucleo(1, {11: "PENDENTE", 12: "EM_DESLOCAMENTO"}, iniciada="2026-12-14 08:05:00")
        l = self._linhas(_rota(1, _servico(11), _servico(12, "on_route"), started_at="2026-12-14 11:05:00"), ligado=False)
        self.assertEqual((l[11]["situacao"], l[11]["situacao_rotulo"]), ("programado", "Programado"))
        self.assertEqual(l[12]["situacao"], "em_rota")

    def test_rota_que_nao_saiu_vira_aguardando_saida_com_a_hora(self):
        self._nucleo(1, {11: "PENDENTE"})
        p = self._linhas(_rota(1, _servico(11)))[11]
        self.assertEqual((p["situacao"], p["situacao_rotulo"]), ("programado", "Aguardando saída"))
        self.assertIn("saída 08:00", p["detalhe"])

    def test_carro_saiu_todo_pedido_da_rota_fica_em_rota(self):
        self._nucleo(1, {11: "PENDENTE", 12: "PENDENTE"}, iniciada="2026-12-14 08:05:00", status="EM_ROTA")
        l = self._linhas(_rota(1, _servico(11), _servico(12)))
        self.assertEqual({p["situacao"] for p in l.values()}, {"em_rota"})
        self.assertEqual(l[11]["situacao_rotulo"], "Em rota")

    def test_motorista_indo_ou_no_local_e_proxima_entrega(self):
        self._nucleo(1, {11: "EM_DESLOCAMENTO", 12: "EM_ROTA", 13: "PENDENTE"}, iniciada="2026-12-14 08:05:00")
        l = self._linhas(_rota(1, _servico(11), _servico(12), _servico(13)))
        self.assertEqual((l[11]["situacao"], l[11]["situacao_rotulo"]), ("proxima_entrega", "Próxima entrega"))
        self.assertIn("a caminho", l[11]["detalhe"])
        self.assertEqual(l[12]["situacao"], "proxima_entrega")
        self.assertIn("no local", l[12]["detalhe"])
        self.assertEqual(l[13]["situacao"], "em_rota")

    def test_baixa_do_nucleo_vale_antes_de_chegar_na_vuupt(self):
        self._nucleo(1, {11: ("ENTREGUE", "2026-12-14 10:30:00"), 12: ("INSUCESSO", "2026-12-14 11:00:00")},
                     iniciada="2026-12-14 08:05:00")
        l = self._linhas(_rota(1, _servico(11), _servico(12, failed_reason_id=5452)))
        self.assertEqual((l[11]["situacao"], l[11]["concluido_em"]), ("entregue", "10:30"))
        self.assertEqual((l[12]["situacao"], l[12]["failed_reason_id"]), ("insucesso", 5452))

    def test_vuupt_mais_adiantada_vale_ela(self):
        # espelho do núcleo atrasado (rota fora do app, ou baixa pela Torre direto na Vuupt)
        self._nucleo(1, {11: "PENDENTE", 12: "PENDENTE"})
        l = self._linhas(_rota(1, _servico(11, "done", completed_at="2026-12-14 13:30:00"), _servico(12, "on_route"),
                               started_at="2026-12-14 11:05:00"))
        self.assertEqual(l[11]["situacao"], "entregue")
        self.assertEqual(l[12]["situacao"], "proxima_entrega")

    def test_resultado_do_nucleo_vale_quando_os_dois_ja_fecharam(self):
        # app registrou insucesso; a cópia na Vuupt ainda diz sucesso
        self._nucleo(1, {11: ("INSUCESSO", "2026-12-14 11:00:00")}, iniciada="2026-12-14 08:05:00")
        p = self._linhas(_rota(1, _servico(11, "done", status_done="success", completed_at="2026-12-14 14:30:00")))[11]
        self.assertEqual((p["situacao"], p["concluido_em"]), ("insucesso", "11:00"))

    def test_id_de_rota_estranho_nao_quebra_a_tela(self):
        rota = _rota(1, _servico(11, "on_route"))
        rota["id"] = "abc"
        self.assertEqual(self._linhas(rota)[11]["situacao"], "proxima_entrega")

    def test_rota_que_o_nucleo_nao_conhece_segue_a_vuupt_com_os_nomes_novos(self):
        l = self._linhas(_rota(1, _servico(11), _servico(12, "on_route"), started_at="2026-12-14 11:05:00"),
                         _rota(2, _servico(21)))
        self.assertEqual(l[11]["situacao"], "em_rota")
        self.assertEqual(l[12]["situacao"], "proxima_entrega")
        self.assertEqual((l[21]["situacao"], l[21]["situacao_rotulo"]), ("programado", "Aguardando saída"))

    def test_parada_tirada_da_rota_no_nucleo_nao_muda_o_servico(self):
        self._nucleo(1, {11: "CANCELADA"})
        self.assertEqual(self._linhas(_rota(1, _servico(11)))[11]["situacao"], "programado")

    def test_sem_as_tabelas_do_nucleo_a_tela_nao_quebra(self):
        with mock.patch.object(dc, "DB_PATH", Path(self._tmp.name) / "vazio.db"):
            p = self._linhas(_rota(1, _servico(11, "on_route")))[11]
        self.assertEqual(p["situacao"], "proxima_entrega")

    def test_indicador_em_rota_soma_a_proxima_entrega(self):
        self._nucleo(1, {11: "EM_DESLOCAMENTO", 12: "PENDENTE"}, iniciada="2026-12-14 08:05:00")
        l = self._linhas(_rota(1, _servico(11), _servico(12)))
        k = dc._kpis(list(l.values()), [])
        self.assertEqual((k["em_rota"], k["proxima_entrega"], k["rotas_em_andamento"]), (2, 1, 1))

    def test_chave_nasce_desligada(self):
        self.assertFalse(chaves_sistema.CATALOGO["portal_cliente.status_nucleo.ativo"]["padrao"])
        with mock.patch.dict("os.environ", {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}):
            chaves_sistema.limpar_cache()
            self.assertFalse(dc.status_pelo_nucleo({}))
            self.assertTrue(dc.status_pelo_nucleo({"portal_cliente": {"status_nucleo": {"ativo": True}}}))


if __name__ == "__main__":
    unittest.main()

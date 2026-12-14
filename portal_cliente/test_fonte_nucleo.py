# -*- coding: utf-8 -*-
"""
Acompanhamento do portal lido do núcleo (chave portal_cliente.fonte_nucleo.ativo; Hugo, 14/12:
PS-42486 e PS-42961 apareciam como "Aguardando saída" sem nada vivo no núcleo). Sem rede, banco
temporário.

    py -3.11 -m unittest portal_cliente.test_fonte_nucleo
"""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import dados_cliente as dc  # noqa: E402
from nucleo import banco  # noqa: E402
from portal_cliente import fonte_nucleo as fn  # noqa: E402

HOJE = date(2026, 12, 14)
REMETENTE = 100
NAO_COLETADO = 5744


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        p = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        p = mock.patch.object(dc, "nf_por_codigo", lambda codigos: {})
        p.start()
        self.addCleanup(p.stop)
        dc.limpar_caches()

    def _pedido(self, codigo, status=banco.PEDIDO_ABERTO, service_id=None, sender=REMETENTE, nome="DESTINO LTDA"):
        self.conn.execute(
            "INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, titulo, destinatario_nome, endereco, sender_id, "
            "caixas, status) VALUES (?,?,?,?,?,?,?,?)",
            (codigo, service_id, f"#{codigo} - {nome}", nome, "Rua X 10, Sao Paulo - SP", sender, 3, status))
        self.conn.commit()

    def _rota(self, rota_id, data=HOJE, status=banco.ROTA_PLANEJADA, iniciada=None):
        cur = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, nome, vuupt_route_id, status, agent_id, start_at, iniciada_em) "
            "VALUES (?,?,?,?,?,?,?)",
            (data.isoformat(), f"Planejamento #{rota_id}", rota_id, status, 47, f"{data.isoformat()} 06:00:00", iniciada))
        self.conn.commit()
        return cur.lastrowid

    def _parada(self, rota, service_id, codigo, situacao=banco.PARADA_PENDENTE, completed_at=None, failed=None):
        self.conn.execute(
            "INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, titulo, sender_id, situacao, "
            "completed_at, failed_reason_id) VALUES (?,?,?,?,?,?,?,?,?)",
            (rota, service_id, service_id, codigo, f"#{codigo} - DESTINO LTDA", REMETENTE, situacao, completed_at, failed))
        self.conn.commit()


class RotasDoNucleoTest(_Base):
    def test_rota_traz_o_cadastro_do_pedido_e_o_resultado_da_parada(self):
        self._pedido("PS-1", status=banco.PEDIDO_ENTREGUE, service_id=1)
        rid = self._rota(900)
        self._parada(rid, 1, "PS-1", banco.PARADA_ENTREGUE, "2026-12-14 09:00:00")
        (rota,) = fn.rotas_periodo(HOJE, HOJE)
        linhas = dc.linhas_das_rotas([rota], REMETENTE, {}, {})
        self.assertEqual(len(linhas), 1)
        p = linhas[0]
        self.assertEqual((p["situacao"], p["destinatario"], p["volumes"]), ("entregue", "DESTINO LTDA", 3))
        self.assertIn("Rua X 10", p["endereco_completo"])

    def test_rota_iniciada_no_nucleo_marca_em_rota(self):
        self._pedido("PS-2", service_id=2)
        rid = self._rota(901, status=banco.ROTA_EM_ROTA, iniciada="2026-12-14 07:00:00")
        self._parada(rid, 2, "PS-2")
        (rota,) = fn.rotas_periodo(HOJE, HOJE)
        (p,) = dc.linhas_das_rotas([rota], REMETENTE, {}, {}, status_nucleo=True)
        self.assertEqual(p["situacao"], "em_rota")

    def test_rota_de_outro_dia_fica_de_fora(self):
        rid = self._rota(902, data=date(2026, 12, 13))
        self._parada(rid, 3, "PS-3")
        self.assertEqual(fn.rotas_periodo(HOJE, HOJE), [])


class SemRotaTest(_Base):
    def test_so_aberto_do_embarcador_entra(self):
        self._pedido("PS-10", service_id=10)
        self._pedido("PS-11", status=banco.PEDIDO_INSUCESSO, service_id=11)   # fechado: nao e "aguardando saida"
        self._pedido("PS-12", service_id=12, sender=999)                      # de outro embarcador
        codigos = [s["code"] for s in fn.sem_rota((REMETENTE,))]
        self.assertEqual(codigos, ["#PS-10"])


class SemServicoVivoNaVuuptTest(_Base):
    """O caso do Hugo: pedido com tentativas encerradas no núcleo não aparece como aguardando saída,
    mesmo que a Vuupt ainda tenha algo not_assigned para o código."""

    def test_pedido_encerrado_nao_vira_aguardando_saida(self):
        for cod, sid in (("PS-42486-R2", 55269470), ("PS-42486", 55026543)):
            self._pedido(cod, status=banco.PEDIDO_INSUCESSO, service_id=sid)
        vuupt = mock.Mock()
        vuupt.listar_servicos.side_effect = AssertionError("fonte nucleo nao pode consultar a Vuupt")
        with mock.patch.object(fn, "ligada", return_value=True):
            do_dia, futuros = dc._coletar_sem_rota(vuupt, REMETENTE, HOJE, {}, {})
        self.assertEqual((do_dia, futuros), ([], []))

    def test_pedido_aberto_aparece_aguardando_roteirizacao(self):
        self._pedido("PS-20", service_id=20)
        with mock.patch.object(fn, "ligada", return_value=True):
            do_dia, _ = dc._coletar_sem_rota(mock.Mock(), REMETENTE, HOJE, {}, {})
        self.assertEqual([(p["codigo"], p["situacao"]) for p in do_dia], [("#PS-20", "aguardando_saida")])


class NaoColetadoTest(unittest.TestCase):
    def _insucesso(self, motivo):
        return {"codigo": "#PS-30", "sender_id": REMETENTE, "situacao": "insucesso", "situacao_rotulo": "Insucesso",
                "failed_reason_id": motivo, "data": "2026-12-14", "data_rotulo": "", "motivo": "x",
                "concluido_em": "", "rota": ""}

    def test_fonte_vuupt_esconde_nao_coletado(self):
        (p,) = dc.unir_tentativas([self._insucesso(NAO_COLETADO)], HOJE)
        self.assertEqual(p["situacao"], "aguardando_saida")

    def test_fonte_nucleo_mostra_nao_coletado_como_insucesso(self):
        (p,) = dc.unir_tentativas([self._insucesso(NAO_COLETADO)], HOJE, esconder_nao_coletado=False)
        self.assertEqual(p["situacao"], "insucesso")


class HistoricoTest(_Base):
    def test_conta_entregues_insucessos_e_primeira_tentativa(self):
        for cod, sid, st in (("PS-40", 40, banco.PEDIDO_ENTREGUE), ("PS-41-R1", 41, banco.PEDIDO_ENTREGUE),
                             ("PS-42", 42, banco.PEDIDO_INSUCESSO)):
            self._pedido(cod, status=st, service_id=sid)
            self.conn.execute(
                "INSERT INTO nucleo_servicos (vuupt_service_id, codigo, status, concluido_em) VALUES (?,?,?,?)",
                (sid, cod, st, "2026-12-10 10:00:00"))
        self.conn.commit()
        self.assertEqual(fn.historico(REMETENTE, HOJE, 30), {"entregues": 2, "insucessos": 1, "primeira": 1})


if __name__ == "__main__":
    unittest.main()

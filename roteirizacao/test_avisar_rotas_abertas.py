# -*- coding: utf-8 -*-
import unittest
from datetime import date
from unittest import mock

import avisar_rotas_abertas as a

HOJE = date(2026, 12, 9)


def _rota(rid, agente, inicio, servicos, status="assigned"):
    return {"id": rid, "status": status, "agent_id": agente, "start_at": inicio,
            "services": {"data": [{"id": i, "code": c, "status": s} for i, (c, s) in enumerate(servicos, 1)]}}


class RotasAbertasTest(unittest.TestCase):
    def test_janela_de_tres_dias_e_so_servico_aberto(self):
        rotas = [
            _rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned"), ("#PS-2", "done"), ("PS-3", "canceled")]),
            _rota(2, 50, "2026-12-06 12:00:00", [("#PS-4", "on_route")]),
            _rota(3, 50, "2026-12-05 12:00:00", [("#PS-5", "assigned")]),   # 4 dias: fora
            _rota(4, 50, "2026-12-09 12:00:00", [("#PS-6", "assigned")]),   # hoje: fora
            _rota(5, 50, "2026-12-08 12:00:00", [("#PS-7", "assigned")], status="finished"),
            _rota(6, 50, "2026-12-08 12:00:00", [("#PS-8", "done")]),       # nada aberto
            _rota(7, a.AGENTE_LALAMOVE, "2026-12-08 12:00:00", [("#PS-9", "assigned")]),
            _rota(8, a.AGENTE_DO_TOKEN, "2026-12-08 12:00:00", [("#PS-10", "assigned")]),
            _rota(9, None, "2026-12-08 12:00:00", [("#PS-11", "assigned")]),
            _rota(10, 50, "2026-12-08 12:00:00", [("#PS-12", "assigned")], status="canceled"),
        ]
        self.assertEqual(a.rotas_abertas_por_agente(rotas, HOJE), {50: [
            {"rota_id": 2, "data": date(2026, 12, 6), "codigos": ["PS-4"]},
            {"rota_id": 1, "data": date(2026, 12, 8), "codigos": ["PS-1"]}]})

    def test_data_da_rota_e_a_local(self):
        # 01:30 UTC de 09/12 = 22:30 de 08/12: e rota de ontem, entra
        rotas = [_rota(1, 50, "2026-12-09 01:30:00", [("#PS-1", "assigned")])]
        self.assertEqual(a.rotas_abertas_por_agente(rotas, HOJE)[50][0]["data"], date(2026, 12, 8))

    def test_servico_sem_codigo_conta_como_aberto(self):
        rotas = [_rota(1, 50, "2026-12-08 12:00:00", [(None, "assigned")])]
        self.assertEqual(a.rotas_abertas_por_agente(rotas, HOJE)[50][0]["codigos"], ["sem código"])


class TextoTest(unittest.TestCase):
    def test_uma_rota(self):
        self.assertEqual(
            a.texto_rota_aberta("Iago Mendes", [{"rota_id": 1, "data": date(2026, 12, 8),
                                                 "codigos": ["PS-46005", "PS-46047", "PS-46076"]}]),
            "Olá, Iago. A rota de 08/12 ainda tem 3 pedidos sem baixa: PS-46005, PS-46047 e PS-46076.\n"
            "Sem a baixa a rota não é encerrada e não entra na contabilização do seu financeiro.\n"
            "Dê a baixa no app o quanto antes.")

    def test_um_pedido_no_singular(self):
        self.assertIn("ainda tem 1 pedido sem baixa: PS-1.", a.texto_rota_aberta("Ana", [
            {"rota_id": 1, "data": date(2026, 12, 8), "codigos": ["PS-1"]}]))

    def test_varias_rotas_e_corte_de_codigos(self):
        t = a.texto_rota_aberta("Ana Lima", [
            {"rota_id": 1, "data": date(2026, 12, 7), "codigos": [f"PS-{i}" for i in range(1, 11)]},
            {"rota_id": 2, "data": date(2026, 12, 8), "codigos": ["PS-20"]}])
        self.assertEqual(t.splitlines(), [
            "Olá, Ana. Você tem rotas com pedidos sem baixa:",
            "• 07/12: 10 pedidos (PS-1, PS-2, PS-3, PS-4, PS-5, PS-6, PS-7, PS-8 e mais 2)",
            "• 08/12: 1 pedido (PS-20)",
            "Sem a baixa as rotas não são encerradas e não entram na contabilização do seu financeiro.",
            "Dê a baixa no app o quanto antes."])


class CanalTest(unittest.TestCase):
    def test_trava_ausente_desliga_numero_e_piloto_vazio_e_real(self):
        self.assertIsNone(a.config_do_canal({}))
        self.assertIsNone(a.config_do_canal({"avisos_rotas_abertas": {"forcar_destino_whatsapp": None}}))
        # a trava do canal do app NAO liga este aviso
        self.assertIsNone(a.config_do_canal({"avisos_app_motoristas": {"forcar_destino_whatsapp": ""}}))
        base = {"avisos_app_motoristas": {"teto_diario": 40, "forcar_destino_whatsapp": ""}}
        piloto = a.config_do_canal({**base, "avisos_rotas_abertas": {"forcar_destino_whatsapp": "11999990000"}})
        self.assertEqual(piloto["avisos_app_motoristas"], {"teto_diario": 40, "forcar_destino_whatsapp": "11999990000"})
        real = a.config_do_canal({"avisos_rotas_abertas": {"forcar_destino_whatsapp": ""}})
        self.assertEqual(real["avisos_app_motoristas"]["forcar_destino_whatsapp"], "")


MOTORISTAS = {50: {"nome": "Iago Mendes", "telefone": "11970000000"},
              51: {"nome": "Sem Fone", "telefone": ""},
              52: {"nome": "Ana Lima", "telefone": "11980000000"}}
LIGADO = {"vuupt_api": {"token": "t"}, "avisos_rotas_abertas": {"forcar_destino_whatsapp": ""}}


class MainTest(unittest.TestCase):
    def _main(self, rotas, config=LIGADO, modo_teste=False, situacoes=()):
        chamadas, fila = [], list(situacoes)

        def avisar(nome, telefone, texto, cfg, tipo, assinatura, modo_teste=False):
            chamadas.append({"nome": nome, "telefone": telefone, "texto": texto, "tipo": tipo,
                             "assinatura": assinatura, "modo_teste": modo_teste,
                             "destino": cfg["avisos_app_motoristas"]["forcar_destino_whatsapp"]})
            return (fila.pop(0) if fila else "enviado"), False

        with mock.patch.multiple(a, _carregar_config=lambda: config, listar_rotas=lambda *x, **k: rotas,
                                 _motoristas_por_agente=lambda: MOTORISTAS):
            saida = a.main(modo_teste=modo_teste, hoje=HOJE, avisar=avisar, dormir=lambda s: None)
        return saida, chamadas

    def test_desligado_nao_chama_avisar(self):
        saida, chamadas = self._main([_rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned")])],
                                     config={"vuupt_api": {"token": "t"}})
        self.assertEqual((saida, chamadas), (0, []))

    def test_desligado_em_modo_teste_so_lista(self):
        saida, chamadas = self._main([_rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned")])],
                                     config={"vuupt_api": {"token": "t"}}, modo_teste=True)
        self.assertEqual((saida, chamadas), (0, []))

    def test_envia_um_por_motorista_com_assinatura_do_dia(self):
        _, chamadas = self._main([_rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned")]),
                                  _rota(2, 50, "2026-12-07 12:00:00", [("#PS-2", "assigned")])])
        self.assertEqual(len(chamadas), 1)
        self.assertEqual(chamadas[0]["tipo"], "rota_aberta")
        self.assertEqual(chamadas[0]["assinatura"], "rota_aberta:50:2026-12-09")
        self.assertEqual(chamadas[0]["telefone"], "11970000000")
        self.assertEqual(chamadas[0]["destino"], "")
        self.assertIn("• 07/12: 1 pedido (PS-2)", chamadas[0]["texto"])

    def test_sem_telefone_e_agente_desconhecido_nao_recebem(self):
        _, chamadas = self._main([_rota(1, 51, "2026-12-08 12:00:00", [("#PS-1", "assigned")]),
                                  _rota(2, 99, "2026-12-08 12:00:00", [("#PS-2", "assigned")])])
        self.assertEqual(chamadas, [])

    def test_modo_teste_repassa_modo_teste(self):
        _, chamadas = self._main([_rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned")])], modo_teste=True)
        self.assertEqual([c["modo_teste"] for c in chamadas], [True])

    def test_teto_para_o_lote(self):
        saida, chamadas = self._main([_rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned")]),
                                      _rota(2, 52, "2026-12-08 12:00:00", [("#PS-2", "assigned")])],
                                     situacoes=["teto"])
        self.assertEqual((saida, len(chamadas)), (0, 1))

    def test_falha_de_um_nao_para_os_outros(self):
        _, chamadas = self._main([_rota(1, 50, "2026-12-08 12:00:00", [("#PS-1", "assigned")]),
                                  _rota(2, 52, "2026-12-08 12:00:00", [("#PS-2", "assigned")])],
                                 situacoes=["falhou"])
        self.assertEqual(len(chamadas), 2)

    def test_sem_token_levanta(self):
        with self.assertRaises(RuntimeError):
            self._main([], config={"avisos_rotas_abertas": {"forcar_destino_whatsapp": ""}})


if __name__ == "__main__":
    unittest.main()

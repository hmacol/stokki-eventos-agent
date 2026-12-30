# -*- coding: utf-8 -*-
"""
Testes da regra de cobranca (sem banco, sem rede). Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_cobranca -v
"""
import re
import sys
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import cobranca

# 28/12/2026 e segunda
SEG = date(2026, 12, 28)
TER = date(2026, 12, 29)
URL = "https://app.freshhub.com.br/painel"


def pedido(codigo="PS-1", **campos):
    """Dict no formato cru de casos.abertos (datas em texto)."""
    base = {"codigo_base": codigo, "codigo_ativo": codigo, "situacao": "EM_RISCO", "marco": 2,
            "data_vigente": "2026-12-29", "planejado_para": None, "ciente_ate": None, "sensivel": 0,
            "destinatario_nome": "Mambo Itaim", "embarcador_nome": "Brandco"}
    base.update(campos)
    return base


def codigos(resultado):
    return [p["codigo_base"] for p in resultado[0]]


class TestDevidas(unittest.TestCase):
    def test_marco_devido_na_primeira_rodada_depois_da_hora(self):
        self.assertIn(("MARCO2:2026-12-28", 2, SEG), cobranca.devidas(datetime(2026, 12, 28, 22, 44), set()))

    def test_marco_devido_na_hora_exata(self):
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 28, 22, 30), set()),
                         [("MARCO2:2026-12-28", 2, SEG)])

    def test_dez_em_ponto_e_so_o_marco_4(self):
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 28, 10, 0), set()),
                         [("MARCO4:2026-12-28", 4, SEG)])

    def test_marco_ja_feito_nao_volta(self):
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 28, 22, 44), {"MARCO2:2026-12-28"}), [])

    def test_rotina_parada_perde_o_marco(self):
        chaves = [c for c, _, _ in cobranca.devidas(datetime(2026, 12, 28, 8, 0), set())]
        self.assertEqual(chaves, ["DIARIA:2026-12-28"])

    def test_rodada_depois_da_meia_noite_ainda_e_o_marco_de_ontem(self):
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 29, 0, 14), set()),
                         [("MARCO2:2026-12-28", 2, SEG)])

    def test_janela_fecha_em_duas_horas(self):
        self.assertEqual(len(cobranca.devidas(datetime(2026, 12, 29, 0, 29), set())), 1)
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 29, 0, 30), set()), [])

    def test_diaria_so_em_dia_util(self):
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 26, 8, 14), set()), [])   # sabado
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 25, 8, 14), set()), [])   # Natal
        self.assertEqual(cobranca.devidas(datetime(2026, 12, 28, 8, 14), set()),
                         [("DIARIA:2026-12-28", None, SEG)])

    def test_diaria_fora_da_janela_nao_sai(self):
        chaves = [c for c, _, _ in cobranca.devidas(datetime(2026, 12, 28, 10, 14), set())]
        self.assertNotIn("DIARIA:2026-12-28", chaves)
        self.assertEqual(chaves, ["MARCO4:2026-12-28"])


class TestSelecionar(unittest.TestCase):
    def test_marco1_em_espera_na_vespera_util(self):
        casos = [pedido("PS-1", marco=1), pedido("PS-2", marco=2),
                 pedido("PS-3", marco=1, data_vigente="2026-12-30"),
                 pedido("PS-4", marco=1, situacao="ATRASADO")]
        self.assertEqual(codigos(cobranca.selecionar(casos, 1, SEG, SEG)), ["PS-1"])

    def test_marco1_na_sexta_pega_pedido_de_segunda(self):
        sexta = date(2026, 12, 18)
        casos = [pedido(marco=1, data_vigente="2026-12-21")]
        self.assertEqual(codigos(cobranca.selecionar(casos, 1, sexta, sexta)), ["PS-1"])

    def test_marco2_pedido_de_amanha_sem_rota(self):
        casos = [pedido("PS-1"), pedido("PS-2", marco=5, planejado_para=""),
                 pedido("PS-3", data_vigente="2026-12-30"), pedido("PS-4", situacao="NO_PRAZO")]
        self.assertEqual(codigos(cobranca.selecionar(casos, 2, SEG, SEG)), ["PS-1", "PS-2"])

    def test_marco2_ignora_pedido_ja_planejado(self):
        casos = [pedido(planejado_para="2026-12-29")]
        self.assertEqual(cobranca.selecionar(casos, 2, SEG, SEG), ([], 0))

    def test_marco3_hoje_sem_rota_enviada(self):
        casos = [pedido(f"PS-{m}", marco=m) for m in (1, 2, 3, 4, 5)]
        casos.append(pedido("PS-9", marco=3, data_vigente="2026-12-30"))
        self.assertEqual(codigos(cobranca.selecionar(casos, 3, TER, TER)), ["PS-1", "PS-2", "PS-3", "PS-5"])

    def test_marco4_hoje_com_rota_nao_iniciada(self):
        casos = [pedido("PS-1", marco=4), pedido("PS-2", marco=3),
                 pedido("PS-3", marco=4, data_vigente="2026-12-30")]
        self.assertEqual(codigos(cobranca.selecionar(casos, 4, TER, TER)), ["PS-1"])

    def test_diaria_atrasados_e_risco_sem_marco(self):
        casos = [pedido("PS-1", situacao="ATRASADO", marco=None, data_vigente="2026-12-23"),
                 pedido("PS-2", marco=None), pedido("PS-3", marco=2),
                 pedido("PS-4", situacao="NO_PRAZO", marco=None),
                 pedido("PS-5", situacao="SEM_DATA", marco=None, data_vigente=None)]
        self.assertEqual(codigos(cobranca.selecionar(casos, None, SEG, SEG)), ["PS-1", "PS-2"])

    def test_caso_sem_linha_de_situacao_fica_de_fora(self):
        casos = [pedido(situacao=None, marco=None, data_vigente=None, sensivel=None)]
        for marco in (1, 2, 3, 4, None):
            self.assertEqual(cobranca.selecionar(casos, marco, SEG, SEG), ([], 0))

    def test_ciente_sai_e_volta_no_dia_seguinte_ao_prazo(self):
        casos = [pedido(situacao="ATRASADO", marco=None, data_vigente="2026-12-23", ciente_ate="2026-12-28")]
        self.assertEqual(cobranca.selecionar(casos, None, SEG, SEG), ([], 0))
        self.assertEqual(codigos(cobranca.selecionar(casos, None, TER, TER)), ["PS-1"])

    def test_ciente_vale_pelo_dia_de_hoje_e_nao_pelo_do_marco(self):
        casos = [pedido(ciente_ate="2026-12-28")]
        self.assertEqual(codigos(cobranca.selecionar(casos, 2, SEG, TER)), ["PS-1"])

    def test_aguardando_sai_da_lista_e_entra_na_contagem(self):
        casos = [pedido("PS-1"), pedido("PS-2"), pedido("PS-3", planejado_para="2026-12-29")]
        lista, fora = cobranca.selecionar(casos, 2, SEG, SEG, frozenset({"PS-2", "PS-3"}))
        self.assertEqual([p["codigo_base"] for p in lista], ["PS-1"])
        self.assertEqual(fora, 1)   # PS-3 nao entraria de qualquer forma

    def test_ordem_sensivel_depois_data_mais_antiga(self):
        atrasado = {"situacao": "ATRASADO", "marco": None}
        casos = [pedido("PS-3", data_vigente="2026-12-24", **atrasado),
                 pedido("PS-2", data_vigente="2026-12-23", **atrasado),
                 pedido("PS-1", data_vigente="2026-12-24", **atrasado),
                 pedido("PS-9", data_vigente="2026-12-27", sensivel=1, **atrasado)]
        self.assertEqual(codigos(cobranca.selecionar(casos, None, SEG, SEG)), ["PS-9", "PS-2", "PS-1", "PS-3"])


class TestTexto(unittest.TestCase):
    def primeira(self, marco, dia, n, agora):
        pedidos = [pedido(f"PS-{i}") for i in range(n)]
        return cobranca.texto(marco, dia, pedidos, 0, agora, URL).split("\n")[0]

    def test_primeira_linha_de_cada_cobranca(self):
        casos = (
            (1, SEG, 3, datetime(2026, 12, 28, 16, 14),
             "@Logística 16h14 · 3 pedidos ainda em espera na Stokki"),
            (2, SEG, 6, datetime(2026, 12, 28, 22, 44),
             "@Logística 22h44 · 6 pedidos de amanhã (29/12) ainda fora de rota"),
            (3, TER, 2, datetime(2026, 12, 29, 5, 44),
             "@Logística 05h44 · 2 pedidos de hoje (29/12) sem rota enviada com motorista"),
            (4, TER, 1, datetime(2026, 12, 29, 10, 14),
             "@Logística 10h14 · 1 pedido de hoje (29/12) com rota ainda não iniciada"),
            (None, SEG, 5, datetime(2026, 12, 28, 8, 14),
             "@Logística 08h14 · 5 pedidos atrasados ou com pendência"),
            (1, SEG, 1, datetime(2026, 12, 28, 16, 14),
             "@Logística 16h14 · 1 pedido ainda em espera na Stokki"),
            (2, SEG, 1, datetime(2026, 12, 28, 22, 44),
             "@Logística 22h44 · 1 pedido de amanhã (29/12) ainda fora de rota"),
            (3, TER, 1, datetime(2026, 12, 29, 5, 44),
             "@Logística 05h44 · 1 pedido de hoje (29/12) sem rota enviada com motorista"),
            (4, TER, 2, datetime(2026, 12, 29, 10, 14),
             "@Logística 10h14 · 2 pedidos de hoje (29/12) com rota ainda não iniciada"),
            (None, SEG, 1, datetime(2026, 12, 28, 8, 14),
             "@Logística 08h14 · 1 pedido atrasado ou com pendência"),
        )
        for marco, dia, n, agora, esperado in casos:
            with self.subTest(esperado):
                self.assertEqual(self.primeira(marco, dia, n, agora), esperado)

    def test_marco2_depois_da_meia_noite_diz_hoje(self):
        self.assertEqual(self.primeira(2, SEG, 6, datetime(2026, 12, 29, 0, 14)),
                         "@Logística 00h14 · 6 pedidos de hoje (29/12) ainda fora de rota")

    def test_linha_do_pedido(self):
        pedidos = [pedido("PS-1", codigo_ativo="PS-1-R2", sensivel=1),
                   pedido("PS-2", codigo_ativo=None, destinatario_nome=None, embarcador_nome=None)]
        linhas = cobranca.texto(2, SEG, pedidos, 0, datetime(2026, 12, 28, 22, 44), URL).split("\n")
        self.assertEqual(linhas[1:], ["★ PS-1-R2 Mambo Itaim (Brandco)", "PS-2 Destinatário não informado"])

    def test_data_devida_no_marco1_e_na_diaria(self):
        for marco in (1, None):
            linhas = cobranca.texto(marco, SEG, [pedido()], 0, datetime(2026, 12, 28, 16, 14), URL).split("\n")
            self.assertEqual(linhas[1], "PS-1 Mambo Itaim (Brandco) · devida 29/12")

    def test_nove_pedidos_mostram_oito_e_o_link(self):
        pedidos = [pedido(f"PS-{i}") for i in range(9)]
        casos = ((1, SEG, "situacao=EM_RISCO"),
                 (2, SEG, "situacao=EM_RISCO&data=2026-12-29"),
                 (3, TER, "situacao=EM_RISCO&data=2026-12-29"),
                 (4, TER, "situacao=EM_RISCO&data=2026-12-29"),
                 (None, SEG, ""))
        for marco, dia, filtro in casos:
            with self.subTest(marco=marco):
                linhas = cobranca.texto(marco, dia, pedidos, 0, datetime(2026, 12, 28, 22, 44), URL).split("\n")
                self.assertEqual(len(linhas), 10)
                self.assertIn("9 pedidos", linhas[0])
                self.assertIn("PS-7", linhas[8])
                consulta = f"?{filtro}" if filtro else ""
                self.assertEqual(linhas[9], f"e mais 1 · {URL}/entregas-na-data{consulta}")

    def test_oito_pedidos_nao_tem_link(self):
        pedidos = [pedido(f"PS-{i}") for i in range(8)]
        msg = cobranca.texto(2, SEG, pedidos, 0, datetime(2026, 12, 28, 22, 44), URL)
        self.assertNotIn("e mais", msg)

    def test_linha_de_aguardando(self):
        pedidos = [pedido(f"PS-{i}") for i in range(9)]
        msg = cobranca.texto(2, SEG, pedidos, 3, datetime(2026, 12, 28, 22, 44), URL)
        self.assertEqual(msg.split("\n")[-1], "3 aguardando resposta do embarcador")

    def test_nome_longo_e_cortado_em_30(self):
        p = pedido(destinatario_nome="D" * 40, embarcador_nome="E" * 40)
        linha = cobranca.texto(2, SEG, [p], 0, datetime(2026, 12, 28, 22, 44), URL).split("\n")[1]
        self.assertEqual(linha, f"PS-1 {'D' * 30} ({'E' * 30})")

    def test_nome_com_cpf_ou_telefone_sai_sem_os_digitos(self):
        pedidos = [pedido("PS-1", destinatario_nome="JOAO DA SILVA 12345678901",
                          embarcador_nome="Mercado X 11987654321 Loja 2"),
                   pedido("PS-2", destinatario_nome="12345678000190", embarcador_nome="11987654321")]
        msg = cobranca.texto(2, SEG, pedidos, 0, datetime(2026, 12, 28, 22, 44), URL)
        self.assertIsNone(re.search(r"\d{10,}", msg))
        self.assertEqual(msg.split("\n")[1:],
                         ["PS-1 JOAO DA SILVA (Mercado X Loja 2)", "PS-2 Destinatário não informado"])

    def linha(self, **campos):
        return cobranca.texto(2, SEG, [pedido(**campos)], 0,
                              datetime(2026, 12, 28, 22, 44), URL).split("\n")[1]

    def test_nome_sem_documento_ou_telefone_formatado(self):
        casos = (("JOAO DA SILVA 123.456.789-01", "JOAO DA SILVA"),
                 ("MERCADO BOM 12.345.678/0001-90", "MERCADO BOM"),
                 ("Maria (11) 98765-4321", "Maria"),
                 ("Padaria Sol 11 98765 4321", "Padaria Sol"),
                 ("JOAO DA SILVA - 12345678901", "JOAO DA SILVA"),
                 ("123.456.789-01 - Maria", "Maria"),
                 ("Loja (Centro) 11 98765-4321", "Loja (Centro)"))
        for bruto, limpo in casos:
            with self.subTest(bruto):
                linha = self.linha(destinatario_nome=bruto, embarcador_nome=bruto)
                self.assertIsNone(re.search(r"\d(?:[\s().\-/]*\d){9,}", linha))
                self.assertEqual(linha, f"PS-1 {limpo} ({limpo})")

    def test_nome_com_numero_curto_fica_igual(self):
        for nome in ("Mercado X Loja 2", "Atacadão 24 Horas Filial 103", "Sol Ltda.", "Sol (Centro)"):
            with self.subTest(nome):
                self.assertEqual(self.linha(destinatario_nome=nome), f"PS-1 {nome} (Brandco)")

    def test_texto_nao_tem_digitos_de_telefone(self):
        pedidos = [pedido(f"PS-{47100 + i}") for i in range(9)]
        msg = cobranca.texto(2, SEG, pedidos, 2, datetime(2026, 12, 28, 22, 44), URL)
        self.assertIsNone(re.search(r"\d{10,}", msg))
        self.assertTrue(msg.startswith("@Logística "))


if __name__ == "__main__":
    unittest.main()

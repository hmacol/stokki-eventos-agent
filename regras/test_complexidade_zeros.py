# -*- coding: utf-8 -*-
"""
Classificacao do cliente achada mesmo com o documento escrito sem (ou com mais)
zeros a esquerda.

    py -3.11 -m unittest regras.test_complexidade_zeros
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

from regras import complexidade_entrega as ce

SEM, COM = "9749452000160", "09749452000160"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.pasta = Path(self._tmp.name)
        p = mock.patch.object(ce, "_DB_PATH", self.pasta / "dados.db")
        p.start()
        self.addCleanup(p.stop)

    def planilha(self, *linhas):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["CNPJ/CPF", "Nível", "Horário início", "Horário fim"])
        for linha in linhas:
            ws.append(list(linha))
        caminho = self.pasta / "BD.xlsx"
        wb.save(caminho)
        return ce.carregar_niveis(caminho), ce.carregar_horarios(caminho)

class Zeros(Base):
    def test_planilha_sem_zero_vale_para_documento_com_zero_e_o_contrario(self):
        niveis, horarios = self.planilha((SEM, 4, "07:00", "09:00"), ("01234567890", 3, "08:00", "10:00"))
        self.assertEqual(4, ce.nivel_efetivo("09.749.452/0001-60", niveis, {}))
        self.assertEqual(("07:00", "09:00"), ce.horario_efetivo(COM, horarios, {}))
        self.assertEqual((4, True, False), ce.classificar_nivel(COM, niveis))
        self.assertEqual(3, ce.nivel_efetivo("1234567890", niveis, {}))
        self.assertIn(COM, niveis)

    def test_forma_exata_vence_a_outra(self):
        niveis, horarios = self.planilha((SEM, 4, "07:00", "09:00"), (COM, 1, "10:00", "12:00"))
        self.assertEqual((1, 4), (ce.nivel_efetivo(COM, niveis, {}), ce.nivel_efetivo(SEM, niveis, {})))
        self.assertEqual(("10:00", "12:00"), ce.horario_efetivo(COM, horarios, {}))

    def test_sem_forma_exata_vale_o_maior_nivel_e_a_janela_mais_larga(self):
        niveis, horarios = self.planilha((SEM, 2, "07:00", "09:00"), ("00" + SEM, 3, "08:00", "12:00"))
        self.assertEqual(3, ce.nivel_efetivo(COM, niveis, {}))
        self.assertEqual(("07:00", "12:00"), ce.horario_efetivo(COM, horarios, {}))

    def test_ajuste_so_vale_para_a_forma_exata(self):
        niveis, horarios = self.planilha((COM, 1, "10:00", "12:00"))
        ce.definir_ajuste_manual(SEM, 4, "13:00", "15:00")
        ajustes = ce.carregar_ajustes_manuais()
        self.assertEqual(1, ce.nivel_efetivo(COM, niveis, ajustes))
        self.assertEqual(("10:00", "12:00"), ce.horario_efetivo(COM, horarios, ajustes))

    def test_documento_vazio_ou_so_zeros_nao_acha_nada(self):
        niveis, _ = self.planilha((SEM, 4, "07:00", "09:00"))
        for doc in ("", "000", None):
            self.assertIsNone(niveis.get(doc))
            self.assertNotIn(doc, niveis)


class PortalHorariosConhecidos(Base):
    def test_envio_de_pedidos_acha_o_horario_escrito_de_outro_jeito(self):
        from portal_cliente import envio_pedidos
        self.planilha((SEM, 4, "07:00", "09:00"))
        ce.definir_ajuste_manual("01234567890", 2, "13:00", "15:00")
        config = {"complexidade_entrega": {"planilha": str(self.pasta / "BD.xlsx")}}
        self.assertEqual({COM: ("07:00", "09:00"), "01234567890": ("13:00", "15:00")},
                         envio_pedidos._horarios_conhecidos(config, {COM, "01234567890", "11111111000111"}))


if __name__ == "__main__":
    unittest.main()

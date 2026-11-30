# -*- coding: utf-8 -*-
"""
    py -3.11 -m unittest stokki.test_clientes_situacao
"""
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stokki import clientes_situacao as cs  # noqa: E402


def _linha(id_, empresa, cnpj, ban, estado="active"):
    # molde da tela /administrator/client (30/11/2026)
    return (f'<tr> <td >#stkkc-{id_}</td> <td>Fulano</td> <td>f@x.com</td> <td>{empresa}</td> <td>{cnpj}</td> '
            '<td> <div class="btn-group"> <button> Armazéns </button> <span class="dropdown-item"> #stkkp-1 </span> </div> </td> '
            '<td> <div class="btn-group"> <button> Opções </button> <div class="dropdown-menu">'
            f' <a class="dropdown-item btn_state" href="#" data-id="{id_}" data-state="{estado}"> Situação </a>'
            f' <a class="dropdown-item" href="https://freshlog.stokki.com.br/pt-br/administrator/client/ban/index/{id_}"> {ban} <i class="fas fa-bolt"></i> </a>'
            ' </div> </div> </td> </tr>')


HTML = "<table><tr><th>#</th></tr>" + _linha(48, "NUU ALIMENTOS", "22.135.070/0001-90", "Desbloquear") \
    + _linha(26, "PET SAUDAVEL", "26.389.431/0001-85", "Bloquear") \
    + _linha(50, "PARADO LTDA", "11.111.111/0001-11", "Bloquear", "inactive") + "</table>"


class InterpretarTest(unittest.TestCase):
    def test_desbloquear_no_menu_significa_bloqueado(self):
        por_id = {c["stkkc_id"]: c for c in cs.interpretar(HTML)}
        self.assertEqual(len(por_id), 3)
        self.assertTrue(por_id[48]["bloqueado"])
        self.assertEqual(por_id[48]["cnpj"], "22135070000190")
        self.assertEqual(por_id[48]["empresa"], "NUU ALIMENTOS")
        self.assertFalse(por_id[26]["bloqueado"])

    def test_inativo_e_separado_de_bloqueado(self):
        c = {c["stkkc_id"]: c for c in cs.interpretar(HTML)}[50]
        self.assertTrue(c["inativo"])
        self.assertFalse(c["bloqueado"])

    def test_linha_sem_link_de_bloqueio_e_ignorada(self):
        self.assertEqual(cs.interpretar("<tr> <td >#stkkc-9</td> <td>a</td><td>b</td><td>c</td><td>1</td></tr>"), [])


class ConsultaTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.agora = datetime(2026, 11, 30, 12, 0)

    def test_sem_tabela_ou_sem_linha_nao_barra(self):
        self.assertFalse(cs.bloqueado_na_stokki(self.conn, "22135070000190", self.agora))
        cs.gravar(self.conn, cs.interpretar(HTML), self.agora)
        self.assertFalse(cs.bloqueado_na_stokki(self.conn, "99999999000199", self.agora))

    def test_bloqueado_recente_barra_e_cnpj_formatado_vale(self):
        cs.gravar(self.conn, cs.interpretar(HTML), self.agora)
        self.assertTrue(cs.bloqueado_na_stokki(self.conn, "22.135.070/0001-90", self.agora + timedelta(hours=1)))
        self.assertFalse(cs.bloqueado_na_stokki(self.conn, "26389431000185", self.agora))

    def test_cnpj_com_dois_cadastros_barra_se_qualquer_um_esta_bloqueado(self):
        dois = HTML + _linha(77, "NUU FILIAL", "22.135.070/0001-90", "Bloquear")   # mesmo CNPJ, liberado
        cs.gravar(self.conn, cs.interpretar(dois), self.agora)
        self.assertTrue(cs.bloqueado_na_stokki(self.conn, "22135070000190", self.agora))

    def test_leitura_velha_nao_barra(self):
        cs.gravar(self.conn, cs.interpretar(HTML), self.agora)
        self.assertFalse(cs.bloqueado_na_stokki(self.conn, "22135070000190", self.agora + timedelta(hours=7)))

    def test_desbloqueio_na_stokki_libera_na_proxima_leitura(self):
        cs.gravar(self.conn, cs.interpretar(HTML), self.agora)
        liberado = HTML.replace("Desbloquear", "Bloquear")
        cs.gravar(self.conn, cs.interpretar(liberado), self.agora + timedelta(minutes=15))
        self.assertFalse(cs.bloqueado_na_stokki(self.conn, "22135070000190", self.agora + timedelta(minutes=16)))


if __name__ == "__main__":
    unittest.main()

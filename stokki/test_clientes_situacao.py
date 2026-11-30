# -*- coding: utf-8 -*-
"""
    py -3.11 -m unittest stokki.test_clientes_situacao
"""
import sys
import unittest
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


class _Resp:
    def __init__(self, texto):
        self.text = texto

    def raise_for_status(self):
        pass


class _Sessao:
    def __init__(self, html=None, erro=None):
        self.html, self.erro = html, erro

    def get(self, url, headers=None):   # mesma assinatura util da StokkiSession.get: 'timeout' ja vai la dentro
        if self.erro:
            raise self.erro
        return _Resp(self.html)


def _tela(n_extra=25, bloqueados=("22.135.070/0001-90",)):
    """Tela com n_extra clientes liberados (acima do minimo) + os CNPJs bloqueados."""
    linhas = "".join(_linha(100 + i, f"EMP {i}", f"{i:02d}.000.000/0001-00", "Bloquear") for i in range(n_extra))
    linhas += "".join(_linha(500 + i, f"BLOQ {i}", c, "Desbloquear") for i, c in enumerate(bloqueados))
    return "<table>" + linhas + "</table>"


class AoVivoTest(unittest.TestCase):
    def test_devolve_so_os_bloqueados_em_digitos(self):
        r = cs.bloqueados_ao_vivo({}, sessao=_Sessao(_tela()))
        self.assertEqual(r, {"22135070000190"})

    def test_cnpj_com_dois_cadastros_um_bloqueado_barra(self):
        html = _tela().replace("</table>", _linha(77, "NUU FILIAL", "22.135.070/0001-90", "Bloquear") + "</table>")
        self.assertIn("22135070000190", cs.bloqueados_ao_vivo({}, sessao=_Sessao(html)))

    def test_stokki_fora_devolve_none(self):
        self.assertIsNone(cs.bloqueados_ao_vivo({}, sessao=_Sessao(erro=TimeoutError("lenta"))))

    def test_pagina_estranha_devolve_none(self):
        self.assertIsNone(cs.bloqueados_ao_vivo({}, sessao=_Sessao("<html>login</html>")))
        self.assertIsNone(cs.bloqueados_ao_vivo({}, sessao=_Sessao(HTML)))   # so 3 clientes

    def test_sem_credencial_nao_consulta(self):
        self.assertIsNone(cs.bloqueados_ao_vivo({}))
        self.assertIsNone(cs.bloqueados_ao_vivo(None))


if __name__ == "__main__":
    unittest.main()

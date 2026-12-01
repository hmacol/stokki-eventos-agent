# -*- coding: utf-8 -*-
"""
test_ligar_etapas_pilotos.py -- ligar_etapas_pilotos.editar: so as linhas dos pilotos mudam, nos
dois jeitos de escrever a lista, e formato desconhecido e recusado.

Rodar (da raiz):  py -3.11 -m unittest test_ligar_etapas_pilotos -v
"""
import unittest

import yaml

import ligar_etapas_pilotos as lig

EM_LINHA = """smtp:
  senha: "abc: {x}"   # comentario
wms:
  # pilotos do galpao
  pilotos:
    - {id: 48, nome: "MARIA DOLORES", caixas: false}   # principal
    - {id: 22, nome: "MOMBAK", caixas: true, etapas: false}
  leitura_etiqueta:
    ativo: false
vuupt:
  token: zzz
"""

EM_BLOCO = """wms:
  pilotos:
  - id: 48
    nome: MARIA DOLORES
  - id: 22
    etapas: false
    caixas: true
  caixas_ativo: true
outro:
  - {id: 1}
"""


class TestEditar(unittest.TestCase):
    def _confere(self, texto):
        novo = lig.editar(texto)
        antes, depois = yaml.safe_load(texto), yaml.safe_load(novo)
        for p in antes["wms"]["pilotos"]:
            p["etapas"] = True
        self.assertEqual(depois, antes)
        return novo

    def test_lista_em_linha_liga_todos_e_mantem_comentarios(self):
        novo = self._confere(EM_LINHA)
        self.assertIn('caixas: false, etapas: true}   # principal', novo)
        self.assertIn('senha: "abc: {x}"   # comentario', novo)
        self.assertEqual(novo.count("\n"), EM_LINHA.count("\n"))

    def test_lista_em_bloco_insere_ou_troca_a_chave(self):
        novo = self._confere(EM_BLOCO)
        self.assertEqual(novo.count("etapas: true"), 2)
        self.assertIn("  - {id: 1}", novo)

    def test_lista_numa_linha_so_e_recusada(self):
        with self.assertRaises(lig.Recusa):
            lig.editar("wms:\n  pilotos: [{id: 48}, {id: 22}]\n")

    def test_sem_secao_wms_e_recusado(self):
        with self.assertRaises(lig.Recusa):
            lig.editar("vuupt:\n  token: zzz\n")


if __name__ == "__main__":
    unittest.main()

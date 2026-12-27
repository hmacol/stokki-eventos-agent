# -*- coding: utf-8 -*-
"""
Testes da marca de cliente sensivel e das sugestoes, num banco temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_sensiveis -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import banco
from agente_logistica.sensiveis import (
    DESTINATARIO, EMBARCADOR, ErroSensivel, ativos, chave_documento, decidir_sugestao,
    desmarcar, eh_sensivel, listar, listar_sugestoes, marcar, sugerir,
)


class TestSensiveis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = banco.conectar(Path(tmp.name) / "t.db")
        self.addCleanup(self.conn.close)

    def test_documento_casa_com_e_sem_zero_e_formatado(self):
        self.assertEqual(chave_documento("01.234.567/0001-89"), chave_documento("1234567000189"))
        self.assertEqual(chave_documento("01234567000189"), "1234567000189")

    def test_marcar_e_reconhecer(self):
        marcar(self.conn, DESTINATARIO, "01.234.567/0001-89", "Mercado X", "reclamou de atraso", "hugo")
        self.assertTrue(eh_sensivel(ativos(self.conn), "1234567000189", None))
        self.assertFalse(eh_sensivel(ativos(self.conn), "99999999000199", "1234567000189"))   # tipo importa

    def test_marca_de_embarcador(self):
        marcar(self.conn, EMBARCADOR, "11222333000144", "Emb A", "contrato novo", "hugo")
        self.assertTrue(eh_sensivel(ativos(self.conn), "000", "11.222.333/0001-44"))

    def test_motivo_obrigatorio(self):
        with self.assertRaises(ErroSensivel):
            marcar(self.conn, DESTINATARIO, "123", "X", "  ", "hugo")

    def test_documento_sem_digitos_e_recusado(self):
        with self.assertRaisesRegex(ErroSensivel, "sem números"):
            marcar(self.conn, DESTINATARIO, "000", "X", "m", "hugo")

    def test_desmarcar_guarda_quem_e_some_dos_ativos(self):
        i = marcar(self.conn, DESTINATARIO, "123", "X", "m", "hugo")
        desmarcar(self.conn, i, "quecia")
        self.assertEqual(ativos(self.conn), set())
        self.assertEqual(listar(self.conn), [])
        self.assertEqual(listar(self.conn, so_ativos=False)[0]["desmarcado_por"], "quecia")

    def test_remarcar_reativa_a_mesma_linha(self):
        i = marcar(self.conn, DESTINATARIO, "123", "X", "m", "hugo")
        desmarcar(self.conn, i, "hugo")
        self.assertEqual(marcar(self.conn, DESTINATARIO, "123", "X", "voltou", "hugo"), i)
        linha = listar(self.conn)[0]
        self.assertEqual(linha["motivo"], "voltou")
        self.assertIsNone(linha["desmarcado_por"])

    def test_sugestao_uma_por_cliente_e_sinal(self):
        self.assertTrue(sugerir(self.conn, DESTINATARIO, "123", "X", "SEGUNDA_TENTATIVA", "PS-1"))
        self.assertFalse(sugerir(self.conn, DESTINATARIO, "0123", "X", "SEGUNDA_TENTATIVA", "PS-2"))

    def test_dispensada_nao_volta(self):
        sugerir(self.conn, DESTINATARIO, "123", "X", "JANELA", "PS-1")
        decidir_sugestao(self.conn, listar_sugestoes(self.conn)[0]["id"], False, "hugo")
        self.assertFalse(sugerir(self.conn, DESTINATARIO, "123", "X", "JANELA", "PS-9"))
        self.assertEqual(listar_sugestoes(self.conn), [])
        self.assertEqual(ativos(self.conn), set())

    def test_aceitar_marca_o_cliente(self):
        sugerir(self.conn, EMBARCADOR, "555", "Emb", "CHAMADO", "PS-1")
        decidir_sugestao(self.conn, listar_sugestoes(self.conn)[0]["id"], True, "hugo")
        self.assertIn((EMBARCADOR, "555"), ativos(self.conn))
        self.assertEqual(listar(self.conn)[0]["motivo"], "abriu chamado")

    def test_cliente_ja_marcado_nao_ganha_sugestao(self):
        marcar(self.conn, DESTINATARIO, "123", "X", "m", "hugo")
        self.assertFalse(sugerir(self.conn, DESTINATARIO, "123", "X", "JANELA", "PS-1"))

    def test_aceitar_sem_motivo_nao_troca_marca_existente(self):
        sugerir(self.conn, DESTINATARIO, "123", "X", "CHAMADO", "PS-1")
        marcar(self.conn, DESTINATARIO, "123", "X", "reclamou de atraso", "quecia")
        decidir_sugestao(self.conn, listar_sugestoes(self.conn)[0]["id"], True, "hugo")
        self.assertEqual(listar_sugestoes(self.conn), [])
        linha = listar(self.conn)[0]
        self.assertEqual((linha["motivo"], linha["marcado_por"]), ("reclamou de atraso", "quecia"))

    def test_aceitar_com_motivo_troca_marca_existente(self):
        sugerir(self.conn, DESTINATARIO, "123", "X", "CHAMADO", "PS-1")
        marcar(self.conn, DESTINATARIO, "123", "X", "reclamou de atraso", "quecia")
        decidir_sugestao(self.conn, listar_sugestoes(self.conn)[0]["id"], True, "hugo", "dois chamados")
        self.assertEqual(listar(self.conn)[0]["motivo"], "dois chamados")

    def test_decidir_duas_vezes_e_recusado(self):
        sugerir(self.conn, DESTINATARIO, "123", "X", "JANELA", "PS-1")
        i = listar_sugestoes(self.conn)[0]["id"]
        decidir_sugestao(self.conn, i, False, "hugo")
        with self.assertRaisesRegex(ErroSensivel, "Sugestão não encontrada ou já decidida"):
            decidir_sugestao(self.conn, i, True, "quecia")
        self.assertEqual(ativos(self.conn), set())

    def test_falha_ao_marcar_desfaz_a_decisao(self):
        # tipo invalido gravado direto (a tabela de sugestoes nao tem CHECK)
        self.conn.execute("INSERT INTO clientes_sensiveis_sugestoes (tipo, documento, sinal, criado_em) "
                          "VALUES ('OUTRO', '123', 'JANELA', '2026-01-01 00:00:00')")
        self.conn.commit()
        with self.assertRaises(ErroSensivel):
            decidir_sugestao(self.conn, listar_sugestoes(self.conn)[0]["id"], True, "hugo")
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(len(listar_sugestoes(self.conn)), 1)

    def test_tipo_invalido(self):
        with self.assertRaisesRegex(ErroSensivel, "Tipo de cliente inválido"):
            marcar(self.conn, "OUTRO", "123", "X", "m", "hugo")
        with self.assertRaises(ErroSensivel):
            sugerir(self.conn, "OUTRO", "123", "X", "JANELA", "PS-1")
        self.assertFalse(self.conn.in_transaction)

    def test_sinal_invalido(self):
        with self.assertRaisesRegex(ErroSensivel, "Sinal inválido"):
            sugerir(self.conn, DESTINATARIO, "123", "X", "OUTRO", "PS-1")
        self.assertEqual(listar_sugestoes(self.conn), [])


if __name__ == "__main__":
    unittest.main()

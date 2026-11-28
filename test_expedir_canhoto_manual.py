# -*- coding: utf-8 -*-
"""py -3.11 -m unittest test_expedir_canhoto_manual"""
import unittest
from pathlib import Path
from unittest import mock

import expedir_pedidos as ep


class PdfDoCanhoto(unittest.TestCase):
    def test_vuupt_tem_prioridade(self):
        with mock.patch.object(ep, "tem_canhoto", return_value=True), \
             mock.patch.object(ep, "extrair_checklist_id", return_value=9), \
             mock.patch.object(ep, "baixar_canhoto_pdf", return_value=Path("vuupt.pdf")), \
             mock.patch("nucleo.canhotos_manuais.caminho_canhoto_manual") as manual:
            self.assertEqual(ep.pdf_do_canhoto("t", {}, "#PS-1"), Path("vuupt.pdf"))
        manual.assert_not_called()

    def test_sem_vuupt_usa_manual_pelo_codigo_exato(self):
        with mock.patch.object(ep, "tem_canhoto", return_value=False), \
             mock.patch("nucleo.canhotos_manuais.caminho_canhoto_manual", return_value=Path("m.pdf")) as manual:
            self.assertEqual(ep.pdf_do_canhoto("t", {}, "#PS-1-R1"), Path("m.pdf"))
        manual.assert_called_once_with("#PS-1-R1")

    def test_nenhum(self):
        with mock.patch.object(ep, "tem_canhoto", return_value=False), \
             mock.patch("nucleo.canhotos_manuais.caminho_canhoto_manual", return_value=None):
            self.assertIsNone(ep.pdf_do_canhoto("t", {}, "#PS-2"))

    def test_servico_do_nucleo_usa_o_comprovante_proprio_sem_baixar_pdf_da_vuupt(self):
        servico = {"_fonte": "nucleo", "id": 7, "code": "#PS-3"}
        with mock.patch.object(ep, "_comprovante_proprio", return_value=Path("proprio.pdf")) as proprio, \
             mock.patch.object(ep, "baixar_canhoto_pdf") as vuupt:
            self.assertEqual(ep.pdf_do_canhoto("t", servico, "#PS-3"), Path("proprio.pdf"))
        proprio.assert_called_once_with(servico, "#PS-3")
        vuupt.assert_not_called()

    def test_servico_do_nucleo_sem_foto_cai_no_canhoto_manual(self):
        with mock.patch.object(ep, "_comprovante_proprio", return_value=None), \
             mock.patch("nucleo.canhotos_manuais.caminho_canhoto_manual", return_value=Path("m.pdf")):
            self.assertEqual(ep.pdf_do_canhoto("t", {"_fonte": "nucleo"}, "#PS-4"), Path("m.pdf"))


class FonteDoResultado(unittest.TestCase):
    def test_sem_a_chave_continua_na_vuupt(self):
        self.assertEqual(ep.fonte_resultado({}), "vuupt")
        self.assertEqual(ep.fonte_resultado({"expedicao": {}}), "vuupt")
        self.assertEqual(ep.fonte_resultado({"expedicao": {"fonte_resultado": " Nucleo "}}), "nucleo")

    def test_fonte_vuupt_nao_toca_no_nucleo(self):
        with mock.patch.object(ep, "_buscar_servicos_por_status_done", return_value=[{"code": "#PS-1"}]) as vuupt, \
             mock.patch("nucleo.resultados.listar_concluidos") as nucleo:
            self.assertEqual(ep.buscar_servicos_entregues("t", horas=24), [{"code": "#PS-1"}])
        vuupt.assert_called_once_with("t", "success", 24, exigir_canhoto=False)
        nucleo.assert_not_called()

    def test_fonte_nucleo_nao_chama_a_vuupt(self):
        entregue = {"code": "#PS-1", "checklistAnswers": {"data": []}}
        falha = {"code": "#PS-2", "failed_reason_id": 5431}
        with mock.patch.object(ep, "_buscar_servicos_por_status_done") as vuupt, \
             mock.patch("nucleo.resultados.listar_concluidos", side_effect=[[entregue], [falha]]) as nucleo:
            self.assertEqual(ep.buscar_servicos_entregues("t", horas=24, fonte="nucleo"), [entregue])
            self.assertEqual(ep.buscar_servicos_insucesso("t", horas=48, fonte="nucleo"), [falha])
        vuupt.assert_not_called()
        self.assertEqual(nucleo.call_args_list, [mock.call("success", 24), mock.call("failed", 48)])


if __name__ == "__main__":
    unittest.main()

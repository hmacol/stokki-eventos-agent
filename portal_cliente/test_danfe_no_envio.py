# -*- coding: utf-8 -*-
"""Worker do portal gera a DANFE do XML original assim que o cliente lanca o XML (Hugo, 02/12/2026).

    py -3.11 -m unittest portal_cliente.test_danfe_no_envio -v
"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import enviar_stokki as es  # noqa: E402
import envio_pedidos as ep  # noqa: E402

CNPJ = "11222333000181"
FMT = "%Y-%m-%d %H:%M:%S"


def _chave(n: int) -> str:
    return f"3526111122233300018155001{n:09d}1000000010"[:44]


class TestGerarDanfesDosEnvios(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raiz = Path(self.tmp.name)
        self.pdfs = self.raiz / "danfes"
        self.desenhados = []
        self.falha = set()
        for p in (mock.patch.object(ep, "DB_PATH", self.raiz / "d.db"), mock.patch.object(ep, "_RAIZ", self.raiz),
                  mock.patch.object(ep, "PASTA_XMLS", self.raiz / "x"),
                  mock.patch.object(es.danfe_original, "PASTA", self.pdfs),
                  mock.patch.object(es.danfe_original, "gerar", self._gerar),
                  mock.patch.object(es, "_DANFE_SEM_GERAR", set())):
            p.start()
            self.addCleanup(p.stop)
        self.conn = ep.conectar()
        self.addCleanup(self.conn.close)

    def _gerar(self, caminho_xml):
        chave = Path(caminho_xml).stem
        self.desenhados.append(chave)
        if chave in self.falha:
            return None
        self.pdfs.mkdir(parents=True, exist_ok=True)
        (self.pdfs / f"{chave}.pdf").write_bytes(b"%PDF-1.4")
        return self.pdfs / f"{chave}.pdf"

    def _envio(self, n: int, status="NA_FILA", ha_horas=0, arquivo=None, chave=None) -> str:
        chave = _chave(n) if chave is None else chave
        rel = Path("x") / CNPJ / (arquivo or f"{chave}.xml")
        (self.raiz / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.raiz / rel).write_bytes(b"<nfeProc/>")
        quando = (datetime.now() - timedelta(hours=ha_horas)).strftime(FMT)
        self.conn.execute("""INSERT INTO portal_envios (cnpj_embarcador, chave_nfe, numero_nf, xml_path, status,
                             criado_em, atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                          (CNPJ, chave, str(n), rel.as_posix(), status, quando, quando))
        self.conn.commit()
        return chave

    def test_envio_novo_ganha_o_pdf_seja_qual_for_o_estado_da_fila(self):
        chaves = [self._envio(1, "NA_FILA"), self._envio(2, "AGUARDANDO_LIBERACAO"), self._envio(3, "CRIADO")]
        self.assertEqual(es.gerar_danfes_dos_envios(self.conn), 3)
        self.assertEqual(sorted(self.desenhados), sorted(chaves))
        self.assertEqual(es.gerar_danfes_dos_envios(self.conn), 0, "PDF pronto nao e gerado de novo")
        self.assertEqual(len(self.desenhados), 3)

    def test_fica_de_fora_cancelado_duplicado_planilha_placeholder_e_envio_antigo(self):
        self._envio(1, "CANCELADO")
        self._envio(2, "DUPLICADO")
        self._envio(3, arquivo="pedidos.xlsx")
        self._envio(4, chave="99" + "0" * 42)
        self._envio(5, chave="")
        self._envio(6, ha_horas=72)
        self.assertEqual((es.gerar_danfes_dos_envios(self.conn), self.desenhados), (0, []))

    def test_xml_que_nao_gera_nao_e_tentado_de_novo_a_cada_ciclo(self):
        ruim, boa = self._envio(1), self._envio(2)
        self.falha = {ruim}
        self.assertEqual(es.gerar_danfes_dos_envios(self.conn), 1)
        self.assertEqual(es.gerar_danfes_dos_envios(self.conn), 0)
        self.assertEqual(sorted(self.desenhados), sorted([ruim, boa]))

    def test_lote_grande_e_dividido_entre_os_ciclos(self):
        for n in range(1, 8):
            self._envio(n)
        self.assertEqual(es.gerar_danfes_dos_envios(self.conn, por_ciclo=3), 3)
        self.assertEqual(es.gerar_danfes_dos_envios(self.conn, por_ciclo=3), 3)
        self.assertEqual(es.gerar_danfes_dos_envios(self.conn, por_ciclo=3), 1)

    def test_falha_na_geracao_nao_derruba_o_ciclo_do_worker(self):
        self._envio(1)
        with mock.patch.object(es, "gerar_danfes_dos_envios", side_effect=RuntimeError("disco cheio")), \
             mock.patch.object(es, "resetar_orfaos"), mock.patch.object(es.tq, "processar_pendentes", return_value={}), \
             mock.patch.object(es, "reconciliar_codigos", return_value=0), \
             mock.patch.object(es, "processar_lote", return_value={}) as lote:
            total = es.ciclo({}, simular=True)
        self.assertNotIn("danfes", total)
        lote.assert_called_once()


if __name__ == "__main__":
    unittest.main()

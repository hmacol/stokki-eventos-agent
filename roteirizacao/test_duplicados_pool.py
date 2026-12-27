import tempfile
import unittest
from pathlib import Path

from nucleo import banco
from roteirizacao.duplicados_pool import agrupar, verificar


def _c(codigo, service_id, situacao):
    return {"codigo": codigo, "service_id": service_id, "situacao": situacao}


class AgruparTest(unittest.TestCase):
    def test_reentrega_depois_de_insucesso_e_normal(self):
        g, = agrupar([_c("PS-10000", 1, "INSUCESSO"), _c("PS-10000-R1", 2, "ABERTO")], {2})
        self.assertFalse(g["suspeito"])
        self.assertEqual([c["no_pool"] for c in g["copias"]], [False, True])

    def test_original_entregue_e_suspeito(self):
        g, = agrupar([_c("PS-10000", 1, "ENTREGUE"), _c("PS-10000-R1", 2, "INSUCESSO"),
                      _c("PS-10000-R2", 3, "ABERTO")], {3})
        self.assertTrue(g["suspeito"])

    def test_outra_copia_em_rota_ou_no_pool_e_suspeito(self):
        for outra in ("EM_ROTA", "ABERTO"):
            g, = agrupar([_c("PS-10000", 1, outra), _c("PS-10000-R1", 2, "ABERTO")], {2})
            self.assertTrue(g["suspeito"], outra)

    def test_mesmo_codigo_em_dois_servicos_do_pool(self):
        g, = agrupar([_c("#PS-10000", 1, "ABERTO"), _c("PS-10000", 2, "ABERTO")], {1, 2})
        self.assertTrue(g["suspeito"])

    def test_copia_unica_ou_cancelada_nao_aparece(self):
        self.assertEqual(agrupar([_c("PS-10000", 1, "ABERTO")], {1}), [])
        self.assertEqual(agrupar([_c("PS-10000", 1, "CANCELADO"), _c("PS-10000-R1", 2, "ABERTO")], {2}), [])

    def test_grupo_sem_ninguem_no_pool_nao_aparece(self):
        self.assertEqual(agrupar([_c("PS-10000", 1, "ENTREGUE"), _c("PS-10000-R1", 2, "ENTREGUE")], set()), [])

    def test_suspeitos_vem_primeiro(self):
        grupos = agrupar([_c("PS-20000", 1, "INSUCESSO"), _c("PS-20000-R1", 2, "ABERTO"),
                          _c("PS-10000", 3, "ENTREGUE"), _c("PS-10000-R1", 4, "ABERTO")], {2, 4})
        self.assertEqual([g["base"] for g in grupos], ["PS-10000", "PS-20000"])


class VerificarTest(unittest.TestCase):
    def test_motivo_do_insucesso_e_nao_coletado_vira_suspeito(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        conn = banco.conectar(Path(tmp.name) / "dados.db")
        self.addCleanup(conn.close)
        conn.executemany("INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, status) VALUES (?, ?, ?)",
                         [("PS-10000", 1, "INSUCESSO"), ("PS-10000-R1", 2, "ABERTO"),
                          ("PS-20000", 3, "INSUCESSO"), ("PS-20000-R1", 4, "ABERTO")])
        conn.executemany("INSERT INTO nucleo_servicos (vuupt_service_id, codigo, status, failed_reason_id) "
                         "VALUES (?, ?, 'INSUCESSO', ?)", [(1, "PS-10000", 5744), (3, "PS-20000", 5452)])
        grupos = verificar(conn, [{"service_id": 2, "codigo": "#PS-10000-R1"},
                                  {"service_id": 4, "codigo": "#PS-20000-R1"}])
        self.assertEqual([(g["base"], g["suspeito"], g["copias"][0]["motivo"]) for g in grupos],
                         [("PS-10000", True, "Não coletado"),
                          ("PS-20000", False, "Fora do horário de recebimento")])

    def test_le_as_copias_do_nucleo(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        conn = banco.conectar(Path(tmp.name) / "dados.db")
        self.addCleanup(conn.close)
        conn.executemany("INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, status) VALUES (?, ?, ?)",
                         [("PS-10000", 1, "ENTREGUE"), ("PS-10000-R1", 2, "ABERTO"), ("PS-20000", 3, "ABERTO")])
        conn.executemany("INSERT INTO nucleo_servicos (vuupt_service_id, codigo, status) VALUES (?, ?, ?)",
                         [(1, "PS-10000", "ENTREGUE"), (9, "PS-20000", "INSUCESSO")])
        grupos = verificar(conn, [{"service_id": 2, "codigo": "#PS-10000-R1"},
                                  {"service_id": 3, "codigo": "#PS-20000"}])
        self.assertEqual([(g["base"], g["suspeito"], len(g["copias"])) for g in grupos],
                         [("PS-10000", True, 2), ("PS-20000", False, 2)])


if __name__ == "__main__":
    unittest.main()

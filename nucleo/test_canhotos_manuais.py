# -*- coding: utf-8 -*-
"""py -3.11 -m unittest nucleo.test_canhotos_manuais"""
import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from nucleo import banco
from nucleo import canhotos_manuais as cm


def _jpeg(orientacao=None, tamanho=(40, 20)):
    img = Image.new("RGB", tamanho, "white")
    buf = io.BytesIO()
    if orientacao:
        exif = Image.Exif()
        exif[0x0112] = orientacao
        img.save(buf, "JPEG", exif=exif)
    else:
        img.save(buf, "JPEG")
    return buf.getvalue()


class ParaPdf(unittest.TestCase):
    def test_jpeg_vira_pdf(self):
        self.assertTrue(cm.para_pdf(_jpeg()).startswith(b"%PDF-"))

    def test_pdf_passa_igual(self):
        pdf = b"%PDF-1.4\n%fake\n"
        self.assertEqual(cm.para_pdf(pdf), pdf)

    def test_recusa_grande_heic_e_lixo(self):
        with self.assertRaises(cm.CanhotoInvalido):
            cm.para_pdf(b"%PDF-" + b"0" * (cm.LIMITE_BYTES + 1))
        with self.assertRaises(cm.CanhotoInvalido):
            cm.para_pdf(b"\x00\x00\x00\x18ftypheic" + b"0" * 50)
        with self.assertRaises(cm.CanhotoInvalido):
            cm.para_pdf(b"nao sou imagem")

    def test_heic_recusado_sem_pillow_heif(self):
        with mock.patch.object(cm, "heif_disponivel", return_value=False):
            with self.assertRaisesRegex(cm.CanhotoInvalido, "HEIC"):
                cm.para_pdf(b"\x00\x00\x00\x18ftypheic" + b"0" * 50)

    def test_heic_aceito_com_pillow_heif(self):
        falso = Image.new("RGB", (40, 20), "white")
        with mock.patch.object(cm, "heif_disponivel", return_value=True),                 mock.patch("PIL.Image.open", return_value=falso) as abrir:
            pdf = cm.para_pdf(b"\x00\x00\x00\x18ftypheic" + b"0" * 50)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertIn("HEIF", abrir.call_args.kwargs["formats"])

    def test_eps_disfarcado_e_recusado_sem_ghostscript(self):
        from PIL import EpsImagePlugin
        eps = (b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 20 20\n"
               b"%%EndComments\nnewpath 0 0 moveto 20 20 lineto stroke\nshowpage\n%%EOF\n")
        with mock.patch.object(EpsImagePlugin.EpsImageFile, "load", side_effect=OSError("gs")) as gs:
            with self.assertRaises(cm.CanhotoInvalido):
                cm.para_pdf(eps)
        gs.assert_not_called()

    def test_imagem_gigante_e_recusada(self):
        with mock.patch.object(cm, "MAX_PIXELS", 100):
            with self.assertRaises(cm.CanhotoInvalido):
                cm.para_pdf(_jpeg(tamanho=(40, 20)))          # 800 px > 100

    def test_foto_grande_e_reduzida(self):
        with mock.patch.object(cm, "LADO_MAXIMO", 20):
            pdf = cm.para_pdf(_jpeg(tamanho=(80, 40)))
        mb = pdf.split(b"/MediaBox")[1].split(b"]")[0]
        nums = [float(x) for x in mb.replace(b"[", b" ").split()]
        self.assertLessEqual(max(nums[2], nums[3]), 20 * 72 / 150 + 1)

    def test_orientacao_exif_aplicada(self):
        pdf = cm.para_pdf(_jpeg(orientacao=6, tamanho=(40, 20)))   # 6 = girar 90: vira retrato
        self.assertIn(b"/MediaBox", pdf)
        mb = pdf.split(b"/MediaBox")[1].split(b"]")[0]
        nums = [float(x) for x in mb.replace(b"[", b" ").split()]
        self.assertGreater(nums[3], nums[2])                       # altura > largura


class Salvar(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        p = mock.patch.object(banco, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)

    def test_grava_busca_e_substitui(self):
        conn = banco.conectar(self.db)
        try:
            r = cm.salvar(conn, "#ps-1-r1", 10, b"%PDF-1 a", "hugo")
            self.assertEqual(r["codigo"], "PS-1-R1")
            cm.salvar(conn, "PS-1-R1", 10, b"%PDF-1 b", "hugo")
        finally:
            conn.close()
        caminho = cm.caminho_canhoto_manual("#PS-1-R1", db_path=self.db)
        self.assertEqual(caminho.read_bytes(), b"%PDF-1 b")
        self.assertEqual(caminho.parent, self.db.parent / "canhotos_manuais")
        self.assertIsNone(cm.caminho_canhoto_manual("PS-2", db_path=self.db))

    def test_codigo_invalido_e_recusado(self):
        conn = banco.conectar(self.db)
        try:
            for ruim in ("../../X", "/var/www/x", "", "PS-1/../2"):
                with self.assertRaises(cm.CanhotoInvalido, msg=ruim):
                    cm.salvar(conn, ruim, 1, b"%PDF-1", "hugo")
        finally:
            conn.close()
        self.assertEqual(list((self.db.parent / "canhotos_manuais").glob("*")) if (self.db.parent / "canhotos_manuais").exists() else [], [])

    def test_servico_com_dois_pedidos_grava_os_dois(self):
        conn = banco.conectar(self.db)
        try:
            cm.salvar(conn, "PS-37189, PS-37176", 1, b"%PDF-1", "hugo")
        finally:
            conn.close()
        self.assertIsNotNone(cm.caminho_canhoto_manual("PS-37189", db_path=self.db))
        self.assertIsNotNone(cm.caminho_canhoto_manual("#PS-37176", db_path=self.db))

    def test_gcs_falha_nao_impede(self):
        conn = banco.conectar(self.db)
        try:
            with mock.patch("documentos_pedido.storage_gcs.enviar_documento", side_effect=RuntimeError("403")):
                r = cm.salvar(conn, "PS-3", 1, b"%PDF-1", "hugo", config={"gcs": {"bucket_name": "x"}})
        finally:
            conn.close()
        self.assertIsNone(r["caminho_gcs"])
        self.assertIsNotNone(cm.caminho_canhoto_manual("PS-3", db_path=self.db))


class Pendentes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        p = mock.patch.object(banco, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)
        self.conn = banco.conectar(self.db)
        self.addCleanup(self.conn.close)

    def pedido(self, codigo, data_rota, qtd=0, status="ENTREGUE", situacao="ENTREGUE", motorista="Iago",
               remetente="EMB A"):
        self.conn.execute("INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, status, qtd_checklists, remetente_nome, "
                          "destinatario_nome, origem) VALUES (?, ?, ?, ?, ?, 'Cliente', 'VUUPT')",
                          (codigo, int(codigo.split("-")[1]), status, qtd, remetente))
        rid = self.conn.execute("INSERT INTO nucleo_rotas (data_rota, provedor, vuupt_route_id, agent_id, motorista_nome, status) "
                                "VALUES (?, 'VUUPT', ?, 1, ?, 'CONCLUIDA')", (data_rota, int(codigo.split("-")[1]), motorista)).lastrowid
        pid = self.conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, codigo, situacao) VALUES (?, 0, ?, ?)",
                                (rid, codigo, situacao)).lastrowid
        self.conn.commit()
        return pid

    def test_filtra_quem_ja_tem_comprovante(self):
        self.pedido("PS-1", "2026-10-01")                      # pendente
        self.pedido("PS-2", "2026-10-02", qtd=1)               # tem checklist na Vuupt
        self.pedido("PS-3", "2026-10-03", qtd=None)            # sem informacao: fora
        self.pedido("PS-4", "2026-10-04", status="INSUCESSO", situacao="INSUCESSO")
        self.pedido("PS-5", "2026-07-01")                      # antes do periodo
        pid = self.pedido("PS-6", "2026-10-05")                # comprovante do app
        self.conn.execute("INSERT INTO nucleo_comprovantes (parada_id, tipo, uuid) VALUES (?, 'CANHOTO', 'u')", (pid,))
        self.pedido("PS-7", "2026-10-06")                      # canhoto ja enviado pelo painel
        cm.salvar(self.conn, "PS-7", 7, b"%PDF-1", "hugo")
        self.conn.commit()
        r = cm.pendentes(self.conn, desde="2026-08-10")
        self.assertEqual([l["codigo"] for l in r["linhas"]], ["PS-1"])
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["linhas"][0]["motorista"], "Iago")

    def test_entregue_sem_parada_entra_com_data_aproximada(self):
        for cod, atualizado in (("PS-8", "2026-10-02 10:00:00"), ("PS-9", "2026-07-01 10:00:00")):
            self.conn.execute("INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, status, qtd_checklists, remetente_nome, "
                              "destinatario_nome, origem, atualizado_em) VALUES (?, ?, 'ENTREGUE', 0, 'EMB', 'Cli', 'VUUPT', ?)",
                              (cod, int(cod[3:]), atualizado))
        self.conn.commit()
        linhas = cm.pendentes(self.conn, "2026-08-10")["linhas"]
        self.assertEqual([l["codigo"] for l in linhas], ["PS-8"])
        self.assertEqual((linhas[0]["data_rota"], linhas[0]["motorista"], linhas[0]["data_aproximada"]),
                         ("2026-10-02", None, True))
        self.assertEqual(cm.pendentes(self.conn, "2026-08-10", motorista="iago")["linhas"], [])

    def test_servico_de_registro_sem_ps_nao_entra(self):
        self.conn.execute("INSERT INTO nucleo_pedidos (codigo, vuupt_service_id, status, qtd_checklists, origem, atualizado_em) "
                          "VALUES ('REG-CLAUD-0510-01', 99, 'ENTREGUE', 0, 'VUUPT', '2026-10-09 10:00:00')")
        self.conn.commit()
        self.assertEqual(cm.pendentes(self.conn, "2026-08-10")["linhas"], [])

    def _reprovado(self, pid, por="HUMANO", validado_em="2026-12-14 10:00:00"):
        self.conn.execute("INSERT INTO nucleo_comprovantes (parada_id, tipo, uuid, resultado_validacao, validado_por, validado_em) "
                          "VALUES (?, 'CANHOTO', ?, 'REPROVADO', ?, ?)", (pid, f"u-{pid}-{por}-{validado_em}", por, validado_em))
        self.conn.commit()

    def test_reprovado_por_humano_entra_mesmo_com_checklist(self):
        self._reprovado(self.pedido("PS-7", "2026-10-06", qtd=1))
        linhas = cm.pendentes(self.conn, "2026-08-10", com_reprovados=True)["linhas"]
        self.assertEqual([(l["codigo"], l["motivo"]) for l in linhas], [("PS-7", "Foto reprovada pela equipe em 14/12")])

    def test_reprovado_so_pela_ia_nao_entra(self):
        self._reprovado(self.pedido("PS-7", "2026-10-06", qtd=1), por="IA")
        self.assertEqual(cm.pendentes(self.conn, "2026-08-10", com_reprovados=True)["linhas"], [])

    def test_com_canhoto_manual_sai_da_lista(self):
        self._reprovado(self.pedido("PS-7", "2026-10-06", qtd=1))
        cm.salvar(self.conn, "PS-7", 7, b"%PDF-1", "hugo")
        self.assertEqual(cm.pendentes(self.conn, "2026-08-10", com_reprovados=True)["linhas"], [])

    def test_quem_nunca_teve_foto_continua_com_motivo_vazio(self):
        self.pedido("PS-1", "2026-10-01")
        self.assertEqual([l["motivo"] for l in cm.pendentes(self.conn, "2026-08-10", com_reprovados=True)["linhas"]], [""])

    def test_sem_o_parametro_reprovado_com_checklist_nao_entra(self):
        # chave desligada: a consulta e a de antes da Tarefa 9
        self._reprovado(self.pedido("PS-7", "2026-10-06", qtd=1))
        self.pedido("PS-1", "2026-10-01")
        linhas = cm.pendentes(self.conn, "2026-08-10")["linhas"]
        self.assertEqual([(l["codigo"], l["motivo"]) for l in linhas], [("PS-1", "")])

    def test_filtros_e_paginacao(self):
        for i in range(1, 6):
            self.pedido(f"PS-{i}", f"2026-10-0{i}", motorista="Watson" if i % 2 else "Iago",
                        remetente="MARIA DOLORES" if i < 3 else "SOTILLE")
        self.assertEqual([l["codigo"] for l in cm.pendentes(self.conn, "2026-08-10", motorista="wat")["linhas"]],
                         ["PS-5", "PS-3", "PS-1"])
        self.assertEqual([l["codigo"] for l in cm.pendentes(self.conn, "2026-08-10", embarcador="dolores")["linhas"]],
                         ["PS-2", "PS-1"])
        self.assertEqual([l["codigo"] for l in cm.pendentes(self.conn, "2026-08-10", busca="ps-4")["linhas"]], ["PS-4"])
        p2 = cm.pendentes(self.conn, "2026-08-10", pagina=2, por_pagina=2)
        self.assertEqual(([l["codigo"] for l in p2["linhas"]], p2["total"]), (["PS-3", "PS-2"], 5))

    def test_parada_com_cerquilha_no_codigo_casa_com_o_pedido(self):
        pid = self.pedido("PS-1", "2026-10-01")
        self.conn.execute("UPDATE nucleo_paradas SET codigo = '#PS-1' WHERE id = ?", (pid,))
        self.conn.commit()
        for com in (False, True):
            l = cm.pendentes(self.conn, "2026-08-10", com_reprovados=com)["linhas"]
            self.assertEqual([(x["codigo"], x["motorista"], x["data_aproximada"]) for x in l], [("PS-1", "Iago", False)])
        self.conn.execute("INSERT INTO nucleo_comprovantes (parada_id, tipo, uuid) VALUES (?, 'CANHOTO', 'u')", (pid,))
        self.conn.commit()
        for com in (False, True):
            self.assertEqual(cm.pendentes(self.conn, "2026-08-10", com_reprovados=com)["linhas"], [])

    def test_consulta_nao_varre_as_paradas_inteiras(self):
        # em producao (16 mil paradas) varrer a tabela para cada pedido entregue levava 1 minuto:
        # a juncao por codigo tem que usar o indice idx_nucleo_paradas_codigo
        class Espia:
            def __init__(self, conn):
                self._conn, self.vistos = conn, []

            def execute(self, sql, params=()):
                self.vistos.append((sql, tuple(params)))
                return self._conn.execute(sql, params)

            def __getattr__(self, nome):
                return getattr(self._conn, nome)

        self.pedido("PS-1", "2026-10-01")
        for com in (False, True):
            espia = Espia(self.conn)
            cm.pendentes(espia, "2026-08-10", com_reprovados=com)
            consultas = [(s, p) for s, p in espia.vistos if "FROM nucleo_pedidos ped" in s]
            self.assertEqual(len(consultas), 2)
            for sql, params in consultas:
                plano = [r[3] for r in self.conn.execute("EXPLAIN QUERY PLAN " + sql, params)]
                varreduras = [d for d in plano if re.search(r"\bSCAN (TABLE nucleo_paradas AS )?p2?\b", d)]
                self.assertEqual(varreduras, [], plano)


if __name__ == "__main__":
    unittest.main()

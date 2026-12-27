# -*- coding: utf-8 -*-
"""
Aviso de rota adiada (botao "Mudar data" do Planejamento).

    py -3.11 -m unittest test_aviso_rota_adiada   (de dentro de painel_agentes/)
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _RAIZ / "portal_cliente", _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import aviso_rota_adiada as ara  # noqa: E402
import chamados as ch  # noqa: E402
import controle_notificacoes as cn  # noqa: E402
import grupos_equipe as ge  # noqa: E402

CNPJ_A = "11111111000111"
CNPJ_B = "22222222000122"

RASCUNHO = {
    "id": 7, "nome": "#3 ZONA NORTE", "motorista_nome": "João", "data_alvo": "2026-12-22",
    "paradas": [
        {"codigo": "PS-1", "sender_id": 101, "remetente_nome": "Alfa", "numero_nf": "123"},
        {"codigo": "PS-2", "sender_id": 202, "remetente_nome": "Beta"},
        {"codigo": "PS-3", "sender_id": 101, "remetente_nome": "Alfa", "numero_nf": "456"},
    ],
}
MOTIVO = "chuva na serra"


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "dados.db"
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE interno (cnpj_embarcador TEXT, sender_id INTEGER, nome_remetente TEXT, "
                     "apelido TEXT, email TEXT)")
        conn.executemany("INSERT INTO interno VALUES (?,?,?,?,?)", [
            (CNPJ_A, 101, "ALFA LTDA", "Alfa", "a@x.com"),
            (CNPJ_B, 202, "BETA LTDA", "Beta", "b@x.com"),
        ])
        conn.commit()
        conn.close()
        self.patch = mock.patch.object(ch, "DB_PATH", self.db)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _estado(self, estado):
        conn = cn.conectar(self.db)
        try:
            cn.definir_estado(conn, ara.TIPO_NOTIFICACAO, estado, "teste")
        finally:
            conn.close()

    def _avisar(self, config=None, avisar_embarcadores=True, sairam=None, desfecho="reenviada para João"):
        rascunho = {**RASCUNHO, "paradas": [dict(p) for p in RASCUNHO["paradas"]]}
        return ara.avisar(rascunho, "2026-12-22", "2026-12-23", MOTIVO, "hugo", config or {},
                          avisar_embarcadores=avisar_embarcadores, desfecho=desfecho, sairam=sairam,
                          db_path=self.db)

    def _chamados(self):
        conn = ch.conectar()
        try:
            rows = conn.execute("SELECT * FROM portal_chamados ORDER BY id").fetchall()
            return [(dict(r), [m["texto"] for m in ch.mensagens(conn, r["id"])]) for r in rows]
        finally:
            conn.close()

    def _ultimo_post_do_grupo(self):
        conn = ge.conectar(self.db)
        try:
            g = conn.execute("SELECT id FROM equipe_grupos WHERE nome = ?", (ara.NOME_GRUPO,)).fetchone()
            msgs = [m["texto"] for m in ge.mensagens(conn, g["id"])] if g else []
            return msgs[-1] if msgs else ""
        finally:
            conn.close()


class Avisar(_Base):
    def test_caixa_desmarcada_so_posta_no_grupo(self):
        with mock.patch.object(cn, "decidir", side_effect=AssertionError("nao deve consultar")):
            r = self._avisar(avisar_embarcadores=False)
        self.assertTrue(r["grupo"])
        self.assertEqual({e["aviso"] for e in r["embarcadores"]}, {"não avisado (caixa desmarcada)"})
        self.assertEqual(self._chamados(), [])
        post = self._ultimo_post_do_grupo()
        self.assertIn("Rota adiada · #3 ZONA NORTE · João · de 22/12 para 23/12", post)
        self.assertIn("Reenvio: reenviada para João", post)
        self.assertIn("Adiada por hugo", post)
        linhas = post.splitlines()
        self.assertEqual([l.split(":")[0] for l in linhas[1:4]], ["Motivo", "Adiada por hugo", "Reenvio"])
        self.assertIn("3 pedido(s) · 2 embarcador(es):", post)
        self.assertIn("Alfa (2): PS-1 · NF 123, PS-3 · NF 456 · não avisado (caixa desmarcada)", post)

    def test_sem_linha_na_tela_e_sem_forcar_destino_e_piloto(self):
        r = self._avisar(config={})
        self.assertEqual(self._chamados(), [])
        self.assertEqual(r["embarcadores"][0]["aviso"], "piloto: não enviado, prévia abaixo")
        post = self._ultimo_post_do_grupo()
        self.assertIn("Prévia para Alfa:", post)
        self.assertIn("Prévia para Beta:", post)
        self.assertIn("foi adiada para 23/12: chuva na serra.", post)

    def test_tipo_ligado_na_tela_abre_conversa_respondida(self):
        self._estado("LIGADO")
        r = self._avisar()
        chamados = self._chamados()
        self.assertEqual([c["cnpj_embarcador"] for c, _ in chamados], [CNPJ_A, CNPJ_B])
        alfa, msgs_alfa = chamados[0]
        self.assertEqual((alfa["status"], alfa["assunto"]), (ch.STATUS_RESPONDIDO, "Rota adiada"))
        self.assertEqual(msgs_alfa[0],
                         "A rota de entrega de 22/12 foi adiada para 23/12: chuva na serra.\n"
                         "Pedidos afetados: PS-1 · NF 123, PS-3 · NF 456.")
        self.assertNotIn("PS-2", msgs_alfa[0])
        self.assertTrue(msgs_alfa[0].count("Pedido") == 1)
        self.assertIn("Pedido afetado: PS-2", chamados[1][1][0])
        self.assertTrue(all(e["aviso"].startswith("avisado no chat") for e in r["embarcadores"]))
        self.assertNotIn("Prévia", self._ultimo_post_do_grupo())

    def test_desligado_nao_abre_conversa(self):
        self._estado("DESLIGADO")
        r = self._avisar()
        self.assertEqual(self._chamados(), [])
        self.assertEqual(r["embarcadores"][0]["aviso"], "NÃO avisado (tipo desligado)")

    def test_sairam_entra_no_grupo(self):
        self._avisar(sairam={"PS-9": "em espera na Stokki", "PS-8": "sem NF"})
        self.assertIn("Saíram da rota e voltaram ao pool: PS-9 (em espera na Stokki); PS-8 (sem NF)",
                      self._ultimo_post_do_grupo())

    def test_sem_sairam_nao_tem_a_linha(self):
        self._avisar()
        self.assertNotIn("Saíram da rota", self._ultimo_post_do_grupo())

    def test_falha_no_chat_nao_derruba(self):
        with mock.patch.object(ch, "conectar", side_effect=RuntimeError("chat fora")):
            r = self._avisar()
        self.assertTrue(r["grupo"])
        self.assertTrue(all(e["aviso"] == "NÃO avisado (erro: chat fora)" for e in r["embarcadores"]))
        self.assertIn("NÃO avisado (erro: chat fora)", self._ultimo_post_do_grupo())

    def test_falha_no_grupo_nao_derruba(self):
        with mock.patch.object(ara.arc, "_postar_grupo", side_effect=RuntimeError("banco")):
            r = self._avisar(avisar_embarcadores=False)
        self.assertFalse(r["grupo"])


if __name__ == "__main__":
    unittest.main()

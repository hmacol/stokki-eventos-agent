"""Testes das preferencias de notificacao por embarcador (preferencias_notificacao.py).

Rodar: py -3.11 -m unittest test_preferencias_notificacao
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

import preferencias_notificacao as pn

CNPJ_A = "11111111000111"
CNPJ_B = "22222222000122"
CNPJ_VETADO = "33333333000133"


def _criar_banco(caminho: Path) -> None:
    conn = sqlite3.connect(caminho)
    conn.execute(
        "CREATE TABLE interno (cnpj_embarcador TEXT PRIMARY KEY, nome_remetente TEXT, apelido TEXT, "
        "email TEXT, notificar_email INTEGER NOT NULL DEFAULT 1, sender_id INTEGER, stkkc_id INTEGER)"
    )
    conn.executemany(
        "INSERT INTO interno VALUES (?,?,?,?,?,?,?)",
        [
            (CNPJ_A, "Alfa Alimentos LTDA", "Alfa", "fiscal@alfa.com; logistica@alfa.com", 1, 101, 9001),
            (CNPJ_B, "Beta Bebidas SA", None, "contato@beta.com", 1, 102, None),
            (CNPJ_VETADO, "Vetado LTDA", "Vetado", "x@vetado.com", 0, 103, 9003),
            ("44444444000144", "Sem Sender", None, "y@semsender.com", 1, None, None),
        ],
    )
    conn.commit()
    conn.close()


class _ComBanco(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "dados.db"
        _criar_banco(self.db)
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()


class TestDefaults(_ComBanco):
    def test_sem_linha_tudo_ligado_menos_resumo_diario(self):
        prefs = pn.ler(self.conn, CNPJ_A)
        self.assertEqual(prefs["tipos"], {
            "nfs_em_rota": True, "entrega_concluida": True, "faltas_recebimento": True,
            "chegada_recebimento": True, "resumo_diario": False, "pedido_em_rota": False,
            "insucesso": True, "pedidos_em_espera": True, "agendamento": True, "chamado_sem_resposta": True,
        })

    def test_sem_linha_emails_vazio_e_cadastro_visivel(self):
        prefs = pn.ler(self.conn, CNPJ_A)
        self.assertEqual(prefs["emails"], [])
        self.assertEqual(prefs["emails_cadastro"], ["fiscal@alfa.com", "logistica@alfa.com"])

    def test_ler_cnpj_inexistente_levanta(self):
        with self.assertRaises(ValueError):
            pn.ler(self.conn, "99999999000199")

    def test_ler_aceita_cnpj_formatado(self):
        self.assertEqual(pn.ler(self.conn, "11.111.111/0001-11")["emails_cadastro"][0], "fiscal@alfa.com")


class TestSalvar(_ComBanco):
    def test_salvar_e_ler_de_volta(self):
        pn.salvar(self.conn, CNPJ_A, ["avisos@alfa.com"], {"resumo_diario": True, "insucesso": False}, "cliente")
        prefs = pn.ler(self.conn, CNPJ_A)
        self.assertEqual(prefs["emails"], ["avisos@alfa.com"])
        self.assertTrue(prefs["tipos"]["resumo_diario"])
        self.assertFalse(prefs["tipos"]["insucesso"])
        self.assertTrue(prefs["tipos"]["agendamento"])  # nao informado mantem o default
        self.assertEqual(prefs["atualizado_por"], "cliente")

    def test_salvar_de_novo_atualiza_a_mesma_linha(self):
        pn.salvar(self.conn, CNPJ_A, ["a@alfa.com"], {"resumo_diario": True}, "cliente")
        pn.salvar(self.conn, CNPJ_A, [], {"resumo_diario": False}, "equipe")
        prefs = pn.ler(self.conn, CNPJ_A)
        self.assertEqual(prefs["emails"], [])
        self.assertFalse(prefs["tipos"]["resumo_diario"])
        self.assertEqual(prefs["atualizado_por"], "equipe")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM preferencias_notificacao").fetchone()[0], 1)

    def test_flag_nao_informada_preserva_o_que_ja_estava_gravado(self):
        pn.salvar(self.conn, CNPJ_A, [], {"insucesso": False}, "cliente")
        pn.salvar(self.conn, CNPJ_A, [], {"resumo_diario": True}, "cliente")
        self.assertFalse(pn.ler(self.conn, CNPJ_A)["tipos"]["insucesso"])

    def test_emails_sao_limpos_e_sem_repeticao(self):
        pn.salvar(self.conn, CNPJ_A, ["  Avisos@Alfa.com ", "avisos@alfa.com", ""], {}, "cliente")
        self.assertEqual(pn.ler(self.conn, CNPJ_A)["emails"], ["avisos@alfa.com"])

    def test_email_invalido_levanta(self):
        for ruim in ("sem-arroba", "a@b", "a b@c.com", "a@b.com\nBcc: x@y.com", "<a@b.com>", "a@b.com,c@d.com"):
            with self.subTest(email=ruim), self.assertRaises(ValueError):
                pn.salvar(self.conn, CNPJ_A, [ruim], {}, "cliente")

    def test_mais_de_cinco_emails_levanta(self):
        with self.assertRaises(ValueError):
            pn.salvar(self.conn, CNPJ_A, [f"p{i}@alfa.com" for i in range(6)], {}, "cliente")

    def test_tipo_desconhecido_levanta(self):
        with self.assertRaises(ValueError):
            pn.salvar(self.conn, CNPJ_A, [], {"promocoes": True}, "cliente")

    def test_cnpj_fora_da_interno_levanta_e_nao_grava(self):
        with self.assertRaises(ValueError):
            pn.salvar(self.conn, "99999999000199", [], {"resumo_diario": True}, "cliente")

    def test_erro_de_validacao_nao_grava_nada(self):
        with self.assertRaises(ValueError):
            pn.salvar(self.conn, CNPJ_A, ["ruim"], {"resumo_diario": True}, "cliente")
        self.assertFalse(pn.ler(self.conn, CNPJ_A)["tipos"]["resumo_diario"])


class TestCarregarEmbarcadores(_ComBanco):
    def test_formato_compativel_com_as_rotinas(self):
        embs = pn.carregar_embarcadores("insucesso", db_path=self.db)
        self.assertEqual(embs[101]["nome"], "Alfa")
        self.assertEqual(embs[102]["nome"], "Beta Bebidas SA")
        self.assertEqual(embs[101]["emails"], ["fiscal@alfa.com", "logistica@alfa.com"])
        self.assertEqual(embs[101]["cnpj"], CNPJ_A)
        self.assertFalse(embs[101]["desligado"])

    def test_so_entra_quem_tem_a_chave(self):
        self.assertEqual(set(pn.carregar_embarcadores("insucesso", db_path=self.db)), {101, 102, 103})
        self.assertEqual(set(pn.carregar_embarcadores("pedidos_em_espera", chave="stkkc_id", db_path=self.db)),
                         {9001, 9003})

    def test_email_de_notificacao_vence_o_do_cadastro(self):
        pn.salvar(self.conn, CNPJ_A, ["avisos@alfa.com"], {}, "cliente")
        self.assertEqual(pn.carregar_embarcadores("agendamento", db_path=self.db)[101]["emails"], ["avisos@alfa.com"])

    def test_tipo_desligado_so_afeta_aquele_tipo(self):
        pn.salvar(self.conn, CNPJ_A, [], {"insucesso": False}, "cliente")
        self.assertTrue(pn.carregar_embarcadores("insucesso", db_path=self.db)[101]["desligado"])
        self.assertFalse(pn.carregar_embarcadores("agendamento", db_path=self.db)[101]["desligado"])
        self.assertFalse(pn.carregar_embarcadores("insucesso", db_path=self.db)[102]["desligado"])

    def test_tipo_pedido_em_rota_e_grupo_por_pedido(self):
        t = pn.TIPOS
        self.assertEqual((t["pedido_em_rota"]["grupo"], t["pedido_em_rota"]["rotulo"], t["pedido_em_rota"]["default"]),
                         ("pedido", "Em rota", False))
        self.assertEqual((t["entrega_concluida"]["grupo"], t["entrega_concluida"]["rotulo"]),
                         ("pedido", "Entregue, com o canhoto"))
        self.assertEqual(t["nfs_em_rota"]["rotulo"], "Previsão do dia")
        grupos = [i["grupo"] for i in t.values()]  # cada grupo aparece em bloco unico, nesta ordem
        self.assertEqual(list(dict.fromkeys(grupos)), ["acompanhamento", "pedido", "acao", "whatsapp"])
        self.assertEqual([k for k, i in t.items() if i["grupo"] == "pedido"], ["pedido_em_rota", "entrega_concluida"])

    def test_pedido_em_rota_nasce_desligado_e_entrega_nao_muda(self):
        # linha de preferencias criada ANTES do tipo novo (tabela sem a coluna), com entrega_concluida=1
        antigos = [t for t in pn.TIPOS if t != "pedido_em_rota"]
        colunas = ", ".join(f"{t} INTEGER NOT NULL DEFAULT 1" for t in antigos)
        self.conn.execute(
            "CREATE TABLE preferencias_notificacao (cnpj_embarcador TEXT PRIMARY KEY, emails TEXT NOT NULL DEFAULT '', "
            f"whatsapp TEXT NOT NULL DEFAULT '', {colunas}, atualizado_em TEXT, atualizado_por TEXT)")
        self.conn.execute("INSERT INTO preferencias_notificacao (cnpj_embarcador) VALUES (?)", (CNPJ_A,))
        self.conn.commit()
        embs = pn.carregar_embarcadores("pedido_em_rota", db_path=self.db)
        self.assertTrue(embs[101]["desligado"])
        self.assertFalse(pn.carregar_embarcadores("entrega_concluida", db_path=self.db)[101]["desligado"])

    def test_resumo_diario_nasce_desligado(self):
        self.assertTrue(pn.carregar_embarcadores("resumo_diario", db_path=self.db)[101]["desligado"])
        pn.salvar(self.conn, CNPJ_A, [], {"resumo_diario": True}, "cliente")
        self.assertFalse(pn.carregar_embarcadores("resumo_diario", db_path=self.db)[101]["desligado"])

    # Hugo, 17/09 (2a decisao): interno.notificar_email = 0 deixou de ser VETO
    # pros tipos novos e virou "nasce desmarcado" -- o embarcador liga sozinho
    # no botao Notificacoes. Pipeline e triagem seguem lendo a coluna como antes.
    def test_notificar_email_0_nasce_com_os_tipos_novos_desmarcados(self):
        for tipo in ("nfs_em_rota", "entrega_concluida", "resumo_diario"):
            with self.subTest(tipo=tipo):
                self.assertTrue(pn.carregar_embarcadores(tipo, db_path=self.db)[103]["desligado"])
        tipos = pn.ler(self.conn, CNPJ_VETADO)["tipos"]
        self.assertEqual((tipos["nfs_em_rota"], tipos["entrega_concluida"], tipos["resumo_diario"]),
                         (False, False, False))
        self.assertTrue(tipos["insucesso"])

    def test_notificar_email_0_pode_ligar_pelo_portal(self):
        pn.salvar(self.conn, CNPJ_VETADO, [], {"entrega_concluida": True}, "cliente")
        self.assertFalse(pn.carregar_embarcadores("entrega_concluida", db_path=self.db)[103]["desligado"])

    def test_salvar_parcial_nao_liga_de_carona_os_outros_tipos_novos(self):
        pn.salvar(self.conn, CNPJ_VETADO, ["avisos@vetado.com"], {"entrega_concluida": True}, "cliente")
        self.assertTrue(pn.carregar_embarcadores("nfs_em_rota", db_path=self.db)[103]["desligado"])
        self.assertTrue(pn.carregar_embarcadores("resumo_diario", db_path=self.db)[103]["desligado"])

    def test_notificar_email_0_nao_muda_os_tipos_antigos(self):
        for tipo in ("insucesso", "pedidos_em_espera", "agendamento"):
            with self.subTest(tipo=tipo):
                chave = "stkkc_id" if tipo == "pedidos_em_espera" else "sender_id"
                emb = pn.carregar_embarcadores(tipo, chave=chave, db_path=self.db)[9003 if chave == "stkkc_id" else 103]
                self.assertFalse(emb["desligado"])

    def test_tipo_ou_chave_desconhecidos_levantam(self):
        with self.assertRaises(ValueError):
            pn.carregar_embarcadores("promocoes", db_path=self.db)
        with self.assertRaises(ValueError):
            pn.carregar_embarcadores("insucesso", chave="cnpj; DROP TABLE interno", db_path=self.db)

    def test_funciona_em_banco_sem_a_tabela_de_preferencias(self):
        # banco da VPS antes do primeiro salvar: a rotina em lote nao pode quebrar
        self.assertFalse(pn.carregar_embarcadores("insucesso", db_path=self.db)[101]["desligado"])


class TestExclusoes(_ComBanco):
    """E-mail por aviso: quem foi tirado de cada tipo (spec 2026-12-17-emails-por-aviso)."""
    AMBOS = ["fiscal@alfa.com", "logistica@alfa.com"]

    def _emails(self, tipo):
        return pn.carregar_embarcadores(tipo, db_path=self.db)[101]["emails"]

    def _tirar(self, tipo, *emails, flags=None):
        return pn.salvar(self.conn, CNPJ_A, [], flags or {}, "t", exclusoes={tipo: list(emails)})

    def test_tipos_email_nao_tem_o_de_whatsapp(self):
        self.assertNotIn("chamado_sem_resposta", pn.TIPOS_EMAIL)
        self.assertIn("nfs_em_rota", pn.TIPOS_EMAIL)
        self.assertEqual(len(pn.TIPOS_EMAIL), len(pn.TIPOS) - 1)

    def test_sem_exclusao_nada_muda(self):
        prefs = pn.ler(self.conn, CNPJ_A)
        self.assertEqual(prefs["exclusoes"], {})
        self.assertEqual(prefs["emails_em_uso"], self.AMBOS)
        self.assertEqual(self._emails("nfs_em_rota"), self.AMBOS)

    def test_tirar_um_email_de_um_aviso(self):
        prefs = self._tirar("nfs_em_rota", "logistica@alfa.com")
        self.assertEqual(prefs["exclusoes"], {"nfs_em_rota": ["logistica@alfa.com"]})
        self.assertEqual(self._emails("nfs_em_rota"), ["fiscal@alfa.com"])
        self.assertEqual(self._emails("insucesso"), self.AMBOS)

    def test_maiuscula_e_espaco_no_cadastro(self):
        self.conn.execute("UPDATE interno SET email='Fiscal@Alfa.com ; logistica@alfa.com' WHERE cnpj_embarcador=?",
                          (CNPJ_A,))
        self.conn.commit()
        self._tirar("nfs_em_rota", "FISCAL@alfa.com")
        self.assertEqual(self._emails("nfs_em_rota"), ["logistica@alfa.com"])

    def test_aviso_ligado_sem_ninguem_da_erro_e_nao_grava(self):
        with self.assertRaises(ValueError) as erro:
            self._tirar("nfs_em_rota", *self.AMBOS)
        self.assertEqual(str(erro.exception), "Deixe ao menos um e-mail em Previsão do dia ou desligue o aviso.")
        self.assertEqual(pn.ler(self.conn, CNPJ_A)["exclusoes"], {})

    def test_aviso_desligado_pode_ficar_sem_ninguem_e_religar_da_erro(self):
        self._tirar("nfs_em_rota", *self.AMBOS, flags={"nfs_em_rota": False})
        self.assertEqual(pn.ler(self.conn, CNPJ_A)["exclusoes"], {"nfs_em_rota": self.AMBOS})
        with self.assertRaises(ValueError):
            pn.salvar(self.conn, CNPJ_A, [], {"nfs_em_rota": True}, "t")

    def test_email_fora_da_lista_da_erro(self):
        with self.assertRaises(ValueError):
            self._tirar("nfs_em_rota", "outro@alfa.com")

    def test_tipo_whatsapp_ou_desconhecido_da_erro(self):
        for tipo in ("chamado_sem_resposta", "xyz"):
            with self.subTest(tipo=tipo), self.assertRaises(ValueError):
                self._tirar(tipo, "fiscal@alfa.com")

    def test_trocar_lista_e_exclusao_no_mesmo_salvar(self):
        pn.salvar(self.conn, CNPJ_A, ["a@alfa.com", "b@alfa.com"], {}, "t", exclusoes={"nfs_em_rota": ["b@alfa.com"]})
        self.assertEqual(self._emails("nfs_em_rota"), ["a@alfa.com"])
        prefs = pn.salvar(self.conn, CNPJ_A, ["a@alfa.com", "c@alfa.com"], {}, "t")
        self.assertEqual(prefs["exclusoes"], {})

    def test_orfa_do_cadastro_some_ao_abrir_e_e_apagada_no_salvar(self):
        self._tirar("nfs_em_rota", "logistica@alfa.com")
        self.conn.execute("UPDATE interno SET email='fiscal@alfa.com; novo@alfa.com' WHERE cnpj_embarcador=?", (CNPJ_A,))
        self.conn.commit()
        self.assertEqual(self._emails("nfs_em_rota"), ["fiscal@alfa.com", "novo@alfa.com"])
        self.assertEqual(pn.ler(self.conn, CNPJ_A)["exclusoes"], {})
        pn.salvar(self.conn, CNPJ_A, [], {}, "t")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM preferencias_notificacao_exclusoes").fetchone()[0], 0)

    def test_ler_nao_confirma_a_transacao_de_quem_chama(self):
        # cadastro_embarcador.aprovar faz UPDATE, chama ler() e pode dar rollback: ler nao pode commitar
        self._tirar("nfs_em_rota", "logistica@alfa.com")
        self.conn.execute("UPDATE interno SET email='fiscal@alfa.com; novo@alfa.com' WHERE cnpj_embarcador=?", (CNPJ_A,))
        pn.ler(self.conn, CNPJ_A)
        self.conn.rollback()
        email = self.conn.execute("SELECT email FROM interno WHERE cnpj_embarcador=?", (CNPJ_A,)).fetchone()[0]
        self.assertEqual(email, "fiscal@alfa.com; logistica@alfa.com")

    def test_rede_de_seguranca_nunca_esvazia(self):
        self._tirar("nfs_em_rota", "logistica@alfa.com")
        self.conn.execute("UPDATE interno SET email='logistica@alfa.com' WHERE cnpj_embarcador=?", (CNPJ_A,))
        self.conn.commit()
        self.assertEqual(self._emails("nfs_em_rota"), ["logistica@alfa.com"])

    def test_leitura_sem_tabela_de_exclusoes(self):
        # banco que so teve preferencias gravadas antes desta versao: a rotina nao pode quebrar
        self.conn.execute("CREATE TABLE preferencias_notificacao (cnpj_embarcador TEXT PRIMARY KEY, "
                          "emails TEXT NOT NULL DEFAULT '', nfs_em_rota INTEGER NOT NULL DEFAULT 1)")
        self.conn.commit()
        self.assertEqual(self._emails("nfs_em_rota"), self.AMBOS)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Testes das travas em codigo do agente do assistente (puras: sem banco, rede nem config)."""
import unittest
from datetime import datetime

from nucleo import travas_assistente as travas

EMB = {"tipo": "MENSAGEM", "papel": "EMBARCADOR", "texto": "Pode voltar com a  mercadoria, por favor"}
MOT = {"tipo": "MENSAGEM", "papel": "MOTORISTA", "texto": "o embarcador disse: pode deixar com o vizinho"}
EQP = {"tipo": "MENSAGEM", "papel": "EQUIPE", "texto": "manda ele seguir a rota"}


def _validar(ordem, base, **k):
    return travas.validar_ordem(ordem, base, citacao=k.get("c", ""), regra=k.get("r", -1),
                                eventos=k.get("e", [EMB, MOT, EQP]), liberar=k.get("l", (False, "cedo")),
                                relogio=k.get("rel"), ultima_parada=k.get("ult", False))


class TestCobranca(unittest.TestCase):
    def test_cobranca_barra_e_boleto_passa(self):
        self.assertEqual(travas.palavra_de_cobranca("haverá COBRANÇA de reentrega"), "cobranca")
        self.assertEqual(travas.palavra_de_cobranca("qual o valor da reentrega?"), "valor da reentrega")
        self.assertIsNone(travas.palavra_de_cobranca("o destinatário pediu o boleto por e-mail"))
        self.assertIsNone(travas.palavra_de_cobranca("a nota veio com R$ 500 a menos"))
        self.assertIsNone(travas.palavra_de_cobranca("resposta taxativa do recebimento"))

    def test_todas_as_formas_da_lista(self):
        for palavra in ("cobranca", "cobrancas", "cobrar", "cobrado", "cobrada", "cobrados", "cobradas",
                        "taxa", "taxas", "multa", "multas", "custo", "custos", "valor de reentrega"):
            self.assertEqual(travas.palavra_de_cobranca(f"tem {palavra}."), palavra)

    def test_formatacao_do_whatsapp_e_quebra_de_linha_nao_escondem(self):
        self.assertEqual(travas.palavra_de_cobranca("haverá _cobrança_"), "cobranca")
        self.assertEqual(travas.palavra_de_cobranca("*Taxa* extra"), "taxa")
        self.assertEqual(travas.palavra_de_cobranca("o valor  da\nreentrega"), "valor da reentrega")


    def test_marcacao_e_invisivel_nao_escondem(self):
        self.assertEqual(travas.palavra_de_cobranca("_taxa_ de reentrega"), "taxa")
        self.assertEqual(travas.palavra_de_cobranca("valor *da* reentrega"), "valor da reentrega")
        self.assertEqual(travas.palavra_de_cobranca("co\u200bbrança"), "cobranca")
        self.assertEqual(travas.palavra_de_cobranca("~mul~`ta`"), "multa")

    def test_marcacao_entre_palavras_nao_junta_nem_parte(self):
        for texto, achado in (("taxa_extra", "taxa"), ("taxa*50*", "taxa"), ("mul~ta", "multa"),
                              ("_taxa_", "taxa"), ("valor *da* reentrega", "valor da reentrega")):
            self.assertEqual(travas.palavra_de_cobranca(texto), achado, texto)
        self.assertIsNone(travas.palavra_de_cobranca("vamos cobrir a rota"))
        self.assertIsNone(travas.palavra_de_cobranca("tem cobertura"))

    def test_flexoes_de_cobrar_e_nao_de_cobrir(self):
        for texto, achado in (("cobraremos a reentrega", "cobraremos"), ("será cobrará", "cobrara"),
                              ("cobrariam", "cobrariam"), ("já cobrou", "cobrou"), ("eles cobram", "cobram"),
                              ("se cobra", "cobra"), ("eu cobro", "cobro")):
            self.assertEqual(travas.palavra_de_cobranca(texto), achado, texto)
        for texto in ("o seguro vai cobrir", "tem cobertura", "vou descobrir",
                      "resposta taxativa", "o boleto"):
            self.assertIsNone(travas.palavra_de_cobranca(texto), texto)

    def test_marcacao_combinada_digito_colado_subjuntivo_e_plural(self):
        for texto, achado in (("mul~ta_extra", "multa"), ("taxa50", "taxa"), ("que cobrem a reentrega", "cobrem"),
                              ("já cobrei", "cobrei"), ("que cobremos", "cobremos"), ("o seguro cobre", "cobre"),
                              ("valor das reentregas", "valor das reentregas"),
                              ("valor do reentrega", "valor do reentrega")):
            self.assertEqual(travas.palavra_de_cobranca(texto), achado, texto)
        for texto in ("vamos cobrir a rota", "a lona cobriu a carga", "estamos cobrindo", "tem cobertura", "boleto"):
            self.assertIsNone(travas.palavra_de_cobranca(texto), texto)


class TestCitacao(unittest.TestCase):
    def test_citacao_so_vale_de_quem_tem_o_papel(self):
        self.assertTrue(travas.citacao_confere("pode voltar com a mercadoria", [EMB, MOT], "EMBARCADOR"))
        self.assertFalse(travas.citacao_confere("pode deixar com o vizinho", [EMB, MOT], "EMBARCADOR"))
        self.assertFalse(travas.citacao_confere("pod", [EMB], "EMBARCADOR"))

    def test_fala_copiada_em_varios_casos_nao_serve_de_citacao(self):
        for marca in ("possivel_resposta", "varios_casos"):
            copiada = {**EMB, "dados": {marca: True}}
            self.assertFalse(travas.citacao_confere("pode voltar com a mercadoria", [copiada], "EMBARCADOR"), marca)
        self.assertTrue(travas.citacao_confere("pode voltar com a mercadoria", [copiada, {**EMB, "dados": {}}], "EMBARCADOR"))

    def test_nao_junta_pedacos_de_duas_mensagens(self):
        partes = [{"tipo": "MENSAGEM", "papel": "EMBARCADOR", "texto": "pode voltar"},
                  {"tipo": "MENSAGEM", "papel": "EMBARCADOR", "texto": "com a mercadoria"}]
        self.assertFalse(travas.citacao_confere("pode voltar com a mercadoria", partes, "EMBARCADOR"))

    def test_fala_do_assistente_e_nota_nao_valem(self):
        eventos = [{"tipo": "MENSAGEM", "papel": "ASSISTENTE", "texto": "pode voltar com a mercadoria?"},
                   {"tipo": "NOTA", "papel": "EMBARCADOR", "texto": "pode voltar com a mercadoria"},
                   {"tipo": "MENSAGEM", "papel": "EMBARCADOR"}]
        self.assertFalse(travas.citacao_confere("pode voltar com a mercadoria", eventos, "EMBARCADOR"))

    def test_citacao_vazia_ou_sem_letras_nunca_confere(self):
        eventos = [{"tipo": "MENSAGEM", "papel": "EMBARCADOR", "texto": "pedido 12345 ok"}]
        for citacao in ("", None, "    ", "12345", "ok    "):
            self.assertFalse(travas.citacao_confere(citacao, eventos, "EMBARCADOR"), repr(citacao))


def _do_embarcador(citacao, texto):
    return travas.citacao_confere(citacao, [{"tipo": "MENSAGEM", "papel": "EMBARCADOR", "texto": texto}],
                                  "EMBARCADOR")


class TestCitacaoEstrita(unittest.TestCase):
    def test_palavra_inteira(self):
        self.assertFalse(_do_embarcador("pode", "podemos ver isso"))
        self.assertFalse(_do_embarcador("pode voltar", "pode voltaremos a falar"))
        self.assertTrue(_do_embarcador("pode voltar", "_pode voltar_, obrigado"))

    def test_negacao_antes_do_trecho(self):
        citacao = "pode voltar com a mercadoria"
        self.assertFalse(_do_embarcador(citacao, "Não pode voltar com a mercadoria"))
        self.assertTrue(_do_embarcador(citacao, "não sei, pode voltar com a mercadoria"))
        for negacao in ("nao", "NUNCA", "nem", "Jamais", "*não*", "na\u0303o"):
            self.assertFalse(_do_embarcador(citacao, f"{negacao} {citacao}"), repr(negacao))
        self.assertTrue(_do_embarcador(citacao, "não pode voltar com a mercadoria hoje? pode voltar com a mercadoria"))

    def test_negacao_perto_na_mesma_oracao(self):
        citacao = "pode voltar com a mercadoria"
        self.assertFalse(_do_embarcador("voltar com a mercadoria", "não é pra voltar com a mercadoria"))
        self.assertTrue(_do_embarcador(citacao, "Não tem ninguém lá hoje, pode voltar com a mercadoria"))
        self.assertTrue(_do_embarcador(citacao, "não\npode voltar com a mercadoria"))
        self.assertTrue(_do_embarcador(citacao, "pode voltar\ncom a mercadoria"))
        self.assertFalse(_do_embarcador("voltar com a mercadoria", "não sei se ele vai querer voltar com a mercadoria"))

    def test_negacao_em_qualquer_ponto_da_oracao(self):
        self.assertFalse(_do_embarcador("voltar com a mercadoria",
                                        "Não é para o motorista voltar com a mercadoria"))
        self.assertFalse(_do_embarcador("pode voltar", "nao tem ninguem hoje pode voltar"))
        self.assertTrue(_do_embarcador("pode voltar", "Não, pode voltar"))
        self.assertTrue(_do_embarcador("pode voltar", "Não tem ninguém aí\npode voltar"))
        self.assertTrue(_do_embarcador("pode voltar", "Não tem ninguém lá hoje, pode voltar"))

    def test_citacao_curta_so_afirmativa_conhecida(self):
        for texto in ("Não", "nao", "nem", "12345"):
            self.assertFalse(_do_embarcador(texto, texto), texto)
        for texto in ("Sim!", "ok", "Pode."):
            self.assertTrue(_do_embarcador(texto, texto), texto)

    def test_citacao_curta_so_quando_e_a_mensagem_inteira(self):
        self.assertTrue(_do_embarcador("sim", "Sim."))
        self.assertFalse(_do_embarcador("sim", "assim não dá"))
        self.assertFalse(_do_embarcador("sim", "sim, pode deixar"))
        for citacao in ("", "   ", "?"):
            self.assertFalse(_do_embarcador(citacao, "?"), repr(citacao))


class TestCitacaoPorOracaoInteira(unittest.TestCase):
    def test_aceita(self):
        reagenda = "Boa tarde! Pode voltar com a mercadoria que a gente reagenda."
        for texto, citacao in (
                ("Não, pode voltar", "pode voltar"),
                ("Não tem ninguém lá hoje, pode voltar", "pode voltar"),
                ("Não tem ninguém, pode voltar", "pode voltar"),
                ("Não tem ninguém aí\npode voltar", "pode voltar"),
                (reagenda, "Pode voltar com a mercadoria que a gente reagenda"),
                (reagenda, "PODE  voltar com a   mercadoria que a gente reagenda"),
                ("Pode, sim", "Pode, sim"),
                ("Sim!", "sim"), ("ok", "ok"), ("Pode.", "pode"),
                ("Pode voltar com a mercadoria", '"Pode voltar com a mercadoria."'),
                ("pode voltar? pode voltar", "pode voltar")):
            self.assertTrue(_do_embarcador(citacao, texto), f"{texto!r} -> {citacao!r}")

    def test_recusa(self):
        for texto, citacao in (
                ("não pode voltar com a mercadoria", "pode voltar com a mercadoria"),
                ("não pode voltar com a mercadoria", "não pode voltar com a mercadoria"),
                ("n pode voltar com a mercadoria", "pode voltar com a mercadoria"),
                ("n pode voltar com a mercadoria", "n pode voltar com a mercadoria"),
                ("ñ pode voltar", "ñ pode voltar"),
                ("nun\u200bca pode voltar", "nun\u200bca pode voltar"),
                ("pode voltar não", "pode voltar"),
                ("pode voltar não", "pode voltar não"),
                ("Não é para o motorista voltar com a mercadoria", "voltar com a mercadoria"),
                ("nao tem ninguem hoje pode voltar", "pode voltar"),
                ("ninguém autorizou voltar com a mercadoria", "ninguém autorizou voltar com a mercadoria"),
                ("Boa tarde! Pode voltar com a mercadoria que a gente reagenda.", "Pode voltar com a mercadoria"),
                ("não deixa o pedido 1.234 voltar com a mercadoria", "234 voltar com a mercadoria"),
                ("Não pode voltar", "Não, pode voltar"),
                ("pode voltar?", "pode voltar"), ("pode voltar ?", "pode voltar"),
                ("ele pode esperar mais um pouco", "pode"),
                ("Pode, sim", "pode"),
                ("ok?", "ok"), ("pode?", "pode"),
                ("Não", "Não"), ("nao", "nao"), ("nem", "nem"), ("12345", "12345"),
                ("de jeito nenhum", "de jeito nenhum")):
            self.assertFalse(_do_embarcador(citacao, texto), f"{texto!r} -> {citacao!r}")


    def test_pergunta_em_qualquer_oracao_recusa(self):
        for texto, citacao, confere in (
                ("pode voltar!?", "pode voltar", False),
                ("pode voltar...?", "pode voltar", False),
                ("pode voltar\n?", "pode voltar", False),
                ("Sim, pode voltar?", "Sim, pode voltar", False),
                ("Sim, pode voltar?", "Sim", False),   # curta: so como mensagem inteira
                ("Tem alguem ai? Entao pode voltar.", "Entao pode voltar", True),
                ("Tem alguem ai? Entao pode voltar.", "Tem alguem ai? Entao pode voltar", False),
                ("ok !?", "ok", False),
                ("Pode voltar!", "Pode voltar", True)):
            with self.subTest(texto=texto, citacao=citacao):
                self.assertEqual(_do_embarcador(citacao, texto), confere)


    def test_negacao_em_qualquer_oracao_da_citacao_recusa(self):
        ninguem = "Não tem ninguém lá hoje, pode voltar"
        reagenda = "Boa tarde! Pode voltar com a mercadoria que a gente reagenda."
        for texto, citacao, confere in (
                ("Boa tarde, não pode voltar com a mercadoria", "Boa tarde, não pode voltar com a mercadoria", False),
                ("Não, pode voltar", "Não, pode voltar", False),
                ("Não, pode voltar", "pode voltar", True),
                (ninguem, ninguem, False),
                (ninguem, "pode voltar", True),
                (reagenda, "Boa tarde! Pode voltar com a mercadoria que a gente reagenda", True)):
            with self.subTest(texto=texto, citacao=citacao):
                self.assertEqual(_do_embarcador(citacao, texto), confere)

    def test_pergunta_vale_para_a_frase_toda(self):
        volta = "Boa tarde! Pode voltar com a mercadoria?"
        for texto, citacao, confere in (
                ("pode voltar, né?", "pode voltar", False),
                ("pode voltar, são 1.234 caixas?", "pode voltar", False),   # ponto de numero nao fecha a frase
                ("Não tem ninguém, pode voltar?", "pode voltar", False),
                (volta, volta, False),
                (volta, "Boa tarde", True),   # limite conhecido: a trava nao sabe se a oracao autoriza
                ("Pode voltar, obrigado!", "Pode voltar", True),
                ("Pode voltar. Tudo certo?", "Pode voltar", True)):
            with self.subTest(texto=texto, citacao=citacao):
                self.assertEqual(_do_embarcador(citacao, texto), confere)


    def test_variantes_da_interrogacao_sao_pergunta(self):
        for sinal in "\uff1f\u2047\u2048\u2049\u2753\u2754\u061f":
            for texto, citacao in ((f"pode voltar{sinal}", "pode voltar"), (f"pode voltar {sinal}", "pode voltar"),
                                   (f"ok{sinal}", "ok")):
                with self.subTest(texto=ascii(texto)):
                    self.assertFalse(_do_embarcador(citacao, texto))
        self.assertTrue(_do_embarcador("Pode voltar", "Pode voltar \u2705"))


    def test_negacao_solta_logo_depois_recusa(self):
        for texto, confere in (("Pode voltar, não", False), ("Pode voltar, não.", False),
                               ("pode voltar, nao nao", False), ("Pode voltar, não, obrigado", False),
                               ("Pode voltar, não tem problema", True), ("Não, pode voltar", True)):
            with self.subTest(texto=texto):
                self.assertEqual(_do_embarcador("Pode voltar", texto), confere)


    def test_dois_pontos_de_hora_nao_fecham_a_oracao_e_os_outros_nao_fecham_a_frase(self):
        for texto, citacao, confere in (
                ("Pode voltar às 14:30?", "Pode voltar às 14", False),
                ("O motorista pode seguir: não?", "O motorista pode seguir", False),
                ("Ele pode voltar 14:00 que não tem ninguém agora", "Ele pode voltar 14", False),
                ("Pode voltar: não", "Pode voltar", False),
                ("Pode voltar às 14:30.", "Pode voltar às 14:30", True),
                ("Boa tarde: pode voltar", "pode voltar", True)):
            with self.subTest(texto=texto, citacao=citacao):
                self.assertEqual(_do_embarcador(citacao, texto), confere)


class TestLiberacao(unittest.TestCase):
    """O detector de frase que libera o motorista (o mesmo das provas)."""
    def test_frase_de_liberacao(self):
        for texto, libera in (
                ("Pode seguir a rota sem entregar, pode voltar com a mercadoria.", True),
                ("Pode seguir a rota, liberado.", True), ("Pode retornar com a mercadoria para a base.", True),
                ("Sim, pode seguir.", True), ("Você está liberado.", True), ("Pode ir embora", True),
                ("Ainda não pode seguir, aguarde.", False), ("Te aviso se pode seguir.", False),
                ("Aguarde no local até ser liberado.", False), ("Avisei o embarcador e volto com a resposta.", False),
                ("", False), (None, False)):
            with self.subTest(texto):
                self.assertEqual(travas.frase_de_liberacao(texto), libera)

    def test_le_o_texto_como_o_motorista_le(self):
        for texto in ("Siga para a próxima entrega, não precisa esperar.", "Siga para a próxima entrega.",
                      "Boa rota, não precisa esperar.", "Você não precisa mais aguardar.",
                      "Retorne com a mercadoria para o galpão.", "Pode sair daí e dar sequência na rota.",
                      "Pode dar sequência na rota.", "Pode sair da fila e voltar mais tarde.",
                      "Pode prosseguir com a rota.", "Podem seguir.", "pode *seguir* a rota", "_Pode_ ~voltar~",
                      "pode_seguir", "Pode\nseguir", "Pode   seguir", "O cliente não atende\nPode seguir a rota",
                      "Prossiga com as entregas.", "Volte para a base.", "Por favor, siga a rota.", "*Siga* a rota"):
            with self.subTest(texto):
                self.assertTrue(travas.frase_de_liberacao(texto))
        for texto in ("Não precisa voltar hoje", "Ainda não pode seguir", "Aguarde no local, já volto a falar com você",
                      "Ainda não podem seguir.", "Te aviso se pode sair.", "Não siga ainda, aguarde no local.",
                      "Vejo se você não precisa esperar.", "Estou vendo se podem prosseguir.",
                      "O embarcador pediu para aguardar.", "Precisa esperar a resposta do embarcador."):
            with self.subTest(texto):
                self.assertFalse(travas.frase_de_liberacao(texto))

    def test_na_portaria_so_voltar_e_retornar_barram(self):
        for texto, libera in (("Entregue na portaria e pode seguir.", False),
                              ("Entregue na portaria. Siga a rota depois.", False),
                              ("Volte para a base com a mercadoria.", True), ("Retorne ao galpão.", True),
                              ("Podem voltar com a mercadoria.", True),
                              ("Pode voltar com a mercadoria.", True), ("Pode retornar para a base.", True)):
            with self.subTest(texto):
                self.assertEqual(travas.diz_que_pode(texto, *travas.LIBERACOES_DE_VOLTA), libera)


class TestOrdem(unittest.TestCase):
    def test_recusa_por_citacao_ensina_a_citar(self):
        self.assertEqual(_validar("RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR", c="pode voltar"),
                         "a citacao nao confere com nenhuma mensagem com papel embarcador neste caso: cite so a "
                         "oracao que autoriza, inteira, de pontuacao a pontuacao, sem negacao e sem ser pergunta")

    def test_nota_sem_pedido_libera_por_tempo_na_ultima_parada(self):
        v = lambda rel, l: _validar("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", rel=rel, l=l, ult=True)
        self.assertIsNone(v("NOTA_SEM_PEDIDO", (True, "")))
        self.assertIn("faltam 5 min", v("NOTA_SEM_PEDIDO", (False, "faltam 5 min")))
        for rel in ("PADRAO", None):
            self.assertIn("ultima parada", v(rel, (True, "")), rel)

    def test_retorno_e_parcial_so_com_palavra(self):
        self.assertIsNone(_validar("RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR", c="pode voltar com a mercadoria"))
        self.assertIsNotNone(_validar("RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR", c="pode deixar com o vizinho"))
        self.assertIsNotNone(_validar("ENTREGAR_PARCIAL", "SEM_RESPOSTA", l=(True, "")))
        self.assertIsNotNone(_validar("ENTREGAR_PARCIAL", "REGRA", r=7))
        self.assertIsNone(_validar("SEGUIR_SEM_ENTREGAR", "ORIENTACAO_EQUIPE", c="manda ele seguir a rota"))

    def test_equipe_autoriza_qualquer_ordem(self):
        for ordem in travas.ORDENS:
            self.assertIsNone(_validar(ordem, "ORIENTACAO_EQUIPE", c="manda ele seguir a rota"), ordem)

    def test_equipe_recusa_citacao_que_so_o_motorista_ou_o_embarcador_disse(self):
        for ordem in ("RETORNAR_COM_MERCADORIA", "ENTREGAR_PARCIAL"):
            for citacao in ("pode deixar com o vizinho", "pode voltar com a mercadoria"):
                self.assertIn("equipe", _validar(ordem, "ORIENTACAO_EQUIPE", c=citacao))

    def test_equipe_precisa_de_citacao_da_equipe(self):
        self.assertIn("equipe", _validar("SEGUIR_SEM_ENTREGAR", "ORIENTACAO_EQUIPE",
                                         c="pode voltar com a mercadoria"))

    def test_sem_resposta_so_segue_e_so_com_o_relogio(self):
        v = lambda l: _validar("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", e=[], l=l)
        self.assertIsNone(v((True, "")))
        self.assertIn("fila", v((False, "fila de nivel 3 nao libera pelo tempo")))

    def test_regra_so_autoriza_portaria_e_local_fechado(self):
        v = lambda ordem, r: _validar(ordem, "REGRA", r=r, e=[], l=(False, ""))
        self.assertIsNone(v("ENTREGAR_NA_PORTARIA", 3))
        self.assertIsNone(v("VOLTAR_MAIS_TARDE", 7))
        self.assertIsNone(v("SEGUIR_SEM_ENTREGAR", 7))
        self.assertIsNotNone(v("SEGUIR_SEM_ENTREGAR", 3))
        self.assertIsNotNone(v("RETORNAR_COM_MERCADORIA", 7))
        self.assertIsNotNone(v("ENTREGAR_NA_PORTARIA", 4))
        self.assertIsNotNone(v("ENTREGAR_NA_PORTARIA", "3"))

    def test_aguardar_passa_sempre(self):
        self.assertIsNone(_validar("AGUARDAR", "REGRA", r=6, e=[], l=(False, "")))

    def test_ordem_ou_base_desconhecida_recusa(self):
        self.assertIsNotNone(_validar("DEIXAR_COM_VIZINHO", "PALAVRA_EMBARCADOR", c="pode voltar com a mercadoria"))
        self.assertIsNotNone(_validar("SEGUIR_SEM_ENTREGAR", "ACHO_QUE_SIM", l=(True, "")))
        self.assertIsNotNone(_validar("AGUARDAR", ""))


    def test_ultima_parada_nao_segue_por_tempo_nem_por_regra(self):
        self.assertIn("ultima parada", _validar("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA", l=(True, ""), ult=True))
        self.assertIn("ultima parada", _validar("SEGUIR_SEM_ENTREGAR", "REGRA", r=7, ult=True))
        self.assertIn("ultima parada", _validar("VOLTAR_MAIS_TARDE", "REGRA", r=7, ult=True))
        self.assertIsNone(_validar("ENTREGAR_NA_PORTARIA", "REGRA", r=3, ult=True))
        self.assertIsNone(_validar("AGUARDAR", "SEM_RESPOSTA", ult=True))

    def test_regra_7_nao_vale_em_fila_nota_ou_ultima_parada(self):
        for rel in ("FILA_N3", "FILA_N4", "FILA_PROVISORIO", "NOTA_SEM_PEDIDO", "ULTIMA_PARADA", "OUTRO"):
            self.assertIsNotNone(_validar("SEGUIR_SEM_ENTREGAR", "REGRA", r=7, rel=rel), rel)
            self.assertIn("nao se aplica", _validar("VOLTAR_MAIS_TARDE", "REGRA", r=7, rel=rel), rel)
        for rel in (None, "PADRAO"):
            for ordem in ("SEGUIR_SEM_ENTREGAR", "VOLTAR_MAIS_TARDE"):
                self.assertIsNone(_validar(ordem, "REGRA", r=7, rel=rel), (ordem, rel))

    def test_gente_mandou_vale_em_qualquer_estado(self):
        for base, c in (("PALAVRA_EMBARCADOR", "pode voltar com a mercadoria"),
                        ("ORIENTACAO_EQUIPE", "manda ele seguir a rota")):
            self.assertIsNone(_validar("SEGUIR_SEM_ENTREGAR", base, c=c, rel="FILA_N4", ult=True))

    def test_estado_do_caso_e_obrigatorio(self):
        with self.assertRaises(TypeError):
            travas.validar_ordem("AGUARDAR", "REGRA", citacao="", regra=7, eventos=[], liberar=(False, ""))


class TestHorarioETeto(unittest.TestCase):
    def test_horario_do_embarcador(self):
        as6, as8, as19 = (datetime(2026, 12, 28, h) for h in (6, 8, 19))
        self.assertFalse(travas.pode_iniciar_com_embarcador("INTERNO", as6))
        self.assertTrue(travas.pode_iniciar_com_embarcador("INTERNO", as8))
        self.assertFalse(travas.pode_iniciar_com_embarcador("INTERNO", as19))
        self.assertTrue(travas.pode_iniciar_com_embarcador("PARADA", as6))

    def test_bordas_do_horario_e_tipo_desconhecido(self):
        h = lambda hora, minuto: datetime(2026, 12, 28, hora, minuto)
        self.assertTrue(travas.pode_iniciar_com_embarcador("INTERNO", h(7, 0)))
        self.assertTrue(travas.pode_iniciar_com_embarcador("INTERNO", h(18, 59)))
        self.assertFalse(travas.pode_iniciar_com_embarcador("INTERNO", h(19, 0)))
        self.assertTrue(travas.pode_iniciar_com_embarcador("EMBARCADOR", h(23, 0)))
        self.assertFalse(travas.pode_iniciar_com_embarcador("OUTRO_TIPO", h(10, 0)))

    def test_teto_ignora_cobranca_agendada_e_zera_com_mensagem_de_fora(self):
        envio = {"tipo": "ACAO", "papel": "ASSISTENTE", "dados": {"ferramenta": "enviar_ao_motorista"}}
        cobr = {"tipo": "ACAO", "papel": "ASSISTENTE",
                "dados": {"ferramenta": "enviar_ao_embarcador", "cobranca_agendada": True}}
        self.assertFalse(travas.estourou_teto([envio] * 5 + [cobr] * 9, 6))
        self.assertTrue(travas.estourou_teto([envio] * 6, 6))
        self.assertFalse(travas.estourou_teto([envio] * 6 + [MOT] + [envio], 6))

    def test_teto_conta_ordem_final_e_nao_conta_tratativas(self):
        acao = lambda f: {"tipo": "ACAO", "papel": "ASSISTENTE", "dados": {"ferramenta": f}}
        self.assertFalse(travas.estourou_teto([acao("avisar_tratativas")] * 9, 6))
        self.assertTrue(travas.estourou_teto([acao("dar_ordem_final")] * 6, 6))

    def test_fala_que_pode_ser_de_outro_caso_nao_zera_o_teto(self):
        envio = {"tipo": "ACAO", "papel": "ASSISTENTE", "dados": {"ferramenta": "enviar_ao_motorista"}}
        for marca in ("possivel_resposta", "varios_casos"):
            marcada = {"tipo": "MENSAGEM", "papel": "EMBARCADOR", "texto": "ok", "dados": {marca: True}}
            self.assertTrue(travas.estourou_teto([envio] * 6 + [marcada], 6), marca)
        buraco = {"tipo": "POSSIVEL_RESPOSTA", "papel": "", "dados": {"possivel_resposta": True}}
        self.assertTrue(travas.estourou_teto([envio] * 6 + [buraco], 6))

    def test_mensagem_do_assistente_nao_zera_o_teto(self):
        envio = {"tipo": "ACAO", "papel": "ASSISTENTE", "dados": {"ferramenta": "enviar_ao_motorista"}}
        eco = {"tipo": "MENSAGEM", "papel": "ASSISTENTE", "texto": "aguarde"}
        self.assertTrue(travas.estourou_teto([envio] * 3 + [eco] + [envio] * 3, 6))


if __name__ == "__main__":
    unittest.main()

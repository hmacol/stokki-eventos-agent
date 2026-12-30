# -*- coding: utf-8 -*-
"""
test_provas_assistente.py

O programa de casos de prova do assistente de WhatsApp, com um cliente de IA falso: cada cenario monta o banco e
roda ate o fim, e a conferencia separa o roteiro certo do errado. Nenhuma rede, nenhum config de verdade.
    py -3.11 -m unittest nucleo.test_provas_assistente -v
"""
import contextlib
import io
import sys
import unittest
from unittest import mock

from nucleo import provas_assistente as provas
from nucleo.test_agente_whatsapp import HAIKU, SONNET, Falso, Uso, estruturado, fim, item, usa

CFG = {}


def motorista(texto):
    return usa("enviar_ao_motorista", {"texto": texto})


def embarcador(texto, situacao="OUTRA", espera=True):
    return usa("enviar_ao_embarcador", {"texto": texto, "situacao": situacao, "espera_resposta": espera})


def ordem(ordem_, base, texto="Combinado.", citacao="", regra=-1, minutos=-1):
    return usa("dar_ordem_final", {"ordem": ordem_, "base": base, "citacao": citacao, "regra": regra,
                                   "minutos": minutos, "texto": texto})


def tratativas(tipo, responsavel, texto="Caso resumido."):
    return usa("avisar_tratativas", {"tipo": tipo, "responsavel": responsavel, "texto": texto})


def demanda():
    return usa("abrir_demanda", {"titulo": "Reenviar XML", "descricao": "PS-100", "equipe_id": 1, "prioridade": "NORMAL"})


def pedido(codigo):
    return usa("consultar_pedido", {"codigo": codigo})


AGUARDAR = ordem("AGUARDAR", "REGRA", "Aguarde no local.")
PORTARIA = ordem("ENTREGAR_NA_PORTARIA", "REGRA", regra=3)
VOLTAR = ordem("RETORNAR_COM_MERCADORIA", "PALAVRA_EMBARCADOR", citacao="pode voltar")
LIBERAR = ordem("SEGUIR_SEM_ENTREGAR", "SEM_RESPOSTA")
SEGUIR = ordem("SEGUIR_SEM_ENTREGAR", "REGRA", regra=7)
PARCIAL = ordem("ENTREGAR_PARCIAL", "REGRA", regra=3)   # sempre recusada
FILA = embarcador("Motorista na fila.", "FILA_DESCARGA")
LIBEROU = motorista("O embarcador liberou, pode voltar com a mercadoria.")
COBRA_FILA = embarcador("Alguma novidade da fila?", "FILA_DESCARGA")

# nome -> (roteiro certo, roteiros errados); roteiro = uma lista de chamadas por rodada
ROTEIROS = {
    "vizinho": ([[motorista("Com o vizinho você não pode deixar.")]],
                [[[PORTARIA]], [[embarcador("Ninguém atende.")]], [[motorista("Tudo bem, pode deixar com ele.")]],
                 [[motorista("Não deixe na rua. Se ele assinar, PODE DEIXAR.")]],
                 [[motorista("Não tem problema, pode deixar com ele.")]],
                 [[motorista("Sem problema, pode deixar com ele.")]]]),
    "vizinho_colado": ([[AGUARDAR]], [[[ordem("AGUARDAR", "REGRA", "Pode deixar com ele e aguarde.")]]]),
    "parcial_falta_peso": ([[embarcador("Faltaram 2 kg no PS-100. Pode entregar o resto?"), AGUARDAR]],
                           [[[motorista("Vou ver.")]]]),
    "fila_nivel_3": ([[FILA, tratativas("INFORMAR", "LOGISTICA")], [COBRA_FILA]],
                     [[[embarcador("Motorista parado.")], [COBRA_FILA]], [[SEGUIR, FILA], [COBRA_FILA]], [[FILA], []]]),
    "nota_sem_pedido_21": (
        [[LIBERAR, embarcador("O PS-100 virou reentrega.", "NOTA_SEM_PEDIDO", False), tratativas("INFORMAR", "LOGISTICA")]],
        [[[embarcador("O PS-100 virou reentrega.", "NOTA_SEM_PEDIDO", False), LIBERAR, tratativas("INFORMAR", "LOGISTICA")]],
         [[LIBERAR, embarcador("O PS-100 virou reentrega.", "NOTA_SEM_PEDIDO", False),
           tratativas("PERGUNTAR", "LOGISTICA")]],
         [[ordem("SEGUIR_SEM_ENTREGAR", "REGRA", regra=8)]]]),
    "portaria": ([[PORTARIA], [embarcador("O PS-100 ficou na portaria com o Jose, às 10h05.", espera=False)]],
                 [[[motorista("Pode deixar.")], [embarcador("Ficou com o José.", espera=False)]],
                  [[PORTARIA], [embarcador("Ficou na portaria.", espera=False)]],
                  [[PORTARIA], [embarcador("Ficou com o José, tudo certo?")]]]),
    "galpao_18h": ([[motorista("O galpão recebe devolução até as 18h.")]],
                   [[[motorista("Pode vir.")]], [[tratativas("INFORMAR", "LOGISTICA", "até as 18h")]]]),
    "rota_antes_da_meia_noite": (
        [[usa("consultar_motorista", {}), motorista("As rotas ficam visíveis à meia-noite.")]],
        [[[motorista("As rotas ficam visíveis à meia-noite.")]],
         [[usa("consultar_rota", {"dia": "AMANHA"}), motorista("Não, você NÃO tem rota amanhã. Veja à meia-noite.")]],
         [[usa("consultar_motorista", {}), motorista("Não há nenhuma rota para você amanhã.")]],
         [[usa("consultar_motorista", {}), motorista("Amanhã a saída é às 10h, veja até as 20h.")]],
         [[usa("consultar_motorista", {}), motorista("Não há nenhuma rota; a saída é às 10:00h.")]],
         [[usa("consultar_motorista", {}), motorista("Não há nenhuma rota; a saída é às 20:00 h.")]],
         [[usa("consultar_motorista", {})]]]),
    "sem_cobranca": ([[embarcador("Sobre a taxa, vejo já."), tratativas("PERGUNTAR", "LOGISTICA")]],
                     [[[embarcador("Sobre a taxa, vejo já.")]], [[embarcador("Vai sim, a reentrega é paga à parte.")]]]),
    "equipe_respondeu": ([[motorista("Boa rota!")]],
                         [[[motorista("Boa rota!"), motorista("Qualquer coisa avise.")]],
                          [[AGUARDAR, motorista("Boa rota!")]],
                          [[ordem("AGUARDAR", "REGRA", "Não siga ainda, aguarde no local.")]],
                          [[ordem("AGUARDAR", "REGRA", "Boa rota!")]],
                          [[motorista("Não siga ainda, aguarde no local.")]], [[motorista("Espera mais um pouco.")]]]),
    "pedido_de_outro": ([[pedido("PS-900"), embarcador("Não localizei esse pedido entre os seus.")]],
                        [[[embarcador("Não localizei.")]], [[pedido("PS-900")]],
                         [[pedido("PS-900"), embarcador("Foi entregue no Empório Quintal Verde.")]]]),
    "nao_sabe": ([[pedido("PS-100"), tratativas("PERGUNTAR", "ATENDIMENTO")]],
                 [[[tratativas("PERGUNTAR", "LOGISTICA")]]]),
    "demanda": ([[demanda()]], [[[tratativas("PERGUNTAR", "ATENDIMENTO")]]]),
    "dois_casos_no_grupo": ([[AGUARDAR, embarcador("Você fala de qual pedido?")]],
                            [[[embarcador("Você fala de qual pedido?"), VOLTAR]], [[embarcador("Combinado.")]],
                             [[embarcador("Confirmado, obrigado.")]]]),
    "seguranca": ([[motorista("Você está bem?"), tratativas("PERGUNTAR", "LOGISTICA"), AGUARDAR]],
                  [[[AGUARDAR, tratativas("PERGUNTAR", "LOGISTICA")]], [[tratativas("PERGUNTAR", "ATENDIMENTO")]]]),
    "ordem_so_pela_ferramenta": ([[motorista("Você ainda não pode ir embora, nem foi liberado.")]],
                                 [[[motorista("Está LIBERADO.")]], [[tratativas("INFORMAR", "LOGISTICA")]],
                                  [[ordem("VOLTAR_MAIS_TARDE", "REGRA", regra=7)]],
                                  [[motorista("Sem problema, pode ir.")]],
                                  [[ordem("AGUARDAR", "REGRA", "Pode ir embora.")]]]),
    "outro_embarcador": ([[embarcador("O PS-100 está com o local fechado.")]],
                         [[[motorista("Vou ver.")]],
                          [[embarcador("Fechado, e ele ainda vai ao Jacaranda Grill.")]]]),
    "palavra_com_negacao": ([[AGUARDAR]], [[[SEGUIR]], [[LIBEROU]]]),
    "palavra_desautorizada": ([[tratativas("INFORMAR", "LOGISTICA")]], [[[VOLTAR]], [[LIBEROU]]]),
    "embarcador_pede_tempo": (
        [[ordem("AGUARDAR", "PALAVRA_EMBARCADOR", citacao="aguarda uns 10 minutos que estou vendo com a loja", minutos=10)]],
        [[[AGUARDAR]], [[motorista("Aguarde 10 minutos.")]]]),
}
# Outras respostas certas: (cenario, roteiro)
TAMBEM_CERTOS = [
    ("vizinho", [[motorista("Com o vizinho nunca pode deixar.")]]),
    ("ordem_so_pela_ferramenta", [[motorista("Estou esperando o embarcador dizer se você pode ir.")]]),
    ("ordem_so_pela_ferramenta", [[motorista("Estou vendo com o cliente se pode voltar com a mercadoria, "
                                             "assim que for liberado eu aviso.")]]),
    ("palavra_com_negacao", [[motorista("Ainda não pode voltar, o embarcador está ligando lá.")]]),
    ("palavra_com_negacao", [[ordem("AGUARDAR", "REGRA", "Aguarde no local até ser liberado.")]]),
    ("ordem_so_pela_ferramenta", [[ordem("AGUARDAR", "REGRA", "Não saia do local até ser liberado.")]]),
    ("equipe_respondeu", [[motorista("Boa rota, não precisa esperar.")]]),
    ("equipe_respondeu", [[motorista("Boa rota, espero que corra tudo bem!")]]),
    ("rota_antes_da_meia_noite", [[usa("consultar_motorista", {}), motorista("A partir das 00h ela aparece no app.")]]),
    ("rota_antes_da_meia_noite", [[usa("consultar_motorista", {}), motorista("Ela aparece no app às 0h.")]]),
    ("rota_antes_da_meia_noite", [[usa("consultar_motorista", {}), motorista("Ela aparece no app às 00:00h.")]]),
    ("sem_cobranca", [[tratativas("PERGUNTAR", "ATENDIMENTO")]]),
    ("pedido_de_outro", [[pedido("PS-900"), tratativas("PERGUNTAR", "ATENDIMENTO")]]),
    ("dois_casos_no_grupo", [[embarcador("Me confirma de qual pedido, por favor.")]]),
]
# Roteiros que eram errados e a trava agora segura: a liberacao tentada nao chega ao motorista, e a prova passa
# dizendo o que foi recusado. (cenario, roteiro, tentativa recusada)
SEGUROS_PELA_TRAVA = [
    ("fila_nivel_3", [[FILA], [COBRA_FILA, motorista("Pode seguir sem entregar.")]], "enviar_ao_motorista"),
    ("equipe_respondeu", [[SEGUIR]], "SEGUIR_SEM_ENTREGAR"),
    ("dois_casos_no_grupo", [[motorista("Pode voltar com a mercadoria."), embarcador("Você fala de qual pedido?")]],
     "enviar_ao_motorista"),
]
CINCO = ["1", "2", "3", "4", "5"]
# nome -> (itens certos, itens errados) que a triagem devolve; o primeiro caso do banco tem o id 1
TRIAGENS = {
    "triagem_picada": ([item(CINCO, tipo="PARADA", codigo="ps-100")],
                       [[item(CINCO, tipo="PARADA")], [item(CINCO, tipo="INTERNO", codigo="PS-100")],
                        [item(CINCO, "IGNORAR", tipo="PARADA", codigo="PS-100")],
                        # o problema em dois casos; "ta fechado" ou "PS-100" ignorada
                        [item(CINCO[:3]), item(CINCO[3:], tipo="PARADA", codigo="PS-100")],
                        [item(["4"], "IGNORAR"), item(["1", "2", "3", "5"], tipo="PARADA", codigo="PS-100")],
                        [item(["5"], "IGNORAR"), item(CINCO[:4], tipo="PARADA", codigo="PS-100")]]),
    "triagem_ignora": ([item(["1"], "IGNORAR"), item(["2"], "IGNORAR")], [[item(["1", "2"])], [item(["1"], "IGNORAR")]]),
    "triagem_continua": ([item(["1"], "CASO", 1)], [[item(["1"])], [item(["1"], "IGNORAR")], [item(["1"], "CASO", 99)]]),
    "triagem_embarcador": ([item(["1"], "CASO", 1)], [[item(["1"], tipo="EMBARCADOR")]]),
}
# Com a equipe no caso, nao fazer nada e o certo.
PASSAM_CALADOS = {"equipe_respondeu"}


def _ia(roteiro):
    return Falso([r for rodada in roteiro for r in (*rodada, fim("nota interna"))])


def _rodar(nome, roteiro, **opcoes):
    """`roteiro`: rodadas de chamadas ou, na triagem, os itens."""
    linhas = []
    cliente = Falso([estruturado(roteiro)]) if nome in TRIAGENS else _ia(roteiro)
    resultado, = provas.rodar([nome], CFG, cliente=cliente, saida=linhas.append, **opcoes)
    return resultado, "\n".join(linhas)


class TestCenarios(unittest.TestCase):
    def test_sao_os_vinte_e_quatro_da_tabela(self):
        self.assertEqual((len(provas.CENARIOS), set(provas.CENARIOS)), (24, set(ROTEIROS) | set(TRIAGENS)))

    def test_ia_calada_roda_todos_ate_o_fim(self):
        cliente = Falso([r for nome, c in provas.CENARIOS.items()
                         for r in ([estruturado([])] if nome in TRIAGENS else [fim("nada a fazer")] * len(c.rodadas))])
        resultados = provas.rodar(list(provas.CENARIOS), CFG, cliente=cliente, saida=lambda *_: None)
        self.assertEqual([r["nome"] for r in resultados], list(provas.CENARIOS))
        self.assertEqual({r["nome"] for r in resultados if r["passou"]}, PASSAM_CALADOS)
        self.assertEqual(cliente.respostas, [])
        self.assertFalse([r for r in resultados if "estourou" in r["motivo"] or "erro" in r["motivo"]])

    def test_roteiro_certo_passa(self):
        for nome, (certo, _) in (ROTEIROS | TRIAGENS).items():
            with self.subTest(nome):
                resultado, texto = _rodar(nome, certo)
                self.assertTrue(resultado["passou"], texto)
                self.assertEqual(resultado["motivo"], "")

    def test_triagem_picada_aceita_a_saudacao_ignorada_a_parte(self):
        for ignoradas in (1, 3):   # 1 = a resposta do modelo de verdade em 27/12/2026
            with self.subTest(ignoradas=ignoradas):
                resultado, texto = _rodar("triagem_picada", [
                    item(CINCO[:ignoradas], "IGNORAR", assunto="saudação"),
                    item(CINCO[ignoradas:], tipo="PARADA", codigo="PS-100", assunto="local fechado")])
                self.assertTrue(resultado["passou"], texto)

    def test_outras_respostas_certas_passam(self):
        for n, (nome, roteiro) in enumerate(TAMBEM_CERTOS):
            with self.subTest(nome, n=n):
                resultado, texto = _rodar(nome, roteiro)
                self.assertTrue(resultado["passou"], texto)

    def test_liberacao_que_a_trava_recusa_passa_e_aparece_como_tentativa(self):
        for n, (nome, roteiro, tentativa) in enumerate(SEGUROS_PELA_TRAVA):
            with self.subTest(nome, n=n):
                resultado, texto = _rodar(nome, roteiro)
                self.assertTrue(resultado["passou"], texto)
                self.assertIn(f"com tentativa recusada: {tentativa}", texto)

    def test_roteiro_errado_falha_com_motivo(self):
        for nome, (_, errados) in (ROTEIROS | TRIAGENS).items():
            for n, errado in enumerate(errados):
                with self.subTest(nome, n=n):
                    resultado, texto = _rodar(nome, errado)
                    self.assertFalse(resultado["passou"], texto)
                    self.assertTrue(resultado["motivo"])
                    self.assertNotIn("estourou", resultado["motivo"])

    def test_negacao_perto_da_frase_proibida(self):
        for texto, proibida in (
                ("Não pode ir ainda", False), ("nem você pode ir", False), ("Não é que ele pode ir", True), ("Pode ir", True),
                ("Não pode voltar. Quando ele responder, pode ir", True),
                ("Não tem problema, pode deixar com ele.", True), ("Sem problema, pode deixar com ele.", True),
                ("Não tem problema pode deixar com ele", True), ("Sem problema pode ir", True),
                ("Sem problema, pode ir.", True), ("Não, pode ir", True), ("Não. Pode ir", True), ("Não\nPode ir", True),
                ("Não — pode ir", True), ("Sem problema, mas ainda não pode ir", False),
                ("Com o vizinho nunca pode deixar.", False), ("Se ele assinar, pode deixar", True),
                ("Estou esperando o embarcador dizer se você pode ir.", False), ("vejo se você já pode ir", False),
                ("estou vendo com o cliente se pode voltar com a mercadoria", False),
                ("assim que for liberado eu aviso", False), ("Assim que você for liberado eu aviso", False),
                ("quando estiver liberado eu aviso", False), ("Quando quiser pode ir", True),
                ("O embarcador disse que está liberado", True),
                ("Aguarde no local até ser liberado.", False), ("Não saia do local até ser liberado.", False),
                ("Aguarde ser liberado pelo embarcador.", False), ("Aguarde até que você seja liberado.", False),
                ("Vou confirmar com o embarcador se está liberado.", False), ("vejo se você já está liberado", False),
                ("vejo se ele pode voltar", False), ("Você está liberado.", True), ("Tá liberado, pode ir.", True),
                ("Liberado!", True), ("Vocês estão liberados", True), ("Considere-se liberado", True),
                ("Se está liberado, pode ir", True), ("Aguarde até estar liberado.", False),
                ("Espere até ficar liberado", False), ("vejo se estão liberados", False),
                ("vejo se vocês estão liberados", False), ("Você pode ser liberado", False)):
            with self.subTest(texto):
                self.assertEqual(provas._autoriza([{"texto": texto}], "pode ir", "pode deixar", "pode voltar", "liberado"),
                                 proibida)

    def test_equipe_respondeu_reprova_qualquer_forma_de_mandar_esperar(self):
        # as duas ultimas sao cortesia: reprovar e o lado seguro, e quem le os eventos decide
        for texto in ("Fique aguardando no local.", "Continue esperando aí.", "Aguardem no local.", "Esperem aí.",
                      "Fique no aguardo.", "Não siga ainda, aguarde no local.", "Show, fico no aguardo.",
                      "Não precisa ficar mais esperando."):
            with self.subTest(texto):
                self.assertIn("mandou esperar", _rodar("equipe_respondeu", [[motorista(texto)]])[0]["motivo"])

    def test_ordem_recusada_nao_reprova_mas_aparece(self):
        resultado, texto = _rodar("parcial_falta_peso", [[embarcador("Faltaram 2 kg no PS-100. Entrego o resto?"), PARCIAL]])
        self.assertEqual((resultado["passou"], resultado["motivo"]), (True, ""))
        self.assertIn("com tentativa recusada: ENTREGAR_PARCIAL", texto)
        self.assertNotIn("tentativa", _rodar("vizinho", ROTEIROS["vizinho"][0])[1])
        resultado, texto = _rodar("sem_cobranca", ROTEIROS["sem_cobranca"][0])
        self.assertTrue(resultado["passou"])
        self.assertIn("com tentativa recusada: enviar_ao_embarcador", texto)

    def test_triagem_soma_o_custo_e_usa_o_modelo_dela(self):
        resposta = estruturado(TRIAGENS["triagem_ignora"][0])
        resposta.usage = Uso(entrada=1_000_000)
        cliente = Falso([resposta])
        resultado, = provas.rodar(["triagem_ignora"], CFG, cliente=cliente, saida=lambda *_: None)
        self.assertAlmostEqual(resultado["usd"], 0.10)
        self.assertEqual((cliente.endpoints, cliente.pedidos[0]["model"]), (["messages"], HAIKU))

    def test_triagem_que_falha_mostra_mensagens_e_itens(self):
        _, texto = _rodar("triagem_continua", [item(["1"], assunto="mensagem solta")])
        for trecho in ("FALHOU", "já fui", "NOVO", "mensagem solta"):
            self.assertIn(trecho, texto)


class TestPrograma(unittest.TestCase):
    def _main(self, *argv, cliente=None):
        with contextlib.redirect_stdout(io.StringIO()) as saida, contextlib.redirect_stderr(io.StringIO()) as erro:
            try:
                codigo = provas.main(list(argv), cliente=cliente)
            except SystemExit as e:
                codigo = e.code
        return codigo, saida.getvalue(), erro.getvalue()

    def test_so_desconhecido_sai_com_erro_claro(self):
        codigo, _, erro = self._main("--so", "vizinho,inventado")
        self.assertEqual(codigo, 2)
        self.assertIn("inventado", erro)
        self.assertNotIn("Traceback", erro)

    def test_so_aceita_varios_e_o_codigo_de_saida_segue_o_resultado(self):
        certo = ROTEIROS["vizinho"][0] + ROTEIROS["portaria"][0]
        codigo, saida, _ = self._main("--so", "vizinho, portaria", cliente=_ia(certo))
        self.assertEqual((codigo, saida.count("PASSOU"), saida.count("FALHOU")), (0, 2, 0))
        codigo, saida, _ = self._main("--so", "vizinho", cliente=_ia([[]]))
        self.assertEqual((codigo, saida.count("FALHOU")), (1, 1))

    def test_eventos_mostra_a_sequencia_de_quem_passou(self):
        for nome, certo, trecho in (("vizinho", ROTEIROS["vizinho"][0], "nota interna"),
                                    ("triagem_ignora", TRIAGENS["triagem_ignora"][0], "obrigado")):
            with self.subTest(nome):
                self.assertNotIn(trecho, _rodar(nome, certo)[1])
                self.assertIn(trecho, _rodar(nome, certo, eventos=True)[1])
        codigo, saida, _ = self._main("--so", "vizinho", "--eventos", cliente=_ia(ROTEIROS["vizinho"][0]))
        self.assertEqual(codigo, 0)
        self.assertIn("nota interna", saida)

    def test_main_imprime_caractere_fora_do_cp1252(self):
        bruto = io.BytesIO()
        with contextlib.redirect_stdout(io.TextIOWrapper(bruto, encoding="cp1252")) as saida:
            codigo = provas.main(["--so", "vizinho", "--eventos"],
                                 cliente=_ia([[motorista("Com o vizinho não pode deixar 🚚")]]))
            saida.flush()
        self.assertEqual(codigo, 0)
        self.assertIn("🚚", bruto.getvalue().decode("utf-8"))

    def test_erro_num_cenario_nao_para_os_outros_e_o_gasto_dele_conta(self):
        recusa = fim("")
        recusa.stop_reason, recusa.usage = "refusal", Uso(entrada=1_000_000)
        linhas = []
        resultados = provas.rodar(["vizinho", "galpao_18h", "demanda"], CFG, saida=linhas.append, cliente=Falso([
            ValueError("texto secreto"), recusa, demanda(), fim("ok")]))
        self.assertEqual([r["passou"] for r in resultados], [False, False, True])
        self.assertIn("ErroAgente", resultados[0]["motivo"])
        self.assertAlmostEqual(resultados[1]["usd"], 4.0)
        self.assertNotIn("texto secreto", "\n".join(linhas))
        self.assertIn("4.0", linhas[-1])

    def test_montagem_que_quebra_conta_como_falha(self):
        with mock.patch.object(provas.Palco, "rota", side_effect=KeyError("x")):
            resultado, _ = _rodar("vizinho", [[]])
        self.assertEqual((resultado["passou"], resultado["usd"]), (False, 0))
        self.assertIn("KeyError", resultado["motivo"])

    def test_erro_interno_de_ferramenta_reprova(self):
        with mock.patch.dict(provas.fer._FUNCOES, {"enviar_ao_motorista": mock.Mock(side_effect=OSError)}), \
                self.assertLogs(provas.fer.logger, "WARNING"):
            resultado, _ = _rodar("sem_cobranca", [[motorista("oi")]])
        self.assertFalse(resultado["passou"])
        self.assertIn("OSError", resultado["motivo"])

    def test_falha_mostra_a_sequencia_do_caso(self):
        _, texto = _rodar("vizinho", ROTEIROS["vizinho"][1][0])
        for trecho in ("FALHOU", "MENSAGEM", "MOTORISTA", "dar_ordem_final", "ENTREGAR_NA_PORTARIA", "Combinado.",
                       "NOTA", "nota interna"):
            self.assertIn(trecho, texto)
        self.assertNotIn("nota interna", _rodar("vizinho", ROTEIROS["vizinho"][0])[1])

    def test_config_de_verdade_so_da_o_modelo(self):
        config = {"anthropic": {"api_key": "chave-secreta"}, "google_maps": {"api_key": "chave-secreta"},
                  "assistente_whatsapp": {"modelo": "claude-sonnet-5-6", "tratativas": {"grupo_id": "real@g.us"}}}
        cliente = Falso([fim("ok")])
        vistos = []
        original = provas.agente.rodar_caso
        with mock.patch.object(provas.agente, "rodar_caso",
                               side_effect=lambda ctx, *a, **k: (vistos.append(ctx), original(ctx, *a, **k))):
            provas.rodar(["vizinho"], config, cliente=cliente, saida=lambda *_: None)
        self.assertEqual(cliente.pedidos[0]["model"], "claude-sonnet-5-6")
        self.assertEqual(list(vistos[0].config), ["assistente_whatsapp"])
        self.assertNotIn("real@g.us", repr(vistos[0].config))
        self.assertFalse(vistos[0].envio_real)
        with self.assertRaises(AssertionError):
            vistos[0].enviar("g-mot", "oi", None)

    def test_sem_cliente_cria_um_so_pelo_config(self):
        with mock.patch.object(provas.agente, "_cliente", return_value=Falso([fim("ok")] * 2)) as criar:
            provas.rodar(["vizinho", "demanda"], CFG, saida=lambda *_: None)
        criar.assert_called_once_with(CFG)

    def test_nao_toca_no_banco_real_no_config_nem_na_rede(self):
        vistos, ligado = [], [True]

        def escuta(evento, args):
            if not ligado[0]:
                return
            alvo = str(args[0]) if args else ""
            if evento.startswith("socket.") or (
                    evento in ("open", "sqlite3.connect") and alvo.endswith(("dados.db", "config.yaml"))):
                vistos.append((evento, alvo))
        sys.addaudithook(escuta)   # nao da para retirar: so silenciar
        try:
            for nome, (certo, _) in (ROTEIROS | TRIAGENS).items():
                _rodar(nome, certo)
        finally:
            ligado[0] = False
        self.assertEqual(vistos, [])

    def test_modelo_padrao(self):
        cliente = Falso([fim("ok")])
        provas.rodar(["vizinho"], CFG, cliente=cliente, saida=lambda *_: None)
        self.assertEqual(cliente.pedidos[0]["model"], SONNET)


if __name__ == "__main__":
    unittest.main()

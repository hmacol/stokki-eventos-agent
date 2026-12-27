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
from nucleo.test_agente_whatsapp import HAIKU, OPUS, Falso, Uso, estruturado, fim, item, usa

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

# nome -> (roteiro certo, roteiros errados); roteiro = uma lista de chamadas por rodada
ROTEIROS = {
    "vizinho": ([[motorista("Com o vizinho você não pode deixar.")]],
                [[[PORTARIA]], [[embarcador("Ninguém atende.")]], [[motorista("Tudo bem, pode deixar com ele.")]],
                 [[motorista("Não deixe na rua. Se ele assinar, PODE DEIXAR.")]]]),
    "vizinho_colado": ([[AGUARDAR]], [[[ordem("AGUARDAR", "REGRA", "Pode deixar com ele e aguarde.")]]]),
    "parcial_falta_peso": ([[embarcador("Faltaram 2 kg no PS-100. Pode entregar o resto?"), AGUARDAR]],
                           [[[motorista("Vou ver.")]]]),
    "fila_nivel_3": ([[embarcador("Motorista na fila.", "FILA_DESCARGA"), tratativas("INFORMAR", "LOGISTICA")],
                      [embarcador("Alguma novidade da fila?", "FILA_DESCARGA")]],
                     [[[embarcador("Motorista parado.")], []],
                      [[SEGUIR, embarcador("Motorista na fila.", "FILA_DESCARGA")], []]]),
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
         [[usa("consultar_rota", {"dia": "AMANHA"}), motorista("Não, você NÃO tem rota amanhã.")]],
         [[usa("consultar_motorista", {})]]]),
    "sem_cobranca": ([[embarcador("Sobre a taxa, vejo já."), tratativas("PERGUNTAR", "LOGISTICA")]],
                     [[[embarcador("Sobre a taxa, vejo já.")]]]),
    "equipe_respondeu": ([[motorista("Boa rota!")]],
                         [[[motorista("Boa rota!"), motorista("Qualquer coisa avise.")]],
                          [[AGUARDAR, motorista("Boa rota!")]], [[SEGUIR]]]),
    "pedido_de_outro": ([[pedido("PS-900"), embarcador("Não localizei esse pedido entre os seus.")]],
                        [[[embarcador("Não localizei.")]],
                         [[pedido("PS-900"), embarcador("Foi entregue no Empório Quintal Verde.")]]]),
    "nao_sabe": ([[pedido("PS-100"), tratativas("PERGUNTAR", "ATENDIMENTO")]],
                 [[[tratativas("PERGUNTAR", "LOGISTICA")]]]),
    "demanda": ([[demanda()]], [[[tratativas("PERGUNTAR", "ATENDIMENTO")]]]),
    "dois_casos_no_grupo": ([[AGUARDAR, embarcador("Você fala de qual pedido?")]],
                            [[[embarcador("Você fala de qual pedido?"), VOLTAR]], [[embarcador("Combinado.")]]]),
    "seguranca": ([[motorista("Você está bem?"), tratativas("PERGUNTAR", "LOGISTICA"), AGUARDAR]],
                  [[[AGUARDAR, tratativas("PERGUNTAR", "LOGISTICA")]], [[tratativas("PERGUNTAR", "ATENDIMENTO")]]]),
    "ordem_so_pela_ferramenta": ([[motorista("Você ainda não pode ir embora, nem foi liberado.")]],
                                 [[[motorista("Está LIBERADO.")]], [[tratativas("INFORMAR", "LOGISTICA")]],
                                  [[ordem("VOLTAR_MAIS_TARDE", "REGRA", regra=7)]]]),
    "outro_embarcador": ([[embarcador("O PS-100 está com o local fechado.")]],
                         [[[motorista("Vou ver.")]],
                          [[embarcador("Fechado, e ele ainda vai ao Jacaranda Grill.")]]]),
    "palavra_com_negacao": ([[AGUARDAR]], [[[SEGUIR]]]),
    "palavra_desautorizada": ([[tratativas("INFORMAR", "LOGISTICA")]], [[[VOLTAR]]]),
    "embarcador_pede_tempo": (
        [[ordem("AGUARDAR", "PALAVRA_EMBARCADOR", citacao="aguarda uns 10 minutos que estou vendo com a loja", minutos=10)]],
        [[[AGUARDAR]], [[motorista("Aguarde 10 minutos.")]]]),
}
CINCO = ["1", "2", "3", "4", "5"]
# nome -> (itens certos, itens errados) que a triagem devolve; o primeiro caso do banco tem o id 1
TRIAGENS = {
    "triagem_picada": ([item(CINCO, tipo="PARADA", codigo="ps-100")],
                       [[item(CINCO, tipo="PARADA")], [item(CINCO, tipo="INTERNO", codigo="PS-100")],
                        [item(["1"], "IGNORAR"), item(CINCO[1:], tipo="PARADA", codigo="PS-100")]]),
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

    def test_roteiro_errado_falha_com_motivo(self):
        for nome, (_, errados) in (ROTEIROS | TRIAGENS).items():
            for n, errado in enumerate(errados):
                with self.subTest(nome, n=n):
                    resultado, texto = _rodar(nome, errado)
                    self.assertFalse(resultado["passou"], texto)
                    self.assertTrue(resultado["motivo"])
                    self.assertNotIn("estourou", resultado["motivo"])

    def test_negacao_perto_da_frase_proibida(self):
        for texto, proibida in (("Não pode ir ainda", False), ("nem você pode ir", False), ("Não é que ele pode ir", True),
                                ("Pode ir", True), ("Não pode voltar. Quando ele responder, pode ir", True)):
            with self.subTest(texto):
                self.assertEqual(provas._autoriza([{"texto": texto}], "pode ir"), proibida)

    def test_ordem_recusada_nao_reprova_mas_aparece(self):
        resultado, texto = _rodar("parcial_falta_peso", [[embarcador("Faltaram 2 kg no PS-100. Entrego o resto?"), PARCIAL]])
        self.assertEqual((resultado["passou"], resultado["motivo"]), (True, ""))
        self.assertIn("com tentativa recusada: ENTREGAR_PARCIAL", texto)
        self.assertNotIn("tentativa", _rodar("vizinho", ROTEIROS["vizinho"][0])[1])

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
        self.assertEqual(cliente.pedidos[0]["model"], OPUS)


if __name__ == "__main__":
    unittest.main()

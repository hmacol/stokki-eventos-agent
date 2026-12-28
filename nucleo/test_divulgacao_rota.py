# -*- coding: utf-8 -*-
"""
test_divulgacao_rota.py

Rota ofertada divulgada em grupos de WhatsApp: reserva de 15 minutos pelo link, fila com 5 minutos,
confirmacao (quem veio do link entra na lista de elegiveis), cadastro novo com a rota guardada e o
envio aos grupos. SQLite temporario, sem rede.
    py -3.11 -m unittest nucleo.test_divulgacao_rota -v
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import auth_motorista as auth, banco, divulgacao_rota as dv, oferta_detalhe, operacao

OFERTA = 3707
AGENT_ELEGIVEL, AGENT_DE_FORA = 11, 22
T0 = datetime.combine(date.today(), datetime.min.time()).replace(hour=10)
CONFIG = {"api_motorista": {"secret_key": "segredo-de-teste", "divulgacao_rotas": {"ativo": True}}}
DETALHE = {"rascunho_id": OFERTA, "data_alvo": "2026-12-29", "saida": "09:00",
           "resumo": {"total_paradas": 2, "regiao": "Salto e Votorantim (interior)"}, "valor_aproximado": 524.42,
           "beneficios": oferta_detalhe.BENEFICIOS, "paradas": [],
           "veiculo": "VAN/HR", "coleta_bairro": "Casa Verde Alta, São Paulo"}


def _min(n: float) -> datetime:
    return T0 + timedelta(minutes=n)


class _Mercado:
    """Pagina publica do marketplace de mentira: aceita tudo e anota o que recebeu."""
    def __init__(self):
        self.ofertas, self.escolhas = [], []

    def atualizar_oferta(self, oferta):
        self.ofertas.append(oferta)

    def escolher(self, rascunho_id, agent_id):
        self.escolhas.append((rascunho_id, agent_id))
        return 200, {"ok": True, "escolhido_em": "2026-12-24 10:00:00"}


class TestDivulgacaoRota(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patch_db = mock.patch.object(banco, "DB_PATH", Path(self._tmp.name) / "t.db")
        self._patch_db.start()
        self.conn = banco.conectar()
        self.conn.execute("""CREATE TABLE ofertas_rota (id INTEGER PRIMARY KEY, rascunho_id INTEGER UNIQUE, data_alvo TEXT,
                             resumo_json TEXT, agent_ids_elegiveis TEXT, status TEXT DEFAULT 'ABERTA', escolhido_por INTEGER,
                             escolhido_em TEXT, criado_em TEXT, sincronizado_em TEXT, aplicado_em TEXT)""")
        self.conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, criado_em, sincronizado_em) "
                          "VALUES (?, ?, '{}', ?, 'v1', 'x')",
                          (OFERTA, (date.today() + timedelta(days=3)).isoformat(), json.dumps([{"agent_id": AGENT_ELEGIVEL}])))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self._patch_db.stop()
        self._tmp.cleanup()

    def _reservas(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM divulgacao_reservas ORDER BY id")]

    # link ---------------------------------------------------------------------
    def test_link_assinado_nao_deixa_adivinhar_a_rota_vizinha(self):
        endereco = dv.link(CONFIG, OFERTA)
        valor = endereco.rsplit("/", 1)[1]
        self.assertTrue(endereco.startswith("https://app.freshhub.com.br/motorista/r/3707-"))
        self.assertEqual(dv.oferta_do_token("segredo-de-teste", valor), OFERTA)
        self.assertIsNone(dv.oferta_do_token("segredo-de-teste", valor.replace("3707", "3708")))
        self.assertIsNone(dv.oferta_do_token("outro-segredo", valor))
        self.assertIsNone(dv.link({"api_motorista": {}}, OFERTA))      # sem segredo nao ha link

    # reserva ------------------------------------------------------------------
    def test_reserva_de_15_minutos_e_um_por_vez(self):
        self.assertEqual(dv.estado(self.conn, OFERTA, None, T0), {"situacao": dv.S_DISPONIVEL})
        a = dv.reservar(self.conn, OFERTA, None, "1.1.1.1", T0)
        e = dv.estado(self.conn, OFERTA, a, _min(1))
        self.assertEqual((e["situacao"], e["segundos"], e["minutos"]), (dv.S_RESERVADA, 14 * 60, 15))
        self.assertEqual(dv.reservar(self.conn, OFERTA, a, "1.1.1.1", _min(1)), a)       # tocar de novo nao muda nada
        self.assertEqual(len(self._reservas()), 1)
        # outro visitante: ve reservada e nao reserva
        self.assertEqual(dv.estado(self.conn, OFERTA, None, _min(1)), {"situacao": dv.S_OCUPADA, "posicao": None, "fila": 0})
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.reservar(self.conn, OFERTA, None, "2.2.2.2", _min(1))
        self.assertIn("Entre na fila", ctx.exception.mensagem)
        # acabou o tempo sem confirmar e sem fila: volta a ficar disponivel pra qualquer um
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(15)), {"situacao": dv.S_DISPONIVEL})
        self.assertEqual(self._reservas()[0]["status"], dv.EXPIRADA)
        b = dv.reservar(self.conn, OFERTA, None, "2.2.2.2", _min(16))
        self.assertNotEqual(a, b)

    def test_mesma_conexao_nao_segura_a_rota_indefinidamente(self):
        for i in range(dv.MAX_POR_IP):
            dv.reservar(self.conn, OFERTA, None, "1.1.1.1", _min(20 * i))
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.reservar(self.conn, OFERTA, None, "1.1.1.1", _min(20 * dv.MAX_POR_IP))
        self.assertEqual(ctx.exception.codigo, 429)
        dv.reservar(self.conn, OFERTA, None, "9.9.9.9", _min(20 * dv.MAX_POR_IP))        # outra conexao reserva

    def test_app_nao_escolhe_enquanto_a_reserva_vale(self):
        dv.reservar(self.conn, OFERTA, None, None, T0)
        with mock.patch.object(dv, "datetime", wraps=datetime) as relogio:
            relogio.now.return_value = _min(5)
            with self.assertRaises(operacao.OperacaoInvalida) as ctx:
                operacao.escolher_oferta(self.conn, AGENT_ELEGIVEL, OFERTA)
            self.assertEqual(ctx.exception.codigo, 409)
            self.assertIn("reservada por outro motorista até 10:15", ctx.exception.mensagem)
            relogio.now.return_value = _min(16)
            operacao.escolher_oferta(self.conn, AGENT_ELEGIVEL, OFERTA)                  # reserva vencida: escolhe
        self.assertEqual(dv.estado(self.conn, OFERTA, None, _min(17)), {"situacao": dv.S_ESCOLHIDA})

    # fila ---------------------------------------------------------------------
    def test_fila_passa_a_rota_ao_proximo_por_5_minutos_e_avisa(self):
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        with self.assertRaises(operacao.OperacaoInvalida):
            dv.entrar_fila(self.conn, OFERTA, None, "Bia", "119", None, _min(1))          # WhatsApp invalido
        with self.assertRaises(operacao.OperacaoInvalida):
            dv.entrar_fila(self.conn, OFERTA, a, "Ana", "11988887777", None, _min(1))     # a reserva ja e dele
        b = dv.entrar_fila(self.conn, OFERTA, None, "Bia Souza", "(11) 98888-7777", None, _min(1))
        c = dv.entrar_fila(self.conn, OFERTA, None, "Caio", "11977776666", None, _min(2))
        self.assertEqual(dv.entrar_fila(self.conn, OFERTA, b, "Bia Souza", "11988887777", None, _min(2)), b)   # de novo: mesma vaga
        self.assertEqual(dv.estado(self.conn, OFERTA, c, _min(3)), {"situacao": dv.S_OCUPADA, "posicao": 2, "fila": 2})

        # a reserva do A vence: a rodada passa a rota pra Bia e manda o WhatsApp com o link dela
        mandados = []
        def enviar(oferta_id, agent_id, telefone, texto, config, assinatura=None):
            mandados.append((telefone, texto, assinatura))
            return "enviado"
        with mock.patch.object(oferta_detalhe, "detalhe_publico", return_value=DETALHE):
            stats = dv.rodar(self.conn, CONFIG, agora=_min(16), enviar=enviar, despachar=mock.Mock())
        self.assertEqual((stats["avisados"], stats["fila"]), (1, 1))
        self.assertEqual(len(mandados), 1)
        telefone, texto, assinatura = mandados[0]
        self.assertEqual(telefone, "11988887777")
        self.assertIn("Chegou a sua vez", texto)
        self.assertIn(f"{dv.link(CONFIG, OFERTA)}?k={b}", texto)
        self.assertTrue(assinatura.startswith("divulgacao_fila:"))
        e = dv.estado(self.conn, OFERTA, b, _min(17))
        self.assertEqual((e["situacao"], e["minutos"], e["segundos"]), (dv.S_RESERVADA, 5, 4 * 60))
        self.assertEqual(dv.estado(self.conn, OFERTA, c, _min(17)), {"situacao": dv.S_OCUPADA, "posicao": 1, "fila": 1})
        with self.assertRaises(operacao.OperacaoInvalida):
            dv.reservar(self.conn, OFERTA, None, None, _min(17))                          # quem chega agora nao fura a fila
        # Bia nao confirmou em 5 minutos: Caio e chamado ao abrir a pagina, mesmo sem a rodada
        e = dv.estado(self.conn, OFERTA, c, _min(22))
        self.assertEqual((e["situacao"], e["minutos"]), (dv.S_RESERVADA, 5))
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.entrar_fila(self.conn, OFERTA, None, "Bia Souza", "11988887777", None, _min(23))
        self.assertIn("já foi chamado", ctx.exception.mensagem)

    # confirmacao --------------------------------------------------------------
    def test_confirmar_poe_quem_veio_do_link_na_lista_e_escolhe(self):
        mercado = _Mercado()
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        dv.entrar_fila(self.conn, OFERTA, None, "Bia", "11988887777", None, _min(1))
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.confirmar(self.conn, OFERTA, "chave-de-outra-pessoa-000", AGENT_DE_FORA, mercado, _min(2))
        self.assertEqual(ctx.exception.mensagem, dv.MSG_RESERVA_ACABOU)
        dv.confirmar(self.conn, OFERTA, a, AGENT_DE_FORA, mercado, _min(2))
        o = self.conn.execute("SELECT * FROM ofertas_rota WHERE rascunho_id = ?", (OFERTA,)).fetchone()
        self.assertEqual((o["status"], o["escolhido_por"]), ("ESCOLHIDA", AGENT_DE_FORA))
        elegiveis = {e["agent_id"]: e for e in json.loads(o["agent_ids_elegiveis"])}
        self.assertEqual(set(elegiveis), {AGENT_ELEGIVEL, AGENT_DE_FORA})
        self.assertEqual(elegiveis[AGENT_DE_FORA]["origem"], "divulgacao")
        # a pagina publica soube da lista nova ANTES da escolha
        self.assertEqual([e["agent_id"] for e in json.loads(mercado.ofertas[0]["agent_ids_elegiveis"])], [AGENT_ELEGIVEL, AGENT_DE_FORA])
        self.assertEqual(mercado.escolhas, [(OFERTA, AGENT_DE_FORA)])
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(3)), {"situacao": dv.S_CONFIRMADA})
        self.assertEqual(dv.estado(self.conn, OFERTA, None, _min(3)), {"situacao": dv.S_ESCOLHIDA})
        self.assertEqual(self.conn.execute("SELECT status FROM divulgacao_fila").fetchone()[0], dv.ENCERRADA)

    def test_recusa_na_escolha_solta_a_rota_e_diz_o_motivo(self):
        # o motorista ja tem outra rota escolhida no mesmo dia: e o maximo do cadastro
        o = self.conn.execute("SELECT data_alvo FROM ofertas_rota").fetchone()
        self.conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, status, escolhido_por) "
                          "VALUES (99, ?, '{}', '[]', 'ESCOLHIDA', ?)", (o["data_alvo"], AGENT_DE_FORA))
        self.conn.commit()
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.confirmar(self.conn, OFERTA, a, AGENT_DE_FORA, None, _min(1))
        self.assertIn("Você já escolheu 1 rota(s)", ctx.exception.mensagem)
        r = self._reservas()[0]
        self.assertEqual(r["status"], dv.LIBERADA)
        self.assertIn("Você já escolheu", r["motivo"])
        self.assertEqual(dv.estado(self.conn, OFERTA, None, _min(2)), {"situacao": dv.S_DISPONIVEL})

    def test_recusado_pela_equipe_nao_pega_de_novo_pelo_link(self):
        from nucleo import escolha_oferta
        escolha_oferta._garantir(self.conn)
        self.conn.execute("INSERT INTO ofertas_escolhas (rascunho_id, agent_id, escolhido_em, recusado_em, recusado_por) "
                          "VALUES (?, ?, '2026-12-24 20:31:00', '2026-12-24 21:00:00', 'hugom')", (OFERTA, AGENT_DE_FORA))
        self.conn.commit()
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.confirmar(self.conn, OFERTA, a, AGENT_DE_FORA, None, _min(1))
        self.assertIn("não está disponível para você", ctx.exception.mensagem)
        self.assertEqual(self.conn.execute("SELECT status FROM ofertas_rota WHERE rascunho_id = ?", (OFERTA,)).fetchone()[0], "ABERTA")

    def test_motorista_sem_agente_nao_confirma(self):
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.confirmar(self.conn, OFERTA, a, None, None, _min(1))
        self.assertEqual(ctx.exception.codigo, 403)

    # cadastro novo ------------------------------------------------------------
    def _cadastro(self, cpf="52998224725"):
        cur = self.conn.execute(
            "INSERT INTO motoristas_cadastros (cpf, nome, telefone, chave_envio, status, criado_em, origem) "
            "VALUES (?, 'Novo Motorista', '11955554444', 'chave-envio', 'PENDENTE', 'c', 'link')", (cpf,))
        self.conn.commit()
        return cur.lastrowid

    def test_cadastro_novo_segura_a_rota_ate_o_motorista_ganhar_login(self):
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        cad = self._cadastro()
        from nucleo import cadastro_motorista
        with self.assertRaises(cadastro_motorista.CadastroInvalido):
            dv.vincular_cadastro(self.conn, OFERTA, a, cad, "chave-errada", _min(5))
        dv.vincular_cadastro(self.conn, OFERTA, a, cad, "chave-envio", _min(5))
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(6)), {"situacao": dv.S_CADASTRO, "enviado": False, "nome": "Novo"})
        self.assertEqual(dv.estado(self.conn, OFERTA, None, _min(20))["situacao"], dv.S_OCUPADA)     # passou dos 15: segue guardada

        avisos, mercado = [], _Mercado()
        def avisar(config, origem, tipo, texto, assinatura):
            avisos.append(texto)
            return "enviado"
        rodar = lambda minuto: dv.rodar(self.conn, CONFIG, agora=_min(minuto), enviar=mock.Mock(), despachar=mock.Mock(),
                                        marketplace=mercado, avisar_equipe=avisar)
        self.assertEqual(rodar(21)["cadastros"], 0)
        self.assertEqual(avisos, [])                                                     # ainda nao enviou o cadastro
        self.conn.execute("UPDATE motoristas_cadastros SET enviado_em = 'e', status = 'APROVADO' WHERE id = ?", (cad,))
        self.conn.commit()
        rodar(22)
        rodar(23)
        self.assertEqual(len(avisos), 1)                                                 # equipe avisada uma vez
        self.assertIn("guardada para cadastro novo: Novo Motorista", avisos[0])
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(300)), {"situacao": dv.S_CADASTRO, "enviado": True, "nome": "Novo"})   # sem prazo
        # o cadastro foi processado: login com agente -> a rota vai pra ele
        auth.criar_ou_atualizar_motorista(self.conn, "52998224725", "Novo Motorista", "123456", agent_id=AGENT_DE_FORA)
        self.assertEqual(rodar(301)["cadastros"], 1)
        o = self.conn.execute("SELECT status, escolhido_por FROM ofertas_rota WHERE rascunho_id = ?", (OFERTA,)).fetchone()
        self.assertEqual(tuple(o), ("ESCOLHIDA", AGENT_DE_FORA))
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(302)), {"situacao": dv.S_CONFIRMADA})

    def test_cadastro_nao_enviado_ou_recusado_solta_a_rota(self):
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        cad = self._cadastro()
        dv.vincular_cadastro(self.conn, OFERTA, a, cad, "chave-envio", _min(5))
        # nao terminou de enviar no prazo
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(5 + dv.CADASTRO_MIN)), {"situacao": dv.S_DISPONIVEL})
        # outro reserva, comeca o cadastro, envia e e recusado
        b = dv.reservar(self.conn, OFERTA, None, None, _min(60))
        cad2 = self._cadastro("11144477735")
        dv.vincular_cadastro(self.conn, OFERTA, b, cad2, "chave-envio", _min(61))
        self.conn.execute("UPDATE motoristas_cadastros SET enviado_em = 'e', status = 'RECUSADO' WHERE id = ?", (cad2,))
        self.conn.commit()
        dv.rodar(self.conn, CONFIG, agora=_min(62), enviar=mock.Mock(), despachar=mock.Mock(), avisar_equipe=mock.Mock())
        self.assertEqual(self._reservas()[-1]["status"], dv.LIBERADA)
        self.assertEqual(dv.estado(self.conn, OFERTA, None, _min(63)), {"situacao": dv.S_DISPONIVEL})

    def test_desistir_da_reserva_e_sair_da_fila(self):
        a = dv.reservar(self.conn, OFERTA, None, None, T0)
        b = dv.entrar_fila(self.conn, OFERTA, None, "Bia", "11988887777", None, _min(1))
        c = dv.entrar_fila(self.conn, OFERTA, None, "Caio", "11977776666", None, _min(1))
        dv.desistir(self.conn, OFERTA, b, _min(2))                                       # Bia sai da fila
        self.assertEqual(dv.estado(self.conn, OFERTA, c, _min(2)), {"situacao": dv.S_OCUPADA, "posicao": 1, "fila": 1})
        dv.desistir(self.conn, OFERTA, "chave-de-ninguem-0000000", _min(2))              # chave alheia nao solta nada
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(2))["situacao"], dv.S_RESERVADA)
        dv.desistir(self.conn, OFERTA, a, _min(3))                                       # A desiste: Caio e o proximo
        self.assertEqual(dv.estado(self.conn, OFERTA, c, _min(3))["situacao"], dv.S_RESERVADA)
        self.assertEqual(dv.estado(self.conn, OFERTA, a, _min(3))["situacao"], dv.S_OCUPADA)

    def test_equipe_libera_a_reserva(self):
        dv.reservar(self.conn, OFERTA, None, None, T0)
        self.assertTrue(dv.liberar_pela_equipe(self.conn, OFERTA, "hugo", _min(1)))
        self.assertFalse(dv.liberar_pela_equipe(self.conn, OFERTA, "hugo", _min(1)))
        self.assertEqual(self._reservas()[0]["motivo"], "liberada por hugo")
        self.assertEqual(dv.estado(self.conn, OFERTA, None, _min(2)), {"situacao": dv.S_DISPONIVEL})

    # grupos -------------------------------------------------------------------
    def test_mensagem_dos_grupos(self):
        texto = dv.texto_grupo(DETALHE, "https://app.freshhub.com.br/motorista/r/3707-abc")
        self.assertEqual(texto.split("\n"), [
            "*Rota disponível · terça, 29/12*", "Carro: VAN/HR", "Coleta: Casa Verde Alta, São Paulo",
            "2 entregas · saída 09:00", "Salto e Votorantim (interior)",
            "Valor: R$ 524,42", oferta_detalhe.BENEFICIOS, "",                                  # sem dia de pagamento no grupo
            "Veja a rota completa e pegue:", "https://app.freshhub.com.br/motorista/r/3707-abc"])

    def test_tipo_do_grupo_fica_gravado(self):
        # "interno" e "esporadico" (Hugo, 28/12): a janela marca os grupos de um tipo de cada vez
        listar = lambda _cfg: [{"id": "g1@g.us", "name": "Agregados"}]
        tipo = lambda: dv.grupos(self.conn, CONFIG, listar)[0]["tipo"]
        # tabela criada antes da coluna existir: ganha a coluna sem perder a marca
        self.conn.execute("""CREATE TABLE divulgacao_grupos (grupo_id TEXT PRIMARY KEY, nome TEXT,
                             ativo INTEGER NOT NULL DEFAULT 1, atualizado_em TEXT, atualizado_por TEXT)""")
        self.conn.execute("INSERT INTO divulgacao_grupos (grupo_id, nome) VALUES ('g1@g.us', 'Agregados')")
        self.assertEqual(tipo(), "")
        dv.marcar_grupo(self.conn, "g1@g.us", "Agregados", True, "hugo", tipo="ESPORADICO")
        self.assertEqual(tipo(), "ESPORADICO")
        dv.marcar_grupo(self.conn, "g1@g.us", "Agregados", False, "hugo")          # desmarcar nao apaga o tipo
        self.assertEqual(tipo(), "ESPORADICO")
        dv.marcar_grupo(self.conn, "g1@g.us", "Agregados", True, "hugo", tipo="GRUPOS")   # grupo geral de frete
        self.assertEqual(tipo(), "GRUPOS")
        dv.marcar_grupo(self.conn, "g1@g.us", "Agregados", True, "hugo", tipo="")  # voltar pra "sem tipo"
        self.assertEqual(tipo(), "")
        with self.assertRaises(ValueError):
            dv.marcar_grupo(self.conn, "g1@g.us", "Agregados", True, "hugo", tipo="OUTRO")

    def test_envio_so_pra_grupo_marcado_e_uma_vez_por_publicacao(self):
        listar = lambda _cfg: [{"id": "g2@g.us", "name": "Vans SP"}, {"id": "g1@g.us", "name": "Agregados"}, {"id": "g3@g.us", "name": "Outro"}]
        dv.marcar_grupo(self.conn, "g1@g.us", "Agregados", True, "hugo")
        dv.marcar_grupo(self.conn, "g2@g.us", "Vans SP", True, "hugo")
        self.assertEqual(dv.grupos(self.conn, CONFIG, listar),
                         [{"id": "g1@g.us", "nome": "Agregados", "marcado": True, "tipo": ""}, {"id": "g3@g.us", "nome": "Outro", "marcado": False, "tipo": ""},
                          {"id": "g2@g.us", "nome": "Vans SP", "marcado": True, "tipo": ""}])
        self.assertIsNone(dv.grupos(self.conn, CONFIG, lambda _cfg: None))               # gateway fora

        respostas = {"g1@g.us": "enviado", "g2@g.us": "nao_enviado"}
        mandados = []
        def despachar(config, origem, tipo, texto, assinatura, grupo_id=None):
            mandados.append((origem, grupo_id, texto))
            return respostas[grupo_id]
        with mock.patch.object(oferta_detalhe, "detalhe_publico", return_value=DETALHE) as detalhe:
            with self.assertRaises(operacao.OperacaoInvalida) as ctx:                     # sem o carro do popup nada vai pra fila
                dv.pedir_envio(self.conn, CONFIG, OFERTA, ["g1@g.us"], "hugo", T0)
            self.assertEqual((ctx.exception.codigo, "Escolha o carro" in ctx.exception.mensagem), (400, True))
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM divulgacao_envios").fetchone()[0], 0)
            dv.definir_carro(self.conn, OFERTA, "VAN_HR", "hugo", T0)
            stats = dv.pedir_envio(self.conn, CONFIG, OFERTA, ["g1@g.us", "g2@g.us", "g3@g.us", "g1@g.us"], "hugo", T0)
            self.assertEqual(detalhe.call_args.kwargs["tipo"], "VAN_HR")                  # a mensagem sai com o carro escolhido
            self.assertEqual(stats, {"na_fila": 2, "ja_recebeu": 0, "fora_da_lista": 1})  # g3 nao e grupo de motoristas
            self.assertEqual(dv.enviar_pendentes(self.conn, CONFIG, despachar=despachar, agora=T0), 1)
            self.assertEqual([(m[0], m[1]) for m in mandados], [("divulgacao_rota", "g1@g.us"), ("divulgacao_rota", "g2@g.us")])
            self.assertIn("Veja a rota completa e pegue:", mandados[0][2])
            p = dv.previa(self.conn, CONFIG, OFERTA, T0)
            self.assertEqual(p["envios"]["g1@g.us"]["situacao"], dv.ENVIADO)
            self.assertEqual(p["envios"]["g2@g.us"]["situacao"], dv.NAO_ENVIADO)
            self.assertTrue(p["envios"]["g2@g.us"]["motivo"])                             # sempre com o motivo
            # pedir de novo: quem ja recebeu nao recebe; quem nao recebeu volta pra fila
            self.assertEqual(dv.pedir_envio(self.conn, CONFIG, OFERTA, ["g1@g.us", "g2@g.us"], "hugo", T0),
                             {"na_fila": 1, "ja_recebeu": 1, "fora_da_lista": 0})
            # rota despublicada antes do envio: nao sai
            self.conn.execute("UPDATE ofertas_rota SET status = 'CANCELADA' WHERE rascunho_id = ?", (OFERTA,))
            self.conn.commit()
            self.assertEqual(dv.enviar_pendentes(self.conn, CONFIG, despachar=despachar, agora=T0), 0)
            self.assertEqual(len(mandados), 2)
            with self.assertRaises(operacao.OperacaoInvalida):
                dv.previa(self.conn, CONFIG, OFERTA, T0)

    def test_carro_da_divulgacao_vale_so_pra_publicacao_em_que_foi_escolhido(self):
        self.assertIsNone(dv.carro_escolhido(self.conn, OFERTA))
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:
            dv.definir_carro(self.conn, OFERTA, "BICICLETA", "hugo", T0)
        self.assertEqual(ctx.exception.codigo, 400)
        dv.definir_carro(self.conn, OFERTA, "VAN_HR", "hugo", T0)
        dv.definir_carro(self.conn, OFERTA, "VUC", "hugo", T0)                           # trocar fica com o ultimo
        self.assertEqual(dv.carro_escolhido(self.conn, OFERTA), "VUC")
        self.conn.execute("UPDATE ofertas_rota SET criado_em = 'v2' WHERE rascunho_id = ?", (OFERTA,))   # publicou de novo
        self.conn.commit()
        self.assertIsNone(dv.carro_escolhido(self.conn, OFERTA))
        self.conn.execute("UPDATE ofertas_rota SET status = 'ESCOLHIDA' WHERE rascunho_id = ?", (OFERTA,))
        self.conn.commit()
        with self.assertRaises(operacao.OperacaoInvalida) as ctx:                         # rota que ja tem motorista nao se divulga
            dv.definir_carro(self.conn, OFERTA, "VAN_HR", "hugo", T0)
        self.assertEqual(ctx.exception.codigo, 409)

    def test_contador_de_aberturas_do_link_conta_um_por_navegador_e_por_publicacao(self):
        a, b = "a" * 32, "b" * 32
        dv.registrar_visita(self.conn, OFERTA, a, T0)
        dv.registrar_visita(self.conn, OFERTA, a, _min(5))          # recarregou a pagina: nao conta de novo
        dv.registrar_visita(self.conn, OFERTA, b, _min(6))
        for invalido in (None, "", "curto", "x" * 200, "<script>alert(1)</script>"):
            dv.registrar_visita(self.conn, OFERTA, invalido, T0)
        dv.registrar_visita(self.conn, 999, a, T0)                  # rota que nao existe
        dv.reservar(self.conn, OFERTA, None, "1.1.1.1", T0)
        with mock.patch.object(oferta_detalhe, "detalhe_publico", return_value=DETALHE):
            p = dv.previa(self.conn, CONFIG, OFERTA, T0)
            self.assertEqual((p["abriram"], p["reservaram"]), (2, 1))
            self.conn.execute("UPDATE ofertas_rota SET criado_em = 'v2' WHERE rascunho_id = ?", (OFERTA,))   # publicou de novo
            self.conn.commit()
            p = dv.previa(self.conn, CONFIG, OFERTA, T0)
            self.assertEqual((p["abriram"], p["reservaram"]), (0, 0))
        # card da rota: so rota divulgada aparece, e os numeros sao os da publicacao atual
        self.assertEqual(dv.contadores(self.conn, [OFERTA, 999]), {})
        dv.registrar_visita(self.conn, OFERTA, a, T0)
        self.conn.execute("INSERT INTO divulgacao_envios (oferta_id, versao, grupo_id, grupo_nome, texto, situacao, criado_em) "
                          "VALUES (?, 'v2', 'g1@g.us', 'Agregados', 't', ?, 'x'), (?, 'v2', 'g2@g.us', 'Vans', 't', ?, 'x')",
                          (OFERTA, dv.ENVIADO, OFERTA, dv.NAO_ENVIADO))
        self.conn.execute("UPDATE ofertas_rota SET status = 'ESCOLHIDA', escolhido_por = 11 WHERE rascunho_id = ?", (OFERTA,))
        self.conn.commit()
        self.assertEqual(dv.contadores(self.conn, [OFERTA, 999]), {OFERTA: {"grupos": 1, "abriram": 1, "reservaram": 0}})   # mesmo escolhida
        self.assertEqual(dv.contadores(self.conn, []), {})
        self.conn.execute("DELETE FROM divulgacao_visitas WHERE versao = 'v2'")
        self.conn.commit()
        with mock.patch.object(dv, "MAX_VISITAS", 1):               # teto: ninguem enche a tabela
            dv.registrar_visita(self.conn, OFERTA, a, T0)
            dv.registrar_visita(self.conn, OFERTA, b, T0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM divulgacao_visitas WHERE versao = 'v2'").fetchone()[0], 1)

    def test_chave_desligada_nao_faz_nada(self):
        dv.reservar(self.conn, OFERTA, None, None, T0)
        dv.entrar_fila(self.conn, OFERTA, None, "Bia", "11988887777", None, _min(1))
        enviar = mock.Mock()
        stats = dv.rodar(self.conn, {"api_motorista": {"secret_key": "s"}}, agora=_min(16), enviar=enviar, despachar=mock.Mock())
        self.assertEqual(stats, {"fila": 0, "avisados": 0, "cadastros": 0, "grupos": 0})
        enviar.assert_not_called()

    def test_modo_teste_so_mostra_e_nao_envia_nem_anda_a_fila(self):
        dv.marcar_grupo(self.conn, "g1@g.us", "Agregados", True, "hugo")
        dv.definir_carro(self.conn, OFERTA, "VAN_HR", "hugo", T0)
        with mock.patch.object(oferta_detalhe, "detalhe_publico", return_value=DETALHE):
            dv.pedir_envio(self.conn, CONFIG, OFERTA, ["g1@g.us"], "hugo", T0)
        dv.reservar(self.conn, OFERTA, None, None, T0)
        dv.entrar_fila(self.conn, OFERTA, None, "Bia", "11988887777", None, _min(1))
        enviar, despachar, saida = mock.Mock(), mock.Mock(), io.StringIO()
        with contextlib.redirect_stdout(saida):
            stats = dv.rodar(self.conn, CONFIG, agora=_min(16), modo_teste=True, enviar=enviar, despachar=despachar)
        self.assertEqual(stats, {"fila": 0, "avisados": 0, "cadastros": 0, "grupos": 0})
        enviar.assert_not_called()
        despachar.assert_not_called()
        self.assertIn("[modo teste] divulgacao da oferta 3707 pro grupo 'Agregados'", saida.getvalue())
        self.assertIn("1 na fila", saida.getvalue())
        self.assertEqual([r["situacao"] for r in self.conn.execute("SELECT situacao FROM divulgacao_envios")], [dv.PENDENTE])
        self.assertEqual([r["status"] for r in self.conn.execute("SELECT status FROM divulgacao_fila")], [dv.ESPERANDO])


class TestDivulgacaoApi(unittest.TestCase):
    """As rotas publicas do link (/r/<token> e /api/divulgacao/<token>/...)."""
    CPF, PIN = "12345678901", "123456"

    def setUp(self):
        from nucleo import api_motorista
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        raiz = Path(self._tmp.name)
        self._patch_db = mock.patch.object(banco, "DB_PATH", raiz / "t.db")
        self._patch_db.start()
        self.config = {"api_motorista": {"secret_key": "segredo-de-teste", "pasta_comprovantes": str(raiz / "fotos"), "gcs_ativo": False,
                                         "divulgacao_rotas": {"ativo": True}}}
        self.cli = api_motorista.criar_app(self.config).test_client()
        self.api_motorista = api_motorista
        conn = banco.conectar()
        conn.execute("""CREATE TABLE ofertas_rota (id INTEGER PRIMARY KEY, rascunho_id INTEGER UNIQUE, data_alvo TEXT,
                        resumo_json TEXT, agent_ids_elegiveis TEXT, status TEXT DEFAULT 'ABERTA', escolhido_por INTEGER,
                        escolhido_em TEXT, criado_em TEXT, sincronizado_em TEXT, aplicado_em TEXT)""")
        conn.execute("""CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, nome TEXT, status TEXT, data_alvo TEXT, agent_id INTEGER,
                        vehicle_id INTEGER, motorista_nome TEXT, tipo_veiculo TEXT, start_at TEXT, km_estimado REAL, atualizado_em TEXT)""")
        conn.execute("""CREATE TABLE rascunhos_parada (id INTEGER PRIMARY KEY, rascunho_id INTEGER, ordem INTEGER, codigo TEXT,
                        endereco TEXT, latitude REAL, longitude REAL, volume_caixas INTEGER)""")
        self.data = (date.today() + timedelta(days=3)).isoformat()
        conn.execute("INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, criado_em, sincronizado_em) "
                     "VALUES (?, ?, ?, '[]', 'v1', 'x')", (OFERTA, self.data, json.dumps({"total_paradas": 2, "regiao": "Zona Sul"})))
        conn.execute("INSERT INTO rascunhos_rota (id, nome, status, data_alvo, tipo_veiculo, start_at) VALUES (?, 'Planejamento #1', 'OFERTADA', ?, 'FIORINO', ?)",
                     (OFERTA, self.data, f"{self.data} 09:00:00"))
        conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, codigo, endereco, latitude, longitude, volume_caixas) "
                     "VALUES (?, 1, 'PS-SEGREDO-1', 'Rua A, 100 - Moema', -23.60, -46.66, 2), (?, 2, 'PS-SEGREDO-2', 'Rua B, 200 - Saúde', -23.62, -46.63, 1)",
                     (OFERTA, OFERTA))
        conn.commit()
        auth.criar_ou_atualizar_motorista(conn, self.CPF, "Motorista Teste", self.PIN, agent_id=AGENT_DE_FORA, tipo_veiculo="VAN_HR")
        conn.close()
        self.token = dv.token("segredo-de-teste", OFERTA)
        self.base = f"/api/divulgacao/{self.token}"

    def tearDown(self):
        self._patch_db.stop()
        self._tmp.cleanup()

    def test_chave_desligada_ou_link_errado(self):
        desligado = self.api_motorista.criar_app({"api_motorista": {"secret_key": "segredo-de-teste"}}).test_client()
        self.assertEqual(desligado.get(f"/r/{self.token}").status_code, 503)
        self.assertEqual(desligado.get(self.base).status_code, 503)
        self.assertEqual(desligado.post(f"{self.base}/reservar", json={}).status_code, 503)
        self.assertEqual(self.cli.get("/r/3708-000000000000").status_code, 404)
        self.assertEqual(self.cli.get("/api/divulgacao/3708-000000000000").status_code, 404)
        pagina = self.cli.get(f"/r/{self.token}")
        self.assertEqual(pagina.status_code, 200)
        self.assertIn("Quero esta rota", pagina.get_data(as_text=True))

    def test_so_a_carga_da_pagina_conta_abertura_do_link(self):
        def abriram():
            conn = banco.conectar()
            try:
                return conn.execute("SELECT COUNT(*) FROM divulgacao_visitas").fetchone()[0] if operacao._tem_tabela(conn, "divulgacao_visitas") else 0
            finally:
                conn.close()
        self.assertEqual(self.cli.get(f"/r/{self.token}").status_code, 200)             # previa do WhatsApp: so o HTML
        self.assertEqual(abriram(), 0)
        v = "c" * 32
        self.assertEqual(self.cli.get(f"{self.base}?k=&v={v}").status_code, 200)        # a pagina carregou no navegador
        self.cli.get(f"{self.base}?leve=1&k=&v={v}")                                    # consulta periodica
        self.cli.get(f"{self.base}?k=&v={v}")                                           # recarregou
        self.cli.get(f"{self.base}?k=")                                                 # navegador sem id: nao conta
        self.assertEqual(abriram(), 1)
        self.cli.get(f"{self.base}?k=&v={'d' * 32}")
        self.assertEqual(abriram(), 2)

    def test_pedidos_do_mesmo_endereco_viram_uma_linha_so(self):
        conn = banco.conectar()
        conn.execute("INSERT INTO rascunhos_parada (rascunho_id, ordem, codigo, endereco, latitude, longitude, volume_caixas) "
                     "VALUES (?, 3, 'PS-SEGREDO-3', 'rua a, 100 -  Moema', -23.60, -46.66, 4)", (OFERTA,))
        conn.commit()
        conn.close()
        paradas = self.cli.get(self.base).get_json()["rota"]["paradas"]
        self.assertEqual([(p["ordem"], p["endereco"]) for p in paradas], [(1, "Rua A, 100 - Moema"), (2, "Rua B, 200 - Saúde")])

    def test_rota_completa_sem_pedido_reserva_login_e_confirmacao(self):
        r = self.cli.get(self.base).get_json()
        self.assertEqual(r["estado"], {"situacao": "DISPONIVEL"})
        rota = r["rota"]
        self.assertEqual([p["endereco"] for p in rota["paradas"]], ["Rua A, 100 - Moema", "Rua B, 200 - Saúde"])    # endereco antes do login
        self.assertNotIn("PS-SEGREDO", json.dumps(r))                                    # nunca o pedido
        self.assertEqual((rota["saida"], rota["veiculo"] is not None, rota["valor_aproximado"] is not None), ("09:00", True, True))
        self.assertIn("Rua Zilda", rota["coleta"])
        self.assertEqual((rota["veiculo"], rota["coleta_bairro"]), ("Fiorino · Seco", "Casa Verde Alta, São Paulo"))   # sem popup: carro da rota
        self.assertNotIn("pagamento", rota)                                              # antes de confirmar nao se sabe quem e
        # carro escolhido no popup do Planejamento: a pagina e a mensagem passam a mostrar ele e o valor dele
        conn = banco.conectar()
        self.assertEqual(dv.carros(conn, OFERTA)["da_rota"], "FIORINO")
        self.assertIsNone(dv.carros(conn, OFERTA)["escolhido"])
        self.assertEqual({c["nome"]: c["tem_valor"] for c in dv.carros(conn, OFERTA)["carros"]},
                         {"Fiorino": True, "VAN/HR": True, "VUC": True, "3/4": False, "Truck": False})
        dv.definir_carro(conn, OFERTA, "VAN_HR", "hugo")
        self.assertEqual(dv.carros(conn, OFERTA)["escolhido"], "VAN_HR")
        texto = dv.previa(conn, self.config, OFERTA)["texto"].split("\n")
        da_van = self.cli.get(self.base).get_json()["rota"]
        self.assertEqual(da_van["veiculo"], "VAN/HR · Seco")
        self.assertGreater(da_van["valor_aproximado"], rota["valor_aproximado"])
        self.assertEqual(texto[1:3], ["Carro: VAN/HR · Seco", "Coleta: Casa Verde Alta, São Paulo"])
        self.assertIn("Valor: R$ " + f"{da_van['valor_aproximado']:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."), texto)
        dv.definir_carro(conn, OFERTA, "TRUCK", "hugo")                                  # sem tarifa: sai o carro, sem valor
        texto = dv.previa(conn, self.config, OFERTA)["texto"]
        self.assertIn("Carro: Truck · Seco", texto)
        self.assertNotIn("Valor", texto)
        self.assertNotIn("Pagamento", texto)
        dv.definir_carro(conn, OFERTA, "VAN_HR", "hugo")
        conn.close()

        r = self.cli.post(f"{self.base}/reservar", json={})
        self.assertEqual(r.status_code, 200, r.get_json())
        k = r.get_json()["k"]
        self.assertEqual(r.get_json()["estado"]["situacao"], "RESERVADA")
        self.assertEqual(self.cli.get(f"{self.base}?leve=1").get_json()["estado"]["situacao"], "OCUPADA")           # outro visitante
        r = self.cli.post(f"{self.base}/reservar", json={})
        self.assertEqual(r.status_code, 409)
        self.assertIn("Entre na fila", r.get_json()["erro"])
        r = self.cli.post(f"{self.base}/fila", json={"nome": "Bia", "telefone": "11988887777"})
        self.assertEqual(r.get_json()["estado"], {"situacao": "OCUPADA", "posicao": 1, "fila": 1})

        r = self.cli.post(f"{self.base}/confirmar", json={"k": k, "cpf": self.CPF, "pin": "000000"})
        self.assertEqual((r.status_code, r.get_json()["erro"]), (401, "CPF ou PIN incorretos."))
        # PIN provisorio: troca no app antes (a mesma regra do resto da API)
        conn = banco.conectar()
        conn.execute("UPDATE motoristas SET trocar_pin = 1 WHERE cpf = ?", (self.CPF,))
        conn.commit()
        r = self.cli.post(f"{self.base}/confirmar", json={"k": k, "cpf": self.CPF, "pin": self.PIN})
        self.assertEqual(r.status_code, 403)
        self.assertIn("troque o PIN", r.get_json()["erro"])
        self.assertEqual(self.cli.get(f"{self.base}?leve=1&k={k}").get_json()["estado"]["situacao"], "RESERVADA")   # a reserva continua
        conn.execute("UPDATE motoristas SET trocar_pin = 0 WHERE cpf = ?", (self.CPF,))
        conn.commit()
        conn.close()
        r = self.cli.post(f"{self.base}/confirmar", json={"k": k, "cpf": self.CPF, "pin": self.PIN})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["estado"], {"situacao": "CONFIRMADA"})
        # so depois de confirmar aparece o dia do pagamento, o do tipo dele (aqui esporadico)
        dele = self.cli.get(f"{self.base}?k={k}").get_json()
        self.assertEqual(dele["estado"], {"situacao": "CONFIRMADA"})
        self.assertEqual(dele["rota"]["pagamento"], oferta_detalhe.texto_pagamento(dele["rota"]["data_alvo"], False))
        # quem nao e o dono da rota ve "ja escolhida", sem endereco nem pagamento
        outro = self.cli.get(self.base).get_json()
        self.assertEqual(outro["estado"], {"situacao": "ESCOLHIDA"})
        self.assertEqual(outro["rota"]["paradas"], [])
        self.assertNotIn("pagamento", outro["rota"])
        # e a rota aparece como escolhida no app dele
        h = {"Authorization": "Bearer " + self.cli.post("/api/login", json={"cpf": self.CPF, "pin": self.PIN}).get_json()["acesso"]}
        self.assertEqual([o["rascunho_id"] for o in self.cli.get("/api/ofertas", headers=h).get_json()["minhas"]], [OFERTA])

    def test_abrir_no_app_confirma_sem_digitar_e_desistir_solta(self):
        k = self.cli.post(f"{self.base}/reservar", json={}).get_json()["k"]
        self.assertEqual(self.cli.post(f"{self.base}/confirmar-app", json={"k": k}).status_code, 401)             # sem login no app
        self.assertEqual(self.cli.post(f"{self.base}/desistir", json={"k": k}).get_json()["estado"], {"situacao": "DISPONIVEL"})
        k = self.cli.post(f"{self.base}/reservar", json={"k": k}).get_json()["k"]
        h = {"Authorization": "Bearer " + self.cli.post("/api/login", json={"cpf": self.CPF, "pin": self.PIN}).get_json()["acesso"]}
        r = self.cli.post(f"{self.base}/confirmar-app", json={"k": "chave-que-nao-e-a-dele-00"}, headers=h)
        self.assertEqual((r.status_code, r.get_json()["erro"]), (409, dv.MSG_RESERVA_ACABOU))
        r = self.cli.post(f"{self.base}/confirmar-app", json={"k": k}, headers=h)
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "rascunho_id": OFERTA}))
        self.assertEqual(self.cli.get(f"{self.base}?leve=1&k={k}").get_json()["estado"], {"situacao": "CONFIRMADA"})

    def test_cadastro_pelo_link_segura_a_reserva(self):
        k = self.cli.post(f"{self.base}/reservar", json={}).get_json()["k"]
        conn = banco.conectar()
        cad = conn.execute("INSERT INTO motoristas_cadastros (cpf, nome, telefone, chave_envio, status, criado_em, origem) "
                           "VALUES ('52998224725', 'Novo Motorista', '11955554444', 'chave-envio', 'PENDENTE', 'c', 'link')").lastrowid
        conn.commit()
        conn.close()
        r = self.cli.post(f"{self.base}/cadastro", json={"k": k, "cadastro_id": cad, "chave_envio": "errada"})
        self.assertEqual(r.status_code, 404)
        r = self.cli.post(f"{self.base}/cadastro", json={"k": k, "cadastro_id": cad, "chave_envio": "chave-envio"})
        self.assertEqual((r.status_code, r.get_json()["estado"]), (200, {"situacao": "CADASTRO", "enviado": False, "nome": "Novo"}))
        # dia do pagamento: so depois que ele envia o cadastro (entra como esporadico)
        self.assertNotIn("pagamento", self.cli.get(f"{self.base}?k={k}").get_json()["rota"])
        conn = banco.conectar()
        conn.execute("UPDATE divulgacao_reservas SET expira_em = NULL WHERE chave = ?", (k,))
        conn.commit()
        conn.close()
        r = self.cli.get(f"{self.base}?k={k}").get_json()
        self.assertEqual(r["estado"], {"situacao": "CADASTRO", "enviado": True, "nome": "Novo"})
        self.assertEqual(r["rota"]["pagamento"], oferta_detalhe.texto_pagamento(r["rota"]["data_alvo"], False))
        self.assertNotIn("pagamento", self.cli.get(self.base).get_json()["rota"])          # outro visitante nao ve


if __name__ == "__main__":
    unittest.main()

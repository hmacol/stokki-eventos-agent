# -*- coding: utf-8 -*-
"""
test_espera_cliente.py

Dados e estado da espera no cliente (Hugo, 18/12/2026): agrupamento por embarcador,
uma espera por parada, decisao, prazo, e o que esta devido (cobranca 7/14, escalada 21,
encerramento). SQLite temporario; nada de rede.
    py -3.11 -m unittest nucleo.test_espera_cliente -v
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, espera_cliente as ec, rotas  # noqa: E402

AGORA = datetime(2026, 12, 18, 10, 0, 0)


def _parada(ordem, codigo, sender_id, remetente, dest="MERCADO BOM PRECO", ende="Rua A, 1"):
    return {"ordem": ordem, "codigo": codigo, "titulo": codigo, "destinatario_nome": dest, "endereco": ende,
            "latitude": -23.5, "longitude": -46.6, "volume_caixas": 1, "sender_id": sender_id,
            "remetente_nome": remetente}


def _rascunho(paradas):
    data = date.today().isoformat()
    return {"id": 1, "data_alvo": data, "nome": "Planejamento - #1", "agent_id": 4242, "motorista_nome": "Teste",
            "start_at": f"{data} 07:00:00", "km_estimado": 10.0, "status": "RASCUNHO", "paradas": paradas}


class Base(unittest.TestCase):
    PARADAS = [
        _parada(1, "PS-100", 11, "EMB A"),
        _parada(2, "PS-101", 11, "EMB A"),                       # mesmo grupo de baixa da PS-100
        _parada(3, "PS-200", 22, "EMB B"),                       # outro embarcador, mesmo endereco
        _parada(4, "PS-300", 11, "EMB A", dest="OUTRO", ende="Rua Z, 9"),
    ]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Path(self._tmp.name) / "t.db"
        p = mock.patch.object(banco, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)
        self.rota_id = rotas.materializar_rascunho(_rascunho(self.PARADAS), banco.PROVEDOR_APP, conn=self.conn)
        self.ids = {r["codigo"]: r["id"] for r in self.conn.execute(
            "SELECT id, codigo FROM nucleo_paradas WHERE rota_id = ?", (self.rota_id,))}

    def parada(self, codigo):
        return self.conn.execute("SELECT * FROM nucleo_paradas WHERE id = ?", (self.ids[codigo],)).fetchone()

    def n_esperas(self):
        return self.conn.execute("SELECT COUNT(*) FROM esperas_cliente").fetchone()[0]

    def abrir(self, codigo="PS-100", motivo="nota", agora=AGORA):
        return ec.abrir(self.conn, {"id": 5}, dict(self.parada(codigo)), motivo, "MOTORISTA", agora)


class TestAbrir(Base):
    def test_motivo_do_pedido_abre_uma_espera_so_do_embarcador_tocado(self):
        r = self.abrir("PS-200", "nao_reconhece")
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["sender_id"], 22)
        self.assertEqual([p["parada_id"] for p in r[0]["paradas"]], [self.ids["PS-200"]])
        self.assertEqual(r[0]["estado"], "ABERTA")
        self.assertEqual(r[0]["chamado_id"], 5)

    def test_motivo_do_local_abre_uma_espera_por_embarcador_no_mesmo_endereco(self):
        r = self.abrir("PS-200", "fechado")
        self.assertEqual(sorted(e["sender_id"] for e in r), [11, 22])
        a = next(e for e in r if e["sender_id"] == 11)
        # a PS-300 e do mesmo embarcador mas de outro endereco: fica de fora
        self.assertEqual(sorted(p["parada_id"] for p in a["paradas"]),
                         sorted([self.ids["PS-100"], self.ids["PS-101"]]))
        self.assertEqual(self.n_esperas(), 2)

    def test_grupo_de_baixa_entra_na_mesma_espera_com_todos_os_codigos(self):
        r = self.abrir("PS-100", "nota")
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["codigos"], "PS-100, PS-101")

    def test_segundo_abrir_na_mesma_parada_devolve_a_existente(self):
        a = self.abrir("PS-100", "nota")
        b = self.abrir("PS-100", "nota")
        self.assertEqual(b[0]["id"], a[0]["id"])
        self.assertEqual(self.n_esperas(), 1)

    def test_abrir_marca_nova_so_na_espera_criada_pela_chamada(self):
        # quem chama so dispara o aviso quando a espera e nova (dois toques quase juntos)
        a = self.abrir("PS-200", "fechado")
        self.assertEqual([e["nova"] for e in a], [True, True])
        b = self.abrir("PS-200", "nota")
        da_tocada = next(e["id"] for e in a if e["sender_id"] == 22)
        self.assertEqual([(e["id"], e["nova"]) for e in b], [(da_tocada, False)])

    def test_dois_abrir_em_conexoes_diferentes_nao_duplicam(self):
        outra = banco.conectar()
        self.addCleanup(outra.close)
        a = ec.abrir(self.conn, {"id": 5}, dict(self.parada("PS-200")), "nota", "MOTORISTA", AGORA)
        b = ec.abrir(outra, {"id": 6}, dict(self.parada("PS-200")), "nota", "MOTORISTA", AGORA)
        self.assertEqual(a[0]["id"], b[0]["id"])
        self.assertEqual(self.n_esperas(), 1)

    def test_abrir_segura_o_lock_de_escrita_ate_o_fim(self):
        """Enquanto o abrir insere, outra conexao nao consegue BEGIN IMMEDIATE: o
        check-then-insert e uma transacao so (sem commit no meio)."""
        original = ec._inserir
        bloqueios = []

        def espiar(*a, **k):
            outra = sqlite3.connect(self.db, timeout=0.2)
            try:
                outra.execute("BEGIN IMMEDIATE")
                bloqueios.append(False)
            except sqlite3.OperationalError:
                bloqueios.append(True)
            finally:
                outra.close()
            return original(*a, **k)

        with mock.patch.object(ec, "_inserir", espiar):
            self.abrir("PS-200", "nota")
        self.assertEqual(bloqueios, [True])
        self.assertEqual(self.n_esperas(), 1)

    def test_parada_sem_sender_id_abre_espera_com_sender_none(self):
        self.conn.execute("UPDATE nucleo_paradas SET sender_id = NULL WHERE id = ?", (self.ids["PS-200"],))
        self.conn.commit()
        r = self.abrir("PS-200", "nota")
        self.assertEqual(len(r), 1)
        self.assertIsNone(r[0]["sender_id"])
        self.assertEqual(r[0]["embarcador_nome"], "EMB B")

    def test_parada_ja_baixada_ou_motivo_que_nao_aciona_levanta_erro(self):
        with self.assertRaises(ec.ErroEspera):
            self.abrir("PS-200", "endereco")
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE' WHERE id = ?", (self.ids["PS-200"],))
        self.conn.commit()
        with self.assertRaises(ec.ErroEspera):
            self.abrir("PS-200", "nota")
        self.assertEqual(self.n_esperas(), 0)

    def test_sem_chegada_conta_do_toque_e_tem_chegada_zero(self):
        e = self.abrir("PS-200", "nota")[0]
        self.assertEqual(e["tem_chegada"], 0)
        self.assertEqual(e["inicio_em"], "2026-12-18 10:00:00")
        self.conn.execute("UPDATE nucleo_paradas SET arrived_at = '2026-12-18 09:20:00' WHERE id = ?",
                          (self.ids["PS-100"],))
        self.conn.commit()
        e = self.abrir("PS-100", "nota")[0]
        self.assertEqual(e["tem_chegada"], 1)
        self.assertEqual(e["inicio_em"], "2026-12-18 09:20:00")


class TestDecisao(Base):
    def test_decidir_aguardar_15_poe_prazo_e_segunda_decisao_levanta_erro(self):
        e = self.abrir("PS-200")[0]
        d = ec.decidir(self.conn, e["id"], "AGUARDAR_15", "Fulano", "LINK", agora=AGORA)
        self.assertEqual(d["estado"], "AGUARDANDO_PRAZO")
        self.assertEqual(d["prazo_ate"], "2026-12-18 10:15:00")
        with self.assertRaises(ec.ErroEspera) as cm:
            ec.decidir(self.conn, e["id"], "RETORNAR", "Beltrano", "LINK", agora=AGORA)
        self.assertIn("ja decidida", str(cm.exception))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM esperas_cliente_decisoes").fetchone()[0], 1)
        d30 = ec.decidir(self.conn, self.abrir("PS-100")[0]["id"], "AGUARDAR_30", "F", "PAINEL", agora=AGORA)
        self.assertEqual(d30["prazo_ate"], "2026-12-18 10:30:00")
        self.assertEqual(ec.decidir(self.conn, self.abrir("PS-300")[0]["id"], "RETORNAR", "F", "LINK")["estado"],
                         "DECIDIDA")

    def test_decidir_outra_exige_texto(self):
        e = self.abrir("PS-200")[0]
        for texto in ("", "ab", "x" * 501):
            with self.assertRaises(ec.ErroEspera):
                ec.decidir(self.conn, e["id"], "OUTRA", "F", "LINK", texto=texto)
        d = ec.decidir(self.conn, e["id"], "OUTRA", "F", "LINK", texto="Entregue na portaria")
        self.assertEqual((d["estado"], d["decisao_texto"]), ("DECIDIDA", "Entregue na portaria"))


class TestPendencias(Base):
    def _grupo(self, e, canal="GRUPO"):
        ec.marcar_canal(self.conn, e["id"], canal)

    def acoes(self, minutos):
        return [a for a, _ in ec.pendencias(self.conn, AGORA + timedelta(minutes=minutos))]

    def test_pendencias_nos_minutos_6_7_14_21(self):
        e = self.abrir("PS-200")[0]
        self._grupo(e)
        self.assertEqual(self.acoes(6), [])
        self.assertEqual(self.acoes(7), ["COBRAR_1"])
        ec.marcar_cobranca(self.conn, e["id"], 1)
        self.assertEqual(self.acoes(10), [])
        self.assertEqual(self.acoes(14), ["COBRAR_2"])
        ec.marcar_cobranca(self.conn, e["id"], 2)
        self.assertEqual(self.acoes(20), [])
        self.assertEqual(self.acoes(21), ["ESCALAR"])

    def test_pendencias_sem_grupo_nao_cobra_e_ja_escalada_nao_escala(self):
        e = self.abrir("PS-200")[0]
        self._grupo(e, "EMAIL")
        self.assertEqual(self.acoes(14), [])
        self.assertEqual(self.acoes(21), ["ESCALAR"])
        ec.marcar_escalada(self.conn, e["id"], AGORA + timedelta(minutes=21))
        self.assertEqual(self.acoes(30), [])

    def test_pendencias_depois_da_escalada_nao_cobra_mais(self):
        e = self.abrir("PS-200")[0]
        self._grupo(e)
        ec.marcar_escalada(self.conn, e["id"], AGORA + timedelta(minutes=21))
        self.assertEqual(self.acoes(25), [])
        ec.marcar_cobranca(self.conn, e["id"], 1)
        self.assertEqual(self.acoes(25), [])

    def test_reiniciar_ciclo_so_mexe_em_espera_aberta(self):
        a = self.abrir("PS-200")[0]
        b = self.abrir("PS-100")[0]
        ec.decidir(self.conn, b["id"], "AGUARDAR_15", "F", "LINK", agora=AGORA)
        novo = AGORA + timedelta(minutes=8)
        ec.reiniciar_ciclo(self.conn, a["id"], novo)
        ec.reiniciar_ciclo(self.conn, b["id"], novo)
        ec.reiniciar_ciclo(self.conn, 9999, novo)   # inexistente: sem erro
        self.assertEqual(ec.detalhe(self.conn, a["id"])["ciclo_em"], "2026-12-18 10:08:00")
        self.assertEqual(ec.detalhe(self.conn, b["id"])["ciclo_em"], "2026-12-18 10:00:00")

    def test_pendencias_atrasada_20_min_devolve_so_cobrar_1(self):
        e = self.abrir("PS-200")[0]
        self._grupo(e)
        self.assertEqual(self.acoes(20), ["COBRAR_1"])

    def test_prazo_vencido_reabre_e_zera_contagem(self):
        e = self.abrir("PS-200")[0]
        self._grupo(e)
        ec.marcar_cobranca(self.conn, e["id"], 2)
        ec.marcar_escalada(self.conn, e["id"], AGORA)
        ec.decidir(self.conn, e["id"], "RESOLVIDO", "F", "LINK", agora=AGORA)
        self.assertEqual(self.acoes(14), [])
        self.assertEqual(self.acoes(15), ["REABRIR"])
        depois = AGORA + timedelta(minutes=15)
        r = ec.reabrir(self.conn, e["id"], depois)
        self.assertEqual((r["estado"], r["cobrancas"], r["escalada_em"], r["decisao"], r["prazo_ate"]),
                         ("ABERTA", 0, None, None, None))
        self.assertEqual(r["ciclo_em"], "2026-12-18 10:15:00")
        self.assertEqual([a for a, _ in ec.pendencias(self.conn, depois + timedelta(minutes=6))], [])
        self.assertEqual([a for a, _ in ec.pendencias(self.conn, depois + timedelta(minutes=7))], ["COBRAR_1"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM esperas_cliente_decisoes").fetchone()[0], 1)

    def test_encerra_por_baixa_reagendada_cancelada_e_chamado_resolvido(self):
        def motivo():
            res = ec.pendencias(self.conn, AGORA)
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0][0], "ENCERRAR")
            return res[0][1]["motivo_encerramento"]

        def novo(codigo):
            e = self.abrir(codigo)[0]
            return e

        e = novo("PS-200")
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = '2026-12-18 10:05:00' "
                          "WHERE id = ?", (self.ids["PS-200"],))
        self.assertEqual(motivo(), "BAIXA")
        ec.encerrar(self.conn, e["id"], "BAIXA", AGORA)
        self.assertEqual(ec.pendencias(self.conn, AGORA), [])

        e = novo("PS-300")
        self.conn.execute("UPDATE nucleo_paradas SET tentativas = tentativas + 1 WHERE id = ?", (self.ids["PS-300"],))
        self.assertEqual(motivo(), "REAGENDADA")
        ec.encerrar(self.conn, e["id"], "REAGENDADA", AGORA)

        e = novo("PS-100")
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CANCELADA' WHERE id = ?", (self.rota_id,))
        self.assertEqual(motivo(), "CANCELADA")
        ec.encerrar(self.conn, e["id"], "CANCELADA", AGORA)
        self.conn.execute("UPDATE nucleo_rotas SET status = 'EM_ANDAMENTO' WHERE id = ?", (self.rota_id,))
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'PENDENTE' WHERE rota_id = ?", (self.rota_id,))

        # chamado resolvido (tabela do atendimento vive no mesmo banco)
        self.conn.execute("CREATE TABLE portal_chamados (id INTEGER PRIMARY KEY, status TEXT)")
        self.conn.execute("INSERT INTO portal_chamados (id, status) VALUES (9, 'NA_FILA')")
        e = ec.abrir(self.conn, {"id": 9}, dict(self.parada("PS-200")), "nota", "MOTORISTA", AGORA)[0]
        self.conn.execute("UPDATE nucleo_paradas SET completed_at = NULL, tentativas = 0 WHERE rota_id = ?",
                          (self.rota_id,))
        self.assertEqual(ec.pendencias(self.conn, AGORA), [])
        self.conn.execute("UPDATE portal_chamados SET status = 'RESOLVIDO' WHERE id = 9")
        self.assertEqual(motivo(), "CHAMADO_RESOLVIDO")
        self.assertEqual(e["chamado_id"], 9)


class TestEncerrarSeAberta(Base):
    QUANDO = AGORA + timedelta(minutes=21)

    def test_aberta_encerra_com_motivo_e_datas(self):
        e = self.abrir()[0]
        self.assertIs(ec.encerrar_se_aberta(self.conn, e["id"], "SEGUIU_SEM_RESPOSTA", self.QUANDO), True)
        f = ec.detalhe(self.conn, e["id"])
        self.assertEqual((f["estado"], f["encerrada_motivo"]), ("ENCERRADA", "SEGUIU_SEM_RESPOSTA"))
        self.assertEqual((f["encerrada_em"], f["escalada_em"], f["atualizado_em"]), (ec._txt(self.QUANDO),) * 3)
        self.assertFalse(self.conn.in_transaction)
        self.assertIs(ec.encerrar_se_aberta(self.conn, e["id"], "SEGUIU_SEM_RESPOSTA", self.QUANDO), False)

    def test_decidida_ou_aguardando_prazo_nao_muda(self):
        e = self.abrir()[0]
        for decisao, estado in (("AGUARDAR_15", "AGUARDANDO_PRAZO"), ("RETORNAR", "DECIDIDA")):
            self.conn.execute("UPDATE esperas_cliente SET estado = 'ABERTA' WHERE id = ?", (e["id"],))
            self.conn.commit()
            antes = ec.decidir(self.conn, e["id"], decisao, "Fulano", "LINK", agora=AGORA)
            self.assertEqual(antes["estado"], estado)
            self.assertIs(ec.encerrar_se_aberta(self.conn, e["id"], "SEGUIU_SEM_RESPOSTA", self.QUANDO), False)
            self.assertEqual(ec.detalhe(self.conn, e["id"]), antes)


class TestRereview(Base):
    """Segunda revisao: espera vencida (N2) e encerrar dizendo se encerrou (N7)."""

    def test_encerrar_diz_se_esta_chamada_encerrou(self):
        e = self.abrir("PS-200")
        primeiro = ec.encerrar(self.conn, e[0]["id"], "BAIXA", AGORA)
        segundo = ec.encerrar(self.conn, e[0]["id"], "CANCELADA", AGORA + timedelta(minutes=1))
        self.assertIs(primeiro["encerrou"], True)
        self.assertIs(segundo["encerrou"], False)
        self.assertEqual((segundo["estado"], segundo["encerrada_motivo"]), ("ENCERRADA", "BAIXA"))

    def test_espera_com_mais_de_12_horas_expira(self):
        e = self.abrir("PS-200")[0]
        self.assertEqual(ec.HORAS_EXPIRA, 12)
        self.assertEqual(ec.pendencias(self.conn, AGORA + timedelta(hours=11)), [("ESCALAR", ec.detalhe(self.conn, e["id"]))])
        [(acao, d)] = ec.pendencias(self.conn, AGORA + timedelta(hours=13))
        self.assertEqual((acao, d["motivo_encerramento"]), ("ENCERRAR", "EXPIRADA"))
        # a publica continua com dois argumentos (o link e o painel) e aceita a hora
        self.assertEqual(ec.motivo_encerramento(self.conn, e, AGORA + timedelta(hours=13)), "EXPIRADA")
        self.assertIsNone(ec.motivo_encerramento(self.conn, e, AGORA + timedelta(hours=11)))
        with mock.patch.object(ec, "datetime", wraps=datetime) as relogio:
            relogio.now.return_value = AGORA + timedelta(hours=13)
            self.assertEqual(ec.motivo_encerramento(self.conn, e), "EXPIRADA")

    def test_rota_concluida_com_parada_sem_baixa_expira(self):
        e = self.abrir("PS-200")[0]
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CONCLUIDA' WHERE id = ?", (self.rota_id,))
        self.conn.commit()
        self.assertEqual(ec.motivo_encerramento(self.conn, e, AGORA), "EXPIRADA")
        # baixa vem antes: rota concluida com a parada entregue continua BAIXA
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE', completed_at = '2026-12-18 10:05:00' "
                          "WHERE id = ?", (self.ids["PS-200"],))
        self.conn.commit()
        self.assertEqual(ec.motivo_encerramento(self.conn, e, AGORA), "BAIXA")


class TestFluxoEPergunta(Base):
    def test_assistente_desligado_por_padrao(self):
        self.assertFalse(ec.assistente_ligado({}))

    def test_assistente_ligado_pelo_config(self):
        self.assertTrue(ec.assistente_ligado({"assistente_whatsapp": {"ativo": True}}))

    def test_fluxo_ligado_chave_piloto_e_real(self):
        base = {"espera_cliente": {}}
        self.assertFalse(ec.fluxo_ligado(base, 4242))                      # chave desligada por padrao
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}):
            cfg = {"espera_cliente": {"ativo": True}}
            self.assertFalse(ec.fluxo_ligado(cfg, 4242))                   # sem trava de destino
            self.assertIsNone(ec.destino_whatsapp(cfg))
            cfg["espera_cliente"]["forcar_destino_whatsapp"] = "+55 (11) 99999-0000"
            self.assertEqual(ec.destino_whatsapp(cfg), "5511999990000")
            self.assertFalse(ec.fluxo_ligado(cfg, 4242))                   # piloto sem lista
            cfg["espera_cliente"]["agentes_piloto"] = [4242]
            self.assertTrue(ec.fluxo_ligado(cfg, 4242))
            self.assertFalse(ec.fluxo_ligado(cfg, 777))
            self.assertFalse(ec.fluxo_ligado(cfg, None))
            cfg["espera_cliente"]["forcar_destino_whatsapp"] = ""
            self.assertEqual(ec.destino_whatsapp(cfg), "")
            self.assertTrue(ec.fluxo_ligado(cfg, 777))                     # envio real: todos
            cfg["espera_cliente"]["ativo"] = False
            self.assertFalse(ec.fluxo_ligado(cfg, 777))
        self.assertIsNone(ec.destino_email({}))
        self.assertEqual(ec.destino_email({"espera_cliente": {"forcar_destino_email": " a@b.com "}}), "a@b.com")
        self.assertEqual(ec.destino_email({"espera_cliente": {"forcar_destino_email": ""}}), "")

    def test_pergunta_registrada_uma_vez_por_parada_e_resposta_gravada(self):
        pid = self.ids["PS-200"]
        self.assertFalse(ec.pergunta_feita(self.conn, pid))
        ec.registrar_pergunta(self.conn, pid, 5, AGORA)
        ec.registrar_pergunta(self.conn, pid, 6, AGORA + timedelta(minutes=5))
        self.assertTrue(ec.pergunta_feita(self.conn, pid))
        linhas = self.conn.execute("SELECT * FROM esperas_cliente_perguntas").fetchall()
        self.assertEqual(len(linhas), 1)
        self.assertEqual(linhas[0]["chamado_id"], 5)
        with self.assertRaises(ec.ErroEspera):
            ec.responder_pergunta(self.conn, pid, "TALVEZ")
        ec.responder_pergunta(self.conn, pid, "SIM")
        self.assertEqual(self.conn.execute("SELECT resposta FROM esperas_cliente_perguntas").fetchone()[0], "SIM")


class TestDuvidaERespostaWhatsapp(Base):
    def duvida(self, codigo="PS-200", pergunta="Posso deixar na portaria?"):
        return ec.abrir(self.conn, {"id": 5}, dict(self.parada(codigo)), "duvida", "MOTORISTA", AGORA,
                        pergunta=pergunta)

    def test_duvida_exige_pergunta(self):
        ec.garantir_tabelas(self.conn)
        for pergunta in ("", "  ab  ", "x" * 201):
            with self.assertRaises(ec.ErroEspera):
                self.duvida(pergunta=pergunta)
        self.assertEqual(self.n_esperas(), 0)

    def test_duvida_grava_pergunta(self):
        e = self.duvida(pergunta="  Posso deixar na portaria?  ")[0]
        self.assertEqual((e["motivo"], e["pergunta"]), ("duvida", "Posso deixar na portaria?"))

    def test_decidir_via_whatsapp(self):
        e = self.abrir("PS-200")[0]
        d = ec.decidir(self.conn, e["id"], "RETORNAR", "Fulano", "WHATSAPP", agora=AGORA)
        self.assertEqual((d["estado"], d["decisao_via"]), ("DECIDIDA", "WHATSAPP"))

    def test_via_invalida_continua_recusada(self):
        e = self.abrir("PS-200")[0]
        with self.assertRaises(ec.ErroEspera):
            ec.decidir(self.conn, e["id"], "RETORNAR", "F", "TELEFONE")

    def test_resposta_so_em_duvida(self):
        e = self.abrir("PS-200", "nota")[0]
        with self.assertRaises(ec.ErroEspera):
            ec.decidir(self.conn, e["id"], "RESPOSTA", "F", "WHATSAPP", texto="Pode sim")
        self.assertEqual(ec.detalhe(self.conn, e["id"])["estado"], "ABERTA")

    def test_resposta_em_duvida_fica_decidida_com_texto_e_autor(self):
        e = self.duvida()[0]
        for texto in ("", "   ", "x" * 501):
            with self.assertRaises(ec.ErroEspera):
                ec.decidir(self.conn, e["id"], "RESPOSTA", "Maria", "WHATSAPP", texto=texto)
        d = ec.decidir(self.conn, e["id"], "RESPOSTA", "Maria", "WHATSAPP", texto="S", agora=AGORA)
        self.assertEqual((d["estado"], d["decisao"], d["decisao_texto"], d["decisao_por"], d["prazo_ate"]),
                         ("DECIDIDA", "RESPOSTA", "S", "Maria", None))


class TestRegra21(Base):
    def espera(self, codigo="PS-200", canal="GRUPO", etapas=("AVISO", "COBRANCA_1", "COBRANCA_2"), **kw):
        e = ec.abrir(self.conn, {"id": 5}, dict(self.parada(codigo)), kw.pop("motivo", "nota"), "MOTORISTA",
                     AGORA, **kw)[0]
        ec.marcar_canal(self.conn, e["id"], canal)
        for etapa in etapas:
            ec.registrar_envio(self.conn, e["id"], "GRUPO_EMBARCADOR", etapa, "enviado")
        return ec.detalhe(self.conn, e["id"])

    def baixar(self, *codigos):
        for codigo in codigos:
            self.conn.execute("UPDATE nucleo_paradas SET situacao = 'ENTREGUE' WHERE id = ?", (self.ids[codigo],))
        self.conn.commit()

    def test_regra_21_seguir(self):
        e = self.espera()                                        # PS-300 em aberto, em outro endereco
        self.assertEqual(ec.regra_21(self.conn, e), "SEGUIR")
        self.assertTrue(ec.vai_seguir(self.conn, e))

    def test_regra_21_reabertura_vale_como_aviso(self):
        e = self.espera(etapas=("REABERTURA", "COBRANCA_1", "COBRANCA_2"))
        self.assertEqual(ec.regra_21(self.conn, e), "SEGUIR")

    def test_regra_21_ultima_parada_aguarda(self):
        e = self.espera()
        self.baixar("PS-100", "PS-101", "PS-300")
        self.assertEqual(ec.regra_21(self.conn, e), "AGUARDAR")
        self.assertFalse(ec.vai_seguir(self.conn, e))

    def test_regra_21_outra_parada_no_mesmo_local_aguarda(self):
        e = self.espera()
        self.baixar("PS-300")                                    # sobram PS-100/101, no mesmo local
        self.assertEqual(ec.regra_21(self.conn, e), "AGUARDAR")
        self.assertFalse(ec.vai_seguir(self.conn, e))

    def test_regra_21_espera_sem_endereco_aguarda(self):
        e = self.espera()                                        # sem o local nao da pra saber se a outra e em outro
        self.conn.execute("UPDATE nucleo_paradas SET endereco = '' WHERE id = ?", (self.ids["PS-200"],))
        self.conn.commit()
        self.assertEqual(ec.regra_21(self.conn, e), "AGUARDAR")
        self.assertFalse(ec.vai_seguir(self.conn, e))

    def test_regra_21_outra_parada_sem_endereco_aguarda(self):
        e = self.espera()                                        # a PS-300 pode ser no mesmo local
        self.conn.execute("UPDATE nucleo_paradas SET endereco = '' WHERE id = ?", (self.ids["PS-300"],))
        self.conn.commit()
        self.assertEqual(ec.regra_21(self.conn, e), "AGUARDAR")
        self.assertFalse(ec.vai_seguir(self.conn, e))

    def test_regra_21_sem_cobranca_2_enviada_aguarda(self):
        e = self.espera(etapas=("AVISO", "COBRANCA_1"))
        ec.registrar_envio(self.conn, e["id"], "GRUPO_EMBARCADOR", "COBRANCA_2", "falhou")
        self.assertEqual(ec.regra_21(self.conn, e), "AGUARDAR")
        self.assertTrue(ec.vai_seguir(self.conn, e))             # aos 14 min a cobranca 2 ainda vai sair

    def test_regra_21_envio_de_ciclo_anterior_nao_conta(self):
        e = self.espera()
        ec.reiniciar_ciclo(self.conn, e["id"], datetime.now() + timedelta(hours=1))
        e = ec.detalhe(self.conn, e["id"])
        self.assertEqual(ec.regra_21(self.conn, e), "AGUARDAR")
        self.assertFalse(ec.vai_seguir(self.conn, e))

    def test_regra_21_canal_email_aguarda(self):
        e = self.espera(canal="EMAIL")
        self.assertEqual(ec.regra_21(self.conn, e), "AGUARDAR")
        self.assertFalse(ec.vai_seguir(self.conn, e))

    def test_regra_21_duvida_vai_para_logistica(self):
        e = self.espera(motivo="duvida", pergunta="Posso deixar na portaria?")
        self.assertEqual(ec.regra_21(self.conn, e), "LOGISTICA")
        self.assertFalse(ec.vai_seguir(self.conn, e))


class TestMigracao(Base):
    def test_migracao_cria_coluna_pergunta_em_tabela_antiga(self):
        ec.garantir_tabelas(self.conn)
        self.conn.execute("ALTER TABLE esperas_cliente DROP COLUMN pergunta")
        self.conn.commit()
        ec.garantir_tabelas(self.conn)
        ec.garantir_tabelas(self.conn)                           # segunda vez nao quebra
        colunas = [r["name"] for r in self.conn.execute("PRAGMA table_info(esperas_cliente)")]
        self.assertEqual(colunas.count("pergunta"), 1)


if __name__ == "__main__":
    unittest.main()

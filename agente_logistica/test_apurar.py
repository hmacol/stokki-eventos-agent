# -*- coding: utf-8 -*-
"""
Testes da apuracao de 15 minutos (situacao, historico e desfecho), num banco temporario.
Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_apurar -v
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from agente_logistica import apurar, banco, datas, fatos, sensiveis, test_fatos
from agente_logistica.data_devida import ROTULOS_SEM_DATA
from nucleo import banco as nucleo_banco
from roteirizacao import registro_dia_fixo
from vigia import banco as vigia_banco

CAMPINAS = "Av. Francisco Glicério, 100 - Centro, Campinas - SP, 13012-100"
TABELAS = ("agente_datas_devidas", "agente_datas_historico", "agente_situacoes", "agente_situacoes_historico",
           "agente_desfechos", "clientes_sensiveis", "clientes_sensiveis_sugestoes")


class TestApurar(unittest.TestCase):
    DOC_PS1 = "01.234.567/0001-89"

    # montador de banco dos testes dos fatos
    _pedido = test_fatos.TestFatos._pedido
    _rota = test_fatos.TestFatos._rota
    _parada = test_fatos.TestFatos._parada

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agora = datetime(2026, 11, 10, 9, 0)   # terca
        self.db = Path(tmp.name) / "t.db"
        nucleo_banco.conectar(self.db).close()
        registro_dia_fixo.conectar(self.db).close()
        self.conn = banco.conectar(self.db)
        self.addCleanup(self.conn.close)
        vigia_banco.garantir_esquema(self.conn)
        self.conn.executescript(test_fatos.AGENDAMENTOS + test_fatos.PAUSADOS + test_fatos.CHAMADOS)
        for alvo, valor in (("carregar_ajustes_manuais", {}), ("_carregar_catalogo", None)):
            p = mock.patch.object(fatos, alvo, return_value=valor)
            p.start()
            self.addCleanup(p.stop)
        basico = mock.patch.object(apurar.logging, "basicConfig")   # main() nao liga o log dos outros testes
        basico.start()
        self.addCleanup(basico.stop)

        self._pedido("PS-1", 1, criado="2026-11-09 10:00:00")
        self._pedido("PS-2", 2, criado="2026-11-09 10:00:00", endereco=CAMPINAS, destinatario_codigo="99888777000166")
        self.conn.commit()
        self._listar("PS-1", "PS-2", "PS-7")

    # ── montagem ─────────────────────────────────────────────────────────

    def _listar(self, *codigos):
        vigia_banco.registrar_listagem_stokki(
            [{"codigo": c, "status_stokki": "Waiting for Carrier", "embarcador": "EMB X"} for c in codigos],
            completa=True, agora=self.agora - timedelta(hours=1), conn=self.conn)

    def _executar(self, sql, *params):
        self.conn.execute(sql, params)
        self.conn.commit()

    def _novo_pedido(self, codigo):
        self._pedido(codigo, 50, criado="2026-11-10 09:05:00")
        self.conn.commit()

    def _status(self, codigo, status):
        self._executar("UPDATE nucleo_pedidos SET status = ? WHERE codigo = ?", status, codigo)

    def _entregar(self, codigo, quando, situacao="ENTREGUE"):
        self._parada(codigo, self._rota(quando[:10], iniciada=f"{quando[:10]} 06:00:00"), situacao, quando)
        self._status(codigo, "ENTREGUE")

    def _cancelar(self, codigo):
        self._status(codigo, "CANCELADO")
        self._apagar_do_retrato(codigo)   # a Stokki tambem fechou

    def _apagar_do_retrato(self, codigo):
        self._executar("DELETE FROM vigia_stokki_abertos WHERE codigo = ?", codigo)

    def _envelhecer_retrato(self, horas):
        self._executar("UPDATE vigia_listagens SET concluida_em = datetime(concluida_em, ?)", f"-{horas} hours")

    def _pausar(self, codigo):
        self._executar("INSERT INTO pedidos_pausados_cliente (codigo, pausado_em) VALUES (?, '2026-11-10 09:05:00')",
                       codigo)

    def _reentrega(self, codigo):
        self._status(codigo, "INSUCESSO")
        self._pedido(f"{codigo}-R1", 101, criado="2026-11-10 08:00:00")
        self.conn.commit()

    # ── leitura ──────────────────────────────────────────────────────────

    def _um(self, tabela, codigo):
        return self.conn.execute(f"SELECT * FROM {tabela} WHERE codigo_base = ?", (codigo,)).fetchone()

    def _data(self, codigo):
        return self._um("agente_datas_devidas", codigo)

    def _situacao(self, codigo):
        return self._um("agente_situacoes", codigo)

    def _desfecho(self, codigo):
        return self._um("agente_desfechos", codigo)

    def _hist(self, codigo):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM agente_situacoes_historico WHERE codigo_base = ? ORDER BY id", (codigo,))]

    def _contagens(self):
        return {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABELAS}

    # ── situacao e historico ─────────────────────────────────────────────

    def test_primeira_rodada_cria_situacao_e_marca_retroativa(self):
        r = apurar.rodar(self.conn, self.agora)
        self.assertEqual((r["total"], r["novos"], r["fechados"], r["erros"], r["retrato_ok"]), (3, 3, 0, 0, True))
        self.assertEqual(r["por_situacao"], {"NO_PRAZO": 2, "SEM_DATA": 1})
        self.assertEqual(self._data("PS-1")["retroativa"], 1)

    def test_coleta_que_ja_estava_acompanhada_sai_na_rodada_seguinte(self):
        # producao 26/12: a primeira apuracao gravou 4 coletas antes de elas sairem do acompanhamento
        coleta = "COLETA QUATRO ESTRELAS 10-11-2026"
        self._pedido(coleta, 60, "EM_ROTA", criado="2026-11-10 07:00:00")
        self.conn.commit()
        with mock.patch.object(fatos, "_nao_e_pedido", return_value=False):
            apurar.rodar(self.conn, self.agora)
        self.assertIsNotNone(self._situacao(coleta))
        self._envelhecer_retrato(40)   # fim de semana: a Stokki nao e listada, e a coleta sai mesmo assim
        resumo = apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertIsNone(self._situacao(coleta))
        self.assertEqual((self._desfecho(coleta)["desfecho"], resumo["erros"]), ("SEM_REGISTRO", 0))
        self.assertIsNotNone(self._situacao("PS-1"))

    def test_pedido_novo_depois_da_primeira_carga_nao_e_retroativo(self):
        apurar.rodar(self.conn, self.agora)
        self._novo_pedido("PS-50")
        r = apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertEqual(self._data("PS-50")["retroativa"], 0)
        self.assertEqual(r["novos"], 1)

    def test_pedido_antigo_que_so_aparece_na_segunda_rodada_e_retroativo(self):
        original = datas.garantir

        def falha(conn, fato, *a, **k):   # ex.: banco travado na 1a rodada
            if fato["codigo_base"] == "PS-2":
                raise RuntimeError("banco travado")
            return original(conn, fato, *a, **k)

        with mock.patch.object(datas, "garantir", side_effect=falha), \
                self.assertLogs("agente_logistica.apurar", "ERROR"):
            apurar.rodar(self.conn, self.agora)
        self.assertIsNone(self._data("PS-2"))
        self._novo_pedido("PS-50")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertEqual({c: self._data(c)["retroativa"] for c in ("PS-1", "PS-2", "PS-7", "PS-50")},
                         {"PS-1": 1, "PS-2": 1, "PS-7": 1, "PS-50": 0})

    def test_grava_os_dados_do_pedido_e_a_regiao(self):
        self._pedido("PS-20", 20, criado="2026-11-09 10:00:00", endereco=None)
        self.conn.commit()
        apurar.rodar(self.conn, self.agora)
        s = self._situacao("PS-1")
        self.assertEqual((s["codigo_ativo"], s["data_vigente"], s["embarcador_nome"], s["destinatario_doc"],
                          s["status_stokki"], s["regiao"], s["sensivel"]),
                         ("PS-1", "2026-11-12", "Emb X", self.DOC_PS1, "Waiting for Carrier", "Grande SP", 0))
        self.assertEqual((s["falta"], s["falta_ate"]), ("entrar em rascunho ou rota", "2026-11-11 22:30:00"))
        self.assertIn("campinas", self._situacao("PS-2")["regiao"].lower())
        self.assertEqual(self._situacao("PS-20")["regiao"], "")

    def test_sem_data_usa_o_motivo_atual(self):
        apurar.rodar(self.conn, self.agora)
        self.assertEqual(self._situacao("PS-7")["motivo"], ROTULOS_SEM_DATA["SEM_CADASTRO_NUCLEO"])
        self._executar("UPDATE vigia_stokki_abertos SET ultima_acao = 'aguardando_redespacho' WHERE codigo = 'PS-7'")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertEqual(self._situacao("PS-7")["motivo"], ROTULOS_SEM_DATA["AGUARDANDO_TRANSPORTADORA"])

    def test_mudanca_de_situacao_vai_para_o_historico(self):
        apurar.rodar(self.conn, datetime(2026, 11, 10, 9, 0))
        apurar.rodar(self.conn, datetime(2026, 11, 11, 22, 31))
        s, h = self._situacao("PS-1"), self._hist("PS-1")
        self.assertEqual((s["situacao"], s["marco"], s["desde"]), ("EM_RISCO", 2, "2026-11-11 22:31:00"))
        self.assertEqual([(i["situacao"], i["desde"], i["ate"]) for i in h],
                         [("NO_PRAZO", "2026-11-10 09:00:00", "2026-11-11 22:31:00")])

    def test_marco_diferente_tambem_vai_para_o_historico(self):
        apurar.rodar(self.conn, datetime(2026, 11, 11, 22, 31))
        self._parada("PS-1", self._rota("2026-11-12", motorista=None))
        self.conn.commit()
        apurar.rodar(self.conn, datetime(2026, 11, 12, 5, 31))
        self.assertEqual((self._situacao("PS-1")["situacao"], self._situacao("PS-1")["marco"]), ("EM_RISCO", 3))
        self.assertEqual([h["marco"] for h in self._hist("PS-1")], [2])

    def test_situacao_igual_nao_duplica_historico(self):
        apurar.rodar(self.conn, self.agora)
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertEqual(self._hist("PS-1"), [])
        s = self._situacao("PS-1")
        self.assertEqual((s["desde"], s["atualizado_em"]), ("2026-11-10 09:00:00", "2026-11-10 09:15:00"))

    def test_insucesso_na_data_fica_em_risco_ate_a_reentrega_entrar_em_rota(self):
        rota = self._rota("2026-11-12", iniciada="2026-11-12 06:00:00")
        self._parada("PS-1", rota)
        self._status("PS-1", "EM_ROTA")
        apurar.rodar(self.conn, datetime(2026, 11, 12, 13, 57))
        self.assertEqual((self._situacao("PS-1")["situacao"], self._data("PS-1")["data_vigente"]),
                         ("NO_PRAZO", "2026-11-12"))

        self._executar("UPDATE nucleo_paradas SET situacao = 'INSUCESSO', completed_at = '2026-11-12 14:00:00', "
                       "motivo_texto = 'Local fechado' WHERE codigo = 'PS-1'")
        self._status("PS-1", "INSUCESSO")
        apurar.rodar(self.conn, datetime(2026, 11, 12, 14, 12))
        vigente = self._data("PS-1")["data_vigente"]
        self.assertGreater(vigente, "2026-11-12")
        s = self._situacao("PS-1")
        self.assertEqual((s["situacao"], s["marco"], s["data_vigente"], s["motivo"]),
                         ("EM_RISCO", 5, vigente, "insucesso em 12/11: Local fechado, sem reentrega planejada"))
        self.assertEqual(s["falta"], f"entrar em rota de {vigente[8:]}/{vigente[5:7]}")

        # dia seguinte, reentrega criada mas ainda sem rota: segue em risco
        self._pedido("PS-1-R1", 101, criado="2026-11-13 08:00:00")
        self.conn.commit()
        apurar.rodar(self.conn, datetime(2026, 11, 13, 9, 12))
        self.assertEqual((self._situacao("PS-1")["situacao"], self._situacao("PS-1")["marco"]), ("EM_RISCO", 5))

        self._parada("PS-1-R1", self._rota(vigente))
        self.conn.commit()
        apurar.rodar(self.conn, datetime(2026, 11, 13, 9, 27))
        s = self._situacao("PS-1")
        self.assertEqual((s["situacao"], s["planejado_para"], s["data_vigente"]), ("NO_PRAZO", vigente, vigente))

    def test_situacao_guarda_o_ultimo_insucesso(self):
        self._parada("PS-1", self._rota("2026-11-10", iniciada="2026-11-10 06:00:00"), "INSUCESSO",
                     "2026-11-10 08:30:00")
        self._executar("UPDATE nucleo_paradas SET motivo_texto = 'Local fechado' WHERE codigo = 'PS-1'")
        self._status("PS-1", "INSUCESSO")
        apurar.rodar(self.conn, self.agora)
        self.assertEqual([(s["insucesso_em"], s["insucesso_motivo"]) for s in map(self._situacao, ("PS-1", "PS-2"))],
                         [("2026-11-10 08:30:00", "Local fechado"), (None, None)])

    def test_pausado_vira_sem_data_e_guarda_a_data(self):
        apurar.rodar(self.conn, self.agora)
        self._pausar("PS-1")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertEqual((self._situacao("PS-1")["situacao"], self._situacao("PS-1")["motivo"]),
                         ("SEM_DATA", "pausado pelo cliente"))
        self.assertEqual(self._data("PS-1")["data_vigente"], "2026-11-12")

    # ── desfecho ─────────────────────────────────────────────────────────

    def test_entregue_na_data_fecha_com_desfecho(self):
        apurar.rodar(self.conn, self.agora)
        self._entregar("PS-1", "2026-11-12 14:00:00")
        r = apurar.rodar(self.conn, datetime(2026, 11, 12, 14, 12))
        d = self._desfecho("PS-1")
        self.assertEqual((d["desfecho"], d["na_data_original"], d["na_data_vigente"]), ("ENTREGUE", 1, 1))
        self.assertEqual((d["entregue_em"], d["retroativa"], r["fechados"]), ("2026-11-12 14:00:00", 1, 1))
        self.assertIsNone(self._situacao("PS-1"))
        self.assertEqual((self._hist("PS-1")[-1]["situacao"], self._hist("PS-1")[-1]["ate"]),
                         ("NO_PRAZO", "2026-11-12 14:12:00"))
        self.assertIsNotNone(self._data("PS-1"))

    def test_entregue_atrasado(self):
        apurar.rodar(self.conn, self.agora)
        self._entregar("PS-1", "2026-11-13 09:00:00")
        apurar.rodar(self.conn, datetime(2026, 11, 13, 9, 12))
        self.assertEqual(self._desfecho("PS-1")["na_data_original"], 0)

    def test_entrega_parcial_fecha_como_entregue(self):
        apurar.rodar(self.conn, self.agora)
        self._entregar("PS-1", "2026-11-12 14:00:00", "PARCIAL")
        apurar.rodar(self.conn, datetime(2026, 11, 12, 14, 12))
        self.assertEqual(self._desfecho("PS-1")["desfecho"], "ENTREGUE")

    def test_vigente_corrigida_e_julgada_separada_da_original(self):
        apurar.rodar(self.conn, self.agora)
        datas.corrigir(self.conn, "PS-1", datetime(2026, 11, 13).date(), "combinado", "hugo", self.agora)
        self._entregar("PS-1", "2026-11-13 09:00:00")
        apurar.rodar(self.conn, datetime(2026, 11, 13, 9, 12))
        d = self._desfecho("PS-1")
        self.assertEqual((d["na_data_original"], d["na_data_vigente"]), (0, 1))

    def test_entregue_sem_parada_usa_a_hora_do_servico_e_depois_a_do_provedor(self):
        apurar.rodar(self.conn, self.agora)
        for codigo, sid in (("PS-1", 1), ("PS-2", 2)):
            self._executar("UPDATE nucleo_pedidos SET status = 'ENTREGUE', "
                           "atualizado_em_provedor = '2026-11-12 16:00:00' WHERE codigo = ?", codigo)
        # o servico que falhou antes nao empresta a hora dele
        for sid, status, em in ((1, "ENTREGUE", "2026-11-11 15:00:00"), (90, "INSUCESSO", "2026-11-12 17:00:00")):
            self._executar("INSERT INTO nucleo_servicos (vuupt_service_id, codigo, status, concluido_em) "
                           "VALUES (?, 'PS-1', ?, ?)", sid, status, em)
        apurar.rodar(self.conn, datetime(2026, 11, 12, 18, 12))
        self.assertEqual([(self._desfecho(c)["desfecho"], self._desfecho(c)["entregue_em"]) for c in ("PS-1", "PS-2")],
                         [("ENTREGUE", "2026-11-11 15:00:00"), ("ENTREGUE", "2026-11-12 16:00:00")])

    def test_cancelado_fecha_sem_contar_entrega(self):
        apurar.rodar(self.conn, self.agora)
        self._cancelar("PS-2")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        d = self._desfecho("PS-2")
        self.assertEqual((d["desfecho"], d["entregue_em"], d["na_data_original"], d["na_data_vigente"]),
                         ("CANCELADO", None, None, None))

    def test_retirada_fecha_como_retirado(self):
        apurar.rodar(self.conn, self.agora)
        self._status("PS-2", "RETIRADA")
        self._apagar_do_retrato("PS-2")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertEqual(self._desfecho("PS-2")["desfecho"], "RETIRADO")

    def test_sumiu_sem_evidencia_nao_fecha(self):
        apurar.rodar(self.conn, self.agora)
        self._apagar_do_retrato("PS-7")   # so existia no retrato
        self._envelhecer_retrato(horas=40)
        r = apurar.rodar(self.conn, self.agora + timedelta(hours=40))
        self.assertIsNotNone(self._situacao("PS-7"))
        self.assertIsNone(self._desfecho("PS-7"))
        self.assertEqual(r["sem_evidencia"], 1)

    def test_so_do_retrato_fecha_como_sem_registro_com_retrato_bom(self):
        apurar.rodar(self.conn, self.agora)
        self._apagar_do_retrato("PS-7")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self.assertEqual(self._desfecho("PS-7")["desfecho"], "SEM_REGISTRO")

    def test_insucesso_fechado_na_stokki_fecha_sem_registro_so_com_retrato_bom(self):
        apurar.rodar(self.conn, self.agora)
        self._status("PS-1", "INSUCESSO")
        self._apagar_do_retrato("PS-1")
        depois = self.agora + timedelta(minutes=15)
        with mock.patch.object(fatos, "retrato_ok", return_value=False):
            r = apurar.rodar(self.conn, depois)
        self.assertEqual((r["sem_evidencia"], self._desfecho("PS-1")), (1, None))
        self.assertIsNotNone(self._situacao("PS-1"))
        r = apurar.rodar(self.conn, depois)
        self.assertEqual((r["sem_evidencia"], self._desfecho("PS-1")["desfecho"]), (0, "SEM_REGISTRO"))

    def test_pedido_que_volta_a_abrir_perde_o_desfecho(self):
        apurar.rodar(self.conn, self.agora)
        self._status("PS-1", "INSUCESSO")
        self._apagar_do_retrato("PS-1")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        self._reentrega("PS-1")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=30))
        self.assertIsNone(self._desfecho("PS-1"))
        self.assertEqual(self._situacao("PS-1")["codigo_ativo"], "PS-1-R1")

    def test_reentrega_entregue_fecha_mesmo_com_a_stokki_listando(self):
        apurar.rodar(self.conn, self.agora)
        self._reentrega("PS-1")
        self._entregar("PS-1-R1", "2026-11-12 11:00:00")
        r = apurar.rodar(self.conn, datetime(2026, 11, 12, 11, 12))
        d = self._desfecho("PS-1")
        self.assertEqual((d["desfecho"], d["entregue_em"], d["na_data_original"], d["na_data_vigente"]),
                         ("ENTREGUE", "2026-11-12 11:00:00", 1, 1))
        self.assertIsNone(self._situacao("PS-1"))
        self.assertEqual([h["situacao"] for h in self._hist("PS-1")], ["NO_PRAZO"])
        self.assertEqual((r["total"], r["fechados"]), (2, 1))
        r = apurar.rodar(self.conn, datetime(2026, 11, 13, 9, 0))   # a Stokki ainda lista: continua fechada
        self.assertEqual((r["fechados"], self._situacao("PS-1"), self._desfecho("PS-1")["desfecho"]),
                         (0, None, "ENTREGUE"))

    def test_base_ja_terminada_na_primeira_visao_e_ignorada(self):
        self._reentrega("PS-1")
        self._entregar("PS-1-R1", "2026-11-10 08:30:00")
        r = apurar.rodar(self.conn, self.agora)
        self.assertEqual((r["total"], self._data("PS-1"), self._situacao("PS-1"), self._desfecho("PS-1")),
                         (2, None, None, None))

    def test_parcial_com_resto_reaberto_continua_aberta(self):
        apurar.rodar(self.conn, self.agora)
        self._entregar("PS-1", "2026-11-10 10:00:00", "PARCIAL")
        self._pedido("PS-1-R1", 101, criado="2026-11-10 10:05:00")
        self.conn.commit()
        apurar.rodar(self.conn, datetime(2026, 11, 10, 10, 12))
        self.assertIsNone(self._desfecho("PS-1"))
        s = self._situacao("PS-1")
        self.assertEqual((s["codigo_ativo"], s["situacao"]), ("PS-1-R1", "NO_PRAZO"))

    def _fechar_com(self, original, reentrega):
        apurar.rodar(self.conn, self.agora)
        self._reentrega("PS-1")
        self._status("PS-1", original)
        self._status("PS-1-R1", reentrega)
        self._apagar_do_retrato("PS-1")
        apurar.rodar(self.conn, self.agora + timedelta(minutes=15))
        return self._desfecho("PS-1")["desfecho"]

    def test_reentrega_cancelada_fecha_como_cancelado(self):
        self.assertEqual(self._fechar_com("INSUCESSO", "CANCELADO"), "CANCELADO")

    def test_original_cancelado_nao_rotula_a_reentrega(self):
        self.assertEqual(self._fechar_com("CANCELADO", "INSUCESSO"), "SEM_REGISTRO")

    # ── cliente sensivel ─────────────────────────────────────────────────

    def test_cliente_sensivel_marca_a_linha(self):
        sensiveis.marcar(self.conn, "DESTINATARIO", self.DOC_PS1, "X", "m", "hugo")
        apurar.rodar(self.conn, self.agora)
        self.assertEqual((self._situacao("PS-1")["sensivel"], self._situacao("PS-2")["sensivel"]), (1, 0))

    def _sugestoes(self):
        return {(s["tipo"], s["sinal"], s["documento"], s["codigo"]) for s in sensiveis.listar_sugestoes(self.conn)}

    def test_reentrega_gera_sugestao_de_sensivel(self):
        self._reentrega("PS-1")
        apurar.rodar(self.conn, self.agora)
        self.assertEqual(sensiveis.listar_sugestoes(self.conn)[0]["sinal"], "SEGUNDA_TENTATIVA")

    def test_chamado_e_hora_marcada_geram_sugestao(self):
        self._executar("INSERT INTO portal_chamados (cnpj_embarcador, pedido_ref, status) "
                       "VALUES ('11222333000144', 'PS-1', 'ABERTO')")
        self._executar("INSERT INTO agendamentos_pedido (pedido, status, data_agendada, horario_inicio_agendado) "
                       "VALUES ('PS-2', 'RESPONDIDO', '20/11/2026', '08:00')")
        apurar.rodar(self.conn, self.agora)
        self.assertEqual(self._sugestoes(), {("EMBARCADOR", "CHAMADO", "11222333000144", "PS-1"),
                                             ("DESTINATARIO", "JANELA", "99888777000166", "PS-2")})

    def test_sem_documento_nao_sugere(self):
        self._executar("UPDATE nucleo_pedidos SET destinatario_codigo = NULL")
        self._reentrega("PS-1")
        self._executar("UPDATE nucleo_pedidos SET destinatario_codigo = NULL")
        with mock.patch.object(sensiveis, "sugerir") as sugerir:
            apurar.rodar(self.conn, self.agora)
        sugerir.assert_not_called()

    # ── rodada ───────────────────────────────────────────────────────────

    def test_resumo_nao_grava(self):
        self._reentrega("PS-1")
        r = apurar.rodar(self.conn, self.agora, gravar=False)
        self.assertEqual((r["total"], r["novos"], r["por_situacao"]), (3, 3, {"NO_PRAZO": 2, "SEM_DATA": 1}))
        self.assertEqual(set(self._contagens().values()), {0})

    def test_resumo_conta_o_que_fecharia_e_usa_a_data_guardada(self):
        apurar.rodar(self.conn, self.agora)
        datas.corrigir(self.conn, "PS-1", datetime(2026, 11, 9).date(), "combinado", "hugo", self.agora)
        self._cancelar("PS-2")
        antes = self._contagens()
        r = apurar.rodar(self.conn, self.agora + timedelta(minutes=15), gravar=False)
        self.assertEqual((r["fechados"], r["novos"], r["por_situacao"]), (1, 0, {"ATRASADO": 1, "SEM_DATA": 1}))
        self.assertEqual(self._contagens(), antes)
        self.assertEqual(self._situacao("PS-1")["situacao"], "NO_PRAZO")

    def test_erro_num_pedido_nao_derruba_a_rodada(self):
        original = apurar.classificar

        def falha(f, agora):
            if f.sem_data_rotulo:   # so o PS-7
                raise RuntimeError("bug")
            return original(f, agora)

        with mock.patch.object(apurar, "classificar", side_effect=falha), \
                self.assertLogs("agente_logistica.apurar", "ERROR") as log:
            r = apurar.rodar(self.conn, self.agora)
        self.assertEqual((r["erros"], r["total"]), (1, 3))
        self.assertIn("PS-7", log.output[0])
        self.assertIsNotNone(self._situacao("PS-1"))
        self.assertIsNone(self._situacao("PS-7"))
        self.assertFalse(self.conn.in_transaction)

    def test_erro_na_sugestao_nao_desfaz_a_situacao(self):
        self._reentrega("PS-1")
        with mock.patch.object(sensiveis, "sugerir", side_effect=RuntimeError("bug")), \
                self.assertLogs("agente_logistica.apurar", "ERROR") as log:
            r = apurar.rodar(self.conn, self.agora)
        self.assertEqual((r["erros"], r["por_situacao"], r["novos"]), (1, {"NO_PRAZO": 2, "SEM_DATA": 1}, 3))
        self.assertEqual(self._situacao("PS-1")["situacao"], "NO_PRAZO")
        self.assertIn("PS-1", log.output[0])
        self.assertNotIn("fica como estava", log.output[0])

    def _main_com(self, total, erros):
        resumo = {"total": total, "por_situacao": {}, "fechados": 0, "retrato_ok": True, "novos": 0,
                  "sem_evidencia": 0, "erros": erros}
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}), \
                mock.patch.object(apurar, "_carregar_config", return_value=None), \
                mock.patch.object(banco, "conectar"), mock.patch.object(apurar, "rodar", return_value=resumo), \
                self.assertLogs("agente_logistica.apurar", "INFO") as log:
            try:
                apurar.main([])
                codigo = 0
            except SystemExit as e:
                codigo = e.code
        return codigo, [r.getMessage() for r in log.records if r.levelname == "ERROR"]

    def test_codigo_de_saida(self):
        self.assertEqual(self._main_com(3, 0), (0, []))
        self.assertEqual(self._main_com(0, 0), (0, []))
        codigo, erros = self._main_com(3, 1)
        self.assertEqual((codigo, len(erros)), (0, 1))
        self.assertIn("1", erros[0])
        self.assertEqual(self._main_com(3, 3)[0], 1)
        self.assertEqual(self._main_com(3, 4)[0], 1)   # todos + um erro de fechamento

    def test_chave_desligada_nao_roda(self):
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}), \
                mock.patch.object(apurar, "_carregar_config", return_value={"agente_logistica": {"apurar": False}}), \
                mock.patch.object(apurar, "rodar") as r, self.assertLogs("agente_logistica.apurar", "INFO") as log:
            apurar.main([])
        r.assert_not_called()
        self.assertIn("desligad", log.output[0])

    def test_sem_config_vale_o_padrao_ligado(self):
        resumo = {"total": 0, "por_situacao": {}, "fechados": 0, "retrato_ok": True, "novos": 0,
                  "sem_evidencia": 0, "erros": 0}
        with mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"}), \
                mock.patch.object(apurar, "_carregar_config", return_value=None), \
                mock.patch.object(banco, "conectar"), \
                mock.patch.object(apurar, "rodar", return_value=resumo) as r, \
                self.assertLogs("agente_logistica.apurar", "INFO"):
            apurar.main(["--resumo"])
        self.assertIs(r.call_args.kwargs["gravar"], False)


if __name__ == "__main__":
    unittest.main()

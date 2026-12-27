# -*- coding: utf-8 -*-
"""
Testes da leitura dos fatos por pedido-base, num banco temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_fatos -v
"""
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import pedidos_dedicados
from agente_logistica import fatos
from nucleo import banco as nucleo_banco
from regras import alteracoes_entrega
from roteirizacao import registro_dia_fixo
from vigia import banco as vigia_banco
from vigia.vigiar import coletar_fatos

AGORA = datetime(2026, 11, 11, 10, 0)   # quarta
ONTEM, HOJE, AMANHA = "2026-11-10", "2026-11-11", "2026-11-12"

AGENDAMENTOS = """
CREATE TABLE agendamentos_pedido (id INTEGER PRIMARY KEY AUTOINCREMENT, pedido TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL, data_agendada TEXT, horario_inicio_agendado TEXT, solicitado_em TEXT,
    enviado_em TEXT, respondido_em TEXT);
"""
RASCUNHOS = """
CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, data_alvo TEXT, lote_id TEXT, nome TEXT,
    status TEXT, criado_em TEXT);
CREATE TABLE rascunhos_parada (rascunho_id INTEGER, service_id INTEGER);
"""
AREA = """
CREATE TABLE pedidos_area_notificada (service_id INTEGER PRIMARY KEY, tipo TEXT NOT NULL,
    notificado_em TEXT NOT NULL, codigo TEXT);
"""
CHAMADOS = """
CREATE TABLE portal_chamados (id INTEGER PRIMARY KEY AUTOINCREMENT, cnpj_embarcador TEXT NOT NULL,
    pedido_ref TEXT, status TEXT NOT NULL, tipo TEXT NOT NULL DEFAULT 'CLIENTE');
"""
PAUSADOS = """
CREATE TABLE pedidos_pausados_cliente (id INTEGER PRIMARY KEY, codigo TEXT NOT NULL, pausado_em TEXT NOT NULL,
    retomado_em TEXT, fim TEXT);
"""


class _CatalogoFalso:
    def resolver_por_endereco(self, endereco):
        return "ponto" if "Hengles" in endereco else None


class TestFatos(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agora = AGORA
        self.db = Path(tmp.name) / "t.db"
        self.conn = nucleo_banco.conectar(self.db)
        self.addCleanup(self.conn.close)
        vigia_banco.garantir_esquema(self.conn)
        registro_dia_fixo.conectar(self.db).close()
        self.conn.executescript(AGENDAMENTOS)

        self._pedido("PS-1", 1, "INSUCESSO", criado="2026-11-05 09:00:00")
        self._pedido("PS-1-R1", 101, criado="2026-11-10 09:00:00")
        self._pedido("PS-2, PS-3", 2)
        self._pedido("PS-4", 4, agendamento="2026-11-12 08:00:00")
        self._origem("PS-4", "2026-11-10", "AUTOMATICO", "2026-11-09 09:00:00")
        self._origem("PS-4", "2026-11-12", "AUTOMATICO", "2026-11-10 22:00:00")
        self._pedido("PS-5", 5, agendamento="2026-11-20 08:00:00")
        self._pedido("PS-6", 6)
        self.conn.execute("INSERT INTO agendamentos_pedido (pedido, status, data_agendada, horario_inicio_agendado) "
                          "VALUES ('PS-6', 'RESPONDIDO', '20/11/2026', '08:00')")
        self._pedido("PS-8", 8)
        self._pedido("PS-9", 9)
        self._pedido("PS-10", 10)
        self._pedido("PS-11", 11, "EM_ROTA")
        self._parada("PS-11", self._rota(AMANHA, iniciada="2026-11-11 09:00:00"))
        self._pedido("PS-12", 12)
        self._parada("PS-12", self._rota(AMANHA, status="CANCELADA"))
        self.conn.commit()
        self._listar([
            {"codigo": c, "status_stokki": "Waiting for Carrier", "embarcador": "EMB X"}
            for c in ("PS-1", "PS-2", "PS-3", "PS-4", "PS-5", "PS-6", "PS-11", "PS-12")
        ] + [
            {"codigo": "PS-7", "status_stokki": "Open", "embarcador": "EMB X", "acao": "aguardando_redespacho"},
            {"codigo": "PS-8", "status_stokki": "On hold", "embarcador": "EMB X"},
            {"codigo": "PS-9", "status_stokki": "On hold", "embarcador": "PADRAO PURO LTDA"},
        ])

    def _listar(self, itens):
        vigia_banco.registrar_listagem_stokki(itens, completa=True, agora=datetime(2026, 11, 11, 5, 0), conn=self.conn)

    def _pedido(self, codigo, sid, status="ABERTO", criado="2026-11-09 09:00:00", agendamento=None, **campos):
        dados = {"codigo": codigo, "vuupt_service_id": sid, "status": status, "criado_em_provedor": criado,
                 "agendamento_inicio": agendamento, "fluxo": "ENTREGA", "remetente_nome": "Emb X",
                 "remetente_codigo": "11222333000144", "destinatario_nome": "Mercado Y",
                 "destinatario_codigo": "01.234.567/0001-89", "endereco": "Rua A, 10, Sao Paulo - SP", **campos}
        self.conn.execute(f"INSERT INTO nucleo_pedidos ({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                          tuple(dados.values()))

    def _origem(self, codigo, data, origem, gravado_em):
        self.conn.execute("INSERT INTO agendamentos_origem (codigo, service_id, data, origem, gravado_em) "
                          "VALUES (?, 0, ?, ?, ?)", (codigo, data, origem, gravado_em))

    def _rota(self, data, status="PLANEJADA", motorista="Joao", iniciada=None):
        return self.conn.execute("INSERT INTO nucleo_rotas (data_rota, status, motorista_nome, iniciada_em) "
                                 "VALUES (?, ?, ?, ?)", (data, status, motorista, iniciada)).lastrowid

    def _parada(self, codigo, rota_id, situacao="PENDENTE", concluida=None, motivo=None):
        self.conn.execute("INSERT INTO nucleo_paradas (rota_id, ordem, codigo, situacao, completed_at, motivo_texto) "
                          "VALUES (?, 1, ?, ?, ?, ?)", (rota_id, codigo, situacao, concluida, motivo))

    def _vigia(self, codigo, estado, motivo=None, vencido=0):
        self.conn.execute("INSERT INTO vigia_pedidos (codigo, estado, motivo, desde, vencido, visto_em) "
                          "VALUES (?, ?, ?, '2026-11-11 05:00:00', ?, '2026-11-11 05:00:00')",
                          (codigo, estado, motivo, vencido))

    def _rascunho(self, data, *service_ids):
        self.conn.executescript(RASCUNHOS)
        self.conn.execute("INSERT INTO rascunhos_rota VALUES (1, ?, 'L1', 'Rota A', 'RASCUNHO', '2026-11-11 08:00:00')",
                          (data,))
        self.conn.executemany("INSERT INTO rascunhos_parada VALUES (1, ?)", [(i,) for i in service_ids])

    def _por_base(self, ajustes=None):
        return {f["codigo_base"]: f for f in fatos.coletar(self.conn, self.agora, ajustes_cliente=ajustes or {},
                                                          catalogo=_CatalogoFalso())}

    def _rota_do_fato(self, f):
        return (f["planejado_para"], f["rota_enviada"], f["rota_tem_motorista"], f["rota_iniciada"])

    # ── agrupamento por pedido-base ──────────────────────────────────────

    def test_reentrega_cai_na_linha_do_original(self):
        f = self._por_base()["PS-1"]
        self.assertEqual((f["codigo_ativo"], f["tentativa"]), ("PS-1-R1", 1))
        self.assertEqual(sorted(f["codigos"]), ["PS-1", "PS-1-R1"])
        self.assertEqual(f["service_id"], 101)
        self.assertNotIn("PS-1-R1", self._por_base())

    def test_coleta_e_lancamento_manual_nao_sao_pedido_acompanhado(self):
        coleta = "COLETA QUATRO ESTRELAS 11-11-2026"   # servico que a Fresh cria na rota, sem pedido na Stokki
        self._pedido(coleta, 60, "EM_ROTA")
        self._parada(coleta, self._rota(HOJE, iniciada="2026-11-11 08:00:00"))
        self._pedido("coleta avulsa 7", 61)
        self._pedido("LANC-CRISTIANO-031126-PS42982-R1", 62, "EM_ROTA")   # lancamento manual, mesmo citando um pedido
        self._pedido("LANC-R1-111226-01", 63, "INSUCESSO")
        self.conn.commit()
        bases = self._por_base()
        self.assertEqual([b for b in bases if not b.startswith("PS-")], [])
        self.assertIn("PS-11", bases)

    def test_codigo_combinado_vira_duas_linhas(self):
        self.assertLessEqual({"PS-2", "PS-3"}, set(self._por_base()))

    # ── entrada e cadastro ───────────────────────────────────────────────

    def test_entrada_e_a_mais_antiga_da_base(self):
        f = self._por_base()["PS-1"]
        self.assertEqual((f["entrada_em"], f["entrada_fonte"]), (datetime(2026, 11, 5, 9, 0), "NUCLEO"))

    def test_entrada_do_retrato_quando_viu_antes(self):
        self.conn.execute("UPDATE vigia_stokki_abertos SET primeira_vez_em = '2026-11-06 07:00:00' WHERE codigo = 'PS-5'")
        f = self._por_base()["PS-5"]
        self.assertEqual((f["entrada_em"], f["entrada_fonte"]), (datetime(2026, 11, 6, 7, 0), "RETRATO_STOKKI"))

    def test_texto_nulo_sai_vazio(self):
        self._pedido("PS-20", 20, endereco=None, remetente_nome=None, remetente_codigo=None,
                     destinatario_nome=None, destinatario_codigo=None)
        f = self._por_base()["PS-20"]
        self.assertEqual([f[c] for c in ("endereco", "embarcador_nome", "embarcador_doc", "destinatario_nome",
                                         "destinatario_doc")], [""] * 5)

    def test_redespacho_e_dias_do_cliente(self):
        self._pedido("PS-20", 20, endereco="Est. Francisco Hengles, 591")
        por_base = self._por_base({"01234567000189": {"dias_semana": "1,3"}})
        self.assertTrue(por_base["PS-20"]["redespacho"])
        self.assertFalse(por_base["PS-5"]["redespacho"])
        self.assertEqual(por_base["PS-5"]["dias_cliente"], [1, 3])

    def test_catalogo_que_nao_carrega_vira_sem_redespacho(self):   # banco sem a tabela transportadoras
        with self.assertLogs("agente_logistica.fatos", "WARNING"):
            lista = fatos.coletar(self.conn, self.agora, ajustes_cliente={})
        self.assertFalse(any(f["redespacho"] for f in lista))

    # ── data do cliente ──────────────────────────────────────────────────

    def test_data_empurrada_pelo_sistema_nao_e_do_cliente(self):
        f = self._por_base()["PS-4"]
        self.assertEqual((f["data_cliente"], f["primeira_gravada"]), (None, date(2026, 11, 10)))

    def test_data_sem_linha_de_origem_e_do_cliente(self):
        self.assertEqual(self._por_base()["PS-5"]["data_cliente"], date(2026, 11, 20))

    def test_agendamento_respondido_com_hora(self):
        f = self._por_base()["PS-6"]
        self.assertEqual((f["data_cliente"], f["hora_marcada_cliente"]), (date(2026, 11, 20), True))

    def test_data_do_dedicado_vale_mesmo_gravada_pelo_sistema(self):
        self._dedicar("PS-4")
        self.assertEqual(self._por_base()["PS-4"]["data_cliente"], date(2026, 11, 12))

    # ── sem data ─────────────────────────────────────────────────────────

    def _dedicar(self, codigo):
        c = pedidos_dedicados.conectar(self.db)
        try:
            pedidos_dedicados.marcar(c, [{"codigo_pedido": codigo}], 100.0, "teste")
        finally:
            c.close()

    def test_so_no_retrato_da_stokki(self):
        f = self._por_base()["PS-7"]
        self.assertEqual((f["sem_data_motivo"], f["entrada_fonte"], f["endereco"]),
                         ("AGUARDANDO_TRANSPORTADORA", "RETRATO_STOKKI", ""))
        self.assertEqual(f["embarcador_nome"], "EMB X")

    def test_so_no_retrato_sem_acao_de_transportadora(self):
        self.conn.execute("UPDATE vigia_stokki_abertos SET ultima_acao = 'erro' WHERE codigo = 'PS-7'")
        self.assertEqual(self._por_base()["PS-7"]["sem_data_motivo"], "SEM_CADASTRO_NUCLEO")

    def test_retirada_vem_do_estado_do_vigia(self):
        self._vigia("PS-7", "AGUARDANDO_RETIRADA", "retirada no galpao")
        f = self._por_base()["PS-7"]
        self.assertEqual((f["sem_data_motivo"], f["vigia_estado"], f["vigia_vencido"], f["vigia_motivo"]),
                         ("RETIRADA", "AGUARDANDO_RETIRADA", False, "retirada no galpao"))

    def test_area_nao_atendida_por_id_ou_codigo(self):
        self.conn.executescript(AREA)
        self.conn.execute("INSERT INTO pedidos_area_notificada VALUES (8, 'fora_sp', '2026-11-10 09:00:00', NULL)")
        self.conn.execute("INSERT INTO pedidos_area_notificada VALUES (-77, 'fora_sp', '2026-11-10 09:00:00', 'PS-9')")
        por_base = self._por_base()
        self.assertEqual({b: por_base[b]["sem_data_motivo"] for b in ("PS-8", "PS-9", "PS-10")},
                         {"PS-8": "AREA_NAO_ATENDIDA", "PS-9": "AREA_NAO_ATENDIDA", "PS-10": None})

    def test_dedicado_sem_data(self):
        self._dedicar("PS-10")
        self.assertEqual(self._por_base()["PS-10"]["sem_data_motivo"], "DEDICADO_SEM_DATA")

    def test_agendamento_pendente(self):
        self.conn.execute("INSERT INTO agendamentos_pedido (pedido, status) VALUES ('PS-10', 'PENDENTE')")
        self.assertEqual(self._por_base()["PS-10"]["sem_data_motivo"], "AGUARDANDO_DATA_CLIENTE")

    # ── Stokki ───────────────────────────────────────────────────────────

    def test_em_espera_respeita_a_excecao_do_embarcador(self):
        self.assertTrue(self._por_base()["PS-8"]["em_espera"])
        self.assertFalse(self._por_base()["PS-9"]["em_espera"])
        self.assertEqual(self._por_base()["PS-9"]["status_stokki"], "On hold")

    def test_ausente_do_retrato_e_desconhecida_e_nao_pronta(self):
        f = self._por_base()["PS-10"]
        self.assertEqual((f["stokki_desconhecida"], f["em_espera"]), (True, False))

    def test_retrato_velho(self):
        self.assertTrue(fatos.retrato_ok(self.conn, self.agora))
        self.assertFalse(fatos.retrato_ok(self.conn, self.agora + timedelta(hours=31)))

    # ── rota e insucesso ─────────────────────────────────────────────────

    def test_rota_viva_com_motorista_e_iniciada(self):
        self.assertEqual(self._rota_do_fato(self._por_base()["PS-11"]), (date(2026, 11, 12), True, True, True))

    def test_rota_cancelada_nao_conta(self):
        self.assertFalse(self._por_base()["PS-12"]["rota_enviada"])

    def test_parada_tirada_da_rota_nao_conta(self):
        self._parada("PS-10", self._rota(AMANHA), "CANCELADA")
        self.assertEqual(self._rota_do_fato(self._por_base()["PS-10"]), (None, False, False, False))

    def test_vale_a_rota_mais_recente_e_concluida_conta(self):
        self._parada("PS-10", self._rota(HOJE, status="CONCLUIDA", iniciada="2026-11-11 06:00:00"), "ENTREGUE")
        self._parada("PS-10", self._rota(ONTEM, motorista=None))
        self.assertEqual(self._rota_do_fato(self._por_base()["PS-10"]), (date(2026, 11, 11), True, True, True))

    def test_rota_de_dia_passado_nao_segura_o_pedido(self):
        self._parada("PS-10", self._rota(ONTEM, iniciada="2026-11-10 06:00:00"))
        self.assertEqual(self._rota_do_fato(self._por_base()["PS-10"]), (None, False, False, False))

    def test_rota_de_dia_passado_com_rascunho_novo(self):
        self._parada("PS-10", self._rota(ONTEM, iniciada="2026-11-10 06:00:00"))
        self._rascunho(AMANHA, 10)
        self.assertEqual(self._rota_do_fato(self._por_base()["PS-10"]), (date(2026, 11, 12), False, False, False))

    def _servico(self, sid, codigo, concluido, motivo_id=None):
        self.conn.execute("INSERT INTO nucleo_servicos (vuupt_service_id, codigo, status, concluido_em, failed_reason_id) "
                          "VALUES (?, ?, 'INSUCESSO', ?, ?)", (sid, codigo, concluido, motivo_id))

    def test_insucesso_fora_de_rota_vem_do_servico(self):
        self._servico(1, "PS-1", "2026-11-10 15:00:00", 5431)
        f = self._por_base()["PS-1"]
        self.assertEqual((f["insucesso_em"], f["insucesso_motivo"]), (datetime(2026, 11, 10, 15, 0), None))
        self.conn.execute("CREATE TABLE motivos_ocorrencia (id INTEGER PRIMARY KEY, vuupt_failed_reason_id INTEGER, "
                          "motivo_texto TEXT)")
        self.conn.execute("INSERT INTO motivos_ocorrencia VALUES (1, 5431, 'Local fechado')")
        self.assertEqual(self._por_base()["PS-1"]["insucesso_motivo"], "Local fechado")

    def test_servico_excluido_nao_gera_insucesso(self):
        self._servico(1, "PS-1", "2026-11-10 15:00:00")
        self.conn.execute("UPDATE nucleo_servicos SET excluido_em = '2026-11-10 16:00:00'")
        self.assertIsNone(self._por_base()["PS-1"]["insucesso_em"])

    def test_vale_o_insucesso_mais_recente_entre_parada_e_servico(self):
        self._parada("PS-1", self._rota(ONTEM), "INSUCESSO", "2026-11-10 15:00:00", "Cliente ausente")
        self._servico(1, "PS-1", "2026-11-09 15:00:00")
        f = self._por_base()["PS-1"]
        self.assertEqual((f["insucesso_em"], f["insucesso_motivo"]), (datetime(2026, 11, 10, 15, 0), "Cliente ausente"))
        self._servico(101, "PS-1-R1", "2026-11-11 08:00:00")
        f = self._por_base()["PS-1"]
        self.assertEqual((f["insucesso_em"], f["insucesso_motivo"]), (datetime(2026, 11, 11, 8, 0), None))

    def test_servico_da_propria_parada_nao_troca_a_hora_do_aparelho(self):
        # rota operada pelo app: a Vuupt recebe a copia minutos depois e grava essa hora no servico
        self._parada("PS-1", self._rota(ONTEM), "INSUCESSO", "2026-11-10 15:00:00", "Cliente ausente")
        self.conn.execute("UPDATE nucleo_paradas SET service_id = 1 WHERE codigo = 'PS-1'")
        self._servico(1, "PS-1", "2026-11-10 15:07:00")
        f = self._por_base()["PS-1"]
        self.assertEqual((f["insucesso_em"], f["insucesso_motivo"]), (datetime(2026, 11, 10, 15, 0), "Cliente ausente"))

    def test_insucesso_de_hoje_precisa_de_rota_nova(self):
        self._parada("PS-1-R1", self._rota(HOJE, iniciada="2026-11-11 06:00:00"), "INSUCESSO",
                     "2026-11-11 09:30:00", "Cliente ausente")
        f = self._por_base()["PS-1"]
        self.assertEqual(self._rota_do_fato(f), (None, False, False, False))
        self.assertEqual((f["insucesso_em"], f["insucesso_motivo"]),
                         (datetime(2026, 11, 11, 9, 30), "Cliente ausente"))

    def test_insucesso_de_ontem_com_reentrega_em_rota_de_amanha(self):
        self._parada("PS-1", self._rota(ONTEM, iniciada="2026-11-10 06:00:00"), "INSUCESSO",
                     "2026-11-10 15:00:00", "Cliente ausente")
        self._parada("PS-1-R1", self._rota(AMANHA))
        f = self._por_base()["PS-1"]
        self.assertEqual(self._rota_do_fato(f), (date(2026, 11, 12), True, True, False))
        self.assertEqual(f["insucesso_em"], datetime(2026, 11, 10, 15, 0))

    def test_planejado_para_e_o_menor_entre_rascunho_e_rota(self):
        self._rascunho(HOJE, 10, 11)
        por_base = self._por_base()
        self.assertEqual(self._rota_do_fato(por_base["PS-10"]), (date(2026, 11, 11), False, False, False))
        self.assertEqual(por_base["PS-11"]["planejado_para"], date(2026, 11, 11))

    # ── portal ───────────────────────────────────────────────────────────

    def test_tabela_ausente_nao_derruba(self):
        f = self._por_base()["PS-5"]
        self.assertFalse(f["pausado"])
        self.assertIsNone(f["alteracao_endereco_id"])

    def test_banco_sem_agendamentos_origem(self):
        self.conn.execute("DROP TABLE agendamentos_origem")
        f = self._por_base()["PS-5"]
        self.assertEqual((f["data_cliente"], f["primeira_gravada"]), (date(2026, 11, 20), None))

    def test_pausa_aberta_e_retomada(self):
        self.conn.executescript(PAUSADOS)
        self.conn.executemany("INSERT INTO pedidos_pausados_cliente (codigo, pausado_em, retomado_em) VALUES (?, ?, ?)", [
            ("PS-1", "2026-11-05 10:00:00", "2026-11-06 10:00:00"), ("PS-1", "2026-11-10 10:00:00", None),
            ("PS-5", "2026-11-05 10:00:00", "2026-11-07 10:00:00"), ("PS-5", "2026-11-04 10:00:00", "2026-11-05 08:00:00")])
        por_base = self._por_base()
        self.assertEqual((por_base["PS-1"]["pausado"], por_base["PS-1"]["retomado_em"]), (True, None))
        self.assertEqual((por_base["PS-5"]["pausado"], por_base["PS-5"]["retomado_em"]),
                         (False, datetime(2026, 11, 7, 10, 0)))

    def test_ultima_alteracao_aplicada(self):
        alteracoes_entrega.garantir_tabela(self.conn)
        self.conn.executemany("INSERT INTO alteracoes_entrega_portal (criado_em, codigo_base, status, endereco_json) "
                              "VALUES (?, 'PS-5', ?, '{}')", [
            ("2026-11-09 10:00:00", "APLICADA"), ("2026-11-10 10:00:00", "APLICADA"), ("2026-11-11 08:00:00", "FALHOU")])
        f = self._por_base()["PS-5"]
        self.assertEqual((f["alteracao_endereco_id"], f["alteracao_endereco_em"]), (2, datetime(2026, 11, 10, 10, 0)))

    def test_alteracao_so_de_data_nao_e_de_endereco(self):
        alteracoes_entrega.garantir_tabela(self.conn)
        self.conn.execute("INSERT INTO alteracoes_entrega_portal (criado_em, codigo_base, status) "
                          "VALUES ('2026-11-10 10:00:00', 'PS-5', 'APLICADA')")
        f = self._por_base()["PS-5"]
        self.assertEqual((f["alteracao_endereco_id"], f["alteracao_endereco_em"]), (None, None))

    def test_chamado_so_do_proprio_embarcador(self):
        self.conn.executescript(CHAMADOS)
        self._pedido("PS-20", 20, remetente_codigo="1234567000189")
        self.conn.executemany("INSERT INTO portal_chamados (cnpj_embarcador, pedido_ref, status) VALUES (?, ?, 'ABERTO')", [
            ("11.222.333/0001-44", "PS-1"), ("99888777000166", "PS-1"),   # o do outro CNPJ e mais novo
            ("99888777000166", "PS-5"), ("01234567000189", "PS-20"), ("11222333000144", "PS-7")])
        por_base = self._por_base()
        self.assertEqual([por_base[b]["chamado_cnpj"] for b in ("PS-1", "PS-5", "PS-20", "PS-7")],
                         ["11.222.333/0001-44", None, "01234567000189", None])

    def test_chamados_sem_a_coluna_tipo(self):
        self.conn.executescript(CHAMADOS.replace(", tipo TEXT NOT NULL DEFAULT 'CLIENTE'", ""))
        self.conn.execute("INSERT INTO portal_chamados (cnpj_embarcador, pedido_ref, status) "
                          "VALUES ('11222333000144', 'PS-1', 'ABERTO')")
        self.assertEqual(self._por_base()["PS-1"]["chamado_cnpj"], "11222333000144")

    def test_pedido_que_some_no_meio_da_rodada_e_pulado(self):
        def coletar_e_apagar(conn, hoje):
            lista = coletar_fatos(conn, hoje)
            conn.execute("DELETE FROM vigia_stokki_abertos WHERE codigo = 'PS-7'")
            return lista
        with mock.patch.object(fatos, "coletar_fatos", coletar_e_apagar), \
                self.assertLogs("agente_logistica.fatos", "WARNING"):
            por_base = self._por_base()
        self.assertNotIn("PS-7", por_base)
        self.assertIn("PS-5", por_base)

    def test_chamado_aberto_do_cliente(self):
        self.conn.executescript(CHAMADOS)
        self.conn.executemany("INSERT INTO portal_chamados (cnpj_embarcador, pedido_ref, status, tipo) VALUES (?, ?, ?, ?)", [
            ("11222333000144", "#PS-1-R1", "ABERTO", "CLIENTE"), ("11222333000144", "PS-5", "RESOLVIDO", "CLIENTE"),
            ("", "PS-6", "ABERTO", "MOTORISTA")])
        por_base = self._por_base()
        self.assertEqual([por_base[b]["chamado_cnpj"] for b in ("PS-1", "PS-5", "PS-6")],
                         ["11222333000144", None, None])


if __name__ == "__main__":
    unittest.main()

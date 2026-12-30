# -*- coding: utf-8 -*-
"""
Testes da ficha do pedido, num banco temporario. Rodar (da raiz):
    py -3.11 -m unittest agente_logistica.test_ficha -v
"""
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import pedidos_dedicados
import pedidos_pausados_cliente
import tratativas
from agente_logistica import banco, datas, ficha, sensiveis
from batimento import banco as batimento_banco
from coletas import banco as coletas_banco
from nucleo import banco as nucleo_banco
from nucleo import canhotos_manuais, tabela_pedidos
from roteirizacao import pedidos_segurados, registro_dia_fixo
from vigia import banco as vigia_banco

AMANHA = (date.today() + timedelta(days=1)).isoformat()
ONTEM = (date.today() - timedelta(days=1)).isoformat()

# Tabelas que so nascem em script com caminho fixo ou no painel: as colunas usadas aqui, com o nome real.
TABELAS = """
CREATE TABLE agendamentos_pedido (id INTEGER PRIMARY KEY AUTOINCREMENT, pedido TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL, data_agendada TEXT, solicitado_em TEXT, respondido_em TEXT);
CREATE TABLE rascunhos_rota (id INTEGER PRIMARY KEY, data_alvo TEXT, lote_id TEXT, nome TEXT, status TEXT,
    criado_em TEXT);
CREATE TABLE rascunhos_parada (rascunho_id INTEGER, service_id INTEGER, codigo TEXT);
CREATE TABLE portal_chamados (id INTEGER PRIMARY KEY AUTOINCREMENT, assunto TEXT, pedido_ref TEXT,
    status TEXT NOT NULL, criado_em TEXT NOT NULL);
CREATE TABLE pedidos_area_notificada (service_id INTEGER PRIMARY KEY, tipo TEXT NOT NULL,
    notificado_em TEXT NOT NULL, codigo TEXT);
"""


class TestFicha(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "t.db"
        self.conn = nucleo_banco.conectar(self.db)
        self.addCleanup(self.conn.close)
        banco.garantir_esquema(self.conn)
        vigia_banco.garantir_esquema(self.conn)
        batimento_banco.garantir_esquema(self.conn)
        coletas_banco.garantir_esquema(self.conn)
        canhotos_manuais.garantir_tabela(self.conn)
        pedidos_pausados_cliente.garantir_tabela(self.conn)
        for modulo in (registro_dia_fixo, pedidos_dedicados, pedidos_segurados):
            modulo.conectar(self.db).close()
        with mock.patch.object(tratativas, "DB_PATH", self.db):
            tratativas._conectar().close()
        self.conn.executescript(TABELAS)

        self._pedido("PS-1", 1)
        self._devida("PS-1", "2026-11-12")
        self._situacao("PS-1", "NO_PRAZO", "2026-11-12")
        datas.corrigir(self.conn, "PS-1", date(2026, 11, 13), "cliente pediu", "maria",
                       datetime(2026, 11, 11, 9, 0))
        self._listar("PS-1", "PS-7")
        self._por("portal_chamados", assunto="Cadê o pedido?", pedido_ref="#PS-1", status="NA_FILA", criado_em="2026-11-11")
        self._devida("PS-9", "2026-11-10")
        self._por("agente_desfechos", codigo_base="PS-9", desfecho="ENTREGUE", fechado_em="2026-11-10 12:00:00")

    # ── montagem ─────────────────────────────────────────────────────────

    def _por(self, tabela, **campos):
        self.conn.execute(f"INSERT INTO {tabela} ({', '.join(campos)}) VALUES ({', '.join('?' * len(campos))})",
                          tuple(campos.values()))
        self.conn.commit()

    def _pedido(self, codigo, sid, status="ABERTO", sender=7, **campos):
        self._por("nucleo_pedidos", codigo=codigo, vuupt_service_id=sid, status=status, sender_id=sender,
                  remetente_codigo="11.222.333/0001-44", destinatario_codigo="01.234.567/0001-89",
                  criado_em_provedor="2026-11-09 09:00:00", **campos)

    def _devida(self, base, data, fonte="CLIENTE", **campos):
        self._por("agente_datas_devidas", codigo_base=base, data_original=data, data_vigente=data, fonte=fonte,
                  criado_em="2026-11-09 09:00:00", atualizado_em="2026-11-09 09:00:00", **campos)

    def _situacao(self, base, situacao, vigente, **campos):
        self._por("agente_situacoes", codigo_base=base, situacao=situacao, data_vigente=vigente,
                  desde="2026-11-11 10:00:00", atualizado_em="2026-11-11 10:00:00", **campos)

    def _listar(self, *codigos, status="Separating"):
        vigia_banco.registrar_listagem_stokki([{"codigo": c, "status_stokki": status, "embarcador": "Emb X"}
                                               for c in codigos], True, datetime(2026, 11, 11, 5, 0), self.conn)

    def _rascunho(self, id_, data, status="RASCUNHO", lote="L1", criado="2026-11-11 08:00:00", sid=1, codigo=None):
        self._por("rascunhos_rota", id=id_, data_alvo=data, lote_id=lote, nome=f"Rota {id_}", status=status,
                  criado_em=criado)
        self._por("rascunhos_parada", rascunho_id=id_, service_id=sid, codigo=codigo)

    def _montar(self, codigo="PS-1"):
        return ficha.montar(codigo, self.conn)

    # ── agente ───────────────────────────────────────────────────────────

    def test_ficha_junta_data_situacao_e_historico(self):
        f = ficha.montar("PS-1", self.conn)
        self.assertEqual((f["data_devida"]["original"], f["situacao"]["situacao"]), ("2026-11-12", "NO_PRAZO"))
        self.assertEqual(len(f["data_devida"]["historico"]), 1)
        self.assertEqual(f["data_devida"]["vigente"], "2026-11-13")

    def test_aceita_codigo_da_reentrega_e_com_cerquilha(self):
        self.assertEqual(ficha.montar("#PS-1-R1", self.conn)["codigo_base"], "PS-1")

    def test_pedido_fechado_traz_o_desfecho(self):
        self.assertEqual(ficha.montar("PS-9", self.conn)["desfecho"]["desfecho"], "ENTREGUE")

    def test_motivo_de_sem_data_e_o_atual_e_sem_situacao_o_guardado(self):
        self._devida("PS-20", None, "SEM_DATA", sem_data_motivo="DEDICADO_SEM_DATA")
        self.assertEqual(self._montar("PS-20")["data_devida"]["sem_data_motivo"], "Dedicado sem data marcada")
        self._situacao("PS-20", "SEM_DATA", None, motivo="Área não atendida")
        self.assertEqual(self._montar("PS-20")["data_devida"]["sem_data_motivo"], "Área não atendida")

    def test_sem_data_corrigido_a_mao_tem_data_e_nao_tem_motivo(self):
        self._devida("PS-20", None, "SEM_DATA", sem_data_motivo="DEDICADO_SEM_DATA")
        self._situacao("PS-20", "SEM_DATA", None, motivo="Dedicado sem data marcada")
        datas.corrigir(self.conn, "PS-20", date(2026, 11, 20), "combinado", "maria")
        d = self._montar("PS-20")["data_devida"]
        self.assertEqual((d["fonte"], d["vigente"], d["sem_data_motivo"]), ("SEM_DATA", "2026-11-20", None))

    # ── blocos dos outros modulos ────────────────────────────────────────

    def test_chamado_casa_pelo_codigo_normalizado(self):
        self._por("portal_chamados", assunto="Outro", pedido_ref="PS-11", status="NA_FILA", criado_em="2026-11-11")
        self.assertEqual(len(ficha.montar("PS-1", self.conn)["chamados"]), 1)

    def test_chamado_diz_se_e_de_motorista(self):
        self.assertIsNone(self._montar()["chamados"][0]["tipo"])   # banco antigo, sem a coluna
        self.conn.execute("ALTER TABLE portal_chamados ADD COLUMN tipo TEXT NOT NULL DEFAULT 'CLIENTE'")
        self._por("portal_chamados", assunto="x", pedido_ref="PS-1", status="NA_FILA", criado_em="x", tipo="MOTORISTA")
        self.assertEqual([c["tipo"] for c in self._montar()["chamados"]], ["MOTORISTA", "CLIENTE"])

    def test_stokki_do_retrato_e_ausente_e_desconhecida(self):
        self.assertEqual(self._montar()["stokki"],
                         {"status": "Separating", "retrato_em": "2026-11-11 05:00:00", "desconhecida": False})
        self.assertEqual(self._montar("PS-9")["stokki"],
                         {"status": None, "retrato_em": "2026-11-11 05:00:00", "desconhecida": True})

    def test_vigia_com_a_decisao_do_estado_atual(self):
        self._por("vigia_pedidos", codigo="PS-1", estado="INSUCESSO", desde="2026-11-01", visto_em="2026-11-01")
        self._por("vigia_pedidos", codigo="PS-1-R1", estado="NO_POOL", motivo="sem rota", desde="2026-11-10",
                  vencido=1, visto_em="2026-11-11")
        decisao = dict(codigo="PS-1-R1", decisao="nova_data", ate="2026-11-20", por="maria", em="2026-11-11")
        self._por("vigia_decisoes", estado="NO_POOL", **decisao)
        v = self._montar()["vigia"]
        self.assertEqual((v["estado"], v["motivo"], v["vencido"], v["decisao"]["decisao"]),
                         ("NO_POOL", "sem rota", True, "nova_data"))
        self.conn.execute("UPDATE vigia_decisoes SET estado = 'INSUCESSO'")   # o pedido mudou de estado depois
        self.assertIsNone(self._montar()["vigia"]["decisao"])

    def test_agendamento_pedido_e_origens(self):
        self._por("agendamentos_pedido", pedido="PS-1", status="RESPONDIDO", data_agendada="12/11/2026")
        self._por("agendamentos_origem", codigo="PS-1", data="2026-11-12", origem="DIA_FIXO", gravado_em="2026-11-09")
        self._por("agendamentos_origem", codigo="PS-10", data="2026-11-12", origem="DIA_FIXO", gravado_em="2026-11-09")
        a = self._montar()["agendamento"]
        self.assertEqual(a["pedido_de_data"]["data_agendada"], "12/11/2026")
        self.assertEqual([o["origem"] for o in a["origens"]], ["DIA_FIXO"])

    def test_rascunho_so_o_ativo_do_lote_mais_recente(self):
        self._rascunho(1, ONTEM)
        self._rascunho(2, AMANHA, status="DESCARTADO", lote="L2")
        self.assertIsNone(self._montar()["rascunho"])
        self._rascunho(3, AMANHA, status="OFERTADA", lote="L3")
        self.assertEqual(self._montar()["rascunho"], {"data_alvo": AMANHA, "status": "OFERTADA", "nome": "Rota 3"})
        self._rascunho(4, AMANHA, lote="L4", criado="2026-11-11 22:00:00", sid=999)   # lote novo, sem o pedido
        self.assertIsNone(self._montar()["rascunho"])

    def test_rascunho_de_pedido_sem_servico_na_vuupt(self):
        self._pedido("PS-30", None, id_pool=77)
        self._rascunho(1, AMANHA, sid=-77)
        self.assertEqual(self._montar("PS-30")["rascunho"]["nome"], "Rota 1")

    def test_tentativas_inclusive_de_codigo_combinado(self):
        self._pedido("PS-40, PS-41", 40, "INSUCESSO")
        rota = self.conn.execute("INSERT INTO nucleo_rotas (data_rota, nome) VALUES ('2026-11-10', 'Rota A')").lastrowid
        self._por("nucleo_paradas", rota_id=rota, ordem=1, codigo="PS-40, PS-41", situacao="INSUCESSO",
                  motivo_texto="Local fechado")
        for codigo in ("PS-40", "PS-41"):
            self.assertEqual([t["motivo"] for t in self._montar(codigo)["tentativas"]], ["Local fechado"])

    def test_parada_repetida_em_duas_rotas_do_dia_aparece_uma_vez(self):
        self._pedido("PS-60", 60, "INSUCESSO")
        for nome, motivo in (("Rota A", "Local fechado"), ("Rota B", "Local fechado"), ("Rota C", "Recusado")):
            rota = self.conn.execute("INSERT INTO nucleo_rotas (data_rota, nome) VALUES ('2026-11-10', ?)",
                                     (nome,)).lastrowid
            self._por("nucleo_paradas", rota_id=rota, ordem=1, codigo="PS-60", situacao="INSUCESSO", motivo_texto=motivo)
        t = self._montar("PS-60")["tentativas"]
        self.assertEqual([(x["rota"], x["motivo"]) for x in t], [("Rota A", "Local fechado"), ("Rota C", "Recusado")])
        self.assertEqual(t, tabela_pedidos.tentativas([(7, "PS-60")], self.conn)[(7, "PS-60")])

    def test_tentativas_iguais_as_da_tabela_de_pedidos(self):
        self._pedido("PS-50", 50, "INSUCESSO")
        self._pedido("PS-50-R1", 51, "CANCELADO", agendamento_inicio="2026-11-12 08:00:00")
        self._pedido("PS-50-R2", 52, "EM_ROTA")
        self._pedido("PS-501", 53)
        for data, codigo, situacao in (("2026-11-10", "PS-50", "INSUCESSO"), ("2026-11-11", "PS-50", "CANCELADA"),
                                       ("2026-11-13", "PS-50-R2", "PENDENTE"), ("2026-11-13", "PS-501", "ENTREGUE")):
            rota = self.conn.execute("INSERT INTO nucleo_rotas (data_rota, nome, motorista_nome) VALUES (?, ?, 'Joao')",
                                     (data, f"Rota {data}")).lastrowid
            self._por("nucleo_paradas", rota_id=rota, ordem=1, codigo=codigo, situacao=situacao, motivo_texto="m")
        t = self._montar("PS-50")["tentativas"]
        self.assertEqual([(x["data"], x["codigo"], x["situacao"]) for x in t], [
            ("2026-11-10", "PS-50", "INSUCESSO"), ("2026-11-12", "PS-50-R1", "CANCELADO"),
            ("2026-11-13", "PS-50-R2", "EM_ROTA")])
        self.assertEqual(t, tabela_pedidos.tentativas([(7, "PS-50")], self.conn)[(7, "PS-50")])

    def test_tratativas_as_20_ultimas_da_mais_nova_para_a_mais_antiga(self):
        for n in range(25):
            self._por("tratativas_pedido", pedido_code="PS-1", origem="X", evento="E", texto=str(n), criado_em="2026-11-11")
        self.assertEqual([t["texto"] for t in self._montar()["tratativas"]], [str(n) for n in range(24, 4, -1)])

    def test_marcas_e_canhoto(self):
        f = self._montar()
        self.assertEqual(f["marcas"], dict.fromkeys(("dedicado", "segurado", "area_nao_atendida", "pausado"), False))
        self.assertIs(f["canhoto_manual"], False)
        self._por("pedidos_dedicados", codigo_pedido="PS-1", valor=1, grupo_id="g", valor_total_grupo=1, marcado_em="x")
        self._por("pedidos_segurados", codigo="PS-1", segurado_em="x", data_alvo_original="x", data_nova=AMANHA,
                  prazo_final="x")
        self._por("pedidos_area_notificada", service_id=1, tipo="fora_sp", notificado_em="x")
        self._por("pedidos_pausados_cliente", codigo="PS-1", pausado_em="x")
        self._por("canhotos_manuais", codigo="PS-1", caminho="x", enviado_em="x")
        f = self._montar()
        self.assertEqual(f["marcas"], dict.fromkeys(("dedicado", "segurado", "area_nao_atendida", "pausado"), True))
        self.assertIs(f["canhoto_manual"], True)

    def test_marca_que_ja_acabou_nao_conta(self):
        self._por("pedidos_dedicados", codigo_pedido="PS-1", valor=1, grupo_id="g", valor_total_grupo=1, marcado_em="x",
                  removido_em="x")
        self._por("pedidos_segurados", codigo="PS-1", segurado_em="x", data_alvo_original="x", data_nova=ONTEM,
                  prazo_final="x")
        self._por("pedidos_pausados_cliente", codigo="PS-1", pausado_em="x", retomado_em="x")
        self.assertFalse(any(self._montar()["marcas"].values()))

    def test_transportadora_do_batimento_senao_da_fila_de_coletas(self):
        self._por("expedicao_coletas_fila", id_stokki=1, codigo="PS-1", transportadora="Da fila")
        self.assertEqual(self._montar()["transportadora"], "Da fila")
        self._por("batimento_pedidos", codigo="PS-1", transportadora="Do batimento", caixa="x", rotulo="x", desde="x",
                  primeira_vez_em="x", visto_em="x")
        self.assertEqual(self._montar()["transportadora"], "Do batimento")

    def test_cliente_sensivel_pelo_documento(self):
        self.assertEqual(self._montar()["sensivel"], {"destinatario": None, "embarcador": None})
        sensiveis.marcar(self.conn, sensiveis.DESTINATARIO, "01234567000189", "Mercado", "reclamou", "maria")
        s = self._montar()["sensivel"]
        self.assertEqual((s["destinatario"]["motivo"], s["embarcador"]), ("reclamou", None))

    # ── casos ────────────────────────────────────────────────────────────

    def test_bloco_casos_traz_os_casos_com_diario(self):
        self.assertEqual(self._montar()["casos"], [])
        caso = dict(codigo_base="PS-1", trilho="INTERNO", situacao_abertura="EM_RISCO", ultima_situacao="EM_RISCO")
        self._por("agente_casos", id=1, aberto_em="2026-11-01 08:00:00", fechado_em="2026-11-02 08:00:00",
                  fecho="VOLTOU_AO_PRAZO", **caso)
        self._por("agente_casos", id=2, aberto_em="2026-11-10 08:00:00", **caso)
        self._por("agente_casos_diario", caso_id=2, em="2026-11-10 08:00:00", tipo="ABERTURA", texto="Caso aberto")
        casos = self._montar()["casos"]
        self.assertEqual([(c["id"], [d["texto"] for d in c["diario"]]) for c in casos], [(2, ["Caso aberto"]), (1, [])])

    def test_sem_o_bloco_casos_nao_consulta(self):
        comandos = []
        self.conn.set_trace_callback(comandos.append)
        f = ficha.montar("PS-1", self.conn, blocos={"stokki"})
        self.conn.set_trace_callback(None)
        self.assertEqual(f["casos"], [])
        self.assertNotIn("agente_casos", " ".join(comandos))

    # ── isolamento ───────────────────────────────────────────────────────

    def test_tabela_ausente_nao_derruba_os_outros_blocos(self):
        self.conn.execute("DROP TABLE tratativas_pedido")
        f = ficha.montar("PS-1", self.conn)
        self.assertEqual(f["tratativas"], [])
        self.assertIsNotNone(f["data_devida"])

    def test_erro_num_bloco_vira_vazio_com_log(self):
        def quebra(*args):
            raise RuntimeError("x")

        with mock.patch.object(ficha, "_tentativas", quebra), \
                self.assertLogs("agente_logistica.ficha", "ERROR") as log:
            f = self._montar()
        self.assertEqual((f["tentativas"], len(f["chamados"]), len(log.records)), ([], 1, 1))

    def test_banco_sem_nenhuma_tabela_nao_quebra(self):
        vazio = nucleo_banco.abrir(self.db.with_name("vazio.db"))
        self.addCleanup(vazio.close)
        vazio.row_factory = self.conn.row_factory
        with self.assertNoLogs("agente_logistica.ficha", "ERROR"):
            self.assertIsNone(ficha.montar("PS-1", vazio))

    def test_so_monta_os_blocos_pedidos(self):
        f = ficha.montar("PS-1", self.conn, blocos={"stokki"})
        self.assertEqual((f["stokki"]["status"], f["chamados"], f["data_devida"], f["situacao"]),
                         ("Separating", [], None, None))
        self.assertEqual(set(f), set(self._montar()))
        self.assertIsNone(ficha.montar("PS-9", self.conn, blocos={"stokki"}))   # so o agente conhece

    def test_pedido_inexistente(self):
        for codigo in ("PS-999999", "", "#", "%"):
            self.assertIsNone(ficha.montar(codigo, self.conn))

    def test_so_no_retrato_da_stokki_tem_ficha(self):
        f = self._montar("PS-7")
        self.assertEqual((f["data_devida"], f["situacao"], f["stokki"]["status"]), (None, None, "Separating"))

    def test_so_faz_select(self):
        self.conn.commit()
        comandos = []
        self.conn.set_trace_callback(comandos.append)
        self._montar()
        self.conn.set_trace_callback(None)
        self.assertTrue(comandos)
        for sql in comandos:
            self.assertRegex(sql.lstrip(), re.compile(r"(SELECT|WITH|PRAGMA table_info|--)", re.I))

    def test_sem_conexao_usa_o_banco_do_agente(self):
        with mock.patch.object(banco, "DB_PATH", self.db):
            self.assertEqual(ficha.montar("PS-1")["codigo_base"], "PS-1")


if __name__ == "__main__":
    unittest.main()

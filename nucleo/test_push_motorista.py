# -*- coding: utf-8 -*-
"""Push "sua rota mudou" (19/12): agrupamento por rota, destinatarios, chave e registro."""
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nucleo import push_motorista as pm

TOKEN_10 = "ExponentPushToken[aaa10]"
TOKEN_11 = "ExponentPushToken[bbb11]"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "dados.db"
        conn = sqlite3.connect(self.db)
        conn.executescript("""
            CREATE TABLE motoristas (cpf TEXT PRIMARY KEY, agent_id INTEGER, ativo INTEGER, push_token TEXT);
            CREATE TABLE nucleo_rotas (id INTEGER PRIMARY KEY AUTOINCREMENT, vuupt_route_id INTEGER,
                                       nome TEXT, agent_id INTEGER);
        """)
        conn.execute("INSERT INTO motoristas VALUES ('1', 10, 1, ?)", (TOKEN_10,))
        conn.execute("INSERT INTO motoristas VALUES ('2', 11, 1, ?)", (TOKEN_11,))
        conn.execute("INSERT INTO nucleo_rotas (vuupt_route_id, nome, agent_id) VALUES (7, 'R7', 10)")
        conn.commit()
        conn.close()

        self.enviadas = []
        self.tickets = None

        def _http(mensagens):
            self.enviadas.extend(mensagens)
            return self.tickets or [{"status": "ok", "id": f"t{i}"} for i, _ in enumerate(mensagens)]

        self.ligada = True
        for nome, valor in (("_enviar_http", _http), ("_db_path", lambda: self.db),
                            ("_config", lambda: {"api_motorista": {"push_rota_mudou": {"ativo": self.ligada}}})):
            self.addCleanup(setattr, pm, nome, getattr(pm, nome))
            setattr(pm, nome, valor)
        self.addCleanup(pm._limpar_pendentes)

    def registros(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT agent_id, corpo, status, detalhe FROM nucleo_push_enviados ORDER BY id").fetchall()
        finally:
            conn.close()

    def sql(self, comando, *args):
        conn = sqlite3.connect(self.db)
        conn.execute(comando, args)
        conn.commit()
        conn.close()


class TestePushMotorista(Base):
    def test_agrupa_tres_mudancas_num_aviso(self):
        pm.avisar(7, "pedido_saiu")
        pm.avisar(7, "pedido_saiu")
        pm.avisar(7, "ordem")
        pm.disparar_agora(7)
        self.assertEqual(len(self.enviadas), 1)
        m = self.enviadas[0]
        self.assertEqual(m["to"], TOKEN_10)
        self.assertEqual(m["title"], "Sua rota mudou")
        self.assertEqual(m["body"], "Rota R7: 2 pedidos saíram, a ordem das paradas mudou. Abra o app para ver.")
        self.assertEqual((m["sound"], m["priority"], m["data"]), ("default", "high", {"vuupt_route_id": 7}))
        self.assertEqual([r[2] for r in self.registros()], ["ENVIADO"])

    def test_um_pedido_entrou_e_saiu_no_singular(self):
        pm.avisar(7, "pedido_entrou")
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)
        self.assertEqual(self.enviadas[0]["body"], "Rota R7: 1 pedido saiu, 1 pedido entrou. Abra o app para ver.")

    def test_timer_reinicia(self):
        self.addCleanup(setattr, pm, "ESPERA_S", pm.ESPERA_S)
        pm.ESPERA_S = 0.3
        pm.avisar(7, "pedido_saiu")
        time.sleep(0.15)
        pm.avisar(7, "pedido_entrou")
        time.sleep(0.2)
        self.assertEqual(self.enviadas, [])          # a 2a chamada empurrou o disparo
        time.sleep(0.4)
        self.assertEqual(len(self.enviadas), 1)
        self.assertIn("1 pedido saiu, 1 pedido entrou", self.enviadas[0]["body"])

    def test_troca_de_motorista_dois_avisos(self):
        pm.avisar(7, "motorista_saiu", agent_id=10)
        pm.avisar(7, "motorista_entrou", agent_id=11)
        pm.disparar_agora(7)
        corpos = {m["to"]: m["body"] for m in self.enviadas}
        self.assertEqual(corpos, {TOKEN_10: "A rota R7 não é mais sua.", TOKEN_11: "Você recebeu a rota R7."})

    def test_troca_e_mudanca_juntas(self):
        self.sql("UPDATE nucleo_rotas SET agent_id = 11")
        pm.avisar(7, "motorista_entrou", agent_id=11)
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)
        self.assertEqual([(m["to"], m["body"]) for m in self.enviadas], [(TOKEN_11, "Você recebeu a rota R7.")])

    def test_rota_cancelada(self):
        pm.avisar(7, "pedido_saiu")
        pm.avisar(7, "rota_cancelada")
        pm.disparar_agora(7)
        self.assertEqual(self.enviadas[0]["body"], "A rota R7 foi cancelada.")

    def test_rota_sem_nome_usa_numero(self):
        self.sql("UPDATE nucleo_rotas SET nome = NULL")
        pm.avisar(7, "ordem")
        pm.disparar_agora(7)
        self.assertEqual(self.enviadas[0]["body"], "Rota #7: a ordem das paradas mudou. Abra o app para ver.")

    def test_sem_motorista_nao_envia(self):
        self.sql("UPDATE nucleo_rotas SET agent_id = NULL")
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)
        pm.avisar(99, "pedido_saiu")                 # rota fora do nucleo
        pm.disparar_agora(99)
        self.assertEqual(self.enviadas, [])

    def test_token_invalido(self):
        self.sql("UPDATE motoristas SET push_token = 'lixo' WHERE agent_id = 10")
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)
        self.assertEqual(self.enviadas, [])
        self.assertEqual([(r[0], r[2]) for r in self.registros()], [(10, "SEM_TOKEN")])

    def test_motorista_inativo_fica_sem_token(self):
        self.sql("UPDATE motoristas SET ativo = 0 WHERE agent_id = 10")
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)
        self.assertEqual(self.enviadas, [])
        self.assertEqual([r[2] for r in self.registros()], ["SEM_TOKEN"])

    def test_chave_desligada(self):
        self.ligada = False
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)
        self.assertEqual(self.enviadas, [])
        self.assertEqual([(r[0], r[2]) for r in self.registros()], [(10, "DESLIGADO")])

    def test_device_not_registered_apaga_token(self):
        self.tickets = [{"status": "error", "message": "nao registrado", "details": {"error": "DeviceNotRegistered"}}]
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)
        conn = sqlite3.connect(self.db)
        self.assertIsNone(conn.execute("SELECT push_token FROM motoristas WHERE agent_id = 10").fetchone()[0])
        conn.close()
        status, detalhe = self.registros()[0][2:]
        self.assertEqual(status, "ERRO")
        self.assertIn("DeviceNotRegistered", detalhe)

    def test_erro_rede_registra(self):
        def _quebra(_m):
            raise ConnectionError("sem rede")
        pm._enviar_http = _quebra
        pm.avisar(7, "pedido_saiu")
        pm.disparar_agora(7)                          # nao levanta
        status, detalhe = self.registros()[0][2:]
        self.assertEqual(status, "ERRO")
        self.assertIn("sem rede", detalhe)

    def test_avisar_nunca_levanta(self):
        pm.avisar(7, "tipo_que_nao_existe")
        pm.avisar(7, "motorista_saiu")                # sem agent_id
        pm.disparar_agora(7)
        self.assertEqual(self.enviadas, [])


if __name__ == "__main__":
    unittest.main()

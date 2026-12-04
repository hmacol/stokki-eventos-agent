"""
Bipagem do carregamento (dados): tabelas, chaves, pedidos de cada parada e leitura da rota
(paradas, caixas esperadas, situacao e estado do carregamento).
Rodar (de dentro de painel_agentes): py -3.11 -m unittest test_expedicao_carregamento -v
"""
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import wms  # noqa: E402
import wms_separacao as sep  # noqa: E402
import expedicao_carregamento as ec  # noqa: E402
import expedicao_volumes as ev  # noqa: E402
from nucleo import banco  # noqa: E402,F401

HOJE = date(2026, 11, 30)
ANA, BIA = {"id": "1", "nome": "Ana"}, {"id": "2", "nome": "Bia"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dados.db"
        sep.conectar(self.db).close()        # tabelas do galpao (fila de impressao que o etiquetar usa); em producao ja existem
        self.conn = ec.conectar(self.db)
        self.addCleanup(self.conn.close)
        self.rota = self.nova_rota("João Silva", 10)

    def nova_rota(self, motorista, agent_id, data="2026-11-30", status="ACEITA", provedor="APP", vuupt=None, rascunho=None):
        cur = self.conn.execute(
            "INSERT INTO nucleo_rotas (data_rota, nome, agent_id, motorista_nome, status, provedor, vuupt_route_id, rascunho_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (data, f"Rota {motorista}", agent_id, motorista, status, provedor, vuupt, rascunho))
        self.conn.commit()
        return cur.lastrowid

    def parada(self, service_id, codigo, ordem=None, rota_id=None, dest="Mercado Bom", emb="FABENNE"):
        self.conn.execute(
            "INSERT INTO nucleo_paradas (rota_id, ordem, service_id, codigo, destinatario_nome, remetente_nome) VALUES (?,?,?,?,?,?)",
            (rota_id or self.rota, ordem or service_id, service_id, codigo, dest, emb))
        self.conn.execute("INSERT OR REPLACE INTO nucleo_pedidos (codigo, vuupt_service_id, status) VALUES (?, ?, 'EM_ROTA')",
                          (codigo, service_id))
        self.conn.commit()

    def etiquetar(self, codigo, total):
        """Etiqueta o pedido e devolve os QRs das caixas, na ordem 1..total."""
        ev.etiquetar(self.conn, codigo, total, ANA, confirmado=True)
        return [ev.conteudo_qr(r["codigo"], r["numero"], r["total"], r["id_caixa"]) for r in self.conn.execute(
            "SELECT * FROM expedicao_volumes WHERE codigo = ? AND anulado_em IS NULL ORDER BY numero", (ev.codigo_base(codigo),))]

    def painel(self, rota_id=None):
        return ec.painel_da_rota(self.conn, rota_id or self.rota, hoje=HOJE)


class TestConfigETabelas(Base):
    def test_chaves_desligadas_por_padrao(self):
        self.assertEqual(ec.config_bipagem({}), {"ativo": False, "avisar": False})
        self.assertEqual(ec.config_bipagem({"expedicao": {"carregamento_bipado": {"ativo": True}}}), {"ativo": True, "avisar": False})
        self.assertEqual(ec.config_bipagem({"expedicao": {"carregamento_bipado": {"avisar_saida_sem_conferencia": True}}}),
                         {"ativo": False, "avisar": False})          # aviso so com a tela ligada
        self.assertEqual(ec.config_bipagem({"expedicao": {"carregamento_bipado": {"ativo": True, "avisar_saida_sem_conferencia": True}}}),
                         {"ativo": True, "avisar": True})

    def test_tabelas_criadas(self):
        nomes = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master")}
        self.assertTrue({"expedicao_carregamentos", "expedicao_carregamento_bipes", "expedicao_carregamento_marcas",
                         "expedicao_carregamento_avisos", "idx_exp_carreg_bipes_ativo"} <= nomes)


class TestPedidosDaParada(Base):
    def test_codigos(self):
        self.assertEqual(ec.pedidos_da_parada("#PS-45352"), ["PS-45352"])
        self.assertEqual(ec.pedidos_da_parada("PS-1-R2"), ["PS-1"])
        self.assertEqual(ec.pedidos_da_parada("#PS-1, PS-2-R1"), ["PS-1", "PS-2"])
        self.assertEqual(ec.pedidos_da_parada("PS-1, PS-2-C1"), ["PS-1"])
        self.assertIsNone(ec.pedidos_da_parada("PS-9-C1"))
        self.assertIsNone(ec.pedidos_da_parada("PS-9-R1-C1"))
        self.assertIsNone(ec.pedidos_da_parada("COLETA QUATRO ESTRELAS"))
        self.assertIsNone(ec.pedidos_da_parada(None))
        self.assertEqual((ec.motivo_fora("PS-9-C1"), ec.motivo_fora("COLETA QUATRO ESTRELAS"), ec.motivo_fora("PS-9")),
                         ("canhoto", "coleta", None))


class TestLeituraDaRota(Base):
    def test_painel_sem_nada_feito(self):
        self.parada(1, "#PS-1"); self.parada(2, "PS-2, PS-3"); self.parada(3, "COLETA QUATRO ESTRELAS"); self.parada(4, "PS-4-C1")
        self.etiquetar("PS-1", 2); self.etiquetar("PS-2", 1)
        p = self.painel()
        self.assertEqual((p["estado"], p["rota"]["motorista"], p["rota"]["placa"], p["rota"]["somente_leitura"]),
                         ("SEM_CONFERENCIA", "João Silva", None, False))
        self.assertEqual([(x["service_id"], x["situacao"], x["fora"]) for x in p["paradas"]],
                         [(1, "PENDENTE", None), (2, "PENDENTE", None), (3, "FORA", "coleta"), (4, "FORA", "canhoto")])
        self.assertEqual([(q["codigo"], q["situacao"], q["total"], q["bipadas"]) for q in p["paradas"][1]["pedidos"]],
                         [("PS-2", "FALTAM", 1, 0), ("PS-3", "SEM_ETIQUETA", None, 0)])
        t = p["totais"]
        self.assertEqual((t["paradas"], t["paradas_resolvidas"], t["caixas_esperadas"], t["caixas_bipadas"]), (2, 0, 3, 0))
        self.assertFalse(ec.carregamento_conferido(self.conn, self.rota))

    def test_placa_vem_do_cadastro_do_motorista(self):
        self.conn.execute("INSERT INTO motoristas (cpf, nome, pin_hash, pin_salt, agent_id, placa, tipo_veiculo) "
                          "VALUES ('1', 'João', 'h', 's', 10, 'ABC1D23', 'FIORINO')")
        self.conn.commit()
        self.assertEqual(self.painel()["rota"]["placa"], "ABC1D23")

    def test_parada_cancelada_some(self):
        self.parada(1, "PS-1"); self.parada(2, "PS-2")
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE service_id = 2")
        self.assertEqual([x["service_id"] for x in self.painel()["paradas"]], [1])

    def test_rotas_para_carregar_hoje_e_amanha_nao_iniciadas(self):
        self.parada(1, "PS-1")
        amanha = self.nova_rota("Bruno", 11, data="2026-12-01", status="PLANEJADA")
        self.nova_rota("Saiu", 12, status="EM_ROTA"); self.nova_rota("Cancelada", 13, status="CANCELADA")
        self.nova_rota("Depois", 14, data="2026-12-02"); self.nova_rota("Ontem", 15, data="2026-11-29")
        rotas = ec.rotas_para_carregar(self.conn, hoje=HOJE)
        self.assertEqual([(r["rota_id"], r["motorista"], r["estado"]) for r in rotas],
                         [(self.rota, "João Silva", "SEM_CONFERENCIA"), (amanha, "Bruno", "SEM_CONFERENCIA")])
        self.assertEqual(rotas[0]["paradas"], 1)

    def test_rota_que_ja_saiu_e_somente_leitura(self):
        saiu = self.nova_rota("Saiu", 12, status="EM_ROTA")
        r = self.painel(saiu)["rota"]
        self.assertEqual((r["somente_leitura"], r["motivo_leitura"]), (True, "Essa rota ja saiu: so consulta."))
        with self.assertRaisesRegex(wms.ErroWMS, "Rota nao encontrada"):
            self.painel(99999)


class TestBipar(Base):
    def setUp(self):
        super().setUp()
        self.parada(1, "PS-1"); self.parada(2, "PS-2, PS-3")
        self.qr1 = self.etiquetar("PS-1", 2); self.qr2 = self.etiquetar("PS-2", 1)

    def bipar(self, texto, op=ANA, rota=None):
        return ec.bipar(self.conn, rota or self.rota, texto, op, hoje=HOJE)

    def test_bipe_certo_conta_e_abre_o_carregamento(self):
        r = self.bipar(self.qr1[0])
        self.assertEqual((r["codigo"], r["numero"], r["total"], r["bipadas"], r["service_id"], r["pedido_completo"]),
                         ("PS-1", 1, 2, 1, 1, False))
        self.assertTrue(self.bipar(self.qr1[1])["pedido_completo"])
        p = self.painel()
        self.assertEqual((p["estado"], p["paradas"][0]["situacao"], p["totais"]["caixas_bipadas"]), ("CARREGANDO", "CARREGADA", 2))
        c = self.conn.execute("SELECT estado, aberto_por FROM expedicao_carregamentos WHERE rota_id = ?", (self.rota,)).fetchone()
        self.assertEqual(tuple(c), ("ABERTO", "Ana"))

    def test_recusas_com_o_motivo(self):
        outra = self.nova_rota("Bruno", 11)
        self.parada(9, "PS-9", rota_id=outra); qr9 = self.etiquetar("PS-9", 1)
        solto = self.etiquetar("PS-50", 1)
        self.bipar(self.qr1[0])
        casos = [(self.qr1[0], r"Caixa 1 do PS-1 ja foi bipada \(Ana"), (qr9[0], "Essa caixa e da rota de Bruno, nao desta."),
                 (solto[0], "PS-50 nao esta nesta rota."), ("7891234567890", "Isso nao e etiqueta de caixa."),
                 ("FV|PS-1|1|2", "Etiqueta sem identificacao da caixa"), ("FV|PS-1|1|2|ZZZZZZZZ", "Etiqueta nao reconhecida"),
                 (self.qr1[1].replace("PS-1|", "PS-2|"), "Etiqueta nao reconhecida")]
        for texto, erro in casos:
            with self.assertRaisesRegex(wms.ErroWMS, erro, msg=texto):
                self.bipar(texto)
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 1)

    def test_etiqueta_anulada_e_bipes_antigos_deixam_de_contar(self):
        self.bipar(self.qr1[0])
        novas = self.etiquetar("PS-1", 3)                      # total trocado: as 2 antigas foram anuladas
        with self.assertRaisesRegex(wms.ErroWMS, "Etiqueta antiga do PS-1"):
            self.bipar(self.qr1[1])
        q = self.painel()["paradas"][0]["pedidos"][0]
        self.assertEqual((q["total"], q["bipadas"], q["situacao"]), (3, 0, "FALTAM"))
        self.assertEqual(self.bipar(novas[0])["bipadas"], 1)

    def test_reentrega_usa_a_mesma_caixa_em_outra_rota_de_outro_dia(self):
        self.bipar(self.qr1[0])
        self.conn.execute("UPDATE nucleo_rotas SET data_rota = '2026-11-28', status = 'CONCLUIDA' WHERE id = ?", (self.rota,))
        nova = self.nova_rota("Bruno", 11)
        self.parada(7, "PS-1-R1", rota_id=nova)
        self.assertEqual(self.bipar(self.qr1[0], rota=nova)["bipadas"], 1)

    def test_duas_conexoes_bipando_a_mesma_caixa(self):
        outra = ec.conectar(self.db); self.addCleanup(outra.close)
        ec.bipar(self.conn, self.rota, self.qr1[0], ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "ja foi bipada"):
            ec.bipar(outra, self.rota, self.qr1[0], BIA, hoje=HOJE)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamento_bipes WHERE desfeito_em IS NULL").fetchone()[0], 1)

    def test_rota_que_ja_saiu_so_consulta(self):
        self.bipar(self.qr1[0])
        self.conn.execute("UPDATE nucleo_rotas SET status = 'EM_ROTA' WHERE id = ?", (self.rota,)); self.conn.commit()
        with self.assertRaisesRegex(wms.ErroWMS, "Essa rota ja saiu"):
            self.bipar(self.qr1[1])
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 1)        # o que foi bipado fica

    def test_digitar_caixa(self):
        r = ec.digitar_caixa(self.conn, self.rota, "ps-1", 2, ANA, hoje=HOJE)
        self.assertEqual((r["numero"], r["bipadas"]), (2, 1))
        self.assertEqual(self.painel()["totais"]["caixas_digitadas"], 1)
        for numero, erro in ((2, "ja foi bipada"), (3, "PS-1 tem 2 caixas: a caixa 3 nao existe"), ("x", "caixa x nao existe")):
            with self.assertRaisesRegex(wms.ErroWMS, erro):
                ec.digitar_caixa(self.conn, self.rota, "PS-1", numero, ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "PS-3 nao tem etiqueta"):
            ec.digitar_caixa(self.conn, self.rota, "PS-3", 1, ANA, hoje=HOJE)

    def test_desfazer_uma_e_todas(self):
        self.bipar(self.qr1[0]); self.bipar(self.qr1[1])
        self.assertEqual(ec.desfazer_bipe(self.conn, self.rota, "PS-1", BIA, numero=2, hoje=HOJE), {"desfeitos": 1})
        self.assertEqual(self.bipar(self.qr1[1])["bipadas"], 2)             # da pra bipar de novo
        self.assertEqual(ec.desfazer_bipe(self.conn, self.rota, "PS-1", BIA, hoje=HOJE), {"desfeitos": 2})
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 0)
        desfeito = self.conn.execute("SELECT desfeito_por FROM expedicao_carregamento_bipes WHERE desfeito_em IS NOT NULL").fetchall()
        self.assertEqual({d[0] for d in desfeito}, {"Bia"})
        with self.assertRaisesRegex(wms.ErroWMS, "Nenhuma caixa bipada do PS-1"):
            ec.desfazer_bipe(self.conn, self.rota, "PS-1", BIA, hoje=HOJE)


class TestMarcas(Base):
    def setUp(self):
        super().setUp()
        self.parada(1, "PS-1"); self.parada(2, "PS-2, PS-3"); self.parada(3, "COLETA QUATRO ESTRELAS")
        self.qr1 = self.etiquetar("PS-1", 2); self.qr2 = self.etiquetar("PS-2", 1)

    def test_parada_com_dois_pedidos(self):
        with self.assertRaisesRegex(wms.ErroWMS, "PS-2 tem etiqueta: bipe as caixas"):
            ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 1, ANA, hoje=HOJE)
        self.assertEqual(ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "ps-3", 4, ANA, hoje=HOJE), {"codigo": "PS-3", "caixas": 4})
        self.assertEqual(self.painel()["paradas"][1]["situacao"], "PENDENTE")          # falta bipar o PS-2
        ec.bipar(self.conn, self.rota, self.qr2[0], ANA, hoje=HOJE)
        p = self.painel()
        self.assertEqual((p["paradas"][1]["situacao"], p["totais"]["pedidos_sem_etiqueta"]), ("CARREGADA", 1))
        self.assertEqual(p["paradas"][1]["pedidos"][1]["sem_etiqueta"]["caixas"], 4)

    def test_sem_etiqueta_continua_valendo_se_etiquetarem_depois(self):
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 4, ANA, hoje=HOJE)
        self.etiquetar("PS-3", 4)
        self.assertEqual(self.painel()["paradas"][1]["pedidos"][1]["situacao"], "CONFIRMADO_SEM_ETIQUETA")

    def test_bipe_recusado_enquanto_confirmado_sem_etiqueta(self):
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 4, ANA, hoje=HOJE)
        qr3 = self.etiquetar("PS-3", 4)
        with self.assertRaisesRegex(wms.ErroWMS, "foi confirmado sem etiqueta"):
            ec.bipar(self.conn, self.rota, qr3[0], ANA, hoje=HOJE)
        self.assertEqual(ec.desfazer_marca(self.conn, self.rota, 2, BIA, codigo="PS-3", hoje=HOJE), {"desfeita": "SEM_ETIQUETA"})
        self.assertEqual(ec.bipar(self.conn, self.rota, qr3[0], ANA, hoje=HOJE)["bipadas"], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamento_marcas").fetchone()[0], 0)   # apagou, nao marcou

    def test_sem_etiqueta_entradas_ruins(self):
        for caixas in (0, 301, "x", None, True):
            with self.assertRaisesRegex(wms.ErroWMS, "Informe quantas caixas subiram"):
                ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", caixas, ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "PS-1 nao e desta parada"):
            ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-1", 1, ANA, hoje=HOJE)

    def test_nao_carregado_desfaz_os_bipes_e_resolve_a_parada(self):
        ec.bipar(self.conn, self.rota, self.qr2[0], ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 4, ANA, hoje=HOJE)
        r = ec.marcar_nao_carregado(self.conn, self.rota, 2, "Não coube", None, BIA, hoje=HOJE)
        self.assertEqual(r, {"pedidos": ["PS-2", "PS-3"], "bipes_desfeitos": 1})
        par = self.painel()["paradas"][1]
        self.assertEqual((par["situacao"], par["nao_carregado"]["motivo"], par["nao_carregado"]["operador"]),
                         ("NAO_CARREGADA", "Não coube", "Bia"))
        self.assertEqual(self.painel()["totais"]["caixas_bipadas"], 0)
        with self.assertRaisesRegex(wms.ErroWMS, "PS-2 esta como nao carregado"):
            ec.bipar(self.conn, self.rota, self.qr2[0], ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "PS-3 esta como nao carregado. Desfaca a marcacao antes"):
            ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 1, ANA, hoje=HOJE)
        self.assertEqual(ec.desfazer_marca(self.conn, self.rota, 2, BIA, hoje=HOJE), {"desfeita": "NAO_CARREGADO"})
        self.assertEqual(self.painel()["paradas"][1]["situacao"], "PENDENTE")

    def test_nao_carregado_que_ja_saiu_da_rota_nao_desfaz(self):
        ec.marcar_nao_carregado(self.conn, self.rota, 2, "Não coube", None, BIA, hoje=HOJE)
        self.conn.execute("UPDATE expedicao_carregamento_marcas SET removido_em = '2026-11-30 08:00:00' WHERE situacao = 'NAO_CARREGADO'")
        with self.assertRaisesRegex(wms.ErroWMS, r"PS-2, PS-3 ja saiu da rota\. Pra voltar, fale com o escritorio"):
            ec.desfazer_marca(self.conn, self.rota, 2, BIA, hoje=HOJE)

    def test_observacao_torta_vira_texto_cortado_em_500(self):
        ec.marcar_nao_carregado(self.conn, self.rota, 2, "Outros", 12345, ANA, hoje=HOJE)
        obs = lambda: self.conn.execute("SELECT observacao FROM expedicao_carregamento_marcas WHERE service_id = 2 AND situacao = 'NAO_CARREGADO'").fetchone()[0]
        self.assertEqual(obs(), "12345")
        ec.marcar_nao_carregado(self.conn, self.rota, 2, "Outros", "  " + "x" * 600, ANA, hoje=HOJE)
        self.assertEqual(obs(), "x" * 500)

    def test_desfazer_bipe_com_numero_invalido_diz_em_portugues(self):
        with self.assertRaisesRegex(wms.ErroWMS, "Numero da caixa invalido"):
            ec.desfazer_bipe(self.conn, self.rota, "PS-1", ANA, numero="abc", hoje=HOJE)

    def test_nao_carregado_entradas_ruins(self):
        casos = [(2, "Quebrou", None, "Motivo invalido. Escolha: Não coube, Não Encontrado, Outros."),
                 (2, "Outros", "  ", "Descreva o motivo em Outros"),
                 (3, "Não coube", None, "Essa parada nao tem caixa pra carregar"), (99, "Não coube", None, "Parada nao encontrada nesta rota")]
        for service_id, motivo, obs, erro in casos:
            with self.assertRaisesRegex(wms.ErroWMS, erro):
                ec.marcar_nao_carregado(self.conn, self.rota, service_id, motivo, obs, ANA, hoje=HOJE)

    def test_subiram_sem_etiqueta(self):
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-3", 4, ANA, hoje=HOJE)
        lista = ec.subiram_sem_etiqueta(self.conn)
        self.assertEqual([(x["codigo"], x["caixas"], x["operador"], x["motorista"]) for x in lista], [("PS-3", 4, "Ana", "João Silva")])


class _Tirar:
    def __init__(self, falhas=None):
        self.chamadas, self.falhas = [], dict(falhas or {})
    def __call__(self, rota, parada, motivo, observacao, **_kw):
        self.chamadas.append(parada["service_id"])
        if parada["service_id"] in self.falhas:
            return {"ok": False, **self.falhas[parada["service_id"]]}
        return {"ok": True, "rota_cancelada": False, "rota_iniciada": False}


class _TirarComEfeito(_Tirar):
    """Na primeira chamada faz `efeito()` (outro celular mexendo na rota durante a retirada)."""
    def __init__(self, efeito):
        super().__init__()
        self.efeito = efeito
    def __call__(self, *a, **kw):
        if self.efeito:
            efeito, self.efeito = self.efeito, None
            efeito()
        return super().__call__(*a, **kw)


class TestFechar(Base):
    def setUp(self):
        super().setUp()
        self.parada(1, "PS-1"); self.parada(2, "PS-2"); self.parada(3, "PS-3"); self.parada(4, "COLETA QUATRO ESTRELAS")
        self.qr1 = self.etiquetar("PS-1", 2)

    def resolver_tudo(self):
        for qr in self.qr1:
            ec.bipar(self.conn, self.rota, qr, ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 3, ANA, hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 3, "Não coube", None, ANA, hoje=HOJE)

    def test_nao_fecha_com_pendencia(self):
        ec.bipar(self.conn, self.rota, self.qr1[0], ANA, hoje=HOJE)
        r = ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.assertFalse(r["ok"])
        self.assertEqual([(p["service_id"], p["falta"]) for p in r["pendentes"]],
                         [(1, "PS-1: faltam 1 de 2 caixas"), (2, "PS-2 sem etiqueta: confirme ou marque nao carregado"),
                          (3, "PS-3 sem etiqueta: confirme ou marque nao carregado")])
        self.assertEqual(self.painel()["estado"], "CARREGANDO")

    def test_fecha_tira_os_nao_carregados_e_grava_os_totais(self):
        self.resolver_tudo()
        tirar = _Tirar()
        r = ec.fechar(self.conn, self.rota, BIA, tirar=tirar, hoje=HOJE)
        self.assertEqual((r["ok"], r["estado"], r["rota_cancelada"], tirar.chamadas), (True, "CONFERIDO", False, [3]))
        c = self.conn.execute("SELECT * FROM expedicao_carregamentos WHERE rota_id = ?", (self.rota,)).fetchone()
        self.assertEqual((c["estado"], c["fechado_por"], c["caixas_bipadas"], c["caixas_digitadas"], c["pedidos_sem_etiqueta"],
                          c["paradas_nao_carregadas"]), ("FECHADO", "Bia", 2, 0, 1, 1))
        self.assertEqual(self.conn.execute("SELECT situacao FROM nucleo_paradas WHERE service_id = 3").fetchone()[0], "CANCELADA")
        self.assertIsNotNone(self.conn.execute("SELECT removido_em FROM nucleo_carregamento_itens WHERE service_id = 3").fetchone()[0])
        self.assertTrue(ec.carregamento_conferido(self.conn, self.rota))
        self.assertEqual(ec.fechar(self.conn, self.rota, BIA, tirar=tirar, hoje=HOJE)["ok"], True)   # repetir nao tira de novo
        self.assertEqual(tirar.chamadas, [3])
        with self.assertRaisesRegex(wms.ErroWMS, "Carregamento fechado"):
            ec.bipar(self.conn, self.rota, self.qr1[0], ANA, hoje=HOJE)

    def test_fechar_com_falha_repete_so_o_que_falta(self):
        self.resolver_tudo()
        ec.desfazer_marca(self.conn, self.rota, 2, ANA, codigo="PS-2", hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 2, "Não Encontrado", None, ANA, hoje=HOJE)
        falha = _Tirar(falhas={3: {"erro": "Vuupt ocupada, tente de novo.", "vuupt_indisponivel": True}})
        r = ec.fechar(self.conn, self.rota, ANA, tirar=falha, hoje=HOJE)
        self.assertEqual((r["ok"], r["removidos"], [f["service_id"] for f in r["falhas"]]), (False, [2], [3]))
        self.assertEqual(self.painel()["estado"], "CARREGANDO")
        ok = _Tirar()
        self.assertTrue(ec.fechar(self.conn, self.rota, ANA, tirar=ok, hoje=HOJE)["ok"])
        self.assertEqual(ok.chamadas, [3])                       # a 2 ja tinha saido

    def test_vuupt_fora_interrompe_as_demais(self):
        self.resolver_tudo()
        ec.desfazer_marca(self.conn, self.rota, 2, ANA, codigo="PS-2", hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 2, "Não Encontrado", None, ANA, hoje=HOJE)
        fora = _Tirar(falhas={2: {"erro": "Vuupt sem resposta.", "vuupt_indisponivel": True}})
        r = ec.fechar(self.conn, self.rota, ANA, tirar=fora, hoje=HOJE)
        self.assertEqual((fora.chamadas, [f["service_id"] for f in r["falhas"]]), ([2], [2, 3]))

    def test_tudo_nao_carregado_cancela_a_rota(self):
        for sid in (1, 2, 3):
            ec.marcar_nao_carregado(self.conn, self.rota, sid, "Não coube", None, ANA, hoje=HOJE)
        self.assertFalse(self.painel()["totais"]["todas_nao_carregadas"])     # a coleta (parada 4) continua na rota
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE service_id = 4"); self.conn.commit()
        self.assertTrue(self.painel()["totais"]["todas_nao_carregadas"])
        r = ec.fechar(self.conn, self.rota, ANA, hoje=HOJE)           # rota do app: retirada local de verdade
        self.assertEqual((r["ok"], r["rota_cancelada"]), (True, True))

    def test_reabrir(self):
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.assertEqual(ec.reabrir(self.conn, self.rota, BIA, hoje=HOJE), {"estado": "CARREGANDO"})
        with self.assertRaisesRegex(wms.ErroWMS, "ja saiu da rota"):
            ec.desfazer_marca(self.conn, self.rota, 3, ANA, hoje=HOJE)
        with self.assertRaisesRegex(wms.ErroWMS, "Carregamento ja esta aberto"):
            ec.reabrir(self.conn, self.rota, BIA, hoje=HOJE)

    def test_fechado_vira_pendente_quando_a_rota_muda(self):
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.parada(8, "PS-8")                                              # escritorio incluiu um pedido
        e = ec.estado_da_rota(self.conn, self.rota)
        self.assertEqual((e["estado"], e["faltam"]), ("PENDENTE", 1))
        self.assertFalse(ec.carregamento_conferido(self.conn, self.rota))
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE service_id = 8"); self.conn.commit()
        self.etiquetar("PS-1", 3)                                           # total trocado depois de bipado
        self.assertEqual(ec.estado_da_rota(self.conn, self.rota)["estado"], "PENDENTE")

    def test_rota_cancelada_e_reenviada_herda_o_carregamento(self):
        self.conn.execute("UPDATE nucleo_rotas SET rascunho_id = 55 WHERE id = ?", (self.rota,))
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CANCELADA' WHERE id = ?", (self.rota,))
        nova = self.nova_rota("Bruno", 11, rascunho=55)
        self.parada(1, "PS-1", rota_id=nova); self.parada(2, "PS-2", rota_id=nova)
        self.assertEqual(ec.estado_da_rota(self.conn, nova)["estado"], "CONFERIDO")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamento_bipes WHERE rota_id = ?", (nova,)).fetchone()[0], 2)
        sem = self.nova_rota("Caio", 12)                                    # sem rascunho: nao herda
        self.assertEqual(ec.estado_da_rota(self.conn, sem)["estado"], "SEM_CONFERENCIA")

    def test_pedido_devolvido_a_rota_depois_de_fechado_volta_a_pendente(self):
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'PENDENTE' WHERE service_id = 3"); self.conn.commit()
        e = ec.estado_da_rota(self.conn, self.rota)
        self.assertEqual((e["estado"], e["faltam"]), ("PENDENTE", 1))
        ec.reabrir(self.conn, self.rota, ANA, hoje=HOJE)
        r = ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.assertEqual((r["ok"], [p["service_id"] for p in r["pendentes"]]), (False, [3]))
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 3, "PS-3", 2, ANA, hoje=HOJE)       # nao barra mais
        self.assertTrue(ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)["ok"])
        # e marcar nao carregado de novo tira de novo
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'PENDENTE' WHERE service_id = 3"); self.conn.commit()
        ec.reabrir(self.conn, self.rota, ANA, hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 3, "Não coube", None, ANA, hoje=HOJE)
        tirar = _Tirar()
        self.assertTrue(ec.fechar(self.conn, self.rota, ANA, tirar=tirar, hoje=HOJE)["ok"])
        self.assertEqual(tirar.chamadas, [3])

    def test_rota_reenviada_com_o_nao_carregado_de_volta_fica_pendente(self):
        self.conn.execute("UPDATE nucleo_rotas SET rascunho_id = 55 WHERE id = ?", (self.rota,))
        self.resolver_tudo(); ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CANCELADA' WHERE id = ?", (self.rota,))
        nova = self.nova_rota("Bruno", 11, rascunho=55)
        for sid, cod in ((1, "PS-1"), (2, "PS-2"), (3, "PS-3")):
            self.parada(sid, cod, rota_id=nova)
        e = ec.estado_da_rota(self.conn, nova)
        self.assertEqual((e["estado"], e["faltam"]), ("PENDENTE", 1))

    def test_marca_feita_durante_o_fechamento_nao_fica_para_tras(self):
        self.resolver_tudo()
        outra = ec.conectar(self.db); self.addCleanup(outra.close)
        tirar = _TirarComEfeito(lambda: ec.marcar_nao_carregado(outra, self.rota, 2, "Não coube", None, BIA, hoje=HOJE))
        r = ec.fechar(self.conn, self.rota, ANA, tirar=tirar, hoje=HOJE)
        self.assertFalse(r["ok"])
        self.assertEqual(self.painel()["estado"], "CARREGANDO")
        ok = _Tirar()
        self.assertTrue(ec.fechar(self.conn, self.rota, ANA, tirar=ok, hoje=HOJE)["ok"])
        self.assertEqual(ok.chamadas, [2])

    def test_bipe_desfeito_durante_o_fechamento_nao_fecha_como_conferido(self):
        self.resolver_tudo()
        outra = ec.conectar(self.db); self.addCleanup(outra.close)
        tirar = _TirarComEfeito(lambda: ec.desfazer_bipe(outra, self.rota, "PS-1", BIA, numero=1, hoje=HOJE))
        r = ec.fechar(self.conn, self.rota, ANA, tirar=tirar, hoje=HOJE)
        self.assertEqual((r["ok"], [p["falta"] for p in r["pendentes"]]), (False, ["PS-1: faltam 1 de 2 caixas"]))
        self.assertEqual(self.painel()["estado"], "CARREGANDO")

    def test_rota_reenviada_sem_a_parada_marcada_fecha_normalmente(self):
        self.conn.execute("UPDATE nucleo_rotas SET rascunho_id = 55 WHERE id = ?", (self.rota,))
        for qr in self.qr1:
            ec.bipar(self.conn, self.rota, qr, ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 3, ANA, hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 3, "Não coube", None, ANA, hoje=HOJE)      # aberto, nao fechado
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CANCELADA' WHERE id = ?", (self.rota,))
        nova = self.nova_rota("Bruno", 11, rascunho=55)
        self.parada(1, "PS-1", rota_id=nova); self.parada(2, "PS-2", rota_id=nova)
        tirar = _Tirar()
        r = ec.fechar(self.conn, nova, ANA, tirar=tirar, hoje=HOJE)
        self.assertEqual((r["ok"], tirar.chamadas), (True, []))

    def test_parada_ja_cancelada_pelo_escritorio_nao_passa_pelo_tirar(self):
        self.resolver_tudo()
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE service_id = 3"); self.conn.commit()   # escritorio moveu o pedido
        tirar = _Tirar()
        r = ec.fechar(self.conn, self.rota, ANA, tirar=tirar, hoje=HOJE)
        self.assertEqual((r["ok"], tirar.chamadas), (True, []))
        self.assertEqual(self.conn.execute("SELECT status FROM nucleo_pedidos WHERE codigo = 'PS-3'").fetchone()[0], "EM_ROTA")
        self.assertIsNotNone(self.conn.execute(
            "SELECT removido_em FROM expedicao_carregamento_marcas WHERE service_id = 3 AND situacao = 'NAO_CARREGADO'").fetchone()[0])
        self.assertEqual(self.conn.execute("SELECT estado FROM expedicao_carregamentos WHERE rota_id = ?", (self.rota,)).fetchone()[0], "FECHADO")

    def test_rota_cancelada_nao_puxa_o_carregamento_de_volta(self):
        self.conn.execute("UPDATE nucleo_rotas SET rascunho_id = 77, status = 'CANCELADA' WHERE id = ?", (self.rota,))
        r2 = self.nova_rota("Bruno", 11, status="CANCELADA", rascunho=77)
        self.parada(1, "PS-1", rota_id=r2)
        self.conn.execute("INSERT INTO expedicao_carregamentos (rota_id, estado, aberto_em) VALUES (?, 'ABERTO', '2026-11-30 07:00:00')", (r2,)); self.conn.commit()
        ec.painel_da_rota(self.conn, self.rota, hoje=HOJE)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamentos WHERE rota_id = ?", (self.rota,)).fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamentos WHERE rota_id = ?", (r2,)).fetchone()[0], 1)

    def test_heranca_so_no_mesmo_dia(self):
        self.conn.execute("UPDATE nucleo_rotas SET rascunho_id = 55, status = 'CANCELADA', data_rota = '2026-11-27' WHERE id = ?", (self.rota,))
        self.conn.execute("INSERT INTO expedicao_carregamentos (rota_id, estado, aberto_em) VALUES (?, 'FECHADO', '2026-11-27 07:00:00')", (self.rota,)); self.conn.commit()
        nova = self.nova_rota("Bruno", 11, rascunho=55)
        self.parada(1, "PS-1", rota_id=nova)
        self.assertEqual(ec.estado_da_rota(self.conn, nova)["estado"], "SEM_CONFERENCIA")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expedicao_carregamentos WHERE rota_id = ?", (self.rota,)).fetchone()[0], 1)


class TestSelos(Base):
    def test_textos_por_estado(self):
        self.conn.execute("UPDATE nucleo_rotas SET vuupt_route_id = 501 WHERE id = ?", (self.rota,))
        self.parada(1, "PS-1"); self.parada(2, "PS-2"); self.parada(3, "PS-3")
        qr = self.etiquetar("PS-1", 2)
        selo = lambda: ec.selos_por_vuupt_route_id(self.conn, [501, 999])
        self.assertEqual(selo(), {501: {"estado": "SEM_CONFERENCIA", "texto": "Sem conferência", "cor": "cinza", "detalhes": []}})
        ec.bipar(self.conn, self.rota, qr[0], ANA, hoje=HOJE)
        self.assertEqual((selo()[501]["texto"], selo()[501]["cor"]), ("Carregando · 1 de 2 caixas", "amarelo"))
        ec.digitar_caixa(self.conn, self.rota, "PS-1", 2, ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 3, ANA, hoje=HOJE)
        ec.marcar_nao_carregado(self.conn, self.rota, 3, "Não coube", None, ANA, hoje=HOJE)
        ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        s = selo()[501]
        self.assertEqual((s["texto"], s["cor"], s["detalhes"]),
                         ("Carregamento conferido · 2 caixas · 1 pedido sem etiqueta · 1 não carregado", "verde", ["1 pedido sem etiqueta", "1 não carregado", "1 caixa digitada"]))
        self.parada(8, "PS-8")
        self.assertEqual(selo()[501]["texto"], "Falta 1 pedido")

    def test_selo_mostra_sem_etiqueta_mesmo_sem_nenhuma_caixa_e_carregando(self):
        self.conn.execute("UPDATE nucleo_rotas SET vuupt_route_id = 501 WHERE id = ?", (self.rota,))
        self.parada(1, "PS-1"); self.parada(2, "PS-2")
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 1, "PS-1", 3, ANA, hoje=HOJE)
        ec.confirmar_sem_etiqueta(self.conn, self.rota, 2, "PS-2", 3, ANA, hoje=HOJE)
        ec.fechar(self.conn, self.rota, ANA, tirar=_Tirar(), hoje=HOJE)
        self.assertEqual(ec.selos_por_vuupt_route_id(self.conn, [501])[501]["texto"],
                         "Carregamento conferido · 0 caixas · 2 pedidos sem etiqueta")

    def test_saiu_sem_conferencia_e_rota_so_de_coleta(self):
        self.conn.execute("UPDATE nucleo_rotas SET vuupt_route_id = 501, status = 'EM_ROTA' WHERE id = ?", (self.rota,))
        self.parada(1, "PS-1")
        so_coleta = self.nova_rota("Bruno", 11, vuupt=502); self.parada(9, "COLETA QUATRO ESTRELAS", rota_id=so_coleta)
        s = ec.selos_por_vuupt_route_id(self.conn, [501, 502])
        self.assertEqual((s[501]["texto"], s[501]["cor"]), ("Saiu sem conferência", "vermelho"))
        self.assertNotIn(502, s)


class TestSairamSemConferencia(Base):
    AGORA = datetime(2026, 11, 30, 6, 12)

    def sair(self, rota_id, quando):
        self.conn.execute("UPDATE nucleo_rotas SET status = 'EM_ROTA', iniciada_em = ? WHERE id = ?", (quando, rota_id)); self.conn.commit()

    def test_so_rota_de_hoje_que_saiu_ha_pouco_sem_conferencia_e_ainda_nao_avisada(self):
        self.parada(1, "PS-1"); qr = self.etiquetar("PS-1", 2)
        ec.bipar(self.conn, self.rota, qr[0], ANA, hoje=HOJE)
        conferida = self.nova_rota("Conferida", 11); self.parada(2, "PS-2", rota_id=conferida)
        ec.confirmar_sem_etiqueta(self.conn, conferida, 2, "PS-2", 1, ANA, hoje=HOJE); ec.fechar(self.conn, conferida, ANA, hoje=HOJE)
        antiga = self.nova_rota("Antiga", 12); self.parada(3, "PS-3", rota_id=antiga)
        coleta = self.nova_rota("Coleta", 13); self.parada(4, "COLETA QUATRO ESTRELAS", rota_id=coleta)
        nao_saiu = self.nova_rota("Parada", 14); self.parada(5, "PS-5", rota_id=nao_saiu)
        for rota_id, quando in ((self.rota, "2026-11-30 06:05:00"), (conferida, "2026-11-30 06:06:00"),
                                (antiga, "2026-11-30 04:30:00"), (coleta, "2026-11-30 06:07:00")):
            self.sair(rota_id, quando)
        achadas = ec.rotas_que_sairam_sem_conferencia(self.conn, agora=self.AGORA)
        self.assertEqual([(r["rota_id"], r["motorista"], r["estado"], r["caixas_bipadas"], r["caixas_esperadas"]) for r in achadas],
                         [(self.rota, "João Silva", "CARREGANDO", 1, 2)])
        ec.marcar_avisadas(self.conn, [self.rota], agora=self.AGORA)
        self.assertEqual(ec.rotas_que_sairam_sem_conferencia(self.conn, agora=self.AGORA), [])

    def test_janela_cobre_o_atraso_do_sync(self):
        # a sincronizacao das rotas roda a cada 30 min: a rota so chega ao banco (e ao aviso) bem depois de sair
        self.parada(1, "PS-1")
        r2 = self.nova_rota("Ha 100 min", 11); self.parada(2, "PS-2", rota_id=r2)
        self.sair(self.rota, "2026-11-30 05:32:00")        # 40 min antes de AGORA
        self.sair(r2, "2026-11-30 04:32:00")               # 100 min antes
        achadas = ec.rotas_que_sairam_sem_conferencia(self.conn, agora=self.AGORA)
        self.assertEqual([r["rota_id"] for r in achadas], [self.rota])

    def test_formatos_de_iniciada_em_e_rota_de_outro_dia(self):
        # app grava o ocorrido_em do aparelho (pode vir com 'T'); a Vuupt entra em hora local com espaco
        self.parada(1, "PS-1")
        r2 = self.nova_rota("Com T", 11); self.parada(2, "PS-2", rota_id=r2)
        r3 = self.nova_rota("Ontem", 12, data="2026-11-29"); self.parada(3, "PS-3", rota_id=r3)
        r4 = self.nova_rota("Futura", 13); self.parada(4, "PS-4", rota_id=r4)
        self.sair(self.rota, "2026-11-30 06:00:00"); self.sair(r2, "2026-11-30T06:10:30"); self.sair(r3, "2026-11-30 06:10:00")
        self.sair(r4, "2026-11-30 06:20:00")          # depois de 'agora': nao entra
        achadas = ec.rotas_que_sairam_sem_conferencia(self.conn, agora=self.AGORA)
        self.assertEqual([(r["rota_id"], r["estado"]) for r in achadas], [(self.rota, "SEM_CONFERENCIA"), (r2, "SEM_CONFERENCIA")])
        self.assertEqual(achadas[0]["placa"], None)

    def test_fechada_com_pendencia_avisa_como_pendente(self):
        self.parada(1, "PS-1"); qr = self.etiquetar("PS-1", 1)
        ec.bipar(self.conn, self.rota, qr[0], ANA, hoje=HOJE); ec.fechar(self.conn, self.rota, ANA, hoje=HOJE)
        self.parada(2, "PS-2"); self.etiquetar("PS-2", 1)          # entrou parada nova depois de fechar
        self.sair(self.rota, "2026-11-30 06:10:00")
        achadas = ec.rotas_que_sairam_sem_conferencia(self.conn, agora=self.AGORA)
        self.assertEqual([(r["rota_id"], r["estado"]) for r in achadas], [(self.rota, "PENDENTE")])


if __name__ == "__main__":
    unittest.main()

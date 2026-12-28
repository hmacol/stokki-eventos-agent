# -*- coding: utf-8 -*-
"""
test_ferramentas_consulta.py

Ferramentas de consulta do agente do assistente de WhatsApp: o que cada uma devolve e, sobretudo, o
que NAO devolve (pedido de outro dono, telefone, dinheiro, rota ainda nao liberada). SQLite temporario,
planilha de niveis falsa, "hoje" fixo. Nenhuma rede, nenhum config de verdade.
    py -3.11 -m unittest nucleo.test_ferramentas_consulta -v
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))

from nucleo import banco, casos_whatsapp as casos, espera_cliente as ec, ferramentas_assistente as fer  # noqa: E402
from nucleo import oferta_detalhe, ofertas_rota_enviada, operacao, ponte_vuupt, rotas  # noqa: E402
from regras import complexidade_entrega as ce, ofertas_rota  # noqa: E402

HOJE = date(2026, 12, 28)   # segunda-feira
AMANHA = HOJE + timedelta(days=1)
DEPOIS = HOJE + timedelta(days=2)   # dia em que o AGENT ainda nao tem rota
AGORA = datetime(2026, 12, 28, 10, 0)
VESPERA_22H = datetime(2026, 12, 28, 22, 0)
SEXTA_COMUM = datetime(2026, 12, 18, 8, 0)
FERIADO_COM_PLACA_DO_DIA = datetime(2026, 12, 25, 8, 0)   # Natal numa sexta: placa final 9
AGENT, AGENT_2, OUTRO_AGENT, CPF = 4242, 4243, 9999, "12345678901"
CNPJ_NA_PLANILHA, CNPJ_FORA, CNPJ_AJUSTADO = "11222333000181", "99888777000166", "55444333000122"
NAO_PERTENCE = {"recusado": "pedido nao pertence a este grupo"}
NAO_LIBERADA = {"liberada": False, "aviso": "As rotas ficam visiveis a meia-noite."}


class _Data(date):
    @classmethod
    def today(cls):
        return HOJE


def _parada(ordem, codigo, sender_id=5):
    return {"ordem": ordem, "codigo": codigo, "titulo": "Cliente", "destinatario_nome": f"MERCADO {ordem}",
            "endereco": f"Rua {ordem}, 10, Moema, São Paulo - SP, 04000-000, Brasil", "latitude": -23.5,
            "longitude": -46.6, "volume_caixas": 1, "sender_id": sender_id, "service_id": 1000 + ordem}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.pasta = Path(self._tmp.name)
        db = self.pasta / "t.db"
        planilha = self.pasta / "niveis.xlsx"
        planilha.write_bytes(b"falsa")
        self.config = {"complexidade_entrega": {"planilha": str(planilha)}}
        self.ler_niveis = mock.Mock(side_effect=self._niveis)
        for alvo, nome, valor in (
                (banco, "DB_PATH", db), (ce, "_DB_PATH", db), (operacao, "date", _Data),
                (ofertas_rota_enviada, "date", _Data), (ponte_vuupt, "_config", {}),
                (ce, "carregar_niveis", self.ler_niveis),
                (ce, "carregar_horarios", lambda c: {CNPJ_NA_PLANILHA: ("08:00", "12:00")}),
                (fer.documentos_email, "PASTA_XML", self.pasta),
                (fer.documentos_email, "resolver_arquivo_local", self._arquivo)):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"CHAVES_SISTEMA_IGNORAR_TELA": "1"})
        env.start()
        self.addCleanup(env.stop)
        fer._planilha.cache_clear()
        self.conn = banco.conectar()
        self.addCleanup(self.conn.close)

        self.conn.execute("INSERT INTO bd_motoristas (AGENT_ID_VUUPT, NOME_MOTORISTA, CPF_MOTORISTA, PLACA, "
                          "TIPO_VEICULO, ATIVO, criado_em, atualizado_em) VALUES (?, 'João', ?, 'ABC1D29', 'FIORINO', "
                          "'SIM', 'x', 'x')", (AGENT, CPF))
        self.rota_hoje = self.rota(1, HOJE, AGENT, ["PS-100", "PS-200", "PS-CNPJ-FORA-DA-PLANILHA"])
        self.rota_amanha = self.rota(2, AMANHA, AGENT, ["PS-300"])
        self.rota_outro = self.rota(3, HOJE, OUTRO_AGENT, ["PS-999"], sender_id=8)
        self.pedido("PS-100", documento=CNPJ_NA_PLANILHA,
                    nota="Tel.11988887777 ou (11) 98888-7777/97777-6666. Cobrar R$ 98.765,43 na entrega, nota de "
                         "98765.43; cobrar 1.500,00 pedido 123")
        self.pedido("PS-200", documento="11.222.333/0001-81", nota="Doca 3",
                    agendamento_inicio="2026-12-28 14:00:00", horario_inicio="00:00", horario_fim="23:59")
        self.pedido("PS-CNPJ-FORA-DA-PLANILHA", documento=CNPJ_FORA)
        self.pedido("PS-999", documento=CNPJ_NA_PLANILHA, sender_id=8)
        self.pedido("PS-DELE", documento=CNPJ_NA_PLANILHA, status="ENTREGUE")
        self.pedido("PS-DE-OUTRO", documento=CNPJ_NA_PLANILHA, sender_id=8)

    # semente ------------------------------------------------------------------
    def rota(self, rid, dia, agent_id, codigos, sender_id=5):
        rota_id = rotas.materializar_rascunho({
            "id": rid, "data_alvo": dia.isoformat(), "nome": f"Rota #{rid}", "agent_id": agent_id,
            "motorista_nome": "João", "start_at": f"{dia.isoformat()} 07:00:00", "status": "RASCUNHO",
            "paradas": [_parada(n, c, sender_id) for n, c in enumerate(codigos, 1)]},
            banco.PROVEDOR_APP, conn=self.conn)
        self.conn.commit()
        return rota_id

    def pedido(self, codigo, documento=None, status="ABERTO", sender_id=5, **colunas):
        dados = {"codigo": codigo, "destinatario_codigo": documento, "status": status, "sender_id": sender_id,
                 "destinatario_telefone": "11988887777", "endereco": "Rua A, 10, Moema, São Paulo - SP",
                 "dados_json": json.dumps({"phone_number": "11988887777", "valor_nota": 98765.43}), **colunas}
        self.conn.execute(f"INSERT INTO nucleo_pedidos ({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                          tuple(dados.values()))
        self.conn.commit()

    def baixar(self, codigo, situacao="ENTREGUE", quando="2026-12-28 09:42:00", recebedor=None):
        p = self.conn.execute("SELECT id, rota_id FROM nucleo_paradas WHERE codigo = ?", (codigo,)).fetchone()
        self.conn.execute("UPDATE nucleo_paradas SET situacao = ?, completed_at = ? WHERE id = ?",
                          (situacao, quando, p["id"]))
        rotas.registrar_evento(self.conn, situacao, banco.ORIGEM_APP, quando, rota_id=p["rota_id"],
                               parada_id=p["id"], dados={"checklist": {"nome_recebedor": recebedor}})
        self.conn.commit()
        return p["id"]

    def _niveis(self, caminho):
        return ce.PorDocumento({CNPJ_NA_PLANILHA: 3}) if caminho else {}   # como carregar_niveis

    def _arquivo(self, nome):
        caminho = self.pasta / nome
        caminho.write_bytes(b"%PDF-")
        return caminho

    # contexto -----------------------------------------------------------------
    def _ctx(self, papel, agora=AGORA, agent_ids=(), sender_ids=(), motorista=None, config=None):
        caso_id = casos.abrir(self.conn, tipo="INTERNO", grupo_id="g@g.us", assunto="x", agora=agora)
        return fer.Contexto(
            conn=self.conn, config=self.config if config is None else config, caso=casos.obter(self.conn, caso_id),
            grupo={"grupo_id": "g@g.us", "grupo_nome": "G", "papel": papel, "agent_ids": list(agent_ids),
                   "telefones": {"1199990000"}, "motorista": motorista, "sender_ids": list(sender_ids)},
            agora=agora, envio_real=False, enviar=lambda *a: self.fail("consulta nao envia"))

    def ctx(self, agent_ids=(AGENT,), **kw):
        return self._ctx("MOTORISTA", agent_ids=agent_ids,
                         motorista={"cpf": CPF, "nome": "João", "agent_id": AGENT}, **kw)

    def ctx_embarcador(self, sender_ids, **kw):
        return self._ctx("EMBARCADOR", sender_ids=sender_ids, **kw)

    def ctx_tratativas(self):
        return self._ctx("TRATATIVAS")


class TestMotorista(Base):
    def test_rota_de_amanha_antes_da_meia_noite_nao_e_zero_entregas(self):
        r = fer.consultar_motorista(self.ctx(agora=VESPERA_22H))
        self.assertEqual(r["rota_amanha"], {"liberada": False, "aviso": "As rotas ficam visiveis a meia-noite."})

    def test_rodizio_nao_vale_em_feriado(self):
        self.assertFalse(fer.consultar_motorista(self.ctx(agora=FERIADO_COM_PLACA_DO_DIA))["rodizio_hoje"])

    def test_rodizio_vale_no_mesmo_dia_da_semana_sem_feriado(self):
        self.assertTrue(fer.consultar_motorista(self.ctx(agora=SEXTA_COMUM))["rodizio_hoje"])

    def test_ficha_completa(self):
        operacao.definir_disponibilidade(self.conn, AGENT, AMANHA, AMANHA, False, "médico")
        r = fer.consultar_motorista(self.ctx())
        self.assertEqual((r["nome"], r["veiculo"], r["placa"], r["rodizio_horarios"]),
                         ("João", "Fiorino", "ABC1D29", "7h-10h e 17h-20h"))
        self.assertEqual(r["presenca"], [{"dia": "29/12/2026 (terça-feira)", "disponivel": False, "motivo": "médico"}])
        self.assertEqual(r["rota_hoje"], {"liberada": True, "nome": "Rota #1", "saida": "07:00",
                                          "situacao": "PLANEJADA", "paradas": 3, "entregues": 0, "insucessos": 0})
        json.dumps(r)

    def test_dia_sem_rota_e_nulo(self):
        self.assertIsNone(fer.consultar_motorista(self.ctx(agora=SEXTA_COMUM))["rota_hoje"])

    def test_segunda_rota_do_dia_nao_some(self):
        self.rota(4, HOJE, AGENT_2, ["PS-400"])
        r = fer.consultar_motorista(self.ctx(agent_ids=(AGENT, AGENT_2)))["rota_hoje"]
        self.assertEqual([o["nome"] for o in r["outras_rotas"]], ["Rota #4"])

    def test_dupla_no_mesmo_agente_nao_pega_o_carro_do_outro(self):
        self.conn.execute("UPDATE bd_motoristas SET CPF_MOTORISTA = '99999999999'")
        r = fer.consultar_motorista(self.ctx())
        self.assertEqual((r["placa"], r["veiculo"], r["rodizio_hoje"]), (None, None, False))


class TestRota(Base):
    def test_paradas_e_pendencias(self):
        self.baixar("PS-100")
        r = fer.consultar_rota(self.ctx(), "HOJE")
        self.assertEqual(r["paradas"][0], {"ordem": 1, "codigo": "PS-100", "destinatario": "MERCADO 1",
                                           "bairro": "Moema", "situacao": "ENTREGUE", "canhoto": "SEM_FOTO"})
        self.assertIsNone(r["paradas"][1]["canhoto"])
        self.assertEqual([(p["codigo"], p["tipo"]) for p in r["pendencias"]],
                         [("PS-100", "ENTREGUE_SEM_CANHOTO"), ("PS-200", "SEM_BAIXA"),
                          ("PS-CNPJ-FORA-DA-PLANILHA", "SEM_BAIXA")])
        json.dumps(r)

    def test_canhoto_do_app_conta_mesmo_sem_servico_na_vuupt(self):
        parada_id = self.baixar("PS-100")
        self.conn.execute("UPDATE nucleo_paradas SET service_id = NULL WHERE id = ?", (parada_id,))
        self.conn.execute("INSERT INTO nucleo_comprovantes (parada_id, tipo) VALUES (?, 'CANHOTO')", (parada_id,))
        r = fer.consultar_rota(self.ctx(), "HOJE")
        self.assertEqual(r["paradas"][0]["canhoto"], "OK")
        self.assertNotIn("PS-100", [p["codigo"] for p in r["pendencias"]])

    def test_parada_no_local_nao_se_confunde_com_em_rota(self):
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'EM_ROTA' WHERE codigo = 'PS-200'")
        self.assertEqual(fer.consultar_rota(self.ctx(), "HOJE")["paradas"][1]["situacao"], "NO_LOCAL")

    def test_amanha_nao_liberada_nao_mostra_nada(self):
        r = fer.consultar_rota(self.ctx(), "AMANHA")
        self.assertEqual(r, {"dia": "29/12/2026 (terça-feira)", **NAO_LIBERADA})

    def test_amanha_sem_rota_ainda_lembra_da_meia_noite(self):
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CANCELADA' WHERE id = ?", (self.rota_amanha,))
        r = fer.consultar_rota(self.ctx(), "AMANHA")
        self.assertEqual(r["paradas"], [])
        self.assertIn("meia-noite", r["aviso"])

    def test_duas_rotas_no_dia_dizem_de_qual_e_a_parada(self):
        self.rota(4, HOJE, AGENT_2, ["PS-400"])
        r = fer.consultar_rota(self.ctx(agent_ids=(AGENT, AGENT_2)), "HOJE")
        self.assertEqual({p["codigo"]: p["rota"] for p in r["paradas"]}["PS-400"], "Rota #4")


class TestPedido(Base):
    def test_pedido_de_outro_motorista_e_recusado(self):
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-999"), {"recusado": "pedido nao pertence a este grupo"})

    def test_pedido_inexistente_tem_a_mesma_recusa(self):
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-0"), NAO_PERTENCE)
        self.assertEqual(fer.consultar_pedido(self.ctx(), ""), NAO_PERTENCE)

    def test_embarcador_so_ve_pedido_dele(self):
        self.assertIn("recusado", fer.consultar_pedido(self.ctx_embarcador(sender_ids=[5]), "PS-DE-OUTRO"))
        self.assertEqual(fer.consultar_pedido(self.ctx_embarcador(sender_ids=[5]), "PS-DELE")["situacao"], "ENTREGUE")

    def test_grupo_economico_ve_os_pedidos_de_todos_os_remetentes_dele(self):
        ctx = self.ctx_embarcador(sender_ids=[5, 8])
        self.assertNotIn("recusado", fer.consultar_pedido(ctx, "PS-DE-OUTRO"))
        self.assertNotIn("recusado", fer.consultar_pedido(ctx, "PS-DELE"))
        self.assertEqual(fer.consultar_pedido(self.ctx_embarcador(sender_ids=[]), "PS-DELE"), NAO_PERTENCE)

    def test_pedido_nao_devolve_telefone_nem_valor(self):
        r = fer.consultar_pedido(self.ctx(), "PS-100")
        self.assertEqual(r["nivel"], {"valor": 3, "provisorio": False})
        bruto = json.dumps(r, ensure_ascii=False)
        for proibido in ("11988887777", "988887777", "98888-7777", "98765.43", "98765,43", "98.765,43",
                         "7777-6666", "1.500"):
            self.assertNotIn(proibido, bruto)

    def test_sem_documento_do_destinatario_nao_ha_nivel(self):
        self.conn.execute("UPDATE nucleo_pedidos SET destinatario_codigo = NULL WHERE codigo = 'PS-100'")
        self.assertIsNone(fer.consultar_pedido(self.ctx(), "PS-100")["nivel"])

    def test_so_saem_os_campos_da_lista(self):
        for codigo in ("PS-100", "PS-200"):
            self.assertEqual(set(fer.consultar_pedido(self.ctx(), codigo)), {
                "codigo", "endereco", "horario_recebimento", "observacoes", "agendamento", "dias_que_recebe",
                "nivel", "situacao", "entregue_em", "recebedor", "documentos"})

    def test_telefone_e_dinheiro_saem_do_texto_livre(self):
        self.baixar("PS-100", recebedor="Maria 11 97777-6666")
        r = fer.consultar_pedido(self.ctx(), "PS-100")
        self.assertEqual(r["observacoes"], "Tel.[omitido] ou [omitido]. Cobrar R$ [omitido] na entrega, "
                                           "nota de [omitido]; cobrar [omitido] pedido [omitido]")
        self.assertEqual(r["recebedor"], "Maria [omitido]")

    def test_nivel_provisorio_e_marcado(self):
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-CNPJ-FORA-DA-PLANILHA")["nivel"],
                         {"valor": 2, "provisorio": True})

    def test_pedido_completo(self):
        ce.definir_ajuste_manual(CNPJ_AJUSTADO, 4, "09:00", "11:00", [0, 2])
        r = fer.consultar_pedido(self.ctx(), "#ps-200")
        self.assertEqual((r["codigo"], r["nivel"], r["horario_recebimento"], r["dias_que_recebe"], r["agendamento"]),
                         ("PS-200", {"valor": 3, "provisorio": False}, "08:00 às 12:00",
                          "sem restrição cadastrada", "28/12/2026 às 14:00"))
        self.assertEqual((r["situacao"], r["entregue_em"], r["recebedor"], r["observacoes"]),
                         ("PENDENTE", None, None, "Doca 3"))
        self.conn.execute("UPDATE nucleo_pedidos SET destinatario_codigo = ? WHERE codigo = 'PS-200'", (CNPJ_AJUSTADO,))
        r = fer.consultar_pedido(self.ctx(), "PS-200")
        self.assertEqual((r["nivel"], r["horario_recebimento"], r["dias_que_recebe"]),
                         ({"valor": 4, "provisorio": False}, "09:00 às 11:00", "Segunda, Quarta"))

    def test_entrega_com_hora_e_recebedor(self):
        self.baixar("PS-200", recebedor="José")
        r = fer.consultar_pedido(self.ctx(), "PS-200")
        self.assertEqual((r["situacao"], r["entregue_em"], r["recebedor"]), ("ENTREGUE", "28/12/2026 às 09:42", "José"))

    def test_documentos_dizem_so_se_existem(self):
        self.conn.execute("CREATE TABLE documentos_processados (hash_conteudo TEXT, tipo TEXT, nome_arquivo TEXT, "
                          "numero_nf TEXT, numero_parcela INTEGER, processado_em TEXT, status TEXT, codigo_pedido TEXT)")
        self.conn.execute("INSERT INTO documentos_processados VALUES ('h', 'Boleto', 'b.pdf', '10', 1, 'x', 'ENVIADO', "
                          "'PS-200')")
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-200")["documentos"],
                         [{"tipo": "XML", "existe": False}, {"tipo": "DANFE", "existe": False},
                          {"tipo": "BOLETO", "existe": True}])

    def test_planilha_e_lida_uma_vez_por_rodada(self):
        for _ in range(3):
            fer.consultar_pedido(self.ctx(), "PS-200")
        self.assertEqual(self.ler_niveis.call_count, 1)

    def test_fonte_de_nivel_indisponivel_deixa_o_nivel_provisorio(self):
        r = fer.consultar_pedido(self.ctx(config={}), "PS-200")
        self.assertEqual(r["nivel"], {"valor": 2, "provisorio": True})
        fer._planilha.cache_clear()
        self.ler_niveis.side_effect = ValueError("planilha quebrada")
        with self.assertLogs(fer.logger, "WARNING"):
            r = fer.consultar_pedido(self.ctx(), "PS-200")
        self.assertEqual(r["nivel"], {"valor": 2, "provisorio": True})
        fer._planilha.cache_clear()
        self.ler_niveis.side_effect = self._niveis
        with mock.patch.object(ce, "carregar_ajustes_manuais", side_effect=OSError), \
                self.assertLogs(fer.logger, "WARNING"):
            r = fer.consultar_pedido(self.ctx(), "PS-200")
        self.assertEqual((r["nivel"], r["dias_que_recebe"]), ({"valor": 3, "provisorio": True}, None))

    def test_qualquer_agente_do_grupo_e_so_rota_do_dia(self):
        self.rota(4, HOJE, AGENT_2, ["PS-400"])
        self.rota(5, HOJE - timedelta(days=1), AGENT, ["PS-500"])
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-400"), NAO_PERTENCE)
        self.assertNotIn("recusado", fer.consultar_pedido(self.ctx(agent_ids=(AGENT, AGENT_2)), "PS-400"))
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-500"), NAO_PERTENCE)

    def test_pedido_de_rota_nao_liberada_tem_a_mesma_recusa_ate_a_meia_noite(self):
        self.assertEqual(fer.consultar_pedido(self.ctx(agora=VESPERA_22H), "PS-300"), NAO_PERTENCE)
        meia_noite = datetime.combine(AMANHA, datetime.min.time())
        with mock.patch.object(_Data, "today", return_value=AMANHA):
            self.assertEqual(fer.consultar_pedido(self.ctx(agora=meia_noite), "PS-300")["situacao"], "PENDENTE")

    def test_parada_cancelada_ou_rota_cancelada_deixa_de_ser_dele(self):
        self.conn.execute("UPDATE nucleo_paradas SET situacao = 'CANCELADA' WHERE codigo = 'PS-200'")
        self.conn.execute("UPDATE nucleo_rotas SET status = 'CANCELADA' WHERE id = ?", (self.rota(4, HOJE, AGENT, ["PS-400"]),))
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-200"), NAO_PERTENCE)
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-400"), NAO_PERTENCE)

    def test_motorista_nao_ve_a_entrega_feita_por_outro_no_mesmo_codigo(self):
        self.rota(4, HOJE - timedelta(days=1), OUTRO_AGENT, ["PS-400"])
        self.baixar("PS-400", situacao="PARCIAL", quando="2026-12-27 09:00:00", recebedor="Ana")
        self.rota(5, HOJE, AGENT, ["PS-400"])
        r = fer.consultar_pedido(self.ctx(), "PS-400")
        self.assertEqual((r["situacao"], r["entregue_em"], r["recebedor"]), ("PENDENTE", None, None))

    def test_parada_com_dois_pedidos_vale_para_cada_um(self):
        self.rota(4, HOJE, AGENT, ["#PS-601, #PS-602"])
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-602")["situacao"], "PENDENTE")

    def test_pedido_agrupado_usa_o_cadastro_do_proprio_pedido(self):
        self.rota(4, HOJE, AGENT, ["PS-601, PS-602"])
        self.pedido("PS-601", documento=CNPJ_NA_PLANILHA, nota="Doca 9", agendamento_inicio="2026-12-28 14:00:00",
                    status="CANCELADO")   # a linha propria morre quando o servico e agrupado: vale a parada
        r = fer.consultar_pedido(self.ctx(), "PS-601")
        self.assertEqual((r["nivel"], r["observacoes"], r["agendamento"], r["horario_recebimento"], r["situacao"]),
                         ({"valor": 3, "provisorio": False}, "Doca 9", "28/12/2026 às 14:00", "08:00 às 12:00",
                          "PENDENTE"))

    def test_pedido_agrupado_sem_linha_propria_usa_a_do_grupo(self):
        self.rota(4, HOJE, AGENT, ["PS-601, PS-602"])
        self.pedido("PS-601, PS-602", nota="Doca 7")
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-601")["observacoes"], "Doca 7")

    def test_parada_antiga_com_codigo_cru_e_recusada_sem_quebrar(self):
        rota_id = self.rota(4, HOJE, AGENT, ["PS-700"])
        self.conn.execute("UPDATE nucleo_paradas SET codigo = ' ps-700' WHERE rota_id = ?", (rota_id,))
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-700"), NAO_PERTENCE)

    def test_cancelado_no_nucleo_vence_a_parada_aberta(self):
        self.conn.execute("UPDATE nucleo_pedidos SET status = 'CANCELADO' WHERE codigo = 'PS-200'")
        self.assertEqual(fer.consultar_pedido(self.ctx(), "PS-200")["situacao"], "CANCELADO")


class TestOfertasEDespesas(Base):
    def oferta(self, rascunho_id=77, agent_id=AGENT, dia=DEPOIS):
        ofertas_rota_ddl(self.conn)
        self.conn.execute(
            "INSERT INTO ofertas_rota (rascunho_id, data_alvo, resumo_json, agent_ids_elegiveis, criado_em) "
            "VALUES (?, ?, ?, ?, 'x')",
            (rascunho_id, dia.isoformat(), json.dumps({"regiao": "ZONA SUL", "total_paradas": 8}),
             json.dumps([agent_id])))
        self.conn.commit()

    def test_ofertas_so_no_grupo_do_motorista(self):
        self.assertIn("recusado", fer.consultar_ofertas(self.ctx_embarcador(sender_ids=[5])))

    def test_oferta_sai_com_regiao_entregas_e_valor(self):
        self.oferta()
        self.config["google_maps"] = {"api_key": "chave-falsa"}
        with mock.patch.object(oferta_detalhe, "detalhe",
                               return_value={"valor_aproximado": 1350.5, "saida": "07:00", "paradas": ["x"]}) as det:
            r = fer.consultar_ofertas(self.ctx())
        det.assert_called_once_with(self.conn, AGENT, 77, "chave-falsa")
        self.assertEqual(r, {"abertas": [{"dia": "30/12/2026 (quarta-feira)", "regiao": "ZONA SUL", "entregas": 8,
                                          "saida": "07:00", "valor": "R$ 1.350,50", "situacao": "ABERTA"}],
                             "minhas": []})

    def test_sem_chave_de_mapa_o_valor_nao_e_inventado(self):
        self.oferta()
        with mock.patch.object(oferta_detalhe, "detalhe") as det:
            self.assertIsNone(fer.consultar_ofertas(self.ctx())["abertas"][0]["valor"])
        det.assert_not_called()

    def test_oferta_de_dia_em_que_ele_ja_tem_rota_nao_aparece(self):
        self.oferta(dia=AMANHA)   # mesma regra do app: quem ja tem rota no dia nao ve a oferta (Hugo, 27/12)
        self.assertEqual(fer.consultar_ofertas(self.ctx()), {"abertas": [], "minhas": []})

    def test_oferta_de_outro_motorista_nao_aparece(self):
        self.oferta(agent_id=OUTRO_AGENT)
        self.assertEqual(fer.consultar_ofertas(self.ctx()), {"abertas": [], "minhas": []})

    def test_mesma_oferta_para_dois_agentes_do_grupo_sai_uma_vez(self):
        self.oferta()
        self.conn.execute("UPDATE ofertas_rota SET agent_ids_elegiveis = ?", (json.dumps([AGENT, AGENT_2]),))
        self.assertEqual(len(fer.consultar_ofertas(self.ctx(agent_ids=(AGENT, AGENT_2)))["abertas"]), 1)

    def test_despesas_so_as_dele(self):
        for agent, valor in ((AGENT, 12.5), (OUTRO_AGENT, 99)):   # a rota trocou de motorista no meio do dia
            self.conn.execute("INSERT INTO nucleo_pedagios (rota_id, agent_id, valor_informado, enviado_em) "
                              "VALUES (?, ?, ?, '2026-12-28 09:00:00')", (self.rota_hoje, agent, valor))
        r = fer.consultar_despesas(self.ctx())
        self.assertEqual(r["despesas"], [{
            "rota": "Rota #1", "dia": "28/12/2026 (segunda-feira)", "tipo": "Pedágio", "pedido": None,
            "descricao": None, "valor_informado": "R$ 12,50", "valor_aprovado": None, "situacao": "PENDENTE",
            "observacao": None, "enviada_em": "28/12/2026 às 09:00"}])
        self.assertIn("recusado", fer.consultar_despesas(self.ctx_embarcador(sender_ids=[5])))


class TestFronteira(Base):
    def test_tratativas_nao_consulta_nada(self):
        ctx = self.ctx_tratativas()
        for r in (fer.consultar_motorista(ctx), fer.consultar_rota(ctx, "HOJE"), fer.consultar_pedido(ctx, "PS-100"),
                  fer.consultar_ofertas(ctx), fer.consultar_despesas(ctx)):
            self.assertEqual(list(r), ["recusado"])
            self.assertTrue(r["recusado"])

    def test_embarcador_nao_consulta_motorista_nem_rota(self):
        ctx = self.ctx_embarcador(sender_ids=[5])
        self.assertIn("recusado", fer.consultar_motorista(ctx))
        self.assertIn("recusado", fer.consultar_rota(ctx, "HOJE"))

    def test_esquemas_sao_estritos(self):
        for f in fer.CONSULTAS:
            self.assertIs(f["strict"], True); self.assertIs(f["input_schema"]["additionalProperties"], False)

    def test_cada_esquema_tem_a_sua_funcao(self):
        self.assertEqual([f["name"] for f in fer.CONSULTAS],
                         ["consultar_motorista", "consultar_rota", "consultar_pedido", "consultar_ofertas",
                          "consultar_despesas"])
        for f in fer.CONSULTAS:
            self.assertTrue(callable(getattr(fer, f["name"])))
            self.assertEqual(sorted(f["input_schema"]["required"]), sorted(f["input_schema"]["properties"]))

    def test_importar_nao_arrasta_o_app_do_painel(self):
        codigo = "import sys, nucleo.ferramentas_assistente; print('flask' in sys.modules, 'painel_agentes' in sys.modules)"
        saida = subprocess.run([sys.executable, "-c", codigo], cwd=_RAIZ, capture_output=True, text=True, check=True)
        self.assertEqual(saida.stdout.split(), ["False", "False"])

    def limpar(self, casos_):
        for texto, limpo in casos_.items():
            with self.subTest(texto):
                self.assertEqual(fer._sem_contato_nem_dinheiro(texto), limpo)

    def test_limpeza_de_telefone(self):
        x = "[omitido]"
        self.limpar({
            "Tel.11988887777": f"Tel.{x}", "Tel.98888-7777": f"Tel.{x}", "Contato-11988887777": f"Contato-{x}",
            "(11) 3333-4444/98888-7777": x, "11988887777/11977776666": x, "(11) 98888-7777/97777-6666": x,
            "tel 33334444": f"tel {x}", "ligar,11988887777": f"ligar,{x}", "Tel: 98888-7777 / 33334444": f"Tel: {x}",
            "Tel 3333-4444 ou 33335555": f"Tel {x} ou {x}", "11988887777/33334444": x,
            "tel:1133334444/33335555": f"tel:{x}", "Sala 2-1133334444": f"Sala {x}", "11 98888–7777": x,
            "tel33334444": f"tel{x}", "tels 33334444": f"tels {x}", "0800 123 4567": x, "08001234567": x,
            "+55 (11) 98888-7777": x, "123.456.789-09": x,
            # de rodadas anteriores
            "tel 11988887777": f"tel {x}", "011 3333-4444": x, "zap 9 8888-7777": f"zap {x}", "98888-7777": x,
            "Maria,98888-7777": f"Maria,{x}", "Tel.3333-4444": f"Tel.{x}", "fone: 3333 4444": f"fone: {x}",
            "(11) 3333-4444/3333-5555": x, "contato Ana 33334444 ou 33335555": f"contato Ana {x} ou {x}",
            # caractere invisivel no meio do numero, e data ou hora ao lado
            "11 98888\u200b7777": x, "28/12 1133334444": f"28/12 {x}", "11/9-8888-7777": f"11/9-{x}",
            "11.9.8888-7777": x, "14:00 98888-7777": f"14:00 {x}",
            # 14 digitos corridos sem digito verificador de CNPJ
            "55011988887777": x, "12345678000190": x,
            # qualquer separador que nao seja letra nem digito, e digito em outra grafia
            "98888,7777": x, "98888_7777": x, "98888:7777": x, "98888 - 7777": x, "98888\u22127777": x,
            "9·8·8·8·8·7·7·7·7": x, "９８８８８-７７７７": x, "98888\n7777": x,
            "".join(d + "\ufe0f\u20e3" for d in "11988887777"): x, "NF 12345, 67890": f"NF {x}"})

    def test_limpeza_de_dinheiro(self):
        x = "[omitido]"
        self.limpar({
            "cobrar 1500.00": f"cobrar {x}", "98765.43": x, "valor 1500": f"valor {x}", "500,00/1000,00": x,
            "pagar 1.500,00/1.800,00": f"pagar {x}", "cobrar 1500,00/2": f"cobrar {x}/{x}",
            "28/12-1500,00": f"28/12-{x}", "cobrar 1500,00 pedido 123": f"cobrar {x} pedido {x}",
            "cobrar 1500,00 notas em anexo": f"cobrar {x} notas em anexo", "taxa 80,00 pallet": f"taxa {x} pallet",
            "descarga 150,00 caixa": f"descarga {x} caixa", "Cobrar 1.500,00 NF 1234": f"Cobrar {x} NF {x}",
            "cobrar 1.500,00 dia 28/12": f"cobrar {x} dia 28/12", "1.500,00/2.000,00": x,
            "valores 1500 e 2000": f"valores {x} e {x}", "cobrar 1500/2000": f"cobrar {x}",
            "valor 1500/2000": f"valor {x}", "frete 1500": f"frete {x}", "total 1500": f"total {x}",
            "R$ 80": f"R$ {x}", "80 reais": f"{x} reais",
            # de rodadas anteriores
            "R$1500 na hora": f"R${x} na hora", "cobrar 1.500,00": f"cobrar {x}", "98.765,43": x,
            "receber 1.500": f"receber {x}",
            # as regras se somam: nenhuma deixa sobra da outra; palavra no singular e faixa que nao e hora
            "100.000,00/200.000,00": x, "cobrar 1500 dia 28/12": f"cobrar {x} dia 28/12",
            "valor de 1500 a 2000": f"valor de {x} a {x}",
            "receber 3 notas, 1500": f"receber 3 notas, {x}", "receber de 8 às 12 e 1500": f"receber de 8 às 12 e {x}",
            "valor" + " :" * 20 + "1500": "valor" + " :" * 20 + x,
            # ate 3 palavras entre o anuncio e o primeiro numero
            "valor da nota: 1500": f"valor da nota: {x}", "cobrar do cliente 1500": f"cobrar do cliente {x}",
            "valor total da nota fiscal 1500": f"valor total da nota fiscal {x}",
            "cobrar 1.500,00 NF 1234": f"cobrar {x} NF {x}", "valor-1500": f"valor-{x}",
            "receber na doca 3": f"receber na doca {x}", "taxa de entrega no dia 5": f"taxa de entrega no dia {x}",
            # faixa so isenta depois de "receber"
            "valor de 10 a 20": f"valor de {x} a {x}", "taxa de 10 a 20": f"taxa de {x} a {x}",
            "receber valor de 10 a 20": f"receber valor de {x} a {x}",
            # pontuacao no meio, na mesma linha
            "Valor.: 1500": f"Valor.: {x}", "valor (1500)": f"valor ({x})", "Valor (R$): 1500": f"Valor (R$): {x}",
            "valor (nota) 1500": f"valor (nota) {x}", 'valor "1500"': f'valor "{x}"', "valor, 1500": f"valor, {x}",
            "cobrar (1500)": f"cobrar ({x})", "valor da nota - 1500": f"valor da nota - {x}",
            "cobrar dia 28/12 1500": f"cobrar dia 28/12 {x}", "valor PS-46 1500": f"valor PS-46 {x}",
            "receber na portaria, doca 3": f"receber na portaria, doca {x}",
            "cobrar do cliente. Doca 3": f"cobrar do cliente. Doca {x}",
            # excecao so depois de "receber" e "total", ate 3 digitos e sem outro numero em seguida
            "cobrar 1500 notas": f"cobrar {x} notas", "cobrar do cliente 3 caixas": f"cobrar do cliente {x} caixas",
            "taxa 80 pallet": f"taxa {x} pallet", "valor 2 kg": f"valor {x} kg", "frete 10 caixas": f"frete {x} caixas",
            "receber 1500 notas": f"receber {x} notas", "receber 2 notas 123": f"receber {x} notas {x}",
            "total 5 cx 10": f"total {x} cx {x}", "receber 10 a 20 reais": f"receber {x} a {x} reais",
            "receber R$ 10 a 20": f"receber R$ {x} a {x}", "total de 1200 caixas": f"total de {x} caixas",
            "total de 8 às 12": f"total de {x} às {x}",
            # alcance: todo numero ate 3 palavras depois do anuncio sai, e cada numero devolve o saldo
            "R$ 80/90": f"R$ {x}/{x}", "cobrar 3 caixas, 1500": f"cobrar {x} caixas, {x}",
            "cobrar 2 pallets e 1500": f"cobrar {x} pallets e {x}",
            "pagar 2 volumes / 1500": f"pagar {x} volumes / {x}",
            "frete 10 caixas, 1500": f"frete {x} caixas, {x}", "taxa 2 kg e 80": f"taxa {x} kg e {x}",
            "cobrar 2 horas e 150": f"cobrar {x} horas e {x}", "receber 1500 notas, 2000": f"receber {x} notas, {x}",
            "cobrar 3 notas 1500": f"cobrar {x} notas {x}", "cobrar 2 x 1500": f"cobrar {x} x {x}",
            "valor 1 500": f"valor {x} {x}", "receber 2 notas: 1500": f"receber {x} notas: {x}",
            "Cobrar 1.500,00 dia 28/12": f"Cobrar {x} dia 28/12",
            "valor 1 b c d 2 f g h 3 i j k l 4": f"valor {x} b c d {x} f g h {x} i j k l 4",
            "cobrar 28/12 14h 1500": f"cobrar 28/12 14h {x}", "cobrar 1500, receber 350": f"cobrar {x}, receber {x}",
            # a quebra de linha zera o saldo: o numero logo depois ainda sai
            "valor\n1500": f"valor\n{x}", "Valor:\n1500": f"Valor:\n{x}", "cobrar\n1500": f"cobrar\n{x}",
            "valor\r\n (1500)": f"valor\r\n ({x})",
            # numero colado em letra e hifen so fica quando e codigo de pedido (PS ou PE, sufixo -R/-C de 1 ou 2 digitos)
            "cobrar do cliente-1500": f"cobrar do cliente-{x}", "valor da nota-1500": f"valor da nota-{x}",
            "cobrar cliente–1500": f"cobrar cliente-{x}", "valor ps-1500": f"valor ps-{x}",
            "valor NOTAS-1500": f"valor NOTAS-{x}", "TAXA-80": f"TAXA-{x}", "valor 2PS-1500": f"valor {x}PS-{x}",
            "valor PS-1-R2 1500": f"valor PS-1-R2 {x}",
            # "receber" e "total" dentro de alcance aberto por palavra sempre dinheiro reabrem, mas sem excecao
            "valor a receber 3 caixas": f"valor a receber {x} caixas", "valor total 12 volumes": f"valor total {x} volumes",
            "frete a receber de 8 a 12": f"frete a receber de {x} a {x}", "valor a receber 350": f"valor a receber {x}",
            "cobrar frete, receber 2 pallets": f"cobrar frete, receber {x} pallets",
            "R$ a receber 2 pallets": f"R$ a receber {x} pallets",
            # formato protegido, codigo de pedido e "de", "e", "ou", "a" nao gastam saldo nem fecham o alcance
            "cobrar na entrega dia 28/12 1500": f"cobrar na entrega dia 28/12 {x}",
            "cobrar do cliente dia 28/12 1500": f"cobrar do cliente dia 28/12 {x}",
            "cobrar dia 28/12 na entrega 1500": f"cobrar dia 28/12 na entrega {x}",
            "Cobrar na entrega 28/12 as 1500": f"Cobrar na entrega 28/12 as {x}",
            "cobrar pedido PS-46954 dia 28/12 1500": f"cobrar pedido PS-46954 dia 28/12 {x}",
            "valor CNPJ 12.345.678/0001-90 da nota 1500": f"valor CNPJ 12.345.678/0001-90 da nota {x}",
            "cobrar 28/12 14h 10:00 30/12 5": f"cobrar 28/12 14h 10:00 30/12 {x}",
            "cobrar 1500\ne 2000": f"cobrar {x}\ne {x}", "cobrar 1500\nou 2000": f"cobrar {x}\nou {x}",
            "valores 1500,\ne 2000": f"valores {x},\ne {x}", "valor\ne 1500": f"valor\ne {x}",
            "receber 28/12 das 8h às 12h doca 3": f"receber 28/12 das 8h às 12h doca {x}",
            "cobrar frete e entregar na doca 3": f"cobrar frete e entregar na doca {x}",
            "valor PS-1 PS-2 PS-3 da doca 4": f"valor PS-1 PS-2 PS-3 da doca {x}",
            "cobrar a ou e de a ou e nota fiscal anexa 1500": f"cobrar a ou e de a ou e nota fiscal anexa {x}",
            "valor #PS-1-R2-C1 da nota fiscal 1500": f"valor #PS-1-R2-C1 da nota fiscal {x}",
            # so PS e PE sao codigo de pedido
            "VALOR DA NOTA-1500": f"VALOR DA NOTA-{x}", "COBRAR PIX-1500": f"COBRAR PIX-{x}",
            "valor NF-1500": f"valor NF-{x}", "valor R-1500": f"valor R-{x}", "valor PS-1-R1500": f"valor PS-1-R{x}",
            "valor PS-1-X2": f"valor PS-1-X{x}", "valor PS-123abc": f"valor PS-{x}abc", "valor PSA-1500": f"valor PSA-{x}",
            # "total a receber" e dinheiro
            "total a receber 10 a 20": f"total a receber {x} a {x}",
            "total a receber de 10 a 20": f"total a receber de {x} a {x}",
            "total a receber 15 kg": f"total a receber {x} kg", "total, receber 3 caixas": f"total, receber {x} caixas"})
        self.assertIsNone(fer._sem_contato_nem_dinheiro("  "))

    def test_limpeza_nao_estraga_formato_seguro(self):
        chave = "35261211222333000181550010000123451000012345"
        for texto in ("CNPJ 12.345.678/0001-90", "12345678000195", "CEP 04567-000", "Rua A, 123 - 04567-000",
                      "entregar dia 28/12/2026", "28.12.2026", f"NF-e {chave}",
                      " ".join(chave[i:i + 4] for i in range(0, 44, 4)), "Doca 9", "receber das 08:00-12:00",
                      "8h às 12h", "receber de 8 às 12", "receber 08 as 12", "receber de 8 a 12", "NF 1234",
                      "pedido PS-46954", "valor pedido PS-46954", "3 caixas 15,5 kg", "2 pallets", "peso 12,50 kg",
                      "andar 12 sala 3",
                      # de rodadas anteriores
                      "CEP 04000-000, nº 1234", "NF 123456 doca 3", "28/12/2026 às 14:00", "CNPJ 11222333000181",
                      "CEP: 04900-000, SP-01310-100", f"valor da chave {chave}", "valor CNPJ 11.222.333/0001-81",
                      "receber das 8h às 12h", "receber 14:00", "receber 3 caixas", "PS-46954-R1",
                      "receber 1 caixa", "receber até 14.30h", "Doca 3 – fundos",
                      # anuncio que nao alcanca: 4 palavras, outra linha, codigo, hora; quantidade depois de receber/total
                      "valor da nota fiscal anexa 5",
                      "cobrar do cliente\ndoca 3",
                      "receber 3 notas", "total de 12 volumes", "receber 2 pallets", "total 15 kg",
                      "receber 3 caixas e 2 pallets", "receber das 8 às 12", "valor do pedido PS-46954", "taxa 14:30",
                      "frete 14h",
                      # alcance: a 4a palavra e a palavra depois da quebra de linha fecham; o codigo de pedido fica
                      "cobrar frete do pedido PS-46954", "valor\ndoca 3", "taxa de entrega paga pelo cliente doca 3",
                      "receber dia 28/12 3 caixas", "valor pedido PS-1-R2", "valor do pedido PS-1-R2", "valor PE-123",
                      "pedido #PS-1-R2-C1", "valor PS-1-C1", "receber 3 caixas\n2 pallets", "receber 3 notas e 2 caixas",
                      # "total" dentro do alcance de "receber" continua ambiguo
                      "receber total de 12 volumes",
                      # o alcance sempre dinheiro ja fechou: "receber" abre outro, com excecao
                      "valor da nota fiscal anexa, receber 3 caixas"):
            with self.subTest(texto):
                self.assertEqual(fer._sem_contato_nem_dinheiro(texto), texto)

    def test_limpeza_corta_texto_longo(self):
        teto = fer.MAX_TEXTO_LIVRE
        self.assertEqual(fer._sem_contato_nem_dinheiro("a" * teto), "a" * teto)
        self.assertEqual(fer._sem_contato_nem_dinheiro("a" * (teto + 1)), "a" * teto + " [...]")
        # o corte no meio do telefone, ou antes de "reais", nao deixa o pedaco do numero passar
        for final in ("11988887777", "1500 reais"):
            for sobra in range(1, len(final)):
                texto = "a" * (teto - sobra - 1) + " " + final + " fim"
                with self.subTest(final=final, sobra=sobra):
                    self.assertNotRegex(fer._sem_contato_nem_dinheiro(texto), r"\d")
        self.assertLess(len(fer._sem_contato_nem_dinheiro("\ufdfa" * teto)), teto + 7)

    def test_limpeza_nao_trava_com_texto_hostil(self):
        hostis = {"R$: e 1 e": lambda n: "R$:" * (n // 7) + "1 e " * (n // 7), "R$:": lambda n: "R$:" * (n // 3),
                  "(": lambda n: "(" * n, "valor": lambda n: "valor " * (n // 6), "1 ": lambda n: "1 " * (n // 2),
                  "1-": lambda n: "1-" * (n // 2), "cobrar de": lambda n: "cobrar de " * (n // 10) + "1500",
                  "9": lambda n: "9" * n, "a1": lambda n: "a1" * (n // 2),
                  "cobrar 1": lambda n: "cobrar 1 " * (n // 9), "valor\\n": lambda n: "valor\n" * (n // 6)}
        for nome, gerar in hostis.items():
            for tamanho in (2000, 32000):
                with self.subTest(nome, tamanho=tamanho):
                    inicio = time.perf_counter()
                    fer._sem_contato_nem_dinheiro(gerar(tamanho))
                    self.assertLess(time.perf_counter() - inicio, 0.5)


def ofertas_rota_ddl(conn):
    """A tabela de ofertas como regras/ofertas_rota.py cria, no banco do teste."""
    with mock.patch.object(ofertas_rota, "_DB_PATH", banco.DB_PATH):
        ofertas_rota._conectar().close()


if __name__ == "__main__":
    unittest.main()

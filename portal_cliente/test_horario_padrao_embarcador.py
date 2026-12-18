# -*- coding: utf-8 -*-
"""Horário de recebimento padrão por embarcador no envio de pedidos do portal
(Hugo, 18/12): destinatário da Padrão Puro sem horário conhecido já sai
08:00-18:00, sem perguntar; ajuste (portal ou cadastro) continua valendo.

Rodar de dentro de portal_cliente/:  py -3.11 -m pytest test_horario_padrao_embarcador.py
"""
import sys
from pathlib import Path

import pytest

_AQUI = Path(__file__).parent
_RAIZ = _AQUI.parent
for _p in (_RAIZ, _AQUI):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import envio_pedidos as ep  # noqa: E402
from test_envio_planilha import _linha, _planilha  # noqa: E402

PADRAO_PURO = "50478796000160"
OUTRO = "12345678000195"
DEST = "12345678909"


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(ep, "DB_PATH", tmp_path / "dados.db")
    monkeypatch.setattr(ep, "_RAIZ", tmp_path)
    monkeypatch.setattr(ep, "PASTA_XMLS", tmp_path / "portal_envios")
    monkeypatch.setattr(ep, "PASTA_TEMP", tmp_path / "portal_envios" / "_temporarios")
    # nunca ler nem escrever na tabela real da roteirização
    import regras.complexidade_entrega as ce
    ajustes_gravados = []
    monkeypatch.setattr(ce, "definir_ajuste_manual", lambda *a, **k: ajustes_gravados.append(a))
    monkeypatch.setattr(ce, "carregar_ajustes_manuais", lambda: {})
    conn = ep.conectar()
    conn.execute("CREATE TABLE IF NOT EXISTS interno (cnpj_embarcador TEXT, apelido TEXT, nome_remetente TEXT, stkkc_id INTEGER, "
                 "sender_id INTEGER, email TEXT, notificar_email INTEGER)")
    conn.execute("INSERT INTO interno VALUES (?, 'PADRAO PURO', 'PADRAO PURO', 23, 12887364, 'x@y.z', 1)", (PADRAO_PURO,))
    conn.execute("INSERT INTO interno VALUES (?, 'EMB TESTE', 'EMB TESTE', 98, 1, 'x@y.z', 1)", (OUTRO,))
    conn.commit()
    yield conn, ajustes_gravados
    conn.close()


def _info(ambiente, embarcador):
    return ep.info_destinatarios(ambiente[0], embarcador, [{"destinatario_doc": DEST, "destinatario_nome": "Maria"}], {})[DEST]


def test_padrao_puro_destinatario_novo_ja_vem_8_as_18_sem_perguntar(ambiente):
    d = _info(ambiente, PADRAO_PURO)
    assert (d["horario_inicio"], d["horario_fim"]) == ("08:00", "18:00")
    assert d["conhecido"] is True and d["origem"] == "padrao"


def test_outro_embarcador_continua_perguntando(ambiente):
    d = _info(ambiente, OUTRO)
    assert d["conhecido"] is False and d["horario_inicio"] == "" and d["horario_fim"] == ""


def test_ajuste_do_cadastro_vence_o_padrao(ambiente, monkeypatch):
    monkeypatch.setattr(ep, "_horarios_conhecidos", lambda config, docs: {DEST: ("07:00", "12:00")})
    d = _info(ambiente, PADRAO_PURO)
    assert (d["horario_inicio"], d["horario_fim"], d["origem"]) == ("07:00", "12:00", "cadastro")


def test_ajuste_feito_no_portal_vence_o_padrao(ambiente):
    ep.gravar_destinatario(ambiente[0], PADRAO_PURO, DEST, "Maria", "09:00", "13:00", False, {})
    d = _info(ambiente, PADRAO_PURO)
    assert (d["horario_inicio"], d["horario_fim"], d["origem"]) == ("09:00", "13:00", "portal")


def _confirmar(conn, **item_extra):
    conteudo = _planilha([_linha(destinatario_doc="123.456.789-09", destinatario_nome="Maria")])
    pedidos, rejeitados = ep.ler_planilha(conteudo, "p.xlsx", PADRAO_PURO)
    assert rejeitados == []
    token_plan = ep.guardar_temporario(conteudo, "xlsx")
    tk = ep.guardar_temporario_pedido(pedidos[0], token_plan)
    return ep.confirmar_envios(conn, PADRAO_PURO, [{"token": tk, **item_extra}], "cliente", {}, "nenhuma")


def test_confirmar_sem_horario_grava_8_as_18_e_nao_cria_ajuste(ambiente):
    conn, ajustes_gravados = ambiente
    assert len(_confirmar(conn)) == 1
    envio = conn.execute("SELECT horario_inicio, horario_fim FROM portal_envios").fetchone()
    assert (envio["horario_inicio"], envio["horario_fim"]) == ("08:00", "18:00")
    # o padrão não vira cadastro do destinatário nem ajuste da roteirização
    assert conn.execute("SELECT COUNT(*) FROM portal_destinatarios").fetchone()[0] == 0
    assert ajustes_gravados == []


def test_confirmar_com_o_padrao_devolvido_pela_previa_nao_cria_ajuste(ambiente):
    """A prévia sempre manda de volta o horário que mostrou (08:00-18:00 já preenchido)."""
    conn, ajustes_gravados = ambiente
    assert len(_confirmar(conn, horario_inicio="08:00", horario_fim="18:00")) == 1
    assert conn.execute("SELECT COUNT(*) FROM portal_destinatarios").fetchone()[0] == 0
    assert ajustes_gravados == []


def test_confirmar_com_horario_trocado_na_previa_grava_o_ajuste(ambiente):
    conn, ajustes_gravados = ambiente
    assert len(_confirmar(conn, horario_inicio="10:00", horario_fim="14:00")) == 1
    dest = conn.execute("SELECT horario_inicio, horario_fim FROM portal_destinatarios").fetchone()
    assert (dest["horario_inicio"], dest["horario_fim"]) == ("10:00", "14:00")
    assert len(ajustes_gravados) == 1

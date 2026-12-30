# -*- coding: utf-8 -*-
"""
Definicao dos cadastros que tem tela (20/12, Hugo). Esquema lido na producao
(VPS) em 19-20/12. So entram tabelas que algum codigo realmente le: tela em
cima de tabela sem leitor nao controlaria nada (ver o desenho em
docs/superpowers/specs/2026-12-19-cadastros-telas-design.md).

Cadastro novo = uma definicao aqui + uma linha em acesso_telas.TELAS + um item
em AREAS_MENU (_menu_lateral_nav.html).
"""
import json
import re
import sys
from pathlib import Path

from cadastros_tabelas import Cadastro, Campo, ErroCadastro

sys.path.append(str(Path(__file__).parent.parent))   # append: nao pode passar na frente de painel_agentes
from regras import cidades_atendidas  # noqa: E402

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _validar_corte(d: dict) -> None:
    if not _HHMM.match(str(d.get("valor") or "").strip()):
        raise ErroCadastro("Horário do corte: use HH:MM (00:00 a 23:59).")


def _validar_checklist(d: dict) -> None:
    # Linhas antigas tem SELECAO sem opcoes, entao nao exigimos; so a forma quando preenchido.
    ops = d.get("opcoes")
    if ops:
        try:
            ok = isinstance(json.loads(ops), list)
        except ValueError:
            ok = False
        if not ok:
            raise ErroCadastro('Opções: escreva uma lista JSON, ex.: ["Sim","Não"].')


MOTIVOS_OCORRENCIA = Cadastro(
    slug="motivos-ocorrencia", tabela="motivos_ocorrencia", chave="id", chave_automatica=True,
    titulo="Motivos de ocorrência",
    descricao="Motivos de não entrega (os da Vuupt e os do app), a categoria de cada um e a ação padrão do sistema.",
    campos=(
        Campo("motivo_texto", "Motivo", obrigatorio=True),
        Campo("categoria", "Categoria", tipo="opcoes", obrigatorio=True,
              opcoes=("CLIENTE", "OPERACIONAL", "EMBARCADOR")),
        Campo("requer_liberacao_embarcador", "Exige liberação do embarcador", tipo="sim_nao"),
        Campo("acao_padrao", "Ação padrão", tipo="opcoes", obrigatorio=True,
              opcoes=("REENVIAR_AUTOMATICO", "AGUARDAR_LIBERACAO", "CANCELAR")),
        Campo("observacoes", "Observações", tipo="multilinha"),
        Campo("vuupt_failed_reason_id", "Código na Vuupt", tipo="numero", editavel=False),
    ),
    ordem="motivo_texto", pode_excluir=False)

CORTE_ROTEIRIZACAO = Cadastro(
    slug="corte-roteirizacao", tabela="corte_roteirizacao_config", chave="chave",
    titulo="Corte da roteirização",
    descricao="Horário de corte da roteirização do dia (formato HH:MM). Só o valor muda; a chave é fixa.",
    campos=(
        Campo("chave", "Chave", editavel=False),
        Campo("valor", "Horário do corte (HH:MM)", obrigatorio=True, dica="Ex.: 13:00"),
    ),
    ordem="chave", pode_criar=False, pode_excluir=False,
    carimbo_usuario=("alterado_por",), carimbo_agora=("alterado_em",), validar=_validar_corte)

CHECKLISTS_MODELO = Cadastro(
    slug="checklists-modelo", tabela="checklist_modelo", chave="id", chave_automatica=True,
    titulo="Modelos de checklist",
    descricao="Perguntas que o motorista responde ao finalizar a entrega, por fluxo. Para tirar uma pergunta, desmarque Ativo.",
    campos=(
        Campo("fluxo", "Fluxo", tipo="opcoes", obrigatorio=True, opcoes=("ENTREGUE", "PARCIAL", "NAO_ENTREGUE")),
        Campo("chave", "Identificador do campo", obrigatorio=True, dica="Ex.: nome_recebedor"),
        Campo("rotulo", "Texto mostrado ao motorista", obrigatorio=True),
        Campo("tipo_campo", "Tipo", tipo="opcoes", obrigatorio=True,
              opcoes=("TEXTO", "SELECAO", "FOTO", "DOCUMENTO", "NUMERO")),
        Campo("obrigatorio", "Obrigatório", tipo="sim_nao"),
        Campo("opcoes", "Opções (lista JSON, para Seleção)", tipo="multilinha", dica='Ex.: ["Sim","Não"]'),
        Campo("aviso", "Aviso", tipo="multilinha"),
        Campo("ordem", "Ordem", tipo="numero"),
        Campo("ativo", "Ativo", tipo="sim_nao"),
    ),
    ordem="fluxo, ordem, id", pode_excluir=False, validar=_validar_checklist)

TARIFAS_MOTORISTA = Cadastro(
    slug="tarifas-motorista", tabela="tarifas_motorista", chave="tipo_veiculo",
    titulo="Tarifas de motorista",
    descricao="Valor base, franquia de km e valor do km adicional de cada tipo de veículo.",
    campos=(
        Campo("tipo_veiculo", "Tipo de veículo", tipo="opcoes", obrigatorio=True,
              opcoes=("FIORINO", "VAN_HR", "VUC", "TRES_QUARTOS", "TRUCK")),
        Campo("nome", "Nome"),
        Campo("valor_base", "Valor base (R$)", tipo="numero", obrigatorio=True),
        Campo("km_franquia", "Franquia (km)", tipo="numero", obrigatorio=True),
        Campo("valor_km_adicional", "Km adicional (R$)", tipo="numero", obrigatorio=True),
        Campo("ativo", "Ativo", tipo="sim_nao"),
        Campo("vigencia_inicio", "Vigência desde"),
        Campo("observacoes", "Observações", tipo="multilinha"),
    ),
    ordem="tipo_veiculo", pode_excluir=False, carimbo_agora=("atualizado_em",))

CIDADES_ATENDIDAS = Cadastro(
    slug="cidades-atendidas", tabela="cidades_atendidas", chave="id", chave_automatica=True,
    titulo="Cidades atendidas",
    descricao="Cidades onde a Fresh Log entrega. Fora desta lista o portal barra o envio e a roteirização "
              "deixa o pedido de fora.",
    campos=(
        Campo("cidade", "Cidade", obrigatorio=True, dica="Nome como no endereço, ex.: Atibaia"),
        Campo("uf", "UF", tipo="opcoes", obrigatorio=True, opcoes=cidades_atendidas.UFS, padrao="SP"),
        Campo("ativa", "Ativa", tipo="sim_nao", padrao=True),
        Campo("observacoes", "Observações", tipo="multilinha"),
    ),
    ordem="uf, cidade", preparar=cidades_atendidas.garantir)

CADASTROS = (CIDADES_ATENDIDAS, MOTIVOS_OCORRENCIA, CORTE_ROTEIRIZACAO, CHECKLISTS_MODELO, TARIFAS_MOTORISTA)


def por_slug(slug: str) -> Cadastro:
    for c in CADASTROS:
        if c.slug == slug:
            return c
    raise KeyError(slug)

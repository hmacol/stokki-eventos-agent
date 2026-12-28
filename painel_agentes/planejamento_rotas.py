# -*- coding: utf-8 -*-
"""
planejamento_rotas.py

Monta os dados da tela de Planejamento de Rotas (editor de rascunhos,
Fase 2 do plano do Hugo, 12/08) -- equivalente ao papel de mapa_rotas.
py::buscar_rotas_para_mapa, mas lendo de rascunhos_rota (rascunhos
locais, ainda não enviados à VUUPT) em vez de rotas já criadas lá.

Monta também o POOL de pedidos not_assigned que não estão em nenhum
rascunho do lote ativo -- não existe tabela própria pra isso (ver
rascunhos_rota.py): um not_assigned que não aparece em nenhuma
rascunhos_parada do lote ativo da data JÁ É o pool, comparado ao vivo
contra a VUUPT pra nunca ficar dessincronizado.

As travas de agrupamento (18 paradas / 100 caixas / 20km / nível 3-4,
mesmas de roteirizacao_dados.py::dividir_em_sublotes) são reavaliadas
aqui sobre o estado ATUAL de cada rascunho (que pode já ter sido
editado manualmente) só pra gerar um aviso visual -- a edição manual
NUNCA é bloqueada por causa delas (decisão do Hugo, 12/08).
"""
import json
import logging
import re
import statistics
import sys
import threading
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "roteirizacao"))

import yaml

from vuupt_client import VuuptClient, VuuptAPIError, _converter_data_para_iso
from roteirizacao_dados import (
    extrair_volume_caixas, _distancia_km, estimar_tempo_rota, definir_coords_base,
    ROTA_TEMPO_MAXIMO_HORAS, TEMPO_NIVEL3_HORAS, TEMPO_PARADA_NORMAL_HORAS,
    resolver_janela, carregar_janelas_confirmadas, simular_horarios, tem_janela, _horas_para_hhmm,
    macro_regiao_do_servico, obter_coordenadas, janela_viavel, hora_saida_de_start_at,
)
from alocacao_motoristas import classificar_rota_viagem
from zonas_sp import classificar_zona
from regioes_dia_fixo import (DIAS_NOMES, data_valida_na_regiao, descricao_dias, extrair_cidade,
                              regiao_da_cidade, regra_dia_fixo_do_servico)
from regras.complexidade_entrega import (
    carregar_niveis, carregar_horarios, carregar_ajustes_manuais,
    definir_ajuste_manual, nivel_efetivo, horario_efetivo, dias_efetivos, NIVEIS_VALIDOS,
)
from regras.preferencias_motoristas import CatalogoMotoristas
from regras.confirmacao_rotas import listar_do_dia as listar_confirmacoes_do_dia
from regras.disponibilidade_motoristas import (
    carregar_ajustes_dia, confirmacao_exigida, definir_disponibilidade_dia, definir_disponibilidade_periodo, limpar_ajuste,
)
from regras.tipo_carga_embarcador import (
    carregar_tipos_carga_por_sender, classificar_tipo_carga, TIPOS_CARGA_FRIA,
    marcar_tipo_carga, carga_seca_confirmada,
)
from regras.tipo_veiculo import tipo_por_codigo, TIPOS_VEICULO
from regras.prioridade_ofertas import carregar_historico_justica
from regras import feriados
from regras import veiculos as veiculos_regras
from retiradas.regras_retirada import (PREFIXO_TITULO, STATUSES_ABERTOS, config_retiradas,
                                       data_prevista_do_servico, eh_servico_retirada)
# regras.ofertas_rota / regras.resumo_oferta (marketplace de rotas, Hugo
# 22/08) NÃO são importados aqui em cima de propósito -- ainda não foram
# deployados (falta config Chatwoot/template Meta, ver memória do
# projeto), então um import de módulo aqui quebraria a tela inteira em
# quem não tiver esses arquivos. Importados sob demanda, só nas 3 funções
# que realmente usam o marketplace (buscar_dados_planejamento,
# publicar_oferta_rascunho, despublicar_oferta_rascunho).
# listar_motoristas_elegiveis (marketplace, Hugo 22/08) importado sob
# demanda dentro de publicar_oferta_rascunho -- mesmo motivo do
# ofertas_rota/resumo_oferta acima, ainda não deployado.
from alocacao_motoristas import selecionar_motorista_equitativo, contar_motoristas_elegiveis
from otimizacao_rotas import pedido_cabe_no_trajeto
from mapa_util import carregar_remetentes_por_sender_id
from executor import buscar_ultima_execucao, progresso_execucao

import rascunhos_rota
from regras import trava_classificacao
from nucleo.pool import eh_sem_servico, fonte_pool, listar_pool_not_assigned
from nucleo import banco as nucleo_banco
from nucleo.normalizacao import rotulo_saida
from roteirizacao import duplicados_pool

logger = logging.getLogger(__name__)

# Agentes acionáveis pela barra de botões da tela de planejamento --
# pedido do Hugo, 14/08: "Executar tudo, Importação (com filtro de
# embarcador/pedido), Criar Rotas Diárias (Rascunho), Incrementar
# Rotas, Gerar PDFs de Romaneio" direto na tela, sem precisar ir no
# painel de agentes. Ordem = ordem operacional (e também a ordem em
# que "Executar tudo" roda cada um, respeitando incluir_executar_tudo
# -- ver AGENTES_PLANEJAMENTO_EXECUTAR_TUDO_IDS em painel_agentes.py).
# Mesmo padrão de torre_controle.py::ETAPAS_PIPELINE/
# montar_etapas_pipeline, só que restrito aos agentes relevantes pra
# essa tela (não inclui, por exemplo, Relatório, que é só da torre).
# Processar Documentos entra ANTES de Gerar Romaneios (pedido do
# Hugo, 20/08): gerar_pdf_romaneios.py lê NF/boleto do índice/pastas
# locais que processar_documentos.py alimenta -- sem rodar antes, o
# romaneio sai sem a papelada.
# Estação de Impressão e Expedição entraram 20/08 (pedido do Hugo):
# Impressão vai no INÍCIO (move pedidos faturados de 'Em espera' pra
# 'Aguardando Transportador' na Stokki -- pré-requisito pra Importação
# conseguir puxar esses pedidos, mesma ordem do executar_tudo.py) e
# participa do "Executar tudo"; Expedição vai no FIM (atua sobre
# pedidos já ENTREGUES, não faz parte do fluxo de criar rota pro dia
# seguinte) e fica FORA do "Executar tudo" -- roda pela tarefa
# agendada própria, foi tirada de propósito do executar_tudo.py em
# 06/08 e essa tela não deve reintroduzir isso sem o Hugo pedir.
ETAPAS_AGENTES_PLANEJAMENTO = [
    {"agente_id": "somente_impressao",             "titulo": "Estação de Impressão",
     "detalhe": "Em espera → Aguardando Transportador (Stokki)"},
    {"agente_id": "somente_importacao",            "titulo": "Importação",
     "detalhe": "Stokki → VUUPT (todos, ou filtrado por pedido/embarcador)"},
    # Hugo, 09/11: relê só a situação na Stokki (pool, selo da rota, envio do rascunho) sem esperar a
    # importação; fora do "Executar tudo" porque a Importação já regrava o mesmo retrato.
    {"agente_id": "atualizar_status_stokki",       "titulo": "Status Stokki",
     "detalhe": "relê na Stokki quem está em aberto/separação/conferência/espera (não importa nada)",
     "incluir_executar_tudo": False},
    # Hugo, 30/11: pedido lançado na Stokki entra no pool sem esperar a rodada cheia; é o que o botão
    # "Atualizar (buscar novos pedidos)" dispara antes de reler o pool (timer próprio a cada 5 min).
    {"agente_id": "importar_novos",                "titulo": "Pedidos novos",
     "detalhe": "importa da Stokki só o que ainda não entrou no planejamento (sozinho a cada 5 min)",
     "incluir_executar_tudo": False},
    {"agente_id": "criar_rotas_diarias_rascunho",  "titulo": "Criar Rotas Diárias (Rascunho)",
     "detalhe": "gera rascunhos locais pra revisão nessa tela"},
    {"agente_id": "incrementar_rotas",             "titulo": "Incrementar Rotas",
     "detalhe": "aloca pedidos novos nas rotas do dia já criadas"},
    {"agente_id": "processar_documentos",          "titulo": "Processar Documentos",
     "detalhe": "busca NF/Boleto por e-mail e na Stokki, casa com o pedido e envia pro GCS"},
    {"agente_id": "gerar_romaneios",               "titulo": "Gerar PDFs de Romaneio",
     "detalhe": "1 PDF por rota do dia, na ordem de visita"},
    {"agente_id": "somente_expedicao",             "titulo": "Expedição",
     "detalhe": "entregues → Stokki (todos, ou só pedidos selecionados)", "incluir_executar_tudo": False},
]


def montar_etapas_agentes_planejamento() -> list[dict]:
    """Última execução de cada agente da barra de planejamento (leitura
    barata, só o SQLite do painel) -- mesmo formato de
    torre_controle.montar_etapas_pipeline."""
    etapas = []
    for etapa in ETAPAS_AGENTES_PLANEJAMENTO:
        ultima = buscar_ultima_execucao(etapa["agente_id"])
        rodando = bool(ultima and ultima["status"] == "RODANDO")
        na_fila = bool(ultima and ultima["status"] == "NA_FILA")
        progresso = progresso_execucao(ultima["id"]) if rodando else None
        etapas.append({
            **etapa,
            "status": ultima["status"] if ultima else None,
            "quando": (ultima.get("finalizado_em") or ultima.get("iniciado_em")) if ultima else None,
            "execucao_id": ultima["id"] if ultima else None,
            "rodando": rodando,
            "na_fila": na_fila,
            "percentual": (progresso or {}).get("percentual"),
            "eta_segundos": (progresso or {}).get("eta_segundos"),
        })
    return etapas

_DB_PATH = _RAIZ / "dados" / "dados.db"

_PADRAO_CODIGO_BASE = re.compile(r"PS-?\d{4,6}", re.IGNORECASE)


def _codigo_base(codigo: str) -> str:
    """'#PS-36327-R1' -> 'PS-36327' -- reentrega é o MESMO pedido
    original (VUUPT só duplica o serviço, ver insucesso_entrega/
    expedir_pedidos.py::duplicar_servico_por_insucesso); documentos e
    o pedido na Stokki existem sob o código BASE, sem sufixo e sem '#'
    (matcher.py grava codigo_pedido sempre sem '#'). Mesma normalização
    de roteirizacao/gerar_pdf_romaneios.py::_codigo_base (achado 12/08:
    sem ela, reentrega nunca casa com NF/boleto nem encontra o pedido
    na Stokki).

    Extrai o PREFIXO 'PS-NNNNN' em vez de remover sufixo do FIM da
    string (achado 20/08): reentrega de reentrega empilha sufixo --
    'PS-36741-R1-R1' -- e uma regex ancorada em '$' só tira o ÚLTIMO
    '-R\\d+', devolvendo 'PS-36741-R1' em vez do código base. Casar
    pelo prefixo é imune a qualquer sufixo/combinação que apareça
    depois (-R1, -C1, -R1-R1, -R2-C1...)."""
    m = _PADRAO_CODIGO_BASE.match((codigo or "").lstrip("#").strip())
    return m.group(0) if m else (codigo or "").lstrip("#")


def _codigos_base_lista(codigo: str) -> list[str]:
    """'code' da VUUPT pode agrupar mais de um pedido combinado por
    vírgula (achado 20/08, ver roteirizacao/gerar_pdf_romaneios.py::
    _codigos_base_lista) -- quebra em códigos individuais antes de
    normalizar, senão a busca de documentos nunca casa nada pro grupo."""
    return [_codigo_base(c.strip()) for c in (codigo or "").split(",") if c.strip()]


TAMANHO_MAXIMO_ROTA = 15  # 07/10 (Hugo): 15 pedidos por rota (antes 16, desde 22/08) -- mesmo teto de criar_rotas_diarias.py (constantes separadas, sem import entre os dois módulos)
NIVEL_3_TAMANHO_MAXIMO_ROTA = 3  # referência/exibição -- valor típico de uma rota cheia dentro do orçamento de horas (ver ROTA_TEMPO_MAXIMO_HORAS); a trava real virou dinâmica, ver roteirizacao_dados.estimar_tempo_rota
VOLUME_MAXIMO_ROTA = 100
DISTANCIA_MAXIMA_ROTA_KM = 15  # Hugo, 20/09: calibrado pelo replay de 31 dias -- acompanha criar_rotas_diarias.py (constantes separadas de propósito, sem import entre os dois módulos)
KM_ACUMULADO_MAXIMO_ROTA_KM = 60     # acompanha criar_rotas_diarias.py (mesmo motivo acima) -- trava de trajeto do Incrementar, 16/10
KM_ACUMULADO_MAXIMO_VIAGEM_KM = 300
# Rota fraca (Hugo, 29/09): mesmo corte de roteirizacao/rotas_fracas.py
# (constantes separadas de propósito, sem import entre os dois módulos).
PARADAS_ROTA_FRACA = 7
CAIXAS_ROTA_FRACA = 40
HORAS_ROTA_FRACA = 5.0  # fraca só com MENOS de 5h estimadas (Hugo, 03/10)
# Folga que a junção dá SÓ à rota que recebe pedido de rota fraca (mesmos
# valores de rotas_fracas.FOLGA_PARADAS_EXTRA, FOLGA_DISTANCIA_KM,
# FOLGA_CAIXAS_EXTRA e FOLGA_TEMPO_MAXIMO_HORAS): o aviso de limite usa
# esse teto no rascunho com recebeu_rota_fraca.
FOLGA_PARADAS_ROTA_FRACA = 2
FOLGA_DISTANCIA_ROTA_FRACA_KM = 20
FOLGA_CAIXAS_ROTA_FRACA = 10          # 100 + 10 = 110, continua Fiorino (Hugo, 03/10)
FOLGA_TEMPO_ROTA_FRACA_HORAS = 10.5   # teto de tempo da receptora (normal: ROTA_TEMPO_MAXIMO_HORAS)
# Orçamento de horas por rota: TEMPO_NIVEL3_HORAS, TEMPO_PARADA_NORMAL_
# HORAS e ROTA_TEMPO_MAXIMO_HORAS vêm IMPORTADOS de roteirizacao_dados
# (25/08 -- antes eram cópias locais, e o estimador do badge era uma
# reimplementação; como este badge virou o portão automático da Fase 3,
# ele precisa bater exatamente com a trava que formou a rota, então usa
# roteirizacao_dados.estimar_tempo_rota direto -- ver _badges_trava).
ENDERECO_BASE = "Rua Zilda, 288, Casa Verde Alta, São Paulo"  # mesma base de criar_rotas_diarias.py
_coords_base_cache: tuple[float, float] | None | bool = None


def _dados_lalamove(config: dict) -> dict:
    """{agent_id, veiculo_padrao, veiculos:[{codigo,nome}]} pro seletor de
    veículo Lalamove no card da rota (Hugo, 29/08)."""
    cfg = config.get("lalamove", {}) or {}
    veiculos = [{"codigo": str(v.get("codigo") or "").upper(), "nome": str(v.get("nome") or v.get("codigo") or ""),
                 "service_type": str(v.get("service_type") or v.get("codigo") or "").upper()}
                for v in (cfg.get("veiculos") or []) if v.get("codigo")]
    # Catálogo de opcionais por service_type (espera, ajuda no carregamento,
    # refrigeração...) -- vem da API com cache de 24h em disco; indisponível
    # = tela sem os opcionais, nunca quebra o carregamento (Hugo, 30/08).
    try:
        from lalamove_integracao import catalogo_special_requests
        catalogo = catalogo_special_requests(config)
    except Exception as e:
        logger.warning(f"Catálogo de opcionais Lalamove indisponível: {e}")
        catalogo = {}
    return {
        "agent_id": int(cfg.get("agent_id_vuupt") or 0),
        "veiculo_padrao": str(cfg.get("veiculo_padrao") or "").upper() or (veiculos[0]["codigo"] if veiculos else ""),
        "veiculos": veiculos,
        "catalogo": catalogo,
    }


def _garantir_coords_base() -> tuple[float, float] | None:
    """Coordenada da base pro estimador de horas (perna base -> 1ª
    parada, 25/08): geocodifica UMA vez por processo (cache hit em
    dados.db, sem chamada nova) e registra em roteirizacao_dados.
    Falha vira None (estimador segue sem a perna da base, nunca quebra
    a tela) -- e não tenta de novo até o processo reiniciar."""
    global _coords_base_cache
    if _coords_base_cache is None:
        try:
            from geocodificacao import geocodificar
            gmaps_key = _carregar_config().get("google_maps", {}).get("api_key", "")
            _coords_base_cache = geocodificar(ENDERECO_BASE, gmaps_key) or False
        except Exception as e:
            logger.warning(f"Sem coordenada da base pro estimador de horas: {e}")
            _coords_base_cache = False
        if _coords_base_cache:
            definir_coords_base(*_coords_base_cache)
    return _coords_base_cache or None


# Pedido "grande": acima disso vira alerta visual nos cards e no resumo
# do futuro (pedido do Hugo, 12/08) -- um pedido desses sozinho já
# ocupa boa parte do VOLUME_MAXIMO_ROTA de uma rota e merece atenção
# na hora de montar o dia (veículo/rota própria).
LIMITE_ALERTA_CAIXAS = 70
# Fase 0 do roadmap de roteirização (Hugo, 22/08): badges que olham o
# LOTE INTEIRO do dia, não só o rascunho isolado -- ver _badges_lote.
DISTANCIA_ISOLAMENTO_KM = DISTANCIA_MAXIMA_ROTA_KM  # ponto de partida: mesma magnitude da trava de agrupamento (20km)
ISOLAMENTO_MAX_PARADAS = 2
MINIMO_ROTAS_PARA_MEDIANA = 3  # com menos rotas no lote, "2x fora da mediana" não tem base estatística que preste


def _carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def listar_veiculos_vuupt(config: dict) -> list[dict]:
    """Veiculos da Vuupt com cache de 10 min (regras.veiculos). Levanta se a
    Vuupt falhar; quem so precisa da placa usa placas_veiculos_vuupt."""
    from nucleo.vuupt_agentes import VuuptAgentes
    return veiculos_regras.listar_veiculos_cacheado(
        lambda: VuuptAgentes(config.get("vuupt_api", {}).get("token", "")).listar_veiculos())


def placas_veiculos_vuupt(config: dict) -> dict | None:
    """{vehicle_id: placa}, ou None se a lista nao carregou (so vehicle_id vazio
    conta como 'sem carro' nesse caso). Usado pela tela e pelo envio manual."""
    try:
        return veiculos_regras.placas_por_id(listar_veiculos_vuupt(config))
    except Exception as e:
        logger.warning(f"Lista de veiculos da Vuupt indisponivel, checando so o vehicle_id: {e}")
        return None


def confirmar_envio_rascunhos(rascunho_ids: list, config: dict) -> list[dict]:
    """Envio manual (botão Confirmar envio): motorista de verdade sai com carro. Com
    planejamento.trava_sem_carro ligada, rascunho sem carro é barrado (os outros seguem);
    desligada (padrão), sai mesmo assim e o resultado leva "aviso". Um resultado por id."""
    token = config.get("vuupt_api", {}).get("token", "")
    placas = placas_veiculos_vuupt(config)
    trava = veiculos_regras.trava_sem_carro_ligada(config)
    resultados = []
    inicio = time.monotonic()
    for rid in rascunho_ids:
        erro_carro = veiculos_regras.verificar_carro(rascunhos_rota.buscar_rascunho(rid) or {}, placas)
        if erro_carro and trava:
            resultados.append({"ok": False, "rascunho_id": rid, "erro": erro_carro})
            continue
        # cada resultado ja traz codigos_sem_servico {codigo: motivo} (pool direto da Stokki: o servico
        # na Vuupt nasce no envio e quem e recusado volta ao pool com o motivo) e codigos_pendentes_tecnico
        # (falha tecnica/outro envio: ficou no rascunho)
        inicio_rascunho = time.monotonic()
        try:
            resultado = rascunhos_rota.enviar_rascunho(rid, token)
        except Exception as e:  # noqa: BLE001 -- um rascunho com erro nao para o "enviar todas"
            logger.exception(f"Envio do rascunho {rid} falhou com excecao")
            resultado = {"rascunho_id": rid, "ok": False, "erro": str(e)}
        logger.info(f"Envio do rascunho {rid}: {'ok' if resultado.get('ok') else 'falhou'} em "
                    f"{time.monotonic() - inicio_rascunho:.1f}s")
        if erro_carro:
            resultado = {**resultado, "aviso": erro_carro}
        resultados.append(resultado)
    sem_servico = sum(len(r.get("codigos_sem_servico") or {}) for r in resultados)
    pendentes = sum(len(r.get("codigos_pendentes_tecnico") or {}) for r in resultados)
    logger.info(f"Envio de {len(rascunho_ids)} rascunho(s) em {time.monotonic() - inicio:.1f}s: "
                f"{sum(1 for r in resultados if r.get('ok'))} ok"
                + (f", {sem_servico} pedido(s) recusado(s) sem servico na Vuupt voltaram ao pool" if sem_servico else "")
                + (f", {pendentes} pedido(s) sem servico ficaram no rascunho (falha tecnica/outro envio)"
                   if pendentes else ""))
    return resultados


def seletor_veiculos(config: dict, data_alvo: date) -> list[dict]:
    """Carros do seletor do card: sem generico/excluido, dono primeiro, com
    rodizio_no_dia. Levanta se a Vuupt falhar."""
    cfg = config.get("motoristas", {})
    catalogo = CatalogoMotoristas.carregar(cfg.get("planilha", ""), cfg.get("json_fallback", ""))
    motoristas = [{"vehicle_id": m.vehicle_id, "nome": m.nome} for m in catalogo.motoristas]
    return veiculos_regras.listar_para_seletor(listar_veiculos_vuupt(config), motoristas, data_alvo)


def _ressincronizar(vuupt: VuuptClient, service_ids: list[int]) -> None:
    """Depois de uma escrita na Vuupt feita por esta tela, traz o serviço pro
    espelho (Hugo, 24/09: pool lido do núcleo, ver nucleo/pool.py). Roda em
    thread própria: são N GETs à Vuupt (lote de reagendamento/endereço) que
    não podem segurar a resposta nem disputar a cota de 429 com a tela.
    Best-effort: falha vira aviso no log, o timer de 15 min alcança depois."""
    def _rodar():
        try:
            from nucleo.sincronizar_servicos_vuupt import ressincronizar_ids
            ressincronizar_ids(vuupt, service_ids)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Ressincronização do núcleo falhou pra {service_ids}: {e}")

    threading.Thread(target=_rodar, name="ressincronizar-nucleo", daemon=True).start()


# Uma rodada de sincronização por vez dentro do processo do painel: dois
# operadores clicando "Atualizar" (ou o timer de 15 min por fora) não
# empilham rodadas nem ocupam todas as threads do waitress.
_TRAVA_SINCRONIZACAO = threading.Lock()


def sincronizar_pool_agora(config: dict | None = None) -> dict:
    """Botão "Atualizar" do pool com fonte_pool=nucleo (Hugo, 24/09): antes
    de ler o núcleo, roda SÓ o incremental por updated_at (o que o spec
    pede) -- serviço criado/editado/reagendado direto no site da Vuupt
    aparece sem esperar o timer. A reconciliação completa (pool inteiro,
    rotas tocadas, DELETE) fica com o timer de 15 min. Com fonte vuupt não
    faz nada; se já há uma rodada em andamento, não espera. Exceção da
    Vuupt sobe pra quem chama."""
    config = config or _carregar_config()
    fonte = fonte_pool(config)
    # stokki: pool do nucleo como o "nucleo"; o que muda na Vuupt (reentrega, servico ja
    # materializado, edicao no site) continua chegando pelo incremental
    if fonte not in ("nucleo", "stokki"):
        # fonte freshhub (plano 1.2 do sistema novo): o pool vem da API nova, nao ha nucleo a ressincronizar
        return {"pulado": True, "motivo": "fonte freshhub"} if fonte == "freshhub" else {"pulado": True}
    if not _TRAVA_SINCRONIZACAO.acquire(blocking=False):
        return {"pulado": "em_andamento"}
    try:
        from nucleo import banco
        from nucleo.sincronizar_servicos_vuupt import executar
        token = config.get("vuupt_api", {}).get("token", "")
        conn = banco.conectar()
        try:
            return executar(VuuptClient(token), conn, token, sem_pool=True, limite_rotas=0)
        finally:
            conn.close()
    finally:
        _TRAVA_SINCRONIZACAO.release()


def anotar_nao_carregados(pool: list[dict], conn) -> None:
    """p["nao_carregado"] = {motivo, observacao, criado_em} | None. Tabela ausente -> tudo None."""
    from nucleo import carregamento
    achados = carregamento.nao_carregados_recentes(conn, [p.get("service_id") for p in pool])
    for p in pool:
        p["nao_carregado"] = achados.get(p.get("service_id"))


def _simular_rascunho(paradas: list[dict], hora_saida: float | None = None) -> dict | None:
    """Linha do tempo (roteirizacao_dados.simular_horarios) das paradas
    de um rascunho, na ordem em que estão. None quando nenhuma parada
    tem janela (não há o que avisar nem prever) ou quando a simulação
    falhar (a tela nunca cai por causa disso). `hora_saida` (decimal, BRT) é
    a saída da própria rota (rota da tarde sai ~13h, não às 06h)."""
    if not paradas:
        return None
    pseudo = [
        {"code": p.get("codigo"), "_nivel_dificuldade": p.get("nivel_dificuldade") or 1,
         "latitude": p.get("latitude"), "longitude": p.get("longitude"),
         "_janela_inicio": p.get("janela_inicio"), "_janela_fim": p.get("janela_fim")}
        for p in paradas
    ]
    if not tem_janela(pseudo):
        return None
    try:
        return simular_horarios(
            pseudo, coords_base=_garantir_coords_base(),
            coords_fn=lambda s: (s["latitude"], s["longitude"]) if s["latitude"] and s["longitude"] else None,
            hora_saida=hora_saida,
        )
    except Exception as e:
        logger.warning(f"Falha ao simular horários do rascunho (tela segue sem previsão): {e}")
        return None


def _travas_card() -> dict:
    """Limites pra barra de ocupação do card (redesenho 13/08)."""
    return {
        "max_paradas": TAMANHO_MAXIMO_ROTA, "max_caixas": VOLUME_MAXIMO_ROTA,
        # receptora de rota fraca (recebeu_rota_fraca): teto com folga (Hugo, 03/10)
        "max_paradas_receptora": TAMANHO_MAXIMO_ROTA + FOLGA_PARADAS_ROTA_FRACA,
        "max_caixas_receptora": VOLUME_MAXIMO_ROTA + FOLGA_CAIXAS_ROTA_FRACA,
        # Limites por tipo de veículo grande (ver regras/tipo_veiculo.py)
        # -- o card de uma rota classificada troca a barra de
        # paradas/caixas genérica pela capacidade do PRÓPRIO tipo.
        "tipos_veiculo": {
            t.codigo: {"nome": t.nome, "volume_maximo_cx": t.volume_maximo_cx,
                      "max_enderecos_distintos": t.max_enderecos_distintos}
            for t in TIPOS_VEICULO
        },
    }


def _horas_para_hhmm_teto(horas: float) -> str:
    """Teto de horas do aviso: '9h' (como sempre foi) ou '10h30'."""
    inteiras, minutos = int(horas), round((horas - int(horas)) * 60)
    return f"{inteiras}h{minutos:02d}" if minutos else f"{inteiras}h"


def _hora_saida_tarde(rascunho: dict) -> float | None:
    """Saída (decimal, BRT) do rascunho da tarde (rascunhos_rota.turno,
    Hugo 23/10), lida do start_at; None pra rota normal (sai às 06h)."""
    if rascunho.get("turno") != "TARDE":
        return None
    return hora_saida_de_start_at(rascunho.get("start_at"))


def _selo_tarde(rascunho: dict) -> str | None:
    """Selo "Tarde · sai HH:MM" do card. Não é aviso de trava: fica fora
    de _badges_trava pra não contar em "Com aviso ativo" nem na Torre."""
    hora_saida = _hora_saida_tarde(rascunho)
    return f"Tarde · sai {_horas_para_hhmm(hora_saida)}" if hora_saida is not None else None


def _ofertas_das_rotas_enviadas(rascunhos: list[dict]) -> None:
    """Card da rota enviada: `oferta_enviada` = None ou {status, motivo, escolhido_nome}
    (nucleo/ofertas_rota_enviada.py). Falha aqui nunca derruba a tela."""
    for r in rascunhos:
        r["oferta_enviada"] = None
    enviados = [r for r in rascunhos if r["status"] == rascunhos_rota.STATUS_ENVIADO]
    if not enviados:
        return
    try:
        from nucleo import banco as nucleo_banco, ofertas_rota_enviada
        conn = nucleo_banco.conectar()
        try:
            for r in enviados:
                r["oferta_enviada"] = ofertas_rota_enviada.situacao_do_card(conn, r["id"])
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Ofertas das rotas enviadas nao carregadas: {e}")


def _carregamento_das_rotas_enviadas(rascunhos: list[dict], config: dict | None = None) -> None:
    """Card da rota enviada: `carregamento` = selo da bipagem ou None (expedicao_carregamento). Chave
    desligada: nem abre conexao. Conexao PROPRIA (a leitura pode gravar a heranca e commita). Falha
    aqui nunca derruba a tela."""
    for r in rascunhos:
        r["carregamento"] = None
    enviados = [r for r in rascunhos if r["status"] == rascunhos_rota.STATUS_ENVIADO]
    if not enviados:
        return
    try:
        import expedicao_carregamento as ec
        if not ec.config_bipagem(config if config is not None else _carregar_config())["ativo"]:
            return
        conn = ec.conectar()
        try:
            selos = ec.selos_por_vuupt_route_id(conn, [r.get("vuupt_route_id") for r in enviados])
        finally:
            conn.close()
        for r in enviados:
            r["carregamento"] = selos.get(r.get("vuupt_route_id"))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Selo do carregamento das rotas enviadas nao carregado: {e}")


def _badges_trava(rascunho: dict) -> list[str]:
    """Avisos visuais (não bloqueiam) quando o rascunho, do jeito que
    está AGORA, estouraria alguma trava de roteirizacao_dados.py::
    dividir_em_sublotes -- mesmos limites, só que como aviso em vez de
    impedimento (a edição manual pode ter motivo legítimo pra furar).

    Rascunho classificado como veículo grande (`tipo_veiculo`, ver
    regras/tipo_veiculo.py) troca as travas de paradas/caixas de última
    milha pelas do PRÓPRIO tipo (caixas máx e endereços diferentes máx)
    -- as travas de nível 3/4 não se aplicam a essas rotas (só entram
    nelas pedido nível 1/2/3, nunca nível 4, e o orçamento de horas foi
    pensado pro contexto de última milha).

    Nível 3 (pedido do Hugo, 20/08): não é mais um teto fixo de
    quantidade -- o aviso dispara quando o TEMPO ESTIMADO da rota passa
    de ROTA_TEMPO_MAXIMO_HORAS. Custo por parada (TEMPO_NIVEL3_HORAS,
    TEMPO_PARADA_NORMAL_HORAS) e deslocamento (perna da base, fator
    estrada, velocidade urbana/rodovia) calibrados pela execução real em
    25/08 -- ver o bloco de constantes e a docstring de
    roteirizacao_dados.estimar_tempo_rota pros valores atuais, não
    repetidos aqui de propósito pra não desatualizar de novo."""
    paradas = rascunho["paradas"]
    badges = []
    caixas = sum(p["volume_caixas"] or 1 for p in paradas)
    # Rota da tarde (rascunhos_rota.turno, Hugo 23/10): sai perto da janela
    # tardia, não às 06h -- a linha do tempo parte da saída da própria rota.
    # O selo "Tarde · sai HH:MM" é _selo_tarde (não é trava).
    tarde = rascunho.get("turno") == "TARDE"
    hora_saida = _hora_saida_tarde(rascunho)

    def _tempo_estimado() -> float:
        # MESMO estimador que formou a rota (roteirizacao_dados.
        # estimar_tempo_rota: paradas calibradas + perna da base +
        # fator estrada + velocidade urbana/rodovia), na ordem em que
        # as paradas estão no rascunho. As paradas já carregam
        # lat/lng -- coords_fn evita re-geocodificar o endereço.
        pseudo_servicos = [
            {"_nivel_dificuldade": p["nivel_dificuldade"] or 1, "latitude": p["latitude"], "longitude": p["longitude"]}
            for p in paradas
        ]
        return estimar_tempo_rota(
            pseudo_servicos, coords_base=_garantir_coords_base(),
            coords_fn=lambda s: (s["latitude"], s["longitude"]) if s["latitude"] and s["longitude"] else None,
        )

    # Janela de horário do cliente (Hugo, 09/09): na ordem atual do
    # rascunho, alguma parada chega depois da janela fechar? Mesmo
    # simulador que sequencia/forma as rotas (roteirizacao_dados.
    # simular_horarios); atraso intrínseco (janela que já fechou antes
    # da saída da base) também aparece -- aqui é aviso, não trava.
    sim = _simular_rascunho(paradas, hora_saida=hora_saida)
    if sim and sim["fora_janela"]:
        fora = ", ".join(
            f"{paradas[i]['codigo']} chega ~{_horas_para_hhmm(sim['chegadas'][i])} "
            f"(janela {paradas[i]['janela_inicio']}–{paradas[i]['janela_fim']})"
            for i in sim["fora_janela"][:3]
        )
        extra = f" e mais {len(sim['fora_janela']) - 3}" if len(sim["fora_janela"]) > 3 else ""
        badges.append(f"fora da janela de horário: {fora}{extra}")
    elif sim and sim["espera_h"] > 1.0:
        badges.append(f"motorista espera ~{sim['espera_h']:.1f}h por cliente abrir (ordem atual)")
    tipo_veiculo = tipo_por_codigo(rascunho.get("tipo_veiculo"))

    # Rota que recebeu pedido de rota fraca foi formada com teto de
    # paradas, distância, caixas (110) e tempo (10h30) maiores
    # (roteirizacao/rotas_fracas.py, Hugo 03/10) -- aviso só quando
    # estoura esse teto. Janela não muda. Até 110 caixas ela continua
    # Fiorino (o rascunho já grava tipo_veiculo None).
    if rascunho.get("recebeu_rota_fraca"):
        max_paradas = TAMANHO_MAXIMO_ROTA + FOLGA_PARADAS_ROTA_FRACA
        max_distancia_km = max(DISTANCIA_MAXIMA_ROTA_KM, FOLGA_DISTANCIA_ROTA_FRACA_KM)
        max_caixas = VOLUME_MAXIMO_ROTA + FOLGA_CAIXAS_ROTA_FRACA
        max_horas = FOLGA_TEMPO_ROTA_FRACA_HORAS
        nota_folga = ", com folga de rota fraca"
    else:
        max_paradas, max_distancia_km, nota_folga = TAMANHO_MAXIMO_ROTA, DISTANCIA_MAXIMA_ROTA_KM, ""
        max_caixas, max_horas = VOLUME_MAXIMO_ROTA, ROTA_TEMPO_MAXIMO_HORAS

    if tipo_veiculo:
        enderecos_distintos = {p["endereco"] for p in paradas}
        if caixas > tipo_veiculo.volume_maximo_cx:
            badges.append(f"{caixas} caixa(s) (máx {tipo_veiculo.volume_maximo_cx} p/ {tipo_veiculo.nome})")
        if len(enderecos_distintos) > tipo_veiculo.max_enderecos_distintos:
            badges.append(
                f"{len(enderecos_distintos)} endereços diferentes "
                f"(máx {tipo_veiculo.max_enderecos_distintos} p/ {tipo_veiculo.nome})"
            )
    else:
        if len(paradas) > max_paradas:
            badges.append(f"{len(paradas)} paradas (máx {max_paradas}{nota_folga})")
        if caixas > max_caixas:
            badges.append(f"{caixas} caixa(s) (máx {max_caixas}{nota_folga})")

        niveis = [p["nivel_dificuldade"] or 1 for p in paradas]
        # Nível 4 só pode dividir rota com outro nível 4 do MESMO
        # endereço e MESMO embarcador (roteirizacao_dados._chave_nivel4,
        # Hugo 17/08 + 09/09) -- grupo assim não é aviso.
        grupo_nivel4_legitimo = (
            all(n >= 4 for n in niveis)
            and len({(p["endereco"], p.get("sender_id")) for p in paradas}) == 1
        )
        if len(paradas) > 1 and any(n >= 4 for n in niveis) and not grupo_nivel4_legitimo:
            badges.append("entrega nível 4 dividindo rota com outras")
        else:
            tempo_estimado = _tempo_estimado()
            if tempo_estimado > max_horas:
                tempo_paradas = sum(TEMPO_NIVEL3_HORAS if n == 3 else TEMPO_PARADA_NORMAL_HORAS for n in niveis)
                qtd_nivel3 = sum(1 for n in niveis if n == 3)
                badges.append(
                    f"tempo estimado {tempo_estimado:.1f}h (máx {_horas_para_hhmm_teto(max_horas)}{nota_folga}, "
                    f"{qtd_nivel3} nível 3, +{tempo_estimado - tempo_paradas:.1f}h deslocamento)"
                )

    if rascunho.get("tipo_rota") != "VIAGEM":
        coords = [(p["latitude"], p["longitude"]) for p in paradas if p["latitude"] and p["longitude"]]
        for i in range(len(coords)):
            for j in range(i + 1, len(coords)):
                dist = _distancia_km(*coords[i], *coords[j])
                if dist > max_distancia_km:
                    badges.append(f"paradas a {dist:.0f}km entre si (máx {max_distancia_km}km{nota_folga})")
                    break
            else:
                continue
            break

    # Rota fraca (Hugo, 29/09): o motivo vem da roteirização (não coube
    # em vizinha nem pôde ser segurada). Se a rota foi editada e passou
    # de um dos três cortes (pedidos, caixas, menos de 5h -- 03/10), o
    # aviso some sozinho.
    motivo_fraca = rascunho.get("rota_fraca_motivo")
    if (motivo_fraca and not tarde and len(paradas) <= PARADAS_ROTA_FRACA and caixas <= CAIXAS_ROTA_FRACA
            and _tempo_estimado() < HORAS_ROTA_FRACA):
        badges.append(f"rota fraca: {len(paradas)} pedido(s), {caixas} caixa(s). {motivo_fraca}")

    return badges


def _centroide_paradas(paradas: list[dict]) -> tuple[float, float] | None:
    coords = [(p["latitude"], p["longitude"]) for p in paradas if p["latitude"] and p["longitude"]]
    if not coords:
        return None
    return (sum(c[0] for c in coords) / len(coords), sum(c[1] for c in coords) / len(coords))


def _badges_lote(rascunhos: list[dict]) -> None:
    """Avisos visuais que só fazem sentido olhando o LOTE INTEIRO do
    dia (mediana de km/paradas entre as rotas, distância geográfica
    entre rotas) -- diferente de _badges_trava (por rascunho, travas
    fixas de dividir_em_sublotes reavaliadas isoladamente). MUTA
    rascunho["badges"] de cada item em `rascunhos` (precisa já ter
    sido populado por _badges_trava antes desta chamada -- ver
    buscar_dados_planejamento). Pedido do Hugo, 22/08 (Fase 0).

    Badge de ISOLAMENTO: rota com <= ISOLAMENTO_MAX_PARADAS paradas e
    a mais de DISTANCIA_ISOLAMENTO_KM da rota mais próxima do lote
    (pelo centroide de cada rota) -- sinal de que dividir_em_sublotes
    (ou edição manual) deixou um bolsão pequeno e distante pra trás.
    Não se aplica a rota Viagem (mesma exceção de _badges_trava --
    Viagem já é esperado estar longe da Grande SP).

    Badge de DISPARIDADE: km_estimado ou nº de paradas da rota é
    2x+ maior OU 2x+ menor que a mediana do dia -- sinal de rota fora
    do padrão do lote (pra cima ou pra baixo); pode ser legítimo (área
    isolada, pedido grande) ou desbalanceamento que vale revisar."""
    if len(rascunhos) < 2:
        return

    centroides = {r["id"]: _centroide_paradas(r["paradas"]) for r in rascunhos}

    for r in rascunhos:
        if r.get("tipo_rota") == "VIAGEM" or len(r["paradas"]) > ISOLAMENTO_MAX_PARADAS:
            continue
        centro = centroides.get(r["id"])
        if not centro:
            continue
        distancias = [
            _distancia_km(*centro, *centroides[outro["id"]])
            for outro in rascunhos
            if outro["id"] != r["id"] and centroides.get(outro["id"])
        ]
        if distancias and min(distancias) > DISTANCIA_ISOLAMENTO_KM:
            r["badges"].append(
                f"rota isolada: {len(r['paradas'])} parada(s) a {min(distancias):.0f}km "
                f"da rota mais próxima do lote (máx {DISTANCIA_ISOLAMENTO_KM:.0f}km)"
            )

    if len(rascunhos) < MINIMO_ROTAS_PARA_MEDIANA:
        return
    kms = [r["km_estimado"] for r in rascunhos if r.get("km_estimado")]
    qtds_paradas = [len(r["paradas"]) for r in rascunhos if r["paradas"]]
    mediana_km = statistics.median(kms) if kms else None
    mediana_paradas = statistics.median(qtds_paradas) if qtds_paradas else None

    for r in rascunhos:
        if mediana_km and r.get("km_estimado"):
            if r["km_estimado"] >= 2 * mediana_km or r["km_estimado"] <= mediana_km / 2:
                r["badges"].append(f"{r['km_estimado']:.1f}km fora do padrão do dia (mediana {mediana_km:.1f}km)")
        if mediana_paradas and r["paradas"]:
            n = len(r["paradas"])
            if n >= 2 * mediana_paradas or n <= mediana_paradas / 2:
                r["badges"].append(f"{n} parada(s) fora do padrão do dia (mediana {mediana_paradas:.0f})")


def _data_agendada(servico: dict) -> date | None:
    """Data do scheduled_start do serviço, ou None se vazio/malformado
    (malformado = tratado como sem agendamento, o mesmo critério de
    roteirizacao_dados.py::elegivel_para_data)."""
    scheduled_start = servico.get("scheduled_start")
    if not scheduled_start:
        return None
    try:
        return datetime.fromisoformat(scheduled_start).date()
    except (ValueError, TypeError):
        return None


def _servico_para_pool(servico: dict, remetentes_por_id: dict[int, str],
                        nf_por_codigo: dict[str, str] | None = None,
                        tipo_area: str | None = None,
                        mapa_niveis: dict[str, int] | None = None,
                        mapa_horarios: dict[str, tuple[str, str]] | None = None,
                        ajustes_manuais: dict[str, dict] | None = None,
                        janelas_confirmadas: dict[str, tuple[str, str]] | None = None,
                        dedicado: dict | None = None) -> dict:
    lat, lng = servico.get("latitude"), servico.get("longitude")
    agendado = _data_agendada(servico)
    codigo = servico.get("code", "")
    documento = (servico.get("customer") or {}).get("code", "")
    horario_inicio, horario_fim = horario_efetivo(documento, mapa_horarios or {}, ajustes_manuais or {})
    # janela efetiva (09/09) -- mesma resolução do pipeline automático
    # (roteirizacao_dados.resolver_janela), sobre o serviço bruto com o
    # horário de atendimento já resolvido acima
    janela_inicio, janela_fim, janela_fonte = resolver_janela(
        {**servico, "_horario_atendimento_inicio": horario_inicio, "_horario_atendimento_fim": horario_fim},
        janelas_confirmadas,
    )
    return {
        "janela_inicio": janela_inicio,
        "janela_fim": janela_fim,
        "janela_fonte": janela_fonte,
        "agendado_para": agendado.isoformat() if agendado else None,
        "tipo_area": tipo_area,  # None | "sp_nao_atendido" | "fora_sp" (ver identificar_area_nao_atendida)
        "dedicado": dedicado,  # None | {valor, valor_total, n_grupo} (Hugo, 23/09; ver roteirizacao/dedicados.py)
        "service_id": servico["id"],
        "codigo": codigo,
        "titulo": servico.get("title", ""),
        "endereco": servico.get("address", ""),
        "latitude": float(lat) if lat not in (None, "") else None,
        "longitude": float(lng) if lng not in (None, "") else None,
        "sender_id": servico.get("sender_id"),
        "remetente_nome": remetentes_por_id.get(servico.get("sender_id"), "Remetente não identificado"),
        "destinatario_nome": (servico.get("customer") or {}).get("name") or "",
        # nível e horário: ajuste manual > planilha BD_CLIENTES.xlsx >
        # padrão (Hugo, 22/08 -- ver regras/complexidade_entrega.py).
        # Substitui o extrair_nivel_dificuldade(servico) puro que ficava
        # sempre em 1 aqui, porque nada injeta '_nivel_dificuldade' num
        # item do pool antes deste ponto (só criar_rotas_diarias.py faz
        # isso, e só pra pedido que já virou rascunho).
        "nivel_dificuldade": nivel_efetivo(documento, mapa_niveis or {}, ajustes_manuais or {}),
        # trava de classificacao (26/12): CNPJ sem nivel nao entra em rota
        "sem_classificacao": trava_classificacao.pendente(documento, mapa_niveis or {}, ajustes_manuais or {}),
        "volume_caixas": extrair_volume_caixas(servico),
        "horario_atendimento_inicio": horario_inicio,
        "horario_atendimento_fim": horario_fim,
        # NF já casada (documentos_processados) pro pedido, se houver --
        # Hugo, 14/08: buscar/adicionar pedido à rota pelo número da NF.
        # 'codigo' pode agrupar mais de um pedido combinado por vírgula
        # (achado 20/08) -- junta a NF de cada um.
        "numero_nf": ", ".join(filter(None, (
            (nf_por_codigo or {}).get(c, "") for c in _codigos_base_lista(codigo)
        ))),
    }


ROTULO_STATUS_RETIRADA = {
    "assigned": "Aguardando retirada",
    "accepted": "Aguardando retirada",
    "on_route": "Em andamento",
    "arrived": "Em andamento",
}


def _data_br(iso: str) -> str:
    """'2026-08-28' -> '28/08/2026'; devolve como veio se não for ISO."""
    partes = iso.split("-")
    return f"{partes[2]}/{partes[1]}/{partes[0]}" if len(partes) == 3 else iso


def _servico_para_retirada(servico: dict, remetentes_por_id: dict[int, str],
                           nf_por_codigo: dict[str, str] | None = None) -> dict:
    """Item do bloco "A retirar" -- só leitura (sem drag/seleção). O
    destinatário e a transportadora vêm do próprio título montado por
    retiradas.regras_retirada.montar_titulo:
    "[RETIRADA] #PS-x - ref / Embarcador / Destinatário / via Transp"."""
    titulo = (servico.get("title") or "").strip()
    sem_prefixo = titulo[len(PREFIXO_TITULO):].strip() if titulo.upper().startswith(PREFIXO_TITULO) else titulo
    partes = [p.strip() for p in sem_prefixo.split(" / ")]
    transportadora = next((p[4:] for p in partes if p.lower().startswith("via ")), "")
    meio = [p for p in partes[1:] if not p.lower().startswith("via ")]
    destinatario = meio[-1] if meio else ""
    codigo = servico.get("code", "")
    return {
        "service_id": servico["id"],
        "codigo": codigo,
        "titulo": sem_prefixo,
        "remetente_nome": remetentes_por_id.get(servico.get("sender_id"), "Remetente não identificado"),
        "destinatario_nome": destinatario,
        "transportadora": transportadora,
        "status": servico.get("status", ""),
        "status_rotulo": ROTULO_STATUS_RETIRADA.get(servico.get("status", ""), servico.get("status", "")),
        "criado_em": _data_br((servico.get("created_at") or "")[:10]),
        # previsão de expedição da Stokki, carimbada na nota do serviço
        # pela importação (pipeline) -- vazio pra serviço anterior a isso
        "data_prevista": data_prevista_do_servico(servico),
        "volume_caixas": extrair_volume_caixas(servico),
        "numero_nf": ", ".join(filter(None, (
            (nf_por_codigo or {}).get(c, "") for c in _codigos_base_lista(codigo)
        ))),
    }


def _regiao_do_servico(servico: dict) -> str:
    """
    Rótulo de região pro resumo do futuro. Prioridade igual à das regras
    de dia fixo: galpão/operador logístico identificado pelo endereço
    (TAFF, Transfrios...), depois a REGIÃO da cidade (regioes_dia_fixo.
    REGIOES -- "Vale do Paraíba", "ABCD"...), depois a própria cidade
    (Grande SP sem dia fixo), e por fim um balde genérico quando nem a
    cidade dá pra extrair do endereço.
    """
    regra = regra_dia_fixo_do_servico(servico)
    if regra and regra["origem"] == "endereco":
        return regra["nome"]
    cidade = extrair_cidade(servico)
    if cidade:
        return regiao_da_cidade(cidade) or cidade.title()
    return "Sem região identificada"


def _datas_agendadas_confirmadas() -> dict[str, date]:
    """{codigo_pedido: data} dos agendamentos RESPONDIDOS em
    agendamentos_pedido (portal, planilha, resposta de e-mail). Falha de
    banco/tabela: {} (a tela segue avisando como antes)."""
    import sqlite3
    try:
        conn = sqlite3.connect(str(rascunhos_rota.DB_PATH))
        rows = conn.execute(
            "SELECT pedido, data_agendada FROM agendamentos_pedido "
            "WHERE status = 'RESPONDIDO' AND data_agendada IS NOT NULL"
        ).fetchall()
        conn.close()
    except Exception as e:
        logger.warning(f"Não consegui carregar as datas de agendamento confirmadas: {e}")
        return {}
    datas = {}
    for pedido, data_br in rows:
        try:
            datas[str(pedido).lstrip("#").strip()] = datetime.strptime(data_br, "%d/%m/%Y").date()
        except (ValueError, TypeError):
            continue
    return datas


def _aviso_dia_fixo(servico: dict, data_alvo: date, data_agendada: date | None = None) -> str | None:
    """
    "Americana: só Quartas" quando o pedido é de região/galpão com dia
    fixo e `data_alvo` não é um desses dias; None caso contrário. Só
    rotula -- o botão "Roteirizar" pede confirmação com a lista desses
    pedidos (Hugo, 23/09, caso PS-39752: recriado à mão na VUUPT pra uma
    quinta e roteirizado pela tela, sendo que Americana só recebe quarta).

    `data_agendada` (Hugo, 28/09, caso PS-40316): data de agendamento
    INFORMADA vence o dia fixo -- se é a do planejamento, não avisa.

    03/10 (dias fixos v2): respeita a frequência -- Sorocaba quinzenal
    avisa na semana sem visita ("Sorocaba: só Terças (quinzenal)").
    """
    if data_agendada and data_agendada == data_alvo:
        return None
    regra = regra_dia_fixo_do_servico(servico)
    if not regra or data_valida_na_regiao(regra, data_alvo):
        return None
    return f"{regra['nome']}: só {descricao_dias(regra)}"


def _resumo_pedidos_agendados(servicos: list[dict]) -> list[dict]:
    """
    Agrega TODO pedido agendado e não finalizado (independente da data,
    pedido do Hugo, 12/08 -- antes era o "resumo do futuro", só os
    agendados pra depois da data em edição): um bloco por dia, em ordem
    cronológica, cada um com as regiões e seus totais de pedidos e
    caixas. Cada região traz também "grandes": os pedidos acima de
    LIMITE_ALERTA_CAIXAS, que viram alerta visual no card do dia. Dia
    já passado (< hoje) sai marcado com "atrasado": agendou, não
    finalizou e a data ficou pra trás.

    Quem decide o que entra é o chamador (buscar_pool_e_agendados
    junta not_assigned + accepted + on_route -- done/canceled ficam de
    fora); aqui só se exige agendamento válido: scheduled_start vazio
    ou malformado é pedido SEM agendamento (mesmo critério de
    elegivel_para_data), não tem dia pra aparecer no resumo.
    """
    hoje = date.today()
    por_dia: dict[date, dict[str, dict]] = {}
    for s in servicos:
        data_agendada = _data_agendada(s)
        if not data_agendada:
            continue  # sem agendamento (ou malformado) -- assunto do pool

        regioes_do_dia = por_dia.setdefault(data_agendada, {})
        reg = regioes_do_dia.setdefault(_regiao_do_servico(s), {"pedidos": 0, "caixas": 0, "codigos": [], "grandes": []})
        caixas = extrair_volume_caixas(s)
        reg["pedidos"] += 1
        reg["caixas"] += caixas
        reg["codigos"].append(s.get("code", ""))
        if caixas > LIMITE_ALERTA_CAIXAS:
            reg["grandes"].append(f"{s.get('code', '')} ({caixas} cx)")

    resumo = []
    for data_agendada in sorted(por_dia):
        regioes = [
            {"regiao": nome, **info}
            for nome, info in sorted(por_dia[data_agendada].items(),
                                     key=lambda item: (-item[1]["pedidos"], item[0]))
        ]
        resumo.append({
            "data_iso": data_agendada.isoformat(),
            "data_fmt": data_agendada.strftime("%d/%m"),
            "dia_semana": DIAS_NOMES[data_agendada.weekday()],
            "atrasado": data_agendada < hoje,
            "total_pedidos": sum(r["pedidos"] for r in regioes),
            "total_caixas": sum(r["caixas"] for r in regioes),
            "regioes": regioes,
        })
    return resumo


# Situação na Stokki que ainda NÃO é "Aguardando Transportador" (Hugo,
# 19/10): o pedido já existe na Vuupt (embarcador prioritário entra em
# qualquer status; "Em espera" vem da Estação de Impressão), mas o galpão
# ainda não terminou -- a tela separa num bloco próprio do pool. Chave =
# status_stokki como o pipeline grava em vigia_stokki_abertos (código da
# URL da Stokki; "Em espera" é literal da fonte estacao_impressao).
# Desde o plano 1.2 do sistema novo a regra vive em nucleo/prontidao_stokki.py, porque o envio do rascunho
# e o incremento das 22h passaram a usar a mesma prontidao; os nomes continuam exportados daqui pra tela.
from nucleo.prontidao_stokki import (  # noqa: E402
    SITUACAO_STOKKI_NAO_PRONTA,
    anotar_situacao_stokki,
    carregar_retrato_stokki,
)


def marcar_pausados_cliente(pool: list[dict], servicos_brutos: list[dict]) -> None:
    """Em espera a pedido do cliente (27/10): só rotula o card (o pedido
    continua na tela); quem tira da rota é a roteirização e o "Roteirizar
    selecionados". Falha de leitura = ninguém marcado (log no módulo)."""
    import pedidos_pausados_cliente
    ids = pedidos_pausados_cliente.pausados_por_servico(servicos_brutos)
    for p in pool:
        p["pausado_cliente"] = p["service_id"] in ids


def buscar_pool_e_agendados(data_alvo: date, config: dict | None = None) -> dict:
    """
    Busca ao vivo na VUUPT os pedidos e separa em:

      - "pool": TODO not_assigned que ainda não está em nenhum rascunho
        ATIVO (a coluna arrastável da tela) -- extraída de
        buscar_dados_planejamento() pra ser reaproveitada pelo botão
        "Atualizar" (Hugo, 12/08: verificar pedido novo chegando na
        VUUPT sem recarregar a página, perdendo a edição em andamento).
        Inclui também pedido agendado pra data FUTURA (pedido do Hugo,
        14/08: "sempre mostrar todos os pedidos, inclusive os
        agendados, com marcação visual diferente, mas permitindo
        alocação em rotas" -- antes esses ficavam de fora, via
        elegivel_para_data, e não tinha como adiantar uma entrega
        manualmente nem achar o pedido pela busca). O front marca esse
        caso (badge "Agendado dd/mm" cinza + urgência "futuro") e tem
        um filtro próprio pra ocultá-los do MAPA (não da lista) --
        ver o toggle "Futuros" da barra do mapa em planejamento_rotas.html.
        O pipeline automático (criar_rotas_diarias.py/incrementar_
        rotas.py) continua respeitando elegivel_para_data normalmente;
        só a tela manual de planejamento passou a mostrar tudo. Cada
        item do pool também traz "numero_nf" (rascunhos_rota.
        carregar_nf_por_codigo_pedido, casado pelo código BASE) quando
        já existe NF processada pro pedido -- entra na busca do front
        junto de código/remetente/destinatário/endereço (Hugo, 14/08).
        Cada item também traz "tipo_area" (None | "sp_nao_atendido" |
        "fora_sp", mesma classificação de notificar_area_nao_atendida.
        identificar_area_nao_atendida) -- pedido do Hugo, 20/08: pedido
        fora da área de atendimento (mesmo critério que o pipeline
        automático usa pra EXCLUIR da roteirização) precisa aparecer
        separado num 3º bloco da tela ("Fora da área"), não misturado em "pra
        rotear hoje" nem em "agendados pra depois" -- essa tela manual
        não tinha esse filtro antes, então um pedido assim ficava
        indistinguível dos demais no pool e podia ser arrastado pra uma
        rota sem ninguém perceber que era fora de área;
      - "resumo_agendados": TODO agendado não finalizado, independente
        da data, agregado por dia e região (_resumo_pedidos_agendados;
        pedido do Hugo, 12/08 -- substitui o antigo "resumo do futuro").
        Não finalizado = not_assigned (a mesma busca do pool) + accepted
        + on_route (2 buscas extras, leves: são só as paradas das rotas
        vivas do momento); done e canceled ficam de fora. Aqui NÃO se
        desconta quem está em rascunho: o resumo é a foto da demanda
        agendada, o pool é a bancada de trabalho;
      - "agendamentos_por_service_id": {service_id: data ISO} de TODO
        not_assigned com agendamento válido -- usado por
        buscar_dados_planejamento pra mostrar o agendamento também nas
        paradas já em rascunho (que continuam not_assigned na VUUPT até
        o envio), sem precisar de coluna nova em rascunhos_parada;
      - "tipos_area_por_service_id": {service_id: tipo_area} igual
        acima, mesmo motivo -- buscar_dados_planejamento usa pra marcar
        "tipo_area" também nas paradas já em rascunho (pedido pode ter
        sido colocado numa rota manualmente antes de ficar fora de área,
        ou por engano): o card continua mostrando o badge de alerta
        mesmo dentro da rota, e se for removido de volta pro pool, cai
        na seção certa ("Fora da área") em vez de "Pra rotear hoje";
      - "em_rota_de_outro_dia": [{service_id, codigo, data_alvo, rota}] dos
        not_assigned que ficaram fora do pool por estarem num rascunho vivo
        de OUTRO dia (Mudar data, regra 23, 22/12), pra tela dizer quais são.
    """
    config = config or _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    gmaps_key = config.get("google_maps", {}).get("api_key", "")

    rascunhos_ativos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    ids_em_rascunho = {p["service_id"] for r in rascunhos_ativos for p in r["paradas"]}
    # Mudar data (regra 23, 22/12): pedido em rascunho vivo de OUTRO dia (hoje em diante) tambem
    # fica fora do pool; a tela lista quais sao (em_rota_de_outro_dia)
    em_outro_dia = {sid: r for sid, r in rascunhos_rota.rascunho_vivo_por_service_id(date.today()).items()
                    if sid not in ids_em_rascunho}

    remetentes_por_id = carregar_remetentes_por_sender_id()
    vuupt = VuuptClient(token)
    # Fonte do pool (Hugo, 24/09): Vuupt ao vivo OU o núcleo, pela chave
    # planejamento.fonte_pool -- ver nucleo/pool.py. Mesmo formato de item.
    servicos_brutos = listar_pool_not_assigned(config, vuupt)
    nf_por_codigo = rascunhos_rota.carregar_nf_por_codigo_pedido(
        {c for s in servicos_brutos for c in _codigos_base_lista(s.get("code", ""))})

    # nível de dificuldade / horário de atendimento por destinatário
    # (Hugo, 22/08 -- ver regras/complexidade_entrega.py e a opção "Nível
    # / horário de atendimento" do menu de contexto): carregado uma vez
    # por chamada, igual remetentes_por_id/nf_por_codigo acima.
    caminho_niveis = config.get("complexidade_entrega", {}).get("planilha", "")
    mapa_niveis = carregar_niveis(caminho_niveis)
    mapa_horarios = carregar_horarios(caminho_niveis)
    ajustes_manuais = carregar_ajustes_manuais()
    janelas_confirmadas = carregar_janelas_confirmadas(rascunhos_rota.DB_PATH)
    _, retidos_pool = trava_classificacao.separar(servicos_brutos, mapa_niveis, ajustes_manuais,
                                                  rascunhos_rota.DB_PATH)
    ids_sem_classificacao = {s["id"] for s in retidos_pool}

    # Mesma classificação usada pelo pipeline automático pra excluir da
    # roteirização (roteirizacao/notificar_area_nao_atendida.py) -- aqui só
    # rotula o item do pool (tipo_area), não bloqueia nada: o Hugo continua
    # podendo arrastar manualmente se decidir atender mesmo assim.
    tipos_area: dict[int, str] = {}
    try:
        from notificar_area_nao_atendida import identificar_area_nao_atendida
        for s, tipo in identificar_area_nao_atendida(servicos_brutos, gmaps_key):
            tipos_area[s["id"]] = tipo
    except Exception as e:
        logger.warning(f"Falha ao classificar área não atendida pro pool (tela segue sem essa marcação): {e}")

    # Filtro "fora de SP e Grande SP" do modal de filtros (Hugo, 14/12): só rotula.
    fora_regiao_sp_ids: set[int] = set()
    try:
        from notificar_area_nao_atendida import identificar_fora_regiao_sp
        fora_regiao_sp_ids = identificar_fora_regiao_sp(servicos_brutos, gmaps_key)
    except Exception as e:
        logger.warning(f"Falha ao classificar fora de SP/Grande SP pro pool (filtro fica sem resultado): {e}")

    # Dedicado (Hugo, 23/09): só rotula o card ("Dedicado · R$ X"); quem
    # tira da rota automática é a roteirização (roteirizacao/dedicados.py).
    dedicados_por_id: dict[int, dict] = {}
    try:
        from dedicados import dedicados_por_servico
        dedicados_por_id = dedicados_por_servico(servicos_brutos)
    except Exception as e:
        logger.warning(f"Falha ao marcar dedicados pro pool (tela segue sem essa marcação): {e}")

    # Segurado (Hugo, 29/09): pedido de rota fraca adiado pra consolidar.
    # Só rotula o card; continua selecionável pra rota manual.
    segurados_por_id: dict[int, dict] = {}
    try:
        from pedidos_segurados import segurados_por_servico
        segurados_por_id = segurados_por_servico(servicos_brutos, data_alvo)
    except Exception as e:
        logger.warning(f"Falha ao marcar segurados pro pool (tela segue sem essa marcação): {e}")

    # Retornando (editar rota enviada, 10/11): pedido tirado de rota iniciada,
    # no carro do motorista. Continua no pool com selo; o front bloqueia o arraste.
    retornando_por_id: dict[int, dict] = {}
    try:
        import pedidos_retornando
        retornando_por_id = pedidos_retornando.retornando_por_servico(servicos_brutos)
    except Exception as e:
        logger.warning(f"Falha ao marcar retornando pro pool (tela segue sem essa marcação): {e}")

    # Dia fixo fora do dia (Hugo, 23/09): só rotula; o aviso é do botão
    # "Roteirizar" no front. Vale pro pool e pras paradas já em rascunho.
    fora_dia_fixo: dict[int, str] = {}
    datas_agendadas = _datas_agendadas_confirmadas()
    for s in servicos_brutos:
        aviso = _aviso_dia_fixo(s, data_alvo,
                                datas_agendadas.get(str(s.get("code") or "").lstrip("#").strip()))
        if aviso:
            fora_dia_fixo[s["id"]] = aviso

    # Cliente que não recebe no dia do pedido (Hugo, 27/11): só rotula; quem
    # realoca são as rodadas e o salvar do modal (roteirizacao/realocar_dia_fechado.py).
    cliente_fechado: dict[int, str] = {}
    try:
        import realocar_dia_fechado as rdf
        import registro_dia_fixo
        if any(aj.get("dias_semana") for aj in ajustes_manuais.values()):
            conn_origem = registro_dia_fixo.conectar()
            try:
                for s in servicos_brutos:
                    dia = rdf.dia_do_pedido(s, data_alvo)
                    if not rdf.fechado_no_dia(s, dia, ajustes_manuais):
                        continue
                    aviso = rdf.texto_dia_fechado(s, dia, ajustes_manuais)
                    if rdf.data_e_do_cliente(s, dia, conn_origem):
                        aviso += " · data pedida pelo cliente, mantida"
                    cliente_fechado[s["id"]] = aviso
            finally:
                conn_origem.close()
    except Exception as e:
        logger.warning(f"Falha ao marcar clientes que não recebem no dia (tela segue sem essa marcação): {e}")

    # Pool é sempre a FOTO AO VIVO do not_assigned na VUUPT -- não existe
    # "pool de um dia passado" (pedido do Hugo, 23/08: plano de dia
    # anterior a hoje é só consulta, sem editar/cancelar nem oferecer
    # pedido pra rotear ali). resumo_agendados/agendamentos/tipos_area
    # abaixo continuam calculados do jeito de sempre -- não são "o
    # Pool", e já eram os mesmos pra qualquer data_alvo antes desta trava.
    em_rota_de_outro_dia: list[dict] = []
    if data_alvo < date.today():
        pool = []
    else:
        pool = [
            _servico_para_pool(s, remetentes_por_id, nf_por_codigo, tipos_area.get(s["id"]),
                                mapa_niveis, mapa_horarios, ajustes_manuais, janelas_confirmadas,
                                dedicados_por_id.get(s["id"]))
            for s in servicos_brutos
            if s["id"] not in ids_em_rascunho and s["id"] not in em_outro_dia
        ]
        em_rota_de_outro_dia = sorted(
            ({"service_id": s["id"], "codigo": s.get("code", ""), "data_alvo": em_outro_dia[s["id"]]["data_alvo"],
              "rota": em_outro_dia[s["id"]]["nome"]} for s in servicos_brutos if s["id"] in em_outro_dia),
            key=lambda x: (x["data_alvo"], x["codigo"]))
        for p in pool:
            p["fora_dia_fixo"] = fora_dia_fixo.get(p["service_id"])
            p["cliente_fechado"] = cliente_fechado.get(p["service_id"])
            p["fora_regiao_sp"] = p["service_id"] in fora_regiao_sp_ids
            p["segurado"] = segurados_por_id.get(p["service_id"])
            r = retornando_por_id.get(p["service_id"])
            p["retornando"] = ({"motorista_nome": r.get("motorista_nome"), "motivo": r.get("motivo"),
                                "criado_em": r.get("criado_em")} if r else None)
        marcar_pausados_cliente(pool, servicos_brutos)
        pool.sort(key=lambda p: p["codigo"])
        # Nao carregado (checklist de carregamento): so rotula, nao bloqueia roterizacao
        try:
            from nucleo import banco as _banco_nucleo
            _conn_nc = _banco_nucleo.conectar()
            try:
                anotar_nao_carregados(pool, _conn_nc)
            finally:
                _conn_nc.close()
        except Exception as e:
            logger.warning(f"Falha ao marcar nao carregado pro pool (tela segue sem o selo): {e}")
    # Situação na Stokki (Hugo, 19/10): bloco "Em separação na Stokki" do pool
    retrato_stokki, retrato_stokki_em = carregar_retrato_stokki()
    anotar_situacao_stokki(pool, retrato_stokki)

    agendamentos_por_service_id = {}
    for s in servicos_brutos:
        agendado = _data_agendada(s)
        if agendado:
            agendamentos_por_service_id[s["id"]] = agendado.isoformat()

    # Agendado já em rota (accepted/on_route) também é "não finalizado".
    # Falha aqui não derruba a tela: o resumo fica só com os
    # not_assigned, que continuam sendo a maior parte.
    # O resumo de agendados continua lendo accepted/on_route da Vuupt com
    # qualquer fonte (revisão 24/09): o EM_ROTA do núcleo inclui assigned e
    # arrived, exclui retirada, e não passa pelo comparador em sombra --
    # mudaria o resumo sem ninguém medir. Migra numa etapa própria.
    servicos_resumo = list(servicos_brutos)
    for status_rota in ("accepted", "on_route"):
        try:
            servicos_resumo += vuupt.listar_servicos(
                [{"field": "status", "operator": "eq", "value": status_rota}], per_page=100)
        except Exception as e:
            logger.warning(f"Falha ao buscar serviços '{status_rota}' pro resumo de agendados: {e}")

    # Retiradas no galpão (Hugo, 28/08): bloco PRÓPRIO, fora do pool --
    # são serviços avulsos "[RETIRADA] ..." atribuídos ao agente fixo de
    # retiradas (status assigned/accepted/..., nunca not_assigned), então
    # nunca entram em rota nem no pool; a tela só mostra pra acompanhar.
    # Falha aqui não derruba a tela.
    pool_retiradas: list[dict] = []
    try:
        cfg_ret = config_retiradas(config)
        if cfg_ret["ativo"] and data_alvo >= date.today():
            servicos_ret = [s for s in vuupt.listar_servicos_do_agente(cfg_ret["agent_id"], STATUSES_ABERTOS)
                            if eh_servico_retirada(s)]
            nf_ret = rascunhos_rota.carregar_nf_por_codigo_pedido(
                {c for s in servicos_ret for c in _codigos_base_lista(s.get("code", ""))})
            pool_retiradas = [_servico_para_retirada(s, remetentes_por_id, nf_ret) for s in servicos_ret]
            pool_retiradas.sort(key=lambda p: p["codigo"])
    except Exception as e:
        logger.warning(f"Falha ao carregar retiradas no galpão pro planejamento (tela segue sem o bloco): {e}")

    return {
        "pool": pool,
        "em_rota_de_outro_dia": em_rota_de_outro_dia,
        "pool_retiradas": pool_retiradas,
        "ids_sem_classificacao": ids_sem_classificacao,
        "retrato_stokki_em": retrato_stokki_em,
        "retrato_stokki": retrato_stokki,
        "resumo_agendados": _resumo_pedidos_agendados(servicos_resumo),
        "agendamentos_por_service_id": agendamentos_por_service_id,
        "tipos_area_por_service_id": tipos_area,
        "dedicados_por_service_id": dedicados_por_id,
        "fora_dia_fixo_por_service_id": fora_dia_fixo,
        "cliente_fechado_por_service_id": cliente_fechado,
    }


def _anotar_rota_enviada(rascunho: dict) -> None:
    """Card da rota ENVIADA (editar rota enviada, 10/11): `status_vuupt` por parada e
    `rota_iniciada`, lidos do espelho do nucleo (ate 15 min atrasado, so pra exibir --
    a acao de tirar/trocar confere ao vivo na Vuupt)."""
    import edicao_rota
    espelho = rascunhos_rota.espelho_rota_enviada(rascunho["vuupt_route_id"])
    for p in rascunho["paradas"]:
        p["status_vuupt"] = espelho["paradas"].get(p["service_id"])
        # ja iniciada/finalizada no app proprio (anda na frente da Vuupt): nao muda de posicao
        p["comecada_app"] = p["service_id"] in espelho["comecadas_app"]
    rascunho["rota_iniciada"] = edicao_rota.rota_iniciada({
        "status": espelho["status_rota"],
        "servicos": [{"status": p["status_vuupt"]} for p in rascunho["paradas"]],
    })


def _anotar_centro_expandido(rascunhos: list[dict]) -> None:
    """Aviso de rodizio na troca de carro pelo card (editar rota enviada, 10/11):
    `tem_centro_expandido` = alguma parada com coordenada dentro do Centro Expandido
    (mesmo poligono da alocacao, roteirizacao/rodizio_sp). Parada sem coordenada nao conta."""
    from rodizio_sp import em_area_rodizio
    for r in rascunhos:
        r["tem_centro_expandido"] = any(
            p.get("latitude") is not None and p.get("longitude") is not None
            and em_area_rodizio(float(p["latitude"]), float(p["longitude"]))
            for p in r["paradas"])


def carregar_chegadas_carregamento(rascunho_ids: list[int], db_path=None) -> dict[int, dict]:
    """{rascunho_id: {em, distancia_km}}: "Cheguei para carregar" do app dos motoristas
    (evento ROTA_CHEGADA_CARREGAMENTO, nucleo/operacao.py), so do motorista atual da rota."""
    import sqlite3
    if not rascunho_ids:
        return {}
    marcas = ",".join("?" * len(rascunho_ids))
    try:
        conn = sqlite3.connect(str(db_path or rascunhos_rota.DB_PATH))
        try:
            linhas = conn.execute(f"""
                SELECT r.rascunho_id, e.ocorrido_em, e.dados_json
                FROM nucleo_rotas r
                JOIN nucleo_eventos e ON e.rota_id = r.id AND e.agent_id = r.agent_id
                                     AND e.tipo = 'ROTA_CHEGADA_CARREGAMENTO'
                WHERE r.rascunho_id IN ({marcas}) AND r.status != 'CANCELADA'
                ORDER BY e.ocorrido_em, e.id
            """, list(rascunho_ids)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"Chegada para carregamento indisponivel no planejamento: {e}")
        return {}
    chegadas = {}
    for rascunho_id, em, dados in linhas:   # o mais recente fica
        try:
            distancia = (json.loads(dados) if dados else {}).get("distancia_km")
        except (ValueError, AttributeError):
            distancia = None
        chegadas[rascunho_id] = {"em": em, "distancia_km": distancia}
    return chegadas


def _contadores_divulgacao(rascunho_ids: list) -> dict:
    """Contador do link divulgado em grupos, pro card da rota (Hugo, 24/12: fica no card mesmo depois
    de escolhida). Nunca derruba a tela: qualquer erro deixa os cards sem a linha."""
    try:
        from nucleo import banco as nucleo_banco, divulgacao_rota
        conn = nucleo_banco.conectar()
        try:
            return divulgacao_rota.contadores(conn, rascunho_ids)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("planejamento: contador da divulgacao nao carregou (%s)", e)
        return {}


def _escolhas_oferta(rascunho_ids: list) -> dict:
    """Quem pegou a rota pela oferta e se a equipe ja confirmou (Hugo, 24/12; nucleo/escolha_oferta.py),
    pro card da rota. Nunca derruba a tela: qualquer erro deixa os cards sem a linha."""
    try:
        from nucleo import banco as nucleo_banco, escolha_oferta
        conn = nucleo_banco.conectar()
        try:
            return escolha_oferta.situacao_dos_cards(conn, rascunho_ids)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("planejamento: escolha de oferta nao carregou (%s)", e)
        return {}


def buscar_dados_planejamento(data_alvo: date | None = None) -> dict:
    """
    Retorna {"data_alvo", "rascunhos": [...], "pool": [...],
    "resumo_agendados": [...], "base", "google_maps_key",
    "motoristas": [...]} pra tela de planejamento.

    Cada rascunho vem com "badges" (avisos de trava estourada) já
    calculados. O pool é TODO not_assigned que ainda não está em nenhum
    rascunho do lote ativo (inclusive agendado pra data futura, Hugo
    14/08 -- ver buscar_pool_e_agendados); resumo_agendados é todo
    pedido agendado não finalizado, por dia e região.
    """
    data_alvo = data_alvo or date.today()
    config = _carregar_config()
    gmaps_key = config.get("google_maps", {}).get("api_key", "")

    from geocodificacao import geocodificar
    coords_base = geocodificar(ENDERECO_BASE, gmaps_key)

    rascunhos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    confirmacoes_dia = listar_confirmacoes_do_dia(data_alvo)
    chegadas = carregar_chegadas_carregamento([r["id"] for r in rascunhos])
    _ofertas_das_rotas_enviadas(rascunhos)
    _carregamento_das_rotas_enviadas(rascunhos, config)
    for r in rascunhos:
        r["badges"] = _badges_trava(r)
        r["chegada_carregamento"] = chegadas.get(r["id"])
        r["selo_tarde"] = _selo_tarde(r)
        # confirmação do motorista (página pública na VPS, ver
        # confirmacao_motoristas/) só existe pra rota já enviada à
        # VUUPT -- rascunho ainda pode trocar de motorista até lá.
        r["confirmacao_motorista"] = (
            confirmacoes_dia.get(r["agent_id"])
            if r["status"] == rascunhos_rota.STATUS_ENVIADO and r["agent_id"] is not None
            else None
        )
        # oferta do marketplace (Hugo, 22/08) só existe enquanto o
        # rascunho está OFERTADA -- depois de escolhida, o rascunho já
        # volta pra RASCUNHO com motorista preenchido (ver
        # rascunhos_rota.aplicar_escolha_motorista), então não tem
        # oferta pendente pra mostrar. STATUS_OFERTADA só existe na
        # versão de rascunhos_rota.py do marketplace, ainda não
        # commitada -- getattr com default None faz essa comparação
        # sempre dar False (nenhum rascunho "ofertado") em vez de
        # AttributeError, até o marketplace ser deployado de verdade
        # (achado 22/08: rodava em TODA carga de /planejamento assim
        # que o lote do dia tivesse pelo menos 1 rascunho -- derrubava
        # a tela inteira).
        if r["status"] == getattr(rascunhos_rota, "STATUS_OFERTADA", None):
            from regras import ofertas_rota
            oferta = ofertas_rota.buscar_por_rascunho(r["id"])
            r["oferta"] = {
                "resumo": json.loads(oferta["resumo_json"]),
                "qtd_elegiveis": len(json.loads(oferta["agent_ids_elegiveis"])),
            } if oferta else None
        else:
            r["oferta"] = None

    divulgacoes = _contadores_divulgacao([r["id"] for r in rascunhos])
    escolhas = _escolhas_oferta([r["id"] for r in rascunhos])
    for r in rascunhos:
        r["divulgacao"] = divulgacoes.get(r["id"])
        r["escolha_oferta"] = escolhas.get(r["id"])

    _badges_lote(rascunhos)

    pool_e_agendados = buscar_pool_e_agendados(data_alvo, config)

    # agendamento das paradas já em rascunho vem da MESMA busca do pool
    # (elas continuam not_assigned na VUUPT até o envio) -- pedido do
    # Hugo, 12/08: mostrar o agendamento também nos cards das rotas
    agendamentos = pool_e_agendados["agendamentos_por_service_id"]
    # tipo_area: mesmo princípio -- pedido do Hugo, 20/08: pedido fora
    # da área de atendimento continua marcado (badge de alerta) mesmo
    # se já estiver dentro de um rascunho, e volta pra seção certa do
    # pool ("Fora da área") se for removido da rota de novo.
    tipos_area = pool_e_agendados["tipos_area_por_service_id"]
    dedicados_rascunho = pool_e_agendados.get("dedicados_por_service_id") or {}
    fora_dia_fixo_rascunho = pool_e_agendados.get("fora_dia_fixo_por_service_id") or {}
    cliente_fechado_rascunho = pool_e_agendados.get("cliente_fechado_por_service_id") or {}
    # NF: mesmo princípio, mas casada pelo código do pedido (não muda
    # com o envio) -- pedido do Hugo, 14/08: buscar pedido pela NF
    # também dentro de rotas já montadas, não só no pool
    nf_por_codigo_rascunho = rascunhos_rota.carregar_nf_por_codigo_pedido(
        {c for r in rascunhos for p in r["paradas"] for c in _codigos_base_lista(p["codigo"])})
    for r in rascunhos:
        # previsão de chegada por parada na ordem atual (Hugo, 09/09) --
        # só pra rota com alguma janela (é quando a hora importa)
        sim = _simular_rascunho(
            r["paradas"],
            hora_saida=_hora_saida_tarde(r))
        for i, p in enumerate(r["paradas"]):
            p["agendado_para"] = agendamentos.get(p["service_id"])
            p["tipo_area"] = tipos_area.get(p["service_id"])
            p["dedicado"] = dedicados_rascunho.get(p["service_id"])
            p["fora_dia_fixo"] = fora_dia_fixo_rascunho.get(p["service_id"])
            p["cliente_fechado"] = cliente_fechado_rascunho.get(p["service_id"])
            p["sem_classificacao"] = p["service_id"] in pool_e_agendados["ids_sem_classificacao"]
            p["numero_nf"] = ", ".join(filter(None, (
                nf_por_codigo_rascunho.get(c, "") for c in _codigos_base_lista(p["codigo"])
            )))
            p["chegada_prevista"] = _horas_para_hhmm(sim["chegadas"][i]) if sim else None
            p["fora_janela"] = bool(sim and i in sim["fora_janela"])
        # selo "Em separação" etc. também na parada da rota (Hugo, 09/11), não só no pool
        anotar_situacao_stokki(r["paradas"], pool_e_agendados["retrato_stokki"])
        if r["status"] == rascunhos_rota.STATUS_ENVIADO and r["vuupt_route_id"]:
            try:
                _anotar_rota_enviada(r)
            except Exception as e:  # noqa: BLE001 -- enfeite do card: a tela carrega sem ele
                logger.warning(f"Card da rota {r['vuupt_route_id']} sem status da Vuupt: {e}")

    # motorista de verdade sai sempre com carro (spec 4): a tela mostra o aviso
    veiculos_regras.anotar_falta_carro(rascunhos, placas_veiculos_vuupt(config))
    try:
        _anotar_centro_expandido(rascunhos)
    except Exception as e:  # noqa: BLE001 -- so o aviso de rodizio na troca de carro
        logger.warning(f"Aviso de Centro Expandido nao calculado: {e}")

    cfg_motoristas = config.get("motoristas", {})
    catalogo = CatalogoMotoristas.carregar(cfg_motoristas.get("planilha", ""), cfg_motoristas.get("json_fallback", ""))
    from rodizio_sp import placa_restrita_no_dia
    motoristas = [
        {"agent_id": m.agent_id, "vehicle_id": m.vehicle_id, "nome": m.nome, "tipo_veiculo": m.tipo_veiculo,
         "ativo": m.ativo, "dias_disponiveis": m.dias_disponiveis,
         "posicao": m.posicao, "placa": m.placa,
         "rodizio_no_dia": placa_restrita_no_dia(m.placa, data_alvo.weekday())}
        for m in catalogo.motoristas
    ]
    disponibilidade_ajustes = carregar_ajustes_dia(data_alvo)
    exige_confirmacao = confirmacao_exigida(data_alvo)

    # Resumo do marketplace (Hugo, 23/08): total publicado + por região,
    # pro topo da tela -- computado aqui (não em JS) porque toda ação de
    # publicar/despublicar já recarrega a página inteira (location.reload
    # em planejamento_rotas.html), então o número sempre vem fresco.
    ofertadas = [r for r in rascunhos if r["oferta"]]
    contagem_regiao: dict[str, int] = {}
    for r in ofertadas:
        regiao = r["oferta"]["resumo"].get("regiao") or "Região não identificada"
        contagem_regiao[regiao] = contagem_regiao.get(regiao, 0) + 1
    resumo_ofertas = {
        "total": len(ofertadas),
        "por_regiao": sorted(contagem_regiao.items(), key=lambda item: (-item[1], item[0])),
    }

    return {
        "data_alvo": data_alvo.strftime("%d/%m/%Y"),
        "data_alvo_iso": data_alvo.isoformat(),
        "rascunhos": rascunhos,
        "pool": pool_e_agendados["pool"],
        "em_rota_de_outro_dia": pool_e_agendados["em_rota_de_outro_dia"],
        "pool_retiradas": pool_e_agendados["pool_retiradas"],
        "retrato_stokki_em": pool_e_agendados["retrato_stokki_em"],
        "resumo_agendados": pool_e_agendados["resumo_agendados"],
        "base": {"lat": coords_base[0], "lng": coords_base[1]} if coords_base else None,
        "google_maps_key": gmaps_key,
        "motoristas": motoristas,
        # Motorista virtual LALAMOVE + veículos do seletor do card (ver
        # lalamove_integracao.py e config.yaml lalamove.veiculos)
        "lalamove": _dados_lalamove(config),
        "resumo_ofertas": resumo_ofertas,
        "disponibilidade_ajustes": disponibilidade_ajustes,
        "exige_confirmacao": exige_confirmacao,
        "limite_alerta_caixas": LIMITE_ALERTA_CAIXAS,
        # Limites das travas pro card de rota mostrar a ocupação como
        # barra ANTES de estourar (redesenho 13/08) -- os badges de
        # trava continuam sendo a palavra final (nível/distância não
        # viram barra).
        "travas": _travas_card(),
        # {sender_id: "Seco"|"Refrigerado"|"Congelado"} pro chip do modo "só
        # número" mostrar a faixa de carga (Hugo, 14/08) -- sender_id sem
        # entrada aqui é tratado como Seco no cliente (mesmo padrão de
        # classificar_tipo_carga).
        "tipos_carga_por_sender": carregar_tipos_carga_por_sender(_DB_PATH),
    }


_PADRAO_INDICE_ROTA = re.compile(r"#(\d+)\s*$")


def roteirizar_selecionados(data_alvo: date, service_ids: list[int],
                            modelo_forcado: str | None = None,
                            max_paradas_por_rota: int | None = TAMANHO_MAXIMO_ROTA) -> dict:
    """
    Roda o criador de rotas (criar_rotas_diarias.roteirizar_para_
    rascunhos: partição Seco/Frio, seleção de modelo + 2-opt; as rotas
    nascem sem motorista desde 14/12) SÓ com os pedidos selecionados no pool -- botão
    "Roteirizar" da tela (pedido do Hugo, 12/08). Os rascunhos gerados
    entram no lote ATIVO da data (não num lote novo, que esconderia os
    rascunhos já em edição -- a tela mostra sempre só o lote mais
    recente).

    `modelo_forcado` (Hugo, 15/08): nome de um esquema específico do
    Laboratório de Roteirização (ex. "CEP real") pra rodar em vez da
    comparação automática entre modelos -- ver selecao_modelo.
    escolher_melhor_modelo. `None` mantém o comportamento automático.

    `max_paradas_por_rota` (Hugo, 15/08): teto de pedidos por rota pra
    essa roteirização -- padrão é a mesma trava do pipeline automático
    (TAMANHO_MAXIMO_ROTA, 18); `None` remove o limite (repassado como
    está pra criar_rotas_diarias.roteirizar_para_rascunhos, que troca
    por um teto bem folgado -- as travas de volume/distância/nível
    continuam valendo do mesmo jeito).

    Os serviços são rebuscados AO VIVO na VUUPT (o pool da tela não
    carrega o customer.code, que a classificação de nível exige) --
    pedido selecionado que já saiu do not_assigned nesse meio-tempo, ou
    que outra aba já colocou em rascunho, fica de fora e é contado em
    "pedidos_indisponiveis".

    Numeração '#N' continua do lote ativo (rascunhos ENVIADOS inclusive
    -- já são rotas reais do dia).

    Retorna {"rotas_criadas", "pedidos_roteirizados", "pedidos_indisponiveis"}.
    """
    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")

    rascunhos_ativos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    ids_em_rascunho = {p["service_id"] for r in rascunhos_ativos for p in r["paradas"]}
    # Mudar data (regra 23, 22/12): rascunho vivo de outro dia tambem conta como indisponivel
    ids_planejados = ids_em_rascunho | rascunhos_rota.service_ids_em_rascunho_vivo(date.today())

    vuupt = VuuptClient(token)
    servicos_brutos = listar_pool_not_assigned(config, vuupt)
    por_id = {s["id"]: s for s in servicos_brutos}

    selecionados = [por_id[sid] for sid in service_ids if sid in por_id and sid not in ids_planejados]
    indisponiveis = len(service_ids) - len(selecionados)
    # Em espera a pedido do cliente (27/10): pausado selecionado à mão também
    # fica de fora (a tela só marca o card); conta à parte de "indisponíveis".
    import pedidos_pausados_cliente
    selecionados, pausados = pedidos_pausados_cliente.separar_pausados(selecionados)
    # Trava de classificacao (26/12): CNPJ sem nivel fica no pool.
    caminho_niveis = config.get("complexidade_entrega", {}).get("planilha", "")
    selecionados, sem_classificacao = trava_classificacao.separar(
        selecionados, carregar_niveis(caminho_niveis), carregar_ajustes_manuais(), rascunhos_rota.DB_PATH)
    if sem_classificacao and not selecionados:
        raise ValueError(f"Cliente (CNPJ) sem classificação: {trava_classificacao.descrever(sem_classificacao)}. "
                         f"{trava_classificacao.COMO_LIBERAR}")
    # Data automática não é agendamento do cliente (marca; não anda a data aqui).
    from datas_automaticas import marcar_datas_automaticas
    marcar_datas_automaticas(selecionados)
    # Retornando (editar rota enviada, 10/11): no carro do motorista, so entra em rota depois do /retornos.
    import pedidos_retornando
    selecionados, retornando = pedidos_retornando.separar_retornando(selecionados)
    if retornando and not selecionados and not pausados:
        raise ValueError("Os pedidos selecionados estão retornando ao galpão e só entram em rota "
                         "depois do recebimento em /retornos.")
    if pausados and not selecionados:
        raise ValueError("Os pedidos selecionados estão em espera a pedido do cliente "
                         "e não entram em rota. Retome a espera antes de roteirizar.")
    if not selecionados:
        raise ValueError("Nenhum dos pedidos selecionados está disponível pra roteirizar "
                         "(já em rascunho ou não estão mais 'not_assigned' na VUUPT). "
                         "Atualize a página e tente de novo.")

    indice_inicial = 1
    for r in rascunhos_ativos:
        m = _PADRAO_INDICE_ROTA.search(r["nome"] or "")
        if m:
            indice_inicial = max(indice_inicial, int(m.group(1)) + 1)

    # import tardio de propósito: puxa o pipeline inteiro (selecao_modelo,
    # alocacao_motoristas, notificadores...) -- só paga esse custo quando
    # o botão é usado, não em todo GET /planejamento
    import criar_rotas_diarias

    rascunhos_novos = criar_rotas_diarias.roteirizar_para_rascunhos(
        selecionados, data_alvo, config,
        indice_inicial=indice_inicial,
        sufixo_label=" (seleção manual)",
        modelo_forcado=modelo_forcado,
        tamanho_maximo=max_paradas_por_rota,
    )
    if not rascunhos_novos:
        raise ValueError("O criador de rotas não gerou nenhuma rota pra essa seleção.")

    referencia = rascunhos_rota.referencia_para_rascunho_manual(data_alvo)
    rascunhos_rota.criar_lote_rascunhos(data_alvo, rascunhos_novos, lote_id=referencia["lote_id"])

    return {
        "rotas_criadas": len(rascunhos_novos),
        "pedidos_roteirizados": sum(len(r["sublote"]) for r in rascunhos_novos),
        "pedidos_indisponiveis": indisponiveis,
        "sem_classificacao": [trava_classificacao.descrever([s]) for s in sem_classificacao],
        "pedidos_pausados": len(pausados),
        "pedidos_retornando": len(retornando),
    }


def _servico_de_parada(parada: dict) -> dict:
    """Dict no formato bruto da VUUPT (chaves que as regras de
    roteirização leem: address/latitude/longitude/sender_id/dimension_3
    + as '_...' injetadas) a partir de um item do pool ou de uma parada
    de rascunho -- as duas têm as MESMAS chaves (rascunhos_rota.
    _parada_de_servico / _servico_para_pool)."""
    return {
        "id": parada["service_id"],
        "code": parada.get("codigo", ""),
        "address": parada.get("endereco", ""),
        "latitude": parada.get("latitude"),
        "longitude": parada.get("longitude"),
        "sender_id": parada.get("sender_id"),
        "dimension_3": parada.get("volume_caixas"),
        "_nivel_dificuldade": parada.get("nivel_dificuldade"),
        "_horario_atendimento_inicio": parada.get("horario_atendimento_inicio"),
        "_horario_atendimento_fim": parada.get("horario_atendimento_fim"),
        "_janela_inicio": parada.get("janela_inicio"),
        "_janela_fim": parada.get("janela_fim"),
    }


def _classe_carga(sender_id, mapa_tipos_carga: dict) -> str:
    """'frio' (Refrigerado/Congelado) ou 'seco' pelo cadastro do
    embarcador -- mesma classificação da partição do criador diário."""
    tipo_carga, _ = classificar_tipo_carga(sender_id, mapa_tipos_carga)
    return "frio" if tipo_carga in TIPOS_CARGA_FRIA else "seco"


def _carga_compativel(classes_rota: set[str], classe_pedido: str) -> bool:
    """Pedido só entra num rascunho que já leva carga da MESMA classe
    (ou rota vazia, ou rota já mista) -- decidido pelo CONTEÚDO da rota,
    não pelo rótulo 'particao' (rota manual nasce rotulada 'Seco' mesmo
    quando o Hugo montou ela com pedidos frios)."""
    return not classes_rota or classe_pedido in classes_rota


def _cabe_no_rascunho(info: dict, cx_pedido: int, endereco_pedido: str | None) -> bool:
    """Mesma regra de incrementar_rotas._cabe_na_rota: rota comum
    respeita o teto de caixas e, desde 07/10 (Hugo), o de pedidos
    (TAMANHO_MAXIMO_ROTA, 15); rota classificada como veículo grande
    respeita caixas + endereços distintos do PRÓPRIO tipo."""
    tipo = info["tipo_veiculo"]
    if tipo is not None:
        return (info["caixas"] + cx_pedido <= tipo.volume_maximo_cx
                and len(info["enderecos"] | {endereco_pedido}) <= tipo.max_enderecos_distintos)
    return info["qtd"] + 1 <= TAMANHO_MAXIMO_ROTA and info["caixas"] + cx_pedido <= VOLUME_MAXIMO_ROTA


def incrementar_rascunhos_com_selecionados(data_alvo: date, paradas: list[dict], modo_teste: bool = False) -> dict:
    """
    Botão "Incrementar" da barra de seleção do pool (Hugo, 10/09):
    complementa as rotas EM RASCUNHO do lote ativo da data com os
    pedidos selecionados -- versão "de tela" do incrementar_rotas.py,
    só que sobre os rascunhos locais (status RASCUNHO), nunca sobre
    rota já enviada à VUUPT (ENVIADO) nem ofertada a motorista
    (OFERTADA -- mexer nela mudaria a oferta já publicada).

    Cada pedido vai pro rascunho mais próximo (centroide das paradas
    dentro de DISTANCIA_MAXIMA_ROTA_KM) que ainda o comporte, com as
    MESMAS travas do incremento automático: até TAMANHO_MAXIMO_ROTA (15)
    pedidos por rota comum (07/10), caixas (VOLUME_MAXIMO_ROTA ou o do tipo de veículo grande do
    rascunho), macro-região, classe de carga (seco x frio, pelo conteúdo
    da rota), janela de horário, e viagem/zona contra o motorista já
    escolhido no rascunho (rascunho sem motorista não restringe).
    Pedido sem coordenada e que não é viagem cai no rascunho com menos
    pedidos. Quem não coube em nenhum fica no pool ("orfaos").

    O corte de 19h do incremento automático NÃO se aplica: a seleção é
    uma decisão explícita de quem está na tela.

    `paradas` são os itens do pool tal como a tela já os carregou
    (_servico_para_pool -- mesmo contrato de /adicionar-parada), então
    não bate na VUUPT. Rascunhos que ganharam pedido são reordenados com
    o 2-opt (rascunhos_rota.otimizar_sequencia), como o incremento
    automático faz na VUUPT.

    modo_teste=True (incrementar_rotas.py --modo-teste) decide igual mas
    não grava nem reordena nada.

    Retorna {"alocados": [{codigo, rascunho_id, rascunho_nome}],
    "orfaos": [codigos], "pedidos_indisponiveis": N, "rotas_afetadas": N}.
    """
    if not paradas:
        raise ValueError("Nenhum pedido selecionado.")
    config = _carregar_config()
    gmaps_key = config.get("google_maps", {}).get("api_key", "")

    rascunhos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    candidatos = [r for r in rascunhos if r.get("status") == rascunhos_rota.STATUS_RASCUNHO]
    if not candidatos:
        raise ValueError("Nenhuma rota em rascunho pra complementar nessa data -- rotas já enviadas à VUUPT "
                         "não entram. Crie ou roteirize uma rota primeiro.")

    ids_em_rascunho = {p["service_id"] for r in rascunhos for p in r["paradas"]}
    # regra 26 (22/12): pedido em rota de outro dia (de hoje em diante) tambem fica de fora, como no Pool
    ids_em_rascunho |= rascunhos_rota.service_ids_em_rascunho_vivo(date.today())
    novos = [p for p in paradas if p.get("service_id") not in ids_em_rascunho]
    indisponiveis = len(paradas) - len(novos)
    # Retornando (editar rota enviada, 10/11): volta como nao colocado, com o motivo.
    import pedidos_retornando
    retornando_ids = pedidos_retornando.retornando_por_servico([{"id": p.get("service_id")} for p in novos])
    retornando_info = []
    if retornando_ids:
        retornando_info = [{"codigo": p.get("codigo", ""),
                            "motivo": f"Retornando — no carro de {retornando_ids[p['service_id']].get('motorista_nome') or '?'}"}
                           for p in novos if p.get("service_id") in retornando_ids]
        novos = [p for p in novos if p.get("service_id") not in retornando_ids]
    if not novos and retornando_info:
        return {"alocados": [], "orfaos": [r["codigo"] for r in retornando_info], "retornando": retornando_info,
                "pedidos_indisponiveis": indisponiveis, "rotas_afetadas": 0}
    if not novos:
        raise ValueError("Todos os pedidos selecionados já estão em algum rascunho. Atualize a página.")

    # Trava de classificacao (26/12): quem esta retido continua no pool.
    presas = trava_classificacao.retidos(novos, config, rascunhos_rota.DB_PATH)
    sem_classificacao = [trava_classificacao.descrever([p]) for p in presas]
    ids_presos = {p.get("service_id") for p in presas}
    novos = [p for p in novos if p.get("service_id") not in ids_presos]
    if not novos:
        return {"alocados": [], "orfaos": [r["codigo"] for r in retornando_info], "retornando": retornando_info,
                "sem_classificacao": sem_classificacao, "pedidos_indisponiveis": indisponiveis, "rotas_afetadas": 0}

    cfg_motoristas = config.get("motoristas", {})
    catalogo = CatalogoMotoristas.carregar(cfg_motoristas.get("planilha", ""), cfg_motoristas.get("json_fallback", ""))
    motoristas_por_id = {m.agent_id: m for m in catalogo.motoristas}
    mapa_tipos_carga = carregar_tipos_carga_por_sender(rascunhos_rota.DB_PATH)

    from geocodificacao import geocodificar
    coords_base = None
    try:
        coords_base = geocodificar(ENDERECO_BASE, gmaps_key)
        if coords_base:
            definir_coords_base(*coords_base)  # simulador de janelas
    except Exception as e:
        logger.warning(f"Incrementar rascunhos: base sem coordenada ({e}) -- janela julgada na ordem dada.")

    info_rotas = []
    for r in candidatos:
        servicos_rota = [_servico_de_parada(p) for p in r["paradas"]]
        coords = [(float(p["latitude"]), float(p["longitude"])) for p in r["paradas"]
                  if p.get("latitude") not in (None, "") and p.get("longitude") not in (None, "")]
        centroide = (sum(c[0] for c in coords) / len(coords), sum(c[1] for c in coords) / len(coords)) if coords else None
        macros = [macro_regiao_do_servico(s, gmaps_key) for s in servicos_rota]
        info_rotas.append({
            "id": r["id"], "nome": r["nome"],
            "centroide": centroide, "qtd": len(servicos_rota),
            "caixas": sum(int(p.get("volume_caixas") or 1) for p in r["paradas"]),
            "enderecos": {p.get("endereco") for p in r["paradas"]},
            "tipo_veiculo": tipo_por_codigo(r.get("tipo_veiculo")),
            "classes_carga": {_classe_carga(p.get("sender_id"), mapa_tipos_carga) for p in r["paradas"]},
            "macro": Counter(macros).most_common(1)[0][0] if macros else None,
            "agent_id": r.get("agent_id"),
            "servicos": servicos_rota,
            # Rascunho da tarde: janela julgada a partir da saída dele
            "hora_saida": _hora_saida_tarde(r),
        })

    def _cabe_na_janela(info: dict, servico: dict) -> bool:
        candidato = info["servicos"] + [servico]
        if not tem_janela(candidato):
            return True
        try:
            return janela_viavel(candidato, gmaps_key, hora_saida=info["hora_saida"])
        except Exception as e:
            logger.warning(f"  Falha ao checar janela no rascunho '{info['nome']}' (não bloqueia): {e}")
            return True

    alocados, orfaos = [], []
    rotas_afetadas: set[int] = set()
    for parada in novos:
        servico = _servico_de_parada(parada)
        lat, lng = parada.get("latitude"), parada.get("longitude")
        coords_pedido = (float(lat), float(lng)) if lat not in (None, "") and lng not in (None, "") \
            else obter_coordenadas(servico, gmaps_key)
        cx_pedido = int(parada.get("volume_caixas") or 1)
        eh_viagem = classificar_rota_viagem([servico], gmaps_key)
        macro_pedido = macro_regiao_do_servico(servico, gmaps_key)
        zona_pedido = None if eh_viagem else classificar_zona(servico, gmaps_key)
        classe_pedido = _classe_carga(parada.get("sender_id"), mapa_tipos_carga)
        marcado = {"sender_id": parada.get("sender_id")}
        marcar_tipo_carga(marcado, mapa_tipos_carga)
        pedido_seco_confirmado = carga_seca_confirmada(marcado)

        def _motorista_ok(info: dict) -> bool:
            if info["agent_id"] is None:
                return True
            m = motoristas_por_id.get(info["agent_id"])
            if m is None:
                return True  # motorista fora do catálogo: sem preferência conhecida, não restringe
            if eh_viagem and not m.aceita_viagens:
                return False
            if zona_pedido is not None and zona_pedido not in m.zonas_preferidas:
                return False
            if m.apenas_carga_seca and not pedido_seco_confirmado:
                return False  # APENAS_CARGA_SECA (23/09): só pedido Seco de cadastro
            return True

        candidatas = [
            info for info in info_rotas
            if _cabe_no_rascunho(info, cx_pedido, parada.get("endereco"))
            and (info["macro"] is None or info["macro"] == macro_pedido)
            and _carga_compativel(info["classes_carga"], classe_pedido)
            and _motorista_ok(info)
            and _cabe_na_janela(info, servico)
        ]
        escolhida = None
        if coords_pedido:
            # 16/10: rascunho comum também passa pelas travas de trajeto
            # da montagem das 16h (distância até cada parada, km acumulado, 9h)
            no_raio = [info for info in candidatas if info["centroide"]
                       and _distancia_km(*coords_pedido, *info["centroide"]) <= DISTANCIA_MAXIMA_ROTA_KM
                       and (info["tipo_veiculo"] is not None or pedido_cabe_no_trajeto(
                           servico, info["servicos"], gmaps_key,
                           distancia_maxima_km=DISTANCIA_MAXIMA_ROTA_KM,
                           km_acumulado_maximo=KM_ACUMULADO_MAXIMO_ROTA_KM,
                           km_acumulado_maximo_viagem=KM_ACUMULADO_MAXIMO_VIAGEM_KM,
                           eh_viagem_fn=lambda sub: classificar_rota_viagem(sub, gmaps_key),
                           base=coords_base))]
            if no_raio:
                escolhida = min(no_raio, key=lambda info: _distancia_km(*coords_pedido, *info["centroide"]))
        elif not eh_viagem and candidatas:
            escolhida = min(candidatas, key=lambda info: info["qtd"])

        if escolhida is None:
            orfaos.append(parada.get("codigo", ""))
            continue

        if not modo_teste:
            rascunhos_rota.adicionar_parada(escolhida["id"], parada, None)
        escolhida["qtd"] += 1
        escolhida["caixas"] += cx_pedido
        escolhida["enderecos"].add(parada.get("endereco"))
        escolhida["classes_carga"].add(classe_pedido)
        escolhida["servicos"].append(servico)
        if coords_pedido:
            n = escolhida["qtd"]
            c = escolhida["centroide"] or coords_pedido
            escolhida["centroide"] = (
                (c[0] * (n - 1) + coords_pedido[0]) / n, (c[1] * (n - 1) + coords_pedido[1]) / n,
            )
        rotas_afetadas.add(escolhida["id"])
        alocados.append({"codigo": parada.get("codigo", ""), "rascunho_id": escolhida["id"],
                         "rascunho_nome": escolhida["nome"]})
        logger.info(f"  Incrementar rascunhos: {parada.get('codigo')} -> '{escolhida['nome']}' "
                    f"({escolhida['qtd']} pedido(s), {escolhida['caixas']} cx)")

    for rascunho_id in sorted(rotas_afetadas) if not modo_teste else []:
        try:
            rascunhos_rota.otimizar_sequencia(rascunho_id)
        except Exception as e:
            logger.warning(f"  Rascunho {rascunho_id} incrementado mas não reordenado: {e}")

    if orfaos:
        logger.info(f"Incrementar rascunhos: {len(orfaos)} pedido(s) sem rascunho compatível: {orfaos}")
    orfaos = orfaos + [r["codigo"] for r in retornando_info]
    return {
        "alocados": alocados,
        "orfaos": orfaos,
        "retornando": retornando_info,
        "pedidos_indisponiveis": indisponiveis,
        "rotas_afetadas": len(rotas_afetadas),
    }


def alocar_motoristas_rascunhos(data_alvo: date, so_confirmados: bool = False) -> dict:
    """
    Botão "Alocar motoristas" da tela (Hugo, 13/08): roda a MESMA
    alocação equitativa do pipeline (alocacao_motoristas.
    selecionar_motorista_equitativo -- Viagem exige ACEITA_VIAGENS,
    zona predominante, rodízio de placa, menor carga do dia) sobre os
    rascunhos do lote ativo que ainda estão SEM motorista, antes do
    envio à VUUPT -- pensado pras rotas montadas manualmente na tela
    ("+ Nova rota" / "Criar rota" da seleção), que nascem sem
    motorista, e pras que ficaram sem por falta de elegível na
    roteirização automática.

    Escolha manual é respeitada: rascunho que já tem agent_id NÃO é
    tocado (pra realocar um, troque o select dele pra "Sem motorista"
    e clique de novo). O equilíbrio parte das alocações já existentes
    no lote ativo (ENVIADOS inclusive -- já são rotas reais do dia),
    mesma convenção de roteirizar_selecionados.

    Retorna {"alocados": [{rascunho_id, nome, agent_id, vehicle_id,
    motorista_nome}], "sem_elegivel": [nomes], "ja_tinham": N,
    "sem_paradas": N}.

    `so_confirmados` -- botão "Alocar confirmados" (Hugo, 14/12; as rotas
    passaram a nascer sem motorista na roteirização): só entra motorista
    ATIVO com linha disponivel = 1 em disponibilidade_motoristas na data
    (confirmou no app ou a equipe marcou na Disponibilidade); a escala
    semanal não conta. Rota da tarde fica de fora (nasce sem motorista de
    propósito, 23/10) e a rota com MENOS confirmados possíveis recebe
    primeiro, no empate a mais longa -- regra de 20/08 (caso Zona Sul),
    que antes ficava na rodada das 16h. A escolha em cada rota é a de
    sempre (fixo antes de esporádico, depois quem rodou menos). O retorno
    ganha "confirmados" (quantos), "confirmados_sem_rota" (nomes de quem
    terminou sem nenhuma rota no dia) e "tarde" (rotas puladas).
    """
    config = _carregar_config()
    gmaps_key = config.get("google_maps", {}).get("api_key", "")
    cfg_motoristas = config.get("motoristas", {})
    catalogo = CatalogoMotoristas.carregar(cfg_motoristas.get("planilha", ""), cfg_motoristas.get("json_fallback", ""))
    ajustes_disponibilidade = carregar_ajustes_dia(data_alvo)
    motoristas = catalogo.motoristas
    if so_confirmados:
        motoristas = [m for m in motoristas
                      if m.ativo and (ajustes_disponibilidade.get(m.agent_id) or {}).get("disponivel")]

    rascunhos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    contagem_alocacoes_dia: dict[int, int] = {}
    for r in rascunhos:
        if r.get("agent_id"):
            contagem_alocacoes_dia[r["agent_id"]] = contagem_alocacoes_dia.get(r["agent_id"], 0) + 1
    # rodízio justo (Hugo, 22/09) -- mesmo histórico do job noturno
    historico = carregar_historico_justica(data_alvo, config)
    mapa_tipos_carga = carregar_tipos_carga_por_sender(rascunhos_rota.DB_PATH)

    pendentes: list[tuple[dict, list[dict], float]] = []  # (rascunho, sublote, horas)
    ja_tinham = sem_paradas = tarde = 0
    for r in rascunhos:
        if r["status"] != rascunhos_rota.STATUS_RASCUNHO:
            continue
        if r.get("agent_id"):
            ja_tinham += 1
            continue
        if not r["paradas"]:
            sem_paradas += 1
            continue
        if so_confirmados and r.get("turno") == "TARDE":
            tarde += 1
            continue
        # Formato bruto que os classificadores esperam -- ver
        # _sublote_para_elegibilidade (endereço, volume e tipo de carga).
        sublote = _sublote_para_elegibilidade(r["paradas"], mapa_tipos_carga)
        horas_rota = r.get("horas_estimadas")
        if horas_rota is None:
            # rota montada à mão na tela nasce sem horas gravadas -- mesmo
            # estimador de _badges_trava, com as coordenadas das paradas
            horas_rota = estimar_tempo_rota(
                [{"_nivel_dificuldade": p["nivel_dificuldade"] or 1,
                  "latitude": p["latitude"], "longitude": p["longitude"]} for p in r["paradas"]],
                coords_base=_garantir_coords_base(),
                coords_fn=lambda s: (s["latitude"], s["longitude"]) if s["latitude"] and s["longitude"] else None,
            )
        pendentes.append((r, sublote, horas_rota))

    if so_confirmados:
        # mais restrita primeiro, calculado uma vez antes de alocar; sorted é
        # estável: empate total mantém a ordem da tela
        escassez = {
            r["id"]: contar_motoristas_elegiveis(
                sublote, data_alvo, motoristas, contagem_alocacoes_dia, gmaps_key,
                ajustes_disponibilidade=ajustes_disponibilidade, folga_fiorino_cx=_folga_fiorino_rascunho(r))
            for r, sublote, _ in pendentes
        }
        pendentes.sort(key=lambda item: (escassez[item[0]["id"]], -item[2]))

    alocados: list[dict] = []
    sem_elegivel: list[str] = []
    for r, sublote, horas_rota in pendentes:
        motorista = selecionar_motorista_equitativo(
            sublote, data_alvo, motoristas, contagem_alocacoes_dia, gmaps_key,
            ajustes_disponibilidade=ajustes_disponibilidade,
            folga_fiorino_cx=_folga_fiorino_rascunho(r),
            **historico.parametros_alocacao(horas_rota),
        )
        if not motorista:
            sem_elegivel.append(r["nome"])
            continue
        rascunhos_rota.trocar_motorista(r["id"], motorista.agent_id, motorista.vehicle_id, motorista.nome)
        contagem_alocacoes_dia[motorista.agent_id] = contagem_alocacoes_dia.get(motorista.agent_id, 0) + 1
        alocados.append({
            "rascunho_id": r["id"], "nome": r["nome"], "agent_id": motorista.agent_id,
            "vehicle_id": motorista.vehicle_id, "motorista_nome": motorista.nome,
        })

    resultado = {"alocados": alocados, "sem_elegivel": sem_elegivel,
                 "ja_tinham": ja_tinham, "sem_paradas": sem_paradas}
    if so_confirmados:
        resultado.update({
            "confirmados": len(motoristas),
            "confirmados_sem_rota": sorted(m.nome for m in motoristas
                                           if not contagem_alocacoes_dia.get(m.agent_id)),
            "tarde": tarde,
        })
    return resultado


def avisar_escala_motoristas(data_alvo: date, modo_teste: bool = False) -> dict:
    """Botao "Avisar motoristas" (Hugo, 09/12): manda no WhatsApp particular de cada motorista
    com rota no dia (rascunhos com motorista, fora a Lalamove) um informativo com as rotas dele. Um envio
    por motorista, juntando as rotas. Desde 14/12 avisa tambem quem confirmou presenca na data (linha
    disponivel = 1 em disponibilidade_motoristas) e ficou sem rota; quem nao confirmou nao recebe nada.
    Piloto ou real quem decide e a chave escala_motoristas.envio_real
    da /liberacoes (ver notificar_whatsapp.avisar_motorista_escala): desligada, vai so pro numero de teste.
    Retorna {"motoristas": [{agent_id, nome, rotas, situacao}], "sem_rota": [{agent_id, nome, situacao}],
    "sem_telefone": [nomes], "sem_motorista": N, "lalamove": N, "envio_real": bool}."""
    import notificar_whatsapp as nw
    config = _carregar_config()
    agent_lalamove = _dados_lalamove(config)["agent_id"]
    cfg_motoristas = config.get("motoristas", {})
    catalogo = CatalogoMotoristas.carregar(cfg_motoristas.get("planilha", ""), cfg_motoristas.get("json_fallback", ""))
    cadastro = {m.agent_id: m for m in catalogo.motoristas}

    por_agente: dict[int, dict] = {}
    com_rascunho: set[int] = set()  # motorista em qualquer rascunho do dia, mesmo vazio: nao esta "sem rota"
    sem_motorista = lalamove = 0
    for r in rascunhos_rota.listar_rascunhos_do_dia(data_alvo):
        if r.get("agent_id"):
            com_rascunho.add(r["agent_id"])
        if not r["paradas"]:
            continue
        if agent_lalamove and r.get("agent_id") == agent_lalamove:
            lalamove += 1
            continue
        if not r.get("agent_id"):
            sem_motorista += 1
            continue
        m = cadastro.get(r["agent_id"])
        nome = r.get("motorista_nome") or (m.nome if m else f"Motorista {r['agent_id']}")
        numero = re.search(r"#(\d+)", r["nome"] or "")
        hora = hora_saida_de_start_at(r.get("start_at"))
        por_agente.setdefault(r["agent_id"], {"nome": nome, "telefone": m.telefone if m else None, "rotas": []})
        por_agente[r["agent_id"]]["rotas"].append({
            "rotulo": f"Rota {numero.group(1)}" if numero else "Rota", "zona": r.get("zona"),
            "paradas": len(r["paradas"]), "saida": rotulo_saida(f"{int(hora):02d}:{round((hora % 1) * 60):02d}") if hora is not None else None,
        })

    motoristas, sem_telefone = [], []
    for agent_id, info in sorted(por_agente.items(), key=lambda kv: kv[1]["nome"].lower()):
        if not info["telefone"]:
            sem_telefone.append(info["nome"])
            continue
        texto = nw.texto_escala_motorista(info["nome"].split(" ")[0], data_alvo, info["rotas"])
        situacao = nw.avisar_motorista_escala(data_alvo, agent_id, info["telefone"], texto, config,
                                              modo_teste=modo_teste)
        motoristas.append({"agent_id": agent_id, "nome": info["nome"], "rotas": len(info["rotas"]),
                           "situacao": situacao})

    ajustes = carregar_ajustes_dia(data_alvo)
    sem_rota = []
    for m in sorted(catalogo.motoristas, key=lambda m: m.nome.lower()):
        if (not m.ativo or m.agent_id == agent_lalamove or m.agent_id in com_rascunho
                or not (ajustes.get(m.agent_id) or {}).get("disponivel")):
            continue
        if not m.telefone:
            sem_telefone.append(m.nome)
            continue
        texto = nw.texto_sem_rota_motorista(m.nome.split(" ")[0], data_alvo)
        situacao = nw.avisar_motorista_escala(data_alvo, m.agent_id, m.telefone, texto, config,
                                              modo_teste=modo_teste)
        sem_rota.append({"agent_id": m.agent_id, "nome": m.nome, "situacao": situacao})
    return {"motoristas": motoristas, "sem_rota": sem_rota, "sem_telefone": sem_telefone,
            "sem_motorista": sem_motorista, "lalamove": lalamove,
            "envio_real": nw.chaves_sistema.ligado(config, "escala_motoristas.envio_real")}


def desalocar_motoristas_rascunhos(data_alvo: date) -> dict:
    """
    Botão "Desalocar motoristas" da tela (Hugo, 15\08): oposto do
    "Alocar motoristas" -- limpa o motorista de todo rascunho do lote
    ativo que ainda está em RASCUNHO (não toca ENVIADO, que já saiu
    pra VUUPT com aquele motorista -- use "Cancelar todas as rotas"
    pra essas). Serve pra descartar de uma vez a sugestão automática
    e realocar do zero.

    Retorna {"desalocados": [{rascunho_id, nome}], "sem_motorista": N}.
    """
    rascunhos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    desalocados: list[dict] = []
    sem_motorista = 0
    for r in rascunhos:
        if r["status"] != rascunhos_rota.STATUS_RASCUNHO:
            continue
        if not r.get("agent_id"):
            sem_motorista += 1
            continue
        rascunhos_rota.trocar_motorista(r["id"], None, None, None)
        desalocados.append({"rascunho_id": r["id"], "nome": r["nome"]})

    return {"desalocados": desalocados, "sem_motorista": sem_motorista}


def _folga_fiorino_rascunho(rascunho: dict) -> int:
    """Receptora de rota fraca vai até 110 caixas e continua Fiorino
    (Hugo, 03/10 -- mesma regra do criar_rotas_diarias._folga_fiorino)."""
    return FOLGA_CAIXAS_ROTA_FRACA if rascunho.get("recebeu_rota_fraca") else 0


def _caixas_para_carro(parada: dict) -> int | None:
    """Pro tamanho do carro vale o MAIOR entre etiquetas e gravado (Hugo, 27/12: PS-47218 tinha 3
    etiquetas para 338 volumes e a rota de VUC foi ofertada a Fiorino)."""
    valores = [v for v in (parada.get("volume_caixas"), parada.get("volume_caixas_gravado")) if v is not None]
    return max(valores) if valores else None


def _sublote_para_elegibilidade(paradas: list[dict], mapa_tipos_carga: dict | None = None) -> list[dict]:
    """Formato mínimo que a elegibilidade (alocacao_motoristas) espera,
    usado pelo "Alocar motoristas" e pelo marketplace -- 'address' pra
    classificação de zona/viagem/rodízio (geocodifica via cache, ignora
    latitude/longitude já resolvidas no rascunho), 'dimension_3' pra
    classificar_tipo_veiculo (precisa do volume real de cada parada) e o
    tipo de carga marcado pelo sender_id, pra trava de APENAS_CARGA_SECA
    (23/09)."""
    if mapa_tipos_carga is None:
        mapa_tipos_carga = carregar_tipos_carga_por_sender(rascunhos_rota.DB_PATH)
    sublote = []
    for p in paradas:
        s = {"address": p["endereco"], "dimension_3": _caixas_para_carro(p), "sender_id": p.get("sender_id")}
        marcar_tipo_carga(s, mapa_tipos_carga)
        sublote.append(s)
    return sublote


def publicar_oferta_rascunho(rascunho_id: int) -> dict:
    """
    Botão "Publicar para motoristas" (Hugo, 22/08): publica um rascunho
    SEM motorista pro marketplace de escolha aberta -- calcula quem é
    elegível (mesmo filtro de alocar_motoristas_rascunhos, ver
    alocacao_motoristas.listar_motoristas_elegiveis) e monta o resumo
    que eles vão ver (regras/resumo_oferta.montar_resumo), grava a
    oferta (regras/ofertas_rota.py) e muda o rascunho pra OFERTADA.

    Não envia nada à VUUPT nem escolhe motorista sozinho -- só deixa a
    rota visível pro grupo elegível. O aviso em si (e-mail/WhatsApp) é
    disparado por quem chama este endpoint (ver painel_agentes.py),
    depois de confirmar que a publicação teve sucesso.

    Priorização em ondas (Hugo, 03/09, ver regras/prioridade_ofertas.py):
    os elegíveis são ordenados (rodízio "leitura B", depois quem rodou
    menos em 7d/30d) e cada um ganha um 'visivel_a_partir_de' -- a VPS e
    o app do motorista só mostram a oferta a quem já teve a onda aberta.

    Retorna {"ok": True, "elegiveis": [MotoristaPreferencias...] (já na
    ordem de prioridade), "resumo": {...}, "ondas": {onda: qtd}} ou
    {"ok": False, "erro": "..."}.
    """
    from regras import ofertas_rota
    from regras.resumo_oferta import montar_resumo as montar_resumo_oferta
    from regras.prioridade_ofertas import priorizar, resumo_ondas
    from alocacao_motoristas import listar_motoristas_elegiveis
    from rodizio_sp import sublote_em_area_rodizio
    from roteirizacao_dados import caixas_e_enderecos
    from regras.tipo_veiculo import classificar_tipo_veiculo_com_folga

    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
    if not rascunho:
        return {"ok": False, "erro": "Rascunho não encontrado."}
    if rascunho["status"] != rascunhos_rota.STATUS_RASCUNHO:
        return {"ok": False, "erro": f"Rascunho não está em edição (status={rascunho['status']})."}
    if rascunho.get("agent_id"):
        return {"ok": False, "erro": "Rascunho já tem motorista definido -- desaloque antes de publicar."}
    if not rascunho["paradas"]:
        return {"ok": False, "erro": "Rascunho sem paradas -- nada pra publicar."}

    data_alvo = date.fromisoformat(rascunho["data_alvo"])
    config = _carregar_config()
    gmaps_key = config.get("google_maps", {}).get("api_key", "")
    cfg_motoristas = config.get("motoristas", {})
    catalogo = CatalogoMotoristas.carregar(cfg_motoristas.get("planilha", ""), cfg_motoristas.get("json_fallback", ""))
    ajustes_disponibilidade = carregar_ajustes_dia(data_alvo)

    outras_rotas = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    contagem_alocacoes_dia: dict[int, int] = {}
    for r in outras_rotas:
        if r.get("agent_id"):
            contagem_alocacoes_dia[r["agent_id"]] = contagem_alocacoes_dia.get(r["agent_id"], 0) + 1

    sublote = _sublote_para_elegibilidade(rascunho["paradas"])
    elegiveis = listar_motoristas_elegiveis(
        sublote, data_alvo, catalogo.motoristas, contagem_alocacoes_dia, gmaps_key,
        ajustes_disponibilidade=ajustes_disponibilidade,
        folga_fiorino_cx=_folga_fiorino_rascunho(rascunho),
    )
    if not elegiveis:
        return {"ok": False, "erro": "Nenhum motorista elegível pra essa rota -- ninguém veria a oferta."}

    resumo = montar_resumo_oferta(rascunho["paradas"], gmaps_key)
    caixas_carro = sum(_caixas_para_carro(p) or 0 for p in rascunho["paradas"])
    if classificar_tipo_veiculo_com_folga(*caixas_e_enderecos(sublote),
                                          folga_fiorino_cx=_folga_fiorino_rascunho(rascunho)):
        resumo["total_caixas"] = caixas_carro      # rota de carro grande nao pode sair como "3 caixas"

    # Mesmo critério de área de _elegibilidade_sublote (só dia útil tem
    # rodízio); geocodificação vem do cache, já aquecida pela chamada de
    # listar_motoristas_elegiveis logo acima.
    rota_em_area_rodizio = feriados.eh_dia_util(data_alvo) and sublote_em_area_rodizio(sublote, gmaps_key)
    priorizados = priorizar(elegiveis, data_alvo, rota_em_area_rodizio, contagem_alocacoes_dia, config)

    ofertas_rota.criar_ou_atualizar_oferta(
        rascunho_id, data_alvo, resumo,
        ofertas_rota.incluir_usuario_teste([p.para_json() for p in priorizados], priorizados[0].visivel_a_partir_de),
    )
    rascunhos_rota.publicar_oferta(rascunho_id)

    ondas = resumo_ondas(priorizados)
    logger.info(
        f"Oferta do rascunho {rascunho_id} publicada pra {len(priorizados)} elegível(is) em ondas {ondas}"
        f"{' [rota fora do Centro Expandido: placa restrita hoje vem primeiro]' if not rota_em_area_rodizio else ''}."
    )
    return {"ok": True, "elegiveis": [p.motorista for p in priorizados], "resumo": resumo, "ondas": ondas}


def publicar_ofertas_em_lote(data_alvo: date) -> dict:
    """Botão "Publicar pendentes" (Hugo, 22/08): chama
    publicar_oferta_rascunho pra todo rascunho RASCUNHO sem motorista do
    lote ativo da data. Retorna {"publicados": [{rascunho_id, nome,
    elegiveis}], "sem_elegivel": [nomes], "ja_tinham": N, "sem_paradas": N}."""
    rascunhos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    publicados: list[dict] = []
    sem_elegivel: list[str] = []
    ja_tinham = sem_paradas = 0
    for r in rascunhos:
        if r["status"] != rascunhos_rota.STATUS_RASCUNHO:
            continue
        if r.get("agent_id"):
            ja_tinham += 1
            continue
        if not r["paradas"]:
            sem_paradas += 1
            continue
        resultado = publicar_oferta_rascunho(r["id"])
        if not resultado["ok"]:
            sem_elegivel.append(r["nome"])
            continue
        publicados.append({
            "rascunho_id": r["id"], "nome": r["nome"],
            "elegiveis": resultado["elegiveis"], "resumo": resultado["resumo"],
        })

    return {"publicados": publicados, "sem_elegivel": sem_elegivel,
            "ja_tinham": ja_tinham, "sem_paradas": sem_paradas}


def despublicar_oferta_rascunho(rascunho_id: int) -> dict:
    """Botão "Despublicar" (Hugo, 22/08): desiste da publicação antes de
    qualquer motorista escolher. Se um motorista ganhou a corrida
    (escolheu entre o clique e a chegada aqui), a escolha prevalece --
    ver regras/ofertas_rota.cancelar_oferta."""
    from regras import ofertas_rota

    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
    if not rascunho:
        return {"ok": False, "erro": "Rascunho não encontrado."}
    if rascunho["status"] != rascunhos_rota.STATUS_OFERTADA:
        return {"ok": False, "erro": f"Rascunho não está publicado (status={rascunho['status']})."}

    cancelou = ofertas_rota.cancelar_oferta(rascunho_id)
    if not cancelou:
        return {"ok": False, "erro": "Um motorista já escolheu essa rota -- aguarde a sincronização aplicar a escolha."}

    rascunhos_rota.despublicar_oferta(rascunho_id)
    return {"ok": True}


def despublicar_ofertas_em_lote(data_alvo: date) -> dict:
    """Botão "Cancelar publicações" (Hugo, 23/08): despublica de uma vez
    todo rascunho OFERTADA do lote ativo da data -- espelho de
    publicar_ofertas_em_lote. Não mexe em quem já foi ESCOLHIDA (mesma
    trava de sempre, ver despublicar_oferta_rascunho/
    regras.ofertas_rota.cancelar_oferta): só despublica quem ainda
    está ABERTA -- se um motorista ganhou a corrida antes desse clique
    chegar, a escolha dele prevalece."""
    rascunhos = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
    despublicados: list[dict] = []
    ja_escolhida: list[str] = []
    for r in rascunhos:
        if r["status"] != rascunhos_rota.STATUS_OFERTADA:
            continue
        resultado = despublicar_oferta_rascunho(r["id"])
        if resultado["ok"]:
            despublicados.append({"rascunho_id": r["id"], "nome": r["nome"]})
        else:
            ja_escolhida.append(r["nome"])

    return {"despublicados": despublicados, "ja_escolhida": ja_escolhida}


def salvar_disponibilidade_dia(data_alvo: date, ajustes_brutos: dict) -> dict:
    """
    Tela "Disponibilidade de motoristas" (Hugo, 16/08): grava os
    checkboxes que a pessoa marcou/desmarcou naquele dia (desde 14/12 a
    tela manda só o que mudou, pra escala semanal não virar "confirmou")
    -- `ajustes_brutos` = {agent_id (str ou int): {"disponivel": bool,
    "motivo": str|None}}, exatamente como a tela envia. Essa tabela é a
    fonte que "Alocar motoristas" (e os jobs agendados) sempre
    respeitam (regras/disponibilidade_motoristas.py).
    """
    ajustes = {
        int(agent_id): (bool(v.get("disponivel")), (v.get("motivo") or None))
        for agent_id, v in ajustes_brutos.items()
    }
    definir_disponibilidade_dia(data_alvo, ajustes)
    return {"quantidade": len(ajustes)}


def marcar_disponibilidade_periodo(agent_id: int, data_inicio: date, data_fim: date,
                                   disponivel: bool, motivo: str | None) -> dict:
    """Mini-formulário "Marcar período" da tela de disponibilidade --
    ex. lançar férias/atestado de um motorista de uma vez em vários
    dias (Hugo, 16/08)."""
    quantidade = definir_disponibilidade_periodo(agent_id, data_inicio, data_fim, disponivel, motivo)
    return {"quantidade": quantidade}


def limpar_disponibilidade_dia(agent_id: int, data_alvo: date) -> dict:
    """Botão "Redefinir" de uma linha da tela de disponibilidade --
    remove o ajuste daquele motorista naquele dia, volta a valer o
    padrão semanal (DIAS_DISPONIVEIS)."""
    removido = limpar_ajuste(agent_id, data_alvo)
    return {"removido": removido}


def verificar_duplicados(data_alvo: date) -> list[dict]:
    """Botao "Verificar duplicados" do pool: so le. A exclusao e o cancelar_pedido."""
    pool = buscar_pool_e_agendados(data_alvo)["pool"]
    conn = nucleo_banco.conectar()
    try:
        return duplicados_pool.verificar(conn, pool)
    finally:
        conn.close()


def cancelar_pedido(service_id: int, rascunho_id: int | None = None, usuario: str = "") -> dict:
    """
    Cancela DE VERDADE um pedido na VUUPT (PUT /services/{id}/cancel --
    VuuptClient.cancelar_servico_oficial) direto da tela de planejamento --
    botão "Cancelar pedido" (Hugo, 15/08). Até 05/10 era DELETE: o serviço
    sumia e o pipeline, sem achar nada com aquele código, recriava o
    pedido ainda aberto na Stokki (PS-38284, PS-39959). Com status
    'canceled' ele cai em pulado_cancelado_vuupt. Cobre os 3 lugares onde um
    pedido pode estar quando o usuário clica:

      - No pool (not_assigned, fora de rascunho): cancela direto.
      - Numa rota ainda não enviada (rascunho RASCUNHO/ERRO_ENVIO):
        cancela e tira a parada do rascunho local (remover_parada).
      - Numa rota já enviada (rascunho ENVIADO, rota de verdade na
        VUUPT): rascunhos_rota.preparar_cancelamento_de_parada tira o
        serviço da rota de verdade primeiro (ou cancela a rota inteira,
        se for a última parada e nada começou) -- só se o PEDIDO ainda
        não começou (checado ao vivo; desde 10/11 vale com a rota já
        rodando); só então o serviço é cancelado de fato. Não vira
        Retornando -- exceto se o pedido já saiu de rota INICIADA e o
        cancelamento falhar: aí ele segue vivo no carro e vira Retornando
        (retornando_se_cancelamento_falhou), com o aviso junto do erro.

    NÃO mexe em nada na Stokki -- só cancela na VUUPT (roteirização).
    Cancelar o pedido na Stokki de verdade continua manual, fora dessa
    tela (não existe endpoint mapeado pra isso).

    Retorna {"ok": True} ou {"ok": False, "erro": "..."}.
    """
    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")

    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id) if rascunho_id else None
    if rascunho_id and not rascunho:
        return {"ok": False, "erro": f"Rascunho {rascunho_id} não encontrado."}

    if eh_sem_servico(service_id):
        # pedido sem servico na Vuupt (fonte stokki): cancela LOCAL no nucleo e tira dos rascunhos
        from roteirizacao.cancelar_servico import cancelar_sem_servico_local
        from nucleo import banco as nucleo_banco
        r = cancelar_sem_servico_local(service_id, f"cancelado pelo Planejamento ({usuario or 'painel'})",
                                       nucleo_banco.ORIGEM_PAINEL)
        if not r["ok"]:
            return {"ok": False, "erro": r["erro"]}
        if rascunho and rascunho["status"] != rascunhos_rota.STATUS_ENVIADO:
            rascunhos_rota.remover_parada(rascunho_id, service_id)
        return {"ok": True}

    preparo = {}
    if rascunho and rascunho["status"] == rascunhos_rota.STATUS_ENVIADO:
        preparo = rascunhos_rota.preparar_cancelamento_de_parada(rascunho_id, service_id, token)
        if not preparo["ok"]:
            return preparo

    vuupt = VuuptClient(token)
    try:
        vuupt.cancelar_servico_oficial(service_id)
    except VuuptAPIError as e:
        # pedido ja saiu de rota iniciada mas nao cancelou: esta no carro -> Retornando
        aviso = rascunhos_rota.retornando_se_cancelamento_falhou(preparo, service_id, str(e), usuario)
        if aviso:
            return {"ok": False, "erro": f"{e} — {aviso}", "aviso": aviso}
        return {"ok": False, "erro": str(e)}
    _ressincronizar(vuupt, [service_id])

    if rascunho and rascunho["status"] != rascunhos_rota.STATUS_ENVIADO:
        rascunhos_rota.remover_parada(rascunho_id, service_id)

    return {"ok": True}


def _registrar_agendamento_equipe(service_ids: list[int], scheduled_start: str,
                                  codigos: dict[int, str] | None = None) -> None:
    """Data agendada pela equipe não é data do cliente (Hugo, 03/10 -- dias
    fixos v2): grava a origem EQUIPE em agendamentos_origem, pra regra de
    data fora do dia fixo (roteirizacao/fora_dia_fixo.py) não transformar o
    pedido em dedicado. Nunca levanta: o reagendamento na Vuupt já foi feito.
    `codigos` {id sintetico: codigo}: pedido sem servico registra pelo codigo
    (a materializacao copia pro id real)."""
    if not service_ids:
        return
    codigos = codigos or {}
    try:
        import registro_dia_fixo
        data = date.fromisoformat(str(scheduled_start)[:10])
        registro_dia_fixo.registrar_origens(
            [{"servico": {"id": sid, **({"code": f"#{codigos[sid]}"} if sid in codigos else {})}, "data": data}
             for sid in service_ids],
            registro_dia_fixo.ORIGEM_EQUIPE, registro_dia_fixo.DB_PATH)
    except Exception as e:
        logger.warning(f"Não registrou a origem EQUIPE do reagendamento {service_ids}: {e}")


def _linha_sem_servico(service_id: int) -> dict | None:
    """Linha do nucleo do pedido sem servico na Vuupt (id sintetico negativo) ou None."""
    from nucleo import banco as nucleo_banco, pedidos as nucleo_pedidos
    conn = nucleo_banco.conectar()
    try:
        codigo = nucleo_pedidos.codigo_por_id_sintetico(conn, service_id)
        return nucleo_pedidos.buscar_pedido(codigo, conn=conn) if codigo else None
    finally:
        conn.close()


def _reagendar_sem_servico(service_id: int, data: str, scheduled_start: str, scheduled_end: str,
                           manter_horarios: bool) -> str:
    """Pedido sem servico na Vuupt (fonte stokki): a data vai pras colunas do nucleo (valem na
    materializacao, o pipeline nao regrava). "Manter os horarios" usa a janela gravada no nucleo.
    Nunca chama a Vuupt. Devolve o codigo; ValueError com o motivo."""
    from nucleo import pedidos as nucleo_pedidos
    from nucleo.normalizacao import para_local
    if manter_horarios:
        linha = _linha_sem_servico(service_id) or {}
        ini, fim = linha.get("agendamento_inicio") or "", linha.get("agendamento_fim") or ""
        padrao = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
        if padrao.match(ini) and padrao.match(fim):
            scheduled_start, scheduled_end, erro = _converter_janela_reagendamento(data, ini[11:16], fim[11:16])
            if erro:
                raise ValueError(erro)
    return nucleo_pedidos.editar_sem_servico(service_id, {"agendamento_inicio": para_local(scheduled_start),
                                                          "agendamento_fim": para_local(scheduled_end)})


def _janela_anterior(vuupt: VuuptClient, service_id: int) -> tuple[str, str] | None:
    """Horários ("HH:MM", "HH:MM", hora local) do agendamento atual do
    serviço na Vuupt, pra "manter os horários" ao trocar só a data. None se
    o serviço não carrega ou não tem início e fim agendados (o chamador cai
    na janela digitada no modal)."""
    from nucleo.normalizacao import vuupt_para_local
    try:
        servico = vuupt.buscar_servico_por_id(int(service_id))
    except Exception as e:
        logger.warning(f"Manter horários: serviço {service_id} não carregou ({e}); usa a janela do modal.")
        return None
    if not servico:
        return None
    ini = vuupt_para_local(servico.get("scheduled_start"))
    fim = vuupt_para_local(servico.get("scheduled_end"))
    # vuupt_para_local devolve "YYYY-MM-DD HH:MM:SS" (ou o texto cru se não for data)
    padrao = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
    if not ini or not fim or not padrao.match(ini) or not padrao.match(fim):
        return None
    return ini[11:16], fim[11:16]


def reagendar_pedido(service_id: int, data: str, hora_inicio: str, hora_fim: str,
                     manter_horarios: bool = False) -> dict:
    """
    Agenda/reagenda um pedido na VUUPT (PUT /services/{id}, campos
    scheduled_start/scheduled_end) -- opção "Agendar / reagendar" do
    menu de contexto da tela de planejamento (Hugo, 16/08).

    `data` no formato "YYYY-MM-DD" (input type=date), `hora_inicio`/
    `hora_fim` no formato "HH:MM" (input type=time) -- convertidos pro
    ISO8601 com offset de Brasília pelo mesmo conversor do reagendamento
    automático por e-mail (vuupt_client._converter_data_para_iso), pra
    não repetir o bug de fuso (sem offset explícito a API entende UTC e
    adianta o horário em 3h).

    NÃO mexe em nada na Stokki, só no agendamento da VUUPT -- e não
    reaplica as regras de dia fixo por região (essas são só pro
    reagendamento automático via e-mail); aqui é uma escolha manual do
    usuário, vai pra VUUPT como digitada. 03/10: a data fica registrada
    como EQUIPE (não vira dedicado por data fora do dia fixo).

    Retorna {"ok": True} ou {"ok": False, "erro": "..."}.
    """
    scheduled_start, scheduled_end, erro = _converter_janela_reagendamento(data, hora_inicio, hora_fim)
    if erro:
        return {"ok": False, "erro": erro}

    if eh_sem_servico(service_id):
        try:
            codigo = _reagendar_sem_servico(service_id, data, scheduled_start, scheduled_end, manter_horarios)
        except ValueError as e:
            return {"ok": False, "erro": str(e)}
        _registrar_agendamento_equipe([service_id], scheduled_start, {service_id: codigo})
        return {"ok": True}

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)
    if manter_horarios:
        janela = _janela_anterior(vuupt, service_id)
        if janela:
            scheduled_start, scheduled_end, erro = _converter_janela_reagendamento(data, *janela)
            if erro:
                return {"ok": False, "erro": erro}
    try:
        vuupt.atualizar_servico(service_id, {
            "scheduled_start": scheduled_start,
            "scheduled_end": scheduled_end,
        })
    except VuuptAPIError as e:
        return {"ok": False, "erro": str(e)}
    _ressincronizar(vuupt, [service_id])
    _registrar_agendamento_equipe([service_id], scheduled_start)

    return {"ok": True}


def _converter_janela_reagendamento(data: str, hora_inicio: str, hora_fim: str) -> tuple[str | None, str | None, str | None]:
    """Converte data + janela de horário (formato dos inputs date/time
    do modal) pro par scheduled_start/scheduled_end ISO8601 que a VUUPT
    espera -- compartilhado por reagendar_pedido e reagendar_pedidos
    (lote). Retorna (scheduled_start, scheduled_end, None) ou
    (None, None, mensagem_de_erro)."""
    # _converter_data_para_iso só aceita "%Y-%m-%d %H:%M:%S" (com
    # segundos) pro formato com espaço -- o <input type="time"> manda
    # "HH:MM" sem segundos, por isso completa aqui antes de converter.
    scheduled_start = _converter_data_para_iso(f"{data} {hora_inicio}:00")
    scheduled_end = _converter_data_para_iso(f"{data} {hora_fim}:00")
    if not scheduled_start or not scheduled_end:
        return None, None, f"Data/horário inválidos: {data} {hora_inicio}-{hora_fim}"
    return scheduled_start, scheduled_end, None


def reagendar_pedidos(itens: list[dict], data: str, hora_inicio: str, hora_fim: str,
                      manter_horarios: bool = False) -> dict:
    """
    Versão em lote de reagendar_pedido -- aplica a MESMA janela de
    data/horário a todos os pedidos de `itens` (cada item:
    {"service_id": int}) -- botão "Agendar" da barra de seleção
    múltipla da tela de planejamento (Hugo, 20/08), tanto pra seleção
    do pool quanto pra seleção dentro de rotas.

    `manter_horarios` (Hugo, 24/11): troca só a data e mantém, pra cada
    pedido, a janela do agendamento anterior na Vuupt. Quem não tem
    agendamento anterior usa a janela digitada (hora_inicio/hora_fim).

    Falha num pedido NÃO aborta os demais -- cada um é tentado
    independentemente. Retorna {"ok": True, "falhas": [{"service_id":
    n, "erro": "..."}]}, com "falhas" vazia quando tudo deu certo. Só
    devolve {"ok": False} pra erro geral (data/hora inválida ou nenhum
    pedido selecionado), sem tentar nenhum.
    """
    scheduled_start, scheduled_end, erro = _converter_janela_reagendamento(data, hora_inicio, hora_fim)
    if erro:
        return {"ok": False, "erro": erro}
    if not itens:
        return {"ok": False, "erro": "Nenhum pedido selecionado."}

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)

    falhas = []
    ok_ids = []
    codigos_sem_servico = {}   # {id sintetico: codigo}: gravados so no nucleo
    for item in itens:
        service_id = int(item["service_id"])
        inicio_item, fim_item = scheduled_start, scheduled_end
        try:
            if eh_sem_servico(service_id):
                codigos_sem_servico[service_id] = _reagendar_sem_servico(
                    service_id, data, scheduled_start, scheduled_end, manter_horarios)
                logger.info(f"Agendamento em lote: pedido sem serviço {service_id} atualizado no núcleo.")
                continue
            if manter_horarios:
                janela = _janela_anterior(vuupt, service_id)
                if janela:
                    inicio_item, fim_item, erro = _converter_janela_reagendamento(data, *janela)
                    if erro:
                        raise ValueError(erro)
            vuupt.atualizar_servico(service_id, {
                "scheduled_start": inicio_item,
                "scheduled_end": fim_item,
            })
            logger.info(f"Agendamento em lote: serviço {service_id} atualizado.")
            ok_ids.append(service_id)
        except Exception as e:
            # Exception ampla (não só VuuptAPIError) de propósito: uma
            # falha de rede/timeout num item NÃO pode travar o loop e
            # deixar os itens seguintes sem sequer serem tentados --
            # achado 20/08 (Hugo reportou que o lote "não altera todos"),
            # o catch estreito deixava passar qualquer erro que não
            # fosse o VuuptAPIError da própria lib.
            logger.warning(f"Agendamento em lote: falha no serviço {service_id}: {e}")
            falhas.append({"service_id": service_id, "erro": str(e)})

    if ok_ids:
        _ressincronizar(vuupt, ok_ids)
    if ok_ids or codigos_sem_servico:
        _registrar_agendamento_equipe(ok_ids + list(codigos_sem_servico), scheduled_start, codigos_sem_servico)
    return {"ok": True, "falhas": falhas}


def checar_reagendamento_dia_fixo(service_ids: list[int], data: str, com_agendados: bool = False) -> dict:
    """
    Reagendamento pela equipe fora do dia de visita (Hugo, 03/10 -- spec
    dias fixos v2, 5.4): antes de salvar, a tela pergunta se o pedido vira
    dedicado. Devolve {"ok": True, "fora_do_dia": [{service_id, codigo,
    regiao, dias, valor}]} só com os pedidos de região de dia fixo em que
    `data` (AAAA-MM-DD) não é dia de visita. `valor` vem da calculadora de
    frete dedicado (roteirizacao/fora_dia_fixo.calcular_valor, km em linha
    reta) ou é None quando não dá pra calcular -- o modal de dedicado abre
    vazio pra digitar. Pedido que não carrega da Vuupt fica de fora (nunca
    trava o reagendamento). Só lê: nada é gravado aqui.

    com_agendados=True (mudar data do rascunho, Hugo 22/12): o resultado ganha
    "agendados": [{service_id, codigo, data}] com os pedidos cujo agendamento
    (scheduled_start) é de outro dia que não `data`.
    """
    try:
        alvo = date.fromisoformat(str(data))
    except ValueError:
        return {"ok": False, "erro": f"Data inválida: {data}"}
    if not service_ids:
        return {"ok": True, "fora_do_dia": [], **({"agendados": []} if com_agendados else {})}
    import fora_dia_fixo
    import pedidos_dedicados
    config = _carregar_config()
    vuupt = VuuptClient(config.get("vuupt_api", {}).get("token", ""))
    tipos = fora_dia_fixo.carregar_tipos_carga(rascunhos_rota.DB_PATH)
    fora = []
    agendados = []
    for sid in service_ids:
        try:
            if eh_sem_servico(sid):
                # pedido sem servico na Vuupt: o mesmo formato, lido do nucleo
                from nucleo.pool import pedido_para_servico
                linha = _linha_sem_servico(sid)
                servico = pedido_para_servico(linha) if linha else None
            else:
                servico = vuupt.buscar_servico_por_id(int(sid))
        except Exception as e:
            logger.warning(f"Checagem de dia fixo: serviço {sid} não carregou ({e}); segue sem a pergunta.")
            continue
        if not servico:
            continue
        if com_agendados:
            agendada = fora_dia_fixo.data_agendada(servico)
            if agendada and agendada != alvo:
                codigos = pedidos_dedicados.codigos_do_servico(servico)
                agendados.append({"service_id": int(sid), "codigo": codigos[0] if codigos else "",
                                  "data": agendada.isoformat()})
        regra = regra_dia_fixo_do_servico(servico)
        if not regra or data_valida_na_regiao(regra, alvo):
            continue
        try:
            valor = fora_dia_fixo.calcular_valor(servico, config, tipos)
        except Exception as e:
            logger.warning(f"Checagem de dia fixo: calculadora falhou no serviço {sid} ({e}).")
            valor = None
        codigos = pedidos_dedicados.codigos_do_servico(servico)
        fora.append({"service_id": int(sid), "codigo": codigos[0] if codigos else "",
                     "regiao": regra.get("regiao") or regra["nome"], "dias": descricao_dias(regra),
                     "valor": valor})
    resultado = {"ok": True, "fora_do_dia": fora}
    if com_agendados:
        resultado["agendados"] = agendados
    return resultado


def _gravar_endereco_pedido(vuupt: VuuptClient, service_id: int, endereco: str,
                             dados_endereco: dict, rascunho_id: int | None) -> None:
    """
    Grava o endereço de UM pedido -- miolo compartilhado por
    editar_endereco_pedido (1 pedido) e editar_endereco_pedidos (lote).

    Grava com PUT /services/{id}, com address/latitude/longitude NO
    NÍVEL RAIZ do payload -- achado 20/08 (Hugo reportou que a edição
    "não impactava" a VUUPT): o SERVIÇO tem seus PRÓPRIOS campos
    address/latitude/longitude, um snapshot independente do endereço do
    'customer' (contato) vinculado -- mesmo padrão documentado pro
    phone_number em montar_payload_servico ("o serviço tem seu PRÓPRIO
    phone_number... independente do phone_number do contato... mesmo
    padrão da latitude/longitude, que também existe nos dois níveis").
    É esse campo do PRÓPRIO serviço que a VUUPT usa pro ponto de
    entrega/roteirização (confirmado: é dele que _servico_para_pool lê
    o "endereco" mostrado nos cards da tela) -- só atualizar o
    'customer' (como uma versão anterior desta função passou a fazer,
    corrigindo a confiabilidade do CADASTRO do contato) não move esse
    ponto. Nível raiz = mesmo mecanismo comprovado por reagendar_pedido
    com scheduled_start/scheduled_end, diferente do objeto 'customer'
    aninhado (esse sim documentado como não confiável em
    vuupt_client.resolver_customer_id).

    Depois, tenta sincronizar o mesmo endereço no 'customer' vinculado
    também (PUT /customers/{customer_id}, caminho confiável pra contato
    já existente -- ver resolver_customer_id) pra manter o cadastro
    coerente pra criações futuras. Isso é best-effort: falha aqui não
    propaga nem impede o restante, já que o efeito visível principal (o
    ponto da entrega) já foi gravado no passo acima.

    Se o pedido já está numa rota em rascunho (rascunho_id informado),
    também atualiza a cópia local em rascunhos_parada -- ela é lida ao
    vivo pela tela pra rotas já montadas, então sem isso o card
    continuaria mostrando o endereço antigo.

    Propaga VuuptAPIError da gravação principal (no serviço) pro
    chamador decidir como reportar -- é a única falha "fatal" aqui.

    Pedido sem serviço na Vuupt (id negativo): _gravar_endereco_sem_servico.
    """
    if eh_sem_servico(service_id):
        _gravar_endereco_sem_servico(service_id, endereco, dados_endereco, rascunho_id)
        return

    vuupt.atualizar_servico(service_id, dados_endereco)

    servico = vuupt.buscar_servico_por_id(service_id)
    customer_id = (servico or {}).get("customer_id")
    if customer_id:
        try:
            vuupt.atualizar_customer(customer_id, dados_endereco)
        except Exception as e:
            # Exception ampla de propósito (ver editar_endereco_pedidos):
            # isso é best-effort por design -- não pode propagar por
            # NENHUM tipo de erro, só VuuptAPIError, ou uma falha de
            # rede aqui derrubaria o pedido inteiro (e, em lote, todos
            # os itens seguintes) por causa só do passo secundário.
            logger.warning(
                f"Endereço do serviço {service_id} atualizado, mas falha ao "
                f"sincronizar o contato {customer_id}: {e}"
            )

    if rascunho_id is not None:
        rascunhos_rota.atualizar_endereco_parada(
            rascunho_id, service_id, endereco,
            dados_endereco.get("latitude"), dados_endereco.get("longitude"),
        )

    _ressincronizar(vuupt, [service_id])


def _gravar_endereco_sem_servico(service_id: int, endereco: str, dados_endereco: dict,
                                 rascunho_id: int | None) -> None:
    """Pedido sem serviço na Vuupt (fonte stokki): endereço e coordenadas vão pras colunas do
    núcleo (valem na materialização, o pipeline não regrava) e pra cópia do rascunho. Nunca
    chama a Vuupt. Sem coordenada recusa: não há Vuupt pra geocodificar e o ponto antigo iria
    junto com o endereço novo. ValueError com o motivo."""
    from nucleo import pedidos as nucleo_pedidos
    lat, lng = dados_endereco.get("latitude"), dados_endereco.get("longitude")
    if lat is None or lng is None:
        raise ValueError(f"Não consegui localizar o endereço {endereco!r} no mapa: confira o texto "
                         f"(pedido sem serviço na Vuupt, nada foi alterado).")
    nucleo_pedidos.editar_sem_servico(service_id, {"endereco": endereco, "latitude": lat, "longitude": lng})
    if rascunho_id is not None:
        rascunhos_rota.atualizar_endereco_parada(rascunho_id, service_id, endereco, lat, lng)


def editar_endereco_pedido(service_id: int, endereco: str, rascunho_id: int | None = None) -> dict:
    """
    Edita o endereço de um pedido direto na VUUPT -- opção "Editar
    endereço" do menu de contexto da tela de planejamento (Hugo,
    18/08), mesmo padrão do "Agendar / reagendar" (reagendar_pedido).

    Regeocodifica o novo endereço (mesma geocodificacao.geocodificar
    usada na importação) e delega a gravação em si (serviço + contato +
    cópia local do rascunho) pro helper compartilhado
    _gravar_endereco_pedido -- ver docstring dele pros detalhes de POR
    QUE é assim (nível raiz do serviço, não o 'customer' aninhado). Se a
    geocodificação falhar (endereço não resolvido, sem API key etc.),
    envia só o texto do endereço; o VUUPT geocodifica por conta própria
    nesse caso.

    NÃO mexe em nada na Stokki, só no cadastro do pedido na VUUPT.

    Retorna {"ok": True} ou {"ok": False, "erro": "..."}.
    """
    endereco = (endereco or "").strip()
    if not endereco:
        return {"ok": False, "erro": "Endereço não pode ficar em branco."}

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = None if eh_sem_servico(service_id) else VuuptClient(token)   # sem servico: so o nucleo

    from geocodificacao import geocodificar
    gmaps_key = config.get("google_maps", {}).get("api_key", "")
    coords = geocodificar(endereco, gmaps_key)

    dados_endereco = {"address": endereco}
    if coords:
        dados_endereco["latitude"], dados_endereco["longitude"] = coords

    try:
        _gravar_endereco_pedido(vuupt, service_id, endereco, dados_endereco, rascunho_id)
    except Exception as e:
        # Exception ampla (não só VuuptAPIError): uma falha de
        # rede/timeout na chamada à VUUPT não pode virar um 500 cru pro
        # navegador -- vira um erro reportável igual qualquer outro.
        return {"ok": False, "erro": str(e)}

    return {"ok": True}


def _documento_do_pedido(service_id: int) -> tuple[str, str | None]:
    """(documento do destinatário, erro). Busca o serviço vivo na VUUPT só
    pra descobrir customer.code -- não grava nada lá. Id negativo (pedido sem
    serviço na Vuupt, pool direto da Stokki): o documento vem do núcleo, sem
    Vuupt, e só pra pedido sem serviço legítimo (pedidos.eh_sem_servico_legitimo)."""
    if eh_sem_servico(service_id):
        from nucleo import banco as nucleo_banco, pedidos as nucleo_pedidos
        conn = nucleo_banco.conectar()
        try:
            codigo = nucleo_pedidos.codigo_por_id_sintetico(conn, service_id)
            linha = nucleo_pedidos.buscar_pedido(codigo, conn=conn) if codigo else None
            if linha is None:
                return "", f"Pedido {service_id} não encontrado no núcleo: recarregue a tela."
            if not nucleo_pedidos.eh_sem_servico_legitimo(conn, codigo):
                return "", f"Pedido {codigo} {nucleo_pedidos.MOTIVO_SEM_SERVICO_ILEGITIMO}."
        finally:
            conn.close()
        documento = linha.get("destinatario_codigo") or ""
        if not documento:
            return "", "Pedido sem CNPJ/CPF de destinatário cadastrado -- não dá pra saber de qual cliente é."
        return documento, None
    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)
    try:
        servico = vuupt.buscar_servico_por_id(service_id)
        customer_id = (servico or {}).get("customer_id")
        customer = vuupt.buscar_customer_por_id(customer_id) if customer_id else None
    except Exception as e:
        return "", str(e)
    # buscar_customer_por_id devolve o JSON cru da API, com o contato
    # aninhado sob a chave "customer" (diferente de buscar_servico_por_id,
    # que já desembrulha "service") -- achado 22/08 testando com dado real.
    customer = (customer or {}).get("customer", customer)
    documento = (customer or {}).get("code", "")
    if not documento:
        return "", "Pedido sem CNPJ/CPF de destinatário cadastrado -- não dá pra saber de qual cliente é."
    return documento, None


def dias_atendimento_pedido(service_id: int) -> dict:
    """Dias da semana em que o cliente do pedido recebe (0=segunda ...
    6=domingo) -- pré-preenche o modal "Nível / horário de atendimento"."""
    documento, erro = _documento_do_pedido(service_id)
    if erro:
        return {"ok": False, "erro": erro}
    return {"ok": True, "dias": dias_efetivos(documento, carregar_ajustes_manuais())}


def editar_nivel_horario_pedido(service_id: int, nivel: int, horario_inicio: str,
                                 horario_fim: str, rascunho_id: int | None = None,
                                 dias_semana: list[int] | None = None, usuario: str | None = None) -> dict:
    """
    Corrige o nível de dificuldade e/ou horário de atendimento (padrão de
    recebimento) do DESTINATÁRIO de um pedido -- opção "Nível / horário
    de atendimento" do menu de contexto da tela de planejamento (Hugo,
    22/08).

    Diferente de "Agendar / reagendar" (agendamento pontual de UM
    pedido, grava scheduled_start/end na VUUPT): isto aqui é uma
    característica do CLIENTE, guardada por documento (CNPJ/CPF) numa
    tabela local (regras.complexidade_entrega.definir_ajuste_manual) --
    vale pra TODOS os pedidos pendentes/futuros daquele destinatário, não
    só o pedido em que se clicou. NÃO grava nada na VUUPT: o campo
    equivalente lá (customer.operating_hour_start/end) é reescrito pelo
    pipeline de importação a partir de uma extração por LLM das mensagens
    de CADA pedido (regras/endereco.py::resolver_endereco_entrega), então
    seria sobrescrito silenciosamente numa importação futura.

    Busca o serviço vivo na VUUPT só pra descobrir o documento do
    destinatário (customer.code) -- não grava nada lá.

    Se `rascunho_id` for informado, também atualiza a cópia local da
    parada (rascunhos_rota.atualizar_nivel_horario_parada) pra quem já
    está numa rota não ficar mostrando o valor antigo até recarregar.

    Retorna {"ok": True} ou {"ok": False, "erro": "..."}.
    """
    if nivel not in NIVEIS_VALIDOS:
        return {"ok": False, "erro": f"Nível inválido: {nivel!r} (válidos: {sorted(NIVEIS_VALIDOS)})."}
    if not re.match(r"^\d{2}:\d{2}$", horario_inicio or "") or not re.match(r"^\d{2}:\d{2}$", horario_fim or ""):
        return {"ok": False, "erro": "Horário inválido (use HH:MM)."}

    documento, erro = _documento_do_pedido(service_id)
    if erro:
        return {"ok": False, "erro": erro}

    try:
        definir_ajuste_manual(documento, nivel, horario_inicio, horario_fim, dias_semana)
    except ValueError as e:
        return {"ok": False, "erro": str(e)}

    if rascunho_id is not None:
        rascunhos_rota.atualizar_nivel_horario_parada(rascunho_id, service_id, nivel, horario_inicio, horario_fim)

    realocacao = None
    if dias_semana is not None and len(set(dias_semana)) < 7:
        try:
            realocacao = realocar_pedidos_do_cliente(documento, usuario)
        except Exception as e:  # noqa: BLE001 -- os dias já foram gravados; a rodada realoca depois
            logger.exception(f"Realocação dos pedidos do cliente {documento} falhou")
            realocacao = {"erro": f"Dias salvos, mas a realocação falhou ({e}). A próxima rodada tenta de novo."}
    return {"ok": True, "realocacao": realocacao}


def _service_ids_pendentes_do_cliente(documento: str) -> list[int]:
    """Pedidos de entrega em aberto ou em rota do cliente, pelo espelho do núcleo
    (destinatario_codigo vem formatado: compara só os dígitos)."""
    from nucleo import banco as banco_nucleo
    digitos = re.sub(r"\D", "", documento or "")
    if not digitos:
        return []
    conn = banco_nucleo.conectar()
    try:
        linhas = conn.execute(
            "SELECT DISTINCT vuupt_service_id FROM nucleo_pedidos "
            "WHERE status IN ('ABERTO', 'EM_ROTA') AND excluido_em IS NULL AND vuupt_service_id IS NOT NULL "
            "AND COALESCE(fluxo, 'ENTREGA') = 'ENTREGA' "
            "AND REPLACE(REPLACE(REPLACE(REPLACE(destinatario_codigo, '.', ''), '/', ''), '-', ''), ' ', '') = ?",
            (digitos,)).fetchall()
    finally:
        conn.close()
    return [int(r[0]) for r in linhas]


def _sem_servico_do_cliente(documento: str) -> list[dict]:
    """Pedidos ABERTOS do cliente que ainda NÃO têm serviço na Vuupt (pool direto da
    Stokki), no formato do pool (id sintético = -id_pool). Só o pedido sem serviço
    legítimo (nucleo.pedidos.eh_sem_servico_legitimo); linha órfã fica com a operação."""
    from nucleo import banco as banco_nucleo, pedidos as nucleo_pedidos, pool as nucleo_pool
    digitos = re.sub(r"\D", "", documento or "")
    if not digitos:
        return []
    conn = banco_nucleo.conectar()
    try:
        linhas = conn.execute(
            "SELECT * FROM nucleo_pedidos "
            "WHERE status = 'ABERTO' AND excluido_em IS NULL AND vuupt_service_id IS NULL AND id_pool IS NOT NULL "
            "AND COALESCE(fluxo, 'ENTREGA') = 'ENTREGA' "
            "AND REPLACE(REPLACE(REPLACE(REPLACE(destinatario_codigo, '.', ''), '/', ''), '-', ''), ' ', '') = ?",
            (digitos,)).fetchall()
        if not linhas:
            return []
        agrupados = nucleo_pedidos.servicos_que_agrupam(conn)
        return [nucleo_pool.pedido_para_servico(l) for l in linhas
                if nucleo_pedidos.eh_sem_servico_legitimo(conn, l, agrupados)]
    finally:
        conn.close()


def _rascunhos_ativos_com(service_ids: list[int]) -> dict[int, dict]:
    """{service_id: rascunho} das rotas ativas de hoje em diante (lote ativo do
    dia + enviadas, igual à tela) que contêm esses pedidos."""
    if not service_ids:
        return {}
    conn = rascunhos_rota._conectar()
    try:
        datas = [r[0] for r in conn.execute(
            f"SELECT DISTINCT r.data_alvo FROM rascunhos_parada p JOIN rascunhos_rota r ON r.id = p.rascunho_id "
            f"WHERE r.data_alvo >= ? AND r.status != ? AND p.service_id IN ({','.join('?' * len(service_ids))})",
            (date.today().isoformat(), rascunhos_rota.STATUS_DESCARTADO, *service_ids)).fetchall()]
    finally:
        conn.close()
    achados: dict[int, dict] = {}
    for d in sorted(datas):
        for r in rascunhos_rota.listar_rascunhos_do_dia(date.fromisoformat(d)):
            if r["status"] not in (rascunhos_rota.STATUS_RASCUNHO, rascunhos_rota.STATUS_OFERTADA,
                                   rascunhos_rota.STATUS_ENVIADO):
                continue
            for p in r["paradas"]:
                if p["service_id"] in service_ids:
                    achados.setdefault(p["service_id"], r)
    return achados


def realocar_pedidos_do_cliente(documento: str, usuario: str | None = None) -> dict:
    """Salvar os dias no modal (Hugo, 27/11): cada pedido pendente do cliente que
    cai num dia em que ele não recebe sai da rota (rascunho, ou enviada que o
    motorista não começou) e é reagendado pra data mais próxima em que ele
    recebe. Data informada pelo cliente vence; rota iniciada só fica com o selo.
    Ninguém é avisado. Regra em roteirizacao/realocar_dia_fechado.py."""
    import edicao_rota
    import realocar_dia_fechado as rdf
    import registro_dia_fixo

    ajustes = carregar_ajustes_manuais()
    resumo = {"realocados": [], "mantidos": [], "rota_iniciada": [], "sem_data": [], "falhas": []}
    ids = _service_ids_pendentes_do_cliente(documento)
    sem_servico = _sem_servico_do_cliente(documento)
    if not ids and not sem_servico:
        return resumo
    em_rota = _rascunhos_ativos_com(ids + [s["id"] for s in sem_servico])

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)
    hoje = date.today()
    ok_ids: list[int] = []
    conn_origem = registro_dia_fixo.conectar()
    try:
        for sid in ids:
            try:
                s = vuupt.buscar_servico_por_id(sid) or {}
            except Exception as e:  # noqa: BLE001
                resumo["falhas"].append({"codigo": str(sid), "erro": f"Vuupt: {e}"})
                continue
            if s.get("status") not in edicao_rota.STATUS_PODE_SAIR:
                continue
            s.setdefault("customer", {"code": documento})
            codigo = s.get("code") or str(sid)
            rascunho = em_rota.get(sid)
            dia = date.fromisoformat(rascunho["data_alvo"]) if rascunho else rdf.data_agendada(s)
            if dia is None or not rdf.fechado_no_dia(s, dia, ajustes):
                continue  # sem data e fora de rota: a rodada cuida
            if rdf.data_e_do_cliente(s, dia, conn_origem):
                resumo["mantidos"].append(codigo)
                continue
            nova = rdf.nova_data(s, dia, ajustes, hoje)
            if nova is None:
                resumo["sem_data"].append(codigo)
                continue
            if rascunho and rascunho["status"] == rascunhos_rota.STATUS_ENVIADO:
                try:
                    rota = edicao_rota.ler_rota(token, rascunho["vuupt_route_id"])
                except edicao_rota.ErroEdicao as e:
                    resumo["falhas"].append({"codigo": codigo, "erro": str(e)})
                    continue
                if edicao_rota.rota_iniciada(rota):
                    resumo["rota_iniciada"].append(codigo)
                    continue
                try:
                    rascunhos_rota.remover_de_rota_enviada(
                        rascunho["id"], sid, "Outros",
                        f"Cliente não recebe {rdf.NOMES_DIAS[dia.weekday()].lower()} (realocado pra {nova:%d/%m})",
                        token, usuario or "sistema")
                except ValueError as e:
                    resumo["falhas"].append({"codigo": codigo, "erro": str(e)})
                    continue
            elif rascunho:
                rascunhos_rota.remover_parada(rascunho["id"], sid)
            try:
                rdf.reagendar(vuupt, s, nova, ajustes)
            except Exception as e:  # noqa: BLE001
                resumo["falhas"].append({"codigo": codigo, "erro": f"saiu da rota mas não reagendou: {e}"})
                continue
            ok_ids.append(sid)
            resumo["realocados"].append({"codigo": codigo, "de": dia.isoformat(), "para": nova.isoformat(),
                                         "rota": rascunho["nome"] if rascunho else None})
        # Pedido que ainda não tem serviço na Vuupt (pool direto da Stokki, id sintético):
        # mesma regra, tudo local -- sai do rascunho e a data nova vai pro núcleo
        # (rdf.reagendar grava como edição local; a materialização manda pra Vuupt no envio).
        for s in sem_servico:
            sid, codigo = s["id"], s.get("code") or str(s["id"])
            rascunho = em_rota.get(sid)
            if rascunho and rascunho["status"] == rascunhos_rota.STATUS_ENVIADO:
                continue  # rota enviada não tem id sintético (o envio materializa): não mexe
            dia = date.fromisoformat(rascunho["data_alvo"]) if rascunho else rdf.data_agendada(s)
            if dia is None or not rdf.fechado_no_dia(s, dia, ajustes):
                continue
            if rdf.data_e_do_cliente(s, dia, conn_origem):
                resumo["mantidos"].append(codigo)
                continue
            nova = rdf.nova_data(s, dia, ajustes, hoje)
            if nova is None:
                resumo["sem_data"].append(codigo)
                continue
            try:
                rdf.reagendar(vuupt, s, nova, ajustes)
            except Exception as e:  # noqa: BLE001
                resumo["falhas"].append({"codigo": codigo, "erro": f"não reagendou: {e}"})
                continue
            if rascunho:
                rascunhos_rota.remover_parada(rascunho["id"], sid)
            resumo["realocados"].append({"codigo": codigo, "de": dia.isoformat(), "para": nova.isoformat(),
                                         "rota": rascunho["nome"] if rascunho else None})
    finally:
        conn_origem.close()
    if ok_ids:
        _ressincronizar(vuupt, ok_ids)
    logger.info(f"Realocação do cliente {documento} por {usuario}: {resumo}")
    return resumo


def editar_endereco_pedidos(itens: list[dict], endereco: str) -> dict:
    """
    Versão em lote de editar_endereco_pedido -- geocodifica o endereço
    UMA ÚNICA VEZ e grava o MESMO endereço em todos os pedidos de
    `itens` (cada item: {"service_id": int, "rascunho_id": int | None})
    -- botão "Editar endereço" da barra de seleção múltipla da tela de
    planejamento (Hugo, 20/08), tanto pra seleção do pool (rascunho_id
    sempre None) quanto pra seleção dentro de rotas.

    Falha num pedido NÃO aborta os demais -- cada um é tentado
    independentemente (ver _gravar_endereco_pedido). Retorna {"ok":
    True, "falhas": [{"service_id": n, "erro": "..."}]}, com "falhas"
    vazia quando tudo deu certo. Só devolve {"ok": False} pra erro geral
    (endereço vazio ou nenhum pedido selecionado), sem tentar nenhum.
    """
    endereco = (endereco or "").strip()
    if not endereco:
        return {"ok": False, "erro": "Endereço não pode ficar em branco."}
    if not itens:
        return {"ok": False, "erro": "Nenhum pedido selecionado."}

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    vuupt = VuuptClient(token)

    from geocodificacao import geocodificar
    gmaps_key = config.get("google_maps", {}).get("api_key", "")
    coords = geocodificar(endereco, gmaps_key)

    dados_endereco = {"address": endereco}
    if coords:
        dados_endereco["latitude"], dados_endereco["longitude"] = coords

    falhas = []
    for item in itens:
        service_id = int(item["service_id"])
        rascunho_id = item.get("rascunho_id")
        rascunho_id = int(rascunho_id) if rascunho_id is not None else None
        try:
            _gravar_endereco_pedido(vuupt, service_id, endereco, dados_endereco, rascunho_id)
            logger.info(f"Endereço em lote: serviço {service_id} atualizado.")
        except Exception as e:
            # Exception ampla (não só VuuptAPIError) de propósito: uma
            # falha de rede/timeout num item NÃO pode travar o loop e
            # deixar os itens seguintes sem sequer serem tentados --
            # achado 20/08 (Hugo reportou que o lote "não altera todos"),
            # o catch estreito deixava passar qualquer erro que não
            # fosse o VuuptAPIError da própria lib.
            logger.warning(f"Endereço em lote: falha no serviço {service_id}: {e}")
            falhas.append({"service_id": service_id, "erro": str(e)})

    return {"ok": True, "falhas": falhas}


# ── Transportadora de redespacho (Hugo, 16/09) ───────────────────────────────
# "Alterar a transportadora" de um pedido na tela de planejamento. Não
# existe campo de transportadora no serviço da VUUPT nem em
# nucleo_pedidos: o que identifica o redespacho no resto do sistema
# (canhoteira do romaneio, notificação de XML pra transportadora) é o
# ENDEREÇO do serviço batendo com o galpão do cadastro
# (regras.transportadoras.resolver_por_endereco). Então "trocar a
# transportadora" = trocar o endereço do pedido pelo endereço do galpão
# da TERCEIROS escolhida, pelo mesmo caminho do "Editar endereço".


def _catalogo_transportadoras():
    """Catálogo de transportadoras (mesmo do pipeline, tabela do dados.db) --
    None se o cadastro não abrir. Recarrega a cada chamada de propósito: a
    tela /transportadoras edita o cadastro e esta tela tem que ver a linha
    nova sem reiniciar o painel."""
    try:
        from regras.transportadoras import CatalogoTransportadoras
        return CatalogoTransportadoras.carregar_do_banco(_DB_PATH)
    except Exception as e:
        logger.warning(f"[planejamento] Sem catálogo de transportadoras ({e}).")
        return None


def listar_transportadoras_terceiros() -> list[dict]:
    """Opções do select "Transportadora (redespacho)": só as TERCEIROS
    com endereço de galpão, [{"nome", "endereco"}] em ordem alfabética.
    Lista vazia se o cadastro não abrir (a tela avisa)."""
    catalogo = _catalogo_transportadoras()
    return catalogo.listar_terceiros() if catalogo else []


def editar_transportadora_pedidos(itens: list[dict], transportadora: str) -> dict:
    """
    Troca o endereço dos pedidos de `itens` ({"service_id", "rascunho_id"})
    pelo endereço de redespacho da transportadora TERCEIROS escolhida --
    menu de contexto (1 pedido) e barras de seleção (lote) da tela de
    planejamento. Só vale pra TERCEIROS do cadastro de transportadoras: ENTREGA,
    RETIRADA ou nome desconhecido são recusados antes de tocar na VUUPT.

    A gravação em si é a de editar_endereco_pedidos (VUUPT no nível raiz
    do serviço, contato best-effort, cópia local do rascunho, falha por
    pedido não aborta os demais). Devolve o mesmo formato dela mais
    "endereco" (o texto aplicado), ou {"ok": False, "erro"} sem tentar
    nenhum pedido.
    """
    transportadora = (transportadora or "").strip()
    if not transportadora:
        return {"ok": False, "erro": "Escolha a transportadora."}
    if not itens:
        return {"ok": False, "erro": "Nenhum pedido selecionado."}

    catalogo = _catalogo_transportadoras()
    if catalogo is None:
        return {"ok": False, "erro": "Não foi possível abrir o cadastro de transportadoras."}

    endereco = catalogo.endereco_terceiros(transportadora)
    if endereco is None:
        return {
            "ok": False,
            "erro": (f"Transportadora {transportadora!r} não é TERCEIROS com endereço "
                     f"de redespacho no cadastro de transportadoras."),
        }

    texto = str(endereco)
    resultado = editar_endereco_pedidos(itens, texto)
    if resultado["ok"]:
        resultado["endereco"] = texto
        logger.info(f"Redespacho via {transportadora}: {len(itens)} pedido(s) -> {texto}")
    return resultado


def marcar_dedicados(itens: list[dict], valor: float, por: str, conn=None) -> dict:
    """Marca pedidos do pool como dedicados dividindo `valor` entre eles
    (Hugo, 23/09). Nada vai pra Vuupt: a marca é nossa (pedidos_dedicados).
    Cada item: {service_id, codigo, sender_id?, remetente_nome?, numero_nf?}.
    Serviço com mais de um código usa o primeiro (é o que a Vuupt mostra)."""
    import pedidos_dedicados
    if not itens:
        raise ValueError("Nenhum pedido selecionado.")
    pedidos = []
    for it in itens:
        codigos = pedidos_dedicados.codigos_do_servico({"code": it.get("codigo")})
        if not codigos:
            raise ValueError(f"Pedido #{it.get('service_id')} sem código.")
        pedidos.append({"codigo_pedido": codigos[0], "service_id": it.get("service_id"), "sender_id": it.get("sender_id"),
                        "remetente_nome": it.get("remetente_nome"), "numero_nf": it.get("numero_nf")})
    propria = conn is None
    conn = conn or pedidos_dedicados.conectar()
    try:
        grupo = pedidos_dedicados.marcar(conn, pedidos, float(valor), por)
        valores = {r["codigo_pedido"]: r["valor"] for r in conn.execute(
            "SELECT codigo_pedido, valor FROM pedidos_dedicados WHERE grupo_id = ?", (grupo,))}
    finally:
        if propria:
            conn.close()
    logger.info(f"Dedicado: {len(pedidos)} pedido(s) por {por}, R$ {float(valor):.2f} -> {valores}")
    return {"ok": True, "grupo_id": grupo, "valores": valores}


def remover_dedicados(codigos: list[str], por: str, conn=None) -> dict:
    import pedidos_dedicados
    propria = conn is None
    conn = conn or pedidos_dedicados.conectar()
    try:
        n = sum(pedidos_dedicados.remover(conn, codigo_pedido=c, por=por) for c in codigos)
    finally:
        if propria:
            conn.close()
    logger.info(f"Dedicado removido de {n} pedido(s) por {por}: {codigos}")
    return {"ok": True, "removidos": n}


PASTA_ROMANEIOS_RASCUNHO = _RAIZ / "painel_agentes" / "dados" / "romaneios_rascunho"


def gerar_romaneio_pdf(rascunho_id: int) -> Path:
    """
    Gera o PDF de romaneio (capa com status de NF/boleto por pedido +
    NFs e boletos emendados na ordem de visita + canhoteira, quando
    aplicável) do rascunho -- botão "Imprimir rota" da tela (Hugo,
    12/08: "resgatar aquele fluxo de documentos que criamos").

    Reaproveita 100% o motor de roteirizacao/gerar_pdf_romaneios.py
    (mesmo usado pros romaneios das rotas já criadas na VUUPT, job das
    04h) -- só que aplicado direto sobre o RASCUNHO local, o que
    inclusive é uma vantagem: dá pra conferir a papelada (que pedido
    tem NF, qual falta boleto) ANTES de confirmar o envio, não só
    depois.

    Documentos são casados por código do pedido (PS-XXXXX) na tabela
    documentos_processados -- pedido sem NF/boleto localizado aparece
    como pendência na capa (X vermelho), não impede a geração do PDF.
    """
    sys.path.insert(0, str(_RAIZ / "roteirizacao"))
    import gerar_pdf_romaneios as gpr

    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
    if not rascunho:
        raise ValueError(f"Rascunho {rascunho_id} não encontrado.")
    if not rascunho["paradas"]:
        raise ValueError("Rascunho sem paradas -- nada pra imprimir.")

    data_alvo = date.fromisoformat(rascunho["data_alvo"])
    servicos = [
        {"code": p["codigo"], "title": p["titulo"], "sender_id": p["sender_id"],
         # mesmos nomes de campo do serviço VUUPT: a capa em paisagem
         # mostra endereço de entrega e usa dimension_3 como fallback
         # de volumes quando a DANFE não dá a contagem real (13/08).
         "address": p.get("endereco") or "",
         "dimension_3": p.get("volume_caixas")}
        for p in rascunho["paradas"]
    ]
    codigos = {c for s in servicos for c in _codigos_base_lista(s["code"])}

    docs_por_pedido, _em_revisao = gpr.carregar_documentos_por_pedido(codigos)
    embarcadores, fatores = gpr.carregar_embarcadores()
    nome_motorista = rascunho.get("motorista_nome") or "(sem motorista)"
    rota_fake = {"name": rascunho["nome"], "id": rascunho["id"]}

    PASTA_ROMANEIOS_RASCUNHO.mkdir(parents=True, exist_ok=True)
    caminho_saida = PASTA_ROMANEIOS_RASCUNHO / f"rascunho_{rascunho_id}.pdf"

    gpr.montar_pdf_rota(rota_fake, servicos, docs_por_pedido, embarcadores,
                        fatores, nome_motorista, data_alvo, caminho_saida)
    return caminho_saida


def carregar_documentos_do_rascunho(rascunho_id: int) -> dict:
    """
    Roda o fluxo de documentos (documentos_pedido/processar_documentos.
    py) escopado só aos pedidos DESSE rascunho -- pedido do Hugo, 12/08:
    o job agendado só roda às 18h, tarde demais se o romaneio precisa
    ser impresso antes disso; buscar na hora garante NF/boleto
    atualizados antes de montar o PDF (gerar_romaneio_pdf).

    Só a etapa da STOKKI é escopada por pedido (--pedidos); as etapas
    de e-mail (busca ampla + embarcadores conhecidos) não têm como ser
    restritas por pedido e continuam rodando normais -- ainda assim
    relativamente rápidas (não abrem navegador por pedido). Notificação
    de execução é suprimida aqui (rodar a cada clique de "Imprimir
    rota" ia encher a caixa de entrada) -- fica só no job agendado.

    Retorna os contadores de documentos_pedido.processar_documentos.main
    (ENVIADO/REVISAO_MANUAL/JA_PROCESSADO/ERRO).
    """
    sys.path.insert(0, str(_RAIZ / "documentos_pedido"))
    import processar_documentos as pdoc

    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
    if not rascunho:
        raise ValueError(f"Rascunho {rascunho_id} não encontrado.")
    codigos = sorted({c for p in rascunho["paradas"] if p["codigo"] for c in _codigos_base_lista(p["codigo"])})
    if not codigos:
        return {"JA_PROCESSADO": 0, "ENVIADO": 0, "REVISAO_MANUAL": 0, "ERRO": 0}

    return pdoc.main(modo_teste=False, pedidos_stokki=codigos, notificar=False)

# -*- coding: utf-8 -*-
"""
incrementar_rotas.py

Complementa as rotas VIGENTES (as já confirmadas na VUUPT pra data
alvo) com os pedidos not_assigned NOVOS: cada um vai pra rota mais
PRÓXIMA geograficamente que ainda o comporte -- usando POST
/routes/{id}/activities com position="end" (achado em produção,
06/08: "optimize" exige veículo atribuído na rota, que essas rotas
nunca têm -- a ordem final não importa de qualquer forma, o bloco de
resequenciamento mais abaixo reordena tudo por distância da base
depois).

05/10 (Hugo): rascunho às 16h, incremento automático às 18h e às 22h;
09/11 (Hugo): o das 18h foi desligado, fica só o das 22h
(infra/sequencia_noite.sh). Pedido que não
cabe em rota já enviada vai pro RASCUNHO ainda não confirmado mais
próximo (planejamento_rotas.incrementar_rascunhos_com_selecionados, o
mesmo do botão "Incrementar" do pool); pedido já em rascunho não é
"novo". O corte por pedido passou de 19h pra 22h -- os exemplos abaixo
são da regra antiga de 19h.

Dois padrões fixos (pedido do Hugo, 10/09 -- valem sempre, sem flag):

  - CORTE DE 19h POR PEDIDO (HORA_CORTE_PEDIDO): só entra no
    incremento pedido que chegou na VUUPT (created_at) até as 19h do
    último dia útil ANTERIOR à data alvo. Quem chegou depois das 19h
    fica not_assigned e vai pro rascunho do dia seguinte
    (criar_rotas_diarias.py). Ex.: rodada de quarta 20h mira quinta ->
    corte = quarta 19h; rodada de sexta 20h mira segunda -> corte =
    sexta 19h (pedido de sábado espera o rascunho de segunda 18h);
    rodada de quarta 15h mira quinta -> corte = quarta 19h, ainda no
    futuro, então nada é barrado por horário.

  - TETO DE PEDIDOS POR ROTA: de 10/09 a 07/10 o incremento não
    olhava a quantidade de entregas. 07/10 (Hugo): rota comum recebe
    pedido só até TAMANHO_MAXIMO_ROTA (15) pedidos, o mesmo teto do
    rascunho; rota de veículo grande segue os limites do tipo. Valem
    também o teto de caixas (VOLUME_MAXIMO_ROTA), o raio de 20 km,
    macro-região, zona, viagem e janela de horário.

"Novo" é decidido CONTRA A API, não por um fingerprint local (mudado
06/08, pedido do Hugo): busca todas as rotas existentes com
include=services e monta o conjunto de todo service_id que já
aparece em alguma delas -- um pedido not_assigned só é considerado
"novo" se NÃO estiver nesse conjunto. Isso evita o problema do
fingerprint local ficar desatualizado quando o Hugo ajusta rotas na
mão (ex: remove um pedido de uma rota -- com fingerprint, esse
pedido ficava travado pra sempre achando que já tinha sido alocado,
mesmo não estando em rota nenhuma de verdade).

Se nenhuma rota existente tiver espaço/compatibilidade pro pedido,
ele fica not_assigned e passa pro dia seguinte (pedido do Hugo,
18/08 -- o incremento NUNCA cria rota nova; antes criava uma rota
nova por região pros órfãos, mas isso vinha gerando rotas pequenas
demais e fragmentadas, várias vezes até sem motorista disponível pro
horário). `criar_rotas_diarias.py` recolhe esses órfãos no rascunho
do dia seguinte, junto com o resto do lote.

Rotas de "hoje" são identificadas pelo nome (mesmo prefixo e data que
criar_rotas_diarias.py usa) -- não por um ID salvo em algum lugar, pra
funcionar mesmo que os dois scripts rodem em processos/dias diferentes.

ATENÇÃO: a forma de calcular o centroide de uma rota já existente
(buscar os serviços dela via include=services) ainda não foi validada
contra um retorno real da API -- a documentação não mostra um exemplo
completo dessa resposta. Recomendo rodar --modo-teste primeiro e
conferir se os campos batem antes de confiar isso em produção.

COMO USAR:
    py -3.11 incrementar_rotas.py                # execução normal
    py -3.11 incrementar_rotas.py --modo-teste    # só mostra o que faria
"""
import argparse
import logging
import re
import sys
import time
from collections import Counter
from datetime import date, datetime, time as dt_time, timezone
from pathlib import Path

_RAIZ_LOCAL   = Path(__file__).parent
_RAIZ_PROJETO = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ_PROJETO))
sys.path.insert(0, str(_RAIZ_LOCAL))
(_RAIZ_LOCAL / "dados").mkdir(parents=True, exist_ok=True)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(_RAIZ_LOCAL / "dados" / "incrementar_rotas.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("incrementar_rotas")

import yaml

from vuupt_client import VuuptClient
from geocodificacao import geocodificar
from notificar_execucao_agente import notificar_execucao

from roteirizacao_dados import (
    obter_coordenadas, elegivel_para_data, extrair_volume_caixas, _distancia_km,
    macro_regiao_do_servico, definir_coords_base, janela_viavel, tem_janela,
    hora_saida_de_start_at, ordenar_com_janelas,
)
import roteirizacao_dados
from otimizacao_rotas import ordenar_2opt, pedido_cabe_no_trajeto
from rotas_client import listar_rotas, adicionar_atividades, atualizar_rota
from documentacao_rota import agendar_varias as agendar_documentacao_varias, aguardar as aguardar_documentacao
from nucleo.pool import listar_pool_not_assigned
from nucleo import eventos_freshhub, prontidao_stokki  # plano 1.2 do sistema novo
from nucleo.normalizacao import normalizar_codigo
from nucleo import materializar, pool as nucleo_pool  # pool direto da Stokki: servico nasce no envio
from criar_rotas_diarias import (
    ENDERECO_BASE, PREFIXO_NOME_ROTA, VOLUME_MAXIMO_ROTA, TAMANHO_MAXIMO_ROTA,
    DISTANCIA_MAXIMA_ROTA_KM, DISTANCIA_MAXIMA_VIAGEM_KM, KM_ACUMULADO_MAXIMO_ROTA_KM,
    KM_ACUMULADO_MAXIMO_VIAGEM_KM, TZ_BRASILIA, _data_alvo_rotas, _preparar_janelas, DB_PATH,
)
import rascunhos_rota  # painel_agentes/ -- criar_rotas_diarias já pôs no sys.path
from regras.tipo_carga_embarcador import carregar_tipos_carga_por_sender, marcar_tipo_carga, carga_seca_confirmada
from regras import trava_classificacao
import notificar_whatsapp
from regras.complexidade_entrega import (
    carregar_niveis, carregar_horarios, carregar_ajustes_manuais, nivel_efetivo, horario_efetivo,
)
from notificar_agendamento_pendente import identificar_pendentes
from regras.clientes_agendamento import carregar_clientes_agendamento, tem_agendamento
from regras import feriados
from agendamento_confirmacao import buscar_confirmacao
from regioes_dia_fixo import aplicar_regioes_dia_fixo, regra_dia_fixo_do_servico
from notificar_agendamento_dia_fixo import notificar_agendamentos_dia_fixo
from notificar_area_nao_atendida import (
    identificar_area_nao_atendida, notificar_remetentes as notificar_area_nao_atendida, EMAIL_TESTE,
)
from email_utils import notificacoes_automaticas_ativas
from regras.preferencias_motoristas import CatalogoMotoristas
from alocacao_motoristas import classificar_rota_viagem
from zonas_sp import classificar_zona
from regras.tipo_veiculo import classificar_tipo_veiculo, tipo_por_codigo


def _carregar_config() -> dict:
    with open(_RAIZ_PROJETO / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


PADRAO_DATA_ROTA = re.compile(r"(\d{2})/(\d{2})/(\d{4})")

# Corte de horário do pedido (pedido do Hugo, 10/09): pedido que chegou
# na VUUPT depois das 19h do último dia útil anterior à data alvo NÃO
# entra no incremento -- fica pro rascunho do dia seguinte. Ver docstring
# do módulo pros exemplos. 05/10 (Hugo): rascunho passou pras 16h e o
# incremento roda às 18h e às 22h -- o corte foi pras 22h, pra rodada
# das 22h pegar tudo que chegou até ela.
HORA_CORTE_PEDIDO = 22


def _dia_util_anterior(data: date) -> date:
    """Último dia útil ESTRITAMENTE anterior a `data` (seg-sex sem feriado,
    regras/feriados.py)."""
    return feriados.dia_util_anterior(data)


def limite_corte_pedidos(data_alvo: date) -> datetime:
    """Instante-limite (Brasília, com fuso) de chegada do pedido pra
    entrar nas rotas de `data_alvo`: HORA_CORTE_PEDIDO do último dia
    útil anterior à data alvo."""
    return datetime.combine(_dia_util_anterior(data_alvo), dt_time(HORA_CORTE_PEDIDO), tzinfo=TZ_BRASILIA)


def _data_criacao(servico: dict) -> datetime | None:
    """created_at do serviço VUUPT como datetime COM fuso. CONFIRMADO em
    produção (10/09, 21:51 de Brasília): a API devolve 'AAAA-MM-DD
    HH:MM:SS' SEM fuso e em UTC (pedido recém-criado veio com
    '2026-09-10 22:56:20' = 19:56 de Brasília) -- mesmo padrão do
    start_at das rotas ('2026-09-08 13:00:00' pra rota das 10h). Valor
    sem fuso é tratado como UTC; ISO com offset ou 'Z' é respeitado.
    None se ausente ou irreconhecível."""
    valor = servico.get("created_at")
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(str(valor).replace(" ", "T").replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def chegou_dentro_do_corte(servico: dict, data_alvo: date) -> bool:
    """True se o pedido chegou na VUUPT até o limite de corte pra
    `data_alvo` (ver limite_corte_pedidos). Pedido sem created_at
    reconhecível NÃO é barrado -- mais seguro deixar entrar do que
    segurar um pedido por causa de 1 campo malformado (mesma postura
    de elegivel_para_data)."""
    criado = _data_criacao(servico)
    if criado is None:
        return True
    return criado <= limite_corte_pedidos(data_alvo)

# Achado em produção, 06/08: rota com data de amanhã (passa pela trava de
# segurança de data numa boa) mas com STATUS "Cancelada" no VUUPT (ex:
# cancelada manualmente) -- o POST /activities recusa com 400 "A rota não
# pode ser alterada no status atual". Detecta esse padrão especificamente
# pra remover só a rota problemática das candidatas e tentar outra, sem
# perder o pedido (ver main()).
PADRAO_ROTA_INVALIDA = re.compile(r"n[ãa]o pode ser alterada no status atual", re.IGNORECASE)
PADRAO_DATA_START_AT = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _data_da_rota_e_passada(nome_rota: str) -> bool:
    """
    Extrai a data DD/MM/AAAA do nome da rota (convenção
    'Planejamento - DD/MM/AAAA - #N') e diz se é HOJE ou ANTERIOR --
    usado como trava de segurança extra (ver comentário no main()),
    pra nunca mexer numa rota que já é de hoje ou já passou, não
    importa como o nome dela apareceu na lista.
    """
    match = PADRAO_DATA_ROTA.search(nome_rota)
    if not match:
        return False  # nome sem data reconhecível -- não temos como avaliar, não bloqueia por essa via
    dia, mes, ano = match.groups()
    try:
        data_rota = date(int(ano), int(mes), int(dia))
    except ValueError:
        return False
    return data_rota <= date.today()


def _data_inicio_rota(rota: dict) -> date | None:
    """
    Data de início REAL da rota, direto do campo start_at que a
    própria API devolve (pedido do Hugo, 06/08 -- mais confiável que
    extrair do nome, que é só texto de exibição e teoricamente
    poderia ser editado sem mudar a data de verdade). Aceita tanto
    'AAAA-MM-DDTHH:MM:SSZ' (formato que a gente ENVIA ao criar) quanto
    'AAAA-MM-DD HH:MM:SS' (formato que a API às vezes DEVOLVE em
    outros campos do projeto) -- extrai só a parte AAAA-MM-DD, com
    regex tolerante ao separador. Retorna None se a rota não tiver
    start_at ou vier num formato irreconhecível (nesse caso, quem
    chama decide como agir -- não assume nada).
    """
    start_at = rota.get("start_at")
    if not start_at:
        return None
    match = PADRAO_DATA_START_AT.search(str(start_at))
    if not match:
        return None
    ano, mes, dia = match.groups()
    try:
        return date(int(ano), int(mes), int(dia))
    except ValueError:
        return None


# Status de rota que ainda não estão na rua (confirmados contra dado real
# da API, 11/08): "not_started", "assigned", "accepted" e "not_assigned"
# -- pedido do Hugo, permitir incrementar rota de HOJE nesses casos, já
# que o motorista ainda não começou a rodar. "scheduled" (14/08, também
# confirmado contra a API: rota com start_at futuro e sem agent_id --
# mesmo perfil de "not_assigned") entra no mesmo grupo. "started" continua
# bloqueado (rota em execução -- é exatamente o caso que motivou a trava
# original, 06/08: motorista reclamou de pedido aparecendo do nada numa
# rota já na rua). Qualquer status não reconhecido (novo/desconhecido)
# também bloqueia, por segurança -- só libera pros valores explicitamente
# confirmados como seguros.
STATUS_ROTA_HOJE_LIBERADOS = {"not_started", "assigned", "accepted", "not_assigned", "scheduled"}


def _rota_e_de_hoje_ou_passada(rota: dict) -> bool:
    """
    Trava de segurança principal (06/08, pedido do Hugo -- crítico:
    motorista reclamou de pedido aparecendo do nada numa rota já na
    rua; ajustada 11/08, também pedido do Hugo, pra liberar rota de
    HOJE quando o status ainda indica que ela não saiu pra rua -- ver
    STATUS_ROTA_HOJE_LIBERADOS). Prioriza o campo start_at REAL da
    API; só cai pro nome como reserva se start_at não vier preenchido
    ou não for reconhecível -- nunca o contrário, pra não confiar em
    texto de exibição quando temos o dado estruturado disponível.
    Rota de data PASSADA (anterior a hoje) continua sempre bloqueada,
    não importa o status.
    """
    data_start_at = _data_inicio_rota(rota)
    if data_start_at is not None:
        if data_start_at < date.today():
            return True
        if data_start_at == date.today():
            return rota.get("status") not in STATUS_ROTA_HOJE_LIBERADOS
        return False
    return _data_da_rota_e_passada(rota.get("name", ""))


def _extrair_servicos_da_rota(rota: dict) -> list[dict]:
    """
    Extrai a lista de serviços de uma rota vinda com include=services.
    CONFIRMADO com dado real (02/08): o campo 'services' vem
    EMBRULHADO como {"data": [...]} -- mesmo padrão de paginação
    usado no resto da API VUUPT, não uma lista direta como se
    imaginava antes de testar contra resposta real.
    """
    servicos_wrapper = rota.get("services")
    if isinstance(servicos_wrapper, dict):
        return servicos_wrapper.get("data", []) or []
    if isinstance(servicos_wrapper, list):
        return servicos_wrapper
    return []


def _centroide_rota(rota: dict, api_key: str | None) -> tuple[float, float] | None:
    """
    Centroide de coordenadas dos serviços já na rota (rota veio com
    include=services). Cada serviço já vem com latitude/longitude
    prontos (o próprio VUUPT já geocodificou na importação) -- usa
    direto, sem gastar consulta ao cache/Google de novo; só cai pra
    obter_coordenadas() como reserva se, por algum motivo, latitude/
    longitude não vierem preenchidos num serviço específico. Retorna
    None se não conseguir calcular (sem serviços, ou nenhum com
    coordenada disponível de nenhuma das duas formas).
    """
    servicos = _extrair_servicos_da_rota(rota)
    coords_lista = []
    for s in servicos:
        if not isinstance(s, dict):
            continue
        lat, lng = s.get("latitude"), s.get("longitude")
        if lat and lng:
            try:
                coords_lista.append((float(lat), float(lng)))
                continue
            except (TypeError, ValueError):
                pass
        c = obter_coordenadas(s, api_key)
        if c:
            coords_lista.append(c)

    if not coords_lista:
        return None
    return (
        sum(c[0] for c in coords_lista) / len(coords_lista),
        sum(c[1] for c in coords_lista) / len(coords_lista),
    )


# Receptora de rota fraca (Hugo, 03/10): vai ate 100 + 10 caixas e
# continua Fiorino -- mesmo valor de rotas_fracas.FOLGA_CAIXAS_EXTRA.
FOLGA_CAIXAS_ROTA_FRACA = 10


def _veiculo_da_rota_existente(caixas: int, enderecos: int, tipo_motorista: str | None):
    """(tipo_veiculo, teto de caixas da rota comum) de uma rota que JA
    existe na Vuupt. A Vuupt nao guarda se a rota foi receptora de rota
    fraca: rota com 101-110 caixas classificada como VAN/HR mas rodando
    de Fiorino (ou sem motorista conhecido -- na duvida, Fiorino) e
    tratada como Fiorino com teto de 110, senao cresceria ate 400."""
    tipo = classificar_tipo_veiculo(caixas, enderecos)
    teto_fiorino = VOLUME_MAXIMO_ROTA + FOLGA_CAIXAS_ROTA_FRACA
    if tipo is not None and tipo.codigo == "VAN_HR" and caixas <= teto_fiorino:
        motorista = tipo_por_codigo(tipo_motorista)
        if motorista is None or motorista.codigo == "FIORINO":
            return None, teto_fiorino
    return tipo, VOLUME_MAXIMO_ROTA


def _cabe_na_rota(rota: dict, cx_pedido: int, endereco_pedido: str | None) -> bool:
    """
    True se `cx_pedido` (do endereço `endereco_pedido`) ainda cabe na
    rota EXISTENTE `rota` (dict de info_rotas, ver main()).

    Rota já classificada como veículo grande (`rota["tipo_veiculo"]`,
    ver regras/tipo_veiculo.py) respeita o teto de caixas E de
    endereços diferentes do PRÓPRIO tipo -- em vez do teto genérico de
    última milha (`VOLUME_MAXIMO_ROTA`), que não faz sentido pra uma
    rota dessas (pode ter dezenas de pedidos pro MESMO endereço, e cabe
    bem mais que 100 caixas). Rota comum respeita o teto de caixas e o
    de pedidos.

    TETO DE PEDIDOS: de 10/09 a 07/10 não havia (a ideia era complementar
    as rotas com tudo que chegou dentro do corte). 07/10 (Hugo): rota
    comum fica em até TAMANHO_MAXIMO_ROTA (15) pedidos, como o rascunho.
    """
    tipo = rota["tipo_veiculo"]
    if tipo is not None:
        caixas_cabe = rota["caixas"] + cx_pedido <= tipo.volume_maximo_cx
        enderecos_cabe = len(rota["enderecos"] | {endereco_pedido}) <= tipo.max_enderecos_distintos
        return caixas_cabe and enderecos_cabe
    return (rota["qtd"] + 1 <= TAMANHO_MAXIMO_ROTA
            and rota["caixas"] + cx_pedido <= rota.get("teto_caixas", VOLUME_MAXIMO_ROTA))


def _hora_saida_da_rota(start_at: str | None) -> float | None:
    """Saída da rota pro simulador de janelas: a hora do start_at só
    quando é mais de 1 min depois de HORA_SAIDA_BASE (rota da tarde);
    rota da manhã fica com None pra valer o hora_saida_base do config
    (decisão R9, 23/10)."""
    hora = hora_saida_de_start_at(start_at)
    if hora is None or round((hora - roteirizacao_dados.HORA_SAIDA_BASE) * 60) <= 1:
        return None
    return hora


def _ordenar_rota_incrementada(servicos: list[dict], coords_base, gmaps_key, hora_saida: float | None) -> list[dict]:
    """Resequencia a rota que ganhou pedido. Rota da tarde (hora_saida)
    é sequenciada a partir da saída dela; a da manhã segue ordenar_2opt."""
    if hora_saida is not None:
        return ordenar_com_janelas(servicos, coords_base[0], coords_base[1], gmaps_key, hora_saida=hora_saida)
    return ordenar_2opt(servicos, coords_base[0], coords_base[1], gmaps_key)


def _registrar_roteirizado_incremento(config: dict, pedido: dict, rota: dict, data_alvo_iso: str, *,
                                      modo_teste: bool) -> None:
    """Pedido posto numa rota existente no incremento vira `roteirizado` no freshhub (plano 1.2, sombra)."""
    try:
        eventos_freshhub.registrar(config, [eventos_freshhub.evento(
            pedido.get("code") or "", "roteirizado",
            {"vuupt_route_id": rota.get("id"), "rota_nome": rota.get("nome"), "data": data_alvo_iso,
             "service_id": pedido.get("id"), "origem": "incremento"})], modo_teste=modo_teste)
    except Exception as e:  # noqa: BLE001 - sombra: nunca derruba o incremento
        logger.warning(f"evento roteirizado de {pedido.get('code')} nao enviado ao freshhub: {e}")


def _garantir_servico(pedido: dict, vuupt, config: dict) -> bool:
    """Pedido de id sintetico (pool direto da Stokki) ganha o servico na Vuupt antes de entrar na
    rota; o id real passa a valer no proprio dict. False (com o motivo no log) = fica fora desta rodada."""
    res = materializar.materializar_servicos([pedido], vuupt, config)
    real = next(iter(res.ok.values()), None)
    if real:
        pedido["id"] = real
        return True
    if res.transitorios or res.ocupados:
        # falha tecnica (rede, 429, 5xx) ou outro envio criando: nao e recusa do pedido, so fica fora desta rodada
        causa = next(iter(res.transitorios.values()), None) or next(iter(res.falhas.values()), "trava ocupada")
        tipo = "falha tecnica ao criar o servico na Vuupt" if res.transitorios else "outro envio criando o servico"
        logger.warning(f"  {pedido.get('code')}: {tipo} ({causa}); fica fora deste incremento e volta na "
                       f"proxima rodada")
        return False
    motivo = next(iter(res.falhas.values()), "servico nao criado na Vuupt")
    logger.error(f"  {pedido.get('code')}: sem servico na Vuupt, fica fora do incremento -- {motivo}")
    return False


# Destino de cada pedido da rodada, devolvido pelo main (rodada Cross das 19h40, Hugo 30/11).
# Qualquer outro valor em `destinos` é o MOTIVO de o pedido ter ficado pendente.
_EM_ROTA, _EM_RASCUNHO, _JA_EM_ROTA = "EM_ROTA", "EM_RASCUNHO", "JA_EM_ROTA"


def _na_selecao(servico: dict, so_codigos: set[str]) -> bool:
    """Código EXATO do serviço na seleção ('#PS-1' casa com 'PS-1'; reentrega 'PS-1-R1' não casa).
    Código combinado ('#PS-1, #PS-2') entra se uma das partes estiver na seleção."""
    normal = normalizar_codigo(servico.get("code")) or ""
    return any(parte.strip() in so_codigos for parte in normal.split(","))


def _marcar(destinos: dict, selecionados: dict, ids, motivo: str) -> None:
    """Anota o destino/motivo dos ids acompanhados que ainda não têm um (o primeiro motivo vale)."""
    for sid in ids:
        if sid in selecionados:
            destinos.setdefault(sid, motivo)


def _marcar_sumidos(destinos: dict, selecionados: dict, servicos: list[dict], motivo: str) -> None:
    """Quem estava no acompanhamento e saiu de `servicos` nesta etapa ficou pendente por `motivo`."""
    restantes = {s["id"] for s in servicos}
    _marcar(destinos, selecionados, [sid for sid in selecionados if sid not in restantes], motivo)


def _montar_resultado(selecionados: dict, destinos: dict, erro: str | None) -> dict:
    """{"selecionados", "em_rota", "em_rascunho", "ja_em_rota", "pendentes": [{codigo, motivo}], "erro"}."""
    resultado = {"selecionados": len(selecionados), "em_rota": [], "em_rascunho": [], "ja_em_rota": [],
                 "pendentes": [], "erro": erro}
    chave = {_EM_ROTA: "em_rota", _EM_RASCUNHO: "em_rascunho", _JA_EM_ROTA: "ja_em_rota"}
    for sid, codigo in selecionados.items():
        destino = destinos.get(sid)
        if destino in chave:
            resultado[chave[destino]].append(codigo)
        else:
            resultado["pendentes"].append({"codigo": codigo, "motivo": destino or (
                "incremento não concluído" if erro else "erro ao encaixar, fica pra próxima rodada")})
    return resultado


def main(modo_teste: bool = False, so_codigos: set[str] | None = None) -> dict:
    """`so_codigos` (rodada Cross das 19h40): só os pedidos com esses códigos ('PS-123') passam pelo
    incremento; o resto do pool não é tocado (nem dia fixo, nem área, nem realocação). Devolve o
    destino de cada pedido acompanhado (ver _montar_resultado)."""
    inicio = time.time()
    selecionados: dict[int, str] = {}   # service_id -> código, de quem entrou nesta rodada
    destinos: dict[int, str] = {}
    erro_incremento = None
    logger.info(f"{'[MODO TESTE] ' if modo_teste else ''}Incremento de rotas iniciado.")

    config = _carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    gmaps_key = config.get("google_maps", {}).get("api_key", "")

    cfg_motoristas = config.get("motoristas", {})
    catalogo_motoristas = CatalogoMotoristas.carregar(
        cfg_motoristas.get("planilha", ""), cfg_motoristas.get("json_fallback", ""),
    )
    motoristas_por_id = {m.agent_id: m for m in catalogo_motoristas.motoristas}
    mapa_tipos_carga = carregar_tipos_carga_por_sender(DB_PATH)

    resumo_etapas = {}

    try:
        vuupt = VuuptClient(token)
        # Mesma regra de data alvo do criar_rotas_diarias (pedido do
        # Hugo, 10/08 -- incrementos passaram a rodar das 19h às 00h,
        # DEPOIS da criação das rotas às 18h): antes das 14h o alvo é
        # o próprio dia (cobre a rodada da meia-noite, que incrementa
        # as rotas do dia que acabou de começar), a partir das 14h é o
        # próximo dia útil (mesmas rotas que a criação das 18h gerou).
        # Substitui o "date.today() + 1 dia" fixo, que à meia-noite
        # apontava pro dia SEGUINTE ao das rotas recém-criadas, e na
        # sexta apontava pro sábado (sem rota nenhuma).
        data_alvo = _data_alvo_rotas(datetime.now(TZ_BRASILIA))
        data_alvo_br  = data_alvo.strftime("%d/%m/%Y")  # formato usado no NOME da rota (convenção nativa do VUUPT)

        # Fonte do pool (Hugo, 24/09): Vuupt ao vivo OU o núcleo, pela chave
        # planejamento.fonte_pool -- ver nucleo/pool.py. include=customer
        # continua vindo (CNPJ do destinatário resolve nível e horário).
        servicos = listar_pool_not_assigned(config, vuupt)

        # Seleção (rodada Cross das 19h40, Hugo 30/11): antes de tudo, pra que dia fixo, área não
        # atendida e realocação só olhem os pedidos da seleção.
        if so_codigos is not None:
            servicos = [s for s in servicos if _na_selecao(s, so_codigos)]
            logger.info(f"Seleção de {len(so_codigos)} código(s): {len(servicos)} pedido(s) no pool.")
        selecionados.update({s["id"]: s.get("code") or "" for s in servicos})

        # Em espera a pedido do cliente (27/10): pausado não é encaixado. Sai
        # ANTES do dia fixo (que gravaria data e avisaria o remetente).
        import pedidos_pausados_cliente
        servicos, _pausados = pedidos_pausados_cliente.separar_pausados(servicos)
        _marcar_sumidos(destinos, selecionados, servicos, "em espera a pedido do cliente")

        # Data automática não é agendamento do cliente (marca; não anda a data aqui).
        from datas_automaticas import marcar_datas_automaticas
        marcar_datas_automaticas(servicos)

        # Busca as rotas ATIVAS (hoje em diante) -- pedido do Hugo, 06/08:
        # antes buscava o HISTÓRICO INTEIRO de rotas (rotas de anos atrás,
        # já finalizadas, sem necessidade nenhuma de olhar pra elas). O
        # filtro por start_at só passou a funcionar de verdade agora (ver
        # rotas_client.py -- o parâmetro "filtro" tinha um bug de
        # serialização que fazia a API ignorar o filtro e devolver tudo,
        # mesmo bug que afetava mapa_rotas.py). Fallback pro histórico
        # completo se o filtro falhar por algum motivo (nunca finge que
        # não há rota nenhuma só porque o filtro deu erro).
        #
        # Usado tanto pra achar "rota de amanhã com espaço" quanto pra
        # saber se um pedido "já está em alguma rota" -- em ambos os
        # casos só rotas de HOJE em diante interessam; nenhuma rota já
        # finalizada (passada) precisa entrar nessa conta.
        hoje_str = date.today().strftime("%Y-%m-%d") + " 00:00:00"
        filtro_ativas = [{"field": "start_at", "operator": "gte", "value": hoje_str}]
        try:
            todas_rotas = listar_rotas(token, include=["services"], filtro=filtro_ativas)
            logger.info(f"{len(todas_rotas)} rota(s) ativa(s) (hoje em diante) encontrada(s) via filtro.")
        except Exception as e:
            logger.warning(f"Filtro por start_at falhou ({e}) -- caindo pro histórico completo (mais lento).")
            todas_rotas = listar_rotas(token, include=["services"])

        # TRAVA DE STATUS (06/08, achado com o Hugo investigando discrepância
        # real: PS-35431/PS-35440 apareciam como "já em rota" pra API, mas o
        # VUUPT não mostrava eles em rota nenhuma) -- a causa era a rota
        # 5050669 estar com status "canceled". start_at e status são campos
        # INDEPENDENTES -- uma rota cancelada pode perfeitamente ter start_at
        # de amanhã e passar pela trava de data numa boa. Filtra ANTES de
        # qualquer outro uso (tanto pra "já em rota" quanto pra candidatas de
        # alocação) -- rota cancelada não deveria contar pra nada disso, os
        # serviços que sobraram nela são, na prática, órfãos disponíveis.
        rotas_canceladas = [r for r in todas_rotas if r.get("status") == "canceled"]
        if rotas_canceladas:
            logger.warning(f"{len(rotas_canceladas)} rota(s) com status 'canceled' EXCLUÍDA(S) -- "
                           f"não contam como 'já em rota' nem como candidatas: "
                           f"{[(r.get('name'), r.get('id')) for r in rotas_canceladas]}")
        todas_rotas = [r for r in todas_rotas if r.get("status") != "canceled"]

        # Em vez de confiar no fingerprint local pra saber se um pedido
        # "já foi alocado" (que fica desatualizado quando o Hugo mexe
        # manualmente numa rota -- removendo um pedido, por exemplo, o
        # fingerprint continuava achando que ele tava alocado e nunca
        # mais roteirizava de novo), checa DIRETO na API: esse pedido
        # not_assigned está de fato em alguma rota agora? Se sim, pula
        # (já foi cuidado, seja pelo agente ou manualmente). Se não, é
        # elegível -- sempre respeitando o agendamento (ver mais abaixo).
        # (revisão final, 02/11: mesma conta que a data automática usa pra não
        # andar pedido que está em rota -- roteirizacao_dados.ids_servicos_em_rotas)
        ids_ja_em_alguma_rota: set[int] = roteirizacao_dados.ids_servicos_em_rotas(todas_rotas)

        # Regiões com dia fixo de entrega (pedido do Hugo, 02/08) --
        # roda antes de tudo, mesma lógica de criar_rotas_diarias.py.
        try:
            agendados_dia_fixo = aplicar_regioes_dia_fixo(servicos, vuupt)
            if agendados_dia_fixo:
                from nucleo.sincronizar_servicos_vuupt import ressincronizar_ids
                ressincronizar_ids(vuupt, [a["servico"]["id"] for a in agendados_dia_fixo])
                logger.info(f"{len(agendados_dia_fixo)} pedido(s) agendado(s) por região de dia fixo.")
                # Avisa o remetente da data agendada (pedido do Hugo, 12/08).
                # (a chave-mestra é só o fallback; a tela de Notificações vale por cima)
                resultado_aviso = notificar_agendamentos_dia_fixo(
                    agendados_dia_fixo, config.get("email", {}), modo_teste=modo_teste,
                    mestra=notificacoes_automaticas_ativas(config))
                logger.info(f"Notificação de agendamento por dia fixo: {resultado_aviso}")
        except Exception as e:
            logger.error(f"Falha ao aplicar regiões de dia fixo (não afeta o incremento): {e}")

        # Fora do dia fixo (Hugo, 03/10): mesma regra do criar_rotas_diarias --
        # data do embarcador fora do dia de visita vira dedicado e é avisada.
        try:
            from fora_dia_fixo import tratar_fora_dia_fixo
            tratar_fora_dia_fixo(servicos, config, modo_teste=modo_teste)
        except Exception as e:
            logger.error(f"Falha na regra de data fora do dia fixo (não afeta o incremento): {e}")

        # Dedicado (Hugo, 23/09): sai antes da checagem de área não atendida
        # (sem e-mail, sem rota compartilhada). Só some do lote deste ciclo.
        try:
            from dedicados import separar_dedicados
            servicos, _dedicados = separar_dedicados(servicos)
            _marcar_sumidos(destinos, selecionados, servicos, "dedicado")
        except Exception as e:
            logger.error(f"Falha ao separar pedidos dedicados (seguem no incremento normal): {e}")

        # Segurado (Hugo, 29/09): pedido de rota fraca adiado pra depois
        # desta data alvo não é encaixado -- senão o incremento desfaz a
        # decisão da roteirização. Só some do lote deste ciclo.
        from pedidos_segurados import separar_segurados
        servicos, _segurados = separar_segurados(servicos, data_alvo)
        _marcar_sumidos(destinos, selecionados, servicos, "segurado pra outra data (rota fraca)")

        # Retornando (editar rota enviada, 10/11): pedido no carro do motorista
        # nao e encaixado ate o galpao receber em /retornos.
        from pedidos_retornando import separar_retornando
        servicos, _retornando = separar_retornando(servicos)
        _marcar_sumidos(destinos, selecionados, servicos, "retornando no carro do motorista")

        # Dia da semana em que o cliente não recebe (Hugo, 27/11): realoca em vez de encaixar.
        try:
            from regras.complexidade_entrega import carregar_ajustes_manuais as _aj
            from realocar_dia_fechado import realocar_lote
            servicos, _realocacao = realocar_lote(servicos, data_alvo, _aj(), vuupt, modo_teste=modo_teste)
            _marcar_sumidos(destinos, selecionados, servicos, "cliente não recebe nesse dia (realocado)")
        except Exception as e:
            logger.error(f"Falha ao realocar clientes que não recebem no dia (seguem no incremento): {e}")

        # Área não atendida (pedido do Hugo, 02/08) -- diferente do
        # agendamento pendente, esse aviso é ÚNICO (não é rate-limitado
        # por dia) e pode surgir a qualquer hora, então notifica aqui
        # também (não só no job das 13h) pra quem aparecer novo.
        ids_area_nao_atendida = set()
        try:
            pendentes_area = identificar_area_nao_atendida(servicos, gmaps_key)
            ids_area_nao_atendida = {s["id"] for s, _tipo in pendentes_area}
            if pendentes_area:
                # Redirecionado só pro Hugo por enquanto (pedido dele, 20/08,
                # junto com a redução do raio da Grande SP pra 35km) -- quer
                # acompanhar manualmente antes de deixar ir direto pro cliente.
                resultado_area = notificar_area_nao_atendida(pendentes_area, config.get("email", {}),
                                                              modo_teste=modo_teste, forcar_destino=EMAIL_TESTE)
                logger.info(f"Notificação de área não atendida: {resultado_area}")
        except Exception as e:
            logger.error(f"Falha ao notificar área não atendida (não afeta o incremento): {e}")

        # Não aloca pedido que exige agendamento e está com ele em
        # branco/vencido sem resposta ainda (pedido do Hugo, 02/08:
        # "aguardar resposta do e-mail") -- criar_rotas_diarias.py já
        # cuida de notificar o remetente 1x/dia, aqui só filtramos.
        ids_pendentes_agendamento = set()
        try:
            caminho_agendamento = config.get("clientes_agendamento", {}).get("planilha", "")
            conjunto_agendamento = carregar_clientes_agendamento(caminho_agendamento)
            pendentes = identificar_pendentes(servicos, conjunto_agendamento, vuupt, tem_agendamento,
                                             buscar_confirmacao_fn=buscar_confirmacao)
            ids_pendentes_agendamento = {s["id"] for s in pendentes}
        except Exception as e:
            logger.error(f"Falha ao checar agendamento pendente (não afeta o incremento): {e}")

        # não_elegivel_data (agendamento com data futura) contado à parte
        # -- é o único filtro que ainda não tinha um "ids_..." próprio.
        # Rodada Cross (Hugo, 30/11): na seleção, a data AUTOMÁTICA do sistema (pedido que chegou
        # depois do corte das 14h ganha D+2) não segura o pedido -- ele entra na rota de data_alvo,
        # como já entrava pelo botão "Incrementar". Data do cliente/equipe e dia fixo de região
        # continuam valendo.
        def _data_segura(s: dict) -> bool:
            if elegivel_para_data(s, data_alvo):
                return False
            return not (so_codigos is not None and s.get("_data_automatica")
                        and not regra_dia_fixo_do_servico(s))

        ids_nao_elegivel_data = {s["id"] for s in servicos if _data_segura(s)}

        # Corte de 19h (pedido do Hugo, 10/09): pedido que chegou na VUUPT
        # depois de HORA_CORTE_PEDIDO do último dia útil anterior à data
        # alvo fica pro rascunho do dia seguinte -- ver chegou_dentro_do_corte.
        limite_corte = limite_corte_pedidos(data_alvo)
        ids_apos_corte = {s["id"] for s in servicos if not chegou_dentro_do_corte(s, data_alvo)}
        logger.info(f"Corte de chegada do pedido pra {data_alvo_br}: até {limite_corte.strftime('%d/%m/%Y %H:%M')} "
                    f"-- {len(ids_apos_corte)} pedido(s) chegaram depois e ficam pro rascunho seguinte"
                    + (f": {[s.get('code') for s in servicos if s['id'] in ids_apos_corte]}" if ids_apos_corte else "."))

        # BUG CORRIGIDO (06/08, achado no log real do Hugo -- "já em alguma
        # rota ativa: 197" sendo MAIOR que o total de 76 not_assigned, óbvio
        # sinal de erro): `ids_ja_em_alguma_rota` é o conjunto de TODOS os
        # serviços em TODAS as rotas ativas (pode ser bem maior que o total
        # not_assigned, a maioria nem faz parte dele) -- pra reportar
        # corretamente "quantos dos not_assigned atuais já estão em rota",
        # precisa da INTERSEÇÃO com os service_ids dos `servicos` de agora,
        # não o tamanho bruto do conjunto inteiro.
        ids_servicos_atuais = {s["id"] for s in servicos}
        ids_ja_em_rota_deste_lote = ids_ja_em_alguma_rota & ids_servicos_atuais

        novos = [
            s for s in servicos
            if s["id"] not in ids_ja_em_alguma_rota and s["id"] not in ids_nao_elegivel_data
            and s["id"] not in ids_pendentes_agendamento
            and s["id"] not in ids_area_nao_atendida
            and s["id"] not in ids_apos_corte
        ]

        # Rascunhos do lote ativo (Hugo, 05/10): o incremento também
        # encaixa pedido em rascunho ainda não confirmado. Pedido que já
        # está em parada de rascunho continua not_assigned na VUUPT, mas
        # não é "novo" -- senão iria pra uma rota enviada e ficaria
        # duplicado no rascunho.
        rascunhos_do_dia = rascunhos_rota.listar_rascunhos_do_dia(data_alvo)
        ids_em_rascunho = {p["service_id"] for r in rascunhos_do_dia for p in r["paradas"]}
        # Mudar data (regra 23, 22/12): rascunho vivo de OUTRO dia (hoje em diante) tambem segura o pedido
        ids_em_outro_dia = rascunhos_rota.service_ids_em_rascunho_vivo(date.today()) - ids_em_rascunho
        tem_rascunho_aberto = any(r.get("status") == rascunhos_rota.STATUS_RASCUNHO for r in rascunhos_do_dia)
        ja_em_rascunho = [s for s in novos if s["id"] in ids_em_rascunho]
        if ja_em_rascunho:
            logger.info(f"{len(ja_em_rascunho)} pedido(s) já estão em rascunho de {data_alvo_br} e ficam onde estão.")
        em_outro_dia = [s for s in novos if s["id"] in ids_em_outro_dia]
        if em_outro_dia:
            logger.info(f"{len(em_outro_dia)} pedido(s) já estão em rota de outro dia e ficam onde estão.")
        novos = [s for s in novos if s["id"] not in ids_em_rascunho and s["id"] not in ids_em_outro_dia]

        # Corte da noite (plano 1.2 do sistema novo, spec 5.4): pedido que o retrato da Stokki mostra
        # em espera (desde 09/11 so esse; separacao/conferencia entram) nao entra em rota nem em rascunho; vira `nao_aprontou` no freshhub
        # e volta ao pool da proxima rodada sozinho (continua not_assigned na Vuupt). So entre os NOVOS:
        # pedido que ja esta em rascunho continua not_assigned, mas o veredito dele e do envio do rascunho
        # (revisao 25/10: emitir aqui derrubaria o 'roteirizado' do novo todo dia).
        retrato_stokki, _ = prontidao_stokki.carregar_retrato_stokki()
        novos, nao_prontos = prontidao_stokki.separar_prontos(novos, retrato_stokki, chave="code")
        if nao_prontos:
            logger.info(f"{len(nao_prontos)} pedido(s) em espera na Stokki ficam fora do incremento: "
                        + ", ".join(f"{p.get('code')} ({p['situacao_stokki']})" for p in nao_prontos))
            try:
                eventos_freshhub.nao_aprontaram(
                    config, [{"codigo": p.get("code"), "service_id": p.get("id"),
                              "situacao_stokki": p["situacao_stokki"]} for p in nao_prontos],
                    contexto={"origem": "incremento", "data": data_alvo.isoformat()}, modo_teste=modo_teste)
            except Exception as e:  # noqa: BLE001 - sombra: nunca derruba o incremento
                logger.warning(f"eventos nao_aprontou nao enviados ao freshhub: {e}")

        # Trava de classificacao (26/12): CNPJ sem nivel nao entra em rota nem em rascunho; o grupo e avisado.
        sem_classificacao = []
        if novos:
            try:
                novos, sem_classificacao = trava_classificacao.separar(
                    novos, carregar_niveis(config.get("complexidade_entrega", {}).get("planilha", "")),
                    carregar_ajustes_manuais())
            except Exception as e:  # noqa: BLE001 - planilha fora do ar nao pode parar o incremento
                logger.error(f"Falha na trava de classificação (nada foi retido): {e}")
        if sem_classificacao:
            logger.warning(f"{len(sem_classificacao)} pedido(s) fora do incremento por cliente (CNPJ) sem "
                           f"classificação: {trava_classificacao.descrever(sem_classificacao)}")
            notificar_whatsapp.avisar_sem_classificacao(
                sem_classificacao, config, trava_classificacao.COMO_LIBERAR, modo_teste=modo_teste)

        # Destino/motivo de quem não é "novo" (o primeiro que casar vale): já em rota ou rascunho
        # não é pendência; o resto fica pendente com a causa.
        _marcar(destinos, selecionados, ids_ja_em_alguma_rota, _JA_EM_ROTA)
        _marcar(destinos, selecionados, ids_em_rascunho, _JA_EM_ROTA)
        _marcar(destinos, selecionados, ids_em_outro_dia, _JA_EM_ROTA)
        _marcar(destinos, selecionados, ids_nao_elegivel_data, "agendado pra outra data")
        _marcar(destinos, selecionados, ids_pendentes_agendamento, "aguardando confirmação de agendamento")
        _marcar(destinos, selecionados, ids_area_nao_atendida, "área não atendida")
        _marcar(destinos, selecionados, ids_apos_corte, f"chegou depois do corte das {HORA_CORTE_PEDIDO}h")
        _marcar(destinos, selecionados, [p["id"] for p in nao_prontos], "em espera na Stokki")
        _marcar(destinos, selecionados, [p["id"] for p in sem_classificacao], "cliente (CNPJ) sem classificação")

        # Detalhamento completo do que aconteceu com CADA pedido not_assigned
        # (pedido do Hugo, 06/08: "só 36 de 76 foram roteirizados, quero
        # entender o motivo") -- antes só logava o total elegível, sem
        # dizer POR QUE os outros ficaram de fora. Um pedido pode cair em
        # mais de uma categoria (ex: já em rota E com agendamento pendente)
        # -- a soma das categorias pode passar do total de excluídos por
        # causa disso, não é bug.
        excluidos = len(servicos) - len(novos)
        if excluidos:
            logger.info(
                f"{excluidos} pedido(s) not_assigned NÃO entraram nesse incremento -- motivos "
                f"(um pedido pode contar em mais de uma categoria): "
                f"já em alguma rota ativa: {len(ids_ja_em_rota_deste_lote)} | "
                f"agendamento com data futura: {len(ids_nao_elegivel_data)} | "
                f"aguardando confirmação de agendamento: {len(ids_pendentes_agendamento)} | "
                f"área não atendida/fora de SP: {len(ids_area_nao_atendida)} | "
                f"chegou depois do corte das {HORA_CORTE_PEDIDO}h: {len(ids_apos_corte)}."
            )
        logger.info(f"{len(novos)} pedido(s) novo(s) e elegível(is) pra alocar (de {len(servicos)} not_assigned no total, "
                   f"{len(ids_ja_em_rota_deste_lote)} já em alguma rota).")

        if not novos:
            detalhe = "Nenhum pedido novo pra alocar."
            if nao_prontos:
                detalhe += f" {len(nao_prontos)} ainda em espera na Stokki (fora do incremento, voltam ao pool)."
            if sem_classificacao:
                detalhe += (f" {len(sem_classificacao)} com cliente (CNPJ) sem classificação: "
                            f"{trava_classificacao.descrever(sem_classificacao)}.")
            resumo_etapas["Incremento de rotas"] = {"status": "ok", "detalhe": detalhe}
            return _montar_resultado(selecionados, destinos, None)

        prefixo_hoje = f"{PREFIXO_NOME_ROTA} - {data_alvo_br}"

        # Base pra ordenar rotas da mais LONGE pra mais PERTO (pedido
        # do Hugo, 03/08 -- padrão de sequenciamento). Se falhar, as
        # rotas seguem com a ordem que já tinham/proximidade original.
        coords_base = None
        try:
            coords_base = geocodificar(ENDERECO_BASE, gmaps_key)
        except Exception as e:
            logger.warning(f"Não consegui geocodificar a base pra ordenar as rotas: {e}")
        if coords_base:
            definir_coords_base(*coords_base)  # simulador de janelas/orçamento de horas

        rotas_hoje = [r for r in todas_rotas if r.get("name", "").startswith(prefixo_hoje)]

        # TRAVA DE ROTA CONFIRMADA (14/08, pedido do Hugo): desde que
        # criar_rotas_diarias.py passou a gerar rascunho em vez de
        # criar direto (13/08), o envio automático do rascunho pendente
        # (enviar_rascunhos_pendentes.py, rede de segurança da
        # sequência da noite) foi CANCELADO -- se ninguém confirmar o
        # rascunho em /planejamento até o incremento rodar, não existe
        # nenhuma rota "{prefixo_hoje}*" na VUUPT ainda. Antes, esse
        # caso caía direto na criação de rota nova do zero, duplicando
        # o que já estava desenhado no rascunho. Agora falha explícito
        # (status erro + e-mail de alerta) em vez de mascarar o
        # esquecimento com uma duplicidade silenciosa.
        # 05/10 (Hugo): com rascunho ainda aberto, os pedidos vão pra ele
        # (bloco dos órfãos, abaixo) -- só falha se não há nem rota
        # enviada nem rascunho.
        if not rotas_hoje and not tem_rascunho_aberto:
            raise RuntimeError(
                f"Nenhuma rota de hoje ('{prefixo_hoje}*') na VUUPT nem rascunho aberto de "
                f"{data_alvo_br} em /planejamento. {len(novos)} pedido(s) novo(s) "
                f"ficaram sem alocar; gere ou confirme o rascunho e rode o incremento de novo."
            )

        # TRAVA DE SEGURANÇA (06/08, pedido do Hugo -- crítico): motorista
        # reclamou de pedido aparecendo do nada numa rota que já estava
        # na rua. Ajustada 11/08 (também pedido do Hugo): rota de HOJE com
        # status "not_started", "assigned" ou "accepted" -- motorista ainda
        # não começou a rodar -- passa a ser candidata normalmente; só
        # continua bloqueada rota de hoje com status "started" (ou
        # qualquer outro não reconhecido) e QUALQUER rota de data passada,
        # não importa o status (ver STATUS_ROTA_HOJE_LIBERADOS e
        # _rota_e_de_hoje_ou_passada). Checa a data/status REAIS da API
        # (mais confiável que o nome, que é só texto de exibição).
        rotas_bloqueadas = [r for r in todas_rotas if _rota_e_de_hoje_ou_passada(r)]
        if rotas_bloqueadas:
            logger.warning(f"{len(rotas_bloqueadas)} rota(s) de hoje (em execução/status não liberado) ou "
                           f"passada(s) encontrada(s) e EXCLUÍDA(S) por segurança (nunca alocamos nelas): "
                           f"{[(r.get('name'), r.get('start_at'), r.get('status')) for r in rotas_bloqueadas]}")
        ids_bloqueados = {r["id"] for r in rotas_bloqueadas}
        rotas_hoje = [r for r in rotas_hoje if r["id"] not in ids_bloqueados]

        logger.info(f"{len(rotas_hoje)} rota(s) de hoje encontrada(s).")

        info_rotas = []
        todos_servicos_por_id: dict[int, dict] = {}
        for r in rotas_hoje:
            servicos_rota = _extrair_servicos_da_rota(r)
            for s in servicos_rota:
                todos_servicos_por_id[s["id"]] = s
            # Macro-região da rota (trava de macro, pedido do Hugo,
            # 12/08): a mais FREQUENTE entre as entregas (moda) -- rotas
            # criadas depois da trava são de macro única por construção;
            # a moda cobre rota antiga/manual eventualmente mista. Rota
            # sem serviço classificável: None (não restringe).
            macros_rota = [macro_regiao_do_servico(s, gmaps_key) for s in servicos_rota]
            macro_rota = Counter(macros_rota).most_common(1)[0][0] if macros_rota else None
            enderecos_rota = {s.get("address") for s in servicos_rota}
            caixas_rota = sum(extrair_volume_caixas(s) for s in servicos_rota)
            motorista_rota = motoristas_por_id.get(r.get("agent_id"))
            tipo_veiculo_rota, teto_caixas_rota = _veiculo_da_rota_existente(
                caixas_rota, len(enderecos_rota), getattr(motorista_rota, "tipo_veiculo", None))
            info_rotas.append({
                "id": r["id"], "nome": r["name"],
                "centroide": _centroide_rota(r, gmaps_key), "qtd": len(servicos_rota),
                "caixas": caixas_rota,
                # Endereços distintos + tipo de veículo grande já
                # classificado pra essa rota (regras/tipo_veiculo.py,
                # pedido do Hugo, 15/08) -- None pra rota comum de
                # última milha, mantém as travas de sempre (ver
                # _cabe_na_rota, abaixo). Rota que NASCEU classificada
                # (criar_rotas_diarias.py) continua respeitando o teto
                # do PRÓPRIO tipo ao receber pedido novo por hora, em
                # vez do teto genérico de 100 caixas/16 paradas.
                "enderecos": enderecos_rota,
                "tipo_veiculo": tipo_veiculo_rota,
                "teto_caixas": teto_caixas_rota,
                "service_ids": [s["id"] for s in servicos_rota],
                "agent_id": r.get("agent_id"),
                "vehicle_id": r.get("vehicle_id"),
                "macro": macro_rota,
                # Saída real da rota (rota da tarde sai ~14h, não 06h): a
                # janela do pedido novo é avaliada a partir dela.
                "hora_saida": _hora_saida_da_rota(r.get("start_at")),
            })

        ids_rotas_existentes_desde_inicio = {info["id"] for info in info_rotas}

        # Janela de horário do cliente (Hugo, 09/09): nível/horário de
        # atendimento do cadastro pros pedidos NOVOS (vêm com customer) e
        # a janela efetiva pra todos -- novos e os que já estão nas rotas
        # (esses vêm de include=services, sem customer: a janela deles sai
        # do agendamento confirmado no banco ou do scheduled_* da Vuupt).
        # Falha aqui não derruba o incremento: segue sem janela, como antes.
        try:
            caminho_niveis = config.get("complexidade_entrega", {}).get("planilha", "")
            mapa_niveis = carregar_niveis(caminho_niveis)
            mapa_horarios = carregar_horarios(caminho_niveis)
            ajustes_manuais = carregar_ajustes_manuais()
            for s in novos:
                cnpj_destino = (s.get("customer") or {}).get("code", "")
                s["_nivel_dificuldade"] = nivel_efetivo(cnpj_destino, mapa_niveis, ajustes_manuais)
                s["_horario_atendimento_inicio"], s["_horario_atendimento_fim"] = \
                    horario_efetivo(cnpj_destino, mapa_horarios, ajustes_manuais)
            _preparar_janelas(novos + list(todos_servicos_por_id.values()), config)
        except Exception as e:
            logger.warning(f"Falha ao preparar janelas de horário (incremento segue sem janela): {e}")

        def _servicos_da_rota_info(rota_info: dict) -> list[dict]:
            return [todos_servicos_por_id[sid] for sid in rota_info["service_ids"] if sid in todos_servicos_por_id]

        def _cabe_na_janela(rota_info: dict, pedido: dict) -> bool:
            """Rota candidata continua respeitando as janelas (dela e do
            pedido novo) em alguma sequência -- ver janela_viavel. Sem
            janela em ninguém: True sem custo."""
            candidato = _servicos_da_rota_info(rota_info) + [pedido]
            if not tem_janela(candidato):
                return True
            try:
                return janela_viavel(candidato, gmaps_key, hora_saida=rota_info.get("hora_saida"))
            except Exception as e:
                logger.warning(f"  Falha ao checar janela na rota '{rota_info['nome']}' (não bloqueia): {e}")
                return True

        alocados = 0
        rotas_afetadas: set[int] = set()
        orfaos = []

        for pedido in novos:
            coords_pedido = obter_coordenadas(pedido, gmaps_key)
            cx_pedido = extrair_volume_caixas(pedido)
            alocado_em_existente = False
            pular_pedido = False  # erro desconhecido -- não vira órfão, só pula (comportamento original)

            # Trava de Viagem (doc de alocação, item 3.5): se ESSE pedido
            # sozinho já é "Viagem" (fora da Grande SP), só pode entrar
            # numa rota existente cujo motorista atribuído aceite viagem
            # -- nunca transforma uma rota urbana em viagem sem a
            # permissão do motorista que já está nela. Rota sem motorista
            # atribuído ainda (agent_id=None) não bloqueia -- nenhuma
            # permissão está sendo violada nesse caso.
            pedido_eh_viagem = classificar_rota_viagem([pedido], gmaps_key)

            # Trava de MACRO-REGIÃO (pedido do Hugo, 12/08: "pedidos de
            # Sorocaba não se misturariam com pedidos de Barueri"):
            # pedido só entra em rota existente da MESMA macro-região
            # (Grande SP x cada região externa). A trava de distância de
            # 20km no centroide (abaixo) já barra a maioria dos casos,
            # mas não todos -- ex: rota só de Suzano (Vale do Paraíba)
            # tem centroide a ~14km de Itaquera, dentro do raio.
            pedido_macro = macro_regiao_do_servico(pedido, gmaps_key)

            # Trava de Zona (pedido do Hugo, 10/08): mesma lógica, mas
            # pra preferência de área dentro da Grande SP -- só se
            # aplica quando o pedido NÃO é viagem (zona não importa pra
            # motorista de viagem). Rota com motorista cuja zona não
            # bate com a do pedido é excluída das candidatas, igual à
            # trava de viagem acima.
            pedido_zona = None if pedido_eh_viagem else classificar_zona(pedido, gmaps_key)

            # APENAS_CARGA_SECA (Hugo, 23/09): rota de motorista marcado só
            # recebe pedido Seco DE CADASTRO do embarcador.
            marcar_tipo_carga(pedido, mapa_tipos_carga)
            pedido_seco_confirmado = carga_seca_confirmada(pedido)

            # Tenta a melhor rota candidata; se o VUUPT recusar por causa
            # do STATUS da rota (achado em produção, 06/08: rota "Cancelada"
            # ainda aparecia como candidata -- data óbvia, mas cancelada
            # por fora, ex: manualmente no VUUPT -- e o POST falhava com
            # 400 "A rota não pode ser alterada no status atual"), remove
            # SÓ essa rota específica da lista de candidatas e tenta de
            # novo com a próxima melhor, pro MESMO pedido -- não perde o
            # pedido por causa de 1 rota problemática, igual já fazemos
            # em criar_rotas_diarias.py pro caso de conflito de serviço.
            # Erro de QUALQUER OUTRO tipo (desconhecido) NÃO vira órfão --
            # só pula esse pedido nessa rodada (comportamento original,
            # mais seguro pra erro que não entendemos: fica not_assigned,
            # tenta de novo automaticamente na próxima hora).
            while True:
                # Duas listas separadas (achado em produção, 02/08: uma rota
                # criada pra um pedido SEM coordenada ficava com centroide=None
                # e nunca mais podia ser escolhida por NINGUÉM, nem pelo
                # caminho de reserva por espaço). O caminho de reserva (sem
                # coordenada do pedido) só precisa de ESPAÇO, não de
                # centroide -- então usa a lista mais ampla.
                candidatas_com_espaco = [
                    r for r in info_rotas
                    if _cabe_na_rota(r, cx_pedido, pedido.get("address"))
                    and (r["macro"] is None or r["macro"] == pedido_macro)
                    and _cabe_na_janela(r, pedido)
                    and (
                        not pedido_eh_viagem
                        or r["agent_id"] is None
                        or motoristas_por_id.get(r["agent_id"], None) is not None
                        and motoristas_por_id[r["agent_id"]].aceita_viagens
                    )
                    and (
                        pedido_zona is None
                        or r["agent_id"] is None
                        or motoristas_por_id.get(r["agent_id"], None) is not None
                        and pedido_zona in motoristas_por_id[r["agent_id"]].zonas_preferidas
                    )
                    and (
                        pedido_seco_confirmado
                        or r["agent_id"] is None
                        or not getattr(motoristas_por_id.get(r["agent_id"]), "apenas_carga_seca", False)
                    )
                ]
                candidatas_com_centroide = [r for r in candidatas_com_espaco if r["centroide"]]

                rota_escolhida = None
                if coords_pedido and candidatas_com_centroide:
                    # Trava de distância (achado em produção, 09/08: PS-36198,
                    # em Niterói-RJ, foi parar numa rota de São Paulo por ser
                    # "a mais próxima com espaço" -- sem limite absoluto, o
                    # centroide mais próximo pode ainda estar a centenas de
                    # km) -- só considera rota cujo centroide esteja a até
                    # DISTANCIA_MAXIMA_ROTA_KM do pedido; nenhuma dentro do
                    # raio -- vira órfão, igual pedido sem rota nenhuma perto.
                    # 16/10: rota comum também passa pelas travas de trajeto
                    # da montagem das 16h (distância até cada parada, km
                    # acumulado, 9h) -- antes só o centroide era conferido.
                    candidatas_no_raio = [
                        r for r in candidatas_com_centroide
                        if _distancia_km(*coords_pedido, *r["centroide"]) <= DISTANCIA_MAXIMA_ROTA_KM
                        and (r["tipo_veiculo"] is not None or pedido_cabe_no_trajeto(
                            pedido, _servicos_da_rota_info(r), gmaps_key,
                            distancia_maxima_km=DISTANCIA_MAXIMA_ROTA_KM,
                            distancia_maxima_viagem_km=DISTANCIA_MAXIMA_VIAGEM_KM,
                            km_acumulado_maximo=KM_ACUMULADO_MAXIMO_ROTA_KM,
                            km_acumulado_maximo_viagem=KM_ACUMULADO_MAXIMO_VIAGEM_KM,
                            eh_viagem_fn=lambda sub: classificar_rota_viagem(sub, gmaps_key),
                            base=coords_base))
                    ]
                    if candidatas_no_raio:
                        rota_escolhida = min(
                            candidatas_no_raio, key=lambda r: _distancia_km(*coords_pedido, *r["centroide"])
                        )
                elif not pedido_eh_viagem and candidatas_com_espaco:
                    # sem coordenada do pedido (ou nenhuma rota com centroide
                    # disponível) -- pega a rota com MENOS pedidos, último
                    # recurso ("mais espaço livre" = "menos entregas"; o teto de
                    # 15 pedidos já entrou em _cabe_na_rota). Pedido de
                    # VIAGEM nunca usa esse caminho (trava de macro-região,
                    # pedido do Hugo, 12/08): sem coordenada não dá pra
                    # verificar proximidade, mas a CIDADE já diz que ele é
                    # fora da Grande SP -- entrar na rota com menos pedidos
                    # misturaria Sorocaba com rota urbana. Vira órfão.
                    rota_escolhida = min(candidatas_com_espaco, key=lambda r: r["qtd"])

                if not rota_escolhida:
                    break  # nenhuma candidata restante -- vira órfão

                logger.info(f"  {pedido.get('code')} -> rota existente '{rota_escolhida['nome']}' "
                           f"({rota_escolhida['qtd']} pedido(s), {rota_escolhida['caixas']} cx)")

                if modo_teste:
                    alocado_em_existente = True
                    break

                if nucleo_pool.eh_sem_servico(pedido["id"]) and not _garantir_servico(pedido, vuupt, config):
                    pular_pedido = True
                    break

                try:
                    # position="optimize" EXIGE veículo atribuído na rota pra
                    # calcular a melhor posição (achado em produção, 06/08 --
                    # "Selecione um veículo para otimizar a rota", 400 em TODA
                    # tentativa) -- rotas aqui nunca têm veículo (atribuição
                    # manual, decisão do Hugo). "end" não exige isso; a ordem
                    # final não importa de qualquer forma, porque o bloco de
                    # resequenciamento logo abaixo reordena a rota inteira por
                    # distância da base depois de qualquer pedido novo.
                    adicionar_atividades(token, rota_escolhida["id"], [pedido["id"]], position="end")
                    alocado_em_existente = True
                    _registrar_roteirizado_incremento(config, pedido, rota_escolhida, data_alvo.isoformat(),
                                                      modo_teste=modo_teste)
                    break
                except Exception as e:
                    if PADRAO_ROTA_INVALIDA.search(str(e)):
                        logger.warning(f"  Rota '{rota_escolhida['nome']}' (id={rota_escolhida['id']}) não "
                                      f"pode mais receber pedido ({e}) -- removendo da lista de candidatas "
                                      f"e tentando outra rota pro mesmo pedido.")
                        info_rotas.remove(rota_escolhida)
                        continue
                    logger.error(f"  Falha ao adicionar {pedido.get('code')} na rota {rota_escolhida['id']}: {e}")
                    pular_pedido = True
                    break

            if alocado_em_existente:
                rota_escolhida["qtd"] += 1
                rota_escolhida["caixas"] += cx_pedido
                rota_escolhida["enderecos"].add(pedido.get("address"))
                rota_escolhida["service_ids"].append(pedido["id"])
                todos_servicos_por_id[pedido["id"]] = pedido
                rotas_afetadas.add(rota_escolhida["id"])
                alocados += 1
                destinos[pedido["id"]] = _EM_ROTA
            elif pular_pedido:
                continue  # erro desconhecido -- não tenta órfão, deixa not_assigned pra próxima rodada
            else:
                # Nenhuma rota existente com espaço/compatibilidade --
                # vira órfão. O incremento NUNCA cria rota nova (pedido
                # do Hugo, 18/08 -- antes agrupava os órfãos e criava
                # uma rota nova por região, mas isso vinha saindo
                # fragmentado demais: várias rotas pequenas, algumas
                # com só 1 pedido e sem motorista disponível pro
                # horário). Fica not_assigned; `criar_rotas_diarias.py`
                # recolhe no rascunho do dia seguinte.
                orfaos.append(pedido)

        # Sobra vai pros rascunhos ainda não confirmados (Hugo, 05/10):
        # mesma lógica do botão "Incrementar" do pool -- rascunho mais
        # próximo que comporte, com as mesmas travas.
        alocados_rascunho = 0
        orfaos_antes_do_rascunho = list(orfaos)
        if orfaos and tem_rascunho_aberto:
            from planejamento_rotas import incrementar_rascunhos_com_selecionados
            from mapa_util import carregar_remetentes_por_sender_id
            remetentes_por_id = carregar_remetentes_por_sender_id()
            try:
                res = incrementar_rascunhos_com_selecionados(
                    data_alvo, [rascunhos_rota._parada_de_servico(p, remetentes_por_id) for p in orfaos],
                    modo_teste=modo_teste)
                alocados_rascunho = len(res["alocados"])
                codigos_orfaos = set(res["orfaos"])
                orfaos = [p for p in orfaos if p.get("code", "") in codigos_orfaos]
            except Exception as e:
                logger.error(f"Falha ao encaixar pedidos nos rascunhos (ficam not_assigned): {e}")

        ids_orfaos = {p["id"] for p in orfaos}
        _marcar(destinos, selecionados, [p["id"] for p in orfaos_antes_do_rascunho if p["id"] not in ids_orfaos],
                _EM_RASCUNHO)
        _marcar(destinos, selecionados, ids_orfaos, "sem rota com espaço")

        if orfaos:
            logger.info(f"{len(orfaos)} pedido(s) sem correspondência em rota existente nem rascunho -- "
                       f"ficam not_assigned pro rascunho do dia seguinte: "
                       f"{[p.get('code') for p in orfaos]}")

        # Resequenciamento (pedido do Hugo, 03/08: rotas sempre da mais
        # LONGE pra mais PERTO da base) -- só nas rotas que JÁ
        # EXISTIAM antes desse run e ganharam pedido novo (rotas
        # criadas agora mesmo já nasceram na ordem certa, na etapa
        # acima -- reaplicar aqui seria desnecessário). Desde 09/09 usa
        # o MESMO ordenar_2opt do criador diário (vizinho mais próximo +
        # 2-opt/or-opt sem volta à base, Hugo 18/09, e janela de horário
        # quando algum pedido tem) em vez de resequenciar aqui sem
        # suporte a janela -- a rota incrementada volta a respeitar
        # as janelas que o rascunho do dia já respeitava.
        if not modo_teste and coords_base:
            for rota_info in info_rotas:
                if rota_info["id"] not in rotas_afetadas or rota_info["id"] not in ids_rotas_existentes_desde_inicio:
                    continue
                try:
                    servicos_da_rota = [
                        todos_servicos_por_id[sid] for sid in rota_info["service_ids"]
                        if sid in todos_servicos_por_id
                    ]
                    if len(servicos_da_rota) != len(rota_info["service_ids"]):
                        logger.warning(f"  Rota '{rota_info['nome']}': faltam dados de algum serviço pra "
                                      f"reordenar -- mantendo ordem atual.")
                        continue
                    ordenados = _ordenar_rota_incrementada(servicos_da_rota, coords_base, gmaps_key,
                                                           rota_info.get("hora_saida"))
                    ordem_ids = [s["id"] for s in ordenados]
                    if ordem_ids != rota_info["service_ids"]:
                        atualizar_rota(token, rota_info["id"], ordem_ids)
                        logger.info(f"  Rota '{rota_info['nome']}' reordenada (vizinho mais próximo + 2-opt/or-opt, sem volta à base).")
                except Exception as e:
                    logger.warning(f"  Falha ao reordenar a rota '{rota_info['nome']}' "
                                  f"(rota continua com a ordem atual): {e}")

        # Rota que ganhou pedido mudou de conteúdo: o romaneio preparado
        # antes ficou desatualizado -- regenera em segundo plano (Hugo,
        # 09/09). A data de cada rota é lida do start_at dela na VUUPT.
        if not modo_teste and rotas_afetadas:
            agendar_documentacao_varias(sorted(rotas_afetadas), None, motivo="rota incrementada")

        prefixo_teste = "[Teste] " if modo_teste else ""
        resumo_etapas["Incremento de rotas"] = {
            "status": "ok",
            "detalhe": f"{prefixo_teste}{alocados} pedido(s) alocado(s) em rota existente, "
                      f"{alocados_rascunho} em rascunho"
                      + (f", {len(nao_prontos)} ainda em espera na Stokki (fora do incremento, voltam ao pool)"
                         if nao_prontos else "")
                      + (f", {len(orfaos)} pedido(s) sem rota com espaço/compatibilidade hoje "
                         f"(ficam pro rascunho do dia seguinte)." if orfaos else "."),
        }

    except Exception as e:
        logger.exception(f"Erro no incremento de rotas: {e}")
        resumo_etapas["Incremento de rotas"] = {"status": "erro", "detalhe": str(e)}
        erro_incremento = str(e)

    aguardar_documentacao()

    duracao = time.time() - inicio
    logger.info(f"Incremento de rotas finalizado em {duracao:.1f}s.")

    try:
        notificar_execucao(resumo_etapas, duracao, modo_teste, config)
    except Exception as e:
        logger.warning(f"Falha ao notificar execução (não afeta o resultado): {e}")
    return _montar_resultado(selecionados, destinos, erro_incremento)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Aloca pedidos novos nas rotas do dia já criadas")
    parser.add_argument("--modo-teste", action="store_true",
                        help="Mostra o que seria alocado, sem chamar a API de verdade")
    parser.add_argument("--codigos", nargs="+", metavar="PS-N",
                        help="Só esses pedidos passam pelo incremento (o resto do pool não é tocado)")
    args = parser.parse_args()
    main(modo_teste=args.modo_teste,
         so_codigos={normalizar_codigo(c) for c in args.codigos} if args.codigos else None)

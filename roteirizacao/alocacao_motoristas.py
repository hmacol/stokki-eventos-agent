# -*- coding: utf-8 -*-
"""
roteirizacao/alocacao_motoristas.py

Classificação de rota (Grande SP x Viagem) e alocação equitativa de
motoristas por rota -- doc de origem:
DOC_EXECUCAO_CLAUDE_ALOCACAO_MOTORISTAS.md.

Reaproveita a infraestrutura já existente do módulo de roteirização em
vez de duplicar:
  - roteirizacao_dados.py: macro_regiao_do_servico (12/08 -- a mesma
    classificação Grande SP x região externa x Viagem que particiona as
    rotas por macro-região), com o mesmo cache de geocodificação já
    usado no resto do agrupamento de rotas.
"""
import logging
from datetime import date

from roteirizacao_dados import macro_regiao_do_servico, MACRO_GRANDE_SP, caixas_e_enderecos
from zonas_sp import classificar_rota_zona
from rodizio_sp import placa_restrita_no_dia, sublote_em_area_rodizio
from regras.disponibilidade_motoristas import confirmacao_exigida
from regras.preferencias_motoristas import MotoristaPreferencias
from regras.tipo_veiculo import classificar_tipo_veiculo_com_folga, veiculo_comporta
from regras.tipo_carga_embarcador import carga_seca_confirmada

logger = logging.getLogger(__name__)


def classificar_rota_viagem(sublote: list[dict], api_key: str | None = None) -> bool:
    """
    Retorna True se ao menos 1 entrega do sublote for "Viagem": cidade
    pertencente a uma das regiões EXTERNAS (Vale do Paraíba, Baixada
    Santista, Sorocaba, Campinas, Piracicaba) OU distância > 70km do
    centro de São Paulo -- delega pra macro_regiao_do_servico
    (roteirizacao_dados.py), a mesma classificação que particiona as
    rotas por macro-região. Barueri e ABCD (regiões de dia fixo DENTRO
    da Grande SP, adicionadas em 12/08) NÃO contam como Viagem --
    contavam por efeito colateral entre 12/08 e esta correção. Serviço
    sem cidade/coordenada reconhecível não conta como viagem por falta
    de dado (mesmo padrão seguro do resto do módulo).
    """
    return any(
        macro_regiao_do_servico(servico, api_key) != MACRO_GRANDE_SP
        for servico in sublote
    )


def selecionar_motorista_equitativo(
    sublote: list[dict],
    data_rota: date,
    motoristas: list[MotoristaPreferencias],
    contagem_alocacoes_dia: dict[int, int],
    api_key: str | None = None,
    ajustes_disponibilidade: dict[int, dict] | None = None,
    rotas_7d: dict[int, int] | None = None,
    rotas_30d: dict[int, int] | None = None,
    longas_7d: dict[int, int] | None = None,
    rota_longa: bool = False,
    folga_fiorino_cx: int = 0,
) -> "MotoristaPreferencias | None":
    """
    Seleciona o motorista elegível com a menor carga do dia (Least-
    Allocated Load Balancing) e, entre esses, o que rodou menos nos
    últimos dias -- sem preferência fixa entre motoristas.

    Filtro de elegibilidade: ativo, disponível no dia da semana de
    `data_rota`, com espaço em MAX_ROTAS_DIA, e:
      - se a rota for Viagem -- exige ACEITA_VIAGENS (motorista sem
        essa preferência NUNCA é considerado, mesmo sem nenhum outro
        elegível). Zona não importa pra rota de Viagem.
      - se a rota NÃO for Viagem -- exige que a ZONA predominante da
        rota (ver zonas_sp.py::classificar_rota_zona) esteja entre as
        ZONAS_PREFERIDAS do motorista, trava igualmente rígida (pedido
        do Hugo, 10/08). Rota sem zona reconhecível (dado insuficiente)
        não aplica essa trava -- mesmo padrão seguro do resto do módulo.
      - rodízio de placas de SP (pedido do Hugo, 11/08, ver
        rodizio_sp.py): se a rota tem pelo menos 1 parada dentro do
        Centro Expandido e `data_rota` é dia útil, motorista cuja placa
        está restrita nesse dia NUNCA é considerado pra essa rota --
        trava igualmente rígida, independente de Viagem/Zona. Motorista
        sem PLACA cadastrada não é afetado por essa trava.
      - veículo grande (pedido do Hugo, 15/08, ver regras/tipo_veiculo.py):
        se o sublote classifica como VAN/HR, VUC, 3/4 ou Truck (ver
        classificar_tipo_veiculo, a partir do volume/nº de endereços do
        próprio sublote -- mesma classificação usada no empacotamento,
        roteirizacao_dados.py::separar_pedidos_exclusivos), só motorista
        com TIPO_VEICULO cadastrado desse porte EXATO é elegível
        (veiculo_comporta -- desde 25/09, Hugo: Truck não serve rota
        VUC, e vice-versa). Motorista sem TIPO_VEICULO cadastrado nunca
        é elegível pra essa rota (dado ausente não deve virar
        elegibilidade "universal" pra veículo grande). Rota fora da
        faixa de veículo grande (classificação None) só aceita Fiorino
        ou motorista sem tipo -- veículo grande fica reservado pra
        carga do tamanho dele.

    `ajustes_disponibilidade` (pedido do Hugo, 16/08, ver
    regras/disponibilidade_motoristas.py): ajustes pontuais de
    disponibilidade pra `data_rota`, {agent_id: {"disponivel": bool,
    ...}} -- quando presente pra um motorista, SUBSTITUI o padrão
    semanal (DIAS_DISPONIVEIS) só pra essa data: disponivel=False
    bloqueia mesmo em dia do padrão, disponivel=True libera mesmo fora
    dele. Motorista sem ajuste nessa data segue 100% pelo padrão
    semanal, mesmo comportamento de sempre. `None` (default) preserva
    o comportamento anterior a essa feature.

    `contagem_alocacoes_dia` é lida mas NÃO é alterada aqui -- quem
    chama incrementa depois de confirmar que a rota foi criada de
    verdade (evita contar uma alocação que falhou na API).

    `rotas_7d`/`rotas_30d` (pedido do Hugo, 22/09): quantas rotas
    cada motorista fez nos últimos 7 e 30 dias (ver regras/
    prioridade_ofertas.py::contar_rotas_recentes). Sem elas, a escolha é
    a de antes de 22/09 -- menor carga do dia, desempate por agent_id.
    Como 28 dos 30 motoristas têm MAX_ROTAS_DIA=1, a carga do dia é
    quase sempre 0 pra todos, e o que decidia de fato era o agent_id:
    quem tinha id baixo rodava quase todo dia.

    `longas_7d` + `rota_longa` (Hugo, 22/09): rodízio das rotas
    pesadas -- quem pegou rota longa na semana não pega a próxima.
    `longas_7d` é quantas rotas acima do limiar cada um fez em 7 dias
    (contar_rotas_longas_recentes); `rota_longa` diz se a rota SENDO
    alocada é longa, e só nesse caso o critério pesa. Quem chama decide
    isso (estimar_tempo_rota > roteirizacao.rota_longa_horas) -- este
    módulo não estima tempo.

    `folga_fiorino_cx` (Hugo, 03/10): rota que recebeu pedido de rota
    fraca vai até 100 + folga caixas e continua sendo Fiorino (ver
    regras/tipo_veiculo.classificar_tipo_veiculo_com_folga). Padrão 0 =
    classificação de sempre.

    `posicao` (Hugo, 28/10 e 02/11): motorista FIXO elegível sempre vem
    antes de ESPORADICO elegível; dentro de cada grupo, a ordem acima.

    Tudo isto é ORDENAÇÃO, nunca filtro: nenhum motorista deixa de ser
    elegível por histórico, e nenhuma rota fica sem motorista por causa
    dessa ordem.

    Retorna None (com [ALERTA_ALOCACAO] no log) se não houver
    motorista elegível -- quem chama decide como seguir (rota sem
    motorista).
    """
    elegiveis, tipo_str, rodizio_str, veiculo_str = _elegibilidade_sublote(
        sublote, data_rota, motoristas, contagem_alocacoes_dia, api_key, ajustes_disponibilidade,
        folga_fiorino_cx=folga_fiorino_cx,
    )

    if not elegiveis:
        logger.warning(
            f"[ALERTA_ALOCACAO] Nenhum motorista elegível para rota tipo [{tipo_str}]{rodizio_str}{veiculo_str} em "
            f"{data_rota.isoformat()} -- rota será criada sem motorista."
        )
        return None

    # Ordem (Hugo, 22/09): carga do próprio dia primeiro -- não dar a 2ª
    # rota a alguém enquanto outro está zerado --, depois o rodízio de
    # rotas longas (só quando a rota é longa), depois quem rodou menos na
    # semana e no mês. agent_id deixou de ser o critério efetivo e virou
    # o último desempate, estável.
    rotas_7d = rotas_7d or {}
    rotas_30d = rotas_30d or {}
    longas_7d = longas_7d or {}
    # Fixo antes do esporádico (Hugo, 28/10 e 02/11): entre elegíveis, o
    # FIXO sempre vence; dentro do grupo vale a ordem acima, inalterada.
    elegiveis.sort(key=lambda m: (
        0 if m.posicao == "FIXO" else 1,
        contagem_alocacoes_dia.get(m.agent_id, 0),
        longas_7d.get(m.agent_id, 0) if rota_longa else 0,
        rotas_7d.get(m.agent_id, 0),
        rotas_30d.get(m.agent_id, 0),
        m.agent_id,
    ))
    return elegiveis[0]


def rota_so_carga_seca(sublote: list[dict]) -> bool:
    """True se TODOS os pedidos são Seco de cadastro (regras/
    tipo_carga_embarcador.carga_seca_confirmada). Quem monta o sublote
    precisa ter passado cada serviço por marcar_tipo_carga -- sem a
    marcação, a rota não conta como seca."""
    return bool(sublote) and all(carga_seca_confirmada(s) for s in sublote)


def _elegibilidade_sublote(
    sublote: list[dict],
    data_rota: date,
    motoristas: list[MotoristaPreferencias],
    contagem_alocacoes_dia: dict[int, int],
    api_key: str | None = None,
    ajustes_disponibilidade: dict[int, dict] | None = None,
    folga_fiorino_cx: int = 0,
    exigir_confirmacao: bool = True,
):
    """Filtro de elegibilidade compartilhado por selecionar_motorista_equitativo
    (escolhe 1) e contar_motoristas_elegiveis (só quer o tamanho, pra ordenar
    sublotes por escassez antes de alocar -- ver criar_rotas_diarias.py).
    Devolve (elegiveis, tipo_str, rodizio_str, veiculo_str), os 3 últimos já
    prontos pro log de [ALERTA_ALOCACAO] de quem chama."""
    eh_viagem = classificar_rota_viagem(sublote, api_key)
    zona = None if eh_viagem else classificar_rota_zona(sublote, api_key)
    dia_semana = data_rota.weekday()

    tipo_veiculo = classificar_tipo_veiculo_com_folga(*caixas_e_enderecos(sublote), folga_fiorino_cx=folga_fiorino_cx)
    tipo_veiculo_necessario = tipo_veiculo.codigo if tipo_veiculo else None

    # Rodízio de placas de SP: só vale a pena checar a área do sublote
    # 1 vez (não por motorista) se o dia da semana sequer tem alguma
    # restrição de dígito (segunda-sexta) -- sábado/domingo pula direto.
    rota_em_rodizio = dia_semana in (0, 1, 2, 3, 4) and sublote_em_area_rodizio(sublote, api_key)

    # APENAS_CARGA_SECA (Hugo, 23/09): motorista marcado só entra em rota
    # 100% seca DE CADASTRO -- embarcador sem tipo cadastrado não conta.
    so_seca = rota_so_carga_seca(sublote)

    # Confirmacao de presenca (Hugo, 07/12): com a chave ligada, quem nao
    # confirmou o dia seguinte fica de fora; sem linha na tabela = nao confirmou.
    exige_confirmacao = exigir_confirmacao and confirmacao_exigida(data_rota)

    def _disponivel_no_dia(m: MotoristaPreferencias) -> bool:
        ajuste = ajustes_disponibilidade.get(m.agent_id) if ajustes_disponibilidade else None
        if ajuste is not None:
            return ajuste["disponivel"]
        if exige_confirmacao:
            return False
        return dia_semana in m.dias_disponiveis

    elegiveis = [
        m for m in motoristas
        if m.ativo
        and _disponivel_no_dia(m)
        and contagem_alocacoes_dia.get(m.agent_id, 0) < m.max_rotas_dia
        and (m.aceita_viagens if eh_viagem else True)
        and (zona is None or zona in m.zonas_preferidas)
        and not (rota_em_rodizio and placa_restrita_no_dia(m.placa, dia_semana))
        and veiculo_comporta(m.tipo_veiculo, tipo_veiculo_necessario)
        and (so_seca or not m.apenas_carga_seca)
    ]

    tipo_str = "VIAGEM" if eh_viagem else f"Grande SP/{zona or 'zona desconhecida'}"
    rodizio_str = " [dentro do Centro Expandido -- rodízio pode ter reduzido os elegíveis]" if rota_em_rodizio else ""
    veiculo_str = f" [veículo grande: {tipo_veiculo_necessario}]" if tipo_veiculo_necessario else ""
    return elegiveis, tipo_str, rodizio_str, veiculo_str


def contar_motoristas_elegiveis(
    sublote: list[dict],
    data_rota: date,
    motoristas: list[MotoristaPreferencias],
    contagem_alocacoes_dia: dict[int, int],
    api_key: str | None = None,
    ajustes_disponibilidade: dict[int, dict] | None = None,
    folga_fiorino_cx: int = 0,
) -> int:
    """
    Quantos motoristas do catálogo estão elegíveis pra esse sublote agora
    (mesmos critérios de selecionar_motorista_equitativo, sem escolher nem
    logar nada) -- usado pra ordenar sublotes por escassez ANTES de alocar
    (pedido do Hugo, 20/08): sem isso, um motorista que atende várias zonas
    podia ser "gasto" numa rota pequena de zona flexível processada antes de
    uma rota grande de zona onde ele é um dos poucos elegíveis, deixando essa
    rota maior sem motorista só por ordem de processamento (aconteceu 20/08:
    Zona Sul só tinha 2 motoristas cadastrados; um deles foi alocado numa
    rota de Zona Oeste de 1 pedido antes de chegar na 2ª rota de Zona Sul do
    dia, com 14 pedidos, que ficou sem ninguém).
    """
    elegiveis, _, _, _ = _elegibilidade_sublote(
        sublote, data_rota, motoristas, contagem_alocacoes_dia, api_key, ajustes_disponibilidade,
        folga_fiorino_cx=folga_fiorino_cx,
    )
    return len(elegiveis)


def listar_motoristas_elegiveis(
    sublote: list[dict],
    data_rota: date,
    motoristas: list[MotoristaPreferencias],
    contagem_alocacoes_dia: dict[int, int],
    api_key: str | None = None,
    ajustes_disponibilidade: dict[int, dict] | None = None,
    folga_fiorino_cx: int = 0,
) -> list[MotoristaPreferencias]:
    """
    Lista completa de motoristas elegíveis pra esse sublote (mesmos
    critérios de selecionar_motorista_equitativo, sem escolher 1) --
    usado pelo marketplace de rotas (Hugo, 22/08): publicar uma rota
    pra escolha aberta precisa saber QUEM pode vê-la, não só quantos.

    Nao exige a confirmacao de presenca (Hugo, 27/12): quem nao confirmou
    recebe a oferta, e escolher a rota confirma (nucleo/escolha_oferta.py).
    "Indisponivel" marcado no dia continua de fora.
    """
    elegiveis, _, _, _ = _elegibilidade_sublote(
        sublote, data_rota, motoristas, contagem_alocacoes_dia, api_key, ajustes_disponibilidade,
        folga_fiorino_cx=folga_fiorino_cx, exigir_confirmacao=False,
    )
    return elegiveis

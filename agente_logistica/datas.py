# -*- coding: utf-8 -*-
"""
agente_logistica/datas.py

Grava a data devida de cada pedido-base na primeira vez que o agente o ve (a original nunca muda
depois), aplica os eventos que mudam a vigente e faz a correcao manual da equipe.
So escreve em agente_datas_devidas e agente_datas_historico; cada escrita faz commit.
"""
import sqlite3
from datetime import date, datetime, time, timedelta

from agente_logistica.banco import agora_txt
from agente_logistica.data_devida import DataDevida, Pedido, calcular
from regras.data_entrega import proximo_dia_de_rota

CLIENTE = "CLIENTE"   # causa


class ErroData(ValueError):
    pass


def _ler(conn: sqlite3.Connection, codigo_base: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM agente_datas_devidas WHERE codigo_base = ?", (codigo_base,)).fetchone()


def _calcular(fato: dict, corte: time) -> DataDevida:
    return calcular(Pedido(
        entrada_em=fato["entrada_em"], endereco=fato["endereco"], dias_cliente=fato["dias_cliente"], corte=corte,
        data_cliente=fato["data_cliente"], primeira_gravada=fato["primeira_gravada"],
        sem_data_motivo=fato["sem_data_motivo"], redespacho=fato["redespacho"]))


def _iso(data: date | None) -> str | None:
    return data.isoformat() if data else None


def _txt(momento: datetime | None) -> str | None:
    return agora_txt(momento) if momento else None


def _atualizar(conn: sqlite3.Connection, codigo_base: str, campos: dict, agora: datetime) -> None:
    """UPDATE so das colunas em `campos`, sem commit."""
    campos = {**campos, "atualizado_em": agora_txt(agora)}
    sets = ", ".join(f"{c} = :{c}" for c in campos)
    conn.execute(f"UPDATE agente_datas_devidas SET {sets} WHERE codigo_base = :codigo_base",
                 {**campos, "codigo_base": codigo_base})


def _registrar(conn: sqlite3.Connection, codigo_base: str, de: str | None, para: str, motivo: str,
               causa: str | None, por: str | None, observacao: str | None, agora: datetime) -> None:
    conn.execute(
        "INSERT INTO agente_datas_historico (codigo_base, de, para, motivo, causa, por, observacao, em) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (codigo_base, de, para, motivo, causa, por, observacao, agora_txt(agora)))


def garantir(conn: sqlite3.Connection, fato: dict, corte: time, agora: datetime,
             retroativa: bool = False) -> sqlite3.Row:
    """A linha do pedido, criada na primeira visao. Pedido que estava sem data e agora tem: preenche a
    original e a vigente uma vez (nao e mudanca, nao vai para o historico)."""
    base = fato["codigo_base"]
    linha = _ler(conn, base)
    if linha and linha["data_original"]:
        return linha
    devida = _calcular(fato, corte)
    if linha and not devida.data:
        return linha

    data = _iso(devida.data)
    campos = {
        "data_original": data, "data_vigente": data, "fonte": devida.fonte,
        "sem_data_motivo": devida.sem_data_motivo, "tipo_atendimento": devida.tipo_atendimento,
        "explicacao": devida.explicacao, "teto_estourado": int(devida.teto_estourado),
        "entrada_em": _txt(fato["entrada_em"]), "entrada_fonte": fato["entrada_fonte"],
        "data_cliente_vista": _iso(fato["data_cliente"]),
    }
    with conn:
        if linha:
            conn.execute("BEGIN IMMEDIATE")
            if not _ler(conn, base)["data_original"]:   # a equipe pode ter corrigido neste meio tempo
                _atualizar(conn, base, campos, agora)
        else:
            # O que ja existia na primeira visao entra como estado, nao como evento.
            campos |= {
                "codigo_base": base, "retroativa": int(retroativa),
                "insucesso_visto_em": _txt(fato["insucesso_em"]),
                "em_espera_desde": agora_txt(agora) if fato["em_espera"] else None,
                "pausado": int(fato["pausado"]), "alteracao_endereco_id": fato["alteracao_endereco_id"],
                "criado_em": agora_txt(agora), "atualizado_em": agora_txt(agora),
            }
            conn.execute(f"INSERT INTO agente_datas_devidas ({', '.join(campos)}) "
                         f"VALUES ({', '.join(':' + c for c in campos)})", campos)
    return _ler(conn, base)


def _eventos(linha: sqlite3.Row, fato: dict, corte: time, agora: datetime) -> tuple[dict, list[tuple]]:
    """Compara o fato com o estado guardado, sem escrever. Devolve (colunas que mudam,
    trocas de data [(de, para, motivo, causa, observacao)])."""
    campos: dict = {}
    trocas: list[tuple] = []
    vigente = linha["data_vigente"]

    def proximo(momento: datetime) -> str:
        return proximo_dia_de_rota(momento, fato["endereco"], fato["dias_cliente"], corte).isoformat()

    def trocar(nova: str, motivo: str, causa: str | None, observacao: str | None = None) -> None:
        nonlocal vigente
        if nova != vigente:
            trocas.append((vigente, nova, motivo, causa, observacao))
            vigente = campos["data_vigente"] = nova

    # Pedido sem data vigente nao recebe data por evento: so o estado anda.
    data_cliente = _iso(fato["data_cliente"])
    if data_cliente and data_cliente != linha["data_cliente_vista"]:
        campos["data_cliente_vista"] = data_cliente
        if vigente:
            trocar(data_cliente, "CLIENTE_INFORMOU", CLIENTE)

    insucesso = _txt(fato["insucesso_em"])   # mesmo formato do guardado: a ordem do texto e a do tempo
    if insucesso and insucesso > (linha["insucesso_visto_em"] or ""):
        campos["insucesso_visto_em"] = insucesso
        if vigente:
            trocar(max(vigente, proximo(fato["insucesso_em"])), "REENTREGA", None, fato["insucesso_motivo"])

    if fato["stokki_desconhecida"]:
        pass   # fora do retrato da Stokki e "nao sei", nao "liberado": a espera fica como estava
    elif fato["em_espera"] and not linha["em_espera_desde"]:
        campos["em_espera_desde"] = agora_txt(agora)
    elif not fato["em_espera"] and linha["em_espera_desde"]:
        campos["em_espera_desde"] = None
        if vigente:
            trocar(max(vigente, proximo(agora)), "LIBERADO_ESPERA", CLIENTE)

    if fato["pausado"] and not linha["pausado"]:
        campos["pausado"] = 1
    elif not fato["pausado"] and linha["pausado"]:
        campos["pausado"] = 0
        if vigente:
            trocar(max(vigente, proximo(fato["retomado_em"] or agora)), "RETOMADA_PAUSA", CLIENTE)

    if (fato["alteracao_endereco_id"] or 0) > (linha["alteracao_endereco_id"] or 0):
        campos["alteracao_endereco_id"] = fato["alteracao_endereco_id"]
        # A data que o cliente escolheu vale tambem no endereco novo, enquanto for ela a vigente.
        if vigente and vigente != data_cliente:
            # A regra inteira, como um pedido que entrou no momento da troca: so o proximo dia de rota
            # antecipava quem ja estava na Grande SP.
            nova = _calcular({**fato, "entrada_em": fato["alteracao_endereco_em"], "data_cliente": None,
                              "primeira_gravada": None}, corte).data
            if nova:   # endereco novo sem data (ex.: area nao atendida): a vigente fica como esta
                trocar(nova.isoformat(), "ENDERECO_ALTERADO", CLIENTE)

    return campos, trocas


def aplicar_eventos(conn: sqlite3.Connection, linha: sqlite3.Row, fato: dict, corte: time,
                    agora: datetime) -> sqlite3.Row:
    """Aplica o que mudou desde a ultima visao. Com o mesmo fato de novo, nada muda."""
    # So leitura quando nada muda: roda por pedido a cada 15 min e nao pode travar o banco.
    if not _eventos(linha, fato, corte, agora)[0]:
        return linha
    base = linha["codigo_base"]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        # Rele com a escrita reservada: a equipe pode ter corrigido a data depois que `linha` foi lida.
        campos, trocas = _eventos(_ler(conn, base), fato, corte, agora)
        if campos:
            _atualizar(conn, base, campos, agora)
        for de, para, motivo, causa, observacao in trocas:
            _registrar(conn, base, de, para, motivo, causa, None, observacao, agora)
    return _ler(conn, base)


def intervalo_aceito(hoje: date | None = None) -> tuple[date, date]:
    """(menor, maior) data que a correcao manual aceita: barra erro de digitacao, como o ano 0026."""
    hoje = hoje or datetime.now().date()
    return hoje - timedelta(days=60), hoje + timedelta(days=365)


def corrigir(conn: sqlite3.Connection, codigo_base: str, nova_data: date, motivo: str, por: str,
             agora: datetime | None = None) -> None:
    """Correcao da equipe: muda so a vigente (e a original, se o pedido ainda nao tinha data)."""
    motivo = (motivo or "").strip()
    if not motivo:
        raise ErroData("Informe o motivo da correção.")
    agora = agora or datetime.now()
    menor, maior = intervalo_aceito(agora.date())
    if not menor <= nova_data <= maior:
        raise ErroData(f"Data fora do intervalo aceito (de {menor:%d/%m/%Y} a {maior:%d/%m/%Y}).")
    nova = nova_data.isoformat()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        linha = _ler(conn, codigo_base)
        if linha is None:
            raise ErroData(f"Pedido {codigo_base} sem data devida registrada.")
        if conn.execute("SELECT 1 FROM agente_desfechos WHERE codigo_base = ?", (codigo_base,)).fetchone():
            raise ErroData(f"O pedido {codigo_base} já foi encerrado: a data devida não pode mais ser corrigida.")
        if nova == linha["data_vigente"]:
            return
        campos = {"data_vigente": nova}
        if not linha["data_original"]:
            campos["data_original"] = nova
        _atualizar(conn, codigo_base, campos, agora)
        _registrar(conn, codigo_base, linha["data_vigente"], nova, "CORRECAO_MANUAL", None, por, motivo, agora)


def historico(conn: sqlite3.Connection, codigo_base: str) -> list[dict]:
    """Trocas de data do pedido, da mais antiga para a mais nova."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM agente_datas_historico WHERE codigo_base = ? ORDER BY id", (codigo_base,))]

# -*- coding: utf-8 -*-
"""
assistente_casos.py

Consultas das telas /assistente/casos (27/12): os casos do assistente do WhatsApp e, em cada um, a
conversa, o que a equipe recebeu e o que ele consultou e decidiu. So le; traduz as siglas do banco
para o texto da tela; telefone nunca aparece como autor nem como nome.
"""
import re
import sqlite3
from datetime import datetime

from nucleo import casos_whatsapp as casos, grupos_embarcadores

SITUACOES = {"ABERTO": "Em aberto", "AGUARDANDO_EMBARCADOR": "Aguardando o embarcador",
             "AGUARDANDO_EQUIPE": "Aguardando a equipe", "ENCERRADO": "Encerrado"}
TIPOS = {"PARADA": "Parada com problema", "INTERNO": "Pergunta do motorista", "EMBARCADOR": "Demanda do embarcador"}
PAPEIS = {"MOTORISTA": "Motorista", "EMBARCADOR": "Embarcador", "EQUIPE": "Equipe", "OUTRO": "Outra pessoa",
          "ASSISTENTE": "Assistente"}
ORDENS = {"SEGUIR_SEM_ENTREGAR": "Seguir sem entregar", "RETORNAR_COM_MERCADORIA": "Voltar com a mercadoria",
          "ENTREGAR_PARCIAL": "Entregar parcial", "ENTREGAR_NA_PORTARIA": "Entregar na portaria",
          "VOLTAR_MAIS_TARDE": "Voltar mais tarde", "AGUARDAR": "Aguardar"}
BASES = {"PALAVRA_EMBARCADOR": "palavra do embarcador", "SEM_RESPOSTA": "embarcador sem resposta", "REGRA": "regra",
         "ORIENTACAO_EQUIPE": "orientação da equipe"}
FERRAMENTAS = {
    "consultar_motorista": "consultar o motorista", "consultar_rota": "consultar a rota",
    "consultar_pedido": "consultar o pedido", "consultar_ofertas": "consultar as ofertas",
    "consultar_despesas": "consultar as despesas", "enviar_ao_motorista": "falar com o motorista",
    "enviar_ao_embarcador": "falar com o embarcador", "dar_ordem_final": "dar a ordem final",
    "avisar_tratativas": "avisar a equipe", "abrir_demanda": "abrir demanda", "lembrar_em": "agendar lembrete",
    "encerrar_caso": "encerrar o caso"}
_DESTINOS = {"enviar_ao_motorista": "motorista", "dar_ordem_final": "motorista", "enviar_ao_embarcador": "embarcador"}
_RESPONSAVEIS = {"LOGISTICA": "a logística", "ATENDIMENTO": "o atendimento"}

# mencao, id do WhatsApp e qualquer sequencia de 8+ digitos, com os separadores que for
_TELEFONE = re.compile(r"@\d{8,}|\d{8,}@(?:c\.us|lid|g\.us)|\+?\(?\d(?:[\s().-]*\d){7,}")


def _nome(texto) -> str:
    """Autor, motorista, embarcador ou grupo, sem telefone; so numero vira "". O texto das conversas sai como foi
    escrito: a equipe ja o le no WhatsApp."""
    nome = _TELEFONE.sub("", str(texto or "")).strip(" -·()+")
    return nome if any(c.isalpha() for c in nome) else ""


def _quando(texto) -> str:
    """'2026-12-27 10:05:00' -> '27/12 10:05'."""
    try:
        return f"{datetime.fromisoformat(str(texto)):%d/%m %H:%M}"
    except ValueError:
        return ""


def _desfecho(texto) -> str:
    texto = str(texto or "")
    if texto == "SEM_NOVIDADE":
        return "Encerrado sem novidade"
    if re.fullmatch(r"[A-Z0-9_]+", texto):
        return texto.replace("_", " ").capitalize()
    return texto


def _linhas(conn, sql: str, params: tuple) -> list:
    """Tabela de vinculo ou de cadastro que ainda nao existe conta como vazia."""
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        return []


def _nomes(conn, caso: dict) -> dict:
    """grupo (de origem), motorista e embarcador do caso, pelo que os vinculos guardam."""
    grupo = motorista = ""
    vinculo = _linhas(conn, "SELECT bd_motorista_id, grupo_nome FROM motoristas_grupos_whatsapp WHERE grupo_id = ?",
                      (caso["grupo_id"],))
    if vinculo:
        grupo = vinculo[0][1]
        pessoa = _linhas(conn, "SELECT NOME_MOTORISTA FROM bd_motoristas WHERE id = ?", (vinculo[0][0],))
        motorista = pessoa[0][0] if pessoa else ""
    if not motorista and caso["agent_id"] is not None:
        pessoa = _linhas(conn, "SELECT NOME_MOTORISTA FROM bd_motoristas WHERE AGENT_ID_VUUPT = ? ORDER BY id",
                         (caso["agent_id"],))
        motorista = pessoa[0][0] if pessoa else ""
    vinculos = _linhas(conn, "SELECT sender_id, grupo_nome FROM embarcadores_grupos_whatsapp WHERE grupo_id = ? "
                             "ORDER BY sender_id", (caso["grupo_embarcador_id"] or caso["grupo_id"],))
    senders = [caso["sender_id"]] if caso["sender_id"] is not None else [v[0] for v in vinculos]
    try:
        nomes = [grupos_embarcadores.contato_do_embarcador(conn, s)["nome"] for s in senders]
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        nomes = []
    embarcador = ", ".join(dict.fromkeys(n for n in nomes if n)) or (vinculos[0][1] if vinculos else "")
    if not grupo and vinculos and caso["grupo_embarcador_id"] in (None, caso["grupo_id"]):   # a origem e o embarcador
        grupo = vinculos[0][1]
    return {"grupo": _nome(grupo) or "Grupo sem nome cadastrado", "motorista": _nome(motorista),
            "embarcador": _nome(embarcador)}


def _ficha(conn, caso: dict) -> dict:
    return {"id": caso["id"], **_nomes(conn, caso), "codigo": caso["codigo"] or "",
            "assunto": caso["assunto"], "tipo": TIPOS.get(caso["tipo"], caso["tipo"]),
            "situacao": SITUACOES.get(caso["situacao"], caso["situacao"]),
            "encerrado": caso["situacao"] == "ENCERRADO", "desfecho": _desfecho(caso["desfecho"]),
            "sombra": bool(caso["simulado"]), "aberto_em": _quando(caso["aberto_em"]),
            "encerrado_em": _quando(caso["encerrado_em"]), "equipe_assumiu": bool(caso["equipe_assumiu"])}


def listar(conn, *, situacao: str = "", dia: str = "", limite: int = 200) -> list[dict]:
    """Casos do mais novo para o mais antigo. situacao: "abertos" (nao encerrados), uma das SITUACOES ou
    "" (todas); dia ("2026-12-27"): abertos ou com novidade nele."""
    casos.garantir_tabelas(conn)
    filtros, params = [], []
    if situacao == "abertos":
        filtros.append("situacao != 'ENCERRADO'")
    elif situacao:
        filtros.append("situacao = ?")
        params.append(situacao)
    if dia:
        filtros.append("(substr(aberto_em, 1, 10) = ? OR substr(atualizado_em, 1, 10) = ?)")
        params += [dia, dia]
    onde = f"WHERE {' AND '.join(filtros)} " if filtros else ""
    cur = conn.execute(f"SELECT * FROM assistente_casos {onde}ORDER BY aberto_em DESC, id DESC LIMIT ?",
                       (*params, limite))
    colunas = [c[0] for c in cur.description]
    return [_ficha(conn, dict(zip(colunas, linha))) for linha in cur.fetchall()]


def _decisao(dados: dict) -> str:
    """'Seguir sem entregar, com base em: embarcador sem resposta ("...")'."""
    ordem = ORDENS.get(dados.get("ordem"), "")
    if not ordem:
        return ""
    base = BASES.get(dados.get("base"), "")
    if dados.get("base") == "REGRA" and dados.get("regra", -1) >= 0:
        base = f"regra {dados['regra']}"
    citacao = f" (\"{dados['citacao']}\")" if dados.get("citacao") else ""
    return ordem + (f", com base em: {base}{citacao}" if base else "")


def _consulta(dados: dict) -> str:
    nome, entrada = dados.get("ferramenta"), dados.get("entrada") or {}
    if nome == "consultar_pedido":
        return f"Consultou o pedido {entrada.get('codigo', '')}"
    if nome == "consultar_rota":
        return f"Consultou a rota de {'amanhã' if entrada.get('dia') == 'AMANHA' else 'hoje'}"
    return {"consultar_motorista": "Consultou os dados do motorista", "consultar_ofertas": "Consultou as ofertas de rota",
            "consultar_despesas": "Consultou as despesas"}.get(nome, "Fez uma consulta")


def _bastidor(tipo: str, dados: dict, texto: str) -> tuple[str, str, str]:
    """(titulo, texto, extra) de um evento que nao e mensagem."""
    ferramenta = dados.get("ferramenta")
    if tipo == "CONSULTA":
        return _consulta(dados), "", ""
    if tipo == "GATILHO":
        return "Por que foi chamado", texto, ""
    if tipo == "POSSIVEL_RESPOSTA":
        return "Leitura do grupo com buraco: pode haver resposta não lida", texto, ""
    if tipo == "NOTA":
        return "Explicou", texto, ""
    if tipo == "ERRO":
        return f"Erro ao {FERRAMENTAS.get(ferramenta, 'trabalhar no caso')}", texto, ""
    if tipo == "RECUSA":
        tentou = FERRAMENTAS.get(ferramenta, "")
        extra = [f"Tentou {tentou}" if tentou else "", _decisao(dados)]
        tentado = next((dados[c] for c in ("texto", "titulo", "desfecho", "tentado") if dados.get(c)), "")
        return f"Recusada: {texto}", tentado, ". ".join(e for e in extra if e)
    sombra = dados.get("simulado")
    if ferramenta == "dar_ordem_final":
        return f"Decidiu: {_decisao(dados)}", "", ""
    if ferramenta == "lembrar_em":
        return f"Agendou lembrete em {dados.get('minutos', '?')} min", texto, ""
    if ferramenta == "abrir_demanda":
        if sombra:
            return "Abriria uma demanda (não aberta, sombra)", texto, dados.get("descricao") or ""
        titulo = "Demanda já existente" if dados.get("ja_existia") else "Abriu demanda"
        return f"{titulo} nº {dados.get('demanda_id', '?')}", texto, dados.get("descricao") or ""
    if ferramenta == "encerrar_caso":
        return "Encerrou o caso", _desfecho(texto), ""
    return "Fez uma ação", texto, ""


def detalhe(conn, caso_id: int) -> dict | None:
    """Caso + eventos separados nos tres blocos da tela; None se nao existe."""
    caso = casos.obter(conn, caso_id)
    if caso is None:
        return None
    conversa, equipe, bastidores = [], [], []
    for e in casos.eventos(conn, caso_id):
        dados, texto, hora = e["dados"], e["texto"] or "", _quando(e["quando"])
        ferramenta, sombra = dados.get("ferramenta"), bool(dados.get("simulado"))
        if e["tipo"] == "MENSAGEM":
            papel, autor = PAPEIS.get(e["papel"], "Outra pessoa"), _nome(e["autor"])
            quem = f"{autor} · {papel}" if autor and autor != papel else papel
            if dados.get("possivel_resposta") or dados.get("varios_casos"):   # nao se sabe de qual pedido e
                quem += " · não serve de base para ordem"
            conversa.append({"hora": hora, "quem": quem,
                             "texto": texto or "[sem texto: áudio, foto ou arquivo]",
                             "nosso": e["papel"] == "ASSISTENTE", "sombra": False})
            continue
        if e["tipo"] == "ACAO" and ferramenta in _DESTINOS:
            conversa.append({"hora": hora, "quem": f"Assistente, para o {_DESTINOS[ferramenta]}", "texto": texto,
                             "nosso": True, "sombra": sombra})
            if ferramenta != "dar_ordem_final":   # a ordem tambem entra nos bastidores, com a base
                continue
        if e["tipo"] == "ACAO" and ferramenta == "avisar_tratativas":
            tipo = "Pergunta" if dados.get("tipo") == "PERGUNTAR" else "Informe"
            para = _RESPONSAVEIS.get(dados.get("responsavel"), "a equipe")
            equipe.append({"hora": hora, "titulo": f"{tipo} para {para}", "texto": texto, "sombra": sombra})
            continue
        titulo, corpo, extra = _bastidor(e["tipo"], dados, texto)
        bastidores.append({"hora": hora, "titulo": titulo, "texto": corpo, "extra": extra,
                           "alerta": e["tipo"] in ("RECUSA", "ERRO")})
    return {"caso": _ficha(conn, caso), "conversa": conversa, "equipe": equipe, "bastidores": bastidores}

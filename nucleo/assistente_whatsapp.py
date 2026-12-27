# -*- coding: utf-8 -*-
"""
assistente_whatsapp.py

Assistente de WhatsApp (Hugo, 25/12/2026): o que fazer com as mensagens novas de um grupo
de motorista e de um grupo de embarcador. A IA so devolve a ficha
(nucleo/interprete_whatsapp.py); quem decide sao as regras daqui, e os textos sao fixos. O
acionamento e o mesmo do botao do app (assistente_motorista.acionar_espera). O cursor de
leitura e de quem chama (rodar): cada mensagem recebida fica registrada em ouvidos_mensagens, o
que impede tratar duas vezes.

Rede (interprete, janela, avisar, avisar_logistica) sempre fora de transacao. Log sem texto de mensagem e
sem telefone.

Timer a cada minuto (infra/stokki-assistente-whatsapp.*):
    venv/bin/python nucleo/assistente_whatsapp.py
    venv/bin/python nucleo/assistente_whatsapp.py --modo-teste   # so conta as mensagens novas
"""
import argparse
import hashlib
import logging
import re
import sys
import threading
import traceback
from collections import Counter
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

import chamados as ch  # noqa: E402  (portal_cliente/chamados.py)
import chaves_sistema  # noqa: E402
import notificar_whatsapp  # noqa: E402
from nucleo import assistente_motorista, banco, espera_cliente as ec, grupos_embarcadores as ge  # noqa: E402
from nucleo import espera_cliente_avisos as av  # noqa: E402
from nucleo import interprete_whatsapp, ouvidos_whatsapp as ouvidos  # noqa: E402
from nucleo.espera_cliente_rotina import _esperar_segundo_plano  # noqa: E402

logger = logging.getLogger("nucleo.assistente_whatsapp")

MIN_CONTEXTO = 10
MIN_RESPOSTA_PARADA = 5
MIN_ENTRE_AUDIOS = 60

TEXTO_AUDIO = "Não consigo ouvir áudio. Escreva aqui ou use Ajuda no app."
TEXTO_LOGISTICA = "Passei para a logística. Eles falam com você por aqui ou pelo app."
TEXTO_SEM_PARADA_NO_CHAMADO = "O motorista pediu ajuda pelo WhatsApp e não disse qual pedido."
TEXTO_PASSEI_LOGISTICA_CLIENTE = "Passei para a logística."
TEXTO_NAO_TEXTO_CLIENTE = "Não consigo ouvir áudio nem abrir imagem por aqui. Pode responder por texto?"

# titulos das mensagens ao grupo da logistica sobre o que o embarcador escreveu
_TITULO_NAO_INTERPRETADA = "📝 *Mensagem do embarcador não interpretada*"
_TITULO_APOS_DECISAO = "📝 *Embarcador escreveu depois da decisão*"
_TITULO_DESCONHECIDO = "📝 *Mensagem de remetente não identificado no grupo do embarcador*"
_TITULO_AMBIGUA = "📝 *Resposta do embarcador sem dizer qual acionamento*"
_TITULO_NAO_REGISTRADA = "📝 *Resposta do embarcador não registrada*"
_TITULO_AVISO_FALHOU = "🚨 *Decisão do embarcador registrada, mas o aviso falhou*"

# marca no registro qual audio teve resposta: so ele conta para o intervalo
_AUDIO_RESPONDIDO = "áudio: pedi para escrever"
_COM_A_LOGISTICA = (ch.STATUS_NA_FILA, ch.STATUS_EM_ATENDIMENTO, ch.STATUS_AGUARDANDO_FL)


def texto_qual_parada(paradas: list[dict]) -> str:
    linhas = [f"{n}. {assistente_motorista.codigo_base(p.get('codigo'))} · {p.get('destinatario_nome') or ''}"
              for n, p in enumerate(paradas, 1)]
    return "Sobre qual pedido? Responda com o número:\n" + "\n".join(linhas)


def _avisar_logistica(conn, chamado: dict, config: dict, novo: bool = False) -> None:
    """O mesmo e-mail do chat do app (a funcao de chamados_motorista e interna as rotas)."""
    msgs = [m for m in ch.mensagens(conn, chamado["id"]) if m["origem"] == ch.ORIGEM_CLIENTE]
    if msgs:
        ch.em_segundo_plano(ch.email_para_atendimento, chamado, msgs[-1], config, novo=novo)


def tratar_motorista(conn, grupo: dict, novas: list[dict], config: dict, agora: datetime, *,
                     interprete=interprete_whatsapp.interpretar_motorista,
                     avisar=notificar_whatsapp.avisar_assistente,
                     janela=ouvidos.ler_janela,
                     acionar=assistente_motorista.acionar_espera,
                     avisar_logistica=_avisar_logistica) -> dict:
    """Mensagens novas de UM grupo de motorista (item de ouvidos.grupos_de_motoristas).
    Devolve {tratamento: quantas}. Chamar tambem sem mensagem nova: e o que vence a pergunta
    "qual parada?" sem resposta."""
    t = _Turno(conn, grupo, config, agora, avisar, acionar, interprete, janela, avisar_logistica)
    textos = []
    for msg in sorted(novas, key=lambda m: m["quando"]):
        if ouvidos.ja_tratada(conn, msg["wa_id"]):
            continue
        if ouvidos.eh_da_equipe(msg["de"], config):
            t.registrar(msg, "EQUIPE", "EQUIPE", "mensagem da equipe")
        elif not msg["de"]:   # '@lid' que nao resolveu: pode ser o proprio motorista
            t.registrar(msg, "OUTRO", "REMETENTE_SEM_TELEFONE", "não deu para saber o telefone de quem escreveu")
        elif not ouvidos.eh_do_motorista(msg["de"], grupo):
            t.registrar(msg, "OUTRO", "IGNORADA_REMETENTE", "quem escreveu não é o motorista do grupo")
        elif msg["tipo"] == "audio":
            t.audio(msg)
        elif msg["tipo"] == "texto" and msg["texto"].strip():
            textos.append(msg)
        else:
            t.registrar(msg, "MOTORISTA", "SEM_TEXTO", "mensagem sem texto")

    resultado = t.decidir(textos)
    if resultado:
        tratamento, motivo, espera_id = resultado
        for msg in textos:
            t.registrar(msg, "MOTORISTA", tratamento, motivo, espera_id=espera_id,
                        guardar_texto=tratamento == "ABRIU")
        if not textos:   # pergunta vencida sem mensagem nova
            t.contagem[tratamento] += 1
    return dict(t.contagem)


def _numero_escolhido(textos: list[dict], pendente: dict) -> int | None:
    """Id da parada cujo numero o motorista mandou dentro do prazo."""
    limite = pendente["perguntado_em"] + timedelta(minutes=MIN_RESPOSTA_PARADA)
    for msg in textos:
        achado = re.fullmatch(r"\s*(\d{1,2})\s*[.)]?\s*", msg["texto"])
        if achado and msg["quando"] <= limite and 1 <= int(achado[1]) <= len(pendente["paradas"]):
            return pendente["paradas"][int(achado[1]) - 1]
    return None


def _paradas_abertas(conn, rota_id: int) -> list[dict]:
    linhas = conn.execute("SELECT * FROM nucleo_paradas WHERE rota_id = ? ORDER BY ordem, id", (rota_id,))
    return [dict(p) for p in linhas if ec.parada_em_aberto(p)]


class _Turno:
    """Uma rodada de um grupo. Os metodos de decisao devolvem (tratamento, motivo, espera_id)."""

    def __init__(self, conn, grupo, config, agora, avisar, acionar, interprete, janela, avisar_logistica):
        self.conn, self.grupo, self.config, self.agora = conn, grupo, config, agora
        self._avisar, self._acionar, self._interprete, self._janela = avisar, acionar, interprete, janela
        self._avisar_logistica = avisar_logistica
        self.contagem = Counter()
        self.novas: list[dict] = []
        self.da_pendencia = False   # a rodada resolve ou vence uma pergunta "qual parada?"
        self._contexto: list[str] | None = None

    def registrar(self, msg: dict, papel: str, tratamento: str, motivo: str, **kw) -> None:
        ouvidos.registrar(self.conn, msg, papel, tratamento, motivo, **kw)
        self.contagem[tratamento] += 1
        logger.info("rota %s: mensagem tratada como %s (%s)", self.grupo["rota_id"], tratamento, motivo)

    def avisar(self, assinatura: str, texto: str) -> str:
        situacao = self._avisar(assinatura, self.grupo["grupo_id"], self.grupo["grupo_nome"], texto, self.config)
        logger.info("rota %s: aviso %s: %s", self.grupo["rota_id"], assinatura.split(":")[0], situacao)
        return situacao

    def audio(self, msg: dict) -> None:
        desde = ec._txt(msg["quando"] - timedelta(minutes=MIN_ENTRE_AUDIOS))
        if self.conn.execute("SELECT 1 FROM ouvidos_mensagens WHERE grupo_id = ? AND tratamento = 'AUDIO' "
                             "AND motivo = ? AND quando > ?",
                             (self.grupo["grupo_id"], _AUDIO_RESPONDIDO, desde)).fetchone():
            motivo = "áudio: já pedi para escrever há menos de 1 hora"
        else:
            situacao = self.avisar(f"audio:{self.grupo['grupo_id']}:{self.agora:%Y%m%d%H}", TEXTO_AUDIO)
            motivo = _AUDIO_RESPONDIDO if situacao == "enviado" else f"áudio: o pedido para escrever não saiu ({situacao})"
        self.registrar(msg, "MOTORISTA", "AUDIO", motivo)

    def decidir(self, textos: list[dict]) -> tuple | None:
        gid = self.grupo["grupo_id"]
        self.novas = textos
        pendente = ouvidos.pergunta_pendente(self.conn, gid)
        if pendente and pendente["rota_id"] != self.grupo["rota_id"]:
            ouvidos.apagar_pergunta(self.conn, gid)
            pendente = None
        if pendente:
            parada_id = _numero_escolhido(textos, pendente)
            if parada_id is not None:
                self.da_pendencia = True
                parada = assistente_motorista.parada_do_motorista(self.conn, parada_id, self.grupo["agent_id"])
                resultado = (self.encaminhar(parada, pendente["motivo"], pendente["pergunta"]) if parada
                             else self.para_logistica(None, "a parada escolhida não está mais na rota"))
                ouvidos.apagar_pergunta(self.conn, gid)
                return resultado
            if self.agora - pendente["perguntado_em"] > timedelta(minutes=MIN_RESPOSTA_PARADA):
                self.da_pendencia = True
                resultado = self.para_logistica(None, "não disse qual pedido", pergunta=pendente["pergunta"])
                ouvidos.apagar_pergunta(self.conn, gid)
                return resultado
        if not textos:
            return None

        paradas = _paradas_abertas(self.conn, self.grupo["rota_id"])
        try:
            ficha = self._interprete(self.contexto(), paradas, self.config)
        except interprete_whatsapp.ErroInterprete as erro:
            logger.warning("rota %s: %s", self.grupo["rota_id"], erro)
            self.da_pendencia = bool(pendente)
            resultado = self.para_logistica(None, "a IA não conseguiu interpretar", tratamento="FALHA_IA")
            if pendente:   # ja esta com a logistica: a pergunta nao vence depois
                ouvidos.apagar_pergunta(self.conn, gid)
            return resultado
        if not ficha["ajuda"]:
            return "NAO_E_AJUDA", "não é pedido de ajuda", None
        parada = next((p for p in paradas if p["id"] == ficha["parada_id"]), None)
        # "qual pedido?" so quando vai acionar; o resto vai pra logistica mesmo sem parada
        if not parada and not self.nao_aciona(ficha["motivo"], ficha["pergunta"]):
            if pendente:
                return "PERGUNTOU_PARADA", "ainda sem saber a parada; a pergunta já foi feita", None
            if not paradas:
                return self.para_logistica(None, "a rota não tem parada em aberto")
            ouvidos.guardar_pergunta(self.conn, gid, self.grupo["agent_id"], self.grupo["rota_id"],
                                     [p["id"] for p in paradas], ficha["motivo"], ficha["pergunta"], self.agora)
            self.avisar(f"parada:{gid}:{self.agora:%H%M}", texto_qual_parada(paradas))
            return "PERGUNTOU_PARADA", "não deu para saber a parada", None
        self.da_pendencia = bool(pendente)
        resultado = self.encaminhar(parada, ficha["motivo"], ficha["pergunta"])
        if pendente:
            ouvidos.apagar_pergunta(self.conn, gid)
        return resultado

    def contexto(self) -> list[str]:
        """Textos do motorista nos ultimos MIN_CONTEXTO minutos mais os novos, da mais antiga
        pra mais nova, sem o que foi escrito ate a ultima mensagem de um acionamento ja encerrado (a IA
        reabriria o assunto). Sem a janela (gateway falhou), so os novos. Le o gateway uma vez por rodada."""
        if self._contexto is not None:
            return self._contexto
        lidas = self._janela(self.conn, self.config.get("whatsapp_notificacoes") or {}, self.grupo["grupo_id"],
                             self.agora - timedelta(minutes=MIN_CONTEXTO))
        resolvido = ouvidos.resolvido_ate(self.conn, self.grupo["grupo_id"])
        por_id = {m["wa_id"]: m for m in lidas or []
                  if m["tipo"] == "texto" and ouvidos.eh_do_motorista(m["de"], self.grupo)
                  and ec._txt(m["quando"]) > resolvido}
        por_id.update((m["wa_id"], m) for m in self.novas)
        self._contexto = [m["texto"] for m in sorted(por_id.values(), key=lambda m: m["quando"])]
        return self._contexto

    def chamado(self, parada: dict | None) -> dict:
        """Chamado aberto do motorista para a parada (mesma consulta de chamados_motorista), ou
        um novo. Grava nele o relato do motorista: o contexto inteiro no chamado criado agora ou
        na rodada de uma pergunta pendente; no reutilizado, so o texto novo (nao duplica)."""
        motorista = self.grupo["motorista"]
        parada_id = parada["id"] if parada else None
        aberto = self.conn.execute(
            "SELECT id FROM portal_chamados WHERE tipo = ? AND motorista_cpf = ? AND parada_id IS ? "
            "AND status != ? ORDER BY id DESC LIMIT 1",
            (ch.TIPO_MOTORISTA, motorista["cpf"], parada_id, ch.STATUS_RESOLVIDO)).fetchone()
        if aberto:
            chamado = ch.buscar_chamado(self.conn, aberto[0])
        else:
            chamado = ch.criar_chamado(
                self.conn, {"tipo": ch.TIPO_MOTORISTA, "cpf": motorista["cpf"], "nome": motorista.get("nome"),
                            "agent_id": self.grupo["agent_id"], "rota_id": self.grupo["rota_id"]},
                origem="whatsapp", status=ch.STATUS_COM_ASSISTENTE, assunto="Ajuda pelo WhatsApp",
                pedido_ref=assistente_motorista.codigo_base(parada.get("codigo")) if parada else "")
            if parada:
                ch.atualizar_chamado(self.conn, chamado["id"], parada_id=parada_id)
        textos = self.contexto() if not aberto or self.da_pendencia else [m["texto"] for m in self.novas]
        if textos:
            ch.adicionar_mensagem(self.conn, chamado, ch.ORIGEM_CLIENTE, motorista.get("nome") or "Motorista",
                                  "\n".join(textos))
        return ch.buscar_chamado(self.conn, chamado["id"])

    @staticmethod
    def nao_aciona(motivo: str, pergunta: str) -> str:
        """Por que o caso vai direto pra logistica, ou "" quando aciona o embarcador."""
        if not ec.MOTIVOS[motivo]["aciona"]:
            return f"o motivo \"{ec.MOTIVOS[motivo]['rotulo']}\" não aciona o embarcador"
        if motivo == "duvida" and pergunta == interprete_whatsapp.PERGUNTA_NEUTRA:
            return "a pergunta não pode ir ao cliente como o motorista escreveu"
        return ""

    def encaminhar(self, parada: dict, motivo: str, pergunta: str) -> tuple:
        rotulo = ec.MOTIVOS[motivo]["rotulo"]
        recusa = self.nao_aciona(motivo, pergunta)
        if recusa:
            return self.para_logistica(parada, recusa)
        existente = ec.espera_da_parada(self.conn, parada["id"])
        if not existente and motivo == "duvida" and not ge.grupo_do_embarcador(self.conn, parada.get("sender_id")):
            return self.para_logistica(parada, "dúvida e o embarcador não tem grupo")
        chamado = self.chamado(parada)
        try:
            falas = self._acionar(self.conn, chamado, self.grupo["motorista"], parada, motivo, self.config,
                                  origem="WHATSAPP", pergunta=pergunta)
        except ec.ErroEspera as erro:
            return self.para_logistica(parada, f"o acionamento não abriu: {erro}", chamado=chamado)
        espera = ec.espera_da_parada(self.conn, parada["id"])
        if not espera:   # o acionar_espera responde a recusa no chat em vez de levantar
            recusa = falas[-1]["texto"] if falas else "sem resposta"
            return self.para_logistica(parada, f"o acionamento não abriu: {recusa}", chamado=chamado)
        if existente:
            self.avisar(f"andamento:{espera['id']}", falas[-1]["texto"])
            return "ANDAMENTO", "a parada já tinha acionamento aberto", espera["id"]
        return "ABRIU", f"acionei o embarcador: {rotulo}", espera["id"]

    def para_logistica(self, parada: dict | None, motivo: str, *, tratamento: str = "PARA_LOGISTICA",
                       chamado: dict | None = None, pergunta: str = "") -> tuple:
        chamado = chamado or self.chamado(parada)
        if not self.novas:   # pergunta vencida: diz por que o chamado foi pra fila
            ch.adicionar_mensagem(self.conn, chamado, ch.ORIGEM_ASSISTENTE, "Assistente",
                                  f"{TEXTO_SEM_PARADA_NO_CHAMADO} {pergunta or ''}".strip())
        chamado = ch.buscar_chamado(self.conn, chamado["id"])
        if chamado["status"] not in _COM_A_LOGISTICA:   # nao tira de quem ja esta atendendo
            if not ch.entrar_na_fila(self.conn, chamado, self.config)["online"]:   # como no chat do app
                self._avisar_logistica(self.conn, ch.buscar_chamado(self.conn, chamado["id"]), self.config,
                                       novo=True)
        self.avisar(f"logistica:{chamado['id']}", TEXTO_LOGISTICA)
        return tratamento, motivo, None


# ── Grupo do embarcador ────────────────────────────────────────────────────────

def texto_ja_seguiu(espera: dict) -> str:
    return (f"O motorista seguiu a rota às {av._hora(espera.get('encerrada_em'))}. "
            "A logística combina a nova entrega.")


def _por(msg: dict) -> str:
    """Quem respondeu (vai ao grupo do motorista): o nome do WhatsApp, nunca o telefone inteiro."""
    nome = (msg.get("nome") or "").strip()
    if nome and not re.search(r"\d(?:\D{0,3}\d){7,}", nome):   # contato sem nome vem como o numero
        return nome
    return f"contato final {msg['de'][-4:]}"


def _esperas_citadas(textos: list[dict], esperas: list[dict]) -> list[dict]:
    """Esperas apontadas pelas citacoes do lote. Uma citacao so aponta quando nela aparece o
    codigo de pedido de exatamente uma espera."""
    apontadas = {}
    for msg in textos:
        citado = msg.get("citada") or ""
        achadas = [e for e in esperas
                   if any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", citado) for c in av._codigos(e))]
        if len(achadas) == 1:
            apontadas[achadas[0]["id"]] = achadas[0]
    return list(apontadas.values())


def _inicio(espera: dict) -> datetime:
    """Abertura do acionamento: mensagem escrita antes disso nao responde a ele. Nao e o ciclo_em: a
    resposta escrita durante o prazo e lida depois da reabertura ainda vale."""
    return ec._ler(espera["criado_em"])


def _mais_recente(esperas: list[dict]) -> dict:
    return max(esperas, key=lambda e: (e["encerrada_em"] or e["decisao_em"] or e["criado_em"], e["id"]))


def tratar_embarcador(conn, grupo: dict, novas: list[dict], config: dict, agora: datetime, *,
                      interprete=interprete_whatsapp.interpretar_embarcador,
                      avisar=notificar_whatsapp.avisar_assistente,
                      envios=None) -> dict:
    """Mensagens novas de UM grupo de embarcador (item de ouvidos.grupos_de_embarcadores).
    Devolve {tratamento: quantas}."""
    t = _TurnoEmbarcador(conn, grupo, config, agora, interprete, avisar, envios)
    por_remetente: dict[str, list] = {}
    primeiro_inicio = min((_inicio(e) for e in grupo["esperas"]), default=None)
    for msg in sorted(novas, key=lambda m: m["quando"]):
        if ouvidos.ja_tratada(conn, msg["wa_id"]):
            continue
        if ouvidos.eh_da_equipe(msg["de"], config):
            t.registrar(msg, "EQUIPE", "EQUIPE", "mensagem da equipe")
        elif not grupo["esperas"]:
            t.registrar(msg, "EMBARCADOR", "SEM_ESPERA", "o grupo não tem acionamento")
        elif msg["tipo"] != "texto" or not msg["texto"].strip():
            t.nao_texto(msg)
        elif msg["quando"] < primeiro_inicio:
            t.registrar(msg, "EMBARCADOR" if msg["de"] else "OUTRO", "ANTERIOR_AO_ACIONAMENTO",
                        "escrita antes de abrir o acionamento")
        else:
            por_remetente.setdefault(msg["de"], []).append(msg)

    for de, textos in por_remetente.items():
        tratamento, motivo, espera_id = t.decidir(textos) if de else t.desconhecido(textos)
        for msg in textos:   # so guarda o texto do que foi tratado como resposta a um acionamento
            t.registrar(msg, "EMBARCADOR" if de else "OUTRO", tratamento, motivo, espera_id=espera_id,
                        guardar_texto=espera_id is not None)
    return dict(t.contagem)


class _TurnoEmbarcador:
    """Uma rodada de um grupo de embarcador. `textos` sao os de UM remetente, e os metodos de
    decisao devolvem (tratamento, motivo, espera_id)."""

    def __init__(self, conn, grupo, config, agora, interprete, avisar, envios):
        self.conn, self.grupo, self.config, self.agora = conn, grupo, config, agora
        self._interprete, self._avisar, self._envios = interprete, avisar, envios
        self.contagem = Counter()

    def registrar(self, msg: dict, papel: str, tratamento: str, motivo: str, **kw) -> None:
        ouvidos.registrar(self.conn, msg, papel, tratamento, motivo, **kw)
        self.contagem[tratamento] += 1
        logger.info("embarcador, espera %s: mensagem tratada como %s (%s)", kw.get("espera_id"), tratamento, motivo)

    def esperas(self) -> list[dict]:
        """Relidas a cada remetente: o anterior pode ter decidido."""
        return [ec.detalhe(self.conn, e["id"]) for e in self.grupo["esperas"]]

    def logistica(self, espera: dict, titulo: str, textos: list[dict], etapa: str) -> None:
        texto = "\n".join(m["texto"].strip() for m in textos)
        quem = f" de {_por(textos[-1])}" if textos[-1]["de"] else ""
        # marca da mensagem na etapa: a mesma etapa nao sai duas vezes em 120 min, e a segunda se perderia.
        # Em hash porque o wa_id pode trazer telefone
        marca = hashlib.sha1(textos[-1]["wa_id"].encode()).hexdigest()[:10]
        av.passar_para_logistica(self.conn, espera, titulo, f"Mensagem{quem}: \"{texto}\"", self.config,
                                 etapa=f"{etapa}_{marca}", envios=self._envios)

    def nao_texto(self, msg: dict) -> None:
        """Com acionamento aberto, pede para escrever: uma vez por espera (so conta o pedido que saiu,
        que e o registrado com a espera)."""
        motivo, espera_id = "mensagem sem texto", None
        aberta = next((e for e in self.esperas() if e["estado"] == "ABERTA" and _inicio(e) <= msg["quando"]), None)
        if aberta and not self.conn.execute("SELECT 1 FROM ouvidos_mensagens WHERE tratamento = 'NAO_TEXTO' "
                                            "AND espera_id = ?", (aberta["id"],)).fetchone():
            situacao = self._avisar(f"naotexto:{aberta['id']}", self.grupo["grupo_id"], self.grupo["grupo_nome"],
                                    TEXTO_NAO_TEXTO_CLIENTE, self.config)
            if situacao == "enviado":
                motivo, espera_id = "mensagem sem texto: pedi para escrever", aberta["id"]
            else:
                motivo = f"mensagem sem texto: o pedido para escrever não saiu ({situacao})"
        self.registrar(msg, "EMBARCADOR" if msg["de"] else "OUTRO", "NAO_TEXTO", motivo, espera_id=espera_id)

    def desconhecido(self, textos: list[dict]) -> tuple:
        """Sem telefone nao da pra saber se e da equipe: nada e decidido."""
        motivo = "remetente não identificado"
        aberta = next((e for e in self.esperas() if e["estado"] == "ABERTA"), None)
        if not aberta:
            return "REMETENTE_DESCONHECIDO", motivo, None
        self.logistica(aberta, _TITULO_DESCONHECIDO, textos, "DESCONHECIDO")
        return "REMETENTE_DESCONHECIDO", motivo, aberta["id"]

    def decidir(self, textos: list[dict]) -> tuple:
        esperas = self.esperas()
        abertas = [e for e in esperas if e["estado"] == "ABERTA"]
        try:
            ficha = self._interprete([m["texto"] for m in textos], esperas, self.config)
        except interprete_whatsapp.ErroInterprete as erro:
            logger.warning("%s", erro)
            espera = abertas[0] if abertas else _mais_recente(esperas)
            self.logistica(espera, _TITULO_NAO_INTERPRETADA, textos, "NAO_INTERPRETADA")
            return "FALHA_IA", "a IA não conseguiu interpretar", espera["id"]
        if ficha["tipo"] == "NAO_E_RESPOSTA":
            return "NAO_E_RESPOSTA", "não responde a acionamento", None
        citadas = _esperas_citadas(textos, esperas)
        if len(citadas) > 1:
            return self.ambigua(esperas, textos, "as citações apontam para acionamentos diferentes")
        espera = next((e for e in esperas if e["id"] == ficha["espera_id"]), None)
        if citadas:
            if espera and espera["id"] != citadas[0]["id"]:
                return self.ambigua(esperas, textos, "a citação e a IA apontam para acionamentos diferentes")
            espera = citadas[0]
        if not espera:
            if abertas and sum(e["estado"] != "ENCERRADA" for e in esperas) > 1:
                return self.ambigua(esperas, textos, "mais de um acionamento em andamento e não deu para saber qual")
            espera = abertas[0] if abertas else _mais_recente(esperas)
        if min(m["quando"] for m in textos) < _inicio(espera):
            return self.ambigua(esperas, textos, "há mensagem escrita antes de abrir o acionamento escolhido")
        if espera["estado"] != "ABERTA":
            return self.apos_decisao(espera, textos)

        texto = "\n".join(m["texto"].strip() for m in textos)
        if espera["motivo"] == "duvida":
            decisao, texto, tratamento = "RESPOSTA", texto[:500], "RESPOSTA_DUVIDA"
        elif ficha["tipo"] == "DECISAO":
            decisao, texto, tratamento = ficha["decisao"], "", "DECISAO"
        else:
            decisao, tratamento = "OUTRA", "OUTRA"
        try:
            decidida = ec.decidir(self.conn, espera["id"], decisao, _por(textos[-1]), "WHATSAPP", texto=texto,
                                  agora=self.agora)
        except ec.ErroEspera as erro:
            fresca = ec.detalhe(self.conn, espera["id"])
            if fresca["estado"] != "ABERTA":   # decidida ou encerrada no meio da rodada
                return self.apos_decisao(fresca, textos)
            self.logistica(fresca, _TITULO_NAO_REGISTRADA, textos, "NAO_REGISTRADA")
            return "PARA_LOGISTICA", f"a resposta não foi registrada: {erro}", espera["id"]
        try:
            av.comunicar_decisao(self.conn, decidida, self.config, envios=self._envios)
        except Exception as erro:  # noqa: BLE001 -- a decisao ja esta gravada: registra e chama a logistica
            self.aviso_falhou(decidida, textos, erro)
            return tratamento, "decidiu, mas a comunicação falhou", espera["id"]
        return tratamento, f"decisão {decisao}", espera["id"]

    def aviso_falhou(self, espera: dict, textos: list[dict], erro: Exception) -> None:
        """Nunca levanta. Log so com o tipo do erro: a mensagem dele pode repetir o texto."""
        logger.warning("embarcador, espera %s: comunicacao da decisao falhou (%s)", espera["id"],
                       type(erro).__name__)
        try:
            if self.conn.in_transaction:
                self.conn.rollback()
            self.logistica(espera, _TITULO_AVISO_FALHOU, textos, "AVISO_FALHOU")
        except Exception as outro:  # noqa: BLE001
            logger.warning("embarcador, espera %s: aviso a logistica falhou (%s)", espera["id"],
                           type(outro).__name__)

    def ambigua(self, esperas: list[dict], textos: list[dict], motivo: str) -> tuple:
        """Nada e decidido: a logistica recebe em cada espera aberta (sem aberta, na mais recente)."""
        alvos = [e for e in esperas if e["estado"] == "ABERTA"] or [_mais_recente(esperas)]
        for alvo in alvos:
            self.logistica(alvo, _TITULO_AMBIGUA, textos, "AMBIGUA")
        return "AMBIGUA", motivo, alvos[0]["id"]

    def apos_decisao(self, espera: dict, textos: list[dict]) -> tuple:
        """A decisao registrada nao muda."""
        self.logistica(espera, _TITULO_APOS_DECISAO, textos, "APOS_DECISAO")
        resposta = (texto_ja_seguiu(espera) if espera["encerrada_motivo"] == "SEGUIU_SEM_RESPOSTA"
                    else TEXTO_PASSEI_LOGISTICA_CLIENTE)
        # sem a mensagem na assinatura: o cliente le uma vez, a logistica recebe todas
        situacao = self._avisar(f"apos:{espera['id']}", self.grupo["grupo_id"], self.grupo["grupo_nome"], resposta,
                                self.config)
        logger.info("embarcador, espera %s: aviso apos a decisao: %s", espera["id"], situacao)
        return "APOS_DECISAO", "o acionamento já não estava aberto", espera["id"]


# ── Rotina de 1 minuto ─────────────────────────────────────────────────────────

def _motivo_desligado(config: dict) -> str:
    for chave in (ec.CHAVE, ec.CHAVE_ASSISTENTE):
        if not chaves_sistema.ligado(config, chave):
            return f"chave {chave} desligada"
    if not notificar_whatsapp.gateway_clientes_ok(config):
        return "WhatsApp desligado ou gateway sem configuração"
    if not ouvidos.equipe(config):   # a fala da equipe passaria por resposta do cliente
        motivo = "assistente_whatsapp.numeros_equipe vazio no config"
        logger.warning("nenhum grupo lido: %s", motivo)
        return motivo
    return ""


def rodar(config: dict, *, agora: datetime | None = None, modo_teste: bool = False, conn=None, listar=None,
          interprete_motorista=None, interprete_embarcador=None, avisar=None, envios=None) -> dict:
    """Uma rodada em todos os grupos lidos. {"desligado": True, "motivo": ...}, sem abrir o banco, com uma
    das chaves desligada, sem gateway ou sem numeros_equipe; senao grupos_lidos, mensagens, um campo por tratamento e
    erros. Os parametros None usam as funcoes de verdade. modo_teste so conta as mensagens novas
    por papel: nao chama a IA, nao envia, nao registra e nao avanca o cursor."""
    motivo = _motivo_desligado(config)
    if motivo:
        return {"desligado": True, "motivo": motivo}
    agora = agora or datetime.now()
    proprio = conn is None
    if proprio:
        conn = banco.conectar()
    leitura = {"listar": listar} if listar else {}
    motorista = {"interprete": interprete_motorista, "avisar": avisar,
                 "janela": partial(ouvidos.ler_janela, **leitura) if listar else None}
    embarcador = {"interprete": interprete_embarcador, "avisar": avisar, "envios": envios}
    n = Counter(grupos_lidos=0, mensagens=0, erros=0)
    try:
        vistos = set()
        for tipo, grupos_de, tratar, duplos in (
                ("motorista", ouvidos.grupos_de_motoristas, tratar_motorista, motorista),
                ("embarcador", ouvidos.grupos_de_embarcadores, tratar_embarcador, embarcador)):
            try:
                grupos = grupos_de(conn, config, agora)
            except Exception as erro:  # noqa: BLE001
                _falha(conn, n, f"lista de grupos de {tipo}", erro)
                continue
            for grupo in grupos:
                gid = grupo["grupo_id"]
                if gid in vistos:
                    n["erros"] += 1
                    logger.warning("grupo %s: de motorista e de embarcador, tratado so como motorista", gid)
                    continue
                vistos.add(gid)
                try:
                    novas = ouvidos.ler_novas(conn, config.get("whatsapp_notificacoes") or {}, gid, agora, **leitura)
                    if novas is None:
                        n["erros"] += 1
                        logger.warning("grupo %s: o gateway nao devolveu as mensagens", gid)
                        continue
                    novas = [m for m in novas if not m["propria"]]   # o que saiu da conta nao e tratado aqui
                    n["grupos_lidos"] += 1
                    n["mensagens"] += len(novas)
                    if modo_teste:
                        _contar_por_papel(tipo, grupo, novas, config)
                        continue
                    # sem mensagem nova so o motorista com pergunta pendente e tratado: e o que a vence
                    if not novas and not (tipo == "motorista" and ouvidos.pergunta_pendente(conn, gid)):
                        continue
                    n.update(tratar(conn, grupo, novas, config, agora,
                                    **{k: v for k, v in duplos.items() if v is not None}))
                    if novas:   # ate a ultima lida: ler_novas pode ter segurado mensagem mais nova
                        ouvidos.avancar_cursor(conn, gid, novas[-1]["quando"])
                except Exception as erro:  # noqa: BLE001
                    _falha(conn, n, f"grupo {gid}", erro)
        return dict(n)
    finally:
        if proprio:
            conn.close()


def _falha(conn, n: Counter, onde: str, erro: Exception) -> None:
    """Log so com o tipo e o lugar do erro: a mensagem dele pode repetir texto ou telefone."""
    n["erros"] += 1
    quadro = traceback.extract_tb(erro.__traceback__)[-1]
    logger.warning("%s: falha (%s em %s:%s)", onde, type(erro).__name__, Path(quadro.filename).name, quadro.lineno)
    if conn.in_transaction:
        conn.rollback()


def _contar_por_papel(tipo: str, grupo: dict, novas: list[dict], config: dict) -> None:
    """Modo teste. A saida vai pro journal: sem nome, telefone, id nem texto."""
    papeis = Counter()
    for msg in novas:
        if not msg["de"]:
            papeis["não identificado"] += 1
        elif ouvidos.eh_da_equipe(msg["de"], config):
            papeis["equipe"] += 1
        elif tipo == "motorista" and ouvidos.eh_do_motorista(msg["de"], grupo):
            papeis["motorista"] += 1
        else:
            papeis["outro"] += 1
    contagem = ", ".join(f"{p}={papeis[p]}" for p in ("motorista", "equipe", "outro", "não identificado"))
    print(f"[modo teste] grupo de {tipo}: {len(novas)} novas ({contagem})")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Rotina de 1 minuto do assistente do WhatsApp.")
    parser.add_argument("--modo-teste", action="store_true",
                        help="so conta as mensagens novas: sem IA, sem envio, sem registro de mensagem e sem andar "
                             "o cursor (ainda cria as tabelas e guarda o telefone dos contatos @lid)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    antes = set(threading.enumerate())
    resultado = rodar(ch.carregar_config(), modo_teste=args.modo_teste)
    _esperar_segundo_plano(antes)
    if resultado.get("desligado"):
        print(f"Assistente do WhatsApp desligado ({resultado['motivo']}): nada a fazer.")
    else:
        print("Contagens: " + ", ".join(f"{k}={v}" for k, v in resultado.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

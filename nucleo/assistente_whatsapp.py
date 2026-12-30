# -*- coding: utf-8 -*-
"""
assistente_whatsapp.py

Rotina do assistente do WhatsApp (27/12/2026): le as mensagens novas dos grupos vinculados, separa por caso
(agente_whatsapp.triar), acorda o agente uma vez por caso (agente_whatsapp.rodar_caso), cuida dos lembretes
vencidos e encerra o que acabou. Quem conversa e decide e o agente, pelas ferramentas; aqui so se decide quando
ele e chamado.

Quando ele NAO e chamado (28/12/2026, depois da primeira hora de sombra): no grupo do motorista o assunto novo entra
no caso ja aberto (um caso por conversa); audio do motorista nao abre caso nem acorda o agente (ainda nao ha
transcricao; a equipe ouve); enquanto a equipe conversa no grupo do caso, a mensagem nova espera
tempos.MIN_SILENCIO_EQUIPE de silencio dela; e o caso sem mensagem ha tempos.MIN_SEM_MENSAGEM, sem nada agendado,
encerra.

Com assistente_whatsapp.envio_real desligada (sombra) nada e enviado: as ferramentas so registram o que diriam. O
caso nao atravessa a troca entre sombra e envio real: e encerrado na primeira rodada do outro modo. A leitura e
sempre dos ultimos 15 minutos, e o registro em ouvidos_mensagens impede tratar a mesma mensagem duas vezes. Rede
(gateway, IA, envio) sempre fora de transacao. Log sem texto de mensagem, telefone ou id de grupo.

Timer a cada minuto (infra/stokki-assistente-whatsapp.*):
    venv/bin/python nucleo/assistente_whatsapp.py
    venv/bin/python nucleo/assistente_whatsapp.py --modo-teste   # so conta as mensagens novas

Config (secao assistente_whatsapp): numeros_equipe, grupos_piloto, grupos_sombra, tratativas, modelo,
modelo_triagem, teto_gasto_dia_usd, teto_mensagens_caso, teto_diario.
"""
import argparse
import logging
import re
import sys
import traceback
import uuid
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))

import chamados as ch  # noqa: E402  (portal_cliente/chamados.py)
import chaves_sistema  # noqa: E402
import notificar_whatsapp  # noqa: E402
from nucleo import agente_whatsapp as agente, banco, casos_whatsapp as casos, espera_cliente as ec  # noqa: E402
from nucleo import ferramentas_assistente as fer, grupos_embarcadores as ge  # noqa: E402
from nucleo import ouvidos_whatsapp as ouvidos, tempos_assistente as tempos  # noqa: E402
from nucleo.normalizacao import normalizar_codigo  # noqa: E402

logger = logging.getLogger("nucleo.assistente_whatsapp")

CHAVE_ENVIO = "assistente_whatsapp.envio_real"
TETO_GASTO_USD = 5.0          # padrao de assistente_whatsapp.teto_gasto_dia_usd
HORAS_PARADA_SEM_ROTA = 12
MIN_DIGITOS_NUMERO = 3        # numero menor que isso nao acha parada (pode ser quantidade, doca, hora)
MIN_REAGENDAR = 5             # cobranca que nao saiu: menor espera ate acordar o agente de novo
MIN_SEM_LEITURA = 10          # relogio vencido e grupo do embarcador ilegivel: espera ate pedir ajuda
MIN_REENVIAR_AJUDA = 10       # pedido de ajuda que nao saiu
MIN_REPETIR_AJUDA = 30        # pedido de ajuda que saiu e a equipe nao respondeu
MIN_ACOMPANHAR = 30           # a equipe falou no caso e ele segue aberto: espera ate o agente conferir
RESERVA_TRATATIVAS = 20       # ultimos envios do dia: so para o Tratativas (o pedido de ajuda tem de sair)
ASSUNTO_TETO = "teto de gasto"
ASSUNTO_FALHA_TRIAGEM = "triagem falhou"
TEXTO_AJUDA = "Não consegui tratar este caso. Podem assumir?"
TEXTO_SEM_LEITURA = "Não consegui ler o grupo do embarcador e o motorista está aguardando. Podem assumir?"
TEXTO_BURACO = {   # por papel do grupo que ficou sem leitura
    "EMBARCADOR": "Fiquei um tempo sem conseguir ler o grupo do embarcador: ele pode ter respondido e eu não vi. Podem "
                  "conferir?",
    "MOTORISTA": "Fiquei um tempo sem conseguir ler o grupo do motorista: vocês podem ter escrito lá e eu não vi. "
                 "Podem me dizer o que fazer?",
    "TRATATIVAS": "Fiquei um tempo sem conseguir ler este grupo: se alguém falou deste caso, eu não vi. Podem repetir?"}
_BURACO = {"EMBARCADOR": ("o grupo do embarcador", "ele pode ter respondido"),
           "MOTORISTA": ("o grupo do motorista", "a equipe pode ter escrito la"),
           "TRATATIVAS": ("o Tratativas", "a equipe pode ter respondido")}
TEXTO_TETO = ("Atingi o teto de gasto de hoje com a IA e parei de ler os grupos e de responder. Podem acompanhar os "
              "grupos até amanhã?")

GATILHO_MENSAGENS = "mensagens novas"
_COM_A_EQUIPE = "; a equipe ja respondeu neste caso"
_PODE_TER_RESPONDIDO = ("; possivel resposta do embarcador: chegou mensagem que nao se sabe de qual pedido e, ou o grupo "
                        "dele ficou sem ser lido. Nao conclua que ele nao respondeu: pergunte de novo a ele ou passe ao "
                        "Tratativas")
_EQUIPE_PODE_TER_FALADO = ("; a equipe pode ter falado deste caso: chegou mensagem que nao se sabe de quem ou de qual "
                           "pedido e, ou um grupo em que ela escreve ficou sem ser lido. Nao libere por falta de resposta: pergunte no "
                           "Tratativas")
_FILA_N3_N4 = "; fila de nivel 3 ou 4: informe tambem o Tratativas"
_SEM_RELOGIO = ("; este caso nao tem relogio do embarcador correndo: se nada foi resolvido, pergunte a quem pediu a "
                "espera o que fazer")
_GATILHO_DO_PASSO = {"COBRAR": fer.GATILHO_COBRANCA, "LIBERAR": "tempo vencido: pode liberar",
                     "PEDIR_EQUIPE": "tempo vencido: pedir a equipe"}
# Marcas em dados do evento MENSAGEM. As duas tiram a fala da citacao (travas); a segunda tambem acaba com a liberacao
# por silencio (ferramentas.silencio_em_duvida).
_VARIOS, _POSSIVEL = {"varios_casos": True}, {"possivel_resposta": True}
EVENTO_BURACO = "POSSIVEL_RESPOSTA"   # possivel resposta sem mensagem: o grupo ficou sem ser lido
_MOTIVOS_DO_RELOGIO = (fer.MOTIVO_RELOGIO, fer.MOTIVO_AGUARDAR)


def _cfg(config: dict) -> dict:
    return config.get("assistente_whatsapp") or {}


def _tratativas(config: dict) -> dict:
    """grupo_id, logistica e atendimento; vazio quando falta."""
    cfg = _cfg(config).get("tratativas") or {}
    return {c: str(cfg.get(c) or "").strip() for c in ("grupo_id", "logistica", "atendimento")}


def _motivo_desligado(config: dict) -> str:
    if not chaves_sistema.ligado(config, ec.CHAVE_ASSISTENTE):
        return f"chave {ec.CHAVE_ASSISTENTE} desligada"
    if not notificar_whatsapp.gateway_clientes_ok(config):
        return "WhatsApp desligado ou gateway sem configuração"
    motivo = ""
    faltam = [c for c, valor in _tratativas(config).items() if not valor]
    if not ouvidos.equipe(config):   # a fala da equipe passaria por palavra do embarcador
        motivo = "assistente_whatsapp.numeros_equipe vazio no config"
    elif chaves_sistema.ligado(config, CHAVE_ENVIO) and faltam:
        motivo = f"envio real ligado e Tratativas sem {', '.join(faltam)}"
    if motivo:
        logger.warning("nenhum grupo lido: %s", motivo)
    return motivo


def _enviar(conn, config: dict, grupos: dict, grupo_id: str, texto: str,
            mencoes: list[str] | None) -> tuple[bool, str | None]:
    """Envio real, pelo caminho com teto, intervalo e trava de piloto. (saiu, id da mensagem). So recebe o grupo
    que a rodada le (`grupos`) ou o Tratativas. Fora do piloto nao manda e diz que nao saiu: o relogio do embarcador
    so conta aviso que chegou ao grupo dele. O Tratativas segue a trava (em piloto, a copia vai para o numero de
    teste) e fica com os ultimos RESERVA_TRATATIVAS envios do dia."""
    motivo = ""
    if not grupo_id or grupo_id != _tratativas(config)["grupo_id"]:
        if grupo_id not in grupos:
            motivo = "grupo que a rodada nao le"
        elif not notificar_whatsapp.envio_real_no_grupo(config, grupo_id):
            motivo = "grupo fora do piloto"
        elif notificar_whatsapp.saldo_assistente(conn, config) < RESERVA_TRATATIVAS:
            motivo = f"os ultimos {RESERVA_TRATATIVAS} envios do dia ficam para o Tratativas"
    if motivo:
        logger.warning("envio nao feito: %s", motivo)
        return False, None
    assinatura = uuid.uuid4().hex   # unica: a mesma frase pode ter de sair duas vezes
    situacao = notificar_whatsapp.avisar_assistente(assinatura, grupo_id, "Tratativas", texto, config, conn=conn,
                                                    mencoes=mencoes)
    if situacao != "enviado":
        logger.warning("envio nao feito: %s", situacao)
        return False, None
    linha = conn.execute("SELECT id_mensagem FROM notificacoes_whatsapp WHERE origem = ? AND assinatura = ? "
                         "AND situacao = 'enviado'",
                         (notificar_whatsapp.ORIGEM_ASSISTENTE, f"assistente:{assinatura}")).fetchone()
    return True, linha[0] if linha else None


def _autor(msg: dict) -> str:
    """Nome de exibicao; contato sem nome vem como o numero, que nunca e gravado (o autor vai para a IA)."""
    nome = msg["nome"].strip()
    return "" if re.search(r"\d(?:\D{0,3}\d){7,}", nome) else nome


def _numero(codigo: str) -> str:
    """Digitos do pedido, sem o sufixo de reentrega ou cross: 'PS-100-R1' e 'ps 100' -> '100'."""
    return re.sub(r"\D", "", re.sub(r"(?<=\d)(?:[\s-]*[RC]\d*)+$", "", codigo.upper()))


def _passo(caso: dict, agora: datetime) -> dict:
    return tempos.proximo_passo(caso["relogio"], ec._ler(caso["primeiro_aviso_em"]), caso["cobrancas"],
                                ec._ler(caso["ultima_cobranca_em"]), ec._ler(caso["aguardar_ate"]), agora)


def _tem_relogio(caso: dict) -> bool:
    """Embarcador avisado e caso sem decisao. Vale tambem com pergunta aberta a equipe, que nao para o relogio."""
    return caso["situacao"] in ("AGUARDANDO_EMBARCADOR", "AGUARDANDO_EQUIPE") and bool(
        caso["relogio"] and caso["primeiro_aviso_em"])


def _relogio_correndo(caso: dict) -> bool:
    return caso["situacao"] == "AGUARDANDO_EMBARCADOR" and _tem_relogio(caso)


class GrupoForaDaLeitura(Exception):
    """O grupo de origem do caso nao esta entre os lidos nesta rodada."""


class GrupoDoEmbarcadorIlegivel(Exception):
    """O relogio venceu e nao da para saber se o embarcador respondeu."""


class GrupoDaEquipeIlegivel(Exception):
    """Tratativas ou grupo do motorista: o relogio venceu e nao da para saber se a equipe respondeu."""


class _Rodada:
    """`hora` e chamada a cada caso: a rodada pode durar minutos, e o relogio conta do envio."""

    def __init__(self, conn, config: dict, envio_real: bool, hora, cliente, enviar, leitura: dict):
        self.conn, self.config, self.envio_real, self.hora = conn, config, envio_real, hora
        self.cliente = cliente
        self.enviar = enviar or (lambda *envio: _enviar(conn, config, self.grupos, *envio))
        self.leitura = leitura
        teto = _cfg(config).get("teto_gasto_dia_usd")
        self.teto, self.teto_gasto = TETO_GASTO_USD if teto is None else float(teto), False
        self.n = Counter(grupos_lidos=0, mensagens=0, casos_novos=0, casos_rodados=0, lembretes=0, encerrados=0,
                         erros=0)
        self.grupos: dict[str, dict] = {}
        # nesta rodada:
        self.lidos: set[str] = set()              # grupos lidos
        self.sem_triagem: set[str] = set()        # grupos em que a triagem falhou
        self.falou: set[int] = set()              # casos em que o embarcador (ou a equipe) falou
        self.acordados: set[int] = set()          # casos acordados por mensagem nova
        self.relogio_tratado: set[int] = set()    # casos que o relogio ja acordou

    # apoio ----------------------------------------------------------------------
    def falha(self, onde: str, erro: Exception) -> None:
        """Log so com o tipo e o lugar do erro: a mensagem dele pode repetir texto ou telefone."""
        self.n["erros"] += 1
        quadro = traceback.extract_tb(erro.__traceback__)[-1]
        logger.warning("%s: falha (%s em %s:%s)", onde, type(erro).__name__, Path(quadro.filename).name, quadro.lineno)
        if self.conn.in_transaction:
            self.conn.rollback()

    def tentar(self, onde: str, funcao, *args) -> None:
        """Um grupo ou caso com erro nao para os outros."""
        try:
            funcao(*args)
        except Exception as erro:  # noqa: BLE001
            self.falha(onde, erro)

    def _abertos(self, filtro: str) -> list[dict]:
        casos.garantir_tabelas(self.conn)
        ids = [r[0] for r in self.conn.execute(
            f"SELECT id FROM assistente_casos WHERE situacao != 'ENCERRADO' AND {filtro} ORDER BY id").fetchall()]
        return [casos.obter(self.conn, i) for i in ids]

    def _contexto(self, caso: dict, grupo: dict) -> fer.Contexto:
        return fer.Contexto(conn=self.conn, config=self.config, caso=caso, grupo=grupo, agora=self.hora(),
                            envio_real=self.envio_real, enviar=self.enviar)

    # teto de gasto e sombra -----------------------------------------------------
    def sem_ia(self) -> bool:
        """Se o gasto do dia chegou ao teto. Confere antes de cada chamada a IA e avisa uma vez por rodada."""
        if not self.teto_gasto and casos.gasto_do_dia(self.conn, self.hora().date()) >= self.teto:
            self.teto_gasto = True
            self.tentar("aviso do teto de gasto", self.avisar_teto)
        return self.teto_gasto

    def avisar_teto(self) -> None:
        """Uma vez por dia; o aviso que nao saiu e tentado na rodada seguinte."""
        agora, grupo_id = self.hora(), _tratativas(self.config)["grupo_id"]
        casos.garantir_tabelas(self.conn)
        linha = self.conn.execute(
            "SELECT id FROM assistente_casos WHERE assunto = ? AND tipo = 'INTERNO' AND grupo_id = ? AND simulado = ? "
            "AND substr(aberto_em, 1, 10) = ?",
            (ASSUNTO_TETO, grupo_id, int(not self.envio_real), agora.date().isoformat())).fetchone()
        caso_id = linha[0] if linha else casos.abrir(self.conn, tipo="INTERNO", grupo_id=grupo_id, assunto=ASSUNTO_TETO,
                                                     agora=agora, simulado=not self.envio_real)
        caso = casos.obter(self.conn, caso_id)
        if caso["situacao"] == "ENCERRADO":
            return
        r = fer.avisar_tratativas(self._contexto(caso, {"papel": "TRATATIVAS"}), "INFORMAR", "LOGISTICA", TEXTO_TETO)
        if "recusado" not in r:
            casos.encerrar(self.conn, caso_id, "AVISADO", agora)

    def encerrar_sombra(self) -> None:
        """Caso aberto em sombra nao continua com o envio real: o aviso e as cobrancas dele nunca sairam."""
        for caso in self._abertos("simulado = 1"):
            casos.encerrar(self.conn, caso["id"], "SOMBRA", self.hora())
            self.n["encerrados"] += 1

    def encerrar_reais(self) -> None:
        """O espelho: caso aberto com envio real nao continua em sombra. A cobranca simulada contaria como feita, e
        o envio religado liberaria o motorista sem o embarcador ter sido cobrado."""
        for caso in self._abertos("simulado = 0"):
            casos.encerrar(self.conn, caso["id"], "ENVIO_REAL_DESLIGADO", self.hora())
            self.n["encerrados"] += 1

    # leitura --------------------------------------------------------------------
    def ler_grupo(self, grupo: dict) -> bool:
        """Le o que ha de novo e poe cada mensagem no seu caso. False quando nao deu para ler tudo."""
        if grupo["papel"] != "TRATATIVAS" and self.sem_ia():   # sem triagem: nem le, para nao registrar como tratada
            return False
        agora, retidas = self.hora(), []
        novas = _ler_com_papel(self.conn, self.config, grupo, agora, {**self.leitura, "retidas": retidas})
        if novas is None:
            self.n["erros"] += 1
            logger.warning("%s: o gateway nao devolveu as mensagens", _rotulo(grupo))
            return False
        self.lidos.add(grupo["grupo_id"])
        self.n["grupos_lidos"] = len(self.lidos)
        self._marcar_buraco(grupo, agora - timedelta(minutes=ouvidos.JANELA_MAX_MIN))
        de_gente = [m for m in novas if m["papel"] != "ASSISTENTE"]
        self.n["mensagens"] += len(de_gente)
        destinos = self._separar(grupo, de_gente) if de_gente else {}
        for msg in novas:   # da mais antiga para a mais nova: a que falhar volta com as seguintes na proxima rodada
            self._guardar(grupo, msg, destinos.get(msg["wa_id"], {}))
        lido_ate = agora - ouvidos.atraso_da_leitura(self.leitura.get("listar"), grupo["grupo_id"])
        ouvidos.marcar_lido(self.conn, grupo["grupo_id"], retidas[0] if retidas else lido_ate)
        return not retidas

    def _marcar_buraco(self, grupo: dict, inicio_da_janela: datetime) -> None:
        """O que se escreveu entre a ultima leitura inteira e a janela de agora nunca sera lido: os casos de que se
        pode ter falado nesse tempo ganham a possivel resposta, e a equipe e avisada."""
        lido = ouvidos.lido_ate(self.conn, grupo["grupo_id"])
        if lido and lido >= inicio_da_janela:
            return
        papel = grupo["papel"]
        nome, risco = _BURACO[papel]
        texto = (f"{nome} ficou sem ser lido {f'de {lido:%d/%m %H:%M} ' if lido else ''}"
                 f"ate {inicio_da_janela:%d/%m %H:%M}: {risco} nesse tempo")
        if papel == "EMBARCADOR":
            desde = "primeiro_aviso_em"
            abertos = [caso for caso in casos.abertos_do_grupo(self.conn, grupo["grupo_id"]) if _tem_relogio(caso)]
        else:   # a fala da equipe vale para a vida do caso, com ou sem relogio
            desde = "aberto_em"
            abertos = [caso for caso in self._abertos("1 = 1")   # o aviso do teto tem origem no proprio Tratativas
                       if (caso["grupo_id"] == grupo["grupo_id"]) == (papel == "MOTORISTA")]
        atingidos = [caso["id"] for caso in abertos if ec._ler(caso[desde]) < inicio_da_janela]
        self.conn.execute("BEGIN IMMEDIATE")
        for caso_id in atingidos:
            casos.registrar_evento(self.conn, caso_id, EVENTO_BURACO, self.hora(), texto=texto,
                                   dados={**_POSSIVEL, "grupo": papel}, comitar=False)
            self._marcar_reenvio(caso_id)
        ouvidos.marcar_lido(self.conn, grupo["grupo_id"], inicio_da_janela, comitar=False)
        self.conn.commit()
        self.falou.update(atingidos)
        for caso_id in atingidos:   # o primeiro pedido lista todos; os outros so saem se faltarem nele
            if casos.tem_lembrete_pendente(self.conn, caso_id, (fer.MOTIVO_AJUDA,)):
                if not self._mandar_ajuda(caso_id):
                    break

    def _guardar(self, grupo: dict, msg: dict, destinos: dict[int, dict]) -> None:
        """Evento nos casos, registro de tratada e cursor numa transacao so: ou a mensagem entrou, ou ela volta
        inteira. `destinos`: caso -> marca do evento ({}, _VARIOS ou _POSSIVEL)."""
        self.conn.execute("BEGIN IMMEDIATE")
        if ouvidos.ja_tratada(self.conn, msg["wa_id"]):   # outra rodada a guardou depois da leitura desta
            self.conn.rollback()
            return
        for caso_id, marca in destinos.items():
            self._entrar_no_caso(grupo, caso_id, msg, marca)
        # sem guardar o texto: o que entrou em caso ja esta nos eventos dele
        ouvidos.registrar(self.conn, msg, msg["papel"], "CASO" if destinos else "IGNORADA", comitar=False)
        ouvidos.avancar_cursor(self.conn, grupo["grupo_id"], msg["quando"], comitar=False)
        self.conn.commit()
        if grupo["papel"] == "EMBARCADOR" or msg["papel"] in ("EQUIPE", "OUTRO"):
            self.falou.update(destinos)

    def _separar(self, grupo: dict, novas: list[dict]) -> dict[str, dict[int, dict]]:
        """Destinos de cada mensagem (wa_id), como em _guardar; a que nao aparece e ignorada."""
        if grupo["papel"] == "TRATATIVAS":   # so vale a que cita uma mensagem do assistente ou o codigo de um caso
            ids = [caso["id"] for caso in self._abertos("codigo IS NOT NULL")]
            return {m["wa_id"]: self._no_tratativas(m, ids) for m in novas}
        abertos = casos.abertos_do_grupo(self.conn, grupo["grupo_id"])
        # no grupo do motorista a fala da equipe vale para todos os casos dele, sem triagem; a de remetente nao
        # identificado, que pode ser dela, passa pela triagem mas tambem chega a todos
        da_equipe = [m for m in novas if grupo["papel"] == "MOTORISTA" and m["papel"] in ("EQUIPE", "OUTRO")]
        resto = {m["wa_id"]: m for m in novas if m not in da_equipe or m["papel"] == "OUTRO"}
        destinos: dict[str, dict[int, dict]] = {m["wa_id"]: {} for m in novas}
        desde = {caso["id"]: datetime.min for caso in abertos}   # primeira mensagem de cada caso novo
        # no grupo do embarcador, fala dele ou da equipe com alvo certo vai para o alvo, diga a triagem o que disser
        alvos = {m["wa_id"]: self._alvo(m, list(desde)) for m in novas
                 if grupo["papel"] == "EMBARCADOR" and m["papel"] != "OUTRO"}
        for item in self._triar(grupo, list(resto.values()), abertos):
            mensagens = [wa_id for wa_id in item["mensagens"] if not alvos.get(wa_id)]
            if item["destino"] == "IGNORAR" or not mensagens:
                continue
            if item["destino"] == "CASO":
                caso_id = item["caso_id"]
                self._completar_parada(grupo, caso_id, item["codigo"])
            else:
                caso_id = self._abrir(grupo, item)
            for wa_id in mensagens:
                destinos[wa_id][caso_id] = {}
            if caso_id not in desde:
                desde[caso_id] = min(resto[wa_id]["quando"] for wa_id in mensagens)
                self.n["casos_novos"] += 1
        for msg in da_equipe:   # no caso novo entra so o que ela disse depois que ele comecou
            ids = [caso_id for caso_id, inicio in desde.items() if msg["quando"] >= inicio]
            if msg["papel"] == "OUTRO":
                destinos[msg["wa_id"]] = {caso_id: {**_POSSIVEL, "grupo": "MOTORISTA"} for caso_id in ids}
                continue
            certo = self._alvo(msg, ids) if len(ids) > 1 else next(
                (caso_id for caso_id in ids if not self._de_outro_pedido(msg, caso_id)), None)
            destinos[msg["wa_id"]] = {caso_id: {} if caso_id == certo else _VARIOS for caso_id in ids}
        if grupo["papel"] == "EMBARCADOR":
            abertos = [casos.obter(self.conn, caso_id) for caso_id in desde]
            for msg in novas:
                destinos[msg["wa_id"]] = self._no_grupo_do_embarcador(msg, list(destinos[msg["wa_id"]]), abertos)
        return destinos

    def _no_grupo_do_embarcador(self, msg: dict, escolhidos: list[int], abertos: list[dict]) -> dict[int, dict]:
        """Destinos da mensagem, dados os casos que a triagem escolheu e todos os abertos do grupo. Ela chega a todo caso
        com relogio: normal no alvo certo, possivel resposta nos outros (nenhum libera por silencio depois dela)."""
        certo = None
        if msg["papel"] != "OUTRO":   # remetente nao identificado: nunca e palavra certa de ninguem
            certo = self._alvo(msg, [caso["id"] for caso in abertos])
            if certo:
                escolhidos = [certo]
            elif len(abertos) == 1 and escolhidos and not self._de_outro_pedido(msg, escolhidos[0]):
                certo = escolhidos[0]
        if len(escolhidos) > 1:   # triagem que falhou com varios casos esperando: nao escolheu nenhum
            escolhidos = []
        destinos = {caso_id: {} if caso_id == certo else _VARIOS for caso_id in escolhidos}
        return destinos | {caso["id"]: _POSSIVEL for caso in abertos if _tem_relogio(caso) and caso["id"] != certo}

    def _no_tratativas(self, msg: dict, ids: list[int]) -> dict[int, dict]:
        """A fala chega a todo caso que menciona, e so serve de citacao quando trata de um: o unico mencionado, ou o do
        codigo escrito na resposta a um pedido que lista varios. Com codigo escrito de outro pedido, de nenhum."""
        citados, escritos = self._citados(msg), self._escritos(msg, ids)
        todos = citados | escritos
        certo = escritos if len(escritos) == 1 and len(citados) > 1 and escritos <= citados else todos
        return {caso_id: {} if certo == {caso_id} and not self._de_outro_pedido(msg, caso_id) else _VARIOS
                for caso_id in todos}

    def _citados(self, msg: dict) -> set[int]:
        """Casos da mensagem do assistente que a fala cita."""
        return casos.casos_do_envio(self.conn, msg["citada_id"]) if msg["citada_id"] else set()

    def _escritos(self, msg: dict, ids: list[int]) -> set[int]:
        """Os destes casos com o codigo escrito na fala."""
        escritos = set(fer.codigos_citados(msg["texto"]))
        return {caso_id for caso_id in ids if casos.obter(self.conn, caso_id)["codigo"] in escritos}

    def _de_outro_pedido(self, msg: dict, caso_id: int) -> bool:
        """Se a fala traz escrito codigo de pedido que nao e exatamente (e so) o do caso: pode ser sobre outro
        pedido, e nao serve de palavra certa neste."""
        escritos = set(fer.codigos_citados(msg["texto"]))
        return bool(escritos) and escritos != {casos.obter(self.conn, caso_id)["codigo"]}

    def _alvo(self, msg: dict, ids: list[int]) -> int | None:
        """O unico destes casos de que a fala trata; None se nao da para saber."""
        alvos = self._citados(msg) | self._escritos(msg, ids)
        if len(alvos) != 1 or not alvos <= set(ids):
            return None
        alvo = alvos.pop()
        return None if self._de_outro_pedido(msg, alvo) else alvo

    def _triar(self, grupo: dict, novas: list[dict], abertos: list[dict]) -> list[dict]:
        """Falhou: no grupo do embarcador, o que chegou entra nos casos que esperam por ele; senao, o que o dono do
        grupo escreveu vai para um caso proprio (um aberto por grupo), em vez de ficar em silencio."""
        try:
            return agente.triar(grupo, novas, abertos, self.config, cliente=self.cliente, conn=self.conn,
                                agora=self.hora())
        except Exception as erro:  # noqa: BLE001
            self.falha(f"{_rotulo(grupo)}: triagem", erro)
        self.sem_triagem.add(grupo["grupo_id"])
        if grupo["papel"] == "EMBARCADOR":
            esperando = [caso["id"] for caso in abertos if _tem_relogio(caso)]
            if esperando:
                return [{"mensagens": [m["wa_id"] for m in novas], "destino": "CASO", "caso_id": caso_id,
                         "codigo": ""} for caso_id in esperando]
        do_dono = [m for m in novas if m["papel"] == grupo["papel"]]
        aberto = next((caso["id"] for caso in abertos if caso["assunto"] == ASSUNTO_FALHA_TRIAGEM), None)
        if not do_dono or not aberto and all(agente.nao_abre_caso(m) for m in do_dono):
            return []
        return [{"mensagens": [m["wa_id"] for m in do_dono], "destino": "CASO" if aberto else "NOVO",
                 "caso_id": aberto or -1,
                 "tipo": "EMBARCADOR" if grupo["papel"] == "EMBARCADOR" else "INTERNO",
                 "assunto": ASSUNTO_FALHA_TRIAGEM, "codigo": ""}]

    def _abrir(self, grupo: dict, item: dict) -> int:
        """O caso do assunto novo. No grupo do motorista e um caso por conversa: o assunto entra no caso aberto em que
        se falou por ultimo, em vez de abrir outro. Problema de entrega so se junta a caso de parada que ainda nao
        achou a parada: a entrega identificada tem o proprio caso, com o embarcador dela."""
        dados = {"codigo": (normalizar_codigo(item["codigo"]) or "").split(", ")[0] or None}
        if grupo["papel"] == "EMBARCADOR":
            dados["grupo_embarcador_id"] = grupo["grupo_id"]
        else:
            dados["agent_id"] = grupo["motorista"]["agent_id"]
            if item["tipo"] == "PARADA" and dados["codigo"]:
                dados |= self._parada_em_rota(grupo, dados["codigo"])
            if not dados.get("parada_id"):
                da_conversa = [caso for caso in casos.abertos_do_grupo(self.conn, grupo["grupo_id"])
                               if item["tipo"] != "PARADA" or caso["tipo"] == "PARADA" and not caso["parada_id"]]
                if da_conversa:
                    return max(da_conversa, key=lambda caso: (caso["atualizado_em"], caso["id"]))["id"]
        return casos.abrir(self.conn, tipo=item["tipo"], grupo_id=grupo["grupo_id"], assunto=item["assunto"],
                           agora=self.hora(), simulado=not self.envio_real, **dados)

    def _completar_parada(self, grupo: dict, caso_id: int, escrito: str) -> None:
        """O pedido costuma vir depois do "cheguei, ta fechado": completa o caso que abriu sem parada."""
        codigo = (normalizar_codigo(escrito) or "").split(", ")[0]
        caso = casos.obter(self.conn, caso_id)
        if not codigo or caso["tipo"] != "PARADA" or caso["parada_id"]:
            return
        dados = self._parada_em_rota(grupo, codigo)
        # parada com outro caso aberto fica so nele: dois casos avisariam o embarcador duas vezes
        if dados and not any(c["tipo"] == "PARADA" and c["parada_id"] == dados["parada_id"]
                             for c in casos.abertos_do_grupo(self.conn, grupo["grupo_id"])):
            casos.atualizar(self.conn, caso_id, **dados)

    def _parada_em_rota(self, grupo: dict, codigo: str) -> dict:
        """Colunas do caso da parada na rota em andamento do motorista; {} se nao esta la. Vale o codigo exato; sem
        ele, o numero do pedido, se uma parada so tiver esse numero."""
        marcas = ",".join("?" * len(grupo["agent_ids"]))
        paradas = [(p, (normalizar_codigo(p["codigo"]) or "").split(", ")) for p in self.conn.execute(
                "SELECT p.id, p.codigo, p.rota_id, p.sender_id, r.agent_id FROM nucleo_paradas p "
                f"JOIN nucleo_rotas r ON r.id = p.rota_id WHERE r.agent_id IN ({marcas}) AND r.data_rota = ? "
                "AND r.status = ? AND p.situacao != ? ORDER BY r.id DESC, p.ordem",
                (*grupo["agent_ids"], self.hora().date().isoformat(), banco.ROTA_EM_ROTA,
                 banco.PARADA_CANCELADA)).fetchall()]   # servico agrupado: 'PS-1, PS-2'
        achadas = [par for par in paradas if codigo in par[1]][:1]
        numero = _numero(codigo)
        if not achadas and len(numero) >= MIN_DIGITOS_NUMERO:
            achadas = [par for par in paradas if numero in map(_numero, par[1])]
        if len(achadas) != 1:
            return {}
        p, codigos = achadas[0]
        do_embarcador = ge.grupo_do_embarcador(self.conn, p["sender_id"]) or {}
        return {"codigo": codigos[0], "rota_id": p["rota_id"], "parada_id": p["id"], "sender_id": p["sender_id"],
                "agent_id": p["agent_id"], "grupo_embarcador_id": do_embarcador.get("grupo_id")}

    def _entrar_no_caso(self, grupo: dict, caso_id: int, msg: dict, marca: dict) -> None:
        """Dentro da transacao de _guardar."""
        # Hora em que foi escrita, mas nunca antes do que o agente ja fez no caso (ele le o que veio depois da ultima
        # nota) nem depois de agora.
        feito = ec._ler(self.conn.execute("SELECT MAX(quando) FROM assistente_eventos WHERE caso_id = ? "
                                          "AND tipo != 'MENSAGEM'", (caso_id,)).fetchone()[0])
        agora = self.hora()
        dados = ({} if msg["tipo"] == "texto" else {"tipo": msg["tipo"]}) | marca
        casos.registrar_evento(self.conn, caso_id, "MENSAGEM", min(max(msg["quando"], feito or msg["quando"]), agora),
                               papel=msg["papel"], autor=_autor(msg), texto=msg["texto"], dados=dados,
                               wa_id=msg["wa_id"], comitar=False)
        if msg["papel"] != "EQUIPE" or marca == _POSSIVEL:   # sem saber se e deste caso, a equipe nao o assumiu
            return
        if grupo["papel"] != "TRATATIVAS":
            casos.atualizar(self.conn, caso_id, equipe_assumiu=1, comitar=False)
            casos.cancelar_lembretes(self.conn, caso_id, agora, comitar=False)
            # ninguem mais cobra: um lembrete so (a fala nova reagenda) para o agente conferir se o caso andou
            casos.agendar_lembrete(self.conn, caso_id, agora + timedelta(minutes=MIN_ACOMPANHAR),
                                   fer.MOTIVO_ACOMPANHAR, comitar=False)
            return
        # a equipe respondeu: ninguem mais a cobra, e o relogio do embarcador volta a valer
        caso = casos.obter(self.conn, caso_id)
        if caso["situacao"] == "AGUARDANDO_EQUIPE":
            casos.atualizar(self.conn, caso_id, comitar=False,
                            situacao="AGUARDANDO_EMBARCADOR" if _tem_relogio(caso) else "ABERTO")
        casos.cancelar_lembretes(self.conn, caso_id, agora, fer.MOTIVO_TRATATIVAS, comitar=False)

    # agente ---------------------------------------------------------------------
    def _por_ver(self) -> list[int]:
        """Casos abertos com mensagem (ou possivel resposta) que nenhuma rodada do agente viu: chegou depois do ultimo
        GATILHO (gravado no comeco da rodada dele) ou ERRO. Fala da equipe so acorda quando veio do Tratativas ou
        quando nao se sabe se e deste caso. Audio do motorista nao acorda: ninguem o transcreve ainda, e o agente so
        responderia que nao ouve."""
        casos.garantir_tabelas(self.conn)
        ouvidos.garantir_tabelas(self.conn)
        return [r[0] for r in self.conn.execute(
            "SELECT e.caso_id FROM assistente_eventos e JOIN assistente_casos c ON c.id = e.caso_id "
            f"WHERE c.situacao != 'ENCERRADO' AND e.tipo IN ('MENSAGEM', '{EVENTO_BURACO}') "
            "AND e.id > COALESCE((SELECT MAX(v.id) "
            "FROM assistente_eventos v WHERE v.caso_id = e.caso_id AND v.tipo IN ('GATILHO', 'ERRO')), 0) "
            "AND NOT (e.papel = 'MOTORISTA' AND COALESCE(json_extract(e.dados_json, '$.tipo'), '') = 'audio') "
            "AND (e.papel != 'EQUIPE' OR json_extract(e.dados_json, '$.possivel_resposta') "
            "OR EXISTS (SELECT 1 FROM ouvidos_mensagens m WHERE m.wa_id = e.wa_id "
            "AND m.grupo_id = ?)) GROUP BY e.caso_id ORDER BY MIN(e.id)",
            (_tratativas(self.config)["grupo_id"],)).fetchall()]

    def rodar_com_mensagem(self) -> None:
        for caso_id in self._por_ver():
            if self.sem_ia():
                return
            self.tentar(f"caso {caso_id}", self._acordar_com_mensagem, caso_id)

    def _acordar_com_mensagem(self, caso_id: int) -> None:
        try:
            caso = casos.obter(self.conn, caso_id)
        except Exception as erro:  # noqa: BLE001
            self.falha(f"caso {caso_id}", erro)
            self._pedir_ajuda(caso_id, erro)
            return
        if self._equipe_conversando(caso):   # segue por ver: acorda na rodada em que ela ja estiver em silencio
            return
        self.acordados.add(caso_id)
        self._rodar_caso(caso, GATILHO_MENSAGENS)

    def _equipe_conversando(self, caso: dict) -> bool:
        """Se alguem da equipe escreveu no grupo de origem do caso ha menos de tempos.MIN_SILENCIO_EQUIPE (em qualquer
        assunto, com ou sem caso aberto na hora): quem esta la responde, e o agente so acompanha depois."""
        ultima = ec._ler(self.conn.execute("SELECT MAX(quando) FROM ouvidos_mensagens WHERE grupo_id = ? "
                                           "AND papel = 'EQUIPE'", (caso["grupo_id"],)).fetchone()[0])
        return ultima is not None and self.hora() - ultima < timedelta(minutes=tempos.MIN_SILENCIO_EQUIPE)

    def _rodar_caso(self, caso: dict, gatilho: str, relidos: tuple = ()) -> bool:
        """Acorda o agente. Com o relogio correndo, rele antes os grupos em que se pode ter falado do caso (o do
        embarcador, o Tratativas e o do motorista), menos os `relidos` por quem chamou. False se a
        releitura esgotou o gasto do dia: fica para depois."""
        try:
            grupo = self.grupos.get(caso["grupo_id"])
            if grupo is None:
                raise GrupoForaDaLeitura
            lido = True
            if _tem_relogio(caso):   # todos, mesmo que o primeiro falhe: a fala nova entra no caso
                lido = "EMBARCADOR" in relidos or self._reler(caso["grupo_embarcador_id"])
                lido = ("EQUIPE" in relidos or self._reler_grupos_da_equipe(caso)) and lido
            if self.sem_ia():   # a triagem da releitura tambem gasta
                return False
            assumiu, caso = caso["equipe_assumiu"], casos.obter(self.conn, caso["id"])
            if gatilho == GATILHO_MENSAGENS:
                gatilho += self._por_que(caso)
            elif caso["equipe_assumiu"] and not assumiu:   # assumiu na releitura: os lembretes ja foram cancelados
                return True
            ctx = self._contexto(caso, grupo)
            ctx.embarcador_lido = lido
            self.n["casos_rodados"] += 1
            agente.rodar_caso(ctx, gatilho, cliente=self.cliente)
        except Exception as erro:  # noqa: BLE001
            self.falha(f"caso {caso['id']}", erro)
            self._pedir_ajuda(caso["id"], erro, gatilho)
        return True

    def _por_que(self, caso: dict) -> str:
        """Complemento do gatilho de mensagem nova."""
        if caso["equipe_assumiu"]:
            return _COM_A_EQUIPE
        motivos = []
        for evento in sorted(casos.eventos(self.conn, caso["id"]), key=lambda e: e["id"], reverse=True):
            if evento["tipo"] in ("GATILHO", "ERRO"):   # dai para tras o agente ja viu
                break
            if evento["dados"].get("possivel_resposta"):
                motivos.append(_EQUIPE_PODE_TER_FALADO if fer.duvida_e_da_equipe(evento) else _PODE_TER_RESPONDIDO)
        return "".join(dict.fromkeys(motivos))

    # pedido de ajuda ------------------------------------------------------------
    def _pedir_ajuda(self, caso_id: int, erro: Exception, gatilho: str = "") -> None:
        ja_marcado = casos.tem_lembrete_pendente(self.conn, caso_id, (fer.MOTIVO_AJUDA,))
        self.conn.execute("BEGIN IMMEDIATE")   # o ERRO consome a pendencia: so com o reenvio ja marcado
        casos.registrar_evento(self.conn, caso_id, "ERRO", self.hora(), texto=type(erro).__name__, comitar=False)
        self._marcar_reenvio(caso_id)
        self.conn.commit()
        if not ja_marcado:
            self._mandar_ajuda(caso_id, gatilho)

    def _marcar_reenvio(self, caso_id: int) -> None:
        """Dentro da transacao de quem chama. O pedido que sair cancela o lembrete."""
        if not casos.tem_lembrete_pendente(self.conn, caso_id, (fer.MOTIVO_AJUDA,)):
            casos.agendar_lembrete(self.conn, caso_id, self.hora() + timedelta(minutes=MIN_REENVIAR_AJUDA),
                                   fer.MOTIVO_AJUDA, comitar=False)

    def _ajuda_recente(self, eventos: list[dict]) -> bool:
        """Se ja saiu um pedido de ajuda ha menos de MIN_REPETIR_AJUDA e a equipe ainda nao respondeu."""
        limite = ec._txt(self.hora() - timedelta(minutes=MIN_REPETIR_AJUDA))
        pedido = max((e["id"] for e in eventos if e["tipo"] == "ACAO" and e["quando"] > limite
                      and e["dados"].get("ferramenta") == "avisar_tratativas"
                      and e["texto"].startswith((TEXTO_AJUDA, TEXTO_SEM_LEITURA, *TEXTO_BURACO.values()))),
                     default=None)
        return pedido is not None and not any(e["id"] > pedido and e["tipo"] == "MENSAGEM" and e["papel"] == "EQUIPE"
                                              for e in eventos)

    def _mandar_ajuda(self, caso_id: int, gatilho: str = "") -> bool:
        """Pergunta ao Tratativas. O lembrete do reenvio (sem a IA) ja esta marcado e so sai se nao for mais preciso.
        False se nao deu para mandar."""
        try:
            recusa = self._enviar_ajuda(caso_id, gatilho)
        except Exception as erro:  # noqa: BLE001
            self.falha(f"caso {caso_id}: pedido de ajuda", erro)
            return False
        if recusa:
            logger.warning("caso %s: o pedido de ajuda ao Tratativas nao saiu (%s)", caso_id, recusa)
        else:
            casos.cancelar_lembretes(self.conn, caso_id, self.hora(), fer.MOTIVO_AJUDA)
        return not recusa

    def _enviar_ajuda(self, caso_id: int, gatilho: str) -> str | None:
        """O motivo da recusa; None se saiu ou se nao precisa sair."""
        caso, eventos = casos.obter(self.conn, caso_id), casos.eventos(self.conn, caso_id)
        if caso["situacao"] == "ENCERRADO" or self._ajuda_recente(eventos):
            return None
        causa = _causa(eventos)
        if causa["tipo"] == EVENTO_BURACO:
            return self._enviar_ajuda_do_buraco(caso, causa["dados"]["grupo"])
        ultima = next((e["texto"] or "[mensagem sem texto]" for e in reversed(eventos)
                       if e["tipo"] == "MENSAGEM" and e["papel"] in ("MOTORISTA", "EMBARCADOR")), "")
        grupo = self.grupos.get(caso["grupo_id"]) or {"papel": "", "grupo_nome": ""}
        assunto = " - ".join(t for t in (grupo["grupo_nome"], caso["codigo"], caso["assunto"]) if t)
        texto = TEXTO_SEM_LEITURA if causa["texto"] == GrupoDoEmbarcadorIlegivel.__name__ else TEXTO_AJUDA
        ctx = self._contexto(caso, grupo)
        ctx.gatilho = gatilho
        # INFORMAR nao muda a situacao: com o relogio do embarcador correndo, a falha nossa nao pode para-lo
        r = fer.avisar_tratativas(ctx, "INFORMAR" if _relogio_correndo(caso) else "PERGUNTAR", "LOGISTICA",
                                  "\n".join(t for t in (texto, assunto, ultima) if t))
        return r.get("recusado")

    def _enviar_ajuda_do_buraco(self, caso: dict, papel: str) -> str | None:
        """Um pedido so com todos os casos que o buraco daquele grupo marcou e que ainda esperam o pedido."""
        coluna = {"EMBARCADOR": "grupo_embarcador_id", "MOTORISTA": "grupo_id"}.get(papel)   # Tratativas: todos
        juntos = [caso]
        for outro in self._abertos("1 = 1"):
            if outro["id"] == caso["id"] or coluna and outro[coluna] != caso[coluna] \
                    or not casos.tem_lembrete_pendente(self.conn, outro["id"], (fer.MOTIVO_AJUDA,)):
                continue
            eventos = casos.eventos(self.conn, outro["id"])
            if _causa(eventos)["dados"].get("grupo") == papel and not self._ajuda_recente(eventos):
                juntos.append(outro)
        linhas = [" - ".join(t for t in ((self.grupos.get(c["grupo_id"]) or {}).get("grupo_nome"), c["codigo"],
                                         c["assunto"]) if t) for c in juntos]
        # INFORMAR: nenhum caso muda de situacao; cada um e acordado pela propria marca. A lista inteira so vai na
        # mensagem: o evento de cada caso guarda a linha dele (a ficha de um nao traz pedido de outro embarcador)
        r = fer._avisar_tratativas(self._contexto(caso, {"papel": ""}), "INFORMAR", "LOGISTICA",
                                   "\n".join([TEXTO_BURACO[papel], *linhas]),
                                   registro=f"{TEXTO_BURACO[papel]}\n{linhas[0]}")
        if "recusado" in r:
            return r["recusado"]
        envio = max((e for e in casos.eventos(self.conn, caso["id"]) if e["tipo"] == "ACAO"), key=lambda e: e["id"])
        self.conn.execute("BEGIN IMMEDIATE")   # o mesmo envio em todos: a resposta que o cita chega a cada um
        for outro, linha in zip(juntos[1:], linhas[1:]):
            casos.registrar_evento(self.conn, outro["id"], "ACAO", self.hora(), papel="ASSISTENTE",
                                   texto=f"{TEXTO_BURACO[papel]}\n{linha}", dados=envio["dados"],
                                   wa_id=envio["wa_id"], comitar=False)
            casos.cancelar_lembretes(self.conn, outro["id"], self.hora(), fer.MOTIVO_AJUDA, comitar=False)
        self.conn.commit()
        return None

    # lembretes ------------------------------------------------------------------
    def tratar_lembrete(self, lembrete: dict) -> None:
        caso = casos.obter(self.conn, lembrete["caso_id"])   # o lembrete anterior pode ter mudado o caso
        if caso["situacao"] == "ENCERRADO" or self._cumprir(caso, lembrete):
            casos.concluir_lembrete(self.conn, lembrete["id"], self.hora())
            self.n["lembretes"] += 1

    def _cumprir(self, caso: dict, lembrete: dict) -> bool:
        """False: o lembrete continua pendente e e tentado de novo na proxima rodada."""
        motivo = lembrete["motivo"]
        if motivo == fer.MOTIVO_AJUDA:
            self.conn.execute("BEGIN IMMEDIATE")   # troca este lembrete pelo da proxima tentativa
            casos.concluir_lembrete(self.conn, lembrete["id"], self.hora(), comitar=False)
            self._marcar_reenvio(caso["id"])
            self.conn.commit()
            self._mandar_ajuda(caso["id"])
            return True
        if motivo in _MOTIVOS_DO_RELOGIO:
            return self._cumprir_relogio(caso, lembrete)
        if motivo == fer.MOTIVO_TRATATIVAS:
            if caso["situacao"] != "AGUARDANDO_EQUIPE":
                return True
            gatilho = motivo
        elif motivo == fer.MOTIVO_PORTARIA:
            gatilho = motivo
        elif motivo == fer.MOTIVO_ACOMPANHAR:
            gatilho = f"{motivo}: a equipe respondeu ha {MIN_ACOMPANHAR} minutos e o caso segue aberto"
        elif caso["id"] in self.acordados:
            return True
        else:   # pedido pelo proprio agente: o texto dele nunca abre o gatilho
            gatilho = f"lembrete: {motivo}"
        if self.sem_ia():
            return False
        return self._rodar_caso(caso, gatilho)

    def _cumprir_relogio(self, caso: dict, lembrete: dict) -> bool:
        if not _tem_relogio(caso):
            return self._aguardar_sem_relogio(caso, lembrete)
        if caso["id"] in self.relogio_tratado:
            return True
        if not _relogio_correndo(caso):   # pergunta aberta a equipe: o relogio espera a resposta dela
            if not caso["equipe_assumiu"]:
                self._agendar_relogio(caso, lembrete["motivo"])
            return True
        acao = _passo(caso, self.hora())["acao"]
        if acao == "NADA":
            return True
        if self.sem_ia() or not self._embarcador_em_silencio(caso, lembrete):
            return False
        relidos = ("EMBARCADOR",)
        if acao == "LIBERAR":
            if fer.silencio_em_duvida(caso, casos.eventos(self.conn, caso["id"])):
                acao = "PEDIR_EQUIPE"
            elif not self._equipe_em_silencio(caso, lembrete):
                return False
            else:
                relidos += ("EQUIPE",)
        self.relogio_tratado.add(caso["id"])
        return self._rodar_caso(
            caso, _GATILHO_DO_PASSO[acao] + (_FILA_N3_N4 if caso["relogio"] in tempos.MIN_FILA else ""), relidos)

    def _aguardar_sem_relogio(self, caso: dict, lembrete: dict) -> bool:
        """Lembrete do relogio em caso sem relogio. O prazo de aguardar dado sem o embarcador avisado acorda o
        agente: ninguem mais voltaria ao caso. O resto e orfao: a ordem que decide o caso zera o relogio (e o prazo)
        e nao apaga os lembretes ja agendados."""
        ate = ec._ler(caso["aguardar_ate"])
        if lembrete["motivo"] != fer.MOTIVO_AGUARDAR or ate is not None and ate > self.hora():   # adiado
            return True
        if ate is None:   # espera sem prazo gravado (sem pedido provado): vale se nenhuma ordem veio depois dela
            ordens = [e["dados"]["ordem"] for e in casos.eventos(self.conn, caso["id"])
                      if e["tipo"] == "ACAO" and e["dados"].get("ferramenta") == "dar_ordem_final"]
            if ordens[-1:] != ["AGUARDAR"]:
                return True
        if self.sem_ia():
            return False
        return self._rodar_caso(caso, fer.MOTIVO_AGUARDAR + _SEM_RELOGIO)

    def _reler(self, grupo_id: str) -> bool:
        """Le de novo, na hora. False se nao da para saber tudo o que se disse no grupo."""
        grupo = self.grupos.get(grupo_id)
        if not grupo:
            return False
        try:
            return self.ler_grupo(grupo) and grupo["grupo_id"] not in self.sem_triagem
        except Exception as erro:  # noqa: BLE001
            self.falha(_rotulo(grupo), erro)
            return False

    def _reler_grupos_da_equipe(self, caso: dict) -> bool:
        """O Tratativas e o grupo do motorista, onde a equipe tambem escreve. Le os dois, mesmo que o primeiro falhe."""
        tratativas, leu = _tratativas(self.config)["grupo_id"], True
        if self.envio_real or tratativas in self.grupos:   # sombra: nada foi enviado la para alguem citar
            leu = self._reler(tratativas)
        # origem fora da leitura: _rodar_caso ja pede ajuda sem acordar o agente
        if caso["grupo_id"] in self.grupos and caso["grupo_id"] not in (caso["grupo_embarcador_id"], tratativas):
            leu = self._reler(caso["grupo_id"]) and leu
        return leu

    def _embarcador_em_silencio(self, caso: dict, lembrete: dict) -> bool:
        """O relogio so cobra ou libera com a certeza de que o embarcador nao respondeu."""
        leu = self._reler(caso["grupo_embarcador_id"])
        # falou: quem acorda o caso e a mensagem; o relogio fica para a proxima rodada
        if caso["id"] in self.falou or caso["grupo_embarcador_id"] in self.sem_triagem or self.teto_gasto:
            return False
        if not leu:
            self._avisar_sem_leitura(caso, lembrete, GrupoDoEmbarcadorIlegivel())
        return leu

    def _equipe_em_silencio(self, caso: dict, lembrete: dict) -> bool:
        """O relogio so libera com a certeza de que a equipe nao falou durante a rodada."""
        leu = self._reler_grupos_da_equipe(caso)
        if not leu and not self.teto_gasto:   # o gasto do dia acabou na releitura: nao e grupo ilegivel
            self._avisar_sem_leitura(caso, lembrete, GrupoDaEquipeIlegivel())
        return leu and caso["id"] not in self.falou

    def _avisar_sem_leitura(self, caso: dict, lembrete: dict, erro: Exception) -> None:
        """Pede ajuda quando o relogio esta parado ha MIN_SEM_LEITURA por falta de leitura."""
        if self.hora() - ec._ler(lembrete["quando"]) >= timedelta(minutes=MIN_SEM_LEITURA) \
                and not self._ajuda_recente(casos.eventos(self.conn, caso["id"])) \
                and not casos.tem_lembrete_pendente(self.conn, caso["id"], (fer.MOTIVO_AJUDA,)):
            self._pedir_ajuda(caso["id"], erro)

    def _agendar_relogio(self, caso: dict, motivo: str) -> None:
        agora = self.hora()
        quando = max(_passo(caso, agora)["quando"], agora + timedelta(minutes=MIN_REAGENDAR))
        casos.agendar_lembrete(self.conn, caso["id"], quando, motivo)

    def garantir_relogio(self, caso: dict) -> None:
        """Caso esperando o embarcador sempre tem lembrete do relogio: e o que tenta de novo a cobranca que nao saiu."""
        if _relogio_correndo(caso) and not casos.tem_lembrete_pendente(self.conn, caso["id"], _MOTIVOS_DO_RELOGIO):
            self._agendar_relogio(caso, fer.MOTIVO_RELOGIO)

    def reenviar_ajudas(self) -> None:
        """So os pedidos de ajuda que nao sairam: nao usam a IA, entao valem com o gasto do dia esgotado."""
        for lembrete in casos.lembretes_vencidos(self.conn, self.hora()):
            if lembrete["motivo"] == fer.MOTIVO_AJUDA:
                self.tentar(f"caso {lembrete['caso_id']}: lembrete", self.tratar_lembrete, lembrete)

    def cuidar_dos_lembretes(self) -> None:
        for lembrete in casos.lembretes_vencidos(self.conn, self.hora()):
            self.tentar(f"caso {lembrete['caso_id']}: lembrete", self.tratar_lembrete, lembrete)
        self.rodar_com_mensagem()   # a releitura do grupo do embarcador pode ter trazido resposta
        for caso in self._abertos("situacao = 'AGUARDANDO_EMBARCADOR' AND equipe_assumiu = 0"):
            self.tentar(f"caso {caso['id']}: relogio", self.garantir_relogio, caso)

    # encerramento ---------------------------------------------------------------
    def encerrar_o_que_acabou(self) -> None:
        agora = self.hora()
        self.n["encerrados"] += len(casos.encerrar_parados(self.conn, agora))
        limite = ec._txt(agora - timedelta(hours=HORAS_PARADA_SEM_ROTA))
        for caso in self._abertos("tipo = 'PARADA'"):
            acabou = caso["aberto_em"] <= limite
            if caso["rota_id"]:   # falta informar o embarcador (portaria, local fechado): segura ate o limite
                acabou = not self._em_rota(caso["rota_id"], agora) and (
                    acabou or not caso["pendente_informar_embarcador"])
            if acabou:
                casos.encerrar(self.conn, caso["id"], "ROTA_ENCERRADA", agora)
                self.n["encerrados"] += 1

    def _em_rota(self, rota_id: int, agora: datetime) -> bool:
        return self.conn.execute("SELECT 1 FROM nucleo_rotas WHERE id = ? AND data_rota = ? AND status = ?",
                                 (rota_id, agora.date().isoformat(), banco.ROTA_EM_ROTA)).fetchone() is not None


def _causa(eventos: list[dict]) -> dict:
    """O ultimo erro ou buraco de leitura do caso: diz qual pedido de ajuda mandar."""
    return next((e for e in reversed(eventos) if e["tipo"] in ("ERRO", EVENTO_BURACO)),
                {"tipo": "", "texto": "", "dados": {}})


def _rotulo(grupo: dict) -> str:
    """Para o log: o id do grupo pode trazer o telefone de quem o criou."""
    donos = grupo["agent_ids"] or grupo["sender_ids"]
    return f"grupo {grupo['papel']}" + (f" {donos}" if donos else "")


def _ler_com_papel(conn, config: dict, grupo: dict, agora: datetime, leitura: dict) -> list[dict] | None:
    novas = ouvidos.ler_novas(conn, config.get("whatsapp_notificacoes") or {}, grupo["grupo_id"], agora, **leitura)
    for msg in novas or []:
        msg["papel"] = ouvidos.papel_da_mensagem(conn, msg, grupo, config)
    return novas


def _so_contar(rodada: _Rodada, grupo: dict, leitura: dict) -> None:
    """Modo teste. A saida vai pro journal: sem nome, telefone, id nem texto."""
    novas = _ler_com_papel(rodada.conn, rodada.config, grupo, rodada.hora(), leitura)
    if novas is None:
        rodada.n["erros"] += 1
        logger.warning("%s: o gateway nao devolveu as mensagens", _rotulo(grupo))
        return
    rodada.n["grupos_lidos"] += 1
    rodada.n["mensagens"] += len(novas)
    papeis = Counter(m["papel"] for m in novas)
    print(f"[modo teste] grupo {grupo['papel']}: {len(novas)} novas "
          f"({', '.join(f'{p}={papeis[p]}' for p in casos.PAPEIS)})")


def rodar(config: dict, *, agora: datetime | None = None, modo_teste: bool = False, conn=None, listar=None,
          cliente=None, enviar=None) -> dict:
    """Uma rodada. {"desligado": True, "motivo": ...}, sem abrir o banco, quando falta chave ou config; com
    "teto_gasto": True quando o gasto do dia acabou (se ja no comeco, nada e lido e so
    saem os pedidos de ajuda pendentes); senao so as contagens. Os parametros None usam o gateway, a IA e o envio de verdade. modo_teste so conta as mensagens novas por papel: nao chama a IA, nao envia,
    nao registra e nao avanca o cursor."""
    motivo = _motivo_desligado(config)
    if motivo:
        return {"desligado": True, "motivo": motivo}
    hora = (lambda: agora) if agora else datetime.now
    leitura = {"listar": listar or ouvidos.LeituraDaSessao()}   # uma leitura da conta por rodada
    proprio = conn is None
    if proprio:
        conn = banco.conectar()
    try:
        envio_real = chaves_sistema.ligado(config, CHAVE_ENVIO)
        r = _Rodada(conn, config, envio_real, hora, cliente, enviar, leitura)
        sem_ia = not modo_teste and r.sem_ia()
        r.grupos = {g["grupo_id"]: g for g in ouvidos.grupos_lidos(conn, config, hora(), envio_real)}
        if modo_teste:
            for grupo in r.grupos.values():
                r.tentar(_rotulo(grupo), _so_contar, r, grupo, leitura)
            return dict(r.n)
        if envio_real:
            r.encerrar_sombra()
        else:
            r.encerrar_reais()
        if sem_ia:
            r.reenviar_ajudas()
            r.encerrar_o_que_acabou()   # sem a IA: o caso parado nao espera o gasto do dia voltar para encerrar
            return {"teto_gasto": True, **r.n}
        for grupo in r.grupos.values():
            r.tentar(_rotulo(grupo), r.ler_grupo, grupo)
        r.rodar_com_mensagem()
        r.cuidar_dos_lembretes()
        r.encerrar_o_que_acabou()
        return {**r.n, **({"teto_gasto": True} if r.teto_gasto else {})}
    finally:
        if proprio:
            conn.close()


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Rotina de 1 minuto do assistente do WhatsApp.")
    parser.add_argument("--modo-teste", action="store_true",
                        help="so conta as mensagens novas: sem IA, sem envio, sem registro de mensagem e sem andar "
                             "o cursor (ainda cria as tabelas e guarda o telefone dos contatos @lid)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    resultado = rodar(ch.carregar_config(), modo_teste=args.modo_teste)
    if resultado.get("desligado"):
        print(f"Assistente do WhatsApp desligado ({resultado['motivo']}): nada a fazer.")
    else:
        print("Contagens: " + ", ".join(f"{k}={v}" for k, v in resultado.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

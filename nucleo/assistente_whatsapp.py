# -*- coding: utf-8 -*-
"""
assistente_whatsapp.py

Rotina do assistente do WhatsApp (27/12/2026): le as mensagens novas dos grupos vinculados, separa por caso
(agente_whatsapp.triar), acorda o agente uma vez por caso (agente_whatsapp.rodar_caso), cuida dos lembretes
vencidos e encerra o que acabou. Quem conversa e decide e o agente, pelas ferramentas; aqui so se decide quando
ele e chamado.

Com assistente_whatsapp.envio_real desligada (sombra) nada e enviado: as ferramentas so registram o que diriam. O
cursor de leitura e o registro em ouvidos_mensagens impedem tratar a mesma mensagem duas vezes. Rede (gateway, IA,
envio) sempre fora de transacao. Log sem texto de mensagem, telefone ou id de grupo.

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
from functools import partial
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
ASSUNTO_TETO = "teto de gasto"
ASSUNTO_FALHA_TRIAGEM = "triagem falhou"
TEXTO_AJUDA = "Não consegui tratar este caso. Podem assumir?"
TEXTO_TETO = ("Atingi o teto de gasto de hoje com a IA e parei de ler os grupos e de responder. Podem acompanhar os "
              "grupos até amanhã?")

GATILHO_MENSAGENS = "mensagens novas"
_COM_A_EQUIPE = "; a equipe ja respondeu neste caso"
_FILA_N3_N4 = "; fila de nivel 3 ou 4: informe tambem o Tratativas"
_GATILHO_DO_PASSO = {"COBRAR": fer.GATILHO_COBRANCA, "LIBERAR": "tempo vencido: pode liberar",
                     "PEDIR_EQUIPE": "tempo vencido: pedir a equipe"}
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


def _enviar(conn, config: dict, grupo_id: str, texto: str, mencoes: list[str] | None) -> tuple[bool, str | None]:
    """Envio real, pelo caminho com teto, intervalo e trava de piloto. (saiu, id da mensagem). Fora do piloto nao
    manda e diz que nao saiu: o relogio do embarcador so conta aviso que chegou ao grupo dele. O Tratativas segue a
    trava (em piloto, a copia vai para o numero de teste)."""
    if grupo_id != _tratativas(config)["grupo_id"] and not notificar_whatsapp.envio_real_no_grupo(config, grupo_id):
        logger.warning("envio nao feito: grupo fora do piloto")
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


def _relogio_correndo(caso: dict) -> bool:
    return caso["situacao"] == "AGUARDANDO_EMBARCADOR" and bool(caso["relogio"] and caso["primeiro_aviso_em"])


class _Rodada:
    """`hora` e chamada a cada caso: a rodada pode durar minutos, e o relogio conta do envio."""

    def __init__(self, conn, config: dict, envio_real: bool, hora, cliente, enviar):
        self.conn, self.config, self.envio_real, self.hora = conn, config, envio_real, hora
        self.cliente, self.enviar = cliente, enviar or partial(_enviar, conn, config)
        self.n = Counter(grupos_lidos=0, mensagens=0, casos_novos=0, casos_rodados=0, lembretes=0, encerrados=0,
                         erros=0)
        self.grupos: dict[str, dict] = {}
        self.com_mensagem: dict[int, None] = {}   # casos que receberam mensagem nova, na ordem
        self.relogio_tratado: set[int] = set()    # casos que o relogio ja acordou nesta rodada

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

    # leitura --------------------------------------------------------------------
    def ler_grupo(self, grupo: dict, leitura: dict) -> None:
        novas = _ler_com_papel(self.conn, self.config, grupo, self.hora(), leitura)
        if novas is None:
            self.n["erros"] += 1
            logger.warning("%s: o gateway nao devolveu as mensagens", _rotulo(grupo))
            return
        self.n["grupos_lidos"] += 1
        de_gente = [m for m in novas if m["papel"] != "ASSISTENTE"]
        self.n["mensagens"] += len(de_gente)
        pares = self._separar(grupo, de_gente) if de_gente else []
        for caso_id, msg in sorted(pares, key=lambda par: par[1]["quando"]):
            self._entrar_no_caso(grupo, caso_id, msg)
        no_caso = {msg["wa_id"] for _, msg in pares}
        for msg in novas:   # sem guardar o texto: o que entrou em caso ja esta nos eventos dele
            tratamento = "CASO" if msg["wa_id"] in no_caso else "IGNORADA"
            ouvidos.registrar(self.conn, msg, msg["papel"], tratamento)
        if novas:   # ate a ultima lida: ler_novas pode ter segurado mensagem mais nova
            ouvidos.avancar_cursor(self.conn, grupo["grupo_id"], novas[-1]["quando"])

    def _separar(self, grupo: dict, novas: list[dict]) -> list[tuple[int, dict]]:
        """(caso, mensagem) de cada mensagem que entra num caso; a que nao aparece e ignorada."""
        if grupo["papel"] == "TRATATIVAS":   # so vale a resposta que cita uma mensagem do assistente
            citados = [(casos.caso_do_envio(self.conn, m["citada_id"]) if m["citada_id"] else None, m) for m in novas]
            return [(caso_id, m) for caso_id, m in citados if caso_id]
        abertos = casos.abertos_do_grupo(self.conn, grupo["grupo_id"])
        # no grupo do motorista a fala da equipe vale para todos os casos dele, sem triagem
        da_equipe = [m for m in novas if grupo["papel"] == "MOTORISTA" and m["papel"] == "EQUIPE"]
        pares = [(caso["id"], m) for m in da_equipe for caso in abertos]
        resto = {m["wa_id"]: m for m in novas if m not in da_equipe}
        conhecidos = {caso["id"] for caso in abertos}
        for item in self._triar(grupo, list(resto.values()), abertos):
            if item["destino"] == "IGNORAR":
                continue
            mensagens = [resto[wa_id] for wa_id in item["mensagens"]]
            if item["destino"] == "CASO":
                caso_id = item["caso_id"]
                self._completar_parada(grupo, caso_id, item["codigo"])
            else:
                caso_id = self._abrir(grupo, item)
            pares += [(caso_id, m) for m in mensagens]
            if caso_id not in conhecidos:
                conhecidos.add(caso_id)
                self.n["casos_novos"] += 1
                # a equipe ja respondeu na mesma leitura, antes de o caso existir
                comeco = min(m["quando"] for m in mensagens)
                pares += [(caso_id, m) for m in da_equipe if m["quando"] >= comeco]
        return pares

    def _triar(self, grupo: dict, novas: list[dict], abertos: list[dict]) -> list[dict]:
        """Falhou: o que o dono do grupo escreveu vira um caso, em vez de ficar em silencio."""
        try:
            return agente.triar(grupo, novas, abertos, self.config, cliente=self.cliente, conn=self.conn,
                                agora=self.hora())
        except Exception as erro:  # noqa: BLE001
            self.falha(f"{_rotulo(grupo)}: triagem", erro)
        do_dono = [m["wa_id"] for m in novas if m["papel"] == grupo["papel"]]
        tipo = "EMBARCADOR" if grupo["papel"] == "EMBARCADOR" else "INTERNO"
        return [{"mensagens": do_dono, "destino": "NOVO", "caso_id": -1, "tipo": tipo,
                 "assunto": ASSUNTO_FALHA_TRIAGEM, "codigo": ""}] if do_dono else []

    def _abrir(self, grupo: dict, item: dict) -> int:
        dados = {"codigo": (normalizar_codigo(item["codigo"]) or "").split(", ")[0] or None}
        if grupo["papel"] == "EMBARCADOR":
            dados["grupo_embarcador_id"] = grupo["grupo_id"]
        else:
            dados["agent_id"] = grupo["motorista"]["agent_id"]
            if item["tipo"] == "PARADA" and dados["codigo"]:
                dados |= self._parada_em_rota(grupo, dados["codigo"])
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

    def _entrar_no_caso(self, grupo: dict, caso_id: int, msg: dict) -> None:
        # Hora em que foi escrita, mas nunca antes do que o agente ja fez no caso (ele le o que veio depois da ultima
        # nota) nem depois de agora.
        feito = ec._ler(self.conn.execute("SELECT MAX(quando) FROM assistente_eventos WHERE caso_id = ? "
                                          "AND tipo != 'MENSAGEM'", (caso_id,)).fetchone()[0])
        quando = min(max(msg["quando"], feito or msg["quando"]), self.hora())
        casos.registrar_evento(self.conn, caso_id, "MENSAGEM", quando, papel=msg["papel"], autor=_autor(msg),
                               texto=msg["texto"], dados=None if msg["tipo"] == "texto" else {"tipo": msg["tipo"]},
                               wa_id=msg["wa_id"])
        if msg["papel"] == "EQUIPE" and grupo["papel"] != "TRATATIVAS":
            casos.atualizar(self.conn, caso_id, equipe_assumiu=1)
            casos.cancelar_lembretes(self.conn, caso_id, self.hora())
        else:
            self.com_mensagem[caso_id] = None

    # agente ---------------------------------------------------------------------
    def rodar_com_mensagem(self, caso_id: int) -> None:
        caso = casos.obter(self.conn, caso_id)
        if caso["situacao"] == "ENCERRADO":   # resposta no Tratativas a um caso que ja acabou
            logger.info("caso %s: mensagem nova em caso encerrado, so registrada", caso_id)
            return
        self._rodar_caso(caso, GATILHO_MENSAGENS + (_COM_A_EQUIPE if caso["equipe_assumiu"] else ""))

    def _rodar_caso(self, caso: dict, gatilho: str) -> None:
        ctx = self._contexto(caso, self.grupos[caso["grupo_id"]])
        self.n["casos_rodados"] += 1
        try:
            agente.rodar_caso(ctx, gatilho, cliente=self.cliente)
        except Exception as erro:  # noqa: BLE001
            self.falha(f"caso {caso['id']}", erro)
            self._pedir_ajuda(ctx, erro)

    def _pedir_ajuda(self, ctx: fer.Contexto, erro: Exception) -> None:
        ctx.caso = casos.obter(self.conn, ctx.caso["id"])
        casos.registrar_evento(self.conn, ctx.caso["id"], "ERRO", ctx.agora, texto=type(erro).__name__)
        if ctx.caso["situacao"] == "ENCERRADO":   # o agente fechou o caso antes de falhar
            return
        ultima = next((e["texto"] or "[mensagem sem texto]" for e in reversed(casos.eventos(self.conn, ctx.caso["id"]))
                       if e["tipo"] == "MENSAGEM" and e["papel"] in ("MOTORISTA", "EMBARCADOR")), "")
        assunto = " - ".join(t for t in (ctx.grupo["grupo_nome"], ctx.caso["codigo"], ctx.caso["assunto"]) if t)
        r = fer.avisar_tratativas(ctx, "PERGUNTAR", "LOGISTICA", "\n".join(
            t for t in (TEXTO_AJUDA, assunto, ultima) if t))
        if "recusado" in r:
            logger.warning("caso %s: o pedido de ajuda ao Tratativas nao saiu (%s)", ctx.caso["id"], r["recusado"])

    # lembretes ------------------------------------------------------------------
    def tratar_lembrete(self, lembrete: dict) -> None:
        caso = casos.obter(self.conn, lembrete["caso_id"])   # o lembrete anterior pode ter mudado o caso
        if caso["situacao"] != "ENCERRADO":
            if caso["grupo_id"] not in self.grupos:   # grupo saiu da leitura: espera ele voltar ou o caso encerrar
                return
            gatilho = self._gatilho(caso, lembrete["motivo"])
            if gatilho:
                self._rodar_caso(caso, gatilho)
        casos.concluir_lembrete(self.conn, lembrete["id"], self.hora())
        self.n["lembretes"] += 1

    def _gatilho(self, caso: dict, motivo: str) -> str:
        """Por que acordar o agente, ou "" para so concluir o lembrete."""
        if motivo in _MOTIVOS_DO_RELOGIO:
            # orfao: a ordem que decide o caso zera o relogio e nao apaga os lembretes ja agendados
            if not _relogio_correndo(caso) or caso["id"] in self.relogio_tratado:
                return ""
            acao = _passo(caso, self.hora())["acao"]
            if acao == "NADA":
                return ""
            self.relogio_tratado.add(caso["id"])
            return _GATILHO_DO_PASSO[acao] + (_FILA_N3_N4 if caso["relogio"] in tempos.MIN_FILA else "")
        if motivo == fer.MOTIVO_TRATATIVAS:
            return motivo if caso["situacao"] == "AGUARDANDO_EQUIPE" else ""
        if motivo == fer.MOTIVO_PORTARIA:
            return motivo
        # pedido pelo proprio agente: o texto dele nunca abre o gatilho
        return "" if caso["id"] in self.com_mensagem else f"lembrete: {motivo}"

    def garantir_relogio(self, caso: dict) -> None:
        """Caso esperando o embarcador sempre tem lembrete do relogio: e o que tenta de novo a cobranca que nao saiu."""
        if not _relogio_correndo(caso) or casos.tem_lembrete_pendente(self.conn, caso["id"], _MOTIVOS_DO_RELOGIO):
            return
        agora = self.hora()
        quando = max(_passo(caso, agora)["quando"], agora + timedelta(minutes=MIN_REAGENDAR))
        casos.agendar_lembrete(self.conn, caso["id"], quando, fer.MOTIVO_RELOGIO)

    def cuidar_dos_lembretes(self) -> None:
        for lembrete in casos.lembretes_vencidos(self.conn, self.hora()):
            self.tentar(f"caso {lembrete['caso_id']}: lembrete", self.tratar_lembrete, lembrete)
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
    "teto_gasto": True quando o gasto do dia acabou (nada e lido); senao so as contagens. Os parametros None usam o
    gateway, a IA e o envio de verdade. modo_teste so conta as mensagens novas por papel: nao chama a IA, nao envia,
    nao registra e nao avanca o cursor."""
    motivo = _motivo_desligado(config)
    if motivo:
        return {"desligado": True, "motivo": motivo}
    hora = (lambda: agora) if agora else datetime.now
    leitura = {"listar": listar} if listar else {}
    proprio = conn is None
    if proprio:
        conn = banco.conectar()
    try:
        envio_real = chaves_sistema.ligado(config, CHAVE_ENVIO)
        r = _Rodada(conn, config, envio_real, hora, cliente, enviar)
        teto = _cfg(config).get("teto_gasto_dia_usd")
        teto = TETO_GASTO_USD if teto is None else float(teto)
        if not modo_teste and casos.gasto_do_dia(conn, hora().date()) >= teto:
            r.tentar("aviso do teto de gasto", r.avisar_teto)
            return {"teto_gasto": True, **r.n}
        r.grupos = {g["grupo_id"]: g for g in ouvidos.grupos_lidos(conn, config, hora(), envio_real)}
        if modo_teste:
            for grupo in r.grupos.values():
                r.tentar(_rotulo(grupo), _so_contar, r, grupo, leitura)
            return dict(r.n)
        if envio_real:
            r.encerrar_sombra()
        for grupo in r.grupos.values():
            r.tentar(_rotulo(grupo), r.ler_grupo, grupo, leitura)
        for caso_id in list(r.com_mensagem):
            r.tentar(f"caso {caso_id}", r.rodar_com_mensagem, caso_id)
        r.cuidar_dos_lembretes()
        r.encerrar_o_que_acabou()
        return dict(r.n)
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

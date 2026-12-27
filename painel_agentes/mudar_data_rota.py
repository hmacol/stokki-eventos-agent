# -*- coding: utf-8 -*-
"""
Botao "Mudar data" do card da rota no Planejamento (Hugo, 22/12; spec
docs/superpowers/specs/2026-12-22-mudar-data-rota-design.md, "regra N" = de la).

  - Rascunho (RASCUNHO, ERRO_ENVIO, OFERTADA): muda direto no banco
    (rascunhos_rota.mudar_data). Publicada: a publicacao e retirada antes (regra 9).
    Escolhida pelo app: a data da oferta acompanha (regra 20). Sem motivo e sem
    aviso (regra 17).
  - Enviada (ENVIADO): valida TUDO antes de tocar a Vuupt (regra 7); cancela la
    (cancelar_rota_enviada), muda o dia, aplica o motorista (manter / outro /
    ofertar), reenvia (confirmar_envio_rascunhos) e, com ofertar, abre a oferta
    (regra 11). Depois que o cancelamento deu certo nada volta atras. Se a data nao
    mudou, recusa com o motivo e nenhum aviso de adiamento; se mudou, excecao vira
    aviso e o aviso da equipe (aviso_rota_adiada) sai SEMPRE (regras 14 e 16).
    Depois do reenvio a rota antiga e espelhada na hora (espelhar_rota_agora, so leitura).
    Um mudar por rascunho de cada vez (guarda de clique duplo em memoria).

Recebe o config pronto do endpoint: nao le config.yaml.

    py -3.11 -m unittest test_mudar_data_rota -v   (de dentro de painel_agentes/)
"""
import logging
import threading
from contextlib import closing
from datetime import date

import aviso_rota_adiada
import planejamento_rotas
import rascunhos_rota
import avisar_motoristas_rotas  # roteirizacao/, no sys.path pelo rascunhos_rota
from nucleo import avisos_app_whatsapp, banco as nucleo_banco, ofertas_rota_enviada
from regras import ofertas_rota
from regras import veiculos as veiculos_regras

logger = logging.getLogger(__name__)

MOTORISTAS = ("manter", "outro", "ofertar")
OFERTA_NAO_ABERTA = "oferta não aberta: clique Ofertar para motoristas no card"

# Guarda de clique duplo (o painel roda num processo so): um mudar por rascunho de cada vez.
_EM_ANDAMENTO: set[int] = set()
_TRAVA_ANDAMENTO = threading.Lock()


def _data_br(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m")


def _recusa(erro: str) -> dict:
    return {"ok": False, "erro": erro}


def _carros_em_rodizio(config: dict | None, dia: date) -> list[int]:
    """Regra 24: vehicle_id dos carros com a placa no rodizio no novo dia. Sem a lista
    (sem config, Vuupt fora) nenhum: a janela so deixa de avisar."""
    if not config:
        logger.warning(f"Mudar data: sem config, carros em rodizio de {dia} nao lidos")
        return []
    try:
        return [v["vehicle_id"] for v in planejamento_rotas.seletor_veiculos(config, dia) if v.get("rodizio_no_dia")]
    except Exception as e:  # noqa: BLE001 -- e so aviso: a checagem nunca falha por isso
        logger.warning(f"Mudar data: carros em rodizio de {dia} nao lidos: {e}")
        return []


def _tem_centro_expandido(rascunho: dict) -> bool:
    """Regra 24: alguma parada no Centro Expandido (mesma conta do aviso de troca de carro do card)."""
    try:
        copia = {"paradas": rascunho["paradas"]}
        planejamento_rotas._anotar_centro_expandido([copia])
        return bool(copia["tem_centro_expandido"])
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Rascunho {rascunho.get('id')}: Centro Expandido nao conferido: {e}")
        return False


def checar(rascunho_id: int, data: str, hoje: date | None = None, config: dict | None = None) -> dict:
    """O que a janela mostra ao escolher o dia (nada trava): pedidos de dia fixo fora do
    dia de visita, pedidos agendados pra outra data, escolha pelo app, publicacao e, pro
    aviso de rodizio (regra 24), os carros em rodizio no novo dia e se a rota passa no
    Centro Expandido. So le."""
    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
    if not rascunho:
        return _recusa("Rota não encontrada.")
    try:
        nova = date.fromisoformat(str(data))
    except ValueError:
        return _recusa(f"Data inválida: {data}")
    try:
        rascunhos_rota.validar_nova_data(rascunho["data_alvo"], nova, hoje)
    except ValueError as e:
        return _recusa(str(e))
    janela = planejamento_rotas.checar_reagendamento_dia_fixo(
        [p["service_id"] for p in rascunho["paradas"]], nova.isoformat(), com_agendados=True)
    if not janela.get("ok"):
        return _recusa(janela.get("erro") or "A checagem do novo dia falhou.")
    oferta = ofertas_rota.buscar_por_rascunho(rascunho_id)
    status = rascunho["status"]
    return {"ok": True, "status": status, "motorista_nome": rascunho.get("motorista_nome"),
            "fora_do_dia": janela["fora_do_dia"], "agendados": janela["agendados"],
            "escolhida_pelo_app": (status != rascunhos_rota.STATUS_ENVIADO
                                   and bool(oferta and oferta["status"] == "ESCOLHIDA")),
            "publicada": status == rascunhos_rota.STATUS_OFERTADA or bool(rascunho.get("oferta_agendada_em")),
            "carros_em_rodizio": _carros_em_rodizio(config, nova),
            "tem_centro_expandido": _tem_centro_expandido(rascunho)}


def mudar(rascunho_id: int, nova_data: date, *, usuario: str, config: dict, motivo: str = "",
          motorista: str = "manter", agent_id: int | None = None, vehicle_id: int | None = None,
          motorista_nome: str | None = None, avisar_embarcadores: bool = False, hoje: date | None = None) -> dict:
    """Recusa = {"ok": False, "erro"}. Rascunho = {"ok", "tipo": "rascunho", "de", "para", "nome", "avisos"}.
    Enviada = idem com "tipo": "enviada", "reenvio", "sairam", "oferta" e "aviso".
    Segundo pedido pro mesmo rascunho enquanto o primeiro roda: recusado sem ler nem tocar nada."""
    with _TRAVA_ANDAMENTO:
        if rascunho_id in _EM_ANDAMENTO:
            return _recusa("Esta rota já está mudando de data: aguarde terminar.")
        _EM_ANDAMENTO.add(rascunho_id)
    try:
        return _mudar(rascunho_id, nova_data, usuario=usuario, config=config, motivo=motivo, motorista=motorista,
                      agent_id=agent_id, vehicle_id=vehicle_id, motorista_nome=motorista_nome,
                      avisar_embarcadores=avisar_embarcadores, hoje=hoje)
    finally:
        with _TRAVA_ANDAMENTO:
            _EM_ANDAMENTO.discard(rascunho_id)


def _mudar(rascunho_id, nova_data, *, usuario, config, motivo, motorista, agent_id, vehicle_id, motorista_nome,
           avisar_embarcadores, hoje) -> dict:
    rascunho = rascunhos_rota.buscar_rascunho(rascunho_id)
    if not rascunho:
        return _recusa("Rota não encontrada.")
    if rascunho["status"] == rascunhos_rota.STATUS_ENVIADO:
        return _mudar_enviada(rascunho, nova_data, usuario=usuario, config=config, motivo=motivo,
                              motorista=motorista, agent_id=agent_id, vehicle_id=vehicle_id,
                              motorista_nome=motorista_nome, avisar_embarcadores=avisar_embarcadores, hoje=hoje)
    return _mudar_rascunho(rascunho, nova_data, usuario, config, hoje)


# -- rascunho -----------------------------------------------------------------

def _mudar_rascunho(rascunho: dict, nova_data: date, usuario: str, config: dict, hoje: date | None) -> dict:
    rid = rascunho["id"]
    try:   # antes de retirar a publicacao: dia recusado nao pode custar a oferta
        rascunhos_rota.validar_nova_data(rascunho["data_alvo"], nova_data, hoje)
        rascunhos_rota._recusar_se_lalamove_com_corrida(rascunho)
    except ValueError as e:
        return _recusa(str(e))
    avisos = []
    if rascunho["status"] == rascunhos_rota.STATUS_OFERTADA:
        despublicada = planejamento_rotas.despublicar_oferta_rascunho(rid)
        if not despublicada["ok"]:
            return _recusa(despublicada["erro"])
        avisar_motoristas_rotas.push_ofertas_vps(config.get("confirmacao_rotas", {}))
        avisos.append(f"A publicação para motoristas foi retirada: publique de novo em {nova_data:%d/%m}.")
    try:
        mudanca = rascunhos_rota.mudar_data(rid, nova_data, usuario, hoje=hoje)
    except ValueError as e:
        return _recusa(str(e) + (" A publicação para motoristas já foi retirada." if avisos else ""))
    avisos += mudanca["avisos"]
    escolhida = ofertas_rota.mudar_data_oferta(rid, nova_data.isoformat())
    if escolhida:
        avisar_motoristas_rotas.push_ofertas_vps(config.get("confirmacao_rotas", {}))
        quem = rascunho.get("motorista_nome") or f"agente {escolhida['escolhido_por']}"
        avisos.append(f"{quem} escolheu esta rota pelo app para {_data_br(mudanca['de'])} (dia antigo): "
                      f"avise a mudança.")
    return {"ok": True, "tipo": "rascunho", "de": mudanca["de"], "para": mudanca["para"],
            "nome": mudanca["nome"], "avisos": avisos}


# -- enviada ------------------------------------------------------------------

def _validar_enviada(rascunho: dict, nova_data: date, config: dict, motivo: str, motorista: str,
                     agent_id, vehicle_id, motorista_nome, hoje) -> str | None:
    """Passos 1 a 3: texto da recusa, ou None. Nada aqui escreve na Vuupt."""
    if not motivo:
        return "Informe o motivo da mudança de data."
    try:
        rascunhos_rota.validar_nova_data(rascunho["data_alvo"], nova_data, hoje)
    except ValueError as e:
        return str(e)
    if motorista not in MOTORISTAS:
        return "Escolha o que fazer com o motorista: manter, direcionar para outro ou ofertar para motoristas."
    if motorista == "manter" and not rascunho.get("agent_id"):
        return "A rota não tem motorista para manter."
    if motorista == "outro" and not agent_id:
        return "Escolha o motorista."
    if motorista == "ofertar" and not ofertas_rota_enviada.config_ofertas(config)["ativo"]:
        return "Divulgação de rotas desligada (api_motorista.rota_sem_aceite.ativo). Ligue na tela Liberações."
    try:
        rascunhos_rota._recusar_se_lalamove_com_corrida(rascunho)
    except ValueError as e:
        return str(e)
    if motorista != "ofertar" and veiculos_regras.trava_sem_carro_ligada(config):
        # o reenvio barraria depois do cancelamento: recusa aqui, antes
        alvo = rascunho if motorista == "manter" else {"agent_id": agent_id, "vehicle_id": vehicle_id,
                                                        "motorista_nome": motorista_nome}
        return veiculos_regras.verificar_carro(alvo, planejamento_rotas.placas_veiculos_vuupt(config))
    return None


def _rota_antiga(rascunho_id: int) -> dict | None:
    """Rota do nucleo da rota que vai ser cancelada (o adiamento e registrado nela)."""
    try:
        with closing(nucleo_banco.conectar()) as conn:
            rota = ofertas_rota_enviada.rota_do_rascunho(conn, rascunho_id)
            return dict(rota) if rota else None
    except Exception as e:  # noqa: BLE001 -- sem ela o motorista recebe "cancelada" em vez de "adiada"
        logger.warning(f"Rascunho {rascunho_id}: rota do nucleo nao lida antes de mudar a data: {e}")
        return None


def _registrar_adiamento(rota_id: int, para: str) -> list[str]:
    """Motorista mantido recebe "adiada" em vez de "cancelada" (regra 21). Conexao nova:
    registrar_adiamento roda executescript, que commita qualquer escrita pendente."""
    try:
        with closing(nucleo_banco.conectar()) as conn:
            avisos_app_whatsapp.registrar_adiamento(conn, rota_id, para)
            conn.commit()
        return []
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Rota {rota_id} do nucleo: adiamento nao registrado: {e}")
        return [f"Aviso de rota adiada ao motorista não registrado ({e}): ele pode receber \"rota cancelada\"."]


def _desfazer_adiamento(rota_id: int) -> list[str]:
    """Reenvio falhou: a rota nao volta pro motorista, entao o aviso volta a ser "cancelada" (A1)."""
    try:
        with closing(nucleo_banco.conectar()) as conn:
            avisos_app_whatsapp.desfazer_adiamento(conn, rota_id)
            conn.commit()
        return []
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Rota {rota_id} do nucleo: adiamento nao desfeito: {e}")
        return [f"Aviso de rota adiada não desfeito ({e}): o motorista pode receber \"rota adiada\"."]


def _oferta_acompanha(rid: int, para: str, config: dict) -> list[str]:
    """Rota enviada escolhida pelo app, com o motorista mantido: a oferta acompanha a data (A5)."""
    try:
        if ofertas_rota.mudar_data_oferta(rid, para):
            avisar_motoristas_rotas.push_ofertas_vps(config.get("confirmacao_rotas", {}))
        return []
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Rascunho {rid}: oferta escolhida pelo app nao acompanhou a data {para}: {e}")
        return [f"A escolha pelo app não acompanhou a nova data ({e}): confira em Minhas ofertas do motorista."]


def _espelhar_rota_antiga(token: str, vuupt_route_id) -> list[str]:
    """Tira a rota cancelada do nucleo (e do app) na hora, sem esperar o espelho :15/:45 (A2). So leitura da Vuupt."""
    try:
        from nucleo import sincronizar_vuupt
        if sincronizar_vuupt.espelhar_rota_agora(token, vuupt_route_id):
            return []
    except Exception as e:  # noqa: BLE001 -- espelhar_rota_agora nao levanta; defesa
        logger.warning(f"Rota {vuupt_route_id}: espelho imediato da rota antiga falhou: {e}")
    return ["A rota antiga pode continuar aparecendo no app do motorista por até 30 minutos "
            "(o espelho imediato falhou)."]


def _sairam(envio: dict) -> dict:
    """Pedidos que o reenvio tirou da rota (voltaram ao pool), com o motivo (regra 19)."""
    sairam = {c: "não liberado na Stokki" for c in envio.get("codigos_nao_prontos") or []}
    sairam.update({c: rascunhos_rota._FECHADO_NO_NUCLEO.get(s, s)
                   for c, s in (envio.get("codigos_fechados") or {}).items()})
    sairam.update(envio.get("codigos_sem_servico") or {})
    sairam.update({c: "cliente (CNPJ) sem classificação" for c in envio.get("codigos_sem_classificacao") or {}})
    sairam.update({c: "já estava em outra rota" for c in envio.get("codigos_removidos") or []})
    return sairam


def _ofertar(rascunho_id: int, vuupt_route_id, usuario: str, config: dict) -> dict:
    """Abre a oferta na rota NOVA do nucleo (regra 11). A rota mais nova do rascunho ainda
    ser a cancelada (espelho falhou) conta como ausente."""
    try:
        with closing(nucleo_banco.conectar()) as conn:
            rota = ofertas_rota_enviada.rota_do_rascunho(conn, rascunho_id)
            if rota is None or rota["vuupt_route_id"] != vuupt_route_id:
                return {"ok": False, "erro": OFERTA_NAO_ABERTA}
            resultado = ofertas_rota_enviada.ofertar_pela_equipe(
                conn, rota["id"], usuario, config.get("google_maps", {}).get("api_key", ""))
    except Exception:  # noqa: BLE001
        logger.exception(f"Rascunho {rascunho_id}: oferta da rota reenviada nao aberta")
        return {"ok": False, "erro": OFERTA_NAO_ABERTA}
    if not resultado.get("ok"):
        return {"ok": False, "erro": resultado.get("erro") or OFERTA_NAO_ABERTA}
    return {"ok": True}


def _mudar_enviada(rascunho: dict, nova_data: date, *, usuario, config, motivo, motorista, agent_id,
                   vehicle_id, motorista_nome, avisar_embarcadores, hoje) -> dict:
    rid = rascunho["id"]
    motivo = " ".join(str(motivo or "").split())[:300]
    erro = _validar_enviada(rascunho, nova_data, config, motivo, motorista, agent_id, vehicle_id,
                            motorista_nome, hoje)
    if erro:
        return _recusa(erro)

    # 4. o retrato e `rascunho` (de antes); a rota antiga do nucleo so importa pra quem fica.
    # "Outro" com o MESMO motorista conta como manter pro adiamento (A6), com o carro escolhido.
    fica = motorista == "manter" or (motorista == "outro"
                                     and str(agent_id or "") == str(rascunho.get("agent_id") or ""))
    if motorista == "outro":
        quem = motorista_nome or f"agente {agent_id}"
    else:
        quem = rascunho.get("motorista_nome") or f"agente {rascunho.get('agent_id')}"
    rota_antiga = _rota_antiga(rid) if fica else None

    # 5. unica recusa depois da validacao: a Vuupt (rota iniciada, falha) -- nada mudou
    cancelamento = rascunhos_rota.cancelar_rota_enviada(rid, config.get("vuupt_api", {}).get("token", ""))
    if not cancelamento.get("ok"):
        return _recusa(cancelamento.get("erro") or "A Vuupt não cancelou a rota.")

    # 6. a rota ja saiu da Vuupt. Data que nao mudou = nenhum aviso de adiamento (regra 16)
    de, para = rascunho["data_alvo"], nova_data.isoformat()
    try:
        mudanca = rascunhos_rota.mudar_data(rid, nova_data, usuario, motivo=motivo, hoje=hoje)
    except Exception as e:  # noqa: BLE001
        logger.exception(f"Rascunho {rid}: cancelado na Vuupt, mas a data nao mudou ({de} -> {para})")
        return _recusa(f"A rota foi cancelada na Vuupt, mas a data não mudou: {str(e).rstrip('.')}. "
                       f"Ela está em Pendentes de envio de {_data_br(de)}.")

    # 7 a 9. daqui nada volta atras, excecao vira aviso
    nome, avisos, sairam, oferta, reenvio = mudanca["nome"], list(mudanca["avisos"]), {}, None, None
    if fica and rota_antiga is None:
        avisos.append(f"Não achei a rota antiga no núcleo: {quem} pode receber \"rota cancelada\" "
                      f"em vez de \"rota adiada\".")
    if fica:
        avisos += _oferta_acompanha(rid, para, config)
    adiamento_registrado, vuupt_route_id_novo = False, None
    try:
        # excecao na troca para aqui: nunca reenvia com o motorista errado
        if motorista == "outro":
            rascunhos_rota.trocar_motorista(rid, agent_id, vehicle_id, motorista_nome)
        elif motorista == "ofertar":
            rascunhos_rota.trocar_motorista(rid, None, None, None)
        if fica and rota_antiga is not None:
            erro_adiamento = _registrar_adiamento(rota_antiga["id"], para)
            adiamento_registrado = not erro_adiamento
            avisos += erro_adiamento
        envio = planejamento_rotas.confirmar_envio_rascunhos([rid], config)[0]
        reenvio = {"ok": bool(envio.get("ok"))}
        for campo in ("erro", "aviso"):
            if envio.get(campo):
                reenvio[campo] = envio[campo]
        sairam = _sairam(envio)
        vuupt_route_id_novo = envio.get("vuupt_route_id")
    except Exception as e:  # noqa: BLE001
        logger.exception(f"Rascunho {rid}: falha depois do cancelamento na Vuupt (mudar data {de} -> {para})")
        avisos.append(f"Erro depois do cancelamento na Vuupt: {e}")
        if reenvio is None:
            reenvio = {"ok": False, "erro": str(e)}

    # A4 (regra 12): o erro fica no card. O enviar_rascunho que devolve ok falso ja marca (ERRO_ENVIO);
    # excecao na troca/no reenvio (ou a que o confirmar_envio_rascunhos engole) deixa RASCUNHO sem erro.
    if not reenvio["ok"]:
        try:
            if (rascunhos_rota.buscar_rascunho(rid) or {}).get("status") == rascunhos_rota.STATUS_RASCUNHO:
                rascunhos_rota.marcar_erro_envio(rid, reenvio.get("erro") or "Reenvio falhou sem detalhe.")
        except Exception as e:  # noqa: BLE001
            logger.exception(f"Rascunho {rid}: erro do reenvio nao gravado no card")
            avisos.append(f"O erro do reenvio não foi gravado no card ({e}).")

    # A1. reenvio falho: a rota nao volta pro motorista mantido, o aviso dele volta a ser "cancelada"
    if fica and not reenvio["ok"]:
        if adiamento_registrado:
            avisos += _desfazer_adiamento(rota_antiga["id"])
        avisos.append(f"O reenvio falhou: {quem} vai receber \"rota cancelada\" "
                      f"(e \"nova rota\" quando ela for reenviada).")

    # A2. a rota antiga sai do nucleo (e do app) agora, depois do A1 e antes da oferta e do aviso da equipe
    if rascunho.get("vuupt_route_id"):
        avisos += _espelhar_rota_antiga(config.get("vuupt_api", {}).get("token", ""), rascunho["vuupt_route_id"])

    if motorista == "ofertar" and reenvio["ok"]:
        oferta = _ofertar(rid, vuupt_route_id_novo, usuario, config)

    # 10. aviso da equipe: sempre que a data mudou, com o que aconteceu
    if not reenvio["ok"]:
        desfecho = (f"REENVIO FALHOU: {reenvio.get('erro') or 'sem detalhe'} "
                    f"(rota em Pendentes de envio de {_data_br(para)})")
    elif motorista == "ofertar":
        oferta = oferta or {"ok": False, "erro": OFERTA_NAO_ABERTA}
        desfecho = ("reenviada sem motorista e ofertada aos motoristas" if oferta["ok"]
                    else f"reenviada sem motorista; {oferta['erro']}")
    else:
        desfecho = f"reenviada para {quem}"
    try:
        aviso = aviso_rota_adiada.avisar(rascunho, de, para, motivo, usuario, config,
                                         avisar_embarcadores=avisar_embarcadores, desfecho=desfecho, sairam=sairam)
    except Exception as e:  # noqa: BLE001 -- avisar nao levanta; defesa pra resposta sair igual
        logger.exception(f"Rascunho {rid}: aviso de rota adiada falhou")
        aviso = {"grupo": False, "embarcadores": [], "erro": str(e)}
    return {"ok": True, "tipo": "enviada", "de": de, "para": para, "nome": nome, "reenvio": reenvio,
            "sairam": sairam, "oferta": oferta, "aviso": aviso, "avisos": avisos}

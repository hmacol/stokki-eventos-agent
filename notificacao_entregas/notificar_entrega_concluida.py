# -*- coding: utf-8 -*-
"""
notificacao_entregas/notificar_entrega_concluida.py

E-mail por PEDIDO pro embarcador assim que a entrega é concluída na
Vuupt -- sucesso (com o canhoto em PDF anexo, se houver) ou falha (com o
motivo). Pedido do Hugo, 17/09; substitui o e-mail de "finalizado" da
Vuupt. Especificação: DOC_EXECUCAO_CLAUDE_NOTIFICACAO_ENTREGAS.md.

Roda a cada 5 min (infra/stokki-notificar-entregas.timer). O estado por
serviço (fingerprint_notificacao_entrega.py) garante 1 e-mail por pedido.

Travas (config.yaml -> notificacao_entregas, defaults seguros):
  - ativo: false        -> só registra IGNORADO (ligar vale dali pra frente)
  - forcar_destino: hugo@ -> todo e-mail vai só pra ele, com faixa "iria para X"
Envio real ao embarcador = ativo: true E forcar_destino: "".

A tela de Notificacoes (controle_notificacoes.py, tipo "entrega_concluida")
vale POR CIMA dessas travas quando tem linha: LIGADO envia de verdade,
PILOTO manda so pro piloto (estado PILOTO, final), DESLIGADO consome o evento
como IGNORADO ("tela: ..."). Sem linha ou com erro de leitura, vale o config.

--modo-teste ignora a flag `ativo`, manda no máximo --limite e-mails pra
hugo@ e NÃO grava nada no banco.

COMO USAR:
    py -3.11 notificacao_entregas/notificar_entrega_concluida.py --modo-teste
    py -3.11 notificacao_entregas/notificar_entrega_concluida.py --modo-teste --pedido PS-36327
    py -3.11 notificacao_entregas/notificar_entrega_concluida.py
"""
import argparse
import logging
import re
import sqlite3
import sys
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

_RAIZ_LOCAL = Path(__file__).parent
_RAIZ_PROJETO = _RAIZ_LOCAL.parent
if str(_RAIZ_PROJETO) not in sys.path:
    sys.path.insert(0, str(_RAIZ_PROJETO))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import chaves_sistema  # noqa: E402
import controle_notificacoes  # noqa: E402
from notificacao_entregas import fingerprint_notificacao_entrega as fp  # noqa: E402
from notificacao_entregas import regras_entrega as regras  # noqa: E402
from notificacao_entregas import situacao_canhoto as sc  # noqa: E402
from notificacao_entregas.montar_email_entrega import (  # noqa: E402
    dados_do_servico, montar_assunto, montar_assunto_canhoto, montar_html, montar_html_canhoto,
)
from nucleo import canhotos_manuais  # noqa: E402
from retiradas.regras_retirada import eh_servico_retirada  # noqa: E402

logger = logging.getLogger("notificar_entregas")

EMAIL_TESTE = "hugo@freshlogbr.com"
REPLY_TO = "entregas@freshlogbr.com"
PORTAL_URL_PADRAO = "https://app.freshhub.com.br/cliente"
# Gmail recusa mensagem acima de 25 MB (e o base64 infla ~33%).
MAX_BYTES_ANEXO = 15 * 1024 * 1024
# Teto por rodada: se o timer ficou parado, a fila escoa em algumas
# rodadas em vez de uma rajada só (o que sobra entra na próxima).
MAX_ENVIOS_POR_RODADA = 60
LIMITE_MODO_TESTE = 3
PAUSA_ENTRE_ENVIOS_SEG = 1.0
# Canhoto pendente mais velho que isso fecha sem enviar (spec, Parte 3).
DIAS_PENDENCIA_CANHOTO = 30
# Buscas de servico na Vuupt por rodada para os canhotos pendentes: pendencia OK cujo PDF
# nao sai busca de novo a cada 5 min; o que passar fica para a rodada seguinte.
MAX_BUSCAS_SERVICO_POR_RODADA = 10


def _configurar_log() -> None:
    (_RAIZ_LOCAL / "dados").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(_RAIZ_LOCAL / "dados" / "notificar_entregas.log", encoding="utf-8"),
        ],
    )


def _carregar_config() -> dict:
    import yaml
    with open(_RAIZ_PROJETO / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ── Banco ──────────────────────────────────────────────────────────────────────

def carregar_embarcadores(conn: sqlite3.Connection) -> dict[int, dict]:
    """sender_id -> {"nome","emails","notificar_email","fator_ponderado"} a
    partir de `interno`. Um embarcador pode ter mais de uma linha (filiais
    com o mesmo sender_id): os e-mails são unidos, sem repetir; basta uma
    linha com notificar_email=0 pra ninguém daquele sender receber."""
    embs: dict[int, dict] = {}
    for row in conn.execute(
            "SELECT sender_id, cnpj_embarcador, nome_remetente, apelido, email, notificar_email, fator_ponderado "
            "FROM interno WHERE sender_id IS NOT NULL ORDER BY cnpj_embarcador"):
        emails = [e.strip() for e in re.split(r"[,;\t]+", row["email"] or "") if e.strip() and "@" in e]
        notificar = 1 if row["notificar_email"] is None else int(row["notificar_email"])
        atual = embs.setdefault(int(row["sender_id"]), {
            "nome": "", "emails": [], "notificar_email": 1, "fator_ponderado": row["fator_ponderado"]})
        atual["nome"] = atual["nome"] or row["apelido"] or row["nome_remetente"] or ""
        # cnpj vem do cadastro (nao so das preferencias): a excecao BLOQUEADO da
        # tela precisa dele mesmo se o modulo de preferencias falhar.
        atual["cnpj"] = re.sub(r"\D", "", row["cnpj_embarcador"] or "")
        atual["emails"] += [e for e in emails if e not in atual["emails"]]
        atual["notificar_email"] = min(atual["notificar_email"], notificar)
    return embs


def aplicar_preferencias(embs: dict[int, dict], db_path: Path) -> dict[int, dict]:
    """Sobrepoe as preferencias do portal do cliente (botao Notificacoes,
    preferencias_notificacao.py, tipo "entrega_concluida"): e-mail proprio
    de notificacoes e a chave liga/desliga do cliente. Tolerante de
    proposito: sem o modulo (ainda nao deployado) ou com erro nele, vale o
    cadastro da `interno` -- a rotina de 5 min nao pode cair por isso.

    interno.notificar_email = 0 (Hugo, 17/09): nao e veto pra este e-mail, o
    embarcador so NASCE com a chave desmarcada e liga sozinho no portal."""
    try:
        import preferencias_notificacao
        prefs = preferencias_notificacao.carregar_embarcadores("entrega_concluida", db_path=db_path)
    except Exception as e:
        logger.warning(f"Preferencias de notificacao indisponiveis ({e}) -- usando so o cadastro interno.")
        return embs
    for sender_id, emb in embs.items():
        pref = prefs.get(sender_id)
        if pref:
            emb["emails"] = pref.get("emails") or emb["emails"]
            emb["desligado"] = bool(pref.get("desligado"))
            emb["cnpj"] = pref.get("cnpj") or emb.get("cnpj")
            # Com as preferencias no ar, interno.notificar_email = 0 nao e veto:
            # so faz a chave nascer desmarcada (ja embutido em "desligado"). Sem
            # o modulo, a coluna segue bloqueando -- nao ha como o cliente optar.
            emb["notificar_email"] = 1
    return embs


def buscar_nf_no_banco(conn: sqlite3.Connection, codigo: str) -> str:
    """Número(s) da NF do pedido -- mesma fonte da coluna NF do portal
    (documentos_processados). Vazio se não achar; nunca trava o envio."""
    try:
        rows = conn.execute(
            "SELECT DISTINCT numero_nf FROM documentos_processados "
            "WHERE status='ENVIADO' AND tipo='Nota Fiscal' AND numero_nf IS NOT NULL AND codigo_pedido = ?",
            (regras.codigo_base(codigo),)).fetchall()
        return ", ".join(sorted(str(r[0]) for r in rows if r[0]))
    except sqlite3.Error as e:
        logger.warning(f"NF de {codigo} indisponivel: {e}")
        return ""


def canhoto_pdf(servico: dict | None, config: dict, pasta: Path, reserva) -> Path | None:
    """Anexo do e-mail: o comprovante proprio (comprovante_entrega/, 17/11).
    Se a foto nao baixar ou a geracao falhar, vale o PDF da Vuupt (`reserva`)."""
    if servico:
        try:
            from comprovante_entrega import gerar_comprovante
            pdf = gerar_comprovante.salvar_com_foto(servico, config, pasta)
            if pdf:
                return pdf
        except Exception:
            logger.exception(f"Comprovante proprio de {servico.get('code')} falhou -- usando o PDF da Vuupt.")
    return reserva()


# ── Núcleo ─────────────────────────────────────────────────────────────────────

def _ordem_modo_teste(servicos: list[dict]) -> list[dict]:
    """Amostra do modo teste: mais recentes primeiro, com 1 falha na
    frente (se houver) pra sempre dar pra ver os dois layouts."""
    recentes = sorted(servicos, key=lambda s: s.get("completed_at") or "", reverse=True)
    falhas = [s for s in recentes if s.get("status_done") == "failed"]
    return falhas[:1] + [s for s in recentes if s not in falhas[:1]]


def processar(servicos: list[dict], *, embarcadores: dict[int, dict], cfg: regras.ConfigEntregas,
              agora: datetime, conn: sqlite3.Connection, enviar, baixar_canhoto, buscar_nf,
              portal_url: str, promete_email_reenvio: bool, modo_teste: bool = False,
              max_envios: int = MAX_ENVIOS_POR_RODADA, forcar_pedido: bool = False,
              dormir=time.sleep, db_path=None, situacao_canhoto=None, canhoto_manual=None) -> dict:
    """
    Decide e envia. Dependências injetadas (testável sem rede):
      enviar(destinatarios, assunto, corpo_html, cc=, anexos=, cabecalhos_extra=) -> bool
      baixar_canhoto(checklist_id, codigo) -> Path | None
      buscar_nf(codigo) -> str
    forcar_pedido (só com modo_teste, --pedido): ignora a idade da entrega
    e a espera do canhoto.
    db_path: banco do controle da tela de Notificacoes (None = dados.db).
    situacao_canhoto(servico) -> str e canhoto_manual(codigo) -> Path | None: só com a chave
    notificacao_entregas.validacao_canhoto.ativo (os dois None = desligada, e-mail de hoje).
    """
    c = {"vistos": len(servicos), "enviados": 0, "com_canhoto": 0, "sem_canhoto": 0, "falhas_de_entrega": 0,
         "retiradas": 0,
         "aguardando_canhoto": 0, "ignorados": 0, "sem_destinatario": 0, "falhas_envio": 0, "adiados": 0,
         "pilotos": 0, "erros_definitivos": []}

    if modo_teste:
        cfg = replace(cfg, ativo=True, forcar_destino=EMAIL_TESTE, embarcadores_piloto=[])
        if forcar_pedido:
            cfg = replace(cfg, max_atraso_horas=24 * 3650, espera_canhoto_min=0)
        estados_atuais: dict[int, str] = {}
        fila = _ordem_modo_teste(servicos)
    else:
        estados_atuais = fp.estados(conn, [s.get("id") for s in servicos])
        fila = sorted(servicos, key=lambda s: s.get("completed_at") or "")

    def _registrar(servico, estado, **kw):
        if not modo_teste:
            fp.registrar(conn, servico, estado, **kw)

    for servico in fila:
        sid = servico.get("id")
        codigo = regras.codigo_limpo(servico.get("code"))
        estado_atual = estados_atuais.get(sid)
        embarcador = embarcadores.get(servico.get("sender_id"))
        # Tela de Notificacoes: so quando ha linha dela (origem "tela"); o modo
        # teste a ignora. Sem linha/erro de leitura vale o config, como sempre.
        cfg_item, bloqueio_tela, piloto_tela = cfg, None, False
        if not modo_teste and estado_atual not in regras.ESTADOS_FINAIS:
            tela = controle_notificacoes.decidir(
                "entrega_concluida", (embarcador or {}).get("cnpj"), db_path=db_path,
                fallback_acao=controle_notificacoes.acao_do_config(cfg.ativo, cfg.forcar_destino),
                fallback_piloto=cfg.forcar_destino)
            if tela.origem == "tela":
                if tela.acao == "NAO":
                    bloqueio_tela = tela.motivo
                else:
                    piloto_tela = tela.acao == "PILOTO"
                    cfg_item = replace(cfg, ativo=True, embarcadores_piloto=[],
                                       forcar_destino=tela.destino_piloto if piloto_tela else "")
        d = regras.decidir(servico, embarcador, cfg_item, agora, estado_atual, bloqueio_tela=bloqueio_tela)

        if d.acao == regras.NADA:
            continue
        if d.acao == regras.IGNORAR:
            c["ignorados"] += 1
            _registrar(servico, regras.ESTADO_IGNORADO, motivo=d.motivo)
            continue
        if d.acao == regras.SEM_DESTINATARIO:
            c["sem_destinatario"] += 1
            logger.warning(f"  {codigo}: {d.motivo} (sender_id {servico.get('sender_id')}) -- nao notificado.")
            _registrar(servico, regras.ESTADO_SEM_DESTINATARIO, motivo=d.motivo)
            continue

        # Chave validacao_canhoto: canhoto manual vai anexado e o em validacao sai sem
        # anexo, os dois sem esperar o prazo do canhoto (e dentro do teto da rodada).
        situacao, pdf_manual = None, None
        if (situacao_canhoto is not None and d.acao in (regras.ENVIAR, regras.ESPERAR)
                and servico.get("status_done") != "failed" and not eh_servico_retirada(servico)):
            situacao = situacao_canhoto(servico)
            if situacao == sc.MANUAL:
                pdf_manual = canhoto_manual(codigo)
            if pdf_manual is not None:
                d = regras.Decisao(regras.ENVIAR, "canhoto manual")
            elif situacao == sc.MANUAL:
                # arquivo manual sumiu: sai sem anexo e pendente, nunca com a foto da Vuupt
                # (pode ser a que a equipe reprovou)
                d = regras.Decisao(regras.ENVIAR, "canhoto manual sem arquivo")
            elif situacao == sc.EM_VALIDACAO:
                d = regras.Decisao(regras.ENVIAR, "canhoto em validacao")

        if d.acao == regras.ENVIAR and c["enviados"] + c["pilotos"] + c["falhas_envio"] >= max_envios:
            c["adiados"] += 1
            continue

        anexos: list[tuple[Path, str]] = []
        if pdf_manual is not None:
            anexos = [(pdf_manual, f"Canhoto_{codigo}.pdf")]
        if d.acao == regras.ENVIAR and d.com_canhoto:
            pdf = baixar_canhoto(regras.checklist_id_com_foto(servico), codigo)
            if pdf is None:
                # Download falhou: vale como "sem canhoto" -- espera o prazo.
                d = regras.decidir({**servico, "checklistAnswers": None}, embarcador, cfg_item, agora, estado_atual)
            elif pdf.stat().st_size > MAX_BYTES_ANEXO:
                logger.warning(f"  {codigo}: canhoto com {pdf.stat().st_size} bytes, grande demais pra anexar.")
                d = regras.Decisao(regras.ENVIAR, "canhoto grande demais", com_canhoto=False)
            else:
                anexos = [(pdf, f"Canhoto_{codigo}.pdf")]

        if d.acao == regras.ESPERAR:
            c["aguardando_canhoto"] += 1
            if estado_atual != regras.ESTADO_AGUARDANDO_CANHOTO:
                logger.info(f"  {codigo}: entregue sem canhoto ainda -- aguardando ate {cfg.espera_canhoto_min} min.")
                _registrar(servico, regras.ESTADO_AGUARDANDO_CANHOTO, motivo=d.motivo)
            continue

        com_canhoto = bool(anexos)
        # Sem anexo com a chave ligada: avisa que o canhoto vem em outro e-mail (fica
        # pendente). PDF grande demais nao: tentar de novo daria no mesmo.
        aviso_canhoto = ""
        if situacao is not None and not com_canhoto and d.motivo != "canhoto grande demais":
            aviso_canhoto = "validacao" if situacao == sc.EM_VALIDACAO else "indisponivel"
        dados = dados_do_servico(servico, embarcador, buscar_nf(codigo), com_canhoto, aviso_canhoto=aviso_canhoto)
        originais = list(embarcador.get("emails") or [])
        destinos, cc = regras.destinos_finais(embarcador, cfg_item)
        assunto = montar_assunto(dados)
        aviso = ""
        if modo_teste:
            assunto = f"[TESTE] {assunto}"
            aviso = f"MODO TESTE: este e-mail iria para {', '.join(originais)}."
        elif cfg_item.forcar_destino:
            aviso = f"PILOTO (forcar_destino): este e-mail iria para {', '.join(originais)}."
        corpo = montar_html(dados, portal_url, promete_email_reenvio=promete_email_reenvio, aviso_topo=aviso)

        if c["enviados"] + c["pilotos"] + c["falhas_envio"] > 0:
            dormir(PAUSA_ENTRE_ENVIOS_SEG)
        ok = enviar(destinos, assunto, corpo, cc=cc, anexos=anexos, cabecalhos_extra={"Reply-To": REPLY_TO})
        if ok and piloto_tela:
            # Copia so do piloto: nao conta como recebido pelo cliente e fecha o
            # evento (estado final), pra nao sair ao cliente quando a tela ligar.
            c["pilotos"] += 1
            logger.info(f"  {codigo}: PILOTO (tela) -> {destinos}")
            _registrar(servico, regras.ESTADO_PILOTO, motivo=d.motivo, com_canhoto=com_canhoto,
                       destinatarios=", ".join(destinos))
        elif ok:
            c["enviados"] += 1
            if dados["tipo"] == "retirada":
                c["retiradas"] += 1
            elif not dados["sucesso"]:
                c["falhas_de_entrega"] += 1
            elif com_canhoto:
                c["com_canhoto"] += 1
            else:
                c["sem_canhoto"] += 1
            rotulo = "RETIRADO" if dados["tipo"] == "retirada" else "ENTREGUE" if dados["sucesso"] else "NAO ENTREGUE"
            logger.info(f"  {codigo}: {rotulo} -> {destinos}"
                        f"{' (com canhoto)' if com_canhoto else ''}")
            _registrar(servico, regras.ESTADO_ENVIADO, motivo=d.motivo, com_canhoto=com_canhoto,
                       destinatarios=", ".join(destinos))
        else:
            c["falhas_envio"] += 1
            if not modo_teste and fp.registrar_falha_envio(conn, servico) == regras.ESTADO_ERRO_ENVIO:
                c["erros_definitivos"].append(codigo)
        if ok and aviso_canhoto and not modo_teste:
            fp.marcar_canhoto_pendente(conn, sid)

    return c


def _hora_local(valor: str | None) -> datetime | None:
    try:
        return datetime.strptime(valor or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def situacao_da_pendencia(conn: sqlite3.Connection, pendencia: dict) -> str:
    """Releitura do canhoto pendente so do banco: comprovantes do nucleo e, para quem nao tem
    (Lalamove, terceiros), o checklist da Vuupt pelo espelho do nucleo."""
    sid = pendencia["service_id"]
    return sc.situacao(conn, sid, pendencia["codigo"] or "", sc.foto_no_espelho(conn, sid))


def ok_pelo_nucleo_da_pendencia(conn: sqlite3.Connection, pendencia: dict) -> bool:
    """OK ja pelo comprovante do nucleo, sem olhar o espelho da Vuupt (classe A da fila)."""
    return sc.situacao(conn, pendencia["service_id"], pendencia["codigo"] or "", False) == sc.OK


def _rodizio(lista: list, agora: datetime) -> list:
    """Mesma lista comecando num deslocamento que muda a cada rodada de 5 min (sem estado):
    nenhuma pendencia fica sem busca para sempre atras de outras presas."""
    if not lista:
        return lista
    k = int(agora.timestamp() // 300) * MAX_BUSCAS_SERVICO_POR_RODADA % len(lista)
    return lista[k:] + lista[:k]


def processar_pendencias(conn: sqlite3.Connection, *, embarcadores: dict[int, dict], agora: datetime, enviar,
                         situacao_canhoto, canhoto_manual, gerar_pdf, buscar_servico, buscar_nf, portal_url: str,
                         fallback_acao: str, fallback_piloto: str, max_envios: int = MAX_ENVIOS_POR_RODADA,
                         dormir=time.sleep, db_path=None, ok_pelo_nucleo=None) -> dict:
    """
    Segundo e-mail ("Canhoto do pedido"), so com a chave notificacao_entregas.validacao_canhoto.ativo:
    percorre os canhotos pendentes e manda quando a equipe aprovou a foto ou subiu a certa.
    Dependencias injetadas (testavel sem rede):
      situacao_canhoto(pendencia: dict) -> str (linha de notificacoes_entrega)
      ok_pelo_nucleo(pendencia: dict) -> bool: OK ja pelo comprovante do nucleo, sem o espelho
        da Vuupt (None = todas na mesma classe)
      canhoto_manual(codigo) -> Path | None; gerar_pdf(servico) -> Path | None
      buscar_servico(service_id) -> dict | None; buscar_nf(codigo) -> str
    Destinatarios = os gravados na linha (os que receberam o e-mail de entregue; em piloto, o
    piloto). Reserva atomica antes de enviar: 1 e-mail de canhoto por servico, para sempre.
    Primeiro uma passada barata (expiracao, situacao, tela, destinatarios, arquivo manual), sem
    busca de servico. As prontas vao para a fila de busca em duas classes: A = MANUAL ou OK pelo
    nucleo; B = OK so pelo espelho (pode nunca dar PDF). A antes de B; dentro de cada classe,
    envio mais recente primeiro com rodizio por rodada (_rodizio). No maximo
    MAX_BUSCAS_SERVICO_POR_RODADA buscas somando as duas; o resto fica adiado.
    Reserva presa ha mais de 1 hora (processo caiu entre reservar e fechar) vai para o log.
    """
    pendencias = sorted(fp.pendencias_canhoto(conn), key=lambda p: p["enviado_em"] or p["atualizado_em"] or "",
                        reverse=True)
    c = {"pendentes": len(pendencias), "enviados": 0, "aguardando": 0, "fechados_sem_envio": 0,
         "falhas_envio": 0, "adiados": 0, "reservas_presas": 0}
    buscas = 0
    agora_local = agora.astimezone(regras.FUSO_LOCAL).replace(tzinfo=None) if agora.tzinfo else agora
    limite = agora_local - timedelta(days=DIAS_PENDENCIA_CANHOTO)

    presas = fp.reservas_presas(conn, (agora_local - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"))
    c["reservas_presas"] = len(presas)
    if presas:
        logger.warning(f"{len(presas)} reserva(s) de canhoto presa(s) ha mais de 1 hora (processo caiu entre "
                       f"reservar e fechar?): {', '.join(r['codigo'] or str(r['service_id']) for r in presas[:10])}")

    def fechar_sem_envio(sid, codigo, motivo):
        # so fecha se ainda pendente: outra rodada pode ter reservado ou enviado no meio
        if fp.fechar_canhoto_sem_envio(conn, sid, motivo):
            c["fechados_sem_envio"] += 1
            logger.info(f"  {codigo}: canhoto pendente fechado sem envio ({motivo}).")

    classe_a, classe_b = [], []
    for linha in pendencias:
        sid, codigo = linha["service_id"], linha["codigo"] or ""
        try:
            # PILOTO nao grava enviado_em: a idade vem de atualizado_em (a linha nao muda mais).
            quando = _hora_local(linha["enviado_em"] or linha["atualizado_em"])
            if quando is not None and quando < limite:
                fechar_sem_envio(sid, codigo, "expirou")
                continue
            situacao = situacao_canhoto(dict(linha))
            if situacao not in (sc.MANUAL, sc.OK):
                c["aguardando"] += 1
                continue
            embarcador = embarcadores.get(linha["sender_id"])
            d = controle_notificacoes.decidir(
                "entrega_concluida", (embarcador or {}).get("cnpj"), db_path=db_path,
                fallback_acao=fallback_acao, fallback_piloto=fallback_piloto)
            if d.acao == "NAO" or (embarcador or {}).get("desligado"):
                fechar_sem_envio(sid, codigo, "cliente ou tela desligou")
                continue
            originais = [e.strip() for e in (linha["destinatarios"] or "").split(",") if e.strip()]
            if not originais:
                fechar_sem_envio(sid, codigo, "sem destinatario gravado")
                continue
            pdf_manual = None
            if situacao == sc.MANUAL:
                pdf_manual = canhoto_manual(codigo)
                if pdf_manual is None:
                    c["aguardando"] += 1
                    continue
            pronta = (linha, situacao, embarcador, d, originais, pdf_manual)
            if situacao == sc.MANUAL or ok_pelo_nucleo is None or ok_pelo_nucleo(dict(linha)):
                classe_a.append(pronta)
            else:
                classe_b.append(pronta)
        except Exception:
            logger.exception(f"  {codigo}: erro no canhoto pendente (service_id {sid}) -- segue para o proximo.")

    for linha, situacao, embarcador, d, originais, pdf_manual in _rodizio(classe_a, agora) + _rodizio(classe_b, agora):
        sid, codigo = linha["service_id"], linha["codigo"] or ""
        try:
            if c["enviados"] + c["falhas_envio"] >= max_envios or buscas >= MAX_BUSCAS_SERVICO_POR_RODADA:
                c["adiados"] += 1
                continue
            buscas += 1
            servico = buscar_servico(sid)
            if servico is None:
                c["aguardando"] += 1
                continue
            pdf = pdf_manual if situacao == sc.MANUAL else gerar_pdf(servico)
            if pdf is None:
                c["aguardando"] += 1
                continue
            if pdf.stat().st_size > MAX_BYTES_ANEXO:
                logger.warning(f"  {codigo}: canhoto com {pdf.stat().st_size} bytes, grande demais pra anexar.")
                fechar_sem_envio(sid, codigo, "canhoto grande demais")
                continue

            piloto = d.acao == "PILOTO"
            destinos = [d.destino_piloto] if piloto else originais
            aviso = f"PILOTO: este e-mail iria para {', '.join(originais)}." if piloto else ""
            dados = dados_do_servico(servico, embarcador, buscar_nf(codigo), True)
            assunto = montar_assunto_canhoto(dados)
            corpo = montar_html_canhoto(dados, portal_url, aviso_topo=aviso)

            if not fp.reservar_canhoto(conn, sid):
                logger.info(f"  {codigo}: canhoto ja reservado por outra rodada -- pulado.")
                continue
            if c["enviados"] + c["falhas_envio"] > 0:
                dormir(PAUSA_ENTRE_ENVIOS_SEG)
            ok = enviar(destinos, assunto, corpo, anexos=[(pdf, f"Canhoto_{codigo}.pdf")],
                        cabecalhos_extra={"Reply-To": REPLY_TO})
            if ok:
                c["enviados"] += 1
                logger.info(f"  {codigo}: CANHOTO -> {destinos}{' (piloto)' if piloto else ''}")
                fp.fechar_canhoto(conn, sid, "enviado")
            else:
                c["falhas_envio"] += 1
                if fp.contar_falha_canhoto(conn, sid) >= regras.MAX_TENTATIVAS_ENVIO:
                    logger.warning(f"  {codigo}: canhoto NAO enviado depois de "
                                   f"{regras.MAX_TENTATIVAS_ENVIO} tentativas -- desistiu.")
                    fp.fechar_canhoto(conn, sid, "erro de envio")
                else:
                    fp.liberar_canhoto(conn, sid)
        except Exception:
            logger.exception(f"  {codigo}: erro no canhoto pendente (service_id {sid}) -- segue para o proximo.")

    return c


def rodar_pendencias(conn: sqlite3.Connection, *, config: dict, token: str, cfg: regras.ConfigEntregas,
                     agora: datetime, embarcadores: dict[int, dict], enviar, portal_url: str,
                     max_envios: int) -> dict | None:
    """Ligacao real do segundo e-mail na rodada do main. Erro fora do laco por pendencia (import,
    banco travado) loga e devolve None: os e-mails de entregue ja sairam e o fim da rodada (log
    final, aviso de erros_definitivos) segue como se nao houvesse pendencias."""
    try:
        from notificacao_entregas import vuupt_entregas
        from portal_cliente import dados_cliente

        def gerar_pdf(s):
            checklist_id = regras.checklist_id_com_foto(s)
            return canhoto_pdf(s, config, vuupt_entregas.CANHOTOS_DIR, reserva=lambda: (
                vuupt_entregas.baixar_canhoto_pdf(token, checklist_id, regras.codigo_limpo(s.get("code")))
                if checklist_id else None))

        return processar_pendencias(
            conn, embarcadores=embarcadores, agora=agora, enviar=enviar,
            # A situacao sai so do banco (sem Vuupt a cada pendencia, a cada 5 min).
            situacao_canhoto=lambda pend: situacao_da_pendencia(conn, pend),
            ok_pelo_nucleo=lambda pend: ok_pelo_nucleo_da_pendencia(conn, pend),
            canhoto_manual=canhotos_manuais.caminho_canhoto_manual,
            gerar_pdf=gerar_pdf,
            buscar_servico=lambda sid: dados_cliente.buscar_servico(
                token, sid, incluir=",".join(vuupt_entregas.INCLUDES)),
            buscar_nf=lambda codigo: buscar_nf_no_banco(conn, codigo),
            portal_url=portal_url,
            fallback_acao=controle_notificacoes.acao_do_config(cfg.ativo, cfg.forcar_destino),
            fallback_piloto=cfg.forcar_destino, db_path=fp.DB_PATH,
            max_envios=max_envios,
        )
    except Exception:
        logger.exception("Canhotos pendentes: erro na rodada -- segue sem eles.")
        return None


def resumo_texto(c: dict, p: dict | None = None) -> str:
    texto = (f"{c['vistos']} concluido(s) na janela; {c['enviados']} e-mail(s) enviado(s) "
             f"({c['com_canhoto']} com canhoto, {c['sem_canhoto']} sem canhoto, {c['falhas_de_entrega']} de falha, "
             f"{c['retiradas']} de retirada); "
             f"{c['aguardando_canhoto']} aguardando canhoto; {c['ignorados']} ignorado(s); "
             f"{c['sem_destinatario']} sem destinatario; {c['falhas_envio']} falha(s) de envio; "
             f"{c['adiados']} adiado(s) pra proxima rodada; {c['pilotos']} so de piloto (tela).")
    if p is not None:
        texto += (f" Canhotos pendentes: {p['pendentes']}; {p['enviados']} enviado(s); {p['aguardando']} aguardando; "
                  f"{p['fechados_sem_envio']} fechado(s) sem envio; {p['falhas_envio']} falha(s) de envio; "
                  f"{p['adiados']} adiado(s) pra proxima rodada.")
        if p.get("reservas_presas"):
            texto += f" {p['reservas_presas']} reserva(s) de canhoto presa(s) ha mais de 1 hora."
    return texto


# ── CLI ────────────────────────────────────────────────────────────────────────

def main(modo_teste: bool, limite: int, pedido: str | None) -> int:
    from email_utils import enviar_email, notificacoes_automaticas_ativas
    from notificacao_entregas import vuupt_entregas

    inicio = time.time()
    config = _carregar_config()
    cfg = regras.carregar_cfg(config)
    token = (config.get("vuupt_api") or {}).get("token", "")
    config_email = config.get("email") or {}
    portal_url = ((config.get("portal_cliente") or {}).get("url_base") or PORTAL_URL_PADRAO).rstrip("/")
    agora = datetime.now(timezone.utc)

    logger.info(f"{'[MODO TESTE] ' if modo_teste else ''}Notificacao de entregas: ativo={cfg.ativo}, "
                f"forcar_destino={'sim' if cfg.forcar_destino else 'NAO (envio real)'}, "
                f"piloto={cfg.embarcadores_piloto or 'todos'}.")

    if pedido:
        servicos = vuupt_entregas.buscar_por_codigo(token, pedido)
        if not servicos:
            logger.error(f"Nenhum servico concluido com o codigo {pedido} na Vuupt.")
            return 1
    else:
        servicos = vuupt_entregas.buscar_concluidos(token, agora, horas=cfg.max_atraso_horas)

    por_checklist = {regras.checklist_id_com_foto(s): s for s in servicos}
    conn = fp.conectar()
    validacao_canhoto = {}
    if chaves_sistema.ligado(config, "notificacao_entregas.validacao_canhoto.ativo"):
        validacao_canhoto = {
            "situacao_canhoto": lambda s: sc.situacao(conn, s.get("id"), regras.codigo_limpo(s.get("code")),
                                                      regras.checklist_id_com_foto(s) is not None),
            "canhoto_manual": canhotos_manuais.caminho_canhoto_manual,
        }
    def enviar(to, assunto, corpo, **kw):
        return enviar_email(to, assunto, corpo, config_email, **kw)

    p = None
    try:
        embarcadores = aplicar_preferencias(carregar_embarcadores(conn), fp.DB_PATH)
        c = processar(
            servicos, embarcadores=embarcadores, cfg=cfg, agora=agora, conn=conn,
            enviar=enviar,
            baixar_canhoto=lambda checklist_id, codigo: canhoto_pdf(
                por_checklist.get(checklist_id), config, vuupt_entregas.CANHOTOS_DIR,
                reserva=lambda: vuupt_entregas.baixar_canhoto_pdf(token, checklist_id, codigo)),
            buscar_nf=lambda codigo: buscar_nf_no_banco(conn, codigo),
            portal_url=portal_url,
            # O e-mail de insucesso com botoes obedece a chave-mestra; so
            # prometemos "voce vai receber" quando ele esta ligado.
            promete_email_reenvio=notificacoes_automaticas_ativas(config),
            modo_teste=modo_teste, forcar_pedido=bool(pedido), db_path=fp.DB_PATH,
            max_envios=limite if modo_teste else MAX_ENVIOS_POR_RODADA,
            **validacao_canhoto,
        )
        # Segundo e-mail ("Canhoto do pedido"): so com a chave e nunca no modo teste.
        # O teto de envios da rodada e um so para os dois e-mails.
        if validacao_canhoto and not modo_teste:
            p = rodar_pendencias(
                conn, config=config, token=token, cfg=cfg, agora=agora, embarcadores=embarcadores,
                enviar=enviar, portal_url=portal_url,
                max_envios=max(0, MAX_ENVIOS_POR_RODADA - (c["enviados"] + c["pilotos"])))
    finally:
        conn.close()

    logger.info(f"Concluido em {time.time() - inicio:.1f}s: {resumo_texto(c, p)}")

    # A cada 5 min nao cabe e-mail de execucao por rodada: so quando algum
    # pedido foi abandonado depois de MAX_TENTATIVAS_ENVIO falhas de SMTP.
    if c["erros_definitivos"] and not modo_teste:
        try:
            from notificar_execucao_agente import notificar_execucao
            notificar_execucao({"Notificacao de entregas": {
                "status": "erro",
                "detalhe": f"E-mail de entrega NAO enviado depois de {regras.MAX_TENTATIVAS_ENVIO} tentativas: "
                           f"{', '.join(c['erros_definitivos'])}. {resumo_texto(c)}"}},
                time.time() - inicio, modo_teste, config)
        except Exception as e:
            logger.warning(f"Falha ao notificar execucao (nao afeta o resultado): {e}")

    return 1 if c["erros_definitivos"] else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="E-mail por pedido pro embarcador quando a entrega e concluida")
    parser.add_argument("--modo-teste", action="store_true",
                        help="Manda so pra hugo@, ignora a flag ativo e nao grava nada no banco")
    parser.add_argument("--limite", type=int, default=LIMITE_MODO_TESTE,
                        help=f"Maximo de e-mails no modo teste (padrao {LIMITE_MODO_TESTE})")
    parser.add_argument("--pedido", help="Codigo de um pedido concluido (ex.: PS-36327); exige --modo-teste")
    args = parser.parse_args()
    if args.pedido and not args.modo_teste:
        parser.error("--pedido so funciona com --modo-teste")
    _configurar_log()
    sys.exit(main(modo_teste=args.modo_teste, limite=args.limite, pedido=args.pedido))

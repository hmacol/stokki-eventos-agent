# -*- coding: utf-8 -*-
"""
notificacao_entregas/notificar_em_rota.py

E-mail por PEDIDO pro embarcador quando o carro sai do galpao ("Pedido saiu
para entrega"). Roda a cada 5 min (infra/stokki-notificar-em-rota.timer).
O estado por servico (tabela notificacoes_em_rota) garante 1 e-mail por
pedido, para sempre; reentrega e outro servico e avisa de novo.

Quem recebe: so embarcador que ligou a chave "Em rota" no portal (nasce
desligada). Ligar vale dali pra frente: o que ja tinha saido fica IGNORADO.

Travas (config.yaml -> notificacao_em_rota, defaults seguros):
  - ativo: true (padrao)
  - forcar_destino: sem a chave, hugo@ (piloto: todo e-mail vai so pra ele,
    com faixa "iria para X", e o estado fica PILOTO, final). Envio real =
    forcar_destino: "" E notificacoes_automaticas.ativo.
A tela de Notificacoes (tipo "pedido_em_rota") vale por cima do config.

--modo-teste ignora estado, preferencia e tela, manda no maximo --limite
e-mails pra hugo@ e NAO grava nada (ele MANDA e-mail de verdade pro Hugo).

COMO USAR:
    py -3.11 notificacao_entregas/notificar_em_rota.py --modo-teste
    py -3.11 notificacao_entregas/notificar_em_rota.py
"""
import argparse
import logging
import re
import sqlite3
import sys
import time
from datetime import date, datetime
from pathlib import Path

_RAIZ_LOCAL = Path(__file__).parent
_RAIZ_PROJETO = _RAIZ_LOCAL.parent
if str(_RAIZ_PROJETO) not in sys.path:
    sys.path.insert(0, str(_RAIZ_PROJETO))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import controle_notificacoes  # noqa: E402
from nucleo.normalizacao import normalizar_codigo  # noqa: E402
from notificacao_entregas.montar_email_em_rota import montar_assunto, montar_html  # noqa: E402

logger = logging.getLogger("notificar_em_rota")

TIPO = "pedido_em_rota"
EMAIL_TESTE = "hugo@freshlogbr.com"
REPLY_TO = "entregas@freshlogbr.com"
PORTAL_URL_PADRAO = "https://app.freshhub.com.br/cliente"
MAX_ENVIOS_POR_RODADA = 60
LIMITE_MODO_TESTE = 3
PAUSA_ENTRE_ENVIOS_SEG = 1.0
MAX_TENTATIVAS_ENVIO = 3
DB_PATH = _RAIZ_PROJETO / "dados" / "dados.db"

ESTADO_RESERVADO = "RESERVADO"
ESTADO_ENVIADO = "ENVIADO"
ESTADO_PILOTO = "PILOTO"
ESTADO_IGNORADO = "IGNORADO"
ESTADO_SEM_DESTINATARIO = "SEM_DESTINATARIO"
ESTADO_FALHA_ENVIO = "FALHA_ENVIO"      # unico que volta a ser tentado
ESTADO_ERRO_ENVIO = "ERRO_ENVIO"        # desistiu depois de MAX_TENTATIVAS_ENVIO

SITUACOES_AVISAM = ("em_rota", "proxima_entrega")
SITUACOES_CONCLUIDAS = ("entregue", "insucesso", "cancelado")
PADRAO_CODIGO = re.compile(r"^PS-\d+(-R\d+)?$")


# ── Banco ──────────────────────────────────────────────────────────────────────

def conectar(db_path: Path | None = None) -> sqlite3.Connection:
    caminho = Path(db_path or DB_PATH)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(caminho, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS notificacoes_em_rota (
            service_id        INTEGER PRIMARY KEY,
            codigo            TEXT,
            sender_id         INTEGER,
            estado            TEXT NOT NULL,
            motivo_estado     TEXT,
            destinatarios     TEXT,
            tentativas_envio  INTEGER NOT NULL DEFAULT 0,
            primeira_vista_em TEXT NOT NULL,
            atualizado_em     TEXT NOT NULL,
            enviado_em        TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notificacoes_em_rota_estado ON notificacoes_em_rota(estado)")
    conn.commit()
    return conn


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _estados(conn: sqlite3.Connection, service_ids: list) -> dict[int, str]:
    resultado: dict[int, str] = {}
    ids = [int(i) for i in service_ids if i]
    for i in range(0, len(ids), 900):
        lote = ids[i:i + 900]
        marc = ",".join("?" * len(lote))
        for row in conn.execute(
                f"SELECT service_id, estado FROM notificacoes_em_rota WHERE service_id IN ({marc})", lote):
            resultado[row["service_id"]] = row["estado"]
    return resultado


def _registrar(conn: sqlite3.Connection, pedido: dict, codigo: str, estado: str, motivo: str = "",
               destinatarios: str = "") -> None:
    agora = _agora()
    conn.execute("""
        INSERT INTO notificacoes_em_rota
            (service_id, codigo, sender_id, estado, motivo_estado, destinatarios,
             primeira_vista_em, atualizado_em, enviado_em)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(service_id) DO UPDATE SET
            estado = excluded.estado, motivo_estado = excluded.motivo_estado,
            destinatarios = excluded.destinatarios, atualizado_em = excluded.atualizado_em,
            enviado_em = COALESCE(excluded.enviado_em, enviado_em)
    """, (pedido.get("service_id"), codigo, pedido.get("sender_id"), estado, motivo or None,
          destinatarios or None, agora, agora,
          agora if estado in (ESTADO_ENVIADO, ESTADO_PILOTO) else None))
    conn.commit()


def _reservar(conn: sqlite3.Connection, pedido: dict, codigo: str, destinatarios: str) -> bool:
    """Reserva atomica: quem manda e o banco, nao a leitura do inicio da rodada. So reserva se
    o servico nao tem linha ou esta em FALHA_ENVIO; False = outro processo ja reservou/enviou."""
    agora = _agora()
    cur = conn.execute("""
        INSERT INTO notificacoes_em_rota
            (service_id, codigo, sender_id, estado, destinatarios, primeira_vista_em, atualizado_em)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(service_id) DO UPDATE SET
            estado = excluded.estado, destinatarios = excluded.destinatarios,
            atualizado_em = excluded.atualizado_em
        WHERE notificacoes_em_rota.estado = ?
    """, (pedido.get("service_id"), codigo, pedido.get("sender_id"), ESTADO_RESERVADO, destinatarios,
          agora, agora, ESTADO_FALHA_ENVIO))
    conn.commit()
    return cur.rowcount == 1


def _registrar_falha_envio(conn: sqlite3.Connection, pedido: dict, codigo: str) -> str:
    row = conn.execute("SELECT tentativas_envio FROM notificacoes_em_rota WHERE service_id = ?",
                       (pedido.get("service_id"),)).fetchone()
    tentativas = (row["tentativas_envio"] if row else 0) + 1
    estado = ESTADO_ERRO_ENVIO if tentativas >= MAX_TENTATIVAS_ENVIO else ESTADO_FALHA_ENVIO
    _registrar(conn, pedido, codigo, estado, motivo=f"falha de SMTP ({tentativas}x)")
    conn.execute("UPDATE notificacoes_em_rota SET tentativas_envio = ? WHERE service_id = ?",
                 (tentativas, pedido.get("service_id")))
    conn.commit()
    return estado


# ── Núcleo ─────────────────────────────────────────────────────────────────────

def processar(pedidos: list[dict], *, embarcadores: dict[int, dict], conn, enviar, portal_url: str,
              fallback_acao: str, fallback_piloto: str, modo_teste: bool = False,
              max_envios: int = MAX_ENVIOS_POR_RODADA, dormir=time.sleep, db_path=None) -> dict:
    """
    Decide e envia. Dependencias injetadas (testavel sem rede):
      enviar(destinatarios, assunto, corpo_html, cabecalhos_extra=) -> bool
    fallback_acao/fallback_piloto: o que o config decidiria (acao_do_config); a tela vale por cima.
    """
    c = {"vistos": len(pedidos), "enviados": 0, "pilotos": 0, "ignorados": 0, "sem_destinatario": 0,
         "falhas_envio": 0, "adiados": 0, "sem_service_id": 0, "erros_definitivos": []}
    estados_atuais = {} if modo_teste else _estados(conn, [p.get("service_id") for p in pedidos])

    def registrar(pedido, codigo, estado, **kw):
        if not modo_teste:
            _registrar(conn, pedido, codigo, estado, **kw)

    for p in pedidos:
        if not p.get("service_id"):
            # sem service_id nao ha como guardar o estado: mandaria um e-mail por rodada
            c["sem_service_id"] += 1
            logger.warning(f"  {p.get('codigo_servico')}: sem service_id -- nao notificado.")
            continue
        try:
            codigo = normalizar_codigo(p.get("codigo_servico")) or ""
            estado_atual = estados_atuais.get(p.get("service_id"))

            if estado_atual is not None and estado_atual != ESTADO_FALHA_ENVIO:
                if estado_atual == ESTADO_RESERVADO:
                    logger.warning(f"  {codigo}: RESERVADO antigo (envio interrompido?) -- nao reenvia.")
                continue

            situacao = p.get("situacao")
            if situacao not in SITUACOES_AVISAM:
                if situacao in SITUACOES_CONCLUIDAS and estado_atual is None:
                    c["ignorados"] += 1
                    registrar(p, codigo, ESTADO_IGNORADO, motivo="ja concluido")
                continue

            if not PADRAO_CODIGO.match(codigo):
                c["ignorados"] += 1
                registrar(p, codigo, ESTADO_IGNORADO, motivo="codigo fora do padrao PS")
                continue

            embarcador = embarcadores.get(p.get("sender_id"))
            acao, piloto = ("PILOTO", EMAIL_TESTE) if modo_teste else ("ENVIAR", "")
            if not modo_teste:
                d = controle_notificacoes.decidir(
                    TIPO, (embarcador or {}).get("cnpj"), fallback_acao=fallback_acao,
                    fallback_piloto=fallback_piloto, db_path=db_path)
                if d.acao == "NAO":
                    c["ignorados"] += 1
                    registrar(p, codigo, ESTADO_IGNORADO, motivo=d.motivo)
                    continue
                acao, piloto = d.acao, d.destino_piloto
                if embarcador is None or embarcador.get("desligado"):
                    c["ignorados"] += 1
                    registrar(p, codigo, ESTADO_IGNORADO, motivo="chave desligada no portal")
                    continue
                if not embarcador.get("emails"):
                    c["sem_destinatario"] += 1
                    logger.warning(f"  {codigo}: sem e-mail cadastrado (sender_id {p.get('sender_id')}) -- nao notificado.")
                    registrar(p, codigo, ESTADO_SEM_DESTINATARIO, motivo="sem e-mail cadastrado")
                    continue

            if c["enviados"] + c["pilotos"] + c["falhas_envio"] >= max_envios:
                c["adiados"] += 1
                continue

            originais = list((embarcador or {}).get("emails") or [])
            destinos = [piloto] if acao == "PILOTO" else originais
            assunto = montar_assunto(p)
            aviso = ""
            if modo_teste:
                assunto = f"[TESTE] {assunto}"
                aviso = f"MODO TESTE: este e-mail iria para {', '.join(originais)}."
            elif acao == "PILOTO":
                aviso = f"PILOTO: este e-mail iria para {', '.join(originais)}."
            corpo = montar_html(p, portal_url, aviso_topo=aviso)

            if not modo_teste and not _reservar(conn, p, codigo, ", ".join(destinos)):
                logger.info(f"  {codigo}: ja reservado por outra rodada -- pulado.")
                continue
            if c["enviados"] + c["pilotos"] + c["falhas_envio"] > 0:
                dormir(PAUSA_ENTRE_ENVIOS_SEG)
            ok = enviar(destinos, assunto, corpo, cabecalhos_extra={"Reply-To": REPLY_TO})
            if ok and acao == "PILOTO":
                c["pilotos"] += 1
                logger.info(f"  {codigo}: PILOTO -> {destinos}")
                registrar(p, codigo, ESTADO_PILOTO, destinatarios=", ".join(destinos))
            elif ok:
                c["enviados"] += 1
                logger.info(f"  {codigo}: EM ROTA -> {destinos}")
                registrar(p, codigo, ESTADO_ENVIADO, destinatarios=", ".join(destinos))
            else:
                c["falhas_envio"] += 1
                if not modo_teste and _registrar_falha_envio(conn, p, codigo) == ESTADO_ERRO_ENVIO:
                    c["erros_definitivos"].append(codigo)

        except Exception:
            logger.exception(f"  {p.get('codigo_servico')}: erro no aviso Em rota (service_id "
                             f"{p.get('service_id')}) -- segue para o proximo.")
    return c


def coletar(config: dict, dia: date, embarcadores: dict) -> list[dict]:
    """Pedidos finais do dia de todos os embarcadores; as rotas sao buscadas uma vez."""
    from portal_cliente import dados_cliente
    rotas, do_nucleo = dados_cliente.rotas_do_dia(config, dia)
    motoristas = dados_cliente._catalogo_motoristas(config)
    pedidos: list[dict] = []
    for sender_id in embarcadores:
        pedidos += dados_cliente.pedidos_finais_das_rotas(rotas, sender_id, motoristas, dia, do_nucleo)
    return pedidos


def resumo_texto(c: dict) -> str:
    return (f"{c['vistos']} pedido(s) visto(s); {c['enviados']} e-mail(s) enviado(s); {c['pilotos']} so de piloto; "
            f"{c['ignorados']} ignorado(s); {c['sem_destinatario']} sem destinatario; "
            f"{c['falhas_envio']} falha(s) de envio; {c['adiados']} adiado(s) pra proxima rodada.")


# ── CLI ────────────────────────────────────────────────────────────────────────

def _configurar_log() -> None:
    (_RAIZ_LOCAL / "dados").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(_RAIZ_LOCAL / "dados" / "notificar_em_rota.log", encoding="utf-8"),
        ],
    )


def _carregar_config() -> dict:
    import yaml
    with open(_RAIZ_PROJETO / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def regra_do_config(config: dict) -> tuple[str, str]:
    """(fallback_acao, forcar_destino). Sem a secao notificacao_em_rota, ou sem a chave
    forcar_destino nela, o destino forcado e o Hugo (piloto)."""
    from email_utils import notificacoes_automaticas_ativas
    secao = config.get("notificacao_em_rota") or {}
    forcar = str(secao["forcar_destino"] or "").strip() if "forcar_destino" in secao else EMAIL_TESTE
    import chaves_sistema
    ativo = chaves_sistema.ligado(config, "notificacao_em_rota.ativo")
    if ativo and not forcar and not notificacoes_automaticas_ativas(config):
        ativo = False
    return controle_notificacoes.acao_do_config(ativo, forcar), forcar


def main(modo_teste: bool, limite: int) -> int:
    import preferencias_notificacao
    from email_utils import enviar_email

    inicio = time.time()
    config = _carregar_config()
    fallback_acao, forcar = regra_do_config(config)
    config_email = config.get("email") or {}
    portal_url = ((config.get("portal_cliente") or {}).get("url_base") or PORTAL_URL_PADRAO).rstrip("/")

    logger.info(f"{'[MODO TESTE] ' if modo_teste else ''}Em rota: acao do config={fallback_acao}, "
                f"forcar_destino={'sim' if forcar else 'NAO (envio real)'}.")

    embarcadores = preferencias_notificacao.carregar_embarcadores(TIPO, db_path=DB_PATH)
    pedidos = coletar(config, date.today(), embarcadores)
    conn = conectar()
    try:
        c = processar(
            pedidos, embarcadores=embarcadores, conn=conn,
            enviar=lambda to, assunto, corpo, **kw: enviar_email(to, assunto, corpo, config_email, **kw),
            portal_url=portal_url, fallback_acao=fallback_acao, fallback_piloto=forcar,
            modo_teste=modo_teste, db_path=DB_PATH,
            max_envios=limite if modo_teste else MAX_ENVIOS_POR_RODADA)
    finally:
        conn.close()

    logger.info(f"Concluido em {time.time() - inicio:.1f}s: {resumo_texto(c)}")

    # A cada 5 min nao cabe e-mail de execucao por rodada: so quando algum
    # pedido foi abandonado depois de MAX_TENTATIVAS_ENVIO falhas de SMTP.
    if c["erros_definitivos"] and not modo_teste:
        try:
            from notificar_execucao_agente import notificar_execucao
            notificar_execucao({"Notificacao Em rota": {
                "status": "erro",
                "detalhe": f"E-mail 'saiu para entrega' NAO enviado depois de {MAX_TENTATIVAS_ENVIO} tentativas: "
                           f"{', '.join(c['erros_definitivos'])}. {resumo_texto(c)}"}},
                time.time() - inicio, modo_teste, config)
        except Exception as e:
            logger.warning(f"Falha ao notificar execucao (nao afeta o resultado): {e}")

    return 1 if c["erros_definitivos"] else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="E-mail por pedido pro embarcador quando o carro sai (Em rota)")
    parser.add_argument("--modo-teste", action="store_true",
                        help="Manda so pra hugo@, ignora estado/preferencia/tela e nao grava nada")
    parser.add_argument("--limite", type=int, default=LIMITE_MODO_TESTE,
                        help=f"Maximo de e-mails no modo teste (padrao {LIMITE_MODO_TESTE})")
    args = parser.parse_args()
    _configurar_log()
    sys.exit(main(modo_teste=args.modo_teste, limite=args.limite))

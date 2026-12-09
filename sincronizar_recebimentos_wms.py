# -*- coding: utf-8 -*-
"""
sincronizar_recebimentos_wms.py

Le os recebimentos do embarcador piloto na Stokki e cria a entrada
esperada no WMS. Quem endereca de fato e o operador, pela tela do
celular (tarefa seguinte): aqui so nasce a lista do que deve chegar, com
a QUANTIDADE que a Stokki informa -- lote e validade nao vem da Stokki
(decisao do Hugo, 23/09/2026), o operador digita lendo a caixa fisica.

Mesmo desenho de sincronizar_pedidos_wms.py (Task 7), adaptado pro
endpoint de incoming:
  1. Filtro do lado do servidor -- listar_recebimentos(cliente=piloto_id)
     ja devolve so os recebimentos do piloto (client=48 confirmado ao
     vivo pelo Hugo, 22/09/2026, so recebimentos da Maria Dolores).
  2. Rede de seguranca -- mesmo com o filtro do servidor, confere o
     #stkkc-<id> que vem no campo 'client' da propria linha antes de
     gravar qualquer coisa (mesmo padrao usado pelos pedidos outbound).
     Se uma versao futura da Stokki ignorar o parametro 'client', a
     rotina nao pode sair criando entrada esperada de outro embarcador.
  3. Trava cooperativa de stokki/sessao_uso.py em volta da rodada
     inteira, com liberar() no finally -- a sessao Stokki e UNICA e um
     login concorrente (stokki-wms-sincronizar-produtos,
     stokki-wms-reservar-pedidos, agente-importacao-stokki, o painel)
     derruba os cookies com 401. Vale tambem pro --modo-teste, que so
     pula a escrita mas ainda le da Stokki de verdade na mesma sessao.
     Se a trava nao vier, a rotina desiste -- a proxima rodada e em
     30 min e o registro e idempotente, entao nada se perde.
  4. Leitura HTTP fora da transacao, commit por recebimento -- o
     dados.db e compartilhado com o painel e todos os agentes.

Todo #PE aberto entra (Hugo, 02/12: "quero que aparecam todos os PEs"); em transito,
aguardando e recebimento iniciado entram com a quantidade esperada do pedido (Hugo,
02/12/2026: o Receber precisa mostrar a carga antes de ela chegar; antes so
"Aguardando recebimento" entrava). Sem a tabela de itens ainda, NAO e erro:
so nao ha nada pra registrar. Um "Recebido" sem a tabela (tambem visto ao
vivo numa amostra de 8 recebimentos) e tratado como erro -- pulando, sem
derrubar a rodada.

Todos os embarcadores (Hugo, 02/12/2026): com wms.receber_todos ligado a
rodada le a listagem inteira da Stokki (sem filtro de cliente) em vez de um
piloto por vez -- era por isso que os #PE da Fabenne nao apareciam no
Receber. Embarcador que nao e piloto e conferido na Stokki, nao no nosso
app: quando o #PE dele sai dos abertos de la, fecha aqui sozinho
(fechar_finalizados_na_stokki), senao a lista do galpao so cresceria.

COMO USAR (timer systemd a cada 30 min, infra/stokki-wms-recebimentos.*):
    python sincronizar_recebimentos_wms.py
    python sincronizar_recebimentos_wms.py --modo-teste      # nao grava nada
    python sincronizar_recebimentos_wms.py --limite 20
"""
import argparse
import logging
import re
import sys
import time
import unicodedata
from pathlib import Path

_RAIZ = Path(__file__).parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "painel_agentes"))
sys.path.insert(0, str(_RAIZ / "portal_cliente"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import yaml

import wms_pedidos
import entradas as portal_entradas
import wms_pilotos
from stokki import recebimentos as stokki_recebimentos
from stokki import sessao_uso
from stokki.auth import StokkiSession

logger = logging.getLogger("sincronizar_recebimentos_wms")

# Dono da trava cooperativa da sessao Stokki (stokki/sessao_uso.py). TTL
# folgado pro tamanho real de uma rodada -- so requests, sem Playwright.
# Espera curta de proposito: o timer se repete a cada 30 min, entao nao
# faz sentido esperar mais que isso -- so perderia a proxima janela tambem.
DONO_TRAVA = "wms-recebimentos"
TRAVA_TTL_SEGUNDOS = 600
TRAVA_ESPERA_SEGUNDOS = None  # 05/10 (Hugo): fila, espera a vez sem limite

_PADRAO_STKKC_ID = re.compile(r"#stkkc-(\d+)")


def _carregar_config() -> dict:
    with open(_RAIZ / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _piloto_id(config: dict) -> str:
    """Id numerico do embarcador piloto na Stokki (ex.: '48' = Maria
    Dolores) -- e o valor que vai no filtro client= do listar_recebimentos
    e na rede de seguranca do #stkkc-<id> de cada linha."""
    return str((config.get("wms", {}) or {}).get("embarcador_piloto_id", "48")).strip()


def _piloto_nome(config: dict) -> str:
    """So pra log e pra preencher wms_recebimentos.embarcador quando a
    linha nao trouxer nome -- NUNCA usado pra decidir se um recebimento e
    do piloto (o nome pode vir truncado na listagem)."""
    return (config.get("wms", {}) or {}).get("embarcador_piloto", "MARIA DOLORES").strip().upper()


def _stkkc_id_da_linha(linha) -> str | None:
    """Tira o id estavel do embarcador (#stkkc-NN) do campo 'client' da
    linha do aaData -- mesmo padrao de sincronizar_pedidos_wms.py."""
    client_html = str(linha.get("client", "") if isinstance(linha, dict) else "")
    m = _PADRAO_STKKC_ID.search(client_html)
    return m.group(1) if m else None


def _sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(c))


_PAGINA_MAXIMA = 100   # a Stokki recusa length acima de 100 (422, medido em 02/12/2026)


def _listar(sess, piloto_id: str | None, limite: int) -> list:
    """Linhas da listagem: as do piloto, ou (piloto_id None) as de todos os embarcadores, paginando."""
    if piloto_id is not None:
        return stokki_recebimentos.listar_recebimentos(
            sess, status="", cliente=piloto_id, por_pagina=limite).get("aaData") or []
    linhas = []
    for pagina in range(20):
        parte = stokki_recebimentos.listar_recebimentos(
            sess, status="", cliente="", pagina=pagina, por_pagina=_PAGINA_MAXIMA).get("aaData") or []
        linhas += parte
        if len(parte) < _PAGINA_MAXIMA:
            break
    return linhas


def fechar_finalizados_na_stokki(conn, abertos_na_stokki: set, ids_pilotos: set) -> int:
    """Fecha (ENDERECADO, por 'Stokki') o recebimento ESPERADO de embarcador que NAO e piloto e
    cujo #PE saiu dos abertos da Stokki. Nao fecha: piloto (fecha pelo nosso app), checklist de
    chegada em andamento, nem recebimento com item ja enderecado aqui (alguem comecou a conferir)."""
    if not abertos_na_stokki:
        return 0   # listagem vazia e mais provavel falha que galpao sem nenhum #PE: nao fecha nada
    tem_chegadas = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wms_chegada_recebimentos'").fetchone()
    fechados = 0
    for r in conn.execute("SELECT id, id_stokki, stkkc_id FROM wms_recebimentos WHERE estado = 'ESPERADO'").fetchall():
        if not r["stkkc_id"] or r["stkkc_id"] in ids_pilotos or r["id_stokki"] in abertos_na_stokki:
            continue
        if conn.execute("SELECT 1 FROM wms_recebimento_itens WHERE recebimento_id = ? AND COALESCE(qtd_enderecada, 0) > 0",
                        (r["id"],)).fetchone():
            continue
        if tem_chegadas and conn.execute(
                "SELECT 1 FROM wms_chegada_recebimentos cr JOIN wms_chegadas c ON c.id = cr.chegada_id "
                "WHERE cr.recebimento_id = ? AND c.estado IN ('RASCUNHO', 'AGUARDANDO_ESCRITORIO')", (r["id"],)).fetchone():
            continue
        agora = wms_pedidos.wms.agora()
        conn.execute(
            "UPDATE wms_recebimentos SET estado = 'ENDERECADO', observacao_divergencia = ?, encerrado_em = ?, "
            "encerrado_por = 'Stokki', atualizado_em = ? WHERE id = ? AND estado = 'ESPERADO'",
            ("Saiu dos abertos da Stokki (finalizado ou cancelado la); embarcador sem conferencia no app.",
             agora, agora, r["id"]))
        conn.commit()
        fechados += 1
    return fechados


def fechar_recebidos_na_stokki(conn, ids_pilotos: set) -> int:
    """Fecha (ENDERECADO, por 'Stokki') o recebimento ESPERADO cujo #PE ja esta 'Recebido' na Stokki:
    recebido la nao e pendencia aqui (Hugo, 08/12). Mesmas guardas do fechamento acima: nao fecha
    piloto (recebe pelo nosso app), item ja enderecado nem checklist de chegada em andamento."""
    tem_chegadas = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wms_chegada_recebimentos'").fetchone()
    fechados = 0
    for r in conn.execute("SELECT id, situacao, stkkc_id FROM wms_recebimentos WHERE estado = 'ESPERADO'").fetchall():
        if _sem_acento(r["situacao"] or "").strip().upper() != "RECEBIDO" or not r["stkkc_id"] or r["stkkc_id"] in ids_pilotos:
            continue
        if conn.execute("SELECT 1 FROM wms_recebimento_itens WHERE recebimento_id = ? AND COALESCE(qtd_enderecada, 0) > 0",
                        (r["id"],)).fetchone():
            continue
        if tem_chegadas and conn.execute(
                "SELECT 1 FROM wms_chegada_recebimentos cr JOIN wms_chegadas c ON c.id = cr.chegada_id "
                "WHERE cr.recebimento_id = ? AND c.estado IN ('RASCUNHO', 'AGUARDANDO_ESCRITORIO')", (r["id"],)).fetchone():
            continue
        agora = wms_pedidos.wms.agora()
        conn.execute(
            "UPDATE wms_recebimentos SET estado = 'ENDERECADO', observacao_divergencia = ?, encerrado_em = ?, "
            "encerrado_por = 'Stokki', atualizado_em = ? WHERE id = ? AND estado = 'ESPERADO'",
            ("Recebido na Stokki: nao e pendencia no app.", agora, agora, r["id"]))
        conn.commit()
        fechados += 1
    return fechados


def rodar(conn, sess, piloto_nome: str, piloto_id: str | None, limite: int, modo_teste: bool,
          ids_pilotos: set | None = None) -> dict:
    """piloto_id None = todos os embarcadores (wms.receber_todos); ids_pilotos so vale nesse caso
    (quem NAO esta nele fecha sozinho quando o #PE sai dos abertos da Stokki)."""
    res = {"lidos": 0, "do_piloto": 0, "ignorados_outro_embarcador": 0,
           "gravados": 0, "amarrados": 0, "em_transito": 0, "sem_mudanca": 0, "ja_fechados": 0, "erros": 0}
    # Recebimento ja ENDERECADO (fechou sozinho), encerrado com DIVERGENCIA
    # (chegou menos e o operador assumiu a falta) ou CANCELADO (entrada
    # cancelada no portal) esta fechado: nao ha nada pra reler nele. Sem
    # este filtro a rotina rebuscava o detalhe dos ~50 mais recentes a cada
    # 30 min, pra sempre, contra um sistema de sessao unica e fragil.
    fechados = {r["id_stokki"] for r in conn.execute(
        "SELECT id_stokki FROM wms_recebimentos WHERE estado IN ('ENDERECADO', 'DIVERGENCIA', 'CANCELADO')")}

    # Filtro do lado do servidor (correcao 1): a Stokki ja devolve so os
    # recebimentos do piloto quando cliente=piloto_id.
    #
    # status="" e "todos os status", e NAO "all" -- medido na Stokki de
    # producao em 23/09/2026 com o piloto (cliente='48'):
    #     state="all" -> linhas=0  iTotalDisplayRecords=0
    #     state=""    -> linhas=9  iTotalDisplayRecords=9
    # Com "all" (o default antigo de listar_recebimentos) a rodada lia
    # ZERO linhas e terminava com {'lidos': 0, ...} sem erro nenhum --
    # nenhum recebimento seria importado, nunca, e em silencio. Vai
    # explicito aqui de proposito: se alguem "consertar" o default de
    # volta pra "all", esta rotina continua certa.
    # Situacao ja gravada de cada recebimento: "Em transito" que continua em transito nao e
    # relido (a quantidade esperada nao muda sozinha e sao a maioria dos abertos; com todos os
    # embarcadores seriam dezenas de GETs a cada 30 min numa sessao unica).
    gravadas = {r["id_stokki"]: r["situacao"] for r in conn.execute("SELECT id_stokki, situacao FROM wms_recebimentos")}
    linhas = _listar(sess, piloto_id, limite)
    abertos_na_stokki = set()
    for linha in linhas:
        res["lidos"] += 1
        dados = stokki_recebimentos.extrair_cabecalho_da_linha(linha)
        if not dados.get("id_stokki"):
            logger.warning("Linha sem id reconhecivel -- pulando: %r", linha)
            res["erros"] += 1
            continue

        # Rede de seguranca (correcao 2): confere o #stkkc-<id> da propria
        # linha mesmo com o filtro do servidor.
        stkkc_id = _stkkc_id_da_linha(linha)
        abertos_na_stokki.add(dados["id_stokki"])
        if stkkc_id is None or (piloto_id is not None and stkkc_id != piloto_id):
            logger.warning(
                "Recebimento %s ignorado: #stkkc-%s nao bate com o piloto (%s) -- "
                "veio no filtro client=%s mesmo assim", dados["id_stokki"], stkkc_id, piloto_id, piloto_id)
            res["ignorados_outro_embarcador"] += 1
            continue
        res["do_piloto"] += 1
        # Guarda o #stkkc-<id> no proprio recebimento: e por ele que o
        # relatorio de faltas acha o contato certo do embarcador nas
        # preferencias de notificacao (wms_faltas_recebimento.py).
        dados["stkkc_id"] = stkkc_id
        if not dados.get("embarcador"):
            dados["embarcador"] = piloto_nome if piloto_id is not None else f"#stkkc-{stkkc_id}"

        if dados["id_stokki"] in fechados:
            res["ja_fechados"] += 1
            continue

        situacao = _sem_acento(dados.get("situacao", "")).upper()
        em_transito = "TRANSITO" in situacao
        if em_transito and gravadas.get(dados["id_stokki"]) == dados.get("situacao"):
            res["sem_mudanca"] += 1
            continue

        if modo_teste:
            logger.info("[teste] recebimento %s (%s, %s) seria gravado", dados["codigo"],
                        dados.get("embarcador") or piloto_nome, dados.get("situacao", ""))
            continue

        # Leitura HTTP fora da transacao; commit por recebimento, porque o
        # dados.db e compartilhado com o painel e todos os agentes.
        try:
            # "Aguardando recebimento" (22/11, Hugo): a mercadoria chegou e quem recebe e o
            # NOSSO app. A Stokki ainda nao tem a quantidade recebida, entao a entrada
            # esperada nasce com a quantidade do pedido de compra. "Em transito" segue fora.
            # 02/12 (Hugo: "quero que aparecam todos os PEs"): em transito, aguardando e recebimento
            # iniciado tambem entram, com a quantidade esperada nas linhas que a Stokki ainda nao
            # recebeu. So o "Recebido" fica com o que chegou de verdade (linha sem recebida nao veio).
            detalhe = stokki_recebimentos.ler_detalhe(sess, dados["id_stokki"],
                                                      usar_esperada=situacao.strip() != "RECEBIDO")
            itens = detalhe["itens"]
        except Exception as e:  # noqa: BLE001 -- um recebimento ruim nao derruba a rodada
            logger.warning("Leitura do recebimento %s falhou: %s", dados["id_stokki"], e)
            res["erros"] += 1
            continue

        if not itens:
            # "Em transito" ainda nao tem a tabela de itens -- normal, nao
            # e erro. Qualquer outra situacao sem itens e caso raro (visto
            # ao vivo mesmo em "Recebido") -- registra como erro, mas nao
            # derruba a rodada.
            if em_transito:
                logger.info("Recebimento %s ainda em transito -- sem itens pra registrar.", dados["id_stokki"])
                res["em_transito"] += 1
            else:
                logger.warning("Recebimento %s (%s) sem itens legiveis -- pulando.",
                                dados["id_stokki"], dados.get("situacao", ""))
                res["erros"] += 1
            continue

        try:
            recebimento_id = wms_pedidos.registrar_recebimento(conn, dados, itens)
            # Leitor de DANFE do Receber: guarda a chave/Ref. do Pedido pra achar o #PE pela NF.
            conn.execute("UPDATE wms_recebimentos SET chave_nfe = ?, ref_pedido = ? WHERE id = ?",
                         (detalhe["chave_nfe"] or "", detalhe["ref_pedido"] or "", recebimento_id))
            conn.commit()
            res["gravados"] += 1
            # Aba Pedidos de Entrada do portal (25/09): amarra o #PE a entrada
            # anunciada pelo cliente -- por stokki_id, pela chave NF-e ou pela
            # referencia. Falha aqui nao derruba o recebimento ja gravado.
            try:
                if portal_entradas.amarrar_recebimento(conn, recebimento_id, dados["id_stokki"], dados.get("codigo", ""),
                                                       stkkc_id, detalhe["chave_nfe"], detalhe["ref_pedido"]):
                    res["amarrados"] += 1
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                logger.warning("Amarracao do recebimento %s com o portal falhou: %s", dados["id_stokki"], e)
        except Exception as e:  # noqa: BLE001 -- um recebimento ruim nao derruba a rodada
            conn.rollback()
            logger.warning("Recebimento %s falhou: %s", dados["id_stokki"], e)
            res["erros"] += 1
            continue
        time.sleep(0.3)
    if modo_teste:
        res["status_portal"] = 0
        logger.info("modo teste: status do portal nao sincronizado")
    else:
        if piloto_id is None:
            res["fechados_na_stokki"] = fechar_finalizados_na_stokki(conn, abertos_na_stokki, ids_pilotos or set())
        if piloto_id is None:
            res["fechados_recebidos"] = fechar_recebidos_na_stokki(conn, ids_pilotos or set())
        try:
            res["status_portal"] = portal_entradas.sincronizar_status(conn)
        except Exception as e:  # noqa: BLE001
            logger.warning("sincronizar_status do portal falhou: %s", e)
    return res


def _emails_da_chegada(config: dict) -> None:
    """E-mails da chegada do caminhao (sua carga chegou, avisos ao escritorio), com conexao
    propria. Nao usam a Stokki; e-mail nunca derruba a sincronizacao."""
    try:
        import wms_chegada_avisos  # tardio: puxa o PDF (PIL); falha de import nao derruba a rodada
        conn = wms_pedidos.conectar()
        try:
            logger.info("E-mails da chegada: %s", wms_chegada_avisos.enviar_pendentes(conn, config))
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("E-mails da chegada falharam (a sincronizacao segue)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--modo-teste", action="store_true", help="nao grava nada, so mostra o que faria")
    ap.add_argument("--limite", type=int, default=50, help="recebimentos nesta rodada")
    ap.add_argument("--embarcador", help="sobrescreve o nome do embarcador piloto do config.yaml (so log)")
    ap.add_argument("--embarcador-id", help="sobrescreve o id (stkkc) do embarcador piloto do config.yaml")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
        handlers=[logging.StreamHandler(),
                  logging.FileHandler(_RAIZ / "dados" / "wms_recebimentos.log", encoding="utf-8")])
    config = _carregar_config()
    # Varios pilotos (17/11): lista wms.pilotos do config; --embarcador-id roda so aquele.
    # Receber liberado pra todos (wms.receber_todos, 02/12): uma passada so, sem filtro de cliente.
    ids_pilotos = {str(p["id"]) for p in wms_pilotos.pilotos(config)}
    if args.embarcador_id:
        alvos = [(args.embarcador_id.strip(), (args.embarcador or _piloto_nome(config)).strip().upper())]
    elif wms_pilotos.receber_todos(config):
        alvos = [(None, "TODOS OS EMBARCADORES")]
    else:
        alvos = [(str(p["id"]), p["nome"]) for p in wms_pilotos.pilotos(config)]

    try:
        # Trava cooperativa da sessao Stokki (sessao unica -- ver stokki/sessao_uso.py
        # e sincronizar_pedidos_wms.py). Adquire ANTES de abrir a conexao com o
        # banco ou a StokkiSession: se a trava nao vier, a rotina desiste sem
        # tocar em nada. Vale tambem pro --modo-teste (ele le da Stokki de
        # verdade, so pula a escrita).
        if not sessao_uso.adquirir(DONO_TRAVA, ttl_segundos=TRAVA_TTL_SEGUNDOS,
                                    esperar_segundos=TRAVA_ESPERA_SEGUNDOS, alternativa=True):
            # Sai com 0: desistir por trava ocupada e operacao NORMAL, nao
            # falha (o .service tem OnFailure=stokki-alerta-falha@%n, que
            # alertava a cada rodada). Mesmo precedente de
            # notificar_transportadoras.py e roteirizacao/documentacao_rota.py.
            ocupante = sessao_uso.em_uso()
            logger.warning("Stokki ocupada por '%s' -- desistindo desta rodada (proxima em 30 min).", ocupante)
            return 0

        erro = None
        try:
            conn = wms_pedidos.conectar()
            sess = StokkiSession(config)
            try:
                for piloto_id, piloto_nome in alvos:
                    t0 = time.time()
                    try:
                        res = rodar(conn, sess, piloto_nome, piloto_id, args.limite, args.modo_teste,
                                    ids_pilotos=ids_pilotos)
                    except Exception as e:  # noqa: BLE001 -- um piloto ruim nao impede o seguinte
                        logger.exception("Piloto %s (#stkkc-%s) falhou", piloto_nome, piloto_id)
                        conn.rollback()
                        erro = erro or e
                        continue
                    logger.info("Piloto %s (#stkkc-%s): %s (%.0fs)", piloto_nome, piloto_id, res, time.time() - t0)
            finally:
                conn.close()
        finally:
            sessao_uso.liberar(DONO_TRAVA)
        if erro:
            raise erro  # a rodada falha (OnFailure avisa), mas so depois de tentar todos
        return 0
    finally:
        # Fora da trava: os e-mails saem mesmo com a Stokki ocupada ou a sessao falhando.
        if not args.modo_teste:
            _emails_da_chegada(config)


if __name__ == "__main__":
    raise SystemExit(main())

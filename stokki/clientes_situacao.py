# -*- coding: utf-8 -*-
"""
Situacao dos embarcadores na Stokki (bloqueado / inativo), lida da tela
/administrator/client e guardada em stokki_clientes_situacao.

O time bloqueia o cliente pela opcao "Bloquear" do menu Opcoes
(client/ban/index/<id>): cliente bloqueado mostra "Desbloquear" no mesmo link.
Isso e separado de "Situacao" (data-state active/inactive). outbound/select
nao reflete nenhum dos dois.

O portal NAO consulta a Stokki ao vivo (a sessao e unica e serializada numa
fila): este modulo e rodado por timer (infra/stokki-clientes-situacao.timer),
grava a tabela, e o portal so le a tabela (portal_cliente/envio_pedidos.py).

    py -3.11 -m stokki.clientes_situacao [--modo-teste]
"""
import argparse
import logging
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

logger = logging.getLogger(__name__)

DB_PATH = _RAIZ / "dados" / "dados.db"
# Dado mais velho que isso nao barra ninguem (fail-open): timer parado nao pode
# prender cliente bloqueado/liberado por um estado antigo.
IDADE_MAXIMA = timedelta(hours=6)
MINIMO_CLIENTES = 20   # leitura com menos linhas que isso = pagina estranha, nao grava

_TD = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG = re.compile(r"<[^>]+>")
_BAN = re.compile(r"client/ban/index/\d+\"\s*>\s*(Desbloquear|Bloquear)\b")
_ESTADO = re.compile(r"btn_state[^>]*data-state=\"(\w+)\"")


def _texto(html: str) -> str:
    return re.sub(r"\s+", " ", _TAG.sub(" ", html)).strip()


def interpretar(html: str) -> list[dict]:
    """HTML da tela /client -> [{stkkc_id, contato, empresa, cnpj, bloqueado, inativo}].
    Linha sem o link Bloquear/Desbloquear e ignorada (nao da pra afirmar nada)."""
    saida = []
    for linha in re.split(r"(?=<tr)", html):
        m = re.search(r"#stkkc-(\d+)\s*<", linha)
        if not m:
            continue
        ban = _BAN.search(linha)
        if not ban:
            continue
        tds = [_texto(t) for t in _TD.findall(linha)[:5]]
        if len(tds) < 5:
            continue
        estado = _ESTADO.search(linha)
        saida.append({
            "stkkc_id": int(m.group(1)), "contato": tds[1], "empresa": tds[3],
            "cnpj": re.sub(r"\D", "", tds[4]),
            "bloqueado": ban.group(1) == "Desbloquear",
            "inativo": bool(estado) and estado.group(1) == "inactive",
        })
    return saida


def garantir_tabela(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS stokki_clientes_situacao (
            stkkc_id      INTEGER PRIMARY KEY,
            cnpj          TEXT NOT NULL,
            empresa       TEXT,
            bloqueado     INTEGER NOT NULL,
            inativo       INTEGER NOT NULL,
            atualizado_em TEXT NOT NULL
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_stokki_clientes_situacao_cnpj ON stokki_clientes_situacao (cnpj)")


def gravar(conn: sqlite3.Connection, clientes: list[dict], agora: datetime) -> None:
    garantir_tabela(conn)
    carimbo = agora.strftime("%Y-%m-%d %H:%M:%S")
    conn.executemany("""
        INSERT INTO stokki_clientes_situacao (stkkc_id, cnpj, empresa, bloqueado, inativo, atualizado_em)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(stkkc_id) DO UPDATE SET cnpj = excluded.cnpj, empresa = excluded.empresa,
            bloqueado = excluded.bloqueado, inativo = excluded.inativo, atualizado_em = excluded.atualizado_em
    """, [(c["stkkc_id"], c["cnpj"], c["empresa"], int(c["bloqueado"]), int(c["inativo"]), carimbo) for c in clientes])
    conn.commit()


def bloqueado_na_stokki(conn: sqlite3.Connection, cnpj: str, agora: datetime | None = None) -> bool:
    """True se QUALQUER cadastro recente (#stkkc) desse CNPJ esta bloqueado na
    Stokki: um CNPJ pode ter mais de um cadastro e basta um bloqueado pra barrar.
    Sem tabela, sem linha ou leitura velha demais = False (nao barra)."""
    agora = agora or datetime.now()
    try:
        linhas = conn.execute("SELECT bloqueado, atualizado_em FROM stokki_clientes_situacao WHERE cnpj = ?",
                              (re.sub(r"\D", "", cnpj or ""),)).fetchall()
    except sqlite3.OperationalError:
        return False
    for bloqueado, quando in linhas:
        try:
            if agora - datetime.strptime(quando, "%Y-%m-%d %H:%M:%S") > IDADE_MAXIMA:
                logger.warning("[stokki] situacao dos clientes desatualizada (timer parado?): nao barra pelo bloqueio da Stokki.")
                continue
        except ValueError:
            continue
        if bloqueado:
            return True
    return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Le o bloqueio dos embarcadores na Stokki e grava no banco local.")
    parser.add_argument("--modo-teste", action="store_true", help="so mostra o que leu, sem gravar")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from embarcadores_stokki import _carregar_config
    from stokki.auth import StokkiSession
    from stokki.pedidos import BASE_URL
    resp = StokkiSession(_carregar_config()).get(f"{BASE_URL}/pt-br/administrator/client", headers={"Accept": "text/html"})
    resp.raise_for_status()
    clientes = interpretar(resp.text)
    bloqueados = [c for c in clientes if c["bloqueado"]]
    logger.info(f"Stokki: {len(clientes)} clientes lidos, {len(bloqueados)} bloqueados, {sum(c['inativo'] for c in clientes)} inativos.")
    if len(clientes) < MINIMO_CLIENTES:
        logger.error(f"Leitura com so {len(clientes)} clientes (minimo {MINIMO_CLIENTES}): pagina mudou? Nada gravado.")
        return 1
    if args.modo_teste:
        for c in bloqueados:
            print(f"  bloqueado: #stkkc-{c['stkkc_id']} {c['empresa']} {c['cnpj']}")
        return 0
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        gravar(conn, clientes, datetime.now())
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

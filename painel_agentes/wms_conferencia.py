# -*- coding: utf-8 -*-
"""
Rascunho da conferencia cega do recebimento por etapas (Hugo, 28/11).

Durante a conferencia o operador so REGISTRA o que contou (quantidade ou
caixas bipadas); nada entra na DOCA. O saldo so e lancado quando a
conferencia e finalizada (aplicar), na mesma chamada que encerra o
recebimento. Recontar um item = limpar o rascunho dele e contar de novo.

Sem Flask. Rodar os testes (da raiz): py -3.11 -m unittest painel_agentes.test_wms_conferencia -v
"""
import wms
import wms_caixas
import wms_doca
import wms_pedidos
from wms import ErroWMS

_SQL = """
CREATE TABLE IF NOT EXISTS wms_conferencia_rascunho (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    recebimento_id INTEGER NOT NULL,
    item_id        INTEGER NOT NULL,
    uuid           TEXT NOT NULL UNIQUE,   -- QTD: uuid do aparelho; CAIXA: cx-<serial>
    serial         TEXT,                   -- preenchido so na caixa
    lote           TEXT NOT NULL DEFAULT '',
    validade       TEXT,
    quantidade     REAL NOT NULL,
    criado_em      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wms_conf_rasc_rec ON wms_conferencia_rascunho(recebimento_id, item_id);
"""


def garantir_tabela(conn) -> None:
    conn.executescript(_SQL)


def _item_aberto(conn, recebimento_id: int, item_id: int) -> dict:
    item = conn.execute(
        "SELECT i.*, r.estado AS estado_rec FROM wms_recebimento_itens i "
        "JOIN wms_recebimentos r ON r.id = i.recebimento_id WHERE i.id = ? AND i.recebimento_id = ?",
        (int(item_id), int(recebimento_id))).fetchone()
    if not item:
        raise ErroWMS("Item nao pertence a esse recebimento.")
    if item["estado_rec"] != "ESPERADO":
        raise ErroWMS(f"Recebimento ja encerrado ({item['estado_rec']}).")
    if not item["produto_id"]:
        raise ErroWMS("Linha sem produto no catalogo: nao da pra conferir.")
    return dict(item)


def registrar_quantidade(conn, recebimento_id: int, item_id: int, quantidade, lote: str,
                         validade, uuid: str) -> dict:
    """Soma uma contagem ao rascunho do item. Idempotente pelo uuid do aparelho."""
    garantir_tabela(conn)
    _item_aberto(conn, recebimento_id, item_id)
    uuid = str(uuid or "").strip()
    if not uuid:
        raise ErroWMS("uuid do aparelho obrigatorio.")
    quantidade = round(float(quantidade or 0), 3)
    if not quantidade > 0 or quantidade != quantidade or quantidade == float("inf"):
        raise ErroWMS("Informe a quantidade.")
    cur = conn.execute(
        "INSERT OR IGNORE INTO wms_conferencia_rascunho (recebimento_id, item_id, uuid, lote, validade, "
        "quantidade, criado_em) VALUES (?,?,?,?,?,?,?)",
        (int(recebimento_id), int(item_id), uuid, str(lote or "").strip().upper(), validade or None,
         quantidade, wms.agora()))
    conn.commit()
    return {"duplicado": cur.rowcount == 0, "item": totais(conn, recebimento_id).get(int(item_id), _ZERO)}


def registrar_caixa(conn, recebimento_id: int, item_id: int, serial: str) -> dict:
    """Registra uma caixa bipada no rascunho (nao ativa). Bipe repetido nao soma de novo."""
    garantir_tabela(conn)
    item = _item_aberto(conn, recebimento_id, item_id)
    caixa = wms_caixas.obter_caixa(conn, serial)
    if not caixa:
        raise ErroWMS(f"Caixa {serial} nao existe.")
    if caixa["produto_id"] != item["produto_id"]:
        raise ErroWMS(f"Caixa {caixa['serial']} e de outro produto; nao entra nesta linha.")
    if caixa["situacao"] != "IMPRESSA":
        raise ErroWMS(f"Caixa {caixa['serial']} esta {caixa['situacao']} e nao pode ser conferida.")
    ja = conn.execute("SELECT item_id FROM wms_conferencia_rascunho WHERE serial = ?",
                      (caixa["serial"],)).fetchone()
    if ja and ja["item_id"] != int(item_id):
        raise ErroWMS(f"Caixa {caixa['serial']} ja foi bipada em outra linha.")
    cur = conn.execute(
        "INSERT OR IGNORE INTO wms_conferencia_rascunho (recebimento_id, item_id, uuid, serial, lote, validade, "
        "quantidade, criado_em) VALUES (?,?,?,?,?,?,?,?)",
        (int(recebimento_id), int(item_id), f"cx-{caixa['serial']}", caixa["serial"], caixa["lote"] or "",
         caixa["validade"] or None, float(caixa["qtd_un"]), wms.agora()))
    conn.commit()
    return {"duplicado": cur.rowcount == 0, "serial": caixa["serial"],
            "item": totais(conn, recebimento_id).get(int(item_id), _ZERO)}


def limpar_item(conn, recebimento_id: int, item_id: int) -> None:
    """Recontagem: apaga o que foi registrado na linha; o operador conta de novo."""
    garantir_tabela(conn)
    _item_aberto(conn, recebimento_id, item_id)
    conn.execute("DELETE FROM wms_conferencia_rascunho WHERE recebimento_id = ? AND item_id = ?",
                 (int(recebimento_id), int(item_id)))
    conn.commit()


_ZERO = {"quantidade": 0.0, "caixas": 0}


def totais(conn, recebimento_id: int) -> dict:
    """{item_id: {quantidade, caixas}} do que esta registrado e ainda nao entrou na DOCA."""
    garantir_tabela(conn)
    return {r["item_id"]: {"quantidade": round(float(r["q"] or 0), 3), "caixas": int(r["c"] or 0)}
            for r in conn.execute(
                "SELECT item_id, SUM(quantidade) AS q, COUNT(serial) AS c FROM wms_conferencia_rascunho "
                "WHERE recebimento_id = ? GROUP BY item_id", (int(recebimento_id),))}


def aplicar(conn, recebimento_id: int, *, operador: dict | None = None, dispositivo: str = "") -> int:
    """Lanca o rascunho na DOCA (ENTRADA + barra do recebimento; caixas viram EM_ESTOQUE).
    Idempotente: uuids fixos, entao resposta perdida + nova tentativa nao soma de novo.
    Devolve quantas linhas do rascunho foram lancadas."""
    garantir_tabela(conn)
    linhas = conn.execute(
        "SELECT * FROM wms_conferencia_rascunho WHERE recebimento_id = ? ORDER BY id",
        (int(recebimento_id),)).fetchall()
    if not linhas:
        return 0
    doca = wms_doca.garantir_doca(conn)
    for r in linhas:
        if r["serial"]:
            # confirmar_sobra: na conferencia cega a divergencia aparece na tela de finalizacao
            wms_caixas.ativar_caixa(conn, r["serial"], doca, operador=operador,
                                    recebimento_id=int(recebimento_id), item_id=r["item_id"],
                                    dispositivo=dispositivo, confirmar_sobra=True)
            continue
        item = conn.execute("SELECT produto_id, linha FROM wms_recebimento_itens WHERE id = ?",
                            (r["item_id"],)).fetchone()
        uuid = f"conf-{r['uuid']}"
        wms.registrar_movimento(conn, tipo="ENTRADA", produto_id=item["produto_id"], quantidade=r["quantidade"],
                                lote=r["lote"], validade=r["validade"], destino=doca, operador=operador,
                                uuid=uuid, observacao=f"Conferencia do recebimento {recebimento_id} linha {item['linha']}",
                                dispositivo=dispositivo)
        wms_pedidos.contabilizar_enderecamento(conn, recebimento_id, r["item_id"], r["quantidade"], uuid)
    conn.execute("DELETE FROM wms_conferencia_rascunho WHERE recebimento_id = ?", (int(recebimento_id),))
    conn.commit()
    return len(linhas)

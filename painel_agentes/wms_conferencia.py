# -*- coding: utf-8 -*-
"""
Rascunho da conferencia cega do recebimento por etapas (Hugo, 28/11).

Durante a conferencia o operador so REGISTRA o que contou (quantidade ou
caixas bipadas); nada entra na DOCA. O saldo so e lancado quando a
conferencia e finalizada (aplicar), na mesma chamada que encerra o
recebimento. Recontar um item = limpar o rascunho dele e contar de novo.

Sem Flask. Rodar os testes (da raiz): py -3.11 -m unittest painel_agentes.test_wms_conferencia -v
"""
import math
import sqlite3

from nucleo import cross_entrada
import wms
import wms_caixas
import wms_doca
import wms_fila_impressao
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


def _ler_peso(valor) -> float:
    """Peso em kg digitado ou lido da balanca: aceita virgula; recusa vazio, texto, zero, negativo e nao finito."""
    if valor is None or isinstance(valor, bool):
        raise ErroWMS("Informe o peso.")
    try:
        peso = float(str(valor).strip().replace(",", "."))
    except ValueError:
        raise ErroWMS("Peso invalido: use so numeros (ex.: 1,25).")
    if not math.isfinite(peso) or peso <= 0:
        raise ErroWMS("O peso precisa ser maior que zero.")
    return round(peso, 3)


def registrar_pesada(conn, recebimento_id: int, item_id: int, peso_kg, uuid: str, lote: str, validade,
                     operador: dict | None = None) -> dict:
    """Pesagem de UMA unidade na entrada: cria a caixa com o peso (NF em kg: qtd_un = peso), enfileira a
    etiqueta e registra a caixa no rascunho da conferencia. Idempotente pelo uuid do aparelho: repetir
    devolve a mesma caixa/etiqueta e so completa o rascunho se a queda deixou faltando."""
    garantir_tabela(conn)
    uuid = str(uuid or "").strip()
    if not uuid:
        raise ErroWMS("uuid do aparelho obrigatorio.")
    item = _item_aberto(conn, recebimento_id, item_id)
    produto = wms.obter_produto(conn, item["produto_id"])
    if not produto["pesar_entrada"]:
        raise ErroWMS("Este produto nao esta marcado para pesar na entrada.")
    peso = _ler_peso(peso_kg)
    if produto["peso_min_kg"] is not None and not produto["peso_min_kg"] <= peso <= produto["peso_max_kg"]:
        raise ErroWMS(f"Peso {wms.formatar_peso(peso)} fora da faixa deste produto "
                      f"({wms.formatar_peso(produto['peso_min_kg'])} a {wms.formatar_peso(produto['peso_max_kg'])}).")

    def _existente():
        return conn.execute("SELECT serial, produto_id, impressao_id, peso_kg FROM wms_caixas WHERE uuid_pesada = ?",
                            (uuid,)).fetchone()

    caixa = _existente()
    duplicado = caixa is not None
    if duplicado and round(float(caixa["peso_kg"]), 3) != peso:
        # resposta perdida + peso novo: reimprimir a etiqueta do peso antigo colaria o peso errado na peca da balanca
        raise ErroWMS(f"Essa pesada ja foi registrada com {wms.formatar_peso(float(caixa['peso_kg']))}. "
                      f"Confira a lista abaixo antes de pesar de novo.")
    if caixa is None:
        try:
            criada = wms_caixas.criar_caixas(conn, produto_id=item["produto_id"], lote=lote, validade=validade,
                                             qtd_un=peso, quantidade=1, operador=operador, peso_kg=peso,
                                             uuid_pesada=uuid)
            caixa = {"serial": criada["seriais"][0], "produto_id": item["produto_id"],
                     "impressao_id": criada["impressao_id"], "peso_kg": peso}
        except sqlite3.IntegrityError:       # duas chamadas com o mesmo uuid ao mesmo tempo: a outra venceu
            conn.rollback()
            caixa = _existente()
            duplicado = True
            if caixa is None:
                raise
    if caixa["produto_id"] != item["produto_id"]:
        raise ErroWMS("Esse uuid ja foi usado em outro produto.")
    registrar_caixa(conn, recebimento_id, item_id, caixa["serial"])
    return {"serial": caixa["serial"], "impressao_id": caixa["impressao_id"], "duplicado": duplicado,
            "peso_kg": float(caixa["peso_kg"]), "item": totais(conn, recebimento_id).get(int(item_id), _ZERO)}


def pesadas_do_recebimento(conn, recebimento_id: int) -> dict:
    """{item_id: [{serial, peso_kg, impressao_id, impresso}]} das pesadas ainda no rascunho (as canceladas
    saem). `impresso` = o trabalho da fila ja esta IMPRESSO; falso mostra "reimprimir" na tela."""
    garantir_tabela(conn)
    wms_caixas.garantir_tabelas(conn)    # a rota do recebimento abre a conexao sem migrar wms_caixas
    saida: dict = {}
    for r in conn.execute(
            "SELECT r.item_id, r.serial, c.peso_kg, c.impressao_id, f.situacao FROM wms_conferencia_rascunho r "
            "JOIN wms_caixas c ON c.serial = r.serial LEFT JOIN wms_fila_impressao f ON f.id = c.impressao_id "
            "WHERE r.recebimento_id = ? AND c.uuid_pesada IS NOT NULL ORDER BY r.id", (int(recebimento_id),)):
        saida.setdefault(r["item_id"], []).append(
            {"serial": r["serial"], "peso_kg": float(r["peso_kg"]), "impressao_id": r["impressao_id"],
             "impresso": r["situacao"] == "IMPRESSO"})
    return saida


def cancelar_pesada(conn, recebimento_id: int, item_id: int, serial: str, operador: dict | None = None) -> dict:
    """Cancela UMA pesada errada: tira so a linha dessa caixa do rascunho, cancela a caixa e a etiqueta
    ainda pendente. Repetir e inofensivo (duplicado=True)."""
    garantir_tabela(conn)
    item = _item_aberto(conn, recebimento_id, item_id)
    caixa = wms_caixas.obter_caixa(conn, serial)
    if not caixa or caixa["produto_id"] != item["produto_id"] or caixa.get("uuid_pesada") is None:
        raise ErroWMS("Essa caixa nao e uma pesada deste item.")
    linha = conn.execute("SELECT recebimento_id, item_id FROM wms_conferencia_rascunho WHERE serial = ?",
                         (caixa["serial"],)).fetchone()
    if linha and (linha["recebimento_id"], linha["item_id"]) != (int(recebimento_id), int(item_id)):
        raise ErroWMS("Essa pesada pertence a outra linha do recebimento.")
    if caixa["situacao"] not in ("IMPRESSA", "CANCELADA"):
        raise ErroWMS(f"Caixa {caixa['serial']} esta {caixa['situacao']} e nao pode ser cancelada.")
    conn.execute("DELETE FROM wms_conferencia_rascunho WHERE serial = ?", (caixa["serial"],))
    conn.commit()
    duplicado = caixa["situacao"] == "CANCELADA"
    if not duplicado:
        wms_caixas.cancelar_caixa(conn, caixa["serial"], "Pesagem cancelada na conferencia", operador=operador)
    if caixa["impressao_id"]:
        wms_fila_impressao.cancelar_trabalho(conn, caixa["impressao_id"])
    return {"serial": caixa["serial"], "duplicado": duplicado,
            "item": totais(conn, recebimento_id).get(int(item_id), _ZERO)}


def limpar_item(conn, recebimento_id: int, item_id: int) -> None:
    """Recontagem: apaga o que foi registrado na linha; o operador conta de novo."""
    garantir_tabela(conn)
    _item_aberto(conn, recebimento_id, item_id)
    wms_caixas.garantir_tabelas(conn)
    pesadas = conn.execute(   # pesada ja tem etiqueta colada na peca e a tela de pesagem nao bipa: cancela, nao orfa
        "SELECT r.serial, c.impressao_id FROM wms_conferencia_rascunho r JOIN wms_caixas c ON c.serial = r.serial "
        "WHERE r.recebimento_id = ? AND r.item_id = ? AND c.uuid_pesada IS NOT NULL AND c.situacao = 'IMPRESSA'",
        (int(recebimento_id), int(item_id))).fetchall()
    conn.execute("DELETE FROM wms_conferencia_rascunho WHERE recebimento_id = ? AND item_id = ?",
                 (int(recebimento_id), int(item_id)))
    conn.commit()
    for r in pesadas:
        wms_caixas.cancelar_caixa(conn, r["serial"], "Recontagem do item na conferencia")
        if r["impressao_id"]:
            wms_fila_impressao.cancelar_trabalho(conn, r["impressao_id"])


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
    if cross_entrada.recebimento_e_cross(conn, recebimento_id):
        # Cross nao vira estoque: so anda a barra do recebimento (senao o recebimento fecha em DIVERGENCIA)
        for r in linhas:
            wms_pedidos.contabilizar_enderecamento(conn, recebimento_id, r["item_id"], r["quantidade"],
                                                   f"conf-{r['uuid']}")
        conn.execute("DELETE FROM wms_conferencia_rascunho WHERE recebimento_id = ?", (int(recebimento_id),))
        conn.commit()
        return len(linhas)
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


def volumes_do_rascunho(conn, recebimento_id: int) -> int:
    """Volumes contados ate agora (soma do rascunho); ler ANTES de aplicar, que apaga o rascunho."""
    return int(round(sum(t["quantidade"] for t in totais(conn, recebimento_id).values())))


def finalizar_cross(conn, recebimento_id: int, volumes: int, operador: dict | None, config: dict,
                    enviar=None) -> dict | None:
    """Depois de encerrar o recebimento Cross: marca a entrada conferida e etiqueta os volumes contados,
    so na primeira vez. Contagem diferente da NF: aviso interno ao escritorio (nao o relatorio de faltas
    ao cliente; o pedido na Stokki fica como esta).
    Ordem pensada para recuperar de falha: guarda a contagem, ETIQUETA, e so entao marca conferido. Se a
    etiqueta falhar (a excecao sobe), conferido_em segue NULL e um novo encerrar refaz usando a contagem
    guardada (etiquetar e idempotente pelo mesmo total). Ja conferido, ou sem contagem alguma: None."""
    import expedicao_volumes
    import wms_chegada_avisos
    s = cross_entrada.situacao_conferencia(conn, recebimento_id)
    if not s or s["conferido_em"] is not None:
        return None
    volumes = int(volumes or 0)
    if volumes > 0:
        cross_entrada.gravar_volumes_contados(conn, recebimento_id, volumes)
    else:
        volumes = int(s["volumes_contados"] or 0)   # repeticao do encerrar: rascunho ja vazio
    if volumes <= 0:
        return None
    expedicao_volumes.etiquetar(conn, s["codigo_pedido"], volumes, operador, confirmado=True)
    r = cross_entrada.marcar_conferido(conn, recebimento_id, volumes)
    if not r or not r["primeira_vez"]:
        return r
    # Task 13 liga aqui: enfileirar a pos-conferencia (liberar o pedido para a rota).
    if r["volumes_nf"] is not None and int(r["volumes_nf"]) != r["volumes_contados"]:
        wms_chegada_avisos.avisar_contagem_cross(config, r["codigo_pedido"], r["volumes_nf"],
                                                 r["volumes_contados"], enviar=enviar)
    return r

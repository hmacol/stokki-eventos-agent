"""Cadastro de produto proprio: estados, validacao e eventos.

Produto novo de uma NF de entrada nasce PENDENTE (do XML); o cliente completa
no portal (PREENCHIDO); a equipe aprova (APROVADO); o sistema cria na Stokki
(NA_STOKKI). Produto legado (cadastro_estado NULL) nao passa por este fluxo.

Biblioteca pura (sqlite + stdlib). Toda funcao recebe `conn` com
row_factory=sqlite3.Row e faz commit ao final da operacao.
"""
import json
import math
import sqlite3
from datetime import datetime

CAMPOS_EDITAVEIS = ("unidade", "usa_caixas", "qtd_por_caixa", "dun",
                    "peso_liquido_kg", "peso_bruto_kg", "comprimento_cm",
                    "largura_cm", "altura_cm", "controla_lote",
                    "controla_validade", "temperatura")
CAMPOS_OBRIGATORIOS = ("unidade", "usa_caixas", "qtd_por_caixa",
                       "peso_liquido_kg", "peso_bruto_kg", "comprimento_cm",
                       "largura_cm", "altura_cm")

PREFIXO_EDITADOS = "editado pela equipe: "

_NUMERICOS = ("qtd_por_caixa", "peso_liquido_kg", "peso_bruto_kg",
              "comprimento_cm", "largura_cm", "altura_cm")
_BOOLEANOS = ("usa_caixas", "controla_lote", "controla_validade")

_COLUNAS = (("cadastro_estado", "TEXT"), ("usa_caixas", "INTEGER"),
            ("ncm", "TEXT"), ("peso_bruto_kg", "REAL"),
            ("comprimento_cm", "REAL"), ("largura_cm", "REAL"),
            ("altura_cm", "REAL"), ("campos_protegidos", "TEXT"),
            ("cadastro_motivo", "TEXT"), ("cadastro_xml_nf", "TEXT"))

# (de, para) permitidos
_TRANSICOES = {
    ("PENDENTE", "PREENCHIDO"),
    ("PENDENTE", "APROVADO"),     # equipe finalizando direto
    ("PREENCHIDO", "APROVADO"),
    ("PREENCHIDO", "PENDENTE"),   # devolvido
    ("APROVADO", "NA_STOKKI"),
}


class ErroCadastro(Exception):
    def __init__(self, mensagem, codigo="estado"):
        super().__init__(mensagem)
        self.codigo = codigo


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def garantir_colunas(conn) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(wms_produtos)")}
    for nome, tipo in _COLUNAS:
        if nome not in cols:
            try:
                conn.execute(f"ALTER TABLE wms_produtos ADD COLUMN {nome} {tipo}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
    conn.execute(
        "CREATE TABLE IF NOT EXISTS wms_produto_cadastro_eventos ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, produto_id INTEGER NOT NULL, "
        "de TEXT, para TEXT, por TEXT, motivo TEXT, criado_em TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wms_prod_cad_ev_produto "
                 "ON wms_produto_cadastro_eventos(produto_id)")
    conn.commit()


def _vazio(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _carregar(conn, produto_id) -> dict:
    r = conn.execute("SELECT * FROM wms_produtos WHERE id=?", (produto_id,)).fetchone()
    if r is None:
        raise ErroCadastro(f"produto {produto_id} nao encontrado", "nao_encontrado")
    return dict(r)


def _mudar(conn, produto_id, de, para, por, motivo="", extra: dict | None = None) -> None:
    """Valida o estado e grava estado + `extra` (colunas) + evento num so UPDATE/transacao.

    Qualquer falha (estado, constraint) desfaz tudo e vira ErroCadastro.
    """
    if (de, para) not in _TRANSICOES:
        raise ErroCadastro(f"transicao invalida {de}->{para}", "estado")
    extra = extra or {}
    sets = "".join(f", {k}=?" for k in extra)
    try:
        cur = conn.execute(
            f"UPDATE wms_produtos SET cadastro_estado=?, atualizado_em=?{sets} "
            "WHERE id=? AND cadastro_estado=?",
            (para, _agora(), *extra.values(), produto_id, de))
        if cur.rowcount != 1:
            conn.rollback()
            raise ErroCadastro(f"produto {produto_id} nao esta em {de}", "estado")
        conn.execute(
            "INSERT INTO wms_produto_cadastro_eventos (produto_id, de, para, por, motivo, criado_em) "
            "VALUES (?,?,?,?,?,?)", (produto_id, de, para, por, motivo or "", _agora()))
    except sqlite3.IntegrityError as e:
        conn.rollback()
        raise ErroCadastro(f"dado recusado pelo banco: {e}", "campo")


def criar_pendente_do_xml(conn, embarcador_id: int, embarcador: str, item: dict, nf: str,
                          commit: bool = True) -> int:
    """`commit=False`: o chamador controla a transacao (varios pendentes de uma NF)."""
    sku = str(item.get("sku") or "").strip().upper()
    if not sku:
        raise ErroCadastro("item sem sku", "campo")
    r = conn.execute("SELECT id FROM wms_produtos WHERE embarcador_id=? AND UPPER(sku)=?",
                     (embarcador_id, sku)).fetchone()
    if r:
        return r["id"]
    cur = conn.execute(
        "INSERT INTO wms_produtos (sku, descricao, embarcador, embarcador_id, ean, dun, "
        "unidade, ncm, ativo, origem, cadastro_estado, cadastro_xml_nf, atualizado_em) "
        "VALUES (?,?,?,?,?,?,?,?,0,'XML','PENDENTE',?,?)",
        (sku, str(item.get("descricao") or sku), embarcador, embarcador_id,
         item.get("ean") or None, item.get("dun") or None,
         item.get("unidade") or "UN", item.get("ncm") or None, nf, _agora()))
    if commit:
        conn.commit()
    return cur.lastrowid


def faltando(produto: dict) -> list[str]:
    falta = []
    for c in CAMPOS_OBRIGATORIOS:
        if c == "qtd_por_caixa" and produto.get("usa_caixas") != 1:
            continue
        if _vazio(produto.get(c)):
            falta.append(c)
    return falta


# faixa aceita por campo: (minimo, maximo, rotulo da unidade)
_FAIXAS = {
    "peso_liquido_kg": (0.0001, 100000, "kg"),
    "peso_bruto_kg": (0.0001, 100000, "kg"),
    "comprimento_cm": (0.1, 10000, "cm"),
    "largura_cm": (0.1, 10000, "cm"),
    "altura_cm": (0.1, 10000, "cm"),
    "qtd_por_caixa": (1, 100000, "unidades"),
}
_FAIXA_PADRAO = (0.0001, 100000, "")
MAX_TEXTO = 60


def _fmt(n) -> str:
    return f"{n:g}".replace(".", ",")


def normalizar_numero(valor, campo: str | None = None) -> float:
    """Numero positivo e finito, dentro da faixa do `campo` (ver _FAIXAS)."""
    nome = campo or "numero"
    try:
        if isinstance(valor, str):
            valor = valor.strip().replace(",", ".")
        n = float(valor)
    except (TypeError, ValueError):
        raise ErroCadastro(f"{nome}: numero invalido: {valor!r}", "campo")
    if math.isnan(n) or math.isinf(n) or n <= 0:
        raise ErroCadastro(f"{nome}: numero invalido: {valor!r}", "campo")
    minimo, maximo, un = _FAIXAS.get(campo, _FAIXA_PADRAO)
    if n < minimo or n > maximo:
        raise ErroCadastro(f"{nome}: informe um valor entre {_fmt(minimo)} e {_fmt(maximo)} {un}".rstrip(), "campo")
    if campo == "qtd_por_caixa" and n != int(n):
        raise ErroCadastro(f"{nome}: informe um numero inteiro de unidades por caixa", "campo")
    return n


def _limpar(dados: dict | None) -> dict:
    """Filtra pelos campos editaveis e normaliza tipos ('' / None viram NULL)."""
    saida = {}
    for k, v in (dados or {}).items():
        if k not in CAMPOS_EDITAVEIS:
            continue
        if k in _NUMERICOS:
            saida[k] = None if _vazio(v) else normalizar_numero(v, k)
        elif k in _BOOLEANOS:
            saida[k] = None if _vazio(v) else (1 if str(v).strip().lower() in ("1", "true", "sim", "s") else 0)
        else:
            texto = None if _vazio(v) else str(v).strip()
            if texto is not None and len(texto) > MAX_TEXTO:
                raise ErroCadastro(f"{k}: no maximo {MAX_TEXTO} caracteres", "campo")
            saida[k] = texto
    # colunas NOT NULL: vazio vira o default (unidade, temperatura) ou e descartado
    if "unidade" in saida and saida["unidade"] is None:
        saida["unidade"] = "UN"
    if "temperatura" in saida and saida["temperatura"] is None:
        saida["temperatura"] = ""
    for c in ("controla_lote", "controla_validade"):
        if c in saida and saida[c] is None:
            del saida[c]
    return saida


def _gravar_campos(conn, produto_id, campos: dict) -> None:
    if not campos:
        return
    sets = ", ".join(f"{k}=?" for k in campos)
    cur = conn.execute(f"UPDATE wms_produtos SET {sets}, atualizado_em=? WHERE id=? AND cadastro_estado='PENDENTE'",
                       (*campos.values(), _agora(), produto_id))
    if cur.rowcount != 1:
        conn.rollback()
        raise ErroCadastro(f"produto {produto_id} nao esta mais em PENDENTE", "estado")


def salvar_rascunho(conn, produto_id, dados: dict | None, por: str) -> dict:
    p = _carregar(conn, produto_id)
    if p["cadastro_estado"] != "PENDENTE":
        raise ErroCadastro(f"produto em {p['cadastro_estado']}: rascunho so em PENDENTE", "estado")
    campos = _limpar(dados)
    _gravar_campos(conn, produto_id, campos)
    conn.commit()
    return _carregar(conn, produto_id)


def enviar_para_aprovacao(conn, produto_id, por: str) -> dict:
    p = _carregar(conn, produto_id)
    if p["cadastro_estado"] == "PREENCHIDO":
        return p
    falta = faltando(p)
    if falta and p["cadastro_estado"] == "PENDENTE":
        raise ErroCadastro("campos obrigatorios faltando: " + ", ".join(falta), "campo")
    _mudar(conn, produto_id, p["cadastro_estado"], "PREENCHIDO", por)
    conn.commit()
    return _carregar(conn, produto_id)


def aprovar(conn, produto_id, por: str, dados: dict | None = None) -> dict:
    p = _carregar(conn, produto_id)
    if p["cadastro_estado"] == "APROVADO":
        return p
    if p["cadastro_estado"] not in ("PREENCHIDO", "PENDENTE"):
        raise ErroCadastro(f"produto em {p['cadastro_estado']}: nao pode aprovar", "estado")
    novos = _limpar(dados)
    antes = dict(p)
    p.update(novos)
    falta = faltando(p)
    if falta:
        raise ErroCadastro("campos obrigatorios faltando: " + ", ".join(falta), "campo")
    mudados = [k for k, v in novos.items()
               if (None if _vazio(v) else v) != (None if _vazio(antes.get(k)) else antes.get(k))]
    protegidos = [c for c in CAMPOS_EDITAVEIS if not _vazio(p.get(c))]
    # a origem "Equipe" de cada campo fica no motivo do evento (sem coluna nova)
    editados = f"{PREFIXO_EDITADOS}{', '.join(mudados)}" if mudados else ""
    _mudar(conn, produto_id, p["cadastro_estado"], "APROVADO", por, editados,
           extra={**novos, "campos_protegidos": json.dumps(protegidos)})
    conn.commit()
    return _carregar(conn, produto_id)


def devolver(conn, produto_id, por: str, motivo: str) -> dict:
    if _vazio(motivo):
        raise ErroCadastro("motivo obrigatorio para devolver", "campo")
    p = _carregar(conn, produto_id)
    _mudar(conn, produto_id, p["cadastro_estado"], "PENDENTE", por, motivo.strip(),
           extra={"cadastro_motivo": motivo.strip()})
    conn.commit()
    return _carregar(conn, produto_id)


def marcar_na_stokki(conn, produto_id, stokki_id: int, por: str) -> dict:
    p = _carregar(conn, produto_id)
    # ativo=1: o pendente nasce inativo (invisivel aos leitores de catalogo); ao entrar na Stokki aparece
    _mudar(conn, produto_id, p["cadastro_estado"], "NA_STOKKI", por, extra={"stokki_id": stokki_id, "ativo": 1})
    conn.commit()
    return _carregar(conn, produto_id)


def alertas(produto: dict) -> list[str]:
    msgs = []
    liq, bruto = produto.get("peso_liquido_kg"), produto.get("peso_bruto_kg")
    if liq is not None and bruto is not None and bruto < liq:
        msgs.append("Peso bruto menor que o peso líquido.")
    medidas = [produto.get(c) for c in ("comprimento_cm", "largura_cm", "altura_cm")]
    if any(m is not None and m <= 0 for m in medidas):
        msgs.append("Medida zerada ou negativa.")
    elif bruto and all(m is not None for m in medidas):
        litros = medidas[0] * medidas[1] * medidas[2] / 1000.0
        dens = bruto / litros if litros > 0 else None
        if dens is not None and (dens < 0.02 or dens > 3):
            msgs.append(f"Densidade suspeita ({dens:.2f} kg/L): confira peso e medidas.")
    return msgs


def pronto_para_pe(produto: dict) -> bool:
    return produto.get("cadastro_estado") in (None, "NA_STOKKI")

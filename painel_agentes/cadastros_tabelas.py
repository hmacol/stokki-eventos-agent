# -*- coding: utf-8 -*-
"""
Cadastros por tela (20/12, Hugo): tabelas que antes eram preenchidas direto no
banco passam a ter tela propria no grupo "Cadastros" do menu.

Este modulo e o motor: valida, grava, exclui e guarda o historico de quem
mudou o que. As definicoes de cada cadastro ficam em cadastros_definicoes.py;
cada uma ganha URL, endpoint e item de menu proprios (ver registrar()).
"""
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "dados" / "dados.db"

TIPOS = ("texto", "multilinha", "numero", "sim_nao", "opcoes", "json")


class ErroCadastro(ValueError):
    pass


@dataclass(frozen=True)
class Campo:
    nome: str
    rotulo: str
    tipo: str = "texto"
    obrigatorio: bool = False
    opcoes: tuple = ()
    editavel: bool = True   # False: aparece na lista, mas a tela nao grava
    dica: str = ""
    padrao: object = None   # valor com que o formulario de inclusao ja abre


@dataclass(frozen=True)
class Cadastro:
    slug: str
    tabela: str
    titulo: str
    descricao: str
    chave: str
    campos: tuple
    ordem: str
    chave_automatica: bool = False
    pode_criar: bool = True
    pode_excluir: bool = True
    carimbo_agora: tuple = ()      # colunas preenchidas com a data/hora da alteracao
    carimbo_usuario: tuple = ()    # colunas preenchidas com quem alterou
    validar: object = None         # validar(registro_mesclado: dict) -> None; levanta ErroCadastro
    preparar: object = None        # preparar() -> None; roda ao abrir a tela (cria a tabela que falta)


def conectar() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def garantir_historico(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cadastros_historico (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            tabela  TEXT NOT NULL,
            chave   TEXT NOT NULL,
            acao    TEXT NOT NULL,
            antes   TEXT,
            depois  TEXT,
            usuario TEXT,
            em      TEXT NOT NULL
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_cadastros_historico ON cadastros_historico (tabela, chave)")
    conn.commit()


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _colunas(cad) -> list:
    nomes = [cad.chave] if cad.chave_automatica else []
    nomes += [c.nome for c in cad.campos]
    return nomes


def _linha(conn, cad, chave):
    cols = ", ".join(f'"{c}"' for c in _colunas(cad) + [c for c in cad.carimbo_agora + cad.carimbo_usuario
                                                       if c not in _colunas(cad)])
    r = conn.execute(f'SELECT {cols} FROM "{cad.tabela}" WHERE "{cad.chave}" = ?', (chave,)).fetchone()
    return dict(r) if r else None


def listar(conn, cad) -> list:
    cols = ", ".join(f'"{c}"' for c in _colunas(cad) + [c for c in cad.carimbo_agora + cad.carimbo_usuario
                                                       if c not in _colunas(cad)])
    return [dict(r) for r in conn.execute(f'SELECT {cols} FROM "{cad.tabela}" ORDER BY {cad.ordem}')]


def _vazio(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _normalizar(campo, valor):
    """Valor da tela -> valor gravavel. Levanta ErroCadastro com o nome do campo."""
    if campo.tipo == "sim_nao":
        if isinstance(valor, str):
            return 1 if valor.strip().lower() in ("1", "true", "on", "sim", "s", "yes") else 0
        return 1 if valor else 0
    if _vazio(valor):
        if campo.obrigatorio:
            raise ErroCadastro(f"{campo.rotulo}: preencha este campo.")
        return None
    if campo.tipo == "numero":
        txt = str(valor).strip()
        if "," in txt:
            txt = txt.replace(".", "").replace(",", ".")
        try:
            return float(txt)
        except ValueError:
            raise ErroCadastro(f"{campo.rotulo}: use um número (ex.: 340,00).") from None
    txt = str(valor).strip()
    if campo.tipo == "opcoes" and txt not in campo.opcoes:
        raise ErroCadastro(f"{campo.rotulo}: use uma das opções: {', '.join(campo.opcoes)}.")
    if campo.tipo == "json":
        try:
            json.loads(txt)
        except ValueError:
            raise ErroCadastro(f"{campo.rotulo}: o texto não é um JSON válido.") from None
    return txt


def _historico(conn, cad, chave, acao, antes, depois, usuario):
    conn.execute("INSERT INTO cadastros_historico (tabela, chave, acao, antes, depois, usuario, em) VALUES (?,?,?,?,?,?,?)",
                 (cad.tabela, str(chave), acao,
                  json.dumps(antes, ensure_ascii=False) if antes is not None else None,
                  json.dumps(depois, ensure_ascii=False) if depois is not None else None,
                  usuario, _agora()))


def _traduzir_integridade(e: sqlite3.IntegrityError, cad) -> ErroCadastro:
    msg = str(e)
    if "UNIQUE" in msg or "PRIMARY KEY" in msg:
        return ErroCadastro(f"{cad.titulo}: já existe um registro com esse valor.")
    if "NOT NULL" in msg:
        return ErroCadastro(f"{cad.titulo}: falta um campo obrigatório ({msg.rsplit('.', 1)[-1]}).")
    return ErroCadastro(f"{cad.titulo}: a tabela não aceitou o valor ({msg}).")


def salvar(conn, cad, dados: dict, usuario: str, chave_original=None) -> dict:
    """Inclui (sem chave_original) ou edita (com ela). Na edicao so entram os campos enviados."""
    editando = chave_original is not None
    if not editando and not cad.pode_criar:
        raise ErroCadastro(f"{cad.titulo}: este cadastro não aceita inclusão pela tela.")
    antes = None
    if editando:
        antes = _linha(conn, cad, chave_original)
        if antes is None:
            raise ErroCadastro(f"{cad.titulo}: registro não encontrado.")

    novos = {}
    for campo in cad.campos:
        if not campo.editavel:
            continue
        if campo.nome == cad.chave and editando:
            continue   # a chave nunca muda na edicao
        if campo.nome not in dados:
            if not editando and campo.obrigatorio:
                raise ErroCadastro(f"{campo.rotulo}: preencha este campo.")
            continue
        novos[campo.nome] = _normalizar(campo, dados[campo.nome])

    mesclado = {**(antes or {}), **novos}
    if cad.validar:
        cad.validar(mesclado)
    agora, quem = _agora(), usuario or ""
    for col in cad.carimbo_agora:
        novos[col] = agora
    for col in cad.carimbo_usuario:
        novos[col] = quem

    try:
        if editando:
            if novos:
                sets = ", ".join(f'"{c}" = ?' for c in novos)
                conn.execute(f'UPDATE "{cad.tabela}" SET {sets} WHERE "{cad.chave}" = ?', (*novos.values(), chave_original))
            chave = chave_original
        else:
            if not cad.chave_automatica and cad.chave in novos and \
                    conn.execute(f'SELECT 1 FROM "{cad.tabela}" WHERE "{cad.chave}" = ?', (novos[cad.chave],)).fetchone():
                raise ErroCadastro(f"{cad.titulo}: já existe um registro com esse valor.")
            cols = ", ".join(f'"{c}"' for c in novos)
            cur = conn.execute(f'INSERT INTO "{cad.tabela}" ({cols}) VALUES ({", ".join("?" * len(novos))})',
                               tuple(novos.values()))
            chave = cur.lastrowid if cad.chave_automatica else novos[cad.chave]
        depois = _linha(conn, cad, chave)
        garantir_historico(conn)
        _historico(conn, cad, chave, "EDITOU" if editando else "INCLUIU", antes, depois, quem)
        conn.commit()
    except sqlite3.IntegrityError as e:
        conn.rollback()
        raise _traduzir_integridade(e, cad) from None
    except Exception:
        conn.rollback()
        raise
    return depois


def excluir(conn, cad, chave, usuario: str) -> dict:
    if not cad.pode_excluir:
        raise ErroCadastro(f"{cad.titulo}: este cadastro não aceita exclusão pela tela.")
    antes = _linha(conn, cad, chave)
    if antes is None:
        raise ErroCadastro(f"{cad.titulo}: registro não encontrado.")
    try:
        conn.execute(f'DELETE FROM "{cad.tabela}" WHERE "{cad.chave}" = ?', (chave,))
        garantir_historico(conn)
        _historico(conn, cad, chave, "EXCLUIU", antes, None, usuario or "")
        conn.commit()
    except sqlite3.IntegrityError as e:
        conn.rollback()
        raise _traduzir_integridade(e, cad) from None
    except Exception:
        conn.rollback()
        raise
    return antes


def historico(conn, cad, chave) -> list:
    garantir_historico(conn)
    saida = []
    for r in conn.execute("SELECT * FROM cadastros_historico WHERE tabela = ? AND chave = ? ORDER BY id DESC",
                          (cad.tabela, str(chave))):
        d = dict(r)
        d["antes"] = json.loads(d["antes"]) if d["antes"] else None
        d["depois"] = json.loads(d["depois"]) if d["depois"] else None
        saida.append(d)
    return saida


def descrever(cad) -> dict:
    """O que a pagina precisa saber do cadastro (vai pro JSON da API)."""
    return {
        "slug": cad.slug, "titulo": cad.titulo, "descricao": cad.descricao,
        "chave": cad.chave, "chave_automatica": cad.chave_automatica,
        "pode_criar": cad.pode_criar, "pode_excluir": cad.pode_excluir,
        "campos": [{"nome": c.nome, "rotulo": c.rotulo, "tipo": c.tipo, "obrigatorio": c.obrigatorio,
                    "opcoes": list(c.opcoes), "editavel": c.editavel, "dica": c.dica, "padrao": c.padrao} for c in cad.campos],
    }


def registrar(app, requer_auth, exige_mesma_origem, usuario_atual, cadastros) -> None:
    """Cria, pra cada cadastro, a pagina /cadastros/<slug> e as APIs /api/cadastros/<slug>[/salvar|/excluir|/historico].
    Endpoints: cadastro_<slug>, api_cadastro_<slug>, ..._salvar, ..._excluir, ..._historico (slug com _ no lugar de -).
    Nivel total apenas (padrao do requer_auth)."""
    from flask import jsonify, render_template, request, url_for

    def _um(cad):
        base = cad.slug.replace("-", "_")

        def pagina():
            if cad.preparar:
                cad.preparar()
            return render_template("cadastro_tabela.html", cad=descrever(cad), urls={
                "lista": url_for(f"api_cadastro_{base}"), "salvar": url_for(f"api_cadastro_{base}_salvar"),
                "excluir": url_for(f"api_cadastro_{base}_excluir"), "historico": url_for(f"api_cadastro_{base}_historico")})

        def api_lista():
            conn = conectar()
            try:
                return jsonify({"cadastro": descrever(cad), "itens": listar(conn, cad)})
            finally:
                conn.close()

        def api_salvar():
            corpo = request.get_json(force=True, silent=True) or {}
            original = corpo.pop("chave_original", None)
            if original in ("", None):
                original = None
            conn = conectar()
            try:
                item = salvar(conn, cad, corpo, usuario_atual(), chave_original=original)
            except ErroCadastro as e:
                return jsonify({"erro": str(e)}), 400
            finally:
                conn.close()
            return jsonify({"ok": True, "item": item})

        def api_excluir():
            corpo = request.get_json(force=True, silent=True) or {}
            conn = conectar()
            try:
                item = excluir(conn, cad, corpo.get("chave"), usuario_atual())
            except ErroCadastro as e:
                return jsonify({"erro": str(e)}), 400
            finally:
                conn.close()
            return jsonify({"ok": True, "item": item})

        def api_historico():
            conn = conectar()
            try:
                return jsonify({"historico": historico(conn, cad, request.args.get("chave", ""))})
            finally:
                conn.close()

        app.add_url_rule(f"/cadastros/{cad.slug}", f"cadastro_{base}", requer_auth(pagina))
        app.add_url_rule(f"/api/cadastros/{cad.slug}", f"api_cadastro_{base}", requer_auth(api_lista))
        app.add_url_rule(f"/api/cadastros/{cad.slug}/salvar", f"api_cadastro_{base}_salvar",
                         requer_auth(exige_mesma_origem(api_salvar)), methods=["POST"])
        app.add_url_rule(f"/api/cadastros/{cad.slug}/excluir", f"api_cadastro_{base}_excluir",
                         requer_auth(exige_mesma_origem(api_excluir)), methods=["POST"])
        app.add_url_rule(f"/api/cadastros/{cad.slug}/historico", f"api_cadastro_{base}_historico",
                         requer_auth(api_historico))

    for cad in cadastros:
        _um(cad)

# -*- coding: utf-8 -*-
"""
Cadastro das classificacoes de Pedidos Parados (17/12, Hugo): as opcoes do
seletor da triagem deixam de ser fixas no codigo. Cada uma diz se cria
demanda em Demandas, qual o titulo da demanda e qual equipe vem sugerida.

Sete classificacoes tem comportamento amarrado no codigo (consulta Stokki /
Vuupt, botao Duplicar, e-mail do Cliente Retira): estas (SISTEMA) podem ter
o texto da demanda mexido, mas nao mudam de nome nem saem do cadastro.
As demais sao livres.

Todas as funcoes recebem a conexao (a mesma de pedidos_parados_triagem._conectar,
que chama garantir() pra criar e semear a tabela).
"""
from datetime import datetime

TITULO_MAX = 120
NOME_MAX = 40

# Tem acao propria na tela (Duplicar, Notificar, auto-classificacao pela Vuupt):
# criar Demanda em cima delas misturaria dois caminhos, entao o botao fica travado.
COM_ACAO_PROPRIA = ("Reenvio", "Cliente Retira", "Na Vuupt")
# Nome usado pelo codigo: nao pode renomear nem excluir.
SISTEMA = ("Cancelados", "Reenvio", "Agendado", "Na Vuupt", "Em Rota", "Cliente Retira", "Entregue")

# (nome, cria_demanda, titulo da demanda, equipe sugerida) na ordem do seletor antigo.
PADRAO = [
    ("Cancelados", 1, "Cancelamento de Pedido e Retorno ao Estoque", ""),
    ("Devolução Parcial", 1, "Devolução Parcial", ""),
    ("Reenvio", 0, "", ""),
    ("Agendado", 0, "", ""),
    ("Descartar", 1, "Cancelamento de Pedido e Retorno ao Estoque", ""),
    ("Retornar para Estoque", 1, "Retorno ao Estoque", ""),
    ("Verificar com Cliente", 1, "Verificar Pedido com Cliente", "Atendimento"),
    ("Na Vuupt", 0, "", ""),
    ("Em Rota", 0, "", ""),
    ("Cliente Retira", 0, "", ""),
    ("Entregue", 0, "", ""),
]


class ErroClassificacao(ValueError):
    pass


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def garantir(conn) -> None:
    """Cria a tabela e, so na primeira vez, semeia com as opcoes de antes."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pedidos_parados_classificacoes (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            nome           TEXT NOT NULL UNIQUE,
            cria_demanda   INTEGER NOT NULL DEFAULT 0,
            titulo_demanda TEXT NOT NULL DEFAULT '',
            equipe_padrao  TEXT NOT NULL DEFAULT '',
            atualizado_por TEXT,
            atualizado_em  TEXT
        )""")
    if conn.execute("SELECT 1 FROM pedidos_parados_classificacoes LIMIT 1").fetchone() is None:
        conn.executemany(
            "INSERT INTO pedidos_parados_classificacoes (nome, cria_demanda, titulo_demanda, equipe_padrao, "
            "atualizado_por, atualizado_em) VALUES (?, ?, ?, ?, 'sistema', ?)",
            [(n, c, t, e, _agora()) for n, c, t, e in PADRAO])
        conn.commit()


def _linha(r) -> dict:
    nome = r["nome"]
    return {"id": r["id"], "nome": nome, "cria_demanda": bool(r["cria_demanda"]),
            "titulo_demanda": r["titulo_demanda"] or "", "equipe_padrao": r["equipe_padrao"] or "",
            "sistema": nome in SISTEMA, "demanda_travada": nome in COM_ACAO_PROPRIA,
            "atualizado_por": r["atualizado_por"], "atualizado_em": r["atualizado_em"]}


def listar(conn) -> list[dict]:
    return [_linha(r) for r in conn.execute("SELECT * FROM pedidos_parados_classificacoes ORDER BY id")]


def obter(conn, nome: str) -> dict | None:
    r = conn.execute("SELECT * FROM pedidos_parados_classificacoes WHERE nome = ?", (nome,)).fetchone()
    return _linha(r) if r else None


def titulo_da_demanda(c: dict) -> str:
    return c["titulo_demanda"] or c["nome"]


def _validar(nome: str, titulo: str) -> tuple[str, str]:
    nome = " ".join((nome or "").split())
    titulo = " ".join((titulo or "").split())
    if not nome:
        raise ErroClassificacao("Informe o nome da classificação.")
    if len(nome) > NOME_MAX:
        raise ErroClassificacao(f"O nome pode ter no máximo {NOME_MAX} caracteres.")
    if len(titulo) > TITULO_MAX:
        raise ErroClassificacao(f"O título da demanda pode ter no máximo {TITULO_MAX} caracteres.")
    return nome, titulo


def criar(conn, nome, cria_demanda, titulo_demanda, equipe_padrao, usuario) -> dict | None:
    nome, titulo = _validar(nome, titulo_demanda)
    existe = conn.execute("SELECT 1 FROM pedidos_parados_classificacoes WHERE nome = ? COLLATE NOCASE",
                          (nome,)).fetchone()
    if existe:
        raise ErroClassificacao(f"Já existe a classificação “{nome}”.")
    conn.execute(
        "INSERT INTO pedidos_parados_classificacoes (nome, cria_demanda, titulo_demanda, equipe_padrao, "
        "atualizado_por, atualizado_em) VALUES (?, ?, ?, ?, ?, ?)",
        (nome, 1 if cria_demanda else 0, titulo, (equipe_padrao or "").strip(), usuario, _agora()))
    conn.commit()
    return obter(conn, nome)


def editar(conn, id_, nome, cria_demanda, titulo_demanda, equipe_padrao, usuario) -> dict | None:
    atual = conn.execute("SELECT * FROM pedidos_parados_classificacoes WHERE id = ?", (id_,)).fetchone()
    if atual is None:
        raise ErroClassificacao("Classificação não encontrada.")
    nome, titulo = _validar(nome, titulo_demanda)
    antigo = atual["nome"]
    if antigo in SISTEMA and nome != antigo:
        raise ErroClassificacao(f"“{antigo}” é usada pelo sistema e não pode mudar de nome.")
    if nome != antigo and conn.execute(
            "SELECT 1 FROM pedidos_parados_classificacoes WHERE nome = ? COLLATE NOCASE AND id <> ?",
            (nome, id_)).fetchone():
        raise ErroClassificacao(f"Já existe a classificação “{nome}”.")
    cria = 1 if cria_demanda else 0
    if antigo in COM_ACAO_PROPRIA:
        cria = atual["cria_demanda"]   # botao proprio na tela: nao vira Demanda
    conn.execute(
        "UPDATE pedidos_parados_classificacoes SET nome = ?, cria_demanda = ?, titulo_demanda = ?, "
        "equipe_padrao = ?, atualizado_por = ?, atualizado_em = ? WHERE id = ?",
        (nome, cria, titulo, (equipe_padrao or "").strip(), usuario, _agora(), id_))
    if nome != antigo:   # os pedidos ja classificados acompanham o novo nome
        conn.execute("UPDATE pedidos_parados_classificacao SET classificacao = ? WHERE classificacao = ?",
                     (nome, antigo))
    conn.commit()
    return obter(conn, nome)


def excluir(conn, id_) -> str:
    """Tira a opcao do seletor. Pedidos que ja tem esse rotulo o mantem."""
    atual = conn.execute("SELECT nome FROM pedidos_parados_classificacoes WHERE id = ?", (id_,)).fetchone()
    if atual is None:
        raise ErroClassificacao("Classificação não encontrada.")
    if atual["nome"] in SISTEMA:
        raise ErroClassificacao(f"“{atual['nome']}” é usada pelo sistema e não pode ser excluída.")
    conn.execute("DELETE FROM pedidos_parados_classificacoes WHERE id = ?", (id_,))
    conn.commit()
    return atual["nome"]


def em_uso(conn, nome: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM pedidos_parados_classificacao WHERE classificacao = ?",
                        (nome,)).fetchone()[0]

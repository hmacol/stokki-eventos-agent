# -*- coding: utf-8 -*-
"""
Etapa Receber do recebimento por etapas: checklist da chegada do caminhao
(fotos e temperatura). So biblioteca padrao: o portal do cliente tambem carrega
este modulo, entao NAO importar wms nem outro modulo do painel.
"""
import io
import logging
import sqlite3
import uuid as _uuid
from datetime import datetime
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
DB_PATH = _RAIZ / "dados" / "dados.db"
PASTA_FOTOS = DB_PATH.parent / "chegadas"
MAX_FOTO_BYTES = 12 * 1024 * 1024
TIPOS_FOTO = ("CAMINHAO_ABERTO", "PLACA", "NOTA_FISCAL", "TERMOMETRO", "CARGA", "AVARIA")

# Todo produto tem classe de temperatura: sem marca no cadastro vale AMBIENTE (regra de 01/12/2026:
# todo recebimento mede temperatura). Faixas ajustaveis em config wms.temperatura_faixas.
FAIXAS_PADRAO = {"REFRIGERADO": (0.0, 7.0), "CONGELADO": (-18.0, -12.0), "AMBIENTE": (15.0, 30.0)}
CLASSES_MEDIDAS = ("CONGELADO", "REFRIGERADO", "AMBIENTE")   # do mais frio ao menos frio: a primeira presente prevalece


class ErroChegada(ValueError):
    pass


_SCHEMA = """
CREATE TABLE IF NOT EXISTS wms_chegadas (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                  TEXT NOT NULL UNIQUE,
    estado                TEXT NOT NULL DEFAULT 'RASCUNHO',
    motorista             TEXT NOT NULL DEFAULT '',
    placa                 TEXT NOT NULL DEFAULT '',
    transportadora        TEXT NOT NULL DEFAULT '',
    volumes               TEXT NOT NULL DEFAULT '',
    lacre                 TEXT NOT NULL DEFAULT '',
    integra               INTEGER,
    observacao            TEXT NOT NULL DEFAULT '',
    chegada_em            TEXT NOT NULL DEFAULT '',
    operador_id           INTEGER,
    operador_nome         TEXT NOT NULL DEFAULT '',
    concluida_em          TEXT NOT NULL DEFAULT '',
    liberacao_via         TEXT NOT NULL DEFAULT '',
    liberacao_nome        TEXT NOT NULL DEFAULT '',
    liberacao_texto       TEXT NOT NULL DEFAULT '',
    liberacao_em          TEXT NOT NULL DEFAULT '',
    resposta_cliente      TEXT NOT NULL DEFAULT '',
    resposta_cliente_nome TEXT NOT NULL DEFAULT '',
    resposta_cliente_em   TEXT NOT NULL DEFAULT '',
    nao_recebida_motivo   TEXT NOT NULL DEFAULT '',
    nao_recebida_por      TEXT NOT NULL DEFAULT '',
    criado_em             TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS wms_chegada_recebimentos (
    chegada_id     INTEGER NOT NULL REFERENCES wms_chegadas(id),
    recebimento_id INTEGER NOT NULL,
    PRIMARY KEY (chegada_id, recebimento_id)
);
CREATE INDEX IF NOT EXISTS idx_wms_chegada_receb ON wms_chegada_recebimentos(recebimento_id);
CREATE TABLE IF NOT EXISTS wms_chegada_fotos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chegada_id INTEGER NOT NULL REFERENCES wms_chegadas(id),
    tipo       TEXT NOT NULL,
    arquivo    TEXT NOT NULL,
    criado_em  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wms_chegada_fotos ON wms_chegada_fotos(chegada_id);
CREATE TABLE IF NOT EXISTS wms_chegada_temperaturas (
    chegada_id INTEGER NOT NULL REFERENCES wms_chegadas(id),
    classe     TEXT NOT NULL,
    medida_c   REAL NOT NULL,
    faixa_min  REAL NOT NULL,
    faixa_max  REAL NOT NULL,
    fora       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chegada_id, classe)
);
CREATE TABLE IF NOT EXISTS wms_chegada_envios (
    chave      TEXT PRIMARY KEY,
    enviado_em TEXT NOT NULL DEFAULT ''
);
"""


def garantir_tabelas(conn) -> None:
    conn.executescript(_SCHEMA)
    conn.commit()


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def conectar(caminho: Path | None = None) -> sqlite3.Connection:
    caminho = Path(caminho) if caminho else DB_PATH
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(caminho, timeout=30)
    conn.row_factory = sqlite3.Row
    garantir_tabelas(conn)
    return conn


def faixas(config: dict) -> dict:
    """Faixa por classe: o padrao, sobrescrito por config['wms']['temperatura_faixas']."""
    resultado = dict(FAIXAS_PADRAO)
    brutas = ((config or {}).get("wms") or {}).get("temperatura_faixas")
    if not isinstance(brutas, dict):
        return resultado
    for classe in FAIXAS_PADRAO:
        par = brutas.get(classe)
        if isinstance(par, (list, tuple)) and len(par) == 2:
            try:
                minimo, maximo = float(par[0]), float(par[1])
            except (TypeError, ValueError):
                continue
            if minimo <= maximo:
                resultado[classe] = (minimo, maximo)
    return resultado


def _produtos_da_carga(conn, recebimento_ids):
    ids = [int(i) for i in recebimento_ids]
    if not ids:
        return []
    marcas = ",".join("?" * len(ids))
    return conn.execute(
        "SELECT DISTINCT p.id, p.temperatura, p.temp_min, p.temp_max "
        "FROM wms_recebimento_itens i JOIN wms_produtos p ON p.id = i.produto_id "
        f"WHERE i.recebimento_id IN ({marcas})", ids).fetchall()


def classes_da_carga(conn, recebimento_ids) -> list:
    """Uma classe so: a mais fria presente na carga (congelado > refrigerado > ambiente). Carga mista
    e medida como a classe mais fria (decisao do Hugo, 01/12/2026)."""
    presentes = {p["temperatura"] or "AMBIENTE" for p in _produtos_da_carga(conn, recebimento_ids)}
    return [c for c in CLASSES_MEDIDAS if c in presentes][:1]


def _faixas_efetivas(conn, recebimento_ids, classe, config) -> list:
    """Faixa de cada produto da classe na carga: a propria (substitui a da classe) ou a da classe."""
    da_classe = faixas(config)[classe]
    efetivas = []
    for p in _produtos_da_carga(conn, recebimento_ids):
        if (p["temperatura"] or "AMBIENTE") != classe:
            continue
        if p["temp_min"] is not None and p["temp_max"] is not None:
            efetivas.append((float(p["temp_min"]), float(p["temp_max"])))
        else:
            efetivas.append(da_classe)
    return efetivas


def faixa_da_carga(conn, recebimento_ids, classe, config) -> tuple:
    """Faixa esperada da carga (so para mostrar): intersecao das faixas efetivas dos produtos da classe.
    Sem produto da classe ou com intersecao vazia, devolve a faixa da classe."""
    da_classe = faixas(config)[classe]
    efetivas = _faixas_efetivas(conn, recebimento_ids, classe, config)
    if not efetivas:
        return da_classe
    minimo = max(f[0] for f in efetivas)
    maximo = min(f[1] for f in efetivas)
    return (minimo, maximo) if minimo <= maximo else da_classe


def medida_dentro(conn, recebimento_ids, classe, medida, config) -> bool:
    """True so se a medida esta dentro (limites inclusos) da faixa efetiva de TODOS os produtos da classe."""
    efetivas = _faixas_efetivas(conn, recebimento_ids, classe, config) or [faixas(config)[classe]]
    return all(minimo <= medida <= maximo for minimo, maximo in efetivas)


def grupo_do_stkkc(conn, stkkc_id) -> str | None:
    """cnpj_login do grupo do portal (portal_grupos) em que o embarcador do stkkc_id e login ou membro.
    Sem grupo (ou sem as tabelas) devolve None."""
    try:
        cnpj = conn.execute("SELECT cnpj_embarcador FROM interno WHERE stkkc_id = ?",
                            (str(stkkc_id or "").strip(),)).fetchone()
        if not cnpj:
            return None
        linha = conn.execute("SELECT cnpj_login FROM portal_grupos WHERE cnpj_login = ?1 OR cnpj_membro = ?1 "
                             "ORDER BY cnpj_login LIMIT 1", (cnpj[0],)).fetchone()
    except sqlite3.OperationalError:
        return None
    return linha[0] if linha else None


def detalhe(conn, chegada_id: int) -> dict:
    linha = conn.execute("SELECT * FROM wms_chegadas WHERE id = ?", (chegada_id,)).fetchone()
    if not linha:
        raise ErroChegada("Chegada não encontrada.")
    d = dict(linha)
    d["recebimentos"] = [dict(r) for r in conn.execute(
        "SELECT r.id, r.codigo, r.embarcador FROM wms_chegada_recebimentos c "
        "JOIN wms_recebimentos r ON r.id = c.recebimento_id WHERE c.chegada_id = ? ORDER BY r.id",
        (chegada_id,))]
    try:
        volumes = conn.execute(
            "SELECT SUM(COALESCE(i.qtd_un, i.qtd_embalagem)) FROM wms_chegada_recebimentos c "
            "JOIN wms_recebimento_itens i ON i.recebimento_id = c.recebimento_id "
            "WHERE c.chegada_id = ? AND UPPER(i.sku) LIKE 'XD%'", (chegada_id,)).fetchone()[0] or 0
    except sqlite3.OperationalError:   # banco sem a tabela de itens (so o portal o abre)
        volumes = 0
    d["volumes_esperados"] = int(volumes) if float(volumes).is_integer() else volumes
    d["fotos"] = [dict(r) for r in conn.execute(
        "SELECT id, tipo, arquivo, criado_em FROM wms_chegada_fotos WHERE chegada_id = ? ORDER BY id",
        (chegada_id,))]
    d["temperaturas"] = [dict(r) for r in conn.execute(
        "SELECT classe, medida_c, faixa_min, faixa_max, fora FROM wms_chegada_temperaturas "
        "WHERE chegada_id = ? ORDER BY classe", (chegada_id,))]
    return d


def _mesmo_grupo(conn, stkkc_ids) -> bool:
    """True se todos os donos (stkkc_id) pertencem ao mesmo grupo do portal."""
    if "" in stkkc_ids:
        return False
    grupos = {grupo_do_stkkc(conn, i) for i in stkkc_ids}
    return len(grupos) == 1 and None not in grupos


def abrir(conn, *, uuid: str, recebimento_ids: list, operador: dict) -> dict:
    """Abre a chegada (RASCUNHO) de um ou mais recebimentos. Idempotente por uuid."""
    existente = conn.execute("SELECT id FROM wms_chegadas WHERE uuid = ?", (uuid,)).fetchone()
    if existente:
        return detalhe(conn, existente["id"])
    ids = sorted({int(i) for i in (recebimento_ids or [])})
    if not ids:
        raise ErroChegada("Escolha ao menos um recebimento.")
    conn.execute("BEGIN IMMEDIATE")
    try:
        existente = conn.execute("SELECT id FROM wms_chegadas WHERE uuid = ?", (uuid,)).fetchone()
        if existente:  # outra chamada com o mesmo uuid venceu a corrida
            conn.rollback()
            return detalhe(conn, existente["id"])
        donos = []
        for rid in ids:
            rec = conn.execute("SELECT estado, stkkc_id, embarcador FROM wms_recebimentos WHERE id = ?",
                               (rid,)).fetchone()
            if not rec:
                raise ErroChegada("Recebimento não encontrado.")
            if rec["estado"] != "ESPERADO":
                raise ErroChegada("Esse recebimento já foi encerrado.")
            if conn.execute(
                    "SELECT 1 FROM wms_chegada_recebimentos cr JOIN wms_chegadas c ON c.id = cr.chegada_id "
                    "WHERE cr.recebimento_id = ? AND c.estado != 'NAO_RECEBIDA'", (rid,)).fetchone():
                raise ErroChegada("Esse recebimento já tem chegada registrada.")
            donos.append(rec)
        # relatorio, e-mail e pagina de liberacao mostram a chegada inteira: so de um embarcador
        por_id = {str(d["stkkc_id"] or "").strip() for d in donos}
        por_nome = {str(d["embarcador"] or "").strip().upper() for d in donos}
        if len(por_nome if "" in por_id else por_id) > 1 and not _mesmo_grupo(conn, por_id):
            raise ErroChegada("Recebimentos de embarcadores diferentes: faça um Receber para cada embarcador.")
        agora = _agora()
        cur = conn.execute(
            "INSERT INTO wms_chegadas (uuid, estado, chegada_em, operador_id, operador_nome, criado_em) "
            "VALUES (?, 'RASCUNHO', ?, ?, ?, ?)",
            (uuid, agora, (operador or {}).get("id"), (operador or {}).get("nome") or "", agora))
        chegada_id = cur.lastrowid
        conn.executemany("INSERT INTO wms_chegada_recebimentos (chegada_id, recebimento_id) VALUES (?, ?)",
                         [(chegada_id, rid) for rid in ids])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return detalhe(conn, chegada_id)


def salvar_foto(conn, chegada_id: int, tipo: str, conteudo: bytes, pasta: Path | None = None) -> dict:
    """Valida, regrava como JPEG (lado maior 2200 px) e registra. Erro nao deixa arquivo nem linha."""
    from PIL import Image, ImageOps
    if tipo not in TIPOS_FOTO:
        raise ErroChegada("Tipo de foto inválido.")
    if len(conteudo or b"") > MAX_FOTO_BYTES:
        raise ErroChegada("Foto grande demais (máximo 12 MB).")
    atual = conn.execute("SELECT estado FROM wms_chegadas WHERE id = ?", (chegada_id,)).fetchone()
    if not atual:
        raise ErroChegada("Chegada não encontrada.")
    if atual["estado"] != "RASCUNHO":
        raise ErroChegada("Esse checklist já foi concluído: não dá para mudar as fotos.")
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(conteudo or b"")))
        img.thumbnail((2200, 2200))
        img = img.convert("RGB")
    except Exception:
        raise ErroChegada("Não consegui ler a foto. Tire de novo pela câmera do aparelho.")
    pasta = Path(pasta) if pasta else PASTA_FOTOS
    pasta.mkdir(parents=True, exist_ok=True)
    nome = f"CHG-{chegada_id}-{_uuid.uuid4().hex[:8]}.jpg"
    destino = pasta / nome
    try:
        img.save(destino, format="JPEG", quality=85)
    except Exception:
        destino.unlink(missing_ok=True)
        raise ErroChegada("Não consegui gravar a foto.")
    try:
        cur = conn.execute(
            "INSERT INTO wms_chegada_fotos (chegada_id, tipo, arquivo, criado_em) VALUES (?, ?, ?, ?)",
            (chegada_id, tipo, nome, _agora()))
        conn.commit()
    except Exception:
        conn.rollback()
        destino.unlink(missing_ok=True)
        raise
    return {"id": cur.lastrowid, "tipo": tipo, "arquivo": nome}


def _foto(conn, chegada_id, foto_id):
    foto = conn.execute("SELECT * FROM wms_chegada_fotos WHERE id = ? AND chegada_id = ?",
                        (foto_id, chegada_id)).fetchone()
    if not foto:
        raise ErroChegada("Foto não encontrada.")
    return foto


def remover_foto(conn, chegada_id: int, foto_id: int, pasta: Path | None = None) -> None:
    """So com a chegada em RASCUNHO. Apaga a linha e o arquivo."""
    foto = _foto(conn, chegada_id, foto_id)
    estado = conn.execute("SELECT estado FROM wms_chegadas WHERE id = ?", (chegada_id,)).fetchone()["estado"]
    if estado != "RASCUNHO":
        raise ErroChegada("A chegada já foi concluída: não dá mais para remover fotos.")
    conn.execute("DELETE FROM wms_chegada_fotos WHERE id = ?", (foto_id,))
    conn.commit()
    (Path(pasta) if pasta else PASTA_FOTOS).joinpath(foto["arquivo"]).unlink(missing_ok=True)


def descartar(conn, chegada_id: int, operador: dict, pasta: Path | None = None) -> None:
    """Descarta um checklist em RASCUNHO (aberto por engano ou para o recebimento errado):
    apaga fotos (linhas e arquivos), temperaturas, o vinculo com os recebimentos e a chegada.
    Os recebimentos voltam para a lista do Receber. Concluido nao se descarta."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        atual = conn.execute("SELECT estado FROM wms_chegadas WHERE id = ?", (chegada_id,)).fetchone()
        if not atual:
            raise ErroChegada("Chegada não encontrada.")
        if atual["estado"] != "RASCUNHO":
            raise ErroChegada("Esse checklist já foi concluído: não dá para descartar.")
        arquivos = [r["arquivo"] for r in conn.execute(
            "SELECT arquivo FROM wms_chegada_fotos WHERE chegada_id = ?", (chegada_id,))]
        for tabela in ("wms_chegada_fotos", "wms_chegada_temperaturas", "wms_chegada_recebimentos"):
            conn.execute(f"DELETE FROM {tabela} WHERE chegada_id = ?", (chegada_id,))
        conn.execute("DELETE FROM wms_chegadas WHERE id = ?", (chegada_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    pasta = Path(pasta) if pasta else PASTA_FOTOS
    for nome in arquivos:   # so depois do commit: falha no banco nunca apaga foto de chegada viva
        pasta.joinpath(nome).unlink(missing_ok=True)
    logging.getLogger(__name__).info("chegada %s descartada por %s", chegada_id, (operador or {}).get("nome") or "?")


def caminho_foto(conn, chegada_id: int, foto_id: int, pasta: Path | None = None) -> Path:
    foto = _foto(conn, chegada_id, foto_id)
    return (Path(pasta) if pasta else PASTA_FOTOS) / foto["arquivo"]


_ROTULO_CLASSE = {"REFRIGERADO": "refrigerado", "CONGELADO": "congelado", "AMBIENTE": "ambiente"}


def estado_do_recebimento(conn, recebimento_id: int) -> str:
    """'SEM_CHEGADA' ou o estado da chegada viva (a que nao e NAO_RECEBIDA) do recebimento."""
    linha = conn.execute(
        "SELECT c.estado FROM wms_chegada_recebimentos cr JOIN wms_chegadas c ON c.id = cr.chegada_id "
        "WHERE cr.recebimento_id = ? AND c.estado != 'NAO_RECEBIDA' ORDER BY c.id DESC LIMIT 1",
        (int(recebimento_id),)).fetchone()
    return linha["estado"] if linha else "SEM_CHEGADA"


def pode_conferir(conn, recebimento_id: int) -> bool:
    return estado_do_recebimento(conn, recebimento_id) == "LIBERADA"


def _limitar(texto: str, maximo: int) -> str:
    if len(texto) > maximo:
        raise ErroChegada(f"Texto longo demais (máximo {maximo} caracteres).")
    return texto


def _numero(texto):
    """Aceita virgula e sinal; None se nao for numero finito."""
    try:
        valor = float(str(texto).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return valor if valor == valor and abs(valor) != float("inf") else None


def _resultado(conn, chegada_id: int) -> dict:
    c = detalhe(conn, chegada_id)
    return {"chegada": c,
            "fora_da_faixa": any(t["fora"] for t in c["temperaturas"]),
            "avaria": c["integra"] == 0}


def concluir(conn, chegada_id: int, dados: dict, config: dict, operador: dict) -> dict:
    """Valida o checklist e conclui a chegada: LIBERADA, ou AGUARDANDO_ESCRITORIO se alguma
    temperatura ficou fora da faixa. So age em RASCUNHO; nos demais estados devolve o estado atual."""
    atual = detalhe(conn, chegada_id)
    if atual["estado"] != "RASCUNHO":
        return _resultado(conn, chegada_id)
    dados = dados or {}
    motorista = str(dados.get("motorista") or "").strip()
    if len(motorista) < 3:
        raise ErroChegada("Informe o nome do motorista.")
    placa = "".join(str(dados.get("placa") or "").replace("-", "").split()).upper()
    if len(placa) != 7 or not placa.isascii() or not placa.isalnum():
        raise ErroChegada("Placa inválida.")
    tipos_foto = {f["tipo"] for f in atual["fotos"]}
    if "CAMINHAO_ABERTO" not in tipos_foto:
        raise ErroChegada("Falta a foto do caminhão aberto.")
    if "CARGA" not in tipos_foto:
        raise ErroChegada("Falta pelo menos uma foto da carga.")
    integra = dados.get("integra")
    if integra is not True and integra is not False:
        raise ErroChegada("Diga se a carga chegou inteira.")
    observacao = _limitar(str(dados.get("observacao") or "").strip(), 500)
    if not integra and ("AVARIA" not in tipos_foto or len(observacao) < 5):
        raise ErroChegada("Avaria precisa de foto e de observação.")
    recebimento_ids = [r["id"] for r in atual["recebimentos"]]
    classes = classes_da_carga(conn, recebimento_ids)
    informadas = dados.get("temperaturas") or {}
    medidas = {}
    for classe in classes:
        medidas[classe] = _numero(informadas.get(classe))
        if medidas[classe] is None:
            raise ErroChegada(f"Informe a temperatura do {_ROTULO_CLASSE[classe]}.")
    if classes and "TERMOMETRO" not in tipos_foto:
        raise ErroChegada("Falta a foto do termômetro.")

    linhas = []
    for classe, medida in medidas.items():
        minimo, maximo = faixa_da_carga(conn, recebimento_ids, classe, config)
        fora = not medida_dentro(conn, recebimento_ids, classe, medida, config)
        linhas.append((chegada_id, classe, medida, minimo, maximo, 1 if fora else 0))
    estado = "AGUARDANDO_ESCRITORIO" if any(l[5] for l in linhas) else "LIBERADA"
    volumes = str(dados.get("volumes") or "").strip()[:60]

    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("SELECT estado FROM wms_chegadas WHERE id = ?", (chegada_id,)).fetchone()["estado"] != "RASCUNHO":
            conn.rollback()  # outra chamada concluiu antes
            return _resultado(conn, chegada_id)
        conn.execute("DELETE FROM wms_chegada_temperaturas WHERE chegada_id = ?", (chegada_id,))
        conn.executemany(
            "INSERT INTO wms_chegada_temperaturas (chegada_id, classe, medida_c, faixa_min, faixa_max, fora) "
            "VALUES (?, ?, ?, ?, ?, ?)", linhas)
        conn.execute(
            "UPDATE wms_chegadas SET estado = ?, motorista = ?, placa = ?, transportadora = ?, volumes = ?, "
            "lacre = ?, integra = ?, observacao = ?, concluida_em = ?, operador_id = ?, operador_nome = ? "
            "WHERE id = ?",
            (estado, motorista, placa, str(dados.get("transportadora") or "").strip(),
             volumes, str(dados.get("lacre") or "").strip(),
             1 if integra else 0, observacao, _agora(), (operador or {}).get("id"),
             (operador or {}).get("nome") or "", chegada_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return _resultado(conn, chegada_id)


MSG_NAO_AGUARDA = "Essa carga não está mais aguardando decisão."


def _decidir(conn, chegada_id: int, campos: dict, exige_sem_resposta: bool = False) -> dict:
    """Aplica uma decisao a uma chegada AGUARDANDO_ESCRITORIO. O UPDATE condicional (com rowcount)
    garante que de duas decisoes simultaneas so uma passa."""
    where = "id = ? AND estado = 'AGUARDANDO_ESCRITORIO'" + (" AND resposta_cliente = ''" if exige_sem_resposta else "")
    cur = conn.execute(
        f"UPDATE wms_chegadas SET {', '.join(c + ' = ?' for c in campos)} WHERE {where}",
        (*campos.values(), chegada_id))
    if cur.rowcount != 1:
        conn.rollback()
        atual = detalhe(conn, chegada_id)
        if atual["estado"] != "AGUARDANDO_ESCRITORIO":
            raise ErroChegada(MSG_NAO_AGUARDA)
        raise ErroChegada("Esse pedido de liberação já foi respondido.")
    conn.commit()
    return detalhe(conn, chegada_id)


def responder_cliente(conn, chegada_id: int, nome: str, autorizado: bool) -> dict:
    """Resposta do cliente ao link de liberacao. Autorizado libera; nao autorizado continua aguardando."""
    atual = detalhe(conn, chegada_id)
    if atual["estado"] != "AGUARDANDO_ESCRITORIO":
        raise ErroChegada(MSG_NAO_AGUARDA)
    if atual["resposta_cliente"]:
        raise ErroChegada("Esse pedido de liberação já foi respondido.")
    nome = str(nome or "").strip()
    if len(nome) < 3:
        raise ErroChegada("Informe o seu nome.")
    agora = _agora()
    campos = {"resposta_cliente": "AUTORIZADO" if autorizado else "NAO_AUTORIZADO",
              "resposta_cliente_nome": nome, "resposta_cliente_em": agora}
    if autorizado:
        campos.update(estado="LIBERADA", liberacao_via="CLIENTE", liberacao_nome=nome, liberacao_em=agora)
    return _decidir(conn, chegada_id, campos, exige_sem_resposta=True)


def liberar_por_fora(conn, chegada_id: int, texto: str, usuario: str) -> dict:
    """Escritorio registra uma liberacao recebida por fora do sistema (telefone, e-mail...)."""
    if detalhe(conn, chegada_id)["estado"] != "AGUARDANDO_ESCRITORIO":
        raise ErroChegada(MSG_NAO_AGUARDA)
    texto = str(texto or "").strip()
    if len(texto) < 10:
        raise ErroChegada("Descreva quem autorizou e por onde.")
    _limitar(texto, 500)
    return _decidir(conn, chegada_id, {"estado": "LIBERADA", "liberacao_via": "ESCRITORIO",
                                       "liberacao_nome": usuario, "liberacao_texto": texto,
                                       "liberacao_em": _agora()})


def nao_receber(conn, chegada_id: int, motivo: str, usuario: str) -> dict:
    """Escritorio decide nao receber a carga: o recebimento volta para a lista sem chegada."""
    if detalhe(conn, chegada_id)["estado"] != "AGUARDANDO_ESCRITORIO":
        raise ErroChegada(MSG_NAO_AGUARDA)
    motivo = str(motivo or "").strip()
    if len(motivo) < 5:
        raise ErroChegada("Informe o motivo.")
    _limitar(motivo, 300)
    return _decidir(conn, chegada_id, {"estado": "NAO_RECEBIDA", "nao_recebida_motivo": motivo,
                                       "nao_recebida_por": usuario})


def ja_enviado(conn, chave: str) -> bool:
    """Idempotencia dos e-mails da chegada (wms_chegada_avisos e portal do cliente)."""
    return conn.execute("SELECT 1 FROM wms_chegada_envios WHERE chave = ?", (chave,)).fetchone() is not None


def registrar_envio(conn, chave: str) -> None:
    conn.execute("INSERT OR REPLACE INTO wms_chegada_envios (chave, enviado_em) VALUES (?, ?)", (chave, _agora()))
    conn.commit()

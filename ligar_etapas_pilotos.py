# -*- coding: utf-8 -*-
"""Liga `etapas: true` em todos os pilotos de wms.pilotos no config de producao.

Uso (como root na VPS, de /opt/stokki-eventos; quem roda e o Hugo, o config e segredo):
    venv/bin/python ligar_etapas_pilotos.py            (so confere)
    venv/bin/python ligar_etapas_pilotos.py --gravar   (grava)

O painel le o config a cada chamada: nao precisa reiniciar. Usado em 01/12/2026 pra ligar
os pilotos 48, 22 e 24 em producao.

Mexe so nas linhas dos pilotos (comentarios e o resto do arquivo ficam como estao). Antes de
gravar confere que o arquivo novo, lido como YAML, e identico ao antigo a nao ser por
etapas=true nos pilotos; se nao for, nao grava nada. Copia de seguranca em /root (modo 600).
Nao imprime nenhum valor do config: so os ids dos pilotos.
"""
import copy
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime

import yaml

CONFIG = "/opt/stokki-eventos/config.yaml"
BACKUP = "/root/config.yaml.bak-etapas-recebimento-" + datetime.now().strftime("%d-%m-%H%M")


class Recusa(Exception):
    pass


def _recuo(linha: str) -> int:
    return len(linha) - len(linha.lstrip(" "))


def _vazia_ou_comentario(linha: str) -> bool:
    limpa = linha.strip()
    return not limpa or limpa.startswith("#")


def _item_em_linha(linha: str) -> str | None:
    """- {id: 48, nome: "X", caixas: false}  ->  mesma linha com etapas: true."""
    m = re.match(r"^(\s*-\s*\{)(.*)(\}\s*(?:#.*)?)$", linha.rstrip("\r"))
    if not m:
        return None
    corpo = m.group(2)
    if re.search(r"\betapas\s*:", corpo):
        corpo = re.sub(r"(\betapas\s*:\s*)[^,}]+", r"\1true", corpo)
    else:
        corpo = corpo.rstrip() + ", etapas: true"
    return m.group(1) + corpo + m.group(3) + ("\r" if linha.endswith("\r") else "")


def editar(texto: str) -> str:
    linhas = texto.split("\n")
    i_wms = next((i for i, l in enumerate(linhas) if re.match(r"^wms:\s*(#.*)?$", l)), None)
    if i_wms is None:
        raise Recusa("não achei a seção wms: no começo de uma linha")
    fim_wms = next((i for i in range(i_wms + 1, len(linhas)) if re.match(r"^[^\s#]", linhas[i])), len(linhas))
    i_pil = next((i for i in range(i_wms + 1, fim_wms) if re.match(r"^\s+pilotos:\s*(#.*)?$", linhas[i])), None)
    if i_pil is None:
        raise Recusa("não achei wms.pilotos escrito como lista (pilotos: sozinho na linha)")
    recuo_pil = _recuo(linhas[i_pil])

    # regiao da lista: ate a primeira linha que volta pro recuo de `pilotos:` sem ser item
    fim = i_pil + 1
    while fim < fim_wms:
        l = linhas[fim]
        if not _vazia_ou_comentario(l):
            eh_item = l.lstrip(" ").startswith("-")
            if _recuo(l) < recuo_pil or (_recuo(l) == recuo_pil and not eh_item):
                break
        fim += 1
    inicios = [i for i in range(i_pil + 1, fim)
               if not _vazia_ou_comentario(linhas[i]) and linhas[i].lstrip(" ").startswith("-")]
    if not inicios:
        raise Recusa("wms.pilotos não tem itens")
    recuo_item = _recuo(linhas[inicios[0]])
    inicios = [i for i in inicios if _recuo(linhas[i]) == recuo_item]

    for pos in reversed(range(len(inicios))):  # de tras pra frente: inserir linha nao desloca os anteriores
        ini = inicios[pos]
        fim_item = inicios[pos + 1] if pos + 1 < len(inicios) else fim
        em_linha = _item_em_linha(linhas[ini])
        if em_linha is not None:
            linhas[ini] = em_linha
            continue
        m = re.match(r"^(\s*-\s+)\S", linhas[ini])
        if not m:
            raise Recusa(f"não entendi o formato do item {pos + 1} de wms.pilotos")
        recuo_chave = len(m.group(1))
        feito = False
        for j in range(ini, fim_item):
            resto = linhas[j][recuo_chave:] if len(linhas[j]) > recuo_chave else ""
            if re.match(r"^etapas\s*:", resto) and (j == ini or _recuo(linhas[j]) == recuo_chave):
                cr = "\r" if linhas[j].endswith("\r") else ""
                linhas[j] = linhas[j][:recuo_chave] + "etapas: true" + cr
                feito = True
                break
        if not feito:
            cr = "\r" if linhas[ini].endswith("\r") else ""
            linhas.insert(ini + 1, " " * recuo_chave + "etapas: true" + cr)
    return "\n".join(linhas)


def _com_etapas(config: dict) -> list:
    return sorted(str(p.get("id")) for p in ((config.get("wms") or {}).get("pilotos") or [])
                  if isinstance(p, dict) and str(p.get("etapas", False)).strip().lower() in ("true", "1", "sim"))


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--gravar"]
    gravar = "--gravar" in sys.argv[1:]
    caminho = args[0] if args else CONFIG          # caminho alternativo so pra teste
    backup = args[1] if len(args) > 1 else BACKUP

    with open(caminho, encoding="utf-8", newline="") as f:
        texto = f.read()
    antes = yaml.safe_load(texto) or {}
    pilotos = (antes.get("wms") or {}).get("pilotos")
    if not isinstance(pilotos, list) or not pilotos or not all(isinstance(p, dict) for p in pilotos):
        print("RECUSADO: wms.pilotos não é uma lista de pilotos neste config. Nada foi alterado.")
        return 1
    print("pilotos:", [p.get("id") for p in pilotos])
    print("com etapas hoje:", _com_etapas(antes))

    esperado = copy.deepcopy(antes)
    for p in esperado["wms"]["pilotos"]:
        p["etapas"] = True
    if antes == esperado:
        print("Todos os pilotos já estão com etapas: true. Nada a fazer.")
        return 0

    try:
        novo = editar(texto)
        depois = yaml.safe_load(novo) or {}
    except (Recusa, yaml.YAMLError) as e:
        print(f"RECUSADO: {e}. Nada foi alterado.")
        return 1
    if depois != esperado:
        print("RECUSADO: o arquivo editado não ficou igual ao antigo com etapas ligadas "
              "(mudaria outra coisa). Nada foi alterado.")
        return 1
    print("com etapas depois:", _com_etapas(depois))

    if not gravar:
        print("Conferido: só as linhas dos pilotos mudam. Rode de novo com --gravar pra gravar.")
        return 0

    info = os.stat(caminho)
    shutil.copy2(caminho, backup)
    os.chmod(backup, 0o600)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(caminho), prefix=".config-etapas-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(novo)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, info.st_mode & 0o777)
        if hasattr(os, "chown"):
            os.chown(tmp, info.st_uid, info.st_gid)
        os.replace(tmp, caminho)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    print("GRAVADO. Cópia de segurança do config anterior:", backup)
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""
Situacao dos embarcadores na Stokki (bloqueado / inativo), lida AO VIVO da tela
/administrator/client a cada envio de pedido no portal (sem timer, sem tabela).

O time bloqueia o cliente pela opcao "Bloquear" do menu Opcoes
(client/ban/index/<id>): cliente bloqueado mostra "Desbloquear" no mesmo link.
Isso e separado de "Situacao" (data-state active/inactive). outbound/select
nao reflete nenhum dos dois.

Se a Stokki nao responder, bloqueados_ao_vivo devolve None e o envio segue
(aviso no log): queda da Stokki nao pode parar todos os clientes.
"""
import logging
import re
import os
import sys
from pathlib import Path

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

logger = logging.getLogger(__name__)

MINIMO_CLIENTES = 20   # leitura com menos linhas que isso = pagina estranha, nao confia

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


def bloqueados_ao_vivo(config: dict | None, sessao=None) -> set[str] | None:
    """CNPJs (so digitos) bloqueados AGORA na Stokki, lidos da tela /client.
    None = nao deu pra consultar (sem credencial, homologacao, Stokki fora ou
    pagina estranha); quem chama deixa o envio seguir e o motivo vai pro log."""
    if os.environ.get("FRESH_AMBIENTE", "").strip().lower() == "homolog":
        return None
    if not ((config or {}).get("stokki") or {}).get("usuario") and sessao is None:
        return None
    try:
        if sessao is None:
            from stokki.auth import StokkiSession
            sessao = StokkiSession(config)
        from stokki.pedidos import BASE_URL
        resp = sessao.get(f"{BASE_URL}/pt-br/administrator/client", headers={"Accept": "text/html"})   # StokkiSession ja poe timeout=30
        resp.raise_for_status()
        clientes = interpretar(resp.text)
    except Exception as e:  # noqa: BLE001 -- Stokki fora nao para o portal
        logger.warning(f"[stokki] nao consegui conferir o bloqueio do embarcador ({type(e).__name__}: {e}) -- envio segue sem a checagem.")
        return None
    if len(clientes) < MINIMO_CLIENTES:
        logger.error(f"[stokki] tela /client veio com so {len(clientes)} clientes (minimo {MINIMO_CLIENTES}): pagina mudou? Envio segue sem a checagem.")
        return None
    return {c["cnpj"] for c in clientes if c["bloqueado"]}

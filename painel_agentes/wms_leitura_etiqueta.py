"""
Leitura de lote e validade pela camera na Conferir Recebimento do /wms (28/11/2026).

O operador fotografa a etiqueta ou a embalagem; um modelo de visao devolve o lote e a
validade, que a tela apenas PREENCHE nos campos para o operador conferir e corrigir antes
de registrar. Nada e gravado aqui: o modulo so le a foto. Falha de rede, foto ruim ou
recusa do modelo viram {"ok": False, "motivo": ...} com o texto que a tela mostra, nunca
excecao, e a digitacao manual continua sempre disponivel.

Liga na tela Liberacoes do painel ou no config.yaml (desligado por padrao; sem anthropic.api_key
conta como desligado):

    wms:
      leitura_etiqueta:
        ativo: true
        modelo: claude-haiku-5-5     # opcional

Modulo independente do nucleo (o painel nao importa `nucleo`): a chamada ao modelo e a
reducao da foto ficam aqui, no mesmo molde de nucleo/validacao_fotos.py.
"""
import base64
import io
import json
import logging
import re
import sys
from datetime import date, timedelta
from pathlib import Path

_RAIZ = Path(__file__).parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

import chaves_sistema  # noqa: E402

logger = logging.getLogger(__name__)

MODELO_PADRAO = "claude-haiku-5-5"
LADO_MAX = 1600                 # px; acima disso reduz antes de mandar (custo e limite de 5 MB da API)
MAX_FOTO_BYTES = 12 * 1024 * 1024   # igual ao teto das fotos da chegada
JANELA_PASSADO = timedelta(days=3 * 365)    # validade mais antiga que isso e fabricacao lida errado
JANELA_FUTURO = timedelta(days=10 * 365)
_LOTE_OK = re.compile(r"^[A-Z0-9][A-Z0-9 ./_-]{0,39}$")

_SCHEMA = {
    "type": "object",
    "properties": {
        "legivel": {"type": "boolean"},
        "lote": {"type": ["string", "null"]},
        "validade": {"type": ["string", "null"]},
        "motivo": {"type": "string"},
    },
    "required": ["legivel", "lote", "validade", "motivo"],
    "additionalProperties": False,
}

_PROMPT = """Esta e a foto de uma etiqueta ou embalagem de produto recebida num galpao logistico no Brasil. Leia o LOTE e a VALIDADE.

Regras:
- Lote: o texto depois de LOTE, LOT, L: ou BATCH. Devolva exatamente como impresso, sem inventar.
- Validade: a data depois de VAL, VALIDADE, VENC, VENCIMENTO, EXP, BBE ou "consumir ate". NUNCA devolva a data de fabricacao (FAB, FABRICACAO, MFG, PROD).
- Formato brasileiro: dia/mes/ano. Ano com dois digitos e 20xx. Aceite meses por extenso ou abreviados (JAN, FEV, MAR, ABR, MAI, JUN, JUL, AGO, SET, OUT, NOV, DEZ).
- Devolva a validade em ISO (AAAA-MM-DD). So mes e ano: use o ultimo dia do mes.
- Se um dos dois nao aparece, devolva null nele. Nao chute.
- Se ha mais de um lote diferente na foto, ou a foto esta tremida, cortada ou ilegivel demais para ter certeza, devolva legivel=false e explique em "motivo" (uma frase curta em portugues, que sera mostrada ao operador)."""


def config_leitura(config: dict | None) -> dict:
    cfg = (((config or {}).get("wms") or {}).get("leitura_etiqueta") or {})
    chave = ((config or {}).get("anthropic") or {}).get("api_key")
    return {
        "ativo": chaves_sistema.ligado(config, "wms.leitura_etiqueta.ativo") and bool(chave),
        "modelo": str(cfg.get("modelo") or MODELO_PADRAO),
        "api_key": chave,
    }


def _preparar(conteudo: bytes) -> tuple[bytes, str]:
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(conteudo))
    im.load()
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    w, h = im.size
    escala = LADO_MAX / max(w, h)
    if escala < 1:
        im = im.resize((max(1, round(w * escala)), max(1, round(h * escala))))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85, optimize=True)
    return buf.getvalue(), "image/jpeg"


def _chamar_modelo(cfg: dict, imagem: bytes, media_type: str) -> tuple[dict | None, dict]:
    """Uma chamada de visao com saida estruturada. (None, tokens) se o modelo recusou."""
    import anthropic
    client = anthropic.Anthropic(api_key=cfg["api_key"], timeout=40.0, max_retries=1)
    resp = client.messages.create(
        model=cfg["modelo"],
        max_tokens=2048,   # o raciocinio do haiku-5-5 conta aqui
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                         "data": base64.standard_b64encode(imagem).decode("ascii")}},
            {"type": "text", "text": _PROMPT},
        ]}],
        output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
    )
    tokens = {"entrada": getattr(resp.usage, "input_tokens", None), "saida": getattr(resp.usage, "output_tokens", None)}
    if resp.stop_reason == "refusal":
        return None, tokens
    texto = next((b.text for b in resp.content if b.type == "text"), "")
    return json.loads(texto), tokens


def _lote_limpo(valor) -> str | None:
    if not isinstance(valor, str):
        return None
    txt = re.sub(r"\s+", " ", valor).strip().upper()
    return txt if _LOTE_OK.match(txt) else None


def _validade_limpa(valor, hoje: date) -> str | None:
    if not isinstance(valor, str):
        return None
    try:
        d = date.fromisoformat(valor.strip())
    except ValueError:
        return None
    if d < hoje - JANELA_PASSADO or d > hoje + JANELA_FUTURO:
        return None
    return d.isoformat()


def _erro(motivo: str) -> dict:
    return {"ok": False, "motivo": motivo}


def ler_etiqueta(cfg: dict, conteudo: bytes, *, hoje: date | None = None, chamar=None) -> dict:
    """{"ok": True, "lote": str|None, "validade": "AAAA-MM-DD"|None} ou {"ok": False, "motivo": str}.
    `chamar(cfg, imagem, media_type) -> (resposta|None, tokens)` existe so para teste."""
    if not cfg.get("ativo"):
        return _erro("Leitura pela camera desligada. Digite o lote e a validade.")
    if not conteudo:
        return _erro("Foto vazia. Tire a foto de novo.")
    if len(conteudo) > MAX_FOTO_BYTES:
        return _erro("Foto grande demais. Tire de novo ou digite o lote e a validade.")
    try:
        imagem, media_type = _preparar(conteudo)
    except Exception:
        return _erro("Nao consegui abrir a foto. Tire de novo ou digite o lote e a validade.")
    try:
        leitura, tokens = (chamar or _chamar_modelo)(cfg, imagem, media_type)
    except Exception:
        logger.exception("leitura de etiqueta: modelo falhou")
        return _erro("Nao consegui ler agora. Digite o lote e a validade.")
    if not isinstance(leitura, dict) or "legivel" not in leitura:
        return _erro("Nao consegui ler a foto. Digite o lote e a validade.")
    logger.info("leitura de etiqueta: legivel=%s tokens=%s", leitura.get("legivel"), tokens)
    if not leitura.get("legivel"):
        motivo = str(leitura.get("motivo") or "").strip()
        return _erro(motivo or "Foto ilegivel. Tire de novo, mais perto e com luz, ou digite.")
    lote = _lote_limpo(leitura.get("lote"))
    validade = _validade_limpa(leitura.get("validade"), hoje or date.today())
    if lote is None and validade is None:
        return _erro("Nao achei lote nem validade na foto. Aproxime da etiqueta ou digite.")
    return {"ok": True, "lote": lote, "validade": validade}

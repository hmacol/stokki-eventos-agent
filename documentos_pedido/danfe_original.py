# -*- coding: utf-8 -*-
"""
documentos_pedido/danfe_original.py

DANFE em PDF gerada do XML ORIGINAL da NF-e (Hugo, 02/12/2026: "a partir do
momento em que o cliente lanca o XML eu quero criar um PDF dessa NF e incluir
em documentos; sempre a nota original, nao as conversoes que fizermos").

Ate aqui toda DANFE vinha da Stokki, desenhada do XML que esta la -- que no
fluxo Cross e o convertido (um item so, o XD do embarcador). Aqui o PDF sai do
XML que o cliente mandou, sem passar pela Stokki.

Quem desenha e a biblioteca brazilfiscalreport (layout oficial, escolhido pela
data de emissao da nota). O PDF fica em dados/danfe_original/<chave>.pdf e e
reaproveitado enquanto o XML nao mudar (gerar leva ~0,5 s). Sem a biblioteca
instalada, ou com XML que ela nao consegue ler, gerar() devolve None e quem
chama segue com o que ja tinha.
"""
import logging
import os
import re
import tempfile
import warnings
from pathlib import Path

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).resolve().parent.parent
PASTA = _RAIZ / "dados" / "danfe_original"
_RE_CHAVE = re.compile(rb'Id="NFe(\d{44})"')
# O maior XML de NF-e guardado em producao tem 60 KB (12.661 arquivos, 02/12). Acima disto nao e nota de
# verdade: desenhar milhares de itens seguraria a tela do painel e a fila de envios do portal.
MAX_BYTES_XML = 2 * 1024 * 1024


def _desenhar(xml: str, destino: Path) -> None:
    from brazilfiscalreport.danfe import Danfe   # tardio: maquina sem a biblioteca continua importando o modulo
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        Danfe(xml=xml).output(str(destino))


def gerar(caminho_xml, pasta: Path | None = None) -> Path | None:
    """PDF da DANFE do XML informado, ou None se nao der pra gerar (nunca levanta)."""
    caminho_xml = Path(caminho_xml)
    pasta = Path(pasta) if pasta else PASTA
    try:
        if caminho_xml.stat().st_size > MAX_BYTES_XML:
            logger.warning("DANFE do XML original nao gerada (%s): arquivo grande demais.", caminho_xml.name)
            return None
        conteudo = caminho_xml.read_bytes()
        achado = _RE_CHAVE.search(conteudo[:4000])
        if not achado:
            return None
        destino = pasta / f"{achado.group(1).decode()}.pdf"
        if destino.is_file() and destino.stat().st_mtime >= caminho_xml.stat().st_mtime:
            return destino
        pasta.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=pasta, suffix=".tmp")   # escrita atomica: duas telas abertas ao mesmo tempo
        os.close(fd)
        try:
            _desenhar(conteudo.decode("utf-8", errors="replace"), Path(tmp))
            os.replace(tmp, destino)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return destino
    except Exception as e:  # noqa: BLE001 -- documento a mais nunca derruba a tela nem o e-mail
        logger.warning("DANFE do XML original nao gerada (%s): %s: %s", caminho_xml.name, type(e).__name__, e)
        return None

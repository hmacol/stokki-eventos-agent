"""Folha de separacao por rota (PDF) para a expedicao do galpao.

Uma folha por rota, na ordem de visita do romaneio: parada, pedido,
NF, embarcador, cliente, caixas e caixas de conferencia (separado / conferido)
a preencher a caneta. Reusa a identidade visual e as leituras do romaneio
(gerar_pdf_romaneios.py); a NF vem de nucleo/nf_pedido (nao abre o PDF da nota).

Uso:
  py -3.11 roteirizacao/gerar_folha_separacao.py --data hoje|amanha|DD/MM/AAAA [--rota ID] [--modo-teste]
Saida: roteirizacao/dados/romaneios/[teste/]<data>/separacao/separacao_<data>_rota<N>_id<ID>.pdf
"""
import argparse
import re
import sys
from datetime import date

from PIL import ImageDraw

import gerar_pdf_romaneios as rom
from nucleo import nf_pedido
from gerar_pdf_romaneios import (
    A4_PAISAGEM, CINZA_LINHA, CINZA_TXT, CINZA_ZEBRA, DIAS_SEMANA_PT, MARGEM, NAVY,
    _cabecalho, _fonte, _pagina_branca, _truncar,
)

logger = rom.logger

# Colunas (x em px, pagina paisagem de 1754)
_C_N, _C_PED, _C_NF, _C_EMB, _C_CLI, _C_CX = 118, 160, 345, 480, 790, 1115
_LARG_NF = _C_EMB - _C_NF - 10
SENDER_QUATRO_ESTRELAS = 21785428   # o titulo do servico traz a NF: 'PS-1 - 183179 / QUATRO ESTRELAS / CLIENTE'
_C_SEP, _C_CONF, _C_OBS = 1190, 1345, 1500
_ALTURA_LINHA = 56


def _caixinha(draw, cx: int, cy: int):
    draw.rectangle([(cx - 17, cy - 17), (cx + 17, cy + 17)], outline=NAVY, width=3)


def _cabecalho_tabela(draw, y: int) -> int:
    draw.rectangle([(MARGEM, y), (A4_PAISAGEM[0] - MARGEM, y + 48)], fill=NAVY)
    f, meio = _fonte(22, True), y + 24
    for x, txt, anc in ((_C_N, "#", "lm"), (_C_PED, "PEDIDO", "lm"), (_C_NF, "NF", "lm"), (_C_EMB, "EMBARCADOR", "lm"),
                        (_C_CLI, "CLIENTE", "lm"), (_C_CX, "CAIXAS", "mm"),
                        (_C_SEP + 50, "SEPARADO", "mm"), (_C_CONF + 50, "CONFERIDO", "mm"),
                        (_C_OBS, "OBS.", "lm")):
        draw.text((x, meio), txt, font=f, fill="white", anchor=anc)
    return y + 48


def _escrever_nf(draw, x: int, meio: int, nf: str):
    """NF na linha do pedido: nunca some. Varias NFs ou numero comprido
    diminuem a letra e, se ainda nao couber, quebram em duas linhas."""
    texto = nf or "—"
    for tam in (22, 18):
        fonte = _fonte(tam)
        if draw.textlength(texto, font=fonte) <= _LARG_NF:
            draw.text((x, meio), texto, font=fonte, fill=NAVY, anchor="lm")
            return
    fonte = _fonte(16)
    partes = [p for p in texto.split(", ") if p]
    linhas = [", ".join(partes[:(len(partes) + 1) // 2]), ", ".join(partes[(len(partes) + 1) // 2:])]
    for i, linha in enumerate(l for l in linhas if l):
        draw.text((x, meio - 11 + 22 * i), linha, font=fonte, fill=NAVY, anchor="lm")


def _campo(draw, x: int, y: int, rotulo: str, largura: int):
    """Rotulo + linha pra escrever a caneta."""
    draw.text((x, y), rotulo, font=_fonte(20), fill=CINZA_TXT, anchor="ls")
    draw.line([(x + draw.textlength(rotulo, font=_fonte(20)) + 10, y),
               (x + largura, y)], fill=NAVY, width=2)


def _assinatura(draw):
    """Assinatura do motorista no pe de CADA pagina da folha."""
    y = A4_PAISAGEM[1] - 150
    _campo(draw, MARGEM, y, "Assinatura do motorista:", 800)
    _campo(draw, 1000, y, "Data:", 654)


def gerar_folha(rota: dict, itens: list[dict], nome_motorista: str, data_alvo: date):
    """Retorna as paginas (Pillow) da folha de separacao da rota."""
    nome_rota = rota.get("name") or f"Rota {rota.get('id')}"
    img, draw = _pagina_branca(A4_PAISAGEM)
    y = _cabecalho(img, draw, "FOLHA DE SEPARAÇÃO", nome_rota)

    def _info(x, rotulo, valor, anchor="ls"):
        draw.text((x, y + 18), rotulo, font=_fonte(20), fill=CINZA_TXT, anchor=anchor)
        draw.text((x, y + 56), valor, font=_fonte(30, True), fill=NAVY, anchor=anchor)
    _info(MARGEM, "DATA", f"{DIAS_SEMANA_PT[data_alvo.weekday()]}, {data_alvo.strftime('%d/%m/%Y')}")
    _info(540, "MOTORISTA", _truncar(draw, nome_motorista, _fonte(30, True), 340))
    total = rom._somar_volumes(itens)
    _info(910, "CAIXAS", total.replace(" (parcial)", "") + " caixas" + (" (parcial)" if "(parcial)" in total else ""))
    _info(A4_PAISAGEM[0] - MARGEM, "PEDIDOS", str(len(itens)), anchor="rs")
    y += 130

    # Campos de responsabilidade (a caneta)
    _campo(draw, MARGEM, y + 20, "Separado por:", 520)
    _campo(draw, 680, y + 20, "Conferido por:", 520)
    _campo(draw, 1260, y + 20, "Hora:", 394)
    y += 50

    paginas = [img]
    y = _cabecalho_tabela(draw, y)
    f_ped, f_txt = _fonte(24, True), _fonte(22)
    limite_y = A4_PAISAGEM[1] - 240          # reserva o pe da ultima pagina pra assinatura
    for item in itens:
        if y + _ALTURA_LINHA > limite_y:
            _assinatura(draw)
            rom._rodape(img, draw)
            img, draw = _pagina_branca(A4_PAISAGEM)
            y = _cabecalho(img, draw, "FOLHA DE SEPARAÇÃO (continuação)", nome_rota)
            y = _cabecalho_tabela(draw, y + 10)
            paginas.append(img)
        if item["posicao"] % 2 == 0:
            draw.rectangle([(MARGEM, y), (A4_PAISAGEM[0] - MARGEM, y + _ALTURA_LINHA)], fill=CINZA_ZEBRA)
        meio = y + _ALTURA_LINHA // 2
        draw.text((_C_N, meio), str(item["posicao"]), font=f_txt, fill=CINZA_TXT, anchor="lm")
        draw.text((_C_PED, meio), item["codigo"], font=f_ped, fill=NAVY, anchor="lm")
        _escrever_nf(draw, _C_NF, meio, item.get("nf") or "")
        draw.text((_C_EMB, meio), _truncar(draw, item["embarcador"], f_txt, _C_CLI - _C_EMB - 15),
                  font=f_txt, fill=NAVY, anchor="lm")
        draw.text((_C_CLI, meio), _truncar(draw, item["cliente"], f_txt, _C_CX - _C_CLI - 60),
                  font=f_txt, fill=NAVY, anchor="lm")
        texto_vol = "—"
        if item["volumes"]:
            texto_vol = str(item["volumes"]) + ("" if item["volumes_conferidos"] else "*")
        draw.text((_C_CX, meio), texto_vol, font=f_ped, fill=NAVY, anchor="mm")
        _caixinha(draw, _C_SEP + 50, meio)
        _caixinha(draw, _C_CONF + 50, meio)
        draw.line([(_C_OBS, meio + 18), (A4_PAISAGEM[0] - MARGEM - 10, meio + 18)], fill=CINZA_LINHA, width=2)
        y += _ALTURA_LINHA

    _assinatura(draw)
    if any(i["volumes"] and not i["volumes_conferidos"] for i in itens):
        draw.text((MARGEM, A4_PAISAGEM[1] - 88),
                  "* quantidade ainda não conferida pelo galpão (número da nota fiscal ou estimativa).",
                  font=_fonte(18), fill=CINZA_TXT, anchor="lm")
    rom._rodape(img, draw)
    # Contagem de folhas da rota ("1/2", "2/2"): so da pra saber o total no fim
    for n, pagina in enumerate(paginas, start=1):
        ImageDraw.Draw(pagina).text((A4_PAISAGEM[0] - MARGEM, A4_PAISAGEM[1] - 58), f"Folha {n}/{len(paginas)}",
                                    font=_fonte(26, True), fill=NAVY, anchor="rm")
    return paginas


def _nf_do_titulo(servico: dict) -> str:
    """Numero da NF no titulo da Quatro Estrelas ('#PS-1 - 183179 / QUATRO ESTRELAS / ...')."""
    codigo = nf_pedido.codigo_base(servico.get("code"))   # reentrega (-R1) mantem o titulo do original
    ref = rom._limpar_titulo(codigo, servico.get("title")).split("/")[0].strip()
    return ref if ref.isdigit() else ""


def montar_itens(servicos: list[dict], embarcadores: dict, fatores: dict) -> list[dict]:
    conferidos = rom.volumes_conferidos.carregar(
        {i for s in servicos for i in rom.volumes_conferidos.ids_do_codigo(s.get("code") or "")}, rom.DB_PATH)
    itens = []
    for pos, s in enumerate(servicos, start=1):
        codigo = (s.get("code") or "").lstrip("#")
        sender = s.get("sender_id")
        lido, volumes, conferido = rom._volumes_do_pedido(codigo, conferidos)
        if not lido:  # sem leitura do galpao: estimativa pelo dimension_3, marcada com *
            volumes = rom._volumes_fallback(s, fatores.get(sender, 1.0))
        itens.append({
            "posicao": pos, "codigo": codigo,
            "embarcador": embarcadores.get(sender) or rom.SENDERS_CANHOTEIRA.get(sender) or "",
            "cliente": rom._nome_cliente(rom._limpar_titulo(codigo, s.get("title"))),
            "volumes": volumes, "volumes_conferidos": conferido,
            "sender_id": sender, "titulo_nf": _nf_do_titulo(s),
        })
    nf_pedido.anotar_nf(itens, "codigo", "nf")
    for item in itens:   # Quatro Estrelas: sem documento ainda, vale o numero do titulo
        if not item["nf"] and item["sender_id"] == SENDER_QUATRO_ESTRELAS:
            item["nf"] = item["titulo_nf"]
    return itens


def _numero_rota(rota: dict) -> str:
    m = re.search(r"#(\d+)", rota.get("name") or "")
    return m.group(1) if m else "X"


def montar_folhas(data_alvo: date, rota_id: int | None = None) -> list[tuple[dict, list]]:
    """[(rota, paginas Pillow)] das rotas da data (na ordem do numero da rota),
    ou so da rota pedida. Rota sem servico fica de fora. Levanta ValueError se
    rota_id nao existe na data (ou esta cancelada)."""
    config = rom._carregar_config()
    token = config.get("vuupt_api", {}).get("token", "")
    cfg_m = config.get("motoristas", {})
    catalogo = rom.CatalogoMotoristas.carregar(cfg_m.get("planilha", ""), cfg_m.get("json_fallback", ""))
    nomes = {m.agent_id: m.nome for m in catalogo.motoristas}
    embarcadores, fatores = rom.carregar_embarcadores()

    rotas = rom.buscar_rotas_do_dia(token, data_alvo)
    if rota_id is not None:
        rotas = [r for r in rotas if r.get("id") == rota_id]
        if not rotas:
            raise ValueError(f"Rota {rota_id} nao encontrada em {data_alvo:%d/%m/%Y} (ou esta cancelada).")
    rotas.sort(key=lambda r: (int(_numero_rota(r)) if _numero_rota(r).isdigit() else 10**6, r.get("id") or 0))

    folhas = []
    for rota in rotas:
        servicos = rom._extrair_servicos_da_rota(rota)
        if not servicos:
            logger.warning(f"Rota {rota.get('name')} (id {rota.get('id')}) sem servicos -- pulada.")
            continue
        motorista = nomes.get(rota.get("agent_id"), "(sem motorista)")
        folhas.append((rota, gerar_folha(rota, montar_itens(servicos, embarcadores, fatores),
                                         motorista, data_alvo)))
    return folhas


def salvar_pdf(paginas: list, arquivo) -> None:
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    paginas[0].save(arquivo, format="PDF", save_all=True, append_images=paginas[1:], resolution=rom.DPI)


def main(modo_teste: bool, data_str: str, rota_id: int | None) -> int:
    data_alvo = rom._parse_data(data_str)
    try:
        folhas = montar_folhas(data_alvo, rota_id)
    except ValueError as e:
        logger.error(str(e))
        return 1
    pasta = rom.PASTA_ROMANEIOS / ("teste" if modo_teste else "") / data_alvo.isoformat() / "separacao"
    for rota, paginas in folhas:
        arq = pasta / f"separacao_{data_alvo.isoformat()}_rota{_numero_rota(rota)}_id{rota.get('id')}.pdf"
        salvar_pdf(paginas, arq)
        logger.info(f"  {arq.name}: {len(paginas)} pagina(s)")
    logger.info(f"{len(folhas)} folha(s) em {pasta}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Folha de separacao (PDF) por rota do dia")
    ap.add_argument("--modo-teste", action="store_true", help="Grava em dados/romaneios/teste/")
    ap.add_argument("--data", default="hoje", help="'hoje' (padrao), 'amanha' ou DD/MM/AAAA")
    ap.add_argument("--rota", type=int, default=None, help="route_id da Vuupt")
    a = ap.parse_args()
    sys.exit(main(a.modo_teste, a.data, a.rota))

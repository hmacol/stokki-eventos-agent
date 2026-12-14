# -*- coding: utf-8 -*-
"""
notificacao_entregas/montar_email_em_rota.py

Assunto e HTML do e-mail "Pedido saiu para entrega" (1 por pedido, pro
embarcador, quando o carro sai do galpao). Puro: recebe o pedido no formato
de dados_cliente.pedidos_finais_das_rotas e devolve texto. Reaproveita as
pecas visuais do e-mail de entregue.
"""
from html import escape

from email_utils import COR_ACENTO, COR_BORDA, COR_FUNDO, COR_PRIMARIA, COR_TEXTO, COR_TEXTO_SUAVE, envelope_html
from notificacao_entregas.montar_email_entrega import _linha, _pilula

COR_EM_ROTA = "#2a78d6"


def _txt(valor) -> str:
    return str(valor).strip() if valor not in (None, "") else ""


def _codigo(p: dict) -> str:
    return _txt(p.get("codigo_servico")).lstrip("#")


def montar_assunto(p: dict) -> str:
    nf = _txt(p.get("nf"))
    return f"Freshlog | Pedido {_codigo(p)} saiu para entrega" + (f" (NF {nf})" if nf else "")


def _motorista(p: dict) -> str:
    nome, placa = _txt(p.get("motorista")), _txt(p.get("placa"))
    return " · ".join(x for x in (nome, f"Placa {placa}" if placa else "") if x)


def _na_rota(p: dict) -> str:
    ordem, total = p.get("ordem"), p.get("total_paradas")
    return f"Parada {ordem} de {total}" if ordem and total else ""


def montar_html(p: dict, portal_url: str, aviso_topo: str = "") -> str:
    codigo = escape(_codigo(p))
    hora = _txt(p.get("rota_iniciada_em"))
    abertura = (f'Olá! O pedido <strong style="white-space:nowrap;">{codigo}</strong> saiu do nosso galpão hoje'
                f'{", às " + escape(hora) if hora else ""}.')

    destinatario = escape(_txt(p.get("destinatario")))
    endereco = escape(_txt(p.get("endereco")))
    if destinatario and endereco:
        destinatario += f'<br><span style="color:{COR_TEXTO_SUAVE};">{endereco}</span>'
    else:
        destinatario = destinatario or endereco

    linhas = "".join([
        _linha("Nota fiscal", escape(_txt(p.get("nf")))),
        _linha("Destinatário", destinatario),
        _linha("Motorista", escape(_motorista(p))),
        _linha("Na rota", escape(_na_rota(p))),
    ])

    topo = ""
    if aviso_topo:
        topo = (f'<div style="margin:0 0 20px 0;padding:12px 14px;border:2px dashed #b45309;border-radius:8px;'
                f'background:#fffbeb;font-size:12px;color:#78350f;line-height:1.6;">{escape(aviso_topo)}</div>')

    conteudo = f"""{topo}
      <p style="margin:0 0 8px 0;font-size:11px;font-weight:700;letter-spacing:.8px;text-transform:uppercase;color:{COR_TEXTO_SUAVE};">Acompanhamento de entrega</p>
      <p style="margin:0 0 10px 0;font-size:22px;font-weight:800;color:{COR_PRIMARIA};line-height:1.2;">Pedido {codigo} saiu para entrega</p>
      <p style="margin:0 0 18px 0;">{_pilula("EM ROTA", COR_EM_ROTA)}</p>
      <p style="margin:0 0 18px 0;font-size:15px;color:{COR_TEXTO};line-height:1.6;">{abertura}</p>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
             style="border:1px solid {COR_BORDA};border-radius:8px;border-collapse:separate;overflow:hidden;">
        <tr style="background:{COR_FUNDO};">
          <th colspan="2" align="left" style="padding:8px 14px;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:{COR_TEXTO_SUAVE};">Dados do pedido</th>
        </tr>{linhas}
      </table>
      <p style="margin:22px 0 0 0;font-size:14px;color:{COR_TEXTO};line-height:1.6;">
        Acompanhe ao vivo no <a href="{escape(portal_url, quote=True)}" style="color:{COR_PRIMARIA};font-weight:700;">portal do cliente</a>.
      </p>
      <p style="margin:20px 0 0 0;font-size:14px;color:{COR_TEXTO};line-height:1.6;">
        Dúvidas? É só responder este e-mail.<br><strong>Freshlog Logística</strong>
      </p>"""

    return envelope_html(
        conteudo, cor_acento=COR_ACENTO,
        rodape="Você recebe este aviso quando um pedido seu sai para entrega porque é o contato de logística "
               "cadastrado na Freshlog. Para alterar quem recebe, responda este e-mail.",
    )

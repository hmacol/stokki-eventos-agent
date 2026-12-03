# -*- coding: utf-8 -*-
"""
rodada_cross_incremento.py -- rodada Cross das 19h40 (timer stokki-cross-incremento; Hugo, 30/11/2026).

Os pedidos Cross nascem "Aberto" na Stokki pela importação de XML (16:20, 17:20, 18:50) e a rotina das
18:06 (stokki/conferir_cross_diario.py) não alcança o que chega depois dela. Esta rodada:

  1. Avança o Cross: a mesma rotina das 18:06 ("Aberto" -> "Aguardando Transportador", todos os
     embarcadores com fluxo cross menos os excluídos). Falha num pedido não trava os outros.
  2. Monta a seleção: pedidos em "Aguardando Transportador" desses embarcadores, tenham sido avançados
     às 18:06, agora ou à mão. O sistema não marca o fluxo por pedido: pedido de armazenagem de
     embarcador misto, já pronto, também entra.
  3. Incrementa SÓ a seleção (incrementar_rotas.main(so_codigos=...)): rota já enviada à Vuupt primeiro,
     depois rascunho. O resto do pool não é tocado. Reentrega (-R1) não entra.
  4. Avisa o Hugo no WhatsApp (grupo whatsapp_notificacoes.grupo_resumo_email_id): quantos avançaram,
     quantos entraram em rota e quantos ficaram pendentes, com o motivo.

Sai com 1 (OnFailure avisa) quando a Stokki não respondeu ou o incremento deu erro; falha de pedido
isolado no Cross vai só na mensagem.

COMO USAR (de dentro de roteirizacao/, como www-data na VPS):
    venv/bin/python rodada_cross_incremento.py --modo-teste   # não avança, não encaixa, não envia
    venv/bin/python rodada_cross_incremento.py
"""
import argparse
import logging
import sys
from pathlib import Path

_RAIZ_PROJETO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RAIZ_PROJETO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import incrementar_rotas  # noqa: E402  (configura o logging e o sys.path do painel)
import notificar_whatsapp  # noqa: E402
from stokki import conferir_cross_diario  # noqa: E402
from stokki import pedidos as stokki_pedidos  # noqa: E402
from stokki.auth import StokkiSession  # noqa: E402

logger = logging.getLogger("rodada_cross_incremento")


def codigos_aguardando(sessao, embarcadores: list[dict]) -> set[str]:
    """Códigos ('PS-123') em "Aguardando Transportador" na Stokki dos embarcadores dados."""
    codigos = set()
    for emb in embarcadores:
        for linha in stokki_pedidos.iterar_todos_pedidos(
                sessao, status=stokki_pedidos.STATUS_AGUARDANDO_TRANSPORTADOR, cliente=str(emb["stkkc"])):
            pid = stokki_pedidos.extrair_id_da_linha(linha)
            if pid:
                codigos.add(f"PS-{pid}")
    return codigos


def rodar(modo_teste: bool) -> int:
    config = incrementar_rotas._carregar_config()
    cross = {"abertos": 0, "avancados": 0, "falhas": 0}
    erros, sessao, codigos, incremento = [], None, None, None

    try:
        sessao = StokkiSession(config)
        cross.update(conferir_cross_diario.rodar(confirmar=not modo_teste, sessao=sessao))
    except Exception as e:  # noqa: BLE001 - o avanço quebrar não impede encaixar quem já está pronto
        logger.exception("Avanço do Cross não concluído")
        erros.append(f"avanço do Cross não concluído ({e})")
    logger.info(f"{'[MODO TESTE] ' if modo_teste else ''}Cross: {cross['abertos']} em aberto, "
                f"{cross['avancados']} avançado(s), {cross['falhas']} falha(s).")

    try:
        codigos = codigos_aguardando(sessao or StokkiSession(config), conferir_cross_diario.embarcadores_cross())
        logger.info(f"Seleção: {len(codigos)} pedido(s) Cross em Aguardando Transportador na Stokki.")
    except Exception as e:  # noqa: BLE001 - sem a seleção o incremento NÃO roda (nunca o pool inteiro)
        logger.exception("Seleção do Cross não listada")
        erros.append(f"seleção não listada, incremento não rodou ({e})")

    if codigos:
        incremento = incrementar_rotas.main(modo_teste=modo_teste, so_codigos=codigos)
        logger.info(f"Incremento: {len(incremento['em_rota'])} em rota enviada, "
                    f"{len(incremento['em_rascunho'])} em rascunho, {len(incremento['ja_em_rota'])} já em rota, "
                    f"{len(incremento['pendentes'])} pendente(s)"
                    + "".join(f"\n  {p['codigo']}: {p['motivo']}" for p in incremento["pendentes"]))

    if erros:
        cross["erro"] = "; ".join(erros)
    situacao = notificar_whatsapp.avisar_cross_incremento(cross, incremento, config, modo_teste=modo_teste)
    logger.info(f"Aviso ao Hugo no WhatsApp: {situacao}.")
    return 1 if erros or (incremento or {}).get("erro") else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Rodada Cross das 19h40: avança, incrementa a seleção e avisa.")
    parser.add_argument("--modo-teste", action="store_true",
                        help="Não avança na Stokki, não encaixa em rota e não envia o WhatsApp")
    sys.exit(rodar(parser.parse_args().modo_teste))

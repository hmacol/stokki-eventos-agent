# -*- coding: utf-8 -*-
"""
aviso_saida_sem_carregamento.py

Bipagem do carregamento (28/11/2026): a cada 10 min (04h-19h, ver infra/stokki-aviso-carregamento.timer)
avisa o grupo da logistica (whatsapp_notificacoes.grupo_logistica_id) das rotas que sairam (EM_ROTA) nos
ultimos 90 min (o sync das rotas roda a cada 30 min) sem o carregamento conferido. Cada rota e avisada uma vez so (tabela
expedicao_carregamento_avisos), e so depois que o WhatsApp confirma o envio.

Desligado por chave: expedicao.carregamento_bipado.ativo E avisar_saida_sem_conferencia (config.yaml).
Nao le Stokki nem Vuupt: so o dados.db.

COMO USAR:
    py -3.11 aviso_saida_sem_carregamento.py                # execucao normal
    py -3.11 aviso_saida_sem_carregamento.py --modo-teste   # nao envia e nao marca rota como avisada
                                                            # (a leitura pode registrar a heranca de carregamento
                                                            # de rota reenviada, como qualquer leitura da tela)
"""
import argparse
import logging
import sys
from pathlib import Path

_RAIZ = Path(__file__).parent
sys.path.insert(0, str(_RAIZ))
sys.path.insert(0, str(_RAIZ / "painel_agentes"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
logger = logging.getLogger("aviso_saida_sem_carregamento")


from notificar_whatsapp import MAX_SAIDA_SEM_CARREGAMENTO  # noqa: E402  (limite de rotas nomeadas na mensagem)


def _carregar_config() -> dict | None:
    import yaml
    caminho = _RAIZ / "config.yaml"
    if not caminho.exists():
        return None
    with open(caminho, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _modulo_carregamento():
    import expedicao_carregamento
    return expedicao_carregamento


def _modulo_whatsapp():
    import notificar_whatsapp
    return notificar_whatsapp


def main(modo_teste: bool = False, config: dict | None = None) -> str:
    """Devolve: sem_config | desligado | nenhuma_rota | a situacao do WhatsApp (enviado, modo_teste, ...)."""
    prefixo = "[MODO TESTE] " if modo_teste else ""
    if config is None:
        config = _carregar_config()
        if config is None:
            logger.info(f"{prefixo}config.yaml nao encontrado: nada a fazer.")
            return "sem_config"
    ec = _modulo_carregamento()
    if not ec.config_bipagem(config)["avisar"]:
        logger.info(f"{prefixo}Aviso de saida sem carregamento desligado por chave "
                    "(expedicao.carregamento_bipado.ativo + avisar_saida_sem_conferencia).")
        return "desligado"
    # conexao propria e fechada no fim: a leitura das rotas pode gravar e comita
    conn = ec.conectar()
    try:
        rotas = ec.rotas_que_sairam_sem_conferencia(conn)
        if not rotas:
            logger.info(f"{prefixo}Nenhuma rota saiu sem conferencia nos ultimos 90 min.")
            return "nenhuma_rota"
        for r in rotas:
            logger.info(f"{prefixo}  {r['nome']} ({r['motorista'] or 'sem motorista'}): {r['estado']}, "
                        f"{r['caixas_bipadas']} de {r['caixas_esperadas']} caixas.")
        situacao = _modulo_whatsapp().avisar_saida_sem_carregamento(rotas, config, modo_teste=modo_teste)
        logger.info(f"{prefixo}WhatsApp: {situacao}.")
        if situacao == "enviado":
            # so as rotas nomeadas na mensagem (as primeiras N); as demais ficam pra rodada seguinte
            ec.marcar_avisadas(conn, [r["rota_id"] for r in rotas[:MAX_SAIDA_SEM_CARREGAMENTO]])
        return situacao
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Avisa o grupo da logistica das rotas que sairam sem carregamento conferido.")
    parser.add_argument("--modo-teste", action="store_true", help="Nao envia WhatsApp nem marca as rotas como avisadas (a leitura pode registrar heranca de carregamento).")
    main(modo_teste=parser.parse_args().modo_teste)

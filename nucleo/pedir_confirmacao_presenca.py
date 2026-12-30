"""Pede, no grupo Rotas FRESHLOG, a confirmacao de presenca pra rota do dia seguinte.

Sai so em dia com rota e fala do proximo (sexta -> segunda). Roda todo dia as 14h (infra/stokki-pedir-confirmacao-presenca.timer). O motorista
confirma na aba Agenda do app; quem nao confirmar fica fora da alocacao quando a chave
`disponibilidade_confirmacao.exigir` do config esta ligada (regras/disponibilidade_motoristas.py).

Uso:
  venv/bin/python nucleo/pedir_confirmacao_presenca.py --modo-teste   # mostra o texto, nao envia
"""
import argparse
import logging
import sys
import unicodedata
from datetime import date, timedelta
from pathlib import Path

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from regras.disponibilidade_motoristas import dia_com_rota, proximo_dia_com_rota

logger = logging.getLogger(__name__)

DIAS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")
MAX_MENSAGEM = 200
GRUPO_ROTAS = "Rotas FRESHLOG"


def texto_pedido(alvo: date, hoje: date | None = None) -> str:
    """Inteiro em 200 caracteres (padrao dos avisos de WhatsApp)."""
    dia = f"{DIAS[alvo.weekday()]} {alvo:%d/%m}"
    quando = "Rota de amanhã" if hoje is None or alvo == hoje + timedelta(days=1) else "Próxima rota"
    return (f"{quando} ({dia}): confirme no app, aba Agenda, se você vai rodar. "
            "Quem não confirmar fica sem rota.")


def grupo_rotas(config: dict) -> str | None:
    """grupo_id do config, senao o grupo "Rotas FRESHLOG" achado pelo nome no gateway."""
    fixo = ((config.get("api_motorista") or {}).get("rota_sem_aceite") or {}).get("grupo_id")
    if fixo:
        return fixo
    from integracao_openwa import listar_grupos

    def so_letras(nome) -> str:
        sem_acento = unicodedata.normalize("NFKD", str(nome or "")).encode("ascii", "ignore").decode()
        return "".join(c for c in sem_acento.upper() if c.isalnum())

    for g in listar_grupos(config.get("whatsapp_notificacoes") or {}) or []:
        if isinstance(g, dict) and g.get("id") and so_letras(g.get("name")) == so_letras(GRUPO_ROTAS):
            return g["id"]
    return None


def pedir(config: dict, hoje: date | None = None, modo_teste: bool = False, despachar=None, achar_grupo=None) -> str:
    """Devolve a situacao do despachar (enviado | nao_enviado | falhou | modo_teste | desligado)
    ou "sem_grupo" quando o grupo Rotas FRESHLOG nao foi achado no gateway."""
    if despachar is None:
        from notificar_whatsapp import despachar
    if achar_grupo is None:
        achar_grupo = lambda: grupo_rotas(config)  # noqa: E731
    hoje = hoje or date.today()
    if not dia_com_rota(hoje):
        logger.info("Hoje (%s) nao tem rota: pedido de presenca pulado", hoje)
        return "sem_rota"
    alvo = proximo_dia_com_rota(hoje)
    grupo = achar_grupo()
    if grupo is None:
        logger.warning("Grupo Rotas FRESHLOG nao encontrado no WhatsApp: pedido de presenca nao saiu")
        return "sem_grupo"
    texto = texto_pedido(alvo, hoje)
    if modo_teste:
        print(f"[modo teste] grupo {grupo}:\n{texto}")
    return despachar(config, "pedir_confirmacao_presenca", "pedido_presenca", texto,
                     f"presenca:{alvo.isoformat()}", modo_teste=modo_teste, grupo_id=grupo)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--modo-teste", action="store_true", help="mostra o texto; nao envia")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    from nucleo import ponte_vuupt
    situacao = pedir(ponte_vuupt._config_projeto(), modo_teste=args.modo_teste)
    logger.info("Pedido de confirmacao de presenca: %s", situacao)
    return 1 if situacao in ("falhou", "sem_grupo") else 0


if __name__ == "__main__":
    sys.exit(main())

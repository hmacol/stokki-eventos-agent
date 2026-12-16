# -*- coding: utf-8 -*-
"""
ponte_galpao/servidor.py

Ponte do galpao (PC Windows do recebimento): servidor HTTP so em 127.0.0.1 que a tela do galpao
(app.freshhub.com.br) chama pelo navegador:

  GET  /saude     -> {ok, impressora, versao, balanca}
  GET  /peso      -> {ok, kg, estavel} lido da balanca (ponte_galpao/balanca.py). X-Token obrigatorio; 503 sem balanca.
  POST /imprimir  -> corpo = PDF da etiqueta; imprime na impressora configurada (Elgin L42 PRO) via SumatraPDF,
                     sem janela. Cabecalho X-Token obrigatorio.

Seguranca: so escuta em loopback; token comparado em tempo constante; so aceita as origens do config
(o Chrome manda "Origin" em chamada de pagina publica para localhost e pede permissao de rede privada no
pre-voo, que este servidor responde); PDF de no maximo 5 MB que comece por %PDF. O token e o nome da
impressora ficam no config.yaml local (gitignored), nunca no repositorio.

Rodar:           py -3.11 ponte_galpao\\servidor.py
Sem imprimir:    py -3.11 ponte_galpao\\servidor.py --modo-teste   (so registra no log o que imprimiria)
Testes (raiz):   py -3.11 -m unittest ponte_galpao.test_ponte_galpao -v
"""
import argparse
import hmac
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

VERSAO = "1"
MAX_PDF_BYTES = 5 * 1024 * 1024
PORTA_PADRAO = 8765
ORIGENS_PADRAO = ["https://app.freshhub.com.br"]
SUMATRA_PATH = Path(os.environ.get("LOCALAPPDATA", "")) / "SumatraPDF" / "SumatraPDF.exe"
_RAIZ = Path(__file__).parent
CONFIG_PATH = _RAIZ / "config.yaml"
logger = logging.getLogger("ponte_galpao")


def validar_config(cfg: dict) -> dict:
    """Confere o config e devolve uma copia com os padroes. Sai com mensagem clara se algo faltar."""
    cfg = dict(cfg or {})
    token = str(cfg.get("token") or "")
    if len(token) < 16 or token.upper().startswith("COLE_AQUI"):
        raise SystemExit("config.yaml: 'token' precisa ser um segredo de pelo menos 16 caracteres "
                         "(nao o texto de exemplo).")
    if not str(cfg.get("impressora") or "").strip():
        raise SystemExit("config.yaml: informe 'impressora' com o nome EXATO da Elgin no Windows.")
    cfg.setdefault("porta", PORTA_PADRAO)
    cfg["origens"] = list(cfg.get("origens") or ORIGENS_PADRAO)
    cfg.setdefault("print_settings", "noscale")
    return cfg


def imprimir_pdf(caminho, impressora, sumatra=SUMATRA_PATH, print_settings="noscale", executar=subprocess.run):
    """Imprime o PDF na impressora nomeada, em silencio (mesmo SumatraPDF do print_agent)."""
    if executar is subprocess.run and not Path(sumatra).exists():
        raise FileNotFoundError(f"SumatraPDF nao encontrado em {sumatra} -- instale com "
                                f"'winget install --id SumatraPDF.SumatraPDF -e'.")
    comando = [str(sumatra), "-print-to", impressora]
    if print_settings:
        comando += ["-print-settings", print_settings]
    comando += ["-silent", str(caminho)]
    executar(comando, check=True, timeout=60)


def criar_servidor(cfg: dict, imprimir=None, balanca=None) -> ThreadingHTTPServer:
    """Servidor pronto (nao iniciado). `imprimir(caminho, impressora)` e `balanca` (balanca.Balanca) podem ser trocados nos testes."""
    trava_balanca = threading.Lock()          # uma leitura por vez na porta serial
    token = str(cfg["token"]).encode("utf-8")
    impressora = cfg["impressora"]
    origens = set(cfg.get("origens") or ORIGENS_PADRAO)
    if imprimir is None:
        imprimir = lambda caminho, nome: imprimir_pdf(caminho, nome, print_settings=cfg.get("print_settings"))  # noqa: E731

    class Handler(BaseHTTPRequestHandler):
        server_version = "PonteGalpao/" + VERSAO

        def log_message(self, formato, *args):       # sem o ruido padrao e sem cabecalhos (token)
            logger.info("%s %s", self.address_string(), formato % args)

        def _origem_ok(self) -> bool:
            origem = self.headers.get("Origin")
            return origem is None or origem in origens

        def _cabecalhos_cors(self):
            origem = self.headers.get("Origin")
            if origem and origem in origens:
                self.send_header("Access-Control-Allow-Origin", origem)
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Vary", "Origin")

        def _responder(self, status, corpo=None):
            dados = b"" if corpo is None else json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._cabecalhos_cors()
            if corpo is not None:
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def do_OPTIONS(self):
            if not self._origem_ok():
                return self._responder(403, {"ok": False, "erro": "Origem nao permitida."})
            self.send_response(204)
            self._cabecalhos_cors()
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "X-Token, Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if not self._origem_ok():
                return self._responder(403, {"ok": False, "erro": "Origem nao permitida."})
            if self.path.split("?")[0] == "/saude":
                return self._responder(200, {"ok": True, "impressora": impressora, "versao": VERSAO,
                                             "balanca": balanca is not None})
            if self.path.split("?")[0] == "/peso":
                if not hmac.compare_digest(self.headers.get("X-Token", "").encode("utf-8"), token):
                    return self._responder(401, {"ok": False, "erro": "Token invalido."})
                if balanca is None:
                    return self._responder(503, {"ok": False, "erro": "Balanca nao configurada nesta ponte."})
                try:
                    with trava_balanca:
                        lido = balanca.ler()
                except Exception as e:                # noqa: BLE001 - a mensagem vai pra tela do operador
                    logger.error("falha ao ler a balanca: %s", e)
                    return self._responder(503, {"ok": False, "erro": f"Falha ao ler a balanca: {e}"})
                if lido is None:
                    return self._responder(503, {"ok": False, "erro": "A balanca nao respondeu."})
                return self._responder(200, {"ok": True, **lido})
            self._responder(404, {"ok": False, "erro": "Nao encontrado."})

        def do_POST(self):
            if not self._origem_ok():
                return self._responder(403, {"ok": False, "erro": "Origem nao permitida."})
            if self.path.split("?")[0] != "/imprimir":
                return self._responder(404, {"ok": False, "erro": "Nao encontrado."})
            enviado = self.headers.get("X-Token", "").encode("utf-8")
            if not hmac.compare_digest(enviado, token):
                return self._responder(401, {"ok": False, "erro": "Token invalido."})
            try:
                tamanho = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                tamanho = 0
            if tamanho > MAX_PDF_BYTES:
                if tamanho <= 4 * MAX_PDF_BYTES:     # le e descarta pra o navegador receber a resposta
                    self.rfile.read(tamanho)
                return self._responder(413, {"ok": False, "erro": "PDF grande demais (maximo 5 MB)."})
            corpo = self.rfile.read(tamanho) if tamanho > 0 else b""
            if not corpo.startswith(b"%PDF"):
                return self._responder(400, {"ok": False, "erro": "O corpo nao e um PDF."})
            arquivo = tempfile.NamedTemporaryFile(prefix="etiqueta-", suffix=".pdf", delete=False)
            erro = None
            try:
                with arquivo:
                    arquivo.write(corpo)
                imprimir(arquivo.name, impressora)
            except Exception as e:                    # noqa: BLE001 - a mensagem vai pra tela do operador
                erro = str(e) or type(e).__name__
            finally:
                try:
                    os.unlink(arquivo.name)           # apaga antes de responder, em qualquer desfecho
                except OSError:
                    pass
            if erro is not None:
                logger.error("falha ao imprimir: %s", erro)
                return self._responder(500, {"ok": False, "erro": erro})
            logger.info("etiqueta impressa em %s (%d bytes)", impressora, len(corpo))
            self._responder(200, {"ok": True})

    servidor = ThreadingHTTPServer(("127.0.0.1", int(cfg.get("porta", PORTA_PADRAO))), Handler)
    servidor.daemon_threads = True
    return servidor


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--modo-teste", action="store_true", help="nao imprime: so registra no log")
    args = parser.parse_args(argv)
    import yaml
    if not CONFIG_PATH.exists():
        raise SystemExit(f"config.yaml nao encontrado em {CONFIG_PATH} -- copie config.yaml.exemplo e preencha.")
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = validar_config(yaml.safe_load(f) or {})
    (_RAIZ / "dados").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(_RAIZ / "dados" / "ponte_galpao.log", encoding="utf-8")])
    imprimir = None
    if args.modo_teste:
        imprimir = lambda caminho, nome: logger.info("[modo-teste] imprimiria %s em %s", caminho, nome)  # noqa: E731
    sys.path.insert(0, str(_RAIZ.parent))      # rodando como script, "ponte_galpao" nao esta no path
    from ponte_galpao.balanca import criar_balanca
    servidor = criar_servidor(cfg, imprimir=imprimir, balanca=criar_balanca(cfg))
    logger.info("Ponte do galpao em http://127.0.0.1:%s (impressora: %s%s)", servidor.server_address[1],
                cfg["impressora"], ", MODO TESTE" if args.modo_teste else "")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        logger.info("encerrando")
    return 0


if __name__ == "__main__":
    sys.exit(main())

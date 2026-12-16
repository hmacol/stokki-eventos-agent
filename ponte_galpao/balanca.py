# -*- coding: utf-8 -*-
"""
ponte_galpao/balanca.py

Leitura da balanca (Urano, RS-232) para a ponte do galpao. Tres pecas separadas:

  interpretar_linha(texto)  -> (kg, estavel)   PROTOCOLO: o unico trecho que muda quando o manual da Urano chegar.
  Balanca(fonte).ler()      -> {kg, estavel}   le linhas da fonte, aplica o protocolo e decide a estabilidade.
  FonteSerial / Simulador   -> fonte de linhas (readline + reset_input_buffer): porta COM real ou balanca simulada.

Config (config.yaml da ponte):  balanca: {porta: 'COM3', baudrate: 9600}  ou  balanca: {porta: 'simulador', kg: 1.25}
Sem a secao 'balanca' a ponte nao le peso (segue so imprimindo).
"""
import re
import time

_NUMERO = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*(kg|g)?", re.IGNORECASE)
LEITURAS_IGUAIS = 3          # sem marca de estabilidade no protocolo: estavel = N leituras seguidas iguais


def interpretar_linha(texto):
    """PROTOCOLO PROVISORIO (formato comum "ST,GS,  1.250 kg"; US/? = instavel). Ajustar com o manual da Urano.

    Devolve (kg, estavel) ou None se a linha nao for um peso. estavel None = o protocolo nao diz."""
    t = (texto or "").strip()
    achado = _NUMERO.search(t)
    if not achado:
        return None
    kg = float(achado.group(1).replace(",", "."))
    if (achado.group(2) or "").lower() == "g":
        kg /= 1000.0
    cabeca = t.upper()
    if cabeca.startswith("US") or "?" in cabeca:
        return kg, False
    if cabeca.startswith("ST"):
        return kg, True
    return kg, None


class Balanca:
    def __init__(self, fonte, interpretar=interpretar_linha):
        self.fonte = fonte
        self.interpretar = interpretar

    def ler(self, timeout=2.0):
        """Le por ate `timeout` s e devolve {kg, estavel} da ultima leitura valida; None se nada chegou."""
        self.fonte.reset_input_buffer()          # descarta o que ficou velho no buffer da porta
        limite = time.monotonic() + timeout
        ultimas, ultimo = [], None
        while time.monotonic() < limite:
            bruto = self.fonte.readline()
            if not bruto:
                continue
            texto = bruto.decode("ascii", errors="ignore") if isinstance(bruto, bytes) else str(bruto)
            lido = self.interpretar(texto)
            if lido is None:
                continue
            kg, estavel = lido
            ultimas = (ultimas + [kg])[-LEITURAS_IGUAIS:]
            if estavel is None:
                estavel = len(ultimas) == LEITURAS_IGUAIS and len(set(ultimas)) == 1
            ultimo = {"kg": round(kg, 3), "estavel": bool(estavel)}
            if ultimo["estavel"]:
                break                            # ja serve: nao espera o resto do tempo
        return ultimo

    def fechar(self):
        fechar = getattr(self.fonte, "close", None)
        if fechar:
            fechar()


class FonteSerial:
    """Porta COM real. pyserial so e importado aqui (a ponte de impressao nao depende dele)."""

    def __init__(self, porta, baudrate=9600, **extra):
        try:
            import serial
        except ImportError:
            raise SystemExit("Balanca: instale o pyserial neste PC ('py -3.11 -m pip install pyserial').")
        self._s = serial.Serial(porta, baudrate=int(baudrate), timeout=0.3, **extra)

    def readline(self):
        return self._s.readline()

    def reset_input_buffer(self):
        self._s.reset_input_buffer()

    def close(self):
        self._s.close()


class Simulador:
    """Balanca de mentira: a cada reset_input_buffer (nova pesagem) manda 2 leituras instaveis (90% e 97% do peso)
    e depois o peso cheio, estavel, como uma balanca real assentando o produto."""

    def __init__(self, kg=1.0):
        self.kg = float(kg)
        self._n = 0

    def reset_input_buffer(self):
        self._n = 0

    def readline(self):
        self._n += 1
        if self._n <= 2:
            return f"US,GS,{self.kg * (0.9 if self._n == 1 else 0.97):8.3f} kg\r\n".encode()
        return f"ST,GS,{self.kg:8.3f} kg\r\n".encode()


def criar_balanca(cfg):
    """Balanca a partir da secao 'balanca' do config; None se a secao nao existe."""
    b = (cfg or {}).get("balanca")
    if not b:
        return None
    porta = str(b.get("porta") or "").strip()
    if not porta:
        raise SystemExit("config.yaml: 'balanca.porta' vazio (use 'COM3' ou 'simulador').")
    if porta.lower() == "simulador":
        return Balanca(Simulador(b.get("kg", 1.0)))
    return Balanca(FonteSerial(porta, b.get("baudrate", 9600)))

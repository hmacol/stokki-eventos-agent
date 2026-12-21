# -*- coding: utf-8 -*-
"""Video animado do fluxo PE -> entrega (publico: cliente). Renderiza cena.html quadro a quadro
(sincronia exata com a narracao Francisca, que vem de aula_portal.narracao) e junta no ffmpeg.
Uso: py -3.11 -m aula_fluxo.gerar   -> aula_fluxo/saida/fluxo.mp4 (1280x720, 20 fps)"""
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import sync_playwright

from aula_portal import narracao

AQUI = Path(__file__).resolve().parent
SAIDA = AQUI / "saida"
FPS = 20
PAUSA = 0.9  # respiro depois de cada fala

CENAS = [
    "Vamos ver o caminho completo da sua mercadoria na Fresh Log: da entrada no galpão até a entrega ao seu cliente, em sete etapas.",
    "Tudo começa com o Pedido de Entrada, o P E. Você envia a nota fiscal de entrada, pelo portal ou por planilha, informando o que está a caminho do galpão. Assim já sabemos o que esperar e preparamos a descarga.",
    "Quando o caminhão chega, fazemos o recebimento completo. A equipe descarrega e conta cada volume, sem olhar a nota, para garantir uma contagem independente. Se algo divergir, você é avisado. Estando tudo certo, a mercadoria é endereçada no estoque.",
    "Com o recebimento concluído, o saldo fica disponível. A partir daí você pode lançar o Pedido de Saída, o P S, informando o cliente de destino, os produtos e a data de entrega desejada.",
    "Lançado o P S, começa a separação. O galpão retira do estoque exatamente os itens e as quantidades do seu pedido e monta os volumes.",
    "Depois vem a conferência. Cada volume é lido e comparado com o pedido: itens, quantidades, etiquetas e nota fiscal. Só o que estiver correto é liberado para sair.",
    "Com os pedidos liberados, entra a roteirização. Agrupamos as entregas por região e janela de entrega, montamos as rotas e designamos um motorista para cada uma.",
    "Na rua, o motorista segue a rota pelo aplicativo e, em cada parada, registra a entrega com a foto do canhoto assinado. Você acompanha o andamento pelo portal, e o comprovante fica disponível para consulta.",
    "Do pedido de entrada ao comprovante de entrega, tudo em um só lugar. Acompanhe cada etapa pelo portal do cliente Fresh Hub.",
]
# o que aparece na legenda (P E / P S escritos como a equipe escreve)
LEGENDA = [t.replace("P E", "PE").replace("P S", "PS") for t in CENAS]


def main() -> int:
    SAIDA.mkdir(exist_ok=True)
    cache = SAIDA / "voz"
    falas = [narracao.gerar(t, cache) for t in CENAS]
    durs = [narracao.duracao(f) for f in falas]
    plano, t = [], 0.4
    for texto, d in zip(LEGENDA, durs):
        plano.append({"ini": round(t, 3), "dur": round(d + PAUSA, 3), "texto": texto})
        t += d + PAUSA
    total = t + 0.4
    print(f"{len(plano)} cenas, {total:.1f}s")

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    mudo = SAIDA / "mudo.mp4"
    enc = subprocess.Popen([ff, "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(FPS), "-i", "-",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(mudo)], stdin=subprocess.PIPE)
    with sync_playwright() as pw:
        nav = pw.chromium.launch()
        pg = nav.new_page(viewport={"width": 1280, "height": 720})
        pg.goto((AQUI / "cena.html").as_uri())
        pg.evaluate("([p, tot]) => { p.total = tot; setup(p); }", [plano, total])
        n = int(total * FPS)
        for i in range(n):
            pg.evaluate("t => render(t)", i / FPS)
            enc.stdin.write(pg.screenshot(type="jpeg", quality=92))
            if i % 200 == 0:
                print(f"  quadro {i}/{n}", flush=True)
        # capa: meio da cena 3 (PS disponivel)
        pg.evaluate("t => render(t)", plano[3]["ini"] + plano[3]["dur"] * 0.55)
        pg.screenshot(path=str(SAIDA / "fluxo.jpg"), type="jpeg", quality=88)
        nav.close()
    enc.stdin.close()
    enc.wait()

    # trilha de audio: cada fala no inicio da sua cena
    cmd = [ff, "-y", "-loglevel", "error", "-i", str(mudo)]
    for f in falas:
        cmd += ["-i", str(f)]
    filtros = [f"[{i + 1}:a]adelay={int(c['ini'] * 1000)}|{int(c['ini'] * 1000)}[a{i}]" for i, c in enumerate(plano)]
    mix = "".join(f"[a{i}]" for i in range(len(plano))) + f"amix=inputs={len(plano)}:normalize=0[aud]"
    cmd += ["-filter_complex", ";".join(filtros + [mix]), "-map", "0:v", "-map", "[aud]", "-c:v", "copy",
            "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(SAIDA / "fluxo.mp4")]
    subprocess.run(cmd, check=True)
    mudo.unlink()
    print("ok:", SAIDA / "fluxo.mp4")
    return 0


if __name__ == "__main__":
    sys.exit(main())

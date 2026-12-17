// Conferência ao vivo da câmera: "imagem firme" e "celular reto", só pelo
// acelerômetro (o expo-camera não entrega quadros pra analisar luz ou foco).
// É ajuda pro motorista acertar a foto; quem aprova a foto é o servidor.
import { useEffect, useRef, useState } from 'react';
import { Accelerometer } from 'expo-sensors';

const JANELA = 8;              // amostras (a 100 ms = ~0,8 s)
const LIMITE_TREMOR = 0.03;    // desvio-padrão da força em g; acima disso a mão está tremendo
const PLANO_MAX_GRAUS = 20;    // celular quase deitado (foto de cima, papel na mesa)
const EM_PE_MIN_GRAUS = 70;    // celular quase em pé (papel na vertical)

export type Conferencia = { firme: boolean; reto: boolean; sensor: boolean };

/** Sem sensor (web, aparelho sem acelerômetro) tudo vale como ok: não trava a foto. */
export function useConferenciaCamera(ativo: boolean): Conferencia {
  const [c, setC] = useState<Conferencia>({ firme: true, reto: true, sensor: false });
  const amostras = useRef<number[]>([]);

  useEffect(() => {
    if (!ativo) return;
    let sub: { remove: () => void } | null = null;
    let vivo = true;
    void Accelerometer.isAvailableAsync().then((ok) => {
      if (!ok || !vivo) return;
      Accelerometer.setUpdateInterval(100);
      sub = Accelerometer.addListener(({ x, y, z }) => {
        const m = Math.sqrt(x * x + y * y + z * z) || 1;
        const a = amostras.current;
        a.push(m);
        if (a.length > JANELA) a.shift();
        const media = a.reduce((s, v) => s + v, 0) / a.length;
        const dp = Math.sqrt(a.reduce((s, v) => s + (v - media) ** 2, 0) / a.length);
        const firme = a.length < JANELA ? false : dp < LIMITE_TREMOR;
        // ângulo entre o eixo da tela (z) e a gravidade: 0° = deitado, 90° = em pé
        const graus = (Math.acos(Math.min(1, Math.abs(z) / m)) * 180) / Math.PI;
        const reto = graus < PLANO_MAX_GRAUS || graus > EM_PE_MIN_GRAUS;
        setC((p) => (p.firme === firme && p.reto === reto && p.sensor ? p : { firme, reto, sensor: true }));
      });
    });
    return () => {
      vivo = false;
      sub?.remove();
      amostras.current = [];
    };
  }, [ativo]);

  return c;
}

// Alarme sonoro de rota nova (Hugo, 23/12): toca quando a lista de ofertas ganha uma rota com o app aberto.
// Com o app fechado quem avisa é o push (som do sistema). Quem recebe é o servidor que diz (campo piloto).
// O som são três toques de duas notas com 1 s de pausa entre eles; abrir a aba Ofertas cala o alarme.
import { createAudioPlayer, setAudioModeAsync } from 'expo-audio';

let player: ReturnType<typeof createAudioPlayer> | null = null;
let toque = 0;

export async function tocarAlarme(): Promise<void> {
  const vez = ++toque;
  try {
    await setAudioModeAsync({ playsInSilentMode: true });
    if (!player) player = createAudioPlayer(require('../assets/alarme-oferta.wav'));
    await player.seekTo(0);
    if (vez === toque) player.play();     // abriu a aba Ofertas enquanto o som carregava: nao toca
  } catch {
    // alarme é conveniência; nunca derruba o app
  }
}

export function pararAlarme(): void {
  toque++;
  try {
    player?.pause();
  } catch {
    // idem
  }
}

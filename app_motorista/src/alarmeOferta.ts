// Alarme sonoro de rota nova (Hugo, 23/12): toca quando a lista de ofertas ganha uma rota com o app aberto.
// Com o app fechado quem avisa é o push (som do sistema). Só pro piloto por enquanto.
import { createAudioPlayer, setAudioModeAsync } from 'expo-audio';

let player: ReturnType<typeof createAudioPlayer> | null = null;

export async function tocarAlarme(): Promise<void> {
  try {
    await setAudioModeAsync({ playsInSilentMode: true });
    if (!player) player = createAudioPlayer(require('../assets/alarme-oferta.wav'));
    await player.seekTo(0);
    player.play();
  } catch {
    // alarme é conveniência; nunca derruba o app
  }
}

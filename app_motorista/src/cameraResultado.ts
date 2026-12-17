// Ponte entre quem pede a foto (tela da parada, checklist de carregamento)
// e a tela da câmera própria (app/camera.tsx). Uma rota do expo-router não
// devolve valor, então a tela da câmera responde por aqui.
//
// modo 'canhoto': moldura retangular + conferência ao vivo (firme/reto).
// modo 'bau': sem moldura (o baú inteiro), só a conferência ao vivo.
import { Platform } from 'react-native';
import * as ImagePicker from 'expo-image-picker';

export type ModoCamera = 'canhoto' | 'bau';

let pendente: ((uri: string | null) => void) | null = null;

/** Chamado pela tela da câmera: devolve a foto (ou null se fechou) e libera o pedido. */
export function responderCamera(uri: string | null): void {
  const f = pendente;
  pendente = null;
  f?.(uri);
}

/** Abre a câmera própria e devolve o uri da foto, ou null se o motorista fechou.
 * Na web (PWA) cai no seletor do navegador, que não tem como girar nem moldura. */
export async function abrirCamera(router: { push: (href: any) => void }, modo: ModoCamera): Promise<string | null> {
  if (Platform.OS === 'web') {
    const r = await ImagePicker.launchCameraAsync({ quality: 0.7, allowsEditing: false, exif: false });
    return !r.canceled ? r.assets[0]?.uri ?? null : null;
  }
  responderCamera(null); // pedido anterior esquecido: libera
  return new Promise<string | null>((resolve) => {
    pendente = resolve;
    router.push({ pathname: '/camera', params: { modo } });
  });
}

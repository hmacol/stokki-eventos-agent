import React, { useEffect, useRef } from 'react';
import { AppState, Platform, View } from 'react-native';
import { Stack, useGlobalSearchParams, usePathname, useRouter, useSegments, type Href } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import * as Notifications from 'expo-notifications';
import * as Device from 'expo-device';
import Constants from 'expo-constants';
import { ProvedorSessao, useSessao } from '../src/sessao';
import * as api from '../src/api';
import * as fila from '../src/fila';
import * as rascunho from '../src/rascunhoParada';
import * as rascunhoCarga from '../src/rascunhoCarregamento';
import { cores } from '../src/tema';
import { AvisoVersao } from '../src/avisoVersao';
import { AlertaHost } from '../src/alertaHost';
import { GuiaInstalacao } from '../src/guiaInstalacao';

Notifications.setNotificationHandler({
  handleNotification: async () => ({ shouldShowBanner: true, shouldShowList: true, shouldPlaySound: true, shouldSetBadge: false }),
});

async function registrarPush() {
  try {
    if (Platform.OS === 'web') return; // PWA: aviso vai por WhatsApp, não por push
    if (!Device.isDevice) return;
    const { status } = await Notifications.requestPermissionsAsync();
    if (status !== 'granted') return;
    const projectId = (Constants.expoConfig?.extra as { eas?: { projectId?: string } } | undefined)?.eas?.projectId;
    if (!projectId) return; // só depois de `eas init` (Fase B, contas das lojas)
    const token = (await Notifications.getExpoPushTokenAsync({ projectId })).data;
    await api.registrarPushToken(token);
  } catch {
    // push é conveniência; nunca bloqueia o app
  }
}

function Guarda() {
  const { pronto, motorista } = useSessao();
  const router = useRouter();
  const segments = useSegments();
  const caminho = usePathname();
  const { k } = useGlobalSearchParams<{ k?: string }>();
  // Link da reserva (rota divulgada nos grupos, 24/12) aberto sem login: depois de entrar, volta pra ela.
  const reservaPendente = useRef<string | null>(null);

  useEffect(() => {
    if (!pronto) return;
    const emLogin = segments[0] === 'login';
    const emTrocaPin = segments[0] === 'trocar-pin';
    const emCadastro = segments[0] === 'cadastro';   // auto-cadastro: sem login
    if (!motorista && !emLogin && !emCadastro) {
      if (segments[0] === 'reserva') reservaPendente.current = `${caminho}${k ? `?k=${encodeURIComponent(k)}` : ''}`;
      router.replace('/login');
    }
    // PIN provisório (cadastro/reset pela operação): não sai da troca sem trocar
    if (motorista?.trocar_pin && !emTrocaPin) router.replace('/trocar-pin');
    else if (motorista && emLogin) {
      const destino = reservaPendente.current;
      reservaPendente.current = null;
      router.replace((destino ?? '/(tabs)/rotas') as Href);
    }
  }, [pronto, motorista, segments, router]);

  // O Android fechou o app com a câmera aberta na parada: ao reabrir,
  // volta pra parada (uma vez por abertura) em vez de largar na lista.
  const retomou = useRef(false);
  useEffect(() => {
    if (retomou.current || !motorista || motorista.trocar_pin || segments[0] !== '(tabs)') return;
    retomou.current = true;
    void rascunho.ler().then(async (r) => {
      if (r?.cameraAberta) return router.push(`/parada/${r.paradaId}?rota=${r.rotaId}${r.grupo ? `&grupo=${r.grupo}` : ''}`);
      // Mesma coisa no checklist de carregamento: volta pra rota, onde a etapa recupera a foto.
      const c = await rascunhoCarga.ler();
      if (c) router.push(`/rota/${c.rotaId}`);
    });
  }, [motorista, segments, router]);

  useEffect(() => {
    // Com PIN provisório a API responde 403 em tudo: fila e push esperam a troca.
    if (!motorista || motorista.trocar_pin) return;
    void fila.processar();
    void registrarPush();
    const sub = AppState.addEventListener('change', (st) => {
      if (st === 'active') void fila.processar();
    });
    const timer = setInterval(() => void fila.processar(), 60000);
    // Toque no push de oferta abre a aba Ofertas.
    const toque = Platform.OS === 'web' ? null : Notifications.addNotificationResponseReceivedListener((resp) => {
      if ((resp.notification.request.content.data as { tela?: string } | undefined)?.tela === 'ofertas') router.push('/(tabs)/ofertas');
    });
    return () => {
      toque?.remove();
      sub.remove();
      clearInterval(timer);
    };
  }, [motorista]);

  return (
    <View style={{ flex: 1 }}>
      <AvisoVersao />
    <Stack screenOptions={{ headerStyle: { backgroundColor: cores.primaria }, headerTintColor: '#fff', headerTitleStyle: { fontWeight: '700' }, orientation: 'portrait' }}>
      <Stack.Screen name="index" options={{ headerShown: false }} />
      <Stack.Screen name="login" options={{ headerShown: false }} />
      <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
      <Stack.Screen name="trocar-pin" options={{ title: 'PIN', headerBackVisible: false, gestureEnabled: false }} />
      <Stack.Screen name="meus-dados" options={{ title: 'Meus dados' }} />
      <Stack.Screen name="cadastro" options={{ headerShown: false }} />
      <Stack.Screen name="rota/[id]" options={{ title: 'Rota' }} />
      <Stack.Screen name="historico" options={{ title: 'Rotas passadas' }} />
      <Stack.Screen name="parada/[id]" options={{ title: 'Parada' }} />
      <Stack.Screen name="mapa/[id]" options={{ title: 'Mapa da rota' }} />
      <Stack.Screen name="oferta/[id]" options={{ title: 'Rota em oferta' }} />
      <Stack.Screen name="reserva/[token]" options={{ title: 'Reserva da rota' }} />
      <Stack.Screen name="+not-found" options={{ title: 'Fresh Log' }} />
      {/* Câmera própria (canhoto e baú): única tela que gira pra horizontal. */}
      <Stack.Screen name="camera" options={{ headerShown: false, orientation: 'all', gestureEnabled: false, animation: 'fade' }} />
    </Stack>
    </View>
  );
}

export default function Layout() {
  return (
    <ProvedorSessao>
      <StatusBar style="light" />
      <Guarda />
      <AlertaHost />
      <GuiaInstalacao />
    </ProvedorSessao>
  );
}

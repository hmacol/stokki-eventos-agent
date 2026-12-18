// Câmera própria do app: canhoto (moldura retangular) e baú (sem moldura).
// Gira pra horizontal (única tela que gira; o resto fica em pé, ver _layout).
// Moldura e botões ficam vermelhos até o celular estar firme e reto; depois
// de ALIVIO_MS no vermelho o botão libera mesmo assim, pra nunca prender o
// motorista na entrega. Quem aprova a foto continua sendo o servidor.
import React, { useEffect, useRef, useState } from 'react';
import { ActivityIndicator, BackHandler, Pressable, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { CameraView, useCameraPermissions } from 'expo-camera';
import { useLocalSearchParams, useRouter } from 'expo-router';
import { Ionicons } from '@expo/vector-icons';
import { responderCamera, type ModoCamera } from '../src/cameraResultado';
import { useConferenciaCamera } from '../src/conferenciaCamera';
import { conferirPermissao } from '../src/permissoes';

const VERDE = '#3DDC84';
const VERMELHO = '#FF6B5F';
const ALIVIO_MS = 8000;
const PROPORCAO = 2.3;   // largura / altura da moldura do canhoto (tira + um pouco do DANFE)

export default function Camera() {
  const { modo: modoParam } = useLocalSearchParams<{ modo?: string }>();
  const modo: ModoCamera = modoParam === 'bau' ? 'bau' : 'canhoto';
  const router = useRouter();
  const { width: W, height: H } = useWindowDimensions();
  const horizontal = W > H;
  const ref = useRef<CameraView>(null);
  const [perm, pedir] = useCameraPermissions();
  const [pronta, setPronta] = useState(false);
  const [lanterna, setLanterna] = useState(false);
  const [tirando, setTirando] = useState(false);
  const [aliviado, setAliviado] = useState(false);
  const respondido = useRef(false);

  const conf = useConferenciaCamera(!!perm?.granted);
  const bom = conf.firme && conf.reto;

  const sair = (uri: string | null) => {
    if (respondido.current) return;
    respondido.current = true;
    responderCamera(uri);
    router.back();
  };

  // Fechar de qualquer jeito (voltar do Android, desmontar) nunca deixa o pedido pendurado.
  useEffect(() => {
    const sub = BackHandler.addEventListener('hardwareBackPress', () => { sair(null); return true; });
    return () => {
      sub.remove();
      if (!respondido.current) { respondido.current = true; responderCamera(null); }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (perm && !perm.granted) {
      if (perm.canAskAgain) void pedir();
      else if (!conferirPermissao(perm, 'Câmera', 'Permita o uso da câmera pra fotografar.')) sair(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [perm?.granted, perm?.canAskAgain]);

  // Vermelho por ALIVIO_MS seguidos: libera o botão mesmo assim.
  useEffect(() => {
    if (bom) { setAliviado(false); return; }
    const t = setTimeout(() => setAliviado(true), ALIVIO_MS);
    return () => clearTimeout(t);
  }, [bom]);

  const tirar = async () => {
    if (tirando || !pronta || !ref.current) return;
    setTirando(true);
    try {
      const f = await ref.current.takePictureAsync({ quality: 0.7, exif: false });
      sair(f?.uri ?? null);
    } catch {
      setTirando(false);
    }
  };

  const cor = bom ? VERDE : VERMELHO;
  const liberado = pronta && !tirando && (bom || aliviado);

  // moldura do canhoto (só no modo canhoto)
  const reservaLado = horizontal ? 120 : 0;     // faixa do botão na horizontal
  const larguraMax = W - reservaLado - 32;
  const alturaMax = H * (horizontal ? 0.58 : 0.4);
  const mw = Math.min(larguraMax, alturaMax * PROPORCAO);
  const mh = mw / PROPORCAO;
  const mx = (W - reservaLado - mw) / 2;
  const my = horizontal ? (H - mh) / 2 - 18 : H * 0.2;

  const dica = modo === 'canhoto' ? 'Encaixe o canhoto na moldura' : 'Baú inteiro, com a porta aberta';
  const mensagem = bom ? 'Pronto, pode fotografar' : !conf.firme ? 'Segure firme' : 'Deixe o celular reto';

  return (
    <View style={s.tela}>
      <CameraView
        ref={ref}
        style={StyleSheet.absoluteFill}
        facing="back"
        autofocus="on"
        enableTorch={lanterna}
        animateShutter
        onCameraReady={() => setPronta(true)}
        onMountError={() => sair(null)}
      />

      {modo === 'canhoto' ? (
        <>
          <View pointerEvents="none" style={[s.escuro, { left: 0, right: 0, top: 0, height: my }]} />
          <View pointerEvents="none" style={[s.escuro, { left: 0, right: 0, top: my + mh, bottom: 0 }]} />
          <View pointerEvents="none" style={[s.escuro, { left: 0, width: mx, top: my, height: mh }]} />
          <View pointerEvents="none" style={[s.escuro, { left: mx + mw, right: 0, top: my, height: mh }]} />
          <View pointerEvents="none" style={[s.moldura, { left: mx, top: my, width: mw, height: mh, borderColor: cor }]} />
        </>
      ) : null}

      <View style={[s.topo, { paddingTop: horizontal ? 10 : 44 }]} pointerEvents="box-none">
        <Pressable onPress={() => sair(null)} accessibilityRole="button" accessibilityLabel="Fechar a câmera" style={s.botaoRedondo}>
          <Ionicons name="close" size={26} color="#fff" />
        </Pressable>
        <View style={s.pilula} accessibilityLiveRegion="polite">
          <Text style={[s.pilulaTxt, { color: cor }]}>{mensagem}</Text>
        </View>
        <Pressable
          onPress={() => setLanterna((l) => !l)}
          accessibilityRole="button"
          accessibilityLabel={lanterna ? 'Desligar a lanterna' : 'Ligar a lanterna'}
          style={[s.botaoRedondo, lanterna && { backgroundColor: '#F5C84B' }]}
        >
          <Ionicons name={lanterna ? 'flashlight' : 'flashlight-outline'} size={22} color={lanterna ? '#000' : '#fff'} />
        </Pressable>
      </View>

      <View
        pointerEvents="none"
        style={[s.rodape, horizontal ? { left: 0, right: reservaLado, bottom: 8 } : modo === 'canhoto' ? { left: 0, right: 0, top: my + mh + 14 } : { left: 0, right: 0, bottom: 150 }]}
      >
        <Text style={s.dica}>{dica}</Text>
        <View style={s.chips}>
          <Chip ok={conf.firme} rotulo="Imagem firme" />
          <Chip ok={conf.reto} rotulo="Celular reto" />
        </View>
      </View>

      <View style={[s.areaBotao, horizontal ? { right: 0, top: 0, bottom: 0, width: reservaLado } : { left: 0, right: 0, bottom: 0, height: 130 }]} pointerEvents="box-none">
        <Pressable
          onPress={tirar}
          disabled={!liberado}
          accessibilityRole="button"
          accessibilityLabel={bom ? 'Tirar a foto' : aliviado ? 'Tirar a foto mesmo assim' : 'Tirar a foto, ainda não está bom'}
          accessibilityState={{ disabled: !liberado }}
          style={[s.anel, { borderColor: liberado ? cor : '#777' }]}
        >
          {tirando ? <ActivityIndicator color="#000" /> : <View style={[s.miolo, { backgroundColor: liberado ? '#fff' : '#555' }]} />}
        </Pressable>
        {!bom && aliviado ? <Text style={s.mesmoAssim}>Tirar mesmo assim</Text> : null}
      </View>
    </View>
  );
}

function Chip({ ok, rotulo }: { ok: boolean; rotulo: string }) {
  const c = ok ? VERDE : VERMELHO;
  return (
    <View style={s.chip}>
      <Ionicons name={ok ? 'checkmark' : 'close'} size={16} color={c} />
      <Text style={s.chipTxt}>{rotulo}</Text>
      <Text style={[s.chipEstado, { color: c }]}>{ok ? 'OK' : 'Ajustar'}</Text>
    </View>
  );
}

const s = StyleSheet.create({
  tela: { flex: 1, backgroundColor: '#000' },
  escuro: { position: 'absolute', backgroundColor: 'rgba(0,0,0,0.62)' },
  moldura: { position: 'absolute', borderWidth: 3.5, borderRadius: 8 },
  topo: { position: 'absolute', left: 0, right: 0, top: 0, paddingHorizontal: 14, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  botaoRedondo: { width: 48, height: 48, borderRadius: 24, backgroundColor: 'rgba(0,0,0,0.6)', alignItems: 'center', justifyContent: 'center' },
  pilula: { backgroundColor: 'rgba(0,0,0,0.7)', borderRadius: 20, paddingHorizontal: 16, paddingVertical: 9 },
  pilulaTxt: { fontSize: 15, fontWeight: '700' },
  rodape: { position: 'absolute', alignItems: 'center', gap: 10 },
  dica: { color: '#fff', fontSize: 15, fontWeight: '600', textShadowColor: '#000', textShadowRadius: 4 },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, justifyContent: 'center' },
  chip: { flexDirection: 'row', alignItems: 'center', gap: 6, backgroundColor: 'rgba(0,0,0,0.7)', borderRadius: 16, paddingHorizontal: 12, paddingVertical: 6 },
  chipTxt: { color: '#fff', fontSize: 14 },
  chipEstado: { fontSize: 13, fontWeight: '700' },
  areaBotao: { position: 'absolute', alignItems: 'center', justifyContent: 'center', gap: 6 },
  anel: { width: 76, height: 76, borderRadius: 38, borderWidth: 4, alignItems: 'center', justifyContent: 'center' },
  miolo: { width: 58, height: 58, borderRadius: 29 },
  mesmoAssim: { color: '#fff', fontSize: 13 },
});

// Rota em oferta, completa (Hugo, 23/12; só piloto por enquanto): valor, benefícios, cada endereço de
// entrega e o mapa, pra decidir antes de escolher. Abre pelo botão da aba Ofertas ou pelo link do WhatsApp.
import React, { useCallback, useRef, useState } from 'react';
import { Alert, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useFocusEffect, useLocalSearchParams, useRouter } from 'expo-router';
import MapView, { Marker, Polyline, PROVIDER_GOOGLE } from 'react-native-maps';
import * as api from '../../src/api';
import * as ofertasContagem from '../../src/ofertasContagem';
import { Botao, Cartao, Carregando } from '../../src/componentes';
import { PinoBase } from '../../src/mapa/PinoParada';
import { BASE_CD } from '../../src/trajeto';
import { cores, formatarData } from '../../src/tema';
import type { OfertaDetalhe } from '../../src/tipos';

const brl = (v: number) => 'R$ ' + v.toFixed(2).replace('.', ',').replace(/\B(?=(\d{3})+(?!\d))/g, '.');

export default function OfertaCompleta() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const router = useRouter();
  const mapa = useRef<MapView>(null);
  const [d, setD] = useState<OfertaDetalhe | null>(null);
  const [erro, setErro] = useState<string | null>(null);

  useFocusEffect(useCallback(() => {
    setErro(null);
    api.ofertaDetalhe(Number(id)).then(setD).catch((e) => setErro(e instanceof api.ErroRede ? 'Sem conexão.' : (e as Error).message));
  }, [id]));

  const comCoord = (d?.paradas ?? []).filter((p) => p.latitude != null && p.longitude != null);
  // Caminho pelas ruas (base -> paradas -> base), desenhado pelo servidor; sem ele o mapa fica só com os pinos.
  const linha = (d?.caminho ?? []).map(([latitude, longitude]) => ({ latitude, longitude }));
  const base = { latitude: BASE_CD[0], longitude: BASE_CD[1] };
  const enquadrar = () => {
    if (comCoord.length === 0) return;
    mapa.current?.fitToCoordinates(
      [...comCoord.map((p) => ({ latitude: p.latitude as number, longitude: p.longitude as number })), ...linha, base],
      { edgePadding: { top: 60, right: 50, bottom: 60, left: 50 }, animated: false });
  };

  const escolher = () =>
    Alert.alert('Escolher esta rota?', 'A escolha vale por ordem de chegada. Depois a operação confirma e envia a rota.', [
      { text: 'Voltar', style: 'cancel' },
      { text: 'Escolher', onPress: async () => {
        try { await api.escolherOferta(Number(id)); router.replace('/(tabs)/ofertas'); } catch (e) { Alert.alert('Não deu', (e as Error).message); }
      } },
    ]);

  const desistir = () =>
    Alert.alert('Desistir desta rota?', 'A rota volta a ficar disponível para os outros motoristas e a operação é avisada.', [
      { text: 'Voltar', style: 'cancel' },
      { text: 'Desistir', style: 'destructive', onPress: async () => {
        try {
          const r = await api.cancelarOferta(Number(id));
          ofertasContagem.definir(r.abertas.length);
          ofertasContagem.definirMinhas(r.minhas);
          router.replace('/(tabs)/ofertas');
        } catch (e) { Alert.alert('Não deu', (e as Error).message); }
      } },
    ]);
  const podeDesistir = ofertasContagem.minhas().some((o) => o.rascunho_id === Number(id) && o.pode_desistir);

  if (erro) return <View style={s.tela}><Text style={s.erro}>{erro}</Text></View>;
  if (!d) return <Carregando />;
  return (
    <ScrollView style={s.tela} contentContainerStyle={{ paddingBottom: 40 }}>
      <Cartao estilo={{ margin: 16, marginBottom: 8 }}>
        <Text style={s.titulo}>Rota de {formatarData(d.data_alvo)}{d.saida ? ` · saída ${d.saida}` : ''}</Text>
        <Text style={s.linha}>{typeof d.resumo.total_paradas === 'number' ? d.resumo.total_paradas : d.paradas.length} entrega(s)</Text>
        {d.valor_aproximado != null ? <Text style={s.valor}>Valor {brl(d.valor_aproximado)}</Text> : null}
        {d.km != null ? <Text style={s.linha}>{Math.round(d.km)} km{d.volta_conta ? ', com o retorno até a base' : ', da base até a última entrega'}</Text> : null}
        <Text style={s.beneficio}>{d.beneficios}</Text>
        {d.pagamento ? <Text style={s.pagamento}>Pagamento: {d.pagamento}</Text> : null}
      </Cartao>
      {comCoord.length > 0 ? (
        <MapView ref={mapa} style={s.mapa} provider={PROVIDER_GOOGLE} onMapReady={enquadrar}>
          {linha.length >= 2 ? <Polyline coordinates={linha} strokeColor={cores.info} strokeWidth={4} /> : null}
          <PinoBase coordenada={base} />
          {comCoord.map((p) => (
            <Marker key={p.ordem} coordinate={{ latitude: p.latitude as number, longitude: p.longitude as number }}
              title={`${p.ordem}. ${p.endereco ?? ''}`} />
          ))}
        </MapView>
      ) : null}
      <Text style={s.secao}>Paradas</Text>
      {d.paradas.map((p) => (
        <Cartao key={p.ordem} estilo={{ marginHorizontal: 16, marginBottom: 8 }}>
          <Text style={s.parada}>{p.ordem}. {p.endereco ?? 'Endereço não informado'}</Text>
        </Cartao>
      ))}
      <View style={{ paddingHorizontal: 16, marginTop: 8 }}>
        {d.minha ? <Text style={s.minha}>Você já escolheu esta rota.</Text> : <Botao titulo="Quero esta rota" onPress={escolher} />}
        {d.minha && podeDesistir ? <Botao titulo="Desistir desta rota" tipo="secundario" onPress={desistir} /> : null}
      </View>
    </ScrollView>
  );
}

const s = StyleSheet.create({
  tela: { flex: 1, backgroundColor: cores.fundo },
  titulo: { fontSize: 18, fontWeight: '800', color: cores.texto },
  linha: { color: cores.textoSuave, marginTop: 4 },
  valor: { color: cores.primaria, fontSize: 20, fontWeight: '800', marginTop: 10 },
  beneficio: { color: cores.texto, marginTop: 8 },
  pagamento: { color: cores.primaria, fontWeight: '700', marginTop: 8 },
  mapa: { height: 280, marginHorizontal: 16, borderRadius: 12, overflow: 'hidden' },
  secao: { fontSize: 15, fontWeight: '800', color: cores.textoSuave, margin: 16, marginBottom: 8, textTransform: 'uppercase' },
  parada: { color: cores.texto, fontWeight: '600' },
  minha: { color: cores.primaria, fontWeight: '800', textAlign: 'center', padding: 12 },
  erro: { color: '#fff', backgroundColor: cores.alerta, padding: 8, borderRadius: 8, margin: 16, textAlign: 'center' },
});

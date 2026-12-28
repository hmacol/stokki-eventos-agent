// Mapa da rota em oferta (só no app nativo; a versão web está em MapaOferta.web.tsx).
import React, { useRef } from 'react';
import { StyleSheet } from 'react-native';
import MapView, { Marker, Polyline, PROVIDER_GOOGLE } from 'react-native-maps';
import { PinoBase } from './PinoParada';
import { BASE_CD } from '../trajeto';
import { cores } from '../tema';
import type { OfertaDetalhe } from '../tipos';

export function MapaOferta({ paradas, caminho }: Pick<OfertaDetalhe, 'paradas' | 'caminho'>) {
  const mapa = useRef<MapView>(null);
  const comCoord = paradas.filter((p) => p.latitude != null && p.longitude != null);
  // Caminho pelas ruas (base -> paradas -> base), desenhado pelo servidor; sem ele o mapa fica só com os pinos.
  const linha = (caminho ?? []).map(([latitude, longitude]) => ({ latitude, longitude }));
  const base = { latitude: BASE_CD[0], longitude: BASE_CD[1] };
  const enquadrar = () => {
    mapa.current?.fitToCoordinates(
      [...comCoord.map((p) => ({ latitude: p.latitude as number, longitude: p.longitude as number })), ...linha, base],
      { edgePadding: { top: 60, right: 50, bottom: 60, left: 50 }, animated: false });
  };

  if (comCoord.length === 0) return null;
  return (
    <MapView ref={mapa} style={s.mapa} provider={PROVIDER_GOOGLE} onMapReady={enquadrar}>
      {linha.length >= 2 ? <Polyline coordinates={linha} strokeColor={cores.info} strokeWidth={4} /> : null}
      <PinoBase coordenada={base} />
      {comCoord.map((p) => (
        <Marker key={p.ordem} coordinate={{ latitude: p.latitude as number, longitude: p.longitude as number }}
          title={`${p.ordem}. ${p.endereco ?? ''}`} />
      ))}
    </MapView>
  );
}

const s = StyleSheet.create({
  mapa: { height: 280, marginHorizontal: 16, borderRadius: 12, overflow: 'hidden' },
});

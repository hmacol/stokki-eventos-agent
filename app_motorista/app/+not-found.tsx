// Link que o app não reconhece (Hugo, 23/12): em vez do "Unmatched Route" em inglês do Expo Router.
// Acontece quando o link é de uma tela mais nova que o app instalado (a atualização baixa ao abrir e só
// vale na abertura seguinte). Link de oferta vai direto pra aba Ofertas.
import React, { useEffect } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { usePathname, useRouter } from 'expo-router';
import { Botao } from '../src/componentes';
import { cores } from '../src/tema';

export default function TelaNaoEncontrada() {
  const router = useRouter();
  const caminho = usePathname();
  const ehOferta = /ofert/i.test(caminho);

  useEffect(() => {
    if (ehOferta) router.replace('/(tabs)/ofertas');
  }, [ehOferta, router]);

  if (ehOferta) return <View style={s.tela} />;
  return (
    <View style={s.tela}>
      <Text style={s.titulo}>Não achamos essa tela</Text>
      <Text style={s.texto}>
        Seu app pode estar desatualizado. Feche o app, abra de novo e toque no link outra vez.
      </Text>
      <Botao titulo="Ver ofertas de rota" onPress={() => router.replace('/(tabs)/ofertas')} estilo={{ marginTop: 20 }} />
      <Botao titulo="Ir para minhas rotas" tipo="secundario" onPress={() => router.replace('/(tabs)/rotas')} estilo={{ marginTop: 10 }} />
    </View>
  );
}

const s = StyleSheet.create({
  tela: { flex: 1, backgroundColor: cores.fundo, padding: 24, justifyContent: 'center' },
  titulo: { fontSize: 22, fontWeight: '800', color: cores.texto, textAlign: 'center' },
  texto: { fontSize: 15, color: cores.textoSuave, textAlign: 'center', marginTop: 10, lineHeight: 22 },
});

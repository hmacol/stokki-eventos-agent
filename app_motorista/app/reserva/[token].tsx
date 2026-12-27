// Reserva feita pelo link divulgado nos grupos de WhatsApp (Hugo, 24/12): o motorista tocou "Quero esta
// rota" na página e depois "Abrir no app Fresh Log". Quem está logado confirma aqui sem digitar nada; quem
// não está passa pelo login e volta pra cá (Guarda, em _layout.tsx). O prazo da reserva é contado no servidor.
import React, { useEffect, useRef, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { useLocalSearchParams, useRouter } from 'expo-router';
import * as api from '../../src/api';
import { Botao, Carregando } from '../../src/componentes';
import { useSessao } from '../../src/sessao';
import { cores } from '../../src/tema';

export default function ConfirmarReserva() {
  const { token, k } = useLocalSearchParams<{ token: string; k?: string }>();
  const router = useRouter();
  const { motorista } = useSessao();
  const pediu = useRef(false);
  const [estado, setEstado] = useState<'confirmando' | 'ok' | 'erro'>('confirmando');
  const [motivo, setMotivo] = useState('');

  const confirmar = () => {
    setEstado('confirmando');
    api.confirmarReserva(token, k)
      .then(() => setEstado('ok'))
      .catch((e) => {
        setMotivo(e instanceof api.ErroRede ? 'Sem conexão. A reserva continua contando: tente de novo.' : (e as Error).message);
        setEstado('erro');
      });
  };

  useEffect(() => {
    if (pediu.current || !motorista || motorista.trocar_pin) return;
    pediu.current = true;
    confirmar();
  }, [motorista]);

  if (estado === 'confirmando') return <Carregando texto="Confirmando a sua reserva…" />;
  return (
    <View style={s.tela}>
      <Text style={s.titulo}>{estado === 'ok' ? 'A rota é sua' : 'Não deu pra confirmar'}</Text>
      <Text style={s.texto}>
        {estado === 'ok'
          ? 'A operação confere e envia a rota. Ela já aparece em Ofertas, em "Escolhidas por você".'
          : motivo}
      </Text>
      {estado === 'erro' ? <Botao titulo="Tentar de novo" onPress={confirmar} estilo={{ marginTop: 20 }} /> : null}
      <Botao titulo="Ver ofertas de rota" tipo={estado === 'ok' ? 'primario' : 'secundario'}
        onPress={() => router.replace('/(tabs)/ofertas')} estilo={{ marginTop: estado === 'ok' ? 20 : 10 }} />
    </View>
  );
}

const s = StyleSheet.create({
  tela: { flex: 1, backgroundColor: cores.fundo, padding: 24, justifyContent: 'center' },
  titulo: { fontSize: 22, fontWeight: '800', color: cores.texto, textAlign: 'center' },
  texto: { color: cores.textoSuave, fontSize: 16, lineHeight: 23, textAlign: 'center', marginTop: 10 },
});

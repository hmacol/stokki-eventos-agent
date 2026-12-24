// Rotas passadas (Hugo, 24/12): a aba Rotas mostra só hoje e os dias à frente; o que já passou fica aqui,
// da mais recente para a mais antiga. O toque abre a mesma tela da rota, mas só da rota que foi iniciada:
// rota antiga que nunca saiu fica só na lista (o servidor não barra aceitar/iniciar rota de data passada).
import React, { useCallback, useState } from 'react';
import { FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import * as api from '../src/api';
import { Cartao, Etiqueta, Vazio } from '../src/componentes';
import { cores, formatarData, hoje, somarDias, statusRotaCor, statusRotaRotulo } from '../src/tema';
import type { Rota } from '../src/tipos';

const DIAS = 30;
const ABRE = ['EM_ROTA', 'CONCLUIDA'];

export default function Historico() {
  const router = useRouter();
  const [rotas, setRotas] = useState<Rota[]>([]);
  const [carregando, setCarregando] = useState(true);
  const [erro, setErro] = useState<string | null>(null);

  const carregar = useCallback(async () => {
    setErro(null);
    try {
      const r = await api.rotas(somarDias(hoje(), -DIAS), somarDias(hoje(), -1));
      setRotas([...r].reverse());   // o servidor manda da mais antiga para a mais nova
    } catch (e) {
      setErro(e instanceof api.ErroRede ? 'Sem conexão. As rotas passadas precisam de internet.' : (e as Error).message);
    } finally {
      setCarregando(false);
    }
  }, []);
  useFocusEffect(useCallback(() => { void carregar(); }, [carregar]));

  return (
    <View style={s.tela}>
      {erro ? <Text style={s.aviso}>{erro}</Text> : null}
      <FlatList
        contentContainerStyle={{ padding: 16, paddingBottom: 40 }}
        data={rotas}
        keyExtractor={(r) => String(r.id)}
        refreshControl={<RefreshControl refreshing={carregando} onRefresh={carregar} />}
        ListHeaderComponent={<Text style={s.ajuda}>Últimos {DIAS} dias.</Text>}
        ListEmptyComponent={carregando || erro ? null : <Vazio texto={`Nenhuma rota nos últimos ${DIAS} dias.`} />}
        renderItem={({ item: r }) => (
          <Pressable disabled={!ABRE.includes(r.status)} onPress={() => router.push(`/rota/${r.id}`)}>
            <Cartao>
              <Text style={s.data}>{formatarData(r.data_rota)}</Text>
              <View style={s.cabecalho}>
                <Text style={s.nome} numberOfLines={1}>{r.nome ?? `Rota #${r.id}`}</Text>
                <Etiqueta texto={statusRotaRotulo[r.status] ?? r.status} cor={statusRotaCor[r.status] ?? '#777'} />
              </View>
              <Text style={s.detalhe}>
                {r.total_paradas} parada(s) · {r.entregues} entregue(s) · {r.insucessos} insucesso(s)
              </Text>
              {ABRE.includes(r.status) ? null : <Text style={s.detalhe}>Rota não iniciada.</Text>}
            </Cartao>
          </Pressable>
        )}
      />
    </View>
  );
}

const s = StyleSheet.create({
  tela: { flex: 1, backgroundColor: cores.fundo },
  aviso: { backgroundColor: cores.alerta, color: '#fff', padding: 8, textAlign: 'center', fontWeight: '600' },
  ajuda: { color: cores.textoSuave, marginBottom: 8 },
  data: { color: cores.textoSuave, fontWeight: '800', fontSize: 13, marginBottom: 4 },
  cabecalho: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
  nome: { fontSize: 17, fontWeight: '700', color: cores.texto, flexShrink: 1 },
  detalhe: { color: cores.textoSuave, marginTop: 6 },
});

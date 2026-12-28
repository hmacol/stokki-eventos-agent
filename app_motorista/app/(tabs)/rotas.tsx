import React, { useCallback, useEffect, useState } from 'react';
import { FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { Botao, Cartao, Etiqueta, Vazio } from '../../src/componentes';
import { carregarRotas } from '../../src/rotasStore';
import * as fila from '../../src/fila';
import * as ofertasContagem from '../../src/ofertasContagem';
import { cores, formatarData, hoje, somarDias, statusRotaCor, statusRotaRotulo } from '../../src/tema';
import type { Oferta, Rota } from '../../src/tipos';

const corStatus = statusRotaCor;
const SEMANA = ['Domingo', 'Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado'];
const brl = (v: number) => 'R$ ' + v.toFixed(2).replace('.', ',').replace(/\B(?=(\d{3})+(?!\d))/g, '.');

// Rota que o motorista escolheu nas Ofertas e a operação ainda não enviou (Hugo, 24/12): entra no dia dela,
// senão sumia das telas até a véspera. Toque abre a rota completa (piloto) ou a aba Ofertas.
function Proxima({ o, abrir }: { o: Oferta; abrir: () => void }) {
  const r = o.resumo;
  const saida = o.saida ?? (typeof r.saida === 'string' ? r.saida : null);
  const valor = o.valor_aproximado != null ? brl(o.valor_aproximado) : typeof r.valor_aproximado === 'string' ? r.valor_aproximado : null;
  const linha = [
    typeof r.total_paradas === 'number' ? `${r.total_paradas} entrega(s)` : null,
    saida ? `saída ${saida}` : null,
    typeof r.carro === 'string' ? r.carro : null,
  ].filter(Boolean).join(' · ');
  return (
    <Pressable onPress={abrir} accessibilityRole="button">
      <Cartao estilo={{ borderColor: cores.acento }}>
        <View style={s.cabecalho}>
          <Text style={s.nome} numberOfLines={1}>{typeof r.regiao === 'string' ? r.regiao : 'Rota escolhida'}</Text>
          <Etiqueta texto="Escolhida por você" cor={cores.acento} />
        </View>
        {linha ? <Text style={s.detalhe}>{linha}</Text> : null}
        {valor ? <Text style={s.valor}>Valor {valor}</Text> : null}
        {o.pagamento ? <Text style={s.detalhe}>Pagamento: {o.pagamento}</Text> : null}
        <Text style={s.detalhe}>{o.aplicada ? 'Já confirmada pela operação.' : 'Aguardando a operação confirmar.'}</Text>
        <Text style={s.chamada}>{ofertasContagem.piloto ? 'Toque para ver a rota completa →' : 'Toque para ver em Ofertas →'}</Text>
      </Cartao>
    </Pressable>
  );
}

export default function Rotas() {
  const router = useRouter();
  const [rotas, setRotas] = useState<Rota[]>([]);
  const [offline, setOffline] = useState(false);
  const [carregando, setCarregando] = useState(true);
  const [erro, setErro] = useState<string | null>(null);
  const [pendentes, setPendentes] = useState(0);
  const [ofertasAbertas, setOfertasAbertas] = useState(ofertasContagem.atual());
  useEffect(() => ofertasContagem.aoMudar(setOfertasAbertas), []);
  const [minhas, setMinhas] = useState<Oferta[]>(ofertasContagem.minhas());
  useEffect(() => ofertasContagem.aoMudarMinhas(setMinhas), []);

  const carregar = useCallback(async () => {
    setErro(null);
    try {
      const r = await carregarRotas();
      setRotas(r.rotas);
      setOffline(r.offline);
    } catch (e) {
      setErro((e as Error).message);
    } finally {
      setCarregando(false);
    }
  }, []);

  useFocusEffect(useCallback(() => { void carregar(); }, [carregar]));
  useEffect(() => {
    void fila.tamanho().then(setPendentes);
    return fila.aoMudar(setPendentes);
  }, []);

  // Só hoje e os dias à frente, hoje sempre no topo (Hugo, 24/12). Hoje e amanhã aparecem mesmo vazios;
  // os outros dias só quando têm rota enviada ou rota escolhida nas Ofertas. O que passou fica no
  // botão "Rotas passadas" (app/historico.tsx).
  const h = hoje();
  const amanha = somarDias(h, 1);
  // A escolhida que já virou rota e já está na lista sai, pra não aparecer duas vezes.
  const escolhidas = minhas.filter((o) => !(o.rota_id != null && rotas.some((r) => r.id === o.rota_id)));
  const adiante = Array.from(new Set([...rotas.map((r) => r.data_rota), ...escolhidas.map((o) => o.data_alvo)]))
    .filter((d) => d > amanha).sort();
  const titulo = (d: string) => (d === h ? 'Hoje'
    : `${d === amanha ? 'Amanhã' : SEMANA[new Date(`${d}T12:00:00`).getDay()]} · ${formatarData(d)}`);
  const secoes: { titulo: string; itens: Rota[]; escolhidas: Oferta[] }[] = [h, amanha, ...adiante].map((d) => (
    { titulo: titulo(d), itens: rotas.filter((r) => r.data_rota === d), escolhidas: escolhidas.filter((o) => o.data_alvo === d) }));
  // De ontem só fica a rota aceita ou na rua que ainda não foi finalizada (virou a meia-noite): no topo, até finalizar.
  const ontem = somarDias(h, -1);
  const deOntem = rotas.filter((r) => r.data_rota === ontem && (r.status === 'EM_ROTA' || r.status === 'ACEITA'));
  if (deOntem.length > 0) secoes.unshift({ titulo: `Em andamento · ${formatarData(ontem)}`, itens: deOntem, escolhidas: [] });

  return (
    <View style={s.tela}>
      {ofertasAbertas > 0 ? (
        <Pressable onPress={() => router.push('/(tabs)/ofertas')} accessibilityRole="button"
          accessibilityLabel="Ver as rotas em oferta" style={s.ofertas}>
          <Text style={s.ofertasTexto}>
            {ofertasAbertas === 1 ? '1 rota aberta para você' : `${ofertasAbertas} rotas abertas para você`} · Ver →
          </Text>
        </Pressable>
      ) : null}
      {offline ? <Text style={s.aviso}>Sem conexão — mostrando a última versão salva.</Text> : null}
      {pendentes > 0 ? <Text style={s.fila}>{pendentes} registro(s) aguardando envio.</Text> : null}
      {erro ? <Text style={[s.aviso, { backgroundColor: cores.perigo }]}>{erro}</Text> : null}
      <FlatList
        contentContainerStyle={{ padding: 16, paddingBottom: 40 }}
        data={secoes}
        keyExtractor={(sec) => sec.titulo}
        refreshControl={<RefreshControl refreshing={carregando} onRefresh={carregar} />}
        ListEmptyComponent={<Vazio texto="Nenhuma rota." />}
        ListFooterComponent={<Botao titulo="Rotas passadas" tipo="secundario" onPress={() => router.push('/historico')} estilo={{ marginTop: 8 }} />}
        renderItem={({ item: sec }) => (
          <View style={{ marginBottom: 8 }}>
            <Text style={s.secao}>{sec.titulo}</Text>
            {sec.itens.length === 0 && sec.escolhidas.length === 0 ? <Text style={s.nada}>Nenhuma rota.</Text> : null}
            {sec.escolhidas.map((o) => (
              <Proxima key={`o${o.rascunho_id}`} o={o}
                abrir={() => router.push(ofertasContagem.piloto ? `/oferta/${o.rascunho_id}` : '/(tabs)/ofertas')} />
            ))}
            {sec.itens.map((r) => r.liberada === false ? (
              <Cartao key={r.id}>
                <View style={s.cabecalho}>
                  <Text style={s.nome} numberOfLines={1}>Rota confirmada</Text>
                  <Etiqueta texto="Libera às 00h" cor={cores.info} />
                </View>
                <Text style={s.detalhe}>
                  Você tem rota neste dia{r.start_at ? ` · saída ${r.start_at.slice(11, 16)}` : ''}.
                  As paradas aparecem aqui a partir da meia-noite.
                </Text>
              </Cartao>
            ) : (
              <Pressable key={r.id} onPress={() => router.push(`/rota/${r.id}`)}>
                <Cartao>
                  <View style={s.cabecalho}>
                    <Text style={s.nome} numberOfLines={1}>{r.nome ?? `Rota #${r.id}`}</Text>
                    <Etiqueta texto={statusRotaRotulo[r.status] ?? r.status} cor={corStatus[r.status] ?? '#777'} />
                  </View>
                  <Text style={s.detalhe}>
                    {r.total_paradas} parada(s) · {r.entregues} entregue(s) · {r.insucessos} insucesso(s)
                    {r.start_at ? ` · saída ${r.start_at.slice(11, 16)}` : ''}
                  </Text>
                  {!r.editavel ? <Text style={s.vuupt}>Operada pelo app da VUUPT — aqui só consulta e aceite.</Text> : null}
                  {r.status === 'PLANEJADA' ? <Text style={s.chamada}>Toque para aceitar ou recusar →</Text> : null}
                </Cartao>
              </Pressable>
            ))}
          </View>
        )}
      />
    </View>
  );
}

const s = StyleSheet.create({
  tela: { flex: 1, backgroundColor: cores.fundo },
  aviso: { backgroundColor: cores.alerta, color: '#fff', padding: 8, textAlign: 'center', fontWeight: '600' },
  ofertas: { backgroundColor: cores.acento, padding: 12 },
  ofertasTexto: { color: '#fff', textAlign: 'center', fontWeight: '800', fontSize: 15 },
  fila: { backgroundColor: cores.info, color: '#fff', padding: 6, textAlign: 'center' },
  secao: { fontSize: 15, fontWeight: '800', color: cores.textoSuave, marginBottom: 8, marginTop: 8, textTransform: 'uppercase' },
  nada: { color: cores.textoSuave, marginBottom: 12 },
  cabecalho: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
  nome: { fontSize: 17, fontWeight: '700', color: cores.texto, flexShrink: 1 },
  detalhe: { color: cores.textoSuave, marginTop: 6 },
  vuupt: { color: cores.info, marginTop: 6, fontSize: 12 },
  chamada: { color: cores.acento, marginTop: 8, fontWeight: '700' },
  valor: { color: cores.primaria, fontSize: 17, fontWeight: '800', marginTop: 8 },
});

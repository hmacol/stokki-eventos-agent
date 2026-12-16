// Rascunho do checklist de carregamento (15/12, Renato): o Android pode
// fechar o app com a câmera aberta. Sem isto o motorista voltava pro início
// sem a foto do baú e nunca conseguia confirmar. A etapa grava aqui o que já
// foi preenchido ao abrir a câmera e apaga quando ela volta: se o rascunho
// existe ao reabrir, o app foi fechado no meio. Aí o app volta pra rota e
// recupera a foto (mesma ideia de src/rascunhoParada.ts).
import AsyncStorage from '@react-native-async-storage/async-storage';
import type { MotivoDesmarcar } from './tipos';

const CHAVE = 'motorista.rascunho_carregamento.v1';
// Curta de propósito: se o checklist deixar de ser exigido nesse meio, o
// rascunho não fica puxando o motorista de volta pra rota a cada abertura.
const VALIDADE_MS = 30 * 60 * 1000;

export type RascunhoCarregamento = {
  rotaId: number;
  carregador: string;
  desmarcados: Record<number, { motivo: MotivoDesmarcar | null; observacao: string }>;
  tentativa: number;
  salvoEm: number;
};

export async function salvar(r: Omit<RascunhoCarregamento, 'salvoEm'>): Promise<void> {
  await AsyncStorage.setItem(CHAVE, JSON.stringify({ ...r, salvoEm: Date.now() })).catch(() => {});
}

export async function ler(): Promise<RascunhoCarregamento | null> {
  try {
    const bruto = await AsyncStorage.getItem(CHAVE);
    if (!bruto) return null;
    const r = JSON.parse(bruto) as RascunhoCarregamento;
    return Date.now() - r.salvoEm < VALIDADE_MS ? r : null;
  } catch {
    return null;
  }
}

export async function limpar(): Promise<void> {
  await AsyncStorage.removeItem(CHAVE).catch(() => {});
}

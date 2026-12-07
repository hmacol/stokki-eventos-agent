// Fila offline: tudo que o motorista faz em campo (evento de parada,
// foto, GPS, iniciar/finalizar rota) entra aqui PRIMEIRO e é enviado
// depois. Cada item carrega um uuid gerado no aparelho -- a API ignora
// repetido, então reenviar nunca duplica.
//
// Persistida em AsyncStorage; processada em ordem (FIFO) com backoff
// simples; item que a API rejeita com erro de regra (4xx que não seja
// 401/408/429) é descartado e registrado em `descartados` pra o app
// mostrar ao motorista (ex.: "insucesso exige motivo").
import AsyncStorage from '@react-native-async-storage/async-storage';
import * as api from './api';
import * as fotoLocal from './fotoLocal';
import { ErroApi, ErroRede } from './api';
import type { TipoDespesa } from './tipos';

const CHAVE = 'motorista.fila.v1';
const CHAVE_DESCARTADOS = 'motorista.fila.descartados.v1';
const CHAVE_ULTIMO_ERRO = 'motorista.fila.ultimoerro.v1';

// Itens que NÃO precisam manter a ordem: se falharem por rede/servidor
// vão pro fim da fila e os eventos de parada atrás deles seguem (11/09:
// uma foto de pedágio travada segurou todas as chegadas do teste do Hugo).
const TIPOS_REORDENAVEIS = new Set<ItemFila['tipo']>(['COMPROVANTE', 'COMPROVANTE_LOTE', 'PEDAGIO', 'GPS']);

export type UltimoErro = { em: string; tipo: ItemFila['tipo']; uuid: string; mensagem: string; status?: number };

export type ItemLote = { paradaId: number; uuid: string };

export type ItemFila =
  | { uuid: string; tipo: 'EVENTO_PARADA'; paradaId: number; corpo: Record<string, unknown>; criadoEm: string; tentativas: number }
  | { uuid: string; tipo: 'COMPROVANTE'; paradaId: number; uri: string; tipoComprovante: string; capturadoEm: string; criadoEm: string; tentativas: number; nf?: string | null }
  // Baixa em grupo (26/11): um evento por pedido (uuid do item) e UMA foto ligada a todos.
  | { uuid: string; tipo: 'EVENTO_LOTE'; itens: ItemLote[]; corpo: Record<string, unknown>; criadoEm: string; tentativas: number }
  | { uuid: string; tipo: 'COMPROVANTE_LOTE'; itens: ItemLote[]; uri: string; tipoComprovante: string; capturadoEm: string; criadoEm: string; tentativas: number }
  // Despesas somadas (07/12): `uuid` é deste ENVIO (único na fila); `lancamentoUuid` é do lançamento, que tem
  // `totalFotos` recibos, um por item da fila (`ordem` 1..N). Sem eles (item antigo) é um lançamento de 1 foto.
  // `valor`: no pedágio é o total do lançamento (repetido em cada item); nos demais tipos é o valor deste recibo.
  | { uuid: string; tipo: 'PEDAGIO'; rotaId: number; uri: string; valor: number; capturadoEm: string; criadoEm: string; tentativas: number;
      tipoDespesa?: TipoDespesa; descricao?: string | null; paradaId?: number | null; origem?: 'camera' | 'galeria';
      lancamentoUuid?: string; ordem?: number; totalFotos?: number }
  | { uuid: string; tipo: 'GPS'; pontos: object[]; criadoEm: string; tentativas: number }
  | { uuid: string; tipo: 'ROTA'; rotaId: number; acao: 'aceitar' | 'iniciar' | 'finalizar'; corpo: Record<string, unknown>; criadoEm: string; tentativas: number };

let processando = false;
let ouvintes: ((tamanho: number) => void)[] = [];

export function novoUuid(): string {
  // UUID v4 simples (sem dependência): suficiente como chave de idempotência
  const hex = '0123456789abcdef';
  let s = '';
  for (let i = 0; i < 36; i++) {
    if (i === 8 || i === 13 || i === 18 || i === 23) s += '-';
    else if (i === 14) s += '4';
    else if (i === 19) s += hex[(Math.random() * 4) | 8];
    else s += hex[(Math.random() * 16) | 0];
  }
  return s;
}

export function agoraIso(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export function aoMudar(fn: (tamanho: number) => void): () => void {
  ouvintes.push(fn);
  return () => {
    ouvintes = ouvintes.filter((f) => f !== fn);
  };
}

async function ler(): Promise<ItemFila[]> {
  try {
    const bruto = await AsyncStorage.getItem(CHAVE);
    return bruto ? (JSON.parse(bruto) as ItemFila[]) : [];
  } catch {
    return [];
  }
}

async function gravar(itens: ItemFila[]) {
  await AsyncStorage.setItem(CHAVE, JSON.stringify(itens));
  ouvintes.forEach((f) => f(itens.length));
}

// Toda mudança na fila relê o que está gravado e passa por aqui, uma de
// cada vez (17/11): o envio guardava uma cópia da fila na memória e, ao
// terminar o evento da parada, gravava essa cópia por cima -- apagando a
// foto que tinha entrado na fila enquanto o evento estava sendo enviado.
// Nenhum canhoto chegava ao servidor e nenhum erro aparecia.
let cadeia: Promise<void> = Promise.resolve();
function mudar(fn: (itens: ItemFila[]) => ItemFila[]): Promise<void> {
  const p = cadeia.then(async () => gravar(fn(await ler())));
  cadeia = p.catch(() => undefined);
  return p;
}

export async function tamanho(): Promise<number> {
  return (await ler()).length;
}

export async function enfileirar(item: ItemFila): Promise<void> {
  // Web: a foto vai pro IndexedDB antes de entrar na fila (sobrevive a recarregar a página).
  if ('uri' in item) item = { ...item, uri: await fotoLocal.guardar(item.uri) };
  await mudar((itens) => [...itens, item]);
  void processar();
}

export async function descartados(): Promise<{ uuid: string; motivo: string; item: ItemFila; em: string }[]> {
  try {
    const bruto = await AsyncStorage.getItem(CHAVE_DESCARTADOS);
    return bruto ? JSON.parse(bruto) : [];
  } catch {
    return [];
  }
}

async function registrarDescartado(item: ItemFila, motivo: string) {
  const lista = await descartados();
  lista.unshift({ uuid: item.uuid, motivo, item, em: agoraIso() });
  await AsyncStorage.setItem(CHAVE_DESCARTADOS, JSON.stringify(lista.slice(0, 50)));
}

/** Último erro de envio (pra tela de Perfil mostrar o que está travando). */
export async function ultimoErro(): Promise<UltimoErro | null> {
  try {
    const b = await AsyncStorage.getItem(CHAVE_ULTIMO_ERRO);
    return b ? (JSON.parse(b) as UltimoErro) : null;
  } catch {
    return null;
  }
}

async function registrarUltimoErro(item: ItemFila, e: unknown) {
  const erro: UltimoErro = {
    em: agoraIso(), tipo: item.tipo, uuid: item.uuid,
    mensagem: e instanceof ErroRede ? `Rede: ${e.message}` : e instanceof ErroApi ? `HTTP ${e.status}: ${e.message}` : e instanceof Error ? e.message : String(e),
    status: e instanceof ErroApi ? e.status : undefined,
  };
  try {
    await AsyncStorage.setItem(CHAVE_ULTIMO_ERRO, JSON.stringify(erro));
  } catch {
    // diagnóstico é best-effort
  }
  if (item.tipo === 'COMPROVANTE' || item.tipo === 'PEDAGIO') void api.diagnostico(`${item.tipo} t${item.tentativas ?? 0}: ${erro.mensagem}`);
}

/** Resumo dos itens na fila (Perfil). */
export async function listar(): Promise<{ uuid: string; tipo: ItemFila['tipo']; criadoEm: string; tentativas: number; detalhe: string }[]> {
  return (await ler()).map((i) => ({
    uuid: i.uuid, tipo: i.tipo, criadoEm: i.criadoEm, tentativas: i.tentativas ?? 0,
    detalhe: i.tipo === 'EVENTO_PARADA' ? `${String(i.corpo.tipo ?? '')} parada ${i.paradaId}`
      : i.tipo === 'COMPROVANTE' ? `${i.tipoComprovante}${i.nf ? ` NF ${i.nf}` : ''} parada ${i.paradaId}`
      : i.tipo === 'EVENTO_LOTE' ? `${String(i.corpo.tipo ?? '')} em grupo (${i.itens.length} pedidos)`
      : i.tipo === 'COMPROVANTE_LOTE' ? `${i.tipoComprovante} em grupo (${i.itens.length} pedidos)`
      : i.tipo === 'PEDAGIO' ? `${i.tipoDespesa && i.tipoDespesa !== 'PEDAGIO' ? `${i.tipoDespesa.toLowerCase()} ` : ''}R$ ${i.valor.toFixed(2).replace('.', ',')} rota ${i.rotaId}${(i.totalFotos ?? 1) > 1 ? ` (foto ${i.ordem}/${i.totalFotos})` : ''}`
      : i.tipo === 'GPS' ? `${i.pontos.length} ponto(s)`
      : `${i.acao} rota ${i.rotaId}`,
  }));
}

export type PedagioNaFila = {
  uuid: string; rotaId: number; valor: number; tipoDespesa: TipoDespesa; paradaId: number | null; descricao: string | null;
  /** Recibos do lançamento que ainda estão na fila / total do lançamento. */
  fotosNaFila: number; totalFotos: number;
};

/** Lançamentos de pedágio/despesa ainda não enviados por inteiro (Financeiro mostra junto dos já enviados),
 *  um por lançamento mesmo com várias fotos. `uuid` é o do lançamento (o mesmo que o servidor devolve). */
export async function pedagiosNaFila(): Promise<PedagioNaFila[]> {
  const grupos = new Map<string, PedagioNaFila>();
  for (const i of await ler()) {
    if (i.tipo !== 'PEDAGIO') continue;
    const chave = i.lancamentoUuid ?? i.uuid;
    const tipoDespesa = i.tipoDespesa ?? 'PEDAGIO';
    const g = grupos.get(chave);
    if (!g) {
      grupos.set(chave, { uuid: chave, rotaId: i.rotaId, valor: i.valor, tipoDespesa, paradaId: i.paradaId ?? null,
        descricao: i.descricao ?? null, fotosNaFila: 1, totalFotos: i.totalFotos ?? 1 });
    } else {
      g.fotosNaFila += 1;
      if (tipoDespesa !== 'PEDAGIO') { g.valor += i.valor; g.paradaId = g.paradaId === (i.paradaId ?? null) ? g.paradaId : null; }
    }
  }
  return [...grupos.values()];
}

/** Tira da fila todos os recibos de um lançamento (o motorista desistiu dele). */
export async function descartarLancamento(lancamentoUuid: string): Promise<void> {
  const doLancamento = (await ler()).filter((i) => i.tipo === 'PEDAGIO' && (i.lancamentoUuid ?? i.uuid) === lancamentoUuid);
  for (const i of doLancamento) await registrarDescartado(i, 'Descartado pelo usuário');
  await mudar((atual) => atual.filter((i) => !(i.tipo === 'PEDAGIO' && (i.lancamentoUuid ?? i.uuid) === lancamentoUuid)));
}

/** Tira um item da fila na mão (motorista/teste decidiu desistir dele). */
export async function descartarItem(uuid: string): Promise<void> {
  const itens = await ler();
  const item = itens.find((i) => i.uuid === uuid);
  if (!item) return;
  await registrarDescartado(item, 'Descartado pelo usuário');
  await mudar((atual) => atual.filter((i) => i.uuid !== uuid));
}

async function enviar(item: ItemFila): Promise<void> {
  switch (item.tipo) {
    case 'EVENTO_PARADA':
      await api.eventoParada(item.paradaId, { ...item.corpo, uuid: item.uuid });
      return;
    case 'COMPROVANTE':
      await api.enviarComprovante(item.paradaId, item.uri, item.tipoComprovante, item.uuid, item.capturadoEm, item.nf);
      return;
    case 'EVENTO_LOTE':
      await api.eventoLote({ ...item.corpo, uuid: item.uuid, itens: item.itens.map((i) => ({ parada_id: i.paradaId, uuid: i.uuid })) });
      return;
    case 'COMPROVANTE_LOTE':
      await api.enviarComprovanteLote(item.uri, item.tipoComprovante, item.uuid, item.capturadoEm,
        item.itens.map((i) => ({ parada_id: i.paradaId, uuid: i.uuid })));
      return;
    case 'PEDAGIO':
      await api.enviarPedagio(item.rotaId, item.uri, item.valor, item.lancamentoUuid ?? item.uuid, item.capturadoEm,
        { tipo: item.tipoDespesa, descricao: item.descricao, paradaId: item.paradaId, origem: item.origem,
          ordem: item.ordem, totalFotos: item.totalFotos });
      return;
    case 'GPS':
      await api.enviarGps(item.pontos);
      return;
    case 'ROTA':
      if (item.acao === 'aceitar') await api.aceitarRota(item.rotaId, { ...item.corpo, uuid: item.uuid });
      else if (item.acao === 'iniciar') await api.iniciarRota(item.rotaId, { ...item.corpo, uuid: item.uuid });
      else await api.finalizarRota(item.rotaId, { ...item.corpo, uuid: item.uuid });
      return;
  }
}

/** Tenta esvaziar a fila. Eventos de parada/rota mantêm a ordem (param no
 * 1º erro de rede); fotos/GPS que falham vão pro fim e o resto segue. */
export async function processar(): Promise<{ enviados: number; pendentes: number }> {
  if (processando || !api.temSessao()) return { enviados: 0, pendentes: await tamanho() };
  processando = true;
  let enviados = 0;
  try {
    // Fotos/GPS que falharam nesta passada: ficam pra próxima, sem segurar o resto.
    const adiados = new Set<string>();
    const tirar = (uuid: string) => mudar((atual) => atual.filter((i) => i.uuid !== uuid));
    for (;;) {
      const item = (await ler()).find((i) => !adiados.has(i.uuid));
      if (!item) break;
      try {
        await enviar(item);
        enviados++;
        await tirar(item.uuid);
        if ('uri' in item) void fotoLocal.liberar(item.uri);
      } catch (e) {
        const temporario = e instanceof ErroRede
          || (e instanceof ErroApi && (e.status === 401 || e.status === 408 || e.status === 429 || e.status >= 500));
        await registrarUltimoErro(item, e);
        if (temporario) {
          const reordena = TIPOS_REORDENAVEIS.has(item.tipo);
          await mudar((atual) => {
            const novo = { ...item, tentativas: (item.tentativas ?? 0) + 1 };
            const resto = atual.filter((i) => i.uuid !== item.uuid);
            return reordena ? [...resto, novo] : atual.map((i) => (i.uuid === item.uuid ? novo : i));
          });
          if (!reordena) break;
          adiados.add(item.uuid);
          continue;
        }
        // Erro de regra: não adianta insistir
        await registrarDescartado(item, e instanceof Error ? e.message : String(e));
        await tirar(item.uuid);
      }
    }
    return { enviados, pendentes: await tamanho() };
  } finally {
    processando = false;
  }
}

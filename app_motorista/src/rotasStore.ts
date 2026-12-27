// Carregamento das rotas do motorista com cache offline + mescla do
// estado local. Uma função só, usada pelas telas de lista e detalhe.
import * as api from './api';
import * as local from './local';
import { hoje, somarDias } from './tema';
import type { Rota } from './tipos';

// `rotaId`: a tela de detalhe diz qual rota quer; se ela não está na janela (rota aberta pelo
// histórico de rotas passadas), vem buscada sozinha.
export async function carregarRotas(rotaId?: number): Promise<{ rotas: Rota[]; offline: boolean }> {
  try {
    // De ontem (rota que virou a meia-noite na rua) até 4 semanas à frente, como a Agenda.
    const rotas = await api.rotas(somarDias(hoje(), -1), somarDias(hoje(), 27));
    await local.guardarCacheRotas(rotas);
    if (rotaId != null && !rotas.some((r) => r.id === rotaId)) {
      try {
        rotas.push(await api.rota(rotaId));
      } catch (e) {
        if (e instanceof api.ErroRede) throw e;   // sem conexão: cai no cache, como o resto
      }
    }
    return { rotas: await local.mesclar(rotas), offline: false };
  } catch (e) {
    if (e instanceof api.ErroRede) {
      const cache = (await local.cacheRotas()) ?? [];
      return { rotas: await local.mesclar(cache), offline: true };
    }
    throw e;
  }
}

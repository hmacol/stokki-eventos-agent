// Quantas ofertas de rota estão abertas pra esse motorista. Quem busca (as abas) chama
// `definir`; quem mostra (faixa da tela inicial, contador da aba) assina com `aoMudar`.
import type { Oferta } from './tipos';

let total = 0;
let ouvintes: ((n: number) => void)[] = [];

export const atual = () => total;
export let piloto = false;
export const definirPiloto = (v: boolean) => { piloto = v; };

export function definir(n: number): void {
  if (n === total) return;
  total = n;
  ouvintes.forEach((f) => f(n));
}

export function aoMudar(fn: (n: number) => void): () => void {
  ouvintes.push(fn);
  return () => {
    ouvintes = ouvintes.filter((f) => f !== fn);
  };
}

// Rotas que o motorista já escolheu (bloco "Próximas rotas" da tela inicial e marca na Agenda).
let escolhidas: Oferta[] = [];
let ouvintesMinhas: ((l: Oferta[]) => void)[] = [];

export const minhas = () => escolhidas;

export function definirMinhas(l: Oferta[]): void {
  escolhidas = l;
  ouvintesMinhas.forEach((f) => f(l));
}

export function aoMudarMinhas(fn: (l: Oferta[]) => void): () => void {
  ouvintesMinhas.push(fn);
  return () => {
    ouvintesMinhas = ouvintesMinhas.filter((f) => f !== fn);
  };
}

// Quantas ofertas de rota estão abertas pra esse motorista. Quem busca (as abas) chama
// `definir`; quem mostra (faixa da tela inicial, contador da aba) assina com `aoMudar`.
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

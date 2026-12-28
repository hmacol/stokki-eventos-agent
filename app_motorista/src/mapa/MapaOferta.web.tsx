// PWA (iPhone): react-native-maps não existe no navegador e só de importar a tela ficava branca.
// Na web a rota em oferta aparece sem o mapa (valor, km e endereços continuam).
import type { OfertaDetalhe } from '../tipos';

export function MapaOferta(_: Pick<OfertaDetalhe, 'paradas' | 'caminho'>) {
  return null;
}

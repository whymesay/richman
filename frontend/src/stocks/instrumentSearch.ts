import { instrumentNames } from '../shared/AssetIcon';
import type { Instrument } from './contract';

type Searchable = Pick<Instrument, 'symbol' | 'name' | 'assetClass'> & ({ id: string } | { instrumentId: string });

function compactPair(value: string) {
  return value.replace(/[\s/_-]/g, '');
}

export function instrumentMatch(item: Searchable, query: string) {
  const term = query.trim().toLowerCase();
  const symbol = item.symbol.toLowerCase();
  const id = ('id' in item ? item.id : item.instrumentId).toLowerCase();
  const pair = item.assetClass === 'crypto' ? compactPair(term) : '';
  const equityTerm = item.assetClass === 'crypto' ? term : term.replace(/-([a-z])$/, '.$1');
  if (id === equityTerm || symbol === equityTerm || (pair && compactPair(symbol) === pair)) return 'exact';
  if (symbol.includes(term) || id.includes(term) || item.name.toLowerCase().includes(term)
    || instrumentNames[item.symbol]?.toLowerCase().includes(term)
    || (pair && compactPair(symbol).includes(pair))) return 'partial';
  return null;
}

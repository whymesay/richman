import { comparisonLimit } from '../research/comparison';
import { instrumentNames } from '../shared/AssetIcon';
import { cryptoPath, stockPath, stocksPath } from './contract';
import type { Instrument, StockChart } from './contract';
import { instrumentMatch } from './instrumentSearch';

export function comparePair(catalog: Instrument[], crypto: boolean, primary?: Instrument, query?: URLSearchParams) {
  const market = query?.get('market');
  const term = query?.get('q')?.trim() ?? '';
  const candidates = catalog.filter(row => (row.assetClass === 'crypto') === crypto &&
    (!market || (crypto ? row.quote ?? row.currency : row.mic) === market));
  const matches = term ? candidates.filter(row => instrumentMatch(row, term)) : [];
  const origin = primary ?? matches.find(row => instrumentMatch(row, term) === 'exact') ?? matches[0] ??
    candidates.find(row => row.symbol === (crypto ? 'BTC/' + (market || 'USD') : 'QQQ')) ?? candidates[0];
  if (!origin) return;
  const peers = catalog.filter(item => item.id !== origin.id && (item.assetClass === 'crypto') === crypto &&
    (item.quote ?? item.currency) === (origin.quote ?? origin.currency));
  const symbol = crypto ? (origin.base === 'BTC' ? 'ETH' : 'BTC') + '/' + (origin.quote ?? origin.currency)
    : origin.symbol === 'SPY' ? 'QQQ' : 'SPY';
  const peer = peers.find(item => item.symbol === symbol) ?? peers[0];
  if (peer) return [origin, peer] as const;
}

export function comparisonUrl(pair: readonly Instrument[], chart?: StockChart, filters?: URLSearchParams) {
  const path = pair[0].assetClass === 'crypto' ? cryptoPath : stocksPath;
  const query = new URLSearchParams(filters);
  query.set('compare', pair.map(item => item.id).join(','));
  query.delete('chart');
  if (chart) query.set('chart', chart);
  if (filters?.get('period') === 'five') query.set('range', '5');
  return path + '?' + query;
}

export function directoryUrl(path: string, query: URLSearchParams) {
  const filters = new URLSearchParams(query);
  for (const key of ['compare', 'chart', 'range']) filters.delete(key);
  return path + (filters.size ? '?' + filters : '');
}

const sessions: Record<string, StockChart> = {
  '盘前': 'premarket', '盘中': 'regular', '盘后': 'afterhours', '分时': 'intraday',
};

function exactInstrument(catalog: Instrument[], word: string) {
  const matches = catalog.filter(item => instrumentMatch(item, word) === 'exact');
  if (matches.length) return matches.length === 1 ? matches[0] : undefined;
  const names = catalog.filter(item => instrumentNames[item.symbol] === word);
  return names.length === 1 ? names[0] : undefined;
}

// Interpret just the typed symbols. A partial ticker, an ambiguous name or a
// mistyped member must never silently change the set being compared.
export function marketShortcut(catalog: Instrument[], query: string, live: boolean) {
  const input = query.trim();
  const qualifier = input.match(/^(盘前|盘中|盘后|分时)|(盘前|盘中|盘后|分时)$/);
  const phase = qualifier?.[0];
  const chart = phase && sessions[phase];
  if (chart && !live) return;
  const text = input.replace(/^(盘前|盘中|盘后|分时)|(盘前|盘中|盘后|分时)$/, '').trim();
  if (!text) return;
  const single = exactInstrument(catalog, text);
  if (single) {
    const crypto = single.assetClass === 'crypto';
    if (!chart || (crypto && chart !== 'intraday')) return;
    return { label: single.symbol + ' · ' + phase, path: stockPath(single.id, chart), crypto };
  }
  const tokens = text.split(/\s+vs\.?\s+|\s*[,，、+]\s*|\s+/i);
  if (tokens.length < 2 || tokens.length > comparisonLimit || tokens.some(word => !word)) return;
  const items = tokens.flatMap(word => exactInstrument(catalog, word) ?? []);
  if (new Set(items.map(item => item.id)).size !== tokens.length) return;
  const crypto = items[0].assetClass === 'crypto';
  if (items.some(item => (item.assetClass === 'crypto') !== crypto) || (crypto && chart && chart !== 'intraday')) return;
  return {
    label: (phase || '日线') + '对比 · ' + items.map(item => item.symbol).join(' / '),
    path: comparisonUrl(items, chart || undefined), crypto,
  };
}

import { useSyncExternalStore } from 'react';
import { Star } from 'lucide-react';
import { readPreference, remember } from '../shared/preferences';
import type { ListedMarket, MarketSummary } from './contract';

const key = 'richman.prediction.favorites.v1';
const listeners = new Set<() => void>();

// Keep only identity and display text. Never present a stored quote or status as current.
function bookmark({ conditionId, question, eventTitle, eventSlug, outcomeLabels, source }: MarketSummary): ListedMarket {
  return { conditionId, question, eventTitle, eventSlug, outcomeLabels, source,
    marketEndUtc: null, marketUrl: null, marketSlug: null, tradingStatus: 'unknown', preview: null, totalVolume: null };
}

function read() {
  const result = new Map<string, ListedMarket>();
  try {
    const items = JSON.parse(readPreference(key) ?? '[]');
    if (Array.isArray(items)) for (const item of items) {
      if (/^0x[0-9a-f]{64}$/i.test(item?.conditionId) && typeof item.question === 'string'
        && (item.eventTitle === null || typeof item.eventTitle === 'string')
        && (item.eventSlug === null || typeof item.eventSlug === 'string')
        && ['polymarket', 'demo'].includes(item.source) && Array.isArray(item.outcomeLabels)
        && item.outcomeLabels.length === 2 && item.outcomeLabels.every((v: unknown) => typeof v === 'string')) {
        result.set(item.conditionId, bookmark(item));
      }
    }
  } catch { /* Discard malformed local data. */ }
  return result;
}

let favorites = read();
export const getFavorites = () => favorites;
function sync() {
  favorites = read();
  listeners.forEach(listener => listener());
}
if (typeof window !== 'undefined') window.addEventListener('storage', event => {
  if (event.key === key || event.key === null) sync();
});
function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
export function useFavorites() {
  return useSyncExternalStore(subscribe, getFavorites);
}

export function FavoriteButton({ market, compact }: { market: MarketSummary; compact?: boolean }) {
  const items = useFavorites();
  const saved = items.has(market.conditionId);
  const label = saved ? '移出自选' : '加入自选';
  function toggle() {
    favorites = new Map(items);
    if (saved) favorites.delete(market.conditionId);
    else favorites.set(market.conditionId, bookmark(market));
    remember(key, JSON.stringify([...favorites.values()]));
    listeners.forEach(listener => listener());
  }
  return <button type="button" className={compact ? 'market-star' : 'secondary-button market-star'}
    title={label} aria-label={label} aria-pressed={saved} onClick={toggle}>
    <Star size={16} aria-hidden="true" fill={saved ? 'currentColor' : 'none'} />
    {!compact && (saved ? '已自选' : label)}
  </button>;
}

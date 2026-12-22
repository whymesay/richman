import { useEffect, useState } from 'react';
import type { MarketSummary } from './contract';

// A scheduled end restricts new tracking. Only the source can report a close or settlement.
export function pastScheduledEnd(market: MarketSummary, now: number) {
  return market.source === 'polymarket' && market.tradingStatus === 'open' &&
    market.marketEndUtc !== null && Date.parse(market.marketEndUtc) <= now;
}

export function useMarketDeadlines(markets: MarketSummary[]) {
  const [, advance] = useState(0);
  const now = Date.now();
  let next = Infinity;
  for (const market of markets) {
    if (market.source !== 'polymarket' || market.tradingStatus !== 'open' || !market.marketEndUtc) continue;
    const end = Date.parse(market.marketEndUtc);
    if (end > now && end < next) next = end;
  }
  useEffect(() => {
    if (!Number.isFinite(next)) return;
    let timer: number | undefined;
    function tick() {
      window.clearTimeout(timer);
      const remaining = next - Date.now();
      if (remaining > 0) timer = window.setTimeout(tick, Math.min(2_147_483_647, remaining));
      else advance(value => value + 1);
    }
    tick();
    document.addEventListener('visibilitychange', tick);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', tick);
    };
  }, [next]);
  return now;
}

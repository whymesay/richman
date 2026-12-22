import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react';
import { mergePrice, recentPrices, rememberPrices } from './recentQuotes';
import type { PriceBook } from './recentQuotes';
import { useLiveFeed } from '../shared/useLiveFeed';
import { readQuote, instrumentLivePath } from './api';
import type { ExtendedSession, LatestQuote } from './contract';
import { inQuoteSession, isDelayed, newerQuote, quoteLifetime } from './latestQuote';

const pollInterval = 15_000;
export type QuoteCheck = 'received' | 'empty' | 'failed';
export type CheckQuote = () => Promise<QuoteCheck>;

export function useInstrumentQuote({ instrumentId, enabled = true, lastClose, extended, reset = false }: {
  instrumentId: string; enabled?: boolean; reset?: boolean; lastClose?: string; extended?: ExtendedSession;
}) {
  const live = useLiveFeed<LatestQuote>(enabled && (!lastClose || extended) ? instrumentLivePath(instrumentId) : null, newerQuote, 750);
  const query = useRef<CheckQuote>(undefined);
  const retry = useCallback<CheckQuote>(() => query.current?.() ?? Promise.resolve('failed'), []);
  // An extended print can expire before the daily bar is published. Retain the verified closing trade.
  const [prices, setPrices] = useState<PriceBook>(() => recentPrices(instrumentId, Date.now(), lastClose));
  useLayoutEffect(() => {
    if (reset && (prices.regular || prices.extended)) setPrices({ id: instrumentId });
    else if (enabled) rememberPrices(prices);
  }, [prices, enabled, reset, instrumentId]);
  const streamFresh = useEffectEvent(() => live.status === 'live' && live.data &&
    inQuoteSession(live.data, lastClose, extended) && !isDelayed(live.data));
  const remember = useEffectEvent((next: LatestQuote, polled: boolean) => {
    const id = instrumentId;
    if (!inQuoteSession(next, lastClose, extended)) return;
    setPrices(previous => mergePrice(previous.id === id ? previous : { id }, next, polled, lastClose));
  });
  useEffect(() => {
    if (live.data) remember(live.data, false);
  }, [live.data, lastClose, extended]);

  const extra = prices.extended;
  useEffect(() => {
    if (!extra) return;
    const remaining = Date.parse(extra.data.asOf) + quoteLifetime - Date.now();
    const timer = window.setTimeout(() => setPrices(value =>
      value.extended === extra ? { ...value, extended: undefined } : value), Math.max(0, remaining + 1));
    return () => window.clearTimeout(timer);
  }, [extra]);

  useEffect(() => {
    if (!enabled) return;
    const request = new AbortController();
    let pending: Promise<QuoteCheck> | undefined;
    let timer: number | undefined;
    // Timer, online and manual checks can overlap. Keep a single request in flight per instrument.
    function check(): Promise<QuoteCheck> {
      if (document.hidden || request.signal.aborted) return Promise.resolve('failed');
      if (!pending) {
        pending = readQuote(instrumentId, AbortSignal.any([request.signal, AbortSignal.timeout(12_000)]), !!extended)
          .then((next): QuoteCheck => {
            if (request.signal.aborted) return 'failed';
            if (!next || !newerQuote(null, next) || !inQuoteSession(next, lastClose, extended)) return 'empty';
            remember(next, true);
            if (extended && next?.session === extended && !isDelayed(next)
                && Date.now() - Date.parse(next.asOf) >= quoteLifetime - 30_000) {
              // Check once more before the minute expires instead of flashing a fallback price.
              window.clearTimeout(timer);
              timer = window.setTimeout(refresh, pollInterval);
            }
            if (extended ? next.session !== extended : !lastClose && isDelayed(next)) return 'empty';
            return 'received';
          }).catch((): QuoteCheck => 'failed').finally(() => { pending = undefined; });
      }
      return pending;
    }
    function refresh() {
      window.clearTimeout(timer);
      // Closed markets get one lookup, plus a short reconciliation window right at the close.
      const recentClose = lastClose && Date.now() - Date.parse(lastClose) < 120_000;
      if (!lastClose || recentClose || extended) timer = window.setTimeout(refresh, lastClose ? 30_000 : pollInterval);
      // The same query provides comparison prices and a fallback during thin extended trading.
      if (extended || !streamFresh()) void check();
    }
    query.current = check;
    void refresh();
    window.addEventListener('online', refresh);
    return () => {
      window.removeEventListener('online', refresh);
      query.current = undefined;
      request.abort();
      window.clearTimeout(timer);
    };
  }, [enabled, instrumentId, lastClose, extended]);

  const latest = enabled && prices.id === instrumentId
    ? [extra, prices.regular].find(item => item && inQuoteSession(item.data, lastClose, extended)) : undefined;
  // Age the shared reading even when a socket stays open but sends no more trades.
  // Regular closing prints remain valid until the next session. Extended prints expire above.
  const asOf = !lastClose ? latest?.data.asOf : undefined;
  const [, refreshAge] = useState(0);
  useEffect(() => {
    if (!asOf) return;
    const remaining = Date.parse(asOf) + quoteLifetime - Date.now();
    if (remaining < 0) return;
    const timer = window.setTimeout(() => refreshAge(n => n + 1), remaining + 1);
    return () => window.clearTimeout(timer);
  }, [asOf]);
  const delayed = !!(latest && !lastClose && isDelayed(latest.data));
  return { data: latest?.data ?? null, status: live.status, polled: !!latest?.polled, delayed, retry };
}

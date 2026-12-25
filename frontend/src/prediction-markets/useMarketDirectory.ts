import { useEffect, useRef, useState } from 'react';
import { useLoaderData, useLocation, useNavigationType } from 'react-router';
import { usePageRefresh } from '../shared/pageRefresh';
import { readMarketList, type loadMarketList } from './api';
import type { MarketDirectory } from './contract';

// Retain one expanded list for a short trip to a detail page. Never reuse it for another history entry.
let saved: { key: string; data: MarketDirectory; expires: number } | undefined;

export function useMarketDirectory(params: URLSearchParams) {
  const loader = useLoaderData<typeof loadMarketList>();
  const { key } = useLocation();
  const action = useNavigationType();
  const [restored] = useState(() => action === 'POP' && saved?.key === key && saved.expires > Date.now()
    && saved.data.provider === loader.provider ? { loader, data: saved.data } : null);
  const initial = restored?.loader === loader ? restored.data : loader;
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<'failed' | 'expired' | null>(null);
  const active = useRef<AbortController | null>(null);
  // A fresh first page can shift all subsequent cursors. Keep an expanded list stable until explicit refresh.
  const refresh = usePageRefresh(initial, (_, signal) => readMarketList(params, signal),
    data => loading ? 0 : data.pages > 1 ? null : 60_000);
  const directory = refresh.data;
  useEffect(() => {
    setError(null);
    setLoading(false);
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [directory]);
  useEffect(() => {
    if (directory.pages > 1) saved = { key, data: directory, expires: Date.now() + 60_000 };
    else if (saved?.key === key) saved = undefined;
  }, [key, directory]);

  async function loadMore() {
    const cursor = directory.nextCursor;
    if (!cursor || active.current || refresh.paused || refresh.retrying) return;
    const request = new AbortController();
    active.current = request;
    setLoading(true);
    setError(null);
    try {
      const page = await readMarketList(params, AbortSignal.any([request.signal, AbortSignal.timeout(15_000)]), cursor);
      if (request.signal.aborted) return;
      if (page.provider !== directory.provider || page.nextCursor === cursor) throw new Response(null, { status: 400 });
      const unique = new Map(directory.markets.map(market => [market.conditionId, market]));
      for (const market of page.markets) if (!unique.has(market.conditionId)) unique.set(market.conditionId, market);
      refresh.update(() => ({ ...page, markets: [...unique.values()], pages: directory.pages + 1 }));
    } catch (cause) {
      if (!request.signal.aborted) setError(cause instanceof Response && cause.status === 400 ? 'expired' : 'failed');
    } finally {
      if (active.current === request) {
        active.current = null;
        setLoading(false);
      }
    }
  }

  return { refresh, directory, loading, error, loadMore };
}

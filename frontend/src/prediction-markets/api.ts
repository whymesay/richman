import type { LoaderFunctionArgs } from 'react-router';
import { marketApiPath, selectedTopic } from './contract';
import type { HistoryInterval, ListedMarket, MarketDetail, MarketHistory } from './contract';

async function fetchMarketData<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' }, signal });
  if (!response.ok) {
    throw new Response(null, { status: response.status });
  }

  return await response.json() as T;
}

export function loadMarketList({ request }: LoaderFunctionArgs) {
  const topic = selectedTopic(new URL(request.url).searchParams);
  const scope = topic === 'all' ? '' : '?' + new URLSearchParams({ topic });
  return fetchMarketData<ListedMarket[]>(marketApiPath + scope, request.signal);
}

export function readMarketDetail(conditionId: string, signal: AbortSignal) {
  return fetchMarketData<MarketDetail>(`${marketApiPath}/${encodeURIComponent(conditionId)}`, signal);
}

export function readMarketHistory(conditionId: string, outcome: number, interval: HistoryInterval, signal: AbortSignal) {
  const query = new URLSearchParams({ outcome: String(outcome), interval });
  return fetchMarketData<MarketHistory>(`${marketApiPath}/${encodeURIComponent(conditionId)}/history?${query}`, signal);
}

export function loadMarketDetail({ params, request }: LoaderFunctionArgs) {
  if (!params.conditionId) {
    throw new Response(null, { status: 404 });
  }

  return readMarketDetail(params.conditionId, request.signal);
}

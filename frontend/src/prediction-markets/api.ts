import type { LoaderFunctionArgs } from 'react-router';
import { matchesMarket } from './quoteState';
import { marketApiPath, selectedTopic } from './contract';
import type { HistoryInterval, ListedMarket, MarketDetail, MarketHistory } from './contract';

async function fetchMarketData<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' }, signal, cache: 'no-store' });
  if (!response.ok) {
    throw new Response(null, { status: response.status });
  }

  return await response.json() as T;
}

export function loadMarketList({ request }: LoaderFunctionArgs) {
  return readMarketList(new URL(request.url).searchParams, request.signal);
}

export function readMarketList(params: URLSearchParams, signal: AbortSignal) {
  const topic = selectedTopic(params);
  const scope = topic === 'all' ? '' : '?' + new URLSearchParams({ topic });
  return fetchMarketData<ListedMarket[]>(marketApiPath + scope, signal);
}

export async function readMarketDetail(conditionId: string, signal: AbortSignal) {
  const detail = await fetchMarketData<MarketDetail>(`${marketApiPath}/${encodeURIComponent(conditionId)}`, signal);
  if (!matchesMarket(detail, conditionId)) throw new Response(null, { status: 502 });
  return detail;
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

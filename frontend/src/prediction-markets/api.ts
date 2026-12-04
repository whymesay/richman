import type { LoaderFunctionArgs } from 'react-router';
import { marketApiPath } from './contract';
import type { MarketDetail, MarketSummary } from './contract';

async function fetchMarketData<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' }, signal });
  if (!response.ok) {
    throw new Response(null, { status: response.status });
  }

  return await response.json() as T;
}

export function loadMarketList({ request }: LoaderFunctionArgs) {
  return fetchMarketData<MarketSummary[]>(marketApiPath, request.signal);
}

export function readMarketDetail(conditionId: string, signal: AbortSignal) {
  return fetchMarketData<MarketDetail>(`${marketApiPath}/${encodeURIComponent(conditionId)}`, signal);
}

export function loadMarketDetail({ params, request }: LoaderFunctionArgs) {
  if (!params.conditionId) {
    throw new Response(null, { status: 404 });
  }

  return readMarketDetail(params.conditionId, request.signal);
}

import type { ScreenerRow } from '../research/contract';
import type { LoaderFunctionArgs } from 'react-router';
import { cryptoPath, instrumentsApiPath } from './contract';
import type { Brief, DirectoryResults, Instrument, IntradaySeries, LatestQuote, MarketBoard, Overview } from './contract';

export interface InstrumentDetail {
  overview: Overview;
}

async function fetchJson<T>(path: string, options: RequestInit): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set('Accept', 'application/json');
  const response = await fetch(path, { ...options, headers });
  if (!response.ok) throw new Response(null, { status: response.status });
  return response.json();
}

export function readInstruments(signal: AbortSignal) {
  return fetchJson<Instrument[]>(instrumentsApiPath, { signal });
}

export function loadInstruments({ request }: LoaderFunctionArgs) {
  return readInstruments(request.signal);
}

export async function readMarketBoard(assetClass: MarketBoard['assetClass'], signal: AbortSignal) {
  const data = await fetchJson<MarketBoard>(instrumentsApiPath + '/board?' + new URLSearchParams({ assetClass }),
    { signal, cache: 'no-store' });
  if (data.assetClass !== assetClass || data.rows.some(row => row.assetClass !== assetClass) ||
      new Set(data.rows.map(row => row.instrumentId)).size !== data.rows.length) throw new Response(null, { status: 502 });
  return data;
}

export function loadMarketBoard({ request }: LoaderFunctionArgs) {
  return readMarketBoard(new URL(request.url).pathname.startsWith(cryptoPath) ? 'crypto' : 'equity', request.signal);
}

export async function readDailyPrices(item: ScreenerRow, signal: AbortSignal) {
  const row = await fetchJson<ScreenerRow | null>(
    `${instrumentsApiPath}/${encodeURIComponent(item.instrumentId)}/daily`, { signal, cache: 'no-store' },
  );
  if (!row || row.instrumentId !== item.instrumentId || row.assetClass !== item.assetClass ||
      row.symbol !== item.symbol || row.currency !== item.currency || !row.source || row.source === 'demo' ||
      !row.sessionDate || row.sessionDate !== row.closeHistory.at(-1)?.sessionDate) return null;
  return row;
}

export function searchDirectory(q: string, signal: AbortSignal) {
  return fetchJson<DirectoryResults>(instrumentsApiPath + '/directory?' + new URLSearchParams({ q }), { signal });
}

export function addDirectoryInstrument(item: Instrument, signal: AbortSignal) {
  return fetchJson<Instrument>(instrumentsApiPath + '/directory', {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ instrumentId: item.id, name: item.name }),
  });
}

export function instrumentLivePath(instrumentId: string) {
  return `/api/v1/live/instruments/${encodeURIComponent(instrumentId)}`;
}

export function readIntraday(instrumentId: string, signal: AbortSignal) {
  return fetchJson<IntradaySeries | null>(
    `${instrumentsApiPath}/${encodeURIComponent(instrumentId)}/intraday`,
    { signal, cache: 'no-store' },
  );
}

export function readQuote(instrumentId: string, signal: AbortSignal, extended = false) {
  return fetchJson<LatestQuote | null>(
    `${instrumentsApiPath}/${encodeURIComponent(instrumentId)}/quote${extended ? '?extended=true' : ''}`,
    { signal, cache: 'no-store' },
  );
}

export async function readStockDetail(id: string, signal: AbortSignal): Promise<InstrumentDetail> {
  const path = `${instrumentsApiPath}/${encodeURIComponent(id)}`;
  const overview = await fetchJson<Overview>(`${path}/overview`, { signal, cache: 'no-store' });
  if (overview.instrument.id !== id) throw new Response(null, { status: 502 });
  return { overview };
}

export function loadOverview({ params, request }: LoaderFunctionArgs) {
  if (!params.instrumentId) throw new Response(null, { status: 404 });
  return readStockDetail(params.instrumentId, request.signal);
}

export function generateBrief(instrumentId: string, snapshotId: string, signal: AbortSignal) {
  return fetchJson<Brief>(`${instrumentsApiPath}/${encodeURIComponent(instrumentId)}/brief`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ snapshotId }),
    signal,
  });
}

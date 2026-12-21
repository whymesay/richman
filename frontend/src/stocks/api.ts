import type { LoaderFunctionArgs } from 'react-router';
import { instrumentsApiPath } from './contract';
import type { Brief, DirectoryResults, Instrument, LatestQuote, Overview } from './contract';

export interface InstrumentDetail {
  overview: Overview;
  latestQuote: Promise<LatestQuote | null> | null;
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

export function readQuote(instrumentId: string, signal: AbortSignal) {
  return fetchJson<LatestQuote | null>(
    `${instrumentsApiPath}/${encodeURIComponent(instrumentId)}/quote`,
    { signal, cache: 'no-store' },
  );
}

export async function loadOverview({ params, request }: LoaderFunctionArgs): Promise<InstrumentDetail> {
  if (!params.instrumentId) throw new Response(null, { status: 404 });
  const path = `${instrumentsApiPath}/${encodeURIComponent(params.instrumentId)}`;
  const latestQuote = params.instrumentId.startsWith('CRYPTO:') ? null
    : readQuote(params.instrumentId, request.signal).catch(() => null);
  const overview = await fetchJson<Overview>(`${path}/overview`, { signal: request.signal });
  return { overview, latestQuote };
}

export function generateBrief(instrumentId: string, snapshotId: string, signal: AbortSignal) {
  return fetchJson<Brief>(`${instrumentsApiPath}/${encodeURIComponent(instrumentId)}/brief`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ snapshotId }),
    signal,
  });
}

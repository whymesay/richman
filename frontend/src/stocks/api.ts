import type { LoaderFunctionArgs } from 'react-router';
import { instrumentsApiPath } from './contract';
import type { Brief, Instrument, Overview } from './contract';

async function fetchJson<T>(path: string, options: RequestInit): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set('Accept', 'application/json');
  const response = await fetch(path, { ...options, headers });
  if (!response.ok) throw new Response(null, { status: response.status });
  return response.json();
}

export function loadInstruments({ request }: LoaderFunctionArgs) {
  return fetchJson<Instrument[]>(instrumentsApiPath, { signal: request.signal });
}

export function loadOverview({ params, request }: LoaderFunctionArgs) {
  if (!params.instrumentId) throw new Response(null, { status: 404 });
  const instrumentId = encodeURIComponent(params.instrumentId);
  return fetchJson<Overview>(`${instrumentsApiPath}/${instrumentId}/overview`, { signal: request.signal });
}

export function generateBrief(instrumentId: string, snapshotId: string, signal: AbortSignal) {
  return fetchJson<Brief>(`${instrumentsApiPath}/${encodeURIComponent(instrumentId)}/brief`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ snapshotId }),
    signal,
  });
}

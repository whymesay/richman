import type { LoaderFunctionArgs } from 'react-router';
import { marketApiPath } from '../../prediction-markets/contract';
import type { MarketSummary } from '../../prediction-markets/contract';
import { loadInstruments } from '../../stocks/api';
import { readResearch, writeResearch } from '../api';
import type { ResearchReadOptions } from '../api';
import type { AlertCenter, AlertDraft, AlertRule } from './contract';

export function readAlerts(options?: ResearchReadOptions, cursor?: string | null) {
  return readResearch<AlertCenter>(cursor ? `/alerts?${new URLSearchParams({ cursor })}` : '/alerts', options);
}

export async function loadAlerts(args: LoaderFunctionArgs) {
  const query = new URL(args.request.url).searchParams;
  const [center, instruments] = await Promise.all([
    readAlerts(args.request, query.get('cursor')), loadInstruments(args),
  ]);
  return { center, instruments };
}

export const createAlert = (draft: AlertDraft) => writeResearch<AlertRule>('/alerts', draft);
export const setAlertEnabled = (id: string, enabled: boolean) =>
  writeResearch<AlertRule>(`/alerts/${encodeURIComponent(id)}`, { enabled }, 'PATCH');
export const deleteAlert = (id: string) => writeResearch<void>(`/alerts/${encodeURIComponent(id)}`, undefined, 'DELETE');
export const runAlertCheck = () => writeResearch('/run', { period: 'intraday' });

export async function readAlertMarkets(signal: AbortSignal): Promise<MarketSummary[]> {
  const response = await fetch(marketApiPath, { signal, headers: { Accept: 'application/json' } });
  if (!response.ok) throw new Response(null, { status: response.status });
  return response.json();
}

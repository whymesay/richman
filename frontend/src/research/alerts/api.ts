import type { LoaderFunctionArgs } from 'react-router';
import { marketApiPath } from '../../prediction-markets/contract';
import type { MarketSummary } from '../../prediction-markets/contract';
import { loadInstruments } from '../../stocks/api';
import { readResearch, withQuoteMode, writeResearch } from '../api';
import type { ResearchReadOptions } from '../api';
import type { AlertCenter, AlertDraft, AlertRule, QuoteCheck } from './contract';

export function readAlerts(options?: ResearchReadOptions, cursor?: string | null) {
  return readResearch<AlertCenter>(cursor ? `/alerts?${new URLSearchParams({ cursor })}` : '/alerts', options);
}

export function loadAlerts(args: LoaderFunctionArgs) {
  const query = new URL(args.request.url).searchParams;
  return withQuoteMode(Promise.all([
    readAlerts(args.request, query.get('cursor')), loadInstruments(args),
  ]), args.request.signal);
}

export const readLatestAlertId = (signal: AbortSignal) => readResearch<string | null>('/alerts/latest', { signal, cache: 'no-store' });
export const createAlert = (draft: AlertDraft) => writeResearch<AlertRule>('/alerts', draft);
export const setAlertEnabled = (id: string, enabled: boolean) =>
  writeResearch<AlertRule>(`/alerts/${encodeURIComponent(id)}`, { enabled }, 'PATCH');
export const deleteAlert = (id: string) => writeResearch<void>(`/alerts/${encodeURIComponent(id)}`, undefined, 'DELETE');
export const checkQuotes = () => writeResearch<QuoteCheck>('/alerts/check-quotes', undefined, 'POST', undefined, true);
export const runAlertCheck = () => writeResearch('/run', { period: 'intraday' });

export async function readAlertMarkets(signal: AbortSignal): Promise<MarketSummary[]> {
  const response = await fetch(marketApiPath, { signal, headers: { Accept: 'application/json' } });
  if (!response.ok) throw new Response(null, { status: response.status });
  return response.json();
}

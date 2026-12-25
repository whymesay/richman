import type { LoaderFunctionArgs } from 'react-router';
import { marketApiPath } from '../../prediction-markets/contract';
import type { MarketSummary } from '../../prediction-markets/contract';
import { loadInstruments } from '../../stocks/api';
import { readResearch, withQuoteMode, writeResearch } from '../api';
import type { ResearchReadOptions } from '../api';
import type { AlertCenter, AlertDraft, AlertRule, DeviceRegistration, MarketPushConfig, QuoteCheck } from './contract';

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
export const createAlert = (draft: AlertDraft, signal?: AbortSignal) => writeResearch<AlertRule>('/alerts', draft, 'POST', signal);
export const setAlertEnabled = (id: string, enabled: boolean) =>
  writeResearch<AlertRule>(`/alerts/${encodeURIComponent(id)}`, { enabled }, 'PATCH');
export const deleteAlert = (id: string) => writeResearch<void>(`/alerts/${encodeURIComponent(id)}`, undefined, 'DELETE');
export const checkMarkets = () => writeResearch<QuoteCheck>('/alerts/check-markets', undefined, 'POST', undefined, true);
export const checkQuotes = () => writeResearch<QuoteCheck>('/alerts/check-quotes', undefined, 'POST', undefined, true);
export const runAlertCheck = () => writeResearch('/run', { period: 'intraday' });

export async function readAlertMarkets(signal: AbortSignal): Promise<MarketSummary[]> {
  const response = await fetch(marketApiPath, { signal, headers: { Accept: 'application/json' } });
  if (!response.ok) throw new Response(null, { status: response.status });
  return response.json();
}

const pushPath = '/alerts/market-push';
export const readMarketPush = (signal: AbortSignal) =>
  readResearch<MarketPushConfig>(pushPath, { signal, cache: 'no-store' });
export function marketDevice(subscription: PushSubscription, action: 'status' | 'enable' | 'disable', signal: AbortSignal) {
  const method = { status: 'POST', enable: 'PUT', disable: 'DELETE' }[action];
  return writeResearch<DeviceRegistration>(pushPath + (action === 'status' ? '/status' : ''), subscription.toJSON(), method, signal, true);
}
export const testMarketPush = (subscription: PushSubscription, signal: AbortSignal) =>
  writeResearch<{ sent: number; removed: number }>(pushPath + '/test', subscription.toJSON(), 'POST', signal, true);

import type { LoaderFunctionArgs } from 'react-router';
import { readPreference } from '../../shared/preferences';
import { readResearch, writeResearch } from '../api';
import { currencyNames } from './contract';
import type { BalanceEdit, Currency, WealthOverview, WealthSnapshot } from './contract';

export const wealthCurrencyKey = 'richman.wealth.currency';

export function readWealth(signal: AbortSignal, query?: string | null) {
  const selected = query ?? readPreference(wealthCurrencyKey);
  const currency = selected && Object.hasOwn(currencyNames, selected) ? selected : 'CNY';
  return readResearch<WealthOverview>(`/wealth?${new URLSearchParams({ currency })}`, {
    signal, cache: 'no-store',
  });
}

export function loadWealth({ request }: LoaderFunctionArgs) {
  return readWealth(request.signal, new URL(request.url).searchParams.get('currency'));
}

export const saveBalance = (edit: BalanceEdit, id?: string) => id
  ? writeResearch<void>(`/wealth/balances/${encodeURIComponent(id)}`, edit, 'PUT')
  : writeResearch<void>('/wealth/balances', edit);

export const removeBalance = (id: string, revision: number) =>
  writeResearch<void>(`/wealth/balances/${encodeURIComponent(id)}?revision=${revision}`, undefined, 'DELETE');

export const saveValuation = (currency: Currency, version: string) =>
  writeResearch<WealthSnapshot>('/wealth/snapshots', { currency, version });

export const readValuation = (id: string, signal: AbortSignal) =>
  readResearch<WealthSnapshot>(`/wealth/snapshots/${encodeURIComponent(id)}`, { signal, cache: 'no-store' });

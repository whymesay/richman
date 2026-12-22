import type { LoaderFunctionArgs } from 'react-router';
import { readPreference } from '../../shared/preferences';
import { readResearch, writeResearch } from '../api';
import { currencyNames } from '../wealth/contract';
import type { Currency } from '../wealth/contract';
import type { CashflowOverview, CashflowPreview, CashflowSummary, BudgetEdit, EntryFields } from './contract';

export const currencyKey = 'richman.cashflow.currency';

export function localDay(now = new Date()) {
  return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-');
}

function currencyChoice(query?: string | null): Currency {
  const selected = query ?? readPreference(currencyKey);
  return selected && Object.hasOwn(currencyNames, selected) ? selected as Currency : 'CNY';
}

export function readCashflowSummary(signal: AbortSignal) {
  const query = new URLSearchParams({ month: localDay().slice(0, 7), currency: currencyChoice() });
  return readResearch<CashflowSummary>(`/cashflow/summary?${query}`, { signal, cache: 'no-store' });
}

export function loadCashflow({ request }: LoaderFunctionArgs) {
  return readCashflow(new URL(request.url).searchParams, request.signal);
}

export function readCashflow(params: URLSearchParams, signal: AbortSignal) {
  const currency = currencyChoice(params.get('currency'));
  const value = params.get('month') ?? '';
  const month = /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(value) ? value : localDay().slice(0, 7);
  const query = new URLSearchParams({ month, currency });
  return readResearch<CashflowOverview>(`/cashflow?${query}`, { signal, cache: 'no-store' });
}

export const saveBudget = (edit: BudgetEdit) => writeResearch<void>('/cashflow/budget', edit, 'PUT');
export const saveEntry = (edit: EntryFields & { revision: number }, id?: string) => id
  ? writeResearch<void>(`/cashflow/entries/${encodeURIComponent(id)}`, edit, 'PUT')
  : writeResearch<void>('/cashflow/entries', edit);
export const removeEntry = (id: string, revision: number) =>
  writeResearch<void>(`/cashflow/entries/${encodeURIComponent(id)}?revision=${revision}`, undefined, 'DELETE');
export const previewSheet = (csv: string, signal: AbortSignal) =>
  writeResearch<CashflowPreview>('/cashflow/import/preview', { csv }, 'POST', signal);
export const importSheet = (csv: string, revision: number, includeDuplicates: boolean, signal: AbortSignal) =>
  writeResearch<void>('/cashflow/import', { csv, revision, includeDuplicates }, 'POST', signal);

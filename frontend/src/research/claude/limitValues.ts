import type { ArchiveLimits, ClaudeBudget, ResearchPreview } from './contract';

export const fields = {
  dailyRequests: ['每日数据请求', 1000],
  monthlyRequests: ['每月数据请求', 31000],
  callMicros: ['单次模型上限（美元）', 10],
  dailyMicros: ['每日模型预算（美元）', 10],
  monthlyMicros: ['每月模型预算（美元）', 310],
} as const;
export type Field = keyof ArchiveLimits;
export const keys = Object.keys(fields) as Field[];
export const money = (key: Field) => key.endsWith('Micros');

export function asInput(key: Field, value: number | null) {
  return value === null ? '' : String(value / (money(key) ? 1e6 : 1));
}

// Parse decimal text into integer microdollars. Never round up a spending limit.
export function asLimit(key: Field, input: string) {
  const raw = input.trim();
  if (!raw) return null;
  if (!money(key)) return /^[0-9]{1,5}$/.test(raw) && Number(raw) <= fields[key][1] ? Number(raw) : NaN;
  if (!/^(?:[0-9]{1,3}(?:\.[0-9]{0,6})?|\.[0-9]{1,6})$/.test(raw)) return NaN;
  const [whole, fraction = ''] = raw.split('.');
  const micros = Number(whole) * 1e6 + Number(fraction.padEnd(6, '0'));
  return micros <= fields[key][1] * 1e6 ? micros : NaN;
}

export function effective(saved: number | null, server: number | null) {
  if (server === null) return saved;
  return saved === null ? server : Math.min(saved, server);
}

export const micros = (usd: number) => Math.round(usd * 1e6);

export function modelRoom(budget: ClaudeBudget, day: number | null, month: number | null, call = budget.callLimitUsd) {
  if (!budget.ledgerValid || budget.gatewayReachable === false || !budget.enabled || !budget.installed || !budget.configured
      || (month !== null && !budget.month)) return null;
  const available = Math.min(day === null ? Infinity : day - micros(budget.reservedUsd),
    month === null ? Infinity : month - micros(budget.month!.reservedUsd));
  if (available <= 0 || call === 0) return 0;
  if (call === null) return available === Infinity ? Infinity : null;
  return Math.floor(available / micros(call));
}

export function draftRoom(draft: ArchiveLimits, server: ArchiveLimits, budget: ClaudeBudget,
  usage: ResearchPreview['publicUsage']) {
  const limit = (key: Field) => effective(draft[key], server[key]);
  const day = limit('dailyMicros');
  const call = limit('callMicros');
  const requests = limit('dailyRequests');
  const monthly = limit('monthlyRequests');
  return {
    calls: modelRoom(budget, day, limit('monthlyMicros'),
      draft.callMicros === undefined ? budget.callLimitUsd : call === null ? null : call / 1e6),
    requests: requests === null || !usage.ledgerValid ? null : Math.max(0, Math.min(
      requests - usage.requestsToday - usage.pendingRequests,
      monthly === null ? Infinity : monthly - usage.requestsThisMonth - usage.pendingThisMonth)),
  };
}

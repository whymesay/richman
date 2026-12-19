import type { MonthlyLevel } from './contract';
import { ratioChange } from './ratioChange';

function nextMonth(value: string) {
  const first = new Date(value);
  first.setUTCMonth(first.getUTCMonth() + 1);
  return first.toISOString().slice(0, 10);
}

function usable(level: number | null): level is number {
  return level !== null && Number.isFinite(level) && level > 0;
}

function contiguous(rows: MonthlyLevel[]) {
  return rows.every((p, i) => /^\d{4}-(0[1-9]|1[012])-01$/.test(p.month)
    && (i === 0 || p.month === nextMonth(rows[i - 1].month)));
}

function growth(from: number | null, to: number | null) {
  return usable(from) && usable(to) ? (to / from - 1) * 100 : null;
}

// Match the four index levels by calendar month. Do not interpolate an
// observation or substitute an earlier reporting month if the end is missing.
export function cpiHistory(rows: MonthlyLevel[]) {
  if (!contiguous(rows)) return [];
  return rows.slice(13).map((end, index) => {
    const prior = rows[index + 12];
    const priorBase = rows[index];
    const base = rows[index + 1];
    const from = priorBase.cpi, to = base.cpi, before = prior.cpi, after = end.cpi;
    const impact = usable(from) && usable(to) && usable(before) && usable(after)
      ? ratioChange(before, after, from, to) : null;
    return { end, prior, priorBase, base, values: {
      currentPp: impact?.numeratorPp, basePp: impact?.denominatorPp, changePp: impact?.changePp,
      priorYoy: growth(from, before), yoy: growth(to, after),
      monthly: growth(before, after), priorMonthly: growth(from, to),
    } };
  }).reverse();
}

export function cpiScenario(rows: MonthlyLevel[], monthly: number) {
  if (rows.length < 13 || !Number.isFinite(monthly) || monthly <= -100) return null;
  const end = rows.at(-1)!, base = rows.at(-13)!, nextBase = rows.at(-12)!;
  if (!usable(end.cpi) || !usable(base.cpi) || !usable(nextBase.cpi)
    || !contiguous(rows.slice(-13))) return null;
  const nextIndex = end.cpi * (1 + monthly / 100);
  const yoy = (end.cpi / base.cpi - 1) * 100;
  const nextYoy = (nextIndex / nextBase.cpi - 1) * 100;
  const unchanged = (nextBase.cpi / base.cpi - 1) * 100;
  if (![nextIndex, yoy, nextYoy, unchanged].every(Number.isFinite)) return null;
  return {
    month: nextMonth(end.month).slice(0, 7), baseMonth: nextBase.month.slice(0, 7), baseIndex: nextBase.cpi,
    nextIndex, yoy, nextYoy, changePp: nextYoy - yoy, unchanged,
  };
}

type Paired = { month: string; cpi: number; unemployment: number };

function paired(p: MonthlyLevel): p is Paired {
  return usable(p.cpi) && p.unemployment !== null && Number.isFinite(p.unemployment)
    && p.unemployment >= 0 && p.unemployment <= 100;
}

// The hypothetical next month is compared to t and t-2, never t-3.
// A historical window uses the same four consecutive reference months.
export function jointMonths(rows: MonthlyLevel[], pricesUp: boolean, jobsRateUp: boolean) {
  if (rows.length < 3 || !contiguous(rows)) return null;
  function cutoffs(first: Paired, last: Paired) {
    return {
      cpi: (pricesUp ? Math.max : Math.min)(first.cpi, last.cpi),
      unemployment: (jobsRateUp ? Math.max : Math.min)(first.unemployment, last.unemployment),
    };
  }
  const windows = rows.slice(3).flatMap((_, index) => {
    const group = rows.slice(index, index + 4);
    if (!group.every(paired)) return [];
    const [base, , prior, end] = group;
    const limits = cutoffs(base, prior);
    const prices = pricesUp ? end.cpi > limits.cpi : end.cpi < limits.cpi;
    const rates = jobsRateUp ? end.unemployment > limits.unemployment : end.unemployment < limits.unemployment;
    return [{ base, prior, end, prices, rates }];
  }).reverse();
  const latest = rows.slice(-3);
  const next = latest.every(paired) ? {
    month: nextMonth(latest[2].month).slice(0, 7), base: latest[0], prior: latest[2],
    ...cutoffs(latest[0], latest[2]),
  } : null;
  return { next, windows, skipped: rows.length - 3 - windows.length };
}

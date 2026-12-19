import type { ResearchPreview } from './contract';

type Quote = Pick<NonNullable<ResearchPreview['rateHistory']>[number], 'twoYearPct' | 'tenYearPct'>;
const ticks = (pct: number) => Math.round(pct * 1e8);
const bp = 1e6;

// Compare changes in integer millionths of a basis point so equal moves stay equal.
export function curveTest(start: Quote, last: Quote, short: number, long: number) {
  if (![start.twoYearPct, start.tenYearPct, last.twoYearPct, last.tenYearPct].every(Number.isFinite)
      || ![short, long].every(Number.isSafeInteger)) return null;
  const observed = ticks(last.tenYearPct) - ticks(start.tenYearPct);
  const two = ticks(last.twoYearPct) - ticks(start.twoYearPct) + short * bp;
  const ten = observed + long * bp;
  return {
    two: two / bp, ten: ten / bp, spread: (ten - two) / bp,
    minLong: Math.floor((Math.max(0, two) - observed) / bp) + 1,
  };
}

export function discountedCash(rate: number, shockBp: number, years: number) {
  if (![rate, shockBp].every(Number.isFinite) || !Number.isInteger(years) || years <= 0) return null;
  const before = 1 + rate / 100;
  const after = before + shockBp / 10000;
  if (before <= 0 || after <= 0) return null;
  // Compare the same remaining term twice. No passage of time or coupon payments.
  const initial = 100 / before ** years;
  const stressed = 100 / after ** years;
  const change = (stressed / initial - 1) * 100;
  const offset = (initial / stressed - 1) * 100;
  if (![initial, stressed, change, offset].every(Number.isFinite)) return null;
  return { initial, stressed, change, offset };
}

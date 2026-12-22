import type { IntradayPoint, IntradaySeries } from './contract';

// Select elapsed time, never a fixed number of samples. A missing minute does
// not justify reaching farther into the past or drawing a synthetic endpoint.
export function sessionWindows(dates: string[], interval: number) {
  const choices = [{ minutes: 0, start: 0 }];
  if (dates.length < 3) return choices;
  const times = dates.map(Date.parse);
  for (const minutes of interval === 5 ? [240, 60] : [60, 30]) {
    const from = times.at(-1)! - minutes * 60_000;
    const start = times.findIndex(t => t >= from);
    if (start > choices.at(-1)!.start && start < times.length - 1) choices.push({ minutes, start });
  }
  return choices;
}

export interface Reversal {
  symbol: string;
  currency: string;
  index: number;
  before: IntradayPoint;
  current: IntradayPoint;
  after: IntradayPoint;
}

// A visual cross-check only. Use the instrument's own neighboring samples,
// even in a comparison where the other series may have different gaps.
export function rapidReversals(series: IntradaySeries, dates: string[], symbol: string, currency: string) {
  const visible = new Map(dates.map((stamp, index) => [Date.parse(stamp), index]));
  const result: Reversal[] = [];
  const limit = series.intervalMinutes * 2 * 60_000;
  const points = series.points;
  for (let i = 1; i < points.length - 1; i++) {
    const before = points[i - 1], current = points[i], after = points[i + 1];
    if (before.phase !== current.phase || after.phase !== current.phase) continue;
    const t = Date.parse(current.asOf);
    const index = visible.get(t);
    if (index === undefined || t - Date.parse(before.asOf) > limit || Date.parse(after.asOf) - t > limit) continue;
    if (Math.abs(current.price - before.price) >= before.price * .03 &&
        Math.abs(current.price - after.price) >= after.price * .03 &&
        Math.abs(after.price - before.price) <= before.price * .005) {
      result.push({ symbol, currency, index, before, current, after });
    }
  }
  return result;
}

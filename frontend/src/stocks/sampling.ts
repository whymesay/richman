import { confirmedSignal } from './closeWindow';
import type { DirectionReview, EquityDirection, Overview } from './contract';

export type SignalGroup = EquityDirection | 'all';

export function middle(values: number[]) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return (sorted[Math.floor((sorted.length - 1) / 2)] + sorted[Math.floor(sorted.length / 2)]) / 2;
}

// Shift the first eligible signal by 0..h-1 sessions, never condition the
// sample dates on their direction. Partitions overlap and must not be pooled.
export function reviewStarts(overview: Overview, review: DirectionReview, group: SignalGroup) {
  const { bars, outlook } = overview;
  const { horizon } = review;
  const signal = confirmedSignal(overview);
  const directions = outlook?.directionsByDate;
  if (!signal || !outlook || !directions || directions[signal.sessionDate] !== signal.direction ||
      ![5, 20].includes(horizon) || !Number.isInteger(outlook.sessions) || outlook.sessions > bars.length) return null;
  const first = bars.length - outlook.sessions + 49;
  const available = Math.min(horizon, bars.length - first - horizon);
  if (available < 2) return null;
  const starts = [];
  let base = 0;
  for (let offset = 0; offset < available; offset++) {
    const results = [], selected = [];
    for (let i = first + offset; i + horizon < bars.length; i += horizon) {
      const date = bars[i].sessionDate, direction = directions[date];
      if (!['bullish', 'bearish', 'neutral'].includes(direction)) return null;
      const entry = bars[i + 1], end = bars[i + horizon];
      if (!(entry.low <= entry.open && entry.open <= entry.high && entry.open > 0)) continue;
      const move = (end.close - entry.open) / entry.open * 100;
      if (!Number.isFinite(move) || end.close <= 0 || date >= entry.sessionDate || entry.sessionDate > end.sessionDate) return null;
      // The unshifted partition must reproduce every original server sample.
      // Withdraw this check on stale or incompatible snapshots.
      if (!offset) {
        const sample = review.samples[base++];
        if (!sample || sample.signalDate !== date || sample.direction !== direction ||
            sample.entryDate !== entry.sessionDate || sample.entryOpen !== entry.open ||
            sample.endDate !== end.sessionDate || sample.endClose !== end.close ||
            Math.abs(move - sample.returnPct) > 1e-8) return null;
      }
      results.push(move);
      if (group === 'all' || group === direction) selected.push({ date, entry, end, move });
    }
    starts.push({ offset, date: bars[first + offset].sessionDate, selected, baseline: middle(results),
      median: middle(selected.map(s => s.move)) });
  }
  if (base !== review.samples.length) return null;
  const values = starts.flatMap(s => s.median == null ? [] : [s.median]);
  if (values.length < 2) return null;
  const low = Math.min(...values), high = Math.max(...values);
  return { starts, low, high, mixed: low < 0 && high > 0, count: values.length };
}

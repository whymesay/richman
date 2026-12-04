import type { DailyBar } from './contract';

export const chartRanges = [
  { value: '1m', label: '近 1 月', months: 1 },
  { value: '3m', label: '近 3 月', months: 3 },
  { value: 'all', label: '全部', months: 0 },
] as const;

export type ChartRange = typeof chartRanges[number]['value'];
export type DailyView = { range: ChartRange; date?: string };

export function barsInRange(bars: DailyBar[], range: ChartRange) {
  const latest = bars.at(-1);
  const months = chartRanges.find(({ value }) => value === range)?.months;
  if (!latest || !months) return bars;

  const cutoff = new Date(`${latest.sessionDate}T00:00:00Z`);
  const day = cutoff.getUTCDate();
  // 若目标月份更短，取该月最后一天。
  cutoff.setUTCMonth(cutoff.getUTCMonth() - months + 1, 0);
  cutoff.setUTCDate(Math.min(day, cutoff.getUTCDate()));
  const start = cutoff.toISOString().slice(0, 10);
  return bars.filter(({ sessionDate }) => sessionDate >= start);
}

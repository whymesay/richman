import type { IntradaySeries, StockChart } from '../stocks/contract';
import type { ScreenerRow } from './contract';

export const comparisonLimit = 4;
export const periods = [5, 20, 60, 120, 251];

export function comparisonIds(value: string | null) {
  return [...new Set((value ?? '').split(',').filter(Boolean))];
}

export function comparisonPath(reportId: string, ids: string[], filters?: URLSearchParams) {
  const query = new URLSearchParams(filters);
  query.delete('chart');
  query.set('compare', ids.join(','));
  query.set('reportId', reportId);
  return `/screener/compare?${query}`;
}

export function sessionComparisonPath(ids: string[], chart: StockChart, filters?: URLSearchParams) {
  const query = new URLSearchParams(filters);
  query.delete('reportId');
  query.delete('prices');
  query.delete('range');
  query.set('compare', ids.join(','));
  query.set('chart', chart);
  return `/screener/compare?${query}`;
}

export function comparisonProblem(rows: ScreenerRow[]) {
  const missing = rows.filter((row) => row.closeHistory.length < 2);
  if (missing.length) return `${missing.map((row) => row.symbol).join('、')} 缺少连续日线`;
  if (new Set(rows.map((row) => row.source === 'demo')).size > 1) return '样例与真实行情不能一起对比';
  return null;
}

// The server has already trimmed each market to its uninterrupted, completed bars.
// Intersect dates before choosing a base so weekends never shift a series by a row.
export function compareCloses(rows: ScreenerRow[], period: number) {
  const histories = rows.map((row) => new Map(row.closeHistory.map((bar) => [bar.sessionDate, bar.close])));
  return alignPrices(rows, histories, period);
}

// Use end timestamps, including the day, never matching by array position or clock time alone.
export function compareSessions(rows: ScreenerRow[], sessions: Array<IntradaySeries | null>, phase: Exclude<StockChart, 'intraday'>) {
  if (rows.length < 2 || rows.length > comparisonLimit || rows.length !== sessions.length) return null;
  const histories = rows.map((row, index) => {
    const series = sessions[index];
    const prices = new Map<string, number>();
    if (!series || series.instrumentId !== row.instrumentId || series.source === 'demo') return prices;
    for (const point of series.points) {
      if (point.phase === (row.assetClass === 'crypto' ? 'utc' : phase)) {
        prices.set(new Date(point.asOf).toISOString(), point.price);
      }
    }
    return prices;
  });
  return alignPrices(rows, histories);
}

function alignPrices(rows: ScreenerRow[], histories: Map<string, number>[], period?: number) {
  if (rows.length < 2) return null;
  const common = [...histories[0].keys()].filter((day) => histories.every((history) => history.has(day)));
  if (common.length < 2) return null;
  const dates = period === undefined ? common : common.slice(-period - 1);
  const series = rows.map((row, index) => performanceLine(row, dates.map(date => histories[index].get(date)!)));
  return { dates, series, available: common.length - 1 };
}

function performanceLine(row: ScreenerRow, prices: number[]) {
  let peak = prices[0];
  let drawdown = 0;
  const changes = prices.map(price => {
    peak = Math.max(peak, price);
    drawdown = Math.min(drawdown, (price - peak) / peak * 100);
    return (price - prices[0]) / prices[0] * 100;
  });
  return { row, prices, changes, drawdown };
}

export type Comparison = NonNullable<ReturnType<typeof compareCloses>>;

export function comparisonWindow(full: Comparison, start: number): Comparison {
  if (start <= 0 || start >= full.dates.length - 1) return full;
  const dates = full.dates.slice(start);
  const series = full.series.map(line => performanceLine(line.row, line.prices.slice(start)));
  return { dates, series, available: dates.length - 1 };
}

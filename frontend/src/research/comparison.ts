import type { ScreenerRow } from './contract';

export const comparisonLimit = 4;
export const periods = [5, 20, 60];

export function comparisonIds(query: URLSearchParams) {
  return [...new Set((query.get('compare') ?? '').split(',').filter(Boolean))];
}

export function comparisonPath(reportId: string, ids: string[], filters?: URLSearchParams) {
  const query = new URLSearchParams(filters);
  query.set('compare', ids.join(','));
  query.set('reportId', reportId);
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
  const common = [...histories[0].keys()].filter((day) => histories.every((history) => history.has(day)));
  if (common.length < 2) return null;
  const dates = common.slice(-period - 1);
  const series = rows.map((row, index) => {
    const prices = dates.map((date) => histories[index].get(date)!);
    let peak = prices[0];
    let drawdown = 0;
    const changes = prices.map((price) => {
      peak = Math.max(peak, price);
      drawdown = Math.min(drawdown, (price - peak) / peak * 100);
      return (price - prices[0]) / prices[0] * 100;
    });
    return { row, prices, changes, drawdown };
  });
  return { dates, series, available: common.length - 1 };
}

export type Comparison = NonNullable<ReturnType<typeof compareCloses>>;

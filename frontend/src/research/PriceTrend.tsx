import type { ScreenerRow, Unit } from './contract';
import { signed } from './ui';
import './price-trend.css';

export function Movement({ value, unit }: { value: number | null; unit?: Unit }) {
  const direction = value === null || value === 0 ? undefined : value > 0 ? 'up' : 'down';
  return <span className="research-delta" data-direction={direction}>{signed(value, unit)}</span>;
}

export function CloseTrend({ row }: { row: ScreenerRow }) {
  if (row.return20Pct === null) return null;
  const closes = row.closeHistory.slice(-21).map(({ close }) => close);
  const bottom = Math.min(...closes);
  const span = Math.max(...closes) - bottom;
  const points = closes.map((price, i) => `${1 + i * 3.4},${span ? 18 - 16 * (price - bottom) / span : 10}`);
  return <svg className="screener-trend" viewBox="0 0 70 20" aria-hidden="true"
    data-direction={row.return20Pct === 0 ? undefined : row.return20Pct > 0 ? 'up' : 'down'}>
    <polyline points={points.join(' ')} stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" fill="none" />
  </svg>;
}

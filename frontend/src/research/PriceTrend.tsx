import { TrendLine } from '../shared/TrendLine';
import type { ScreenerRow, Unit } from './contract';
import { signed } from './numbers';
import './price-trend.css';

export function Movement({ value, unit }: { value: number | null; unit?: Unit }) {
  const direction = value === null || value === 0 ? undefined : value > 0 ? 'up' : 'down';
  return <span className="research-delta" data-direction={direction}>{signed(value, unit)}</span>;
}

export function CloseTrend({ row }: { row: ScreenerRow }) {
  if (row.return20Pct === null) return null;
  return <span className="screener-trend" aria-hidden="true"
    data-direction={row.return20Pct === 0 ? undefined : row.return20Pct > 0 ? 'up' : 'down'}>
    <TrendLine bars={row.closeHistory.slice(-21)} />
  </span>;
}

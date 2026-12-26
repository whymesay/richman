import { formatChange } from '../shared/price';
import type { Unit } from './contract';

const titleFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, minimumFractionDigits: 2 });

export function formatNumber(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : titleFormat.format(value);
}
export function signed(value: number | null, unit: Unit = 'percent') {
  if (value === null) return '—';
  if (unit === 'percent') return formatChange(value);
  const sign = value > 0 ? '+' : value < 0 ? '−' : '';
  return `${sign}${formatNumber(Math.abs(value))}${unit === 'pp' ? ' 个百分点' : ' 点'}`;
}

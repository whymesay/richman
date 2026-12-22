import { stockPath } from '../stocks/contract';
import type { Mark } from './contract';

export function markDestination(mark: Pick<Mark, 'category' | 'id'>): string | null {
  if (mark.category === 'equity' || mark.category === 'crypto') {
    return stockPath(mark.id.replace(/:intraday$/, ''));
  }
  if (mark.category === 'probability') {
    const conditionId = mark.id.split(':')[0];
    return conditionId.startsWith('0x') ? `/prediction-markets/${encodeURIComponent(conditionId)}` : '/prediction-markets';
  }
  if (mark.category === 'macro') return `/macro?${new URLSearchParams({ series: mark.id })}`;
  return null;
}

export function radarPath(reportId: string, signal?: string) {
  const query = new URLSearchParams({ reportId });
  if (signal) query.set('signal', signal);
  return `/radar?${query}`;
}

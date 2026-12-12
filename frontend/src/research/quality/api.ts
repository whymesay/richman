import type { LoaderFunctionArgs } from 'react-router';
import { readResearch } from '../api';
import type { QualityReport } from './contract';

export const windows = [1, 7, 30, 90];

export function loadQuality({ request }: LoaderFunctionArgs) {
  const value = Number(new URL(request.url).searchParams.get('days'));
  const days = windows.includes(value) ? value : 7;
  return readResearch<QualityReport>(`/quality?days=${days}`, { signal: request.signal, cache: 'no-store' });
}

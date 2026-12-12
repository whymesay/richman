import type { LoaderFunctionArgs } from 'react-router';
import { loadInstruments } from '../../stocks/api';
import { readResearch, writeResearch } from '../api';
import type { DailyDigest, WatchBoard } from './contract';

export async function loadWatchlist(args: LoaderFunctionArgs) {
  const [board, instruments] = await Promise.all([
    readResearch<WatchBoard>('/watchlist', args.request), loadInstruments(args),
  ]);
  return { board, instruments };
}

export const loadDaily = ({ request }: LoaderFunctionArgs) => readResearch<DailyDigest>('/daily', request);

export const unfollow = (id: string) => writeResearch<void>(`/settings/watchlist/${encodeURIComponent(id)}`, undefined, 'DELETE');
export const refreshReport = () => writeResearch('/run', { period: 'intraday' });

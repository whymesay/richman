import type { LoaderFunctionArgs } from 'react-router';
import { readInstruments } from '../../stocks/api';
import { withQuoteMode, readResearch, writeResearch } from '../api';
import type { DailyDigest, WatchBoard } from './contract';

export const readWatchlist = (signal: AbortSignal) =>
  readResearch<WatchBoard>('/watchlist', { signal, cache: 'no-store' });

export const loadWatchlist = ({ request }: LoaderFunctionArgs) => withQuoteMode(readWatchlistPage(request.signal), request.signal);

export async function readWatchlistPage(signal: AbortSignal) {
  const [board, instruments] = await Promise.all([readWatchlist(signal), readInstruments(signal)]);
  return { board, instruments };
}

export const readDaily = (signal: AbortSignal) => readResearch<DailyDigest>('/daily', { signal, cache: 'no-store' });
export const loadDaily = ({ request }: LoaderFunctionArgs) => readDaily(request.signal);

export const unfollow = (id: string) => writeResearch<void>(`/settings/watchlist/${encodeURIComponent(id)}`, undefined, 'DELETE');
export const refreshReport = () => writeResearch('/run', { period: 'intraday' });

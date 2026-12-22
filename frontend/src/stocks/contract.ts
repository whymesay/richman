import type { ArticleReference } from '../shared/newsArchive';
import type { ScreenerRow } from '../research/contract';

export const stocksPath = '/stocks';
export const cryptoPath = '/crypto';
export const instrumentsApiPath = '/api/v1/instruments';

export function directoryState({ pathname, search }: { pathname: string; search: string }) {
  if (pathname === stocksPath || pathname === cryptoPath) return { directory: pathname, filters: search, fromDirectory: true };
}

export interface Instrument {
  id: string;
  symbol: string;
  name: string;
  mic: string | null;
  currency: string;
  timezone: string;
  assetClass?: 'equity' | 'crypto';
  base?: string | null;
  quote?: string | null;
}

export interface DirectoryResults {
  source: 'nasdaq_trader' | 'none';
  asOf: string | null;
  matches: Instrument[];
}

export interface MarketBoard {
  assetClass: 'equity' | 'crypto';
  dataMode: 'demo' | 'live';
  watched: string[];
  freshnessCheckedAt: string;
  rows: ScreenerRow[];
}

export interface DailyBar {
  sessionDate: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number | null;
}

export interface DailyIndicators {
  sessionDate: string;
  dayChangePct: number | null;
  sma20: number | null;
  sma50: number | null;
  volumeAvg20: number | null;
  relativeVolume20: number | null;
  rsi14: number | null;
  atr14: number | null;
}

export type Metric = Exclude<keyof DailyIndicators, 'sessionDate'>;

export interface StockNews {
  id: string;
  title: string;
  publisher: string;
  url: string;
  publishedAt: string;
  providerSentiment?: 'positive' | 'negative' | 'neutral' | null;
}

export interface SourceMeta {
  source: string;
  fetchedAt: string | null;
  through: string | null;
  status: 'fresh' | 'stale' | 'empty' | 'unavailable';
  venue?: string | null;
}

export type ExtendedSession = 'premarket' | 'afterhours';

export interface RegularQuote {
  source: string;
  price: number;
  asOf: string;
  dayChangePct: number | null;
}

export interface LatestQuote extends RegularQuote {
  session?: ExtendedSession;
  kind?: 'minute' | 'trade' | 'snapshot';
  previousClose?: number | null;
  regularClose?: RegularQuote | null;
}

export interface IntradayPoint {
  asOf: string;
  price: number;
  phase: 'premarket' | 'regular' | 'afterhours' | 'utc';
}

export interface IntradaySeries {
  instrumentId: string;
  source: string;
  sessionDate: string;
  intervalMinutes: 1 | 5;
  previousClose: number | null;
  points: IntradayPoint[];
}

export type Evidence =
  | { id: string; kind: 'bar'; sessionDate: string }
  | { id: string; kind: 'indicator'; sessionDate: string; metric: Metric }
  | { id: string; kind: 'news'; newsId: string };

export interface Overview {
  instrument: Instrument;
  bars: DailyBar[];
  indicators: DailyIndicators[];
  news: StockNews[];
  archivedNews: Record<string, ArticleReference & { hasBody: boolean }>;
  marketMeta: SourceMeta;
  newsMeta: SourceMeta;
  snapshotId: string;
  evidence: Evidence[];
}

export interface BriefItem {
  text: string;
  evidenceIds: string[];
}

export interface Brief {
  observations: BriefItem[];
  risks: BriefItem[];
  nextChecks: BriefItem[];
  limitations: string[];
  snapshotId: string;
}

export type StockChart = 'intraday' | Exclude<IntradayPoint['phase'], 'utc'>;

export function chartParam(query: URLSearchParams): StockChart | undefined {
  const value = query.get('chart');
  return value === 'intraday' || value === 'premarket' || value === 'regular' || value === 'afterhours' ? value : undefined;
}

export function stockPath(instrumentId: string, chart?: StockChart) {
  const crypto = instrumentId.startsWith('CRYPTO:');
  const path = `${crypto ? cryptoPath : stocksPath}/${encodeURIComponent(instrumentId)}`;
  return chart ? path + '?chart=' + (crypto ? 'intraday' : chart) : path;
}

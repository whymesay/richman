export const stocksPath = '/stocks';
export const cryptoPath = '/crypto';
export const instrumentsApiPath = '/api/v1/instruments';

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

export interface LatestQuote {
  source: string;
  price: number;
  asOf: string;
  dayChangePct: number | null;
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

export function stockPath(instrumentId: string) {
  return `${instrumentId.startsWith('CRYPTO:') ? cryptoPath : stocksPath}/${encodeURIComponent(instrumentId)}`;
}

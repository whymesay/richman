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

export type EquityDirection = 'bullish' | 'bearish' | 'neutral';

export interface EquitySignal {
  direction: EquityDirection;
  previousDirection: EquityDirection | null;
  sessionDate: string;
  close: number;
  sma20: number;
  sma50: number;
  referenceDate: string;
  referenceClose: number;
  nextSession: string;
  nextBullAbove: number;
  nextBearBelow: number;
}

export interface DirectionSample {
  signalDate: string;
  direction: EquityDirection;
  entryDate: string;
  entryOpen: number;
  endDate: string;
  endClose: number;
  returnPct: number;
  lowPct: number;
  highPct: number;
  benchmarkReturnPct: number | null;
}

export interface DirectionReview {
  horizon: number;
  samples: DirectionSample[];
  medianPct: number | null;
  upCount: number;
  downCount: number;
}

export interface EquityOutlook {
  status: 'ready' | 'stale' | 'unavailable' | 'insufficient';
  sessions: number;
  signal: EquitySignal | null;
  directionsByDate: Record<string, EquityDirection>;
  return5Pct: number | null;
  cmf20: number | null;
  drawdown20Pct: number | null;
  relative: {
    benchmarkId: string;
    source: string;
    snapshotId: string;
    closeByDate: Record<string, number>;
    return20Pct: number;
    excess20Pp: number;
    beta60: number | null;
  } | null;
  reviews: DirectionReview[];
}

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
  outlook: EquityOutlook | null;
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

export type JudgmentHorizon = 5 | 20 | 60;
export type JudgmentIssue = 'prices' | 'stale' | 'shortHistory' | 'benchmark' | 'filing' |
  'oldFiling' | 'incomparable' | 'split' | 'earnings' | 'nonPositive' | 'peHistory';

export interface EarningsTerm {
  period: 'quarter' | 'annual' | 'ytd'; end: string; filed: string; reference: string;
  url: string | null; subtract: boolean; reportedEps: number | null; splitDivisor: number | null;
}

export interface Fundamentals {
  end: string; filed: string; available: string; reference: string; url: string | null;
  growthPct: number | null; marginChangePp: number | null; operatingChange: number | null;
  cashChange: number | null; eps: number | null; terms: EarningsTerm[]; priorUrls: string[];
}

export interface CompositeCall {
  sessionDate: string; close: number; direction: EquityDirection | null; issue: JudgmentIssue | null;
  trend: EquityDirection | null; strength: EquityDirection | null;
  operations: EquityDirection | null; valuation: EquityDirection | null;
  return20Pct: number | null; spy20Pct: number | null; sma20: number | null; sma50: number | null;
  financialDate: string | null; pe: number | null; peRankPct: number | null; peMedian: number | null; peDays: number;
}

export interface JudgmentOutcome {
  call: CompositeCall; entryDate: string; entryOpen: number; endDate: string; endClose: number;
  returnPct: number; spyReturnPct: number; lowPct: number; highPct: number; correct: boolean | null;
}

export interface HitRate {
  count: number; hits: number; ratePct: number | null; low95Pct: number | null; high95Pct: number | null;
}

export interface JudgmentSide extends HitRate {
  medianReturnPct: number | null; medianExcessPp: number | null;
  medianAdversePct: number | null; worstAdversePct: number | null;
}

export interface JudgmentHeadline {
  accuracy: HitRate; bullish: JudgmentSide; bearish: JudgmentSide; alwaysUp: HitRate;
}

export interface JudgmentAccuracy extends JudgmentHeadline {
  firstDate: string | null; lastDate: string | null; scheduled: number; skipped: Record<string, number>; neutral: number;
  annual: { year: number; bullish: number; bearish: number; hits: number; rises: number }[];
  flat: number;
  signalDays: number; daysAhead: number; daysBehind: number;
  unconfirmedBullish: HitRate; unconfirmedBearish: HitRate;
  upRecall: HitRate; downRecall: HitRate; balancedPct: number | null;
  relative: HitRate; trend: HitRate; trendFiltered: HitRate; trendKept: HitRate; added: HitRate;
  coveragePct: number | null; offsets: number; minOffsetPct: number | null; maxOffsetPct: number | null;
  offsetsAhead: number; minLeadPp: number | null; maxLeadPp: number | null;
}

export interface JudgmentValidation {
  horizon: JudgmentHorizon; boundary: string; full: JudgmentAccuracy; early: JudgmentAccuracy;
  recent: JudgmentAccuracy; crossing: number; samples: JudgmentOutcome[];
}

export interface DownsideExperiment {
  rule: 'downside-v2'; modelId: string; trainedThrough: string; sessionDate: string; horizon: 20;
  direction: EquityDirection; score: number; bullBelow: number; bearAbove: number;
  drivers: { name: string; effect: number }[];
}

export interface JudgmentRow {
  experiment: DownsideExperiment | null;
  residualVol63Pct: number | null;
  instrumentId: string; version: string; priceStart: string | null; fetchedAt: string | null;
  benchmarkThrough: string | null; syncedAt: string | null; current: CompositeCall | null;
  financials: Fundamentals | null; accuracy: JudgmentHeadline | null; recent: JudgmentHeadline | null;
}

export interface JudgmentScope {
  demo: boolean; readOnly: boolean; expected: string; checkedAt: string; rule: string; horizon: JudgmentHorizon;
  canUpdatePrices: boolean; secSyncIds: string[];
}

export interface JudgmentBook extends JudgmentScope {
  rows: JudgmentRow[]; accuracy: JudgmentAccuracy | null; recent: JudgmentAccuracy | null;
}

export interface JudgmentPage extends JudgmentScope {
  row: JudgmentRow; validation: JudgmentValidation | null; filings: Record<string, Fundamentals>;
  forward: ForwardReview | null;
  scenarios: JudgmentScenario[];
}

export interface JudgmentScenario {
  priceChangePct: number; epsChangePct: number; price: number; eps: number; pe: number; peRankPct: number;
  trend: EquityDirection; strength: EquityDirection; valuation: EquityDirection; direction: EquityDirection;
}

export interface FrozenCall {
  instrumentId: string; rule: string; version: string; recordedAt: string;
  call: CompositeCall; financials: Fundamentals; spyClose: number; experiment: DownsideExperiment | null;
}

export interface ForwardResult {
  saved: FrozenCall; entryDate: string; endDate: string;
  status: 'waiting' | 'missing' | 'revised' | 'complete';
  entryOpen: number | null; endClose: number | null; returnPct: number | null;
  spyReturnPct: number | null; correct: boolean | null; experimentCorrect: boolean | null;
}

export interface ForwardReview {
  state: 'open' | 'recorded' | 'unavailable' | 'readOnly' | 'closed';
  deadline: string | null;
  entries: ForwardResult[];
}

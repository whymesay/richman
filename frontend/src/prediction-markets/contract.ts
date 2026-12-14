export const marketListPath = '/prediction-markets';
export const marketApiPath = '/api/v1/prediction-markets';
const marketLiveApiPath = '/api/v1/live/prediction-markets';

export type TradingStatus = 'open' | 'closed' | 'unknown';
export type ResolutionStatus = 'pending' | 'disputed' | 'settled' | 'unavailable';
export type QuoteMethod = 'midpoint' | 'last_trade' | 'unavailable';
export type QuoteReason = 'one_sided' | 'invalid_book' | 'no_trade' | 'upstream_unavailable' | 'trading_closed' | 'no_asset';

export interface MarketSummary {
  conditionId: string;
  question: string;
  eventTitle: string | null;
  eventSlug: string | null;
  marketSlug: string | null;
  marketUrl: string | null;
  source: 'demo' | 'polymarket';
  marketEndUtc: string | null;
  tradingStatus: TradingStatus;
  outcomeLabels: [string, string];
}

export const marketTopics = { all: '高流动性', finance: '金融', economy: '宏观经济', crypto: '加密货币' };
export type MarketTopic = keyof typeof marketTopics;

export function selectedTopic(params: URLSearchParams): MarketTopic {
  const value = params.get('topic');
  return value && Object.hasOwn(marketTopics, value) ? value as MarketTopic : 'all';
}

export interface ListedMarket extends MarketSummary {
  preview: {
    updatedAt: string;
    outcomePrices: [number, number] | null;
    volume24h: number | null;
  } | null;
}

export type HistoryInterval = '1d' | '1w' | '1m';

export interface MarketHistory {
  conditionId: string;
  assetId: string;
  label: string;
  interval: HistoryInterval;
  points: { observedAt: string; price: number; resolutionSeconds: number }[];
}

export interface OutcomeQuote {
  label: string;
  assetId: string | null;
  method?: QuoteMethod;
  price?: number | null;
  impliedProbability?: number | null;
  spread?: number | null;
  asOf?: string | null;
  bookAt?: string | null;
  tradeAt?: string | null;
  reason?: QuoteReason | null;
}

export interface LiveOutcomeQuote extends OutcomeQuote {
  bestBid: number | null;
  bestAsk: number | null;
  lastTradePrice: number | null;
}

export type MarketLiveMessage =
  | { type: 'quotes'; outcomes: LiveOutcomeQuote[] }
  | { type: 'resolved'; winningOutcome: string | null; resolvedAt: string | null };

interface OutcomePayout {
  label: string;
  fraction: number;
}

interface SettlementResult {
  payouts: [OutcomePayout, OutcomePayout] | null;
  winningOutcome: string | null;
  resolvedAt: string | null;
}

export interface MarketDetail extends MarketSummary {
  rulesText: string | null;
  clarifications: string[] | null;
  resolutionSourceName: string | null;
  resolutionSourceUrls: string[];
  resolutionStatus: ResolutionStatus;
  settlementResult: SettlementResult | null;
  outcomes: [OutcomeQuote, OutcomeQuote];
}

export function marketDetailPath(conditionId: string) {
  return `${marketListPath}/${encodeURIComponent(conditionId)}`;
}

export function marketLivePath(conditionId: string) {
  return `${marketLiveApiPath}/${encodeURIComponent(conditionId)}`;
}

export function canTrackMarket(market: MarketDetail) {
  return market.tradingStatus === 'open' && market.resolutionStatus !== 'settled' &&
    (market.marketEndUtc === null || Date.parse(market.marketEndUtc) > Date.now());
}

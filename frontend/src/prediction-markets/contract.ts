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

export const marketTopics = {
  all: '全部市场', finance: '金融', economy: '宏观经济', crypto: '加密货币', politics: '政治',
  geopolitics: '地缘政治', tech: '科技', sports: '体育', weather: '天气', science: '科学',
};
export const sortLabels = {
  default: '默认顺序', volume: '24 小时成交量', total: '累计成交量', liquidity: '流动性最高', soon: '即将结束',
  newest: '最新上线', rising: '24 小时涨幅', falling: '24 小时跌幅', balanced: '接近 50%',
};
export type Order = keyof typeof sortLabels;
export function selectedOrder(params: URLSearchParams): Order {
  const value = params.get('sort');
  if (!value || !Object.hasOwn(sortLabels, value)) return 'default';
  if (params.get('status') === 'closed' && value !== 'total') return 'default';
  if ((params.has('search') || params.has('event')) && value === 'newest') return 'default';
  return value as Order;
}
export type MarketTopic = keyof typeof marketTopics;

export function selectedTopic(params: URLSearchParams): MarketTopic {
  const value = params.get('topic');
  return value && Object.hasOwn(marketTopics, value) ? value as MarketTopic : 'all';
}

export interface ListedMarket extends MarketSummary {
  totalVolume: number | null;
  preview: {
    updatedAt: string;
    outcomePrices: [number, number] | null;
    volume24h: number | null;
    liquidity: number | null;
    priceChange24h: number | null;
  } | null;
}

export interface MarketDirectory {
  markets: ListedMarket[];
  provider: 'polymarket' | 'skewtape' | 'demo';
  nextCursor: string | null;
  pages: number;
  missing?: number;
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
  bestBid?: number | null;
  bestAsk?: number | null;
  bidSize?: number | null;
  askSize?: number | null;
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

export function marketEventPath(slug: string, closed: boolean) {
  const params = new URLSearchParams({ event: slug });
  if (closed) params.set('status', 'closed');
  return marketListPath + '?' + params;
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

export interface ChineseTitle {
  conditionId: string;
  question: string | null;
  eventSlug: string | null;
  eventTitle: string | null;
}

export interface ChineseRules {
  conditionId: string;
  original: string;
  translation: string;
}

export const activityPath = marketListPath + '/activity';
export type ActivityTab = 'trades' | 'flow' | 'movers' | 'wallets' | 'history' | 'consensus';

interface MarketResult {
  conditionId: string;
  question: string;
  outcome: string;
  outcomeIndex: 0 | 1;
}
export interface MarketTrade extends MarketResult {
  wallet: string;
  id: string;
  price: number;
  shares: number;
  side: 'BUY' | 'SELL';
  amount: number;
  tradedAt: string;
  transactionHash: string | null;
}
export interface MarketFlow extends MarketResult {
  buyAmount: number;
  sellAmount: number;
  netBuy: number;
  count: number;
}
export interface TradeActivity {
  source: MarketSummary['source'];
  asOf: string;
  hasMore: boolean;
  nextCursor: string | null;
  minimum: number;
  windowMinutes: number;
  trades: MarketTrade[];
  flows: MarketFlow[];
}
export interface MarketMovers {
  source: MarketSummary['source'];
  asOf: string;
  markets: ListedMarket[];
}

export interface WalletBoard {
  source: MarketSummary['source'];
  asOf: string;
  unavailable: boolean;
  leaders: { wallet: string; name: string | null; rank: number; pnl: number; volume: number }[];
  watches: { wallet: string; name: string; since: string; count24h: number; net24h: number; lastTrade: string | null;
    syncStatus: 'pending' | 'running' | 'complete' | 'retrying' | 'demo'; oldestTrade: string | null }[];
}

export interface FlowHistory {
  source: MarketSummary['source'];
  asOf: string;
  intervalMinutes: number;
  windowMinutes: number;
  firstTrade: string | null;
  lastTrade: string | null;
  buckets: { start: string; count: number; buyAmount: number; sellAmount: number; netBuy: number; cumulative: number }[];
}

export interface PositionPage {
  status: 'OPEN' | 'CLOSED' | 'REDEEMABLE';
  nextCursor: string | null;
  positions: {
    assetId: string; conditionId: string; question: string; outcome: string;
    shares: number; averagePrice: number; currentPrice: number; value: number;
    realized: number; unrealized: number; lastEventAt: string | null;
  }[];
}

export interface WalletPerformance {
  source: MarketSummary['source'];
  asOf: string;
  wallet: string;
  period: '1w' | '1m' | 'all';
  portfolioValue: number | null;
  history: { at: string; realized: number }[] | null;
  holdings: PositionPage | null;
  closed: PositionPage | null;
}

export interface ConsensusBoard {
  source: MarketSummary['source'];
  asOf: string;
  watchCount: number;
  signals: {
    conditionId: string; question: string; outcome: string; outcomeIndex: number; amount: number; lastBuy: string;
    buyers: { wallet: string; name: string; amount: number; lastBuy: string }[];
  }[];
}

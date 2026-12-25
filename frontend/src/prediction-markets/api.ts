import type { LoaderFunctionArgs, ShouldRevalidateFunctionArgs } from 'react-router';
import { getFavorites } from './favorites';
import { matchesMarket } from './quoteState';
import { marketApiPath, selectedOrder, selectedTopic } from './contract';
import type { ChineseRules, ChineseTitle, HistoryInterval, ListedMarket, MarketDirectory, MarketDetail, MarketHistory, MarketMovers, TradeActivity, FlowHistory, WalletBoard, WalletPerformance, PositionPage, ConsensusBoard } from './contract';

async function marketResponse(path: string, signal: AbortSignal) {
  const response = await fetch(path, { headers: { Accept: 'application/json' }, signal, cache: 'no-store' });
  if (!response.ok) {
    throw new Response(null, { status: response.status });
  }

  return response;
}

async function fetchMarketData<T>(path: string, signal: AbortSignal): Promise<T> {
  return (await marketResponse(path, signal)).json();
}

export function loadMarketList({ request }: LoaderFunctionArgs) {
  return readMarketList(new URL(request.url).searchParams, request.signal);
}

function marketScope(params: URLSearchParams) {
  if (params.get('favorites') === '1') return new URLSearchParams({ favorites: '1' });
  const scope = new URLSearchParams();
  const topic = selectedTopic(params);
  const order = selectedOrder(params);
  const search = params.get('search')?.trim().slice(0, 120);
  const event = params.get('event');
  if (topic !== 'all') scope.set('topic', topic);
  if (params.get('status') === 'closed') scope.set('closed', 'true');
  if (event) scope.set('event', event);
  else if (search) scope.set('search', search);
  else if (order !== 'default' && order !== 'balanced') scope.set('order', order);
  return scope;
}

export function revalidateMarketList({ currentUrl, nextUrl, formMethod, defaultShouldRevalidate }: ShouldRevalidateFunctionArgs) {
  if (!formMethod && currentUrl.pathname === nextUrl.pathname && currentUrl.search !== nextUrl.search &&
    marketScope(currentUrl.searchParams).toString() === marketScope(nextUrl.searchParams).toString()) return false;
  return defaultShouldRevalidate;
}

export async function readMarketList(params: URLSearchParams, signal: AbortSignal, cursor?: string): Promise<MarketDirectory> {
  const scope = marketScope(params);
  if (scope.has('favorites')) return readFavoriteMarkets(signal);
  if (cursor) scope.set('cursor', cursor);
  const response = await marketResponse(marketApiPath + (scope.size ? '?' + scope : ''), signal);
  const markets: ListedMarket[] = await response.json();
  const source = response.headers.get('X-Market-Provider');
  const provider = source === 'skewtape' || source === 'demo' ? source : 'polymarket';
  const nextCursor = response.headers.get('X-Next-Cursor');
  return { markets, provider, nextCursor, pages: 1 };
}

export async function readMarketDetail(conditionId: string, signal: AbortSignal) {
  const detail = await fetchMarketData<MarketDetail>(`${marketApiPath}/${encodeURIComponent(conditionId)}`, signal);
  if (!matchesMarket(detail, conditionId)) throw new Response(null, { status: 502 });
  return detail;
}

export function readMarketHistory(conditionId: string, outcome: number, interval: HistoryInterval, signal: AbortSignal) {
  const query = new URLSearchParams({ outcome: String(outcome), interval });
  return fetchMarketData<MarketHistory>(`${marketApiPath}/${encodeURIComponent(conditionId)}/history?${query}`, signal);
}

export function loadMarketDetail({ params, request }: LoaderFunctionArgs) {
  if (!params.conditionId) {
    throw new Response(null, { status: 404 });
  }

  return readMarketDetail(params.conditionId, request.signal);
}

async function batch<T>(path: string, conditionIds: string[], signal: AbortSignal): Promise<T[]> {
  const response = await fetch(marketApiPath + path, { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ conditionIds }) });
  if (!response.ok) throw new Response(null, { status: response.status });
  return response.json();
}

async function readFavoriteMarkets(signal: AbortSignal): Promise<MarketDirectory> {
  const favorites = [...getFavorites().values()].reverse();
  const found = new Map<string, ListedMarket>();
  for (let i = 0; i < favorites.length; i += 50) {
    try {
      const ids = favorites.slice(i, i + 50).map(item => item.conditionId);
      const rows = await batch<ListedMarket>('/selection', ids, AbortSignal.any([signal, AbortSignal.timeout(12_000)]));
      rows.forEach(item => found.set(item.conditionId, item));
    } catch {
      signal.throwIfAborted();
    }
  }
  const markets = favorites.map(item => found.get(item.conditionId) ?? item);
  const provider = markets.length && markets.every(item => item.source === 'demo') ? 'demo' : 'polymarket';
  return { markets, provider, nextCursor: null, pages: 1, missing: favorites.filter(item => !found.has(item.conditionId)).length };
}

export function readChineseTitles(ids: string[], signal: AbortSignal) {
  return batch<ChineseTitle>('/titles-zh', ids, signal);
}

export function readChineseRules(id: string, signal: AbortSignal) {
  return fetchMarketData<ChineseRules>(`${marketApiPath}/${encodeURIComponent(id)}/rules-zh`, signal);
}

function tradeQuery(params: URLSearchParams) {
  const query = new URLSearchParams();
  for (const key of ['minutes', 'minimum', 'conditionId', 'wallet']) {
    const value = params.get(key);
    if (value) query.set(key, value);
  }
  if (params.get('tab') === 'history' && !query.has('minutes')) query.set('minutes', '1440');
  return query;
}

function activityUrl(params: URLSearchParams) {
  const tab = params.get('tab');
  if (tab === 'movers') {
    const topic = selectedTopic(params);
    return marketApiPath + '/movers' + (topic === 'all' ? '' : '?topic=' + topic);
  }
  if (tab === 'consensus') {
    return marketApiPath + '/consensus?' + new URLSearchParams({
      windowMinutes: params.get('windowMinutes') || '15', minWallets: params.get('minWallets') || '2',
      minimum: params.get('minimum') || '100',
    });
  }
  if (tab === 'wallets' && params.get('profile')) {
    return marketApiPath + '/wallets/' + encodeURIComponent(params.get('profile')!) + '/performance?' +
      new URLSearchParams({ period: params.get('period') || '1m' });
  }
  if (tab === 'wallets') return marketApiPath + '/wallets?' + new URLSearchParams({ window: params.get('window') || 'month' });
  const query = tradeQuery(params);
  if (tab === 'history') {
    if (params.has('outcome')) query.set('outcome', params.get('outcome')!);
    return marketApiPath + '/flow-history?' + query;
  }
  return marketApiPath + '/trades?' + query;
}

export function readTrades(params: URLSearchParams, signal: AbortSignal, cursor?: string) {
  const query = tradeQuery(params);
  if (cursor) query.set('cursor', cursor);
  return fetchMarketData<TradeActivity>(marketApiPath + '/trades?' + query, signal);
}

export function readPositions(profile: WalletPerformance, status: PositionPage['status'], signal: AbortSignal, cursor?: string) {
  const query = new URLSearchParams({ status, period: profile.period, asOf: profile.asOf });
  if (cursor) query.set('cursor', cursor);
  return fetchMarketData<PositionPage>(marketApiPath + '/wallets/' + encodeURIComponent(profile.wallet) + '/positions?' + query, signal);
}

export function readConsensus(params: URLSearchParams, signal: AbortSignal) {
  return fetchMarketData<ConsensusBoard>(activityUrl(params), signal);
}

export function readBoard(params: URLSearchParams, signal: AbortSignal) {
  return fetchMarketData<WalletBoard>(activityUrl(params), signal);
}

export async function setWatch(wallet: string, name: string | null, signal: AbortSignal) {
  const result = await fetch(marketApiPath + '/wallets/' + encodeURIComponent(wallet), {
    method: name == null ? 'DELETE' : 'PUT', signal,
    headers: { 'Content-Type': 'application/json' }, body: name == null ? undefined : JSON.stringify({ name }),
  });
  if (!result.ok) throw new Response(null, { status: result.status });
}

export function readHistory(params: URLSearchParams, signal: AbortSignal) {
  return fetchMarketData<FlowHistory>(activityUrl(params), signal);
}

export function readActivity(params: URLSearchParams, signal: AbortSignal) {
  return fetchMarketData<TradeActivity | MarketMovers>(activityUrl(params), signal);
}

export function loadActivity({ request }: LoaderFunctionArgs) {
  const params = new URL(request.url).searchParams;
  if (params.get('tab') === 'consensus') return readConsensus(params, request.signal);
  if (params.get('tab') === 'wallets' && params.get('profile')) {
    return fetchMarketData<WalletPerformance>(activityUrl(params), request.signal);
  }
  if (params.get('tab') === 'wallets') return readBoard(params, request.signal);
  if (params.get('tab') === 'history') return readHistory(params, request.signal);
  return readActivity(params, request.signal);
}

export function revalidateActivity({ currentUrl, nextUrl, defaultShouldRevalidate }: ShouldRevalidateFunctionArgs) {
  return currentUrl.search !== nextUrl.search && activityUrl(currentUrl.searchParams) === activityUrl(nextUrl.searchParams)
    ? false : defaultShouldRevalidate;
}

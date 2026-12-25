import type { MarketDetail, MarketLiveMessage, OutcomeQuote } from './contract';

function validTime(value?: string | null) {
  return value == null || (typeof value === 'string' && Number.isFinite(Date.parse(value)));
}

function fraction(value?: number | null) {
  return value == null || (Number.isFinite(value) && value >= 0 && value <= 1);
}

function validOutcome(quote: OutcomeQuote) {
  return !!quote && typeof quote.label === 'string' && quote.label.trim() !== '' &&
    (quote.assetId === null || typeof quote.assetId === 'string') &&
    (!quote.method || ['midpoint', 'last_trade', 'unavailable'].includes(quote.method)) &&
    [quote.price, quote.impliedProbability, quote.spread, quote.bestBid, quote.bestAsk].every(fraction) &&
    [quote.bidSize, quote.askSize].every(size => size == null || Number.isFinite(size) && size >= 0) &&
    [quote.asOf, quote.bookAt, quote.tradeAt].every(validTime);
}

export function matchesMarket(detail: MarketDetail, conditionId: string) {
  const labels = detail?.outcomeLabels;
  const result = detail?.settlementResult;
  if (typeof detail?.conditionId !== 'string' || detail.conditionId.toLowerCase() !== conditionId.toLowerCase()) return false;
  if (!Array.isArray(labels) || labels.length !== 2 || labels[0] === labels[1] ||
      !Array.isArray(detail.outcomes) || detail.outcomes.length !== 2 ||
      !detail.outcomes.every((quote, i) => validOutcome(quote) && quote.label === labels[i])) return false;
  if (!result) return true;
  if ((result.winningOutcome !== null && !labels.includes(result.winningOutcome)) || !validTime(result.resolvedAt)) return false;
  const { payouts } = result;
  return payouts === null || (Array.isArray(payouts) && payouts.length === 2 &&
    payouts.every((p, i) => p?.label === labels[i] && p.fraction != null && fraction(p.fraction)));
}

export function mergeDetail(current: MarketDetail, next: MarketDetail): MarketDetail {
  if (current.resolutionStatus === 'settled' && next.resolutionStatus !== 'settled') return current;
  const prior = current.settlementResult;
  const same = current.source === next.source;
  if (current.outcomeLabels.some((label, index) => label !== next.outcomeLabels[index])) return current;
  function latest(outcome: OutcomeQuote) {
    if (!same || next.tradingStatus !== 'open') return outcome;
    const previous = current.outcomes.find(item => item.assetId === outcome.assetId && item.label === outcome.label);
    return previous && olderOutcome(outcome, previous) ? previous : outcome;
  }
  return {
    ...next,
    rulesText: next.rulesText ?? current.rulesText,
    clarifications: next.clarifications ?? current.clarifications,
    outcomes: [latest(next.outcomes[0]), latest(next.outcomes[1])],
    settlementResult: prior ? {
      payouts: next.settlementResult?.payouts ?? prior.payouts,
      winningOutcome: next.settlementResult?.winningOutcome ?? prior.winningOutcome,
      resolvedAt: next.settlementResult?.resolvedAt ?? prior.resolvedAt,
    } : next.settlementResult,
  };
}

export function olderOutcome(next: OutcomeQuote, previous: OutcomeQuote) {
  if (next.method === 'last_trade' && next.tradeAt && previous.tradeAt) return older(next.tradeAt, previous.tradeAt);
  return olderBook(next, previous);
}

function olderBook(next: OutcomeQuote, previous: OutcomeQuote) {
  const stamp = next.bookAt ?? next.asOf ?? next.tradeAt;
  const prior = previous.bookAt ?? previous.asOf ?? previous.tradeAt;
  return stamp && prior && Date.parse(stamp) === Date.parse(prior)
    ? older(next.asOf, previous.asOf)
    : older(stamp, prior);
}

function older(next?: string | null, prior?: string | null) {
  return !!prior && (!next || Date.parse(next) < Date.parse(prior));
}

// A new socket can start with an older book or trade, and may initially only quote one token.
export function mergeMarketFeed(market: MarketDetail, previous: MarketLiveMessage | null, next: MarketLiveMessage) {
  if (previous?.type === 'resolved') return previous;
  if (next?.type === 'resolved') {
    return (next.winningOutcome === null || market.outcomeLabels.includes(next.winningOutcome)) &&
      validTime(next.resolvedAt) ? next : previous;
  }
  if (next?.type !== 'quotes' || !Array.isArray(next.outcomes)) return previous;
  const outcomes = new Map(previous?.outcomes.map(item => [item.label, item]));
  for (const update of next.outcomes) {
    if (!validOutcome(update) || ![update.bestBid, update.bestAsk, update.lastTradePrice].every(fraction) ||
      !market.outcomes.some(item => item.label === update.label &&
      (item.assetId === null || item.assetId === update.assetId))) continue;
    const key = update.label;
    const prior = outcomes.get(key);
    if (!prior) {
      outcomes.set(key, update);
      continue;
    }
    const book = olderBook(update, prior) ? prior : update;
    const priorTrade = prior.tradeAt || update.tradeAt ? older(update.tradeAt, prior.tradeAt) : older(update.asOf, prior.asOf);
    const trade = update.lastTradePrice == null || (prior.lastTradePrice != null && priorTrade) ? prior : update;
    const useTrade = book.method === 'last_trade' && trade.lastTradePrice != null;
    outcomes.set(key, {
      ...book, tradeAt: trade.tradeAt, lastTradePrice: trade.lastTradePrice,
      ...(useTrade ? { price: trade.lastTradePrice, impliedProbability: trade.lastTradePrice } : {}),
    });
  }
  return outcomes.size ? { type: 'quotes' as const, outcomes: [...outcomes.values()] } : previous;
}

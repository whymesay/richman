import type { ExtendedSession, LatestQuote } from './contract';

export type TimedQuote = LatestQuote & { delayed: boolean; polled: boolean; closing: boolean; priorClose?: string };

export const quoteLifetime = 90_000;
const permittedClockSkew = 30_000;
const sessionDay = new Intl.DateTimeFormat('sv-SE', { timeZone: 'America/New_York' });
export const marketDate = (stamp: number | Date) => sessionDay.format(stamp);

function quoteTime(asOf: string) {
  // Date.parse truncates the microseconds present in some crypto trades.
  const micros = asOf.match(/\.\d{3}(\d{1,3})/)?.[1];
  return Date.parse(asOf) * 1000 + Number(micros?.padEnd(3, '0') ?? 0);
}

export function newerQuote(previous: LatestQuote | null, next: LatestQuote | null, now = Date.now()) {
  if (!next || typeof next.asOf !== 'string' || !Number.isFinite(next.price) || next.price <= 0 ||
    !next.source || typeof next.source !== 'string' || next.source === 'demo') return previous;
  const time = quoteTime(next.asOf);
  // Discard bad clocks before merging. Otherwise a single future trade blocks all subsequent ticks.
  if (!Number.isFinite(time) || time > (now + permittedClockSkew) * 1000) return previous;
  if (next.session !== undefined && next.session !== 'premarket' && next.session !== 'afterhours') return previous;
  if (next.kind !== undefined && (!next.session || !['minute', 'trade', 'snapshot'].includes(next.kind))) return previous;
  if (previous) {
    const prior = quoteTime(previous.asOf);
    if (time < prior) return previous;
    // A :00 trade is newer than the bar that just ended at the same time.
    if (time === prior && previous.kind === 'trade' && next.session === previous.session && next.kind !== 'trade') return previous;
    // Equal timestamps are common when REST and the stream deliver the very same print.
    if (time === prior && previous.price === next.price && previous.source === next.source &&
        previous.kind === next.kind && previous.session === next.session &&
        (next.previousClose == null || previous.previousClose === next.previousClose) &&
        (next.dayChangePct == null || previous.dayChangePct === next.dayChangePct) &&
        (!next.regularClose || (previous.regularClose?.price === next.regularClose.price &&
          previous.regularClose.asOf === next.regularClose.asOf && previous.regularClose.source === next.regularClose.source))) return previous;
  }
  if (!Number.isFinite(next.dayChangePct) && next.dayChangePct !== null) return { ...next, dayChangePct: null };
  return next;
}

// A published daily close supersedes regular trades from that session. After-hours prices follow it.
export function followsSession(quote: LatestQuote, day?: string | null) {
  if (!day) return true;
  const date = new Date(quote.asOf).toISOString().slice(0, 10);
  return date > day || (date === day && quote.session === 'afterhours');
}

export function quoteAfter<T extends LatestQuote>(quote: T | null | undefined, through?: string | null, sessionDate?: string | null) {
  if (!quote || !newerQuote(null, quote)) return null;
  if (!followsSession(quote, sessionDate)) return null;
  return through && Date.parse(quote.asOf) < Date.parse(through) ? null : quote;
}

// A last regular-session print is usable after hours, even before a new daily report is ready.
export function isClosingTrade(quote: LatestQuote, lastClose: string) {
  if (quote.session) return false;
  const offset = Date.parse(quote.asOf) - Date.parse(lastClose);
  return offset >= -quoteLifetime && offset <= permittedClockSkew;
}

export function isDelayed(quote: LatestQuote, now = Date.now()) {
  return now - Date.parse(quote.asOf) > quoteLifetime;
}

// A closing move can stand in for a live daily move only until the next trading session starts.
export function settledEquityDate(session?: { isOpen: boolean; extended?: ExtendedSession | null; lastClose?: string }) {
  return session && !session.isOpen && session.extended !== 'premarket' ? session.lastClose?.slice(0, 10) : undefined;
}

export function inQuoteSession(quote: LatestQuote, lastClose?: string, extended?: ExtendedSession) {
  if (!lastClose) return !quote.session;
  if (!quote.session) return isClosingTrade(quote, lastClose);
  return quote.session === extended && Date.parse(quote.asOf) > Date.parse(lastClose) && !isDelayed(quote);
}

export const extendedLabels = { premarket: '盘前', afterhours: '盘后' };
export const extendedSources = { minute: '1 分钟收盘', trade: '推送成交', snapshot: '行情快照' };

export function closingLabel(asOf: string, lastClose?: string) {
  return lastClose && Date.parse(asOf) < Date.parse(lastClose) ? '尾盘成交' : '收市成交';
}

export function quoteLabel({ session, delayed, polled, closing, asOf, priorClose }:
  Pick<TimedQuote, 'session' | 'delayed' | 'polled' | 'closing' | 'asOf' | 'priorClose'>) {
  return session ? extendedLabels[session] : closing ? closingLabel(asOf, priorClose) : delayed ? '已延迟' : polled ? '定时' : '最新';
}

export type QuoteBaseline = {
  assetClass: 'equity' | 'crypto';
  source: string | null;
  sessionDate: string | null;
  close: number | null;
  priorClose?: string;
};

export function verifiedClose(quote: LatestQuote, baseline: QuoteBaseline) {
  const source = quote.source === 'coinbase_rest' ? 'coinbase' : quote.source;
  const stamp = Date.parse(quote.asOf);
  if (baseline.source !== source || !baseline.close || !Number.isFinite(baseline.close) ||
      baseline.close <= 0 || !baseline.sessionDate || !Number.isFinite(stamp)) return null;
  if (baseline.assetClass === 'crypto') {
    if (quote.session || baseline.sessionDate !== new Date(stamp - 86_400_000).toISOString().slice(0, 10)) return null;
  } else {
    const closeAt = Date.parse(baseline.priorClose ?? '');
    if (!Number.isFinite(closeAt) || stamp <= closeAt || marketDate(closeAt) !== baseline.sessionDate) return null;
    if (quote.session === 'afterhours' && marketDate(stamp) !== baseline.sessionDate) return null;
  }
  return baseline.close;
}

// A trade near the end of regular hours can be displayed, but only a confirmed closing
// print from the after-hours provider is suitable for measuring the move before the daily bar arrives.
export function closingReference(quote: Pick<LatestQuote, 'asOf' | 'source' | 'session' | 'regularClose'>, priorClose?: string) {
  const regular = quote.regularClose;
  if (!regular || quote.session !== 'afterhours' || !priorClose || !quote.source || quote.source === 'demo' ||
      regular.source !== quote.source || !Number.isFinite(regular.price) || regular.price <= 0) return null;
  const time = Date.parse(regular.asOf);
  const print = Date.parse(quote.asOf);
  const offset = time - Date.parse(priorClose);
  return offset >= 0 && offset <= permittedClockSkew && time < print && marketDate(time) === marketDate(print)
    ? regular : null;
}

// The daily change spans the prior close. A post-market move starts at today's regular close.
export function afterHoursChange(quote: LatestQuote, baseline: QuoteBaseline) {
  if (quote.session !== 'afterhours' || baseline.assetClass !== 'equity') return null;
  const close = verifiedClose(quote, baseline) ?? closingReference(quote, baseline.priorClose)?.price;
  if (!close || !Number.isFinite(quote.price) || quote.price <= 0) return null;
  const pct = (quote.price / close - 1) * 100;
  return Number.isFinite(pct) ? { close, pct, date: marketDate(Date.parse(quote.asOf)) } : null;
}

// A vendor can use a different daily reference from the last unadjusted bar.
// Keep the published percentage and the verifiable price comparison distinct.
export function quoteMovement(quote: LatestQuote, baseline: QuoteBaseline) {
  const reported = quote.dayChangePct != null && Number.isFinite(quote.dayChangePct);
  // An after-hours daily change does not use today's closing auction.
  const close = quote.session === 'afterhours' ? null : verifiedClose(quote, baseline);
  const fromClose = close ? (quote.price / close - 1) * 100 : null;
  const pct = reported ? quote.dayChangePct : fromClose;
  if (pct == null || !Number.isFinite(pct)) return null;
  return {
    pct, reported, quote, assetClass: baseline.assetClass,
    comparison: close && fromClose != null && Number.isFinite(fromClose)
      ? { close, date: baseline.sessionDate, pct: fromClose } : null,
  };
}

export type QuoteMovement = NonNullable<ReturnType<typeof quoteMovement>>;

export type QuoteHistory = { source: string | null; closeHistory: { sessionDate: string; close: number }[] };

// After the auction, the last bar may already be today's. The day return still
// starts at the previous trading session, even after midnight UTC.
export function afterHoursDayComparison(quote: LatestQuote, archive?: QuoteHistory | null,
  session?: { extended: ExtendedSession | null; lastClose: string; previousSessionClose: string }) {
  if (quote.session !== 'afterhours' || session?.extended !== 'afterhours' ||
      !archive || archive.source !== quote.source || quote.source === 'demo') return null;
  const auction = Date.parse(session.lastClose);
  const previous = Date.parse(session.previousSessionClose);
  const trade = Date.parse(quote.asOf);
  if (!(previous < auction && auction < trade) || marketDate(trade) !== marketDate(auction)) return null;
  const date = marketDate(previous);
  if (date === marketDate(auction)) return null;
  const matches = archive.closeHistory.filter(bar => bar.sessionDate === date);
  if (matches.length !== 1) return null;
  const close = matches[0].close;
  if (!close || !Number.isFinite(close) || close <= 0 || !Number.isFinite(quote.price) || quote.price <= 0) return null;
  const pct = (quote.price / close - 1) * 100;
  return Number.isFinite(pct) ? { close, pct, date } : null;
}

export function quoteChange(quote: LatestQuote, baseline: QuoteBaseline) {
  return quoteMovement(quote, baseline)?.pct ?? null;
}

export const quoteSources: Record<string, string> = {
  yfinance: 'Yahoo Finance', alpaca_iex: 'Alpaca IEX', finnhub: 'Finnhub',
  coinbase: 'Coinbase Exchange', coinbase_rest: 'Coinbase Exchange · 定时查询',
  okx: 'OKX Spot', binance: 'Binance Spot',
};

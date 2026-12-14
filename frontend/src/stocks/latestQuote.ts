import type { LatestQuote } from './contract';

function quoteTime(asOf: string) {
  // Date.parse truncates the microseconds present in some crypto trades.
  const micros = asOf.match(/\.\d{3}(\d{1,3})/)?.[1];
  return Date.parse(asOf) * 1000 + Number(micros?.padEnd(3, '0') ?? 0);
}

export function newerQuote(previous: LatestQuote | null, next: LatestQuote | null) {
  if (!next || typeof next.asOf !== 'string' || !Number.isFinite(next.price) || next.price <= 0) return previous;
  const time = quoteTime(next.asOf);
  return Number.isFinite(time) && (!previous || time >= quoteTime(previous.asOf)) ? next : previous;
}

export const quoteSources: Record<string, string> = {
  yfinance: 'Yahoo Finance', alpaca_iex: 'Alpaca IEX', finnhub: 'Finnhub',
  coinbase: 'Coinbase Exchange', coinbase_rest: 'Coinbase Exchange · 定时查询',
  okx: 'OKX Spot', binance: 'Binance Spot',
};

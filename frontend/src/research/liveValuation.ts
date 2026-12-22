import { closingReference, followsSession, verifiedClose } from '../stocks/latestQuote';
import type { TimedQuote } from '../stocks/latestQuote';
import type { CurrencyAnalysis, Portfolio, PositionAnalysis } from './contract';
import { currencyNames } from './wealth/contract';
import type { WealthLine, WealthValuation } from './wealth/contract';

type Prices = ReadonlyMap<string, TimedQuote>;

type PriceMove = { from: string; base: number; change: number };
export type HoldingQuote = TimedQuote & { movement?: PriceMove };

// This measures the price effect at the current quantity, not cash P&L on intraday trades.
// Never infer the starting value by reversing an upstream rounded percentage.
function holdingQuote(row: PositionAnalysis, quote: TimedQuote): HoldingQuote {
  if (quote.closing || quote.delayed) return quote;
  const crypto = row.instrumentId.startsWith('CRYPTO:');
  const start = crypto ? new Date(quote.asOf).toISOString().slice(0, 10) + 'T00:00:00Z' : quote.priorClose;
  if (!start) return quote;
  const archived = row.verifiedClose && row.priceAt && Date.parse(start) === Date.parse(row.priceAt) ? verifiedClose(quote, {
    source: row.source, sessionDate: row.priceDate, close: row.close,
    assetClass: crypto ? 'crypto' : 'equity', priorClose: quote.priorClose,
  }) : null;
  const close = archived ?? (crypto ? null : closingReference(quote, start)?.price);
  if (!close) return quote;
  return { ...quote, movement: {
    from: start, base: row.quantity * close, change: row.quantity * (quote.price - close),
  } };
}

export function combinedMovement(rows: { instrumentId: string }[], applied: ReadonlyMap<string, HoldingQuote>) {
  let base = 0, change = 0;
  const from = rows.length && applied.get(rows[0].instrumentId)?.movement?.from;
  if (!from) return null;
  for (const { instrumentId } of rows) {
    const move = applied.get(instrumentId)?.movement;
    if (!move || Date.parse(move.from) !== Date.parse(from)) return null;
    base += move.base;
    change += move.change;
  }
  return base > 0 ? { from, base, change } : null;
}

function newerPrice(quote: TimedQuote | undefined, archivedAt: string | null, day?: string | null) {
  return quote && quote.source !== 'demo' && Number.isFinite(quote.price) && quote.price > 0 &&
    Number.isFinite(Date.parse(quote.asOf)) && followsSession(quote, day) && (!archivedAt || Date.parse(quote.asOf) > Date.parse(archivedAt))
    ? quote : null;
}

function groupSummary(rows: PositionAnalysis[], archived?: CurrencyAnalysis): CurrencyAnalysis {
  const sectors = new Map<string, number>();
  const times = rows.map(row => row.priceAt!).sort((a, b) => Date.parse(a) - Date.parse(b));
  let total = 0;
  for (const row of rows) {
    total += row.marketValue!;
    sectors.set(row.sector, (sectors.get(row.sector) ?? 0) + row.marketValue!);
  }
  return {
    marketValue: total, pricedPositionCount: rows.length, stalePositionCount: rows.filter(row => row.status === 'stale').length,
    oldestPriceAt: times[0], latestPriceAt: times.at(-1)!,
    sectorExposures: Object.fromEntries([...sectors].map(([name, marketValue]) =>
      [name, { marketValue, weightRatio: total ? marketValue / total : 0 }])),
    // These studies require completed sessions. A trade cannot replace a daily bar.
    dailyAttributions: archived?.dailyAttributions ?? [], scenarioImpacts: archived?.scenarioImpacts ?? {},
  };
}

export function valuePosition(quantity: number, entryPrice: number | null, price: number) {
  const cost = entryPrice && entryPrice > 0 ? entryPrice : null;
  return {
    marketValue: quantity * price,
    unrealizedPnl: cost == null ? null : quantity * (price - cost),
    unrealizedReturnRatio: cost == null ? null : (price - cost) / cost,
  };
}

export function valuePortfolio(ledger: Portfolio, prices: Prices, currencies: ReadonlyMap<string, string>) {
  const { analysis } = ledger;
  const applied = new Map<string, HoldingQuote>();
  const positions = analysis.positions.map((row): PositionAnalysis => {
    const quote = newerPrice(prices.get(row.instrumentId), row.priceAt, row.priceDate);
    const currency = row.currency ?? currencies.get(row.instrumentId);
    if (!quote || !currency || row.status === 'demo' || row.source === 'demo') return row;
    const { quantity, entryPrice } = row;
    applied.set(row.instrumentId, holdingQuote(row, quote));
    return {
      ...row, currency, status: quote.delayed ? 'stale' : 'fresh', source: quote.source, priceAt: quote.asOf,
      ...valuePosition(quantity, entryPrice, quote.price),
    };
  });
  if (!applied.size) return { portfolio: ledger, applied };
  const groups = new Map<string, PositionAnalysis[]>();
  for (const row of positions) {
    if (row.status === 'demo' || !row.currency || row.marketValue === null || !row.priceAt) continue;
    const group = groups.get(row.currency) ?? [];
    group.push(row);
    groups.set(row.currency, group);
  }
  const byCurrency = Object.fromEntries([...groups].map(([currency, rows]) =>
    [currency, groupSummary(rows, analysis.byCurrency[currency])]));
  return { applied, portfolio: { ...ledger, analysis: {
    ...analysis, positions, byCurrency, missingPositionCount: positions.filter(row => row.status === 'missing').length,
  } } };
}

// Match the ledger's per-line decimal half-up rounding, including fractional shares and cross rates.
function decimal(value: number) {
  const [base, exponent = '0'] = String(value).split('e');
  const [whole, fraction = ''] = base.split('.');
  const scale = fraction.length - Number(exponent);
  return { n: BigInt(whole + fraction) * 10n ** BigInt(Math.max(0, -scale)), d: 10n ** BigInt(Math.max(0, scale)) };
}

function converted(quantity: number, price: number, from: number, to: number) {
  const [q, p, a, b] = [quantity, price, from, to].map(decimal);
  const numerator = q.n * p.n * b.n * a.d * 100n;
  const denominator = q.d * p.d * b.d * a.n;
  return Number((numerator + denominator / 2n) / denominator) / 100;
}

export function valueWealth(current: WealthValuation, ledger: Portfolio, prices: Prices,
  currencies: ReadonlyMap<string, string>, rates = current.rates): WealthValuation {
  if (current.demo || ledger.revision !== current.positionRevision || !prices.size) return current;
  const positions = new Map(ledger.analysis.positions.map(row => [row.instrumentId, row]));
  const usd = new Map<string, number>([['USD', 1]]);
  for (const { quote, rate, source } of rates) {
    if (source !== 'demo' && source !== 'none' && rate >= 1e-6 && rate <= 1e6) usd.set(quote, rate);
  }
  const items = current.items.map((line): WealthLine => {
    if (line.category !== 'equity' && line.category !== 'crypto') return line;
    const row = positions.get(line.id);
    const quote = newerPrice(prices.get(line.id), line.updatedAt);
    if (!row || !quote || row.status === 'demo' || row.source === 'demo' || line.source === 'demo' ||
        line.excluded === 'mixed_sources' || !newerPrice(quote, row.priceAt, row.priceDate)) return line;
    const currency = line.currency ?? row.currency ?? currencies.get(line.id);
    if (!currency || (row.currency && row.currency !== currency)) return line;
    const from = currency === current.currency ? 1 : usd.get(currency);
    const to = currency === current.currency ? 1 : usd.get(current.currency);
    const excluded = !Object.hasOwn(currencyNames, currency) ? 'unsupported_currency'
      : quote.delayed ? 'stale_quote' : !from || !to ? 'missing_fx' : null;
    return {
      ...line, currency, source: quote.source, updatedAt: quote.asOf, amount: row.quantity * quote.price, excluded,
      value: excluded || !from || !to ? null : converted(row.quantity, quote.price, from, to),
    };
  });
  if (items.every((item, i) => item === current.items[i])) return current;
  let assets = 0, liabilities = 0;
  for (const item of items) {
    if (item.excluded || item.value === null) return { ...current, rates, items, totals: null };
    if (item.category === 'liability') liabilities += Math.round(item.value * 100);
    else assets += Math.round(item.value * 100);
  }
  return { ...current, rates, items, totals: {
    assets: assets / 100, liabilities: liabilities / 100, netWorth: (assets - liabilities) / 100,
  } };
}

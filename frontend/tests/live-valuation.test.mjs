import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { valuePosition, valuePortfolio, valueWealth, combinedMovement } = await loadModule('/src/research/liveValuation.ts');
const priceAt = '2026-12-18T21:00:00Z';
const asOf = '2026-12-21T14:31:01Z';
const qqq = { instrumentId: 'XNAS:QQQ', quantity: 2.5, entryPrice: 100, priceAt, currency: 'USD',
  status: 'stale', source: 'yfinance', close: 95, marketValue: 237.5, leverage: 3, sector: '指数' };
const btc = { ...qqq, instrumentId: 'CRYPTO:BTC-USD', quantity: 0.25, entryPrice: null, sector: '加密' };
const quote = (price, extra = {}) => ({ price, asOf, source: 'yfinance', delayed: false, ...extra });
const prices = new Map([[qqq.instrumentId, quote(120)], [btc.instrumentId, quote(400, { source: 'coinbase' })]]);
const ledger = { revision: 9, realizedByCurrency: { USD: 25 }, analysis: {
  positions: [qqq, btc], byCurrency: { USD: { dailyAttributions: [{ pnl: 8 }] } }, demoByCurrency: {},
} };
const line = { id: qqq.instrumentId, category: 'equity', source: 'yfinance', currency: 'USD',
  amount: 237.5, updatedAt: priceAt, value: null, excluded: 'stale_quote' };
const book = { demo: false, positionRevision: 9, currency: 'CNY', totals: null,
  items: [line, { category: 'cash', value: 125.25 }, { category: 'liability', value: 50.15 }],
  rates: [{ quote: 'CNY', rate: 7, source: 'frankfurter' }] };

test('revalues fractional holdings and sector weights while preserving costs, realized profits and studies', () => {
  const { portfolio, applied } = valuePortfolio(ledger, prices, new Map());
  const { positions, byCurrency: { USD } } = portfolio.analysis;
  assert.equal(applied.size, 2);
  assert.equal(positions[0].marketValue, 300);
  assert.equal(positions[0].unrealizedPnl, 50);
  assert.equal(positions[0].unrealizedReturnRatio, 0.2);
  assert.equal(positions[1].unrealizedPnl, null);
  assert.equal(positions[1].unrealizedReturnRatio, null);
  assert.equal(USD.marketValue, 400);
  assert.equal(USD.sectorExposures['指数'].weightRatio, 0.75);
  assert.equal(USD.stalePositionCount, 0);
  assert.equal(USD.dailyAttributions[0].pnl, 8);
  assert.equal(portfolio.realizedByCurrency.USD, 25);
  assert.equal(qqq.marketValue, 237.5);
});

test('fills unpriced positions only with known currency and keeps demo and actual groups separate', () => {
  const missing = { ...btc, status: 'missing', currency: null, marketValue: null, priceAt: null };
  const mixed = { ...ledger, analysis: { ...ledger.analysis, positions: [{ ...qqq, status: 'demo' }, missing] } };
  assert.equal(valuePortfolio(mixed, prices, new Map()).portfolio, mixed);
  const { portfolio, applied } = valuePortfolio(mixed, prices, new Map([[btc.instrumentId, 'USDT']]));
  assert.deepEqual([...applied.keys()], [btc.instrumentId]);
  assert.equal(portfolio.analysis.byCurrency.USDT.marketValue, 100);
  assert.equal(portfolio.analysis.missingPositionCount, 0);
  assert.equal(portfolio.analysis.positions[0].status, 'demo');
});

test('converts each holding once, rounds half up and deducts debt once without changing the snapshot', () => {
  const valuation = valueWealth(book, ledger, prices, new Map());
  assert.deepEqual(valuation.totals, { assets: 2225.25, liabilities: 50.15, netWorth: 2175.1 });
  assert.equal(valuation.items[0].amount, 300);
  assert.equal(valuation.items[0].updatedAt, asOf);
  const fractional = valueWealth({ ...book, currency: 'USD' }, ledger,
    new Map([[qqq.instrumentId, quote(0.402)]]), new Map());
  assert.equal(fractional.items[0].value, 1.01);
  assert.equal(book.items[0].value, null);
  assert.equal(book.totals, null);
});

test('does not mix revisions, demo, older quotes, missing FX, USDT or delayed quotes into wealth', () => {
  assert.equal(valueWealth(book, { ...ledger, revision: 8 }, prices, new Map()), book);
  const demo = { ...book, demo: true };
  assert.equal(valueWealth(demo, ledger, prices, new Map()), demo);
  for (const q of [quote(90, { asOf: priceAt }), quote(0), quote(90, { source: 'demo' })]) {
    assert.equal(valueWealth(book, ledger, new Map([[line.id, q]]), new Map()), book);
  }
  for (const [ticks, rates, reason] of [[prices, [], 'missing_fx'],
    [new Map([[line.id, quote(90, { delayed: true })]]), book.rates, 'stale_quote']]) {
    const value = valueWealth(book, ledger, ticks, new Map(), rates);
    assert.equal(value.totals, null);
    assert.equal(value.items[0].excluded, reason);
  }
  const unsupported = valueWealth({ ...book, items: [{ ...line, currency: 'USDT' }] },
    { ...ledger, analysis: { positions: [{ ...qqq, currency: 'USDT' }] } }, prices, new Map());
  assert.equal(unsupported.items[0].excluded, 'unsupported_currency');
  assert.equal(unsupported.totals, null);
});

test('compares a fresh price with a verified previous close at the current quantity, never with a rounded vendor percentage', () => {
  const stock = { ...qqq, verifiedClose: true, status: 'fresh', priceDate: '2026-12-18', day: { contributionRatio: .1 } };
  const other = { ...stock, instrumentId: 'XNAS:AAPL', quantity: 1 };
  const rows = [stock, other];
  const book = { ...ledger, analysis: { ...ledger.analysis, positions: rows } };
  const current = (update = {}) => new Map([
    [stock.instrumentId, quote(100, { priorClose: priceAt, dayChangePct: 3.7, ...update })],
    [other.instrumentId, quote(90, { priorClose: priceAt })],
  ]);
  const { portfolio, applied } = valuePortfolio(book, current(), new Map());
  assert.deepEqual(applied.get(stock.instrumentId).movement, { from: priceAt, base: 237.5, change: 12.5 });
  assert.deepEqual(combinedMovement(rows, applied), { from: priceAt, base: 332.5, change: 7.5 });
  assert.equal(portfolio.analysis.positions[0].day, stock.day);
  for (const invalid of [{ delayed: true }, { closing: true }, { priorClose: undefined }, { source: 'finnhub' },
    { priorClose: '2026-12-18T18:00:00Z' }, { priorClose: '2026-12-17T21:00:00Z' }]) {
    const result = valuePortfolio(book, current(invalid), new Map());
    assert.equal(result.applied.get(stock.instrumentId).movement, undefined);
    assert.equal(combinedMovement(rows, result.applied), null);
  }
});

test('a confirmed daily close is comparable during the next session even when no longer a current valuation', () => {
  for (const verifiedClose of [true, false]) {
    const stock = { ...qqq, verifiedClose, priceDate: '2026-12-18' };
    const book = { ...ledger, analysis: { ...ledger.analysis, positions: [stock] } };
    const ticks = new Map([[stock.instrumentId, quote(103, { priorClose: priceAt })]]);
    const { portfolio, applied } = valuePortfolio(book, ticks, new Map());
    assert.equal(applied.get(stock.instrumentId).movement?.change, verifiedClose ? 20 : undefined);
    assert.equal(portfolio.analysis.positions[0].unrealizedPnl, 7.5);
  }
});

test('a published close supersedes regular prints, while an extended minute can be measured from that close', () => {
  const row = { ...qqq, verifiedClose: true, status: 'fresh', priceDate: '2026-12-18' };
  const current = { ...ledger, analysis: { ...ledger.analysis, positions: [row] } };
  const auction = new Map([[row.instrumentId, quote(112, { asOf: '2026-12-18T21:00:02Z', closing: true })]]);
  assert.equal(valuePortfolio(current, auction, new Map()).portfolio, current);
  assert.equal(valueWealth(book, current, auction, new Map()), book);
  const later = new Map([[row.instrumentId, quote(98, { asOf: '2026-12-19T00:21:00Z', session: 'afterhours', priorClose: priceAt })]]);
  const result = valuePortfolio(current, later, new Map());
  assert.deepEqual(result.applied.get(row.instrumentId).movement, { from: priceAt, base: 237.5, change: 7.5 });
  assert.equal(result.portfolio.analysis.positions[0].unrealizedPnl, -5);
  const nextSession = new Map([[row.instrumentId, quote(102, { asOf: '2026-12-21T22:21:00Z', session: 'afterhours', priorClose: priceAt })]]);
  assert.equal(valuePortfolio(current, nextSession, new Map()).applied.get(row.instrumentId).movement, undefined);
});

test('after-hours holdings use the verified closing print until the archived daily close arrives', () => {
  const priorClose = '2026-12-21T21:00:00Z';
  const regularClose = { asOf: '2026-12-21T21:00:02Z', price: 110, source: 'yfinance' };
  const later = quote(108, { asOf: '2026-12-21T21:03:00Z', session: 'afterhours', priorClose, regularClose });
  const read = (row, tick = later) => valuePortfolio({ ...ledger, analysis: { ...ledger.analysis, positions: [row] } },
    new Map([[row.instrumentId, tick]]), new Map());
  const current = read(qqq);
  assert.deepEqual(current.applied.get(qqq.instrumentId).movement, { from: priorClose, base: 275, change: -5 });
  assert.equal(current.portfolio.analysis.positions[0].unrealizedPnl, 20);
  const settled = read({ ...qqq, verifiedClose: true, priceAt: priorClose, priceDate: '2026-12-21', close: 109 });
  assert.equal(settled.applied.get(qqq.instrumentId).movement.change, -2.5);
  assert.equal(read(qqq, { ...later, regularClose: { ...regularClose, source: 'finnhub' } }).applied.get(qqq.instrumentId).movement, undefined);
  assert.equal(read(btc).applied.get(btc.instrumentId).movement, undefined);
});

test('UTC crypto and exchange-close changes never combine across incompatible starting times', () => {
  const stock = { ...qqq, verifiedClose: true, status: 'fresh', priceDate: '2026-12-18' };
  const coin = { ...btc, verifiedClose: true, status: 'fresh', source: 'coinbase', priceAt: '2026-12-21T00:00:00Z', priceDate: '2026-12-20' };
  const rows = [coin, stock];
  const ticks = new Map([[coin.instrumentId, quote(100, { source: 'coinbase_rest' })],
    [stock.instrumentId, quote(101, { priorClose: priceAt })]]);
  const { applied } = valuePortfolio({ ...ledger, analysis: { ...ledger.analysis, positions: rows } }, ticks, new Map());
  assert.deepEqual(combinedMovement([coin], applied), { from: coin.priceAt, base: 23.75, change: 1.25 });
  assert.ok(applied.get(stock.instrumentId).movement);
  assert.equal(combinedMovement(rows, applied), null);
});

test('估值、持仓录入和试算采用相同成本口径，微小数量和未知成本分别处理', () => {
  assert.deepEqual(valuePosition(2.5, 100, 120), {
    marketValue: 300, unrealizedPnl: 50, unrealizedReturnRatio: 0.2,
  });
  assert.deepEqual(valuePosition(0.25, 125, 100), {
    marketValue: 25, unrealizedPnl: -6.25, unrealizedReturnRatio: -0.2,
  });
  for (const cost of [null, 0, -1]) assert.deepEqual(valuePosition(1e-10, cost, 0.5), {
    marketValue: 5e-11, unrealizedPnl: null, unrealizedReturnRatio: null,
  });
});

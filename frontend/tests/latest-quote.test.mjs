import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { isDelayed, newerQuote, quoteAfter, quoteChange, quoteLifetime } = await loadModule('/src/stocks/latestQuote.ts');
const trade = { asOf: '2026-01-05T15:22:00.123456Z', source: 'coinbase', price: 125, dayChangePct: null };
const now = Date.parse(trade.asOf);

test('bad provider clocks and invalid messages cannot freeze the next valid price', () => {
  for (const fields of [
    { asOf: new Date(now + 31_000).toISOString() }, { asOf: 'NaN' }, { asOf: 55 }, { price: -3 },
    { price: 0 }, { price: Infinity }, { price: '3.0' }, { source: '' }, { source: 'demo' },
  ]) {
    assert.equal(newerQuote(trade, { ...trade, ...fields }, now), trade);
    assert.equal(newerQuote(null, { ...trade, ...fields }, now), null);
  }
  assert.equal(newerQuote(trade, { ...trade, asOf: '2026-01-05T15:22:00.123455Z' }, now), trade);
  assert.equal(newerQuote(trade, { ...trade, asOf: '2026-01-05T15:22:00.123457Z', price: 132 }, now).price, 132);
  assert.equal(newerQuote(null, { ...trade, dayChangePct: Infinity }, now).dayChangePct, null);
});

test('old trades do not replace newer history and age into delayed quotes even when the socket is open', () => {
  assert.equal(quoteAfter(trade, '2026-01-05T21:00:00Z'), null);
  assert.equal(quoteAfter(trade, '2026-01-05T00:00:00Z'), trade);
  assert.equal(isDelayed(trade, now + quoteLifetime), false);
  assert.equal(isDelayed(trade, now + quoteLifetime + 1), true);
});

test('only the same exchange and previous UTC close may supply missing crypto returns', () => {
  const baseline = { source: 'coinbase', assetClass: 'crypto', sessionDate: '2026-01-04', close: 100 };
  assert.equal(quoteChange(trade, baseline), 25);
  assert.equal(quoteChange({ ...trade, source: 'coinbase_rest' }, baseline), 25);
  for (const fields of [{ assetClass: 'equity' }, { sessionDate: '2026-01-03' }, { source: 'okx' }, { close: 0 }]) {
    assert.equal(quoteChange(trade, { ...baseline, ...fields }), null);
  }
  assert.equal(quoteChange({ ...trade, dayChangePct: 0 }, baseline), 0);
});

test('only prints close to the exchange close may bridge a lagging archived report', async () => {
  const { isClosingTrade, closingLabel } = await loadModule('/src/stocks/latestQuote.ts');
  const lastClose = '2026-11-27T18:00:00Z';
  const valid = asOf => isClosingTrade({ ...trade, asOf }, lastClose);
  assert.equal(valid('2026-11-27T17:59:57Z'), true);
  assert.equal(valid('2026-11-27T18:00:00Z'), true);
  assert.equal(closingLabel('2026-11-27T17:59:57Z', lastClose), '尾盘成交');
  assert.equal(closingLabel('2026-11-27T18:00:00Z', lastClose), '收市成交');
  assert.equal(valid('2026-11-27T17:58:01Z'), false);
  assert.equal(valid('2026-11-27T18:01:10Z'), false);
  assert.equal(valid('2026-11-25T21:00:00Z'), false);
});

test('duplicate prints do not erase a valid change and extended quotes never count as a closing trade', async () => {
  const { inQuoteSession, isClosingTrade, quoteLabel } = await loadModule('/src/stocks/latestQuote.ts');
  const complete = { ...trade, dayChangePct: 2 };
  assert.equal(newerQuote(complete, trade, now), complete);
  assert.equal(newerQuote(trade, complete, now), complete);
  assert.equal(newerQuote(trade, { ...trade, session: 'weekend' }, now), trade);
  const closing = new Date(Date.now() - 60_000).toISOString();
  const after = { ...trade, asOf: new Date(Date.now() - 40_000).toISOString(), session: 'afterhours' };
  assert.equal(isClosingTrade(after, closing), false);
  assert.equal(inQuoteSession(after, closing, 'afterhours'), true);
  assert.equal(inQuoteSession(after, closing, 'premarket'), false);
  assert.equal(inQuoteSession(after, closing), false);
  assert.equal(inQuoteSession(after), false);
  assert.equal(inQuoteSession({ ...after, asOf: new Date(Date.now() - 95_000).toISOString() },
    new Date(Date.now() - 120_000).toISOString(), 'afterhours'), false);
  assert.equal(quoteLabel({ ...after, polled: true }), '盘后');
});

test('a regular trade cannot supplant the official close for that date, but a later extended price can', () => {
  const print = { ...trade, source: 'yfinance', asOf: '2026-01-05T21:00:07Z' };
  assert.equal(quoteAfter(print, '2026-01-05T21:00:00Z', '2026-01-05'), null);
  const extra = { ...print, session: 'afterhours', asOf: '2026-01-05T21:02:00Z' };
  assert.equal(quoteAfter(extra, '2026-01-05T21:00:00Z', '2026-01-05'), extra);
  assert.equal(quoteAfter(extra, undefined, '2026-01-06'), null);
  assert.equal(quoteAfter(print, undefined, '2026-01-02'), print);
});

test('equity returns require the actual previous trading close, including a weekend or early close', () => {
  const base = { assetClass: 'equity', close: 100, source: 'alpaca_iex',
    sessionDate: '2026-11-27', priorClose: '2026-11-27T18:00:00Z' };
  const print = { ...trade, asOf: '2026-11-30T14:30:01Z', source: 'alpaca_iex' };
  assert.equal(quoteChange(print, base), 25);
  assert.equal(quoteChange({ ...print, source: 'other' }, base), null);
  assert.equal(quoteChange({ ...print, asOf: base.priorClose }, base), null);
  assert.equal(quoteChange({ ...print, session: 'afterhours' }, base), null);
  assert.equal(quoteChange(print, { ...base, priorClose: undefined }), null);
  assert.equal(quoteChange(print, { ...base, sessionDate: '2026-11-25' }), null);
});

test('after-hours movement compares the same NY session close, separately from the daily return', async () => {
  const { afterHoursChange } = await loadModule('/src/stocks/latestQuote.ts');
  const print = { source: 'yfinance', price: 98, dayChangePct: 2.08, session: 'afterhours', asOf: '2026-12-02T00:55:00Z' };
  const baseline = { assetClass: 'equity', close: 100, source: 'yfinance',
    priorClose: '2026-12-01T21:00:00Z', sessionDate: '2026-12-01' };
  assert.equal(quoteChange(print, baseline), 2.08);
  assert.equal(quoteChange({ ...print, dayChangePct: null }, baseline), null);
  assert.equal(afterHoursChange({ ...print, dayChangePct: null }, baseline).pct.toFixed(2), '-2.00');
  for (const change of [{ session: undefined }, { session: 'premarket' }, { asOf: '2026-12-01T20:59:59Z' },
    { asOf: '2026-12-02T22:20:00Z' }, { asOf: 'invalid' }, { price: 0 }, { price: Infinity }]) {
    assert.equal(afterHoursChange({ ...print, ...change }, baseline), null);
  }
  for (const change of [{ source: 'finnhub' }, { sessionDate: '2026-11-30' }, { assetClass: 'crypto' },
    { priorClose: '2026-11-30T21:00:00Z' }, { priorClose: 'invalid' }, { close: 0 }, { close: null }]) {
    assert.equal(afterHoursChange(print, { ...baseline, ...change }), null);
  }
  const early = { ...baseline, priorClose: '2026-11-27T18:00:00Z', sessionDate: '2026-11-27' };
  assert.equal(afterHoursChange({ ...print, asOf: '2026-11-27T18:03:00Z' }, early).pct.toFixed(2), '-2.00');
});

test('a confirmed closing print bridges the daily publication lag without replacing the daily return', async () => {
  const { afterHoursChange } = await loadModule('/src/stocks/latestQuote.ts');
  const baseline = { assetClass: 'equity', source: 'yfinance', close: 96, sessionDate: '2026-11-30',
    priorClose: '2026-12-01T21:00:00Z' };
  const regularClose = { source: 'yfinance', price: 100, asOf: '2026-12-01T21:00:01Z', dayChangePct: 4.167 };
  const print = { source: 'yfinance', price: 98, dayChangePct: 2.08, session: 'afterhours', asOf: '2026-12-02T00:55:00Z' };
  const withClose = { ...print, regularClose };
  const current = Date.parse(print.asOf);
  assert.equal(newerQuote(print, withClose, current), withClose);
  assert.equal(newerQuote(withClose, print, current), withClose);
  assert.equal(newerQuote(withClose, { ...withClose, regularClose: { ...regularClose } }, current), withClose);
  assert.equal(quoteChange(withClose, baseline), 2.08);
  const move = afterHoursChange(withClose, baseline);
  assert.equal(move.date, '2026-12-01');
  assert.equal(move.pct.toFixed(2), '-2.00');
  assert.equal(afterHoursChange(withClose, { ...baseline, sessionDate: '2026-12-01', close: 101 }).close, 101);
  for (const changes of [{ price: 0 }, { price: NaN }, { asOf: 'invalid' }, { source: 'finnhub' },
    { asOf: '2026-12-01T20:59:59Z' }, { asOf: '2026-12-01T21:00:31Z' }]) {
    assert.equal(afterHoursChange({ ...print, regularClose: { ...regularClose, ...changes } }, baseline), null);
  }
  for (const changes of [{ session: 'premarket' }, { asOf: '2026-12-02T22:00:00Z' }, { asOf: '2026-12-01T21:00:00Z' }]) {
    assert.equal(afterHoursChange({ ...withClose, ...changes }, baseline), null);
  }
});

test('only the verified completed session can contribute its closing move to live breadth', async () => {
  const { settledEquityDate } = await loadModule('/src/stocks/latestQuote.ts');
  const session = { isOpen: false, lastClose: '2026-11-27T18:00:00Z' };
  assert.equal(settledEquityDate(session), '2026-11-27');
  assert.equal(settledEquityDate({ ...session, extended: 'afterhours' }), '2026-11-27');
  assert.equal(settledEquityDate({ ...session, extended: 'premarket' }), undefined);
  assert.equal(settledEquityDate({ ...session, isOpen: true }), undefined);
  assert.equal(settledEquityDate(), undefined);
});

test('headlines and chart prices keep meaningful digits for sub-dollar assets', async () => {
  const { formatChange, formatPrice, priceDigits } = await loadModule('/src/shared/price.ts');
  assert.equal(formatChange(-1.23456), '−1.23%');
  assert.equal(formatChange(-.0029), '−0.0029%');
  assert.equal(formatChange(.00009), '+0.0001%');
  assert.equal(formatChange(-0), '0.00%');
  assert.equal(formatChange(NaN), '—');
  assert.equal(formatPrice(674.1499938964844), '674.15');
  assert.equal(formatPrice(45999.5), '45,999.50');
  assert.equal(formatPrice(.0857123456), '0.08571');
  assert.equal(formatPrice(.00000407341), '0.000004073');
  assert.equal(formatPrice(1e-15), '1.000e-15');
  assert.equal(formatPrice(0), '0.00');
  assert.equal(priceDigits(.00000407341), 9);
  for (const value of [null, undefined, NaN, Infinity]) assert.equal(formatPrice(value), '—');
});

test('a closing auction survives navigation and minute expiry, without carrying it to a different session', async () => {
  const { clearRecentPrices, recentPrices, rememberPrices } = await loadModule('/src/stocks/recentQuotes.ts');
  const id = 'XNAS:QQQ';
  const lastClose = '2026-12-01T21:00:00Z';
  const current = Date.parse('2026-12-01T21:15:00Z');
  const regular = { data: { ...trade, asOf: '2026-12-01T21:00:01Z', source: 'yfinance' }, polled: true };
  const extended = { data: { ...regular.data, session: 'afterhours', asOf: '2026-12-01T21:13:00Z' }, polled: true };
  rememberPrices({ id, regular, extended });
  assert.equal(recentPrices(id, current, lastClose).regular, regular);
  assert.equal(recentPrices(id, current, lastClose).extended, undefined);
  assert.equal(recentPrices(id, current).regular, undefined);
  assert.equal(recentPrices(id, current, '2026-11-30T21:00:00Z').regular, undefined);
  rememberPrices({ id, regular: { ...regular, data: { ...regular.data, asOf: '2026-12-01T20:59:59Z' } } });
  assert.equal(recentPrices(id, current, lastClose).regular, undefined);
  clearRecentPrices();
});

test('extended trades keep the newest price and verified comparisons regardless of delivery order', async () => {
  const { mergePrice } = await loadModule('/src/stocks/recentQuotes.ts');
  const id = 'XNAS:QQQ';
  const source = 'yfinance';
  const close = '2026-12-01T21:00:00Z';
  const regularClose = { price: 105, asOf: '2026-12-01T21:00:01Z', dayChangePct: 5, source };
  const minute = { source, price: 108, asOf: '2026-12-01T23:59:00Z', session: 'afterhours', kind: 'minute',
    dayChangePct: 8, previousClose: 100, regularClose };
  const tick = { source, price: 110, asOf: '2026-12-02T00:00:00Z', session: 'afterhours', kind: 'trade', dayChangePct: null };
  const at = Date.parse(tick.asOf);
  const add = (book, quote) => mergePrice(book, quote, quote.kind !== 'trade', close, at);
  for (const first of [minute, { ...minute, asOf: tick.asOf }]) {
    for (const result of [add(add({ id }, first), tick), add(add({ id }, tick), first)]) {
      assert.equal(result.extended.data.price, 110);
      assert.equal(result.extended.polled, false);
      assert.equal(result.extended.data.dayChangePct.toFixed(2), '10.00');
      assert.equal(result.extended.data.asOf, tick.asOf);
      assert.equal(result.extended.data.regularClose, regularClose);
      assert.equal(result.regular.data, regularClose);
      assert.equal(add(result, first), result);
      const later = { ...minute, price: 112, asOf: '2026-12-02T00:01:00Z' };
      assert.equal(mergePrice(result, later, true, close, at + 60_000).extended.data.price, 112);
    }
  }
  const without = add({ id }, tick);
  for (const change of [{ source: 'finnhub' }, { previousClose: null }, { previousClose: 0 }, { previousClose: Infinity },
    { session: 'premarket' }, { asOf: '2026-12-01T00:00:00Z' }, { price: -5 }, { kind: 'fake' }]) {
    assert.equal(add(without, { ...minute, ...change }).extended.data.dayChangePct, null);
  }
  assert.equal(add(without, { ...regularClose, source: 'finnhub' }).extended.data.regularClose, undefined);
  assert.equal(add(without, regularClose).extended.data.regularClose, regularClose);
});

test('a tab retains only recent prices, scoped to instrument and feed configuration', async () => {
  const { clearRecentPrices, recentPrices, rememberPrices } = await loadModule('/src/stocks/recentQuotes.ts');
  const regular = { data: trade, polled: false };
  const id = 'CRYPTO:BTC-USD';
  rememberPrices({ id, regular });
  assert.equal(recentPrices(id, now + 10_000).regular, regular);
  assert.equal(recentPrices('CRYPTO:BTC-USDT', now).regular, undefined);
  assert.equal(recentPrices(id, now - 45_000).regular, undefined);
  assert.equal(recentPrices(id, now + 90_001).regular, undefined);
  for (let i = 0; i < 130; i++) rememberPrices({ id: String(i), regular });
  assert.equal(recentPrices(id, now).regular, undefined);
  assert.equal(recentPrices('129', now).regular, regular);
  clearRecentPrices();
  assert.equal(recentPrices('129', now).regular, undefined);
});

test('the vendor daily change and a separately verifiable close can disagree without changing the vendor price', async () => {
  const { quoteMovement } = await loadModule('/src/stocks/latestQuote.ts');
  const basis = { assetClass: 'equity', source: 'yfinance', close: 677.9, sessionDate: '2026-12-18', priorClose: '2026-12-18T21:00:00Z' };
  const quote = { price: 675.9899, asOf: '2026-12-21T18:20:38Z', source: 'yfinance', dayChangePct: -0.10771 };
  const result = quoteMovement(quote, basis);
  assert.equal(result.pct, -0.10771);
  assert.equal(result.reported, true);
  assert.equal(result.comparison.close, 677.9);
  assert.equal(result.comparison.pct.toFixed(2), '-0.28');
  assert.equal(quoteMovement({ ...quote, dayChangePct: null }, basis).pct, result.comparison.pct);
  assert.equal(quoteMovement({ ...quote, dayChangePct: 0 }, basis).pct, 0);
  assert.equal(quoteMovement({ ...quote, session: 'afterhours' }, basis).comparison, null);
  assert.equal(quoteMovement({ ...quote, source: 'finnhub' }, basis).comparison, null);
  assert.equal(quoteMovement({ ...quote, dayChangePct: null }, { ...basis, close: Number.MIN_VALUE }), null);
});

test('after-hours compares a separate daily archive only on the exchange preceding close, including after UTC midnight', async () => {
  const { afterHoursDayComparison } = await loadModule('/src/stocks/latestQuote.ts');
  const quote = { source: 'yfinance', price: 676.86, session: 'afterhours', asOf: '2026-12-22T00:18:09Z' };
  const previous = { sessionDate: '2026-12-18', close: 677.90 };
  const today = { sessionDate: '2026-12-21', close: 677.99 };
  const session = { extended: 'afterhours', previousSessionClose: '2026-12-18T21:00:00Z', lastClose: '2026-12-21T21:00:00Z' };
  const archive = { source: 'yfinance', closeHistory: [previous, today] };
  for (const closeHistory of [[previous], [previous, today]]) {
    const move = afterHoursDayComparison(quote, { ...archive, closeHistory }, session);
    assert.equal(move.date, previous.sessionDate);
    assert.equal(move.close, previous.close);
    assert.equal(move.pct.toFixed(2), '-0.15');
  }
  for (const closeHistory of [[today], [previous, previous], [{ ...previous, close: NaN }], []]) {
    assert.equal(afterHoursDayComparison(quote, { ...archive, closeHistory }, session), null);
  }
  for (const change of [{ source: 'other' }, { session: 'premarket' }, { asOf: '2026-12-21T20:56:00Z' },
    { asOf: '2026-12-22T21:10:00Z' }]) {
    assert.equal(afterHoursDayComparison({ ...quote, ...change }, archive, session), null);
  }
  assert.equal(afterHoursDayComparison(quote, archive, { ...session, previousSessionClose: session.lastClose }), null);
  assert.equal(afterHoursDayComparison(quote, archive, undefined), null);
});

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { matchesMarket, mergeDetail, mergeMarketFeed, olderOutcome } = await loadModule('/src/prediction-markets/quoteState.ts');
const stamp = second => '2026-12-11T14:31:' + String(second).padStart(2, '0') + 'Z';
const first = { assetId: '1', label: 'Yes', method: 'midpoint', price: .4, impliedProbability: .4, asOf: stamp(8) };
const second = { ...first, assetId: '2', label: 'No', price: .6, impliedProbability: .6 };
const market = { conditionId: '0xaa', outcomeLabels: ['Yes', 'No'], outcomes: [first, second],
  source: 'polymarket', tradingStatus: 'open', resolutionStatus: 'pending', rulesText: '按公告', clarifications: ['含补充'] };
const feed = (...outcomes) => ({ type: 'quotes', outcomes });
const resolved = { type: 'resolved', winningOutcome: 'Yes', resolvedAt: stamp(38) };

test('market detail keeps outcomes and payouts tied to the requested binary question', () => {
  assert.equal(matchesMarket(market, '0xAA'), true);
  for (const fields of [
    { conditionId: '0x12' }, { outcomes: [second, first] }, { outcomes: [first] }, { outcomes: [null, second] },
    { outcomes: [{ ...first, asOf: 'bad clock' }, second] }, { outcomes: [{ ...first, impliedProbability: 2 }, second] },
    { settlementResult: { winningOutcome: 'Yes', payouts: [{ label: 'No', fraction: .5 }, { label: 'Yes', fraction: .5 }] } },
    { settlementResult: { winningOutcome: 'unknown', payouts: null } },
  ]) assert.equal(matchesMarket({ ...market, ...fields }, '0xaa'), false);
});

test('sockets without a book timestamp use capture time and reject crossed identities or unrelated winners', () => {
  const initial = feed(first, second);
  const late = { ...first, price: .13, impliedProbability: .13 };
  for (const next of [
    feed({ ...late, asOf: stamp(5) }), feed({ ...late, asOf: null }), feed({ ...late, assetId: '2' }),
    feed({ ...late, label: 'No' }), feed({ ...late, lastTradePrice: -1 }), feed({ ...late, asOf: 'bad time' }),
    { ...resolved, winningOutcome: 'void' }, { ...resolved, resolvedAt: 'bad time' }, {}, null,
  ]) {
    const result = mergeMarketFeed(market, initial, next);
    assert.equal(result.type, 'quotes');
    assert.deepEqual(result.outcomes.map(item => item.price), [.4, .6]);
  }
  assert.ok(olderOutcome({ ...late, asOf: stamp(4) }, first));
  assert.equal(mergeMarketFeed(market, initial, resolved), resolved);
  assert.equal(mergeMarketFeed(market, resolved, initial), resolved);
});

test('trade and order book clocks advance independently and an older trade never overrides a newer one', () => {
  const quote = (book, trade, price) => ({ ...first, method: 'last_trade', bookAt: stamp(book), tradeAt: stamp(trade),
    lastTradePrice: price, price, impliedProbability: price, asOf: stamp(Math.max(book, trade)) });
  const initial = feed(quote(12, 11, .46));
  const updated = mergeMarketFeed(market, initial, feed(quote(14, 9, .33)));
  const newest = mergeMarketFeed(market, updated, feed(quote(13, 16, .51)));
  assert.equal(updated.outcomes[0].bookAt, stamp(14));
  assert.equal(updated.outcomes[0].price, .46);
  assert.equal(newest.outcomes[0].bookAt, stamp(14));
  assert.equal(newest.outcomes[0].tradeAt, stamp(16));
  assert.equal(newest.outcomes[0].price, .51);
});

test('missing rules and late open snapshots cannot erase the settlement', () => {
  const settled = mergeDetail(market, { ...market, resolutionStatus: 'settled', tradingStatus: 'closed',
    settlementResult: { ...resolved, payouts: null }, rulesText: null, clarifications: null });
  assert.equal(settled.rulesText, market.rulesText);
  assert.deepEqual(settled.clarifications, market.clarifications);
  assert.equal(mergeDetail(settled, market), settled);
});

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const {
  cohort, divergence, judgmentHorizon, judgmentStatus, lead, matchesCheck, pct, sampleCsv, sameDirection,
} = await loadModule('/src/stocks/judgmentMetrics.ts');

const positive = {
  current: { direction: 'bullish', trend: 'bullish', strength: 'bullish', operations: 'bullish', valuation: 'bullish' },
  financials: { operatingChange: 11, cashChange: -22 },
  accuracy: { bullish: { count: 20, hits: 1 }, bearish: { count: 24, hits: 10 } },
  recent: { bullish: { count: 3, hits: 3 }, bearish: { count: 15, hits: 8 } },
};

test('research filters do not select by hit rate or convert missing inputs into neutral', () => {
  assert.equal(judgmentHorizon('5'), 5);
  assert.equal(judgmentHorizon('60'), 60);
  for (const h of ['1', '15', '20', '-5', '60.00', '', null]) assert.equal(judgmentHorizon(h), 20);
  assert.equal(sameDirection(positive, true).count, 3);
  assert.ok(matchesCheck(positive, false, 'supported'));
  assert.ok(matchesCheck(positive, true, 'scarce'));
  assert.ok(!matchesCheck(positive, true, 'supported'));
  assert.ok(matchesCheck(positive, true, 'divergence'));
  assert.ok(matchesCheck(positive, false, 'unanimous'));
  assert.ok(!matchesCheck(positive, false, 'opposed'));
  const neutral = { ...positive, current: { ...positive.current, direction: 'neutral', valuation: 'bearish' } };
  assert.ok(matchesCheck(neutral, false, 'opposed'));
  assert.ok(!matchesCheck(neutral, false, 'scarce'));
  assert.equal(sameDirection(neutral, false), null);
  assert.match(judgmentStatus(neutral), /经营与估值方向相反/);
  assert.equal(pct(null), '—');
  assert.equal(pct(0), '0.0%');
  assert.equal(lead({ accuracy: { ratePct: 0 }, alwaysUp: { ratePct: 70 } }), -70);
  assert.equal(lead({ accuracy: { ratePct: null }, alwaysUp: { ratePct: 70 } }), null);
  assert.equal(divergence({ cashChange: null, operatingChange: -5 }), '');
  for (const key of ['supported', 'scarce', 'unanimous', 'opposed', 'divergence']) {
    assert.equal(matchesCheck({ ...positive, current: null }, false, key), false);
    assert.equal(matchesCheck({ ...positive, current: { ...positive.current, issue: 'stale' } }, false, key), false);
  }
});

test('cohorts exclude crossing periods and neutral never becomes a miss', () => {
  const a = { call: { sessionDate: '2021-11-01', direction: 'bearish' }, endDate: '2021-11-30', correct: true };
  const b = { call: { sessionDate: '2021-12-15', direction: 'bullish' }, endDate: '2022-01-10', correct: false };
  const c = { call: { sessionDate: '2022-02-15', direction: 'neutral' }, endDate: '2022-03-04', correct: null };
  const d = { call: { sessionDate: '2022-04-01', direction: 'bullish' }, endDate: '2022-05-01', correct: false };
  const review = { boundary: '2022-01-01', samples: [d, c, b, a] };
  assert.deepEqual(cohort(review, 'early', 'decisions'), [a]);
  assert.deepEqual(cohort(review, 'recent', 'wrong'), [d]);
  assert.deepEqual(cohort(review, 'recent', 'neutral'), [c]);
  assert.deepEqual(cohort(review, 'full', 'wrong'), [d, b]);
  assert.deepEqual(cohort(review, 'full', 'decisions'), [d, b, a]);
  assert.deepEqual(cohort(review, 'full', 'bearish'), [a]);
});

test('matching requires four nonmissing votes, keeps errors, excludes stale data and never peeks at returns', () => {
  const call = { ...positive.current, sessionDate: '2022-03-01' };
  const yes = { call, endDate: '2022-03-30', correct: true };
  const no = { ...yes, call: { ...call, sessionDate: '2021-12-15' }, correct: false };
  const other = ['trend', 'operations', 'valuation', 'strength'].map(key => ({ ...yes, call: { ...call, [key]: 'neutral' } }));
  const review = { boundary: '2022-01-01', samples: [yes, no, ...other] };
  assert.deepEqual(cohort(review, 'full', 'matched', call), [yes, no]);
  assert.deepEqual(cohort(review, 'recent', 'matched', call), [yes]);
  for (const bad of [undefined, { ...call, issue: 'stale' }, { ...call, operations: null }]) {
    assert.deepEqual(cohort(review, 'full', 'matched', bad), []);
  }
});

test('CSV has a fixed schema, excludes private attributes and cannot activate formula-like text', () => {
  const csv = sampleCsv([{
    call: { ...positive.current, financialDate: '2024-02-01', sessionDate: '2024-02-03', close: 12.34 },
    endDate: '=ABC(),@danger', returnPct: -2.5, correct: false, note: 'private note',
  }], { '2024-02-01': { end: '2023-12-31', url: 'https://example.org/', eps: 2 } });
  assert.ok(csv.startsWith('\uFEFF'));
  const [header, line] = csv.trim().split('\r\n');
  assert.equal(header.split(',').length, line.split(',').length);
  assert.match(line, /'=ABC\(\) @danger/);
  assert.match(line, /,-2\.5,/);
  assert.doesNotMatch(line, /private|https/);
});

test('short diagnostics separate a market rally, entry gap, adverse high and costs without relabeling a hit', () => {
  const call = { sessionDate: '2025-04-01', close: 110, direction: 'bearish' };
  const failed = { call, correct: false, returnPct: 0, highPct: 10, spyReturnPct: 2,
    endClose: 100, entryOpen: 100, entryDate: '2025-04-02', endDate: '2025-05-02' };
  const marginal = { ...failed, correct: true, returnPct: -.43, endClose: 99.57 };
  const earned = { ...marginal, returnPct: -.45, endClose: 99.55, highPct: 8 };
  const wrongLong = { ...failed, call: { ...call, direction: 'bullish' } };
  const unpriced = { ...failed, correct: null };
  const review = { boundary: '2022-01-01', samples: [failed, marginal, earned, wrongLong, unpriced] };
  for (const k of ['bearMiss', 'bearLag', 'bearRally', 'bearGap']) assert.deepEqual(cohort(review, 'recent', k), [failed]);
  assert.deepEqual(cohort(review, 'full', 'bearFees'), [marginal]);
  assert.deepEqual(cohort(review, 'full', 'bearJump'), [failed, marginal]);
  assert.deepEqual(cohort(review, 'full', 'right'), [marginal, earned]);
  assert.deepEqual(cohort(review, 'early', 'bearMiss'), []);
});

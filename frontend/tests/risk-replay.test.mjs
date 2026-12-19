import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { cashReplay, summarizeReturns, attributeWindow, attributionWindows, rateWindow } = await server.ssrLoadModule('/src/research/riskReplay.ts');

const near = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-9, actual + ' vs ' + expected);

function group(a, b, first = 50) {
  return {
    assetClass: 'equity', issue: null,
    path: [null, ...a.map((r, i) => (r * first + b[i] * (100 - first)) / 100)].map((changePct, i) =>
      ({ changePct, sessionDate: new Date(Date.UTC(2025, 0, i + 1)).toISOString().slice(0, 10) })),
    members: [
      { instrumentId: 'A', weightPct: first, dailyReturnsPct: a },
      { instrumentId: 'B', weightPct: 100 - first, dailyReturnsPct: b },
    ],
  };
}

test('removing a hedge can increase risk and change the weakest day', () => {
  const g = group([-3, 3, 1], [3, -3, -1], 60);
  const result = cashReplay(g, 'A', 100);
  near(result.correlation, -1);
  near(result.effectiveCount, 1 / .52);
  near(result.cashPct, 60);
  near(result.retainedPct, 0);
  assert.ok(result.after.volatility > result.before.volatility);
  assert.equal(result.before.worstIndex, 1);
  assert.equal(result.after.worstIndex, 2);
  near(result.beforeWorstReplayed, 1.2);
  assert.deepEqual(cashReplay(g, 'B', 0).after, result.before);
  assert.equal(cashReplay(group([2, 2], [1, -2]), 'A', 50).correlation, null);
});

test('declines to replay mismatched, incomplete or invalid histories', () => {
  const g = group([2, 1], [-5, -1]);
  for (const shift of [-1, 101, NaN, Infinity]) assert.equal(cashReplay(g, 'B', shift), null);
  for (const breakIt of [
    v => { v.path[1].changePct = 0; }, v => { v.issue = 'short_history'; },
    v => { v.members[0].weightPct = 49; }, v => { v.members[1].dailyReturnsPct = null; },
    v => { v.members[1].instrumentId = 'A'; }, v => { v.members[0].dailyReturnsPct.pop(); },
    v => { v.path[1].sessionDate = v.path[2].sessionDate; },
  ]) {
    const v = structuredClone(g);
    breakIt(v);
    assert.equal(cashReplay(v, 'A', 50), null);
  }
  assert.equal(cashReplay(group([-100, 1], [10, 1]), 'A', 90), null);
  assert.equal(cashReplay(g, 'missing', 20), null);
  assert.equal(summarizeReturns([1, NaN], 252), null);
});

test('compares 180 deterministic paths to simple wealth and independent variance arithmetic', () => {
  let state = 1031;
  function randomMove() {
    state = (state * 48271) % 2147483647;
    return state / 2147483647 * 16 - 8;
  }
  for (const n of [20, 60, 120]) {
    for (let k = 0; k < 60; k++) {
      const a = Array.from({ length: n }, randomMove);
      const b = Array.from({ length: n }, randomMove);
      const g = group(a, b, 25);
      if (k % 2) g.assetClass = 'crypto';
      const pct = k * 100 / 60;
      const result = cashReplay(g, 'B', pct);
      const changes = a.map((r, i) => r / 4 + b[i] * .75 * (60 - k) / 60);
      let wealth = 1, high = 1, sum = 0, squares = 0;
      for (const [i, change] of changes.entries()) {
        sum += change;
        squares += change * change;
        wealth *= 1 + change / 100;
        high = Math.max(high, wealth);
        near(result.after.drawdowns[i + 1], 100 * (wealth / high - 1));
      }
      near(result.after.drawdown, Math.min(...result.after.drawdowns));
      near(result.after.cumulative, (wealth - 1) * 100);
      near(result.after.volatility, Math.sqrt((squares - sum * sum / n) / (n - 1) * (k % 2 ? 365 : 252)));
      const tail = changes.sort((x, y) => x - y).slice(0, n / 20);
      near(result.after.tail, tail.reduce((s, r) => s + r, 0) / tail.length);
    }
  }
});


test('reinvestment links the contributions across closes, excluding the return to the base close', () => {
  const g = group([45, -50, 0], [-5, 0, 100]);
  const result = attributeWindow(g, 1, 3);
  near(result.changePct, 12.5);
  near(result.rows[0].contributionPp, -25);
  near(result.rows[1].contributionPp, 37.5);
  near(result.rows[1].changePct, 100);
  near(attributeWindow(g, 2, 3).rows[1].contributionPp, 50);
  for (const [a, b] of [[1, 1], [2, 1], [-1, 2], [2, 4], [1.5, 3], [NaN, 2]]) {
    assert.equal(attributeWindow(g, a, b), null);
  }
  g.path[2].changePct = -30;
  assert.equal(attributeWindow(g, 1, 3), null);
});

test('only matching reaction windows are labelled as events, with and without D0', () => {
  const g = group([-10, 20, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0]);
  const dates = g.path.map(p => p.sessionDate);
  const event = { baseDate: dates[0], dayZero: dates[1], returnD0Pct: -5, returnD5Pct: 4.5 };
  Object.assign(g, {
    peakDate: dates[0], troughDate: dates[1], recoveryDate: dates[2], maxDrawdownPct: -5,
    worstDay: dates[1], worstReturnPct: -5,
    fomcReactions: [{ ...event, dayFive: dates[6], afterD0Pct: 10 }],
    cpiReactions: [{ ...event, referenceMonth: '2024-12' }],
  });
  const windows = attributionWindows(g);
  assert.deepEqual(windows.map(w => [w.start, w.end]), [
    [0, 1], [1, 2], [0, 1], [0, 6], [0, 1], [0, 6], [1, 6], [0, 1], [0, 6], [1, 6],
  ]);
  const moves = windows.map(w => attributeWindow(g, w.start, w.end).changePct);
  [-5, 10, -5, 4.5, -5, 4.5, 10, -5, 4.5, 10].forEach((n, i) => near(moves[i], n));
  g.cpiReactions[0].returnD5Pct = null;
  g.fomcReactions[0].dayFive = dates[5];
  assert.equal(attributionWindows(g).length, 6);
  g.maxDrawdownPct = -10;
  assert.ok(!attributionWindows(g).some(w => w.label === '最大回撤'));
});

test('checks every subwindow against marked-to-market positions reset to target weights', () => {
  const a = Array.from({ length: 60 }, (_, i) => 5 * Math.cos(i * .31));
  const b = a.map((_, i) => -7 * Math.sin(i * .29));
  for (const pct of [7, 43, 91]) {
    const g = group(a, b, pct);
    for (let start = 0; start < a.length; start++) {
      let cash = 100, first = 0, second = 0;
      for (let i = start; i < a.length; i++) {
        const x = cash * pct / 100, y = cash - x;
        const totalX = x * (1 + a[i] / 100), totalY = y * (1 + b[i] / 100);
        first += totalX - x;
        second += totalY - y;
        cash = totalX + totalY;
        const result = attributeWindow(g, start, i + 1);
        near(result.changePct, cash - 100);
        near(result.rows.find(m => m.instrumentId === 'A').contributionPp, first);
        near(result.rows.find(m => m.instrumentId === 'B').contributionPp, second);
      }
    }
  }
});


function withRates() {
  const a = [...Array(20).fill(.1), 10, -5];
  const g = { ...group(a, a), demo: false, currency: 'USD' };
  g.rateCheckpoints = g.path.map((row, i) => ({
    sessionDate: row.sessionDate, nominalPct: i <= 20 ? 4 : i === 21 ? 4.03 : 3.99,
    realPct: i <= 20 ? 2 : i === 21 ? 2.05 : 2.06,
    paired: i, issue: i < 20 ? 'short_history' : null, fit: i < 20 ? null : {
      start: g.path[0].sessionDate, through: row.sessionDate, interceptPp: i === 20 ? .1 : -1,
      realPer10Bp: i === 20 ? 2 : -50, compensationPer10Bp: 3,
      rSquared: .5, realRangeBp: [-4, 4], compensationRangeBp: [-8, 8],
    },
  }));
  return g;
}

test('rate decomposition locks the base fit and allocates prior NAV to the four terms', () => {
  const g = withRates();
  const result = rateWindow(g, 20, 22);
  assert.equal(result.issue, null);
  near(result.real, 6);
  near(result.nominal, -1);
  near(result.compensation, -7);
  const { actualRate, trend, spread, remainder, outside, changePct } = result.parts;
  near(actualRate, 1 + .2 * 1.1);
  near(trend, .21);
  near(spread, -.6 - 1.5 * 1.1);
  near(changePct, 4.5);
  near(actualRate + trend + spread + remainder, changePct);
  assert.equal(outside, 1);
  g.rateCheckpoints[21].fit.realPer10Bp = 1e6;
  assert.deepEqual(rateWindow(g, 20, 22), result);
});

test('rate decomposition never borrows another close or estimates on subsequent observations', () => {
  const g = withRates();
  assert.equal(rateWindow(g, 19, 22).issue, 'short_history');
  g.rateCheckpoints[20].fit.through = g.path[21].sessionDate;
  assert.equal(rateWindow(g, 20, 22).issue, 'invalid');
  for (const mutate of [
    h => { h.demo = true; }, h => { h.currency = 'EUR'; }, h => { h.assetClass = 'crypto'; },
    h => { h.rateCheckpoints.pop(); }, h => { h.rateCheckpoints.push(h.rateCheckpoints[20]); },
    h => { h.path[22].changePct++; }, h => { h.rateCheckpoints[21].nominalPct = NaN; },
  ]) {
    const h = withRates();
    mutate(h);
    assert.equal(rateWindow(h, 20, 22), null);
  }
  const h = withRates();
  h.rateCheckpoints.splice(21, 1);
  const rates = rateWindow(h, 20, 22);
  assert.equal(rates.issue, 'gap');
  assert.equal(rates.parts, null);
  near(rates.real, 6);
});

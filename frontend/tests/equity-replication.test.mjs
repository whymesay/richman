import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { includesShort, matchesResult, methodKeys, stableYears } = await loadModule('/src/stocks/validation/breadth/replication.ts');
const asset = async name => JSON.parse(await readFile(new URL('../src/stocks/validation/data/replication/' + name + '.json', import.meta.url)));
const r = await asset('overview');
const dir = await asset('issuers');
const waiting = await asset('waiting');
const paths = await asset('paths');
const rows = (await Promise.all(r.years.map(s => asset('shorts-' + s.year)))).flat();
const complete = rows.filter(t => !r.gapDates.includes(t[1]));
const approx = (v, w) => assert.ok(Math.abs(v-w) < 1e-6, v + ' != ' + w);

test('additional companies and dates are distinct, public, and reported before the decision', async () => {
  const first = JSON.parse(await readFile(new URL('../src/stocks/validation/data/breadth/directory.json', import.meta.url)));
  const used = new Set(first.map(i => i.cik));
  assert.equal(Object.keys(dir).length, 1301);
  assert.equal(new Set(Object.values(dir).map(f => f[0])).size, 1301);
  assert.equal(Object.values(dir).filter(f => used.has(f[0])).length, 0);
  assert.equal(r.periods.length, 87);
  assert.equal(r.cover.quotas.length, 174);
  assert.equal(r.cover.quotas.reduce((s, q) => s + q.n, 0), r.cover.eligible);
  assert.equal(r.audit.training.rows, 15051);
  assert.equal(r.audit.releases, 29);
  for (const fit of Object.values(r.models)) {
    assert.ok(fit.end < fit.year + '-01-01');
    assert.equal(Object.keys(fit.weights).length, 13);
  }
  for (const t of rows) {
    assert.ok(t[1] > t[11] && t[1] > t[13] && t[28] <= t[1]);
    assert.ok(t[1] < t[9] && t[9] < t[10] && t[10] <= r.end);
    assert.ok(t[17] < t[16] && t[16] < t[1]);
    assert.ok(Math.abs(t[15]) <= 2.000001);
    assert.equal(t.length, 31);
    assert.equal(t[5] == null, t[8] == null);
    assert.equal(t[5] == null, !paths[t[0]+t[1]]);
    assert.equal(t[5] == null, !!t[30]);
  }
});

test('same long and short counts in every group, coverage and recall from the actual short records', () => {
  assert.equal(new Set(rows.map(t => t[0]+t[1])).size, rows.length);
  for (const q of r.cover.quotas) {
    assert.deepEqual(q.original, q.fixed);
    assert.deepEqual(q.original, q.yearly);
    const subset = rows.filter(t => t[1] === q.day && dir[t[0]][2] === q.group);
    for (const method of methodKeys) {
      assert.equal(subset.filter(t => includesShort(t, method)).length, q[method][0]);
    }
  }
  for (const method of methodKeys) {
    const calls = rows.filter(t => includesShort(t, method));
    assert.equal(new Set(calls.map(t => t[0])).size, r.breadth[method]);
    assert.equal(calls.length, r.bounds[method].bear.n);
    assert.equal(calls.filter(t => matchesResult(t, 'hit')).length, r.bounds[method].bear.hits);
    assert.equal(calls.filter(t => matchesResult(t, 'missing')).length, r.bounds[method].bear.unknown);
    const priced = complete.filter(t => includesShort(t, method));
    const s = r.shorts[method];
    for (const [k, field] of [['rally', 'missInRally'], ['costly','hitButLoss'], ['profit','profit'], ['missed','miss']]) {
      assert.equal(priced.filter(t => matchesResult(t, k)).length, s[field]);
    }
    assert.equal(priced.filter(t => paths[t[0]+t[1]][0] >= 10).length, r.pathRisk[method].spike.n);
    approx(s.meanPct, priced.reduce((sum, t) => sum + t[8], 0) / priced.length);
    approx(r.all[method].bearRecallPct, 100*s.hits/r.all.down);
    approx(r.contributions[method].mean, r.contributions[method].bullish + r.contributions[method].bearish);
  }
  assert.equal(complete.filter(t => includesShort(t, 'added')).length, complete.filter(t => includesShort(t, 'removed')).length);
});

test('costs, paths, uncertainty, and reported gate decisions stay consistent', () => {
  for (const key of ['base','zero','stress']) {
    const last = r.curves[key].at(-1);
    assert.equal(r.curves[key].length, 87);
    assert.equal(last[0], r.end);
    r.curvesOrder.forEach((k, i) => approx(last[i+1], r.costs[key][k]));
  }
  for (const key of Object.keys(r.costs.base)) {
    assert.ok(r.costs.stress[key] < r.costs.base[key]);
    assert.ok(r.costs.base[key] < r.costs.zero[key]);
  }
  for (const k of ['fixed', 'yearly']) {
    const s = stableYears(r, k), gates = r.gates[k];
    assert.equal(gates.direction.years, s.direction >= 6);
    assert.equal(gates.profits.years, s.ahead >= 6);
    assert.equal(gates.passed, [...Object.values(gates.direction), ...Object.values(gates.profits)].every(Boolean));
    if (r.diagnosticOnly) assert.equal(gates.passed, false);
    for (const ci of Object.values(r.intervals[k].returns)) assert.equal(ci.valid, 10000);
  }
  for (const test of Object.values(r.evidence)) {
    assert.equal(test.supported, test.auc.low > 50 && test.effect.low > 0);
  }
});

test('future rows have no label and keep the same group quotas', () => {
  assert.equal(r.forward.n, waiting.length);
  assert.ok(r.forward.signal > r.end && r.forward.signal < r.forward.entry);
  for (const t of waiting) {
    assert.ok(t.filed < r.forward.signal && t.holdingFiled < r.forward.signal);
    assert.ok(!('move' in t || 'status' in t || 'exit' in t || 'dividendPct' in t));
  }
  for (const g of ['A','B']) {
    for (const side of ['bullish','bearish','neutral']) {
      const counts = methodKeys.map(k => waiting.filter(t => t.group === g && t[k] === side).length);
      assert.equal(new Set(counts).size, 1);
    }
  }
});

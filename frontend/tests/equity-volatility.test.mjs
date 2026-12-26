import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { outcome } = await loadModule('/src/stocks/validation/breadth/selection.ts');
const { matchesResult } = await loadModule('/src/stocks/validation/breadth/replication.ts');
const asset = async name => JSON.parse(await readFile(new URL('../src/stocks/validation/data/' + name + '.json', import.meta.url)));
const review = await asset('volatility/exposure');
const risk = await asset('volatility/readings');
const iwm = await asset('replication/overview');
const positions = { spike: 'spike', gain: 'largeGain', loss: 'tail', miss: 'missed' };
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-7);

for (const [sample, directory] of [['small', 'breadth'], ['iwm', 'replication']]) {
  test(sample + ' risk indicators reproduce same-day pairs and the exact original short filters', async () => {
    const master = sample === 'small';
    const years = master ? (await asset('breadth/summary')).overall.years : iwm.years;
    const rows = (await Promise.all(years.map(y => asset(directory + '/shorts-' + y.year)))).flat()
      .filter(r => r[2] === 'bearish' && (master || !iwm.gapDates.includes(r[1])));
    const paths = await asset(directory + '/paths');
    const readings = risk[sample];
    const index = r => r[0]+r[1];
    const v = r => readings[index(r)];
    const stats = review[sample];
    assert.equal(rows.length, stats.n);
    assert.equal(stats.missing, 0);
    assert.ok(rows.every(r => Number.isFinite(v(r)) && v(r) >= 0));
    if (!master) rows.forEach(r => near(v(r), 100*r[18]));
    const dates = Object.groupBy(rows, r => r[1]);
    for (const [event, choice] of Object.entries(positions)) {
      const flag = master ? r => outcome(r, choice, paths[index(r)])
        : choice === 'spike' ? r => paths[index(r)][0] >= 10 : r => matchesResult(r, choice);
      const expected = stats.events[event];
      assert.equal(rows.filter(flag).length, expected.n);
      const daily = Object.values(dates).flatMap(group => {
        const yes = group.filter(flag), no = group.filter(r => !flag(r));
        if (!yes.length || !no.length) return [];
        const pairs = yes.flatMap(a => no.map(b => v(a) === v(b) ? .5 : Number(v(a) > v(b))));
        return [pairs.reduce((a, b) => a+b, 0) / pairs.length];
      });
      assert.equal(daily.length, expected.dates);
      near(expected.point, 100 * daily.reduce((a, b) => a+b, 0) / daily.length);
      assert.equal(expected.valid, 10000);
      if (event === 'miss') assert.ok(expected.low < 50 && expected.high > 50);
    }
    const waiting = await asset(directory + (master ? '/snapshot' : '/waiting'));
    assert.equal(Object.keys(readings).length, rows.length + waiting.length);
    for (const r of waiting) {
      const k = master ? index(r) : r.symbol + iwm.forward.signal;
      assert.ok(Object.hasOwn(readings, k));
      if (!master && r.idio63 != null) near(readings[k], 100*r.idio63);
    }
  });
}

test('no hypothetical missing price enters the IWM portfolio or flips the verdict', () => {
  const { limit } = review;
  assert.equal(iwm.diagnosticOnly, true);
  assert.equal(iwm.missing.length, 1);
  assert.equal(iwm.missing[0].symbol, limit.symbol);
  assert.equal(iwm.missing[0].signal, limit.signal);
  assert.equal(iwm.missing[0].fixed, 'bearish');
  near(limit.maxNetPct, (100 + iwm.costs.base.fixed) * (1 + limit.maxPeriodPct / 100) - 100);
  for (const fund of Object.values(limit.funds)) {
    assert.ok(fund.netPct > limit.maxNetPct && fund.grossRequiredPct > 100);
    const adjusted = limit.maxPeriodPct + (fund.grossRequiredPct - 100)/limit.names;
    near(fund.netPct, (100 + iwm.costs.base.fixed) * (1 + adjusted/100) - 100);
  }
});

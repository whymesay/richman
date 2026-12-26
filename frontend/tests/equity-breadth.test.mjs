import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { outcome, compareRows, hasDirection, readings } = await loadModule('/src/stocks/validation/breadth/selection.ts');
const { boundText, range, resultCount } = await loadModule('/src/stocks/validation/breadth/model.ts');
const asset = async name => JSON.parse(await readFile(new URL('../src/stocks/validation/data/breadth/' + name + '.json', import.meta.url)));
const r = await asset('summary');
const dir = await asset('directory');
const rows = (await Promise.all(r.overall.years.map(y => asset('shorts-' + y.year)))).flat();
const waiting = await asset('snapshot');
const group = Object.fromEntries(dir.map(i => [i.symbol, i.group]));

test('published coverage retains identical short and long counts on every date in both independent issuer groups', () => {
  assert.equal(new Set(dir.map(i => i.cik)).size, 674);
  assert.equal(Object.keys(group).length, 674);
  assert.equal(dir.filter(i => i.count).length, 335);
  assert.equal(r.cover.quotas.length, 144);
  assert.equal(r.cover.eligible, 11365);
  assert.equal(r.cover.missing, 0);
  assert.equal(r.audit.completeDates, 72);
  assert.equal(new Set(rows.map(i => i[0]+i[1])).size, 2453);
  for (const item of r.cover.quotas) {
    assert.deepEqual(item.original, item.candidate);
    const chosen = rows.filter(t => t[1] === item.day && group[t[0]] === item.group);
    for (const [index, key] of [[2, 'original'], [3, 'candidate']]) {
      assert.equal(chosen.filter(t => t[index] === 'bearish').length, item[key][0]);
    }
  }
  assert.deepEqual(resultCount(r), { accuracy: 2, returns: 1, years: 6 });
  assert.equal(r.passed, false);
  assert.equal(r.gates.improved, false);
  assert.equal(r.gates.outperformed, false);
});

test('timing, dividend and borrowing costs reconcile to direction and all short outcomes', () => {
  for (const key of ['original','candidate']) {
    const sample = rows.filter(t => hasDirection(t, key));
    const stats = r.overall.shorts[key];
    assert.equal(sample.length, 1430);
    for (const [kind, field] of [['rally','missInRally'], ['lag','missButLag'], ['costly','hitButLoss'],
      ['hit','hits'], ['missed','miss'], ['gain','profit']]) {
      assert.equal(sample.filter(t => outcome(t, kind)).length, stats[field]);
    }
    assert.equal(sample.filter(t => outcome(t, 'flipped')).length, r.timing[key].lost);
    assert.equal(sample.filter(t => outcome(t, 'hit')).length, r.bounds[key].bear.hits);
    const net = sample.reduce((a,t) => a + t[31], 0) / sample.length;
    assert.ok(Math.abs(net - stats.meanPct) < 1e-7);
    assert.ok(Math.abs(net - Object.values(stats.bridge).reduce((a,b) => a+b, 0)) < 1e-7);
    assert.ok(Math.abs(r.contributions[key].bullish + r.contributions[key].bearish - r.contributions[key].mean) < 1e-10);
  }
  for (const t of rows) {
    assert.equal(t.length, 35);
    assert.ok(t[7] < t[1] && t[1] < t[23] && t[23] <= t[24]);
    assert.ok(Math.abs(t[31] + t[25] + t[28] + .2 + t[32]) < 1e-7);
    assert.ok(Math.abs((t[30]/t[29] - 1)*100 - t[25]) < 1e-5);
  }
  for (const key of ['kept', 'added', 'removed']) {
    const items = rows.filter(t => hasDirection(t, key));
    assert.equal(items.length, r.overall.summary.switches[key].calls);
    assert.equal(items.filter(t => t[25] < 0).length, r.overall.summary.switches[key].hits);
  }
});

test('no unearned track record, partial dates, false probability, or winner selection', () => {
  assert.equal(waiting.length, 196);
  for (const groupName of ['A','B']) {
    const selected = waiting.filter(t => group[t[0]] === groupName);
    for (const direction of ['bearish','bullish','neutral']) {
      assert.equal(selected.filter(t => t[2] === direction).length, selected.filter(t => t[3] === direction).length);
    }
  }
  for (const t of waiting) {
    assert.ok(t[1] === r.through && t.slice(23).every(v => v === null));
    assert.ok(t[16] < t[1] && t[7] < t[1]);
    assert.ok(Math.abs(t[4] - t[22].reduce((a,b) => a+b, 0)) < 3e-9);
    assert.equal(outcome(t, 'missing'), false);
    assert.equal(outcome(t, 'loss'), false);
  }
  assert.equal(waiting.filter(t => hasDirection(t, 'candidate')).length, 24);
  assert.equal(r.evidence.family, 12);
  assert.ok(Object.values(r.evidence.factors).every(c => c.low <= 50 && c.high >= 50));
  assert.ok(Object.values(r.evidence.leaveOut).every(c => c.low <= 0 && c.high >= 0));
  for (const cost of ['base', 'zero', 'stress']) {
    const end = r.curves[cost].at(-1);
    assert.equal(end[0], r.overall.end);
    for (const [i, key] of ['candidate', 'original', 'candidateLong', 'spy', 'ijr'].entries()) {
      assert.ok(Math.abs(end[i+1]-r.overall.costs[cost][key]) < 1e-6);
    }
  }
});

test('unknown outcomes sort last for both P&L orders and remain visible in bounds', () => {
  const missing = rows[0].slice();
  missing[25] = missing[31] = null;
  assert.ok(outcome(missing, 'missing'));
  for (const k of ['hit','missed','gain','loss','flipped']) assert.equal(outcome(missing, k), false);
  for (const sort of ['worst','best']) assert.ok(compareRows(missing,rows[0],sort) > 0);
  assert.equal(boundText({ low: 50, high: 60, n: 10, hits: 5, unknown: 1 }), '50.00% 至 60.00%');
  assert.equal(range({ low: null, high: null }), '区间不可估');
  assert.equal(readings('drift', null), '未取得');
  assert.equal(readings('cover', 0), '0.00 天');
  for (const event of Object.values(r.events)) {
    assert.ok(event.released >= event.signal && event.session >= event.released);
    assert.ok(event.source.startsWith('https://www.sec.gov/Archives/edgar/data/'));
    assert.ok(rows.some(t => t[0] === event.symbol && t[1] === event.signal && Math.abs(t[25] - event.move) < 1e-8));
  }
});

test('post-entry jumps, filings and peak exposure are separate from the forecast and reconcile all gross short losses', async () => {
  const paths = await asset('paths');
  assert.equal(Object.keys(paths).length, rows.length);
  for (const k of ['original','candidate']) {
    const subset = rows.filter(t => hasDirection(t, k));
    for (const tag of ['jump','noJump','spike','noSpike','filing','noFiling']) {
      const stats = r.pathRisk[k][tag];
      const slice = subset.filter(t => outcome(t, tag, paths[t[0]+t[1]]));
      const loss = a => a.reduce((s,t) => s - Math.min(t[31],0), 0);
      assert.equal(stats.n, slice.length);
      assert.equal(stats.hits, slice.filter(t => t[25] < 0).length);
      assert.ok(Math.abs(stats.lossSharePct - 100*loss(slice)/loss(subset)) < 1e-6);
      for (const t of slice) {
        const path = paths[t[0]+t[1]];
        assert.ok(path[2] >= t[23] && path[2] <= t[24]);
        assert.ok(!path[3] || (path[3] >= t[23] && path[3] <= t[24]));
        assert.ok(path[0] + 1e-7 >= t[25]);
      }
    }
  }
  assert.ok(waiting.every(t => !paths[t[0]+t[1]]));
});

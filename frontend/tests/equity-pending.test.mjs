import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { loadModule } from './load-module.mjs';

const { pair, relation, screen, unusuallyLargeMargin } = await loadModule('/src/stocks/validation/breadth/pending.ts');
const { filingUrl } = await loadModule('/src/stocks/validation/model.ts');
const archive = JSON.parse(await readFile(new URL('../src/stocks/validation/data/pending.json', import.meta.url)));
const rows = archive.rows;
const select = q => screen(rows, new URLSearchParams(q));
const mids = values => values.reduce((a, b) => a + b, 0) / values.length;

function close(a, b, tolerance = 1e-7) {
  assert.ok(Math.abs(a - b) < tolerance, a + ' differs from ' + b);
}

test('待验证数据跨公司去重，同日同组各方向数量不变，未含到期结果', () => {
  assert.deepEqual([archive.signal, archive.entry, archive.exit], ['2026-12-24', '2026-12-28', '2027-01-26']);
  assert.equal(new Set(rows.map(r => r.cik)).size, 328);
  assert.equal(new Set(rows.map(r => r.symbol)).size, 328);
  assert.equal(rows.length, 328);
  assert.equal(archive.dates.length, 50);
  assert.equal(archive.dates.at(-1), archive.signal);
  assert.deepEqual([...new Set(archive.dates)].sort(), archive.dates);
  assert.deepEqual(select('').counts, { all: 328, bullish: 65, bearish: 38, neutral: 225 });
  close(archive.costPct, 0.2 + 3 * 29 / 365);
  for (const [sample, n] of [['small', 196], ['iwm', 132]]) {
    const matched = select('sample=' + sample).selected;
    assert.equal(matched.length, n);
    for (const group of ['A', 'B']) {
      const directions = field => matched.filter(r => r.group === group).map(r => r[field]).sort();
      assert.deepEqual(directions('original'), directions('fixed'));
      if (sample === 'iwm') assert.deepEqual(directions('original'), directions('yearly'));
      else assert.ok(directions('yearly').every(x => x == null));
    }
  }
  for (const r of rows) {
    assert.ok(!('outcome' in r || 'net' in r || 'hit' in r));
    assert.ok(r.end < r.filed && r.filed < archive.signal && r.settlement < archive.signal);
    assert.ok(filingUrl(r.cik, r.ref) && r.refs.every(ref => filingUrl(r.cik, ref)));
    if (r.sample === 'iwm') assert.ok(r.holdingFiled < archive.signal && filingUrl('0001100663', r.holdingRef));
  }
});

test('逐家独立核实收盘、均线、经营变化、两组投票和次日技术阈值', () => {
  close(archive.spyMove, 100 * (archive.spySeries.at(-1) / archive.spySeries.at(-21) - 1), 1e-5);
  for (const r of rows) {
    assert.ok(r.series.length === 50 && r.series.every(x => x > 0));
    close(r.price, r.series.at(-1), 1e-6);
    close(r.move20, 100 * (r.price / r.series.at(-21) - 1), 0.0001);
    close(r.relative, r.move20 - archive.spyMove);
    close(r.sma20, mids(r.series.slice(-20)), 1e-6);
    close(r.sma50, mids(r.series), 1e-6);
    const next = [r.series.at(-20), mids(r.series.slice(-19)), mids(r.series.slice(-49))];
    close(r.upper, Math.max(...next), 1e-6);
    close(r.lower, Math.min(...next), 1e-6);
    const levels = [r.move20, r.price - r.sma20, r.price - r.sma50];
    assert.equal(r.trend, levels.every(v => v > 0) ? 'bullish' : levels.every(v => v < 0) ? 'bearish' : 'neutral');
    assert.equal(r.strength, r.relative > 2 ? 'bullish' : r.relative < -2 ? 'bearish' : 'neutral');
    close(r.growth, 100 * (r.revenue / r.priorRevenue - 1));
    close(r.margin, 100 * (r.profit / r.revenue - r.priorProfit / r.priorRevenue));
    const votes = [r.growth, r.margin, r.profit - r.priorProfit];
    assert.equal(r.operations, votes.filter(n => n > 0).length >= 2 ? 'bullish' :
      votes.filter(n => n < 0).length >= 2 ? 'bearish' : 'neutral');
    assert.equal(r.valuation, r.rank < 100 / 3 ? 'bullish' : r.rank > 200 / 3 ? 'bearish' : 'neutral');
    const price = pair(r.trend, r.strength);
    assert.equal(r.original, price === pair(r.operations, r.valuation) ? price : 'neutral');
  }
});

test('一致、分歧、异常、排序、代码和无效查询分别过滤', () => {
  assert.equal(select('contrast=agreed&bias=bearish').selected.length, 9);
  assert.equal(select('contrast=opposite').selected.length, 9);
  assert.ok(select('contrast=conflict').selected.every(r => r.original === 'neutral'));
  assert.deepEqual(select('contrast=unusual').selected.map(r => r.symbol), ['ATEX', 'IE', 'PEBO']);
  assert.equal(rows.filter(unusuallyLargeMargin).length, 3);
  assert.equal(select('q=0000792987').selected[0].symbol, 'ASTE');
  assert.equal(select('q=astec').selected[0].symbol, 'ASTE');
  assert.equal(select('order=constructor&sample=__proto__&bias=unknown&contrast=no').selected.length, 328);
  const bears = select('order=risk&bias=bearish').selected;
  assert.equal(bears.length, 38);
  assert.ok(bears.every((r, i) => !i || r.vol <= bears[i-1].vol));
  const changed = select('contrast=changed').selected;
  assert.ok(changed.length && changed.every(r => relation(r) === 'changed'));
  const missing = [{ ...rows[0], vol: null }, rows[1]];
  assert.equal(screen(missing, new URLSearchParams('order=risk')).selected.at(-1).vol, null);
});

test('原规则看空按固定候选拆分，每格可追回相同历史记录、损益、年度及缺口', async () => {
  const { hasDirection } = await loadModule('/src/stocks/validation/breadth/selection.ts');
  const { includesShort } = await loadModule('/src/stocks/validation/breadth/replication.ts');
  const asset = async file => JSON.parse(await readFile(
    new URL('../src/stocks/validation/data/' + file + '.json', import.meta.url), 'utf8'));
  const reports = await asset('agreement');
  for (const [sample, folder, first, filter, move, net] of [
    ['small', 'breadth', 2021, hasDirection, 25, 31],
    ['iwm', 'replication', 2020, includesShort, 5, 8],
  ]) {
    const history = [];
    for (let y = first; y <= 2026; y++) history.push(...await asset(folder + '/shorts-' + y));
    const gaps = (await asset(sample === 'small' ? 'breadth/summary' : 'replication/overview')).gapDates;
    const complete = history.filter(r => !gaps.includes(r[1]));
    const keys = { all: 'original', bearish: sample === 'small' ? 'kept' : 'both', neutral: 'unconfirmed', bullish: 'opposite' };
    for (const item of reports[sample]) {
      const chosen = complete.filter(r => filter(r, keys[item.fixed]));
      assert.equal(chosen.length, item.calls);
      assert.equal(chosen.filter(r => r[move] < 0).length, item.hit);
      assert.equal(chosen.filter(r => r[net] > 0).length, item.profit);
      assert.equal(chosen.filter(r => r[net] <= -10).length, item.loss10);
      assert.equal(new Set(chosen.map(r => r[1])).size, item.dates);
      assert.equal(new Set(chosen.map(r => r[0])).size, item.issuers);
      close(mids(chosen.map(r => r[net])), item.mean, 1e-6);
      const years = [...new Set(chosen.map(r => r[1].slice(0, 4)))];
      assert.equal(years.filter(y => mids(chosen.filter(r => r[1].startsWith(y)).map(r => r[net])) > 0).length,
        item.winningYears);
    }
  }
});

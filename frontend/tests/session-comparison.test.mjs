import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { compareCloses, compareSessions, comparisonPath, sessionComparisonPath } = await loadModule('/src/research/comparison.ts');
const { sessionWindows, rapidReversals } = await loadModule('/src/stocks/sessionWindow.ts');
const rows = [
  { instrumentId: 'XNAS:QQQ', assetClass: 'equity' },
  { instrumentId: 'CRYPTO:BTC-USD', assetClass: 'crypto' },
  { instrumentId: 'ARCX:SPY', assetClass: 'equity' },
  { instrumentId: 'XNAS:MU', assetClass: 'equity' },
];
function data(i, points, day = '2026-12-01') {
  return { instrumentId: rows[i].instrumentId, source: i === 1 ? 'coinbase' : 'yfinance',
    points: points.map(([time, price, phase = 'regular']) => ({
      phase: i === 1 ? 'utc' : phase, price, asOf: day + 'T' + time + ':00Z',
    })) };
}

test('对齐真实 UTC 收盘时刻，过滤其它时段，缺点不延续前值，最大回撤仅基于共同点', () => {
  const sessions = [
    data(0, [['14:25', 500, 'premarket'], ['14:35', 100], ['14:37', 500], ['14:40', 99], ['14:50', 123], ['14:55', 100]]),
    data(1, [['14:25', 40], ['14:35', 50], ['14:40', 55], ['14:45', 35], ['14:50', 60], ['14:55', 54]]),
    data(2, [['14:35', 20], ['14:40', 33], ['14:55', 29]]),
    data(3, [['14:35', 10], ['14:40', 8], ['14:55', 9]]),
  ];
  sessions[2].points[0].asOf = '2026-12-01T09:35:00-05:00';
  const value = compareSessions(rows, sessions, 'regular');
  assert.deepEqual(value.dates.map(t => t.slice(11, 16)), ['14:35', '14:40', '14:55']);
  assert.deepEqual(value.series[0].prices, [100, 99, 100]);
  assert.deepEqual(value.series[1].changes, [0, 10, 8]);
  assert.deepEqual(value.series.map(s => Math.round(s.drawdown)), [-1, -2, -12, -20]);
  assert.equal(value.series[2].changes.at(-1), 45);
  assert.equal(compareSessions(rows, sessions, 'premarket'), null);
  assert.equal(compareSessions(rows, sessions, 'afterhours'), null);
});

test('不混用跨日同钟点、样例、错标的或缺失响应', () => {
  const pair = rows.slice(0, 2);
  const bars = [['14:40', 50], ['14:45', 51]];
  const a = data(0, bars);
  const b = data(1, bars);
  for (const other of [null, a, data(1, bars, '2026-12-02'), data(1, [bars[1]]), { ...b, source: 'demo' }]) {
    assert.equal(compareSessions(pair, [a, other], 'regular'), null);
  }
  assert.equal(compareSessions(pair, [a], 'regular'), null);
  assert.equal(compareSessions([rows[0]], [a], 'regular'), null);
  assert.equal(compareCloses([], 5), null);
});

test('分时与归档对比地址相互独立，保留标的筛选与次序', () => {
  const filters = new URLSearchParams('q=SPY&asset=equity&reportId=old&range=20&prices=close');
  const ids = [rows[0].instrumentId, rows[2].instrumentId];
  const session = new URL(sessionComparisonPath(ids, 'afterhours', filters), 'https://example.test').searchParams;
  assert.deepEqual(Object.fromEntries(session), { q: 'SPY', asset: 'equity', compare: ids.join(','), chart: 'afterhours' });
  const daily = new URL(comparisonPath('report-1', ids, session), 'https://example.test').searchParams;
  assert.deepEqual(Object.fromEntries(daily), { q: 'SPY', asset: 'equity', compare: ids.join(','), reportId: 'report-1' });
  assert.equal(filters.get('reportId'), 'old');
});

test('分时显示范围按实际时间跨 UTC 午夜，空缺区间和重复选项不显示', () => {
  const dates = ['2026-12-01T22:20Z', '2026-12-01T23:10Z', '2026-12-01T23:40Z', '2026-12-02T00:10Z'];
  assert.deepEqual(sessionWindows(dates, 1), [
    { minutes: 0, start: 0 }, { minutes: 60, start: 1 }, { minutes: 30, start: 2 },
  ]);
  assert.deepEqual(sessionWindows(dates, 5), [{ minutes: 0, start: 0 }, { minutes: 60, start: 1 }]);
  assert.deepEqual(sessionWindows([dates[0], dates[2], dates[3]], 1), [
    { minutes: 0, start: 0 }, { minutes: 60, start: 1 },
  ]);
  assert.deepEqual(sessionWindows([...dates.slice(0, 2), '2026-12-02T01:00Z'], 1), [{ minutes: 0, start: 0 }]);
  assert.deepEqual(sessionWindows([], 5), [{ minutes: 0, start: 0 }]);
});

test('短时波动用同标的的原始相邻点核对，绝不填价、剔除或跨时段连接', () => {
  const series = { ...data(2, [
    ['22:44', 731.2501, 'afterhours'], ['22:45', 692.0395, 'afterhours'], ['22:47', 731.3515, 'afterhours'],
  ]), intervalMinutes: 1 };
  const dates = series.points.map(p => new Date(p.asOf).toISOString());
  const review = (sample, visible = dates) => rapidReversals(sample, visible, 'SPY', 'USD');
  const original = structuredClone(series);
  const [reading] = review(series, dates.slice(1));
  assert.equal(reading.index, 0);
  assert.deepEqual([reading.before.price, reading.current.price, reading.after.price], [731.2501, 692.0395, 731.3515]);
  assert.deepEqual(review(series, [dates[0], dates[2]]), []);
  assert.deepEqual(series, original);
  for (const change of [{ asOf: '2026-12-01T22:48:00Z' }, { phase: 'regular' }, { price: 694 }, { price: 740 }]) {
    const altered = structuredClone(series);
    Object.assign(altered.points[2], change);
    assert.deepEqual(review(altered), []);
  }
  const upside = { ...data(0, [['22:44', 100], ['22:45', 103], ['22:47', 100]]), intervalMinutes: 1 };
  assert.equal(review(upside).length, 1);
});

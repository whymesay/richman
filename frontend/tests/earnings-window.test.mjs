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
const { earningsExposure, earningsWindow } = await server.ssrLoadModule('/src/research/earningsWindow.ts');

const asOf = '2026-03-08T04:59:59Z';
const group = {
  assetClass: 'equity', demo: false, issue: 'short_history',
  members: [25, 35, 30, 10].map((weightPct, i) => ({
    instrumentId: 'XNAS:' + i, priceDate: '2026-03-06', weightPct,
  })),
};
const row = (i, date, overrides = {}) => ({
  instrumentId: 'XNAS:' + i, date, source: 'issuer', confirmed: true, ...overrides,
});
const run = (rows, days = 14, input = group) => earningsExposure(input, { rows, status: 'ok' }, asOf, days);

test('uses inclusive Eastern calendar dates through DST, month and year boundaries', () => {
  assert.deepEqual(earningsWindow(asOf, 7), { start: '2026-03-07', end: '2026-03-13' });
  assert.deepEqual(earningsWindow('2026-11-01T04:05:00Z', 7), { start: '2026-11-01', end: '2026-11-07' });
  assert.deepEqual(earningsWindow('2026-12-31T20:00:00Z', 30), { start: '2026-12-31', end: '2027-01-29' });
});

test('counts a holding once, ignores dates outside the slice and ranks by day weight', () => {
  const rows = [row(0, '2026-03-07'), row(0, '2026-03-07', { source: 'finnhub:earnings' }),
    row(1, '2026-03-07'), row(0, '2026-03-06'), row(0, '2026-04-06'),
    row(2, '2026-03-20'), row(3, '2026-03-21'), row(3, '2026-03-07', { source: 'demo' })];
  assert.deepEqual(run(rows).peak, { day: '2026-03-07', weight: 60 });
  assert.equal(run(rows).weight, 90);
  assert.equal(run(rows, 7).weight, 60);
  assert.equal(run(rows, 30).weight, 100);
  assert.deepEqual(run(rows.reverse()), run([...rows].reverse()));
});

test('does not count released results, tentative and conflicting dates', () => {
  for (const result of [{ actualEps: 0 }, { actualRevenue: 0 }, { actualAvailableAt: asOf }]) {
    const data = run([row(0, '2026-03-07'), row(0, '2026-03-07', { source: 'finnhub:earnings', ...result }),
      row(1, '2026-03-11', { confirmed: false }), row(2, '2026-03-10'), row(2, '2026-04-05')], 7);
    assert.deepEqual(data.holdings.map(h => h.status), ['已见实际值', '日期冲突', '日期待定', '窗口内无记录']);
    assert.equal(data.confirmed, 0);
    assert.equal(data.weight, null);
    assert.equal(data.peak, null);
  }
});

test('keeps demo and crypto separate and fails closed on unusable weights', () => {
  const rows = [row(0, '2026-03-07')];
  assert.equal(run(rows, 7, { ...group, demo: true }), null);
  assert.equal(run(rows, 7, { ...group, assetClass: 'crypto' }), null);
  for (const patch of [{ priceDate: '2026-03-05' }, { weightPct: null }, { weightPct: 24 }, { weightPct: NaN }]) {
    const result = run(rows, 7, { ...group, members: [{ ...group.members[0], ...patch }, ...group.members.slice(1)] });
    assert.equal(result.confirmed, 1);
    assert.equal(result.weight, null);
    assert.equal(result.peak, null);
  }
});

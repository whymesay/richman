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
const { flowWindows } = await server.ssrLoadModule('/src/research/claude/flowComparison.ts');
const category = '美国股票';
const row = value => [{ name: category, netPurchases: value, valuationChange: 100, holdings: 5000 }];
const history = () => Array.from({ length: 12 }, (_, i) => ({
  month: new Date(Date.UTC(2026, 2 - i, 1)).toISOString().slice(0, 10),
  categories: row(100 - 33 * i),
  segments: [
    { name: '境外官方机构', code: '99990', categories: row(20 + i) },
    { name: '日本', code: '42609', categories: row(i < 3 ? -7 : 11) },
    { name: '英国', code: '13005', categories: row(i < 3 ? 0 : 200) },
  ],
}));

test('TIC compares adjacent equal windows across years and never sums regions to construct a sector', () => {
  const { current, previous, sectors, areas, assets } = flowWindows(history(), 3, category, '42609');
  assert.equal(current, '2026-01 至 2026-03');
  assert.equal(previous, '2025-10 至 2025-12');
  assert.deepEqual(sectors.map(r => r.current), [201, 63, 138]);
  assert.deepEqual(sectors.map(r => r.previous), [-96, 72, -168]);
  assert.deepEqual(sectors.map(r => r.difference), [297, -9, 306]);
  assert.deepEqual(areas.map(r => r.name), ['英国', '日本']);
  assert.deepEqual(areas.map(r => r.reversed), [false, true]);
  assert.equal(assets[0].current, -21);
  assert.equal(assets[0].previous, 33);
  assert.equal(flowWindows(history(), 6, category, '').sectors[0].current, 105);
});

test('a missing sector or region blocks only the corresponding period, never fills zero', () => {
  const rows = history();
  rows[4].segments = [rows[4].segments[2]];
  const { sectors, areas } = flowWindows(rows, 3, category, '');
  assert.deepEqual(sectors.map(r => r.current), [201, 63, 138]);
  assert.deepEqual(sectors.map(r => r.previous), [-96, null, null]);
  assert.deepEqual(areas.map(r => r.difference), [-600, null]);
  assert.deepEqual(areas.map(r => r.reversed), [false, false]);
  assert.equal(flowWindows(rows, 1, category, '').sectors[1].difference, -1);
});

test('the selected comparison cannot bridge an omitted or duplicate month', () => {
  const rows = history();
  rows[5].month = rows[4].month;
  assert.equal(flowWindows(rows, 3, category, ''), null);
  assert.equal(flowWindows(rows, 1, category, '').sectors[0].difference, 33);
  assert.equal(flowWindows(history().slice(0, 11), 6, category, ''), null);
});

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
const { citedRatios } = await server.ssrLoadModule('/src/research/claude/statementMetrics.ts');

const quarter = (date, profit, cash) => ['净利润', '经营现金流'].map((label, index) => ({
  value: index ? cash : profit, label, date, unit: 'USD', basis: '单季', source: 'micron_ir',
  url: 'https://example.com/earnings', filed: '2026-12-17', start: null,
}));
const facts = [...quarter('2026-11-26', 50, 35), ...quarter('2025-11-27', 40, 60)];
const refs = ['E4', 'E1', 'E3', 'E2'];
const read = (rows = facts, citations = refs) => citedRatios({ focus: 'cash', facts: rows }, citations);

test('matches the original paragraph only and preserves operand links in a shuffled citation list', () => {
  const [row] = read();
  assert.equal(row.label, '经营现金流 / 净利润');
  assert.deepEqual(row.latest.refs, ['E2', 'E1']);
  assert.deepEqual(row.older.refs, ['E4', 'E3']);
  assert.equal(row.delta, -80);
  for (const incomplete of [refs.slice(1), [...refs, 'E3'], [...refs, 'E0'], [...refs, 'E99']]) {
    assert.deepEqual(read(facts, incomplete), []);
  }
});

test('does not silently supplement missing or incompatible financial data', () => {
  for (const patch of [{ unit: 'EUR' }, { value: 0 }, { value: -5 }, { value: NaN }, { date: '2026-11-25' },
    { filed: '2026-12-18' }, { source: 'apple_ir' }, { basis: '单季 · 非 GAAP' }, { basis: '全年' }]) {
    assert.deepEqual(read([{ ...facts[0], ...patch }, ...facts.slice(1)]), []);
  }
  assert.deepEqual(read([...facts, { ...facts[0] }], [...refs, 'E5']), []);
  assert.deepEqual(read([...facts.slice(0, 2), ...quarter('2026-08-27', 20, 10)]), []);
  assert.deepEqual(read(facts.map(f => ({ ...f, start: f.date.slice(0, 4) + '-01-01' }))), []);
  assert.equal(read([{ ...facts[0] }, { ...facts[1], value: -1 }, ...facts.slice(2)])[0].latest.value, -2);
});

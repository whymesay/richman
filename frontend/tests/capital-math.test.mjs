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
const { stressCoverage, capitalRows } = await server.ssrLoadModule('/src/research/claude/capitalMath.ts');

test('coverage percentage grid keeps dollar changes exact and both endpoints reconcile', () => {
  for (const [a, l, r, i] of [[75, 50, 15, 25], [80, 100, 20, 10], [1e9, 9e8, 6e8, 4e8], [8, 8, 0, 0]]) {
    const row = { assets: a * 1e6, obligations: l * 1e6, receivables: r * 1e6, inventory: i * 1e6 };
    for (let delay = 0; delay <= 100; delay++) for (let held = 0; held <= 100; held++) {
      const stress = stressCoverage(row, delay, held);
      const expected = 100 * (a - l) - r * delay - i * held;
      assert.equal(stress.buffer, expected * 10000);
      assert.ok(Math.abs(stress.coverage - 1 - expected / (l * 100)) < 1e-12);
    }
  }
});

test('suppress a scenario with a wrong unit, date or derived amount', () => {
  const facts = ['2026-09-30', '2025-09-30'].flatMap(date =>
    ['流动资产合计', '流动负债合计', '应收款项', '存货', '营运资金', '流动比率', '剔除应收与存货后覆盖倍数'].map((label, i) =>
      ({ label: 'MU · ' + label, date, source: 'micron_ir', unit: i < 5 ? 'USD' : '倍',
        value: [75e6, 50e6, 15e6, 25e6, 25e6, 1.5, .7][i] })));
  assert.equal(capitalRows(facts).length, 2);
  for (const patch of [{ unit: 'USD' }, { date: '2024-09-30' }, { value: .8 }]) {
    assert.deepEqual(capitalRows(facts.with(6, { ...facts[6], ...patch })), []);
  }
});

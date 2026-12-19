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
const { cpiHistory, cpiScenario, jointMonths } = await server.ssrLoadModule('/src/research/claude/cpiChange.ts');
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-9, a + ' vs ' + b);
function points(start = 0) {
  return Array.from({ length: 37 }, (_, i) => ({
    month: new Date(Date.UTC(2018, start + i, 1)).toISOString().slice(0, 10),
    cpi: 211 + Math.sin(i + start) + i / 10, unemployment: null,
  }));
}

test('12-month growth changes reconcile with both orders of substitution and calendar rolls', () => {
  for (let n = 0; n < 120; n++) {
    const rows = points(n);
    const comparisons = cpiHistory(rows);
    assert.equal(comparisons.length, 24);
    for (let i = 0; i < 24; i++) {
      const { end, priorBase, values } = comparisons[i];
      const [a, b, c, d] = [23 - i, 24 - i, 35 - i, 36 - i].map(idx => rows[idx].cpi);
      assert.equal(end.month, rows[36 - i].month);
      assert.equal(priorBase.month, rows[23 - i].month);
      near(values.currentPp, 50 * ((d / a - c / a) + (d / b - c / b)));
      near(values.basePp, 50 * ((d / b - d / a) + (c / b - c / a)));
      near(values.currentPp + values.basePp, values.changePp);
      near(values.changePp, values.yoy - values.priorYoy);
      near(values.yoy, (d - b) * 100 / b);
    }
    const flat = cpiScenario(rows, 0);
    assert.equal(flat.month, new Date(Date.UTC(2018, n + 37, 1)).toISOString().slice(0, 7));
    const breakeven = cpiScenario(rows, flat.unchanged);
    near(breakeven.changePp, 0);
    near(breakeven.nextYoy, comparisons[0].values.yoy);
    for (const rate of [-2, -.1, 0, .2, 5]) {
      const scenario = cpiScenario(rows, rate);
      near(scenario.nextYoy, (rows.at(-1).cpi * (100 + rate) / rows.at(-12).cpi) - 100);
      assert.equal(Math.sign(scenario.changePp), Math.sign(rate - flat.unchanged));
    }
  }
});

test('missing calendar slots do not shift the base and price scenarios never use employment as a substitute', () => {
  const rows = points();
  for (const value of [-100, -101, NaN, Infinity]) assert.equal(cpiScenario(rows, value), null);
  for (const offset of [-1, -2, -13, -14]) {
    const damaged = structuredClone(rows);
    damaged.at(offset).cpi = null;
    const { values } = cpiHistory(damaged)[0];
    assert.equal(values.changePp, undefined);
    assert.equal(values.yoy === null, offset === -1 || offset === -13);
    assert.equal(values.monthly === null, offset === -1 || offset === -2);
  }
  rows.at(-12).cpi = null;
  assert.equal(cpiScenario(rows, 0), null);
  assert.ok(Number.isFinite(cpiHistory(rows)[0].values.changePp));
  rows.splice(-5, 1);
  assert.deepEqual(cpiHistory(rows), []);
  assert.equal(cpiScenario(rows, 0), null);
});

test('joint conditions use t and t-2 to qualify the next month, with strict endpoints and complete pairs', () => {
  const rows = points(5).map((p, i) => ({ ...p, unemployment: 4 + Math.round(2 * Math.cos(i)) / 10 }));
  for (let size = 3; size < rows.length; size++) {
    const here = rows.slice(0, size);
    for (const up of [false, true]) for (const higher of [false, true]) {
      const { next } = jointMonths(here, up, higher);
      const base = rows[size - 3], last = rows[size - 1];
      assert.equal(next.month, rows[size].month.slice(0, 7));
      assert.equal(next.base, base);
      for (const c of [-.001, 0, .001]) for (const u of [-.1, 0, .1]) {
        const end = { ...rows[size], cpi: next.cpi + c, unemployment: next.unemployment + u };
        const w = jointMonths([...here, end], up, higher).windows[0];
        assert.equal(w.prices, [last, base].every(row => (end.cpi - row.cpi) * (up ? 1 : -1) > 0));
        assert.equal(w.rates, [last, base].every(row => (end.unemployment - row.unemployment) * (higher ? 1 : -1) > 0));
      }
    }
  }
  rows.at(-2).cpi = null;
  const gap = jointMonths(rows, false, true);
  assert.equal(gap.next, null);
  assert.equal(gap.skipped, 2);
  assert.equal(gap.windows.length, 32);
  rows.splice(4, 1);
  assert.equal(jointMonths(rows, true, true), null);
});

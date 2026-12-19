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
const { nextComparator, cashThreshold } = await server.ssrLoadModule('/src/research/claude/thresholdMath.ts');

const series = () => ({
  instrument: 'XNAS:MU', anchor: '2026-11-30', continuous: true, annualConflict: false,
  rows: ['2026-12-03', '2026-09-03', '2026-05-28', '2026-02-26'].map((end, i) => ({
    period: ['2026-11-30', '2026-08-31', '2026-05-31', '2026-02-28'][i], url: 'https://example.com/' + i,
    current: { end, net: 3e6 }, prior: { end: '2025-11-27', net: 2e6 },
    cash: { basis: 'direct', current: { operatingCash: 6e6, purchases: 4e6, principal: null, freeCash: 2e6 },
      prior: { operatingCash: 4e6, purchases: 3e6, principal: null, freeCash: 1e6 } },
  })),
});
const report = { quarter: '2026-12-03', prior: '2025-11-27', url: 'https://example.com/0',
  cash: 2e6, profit: 3e6, operating: 6e6, capex: 4e6, principal: null,
  priorCash: 1e6, priorProfit: 2e6, priorOperating: 4e6, priorCapex: 3e6, priorPrincipal: null };

test('picks next year-ago closing date only for a continuous unrevised comparison', () => {
  assert.equal(nextComparator(series(), report).row.current.end, '2026-02-26');
  for (const key of Object.keys(report)) assert.equal(nextComparator(series(), { ...report, [key]: 7 }), null);
  for (const change of [
    s => s.rows.pop(), s => s.rows.reverse(), s => s.continuous = false, s => s.annualConflict = true,
    s => s.anchor = '2026-12-03', s => s.rows[0].prior.end = '2025-10-04', s => s.rows[3].current.net = 0,
    s => s.rows[3].cash = null, s => s.rows[3].cash.current.purchases++, s => s.rows[3].cash.current.principal = 0,
    s => s.rows[3].cash.basis = 'difference', s => s.rows[3].cash.current.operatingCash = NaN,
  ]) {
    const s = series();
    change(s);
    assert.equal(nextComparator(s), null);
  }
});

test('strictly beats parity at integral, fractional and negative thresholds', () => {
  const s = series();
  const ref = nextComparator(s);
  assert.deepEqual(cashThreshold(ref, 0, 0), { profit: 3e6, purchases: 4e6, operating: 7, free: 3 });
  assert.deepEqual(cashThreshold(ref, 15, 20), { profit: 3450000, purchases: 4800000, operating: 8, free: 3 });
  Object.assign(s.rows[3].cash.current, { operatingCash: 2e6, freeCash: -2e6 });
  assert.equal(cashThreshold(nextComparator(s), 15, 0).free, -2);
  assert.equal(cashThreshold(nextComparator(s), 0, 0).free, -1);
  assert.equal(cashThreshold(nextComparator(s), -90, 0).free, 0);
});

test('keeps principal fixed across all slider combinations and checks both adjacent million amounts', () => {
  const s = series();
  s.instrument = 'XNAS:NVDA';
  const c = s.rows[3].cash;
  c.basis = 'nvidia';
  Object.assign(c.current, { operatingCash: 6245457, freeCash: 1745457, principal: 500000 });
  const ref = nextComparator(s);
  for (let p = -90; p <= 1000; p += 5) {
    for (let q = -100; q <= 300; q += 5) {
      const result = cashThreshold(ref, p, q);
      const improves = cash => cash * 3e6 > result.profit * 1745457;
      const operating = result.operating * 1e6 - result.purchases - 500000;
      for (const value of [operating, result.free * 1e6]) {
        assert(improves(value));
        assert(!improves(value - 1e6));
      }
    }
  }
});

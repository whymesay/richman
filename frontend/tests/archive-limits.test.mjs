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
const { asInput, asLimit, draftRoom, effective, keys } = await server.ssrLoadModule('/src/research/claude/limitValues.ts');

test('distinguishes blank limits from zero and never rounds monetary caps upward', () => {
  for (const key of keys) {
    assert.equal(asLimit(key, ' '), null);
    assert.equal(asLimit(key, '0'), 0);
    for (const value of ['-1', '0.0000001', '1e2', '1,1', '+1', 'NaN', 'Infinity', '.', '100000']) {
      assert.ok(Number.isNaN(asLimit(key, value)), key + ' ' + value);
    }
  }
  assert.equal(asLimit('dailyMicros', '.000001'), 1);
  assert.equal(asLimit('monthlyMicros', '310.000000'), 310000000);
  assert.ok(Number.isNaN(asLimit('dailyRequests', '1.5')));
  assert.ok(Number.isNaN(asLimit('dailyMicros', '10.000001')));
  for (let n = 0; n < 310000000; n += 3119) {
    assert.equal(asLimit('monthlyMicros', asInput('monthlyMicros', n)), n);
  }
});

test('an archive cap may only reduce the server ceiling', () => {
  for (const local of [null, 0, 1, 10, 999]) for (const server of [null, 0, 1, 10, 999]) {
    assert.equal(effective(local, server), local == null ? server : server == null ? local : Math.min(local, server));
  }
});

test('draft counts subtract pending requests across midnight and use the tighter integer microdollar cap', () => {
  const server = { dailyMicros: 500000, monthlyMicros: null, dailyRequests: 24, monthlyRequests: null };
  const usage = { ledgerValid: true, requestsToday: 8, pendingRequests: 1, requestsThisMonth: 44, pendingThisMonth: 2 };
  const budget = { ledgerValid: true, installed: true, configured: true, enabled: true, callLimitUsd: 0.1,
    reservedUsd: 0.3, month: { reservedUsd: 1.2 } };
  const calculate = (changes, model = budget, data = usage) => draftRoom({ ...server, ...changes }, server, model, data);
  assert.deepEqual(calculate({ dailyMicros: 800000, dailyRequests: 100 }), { requests: 15, calls: 2 });
  assert.deepEqual(calculate({ monthlyMicros: 1299999, monthlyRequests: 49 }), { requests: 3, calls: 0 });
  assert.deepEqual(calculate({ monthlyMicros: 1300000, monthlyRequests: 0 }), { requests: 0, calls: 1 });
  assert.deepEqual(calculate({ dailyMicros: 399999, dailyRequests: 8 }), { requests: 0, calls: 0 });
  assert.deepEqual(calculate({ monthlyMicros: 2000000 }, { ...budget, month: null }, { ...usage, ledgerValid: false }),
    { requests: null, calls: null });
  assert.equal(calculate({}, { ...budget, enabled: false }).calls, null);
});

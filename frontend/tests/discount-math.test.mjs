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
const { curveTest, discountedCash } = await server.ssrLoadModule('/src/research/claude/discountMath.ts');

test('long-end increase and steepening both have to be strict and anchored to the entire window', () => {
  const start = { twoYearPct: 4.81, tenYearPct: 4.99 };
  for (const b of [-17, -2, 0, 2, 15, 21.25]) for (const a of [-6, 0, 15, 40.5]) {
    const last = { twoYearPct: 4.81 + a / 100, tenYearPct: 4.99 + b / 100 };
    for (let two = -100; two <= 100; two++) {
      const cutoff = curveTest(start, last, two, 0).minLong;
      for (const ten of [cutoff - 1, cutoff]) {
        const result = curveTest(start, last, two, ten);
        assert.equal(result.spread, b + ten - a - two);
        assert.equal(result.ten > 0 && result.spread > 0, ten === cutoff);
      }
    }
  }
  assert.equal(curveTest(start, { ...start, twoYearPct: null }, 0, 1), null);
});

test('change in terminal cash offsets the present value shock over every remaining term', () => {
  for (let rate = 0; rate <= 25; rate += .25) for (let bp = -100; bp <= 100; bp++) {
    let previous = 0;
    for (const years of [1, 5, 10, 20]) {
      const { change, offset, stressed, initial } = discountedCash(rate, bp, years);
      assert.equal(Math.sign(change), Math.sign(bp === 0 ? 0 : -bp));
      assert.ok(Math.abs(change) >= previous);
      previous = Math.abs(change);
      assert.ok(Math.abs(stressed * (1 + offset / 100) - initial) < 1e-9);
      assert.ok(Math.abs(stressed * (1 + (100 * rate + bp) / 10000) ** years - 100) < 1e-9);
    }
  }
  assert.equal(discountedCash(0, -10000, 5), null);
  assert.equal(discountedCash(2, 1, NaN), null);
});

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
const { positionChange, positionIntervals } = await server.ssrLoadModule('/src/research/claude/positionChange.ts');
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-10, a + ' vs ' + b);
const point = (openInterest, managers, leveraged) => ({ openInterest, managers, leveraged });

test('a larger denominator reverses both the long and short numerator moves', () => {
  const [long, short] = positionChange(point(100, 40, -40), point(200, 60, -60));
  for (const [row, sign] of [[long, 1], [short, -1]]) {
    assert.equal(row.opposite, true);
    near(row.countPp, sign * 15);
    near(row.interestPp, sign * -25);
    near(row.changePp, sign * -10);
  }
});

test('matches the two explicit replacement orders including sign changes for both participant groups', () => {
  for (const a of [50, 300, 90000]) {
    for (const b of [30, 150, 90000]) {
      for (let i = -a; i <= a; i += a / 10) {
        for (let j = -b; j <= b; j += b / 10) {
          const rows = positionChange(point(a, i, -i), point(b, j, -j));
          for (const row of rows) {
            const { before, after, startPct, endPct } = row;
            const firstNet = 100 * after / a, firstOI = 100 * before / b;
            near(row.countPp, ((firstNet - startPct) + (endPct - firstOI)) / 2);
            near(row.interestPp, ((firstOI - startPct) + (endPct - firstNet)) / 2);
            near(row.countPp + row.interestPp, endPct - startPct);
          }
        }
      }
    }
  }
});

test('skips invalid counts, report breaks, duplicated dates and missing observations', () => {
  const p = point(100, 40, -10);
  for (const invalid of [point(0, 0, 0), point(100, 1.2, 0), point(100, -101, 5), point(100, 70, 40)]) {
    assert.equal(positionChange(p, invalid), null);
  }
  const observations = ['01', '08', '14', '16', '16', '30'].map(d => ({ ...p, date: '2026-12-' + d }));
  assert.deepEqual(positionIntervals({ observations, breaks: ['2026-12-14'] }).map(w => !!w.changes),
    [true, false, true, false, false]);
});

test('gross contractions can almost cancel, and unverified sides never appear as zero', () => {
  const before = { ...point(1000, 10, 50),
    sides: { managersLong: 40, managersShort: 30, leveragedLong: 150, leveragedShort: 100 } };
  const after = { ...point(1000, 10, 49),
    sides: { managersLong: 45, managersShort: 35, leveragedLong: 68, leveragedShort: 19 } };
  const [manager, leveraged] = positionChange(before, after);
  assert.deepEqual(manager.sides, { long: 5, short: 5, description: '多空同时增仓' });
  assert.deepEqual(leveraged.sides, { long: -82, short: -81, description: '多空同时减仓' });
  assert.equal(leveraged.change, -1);
  for (const sides of [null, {}, { ...before.sides, managersLong: 39 },
    { ...before.sides, managersLong: 910, managersShort: 900 },
    { ...before.sides, managersShort: -1, managersLong: 9 }]) {
    assert.equal(positionChange({ ...before, sides }, after)[1].sides, null);
  }
});

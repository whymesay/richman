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
const { holdingFundamentals, holdingCoverage } = await server.ssrLoadModule('/src/research/holdingFundamentals.ts');

const asOf = '2026-12-18T18:00:00Z';
const group = {
  assetClass: 'equity', demo: false,
  members: [10, 50, 40].map((weightPct, i) => ({
    instrumentId: 'XNAS:' + ['MU', 'MSFT', 'QQQ'][i], weightPct, priceDate: '2026-12-17', stale: false,
  })),
};
function topic(i, current, prior) {
  const facts = [current, prior].flatMap((row, j) => row.map((value, k) => ({
    label: ['营业收入', '营业利润', '经营现金流', '净利润'][k], value,
    source: ['micron_ir', 'microsoft_ir'][i], unit: 'USD', basis: '单季 · 未审计',
    date: (2026 - j) + '-09-30', filed: '2026-10-31', start: (2026 - j) + '-07-01', url: 'https://example.org',
  })));
  return { state: 'available', feedState: 'ok',
    packet: { subject: group.members[i].instrumentId, focus: 'quality', facts, demo: false } };
}
const board = () => ({ consistent: true, demo: false, topics: [
  topic(0, [80, 16, 10, 10], [100, 30, 20, 10]), topic(1, [200, 80, 21, -1], [100, 45, 10, 2]),
] });

test('rolling comparisons require two consecutive sets with a matching filing and supplementary cash checks', () => {
  const data = board();
  const report = data.topics[1];
  const rolling = report.rolling = {
    ends: ['2026-09-30', '2026-06-30', '2026-03-31', '2025-12-31'],
    priorEnds: ['2025-09-30', '2025-06-30', '2025-03-31', '2024-12-31'],
    current: { end: '2026-09-30', revenue: 500, net: 100, operating: 200 },
    prior: { end: '2025-09-30', revenue: 400, net: 80, operating: 200 },
    cash: { basis: 'direct',
      current: { operatingCash: 125, purchases: 50, principal: null, freeCash: 75 },
      prior: { operatingCash: 120, purchases: 40, principal: null, freeCash: 80 } },
  };
  const metrics = () => holdingFundamentals(group, data, asOf, false, true).metrics.map(m => [m.coverage, m.decline]);
  assert.deepEqual(metrics(), [[50, 0], [50, 50], [50, 50], [50, 50]]);
  rolling.cash.current.freeCash += 1;
  assert.deepEqual(metrics(), [[50, 0], [50, 50], [0, null], [0, null]]);
  rolling.cash.current.freeCash -= 1;
  rolling.cash.basis = 'difference';
  assert.deepEqual(metrics()[3], [0, null]);
  rolling.priorEnds[1] = rolling.priorEnds[0];
  assert.deepEqual(metrics()[0], [0, null]);
  rolling.priorEnds[1] = '2025-06-30';
  rolling.current.end = '2026-08-31';
  assert.deepEqual(metrics()[0], [0, null]);
});

test('uses the whole priced group as denominator and a separate coverage for each comparison', () => {
  const result = holdingFundamentals(group, board(), asOf);
  assert.deepEqual(result.metrics.map(m => [m.coverage, m.decline]), [[60, 10], [60, 60], [10, 10]]);
  const mu = result.rows.find(r => r.member.instrumentId === 'XNAS:MU');
  assert.equal(mu.values.margin, -10);
  assert.equal(mu.values.conversion, -100);
  assert.equal(result.rows[0].values.conversion, null);
  assert.equal(result.rows[1].values, null);
});

test('rejects cross-issuer, ambiguous and cumulative matches and does not treat a missing value as zero', () => {
  for (const change of [{ source: 'other_ir' }, { url: 'other' }, { basis: '全年' }, { date: '2025-08-31' },
    { filed: '2027-01-01' }, { unit: '%' }, { start: '2025-01-01' }]) {
    const data = board();
    Object.assign(data.topics[0].packet.facts[4], change);
    assert.equal(holdingFundamentals(group, data, asOf).metrics[0].coverage, 50);
  }
  const data = board();
  data.topics.push(data.topics[0]);
  assert.equal(holdingFundamentals(group, data, asOf).metrics[2].decline, null);
  data.topics[1].state = 'blocked';
  assert.equal(holdingFundamentals(group, data, asOf).metrics[1].coverage, 0);
});

test('keeps mixed demo, stale or mismatched valuation dates out of aggregate exposure', () => {
  assert.equal(holdingFundamentals({ ...group, demo: true }, board(), asOf), null);
  assert.equal(holdingFundamentals(group, { ...board(), consistent: false }, asOf), null);
  assert.equal(holdingFundamentals(group, { ...board(), demo: true }, asOf), null);
  for (const change of [{ priceDate: '2026-12-16' }, { stale: true }, { weightPct: null }, { weightPct: 20 }]) {
    const copy = structuredClone(group);
    Object.assign(copy.members[0], change);
    assert.equal(holdingFundamentals(copy, board(), asOf).metrics[1].decline, null);
  }
  assert.equal(holdingFundamentals(group, board(), '2027-02-01T00:00:00Z').metrics[0].coverage, 0);
  const data = board();
  data.topics[0].feedState = 'unavailable';
  assert.equal(holdingFundamentals(group, data, asOf).metrics[0].decline, 0);
});

test('adjacent Apple cash remains opt-in and must reconcile to both single-quarter incomes', () => {
  const input = structuredClone(group);
  input.members[0].instrumentId = 'XNAS:AAPL';
  const data = board();
  const t = data.topics[0];
  t.packet.subject = 'XNAS:AAPL';
  t.packet.facts = t.packet.facts.filter(f => f.label !== '经营现金流').map(f => ({ ...f, source: 'apple_ir' }));
  t.appleCash = {
    url: 'https://example.org',
    current: { end: '2026-09-30', netIncome: 10, operatingCash: 9, operatingCashYtd: 39, previousOperatingCashYtd: 30 },
    comparator: { end: '2025-09-30', netIncome: 10, operatingCash: 10, operatingCashYtd: 30, previousOperatingCashYtd: 20 },
  };
  assert.equal(holdingFundamentals(input, data, asOf).metrics[2].decline, null);
  assert.equal(holdingFundamentals(input, data, asOf, true).metrics[2].decline, 10);
  t.appleCash.current.netIncome++;
  assert.equal(holdingFundamentals(input, data, asOf, true).metrics[2].decline, null);
  t.appleCash.current.netIncome--;
  t.appleCash.current.operatingCashYtd++;
  assert.equal(holdingFundamentals(input, data, asOf, true).metrics[2].decline, null);
});

function coverageBoard() {
  const topics = [];
  const projections = [];
  for (const [symbol, source, debt] of [['MU', 'micron_ir', 90], ['MSFT', 'microsoft_ir', 50]]) {
    const reports = [];
    for (const date of ['2026-09-30', '2026-06-30']) {
      const labels = ['流动资产合计', '流动负债合计', symbol === 'MU' ? '应收款项' : '应收账款净额',
        '存货', '营运资金', '流动比率', '剔除应收与存货后覆盖倍数'];
      const values = [75e6, debt * 1e6, 15e6, 25e6, (75 - debt) * 1e6, +(75 / debt).toFixed(4), +(35 / debt).toFixed(4)];
      const rows = labels.map((label, i) => ({ label, value: values[i], date, source, filed: '2026-10-15',
        unit: i < 5 ? 'USD' : '倍', url: 'https://example.org/' + symbol }));
      projections.push(...rows.map(r => ({ ...r, label: symbol + ' · ' + r.label })));
      reports.push({}, rows[2], rows[3], rows[0], rows[1], ...Array(7).fill({}));
    }
    topics.push({ feedState: 'ok', state: 'available',
      packet: { subject: 'XNAS:' + symbol, focus: 'balance', facts: reports, demo: false } });
  }
  topics.push({ packet: { focus: 'workingCapital', facts: projections, demo: false } });
  return { demo: false, consistent: true, topics };
}

test('capital weights keep pre-existing shortfalls apart and do not count an exact one as below', () => {
  const board = coverageBoard();
  const equal = holdingCoverage(group, board, asOf, 0, 100);
  assert.equal(equal.before, 10);
  assert.equal(equal.newBelow, 0);
  assert.equal(equal.unknown, 40);
  const tight = holdingCoverage(group, board, asOf, 1, 100);
  assert.equal(tight.newBelow, 50);
  assert.equal(tight.before + tight.newBelow + tight.unknown, 100);
  assert.equal(holdingCoverage({ ...group, demo: true }, board, asOf, 1, 100), null);
  for (const priceDate of ['2026-12-19', null]) {
    const future = { ...group, members: group.members.map(r => ({ ...r, priceDate })) };
    assert.equal(holdingCoverage(future, board, asOf, 1, 100), null);
  }
});

test('capital coverage rejects stale or unmatched issuer data even when the combined snapshot exists', () => {
  for (const mismatch of [{ value: 1 }, { date: '2025-09-30' }, { url: 'other' }, { filed: '2026-12-31' }, { unit: '%' }]) {
    const board = coverageBoard();
    Object.assign(board.topics[0].packet.facts[1], mismatch);
    assert.equal(holdingCoverage(group, board, asOf, 1, 100).covered, 50);
  }
  const board = coverageBoard();
  board.topics[1].feedState = 'unavailable';
  assert.equal(holdingCoverage(group, board, asOf, 1, 100).covered, 10);
  assert.equal(holdingCoverage(group, board, '2027-03-01T00:00:00Z', 1, 100).covered, 0);
});

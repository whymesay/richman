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
const { sharedCitations } = await server.ssrLoadModule('/src/research/signals/sharedCitations.ts');
const { caveats, confirmation } = await server.ssrLoadModule('/src/research/claude/opportunityGap.ts');

const { exposure } = await server.ssrLoadModule('/src/research/signals/exposure.ts');
const { coverage, dailyCapacity, earlyStudy, leadHours } = await server.ssrLoadModule('/src/research/signals/cadence.ts');
const { stress, statements } = await server.ssrLoadModule('/src/research/signals/cashScenario.ts');
const { connections, shockScenario } = await server.ssrLoadModule('/src/research/signals/scenario.ts');
const { modelCash } = await server.ssrLoadModule('/src/research/signals/themeSignals.ts');

const sample = {
  checkedAt: '2026-12-18T20:00:00Z', matched: ['MU', 'AAPL', 'MSFT'], unavailable: 3,
  shares: [
    { symbol: 'MU', currency: 'USD', priceDate: '2026-12-17', weight: .25, leverageAdjusted: .50 },
    { symbol: 'NVDA', currency: 'USD', priceDate: '2026-12-17', weight: .75, leverageAdjusted: .75 },
    { symbol: 'AAPL', currency: 'CAD', priceDate: '2026-12-18', weight: 1, leverageAdjusted: 1 },
  ],
};

test('currency impact uses the share of the entire currency group', () => {
  const { matched, weights, unavailable } = exposure(sample, ['MU', 'AAPL', 'MSFT', 'MU']);
  assert.deepEqual(matched, ['MU', 'AAPL', 'MSFT']);
  assert.equal(unavailable, 3);
  assert.deepEqual(weights.map(w => [w.currency, w.weight, w.exposure, w.exposure * -5]),
    [['USD', .25, .5, -2.5], ['CAD', 1, 1, -5]]);
});

test('no name substring matches, no allocation inferred when prices are missing', () => {
  assert.deepEqual(exposure(sample, ['MSFT']).weights, []);
  assert.deepEqual(exposure(sample, ['MUZZ']).matched, []);
  assert.deepEqual(exposure(sample, ['MUZZ']).weights, []);
});

test('sampling study counts each episode once and only averages timely hits', () => {
  const replay = { episodes: [
    { startAt: '2026-12-06T11:00:00Z', hours: 3 },
    { startAt: '2026-12-07T03:00:00Z', hours: 6 },
    { startAt: '2026-12-14T18:00:00Z', hours: 3 },
  ] };
  assert.deepEqual(coverage(replay, 4), { requests: 6, minimum: 2, maximum: 3, meanWait: 1.2 });
  assert.deepEqual(coverage(replay, 3), { requests: 8, minimum: 3, maximum: 3, meanWait: 1 });
  assert.equal(coverage({ episodes: [] }, 6).meanWait, null);
});

test('capital expenditure shock fixes principal and reconciles the original quarter', () => {
  const base = { operating: 100, purchases: 40, principal: 5, profit: 50, free: 55 };
  assert.deepEqual(stress(base, 20, 25), { remaining: 25, conversion: .5, breakEven: .45 });
  assert.equal(stress({ ...base, free: 60 }, 0, 0), null);
  assert.equal(stress({ ...base, profit: 0 }, 0, 0).conversion, null);
  assert.equal(stress({ ...base, operating: -100, free: -145 }, 20, 0).remaining, -165);
  assert.equal(stress(base, 40, 200).breakEven, null);
  assert.equal(stress(base, 101, 0), null);
});

test('apple reconciled quarters are separate from reported cumulative totals', () => {
  const current = { end: '2026-09-30', operatingCash: 25, capex: 15, operatingCashYtd: 199, freeCash: 10, netIncome: 8 };
  const [row] = statements({ lead: { appleCash: { current, comparator: current } } });
  assert.equal(row.operating, 25);
  assert.equal(stress(row, 0, 0).remaining, 10);
});

test('early lead ends at confirmation and never counts simultaneous or future observations', () => {
  const episode = (start, confirm, nextDay, hours = 5) => ({
    startAt: '2026-12-10T' + start + ':00:00Z',
    sustainedAt: confirm && '2026-12-10T' + confirm + ':00:00Z', nextDay, hours,
  });
  const replay = { episodes: [
    episode('01', '02', 'normal'), episode('05', '06', 'continued'),
    episode('10', '12', 'reversed'), episode('15', '15', 'missing'), episode('20', null, 'pending'),
  ] };
  const study = earlyStudy(replay, 4, 0);
  assert.deepEqual(study, {
    upgraded: 3, direct: 1, unconfirmed: 1, median: 1, minimum: 0, maximum: 2,
    normal: 1, continued: 1, reversed: 1, paired: 3,
  });
  assert.equal(earlyStudy(replay, 4, 1).maximum, 1);
  assert.equal(earlyStudy(replay, 4, 2).maximum, 0);
  assert.equal(leadHours(episode('02', '01', 'normal')), null);
  assert.equal(leadHours(episode('02', '07', 'normal')), null);
  assert.equal(earlyStudy({ episodes: replay.episodes.slice(1) }, 3, 0).median, 1.5);
  assert.equal(earlyStudy({ episodes: [] }, 3, 0).median, null);
});

test('full-day plans reserve manual capacity before allocating grid and weekly requests', () => {
  const plan = { gridHours: 4, dailyRequests: 24 };
  assert.deepEqual(dailyCapacity(plan, 24), { effective: 22, reserve: 2 });
  assert.equal(dailyCapacity(plan, 12).effective, 10);
  assert.equal(dailyCapacity(plan, 11).effective, 11);
  assert.equal(dailyCapacity(plan, 0).effective, 0);
  assert.equal(dailyCapacity({ gridHours: 3, dailyRequests: 9 }, 24).effective, 9);
  assert.equal(dailyCapacity({ gridHours: 4, dailyRequests: 0 }, 24).effective, 0);
});

test('overlapping notices remain one holding per ticker, with each exposure applied once', () => {
  const lead = (id, direction, category) => ({ id, lead: { symbols: ['MU', 'MU'], direction, category } });
  const groups = connections([lead('1', 'risk', 'earnings'), lead('2', 'opportunity', 'grid'),
    { ...lead('3', 'risk', 'earnings'), closedAt: '2026-12-19' }]);
  assert.equal(groups.length, 1);
  assert.equal(groups[0].related.length, 2);
  assert.equal(groups[0].conflict, true);
  const changes = new Map([['MU', -10], ['NVDA', 5]]);
  const outcome = shockScenario(sample.shares.slice(0, 2), changes);
  assert.equal(outcome.weight, 1);
  assert.equal(outcome.total, -1.25);
  assert.deepEqual(outcome.ranked, [['MU', -5], ['NVDA', 3.75]]);
  assert.equal(shockScenario([sample.shares[1], sample.shares[1]], changes), null);
  assert.equal(shockScenario(sample.shares, new Map([['MU', Infinity]])), null);
});

test('cash sensitivity holds the prior-year balance fixed and rejects mismatched evidence', () => {
  const facts = Array.from({ length: 29 }, (_, i) => ({
    label: i % 2 ? '购置固定资产支出' : '经营现金流', date: i < 4 ? '2026-09-30' : '2025-09-30',
    source: 'microsoft_ir', unit: 'USD', filed: '2026-10-28', value: ({ 2: 100, 3: 80, 6: 90, 7: 50 })[i],
  }));
  const event = { lead: { packet: { focus: 'capexCycle', facts } }, cycle: [
    { symbol: 'MSFT', filed: '2026-10-28', end: '2026-09-30', prior: '2025-09-30', remainingCash: 20, priorRemainingCash: 40 },
  ] };
  const estimate = modelCash(event, 0, 25);
  assert.equal(estimate.after, 0);
  assert.equal(estimate.delta, -20);
  assert.equal(estimate.priorDelta, -40);
  assert.equal(estimate.target, 140);
  facts[3].source = 'nvidia_ir';
  assert.equal(modelCash(event, 0, 25), null);
});

test('review groups flag contrary evidence without double counting one security or mixing currencies', async () => {
  const { reviewExposure } = await server.ssrLoadModule('/src/research/signals/exposure.ts');
  const item = (id, symbols, direction, challenging = 0) => ({
    id, lead: { symbols, direction }, assessment: { challenging }, closedAt: null,
    validUntil: '2026-12-23T01:00:00Z',
  });
  const first = item('one', ['MU', 'MU', 'MSFT'], 'risk');
  const events = [
    first, first, item('two', ['MU'], 'opportunity'), item('three', ['AAPL'], 'mixed', 1),
    { ...item('four', ['MU'], 'risk', 1), closedAt: sample.checkedAt },
    { ...item('five', ['MSFT'], 'opportunity', 1), validUntil: sample.checkedAt },
  ];
  const { ranked, questioned, totals } = reviewExposure(sample, events, sample.checkedAt);
  assert.deepEqual(ranked.map(x => x.symbol), ['AAPL', 'MU', 'MSFT']);
  assert.deepEqual(ranked.map(x => x.related.length), [1, 2, 1]);
  assert.equal(ranked[1].conflict, true);
  assert.deepEqual(ranked[2].weights, []);
  assert.equal(totals.find(x => x.currency === 'USD').weight, .25);
  assert.equal(questioned.find(x => x.currency === 'USD').exposure, .5);
  assert.equal(questioned.find(x => x.currency === 'CAD').weight, 1);
  assert.equal(reviewExposure(sample, events, '2026-12-24T00:00:00Z').ranked.length, 0);
});

test('linked observations need two cited, active reports with the same disclosed value', () => {
  const fact = { source: 'treasury_tips', label: '实际收益率', date: '2026-12-18', value: 2.84, unit: '%', basis: 'TIPS' };
  function report(id) {
    return { id, openedAt: '2026-12-18', validUntil: '2026-12-20', lead: { packet: { facts: [fact] } },
      result: { id, createdAt: '2026-12-18', reading: { observation: { refs: ['E1'] } } } };
  }
  const one = report('one');
  const two = report('two');
  const dashboard = { now: '2026-12-19', paths: [{ key: 'policy', events: ['two'] }], events: [one, two] };
  const linked = () => sharedCitations(dashboard, one, 'prices');
  assert.equal(linked().length, 1);
  for (const change of [{ value: 2.89 }, { unit: 'bp' }, { filed: '2026-12-20' }, { basis: '名义' }]) {
    two.lead.packet.facts = [{ ...fact, ...change }];
    assert.equal(linked().length, 0);
  }
  two.lead.packet.facts = [fact];
  two.result.reading.observation.refs = [];
  assert.equal(linked().length, 0);
  two.result.agent = { comparison: { refs: ['X1'] }, steps: [], evidence: [{ ref: 'X1', fact }] };
  assert.equal(linked()[0].overlap[0].otherRef, 'X1');
  two.result.agent.steps.push({ tool: 'sensitivity', refs: ['X1'] });
  assert.equal(linked().length, 0);
  two.result.agent.steps = [];
  two.closedAt = '2026-12-19';
  assert.equal(linked().length, 0);
});

test('direction, a signed threshold and an unobserved credit spread stay separate', () => {
  assert.equal(confirmation('crossZero', 'increase', null, 0).met, false);
  assert.equal(confirmation('outsideRange', 'decrease', { low: 2.07 }, 2.07).met, false);
  assert.equal(confirmation('outsideRange', 'decrease', { low: 2.07 }, 2.06).met, true);
  assert.match(caveats({ hypothesis: '净买入回升并转正' })[0], /严格大于零/);
  assert.match(caveats({ hypothesis: '若信用利差回落' })[0], /尚无同口径数据/);
});

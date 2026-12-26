import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { project, assumptions, implied, draftCases, sensitivity, priceDrivers } = await loadModule('/src/research/company/valuation.ts');
const { directionMatch, periodConflict, focusQuality } = await loadModule('/src/research/company/quality.ts');
const { reviewStarts, middle } = await loadModule('/src/stocks/sampling.ts');
const { filingWindow } = await loadModule('/src/stocks/closeWindow.ts');
const { reviewOpinion } = await loadModule('/src/stocks/opinionReview.ts');

const { defaults: valuationInputs, annualInputs } = await loadModule('/src/research/company/valuationInputs.ts');
const { peers } = await loadModule('/src/research/company/peers.ts');
const { rollingTrail } = await loadModule('/src/research/company/rollingTrail.ts');
const { statementCash } = await loadModule('/src/research/company/statementCash.ts');

const { fmt, delta } = await loadModule('/src/research/company/common.tsx');

test('display equal ratios without signed zeros while preserving small changes and missing amounts', () => {
  for (const n of [0, -0, -1e-13, 4.7 - 4.700000000000001, .1 + .2 - .3]) {
    assert.equal(delta(n, ' 个百分点'), '0 个百分点');
    assert.equal(fmt(n, '%'), '0%');
  }
  assert.equal(delta(.001), '+0.001%');
  assert.equal(fmt(-.0012), '-0.0012');
  assert.equal(delta(-3.456), '-3.46%');
  assert.equal(delta(null), '—');
  assert.equal(delta(Infinity), '—');
  assert.equal(fmt(5322.109, '', 1), '5,322.1');
});

const defaults = { price: '100', eps: '5', growth: '10', multiple: '20', years: '3', discount: '10' };

test('price-implied annualized EPS growth inverts the saved scenario including negative growth', () => {
  const input = assumptions(defaults);
  assert.equal(project(input, input).gap, 0);
  assert.ok(Math.abs(implied(input, input.multiple).growth - 10) < 1e-10);
  assert.equal(implied({ ...input, discount: 0 }, 20).growth, 0);
  assert.ok(implied(input, 40).growth < 0);
  assert.ok(implied(input, 16).growth > 10);
  for (const years of [1, 3, 5, 10]) {
    for (const discount of [0, 2.5, 10, 100]) {
      for (const multiple of [0.5, 20, 500]) {
        const basis = { ...input, years, discount };
        const { growth } = implied(basis, multiple);
        assert.ok(Math.abs(project(basis, { growth, multiple }).present - 100) < 1e-8);
      }
    }
  }
});

test('nominal earnings and multiple effects reconcile without confusing price changes with discounted values', () => {
  const input = assumptions(defaults);
  const same = priceDrivers(input, project(input, input));
  assert.ok(Math.abs(same.rerating) < 1e-10);
  assert.ok(Math.abs(same.annual - 10) < 1e-10);
  assert.equal(same.initial, 20);
  for (const years of [1, 5, 10]) {
    const basis = { ...input, years };
    for (const multiple of [0.01, 16, 20, 50, 500]) {
      const point = project(basis, { growth: 5, multiple });
      const drivers = priceDrivers(basis, point);
      assert.ok(Math.abs(100 + drivers.earnings + drivers.rerating - point.terminal) < 1e-9);
      assert.ok(Math.abs(100 * (1 + drivers.annual / 100) ** years - point.terminal) < 1e-9);
      assert.equal(drivers.comparable, true);
    }
  }
  const tiny = { ...input, eps: .0001 };
  assert.equal(priceDrivers(tiny, project(tiny, tiny)).comparable, false);
});

test('valuation grid changes both axes, does not silently treat blanks as zero and respects record limits', () => {
  const input = assumptions(defaults);
  for (const [field, invalid] of Object.entries({
    years: ['0', '11', '2.5'], eps: ['-4', '0'], multiple: ['0', '501'],
    price: ['0', 'Infinity'], growth: ['201', '-96'], discount: ['101', '-1'],
  })) {
    for (const value of [...invalid, '', '   ']) assert.equal(assumptions({ ...defaults, [field]: value }), null);
  }
  const { rows, multiples } = sensitivity(input);
  assert.deepEqual(multiples, [16, 18, 20, 22, 24]);
  assert.deepEqual(rows.map(row => row.growth), [0, 5, 10, 15, 20]);
  assert.equal(rows[2].values[2].gap, 0);
  assert.ok(rows[4].values[4].gap > 0 && rows[0].values[0].gap < 0);
  assert.deepEqual(draftCases(rows[1].values[1]), [
    { growth: 0, multiple: 16.2 }, { growth: 5, multiple: 18 }, { growth: 10, multiple: 19.8 },
  ]);
  assert.equal(sensitivity({ ...input, multiple: 500 }).rows[4].values[4], null);
  assert.equal(sensitivity({ ...input, growth: -95 }).rows[0].values[3], null);
  assert.deepEqual(draftCases({ growth: 200, multiple: 500 })[2], { growth: 200, multiple: 500 });
});

test('trailing comparisons have an independent disclosure date, no fallback and no divergence at zero', () => {
  const signal = { direction: 'bullish', sessionDate: '2026-02-20' };
  const quality = {
    trend: 'improving', status: 'ready', comparisonAfter: '2026-02-19',
    bridge: { growthPct: 3, operatingChange: 0, cashChange: -5 },
    rolling: { trend: 'weakening', comparisonAfter: '2026-02-20', growthPct: -4, operatingChange: 1, cashChange: -2 },
  };
  assert.equal(directionMatch(signal, focusQuality(quality, false)), 'aligned');
  assert.equal(directionMatch(signal, focusQuality(quality, true)), 'pending');
  assert.equal(directionMatch({ ...signal, sessionDate: '2026-02-23' }, focusQuality(quality, true)), 'opposed');
  assert.equal(periodConflict(quality), '收入单季增、近一年降');
  assert.equal(periodConflict({ ...quality, bridge: { ...quality.bridge, growthPct: 0 } }), null);
  assert.equal(focusQuality({ ...quality, rolling: null }, true).bridge, null);
  const cash = {
    bridge: { growthPct: 1, cashChange: 10, purchaseBasis: 'productivePurchases' },
    rolling: { growthPct: 2, cashChange: -15, purchaseBasis: 'capex' },
  };
  assert.equal(periodConflict(cash), null);
  cash.bridge.purchaseBasis = 'capex';
  assert.equal(periodConflict(cash), '自由现金流单季增、近一年降');
});

function view() {
  const bars = Array.from({ length: 23 }, (_, i) => ({
    sessionDate: '2025-01-' + String(i + 1).padStart(2, '0'),
    close: i === 2 ? 120 : i === 3 ? 90 : 100 + i,
  }));
  const entry = {
    direction: 'bearish', instrumentId: 'XNAS:ABC', demo: false,
    anchor: { source: 'alpha', currency: 'USD', signal: { ...bars[0], nextSession: bars[1].sessionDate, direction: 'neutral' } },
  };
  const overview = {
    instrument: { id: entry.instrumentId, assetClass: 'equity', currency: 'USD' },
    marketMeta: { source: 'alpha', status: 'fresh' },
    outlook: { signal: { ...bars.at(-1), direction: 'bullish' }, status: 'ready', sessions: bars.length }, bars,
  };
  return { entry, overview };
}

function periodView() {
  const { entry, overview } = view();
  const { bars } = overview;
  overview.outlook.signal.referenceDate = bars[2].sessionDate;
  overview.outlook.relative = {
    source: 'other', snapshotId: 'spy1', benchmarkId: 'ARCX:SPY',
    closeByDate: Object.fromEntries(bars.map(({ sessionDate }, i) => [sessionDate, 200 + i])),
  };
  const quality = {
    status: 'ready', instrumentId: entry.instrumentId, demo: false,
    comparisonAfter: bars[1].sessionDate, rolling: { comparisonAfter: bars[5].sessionDate },
    current: { source: 'sec', filedKnown: true }, prior: { source: 'sec', filedKnown: true },
    rollingEvidence: {
      current: { terms: [{ filedKnown: true, observed: '2025-01-10T03:00:00Z' }] },
      prior: { terms: [{ filedKnown: true, observed: '2025-01-02T16:00:00Z' }] },
    },
  };
  return { entry, overview, quality };
}

test('post-filing returns begin at the next full close, respect the latest rolling input and flag later collection', () => {
  const { entry, overview, quality } = periodView();
  const single = filingWindow(overview, quality, false);
  assert.equal(single.status, 'ready');
  assert.equal(single.first.sessionDate, '2025-01-03');
  assert.equal(single.sessions, 20);
  assert.equal(single.pct, 200 / 120);
  assert.equal(single.drawdown, -25);
  assert.equal(single.benchmark.pct, 2000 / 202);
  assert.equal(single.benchmark.excess, single.pct - 2000 / 202);
  assert.equal(single.overlaps, false);
  assert.equal(single.collectedLater, null);
  const rolling = filingWindow(overview, quality, true);
  assert.equal(rolling.first.sessionDate, '2025-01-07');
  assert.equal(rolling.sessions, 16);
  assert.equal(rolling.pct, 1600 / 106);
  assert.equal(rolling.overlaps, true);
  assert.equal(rolling.collectedLater, '2025-01-09');
  assert.equal(rolling.benchmark.pct, 1600 / 206);
  assert.equal(reviewOpinion(entry, overview).benchmark.excess, 11);
});

test('a holiday, incomplete opening history, stale price and latest-only close are distinct', () => {
  const { overview, quality } = periodView();
  quality.comparisonAfter = '2025-01-04';
  overview.bars.splice(3, 2);
  overview.outlook.sessions = overview.bars.length;
  assert.equal(filingWindow(overview, quality, false).first.sessionDate, '2025-01-06');
  quality.comparisonAfter = '2025-01-22';
  assert.equal(filingWindow(overview, quality, false).status, 'waiting');
  quality.comparisonAfter = '2025-01-23';
  assert.equal(filingWindow(overview, quality, false), null);
  quality.comparisonAfter = '2025-01-01';
  overview.outlook.sessions--;
  assert.equal(filingWindow(overview, quality, false).status, 'missing');
  quality.instrumentId = 'XNAS:XYZ';
  assert.equal(filingWindow(overview, quality, true), null);
  quality.instrumentId = overview.instrument.id;
  quality.demo = true;
  assert.equal(filingWindow(overview, quality, true), null);
  quality.demo = false;
  overview.marketMeta.status = 'stale';
  assert.equal(filingWindow(overview, quality, false), null);
});

test('SPY needs every aligned date, currency and mode for both post-filing and marked close comparisons', () => {
  for (const modify of [
    ({ relative }) => { relative.benchmarkId = 'XNAS:OTHER'; },
    ({ relative }) => { relative.source = 'demo'; },
    ({ relative }) => { relative.snapshotId = ''; },
    ({ relative }) => { delete relative.closeByDate['2025-01-12']; },
    ({ relative }) => { relative.closeByDate['2025-01-23'] = 0; },
    ({ relative }) => { relative.closeByDate = undefined; },
    ({ overview, entry }) => { entry.anchor.currency = overview.instrument.currency = 'EUR'; },
  ]) {
    const { entry, overview, quality } = periodView();
    modify({ relative: overview.outlook.relative, overview, entry });
    assert.equal(filingWindow(overview, quality, true).benchmark, null);
    assert.equal(reviewOpinion(entry, overview).benchmark, null);
  }
});

function sampleView() {
  const { overview } = view();
  const bars = overview.bars = Array.from({ length: 72 }, (_, i) => ({
    sessionDate: new Date(Date.UTC(2025, 0, i + 1)).toISOString().slice(0, 10),
    open: 100, low: 80, high: 120, close: [105, 101, 100, 98, 90][i % 5],
  }));
  const directions = overview.outlook.directionsByDate = Object.fromEntries(
    bars.slice(49).map((bar, i) => [bar.sessionDate, i % 2 ? 'bearish' : 'bullish']));
  overview.outlook.signal = { ...bars.at(-1), direction: directions[bars.at(-1).sessionDate] };
  overview.outlook.sessions = bars.length;
  const samples = [49, 54, 59, 64].map(i => ({
    direction: directions[bars[i].sessionDate], signalDate: bars[i].sessionDate,
    entryDate: bars[i + 1].sessionDate, entryOpen: 100,
    endDate: bars[i + 5].sessionDate, endClose: 90, returnPct: -10,
  }));
  return { overview, review: { horizon: 5, samples } };
}

test('all start dates use fixed steps, next open, fixed horizon and a separate unconditional median', () => {
  const { overview, review } = sampleView();
  const check = reviewStarts(overview, review, 'bullish');
  assert.equal(check.count, 5);
  assert.equal(check.mixed, true);
  assert.deepEqual(check.starts.map(s => s.median), [-10, 5, 1, 0, -2]);
  assert.deepEqual(check.starts.map(s => s.selected.length), [2, 2, 2, 1, 2]);
  for (const { selected } of check.starts) {
    for (const [i, row] of selected.entries()) {
      assert(row.date < row.entry.sessionDate);
      if (i) assert(selected[i - 1].end.sessionDate <= row.date);
    }
  }
  assert.equal(reviewStarts(overview, review, 'neutral'), null);
  overview.bars[51].open = 110;
  overview.bars[61].open = 110;
  const changed = reviewStarts(overview, review, 'bullish').starts[1];
  assert.equal(changed.median, 5);
  assert.notEqual(changed.baseline, changed.median);
  const all = reviewStarts(overview, review, 'all');
  assert.deepEqual(all.starts.map(s => s.selected.length), [4, 4, 4, 3, 3]);
  assert.equal(all.starts[1].median, changed.baseline);
  assert.equal(middle([1, 6, 2, 9]), 4);
  assert.equal(middle([]), null);
});

test('bad openings skip a window without shifting the next signal and mismatched history withdraws the diagnostic', () => {
  const { overview, review } = sampleView();
  overview.bars[51].open = 150;
  const offset = reviewStarts(overview, review, 'all').starts[1];
  assert.equal(offset.selected.length, 3);
  assert.equal(offset.selected[0].date, overview.bars[55].sessionDate);
  overview.bars[50].open = 0;
  assert.equal(reviewStarts(overview, review, 'all'), null);
  review.samples.shift();
  assert.equal(reviewStarts(overview, review, 'all').starts[0].selected.length, 3);
  review.samples[0].returnPct = 12;
  assert.equal(reviewStarts(overview, review, 'all'), null);
  review.samples[0].returnPct = -10;
  delete overview.outlook.directionsByDate[overview.bars[51].sessionDate];
  assert.equal(reviewStarts(overview, review, 'all'), null);
});

test('opinion review measures the close path without flipping the sign for a bearish note', () => {
  const { entry, overview } = view();
  assert.deepEqual(reviewOpinion(entry, overview), {
    status: 'ready', end: '2025-01-23', direction: 'bullish', sessions: 22, pct: 22, aligned: false,
    drawdown: -25, after5: 5, after20: 20, benchmark: null,
  });
  assert.equal(reviewOpinion({ ...entry, direction: 'bullish' }, overview).aligned, true);
  assert.equal(reviewOpinion({ ...entry, anchor: null }, overview), null);
  assert.equal(reviewOpinion({ ...entry, direction: null }, overview), null);
  const early = { ...overview, bars: overview.bars.slice(0, 3),
    outlook: { ...overview.outlook, sessions: 3, signal: overview.bars[2] } };
  assert.equal(reviewOpinion(entry, early).after5, null);
  const today = { ...overview, bars: [overview.bars[0]], outlook: { ...overview.outlook, signal: overview.bars[0] } };
  assert.equal(reviewOpinion(entry, today).status, 'waiting');
});

test('opinion review refuses revised, stale, disjoint, cross-source and cross-mode observations', () => {
  for (const [expected, modify] of [
    ['revised', ({ overview }) => { overview.bars[0].close /= 2; }],
    ['stale', ({ overview }) => { overview.outlook.status = 'stale'; }],
    ['stale', ({ overview }) => { overview.bars.pop(); }],
    ['missing', ({ overview }) => { overview.outlook.sessions--; }],
    ['missing', ({ overview }) => { overview.bars.splice(1, 1); }],
    ['source', ({ overview }) => { overview.marketMeta.source = 'beta'; }],
    ['source', ({ overview }) => { overview.instrument.currency = 'JPY'; }],
    ['source', ({ entry }) => { entry.demo = true; }],
    ['source', ({ entry }) => { entry.instrumentId = 'XNAS:OTHER'; }],
  ]) {
    const data = view();
    modify(data);
    assert.deepEqual(reviewOpinion(data.entry, data.overview), { status: expected });
  }
});

test('annual fallback uses the last released year as of the demo close, without reaching through losses', () => {
  const row = { source: 'demo', period: 'annual', eps: 3.123456789, filedKnown: true, end: '2025-12-31', filed: '2026-02-05' };
  const newer = { ...row, eps: 9, end: '2026-12-31', filed: '2027-02-05' };
  const price = { source: 'demo', date: '2026-11-30', value: 193.98 };
  const page = { demo: true, today: '2027-04-19', valuationInputs: { price }, filings: [newer, row] };
  assert.equal(annualInputs(page).eligible.end, row.end);
  assert.equal(valuationInputs(page).fields.eps, '3.123456789');
  assert.equal(valuationInputs(page).eps.date, '2025-12-31');
  const real = { ...row, source: 'sec' };
  const live = { ...page, today: '2026-11-30', demo: false, filings: [real] };
  assert.equal(valuationInputs(live).fields.price, '');
  assert.equal(valuationInputs(live).fields.eps, '3.123456789');
  assert.equal(valuationInputs({ ...live, today: '2027-05-02' }).fields.eps, '');
  for (const eps of [0, -1, null]) {
    const loss = { ...real, eps, end: '2026-06-30', filed: '2026-08-04' };
    assert.equal(valuationInputs({ ...live, filings: [loss, real] }).fields.eps, '');
    if (eps != null) assert.equal(valuationInputs({ ...live, filings: [{ ...loss, period: 'quarter' }, real] }).fields.eps, '');
  }
});

test('live price and TTM earnings require a recent compatible pair and a matching feed', () => {
  const price = { value: 100.1, source: 'yahoo', date: '2026-11-25' };
  const trailingEps = { value: 5, source: 'yahoo', date: '2026-11-28' };
  const row = { source: 'sec', period: 'annual', filedKnown: true, eps: 3, end: '2026-09-30', filed: '2026-10-29' };
  const page = { today: '2026-11-30', demo: false, filings: [row], valuationInputs: { price, trailingEps } };
  const input = valuationInputs(page);
  assert.equal(input.fields.eps, '5');
  assert.equal(input.fields.price, '100.1');
  assert.equal(valuationInputs({ ...page, valuationInputs: { price } }).fields.eps, '');
  assert.equal(valuationInputs({ ...page, filings: [{ ...row, filed: '2026-11-29' }] }).fields.eps, '');
  page.valuationInputs.price = { ...price, date: '2026-11-23' };
  assert.equal(valuationInputs(page).fields.price, '100.1');
  page.valuationInputs.trailingEps = { ...trailingEps, date: '2026-11-30' };
  assert.equal(valuationInputs(page).fields.price, '');
  page.valuationInputs.trailingEps = { ...trailingEps, date: '2026-12-01' };
  assert.equal(valuationInputs(page).fields.eps, '');
  page.valuationInputs.trailingEps = { ...trailingEps, value: -2 };
  assert.equal(valuationInputs(page).fields.eps, '');
});

test('operating history does not count missing, different definitions or zero as opposite moves', () => {
  function period(end, profit, cash, purchaseBasis = 'capex', revenueBasis = 'reported') {
    return { current: { end, revenueBasis },
      rolling: { purchaseBasis, operatingChange: profit, cashChange: cash, cashMarginChangePp: -2, marginChangePp: 2 } };
  }
  const rows = [period('6', 2, -3), period('5', -5, -9), period('4', -5, 0), period('3', 2, null),
    period('2', 100, -10, 'productivePurchases'), period('1', -300, 20, 'capex', 'operating')];
  const data = rollingTrail(rows, 'amounts');
  assert.equal(data.comparable, 3);
  assert.equal(data.opposed, 1);
  assert.equal(data.high, 100);
  assert.equal(data.low, -9);
  assert.deepEqual(data.points.map(p => p.cash), [null, null, null, 0, -9, -3]);
  assert.deepEqual(data.points.map(p => p.profit), [null, 100, 2, -5, -5, 2]);
  const flat = rollingTrail([period('1', 0, 0)], 'amounts');
  assert.equal(flat.zero, 50);
  assert.equal(flat.opposed, 0);
  assert.equal(rollingTrail(rows, 'margins').opposed, 4);
});

test('cash history keeps original direct amounts independent from SEC cumulative evidence', () => {
  const proof = { cash: 52, capex: 30, purchaseBasis: 'productivePurchases' };
  const raw = { source: 'sec', period: 'quarter', cash: null, capex: null, productivePurchases: null, secCash: proof };
  const result = statementCash(raw);
  assert.deepEqual(result, { productive: true, amount: 22, cash: 52, charge: 30, derived: true });
  assert.equal(raw.cash, null);
  assert.equal(statementCash({ ...raw, cash: 90 }).amount, null);
  assert.equal(statementCash({ ...raw, source: 'yahoo' }).amount, null);
  assert.equal(statementCash({ ...raw, cash: 81, capex: 22 }).amount, 59);
  assert.equal(statementCash({ ...raw, cash: 81, capex: -22 }).amount, null);
  assert.equal(statementCash({ ...raw, cash: 81, productivePurchases: 22 }).productive, true);
});

test('peer comparison verifies both instruments and latest endpoints, preserving distinct purchase and revenue bases', () => {
  function side(instrumentId) {
    return {
      instrumentId, demo: false, status: 'ready',
      current: { end: '2026-06-30', source: 'sec', revenueBasis: 'reported' },
      prior: { end: '2025-06-30', source: 'sec' },
      rolling: { growthPct: 4, marginChangePp: 1, purchaseBasis: 'capex' },
      rollingEvidence: { current: { revenue: 200, cash: 60, capex: 30, operating: 50 } },
    };
  }
  const a = side('XNAS:A');
  const b = side('XNAS:B');
  const page = { instrument: { id: a.instrumentId }, peer: { id: b.instrumentId }, quality: a, peerQuality: b, demo: false };
  const pair = () => peers(page, 'ttm');
  assert.equal(pair().a.freeMargin, 15);
  assert.equal(pair().a.operating, 25);
  assert.equal(pair().b.purchases, 15);
  assert.ok(pair().purchase && pair().revenue && pair().yoy);
  b.rolling.purchaseBasis = 'productivePurchases';
  b.current.revenueBasis = 'total';
  b.prior.end = '2025-08-01';
  assert.ok(!pair().purchase && !pair().revenue && !pair().yoy);
  assert.equal(pair().b.freeMargin, 15);
  b.rollingEvidence.current.capex = null;
  assert.equal(pair().b.free, null);
  assert.equal(pair().b.freeMargin, null);
  b.current.end = '2026-07-31';
  assert.ok(pair());
  b.current.end = '2026-08-01';
  assert.equal(pair(), null);
  b.current.end = '2026-06-30';
  for (const updates of [{ status: 'stale' }, { demo: true }, { instrumentId: 'XNAS:A' }, { rolling: null }]) {
    assert.equal(peers({ ...page, peerQuality: { ...b, ...updates } }, 'ttm'), null);
  }
});

test('reported peer comparison retains the reconciled single quarter but excludes ambiguous and different periods', () => {
  const filing = { period: 'quarter', source: 'sec', start: '2026-04-01', end: '2026-06-30', revenue: 200, operating: 40,
    secCash: { cash: 61, capex: 25, purchaseBasis: 'capex' } };
  const company = { instrument: { id: 'A' }, peer: { id: 'B' }, filings: [filing], demo: false };
  const match = (...peerFilings) => peers({ ...company, peerFilings }, 'quarter');
  assert.equal(match(filing).a.free, 36);
  assert.equal(match(filing).a.freeMargin, 18);
  assert.equal(match(filing).a.inferred, true);
  assert.equal(match({ ...filing, start: '2026-04-12' }), null);
  assert.equal(match({ ...filing, source: 'demo' }), null);
  assert.equal(match(filing, { ...filing, end: '2026-06-29' }), null);
});

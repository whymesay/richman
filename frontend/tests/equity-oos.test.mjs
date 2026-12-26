import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { isBear, groupFor, validatedChoice, bearOptions, rate, delta, filingUrl } =
  await loadModule('/src/stocks/validation/model.ts');
const { matchesCheck } = await loadModule('/src/stocks/judgmentMetrics.ts');

const { risk, observedBand } = await loadModule('/src/stocks/validation/risk.ts');
const fromData = async file => {
  const { readFile } = await import('node:fs/promises');
  return JSON.parse(await readFile(new URL('../src/stocks/validation/data/' + file + '.json', import.meta.url), 'utf8'));
};

test('new, retained and withdrawn shorts do not depend on performance', () => {
  const vote = (left, right, change) => ['TEST', '2022-06-01', '', '', left, right, 50, change];
  for (const move of [-40, 0, 40]) {
    const added = vote('neutral', 'bearish', move);
    assert.ok(isBear(added, 'added') && isBear(added, 'candidate'));
    assert.equal(isBear(added, 'original'), false);
    const removed = vote('bearish', 'bullish', move);
    assert.ok(isBear(removed, 'removed') && isBear(removed, 'original'));
    assert.equal(isBear(removed, 'candidate'), false);
    assert.ok(isBear(vote('bearish', 'bearish', move), 'kept'));
  }
});

test('group selection and query validation preserve missing outcomes', () => {
  assert.ok(groupFor({ held: true, status: 'outside' }, 'unseen'));
  assert.ok(groupFor({ held: false, status: 'outside' }, 'former'));
  assert.ok(!groupFor({ held: false, status: 'outside' }, 'unseen'));
  assert.equal(validatedChoice('constructor', bearOptions, 'candidate'), 'candidate');
  assert.equal(validatedChoice('added', bearOptions, 'candidate'), 'added');
  assert.equal(rate(0, 0), '—');
  assert.equal(rate(0, 12), '0.0%');
  assert.equal(delta(null), '—');
  assert.equal(delta(.0155), '+0.02 pp');
});

test('SEC links require a full CIK and an accession, never a user-controlled domain', () => {
  assert.equal(filingUrl('0000000088', '0000123456-25-000012'),
    'https://www.sec.gov/Archives/edgar/data/88/000012345625000012/0000123456-25-000012-index.htm');
  assert.equal(filingUrl('33', '0000123456-25-000012'), null);
  assert.equal(filingUrl('0000000088', '//unknown.test/path'), null);
});

test('a missing or stale challenge is never a live research disagreement', () => {
  const row = { current: { direction: 'neutral' }, experiment: { direction: 'bearish' } };
  assert.ok(matchesCheck(row, false, 'challenge'));
  assert.ok(matchesCheck(row, false, 'risk'));
  assert.equal(matchesCheck({ ...row, experiment: null }, false, 'challenge'), false);
  assert.equal(matchesCheck({ ...row, current: { issue: 'stale' } }, false, 'risk'), false);
  assert.equal(matchesCheck({ ...row, experiment: { direction: 'neutral' } }, false, 'challenge'), false);
});

test('a score group belongs to the exact artifact and has the correct interval edges', async () => {
  const report = await fromData('report');
  assert.equal(risk.modelSha, report.modelSha);
  assert.equal(observedBand('another-model', .5), null);
  assert.equal(observedBand(risk.modelSha, .4999).min, 45);
  assert.equal(observedBand(risk.modelSha, .5).min, 50);
  assert.equal(observedBand(risk.modelSha, .99), null);
  assert.equal(risk.bands.reduce((sum, b) => sum + b.n, 0), report.full.eligible);
  assert.equal(risk.bands.reduce((sum, b) => sum + b.down, 0), report.full.down);
  assert.equal(risk.bands.reduce((sum, b) => sum + b.up, 0), report.full.up);
});

test('every short bears its own financing cost and the SEC record predates the signal', async () => {
  const [rows, fees, study, companies, forward] = await Promise.all(
    ['bearish', 'costs', 'report', 'companies', 'forward'].map(fromData));
  assert.equal(rows.length, fees.length);
  const registry = new Map(companies.map(c => [c.symbol, c]));
  assert.equal(companies.length, study.coverage.roster);
  assert.equal(companies.filter(c => c.now).length, forward.n);
  assert.ok(forward.signal < forward.entry && forward.entry < forward.end);
  assert.equal(forward.observed, null);
  assert.equal(forward.modelSha, study.modelSha);
  const total = { original: [0, 0, 0], candidate: [0, 0, 0] };
  rows.forEach((r, i) => {
    const [div, fee, net] = fees[i];
    assert.ok(r[9] < r[1] && r[1] < r[2] && r[2] < r[3]);
    assert.ok(filingUrl(registry.get(r[0]).cik, r[10]));
    const days = (Date.parse(r[3]) - Date.parse(r[2])) / 86400000;
    assert.ok(Math.abs(fee - study.costs.roundTripPct - days * study.costs.borrowYearPct / 365) < 1e-6);
    assert.ok(div >= 0 && Math.abs(net + r[7] + fee + div) < 1e-6);
    for (const [model, j] of [['original', 4], ['candidate', 5]]) {
      if (r[j] !== 'bearish') continue;
      total[model][0]++;
      total[model][1] += Number(r[7] < 0);
      total[model][2] += Number(net > 0);
    }
  });
  for (const model of Object.keys(total)) {
    assert.deepEqual(total[model], [study.full[model].bear, study.full[model].bearHits, risk.full[model].profitable]);
  }
});

test('replication uses a disjoint cohort, the original frozen version and all reported short cases', async () => {
  const [main, study, data, etf, primary] = await Promise.all(
    ['report', 'transfer', 'transferCases', 'ijh', 'companies'].map(fromData));
  assert.equal(study.modelSha, main.modelSha);
  assert.equal(study.through, main.through);
  assert.equal(etf.sampleSha, study.sampleSha);
  assert.equal(study.passed, Object.values(study.gates).every(Boolean));
  assert.equal(main.passed, Object.values(main.gates).every(Boolean));
  assert.equal(study.pool, data.companies.length);
  const mainCiks = new Set(primary.map(c => c.cik));
  const issuers = new Map(data.companies.map(c => [c.symbol, c]));
  assert.equal(data.companies.filter(c => c.n > 0).length, study.ranked.full.issuers);
  assert.equal(data.companies.reduce((sum, c) => sum + c.n, 0), study.windows.eligible);
  assert.ok(data.companies.every(c => !mainCiks.has(c.cik)));
  assert.deepEqual(study.fixed.full.original, study.ranked.full.original);
  const counts = new Map();
  for (const row of data.rows) {
    const [ticker, day, start, end, old, , rank, , move, , net, div, fee, accession, filed] = row;
    assert.ok(filed < day && day < start && start < end);
    assert.ok(Math.abs(move + net + div + fee) < 1e-6);
    assert.ok(filingUrl(issuers.get(ticker).cik, accession));
    counts.set(day, (counts.get(day) || 0) + Number(old === 'bearish') - Number(rank === 'bearish'));
  }
  if (!study.windows.outcomeGap) assert.ok([...counts.values()].every(n => n === 0));
  for (const [key, i] of [['original', 4], ['fixed', 5], ['ranked', 6]]) {
    const stats = key === 'original' ? study.fixed.full.original : study[key].full.candidate;
    const cases = data.rows.filter(r => r[i] === 'bearish');
    assert.equal(cases.length, stats.bear);
    assert.equal(cases.filter(r => r[8] < 0).length, stats.bearHits);
    assert.equal(cases.filter(r => r[10] > 0).length, study.shorts[key].profitable);
  }
});

test('same-direction pairs partition the union of all bearish cases without looking at price movements', async () => {
  const samples = await fromData('bearish');
  for (const r of samples) {
    const choices = ['oldVsBull', 'oldVsNeutral', 'trialVsBull', 'trialVsNeutral', 'kept'];
    assert.equal(choices.filter(k => isBear(r, k)).length, 1);
    assert.equal(isBear(r, 'oldVsBull'), r[4] === 'bearish' && r[5] === 'bullish');
  }
});

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadModule } from './load-module.mjs';

const { comparisonLabel, returnComparisons, signedReturn } = await loadModule('/src/research/agentWindows.ts');
const { agentRecord, citedRetest, retestQuestion, macroComparisonNote } = await loadModule('/src/research/agentRecord.ts');

test('distinguishes the first comparable archived release from adjacent macro observations', () => {
  const sample = task();
  const point = { title: '广义美元指数', kind: 'macro', source: 'fred:DTWEXBGS', unit: '点', instruments: [] };
  sample.evidence.push({ ...point, id: 'start', value: 125.16, eventDate: '2026-12-11' },
    { ...point, id: 'finish', value: 125.88, eventDate: '2026-12-18' },
    { ...point, id: 'other', value: 125.57, eventDate: '2026-12-14', source: 'other' });
  sample.comparison = { condition: { evidenceId: 'start', direction: 'lower' }, observedId: 'finish', result: 'missed' };
  assert.equal(macroComparisonNote(sample), '跨报告核对 2026-12-11 与 2026-12-18 的读数。');
  sample.evidence.at(-1).source = point.source;
  assert.match(agentRecord(sample).join('\n'), /后续报告中首次可比的读数.*\n.*跨越多期/);
  sample.comparison.result = 'pending';
  assert.equal(macroComparisonNote(sample), undefined);
});

test('a linked retest needs the correct task, date, reading, units, reference and citation', () => {
  const sample = task();
  sample.id = 'current';
  const point = { sourceTaskId: 'original', sourceEvidenceId: 'old', eventDate: '2026-12-04',
    value: -1, unit: '个百分点', referenceValue: 0, test: 'change', title: '五期收益差',
    observedDate: '2026-12-05', observedValue: 6.8, observedEvidenceId: 'aligned', status: 'changed' };
  sample.metricChecks = [point];
  const row = sample.reading.summary[0];
  const repeat = { text: '下一次复测', evidenceIds: ['aligned'] };
  sample.reading.nextChecks.push(repeat);
  assert.equal(citedRetest(sample, row), point);
  assert.equal(citedRetest(sample, repeat), undefined);
  assert.equal(citedRetest(sample, { text: '', evidenceIds: ['unrelated'] }), undefined);
  assert.equal(retestQuestion(point), '方向是否改变？是');
  const record = agentRecord(sample).join('\n');
  assert.equal(record.match(/同口径复测/g).length, 1);
  assert.ok(record.includes('任务 original  证据 old'));
  assert.ok(record.includes('本次  2026-12-05  6.8 个百分点  [E23]'));
  for (const bad of [{ status: 'pending' }, { observedDate: '2026-12-06' }, { observedValue: 6.7 },
    { unit: '%' }, { sourceTaskId: 'current' }, { status: 'continued' }, { sourceEvidenceId: '' }]) {
    sample.metricChecks = [{ ...point, ...bad }];
    assert.equal(citedRetest(sample, row), undefined);
  }
  // Equality is distinct from either side of the reference, even at the volume threshold of 1.
  Object.assign(sample.evidence[0], { unit: '倍', value: 1 });
  sample.metricChecks = [{ ...point, unit: '倍', value: 0.9, observedValue: 1, referenceValue: 1 }];
  assert.ok(citedRetest(sample, row));
});

function task() {
  const pairedReturns = [0.1, 0, 0, 0, -0.02].map((leftReturn, i) => ({
    sessionDate: '2026-12-0' + (i + 1), leftReturn, rightReturn: i === 4 ? 0.01 : 0,
  }));
  const row = {
    id: 'aligned', instruments: ['CRYPTO:BTC-USD', 'CRYPTO:ETH-USD'], kind: 'calculation',
    unit: '个百分点', value: 6.8, eventDate: '2026-12-05', title: '近 5 期收益差', source: 'demo',
    calculation: { formula: '标的区间收益率 − 对照区间收益率', inputEvidenceIds: [], window: {
      startDate: '2026-11-30', endDate: '2026-12-05', firstSampleDate: '2026-12-01',
      lastSampleDate: '2026-12-05', sampleCount: 5, pairedReturns, alignment: '已对齐每日收盘价',
    } },
  };
  return {
    status: 'completed', origin: { topic: row.instruments[0], evidenceIds: ['aligned'], newEvidenceIds: [] },
    reading: { headline: '分期对照', summary: [{ text: '同一对照', evidenceIds: ['aligned'] }], risks: [], nextChecks: [] },
    evidence: [row], evidenceNumbers: [23], tracking: { watch: 'price', verdict: 'initial' },
    steps: [], reviews: [{ round: 3, outcome: 'verified', detail: '已核验' }], modelCalls: [], limitations: [],
  };
}

test('checks frozen daily ratios against the compounded spread and keeps the original citation', () => {
  const sample = task();
  const [row] = returnComparisons(sample);
  assert.deepEqual([row.subject, row.benchmark], ['BTC', 'ETH']);
  assert.deepEqual(row.day.map(signedReturn), ['−2.00', '+1.00', '−3.00']);
  assert.deepEqual(row.interval.map(signedReturn), ['+7.80', '+1.00', '+6.80']);
  assert.match(comparisonLabel(row), /涨跌与相对表现/);
  assert.equal(signedReturn(-0.00009), '0.00');
  const record = agentRecord(sample).join('\n');
  assert.match(record, /单日与近5期.*\[E23\]/);
  assert.match(record, /近5期\s+\+7.80%\s+\+1.00%\s+\+6.80/);
  assert.equal(agentRecord({ ...sample, reviews: [] }), undefined);
});

test('never derives a comparison from missing samples, bad chronology, a different topic or an uncited spread', () => {
  for (const change of [
    (t, r, w) => { w.pairedReturns = null; },
    (t, r, w) => { w.pairedReturns.pop(); },
    (t, r, w) => { w.pairedReturns[1].leftReturn = Number.NaN; },
    (t, r, w) => { w.pairedReturns[3].sessionDate = w.pairedReturns[1].sessionDate; },
    (t, r, w) => { w.lastSampleDate = '2026-12-02'; },
    (t, r) => { r.value = 6.7; },
    (t, r) => { r.calculation.formula = '相关系数'; },
    (t, r) => { r.unit = '%'; },
    t => { t.origin.topic = 'CRYPTO:OTHER'; },
    t => { t.reading.summary = []; },
    t => { t.status = 'needs_review'; },
  ]) {
    const sample = task();
    const row = sample.evidence[0];
    change(sample, row, row.calculation.window);
    assert.deepEqual(returnComparisons(sample), []);
  }
});

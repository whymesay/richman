import type { AgentTaskResult } from './contract';

export interface ReturnComparison {
  id: string;
  subject: string;
  benchmark: string;
  start: string;
  end: string;
  sessions: number;
  day: [number, number, number];
  interval: [number, number, number];
  priceReversed: boolean;
  spreadReversed: boolean;
}

function symbol(id: string) {
  return id.slice(id.indexOf(':') + 1).replace(/-USD$/, '');
}

// Values are in percent, spreads in percentage points. Hide reversals
// that would disappear at the displayed precision.
function reversed(a: number, b: number) {
  return Math.abs(a) >= 0.005 && Math.abs(b) >= 0.005 && Math.sign(a) !== Math.sign(b);
}

export function signedReturn(value: number) {
  return Math.abs(value) < 0.005 ? '0.00' : (value > 0 ? '+' : '−') + Math.abs(value).toFixed(2);
}

export function comparisonLabel(row: ReturnComparison) {
  const metric = row.priceReversed && row.spreadReversed ? '涨跌与相对表现' : row.priceReversed ? '涨跌' : '相对表现';
  return `单日与近${row.sessions}期的${metric}方向相反`;
}

export function returnComparisons(task: AgentTaskResult): ReturnComparison[] {
  if (!task.origin || !task.reading || task.status !== 'completed') return [];
  const primary = new Set(task.reading.summary.flatMap(claim => claim.evidenceIds));
  const cited = new Set([...primary, ...task.reading.risks.flatMap(claim => claim.evidenceIds)]);
  const comparisons: ReturnComparison[] = [];
  for (const item of task.evidence) {
    const window = item.calculation?.window;
    const pairs = window?.pairedReturns;
    if (!cited.has(item.id) || !window || !pairs || item.kind !== 'calculation'
      || item.calculation?.formula !== '标的区间收益率 − 对照区间收益率'
      || item.instruments.length !== 2 || item.instruments[0] !== task.origin.topic
      || item.value == null || !Number.isFinite(item.value) || item.unit !== '个百分点'
      || ![5, 20, 60].includes(window.sampleCount) || pairs.length !== window.sampleCount
      || pairs[0].sessionDate !== window.firstSampleDate || pairs.at(-1)?.sessionDate !== window.endDate
      || window.endDate !== window.lastSampleDate || window.endDate !== item.eventDate) continue;
    // The compact preview omits uncited inputs. Recompound the frozen
    // paired daily returns and verify the published spread before use.
    if (pairs.some((pair, i) => !Number.isFinite(pair.leftReturn) || !Number.isFinite(pair.rightReturn)
      || pair.leftReturn <= -1 || pair.rightReturn <= -1
      || pair.sessionDate <= (i ? pairs[i - 1].sessionDate : window.startDate))) continue;
    const own = (pairs.reduce((total, p) => total * (1 + p.leftReturn), 1) - 1) * 100;
    const peer = (pairs.reduce((total, p) => total * (1 + p.rightReturn), 1) - 1) * 100;
    if (!Number.isFinite(own - peer) || Math.abs(own - peer - item.value) > 1e-6) continue;
    const last = pairs[pairs.length - 1];
    const daySpread = (last.leftReturn - last.rightReturn) * 100;
    const priceReversed = reversed(own, last.leftReturn * 100);
    const spreadReversed = reversed(item.value, daySpread);
    if (!priceReversed && !spreadReversed) continue;
    comparisons.push({
      id: item.id, subject: symbol(item.instruments[0]), benchmark: symbol(item.instruments[1]),
      start: window.startDate, end: window.endDate, sessions: window.sampleCount,
      day: [last.leftReturn * 100, last.rightReturn * 100, daySpread], interval: [own, peer, item.value],
      priceReversed, spreadReversed,
    });
  }
  return comparisons.sort((a, b) => Number(primary.has(b.id)) - Number(primary.has(a.id))
    || Number(b.spreadReversed) - Number(a.spreadReversed) || a.sessions - b.sessions);
}

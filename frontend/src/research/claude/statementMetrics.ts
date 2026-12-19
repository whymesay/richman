import type { Packet, PublicFact } from './contract';

export const key = (f: PublicFact) => [f.source, f.start, f.date, f.filed, f.url].join('|');
export const days = (first: string, second: string) => (Date.parse(first) - Date.parse(second)) / 86400000;

export interface Metric { value: number; unit: string; refs: string[] }

export const purchases = '购置固定资产和无形资产支出';
export const principal = '固定资产和无形资产本金偿付';
export const companyFree = '公司披露自由现金流';

export function period(rows: PublicFact[], facts: PublicFact[]) {
  const metrics = new Map<string, Metric>();
  for (const fact of rows) {
    const name = fact.label.startsWith('自由现金流（') ? '自由现金流' : fact.label;
    metrics.set(name, { value: fact.value, unit: fact.unit, refs: ['E' + (facts.indexOf(fact) + 1)] });
  }
  function ratio(name: string, numerator: string, denominator: string) {
    const top = metrics.get(numerator);
    const base = metrics.get(denominator);
    if (top?.unit === 'USD' && base?.unit === 'USD' && base.value > 0) {
      metrics.set(name, { value: top.value / base.value * 100, unit: '%', refs: [...top.refs, ...base.refs] });
    }
  }
  ratio('经营现金流 / 净利润', '经营现金流', '净利润');
  ratio('自由现金流 / 净利润', '自由现金流', '净利润');
  ratio('资本开支 / 营业收入', '购置固定资产支出', '营业收入');
  ratio('资本开支 / 经营现金流', '购置固定资产支出', '经营现金流');
  ratio('自由现金流率', '自由现金流', '营业收入');
  ratio('公司口径自由现金流率', companyFree, '营业收入');
  ratio('公司披露自由现金流 / 净利润', companyFree, '净利润');
  return metrics;
}

// Resolve only operands explicitly cited by this paragraph. The remaining
// packet is used for stable E numbers, never to fill a missing operand.
export function citedRatios(packet: Packet, refs: string[]) {
  if (!['quality', 'cash'].includes(packet.focus) || new Set(refs).size !== refs.length) return [];
  const cited = refs.map(ref => /^E[1-9]\d*$/.test(ref) ? packet.facts[Number(ref.slice(1)) - 1] : null);
  if (cited.some(f => !f || !Number.isFinite(f.value))) return [];
  const rows = cited.filter((f): f is PublicFact =>
    !!f && f.unit === 'USD' && f.basis.includes('单季') && !f.basis.includes('非 GAAP'));
  const dates = [...new Set(rows.map(f => f.date))].sort().reverse();
  const [end, previous] = dates;
  const offset = days(end, previous);
  if (dates.length !== 2 || !(offset >= 350 && offset <= 380)) return [];
  const [current, prior] = dates.map(date => rows.filter(f => f.date === date));
  const [a, b] = [current[0], prior[0]];
  if (a.source !== b.source || a.basis !== b.basis) return [];
  if (a.source.endsWith('_ir') && (a.url !== b.url || a.filed !== b.filed)) return [];
  for (const group of [current, prior]) {
    if (new Set(group.map(f => f.label)).size !== group.length || group.some(f =>
      key(f) !== key(group[0]) || f.basis !== a.basis ||
      (f.start ? !(days(f.date, f.start) >= 76 && days(f.date, f.start) <= 104) : !f.source.endsWith('_ir')))) return [];
  }
  if (!!a.start !== !!b.start || (a.start && b.start &&
    Math.abs(days(a.start, b.start) - offset) > 7)) return [];
  const now = period(current, packet.facts);
  const before = period(prior, packet.facts);
  return [...now].flatMap(([label, latest]) => {
    const older = before.get(label);
    if (!older || latest.refs.length !== 2 || older.refs.length !== 2 ||
      !Number.isFinite(latest.value - older.value)) return [];
    return [{ label, end, previous, latest, older, delta: latest.value - older.value }];
  });
}

import { capitalRows, stressCoverage } from './claude/capitalMath';
import type { BoardTopic, PublicFact, ResearchBoard } from './claude/contract';
import type { RiskGroup } from './contract';

const gap = (a: string, b: string) => (Date.parse(a) - Date.parse(b)) / 86400000;
const measures = ['营业收入', '营业利润', '经营现金流', '净利润'];

function quarter(facts: PublicFact[], date: string) {
  const selected = facts.filter(f => f.date === date && measures.includes(f.label));
  const anchor = selected[0];
  if (!anchor || selected.some(f => f.unit !== 'USD' || !Number.isFinite(f.value) ||
    f.basis !== anchor.basis || f.url !== anchor.url || f.source !== anchor.source ||
    f.start !== anchor.start || f.filed !== anchor.filed)) return null;
  if (new Set(selected.map(f => f.label)).size !== selected.length) return null;
  if (anchor.start) {
    const length = gap(date, anchor.start) + 1;
    if (!(length >= 75 && length <= 105)) return null;
  } else if (!anchor.source.endsWith('_ir')) return null;
  const values = new Map(selected.map(f => [f.label, f.value]));
  const revenue = values.get('营业收入');
  if (revenue == null || revenue <= 0) return null;
  const operating = values.get('营业利润');
  const cash = values.get('经营现金流');
  const profit = values.get('净利润');
  return {
    anchor, revenue, profit, cash,
    margin: operating == null ? null : 100 * operating / revenue,
    conversion: profit != null && profit > 0 && cash != null ? 100 * cash / profit : null,
  };
}

function compare(topic: BoardTopic, today: string, includeDerived: boolean) {
  const { facts } = topic.packet;
  const single = facts.filter(f => f.basis.includes('单季') && !f.basis.includes('非 GAAP'));
  const dates = [...new Set(single.map(f => f.date))].sort().reverse();
  const current = dates[0];
  if (!current || facts.some(f => f.date > current || (f.filed && f.filed > today))) return null;
  const matches = dates.filter(day => gap(current, day) >= 350 && gap(current, day) <= 380);
  if (matches.length !== 1 || !(gap(today, current) >= 0)) return null;
  const now = quarter(single, current);
  const prior = quarter(single, matches[0]);
  if (!now || !prior || now.anchor.source !== prior.anchor.source) return null;
  const a = now.anchor;
  const b = prior.anchor;
  if (a.source.endsWith('_ir') && (a.url !== b.url || a.filed !== b.filed || a.basis !== b.basis)) return null;
  if (Boolean(a.start) !== Boolean(b.start) || (a.start && b.start &&
    Math.abs(gap(a.start, b.start) - gap(current, matches[0])) > 7)) return null;
  const delta = (left: number | null, right: number | null) =>
    left == null || right == null ? null : left - right;
  let conversion = delta(now.conversion, prior.conversion);
  const study = topic.appleCash;
  let derived = false;
  if (includeDerived && topic.packet.subject === 'XNAS:AAPL' && a.source === 'apple_ir' &&
    now.cash == null && prior.cash == null && study?.current.end === current && study.comparator.end === matches[0] &&
    study.url === a.url && study.current.netIncome === now.profit && study.comparator.netIncome === prior.profit &&
    study.current.netIncome > 0 && study.comparator.netIncome > 0 && [study.current, study.comparator].every(
      row => row.operatingCashYtd - row.previousOperatingCashYtd === row.operatingCash)) {
    conversion = (study.current.operatingCash / study.current.netIncome -
      study.comparator.operatingCash / study.comparator.netIncome) * 100;
    derived = true;
  }
  return {
    current, prior: matches[0], old: gap(today, current) > 120,
    growth: (now.revenue / prior.revenue - 1) * 100,
    margin: delta(now.margin, prior.margin),
    conversion, derived, freeMargin: null,
  };
}

export function rollingChange(topic: BoardTopic, today: string, includeDerived: boolean) {
  const period = topic.rolling;
  if (!period || topic.packet.demo || topic.packet.focus !== 'quality') return null;
  const { current, prior, cash, ends, priorEnds } = period;
  const dates = [...ends, ...priorEnds];
  const comparable = compare(topic, today, false);
  if (!comparable || current.end !== comparable.current || prior.end !== comparable.prior ||
    current.end !== ends[0] || prior.end !== priorEnds[0] || ends.length !== 4 || priorEnds.length !== 4 ||
    dates.slice(1).some((d, i) => !(gap(dates[i], d) >= 77 && gap(dates[i], d) <= 105)) ||
    [current, prior].some(q => q.revenue <= 0 || ![q.revenue, q.net, q.operating].every(Number.isSafeInteger))) return null;
  const issuer = topic.packet.subject;
  const expected = issuer === 'XNAS:NVDA' ? 'nvidia' : issuer === 'XNAS:AAPL' ? 'difference' : 'direct';
  const usable = cash && cash.basis === expected && (expected !== 'difference' || includeDerived)
    && [cash.current, cash.prior].every(c => [c.operatingCash, c.freeCash, c.purchases].every(Number.isSafeInteger)
      && c.purchases >= 0 && (expected === 'nvidia' ? c.principal != null && Number.isSafeInteger(c.principal) &&
        c.principal >= 0 : c.principal === null)
      && c.operatingCash - c.purchases - (c.principal ?? 0) === c.freeCash);
  return {
    current: current.end, prior: prior.end, old: comparable.old,
    growth: (current.revenue / prior.revenue - 1) * 100,
    margin: (current.operating / current.revenue - prior.operating / prior.revenue) * 100,
    conversion: usable && current.net > 0 && prior.net > 0
      ? (cash.current.operatingCash / current.net - cash.prior.operatingCash / prior.net) * 100 : null,
    freeMargin: usable ? (cash.current.freeCash / current.revenue - cash.prior.freeCash / prior.revenue) * 100 : null,
    derived: !!usable && expected === 'difference',
  };
}

export function holdingFundamentals(group: RiskGroup, board: ResearchBoard, asOf: string, includeDerived = false,
  rolling = false) {
  if (group.demo || group.assetClass !== 'equity' || board.demo || !board.consistent) return null;
  const today = new Date(asOf).toISOString().slice(0, 10);
  const rows = group.members.map(member => {
    const choices = board.topics.filter(t => t.packet.focus === 'quality' && !t.packet.demo &&
      t.packet.subject === member.instrumentId && t.state !== 'blocked' && t.state !== 'missing');
    const topic = choices.length === 1 ? choices[0] : null;
    const values = topic ? (rolling ? rollingChange : compare)(topic, today, includeDerived) : null;
    const current = !!values && !values.old && topic?.feedState === 'ok';
    return { member, topic, values, current };
  }).sort((a, b) => (b.member.weightPct ?? 0) - (a.member.weightPct ?? 0));
  const weighted = consistentWeights(group, today);
  const fields = rolling ? ['growth', 'margin', 'conversion', 'freeMargin'] as const : ['growth', 'margin', 'conversion'] as const;
  const metrics = fields.map(metric => {
    let coverage = 0;
    let decline = 0;
    for (const { current, values, member } of rows) {
      const value = values?.[metric];
      if (!current || value == null || !Number.isFinite(value)) continue;
      coverage += member.weightPct ?? 0;
      if (value < 0) decline += member.weightPct ?? 0;
    }
    return { metric, coverage: weighted ? coverage : null, decline: weighted && coverage > 0 ? decline : null };
  });
  return { rows, weighted, metrics };
}

function consistentWeights(group: RiskGroup, today: string) {
  const rows = group.members;
  return new Set(rows.map(m => m.priceDate)).size === 1 &&
    new Set(rows.map(m => m.instrumentId)).size === rows.length &&
    rows.every(m => m.weightPct != null && m.weightPct >= 0 && m.weightPct <= 100 && !m.stale && gap(today, m.priceDate) >= 0) &&
    Math.abs(rows.reduce((sum, m) => sum + (m.weightPct ?? 0), 0) - 100) < 1e-6;
}

export function holdingCoverage(group: RiskGroup, board: ResearchBoard, asOf: string, delay: number, inventory: number) {
  if (group.demo || board.demo || !board.consistent || group.assetClass !== 'equity') return null;
  const today = new Date(asOf).toISOString().slice(0, 10);
  if (!consistentWeights(group, today)) return null;
  const matches = board.topics.filter(t => t.packet.focus === 'workingCapital' && !t.packet.demo);
  if (matches.length !== 1) return null;
  const facts = matches[0].packet.facts;
  const issuers = capitalRows(facts).filter(row => row.latest);
  const rows = group.members.flatMap(member => {
    const entry = issuers.find(row => member.instrumentId === 'XNAS:' + row.symbol);
    if (!entry || !(gap(today, entry.date) >= 0 && gap(today, entry.date) <= 120)) return [];
    // Require the actual issuer feed to be fresh even if a multi-issuer
    // comparison has been reconstructed from a mix of fresh and retained rows.
    const reports = board.topics.filter(t => t.packet.focus === 'balance' && !t.packet.demo &&
      t.packet.subject === member.instrumentId);
    const report = reports[0];
    if (reports.length !== 1 || report.feedState !== 'ok' || ['missing', 'blocked'].includes(report.state)) return [];
    const first = facts[entry.offset];
    const sheet = report.packet.facts;
    if (sheet.length !== 24 || ![3, 4, 1, 2].every((at, index) => {
      const item = sheet[at];
      return item.date === entry.date && item.source === first.source && item.unit === 'USD' &&
        item.filed === first.filed && (!item.filed || item.filed <= today) && item.url === entry.url &&
        item.value === facts[entry.offset + index].value && facts[entry.offset + index].label === entry.symbol + ' · ' + item.label;
    })) return [];
    const { buffer, coverage } = stressCoverage(entry, delay, inventory);
    return [{ symbol: entry.symbol, date: entry.date, weight: member.weightPct!, ratio: entry.ratio, coverage,
      state: entry.working < 0 ? '原已低于' : buffer < 0 ? '新增低于' : '仍达一倍' }];
  }).sort((a, b) => b.weight - a.weight);
  const total = (state?: string) => rows.reduce((sum, r) => sum + (!state || r.state === state ? r.weight : 0), 0);
  return { rows, covered: total(), before: total('原已低于'), newBelow: total('新增低于'), unknown: Math.max(0, 100 - total()) };
}

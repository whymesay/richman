import type { RiskGroup } from './contract';

function mean(values: number[]) {
  return values.reduce((sum, n) => sum + n, 0) / values.length;
}

function correlation(x: number[], y: number[]) {
  const left = mean(x);
  const right = mean(y);
  let xy = 0;
  let xx = 0;
  let yy = 0;
  for (let i = 0; i < x.length; i++) {
    const a = x[i] - left;
    const b = y[i] - right;
    xx += a * a;
    yy += b * b;
    xy += a * b;
  }
  if (xx < 1e-20 || yy < 1e-20) return null;
  return Math.min(1, Math.max(-1, xy / Math.sqrt(xx * yy)));
}

export function summarizeReturns(changes: number[], year: number) {
  if (![252, 365].includes(year) || changes.length < 2 || changes.some(n => !Number.isFinite(n) || n <= -100)) return null;
  const average = mean(changes);
  const variance = changes.reduce((total, v) => total + (v - average) ** 2, 0) / (changes.length - 1);
  let value = 0;
  let peak = 0;
  let worst = 0;
  const drawdowns = [0];
  for (const move of changes) {
    value += Math.log1p(move / 100);
    peak = Math.max(peak, value);
    if (value - peak < worst) worst = value - peak;
    drawdowns.push(Math.expm1(value - peak) * 100);
  }
  const ranked = [...changes].sort((a, b) => a - b);
  const cumulative = Math.expm1(value) * 100;
  if (!Number.isFinite(cumulative) || !Number.isFinite(variance)) return null;
  return {
    volatility: Math.sqrt(year * variance), cumulative,
    drawdown: Math.expm1(worst) * 100, drawdowns,
    worst: ranked[0], worstIndex: changes.indexOf(ranked[0]) + 1,
    tail: mean(ranked.slice(0, Math.ceil(changes.length / 20))),
  };
}

function verifiedHistory(group: RiskGroup) {
  const { path } = group;
  if (!path || group.issue || path.length < 3 || path[0].changePct !== null) return null;
  if (path.some((p, i) => i > 0 && path[i - 1].sessionDate >= p.sessionDate)) return null;
  if (new Set(group.members.map(m => m.instrumentId)).size !== group.members.length) return null;
  const original = new Array<number>(path.length - 1).fill(0);
  const members = [];
  let sum = 0;
  let squares = 0;
  for (const { instrumentId, weightPct, dailyReturnsPct } of group.members) {
    if (weightPct == null || weightPct <= 0 || dailyReturnsPct?.length !== original.length) return null;
    if (dailyReturnsPct.some(n => !Number.isFinite(n) || n <= -100)) return null;
    const weight = weightPct / 100;
    squares += weight * weight;
    sum += weight;
    members.push({ instrumentId, weight, returns: dailyReturnsPct });
    dailyReturnsPct.forEach((r, i) => { original[i] += weight * r; });
  }
  if (!Number.isFinite(sum) || Math.abs(sum - 1) > 1e-8) return null;
  if (original.some((n, i) => {
    const reference = path[i + 1].changePct;
    return reference === null || !Number.isFinite(reference) || !Number.isFinite(n) || n <= -100 ||
      Math.abs(n - reference) > 1e-8 * Math.max(1, Math.abs(n));
  })) return null;
  return { members, squares, original };
}

export function cashReplay(group: RiskGroup, selected: string, shift: number) {
  if (!Number.isFinite(shift) || shift < 0 || shift > 100) return null;
  const data = verifiedHistory(group);
  if (!data) return null;
  const { members, original, squares } = data;
  const target = members.find(m => m.instrumentId === selected);
  if (!target) return null;
  const other = new Array<number>(original.length).fill(0);
  for (const member of members) {
    if (member !== target) member.returns.forEach((r, i) => { other[i] += member.weight * r; });
  }
  const weight = target.weight;
  const changes = shift === 0 ? original : target.returns.map((n, i) => other[i] + weight * (1 - shift / 100) * n);
  const year = group.assetClass === 'equity' ? 252 : 365;
  const before = summarizeReturns(original, year);
  const after = summarizeReturns(changes, year);
  if (!before || !after) return null;
  return {
    before, after,
    effectiveCount: 1 / squares,
    correlation: correlation(target.returns, other),
    cashPct: weight * shift,
    retainedPct: weight * (100 - shift),
    beforeWorstReplayed: changes[before.worstIndex - 1],
  };
}

// Index 0 is the base close. Return i spans closes i → i+1. Credit each
// day's P&L against the window's starting capital, including reinvestment.
export function attributeWindow(group: RiskGroup, start: number, end: number) {
  const data = verifiedHistory(group);
  if (!data || !Number.isInteger(start) || !Number.isInteger(end) ||
      start < 0 || end <= start || end > data.original.length) return null;
  const rows = data.members.map(({ instrumentId, weight }) =>
    ({ instrumentId, weightPct: weight * 100, changePct: 0, contributionPp: 0 }));
  let wealth = 1;
  for (let day = start; day < end; day++) {
    for (const [i, member] of data.members.entries()) {
      const r = member.returns[day];
      rows[i].contributionPp += wealth * member.weight * r;
      rows[i].changePct += (1 + rows[i].changePct / 100) * r;
    }
    wealth *= 1 + data.original[day] / 100;
  }
  const changePct = (wealth - 1) * 100;
  const sum = rows.reduce((total, row) => total + row.contributionPp, 0);
  if (!Number.isFinite(sum) || !Number.isFinite(changePct) || rows.some(r => !Number.isFinite(r.changePct)) ||
      Math.abs(sum - changePct) > 1e-8 * Math.max(1, Math.abs(changePct))) return null;
  return { changePct, rows: rows.sort((a, b) => a.contributionPp - b.contributionPp) };
}

export function attributionWindows(group: RiskGroup) {
  const path = group.path ?? [];
  const index = (date: string | null) => path.findIndex(p => p.sessionDate === date);
  const windows: { label: string; start: number; end: number }[] = [];
  function add(label: string, start: number, end: number, expected?: number | null) {
    if (start < 0 || end <= start || end >= path.length) return;
    if (expected !== undefined) {
      if (expected == null || !Number.isFinite(expected)) return;
      let result = 0;
      for (let day = start + 1; day <= end; day++) {
        const r = path[day].changePct;
        if (r == null || !Number.isFinite(r)) return;
        result += (1 + result / 100) * r;
      }
      if (Math.abs(result - expected) > 1e-8 * Math.max(1, Math.abs(expected))) return;
    }
    windows.push({ label, start, end });
  }
  const low = index(group.troughDate);
  add('最大回撤', index(group.peakDate), low, group.maxDrawdownPct);
  if (group.recoveryDate) add('低点至收复', low, index(group.recoveryDate));
  else add('低点至期末', low, path.length - 1);
  const worst = index(group.worstDay);
  add('最弱单日', worst - 1, worst, group.worstReturnPct);
  add('整个窗口', 0, path.length - 1);
  for (const event of [...(group.fomcReactions ?? []), ...(group.cpiReactions ?? [])]) {
    const day = index(event.dayZero);
    if (day < 1 || index(event.baseDate) !== day - 1) continue;
    const label = ('referenceMonth' in event ? 'CPI ' : 'FOMC ') + event.dayZero;
    add(label + ' 当日', day - 1, day, event.returnD0Pct);
    if (event.returnD5Pct == null || ('dayFive' in event && index(event.dayFive) !== day + 5)) continue;
    add(label + ' 至 D5', day - 1, day + 5, event.returnD5Pct);
    add(label + ' 随后五日', day, day + 5, 'afterD0Pct' in event ? event.afterD0Pct : undefined);
  }
  return windows;
}

// Freeze the fit at the selected base close. The two market factors, intercept
// and remainder share the same observed previous NAV as the member attribution.
export function rateWindow(group: RiskGroup, start: number, end: number) {
  const { rateCheckpoints: points, path } = group;
  if (!path || !points?.length || group.demo || group.assetClass !== 'equity' || group.currency !== 'USD' ||
      !Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end || end >= path.length) return null;
  const data = verifiedHistory(group);
  if (!data || points.some((p, i) => !Number.isFinite(p.realPct) || !Number.isFinite(p.nominalPct) ||
      (i > 0 && p.sessionDate <= points[i - 1].sessionDate))) return null;
  const quotes = new Map(points.map(p => [p.sessionDate, p]));
  const before = quotes.get(path[start].sessionDate);
  const after = quotes.get(path[end].sessionDate);
  if (!before || !after) return null;
  const bp = (difference: number) => Math.round(difference * 1e10) / 1e8;
  const nominal = bp(after.nominalPct - before.nominalPct);
  const real = bp(after.realPct - before.realPct);
  const compensation = bp(after.nominalPct - after.realPct - before.nominalPct + before.realPct);
  const base = { nominal, real, compensation, before, after };
  const fit = before.fit;
  if (!fit || before.issue || before.paired < 20 || before.paired > start ||
      fit.start < path[0].sessionDate || fit.start >= fit.through || fit.through > before.sessionDate ||
      !(fit.rSquared >= 0 && fit.rSquared <= 1) ||
      ![fit.realPer10Bp, fit.compensationPer10Bp, fit.interceptPp, ...fit.realRangeBp, ...fit.compensationRangeBp]
        .every(Number.isFinite)) return { ...base, issue: before.issue ?? 'invalid', parts: null } as const;
  let wealth = 1;
  let trend = 0;
  let actualRate = 0;
  let spread = 0;
  let remainder = 0;
  let outside = 0;
  for (let i = start; i < end; i++) {
    const a = quotes.get(path[i].sessionDate);
    const b = quotes.get(path[i + 1].sessionDate);
    if (!a || !b || !(Date.parse(b.sessionDate) - Date.parse(a.sessionDate) <= 5 * 86400000)) {
      return { ...base, issue: 'gap', parts: null } as const;
    }
    const x = bp(b.realPct - a.realPct);
    const z = bp(b.nominalPct - b.realPct - a.nominalPct + a.realPct);
    if (x < fit.realRangeBp[0] || x > fit.realRangeBp[1] ||
        z < fit.compensationRangeBp[0] || z > fit.compensationRangeBp[1]) outside++;
    const one = fit.realPer10Bp * x / 10;
    const two = fit.compensationPer10Bp * z / 10;
    trend += wealth * fit.interceptPp;
    actualRate += wealth * one;
    spread += wealth * two;
    remainder += wealth * (data.original[i] - fit.interceptPp - one - two);
    wealth *= 1 + data.original[i] / 100;
  }
  const changePct = (wealth - 1) * 100;
  const sum = trend + actualRate + spread + remainder;
  if (!Number.isFinite(sum) || !Number.isFinite(changePct) ||
      Math.abs(sum - changePct) > 1e-8 * Math.max(1, Math.abs(changePct))) return null;
  return { ...base, issue: null, parts: { fit, trend, actualRate, spread, remainder, outside, changePct } } as const;
}

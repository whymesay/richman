import type { EquityDirection as Side } from '../contract';

export type TrialMetrics = {
  calls: number; hits: number; rises: number; bull: number; bullHits: number; bear: number; bearHits: number;
  bearDays: number; bearIssuers: number; bearRelativeHits: number; bearRise: number; bearMeanPct: number | null;
  bearMarketDownPct: number | null; bearMedianPct: number | null; worstBearRisePct: number | null;
  accuracyPct: number | null; matchedLongPct: number | null; leadPp: number | null; coveragePct: number | null;
  bearPrecisionPct: number | null; bearRecallPct: number | null; filledHits: number; filledPct: number;
};
export type StudyGroup = {
  eligible: number; days: number; issuers: number; up: number; down: number; flat: number; baseDownPct: number;
  original: TrialMetrics; candidate: TrialMetrics;
  switches: Record<'kept' | 'removed' | 'added', { calls: number; hits: number }>;
};
type Period = StudyGroup & { year: number };
type Portfolio = { netPct: number; drawdownPct: number; meanPct: number };
export type Study = {
  rule: string; through: string; trainedThrough: string; modelSha: string; testSha: string;
  training: { windows: number; days: number; issuers: number };
  thresholds: { bull: number; bear: number };
  coverage: { roster: number; held: number; tapes: number; reports: number; former: number; invalidBars: number;
    scheduled: Record<string, number>; membershipWindows: Record<string, number>; current: Record<string, number> };
  development: Period[]; full: StudyGroup; years: Period[]; unseen: StudyGroup | null; former: StudyGroup | null;
  otherHorizons: Record<'5' | '60', StudyGroup>;
  phases: { phase: number; bear: number; bearHits: number; leadPp: number | null }[];
  portfolio: Record<'candidate' | 'original' | 'candidateLong' | 'universe' | 'spy', Portfolio> &
    { buyHoldPct: number; first: string; last: string };
  curve: { dates: string[]; values: number[][] };
  intervals: Record<string, { point: number | null; low: number | null; high: number | null }>;
  costs: { roundTripPct: number; borrowYearPct: number };
  resampling: { block: number; draws: number; seed: number };
  current: Record<string, number>; gates: Record<string, boolean>; passed: boolean;
};
export type Company = {
  symbol: string; name: string; cik: string; sector: string; held: boolean; status: string;
  n: number; shorts: number; hits: number;
  now: null | { score: number; candidate: Side; original: Side; votes: Side[]; growth: number;
    margin: number; pe: number; rank: number; filed: string; accession: string; drivers: [string, number][] };
};
export type Case = [symbol: string, signal: string, entry: string, exit: string, original: Side, candidate: Side,
  score: number, move: number, spy: number, filed: string, accession: string];

export function rate(hits: number, count: number) {
  return count ? pct(100 * hits / count) : '—';
}

export function pct(n: number | null, digits = 1) {
  return n == null ? '—' : n.toFixed(digits) + '%';
}

export function delta(n: number | null, unit = ' pp', digits = 2) {
  if (n == null) return '—';
  const value = Number(n.toFixed(digits));
  return (value > 0 ? '+' : '') + value.toFixed(digits) + unit;
}

export function number(n: number) {
  return n.toLocaleString('zh-CN');
}

export const groupOptions = {
  full: '全部样本外', unseen: '预留公司', former: '已移出指数的公司',
};
export type Group = keyof typeof groupOptions;

export function groupFor(company: Company, group: Group) {
  return group === 'full' || (group === 'unseen' ? company.held : company.status === 'outside');
}

export const bearOptions = {
  candidate: '实验模型看空', original: '原规则看空', kept: '两者都看空', added: '新增看空', removed: '取消看空',
  oldVsBull: '原规则看空 · 实验看多', oldVsNeutral: '原规则看空 · 实验中性',
  trialVsBull: '原规则看多 · 实验看空', trialVsNeutral: '原规则中性 · 实验看空',
};
export type BearChoice = keyof typeof bearOptions;

export function bearPair(original: Side, candidate: Side) {
  if (original === 'bearish') {
    if (candidate === 'bearish') return 'kept';
    return candidate === 'bullish' ? 'oldVsBull' : 'oldVsNeutral';
  }
  if (candidate !== 'bearish') return null;
  return original === 'bullish' ? 'trialVsBull' : 'trialVsNeutral';
}

export function isBear(row: Pick<Case, 4 | 5>, choice: BearChoice) {
  const old = row[4] === 'bearish';
  const current = row[5] === 'bearish';
  switch (choice) {
    case 'original': return old;
    case 'candidate': return current;
    case 'added': return !old && current;
    case 'removed': return old && !current;
    default: return bearPair(row[4], row[5]) === choice;
  }
}

export function validatedChoice<T extends string>(query: string | null, choices: Record<T, string>, fallback: NoInfer<T>): T {
  return query && Object.hasOwn(choices, query) ? query as T : fallback;
}

export function filingUrl(cik: string, accession: string) {
  if (!/^\d{10}$/.test(cik) || !/^\d{10}-\d{2}-\d{6}$/.test(accession)) return null;
  return 'https://www.sec.gov/Archives/edgar/data/' + Number(cik) + '/' + accession.replaceAll('-', '') + '/' + accession + '-index.htm';
}

export const coverageLabels: Record<string, string> = {
  missingPrice: '无法取得日线', shortTape: '日线过短', missingFacts: '缺申报', noFilings: '无合格申报',
  oldFiling: '报告过旧', filing: '缺报告', shortLookback: '回看数据不全', shortHistory: '上市或连续交易不足',
  prices: '缺少当日价格', outcomeGap: '未来行情缺口', incomparable: '缺少可比字段', split: '拆股口径有疑问',
  earnings: '缺少可比盈利', nonPositive: '滚动盈利非正', peHistory: '市盈率历史不足', reusedTicker: '代码被复用',
  benchmark: '基准缺失', eligible: '合格窗口',
};

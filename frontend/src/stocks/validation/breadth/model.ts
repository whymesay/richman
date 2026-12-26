import type { EquityDirection as Side } from '../../contract';
import type { StudyGroup } from '../model';
import { delta, pct } from '../model';

export const blocks = { position: '空头持仓', quality: '财务质量', business: '盈利与估值', path: '价格路径' };
export const factors = {
  cover: '回补天数', accrual: '应计比率', investment: '资产增速', profit: '营业利润 / 资产',
  margin: '利润率同比变化', yield: '盈利收益率', drift: '残差动量', reversal: '5 日相对涨幅',
};
export const directions = { original: '原规则', candidate: '等覆盖候选' };
export const costs = { base: '标准成本', zero: '零成本', stress: '双倍成本' };
export const portfolios = {
  candidate: '等覆盖候选', original: '原规则', candidateLong: '同股全多', universe: '股票池等权',
  spy: 'SPY 同窗', ijr: 'IJR 同窗', spyHold: 'SPY 持有', ijrHold: 'IJR 持有',
};
export const references = {
  bearVsOld: '看空命中 − 原规则', bearVsHalf: '看空命中 − 50%',
  accuracyVsOld: '多空命中 − 原规则', accuracyVsLong: '多空命中 − 同股全多',
};
export const sections = {
  results: '检验结果', watch: '328 家清单', failures: '看空错因', factors: '因子检验', cases: '逐笔复盘', forward: '待验证判断',
  replication: 'IWM 补充复核', risk: '波动风险',
};
export const route = '?tab=breadth';
export type Block = keyof typeof blocks;
export type Factor = keyof typeof factors;
export type SideKey = keyof typeof directions;
export type Book = keyof typeof portfolios;
export type Capital = Record<Book, number>;
export type Interval = { point: number | null; low: number | null; high: number | null; valid: number };
type Pair = keyof typeof references | Exclude<Book, 'candidate' | 'spyHold' | 'ijrHold'>;
export type Bounds = { hits: number; n: number; unknown: number; low: number | null; high: number | null };
type Limits = Record<SideKey, Record<'bear' | 'bull' | 'all', Bounds>>;
type Group = { n: number; meanPct: number | null; down: number; dates: number };
export type Short = {
  n: number; days: number; hits: number; miss: number; missInRally: number; missButLag: number; lag: number;
  profit: number; hitButLoss: number; meanPct: number; medianPct: number; whenRightPct: number | null;
  whenWrongPct: number | null; breakevenPct: number | null; shareOver10: number; averageWeight: number;
  bridge: Record<'relative' | 'market' | 'distributions' | 'fees' | 'borrow', number>;
  context: { basePct: number; matchedPct: number; mixPp: number; selectionPp: number; worstDecile: number; lossSharePct: number };
  groups: Record<string, Group>;
  worst: { symbol: string; signal: string; move: number; spyMove: number; net: number }[];
};
type Year = { year: number; days: number; n: number; netPct: Capital } &
  Record<SideKey, { bear: number; bearHits: number; calls: number; hits: number; rises: number }>;
export type Series = {
  summary: StudyGroup; netPct: Capital; drawdownPct: Partial<Capital>; costs: Record<keyof typeof costs, Capital>;
  intervals: Record<Pair, Interval>; years: Year[]; start: string; end: string; shorts: Record<SideKey, Short>;
};
export type Quota = { day: string; group: string; n: number; original: number[]; candidate: number[] };
export type PathRisk = [peak: number, jump: number, day: string, filed: string | null, reference: string | null];
export type PathKey = 'jump' | 'noJump' | 'spike' | 'noSpike' | 'filing' | 'noFiling';
type RiskSlice = { n: number; hits: number; meanPct: number | null; lossSharePct: number | null };
export type Report = {
  rule: string; through: string; allDays: number; gapDates: string[]; diagnosticOnly: boolean; passed: boolean;
  ledgerSha: string; protocolSha: string; outcomeSha: string; snapshotSha: string; snapshotCount: number;
  audit: { completeDates: number; cohortDates: number; gaps: { signal: string; symbol: string; dates: string[] }[] };
  cover: {
    candidates: number; eligible: number; issuers: number; former: number; matched: boolean; missing: number;
    planned: number; reasons: Record<string, number>; quotas: Quota[]; interest: Record<string, number>;
  };
  bounds: Limits; pilot: { allDays: number; gapDates: string[]; bounds: Limits };
  pathRisk: Record<SideKey, Record<PathKey, RiskSlice>>;
  forward: { entry: string; exit: string } & Record<SideKey, Partial<Record<Side, number>>>;
  overall?: Series; groups?: Record<'A' | 'B', Series>;
  contributions?: Record<SideKey, Record<'bullish' | 'bearish' | 'mean', number>>;
  timing: Record<SideKey, { n: number; fromClose: number; hits: number; lost: number; gained: number }>;
  events: Record<string, {
    symbol: string; signal: string; released: string; session: string; stockPct: number; entryPct: number;
    open: number; close: number; signalClose: number; dayOpen: number; dayClose: number; move: number;
    original: Side; candidate: Side; note: string; source: string;
  }>;
  drawdowns: Record<keyof typeof costs, Partial<Capital>>;
  curves: Record<keyof typeof costs, [date: string, candidate: number, original: number, candidateLong: number, spy: number, ijr: number][]>;
  legacy: Record<'large' | 'mid', Record<'original' | 'v2', Short>>;
  sensitivity?: Record<'1' | '6', Record<Pair, Interval>>;
  factors: Factor[]; blocks: Block[];
  evidence?: {
    factors: Record<Factor, Interval & { n: number; dates: number }>;
    leaveOut: Record<Block, Interval & { changedHits: number }>; confidencePct: number; family: number;
  };
  gates?: {
    direction: Record<string, boolean>; returns: Record<string, boolean>;
    improved: boolean; outperformed: boolean; passed: boolean;
  };
};
export type Issuer = {
  symbol: string; name: string; cik: string; group: string; status: string; snapshot: string; count: number; former: boolean;
};
export type Row = [
  symbol: string, day: string, original: Side, candidate: Side, score: number, rank: number, n: number,
  filed: string, filing: string, annual: string | null, annualRef: string | null, votes: Side[],
  price: number, growth: number, multiple: number, percentile: number, settlement: string, shortStatus: string,
  borrowSymbol: string | null, shorts: number | null, volume: number | null,
  values: (number | null)[], effects: number[], entry: string | null, exit: string | null,
  move: number | null, spy: number | null, ijr: number | null, dividend: number | null, open: number | null,
  close: number | null, net: number | null, borrow: number | null,
  gap: number | null, fromClose: number | null,
];

export function boundText(b: Bounds) {
  if (b.low == null || b.high == null) return '—';
  return b.unknown ? pct(b.low, 2) + ' 至 ' + pct(b.high, 2) : pct(b.low, 2);
}

export function range(ci: Interval, unit = ' pp') {
  return ci.low == null || ci.high == null ? '区间不可估' : delta(ci.low, '') + ' 至 ' + delta(ci.high, unit);
}

export function resultCount(report: Report) {
  const series = report.overall;
  if (!series) return null;
  const years = series.years;
  return {
    accuracy: years.filter(y => y.candidate.bearHits > y.original.bearHits && y.candidate.hits > y.original.hits).length,
    returns: years.filter(y => y.netPct.candidate > Math.max(y.netPct.spy, y.netPct.ijr)).length,
    years: years.length,
  };
}

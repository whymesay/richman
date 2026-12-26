import type { EquityDirection } from '../../contract';
import type { StudyGroup, TrialMetrics } from '../model';
import type { Bounds, Interval, Report, Short, costs } from './model';

export const replicationMethods = { original: '原规则', fixed: '固定候选', yearly: '年度模型' };
export const methodKeys = ['original', 'fixed', 'yearly'] as const;
export const trialKeys = ['fixed', 'yearly'] as const;
export const additional = {
  idio63: '63 日残差波动', max21: '21 日内最大单日涨幅',
  reaction: '财报披露后相对弱势', positionChange: '回补天数变化',
};
export const terms = {
  cover: '回补天数', accrual: '应计比率', investment: '资产增速', profit: '营业利润 / 资产',
  margin: '利润率变化', yield: '盈利收益率', drift: '残差动量', reversal: '5 日相对涨幅',
  vote: '原方向票', ...additional,
};
export const replicationBooks = {
  ...replicationMethods, fixedLong: '固定同股全多', yearlyLong: '年度同股全多', universe: '股票池等权',
  spy: 'SPY 同窗', ijr: 'IJR 同窗', iwm: 'IWM 同窗', spyHold: 'SPY 连续持有', ijrHold: 'IJR 连续持有', iwmHold: 'IWM 连续持有',
};
export const directionPairs = {
  bearVsOriginal: '看空 − 原规则', accuracyVsOriginal: '多空 − 原规则',
  bearVsHalf: '看空 − 50%', accuracyVsLong: '多空 − 同股全多',
  bearVsFixed: '看空 − 固定候选', accuracyVsFixed: '多空 − 固定候选',
};
export type Strategy = typeof methodKeys[number];
export type Trial = typeof trialKeys[number];
export type Fund = keyof typeof replicationBooks;
type Cost = keyof typeof costs;
type Position = Record<Strategy, TrialMetrics> & {
  dates: number; down: number; eligible: number; issuers: number; capital: Record<Fund, number>;
  replaced: Record<Trial, StudyGroup['switches']>;
};
type Gate = { improved: boolean; ahead: boolean; passed: boolean; direction: Record<string, boolean>; profits: Record<string, boolean> };
type YearlyFit = {
  year: number; start: string; end: string; n: number; unknown: number; issuers: number; dates: number;
  weights: Record<keyof typeof terms, number>;
};
type FactorDiagnostic = { n: number; auc: Interval; effect: Interval; changedHits: number; supported: boolean };
type Quota = { day: string; group: string; n: number } & Record<Strategy, number[]>;
type Portfolio = Record<Fund, number>;
export type ReplicationReport = {
  start: string; end: string; allDays: number; periods: string[]; gapDates: string[]; diagnosticOnly: boolean;
  audit: { releases: number; holdings: number; training: { rows: number; companies: number; unknown: number } };
  cover: { candidates: number; planned: number; eligible: number; issuers: number; completeDates: number; missing: number;
    matched: boolean; reasons: Record<string, number>; quotas: Quota[] };
  ledgerSha: string; protocolSha: string; outcomeSha: string; modelSha: string;
  forward: { n: number; candidates: number; signal: string; entry: string; exit: string; snapshotSha: string;
    counts: Record<Strategy, Record<EquityDirection, number>> };
  bounds: Record<Strategy, Record<'bear' | 'bull' | 'all', Bounds>>; breadth: Record<Strategy, number>;
  models: Record<string, YearlyFit>; evidence: Record<keyof typeof additional, FactorDiagnostic>;
  all: Position; years: (Position & { year: number })[]; groups: Record<'A' | 'B', Position>;
  gates: Record<Trial, Gate>; intervals: Record<Trial, {
    direction: Partial<Record<keyof typeof directionPairs, Interval>>;
    returns: Partial<Record<Fund, Interval>>;
  }>;
  shorts: Record<Strategy, Short>;
  pathRisk: Record<Strategy, Report['pathRisk']['original']>;
  costs: Record<Cost, Portfolio>; risk: Record<Cost, Partial<Portfolio>>;
  curvesOrder: Fund[]; curves: Record<Cost, [string, ...number[]][]>;
  contributions: Record<Strategy, Record<'bullish' | 'bearish' | 'mean', number>>;
  missing: { signal: string; symbol: string; group: string; missingDays: string }[];
};

export function stableYears(r: ReplicationReport, method: Trial) {
  return {
    direction: r.years.filter(y => y[method].bearHits > y.original.bearHits && y[method].hits > y.original.hits).length,
    ahead: r.years.filter(y => y.capital[method] > Math.max(y.capital.spy, y.capital.ijr, y.capital.iwm)).length,
  };
}

export type ReplicationRow = [
  symbol: string, day: string, original: EquityDirection, fixed: EquityDirection, yearly: EquityDirection,
  move: number | null, spy: number, iwm: number, net: number | null, entry: string, exit: string,
  filed: string, ref: string, nportDate: string, nport: string, priceGap: number, batch: string, priorBatch: string,
  idio: number | null, maximum: number | null, reaction: number | null, change: number | null,
  volEffect: number, extremeEffect: number, reactionEffect: number, changeEffect: number,
  score: number, beforeReport: string, afterReport: string, quarterEnd: string, missingDays: string,
];
export type ReplicationFirm = [cik: string, name: string, group: string, status: string, coverage: Record<string, number>];
export const shortTypes = {
  yearly: '年度模型看空', fixed: '固定候选看空', original: '原规则看空', kept: '三者均看空',
  both: '原规则和固定候选均看空', opposite: '原规则看空、固定看多', unconfirmed: '原规则看空、固定中性',
  added: '年度模型新增看空', removed: '年度模型撤下看空', any: '任一看空或缺价',
};
export const shortResults = {
  all: '全部结果', missed: '未下跌', rally: '未跌且 SPY 涨', lag: '未跌却跑输 IWM', costly: '跌了仍未盈利',
  tail: '做空净亏至少 10%', largeGain: '做空净赚至少 10%', hit: '后续下跌', profit: '做空盈利', missing: '到期缺价',
};

export function includesShort(row: ReplicationRow, key: keyof typeof shortTypes) {
  const a = row[2] === 'bearish', b = row[3] === 'bearish', c = row[4] === 'bearish';
  switch (key) {
    case 'original': return a;
    case 'fixed': return b;
    case 'yearly': return c;
    case 'kept': return a && b && c;
    case 'both': return a && b;
    case 'opposite': return a && row[3] === 'bullish';
    case 'unconfirmed': return a && row[3] === 'neutral';
    case 'added': return c && !a;
    case 'removed': return !c && a;
    case 'any': return true;
  }
}

export function matchesResult(row: ReplicationRow, key: keyof typeof shortResults) {
  const move = row[5], net = row[8];
  if (key === 'all') return true;
  if (key === 'missing') return move == null;
  if (move == null || net == null) return false;
  switch (key) {
    case 'missed': return move >= 0;
    case 'rally': return move >= 0 && row[6] > 0;
    case 'lag': return move >= 0 && move < row[7];
    case 'costly': return move < 0 && net <= 0;
    case 'tail': return net <= -10;
    case 'largeGain': return net >= 10;
    case 'hit': return move < 0;
    case 'profit': return net > 0;
  }
}

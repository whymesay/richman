import type {
  CompositeCall, EquityDirection, Fundamentals, HitRate, JudgmentHeadline, JudgmentHorizon,
  JudgmentIssue, JudgmentOutcome, JudgmentRow, JudgmentValidation,
} from './contract';

export const issues: Record<JudgmentIssue | 'window', string> = {
  prices: '缺少多年度日线', stale: '长历史尚未更新到最近收盘', shortHistory: '连续日线不足 50 日',
  benchmark: '缺少同期 SPY 日线', filing: '缺少可定位披露日的 SEC 财报', oldFiling: '财报期末距今超过 150 天',
  incomparable: '近两年缺可比报表', split: '拆股与每股收益口径待核实', earnings: '缺少同口径稀释 EPS',
  nonPositive: '滚动盈利非正，市盈率不适用', peHistory: '此前有效市盈率不足 252 日', window: '持有期间日线不全',
};
export const regimes = { full: '全期', early: '2022 年前', recent: '2022 年起' };
export const bearOutcomes = {
  bearMiss: '看空后未跌', bearRally: '未跌且 SPY 上涨', bearLag: '跑输 SPY 但未跌',
  bearGap: '较判断收盘跌，入场后未跌', bearFees: '下跌未抵标准费用', bearJump: '期间逆向上涨至少 10%',
};
export type BearFilter = keyof typeof bearOutcomes;
export const outcomes = {
  decisions: '全部判断', matched: '四项与本次相同', bullish: '看多', bearish: '看空', wrong: '未命中', right: '命中', neutral: '中性',
  ...bearOutcomes,
};
export type Regime = keyof typeof regimes;
export type OutcomeFilter = keyof typeof outcomes;
export const sides = { bullish: '偏多', bearish: '偏空', neutral: '中性' };
export const checks = {
  '': '全部研究条件', unanimous: '四项同向', supported: '历史同向 ≥20 段',
  challenge: '两套判断不一致', risk: '实验模型看空',
  scarce: '历史同向不足 20 段', divergence: '营业利润与现金流背离', opposed: '经营与估值相反',
};
export type EvidenceFilter = keyof typeof checks;

export function judgmentHorizon(value: string | null): JudgmentHorizon {
  return value === '5' ? 5 : value === '60' ? 60 : 20;
}

export function pct(n: number | null | undefined) {
  return n == null ? '—' : n.toFixed(1) + '%';
}

export function fraction(rate: HitRate | null | undefined) {
  return rate?.count ? rate.hits + ' / ' + rate.count : '无样本';
}

export function lead(data: JudgmentHeadline | null) {
  return data && data.accuracy.ratePct != null && data.alwaysUp.ratePct != null
    ? data.accuracy.ratePct - data.alwaysUp.ratePct : null;
}

export function judgmentStatus(row: JudgmentRow) {
  const call = row.current;
  if (!call || call.issue) return issues[call?.issue ?? 'prices'];
  if (call.direction === 'bullish') return '价格与经营估值共同偏多';
  if (call.direction === 'bearish') return '价格与经营估值共同偏空';
  if (opposed(call.operations, call.valuation)) return '经营与估值方向相反';
  if (opposed(call.trend, call.strength)) return '技术趋势与相对强弱相反';
  if (call.trend === 'neutral' && call.strength === 'neutral') return '价格方向不明确';
  if (call.operations === 'neutral' && call.valuation === 'neutral') return '经营和估值均中性';
  return '价格与经营估值方向相反';
}

function opposed(a: EquityDirection | null, b: EquityDirection | null) {
  return a && b && a !== 'neutral' && b !== 'neutral' && a !== b;
}

export function relativeMove(call: CompositeCall) {
  return call.return20Pct != null && call.spy20Pct != null ? call.return20Pct - call.spy20Pct : null;
}

export function divergence(f: Fundamentals | null) {
  if (!f?.cashChange || !f.operatingChange) return '';
  if (f.operatingChange > 0 && f.cashChange < 0) return '营业利润增长，自由现金流下降。请核对收现与资本支出。';
  if (f.operatingChange < 0 && f.cashChange > 0) return '营业利润下降，自由现金流增长。请核对资本支出是否推迟。';
  return '';
}

export function sameDirection(row: JudgmentRow, recent: boolean) {
  const direction = row.current?.direction;
  return direction && direction !== 'neutral' ? (recent ? row.recent : row.accuracy)?.[direction] : null;
}

export function matchesCheck(row: JudgmentRow, recent: boolean, check: EvidenceFilter) {
  if (!check) return true;
  const c = row.current;
  if (!c?.direction || c.issue) return false;
  if (check === 'divergence') return !!divergence(row.financials);
  if (check === 'risk') return row.experiment?.direction === 'bearish';
  if (check === 'challenge') return !!row.experiment && row.experiment.direction !== c.direction;
  if (check === 'opposed') return !!opposed(c.operations, c.valuation);
  if (c.direction === 'neutral') return false;
  if (check === 'unanimous') return [c.trend, c.strength, c.operations, c.valuation].every(v => v === c.direction);
  const count = sameDirection(row, recent)?.count ?? 0;
  return check === 'supported' ? count >= 20 : count < 20;
}

// Per-stock response has split-adjusted prices, but no dividend ledger. Only a lower bound on
// costs is available. Keep these retrospective flags out of all signals and headline accuracy.
export function shortReview(s: JudgmentOutcome) {
  if (s.call.direction !== 'bearish' || s.correct == null) return null;
  const held = (Date.parse(s.endDate) - Date.parse(s.entryDate)) / 86400000;
  const costPct = held > 0 ? .2 + 3 * held / 365 : null;
  const missed = s.returnPct >= 0;
  const flags: Record<BearFilter, boolean> = {
    bearMiss: missed,
    bearRally: missed && s.spyReturnPct > 0,
    bearLag: missed && s.returnPct < s.spyReturnPct,
    bearGap: missed && s.endClose < s.call.close,
    bearFees: s.returnPct < 0 && costPct != null && -s.returnPct <= costPct,
    bearJump: s.highPct >= 10,
  };
  return { costPct, flags };
}

export function cohort(review: JudgmentValidation, span: Regime, choice: OutcomeFilter, current?: CompositeCall) {
  return review.samples.filter(s => {
    if (span === 'recent' && s.call.sessionDate < review.boundary || span === 'early' && s.endDate >= review.boundary) return false;
    if (choice === 'matched') {
      return current?.direction && !current.issue && current.direction === s.call.direction &&
        current.trend != null && current.trend === s.call.trend && current.strength != null && current.strength === s.call.strength &&
        current.operations != null && current.operations === s.call.operations &&
        current.valuation != null && current.valuation === s.call.valuation;
    }
    if (choice === 'decisions') return s.correct != null;
    if (choice === 'wrong' || choice === 'right') return s.correct === (choice === 'right');
    if (Object.hasOwn(bearOutcomes, choice)) return shortReview(s)?.flags[choice as BearFilter] ?? false;
    return s.call.direction === choice;
  });
}

// Export only fixed labels, ISO dates and numerical observations. No private
// opinions, user-entered text, untrusted URLs or spreadsheet formulas.
export function sampleCsv(rows: JudgmentOutcome[], facts: Record<string, Fundamentals>, includeReview = false) {
  const header = ['判断日', '判断收盘', '方向', '技术', '相对强弱', '经营', '估值', '财报期末', '资料可用日',
    '收入同比%', '营业利润率变化pp', '营业利润变化百万美元', '滚动稀释EPS估算', '市盈率', '历史分位%',
    '有效估值天数', '入场日', '开盘', '结束日', '收盘', '个股涨跌%', 'SPY涨跌%', '最低相对开盘%', '最高相对开盘%', '方向命中'];
  if (includeReview) header.push('空头买卖与借券费%（未计股息）', ...Object.values(bearOutcomes));
  const labels = { bullish: '看多', bearish: '看空', neutral: '中性' };
  const lines = rows.map(s => {
    const c = s.call;
    const f = facts[c.financialDate!];
    const details = includeReview ? shortReview(s) : null;
    const extra = includeReview ? [details?.costPct,
      ...(Object.keys(bearOutcomes) as BearFilter[]).map(k => details ? (details.flags[k] ? '是' : '否') : '')] : [];
    return [c.sessionDate, c.close, labels[c.direction!], sides[c.trend!], sides[c.strength!],
      sides[c.operations!], sides[c.valuation!], f.end, f.available, f.growthPct, f.marginChangePp,
      f.operatingChange, f.eps, c.pe, c.peRankPct, c.peDays, s.entryDate, s.entryOpen,
      s.endDate, s.endClose, s.returnPct, s.spyReturnPct, s.lowPct, s.highPct,
      s.correct == null ? '不计' : s.correct ? '是' : '否', ...extra];
  });
  return '\uFEFF' + [header, ...lines].map(values => values.map(x => {
    if (typeof x === 'number') return String(x);
    return String(x ?? '').replace(/^[\s=+@-]/, "'$&").replace(/[\r\n,"]/g, ' ');
  }).join(',')).join('\r\n') + '\r\n';
}

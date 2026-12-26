import type { EquityDirection } from '../../contract';
import { validatedChoice } from '../model';

export const samples = { all: '两批样本', small: '小盘主检验', iwm: 'IWM 持仓子集' };
export const sides = { all: '全部', bearish: '看空', bullish: '看多', neutral: '中性' };
export const contrasts = {
  all: '全部对照', agreed: '方向一致', opposite: '多空相反', changed: '一方中性',
  conflict: '技术与经营分歧', unusual: '营业利润率异常',
};
export const ordering = {
  ticker: '按股票代码', risk: '特有波动高到低', relative: '相对强弱低到高', valuation: '估值分位高到低',
  growth: '营收同比低到高', cover: '回补天数高到低',
};
export type Prospect = {
  symbol: string; name: string; cik: string; group: 'A' | 'B'; sample: 'small' | 'iwm';
  original: EquityDirection; fixed: EquityDirection; yearly: EquityDirection | null;
  trend: EquityDirection; strength: EquityDirection; operations: EquityDirection; valuation: EquityDirection;
  price: number; move20: number; relative: number; sma20: number; sma50: number;
  lower: number; upper: number; series: number[]; vol: number | null; cover: number | null;
  growth: number; margin: number; multiple: number; rank: number; end: string; filed: string; settlement: string;
  revenue: number; priorRevenue: number; profit: number; priorProfit: number;
  ref: string; refs: string[]; holdingFiled: string | null; holdingRef: string | null;
};
export type Archive = {
  signal: string; entry: string; exit: string; costPct: number; spyMove: number; spySeries: number[];
  dates: string[]; snapshots: Record<Prospect['sample'], string>; rows: Prospect[];
};

export function pair(a: EquityDirection, b: EquityDirection): EquityDirection {
  if (a === b || b === 'neutral') return a;
  return a === 'neutral' ? b : 'neutral';
}

export function unusuallyLargeMargin(r: Prospect) {
  return Math.abs(r.profit) > r.revenue || Math.abs(r.priorProfit) > r.priorRevenue;
}

export function relation(r: Prospect) {
  return r.original === r.fixed ? 'agreed' : r.original === 'neutral' || r.fixed === 'neutral' ? 'changed' : 'opposite';
}

export function screen(rows: Prospect[], query: URLSearchParams) {
  const bias = validatedChoice(query.get('bias'), sides, 'all');
  const sample = validatedChoice(query.get('sample'), samples, 'all');
  const contrast = validatedChoice(query.get('contrast'), contrasts, 'all');
  const order = validatedChoice(query.get('order'), ordering, 'ticker');
  const q = query.get('q') ?? '';
  const text = q.toUpperCase().trim();
  const filtered = rows.filter(r => {
    if (sample !== 'all' && r.sample !== sample) return false;
    if (text && !(r.symbol + ' ' + r.name + ' ' + r.cik).toUpperCase().includes(text)) return false;
    if (contrast === 'unusual') return unusuallyLargeMargin(r);
    if (contrast === 'conflict') {
      const price = pair(r.trend, r.strength);
      const business = pair(r.operations, r.valuation);
      return price !== 'neutral' && business !== 'neutral' && price !== business;
    }
    return contrast === 'all' || relation(r) === contrast;
  });
  const counts = { all: filtered.length, bearish: 0, bullish: 0, neutral: 0 };
  for (const row of filtered) counts[row.original]++;
  const selected = filtered.filter(r => bias === 'all' || r.original === bias).sort((a, b) => {
    const ticker = a.symbol.localeCompare(b.symbol, 'en');
    if (order === 'ticker') return ticker;
    const metric = { risk: 'vol', relative: 'relative', valuation: 'rank', growth: 'growth', cover: 'cover' } as const;
    const left = a[metric[order]], right = b[metric[order]];
    if (left == null || right == null) return Number(left == null) - Number(right == null) || ticker;
    return ((order === 'growth' || order === 'relative') ? left - right : right - left) || ticker;
  });
  return { selected, counts, bias, sample, contrast, order, q };
}

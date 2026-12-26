import type { CompanyQuality } from './contract';

export const trailMeasures = {
  amounts: ['营业利润增减', '自由现金流增减', '百万美元'],
  margins: ['营业利润率变化', '自由现金流率变化', '百分点'],
} as const;
export type TrailMeasure = keyof typeof trailMeasures;

export function rollingTrail(rows: CompanyQuality[], measure: TrailMeasure) {
  const margins = measure === 'margins';
  const purchase = rows.find(r => r.rolling?.cashChange != null)?.rolling?.purchaseBasis;
  const basis = rows[0]?.current?.revenueBasis;
  let comparable = 0, opposed = 0;
  const points = rows.map(row => {
    // Preserve gaps when a different field definition appears further back.
    // The per-period audit still exposes the amounts on their original basis.
    const rolling = row.current?.revenueBasis === basis ? row.rolling : null;
    const same = rolling && rolling.purchaseBasis === purchase;
    const profit = (margins ? rolling?.marginChangePp : rolling?.operatingChange) ?? null;
    const cash = same ? (margins ? rolling.cashMarginChangePp : rolling.cashChange) : null;
    if (profit != null && cash != null) {
      comparable++;
      if (profit * cash < 0) opposed++;
    }
    return { end: row.current!.end, row, profit, cash };
  }).reverse();
  const values = points.flatMap(p => [p.profit ?? 0, p.cash ?? 0]);
  const high = Math.max(0, ...values);
  const low = Math.min(0, ...values);
  const scale = high - low || 1;
  const zero = low === high ? 50 : -low * 100 / scale;
  return { points, comparable, opposed, purchase, zero, high, low, scale };
}

import type { EquitySignal } from '../../stocks/contract';
import type { EarningsDate, QualityMetrics } from './contract';

const trendLabels = { improving: '经营改善', weakening: '经营走弱', mixed: '经营分化' };
const statusLabels = { ready: '待核对', missing: '缺少财报', stale: '财报较早', incomparable: '缺少同期', partial: '数据不全' };

export function focusQuality(quality: QualityMetrics, rolling: boolean) {
  if (!rolling) return quality;
  const { rolling: metrics, status } = quality;
  return {
    status: metrics ? metrics.trend ? 'ready' : 'partial' : status === 'ready' ? 'incomparable' : status,
    trend: metrics?.trend ?? null,
    comparisonAfter: metrics?.comparisonAfter ?? null,
    bridge: metrics,
  } as const;
}

type Focus = ReturnType<typeof focusQuality>;

export function qualityLabel(quality: Pick<Focus, 'status' | 'trend'>) {
  return quality.trend ? trendLabels[quality.trend] : statusLabels[quality.status];
}

export function directionMatch(signal?: EquitySignal | null, quality?: Focus | null) {
  if (!signal || !quality?.trend) return null;
  if (!quality.comparisonAfter || signal.sessionDate <= quality.comparisonAfter) return 'pending';
  if (signal.direction === 'neutral' || quality.trend === 'mixed') return null;
  return (signal.direction === 'bullish') === (quality.trend === 'improving') ? 'aligned' : 'opposed';
}

export function cashDivergence(bridge?: Focus['bridge']) {
  if (bridge?.operatingChange == null || bridge.cashChange == null) return null;
  if (bridge.operatingChange > 0 && bridge.cashChange < 0) return '利润升、现金流降';
  if (bridge.operatingChange < 0 && bridge.cashChange > 0) return '利润降、现金流升';
  return null;
}

export function periodConflict({ rolling, bridge }: QualityMetrics) {
  if (!rolling || !bridge) return null;
  const fields = [
    ['收入', bridge.growthPct, rolling.growthPct],
    ['营业利润率', bridge.marginChangePp, rolling.marginChangePp],
    ['营业利润', bridge.operatingChange, rolling.operatingChange],
    ['自由现金流', bridge.purchaseBasis && bridge.purchaseBasis === rolling.purchaseBasis ? bridge.cashChange : null,
      rolling.cashChange],
  ] as const;
  for (const [name, quarter, year] of fields) {
    if (quarter != null && year != null && quarter * year < 0) {
      return name + (quarter > 0 ? '单季增、近一年降' : '单季降、近一年增');
    }
  }
  return null;
}

export function earningsLink(instrument: string, date: string) {
  return '/earnings?' + new URLSearchParams({ instrument, start: date, end: date });
}

export function earningsStatus(event: EarningsDate) {
  return event.stale ? '待更新' : event.confirmed ? '已确认' : '预计';
}

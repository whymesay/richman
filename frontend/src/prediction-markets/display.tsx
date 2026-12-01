import type { MarketDetail, QuoteMethod, QuoteReason, ResolutionStatus, TradingStatus } from './contract';

export const tradingLabels: Record<TradingStatus, string> = {
  open: '交易中',
  closed: '交易已关闭',
  unknown: '状态暂不可用',
};

export const resolutionLabels: Record<ResolutionStatus, string> = {
  pending: '待结算',
  disputed: '争议中',
  settled: '已结算',
  unavailable: '状态暂不可用',
};

export const quoteMethodLabels: Record<QuoteMethod, string> = {
  midpoint: '盘口中点',
  last_trade: '最近成交',
  unavailable: '暂不可用',
};

export const quoteReasonLabels: Record<QuoteReason, string> = {
  one_sided: '缺少双边盘口。',
  invalid_book: '盘口报价无效。',
  no_trade: '宽价差下暂无有效成交。',
  upstream_unavailable: '上游行情暂不可用。',
  trading_closed: '交易已关闭。',
  no_asset: '缺少对应结果的资产标识。',
};

const statusDetails = {
  open: { label: tradingLabels.open, icon: '●' },
  closed: { label: tradingLabels.closed, icon: '○' },
  pending: { label: resolutionLabels.pending, icon: '◷' },
  disputed: { label: resolutionLabels.disputed, icon: '!' },
  settled: { label: resolutionLabels.settled, icon: '✓' },
  unknown: { label: tradingLabels.unknown, icon: '—' },
};

export function detailStatus({ tradingStatus, resolutionStatus }: MarketDetail): keyof typeof statusDetails {
  if (resolutionStatus === 'settled' || resolutionStatus === 'disputed') return resolutionStatus;
  if (tradingStatus === 'closed' && resolutionStatus === 'pending') return 'pending';
  return tradingStatus;
}

export function StatusBadge({ status }: { status: keyof typeof statusDetails }) {
  const { label, icon } = statusDetails[status];
  return <span className={`status-badge status-${status}`}><span aria-hidden="true">{icon}</span>{label}</span>;
}

export { FixtureBadge, UtcTime as MarketTime, safeSourceUrl } from '../shared/display';

const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 2 });
const price = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 });

function isRatio(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1;
}

export function formatPercent(value: number | null | undefined) {
  return isRatio(value) ? percent.format(value) : null;
}

export function formatPrice(value: number | null | undefined) {
  return isRatio(value) ? price.format(value) : '—';
}

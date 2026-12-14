import { sourceLabel } from '../shared/sourceLabel';
import { UtcTime, safeSourceUrl } from '../shared/display';
import type { Metric, SourceMeta, StockNews } from './contract';

export const metricLabels: Record<Metric, string> = {
  dayChangePct: '日涨跌幅', sma20: 'SMA20', sma50: 'SMA50',
  volumeAvg20: '前 20 日均量', relativeVolume20: '相对成交量', rsi14: 'RSI(14)', atr14: 'ATR(14)',
};
export const indicatorTarget = (metric: Metric) => `stock-indicator-${metric}`;
export const barTarget = 'stock-daily-reading';
export const briefTarget = 'stock-brief-title';

const sourceStatuses: Record<SourceMeta['status'], string> = {
  fresh: '可用',
  stale: '已过期',
  empty: '暂无数据',
  unavailable: '暂不可用',
};

const decimal = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const signed = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero' });
const volume = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 8 });

export const isDemoSource = (meta: SourceMeta) => meta.source === 'demo';
export const formatPrice = (value: number | null | undefined) => value == null ? '—' : decimal.format(value);
export const formatVolume = (value: number | null) => value == null ? '—' : volume.format(value);
export const formatChange = (value: number | null | undefined) => value == null ? '—' : `${signed.format(value)}%`;

export function newsHref(news: StockNews) {
  return /^\/api\/v1\/demo\/news\/[a-z0-9-]+$/.test(news.url) ? news.url : safeSourceUrl(news.url);
}

export function SourceNote({ meta }: { meta: SourceMeta }) {
  return (
    <div className="stock-source">
      <div className="stock-source-line">
        <span>来源 {isDemoSource(meta) ? '本地样例' : sourceLabel[meta.source] ?? meta.source}</span>
        <span className={`stock-source-status source-${meta.status}`}>{sourceStatuses[meta.status]}</span>
      </div>
      {meta.through && <span className="stock-source-line">数据截至 <UtcTime value={meta.through} /></span>}
      {meta.fetchedAt && <span className="stock-source-line">采集时间 <UtcTime value={meta.fetchedAt} /></span>}
    </div>
  );
}

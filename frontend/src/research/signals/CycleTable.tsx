import { ArrowUpRight } from 'lucide-react';
import { safeSourceUrl } from '../../shared/display';
import type { CycleRow } from './contract';

const issuers = { MSFT: '微软', NVDA: '英伟达', MU: '美光' };
const labels = { MSFT: '云厂商整体', NVDA: '加速器厂商整体', MU: '存储厂商整体' };
export const signed = (n: number, digits = 1) => (n > 0 ? '+' : '') + n.toFixed(digits);
const money = (n: number) => (n / 1e8).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
const width = (n: number, scale: number) => (Math.max(0, Math.min(1, n / scale)) * 100) + '%';

export function CycleTable({ rows }: { rows: CycleRow[] }) {
  const scale = Math.max(1.25, ...rows.flatMap(r => [r.cashToProfit, r.priorCashToProfit])) * 1.03;
  const cloud = rows.find(r => r.symbol === 'MSFT');
  return <div className="cycle-review">
    <div className="signal-split">
      <h3>经营现金流能覆盖多少净利润？</h3>
      <small>实色为本季 · 竖线为上年同期 · 虚线为 1 倍</small>
    </div>
    <div className="cycle-metrics">
      {rows.map(row => {
        const url = safeSourceUrl(row.url);
        const delta = row.cashToProfit - row.priorCashToProfit;
        return <article key={row.symbol}>
          <div className="signal-split"><b>{issuers[row.symbol]} · {row.symbol}</b>
            {url && <a href={url} target="_blank" rel="noreferrer" aria-label={issuers[row.symbol] + '公告'}>公告 <ArrowUpRight size={12} /></a>}
          </div>
          <small>{labels[row.symbol]} · 截至 {row.end} · {row.filed} 披露</small>
          <strong>{row.cashToProfit.toFixed(2)}<small> 倍</small></strong>
          <div className="cycle-meter" aria-hidden>
            <i data-below={row.cashToProfit < 1} style={{ width: width(row.cashToProfit, scale) }} />
            <span style={{ left: width(row.priorCashToProfit, scale) }} />
            <em style={{ left: width(1, scale) }} />
          </div>
          <dl>
            <div><dt>上年同期</dt><dd>{row.priorCashToProfit.toFixed(2)} 倍</dd></div>
            <div><dt>同比变化</dt><dd>{signed(delta, 2)} 倍</dd></div>
            <div><dt>营收同比</dt><dd>{signed(row.revenueGrowth)}%</dd></div>
          </dl>
          <small>公告日 {row.filed}</small>
        </article>;
      })}
    </div>
    {cloud?.cashBurden != null && cloud.priorCashBurden != null && cloud.remainingCash != null && cloud.priorRemainingCash != null &&
      <p>微软购置支出占经营现金流的比重从 {cloud.priorCashBurden.toFixed(1)}% 变为 {cloud.cashBurden.toFixed(1)}%，
        投资后现金余量从 {money(cloud.priorRemainingCash)} 亿变为 {money(cloud.remainingCash)} 亿美元。</p>}
    <small>各公司按自己的财季同比。经营现金流受回款和付款时间影响。公司总量无法证明特定采购关系或 AI 订单规模。</small>
  </div>;
}

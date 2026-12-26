import type { CompanyQuality } from '../research/company/contract';
import { formatChange, formatPrice } from '../shared/price';
import { sourceLabel } from '../shared/sourceLabel';
import { filingWindow } from './closeWindow';
import type { Overview } from './contract';

export function FilingPerformance({ overview, quality, rolling, onInspect }: {
  overview: Overview;
  quality: CompanyQuality;
  rolling: boolean;
  onInspect: (date: string, source: HTMLButtonElement) => void;
}) {
  const result = filingWindow(overview, quality, rolling);
  if (!result) return null;
  const label = result.unknown ? '资料日期（含采集日）' : '最晚披露日';
  if (result.status === 'missing') return <p>{label}为 {result.day}，连续日线未覆盖该日期，无法确定其后首个收盘价。</p>;
  const first = result.first;
  const candle = <button type="button" className="text-link" onClick={e => onInspect(first.sessionDate, e.currentTarget)}>
    {first.sessionDate} 收盘 {formatPrice(first.close)} ↗</button>;
  if (result.status === 'waiting') return <p>{label} {result.day}，其后首个完整交易日为 {candle}。等待下一交易日收盘后计算涨跌。</p>;
  const spy = result.benchmark;
  return <section className="eq-filing-window" aria-label="报表日期后的股价表现">
    <div className="eq-line">
      <h3>报表日期后的股价表现</h3>
      <span>{label} {result.day} · 以此后首个完整交易日收盘为基准</span>
    </div>
    <dl className="eq-metrics">
      <div><dt>{result.sessions} 个交易日涨跌</dt><dd>{formatChange(result.pct)}</dd>{candle}</div>
      <div><dt>相对 SPY</dt><dd>{formatChange(spy?.excess).replace('%', ' 个百分点')}</dd>
        <small>{spy ? '同期 SPY ' + formatChange(spy.pct) : '同期 SPY 日线不全'}</small></div>
      <div><dt>区间最大回撤</dt><dd>{formatChange(result.drawdown)}</dd>
        <small>截至 {result.last.sessionDate} 收盘 {formatPrice(result.last.close)}</small></div>
    </dl>
    {result.overlaps && <p className="eq-caution">20 日趋势包含基准收盘前的行情。请分开看两个区间。</p>}
    {result.collectedLater && <p>当前版本最晚采集于 {result.collectedLater}，晚于资料日期。此处仅作事后回看。</p>}
    <details>
      <summary>核对时间和价格</summary>
      <p>按{rolling ? '近 12 个月' : '本期'}与同期数据中最晚的资料日期取值，可能晚于业绩快报。
        区间从基准收盘后开始，未计入首日涨跌、分红和费用。回撤按收盘峰谷计算。同期还有其他事件，无法据此判断因果。</p>
      <p>{overview.instrument.symbol} · {sourceLabel[overview.marketMeta.source] ?? overview.marketMeta.source}
        {' '}· {formatPrice(first.close)} → {formatPrice(result.last.close)} 美元
        {spy && <>。同日 SPY · {sourceLabel[spy.source] ?? spy.source} · {formatPrice(spy.start)} → {formatPrice(spy.end)} 美元</>}。</p>
    </details>
  </section>;
}

import { useEffect, useState } from 'react';
import { safeSourceUrl } from '../../shared/display';
import { issuerReports, loadQuarters } from './api';
import type { CashConversion, QuarterSeries } from './contract';
import { cashThreshold, nextComparator } from './thresholdMath';
import './coverage.css';

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 });
const money = (value: number) => number.format(value / 1e6);
const change = (value: number) => (value > 0 ? '+' : '') + value + '%';

function Calculator({ reference, instrument }: {
  reference: NonNullable<ReturnType<typeof nextComparator>>; instrument: string;
}) {
  const [profit, setProfit] = useState(0);
  const [spend, setSpend] = useState(0);
  const { row, cash, baseUrl } = reference;
  const url = safeSourceUrl(row.url);
  const base = baseUrl && safeSourceUrl(baseUrl);
  if (!url || (baseUrl && !base)) return null;
  const threshold = cashThreshold(reference, profit, spend);
  const ratio = (cash.freeCash * 100 / row.current.net).toFixed(2);
  return <>
    <p>下一季要超过去年同期的 <strong>{ratio}%</strong>，按当季正净利润和相同现金流口径试算。金额单位为百万美元。</p>
    <p className="research-muted">对照季末 {row.current.end} · 自由现金流 {money(cash.freeCash)} ÷ 净利润 {money(row.current.net)}。
      <a className="text-link" href={url} target="_blank" rel="noreferrer">
        {row.extracted ? '本机摘录' : row.imported ? '本机导入' : row.imported === false ? '官网采集' : '采集方式未知'} · 公告 ↗</a>
      {base && <> · 累计值减去<a className="text-link" href={base} target="_blank" rel="noreferrer">基期公告 ↗</a></>}</p>
    <div className="coverage-controls">
      <label className="research-field">假设净利润同比 {change(profit)} · {money(threshold.profit)}
        <input type="range" min="-90" max="1000" step="5" value={profit} aria-valuetext={change(profit)}
          onChange={event => setProfit(event.currentTarget.valueAsNumber)} /></label>
      <label className="research-field">假设购置支出同比 {change(spend)} · {money(threshold.purchases)}
        <input type="range" min="-100" max="300" step="5" value={spend} aria-valuetext={change(spend)}
          onChange={event => setSpend(event.currentTarget.valueAsNumber)} /></label>
    </div>
    <p className="research-note" role="status">按整百万美元分别计算，经营现金流至少 <strong>{number.format(threshold.operating)}</strong>，
      自由现金流至少 <strong>{number.format(threshold.free)}</strong>。</p>
    <p className="research-muted">持平不算改善。经营现金流门槛按未取整的自由现金流临界值加购置支出
      {cash.principal !== null && <>和本金偿付（假设维持 {money(cash.principal)}）</>}计算。
      {instrument === 'XNAS:MU' && '美光按购置总额扣减。'}
      情景仅在本机计算，不代表盈利预测。下期公告如有重述，以新披露的可比金额为准。</p>
    <button className="button-quiet" type="button" disabled={!profit && !spend}
      onClick={() => { setProfit(0); setSpend(0); }}>恢复去年同期假设</button>
  </>;
}

export function CashThreshold({ series, baseline }: { series: QuarterSeries; baseline?: CashConversion }) {
  const reference = nextComparator(series, baseline);
  if (!reference) return baseline ? <p className="research-note">四季数据不完整、公告已变化或缺少可比正利润，暂停试算。</p> : null;
  const calculator = <Calculator reference={reference} instrument={series.instrument}
    key={series.instrument + reference.row.collectedAt} />;
  return baseline ? calculator : <details className="research-details">
    <summary>试算下一季自由现金流转化率的同比改善门槛</summary>
    {calculator}
  </details>;
}

export function ReviewThreshold({ subject, baseline }: { subject: string; baseline: CashConversion }) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<{ baseline: CashConversion; series: QuarterSeries | null }>();
  const eligible = issuerReports.includes(subject) && !!baseline.url;
  useEffect(() => {
    if (!open || !eligible) return;
    const controller = new AbortController();
    const { signal } = controller;
    loadQuarters(subject, signal).then(series => {
      if (!signal.aborted) setResult({ baseline, series: series.instrument === subject ? series : null });
    }).catch(() => {
      if (!signal.aborted) setResult({ baseline, series: null });
    });
    return () => controller.abort();
  }, [open, subject, baseline, eligible]);
  if (!eligible) return null;
  // Revalidation returns a fresh report even when the archive ID stays the
  // same. Do not reuse another vintage of its year-ago comparator.
  const series = result?.baseline === baseline ? result.series : undefined;
  return <details className="research-details" onToggle={event => {
    setOpen(event.currentTarget.open);
    if (!event.currentTarget.open) setResult(undefined);
  }}>
    <summary>用本机公告试算下一季同比改善门槛</summary>
    {open && series === undefined && <p>正在读取历史公告…</p>}
    {series === null && <p role="status">本机历史公告读取失败，请收起后重试。</p>}
    {series && <CashThreshold series={series} baseline={baseline} />}
  </details>;
}

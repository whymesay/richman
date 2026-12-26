import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { UtcTime } from '../../shared/display';
import { LoadingSkeleton, StatePanel } from '../../shared/states';
import { marketDate } from '../../stocks/latestQuote';
import { readQualityHistory } from './api';
import { days, delta, fmt, Source, sources, useBook } from './common';
import type { Filing, QualityHistory } from './contract';
import { RollingPerformance } from './RollingPerformance';
import { rollingTrail, trailMeasures } from './rollingTrail';
import type { TrailMeasure } from './rollingTrail';
import './rolling-history.css';

function Bars({ history }: { history: QualityHistory }) {
  const [params, setParams] = useSearchParams();
  const [measure, select] = useState<TrailMeasure>('amounts');
  const { rows, source } = history;
  if (!rows.length || !source) return <p className="co-blank">该来源没有可核对的财报，可切换来源或同步 SEC。</p>;
  const { points, comparable, opposed, purchase, zero, high, low, scale } = rollingTrail(rows, measure);
  const selected = points.find(p => p.end === params.get('end')) ?? points.at(-1)!;
  const { row, end } = selected;
  const current = row.current!;
  const [left, right, unit] = trailMeasures[measure];
  const format = (value: number | null) => delta(value, measure === 'margins' ? ' pp' : '');
  const gap = points.some((p, i) => i && (days(p.end, points[i - 1].end) > 105 || days(p.end, points[i - 1].end) < 75));
  const later = current.filedKnown && current.observed && marketDate(Date.parse(current.observed)) > current.filed;
  function pick(date: string) {
    const next = new URLSearchParams(params);
    next.set('end', date);
    setParams(next, { replace: true, preventScrollReset: true });
  }
  return <div className="co-trail">
    <div className="co-flex ct-switch">
      <strong>{sources[source]} · 滚动一年同比</strong>
      <div role="group" aria-label="趋势指标">
        <button type="button" className="co-chip" aria-pressed={measure === 'amounts'} onClick={() => select('amounts')}>利润与现金流</button>
        <button type="button" className="co-chip" aria-pressed={measure === 'margins'} onClick={() => select('margins')}>利润率与现金流率</button>
      </div>
    </div>
    <div className="ct-legend" aria-live="polite">
      <span>{end} · {unit}</span>
      <span><i />{left} <b>{format(selected.profit)}</b></span>
      <span><i className="ct-cash" />{right} <b>{format(selected.cash)}</b></span>
    </div>
    <div className="ct-plot" role="group" aria-label="各期滚动同比变化">
      <div className="ct-axis" aria-hidden><span>{fmt(high)}</span>
        {zero > 14 && zero < 86 && high !== low && <span className="ct-zero" style={{ bottom: zero + '%' }}>0</span>}
        {high !== low && <span>{fmt(low)}</span>}</div>
      <div className="ct-bars">
        <div className="co-baseline" style={{ bottom: zero + '%' }} />
        {points.map(p => <button type="button" key={p.end} aria-pressed={p.end === end}
          aria-label={p.end + '，' + left + ' ' + format(p.profit) + '，' + right + ' ' + format(p.cash)}
          title={p.end + ' · ' + format(p.profit) + ' / ' + format(p.cash) + ' ' + unit} onClick={() => pick(p.end)}>
          {[p.profit, p.cash].map((value, i) => value == null ? <em key={i}>—</em> :
            <span key={i}><i className={i ? 'ct-cash' : undefined} style={{
              height: Math.abs(value) / scale * 100 + '%',
              bottom: zero + Math.min(0, value) / scale * 100 + '%',
            }} /></span>)}
          <small>{p.end.slice(2, 7).replace('-', '/')}</small>
        </button>)}
      </div>
    </div>
    <p className="ct-summary">最近 {points.length} 个期末中，两项均可比 {comparable} 期，变化方向相反 {opposed} 期。
      {gap && '期间存在间隔不等的报告期。'}选取柱组核对当期依据。</p>
    <small>各点取截至该期末的近 12 个月与上年同期比较。窗口会重叠，横线代表缺项或口径不一。
      {purchase && '图中自由现金流统一减去' + (purchase === 'productivePurchases' ? '生产性资产购置支出' : '固定资产购置支出') + '。'}</small>
    <div className="op-bridge" key={end}>
      {row.rolling && row.rollingEvidence ? <RollingPerformance quality={row} history /> :
        <p className="op-estimate">该期缺少连续、可比的两组年度数据，暂不计算滚动同比。</p>}
      <div className="op-source">
        <strong>{end}</strong><span>{current.reference}</span>
        {current.filedKnown && <span>{current.filed} 披露</span>}
        {current.observed && <span>{later ? '披露后采集' : '采集于'} <UtcTime value={current.observed} /></span>}
        <Source url={current.url} label="查阅该期报表" />
      </div>
      <small>使用当前归档版本，按各期披露日截取可比列。披露日未知时按采集日处理。后续补录、修订可能影响结果，不用于还原当时的投资判断。</small>
    </div>
  </div>;
}

export function RollingHistory({ source }: { source: Filing['source'] | null }) {
  const { page } = useBook();
  const { instrument: { id }, demo } = page;
  const [history, set] = useState<QualityHistory | null>();
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    readQualityHistory(id, demo, source, AbortSignal.any([request.signal, AbortSignal.timeout(15_000)]))
      .then(data => { if (!request.signal.aborted) set(data); })
      .catch(() => { if (!request.signal.aborted) set(null); });
    return () => request.abort();
  }, [id, demo, source, attempt]);
  if (history === undefined) return <LoadingSkeleton variant="table" label="正在核对历年财报…" />;
  if (!history) return <StatePanel layout="compact" kind="error" title="暂时无法读取历史财报"
    actions={<button className="secondary-button" onClick={() => { set(undefined); retry(n => n + 1); }}>重新读取</button>} />;
  return <Bars history={history} />;
}

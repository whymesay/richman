import { useId } from 'react';
import { UtcTime } from '../../shared/display';
import { amount, period } from '../claude/factFormat';
import { Original } from './Evidence';
import type { Mission } from './contract';

const percent = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' });

export function AgentSeries({ row }: { row: Mission }) {
  const id = useId();
  const points = row.timeline ?? [];
  const series = row.localSeries;
  const dates = points.map(f => Date.parse(f.date));
  const values = points.map(f => f.value);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const last = points.at(-1);
  const first = points[0];
  const x = (day: number) => 8 + 304 * ((day - dates[0]) / (dates.at(-1)! - dates[0] || 1));
  const y = (v: number) => hi === lo ? 32 : 54 - 44 * (v - lo) / (hi - lo);
  const previous = points.at(-2);
  const change = last && previous ? last.value - previous.value : 0;
  return <>
    {row.sameDayRevision && <p className="signal-note">同一观测日的数值已修订。下方展示当前来源，原始报告仍保留当时的基准。</p>}
    {points.length > 1 && last && previous && <div className="agent-series">
      <div>
        <span>本地补证 · {points.length} 个观测点</span>
        <strong>{previous.date}　{amount(previous)} → {last.date}　{amount(last)}</strong>
        <p>相邻观测差额 {change > 0 ? '+' : ''}{amount({ ...last, value: change, unit: last.unit === '%' ? '个百分点' : last.unit })}
          {previous.value > 0 && last.unit === 'USD' && '（' + percent.format(change / previous.value * 100) + '%）'}
        </p>
        {series && (series.sample < 3 ? <p>历史对照少于三期，暂不判断极值。</p> :
          <p>前 {series.sample} 期中位数为 {amount({ ...last, value: series.priorMedian })}，
            范围 {amount({ ...last, value: series.priorLow })} 至 {amount({ ...last, value: series.priorHigh })}。
            最新观测{series.position === 'above' ? '高于' : series.position === 'below' ? '低于' : '落在'}该范围{series.position === 'within' && '内'}。</p>)}
        {row.watchTopic === 'realRates' && last.start &&
          <p>每期按配对观测数计算，遇休市日历跨度会变化。相邻窗口可能重叠，相邻差额反映滚动变化量的变化。</p>}
        {row.watchTopic?.endsWith('.balance') && <p>两个期末余额的变化不能单独证明回款或周转速度改变。</p>}
      </div>
      <div className="agent-plot">
        <svg viewBox="0 0 320 64" role="img" aria-labelledby={id}>
          <title id={id}>{first.label} · 最低 {amount({ ...first, value: lo })}，最高 {amount({ ...first, value: hi })}</title>
          {lo < 0 && hi > 0 && <path d={'M8 ' + y(0) + ' H312'} stroke="var(--muted)" strokeDasharray="3 4" />}
          <polyline points={points.map((p, i) => x(dates[i]) + ',' + y(p.value)).join(' ')}
            stroke="var(--primary)" strokeWidth={2} strokeLinejoin="round" fill="none" />
          {points.map((p, i) => <circle key={p.date} r={row.watch?.date === p.date ? 4 : 2.5}
            cx={x(dates[i])} cy={y(p.value)} fill={row.watch?.date === p.date ? 'var(--accent-ink)' : 'var(--primary)'}>
            <title>{p.date} · {amount(p)}</title>
          </circle>)}
        </svg>
        <div><span>{first.date}</span><span>{last.date}</span></div>
      </div>
    </div>}
    {points.length > 0 && <details className="agent-values">
      <summary>核对观测值与来源</summary>
      <ul className="claude-citations">{points.slice().reverse().map(point => <li key={point.date}>
        <Original url={point.url}>{period(point)}</Original><strong>{amount(point)}</strong><small>{point.basis}</small>
      </li>)}</ul>
    </details>}
    {row.sourceName && ['waiting', 'changed'].includes(row.state) && <p className="agent-source">
      {row.sourceName} · {row.nextCheck ? <>最早可复查 <UtcTime value={row.nextCheck} /></> : '等待信源更新'}
    </p>}
  </>;
}

import { useState } from 'react';
import { UtcTime } from '../../shared/display';
import { DataTable, Panel } from '../ui';
import type { PositionWindow, ResearchPreview } from './contract';

const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4, signDisplay: 'exceptZero' });
const display = (n: number | null, unit: string) => n == null ? '缺观测' : signed.format(n) + ' ' + unit;
const tracks = [
  ['tenYearBp', '10 年期利率', 'bp'],
  ['managersSharePp', '资管净仓占比', '百分点'],
  ['leveragedSharePp', '杠杆净仓占比', '百分点'],
] as const;

export function PositionRates({ windows, fetchedAt }: {
  windows: PositionWindow[];
  fetchedAt: ResearchPreview['rateFetchedAt'];
}) {
  const [selected, select] = useState('');
  if (!windows.length) return null;
  const rows = [...windows].reverse();
  const current = windows.find(row => row.end === selected) ?? windows[0];
  const step = 400 / rows.length;
  const label = current.start + ' → ' + current.end;
  const paired = rows.filter(row => row.tenYearBp != null).length;
  const divergent = [
    [current.managersChange, current.managersSharePp, '资管机构'],
    [current.leveragedChange, current.leveragedSharePp, '杠杆资金'],
  ] as const;
  return <Panel title="十年期美债 · 持仓期内变化" action={<span className="research-tag">同日配对 {paired} / {rows.length}</span>}>
    <div className="research-meta">{label} · 未平仓量 {display(current.openInterestChange, '张')}</div>
    <figure className="position-trend position-rates">
      <svg viewBox="0 0 538 246" role="img" aria-label="同一窗口的美债收益率、两类机构净仓占比变化。各行独立缩放，明细可在下方展开。">
        <rect x={132 + rows.indexOf(current) * step} y="0" width={step} height="224" fill="var(--accent-soft)" />
        {tracks.map(([key, title, unit], i) => {
          const max = Math.max(...rows.map(row => Math.abs(row[key] ?? 0))) || 1;
          const baseline = 37 + i * 74;
          return <g key={key}>
            <text x="0" y={baseline - 6}>{title}</text>
            <text x="0" y={baseline + 15} fill="var(--ink)">{display(current[key], unit)}</text>
            <line x1="132" x2="532" y1={baseline} y2={baseline} stroke="var(--border)" />
            {rows.map((row, j) => {
              const value = row[key];
              const x = 132 + (j + .5) * step;
              if (value == null) return <text key={row.end} x={x} y={baseline + 5} textAnchor="middle">×</text>;
              const height = value * 31 / max;
              const width = Math.min(18, step * .67);
              return <rect key={row.end} x={x - width / 2} width={width} y={baseline - Math.max(height, 0)}
                height={Math.max(1, Math.abs(height))} fill={value < 0 ? 'var(--secondary)' : 'var(--accent)'}>
                <title>{row.start} 至 {row.end} · {title} {display(value, unit)}</title>
              </rect>;
            })}
          </g>;
        })}
        <text x="132" y="242">{rows[0].end}</text>
        {rows.length > 1 && <text x="532" y="242" textAnchor="end">{windows[0].end}</text>}
      </svg>
      {rows.length > 1 && <input type="range" min={0} max={rows.length - 1} value={rows.indexOf(current)}
        aria-label="逐期对照美债与期货净仓" aria-valuetext={label}
        onChange={event => select(rows[event.currentTarget.valueAsNumber].end)} />}
      <figcaption>按报告期等距排列，各行独立缩放。向上为增加，向下为减少，× 表示缺报价。</figcaption>
    </figure>
    <p className="research-note">本期资管净仓 {display(current.managersChange, '张')}，杠杆净仓 {display(current.leveragedChange, '张')}。
      {divergent.map(([count, share, name]) => count * share < 0 &&
        <strong key={name}>{name}净仓张数与占比变化方向相反，请核对未平仓量。</strong>)}</p>
    <details className="research-details">
      <summary>核对 {rows.length} 期变化</summary>
      <DataTable caption="十年期国债及期货净仓变化" labels={['持仓日期', '利率', '未平仓量', '资管净仓', '占比变化', '杠杆净仓', '占比变化']}
        numericColumns={[1, 2, 3, 4, 5, 6]} stickyFirst>
        {windows.map(row => <tr key={row.end}>
          <th scope="row"><time dateTime={row.start}>{row.start}</time><span className="sr-only"> 至 </span>
            <br /><time dateTime={row.end}>{row.end}</time></th>
          <td className="table-number">{display(row.tenYearBp, 'bp')}</td>
          <td className="table-number">{display(row.openInterestChange, '张')}</td>
          <td className="table-number">{display(row.managersChange, '张')}</td>
          <td className="table-number">{display(row.managersSharePp, '百分点')}</td>
          <td className="table-number">{display(row.leveragedChange, '张')}</td>
          <td className="table-number">{display(row.leveragedSharePp, '百分点')}</td>
        </tr>)}
      </DataTable>
    </details>
    <p className="research-muted">{fetchedAt && <>美债采集于 <UtcTime value={fetchedAt} />。</>}
      只取连续持仓截面，两个端点都要有当日美债观测。净仓占比变化为期末净仓除以期末未平仓量，再减期初对应比例。
      报告间隔不等。收益率与期货持仓的记录时刻可能不同，不能据此推断交易方向或因果。滑动仅供本地回看，最多发送最近三个连续配对窗口。</p>
  </Panel>;
}

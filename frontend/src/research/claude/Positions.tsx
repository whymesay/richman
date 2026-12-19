import { useState } from 'react';
import { DataTable, Panel } from '../ui';
import type { FuturesSeries, PositionPoint } from './contract';
import { PositionChanges } from './PositionChanges';
import { participants as groups, participantNames as label } from './positionChange';

const volume = new Intl.NumberFormat('zh-CN');
const share = (p: PositionPoint, group: typeof groups[number]) => p[group] / p.openInterest * 100;

function Trend({ series }: { series: FuturesSeries }) {
  const rows = series.observations;
  const first = rows[0];
  const last = rows[rows.length - 1];
  const start = Date.parse(first.date);
  const span = Date.parse(last.date) - start;
  const x = (p: PositionPoint) => 48 + (Date.parse(p.date) - start) / span * 442;
  const y = (v: number) => 96 - v * 0.8;
  return <div className="position-trend">
    <div className="research-meta">{groups.map(group => <span key={group} data-group={group}>
      {label[group]} {share(last, group).toFixed(2)}%
    </span>)}</div>
    <svg role="img" aria-label={series.name + '两类机构净仓占未平仓量的比例，明细可在下方展开'} viewBox="0 0 496 205">
      {[100, 50, 0, -50, -100].map(tick => <g key={tick}>
        <text x="42" y={y(tick) + 5} textAnchor="end">{tick}%</text>
        <line x1="48" x2="490" y1={y(tick)} y2={y(tick)} stroke={tick ? 'var(--border)' : 'var(--secondary)'} />
      </g>)}
      {groups.map(group => <g key={group} data-group={group}>
        {rows.slice(1).map((row, i) => {
          const before = rows[i];
          if (series.breaks?.includes(row.date) || Date.parse(row.date) - Date.parse(before.date) > 86400000 * 10) return null;
          return <line key={row.date} x1={x(before)} x2={x(row)}
            y1={y(share(before, group))} y2={y(share(row, group))} stroke="currentColor"
            strokeDasharray={group === 'leveraged' ? '5 2' : undefined} strokeWidth="2" />;
        })}
        {rows.map(point => <circle key={point.date} cx={x(point)} cy={y(share(point, group))}
          r="2.7" fill="currentColor">
          <title>{point.date} · {label[group]} {share(point, group).toFixed(2)}%</title>
        </circle>)}
      </g>)}
      <text x="48" y="200">{first.date}</text>
      <text x="490" y="200" textAnchor="end">{last.date}</text>
    </svg>
    <details className="research-details">
      <summary>查看 {rows.length} 期持仓明细</summary>
      <DataTable caption={series.name + '各期合约张数'} labels={['报告日期', '未平仓量', '资管净仓', '杠杆净仓']}
        numericColumns={[1, 2, 3]} stickyFirst>
        {[...rows].reverse().map(point => <tr key={point.date}>
          <th scope="row">{point.date}</th>
          <td className="table-number">{volume.format(point.openInterest)}</td>
          {groups.map(group => <td className="table-number" key={group}>{volume.format(point[group])}</td>)}
        </tr>)}
      </DataTable>
    </details>
  </div>;
}

export function Positions({ series }: { series: FuturesSeries[] }) {
  const [code, choose] = useState(series[0]?.contractCode);
  const selected = series.find(item => item.contractCode === code) ?? series[0];
  if (!selected || selected.observations.length < 2) return null;
  return <Panel title="净持仓占未平仓量" action={<span className="research-tag">期货 · 不含期权</span>}>
    <div className="research-actions claude-topics">{series.map(item =>
      <button type="button" key={item.contractCode} aria-pressed={item === selected}
        className="secondary-button" onClick={() => choose(item.contractCode)}>{item.name}</button>)}</div>
    <Trend key={selected.contractCode} series={selected} />
    <PositionChanges key={selected.contractCode + selected.observations.at(-1)?.date} series={selected} />
    <p className="research-muted">实线为资管机构，虚线为杠杆资金。各品种合约规模不同，不可直接相加。
      2026 年 12 月 14 日起通常每周两个截面，间隔不等，缺期断线。切换图表仅影响本地展示。
      本页手动分析只发送下方证据表。雷达 Agent 可另查各品种公开的多空明细与历史。</p>
  </Panel>;
}

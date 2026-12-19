import { useState } from 'react';
import { UtcTime } from '../../shared/display';
import { downloadCsv } from '../downloadCsv';
import { DataTable, Panel } from '../ui';
import type { ResearchPreview } from './contract';

type History = NonNullable<ResearchPreview['realRateHistory']>;
const bp = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 3 });
const series = [
  ['nominalPct', '名义收益率', 'var(--ink)'],
  ['realPct', '实际收益率', 'var(--accent)'],
  ['compensationPct', '通胀补偿代理', 'var(--secondary)'],
] as const;

export function RealRates({ rows, fetchedAt }: { rows: History; fetchedAt: string | null }) {
  const [count, setCount] = useState(20);
  if (!rows.length) return null;
  const last = rows[rows.length - 1];
  const first = rows[Math.max(0, rows.length - count - 1)];
  const recent = rows.slice(-count - 1);
  const contiguous = recent.length === count + 1 && recent.slice(1).every(r => r.connected);
  const move = (value: number, base: number) => bp.format((value - base) * 100) + ' bp';
  const changes = series.map(([key]) => recent.map(row => (row[key] - first[key]) * 100));
  const low = Math.min(-1, Math.floor(Math.min(...changes.flat())));
  const high = Math.max(1, Math.ceil(Math.max(...changes.flat())));
  const span = Date.parse(last.sessionDate) - Date.parse(first.sessionDate);
  const x = (day: string) => 48 + 430 * (Date.parse(day) - Date.parse(first.sessionDate)) / span;
  const y = (n: number) => 14 + 145 * (high - n) / (high - low);
  const columns = ['日期', '10 年期名义收益率 (%)', '10 年期实际收益率 (%)', '通胀补偿代理 (%)'];
  return <Panel title="十年期利率变动拆分" action={<button type="button" className="button-quiet"
    onClick={() => downloadCsv('treasury-real-' + last.sessionDate, columns,
      rows.map(row => [row.sessionDate, row.nominalPct, row.realPct, row.compensationPct]), [0])}>
    导出 {rows.length} 日 CSV
  </button>}>
    <div role="group" aria-label="实际利率回看窗口" className="research-actions claude-topics">
      {[5, 20, 60, 120].map(n => <button key={n} type="button" className="secondary-button"
        onClick={() => setCount(n)} aria-pressed={n === count}>近 {n} 期</button>)}
    </div>
    <p className="research-note">共同观测 {first.sessionDate} 至 {last.sessionDate}
      {fetchedAt && <> · 名义收益率采集于 <UtcTime value={fetchedAt} /></>}</p>
    {contiguous ? <>
      <p className="research-note">名义变化 {move(last.nominalPct, first.nominalPct)} ＝
        实际变化 {move(last.realPct, first.realPct)} ＋ 通胀补偿变化 {move(last.compensationPct, first.compensationPct)}</p>
      <figure className="position-trend">
        <svg viewBox="0 0 500 216" role="img" aria-label="名义、实际及通胀补偿相对起点的累计变化，单位为基点">
          {[low, 0, high].map(n => <g key={n}>
            <line x1="46" x2="480" y1={y(n)} y2={y(n)} stroke={n ? 'var(--border)' : 'var(--secondary)'} />
            <text x="40" y={y(n) + 4} textAnchor="end">{n}</text>
          </g>)}
          {series.map(([key, label, color], index) => {
            const dash = ['', '7 3', '2 3'][index];
            return <g key={key}>
              <polyline points={recent.map((r, i) => x(r.sessionDate) + ',' + y(changes[index][i])).join(' ')}
                fill="none" stroke={color} strokeWidth="2.2" strokeDasharray={dash} />
              <line x1={48 + 140 * index} x2={80 + 140 * index} y1="203" y2="203" stroke={color} strokeWidth="2.2" strokeDasharray={dash} />
              <text x={86 + 140 * index} y="207">{label}</text>
            </g>;
          })}
          <text x="48" y="180">{first.sessionDate}</text>
          <text x="478" y="180" textAnchor="end">{last.sessionDate}</text>
        </svg>
      </figure>
    </> : <p className="research-note">所选窗口配对不足或存在缺口，暂停计算累计变化。</p>}
    <details className="research-details">
      <summary>核对 {recent.length} 日配对值</summary>
      <DataTable caption="实际利率与通胀补偿明细" labels={columns} numericColumns={[1, 2, 3]} stickyFirst>
        {[...recent].reverse().map(row => <tr key={row.sessionDate}>
          <th scope="row">{row.sessionDate}</th>
          {series.map(([key]) => <td key={key} className="table-number">{row[key].toFixed(2)}</td>)}
        </tr>)}
      </DataTable>
    </details>
    <p className="research-muted">图表以基点计，按自然日间距绘制。调节图表不改变研判输入，模型仅接收证据表列出的起止点与变化。</p>
  </Panel>;
}

import { useState } from 'react';
import { Link } from 'react-router';
import { DiscountScenario } from './DiscountScenario';
import { downloadCsv } from '../downloadCsv';
import { DataTable, Panel } from '../ui';
import type { ResearchPreview } from './contract';

type History = NonNullable<ResearchPreview['rateHistory']>;
type Day = History[number];
const tenors = [
  ['threeMonthPct', '3 个月'], ['twoYearPct', '2 年'], ['fiveYearPct', '5 年'],
  ['tenYearPct', '10 年'], ['thirtyYearPct', '30 年'],
] as const;
const pairs = [[3, 1], [3, 0], [4, 2]] as const;
const num = (v: number) => Number(v.toFixed(4));
const bp = (v: number) => (num(v) > 0 ? '+' : '') + num(v) + ' bp';
const pct = (v: number | null) => v == null ? '—' : v.toFixed(2) + '%';
function spread(row: Day, pair: typeof pairs[number]) {
  const a = row[tenors[pair[0]][0]];
  const b = row[tenors[pair[1]][0]];
  return a != null && b != null ? num(100 * (a - b)) : null;
}
const label = ([long, short]: typeof pairs[number]) => tenors[long][1] + '减 ' + tenors[short][1];

function CurveComparison({ rows }: { rows: History }) {
  const [base, select] = useState(0);
  const first = rows[base] ?? rows[0];
  const last = rows[rows.length - 1];
  const values = [first, last].map(row => tenors.map(([key]) => row[key]));
  const defined = values.flat().filter((v): v is number => v != null);
  const min = Math.floor(Math.min(...defined) * 10) / 10 - .1;
  const max = Math.ceil(Math.max(...defined) * 10) / 10 + .1;
  const x = (i: number) => 65 + 99 * i;
  const y = (v: number) => 15 + 121 * (max - v) / (max - min);
  return <details className="research-details">
    <summary>比较两日收益率曲线 · 5 个期限</summary>
    <div className="research-actions">
      <label className="research-field">曲线基准日
        <select value={base} onChange={e => select(Number(e.currentTarget.value))}>
          {rows.slice(0, -1).map((r, i) => <option key={r.sessionDate} value={i}>{r.sessionDate}</option>)}
        </select>
      </label>
      <span className="research-muted">期末 {last.sessionDate}</span>
    </div>
    <figure className="position-trend treasury-chart">
      <svg viewBox="0 0 500 175" role="img" aria-label="基准日与期末的美债收益率曲线，横轴为等距期限">
        {[max, (max + min) / 2, min].map(n => <g key={n}>
          <text x="51" y={y(n) + 4} textAnchor="end">{pct(n)}</text>
          <line x1="56" x2="474" y1={y(n)} y2={y(n)} stroke="var(--border)" />
        </g>)}
        {tenors.map(([key, name], i) => <text key={key} x={x(i)} y="164" textAnchor="middle">{name}</text>)}
        {values.map((series, j) => series.map((v, i) => {
          if (v == null) return null;
          const color = j ? 'var(--accent)' : 'var(--secondary)';
          const prior = series[i - 1];
          return <g key={i + '-' + j}>
            {prior != null && <line x1={x(i - 1)} x2={x(i)} y1={y(prior)} y2={y(v)}
              stroke={color} strokeWidth="2.25" strokeDasharray={j ? undefined : '6 4'} />}
            <circle cx={x(i)} cy={y(v)} r="3.5" fill={color}>
              <title>{j ? last.sessionDate : first.sessionDate} · {tenors[i][1]} · {pct(v)}</title>
            </circle>
          </g>;
        }))}
      </svg>
      <figcaption className="research-muted">虚线为基准日，实线为期末。各期限等距展示，仅比较两日观测。缺项不连线。</figcaption>
    </figure>
    <DataTable caption="期限收益率对照" labels={['期限', first.sessionDate, last.sessionDate, '变化']} numericColumns={[1, 2, 3]} stickyFirst>
      {tenors.map(([key, name]) => {
        const a = first[key], b = last[key];
        return <tr key={key}><th scope="row">{name}</th>
          <td className="table-number">{pct(a)}</td>
          <td className="table-number">{pct(b)}</td>
          <td className="table-number">{a != null && b != null ? bp(100 * (b - a)) : '—'}</td>
        </tr>;
      })}
    </DataTable>
  </details>;
}

export function RateHistory({ history }: { history: History }) {
  const [window, setWindow] = useState(60);
  const [selection, setSelection] = useState(0);
  if (history.length < 2) return null;
  const rows = history.slice(-window - 1);
  const first = rows[0];
  const last = rows[rows.length - 1];
  const pair = pairs[selection];
  const gaps = rows.map(row => spread(row, pair));
  const valid = gaps.filter((v): v is number => v !== null);
  const min = Math.min(0, ...valid);
  const max = Math.max(0, ...valid);
  const from = Date.parse(first.sessionDate);
  const span = Date.parse(last.sessionDate) - from;
  if (span <= 0) return null;
  const x = (row: Day) => 56 + 428 * (Date.parse(row.sessionDate) - from) / span;
  const y = (n: number) => max === min ? 85 : 20 + 138 * (max - n) / (max - min);
  const connected = (i: number) => Date.parse(rows[i].sessionDate) - Date.parse(rows[i - 1].sessionDate) <= 5 * 86400000;
  const contiguous = rows.every((_, i) => gaps[i] != null && (!i || connected(i)));
  const ending = gaps[gaps.length - 1];
  const expanded = history.some(row => row.threeMonthPct != null);
  const columns = ['观测日期', ...tenors.map(([, name]) => name + ' (%)'), ...pairs.map(p => label(p) + ' (bp)')];
  return <Panel title="美债期限利差历史" action={<Link className="text-link" to="/risk">查看持仓敏感度</Link>}>
    <div className="research-actions claude-topics" role="group" aria-label="利差回看窗口">
      {[20, 60, 120].map(count => <button type="button" key={count} aria-pressed={window === count}
        className="secondary-button" onClick={() => setWindow(count)}>近 {count} 期</button>)}
      {expanded && <label className="research-field">利差口径
        <select value={selection} onChange={event => setSelection(Number(event.currentTarget.value))}>
          {pairs.map((p, i) => <option value={i} key={i}>{label(p)}</option>)}
        </select>
      </label>}
      <button type="button" className="button-quiet" onClick={() => downloadCsv('treasury-' + last.sessionDate, columns,
        rows.map(row => [row.sessionDate, ...tenors.map(([key]) => row[key] ?? null), ...pairs.map(p => spread(row, p))]))}>
        导出 {rows.length} 日曲线
      </button>
    </div>
    <p className="research-note">{label(pair)} · {contiguous
      ? '最近 ' + (rows.length - 1) + ' 个观测间隔变化 ' + bp(valid[valid.length - 1] - valid[0])
      : '窗口含缺项或超过五天的间隔，暂停累计变化'} · 期末 {ending === null ? '—' : bp(ending)} ·
      倒挂 {valid.filter(n => n < 0).length} / {valid.length} 个观测日</p>
    {valid.length > 0 && <figure className="position-trend treasury-chart">
      <svg viewBox="0 0 500 192" role="img" aria-label={label(pair) + '美债收益率差，单位为基点，详细数据见下表'}>
        {Array.from(new Set([min, 0, max])).map(n => <g key={n}>
          <text x="47" y={y(n) + 4} textAnchor="end">{n}</text>
          <line x1="53" x2="490" y1={y(n)} y2={y(n)} stroke={n ? 'var(--border)' : 'var(--secondary)'} />
        </g>)}
        {rows.map((row, i) => {
          const value = gaps[i], prior = gaps[i - 1];
          if (value == null) return null;
          return <g key={row.sessionDate}>
            {prior != null && connected(i) &&
              <line x1={x(rows[i - 1])} x2={x(row)} y1={y(prior)} y2={y(value)} stroke="var(--accent)" strokeWidth="2" />}
            <circle cx={x(row)} cy={y(value)} r="2.25" fill={value < 0 ? 'var(--down)' : 'var(--accent)'}>
              <title>{row.sessionDate} · {bp(value)}</title>
            </circle>
          </g>;
        })}
        <text x="52" y="185">{first.sessionDate}</text>
        <text x="490" y="185" textAnchor="end">{last.sessionDate}</text>
      </svg>
    </figure>}
    {contiguous && selection === 0 && <DiscountScenario start={first} last={last} />}
    {expanded && <CurveComparison key={first.sessionDate + last.sessionDate} rows={rows} />}
    <details className="research-details">
      <summary>查看 {rows.length} 日利差明细</summary>
      <DataTable caption="美债利差与收益率" labels={['观测日期', tenors[pair[1]][1] + '期', tenors[pair[0]][1] + '期', '利差']} stickyFirst numericColumns={[1, 2, 3]}>
        {[...rows].reverse().map(row => {
          const diff = spread(row, pair);
          return <tr key={row.sessionDate}>
            <th scope="row">{row.sessionDate}</th>
            <td className="table-number">{pct(row[tenors[pair[1]][0]])}</td>
            <td className="table-number">{pct(row[tenors[pair[0]][0]])}</td>
            <td className="table-number">{diff == null ? '—' : bp(diff)}</td>
          </tr>;
        })}
      </DataTable>
    </details>
    <p className="research-muted">使用本机已有的完整观测，不补缺失日期。历史图表不会增加模型输入，点击下方证据可核对本次研判的数值。</p>
  </Panel>;
}

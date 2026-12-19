import { useState } from 'react';
import { downloadCsv } from '../downloadCsv';
import { DataTable, Panel } from '../ui';
import type { Packet, ResearchPreview } from './contract';

type History = NonNullable<ResearchPreview['reserveHistory']>;
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' });
const amount = (millions: number) => number.format(millions / 100);
const levels = ['联储总资产', '银行准备金', '财政部一般账户', '逆回购协议总额', '联储券净额', '其余负债及资本'];
const effects = [0, 2, 3, 4, 5];

function WeeklyHistory({ rows }: { rows: History }) {
  const [metric, setMetric] = useState<'reserves' | 'treasury' | 'repos'>('reserves');
  if (rows.length < 2) return null;
  const values = rows.map(row => row[metric] / 100);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const first = rows[0].asOf;
  const last = rows[rows.length - 1].asOf;
  const x = (i: number) => 79 + i * 428 / (values.length - 1);
  const y = (v: number) => low === high ? 76 : 132 - 111 * (v - low) / (high - low);
  const names = { reserves: '银行准备金', treasury: '财政部一般账户', repos: '逆回购协议总额' };
  const format = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
  return <div className="claude-comparison">
    <div className="research-actions claude-topics" role="group" aria-label="联储周度曲线">
      {(Object.keys(names) as (keyof typeof names)[]).map(key => <button type="button" key={key}
        className="secondary-button" aria-pressed={metric === key} onClick={() => setMetric(key)}>{names[key]}</button>)}
      <button className="button-quiet" type="button" onClick={() =>
        downloadCsv('h41-' + last, ['周三', ...levels.slice(0, 5).map(n => n + '（百万美元）')],
          rows.map(r => [r.asOf, r.assets, r.reserves, r.treasury, r.repos, r.notes]), [0])}>导出周度 CSV</button>
    </div>
    <figure className="position-trend">
      <figcaption>{names[metric]} · {values.length} 周 · 亿美元</figcaption>
      <svg viewBox="0 0 525 165" role="img" aria-label={names[metric] + '周三余额，最低 ' + format.format(low) + '，最高 ' + format.format(high) + ' 亿美元'}>
        {Array.from(new Set([low, high])).map(value => <g key={value}>
          <text x="70" y={y(value) + 5} textAnchor="end">{format.format(value)}</text>
          <line x1="78" x2="510" y1={y(value)} y2={y(value)} stroke="var(--border)" />
        </g>)}
        <polyline fill="none" strokeWidth="2" stroke="var(--accent)" points={values.map((v, i) => x(i) + ',' + y(v)).join(' ')} />
        {values.map((v, i) => <circle key={rows[i].asOf} cx={x(i)} cy={y(v)} r="2.3" fill="var(--accent)">
          <title>{rows[i].asOf} · {format.format(v)} 亿美元</title>
        </circle>)}
        <text x="79" y="157">{first}</text><text x="507" y="157" textAnchor="end">{last}</text>
      </svg>
    </figure>
  </div>;
}

export function Reserves({ packet, history }: { packet: Packet; history: History | null }) {
  const [weeks, select] = useState(1);
  if (packet.focus !== 'reserves' || !packet.facts.length) return null;
  const windows = [1, 4, 13].flatMap(n => {
    const facts = packet.facts.filter(f => f.start && f.basis.startsWith('H.4.1 · ' + n + ' 周变化 ·'));
    if (facts.length !== 6 || !facts.every((f, i) => f.unit === '百万美元' && f.date === facts[0].date &&
      f.start === facts[0].start && f.label === levels[i] + '变化' && Number.isSafeInteger(f.value))) return [];
    const values = facts.map(f => f.value);
    const impact = (i: number) => i === 0 ? values[i] : -values[i];
    if (effects.reduce((total, i) => total + impact(i), 0) !== values[1]) return [];
    return [{ n, facts, values, impact }];
  });
  const window = windows.find(w => w.n === weeks) ?? windows[0];
  if (!window) return <p className="research-note">无法核对准备金变化的分项合计。</p>;
  const { facts, values, impact } = window;
  const scale = Math.max(1, ...effects.map(i => Math.abs(values[i])));
  return <Panel title="银行准备金变化拆分" action={<span className="research-tag">本机复算 · 亿美元</span>}>
    <div className="research-actions claude-topics" role="group" aria-label="准备金变化窗口">
      {windows.map(({ n }) => <button type="button" className="secondary-button" key={n}
        aria-pressed={n === window.n} onClick={() => select(n)}>近 {n} 周</button>)}
    </div>
    <p className="research-note">{facts[0].start} 至 {facts[0].date} · 准备金变化合计 <strong>{amount(values[1])} 亿美元</strong></p>
    <div className="profit-contributions reserve-effects">
      {effects.map(i => <div key={i}>
        <span>{levels[i]}</span>
        <span aria-hidden="true"><i data-negative={impact(i) < 0}
          style={{ width: Math.abs(impact(i)) * 50 / scale + '%' }} /></span>
        <strong>{amount(impact(i))}</strong>
      </div>)}
    </div>
    <DataTable caption="银行准备金变动的各科目贡献" labels={['科目', '余额变化', '对准备金贡献']} numericColumns={[1, 2]} stickyFirst>
      {[...effects, 1].map(i => <tr key={i}>
        <th scope="row">{i === 1 ? '准备金合计' : levels[i]}</th>
        <td className="table-number"><a className="text-link" href={'#fact-E' + (packet.facts.indexOf(facts[i]) + 1)}>
          {amount(values[i])}</a></td>
        <td className="table-number">{amount(i === 1 ? values[i] : impact(i))}</td>
      </tr>)}
    </DataTable>
    <p className="research-muted">按会计恒等式计算。总资产增加记为正贡献，其余负债和资本增加记为负贡献。
      其余负债及资本按差额计算，可为负数，含舍入差。逆回购含多种交易对手。准备金增减不能直接解释为股票市场资金进出。</p>
    {history && <WeeklyHistory rows={history} />}
    <p className="research-meta">来源为美联储 H.4.1，经圣路易斯联储 FRED 提供。图表用亿美元，证据与 CSV 用百万美元。</p>
  </Panel>;
}

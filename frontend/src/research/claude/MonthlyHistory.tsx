import { useState } from 'react';
import { Link } from 'react-router';
import { JointMonths } from './JointMonths';
import { path } from './api';
import { DataTable, Panel } from '../ui';
import { CpiChanges } from './CpiChanges';
import type { MonthlyLevel, ResearchReview } from './contract';

const amount = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 });
const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3, signDisplay: 'exceptZero' });
const level = (n: number | null, suffix = '') => n == null ? '—' : amount.format(n) + suffix;
const delta = (n: number | null, suffix: string) => n == null ? '—' : signed.format(n) + suffix;
const month = (p: MonthlyLevel) => p.month.slice(0, 7);

function moves(from: MonthlyLevel | undefined, to: MonthlyLevel) {
  const cpi = from?.cpi != null && from.cpi > 0 && to.cpi != null ? (to.cpi / from.cpi - 1) * 100 : null;
  const jobs = from?.unemployment != null && to.unemployment != null ? to.unemployment - from.unemployment : null;
  return { cpi, jobs };
}

function Trend({ title, points, suffix }: {
  title: string; points: { label: string; value: number | null }[]; suffix: string;
}) {
  const extent = Math.max(.01, ...points.map(p => Math.abs(p.value ?? 0)));
  const step = 470 / points.length;
  return <figure className="monthly-series">
    <figcaption>{title} <strong>{delta(points.at(-1)?.value ?? null, suffix)}</strong></figcaption>
    <div className="monthly-plot">
      <div className="monthly-axis" aria-hidden="true"><span>{amount.format(extent)}</span>
        <span>0</span><span>−{amount.format(extent)}</span></div>
      <svg viewBox="0 0 470 108" preserveAspectRatio="none" role="img" aria-label={title + '，按月排列，缺少可比值标叉'}>
        <line x1="0" x2="470" y1="54" y2="54" stroke="var(--border)" />
        {points.map(({ label, value }, i) => {
          const x = step * (i + .5);
          if (value == null) return <path key={label} d={`M${x - 4},50 l8,8 m0,-8 l-8,8`} stroke="currentColor"
            strokeWidth="1.4" vectorEffect="non-scaling-stroke"><title>{label} 缺少可比值</title></path>;
          const h = Math.max(1, 43 * Math.abs(value) / extent);
          return <rect key={label} x={x - step * .34} y={value >= 0 ? 54 - h : 54} width={step * .68} height={h}
            rx="1.5" fill={value >= 0 ? 'var(--accent)' : 'var(--secondary)'}>
            <title>{label} · {delta(value, suffix)}</title>
          </rect>;
        })}
      </svg>
      <div className="monthly-range"><span>{points[0].label}</span><span>{points[points.length - 1].label}</span></div>
    </div>
  </figure>;
}

export function MonthlyHistory({ rows }: { rows: MonthlyLevel[] }) {
  const [lag, choose] = useState(1);
  if (rows.length < 2) return null;
  const offset = lag < rows.length ? lag : 1;
  const changes = rows.slice(offset).map((to, i) => ({ from: rows[i], to, ...moves(rows[i], to) }));
  const latest = changes[changes.length - 1];
  const missing = rows.filter(p => p.cpi == null || p.unemployment == null);
  return <Panel title="通胀与就业月度变化" action={<span className="research-tag">本机回看 · 季调</span>}>
    <div className="research-actions claude-topics" role="group" aria-label="选择月度变化区间">
      {[1, 3, 12].filter(n => n < rows.length).map(n => <button key={n} className="secondary-button"
        type="button" aria-pressed={n === offset} onClick={() => choose(n)}>
        {n === 1 ? '环比' : n === 3 ? '近三个月' : '同比'}
      </button>)}
    </div>
    <p className="research-note">最近窗口 {month(latest.from)} 至 {month(latest.to)} · 按月滚动，变化未经年化。</p>
    <Trend title="CPI 变化 · %" suffix="%" points={changes.map(c => ({ label: month(c.to), value: c.cpi }))} />
    <Trend title="失业率变化 · 百分点" suffix=" 个百分点" points={changes.map(c => ({ label: month(c.to), value: c.jobs }))} />
    <p className="research-muted">两图各用独立刻度。× 表示缺少起点或终点。
      {missing.length > 0 && <>有缺值的月份为 {missing.map(month).join('、')}。</>}
      同一份 FRED 数据按观测月比较，包含修订，不代表当时公布的初值。历史序列不进入研判请求。</p>
    <JointMonths rows={rows} />
    <CpiChanges key={JSON.stringify(rows)} rows={rows} />
    <details className="research-details"><summary>核对 {rows.length} 个月的水平与变化</summary>
      <DataTable caption="通胀与就业逐月对照" stickyFirst numericColumns={[1, 2, 3, 4]}
        labels={['观测月', 'CPI 指数', 'CPI 变化', '失业率', '失业率变化', '起始月']}>
        {rows.map((p, i) => {
          const from = rows[i - offset];
          const { cpi, jobs } = moves(from, p);
          return <tr key={p.month}>
            <th scope="row">{month(p)}</th>
            <td className="table-number">{level(p.cpi)}</td>
            <td className="table-number">{delta(cpi, '%')}</td>
            <td className="table-number">{level(p.unemployment, '%')}</td>
            <td className="table-number">{delta(jobs, ' 个百分点')}</td>
            <td>{from ? month(from) : '—'}</td>
          </tr>;
        }).reverse()}
      </DataTable>
    </details>
  </Panel>;
}

export function InflationCheck({ window }: { window: NonNullable<ResearchReview['nextInflation']> }) {
  const { baseline, observations, status } = window;
  const current = observations[0];
  const revised = current && (current.cpi !== baseline.cpi || current.unemployment !== baseline.unemployment);
  const progress = Math.max(0, observations.length - 1);
  const sequential = observations.map((row, i) => moves(observations[i - 1], row));
  const declines = sequential.filter(row => row.cpi !== null && row.cpi < 0).length;
  const increases = sequential.filter(row => row.jobs !== null && row.jobs > 0).length;
  return <section className="claude-followup">
    <h3>原观测月后首个三月窗口 · {progress} / 3</h3>
    <p className="research-muted">原研判以 {month(baseline)} 为基月，CPI 指数 {level(baseline.cpi)}，失业率 {level(baseline.unemployment, '%')}。
      {revised && <strong>基月数值已有修订，以下变化用本次归档中同一版本的起止值计算。</strong>}
      {status === 'missing' && '存在缺月或无法核对基期，未延长或补齐窗口。'}
      {status === 'waiting' && '等待后续月份的成对观测。'}</p>
    {status === 'complete' && progress === 3 && <p className="research-note">
      三次环比中 CPI 下降 {declines} 次，失业率上升 {increases} 次。末月与基月之差另列，月度方向不一定与累计方向一致。
    </p>}
    {current && <DataTable caption="通胀就业固定窗口复核" stickyFirst numericColumns={[1, 2, 3, 4, 5, 6]}
      labels={['观测月', 'CPI 指数', 'CPI 环比', 'CPI 较基月', '失业率', '失业率环比', '失业率较基月']}>
      {observations.map((p, i) => {
        const { cpi, jobs } = moves(current, p);
        return <tr key={p.month}><th scope="row">{month(p)}</th>
          <td className="table-number">{level(p.cpi)}</td>
          <td className="table-number">{delta(sequential[i].cpi, '%')}</td>
          <td className="table-number">{i ? delta(cpi, '%') : '基月'}</td>
          <td className="table-number">{level(p.unemployment, '%')}</td>
          <td className="table-number">{delta(sequential[i].jobs, ' 个百分点')}</td>
          <td className="table-number">{i ? delta(jobs, ' 个百分点') : '基月'}</td>
        </tr>;
      })}
    </DataTable>}
    {current && <Link className="text-link" to={path + '?focus=inflation#joint-months'}>
      用最新归档核查环比和近三个月方向</Link>}
  </section>;
}

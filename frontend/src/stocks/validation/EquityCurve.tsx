import { useState } from 'react';
import type { Study } from './model';
import { delta, pct } from './model';

const keys = ['candidate', 'original', 'candidateLong', 'spy'] as const;
const names = ['实验模型', '原规则', '同股同日全多', 'SPY 同窗'];
const tones = ['var(--accent-ink)', 'var(--muted)', 'var(--up)', 'var(--line-blue)'];

export function ReturnChart({ dates, series, labels, colors, omitted = [], prices = false }: {
  dates: string[]; series: number[][]; labels: string[]; colors: string[]; omitted?: number[];
  prices?: boolean;
}) {
  const [cursor, setCursor] = useState(dates.length - 1);
  const floor = Math.floor(Math.min(...series.flat()) / 10) * 10;
  const top = Math.max(floor + 10, Math.ceil(Math.max(...series.flat()) / 10) * 10);
  const x = (i: number) => 1000 * i / (dates.length - 1);
  const y = (n: number) => 8 + 210 * (top - n) / (top - floor);
  return <div>
    <div className="oos-chart-readout" aria-live="polite">
      <b>{dates[cursor]}{omitted.includes(cursor) && ' · 缺价跳过'}</b>
      {labels.map((name, i) => <span key={name} style={{ color: colors[i] }}>{name} {delta(series[i][cursor], '%', 1)}</span>)}
    </div>
    <div className="oos-plot">
      <span>{pct(top, 0)}</span><span>{pct(floor, 0)}</span>
      <svg viewBox="0 0 1000 226" preserveAspectRatio="none" role="img"
        aria-label={(prices ? '相对首日收盘的价格涨跌 · ' : '按到期日复利的累计回报 · ') + labels.join('、')}
        onPointerMove={event => {
          const rect = event.currentTarget.getBoundingClientRect();
          setCursor(Math.round(Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)) * (dates.length - 1)));
        }}>
        {[top, 0, floor].map((n, i) => <line key={i} y1={y(n)} y2={y(n)} x2="1000" stroke="var(--rule)" strokeDasharray={n ? '4 7' : undefined} />)}
        {omitted.map(i => <rect key={i} x={x(i - 1)} width={x(1)} height="226" fill="var(--warn)" opacity=".15" />)}
        {series.map((row, j) => <polyline key={j} fill="none" stroke={colors[j]} strokeWidth={j === 0 ? 2.8 : 1.6}
          strokeDasharray={j === 1 ? '6 4' : j === 4 ? '2 3' : undefined} vectorEffect="non-scaling-stroke"
          points={row.map((n, i) => x(i) + ',' + y(n)).join(' ')} />)}
        <line x1={x(cursor)} x2={x(cursor)} y2="226" stroke="var(--secondary)" strokeDasharray="3 3" />
      </svg>
    </div>
    <input type="range" aria-label={prices ? '查看历史收盘日' : '查看组合到期日'} aria-valuetext={dates[cursor]} min={0} max={dates.length - 1}
      value={cursor} onChange={e => setCursor(Number(e.target.value))} />
    <div className="oos-axis"><span>{dates[0]}</span><span>{dates.at(-1)}</span></div>
  </div>;
}

export function EquityCurve({ study }: { study: Study }) {
  const { portfolio: gains, costs, curve } = study;
  const dates = [gains.first, ...curve.dates];
  const series = curve.values.map(values => [0, ...values]);
  return <section className="oos-card" aria-label="扣费后组合回报">
    <div className="oos-title">
      <h2>扣费后能否跑赢 SPY</h2>
      <span>{gains.first} 至 {gains.last} · 累计回报</span>
    </div>
    <div className="oos-returns">
      <ReturnChart dates={dates} series={series} labels={names} colors={tones} />
      <table>
        <caption className="sr-only">全期组合对照</caption>
        <thead><tr><th>组合</th><th>累计回报</th><th>期末回撤低点</th></tr></thead>
        <tbody>
          {([...keys, 'universe'] as const).map((key, i) =>
            <tr key={key}><th scope="row" style={{ color: tones[i] }}>{names[i] ?? '全池等权'}</th>
              <td>{delta(gains[key].netPct, '%')}</td><td>{pct(gains[key].drawdownPct, 2)}</td></tr>)}
          <tr><th scope="row">SPY 连续持有</th><td>{delta(gains.buyHoldPct, '%')}</td><td>—</td></tr>
        </tbody>
      </table>
    </div>
    <p>每期按有方向的股票等权多空，总名义本金 100%，空仓回报计零。每轮买卖合计 {pct(costs.roundTripPct, 2)}，借券年费假设 {pct(costs.borrowYearPct)}，
      股息多头收、空头付。SPY 连续持有仅开平一次。回撤只按期末净值计算，未检验实际可借性、税费或盘中风险。</p>
  </section>;
}

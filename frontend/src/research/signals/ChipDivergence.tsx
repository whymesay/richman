import { useState } from 'react';
import { UtcTime } from '../../shared/display';
import type { ChipRates } from './contract';
import type { Packet } from '../claude/contract';

const show = (n: number) => (n > 0 ? '+' : '') + n.toFixed(2);

export function ChipDivergence({ packet }: { packet: Packet }) {
  const [selected, select] = useState(20);
  if (packet.focus !== 'chipDivergence' || packet.facts.length !== 38) return null;
  const facts = packet.facts;
  const windows = [...facts.slice(10, 30).reverse(), facts[2]];
  const extent = Math.max(1, ...windows.map(w => Math.abs(w.value)));
  const focus = windows[selected];
  return <section className="signal-market chip-divergence">
    <h3>半导体相对强弱 · 截至 {facts[0].date}</h3>
    <table>
      <thead><tr><th scope="col">区间</th><th scope="col">半导体</th><th scope="col">纳指 100</th><th scope="col">差值</th></tr></thead>
      <tbody>{[1, 0, 2].map(i => <tr key={i}>
        <th scope="row">{[5, 1, 20][i]} 个交易日</th>
        <td>{show(facts[i * 3].value)}%</td><td>{show(facts[i * 3 + 1].value)}%</td>
        <td>{show(facts[i * 3 + 2].value)}</td>
      </tr>)}</tbody>
    </table>
    <p>每柱为 5 个交易日的涨跌差，单位为百分点。向上为半导体领先，向下为落后。选择柱形可查日期。</p>
    <div className="chip-gaps" role="group" aria-label="不重叠的五日窗口">
      {windows.map((row, i) => <button key={row.date} type="button" aria-pressed={selected === i}
        aria-label={row.start + ' 至 ' + row.date + ' 相差 ' + show(row.value) + ' 个百分点'}
        onClick={() => select(i)}>
        <i style={{ height: Math.max(1, 45 * Math.abs(row.value) / extent) + '%',
          [row.value > 0 ? 'bottom' : 'top']: '50%' }} />
      </button>)}
    </div>
    <div className="signal-split"><span>此前 20 期</span><span>本期</span></div>
    <p aria-live="polite">{focus.start} → {focus.date}　<b>{show(focus.value)} 个百分点</b></p>
    <details>
      <summary>为什么进入观察？</summary>
      <p>5 日与 20 日差值同向，5 日绝对差达到 2 个百分点，且高于或低于此前 20 期中至少 15 期。最近 1 日反向，绝对差至少 1 个百分点。</p>
      <p>这是探索性筛选。指数成分有重叠，样本排名不代表胜率。原始收盘点位与涨跌差保存在本次证据中。</p>
    </details>
  </section>;
}


export function MatchedRates({ rates, deadline }: { rates: ChipRates; deadline?: string }) {
  return <section className="signal-market">
    <div className="signal-split"><h3>同一窗口 · 十年期实际收益率</h3><span>本机补充核查</span></div>
    <p>对照首次预警的市场数据，单独核对收益率变化。归档模型报告只保留当时引用的指标。</p>
    <table>
      <thead><tr><th scope="col">区间</th><th scope="col">起点</th><th scope="col">终点</th><th scope="col">变化</th></tr></thead>
      <tbody>{[rates.previous, rates.week].map((p, i) =>
        <tr key={p.day}>
          <th scope="row">{i === 0 ? '1 个交易日' : '5 个交易日'}<small>{p.day.slice(5)} → {rates.end.day.slice(5)}</small></th>
          <td>{p.real.toFixed(2)}%</td><td>{rates.end.real.toFixed(2)}%</td>
          <td><b>{show(i ? rates.weekBp : rates.dayBp)} bp</b></td>
        </tr>)}</tbody>
    </table>
    <p>{rates.dayBp * rates.weekBp < 0 && '单日和五日利率变化方向相反。'}
      按原观察日 {rates.end.day} 起算，{rates.due} 核对利率是否上行、半导体是否相对落后。
      {deadline && deadline !== rates.due && '下方市场对照使用首次预警后的收盘价，五日终点为 ' + deadline + '。'}</p>
    <div className="signal-meta">
      <a className="signal-source" href="https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_real_yield_curve"
        target="_blank" rel="noreferrer">美国财政部 · TIPS ↗</a>
      <span>归档 <UtcTime value={rates.capturedAt} /></span>
    </div>
  </section>;
}

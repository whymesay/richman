import { useState } from 'react';
import type { Packet } from './contract';
import './ticDivergence.css';

const amount = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' });
const signed = (n: number) => amount.format(n / 100);
const period = (day: string) => day.slice(0, 4) + ' Q' + Number(day.slice(5, 7)) / 3;

export function TicDivergence({ packet }: { packet: Packet }) {
  const [bonds, setBonds] = useState(false);
  if (packet.focus !== 'ticDivergence' || packet.facts.length !== 36) return null;
  const facts = packet.facts;
  const offset = bonds ? 3 : 0;
  const groups = ['境外合计', '官方机构', '其余差额'];
  const months = Array.from({ length: 6 }, (_, i) => {
    const total = facts[12 + i * 4 + (bonds ? 2 : 0)];
    const official = facts[13 + i * 4 + (bonds ? 2 : 0)];
    return { date: total.date, total: total.value, official: official.value, rest: total.value - official.value };
  });
  const max = Math.max(1, ...months.map(m => Math.abs(m.rest)));
  return <section className="tic-split" aria-label="境外部门交易拆分">
    <div className="tic-split-head">
      <strong>境外部门净买入 · 亿美元</strong>
      <div>{['美国股票', '中长期国债'].map((title, i) =>
        <button type="button" key={title} aria-pressed={bonds === Boolean(i)}
          onClick={() => setBonds(Boolean(i))}>{title}</button>)}</div>
    </div>
    <table>
      <thead><tr><th scope="col">自然季</th><th scope="col">{period(facts[6].date)}</th>
        <th scope="col">{period(facts[0].date)}</th><th scope="col">环比变化</th></tr></thead>
      <tbody>{groups.map((name, i) => {
        const old = facts[6 + offset + i].value;
        const value = facts[offset + i].value;
        return <tr key={name}><th scope="row">{name}</th><td>{signed(old)}</td>
          <td>{signed(value)}</td><td>{signed(value - old)}</td></tr>;
      })}</tbody>
    </table>
    <p>扣除官方机构后的每月净交易 · 左卖右买</p>
    <ol>{months.map(m => {
      const size = 50 * Math.abs(m.rest) / max;
      return <li key={m.date}>
        <span>{m.date.slice(0, 7)}</span>
        <span className="tic-net" aria-hidden="true">
          <i style={{ width: size + '%', left: (m.rest < 0 ? 50 - size : 50) + '%',
            backgroundColor: m.rest < 0 ? 'var(--down)' : 'var(--up)' }} />
        </span>
        <b>{signed(m.rest)}</b>
      </li>;
    })}</ol>
    <details>
      <summary>核对六个月合计和官方机构交易</summary>
      <table>
        <thead><tr><th scope="col">月份</th>{groups.map(g => <th key={g} scope="col">{g}</th>)}</tr></thead>
        <tbody>{months.map(m => <tr key={m.date}><th scope="row">{m.date.slice(0, 7)}</th>
          <td>{signed(m.total)}</td><td>{signed(m.official)}</td><td>{signed(m.rest)}</td></tr>)}</tbody>
      </table>
    </details>
    <small>其余差额为境外合计减官方机构。正数表示净买入，负数表示净卖出。金额不含估值变动，无法追踪同一笔资金的去向。</small>
  </section>;
}

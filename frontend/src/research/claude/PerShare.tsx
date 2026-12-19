import { useState } from 'react';
import { Link } from 'react-router';
import { DataTable, Panel } from '../ui';
import { statementPath } from './api';
import type { Packet } from './contract';

const operands = ['净利润', '基本加权平均股数', '稀释加权平均股数', '基本每股收益', '稀释每股收益'];
const effects = ['净利润影响', '稀释股数影响', '剩余差额', '稀释每股收益同比增减'];
const units = ['百万美元', '股', '股', '美元/股', '美元/股'];
const signed = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 4, maximumFractionDigits: 4, signDisplay: 'exceptZero' });
const growth = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' });

function companies(packet: Packet) {
  const rows = packet.facts.map((fact, i) => ({ ...fact, ref: 'E' + (i + 1) }));
  return Array.from(new Set(rows.map(row => row.label.split(' · ')[0]))).flatMap(symbol => {
    const data = rows.filter(row => row.label.startsWith(symbol + ' · '));
    const labels = [...operands, ...operands, ...effects];
    if (data.length !== labels.length || data.some((f, i) => f.label !== symbol + ' · ' + labels[i])) return [];
    const [income, count, residual, delta] = data.slice(10).map(row => row.value);
    if (data.slice(0, 10).some(row => row.value <= 0) ||
        Math.abs(income + count + residual - delta) > 1e-7 ||
        Math.abs(data[4].value - data[9].value - delta) > 1e-7) return [];
    return [{ symbol, data }];
  });
}

function evidence(ref: string, amount: string) {
  return <a className="text-link" href={'#fact-' + ref} aria-label={amount + ' · 证据 ' + ref}>{amount}</a>;
}

function format(value: number, i: number) {
  if (i >= 3) return value.toFixed(2);
  return (i === 0 ? value / 1e6 : value).toLocaleString('zh-CN');
}

export function PerShare({ packet }: { packet: Packet }) {
  const [symbol, setSymbol] = useState('');
  if (packet.focus !== 'perShare') return null;
  const rows = companies(packet);
  const chosen = rows.find(row => row.symbol === symbol) ?? rows[0];
  if (!chosen) return null;
  const { data } = chosen;
  return <Panel title="稀释每股收益同比变化" action={<span className="research-tag">单季 · 美元/股</span>}>
    <DataTable caption="各公司稀释每股收益同比变化" stickyFirst numericColumns={[2, 3, 4, 5]}
      labels={['公司', '本期末', '净利润影响', '稀释股数影响', '剩余差额', '同比增减']}>
      {rows.map(row => <tr key={row.symbol}>
        <th scope="row"><Link className="text-link" to={statementPath('XNAS:' + row.symbol)}>{row.symbol}</Link></th>
        <td>{row.data[0].date}</td>
        {row.data.slice(10).map(f => <td className="table-number" key={f.ref}>{evidence(f.ref, signed.format(f.value))}</td>)}
      </tr>)}
    </DataTable>
    <section className="claude-comparison">
      <div className="research-actions claude-topics" role="group" aria-label="选择每股收益明细">
        {rows.map(row => <button key={row.symbol} className="secondary-button" type="button"
          aria-pressed={row === chosen} onClick={() => setSymbol(row.symbol)}>{row.symbol}</button>)}
      </div>
      <h3>{chosen.symbol} · {data[5].date} 与 {data[0].date} 两个单季</h3>
      <DataTable caption={chosen.symbol + ' 每股收益与加权平均股数'} stickyFirst numericColumns={[1, 2, 3]}
        labels={['项目', '上年同期', '本期', '同比']}>
        {operands.map((name, i) => <tr key={name}>
          <th scope="row">{name}（{units[i]}）</th>
          <td className="table-number">{evidence(data[i + 5].ref, format(data[i + 5].value, i))}</td>
          <td className="table-number">{evidence(data[i].ref, format(data[i].value, i))}</td>
          <td className="table-number">{growth.format((data[i].value / data[i + 5].value - 1) * 100)}%</td>
        </tr>)}
      </DataTable>
      <p className="research-muted">加权平均股数与期末股数口径不同。稀释股数减少也可能受股权激励等因素影响，无法单凭本表判断回购规模。</p>
      <details className="research-details"><summary>核对每股收益公式与精度</summary>
        <p>先按上年同期稀释股数计算净利润增减对每股收益的影响，再将本期净利润分别除以两期稀释股数，取本期与上年同期之差。</p>
        <p>两项影响保留四位小数。公告稀释每股收益的同比增减扣除这两项后列作剩余差额，其中可能包含公告舍入影响。
          各家公司财季不同，切换明细不会缩小研判范围。</p>
      </details>
    </section>
  </Panel>;
}

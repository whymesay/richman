import { useState } from 'react';
import { Link } from 'react-router';
import { DataTable, Panel } from '../ui';
import { statementPath } from './api';
import type { Packet } from './contract';

const money = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' });
const names = ['收入规模贡献', '毛利率贡献', '费用率贡献'];
const million = (n: number) => signed.format(n / 1e6);

function companies(packet: Packet) {
  const blocks = new Map<string, { ref: string; label: string; date: string; value: number }[]>();
  packet.facts.forEach((fact, index) => {
    const [symbol, label] = fact.label.split(' · ');
    const block = blocks.get(symbol) ?? [];
    block.push({ ref: 'E' + (index + 1), label, date: fact.date, value: fact.value });
    blocks.set(symbol, block);
  });
  return Array.from(blocks.entries()).flatMap(([symbol, block]) => {
    if (block.length !== 10 || names.some((name, i) => block[i + 6].label !== name)) return [];
    const [rev0, gross0, op0, rev1, gross1, op1] = block.map(f => f.value);
    if (rev0 <= 0 || rev1 <= 0) return [];
    const comparisons = [
      ['营业收入', rev0, rev1, signed.format((rev1 / rev0 - 1) * 100) + '%'],
      ['毛利润', gross0, gross1, signed.format((gross1 / rev1 - gross0 / rev0) * 100) + ' pp'],
      ['营业利润', op0, op1, signed.format((op1 / rev1 - op0 / rev0) * 100) + ' pp'],
    ] as const;
    return [{ symbol, block, comparisons, effects: block.slice(6, 9), total: block[9] }];
  });
}

export function ProfitBridge({ packet }: { packet: Packet }) {
  const [symbol, setSymbol] = useState('');
  if (packet.focus !== 'profitBridge') return null;
  const rows = companies(packet);
  const chosen = rows.find(row => row.symbol === symbol) ?? rows[0];
  if (!chosen) return null;
  const { block, comparisons, effects, total } = chosen;
  const extent = Math.max(1, ...effects.map(item => Math.abs(item.value)));
  const link = (ref: string, text: string) => <a href={'#fact-' + ref} className="text-link" aria-label={text + ' · 证据 ' + ref}>{text}</a>;
  return <Panel title="营业利润同比变化" action={<span className="research-tag">本地计算 · 百万美元</span>}>
    <DataTable caption="各公司营业利润单季同比变化" stickyFirst numericColumns={[2, 3, 4, 5]}
      labels={['公司', '本期末', '收入规模', '毛利率', '费用率', '营业利润增减']}>
      {rows.map(row => <tr key={row.symbol}>
        <th scope="row"><Link className="text-link" to={statementPath('XNAS:' + row.symbol)}>{row.symbol}</Link></th>
        <td>{row.total.date}</td>
        {[...row.effects, row.total].map(item => <td className="table-number" key={item.ref}>{link(item.ref, million(item.value))}</td>)}
      </tr>)}
    </DataTable>
    <section className="claude-comparison">
      <div className="research-actions claude-topics" role="group" aria-label="选择分解明细">
        {rows.map(row => <button key={row.symbol} className="secondary-button" type="button"
          aria-pressed={row === chosen} onClick={() => setSymbol(row.symbol)}>{row.symbol}</button>)}
      </div>
      <h3>{chosen.symbol} · {block[0].date} 与 {total.date} 两个单季</h3>
      <div className="profit-contributions">
        {effects.map(item => <div key={item.ref}>
          <span>{item.label}</span>
          <span aria-hidden="true"><i data-negative={item.value < 0}
            style={{ width: Math.abs(item.value) * 50 / extent + '%' }} /></span>
          <strong>{link(item.ref, million(item.value))}</strong>
        </div>)}
      </div>
      <p className="research-muted">正值增加营业利润，负值减少营业利润。条形按此公司最大绝对贡献缩放。</p>
      <DataTable caption={chosen.symbol + ' 单季分解原始金额'} labels={['项目', '上年同期', '本期', '收入增幅 / 利润率变化']}
        stickyFirst numericColumns={[1, 2, 3]}>
        {comparisons.map(([name, before, after, delta], i) => <tr key={name}>
          <th scope="row">{name}</th>
          <td className="table-number">{link(block[i].ref, money.format(before / 1e6))}</td>
          <td className="table-number">{link(block[i + 3].ref, money.format(after / 1e6))}</td>
          <td className="table-number">{delta}</td>
        </tr>)}
      </DataTable>
      <details className="research-details"><summary>核对分解公式</summary>
        <p>收入规模贡献 ＝ 收入增减 × 上年同期营业利润率。毛利率贡献 ＝ 本期收入 × 毛利率变化。
          费用率贡献 ＝ 本期收入 ×（上年同期费用率 − 本期费用率）。费用率为毛利润减营业利润后除以营业收入。</p>
        <p>三项之和等于营业利润增减。前两项取整至美元，尾差计入费用率贡献。pp 表示百分点。
          计算顺序影响贡献分配，分解只说明报表之间的算术关系。</p>
      </details>
      <p className="research-muted">标的切换只改变本地明细。各家公司使用自己的财季，研判覆盖下方所有证据。</p>
    </section>
  </Panel>;
}

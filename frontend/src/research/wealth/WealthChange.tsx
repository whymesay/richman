import { useState } from 'react';
import { ArrowRight, CalendarDays } from 'lucide-react';
import { formatNumber, Panel } from '../ui';
import type { WealthOverview, WealthTotals } from './contract';

interface Valuation extends WealthTotals { id: string; label: string }

function delta(current: number, previous: number) {
  return (Math.round(current * 100) - Math.round(previous * 100)) / 100;
}

function difference(amount: number) {
  return <b className="research-delta" data-direction={amount ? amount > 0 ? 'up' : 'down' : undefined}>
    {amount > 0 ? '+' : amount < 0 ? '−' : ''}{formatNumber(Math.abs(amount))}
  </b>;
}

function Compare({ values, currency }: { values: Valuation[]; currency: string }) {
  const [from, setFrom] = useState<string>();
  const [to, setTo] = useState<string>();
  const end = values.slice(1).find(item => item.id === to) ?? values.at(-1)!;
  const endIndex = values.indexOf(end);
  const sameDay = end.id === 'current' && values[endIndex - 1]?.label === new Date().toISOString().slice(0, 10);
  const start = values.slice(0, endIndex).find(item => item.id === from)
    ?? values[Math.max(0, endIndex - (sameDay ? 2 : 1))];
  const net = delta(end.netWorth, start.netWorth);
  const assets = delta(end.assets, start.assets);
  const debt = delta(start.liabilities, end.liabilities);
  const options = (item: Valuation) => <option key={item.id} value={item.id}>{item.label}</option>;
  return <Panel title="净资产变动" action={<span className="finance-meta">{currency}</span>}>
    <div className="wealth-change">
      <div className="wealth-period" role="group" aria-label="选择对比日期">
        <select className="field-control" aria-label="对比起点" value={start.id} onChange={e => setFrom(e.currentTarget.value)}>
          {values.slice(0, endIndex).map(options)}
        </select>
        <ArrowRight size={15} aria-hidden="true" />
        <select className="field-control" aria-label="对比终点" value={end.id} onChange={e => setTo(e.currentTarget.value)}>
          {values.slice(1).map(options)}
        </select>
      </div>
      <div role="group" aria-label="净资产变动明细" aria-live="polite">
        <div className="wealth-move">
          <span><CalendarDays size={15} aria-hidden="true" />期初净资产</span><strong>{formatNumber(start.netWorth)}</strong>
        </div>
        <div className="wealth-move">
          <span>{assets === 0 ? '资产不变' : assets > 0 ? '资产增加' : '资产减少'}</span>{difference(assets)}
        </div>
        <div className="wealth-move">
          <span>{debt === 0 ? '负债不变' : debt > 0 ? '负债减少' : '负债增加'}</span>{difference(debt)}
        </div>
        <div className="wealth-move">
          <span>期末净资产</span><strong>{formatNumber(end.netWorth)}</strong>
        </div>
        <div className="wealth-move wealth-net-move">
          <span>净变动</span>{difference(net)}
        </div>
      </div>
      <p className="research-muted">负债增加会减少净资产。变动含出入金和汇率影响，不能当作投资收益。</p>
    </div>
  </Panel>;
}

export function WealthChange({ data }: { data: WealthOverview }) {
  const { history, current } = data;
  const values: Valuation[] = history.map(row => ({ ...row, label: row.recordedAt.slice(0, 10) }));
  if (current.totals) values.push({ ...current.totals, id: 'current', label: '当前估值' });
  if (values.length < 2) return null;
  return <Compare key={current.currency} values={values} currency={current.currency} />;
}

import { useState } from 'react';
import { ArrowDownLeft, ArrowUpRight, ChevronRight, Target } from 'lucide-react';
import { Link } from 'react-router';
import { FixtureBadge } from '../../shared/display';
import { AmountPrivacy } from '../AmountPrivacy';
import { Panel, formatNumber, ratio } from '../ui';
import { netCashflow } from './contract';
import type { CashflowOverview, MonthSummary } from './contract';

const mask = '••••••';

export function FlowSummary({ data, hidden, editBudget }: {
  data: CashflowOverview; hidden: boolean; editBudget: () => void;
}) {
  const { income, expenses, count, budget } = data.months.at(-1)!;
  const net = netCashflow(data.months.at(-1)!);
  const portion = budget ? expenses / budget : 0;
  const over = budget !== null && expenses > budget;
  const amount = (value: number) => hidden ? mask : count ? formatNumber(value) : '—';
  return <section className="research-panel flow-summary" aria-label="本月收支">
    <header>
      <div className="heading-line"><h2>月结余 · {data.currency}</h2><AmountPrivacy scope="收支" />
        {data.demo && <FixtureBadge />}
      </div>
      <Link className="text-link" to="/wealth">净资产<ChevronRight size={15} aria-hidden="true" /></Link>
    </header>
    <div className="flow-figure">
      <strong>{amount(net)}</strong>
      {!hidden && income > 0 && <span>结余率 {ratio(net / income)}</span>}
    </div>
    <dl className="flow-values">
      <div><dt><ArrowDownLeft size={15} aria-hidden="true" />月收入</dt><dd>{amount(income)}</dd></div>
      <div><dt><ArrowUpRight size={15} aria-hidden="true" />月支出</dt><dd>{amount(expenses)}</dd></div>
    </dl>
    <div className="flow-budget" data-over={!hidden && over}>
      <div className="flow-between">
        <span><Target size={15} aria-hidden="true" />支出预算
          {hidden ? '' : budget && <b>{formatNumber(budget)}</b>}</span>
        {!hidden && <button type="button" className="text-link" onClick={editBudget}>{budget ? '调整预算' : '设置预算'}</button>}
      </div>
      {hidden ? <p>预算和收支明细已隐藏。</p> : budget ? <>
        <div className="flow-track" aria-hidden="true"><i style={{ width: `${Math.min(portion * 100, 100)}%` }} /></div>
        <div className="flow-between flow-remaining">
          <span>{over ? '已超出' : '还可用'} <b>{formatNumber(Math.abs(budget - expenses))}</b></span>
          <span>已用 {ratio(portion)}</span>
        </div>
      </> : <p>为本月设定支出上限，随时核对还剩多少。</p>}
    </div>
  </section>;
}

function PeriodBars({ items, choose }: { items: MonthSummary[]; choose: (month: string) => void }) {
  const [active, setActive] = useState<string>();
  const latest = items.at(-1)!;
  const selected = items.find(item => item.month === active) ?? latest;
  const max = Math.max(1, ...items.flatMap(item => [item.income, item.expenses]));
  function height(amount: number) {
    return { height: amount ? `max(3px, ${amount / max * 100}%)` : 0 };
  }
  return <div className="flow-bars" onPointerLeave={() => setActive(undefined)}>
    <div className="flow-bar-values">
      <time dateTime={selected.month}>{selected.month}</time>
      {selected.count ? <>
        <span><i />收入 <b>{formatNumber(selected.income)}</b></span>
        <span><i />支出 <b>{formatNumber(selected.expenses)}</b></span>
      </> : <span>暂无记录</span>}
    </div>
    <div className="flow-bar-canvas" style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
      {items.map(item => <button type="button" key={item.month}
        aria-label={item.count ? `查看 ${item.month}，收入 ${formatNumber(item.income)}，支出 ${formatNumber(item.expenses)}` : `查看 ${item.month}，暂无记录`}
        aria-current={item.month === latest.month ? 'date' : undefined}
        data-active={item === selected} onPointerEnter={() => setActive(item.month)} onFocus={() => setActive(item.month)}
        onBlur={() => setActive(undefined)} onClick={() => choose(item.month)}>
        <span className="flow-columns" aria-hidden="true">
          {item.count ? <><i style={height(item.income)} /><i style={height(item.expenses)} /></> : <span>—</span>}
        </span>
        <span className="flow-month-label">{Number(item.month.slice(5))} 月</span>
      </button>)}
    </div>
  </div>;
}

export function CashflowTrend({ data, choose }: { data: CashflowOverview; choose: (month: string) => void }) {
  return <div className="flow-trend">
    <Panel title="收支趋势" action={<span className="finance-meta">近六个月 · {data.currency}</span>}>
      <PeriodBars key={data.month + data.currency} items={data.months} choose={choose} />
    </Panel>
  </div>;
}

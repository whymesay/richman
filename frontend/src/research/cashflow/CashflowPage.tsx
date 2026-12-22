import { useEffect, useState } from 'react';
import {
  CalendarDays, ChevronLeft, ChevronRight, FileSpreadsheet, Pencil, Plus, ReceiptText, Trash2, X,
} from 'lucide-react';
import { useLoaderData, useNavigation, useRevalidator, useSearchParams } from 'react-router';
import { PageHeading } from '../../shared/page-heading';
import { remember } from '../../shared/preferences';
import { RefreshNotice, usePageRefresh } from '../../shared/pageRefresh';
import { useHiddenAmounts } from '../AmountPrivacy';
import { Feedback, Panel, formatNumber, ratio } from '../ui';
import { CurrencyOptions } from '../wealth/BalanceEditor';
import type { Currency } from '../wealth/contract';
import type { loadCashflow } from './api';
import { currencyKey, localDay, readCashflow } from './api';
import { labels, expenseLabels } from './contract';
import type { CashflowEntry, Category } from './contract';
import { CashflowEditor, icons } from './Editor';
import type { EditorRequest } from './Editor';
import { CashflowTrend, FlowSummary } from './Overview';
import { CashflowTransfer } from './Transfer';
import '../wealth/wealth.css';
import './cashflow.css';

function changeMonth(month: string, delta: 1 | -1) {
  const [year, number] = month.split('-').map(Number);
  const next = year * 12 + number - 1 + delta;
  return `${String(Math.floor(next / 12)).padStart(4, '0')}-${String(next % 12 + 1).padStart(2, '0')}`;
}

function MonthPicker({ value, onChange, busy }: { value: string; onChange: (value: string) => void; busy: boolean }) {
  const current = localDay().slice(0, 7);
  return <div className="flow-month-picker" role="group" aria-label="切换月份">
    <button type="button" aria-label="上个月" disabled={busy || value === '0001-01'} onClick={() => onChange(changeMonth(value, -1))}>
      <ChevronLeft size={16} aria-hidden="true" /></button>
    <label>
      <CalendarDays size={15} aria-hidden="true" />
      <span>{value.slice(0, 4)} 年 {Number(value.slice(5))} 月</span>
      <input type="month" aria-label="记账月份" value={value} min="0001-01" max={current} disabled={busy}
        onChange={event => {
          const month = event.target.value;
          if (/^\d{4}-(0[1-9]|1[0-2])$/.test(month) && month >= '0001-01' && month <= current) onChange(month);
        }} />
    </label>
    <button type="button" aria-label="下个月" disabled={busy || value >= current} onClick={() => onChange(changeMonth(value, 1))}>
      <ChevronRight size={16} aria-hidden="true" /></button>
    {value !== current && <button type="button" className="flow-this-month" disabled={busy} onClick={() => onChange(current)}>本月</button>}
  </div>;
}

const filters = { all: '全部', expense: '支出', income: '收入' };
type Filter = keyof typeof filters;

function CategoryBreakdown({ entries, active, pick }: {
  entries: CashflowEntry[]; active?: Category; pick: (key: Category) => void;
}) {
  const totals = new Map<Category, number>();
  let total = 0;
  for (const entry of entries) {
    if (entry.kind !== 'expense') continue;
    const cents = Math.round(entry.amount * 100);
    totals.set(entry.category, (totals.get(entry.category) ?? 0) + cents);
    total += cents;
  }
  return <Panel title="支出构成" action={<span className="flow-meta">{totals.size} 个分类</span>}>
    {total ? <div className="flow-breakdown">
      {Array.from(totals).sort((a, b) => b[1] - a[1]).map(([key, cents]) => {
        const Icon = icons[key];
        return <button key={key} type="button" aria-pressed={key === active} aria-label={`筛选${labels[key]}支出`}
          onClick={() => pick(key)} data-category={key}>
          <span className="flow-symbol"><Icon size={17} aria-hidden="true" /></span>
          <span className="flow-category">
            <span>{labels[key]}</span><strong>{formatNumber(cents / 100)}</strong><small>{ratio(cents / total)}</small>
            <span className="flow-track"><i style={{ width: `${cents / total * 100}%` }} /></span>
          </span>
        </button>;
      })}
    </div> : <p className="research-note">记下支出后，可查看每类开销的金额与占比。</p>}
  </Panel>;
}

function Entries({ rows, edit }: { rows: CashflowEntry[]; edit: (request: EditorRequest) => void }) {
  const [limit, setLimit] = useState(12);
  return <>
    <ul className="flow-entries">
      {rows.slice(0, limit).map(row => {
        const Icon = icons[row.category];
        const name = row.note || labels[row.category];
        return <li key={row.id} data-kind={row.kind} data-category={row.category}>
          <span className="flow-symbol"><Icon size={17} aria-hidden="true" /></span>
          <button type="button" className="flow-description" aria-label={`编辑 ${name}`}
            onClick={() => edit({ mode: 'record', entry: row })}>
            <span>{name}</span>
            <small><time dateTime={row.day}>{row.day.slice(5).replace('-', '/')}</time>
              {row.note && ` · ${labels[row.category]}`}</small>
          </button>
          <strong>{row.kind === 'income' ? '+' : '−'}{formatNumber(row.amount)}</strong>
          <div>
            <button className="icon-control flow-edit" type="button" aria-label={`修改 ${name} 的记录`}
              onClick={() => edit({ mode: 'record', entry: row })}><Pencil size={15} aria-hidden="true" /></button>
            <button className="icon-control" type="button" aria-label={`删除 ${name}`}
              onClick={() => edit({ mode: 'remove', entry: row })}><Trash2 size={15} aria-hidden="true" /></button>
          </div>
        </li>;
      })}
    </ul>
    {limit < rows.length && <button type="button" className="text-link" onClick={() => setLimit(limit + 24)}>
      显示更多记录（还剩 {rows.length - limit} 笔）</button>}
  </>;
}

export function CashflowPage() {
  const initial = useLoaderData<typeof loadCashflow>();
  const busy = useNavigation().state !== 'idle';
  const { revalidate } = useRevalidator();
  const [params, setParams] = useSearchParams();
  const [editor, setEditor] = useState<EditorRequest>();
  const [transfer, setTransfer] = useState(false);
  const [message, setMessage] = useState('');
  const hidden = useHiddenAmounts();
  const refresh = usePageRefresh(initial, (_, signal) => readCashflow(params, signal), editor || transfer || busy ? 0 : 60_000);
  const data = refresh.data;
  const { month, currency, entries } = data;
  useEffect(() => {
    if (hidden) {
      setEditor(undefined);
      setTransfer(false);
      setMessage('');
    }
  }, [hidden]);
  const raw = params.get('kind') || '';
  const kind = Object.hasOwn(filters, raw) ? raw as Filter : 'all';
  const categoryValue = params.get('category') || '';
  const active = kind === 'expense' && Object.hasOwn(expenseLabels, categoryValue) ? categoryValue as Category : undefined;
  const rows = entries.filter(entry => (kind === 'all' || entry.kind === kind) && (!active || active === entry.category));
  const hasHistory = data.months.some(item => item.count);
  const today = localDay().slice(0, 7);
  const draft: EditorRequest = { mode: 'record', category: active ?? (kind === 'income' ? 'salary' : 'food') };

  function open(value: EditorRequest) {
    setMessage('');
    setEditor(value);
  }
  function choose(nextMonth: string, nextCurrency = currency) {
    if (busy || (month === nextMonth && currency === nextCurrency)) return;
    setMessage('');
    if (nextCurrency !== currency) remember(currencyKey, nextCurrency);
    setParams({ month: nextMonth, currency: nextCurrency }, { preventScrollReset: true });
  }
  function filter(next: Filter, category?: Category) {
    const query = new URLSearchParams(params);
    if (next === 'all') query.delete('kind');
    else query.set('kind', next);
    if (category) query.set('category', category);
    else query.delete('category');
    setParams(query, { preventScrollReset: true, flushSync: true });
  }
  async function saved(nextMonth: string, nextCurrency: Currency, status: string) {
    if (month !== nextMonth || currency !== nextCurrency) choose(nextMonth, nextCurrency);
    else {
      await revalidate();
      if (kind !== 'all') filter('all');
    }
    setEditor(undefined);
    setMessage(status);
  }

  return <div className="cashflow-page">
    <PageHeading title="月度收支" description={data.demo
      ? '演示账本使用样例收支，请勿填写真实信息。' : '按原币种统计收支。记账不会改变净资产中的余额。'}>
      <MonthPicker value={month} busy={busy} onChange={value => choose(value)} />
      <select className="field-control flow-currency" aria-label="收支币种" value={currency} disabled={busy}
        onChange={event => choose(month, event.currentTarget.value as Currency)}>
        <CurrencyOptions />
      </select>
      {!hidden && <button type="button" className="secondary-button flow-csv-trigger" disabled={busy}
        aria-label="导入或导出收支" title="导入或导出收支" onClick={() => { setTransfer(true); setMessage(''); }}>
        <FileSpreadsheet size={16} aria-hidden="true" /><span>CSV</span>
      </button>}
      {!hidden && <button className="research-primary" type="button" disabled={busy || month > today}
        onClick={() => open(draft)}><Plus size={16} aria-hidden="true" />记一笔</button>}
    </PageHeading>
    <div className="research-stack">
      <RefreshNotice subject="收支记录" refresh={refresh} />
      {!hidden && <Feedback message={message} />}
      <div className="flow-grid" data-single={hidden}>
        <FlowSummary data={data} hidden={hidden} editBudget={() => open({ mode: 'budget' })} />
        {!hidden && (hasHistory ? <CashflowTrend data={data} choose={choose} /> :
          <section className="research-panel flow-welcome">
            <div className="flow-welcome-icon"><ReceiptText size={25} aria-hidden="true" /></div>
            <h2>从一笔收支开始</h2>
            <p>按日期记录日常开销、工资或分红。这里会显示近六个月的收入和支出趋势。</p>
            <div>
              <button className="secondary-button" type="button" disabled={busy || month > today}
                onClick={() => open({ mode: 'record', category: 'food' })}>记录支出</button>
              <button className="secondary-button" type="button" disabled={busy || month > today}
                onClick={() => open({ mode: 'record', category: 'salary' })}>记录收入</button>
            </div>
          </section>)}
      </div>
      {!hidden && hasHistory && <div className="flow-grid flow-lower">
        <Panel title="收支明细" action={<div className="segmented-control" role="group" aria-label="收支筛选">
          {(Object.keys(filters) as Filter[]).map(key => <button type="button" key={key} onClick={() => filter(key)}
            aria-pressed={kind === key} className="segmented-option">{filters[key]}</button>)}
        </div>}>
          <div className="flow-entries-head"><span>{rows.length} 笔 · {currency}</span>
            {active && <button type="button" className="text-link" aria-label="取消分类筛选" onClick={() => filter('expense')}>
              {labels[active]} <X size={14} aria-hidden="true" /></button>}
          </div>
          {rows.length ? <Entries rows={rows} key={month + currency + kind + active} edit={open} /> :
            <p className="research-note">所选范围暂无收支记录。</p>}
        </Panel>
        <CategoryBreakdown entries={entries} active={active} pick={key => filter('expense', active === key ? undefined : key)} />
      </div>}
    </div>
    {!hidden && editor && <CashflowEditor data={data} request={editor} close={() => setEditor(undefined)} onSaved={saved} />}
    {!hidden && transfer && <CashflowTransfer data={data} close={() => setTransfer(false)} onSaved={saved} />}
  </div>;
}

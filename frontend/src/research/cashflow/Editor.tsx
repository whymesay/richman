import { useState } from 'react';
import type { FormEvent } from 'react';
import {
  BadgeDollarSign, Banknote, BookOpen, Bus, Clapperboard, Ellipsis, Gift, HeartPulse, House, Landmark,
  ReceiptText, ShoppingBag, Utensils,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { DateInput } from '../../shared/date-field';
import { Feedback, formatNumber, useResearchAction } from '../ui';
import { CurrencyOptions, WealthDialog } from '../wealth/BalanceEditor';
import type { Currency } from '../wealth/contract';
import { localDay, removeEntry, saveBudget, saveEntry } from './api';
import { labels, expenseLabels, incomeLabels } from './contract';
import type { CashflowEntry, CashflowOverview, CashflowSummary, Category, Kind } from './contract';
import './editor.css';

export const icons: Record<Category, LucideIcon> = {
  food: Utensils, transport: Bus, housing: House, shopping: ShoppingBag, health: HeartPulse, education: BookOpen,
  leisure: Clapperboard, bills: ReceiptText, other_expense: Ellipsis,
  salary: Banknote, bonus: Gift, interest: Landmark, other_income: BadgeDollarSign,
};

export type EditorRequest = { mode: 'budget' } | { mode: 'record'; entry?: CashflowEntry; category?: Category }
  | { mode: 'remove'; entry: CashflowEntry };

function AmountField({ value, budget }: { value?: number; budget?: boolean }) {
  return <label className="research-field">
    <span>{budget ? '月度支出上限' : '金额'}</span>
    <input type="number" inputMode="decimal" name="amount" autoComplete="off" min="0.01" max="1000000000"
      step="0.01" required defaultValue={value ?? ''} placeholder="0.00" autoFocus />
  </label>;
}

export function CashflowEditor({ data, request, close, onSaved }: {
  data: CashflowOverview | CashflowSummary; request: EditorRequest; close: () => void;
  onSaved: (month: string, currency: Currency, message: string) => Promise<void>;
}) {
  const [revision] = useState(data.revision);
  const budget = 'budget' in data ? data.budget : data.months.at(-1)!.budget;
  const entry = request.mode === 'budget' ? undefined : request.entry;
  const [category, setCategory] = useState<Category>(entry?.category ?? (request.mode === 'record' ? request.category : undefined) ?? 'food');
  const [clearing, setClearing] = useState(false);
  const [conflict, setConflict] = useState(false);
  const kind: Kind = Object.hasOwn(incomeLabels, category) ? 'income' : 'expense';
  const task = useResearchAction();
  const today = localDay();
  const selectedDay = today.startsWith(data.month) ? today : `${data.month}-01`;
  const removing = request.mode === 'remove' || clearing;
  const title = request.mode === 'budget' ? clearing ? '清除预算' : '月度预算' :
    removing ? '删除收支' : entry ? '编辑收支' : '记一笔';

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    if (conflict) return;
    void task.execute(async () => {
      let { month, currency } = data;
      let message: string;
      try {
        if (request.mode === 'budget') {
          await saveBudget({ month, currency, amount: clearing ? null : Number(form.get('amount')), revision });
          message = clearing ? '已清除当月支出预算。' : '已保存当月支出预算。';
        } else if (request.mode === 'remove') {
          await removeEntry(request.entry.id, revision);
          message = '已删除这笔收支。';
        } else {
          currency = String(form.get('currency')) as Currency;
          const day = String(form.get('day'));
          month = day.slice(0, 7);
          await saveEntry({ day, currency, amount: Number(form.get('amount')), category, kind, revision,
            note: String(form.get('note')).trim() }, entry?.id);
          message = `已${entry ? '更新' : '记录'} ${month} 的${kind === 'income' ? '收入' : '支出'}。`;
        }
      } catch (error) {
        if (error instanceof Error && ['cashflow_changed', 'cashflow_entry_not_found'].includes(error.message)) {
          setConflict(true);
        }
        throw error;
      }
      await onSaved(month, currency, message);
    });
  }

  const options = kind === 'income' ? incomeLabels : expenseLabels;
  return <WealthDialog title={title} onClose={() => { if (!task.busy) close(); }}>
    <form className="research-form flow-editor" onSubmit={submit} onChange={() => { if (!conflict) task.clearProblem(); }}>
      {request.mode === 'budget' ? <>
        <p className="research-note">{data.month} · {data.currency}。{clearing
          ? '清除当月预算后，已记录的收支仍会保留。' : '只用于核对当月支出，不会改动余额或其他月份。'}</p>
        {!clearing && <AmountField value={budget ?? undefined} budget />}
      </> : request.mode === 'remove' ? <p className="research-note">
        确定删除 {request.entry.day} 的「{request.entry.note || labels[request.entry.category]}」{formatNumber(request.entry.amount)} {request.entry.currency} 吗？
      </p> : <>
        <div className="segmented-control" role="group" aria-label="收支类型">
          {(['expense', 'income'] as const).map(key => <button type="button" key={key} aria-pressed={kind === key}
            className="segmented-option" onClick={() => { if (kind !== key) setCategory(key === 'income' ? 'salary' : 'food'); }}>
            {key === 'expense' ? '支出' : '收入'}</button>)}
        </div>
        <div className="balance-fields">
          <AmountField value={entry?.amount} />
          <label className="research-field"><span>记账币种</span>
            <select name="currency" defaultValue={entry?.currency ?? data.currency}><CurrencyOptions /></select>
          </label>
        </div>
        <div className="balance-category flow-editor-categories" role="group" aria-label="记账分类" data-kind={kind}>
          {(Object.keys(options) as Category[]).map(key => {
            const Icon = icons[key];
            return <button type="button" key={key} aria-pressed={category === key} onClick={() => setCategory(key)}>
              <Icon size={17} aria-hidden="true" />{labels[key]}
            </button>;
          })}
        </div>
        <label className="research-field"><span>发生日期</span>
          <DateInput name="day" required defaultValue={entry?.day ?? selectedDay} max={today} min="0001-01-01" />
        </label>
        <label className="research-field"><span>备注（可选）</span>
          <input name="note" defaultValue={entry?.note ?? ''} maxLength={80} placeholder="商家或用途" autoComplete="off" />
        </label>
        <p className="research-muted">{data.demo ? '演示账本，请勿填写真实信息。' : '无需填写卡号等信息。'}记账不会调整账户余额。</p>
      </>}
      <Feedback {...task} />
      <div className="research-actions">
        {request.mode === 'budget' && budget !== null && !clearing && !conflict &&
          <button type="button" className="text-link" disabled={task.busy} onClick={() => setClearing(true)}>清除预算</button>}
        <button type="button" className="secondary-button" disabled={task.busy} onClick={close}>取消</button>
        {conflict ? <button type="button" className="research-primary" disabled={task.busy}
          onClick={() => void task.execute(async () => { await task.refresh(); close(); })}>返回并刷新</button>
          : <button type="submit" className={removing ? 'secondary-button wealth-remove' : 'research-primary'}
            disabled={task.busy} aria-busy={task.busy}>
            {task.busy ? '正在保存…' : clearing ? '确认清除' : removing ? '确认删除' :
              request.mode === 'budget' ? '保存预算' : entry ? '保存更改' : '保存收支'}
          </button>}
      </div>
    </form>
  </WealthDialog>;
}

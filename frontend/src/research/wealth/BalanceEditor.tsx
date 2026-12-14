import { useEffect, useId, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { Banknote, CreditCard, Landmark, Layers3, X } from 'lucide-react';
import { Feedback, useResearchAction } from '../ui';
import { removeBalance, saveBalance } from './api';
import { categories, currencyNames } from './contract';
import type { BalanceCategory, Currency, WealthLine } from './contract';

export function CurrencyOptions() {
  return <>{Object.entries(currencyNames).map(([code, name]) =>
    <option key={code} value={code}>{code} · {name}</option>)}</>;
}

const icons = { cash: Banknote, deposit: Landmark, other: Layers3, liability: CreditCard };

export interface EditRequest {
  mode: 'new' | 'edit' | 'remove';
  revision: number;
  entry?: WealthLine;
}

export function WealthDialog({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const element = dialog.current!;
    if (!element.open) element.showModal();
    return () => element.close();
  }, []);
  return <dialog className="ui-dialog wealth-dialog" ref={dialog} aria-labelledby={id}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <header className="ui-dialog-head">
      <h2 id={id}>{title}</h2>
      <button className="icon-control" type="button" aria-label="关闭" onClick={onClose}>
        <X size={18} aria-hidden="true" />
      </button>
    </header>
    <div className="ui-dialog-body">{children}</div>
  </dialog>;
}

export function BalanceEditor({ request, currency, onClose }: {
  request: EditRequest; currency: Currency; onClose?: () => void;
}) {
  const { entry, mode, revision } = request;
  const [category, setCategory] = useState<BalanceCategory>(
    entry && entry.category !== 'equity' && entry.category !== 'crypto' ? entry.category : 'cash');
  const [name, setName] = useState(entry?.name ?? '');
  const task = useResearchAction();
  const removing = mode === 'remove';
  const title = removing ? '移除余额' : entry ? '编辑余额' : '添加余额';
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void task.execute(async () => {
      if (removing && entry) {
        await removeBalance(entry.id, revision);
      } else {
        await saveBalance({
          name: name.trim(), category, amount: Number(form.get('amount')),
          currency: String(form.get('currency')) as Currency, revision,
        }, entry?.id);
      }
      await task.refresh();
      onClose?.();
    });
  }

  const form = <form className="research-form balance-form" onSubmit={submit} onChange={task.clearProblem}>
    {removing ? <p className="research-note">确认从当前账本移除「{entry?.name}」？已保存的历史快照会保留这条记录。</p> : <>
      <div role="group" aria-label="余额类型" className="balance-category">
        {(Object.keys(icons) as BalanceCategory[]).map(key => {
          const Icon = icons[key];
          return <button type="button" key={key} aria-pressed={key === category} onClick={() => setCategory(key)}>
            <Icon size={18} aria-hidden="true" />{categories[key]}
          </button>;
        })}
      </div>
      <label className="research-field">
        <span>名称</span>
        <input name="name" required maxLength={42} autoComplete="off" value={name}
          onChange={event => setName(event.target.value)} placeholder={category === 'liability' ? '信用卡待还' : '日常备用金'} />
      </label>
      <div className="balance-fields">
        <label className="research-field"><span>{category === 'liability' ? '待还金额' : '当前余额'}</span>
          <input name="amount" type="number" min="0" max={1e12} step="0.01" inputMode="decimal" required
            autoComplete="off" defaultValue={entry?.amount ?? ''} placeholder="0.00" />
        </label>
        <label className="research-field"><span>原币种</span>
          <select name="currency" defaultValue={entry?.currency ?? currency}><CurrencyOptions /></select>
        </label>
      </div>
      <p className="research-muted">{category === 'liability' && '填写正数，汇总时会自动扣减。'}用昵称区分账户，无需填写卡号或登录信息。</p>
    </>}
    <Feedback {...task} />
    <div className="research-actions">
      {onClose && <button type="button" className="secondary-button" disabled={task.busy} onClick={onClose}>取消</button>}
      <button className={removing ? 'secondary-button wealth-remove' : 'research-primary'} disabled={task.busy || (!removing && !name.trim())}
        aria-busy={task.busy} type="submit">{task.busy ? '正在保存…' : removing ? '确认移除' : '保存余额'}</button>
    </div>
  </form>;
  return onClose ? <WealthDialog title={title} onClose={() => { if (!task.busy) onClose(); }}>{form}</WealthDialog> : form;
}

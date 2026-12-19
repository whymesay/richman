import { useEffect, useRef, useState } from 'react';
import { useRevalidator } from 'react-router';
import { getLimits, setLimits } from './api';
import type { ArchiveLimits, LimitView, ResearchPreview } from './contract';
import { asInput, asLimit, draftRoom, effective, fields, keys, money } from './limitValues';
import type { Field } from './limitValues';
import { usd } from './CostLedger';

const display = (key: Field, n: number | null) => n === null ? '未限制' : money(key) ? usd(n / 1e6) : n + ' 次';

type CurrentUsage = Pick<ResearchPreview, 'budget' | 'publicUsage'>;

function LimitEditor({ view, disabled, commit, budget, publicUsage }: CurrentUsage & {
  view: LimitView; disabled: boolean; commit: (value: ArchiveLimits) => void;
}) {
  const [values, edit] = useState(() => Object.fromEntries(keys.map(k => [k, asInput(k, view.limits[k])])));
  const next = { ...view.limits };
  for (const key of keys) next[key] = asLimit(key, values[key]);
  const changed = keys.some(k => next[k] !== view.limits[k]);
  const invalid = keys.some(k => Number.isNaN(next[k]));
  const room = changed && !invalid ? draftRoom(next, view.server, budget, publicUsage) : null;
  const count = (n: number | null) => n === Infinity ? '不限' : n == null ? '无法折算次数' : n + ' 次';
  const increases = keys.some(k => (effective(next[k], view.server[k]) ?? Infinity) > (view.effective[k] ?? Infinity));
  return <>
    <p className="research-muted">模型默认不限额。留空沿用服务器设置，填 0 暂停。两者同时设置时取较小值。模型预算最多六位小数。</p>
    <div className="archive-limits">
      {keys.map(key => {
        const error = Number.isNaN(next[key]);
        return <label key={key} className="research-field">
          <span>{fields[key][0]}</span>
          <input type="text" aria-label={fields[key][0]} inputMode={money(key) ? 'decimal' : 'numeric'}
            aria-invalid={error} placeholder="沿用" disabled={!view.editable || disabled}
            value={values[key]} onChange={e => edit({ ...values, [key]: e.currentTarget.value })} />
          <small>服务器 {display(key, view.server[key])} · {error
            ? '请输入 0 至 ' + fields[key][1] + (money(key) ? ' 的金额' : ' 的整数')
            : (next[key] !== view.limits[key] ? '保存后 ' : '生效 ') + display(key, effective(next[key], view.server[key]))}</small>
        </label>;
      })}
    </div>
    {!view.editable ? <p>此库只读。</p> : <>
      <p className="research-muted">只影响本库今后的公开下载和研判。已用额度、在途请求和其他服务的费用不变。日、月按 UTC 结算。</p>
      {room && <p className="research-note" role="status">尚未保存 · 按本页已用和在途额度试算，保存后今天最多还可请求数据 {count(room.requests)}，
        调用模型 {count(room.calls)}。</p>}
      {room && increases && <p className="research-note">保存后至少一项限额将提高。此操作不会启动下载或模型。</p>}
      <div className="research-actions">
        <button type="button" className="secondary-button" disabled={disabled || invalid || !changed}
          onClick={() => commit(next)}>保存本库限额</button>
        <button type="button" className="button-quiet" disabled={disabled}
          onClick={() => edit({ ...values, dailyMicros: '0', dailyRequests: '0' })}>填入暂停值</button>
        <button type="button" className="button-quiet" disabled={disabled}
          onClick={() => edit({ ...values, callMicros: '', dailyMicros: '', monthlyMicros: '' })}>仅清除本库模型限额</button>
        <button type="button" className="button-quiet" disabled={disabled}
          onClick={() => edit(Object.fromEntries(keys.map(k => [k, ''])))}>全部沿用服务器</button>
      </div>
    </>}
  </>;
}

export function ArchiveBudget({ disabled, budget, publicUsage }: CurrentUsage & { disabled: boolean }) {
  const revalidator = useRevalidator();
  const [view, show] = useState<LimitView | null>(null);
  const [status, report] = useState('');
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function request(limits?: ArchiveLimits) {
    if (pending.current || (limits && !view)) return;
    const controller = new AbortController();
    const { signal } = controller;
    pending.current = controller;
    setBusy(true);
    report(limits ? '正在保存…' : '正在读取…');
    try {
      const data = limits && view ? await setLimits(view.revision, limits, signal) : await getLimits(signal);
      if (signal.aborted) return;
      show(data);
      report(limits ? '已保存。此前的研判确认已失效。' : '');
      if (limits) await revalidator.revalidate();
    } catch (error) {
      if (signal.aborted) return;
      show(null);
      report(error instanceof Error && error.message === 'claude_limits_changed'
        ? '其他页面已更新限额，未覆盖。请重新读取。'
        : '无法核对本库限额。请重新读取或检查本地归档。');
      if (limits) await revalidator.revalidate();
    } finally {
      pending.current = null;
      if (!signal.aborted) setBusy(false);
    }
  }
  return <details className="research-details" onToggle={event => {
    if (event.currentTarget.open && !view && !busy) void request();
  }}>
    <summary>设置本库限额与暂停</summary>
    {view && <LimitEditor key={view.revision} view={view} budget={budget} publicUsage={publicUsage} disabled={busy || disabled}
      commit={value => void request(value)} />}
    <p role="status" className="research-note">{status}</p>
    {!busy && !view && <button type="button" className="button-quiet" onClick={() => void request()}>重新读取限额</button>}
  </details>;
}

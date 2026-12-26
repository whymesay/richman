import { useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { archive, history, saveRecord } from './api';
import { amounts, cases, categories, directions, names, offset, outcomes, periods, relations, statuses, useBook } from './common';
import type { Draft, Entry, Valuation } from './contract';
import { ApplyCompanyPrice } from './CompanyPrice';
import { RecordBody, References, Scenarios } from './RecordBody';

export type DialogState = { mode: 'edit'; kind: Draft['kind']; entry?: Entry; prefill?: Record<string, string> }
  | { mode: 'history'; entry: Entry } | { mode: 'archive'; entry: Entry };

function Versions({ entry }: { entry: Entry }) {
  const { page } = useBook();
  const [versions, setVersions] = useState<Entry[] | null>();
  useEffect(() => {
    const controller = new AbortController();
    history(page, entry.id, controller.signal).then(setVersions).catch(() => {
      if (!controller.signal.aborted) setVersions(null);
    });
    return () => controller.abort();
  }, [page, entry.id]);
  return versions ? <>{versions.map(item => <RecordBody key={item.revision} entry={item} historical />)}</>
    : <p role="status">{versions === null ? '读取失败，请关闭后重试。' : '正在读取历史记录…'}</p>;
}

function fields(form: HTMLFormElement, kind: Draft['kind']) {
  const data: Record<string, unknown> = { kind };
  for (const [name, raw] of new FormData(form)) {
    const input = form.elements.namedItem(name);
    const value = String(raw).trim();
    data[name] = !value ? null : input instanceof HTMLInputElement && input.type === 'number' ? Number(value) : value;
  }
  if (kind === 'valuation') {
    data.cases = cases.map((_, i) => {
      const row = { growth: data['growth' + i], multiple: data['multiple' + i] };
      delete data['growth' + i];
      delete data['multiple' + i];
      return row;
    });
  }
  return data as unknown as Draft;
}

function Editor({ state, close, error }: { state: Extract<DialogState, { mode: 'edit' }>; close: () => void; error: string }) {
  const { page, busy, run } = useBook();
  const { entry, kind, prefill } = state;
  const { today } = page;
  const saved = entry?.data;
  const initial: Record<string, unknown> = { ...prefill, ...saved };
  const start = saved?.kind === 'valuation' ? saved : null;
  const [preview, setPreview] = useState<Valuation | null>(() => {
    if (start || kind !== 'valuation' || !prefill?.price || !prefill.growth1) return start;
    return {
      kind, asOf: prefill.asOf, title: prefill.title, url: prefill.url, note: prefill.note,
      price: Number(prefill.price), eps: Number(prefill.eps), years: Number(prefill.years), discount: Number(prefill.discount),
      cases: cases.map((_, i) => ({ growth: Number(prefill['growth' + i]), multiple: Number(prefill['multiple' + i]) })),
    };
  });
  const [resultRequired, setResultRequired] = useState(saved?.kind === 'commitment' && saved.status !== 'pending');
  const [issue, setIssue] = useState('');
  const [issued, setIssued] = useState(String(initial.issued ?? today));
  const [end, setEnd] = useState(String(initial.end ?? ''));
  function short(name: string, label: string, hint = '') {
    return <label className="research-field">{label}<input name={name} placeholder={hint} defaultValue={String(initial[name] ?? '')}
      required maxLength={160} pattern=".*\S.*" /></label>;
  }
  function note(name: string, label: string, hint: string, required = true) {
    return <label className="research-field">{label}<textarea name={name} placeholder={hint} required={required}
      maxLength={2000} rows={3} defaultValue={String(initial[name] ?? '')} /></label>;
  }
  function day(name: string, label: string, value: string, min?: string, max?: string) {
    return <label className="research-field">{label}<input type="date" required name={name} min={min} max={max}
      onChange={e => { if (name === 'issued') setIssued(e.target.value); if (name === 'end') setEnd(e.target.value); }}
      defaultValue={String(initial[name] ?? value)} /></label>;
  }
  function select(name: string, label: string, labels: Record<string, string>) {
    return <label className="research-field">{label}<select required name={name} defaultValue={String(initial[name] ?? Object.keys(labels)[0])}
      onChange={e => { if (kind === 'commitment' && name === 'status') setResultRequired(e.target.value !== 'pending'); }}>
      {Object.entries(labels).map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>;
  }
  function number(name: string, label: string, min: number, max: number, fallback?: number, optional = false) {
    return <label key={name} className="research-field">{label}<input type="number" name={name} min={min} max={max}
      step={name === 'years' ? 1 : 'any'} required={!optional} defaultValue={String(initial[name] ?? fallback ?? '')} /></label>;
  }
  function url(name: string, label: string) {
    return <label className="research-field">{label}（可选）<input type="url" name={name} pattern="https?://.+" maxLength={2083}
      placeholder="https://" defaultValue={String(initial[name] ?? '')} /></label>;
  }
  function updatePreview(form: HTMLFormElement) {
    setIssue('');
    if (kind === 'valuation') {
      const row = fields(form, kind) as Valuation;
      setPreview(row.price > 0 && row.eps > 0 && row.discount != null && row.years > 0 && row.years <= 10 &&
        row.cases.every(c => c.growth != null && c.growth >= -95 && c.multiple > 0) ? row : null);
    }
  }
  function applyPrice(form: HTMLFormElement, price: number, date: string) {
    const amount = form.elements.namedItem('price');
    const asOf = form.elements.namedItem('asOf');
    if (amount instanceof HTMLInputElement && asOf instanceof HTMLInputElement) {
      amount.value = String(price);
      asOf.value = date;
      updatePreview(form);
      amount.focus();
    }
  }
  return <form className="research-form" onChange={e => updatePreview(e.currentTarget)} onSubmit={e => {
    e.preventDefault();
    const form = e.currentTarget;
    for (const input of form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('input:required,textarea:required')) {
      if (!input.value.trim()) { setIssue('必填内容不能只包含空格。'); input.focus(); return; }
    }
    const data = fields(form, kind);
    run(async signal => {
      await saveRecord(page, data, entry?.id, signal);
      return names[kind] + '已保存';
    });
  }}>
    <fieldset disabled={busy} className="co-form">
      {kind === 'profile' && <>
        {short('industry', '所属行业', '行业与核心细分市场')}
        {note('business', '商业模式', '卖什么、卖给谁，主要收入和利润来自哪里？')}
        {note('advantage', '竞争优势', '客户为什么留下？竞争对手能否复制？')}
        {note('risk', '核心风险', '哪些因素会削弱盈利能力？')}
      </>}
      {kind === 'rationale' && <>
        {short('title', '买入理由', '用一句话描述可被验证的判断')}
        {note('indicator', '观察指标', '准备看哪些数据、披露或经营变化？')}
        {note('invalidation', '失效条件', '看到什么证据时需要重新审视这条逻辑？')}
        <div className="co-pair">{select('status', '当前判断', statuses)}{day('due', '下次核验', offset(today, 90))}</div>
        {note('note', '判断依据', '记录支持或反对这一判断的证据，以及与上次相比的变化。')}
      </>}
      {kind === 'commitment' && <>
        {short('title', '承诺事项')}{short('speaker', '提出人或部门')}
        <div className="co-pair">{day('issued', '提出日期', today, undefined, today)}{day('due', '承诺期限', offset(today, 90), issued)}</div>
        {note('target', '目标与口径', '记录原始表述、统计范围、目标值和核验方式。')}
        {select('status', '兑现状态', outcomes)}
        {note('result', resultRequired ? '兑现依据' : '当前进展（可选）', '对照目标写下实际结果和差异。', resultRequired)}
        {url('resultUrl', '结果依据链接')}
      </>}
      {kind === 'event' && <>
        {short('title', '事件标题')}
        <div className="co-pair">{day('day', '发生日期', today, undefined, today)}{select('category', '事件类型', categories)}</div>
        {select('direction', '个人判断', directions)}
        {note('impact', '影响与后续核验', '哪些业务会受影响？下一次如何判断？')}
      </>}
      {kind === 'link' && <>
        <div className="co-pair">{select('relation', '关系类型', relations)}
          {select('target', '关联公司', Object.fromEntries(page.choices.filter(c => c.instrument.id !== page.instrument.id)
            .map(({ instrument: i }) => [i.id, i.symbol + ' · ' + i.name])))}</div>
        {short('segment', '业务环节', '产品、客户群或关键投入品')}
        {note('mechanism', '影响路径', '成本、定价或需求如何传导？竞争优势体现在哪里？')}
        {note('signal', '验证信号', '要跟踪的指标或事件，哪些变化能推翻判断？')}
      </>}
      {kind === 'statement' && <>
        <p>仅录入美元 GAAP 报表。金额单位为百万美元，每股收益除外。缺失项留空，单季不要填写年初至今累计数。</p>
        {select('period', '报告口径', periods)}
        <div className="co-pair">{day('end', '报告期末', '', undefined, today)}{day('filed', '披露日', today, end, today)}</div>
        {short('reference', '来源名称', '例如公司季报及页码')}
        <div className="co-pair">{Object.entries(amounts).map(([key, label]) =>
          number(key, label, key === 'revenue' ? 0.000001 : ['assets', 'liabilities', 'capex'].includes(key) ? 0 : -1e10, 1e10, undefined, key !== 'revenue'))}</div>
      </>}
      {kind === 'review' && <>
        <p>本次将冻结 {page.evidence.length} 条材料，之后的编辑不会改变这份复盘。</p>
        <References items={page.evidence} />
        {note('conclusion', '本期判断', '相比最初买入或上次复盘，公司经营发生了什么变化？')}
        {note('challenge', '反面证据与不确定性', '哪些证据与原判断不符？还缺少什么？')}
        {note('nextCheck', '下次核验事项', '下一份财报里先看什么？')}
        {day('due', '下次复盘日期', offset(today, 30), offset(today, 1))}
      </>}
      {kind === 'valuation' && <>
        {short('title', '方案名称')}
        <ApplyCompanyPrice today={today} apply={applyPrice} />
        <div className="co-pair">{day('asOf', '基准日期', today, undefined, today)}
          {number('price', '参考股价（美元）', 0.000001, 1e7)}
          {number('eps', '基期年度或滚动 EPS（美元）', 0.000001, 1e6)}
          {number('years', '预测年数', 1, 10, 3)}{number('discount', '年折现率（%）', 0, 100, 10)}</div>
        <small>默认参数只用于演示计算，请按自己的假设调整。</small>
        {cases.map((label, i) => <div className="co-pair" key={label}>
          {number('growth' + i, label + '年增速（%）', -95, 200, start?.cases[i].growth ?? [0, 5, 10][i])}
          {number('multiple' + i, label + '期末市盈率', 0.01, 500, start?.cases[i].multiple ?? [12, 18, 24][i])}
        </div>)}
        {preview && <Scenarios value={preview} />}
        {note('note', '假设依据', '增速和估值倍数基于什么？哪些情况会使假设失效？')}
      </>}
      {kind !== 'review' && url('url', kind === 'commitment' ? '承诺原文链接' : '来源链接')}
    </fieldset>
    {(issue || error) && <p role="alert">{issue || error}</p>}
    <footer><button type="button" className="button-quiet" disabled={busy} onClick={close}>取消</button>
      <button className="research-primary" disabled={busy}>{busy ? '正在保存…' : '保存' + names[kind]}</button></footer>
  </form>;
}

export function RecordDialog({ state, close, error }: { state: DialogState; close: () => void; error: string }) {
  const ref = useRef<HTMLDialogElement>(null);
  const { page, run, busy } = useBook();
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  const label = state.mode === 'history' ? '版本历史' : state.mode === 'archive' ?
    (state.entry.archived ? '恢复记录' : '归档记录') : (state.entry ? '更新' : '新增') + names[state.kind];
  return <dialog className="co-dialog" aria-labelledby="record-title" ref={ref} onCancel={e => { e.preventDefault(); if (!busy) close(); }}>
    <header><h2 id="record-title">{page.instrument.symbol} · {label}</h2>
      <button className="icon-control" disabled={busy} onClick={close} aria-label="关闭"><X size={18} /></button></header>
    {state.mode === 'edit' && <Editor state={state} close={close} error={error} />}
    {state.mode === 'history' && <Versions entry={state.entry} />}
    {state.mode === 'archive' && <>
      <p>{state.entry.archived ? '恢复后，这条记录将重新参与公司研究。' : '归档后将从当前研究和待办中移除，已保存的复盘不变。可在「复盘与记忆」中恢复。'}</p>
      <RecordBody entry={state.entry} historical />
      {error && <p role="alert">{error}</p>}
      <footer><button className="button-quiet" disabled={busy} onClick={close}>取消</button>
        <button className="research-primary" disabled={busy} onClick={() => run(async signal => {
          await archive(page, state.entry.id, signal);
          return state.entry.archived ? '记录已恢复' : '记录已归档';
        })}>确认{state.entry.archived ? '恢复' : '归档'}</button></footer>
    </>}
  </dialog>;
}

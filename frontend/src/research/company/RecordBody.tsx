import { Link } from 'react-router';
import { Fragment } from 'react';
import { UtcTime } from '../../shared/display';
import type { Citation, Data, Entry, Valuation } from './contract';
import { companyPath } from './contract';
import { amounts, categories, delta, directions, Due, fmt, names, outcomes, periods, relations,
  scenarios, Source, statuses, useBook } from './common';

export function References({ items, preview = false }: { items: Citation[]; preview?: boolean }) {
  if (!items.length) return null;
  return <details className="co-refs">
    <summary>{preview ? '核对本次材料' : '查看保存时的材料'} · {items.length} 条</summary>
    <ol>{items.map(c => <li key={c.id}>
      <b>{preview ? c.title.slice(0, 220) : c.title}</b>
      <p>{preview ? c.detail.slice(0, 270) : c.detail}</p>
      <small>{c.date} · {c.source} <Source url={c.url} /></small>
    </li>)}</ol>
  </details>;
}

export function Scenarios({ value, rolling }: { value: Valuation; rolling?: boolean }) {
  const rows = scenarios(value);
  return <div className="co-scenarios">
    <p>基准日 {value.asOf} · 参考价 ${fmt(value.price)} · {rolling ? '滚动' : '年度'} EPS ${fmt(value.eps)} · {value.years} 年 · 折现率 {fmt(value.discount, '%')}</p>
    <div className="co-scroll"><table><thead><tr>{['情景', '年增速', '期末市盈率', '期末 EPS', '期末价格', '折现值', '相对参考价'].map(l => <th key={l}>{l}</th>)}</tr></thead>
      <tbody>{rows.map(r => <tr key={r.label}><th>{r.label}</th><td>{fmt(r.growth, '%')}</td><td>{fmt(r.multiple, '×')}</td>
        <td>{fmt(r.eps)}</td><td>{fmt(r.terminal)}</td><td><strong>{fmt(r.present)}</strong></td><td>{delta(r.gap)}</td></tr>)}</tbody></table></div>
    {rows.some((r, i) => i && r.present < rows[i - 1].present) && <p className="co-warn">情景折现值未按保守到乐观递增，请复核假设。</p>}
  </div>;
}

function Fields({ fields }: { fields: Record<string, string | null> }) {
  return <dl className="co-fields">{Object.entries(fields).map(([label, value]) => value && <Fragment key={label}>
    <dt>{label}</dt><dd>{value}</dd></Fragment>)}</dl>;
}

function Details({ row, evidence }: { row: Data; evidence: Citation[] }) {
  const { page } = useBook();
  switch (row.kind) {
    case 'profile': return <Fields fields={{ 所属行业: row.industry, 商业模式: row.business, 竞争优势: row.advantage, 核心风险: row.risk }} />;
    case 'rationale': return <>
      <div className="co-flex"><h3>{row.title}</h3><span className="research-tag" data-status={row.status}>{statuses[row.status]}</span>
        {row.status !== 'invalidated' && <Due date={row.due} today={page.today} />}</div>
      <Fields fields={{ 判断依据: row.note, 观察指标: row.indicator, 失效条件: row.invalidation, 核验日期: row.due }} /></>;
    case 'commitment': return <>
      <div className="co-flex"><h3>{row.title}</h3><span className="research-tag" data-status={row.status}>{outcomes[row.status]}</span>
        {row.status === 'pending' && <Due date={row.due} today={page.today} />}</div>
      <Fields fields={{ 提出人: row.speaker, 核验期限: row.issued + ' → ' + row.due, 目标口径: row.target, 兑现情况: row.result }} />
      <Source url={row.resultUrl} label="结果依据" /></>;
    case 'event': return <><h3>{row.title}</h3><p>{row.day} · {categories[row.category]} · {directions[row.direction]}</p><p>{row.impact}</p></>;
    case 'link': return <><h3>{relations[row.relation]} · <Link className="text-link" to={companyPath(row.target)}>{row.target.split(':')[1]}</Link></h3>
      <Fields fields={{ 业务环节: row.segment, 影响路径: row.mechanism, 观察信号: row.signal }} /></>;
    case 'review': return <Fields fields={{ 本期判断: row.conclusion, 反面证据: row.challenge, 下次核验: row.nextCheck, 复盘日期: row.due }} />;
    case 'statement': return <><h3>{row.end} · {periods[row.period]} · {row.reference}</h3><small>披露于 {row.filed} · 金额为百万美元</small>
      <Fields fields={Object.fromEntries(Object.entries(amounts).map(([k, v]) => [v, fmt(row[k as keyof typeof amounts])]))} /></>;
    case 'valuation': return <><h3>{row.title}</h3><Scenarios value={row} /><p>{row.note}</p></>;
    case 'memo': return <>
      <h3>{row.question}</h3><p>{row.model ?? '本地规则摘录'} · {row.reading.headline}</p>
      {([['摘要', row.reading.summary], ['风险', row.reading.risks], ['待验证', row.reading.pendingJudgments ?? []],
        ['后续观察', row.reading.nextChecks]] as const).map(([label, claims]) => claims.length > 0 && <section key={label}>
          <h4>{label}</h4>{claims.map((claim, index) => <p key={index}>{claim.text}
            {claim.evidenceIds.map(id => <sup key={id}>[{evidence.findIndex(e => e.id === id) + 1}]</sup>)}</p>)}
        </section>)}</>;
  }
}

export function RecordBody({ entry, historical = false }: { entry: Entry; historical?: boolean }) {
  const { edit, toggle, showHistory, busy } = useBook();
  const { data, at, archived } = entry;
  return <article className="co-entry">
    <div className="co-stamp">{archived && '已归档 · '}{names[data.kind]} · <UtcTime value={at} /> · 版本 {entry.revision}</div>
    <Details row={data} evidence={entry.evidence} />
    <References items={entry.evidence} />
    <div className="co-actions">
      {'url' in data && <Source url={data.url} label="来源" />}
      {!historical && <>
        {!archived && data.kind !== 'memo' && data.kind !== 'review' &&
          <button disabled={busy} onClick={() => edit(data.kind, entry)}>{data.kind === 'commitment' ? '核验承诺' : '编辑'}</button>}
        <button disabled={busy} onClick={() => showHistory(entry)}>版本历史</button>
        <button disabled={busy} onClick={() => toggle(entry)}>{archived ? '恢复' : '归档'}</button>
      </>}
    </div>
  </article>;
}

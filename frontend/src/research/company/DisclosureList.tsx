import { useState } from 'react';
import { UtcTime } from '../../shared/display';
import { amounts, fmt, Source, sources } from './common';
import type { Filing } from './contract';

const batchSize = 10;

function Version({ row }: { row: Filing }) {
  const proof = row.secCash;
  const ytd = row.secYtd;
  return <section className="co-entry">
    <b>{row.start && row.start + ' — '}{row.end} · {row.reference}</b>
    <p>{row.filed} {row.filedKnown ? '披露' : '首次采集，披露日未知'} · {sources[row.source]} {row.observed && <UtcTime value={row.observed} />}
      {' '}<Source url={row.url} /> <Source url={row.baseUrl} label="差分基期" /></p>
    <small>{Object.entries(amounts).map(([k, label]) => label + ' ' + fmt(row[k as keyof typeof amounts])).join(' · ')}
      {row.productivePurchases != null && ' · 购置生产性资产 ' + fmt(row.productivePurchases)}</small>
    {proof && <p>累计差额推算 · 财年起于 {proof.start}，减去截至 {proof.previousEnd} 的累计额。
      经营现金流 {fmt(proof.cumulative.cash)} − {fmt(proof.previous.cash)} = {fmt(proof.cash)}，
      {proof.purchaseBasis === 'productivePurchases' ? '购置生产性资产' : '购置固定资产'}
      {' '}{fmt(proof.cumulative.capex)} − {fmt(proof.previous.capex)} = {fmt(proof.capex)}。
      <Source url={proof.previousUrl} label="上期申报" /></p>}
    {ytd && <p>另列自 {ytd.start} 起累计 · 收入 {fmt(ytd.revenue)} · 营业利润 {fmt(ytd.operating)} ·
      经营现金流 {fmt(ytd.cash)} · {ytd.productivePurchases != null ? '购置生产性资产 ' + fmt(ytd.productivePurchases) :
        '购置固定资产 ' + fmt(ytd.capex)}</p>}
  </section>;
}

export function DisclosureList({ rows }: { rows: Filing[] }) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(batchSize);
  if (!rows.length) return null;
  return <details className="co-refs" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>披露与修订 · {rows.length} 份</summary>
    {open && <>
      <p>同一期优先展示披露日已知的最新版本，不跨文件拼接原始指标。切换来源可核对其他版本。</p>
      {rows.slice(0, limit).map((row, i) => <Version row={row} key={i} />)}
      {rows.length > limit && <button type="button" className="secondary-button"
        onClick={() => setLimit(n => n + batchSize)}>继续查看披露 · 还剩 {rows.length - limit} 份</button>}
    </>}
  </details>;
}

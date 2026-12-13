import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { UtcTime } from '../shared/display';
import { Notice } from '../shared/surfaces';
import type { Instrument } from '../stocks/contract';
import { readResearch, writeResearch } from './api';
import type { OperationPage, Portfolio, PositionOperation } from './contract';
import { Feedback, InstrumentOptions, Panel, labelSymbol, useResearchAction } from './ui';
import './position-activity.css';

const kindLabel = { buy: '买入', sell: '卖出', create: '初始持仓', edit: '手动校正', import: 'CSV 导入', remove: '移除记录' };
const amountFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 8 });
export function ledgerAmount(value: number | null | undefined) {
  if (value == null) return '—';
  return value !== 0 && Math.abs(value) < 1e-8 ? value.toPrecision(4) : amountFormat.format(value);
}

export interface TradeDraft {
  instrumentId: string;
  side: 'buy' | 'sell';
  revision: number;
}

export function PositionTradeDialog({ draft, portfolio, instruments, onClose, onSaved }: {
  draft: TradeDraft; portfolio: Portfolio; instruments: Instrument[];
  onClose: () => void; onSaved: (operation: PositionOperation) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [instrumentId, setInstrument] = useState(draft.instrumentId);
  const [quantity, setQuantity] = useState('');
  const [price, setPrice] = useState('');
  const [fee, setFee] = useState('');
  const task = useResearchAction();
  const current = portfolio.positions.find((item) => item.instrumentId === instrumentId);
  const asset = instruments.find((item) => item.id === instrumentId);
  const currency = asset?.quote ?? asset?.currency ?? '';
  const buy = draft.side === 'buy';
  const label = kindLabel[draft.side];
  const held = current?.quantity ?? 0;
  const size = Number(quantity);
  const missingCost = current?.entryPrice === null;
  const oversold = !buy && size > held;
  const changed = draft.revision !== portfolio.revision;
  const blocked = changed || missingCost || oversold || !asset || task.busy;
  const valid = !blocked && size > 0 && Number(price) > 0 && Number(fee) >= 0;
  const units = buy ? held + size : held - size;
  const cost = current?.entryPrice ?? 0;
  const average = buy ? (cost * held + Number(price) * size + Number(fee)) / units : cost;
  const profit = (Number(price) - cost) * size - Number(fee);
  useEffect(() => {
    const panel = dialog.current;
    if (panel && !panel.open) panel.showModal();
  }, []);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!valid) return;
    const note = String(new FormData(event.currentTarget).get('note') ?? '').trim() || null;
    void task.execute(async () => {
      const operation = await writeResearch<PositionOperation>('/portfolio/trades', {
        ...draft, instrumentId, quantity: size, price: Number(price), fee: Number(fee), note,
      });
      dialog.current?.close();
      onSaved(operation);
      await task.refresh();
    });
  }

  return <dialog ref={dialog} className="ui-dialog position-trade" aria-labelledby="trade-heading" onClose={onClose}
    onCancel={(event) => { if (task.busy) event.preventDefault(); }}>
    <header className="ui-dialog-head"><h2 id="trade-heading">记录{label}{draft.instrumentId && ` · ${labelSymbol(draft.instrumentId)}`}</h2>
      <span className="research-tag" data-tone="quiet">仅本机记账</span></header>
    <form className="ui-dialog-body research-form" id="position-trade-form" onSubmit={submit} onChange={task.clearProblem}>
      {!draft.instrumentId && <label className="research-field"><span>买入标的</span>
        <select required value={instrumentId} disabled={task.busy} onChange={(event) => setInstrument(event.currentTarget.value)}>
          <option value="">选择标的</option><InstrumentOptions items={instruments} />
        </select></label>}
      <p className="research-meta">当前持有 {held} · 单位成本 {ledgerAmount(current?.entryPrice)} {currency}</p>
      <fieldset className="personal-fields research-fields" disabled={task.busy} aria-label="本次记录">
        <label className="research-field"><span>{label}数量</span>
          <input type="number" min={1e-12} max={buy ? 1e12 : held} required step="any" inputMode="decimal"
            value={quantity} onChange={(event) => setQuantity(event.currentTarget.value)} aria-invalid={oversold || undefined} /></label>
        <label className="research-field"><span>成交单价 {currency}</span>
          <input type="number" min={1e-12} max={1e12} required step="any" inputMode="decimal"
            value={price} onChange={(event) => setPrice(event.currentTarget.value)} /></label>
        <label className="research-field"><span>手续费 {currency}</span>
          <input type="number" min={0} max={1e12} step="any" inputMode="decimal" placeholder="0"
            value={fee} onChange={(event) => setFee(event.currentTarget.value)} /></label>
        {!buy && <button className="button-quiet" type="button" onClick={() => setQuantity(String(held))}>填入全部数量</button>}
      </fieldset>
      <label className="research-field"><span>备注（可选）</span><input name="note" maxLength={240} disabled={task.busy} /></label>
      <div className="position-preview" aria-live="polite">
        {changed ? <Notice tone="warning">持仓已更新，请关闭后重新核对。</Notice> :
          missingCost ? <Notice tone="warning">请先编辑持仓，补录单位成本后再记账。</Notice> :
          oversold ? <Notice tone="warning">卖出数量不能超过持有数量。</Notice> :
          valid && <dl className="research-facts">
            <div><dt>预计剩余数量</dt><dd>{Number(units.toPrecision(14))}</dd></div>
            {units > 0 && <div><dt>预计单位成本</dt><dd>{ledgerAmount(average)} {currency}</dd></div>}
            {!buy && <div><dt>预计已实现收益</dt><dd>{ledgerAmount(profit)} {currency}</dd></div>}
          </dl>}
      </div>
      <p className="research-muted">{buy ? '买入费用计入移动加权平均成本。' : '卖出按原平均成本计算收益，并扣除本次费用。'}只记录已发生的操作，不会发送订单。</p>
      <Feedback problem={task.problem} />
    </form>
    <div className="ui-dialog-actions">
      <button type="button" className="secondary-button" disabled={task.busy} onClick={() => dialog.current?.close()}>取消</button>
      <button type="submit" form="position-trade-form" className="research-primary" disabled={blocked} aria-busy={task.busy}>
        {task.busy ? '正在记录…' : `确认记录${label}`}
      </button>
    </div>
  </dialog>;
}

export function PositionActivity({ portfolio }: { portfolio: Portfolio }) {
  const [page, setPage] = useState(portfolio.operations);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  async function loadMore() {
    if (!page.nextCursor || active.current) return;
    const request = new AbortController();
    active.current = request;
    setBusy(true);
    setFailed(false);
    try {
      const result = await readResearch<OperationPage>(`/portfolio/operations?before=${encodeURIComponent(page.nextCursor)}`, { signal: request.signal });
      if (!request.signal.aborted) setPage({ items: [...page.items, ...result.items], nextCursor: result.nextCursor });
    } catch {
      if (!request.signal.aborted) setFailed(true);
    } finally {
      active.current = null;
      if (!request.signal.aborted) setBusy(false);
    }
  }
  const totals = Object.entries(portfolio.realizedByCurrency);
  return <div className="personal-anchor" id="position-activity" tabIndex={-1}>
    <Panel title="操作记录" action={<span className="research-muted">按本机记录时间倒序 · UTC</span>}>
      {totals.length > 0 && <dl className="research-metrics">{totals.map(([currency, total]) =>
        <div key={currency}><dt>累计已实现收益 · {currency}</dt><dd>{ledgerAmount(total)}</dd></div>)}</dl>}
      <p className="research-muted">已实现收益包含已清仓标的，按币种分别累计。手动校正、导入与移除不计入收益。</p>
      {!page.items.length ? <p className="research-note">暂无操作记录。已有持仓从下一次变动开始记录。</p> :
        <ol className="position-history" role="list">{page.items.map((item) => {
          const { before, after, currency } = item;
          return <li key={item.id}>
            <div className="position-history-identity"><strong>{labelSymbol(item.instrumentId)} · {kindLabel[item.kind]}</strong>
              <UtcTime value={item.recordedAt} /></div>
            <div>
              {item.quantity !== null && <p>{item.quantity} × {ledgerAmount(item.price)} {currency} · 手续费 {ledgerAmount(item.fee)} {currency}</p>}
              <p className="research-muted">持有 {before?.quantity ?? 0} → {after?.quantity ?? 0} · 单位成本 {ledgerAmount(before?.entryPrice)} → {ledgerAmount(after?.entryPrice)} {currency}</p>
              {item.note && <p>{item.note}</p>}
            </div>
            {item.realizedPnl !== null && <strong className="research-delta" data-direction={item.realizedPnl > 0 ? 'up' : item.realizedPnl < 0 ? 'down' : undefined}>
              已实现 {ledgerAmount(item.realizedPnl)} {currency}</strong>}
          </li>;
        })}</ol>}
      {failed && <Notice tone="warning" announce="polite">暂时无法读取更早的操作，请重试。</Notice>}
      {page.nextCursor && <button type="button" className="secondary-button" disabled={busy} aria-busy={busy} onClick={() => void loadMore()}>
        {busy ? '正在读取…' : '查看更早记录'}</button>}
    </Panel>
  </div>;
}

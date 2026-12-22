import { useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Radio, RefreshCw, X } from 'lucide-react';
import { Link } from 'react-router';
import { UtcTime } from '../shared/display';
import { formatPrice } from '../shared/price';
import { stockPath } from '../stocks/contract';
import { extendedSources } from '../stocks/latestQuote';
import { QuoteRetry } from '../stocks/QuoteRetry';
import type { MarketMark } from './boards/useWatchMarket';
import { useDashboardQuotes } from './DashboardQuote';

function QuoteList({ marks }: { marks: MarketMark[] }) {
  const quotes = useDashboardQuotes();
  const [onlyPending, setOnlyPending] = useState(false);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState('');
  const rows = marks.flatMap(mark => {
    const quote = quotes.get(mark.id);
    return quote ? [{ mark, quote }] : [];
  });
  const pending = rows.filter(({ quote }) => quote.needsRetry);
  const shown = onlyPending ? pending : rows;
  const checks = shown.flatMap(({ quote }) => quote.check ? [quote.check] : []);
  async function refresh() {
    if (busy || !checks.length) return;
    setBusy(true);
    setOutcome('');
    // Each feed owns its in-flight read, shared with polling and single-symbol retries.
    const results = await Promise.all(checks.map(check => check()));
    const received = results.filter(result => result === 'received').length;
    const failed = results.filter(result => result === 'failed').length;
    setOutcome(`本次查询 ${results.length} 项 · 收到报价 ${received} · 暂缺 ${results.length - received - failed} · 失败 ${failed}`);
    setBusy(false);
  }
  return <>
    <div className="quote-checks">
      <label><input type="checkbox" checked={onlyPending} disabled={busy} onChange={event => {
        setOnlyPending(event.target.checked);
        setOutcome('');
      }} />只看待更新（{pending.length}）</label>
      <button type="button" className="secondary-button" disabled={busy || !checks.length} aria-busy={busy}
        onClick={() => void refresh()}>
        <RefreshCw size={14} aria-hidden="true" />{busy ? '查询中…' : onlyPending ? '重试待更新' : '批量查询'}
      </button>
    </div>
    <div className="quote-result" role="status">{outcome}</div>
    {!shown.length && <p>当前没有待更新的报价。</p>}
    <ul>{shown.map(({ mark, quote }) => <li key={mark.id} data-state={quote.state}>
      <div>
        <Link className="text-link" to={stockPath(mark.id, quote.session)}>{mark.name}</Link>
        <span>{quote.label}{quote.session && ' · ' + extendedSources[quote.kind ?? 'minute']}</span>
        <strong>{formatPrice(quote.price)} {mark.unit}</strong>
      </div>
      <div>
        <small>{quote.provider ?? quote.closeSource}
          {quote.time && <> · {quote.provider ? <UtcTime value={quote.time} seconds /> : `${quote.time} 收盘`}</>}
        </small>
        {quote.needsRetry && quote.check && <QuoteRetry symbol={mark.name} retry={quote.check} />}
      </div>
    </li>)}</ul>
  </>;
}

export function QuoteConnections({ marks }: { marks: MarketMark[] }) {
  const quotes = useDashboardQuotes();
  const modal = useRef<HTMLDialogElement>(null);
  const title = useId();
  const [open, setOpen] = useState(false);
  if (!quotes.size) return null;
  const active = [...quotes.values()].filter(quote => quote.state === 'live').length;
  const delayed = [...quotes.values()].filter(quote => quote.state === 'stale').length;
  const coverage = `${active} 项最新 · ${delayed} 项延迟 · ${quotes.size - active - delayed} 项收盘或等待中`;
  return <>
    <button type="button" className="quote-connections" title={`行情连接 · ${coverage}`} data-delayed={delayed > 0}
      aria-label="查看行情连接状态" aria-haspopup="dialog" onClick={() => {
        setOpen(true);
        modal.current?.showModal();
      }}>
      <Radio size={16} aria-hidden="true" />{active}/{quotes.size}
    </button>
    {createPortal(<dialog ref={modal} aria-labelledby={title} className="ui-dialog quote-connections-dialog"
      onClose={() => setOpen(false)}>
      <header className="ui-dialog-head"><h2 id={title}>行情连接</h2>
        <button type="button" className="icon-control" aria-label="关闭行情连接状态" onClick={() => modal.current?.close()}>
          <X size={18} aria-hidden="true" />
        </button>
      </header>
      {open && <div className="ui-dialog-body">
        <p>{coverage}</p>
        <p className="research-muted">盘前和盘后使用最新的推送成交、行情快照或分钟收盘。超过 90 秒，常规报价标为延迟，盘前和盘后回到收盘记录。</p>
        <QuoteList marks={marks} />
      </div>}
      <footer className="ui-dialog-actions"><Link className="text-link" to="/sources">查看数据源状态</Link></footer>
    </dialog>, document.body)}
  </>;
}

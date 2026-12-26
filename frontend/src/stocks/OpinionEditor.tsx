import { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, TrendingDown, TrendingUp } from 'lucide-react';
import { Link, useRevalidator } from 'react-router';
import { readOpinions, saveOpinion } from '../research/api';
import type { EquityOpinion, OpinionBook, OpinionEdit } from '../research/contract';
import { UtcTime } from '../shared/display';
import { formatChange, formatPrice } from '../shared/price';
import { sourceLabel } from '../shared/sourceLabel';
import type { EquitySignal, Overview } from './contract';
import { directionLabels } from './EquitySignal';
import { reviewOpinion } from './opinionReview';

const messages: Record<string, string> = {
  opinion_snapshot_changed: '保存时行情快照已变化或已失效。请更新后核对，或取消附上行情，仅保存观点。',
  opinion_changed: '另一个页面已修改此观点。草稿已保留，请先核对最新记录。',
  opinion_mode_changed: '数据模式已更改，请刷新页面核对行情。',
  opinion_read_only: '当前研究库只读。',
  opinion_equity_required: '此标的不支持多空标记。',
};

type Inspect = (date: string, source: HTMLButtonElement) => void;
const unavailable = {
  stale: '日线暂不可用或已过期，暂停比较。',
  missing: '连续日线未覆盖参考日，暂停比较。',
  revised: '参考日收盘价已修订或复权口径发生变化，暂停比较。',
  source: '来源或币种已变化，暂停比较。',
  waiting: '等待下一交易日收盘。',
};

function Reference({ entry, overview, onInspect }: { entry: EquityOpinion; overview: Overview; onInspect: Inspect }) {
  const result = reviewOpinion(entry, overview);
  if (!entry.anchor || !result) return null;
  const { signal, source, currency } = entry.anchor;
  const label = signal.sessionDate + ' 收盘 ' + formatPrice(signal.close) + ' ' + currency;
  return <div className="eq-record">
    <div className="eq-line">
      {result.status === 'ready' || result.status === 'waiting'
        ? <button type="button" className="text-link" onClick={e => onInspect(signal.sessionDate, e.currentTarget)}>
          {label} ↗</button> : <span>{label}</span>}
      <span>{sourceLabel[source] ?? source} · 当时趋势{directionLabels[signal.direction]}</span>
    </div>
    {result.status !== 'ready' ? <p>{unavailable[result.status]}</p> : <>
      <div className="eq-line">
        <b data-move={Math.sign(result.pct)}>{result.sessions} 个交易日 {formatChange(result.pct)}</b>
        <span>{result.aligned == null ? '收盘持平' : result.aligned ? '与标记同向' : '与标记反向'}</span>
      </div>
      <p>截至 {result.end} · 当前趋势{directionLabels[result.direction]} · 最大回撤 {formatChange(result.drawdown)}</p>
      {result.benchmark && <p>同期 SPY {formatChange(result.benchmark.pct)} · 个股相差
        {' '}{formatChange(result.benchmark.excess).replace('%', ' 个百分点')}（本次日线）</p>}
      {(result.after5 != null || result.after20 != null) && <p>第 5 日 {formatChange(result.after5)}
        {result.after20 != null && ' · 第 20 日 ' + formatChange(result.after20)}</p>}
    </>}
    <details>
      <summary>当时的趋势依据</summary>
      <p>SMA20 {formatPrice(signal.sma20)} · SMA50 {formatPrice(signal.sma50)} ·
        20 日前收盘 {formatPrice(signal.referenceClose)}（{signal.referenceDate}）</p>
    </details>
  </div>;
}

export function OpinionEditor({ overview, signal, onInspect, book, saved, update }: {
  overview: Overview; signal: EquitySignal | null; onInspect: Inspect;
  book: OpinionBook; saved: (entry: EquityOpinion) => void; update: (next: OpinionBook) => void;
}) {
  const instrument = overview.instrument.id;
  const revalidator = useRevalidator();
  const [include, setInclude] = useState(true);
  const withPrice = !!signal && include;
  const snapshotId = withPrice ? overview.snapshotId : null;
  const current = book.entries[0];
  const [direction, choose] = useState<OpinionEdit['direction']>(current?.direction ?? null);
  const [note, write] = useState(current?.note ?? '');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const [notice, setNotice] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const newReference = withPrice && (signal.sessionDate !== current?.anchor?.signal.sessionDate ||
    signal.close !== current?.anchor?.signal.close || overview.marketMeta.source !== current?.anchor?.source);
  const edited = direction !== (current?.direction ?? null) || note.trim() !== (current?.note ?? '');
  const unchanged = !edited && !newReference;
  const conflict = problem === 'opinion_changed' || problem === 'opinion_mode_changed' || problem === 'reload_failed';

  async function refreshQuote() {
    setBusy(true);
    try {
      await revalidator.revalidate();
      setProblem('');
      setNotice('已重新读取行情，请核对后再保存。');
    } finally {
      setBusy(false);
    }
  }

  async function reload() {
    if (busy) return;
    const active = new AbortController();
    request.current = active;
    setBusy(true);
    try {
      const next = await readOpinions(instrument, AbortSignal.any([active.signal, AbortSignal.timeout(10_000)]));
      if (active.signal.aborted) return;
      if (next.demo !== book.demo) return setProblem('opinion_mode_changed');
      update(next);
      setProblem('');
      setNotice('已读取最新记录，当前草稿仍保留。');
    } catch {
      if (!active.signal.aborted) setProblem('reload_failed');
    } finally {
      if (!active.signal.aborted) setBusy(false);
    }
  }

  async function save(clear: boolean) {
    if (busy || conflict || book.readOnly || (!clear && (!direction || unchanged))) return;
    const active = new AbortController();
    request.current = active;
    setBusy(true);
    setProblem('');
    setNotice('');
    try {
      const edit = { demo: book.demo, revision: current?.revision ?? 0, snapshotId: clear ? null : snapshotId,
        direction: clear ? null : direction, note: clear ? null : note.trim() || null };
      const entry = await saveOpinion(instrument, edit, AbortSignal.any([active.signal, AbortSignal.timeout(15_000)]));
      if (active.signal.aborted) return;
      saved(entry);
      choose(entry.direction);
      write(entry.note ?? '');
      setNotice(entry.direction ? '已保存' + directionLabels[entry.direction] + '观点' : '已清除标记，历史版本已保留');
    } catch (error) {
      if (!active.signal.aborted) setProblem(error instanceof Error ? error.message : 'failed');
    } finally {
      if (!active.signal.aborted) setBusy(false);
    }
  }

  return <div className="eq-editor">
    <div className="eq-editor-main">
      <div className="eq-line">
        <h3>我的观点</h3>
        {current?.direction && <span>已标记{directionLabels[current.direction]} · <UtcTime value={current.recordedAt} /></span>}
      </div>
      <p>{book.demo ? '样例环境独立保存。' : ''}观点和理由仅写入本地研究库，清除标记后仍保留历史。{book.readOnly && '当前只读。'}</p>
      <form onSubmit={event => { event.preventDefault(); void save(false); }}>
        <div className="eq-line" role="group" aria-label="选择个人方向">
          {(['bullish', 'bearish'] as const).map(value => {
            const Icon = value === 'bullish' ? TrendingUp : TrendingDown;
            return <button type="button" key={value} className="secondary-button" data-bias={value}
              disabled={busy || book.readOnly} aria-pressed={direction === value} onClick={() => { choose(value); setNotice(''); }}>
              <Icon size={16} aria-hidden />{directionLabels[value]}
            </button>;
          })}
        </div>
        {signal ? <label className="eq-include">
          <input type="checkbox" checked={include} disabled={busy || book.readOnly}
            onChange={e => {
              setInclude(e.target.checked);
              if (problem === 'opinion_snapshot_changed') setProblem('');
            }} />
          <span>附上 {signal.sessionDate} 收盘 {formatPrice(signal.close)} {overview.instrument.currency} ·
            趋势{directionLabels[signal.direction]}</span>
        </label> : <p>缺少完整日线，本次只保存个人观点。</p>}
        <label>理由与失效条件（可选）
          <textarea rows={3} maxLength={400} value={note} disabled={busy || book.readOnly}
            onChange={event => { write(event.currentTarget.value); setNotice(''); }}
            placeholder="例：关注下一季营收和利润率。若现金流连续两季落后于利润，重新评估。" />
        </label>
        <div className="eq-line">
          <button type="submit" className="stock-primary-button"
            disabled={!direction || unchanged || busy || book.readOnly || conflict}>{busy && !problem ? '正在保存…' : '保存观点'}</button>
          {current?.direction && <button type="button" className="button-quiet" disabled={busy || book.readOnly || conflict}
            onClick={() => void save(true)}>清除标记</button>}
          {edited && current && !conflict && <button type="button" className="text-link" disabled={busy}
            onClick={() => { choose(current.direction); write(current.note ?? ''); setNotice(''); setProblem(''); }}>
            恢复已存版本</button>}
          {notice && <span role="status">{notice}</span>}
        </div>
      </form>
      {problem && <div role="alert">{problem === 'reload_failed' ? '暂时无法读取最新记录，草稿已保留。' :
        messages[problem] ?? '未能确认保存结果，草稿已保留。'}
        {problem === 'opinion_snapshot_changed' ? <button type="button" className="text-link" disabled={busy}
          onClick={() => void refreshQuote()}>{busy ? '正在更新…' : '更新行情并保留草稿'}</button>
          : problem !== 'opinion_mode_changed' && <button type="button" className="text-link" disabled={busy}
          onClick={() => void reload()}>{busy ? '正在读取…' : '读取最新记录并保留草稿'}</button>}
      </div>}
    </div>
    <div className="eq-revisions">
      {current?.direction && <Link className="text-link" to={'/lab?' +
        new URLSearchParams({ instrument, direction: current.direction }) + '#prediction-form'}>
        将已保存方向带入预测验证 <ArrowUpRight size={14} aria-hidden />
      </Link>}
      <h3>标记记录</h3>
      {book.entries.some(entry => entry.anchor) && <p>从当时的参考收盘价算起。涨跌与回撤按收盘价计算，未计股息和费用，不代表交易盈亏。</p>}
      {!current && <p>保存后可在美股行情、自选看板和标的筛选里按个人观点筛选。</p>}
      <ol>{book.entries.map(entry => <li key={entry.revision}>
        <div className="eq-line">
          <strong>{entry.direction ? directionLabels[entry.direction] : '已清除'}</strong>
          <UtcTime value={entry.recordedAt} seconds />
        </div>
        {entry.note && <p>{entry.note}</p>}
        <Reference entry={entry} overview={overview} onInspect={onInspect} />
      </li>)}</ol>
      {book.entries.length === 20 && <p>显示最近 20 次标记。</p>}
    </div>
  </div>;
}

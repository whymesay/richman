import { useEffect, useState } from 'react';
import { Minus, TrendingDown, TrendingUp } from 'lucide-react';
import { Link } from 'react-router';
import { readOpinions } from '../research/api';
import type { EquityOpinion, OpinionBook, ScreenerRow } from '../research/contract';
import { formatChange, formatPrice } from '../shared/price';
import { stockPath } from './contract';
import type { EquityDirection, EquitySignal } from './contract';
import './equity-signal.css';

export const directionLabels = { bullish: '看多', bearish: '看空', neutral: '中性' };
const icons = { bullish: TrendingUp, bearish: TrendingDown, neutral: Minus };
const choices = {
  '': '全部', ...directionLabels, changed: '方向变化', missing: '待数据', myBullish: '我看多', myBearish: '我看空',
  myOpposed: '与我相反',
};
type Bias = keyof typeof choices;

export function useOpinions(enabled: boolean, instrument?: string) {
  const [version, setVersion] = useState(0);
  const [result, setResult] = useState<{ instrument?: string; book: OpinionBook | null }>();
  useEffect(() => {
    if (!enabled || instrument) return;
    // Returning from editing another tab should update the list. A detail
    // editor instead reconciles its own revision on save, preserving drafts.
    const refresh = () => { if (!document.hidden) setVersion(v => v + 1); };
    document.addEventListener('visibilitychange', refresh);
    return () => document.removeEventListener('visibilitychange', refresh);
  }, [enabled, instrument]);
  useEffect(() => {
    if (!enabled) return;
    const request = new AbortController();
    readOpinions(instrument, AbortSignal.any([request.signal, AbortSignal.timeout(10_000)]))
      .then(book => { if (!request.signal.aborted) setResult({ instrument, book }); })
      .catch(() => { if (!request.signal.aborted) setResult({ instrument, book: null }); });
    return () => request.abort();
  }, [enabled, instrument, version]);
  const book = enabled && result?.instrument === instrument ? result?.book : undefined;
  return {
    book,
    retry() { setResult(undefined); setVersion(v => v + 1); },
    update(next: OpinionBook) {
      if (book && next.demo === book.demo) setResult({ instrument, book: next });
    },
    saved(entry: EquityOpinion) {
      if (!book || entry.instrumentId !== instrument || entry.demo !== book.demo) return;
      setResult({ instrument, book: { ...book, entries: [entry, ...book.entries].slice(0, 20) } });
    },
  };
}

export function signalFor(row: ScreenerRow, archived = false) {
  const { signal, status, assetClass, closeHistory, sessionDate } = row;
  const last = closeHistory.at(-1);
  if (assetClass !== 'equity' || (!archived && status !== 'fresh') || !signal || !last ||
    signal.sessionDate !== sessionDate || signal.sessionDate !== last.sessionDate || signal.close !== last.close) return null;
  return signal;
}

export function changed(signal: EquitySignal) {
  return signal.previousDirection && signal.previousDirection !== signal.direction;
}

export function reason(signal: EquitySignal) {
  const { close, sma20, sma50, referenceClose } = signal;
  const relation = close > sma20 && close > sma50 ? '高于两条均线' : close < sma20 && close < sma50
    ? '低于两条均线' : close === sma20 || close === sma50 ? '与均线持平' : '介于两条均线之间';
  return `收盘${relation}，20 日 ${formatChange(100 * (close - referenceClose) / referenceClose)}`;
}

export function SignalBadge({ direction, title }: { direction?: EquityDirection | null; title?: string }) {
  const Icon = direction && icons[direction];
  return <span className="eq-badge" data-bias={direction ?? 'missing'} title={title}>
    {Icon && <Icon size={14} strokeWidth={2.3} aria-hidden />}{direction ? directionLabels[direction] : '待数据'}
  </span>;
}

export function signalTitle(row: ScreenerRow, archived = false) {
  const signal = signalFor(row, archived);
  if (!signal) return row.status === 'stale' ? '日线已过期，暂停判断' : '需要至少 50 个连续交易日的有效收盘价';
  return signal.sessionDate + ' · ' + reason(signal) + ' · SMA20 ' + formatPrice(signal.sma20) +
    ' / SMA50 ' + formatPrice(signal.sma50) +
    (changed(signal) ? ' · 前一日' + directionLabels[signal.previousDirection!] : '');
}

export function RowSignal({ row, opinion, archived = false }: {
  row: ScreenerRow; opinion?: EquityOpinion; archived?: boolean;
}) {
  if (row.assetClass !== 'equity') return null;
  const signal = signalFor(row, archived);
  return <span className="eq-row" title={signalTitle(row, archived)}>
    <SignalBadge direction={signal?.direction} />
    {opinion?.direction ? <span className="eq-personal" data-bias={opinion.direction}>我{directionLabels[opinion.direction]}</span> :
      signal && changed(signal) && <span className="eq-flip">前日{directionLabels[signal.previousDirection!]}</span>}
  </span>;
}

export function SignalLink({ row, opinion, state }: { row: ScreenerRow; opinion?: EquityOpinion; state?: unknown }) {
  if (row.assetClass !== 'equity') return null;
  const direction = signalFor(row)?.direction;
  return <Link className="eq-open" to={stockPath(row.instrumentId) + '?study=trend'} state={state}
    aria-label={`${row.symbol} · ${direction ? directionLabels[direction] : '待数据'}，查看趋势依据` + (opinion?.direction ? '，我' + directionLabels[opinion.direction] : '')}>
    <RowSignal row={row} opinion={opinion} />
  </Link>;
}

// The automatic classification uses completed closes only. Personal labels are
// separate, private and never applied to a fixed historical report.
export function useSignalScreen(rows: ScreenerRow[], query: URLSearchParams, enabled: boolean, archived = false) {
  const { book, retry } = useOpinions(enabled && !archived);
  const key = query.get('bias') ?? '';
  const bias: Bias = enabled && Object.hasOwn(choices, key) && !(archived && key.startsWith('my')) ? key as Bias : '';
  const opinions = new Map<string, EquityOpinion>();
  const current = new Map(book?.entries.map(entry => [entry.instrumentId, entry]));
  const counts = { bullish: 0, bearish: 0, neutral: 0, missing: 0, changed: 0, myBullish: 0, myBearish: 0, myOpposed: 0 };
  const visible = rows.filter(row => {
    if (row.assetClass !== 'equity') return !bias;
    const signal = signalFor(row, archived);
    const direction = signal?.direction ?? 'missing';
    counts[direction]++;
    const flipped = signal && changed(signal);
    if (flipped) counts.changed++;
    const entry = current.get(row.instrumentId);
    const personal = entry?.direction && (row.source == null || (row.source === 'demo') === entry.demo)
      ? entry.direction === 'bullish' ? 'myBullish' : 'myBearish' : null;
    const opposed = !!personal && (direction === 'bullish' || direction === 'bearish') && direction !== entry?.direction;
    if (personal && entry) {
      opinions.set(row.instrumentId, entry);
      counts[personal]++;
      if (opposed) counts.myOpposed++;
    }
    return !bias || bias === direction || (bias === 'changed' && flipped) || bias === personal || (bias === 'myOpposed' && opposed);
  });
  return { visible, counts, bias, archived, opinions, enabled, failed: book === null, retry };
}

export function SignalFilter({ screen, change }: { screen: ReturnType<typeof useSignalScreen>; change: (bias: string) => void }) {
  const { bias, counts, archived, enabled, failed, retry } = screen;
  if (!enabled) return null;
  return <div className="eq-filter" role="group" aria-label="美股多空筛选">
    <span>{archived ? '报告日趋势' : '20 日趋势'}</span>
    {(Object.keys(choices) as Bias[]).map(key => {
      if (key && !counts[key] && key !== bias && !['bullish', 'bearish', 'neutral'].includes(key)) return null;
      return <button type="button" key={key} data-bias={key} aria-pressed={key === bias} onClick={() => change(key)}
        title={key === 'changed' ? '与前一交易日相比，包含转为中性' :
          key === 'myOpposed' ? '我的标记与最新收盘趋势一多一空，不含中性和待数据' : undefined}>
        {choices[key]}{key && <b>{counts[key]}</b>}
      </button>;
    })}
    {failed && <button type="button" className="eq-retry" onClick={retry}>个人标记读取失败，重试</button>}
  </div>;
}

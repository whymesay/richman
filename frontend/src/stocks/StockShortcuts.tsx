import { useEffect, useRef, useState } from 'react';
import { BellPlus, BookOpen, LoaderCircle, Star } from 'lucide-react';
import { Link } from 'react-router';
import { issuerReports, statementPath } from '../research/claude/api';
import { readResearch, writeResearch } from '../research/api';
import type { Settings } from '../research/contract';
import type { Instrument } from './contract';

type WatchStatus = 'reading' | 'ready' | 'watching' | 'checking' | 'read-failed' | 'write-failed';

export function StockShortcuts({ instrument }: { instrument: Instrument }) {
  const { id, symbol } = instrument;
  const [status, setStatus] = useState<WatchStatus>('reading');
  const [attempt, setAttempt] = useState(0);
  const pending = useRef<AbortController | undefined>(undefined);
  useEffect(() => {
    const request = new AbortController();
    pending.current = request;
    setStatus('reading');
    readResearch<Settings>('/settings', { signal: request.signal, cache: 'no-store' }).then(settings => {
      if (!request.signal.aborted) setStatus(settings.instruments.includes(id) ? 'watching' : 'ready');
    }).catch(() => {
      if (!request.signal.aborted) setStatus('read-failed');
    });
    return () => pending.current?.abort();
  }, [id, attempt]);

  async function follow() {
    if (status === 'read-failed') {
      setAttempt(attempt + 1);
      return;
    }
    const request = new AbortController();
    pending.current = request;
    setStatus('checking');
    try {
      await writeResearch('/settings/watchlist', { instrumentId: id }, 'POST', request.signal);
      if (!request.signal.aborted) setStatus('watching');
    } catch {
      if (!request.signal.aborted) setStatus('write-failed');
    }
  }

  const busy = status === 'reading' || status === 'checking';
  const failure = status === 'read-failed' ? '读取自选失败，点击重试' : status === 'write-failed' ? '验证行情并添加自选失败，点击重试' : '';
  const title = status === 'checking' ? '正在验证行情' : failure || `关注 ${symbol}`;
  return <div className="stock-shortcuts" role="group" aria-label="自选与提醒">
    {status === 'watching' ? <Link to={`/watchlist?${new URLSearchParams({ q: id })}`} title={`在自选看板查看 ${symbol}`}
      className="secondary-button is-following" aria-label={`已关注 ${symbol}，查看自选`}>
      <Star size={16} aria-hidden="true" fill="currentColor" /><span>已关注</span></Link> :
      <button type="button" className="secondary-button" disabled={busy} aria-busy={busy} title={title}
        aria-label={title} onClick={() => void follow()}>
        {busy ? <LoaderCircle size={16} className="stock-spinner" aria-hidden="true" /> : <Star size={16} aria-hidden="true" />}
        <span>{status === 'checking' ? '验证中' : failure ? '重试' : '关注'}</span>
      </button>}
    <Link className="secondary-button" title="设置提醒" aria-label={`设置 ${symbol} 提醒`}
      to={`/alerts?${new URLSearchParams({ instrument: id })}`}>
      <BellPlus size={16} aria-hidden="true" /><span>设置提醒</span>
    </Link>
    {issuerReports.includes(id) && <Link className="secondary-button" title="财报对比" aria-label={`查看 ${symbol} 财报对比`}
      to={statementPath(id)}><BookOpen size={16} aria-hidden="true" /><span>财报对比</span></Link>}
    {failure && <span className="stock-watch-error" role="alert">{failure}</span>}
  </div>;
}

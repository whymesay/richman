import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { useLocation, useSearchParams } from 'react-router';
import { ChevronDown } from 'lucide-react';
import { readJudgment } from '../research/company/api';
import type { JudgmentHorizon, JudgmentPage, Overview } from './contract';
import { SignalBadge } from './EquitySignal';
import { fraction, judgmentHorizon, judgmentStatus, lead } from './judgmentMetrics';
import './judgment.css';

const JudgmentDetail = lazy(() => import('./JudgmentDetail'));

export function Judgment({ overview, open, toggle, onInspect, reloadQuality }: {
  overview: Overview; open: boolean; toggle: () => void; reloadQuality: () => void;
  onInspect: (date: string, source: HTMLButtonElement) => void;
}) {
  const demo = overview.marketMeta.source === 'demo';
  const id = overview.instrument.id;
  const [query, setQuery] = useSearchParams();
  const location = useLocation();
  const activeHorizon = judgmentHorizon(query.get('horizon'));
  function setHorizon(h: JudgmentHorizon) {
    const next = new URLSearchParams(query);
    next.set('study', 'judgment');
    if (h === 20) next.delete('horizon');
    else next.set('horizon', String(h));
    setQuery(next, { state: location.state, replace: true, preventScrollReset: true });
  }
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<JudgmentPage | null>();
  const [busy, setBusy] = useState(true);
  const latest = useRef<JudgmentPage | null>(null);
  useEffect(() => {
    if (!open && latest.current?.row.instrumentId === id && latest.current.demo === demo &&
        latest.current.horizon === activeHorizon) { setBusy(false); return; }
    const task = new AbortController();
    setBusy(true);
    readJudgment(id, demo, activeHorizon, !open, AbortSignal.any([task.signal, AbortSignal.timeout(18_000)]))
      .then(data => {
        if (task.signal.aborted) return;
        latest.current = data;
        setResult(data);
      }).catch(() => {
        if (!task.signal.aborted) { latest.current = null; setResult(null); }
      }).finally(() => { if (!task.signal.aborted) setBusy(false); });
    return () => task.abort();
  }, [id, demo, activeHorizon, open, attempt]);

  function reload() {
    latest.current = null;
    setAttempt(n => n + 1);
  }
  const page = result && result.row.instrumentId === id && result.demo === demo ? result : null;
  const row = page?.row;
  const call = row?.current;
  const accuracy = row?.accuracy;
  const matches = overview.bars.at(-1);
  const different = !!call && (!matches || call.sessionDate !== matches.sessionDate ||
    Math.abs(call.close - matches.close) > 0.00001 || overview.marketMeta.status !== 'fresh');
  return <div className="cj">
    <button type="button" className="cj-toggle" aria-expanded={open} aria-controls="cj-panel" onClick={toggle}>
      <span className="cj-title">综合判断 <SignalBadge direction={call?.direction} /></span>
      <span className="cj-desc">{row ? judgmentStatus(row) : result === null ? '读取失败，展开重试' : '正在核对行情和财报…'}</span>
      {page?.readOnly ? <small>只读归档 · {page.expected}</small> : different && <small>独立日线 · {call.sessionDate}</small>}
      {accuracy && <span className="cj-tally">{page?.horizon} 日命中 <b>{fraction(accuracy.accuracy)}</b>
        {(lead(accuracy) ?? 1) <= 0 && <em>未超过始终看多</em>}</span>}
      <ChevronDown size={15} aria-hidden />
    </button>
    <div className="cj-panel" id="cj-panel" hidden={!open}>
      {open && (result === null ?
        <div role="alert">暂时无法核对综合判断。<button type="button" className="text-link" onClick={reload}>重新读取</button></div>
        : page ? <Suspense fallback="读取综合研究…">
          <JudgmentDetail page={page} onInspect={onInspect} overview={overview} different={different}
            horizon={activeHorizon} choose={setHorizon} busy={busy || page.horizon !== activeHorizon}
            reload={() => { reload(); reloadQuality(); }} />
        </Suspense> : '读取综合研究…')}
    </div>
  </div>;
}

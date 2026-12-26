import { useEffect, useRef, useState } from 'react';
import { recordJudgment } from '../research/company/api';
import { UtcTime } from '../shared/display';
import { formatChange, formatPrice } from '../shared/price';
import type { ForwardReview, JudgmentPage } from './contract';
import { directionLabels, SignalBadge } from './EquitySignal';
import { JudgmentEvidence } from './JudgmentEvidence';

const results = {
  waiting: '尚未到期', missing: '到期日线不全，请更新行情', revised: '基准收盘已被修订，暂停核验', complete: '已完成',
};
const failures: Record<string, string> = {
  equity_study_changed: '行情或财报版本已变化，请重新核对。',
  equity_record_closed: '已过下一次开盘时间，不能补录。',
  equity_already_recorded: '当日判断已留存，不能覆盖。',
  equity_record_disabled: '当前模式不支持留档。',
  research_local_only: '仅限本机留档。',
};

export function JudgmentForward({ page, busy, reload }: { page: JudgmentPage; busy: boolean; reload: () => void }) {
  const [saved, setSaved] = useState<ForwardReview>();
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const data = saved ?? page.forward;
  if (!data || (data.state === 'readOnly' || data.state === 'unavailable') && !data.entries.length) return null;
  async function freeze() {
    if (active.current || busy) return;
    const task = new AbortController();
    active.current = task;
    setPending(true);
    try {
      const result = await recordJudgment(page, AbortSignal.any([task.signal, AbortSignal.timeout(15_000)]));
      if (result.entries.some(e => e.saved.instrumentId !== page.row.instrumentId || e.saved.rule !== page.rule)) {
        throw new Error('invalid_record');
      }
      if (!task.signal.aborted) setSaved(result);
    } catch (e) {
      if (!task.signal.aborted) setError(failures[e instanceof Error ? e.message : ''] ?? '未能确认留档结果，请重新读取。');
    } finally {
      active.current = null;
      if (!task.signal.aborted) setPending(false);
    }
  }
  const rated = data.entries.filter(e => e.correct != null);
  const experiments = data.entries.filter(e => e.experimentCorrect != null &&
    e.saved.experiment && e.saved.experiment.modelId === page.row.experiment?.modelId);
  return <section className="cj-forward" aria-label="开盘前留档">
    <div className="cj-line">
      <h3>开盘前留档</h3>
      {data.state === 'open' && !error && <button type="button" className="secondary-button"
        disabled={busy || pending} onClick={() => void freeze()}>{pending ? '正在留档…' : '留存本次综合判断'}</button>}
      {data.state === 'recorded' && <span role="status">该收盘日已留档</span>}
      {data.state === 'closed' && <span>下一交易日已开盘，不能补录</span>}
      {error && <span role="alert">{error}<button type="button" className="text-link" onClick={() => {
        setError(''); reload();
      }}>重新读取</button></span>}
    </div>
    {data.state === 'open' && <p>截止 <UtcTime value={data.deadline} />。在本机保留收盘判断{page.row.experiment ? '、20 日实验判断' : ''}与当时依据，每个交易日限一次，不可改写。</p>}
    {!!data.entries.length && <details>
      <summary>已留存 {data.entries.length} 次 · {page.horizon} 日{rated.length
        ? '命中 ' + rated.filter(e => e.correct).length + ' / ' + rated.length : '暂无可计分结果'}</summary>
      <p>最近 60 条自主留档，与历史重建分开统计。相邻持有期可能重叠。到期后按更新的日线核对，中性不计分。</p>
      {!!experiments.length && <p>同一版本的 20 日实验留档命中 {experiments.filter(e => e.experimentCorrect).length} / {experiments.length}，与主规则分开计分。</p>}
      {data.entries.map(({ saved: entry, status, correct, experimentCorrect, entryDate, endDate, entryOpen, endClose, returnPct, spyReturnPct }) =>
        <details className="cj-frozen" key={entry.call.sessionDate}>
          <summary>{entry.call.sessionDate} <SignalBadge direction={entry.call.direction} />
            {correct == null ? results[status] : correct ? '命中' : '未命中'} · {endDate} 到期</summary>
          <p>留档时间 <UtcTime value={entry.recordedAt} seconds /> · 规则 {entry.rule}</p>
          <p>{entryDate} 开盘 {formatPrice(entryOpen)} → {endDate} 收盘 {formatPrice(endClose)}
            {status === 'complete' && <> · 个股 {formatChange(returnPct)} · SPY {formatChange(spyReturnPct)}</>}</p>
          {entry.experiment && <p>当时的 20 日实验判断为{directionLabels[entry.experiment.direction]} · 版本 {entry.experiment.modelId.slice(0, 8)}
            {experimentCorrect != null && (experimentCorrect ? ' · 命中' : ' · 未命中')}</p>}
          <JudgmentEvidence call={entry.call} report={entry.financials} />
        </details>)}
    </details>}
  </section>;
}

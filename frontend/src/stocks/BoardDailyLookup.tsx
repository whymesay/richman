import { useEffect, useRef, useState } from 'react';
import type { ScreenerRow } from '../research/contract';
import type { usePageRefresh } from '../shared/pageRefresh';
import type { MarketBoard } from './contract';
import { readDailyPrices } from './api';

function incomplete(row: ScreenerRow) {
  return row.status !== 'fresh' || row.return20Pct === null;
}

type Progress = { total: number; checked: number; failed: number; stopped?: boolean };

export type BoardRefresh = ReturnType<typeof usePageRefresh<MarketBoard>>;

function merge(row: ScreenerRow, next: ScreenerRow) {
  if (row.instrumentId !== next.instrumentId || !next.sessionDate || (row.sessionDate && row.sessionDate > next.sessionDate)) return row;
  if (row.sessionDate === next.sessionDate && (row.status === 'fresh' && next.status !== 'fresh' ||
      row.status === next.status && row.closeHistory.length > next.closeHistory.length)) return row;
  return next;
}

export function BoardDailyLookup({ rows, refresh }: { rows: ScreenerRow[]; refresh: BoardRefresh }) {
  const active = useRef<AbortController | undefined>(undefined);
  const [progress, setProgress] = useState<Progress>();
  const pending = rows.filter(incomplete);
  const busy = progress && !progress.stopped && progress.checked < progress.total;

  function stop() {
    active.current?.abort();
    active.current = undefined;
    setProgress(previous => previous && { ...previous, stopped: true });
  }
  useEffect(() => {
    function visibility() { if (document.hidden && active.current) stop(); }
    document.addEventListener('visibilitychange', visibility);
    return () => {
      document.removeEventListener('visibilitychange', visibility);
      active.current?.abort();
    };
  }, []);

  async function lookup() {
    if (!pending.length || active.current || document.hidden) return;
    const request = new AbortController();
    active.current = request;
    const queue = [...pending];
    let checked = 0;
    let failed = 0;
    setProgress({ total: pending.length, checked, failed });
    async function worker() {
      while (queue.length && !request.signal.aborted) {
        const item = queue.shift()!;
        const signal = AbortSignal.any([request.signal, AbortSignal.timeout(20_000)]);
        const result = await readDailyPrices(item, signal).catch(() => null);
        if (request.signal.aborted) return;
        if (result && !signal.aborted && merge(item, result) === result) {
          refresh.update(current => ({ ...current, rows: current.rows.map(row => merge(row, result)) }));
          if (incomplete(result)) failed++;
        } else failed++;
        setProgress({ total: pending.length, checked: ++checked, failed });
      }
    }
    await Promise.all([worker(), worker()]);
    if (active.current === request) active.current = undefined;
  }

  if (!progress && !pending.length) return null;
  return <div className="md-daily">
    <span role="status">
      {busy || progress?.stopped ? (progress.stopped ? '已停止' : '正在查日线') + ' · ' + progress.checked + ' / ' + progress.total
        : pending.length ? (progress?.failed ? '仍有 ' : '') + pending.length + ' 项日线不足或待更新'
        : '本页近 20 日行情已齐全'}
    </span>
    {busy ? <button className="text-link" type="button" onClick={stop}>停止查询</button>
      : pending.length > 0 && <button className="text-link" type="button" onClick={() => void lookup()}
        title="只查询本页缺失或未更新的日线，使用已配置的行情源，不生成报告">
        {progress?.stopped ? '继续查询' : progress?.failed ? '重试未完成项' : '补齐本页日线'}
      </button>}
  </div>;
}

import { useEffect, useState } from 'react';
import { readChart } from './api';
import type { ArchivedChart, ScreenerRow } from './contract';

type Result = { reportId: string; rows: ScreenerRow[]; charts: ArchivedChart[] | null };

function matches(chart: ArchivedChart, reportId: string, row: ScreenerRow) {
  if (chart.reportId !== reportId || chart.instrumentId !== row.instrumentId || chart.source !== row.source ||
      chart.bars.length > 252 || chart.bars.length < row.closeHistory.length) return false;
  const offset = chart.bars.length - row.closeHistory.length;
  return chart.bars.every((bar, i) => {
    const { sessionDate: day, low, high, open, close, volume } = bar;
    const known = row.closeHistory[i - offset];
    return /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(Date.parse(day)) &&
      (!i || day > chart.bars[i - 1].sessionDate) && [low, high, open, close].every(Number.isFinite) &&
      low > 0 && low <= open && open <= high && low <= close && close <= high &&
      (volume == null || (Number.isFinite(volume) && volume >= 0)) &&
      (!known || (known.close === close && known.sessionDate === day));
  });
}

// Publish a full range only when every series matches the displayed report and its short history.
// Callers memoize the selection so moving a cursor or receiving a trade never refetches the archive.
export function useArchivedCharts(reportId: string | null, rows: ScreenerRow[], enabled = true) {
  const [result, setResult] = useState<Result>();
  const current = result?.reportId === reportId && result.rows === rows ? result : undefined;
  const pending = !!reportId && rows.length > 0 && enabled && !current;
  useEffect(() => {
    if (!reportId || !pending) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)]);
    Promise.all(rows.map(async row => {
      const chart = await readChart(reportId, row.instrumentId, signal);
      if (!matches(chart, reportId, row)) throw new Error('mismatched_chart');
      return chart;
    })).then(charts => {
      if (!controller.signal.aborted) setResult({ reportId, rows, charts });
    }).catch(() => {
      if (!controller.signal.aborted) setResult({ reportId, rows, charts: null });
      controller.abort();
    });
    return () => controller.abort();
  }, [reportId, rows, pending]);
  return { charts: current?.charts, pending, failed: enabled && current?.charts === null, retry: () => setResult(undefined) };
}

import { useMemo } from 'react';
import { useMarketSession } from '../../shared/SessionClock';
import { usePageRefresh } from '../../shared/pageRefresh';
import type { Mark, Report, ScreenerRow } from '../contract';
import { readWatchlist } from './api';
import type { WatchBoard } from './contract';

// Watch-only instruments have no evidence in the selected report. In particular,
// never use the watchlist's latest daily series to fill a gap in an archived one.
type WatchMark = Pick<Mark, 'id' | 'name' | 'source' | 'unit' | 'status' | 'date' | 'move'> & {
  category: ScreenerRow['assetClass']; value: number | null; asOf: string | null; currentStatus: null; moveUnit: 'percent'; evidenceId: null;
  watch: ScreenerRow; watchReport: string | null;
};
export type MarketMark = Mark | WatchMark;

function fromWatchlist(row: ScreenerRow, reportId: string | null, lastClose?: string): WatchMark {
  const last = row.closeHistory.at(-1);
  return {
    id: row.instrumentId, name: row.symbol, category: row.assetClass, unit: row.currency, source: row.source ?? 'none',
    status: row.status ?? 'unavailable', currentStatus: null, date: last?.sessionDate ?? null,
    asOf: row.assetClass === 'equity' && lastClose && last?.sessionDate === lastClose.slice(0, 10) ? lastClose : null,
    value: last?.close ?? null, move: row.return1Pct, moveUnit: 'percent', evidenceId: null,
    watch: row, watchReport: reportId,
  };
}

export function useWatchMarket(enabled: boolean, report: Report | null, instruments: string[]) {
  const session = useMarketSession();
  const lastClose = session?.lastClose;
  const tradingDay = lastClose?.slice(0, 10);
  const clock = Date.parse(session?.asOf ?? '');
  const previousDay = new Date((Number.isFinite(clock) ? clock : Date.now()) - 86_400_000).toISOString().slice(0, 10);
  const missing = !report || !report.marks.length || instruments.some(id => !report.marks.some(mark => mark.id === id));
  const oldBase = report?.marks.some(mark => {
    if (mark.source === 'demo' || mark.id.endsWith(':intraday')) return false;
    if (mark.category === 'crypto') return mark.date !== previousDay;
    return mark.category === 'equity' && tradingDay && (mark.date !== tradingDay || (report.period === 'weekly' && !session?.isOpen));
  });
  const needed = enabled && (missing || !!oldBase);
  const refresh = usePageRefresh<WatchBoard | undefined>(undefined,
    (_, signal) => readWatchlist(signal), needed ? 60_000 : 0, report?.id ?? 'watchlist');
  const board = needed ? refresh.data : undefined;
  const { marks, pricing } = useMemo(() => {
    const original = report?.marks ?? [];
    if (!board) return { marks: original, pricing: original };
    const byId = new Map(original.map(mark => [mark.id, mark]));
    const marks: MarketMark[] = [...original];
    const current = new Map<string, MarketMark>(byId);
    for (const row of board.rows) {
      if (row.source === 'demo') continue;
      const id = row.instrumentId;
      const mark = byId.get(id);
      const watch = fromWatchlist(row, board.reportId ?? null, lastClose);
      if (!mark) {
        if (current.has(id) || (report && !instruments.includes(id))) continue;
        marks.push(watch);
        current.set(id, watch);
        continue;
      }
      // A Friday or weekly report may still be selected after another daily
      // close has been published. Only the quote layer may use the newer base.
      if (mark.source === 'demo' || mark.category !== row.assetClass || mark.unit !== row.currency ||
          !row.source || !watch.date || row.sessionDate !== watch.date || watch.value == null ||
          !Number.isFinite(watch.value) || watch.value <= 0) continue;
      const requiredDay = row.assetClass === 'crypto' ? previousDay : tradingDay;
      if (watch.date !== requiredDay || (mark.date && mark.date > watch.date)) continue;
      if (mark.date !== watch.date || report?.period === 'weekly') current.set(id, watch);
    }
    return { marks, pricing: [...current.values()] };
  }, [board, report?.marks, report?.period, lastClose, tradingDay, previousDay, instruments]);
  return { marks, pricing, refresh, loading: needed && !board && !refresh.failed, failed: needed && refresh.failed };
}

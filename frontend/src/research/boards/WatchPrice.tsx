import { formatPrice } from '../../shared/price';
import { afterHoursChange, quoteAfter, quoteLabel, quoteMovement, quoteSources } from '../../stocks/latestQuote';
import type { TimedQuote } from '../../stocks/latestQuote';
import type { ScreenerRow } from '../contract';
import type { useInstrumentPrices } from '../DashboardQuote';
import { Movement } from '../PriceTrend';
import './styles.css';

export type WatchRow = ScreenerRow & { quote?: TimedQuote; afterHours?: ReturnType<typeof afterHoursChange> };

export function quoteMetrics(quote: TimedQuote, row: ScreenerRow | null, settled?: string) {
  const baseline = { assetClass: row?.assetClass ?? 'equity', source: row?.source ?? null,
    sessionDate: row?.sessionDate ?? null, close: row?.closeHistory.at(-1)?.close ?? null, priorClose: quote.priorClose };
  return {
    movement: quote.delayed || (quote.closing && !settled) ? null : quoteMovement(quote, baseline),
    afterHours: quote.delayed ? null : afterHoursChange(quote, baseline),
  };
}

export function withPrice(row: ScreenerRow, { enabled, prices, settled }: ReturnType<typeof useInstrumentPrices>): WatchRow {
  if (!enabled || row.source === 'demo') return row;
  const quote = quoteAfter(prices.get(row.instrumentId), null, row.sessionDate);
  if (!quote) {
    if (row.assetClass === 'equity' && settled && row.sessionDate === settled) return row;
    return { ...row, return1Pct: null };
  }
  const { movement, afterHours } = quoteMetrics(quote, row, settled);
  return { ...row, quote, return1Pct: movement?.pct ?? null, afterHours };
}

export function WatchStamp({ quote, afterHours }: { quote: TimedQuote; afterHours?: WatchRow['afterHours'] }) {
  const iso = new Date(quote.asOf).toISOString();
  const today = new Date().toISOString().slice(0, 10);
  const time = iso.slice(0, 10) === today ? iso.slice(11, 19) : iso.slice(5, 16).replace('T', ' ');
  return <span className="watch-stamp" data-delayed={quote.delayed} data-extended={quote.session}
    title={`${quoteSources[quote.source] ?? quote.source} · ${iso.slice(0, 19).replace('T', ' ')} UTC`}>
    <span>{quoteLabel(quote)}</span>
    <time dateTime={iso}>{time} UTC</time>
    {afterHours && <span className="watch-post" title={`${afterHours.date} 收盘 ${formatPrice(afterHours.close)}`}>
      较收盘 <Movement value={afterHours.pct} />
    </span>}
    <span className="sr-only">{quoteSources[quote.source] ?? quote.source}</span>
  </span>;
}

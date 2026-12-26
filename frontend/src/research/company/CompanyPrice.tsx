import { createContext, useContext } from 'react';
import type { PropsWithChildren } from 'react';
import { usePageRefresh } from '../../shared/pageRefresh';
import { formatPrice } from '../../shared/price';
import { sourceLabel } from '../../shared/sourceLabel';
import { DayChange } from '../../stocks/DayChange';
import { marketDate, quoteAfter, quoteLabel, quoteSources } from '../../stocks/latestQuote';
import type { QuoteMovement, TimedQuote } from '../../stocks/latestQuote';
import { readScreener } from '../api';
import { quoteMetrics, WatchStamp } from '../boards/WatchPrice';
import type { WatchRow } from '../boards/WatchPrice';
import type { ScreenerRow } from '../contract';
import { useInstrumentPrices } from '../DashboardQuote';
import { signed } from '../ui';

type Reference = {
  price: number; day: string; source: string; label: string; delayed: boolean;
  quote?: TimedQuote; movement?: QuoteMovement | null; change: number | null; afterHours?: WatchRow['afterHours'];
  archive?: ScreenerRow | null;
};
const PriceContext = createContext<Reference | null>(null);

export function CompanyPriceProvider({ id, children }: PropsWithChildren<{ id: string }>) {
  const { enabled, prices, settled } = useInstrumentPrices([id]);
  const archive = usePageRefresh<ScreenerRow | null>(null, async (_, signal) => {
    const { rows } = await readScreener(null, { signal, cache: 'no-store' });
    return rows.find(row => row.instrumentId === id && row.assetClass === 'equity' &&
      row.currency === 'USD' && row.source && row.source !== 'demo') ?? null;
  }, enabled ? 60_000 : 0, id);
  const row = archive.data;
  const bar = row?.closeHistory.at(-1);
  const quote = quoteAfter(prices.get(id), null, bar?.sessionDate);
  let reference: Reference | null = null;
  if (quote) {
    const { movement, afterHours } = quoteMetrics(quote, row, settled);
    reference = {
      quote, archive: row, price: quote.price, day: marketDate(Date.parse(quote.asOf)), source: quoteSources[quote.source] ?? quote.source,
      label: quoteLabel(quote), delayed: quote.delayed, movement, afterHours, change: movement?.pct ?? null,
    };
  } else if (bar && row?.source && Number.isFinite(bar.close) && bar.close > 0) {
    const delayed = archive.failed || row.status !== 'fresh';
    reference = {
      price: bar.close, day: bar.sessionDate, source: sourceLabel[row.source] ?? row.source,
      label: delayed ? '历史收盘' : '收盘', delayed, change: !delayed && bar.sessionDate === settled ? row.return1Pct : null,
    };
  }
  return <PriceContext.Provider value={enabled ? reference : null}>{children}</PriceContext.Provider>;
}

export function CompanyPrice({ symbol }: { symbol: string }) {
  const reference = useContext(PriceContext);
  if (!reference) return null;
  const { price, quote, change, movement, day, label, source } = reference;
  return <div className="co-price" role="group" aria-label={symbol + ' 行情'}>
    <div><strong>${formatPrice(price)}</strong>
      {change != null && <DayChange movement={movement} symbol={symbol} currency="USD"
        archive={reference.archive} afterHours={reference.afterHours}>
        <span className="research-delta" data-direction={change > 0 ? 'up' : change < 0 ? 'down' : undefined}>
          {quote?.session === 'afterhours' && '日涨跌 '}{signed(change)}
        </span>
      </DayChange>}
    </div>
    {quote ? <WatchStamp quote={quote} afterHours={reference.afterHours} /> : <small title={source}>{day} {label}</small>}
  </div>;
}

export function useCompanyReference(today: string) {
  const reference = useContext(PriceContext);
  return reference && reference.price >= 0.000001 && reference.price <= 1e7 &&
    reference.day <= today && !reference.delayed ? reference : null;
}

export function ApplyCompanyPrice({ today, apply }: { today: string; apply: (form: HTMLFormElement, price: number, day: string) => void }) {
  const reference = useCompanyReference(today);
  if (!reference) return null;
  const { label, price, day, quote, source } = reference;
  return <div className="co-apply-price">
    <div><b>{label} ${formatPrice(price)}</b>
      <small>{source} · {quote ? new Date(quote.asOf).toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : day}</small>
    </div>
    <button type="button" className="button-quiet" onClick={event => {
      if (event.currentTarget.form) apply(event.currentTarget.form, price, day);
    }}>带入股价和交易日</button>
  </div>;
}

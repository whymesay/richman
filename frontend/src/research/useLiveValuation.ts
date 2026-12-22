import { useEffect, useState } from 'react';
import { readInstruments } from '../stocks/api';
import type { Instrument } from '../stocks/contract';
import { readFx, readPortfolio } from './api';
import type { Portfolio } from './contract';
import { useInstrumentPrices } from './DashboardQuote';
import { valuePortfolio, valueWealth } from './liveValuation';
import type { WealthOverview, WealthValuation } from './wealth/contract';

function useCurrencies(needed: boolean, instruments?: Instrument[]) {
  const [catalog, setCatalog] = useState<Instrument[]>([]);
  useEffect(() => {
    if (!needed || instruments) return;
    const controller = new AbortController();
    readInstruments(controller.signal).then(rows => {
      if (!controller.signal.aborted) setCatalog(rows);
    }).catch(() => { /* Leave unknown currencies unpriced. */ });
    return () => controller.abort();
  }, [needed, instruments]);
  return new Map((instruments ?? catalog).map(item => [item.id, item.quote ?? item.currency]));
}

export function useLivePortfolio(ledger: Portfolio, instruments?: Instrument[]) {
  const rows = ledger.analysis.positions.filter(row => row.status !== 'demo' && row.source !== 'demo');
  const { enabled, prices } = useInstrumentPrices(rows.map(row => row.instrumentId));
  const currencies = useCurrencies(enabled && rows.some(row => !row.currency), instruments);
  return valuePortfolio(ledger, prices, currencies);
}

type Inputs = { ledger: Portfolio; current: WealthValuation; rates: WealthValuation['rates'] };

export function useLiveWealth(archive: WealthOverview) {
  const { current } = archive;
  const holdings = current.items.filter(line => (line.category === 'equity' || line.category === 'crypto') &&
    line.excluded !== 'mixed_sources' && line.source !== 'demo');
  const { enabled, prices } = useInstrumentPrices(holdings.map(line => line.id));
  const active = enabled && !current.demo && holdings.length > 0;
  const currencies = useCurrencies(active && holdings.some(line => !line.currency));
  const [inputs, setInputs] = useState<Inputs>();

  useEffect(() => {
    if (!active) return;
    const request = new AbortController();
    const { signal } = request;
    // A stale holding can be excluded before the server looks up exchange rates.
    const { currency, rates } = current;
    const needsFx = currency !== 'USD' && !rates.some(rate => rate.quote === currency) &&
      current.items.some(item => (item.category === 'equity' || item.category === 'crypto') &&
        (!item.currency || item.currency === 'USD') && (item.excluded === 'stale_quote' || item.excluded === 'missing_quote'));
    const extra = needsFx ? readFx(currency, signal).catch(() => null) : null;
    Promise.all([readPortfolio(signal), extra]).then(([ledger, fx]) => {
      if (signal.aborted || ledger.revision !== current.positionRevision) return;
      const last = fx?.points.at(-1);
      const additional = fx && fx.base === 'USD' && fx.quote === currency && fx.status === 'fresh' &&
        fx.source !== 'demo' && fx.source !== 'none' && last && last.rate >= 1e-6 && last.rate <= 1e6
        ? [{ ...last, quote: fx.quote, source: fx.source }] : [];
      setInputs({ ledger, current, rates: [...rates, ...additional] });
    }).catch(() => { /* The archived valuation remains available. */ });
    return () => request.abort();
  }, [active, current]);

  if (!active || !inputs || inputs.ledger.revision !== current.positionRevision) return archive;
  const valuation = valueWealth(current, inputs.ledger, prices, currencies,
    inputs.current === current ? inputs.rates : current.rates);
  return valuation === current ? archive : { ...archive, current: valuation };
}

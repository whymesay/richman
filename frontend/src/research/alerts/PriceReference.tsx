import { useEffect, useRef, useState } from 'react';
import type { Instrument } from '../../stocks/contract';
import { isDelayed } from '../../stocks/latestQuote';
import { formatPrice } from '../../shared/price';
import { useInstrumentPrices } from '../DashboardQuote';
import { WatchStamp } from '../boards/WatchPrice';
import type { AlertRule } from './contract';

function distance(price: number, rule: AlertRule) {
  if (!rule.threshold || !rule.comparison) return null;
  const reached = rule.comparison === 'gte' ? price >= rule.threshold : price <= rule.threshold;
  if (reached) return rule.kind === 'quote' ? '参考价已达阈值，按后台采样确认' : '参考价已达阈值，触发以日线检查为准';
  const gap = Math.abs(rule.threshold - price) / price * 100;
  return `距阈值${gap < 0.01 ? '不足 0.01' : ' ' + gap.toFixed(2)}%`;
}

// Only the editor and nearby rules need a live connection. Shared symbols use a single stream.
export function PriceReference({ instrument, rule }: { instrument: Instrument; rule?: AlertRule }) {
  const container = useRef<HTMLDivElement>(null);
  const [nearby, setNearby] = useState(!rule);
  useEffect(() => {
    if (!rule || !container.current) return;
    const observer = new IntersectionObserver(([entry]) => setNearby(entry.isIntersecting), { rootMargin: '180px' });
    observer.observe(container.current);
    return () => observer.disconnect();
  }, [rule?.id]);
  const { enabled, prices } = useInstrumentPrices(nearby ? [instrument.id] : []);
  const quote = prices.get(instrument.id);
  const unit = instrument.quote ?? instrument.currency;
  const outside = rule?.kind === 'quote' && (quote?.session || quote?.closing);
  return <div ref={container} className="alert-reference" hidden={!enabled}>
    {nearby && quote && <>
      <span>参考价 <strong>{formatPrice(quote.price)} {unit}</strong></span>
      <WatchStamp quote={quote} />
      {!quote.delayed && (rule ? <span>{outside ? '休市期间暂停检查' : distance(quote.price, rule)}</span> :
        quote.price >= 1e-12 && <button type="button" className="text-link" onClick={event => {
          if (!quote.closing && isDelayed(quote)) return;
          const input = event.currentTarget.form?.elements.namedItem('threshold');
          if (input instanceof HTMLInputElement) {
            input.value = String(quote.price);
            input.focus();
          }
        }}>带入参考价</button>)}
    </>}
    {nearby && enabled && !quote && <span>暂无可用参考价</span>}
  </div>;
}

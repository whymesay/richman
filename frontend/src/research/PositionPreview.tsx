import { formatPrice } from '../shared/price';
import { WatchStamp } from './boards/WatchPrice';
import { useInstrumentPrices } from './DashboardQuote';
import { valuePosition } from './liveValuation';
import { signed } from './ui';

export type PositionInputs = {
  instrumentId: string; currency: string; quantity: number; entryPrice: number | null;
};

export function validPositionNumber(value: unknown): value is number {
  return typeof value === 'number' && value >= 1e-12 && value <= 1e12;
}

export function EstimateGain({ value, currency }: {
  value: ReturnType<typeof valuePosition>; currency: string;
}) {
  const { unrealizedPnl: profit, unrealizedReturnRatio: rate } = value;
  if (profit == null || rate == null) return null;
  return <span className="estimate-gain">浮动盈亏
    <strong className="research-delta" data-direction={profit > 0 ? 'up' : profit < 0 ? 'down' : undefined}>
      {profit > 0 && '+'}{formatPrice(profit)} {currency} · {signed(rate * 100)}
    </strong>
  </span>;
}

export function PositionPreview({ draft }: { draft: PositionInputs }) {
  const { instrumentId, quantity, entryPrice, currency } = draft;
  const { prices } = useInstrumentPrices([instrumentId]);
  const quote = prices.get(instrumentId);
  const value = quote && valuePosition(quantity, entryPrice, quote.price);
  return <>
    {entryPrice != null && <output className="position-cost-preview">持仓总成本 <b>{formatPrice(quantity * entryPrice)} {currency}</b></output>}
    {quote && value && <div className="position-live-preview" role="group" aria-label="录入试算">
      <div><span>试算市值</span><b>{formatPrice(value.marketValue)} {currency}</b></div>
      <EstimateGain value={value} currency={currency} />
      <div><span>参考价 {formatPrice(quote.price)} {currency}</span><WatchStamp quote={quote} /></div>
    </div>}
  </>;
}

import { CircleHelp, X } from 'lucide-react';
import { useId, useRef } from 'react';
import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { UtcTime } from '../shared/display';
import { useMarketSession } from '../shared/SessionClock';
import { formatChange, formatPrice } from './display';
import { afterHoursDayComparison, quoteSources } from './latestQuote';
import type { afterHoursChange, QuoteHistory, QuoteMovement } from './latestQuote';
import './day-change.css';

export function DayChange({ movement, currency, symbol, children, archive, afterHours }: {
  movement?: QuoteMovement | null; currency: string; symbol: string; children: ReactNode;
  archive?: QuoteHistory | null; afterHours?: ReturnType<typeof afterHoursChange>;
}) {
  const session = useMarketSession();
  const modal = useRef<HTMLDialogElement>(null);
  const heading = useId();
  if (!movement) return children;
  const { quote, pct, reported, assetClass } = movement;
  const comparison = movement.comparison ?? afterHoursDayComparison(quote, archive, session);
  const provider = quoteSources[quote.source] ?? quote.source;
  const differs = comparison && formatChange(pct) !== formatChange(comparison.pct);
  return <>
    <button type="button" className="quote-change-help" aria-haspopup="dialog"
      aria-label={`查看日涨跌依据，${formatChange(pct)}`}
      title={differs ? '日涨跌与按归档前收计算的结果不同，查看依据' : '查看日涨跌依据'}
      onClick={() => modal.current?.showModal()}>
      {children}<CircleHelp size={14} aria-hidden="true" />
    </button>
    {createPortal(<dialog className="ui-dialog quote-change-dialog" ref={modal} aria-labelledby={heading}
      onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation(); }}>
      <header>
        <h2 id={heading}>{symbol} · 日涨跌依据</h2>
        <button type="button" className="icon-control" aria-label="关闭涨跌说明" onClick={() => modal.current?.close()}>
          <X size={17} aria-hidden="true" />
        </button>
      </header>
      <dl>
        <div><dt>报价</dt><dd>{formatPrice(quote.price)} {currency}</dd></div>
        <div><dt>来源</dt><dd>{provider}</dd></div>
        <div><dt>报价时间</dt><dd><UtcTime value={quote.asOf} seconds /></dd></div>
        <div><dt>{quote.session ? '较上日收盘' : reported ? '行情源日涨跌' : '较前收涨跌'}</dt><dd>{formatChange(pct)}</dd></div>
        {quote.session && quote.previousClose != null && Number.isFinite(quote.previousClose) && quote.previousClose > 0 &&
          <div><dt>行情源前收</dt><dd>{formatPrice(quote.previousClose)} {currency}</dd></div>}
        {comparison && (differs || quote.previousClose == null) && <div><dt>{comparison.date} 收盘</dt><dd>{formatPrice(comparison.close)} {currency}</dd></div>}
        {differs && <div><dt>较归档收盘</dt><dd>{formatChange(comparison.pct)}</dd></div>}
        {afterHours && <>
          <div className="quote-current-close"><dt>当日收盘</dt><dd>{formatPrice(afterHours.close)} {currency}</dd></div>
          <div><dt>盘后变动</dt><dd>{formatChange(afterHours.pct)}</dd></div>
        </>}
      </dl>
      <p>{quote.session === 'afterhours'
        ? '日涨跌与上一交易日收盘价比较。盘后变动以同一来源的当日收盘价为基准。'
        : quote.session === 'premarket' ? '盘前日涨跌与上一交易日收盘价比较。'
        : reported ? !differs && '日涨跌采用行情源提供的百分比。'
        : `日涨跌按报价与同一来源的${assetClass === 'crypto' ? '上一完整 UTC 日' : '上一交易日'}收盘价计算。`}
        {differs && '行情源日涨跌与按归档前收计算的结果不同。主报价沿用行情源日涨跌。'}
        持仓浮动损益按持仓成本计算。</p>
    </dialog>, document.body)}
  </>;
}

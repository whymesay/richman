import { Link } from 'react-router';
import { FixtureBadge } from '../shared/display';
import { formatChange, formatPrice } from '../shared/price';
import { sourceLabel } from '../shared/sourceLabel';
import { changed, directionLabels, reason, SignalBadge } from './EquitySignal';
import type { EquityOutlook, EquitySignal } from './contract';

const pct = (base: number, close: number) => (close - base) * 100 / base;
const level = (n: number) => n < .01 ? n.toPrecision(6) :
  n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
export const points = (n: number) => formatChange(n).replace('%', ' pp');

function Boundaries({ signal }: { signal: EquitySignal }) {
  const { close, direction, nextSession, nextBearBelow: low, nextBullAbove: high } = signal;
  const min = Math.min(close, low);
  const max = Math.max(close, high);
  const size = Math.max(max - min, close * .01);
  const position = (v: number) => 50 + 70 * (v - (max + min) / 2) / size;
  const label = direction === 'bullish' ? '收盘不高于上界，看多失效' :
    direction === 'bearish' ? '收盘不低于下界，看空失效' : '收盘突破区间才有明确方向';
  return <div className="eq-levels">
    <div className="eq-line"><h3>{nextSession} 收盘条件</h3><span>{label}</span></div>
    <div className="eq-scale" aria-hidden>
      <i style={{ width: position(low) + '%' }} />
      <i style={{ width: 100 - position(high) + '%' }} />
      <b style={{ left: position(close) + '%' }} />
    </div>
    <div className="eq-boundaries">
      <span title={String(low)}>低于 {level(low)} <b>看空</b></span>
      <span>区间内含边界为中性</span>
      <span title={String(high)}>高于 {level(high)} <b>看多</b></span>
    </div>
    <p>圆点为本次收盘价。下一个交易日，比较新收盘价与当前最近 19 日均价、49 日均价、下期的 20 日前收盘价。
      最小值和最大值为两条边界。显示值已舍入，实际按原值判断，拆股或更正日线后需重算。</p>
  </div>;
}

export function TrendEvidence({ signal, outlook, source, instrument, currency, onInspect }: {
  signal: EquitySignal; outlook: EquityOutlook; source: string; instrument: string; currency: string;
  onInspect: (date: string, source: HTMLButtonElement) => void;
}) {
  const { direction, previousDirection, referenceClose, referenceDate, close, sma20, sma50 } = signal;
  const { relative, return5Pct, drawdown20Pct, cmf20 } = outlook;
  const sign = direction === 'bullish' ? 1 : direction === 'bearish' ? -1 : 0;
  const checks = [
    { label: '近 5 日', text: formatChange(return5Pct), value: return5Pct, note: '短期动量' },
    { label: '20 日相对 SPY', text: relative ? points(relative.excess20Pp) : '—', value: relative?.excess20Pp,
      note: relative ? '同期 SPY ' + formatChange(relative.return20Pct) : instrument === 'ARCX:SPY' ? '基准自身' : '缺少同日期基准' },
    { label: '20 日最大回撤', text: formatChange(drawdown20Pct), value: null, note: '按收盘峰谷计算' },
    { label: 'CMF 20', text: cmf20?.toFixed(3) ?? '—', value: cmf20, note: '量加权收盘位置' },
    { label: '60 日 β', text: relative?.beta60?.toFixed(2) ?? '—', value: null, note: '相对 SPY 的日收益' },
  ];
  return <div className="eq-evidence">
    <div className="eq-line">
      <SignalBadge direction={direction} />
      <h3>{reason(signal)}</h3>
      {previousDirection && <span>{changed(signal) ? '前一交易日为' : '延续前一交易日的'}{directionLabels[previousDirection]}</span>}
    </div>
    <div className="eq-line eq-date">
      {source === 'demo' ? <FixtureBadge /> : sourceLabel[source] ?? source}
      <button type="button" className="text-link" onClick={event => onInspect(signal.sessionDate, event.currentTarget)}>
        {signal.sessionDate} 收盘 {formatPrice(close)} {currency} ↗
      </button>
      <span>{outlook.sessions} 根连续日线 · 拆股调整</span>
    </div>
    <dl className="eq-metrics">
      <div><dt>与 20 日前相比</dt><dd>{formatChange(pct(referenceClose, close))}</dd>
        <button type="button" className="text-link" onClick={event => onInspect(referenceDate, event.currentTarget)}>
          {referenceDate} 收盘 {formatPrice(referenceClose)} ↗
        </button>
      </div>
      <div><dt>距 20 日均线</dt><dd>{formatChange(pct(sma20, close))}</dd><small>SMA20 · {level(sma20)}</small></div>
      <div><dt>距 50 日均线</dt><dd>{formatChange(pct(sma50, close))}</dd><small>SMA50 · {level(sma50)}</small></div>
    </dl>
    <p>收盘价高于这三项为看多，低于这三项为看空，其余为中性。均线以同一组收盘价重算，盘中报价不改变判断。</p>
    <Boundaries signal={signal} />
    <h3>交叉验证与风险</h3>
    <dl className="eq-checks">
      {checks.map(item => <div key={item.label}>
        <dt>{item.label}</dt><dd>{item.text}</dd><small>{item.note}</small>
        {item.value != null && item.value * sign < 0 && <span>与趋势相反</span>}
      </div>)}
    </dl>
    <p>pp 表示百分点。CMF 衡量收盘在日内区间的位置，无法直接识别资金流向。β 衡量对基准波动的敏感度。
      {relative && <> 基准来自 {sourceLabel[relative.source] ?? relative.source} · SPY，仅使用同期完整日线。</>}
      {instrument !== 'ARCX:SPY' && <Link className="text-link" to={'/stocks?' + new URLSearchParams({ compare: instrument + ',ARCX:SPY' })}>
        对比 SPY 走势 ↗</Link>}
    </p>
  </div>;
}

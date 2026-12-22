import { useId, useMemo } from 'react';
import type { CSSProperties } from 'react';
import { X } from 'lucide-react';
import { formatPrice, priceDigits } from '../shared/price';
import { TrendLine } from '../shared/TrendLine';
import type { DailyBar } from '../stocks/contract';
import { ReversalNote } from '../stocks/SessionInspection';
import type { Reversal } from '../stocks/sessionWindow';
import { formatNumber, signed } from './ui';
import { usePlotCursor } from './usePlotCursor';
import './market-trend.css';

type PriceBar = Pick<DailyBar, 'sessionDate' | 'close'> & Partial<Omit<DailyBar, 'sessionDate' | 'close'>>;
export type View = 'line' | 'candles';

type Metric = {
  kind: 'price'; symbol: string; currency: string; reference?: number; referenceLabel?: string;
  session?: { previousClose: number | null; comparison?: string; label: string; endLabel: string; gaps: number[]; reversals: Reversal[] };
}
  | { kind: 'balance'; currency: string }
  | { kind: 'probability'; name: string }
  | { kind: 'macro'; name: string; unit: '%' | '个百分点' | '点'; precision: number };

function scale(bars: PriceBar[], view: View, dated: boolean, reference?: number) {
  const min = Math.min(reference ?? Infinity, ...bars.map(bar => view === 'candles' ? bar.low ?? bar.close : bar.close));
  const max = Math.max(reference ?? -Infinity, ...bars.map(bar => view === 'candles' ? bar.high ?? bar.close : bar.close));
  const spread = max - min || Math.abs(max) * .02 || .01;
  const magnitude = 10 ** Math.floor(Math.log10(spread / 4));
  const step = ([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8].find(n => n * magnitude >= spread / 4) ?? 10) * magnitude;
  const top = Math.ceil((max + spread * .04) / step);
  const bottom = Math.floor((min - spread * .04) / step);
  const dates = dated ? bars.map(bar => Date.parse(bar.sessionDate)) : undefined;
  const x = (index: number) => {
    if (dates) return (dates[index] - dates[0]) * 100 / (dates[dates.length - 1] - dates[0]);
    // Each completed session owns a single column for its price, candle and volume.
    return (index + .5) * 100 / bars.length;
  };
  const y = (value: number) => (top - value / step) * 100 / (top - bottom);
  const ticks = Array.from({ length: top - bottom + 1 }, (_, i) => (top - i) * step);
  function nearest(position: number) {
    let lo = 0;
    let hi = bars.length - 1;
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (x(mid) < position) lo = mid + 1;
      else hi = mid;
    }
    return lo > 0 && position - x(lo - 1) < x(lo) - position ? lo - 1 : lo;
  }
  return { x, y, ticks, nearest };
}

function dateTicks(bars: PriceBar[], { x, nearest }: ReturnType<typeof scale>, timeOfDay: boolean) {
  const last = bars.length - 1;
  const firstDate = bars[0].sessionDate;
  const lastDate = bars[last].sessionDate;
  const days = (Date.parse(lastDate) - Date.parse(firstDate)) / 86_400_000;
  function label(day: string, edge: boolean) {
    if (timeOfDay && days < 2) {
      const prefix = edge && firstDate.slice(0, 10) !== lastDate.slice(0, 10) ? day.slice(8, 10) + '日 ' : '';
      return prefix + day.slice(11, 16);
    }
    if (days > 2190) return day.slice(0, 4);
    if (days >= 330) return day.slice(0, 7).replace('-', '/');
    return day.slice(5, 10).replace('-', '/');
  }
  const indices = [0];
  for (let target = 20; target < 100; target += 20) {
    const index = nearest(target);
    const position = x(index);
    if (position - x(indices.at(-1)!) >= 15 && x(last) - position >= 15) indices.push(index);
  }
  indices.push(last);
  const distance = (i: number) => Math.abs(x(i) - 50);
  const middle = indices.reduce((a, b) => distance(a) <= distance(b) ? a : b);
  return indices.map(i => {
    const edge = i === 0 || i === last;
    const tier = edge ? 'edge' : i === middle && distance(i) <= 15 ? 'middle' : 'detail';
    return <time key={i} className="trend-date" data-tier={tier} aria-hidden="true" dateTime={bars[i].sessionDate}
      style={{ '--tick': x(i) } as CSSProperties}>{label(bars[i].sessionDate, edge)}</time>;
  });
}

function Candles({ bars, axes: { x, y } }: { bars: PriceBar[]; axes: ReturnType<typeof scale> }) {
  const width = 70 / bars.length;
  return <svg className="trend-candles" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
    {bars.map(({ sessionDate, open, high, low, close }, i) => open != null && high != null && low != null &&
      <g key={sessionDate} color={open > close ? 'var(--chart-down)' : 'var(--chart-up)'}>
        <line x1={x(i)} x2={x(i)} y1={y(high)} y2={y(low)} stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" />
        <rect x={x(i) - width / 2} width={width} y={Math.min(y(open), y(close))}
          height={Math.max(.5, Math.abs(y(open) - y(close)))} fill="currentColor" />
      </g>)}
  </svg>;
}

function volumeLabel(volume?: number | null) {
  if (volume == null) return '—';
  if (volume >= 1e8) return `${formatNumber(volume / 1e8)} 亿`;
  if (volume >= 1e4) return `${formatNumber(volume / 1e4)} 万`;
  return formatNumber(volume);
}

export function SeriesPlot({ metric, bars, view = 'line' }: { metric: Metric; bars: PriceBar[]; view?: View }) {
  const hint = useId();
  const last = bars.length - 1;
  const macro = metric.kind === 'macro';
  const dated = metric.kind !== 'price';
  // A quote is a reference level, never a synthetic candle or a new observation in a frozen series.
  const reference = !dated ? metric.reference : undefined;
  const session = !dated ? metric.session : undefined;
  const timed = dated || !!session;
  // Most ticks stay inside the existing domain. Keep the grid, history and volume nodes stable in that case.
  const original = useMemo(() => scale(bars, view, timed), [bars, view, timed]);
  const outside = reference != null && (original.y(reference) < 1 || original.y(reference) > 99) ? reference : undefined;
  const axes = useMemo(() => outside == null ? original : scale(bars, view, timed, outside), [bars, view, timed, original, outside]);
  const { x, y, ticks } = axes;
  const stamps = useMemo(() => bars.map(bar => bar.sessionDate), [bars]);
  const { selected, inspecting, pinned, reset, locate, controls } = usePlotCursor(stamps, axes.nearest);
  const { sessionDate, close, open, high, low, volume } = bars[selected];
  const level = reference ?? close;
  const caption = dated ? undefined : reference != null ? metric.referenceLabel ?? '最新价'
    : inspecting ? '所选收盘' : session?.endLabel ?? '日线收盘';
  const baseline = session?.previousClose ?? bars[0].close;
  const change = dated ? close - baseline : baseline ? (close / baseline - 1) * 100 : null;
  const compared = session?.previousClose ? session.comparison ?? '较前收' : '较期初';
  const probability = metric.kind === 'probability';
  const dates = useMemo(() => dateTicks(bars, axes, probability || !!session), [bars, axes, probability, !!session]);
  const gaps = session?.gaps;
  const curve = useMemo(() => view === 'candles' ? <Candles bars={bars} axes={axes} /> :
    <TrendLine bars={bars} axes={axes} gaps={gaps} />, [bars, axes, view, gaps]);
  const crossDay = session && bars[0].sessionDate.slice(0, 10) !== bars[last].sessionDate.slice(0, 10);
  const stamp = session ? sessionDate.slice(crossDay ? 5 : 11, 16).replace('T', ' ') + ' UTC'
    : probability ? sessionDate.slice(0, 16).replace('T', ' ') + ' UTC' : sessionDate;
  const minDecimals = macro ? metric.precision : dated ? 2 : priceDigits(bars[last].close);
  const decimals = Math.max(minDecimals, Math.min(12, -Math.floor(Math.log10(ticks[0] - ticks[1])) + 1));
  const price = useMemo(() => new Intl.NumberFormat('zh-CN', {
    minimumFractionDigits: dated ? decimals : 2, maximumFractionDigits: decimals,
  }).format, [dated, decimals]);
  const levelText = reference != null ? formatPrice(level) : price(level);
  const axisWidth = Math.max(levelText.length, ...ticks.map(tick => price(tick).length));
  const deltaUnit = metric.kind === 'balance' ? metric.currency : macro && metric.unit === '点' ? '点' : '个百分点';
  const changeLabel = dated && change !== null
    ? `${change > 0 ? '+' : change < 0 ? '−' : ''}${price(Math.abs(change))} ${deltaUnit}`
    : signed(change);
  const volumes = useMemo(() => {
    const max = Math.max(...bars.map(bar => bar.volume ?? 0));
    if (!max) return null;
    return <div className="trend-volume" aria-hidden="true">
      {bars.map((bar, i) => <i key={bar.sessionDate} data-down={bar.close < (bar.open ?? bar.close)}
        style={{ left: `${x(i)}%`, width: `${70 / bars.length}%`, height: `${(bar.volume ?? 0) * 100 / max}%` }} />)}
    </div>;
  }, [bars, x]);
  const direction = change ? change > 0 ? 'up' : 'down' : undefined;
  const symbol = !dated && metric.currency === 'USD' ? '$' : '';
  const unit = probability ? '%' : macro ? metric.unit : metric.currency;
  const name = macro ? `查看 ${metric.name} 历史观测` : metric.kind === 'balance' ? '查看历史净资产'
    : probability ? `查看 ${metric.name} 历史价格` : session ? `查看 ${metric.symbol} 分时价格` : `查看 ${metric.symbol} 每日收盘价`;
  const latestLabel = dated ? '最新观测' : session ? '最新分时价' : '最新收盘价';

  return <>
    <div className={dated ? 'trend-readout' : 'trend-inspection'} data-pinned={pinned}>
      {!dated && <span>{pinned ? '已固定 · ' : inspecting ? '查看 · ' : ''}{session?.label ?? '日线'}收盘</span>}
      <strong>{symbol}{price(close)}{!symbol && <small> {unit}</small>}</strong>
      <span className="research-delta" data-direction={direction}>
        {changeLabel}
      </span>
      <span>{dated || session ? compared : '较区间起点'}</span>
      {pinned ? <button type="button" className="trend-unpin" aria-label={`取消固定，返回${latestLabel}`}
        onClick={reset}>
        <time dateTime={sessionDate}>{stamp}</time>{!dated && <span>取消固定</span>}<X size={14} aria-hidden="true" />
      </button> : <time dateTime={sessionDate}>{stamp}</time>}
    </div>
    <div className="trend-plot" {...controls} tabIndex={0} role="slider" aria-label={name}
      aria-valuemin={0} aria-valuemax={last} aria-valuenow={selected}
      aria-valuetext={`${stamp}，${price(close)} ${unit}，${compared} ${changeLabel}${pinned ? '，已固定' : ''}`}
      style={{ marginInlineEnd: `calc(max(${axisWidth}ch, ${caption ? '2.65rem' : '0px'}) + 20px)` }}
      aria-describedby={hint}>
      <div className="trend-prices" data-volume={Boolean(volumes)}>
        {ticks.filter(tick => !probability || (tick >= 0 && tick <= 100)).map((tick, index) => <div className="trend-rule" key={index} style={{ top: `${y(tick)}%` }} aria-hidden="true">
          {Math.abs(y(tick) - y(level)) >= (caption ? 20 : 12.5) && <span>{price(tick)}</span>}
        </div>)}
        {curve}
        {session?.reversals.map(({ index }) => <i key={index} className="reversal-marker" aria-hidden="true"
          style={{ left: `${x(index)}%`, top: `${y(bars[index].close)}%` }} />)}
        <div className="trend-level" data-quote={reference != null} data-price={!dated} aria-hidden="true" style={{ top: `${y(level)}%` }}>
          <span data-caption={caption}>{levelText}</span>
        </div>
        <div className="trend-guide" data-active={inspecting} aria-hidden="true" style={{ left: `${x(selected)}%` }}>
          <span style={{ top: `${y(close)}%` }} />
        </div>
      </div>
      {volumes}
      {dates}
    </div>
    <span className="sr-only" id={hint}>方向键查看读数，回车固定或取消固定，Esc 返回{latestLabel}。
      {reference != null && `水平虚线标示${caption} ${levelText} ${unit}。`}
      {!!gaps?.length && `分时线有 ${gaps.length} 处缺口，只能选择已收到的收盘点。`}
    </span>
    {session && <ReversalNote items={session.reversals} inspect={locate} />}
    {open != null && <dl className="trend-ohlc">
      <div><dt>开</dt><dd>{price(open)}</dd></div>
      <div><dt>高</dt><dd>{high == null ? '—' : price(high)}</dd></div>
      <div><dt>低</dt><dd>{low == null ? '—' : price(low)}</dd></div>
      <div><dt>收</dt><dd>{price(close)}</dd></div>
      <div><dt>成交量</dt><dd>{volumeLabel(volume)}</dd></div>
    </dl>}
  </>;
}
